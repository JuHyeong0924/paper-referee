"""Standalone Markdown report exporter for Stage 1, Harness, Citation Audit, and Stage 2."""

from __future__ import annotations

import re

from .models import (
    CATEGORY_LABELS_EN,
    CitationAuditReport,
    ComplianceAuditReport,
    DOMAIN_LABELS_EN,
    HarnessReport,
    ManuscriptBundle,
    PART_LABELS_EN,
    PERSONA_PROFILE_LABELS_EN,
    RevisionDiffReport,
    STAGE2_ACTION_MODES,
    STAGE2_ACTION_MODES_EN,
    Stage1Report,
    TableAuditReport,
    VERDICT_SHORT_EN,
    VenueSpec,
)
from .workflow import build_review_graph

_STATUS_BADGE: dict[str, str] = {
    "verified": "✅ Verified",
    "retracted": "🚨 Retracted",
    "metadata_mismatch": "⚠️ Mismatch",
    "unverified": "❓ Unverified",
}

_WORD_STATUS_EN: dict[str, str] = {
    "적정 범위": "Within Range",
    "권장 하한 미달": "Below Recommended",
    "권장 상한 초과": "Above Recommended",
}

_HAS_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff]")

_PERSONA_FOCUS_EN: dict[str, str] = {
    "rev_1_theory": "Problem Framing, Theory & Methodological Rigor",
    "rev_2_empirical": "Empirical Validation, Baselines & Statistical Rigor",
    "rev_3_impact": "Originality, Domain Impact & Practical Value",
    "rev_4_clarity": "Clarity, Presentation & Reproducibility",
}


def _sanitize_en_display(text: str, fallback: str = "[Non-English text]") -> str:
    """Strip/replace Hangul runs (including NFD and Compatibility Jamo) cleanly for English Markdown."""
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


def _translate_url_status_en(status: str) -> str:
    st = (status or "").strip()
    if not st:
        return "Unknown"
    st_en = (
        st.replace("(접속 정상)", "(OK)")
        .replace("(접속 불가)", "(Unreachable)")
        .replace("접속 정상", "OK")
        .replace("접속 불가", "Unreachable")
        .replace("연결 실패", "Connection failed")
        .replace("시간 초과", "Request failed / timeout")
        .replace("타임아웃", "Request failed / timeout")
        .replace("확인 불가", "Unknown")
    )
    if _HAS_HANGUL_RE.search(st_en):
        return _sanitize_en_display(st_en, fallback="Request failed / timeout")
    return st_en


def _translate_word_status_en(status: str) -> str:
    mapped = _WORD_STATUS_EN.get(status, status)
    return _sanitize_en_display(mapped, fallback="Status Unavailable")


def _english_reviewer_focus(persona_id: str, raw_focus: str) -> str:
    if raw_focus and not _HAS_HANGUL_RE.search(raw_focus):
        return raw_focus
    return _PERSONA_FOCUS_EN.get(persona_id, "Specialist Peer Evaluation")


def format_harness_warnings_en(h: HarnessReport) -> list[str]:
    """Return strictly Hangul-free English harness, citation, and table audit warnings."""
    min_w, max_w = h.recommended_word_range
    en_warnings: list[str] = []
    if h.abstract_exceeded:
        en_warnings.append(
            f"Abstract Length Warning: {h.abstract_word_count:,} words exceeds limit ({h.abstract_max_words:,})."
        )
    if max_w > 0 and h.body_word_count > max_w:
        en_warnings.append(
            f"Body Length Warning: {h.body_word_count:,} words exceeds recommended upper bound ({max_w:,})."
        )
    elif min_w > 0 and h.body_word_count < int(min_w * 0.5):
        en_warnings.append(
            f"Body Length Warning: {h.body_word_count:,} words is below half of recommended minimum ({min_w:,})."
        )
    for lbl in h.unreferenced_labels:
        lbl_en = _sanitize_en_display(lbl, fallback="non-english-label")
        en_warnings.append(f"Unreferenced LaTeX Label Warning: \\label{{{lbl_en}}} is not referenced in the body.")
    for u, st in h.external_url_status.items():
        if "정상" not in st and "200" not in st and "(OK)" not in st:
            u_en = _sanitize_en_display(u, fallback="[non-english-url]")
            st_en = _translate_url_status_en(st)
            msg = f"External URL Warning: {u_en} status is {st_en}."
            if msg not in en_warnings:
                en_warnings.append(msg)
    if h.citation_audit.warnings_en:
        for w in h.citation_audit.warnings_en:
            w_clean = _sanitize_en_display(w, fallback="Citation audit warning detected.")
            if w_clean and w_clean not in en_warnings:
                en_warnings.append(w_clean)
    else:
        ca = h.citation_audit
        if ca.retracted_count > 0:
            ret_keys = ", ".join(
                _sanitize_en_display(it.entry.key or it.entry.title[:30], fallback="[Non-English ref]")
                for it in ca.items
                if it.status == "retracted"
            )
            suffix = f" ({ret_keys})" if ret_keys else ""
            en_warnings.append(
                f"Retracted Citation Warning: {ca.retracted_count} retracted reference(s) detected{suffix}."
            )
        if ca.metadata_mismatch_count > 0:
            en_warnings.append(
                f"Metadata Mismatch Warning: {ca.metadata_mismatch_count} citation(s) have conflicting DOI/title/year metadata."
            )
        if ca.unverified_count > 0:
            en_warnings.append(
                f"Unverified Citation Warning: {ca.unverified_count} citation(s) could not be verified across OpenAlex/DataCite/CrossRef."
            )
        if ca.upgradable_count > 0:
            upg_keys = ", ".join(
                _sanitize_en_display(it.entry.key or it.entry.title[:30], fallback="[Non-English ref]")
                for it in ca.items
                if it.published_upgrade is not None
            )
            suffix = f" ({upg_keys})" if upg_keys else ""
            en_warnings.append(
                f"Preprint Upgrade Available: {ca.upgradable_count} preprint citation(s) have confirmed peer-reviewed published versions{suffix}."
            )
    for w in h.table_audit.warnings_en:
        w_clean = _sanitize_en_display(w, fallback="Table audit warning detected.")
        if w_clean and w_clean not in en_warnings:
            en_warnings.append(w_clean)
    for w in h.compliance_audit.warnings_en:
        w_clean = _sanitize_en_display(w, fallback="Compliance audit warning detected.")
        if w_clean and w_clean not in en_warnings:
            en_warnings.append(w_clean)
    for w in h.warnings:
        if not _HAS_HANGUL_RE.search(w) and w not in en_warnings:
            en_warnings.append(w)
    return en_warnings


def format_citation_audit_markdown(audit: CitationAuditReport, *, lang: str = "ko") -> str:
    """Format Citation & Retraction Audit results as a structured Markdown summary and table."""
    is_en = str(lang or "").strip().lower().startswith("en")
    if is_en:
        lines = [
            "### Citation & Retraction Audit",
            "",
            f"- **Summary.** Extracted `{audit.total_extracted}` · Checked `{audit.total_checked}` "
            f"(Skipped `{audit.skipped_count}`) · Verified `{audit.verified_count}` · "
            f"Retracted `{audit.retracted_count}` · Metadata Mismatch `{audit.metadata_mismatch_count}` · "
            f"Unverified `{audit.unverified_count}` · Upgradable Preprints `{audit.upgradable_count}`",
        ]
    else:
        lines = [
            "### 인용 검증 및 철회 문헌 감사 (Citation & Retraction Audit)",
            "",
            f"- **요약.** 추출 `{audit.total_extracted}`건 · 검사 `{audit.total_checked}`건 "
            f"(생략 `{audit.skipped_count}`건) · 검증 완료 `{audit.verified_count}`건 · "
            f"철회 탐지 `{audit.retracted_count}`건 · 메타데이터 불일치 `{audit.metadata_mismatch_count}`건 · "
            f"미검증 `{audit.unverified_count}`건 · 출판본 업그레이드 가능 `{audit.upgradable_count}`건",
        ]
    if is_en:
        if audit.warnings_en:
            for w in audit.warnings_en:
                w_clean = _sanitize_en_display(w, fallback="Citation audit warning detected.")
                if w_clean:
                    prefix = "⬆️" if "Preprint Upgrade Available" in w_clean else "⚠️"
                    lines.append(f"- {prefix} {w_clean}")
        else:
            if audit.retracted_count > 0:
                ret_keys = ", ".join(
                    _sanitize_en_display(it.entry.key or it.entry.title[:30], fallback="[Non-English ref]")
                    for it in audit.items
                    if it.status == "retracted"
                )
                suffix = f" ({ret_keys})" if ret_keys else ""
                lines.append(
                    f"- ⚠️ Retracted Citation Warning: {audit.retracted_count} retracted reference(s) detected{suffix}."
                )
            if audit.metadata_mismatch_count > 0:
                lines.append(
                    f"- ⚠️ Metadata Mismatch Warning: {audit.metadata_mismatch_count} citation(s) have conflicting DOI/title/year metadata."
                )
            if audit.unverified_count > 0:
                lines.append(
                    f"- ⚠️ Unverified Citation Warning: {audit.unverified_count} citation(s) could not be verified across OpenAlex/DataCite/CrossRef."
                )
            if audit.upgradable_count > 0:
                upg_keys = ", ".join(
                    _sanitize_en_display(it.entry.key or it.entry.title[:30], fallback="[Non-English ref]")
                    for it in audit.items
                    if it.published_upgrade is not None
                )
                suffix = f" ({upg_keys})" if upg_keys else ""
                lines.append(
                    f"- ⬆️ Preprint Upgrade Available: {audit.upgradable_count} preprint citation(s) have confirmed peer-reviewed published versions{suffix}."
                )
        for w in audit.warnings:
            if not _HAS_HANGUL_RE.search(w) and w not in audit.warnings_en:
                lines.append(f"- ⚠️ {w}")
    elif audit.warnings:
        for w in audit.warnings:
            lines.append(f"- ⚠️ {w}")

    if audit.items:
        if is_en:
            lines.extend(
                [
                    "",
                    "| Key | Status | Cited Work (Year) | Matched Record (Source · Year · DOI) | Diagnostic Note |",
                    "| :--- | :---: | :--- | :--- | :--- |",
                ]
            )
        else:
            lines.extend(
                [
                    "",
                    "| Key | 상태 | 인용 제목 (연도) | 매칭 결과 (출처 · 연도 · DOI) | 진단 사유 |",
                    "| :--- | :---: | :--- | :--- | :--- |",
                ]
            )
        for item in audit.items:
            badge = _STATUS_BADGE.get(
                item.status,
                _sanitize_en_display(item.status, fallback="Status") if is_en else item.status,
            )
            key_str = (item.entry.key or "-").replace("|", "/")
            cited_title = (item.entry.title or item.entry.raw_text[:60] or "-").replace("|", "/")[:70]
            cited_yr = str(item.entry.year) if item.entry.year is not None else "?"
            if is_en:
                key_str = _sanitize_en_display(key_str, fallback="[Non-English key]")
                cited_title = _sanitize_en_display(cited_title, fallback="[Non-English title]")
            if item.matched_title or item.matched_doi:
                m_title = (item.matched_title or "-").replace("|", "/")[:60]
                m_source = (item.matched_source or "").replace("|", "/")
                m_doi_val = (item.matched_doi or "").replace("|", "/")
                if is_en:
                    m_title = _sanitize_en_display(m_title, fallback="[Non-English title]")
                    m_source = _sanitize_en_display(m_source, fallback="Source") if m_source else ""
                    m_doi_val = _sanitize_en_display(m_doi_val, fallback="N/A") if m_doi_val else ""
                m_yr = str(item.matched_year) if item.matched_year is not None else "?"
                m_doi = f"`{m_doi_val}`" if m_doi_val else "N/A"
                matched_col = f"{m_title} ({m_source}, {m_yr}, {m_doi})"
            else:
                matched_col = "-"
            reason_col = item.reason.replace("|", "/")[:110]
            if is_en and reason_col:
                reason_col = _sanitize_en_display(reason_col, fallback="See citation metadata details")
            if item.published_upgrade is not None:
                up = item.published_upgrade
                up_venue = (up.published_venue or "-").replace("|", "/")[:55]
                up_doi = (up.published_doi or "").replace("|", "/")
                if is_en:
                    up_venue = _sanitize_en_display(up_venue, fallback="[Non-English venue]")
                    up_doi = _sanitize_en_display(up_doi, fallback="N/A")
                up_yr = str(up.published_year) if up.published_year is not None else "?"
                up_note = f"⬆️ {up_venue} ({up_yr}, `{up_doi}`)"
                reason_col = f"{reason_col} · {up_note}" if reason_col else up_note
            lines.append(
                f"| `{key_str}` | {badge} | {cited_title} ({cited_yr}) | {matched_col} | {reason_col} |"
            )
    else:
        if is_en:
            lines.append("- No citations were extracted for verification.")
        else:
            lines.append("- 검사 대상 인용 문헌이 추출되지 않았습니다.")
    return "\n".join(lines)


_TABLE_ISSUE_LABELS_EN: dict[str, str] = {
    "bold_mismatch": "Bold Mismatch",
    "underline_mismatch": "Underline Mismatch",
    "missing_dispersion": "Missing Dispersion",
    "impossible_significance": "Impossible Significance",
    "text_table_mismatch": "Text-Table Mismatch",
}

_TABLE_ISSUE_LABELS_KO: dict[str, str] = {
    "bold_mismatch": "Bold 최적값 불일치",
    "underline_mismatch": "Underline 2위 불일치",
    "missing_dispersion": "분산/±std 누락",
    "impossible_significance": "불가능한 통계 유의성",
    "text_table_mismatch": "본문-표 수치 불일치",
}


def format_table_audit_markdown(table_audit: TableAuditReport, *, lang: str = "ko") -> str:
    """Format deterministic Table & Statistical Consistency Audit results as Markdown."""
    is_en = str(lang or "").strip().lower().startswith("en")
    ta = table_audit

    if is_en:
        lines = [
            "### Table & Statistical Consistency Audit",
            "",
            f"- **Summary.** Source `{ta.source_type}` · Tables Parsed `{ta.tables_parsed}` · "
            f"Tables Audited `{ta.tables_audited}` · Total Issues `{ta.issue_count}` "
            f"(Bold `{ta.bold_mismatch_count}` · Underline `{ta.underline_mismatch_count}` · "
            f"Missing Dispersion `{ta.missing_dispersion_count}` · "
            f"Impossible Significance `{ta.impossible_significance_count}` · "
            f"Text-Table Mismatch `{ta.text_table_mismatch_count}`)",
        ]
        if ta.format_limited:
            lines.append(
                "- **Scope Note.** PDF/arXiv layout limitation: table styling, dispersion, and text-table "
                "structure checks are skipped (upload `.tex` or `.md` for full table auditing); "
                "plain-text impossible significance checks were executed."
            )
        for w in ta.warnings_en:
            w_clean = _sanitize_en_display(w, fallback="Table audit warning detected.")
            if w_clean:
                lines.append(f"- ⚠️ {w_clean}")
    else:
        lines = [
            "### 표·통계 일관성 감사 (Table & Statistical Consistency Audit)",
            "",
            f"- **요약.** 형식 `{ta.source_type}` · 파싱 표 `{ta.tables_parsed}`개 · "
            f"감사 대상 표 `{ta.tables_audited}`개 · 탐지 이슈 `{ta.issue_count}`건 "
            f"(Bold `{ta.bold_mismatch_count}` · Underline `{ta.underline_mismatch_count}` · "
            f"분산 누락 `{ta.missing_dispersion_count}` · 불가능 유의성 `{ta.impossible_significance_count}` · "
            f"본문-표 불일치 `{ta.text_table_mismatch_count}`)",
        ]
        if ta.format_limited:
            lines.append(
                "- **범위 안내.** PDF/arXiv 형식 한계로 표 스타일·분산·본문-표 구조 검사는 생략하고 "
                "(전체 표 감사는 `.tex` 또는 `.md` 원고에서 지원) 본문 텍스트 기반 불가능 통계 유의성 검사만 수행했습니다."
            )
        for w in ta.warnings:
            lines.append(f"- ⚠️ {w}")

    if ta.issues:
        if is_en:
            lines.extend(
                [
                    "",
                    "| Table | Severity | Check | Location | Detail |",
                    "| :--- | :---: | :--- | :--- | :--- |",
                ]
            )
        else:
            lines.extend(
                [
                    "",
                    "| 표 | 심각도 | 검사 항목 | 위치 | 상세 진단 |",
                    "| :--- | :---: | :--- | :--- | :--- |",
                ]
            )
        for iss in ta.issues:
            tbl = (iss.table_id or "-").replace("|", "/")
            if is_en:
                tbl = _sanitize_en_display(tbl, fallback="Table")
                sev = "🔴 Error" if iss.severity == "error" else "⚠️ Warning"
                chk = _TABLE_ISSUE_LABELS_EN.get(iss.issue_type, iss.issue_type)
                detail = _sanitize_en_display(
                    iss.detail_en.replace("|", "/"),
                    fallback=f"{chk} detected.",
                )
                loc_parts = [
                    _sanitize_en_display(p.replace("|", "/"), fallback="[Non-English label]")
                    for p in (iss.column, iss.row)
                    if p
                ]
                loc = " / ".join(loc_parts) if loc_parts else "-"
            else:
                sev = "🔴 오류" if iss.severity == "error" else "⚠️ 경고"
                chk = _TABLE_ISSUE_LABELS_KO.get(iss.issue_type, iss.issue_type)
                detail = iss.detail_ko.replace("|", "/")
                loc_parts = [p for p in (iss.column, iss.row) if p]
                loc = " / ".join(loc_parts).replace("|", "/") if loc_parts else "-"
            lines.append(f"| `{tbl}` | {sev} | {chk} | {loc} | {detail} |")
    else:
        if is_en:
            lines.append("- No table or statistical consistency issues were detected.")
        else:
            lines.append("- 탐지된 표·통계 일관성 이슈가 없습니다.")

    return "\n".join(lines)


_COMPLIANCE_ISSUE_LABELS_EN: dict[str, str] = {
    "pdf_metadata_leak": "PDF Metadata Leak",
    "non_anonymous_url": "Non-Anonymous URL",
    "author_block_leak": "Author Block Leak",
    "acknowledgment_or_grant_leak": "Acknowledgment / Grant Leak",
    "self_citation_phrasing": "Self-Citation Phrasing",
    "undefined_citation_key": "Undefined Citation Key",
    "uncited_bib_entry": "Uncited Bib Entry",
    "broken_latex_ref": "Broken LaTeX Ref",
    "duplicate_latex_label": "Duplicate LaTeX Label",
    "duplicate_bib_entry": "Duplicate Bib Entry",
}

_COMPLIANCE_ISSUE_LABELS_KO: dict[str, str] = {
    "pdf_metadata_leak": "PDF 메타데이터 노출",
    "non_anonymous_url": "비익명 외부 링크",
    "author_block_leak": "저자·소속 블록 노출",
    "acknowledgment_or_grant_leak": "사사·연구비 노출",
    "self_citation_phrasing": "1인칭 자기인용 표현",
    "undefined_citation_key": "미정의 인용 키",
    "uncited_bib_entry": "미인용 참고문헌",
    "broken_latex_ref": "깨진 LaTeX 참조",
    "duplicate_latex_label": "중복 LaTeX 라벨",
    "duplicate_bib_entry": "중복 참고문헌",
}


_COMPLIANCE_TARGET_FALLBACK_EN: dict[str, str] = {
    "pdf_metadata_leak": "Non-English metadata value",
    "non_anonymous_url": "Non-anonymous URL",
    "author_block_leak": "Non-English author block",
    "acknowledgment_or_grant_leak": "Korean grant/funding disclosure",
    "self_citation_phrasing": "Korean self-citation phrasing",
    "undefined_citation_key": "Non-English citation key",
    "uncited_bib_entry": "Non-English bib entry",
    "broken_latex_ref": "Non-English ref label",
    "duplicate_latex_label": "Non-English label",
    "duplicate_bib_entry": "Non-English bib pair",
}


def _clean_en_cell(text: str, fallback: str) -> str:
    return _sanitize_en_display(text, fallback=fallback)


def format_compliance_audit_markdown(compliance: ComplianceAuditReport, *, lang: str = "ko") -> str:
    """Format Double-Blind Anonymity & LaTeX/BibTeX Cross-Reference Compliance Audit as Markdown."""
    is_en = str(lang or "").strip().lower().startswith("en")
    c = compliance

    if is_en:
        db_flag = "Enabled" if c.double_blind_checked else "Skipped (Single-Blind)"
        lines = [
            "### Double-Blind Anonymity & Cross-Reference Compliance Audit",
            "",
            f"- **Summary.** Double-Blind `{db_flag}` · Total Issues `{c.issue_count}` "
            f"(Anonymity `{c.anonymity_issue_count}` · Cross-Ref `{c.crossref_issue_count}`) · "
            f"Undefined Cites `{len(c.undefined_cite_keys)}` · Uncited Bib `{len(c.uncited_bib_keys)}` · "
            f"Broken Refs `{len(c.broken_ref_labels)}` · Duplicate Labels `{len(c.duplicate_labels)}` · "
            f"Duplicate Bib Pairs `{len(c.duplicate_bib_pairs)}`",
        ]
        for w in c.warnings_en:
            w_clean = _sanitize_en_display(w, fallback="Compliance audit warning detected.")
            if w_clean:
                lines.append(f"- ⚠️ {w_clean}")
    else:
        db_flag = "활성 (더블 블라인드)" if c.double_blind_checked else "생략 (싱글 블라인드)"
        lines = [
            "### 더블 블라인드 익명성 및 교차참조 무결성 감사 (Compliance Audit)",
            "",
            f"- **요약.** 익명성 검사 `{db_flag}` · 총 이슈 `{c.issue_count}`건 "
            f"(익명성 `{c.anonymity_issue_count}`건 · 교차참조 `{c.crossref_issue_count}`건) · "
            f"미정의 인용 `{len(c.undefined_cite_keys)}`건 · 미인용 문헌 `{len(c.uncited_bib_keys)}`건 · "
            f"깨진 참조 `{len(c.broken_ref_labels)}`건 · 중복 라벨 `{len(c.duplicate_labels)}`건 · "
            f"중복 문헌 `{len(c.duplicate_bib_pairs)}`쌍",
        ]
        for w in c.warnings:
            lines.append(f"- ⚠️ {w}")

    if c.issues:
        if is_en:
            lines.extend(
                [
                    "",
                    "| Category | Severity | Check | Target | Detail |",
                    "| :--- | :---: | :--- | :--- | :--- |",
                ]
            )
        else:
            lines.extend(
                [
                    "",
                    "| 범주 | 심각도 | 검사 항목 | 대상 | 상세 진단 |",
                    "| :--- | :---: | :--- | :--- | :--- |",
                ]
            )
        for iss in c.issues:
            raw_target = (iss.target or "-").replace("|", "/")[:80]
            if is_en:
                cat = "Anonymity" if iss.category == "anonymity" else "Cross-Ref"
                sev = "🔴 Error" if iss.severity == "error" else "⚠️ Warning"
                chk = _COMPLIANCE_ISSUE_LABELS_EN.get(iss.issue_type, iss.issue_type)
                target = (
                    _COMPLIANCE_TARGET_FALLBACK_EN.get(iss.issue_type, "Non-English text excerpt")
                    if _HAS_HANGUL_RE.search(raw_target)
                    else raw_target
                )
                detail = _clean_en_cell(
                    iss.detail_en.replace("|", "/"),
                    f"{chk} detected in non-English text excerpt.",
                )
            else:
                cat = "익명성" if iss.category == "anonymity" else "교차참조"
                sev = "🔴 오류" if iss.severity == "error" else "⚠️ 경고"
                chk = _COMPLIANCE_ISSUE_LABELS_KO.get(iss.issue_type, iss.issue_type)
                target = raw_target
                detail = iss.detail_ko.replace("|", "/")
            lines.append(f"| {cat} | {sev} | {chk} | `{target}` | {detail} |")
    else:
        if is_en:
            lines.append("- No anonymity or cross-reference compliance issues were detected.")
        else:
            lines.append("- 탐지된 익명성 위반 또는 교차참조 무결성 이슈가 없습니다.")

    return "\n".join(lines)


def format_revision_diff_markdown(
    diff: RevisionDiffReport,
    verification_markdown: str | None = None,
    *,
    lang: str = "ko",
) -> str:
    """Format a v1 vs v2 RevisionDiffReport and optional rebuttal verification audit as Markdown."""
    is_en = str(lang or "").strip().lower().startswith("en")
    ws_before = _translate_word_status_en(diff.word_status_before) if is_en else diff.word_status_before
    ws_after = _translate_word_status_en(diff.word_status_after) if is_en else diff.word_status_after
    bh = diff.base_harness
    rh = diff.revised_harness

    if is_en:
        venue_name_en = _sanitize_en_display(diff.venue_name, fallback="Custom Venue")
        base_title_en = _sanitize_en_display(diff.base_title, fallback="[Non-English Title]")
        revised_title_en = _sanitize_en_display(diff.revised_title, fallback="[Non-English Title]")
        base_file_en = _sanitize_en_display(diff.base_filename or bh.source_type, fallback=bh.source_type or "manuscript")
        rev_file_en = _sanitize_en_display(diff.revised_filename or rh.source_type, fallback=rh.source_type or "manuscript")
        lines = [
            f"# Paper Referee Revision Comparison Report ({venue_name_en})",
            "",
            f"- **Base Manuscript (v1).** {base_title_en} (`{base_file_en}`)",
            f"- **Revised Manuscript (v2).** {revised_title_en} (`{rev_file_en}`)",
            f"- **Abstract Words.** `{diff.abstract_words_before:,}` → `{diff.abstract_words_after:,}` (`{diff.abstract_word_delta:+,}`)",
            f"- **Body Words.** `{diff.body_words_before:,}` ({ws_before}) → `{diff.body_words_after:,}` ({ws_after}) (`{diff.body_word_delta:+,}`)",
            f"- **Overall Text Change Ratio.** `{diff.overall_change_ratio:.1%}`",
            f"- **Audit Issue Resolution.** Resolved `{len(diff.resolved_issues_en)}` · Persisting `{len(diff.persisting_issues_en)}` · New Regressions `{len(diff.new_issues_en)}`",
            f"- **Table / Compliance Issues.** Table `{bh.table_audit.issue_count}` → `{rh.table_audit.issue_count}` · Compliance `{bh.compliance_audit.issue_count}` → `{rh.compliance_audit.issue_count}`",
        ]
    else:
        lines = [
            f"# Paper Referee 개정판 전후 비교 리포트 ({diff.venue_name})",
            "",
            f"- **기준 원고 (v1).** {diff.base_title} (`{diff.base_filename or bh.source_type}`)",
            f"- **개정 원고 (v2).** {diff.revised_title} (`{diff.revised_filename or rh.source_type}`)",
            f"- **초록 단어 수.** `{diff.abstract_words_before:,}` → `{diff.abstract_words_after:,}` (`{diff.abstract_word_delta:+,}`)",
            f"- **본문 단어 수.** `{diff.body_words_before:,}` ({ws_before}) → `{diff.body_words_after:,}` ({ws_after}) (`{diff.body_word_delta:+,}`)",
            f"- **전체 텍스트 변경률.** `{diff.overall_change_ratio:.1%}`",
            f"- **결정론적 이슈 변화.** 해결 `{len(diff.resolved_issues)}`건 · 미해결 지속 `{len(diff.persisting_issues)}`건 · 신규 회귀 `{len(diff.new_issues)}`건",
            f"- **표·컴플라이언스 이슈.** 표 감사 `{bh.table_audit.issue_count}` → `{rh.table_audit.issue_count}` · 컴플라이언스 `{bh.compliance_audit.issue_count}` → `{rh.compliance_audit.issue_count}`",
        ]

    if diff.has_stage1_delta:
        lines.extend(["", "---", ""])
        if is_en:
            v_before = _sanitize_en_display(diff.verdict_before or "N/A", fallback="N/A")
            v_after = _sanitize_en_display(diff.verdict_after or "N/A", fallback="N/A")
            lines.extend(
                [
                    "## Stage 1 Screening Score Delta",
                    "",
                    f"- **Overall Score.** `{diff.overall_score_before}` → `{diff.overall_score_after}` (`{diff.overall_score_delta:+.1f}`)",
                    f"- **Desk-Pass Probability.** `{diff.desk_pass_before:.0%}` → `{diff.desk_pass_after:.0%}` (`{diff.desk_pass_delta:+.1%}`)"
                    if diff.desk_pass_before is not None and diff.desk_pass_after is not None and diff.desk_pass_delta is not None
                    else "- **Desk-Pass Probability.** N/A",
                    f"- **Composite Verdict.** `{v_before}` → `{v_after}`",
                ]
            )
            if diff.reviewer_deltas:
                lines.extend(
                    [
                        "",
                        "### Reviewer Panel Score Shifts",
                        "",
                        "| Reviewer | v1 Score | v2 Score | Delta |",
                        "| :--- | :---: | :---: | :---: |",
                    ]
                )
                for rd in diff.reviewer_deltas:
                    lbl = _sanitize_en_display(
                        (rd.label_en or rd.key).replace("|", "/"),
                        fallback=_sanitize_en_display(rd.key, fallback="Reviewer"),
                    )
                    lines.append(f"| {lbl} | `{rd.score_before:.1f}` | `{rd.score_after:.1f}` | `{rd.score_delta:+.1f}` |")
            if diff.part_deltas:
                lines.extend(
                    [
                        "",
                        "### 5-Part Score Shifts",
                        "",
                        "| Manuscript Part | v1 Score | v2 Score | Delta |",
                        "| :--- | :---: | :---: | :---: |",
                    ]
                )
                for pd in diff.part_deltas:
                    lbl = _sanitize_en_display(
                        (pd.label_en or PART_LABELS_EN.get(pd.key, pd.key)).replace("|", "/"),
                        fallback="Manuscript Part",
                    )
                    lines.append(f"| {lbl} | `{pd.score_before:.1f}` | `{pd.score_after:.1f}` | `{pd.score_delta:+.1f}` |")
        else:
            v_before = diff.verdict_before_ko or diff.verdict_before or "N/A"
            v_after = diff.verdict_after_ko or diff.verdict_after or "N/A"
            lines.extend(
                [
                    "## Stage 1 스크리닝 점수 변화",
                    "",
                    f"- **종합 점수.** `{diff.overall_score_before}` → `{diff.overall_score_after}` (`{diff.overall_score_delta:+.1f}점`)",
                    f"- **데스크 통과 확률.** `{diff.desk_pass_before:.0%}` → `{diff.desk_pass_after:.0%}` (`{diff.desk_pass_delta:+.1%}`)"
                    if diff.desk_pass_before is not None and diff.desk_pass_after is not None and diff.desk_pass_delta is not None
                    else "- **데스크 통과 확률.** N/A",
                    f"- **종합 판정.** `{v_before}` → `{v_after}`",
                ]
            )
            if diff.reviewer_deltas:
                lines.extend(
                    [
                        "",
                        "### 심사위원별 점수 변화",
                        "",
                        "| 심사위원 | v1 점수 | v2 점수 | 변화량 |",
                        "| :--- | :---: | :---: | :---: |",
                    ]
                )
                for rd in diff.reviewer_deltas:
                    lines.append(f"| {rd.label} | `{rd.score_before:.1f}` | `{rd.score_after:.1f}` | `{rd.score_delta:+.1f}` |")
            if diff.part_deltas:
                lines.extend(
                    [
                        "",
                        "### 5대 파트별 점수 변화",
                        "",
                        "| 논문 파트 | v1 점수 | v2 점수 | 변화량 |",
                        "| :--- | :---: | :---: | :---: |",
                    ]
                )
                for pd in diff.part_deltas:
                    lines.append(f"| {pd.label} | `{pd.score_before:.1f}` | `{pd.score_after:.1f}` | `{pd.score_delta:+.1f}` |")

    # Section Deltas
    lines.extend(["", "---", ""])
    if is_en:
        lines.extend(
            [
                "## Section-by-Section Revision Deltas",
                "",
                "| Section | v1 Words | v2 Words | Word Delta | Change Ratio |",
                "| :--- | :---: | :---: | :---: | :---: |",
            ]
        )
    else:
        lines.extend(
            [
                "## 섹션별 분량 및 변경률 비교",
                "",
                "| 섹션 | v1 단어 수 | v2 단어 수 | 증감 | 변경률 |",
                "| :--- | :---: | :---: | :---: | :---: |",
            ]
        )
    for sd in diff.section_deltas:
        sec_disp = (
            _sanitize_en_display(sd.section.replace("|", "/"), fallback="Section")
            if is_en
            else sd.section.replace("|", "/")
        )
        lines.append(
            f"| {sec_disp} | `{sd.words_before:,}` | `{sd.words_after:,}` | `{sd.word_delta:+,}` | `{sd.change_ratio:.1%}` |"
        )

    # Issue Resolution
    lines.extend(["", "---", ""])
    resolved_list = diff.resolved_issues_en if is_en else diff.resolved_issues
    persisting_list = diff.persisting_issues_en if is_en else diff.persisting_issues
    new_list = diff.new_issues_en if is_en else diff.new_issues

    if is_en:
        lines.extend(["## Deterministic Audit Issue Resolution", ""])
        lines.append(f"### Resolved Issues ({len(resolved_list)})")
        lines.extend([f"- ✅ {_clean_en_cell(item, 'Resolved issue')}" for item in resolved_list] or ["- None"])
        lines.extend(["", f"### Persisting Issues ({len(persisting_list)})"])
        lines.extend([f"- ⚠️ {_clean_en_cell(item, 'Persisting issue')}" for item in persisting_list] or ["- None"])
        lines.extend(["", f"### Newly Introduced Regressions ({len(new_list)})"])
        lines.extend([f"- 🔴 {_clean_en_cell(item, 'New regression')}" for item in new_list] or ["- None"])
    else:
        lines.extend(["## 결정론적 감사 이슈 해결 현황", ""])
        lines.append(f"### 해결된 이슈 ({len(resolved_list)}건)")
        lines.extend([f"- ✅ {item}" for item in resolved_list] or ["- 없음"])
        lines.extend(["", f"### 미해결 지속 이슈 ({len(persisting_list)}건)"])
        lines.extend([f"- ⚠️ {item}" for item in persisting_list] or ["- 없음"])
        lines.extend(["", f"### 신규 발생 회귀 이슈 ({len(new_list)}건)"])
        lines.extend([f"- 🔴 {item}" for item in new_list] or ["- 없음"])

    # Bibliography Changes
    lines.extend(["", "---", ""])
    if is_en:
        lines.extend(["## Bibliography Changes", ""])
        lines.append(f"### Added Citations ({len(diff.added_citations)})")
        lines.extend(
            [f"- ➕ {_sanitize_en_display(c, fallback='[Non-English citation]')}" for c in diff.added_citations]
            or ["- None"]
        )
        lines.extend(["", f"### Removed Citations ({len(diff.removed_citations)})"])
        lines.extend(
            [f"- ➖ {_sanitize_en_display(c, fallback='[Non-English citation]')}" for c in diff.removed_citations]
            or ["- None"]
        )
        lines.extend(["", f"### Upgraded Preprint Citations ({len(diff.upgraded_citations)})"])
        lines.extend(
            [f"- ⬆️ {_sanitize_en_display(c, fallback='[Non-English citation]')}" for c in diff.upgraded_citations]
            or ["- None"]
        )
    else:
        lines.extend(["## 참고문헌 변경 내역", ""])
        lines.append(f"### 신규 추가 인용 ({len(diff.added_citations)}건)")
        lines.extend([f"- ➕ {c}" for c in diff.added_citations] or ["- 없음"])
        lines.extend(["", f"### 삭제된 인용 ({len(diff.removed_citations)}건)"])
        lines.extend([f"- ➖ {c}" for c in diff.removed_citations] or ["- 없음"])
        lines.extend(["", f"### 출판본으로 업그레이드된 프리프린트 ({len(diff.upgraded_citations)}건)"])
        lines.extend([f"- ⬆️ {c}" for c in diff.upgraded_citations] or ["- 없음"])

    if verification_markdown and verification_markdown.strip():
        lines.extend(
            [
                "",
                "---",
                "",
                "## Rebuttal Fulfillment Verification" if is_en else "## 리버털 이행 검증 결과",
                "",
                verification_markdown.strip(),
            ]
        )

    return "\n".join(lines) + "\n"


def format_stage1_markdown_blocks(report: Stage1Report, *, lang: str = "ko") -> tuple[str, str, str, str, str]:
    """Return 5 formatted Markdown blocks: (banner, reviewers, parts, citations, trace)."""
    is_en = str(lang or "").strip().lower().startswith("en")
    vp = report.avg_verdict_probs
    ld = report.loop_delta
    h = report.harness_report
    min_w, max_w = h.recommended_word_range
    v_count = len(report.all_venue_fits)

    if is_en:
        status_icon = "⚠️ Scope Mismatch Warning" if report.scope_mismatch else "✅ Stage 1 Screening Complete"
        venue_name_en = _sanitize_en_display(report.venue_name, fallback="Target Venue")
        extracted_title_en = _sanitize_en_display(h.extracted_title, fallback="[Non-English Title]")
        domain_en = _sanitize_en_display(
            DOMAIN_LABELS_EN.get(report.detected_domain_code, report.detected_domain_code or "Unknown"),
            fallback="Unknown",
        )
        top_v = report.all_venue_fits[0] if report.all_venue_fits else None
        if report.scope_mismatch:
            top_cands = [v for v in report.all_venue_fits if not v.is_selected][:3]
            if top_cands:
                sug_str = " · ".join(
                    f"{_sanitize_en_display(v.venue_name, fallback='Candidate Venue')} ({v.fit_prob:.0%})"
                    for v in top_cands
                )
            else:
                raw_sug = (report.suggested_venue or "").replace(
                    "해당 분야 Q1 전문 학술지", "Relevant Q1 Specialist Venue"
                )
                sug_str = _sanitize_en_display(raw_sug, fallback="Relevant Q1 Specialist Venue")
            scope_msg = (
                f"Detected primary domain is '{domain_en}', which diverges from the aims and scope of "
                f"'{venue_name_en}' (fit probability {report.venue_scope_fit_prob:.0%}). "
                f"Top recommended venues across {v_count} candidates: {sug_str}."
            )
        else:
            top_note = (
                f" Top scope match across {v_count} venues is "
                f"'{_sanitize_en_display(top_v.venue_name, fallback='Candidate Venue')}' ({top_v.fit_prob:.0%})."
                if top_v is not None
                else ""
            )
            scope_msg = (
                f"Detected primary domain is '{domain_en}', matching the aims and scope of "
                f"'{venue_name_en}' (fit probability {report.venue_scope_fit_prob:.0%}).{top_note}"
            )

        arxiv_line = ""
        if report.arxiv_primary is not None:
            ap = report.arxiv_primary
            ap_code = _sanitize_en_display(ap.code, fallback="cs.LG")
            ap_name = _sanitize_en_display(ap.name, fallback="arXiv Category")
            cl_str = (
                " · Cross-list "
                + ", ".join(
                    f"`{_sanitize_en_display(c.code, fallback='cs')}` "
                    f"({_sanitize_en_display(c.name, fallback='Category')} `{c.prob:.0%}`)"
                    for c in report.arxiv_cross_lists
                )
                if report.arxiv_cross_lists
                else ""
            )
            arxiv_line = (
                f"- **Recommended arXiv Preprint Category.** Primary `{ap_code}` "
                f"({ap_name} · `{ap.prob:.0%}`){cl_str}"
            )

        sec_summary = (
            " · ".join(
                f"{_sanitize_en_display(k, fallback='Section')} `{v:,}` words"
                for k, v in h.section_word_counts.items()
            )
            if h.section_word_counts
            else "Not detected"
        )
        if h.external_url_status:
            ok_cnt = sum(1 for st in h.external_url_status.values() if ("정상" in st or "200" in st or "(OK)" in st))
            url_summary = f"{ok_cnt}/{len(h.external_url_status)} reachable"
        elif h.external_urls:
            url_summary = f"{len(h.external_urls)} detected"
        else:
            url_summary = "None detected"

        wc_status_en = _translate_word_status_en(h.word_count_status)
        binary_label_en = "Pass (Proceed to Review)" if report.binary_pass else "Desk Reject"
        verdict_en = _sanitize_en_display(
            report.verdict or VERDICT_SHORT_EN.get(report.verdict_idx, "Major Revision"),
            fallback=VERDICT_SHORT_EN.get(report.verdict_idx, "Major Revision"),
        )

        banner_lines = [
            f"### {status_icon} · {venue_name_en}",
            "",
            f"- **Extracted Title.** {extracted_title_en}",
            f"- **Detected Domain & Scope Fit.** {scope_msg}",
            *([arxiv_line] if arxiv_line else []),
            f"- **Initial Desk Screening.** **{binary_label_en}** (Desk-pass probability `{report.desk_pass_prob:.0%}`)",
            f"- **4-Level Composite Verdict.** **{verdict_en}** · Score **{report.overall_score}/100** (Mean confidence `{report.confidence:.2f}`)",
            f"- **Verdict Probability Distribution.** Accept `{vp.get('3', 0):.0%}` | Minor Revision `{vp.get('2', 0):.0%}` | "
            f"Major Revision `{vp.get('1', 0):.0%}` | Reject `{vp.get('0', 0):.0%}`",
            f"- **Harness Length & URL Audit.** Abstract `{h.abstract_word_count:,}` words (Max `{h.abstract_max_words:,}`) · "
            f"Body `{h.body_word_count:,}` words (Recommended `{min_w:,}-{max_w:,}` · `{wc_status_en}`) · "
            f"External URLs `{url_summary}`",
            f"- **Section Word Distribution.** {sec_summary}",
        ]
        if h.unreferenced_labels:
            unref_en = ", ".join(
                _sanitize_en_display(lbl, fallback="non-english-label") for lbl in h.unreferenced_labels
            )
            banner_lines.append(f"- **Unreferenced LaTeX Labels.** `{unref_en}`")
        if ld.get("has_delta"):
            banner_lines.append(
                f"- **Pass 1 → Pass 2 Recalibration Delta (OpenAlex Prior Art).** Overall `{ld['score_100_delta']:+.1f}`, "
                f"Min Confidence `{ld['min_conf_delta']:+.3f}`, Disagreement std `{ld['std_delta']:+.3f}`, "
                f"Novelty `{ld['novelty_100_delta']:+.1f}`"
            )

        if report.all_venue_fits:
            banner_lines.extend(
                [
                    "",
                    f"#### {v_count}-Venue Simultaneous Scope-Fit Ranking (`{report.provider}:{report.stage1_model}` · {report.question_count} questions)",
                    "",
                    "| Rank | Discipline | Venue | Fit Prob | Confidence | Note |",
                    "| :---: | :--- | :--- | :---: | :---: | :--- |",
                ]
            )
            for rank, vf in enumerate(report.all_venue_fits, start=1):
                tag = "Selected" if vf.is_selected else ("Top-3 Fit" if rank <= 3 else "")
                cat_en = _sanitize_en_display(
                    CATEGORY_LABELS_EN.get(vf.category, vf.category).replace("|", "/"),
                    fallback="General",
                )
                vf_name_en = _sanitize_en_display(vf.venue_name.replace("|", "/"), fallback="Custom Venue")
                banner_lines.append(
                    f"| {rank} | {cat_en} | {vf_name_en} | `{vf.fit_prob:.0%}` | `{vf.confidence:.2f}` | {tag} |"
                )
        banner_md = "\n".join(banner_lines)

        profile_en = (
            "Custom Synthesized 4-Reviewer Panel"
            if "Custom" in (report.persona_profile_label or "")
            else _sanitize_en_display(
                PERSONA_PROFILE_LABELS_EN.get(report.persona_profile, report.persona_profile),
                fallback="Specialist Panel",
            )
        )
        profile_suffix = f" · {profile_en}" if profile_en else ""
        rev_lines = [
            f"### 4-Reviewer Specialist Panel Evaluation{profile_suffix} (Disagreement std `{report.reviewer_disagreement_std}`)",
            "",
            "| Reviewer Role | Primary Focus | Verdict | Score (/100) | Confidence | R / Mj / Mn / A Probs |",
            "| :--- | :--- | :--- | :---: | :---: | :--- |",
        ]
        for r in report.reviewer_scores:
            p = r.probabilities
            prob_str = f"{p.get('0', 0):.0%} / {p.get('1', 0):.0%} / {p.get('2', 0):.0%} / {p.get('3', 0):.0%}"
            v_lbl = _sanitize_en_display(
                VERDICT_SHORT_EN.get(r.top_verdict_idx, r.top_verdict_label),
                fallback="Major Revision",
            )
            role_en = _sanitize_en_display(
                r.role.replace("|", "/"),
                fallback=_sanitize_en_display(r.id, fallback="Specialist Reviewer"),
            )
            focus_en = _sanitize_en_display(
                _english_reviewer_focus(r.id, r.focus).replace("|", "/"),
                fallback="Specialist Peer Evaluation",
            )
            rev_lines.append(
                f"| {role_en} | {focus_en} | **{v_lbl}** | `{r.score}` | `{r.confidence:.2f}` | {prob_str} |"
            )
        reviewers_md = "\n".join(rev_lines)

        weak_keys = {p.key for p in report.weakest_parts}
        part_lines = [
            "### 5-Part Breakdown & Weakest Section Diagnosis",
            "",
            "| Manuscript Part | Score (/100) | 0-3 Scale | Confidence | Status |",
            "| :--- | :---: | :---: | :---: | :--- |",
        ]
        for p in report.part_scores:
            badge = "🔴 Needs Revision" if p.key in weak_keys else "🟢 Solid"
            p_lbl = _sanitize_en_display(
                PART_LABELS_EN.get(p.key, p.label).replace("|", "/"),
                fallback=_sanitize_en_display(p.key, fallback="Manuscript Part"),
            )
            part_lines.append(
                f"| {p_lbl} | `{p.score}` | `{p.raw_score_0_3:.2f} / 3.0` | `{p.confidence:.2f}` | {badge} |"
            )
        parts_md = "\n".join(part_lines)

        citations_md = format_citation_audit_markdown(h.citation_audit, lang="en")

        trace_lines = [
            f"### Harness, Context & Loop Execution Log (`{report.passes_run}` pass(es) · `{report.stage1_elapsed_sec}s`)",
            "",
        ]
        en_warnings = format_harness_warnings_en(h)

        for log_item in report.trace_log:
            if not _HAS_HANGUL_RE.search(log_item):
                trace_lines.append(f"- {log_item}")
        if en_warnings:
            trace_lines.append("\n**Harness Formatting, Table & Citation Warnings**")
            for w in en_warnings:
                trace_lines.append(f"- {w}")
        if h.external_url_status:
            trace_lines.append("\n**External URL Reachability Checks**")
            for u, st in h.external_url_status.items():
                u_en = _sanitize_en_display(u, fallback="[non-english-url]")
                st_en = _translate_url_status_en(st)
                trace_lines.append(f"- `{u_en}` → {st_en}")
        if report.related_papers:
            trace_lines.append("\n**OpenAlex Prior Art Retrieved During Recalibration Loop**")
            for rp in report.related_papers:
                rp_id = _sanitize_en_display(rp.work_id, fallback="Work")
                rp_pub = _sanitize_en_display(rp.published, fallback="N/A")
                rp_venue = _sanitize_en_display(rp.venue, fallback="Venue")
                rp_title = _sanitize_en_display(rp.title, fallback="[Non-English Paper Title]")
                trace_lines.append(f"- `{rp_id}` ({rp_pub} · {rp_venue}) {rp_title}")
        trace_md = "\n".join(trace_lines)

        return banner_md, reviewers_md, parts_md, citations_md, trace_md

    status_icon = "⚠️ 스코프 불일치 경고" if report.scope_mismatch else "✅ 1차 심사 완료"

    arxiv_line = ""
    if report.arxiv_primary is not None:
        ap = report.arxiv_primary
        cl_str = (
            " · 교차 등록 추천 "
            + ", ".join(f"`{c.code}` ({c.label_ko} `{c.prob:.0%}`)" for c in report.arxiv_cross_lists)
            if report.arxiv_cross_lists
            else ""
        )
        arxiv_line = (
            f"- **arXiv 프리프린트 투고 추천 도메인.** 주 카테고리 `{ap.code}` "
            f"({ap.name} · {ap.label_ko} · `{ap.prob:.0%}`){cl_str}"
        )

    sec_summary = (
        " · ".join(f"{k} `{v:,}`단어" for k, v in h.section_word_counts.items())
        if h.section_word_counts
        else "미검출"
    )
    if h.external_url_status:
        ok_cnt = sum(1 for st in h.external_url_status.values() if "정상" in st)
        url_summary = f"{len(h.external_url_status)}건 중 {ok_cnt}건 접속 정상"
    elif h.external_urls:
        url_summary = f"{len(h.external_urls)}건 검출"
    else:
        url_summary = "본문 외부 링크 미검출"

    banner_lines = [
        f"### {status_icon} · {report.venue_name}",
        "",
        f"- **추출 논문 제목.** {h.extracted_title}",
        f"- **자동 감지 분야 및 스코프 판정.** {report.scope_message}",
        *([arxiv_line] if arxiv_line else []),
        f"- **1차 합·불 판정.** **{report.binary_pass_label}** (데스크 통과 확률 `{report.desk_pass_prob:.0%}`)",
        f"- **4단계 종합 등급.** **{report.verdict_label_ko or report.verdict}** · 100점 환산 **{report.overall_score}점** (평균 신뢰도 `{report.confidence:.2f}`)",
        f"- **등급별 확률 분포.** 게재 `{vp.get('3', 0):.0%}` | 수정 후 게재 `{vp.get('2', 0):.0%}` | "
        f"수정 후 재심사 `{vp.get('1', 0):.0%}` | 불합격 `{vp.get('0', 0):.0%}`",
        f"- **하네스 분량 · 링크 검증.** 초록 `{h.abstract_word_count:,}`단어 (상한 `{h.abstract_max_words:,}`단어) · "
        f"본문 `{h.body_word_count:,}`단어 (권장 `{min_w:,}~{max_w:,}`단어 · `{h.word_count_status}`) · "
        f"외부 링크 `{url_summary}`",
        f"- **섹션별 단어 수 분포.** {sec_summary}",
    ]
    if h.unreferenced_labels:
        banner_lines.append(f"- **미인용 LaTeX 라벨.** `{', '.join(h.unreferenced_labels)}`")
    if ld.get("has_delta"):
        banner_lines.append(
            f"- **Pass 1 → Pass 2 루프 보정 변화량 (OpenAlex 선행연구 보강).** 종합 `{ld['score_100_delta']:+.1f}점`, "
            f"최저 신뢰도 `{ld['min_conf_delta']:+.3f}`, 이견 std `{ld['std_delta']:+.3f}`, "
            f"차별성 `{ld['novelty_100_delta']:+.1f}점`"
        )

    if report.all_venue_fits:
        banner_lines.extend(
            [
                "",
                f"#### {v_count}개 저널 동시 스코프 적합도 랭킹 (`{report.provider}:{report.stage1_model}` · {report.question_count}문항)",
                "",
                "| 순위 | 분야 | 학술지 | 적합 확률 | 신뢰도 | 비고 |",
                "| :---: | :--- | :--- | :---: | :---: | :--- |",
            ]
        )
        for rank, vf in enumerate(report.all_venue_fits, start=1):
            tag = "선택 저널" if vf.is_selected else ("Top-3 추천" if rank <= 3 else "")
            banner_lines.append(
                f"| {rank} | {vf.category} | {vf.venue_name} | `{vf.fit_prob:.0%}` | `{vf.confidence:.2f}` | {tag} |"
            )
    banner_md = "\n".join(banner_lines)

    profile_suffix = f" · {report.persona_profile_label}" if report.persona_profile_label else ""
    rev_lines = [
        f"### 선택 학술지 맞춤 4인 독립 심사위원 평가 비교{profile_suffix} (의견 불일치 std `{report.reviewer_disagreement_std}`)",
        "",
        "| 심사위원 페르소나 | 핵심 검토 초점 | 추천 등급 | 100점 환산 | 신뢰도 | 불합 / 재심 / 수정게재 / 게재 확률 |",
        "| :--- | :--- | :--- | :---: | :---: | :--- |",
    ]
    for r in report.reviewer_scores:
        p = r.probabilities
        prob_str = f"{p.get('0', 0):.0%} / {p.get('1', 0):.0%} / {p.get('2', 0):.0%} / {p.get('3', 0):.0%}"
        rev_lines.append(
            f"| {r.name} | {r.focus} | **{r.top_verdict_label}** | `{r.score}` | `{r.confidence:.2f}` | {prob_str} |"
        )
    reviewers_md = "\n".join(rev_lines)

    weak_keys = {p.key for p in report.weakest_parts}
    part_lines = [
        "### 5대 파트별 세분화 점수 및 취약 파트 진단",
        "",
        "| 논문 파트 | 100점 환산 | 3점 척도 | 신뢰도 | 상태 |",
        "| :--- | :---: | :---: | :---: | :--- |",
    ]
    for p in report.part_scores:
        badge = "🔴 보완 시급" if p.key in weak_keys else "🟢 양호"
        part_lines.append(
            f"| {p.label} | `{p.score}` | `{p.raw_score_0_3:.2f} / 3.0` | `{p.confidence:.2f}` | {badge} |"
        )
    parts_md = "\n".join(part_lines)

    citations_md = format_citation_audit_markdown(h.citation_audit, lang="ko")

    trace_lines = [
        f"### Harness · Context · Loop 실행 로그 (총 `{report.passes_run}`회 추론 · `{report.stage1_elapsed_sec}s`)",
        "",
    ]
    for log_item in report.trace_log:
        trace_lines.append(f"- {log_item}")
    if h.warnings:
        trace_lines.append("\n**하네스 규격·인용 경고**")
        for w in h.warnings:
            trace_lines.append(f"- {w}")
    if h.external_url_status:
        trace_lines.append("\n**본문 외부 링크 접속 검증**")
        for u, st in h.external_url_status.items():
            trace_lines.append(f"- `{u}` → {st}")
    if report.related_papers:
        trace_lines.append("\n**루프 단계에서 보강된 유사 OpenAlex 선행연구**")
        for rp in report.related_papers:
            trace_lines.append(f"- `{rp.work_id}` ({rp.published} · {rp.venue}) {rp.title}")
    trace_md = "\n".join(trace_lines)

    return banner_md, reviewers_md, parts_md, citations_md, trace_md


def export_review_markdown(
    bundle: ManuscriptBundle,
    stage1_report: Stage1Report,
    stage2_markdown: str | None,
    venue: VenueSpec,
    *,
    stage2_mode: str = "critique",
    stage2_model: str = "",
    lang: str = "ko",
) -> str:
    """Export the complete Stage 1 + Harness + Citation Audit + Stage 2 peer review report as Markdown."""
    is_en = str(lang or "").strip().lower().startswith("en")
    banner_md, reviewers_md, parts_md, citations_md, trace_md = format_stage1_markdown_blocks(
        stage1_report, lang=lang
    )
    h = stage1_report.harness_report
    table_audit_md = format_table_audit_markdown(h.table_audit, lang=lang)
    compliance_audit_md = format_compliance_audit_markdown(h.compliance_audit, lang=lang)
    min_w, max_w = h.recommended_word_range
    mermaid_text = build_review_graph().to_mermaid()

    if is_en:
        wc_status_en = _translate_word_status_en(h.word_count_status)
        venue_name_en = _sanitize_en_display(venue.name, fallback="Target Venue")
        bundle_title_en = _sanitize_en_display(bundle.title, fallback="[Non-English Title]")
        input_ref_en = _sanitize_en_display(
            bundle.filename or bundle.arxiv_id or "inline",
            fallback=bundle.source_type or "inline",
        )
        publisher_en = _sanitize_en_display(venue.publisher or "N/A", fallback="N/A")
        issn_en = _sanitize_en_display(venue.issn or "N/A", fallback="N/A")
        sections = [
            f"# Paper Referee Review Report ({venue_name_en})",
            "",
            f"- **Manuscript Title.** {bundle_title_en}",
            f"- **Input Source.** `{bundle.source_type}` (`{input_ref_en}`)",
            f"- **Target Venue.** {venue_name_en} (Publisher: {publisher_en} · ISSN: `{issn_en}`)",
            f"- **Abstract & Body Length.** Abstract {h.abstract_word_count:,} words (Max {h.abstract_max_words:,}) · "
            f"Body {h.body_word_count:,} words (Recommended {min_w:,}-{max_w:,} · {wc_status_en}) · "
            f"Total {h.total_word_count:,} words · {h.page_count} pp · {h.file_size_mb} MB",
            f"- **Stage 1 Engine.** `{stage1_report.provider}:{stage1_report.stage1_model}` "
            f"({stage1_report.question_count} questions · {stage1_report.passes_run} pass(es) · {stage1_report.stage1_elapsed_sec}s)",
            "",
            "---",
            "",
            banner_md,
            "",
            "---",
            "",
            reviewers_md,
            "",
            "---",
            "",
            parts_md,
            "",
            "---",
            "",
            citations_md,
            "",
            "---",
            "",
            table_audit_md,
            "",
            "---",
            "",
            compliance_audit_md,
            "",
            "---",
            "",
            trace_md,
            "",
            "```mermaid",
            mermaid_text,
            "```",
        ]

        if stage2_markdown and stage2_markdown.strip():
            mode_label = _sanitize_en_display(
                STAGE2_ACTION_MODES_EN.get(stage2_mode, {}).get("label", stage2_mode),
                fallback="Deep Analysis",
            )
            stage2_model_en = _sanitize_en_display(stage2_model, fallback="model") if stage2_model else ""
            model_tag = f" · `{stage2_model_en}`" if stage2_model_en else ""
            sections.extend(
                [
                    "",
                    "---",
                    "",
                    f"## Stage 2 Deep Analysis ({mode_label}{model_tag})",
                    "",
                    stage2_markdown.strip(),
                ]
            )
        return "\n".join(sections) + "\n"

    sections = [
        f"# Paper Referee 심사 리포트 ({venue.name})",
        "",
        f"- **논문 제목.** {bundle.title}",
        f"- **입력 소스.** `{bundle.source_type}` (`{bundle.filename or bundle.arxiv_id or 'inline'}`)",
        f"- **목표 학술지.** {venue.name} (Publisher: {venue.publisher or 'N/A'} · ISSN: `{venue.issn or 'N/A'}`)",
        f"- **초록 · 본문 분량.** 초록 {h.abstract_word_count:,}단어 (상한 {h.abstract_max_words:,}단어) · "
        f"본문 {h.body_word_count:,}단어 (권장 {min_w:,}~{max_w:,}단어 · {h.word_count_status}) · "
        f"총 {h.total_word_count:,}단어 · {h.page_count}쪽 · {h.file_size_mb} MB",
        f"- **Stage 1 엔진.** `{stage1_report.provider}:{stage1_report.stage1_model}` "
        f"({stage1_report.question_count}문항 · {stage1_report.passes_run}회 추론 · {stage1_report.stage1_elapsed_sec}s)",
        "",
        "---",
        "",
        banner_md,
        "",
        "---",
        "",
        reviewers_md,
        "",
        "---",
        "",
        parts_md,
        "",
        "---",
        "",
        citations_md,
        "",
        "---",
        "",
        table_audit_md,
        "",
        "---",
        "",
        compliance_audit_md,
        "",
        "---",
        "",
        trace_md,
        "",
        "```mermaid",
        mermaid_text,
        "```",
    ]

    if stage2_markdown and stage2_markdown.strip():
        mode_label = STAGE2_ACTION_MODES.get(stage2_mode, {}).get("label", stage2_mode)
        model_tag = f" · `{stage2_model}`" if stage2_model else ""
        sections.extend(
            [
                "",
                "---",
                "",
                f"## Stage 2 심층 분석 ({mode_label}{model_tag})",
                "",
                stage2_markdown.strip(),
            ]
        )

    return "\n".join(sections) + "\n"
