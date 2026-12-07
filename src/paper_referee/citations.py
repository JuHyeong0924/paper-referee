"""Citation extraction (BibTeX & manuscript text) and OpenAlex/CrossRef verification."""

from __future__ import annotations

from difflib import SequenceMatcher
import re
import time
from typing import Any, Sequence
import urllib.parse

import httpx

from .models import CitationAuditItem, CitationAuditReport, CitationEntry
from .openalex import with_openalex_api_key

OPENALEX_WORKS_URL = "https://api.openalex.org/works"
CROSSREF_WORKS_URL = "https://api.crossref.org/works"
DATACITE_DOIS_URL = "https://api.datacite.org/dois"
DOI_ORG_URL = "https://doi.org"
AUDIT_HEADERS = {
    "User-Agent": "PaperReferee/1.0 (mailto:research@example.org)",
    "Accept": "application/json",
}

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s,;<>\"'}\]|]+)", flags=re.IGNORECASE)
_ARXIV_RE = re.compile(
    r"(?:arxiv(?:\s+preprint)?(?:\s+arxiv)?(?:\.org/(?:abs|pdf))?\s*[:/]\s*|corr,?\s+abs/)(\d{4}\.\d{4,5}(?:v\d+)?)",
    flags=re.IGNORECASE,
)
_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")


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


def parse_bibtex_entries(bibtex_text: str) -> list[CitationEntry]:
    """Parse BibTeX entries (`@article{...}`, `@inproceedings{...}`, etc.) into CitationEntry models."""
    if not bibtex_text or "@" not in bibtex_text:
        return []

    entries: list[CitationEntry] = []
    pos = 0
    length = len(bibtex_text)

    while pos < length:
        at_idx = bibtex_text.find("@", pos)
        if at_idx == -1:
            break
        header_match = re.match(r"@([A-Za-z]+)\s*([{(])", bibtex_text[at_idx:])
        if not header_match:
            pos = at_idx + 1
            continue

        entry_type = header_match.group(1).lower()
        open_ch = header_match.group(2)
        close_ch = "}" if open_ch == "{" else ")"
        body_start = at_idx + header_match.end()

        depth = 1
        cursor = body_start
        in_quotes = False
        while cursor < length and depth > 0:
            ch = bibtex_text[cursor]
            if ch == '"' and (cursor == 0 or bibtex_text[cursor - 1] != "\\"):
                in_quotes = not in_quotes
            elif not in_quotes:
                if ch == open_ch:
                    depth += 1
                elif ch == close_ch:
                    depth -= 1
            cursor += 1

        if depth != 0:
            break

        raw_entry = bibtex_text[at_idx:cursor]
        body = bibtex_text[body_start : cursor - 1].strip()
        pos = cursor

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
    fields: dict[str, str] = {}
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
        field_name = fields_str[name_start:i].strip().lower()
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

        if fields_str[i] == "{":
            depth = 1
            val_start = i + 1
            i += 1
            while i < n and depth > 0:
                if fields_str[i] == "{":
                    depth += 1
                elif fields_str[i] == "}":
                    depth -= 1
                i += 1
            val = fields_str[val_start : i - 1]
        elif fields_str[i] == '"':
            val_start = i + 1
            i += 1
            while i < n:
                if fields_str[i] == '"' and fields_str[i - 1] != "\\":
                    break
                i += 1
            val = fields_str[val_start:i]
            i += 1
        else:
            val_start = i
            while i < n and fields_str[i] not in ",\r\n}":
                i += 1
            val = fields_str[val_start:i].strip()

        if field_name:
            fields[field_name] = val.strip()
    return fields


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
                    wait_sec = 0.7 * (attempt + 1)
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
            if rec_doi:
                found[rec_doi] = {"title": title, "year": year, "doi": rec_doi}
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
            for work in resp.json().get("results", []) or []:
                w_doi = normalize_doi(work.get("doi"))
                if w_doi:
                    found[w_doi] = work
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


def audit_citations(
    entries: Sequence[CitationEntry],
    max_entries: int = 35,
    timeout: float = 12.0,
    http_client: httpx.Client | None = None,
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
                    time.sleep(0.15)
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
                        time.sleep(0.15)
                    crossref_calls += 1
                    cr_item, cr_sim, cr_429 = _search_crossref_by_title(
                        entry.title, client, timeout, cited_year=entry.year
                    )
                    if cr_429:
                        hit_rate_limit = True
                    if cr_item is not None and cr_sim >= 0.78:
                        matched_by_title = True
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
                if has_substantive_title and matched_title and effective_sim < 0.55:
                    status = "metadata_mismatch"
                    reason = (
                        f"DOI resolved to a different title (similarity={title_sim:.2f}): "
                        f"cited '{entry.title[:80]}' vs indexed '{matched_title[:80]}'."
                    )
                elif year_diff >= 2:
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
                )
            )
    finally:
        if own_client:
            client.close()

    verified_count = sum(1 for it in items if it.status == "verified")
    retracted_count = sum(1 for it in items if it.status == "retracted")
    mismatch_count = sum(1 for it in items if it.status == "metadata_mismatch")
    unverified_count = sum(1 for it in items if it.status == "unverified")

    warnings: list[str] = []
    if retracted_count > 0:
        ret_keys = ", ".join(it.entry.key or it.entry.title[:40] for it in items if it.status == "retracted")
        warnings.append(
            f"철회 논문 인용 경고 (Retracted Citation): {retracted_count}건의 철회된 문헌이 탐지되었습니다 ({ret_keys})."
        )
    if mismatch_count > 0:
        mis_keys = ", ".join(it.entry.key or it.entry.title[:40] for it in items if it.status == "metadata_mismatch")
        warnings.append(
            f"서지 메타데이터 불일치 경고: {mismatch_count}건의 인용에서 DOI/제목/연도 불일치가 발견되었습니다 ({mis_keys})."
        )
    if unverified_count > 0:
        warnings.append(
            f"미검증 인용 경고: {unverified_count}건의 인용이 OpenAlex/CrossRef에서 확인되지 않았습니다 (환각 인용 또는 미색인 문헌 여부 확인 필요)."
        )

    return CitationAuditReport(
        total_extracted=total_extracted,
        total_checked=len(items),
        verified_count=verified_count,
        retracted_count=retracted_count,
        metadata_mismatch_count=mismatch_count,
        unverified_count=unverified_count,
        skipped_count=skipped_count,
        items=items,
        warnings=warnings,
    )
