"""Pydantic v2 data models and calibrated scoring math for Paper Referee."""

from __future__ import annotations

import math
from typing import Any, Literal, Optional, Sequence

from pydantic import BaseModel, Field, field_validator

ProviderType = Literal["gemini", "openai", "anthropic", "openai_compatible"]
ManuscriptSourceType = Literal["pdf", "latex", "markdown", "arxiv"]
CitationAuditStatus = Literal["verified", "retracted", "metadata_mismatch", "unverified"]
TableAuditIssueType = Literal[
    "bold_mismatch",
    "underline_mismatch",
    "missing_dispersion",
    "impossible_significance",
    "text_table_mismatch",
]
ComplianceIssueType = Literal[
    "pdf_metadata_leak",
    "non_anonymous_url",
    "author_block_leak",
    "acknowledgment_or_grant_leak",
    "self_citation_phrasing",
    "undefined_citation_key",
    "uncited_bib_entry",
    "broken_latex_ref",
    "duplicate_latex_label",
    "duplicate_bib_entry",
]

DEFAULT_CRITERIA_WEIGHTS: dict[str, float] = {
    "novelty": 0.25,
    "methodology": 0.25,
    "empirical_rigor": 0.25,
    "clarity": 0.15,
    "reproducibility": 0.10,
}

VERDICT_LEVELS: list[str] = [
    "Reject (불합격): Fundamental flaws in logic, missing core evidence, or clear scope mismatch with the venue.",
    "Major Revision (수정 후 재심사): Promising topic, but requires substantial new experiments, theoretical fixes, or restructuring before acceptance.",
    "Minor Revision (수정 후 게재): Sound core contribution and experiments; only targeted clarifications, visual polish, or limitation details are needed.",
    "Accept (게재): Exceeds venue standards in originality, empirical rigor, clarity, and domain fit with minimal changes needed.",
]

VERDICT_SHORT_EN: dict[int, str] = {
    0: "Reject",
    1: "Major Revision",
    2: "Minor Revision",
    3: "Accept",
}

VERDICT_SHORT_KO: dict[int, str] = {
    0: "불합격 (Reject)",
    1: "수정 후 재심사 (Major Revision)",
    2: "수정 후 게재 (Minor Revision)",
    3: "게재 (Accept)",
}

PART_SCORE_LEVELS: list[str] = [
    "Critical Weakness (매우 미흡): Missing essential elements or contains serious logical/empirical gaps.",
    "Needs Revision (보완 필요): Basic structure exists but noticeable weaknesses or missing details undermine persuasiveness.",
    "Solid (양호): Clear, competent, and well-supported with only minor room for refinement.",
    "Strong (매우 우수): Thorough, crystal-clear, and publication-ready standard for top venues.",
]

STAGE2_ACTION_MODES: dict[str, dict[str, str]] = {
    "critique": {
        "label": "심층 심사 리포트 (Area Chair)",
        "short_label": "심층 리뷰",
        "description": "취약 파트 근거 인용, 학술지 기준 감점 요인, 예상 공격 질문 3개, 수정 액션 3개를 제시합니다.",
    },
    "rebuttal": {
        "label": "저자 반박 서한 초안 (Rebuttal Letter)",
        "short_label": "Rebuttal 초안",
        "description": "4인 리뷰어의 핵심 우려와 취약 파트를 겨냥한 영문 대응 서한 초안과 국문 설득 전략을 작성합니다.",
    },
    "checklist": {
        "label": "투고 전 수정 체크리스트 (Revision Plan)",
        "short_label": "수정 체크리스트",
        "description": "P0·P1·P2 우선순위별 체크박스, 보강 실험 설계, 표·그림·단어 수 및 링크·인용 재현성 수정 계획을 생성합니다.",
    },
    "cover_letter": {
        "label": "투고 커버 레터 및 대응 전략 (Cover Letter)",
        "short_label": "Cover Letter",
        "description": "목표 학술지 편집장 대상 영문 커버 레터와 핵심 기여 요약, 예상 데스크 리젝트 방어 논리를 작성합니다.",
    },
}

STAGE2_ACTION_MODES_EN: dict[str, dict[str, str]] = {
    "critique": {
        "label": "Deep Peer Review (Area Chair)",
        "short_label": "Deep Review",
        "description": "Synthesizes manuscript evidence, venue risk factors, tough reviewer questions, and prioritized revision actions.",
    },
    "rebuttal": {
        "label": "Author Rebuttal Letter",
        "short_label": "Rebuttal Draft",
        "description": "Drafts a point-by-point academic response letter addressing panel concerns and weakest manuscript sections.",
    },
    "checklist": {
        "label": "Pre-Submission Revision Checklist",
        "short_label": "Revision Checklist",
        "description": "Generates a prioritized P0/P1/P2 Markdown checklist covering experiments, formatting, labels, URLs, and citations.",
    },
    "cover_letter": {
        "label": "Submission Cover Letter & Strategy",
        "short_label": "Cover Letter",
        "description": "Drafts an Editor-in-Chief cover letter highlighting core contributions, venue scope fit, and desk-screening points.",
    },
    "persona": {
        "label": "Specialist Persona Review",
        "short_label": "Persona Review",
        "description": "Simulates independent deep reviews from each selected specialist reviewer persona.",
    },
}

PART_LABELS_EN: dict[str, str] = {
    "part_1_problem": "Part 1 · Abstract & Problem Framing",
    "part_2_novelty": "Part 2 · Novelty & Prior-Art Differentiation",
    "part_3_method": "Part 3 · Methodology & Mathematical Rigor",
    "part_4_experiments": "Part 4 · Experimental Design, Tables & Figures",
    "part_5_limitations": "Part 5 · Limitations & Reproducibility",
}

DOMAIN_LABELS_EN: dict[str, str] = {
    "ai_ml": "AI, Machine Learning & RL",
    "bio_medical": "Biomedicine & Healthcare",
    "cv_multimodal": "Computer Vision & Multimodal",
    "nlp_llm": "NLP, LLMs & Agents",
    "other": "Other Related Disciplines",
    "systems_robotics": "Computer Systems & Robotics",
    "transport_its": "Intelligent Transportation & ITS",
    "transport_logistics": "Logistics, Supply Chain & Routing",
    "urban_sustainability": "Sustainable Cities, EVs & Decarbonization",
    "software_systems_security": "Software, Data Systems & Security",
    "economics_is_policy": "Information Systems, Policy & Economics",
    "safety_reliability": "Safety, Reliability & Risk Engineering",
}

PERSONA_PROFILE_LABELS_EN: dict[str, str] = {
    "policy_governance": "Transport Policy & Econometrics Panel",
    "traffic_its": "Traffic Flow, Autonomous Driving & ITS Panel",
    "urban_environment": "Urban Decarbonization & Sustainability Panel",
    "energy_grid": "Power Systems & Energy Grid Panel",
    "or_optimization": "Mathematical Optimization & OR Panel",
    "ml_ai": "Machine Learning & Applied AI Panel",
    "nlp_agent": "NLP & LLM Agents Panel",
    "nature_multidisciplinary": "High-Impact Multidisciplinary Science Panel",
    "cv_robotics": "Computer Vision, Robotics & Control Panel",
    "systems_se": "Data Systems, Software & Security Panel",
    "biomed_health": "Biomedicine, Clinical AI & Digital Health Panel",
    "safety_reliability": "Reliability Engineering & System Safety Panel",
}

CATEGORY_LABELS_EN: dict[str, str] = {
    "교통 · 모빌리티 · 물류": "Transportation, Mobility & Logistics",
    "데이터사이언스 · 소프트웨어 · 시스템 · 보안": "Data Science, Software, Systems & Security",
    "도시 · 환경 · 지속가능성": "Cities, Environment & Sustainability",
    "산업공학 · 운용과학 · 경영과학": "Industrial Engineering, OR & Management Science",
    "안전 · 신뢰성 · 리스크 공학": "Safety, Reliability & Risk Engineering",
    "에너지 · 전력 · 제어공학": "Energy, Power Systems & Control",
    "의생명 · 디지털 헬스": "Biomedicine & Digital Health",
    "자연어처리 · 정보검색 · 웹": "NLP, Information Retrieval & Web",
    "정보시스템 · 기술정책 · 경제": "Information Systems, Tech Policy & Economics",
    "종합 과학 · 융합 최상위": "Multidisciplinary Science",
    "컴퓨터과학 · AI · 기계학습": "Computer Science, AI & Machine Learning",
    "컴퓨터비전 · 로보틱스": "Computer Vision & Robotics",
    "사용자 정의 저널 (Custom)": "Custom Venues",
    "직접 추가한 학술지": "Custom Venues",
    "기타": "Other",
}


def probs_to_score_and_confidence(probs: Sequence[float]) -> tuple[float, float]:
    """Convert a 4-class probability distribution into a 0-100 expected score and [0, 1] confidence.

    Formula:
        s_hat = (100 / 3) * sum_{k=0}^{3} k * p_k
        c     = clamp(1 + (1 / ln(4)) * sum_{k=0}^{3} p_k * ln(max(p_k, 1e-12)), 0.0, 1.0)
    """
    if len(probs) != 4:
        raise ValueError(f"Expected exactly 4 class probabilities, got {len(probs)}.")

    floats = [float(v) for v in probs]
    if any(not math.isfinite(v) for v in floats):
        norm = [0.25, 0.25, 0.25, 0.25]
    else:
        clamped = [max(0.0, v) for v in floats]
        total = sum(clamped)
        if total <= 0.0 or not math.isfinite(total):
            norm = [0.25, 0.25, 0.25, 0.25]
        else:
            norm = [v / total for v in clamped]

    expected_0_3 = sum(k * p for k, p in enumerate(norm))
    score_100 = (100.0 / 3.0) * expected_0_3
    score_100 = max(0.0, min(100.0, score_100))

    entropy_term = sum(p * math.log(max(p, 1e-12)) for p in norm)
    confidence = 1.0 + (entropy_term / math.log(4.0))
    confidence = max(0.0, min(1.0, confidence))

    if abs(score_100) < 1e-12:
        score_100 = 0.0
    if abs(confidence) < 1e-12:
        confidence = 0.0
    if abs(1.0 - confidence) < 1e-12:
        confidence = 1.0

    return float(score_100), float(confidence)


class ProviderConfig(BaseModel):
    """Runtime model provider configuration for Stage 1 screening and Stage 2 deep review."""

    provider: ProviderType = "gemini"
    stage1_model: str = "gemini-decision-1"
    stage2_model: str = "gemini-4-hydrogen"
    api_key: Optional[str] = None
    base_url: Optional[str] = None


class ReviewerPersona(BaseModel):
    """Domain-specialized reviewer persona used in Stage 1 and Stage 2 peer evaluation."""

    id: str
    name: str
    role: str
    focus: str
    strictness: str = "strict"
    system_prompt: str
    rubric_questions: list[str] = Field(default_factory=list)


class VenueSpec(BaseModel):
    """Target journal or conference specification including scope, limits, and reviewer panel."""

    key: str
    name: str
    short_name: str
    domain: str
    category: str = ""
    persona_profile: str = ""
    publisher: str = ""
    issn: str = ""
    scope_summary: str
    mismatch_examples: str = ""
    word_limit_min: int = 4000
    word_limit_max: int = 10000
    abstract_word_limit: int = 250
    criteria_weights: dict[str, float] = Field(
        default_factory=lambda: dict(DEFAULT_CRITERIA_WEIGHTS)
    )
    desk_reject_triggers: list[str] = Field(default_factory=list)
    review_style_notes: str = ""
    author_guidelines_url: str = ""
    custom_personas: list[ReviewerPersona] = Field(default_factory=list)
    is_custom: bool = False
    evidence_source: str = ""

    @field_validator("word_limit_min", "word_limit_max", "abstract_word_limit")
    @classmethod
    def _non_negative_limit(cls, value: int) -> int:
        if value < 0:
            raise ValueError("Word limit must be non-negative.")
        return value


class CustomVenueSynthesisSchema(BaseModel):
    """Structured LLM output schema for synthesizing a grounded custom venue + 4 bespoke personas."""

    venue: VenueSpec
    personas: list[ReviewerPersona]

    @field_validator("personas")
    @classmethod
    def _exactly_four_personas(cls, value: list[ReviewerPersona]) -> list[ReviewerPersona]:
        if len(value) != 4:
            raise ValueError(
                f"Custom venue synthesis must produce exactly 4 reviewer personas, got {len(value)}."
            )
        return value


class CitationEntry(BaseModel):
    """Single bibliographic citation extracted from BibTeX, LaTeX, or PDF/Markdown text."""

    key: str = ""
    raw_text: str = ""
    title: str = ""
    authors: list[str] = Field(default_factory=list)
    year: Optional[int] = None
    doi: Optional[str] = None
    arxiv_id: Optional[str] = None
    venue: str = ""
    source: Literal["bibtex", "text", "latex"] = "text"


class PublishedUpgradeMatch(BaseModel):
    """Confirmed peer-reviewed published counterpart for an arXiv/preprint citation."""

    published_doi: str
    published_title: str = ""
    published_venue: str = ""
    published_year: Optional[int] = None
    entry_type: Literal["article", "inproceedings"] = "article"
    volume: str = ""
    issue: str = ""
    pages: str = ""
    publisher: str = ""
    title_similarity: float = 0.0
    author_overlap: float = 0.0
    source: str = ""


class BibtexUpgradeDiff(BaseModel):
    """Before/after diff for a single BibTeX entry upgraded from preprint to published version."""

    key: str
    old_entry_type: str
    new_entry_type: str
    arxiv_id: str = ""
    published_doi: str
    published_venue: str
    published_year: Optional[int] = None
    before_bib: str
    after_bib: str


class CitationAuditItem(BaseModel):
    """Verification outcome for a single extracted citation against OpenAlex and CrossRef."""

    entry: CitationEntry
    status: CitationAuditStatus
    matched_title: str = ""
    matched_doi: str = ""
    matched_year: Optional[int] = None
    matched_source: str = ""
    title_similarity: float = 0.0
    is_retracted: bool = False
    reason: str = ""
    published_upgrade: Optional[PublishedUpgradeMatch] = None


class CitationAuditReport(BaseModel):
    """Aggregated citation existence, metadata consistency, and retraction audit report."""

    total_extracted: int = 0
    total_checked: int = 0
    verified_count: int = 0
    retracted_count: int = 0
    metadata_mismatch_count: int = 0
    unverified_count: int = 0
    skipped_count: int = 0
    upgradable_count: int = 0
    items: list[CitationAuditItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    warnings_en: list[str] = Field(default_factory=list)


class TableAuditIssue(BaseModel):
    """Single deterministic table or statistical consistency diagnostic."""

    table_id: str
    issue_type: TableAuditIssueType
    severity: Literal["warning", "error"] = "warning"
    column: str = ""
    row: str = ""
    detail_ko: str
    detail_en: str


class TableAuditSummary(BaseModel):
    """Compact structural summary of a single parsed manuscript table."""

    table_id: str
    caption: str = ""
    row_count: int = 0
    col_count: int = 0
    numeric_cols: list[str] = Field(default_factory=list)
    has_dispersion: bool = False


class TableAuditReport(BaseModel):
    """Aggregated deterministic manuscript table and statistical consistency audit report."""

    source_type: str = "pdf"
    format_limited: bool = False
    tables_parsed: int = 0
    tables_audited: int = 0
    issue_count: int = 0
    bold_mismatch_count: int = 0
    underline_mismatch_count: int = 0
    missing_dispersion_count: int = 0
    impossible_significance_count: int = 0
    text_table_mismatch_count: int = 0
    tables: list[TableAuditSummary] = Field(default_factory=list)
    issues: list[TableAuditIssue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    warnings_en: list[str] = Field(default_factory=list)


class ComplianceIssue(BaseModel):
    """Single deterministic double-blind anonymity or LaTeX/BibTeX cross-reference diagnostic."""

    issue_type: ComplianceIssueType
    category: Literal["anonymity", "crossref"]
    severity: Literal["warning", "error"] = "warning"
    target: str = ""
    detail_ko: str
    detail_en: str


class ComplianceAuditReport(BaseModel):
    """Aggregated double-blind anonymity and LaTeX/BibTeX cross-reference integrity audit report."""

    double_blind_checked: bool = True
    issue_count: int = 0
    anonymity_issue_count: int = 0
    crossref_issue_count: int = 0
    undefined_cite_keys: list[str] = Field(default_factory=list)
    uncited_bib_keys: list[str] = Field(default_factory=list)
    broken_ref_labels: list[str] = Field(default_factory=list)
    duplicate_labels: list[str] = Field(default_factory=list)
    duplicate_bib_pairs: list[tuple[str, str]] = Field(default_factory=list)
    issues: list[ComplianceIssue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    warnings_en: list[str] = Field(default_factory=list)


class ManuscriptBundle(BaseModel):
    """Normalized manuscript representation loaded from PDF, LaTeX, Markdown, or arXiv."""

    source_type: ManuscriptSourceType
    title: str = "Untitled Paper"
    abstract: str = ""
    full_text: str = ""
    raw_pdf_bytes: Optional[bytes] = Field(default=None, exclude=True)
    filename: str = ""
    arxiv_id: Optional[str] = None
    bibtex_text: str = ""
    latex_source: str = ""
    page_count: int = 0
    file_size_mb: float = 0.0
    sections: dict[str, str] = Field(default_factory=dict)
    citations: list[CitationEntry] = Field(default_factory=list)
    latex_labels: list[str] = Field(default_factory=list)
    latex_refs: list[str] = Field(default_factory=list)
    pdf_metadata: dict[str, str] = Field(default_factory=dict)
    latex_cite_keys: list[str] = Field(default_factory=list)
    latex_has_nocite_star: bool = False
    latex_duplicate_labels: list[str] = Field(default_factory=list)
    latex_author_raw: str = ""
    latex_docclass_opts: str = ""


class HarnessReport(BaseModel):
    """Deterministic pre-LLM manuscript audit report."""

    valid_input: bool = True
    valid_pdf: bool = False
    source_type: str = "pdf"
    file_size_mb: float = 0.0
    page_count: int = 0
    extracted_title: str = ""
    abstract_snippet: str = ""
    abstract_word_count: int = 0
    abstract_max_words: int = 250
    abstract_exceeded: bool = False
    total_word_count: int = 0
    body_word_count: int = 0
    recommended_word_range: tuple[int, int] = (4000, 10000)
    word_count_status: str = "적정 범위"
    section_word_counts: dict[str, int] = Field(default_factory=dict)
    unreferenced_labels: list[str] = Field(default_factory=list)
    external_urls: list[str] = Field(default_factory=list)
    external_url_status: dict[str, str] = Field(default_factory=dict)
    citation_audit: CitationAuditReport = Field(default_factory=CitationAuditReport)
    table_audit: TableAuditReport = Field(default_factory=TableAuditReport)
    compliance_audit: ComplianceAuditReport = Field(default_factory=ComplianceAuditReport)
    warnings: list[str] = Field(default_factory=list)


class SectionRevisionDelta(BaseModel):
    """Per-section word count and textual change ratio delta between v1 and v2 manuscripts."""

    section: str
    words_before: int = 0
    words_after: int = 0
    word_delta: int = 0
    change_ratio: float = 0.0


class ScoreItemDelta(BaseModel):
    """Before/after Stage 1 score delta for a single reviewer persona or manuscript part."""

    key: str
    label: str
    label_en: str = ""
    score_before: float = 0.0
    score_after: float = 0.0
    score_delta: float = 0.0


class RevisionDiffReport(BaseModel):
    """Deterministic v1 vs v2 manuscript revision delta, issue resolution, and optional Stage 1 score shift."""

    venue_key: str
    venue_name: str
    base_title: str
    revised_title: str
    base_filename: str = ""
    revised_filename: str = ""
    abstract_words_before: int = 0
    abstract_words_after: int = 0
    abstract_word_delta: int = 0
    body_words_before: int = 0
    body_words_after: int = 0
    body_word_delta: int = 0
    word_status_before: str = "적정 범위"
    word_status_after: str = "적정 범위"
    overall_change_ratio: float = 0.0
    section_deltas: list[SectionRevisionDelta] = Field(default_factory=list)
    resolved_issues: list[str] = Field(default_factory=list)
    resolved_issues_en: list[str] = Field(default_factory=list)
    persisting_issues: list[str] = Field(default_factory=list)
    persisting_issues_en: list[str] = Field(default_factory=list)
    new_issues: list[str] = Field(default_factory=list)
    new_issues_en: list[str] = Field(default_factory=list)
    added_citations: list[str] = Field(default_factory=list)
    removed_citations: list[str] = Field(default_factory=list)
    upgraded_citations: list[str] = Field(default_factory=list)
    has_stage1_delta: bool = False
    overall_score_before: Optional[float] = None
    overall_score_after: Optional[float] = None
    overall_score_delta: Optional[float] = None
    desk_pass_before: Optional[float] = None
    desk_pass_after: Optional[float] = None
    desk_pass_delta: Optional[float] = None
    verdict_before: str = ""
    verdict_after: str = ""
    verdict_before_ko: str = ""
    verdict_after_ko: str = ""
    reviewer_deltas: list[ScoreItemDelta] = Field(default_factory=list)
    part_deltas: list[ScoreItemDelta] = Field(default_factory=list)
    base_harness: HarnessReport
    revised_harness: HarnessReport


class RelatedPaper(BaseModel):
    """Peer-reviewed scholarly prior art fetched from OpenAlex."""

    work_id: str
    title: str
    published: str = ""
    venue: str = ""
    summary: str = ""
    cited_by_count: int = 0
    doi: str = ""


class Stage1CriterionScore(BaseModel):
    """Rubric-criterion score in Stage 1 evaluation."""

    key: str
    label: str
    score: float
    raw_score_0_3: float = 0.0
    confidence: float = 0.0
    weight: float = 0.0
    probabilities: dict[str, float] = Field(default_factory=dict)


class Stage1ReviewerScore(BaseModel):
    """Blind reviewer persona verdict score in Stage 1 evaluation."""

    id: str
    name: str
    role: str
    focus: str = ""
    score: float
    raw_score_0_3: float = 0.0
    top_verdict_idx: int = 0
    top_verdict_label: str = ""
    confidence: float = 0.0
    probabilities: dict[str, float] = Field(default_factory=dict)


class Stage1PartScore(BaseModel):
    """Paper-section part score in Stage 1 evaluation."""

    key: str
    label: str
    score: float
    raw_score_0_3: float = 0.0
    confidence: float = 0.0
    probabilities: dict[str, float] = Field(default_factory=dict)


class ArxivRecommendation(BaseModel):
    """Official arXiv primary/cross-list subject category recommendation."""

    code: str
    name: str
    label_ko: str = ""
    prob: float = 0.0
    confidence: float = 0.0
    is_primary: bool = False


class VenueFitScore(BaseModel):
    """Simultaneous scope-fit probability for a registered venue."""

    venue_key: str
    venue_name: str
    short_name: str = ""
    category: str = ""
    fit_prob: float = 0.0
    confidence: float = 0.0
    is_selected: bool = False


class Stage1Report(BaseModel):
    """Full Stage 1 calibrated screening report returned by workflow.run_stage1_screening."""

    venue_key: str
    venue_name: str
    persona_profile: str = ""
    persona_profile_label: str = ""
    provider: str = "gemini"
    stage1_model: str = "gemini-decision-1"
    overall_score: float
    mean_reviewer_raw_score: float = 0.0
    confidence: float = 0.0
    verdict: str
    verdict_idx: int = 0
    verdict_label_ko: str = ""
    binary_pass: bool = False
    binary_pass_label: str = ""
    desk_pass_prob: float = 0.0
    venue_scope_fit_prob: float = 0.0
    scope_mismatch: bool = False
    scope_message: str = ""
    detected_domain_code: str = ""
    detected_domain_label: str = ""
    avg_verdict_probs: dict[str, float] = Field(default_factory=dict)
    reviewer_disagreement_std: float = 0.0
    criteria_scores: list[Stage1CriterionScore] = Field(default_factory=list)
    reviewer_scores: list[Stage1ReviewerScore] = Field(default_factory=list)
    part_scores: list[Stage1PartScore] = Field(default_factory=list)
    weakest_parts: list[Stage1PartScore] = Field(default_factory=list)
    arxiv_primary: Optional[ArxivRecommendation] = None
    arxiv_cross_lists: list[ArxivRecommendation] = Field(default_factory=list)
    arxiv_recommendations: list[ArxivRecommendation] = Field(default_factory=list)
    all_venue_fits: list[VenueFitScore] = Field(default_factory=list)
    recommended_venues: list[VenueFitScore] = Field(default_factory=list)
    suggested_venue: str = ""
    harness_report: HarnessReport
    related_papers: list[RelatedPaper] = Field(default_factory=list)
    loop_triggered: bool = False
    loop_reason: str = ""
    loop_delta: dict[str, Any] = Field(default_factory=dict)
    passes_run: int = 1
    stage1_elapsed_sec: float = 0.0
    question_count: int = 0
    usage: dict[str, Any] = Field(default_factory=dict)
    trace_log: list[str] = Field(default_factory=list)
