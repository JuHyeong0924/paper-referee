"""Deterministic manuscript table parser and statistical consistency auditor."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Sequence

from .compliance import (
    _latex_body_excluding_refs,
    _plain_text_excluding_references,
    _strip_latex_ignored_blocks,
)
from .models import (
    ManuscriptBundle,
    TableAuditIssue,
    TableAuditReport,
    TableAuditSummary,
)

# ---------------------------------------------------------------------------
# Direction Inference, Summary Row, Dispersion & Significance Patterns
# ---------------------------------------------------------------------------

_EXPLICIT_UP_RE = re.compile(
    r"(?:↑|\\uparrow\b|\\Uparrow\b|\(\s*\+\s*\)|\bhigher\s+is\s+better\b|\blarger\s+is\s+better\b)",
    flags=re.IGNORECASE,
)
_EXPLICIT_DOWN_RE = re.compile(
    r"(?:↓|\\downarrow\b|\\Downarrow\b|\(\s*-\s*\)|\blower\s+is\s+better\b|\bsmaller\s+is\s+better\b)",
    flags=re.IGNORECASE,
)

_METRIC_UP_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    r"acc|accuracy|prec|precision|rec|recall|f1|f1[\-\s]?score|auc|auroc|auprc|"
    r"ap|map|iou|miou|dice|psnr|ssim|bleu|rouge|meteor|cider|r2|r\^2|r²|"
    r"ndcg|mrr|hit|hits?@(?:k|\d+)|pass@(?:k|\d+)|reward|return|throughput|speedup|success\s+rate"
    r")(?![a-z])",
    flags=re.IGNORECASE,
)
_METRIC_DOWN_ICASE_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    r"loss|err|error|mae|mse|rmse|mape|smape|nll|ppl|perplexity|"
    r"fid|lpips|gap|regret|latency|runtime|time|cost|params|flops"
    r")(?![a-z])",
    flags=re.IGNORECASE,
)
_METRIC_DOWN_CASE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:PER|CER|WER)(?![A-Za-z])"
)

_ID_HEADER_RE = re.compile(
    r"^(?:methods?|models?|approach(?:es)?|algorithms?|systems?|baselines?|datasets?|benchmarks?|"
    r"tasks?|settings?|configs?|variants?|backbones?|architectures?|years?|seeds?|layers?|"
    r"epochs?|dims?|steps?|ids?|runs?|trials?|folds?|heads?|blocks?|samples?|names?|#)$",
    flags=re.IGNORECASE,
)
_DISPERSION_HEADER_RE = re.compile(
    r"(?<![a-z])(?:std\.?\s*err(?:or)?|std\.?\s*dev\.?|standard\s+error|standard\s+deviation|"
    r"std\.?|sd|se|ci|iqr|var|variance|err\s*bar)(?![a-z])",
    flags=re.IGNORECASE,
)
_SUMMARY_ROW_RE = re.compile(
    r"(?:^|\b)(?:delta|gain|improv(?:ement)?|diff(?:erence)?|p[\-\s]?val(?:ue)?|"
    r"std(?:\.?|dev)?|average|avg\.?|mean|median|overall|total|oracle|upper\s+bound|lower\s+bound)(?:\b|$)|[Δ∆]",
    flags=re.IGNORECASE,
)
_STOCHASTIC_MANUSCRIPT_RE = re.compile(
    r"\b(?:seeds?|random|stochastic|std|standard\s+deviation|variance|confidence\s+interval|"
    r"epochs?|train(?:ing|ed)?|sgd|adamw?|monte\s+carlo)\b|시드|표준편차|신뢰구간",
    flags=re.IGNORECASE,
)
_DETERMINISTIC_CAPTION_RE = re.compile(
    r"\b(?:deterministic|exact|single[\-\s]?run|closed[\-\s]?form|analytical)\b",
    flags=re.IGNORECASE,
)

_RANK_TEST_RE = re.compile(
    r"(?:wilcoxon(?:\s+signed[\-\s]?rank)?|sign\s+test|부호[\s]?순위(?:\s*검정)?|부호\s*검정)",
    flags=re.IGNORECASE,
)
_SMALL_N_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b([2-7])[\s~]+(?:(?:random|independent|different)[\s~]+)?(?:seeds?|runs?|trials?|folds?|replicates?|repeats?|repetitions?)\b",
        flags=re.IGNORECASE,
    ),
    re.compile(r"\b([2-7])[\-\s~]?(?:fold|seed|run|trial)s?\b", flags=re.IGNORECASE),
    re.compile(r"\b(?:n|N)\s*=\s*([2-7])\b"),
    re.compile(r"([2-7])\s*(?:개|회|번)?\s*(?:의\s*)?(?:랜덤\s*)?(?:시드|실행|시행|폴드|반복)"),
)
_WORD_N_RE = re.compile(
    r"\b(two|three|four|five|six|seven)[\s~]+(?:(?:random|independent|different)[\s~]+)?(?:seeds?|runs?|trials?|folds?)\b",
    flags=re.IGNORECASE,
)
_WORD_TO_INT: dict[str, int] = {
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
}
_LARGE_PAIRED_UNIT_RE = re.compile(
    r"(?:\b(?:[89]|[1-9]\d+)[\s~]+(?:(?:random|independent|different|paired)[\s~]+)?"
    r"(?:datasets?|benchmarks?|tasks?|subjects?|patients?|samples?|pairs?|instances?|cities?|"
    r"seeds?|runs?|trials?|folds?|replicates?|repeats?|repetitions?)\b|"
    r"\b(?:[89]|[1-9]\d+)[\-\s~]?(?:fold|seed|run|trial)s?\b|"
    r"\b(?:n|N)\s*=\s*(?:[89]|[1-9]\d+)\b)",
    flags=re.IGNORECASE,
)
_OTHER_STAT_TEST_RE = re.compile(
    r"\b(?:t[\-\s]?tests?|paired[\-\s]?t|welch|student|anova|mann[\-\s]?whitney|"
    r"kruskal|chi[\-\s]?square|fisher|permutation\s+test|bootstrap|z[\-\s]?test|f[\-\s]?test)\b",
    flags=re.IGNORECASE,
)
_ONE_SIDED_RE = re.compile(r"(?:\bone[\-\s]?(?:sided|tailed)\b|단측)", flags=re.IGNORECASE)
_PVAL_CLAIM_RE = re.compile(
    r"\$?\bp\$?(?:[\-\s~]?value)?[\s~$]*(<=|≤|\\leqslant\b|\\leq\b|\\le\b|<|\\lt\b|=)[\s~$]*(0?\.\d+(?:e-?\d+)?|\d+(?:\.\d+)?e-\d+)",
    flags=re.IGNORECASE,
)
_VERBAL_SIG_RE = re.compile(
    r"(?:statistically\s+significant|significant(?:ly)?\s+(?:better|higher|lower|improv|outperform|gain|differ)|통계적으로\s*유의|유의미한)",
    flags=re.IGNORECASE,
)
_NEGATED_SIG_RE = re.compile(
    r"(?:\b(?:not|no|never|non[\-\s]?|in)\s*(?:statistically\s+)?significant|"
    r"\b(?:cannot|can\s+not|can't|could\s+not|couldn't|does\s+not|doesn't|did\s+not|didn't|"
    r"do\s+not|don't|fails?\s+to|failed\s+to|unable\s+to|impossible\s+to|never)\s+"
    r"(?:achieve|reach|yield|obtain|attain|give|produce|show|confirm|establish|be\s+(?:statistically\s+)?significant)|"
    r"유의하지\s*않|유의미하지\s*않|달성할\s*수\s*없)",
    flags=re.IGNORECASE,
)
_RANK_CLAUSE_SPLIT_RE = re.compile(
    r"(?:;\s*(?:whereas|while|however|but)?\s*|,\s*(?:whereas|while|but|however|although|though)\b|\b(?:whereas|while)\b)",
    flags=re.IGNORECASE,
)

_BOLD_CELL_RE = re.compile(
    r"(?:\\(?:textbf|mathbf|bm|boldsymbol)\s*\{|\\bfseries\b|\\bf(?![a-zA-Z])|"
    r"\*\*\*[^*]+\*\*\*|\*\*[^*]+\*\*|___[^_]+___|__[^_]+__|<(?:b|strong)\b)",
    flags=re.IGNORECASE,
)
_UNDERLINE_CELL_RE = re.compile(
    r"(?:\\(?:underline|ul|uline)\s*\{|<(?:u|ins)\b)",
    flags=re.IGNORECASE,
)
_NON_NUMERIC_TOKENS: frozenset[str] = frozenset(
    {"", "-", "--", "---", "—", "–", "n/a", "na", "nan", "null", "none", "tbd", "oom", "tle", "✓", "✗", "x"}
)

_UNIT_SPEC: dict[str, tuple[str, float]] = {
    "ns": ("time", 1e-9),
    "us": ("time", 1e-6),
    "µs": ("time", 1e-6),
    "μs": ("time", 1e-6),
    "ms": ("time", 1e-3),
    "s": ("time", 1.0),
    "sec": ("time", 1.0),
    "secs": ("time", 1.0),
    "min": ("time", 60.0),
    "mins": ("time", 60.0),
    "h": ("time", 3600.0),
    "hr": ("time", 3600.0),
    "hrs": ("time", 3600.0),
    "kb": ("bytes", 1e3),
    "kib": ("bytes", 1024.0),
    "mb": ("bytes", 1e6),
    "mib": ("bytes", 1024.0 ** 2),
    "gb": ("bytes", 1e9),
    "gib": ("bytes", 1024.0 ** 3),
    "tb": ("bytes", 1e12),
    "tib": ("bytes", 1024.0 ** 4),
    "mm": ("length", 1e-3),
    "cm": ("length", 1e-2),
    "km": ("length", 1e3),
    "k": ("count", 1e3),
    "g": ("count", 1e9),
    "b": ("count", 1e9),
    "t": ("count", 1e12),
    "x": ("ratio", 1.0),
    "×": ("ratio", 1.0),
}
_UNIT_PAT = r"(?:kib|mib|gib|tib|secs|mins|hrs|sec|min|ms|ns|us|µs|μs|hr|kb|mb|gb|tb|mm|cm|km|k|m|g|b|t|s|h|x|×)"
_SCI_NUM_PAT = r"[+-]?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+-]?\d+)?"
_POS_SCI_NUM_PAT = r"\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+-]?\d+)?"
_HAS_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
_SIUNITX_UNIT_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\\milli\s*\\second(?![A-Za-z])"), "ms"),
    (re.compile(r"\\micro\s*\\second(?![A-Za-z])"), "us"),
    (re.compile(r"\\nano\s*\\second(?![A-Za-z])"), "ns"),
    (re.compile(r"\\second(?![A-Za-z])"), "s"),
    (re.compile(r"\\minute(?![A-Za-z])"), "min"),
    (re.compile(r"\\hour(?![A-Za-z])"), "hr"),
    (re.compile(r"\\kilo\s*\\met(?:er|re)(?![A-Za-z])"), "km"),
    (re.compile(r"\\centi\s*\\met(?:er|re)(?![A-Za-z])"), "cm"),
    (re.compile(r"\\milli\s*\\met(?:er|re)(?![A-Za-z])"), "mm"),
    (re.compile(r"\\met(?:er|re)(?![A-Za-z])"), "m"),
    (re.compile(r"\\kibi\s*\\byte(?![A-Za-z])"), "kib"),
    (re.compile(r"\\mebi\s*\\byte(?![A-Za-z])"), "mib"),
    (re.compile(r"\\gibi\s*\\byte(?![A-Za-z])"), "gib"),
    (re.compile(r"\\tebi\s*\\byte(?![A-Za-z])"), "tib"),
    (re.compile(r"\\kilo\s*\\byte(?![A-Za-z])"), "kb"),
    (re.compile(r"\\mega\s*\\byte(?![A-Za-z])"), "mb"),
    (re.compile(r"\\giga\s*\\byte(?![A-Za-z])"), "gb"),
    (re.compile(r"\\tera\s*\\byte(?![A-Za-z])"), "tb"),
    (re.compile(r"\\percent(?![A-Za-z])"), "%"),
    (re.compile(r"\\ns(?![A-Za-z])"), "ns"),
    (re.compile(r"\\us(?![A-Za-z])"), "us"),
    (re.compile(r"\\ms(?![A-Za-z])"), "ms"),
    (re.compile(r"\\s(?![A-Za-z])"), "s"),
    (re.compile(r"\\min(?![A-Za-z])"), "min"),
    (re.compile(r"\\km(?![A-Za-z])"), "km"),
    (re.compile(r"\\cm(?![A-Za-z])"), "cm"),
    (re.compile(r"\\mm(?![A-Za-z])"), "mm"),
    (re.compile(r"\\m(?![A-Za-z])"), "m"),
    (re.compile(r"\\KiB(?![A-Za-z])"), "kib"),
    (re.compile(r"\\MiB(?![A-Za-z])"), "mib"),
    (re.compile(r"\\GiB(?![A-Za-z])"), "gib"),
    (re.compile(r"\\TiB(?![A-Za-z])"), "tib"),
    (re.compile(r"\\kB(?![A-Za-z])"), "kb"),
    (re.compile(r"\\MB(?![A-Za-z])"), "mb"),
    (re.compile(r"\\GB(?![A-Za-z])"), "gb"),
    (re.compile(r"\\TB(?![A-Za-z])"), "tb"),
)
_SCI_NOTATION_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:\\times|\\cdot|×)\s*10\s*\^\s*(?:\{\s*([+-−–]?\d+)\s*\}|([+-−–]?\d+))"
)
_NESTED_ENV_BEGIN_RE = re.compile(
    r"\\begin\{\s*(?:tabular\*?|tabularx|array|aligned|gathered|cases|[pbBvV]?matrix|smallmatrix)\s*\}"
)
_NESTED_ENV_END_RE = re.compile(
    r"\\end\{\s*(?:tabular\*?|tabularx|array|aligned|gathered|cases|[pbBvV]?matrix|smallmatrix)\s*\}"
)
_NESTED_TABULAR_OPEN_RE = re.compile(r"\\begin\{\s*(tabular\*?|tabularx|array)\s*\}")
_NESTED_TABULAR_CLOSE_RE = re.compile(r"\\end\{\s*(?:tabular\*?|tabularx|array)\s*\}")

_TEXT_PCT_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+\.\d+)\s*(?:\\?%)")
_TEXT_PCT_AFTER_EXCLUDE_RE = re.compile(
    r"^\s*(?:ci\b|confidence\s+interval|신뢰구간|dropout\b|train(?:ing)?\b|val(?:idation)?\b|test\s+split\b|split\b|subset\b)",
    flags=re.IGNORECASE,
)
_TEXT_PCT_BEFORE_EXCLUDE_RE = re.compile(
    r"(?:(?:dropout|train(?:ing)?(?:\s+split)?|val(?:idation)?(?:\s+split)?|test\s+split|split|subset)"
    r"(?:\s+(?:rate|ratio|probability|prob))?(?:\s*(?:of|=|:))?\s*|"
    r"\bp\s*(?:<|<=|≤|\\leq?|\\le|=)\s*|\balpha\s*=\s*)$",
    flags=re.IGNORECASE,
)
_LATEX_REF_RE = re.compile(r"\\(?:ref|autoref|cref|Cref)\{([^}]+)\}")
_PLAIN_TABLE_REF_RE = re.compile(r"(?:\b(?:Tables?|Tab\.?)\s*~?\s*(\d+)\b|표\s*(\d+))", flags=re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(
    r"(?<![A-Z])(?<!\bTab)(?<!\bFig)(?<!\bEq)(?<!\bSec)(?<!\bNo)(?<!\bvs)(?<!\bal)(?<!\be\.g)(?<!\bi\.e)[.!?](?:\s+|\n+|$)"
)


# ---------------------------------------------------------------------------
# Internal Parsed Table Representations
# ---------------------------------------------------------------------------

@dataclass
class _ParsedCell:
    raw: str
    text: str
    is_bold: bool = False
    is_underlined: bool = False
    val: float | None = None
    raw_val: float | None = None
    decimals: int = 0
    unit_family: str = "none"
    unit_scale: float = 1.0
    display_val: str = ""
    has_pm_disp: bool = False
    has_paren_disp: bool = False
    has_percent: bool = False

    @property
    def is_numeric(self) -> bool:
        return self.val is not None


@dataclass
class _ParsedRow:
    cells: list[_ParsedCell]
    block_id: int = 0
    is_summary: bool = False
    row_label: str = ""


@dataclass
class _ParsedTable:
    table_id: str
    table_number: int
    caption: str = ""
    raw_caption: str = ""
    headers: list[str] = field(default_factory=list)
    rows: list[_ParsedRow] = field(default_factory=list)
    col_count: int = 0
    label: str = ""


# ---------------------------------------------------------------------------
# Low-Level Brace & Markup Helpers
# ---------------------------------------------------------------------------

def _en_safe_label(value: str, fallback: str) -> str:
    """Return `value` if non-empty and Hangul-free, otherwise `fallback`."""
    cleaned = (value or "").strip()
    if not cleaned or _HAS_HANGUL_RE.search(cleaned):
        return fallback
    return cleaned


def _parse_decimal_precision(num_str: str) -> int:
    """Return effective decimal places `d` so half-ULP is `0.5 * 10**(-d)` (exact for sci-notation)."""
    low = num_str.lower()
    if "e" in low:
        mant, exp_str = low.split("e", 1)
        mant_dec = len(mant.split(".")[1]) if "." in mant else 0
        try:
            exp_val = int(exp_str)
        except ValueError:
            exp_val = 0
        return max(-200, min(200, mant_dec - exp_val))
    if "." in low:
        return len(low.split(".")[1])
    return 0


def _strip_nested_tabular_wrappers(text: str) -> str:
    """Remove nested `\\begin{tabular...}[pos]{width}{colspec}` and `\\end{tabular...}` tags from a cell."""
    if "\\begin{" not in text:
        return text
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _NESTED_TABULAR_OPEN_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos : m.start()])
        env_name = m.group(1)
        cur = m.end()
        _, cur = _read_optional_bracket(text, cur)
        if env_name in ("tabular*", "tabularx"):
            g_w = _read_brace_group(text, cur)
            if g_w:
                _, cur = g_w
            _, cur = _read_optional_bracket(text, cur)
        g_spec = _read_brace_group(text, cur)
        if g_spec:
            _, cur = g_spec
        out.append(" ")
        pos = cur
    res = "".join(out)
    return _NESTED_TABULAR_CLOSE_RE.sub(" ", res)


def _strip_latex_command_calls(text: str, commands: tuple[str, ...]) -> str:
    """Strip balanced `\\cmd*?[opt]{arg}` calls (e.g., `\\caption` and `\\label` inside `longtable`)."""
    pat = re.compile(rf"\\(?:{'|'.join(commands)})(?![a-zA-Z])\*?")
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        m = pat.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos : m.start()])
        cur = m.end()
        _, cur = _read_optional_bracket(text, cur)
        grp = _read_brace_group(text, cur)
        if grp is not None:
            _, cur = grp
        out.append(" ")
        pos = cur
    return "".join(out)


def _is_escaped(text: str, idx: int) -> bool:
    bs = 0
    j = idx - 1
    while j >= 0 and text[j] == "\\":
        bs += 1
        j -= 1
    return (bs % 2) == 1


def _read_brace_group(text: str, pos: int) -> tuple[str, int] | None:
    """Read a balanced `{...}` group starting at or after whitespace from `pos`."""
    n = len(text)
    while pos < n and text[pos] in " \t\r\n":
        pos += 1
    if pos >= n or text[pos] != "{":
        return None
    start = pos + 1
    depth = 1
    i = start
    while i < n and depth > 0:
        ch = text[i]
        if ch == "{" and not _is_escaped(text, i):
            depth += 1
        elif ch == "}" and not _is_escaped(text, i):
            depth -= 1
        i += 1
    if depth != 0:
        return None
    return text[start : i - 1], i


def _read_optional_bracket(text: str, pos: int) -> tuple[str, int]:
    """Consume an optional `[...]` argument starting at `pos` (after whitespace)."""
    n = len(text)
    saved = pos
    while pos < n and text[pos] in " \t\r\n":
        pos += 1
    if pos >= n or text[pos] != "[":
        return "", saved
    start = pos + 1
    brace_depth = 0
    i = start
    while i < n:
        ch = text[i]
        if ch == "{" and not _is_escaped(text, i):
            brace_depth += 1
        elif ch == "}" and not _is_escaped(text, i):
            brace_depth = max(0, brace_depth - 1)
        elif ch == "]" and brace_depth == 0 and not _is_escaped(text, i):
            return text[start:i], i + 1
        i += 1
    return "", saved


def _extract_command_arg(text: str, command: str) -> str:
    """Extract the braced argument of a LaTeX command like `\\caption[short]{full}`."""
    m = re.search(rf"\\{command}\*?", text)
    if not m:
        return ""
    pos = m.end()
    _, pos = _read_optional_bracket(text, pos)
    grp = _read_brace_group(text, pos)
    return grp[0].strip() if grp else ""


def _unwrap_latex_multirow(cell: str) -> str:
    """Unwrap `\\multirow[pos]{rows}{width}[vmove]{content}` to `content`."""
    out = cell
    for _ in range(4):
        m = re.search(r"\\multirow\*?", out)
        if not m:
            break
        pos = m.end()
        _, pos = _read_optional_bracket(out, pos)
        g_rows = _read_brace_group(out, pos)
        if not g_rows:
            break
        _, pos = g_rows
        g_width = _read_brace_group(out, pos)
        if not g_width:
            break
        _, pos = g_width
        _, pos = _read_optional_bracket(out, pos)
        g_content = _read_brace_group(out, pos)
        if not g_content:
            break
        content, end_pos = g_content
        out = out[: m.start()] + content + out[end_pos:]
    return out


def _extract_latex_multicolumn(cell: str) -> tuple[int, str] | None:
    """If cell is `\\multicolumn{K}{align}{content}`, return `(K, content)`."""
    stripped = cell.strip()
    m = re.match(r"^\\multicolumn\b", stripped)
    if not m:
        return None
    pos = m.end()
    g_span = _read_brace_group(stripped, pos)
    if not g_span:
        return None
    span_str, pos = g_span
    g_align = _read_brace_group(stripped, pos)
    if not g_align:
        return None
    _, pos = g_align
    g_content = _read_brace_group(stripped, pos)
    if not g_content:
        return None
    content, _ = g_content
    try:
        span_k = int(span_str.strip())
    except ValueError:
        return None
    if span_k < 1 or span_k > 64:
        return None
    return span_k, content


def _strip_cell_markup(raw: str) -> str:
    """Clean LaTeX/Markdown/HTML formatting macros from a cell while preserving numbers, units, and ±/%."""
    s = _strip_nested_tabular_wrappers(raw.strip())
    # Normalize subscripted dispersion like 85.4_{\pm 0.2} or 85.4$_{\pm 0.2}$
    s = re.sub(r"\$?\s*_\{\s*(?:\\pm|±|\+-)\s*([^{}]+)\}\s*\$?", r" ± \1", s)
    s = re.sub(r"\\pm\b", " ± ", s)
    s = s.replace(r"\%", "%")

    # Preserve R^{2} metric header before stripping superscript annotation groups
    s = re.sub(r"(?<![A-Za-z])([Rr])\s*\^\s*\{\s*2\s*\}", r"\1²", s)

    # Strip color/phantom/spacing commands
    s = re.sub(r"\\(?:cellcolor|rowcolor|color|arrayrulecolor)(?:\[[^\]]*\])?\{[^{}]*\}", " ", s)
    s = re.sub(r"\\(?:phantom|hphantom|vphantom|hspace|vspace)\*?\{[^{}]*\}", " ", s)

    # Convert sci-notation, strip annotation superscripts, and unwrap nested LaTeX macros inside-out
    for _ in range(10):
        prev = s
        # Convert LaTeX/Unicode scientific notation BEFORE stripping \times or braces
        s = _SCI_NOTATION_RE.sub(
            lambda m: f"{m.group(1)}e{(m.group(2) or m.group(3)).replace('−', '-').replace('–', '-')}",
            s,
        )
        # Strip superscript annotation groups BEFORE stripping bare \dagger/\ast (protecting 10^{exp} until converted)
        s = re.sub(r"\\textsuperscript\*?\{[^{}]*\}", "", s)
        s = re.sub(r"(?<!10)\^\s*\{[^{}]*\}", "", s)
        s = re.sub(r"\^\s*\{\s*(?![+-−–]?\d+\s*\})[^{}]*\}", "", s)
        s = re.sub(r"\\resizebox\{[^{}]*\}\{[^{}]*\}\{([^{}]*)\}", r"\1", s)
        s = re.sub(r"\\(?:textcolor|colorbox)(?:\[[^\]]*\])?\{[^{}]*\}\{([^{}]*)\}", r"\1", s)
        s = re.sub(r"\\scalebox\{[^{}]*\}(?:\[[^\]]*\])?\{([^{}]*)\}", r"\1", s)
        s = re.sub(r"\\(?:SI|qty)(?:\[[^\]]*\])?\{([^{}]*)\}\{([^{}]*)\}", r"\1 \2", s)
        s = re.sub(
            r"\\(?:textbf|mathbf|bm|boldsymbol|underline|ul|uline|textit|emph|text|mathrm|mathit|mathsf|texttt|num|si|unit|makecell|shortstack|mbox|hbox)(?:\[[^\]]*\])?\{([^{}]*)\}",
            r"\1",
            s,
        )
        if s == prev:
            break

    # Strip remaining superscript annotation groups and unbraced superscripts BEFORE bare \dagger/\ast
    s = re.sub(r"\^\s*\{[^{}]*\}", "", s)
    s = re.sub(r"\^\s*(?:\\(?:dagger|ddagger|dag|ddag|ast|star)\b|[*†‡§#]+)", "", s)

    # Strip HTML tags and Markdown bold/italic wrappers (including ***...***, *...*, _..._)
    s = re.sub(r"</?(?:b|strong|u|ins|em|i|sup|sub|span)(?:\s+[^>]*)?>", "", s, flags=re.IGNORECASE)
    for _ in range(4):
        prev = s
        s = re.sub(r"\*\*\*([^*]+)\*\*\*", r"\1", s)
        s = re.sub(r"___([^_]+)___", r"\1", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
        s = re.sub(r"__([^_]+)__", r"\1", s)
        s = re.sub(r"(?<!\*)\*([^*]+?)\*(?!\*)", r"\1", s)
        s = re.sub(r"(?<![A-Za-z0-9])_([^_]+)_(?![A-Za-z0-9])", r"\1", s)
        if s == prev:
            break

    # Translate siunitx unit macros BEFORE stripping unknown LaTeX commands
    for pat_u, repl_u in _SIUNITX_UNIT_SUBS:
        s = pat_u.sub(repl_u, s)

    # Remove remaining LaTeX switches/commands (preserving arrows if needed by header callers)
    s = re.sub(r"\\uparrow\b|\\Uparrow\b", "↑", s)
    s = re.sub(r"\\downarrow\b|\\Downarrow\b", "↓", s)
    s = re.sub(r"\\(?:bf(?![a-zA-Z])|bfseries\b|it\b|itshape\b|rm\b|sc\b|sf\b|tt\b|centering\b|hfill\b|scriptsize\b|footnotesize\b|small\b|tiny\b|normalsize\b|large\b)", " ", s)
    s = re.sub(r"\\(?:ast|dagger|ddagger|dag|ddag|star)\b", "", s)
    s = re.sub(r"\\[,;! ]|~", " ", s)
    s = s.replace("\\\\", " ")
    s = re.sub(r"\\[a-zA-Z]+\*?", " ", s)
    s = s.replace("$", "").replace("{", "").replace("}", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _resolve_unit(raw_unit: str) -> tuple[str, float, str]:
    tok = (raw_unit or "").strip()
    if not tok:
        return "none", 1.0, ""
    if tok == "M":
        return "count", 1e6, tok
    if tok == "m":
        return "length", 1.0, tok
    spec = _UNIT_SPEC.get(tok.lower())
    if spec is None:
        return "none", 1.0, ""
    return spec[0], spec[1], tok


def _parse_cell(raw: str) -> _ParsedCell:
    """Detect styling flags before macro stripping, then parse scaled value, unit family, decimals, and dispersion."""
    is_bold = bool(_BOLD_CELL_RE.search(raw))
    is_underlined = bool(_UNDERLINE_CELL_RE.search(raw))
    cleaned = _strip_cell_markup(raw)
    low = cleaned.lower().strip()

    if low in _NON_NUMERIC_TOKENS:
        return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)

    # Reject multi-part non-comparable ratios/ranges/dimensions like "10/20", "256x256", "2020-2024"
    if re.search(r"\d\s*/\s*\d|\d\s*[x×]\s*\d|\b\d{4}\s*[-–—]\s*\d{4}\b", cleaned):
        return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)

    # Normalize Unicode minus signs to ASCII '-'
    num_text = cleaned.replace("−", "-").replace("–", "-")
    # Strip trailing significance markers (*, **, †, ‡, §, #)
    num_text = re.sub(r"[\*†‡§#]+\s*$", "", num_text).strip()

    # Pattern 1: mean ± std  (e.g., "85.4 ± 0.2", "450 ± 12 ms", "85.4% ± 0.2%")
    m_pm = re.fullmatch(
        rf"({_SCI_NUM_PAT})\s*(%?)\s*(?:({_UNIT_PAT})\s*)?(?:±|\+-|\+/-)\s*"
        rf"({_POS_SCI_NUM_PAT})\s*(%?)(?:\s*({_UNIT_PAT}))?",
        num_text,
        flags=re.IGNORECASE,
    )
    if m_pm:
        mean_str = m_pm.group(1).replace(",", "")
        try:
            raw_val = float(mean_str)
        except ValueError:
            return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)
        if not math.isfinite(raw_val):
            return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)
        decimals = _parse_decimal_precision(mean_str)
        has_pct = bool(m_pm.group(2) or m_pm.group(5))
        unit_tok = m_pm.group(3) or m_pm.group(6) or ""
        unit_family, unit_scale, unit_label = _resolve_unit(unit_tok)
        disp_str = f"{raw_val:g} {unit_label}".strip() if unit_label else f"{raw_val:g}"
        return _ParsedCell(
            raw=raw,
            text=cleaned,
            is_bold=is_bold,
            is_underlined=is_underlined,
            val=raw_val * unit_scale,
            raw_val=raw_val,
            decimals=decimals,
            unit_family=unit_family,
            unit_scale=unit_scale,
            display_val=disp_str,
            has_pm_disp=True,
            has_percent=has_pct,
        )

    # Pattern 1b: parenthesized ± dispersion  (e.g., "85.4 (± 0.2)", "85.4 (±0.2%)", "450 (± 12) ms")
    m_paren_pm = re.fullmatch(
        rf"({_SCI_NUM_PAT})\s*(%?)\s*(?:({_UNIT_PAT})\s*)?"
        rf"\(\s*(?:±|\+-|\+/-)\s*({_POS_SCI_NUM_PAT})\s*(%?)(?:\s*({_UNIT_PAT}))?\s*\)(?:\s*({_UNIT_PAT}))?",
        num_text,
        flags=re.IGNORECASE,
    )
    if m_paren_pm:
        mean_str = m_paren_pm.group(1).replace(",", "")
        try:
            raw_val = float(mean_str)
        except ValueError:
            return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)
        if not math.isfinite(raw_val):
            return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)
        decimals = _parse_decimal_precision(mean_str)
        has_pct = bool(m_paren_pm.group(2) or m_paren_pm.group(5))
        unit_tok = m_paren_pm.group(3) or m_paren_pm.group(6) or m_paren_pm.group(7) or ""
        unit_family, unit_scale, unit_label = _resolve_unit(unit_tok)
        disp_str = f"{raw_val:g} {unit_label}".strip() if unit_label else f"{raw_val:g}"
        return _ParsedCell(
            raw=raw,
            text=cleaned,
            is_bold=is_bold,
            is_underlined=is_underlined,
            val=raw_val * unit_scale,
            raw_val=raw_val,
            decimals=decimals,
            unit_family=unit_family,
            unit_scale=unit_scale,
            display_val=disp_str,
            has_pm_disp=True,
            has_percent=has_pct,
        )

    # Pattern 2: mean (disp) or mean (+delta)
    m_paren = re.fullmatch(
        rf"({_SCI_NUM_PAT})\s*(%?)\s*(?:({_UNIT_PAT})\s*)?"
        rf"\(\s*({_SCI_NUM_PAT})\s*%?\s*(?:{_UNIT_PAT})?\s*\)(?:\s*({_UNIT_PAT}))?",
        num_text,
        flags=re.IGNORECASE,
    )
    if m_paren:
        mean_str = m_paren.group(1).replace(",", "")
        inner_str = m_paren.group(4).replace(",", "")
        try:
            raw_val = float(mean_str)
            inner_val = abs(float(inner_str))
        except ValueError:
            return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)
        if not math.isfinite(raw_val):
            return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)
        decimals = _parse_decimal_precision(mean_str)
        has_pct = bool(m_paren.group(2))
        unit_tok = m_paren.group(3) or m_paren.group(5) or ""
        unit_family, unit_scale, unit_label = _resolve_unit(unit_tok)
        disp_str = f"{raw_val:g} {unit_label}".strip() if unit_label else f"{raw_val:g}"
        is_unsigned = not inner_str.startswith(("+", "-"))
        looks_like_disp = is_unsigned and ("." in inner_str or (abs(raw_val) > 0 and inner_val < abs(raw_val)))
        return _ParsedCell(
            raw=raw,
            text=cleaned,
            is_bold=is_bold,
            is_underlined=is_underlined,
            val=raw_val * unit_scale,
            raw_val=raw_val,
            decimals=decimals,
            unit_family=unit_family,
            unit_scale=unit_scale,
            display_val=disp_str,
            has_paren_disp=looks_like_disp,
            has_percent=has_pct,
        )

    # Pattern 3: plain single numeric value (with optional %, scientific notation, or unit)
    m_num = re.fullmatch(
        rf"({_SCI_NUM_PAT})\s*(%?)(?:\s*({_UNIT_PAT}))?",
        num_text,
        flags=re.IGNORECASE,
    )
    if m_num:
        mean_str = m_num.group(1).replace(",", "")
        has_pct = bool(m_num.group(2))
        unit_tok = m_num.group(3) or ""
        try:
            raw_val = float(mean_str)
        except ValueError:
            return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)
        if not math.isfinite(raw_val):
            return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)
        # Ignore standalone calendar years 1990..2035 (only when unitless)
        if (
            "." not in mean_str
            and "e" not in mean_str.lower()
            and not has_pct
            and not unit_tok
            and 1990 <= raw_val <= 2035
        ):
            return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)
        decimals = _parse_decimal_precision(mean_str)
        unit_family, unit_scale, unit_label = _resolve_unit(unit_tok)
        disp_str = f"{raw_val:g} {unit_label}".strip() if unit_label else f"{raw_val:g}"
        return _ParsedCell(
            raw=raw,
            text=cleaned,
            is_bold=is_bold,
            is_underlined=is_underlined,
            val=raw_val * unit_scale,
            raw_val=raw_val,
            decimals=decimals,
            unit_family=unit_family,
            unit_scale=unit_scale,
            display_val=disp_str,
            has_percent=has_pct,
        )

    return _ParsedCell(raw=raw, text=cleaned, is_bold=is_bold, is_underlined=is_underlined)


def _infer_metric_direction(header: str, table_caption: str = "") -> int:
    """Infer metric optimization direction (+1 higher is better, -1 lower is better, 0 unknown)."""
    h_clean = _strip_cell_markup(header)
    if not h_clean or _ID_HEADER_RE.match(h_clean.strip()):
        return 0

    # 0. Dispersion-only columns (e.g., "Std", "Accuracy Std", "F1 SE", "Loss SD", "Accuracy (↑) Std")
    #    return 0 unless an explicit ↑/↓ arrow is attached directly to the dispersion column itself.
    if (
        _DISPERSION_HEADER_RE.search(h_clean)
        and not re.search(r"±|\+-|\\pm", header)
        and not re.search(r"±|\+-", h_clean)
    ):
        disp_matches = list(_DISPERSION_HEADER_RE.finditer(h_clean))
        after_disp = h_clean[disp_matches[-1].end() :]
        before_disp = h_clean[: disp_matches[0].start()]
        before_stripped = _EXPLICIT_UP_RE.sub("", _EXPLICIT_DOWN_RE.sub("", before_disp))
        before_has_parent = bool(re.search(r"[A-Za-z0-9]", before_stripped))
        disp_scope = after_disp if before_has_parent else h_clean
        d_up = bool(_EXPLICIT_UP_RE.search(disp_scope))
        d_down = bool(_EXPLICIT_DOWN_RE.search(disp_scope))
        if d_up and not d_down:
            return 1
        if d_down and not d_up:
            return -1
        return 0

    # 1. Explicit arrow / sign / direction marker in column header
    h_up = bool(_EXPLICIT_UP_RE.search(header) or _EXPLICIT_UP_RE.search(h_clean))
    h_down = bool(_EXPLICIT_DOWN_RE.search(header) or _EXPLICIT_DOWN_RE.search(h_clean))
    if h_up and not h_down:
        return 1
    if h_down and not h_up:
        return -1
    if h_up and h_down:
        return 0

    # 2. Word-boundary canonical metric vocabulary in column header (PER/CER/WER strictly uppercase)
    m_up = bool(_METRIC_UP_RE.search(h_clean))
    m_down = bool(_METRIC_DOWN_ICASE_RE.search(h_clean) or _METRIC_DOWN_CASE_RE.search(h_clean))
    if m_up and not m_down:
        return 1
    if m_down and not m_up:
        return -1
    if m_up and m_down:
        return 0

    # 3. Unambiguous global direction cue in table caption (never guess when absent)
    if table_caption:
        c_clean = _strip_cell_markup(table_caption)
        c_up = bool(re.search(r"\b(?:higher|larger)\s+is\s+better\b", c_clean, flags=re.IGNORECASE))
        c_down = bool(re.search(r"\b(?:lower|smaller)\s+is\s+better\b", c_clean, flags=re.IGNORECASE))
        if c_up and not c_down:
            return 1
        if c_down and not c_up:
            return -1

    return 0


# ---------------------------------------------------------------------------
# Brace-Aware LaTeX Tabular & Markdown Pipe-Table Parsers
# ---------------------------------------------------------------------------

def _split_latex_rows(tabular_body: str) -> list[str]:
    """Split a LaTeX tabular body on unnested `\\\\` row terminators (handling `\\\\[4pt]` and nested tabulars)."""
    rows: list[str] = []
    buf: list[str] = []
    depth = 0
    env_depth = 0
    i = 0
    n = len(tabular_body)
    while i < n:
        ch = tabular_body[i]
        if ch == "\\" and i + 1 < n:
            m_beg = _NESTED_ENV_BEGIN_RE.match(tabular_body, i)
            if m_beg:
                env_depth += 1
                buf.append(m_beg.group(0))
                i = m_beg.end()
                continue
            m_end = _NESTED_ENV_END_RE.match(tabular_body, i)
            if m_end:
                env_depth = max(0, env_depth - 1)
                buf.append(m_end.group(0))
                i = m_end.end()
                continue
            nxt = tabular_body[i + 1]
            if nxt in ("{", "}", "&", "%", "$", "#", "_"):
                buf.append(ch)
                buf.append(nxt)
                i += 2
                continue
            if nxt == "\\" and depth == 0 and env_depth == 0:
                rows.append("".join(buf))
                buf = []
                i += 2
                if i < n and tabular_body[i] == "*":
                    i += 1
                _, i = _read_optional_bracket(tabular_body, i)
                continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        buf.append(ch)
        i += 1
    tail = "".join(buf)
    if tail.strip():
        rows.append(tail)
    return rows


def _split_latex_cells(row_text: str) -> list[str]:
    """Split a single LaTeX row on unescaped `&` at brace depth 0 and nested-env depth 0."""
    cells: list[str] = []
    buf: list[str] = []
    depth = 0
    env_depth = 0
    i = 0
    n = len(row_text)
    while i < n:
        ch = row_text[i]
        if ch == "\\" and i + 1 < n:
            m_beg = _NESTED_ENV_BEGIN_RE.match(row_text, i)
            if m_beg:
                env_depth += 1
                buf.append(m_beg.group(0))
                i = m_beg.end()
                continue
            m_end = _NESTED_ENV_END_RE.match(row_text, i)
            if m_end:
                env_depth = max(0, env_depth - 1)
                buf.append(m_end.group(0))
                i = m_end.end()
                continue
            if row_text[i + 1] in ("{", "}", "&", "%"):
                buf.append(ch)
                buf.append(row_text[i + 1])
                i += 2
                continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        elif ch == "&" and depth == 0 and env_depth == 0:
            cells.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf))
    return cells


_FULL_RULE_RE = re.compile(r"\\(?:midrule|hline)\b")
_RULE_STRIP_RE = re.compile(
    r"\\(?:(?:toprule|midrule|bottomrule|hline)\b|"
    r"specialrule\{[^{}]*\}\{[^{}]*\}\{[^{}]*\}|"
    r"cline\{[^{}]*\}|cmidrule(?:\([^)]*\))?\{[^{}]*\}|addlinespace(?:\[[^\]]*\])?|"
    r"rowcolor(?:\[[^\]]*\])?\{[^{}]*\}|arrayrulecolor\{[^{}]*\})"
)


def _strip_tabular_header_args(env_name: str, rest: str) -> str:
    """Consume optional `[pos]` and `{width}`/`{colspec}` arguments after `\\begin{tabular...}`."""
    pos = 0
    _, pos = _read_optional_bracket(rest, pos)
    if env_name in ("tabular*", "tabularx"):
        g_width = _read_brace_group(rest, pos)
        if g_width:
            _, pos = g_width
        _, pos = _read_optional_bracket(rest, pos)
    g_spec = _read_brace_group(rest, pos)
    if g_spec:
        _, pos = g_spec
    return rest[pos:]


def _row_has_numeric_cell(raw_cells: list[str]) -> bool:
    for c in raw_cells:
        c_u = _unwrap_latex_multirow(c)
        mc = _extract_latex_multicolumn(c_u)
        content = _unwrap_latex_multirow(mc[1]) if mc is not None else c_u
        if _parse_cell(content).is_numeric:
            return True
    return False


def _row_looks_like_subheader(raw_cells: list[str]) -> bool:
    """Return True if a non-numeric row has real header labels (not `-`/`OOM`/`N/A` placeholders)."""
    if len(raw_cells) < 2 or _row_has_numeric_cell(raw_cells):
        return False
    for c in raw_cells[1:]:
        c_u = _unwrap_latex_multirow(c)
        mc = _extract_latex_multicolumn(c_u)
        content = _unwrap_latex_multirow(mc[1]) if mc is not None else c_u
        txt = _strip_cell_markup(content).strip().lower()
        if txt and txt not in _NON_NUMERIC_TOKENS:
            return True
    return False


def _normalize_longtable_body(body: str) -> str:
    """Remove `longtable` repeated continuation headers/footers and inline `\\caption`/`\\label`."""
    cleaned = _strip_latex_command_calls(body, ("caption", "label"))
    m_fh = re.search(r"\\endfirsthead\b", cleaned)
    m_h = re.search(r"\\endhead\b", cleaned)
    m_f = re.search(r"\\endfoot\b", cleaned)
    m_lf = re.search(r"\\endlastfoot\b", cleaned)
    markers = [m for m in (m_fh, m_h, m_f, m_lf) if m is not None]
    if not markers:
        return cleaned
    header_part = ""
    if m_fh is not None:
        header_part = cleaned[: m_fh.start()]
    elif m_h is not None:
        header_part = cleaned[: m_h.start()]
    last_end = max(m.end() for m in markers)
    data_part = cleaned[last_end:]
    if header_part.strip():
        return header_part + "\n\\midrule\n" + data_part
    return data_part


def _parse_latex_tabular_block(
    env_name: str,
    inner_raw: str,
    *,
    table_id: str,
    table_number: int,
    caption: str,
    label: str,
) -> _ParsedTable | None:
    body = _strip_tabular_header_args(env_name, inner_raw)
    if env_name == "longtable":
        body = _normalize_longtable_body(body)
    raw_rows = _split_latex_rows(body)
    if not raw_rows:
        return None

    # Pre-scan rows, tracking full-width rules (\midrule, \hline)
    row_records: list[tuple[bool, list[str], bool]] = []
    pending_full_rule = False
    for raw_r in raw_rows:
        has_rule = bool(_FULL_RULE_RE.search(raw_r))
        cleaned_r = _RULE_STRIP_RE.sub(" ", raw_r).strip()
        if not cleaned_r:
            if has_rule:
                pending_full_rule = True
            continue
        raw_cells = _split_latex_cells(cleaned_r)
        is_banner = False
        if len(raw_cells) == 1:
            mc = _extract_latex_multicolumn(raw_cells[0])
            if mc is not None and mc[0] >= 2:
                mc_cell = _parse_cell(_unwrap_latex_multirow(mc[1]))
                if not mc_cell.is_numeric:
                    is_banner = True
        row_records.append((has_rule or pending_full_rule, raw_cells, is_banner))
        pending_full_rule = False

    if not row_records:
        return None

    # Identify header boundary: first full-width rule occurring after row 0,
    # continuing past interior \hline rows when followed by non-numeric sub-header rows.
    header_end_idx = 0
    for idx in range(1, len(row_records)):
        if row_records[idx][0]:
            header_end_idx = idx
            break
    if header_end_idx == 0:
        # Fallback if no \midrule/\hline separates header: row 0 is header
        header_end_idx = 1

    while header_end_idx < min(len(row_records) - 1, 4):
        _, cur_cells, cur_is_banner = row_records[header_end_idx]
        if cur_is_banner or not _row_looks_like_subheader(cur_cells):
            break
        if not any(_row_has_numeric_cell(r[1]) for r in row_records[header_end_idx + 1 :]):
            break
        header_end_idx += 1

    header_rows_raw = [r[1] for r in row_records[:header_end_idx]]
    data_records = row_records[header_end_idx:]

    # Expand header rows (repeating \multicolumn text across K slots for multi-level headers)
    expanded_headers: list[list[str]] = []
    for h_cells in header_rows_raw:
        exp: list[str] = []
        for c in h_cells:
            c_unwrapped = _unwrap_latex_multirow(c)
            mc = _extract_latex_multicolumn(c_unwrapped)
            if mc is not None:
                k, content = mc
                exp.extend([_unwrap_latex_multirow(content)] * k)
            else:
                exp.append(c_unwrapped)
        expanded_headers.append(exp)

    col_count = max((len(r) for r in expanded_headers), default=0)

    # Expand data rows and track \midrule / banner block IDs
    parsed_rows: list[_ParsedRow] = []
    current_block = 0
    block_has_data = False
    for idx, (has_rule, d_cells, is_banner) in enumerate(data_records):
        if idx > 0 and has_rule and block_has_data:
            current_block += 1
            block_has_data = False
        if is_banner:
            if block_has_data:
                current_block += 1
                block_has_data = False
            continue

        exp_cells: list[_ParsedCell] = []
        for c in d_cells:
            c_unwrapped = _unwrap_latex_multirow(c)
            mc = _extract_latex_multicolumn(c_unwrapped)
            if mc is not None:
                k, content = mc
                exp_cells.append(_parse_cell(_unwrap_latex_multirow(content)))
                for _ in range(k - 1):
                    exp_cells.append(_ParsedCell(raw="", text=""))
            else:
                exp_cells.append(_parse_cell(c_unwrapped))

        if not any(cell.text for cell in exp_cells):
            continue
        col_count = max(col_count, len(exp_cells))
        row_label = exp_cells[0].text if exp_cells else ""
        is_summary = bool(_SUMMARY_ROW_RE.search(row_label))
        parsed_rows.append(
            _ParsedRow(
                cells=exp_cells,
                block_id=current_block,
                is_summary=is_summary,
                row_label=row_label,
            )
        )
        block_has_data = True

    if col_count == 0:
        return None

    # Merge multi-row headers into 1 header string per column
    merged_headers: list[str] = []
    for c_idx in range(col_count):
        parts: list[str] = []
        for h_row in expanded_headers:
            if c_idx < len(h_row):
                txt = h_row[c_idx].strip()
                clean_txt = _strip_cell_markup(txt)
                if clean_txt and (not parts or _strip_cell_markup(parts[-1]) != clean_txt):
                    parts.append(txt)
        merged_headers.append(" ".join(parts).strip() if parts else f"Col {c_idx + 1}")

    # Pad data rows to col_count
    for row in parsed_rows:
        while len(row.cells) < col_count:
            row.cells.append(_ParsedCell(raw="", text=""))

    return _ParsedTable(
        table_id=table_id,
        table_number=table_number,
        caption=_strip_cell_markup(caption),
        raw_caption=caption,
        headers=merged_headers,
        rows=parsed_rows,
        col_count=col_count,
        label=label,
    )


def _find_tabular_blocks(tex: str) -> list[tuple[str, int, int, str]]:
    """Find balanced `\\begin{tabular|tabular*|tabularx|longtable}...\\end{...}` blocks."""
    results: list[tuple[str, int, int, str]] = []
    pattern = re.compile(r"\\(begin|end)\{(tabular\*?|tabularx|longtable)\}")
    stack: list[tuple[str, int, int]] = []
    for m in pattern.finditer(tex):
        kind, env_name = m.group(1), m.group(2)
        if kind == "begin":
            stack.append((env_name, m.start(), m.end()))
        elif kind == "end" and stack:
            for k in range(len(stack) - 1, -1, -1):
                if stack[k][0] == env_name:
                    start_env, start_pos, inner_start = stack.pop(k)
                    if not stack:
                        results.append((start_env, start_pos, m.end(), tex[inner_start : m.start()]))
                    break
    return results


def _extract_latex_tables(clean_tex: str) -> tuple[list[_ParsedTable], str]:
    """Extract all LaTeX tables in true document order and return `(parsed_tables, prose_without_tables)`."""
    table_spans: list[tuple[int, int]] = []
    candidates: list[tuple[int, str, str, str, str]] = []

    for m in re.finditer(
        r"\\begin\{(table\*?|sidewaystable\*?)\}(.*?)\\end\{\1\}",
        clean_tex,
        flags=re.DOTALL,
    ):
        table_spans.append((m.start(), m.end()))
        inner = m.group(2)
        inner_offset = m.start(2)
        caption = _extract_command_arg(inner, "caption")
        label = _extract_command_arg(inner, "label")
        for env_name, rel_start, _, tab_inner in _find_tabular_blocks(inner):
            candidates.append((inner_offset + rel_start, env_name, tab_inner, caption, label))

    # Also capture standalone tabular / longtable blocks outside table/sidewaystable environments
    for env_name, start_pos, end_pos, tab_inner in _find_tabular_blocks(clean_tex):
        if any(ts <= start_pos and end_pos <= te for ts, te in table_spans):
            continue
        table_spans.append((start_pos, end_pos))
        caption = _extract_command_arg(tab_inner, "caption") if env_name == "longtable" else ""
        label = _extract_command_arg(tab_inner, "label") if env_name == "longtable" else ""
        candidates.append((start_pos, env_name, tab_inner, caption, label))

    # Sort all extracted tables by source offset so Table 1, Table 2, ... reflect document order
    candidates.sort(key=lambda item: item[0])

    tables: list[_ParsedTable] = []
    table_num = 0
    for _, env_name, tab_inner, caption, label in candidates:
        next_num = table_num + 1
        t_id = label if label else f"Table {next_num}"
        parsed = _parse_latex_tabular_block(
            env_name,
            tab_inner,
            table_id=t_id,
            table_number=next_num,
            caption=caption,
            label=label,
        )
        if parsed is not None:
            table_num = next_num
            tables.append(parsed)

    # Construct prose body excluding table spans and ONLY bibliography blocks (preserving Appendix)
    body_text = clean_tex
    table_spans.sort()
    parts: list[str] = []
    cursor = 0
    for s, e in table_spans:
        if s >= cursor:
            parts.append(body_text[cursor:s])
            parts.append("\n")
            cursor = e
    parts.append(body_text[cursor:])
    prose = _latex_body_excluding_refs("".join(parts))
    return tables, prose


_MD_SEP_ROW_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_MD_CAPTION_RE = re.compile(r"(?:Table\s+(\d+)|표\s*(\d+))", flags=re.IGNORECASE)


def _has_closing_md_math(s: str, start: int, delim_len: int) -> bool:
    """Return True if inline `$` or `$$` opening at `start` has a valid matching closing delimiter."""
    n = len(s)
    if delim_len == 1:
        if start + 1 >= n or s[start + 1].isspace():
            return False
        j = start + 1
        while j < n:
            if s[j] == "\\":
                j += 2
                continue
            if s[j] == "$":
                if j > start + 1 and not s[j - 1].isspace() and not (j + 1 < n and s[j + 1].isdigit()):
                    return True
                return False
            j += 1
        return False
    j = start + 2
    while j + 1 < n:
        if s[j] == "\\":
            j += 2
            continue
        if s[j] == "$" and s[j + 1] == "$":
            return True
        j += 1
    return False


def _has_closing_backticks(s: str, start: int, tick_count: int) -> bool:
    n = len(s)
    j = start + tick_count
    while j < n:
        if s[j] == "`":
            k = 0
            while j + k < n and s[j + k] == "`":
                k += 1
            if k == tick_count:
                return True
            j += k
            continue
        j += 1
    return False


def _split_md_pipe_row(line: str) -> list[str]:
    """Split a Markdown pipe row on unescaped `|` outside `$...$` math and backtick code spans."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not _is_escaped(s, len(s) - 1):
        s = s[:-1]
    cells: list[str] = []
    buf: list[str] = []
    math_delim = 0
    code_ticks = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if code_ticks == 0 and ch == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if nxt == "|":
                buf.append("\\|" if math_delim else "|")
                i += 2
                continue
            if nxt == "$":
                buf.append(ch)
                buf.append(nxt)
                i += 2
                continue
        if math_delim == 0 and ch == "`":
            k = 0
            while i + k < n and s[i + k] == "`":
                k += 1
            if code_ticks == 0 and _has_closing_backticks(s, i, k):
                code_ticks = k
            elif code_ticks == k:
                code_ticks = 0
            buf.append(s[i : i + k])
            i += k
            continue
        if code_ticks == 0 and ch == "$":
            dlen = 2 if (i + 1 < n and s[i + 1] == "$") else 1
            if math_delim == 0 and _has_closing_md_math(s, i, dlen):
                math_delim = dlen
                buf.append(s[i : i + dlen])
                i += dlen
                continue
            if math_delim == dlen:
                math_delim = 0
                buf.append(s[i : i + dlen])
                i += dlen
                continue
        if ch == "|" and math_delim == 0 and code_ticks == 0:
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _extract_markdown_tables(md_text: str) -> tuple[list[_ParsedTable], str]:
    """Extract contiguous Markdown pipe-table blocks and return `(tables, prose_without_tables)`."""
    lines = md_text.splitlines()
    n = len(lines)
    tables: list[_ParsedTable] = []
    table_line_indices: set[int] = set()
    table_num = 0
    i = 0

    while i + 1 < n:
        line = lines[i]
        nxt = lines[i + 1]
        if "|" in line and _MD_SEP_ROW_RE.match(nxt):
            headers = _split_md_pipe_row(line)
            if len(headers) >= 2:
                table_line_indices.add(i)
                table_line_indices.add(i + 1)

                # Capture preceding caption / heading within 3 lines above
                caption = ""
                explicit_num: int | None = None
                for back in range(1, 4):
                    prev_idx = i - back
                    if prev_idx < 0:
                        break
                    prev_ln = lines[prev_idx].strip()
                    if not prev_ln:
                        continue
                    cap_m = _MD_CAPTION_RE.search(prev_ln)
                    if cap_m or prev_ln.startswith("#"):
                        caption = re.sub(r"^#{1,6}\s*", "", prev_ln).strip("*_ ")
                        if cap_m:
                            explicit_num = int(cap_m.group(1) or cap_m.group(2))
                        break
                    break

                j = i + 2
                rows: list[_ParsedRow] = []
                col_count = len(headers)
                while j < n and "|" in lines[j] and lines[j].strip() and not _MD_SEP_ROW_RE.match(lines[j]):
                    table_line_indices.add(j)
                    raw_cells = _split_md_pipe_row(lines[j])
                    parsed_cells = [_parse_cell(c) for c in raw_cells]
                    col_count = max(col_count, len(parsed_cells))
                    row_label = parsed_cells[0].text if parsed_cells else ""
                    rows.append(
                        _ParsedRow(
                            cells=parsed_cells,
                            block_id=0,
                            is_summary=bool(_SUMMARY_ROW_RE.search(row_label)),
                            row_label=row_label,
                        )
                    )
                    j += 1

                while len(headers) < col_count:
                    headers.append(f"Col {len(headers) + 1}")
                for r in rows:
                    while len(r.cells) < col_count:
                        r.cells.append(_ParsedCell(raw="", text=""))

                table_num += 1
                num_id = explicit_num if explicit_num is not None else table_num
                tables.append(
                    _ParsedTable(
                        table_id=f"Table {num_id}",
                        table_number=num_id,
                        caption=caption,
                        headers=headers,
                        rows=rows,
                        col_count=col_count,
                    )
                )
                i = j
                continue
        i += 1

    prose_lines = [ln for idx, ln in enumerate(lines) if idx not in table_line_indices]
    prose = _plain_text_excluding_references("\n".join(prose_lines))
    return tables, prose


# ---------------------------------------------------------------------------
# Four Deterministic Statistical & Table Checks
# ---------------------------------------------------------------------------

def _cell_tol(cell: _ParsedCell) -> float:
    return 0.5 * (10.0 ** (-cell.decimals)) * cell.unit_scale


def _pair_tol(cell_a: _ParsedCell, cell_b: _ParsedCell) -> float:
    va = abs(float(cell_a.val)) if cell_a.val is not None else 0.0
    vb = abs(float(cell_b.val)) if cell_b.val is not None else 0.0
    return max(_cell_tol(cell_a), _cell_tol(cell_b)) + 1e-12 * max(va, vb, 1e-15)


def _is_valid_second_best(
    cell: _ParsedCell,
    scope_cells: Sequence[_ParsedCell],
    direction: int,
) -> bool:
    """Return True if `cell` matches the 2nd-best distinct level (or top tie) within scaled rounding tolerance."""
    if not scope_cells:
        return True
    best_cell = max(scope_cells, key=lambda c: direction * float(c.val))
    u_1 = direction * float(best_cell.val)
    cell_score = direction * float(cell.val)

    top_count = sum(
        1 for c in scope_cells if (u_1 - direction * float(c.val)) <= _pair_tol(c, best_cell)
    )
    if top_count >= 2 and abs(u_1 - cell_score) <= _pair_tol(cell, best_cell):
        return True

    non_top = [
        c for c in scope_cells if (u_1 - direction * float(c.val)) > _pair_tol(c, best_cell)
    ]
    if not non_top:
        return abs(u_1 - cell_score) <= _pair_tol(cell, best_cell)
    second_cell = max(non_top, key=lambda c: direction * float(c.val))
    u_2 = direction * float(second_cell.val)
    return abs(u_2 - cell_score) <= _pair_tol(cell, second_cell)


def _audit_single_table(
    table: _ParsedTable,
    *,
    has_stochastic: bool,
) -> tuple[TableAuditSummary, list[TableAuditIssue], bool]:
    """Run bold_mismatch, underline_mismatch, and missing_dispersion checks on one table."""
    issues: list[TableAuditIssue] = []
    numeric_cols: list[str] = []
    recognized_metric_cols = 0
    comparable_rows = [r for r in table.rows if not r.is_summary]
    row_index_map = {id(r): idx + 1 for idx, r in enumerate(comparable_rows)}
    tbl_id_en = _en_safe_label(table.table_id, f"Table {table.table_number}")

    # Determine whether table reports dispersion (±, consistent x (s), or dedicated std/CI column)
    has_pm_any = any(
        cell.has_pm_disp for row in table.rows for cell in row.cells
    )
    has_disp_header = any(
        _DISPERSION_HEADER_RE.search(_strip_cell_markup(h)) for h in table.headers
    )
    has_consistent_paren = False
    for c_idx in range(table.col_count):
        num_in_col = [r.cells[c_idx] for r in comparable_rows if c_idx < len(r.cells) and r.cells[c_idx].is_numeric]
        paren_in_col = [c for c in num_in_col if c.has_paren_disp]
        if len(paren_in_col) >= 2 and len(paren_in_col) >= max(2, int(0.5 * len(num_in_col))):
            has_consistent_paren = True
            break
    has_dispersion = has_pm_any or has_disp_header or has_consistent_paren

    audited = False

    for c_idx in range(table.col_count):
        raw_header = table.headers[c_idx] if c_idx < len(table.headers) else f"Col {c_idx + 1}"
        col_name = _strip_cell_markup(raw_header) or f"Col {c_idx + 1}"

        col_entries: list[tuple[_ParsedRow, _ParsedCell]] = [
            (row, row.cells[c_idx])
            for row in comparable_rows
            if c_idx < len(row.cells) and row.cells[c_idx].is_numeric
        ]
        if len(col_entries) >= 2:
            numeric_cols.append(col_name)

        direction = _infer_metric_direction(raw_header, table.caption)
        if direction == 0:
            continue
        if len(col_entries) >= 2:
            recognized_metric_cols += 1
            audited = True
        else:
            continue

        # Skip extremum comparison if the column mixes incompatible unit families (e.g., time vs bytes or unitless vs time)
        non_none_families = {c.unit_family for _, c in col_entries if c.unit_family != "none"}
        has_none_unit = any(c.unit_family == "none" for _, c in col_entries)
        if len(non_none_families) > 1 or (has_none_unit and bool(non_none_families - {"count", "ratio"})):
            continue

        by_block: dict[int, list[tuple[_ParsedRow, _ParsedCell]]] = {}
        for row, cell in col_entries:
            by_block.setdefault(row.block_id, []).append((row, cell))

        blocks_with_bold = [
            bid for bid, b_entries in by_block.items()
            if len(b_entries) >= 2 and any(c.is_bold for _, c in b_entries)
        ]
        is_multi_block_bold = len(blocks_with_bold) >= 2

        all_cells = [c for _, c in col_entries]
        best_global_entry = max(col_entries, key=lambda rc: direction * float(rc[1].val))
        best_global_cell = best_global_entry[1]
        v_star_global = direction * float(best_global_cell.val)

        # Check 1: bold_mismatch
        bold_entries = [(r, c) for r, c in col_entries if c.is_bold]
        if bold_entries and len(bold_entries) < len(col_entries):
            for row, cell in bold_entries:
                score = direction * float(cell.val)
                ok_global = (v_star_global - score) <= _pair_tol(cell, best_global_cell)
                block_entries = by_block[row.block_id]
                ok_block = False
                if is_multi_block_bold and len(block_entries) >= 2:
                    # If entire block is bolded, skip block emphasis; else check block optimum
                    block_bold_cnt = sum(1 for _, bc in block_entries if bc.is_bold)
                    if block_bold_cnt == len(block_entries):
                        ok_block = True
                    else:
                        best_block_cell = max(block_entries, key=lambda rc: direction * float(rc[1].val))[1]
                        v_star_block = direction * float(best_block_cell.val)
                        ok_block = (v_star_block - score) <= _pair_tol(cell, best_block_cell)

                if not ok_global and not ok_block:
                    dir_en = "higher is better" if direction > 0 else "lower is better"
                    dir_ko = "높을수록 우수" if direction > 0 else "낮을수록 우수"
                    ref_row, ref_cell = (
                        max(block_entries, key=lambda rc: direction * float(rc[1].val))
                        if is_multi_block_bold and len(block_entries) >= 2
                        else best_global_entry
                    )
                    cell_disp = cell.display_val or f"{cell.val:g}"
                    ref_disp = ref_cell.display_val or f"{ref_cell.val:g}"
                    col_name_en = _en_safe_label(col_name, f"column #{c_idx + 1}")
                    row_label_en = _en_safe_label(row.row_label, f"row #{row_index_map.get(id(row), 1)}")
                    ref_row_label_en = _en_safe_label(ref_row.row_label, f"row #{row_index_map.get(id(ref_row), 1)}")
                    issues.append(
                        TableAuditIssue(
                            table_id=table.table_id,
                            issue_type="bold_mismatch",
                            severity="error",
                            column=col_name,
                            row=row.row_label,
                            detail_ko=(
                                f"열 '{col_name}'({dir_ko})에서 행 '{row.row_label}'의 값({cell_disp})이 굵게(bold) 표시되었으나, "
                                f"최적값은 행 '{ref_row.row_label}'의 {ref_disp}입니다."
                            ),
                            detail_en=(
                                f"In column '{col_name_en}' ({dir_en}), bolded value {cell_disp} in row '{row_label_en}' "
                                f"is not optimal; best value is {ref_disp} in row '{ref_row_label_en}'."
                            ),
                        )
                    )

        # Check 2: underline_mismatch (only when column uses BOTH bold and underline)
        underlined_entries = [(r, c) for r, c in col_entries if c.is_underlined]
        if bold_entries and underlined_entries and len(underlined_entries) < len(col_entries):
            blocks_with_ul = [
                bid for bid, b_entries in by_block.items()
                if len(b_entries) >= 2 and any(c.is_underlined for _, c in b_entries)
            ]
            is_multi_block_ul = is_multi_block_bold or len(blocks_with_ul) >= 2

            for row, cell in underlined_entries:
                ok_global = _is_valid_second_best(cell, all_cells, direction)
                ok_block = False
                if is_multi_block_ul:
                    block_entries = by_block[row.block_id]
                    if len(block_entries) >= 2:
                        b_cells = [bc for _, bc in block_entries]
                        ok_block = _is_valid_second_best(cell, b_cells, direction)

                if not ok_global and not ok_block:
                    dir_en = "higher is better" if direction > 0 else "lower is better"
                    dir_ko = "높을수록 우수" if direction > 0 else "낮을수록 우수"
                    cell_disp = cell.display_val or f"{cell.val:g}"
                    col_name_en = _en_safe_label(col_name, f"column #{c_idx + 1}")
                    row_label_en = _en_safe_label(row.row_label, f"row #{row_index_map.get(id(row), 1)}")
                    issues.append(
                        TableAuditIssue(
                            table_id=table.table_id,
                            issue_type="underline_mismatch",
                            severity="warning",
                            column=col_name,
                            row=row.row_label,
                            detail_ko=(
                                f"열 '{col_name}'({dir_ko})에서 행 '{row.row_label}'의 값({cell_disp})에 밑줄(underline)이 표시되었으나, "
                                f"2위(차선) 값과 일치하지 않습니다."
                            ),
                            detail_en=(
                                f"In column '{col_name_en}' ({dir_en}), underlined value {cell_disp} in row '{row_label_en}' "
                                f"does not match the second-best value in the column."
                            ),
                        )
                    )

    # Check 3: missing_dispersion
    if (
        recognized_metric_cols >= 1
        and len(comparable_rows) >= 3
        and not has_dispersion
        and has_stochastic
        and not _DETERMINISTIC_CAPTION_RE.search(table.caption or "")
    ):
        issues.append(
            TableAuditIssue(
                table_id=table.table_id,
                issue_type="missing_dispersion",
                severity="warning",
                column="",
                row="",
                detail_ko=(
                    f"{table.table_id}는 확률적/반복 학습 문맥의 성능 비교표({len(comparable_rows)}행)이나 "
                    f"표준편차(±std) 또는 신뢰구간(CI) 등 분산 지표가 전혀 보고되지 않았습니다."
                ),
                detail_en=(
                    f"{tbl_id_en} reports {len(comparable_rows)} performance rows in a stochastic/training context "
                    f"with zero dispersion measures (±std, SE, or CI)."
                ),
            )
        )

    summary = TableAuditSummary(
        table_id=table.table_id,
        caption=table.caption[:160],
        row_count=len(table.rows),
        col_count=table.col_count,
        numeric_cols=numeric_cols,
        has_dispersion=has_dispersion,
    )
    return summary, issues, audited


def _extract_small_n(text: str) -> int | None:
    for pat in _SMALL_N_PATTERNS:
        mn = pat.search(text)
        if mn:
            return int(mn.group(1))
    mw = _WORD_N_RE.search(text)
    if mw:
        return _WORD_TO_INT.get(mw.group(1).lower())
    return None


def _span_distance(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    if a_end <= b_start:
        return b_start - a_end
    if b_end <= a_start:
        return a_start - b_end
    return 0


def _split_rank_clauses(sent: str) -> list[tuple[int, int]]:
    """Split a sentence into clause spans around `;`, `, whereas`/`while`/`but`, and multi-test `and`."""
    cuts: list[tuple[int, int]] = []
    for m in _RANK_CLAUSE_SPLIT_RE.finditer(sent):
        cuts.append((m.start(), m.end()))

    spans: list[tuple[int, int]] = []
    cur = 0
    for c_s, c_e in cuts:
        if c_s > cur:
            spans.append((cur, c_s))
        cur = c_e
    if cur < len(sent):
        spans.append((cur, len(sent)))
    if not spans:
        spans = [(0, len(sent))]

    # Also split on `and` when one side holds a rank test and the other side holds another statistical test
    refined: list[tuple[int, int]] = []
    for s0, s1 in spans:
        sub = sent[s0:s1]
        if _RANK_TEST_RE.search(sub) and _OTHER_STAT_TEST_RE.search(sub):
            and_cuts: list[tuple[int, int]] = []
            for am in re.finditer(r",?\s+\band\b\s+", sub, flags=re.IGNORECASE):
                left = sub[: am.start()]
                right = sub[am.end() :]
                has_left_test = bool(_RANK_TEST_RE.search(left) or _OTHER_STAT_TEST_RE.search(left))
                has_right_test = bool(_RANK_TEST_RE.search(right) or _OTHER_STAT_TEST_RE.search(right))
                if has_left_test and has_right_test:
                    and_cuts.append((s0 + am.start(), s0 + am.end()))
            if and_cuts:
                c = s0
                for a_s, a_e in and_cuts:
                    if a_s > c:
                        refined.append((c, a_s))
                    c = a_e
                if c < s1:
                    refined.append((c, s1))
                continue
        refined.append((s0, s1))
    return refined


def _other_test_owns_claim(
    clause: str,
    rank_span: tuple[int, int],
    claim_span: tuple[int, int],
    other_spans: Sequence[tuple[int, int]],
) -> bool:
    """Return True if another statistical test (t-test, ANOVA, etc.) in `clause` owns `claim_span`."""
    r_s, r_e = rank_span
    c_s, c_e = claim_span
    d_rank = _span_distance(r_s, r_e, c_s, c_e)
    for o_s, o_e in other_spans:
        # If the other test precedes the claim while the rank test follows it, the preceding test owns it
        # unless a preposition directly links the claim to the following rank test (e.g., "p < 0.01 by Wilcoxon").
        if o_e <= c_s and c_e <= r_s:
            between = clause[c_e:r_s]
            if not re.search(r"\b(?:by|via|using|under|with|from)\b", between, flags=re.IGNORECASE):
                return True
        if r_e <= c_s and c_e <= o_s:
            continue
        d_other = _span_distance(o_s, o_e, c_s, c_e)
        if d_other < d_rank:
            return True
    return False


def _check_impossible_significance(
    full_text: str,
    *,
    default_table_id: str = "Text",
    seen_claims: set[tuple[str, int, float, bool]] | None = None,
) -> list[TableAuditIssue]:
    """Flag mathematically impossible Wilcoxon signed-rank or exact sign-test p-value claims."""
    if not full_text:
        return []

    issues: list[TableAuditIssue] = []
    if seen_claims is None:
        seen_claims = set()

    paragraphs = re.split(r"\n\s*\n", full_text)
    for raw_para in paragraphs:
        para = re.sub(r"\s+", " ", raw_para).strip()
        if not para or not _RANK_TEST_RE.search(para):
            continue

        sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(para) if s.strip()]
        for s_idx, sent in enumerate(sentences):
            if not _RANK_TEST_RE.search(sent):
                continue

            clause_spans = _split_rank_clauses(sent)

            for m_test in _RANK_TEST_RE.finditer(sent):
                # Locate the clause containing this rank-test mention
                cl_start, cl_end = 0, len(sent)
                for cs, ce in clause_spans:
                    if cs <= m_test.start() < ce:
                        cl_start, cl_end = cs, ce
                        break
                clause = sent[cl_start:cl_end]
                rank_rel = (m_test.start() - cl_start, m_test.end() - cl_start)

                # Always respect negated significance on the rank-test clause (even when p-value is present)
                if _NEGATED_SIG_RE.search(clause):
                    continue

                # Guard against >= 8 paired units (datasets, seeds, runs, folds, n>=8)
                if _LARGE_PAIRED_UNIT_RE.search(sent):
                    continue

                found_n = _extract_small_n(clause)
                if found_n is None and clause != sent:
                    found_n = _extract_small_n(sent)

                used_prev = False
                prev_sent = ""
                if found_n is None and s_idx > 0:
                    prev_sent = sentences[s_idx - 1]
                    # Only fall back to immediately preceding sentence if no other statistical test intervenes
                    if not _OTHER_STAT_TEST_RE.search(prev_sent):
                        if _LARGE_PAIRED_UNIT_RE.search(prev_sent):
                            continue
                        prev_tail = prev_sent[-120:] if len(prev_sent) > 120 else prev_sent
                        found_n = _extract_small_n(prev_tail)
                        if found_n is not None:
                            used_prev = True

                if found_n is None or not (2 <= found_n <= 7):
                    continue

                other_spans = [(mo.start(), mo.end()) for mo in _OTHER_STAT_TEST_RE.finditer(clause)]

                # Extract claimed significance level alpha and operator (< vs <=/=) from this clause
                alpha: float | None = None
                is_strict_lt = True
                op_disp = "<"

                best_mp: re.Match[str] | None = None
                best_dist: int | None = None
                for mp in _PVAL_CLAIM_RE.finditer(clause):
                    if _other_test_owns_claim(clause, rank_rel, (mp.start(), mp.end()), other_spans):
                        continue
                    dist = _span_distance(rank_rel[0], rank_rel[1], mp.start(), mp.end())
                    if best_dist is None or dist < best_dist:
                        best_dist = dist
                        best_mp = mp

                if best_mp is not None:
                    op_raw = best_mp.group(1).strip().lower()
                    is_strict_lt = op_raw in ("<", "\\lt")
                    op_disp = "<" if is_strict_lt else ("=" if op_raw == "=" else "<=")
                    try:
                        alpha = float(best_mp.group(2))
                    except ValueError:
                        alpha = None
                else:
                    mv = _VERBAL_SIG_RE.search(clause)
                    if mv and not _other_test_owns_claim(clause, rank_rel, (mv.start(), mv.end()), other_spans):
                        alpha = 0.05
                        is_strict_lt = True
                        op_disp = "<"

                if alpha is None or alpha <= 0.0 or alpha >= 1.0:
                    continue

                is_one_sided = bool(
                    _ONE_SIDED_RE.search(clause)
                    or (not _OTHER_STAT_TEST_RE.search(sent) and _ONE_SIDED_RE.search(sent))
                    or (used_prev and _ONE_SIDED_RE.search(prev_sent))
                )
                p_min = (2.0 ** (-found_n)) if is_one_sided else (2.0 ** (1 - found_n))

                is_impossible = (p_min >= alpha - 1e-12) if is_strict_lt else (p_min > alpha + 1e-12)
                if is_impossible:
                    t_ref = _PLAIN_TABLE_REF_RE.search(sent)
                    tbl_id = f"Table {t_ref.group(1) or t_ref.group(2)}" if t_ref else default_table_id
                    sig_key = (tbl_id, found_n, round(alpha, 6), is_one_sided)
                    if sig_key in seen_claims:
                        continue
                    seen_claims.add(sig_key)

                    if is_one_sided:
                        formula = f"2^(-{found_n})"
                        side_ko = "단측"
                        side_en = "one-sided"
                    else:
                        formula = f"2^(1-{found_n})"
                        side_ko = "양측"
                        side_en = "two-sided"

                    issues.append(
                        TableAuditIssue(
                            table_id=tbl_id,
                            issue_type="impossible_significance",
                            severity="error",
                            column="",
                            row="",
                            detail_ko=(
                                f"표본 크기 n={found_n}에서 {side_ko} Wilcoxon 부호순위/부호 검정의 최소 가능 p-value는 "
                                f"{formula}={p_min:.4g}이므로 p {op_disp} {alpha:g} 유의성 주장은 수학적으로 불가능합니다."
                            ),
                            detail_en=(
                                f"With n={found_n} paired runs/seeds, the exact minimum {side_en} p-value for a Wilcoxon "
                                f"signed-rank or sign test is {formula}={p_min:.4g}, making p {op_disp} {alpha:g} mathematically impossible."
                            ),
                        )
                    )
    return issues


def _value_matches_table(
    quoted_val: float,
    quoted_dec: int,
    table: _ParsedTable,
) -> bool:
    """Return True if `quoted_val` matches any direct, 100x scaled, or same-column diff value in `table`."""
    q_tol = 0.5 * (10.0 ** (-quoted_dec)) + 1e-6

    # Collect numeric (raw_val, scaled_val, decimals, unit_family) cells per column (including summary rows)
    col_vals: list[list[tuple[float, float, int, str]]] = [[] for _ in range(table.col_count)]
    has_any_numeric = False
    for row in table.rows:
        for c_idx, cell in enumerate(row.cells):
            if cell.is_numeric and c_idx < table.col_count:
                has_any_numeric = True
                scaled_v = float(cell.val)
                raw_v = float(cell.raw_val) if cell.raw_val is not None else scaled_v
                col_vals[c_idx].append((raw_v, scaled_v, cell.decimals, cell.unit_family))

    if not has_any_numeric:
        return True  # Nothing numeric to contradict

    for c_entries in col_vals:
        # 1. Direct match and 2. 100x scaled match (clamp negative sci-notation decimals so tolerance never explodes)
        for v, _sv, dec, _uf in c_entries:
            safe_dec = max(0, dec)
            c_tol = max(q_tol, min(0.5, 0.5 * (10.0 ** (-safe_dec))) + 1e-6)
            if abs(quoted_val - v) <= c_tol or abs(quoted_val - abs(v)) <= c_tol:
                return True
            if abs(v) <= 1.5:
                scale_dec = max(0, safe_dec - 2)
                s_tol = max(q_tol, min(0.5, 0.5 * (10.0 ** (-scale_dec))) + 1e-6)
                if abs(quoted_val - 100.0 * abs(v)) <= s_tol:
                    return True

        # 3. Pairwise absolute difference and 4. Pairwise relative % difference in same column
        m = len(c_entries)
        for i in range(m):
            v1, sv1, d1, u1 = c_entries[i]
            sd1 = max(0, d1)
            for j in range(m):
                if i == j:
                    continue
                v2, sv2, d2, u2 = c_entries[j]
                sd2 = max(0, d2)
                pair_tol = max(q_tol, min(0.5, 0.5 * (10.0 ** (-min(sd1, sd2))) * 2.0) + 1e-6)
                diff = abs(v1 - v2)
                if abs(quoted_val - diff) <= pair_tol:
                    return True
                if abs(v1) <= 1.5 and abs(v2) <= 1.5:
                    scale_dec = max(0, min(sd1, sd2) - 2)
                    pair_tol_100 = max(q_tol, min(0.5, 0.5 * (10.0 ** (-scale_dec)) * 2.0) + 1e-6)
                    if abs(quoted_val - 100.0 * diff) <= pair_tol_100:
                        return True
                if abs(v2) > 1e-9:
                    rel_pct = 100.0 * diff / abs(v2)
                    if abs(quoted_val - rel_pct) <= max(q_tol, 0.15):
                        return True
                if (u1 == u2 or {u1, u2} <= {"count", "none"}) and abs(sv2) > 1e-9:
                    scaled_rel_pct = 100.0 * abs(sv1 - sv2) / abs(sv2)
                    if abs(quoted_val - scaled_rel_pct) <= max(q_tol, 0.15):
                        return True

    return False


def _check_text_table_mismatches(
    prose: str,
    tables: Sequence[_ParsedTable],
) -> list[TableAuditIssue]:
    """Cross-check explicit decimal percentages in single-table-referencing body sentences."""
    if not prose or not tables:
        return []

    by_label: dict[str, _ParsedTable] = {t.label: t for t in tables if t.label}
    by_number: dict[int, _ParsedTable] = {}
    for t in tables:
        by_number.setdefault(t.table_number, t)

    issues: list[TableAuditIssue] = []
    seen: set[tuple[str, str]] = set()

    for raw_para in re.split(r"\n\s*\n", prose):
        para = re.sub(r"\s+", " ", raw_para).strip()
        if not para:
            continue
        for sent in _SENTENCE_SPLIT_RE.split(para):
            sent = sent.strip()
            if not sent or "%" not in sent:
                continue

            # Resolve all table references in this sentence
            ref_tables: dict[str, _ParsedTable] = {}
            for m_ref in _LATEX_REF_RE.finditer(sent):
                for key in m_ref.group(1).split(","):
                    k = key.strip()
                    if k in by_label:
                        tbl = by_label[k]
                        ref_tables[tbl.table_id] = tbl
            for m_plain in _PLAIN_TABLE_REF_RE.finditer(sent):
                num_str = m_plain.group(1) or m_plain.group(2)
                if num_str:
                    num = int(num_str)
                    if num in by_number:
                        tbl = by_number[num]
                        ref_tables[tbl.table_id] = tbl

            # Only audit sentences unambiguously referencing ONE parsed table
            if len(ref_tables) != 1:
                continue
            target_table = next(iter(ref_tables.values()))

            for m_pct in _TEXT_PCT_RE.finditer(sent):
                raw_num = m_pct.group(1)
                before_ctx = sent[max(0, m_pct.start() - 28) : m_pct.start()]
                after_ctx = sent[m_pct.end() : min(len(sent), m_pct.end() + 28)]
                if _TEXT_PCT_BEFORE_EXCLUDE_RE.search(before_ctx) or _TEXT_PCT_AFTER_EXCLUDE_RE.search(after_ctx):
                    continue

                q_val = float(raw_num)
                q_dec = len(raw_num.split(".")[1])
                if not _value_matches_table(q_val, q_dec, target_table):
                    dedup_key = (target_table.table_id, raw_num)
                    if dedup_key in seen:
                        continue
                    seen.add(dedup_key)
                    target_id_en = _en_safe_label(target_table.table_id, f"Table {target_table.table_number}")
                    issues.append(
                        TableAuditIssue(
                            table_id=target_table.table_id,
                            issue_type="text_table_mismatch",
                            severity="warning",
                            column="",
                            row="",
                            detail_ko=(
                                f"본문에서 {target_table.table_id}을(를) 참조하며 인용한 수치 {raw_num}%가 "
                                f"해당 표의 셀 값, 100배 환산값, 또는 같은 열의 절대/상대 차이와 일치하지 않습니다."
                            ),
                            detail_en=(
                                f"Body prose referencing {target_id_en} quotes {raw_num}%, which matches "
                                f"no cell value, 100x scaled value, or same-column absolute/relative difference in that table."
                            ),
                        )
                    )
    return issues


# ---------------------------------------------------------------------------
# Public Entry Point
# ---------------------------------------------------------------------------

def audit_manuscript_tables(bundle: ManuscriptBundle) -> TableAuditReport:
    """Run deterministic manuscript table structure, highlight, dispersion, and significance auditing."""
    source_type = bundle.source_type
    issues: list[TableAuditIssue] = []
    summaries: list[TableAuditSummary] = []

    # PDF / arXiv: skip layout-sensitive table checks; run plain-text impossible_significance only
    if source_type in ("pdf", "arxiv"):
        issues.extend(_check_impossible_significance(bundle.full_text))
        return _build_table_audit_report(
            source_type=source_type,
            format_limited=True,
            tables_parsed=0,
            tables_audited=0,
            summaries=summaries,
            issues=issues,
        )

    parsed_tables: list[_ParsedTable] = []
    prose = bundle.full_text
    if source_type == "latex":
        clean_tex = _strip_latex_ignored_blocks(bundle.latex_source or "")
        if clean_tex:
            parsed_tables, prose = _extract_latex_tables(clean_tex)
    elif source_type == "markdown":
        parsed_tables, prose = _extract_markdown_tables(bundle.full_text or "")

    stochastic_corpus = f"{bundle.full_text}\n{bundle.latex_source}"
    has_stochastic = bool(_STOCHASTIC_MANUSCRIPT_RE.search(stochastic_corpus))

    tables_audited = 0
    for tbl in parsed_tables:
        summary, tbl_issues, was_audited = _audit_single_table(tbl, has_stochastic=has_stochastic)
        summaries.append(summary)
        issues.extend(tbl_issues)
        if was_audited:
            tables_audited += 1

    # Plain-text impossible significance check (plus LaTeX raw_caption blocks stripped from prose)
    sig_seen: set[tuple[str, int, float, bool]] = set()
    sig_text = prose if (source_type == "latex" and prose) else (bundle.full_text or prose)
    issues.extend(_check_impossible_significance(sig_text, seen_claims=sig_seen))
    for tbl in parsed_tables:
        if tbl.raw_caption:
            issues.extend(
                _check_impossible_significance(
                    tbl.raw_caption,
                    default_table_id=tbl.table_id,
                    seen_claims=sig_seen,
                )
            )

    # Text-to-table percentage cross-check on LaTeX / Markdown prose
    issues.extend(_check_text_table_mismatches(prose, parsed_tables))

    return _build_table_audit_report(
        source_type=source_type,
        format_limited=False,
        tables_parsed=len(parsed_tables),
        tables_audited=tables_audited,
        summaries=summaries,
        issues=issues,
    )


def _build_table_audit_report(
    *,
    source_type: str,
    format_limited: bool,
    tables_parsed: int,
    tables_audited: int,
    summaries: list[TableAuditSummary],
    issues: list[TableAuditIssue],
) -> TableAuditReport:
    bold_cnt = sum(1 for it in issues if it.issue_type == "bold_mismatch")
    ul_cnt = sum(1 for it in issues if it.issue_type == "underline_mismatch")
    disp_cnt = sum(1 for it in issues if it.issue_type == "missing_dispersion")
    sig_cnt = sum(1 for it in issues if it.issue_type == "impossible_significance")
    tt_cnt = sum(1 for it in issues if it.issue_type == "text_table_mismatch")

    warnings_ko: list[str] = []
    warnings_en: list[str] = []

    if bold_cnt > 0:
        warnings_ko.append(f"표 굵게(Bold) 강조 불일치 경고: {bold_cnt}건의 최적값 강조 오류가 탐지되었습니다.")
        warnings_en.append(f"Table Bold Highlight Mismatch: {bold_cnt} bolded metric value(s) do not match the column optimum.")
    if ul_cnt > 0:
        warnings_ko.append(f"표 밑줄(Underline) 강조 불일치 경고: {ul_cnt}건의 차선(2위) 강조 불일치가 탐지되었습니다.")
        warnings_en.append(f"Table Underline Highlight Mismatch: {ul_cnt} underlined metric value(s) do not match the second-best value.")
    if disp_cnt > 0:
        warnings_ko.append(f"표 분산 지표(±std/CI) 누락 경고: {disp_cnt}개 성능 표에 분산/신뢰구간이 누락되었습니다.")
        warnings_en.append(f"Missing Dispersion Warning: {disp_cnt} performance table(s) report point estimates without ±std/CI.")
    if sig_cnt > 0:
        warnings_ko.append(f"불가능한 통계 유의성 주장 경고: {sig_cnt}건의 수학적으로 불가능한 p-value 주장이 탐지되었습니다.")
        warnings_en.append(f"Impossible Statistical Significance Warning: {sig_cnt} mathematically impossible rank-test p-value claim(s) detected.")
    if tt_cnt > 0:
        warnings_ko.append(f"본문-표 수치 불일치 경고: {tt_cnt}건의 본문 인용 백분율이 참조 표 수치와 일치하지 않습니다.")
        warnings_en.append(f"Text-Table Number Mismatch Warning: {tt_cnt} quoted percentage(s) in prose do not match the referenced table.")

    return TableAuditReport(
        source_type=source_type,
        format_limited=format_limited,
        tables_parsed=tables_parsed,
        tables_audited=tables_audited,
        issue_count=len(issues),
        bold_mismatch_count=bold_cnt,
        underline_mismatch_count=ul_cnt,
        missing_dispersion_count=disp_cnt,
        impossible_significance_count=sig_cnt,
        text_table_mismatch_count=tt_cnt,
        tables=summaries,
        issues=issues,
        warnings=warnings_ko,
        warnings_en=warnings_en,
    )
