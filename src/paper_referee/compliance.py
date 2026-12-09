"""Deterministic Double-Blind Anonymity and LaTeX/BibTeX Cross-Reference Compliance Auditor."""

from __future__ import annotations

import re
import urllib.parse

from .citations import (
    _extract_surnames,
    _normalize_title_for_compare,
    compute_title_similarity,
    normalize_doi,
)
from .models import (
    CitationEntry,
    ComplianceAuditReport,
    ComplianceIssue,
    ManuscriptBundle,
)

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

_HAS_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
_LATEX_IGNORED_ENVS: frozenset[str] = frozenset(
    {"verbatim", "verbatim*", "lstlisting", "minted", "comment"}
)

_SAFE_AUTHOR_META: frozenset[str] = frozenset(
    {
        "anonymous",
        "anonymous author",
        "anonymous authors",
        "unknown",
        "none",
        "n/a",
        "-",
        "untitled",
    }
)
_SAFE_ANON_AUTHOR_RE = re.compile(
    r"^anonymous(?:\s+(?:author(?:\(s\)|s)?|submission(?:\s*#?\d+)?|review(?:er)?))?$",
    flags=re.IGNORECASE,
)
_ENGINE_ONLY_AUTHOR_RE = re.compile(
    r"^(?:(?:pdf|xe|lua)?(?:la)?tex|overleaf|arxiv(?:\.org)?)(?:[\s/\-_v0-9.]*)?$",
    flags=re.IGNORECASE,
)
_HOME_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]Users[/\\][^/\\\s;,'\"]+|/(?:Users|home)/[^/\s;,'\"]+)",
    flags=re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_URL_RE = re.compile(r"https?://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s<>\"'()\[\]{}\\]*)?")

_IMMEDIATE_LEAK_HOSTS: tuple[str, ...] = (
    "drive.google.com",
    "docs.google.com",
    "dropbox.com",
    "onedrive.live.com",
    "1drv.ms",
)
_CONTEXT_REPO_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "www.github.com",
        "raw.githubusercontent.com",
        "gitlab.com",
        "www.gitlab.com",
        "huggingface.co",
        "www.huggingface.co",
        "bitbucket.org",
        "www.bitbucket.org",
    }
)
_ANON_OWNERS: frozenset[str] = frozenset(
    {"anonymous", "anon", "anonymous-author", "anonymous-authors"}
)
_KNOWN_THIRD_PARTY_ORGS: frozenset[str] = frozenset(
    {
        "pytorch",
        "tensorflow",
        "huggingface",
        "scikit-learn",
        "scipy",
        "numpy",
        "google-research",
        "openai",
        "facebookresearch",
        "microsoft",
        "nvidia",
    }
)
_TILDE_HOMEPAGE_RE = re.compile(r"^/~[A-Za-z0-9._-]+")
_CODE_AVAIL_SECTION_RE = re.compile(
    r"(?:reproduc|code[\s_-]*availab|data[\s_-]*availab|availability|artifact)",
    flags=re.IGNORECASE,
)
_ABS_CONCL_SECTION_RE = re.compile(
    r"(?:abstract|conclusion|concluding)",
    flags=re.IGNORECASE,
)
_RELEASE_SECTION_RE = re.compile(
    r"(?:abstract|conclusion|concluding|reproduc|code[\s_-]*availab|"
    r"data[\s_-]*availab|availability|broader\s+impact|artifact)",
    flags=re.IGNORECASE,
)
_EXPLICIT_CODE_ARTIFACT_OWNERSHIP_RE = re.compile(
    r"(?:\bour\s+(?:source\s+)?(?:code|codebase|repo|repository|implementation|project\s+page|artifact|github)\b|"
    r"\bcode\s+(?:of|for)\s+our\b|"
    r"\bimplementation\s+(?:of|for)\s+our\b|"
    r"\bwe\s+(?:release|released|open[\-\s]?source|open[\-\s]?sourced|host|hosted|publish|published)\s+"
    r"(?:the\s+|our\s+)?(?:source\s+)?(?:code|codebase|repo|repository|implementation|dataset|datasets|model|models|weights|checkpoints?|benchmark|artifact|project)\b|"
    r"\bwe\s+make\s+(?:the\s+|our\s+)?(?:source\s+)?(?:code|data|datasets?|models?|weights|checkpoints?|implementation)\s+(?:publicly\s+)?available\b|"
    r"\bour\s+(?:model|models|dataset|datasets|benchmark|framework|checkpoint|weights|software|library|tool|package)\s+"
    r"(?:is|are)\s+(?:publicly\s+)?(?:available|released|hosted|open[\-\s]?sourced|published)\s+at\b|"
    r"본\s*연구(?:의|에서)?\s*(?:코드|구현|저장소)|"
    r"우리의\s*(?:코드|구현|저장소))",
    flags=re.IGNORECASE,
)
_KNOWN_ORG_DIRECT_CLAIM_RE = re.compile(
    r"(?:\bour\s+(?:source\s+)?(?:code|codebase|repo|repository|implementation|project\s+page|artifact)\b|"
    r"\bwe\s+(?:release|released|open[\-\s]?source|open[\-\s]?sourced|publish|published)\s+our\b|"
    r"본\s*연구(?:의|에서)?\s*(?:코드|구현|저장소))",
    flags=re.IGNORECASE,
)
_HOSTING_LINK_CUE_RE = re.compile(
    r"(?:\b(?:at|available|released|hosted|open[\-\s]?sourced?|published|found)\b|:|공개|제공|배포|저장소)",
    flags=re.IGNORECASE,
)
_CLAUSE_SPLIT_BEFORE_RE = re.compile(
    r"(?:;\s*|,\s*(?:and|while|whereas|but)\s+|\b(?:while|whereas)\s+|"
    r"\band\s+(?=(?:we\s+)?(?:release|released|provide|open[\-\s]?source|open[\-\s]?sourced|"
    r"publish|published|host|hosted|make\s+|our\s+(?:source\s+)?(?:code|repo|repository|implementation))))",
    flags=re.IGNORECASE,
)
_CLAUSE_SPLIT_AFTER_RE = re.compile(
    r"(?:;|,\s*(?:and|while|whereas|but)\b|\b(?:while|whereas)\b|"
    r"\band\s+(?:release|released|provide|open[\-\s]?source|we\b|our\b))",
    flags=re.IGNORECASE,
)
_GENERAL_RELEASE_CUE_RE = re.compile(
    r"(?:\bsource\s+code\s+(?:is\s+)?available\b|"
    r"\b(?:the\s+)?code\s+(?:is\s+)?available\s+at\b|"
    r"\bimplementation\s+(?:is\s+)?available\s+at\b|"
    r"\bcode\s+and\s+(?:data|models?|weights|checkpoints?)\s+(?:are\s+)?available\b|"
    r"\bcode\s+is\s+(?:released|hosted|publicly\s+available)\b|"
    r"\bopen[\-\s]?sourced?\s+at\b|"
    r"\bproject\s+page\s*(?:is\s+at\b|:)|"
    r"코드[^.\n]{0,20}(?:공개|제공|배포)|"
    r"저장소[^.\n]{0,15}(?:공개|제공))",
    flags=re.IGNORECASE,
)
_ABS_CONCL_CODE_FRAME_RE = re.compile(
    r"(?:\b(?:code|source\s+code|repo|repository|implementation|artifact|"
    r"project\s+page|checkpoint|weights|open[\-\s]?source|released|publicly\s+available)\b|"
    r"코드|저장소|공개)",
    flags=re.IGNORECASE,
)
_ANON_PLACEHOLDER_RE = re.compile(
    r"(?:\banon(?:ymous)?\b|\bblind\s+review\b|\bunder\s+review\b|\bdouble[\-\s]?blind\b|"
    r"\b(?:paper|submission|manuscript)\s*(?:id|no\.?|number|#)\b|익명)",
    flags=re.IGNORECASE,
)
_GENERIC_TEMPLATE_PLACEHOLDER_RE = re.compile(
    r"^(?:affiliation|address|email|e-mail|institution|department|author\(s\)|authors?)$",
    flags=re.IGNORECASE,
)
_BENIGN_AUTHOR_FOOTNOTE_PHRASE = (
    r"(?:"
    r"(?:denotes?\s+|indicates?\s+)?(?:equal|joint|shared)\s+"
    r"(?:contribution|contributions|first\s+authors?|advising|supervision|leadership)"
    r"|(?:co[\-\s]?first|joint\s+first|corresponding)\s+authors?"
    r"|(?:authors?\s+(?:are\s+)?(?:listed|ordered)\s+(?:in\s+)?)?"
    r"(?:alphabetical(?:ly)?(?:\s+order)?|random(?:ly)?(?:\s+order)?)"
    r"|(?:listing|author)\s+order\s+(?:is\s+)?(?:alphabetical|random)"
    r"|work\s+in\s+progress"
    r"|preprint(?:\.\s*under\s+review)?"
    r"|under\s+(?:double[\-\s]?blind\s+)?review"
    r"|code\s+(?:and\s+data\s+)?will\s+be\s+(?:released|made\s+available)\s+upon\s+(?:acceptance|publication)"
    r")"
)
_BENIGN_AUTHOR_FOOTNOTE_RE = re.compile(
    rf"^[*†‡§#\s]*(?:{_BENIGN_AUTHOR_FOOTNOTE_PHRASE})"
    rf"(?:[\s.,;]*(?:and\s+)?{_BENIGN_AUTHOR_FOOTNOTE_PHRASE})*[\s.,;]*$",
    flags=re.IGNORECASE,
)
_ACK_NAMED_ENTITY_RE = re.compile(
    r"(?:\b(?:prof\.?|dr\.?|professor|university|univ\.?|institute|college|lab(?:oratory)?|"
    r"grant|nsf|nih|nrf|erc|darpa|doe|onr|afosr|jsps|nsfc|epsrc|dfg|iitp|msit|bk21|"
    r"google|meta|microsoft|amazon|nvidia|deepmind|openai|anthropic)\b|"
    r"한국연구재단|과제번호|대학교|연구소|교수)",
    flags=re.IGNORECASE,
)
_ACK_EXPLICIT_OMISSION_RE = re.compile(
    r"(?:"
    r"(?:omitted|removed|hidden|redacted|withheld|anonymized|anonymised|left\s+blank|blanked|suppressed)"
    r"(?:\s+for|\s+during|\s+in|\s+under)?\s+(?:the\s+)?(?:double[\-\s]?blind|blind|anonymous)\s+(?:peer\s+)?review|"
    r"^(?:this\s+section\s+(?:is|has\s+been)\s+)?(?:omitted|removed|hidden|redacted|withheld|anonymized|anonymised|tbd|placeholder)\.?$|"
    r"^anonymous(?:\s+for\s+(?:double[\-\s]?blind\s+|blind\s+)?review)?\.?$|"
    r"익명\s*심사[^.\n]{0,25}(?:생략|제외|삭제|비공개)|"
    r"^(?:익명|생략|삭제)\.?$"
    r")",
    flags=re.IGNORECASE,
)
_GRANT_AGENCIES_PAT = (
    r"(?:National|NSF|NIH|NRF|ERC|DARPA|DOE|ONR|AFOSR|JSPS|NSFC|EPSRC|DFG|IITP|MSIT|BK21)"
)
_GRANT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"\b(?:supported|funded)\s+by\s+(?:the\s+)?(?:grant\b|{_GRANT_AGENCIES_PAT}\b)"
        r"(?:[^.\n]|(?<=\bNo)\.|(?<=\bNos)\.){0,100}",
        flags=re.IGNORECASE,
    ),
    re.compile(r"\bGrant\s+(?:No\.?|Number|#)\s*:?\s*[A-Z0-9\-]{3,}", flags=re.IGNORECASE),
    re.compile(r"(?:한국연구재단|과제번호|연구비\s*지원)[^.\n]{0,60}"),
)
_CITE_CMD_PAT = (
    r"\\(?:cite[a-zA-Z]*|parencite|textcite|autocite|footcite|"
    r"Cite[a-zA-Z]*|Parencite|Textcite|Autocite|Footcite)"
    r"\*?(?:\[[^\]]*\])*\{[^}]+\}"
)
_BRACKET_CITE_PAT = (
    r"(?<!\$)\[\s*(?:[1-9]\d{0,3}(?:\s*[,–\-]\s*[1-9]\d{0,3})*|"
    r"[A-Za-z][A-Za-z\s.\-,&]{1,28}\d{4}[a-z]?)\s*\](?!\$)"
)
_ANY_CITE_PAT = rf"(?:{_BRACKET_CITE_PAT}|{_CITE_CMD_PAT}|\([A-Z][^)\n]{{1,45}}\d{{4}}[a-z]?\))"
_MATH_BEFORE_BRACKET_RE = re.compile(
    r"(?:\\in|\\notin|\\subset(?:eq)?|\\supset(?:eq)?|\\subseteq|\\supseteq|\\left|"
    r"\\approx|\\sim|∈|⊂|⊆|=|:=|[+\-*/^_])\s*\$?\s*$"
)
_SELF_CITE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bin\s+our\s+(?:prior|previous|earlier|preliminary|recent)\s+"
        r"(?:work|paper|study|studies|publication)s?[\s~]*"
        + _ANY_CITE_PAT,
        flags=re.IGNORECASE,
    ),
    re.compile(
        r"\bwe\s+(?:previously|earlier)\s+(?:proposed|introduced|developed|showed|demonstrated|proved)\b"
        r"[^.\n]{0,65}[\s~]*"
        + _ANY_CITE_PAT,
        flags=re.IGNORECASE,
    ),
    re.compile(r"본\s*연구진의\s*선행\s*연구"),
)
_SENTENCE_BOUNDARY_RE = re.compile(
    r"(?<!\be\.g)(?<!\bi\.e)(?<!\bal)(?<!\bFig)(?<!\bTab)(?<!\bSec)"
    r"(?<!\bEq)(?<!\bNo)(?<!\bvs)(?<!\bDr)(?<!\bProf)[.!?](?:\s+|\n+|$)|\n\s*\n"
)
_EXPLICIT_PART_RE = re.compile(
    r"\b(?:(?:part|pt\.?|vol(?:ume)?\.?|section|sec\.?|book|chapter|ch\.?)\s*([ivxlcdm]+|\d+)|"
    r"(?:part|pt\.?)\s+([a-z]))\b",
    flags=re.IGNORECASE,
)
_TRAILING_PART_RE = re.compile(
    r"(?:[:\-–—,]|\s)\s*\(?([IVX]{1,4}|[1-9])\)?\s*$"
)
_ROMAN_PART_MAP: dict[str, int] = {
    "i": 1,
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "v": 5,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "x": 10,
    "xi": 11,
    "xii": 12,
}


def _en_safe_snippet(snippet: str, fallback: str) -> str:
    """Return `snippet` if Hangul-free, else a clean English descriptor."""
    if not snippet or _HAS_HANGUL_RE.search(snippet):
        return fallback
    return snippet


def _strip_latex_comments(tex: str) -> str:
    """Remove unescaped LaTeX `%` comments line by line."""
    cleaned_lines: list[str] = []
    for line in tex.splitlines():
        out_chars: list[str] = []
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == "%":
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


def _read_balanced_local(text: str, pos: int, open_ch: str, close_ch: str) -> tuple[str | None, int]:
    n = len(text)
    if pos >= n or text[pos] != open_ch:
        return None, pos
    depth = 1
    i = pos + 1
    while i < n and depth > 0:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[pos + 1 : i], i + 1
        i += 1
    return None, pos


def _strip_latex_ignored_blocks(tex: str) -> str:
    """Single-pass stripper removing `%` comments, verbatim/lstlisting/minted/comment envs, and inline `\\verb`."""
    if not tex:
        return ""
    out: list[str] = []
    n = len(tex)
    i = 0
    while i < n:
        ch = tex[i]
        if ch == "%":
            nl = tex.find("\n", i + 1)
            if nl == -1:
                break
            out.append("\n")
            i = nl + 1
            continue

        if ch == "\\":
            if i + 1 >= n:
                out.append(ch)
                break
            if not tex[i + 1].isalpha():
                out.append(tex[i : i + 2])
                i += 2
                continue
            j = i + 1
            while j < n and tex[j].isalpha():
                j += 1
            cmd = tex[i + 1 : j]

            # Inline \verb|...| or \verb*|...|
            if cmd == "verb":
                p = j
                if p < n and tex[p] == "*":
                    p += 1
                if p < n and tex[p] != "\n":
                    delim = tex[p]
                    end_d = tex.find(delim, p + 1)
                    nl = tex.find("\n", p + 1)
                    if end_d != -1 and (nl == -1 or end_d < nl):
                        out.append(" ")
                        i = end_d + 1
                        continue

            # Ignored environments: verbatim, verbatim*, lstlisting, minted, comment
            if cmd == "begin":
                p = j
                while p < n and tex[p].isspace():
                    p += 1
                env_name, end_p = _read_balanced_local(tex, p, "{", "}")
                if env_name is not None and env_name.strip() in _LATEX_IGNORED_ENVS:
                    env_clean = env_name.strip()
                    end_marker = f"\\end{{{env_clean}}}"
                    found_end = tex.find(end_marker, end_p)
                    out.append("\n")
                    i = found_end + len(end_marker) if found_end != -1 else n
                    continue

            out.append(tex[i:j])
            i = j
            continue

        out.append(ch)
        i += 1
    return "".join(out)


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


def _is_real_email(email: str) -> bool:
    low = email.strip().lower()
    if "@" not in low:
        return False
    local, domain = low.split("@", 1)
    if local.startswith(("anonymous", "anon", "reprints")):
        return False
    if low == "permissions@acm.org":
        return False
    if domain in ("example.com", "example.org") or domain.endswith((".example.com", ".example.org")):
        return False
    return True


def _latex_text_excluding_thebibliography(clean_tex: str) -> str:
    return re.sub(
        r"\\begin\{thebibliography\}.*?\\end\{thebibliography\}",
        "\n",
        clean_tex,
        flags=re.IGNORECASE | re.DOTALL,
    )


def _latex_body_excluding_refs(clean_tex: str) -> str:
    """Extract LaTeX document body, removing ONLY bibliography blocks while preserving Appendix sections."""
    doc_m = re.search(r"\\begin\{document\}(.*?)\\end\{document\}", clean_tex, flags=re.DOTALL)
    body = doc_m.group(1) if doc_m else clean_tex
    body = _latex_text_excluding_thebibliography(body)
    body = re.sub(r"\\(?:bibliography|bibliographystyle)\{[^{}]*\}", "\n", body)
    body = re.sub(r"\\printbibliography(?:\[[^\]]*\])?", "\n", body)
    body = re.sub(
        r"\\section\*?\{(?:References|Bibliography|Works\s+Cited)\}.*?"
        r"(?=\\appendix\b|\\section\*?\{|\\begin\{(?:ack|acks|acknowledgments?|acknowledgements?)\}|\Z)",
        "\n",
        body,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return body


def _plain_text_excluding_references(full_text: str) -> str:
    """Remove ONLY the References/Bibliography section while preserving any Appendix/Acknowledgments after it."""
    matches = list(
        re.finditer(
            r"(?:^|\n)\s*(?:#{1,3}\s*)?(?:references|bibliography|works\s+cited)\s*[:.]?\s*(?:\n|$)",
            full_text,
            flags=re.IGNORECASE,
        )
    )
    if not matches:
        return full_text
    ref_start = matches[-1].start()
    tail = full_text[matches[-1].end() :]
    next_sec = re.search(
        r"\n\s*(?:(?:#{1,3}\s*)?(?:acknowledge?ments?|감사의\s*글|사사|"
        r"appendix(?:\s+[A-Z0-9]+)?|appendices|supplementary\s+material|"
        r"ethics(?:\s+statement)?|broader\s+impact|reproducibility(?:\s+statement)?|"
        r"code\s+availability|data\s+availability)\b|"
        r"#{1,3}\s+[A-Z]\.?\s+[A-Z])",
        tail,
        flags=re.IGNORECASE,
    )
    if next_sec:
        return full_text[:ref_start] + "\n" + tail[next_sec.start() :]
    return full_text[:ref_start]


def _unescape_latex_url(raw_url: str) -> str:
    s = raw_url.strip()
    s = re.sub(r"\\textasciitilde\s*(?:\{\s*\}|\b)", "~", s)
    s = s.replace("\\~{}", "~").replace("\\~", "~")
    s = s.replace("\\_", "_").replace("\\%", "%").replace("\\#", "#").replace("\\&", "&")
    return s.strip()


def _unwrap_latex_urls(tex_body: str) -> str:
    """Unwrap balanced `\\href{url}{label}` and `\\url{url}` (and bare LaTeX-escaped URLs)."""
    out: list[str] = []
    n = len(tex_body)
    i = 0
    while i < n:
        if tex_body[i] == "\\":
            if tex_body.startswith("\\href", i) and (i + 5 >= n or not tex_body[i + 5].isalpha()):
                p = i + 5
                while p < n and tex_body[p].isspace():
                    p += 1
                if p < n and tex_body[p] == "[":
                    _, p = _read_balanced_local(tex_body, p, "[", "]")
                    while p < n and tex_body[p].isspace():
                        p += 1
                url_arg, p1 = _read_balanced_local(tex_body, p, "{", "}")
                if url_arg is not None:
                    while p1 < n and tex_body[p1].isspace():
                        p1 += 1
                    lbl_arg, p2 = _read_balanced_local(tex_body, p1, "{", "}")
                    if lbl_arg is not None:
                        clean_u = _unescape_latex_url(url_arg)
                        clean_l = _strip_latex_formatting(lbl_arg)
                        out.append(f" {clean_u} ({clean_l}) " if clean_l else f" {clean_u} ")
                        i = p2
                        continue
            elif tex_body.startswith("\\url", i) and (i + 4 >= n or not tex_body[i + 4].isalpha()):
                p = i + 4
                while p < n and tex_body[p].isspace():
                    p += 1
                url_arg, p1 = _read_balanced_local(tex_body, p, "{", "}")
                if url_arg is not None:
                    out.append(f" {_unescape_latex_url(url_arg)} ")
                    i = p1
                    continue
        out.append(tex_body[i])
        i += 1
    result = "".join(out)

    # Also unescape LaTeX URL escapes (\_, \~, \textasciitilde{}, \%, \#, \&) in bare prose URLs
    bare_latex_url_re = re.compile(
        r"https?://(?:\\(?:textasciitilde(?:\{\s*\})?|[_~%#&])|[^\s<>\"'()\[\]{}\\])+"
    )
    return bare_latex_url_re.sub(lambda m: _unescape_latex_url(m.group(0)), result)


def _strip_latex_formatting(text: str) -> str:
    s = re.sub(r"\\(?:inst|orcidID|textsuperscript|footnotemark)\*?\{[^{}]*\}", " ", text)
    s = re.sub(r"\\and\b", " ", s)
    s = re.sub(r"\\\\", " ", s)
    s = re.sub(r"\\[a-zA-Z]+\*?\{([^{}]*)\}", r" \1 ", s)
    s = re.sub(r"\\[a-zA-Z]+\*?", " ", s)
    s = s.replace("{", " ").replace("}", " ")
    return re.sub(r"\s+", " ", s).strip()


def _extract_containing_sentence(text: str, start: int, end: int) -> tuple[str, str]:
    """Return `(raw_sentence, sentence_with_urls_masked)` containing span `[start, end)`."""
    raw_sent, masked_sent, _, _ = _extract_sentence_and_local_clause(text, start, end)
    return raw_sent, masked_sent


def _extract_sentence_and_local_clause(
    text: str,
    start: int,
    end: int,
) -> tuple[str, str, str, str]:
    """Return `(raw_sentence, masked_sentence, local_clause_no_urls, before_80_no_urls)` for `[start, end)`."""
    win_lo = max(0, start - 400)
    win_hi = min(len(text), end + 400)
    window = text[win_lo:win_hi]
    rel_start = start - win_lo
    rel_end = end - win_lo

    # Mask URLs with equal-length spaces so URL dots never trigger false sentence breaks
    masked_chars = list(window)
    url_spans: list[tuple[int, int]] = []
    for um in _URL_RE.finditer(window):
        u_clean = um.group(0).rstrip(".,;:)]}'\"")
        u_end = um.start() + len(u_clean)
        url_spans.append((um.start(), u_end))
        for k in range(um.start(), u_end):
            masked_chars[k] = " "
    masked = "".join(masked_chars)

    sent_start = 0
    for bm in _SENTENCE_BOUNDARY_RE.finditer(masked, 0, rel_start):
        sent_start = bm.end()
    for hm in re.finditer(
        r"(?:\\(?:section|subsection|subsubsection|paragraph|begin|end)\*?\{[^{}]*\}|(?:^|\n)\s*#{1,4}\s+[^\n]+\n)",
        masked[:rel_start],
    ):
        sent_start = max(sent_start, hm.end())

    sent_end = len(window)
    bm_after = _SENTENCE_BOUNDARY_RE.search(masked, rel_end)
    if bm_after:
        sent_end = bm_after.start() + 1
    hm_after = re.search(
        r"(?:\\(?:section|subsection|subsubsection|paragraph|begin|end)\*?\{|(?:^|\n)\s*#{1,4}\s+)",
        masked[rel_end:],
    )
    if hm_after:
        sent_end = min(sent_end, rel_end + hm_after.start())

    # Isolate the local clause strictly bound to THIS URL (no cross-URL or sibling-clause bleed)
    clause_start = sent_start
    clause_end = sent_end
    for u_s, u_e in url_spans:
        if u_e <= rel_start and u_e > clause_start:
            clause_start = u_e
        elif u_s >= rel_end and u_s < clause_end:
            clause_end = u_s

    before_seg = masked[clause_start:rel_start]
    for cm in _CLAUSE_SPLIT_BEFORE_RE.finditer(before_seg):
        clause_start_cand = clause_start + cm.end()
        if clause_start_cand <= rel_start:
            clause_start = clause_start_cand

    after_seg = masked[rel_end:clause_end]
    cm_after = _CLAUSE_SPLIT_AFTER_RE.search(after_seg)
    if cm_after:
        clause_end = rel_end + cm_after.start()

    local_clause_no_urls = masked[clause_start:clause_end].strip()
    before_80_no_urls = masked[max(clause_start, rel_start - 80) : rel_start].strip()
    return (
        window[sent_start:sent_end].strip(),
        masked[sent_start:sent_end].strip(),
        local_clause_no_urls,
        before_80_no_urls,
    )


def _build_section_spans(text: str, is_latex: bool) -> list[tuple[int, str]]:
    """Return sorted `(char_offset, heading_title)` anchors across the manuscript body."""
    anchors: list[tuple[int, str]] = [(0, "")]
    if is_latex:
        for m in re.finditer(r"\\begin\{abstract\}", text, flags=re.IGNORECASE):
            anchors.append((m.start(), "Abstract"))
        for m in re.finditer(r"\\end\{abstract\}", text, flags=re.IGNORECASE):
            anchors.append((m.end(), ""))
        for m in re.finditer(
            r"\\(?:section|subsection|subsubsection|paragraph)\*?\{([^{}]+)\}",
            text,
        ):
            anchors.append((m.start(), _strip_latex_formatting(m.group(1))))
    else:
        for m in re.finditer(r"(?:^|\n)\s*#{1,4}\s+([^\n]+)", text):
            anchors.append((m.start(), m.group(1).strip()))
        for m in re.finditer(
            r"(?:^|\n)\s*(?:(?:\d{1,2}\.?|[IVX]{1,4}\.)\s+)?([A-Z][A-Za-z0-9\s\-/&:]{2,70})\s*(?:\n|$)",
            text,
        ):
            cand = m.group(1).strip()
            if len(cand.split()) <= 8 and not cand.endswith("."):
                if _RELEASE_SECTION_RE.search(cand) or re.match(
                    r"^(?:Introduction|Related Work|Background|Method|Experiments?|Results?|Discussion|Appendix)\b",
                    cand,
                    flags=re.IGNORECASE,
                ):
                    anchors.append((m.start(), cand))
    anchors.sort(key=lambda pair: pair[0])
    return anchors


def _section_at_offset(anchors: list[tuple[int, str]], offset: int) -> str:
    active = ""
    for pos, heading in anchors:
        if pos <= offset:
            active = heading
        else:
            break
    return active


def _extract_repo_owner(host: str, path: str) -> str:
    if host.endswith(".github.io"):
        sub = host[: -len(".github.io")].strip(".")
        return sub.split(".")[-1] if sub else ""
    if host not in _CONTEXT_REPO_HOSTS:
        return ""
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        return ""
    if host in ("huggingface.co", "www.huggingface.co") and segments[0].lower() in (
        "datasets",
        "spaces",
        "models",
    ):
        return segments[1] if len(segments) >= 2 else ""
    return segments[0]


def _parse_docclass_anonymization(docclass_opts: str) -> tuple[bool, bool]:
    """Return `(is_anonymized_by_class, has_explicit_anonymous_opt)` from `\\documentclass[...]` options."""
    tokens = [
        re.sub(r"\s+", "", tok).lower()
        for tok in (docclass_opts or "").split(",")
        if tok.strip()
    ]
    has_override = any(
        tok
        in (
            "final",
            "final=true",
            "preprint",
            "preprint=true",
            "camera",
            "camera=true",
            "cameraready",
            "cameraready=true",
            "camera-ready",
            "camera-ready=true",
            "accepted",
            "accepted=true",
            "anonymous=false",
            "review=false",
        )
        for tok in tokens
    )
    if has_override:
        return False, False
    has_explicit_anon = any(tok in ("anonymous", "anonymous=true") for tok in tokens)
    has_review = any(tok in ("review", "review=true") for tok in tokens)
    return (has_explicit_anon or has_review), has_explicit_anon


def _is_ack_placeholder(plain_ack: str) -> bool:
    """Return True ONLY for short, explicit blind-review omission placeholders without named entities."""
    cleaned = plain_ack.strip()
    if len(cleaned) > 140:
        return False
    if _ACK_NAMED_ENTITY_RE.search(cleaned):
        return False
    return bool(_ACK_EXPLICIT_OMISSION_RE.search(cleaned))


def _normalize_part_token(tok: str) -> str:
    low = tok.strip().lower()
    if low in _ROMAN_PART_MAP:
        return str(_ROMAN_PART_MAP[low])
    return low.lstrip("0") or "0"


def _extract_part_marker(title: str) -> tuple[str | None, bool]:
    """Return `(normalized_part_number, is_explicit)` for multi-part titles like 'Part I' / 'Vol. 2' / 'Part A'."""
    cleaned = title.strip()
    m_exp = _EXPLICIT_PART_RE.search(cleaned)
    if m_exp:
        tok = m_exp.group(1) or m_exp.group(2)
        return _normalize_part_token(tok), True
    m_tr = _TRAILING_PART_RE.search(cleaned)
    if m_tr:
        tok = m_tr.group(1)
        if tok.isdigit() or tok.lower() in _ROMAN_PART_MAP:
            return _normalize_part_token(tok), False
    return None, False


def _are_distinct_numbered_parts(title_a: str, title_b: str) -> bool:
    part_a, exp_a = _extract_part_marker(title_a)
    part_b, exp_b = _extract_part_marker(title_b)
    if part_a and part_b and part_a != part_b:
        return True
    if (part_a and exp_a and not part_b) or (part_b and exp_b and not part_a):
        return True
    return False


def _audit_pdf_metadata(bundle: ManuscriptBundle, issues: list[ComplianceIssue]) -> None:
    if not bundle.pdf_metadata:
        return
    for raw_key, raw_val in bundle.pdf_metadata.items():
        val = str(raw_val or "").strip()
        if not val:
            continue
        key_norm = raw_key.lstrip("/").lower()
        disp_key = raw_key if raw_key.startswith("/") else f"/{raw_key}"

        if key_norm == "author":
            low = val.lower()
            if (
                low not in _SAFE_AUTHOR_META
                and not _SAFE_ANON_AUTHOR_RE.fullmatch(low)
                and not _ENGINE_ONLY_AUTHOR_RE.fullmatch(low)
            ):
                val_en = _en_safe_snippet(val[:80], "non-English author metadata")
                issues.append(
                    ComplianceIssue(
                        issue_type="pdf_metadata_leak",
                        category="anonymity",
                        severity="error",
                        target=disp_key,
                        detail_ko=(
                            f"PDF 메타데이터 `{disp_key}`에 저자 식별 정보(`{val[:80]}`)가 포함되어 있습니다. "
                            "더블 블라인드 투고 전 PDF 메타데이터를 익명화하세요."
                        ),
                        detail_en=(
                            f"PDF metadata `{disp_key}` contains author-identifying value (`{val_en}`). "
                            "Scrub PDF metadata before double-blind submission."
                        ),
                    )
                )
        elif key_norm in ("subject", "keywords", "title"):
            emails = [e for e in _EMAIL_RE.findall(val) if _is_real_email(e)]
            has_orcid = "orcid.org" in val.lower()
            if emails or has_orcid:
                leak_desc = emails[0] if emails else "orcid.org"
                issues.append(
                    ComplianceIssue(
                        issue_type="pdf_metadata_leak",
                        category="anonymity",
                        severity="error",
                        target=disp_key,
                        detail_ko=(
                            f"PDF 메타데이터 `{disp_key}`에 이메일 또는 ORCID 식별자(`{leak_desc}`)가 노출되었습니다."
                        ),
                        detail_en=(
                            f"PDF metadata `{disp_key}` exposes an email or ORCID identifier (`{leak_desc}`)."
                        ),
                    )
                )
        elif key_norm in ("creator", "producer"):
            path_m = _HOME_PATH_RE.search(val)
            if path_m:
                issues.append(
                    ComplianceIssue(
                        issue_type="pdf_metadata_leak",
                        category="anonymity",
                        severity="error",
                        target=disp_key,
                        detail_ko=(
                            f"PDF 메타데이터 `{disp_key}`에 로컬 OS 사용자 홈 경로가 포함되어 저자 계정이 노출될 수 있습니다."
                        ),
                        detail_en=(
                            f"PDF metadata `{disp_key}` exposes a local OS user home directory path that can identify the author."
                        ),
                    )
                )


def _audit_non_anonymous_urls(
    bundle: ManuscriptBundle,
    body_for_urls: str,
    is_latex: bool,
    issues: list[ComplianceIssue],
) -> None:
    anchors = _build_section_spans(body_for_urls, is_latex=is_latex)
    abs_low = (bundle.abstract or "").lower()
    flagged_norm: set[str] = set()

    for m in _URL_RE.finditer(body_for_urls):
        url = m.group(0).rstrip(".,;:)]}'\"")
        if not url:
            continue
        norm_url = url.rstrip("/").lower()
        if norm_url in flagged_norm:
            continue
        try:
            parsed = urllib.parse.urlparse(url)
        except Exception:
            continue
        host = (parsed.netloc or "").lower().split(":")[0]
        path = parsed.path or ""
        path_low = path.lower()
        query_low = (parsed.query or "").lower()

        if host == "anonymous.4open.science" or host.endswith(".anonymous.4open.science"):
            continue
        if (host == "osf.io" or host.endswith(".osf.io")) and (
            "view_only=" in query_low or "view_only=" in path_low
        ):
            continue
        if _is_boilerplate_url(url):
            continue

        immediate_reason_ko = ""
        immediate_reason_en = ""
        if any(host == h or host.endswith("." + h) for h in _IMMEDIATE_LEAK_HOSTS):
            immediate_reason_ko = "비익명 클라우드 공유 링크(Google Drive/Dropbox/OneDrive)"
            immediate_reason_en = "non-anonymous cloud sharing link (Google Drive/Dropbox/OneDrive)"
        elif (host == "overleaf.com" or host.endswith(".overleaf.com")) and (
            path_low.startswith("/project") or path_low.startswith("/read")
        ):
            immediate_reason_ko = "비익명 Overleaf 프로젝트/읽기 링크"
            immediate_reason_en = "non-anonymous Overleaf project/read link"
        elif _TILDE_HOMEPAGE_RE.match(path):
            immediate_reason_ko = "개인 학술 홈페이지(`/~user`) 링크"
            immediate_reason_en = "personal academic homepage (`/~user`) link"

        if immediate_reason_ko:
            flagged_norm.add(norm_url)
            url_en = _en_safe_snippet(url, "non-anonymous URL")
            issues.append(
                ComplianceIssue(
                    issue_type="non_anonymous_url",
                    category="anonymity",
                    severity="error",
                    target=url,
                    detail_ko=f"본문에 {immediate_reason_ko}(`{url}`)가 포함되어 더블 블라인드 익명성을 침해할 수 있습니다.",
                    detail_en=f"Body contains a {immediate_reason_en} (`{url_en}`) that may break double-blind anonymity.",
                )
            )
            continue

        owner = _extract_repo_owner(host, path)
        if owner and owner.lower() not in _ANON_OWNERS:
            _, _, clause_no_urls, before_80_no_urls = _extract_sentence_and_local_clause(
                body_for_urls, m.start(), m.end()
            )
            sec_name = _section_at_offset(anchors, m.start())
            is_known_org = owner.lower() in _KNOWN_THIRD_PARTY_ORGS
            has_direct_known_claim = bool(
                _KNOWN_ORG_DIRECT_CLAIM_RE.search(before_80_no_urls)
                and _HOSTING_LINK_CUE_RE.search(before_80_no_urls)
            )
            has_explicit_ownership = bool(_EXPLICIT_CODE_ARTIFACT_OWNERSHIP_RE.search(clause_no_urls))
            has_general_release = bool(_GENERAL_RELEASE_CUE_RE.search(clause_no_urls))
            in_code_avail = bool(sec_name and _CODE_AVAIL_SECTION_RE.search(sec_name))
            in_abs_or_concl = bool(sec_name and _ABS_CONCL_SECTION_RE.search(sec_name)) or (
                norm_url in abs_low
            )
            has_abs_concl_frame = in_abs_or_concl and bool(_ABS_CONCL_CODE_FRAME_RE.search(clause_no_urls))

            should_flag = (
                has_direct_known_claim
                if is_known_org
                else (has_explicit_ownership or has_general_release or in_code_avail or has_abs_concl_frame)
            )
            if should_flag:
                flagged_norm.add(norm_url)
                url_en = _en_safe_snippet(url, "non-anonymous repository URL")
                owner_en = _en_safe_snippet(owner, "non-English owner")
                issues.append(
                    ComplianceIssue(
                        issue_type="non_anonymous_url",
                        category="anonymity",
                        severity="error",
                        target=url,
                        detail_ko=(
                            f"저자 소유·공개 문맥에서 비익명 저장소 링크(`{url}`, owner=`{owner}`)가 검출되었습니다. "
                            "`anonymous.4open.science` 또는 view-only OSF 링크로 교체하세요."
                        ),
                        detail_en=(
                            f"Non-anonymous repository URL (`{url_en}`, owner=`{owner_en}`) detected in an author-release context. "
                            "Replace with an anonymized repository (e.g., `anonymous.4open.science` or OSF view-only)."
                        ),
                    )
                )


def _audit_author_block(bundle: ManuscriptBundle, issues: list[ComplianceIssue]) -> None:
    if bundle.source_type == "latex":
        has_anon_or_review, has_explicit_anon = _parse_docclass_anonymization(bundle.latex_docclass_opts)

        raw_author = bundle.latex_author_raw or ""
        real_emails = [e for e in _EMAIL_RE.findall(raw_author) if _is_real_email(e)]

        # Evaluate each non-empty author/affiliation/institute/email/thanks block independently
        raw_blocks: list[str] = []
        for raw_line in raw_author.splitlines():
            for seg in re.split(r"\\\\", raw_line):
                plain_seg = _strip_latex_formatting(seg)
                if plain_seg and re.search(r"[A-Za-z가-힣]", plain_seg):
                    raw_blocks.append(plain_seg)

        has_any_anon_block = any(_ANON_PLACEHOLDER_RE.search(blk) for blk in raw_blocks)
        leaked_blocks: list[str] = []
        for blk in raw_blocks:
            if _ANON_PLACEHOLDER_RE.search(blk):
                continue
            if _EMAIL_RE.fullmatch(blk) and not _is_real_email(blk):
                continue
            if has_any_anon_block and _GENERIC_TEMPLATE_PLACEHOLDER_RE.fullmatch(blk):
                continue
            if (
                has_any_anon_block
                and len(blk) <= 120
                and not _ACK_NAMED_ENTITY_RE.search(blk)
                and not _URL_RE.search(blk)
                and not any(_is_real_email(e) for e in _EMAIL_RE.findall(blk))
                and _BENIGN_AUTHOR_FOOTNOTE_RE.fullmatch(blk)
            ):
                continue
            if blk not in leaked_blocks:
                leaked_blocks.append(blk)

        flagged_author = False
        if not has_anon_or_review and leaked_blocks:
            flagged_author = True
            snippet = "; ".join(leaked_blocks)[:80]
            snippet_en = _en_safe_snippet(snippet, "non-English author/affiliation block")
            issues.append(
                ComplianceIssue(
                    issue_type="author_block_leak",
                    category="anonymity",
                    severity="error",
                    target=snippet,
                    detail_ko=(
                        f"LaTeX 저자/소속 블록에 비익명 정보(`{snippet}`)가 노출되었으며 "
                        "`\\documentclass`에 익명 옵션(`anonymous`/`review`)이 활성화되지 않았습니다."
                    ),
                    detail_en=(
                        f"LaTeX author/affiliation block exposes non-anonymous identity (`{snippet_en}`) "
                        "without an active `anonymous`/`review` documentclass option."
                    ),
                )
            )

        if not has_explicit_anon and real_emails and not flagged_author:
            emails_str = ", ".join(dict.fromkeys(real_emails))[:90]
            issues.append(
                ComplianceIssue(
                    issue_type="author_block_leak",
                    category="anonymity",
                    severity="error",
                    target=emails_str,
                    detail_ko=(
                        f"LaTeX 저자 블록에 실제 이메일 주소(`{emails_str}`)가 포함되어 있으며 "
                        "`\\documentclass`에 `anonymous` 옵션이 없습니다."
                    ),
                    detail_en=(
                        f"LaTeX author block contains non-anonymous email address(es) (`{emails_str}`) "
                        "without the `anonymous` documentclass option."
                    ),
                )
            )
        return

    # PDF / Markdown: inspect lead text before Abstract (or first 1,500 chars before 1. Introduction)
    text = bundle.full_text or ""
    abs_m = re.search(r"(?:^|\n)\s*(?:#{1,3}\s*)?abstract\b", text, flags=re.IGNORECASE)
    if abs_m and abs_m.start() <= 5000:
        lead = text[: abs_m.start()]
    else:
        intro_m = re.search(
            r"(?:^|\n)\s*(?:#{1,3}\s*)?(?:1\.?\s+introduction|i\.\s+introduction|introduction\b)",
            text,
            flags=re.IGNORECASE,
        )
        lead_end = min(intro_m.start(), 1500) if intro_m else 1500
        lead = text[:lead_end]

    real_emails = list(dict.fromkeys(e for e in _EMAIL_RE.findall(lead) if _is_real_email(e)))
    if real_emails:
        emails_str = ", ".join(real_emails[:3])
        issues.append(
            ComplianceIssue(
                issue_type="author_block_leak",
                category="anonymity",
                severity="error",
                target=emails_str,
                detail_ko=(
                    f"원고 서두(초록 이전 저자 영역)에서 실제 이메일 주소(`{emails_str}`)가 탐지되었습니다."
                ),
                detail_en=(
                    f"Author-identifying email address(es) (`{emails_str}`) detected in the manuscript header before the abstract."
                ),
            )
        )


def _audit_acknowledgments_and_grants(
    bundle: ManuscriptBundle,
    body_text: str,
    is_latex: bool,
    issues: list[ComplianceIssue],
) -> None:
    ack_spans: list[tuple[int, int]] = []
    ack_flagged = False

    if is_latex:
        ack_patterns = (
            re.compile(
                r"\\begin\{(ack|acks|acknowledgments?|acknowledgements?)\}(?P<body>.*?)\\end\{\1\}",
                flags=re.IGNORECASE | re.DOTALL,
            ),
            re.compile(
                r"\\(?:section|subsection|paragraph)\*?(?:\[[^\]]*\])?\{\s*"
                r"(?:Acknowledge?ments?(?:\s+(?:and|&|\\&)\s+[^{}]{1,80})?|"
                r"Funding(?:\s+(?:(?:and|&|\\&)\s+Acknowledge?ments?|Disclosure|Statement|Information|Sources?)[^{}]{0,40})?|"
                r"Disclosure\s+of\s+Funding[^{}]{0,40}|"
                r"감사의\s*글|사사)\.?\s*\}(?P<body>.*?)"
                r"(?=\\(?:section|subsection|bibliography|printbibliography|appendix|end\{document\})|"
                r"\\begin\{thebibliography\}|\Z)",
                flags=re.IGNORECASE | re.DOTALL,
            ),
        )
    else:
        ack_patterns = (
            re.compile(
                r"(?:^|\n)\s*(?:#{1,3}\s*)?(?:\d{1,2}\.?\s+|[IVX]{1,4}\.\s+)?"
                r"(?:Acknowledge?ments?(?:\s+(?:and|&)\s+[^\n]{1,80})?|"
                r"Funding(?:\s+(?:(?:and|&)\s+Acknowledge?ments?|Disclosure|Statement|Information|Sources?)[^\n]{0,40})?|"
                r"Disclosure\s+of\s+Funding[^\n]{0,40}|감사의\s*글|사사)\s*[:.]?\s*\n+(?P<body>.*?)"
                r"(?=\n\s*(?:#{1,3}\s+|(?:References|Bibliography|Works\s+Cited|Appendix|Ethics|Broader\s+Impact)\b|"
                r"(?:\d{1,2}\.?|[IVX]{1,4}\.)\s+[A-Z])|\Z)",
                flags=re.IGNORECASE | re.DOTALL,
            ),
            re.compile(
                r"(?:^|\n)\s*(?:\*\*|__)?(?:Acknowledge?ments?|감사의\s*글|사사)(?:\*\*|__)?\s*[.:]\s*(?:\*\*|__)?\s*"
                r"(?P<body>[^\n]+(?:\n(?!\s*(?:#{1,3}\s+|\n|(?:References|Bibliography|Appendix)\b))[^\n]+)*)",
                flags=re.IGNORECASE,
            ),
        )

    for pat in ack_patterns:
        for m in pat.finditer(body_text):
            raw_ack_body = m.group("body") or ""
            plain_ack = _strip_latex_formatting(raw_ack_body) if is_latex else re.sub(r"\s+", " ", raw_ack_body).strip()
            if len(plain_ack) < 3:
                continue
            if _is_ack_placeholder(plain_ack):
                continue
            ack_spans.append((m.start(), m.end()))
            if not ack_flagged:
                ack_flagged = True
                snippet = plain_ack[:90]
                snippet_en = _en_safe_snippet(snippet, "Korean acknowledgment section")
                issues.append(
                    ComplianceIssue(
                        issue_type="acknowledgment_or_grant_leak",
                        category="anonymity",
                        severity="error",
                        target="Acknowledgments",
                        detail_ko=(
                            f"익명화되지 않은 사사(Acknowledgments) 섹션이 포함되어 있습니다 (`{snippet}`)."
                        ),
                        detail_en=(
                            f"Non-anonymized Acknowledgments section detected ({snippet_en}). "
                            "Omit or anonymize acknowledgments for double-blind review."
                        ),
                    )
                )

    def _inside_ack(pos: int) -> bool:
        return any(s <= pos < e for s, e in ack_spans)

    # Collect and deduplicate overlapping / same-sentence grant disclosures
    grant_candidates: list[tuple[int, int, str]] = []
    for pat in _GRANT_PATTERNS:
        for m in pat.finditer(body_text):
            if _inside_ack(m.start()):
                continue
            snippet = re.sub(r"\s+", " ", m.group(0)).strip(" .,:;")[:90]
            if snippet:
                grant_candidates.append((m.start(), m.end(), snippet))

    grant_candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    accepted_spans: list[tuple[int, int]] = []
    accepted_sentences: set[str] = set()
    seen_norm: set[str] = set()

    for start, end, snippet in grant_candidates:
        if any(not (end <= s or start >= e) for s, e in accepted_spans):
            continue
        sent_raw, _ = _extract_containing_sentence(body_text, start, end)
        sent_key = re.sub(r"\s+", " ", sent_raw).strip().lower()
        norm_snip = snippet.lower()
        if norm_snip in seen_norm or (sent_key and sent_key in accepted_sentences):
            continue
        accepted_spans.append((start, end))
        if sent_key:
            accepted_sentences.add(sent_key)
        seen_norm.add(norm_snip)
        snippet_en = _en_safe_snippet(snippet, "Korean grant/funding disclosure")
        issues.append(
            ComplianceIssue(
                issue_type="acknowledgment_or_grant_leak",
                category="anonymity",
                severity="error",
                target=snippet,
                detail_ko=(
                    f"본문에 연구비·과제번호 지원 문구(`{snippet}`)가 노출되어 저자/기관이 식별될 수 있습니다."
                ),
                detail_en=(
                    f"Explicit grant/funding disclosure ({snippet_en}) detected in body text, "
                    "which may reveal author identity."
                ),
            )
        )
        if len(accepted_spans) >= 3:
            return


def _is_inside_inline_math(text: str, pos: int) -> bool:
    """Return True if `pos` lies inside an inline `$...$` span on its line."""
    line_start = text.rfind("\n", 0, pos) + 1
    line_end = text.find("\n", pos)
    if line_end == -1:
        line_end = len(text)
    in_math = False
    i = line_start
    while i < pos:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "$":
            if i + 1 < line_end and text[i + 1] == "$":
                i += 2
                continue
            in_math = not in_math
        i += 1
    if not in_math:
        return False
    # Confirm a closing unescaped `$` exists later on the same line
    j = pos
    while j < line_end:
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == "$":
            return True
        j += 1
    return False


def _audit_self_citation_phrasing(body_text: str, issues: list[ComplianceIssue]) -> None:
    seen: set[str] = set()
    for pat in _SELF_CITE_PATTERNS:
        for m in pat.finditer(body_text):
            matched_raw = m.group(0)
            # Guard bracketed citations against mathematical intervals/indexing (e.g., `\in [1, 2]` or inside `$...$`)
            if matched_raw.endswith("]"):
                b_idx = matched_raw.rfind("[")
                if b_idx != -1:
                    abs_b = m.start() + b_idx
                    before_b = body_text[max(0, abs_b - 24) : abs_b]
                    if _MATH_BEFORE_BRACKET_RE.search(before_b) or _is_inside_inline_math(body_text, abs_b):
                        continue
            snippet = re.sub(r"\s+", " ", matched_raw).strip()[:90]
            norm = snippet.lower()
            if norm in seen:
                continue
            seen.add(norm)
            snippet_en = _en_safe_snippet(snippet, "Korean self-citation phrasing")
            issues.append(
                ComplianceIssue(
                    issue_type="self_citation_phrasing",
                    category="anonymity",
                    severity="warning",
                    target=snippet,
                    detail_ko=(
                        f"선행연구를 1인칭으로 소유 표기한 자기인용 표현(`{snippet}`)이 검출되었습니다. "
                        "더블 블라인드 심사에서는 3인칭 객관 표현으로 서술하세요."
                    ),
                    detail_en=(
                        f"First-person self-citation phrasing ({snippet_en}) detected. "
                        "Refer to prior work in the third person for double-blind review."
                    ),
                )
            )
            if len(seen) >= 5:
                return


def _audit_crossrefs_and_bib(
    bundle: ManuscriptBundle,
    clean_tex: str,
    issues: list[ComplianceIssue],
) -> tuple[list[str], list[str], list[str], list[str], list[tuple[str, str]]]:
    undefined_cite_keys: list[str] = []
    uncited_bib_keys: list[str] = []
    broken_ref_labels: list[str] = []
    duplicate_labels: list[str] = []
    duplicate_bib_pairs: list[tuple[str, str]] = []

    # 1. Duplicate LaTeX labels
    for lbl in bundle.latex_duplicate_labels:
        if lbl not in duplicate_labels:
            duplicate_labels.append(lbl)
            lbl_en = _en_safe_snippet(lbl, "non-English label")
            issues.append(
                ComplianceIssue(
                    issue_type="duplicate_latex_label",
                    category="crossref",
                    severity="error",
                    target=lbl,
                    detail_ko=f"LaTeX 라벨 `\\label{{{lbl}}}`이 2회 이상 중복 정의되어 참조 번호가 충돌합니다.",
                    detail_en=f"LaTeX label `\\label{{{lbl_en}}}` is defined multiple times, causing cross-reference ambiguity.",
                )
            )

    # 2. Broken LaTeX refs (skip if \externaldocument is present in stripped LaTeX)
    if bundle.source_type == "latex" and "\\externaldocument" not in clean_tex:
        label_set = set(bundle.latex_labels)
        for ref in bundle.latex_refs:
            if ref not in label_set and ref not in broken_ref_labels:
                broken_ref_labels.append(ref)
                ref_en = _en_safe_snippet(ref, "non-English label")
                issues.append(
                    ComplianceIssue(
                        issue_type="broken_latex_ref",
                        category="crossref",
                        severity="error",
                        target=ref,
                        detail_ko=f"본문에서 참조한 `\\ref{{{ref}}}`에 대응하는 `\\label{{{ref}}}` 정의를 찾을 수 없습니다.",
                        detail_en=f"Referenced label `{ref_en}` has no matching `\\label{{{ref_en}}}` definition in the manuscript.",
                    )
                )

    # 3 & 4. Undefined citation keys & uncited bibliography entries (LaTeX)
    if bundle.source_type == "latex":
        bib_keys: list[str] = []
        seen_bk: set[str] = set()
        for entry in bundle.citations:
            if entry.source == "bibtex" and entry.key and entry.key not in seen_bk:
                seen_bk.add(entry.key)
                bib_keys.append(entry.key)
        for bm in re.finditer(r"\\bibitem\s*(?:\[[^\]]*\]\s*)?\{([^}]+)\}", clean_tex):
            k = bm.group(1).strip()
            if k and k not in seen_bk:
                seen_bk.add(k)
                bib_keys.append(k)

        if bib_keys:
            bib_key_set = set(bib_keys)
            cited_set: set[str] = set()
            for ck in bundle.latex_cite_keys:
                if ck == "*":
                    continue
                cited_set.add(ck)
                if ck not in bib_key_set and ck not in undefined_cite_keys:
                    undefined_cite_keys.append(ck)
                    ck_en = _en_safe_snippet(ck, "non-English citation key")
                    issues.append(
                        ComplianceIssue(
                            issue_type="undefined_citation_key",
                            category="crossref",
                            severity="error",
                            target=ck,
                            detail_ko=f"본문 인용 키 `\\cite{{{ck}}}`가 `.bib` 또는 `thebibliography`에 정의되어 있지 않습니다.",
                            detail_en=f"Citation key `{ck_en}` used in the body is undefined in `.bib` / `thebibliography`.",
                        )
                    )

            if not bundle.latex_has_nocite_star:
                uncited_bib_keys = [k for k in bib_keys if k not in cited_set]
                if 1 <= len(uncited_bib_keys) <= 5:
                    for uk in uncited_bib_keys:
                        uk_en = _en_safe_snippet(uk, "non-English bib key")
                        issues.append(
                            ComplianceIssue(
                                issue_type="uncited_bib_entry",
                                category="crossref",
                                severity="warning",
                                target=uk,
                                detail_ko=f"참고문헌 항목 `{uk}`이 본문에서 한 번도 인용되지 않았습니다.",
                                detail_en=f"Bibliography entry `{uk_en}` is never cited in the manuscript body.",
                            )
                        )
                elif len(uncited_bib_keys) > 5:
                    preview = ", ".join(uncited_bib_keys[:5])
                    preview_en = ", ".join(_en_safe_snippet(k, "entry") for k in uncited_bib_keys[:5])
                    issues.append(
                        ComplianceIssue(
                            issue_type="uncited_bib_entry",
                            category="crossref",
                            severity="warning",
                            target=f"{len(uncited_bib_keys)} entries",
                            detail_ko=(
                                f"총 {len(uncited_bib_keys)}개의 참고문헌 항목이 본문에서 인용되지 않았습니다 "
                                f"(예: {preview})."
                            ),
                            detail_en=(
                                f"{len(uncited_bib_keys)} bibliography entries are never cited in the body "
                                f"(e.g., {preview_en})."
                            ),
                        )
                    )

    # 5. Duplicate bibliography entries across bundle.citations
    entries: list[CitationEntry] = list(bundle.citations)
    n = len(entries)
    if n >= 2:
        norm_dois = [normalize_doi(e.doi) for e in entries]
        bare_arxivs = [
            re.sub(r"v\d+$", "", e.arxiv_id.strip().lower()) if e.arxiv_id else ""
            for e in entries
        ]
        norm_titles = [_normalize_title_for_compare(e.title) for e in entries]
        surnames_list = [_extract_surnames(e.authors) for e in entries]

        for i in range(n):
            for j in range(i + 1, n):
                ea, eb = entries[i], entries[j]
                id_a = ea.key.strip() or f"ref#{i + 1}"
                id_b = eb.key.strip() or f"ref#{j + 1}"
                if id_a == id_b:
                    id_b = f"{id_b}#{j + 1}"

                reason_ko = ""
                reason_en = ""
                if norm_dois[i] and norm_dois[i] == norm_dois[j]:
                    reason_ko = f"동일한 DOI(`{norm_dois[i]}`)"
                    reason_en = f"identical DOI (`{norm_dois[i]}`)"
                elif bare_arxivs[i] and bare_arxivs[i] == bare_arxivs[j]:
                    reason_ko = f"동일한 arXiv ID(`{bare_arxivs[i]}`)"
                    reason_en = f"identical arXiv ID (`{bare_arxivs[i]}`)"
                else:
                    words_a = norm_titles[i].split()
                    words_b = norm_titles[j].split()
                    if len(words_a) >= 3 and len(words_b) >= 3:
                        sim = compute_title_similarity(ea.title, eb.title)
                        if sim >= 0.94:
                            year_ok = (
                                ea.year is None
                                or eb.year is None
                                or abs(int(ea.year) - int(eb.year)) <= 1
                            )
                            sa, sb = surnames_list[i], surnames_list[j]
                            author_ok = (not sa) or (not sb) or (sa[0] == sb[0])
                            if year_ok and author_ok and not _are_distinct_numbered_parts(ea.title, eb.title):
                                reason_ko = f"동일·유사 제목(유사도 {sim:.2f})"
                                reason_en = f"near-identical title (similarity {sim:.2f})"

                if reason_ko:
                    duplicate_bib_pairs.append((id_a, id_b))
                    id_a_en = _en_safe_snippet(id_a, f"ref#{i + 1}")
                    id_b_en = _en_safe_snippet(id_b, f"ref#{j + 1}")
                    issues.append(
                        ComplianceIssue(
                            issue_type="duplicate_bib_entry",
                            category="crossref",
                            severity="warning",
                            target=f"{id_a} / {id_b}",
                            detail_ko=f"중복 참고문헌 의심: `{id_a}`와 `{id_b}`가 {reason_ko}를 공유합니다.",
                            detail_en=f"Possible duplicate bibliography entries: `{id_a_en}` and `{id_b_en}` share {reason_en}.",
                        )
                    )

    return (
        undefined_cite_keys,
        uncited_bib_keys,
        broken_ref_labels,
        duplicate_labels,
        duplicate_bib_pairs,
    )


def audit_manuscript_compliance(
    bundle: ManuscriptBundle,
    *,
    double_blind: bool = True,
) -> ComplianceAuditReport:
    """Run deterministic double-blind anonymity and LaTeX/BibTeX cross-reference integrity checks."""
    is_latex = bundle.source_type == "latex" and bool(bundle.latex_source)
    clean_tex = _strip_latex_ignored_blocks(bundle.latex_source) if is_latex else ""

    issues: list[ComplianceIssue] = []

    if double_blind:
        if bundle.source_type in ("pdf", "arxiv"):
            _audit_pdf_metadata(bundle, issues)

        if is_latex:
            body_tex = _latex_body_excluding_refs(clean_tex)
            body_for_urls = _unwrap_latex_urls(body_tex)
            body_for_prose = body_tex
            body_for_acks = _latex_text_excluding_thebibliography(clean_tex)
        else:
            body_plain = _plain_text_excluding_references(bundle.full_text or "")
            body_for_urls = body_plain
            body_for_prose = body_plain
            body_for_acks = body_plain

        _audit_non_anonymous_urls(bundle, body_for_urls, is_latex=is_latex, issues=issues)
        _audit_author_block(bundle, issues)
        _audit_acknowledgments_and_grants(bundle, body_for_acks, is_latex=is_latex, issues=issues)
        _audit_self_citation_phrasing(body_for_prose, issues)

    (
        undefined_cite_keys,
        uncited_bib_keys,
        broken_ref_labels,
        duplicate_labels,
        duplicate_bib_pairs,
    ) = _audit_crossrefs_and_bib(bundle, clean_tex, issues)

    anonymity_count = sum(1 for iss in issues if iss.category == "anonymity")
    crossref_count = sum(1 for iss in issues if iss.category == "crossref")

    warnings_ko: list[str] = []
    warnings_en: list[str] = []
    if anonymity_count > 0:
        err_anon = sum(1 for iss in issues if iss.category == "anonymity" and iss.severity == "error")
        warnings_ko.append(
            f"더블 블라인드 익명성 경고: 총 {anonymity_count}건(심각 오류 {err_anon}건)의 익명성 위반 요소가 탐지되었습니다."
        )
        warnings_en.append(
            f"Double-Blind Anonymity Warning: {anonymity_count} potential anonymity issue(s) detected ({err_anon} error(s))."
        )
    if crossref_count > 0:
        err_xref = sum(1 for iss in issues if iss.category == "crossref" and iss.severity == "error")
        warnings_ko.append(
            f"교차참조·참고문헌 무결성 경고: 총 {crossref_count}건(심각 오류 {err_xref}건)의 라벨·인용·중복 문헌 문제가 탐지되었습니다."
        )
        warnings_en.append(
            f"Cross-Reference & Bibliography Warning: {crossref_count} integrity issue(s) detected ({err_xref} error(s))."
        )

    return ComplianceAuditReport(
        double_blind_checked=double_blind,
        issue_count=len(issues),
        anonymity_issue_count=anonymity_count,
        crossref_issue_count=crossref_count,
        undefined_cite_keys=undefined_cite_keys,
        uncited_bib_keys=uncited_bib_keys,
        broken_ref_labels=broken_ref_labels,
        duplicate_labels=duplicate_labels,
        duplicate_bib_pairs=duplicate_bib_pairs,
        issues=issues,
        warnings=warnings_ko,
        warnings_en=warnings_en,
    )
