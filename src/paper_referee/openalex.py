"""OpenAlex scholarly API helpers for prior-art retrieval and venue evidence grounding."""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any

import httpx

from .models import RelatedPaper

OPENALEX_BASE_URL = "https://api.openalex.org"
OPENALEX_HEADERS = {
    "User-Agent": "PaperReferee/1.0 (+https://github.com/JuHyeong0924/paper-referee)",
    "Accept": "application/json",
}


def _is_placeholder_key(value: str) -> bool:
    low = value.strip().lower()
    return (not low) or low.startswith(("your_", "replace_", "changeme", "<"))


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _read_env_file_value(key_name: str, env_file: Path | None = None) -> str:
    candidates: list[Path] = []
    if env_file is not None:
        candidates.append(env_file)
    else:
        candidates.append(Path.cwd() / ".env")
        pkg_root = Path(__file__).resolve().parent.parent.parent
        candidates.append(pkg_root / ".env")
    for path in candidates:
        if not path.is_file():
            continue
        try:
            for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == key_name:
                    val = v.strip().strip('"').strip("'").strip()
                    if not _is_placeholder_key(val):
                        return val
        except (OSError, UnicodeDecodeError):
            continue
    return ""


def resolve_openalex_api_key(env_file: Path | None = None) -> str:
    """Resolve optional OPENALEX_API_KEY from OS environment or local .env file."""
    env_val = os.environ.get("OPENALEX_API_KEY", "").strip()
    if env_val and not _is_placeholder_key(env_val):
        return env_val
    return _read_env_file_value("OPENALEX_API_KEY", env_file=env_file)


def with_openalex_api_key(
    params: dict[str, Any],
    *,
    env_file: Path | None = None,
) -> dict[str, Any]:
    """Attach optional `api_key` query parameter to OpenAlex requests when configured."""
    out = dict(params)
    oa_key = resolve_openalex_api_key(env_file=env_file)
    if oa_key:
        out["api_key"] = oa_key
    return out

_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "using", "based",
    "via", "into", "over", "towards", "toward", "study", "analysis", "approach",
    "paper", "propose", "proposed", "method", "model", "results", "show",
    "their", "these", "those", "which", "where", "when", "have", "been",
}


def reconstruct_openalex_abstract(inverted_index: dict[str, list[int]] | None) -> str:
    """Reconstruct plain abstract text from OpenAlex abstract_inverted_index."""
    if not inverted_index or not isinstance(inverted_index, dict):
        return ""
    pos_tokens: list[tuple[int, str]] = []
    for word, positions in inverted_index.items():
        if not isinstance(word, str) or not word or not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and not isinstance(pos, bool) and pos >= 0:
                pos_tokens.append((pos, word))
    if not pos_tokens:
        return ""
    pos_tokens.sort(key=lambda item: item[0])
    return re.sub(r"\s+", " ", " ".join(tok for _, tok in pos_tokens)).strip()


def _extract_query_terms(text: str, max_terms: int = 8) -> str:
    tokens = [
        t for t in re.findall(r"[A-Za-z0-9]{3,}", text.lower()) if t not in _STOPWORDS
    ]
    unique: list[str] = []
    for tok in tokens:
        if tok not in unique:
            unique.append(tok)
        if len(unique) >= max_terms:
            break
    return " ".join(unique)


def fetch_openalex_related_context(
    title: str,
    abstract: str = "",
    max_results: int = 5,
    *,
    exclude_title: str | None = None,
    timeout: float = 10.0,
    http_client: httpx.Client | None = None,
) -> list[RelatedPaper]:
    """Query public OpenAlex Works API to fetch multidisciplinary peer-reviewed prior art."""
    if max_results <= 0:
        return []
    query_seed = f"{title} {abstract[:300]}".strip()
    search_query = _extract_query_terms(query_seed, max_terms=8)
    if not search_query:
        return []

    own_client = http_client is None
    client = http_client or httpx.Client(headers=OPENALEX_HEADERS, timeout=timeout, follow_redirects=True)
    try:
        resp = client.get(
            f"{OPENALEX_BASE_URL}/works",
            params=with_openalex_api_key({"search": search_query, "per-page": max(10, max_results * 2)}),
            headers=OPENALEX_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError):
        return []
    finally:
        if own_client:
            client.close()

    if not isinstance(payload, dict):
        return []
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        return []

    exclude_target = title if exclude_title is None else exclude_title
    norm_exclude = re.sub(r"\W+", "", exclude_target.lower())
    results: list[RelatedPaper] = []

    for work in raw_results:
        if not isinstance(work, dict):
            continue
        work_title = re.sub(r"\s+", " ", str(work.get("title") or "")).strip()
        if not work_title:
            continue
        norm_title = re.sub(r"\W+", "", work_title.lower())
        if norm_exclude and norm_title:
            if norm_title == norm_exclude:
                continue
            if len(norm_title) >= 12 and len(norm_exclude) >= 12 and (
                norm_title in norm_exclude or norm_exclude in norm_title
            ):
                continue

        abstract_text = reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
        if not abstract_text:
            continue

        if len(abstract_text) > 320:
            summary = abstract_text[:317].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
        else:
            summary = abstract_text

        raw_id = str(work.get("id") or "").strip()
        raw_doi = str(work.get("doi") or "").strip()
        clean_doi = raw_doi.replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
        if raw_id:
            work_id = raw_id.rsplit("/", 1)[-1]
        elif clean_doi:
            work_id = clean_doi
        else:
            work_id = "OpenAlex"

        published = str(work.get("publication_date") or work.get("publication_year") or "").strip()[:10]
        raw_primary_loc = work.get("primary_location")
        primary_loc = raw_primary_loc if isinstance(raw_primary_loc, dict) else {}
        raw_source_obj = primary_loc.get("source")
        source_obj = raw_source_obj if isinstance(raw_source_obj, dict) else {}
        venue_name = str(source_obj.get("display_name") or "").strip() or "Preprint / OpenAlex"

        results.append(
            RelatedPaper(
                work_id=work_id,
                title=work_title,
                published=published,
                venue=venue_name,
                summary=summary,
                cited_by_count=_safe_int(work.get("cited_by_count"), 0),
                doi=clean_doi,
            )
        )
        if len(results) >= max_results:
            break

    return results


def fetch_openalex_venue_evidence(
    journal_name: str,
    *,
    timeout: float = 12.0,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch grounded journal metadata and top 5 cited recent works from OpenAlex Sources API."""
    query = journal_name.strip()
    if not query:
        return {"found": False, "query": journal_name, "top_recent_works": []}

    own_client = http_client is None
    client = http_client or httpx.Client(headers=OPENALEX_HEADERS, timeout=timeout, follow_redirects=True)
    try:
        resp = client.get(
            f"{OPENALEX_BASE_URL}/sources",
            params=with_openalex_api_key({"search": query, "per-page": 5}),
            headers=OPENALEX_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
        raw_sources = payload.get("results") if isinstance(payload, dict) else None
        sources = [s for s in raw_sources if isinstance(s, dict)] if isinstance(raw_sources, list) else []
        if not sources:
            return {"found": False, "query": query, "top_recent_works": []}

        norm_query = re.sub(r"[^a-z0-9]+", " ", query.lower()).strip()
        selected = sources[0]
        for candidate in sources:
            disp = str(candidate.get("display_name") or "")
            norm_disp = re.sub(r"[^a-z0-9]+", " ", disp.lower()).strip()
            if norm_disp == norm_query:
                selected = candidate
                break

        raw_source_id = str(selected.get("id") or "")
        source_id = raw_source_id.rsplit("/", 1)[-1] if raw_source_id else ""

        topics: list[str] = []
        raw_topics = selected.get("topics") or selected.get("x_concepts") or []
        if isinstance(raw_topics, list):
            for t in raw_topics[:10]:
                if not isinstance(t, dict):
                    continue
                t_name = str(t.get("display_name") or "").strip()
                if t_name and t_name not in topics:
                    topics.append(t_name)

        top_recent_works: list[dict[str, Any]] = []
        if source_id:
            try:
                works_resp = client.get(
                    f"{OPENALEX_BASE_URL}/works",
                    params=with_openalex_api_key(
                        {
                            "filter": f"primary_location.source.id:{source_id},publication_year:>2019",
                            "sort": "cited_by_count:desc",
                            "per-page": 5,
                        }
                    ),
                    headers=OPENALEX_HEADERS,
                    timeout=timeout,
                )
                works_resp.raise_for_status()
                works_payload = works_resp.json()
                raw_works = works_payload.get("results") if isinstance(works_payload, dict) else None
                for work in (raw_works if isinstance(raw_works, list) else []):
                    if not isinstance(work, dict):
                        continue
                    w_concepts: list[str] = []
                    raw_concepts = work.get("topics") or work.get("concepts") or []
                    if isinstance(raw_concepts, list):
                        for c in raw_concepts[:5]:
                            if not isinstance(c, dict):
                                continue
                            cname = str(c.get("display_name") or "").strip()
                            if cname and cname not in w_concepts:
                                w_concepts.append(cname)
                    top_recent_works.append(
                        {
                            "title": str(work.get("title") or "").strip(),
                            "publication_year": work.get("publication_year"),
                            "cited_by_count": _safe_int(work.get("cited_by_count"), 0),
                            "concepts": w_concepts,
                        }
                    )
            except (httpx.HTTPError, ValueError):
                pass

        raw_issn = selected.get("issn")
        issn_list = list(raw_issn) if isinstance(raw_issn, list) else []
        return {
            "found": True,
            "query": query,
            "source_id": source_id,
            "display_name": str(selected.get("display_name") or query).strip(),
            "host_organization_name": str(selected.get("host_organization_name") or "").strip(),
            "issn_l": str(selected.get("issn_l") or "").strip(),
            "issn": issn_list,
            "homepage_url": str(selected.get("homepage_url") or "").strip(),
            "works_count": _safe_int(selected.get("works_count"), 0),
            "cited_by_count": _safe_int(selected.get("cited_by_count"), 0),
            "topics": topics,
            "top_recent_works": top_recent_works,
        }
    except (httpx.HTTPError, ValueError) as exc:
        return {
            "found": False,
            "query": query,
            "top_recent_works": [],
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if own_client:
            client.close()
