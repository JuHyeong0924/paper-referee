"""Deterministic manuscript loaders (PDF, LaTeX, Markdown, arXiv) and pre-LLM harness auditing."""

from __future__ import annotations

import io
from pathlib import Path
import re
from typing import Any
import urllib.parse
import xml.etree.ElementTree as ET

import httpx
from pypdf import PdfReader

from .citations import audit_citations, parse_bibtex_entries, parse_text_references
from .models import (
    CitationAuditReport,
    HarnessReport,
    ManuscriptBundle,
    ManuscriptSourceType,
    TableAuditReport,
    VenueSpec,
)
from .tables import audit_manuscript_tables

MAX_PDF_SIZE_MB = 50.0
HARNESS_HEADERS = {"User-Agent": "PaperRefereeHarness/1.0 (+https://openalex.org)"}

BOILERPLATE_URL_RULES: tuple[tuple[str, str], ...] = (
    ("doi.org", ""),
    ("dx.doi.org", ""),
    ("creativecommons.org", ""),
    ("orcid.org", ""),
    ("arxiv.org", "/abs"),
    ("arxiv.org", "/pdf"),
    ("elsevier.com", "/locate"),
    ("springer.com", ""),
    ("ieee.org", "/publications_standards"),
    ("example.com", ""),
    ("example.org", ""),
    ("localhost", ""),
    ("127.0.0.1", ""),
)

SECTION_BUCKET_ORDER: tuple[str, ...] = (
    "Abstract",
    "Introduction",
    "Related Work",
    "Methodology",
    "Experiments / Results",
    "Discussion / Conclusion",
    "References",
    "Appendix",
)


def _count_words(text: str) -> int:
    if not text:
        return 0
    return len(re.findall(r"[A-Za-z0-9가-힣]+(?:[-'’][A-Za-z0-9가-힣]+)*", text))


def _is_boilerplate_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return True
    host = (parsed.netloc or "").lower().split(":")[0]
    path = (parsed.path or "").lower()
    if not host or "." not in host:
        return True
    if any(token in url.lower() for token in ("your-domain", "placeholder", "example-url", "<url>")):
        return True
    for domain_rule, path_prefix in BOILERPLATE_URL_RULES:
        host_match = host == domain_rule or host.endswith("." + domain_rule)
        if host_match and (not path_prefix or path.startswith(path_prefix)):
            return True
    return False


def _extract_external_urls(body_text: str, full_text: str, limit: int = 5) -> list[str]:
    pattern = re.compile(r"https?://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s<>\"'()\[\]{}]*)?")

    def _collect(source_text: str) -> list[str]:
        found: list[str] = []
        seen_norm: set[str] = set()
        for raw_u in pattern.findall(source_text):
            cleaned = raw_u.rstrip(".,;:)]}'\"")
            if not cleaned or _is_boilerplate_url(cleaned):
                continue
            norm = cleaned.rstrip("/").lower()
            if norm in seen_norm:
                continue
            seen_norm.add(norm)
            found.append(cleaned)
            if len(found) >= limit:
                break
        return found

    urls = _collect(body_text)
    if not urls and full_text and full_text != body_text:
        urls = _collect(full_text)
    return urls


def _check_url_reachability(
    url: str,
    timeout: float = 4.0,
    http_client: httpx.Client | None = None,
) -> str:
    own_client = http_client is None
    client = http_client or httpx.Client(headers=HARNESS_HEADERS, timeout=timeout, follow_redirects=True)
    try:
        for method in ("HEAD", "GET"):
            try:
                resp = client.request(method, url, headers=HARNESS_HEADERS, timeout=timeout)
                if 200 <= resp.status_code < 400:
                    return f"HTTP {resp.status_code} (접속 정상)"
                if method == "HEAD" and resp.status_code in (400, 403, 405, 501):
                    continue
                return f"HTTP {resp.status_code} (접속 불가)"
            except httpx.HTTPError as exc:
                if method == "HEAD":
                    continue
                return f"연결 실패 ({type(exc).__name__})"
        return "확인 불가"
    finally:
        if own_client:
            client.close()


def _extract_title_and_abstract(full_texts: list[str]) -> tuple[str, str]:
    first_page_text = full_texts[0] if full_texts else ""
    lead_text = "\n".join(full_texts[:2])

    lines = [ln.strip() for ln in first_page_text.splitlines() if ln.strip()]
    title_candidates: list[str] = []
    stop_markers = (
        "abstract", "university", "department", "institute", "school of",
        "college of", "laboratory", "correspondence", "keywords", "email", "@",
    )
    for ln in lines[:14]:
        low = ln.lower()
        if any(skip in low for skip in ("arxiv:", "preprint", "published as", "proceedings of")):
            continue
        if title_candidates and (
            any(m in low for m in stop_markers)
            or ln.count(",") >= 2
            or bool(re.search(r"[A-Za-z]\s*[\d*†‡]\s*,", ln))
        ):
            break
        if len(ln) >= 6:
            title_candidates.append(ln)
        if len(title_candidates) == 4:
            break
    title = re.sub(r"\s+", " ", " ".join(title_candidates)).strip()[:220] if title_candidates else "Untitled Paper"

    abstract_match = re.search(
        r"(?:^|\n)\s*abstract\s*(?:[:.\-—–]+|\n)\s*(.+?)"
        r"(?=\n\s*(?:index\s+terms|keywords?|key\s+words|ccs\s+concepts|nomenclature|"
        r"1\.?\s+introduction|i\.\s+introduction|introduction\b))",
        lead_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if abstract_match:
        abstract_full = re.sub(r"-\s*\n\s*", "", abstract_match.group(1))
        abstract_full = re.sub(r"\s+", " ", abstract_full).strip()
    else:
        intro_fallback = re.search(
            r"\n\s*(?:1\.?\s+introduction|i\.\s+introduction|introduction\b)",
            lead_text,
            flags=re.IGNORECASE,
        )
        if intro_fallback and intro_fallback.start() > 80:
            candidate = re.sub(r"\s+", " ", lead_text[: intro_fallback.start()]).strip()
            cand_words = candidate.split()
            abstract_full = " ".join(cand_words[-260:]) if len(cand_words) > 260 else candidate
        else:
            abstract_full = re.sub(r"\s+", " ", first_page_text).strip()[:1200]
    return title, abstract_full


def _roman_to_int(roman: str) -> int:
    mapping = {
        "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5,
        "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10,
        "XI": 11, "XII": 12,
    }
    return mapping.get(roman.upper(), 0)


def _classify_heading_bucket(heading_body: str, seen_buckets: set[str]) -> str:
    compact = re.sub(r"[^a-z]", "", heading_body.lower())
    if any(k in compact for k in ("references", "bibliography", "workscited")):
        return "References"
    if any(k in compact for k in ("appendix", "appendices", "supplementary")):
        return "Appendix"
    if "introduction" in compact:
        return "Introduction"
    if any(
        k in compact
        for k in (
            "relatedwork", "literaturereview", "background",
            "preliminar", "priorwork", "stateoftheart",
        )
    ):
        return "Related Work"
    if any(
        k in compact
        for k in (
            "experiment", "evaluation", "result", "empirical", "casestudy",
            "numerical", "simulation", "benchmark", "validation", "performance", "ablation",
        )
    ):
        return "Experiments / Results"
    if any(
        k in compact
        for k in (
            "discussion", "conclusion", "concluding", "summary", "limitation",
            "futurework", "futuredirection", "broaderimpact", "policyimplication",
            "managerial", "closingremark",
        )
    ):
        return "Discussion / Conclusion"
    if any(
        k in compact
        for k in (
            "method", "methodology", "proposed", "framework", "formulation",
            "problem", "model", "architecture", "algorithm", "data", "system",
            "approach", "design", "setup",
        )
    ):
        return "Methodology"

    if "Experiments / Results" not in seen_buckets:
        return "Methodology"
    if "Discussion / Conclusion" not in seen_buckets:
        return "Experiments / Results"
    return "Discussion / Conclusion"


def _analyze_sections_and_words(
    joined_text: str,
    abstract_full: str,
) -> tuple[int, int, dict[str, int], dict[str, str], str]:
    """Parse major academic sections and return total/body word counts, section counts, section text, and body text."""
    total_word_count = _count_words(joined_text)
    lines = joined_text.splitlines()

    num_style = "any"
    for ln in lines:
        s = ln.strip()
        if re.match(r"^I\.\s+INTRODUCTION\b", s, flags=re.IGNORECASE):
            num_style = "roman"
            break
        if re.match(r"^1\.\s+Introduction\b", s, flags=re.IGNORECASE):
            num_style = "arabic_dot"
            break
        if re.match(r"^1\s+Introduction\b", s, flags=re.IGNORECASE):
            num_style = "arabic_plain"
            break

    unnumbered_re = re.compile(
        r"^(?:#{1,3}\s*)?(abstract|introduction|related\s+work|literature\s+review|background|"
        r"methodology|methods?|materials\s+and\s+methods|experiments?|experimental\s+results?|"
        r"results?(?:\s+and\s+discussion)?|discussion|conclusions?|limitations?|"
        r"references|bibliography|works\s+cited|appendix(?:\s+[A-Z0-9]+)?|appendices|supplementary\s+material)\s*[:.]?$",
        flags=re.IGNORECASE,
    )
    md_heading_re = re.compile(r"^#{1,3}\s+([A-Za-z0-9][A-Za-z0-9\s:,\-/&().]{2,105})$")
    roman_re = re.compile(r"^([IVX]{1,4})\.\s+([A-Z][A-Za-z0-9\s:,\-/&()]{2,95})$")
    arabic_dot_re = re.compile(r"^(\d{1,2})\.\s+([A-Z][A-Za-z0-9\s:,\-/&()]{2,105})$")
    arabic_plain_re = re.compile(r"^(\d{1,2})\s+([A-Z][A-Za-z0-9\s:,\-/&()]{2,105})$")

    bucket_lines: dict[str, list[str]] = {b: [] for b in SECTION_BUCKET_ORDER}
    current_bucket: str | None = None
    seen_buckets: set[str] = set()
    last_sec_num = 0
    ref_line_idx: int | None = None
    seen_intro_or_abstract = False

    for idx, raw_ln in enumerate(lines):
        s = raw_ln.strip()
        if not s:
            continue

        if current_bucket is None and re.match(r"^abstract\s*[:.\-—–]", s, flags=re.IGNORECASE):
            current_bucket = "Abstract"
            seen_buckets.add("Abstract")
            seen_intro_or_abstract = True
            bucket_lines["Abstract"].append(s)
            continue

        matched_bucket: str | None = None
        if len(s) <= 56 and unnumbered_re.match(s):
            clean_h = re.sub(r"^#{1,3}\s*", "", s)
            cand = _classify_heading_bucket(clean_h, seen_buckets)
            is_anchor = cand in ("Abstract", "References", "Appendix", "Introduction")
            if is_anchor or (seen_intro_or_abstract and clean_h[0].isupper()) or s.startswith("#"):
                matched_bucket = cand
        elif s.startswith("##") and md_heading_re.match(s):
            m_md = md_heading_re.match(s)
            if m_md:
                matched_bucket = _classify_heading_bucket(m_md.group(1), seen_buckets)
        elif current_bucket not in ("References", "Appendix"):
            looks_like_prose = (
                s.endswith(".")
                or s.endswith(",")
                or s.endswith(";")
                or "=" in s
                or "·" in s
                or len(s.split()) > 13
            )
            if not looks_like_prose:
                m_rom = roman_re.match(s)
                m_adot = arabic_dot_re.match(s)
                m_aplain = arabic_plain_re.match(s)

                sec_num = 0
                heading_title = ""
                if m_rom and num_style in ("roman", "any"):
                    sec_num = _roman_to_int(m_rom.group(1))
                    heading_title = m_rom.group(2)
                elif m_adot and num_style in ("arabic_dot", "any"):
                    sec_num = int(m_adot.group(1))
                    heading_title = m_adot.group(2)
                elif m_aplain and num_style in ("arabic_plain", "any"):
                    sec_num = int(m_aplain.group(1))
                    heading_title = m_aplain.group(2)

                if sec_num > 0 and heading_title:
                    is_first_intro = sec_num == 1 and "introduction" in heading_title.lower()
                    is_valid_seq = (
                        is_first_intro
                        or (last_sec_num > 0 and last_sec_num < sec_num <= last_sec_num + 2)
                    )
                    if is_valid_seq:
                        last_sec_num = sec_num
                        matched_bucket = _classify_heading_bucket(heading_title, seen_buckets)

        if matched_bucket is not None:
            current_bucket = matched_bucket
            seen_buckets.add(matched_bucket)
            if matched_bucket in ("Abstract", "Introduction"):
                seen_intro_or_abstract = True
            if matched_bucket == "References" and ref_line_idx is None:
                ref_line_idx = idx
            continue

        if current_bucket is not None:
            bucket_lines[current_bucket].append(s)

    if ref_line_idx is not None:
        body_text = "\n".join(lines[:ref_line_idx])
    else:
        body_text = joined_text
    body_word_count = _count_words(body_text)

    section_word_counts: dict[str, int] = {}
    sections_text: dict[str, str] = {}
    abs_words = _count_words(abstract_full)
    if abs_words > 0:
        section_word_counts["Abstract"] = abs_words
        sections_text["Abstract"] = abstract_full

    for bucket in SECTION_BUCKET_ORDER:
        if bucket == "Abstract":
            continue
        sec_txt = "\n".join(bucket_lines[bucket]).strip()
        wc = _count_words(sec_txt)
        if wc > 0:
            section_word_counts[bucket] = wc
            sections_text[bucket] = sec_txt

    if len(section_word_counts) <= 1 and body_word_count > 0:
        section_word_counts["Main Body"] = max(0, body_word_count - abs_words)
        sections_text["Main Body"] = body_text

    return total_word_count, body_word_count, section_word_counts, sections_text, body_text


def _strip_latex_comments(tex: str) -> str:
    """Remove unescaped LaTeX `%` comments line by line."""
    cleaned_lines: list[str] = []
    for line in tex.splitlines():
        out_chars: list[str] = []
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == "%":
                # Count preceding backslashes to distinguish \% from \\%
                bs = 0
                j = i - 1
                while j >= 0 and line[j] == "\\":
                    bs += 1
                    j -= 1
                if bs % 2 == 0:
                    break
            out_chars.append(ch)
            i += 1
        cleaned_lines.append("".join(out_chars))
    return "\n".join(cleaned_lines)


def _extract_brace_argument(tex: str, command: str) -> str:
    m = re.search(rf"\\{command}\*?\s*\{{", tex)
    if not m:
        return ""
    start = m.end()
    depth = 1
    i = start
    while i < len(tex) and depth > 0:
        if tex[i] == "{":
            depth += 1
        elif tex[i] == "}":
            depth -= 1
        i += 1
    return tex[start : i - 1].strip() if depth == 0 else ""


def _latex_to_plain_text(tex: str) -> str:
    """Convert LaTeX manuscript body into structured plain text preserving section headings and URLs."""
    body_match = re.search(r"\\begin\{document\}(.*?)\\end\{document\}", tex, flags=re.DOTALL)
    body = body_match.group(1) if body_match else tex

    # Preserve URLs inside \url{...} and \href{url}{text}
    body = re.sub(r"\\href\{([^{}]+)\}\{([^{}]*)\}", r"\2 (\1)", body)
    body = re.sub(r"\\url\{([^{}]+)\}", r"\1", body)

    # Convert \section{Title} into Markdown-style headings for uniform section parsing
    body = re.sub(r"\\section\*?\{([^{}]+)\}", r"\n## \1\n", body)
    body = re.sub(r"\\subsection\*?\{([^{}]+)\}", r"\n### \1\n", body)
    body = re.sub(r"\\subsubsection\*?\{([^{}]+)\}", r"\n\1\n", body)
    body = re.sub(r"\\begin\{abstract\}", "\n## Abstract\n", body)
    body = re.sub(r"\\end\{abstract\}", "\n", body)

    # Remove non-prose commands and environments metadata
    body = re.sub(r"\\(?:label|ref|eqref|autoref|cref|Cref|cite[a-z]*|includegraphics|usepackage|documentclass|bibliographystyle|bibliography|addbibresource)(?:\[[^\]]*\])?\{[^{}]*\}", " ", body)
    body = re.sub(r"\\(?:begin|end)\{[a-zA-Z*]+\}(?:\[[^\]]*\])?", "\n", body)
    body = re.sub(r"\\[a-zA-Z]+\*?\{([^{}]*)\}", r"\1", body)
    body = re.sub(r"\\[a-zA-Z]+\*?", " ", body)
    body = body.replace("{", "").replace("}", "")
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body.strip()


def _extract_latex_labels_and_refs(clean_tex: str) -> tuple[list[str], list[str]]:
    labels = list(dict.fromkeys(m.strip() for m in re.findall(r"\\label\{([^}]+)\}", clean_tex) if m.strip()))
    ref_raws = re.findall(
        r"\\(?:ref|eqref|autoref|cref|Cref|nameref|pageref|vref|fref)\{([^}]+)\}",
        clean_tex,
    )
    refs: list[str] = []
    for raw in ref_raws:
        for item in raw.split(","):
            cleaned = item.strip()
            if cleaned and cleaned not in refs:
                refs.append(cleaned)
    return labels, refs


def download_arxiv_pdf(
    arxiv_id_or_url: str,
    *,
    timeout: float = 25.0,
    http_client: httpx.Client | None = None,
) -> tuple[bytes, str, dict[str, Any]]:
    """Download a PDF and Atom metadata from arXiv by bare ID (e.g., `2305.10601`) or full URL."""
    cleaned = arxiv_id_or_url.strip()
    match = re.search(r"(\d{4}\.\d{4,5}(?:v\d+)?)", cleaned)
    if not match:
        raise ValueError(f"올바른 arXiv ID 형식이 아닙니다: {arxiv_id_or_url}")
    paper_id = match.group(1)

    own_client = http_client is None
    client = http_client or httpx.Client(headers=HARNESS_HEADERS, timeout=timeout, follow_redirects=True)
    metadata: dict[str, Any] = {"arxiv_id": paper_id}
    try:
        # 1. Fetch Atom API metadata (best-effort)
        try:
            meta_resp = client.get(
                "https://export.arxiv.org/api/query",
                params={"id_list": paper_id},
                headers=HARNESS_HEADERS,
                timeout=min(timeout, 12.0),
            )
            if meta_resp.status_code == 200 and meta_resp.text.strip():
                root = ET.fromstring(meta_resp.text)
                ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
                entry = root.find("atom:entry", ns)
                if entry is not None:
                    title_el = entry.find("atom:title", ns)
                    summary_el = entry.find("atom:summary", ns)
                    published_el = entry.find("atom:published", ns)
                    primary_cat_el = entry.find("arxiv:primary_category", ns)
                    if title_el is not None and title_el.text:
                        metadata["title"] = re.sub(r"\s+", " ", title_el.text).strip()
                    if summary_el is not None and summary_el.text:
                        metadata["abstract"] = re.sub(r"\s+", " ", summary_el.text).strip()
                    if published_el is not None and published_el.text:
                        metadata["published"] = published_el.text.strip()[:10]
                    if primary_cat_el is not None:
                        metadata["primary_category"] = primary_cat_el.attrib.get("term", "")
                    authors = [
                        (a.find("atom:name", ns).text or "").strip()
                        for a in entry.findall("atom:author", ns)
                        if a.find("atom:name", ns) is not None and a.find("atom:name", ns).text
                    ]
                    if authors:
                        metadata["authors"] = authors
        except Exception:
            pass

        # 2. Download PDF bytes
        pdf_url = f"https://arxiv.org/pdf/{paper_id}.pdf"
        pdf_resp = client.get(pdf_url, headers=HARNESS_HEADERS, timeout=timeout)
        pdf_resp.raise_for_status()
        data = pdf_resp.content
    finally:
        if own_client:
            client.close()

    if not data.startswith(b"%PDF-"):
        raise ValueError(f"arXiv({paper_id}) 응답이 유효한 PDF가 아닙니다.")
    return data, f"{paper_id}.pdf", metadata


def load_manuscript(
    path: str | Path | None = None,
    *,
    raw_bytes: bytes | None = None,
    text: str | None = None,
    filename: str = "",
    source_type: ManuscriptSourceType | None = None,
    bibtex_path: str | Path | None = None,
    bibtex_text: str = "",
    arxiv_id: str | None = None,
    timeout: float = 25.0,
    http_client: httpx.Client | None = None,
) -> ManuscriptBundle:
    """Load a PDF, LaTeX (`.tex` + optional `.bib`), Markdown (`.md`), or arXiv manuscript into a ManuscriptBundle."""
    arxiv_meta: dict[str, Any] = {}
    if arxiv_id:
        raw_bytes, filename, arxiv_meta = download_arxiv_pdf(
            arxiv_id, timeout=timeout, http_client=http_client
        )
        source_type = "arxiv"

    file_path = Path(path) if path is not None else None
    if file_path is not None:
        if not file_path.is_file():
            raise FileNotFoundError(f"Manuscript file not found: {file_path}")
        if not filename:
            filename = file_path.name
        ext = file_path.suffix.lower()
        if source_type is None:
            if ext == ".pdf":
                source_type = "pdf"
            elif ext == ".tex":
                source_type = "latex"
            elif ext in (".md", ".markdown", ".txt"):
                source_type = "markdown"
            else:
                raise ValueError(f"Unsupported manuscript file extension: {ext}")
        if source_type == "pdf":
            raw_bytes = file_path.read_bytes()
        else:
            text = file_path.read_text(encoding="utf-8", errors="replace")

    if bibtex_path is not None and not bibtex_text:
        bib_p = Path(bibtex_path)
        if bib_p.is_file():
            bibtex_text = bib_p.read_text(encoding="utf-8", errors="replace")

    if source_type is None:
        if raw_bytes is not None and raw_bytes.startswith(b"%PDF-"):
            source_type = "pdf"
        elif filename.lower().endswith(".tex") or (text and "\\documentclass" in text):
            source_type = "latex"
        elif text is not None:
            source_type = "markdown"
        elif raw_bytes is not None:
            text = raw_bytes.decode("utf-8", errors="replace")
            source_type = "latex" if "\\documentclass" in text else "markdown"
        else:
            raise ValueError("Provide `path`, `raw_bytes`, `text`, or `arxiv_id` to load_manuscript.")

    # --- PDF / arXiv path ---
    if source_type in ("pdf", "arxiv"):
        if raw_bytes is None or not raw_bytes.startswith(b"%PDF-"):
            raise ValueError("유효한 PDF 파일이 아닙니다. (%PDF- 헤더 누락)")
        size_mb = round(len(raw_bytes) / (1024 * 1024), 2)
        if size_mb > MAX_PDF_SIZE_MB:
            raise ValueError(
                f"PDF 용량({size_mb} MB)이 인라인 한도({MAX_PDF_SIZE_MB} MB)를 초과했습니다."
            )
        try:
            reader = PdfReader(io.BytesIO(raw_bytes))
            if getattr(reader, "is_encrypted", False):
                raise ValueError("암호로 잠긴 PDF 파일은 심사할 수 없습니다. 암호를 해제한 뒤 다시 올려주세요.")
            page_count = len(reader.pages)
            if page_count == 0:
                raise ValueError("PDF에 읽을 수 있는 페이지가 없습니다.")
            page_texts = [page.extract_text() or "" for page in reader.pages]
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"손상되었거나 읽을 수 없는 PDF 파일입니다 ({type(exc).__name__}): {exc}") from exc

        joined_text = "\n".join(page_texts)
        title, abstract = _extract_title_and_abstract(page_texts)
        if arxiv_meta.get("title"):
            title = str(arxiv_meta["title"])
        if arxiv_meta.get("abstract") and _count_words(abstract) < 30:
            abstract = str(arxiv_meta["abstract"])

        _, _, _, sections_text, _ = _analyze_sections_and_words(joined_text, abstract)
        citations = parse_bibtex_entries(bibtex_text) if bibtex_text else parse_text_references(joined_text)

        return ManuscriptBundle(
            source_type=source_type,
            title=title,
            abstract=abstract,
            full_text=joined_text,
            raw_pdf_bytes=raw_bytes,
            filename=filename or "manuscript.pdf",
            arxiv_id=arxiv_meta.get("arxiv_id") or arxiv_id,
            bibtex_text=bibtex_text,
            page_count=page_count,
            file_size_mb=size_mb,
            sections=sections_text,
            citations=citations,
        )

    # --- LaTeX path ---
    if source_type == "latex":
        raw_tex = text if text is not None else (raw_bytes.decode("utf-8", errors="replace") if raw_bytes else "")
        clean_tex = _strip_latex_comments(raw_tex)

        # Auto-load sibling .bib referenced in \bibliography{...} or \addbibresource{...}
        if not bibtex_text and file_path is not None:
            bib_refs = re.findall(r"\\(?:bibliography|addbibresource)\{([^}]+)\}", clean_tex)
            bib_chunks: list[str] = []
            for group in bib_refs:
                for bname in group.split(","):
                    bname = bname.strip()
                    if not bname:
                        continue
                    candidate = file_path.parent / (bname if bname.endswith(".bib") else f"{bname}.bib")
                    if candidate.is_file():
                        bib_chunks.append(candidate.read_text(encoding="utf-8", errors="replace"))
            bibtex_text = "\n\n".join(bib_chunks)

        title = _extract_brace_argument(clean_tex, "title")
        title = re.sub(r"\\[a-zA-Z]+\*?\{([^{}]*)\}", r"\1", title)
        title = re.sub(r"\s+", " ", title.replace("{", "").replace("}", "")).strip() or "Untitled Paper"

        abs_match = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", clean_tex, flags=re.DOTALL)
        abstract = ""
        if abs_match:
            abstract = _latex_to_plain_text(abs_match.group(1))
            abstract = re.sub(r"\s+", " ", abstract).strip()

        plain_text = _latex_to_plain_text(clean_tex)
        labels, refs = _extract_latex_labels_and_refs(clean_tex)
        _, _, _, sections_text, _ = _analyze_sections_and_words(plain_text, abstract)

        citations = parse_bibtex_entries(bibtex_text) if bibtex_text else []
        if not citations:
            citations = parse_text_references(clean_tex)

        size_mb = round(len(raw_tex.encode("utf-8")) / (1024 * 1024), 4)
        return ManuscriptBundle(
            source_type="latex",
            title=title,
            abstract=abstract,
            full_text=plain_text,
            raw_pdf_bytes=None,
            filename=filename or "manuscript.tex",
            bibtex_text=bibtex_text,
            latex_source=raw_tex,
            page_count=0,
            file_size_mb=size_mb,
            sections=sections_text,
            citations=citations,
            latex_labels=labels,
            latex_refs=refs,
        )

    # --- Markdown / text path ---
    raw_md = text if text is not None else (raw_bytes.decode("utf-8", errors="replace") if raw_bytes else "")
    title_m = re.search(r"^#\s+(.+)$", raw_md, flags=re.MULTILINE)
    title = title_m.group(1).strip()[:220] if title_m else "Untitled Paper"
    abs_m = re.search(
        r"(?:^|\n)#{1,3}\s*abstract\s*\n+(.+?)(?=\n#{1,3}\s+|\Z)",
        raw_md,
        flags=re.IGNORECASE | re.DOTALL,
    )
    abstract = re.sub(r"\s+", " ", abs_m.group(1)).strip() if abs_m else ""
    if not abstract:
        _, abstract = _extract_title_and_abstract([raw_md])

    _, _, _, sections_text, _ = _analyze_sections_and_words(raw_md, abstract)
    citations = parse_bibtex_entries(bibtex_text) if bibtex_text else parse_text_references(raw_md)
    size_mb = round(len(raw_md.encode("utf-8")) / (1024 * 1024), 4)
    return ManuscriptBundle(
        source_type="markdown",
        title=title,
        abstract=abstract,
        full_text=raw_md,
        raw_pdf_bytes=None,
        filename=filename or "manuscript.md",
        bibtex_text=bibtex_text,
        page_count=0,
        file_size_mb=size_mb,
        sections=sections_text,
        citations=citations,
    )


def inspect_manuscript_harness(
    bundle: ManuscriptBundle,
    venue: VenueSpec,
    *,
    check_urls: bool = True,
    check_citations: bool = True,
    check_tables: bool = True,
    max_citations: int = 35,
    http_client: httpx.Client | None = None,
) -> HarnessReport:
    """Run deterministic pre-LLM checks (word limits, 8 sections, LaTeX labels, URLs, citations)."""
    abstract_max_words = int(venue.abstract_word_limit)
    min_words, max_words = int(venue.word_limit_min), int(venue.word_limit_max)

    abstract_word_count = _count_words(bundle.abstract)
    abstract_exceeded = abstract_max_words > 0 and abstract_word_count > abstract_max_words

    total_word_count, body_word_count, section_word_counts, _, body_text = _analyze_sections_and_words(
        bundle.full_text, bundle.abstract
    )

    if max_words > 0 and body_word_count > max_words:
        word_count_status = "권장 상한 초과"
    elif min_words > 0 and body_word_count < min_words:
        word_count_status = "권장 하한 미달"
    else:
        word_count_status = "적정 범위"

    # Unreferenced LaTeX tables and figures (\label{tab:...}, \label{fig:...})
    ref_set = set(bundle.latex_refs)
    unreferenced_labels = [
        lbl
        for lbl in bundle.latex_labels
        if lbl.lower().startswith(("tab:", "fig:")) and lbl not in ref_set
    ]

    # Boilerplate-filtered external URLs
    external_urls = _extract_external_urls(body_text, bundle.full_text, limit=5)
    url_status: dict[str, str] = {}
    if check_urls and external_urls:
        for u in external_urls:
            url_status[u] = _check_url_reachability(u, timeout=4.0, http_client=http_client)

    # Citation & retraction audit
    if check_citations and bundle.citations:
        citation_audit = audit_citations(
            bundle.citations,
            max_entries=max_citations,
            http_client=http_client,
        )
    else:
        citation_audit = CitationAuditReport(
            total_extracted=len(bundle.citations),
            total_checked=0,
            skipped_count=len(bundle.citations),
        )

    # Deterministic table & statistical consistency audit
    if check_tables:
        table_audit = audit_manuscript_tables(bundle)
    else:
        table_audit = TableAuditReport(
            source_type=bundle.source_type,
            format_limited=bundle.source_type in ("pdf", "arxiv"),
        )

    warnings: list[str] = []
    if abstract_exceeded:
        warnings.append(
            f"초록 분량 경고: 초록 {abstract_word_count:,}단어가 {venue.name} 상한({abstract_max_words:,}단어)을 초과했습니다."
        )
    if max_words > 0 and body_word_count > max_words:
        warnings.append(
            f"본문 분량 경고: 참고문헌 제외 본문 {body_word_count:,}단어가 {venue.name} 권장 상한({max_words:,}단어)을 초과했습니다."
        )
    elif min_words > 0 and body_word_count < int(min_words * 0.5):
        warnings.append(
            f"본문 분량 경고: 참고문헌 제외 본문 {body_word_count:,}단어가 {venue.name} 권장 하한({min_words:,}단어)의 절반 미만입니다."
        )
    for lbl in unreferenced_labels:
        warnings.append(f"미인용 LaTeX 라벨 경고: \\label{{{lbl}}}이 본문에서 \\ref 등으로 참조되지 않았습니다.")
    for u, st in url_status.items():
        if "정상" not in st:
            warnings.append(f"외부 링크 경고: 본문 링크({u}) 상태가 {st}입니다.")
    warnings.extend(citation_audit.warnings)
    warnings.extend(table_audit.warnings)

    return HarnessReport(
        valid_input=True,
        valid_pdf=bundle.source_type in ("pdf", "arxiv") and bundle.raw_pdf_bytes is not None,
        source_type=bundle.source_type,
        file_size_mb=bundle.file_size_mb,
        page_count=bundle.page_count,
        extracted_title=bundle.title,
        abstract_snippet=bundle.abstract[:600],
        abstract_word_count=abstract_word_count,
        abstract_max_words=abstract_max_words,
        abstract_exceeded=abstract_exceeded,
        total_word_count=total_word_count,
        body_word_count=body_word_count,
        recommended_word_range=(min_words, max_words),
        word_count_status=word_count_status,
        section_word_counts=section_word_counts,
        unreferenced_labels=unreferenced_labels,
        external_urls=external_urls,
        external_url_status=url_status,
        citation_audit=citation_audit,
        table_audit=table_audit,
        warnings=warnings,
    )
