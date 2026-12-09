"""Unified Q1 venue registry (single JSON catalog + persistent custom venues) and dynamic venue synthesis."""

from __future__ import annotations

from importlib import resources
import json
from pathlib import Path
import re
from typing import Any

from google import genai
import httpx

from .models import (
    CustomVenueSynthesisSchema,
    ProviderConfig,
    ReviewerPersona,
    VenueSpec,
)
from .openalex import fetch_openalex_venue_evidence
from .providers import generate_structured, resolve_api_key

PRESET_FILENAME = "q1_venues.json"


def _slugify_venue_key(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    slug = re.sub(r"_+", "_", slug)
    return slug[:48].rstrip("_") or "venue"


def _make_custom_venue_key(name: str) -> str:
    slug = _slugify_venue_key(name)
    slug = re.sub(r"^(?:custom_)+", "custom_", slug)
    return slug if slug.startswith("custom_") else f"custom_{slug}"


def _load_catalog_json(preset_path: str | Path | None = None) -> dict[str, Any]:
    if preset_path is not None:
        return json.loads(Path(preset_path).read_text(encoding="utf-8"))
    try:
        data_file = resources.files("paper_referee.presets").joinpath(PRESET_FILENAME)
        raw_text = data_file.read_text(encoding="utf-8")
        return json.loads(raw_text)
    except Exception:
        fallback_path = Path(__file__).resolve().parent / "presets" / PRESET_FILENAME
        return json.loads(fallback_path.read_text(encoding="utf-8"))


class VenueRegistry:
    """Manages the unified Q1 venue catalog (`q1_venues.json`), domain personas, and custom venues."""

    def __init__(
        self,
        custom_store_path: str | Path | None = None,
        preset_path: str | Path | None = None,
    ) -> None:
        self._catalog_id: str = "q1_venues"
        self._catalog_data: dict[str, Any] = {}
        self._builtin_venues: dict[str, VenueSpec] = {}
        self._custom_venues: dict[str, VenueSpec] = {}
        self.domain_personas: dict[str, list[ReviewerPersona]] = {}
        self.domain_options: dict[str, str] = {}
        self.domain_labels_ko: dict[str, str] = {}
        self.domain_suggested_venues: dict[str, str] = {}
        self.persona_profile_labels_ko: dict[str, str] = {}
        self.arxiv_categories: dict[str, dict[str, str]] = {}
        self.paper_parts: dict[str, dict[str, str]] = {}
        self.sample_papers: dict[str, dict[str, str]] = {}

        if custom_store_path is None:
            pkg_root = Path(__file__).resolve().parent.parent.parent
            self.custom_store_path = pkg_root / "data" / "custom_venues.json"
        else:
            self.custom_store_path = Path(custom_store_path)

        self._load_catalog(preset_path)
        self._load_custom_venues()

    @property
    def catalog_id(self) -> str:
        return self._catalog_id

    def _load_catalog(self, preset_path: str | Path | None = None) -> None:
        """Load built-in Q1 venues and taxonomy from the unified `q1_venues.json` catalog."""
        data = _load_catalog_json(preset_path)
        self._catalog_id = str(data.get("catalog_id") or "q1_venues")
        self._catalog_data = data
        self._builtin_venues = {}
        for raw_venue in data.get("venues", []):
            spec = VenueSpec.model_validate(raw_venue)
            self._builtin_venues[spec.key] = spec

        self.domain_personas = {}
        for dom_key, plist in (data.get("domain_personas") or {}).items():
            self.domain_personas[dom_key] = [ReviewerPersona.model_validate(p) for p in plist]

        self.domain_options = dict(data.get("domain_options") or {})
        self.domain_labels_ko = dict(data.get("domain_labels_ko") or {})
        self.domain_suggested_venues = dict(data.get("domain_suggested_venues") or {})
        self.persona_profile_labels_ko = dict(data.get("persona_profile_labels_ko") or {})
        self.arxiv_categories = dict(data.get("arxiv_categories") or {})
        self.paper_parts = dict(data.get("paper_parts") or {})
        self.sample_papers = dict(data.get("sample_papers") or {})

    def _load_custom_venues(self) -> None:
        self._custom_venues = {}
        if not self.custom_store_path.is_file():
            return
        try:
            payload = json.loads(self.custom_store_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        items = payload.get("venues", []) if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            return
        for raw in items:
            try:
                spec = VenueSpec.model_validate(raw)
                spec.is_custom = True
                self._custom_venues[spec.key] = spec
            except Exception:
                continue

    def _save_custom_venues(self) -> None:
        self.custom_store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "venues": [v.model_dump() for v in self._custom_venues.values()],
        }
        self.custom_store_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def list_venues(self, *, include_custom: bool = True) -> list[VenueSpec]:
        """Return ordered built-in venues plus optionally all registered custom venues."""
        venues = list(self._builtin_venues.values())
        if include_custom:
            for key, spec in self._custom_venues.items():
                if key in self._builtin_venues:
                    venues = [spec if v.key == key else v for v in venues]
                else:
                    venues.append(spec)
        return venues

    def get_venue(self, key: str) -> VenueSpec:
        """Retrieve a VenueSpec by key (checking custom venues first, then built-in presets)."""
        if key in self._custom_venues:
            return self._custom_venues[key]
        if key in self._builtin_venues:
            return self._builtin_venues[key]
        raise ValueError(f"지원하지 않는 학술지 키입니다: {key}")

    def get_personas_for_venue(self, key: str) -> list[ReviewerPersona]:
        """Return the 4 reviewer personas for `key` (custom synthesized panel if present, else domain panel)."""
        venue = self.get_venue(key)
        if venue.custom_personas:
            return list(venue.custom_personas)
        profile_key = venue.persona_profile or venue.domain
        if profile_key in self.domain_personas:
            return list(self.domain_personas[profile_key])
        if "ml_ai" in self.domain_personas:
            return list(self.domain_personas["ml_ai"])
        first_group = next(iter(self.domain_personas.values()), [])
        return list(first_group)

    def add_custom_venue(
        self,
        venue: VenueSpec,
        personas: list[ReviewerPersona] | None = None,
        *,
        persist: bool = True,
    ) -> VenueSpec:
        """Register and persist a custom VenueSpec with its optional 4 bespoke reviewer personas."""
        data = venue.model_dump()
        raw_key = str(data.get("key") or "").strip()
        if not raw_key:
            base_key = _make_custom_venue_key(venue.name)
        else:
            base_key = _slugify_venue_key(raw_key)
            if base_key == "venue":
                base_key = _make_custom_venue_key(venue.name)
            else:
                base_key = re.sub(r"^(?:custom_)+", "custom_", base_key)
        norm_name = venue.name.strip().lower()
        candidate_key = base_key
        existing = self._custom_venues.get(candidate_key)
        if existing is not None and existing.name.strip().lower() != norm_name:
            suffix = 2
            while True:
                trial = f"{base_key}_{suffix}"
                trial_existing = self._custom_venues.get(trial)
                if trial in self._builtin_venues:
                    suffix += 1
                    continue
                if trial_existing is not None and trial_existing.name.strip().lower() != norm_name:
                    suffix += 1
                    continue
                candidate_key = trial
                break
        data["key"] = candidate_key
        data["is_custom"] = True
        if personas is not None:
            data["custom_personas"] = [p.model_dump() for p in personas]
        enriched = VenueSpec.model_validate(data)
        self._custom_venues[enriched.key] = enriched
        if persist:
            self._save_custom_venues()
        return enriched

    def delete_custom_venue(self, key: str) -> bool:
        """Remove a custom venue by key and update the persistent JSON store."""
        if key not in self._custom_venues:
            return False
        del self._custom_venues[key]
        self._save_custom_venues()
        return True


def _fetch_gemini_scope_snippet(journal_name: str, config: ProviderConfig) -> str:
    """Optional Google Search grounding pass (separate from structured JSON call) for Gemini."""
    try:
        api_key = resolve_api_key(config)
        client = genai.Client(api_key=api_key)
        prompt = (
            f"Summarize the official Aims & Scope, publisher, ISSN, author guidelines URL, "
            f"abstract/manuscript word limits, and typical desk-reject criteria of the academic journal "
            f"or conference '{journal_name}'. Keep it factual and concise (under 250 words)."
        )
        interaction = client.interactions.create(
            model=config.stage2_model or "gemini-4-hydrogen",
            input=prompt,
            tools=[{"type": "google_search"}],
        )
        return (interaction.output_text or "").strip()
    except Exception:
        return ""


def synthesize_custom_venue(
    journal_name: str,
    config: ProviderConfig,
    registry: VenueRegistry | None = None,
    *,
    save: bool = True,
    http_client: httpx.Client | None = None,
) -> VenueSpec:
    """Dynamically synthesize a grounded VenueSpec and 4 bespoke ReviewerPersona objects for any journal."""
    clean_name = journal_name.strip()
    if not clean_name:
        raise ValueError("journal_name must be a non-empty string.")

    # Step 1: Ground in live OpenAlex Sources + top 5 cited recent works
    oa_evidence = fetch_openalex_venue_evidence(clean_name, http_client=http_client)
    evidence_sources: list[str] = []
    if oa_evidence.get("found"):
        evidence_sources.append(f"OpenAlex ({oa_evidence.get('source_id') or 'sources'})")

    # Step 2: Optional separate Google Search grounding call when running on Gemini
    search_summary = ""
    if config.provider == "gemini":
        search_summary = _fetch_gemini_scope_snippet(clean_name, config)
        if search_summary:
            evidence_sources.append("Google Search Grounding")

    # Step 3: Structured synthesis via the configured provider
    suggested_key = _make_custom_venue_key(oa_evidence.get("display_name") or clean_name)
    prompt_parts = [
        f"Synthesize a rigorous academic peer-review VenueSpec and EXACTLY 4 bespoke, distinct ReviewerPersona profiles for: '{clean_name}'.",
        f"Use `key`: '{suggested_key}', `is_custom`: true.",
        "",
        "=== OPENALEX VERIFIED VENUE EVIDENCE ===",
        json.dumps(oa_evidence, ensure_ascii=False, indent=2),
    ]
    if search_summary:
        prompt_parts.extend(
            [
                "",
                "=== ONLINE GUIDELINES SUMMARY ===",
                search_summary,
            ]
        )
    prompt_parts.extend(
        [
            "",
            "=== STRICT REQUIREMENTS ===",
            "1. Ground `publisher`, `issn`, `author_guidelines_url`, `scope_summary`, `desk_reject_triggers`, and `review_style_notes` in the verified evidence above. Never fabricate an ISSN.",
            "2. Set realistic `word_limit_min` (e.g. 5000-7000), `word_limit_max` (e.g. 9000-12000), and `abstract_word_limit` (e.g. 200-300).",
            "3. Set `criteria_weights` across `novelty`, `methodology`, `empirical_rigor`, `clarity`, `reproducibility` summing to 1.0.",
            "4. Produce EXACTLY 4 distinct domain-specialized `personas` in `personas` with IDs: `rev_1_theory`, `rev_2_empirical`, `rev_3_impact`, `rev_4_clarity`.",
            "   Each persona must have a specific domain-grounded `name`, `role`, `focus`, `strictness` ('strict' | 'balanced' | 'constructive'), rich `system_prompt`, and 2-3 `rubric_questions`.",
            "5. Leave `venue.custom_personas` empty (`[]`); place the 4 personas inside top-level `personas`.",
        ]
    )

    synthesized = generate_structured(
        "\n".join(prompt_parts),
        CustomVenueSynthesisSchema,
        config,
        system_prompt=(
            "You are an academic editorial systems architect. Synthesize factual, grounded journal review rubrics "
            "and domain-expert reviewer panels strictly matching the requested JSON schema."
        ),
        http_client=http_client,
    )

    # Step 4: Merge verified OpenAlex metadata where available and attach the 4 bespoke personas
    venue_dict = synthesized.venue.model_dump()
    raw_synth_key = str(venue_dict.get("key") or "").strip()
    synth_slug = _slugify_venue_key(raw_synth_key) if raw_synth_key else "venue"
    if synth_slug == "venue":
        venue_dict["key"] = suggested_key
    else:
        venue_dict["key"] = re.sub(r"^(?:custom_)+", "custom_", synth_slug)
    venue_dict["is_custom"] = True
    if oa_evidence.get("found"):
        if not venue_dict.get("publisher") and oa_evidence.get("host_organization_name"):
            venue_dict["publisher"] = oa_evidence["host_organization_name"]
        if not venue_dict.get("issn") and oa_evidence.get("issn_l"):
            venue_dict["issn"] = oa_evidence["issn_l"]
        if not venue_dict.get("author_guidelines_url") and oa_evidence.get("homepage_url"):
            venue_dict["author_guidelines_url"] = oa_evidence["homepage_url"]
        if not venue_dict.get("name") and oa_evidence.get("display_name"):
            venue_dict["name"] = oa_evidence["display_name"]
    for _meta_field in ("publisher", "issn", "name", "short_name"):
        raw_val = str(venue_dict.get(_meta_field) or "").strip()
        venue_dict[_meta_field] = re.sub(r"\s*[;,|]+\s*$", "", raw_val).strip(" ;,|")
    venue_dict["evidence_source"] = " + ".join(evidence_sources) if evidence_sources else f"LLM Synthesis ({config.provider})"
    if not venue_dict.get("category"):
        venue_dict["category"] = "사용자 정의 저널 (Custom)"

    # Normalize persona IDs to guarantee uniqueness across all 4 synthesized reviewers
    canonical_ids = ("rev_1_theory", "rev_2_empirical", "rev_3_impact", "rev_4_clarity")
    normalized_personas: list[ReviewerPersona] = []
    seen_ids: set[str] = set()
    for idx, persona in enumerate(synthesized.personas):
        pdata = persona.model_dump()
        pid = str(pdata.get("id") or "").strip()
        if not pid or pid in seen_ids:
            preferred = canonical_ids[idx] if idx < len(canonical_ids) else ""
            if preferred and preferred not in seen_ids:
                pid = preferred
            else:
                pid = next(
                    (c for c in canonical_ids if c not in seen_ids),
                    f"rev_{idx + 1}",
                )
                while pid in seen_ids:
                    pid = f"{pid}_alt"
        seen_ids.add(pid)
        pdata["id"] = pid
        normalized_personas.append(ReviewerPersona.model_validate(pdata))

    venue_dict["custom_personas"] = [p.model_dump() for p in normalized_personas]
    enriched_venue = VenueSpec.model_validate(venue_dict)

    if save and registry is not None:
        return registry.add_custom_venue(enriched_venue, normalized_personas, persist=True)
    return enriched_venue
