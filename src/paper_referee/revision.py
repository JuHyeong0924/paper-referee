"""Deterministic v1 vs v2 manuscript revision comparison and LLM rebuttal fulfillment verification."""

from __future__ import annotations

from difflib import SequenceMatcher, unified_diff
import json
import re
from typing import Any, Iterator

import httpx

from .citations import (
    _PREPRINT_VENUE_RE,
    _is_preprint_entry,
    _is_valid_published_doi,
    _normalize_title_for_compare,
    compute_title_similarity,
    normalize_doi,
)
from .harness import (
    SECTION_BUCKET_ORDER,
    _analyze_sections_and_words,
    _count_words,
    inspect_manuscript_harness,
)
from .models import (
    CitationAuditItem,
    CitationEntry,
    HarnessReport,
    ManuscriptBundle,
    PART_LABELS_EN,
    ProviderConfig,
    RevisionDiffReport,
    ScoreItemDelta,
    SectionRevisionDelta,
    Stage1Report,
    TableAuditIssue,
    VenueSpec,
)
from .providers import stream_text_feedback
from .venues import VenueRegistry

_WORD_TOKEN_RE = re.compile(r"[A-Za-z0-9가-힣]+")
_HAS_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff]")
_POSITIONAL_KEY_RE = re.compile(r"^(?:ref[_\-#]?\d+|\[\d+\]|\d+)$", flags=re.IGNORECASE)

_REVIEWER_HEADER_RE = re.compile(
    r"^(?:\[)?\s*"
    r"(?:(Reviewer|Referee|심사위원)\s*#?\s*"
    r"(\d+[A-Za-z]?|[A-Z](?=\s*(?:번)?\s*(?:\([^)\n]*\))?\s*(?:\])?\s*(?:[:\-–—]|$)))(?:\s*번)?|"
    r"(R\d+)(?=\s*(?:\([^)\n]*\))?\s*(?:\])?\s*(?:[:\-–—]|$))|"
    r"(Meta[\-\s]?Reviewer|Area\s+Chair|Associate\s+Editor|Editor))"
    r"\s*(?:\([^)\n]*\))?\s*(?:\])?\s*(?:[:\-–—]\s*(.*)|\s*)$",
    flags=re.IGNORECASE,
)
_SUBSECTION_LABEL_RE = re.compile(
    r"^(?:summary|strengths?|weaknesses?|questions?|comments?|concerns?|"
    r"major\s+(?:comments?|weaknesses?|concerns?|issues?|points?|revisions?)|"
    r"minor\s+(?:comments?|weaknesses?|concerns?|issues?|points?|revisions?)|"
    r"detailed\s+comments?|suggestions?|limitations?|ethics(?:\s+concerns?)?|"
    r"clarity|soundness|presentation|contribution|rating|confidence|overall\s+assessment|"
    r"요약|강점|약점|질문|주요\s*(?:코멘트|지적|약점)|세부\s*(?:코멘트|의견)|기타\s*의견)"
    r"\s*[:\-–—]?\s*$",
    flags=re.IGNORECASE,
)
_TAGGED_POINT_RE = re.compile(
    r"^(?:[-*•]\s+)?(?:\*\*|__|\[)?\s*"
    r"((?:W|Q|C|M|P|Major|Minor|Weakness|Question|Comment|Concern|Point|Issue)\s*#?\s*\d+)"
    r"\s*(?:\*\*|__|\])?\s*[:.)\-–—]\s*(?:\*\*|__)?\s*(.+)$",
    flags=re.IGNORECASE,
)
_NUMBERED_POINT_RE = re.compile(
    r"^(?P<open>\*\*|__|\*)?"
    r"(?:\((\d+)\)|\[(\d+)\]|(\d+)[.)])"
    r"(?P<close>\*\*|__|\*)?\s+(.+)$"
)
_BULLET_POINT_RE = re.compile(r"^(?:[-*•])\s+(.+)$")


def _token_change_ratio(text_a: str, text_b: str) -> float:
    toks_a = _WORD_TOKEN_RE.findall((text_a or "").lower())
    toks_b = _WORD_TOKEN_RE.findall((text_b or "").lower())
    if not toks_a and not toks_b:
        return 0.0
    if not toks_a or not toks_b:
        return 1.0
    sim = SequenceMatcher(None, toks_a, toks_b).ratio()
    return round(max(0.0, min(1.0, 1.0 - sim)), 4)


def _sanitize_en_text(text: str, fallback: str = "Issue detected") -> str:
    raw = str(text or "")
    if not raw:
        return ""
    if not _HAS_HANGUL_RE.search(raw):
        return raw
    cleaned = _HAS_HANGUL_RE.sub("", raw)
    for _ in range(3):
        prev = cleaned
        cleaned = re.sub(r"`\s*`", "", cleaned)
        cleaned = re.sub(r"\(\s*['\"`.,;:/\-·]*\s*\)", "", cleaned)
        cleaned = re.sub(r"\[\s*['\"`.,;:/\-·]*\s*\]", "", cleaned)
        cleaned = re.sub(r"\(\s*[,;:\-·]+\s*", "(", cleaned)
        cleaned = re.sub(r"\s*[,;:\-·]+\s*\)", ")", cleaned)
        cleaned = re.sub(r"'\s*'", "", cleaned)
        cleaned = re.sub(r'"\s*"', "", cleaned)
        if cleaned == prev:
            break
    cleaned = re.sub(r"(?<!:)/{2,}", "/", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s*->\s*(?=\()", " ", cleaned)
    cleaned = re.sub(r"\s+([.,;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"([(\[{])\s+", r"\1", cleaned)
    cleaned = re.sub(r"\s+([)\]}])", r"\1", cleaned)
    cleaned = cleaned.strip(" :-·,;/->")
    if not cleaned or not re.search(r"[A-Za-z]", cleaned) or re.fullmatch(r"\.[A-Za-z0-9]+", cleaned):
        return fallback
    return cleaned


def _table_issue_sig(tiss: TableAuditIssue) -> str:
    """Build a collision-free deterministic signature key for a TableAuditIssue."""
    if tiss.column or tiss.row:
        return f"table:{tiss.issue_type}:{tiss.table_id}:{tiss.column}:{tiss.row}"
    if tiss.issue_type == "missing_dispersion":
        return f"table:missing_dispersion:{tiss.table_id}"
    detail = (tiss.detail_en or tiss.detail_ko or "").strip()
    if tiss.issue_type == "text_table_mismatch":
        m_pct = re.search(r"quotes\s+([0-9]+(?:\.[0-9]+)?%)", detail, flags=re.IGNORECASE)
        if not m_pct:
            m_pct = re.search(r"([0-9]+(?:\.[0-9]+)?%)", detail)
        if m_pct:
            return f"table:{tiss.issue_type}:{tiss.table_id}:{m_pct.group(1)}"
    elif tiss.issue_type == "impossible_significance":
        m_sig = re.search(
            r"n=(\d+).*?\b(one-sided|two-sided)\b.*?p\s*<\s*([0-9.eE+-]+)",
            detail,
            flags=re.IGNORECASE,
        )
        if m_sig:
            return (
                f"table:{tiss.issue_type}:{tiss.table_id}:"
                f"n={m_sig.group(1)}:{m_sig.group(2).lower()}:p<{m_sig.group(3)}"
            )
    norm_detail = re.sub(r"\s+", " ", detail.lower()).strip()[:120]
    return f"table:{tiss.issue_type}:{tiss.table_id}::{norm_detail}"


def _resolve_section_texts(
    bundle: ManuscriptBundle,
    harness_sections: dict[str, int] | None = None,
) -> dict[str, str]:
    """Resolve per-section texts from `bundle.sections`, deriving missing harness buckets cleanly."""
    resolved: dict[str, str] = {k: v for k, v in bundle.sections.items() if v}
    harness_keys = set(harness_sections.keys()) if harness_sections else set()
    needs_derive = (not resolved and bool(bundle.full_text or bundle.abstract)) or any(
        k not in resolved for k in harness_keys
    )
    if needs_derive and (bundle.full_text or bundle.abstract):
        _, _, _, derived, body_text = _analyze_sections_and_words(
            bundle.full_text or "",
            bundle.abstract or "",
        )
        for k, v in derived.items():
            if v:
                resolved.setdefault(k, v)
        if "Abstract" in harness_keys and "Abstract" not in resolved and bundle.abstract:
            resolved["Abstract"] = bundle.abstract
        if "Main Body" in harness_keys and "Main Body" not in resolved and (body_text or bundle.full_text):
            resolved["Main Body"] = body_text or bundle.full_text
        if not resolved and (body_text or bundle.full_text):
            resolved["Main Body"] = body_text or bundle.full_text
    return resolved


def _stable_citation_sig_id(item: CitationAuditItem) -> str:
    """Build a content-stable signature key immune to shifted numeric citation indices ([1] -> [2])."""
    doi = normalize_doi(item.entry.doi) or normalize_doi(item.matched_doi)
    if doi:
        return f"doi:{doi}"
    arx = _bare_arxiv(item.entry)
    if arx:
        return f"arxiv:{arx}"
    norm_title = _normalize_title_for_compare(item.entry.title or item.matched_title)
    if norm_title:
        return f"title:{norm_title[:80]}"
    key = (item.entry.key or "").strip()
    if key and not _POSITIONAL_KEY_RE.fullmatch(key):
        return f"key:{key}"
    return f"raw:{_normalize_title_for_compare(item.entry.raw_text)[:60] or 'unknown'}"


def _extract_harness_issue_map(h: HarnessReport) -> dict[str, tuple[str, str]]:
    """Extract canonical deterministic `(sig_key -> (text_ko, text_en))` from a HarnessReport."""
    issues: dict[str, tuple[str, str]] = {}
    min_w, max_w = h.recommended_word_range

    if h.abstract_exceeded:
        issues["harness:abstract_exceeded"] = (
            f"초록 분량 초과 ({h.abstract_word_count:,}/{h.abstract_max_words:,}단어)",
            f"Abstract length exceeds limit ({h.abstract_word_count:,}/{h.abstract_max_words:,} words)",
        )

    if max_w > 0 and h.body_word_count > max_w:
        issues["harness:body_exceeded"] = (
            f"본문 분량 상한 초과 ({h.body_word_count:,} > {max_w:,}단어)",
            f"Body length exceeds recommended upper bound ({h.body_word_count:,} > {max_w:,} words)",
        )
    elif min_w > 0 and h.body_word_count < int(min_w * 0.5):
        issues["harness:body_too_short"] = (
            f"본문 분량 권장 하한 절반 미달 ({h.body_word_count:,} < {int(min_w * 0.5):,}단어)",
            f"Body length below half of recommended minimum ({h.body_word_count:,} < {int(min_w * 0.5):,} words)",
        )

    for lbl in h.unreferenced_labels:
        lbl_en = _sanitize_en_text(lbl, fallback="non-english-label")
        issues[f"harness:unreferenced_label:{lbl}"] = (
            f"미인용 LaTeX 라벨: \\label{{{lbl}}}",
            f"Unreferenced LaTeX label: \\label{{{lbl_en}}}",
        )

    for url, status in h.external_url_status.items():
        if "정상" not in status and "200" not in status:
            st_en = (
                status.replace("(접속 정상)", "(OK)")
                .replace("(접속 불가)", "(Unreachable)")
                .replace("접속 정상", "OK")
                .replace("접속 불가", "Unreachable")
                .replace("연결 실패", "Connection failed")
                .replace("시간 초과", "Request failed / timeout")
                .replace("타임아웃", "Request failed / timeout")
                .replace("확인 불가", "Unknown")
            )
            st_en = _sanitize_en_text(st_en, fallback="Request failed / timeout")
            url_en = _sanitize_en_text(url, fallback="[non-english-url]")
            norm_url = url.rstrip("/").lower()
            issues[f"harness:broken_url:{norm_url}"] = (
                f"외부 링크 접속 불가: {url} ({status})",
                f"Unreachable external URL: {url_en} ({st_en})",
            )

    for item in h.citation_audit.items:
        cid = _stable_citation_sig_id(item)
        key_clean = (item.entry.key or "").strip()
        if key_clean and not _POSITIONAL_KEY_RE.fullmatch(key_clean):
            disp = key_clean
        else:
            disp = (item.entry.title or item.matched_title or key_clean or "unknown")[:55]
        disp_en = _sanitize_en_text(disp, fallback="[Non-English ref]")
        if item.status != "verified":
            issues[f"citation:{item.status}:{cid}"] = (
                f"참고문헌 [{item.status}]: {disp}",
                f"Citation [{item.status}]: {disp_en}",
            )
        if item.published_upgrade is not None:
            up = item.published_upgrade
            up_venue_en = _sanitize_en_text(up.published_venue, fallback="[Non-English venue]")
            issues[f"citation:upgradable:{cid}"] = (
                f"프리프린트 출판본 업그레이드 가능: {disp} -> {up.published_venue} ({up.published_year or '?'})",
                f"Upgradable preprint citation: {disp_en} -> {up_venue_en} ({up.published_year or '?'})",
            )

    for tiss in h.table_audit.issues:
        sig = _table_issue_sig(tiss)
        tid_en = _sanitize_en_text(tiss.table_id, fallback="Table")
        detail_en = _sanitize_en_text(tiss.detail_en, fallback=f"{tiss.issue_type} detected.")
        issues[sig] = (
            f"[표/{tiss.issue_type}] {tiss.table_id}: {tiss.detail_ko}",
            f"[Table/{tiss.issue_type}] {tid_en}: {detail_en}",
        )

    has_per_key_uncited = bool(h.compliance_audit.uncited_bib_keys)
    for ciss in h.compliance_audit.issues:
        if ciss.issue_type == "uncited_bib_entry" and has_per_key_uncited:
            continue
        sig = f"compliance:{ciss.issue_type}:{ciss.target}"
        issues[sig] = (
            f"[컴플라이언스/{ciss.issue_type}] {ciss.detail_ko}",
            _sanitize_en_text(f"[Compliance/{ciss.issue_type}] {ciss.detail_en}"),
        )
    for uk in h.compliance_audit.uncited_bib_keys:
        sig = f"compliance:uncited_bib_entry:{uk}"
        uk_en = "non-English bib key" if _HAS_HANGUL_RE.search(uk) else uk
        issues[sig] = (
            f"[컴플라이언스/uncited_bib_entry] 참고문헌 항목 `{uk}`이 본문에서 한 번도 인용되지 않았습니다.",
            f"[Compliance/uncited_bib_entry] Bibliography entry `{uk_en}` is never cited in the manuscript body.",
        )

    return issues


def _is_published_citation(entry: CitationEntry) -> bool:
    doi = normalize_doi(entry.doi)
    if _is_valid_published_doi(doi):
        return True
    if _is_preprint_entry(entry, doi):
        return False
    venue_clean = (entry.venue or "").strip()
    return bool(venue_clean and not _PREPRINT_VENUE_RE.search(venue_clean))


def _citation_label(entry: CitationEntry) -> str:
    title_part = (entry.title or "").strip()[:60]
    if entry.key and title_part:
        return f"{entry.key} ({title_part})"
    if entry.key:
        return entry.key
    return title_part or (entry.raw_text or "Untitled")[:60]


def _bare_arxiv(entry: CitationEntry) -> str:
    if not entry.arxiv_id:
        return ""
    return re.sub(r"v\d+$", "", entry.arxiv_id.strip().lower())


def _diff_citations(
    base_citations: list[CitationEntry],
    revised_citations: list[CitationEntry],
) -> tuple[list[str], list[str], list[str]]:
    """Compute added, removed, and preprint-to-published upgraded citations between v1 and v2."""
    matched_base: set[int] = set()
    matched_rev: set[int] = set()
    matched_pairs: list[tuple[CitationEntry, CitationEntry]] = []

    # Pass 1: exact non-empty, non-positional cite key match
    rev_by_key: dict[str, list[int]] = {}
    for j, rc in enumerate(revised_citations):
        rk = rc.key.strip()
        if rk and not _POSITIONAL_KEY_RE.fullmatch(rk):
            rev_by_key.setdefault(rk, []).append(j)
    for i, bc in enumerate(base_citations):
        bk = bc.key.strip()
        if bk and not _POSITIONAL_KEY_RE.fullmatch(bk) and bk in rev_by_key:
            for j in rev_by_key[bk]:
                if j not in matched_rev:
                    matched_base.add(i)
                    matched_rev.add(j)
                    matched_pairs.append((bc, revised_citations[j]))
                    break

    # Pass 2: exact normalized DOI or bare arXiv ID match
    for i, bc in enumerate(base_citations):
        if i in matched_base:
            continue
        b_doi = normalize_doi(bc.doi)
        b_arx = _bare_arxiv(bc)
        if not b_doi and not b_arx:
            continue
        for j, rc in enumerate(revised_citations):
            if j in matched_rev:
                continue
            r_doi = normalize_doi(rc.doi)
            r_arx = _bare_arxiv(rc)
            if (b_doi and b_doi == r_doi) or (b_arx and b_arx == r_arx):
                matched_base.add(i)
                matched_rev.add(j)
                matched_pairs.append((bc, rc))
                break

    # Pass 3: high title similarity (>= 0.88)
    for i, bc in enumerate(base_citations):
        if i in matched_base or len(_normalize_title_for_compare(bc.title).split()) < 2:
            continue
        best_j = -1
        best_sim = 0.0
        for j, rc in enumerate(revised_citations):
            if j in matched_rev or len(_normalize_title_for_compare(rc.title).split()) < 2:
                continue
            sim = compute_title_similarity(bc.title, rc.title)
            if sim >= 0.88 and sim > best_sim:
                best_sim = sim
                best_j = j
        if best_j != -1:
            matched_base.add(i)
            matched_rev.add(best_j)
            matched_pairs.append((bc, revised_citations[best_j]))

    added = [
        _citation_label(rc)
        for j, rc in enumerate(revised_citations)
        if j not in matched_rev
    ]
    removed = [
        _citation_label(bc)
        for i, bc in enumerate(base_citations)
        if i not in matched_base
    ]

    upgraded: list[str] = []
    for bc, rc in matched_pairs:
        bc_doi = normalize_doi(bc.doi)
        was_preprint = _is_preprint_entry(bc, bc_doi) and not _is_valid_published_doi(bc_doi)
        if was_preprint and _is_published_citation(rc):
            rk = (rc.key or "").strip()
            bk = (bc.key or "").strip()
            if rk and not _POSITIONAL_KEY_RE.fullmatch(rk):
                label = rk
            elif bk and not _POSITIONAL_KEY_RE.fullmatch(bk):
                label = bk
            else:
                label = (rc.title or bc.title or rk or bk or "Untitled")[:55]
            venue_str = rc.venue or "Published"
            yr_str = str(rc.year) if rc.year is not None else "?"
            doi_str = f", DOI: {rc.doi}" if rc.doi else ""
            upgraded.append(f"{label} -> {venue_str} ({yr_str}{doi_str})")

    return added, removed, upgraded


def compare_manuscript_revisions(
    base_bundle: ManuscriptBundle,
    revised_bundle: ManuscriptBundle,
    venue: VenueSpec,
    *,
    base_harness: HarnessReport | None = None,
    revised_harness: HarnessReport | None = None,
    base_stage1: Stage1Report | None = None,
    revised_stage1: Stage1Report | None = None,
    check_urls: bool = False,
    check_citations: bool = True,
    check_tables: bool = True,
    check_compliance: bool = True,
    double_blind: bool = True,
    max_citations: int = 35,
    http_client: httpx.Client | None = None,
) -> RevisionDiffReport:
    """Compare a v1 base manuscript against a v2 revised manuscript deterministically."""
    if base_harness is None:
        if base_stage1 is not None:
            base_harness = base_stage1.harness_report
        else:
            base_harness = inspect_manuscript_harness(
                base_bundle,
                venue,
                check_urls=check_urls,
                check_citations=check_citations,
                check_tables=check_tables,
                check_compliance=check_compliance,
                double_blind=double_blind,
                max_citations=max_citations,
                http_client=http_client,
            )

    if revised_harness is None:
        if revised_stage1 is not None:
            revised_harness = revised_stage1.harness_report
        else:
            revised_harness = inspect_manuscript_harness(
                revised_bundle,
                venue,
                check_urls=check_urls,
                check_citations=check_citations,
                check_tables=check_tables,
                check_compliance=check_compliance,
                double_blind=double_blind,
                max_citations=max_citations,
                http_client=http_client,
            )

    # Section deltas across ordered union of sections (with fallback derivation when bundle.sections is empty)
    base_sections = _resolve_section_texts(base_bundle, base_harness.section_word_counts)
    rev_sections = _resolve_section_texts(revised_bundle, revised_harness.section_word_counts)

    ordered_sections: list[str] = []
    seen_sec: set[str] = set()
    for candidate_iter in (
        SECTION_BUCKET_ORDER,
        base_sections.keys(),
        rev_sections.keys(),
        base_harness.section_word_counts.keys(),
        revised_harness.section_word_counts.keys(),
    ):
        for sec in candidate_iter:
            if sec in seen_sec:
                continue
            has_any = (
                sec in base_sections
                or sec in rev_sections
                or sec in base_harness.section_word_counts
                or sec in revised_harness.section_word_counts
            )
            if has_any:
                seen_sec.add(sec)
                ordered_sections.append(sec)

    section_deltas: list[SectionRevisionDelta] = []
    for sec in ordered_sections:
        txt_before = base_sections.get(sec, "")
        txt_after = rev_sections.get(sec, "")
        w_before = base_harness.section_word_counts.get(sec, _count_words(txt_before))
        w_after = revised_harness.section_word_counts.get(sec, _count_words(txt_after))
        section_deltas.append(
            SectionRevisionDelta(
                section=sec,
                words_before=w_before,
                words_after=w_after,
                word_delta=w_after - w_before,
                change_ratio=_token_change_ratio(txt_before, txt_after),
            )
        )

    # Deterministic issue partitioning (resolved / persisting / new)
    base_issue_map = _extract_harness_issue_map(base_harness)
    rev_issue_map = _extract_harness_issue_map(revised_harness)

    resolved_ko: list[str] = []
    resolved_en: list[str] = []
    persisting_ko: list[str] = []
    persisting_en: list[str] = []
    new_ko: list[str] = []
    new_en: list[str] = []

    for sig, (ko_txt, en_txt) in base_issue_map.items():
        if sig not in rev_issue_map:
            resolved_ko.append(ko_txt)
            resolved_en.append(en_txt)
        else:
            r_ko, r_en = rev_issue_map[sig]
            persisting_ko.append(r_ko)
            persisting_en.append(r_en)

    for sig, (ko_txt, en_txt) in rev_issue_map.items():
        if sig not in base_issue_map:
            new_ko.append(ko_txt)
            new_en.append(en_txt)

    # Bibliography delta
    added_cites, removed_cites, upgraded_cites = _diff_citations(
        base_bundle.citations,
        revised_bundle.citations,
    )

    # Optional Stage 1 score deltas
    has_stage1_delta = base_stage1 is not None and revised_stage1 is not None
    overall_score_before: float | None = None
    overall_score_after: float | None = None
    overall_score_delta: float | None = None
    desk_pass_before: float | None = None
    desk_pass_after: float | None = None
    desk_pass_delta: float | None = None
    verdict_before = ""
    verdict_after = ""
    verdict_before_ko = ""
    verdict_after_ko = ""
    reviewer_deltas: list[ScoreItemDelta] = []
    part_deltas: list[ScoreItemDelta] = []

    if base_stage1 is not None and revised_stage1 is not None:
        overall_score_before = base_stage1.overall_score
        overall_score_after = revised_stage1.overall_score
        overall_score_delta = round(revised_stage1.overall_score - base_stage1.overall_score, 1)
        desk_pass_before = base_stage1.desk_pass_prob
        desk_pass_after = revised_stage1.desk_pass_prob
        desk_pass_delta = round(revised_stage1.desk_pass_prob - base_stage1.desk_pass_prob, 3)
        verdict_before = base_stage1.verdict
        verdict_after = revised_stage1.verdict
        verdict_before_ko = base_stage1.verdict_label_ko or base_stage1.verdict
        verdict_after_ko = revised_stage1.verdict_label_ko or revised_stage1.verdict

        rev_after_map = {r.id: r for r in revised_stage1.reviewer_scores}
        for rb in base_stage1.reviewer_scores:
            ra = rev_after_map.get(rb.id)
            if ra is None:
                continue
            reviewer_deltas.append(
                ScoreItemDelta(
                    key=rb.id,
                    label=rb.name,
                    label_en=_sanitize_en_text(rb.role or rb.id, fallback=_sanitize_en_text(rb.id, fallback="Reviewer")),
                    score_before=rb.score,
                    score_after=ra.score,
                    score_delta=round(ra.score - rb.score, 1),
                )
            )

        part_after_map = {p.key: p for p in revised_stage1.part_scores}
        for pb in base_stage1.part_scores:
            pa = part_after_map.get(pb.key)
            if pa is None:
                continue
            part_deltas.append(
                ScoreItemDelta(
                    key=pb.key,
                    label=pb.label,
                    label_en=_sanitize_en_text(PART_LABELS_EN.get(pb.key, pb.key), fallback="Manuscript Part"),
                    score_before=pb.score,
                    score_after=pa.score,
                    score_delta=round(pa.score - pb.score, 1),
                )
            )

    return RevisionDiffReport(
        venue_key=venue.key,
        venue_name=venue.name,
        base_title=base_bundle.title,
        revised_title=revised_bundle.title,
        base_filename=base_bundle.filename,
        revised_filename=revised_bundle.filename,
        abstract_words_before=base_harness.abstract_word_count,
        abstract_words_after=revised_harness.abstract_word_count,
        abstract_word_delta=revised_harness.abstract_word_count - base_harness.abstract_word_count,
        body_words_before=base_harness.body_word_count,
        body_words_after=revised_harness.body_word_count,
        body_word_delta=revised_harness.body_word_count - base_harness.body_word_count,
        word_status_before=base_harness.word_count_status,
        word_status_after=revised_harness.word_count_status,
        overall_change_ratio=_token_change_ratio(base_bundle.full_text, revised_bundle.full_text),
        section_deltas=section_deltas,
        resolved_issues=resolved_ko,
        resolved_issues_en=resolved_en,
        persisting_issues=persisting_ko,
        persisting_issues_en=persisting_en,
        new_issues=new_ko,
        new_issues_en=new_en,
        added_citations=added_cites,
        removed_citations=removed_cites,
        upgraded_citations=upgraded_cites,
        has_stage1_delta=has_stage1_delta,
        overall_score_before=overall_score_before,
        overall_score_after=overall_score_after,
        overall_score_delta=overall_score_delta,
        desk_pass_before=desk_pass_before,
        desk_pass_after=desk_pass_after,
        desk_pass_delta=desk_pass_delta,
        verdict_before=verdict_before,
        verdict_after=verdict_after,
        verdict_before_ko=verdict_before_ko,
        verdict_after_ko=verdict_after_ko,
        reviewer_deltas=reviewer_deltas,
        part_deltas=part_deltas,
        base_harness=base_harness,
        revised_harness=revised_harness,
    )


def _prepare_header_candidate(line: str) -> str:
    """Strip Markdown heading prefixes and wrapping bold/italic markers around reviewer headers."""
    s = re.sub(r"^#{1,4}\s*", "", line).strip()
    # Unwrap leading bold/italic wrapper (e.g., "**Area Chair:**" -> "Area Chair:", "**R2**: text" -> "R2: text")
    s = re.sub(r"^(?:\*\*|__)([^*_\n]+?)(?:\*\*|__)", r"\1", s)
    s = re.sub(r"^\*([^*\n]+?)\*", r"\1", s)
    return s.strip()


def extract_reviewer_points(reviewer_comments: str) -> list[dict[str, str]]:
    """Segment numbered, bulleted, or reviewer-headed peer-review comments into structured points."""
    raw = (reviewer_comments or "").strip()
    if not raw:
        return []

    points: list[dict[str, str]] = []
    used_ids: set[str] = set()
    current_reviewer = "Reviewer"
    current_prefix = "P"
    per_reviewer_seq: dict[str, int] = {}
    blank_seen = False

    def _next_seq(rev: str) -> int:
        nxt = per_reviewer_seq.get(rev, 0) + 1
        per_reviewer_seq[rev] = nxt
        return nxt

    def _append_point(pid: str, reviewer: str, text: str) -> None:
        cleaned_text = text.strip()
        if not cleaned_text or re.fullmatch(r"[\s*:_\-–—.]+", cleaned_text):
            return
        final_pid = pid
        if final_pid in used_ids:
            suffix = 2
            while f"{pid}-{suffix}" in used_ids:
                suffix += 1
            final_pid = f"{pid}-{suffix}"
        used_ids.add(final_pid)
        points.append({"id": final_pid, "reviewer": reviewer, "text": cleaned_text})

    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line:
            blank_seen = True
            continue

        # 1. Check reviewer heading FIRST (handles Reviewer 1:, R2:, **Area Chair:**, 심사위원 1:)
        header_cand = _prepare_header_candidate(line)
        m_rev = _REVIEWER_HEADER_RE.match(header_cand)
        if m_rev:
            rev_word, rev_num, r_short, editor_role, trailing = m_rev.groups()
            if rev_word and rev_num:
                current_reviewer = f"Reviewer {rev_num}"
                current_prefix = f"R{rev_num}"
            elif r_short:
                current_reviewer = f"Reviewer {r_short[1:]}"
                current_prefix = r_short.upper()
            elif editor_role:
                current_reviewer = re.sub(r"\s+", " ", editor_role).strip()
                current_prefix = "AC"
            trailing_clean = re.sub(r"^(?:\*\*|__)+", "", (trailing or "").strip()).strip()
            if trailing_clean and not re.fullmatch(r"[\s*:_\-–—.]+", trailing_clean):
                m_tr_tag = _TAGGED_POINT_RE.match(trailing_clean)
                if m_tr_tag:
                    tag = re.sub(r"\s+", "", m_tr_tag.group(1)).upper()
                    _append_point(f"{current_prefix}-{tag}", current_reviewer, m_tr_tag.group(2))
                else:
                    seq = _next_seq(current_reviewer)
                    _append_point(f"{current_prefix}-{seq}", current_reviewer, trailing_clean)
            blank_seen = False
            continue

        # 1.5. Skip standalone sub-section label lines (e.g., "Weaknesses:", "**Questions:**", "#### Strengths")
        if _SUBSECTION_LABEL_RE.match(header_cand):
            blank_seen = True
            continue

        # 2. Check tagged point (e.g., W1: ..., Q2. ..., Major 1: ...; bare R\d+ excluded)
        m_tag = _TAGGED_POINT_RE.match(line)
        if m_tag:
            tag = re.sub(r"\s+", "", m_tag.group(1)).upper()
            body = m_tag.group(2).strip()
            pid = f"{current_prefix}-{tag}" if current_prefix != "P" else tag
            _append_point(pid, current_reviewer, body)
            blank_seen = False
            continue

        # 3. Numbered point (1. ..., **1.** ..., 2) ..., (3) ..., [4] ...)
        m_num = _NUMBERED_POINT_RE.match(line)
        if m_num:
            raw_num = m_num.group(2) or m_num.group(3) or m_num.group(4)
            if raw_num is not None:
                per_reviewer_seq[current_reviewer] = max(
                    per_reviewer_seq.get(current_reviewer, 0), int(raw_num)
                )
                num_str = raw_num
            else:
                num_str = str(_next_seq(current_reviewer))
            body = m_num.group(6).strip()
            open_tok = m_num.group("open")
            close_tok = m_num.group("close")
            if open_tok and not close_tok and open_tok in body:
                body = f"{open_tok}{body}"
            pid = f"{current_prefix}-{num_str}" if current_prefix != "P" else f"P{num_str}"
            _append_point(pid, current_reviewer, body)
            blank_seen = False
            continue

        # 4. Bulleted point (- ..., * ..., • ...)
        m_bul = _BULLET_POINT_RE.match(line)
        if m_bul:
            seq = _next_seq(current_reviewer)
            pid = f"{current_prefix}-{seq}" if current_prefix != "P" else f"P{seq}"
            _append_point(pid, current_reviewer, m_bul.group(1).strip())
            blank_seen = False
            continue

        # 5. Plain prose line: start a new point on reviewer switch, blank-line paragraph break, or first item
        if not points or points[-1]["reviewer"] != current_reviewer or blank_seen:
            seq = _next_seq(current_reviewer)
            pid = f"{current_prefix}-{seq}" if current_prefix != "P" else f"P{seq}"
            _append_point(pid, current_reviewer, line)
        else:
            points[-1]["text"] = f"{points[-1]['text']} {line}".strip()
        blank_seen = False

    return points


def _build_section_diff_excerpt(
    base_bundle: ManuscriptBundle,
    revised_bundle: ManuscriptBundle,
    diff_report: RevisionDiffReport,
    max_chars: int = 14000,
) -> str:
    """Build a compact unified diff of modified manuscript sections for grounded LLM verification."""
    base_sections = _resolve_section_texts(base_bundle, diff_report.base_harness.section_word_counts)
    rev_sections = _resolve_section_texts(revised_bundle, diff_report.revised_harness.section_word_counts)
    chunks: list[str] = []
    total_len = 0
    for sd in diff_report.section_deltas:
        if sd.change_ratio <= 0.0 and sd.word_delta == 0:
            continue
        txt_a = base_sections.get(sd.section, "")
        txt_b = rev_sections.get(sd.section, "")
        lines_a = [ln.strip() for ln in txt_a.splitlines() if ln.strip()]
        lines_b = [ln.strip() for ln in txt_b.splitlines() if ln.strip()]
        udiff = list(
            unified_diff(
                lines_a,
                lines_b,
                fromfile=f"v1/{sd.section}",
                tofile=f"v2/{sd.section}",
                lineterm="",
                n=1,
            )
        )
        if not udiff:
            continue
        block = f"### Section Diff: {sd.section} ({sd.words_before} -> {sd.words_after} words, change={sd.change_ratio:.0%})\n"
        block += "\n".join(udiff[:80])
        if total_len + len(block) > max_chars:
            remaining = max(0, max_chars - total_len)
            if remaining > 200:
                chunks.append(block[:remaining] + "\n... [truncated]")
            break
        chunks.append(block)
        total_len += len(block)
    return "\n\n".join(chunks)


def stream_rebuttal_verification(
    base_bundle: ManuscriptBundle,
    revised_bundle: ManuscriptBundle,
    diff_report: RevisionDiffReport,
    *,
    reviewer_comments: str,
    author_rebuttal: str = "",
    venue_key: str,
    config: ProviderConfig,
    registry: VenueRegistry,
    lang: str = "ko",
    http_client: httpx.Client | None = None,
) -> Iterator[str]:
    """Stream a grounded v1 -> v2 rebuttal fulfillment audit verifying reviewer points and regressions."""
    is_en = str(lang or "").strip().lower().startswith("en")
    venue = registry.get_venue(venue_key)
    bounded_comments = (reviewer_comments or "").strip()[:12000]
    points = extract_reviewer_points(bounded_comments)

    diff_summary: dict[str, Any] = {
        "venue": venue.name,
        "base_title": diff_report.base_title,
        "revised_title": diff_report.revised_title,
        "abstract_words": {
            "before": diff_report.abstract_words_before,
            "after": diff_report.abstract_words_after,
            "delta": diff_report.abstract_word_delta,
        },
        "body_words": {
            "before": diff_report.body_words_before,
            "after": diff_report.body_words_after,
            "delta": diff_report.body_word_delta,
        },
        "overall_change_ratio": diff_report.overall_change_ratio,
        "section_deltas": [sd.model_dump() for sd in diff_report.section_deltas],
        "resolved_issues": diff_report.resolved_issues_en if is_en else diff_report.resolved_issues,
        "persisting_issues": diff_report.persisting_issues_en if is_en else diff_report.persisting_issues,
        "new_issues": diff_report.new_issues_en if is_en else diff_report.new_issues,
        "added_citations": diff_report.added_citations[:20],
        "removed_citations": diff_report.removed_citations[:20],
        "upgraded_citations": diff_report.upgraded_citations[:20],
    }
    if diff_report.has_stage1_delta:
        diff_summary["stage1_delta"] = {
            "overall_score_before": diff_report.overall_score_before,
            "overall_score_after": diff_report.overall_score_after,
            "overall_score_delta": diff_report.overall_score_delta,
            "verdict_before": diff_report.verdict_before if is_en else diff_report.verdict_before_ko,
            "verdict_after": diff_report.verdict_after if is_en else diff_report.verdict_after_ko,
            "reviewer_deltas": [rd.model_dump() for rd in diff_report.reviewer_deltas],
            "part_deltas": [pd.model_dump() for pd in diff_report.part_deltas],
        }

    diff_json = json.dumps(diff_summary, ensure_ascii=False, indent=2)
    bounded_points: list[dict[str, str]] = []
    used_chars = 4  # "[\n]\n"
    omitted_points = 0
    for pt in points:
        pt_text = pt["text"]
        if len(pt_text) > 280:
            pt_text = pt_text[:277].rstrip() + "..."
        entry = {"id": pt["id"], "reviewer": pt["reviewer"], "text": pt_text}
        indented = json.dumps(entry, ensure_ascii=False, indent=2)
        entry_len = len(indented) + 2 * (indented.count("\n") + 1) + 2
        if used_chars + entry_len > 5850:
            omitted_points += 1
            continue
        bounded_points.append(entry)
        used_chars += entry_len
    points_json = json.dumps(bounded_points, ensure_ascii=False, indent=2)
    if omitted_points > 0:
        suffix = (
            f"\n... ({omitted_points} additional point(s) omitted; see Raw Reviewer Comments below)"
            if is_en
            else f"\n... (추가 {omitted_points}건 생략, 아래 심사위원 코멘트 원문 참조)"
        )
        points_json += suffix
    section_diff_excerpt = _build_section_diff_excerpt(base_bundle, revised_bundle, diff_report)
    rebuttal_block = author_rebuttal.strip() or ("(Not provided)" if is_en else "(저자 리버털 서한 미제공)")

    if is_en:
        system_prompt = (
            f"You are a rigorous Area Chair and revision auditor for {venue.name}. "
            "Write the entire audit in clear academic English. "
            "Verify every reviewer concern strictly against actual v1 -> v2 textual, tabular, and bibliographic diffs. "
            "Explicitly distinguish genuinely fulfilled revisions from hollow rebuttal promises that are absent from v2, "
            "and highlight any newly introduced v2 regressions."
        )
        prompt = (
            f"You are auditing a manuscript revision (v1 -> v2) submitted to {venue.name}.\n"
            "Compare each extracted reviewer comment and optional author rebuttal against the deterministic v1 -> v2 diff "
            "and actual manuscript text below.\n\n"
            f"[Deterministic v1 -> v2 Diff Summary]\n{diff_json}\n\n"
            f"[Extracted Reviewer Points ({len(points)})]\n{points_json}\n\n"
            f"[Raw Reviewer Comments]\n{bounded_comments}\n\n"
            f"[Author Rebuttal / Response Letter]\n{rebuttal_block[:12000]}\n\n"
            f"[Changed Section Diffs (v1 -> v2)]\n{section_diff_excerpt or '(No section-level text diff detected)'}\n\n"
            f"[Revised Manuscript (v2) Text Excerpt]\n{revised_bundle.full_text[:28000]}\n\n"
            "Produce the verification report in these 4 Markdown sections:\n"
            "## 1. Point-by-Point Fulfillment Verification Matrix\n"
            "(Markdown table with columns: Point ID | Reviewer Concern | Status (`Fulfilled` / `Partially Fulfilled` / `Hollow Claim` / `Unaddressed`) | Concrete v1 -> v2 Evidence)\n"
            "## 2. Hollow Rebuttal Claims & Missing Manuscript Changes\n"
            "(Flag any claim promised in the author rebuttal that does NOT actually appear in v2, or state clearly if none.)\n"
            "## 3. Newly Introduced v2 Regressions & Persisting Audit Issues\n"
            "(Check new/persisting table, statistical, citation, anonymity, and cross-reference issues from the deterministic diff.)\n"
            "## 4. Re-Submission Readiness Verdict & Remaining P0/P1 Actions\n"
        )
    else:
        system_prompt = (
            f"You are a rigorous Area Chair and revision auditor for {venue.name}. "
            "Write the entire audit in clear Korean academic prose with standard English technical terms where appropriate. "
            "Verify every reviewer concern strictly against actual v1 -> v2 textual, tabular, and bibliographic diffs. "
            "Explicitly flag hollow rebuttal promises that are not actually reflected in v2 and any newly introduced v2 regressions."
        )
        prompt = (
            f"당신은 {venue.name} 학술지의 개정판(v1 -> v2) 심사 및 리버털 이행 검증을 총괄하는 시니어 Area Chair입니다.\n"
            "아래의 결정론적 v1 -> v2 변경 요약, 추출된 심사위원 지적 항목, 저자 리버털(선택), 실제 원고 텍스트를 대조하여 "
            "모든 수정 약속이 v2 본문에 실제로 반영되었는지 엄격하게 검증하세요.\n\n"
            f"[결정론적 v1 -> v2 변경 요약]\n{diff_json}\n\n"
            f"[추출된 심사위원 지적 항목 ({len(points)}건)]\n{points_json}\n\n"
            f"[심사위원 코멘트 원문]\n{bounded_comments}\n\n"
            f"[저자 리버털 / 답변서]\n{rebuttal_block[:12000]}\n\n"
            f"[변경 섹션 Diff (v1 -> v2)]\n{section_diff_excerpt or '(섹션 단위 텍스트 변경 미검출)'}\n\n"
            f"[개정판(v2) 본문 발췌]\n{revised_bundle.full_text[:28000]}\n\n"
            "다음 4개 마크다운 섹션으로 구조화해 작성하세요.\n"
            "## 1. 심사위원 지적 항목별 이행 검증 매트릭스\n"
            "(열 구성: 항목 ID | 심사위원 지적 요지 | 이행 판정 (`충분 반영` / `부분 반영` / `공허한 약속` / `미반영`) | v1 -> v2 실제 본문·표·인용 근거)\n"
            "## 2. 공허한 리버털 주장(Hollow Claim) 및 본문 미반영 사항\n"
            "(리버털에는 수정했다고 적었으나 실제 v2 원고에서 확인되지 않는 항목을 구체적으로 지적하고, 없으면 명확히 확인 결과를 서술하세요.)\n"
            "## 3. 개정판(v2)에서 새로 발생한 회귀 결함 및 미해결 감사 이슈\n"
            "(결정론적 비교에서 탐지된 신규/지속 표·통계·인용·더블블라인드 익명성·교차참조 이슈를 점검하세요.)\n"
            "## 4. 재투고 준비도 판정 및 잔여 P0/P1 필수 보완 액션\n"
        )

    yield from stream_text_feedback(
        prompt,
        system_prompt,
        config,
        http_client=http_client,
    )
