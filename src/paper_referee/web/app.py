"""Flask application factory and REST/async-polling APIs for Paper Referee."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any
import uuid

from flask import Flask, Response, jsonify, render_template, request

from ..citations import audit_and_upgrade_bibtex, upgrade_bibtex_text
from ..exporter import export_review_markdown, format_revision_diff_markdown
from ..harness import load_manuscript
from ..models import (
    ManuscriptBundle,
    ProviderConfig,
    RevisionDiffReport,
    STAGE2_ACTION_MODES,
    Stage1Report,
)
from ..providers import (
    PROVIDER_CATALOG,
    fetch_online_guidelines,
    list_available_models,
    resolve_api_key,
)
from ..revision import compare_manuscript_revisions, stream_rebuttal_verification
from ..venues import VenueRegistry, synthesize_custom_venue
from ..workflow import build_review_graph, run_stage1_screening, stream_stage2_review

WEB_DIR = Path(__file__).resolve().parent

_GOOGLE_KEY_PREFIX = "AI" + "za"
_SECRET_USERINFO_RE = re.compile(r"(://)([^/\s@'\"<>()\[\]]+)@")
_SECRET_QUERY_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])((?:api[_-]?key|access[_-]?token|auth[_-]?token|key|token|secret|password)\s*=\s*)([^&\s'\"#;,)]+)"
)
_SECRET_BEARER_RE = re.compile(r"(?i)(Bearer\s+)([^\s'\"#,;)]+)")
_SECRET_SK_RE = re.compile(r"\bsk-[A-Za-z0-9._-]{4,}")
_SECRET_GOOGLE_RE = re.compile(r"\b" + _GOOGLE_KEY_PREFIX + r"[0-9A-Za-z_-]{4,}")


def _sanitize_text(text: str) -> str:
    cleaned = _SECRET_USERINFO_RE.sub(r"\1***@", text)
    cleaned = _SECRET_QUERY_RE.sub(r"\1***", cleaned)
    cleaned = _SECRET_BEARER_RE.sub(r"\1***", cleaned)
    cleaned = _SECRET_SK_RE.sub("***", cleaned)
    cleaned = _SECRET_GOOGLE_RE.sub("***", cleaned)
    return cleaned


def _sanitize_exception_message(exc: Exception) -> str:
    return f"{type(exc).__name__}: {_sanitize_text(str(exc))}"


def _parse_max_citations(raw: Any, default: int = 35, maximum: int = 500) -> int:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if isinstance(raw, bool):
        raise ValueError(f"max_citations must be an integer between 0 and {maximum}.")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            raise ValueError(f"max_citations must be an integer between 0 and {maximum}.")
        val = int(raw)
    elif isinstance(raw, str):
        s = raw.strip()
        if not re.fullmatch(r"[+-]?\d+", s):
            raise ValueError(f"max_citations must be an integer between 0 and {maximum}.")
        val = int(s)
    else:
        raise ValueError(f"max_citations must be an integer between 0 and {maximum}.")
    if val < 0 or val > maximum:
        raise ValueError(f"max_citations must be an integer between 0 and {maximum}.")
    return val


def _get_json_body(
    *,
    allow_form: bool = False,
) -> tuple[dict[str, Any] | None, tuple[Any, int] | None]:
    if allow_form and request.mimetype in ("multipart/form-data", "application/x-www-form-urlencoded"):
        return {}, None
    raw_bytes = request.get_data(cache=True)
    if not raw_bytes:
        return {}, None
    try:
        parsed = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None, (jsonify({"ok": False, "error": "유효한 JSON 요청 본문이 필요합니다."}), 400)
    if not isinstance(parsed, dict):
        return None, (jsonify({"ok": False, "error": "JSON 요청 본문은 객체({}) 형식이어야 합니다."}), 400)
    return parsed, None


def _normalize_lang(raw: Any) -> str:
    return "en" if str(raw or "").strip().lower().startswith("en") else "ko"


def _parse_bool(raw: Any, default: bool = True) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    low = str(raw).strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off", ""):
        return False
    return default


def _detect_upload_source_type(filename: str) -> str | None:
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return "pdf"
    if ext == ".tex":
        return "latex"
    if ext in (".md", ".markdown", ".txt"):
        return "markdown"
    return None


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
                    "stage1_gen": 0,
                    "revision_base_bundle": None,
                    "revision_revised_bundle": None,
                    "revision_diff": None,
                    "revision_verification_text": None,
                    "revision_meta": None,
                    "revision_gen": 0,
                }
            return sessions[sid]

    # Expose registry cleanly for tests / callers
    app.extensions["venue_registry"] = registry

    @app.errorhandler(413)
    def handle_request_entity_too_large(_exc: Any):
        return (
            jsonify({"ok": False, "error": "업로드 파일 크기가 허용 한도(55 MB)를 초과했습니다."}),
            413,
        )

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
        body, err = _get_json_body()
        if err is not None or body is None:
            return err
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
            return jsonify({"ok": False, "error": _sanitize_text(str(exc))}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": _sanitize_exception_message(exc)}), 500

    @app.route("/api/venues", methods=["GET"])
    def api_venues():
        with state_lock:
            return jsonify(_serialize_venues_payload(registry))

    @app.route("/api/venues/synthesize", methods=["POST"])
    def api_venues_synthesize():
        body, err = _get_json_body()
        if err is not None or body is None:
            return err
        journal_name = str(body.get("journal_name") or "").strip()
        if not journal_name:
            return jsonify({"ok": False, "error": "합성할 학술지 또는 학회 이름을 입력해 주세요."}), 400
        try:
            cfg = _build_provider_config(body)
            # Validate API key up-front before external calls
            resolve_api_key(cfg)
            venue = synthesize_custom_venue(journal_name, cfg, registry=None, save=False)
            with state_lock:
                venue = registry.add_custom_venue(venue, venue.custom_personas, persist=True)
                payload = _serialize_venues_payload(registry)
            return jsonify(
                {
                    **payload,
                    "venue": venue.model_dump(),
                    "personas": [p.model_dump() for p in venue.custom_personas],
                }
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": _sanitize_text(str(exc))}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": _sanitize_exception_message(exc)}), 500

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
        body, err = _get_json_body()
        if err is not None or body is None:
            return err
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
                sess["stage1_gen"] = int(sess.get("stage1_gen", 0)) + 1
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
            return jsonify({"ok": False, "error": _sanitize_text(str(exc))}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": _sanitize_exception_message(exc)}), 500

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
        source_type = _detect_upload_source_type(filename)
        if source_type is None:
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
                sess["stage1_gen"] = int(sess.get("stage1_gen", 0)) + 1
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
            return jsonify({"ok": False, "error": _sanitize_text(str(exc))}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": _sanitize_exception_message(exc)}), 500

    @app.route("/api/stage1", methods=["POST"])
    def api_stage1():
        body, err = _get_json_body()
        if err is not None or body is None:
            return err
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
            with state_lock:
                venues = registry.list_venues()
            venue_key = venues[0].key if venues else "neurips_icml"
        check_urls = _parse_bool(body.get("check_urls"), True)
        check_citations = _parse_bool(body.get("check_citations"), True)
        check_tables = _parse_bool(body.get("check_tables"), True)
        check_compliance = _parse_bool(body.get("check_compliance"), True)
        double_blind = _parse_bool(body.get("double_blind"), True)

        try:
            max_citations = _parse_max_citations(body.get("max_citations"), default=35)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

        try:
            cfg = _build_provider_config(body)
            with state_lock:
                registry.get_venue(venue_key)
            report = run_stage1_screening(
                bundle,
                venue_key,
                cfg,
                registry,
                check_urls=check_urls,
                check_citations=check_citations,
                check_tables=check_tables,
                check_compliance=check_compliance,
                double_blind=double_blind,
                max_citations=max_citations,
            )
            mermaid_graph = build_review_graph().to_mermaid()
            with state_lock:
                sess["last_report"] = report
                sess["last_venue_key"] = venue_key
                sess["last_stage2_text"] = None
                sess["last_stage2_meta"] = None
                sess["stage1_gen"] = int(sess.get("stage1_gen", 0)) + 1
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
            return jsonify({"ok": False, "error": _sanitize_text(str(exc))}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": _sanitize_exception_message(exc)}), 500

    @app.route("/api/stage2/start", methods=["POST"])
    def api_stage2_start():
        body, err = _get_json_body()
        if err is not None or body is None:
            return err
        sid = _get_session_id(body)
        sess = _get_session(sid)
        with state_lock:
            bundle: ManuscriptBundle | None = sess.get("bundle")
            last_report: Stage1Report | None = sess.get("last_report")
            last_venue_key: str | None = sess.get("last_venue_key")
            expected_gen: int = int(sess.get("stage1_gen", 0))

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
            with state_lock:
                registry.get_venue(venue_key)
        except ValueError as exc:
            return jsonify({"ok": False, "error": _sanitize_text(str(exc))}), 400

        job_id = uuid.uuid4().hex[:12]
        started_at = time.time()
        with jobs_lock:
            stage2_jobs[job_id] = {
                "session_id": sid,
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
                    if sess.get("stage1_gen") == expected_gen:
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
                        job["error"] = _sanitize_exception_message(exc)
                        job["finished_at"] = time.time()

        threading.Thread(target=_worker, daemon=True).start()
        return jsonify({"ok": True, "job_id": job_id})

    @app.route("/api/stage2/status/<job_id>", methods=["GET"])
    def api_stage2_status(job_id: str):
        sid = _get_session_id()
        with jobs_lock:
            job = stage2_jobs.get(job_id)
            if job is None or job.get("session_id") != sid:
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
        body, err = _get_json_body()
        if err is not None or body is None:
            return err
        venue_key = str(body.get("venue_key") or "").strip()
        lang = _normalize_lang(body.get("lang"))
        try:
            with state_lock:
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
            return jsonify({"ok": False, "error": _sanitize_text(str(exc))}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": _sanitize_exception_message(exc)}), 500

    @app.route("/api/upgrade_bibtex", methods=["POST"])
    def api_upgrade_bibtex():
        body, err = _get_json_body(allow_form=True)
        if err is not None or body is None:
            return err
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

        if "max_citations" in body:
            raw_max: Any = body["max_citations"]
        elif request.form and "max_citations" in request.form:
            raw_max = request.form.get("max_citations")
        else:
            raw_max = None
        try:
            max_citations = _parse_max_citations(raw_max, default=100)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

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
            return jsonify({"ok": False, "error": _sanitize_text(str(exc))}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": _sanitize_exception_message(exc)}), 500

    @app.route("/api/export_markdown", methods=["POST", "GET"])
    def api_export_markdown():
        if request.method == "POST":
            body, err = _get_json_body()
            if err is not None or body is None:
                return err
        else:
            body = {}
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
        try:
            with state_lock:
                venue = registry.get_venue(last_report.venue_key)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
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

    @app.route("/api/revision/compare", methods=["POST"])
    def api_revision_compare():
        v1_file = request.files.get("v1_file")
        v2_file = request.files.get("v2_file")
        if not v1_file or not v1_file.filename or not v2_file or not v2_file.filename:
            return jsonify({"ok": False, "error": "기준 원고(v1)와 개정 원고(v2) 파일을 모두 선택해 주세요."}), 400

        v1_bytes = v1_file.read()
        v2_bytes = v2_file.read()
        if not v1_bytes or not v2_bytes:
            return jsonify({"ok": False, "error": "업로드된 v1 또는 v2 파일이 비어 있습니다."}), 400

        v1_src = _detect_upload_source_type(v1_file.filename)
        v2_src = _detect_upload_source_type(v2_file.filename)
        if v1_src is None or v2_src is None:
            return jsonify({"ok": False, "error": "지원하지 않는 파일 확장자입니다 (.pdf, .tex, .md 지원)."}), 400

        v1_bib_file = request.files.get("v1_bib")
        v2_bib_file = request.files.get("v2_bib")
        v1_bib_text = v1_bib_file.read().decode("utf-8", errors="replace") if (v1_bib_file and v1_bib_file.filename) else ""
        v2_bib_text = v2_bib_file.read().decode("utf-8", errors="replace") if (v2_bib_file and v2_bib_file.filename) else ""

        form = request.form
        venue_key = str(form.get("venue_key") or "").strip()
        if not venue_key:
            with state_lock:
                venues = registry.list_venues()
            venue_key = venues[0].key if venues else "neurips_icml"

        double_blind = _parse_bool(form.get("double_blind"), True)
        check_urls = _parse_bool(form.get("check_urls"), False)
        check_citations = _parse_bool(form.get("check_citations"), True)
        check_tables = _parse_bool(form.get("check_tables"), True)
        check_compliance = _parse_bool(form.get("check_compliance"), True)
        with_stage1 = _parse_bool(form.get("with_stage1"), False)
        raw_max = form.get("max_citations") if "max_citations" in form else None
        try:
            max_citations = _parse_max_citations(raw_max, default=35)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

        sid = _get_session_id()
        try:
            with state_lock:
                venue = registry.get_venue(venue_key)
            base_bundle = load_manuscript(
                raw_bytes=v1_bytes,
                filename=v1_file.filename,
                source_type=v1_src,  # type: ignore[arg-type]
                bibtex_text=v1_bib_text,
            )
            revised_bundle = load_manuscript(
                raw_bytes=v2_bytes,
                filename=v2_file.filename,
                source_type=v2_src,  # type: ignore[arg-type]
                bibtex_text=v2_bib_text,
            )

            base_stage1: Stage1Report | None = None
            revised_stage1: Stage1Report | None = None
            if with_stage1:
                cfg = _build_provider_config(dict(form))
                resolve_api_key(cfg)
                base_stage1 = run_stage1_screening(
                    base_bundle,
                    venue_key,
                    cfg,
                    registry,
                    check_urls=check_urls,
                    check_citations=check_citations,
                    check_tables=check_tables,
                    check_compliance=check_compliance,
                    double_blind=double_blind,
                    max_citations=max_citations,
                )
                revised_stage1 = run_stage1_screening(
                    revised_bundle,
                    venue_key,
                    cfg,
                    registry,
                    check_urls=check_urls,
                    check_citations=check_citations,
                    check_tables=check_tables,
                    check_compliance=check_compliance,
                    double_blind=double_blind,
                    max_citations=max_citations,
                )

            diff = compare_manuscript_revisions(
                base_bundle,
                revised_bundle,
                venue,
                base_stage1=base_stage1,
                revised_stage1=revised_stage1,
                check_urls=check_urls,
                check_citations=check_citations,
                check_tables=check_tables,
                check_compliance=check_compliance,
                double_blind=double_blind,
                max_citations=max_citations,
            )

            sess = _get_session(sid)
            with state_lock:
                sess["revision_base_bundle"] = base_bundle
                sess["revision_revised_bundle"] = revised_bundle
                sess["revision_diff"] = diff
                sess["revision_verification_text"] = None
                sess["revision_meta"] = {
                    "venue_key": venue.key,
                    "lang": _normalize_lang(form.get("lang")),
                }
                sess["revision_gen"] = int(sess.get("revision_gen", 0)) + 1
            return jsonify({"ok": True, "diff": diff.model_dump()})
        except ValueError as exc:
            return jsonify({"ok": False, "error": _sanitize_text(str(exc))}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": _sanitize_exception_message(exc)}), 500

    @app.route("/api/revision/verify_start", methods=["POST"])
    def api_revision_verify_start():
        body, err = _get_json_body()
        if err is not None or body is None:
            return err
        sid = _get_session_id(body)
        sess = _get_session(sid)
        with state_lock:
            base_bundle: ManuscriptBundle | None = sess.get("revision_base_bundle")
            revised_bundle: ManuscriptBundle | None = sess.get("revision_revised_bundle")
            diff_report: RevisionDiffReport | None = sess.get("revision_diff")
            rev_meta: dict[str, Any] = dict(sess.get("revision_meta") or {})
            expected_gen: int = int(sess.get("revision_gen", 0))

        if base_bundle is None or revised_bundle is None or diff_report is None:
            return jsonify({"ok": False, "error": "먼저 개정판 전후 비교(v1 vs v2)를 실행해 주세요."}), 400

        reviewer_comments = str(body.get("reviewer_comments") or "").strip()
        if not reviewer_comments:
            return jsonify({"ok": False, "error": "검증할 심사위원 코멘트를 입력해 주세요."}), 400
        author_rebuttal = str(body.get("author_rebuttal") or "").strip()
        lang = _normalize_lang(body.get("lang") or rev_meta.get("lang"))
        venue_key = str(body.get("venue_key") or rev_meta.get("venue_key") or diff_report.venue_key).strip()

        try:
            cfg = _build_provider_config(body)
            resolve_api_key(cfg)
            with state_lock:
                registry.get_venue(venue_key)
        except ValueError as exc:
            return jsonify({"ok": False, "error": _sanitize_text(str(exc))}), 400

        job_id = uuid.uuid4().hex[:12]
        started_at = time.time()
        with jobs_lock:
            stage2_jobs[job_id] = {
                "session_id": sid,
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
                for chunk in stream_rebuttal_verification(
                    base_bundle,
                    revised_bundle,
                    diff_report,
                    reviewer_comments=reviewer_comments,
                    author_rebuttal=author_rebuttal,
                    venue_key=venue_key,
                    config=cfg,
                    registry=registry,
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
                    if sess.get("revision_gen") == expected_gen:
                        sess["revision_verification_text"] = final_text
                        sess["revision_meta"] = {
                            "venue_key": venue_key,
                            "provider": cfg.provider,
                            "model": cfg.stage2_model,
                            "lang": lang,
                        }
            except Exception as exc:
                with jobs_lock:
                    job = stage2_jobs.get(job_id)
                    if job is not None:
                        job["status"] = "error"
                        job["error"] = _sanitize_exception_message(exc)
                        job["finished_at"] = time.time()

        threading.Thread(target=_worker, daemon=True).start()
        return jsonify({"ok": True, "job_id": job_id})

    @app.route("/api/revision/export_markdown", methods=["POST", "GET"])
    def api_revision_export_markdown():
        if request.method == "POST":
            body, err = _get_json_body()
            if err is not None or body is None:
                return err
        else:
            body = {}
        sid = _get_session_id(body)
        sess = _get_session(sid)
        with state_lock:
            diff_report: RevisionDiffReport | None = sess.get("revision_diff")
            verif_text: str | None = sess.get("revision_verification_text")
            rev_meta: dict[str, Any] = dict(sess.get("revision_meta") or {})

        if diff_report is None:
            return jsonify({"ok": False, "error": "내보낼 개정판 비교 결과가 없습니다."}), 400

        verif_override = body.get("verification_markdown")
        final_verif = str(verif_override) if verif_override else verif_text
        raw_lang = body.get("lang") or request.args.get("lang") or rev_meta.get("lang") or "ko"
        lang = _normalize_lang(raw_lang)
        md_text = format_revision_diff_markdown(
            diff_report,
            verification_markdown=final_verif,
            lang=lang,
        )
        safe_venue = re.sub(r"[^a-zA-Z0-9_-]+", "_", diff_report.venue_key)
        filename = f"revision_diff_{safe_venue}.md"
        return Response(
            md_text,
            mimetype="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return app
