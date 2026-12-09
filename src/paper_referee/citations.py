"""Citation extraction (BibTeX & manuscript text) and OpenAlex/CrossRef verification."""

from __future__ import annotations

from difflib import SequenceMatcher
import re
import time
from typing import Any, Iterator, Literal, Sequence
import unicodedata
import urllib.parse

import httpx

from .models import (
    BibtexUpgradeDiff,
    CitationAuditItem,
    CitationAuditReport,
    CitationEntry,
    PublishedUpgradeMatch,
)
from .openalex import with_openalex_api_key

OPENALEX_WORKS_URL = "https://api.openalex.org/works"
CROSSREF_WORKS_URL = "https://api.crossref.org/works"
DATACITE_DOIS_URL = "https://api.datacite.org/dois"
DOI_ORG_URL = "https://doi.org"
AUDIT_HEADERS = {
    "User-Agent": "PaperReferee/1.0 (+https://github.com/JuHyeong0924/paper-referee)",
    "Accept": "application/json",
}

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s,;<>\"'}\]|]+)", flags=re.IGNORECASE)
_ARXIV_RE = re.compile(
    r"(?:arxiv(?:\s+preprint)?(?:\s+arxiv)?(?:\.org/(?:abs|pdf))?\s*[:/]\s*|corr,?\s+abs/)(\d{4}\.\d{4,5}(?:v\d+)?)",
    flags=re.IGNORECASE,
)
_ARXIV_DOI_OR_URL_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf)/|10\.48550/arxiv\.)(\d{4}\.\d{4,5})(?:v\d+)?",
    flags=re.IGNORECASE,
)
_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")

_PREPRINT_DOI_PREFIXES: tuple[str, ...] = (
    "10.48550/",
    "10.1101/",
    "10.20944/",
    "10.21203/",
    "10.2139/ssrn",
    "10.26434/",
    "10.36227/",
)
_REJECT_CANDIDATE_DOI_PREFIXES: tuple[str, ...] = (
    "10.48550/",
    "10.1101/",
    "10.20944/",
    "10.21203/",
    "10.2139/ssrn",
    "10.26434/",
    "10.36227/",
    "10.65215/",
)
_PREPRINT_VENUE_RE = re.compile(
    r"\b(?:arxiv|corr|biorxiv|medrxiv|ssrn|research\s+square|techrxiv|chemrxiv|preprints?)\b",
    flags=re.IGNORECASE,
)
_REJECT_CANDIDATE_VENUE_RE = re.compile(
    r"(?:\barxiv\b|\bcorr\b|\bbiorxiv\b|\bmedrxiv\b|\bssrn\b|research\s+square|\btechrxiv\b|\bchemrxiv\b|preprints\.org|\bpreprints?\b|\bhal\b|\bzenodo\b|\bfigshare\b|osf\s+preprints)",
    flags=re.IGNORECASE,
)
_BIB_NEXT_TOKEN_RE = re.compile(r"[%@]")
_REJECT_CANDIDATE_TYPES: frozenset[str] = frozenset(
    {"preprint", "posted-content", "peer-review", "erratum", "paratext", "dataset", "component"}
)
_ERRATUM_TITLE_PREFIXES: tuple[str, ...] = (
    "erratum",
    "corrigendum",
    "comment on",
    "reply to",
    "response to",
)
_CONFERENCE_MARKERS_RE = re.compile(
    r"\b(?:proceedings|conference|symposium|workshop|annual\s+meeting|neurips|nips|icml|iclr|cvpr|iccv|eccv|aaai|ijcai|acl|emnlp|naacl|kdd|sigir|icra|iros|neural\s+information\s+processing\s+systems)\b",
    flags=re.IGNORECASE,
)
_AUTHOR_SUFFIXES: frozenset[str] = frozenset({"jr", "sr", "ii", "iii", "iv", "v", "phd", "md"})


def normalize_doi(raw_doi: str | None) -> str | None:
    """Normalize a raw DOI string to bare lowercase `10.xxxx/...` format."""
    if not raw_doi:
        return None
    cleaned = raw_doi.strip()
    cleaned = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^doi\s*:\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.strip().rstrip(".,;:)]}'\"")
    # Preserve balanced parentheses inside DOIs like 10.1016/S0140-6736(97)11096-0
    while cleaned.endswith(")") and cleaned.count(")") > cleaned.count("("):
        cleaned = cleaned[:-1]
    if not cleaned.lower().startswith("10."):
        return None
    return cleaned.lower()


def _clean_latex_text(value: str) -> str:
    text = value.strip()
    # Unwrap simple LaTeX accent commands like {\"o} or \'{e}
    text = re.sub(r"\\[`'^\"~=.uvHcdbtr]\{?([A-Za-z])\}?", r"\1", text)
    text = re.sub(r"\\[a-zA-Z]+\*?\{([^{}]*)\}", r"\1", text)
    text = text.replace("{", "").replace("}", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _normalize_title_for_compare(title: str) -> str:
    cleaned = _clean_latex_text(title).lower()
    cleaned = re.sub(r"^(?:retracted|retraction|withdrawn)\s*[:\-–—]\s*", "", cleaned)
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def compute_title_similarity(title_a: str, title_b: str) -> float:
    """Compute a robust [0, 1] title similarity score combining sequence ratio and token overlap."""
    norm_a = _normalize_title_for_compare(title_a)
    norm_b = _normalize_title_for_compare(title_b)
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0
    seq_ratio = SequenceMatcher(None, norm_a, norm_b).ratio()
    toks_a = set(norm_a.split())
    toks_b = set(norm_b.split())
    if not toks_a or not toks_b:
        return round(seq_ratio, 4)
    inter = len(toks_a & toks_b)
    jaccard = inter / len(toks_a | toks_b)
    containment = inter / min(len(toks_a), len(toks_b))
    # Weighted blend emphasizing sequence order while tolerating minor subtitle differences
    score = max(seq_ratio, 0.55 * seq_ratio + 0.45 * jaccard)
    if len(min(toks_a, toks_b, key=len)) >= 4 and containment >= 0.90 and seq_ratio >= 0.72:
        score = max(score, 0.85)
    return round(min(1.0, score), 4)


def _is_escaped_bs(text: str, idx: int) -> bool:
    bs = 0
    j = idx - 1
    while j >= 0 and text[j] == "\\":
        bs += 1
        j -= 1
    return (bs % 2) == 1


def _iter_bibtex_entry_spans(
    bibtex_text: str,
) -> Iterator[tuple[int, int, str, str, str, int]]:
    """Yield `(at_idx, end_idx, entry_type, open_ch, close_ch, body_start)` skipping `%` comment lines."""
    pos = 0
    length = len(bibtex_text)
    while pos < length:
        m_tok = _BIB_NEXT_TOKEN_RE.search(bibtex_text, pos)
        if not m_tok:
            break
        tok_idx = m_tok.start()
        if bibtex_text[tok_idx] == "%":
            nl = bibtex_text.find("\n", tok_idx + 1)
            pos = length if nl == -1 else nl + 1
            continue

        at_idx = tok_idx
        header_match = re.match(r"@([A-Za-z]+)\s*([{(])", bibtex_text[at_idx:])
        if not header_match:
            pos = at_idx + 1
            continue

        entry_type = header_match.group(1).lower()
        open_ch = header_match.group(2)
        close_ch = "}" if open_ch == "{" else ")"
        body_start = at_idx + header_match.end()
        cursor = body_start
        in_quotes = False

        if open_ch == "{":
            depth = 1
            while cursor < length and depth > 0:
                ch = bibtex_text[cursor]
                if in_quotes:
                    if ch == "{" and not _is_escaped_bs(bibtex_text, cursor):
                        depth += 1
                    elif ch == "}" and not _is_escaped_bs(bibtex_text, cursor):
                        depth -= 1
                    elif ch == '"' and depth == 1 and not _is_escaped_bs(bibtex_text, cursor):
                        in_quotes = False
                else:
                    if ch == '"' and depth == 1 and not _is_escaped_bs(bibtex_text, cursor):
                        in_quotes = True
                    elif ch == "{" and not _is_escaped_bs(bibtex_text, cursor):
                        depth += 1
                    elif ch == "}" and not _is_escaped_bs(bibtex_text, cursor):
                        depth -= 1
                cursor += 1
            closed = depth == 0
        else:
            paren_depth = 1
            brace_depth = 0
            while cursor < length and paren_depth > 0:
                ch = bibtex_text[cursor]
                if in_quotes:
                    if ch == "{" and not _is_escaped_bs(bibtex_text, cursor):
                        brace_depth += 1
                    elif ch == "}" and not _is_escaped_bs(bibtex_text, cursor):
                        brace_depth = max(0, brace_depth - 1)
                    elif ch == '"' and brace_depth == 0 and not _is_escaped_bs(bibtex_text, cursor):
                        in_quotes = False
                else:
                    if ch == '"' and brace_depth == 0 and not _is_escaped_bs(bibtex_text, cursor):
                        in_quotes = True
                    elif ch == "{" and not _is_escaped_bs(bibtex_text, cursor):
                        brace_depth += 1
                    elif ch == "}" and not _is_escaped_bs(bibtex_text, cursor):
                        brace_depth = max(0, brace_depth - 1)
                    elif brace_depth == 0:
                        if ch == "(":
                            paren_depth += 1
                        elif ch == ")":
                            paren_depth -= 1
                cursor += 1
            closed = paren_depth == 0

        if not closed:
            break

        pos = cursor
        yield at_idx, cursor, entry_type, open_ch, close_ch, body_start


def parse_bibtex_entries(bibtex_text: str) -> list[CitationEntry]:
    """Parse BibTeX entries (`@article{...}`, `@inproceedings{...}`, etc.) into CitationEntry models."""
    if not bibtex_text or "@" not in bibtex_text:
        return []

    entries: list[CitationEntry] = []
    for at_idx, cursor, entry_type, _open_ch, _close_ch, body_start in _iter_bibtex_entry_spans(bibtex_text):
        raw_entry = bibtex_text[at_idx:cursor]
        body = bibtex_text[body_start : cursor - 1].strip()

        if entry_type in ("comment", "preamble", "string"):
            continue

        comma_idx = body.find(",")
        if comma_idx == -1:
            continue
        cite_key = body[:comma_idx].strip()
        fields_str = body[comma_idx + 1 :]
        fields = _parse_bibtex_fields(fields_str)

        title = _clean_latex_text(fields.get("title", ""))
        raw_author = _clean_latex_text(fields.get("author", ""))
        authors = [a.strip() for a in re.split(r"\s+and\s+", raw_author) if a.strip()] if raw_author else []

        year: int | None = None
        year_match = _YEAR_RE.search(fields.get("year", ""))
        if year_match:
            year = int(year_match.group(1))

        doi = normalize_doi(fields.get("doi"))
        if not doi:
            url_field = fields.get("url", "")
            doi_in_url = _DOI_RE.search(url_field)
            if doi_in_url:
                doi = normalize_doi(doi_in_url.group(1))

        arxiv_id: str | None = None
        eprint = fields.get("eprint", "").strip()
        archive_prefix = fields.get("archiveprefix", "").lower().strip()
        if eprint and (archive_prefix == "arxiv" or re.match(r"^\d{4}\.\d{4,5}", eprint)):
            arxiv_id = re.sub(r"^arxiv:", "", eprint, flags=re.IGNORECASE).strip()
        else:
            arx_m = _ARXIV_RE.search(raw_entry)
            if arx_m:
                arxiv_id = arx_m.group(1)
            elif doi and doi.startswith("10.48550/arxiv."):
                arxiv_id = doi.split("10.48550/arxiv.", 1)[1]

        venue = _clean_latex_text(fields.get("journal") or fields.get("booktitle") or fields.get("publisher") or "")
        entries.append(
            CitationEntry(
                key=cite_key,
                raw_text=re.sub(r"\s+", " ", raw_entry).strip()[:400],
                title=title,
                authors=authors,
                year=year,
                doi=doi,
                arxiv_id=arxiv_id,
                venue=venue,
                source="bibtex",
            )
        )

    return entries


def _parse_bibtex_fields(fields_str: str) -> dict[str, str]:
    return {low: inner for _, low, _, inner in _parse_bibtex_fields_ordered(fields_str)}


def _extract_reference_block(text: str) -> str:
    """Locate the References / Bibliography section of a manuscript."""
    bib_env = re.search(
        r"\\begin\{thebibliography\}.*?(.*?)\\end\{thebibliography\}",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if bib_env:
        return bib_env.group(1)

    header_matches = list(
        re.finditer(
            r"(?:^|\n)\s*(?:#{1,3}\s*|\\section\*?\{)?(?:references|bibliography|works\s+cited)\}?[ \t]*[:.]?\s*(?:\n|$)",
            text,
            flags=re.IGNORECASE,
        )
    )
    if not header_matches:
        return ""

    start = header_matches[-1].end()
    tail = text[start:]
    # Stop at Appendix / Supplementary Material if present after References
    stop_match = re.search(
        r"\n\s*(?:#{1,3}\s*|\\appendix\b|\\section\*?\{)?(?:appendix(?:\s+[A-Z0-9]+)?|appendices|supplementary\s+material)\b",
        tail,
        flags=re.IGNORECASE,
    )
    if stop_match and stop_match.start() > 150:
        tail = tail[: stop_match.start()]
    return tail.strip()


def _parse_single_reference_line(raw_ref: str, key: str, source: str = "text") -> CitationEntry | None:
    cleaned = re.sub(r"-\s*\n\s*", "", raw_ref)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) < 20:
        return None

    doi_match = _DOI_RE.search(cleaned)
    doi = normalize_doi(doi_match.group(1)) if doi_match else None

    arxiv_match = _ARXIV_RE.search(cleaned)
    arxiv_id = arxiv_match.group(1) if arxiv_match else None

    # Prefer parenthesized year like (2023), else last plausible publication year
    paren_years = re.findall(r"\(((?:19|20)\d{2})[a-z]?\)", cleaned)
    if paren_years:
        year = int(paren_years[0])
    else:
        all_years = [int(y) for y in _YEAR_RE.findall(cleaned) if 1900 <= int(y) <= 2030]
        year = all_years[-1] if all_years else None

    title = _guess_title_from_reference(cleaned)
    authors_part = cleaned.split(".", 1)[0].strip() if "." in cleaned else ""
    authors = [a.strip() for a in re.split(r",|\band\b|&", authors_part) if len(a.strip()) >= 2][:6]

    if not doi and not arxiv_id and len(title) < 10:
        return None

    return CitationEntry(
        key=key,
        raw_text=cleaned[:400],
        title=title,
        authors=authors,
        year=year,
        doi=doi,
        arxiv_id=arxiv_id,
        source="latex" if source == "latex" else "text",
    )


def _looks_like_author_segment(seg: str) -> bool:
    """Detect fragments that belong to an author list rather than a paper title."""
    s = seg.strip()
    if not s:
        return True
    # Contains author initials like "P. Dayan" or "J. Callan" or "A. J."
    if re.search(r"\b[A-Z]\.\s+[A-Z][a-z]+", s):
        return True
    if re.search(r",\s+and\s+[A-Z]\.", s):
        return True
    if re.fullmatch(r"(?:[A-Z][a-z'\-]+,\s*)+(?:and\s+)?[A-Z][a-z'\-]+", s):
        return True
    return False


def _guess_title_from_reference(ref_text: str) -> str:
    """Heuristically extract the paper title from a formatted reference string."""
    # Strip leading [1] or 1. markers and trailing URLs/DOIs
    body = re.sub(r"^(?:\[\d+\]|\d+\.)\s*", "", ref_text).strip()
    body = re.sub(r"https?://\S+", "", body).strip()
    body = re.sub(r"\bdoi\s*:\s*\S+", "", body, flags=re.IGNORECASE).strip()

    # Quoted title: "Title here." or “Title here.”
    quoted = re.search(r"[\"“]([^\"”]{5,260})[\"”]", body)
    if quoted:
        return _clean_latex_text(quoted.group(1).rstrip("., "))

    # Author (2023). Title here. Venue...
    after_paren_year = re.search(r"\((?:19|20)\d{2}[a-z]?\)\s*\.?\s*([^.?!]{4,260})[.?!]", body)
    if after_paren_year:
        cand = _clean_latex_text(after_paren_year.group(1))
        cand = re.sub(r",\s*(?:19|20)\d{2}[a-z]?\.?$", "", cand).rstrip("., ").strip()
        if len(cand.split()) >= 2 and not _looks_like_author_segment(cand):
            return cand

    # Split on sentence-ending periods (including after "et al.") while avoiding initials ("A.", "F.-h.") and suffixes ("Jr.")
    segments = [
        seg.strip()
        for seg in re.split(r"(?<![A-Z])(?<!-[a-z])(?<!\bJr)(?<!\bSr)(?<!\bDr)\.\s+", body)
        if seg.strip()
    ]
    if len(segments) >= 2:
        for seg in segments[1:]:
            low = seg.lower()
            if any(
                low.startswith(p)
                for p in ("in ", "proceedings", "arxiv", "vol.", "pp.", "pages ", "ieee ", "acm ", "url ")
            ):
                continue
            cand = _clean_latex_text(seg)
            cand = re.sub(r",\s*(?:19|20)\d{2}[a-z]?\.?$", "", cand).rstrip("., ").strip()
            if _looks_like_author_segment(cand):
                continue
            if len(cand.split()) >= 2 and not re.fullmatch(r"\d{4}", cand):
                return cand[:240]

    return _clean_latex_text(body[:200])


def parse_text_references(text: str) -> list[CitationEntry]:
    """Extract references from a PDF, LaTeX, or Markdown References/Bibliography section."""
    ref_block = _extract_reference_block(text)
    if not ref_block:
        return []

    entries: list[CitationEntry] = []

    # 1. LaTeX \bibitem entries
    if "\\bibitem" in ref_block:
        chunks = re.split(r"\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}", ref_block)
        for idx in range(1, len(chunks) - 1, 2):
            key = chunks[idx].strip()
            body = chunks[idx + 1].strip()
            entry = _parse_single_reference_line(body, key=key, source="latex")
            if entry is not None:
                entries.append(entry)
        return entries

    # 2. Bracketed numeric citations: [1] ..., [2] ...
    bracket_matches = list(re.finditer(r"(?:^|\n)\s*\[(\d{1,3})\]\s+", ref_block))
    if len(bracket_matches) >= 1:
        for idx, m in enumerate(bracket_matches):
            start = m.end()
            end = bracket_matches[idx + 1].start() if idx + 1 < len(bracket_matches) else len(ref_block)
            entry = _parse_single_reference_line(ref_block[start:end], key=f"[{m.group(1)}]", source="text")
            if entry is not None:
                entries.append(entry)
        if entries:
            return entries

    # 3. Numbered dot citations: 1. ..., 2. ...
    num_matches = list(re.finditer(r"(?:^|\n)\s*(\d{1,3})\.\s+(?=[A-Z])", ref_block))
    if len(num_matches) >= 1:
        for idx, m in enumerate(num_matches):
            start = m.end()
            end = num_matches[idx + 1].start() if idx + 1 < len(num_matches) else len(ref_block)
            entry = _parse_single_reference_line(ref_block[start:end], key=f"ref_{m.group(1)}", source="text")
            if entry is not None:
                entries.append(entry)
        if entries:
            return entries

    # 4. Author-year / paragraph-separated bibliography lines (e.g., NeurIPS/ACL/Elsevier)
    lines = [ln.strip() for ln in ref_block.splitlines()]
    grouped: list[str] = []
    current: list[str] = []
    author_start_re = re.compile(
        r"^[A-Z][A-Za-z'\-]{1,25}(?:\s+[A-Z][A-Za-z'\-]{1,25})?,\s*[A-Z]\."
    )
    for ln in lines:
        if not ln:
            if current:
                grouped.append(" ".join(current))
                current = []
            continue
        if current and author_start_re.match(ln) and len(" ".join(current)) >= 45:
            grouped.append(" ".join(current))
            current = [ln]
        else:
            current.append(ln)
    if current:
        grouped.append(" ".join(current))

    for idx, raw_ref in enumerate(grouped, start=1):
        entry = _parse_single_reference_line(raw_ref, key=f"ref_{idx}", source="text")
        if entry is not None:
            entries.append(entry)

    return entries


def _crossref_is_retracted(message: dict[str, Any]) -> bool:
    for field_name in ("update-to", "updated-by"):
        for upd in message.get(field_name) or []:
            upd_type = str(upd.get("type") or "").lower()
            upd_label = str(upd.get("label") or "").lower()
            if "retract" in upd_type or "retract" in upd_label:
                return True
    relation = message.get("relation") or {}
    if relation.get("is-retracted-by"):
        return True
    titles = message.get("title") or []
    first_title = str(titles[0] if titles else "").lower().strip()
    if first_title.startswith(("retracted:", "retraction:", "retraction notice")):
        return True
    return False


def _openalex_params(base_params: dict[str, Any]) -> dict[str, Any]:
    return with_openalex_api_key(base_params)


def _is_mock_client(client: httpx.Client) -> bool:
    return isinstance(getattr(client, "_transport", None), httpx.MockTransport)


def _get_with_retry(
    client: httpx.Client,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    timeout: float = 12.0,
    max_attempts: int = 4,
) -> httpx.Response | None:
    """Perform a polite HTTP GET with Retry-After and exponential backoff on transient 429/503 responses."""
    is_mock = _is_mock_client(client)
    for attempt in range(max_attempts):
        try:
            resp = client.get(url, params=params, headers=AUDIT_HEADERS, timeout=timeout)
            if resp.status_code in (429, 502, 503, 504) and attempt < max_attempts - 1:
                if not is_mock:
                    retry_after = resp.headers.get("Retry-After")
                    wait_sec = 1.2 * (attempt + 1)
                    if retry_after:
                        try:
                            wait_sec = max(0.5, min(5.0, float(retry_after)))
                        except ValueError:
                            pass
                    time.sleep(wait_sec)
                continue
            return resp
        except httpx.HTTPError:
            if attempt < max_attempts - 1:
                if not is_mock:
                    time.sleep(0.5 * (attempt + 1))
                continue
            return None
    return None


def _batch_lookup_datacite_dois(
    dois: list[str],
    client: httpx.Client,
    timeout: float,
) -> dict[str, dict[str, Any]]:
    """Resolve batched DataCite DOIs (such as arXiv 10.48550/arxiv.*) in a single API call."""
    found: dict[str, dict[str, Any]] = {}
    unique_dois = list(dict.fromkeys(d for d in dois if d.startswith("10.48550/")))
    batch_size = 50
    for start in range(0, len(unique_dois), batch_size):
        chunk = unique_dois[start : start + batch_size]
        resp = _get_with_retry(
            client,
            DATACITE_DOIS_URL,
            params={"ids": ",".join(chunk), "page[size]": 50},
            timeout=timeout,
            max_attempts=3,
        )
        if resp is None or resp.status_code != 200:
            continue
        try:
            records = resp.json().get("data") or []
        except ValueError:
            continue
        for rec in records:
            rec_doi = normalize_doi(rec.get("id"))
            attrs = rec.get("attributes") or {}
            titles = attrs.get("titles") or []
            title = str((titles[0] or {}).get("title") or "").strip() if titles else ""
            pub_yr = attrs.get("publicationYear")
            year = int(pub_yr) if isinstance(pub_yr, int) else None
            authors: list[str] = []
            for creator in attrs.get("creators") or []:
                if not isinstance(creator, dict):
                    continue
                c_name = str(creator.get("name") or "").strip()
                if not c_name:
                    family = str(creator.get("familyName") or "").strip()
                    given = str(creator.get("givenName") or "").strip()
                    c_name = f"{family}, {given}".strip(", ") if family else given
                if c_name:
                    authors.append(c_name)
            if rec_doi:
                found[rec_doi] = {"title": title, "year": year, "doi": rec_doi, "authors": authors}
    return found


def _crossref_extract_year(message: dict[str, Any]) -> int | None:
    for key in ("published-print", "published-online", "issued", "created"):
        parts = (message.get(key) or {}).get("date-parts") or []
        if parts and parts[0] and isinstance(parts[0][0], int):
            return int(parts[0][0])
    return None


def _batch_lookup_openalex_dois(
    dois: list[str],
    client: httpx.Client,
    timeout: float,
) -> tuple[dict[str, dict[str, Any]], bool]:
    found: dict[str, dict[str, Any]] = {}
    rate_limited = False
    unique_dois = list(dict.fromkeys(dois))
    batch_size = 25
    for start in range(0, len(unique_dois), batch_size):
        chunk = unique_dois[start : start + batch_size]
        filter_expr = "doi:" + "|".join(chunk)
        try:
            resp = client.get(
                OPENALEX_WORKS_URL,
                params=_openalex_params({"filter": filter_expr, "per-page": 50}),
                headers=AUDIT_HEADERS,
                timeout=timeout,
            )
            if resp.status_code == 429:
                rate_limited = True
                break
            if resp.status_code != 200:
                continue
            chunk_set = {d.lower() for d in chunk}
            for work in resp.json().get("results", []) or []:
                w_doi = normalize_doi(work.get("doi"))
                if w_doi:
                    found[w_doi] = work

                # Also index merged works by any queried arXiv DOI present in ids or locations
                candidate_refs: list[str] = []
                ids_obj = work.get("ids") or {}
                if isinstance(ids_obj, dict):
                    for key in ("doi", "arxiv"):
                        val = ids_obj.get(key)
                        if isinstance(val, str) and val:
                            candidate_refs.append(val)
                for loc in work.get("locations") or []:
                    if not isinstance(loc, dict):
                        continue
                    for key in ("landing_page_url", "pdf_url", "doi"):
                        val = loc.get(key)
                        if isinstance(val, str) and val:
                            candidate_refs.append(val)

                for ref_str in candidate_refs:
                    ref_doi = normalize_doi(ref_str)
                    if ref_doi and ref_doi in chunk_set:
                        found[ref_doi] = work
                    arx_m = _ARXIV_DOI_OR_URL_RE.search(ref_str)
                    if arx_m:
                        arx_doi = f"10.48550/arxiv.{arx_m.group(1).lower()}"
                        if arx_doi in chunk_set:
                            found[arx_doi] = work
        except (httpx.HTTPError, ValueError):
            continue
    return found, rate_limited


def _lookup_crossref_doi(
    doi: str,
    client: httpx.Client,
    timeout: float,
) -> tuple[dict[str, Any] | None, bool]:
    encoded = urllib.parse.quote(doi, safe="")
    resp = _get_with_retry(client, f"{CROSSREF_WORKS_URL}/{encoded}", timeout=timeout, max_attempts=4)
    if resp is None:
        return None, False
    if resp.status_code == 429:
        return None, True
    if resp.status_code != 200:
        return None, False
    try:
        return resp.json().get("message"), False
    except ValueError:
        return None, False


def _lookup_doi_org_csl(
    doi: str,
    client: httpx.Client,
    timeout: float,
) -> dict[str, Any] | None:
    """Resolve DOI metadata via official doi.org CSL-JSON content negotiation when OpenAlex/CrossRef throttle."""
    encoded = urllib.parse.quote(doi, safe="/")
    headers = {
        "Accept": "application/vnd.citationstyles.csl+json",
        "User-Agent": AUDIT_HEADERS["User-Agent"],
    }
    try:
        resp = client.get(f"{DOI_ORG_URL}/{encoded}", headers=headers, timeout=timeout)
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None
    except (httpx.HTTPError, ValueError):
        return None


def _is_better_title_candidate(
    cand_sim: float,
    cand_year: int | None,
    best_sim: float,
    best_year: int | None,
    cited_year: int | None,
) -> bool:
    """Prefer higher title similarity, breaking near-ties (>= 0.85 within 0.03) by cited publication year."""
    if cand_sim > best_sim + 0.03:
        return True
    if best_sim > cand_sim + 0.03:
        return False
    if cited_year is not None and cand_sim >= 0.85 and best_sim >= 0.85:
        cand_ok = cand_year is not None and abs(cand_year - cited_year) <= 1
        best_ok = best_year is not None and abs(best_year - cited_year) <= 1
        if cand_ok and not best_ok:
            return True
        if best_ok and not cand_ok:
            return False
    return cand_sim > best_sim


def _search_openalex_by_title(
    title: str,
    client: httpx.Client,
    timeout: float,
    *,
    cited_year: int | None = None,
) -> tuple[dict[str, Any] | None, float, bool]:
    try:
        resp = client.get(
            OPENALEX_WORKS_URL,
            params=_openalex_params({"search": title, "per-page": 5}),
            headers=AUDIT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code == 429:
            return None, 0.0, True
        if resp.status_code != 200:
            return None, 0.0, False
        best_work: dict[str, Any] | None = None
        best_sim = 0.0
        best_year: int | None = None
        for work in resp.json().get("results", []) or []:
            cand_title = str(work.get("title") or "").strip()
            sim = compute_title_similarity(title, cand_title)
            pub_yr = work.get("publication_year")
            cand_year = int(pub_yr) if isinstance(pub_yr, int) else None
            if _is_better_title_candidate(sim, cand_year, best_sim, best_year, cited_year):
                best_sim = sim
                best_work = work
                best_year = cand_year
        return best_work, best_sim, False
    except (httpx.HTTPError, ValueError):
        return None, 0.0, False


def _search_crossref_by_title(
    title: str,
    client: httpx.Client,
    timeout: float,
    *,
    cited_year: int | None = None,
) -> tuple[dict[str, Any] | None, float, bool]:
    resp = _get_with_retry(
        client,
        CROSSREF_WORKS_URL,
        params={"query.title": title, "rows": 5},
        timeout=timeout,
        max_attempts=4,
    )
    if resp is None:
        return None, 0.0, False
    if resp.status_code == 429:
        return None, 0.0, True
    if resp.status_code != 200:
        return None, 0.0, False
    try:
        items = (resp.json().get("message") or {}).get("items") or []
    except ValueError:
        return None, 0.0, False
    best_item: dict[str, Any] | None = None
    best_sim = 0.0
    best_year: int | None = None
    for item in items:
        titles = item.get("title") or []
        cand_title = str(titles[0] if titles else "").strip()
        sim = compute_title_similarity(title, cand_title)
        cand_year = _crossref_extract_year(item)
        if _is_better_title_candidate(sim, cand_year, best_sim, best_year, cited_year):
            best_sim = sim
            best_item = item
            best_year = cand_year
    return best_item, best_sim, False


def _is_preprint_entry(entry: CitationEntry, lookup_doi: str | None) -> bool:
    """Return True when a citation represents a preprint (arXiv/bioRxiv/SSRN/etc.) eligible for upgrade."""
    entry_doi = normalize_doi(entry.doi)
    has_non_preprint_doi = bool(
        entry_doi
        and entry_doi.startswith("10.")
        and not any(entry_doi.startswith(pref) for pref in _PREPRINT_DOI_PREFIXES)
    )
    venue_clean = (entry.venue or "").strip()
    has_non_preprint_venue = bool(venue_clean and not _PREPRINT_VENUE_RE.search(venue_clean))

    # Already has both a published publisher DOI and a non-preprint venue -> never upgrade
    if has_non_preprint_doi and has_non_preprint_venue:
        return False

    if entry.arxiv_id:
        return True
    if lookup_doi and any(lookup_doi.lower().startswith(pref) for pref in _PREPRINT_DOI_PREFIXES):
        return True
    if venue_clean and _PREPRINT_VENUE_RE.search(venue_clean):
        return True
    if (
        entry.source == "bibtex"
        and not has_non_preprint_doi
        and not has_non_preprint_venue
        and bool(re.match(r"^\s*@(?:misc|unpublished)\b", entry.raw_text or "", flags=re.IGNORECASE))
    ):
        return True
    return False


def _extract_surnames(authors: Sequence[str]) -> list[str]:
    """Normalize BibTeX/OpenAlex/CrossRef author strings into deduplicated lowercase surnames."""
    surnames: list[str] = []
    seen: set[str] = set()
    for raw in authors:
        if not raw:
            continue
        cleaned = _clean_latex_text(str(raw))
        cleaned = unicodedata.normalize("NFKD", cleaned).encode("ascii", "ignore").decode("ascii").lower()
        cleaned = re.sub(r"\bet\s+al\.?\b", " ", cleaned)
        cleaned = cleaned.strip(" ,;.")
        if not cleaned or cleaned in ("others", "et al", "anonymous"):
            continue

        if "," in cleaned:
            # BibTeX "Last, First" or "Last Jr., First"
            surname_part = cleaned.split(",", 1)[0].strip()
        else:
            surname_part = cleaned

        raw_tokens = [tok.strip(".,;:'\"()[]{}") for tok in re.split(r"[\s]+", surname_part) if tok.strip(".,;:'\"()[]{}")]
        if not raw_tokens:
            continue

        # Strip trailing generational/academic suffixes (jr, sr, ii, iii, iv)
        while len(raw_tokens) > 1 and raw_tokens[-1] in _AUTHOR_SUFFIXES:
            raw_tokens.pop()

        # Skip initial-only fragments such as "Y." or "A. J."
        alpha_tokens = [re.sub(r"[^a-z]", "", tok) for tok in raw_tokens]
        alpha_tokens = [tok for tok in alpha_tokens if tok]
        if not alpha_tokens or all(len(tok) <= 1 for tok in alpha_tokens):
            continue

        # Take the final substantive surname token (handles "First Middle Last" & "van der Waals")
        surname = ""
        for tok in reversed(alpha_tokens):
            if tok in _AUTHOR_SUFFIXES:
                continue
            if len(tok) >= 2:
                surname = tok
                break
        if surname and surname not in seen:
            seen.add(surname)
            surnames.append(surname)
    return surnames


def compute_author_overlap(
    authors_a: Sequence[str],
    authors_b: Sequence[str],
) -> tuple[float, bool]:
    """Compute surname overlap ratio and strict author-match gate between two author lists."""
    surnames_a = _extract_surnames(authors_a)
    surnames_b = _extract_surnames(authors_b)
    if not surnames_a or not surnames_b:
        return 0.0, False
    inter = set(surnames_a) & set(surnames_b)
    overlap = len(inter) / min(len(surnames_a), len(surnames_b))
    passed = (overlap >= 0.50) and (surnames_a[0] == surnames_b[0] or len(inter) >= 2)
    return round(min(1.0, overlap), 4), bool(passed)


def _openalex_author_names(work: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for auth in work.get("authorships") or []:
        if not isinstance(auth, dict):
            continue
        author_obj = auth.get("author") or {}
        name = str(author_obj.get("display_name") or auth.get("raw_author_name") or "").strip()
        if name:
            names.append(name)
    return names


def _crossref_author_names(item: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for auth in item.get("author") or []:
        if not isinstance(auth, dict):
            continue
        family = str(auth.get("family") or "").strip()
        given = str(auth.get("given") or "").strip()
        if family:
            names.append(f"{family}, {given}" if given else family)
        else:
            lit = str(auth.get("literal") or auth.get("name") or "").strip()
            if lit:
                names.append(lit)
    return names


def _classify_entry_type(work_type: str, venue: str) -> Literal["article", "inproceedings"]:
    wt = (work_type or "").lower().strip()
    if wt in ("conference-paper", "proceedings-article"):
        return "inproceedings"
    if _CONFERENCE_MARKERS_RE.search(venue or ""):
        return "inproceedings"
    return "article"


def _is_erratum_title(cand_title: str, ref_title: str) -> bool:
    c_low = _normalize_title_for_compare(cand_title)
    r_low = _normalize_title_for_compare(ref_title)
    for pref in _ERRATUM_TITLE_PREFIXES:
        if c_low.startswith(pref) and not r_low.startswith(pref):
            return True
    return False


def _is_valid_published_doi(doi: str | None) -> bool:
    if not doi or not doi.startswith("10."):
        return False
    low = doi.lower()
    return not any(low.startswith(pref) for pref in _REJECT_CANDIDATE_DOI_PREFIXES)


def _extract_openalex_published_candidate(work: dict[str, Any]) -> dict[str, Any] | None:
    """Validate and normalize an OpenAlex work as a peer-reviewed published upgrade candidate."""
    if not isinstance(work, dict):
        return None
    title = str(work.get("title") or "").strip()
    if not title:
        return None
    is_ret = bool(work.get("is_retracted", False)) or title.lower().startswith(
        ("retracted:", "retraction:", "withdrawn:")
    )
    if is_ret:
        return None
    doi = normalize_doi(work.get("doi"))
    if not _is_valid_published_doi(doi):
        return None
    w_type = str(work.get("type") or "").lower().strip()
    if w_type in _REJECT_CANDIDATE_TYPES:
        return None

    venue = ""
    publisher = ""
    locs: list[dict[str, Any]] = []
    pl = work.get("primary_location")
    if isinstance(pl, dict):
        locs.append(pl)
    for loc in work.get("locations") or []:
        if isinstance(loc, dict) and loc is not pl:
            locs.append(loc)
    for loc in locs:
        src = loc.get("source")
        if not isinstance(src, dict):
            continue
        src_name = str(src.get("display_name") or "").strip()
        if not src_name or _REJECT_CANDIDATE_VENUE_RE.search(src_name):
            continue
        src_type = str(src.get("type") or "").lower().strip()
        if src_type == "repository":
            continue
        venue = src_name
        publisher = str(src.get("host_organization_name") or "").strip()
        break

    if not venue:
        return None

    pub_yr = work.get("publication_year")
    year = int(pub_yr) if isinstance(pub_yr, int) else None
    biblio = work.get("biblio") if isinstance(work.get("biblio"), dict) else {}
    volume = str(biblio.get("volume") or "").strip()
    issue = str(biblio.get("issue") or "").strip()
    fp = str(biblio.get("first_page") or "").strip()
    lp = str(biblio.get("last_page") or "").strip()
    pages = f"{fp}--{lp}" if (fp and lp and fp != lp) else (fp or lp)

    return {
        "doi": doi,
        "title": title,
        "venue": venue,
        "year": year,
        "entry_type": _classify_entry_type(w_type, venue),
        "volume": volume,
        "issue": issue,
        "pages": pages,
        "publisher": publisher,
        "authors": _openalex_author_names(work),
    }


def _extract_crossref_published_candidate(item: dict[str, Any]) -> dict[str, Any] | None:
    """Validate and normalize a CrossRef item as a peer-reviewed published upgrade candidate."""
    if not isinstance(item, dict):
        return None
    if _crossref_is_retracted(item):
        return None
    doi = normalize_doi(item.get("DOI"))
    if not _is_valid_published_doi(doi):
        return None
    w_type = str(item.get("type") or "").lower().strip()
    if w_type in _REJECT_CANDIDATE_TYPES:
        return None
    titles = item.get("title") or []
    title = str(titles[0] if titles else "").strip()
    if not title:
        return None
    containers = item.get("container-title") or []
    venue = str(containers[0] if containers else "").strip()
    if not venue or _REJECT_CANDIDATE_VENUE_RE.search(venue):
        return None

    year = _crossref_extract_year(item)
    volume = str(item.get("volume") or "").strip()
    issue = str(item.get("issue") or "").strip()
    raw_page = str(item.get("page") or "").strip()
    pages = raw_page.replace("-", "--", 1) if re.fullmatch(r"\d+-\d+", raw_page) else raw_page
    publisher = str(item.get("publisher") or "").strip()

    return {
        "doi": doi,
        "title": title,
        "venue": venue,
        "year": year,
        "entry_type": _classify_entry_type(w_type, venue),
        "volume": volume,
        "issue": issue,
        "pages": pages,
        "publisher": publisher,
        "authors": _crossref_author_names(item),
    }


def _resolve_preprint_upgrade(
    entry: CitationEntry,
    lookup_doi: str | None,
    *,
    matched_title: str,
    matched_year: int | None,
    oa_by_doi: dict[str, dict[str, Any]],
    dc_by_doi: dict[str, dict[str, Any]],
    matched_oa_work: dict[str, Any] | None,
    matched_cr_item: dict[str, Any] | None,
    client: httpx.Client,
    timeout: float,
    oa_rate_limited: bool,
    is_mock: bool,
    crossref_calls: int,
) -> tuple[PublishedUpgradeMatch | None, bool, int]:
    """Resolve a peer-reviewed published counterpart for a preprint via merged DOI or strict title search."""
    # Path A: Merged OpenAlex work already fetched in oa_by_doi
    if lookup_doi and lookup_doi in oa_by_doi:
        merged_work = oa_by_doi[lookup_doi]
        cand = _extract_openalex_published_candidate(merged_work)
        if cand is not None:
            ref_title_a = entry.title or matched_title
            if not _is_erratum_title(cand["title"], ref_title_a):
                if entry.title and len(entry.title.split()) >= 2:
                    t_sim = compute_title_similarity(entry.title, cand["title"])
                    title_ok = t_sim >= 0.85
                else:
                    t_sim = 1.0
                    title_ok = True

                entry_surnames = _extract_surnames(entry.authors)
                if entry_surnames:
                    a_overlap, auth_ok = compute_author_overlap(entry_surnames, cand["authors"])
                else:
                    a_overlap, auth_ok = 1.0, True

                cand_year_a = cand["year"]
                year_ok = (
                    entry.year is None
                    or cand_year_a is None
                    or (entry.year - 1 <= cand_year_a <= entry.year + 5)
                )

                if title_ok and auth_ok and year_ok:
                    return (
                        PublishedUpgradeMatch(
                            published_doi=cand["doi"],
                            published_title=cand["title"],
                            published_venue=cand["venue"],
                            published_year=cand["year"],
                            entry_type=cand["entry_type"],
                            volume=cand["volume"],
                            issue=cand["issue"],
                            pages=cand["pages"],
                            publisher=cand["publisher"],
                            title_similarity=round(t_sim, 4),
                            author_overlap=round(a_overlap, 4),
                            source="openalex_merged",
                        ),
                        oa_rate_limited,
                        crossref_calls,
                    )

    # Path B: Unmerged Title Search on OpenAlex -> CrossRef
    ref_title = (entry.title or matched_title or "").strip()
    if len(ref_title.split()) < 3:
        return None, oa_rate_limited, crossref_calls

    ref_surnames = _extract_surnames(entry.authors)
    if not ref_surnames and lookup_doi and lookup_doi in oa_by_doi:
        ref_surnames = _extract_surnames(_openalex_author_names(oa_by_doi[lookup_doi]))
    if not ref_surnames and lookup_doi and lookup_doi in dc_by_doi:
        ref_surnames = _extract_surnames(dc_by_doi[lookup_doi].get("authors") or [])
    if not ref_surnames and matched_oa_work is not None:
        ref_surnames = _extract_surnames(_openalex_author_names(matched_oa_work))
    if not ref_surnames and matched_cr_item is not None:
        ref_surnames = _extract_surnames(_crossref_author_names(matched_cr_item))
    if not ref_surnames:
        return None, oa_rate_limited, crossref_calls

    ref_year = entry.year if entry.year is not None else matched_year

    def _select_best(
        candidates: list[dict[str, Any]],
        source_label: str,
    ) -> PublishedUpgradeMatch | None:
        best_match: PublishedUpgradeMatch | None = None
        best_score = -1.0
        for cand in candidates:
            if _is_erratum_title(cand["title"], ref_title):
                continue
            t_sim = compute_title_similarity(ref_title, cand["title"])
            if t_sim < 0.88:
                continue
            a_overlap, auth_ok = compute_author_overlap(ref_surnames, cand["authors"])
            if not auth_ok:
                continue
            cand_year = cand["year"]
            if ref_year is not None and cand_year is not None:
                if not (ref_year - 1 <= cand_year <= ref_year + 5):
                    continue
            score = t_sim + 0.2 * a_overlap
            if score > best_score:
                best_score = score
                best_match = PublishedUpgradeMatch(
                    published_doi=cand["doi"],
                    published_title=cand["title"],
                    published_venue=cand["venue"],
                    published_year=cand_year,
                    entry_type=cand["entry_type"],
                    volume=cand["volume"],
                    issue=cand["issue"],
                    pages=cand["pages"],
                    publisher=cand["publisher"],
                    title_similarity=round(t_sim, 4),
                    author_overlap=round(a_overlap, 4),
                    source=source_label,
                )
        return best_match

    # Reuse matched work/item from step 3 if it already represents the published version
    if matched_oa_work is not None:
        oa_existing_cand = _extract_openalex_published_candidate(matched_oa_work)
        if oa_existing_cand is not None:
            oa_existing_match = _select_best([oa_existing_cand], "openalex_search")
            if oa_existing_match is not None:
                return oa_existing_match, oa_rate_limited, crossref_calls

    # B1. Search OpenAlex (per-page=8)
    if not oa_rate_limited:
        try:
            resp = client.get(
                OPENALEX_WORKS_URL,
                params=_openalex_params({"search": ref_title, "per-page": 8}),
                headers=AUDIT_HEADERS,
                timeout=timeout,
            )
            if resp.status_code == 429:
                oa_rate_limited = True
            elif resp.status_code == 200:
                raw_results = resp.json().get("results") or []
                oa_cands = [
                    c for w in raw_results
                    if (c := _extract_openalex_published_candidate(w)) is not None
                ]
                oa_best = _select_best(oa_cands, "openalex_search")
                if oa_best is not None:
                    return oa_best, oa_rate_limited, crossref_calls
        except (httpx.HTTPError, ValueError):
            pass

    if matched_cr_item is not None:
        cr_existing_cand = _extract_crossref_published_candidate(matched_cr_item)
        if cr_existing_cand is not None:
            cr_existing_match = _select_best([cr_existing_cand], "crossref_search")
            if cr_existing_match is not None:
                return cr_existing_match, oa_rate_limited, crossref_calls

    # B2. Fallback search CrossRef (rows=8)
    if crossref_calls > 0 and not is_mock:
        time.sleep(0.25)
    crossref_calls += 1
    cr_resp = _get_with_retry(
        client,
        CROSSREF_WORKS_URL,
        params={"query.title": ref_title, "rows": 8},
        timeout=timeout,
        max_attempts=3,
    )
    if cr_resp is not None and cr_resp.status_code == 200:
        try:
            cr_items = (cr_resp.json().get("message") or {}).get("items") or []
            cr_cands = [
                c for it in cr_items
                if (c := _extract_crossref_published_candidate(it)) is not None
            ]
            cr_best = _select_best(cr_cands, "crossref_search")
            if cr_best is not None:
                return cr_best, oa_rate_limited, crossref_calls
        except ValueError:
            pass

    return None, oa_rate_limited, crossref_calls


def audit_citations(
    entries: Sequence[CitationEntry],
    max_entries: int = 35,
    timeout: float = 12.0,
    http_client: httpx.Client | None = None,
    resolve_preprint_upgrades: bool = True,
) -> CitationAuditReport:
    """Verify extracted citations against OpenAlex and CrossRef for existence, metadata, and retractions."""
    total_extracted = len(entries)
    checked_entries = list(entries[:max_entries])
    skipped_count = max(0, total_extracted - len(checked_entries))

    if not checked_entries:
        return CitationAuditReport(total_extracted=0, total_checked=0)

    own_client = http_client is None
    client = http_client or httpx.Client(headers=AUDIT_HEADERS, timeout=timeout, follow_redirects=True)

    try:
        # Collect normalized DOIs (plus arXiv DataCite DOIs when no explicit DOI is present)
        entry_lookup_dois: list[str | None] = []
        batch_dois: list[str] = []
        for entry in checked_entries:
            norm_d = normalize_doi(entry.doi)
            if not norm_d and entry.arxiv_id:
                bare_arx = re.sub(r"v\d+$", "", entry.arxiv_id.strip())
                norm_d = f"10.48550/arxiv.{bare_arx}".lower()
            entry_lookup_dois.append(norm_d)
            if norm_d:
                batch_dois.append(norm_d)

        oa_by_doi, oa_rate_limited = (
            _batch_lookup_openalex_dois(batch_dois, client, timeout) if batch_dois else ({}, False)
        )
        missing_datacite = [d for d in batch_dois if d.startswith("10.48550/") and d not in oa_by_doi]
        dc_by_doi = (
            _batch_lookup_datacite_dois(missing_datacite, client, timeout) if missing_datacite else {}
        )
        is_mock = _is_mock_client(client)
        crossref_calls = 0
        doi_cache: dict[str, dict[str, Any]] = {}
        items: list[CitationAuditItem] = []

        for entry, lookup_doi in zip(checked_entries, entry_lookup_dois):
            matched_title = ""
            matched_doi = ""
            matched_year: int | None = None
            matched_source = ""
            is_retracted = False
            matched_by_doi = False
            title_sim = 0.0
            hit_rate_limit = False
            matched_oa_work: dict[str, Any] | None = None
            matched_cr_item: dict[str, Any] | None = None

            # 0. Reuse cached DOI result if identical DOI already resolved in this audit run
            if lookup_doi and lookup_doi in doi_cache:
                cached = doi_cache[lookup_doi]
                matched_by_doi = True
                matched_source = cached["source"]
                matched_title = cached["title"]
                matched_doi = cached["doi"]
                matched_year = cached["year"]
                is_retracted = cached["is_retracted"]
                if entry.title and matched_title:
                    title_sim = compute_title_similarity(entry.title, matched_title)

            # 1. Try OpenAlex DOI batch result
            if not matched_by_doi and lookup_doi and lookup_doi in oa_by_doi:
                work = oa_by_doi[lookup_doi]
                matched_by_doi = True
                matched_source = "openalex"
                matched_title = str(work.get("title") or "").strip()
                matched_doi = normalize_doi(work.get("doi")) or lookup_doi
                pub_yr = work.get("publication_year")
                matched_year = int(pub_yr) if isinstance(pub_yr, int) else None
                is_retracted = bool(work.get("is_retracted", False)) or matched_title.lower().startswith(
                    ("retracted:", "retraction:")
                )
                if entry.title and matched_title:
                    title_sim = compute_title_similarity(entry.title, matched_title)

            # 1b. Try DataCite DOI batch result (arXiv preprints 10.48550/*)
            if not matched_by_doi and lookup_doi and lookup_doi in dc_by_doi:
                dc_rec = dc_by_doi[lookup_doi]
                matched_by_doi = True
                matched_source = "datacite"
                matched_title = str(dc_rec.get("title") or "").strip()
                matched_doi = str(dc_rec.get("doi") or lookup_doi)
                matched_year = dc_rec.get("year")
                is_retracted = matched_title.lower().startswith(("retracted:", "retraction:", "withdrawn:"))
                if entry.title and matched_title:
                    title_sim = compute_title_similarity(entry.title, matched_title)

            # 2. Fallback to CrossRef DOI lookup (skip 10.48550/* DataCite-only arXiv DOIs)
            if not matched_by_doi and lookup_doi and not lookup_doi.startswith("10.48550/"):
                if crossref_calls > 0 and not is_mock:
                    time.sleep(0.25)
                crossref_calls += 1
                cr_msg, cr_429 = _lookup_crossref_doi(lookup_doi, client, timeout)
                if cr_429:
                    hit_rate_limit = True
                if cr_msg is not None:
                    matched_by_doi = True
                    matched_source = "crossref"
                    titles = cr_msg.get("title") or []
                    matched_title = str(titles[0] if titles else "").strip()
                    matched_doi = normalize_doi(cr_msg.get("DOI")) or lookup_doi
                    matched_year = _crossref_extract_year(cr_msg)
                    is_retracted = _crossref_is_retracted(cr_msg)
                    if entry.title and matched_title:
                        title_sim = compute_title_similarity(entry.title, matched_title)

            # 2b. Fallback to official doi.org CSL-JSON resolver when OpenAlex/CrossRef throttle
            if not matched_by_doi and lookup_doi and not lookup_doi.startswith("10.48550/"):
                csl = _lookup_doi_org_csl(lookup_doi, client, timeout)
                if csl is not None:
                    matched_by_doi = True
                    matched_source = "doi.org"
                    raw_t = csl.get("title")
                    matched_title = str(raw_t[0] if isinstance(raw_t, list) and raw_t else (raw_t or "")).strip()
                    matched_doi = normalize_doi(csl.get("DOI")) or lookup_doi
                    matched_year = _crossref_extract_year(csl)
                    is_retracted = _crossref_is_retracted(csl) or matched_title.lower().startswith(
                        ("retracted:", "retraction:", "withdrawn:")
                    )
                    if entry.title and matched_title:
                        title_sim = compute_title_similarity(entry.title, matched_title)

            if matched_by_doi and lookup_doi and lookup_doi not in doi_cache:
                doi_cache[lookup_doi] = {
                    "source": matched_source,
                    "title": matched_title,
                    "doi": matched_doi,
                    "year": matched_year,
                    "is_retracted": is_retracted,
                }

            # 3. Title search fallback (OpenAlex -> CrossRef) if no DOI match
            matched_by_title = False
            if not matched_by_doi and entry.title and len(entry.title.split()) >= 2:
                oa_work, oa_sim = None, 0.0
                if not oa_rate_limited:
                    oa_work, oa_sim, hit_429 = _search_openalex_by_title(
                        entry.title, client, timeout, cited_year=entry.year
                    )
                    if hit_429:
                        oa_rate_limited = True
                if oa_work is not None and oa_sim >= 0.78:
                    matched_by_title = True
                    matched_oa_work = oa_work
                    matched_source = "openalex"
                    matched_title = str(oa_work.get("title") or "").strip()
                    matched_doi = normalize_doi(oa_work.get("doi")) or ""
                    pub_yr = oa_work.get("publication_year")
                    matched_year = int(pub_yr) if isinstance(pub_yr, int) else None
                    is_retracted = bool(oa_work.get("is_retracted", False)) or matched_title.lower().startswith(
                        ("retracted:", "retraction:")
                    )
                    title_sim = oa_sim
                else:
                    if crossref_calls > 0 and not is_mock:
                        time.sleep(0.25)
                    crossref_calls += 1
                    cr_item, cr_sim, cr_429 = _search_crossref_by_title(
                        entry.title, client, timeout, cited_year=entry.year
                    )
                    if cr_429:
                        hit_rate_limit = True
                    if cr_item is not None and cr_sim >= 0.78:
                        matched_by_title = True
                        matched_cr_item = cr_item
                        matched_source = "crossref"
                        titles = cr_item.get("title") or []
                        matched_title = str(titles[0] if titles else "").strip()
                        matched_doi = normalize_doi(cr_item.get("DOI")) or ""
                        matched_year = _crossref_extract_year(cr_item)
                        is_retracted = _crossref_is_retracted(cr_item)
                        title_sim = cr_sim
                    else:
                        title_sim = max(oa_sim, cr_sim)

            # 4. Classify strictly into retracted | metadata_mismatch | verified | unverified
            if (matched_by_doi or matched_by_title) and is_retracted:
                status = "retracted"
                reason = f"Retracted publication detected via {matched_source} (DOI: {matched_doi or 'N/A'})."
            elif matched_by_doi:
                has_substantive_title = bool(entry.title and len(entry.title.split()) >= 2)
                norm_matched = _normalize_title_for_compare(matched_title)
                norm_raw = _normalize_title_for_compare(entry.raw_text)
                raw_contains_title = bool(
                    entry.source == "text"
                    and len(norm_matched) >= 6
                    and norm_matched in norm_raw
                )
                effective_sim = max(title_sim, 0.95 if raw_contains_title else 0.0)
                year_diff = (
                    abs(entry.year - matched_year)
                    if (entry.year is not None and matched_year is not None)
                    else 0
                )
                is_merged_arxiv_publish = bool(
                    lookup_doi
                    and lookup_doi.startswith("10.48550/")
                    and matched_doi
                    and matched_doi != lookup_doi
                    and not matched_doi.startswith("10.48550/")
                    and (
                        entry.year is None
                        or matched_year is None
                        or (entry.year - 1 <= matched_year <= entry.year + 5)
                    )
                )
                if has_substantive_title and matched_title and effective_sim < 0.55:
                    status = "metadata_mismatch"
                    reason = (
                        f"DOI resolved to a different title (similarity={title_sim:.2f}): "
                        f"cited '{entry.title[:80]}' vs indexed '{matched_title[:80]}'."
                    )
                elif year_diff >= 2 and not is_merged_arxiv_publish:
                    status = "metadata_mismatch"
                    reason = (
                        f"Publication year mismatch for DOI {matched_doi}: "
                        f"cited {entry.year} vs indexed {matched_year} (diff={year_diff} yrs)."
                    )
                else:
                    status = "verified"
                    if raw_contains_title and title_sim < effective_sim:
                        title_sim = effective_sim
                    reason = f"Verified via {matched_source} DOI lookup."
            elif matched_by_title:
                year_diff = (
                    abs(entry.year - matched_year)
                    if (entry.year is not None and matched_year is not None)
                    else 0
                )
                if year_diff >= 2:
                    status = "metadata_mismatch"
                    reason = (
                        f"Title matched ({title_sim:.2f}) via {matched_source}, but publication year differs: "
                        f"cited {entry.year} vs indexed {matched_year}."
                    )
                else:
                    status = "verified"
                    reason = f"Verified via {matched_source} title search (similarity={title_sim:.2f})."
            else:
                status = "unverified"
                matched_source = "none"
                if hit_rate_limit:
                    reason = (
                        "Upstream bibliographic API rate-limited (HTTP 429); "
                        "retry shortly or configure OPENALEX_API_KEY."
                    )
                else:
                    reason = "No reliable OpenAlex, DataCite, or CrossRef match found (possible hallucinated citation or unindexed source)."

            # 5. Preprint-to-published upgrade resolution
            published_upgrade: PublishedUpgradeMatch | None = None
            if (
                resolve_preprint_upgrades
                and status != "retracted"
                and _is_preprint_entry(entry, lookup_doi)
            ):
                published_upgrade, oa_rate_limited, crossref_calls = _resolve_preprint_upgrade(
                    entry,
                    lookup_doi,
                    matched_title=matched_title,
                    matched_year=matched_year,
                    oa_by_doi=oa_by_doi,
                    dc_by_doi=dc_by_doi,
                    matched_oa_work=matched_oa_work,
                    matched_cr_item=matched_cr_item,
                    client=client,
                    timeout=timeout,
                    oa_rate_limited=oa_rate_limited,
                    is_mock=is_mock,
                    crossref_calls=crossref_calls,
                )

            items.append(
                CitationAuditItem(
                    entry=entry,
                    status=status,
                    matched_title=matched_title,
                    matched_doi=matched_doi,
                    matched_year=matched_year,
                    matched_source=matched_source,
                    title_similarity=round(title_sim, 4),
                    is_retracted=is_retracted,
                    reason=reason,
                    published_upgrade=published_upgrade,
                )
            )
    finally:
        if own_client:
            client.close()

    verified_count = sum(1 for it in items if it.status == "verified")
    retracted_count = sum(1 for it in items if it.status == "retracted")
    mismatch_count = sum(1 for it in items if it.status == "metadata_mismatch")
    unverified_count = sum(1 for it in items if it.status == "unverified")
    upgradable_count = sum(1 for it in items if it.published_upgrade is not None)

    warnings: list[str] = []
    warnings_en: list[str] = []
    if retracted_count > 0:
        ret_keys = ", ".join(it.entry.key or it.entry.title[:40] for it in items if it.status == "retracted")
        warnings.append(
            f"철회 논문 인용 경고 (Retracted Citation): {retracted_count}건의 철회된 문헌이 탐지되었습니다 ({ret_keys})."
        )
        warnings_en.append(
            f"Retracted Citation Warning: {retracted_count} retracted reference(s) detected ({ret_keys})."
        )
    if mismatch_count > 0:
        mis_keys = ", ".join(it.entry.key or it.entry.title[:40] for it in items if it.status == "metadata_mismatch")
        warnings.append(
            f"서지 메타데이터 불일치 경고: {mismatch_count}건의 인용에서 DOI/제목/연도 불일치가 발견되었습니다 ({mis_keys})."
        )
        warnings_en.append(
            f"Metadata Mismatch Warning: {mismatch_count} citation(s) have conflicting DOI/title/year metadata ({mis_keys})."
        )
    if unverified_count > 0:
        warnings.append(
            f"미검증 인용 경고: {unverified_count}건의 인용이 OpenAlex/CrossRef에서 확인되지 않았습니다 (환각 인용 또는 미색인 문헌 여부 확인 필요)."
        )
        warnings_en.append(
            f"Unverified Citation Warning: {unverified_count} citation(s) could not be verified across OpenAlex/DataCite/CrossRef."
        )
    if upgradable_count > 0:
        upg_keys = ", ".join(
            it.entry.key or it.entry.title[:40] for it in items if it.published_upgrade is not None
        )
        warnings.append(
            f"프리프린트 출판본 업그레이드 가능 (Preprint Upgrade Available): {upgradable_count}건의 프리프린트 인용에 정식 출판본이 확인되었습니다 ({upg_keys})."
        )
        warnings_en.append(
            f"Preprint Upgrade Available: {upgradable_count} preprint citation(s) have confirmed peer-reviewed published versions ({upg_keys})."
        )

    return CitationAuditReport(
        total_extracted=total_extracted,
        total_checked=len(items),
        verified_count=verified_count,
        retracted_count=retracted_count,
        metadata_mismatch_count=mismatch_count,
        unverified_count=unverified_count,
        skipped_count=skipped_count,
        upgradable_count=upgradable_count,
        items=items,
        warnings=warnings,
        warnings_en=warnings_en,
    )


def _parse_bibtex_fields_ordered(fields_str: str) -> list[tuple[str, str, str, str]]:
    """Parse BibTeX fields in order, returning (orig_name, lower_name, raw_literal, inner_val)."""
    ordered: list[tuple[str, str, str, str]] = []
    i = 0
    n = len(fields_str)
    while i < n:
        while i < n and fields_str[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
        name_start = i
        while i < n and (fields_str[i].isalnum() or fields_str[i] in "_-"):
            i += 1
        orig_name = fields_str[name_start:i].strip()
        lower_name = orig_name.lower()
        while i < n and fields_str[i] in " \t\r\n":
            i += 1
        if i >= n or fields_str[i] != "=":
            while i < n and fields_str[i] != ",":
                i += 1
            continue
        i += 1  # skip '='
        while i < n and fields_str[i] in " \t\r\n":
            i += 1
        if i >= n:
            break

        val_lit_start = i
        if fields_str[i] == "{":
            depth = 1
            val_start = i + 1
            i += 1
            while i < n and depth > 0:
                if fields_str[i] == "{" and not _is_escaped_bs(fields_str, i):
                    depth += 1
                elif fields_str[i] == "}" and not _is_escaped_bs(fields_str, i):
                    depth -= 1
                i += 1
            inner_val = fields_str[val_start : i - 1].strip()
            raw_literal = fields_str[val_lit_start:i].strip()
        elif fields_str[i] == '"':
            q_depth = 0
            val_start = i + 1
            i += 1
            while i < n:
                ch = fields_str[i]
                if ch == "{" and not _is_escaped_bs(fields_str, i):
                    q_depth += 1
                elif ch == "}" and not _is_escaped_bs(fields_str, i):
                    q_depth = max(0, q_depth - 1)
                elif ch == '"' and q_depth == 0 and not _is_escaped_bs(fields_str, i):
                    break
                i += 1
            inner_val = fields_str[val_start:i].strip()
            if i < n:
                i += 1
            raw_literal = fields_str[val_lit_start:i].strip()
        else:
            val_start = i
            while i < n and fields_str[i] not in ",\r\n}":
                i += 1
            inner_val = fields_str[val_start:i].strip()
            raw_literal = inner_val

        if orig_name:
            ordered.append((orig_name, lower_name, raw_literal, inner_val))
    return ordered


def _patch_bibtex_entry(
    raw_entry: str,
    entry_type: str,
    open_ch: str,
    close_ch: str,
    cite_key: str,
    fields_str: str,
    entry: CitationEntry,
    upgrade: PublishedUpgradeMatch,
) -> str:
    """Construct a deterministically upgraded BibTeX entry preserving cite_key and untouched field literals."""
    parsed_fields = _parse_bibtex_fields_ordered(fields_str)

    # Detect indentation style from existing entry
    indent = "  "
    for ln in fields_str.splitlines():
        m_ind = re.match(r"^([ \t]+)[A-Za-z]", ln)
        if m_ind:
            indent = m_ind.group(1)
            break

    new_type = upgrade.entry_type
    venue_field = "booktitle" if new_type == "inproceedings" else "journal"
    drop_venue_field = "journal" if new_type == "inproceedings" else "booktitle"

    # Prepare updated field map
    updates: dict[str, str] = {}
    if upgrade.published_venue:
        updates[venue_field] = f"{{{upgrade.published_venue}}}"
    if upgrade.published_year is not None:
        updates["year"] = f"{{{upgrade.published_year}}}"
    if upgrade.volume:
        updates["volume"] = f"{{{upgrade.volume}}}"
    if upgrade.issue:
        updates["number"] = f"{{{upgrade.issue}}}"
    if upgrade.pages:
        updates["pages"] = f"{{{upgrade.pages}}}"
    if upgrade.publisher:
        updates["publisher"] = f"{{{upgrade.publisher}}}"
    updates["doi"] = f"{{{upgrade.published_doi}}}"

    out_fields: list[tuple[str, str]] = []
    seen_lower: set[str] = set()
    has_eprint = any(low == "eprint" for _, low, _, _ in parsed_fields)
    has_archiveprefix = any(low == "archiveprefix" for _, low, _, _ in parsed_fields)

    for orig_name, low, raw_lit, inner_val in parsed_fields:
        if low == drop_venue_field:
            # Replace removed venue field in place with the new venue field if not emitted yet
            if venue_field in updates and venue_field not in seen_lower:
                out_fields.append((venue_field, updates[venue_field]))
                seen_lower.add(venue_field)
            continue
        if low in seen_lower:
            continue
        if low == "howpublished":
            cleaned_hp = _clean_latex_text(inner_val).lower()
            if "arxiv" in cleaned_hp:
                continue
        if low == "url":
            if "arxiv.org" in inner_val.lower():
                out_fields.append((orig_name, f"{{https://doi.org/{upgrade.published_doi}}}"))
                seen_lower.add(low)
                continue
        if low in updates:
            out_fields.append((orig_name, updates[low]))
            seen_lower.add(low)
            continue
        out_fields.append((orig_name, raw_lit))
        seen_lower.add(low)

    # Append any new fields not already updated in place
    append_order = [venue_field, "year", "volume", "number", "pages", "publisher", "doi"]
    for fname in append_order:
        if fname in updates and fname not in seen_lower:
            out_fields.append((fname, updates[fname]))
            seen_lower.add(fname)

    # Preserve arXiv provenance in eprint / archiveprefix
    if entry.arxiv_id and not has_eprint:
        out_fields.append(("eprint", f"{{{entry.arxiv_id}}}"))
        seen_lower.add("eprint")
        if not has_archiveprefix:
            out_fields.append(("archiveprefix", "{arXiv}"))
            seen_lower.add("archiveprefix")

    field_lines = [f"{indent}{fname} = {fval}" for fname, fval in out_fields]
    joined_fields = ",\n".join(field_lines)
    return f"@{new_type}{open_ch}{cite_key},\n{joined_fields}\n{close_ch}"


def upgrade_bibtex_text(
    bibtex_text: str,
    audit_report: CitationAuditReport,
) -> tuple[str, list[BibtexUpgradeDiff]]:
    """Patch only upgradable preprint entries in a BibTeX string while keeping all other bytes identical."""
    if not bibtex_text or "@" not in bibtex_text:
        return bibtex_text, []

    upgrade_by_key: dict[str, tuple[CitationEntry, PublishedUpgradeMatch]] = {
        it.entry.key: (it.entry, it.published_upgrade)
        for it in audit_report.items
        if it.entry.key and it.published_upgrade is not None
    }
    if not upgrade_by_key:
        return bibtex_text, []

    out_parts: list[str] = []
    diffs: list[BibtexUpgradeDiff] = []
    last_copied = 0

    for at_idx, cursor, entry_type, open_ch, close_ch, body_start in _iter_bibtex_entry_spans(bibtex_text):
        raw_entry = bibtex_text[at_idx:cursor]
        body = bibtex_text[body_start : cursor - 1]

        if entry_type in ("comment", "preamble", "string"):
            continue

        comma_idx = body.find(",")
        if comma_idx == -1:
            continue
        cite_key = body[:comma_idx].strip()
        if cite_key not in upgrade_by_key:
            continue

        entry, upgrade = upgrade_by_key[cite_key]
        fields_str = body[comma_idx + 1 :]
        after_bib = _patch_bibtex_entry(
            raw_entry=raw_entry,
            entry_type=entry_type,
            open_ch=open_ch,
            close_ch=close_ch,
            cite_key=cite_key,
            fields_str=fields_str,
            entry=entry,
            upgrade=upgrade,
        )

        out_parts.append(bibtex_text[last_copied:at_idx])
        out_parts.append(after_bib)
        last_copied = cursor

        diffs.append(
            BibtexUpgradeDiff(
                key=cite_key,
                old_entry_type=entry_type,
                new_entry_type=upgrade.entry_type,
                arxiv_id=entry.arxiv_id or "",
                published_doi=upgrade.published_doi,
                published_venue=upgrade.published_venue,
                published_year=upgrade.published_year,
                before_bib=raw_entry,
                after_bib=after_bib,
            )
        )

    out_parts.append(bibtex_text[last_copied:])
    return "".join(out_parts), diffs


def audit_and_upgrade_bibtex(
    bibtex_text: str,
    *,
    max_entries: int = 100,
    timeout: float = 12.0,
    http_client: httpx.Client | None = None,
) -> tuple[str, list[BibtexUpgradeDiff], CitationAuditReport]:
    """Parse, audit, resolve published upgrades, and deterministically patch a BibTeX bibliography."""
    entries = parse_bibtex_entries(bibtex_text)
    report = audit_citations(
        entries,
        max_entries=max_entries,
        timeout=timeout,
        http_client=http_client,
        resolve_preprint_upgrades=True,
    )
    upgraded_bib, diffs = upgrade_bibtex_text(bibtex_text, report)
    return upgraded_bib, diffs, report
