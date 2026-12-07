"""Paper Referee: 2-Tier multi-provider academic peer review and citation auditing package."""

from __future__ import annotations

__version__ = "1.0.0"

from .citations import audit_citations, parse_bibtex_entries, parse_text_references
from .exporter import export_review_markdown, format_citation_audit_markdown, format_stage1_markdown_blocks
from .harness import download_arxiv_pdf, inspect_manuscript_harness, load_manuscript
from .models import (
    ArxivRecommendation,
    CitationAuditItem,
    CitationAuditReport,
    CitationEntry,
    CustomVenueSynthesisSchema,
    HarnessReport,
    ManuscriptBundle,
    ProviderConfig,
    RelatedPaper,
    ReviewerPersona,
    STAGE2_ACTION_MODES,
    Stage1CriterionScore,
    Stage1PartScore,
    Stage1Report,
    Stage1ReviewerScore,
    VenueFitScore,
    VenueSpec,
    probs_to_score_and_confidence,
)
from .openalex import fetch_openalex_related_context, fetch_openalex_venue_evidence
from .providers import (
    ANTHROPIC_API_VERSION,
    PROVIDER_CATALOG,
    evaluate_stage1_questions,
    fetch_online_guidelines,
    generate_structured,
    list_available_models,
    resolve_api_key,
    stream_text_feedback,
)
from .venues import VenueRegistry, synthesize_custom_venue
from .workflow import (
    CompiledGraph,
    StateGraph,
    build_review_graph,
    build_stage1_questions,
    format_shared_context,
    run_stage1_screening,
    stream_stage2_review,
)

__all__ = [
    "__version__",
    "ANTHROPIC_API_VERSION",
    "PROVIDER_CATALOG",
    "STAGE2_ACTION_MODES",
    "ArxivRecommendation",
    "CitationAuditItem",
    "CitationAuditReport",
    "CitationEntry",
    "CompiledGraph",
    "CustomVenueSynthesisSchema",
    "HarnessReport",
    "ManuscriptBundle",
    "ProviderConfig",
    "RelatedPaper",
    "ReviewerPersona",
    "Stage1CriterionScore",
    "Stage1PartScore",
    "Stage1Report",
    "Stage1ReviewerScore",
    "StateGraph",
    "VenueFitScore",
    "VenueRegistry",
    "VenueSpec",
    "audit_citations",
    "build_review_graph",
    "build_stage1_questions",
    "download_arxiv_pdf",
    "evaluate_stage1_questions",
    "export_review_markdown",
    "fetch_online_guidelines",
    "fetch_openalex_related_context",
    "fetch_openalex_venue_evidence",
    "format_citation_audit_markdown",
    "format_shared_context",
    "format_stage1_markdown_blocks",
    "generate_structured",
    "inspect_manuscript_harness",
    "list_available_models",
    "load_manuscript",
    "parse_bibtex_entries",
    "parse_text_references",
    "probs_to_score_and_confidence",
    "resolve_api_key",
    "run_stage1_screening",
    "stream_stage2_review",
    "stream_text_feedback",
    "synthesize_custom_venue",
]
