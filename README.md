# Paper Referee

**English** | [한국어](README.ko.md)

A 2-tier multi-provider academic peer-review workbench combining deterministic manuscript auditing, LaTeX/Markdown table and statistical consistency verification, OpenAlex/DataCite/CrossRef citation auditing with arXiv preprint-to-published BibTeX upgrading, probability-calibrated multi-venue screening, and streaming multi-persona deep review in both English and Korean.

---

## Interface

### Workbench & Dynamic Custom Venue Synthesis
![Workbench overview](figs/referee_overview.png)

### Stage 1 Calibrated Screening & Citation/Retraction Audit
![Stage 1 report and citation audit](figs/referee_stage1_audit.png)

### Stage 2 Streaming Critique, Rebuttal & Revision Document
![Stage 2 streaming review](figs/referee_stage2_review.png)

---

## Architecture

```mermaid
flowchart TD
    START([Manuscript: arXiv / PDF / LaTeX + BibTeX / Markdown]) --> H["1. Deterministic Harness · Table/Statistical Audit · Citation & BibTeX Upgrade"]
    H --> P1[2. Stage 1 Calibrated Screening<br/>65 Q1/A* Venues · 4 Personas · 5 Parts · 18 arXiv Categories]
    P1 -->|Low Confidence or High Reviewer Disagreement| OA[3. OpenAlex Prior-Art Retrieval]
    OA --> P2[4. Stage 1 Pass 2 Re-Calibration]
    P1 -->|Confidence Sufficient| OUT[5. Finalize Scorecard & Stage 2 Streaming Review]
    P2 --> OUT
```

### Core Capabilities

1. **Deterministic Manuscript Harness (`harness.py`)**
   - Ingests **PDF**, **arXiv IDs/URLs**, **LaTeX (`.tex` + optional `.bib`)**, and **Markdown (`.md`)**.
   - Computes abstract, body (excluding references), total, and 8-section word counts against target journal guidelines.
   - Strips LaTeX `%` comments and detects unreferenced `\label{tab:...}` / `\label{fig:...}` floats.
   - Verifies external code/data URL reachability while filtering template boilerplate links.

2. **4-Way Citation, Retraction & Preprint-to-Published Upgrader (`citations.py`)**
   - Parses `.bib` files and PDF/LaTeX/Markdown `References` sections.
   - Verifies entries across **OpenAlex** (batched DOI lookup with merged arXiv DOI indexing), **DataCite** (batched `10.48550/arxiv.*` preprint DOIs), **CrossRef** (DOI and title search with backoff retries and Retraction Watch `updated-by` / `update-to` inspection), and **doi.org** CSL-JSON fallback.
   - Classifies every checked citation into `verified`, `retracted`, `metadata_mismatch` (DOI/title or publication-year conflict), or `unverified` (potential hallucinated citation or unindexed preprint).
   - **Preprint-to-Published Upgrader & Deterministic BibTeX Patcher**: Resolves confirmed peer-reviewed counterparts for arXiv/preprint citations via OpenAlex and CrossRef using strict title similarity, surname overlap, and publication-year gating (rejecting preprints, repositories, errata, and retracted records). Patches only upgradable entries while preserving citation keys, LaTeX braces, comments, and untouched entries byte-for-byte via CLI (`paper-referee upgrade-bib`, `audit --upgrade-bib`) and the Web Workbench inline before/after diff viewer with one-click copy and `.bib` download (`POST /api/upgrade_bibtex`).

3. **Deterministic Manuscript Table & Statistical Consistency Audit (`tables.py`)**
   - Uses a brace-aware LaTeX `tabular`/`tabular*`/`tabularx` state machine (handling nested formatting macros such as `\textcolor`, `\colorbox`, `\scalebox`, `\resizebox`, `\SI`, `\num`, `\multicolumn`, `\multirow`, and multi-`\midrule` grouped blocks) plus Markdown pipe-table extraction, with automatic SI/scale unit normalization (`K`/`M`/`G`, `mm`/`cm`/`m`/`km`, `ms`/`s`/`min`/`hr`, `KB`/`MB`/`GB`) and unit-family compatibility checks.
   - Checks **bold highlight accuracy** (`bold_mismatch`, best value within rounding tolerance globally or per `\midrule` block), **underline accuracy** (`underline_mismatch`, second-best value when both bold and underline are present), **missing dispersion** (`missing_dispersion`, performance tables in stochastic contexts lacking `±std`/CI), **impossible rank-test significance** (`impossible_significance`, exact two-sided $2^{1-n}$ and one-sided $2^{-n}$ minimum $p$-value bounds for Wilcoxon signed-rank / sign tests across $n \in [2, 7]$ seeds/runs on all formats including PDF/arXiv), and **text-table percentage consistency** (`text_table_mismatch`, checking direct, $100\times$ scaled, and unit-scaled same-column absolute/relative differences).

4. **Unified 65-Venue Q1 & CORE A* Catalog + Dynamic Venue Synthesizer (`presets/q1_venues.json`, `venues.py`)**
   - Ships with a single curated catalog of **65 flagship SCIE/SSCI Q1 journals and CORE A* conferences** across **12 disciplines**, paired with **12 domain-specialized 4-reviewer panels (48 personas)** and **18 official arXiv categories**.
   - **Dynamic Custom Venue Builder**: Enter any journal or conference name (e.g., *Journal of Operations Management*, *Technovation*). Paper Referee gathers live OpenAlex bibliographic evidence (plus Google Search grounding on Gemini) and synthesizes a validated `VenueSpec` together with **4 bespoke domain-specific reviewer personas**, persisted to `data/custom_venues.json`.

5. **Multi-Provider LLM Engine & Unified Entropy Calibration (`providers.py`)**
   - Supports **4 providers** using lightweight runtime dependencies (`google-genai`, `httpx`, `pydantic`) with live `/models` discovery and editable model inputs.
   - On `gemini-decision-1`, Stage 1 evaluates all 70+ screening questions in parallel with **0 output tokens** via the Gemini Decisions API.
   - On all other providers and models, Stage 1 emits normalized 4-class probability distributions $p = (p_0, p_1, p_2, p_3)$ converted via:
     $$\hat{s} = \frac{100}{3}\sum_{k=0}^{3} k\,p_k, \qquad c = 1 + \frac{1}{\ln 4}\sum_{k=0}^{3} p_k \ln(\max(p_k, 10^{-12}))$$

6. **Bilingual English & Korean Experience (`EN | KO` UI & `--lang` CLI)**
   - Switch the entire Web Workbench dynamically between English (`EN`) and Korean (`KO`) from the top bar with preference persistence in `localStorage`.
   - Applies end-to-end to Stage 2 deep review / rebuttal / revision checklist / cover letter generation, online author-guideline lookups, and exported Markdown reports (`--lang en` or `--lang ko` in the CLI).

| Provider | Stage 1 Default | Stage 2 / Synthesis Default | PDF Handling | Key Environment Variable |
| :--- | :--- | :--- | :--- | :--- |
| **Google Gemini** | `gemini-decision-1` | `gemini-4-hydrogen` (`gemini-4-neon`, `gemini-4-carbon`) | Native PDF (`v1beta` Decisions / `v1` Interactions) | `GEMINI_API_KEY` |
| **OpenAI** | `gpt-6-luna` | `gpt-6.2-sol` (`gpt-6.2-astra`, `gpt-6-luna`) | Inline PDF (`file_data`) + strict JSON Schema | `OPENAI_API_KEY` |
| **Anthropic Claude** | `claude-haiku-5-5` | `claude-fable-5-2` (`claude-sonnet-5`, `claude-opus-5-5`) | Native PDF (`document` block) + `anthropic-version: 2026-10-21` | `ANTHROPIC_API_KEY` |
| **OpenAI-Compatible** | `deepseek/deepseek-v4.1-flash` | `qwen/qwen3.8-max` (`z-ai/glm-5.3`, `moonshotai/kimi-k3.1-pro`) | Extracted text + custom Base URL (OpenRouter, Ollama, vLLM) | `OPENAI_COMPATIBLE_API_KEY` |

---

## Installation

Requires Python `>= 3.10`.

```bash
git clone https://github.com/JuHyeong0924/paper-referee.git
cd paper-referee
pip install -e .
```

Copy `.env.example` to `.env` and add at least one provider API key (keys can also be entered per session in the web UI without saving to disk):

```bash
cp .env.example .env
```

```dotenv
GEMINI_API_KEY=
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
OPENAI_COMPATIBLE_API_KEY=
OPENAI_COMPATIBLE_BASE_URL=https://openrouter.ai/api/v1
# Optional: higher daily OpenAlex rate limits
# OPENALEX_API_KEY=
```

---

## Usage

### Web Workbench

```bash
paper-referee serve --host 127.0.0.1 --port 7860
# Or via Python module invocation:
python -m paper_referee serve --host 127.0.0.1 --port 7860
```

Open `http://127.0.0.1:7860` in a browser. Use the **EN | KO** toggle in the top bar to switch interface and output languages, and click **Model Settings** (**모델 설정**) to switch providers, query live `/models`, or configure a custom OpenAI-compatible endpoint (`Ollama`, `vLLM`, `OpenRouter`). Stage 1 results display the **Table & Statistical Consistency Audit** panel alongside citation verification and offer a one-click before/after `.bib` upgrade diff viewer and download whenever upgradable preprints are detected.

### CLI Commands

```bash
# 1. Deterministic manuscript harness, table audit & citation/retraction audit (no LLM key required)
python -m paper_referee audit manuscript.tex --bib refs.bib --venue neurips_icml --lang en --upgrade-bib refs_upgraded.bib --out audit.md
python -m paper_referee audit --arxiv 2305.10601 --venue acl_emnlp --out audit.json

# 2. Standalone arXiv/preprint BibTeX upgrader with JSON diff report
python -m paper_referee upgrade-bib refs.bib --out refs_upgraded.bib --json upgrade_diff.json

# 3. Synthesize and register a custom journal with 4 bespoke reviewer personas
python -m paper_referee add-venue "Journal of Operations Management" --provider gemini

# 4. Run full headless Stage 1 + Stage 2 peer review and export Markdown (--lang en | ko)
python -m paper_referee review paper.pdf --venue ieee_tpami --mode critique --lang en --out review_en.md
python -m paper_referee review paper.pdf --venue scs --mode rebuttal --provider openai --lang ko --out rebuttal_ko.md
```

---

## Project Layout

```text
.
├── LICENSE
├── pyproject.toml
├── requirements.txt
├── .env.example
├── .gitignore
├── README.md
├── README.ko.md
├── figs/
│   ├── referee_overview.png
│   ├── referee_stage1_audit.png
│   └── referee_stage2_review.png
├── src/paper_referee/
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py              # serve, audit, upgrade-bib, add-venue, review subcommands
│   ├── models.py           # Pydantic v2 schemas & entropy calibration math
│   ├── providers.py        # 4-provider LLM engine & live /models discovery
│   ├── venues.py           # Unified Q1 VenueRegistry & dynamic venue synthesizer
│   ├── harness.py          # PDF, arXiv, LaTeX (.tex+.bib), Markdown harness
│   ├── citations.py        # OpenAlex + DataCite + CrossRef + doi.org audit & BibTeX upgrader
│   ├── tables.py           # Deterministic LaTeX/Markdown table & statistical consistency audit
│   ├── openalex.py         # Prior-art context & venue bibliographic grounding
│   ├── workflow.py         # 4-node StateGraph Stage 1 + Stage 2 orchestration
│   ├── exporter.py         # Structured Markdown report exporter
│   ├── presets/
│   │   └── q1_venues.json  # 65 Q1/A* venues, 12 domain panels (48 personas), 18 arXiv categories
│   └── web/
│       ├── app.py          # Flask API & async Stage 2 streaming polling
│       ├── templates/index.html
│       └── static/
│           ├── style.css
│           └── app.js
└── tests/
    ├── test_core_referee.py
    └── test_web_referee.py
```

---

## Testing

```bash
python -u -m unittest discover -s tests -v
```

The 21-test suite covers probability calibration boundaries, unified 65-venue registry persistence, live PDF/LaTeX harness and 4-way citation/retraction auditing, live arXiv preprint-to-published resolution and byte-preserving BibTeX round-trip patching, unit-scaled LaTeX/Markdown table and statistical consistency checks (including one-sided/two-sided Wilcoxon bounds and PDF scope boundaries), CLI `audit --upgrade-bib` and `upgrade-bib`, mocked wire/SSE contract tests for OpenAI, Anthropic (`anthropic-version: 2026-10-21` with zero sampling parameters), and OpenAI-Compatible endpoints, live Gemini 2-tier screening and venue synthesis, Flask REST/async-polling APIs (`POST /api/upgrade_bibtex`), zero-Hangul English Markdown exports, and repository hygiene checks.

---

## License

Released under the [MIT License](LICENSE).
