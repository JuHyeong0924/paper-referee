"""Flask application factory and REST/async-polling APIs for Paper Referee."""

from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import time
from typing import Any
import uuid

from flask import Flask, Response, jsonify, render_template, request

from ..citations import audit_and_upgrade_bibtex, upgrade_bibtex_text
from ..exporter import export_review_markdown
from ..harness import load_manuscript
from ..models import ManuscriptBundle, ProviderConfig, STAGE2_ACTION_MODES, Stage1Report
from ..providers import (
    PROVIDER_CATALOG,
    fetch_online_guidelines,
    list_available_models,
    resolve_api_key,
)
from ..venues import VenueRegistry, synthesize_custom_venue
from ..workflow import build_review_graph, run_stage1_screening, stream_stage2_review

WEB_DIR = Path(__file__).resolve().parent


def _normalize_lang(raw: Any) -> str:
    return "en" if str(raw or "").strip().lower().startswith("en") else "ko"


def _build_provider_config(body: dict[str, Any]) -> ProviderConfig:
    provider = str(body.get("provider") or "gemini").strip()
    if provider not in PROVIDER_CATALOG:
        raise ValueError(f"Unsupported provider '{provider}'. Choose from: {list(PROVIDER_CATALOG.keys())}")
    meta = PROVIDER_CATALOG[provider]
    stage1_model = str(body.get("stage1_model") or meta["stage1_default"]).strip()
    stage2_model = str(body.get("stage2_model") or body.get("model_name") or meta["stage2_default"]).strip()
    raw_key = body.get("api_key")
    api_key = str(raw_key).strip() if raw_key and str(raw_key).strip() else None
    raw_url = body.get("base_url")
    base_url = str(raw_url).strip() if raw_url and str(raw_url).strip() else None
    return ProviderConfig(
        provider=provider,  # type: ignore[arg-type]
        stage1_model=stage1_model,
        stage2_model=stage2_model,
        api_key=api_key,
        base_url=base_url,
    )


def _check_server_keys() -> dict[str, bool]:
    """Return boolean server-side key availability per provider without exposing any secret values."""
    status: dict[str, bool] = {}
    for pkey in PROVIDER_CATALOG:
        try:
            key = resolve_api_key(ProviderConfig(provider=pkey))  # type: ignore[arg-type]
            status[pkey] = bool(key and key != "local-no-key")
        except ValueError:
            status[pkey] = False
    return status


def _serialize_venues_payload(registry: VenueRegistry) -> dict[str, Any]:
    venues = registry.list_venues(include_custom=True)
    return {
        "ok": True,
        "catalog_id": registry.catalog_id,
        "venues": [v.model_dump() for v in venues],
        "personas_by_venue": {
            v.key: [p.model_dump() for p in registry.get_personas_for_venue(v.key)]
            for v in venues
        },
        "domain_options": registry.domain_options,
        "domain_labels_ko": registry.domain_labels_ko,
        "persona_profile_labels_ko": registry.persona_profile_labels_ko,
        "arxiv_categories": registry.arxiv_categories,
        "paper_parts": registry.paper_parts,
        "action_modes": STAGE2_ACTION_MODES,
    }


def create_app(
    custom_store_path: str | Path | None = None,
) -> Flask:
    """Create and configure an isolated Paper Referee Flask application instance."""
    app = Flask(
        __name__,
        template_folder=str(WEB_DIR / "templates"),
        static_folder=str(WEB_DIR / "static"),
    )
    app.config["MAX_CONTENT_LENGTH"] = 55 * 1024 * 1024  # 55 MB

    registry = VenueRegistry(custom_store_path=custom_store_path)
    state_lock = threading.Lock()
    jobs_lock = threading.Lock()

    sessions: dict[str, dict[str, Any]] = {}
    stage2_jobs: dict[str, dict[str, Any]] = {}

    def _get_session_id(body: dict[str, Any] | None = None) -> str:
        if body and body.get("session_id"):
            return str(body["session_id"]).strip() or "default"
        header_sid = request.headers.get("X-Studio-Session", "").strip()
        if header_sid:
            return header_sid
        form_sid = request.form.get("session_id", "").strip() if request.form else ""
        if form_sid:
            return form_sid
        arg_sid = request.args.get("session_id", "").strip()
        return arg_sid or "default"

    def _get_session(sid: str) -> dict[str, Any]:
        with state_lock:
            if sid not in sessions:
                sessions[sid] = {
                    "bundle": None,
                    "last_report": None,
                    "last_venue_key": None,
                    "last_stage2_text": None,
                    "last_stage2_meta": None,
                }
            return sessions[sid]

    # Expose registry cleanly for tests / callers
    app.extensions["venue_registry"] = registry

    @app.route("/", methods=["GET"])
    def index():
        server_keys = _check_server_keys()
        return render_template(
            "index.html",
            provider_catalog_json=json.dumps(PROVIDER_CATALOG, ensure_ascii=False),
            server_keys_json=json.dumps(server_keys, ensure_ascii=False),
            has_any_key=any(server_keys.values()),
        )

    @app.route("/api/providers", methods=["GET"])
    def api_providers():
        server_keys = _check_server_keys()
        return jsonify(
            {
                "ok": True,
                "providers": PROVIDER_CATALOG,
                "server_keys": server_keys,
            }
        )

    @app.route("/api/list_models", methods=["POST"])
    def api_list_models():
        body = request.get_json(silent=True) or {}
        try:
            cfg = _build_provider_config(body)
            models = list_available_models(cfg)
            return jsonify(
                {
                    "ok": True,
                    "provider": cfg.provider,
                    "models": models,
                    "count": len(models),
                }
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 500

    @app.route("/api/venues", methods=["GET"])
    def api_venues():
        with state_lock:
            return jsonify(_serialize_venues_payload(registry))

    @app.route("/api/venues/synthesize", methods=["POST"])
    def api_venues_synthesize():
        body = request.get_json(silent=True) or {}
        journal_name = str(body.get("journal_name") or "").strip()
        if not journal_name:
            return jsonify({"ok": False, "error": "합성할 학술지 또는 학회 이름을 입력해 주세요."}), 400
        try:
            cfg = _build_provider_config(body)
            # Validate API key up-front before external calls
            resolve_api_key(cfg)
            venue = synthesize_custom_venue(journal_name, cfg, registry=registry, save=True)
            with state_lock:
                payload = _serialize_venues_payload(registry)
            return jsonify(
                {
                    **payload,
                    "venue": venue.model_dump(),
                    "personas": [p.model_dump() for p in venue.custom_personas],
                }
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 500

    @app.route("/api/venues/<key>", methods=["DELETE"])
    def api_delete_venue(key: str):
        with state_lock:
            if key in registry._builtin_venues and key not in registry._custom_venues:
                return (
                    jsonify({"ok": False, "error": f"기본 제공 프리셋 학술지('{key}')는 삭제할 수 없습니다."}),
                    400,
                )
            deleted = registry.delete_custom_venue(key)
            if not deleted:
                return jsonify({"ok": False, "error": f"커스텀 학술지를 찾을 수 없습니다: {key}"}), 404
            payload = _serialize_venues_payload(registry)
        return jsonify({**payload, "deleted_key": key})

    @app.route("/api/load_arxiv", methods=["POST"])
    def api_load_arxiv():
        body = request.get_json(silent=True) or {}
        arxiv_id = str(body.get("arxiv_id") or "").strip()
        if not arxiv_id:
            return jsonify({"ok": False, "error": "arXiv ID 또는 URL을 입력해 주세요."}), 400
        sid = _get_session_id(body)
        try:
            bundle = load_manuscript(arxiv_id=arxiv_id)
            sess = _get_session(sid)
            with state_lock:
                sess["bundle"] = bundle
                sess["last_report"] = None
                sess["last_venue_key"] = None
                sess["last_stage2_text"] = None
                sess["last_stage2_meta"] = None
            return jsonify(
                {
                    "ok": True,
                    "filename": bundle.filename,
                    "source_type": bundle.source_type,
                    "title": bundle.title,
                    "arxiv_id": bundle.arxiv_id,
                    "page_count": bundle.page_count,
                    "size_mb": bundle.file_size_mb,
                    "citations_count": len(bundle.citations),
                }
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 500

    @app.route("/api/upload_manuscript", methods=["POST"])
    def api_upload_manuscript():
        uploaded = request.files.get("file")
        if not uploaded or not uploaded.filename:
            return jsonify({"ok": False, "error": "논문 파일(.pdf, .tex, .md)을 선택해 주세요."}), 400
        filename = uploaded.filename
        raw_bytes = uploaded.read()
        if not raw_bytes:
            return jsonify({"ok": False, "error": "업로드된 파일이 비어 있습니다."}), 400

        bib_uploaded = request.files.get("bib_file")
        bibtex_text = ""
        if bib_uploaded and bib_uploaded.filename:
            bibtex_text = bib_uploaded.read().decode("utf-8", errors="replace")

        ext = Path(filename).suffix.lower()
        source_type = None
        if ext == ".pdf":
            source_type = "pdf"
        elif ext == ".tex":
            source_type = "latex"
        elif ext in (".md", ".markdown", ".txt"):
            source_type = "markdown"
        else:
            return (
                jsonify({"ok": False, "error": f"지원하지 않는 파일 확장자입니다: {ext} (.pdf, .tex, .md 지원)"}),
                400,
            )

        sid = _get_session_id()
        try:
            bundle = load_manuscript(
                raw_bytes=raw_bytes,
                filename=filename,
                source_type=source_type,  # type: ignore[arg-type]
                bibtex_text=bibtex_text,
            )
            sess = _get_session(sid)
            with state_lock:
                sess["bundle"] = bundle
                sess["last_report"] = None
                sess["last_venue_key"] = None
                sess["last_stage2_text"] = None
                sess["last_stage2_meta"] = None
            return jsonify(
                {
                    "ok": True,
                    "filename": bundle.filename,
                    "source_type": bundle.source_type,
                    "title": bundle.title,
                    "page_count": bundle.page_count,
                    "size_mb": bundle.file_size_mb,
                    "citations_count": len(bundle.citations),
                    "has_bibtex": bool(bundle.bibtex_text),
                    "latex_labels_count": len(bundle.latex_labels),
                }
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 500

    @app.route("/api/stage1", methods=["POST"])
    def api_stage1():
        body = request.get_json(silent=True) or {}
        sid = _get_session_id(body)
        sess = _get_session(sid)
        with state_lock:
            bundle: ManuscriptBundle | None = sess.get("bundle")
        if bundle is None:
            return (
                jsonify({"ok": False, "error": "먼저 논문(.pdf / .tex / .md)을 업로드하거나 arXiv 논문을 불러와 주세요."}),
                400,
            )

        venue_key = str(body.get("venue_key") or "").strip()
        if not venue_key:
            venues = registry.list_venues()
            venue_key = venues[0].key if venues else "neurips_icml"
        check_urls = bool(body.get("check_urls", True))
        check_citations = bool(body.get("check_citations", True))
        check_tables = bool(body.get("check_tables", True))
        max_citations = int(body.get("max_citations", 35))

        try:
            cfg = _build_provider_config(body)
            registry.get_venue(venue_key)
            report = run_stage1_screening(
                bundle,
                venue_key,
                cfg,
                registry,
                check_urls=check_urls,
                check_citations=check_citations,
                check_tables=check_tables,
                max_citations=max_citations,
            )
            mermaid_graph = build_review_graph().to_mermaid()
            with state_lock:
                sess["last_report"] = report
                sess["last_venue_key"] = venue_key
                sess["last_stage2_text"] = None
                sess["last_stage2_meta"] = None
            report_dict = report.model_dump()
            report_dict["mermaid_graph"] = mermaid_graph
            return jsonify(
                {
                    "ok": True,
                    "report": report_dict,
                    "mermaid_graph": mermaid_graph,
                }
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 500

    @app.route("/api/stage2/start", methods=["POST"])
    def api_stage2_start():
        body = request.get_json(silent=True) or {}
        sid = _get_session_id(body)
        sess = _get_session(sid)
        with state_lock:
            bundle: ManuscriptBundle | None = sess.get("bundle")
            last_report: Stage1Report | None = sess.get("last_report")
            last_venue_key: str | None = sess.get("last_venue_key")

        if bundle is None or last_report is None:
            return jsonify({"ok": False, "error": "먼저 Stage 1 심사를 실행해 주세요."}), 400

        mode = str(body.get("mode") or body.get("action_mode") or "critique").strip().lower()
        if mode not in ("critique", "full_review", "rebuttal", "checklist", "revision", "cover_letter", "persona"):
            return jsonify({"ok": False, "error": f"지원하지 않는 Stage 2 모드입니다: {mode}"}), 400

        focus = str(body.get("focus") or body.get("target_focus") or "auto_weakest").strip()
        question = str(body.get("question") or body.get("user_question") or "").strip()
        lang = _normalize_lang(body.get("lang"))
        raw_pids = body.get("persona_ids")
        persona_ids = [str(p).strip() for p in raw_pids if str(p).strip()] if isinstance(raw_pids, list) else None
        venue_key = str(body.get("venue_key") or last_venue_key or last_report.venue_key).strip()

        try:
            cfg = _build_provider_config(body)
            resolve_api_key(cfg)
            registry.get_venue(venue_key)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

        job_id = uuid.uuid4().hex[:12]
        started_at = time.time()
        with jobs_lock:
            stage2_jobs[job_id] = {
                "status": "running",
                "text": "",
                "chunks_count": 0,
                "error": None,
                "started_at": started_at,
                "finished_at": None,
            }

        def _worker() -> None:
            parts: list[str] = []
            try:
                for chunk in stream_stage2_review(
                    bundle,
                    last_report,
                    venue_key,
                    mode,
                    persona_ids,
                    cfg,
                    registry,
                    user_question=question,
                    target_focus=focus,
                    lang=lang,
                ):
                    if not chunk:
                        continue
                    parts.append(chunk)
                    with jobs_lock:
                        job = stage2_jobs.get(job_id)
                        if job is not None:
                            job["text"] = "".join(parts)
                            job["chunks_count"] = len(parts)
                empty_msg = "(Empty model response.)" if lang == "en" else "(모델 응답 텍스트가 비어 있습니다.)"
                final_text = "".join(parts).strip() or empty_msg
                with jobs_lock:
                    job = stage2_jobs.get(job_id)
                    if job is not None:
                        job["text"] = final_text
                        job["status"] = "done"
                        job["finished_at"] = time.time()
                with state_lock:
                    sess["last_stage2_text"] = final_text
                    sess["last_stage2_meta"] = {
                        "mode": mode,
                        "provider": cfg.provider,
                        "model": cfg.stage2_model,
                        "focus": focus,
                        "lang": lang,
                    }
            except Exception as exc:
                with jobs_lock:
                    job = stage2_jobs.get(job_id)
                    if job is not None:
                        job["status"] = "error"
                        job["error"] = f"{type(exc).__name__}: {exc}"
                        job["finished_at"] = time.time()

        threading.Thread(target=_worker, daemon=True).start()
        return jsonify({"ok": True, "job_id": job_id})

    @app.route("/api/stage2/status/<job_id>", methods=["GET"])
    def api_stage2_status(job_id: str):
        with jobs_lock:
            job = stage2_jobs.get(job_id)
            if job is None:
                return jsonify({"ok": False, "error": f"Stage 2 작업을 찾을 수 없습니다: {job_id}"}), 404
            end_t = job["finished_at"] or time.time()
            elapsed = round(max(0.0, end_t - job["started_at"]), 2)
            return jsonify(
                {
                    "ok": True,
                    "job_id": job_id,
                    "status": job["status"],
                    "text": job["text"],
                    "chunks_count": job["chunks_count"],
                    "elapsed_sec": elapsed,
                    "error": job["error"],
                }
            )

    @app.route("/api/journal_guidelines", methods=["POST"])
    def api_journal_guidelines():
        body = request.get_json(silent=True) or {}
        venue_key = str(body.get("venue_key") or "").strip()
        lang = _normalize_lang(body.get("lang"))
        try:
            venue = registry.get_venue(venue_key)
            cfg = _build_provider_config(body)
            guidelines = fetch_online_guidelines(venue.name, cfg, lang=lang)
            return jsonify(
                {
                    "ok": True,
                    "venue_key": venue.key,
                    "venue_name": venue.name,
                    "provider": cfg.provider,
                    "model_name": cfg.stage2_model,
                    "guidelines": guidelines,
                }
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 500

    @app.route("/api/upgrade_bibtex", methods=["POST"])
    def api_upgrade_bibtex():
        body = request.get_json(silent=True) or {}
        sid = _get_session_id(body)
        sess = _get_session(sid)
        with state_lock:
            bundle: ManuscriptBundle | None = sess.get("bundle")
            last_report: Stage1Report | None = sess.get("last_report")

        bibtex_text = ""
        bib_uploaded = request.files.get("bib_file")
        if bib_uploaded and bib_uploaded.filename:
            bibtex_text = bib_uploaded.read().decode("utf-8", errors="replace")
        elif isinstance(body.get("bibtex_text"), str) and body["bibtex_text"].strip():
            bibtex_text = str(body["bibtex_text"])
        elif bundle is not None and bundle.bibtex_text:
            bibtex_text = bundle.bibtex_text

        if not bibtex_text.strip():
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "업그레이드할 BibTeX(.bib) 텍스트 또는 업로드된 참고문헌 파일이 없습니다.",
                    }
                ),
                400,
            )

        raw_max = body.get("max_citations") or (request.form.get("max_citations") if request.form else None) or 100
        try:
            max_citations = max(1, min(500, int(raw_max)))
        except (TypeError, ValueError):
            max_citations = 100

        try:
            reused = False
            if (
                bundle is not None
                and bundle.bibtex_text
                and bundle.bibtex_text == bibtex_text
                and last_report is not None
                and last_report.harness_report.citation_audit.total_checked > 0
                and last_report.harness_report.citation_audit.skipped_count == 0
            ):
                audit_report = last_report.harness_report.citation_audit
                upgraded_bib, diffs = upgrade_bibtex_text(bibtex_text, audit_report)
                reused = True
            else:
                upgraded_bib, diffs, audit_report = audit_and_upgrade_bibtex(
                    bibtex_text,
                    max_entries=max_citations,
                )
            return jsonify(
                {
                    "ok": True,
                    "reused_session_audit": reused,
                    "upgraded_bibtex": upgraded_bib,
                    "upgraded_count": len(diffs),
                    "diffs": [d.model_dump() for d in diffs],
                    "citation_audit": audit_report.model_dump(),
                }
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 500

    @app.route("/api/export_markdown", methods=["POST", "GET"])
    def api_export_markdown():
        body = request.get_json(silent=True) or {} if request.method == "POST" else {}
        sid = _get_session_id(body)
        sess = _get_session(sid)
        with state_lock:
            bundle: ManuscriptBundle | None = sess.get("bundle")
            last_report: Stage1Report | None = sess.get("last_report")
            last_stage2_text: str | None = sess.get("last_stage2_text")
            last_stage2_meta: dict[str, Any] = dict(sess.get("last_stage2_meta") or {})

        if bundle is None or last_report is None:
            return jsonify({"ok": False, "error": "내보낼 Stage 1 심사 결과가 없습니다."}), 400

        stage2_override = body.get("stage2_markdown")
        stage2_text = str(stage2_override) if stage2_override else last_stage2_text
        raw_lang = body.get("lang") or request.args.get("lang") or last_stage2_meta.get("lang") or "ko"
        lang = _normalize_lang(raw_lang)
        venue = registry.get_venue(last_report.venue_key)
        md_text = export_review_markdown(
            bundle,
            last_report,
            stage2_text,
            venue,
            stage2_mode=str(last_stage2_meta.get("mode") or "critique"),
            stage2_model=str(last_stage2_meta.get("model") or ""),
            lang=lang,
        )
        safe_venue = re.sub(r"[^a-zA-Z0-9_-]+", "_", venue.key)
        filename = f"paper_review_{safe_venue}.md"
        return Response(
            md_text,
            mimetype="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return app
