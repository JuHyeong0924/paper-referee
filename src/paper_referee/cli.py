"""Command-line interface for Paper Referee (`serve`, `audit`, `upgrade-bib`, `add-venue`, `review`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from .citations import audit_and_upgrade_bibtex, upgrade_bibtex_text
from .exporter import (
    _WORD_STATUS_EN,
    export_review_markdown,
    format_citation_audit_markdown,
    format_harness_warnings_en,
    format_table_audit_markdown,
)
from .harness import inspect_manuscript_harness, load_manuscript
from .models import ProviderConfig
from .providers import PROVIDER_CATALOG
from .venues import VenueRegistry, synthesize_custom_venue
from .workflow import run_stage1_screening, stream_stage2_review


def _build_provider_config(args: argparse.Namespace) -> ProviderConfig:
    provider = args.provider
    meta = PROVIDER_CATALOG[provider]
    stage1_model = getattr(args, "stage1_model", None) or str(meta["stage1_default"])
    stage2_model = getattr(args, "stage2_model", None) or getattr(args, "model", None) or str(meta["stage2_default"])
    return ProviderConfig(
        provider=provider,
        stage1_model=stage1_model,
        stage2_model=stage2_model,
        api_key=getattr(args, "api_key", None),
        base_url=getattr(args, "base_url", None),
    )


def _cmd_serve(args: argparse.Namespace) -> int:
    from .web.app import create_app

    app = create_app()
    app.run(host=args.host, port=args.port, debug=args.debug)
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    if not args.input and not args.arxiv:
        print("Error: Provide either a local manuscript path or `--arxiv <id>`.", file=sys.stderr)
        return 2

    registry = VenueRegistry(custom_store_path=args.custom_store)
    venue = registry.get_venue(args.venue)
    bundle = load_manuscript(
        path=args.input,
        bibtex_path=args.bib,
        arxiv_id=args.arxiv,
    )
    report = inspect_manuscript_harness(
        bundle,
        venue,
        check_urls=not args.no_urls,
        check_citations=not args.no_citations,
        check_tables=not args.no_tables,
        max_citations=args.max_citations,
    )

    ca = report.citation_audit
    ta = report.table_audit
    is_en = str(args.lang or "").strip().lower().startswith("en")
    wc_status = _WORD_STATUS_EN.get(report.word_count_status, report.word_count_status) if is_en else report.word_count_status
    display_warnings = format_harness_warnings_en(report) if is_en else list(report.warnings)

    summary_lines = [
        f"Title: {report.extracted_title}",
        f"Source: {report.source_type} ({bundle.filename or bundle.arxiv_id})",
        f"Target Venue: {venue.name}",
        f"Abstract Words: {report.abstract_word_count} / max {report.abstract_max_words} (exceeded={report.abstract_exceeded})",
        f"Body Words: {report.body_word_count} (recommended {report.recommended_word_range[0]}-{report.recommended_word_range[1]}, status={wc_status})",
        f"Total Words: {report.total_word_count} | Pages: {report.page_count} | Size: {report.file_size_mb} MB",
        f"Unreferenced LaTeX Labels: {len(report.unreferenced_labels)} ({', '.join(report.unreferenced_labels) or 'none'})",
        f"External URLs: {len(report.external_urls)}",
        (
            f"Citation Audit: extracted={ca.total_extracted}, checked={ca.total_checked}, "
            f"verified={ca.verified_count}, retracted={ca.retracted_count}, "
            f"metadata_mismatch={ca.metadata_mismatch_count}, unverified={ca.unverified_count}, "
            f"upgradable={ca.upgradable_count}"
        ),
        (
            f"Table Audit: parsed={ta.tables_parsed}, audited={ta.tables_audited}, "
            f"issues={ta.issue_count} (format_limited={ta.format_limited})"
        ),
        f"Warnings: {len(display_warnings)}",
    ]
    for w in display_warnings:
        summary_lines.append(f"  - {w}")

    print("\n".join(summary_lines))

    if args.upgrade_bib:
        up_out = Path(args.upgrade_bib)
        if not bundle.bibtex_text:
            print("Warning: No BibTeX content loaded; skipping `--upgrade-bib` output.", file=sys.stderr)
        else:
            upgraded_bib, diffs = upgrade_bibtex_text(bundle.bibtex_text, ca)
            up_out.parent.mkdir(parents=True, exist_ok=True)
            up_out.write_text(upgraded_bib, encoding="utf-8")
            print(f"Upgraded {len(diffs)} BibTeX entr{'y' if len(diffs) == 1 else 'ies'} -> {up_out}")

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if out_path.suffix.lower() == ".json":
            out_path.write_text(
                json.dumps(report.model_dump(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        else:
            md_content = "\n\n".join(
                [
                    f"# Manuscript Harness & Citation Audit ({venue.name})",
                    "\n".join(f"- {ln}" for ln in summary_lines if not ln.startswith("  -")),
                    format_citation_audit_markdown(ca, lang=args.lang),
                    format_table_audit_markdown(ta, lang=args.lang),
                ]
            )
            out_path.write_text(md_content + "\n", encoding="utf-8")
        print(f"Saved audit report to {out_path}")
    return 0


def _cmd_upgrade_bib(args: argparse.Namespace) -> int:
    bib_path = Path(args.bib_path)
    if not bib_path.is_file():
        print(f"Error: BibTeX file not found: {bib_path}", file=sys.stderr)
        return 2

    raw_bib = bib_path.read_text(encoding="utf-8", errors="replace")
    upgraded_bib, diffs, audit_report = audit_and_upgrade_bibtex(
        raw_bib,
        max_entries=args.max_citations,
    )

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(upgraded_bib, encoding="utf-8")
        print(
            f"Checked {audit_report.total_checked} entries | "
            f"Upgraded {len(diffs)} preprint(s) -> {out_path}"
        )
        for d in diffs:
            print(
                f"  - [{d.key}] @{d.old_entry_type} -> @{d.new_entry_type} | "
                f"{d.published_venue} ({d.published_year or '?'}) | DOI: {d.published_doi}"
            )
    else:
        print(upgraded_bib)

    if args.json:
        json_path = Path(args.json)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "source": str(bib_path),
            "total_extracted": audit_report.total_extracted,
            "total_checked": audit_report.total_checked,
            "upgraded_count": len(diffs),
            "diffs": [d.model_dump() for d in diffs],
            "citation_audit": audit_report.model_dump(),
        }
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Saved upgrade diff JSON to {json_path}", file=sys.stderr if not args.out else sys.stdout)
    return 0


def _cmd_add_venue(args: argparse.Namespace) -> int:
    registry = VenueRegistry(custom_store_path=args.custom_store)
    config = _build_provider_config(args)
    venue = synthesize_custom_venue(
        args.journal_name,
        config,
        registry=registry,
        save=not args.no_save,
    )
    print(f"Synthesized Venue: {venue.name} (key={venue.key})")
    print(f"Publisher: {venue.publisher or 'N/A'} | ISSN: {venue.issn or 'N/A'} | Evidence: {venue.evidence_source}")
    print(f"Word Limits: abstract<={venue.abstract_word_limit}, body={venue.word_limit_min}-{venue.word_limit_max}")
    print(f"Personas ({len(venue.custom_personas)}):")
    for p in venue.custom_personas:
        print(f"  - [{p.id}] {p.name} ({p.role}, {p.strictness}): {p.focus}")
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(venue.model_dump(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"Saved synthesized VenueSpec JSON to {out_path}")
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    if not args.input and not args.arxiv:
        print("Error: Provide either a local manuscript path or `--arxiv <id>`.", file=sys.stderr)
        return 2

    registry = VenueRegistry(custom_store_path=args.custom_store)
    venue = registry.get_venue(args.venue)
    config = _build_provider_config(args)
    bundle = load_manuscript(
        path=args.input,
        bibtex_path=args.bib,
        arxiv_id=args.arxiv,
    )

    stage1 = run_stage1_screening(
        bundle,
        args.venue,
        config,
        registry,
        check_urls=not args.no_urls,
        check_citations=not args.no_citations,
        max_citations=args.max_citations,
    )
    print(
        f"[Stage 1] {venue.name} | Verdict: {stage1.verdict} ({stage1.overall_score}/100, conf={stage1.confidence:.2f}) | "
        f"Scope fit: {stage1.venue_scope_fit_prob:.0%} | Elapsed: {stage1.stage1_elapsed_sec}s"
    )

    stage2_chunks: list[str] = []
    if not args.skip_stage2:
        persona_ids = [p.strip() for p in args.personas.split(",") if p.strip()] if args.personas else None
        for chunk in stream_stage2_review(
            bundle,
            stage1,
            args.venue,
            args.mode,
            persona_ids,
            config,
            registry,
            user_question=args.question or "",
            target_focus=args.focus,
            lang=args.lang,
        ):
            stage2_chunks.append(chunk)
    stage2_md = "".join(stage2_chunks).strip()

    full_md = export_review_markdown(
        bundle,
        stage1,
        stage2_md or None,
        venue,
        stage2_mode=args.mode,
        stage2_model=config.stage2_model,
        lang=args.lang,
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(full_md, encoding="utf-8")
        print(f"Saved full review report to {out_path}")
    else:
        print(full_md)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="paper-referee",
        description="Paper Referee: 2-Tier multi-provider academic peer review & citation auditing CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # serve
    p_serve = sub.add_parser("serve", help="Launch the Paper Referee Flask web server.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=7860)
    p_serve.add_argument("--debug", action="store_true")
    p_serve.set_defaults(func=_cmd_serve)

    # audit
    p_audit = sub.add_parser("audit", help="Run deterministic harness + citation/retraction + table audit.")
    p_audit.add_argument("input", nargs="?", help="Path to local .pdf, .tex, or .md manuscript.")
    p_audit.add_argument("--arxiv", help="arXiv paper ID or URL (e.g., 2305.10601).")
    p_audit.add_argument("--bib", help="Optional path to BibTeX (.bib) file.")
    p_audit.add_argument("--venue", default="neurips_icml", help="Target venue key.")
    p_audit.add_argument("--custom-store", default=None, help="Optional custom venues JSON store path.")
    p_audit.add_argument("--no-urls", action="store_true", help="Skip external URL reachability checks.")
    p_audit.add_argument("--no-citations", action="store_true", help="Skip OpenAlex/CrossRef citation checks.")
    p_audit.add_argument("--no-tables", action="store_true", help="Skip deterministic table & statistical audit.")
    p_audit.add_argument("--max-citations", type=int, default=35)
    p_audit.add_argument(
        "--upgrade-bib",
        default=None,
        help="Optional output .bib path to write deterministically upgraded preprint citations.",
    )
    p_audit.add_argument(
        "--lang",
        choices=("en", "ko"),
        default="ko",
        help="Output language for Markdown reports (en or ko).",
    )
    p_audit.add_argument("--out", help="Optional output path (.json or .md).")
    p_audit.set_defaults(func=_cmd_audit)

    # upgrade-bib
    p_up = sub.add_parser(
        "upgrade-bib",
        help="Upgrade arXiv/preprint BibTeX entries to confirmed peer-reviewed published versions.",
    )
    p_up.add_argument("bib_path", help="Path to input BibTeX (.bib) file.")
    p_up.add_argument("--out", default=None, help="Optional output .bib path (prints to stdout if omitted).")
    p_up.add_argument("--max-citations", type=int, default=100)
    p_up.add_argument("--json", default=None, help="Optional path to save upgrade diffs and audit JSON.")
    p_up.set_defaults(func=_cmd_upgrade_bib)

    # add-venue
    p_add = sub.add_parser("add-venue", help="Synthesize and register a custom journal with 4 bespoke personas.")
    p_add.add_argument("journal_name", help="Target journal or conference name (e.g., 'Journal of Operations Management').")
    p_add.add_argument("--provider", choices=tuple(PROVIDER_CATALOG.keys()), default="gemini")
    p_add.add_argument("--model", default=None, help="Override synthesis model ID.")
    p_add.add_argument("--api-key", default=None)
    p_add.add_argument("--base-url", default=None)
    p_add.add_argument("--custom-store", default=None)
    p_add.add_argument("--no-save", action="store_true", help="Do not persist to custom_venues.json.")
    p_add.add_argument("--out", help="Optional output JSON path.")
    p_add.set_defaults(func=_cmd_add_venue)

    # review
    p_rev = sub.add_parser("review", help="Run headless Stage 1 + Stage 2 peer review and export Markdown.")
    p_rev.add_argument("input", nargs="?", help="Path to local .pdf, .tex, or .md manuscript.")
    p_rev.add_argument("--arxiv", help="arXiv paper ID or URL.")
    p_rev.add_argument("--bib", help="Optional path to BibTeX (.bib) file.")
    p_rev.add_argument("--venue", default="neurips_icml")
    p_rev.add_argument("--custom-store", default=None)
    p_rev.add_argument("--provider", choices=tuple(PROVIDER_CATALOG.keys()), default="gemini")
    p_rev.add_argument("--stage1-model", default=None)
    p_rev.add_argument("--stage2-model", default=None)
    p_rev.add_argument("--api-key", default=None)
    p_rev.add_argument("--base-url", default=None)
    p_rev.add_argument("--mode", choices=("critique", "rebuttal", "checklist", "cover_letter", "persona"), default="critique")
    p_rev.add_argument("--personas", default="", help="Comma-separated persona IDs for targeted review.")
    p_rev.add_argument("--focus", default="auto_weakest")
    p_rev.add_argument("--question", default="")
    p_rev.add_argument("--skip-stage2", action="store_true")
    p_rev.add_argument("--no-urls", action="store_true")
    p_rev.add_argument("--no-citations", action="store_true")
    p_rev.add_argument("--max-citations", type=int, default=35)
    p_rev.add_argument(
        "--lang",
        choices=("en", "ko"),
        default="ko",
        help="Output language for Stage 2 generation and Markdown export (en or ko).",
    )
    p_rev.add_argument("--out", help="Output Markdown path.")
    p_rev.set_defaults(func=_cmd_review)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
