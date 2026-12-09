"""Core verification suite for Paper Referee."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import httpx
from pydantic import BaseModel, ValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from paper_referee import (  # noqa: E402
    ANTHROPIC_API_VERSION,
    PROVIDER_CATALOG,
    CustomVenueSynthesisSchema,
    ProviderConfig,
    ReviewerPersona,
    Stage1PartScore,
    Stage1Report,
    Stage1ReviewerScore,
    VenueRegistry,
    VenueSpec,
    audit_and_upgrade_bibtex,
    audit_citations,
    audit_manuscript_compliance,
    audit_manuscript_tables,
    build_stage1_questions,
    compare_manuscript_revisions,
    compute_author_overlap,
    export_review_markdown,
    extract_reviewer_points,
    format_compliance_audit_markdown,
    format_revision_diff_markdown,
    format_table_audit_markdown,
    generate_structured,
    inspect_manuscript_harness,
    list_available_models,
    load_manuscript,
    parse_bibtex_entries,
    probs_to_score_and_confidence,
    run_stage1_screening,
    stream_rebuttal_verification,
    stream_stage2_review,
    stream_text_feedback,
    synthesize_custom_venue,
    upgrade_bibtex_text,
)
from paper_referee.citations import _guess_title_from_reference  # noqa: E402
from paper_referee.openalex import resolve_openalex_api_key, with_openalex_api_key  # noqa: E402
from paper_referee.providers import evaluate_stage1_questions  # noqa: E402


class _TinyReviewSchema(BaseModel):
    summary: str
    score: float
    accept: bool


class TestCoreReferee(unittest.TestCase):
    arxiv_bundle = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.arxiv_bundle = load_manuscript(arxiv_id="2305.10601", timeout=30.0)

    # ------------------------------------------------------------------
    # 1. Exact Mathematical Boundary Tests
    # ------------------------------------------------------------------
    def test_01_probs_to_score_and_confidence_boundaries(self) -> None:
        s_max, c_max = probs_to_score_and_confidence([0.0, 0.0, 0.0, 1.0])
        self.assertAlmostEqual(s_max, 100.0, places=6)
        self.assertAlmostEqual(c_max, 1.0, places=6)

        s_min, c_min = probs_to_score_and_confidence([1.0, 0.0, 0.0, 0.0])
        self.assertAlmostEqual(s_min, 0.0, places=6)
        self.assertAlmostEqual(c_min, 1.0, places=6)

        s_unif, c_unif = probs_to_score_and_confidence([0.25, 0.25, 0.25, 0.25])
        self.assertAlmostEqual(s_unif, 50.0, places=6)
        self.assertAlmostEqual(c_unif, 0.0, places=6)

        # Unnormalized vector [0, 2, 2, 0] -> [0, 0.5, 0.5, 0] -> score=50.0, conf=0.5
        s_unnorm, c_unnorm = probs_to_score_and_confidence([0.0, 2.0, 2.0, 0.0])
        self.assertAlmostEqual(s_unnorm, 50.0, places=6)
        self.assertAlmostEqual(c_unnorm, 0.5, places=6)

        # All-zero vector gracefully falls back to uniform
        s_zero, c_zero = probs_to_score_and_confidence([0.0, 0.0, 0.0, 0.0])
        self.assertAlmostEqual(s_zero, 50.0, places=6)
        self.assertAlmostEqual(c_zero, 0.0, places=6)

        with self.assertRaises(ValueError):
            probs_to_score_and_confidence([0.5, 0.5])

    # ------------------------------------------------------------------
    # 2. Unified Q1 VenueRegistry & Custom Venue Persistence
    # ------------------------------------------------------------------
    def test_02_venue_registry_catalog_and_custom_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = Path(tmpdir) / "custom_venues.json"

            q1_reg = VenueRegistry(custom_store_path=store_path)
            builtin_venues = q1_reg.list_venues()
            self.assertEqual(len(builtin_venues), 65)
            self.assertEqual(len(q1_reg.domain_personas), 12)
            total_personas = sum(len(plist) for plist in q1_reg.domain_personas.values())
            self.assertEqual(total_personas, 48)
            self.assertEqual(len(q1_reg.arxiv_categories), 18)
            self.assertEqual(q1_reg.sample_papers, {})
            for required_key in (
                "neurips_icml", "acl_emnlp", "ieee_tpami", "nature_comm",
                "operations_research", "transportation_science", "scs",
                "applied_energy", "lancet_digital_health", "mis_quarterly", "ress",
            ):
                self.assertIn(required_key, {v.key for v in builtin_venues})

            # CustomVenueSynthesisSchema must reject != 4 personas
            dummy_venue = VenueSpec(
                key="custom_test_journal",
                name="Test Journal of Applied Systems",
                short_name="TJAS",
                domain="systems",
                scope_summary="Systems engineering and applied modeling.",
            )
            three_personas = [
                ReviewerPersona(
                    id=f"p{i}",
                    name=f"Reviewer {i}",
                    role=f"Role {i}",
                    focus=f"Focus {i}",
                    system_prompt=f"Prompt {i}",
                )
                for i in range(3)
            ]
            with self.assertRaises(ValidationError):
                CustomVenueSynthesisSchema(venue=dummy_venue, personas=three_personas)

            four_personas = [
                *three_personas,
                ReviewerPersona(
                    id="p3",
                    name="Reviewer 3",
                    role="Clarity Editor",
                    focus="Reproducibility and structure",
                    system_prompt="Prompt 3",
                ),
            ]
            valid_schema = CustomVenueSynthesisSchema(venue=dummy_venue, personas=four_personas)
            self.assertEqual(len(valid_schema.personas), 4)

            # Add custom venue, reload registry from disk, inspect personas, then delete
            saved = q1_reg.add_custom_venue(dummy_venue, four_personas, persist=True)
            self.assertTrue(saved.is_custom)
            self.assertTrue(store_path.is_file())

            reloaded = VenueRegistry(custom_store_path=store_path)
            self.assertEqual(len(reloaded.list_venues()), 66)
            fetched = reloaded.get_venue(saved.key)
            self.assertEqual(fetched.name, "Test Journal of Applied Systems")
            custom_panel = reloaded.get_personas_for_venue(saved.key)
            self.assertEqual(len(custom_panel), 4)
            self.assertEqual(custom_panel[3].role, "Clarity Editor")

            deleted = reloaded.delete_custom_venue(saved.key)
            self.assertTrue(deleted)
            reloaded_after = VenueRegistry(custom_store_path=store_path)
            self.assertEqual(len(reloaded_after.list_venues()), 65)

    # ------------------------------------------------------------------
    # 3. Live PDF (2305.10601) Harness + Real Citation Audit
    # ------------------------------------------------------------------
    def test_03_live_arxiv_pdf_harness_and_citation_audit(self) -> None:
        reg = VenueRegistry()
        venue = reg.get_venue("acl_emnlp")
        harness = inspect_manuscript_harness(
            self.arxiv_bundle,
            venue,
            check_urls=True,
            check_citations=True,
            max_citations=8,
        )
        self.assertTrue(harness.valid_pdf)
        self.assertGreaterEqual(harness.page_count, 5)
        self.assertIn("tree of thoughts", harness.extracted_title.lower())
        self.assertGreater(harness.abstract_word_count, 50)
        self.assertGreater(harness.body_word_count, 2000)
        self.assertGreater(harness.total_word_count, harness.body_word_count)
        self.assertGreaterEqual(len(harness.section_word_counts), 4)
        self.assertTrue(any("github.com" in u for u in harness.external_urls))

        ca = harness.citation_audit
        self.assertGreater(ca.total_extracted, 5)
        self.assertEqual(ca.total_checked, 8)
        self.assertGreaterEqual(ca.verified_count, 1)

        # Regression checks: et al. title extraction, trailing ", YYYY." stripping, and .env OPENALEX_API_KEY
        t_brown = _guess_title_from_reference(
            "[1] T. Brown, B. Mann, N. Ryder, M. Subbiah, et al. Language models are few-shot learners. "
            "Advances in neural information processing systems, 33:1877-1901, 2020."
        )
        self.assertEqual(t_brown, "Language models are few-shot learners")
        t_palm = _guess_title_from_reference(
            "[5] A. Chowdhery, S. Narang, J. Devlin, et al. Palm: Scaling language modeling with pathways. "
            "arXiv preprint arXiv:2204.02311, 2022."
        )
        self.assertEqual(t_palm, "Palm: Scaling language modeling with pathways")
        t_debug = _guess_title_from_reference(
            "[4] X. Chen, M. Lin, N. Schärli, and D. Zhou. Teaching large language models to self-debug, 2023."
        )
        self.assertEqual(t_debug, "Teaching large language models to self-debug")

        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("OPENALEX_API_KEY=oa-test-key-123\n", encoding="utf-8")
            prev_oa = os.environ.pop("OPENALEX_API_KEY", None)
            try:
                self.assertEqual(resolve_openalex_api_key(env_file=env_path), "oa-test-key-123")
                injected = with_openalex_api_key({"search": "test"}, env_file=env_path)
                self.assertEqual(injected.get("api_key"), "oa-test-key-123")
            finally:
                if prev_oa is not None:
                    os.environ["OPENALEX_API_KEY"] = prev_oa
        print(
            f"\n[실측] Live PDF 2305.10601 Harness: pages={harness.page_count}, "
            f"body_words={harness.body_word_count}, urls={len(harness.external_urls)}, "
            f"citations_extracted={ca.total_extracted}, checked={ca.total_checked}, "
            f"verified={ca.verified_count}, retracted={ca.retracted_count}, "
            f"mismatch={ca.metadata_mismatch_count}, unverified={ca.unverified_count}"
        )

    # ------------------------------------------------------------------
    # 4. Synthetic LaTeX + BibTeX Live Citation & Retraction Audit
    # ------------------------------------------------------------------
    def test_04_latex_unreferenced_labels_and_live_4way_citation_audit(self) -> None:
        tex_source = r"""
\documentclass{article}
\title{Synthetic Verification Study for LaTeX Harness and Citation Auditing}
\begin{document}
\begin{abstract}
This synthetic LaTeX manuscript verifies comment stripping, section word counts,
unreferenced figure labels, and four-way citation verification against OpenAlex and CrossRef.
\end{abstract}

% Comment containing fake \label{fig:commented_out} that must be ignored
\section{Introduction}
Deep learning transformed sequence modeling \cite{lecun2015deep}.
Table~\ref{tab:main} summarizes the experimental matrix.
See our placeholder template at https://example.com/should-be-filtered and repo https://github.com/princeton-nlp/tree-of-thought-llm.

\section{Methodology}
We formalize a reproducible synthetic benchmark with verified and anomalous references \cite{lecun2022wrongyear,wakefield1998retracted,hallucinated2025banana}.

\begin{table}[h]
\caption{Main synthetic metrics.}
\label{tab:main}
\end{table}

\begin{figure}[h]
\caption{Orphan figure never referenced in text.}
\label{fig:orphan}
\end{figure}

\section{Experiments}
All numbers are synthetic fixtures purely for deterministic parser validation.

\bibliography{refs}
\end{document}
"""
        bib_source = r"""
@article{lecun2015deep,
  title={Deep learning},
  author={LeCun, Yann and Bengio, Yoshua and Hinton, Geoffrey},
  journal={Nature},
  year={2015},
  doi={10.1038/nature14539}
}

@article{lecun2022wrongyear,
  title={Deep learning},
  author={LeCun, Yann and Bengio, Yoshua and Hinton, Geoffrey},
  journal={Nature},
  year={2022},
  doi={10.1038/nature14539}
}

@article{wakefield1998retracted,
  title={Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children},
  author={Wakefield, Andrew J},
  journal={The Lancet},
  year={1998},
  doi={10.1016/S0140-6736(97)11096-0}
}

@inproceedings{hallucinated2025banana,
  title={Quantum Hyperbolic Banana Synthesis in Sub-Zero Martian Lattices},
  author={Fictional, Zephyr Q. and Nobody, X.},
  booktitle={Proceedings of Nonexistent Conference},
  year={2025}
}
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tex_path = tmp / "paper.tex"
            bib_path = tmp / "refs.bib"
            tex_path.write_text(tex_source, encoding="utf-8")
            bib_path.write_text(bib_source, encoding="utf-8")

            bundle = load_manuscript(tex_path)
            self.assertEqual(bundle.source_type, "latex")
            self.assertEqual(len(bundle.citations), 4)
            self.assertIn("tab:main", bundle.latex_labels)
            self.assertIn("fig:orphan", bundle.latex_labels)
            self.assertNotIn("fig:commented_out", bundle.latex_labels)
            self.assertIn("tab:main", bundle.latex_refs)

            reg = VenueRegistry()
            venue = reg.get_venue("neurips_icml")
            harness = inspect_manuscript_harness(
                bundle,
                venue,
                check_urls=False,
                check_citations=True,
                max_citations=10,
            )

            self.assertEqual(harness.unreferenced_labels, ["fig:orphan"])
            self.assertNotIn("https://example.com/should-be-filtered", harness.external_urls)
            self.assertIn("https://github.com/princeton-nlp/tree-of-thought-llm", harness.external_urls)

            ca = harness.citation_audit
            by_key = {item.entry.key: item for item in ca.items}
            self.assertEqual(by_key["lecun2015deep"].status, "verified")
            self.assertEqual(by_key["lecun2022wrongyear"].status, "metadata_mismatch")
            self.assertEqual(by_key["wakefield1998retracted"].status, "retracted")
            self.assertTrue(by_key["wakefield1998retracted"].is_retracted)
            self.assertEqual(by_key["hallucinated2025banana"].status, "unverified")

            self.assertEqual(ca.verified_count, 1)
            self.assertEqual(ca.metadata_mismatch_count, 1)
            self.assertEqual(ca.retracted_count, 1)
            self.assertEqual(ca.unverified_count, 1)
            print(
                f"\n[실측] Live 4-Way Citation Audit (OpenAlex/CrossRef): "
                f"verified={ca.verified_count}, mismatch={ca.metadata_mismatch_count}, "
                f"retracted={ca.retracted_count}, unverified={ca.unverified_count}, "
                f"orphan_labels={harness.unreferenced_labels}"
            )

    # ------------------------------------------------------------------
    # 5. Mocked Wire/SSE Tests for OpenAI, Anthropic, OpenAI-Compatible
    # ------------------------------------------------------------------
    def test_05_mocked_openai_wire_and_sse(self) -> None:
        captured: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(
                {
                    "method": request.method,
                    "url": str(request.url),
                    "headers": dict(request.headers),
                    "body": json.loads(request.content.decode("utf-8")) if request.content else None,
                }
            )
            if request.url.path.endswith("/models"):
                return httpx.Response(
                    200,
                    json={"data": [{"id": "gpt-6-luna"}, {"id": "gpt-6.2-sol"}, {"id": "gpt-6.2-astra"}]},
                )
            body = json.loads(request.content.decode("utf-8"))
            if body.get("stream"):
                sse = (
                    'data: {"choices":[{"delta":{"content":"OpenAI "}}]}\n\n'
                    'data: {"choices":[{"delta":{"content":"stream ok."}}]}\n\n'
                    "data: [DONE]\n\n"
                )
                return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
            payload = {"summary": "Solid methodology.", "score": 86.5, "accept": True}
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps(payload)}}]},
            )

        client = httpx.Client(transport=httpx.MockTransport(handler))
        cfg = ProviderConfig(
            provider="openai",
            stage1_model="gpt-6-luna",
            stage2_model="gpt-6.2-astra",
            api_key="sk-test-openai-mock",
        )

        models = list_available_models(cfg, http_client=client)
        self.assertEqual(models, ["gpt-6-luna", "gpt-6.2-astra", "gpt-6.2-sol"])

        fake_pdf = b"%PDF-1.4\n%mock pdf bytes"
        structured = generate_structured(
            "Evaluate this PDF.",
            _TinyReviewSchema,
            cfg,
            pdf_bytes=fake_pdf,
            pdf_filename="demo.pdf",
            http_client=client,
        )
        self.assertEqual(structured.summary, "Solid methodology.")
        self.assertTrue(structured.accept)

        req_struct = captured[1]
        self.assertEqual(req_struct["url"], "https://api.openai.com/v1/chat/completions")
        self.assertEqual(req_struct["headers"]["authorization"], "Bearer sk-test-openai-mock")
        self.assertEqual(req_struct["body"]["model"], "gpt-6.2-astra")
        user_content = req_struct["body"]["messages"][-1]["content"]
        self.assertEqual(user_content[0]["type"], "file")
        self.assertTrue(user_content[0]["file"]["file_data"].startswith("data:application/pdf;base64,"))
        rf = req_struct["body"]["response_format"]
        self.assertEqual(rf["type"], "json_schema")
        self.assertTrue(rf["json_schema"]["strict"])
        self.assertFalse(rf["json_schema"]["schema"]["additionalProperties"])

        chunks = list(
            stream_text_feedback(
                "Stream critique",
                "System",
                cfg,
                pdf_bytes=fake_pdf,
                http_client=client,
            )
        )
        self.assertEqual("".join(chunks), "OpenAI stream ok.")

    def test_06_mocked_anthropic_wire_strict_invariants_and_sse(self) -> None:
        captured: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8")) if request.content else None
            captured.append(
                {
                    "method": request.method,
                    "url": str(request.url),
                    "headers": dict(request.headers),
                    "body": body,
                }
            )
            if request.url.path.endswith("/models"):
                return httpx.Response(
                    200,
                    json={"data": [{"id": "claude-haiku-5-5"}, {"id": "claude-fable-5-2"}]},
                )
            if body and body.get("stream"):
                sse = (
                    'event: content_block_delta\n'
                    'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Claude "}}\n\n'
                    'event: content_block_delta\n'
                    'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"streaming works."}}\n\n'
                )
                return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
            tool_name = body["tool_choice"]["name"]
            return httpx.Response(
                200,
                json={
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_01",
                            "name": tool_name,
                            "input": {"summary": "Anthropic structured OK", "score": 91.0, "accept": True},
                        }
                    ]
                },
            )

        client = httpx.Client(transport=httpx.MockTransport(handler))
        cfg = ProviderConfig(
            provider="anthropic",
            stage1_model="claude-haiku-5-5",
            stage2_model="claude-fable-5-2",
            api_key="sk-ant-test-mock",
        )

        models = list_available_models(cfg, http_client=client)
        self.assertEqual(models, ["claude-fable-5-2", "claude-haiku-5-5"])
        self.assertEqual(captured[0]["headers"]["anthropic-version"], ANTHROPIC_API_VERSION)
        self.assertEqual(captured[0]["headers"]["x-api-key"], "sk-ant-test-mock")

        fake_pdf = b"%PDF-1.4\n%anthropic pdf bytes"
        structured = generate_structured(
            "Review PDF",
            _TinyReviewSchema,
            cfg,
            system_prompt="Be strict.",
            pdf_bytes=fake_pdf,
            http_client=client,
        )
        self.assertEqual(structured.summary, "Anthropic structured OK")
        self.assertAlmostEqual(structured.score, 91.0)

        req_struct = captured[1]
        self.assertEqual(req_struct["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(req_struct["headers"]["anthropic-version"], "2026-10-21")
        # CRITICAL: ZERO sampling parameters in Anthropic payload
        for forbidden in ("temperature", "top_p", "top_k"):
            self.assertNotIn(forbidden, req_struct["body"])
        # CRITICAL: PDF document block precedes text block
        blocks = req_struct["body"]["messages"][0]["content"]
        self.assertEqual(blocks[0]["type"], "document")
        self.assertEqual(blocks[0]["source"]["media_type"], "application/pdf")
        self.assertEqual(blocks[1]["type"], "text")
        self.assertEqual(req_struct["body"]["tool_choice"]["type"], "tool")
        self.assertEqual(len(req_struct["body"]["tools"]), 1)

        chunks = list(
            stream_text_feedback(
                "Give feedback",
                "Strict editor",
                cfg,
                pdf_bytes=fake_pdf,
                http_client=client,
            )
        )
        self.assertEqual("".join(chunks), "Claude streaming works.")
        req_stream = captured[2]
        for forbidden in ("temperature", "top_p", "top_k"):
            self.assertNotIn(forbidden, req_stream["body"])
        stream_blocks = req_stream["body"]["messages"][0]["content"]
        self.assertEqual(stream_blocks[0]["type"], "document")
        self.assertEqual(stream_blocks[1]["type"], "text")

    def test_07_mocked_openai_compatible_and_ollama_local(self) -> None:
        captured: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8")) if request.content else None
            captured.append({"url": str(request.url), "headers": dict(request.headers), "body": body})
            if request.url.path.endswith("/models"):
                return httpx.Response(200, json={"data": [{"id": "deepseek/deepseek-v4.1-flash"}, {"id": "qwen/qwen3.8-max"}]})
            if body and body.get("stream"):
                sse = (
                    'data: {"choices":[{"delta":{"content":"Local "}}]}\n\n'
                    'data: {"choices":[{"delta":{"content":"Qwen OK"}}]}\n\n'
                    "data: [DONE]\n\n"
                )
                return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"summary":"Compat text mode ok","score":78.0,"accept":true}'}}]},
            )

        client = httpx.Client(transport=httpx.MockTransport(handler))

        # Test 1: OpenRouter default catalog models
        cfg_or = ProviderConfig(
            provider="openai_compatible",
            stage1_model="deepseek/deepseek-v4.1-flash",
            stage2_model="qwen/qwen3.8-max",
            api_key="or-test-key",
        )
        models = list_available_models(cfg_or, http_client=client)
        self.assertIn("deepseek/deepseek-v4.1-flash", models)

        # Test 2: Local Ollama URL with NO API key required + text-mode payload verification
        cfg_ollama = ProviderConfig(
            provider="openai_compatible",
            stage1_model="deepseek/deepseek-v4.1-flash",
            stage2_model="qwen/qwen3.8-max",
            api_key=None,
            base_url="http://localhost:11434/v1",
        )
        res = generate_structured(
            "Evaluate manuscript text.",
            _TinyReviewSchema,
            cfg_ollama,
            pdf_bytes=b"%PDF-1.4\nignored-for-compat",
            http_client=client,
        )
        self.assertEqual(res.summary, "Compat text mode ok")
        req_ollama = captured[1]
        self.assertEqual(req_ollama["url"], "http://localhost:11434/v1/chat/completions")
        # OpenAI-compatible uses pure string text content (no inline binary file object)
        self.assertIsInstance(req_ollama["body"]["messages"][-1]["content"], str)

        chunks = list(stream_text_feedback("Stream local", "", cfg_ollama, http_client=client))
        self.assertEqual("".join(chunks), "Local Qwen OK")

    def test_08_hygiene_no_legacy_models_keys_or_personal_paths(self) -> None:
        forbidden_tokens = [
            "gpt-" + "4o",
            "gpt-" + "4.1",
            "claude-" + "3",
            "claude-" + "sonnet-4",
            "AI" + "za",
            "wn" + "gud",
        ]
        scan_files = [
            PROJECT_ROOT / "pyproject.toml",
            PROJECT_ROOT / "requirements.txt",
            PROJECT_ROOT / ".env.example",
            PROJECT_ROOT / ".gitignore",
            *list((SRC_DIR / "paper_referee").rglob("*.py")),
            *list((SRC_DIR / "paper_referee").rglob("*.json")),
        ]
        for path in scan_files:
            text = path.read_text(encoding="utf-8")
            for tok in forbidden_tokens:
                self.assertNotIn(tok, text, f"Forbidden token '{tok}' found in {path}")
        # Confirm MIT license metadata and paper-referee package name in pyproject.toml
        pyproject_txt = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('name = "paper-referee"', pyproject_txt)
        self.assertIn("MIT", pyproject_txt)

    # ------------------------------------------------------------------
    # 6. Live Gemini End-to-End Tests (Models, Venue Synthesis, Stage 1 & 2)
    # ------------------------------------------------------------------
    def test_09_live_gemini_models_venue_synthesis_and_2tier_review(self) -> None:
        cfg = ProviderConfig(
            provider="gemini",
            stage1_model="gemini-decision-1",
            stage2_model="gemini-4-hydrogen",
        )

        # 6a. Live model discovery
        models = list_available_models(cfg)
        self.assertGreater(len(models), 3)
        print(f"\n[실측] Live Gemini models discovered: {len(models)} (sample: {models[:5]})")

        # 6b. Live dynamic venue synthesis ("Journal of Operations Management")
        synth_venue = synthesize_custom_venue("Journal of Operations Management", cfg, save=False)
        self.assertTrue(synth_venue.is_custom)
        self.assertIn("operations management", synth_venue.name.lower())
        self.assertFalse(synth_venue.publisher.endswith(";"))
        self.assertFalse(synth_venue.issn.endswith(";"))
        self.assertEqual(len(synth_venue.custom_personas), 4)
        self.assertEqual(len({p.role for p in synth_venue.custom_personas}), 4)
        print(
            f"[실측] Synthesized Venue: {synth_venue.name} | Publisher={synth_venue.publisher} | "
            f"ISSN={synth_venue.issn} | Evidence={synth_venue.evidence_source}"
        )
        for p in synth_venue.custom_personas:
            print(f"  - Persona [{p.id}] {p.name} ({p.role}, {p.strictness}): {p.focus}")

        # 6c. Live Stage 1 (gemini-decision-1) across all 65 Q1 venues on 2305.10601
        with tempfile.TemporaryDirectory() as tmpdir:
            reg = VenueRegistry(custom_store_path=Path(tmpdir) / "custom_venues.json")
            stage1 = run_stage1_screening(
                self.arxiv_bundle,
                "acl_emnlp",
                cfg,
                reg,
                check_urls=False,
                check_citations=True,
                max_citations=6,
            )
        self.assertGreaterEqual(stage1.overall_score, 0.0)
        self.assertLessEqual(stage1.overall_score, 100.0)
        self.assertGreaterEqual(stage1.confidence, 0.0)
        self.assertLessEqual(stage1.confidence, 1.0)
        self.assertEqual(len(stage1.reviewer_scores), 4)
        self.assertEqual(len(stage1.part_scores), 5)
        self.assertEqual(len(stage1.criteria_scores), 5)
        self.assertIsNotNone(stage1.arxiv_primary)
        self.assertEqual(len(stage1.arxiv_recommendations), 18)
        self.assertEqual(len(stage1.all_venue_fits), 65)
        print(
            f"[실측] Live Stage 1 (gemini-decision-1, 65 Q1 venues): overall={stage1.overall_score}/100, "
            f"conf={stage1.confidence:.3f}, verdict={stage1.verdict}, "
            f"scope_fit={stage1.venue_scope_fit_prob:.0%}, "
            f"arxiv_primary={stage1.arxiv_primary.code} ({stage1.arxiv_primary.prob:.0%}), "
            f"passes={stage1.passes_run}, elapsed={stage1.stage1_elapsed_sec}s"
        )

        # 6d. Live Stage 2 (gemini-4-hydrogen) streaming
        stream_chunks: list[str] = []
        for ch in stream_stage2_review(
            self.arxiv_bundle,
            stage1,
            "acl_emnlp",
            "critique",
            None,
            cfg,
            reg,
        ):
            stream_chunks.append(ch)
        stage2_md = "".join(stream_chunks).strip()
        self.assertGreater(len(stream_chunks), 1)
        self.assertGreater(len(stage2_md), 200)
        print(
            f"[실측] Live Stage 2 (gemini-4-hydrogen) stream: {len(stream_chunks)} chunks, "
            f"{len(stage2_md)} chars"
        )

        # 6e. Full Markdown report export (Korean default + English bilingual check)
        md_report = export_review_markdown(
            self.arxiv_bundle,
            stage1,
            stage2_md,
            reg.get_venue("acl_emnlp"),
            stage2_mode="critique",
            stage2_model=cfg.stage2_model,
        )
        self.assertIn("# Paper Referee 심사 리포트", md_report)
        self.assertIn("Citation & Retraction Audit", md_report)
        self.assertIn("```mermaid", md_report)
        self.assertIn("## Stage 2 심층 분석", md_report)

        md_report_en = export_review_markdown(
            self.arxiv_bundle,
            stage1,
            "## 1. Major Weaknesses\nSample English review section.",
            reg.get_venue("acl_emnlp"),
            stage2_mode="critique",
            stage2_model=cfg.stage2_model,
            lang="en",
        )
        self.assertIn("# Paper Referee Review Report", md_report_en)
        self.assertIn("### Citation & Retraction Audit", md_report_en)
        self.assertIn("### 5-Part Breakdown & Weakest Section Diagnosis", md_report_en)
        self.assertIn("## Stage 2 Deep Analysis", md_report_en)

    # ------------------------------------------------------------------
    # 7. CLI `audit` Subcommand Execution Test
    # ------------------------------------------------------------------
    def test_10_cli_audit_subcommand(self) -> None:
        md_content = """# Sample CLI Audit Paper

## Abstract
We evaluate deterministic harness auditing and citation validation via the command-line interface.

## Introduction
Prior work established deep learning foundations.

## Methodology
We test Markdown ingestion and BibTeX citation verification cleanly.

## References
1. LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. Nature. doi:10.1038/nature14539
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            md_path = tmp / "sample.md"
            out_json = tmp / "audit_out.json"
            md_path.write_text(md_content, encoding="utf-8")

            env = dict(os.environ)
            env["PYTHONPATH"] = str(SRC_DIR)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "paper_referee",
                    "audit",
                    str(md_path),
                    "--venue",
                    "neurips_icml",
                    "--no-urls",
                    "--out",
                    str(out_json),
                ],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"CLI stderr: {proc.stderr}\nstdout: {proc.stdout}")
            self.assertIn("Sample CLI Audit Paper", proc.stdout)
            self.assertTrue(out_json.is_file())
            parsed = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(parsed["source_type"], "markdown")
            self.assertEqual(parsed["citation_audit"]["verified_count"], 1)

            # Verify --lang en Markdown export in CLI audit
            out_md_en = tmp / "audit_en.md"
            proc_en = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "paper_referee",
                    "audit",
                    str(md_path),
                    "--venue",
                    "neurips_icml",
                    "--no-urls",
                    "--lang",
                    "en",
                    "--out",
                    str(out_md_en),
                ],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc_en.returncode, 0, f"CLI stderr: {proc_en.stderr}\nstdout: {proc_en.stdout}")
            en_md_txt = out_md_en.read_text(encoding="utf-8")
            self.assertIn("### Citation & Retraction Audit", en_md_txt)
            self.assertIn("| Key | Status | Cited Work (Year) |", en_md_txt)

    # ------------------------------------------------------------------
    # 8. Universal Multi-Provider Stage 1 + Conditional OpenAlex Loop Test
    # ------------------------------------------------------------------
    def test_11_universal_stage1_openai_and_conditional_loop(self) -> None:
        reg = VenueRegistry()
        questions = build_stage1_questions("neurips_icml", reg)
        call_counter = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            call_counter["n"] += 1
            # Pass 1 returns low reviewer confidence (uniform -> conf 0.0) to trigger OpenAlex loop;
            # Pass 2 returns crisp calibrated probabilities.
            pass_num = call_counter["n"]
            scores = []
            for qk, qv in questions.items():
                if qv["type"] == "score":
                    if pass_num == 1:
                        probs = [0.25, 0.25, 0.25, 0.25] if qk.startswith("rev_") else [0.1, 0.5, 0.3, 0.1]
                    else:
                        probs = [0.05, 0.15, 0.65, 0.15]
                    scores.append({"question_key": qk, "probs": probs})
            nouls = []
            for qk, qv in questions.items():
                if qv["type"] == "noul":
                    py = 0.88 if qk in ("desk_pass", "fit_neurips_icml") else 0.15
                    nouls.append({"question_key": qk, "prob_yes": py})
            choices = [
                {
                    "question_key": "detected_domain",
                    "choice": "ai_ml",
                    "top_probs": [{"option": "ai_ml", "prob": 0.85}, {"option": "nlp_llm", "prob": 0.15}],
                },
                {
                    "question_key": "arxiv_category",
                    "choice": "cs.LG",
                    "top_probs": [{"option": "cs.LG", "prob": 0.72}, {"option": "cs.AI", "prob": 0.20}],
                },
            ]
            content = json.dumps({"scores": scores, "nouls": nouls, "choices": choices})
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        cfg = ProviderConfig(
            provider="openai",
            stage1_model="gpt-6-luna",
            stage2_model="gpt-6.2-sol",
            api_key="sk-test-stage1-loop",
        )
        sample_bundle = load_manuscript(
            text="# Universal Stage 1 Test\n\n## Abstract\nSynthetic abstract for universal stage 1 loop verification.\n\n## Introduction\nMethod details.\n",
            source_type="markdown",
            filename="loop_test.md",
        )

        from paper_referee.models import RelatedPaper

        def stub_openalex(title, abstract="", max_results=5, **_kwargs):
            return [
                RelatedPaper(
                    work_id="W9990001",
                    title="Prior Related Baseline Method",
                    published="2025-05-01",
                    venue="NeurIPS",
                    summary="Related prior art retrieved during conditional loop.",
                )
            ]

        report = run_stage1_screening(
            sample_bundle,
            "neurips_icml",
            cfg,
            reg,
            check_urls=False,
            check_citations=False,
            http_client=client,
            scholarly_fn=stub_openalex,
        )
        self.assertEqual(call_counter["n"], 2)
        self.assertTrue(report.loop_triggered)
        self.assertEqual(report.passes_run, 2)
        self.assertTrue(report.loop_delta["has_delta"])
        self.assertGreater(report.loop_delta["min_conf_delta"], 0.1)
        self.assertEqual(len(report.related_papers), 1)
        self.assertEqual(report.arxiv_primary.code, "cs.LG")

    # ------------------------------------------------------------------
    # 9. arXiv Preprint-to-Published Upgrader & Deterministic BibTeX Patcher
    # ------------------------------------------------------------------
    def test_12_live_arxiv_preprint_upgrades_and_bibtex_roundtrip(self) -> None:
        untouched_block = (
            "% Preserved comment header\n"
            "@article{lecun2015deep,\n"
            "  title={Deep learning},\n"
            "  author={LeCun, Yann and Bengio, Yoshua and Hinton, Geoffrey},\n"
            "  journal={Nature},\n"
            "  year={2015},\n"
            "  doi={10.1038/nature14539}\n"
            "}\n\n"
            "@inproceedings{already_published_with_eprint,\n"
            "  title={Deep Residual Learning for Image Recognition},\n"
            "  author={He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},\n"
            "  booktitle={CVPR},\n"
            "  year={2016},\n"
            "  doi={10.1109/cvpr.2016.90},\n"
            "  eprint={1512.03385},\n"
            "  archiveprefix={arXiv}\n"
            "}\n\n"
        )
        upgradable_block = (
            "@misc{he2015resnet,\n"
            "  title={{Deep Residual Learning for Image Recognition}},\n"
            "  author={He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},\n"
            "  year={2015},\n"
            "  howpublished={arXiv preprint arXiv:1512.03385},\n"
            "  url={https://arxiv.org/abs/1512.03385}\n"
            "}\n\n"
            "@article{dao2022flash,\n"
            "  title={{FlashAttention}: Fast and Memory-Efficient Exact Attention with {IO}-Awareness},\n"
            "  author={Dao, Tri and Fu, Daniel Y. and Ermon, Stefano and Rudra, Atri and R{\\'e}, Christopher},\n"
            "  journal={arXiv preprint arXiv:2205.14135},\n"
            "  year={2022},\n"
            "  eprint={2205.14135},\n"
            "  archivePrefix={arXiv}\n"
            "}\n"
        )
        full_bib = untouched_block + upgradable_block
        upgraded_bib, diffs, report = audit_and_upgrade_bibtex(full_bib, max_entries=10)

        by_key = {it.entry.key: it for it in report.items}
        self.assertIsNone(by_key["lecun2015deep"].published_upgrade)
        self.assertIsNone(by_key["already_published_with_eprint"].published_upgrade)

        res_item = by_key["he2015resnet"]
        self.assertEqual(res_item.status, "verified")
        self.assertIsNotNone(res_item.published_upgrade)
        self.assertEqual(res_item.published_upgrade.published_doi, "10.1109/cvpr.2016.90")
        self.assertEqual(res_item.published_upgrade.published_year, 2016)
        self.assertEqual(res_item.published_upgrade.entry_type, "inproceedings")

        flash_item = by_key["dao2022flash"]
        self.assertEqual(flash_item.status, "verified")
        self.assertIsNotNone(flash_item.published_upgrade)
        self.assertEqual(flash_item.published_upgrade.published_doi, "10.52202/068431-1189")
        self.assertEqual(flash_item.published_upgrade.published_year, 2022)
        self.assertEqual(flash_item.published_upgrade.entry_type, "inproceedings")

        self.assertEqual(report.upgradable_count, 2)
        self.assertEqual(len(diffs), 2)
        self.assertEqual({d.key for d in diffs}, {"he2015resnet", "dao2022flash"})

        # Untouched entries and comments remain byte-identical
        self.assertTrue(upgraded_bib.startswith(untouched_block))
        # Cite keys and original LaTeX braces preserved verbatim
        self.assertIn("@inproceedings{he2015resnet,", upgraded_bib)
        self.assertIn("{{Deep Residual Learning for Image Recognition}}", upgraded_bib)
        self.assertIn("https://doi.org/10.1109/cvpr.2016.90", upgraded_bib)
        self.assertNotIn("howpublished", upgraded_bib)
        self.assertIn("eprint = {1512.03385}", upgraded_bib)
        self.assertIn("@inproceedings{dao2022flash,", upgraded_bib)
        self.assertIn("R{\\'e}, Christopher", upgraded_bib)
        self.assertIn("doi = {10.52202/068431-1189}", upgraded_bib)

        # Round-trip re-parsing of upgraded BibTeX keeps all 4 keys intact
        reparsed = parse_bibtex_entries(upgraded_bib)
        self.assertEqual(
            [e.key for e in reparsed],
            ["lecun2015deep", "already_published_with_eprint", "he2015resnet", "dao2022flash"],
        )

    def test_13_preprint_upgrade_false_positive_guards(self) -> None:
        # Author overlap boundary tests
        ov_ok, pass_ok = compute_author_overlap(
            ["He, Kaiming", "Zhang, Xiangyu", "Ren, Shaoqing"],
            ["Kaiming He", "Xiangyu Zhang", "Shaoqing Ren", "Jian Sun"],
        )
        self.assertAlmostEqual(ov_ok, 1.0)
        self.assertTrue(pass_ok)

        ov_diff, pass_diff = compute_author_overlap(
            ["Smith, Alice", "Jones, Bob"],
            ["Wang, Wei", "Li, Ming"],
        )
        self.assertEqual(ov_diff, 0.0)
        self.assertFalse(pass_diff)

        # Mocked OpenAlex returning: (1) different-author same-title candidate, (2) retracted candidate
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "api.openalex.org/works" in url and "filter=" in url:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "doi": "https://doi.org/10.48550/arxiv.2401.00001",
                                "title": "Efficient Graph Transformers for Urban Routing",
                                "publication_year": 2024,
                                "type": "preprint",
                                "is_retracted": False,
                                "ids": {"arxiv": "https://arxiv.org/abs/2401.00001"},
                                "primary_location": {"source": {"display_name": "arXiv", "type": "repository"}},
                                "authorships": [{"author": {"display_name": "Alice Smith"}}],
                            },
                            {
                                "doi": "https://doi.org/10.48550/arxiv.2401.00002",
                                "title": "Robust Spectral Clustering Under Label Noise",
                                "publication_year": 2024,
                                "type": "preprint",
                                "is_retracted": False,
                                "ids": {"arxiv": "https://arxiv.org/abs/2401.00002"},
                                "primary_location": {"source": {"display_name": "arXiv", "type": "repository"}},
                                "authorships": [{"author": {"display_name": "Carol Lee"}}],
                            },
                        ]
                    },
                )
            if "api.openalex.org/works" in url and "search=" in url:
                q = request.url.params.get("search", "")
                if "Urban Routing" in q:
                    # Same title, completely different authors -> MUST be rejected
                    return httpx.Response(
                        200,
                        json={
                            "results": [
                                {
                                    "doi": "https://doi.org/10.1000/wrong.author.2024",
                                    "title": "Efficient Graph Transformers for Urban Routing",
                                    "publication_year": 2024,
                                    "type": "article",
                                    "is_retracted": False,
                                    "primary_location": {
                                        "source": {"display_name": "Transportation Research Part C", "type": "journal"}
                                    },
                                    "authorships": [
                                        {"author": {"display_name": "Completely Different"}},
                                        {"author": {"display_name": "Another Person"}},
                                    ],
                                }
                            ]
                        },
                    )
                if "Spectral Clustering" in q:
                    # Same title and same author, but RETRACTED -> MUST be rejected
                    return httpx.Response(
                        200,
                        json={
                            "results": [
                                {
                                    "doi": "https://doi.org/10.1000/retracted.2024",
                                    "title": "Robust Spectral Clustering Under Label Noise",
                                    "publication_year": 2024,
                                    "type": "article",
                                    "is_retracted": True,
                                    "primary_location": {
                                        "source": {"display_name": "Pattern Recognition", "type": "journal"}
                                    },
                                    "authorships": [{"author": {"display_name": "Carol Lee"}}],
                                }
                            ]
                        },
                    )
            return httpx.Response(404, json={})

        bib = (
            "@misc{diff_author,\n"
            "  title={Efficient Graph Transformers for Urban Routing},\n"
            "  author={Smith, Alice},\n"
            "  year={2024},\n"
            "  eprint={2401.00001},\n"
            "  archivePrefix={arXiv}\n"
            "}\n\n"
            "@misc{retracted_cand,\n"
            "  title={Robust Spectral Clustering Under Label Noise},\n"
            "  author={Lee, Carol},\n"
            "  year={2024},\n"
            "  eprint={2401.00002},\n"
            "  archivePrefix={arXiv}\n"
            "}\n"
        )
        client = httpx.Client(transport=httpx.MockTransport(handler))
        upgraded, diffs, rep = audit_and_upgrade_bibtex(bib, http_client=client)
        self.assertEqual(rep.upgradable_count, 0)
        self.assertEqual(len(diffs), 0)
        self.assertEqual(upgraded, bib)

    # ------------------------------------------------------------------
    # 10. Deterministic Manuscript Table & Statistical Consistency Audit
    # ------------------------------------------------------------------
    def test_14_deterministic_table_and_statistical_consistency_audit(self) -> None:
        # 10a. Clean multi-\midrule grouped table + tie tolerance + ambiguous column -> 0 false positives
        clean_tex = r"""
\documentclass{article}
\title{Clean Multi-Block Evaluation}
\begin{document}
\section{Experiments}
All models are trained across 5 random seeds. In Table~\ref{tab:clean}, Ours achieves 85.4\% accuracy, improving by 5.3\% over Base A.
\begin{table}[h]
\caption{Main benchmark results across two datasets.}
\label{tab:clean}
\begin{tabular}{lcccc}
\toprule
Method & Acc ($\uparrow$) & Loss ($\downarrow$) & F1 ($\uparrow$) & Score \\
\midrule
Base A & \underline{80.1 $\pm$ 0.3} & \underline{0.45 $\pm$ 0.02} & 79.0 $\pm$ 0.2 & \textbf{12.0} \\
Base B & 78.0 $\pm$ 0.4 & 0.52 $\pm$ 0.03 & \textbf{84.42 $\pm$ 0.1} & 44.0 \\
Ours & \textbf{85.4 $\pm$ 0.2} & \textbf{0.31 $\pm$ 0.01} & \textbf{84.4 $\pm$ 0.1} & 20.0 \\
\midrule
Base A-2 & \underline{70.2 $\pm$ 0.4} & \underline{-2.5 $\pm$ 0.1} & 68.1 $\pm$ 0.3 & 5.0 \\
Base B-2 & 66.5 $\pm$ 0.5 & -1.8 $\pm$ 0.2 & \underline{71.0 $\pm$ 0.2} & 9.0 \\
Ours-2 & \textbf{74.8 $\pm$ 0.3} & \textbf{-3.1 $\pm$ 0.1} & \textbf{73.5 $\pm$ 0.2} & 7.0 \\
\bottomrule
\end{tabular}
\end{table}
\end{document}
"""
        clean_bundle = load_manuscript(text=clean_tex, source_type="latex")
        clean_report = audit_manuscript_tables(clean_bundle)
        self.assertFalse(clean_report.format_limited)
        self.assertEqual(clean_report.tables_parsed, 1)
        self.assertEqual(clean_report.tables_audited, 1)
        self.assertEqual(clean_report.issue_count, 0, f"Unexpected issues: {clean_report.issues}")

        # 10b. Stale bold, stale underline, negative-value direction math, missing_dispersion,
        #      3-seed Wilcoxon impossible_significance, and text_table_mismatch
        buggy_tex = r"""
\documentclass{article}
\title{Table Audit Regression Fixture}
\begin{document}
\section{Experiments}
We train all methods across 3 random seeds. A Wilcoxon signed-rank test across 3 seeds confirms statistical significance ($p < 0.05$).
In Table~\ref{tab:buggy}, our method reaches 94.7\% accuracy with a 95.0\% CI.
\begin{table}[h]
\caption{Benchmark comparison.}
\label{tab:buggy}
\begin{tabular}{lcc}
\toprule
Method & Acc ($\uparrow$) & Loss ($\downarrow$) \\
\midrule
Base A & \textbf{81.0} & -2.5 \\
Base B & \underline{79.0} & \textbf{-1.8} \\
Ours & 85.4 & -3.1 \\
\bottomrule
\end{tabular}
\end{table}
\end{document}
"""
        buggy_bundle = load_manuscript(text=buggy_tex, source_type="latex")
        buggy_report = audit_manuscript_tables(buggy_bundle)
        self.assertEqual(buggy_report.tables_parsed, 1)
        self.assertEqual(buggy_report.bold_mismatch_count, 2)
        self.assertEqual(buggy_report.underline_mismatch_count, 1)
        self.assertEqual(buggy_report.missing_dispersion_count, 1)
        self.assertEqual(buggy_report.impossible_significance_count, 1)
        self.assertEqual(buggy_report.text_table_mismatch_count, 1)
        self.assertEqual(buggy_report.issue_count, 6)

        # Ensure English table audit Markdown has ZERO Hangul characters
        en_tbl_md = format_table_audit_markdown(buggy_report, lang="en")
        self.assertIn("### Table & Statistical Consistency Audit", en_tbl_md)
        self.assertNotRegex(en_tbl_md, r"[\uac00-\ud7a3]")

        # 10c. PDF scope boundary: format_limited=True, skips table-structure checks, runs impossible_significance
        from paper_referee.models import ManuscriptBundle

        pdf_bundle = ManuscriptBundle(
            source_type="pdf",
            title="PDF Scope Test",
            full_text="Using 4 random seeds, our Wilcoxon signed-rank test yields p < 0.05.",
        )
        pdf_report = audit_manuscript_tables(pdf_bundle)
        self.assertTrue(pdf_report.format_limited)
        self.assertEqual(pdf_report.tables_parsed, 0)
        self.assertEqual(pdf_report.bold_mismatch_count, 0)
        self.assertEqual(pdf_report.impossible_significance_count, 1)

    # ------------------------------------------------------------------
    # 11. CLI `upgrade-bib` and `audit --upgrade-bib` Tests
    # ------------------------------------------------------------------
    def test_15_cli_upgrade_bib_and_audit_upgrade_bib(self) -> None:
        bib_content = (
            "@misc{he2015resnet,\n"
            "  title={{Deep Residual Learning for Image Recognition}},\n"
            "  author={He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},\n"
            "  year={2015},\n"
            "  howpublished={arXiv preprint arXiv:1512.03385}\n"
            "}\n"
        )
        tex_content = (
            r"\documentclass{article}" "\n"
            r"\title{CLI Upgrade Integration}" "\n"
            r"\begin{document}" "\n"
            r"\begin{abstract}Testing CLI audit with BibTeX upgrade and table audit.\end{abstract}" "\n"
            r"\section{Introduction}See \cite{he2015resnet}." "\n"
            r"\bibliography{refs}" "\n"
            r"\end{document}" "\n"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bib_path = tmp / "refs.bib"
            tex_path = tmp / "paper.tex"
            out_bib = tmp / "upgraded.bib"
            out_json = tmp / "diff.json"
            audit_up_bib = tmp / "audit_upgraded.bib"
            audit_md = tmp / "audit_en.md"
            bib_path.write_text(bib_content, encoding="utf-8")
            tex_path.write_text(tex_content, encoding="utf-8")

            env = dict(os.environ)
            env["PYTHONPATH"] = str(SRC_DIR)

            # 11a. Standalone `upgrade-bib`
            proc_up = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "paper_referee",
                    "upgrade-bib",
                    str(bib_path),
                    "--out",
                    str(out_bib),
                    "--json",
                    str(out_json),
                ],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc_up.returncode, 0, f"stderr: {proc_up.stderr}\nstdout: {proc_up.stdout}")
            self.assertTrue(out_bib.is_file())
            self.assertTrue(out_json.is_file())
            up_text = out_bib.read_text(encoding="utf-8")
            self.assertIn("@inproceedings{he2015resnet,", up_text)
            self.assertIn("10.1109/cvpr.2016.90", up_text)
            diff_data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(diff_data["upgraded_count"], 1)

            # 11b. `audit --upgrade-bib` + `--lang en` Markdown report
            proc_aud = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "paper_referee",
                    "audit",
                    str(tex_path),
                    "--bib",
                    str(bib_path),
                    "--no-urls",
                    "--lang",
                    "en",
                    "--upgrade-bib",
                    str(audit_up_bib),
                    "--out",
                    str(audit_md),
                ],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc_aud.returncode, 0, f"stderr: {proc_aud.stderr}\nstdout: {proc_aud.stdout}")
            self.assertIn("upgradable=1", proc_aud.stdout)
            self.assertIn("Table Audit:", proc_aud.stdout)
            self.assertTrue(audit_up_bib.is_file())
            self.assertIn("10.1109/cvpr.2016.90", audit_up_bib.read_text(encoding="utf-8"))
            aud_md_txt = audit_md.read_text(encoding="utf-8")
            self.assertIn("### Table & Statistical Consistency Audit", aud_md_txt)
            self.assertIn("Upgradable Preprints `1`", aud_md_txt)
            # Defect #10: --lang en CLI Markdown audit report must have ZERO Hangul characters
            self.assertNotRegex(
                aud_md_txt,
                r"[\uac00-\ud7a3]",
                "CLI `audit --lang en --out *.md` must not leak Korean status or warnings",
            )

    # ------------------------------------------------------------------
    # 12. Regression Tests for Challenger-Verified Edge Cases (Defects 1-11)
    # ------------------------------------------------------------------
    def test_16_bibtex_quotes_comments_duplicates_and_path_a_guards(self) -> None:
        from paper_referee.models import CitationAuditItem, CitationAuditReport, CitationEntry, PublishedUpgradeMatch

        # Defects #1, #2, #3:
        # - Unescaped " inside {...} field values does not swallow the rest of the .bib
        # - % commented-out @misc entries are never parsed or rewritten
        # - Entry containing BOTH journal and booktitle does not emit duplicate booktitle
        comment_line = "% @misc{commented_out, title={Ignored}, year={2022}, eprint={2205.14135}}\n"
        raw_bib = (
            comment_line
            + '@article{wafer2020,\n'
            + '  title = {Fabrication on a 12" Silicon Wafer},\n'
            + '  author = {Doe, Jane},\n'
            + '  journal = {IEEE Trans. Semicond. Manuf.},\n'
            + '  year = {2020},\n'
            + '  doi = {10.1109/tsm.2020.12345}\n'
            + '}\n\n'
            + '@misc{dual_venue_preprint,\n'
            + '  title = "Study of {12"} Wafers",\n'
            + '  author = {He, Kaiming},\n'
            + '  journal = {arXiv preprint arXiv:1512.03385},\n'
            + '  booktitle = {arXiv Workshop},\n'
            + '  year = {2015},\n'
            + '  eprint = {1512.03385},\n'
            + '  archiveprefix = {arXiv}\n'
            + '}\n'
        )
        entries = parse_bibtex_entries(raw_bib)
        self.assertEqual([e.key for e in entries], ["wafer2020", "dual_venue_preprint"])
        self.assertIn('12"', entries[0].title)
        self.assertIn('12"', entries[1].title)

        synthetic_report = CitationAuditReport(
            total_extracted=2,
            total_checked=2,
            verified_count=2,
            upgradable_count=1,
            items=[
                CitationAuditItem(entry=entries[0], status="verified"),
                CitationAuditItem(
                    entry=entries[1],
                    status="verified",
                    published_upgrade=PublishedUpgradeMatch(
                        published_doi="10.1109/cvpr.2016.90",
                        published_title='Study of 12" Wafers',
                        published_venue="CVPR",
                        published_year=2016,
                        entry_type="inproceedings",
                        source="openalex_search",
                    ),
                ),
            ],
        )
        upgraded, diffs = upgrade_bibtex_text(raw_bib, synthetic_report)
        self.assertEqual(len(diffs), 1)
        self.assertEqual(diffs[0].key, "dual_venue_preprint")
        # Comment line preserved verbatim
        self.assertTrue(upgraded.startswith(comment_line))
        # Untouched wafer2020 entry preserved verbatim
        self.assertIn('title = {Fabrication on a 12" Silicon Wafer}', upgraded)
        # Exactly ONE booktitle in patched entry (no duplicate)
        patched_entry = diffs[0].after_bib
        self.assertEqual(patched_entry.lower().count("booktitle"), 1)
        self.assertNotIn("journal =", patched_entry.lower())

        # Defect #11: Reject MDPI Preprints (10.20944/), generic "Preprints" venue, and out-of-window Path A merge
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "api.openalex.org/works" in url and "filter=" in url:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                # Out-of-window merged work (entry year 2024 vs merged year 2010 -> >5yr delta)
                                "doi": "https://doi.org/10.1000/ancient.2010",
                                "title": "Chronological Window Guard Benchmark Paper",
                                "publication_year": 2010,
                                "type": "article",
                                "is_retracted": False,
                                "ids": {"arxiv": "https://arxiv.org/abs/2402.00001"},
                                "primary_location": {"source": {"display_name": "Journal of ML", "type": "journal"}},
                                "authorships": [{"author": {"display_name": "Alice Kim"}}],
                            },
                            {
                                # Unmerged preprint for MDPI 10.20944 / Preprints venue rejection test
                                "doi": "https://doi.org/10.48550/arxiv.2402.00002",
                                "title": "MDPI Preprints Candidate Rejection Study",
                                "publication_year": 2024,
                                "type": "preprint",
                                "is_retracted": False,
                                "ids": {"arxiv": "https://arxiv.org/abs/2402.00002"},
                                "primary_location": {"source": {"display_name": "arXiv", "type": "repository"}},
                                "authorships": [{"author": {"display_name": "Bob Park"}}],
                            },
                        ]
                    },
                )
            if "api.openalex.org/works" in url and "search=" in url:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "doi": "https://doi.org/10.20944/preprints202402.0001.v1",
                                "title": "MDPI Preprints Candidate Rejection Study",
                                "publication_year": 2024,
                                "type": "article",
                                "is_retracted": False,
                                "primary_location": {"source": {"display_name": "Preprints", "type": "journal"}},
                                "authorships": [{"author": {"display_name": "Bob Park"}}],
                            },
                            {
                                "doi": "https://doi.org/10.1000/generic.preprint.2024",
                                "title": "MDPI Preprints Candidate Rejection Study",
                                "publication_year": 2024,
                                "type": "article",
                                "is_retracted": False,
                                "primary_location": {
                                    "source": {"display_name": "Engineering Preprints Archive", "type": "journal"}
                                },
                                "authorships": [{"author": {"display_name": "Bob Park"}}],
                            },
                        ]
                    },
                )
            return httpx.Response(404, json={})

        c_entries = [
            CitationEntry(
                key="old_merge",
                title="Chronological Window Guard Benchmark Paper",
                authors=["Kim, Alice"],
                year=2024,
                arxiv_id="2402.00001",
                source="bibtex",
            ),
            CitationEntry(
                key="mdpi_preprint",
                title="MDPI Preprints Candidate Rejection Study",
                authors=["Park, Bob"],
                year=2024,
                arxiv_id="2402.00002",
                source="bibtex",
            ),
        ]
        client = httpx.Client(transport=httpx.MockTransport(handler))
        rep = audit_citations(c_entries, http_client=client)
        by_k = {it.entry.key: it for it in rep.items}
        # Out-of-window merged work must be metadata_mismatch and NOT upgraded
        self.assertEqual(by_k["old_merge"].status, "metadata_mismatch")
        self.assertIsNone(by_k["old_merge"].published_upgrade)
        # MDPI 10.20944/ and "Preprints" venue candidates must be rejected
        self.assertIsNone(by_k["mdpi_preprint"].published_upgrade)
        # Defect #10: warnings_en is populated and Hangul-free
        self.assertTrue(rep.warnings_en)
        for w_en in rep.warnings_en:
            self.assertNotRegex(w_en, r"[\uac00-\ud7a3]")

    def test_17_table_audit_units_case_macros_dispersion_sentences_and_significance_edges(self) -> None:
        from paper_referee.tables import _infer_metric_direction

        # Direct unit tests for Defects #5 & #9
        self.assertEqual(_infer_metric_direction("Tokens per sec"), 0)
        self.assertEqual(_infer_metric_direction("Accuracy per class"), 1)
        self.assertEqual(_infer_metric_direction("PER (%)"), -1)
        self.assertEqual(_infer_metric_direction("CER"), -1)
        self.assertEqual(_infer_metric_direction("WER"), -1)
        self.assertEqual(_infer_metric_direction("Std", "All metrics: higher is better."), 0)
        self.assertEqual(_infer_metric_direction("SE", "Higher is better."), 0)
        self.assertEqual(_infer_metric_direction("95% CI", "Higher is better."), 0)

        # Defects #4, #5, #6, #7, #8, #9:
        # 1) Unit scaling: 850 K vs 1.2 M (Params ↓), 450 ms vs 1.2 s (Latency ↓), incompatible 450 ms vs 12 MB skipped
        # 2) Case-sensitive PER/CER/WER: "Tokens per sec" (higher 240.0 bolded OK), "Accuracy per class" (+1), "PER (%)" (-1)
        # 3) Nested \textcolor{\textbf{...}} and \scalebox{\textbf{...}}, plus Markdown ***...*** / *...*
        # 4) Dispersion column "Std" does NOT inherit "higher is better" from caption
        # 5) Sentence split after "Table 1." and "dropout rate of 10.5%" excluded
        # 6) impossible_significance: cross-sentence t-test guard, 10-seed guard, one-sided 5-seed valid, LaTeX \caption caught
        tex = r"""
\documentclass{article}
\title{Comprehensive Table Audit Edge Case Suite}
\begin{document}
\section{Experiments}
Full results are summarized in Table 1. Across our training corpus, 37.4\% of samples are noisy.
In Table~\ref{tab:units}, we apply a dropout rate of 10.5\% during optimization.
Across 3 seeds, a paired t-test yields $p = 0.02$. Across our benchmark suite, a Wilcoxon signed-rank test confirms $p < 0.01$.
We run 5-fold cross-validation across 10 random seeds; a Wilcoxon signed-rank test over 10 seeds yields $p < 0.01$.
Across 5 seeds, a one-sided Wilcoxon signed-rank test yields $p < 0.05$.

\begin{table}[h]
\caption{Main results (higher is better for scores; Wilcoxon signed-rank test over 3 seeds gives $p < 0.05$).}
\label{tab:units}
\begin{tabular}{lccccccc}
\toprule
Method & Params & Latency & Mixed Cost & Tokens per sec & Accuracy per class & PER (\%) & Std \\
\midrule
Base A & \textbf{850 K} & \textbf{450 ms} & \textbf{450 ms} & 120.0 & \textcolor{blue}{\textbf{78.5}} & \scalebox{0.9}{\textbf{14.2}} & \textbf{0.12} \\
Ours & 1.2 M & 1.2 s & 12 MB & \textbf{240.0} & 84.1 & 9.8 & 0.35 \\
\bottomrule
\end{tabular}
\end{table}
\end{document}
"""
        bundle = load_manuscript(text=tex, source_type="latex")
        rep = audit_manuscript_tables(bundle)
        # Bold mismatches MUST be ONLY:
        #   - "Accuracy per class" (\textcolor{blue}{\textbf{78.5}} vs 84.1 -> +1)
        #   - "PER (%)" (\scalebox{0.9}{\textbf{14.2}} vs 9.8 -> -1)
        # Zero false positives on Params (850 K < 1.2 M), Latency (450 ms < 1.2 s),
        # Mixed Cost (incompatible time vs bytes), Tokens per sec (240.0 > 120.0), and Std (dispersion column)!
        bold_cols = [iss.column for iss in rep.issues if iss.issue_type == "bold_mismatch"]
        self.assertEqual(sorted(bold_cols), ["Accuracy per class", "PER (%)"])
        # Zero false-positive text_table_mismatch (sentence split after "Table 1." + "dropout rate of 10.5%")
        self.assertEqual(rep.text_table_mismatch_count, 0)
        # Exactly 1 impossible_significance: caught inside LaTeX \caption (tagged tab:units);
        # zero false positives on cross-sentence t-test, 10 seeds, or one-sided 5 seeds!
        sig_issues = [iss for iss in rep.issues if iss.issue_type == "impossible_significance"]
        self.assertEqual(len(sig_issues), 1)
        self.assertEqual(sig_issues[0].table_id, "tab:units")

        # Markdown ***...*** and *...* italic numeric cells + stale bold check
        md = (
            "## Results\n\n"
            "Table 1: Accuracy benchmark.\n\n"
            "| Method | Accuracy (↑) |\n"
            "| :--- | :---: |\n"
            "| Base | ***80.5*** |\n"
            "| Ours | *86.2* |\n"
        )
        md_bundle = load_manuscript(text=md, source_type="markdown")
        md_rep = audit_manuscript_tables(md_bundle)
        self.assertEqual(md_rep.bold_mismatch_count, 1)
        self.assertEqual(md_rep.issues[0].row, "Base")

        # Round-2 regression checks:
        # (a) Lowercase 'm' (meters) vs unitless skipped, '0.45 m'/'45 cm' vs '1.20 m' scaled cleanly
        # (b) Relative % reduction across mixed-scale units (450 ms vs 1.2 s -> 62.5%) matches cleanly
        # (c) 2-sentence Markdown table caption emits exactly 1 impossible_significance (no duplicate)
        md_round2 = (
            "## Evaluation\n\n"
            "In Table 1, our method reduces latency by 62.5% compared to Baseline.\n\n"
            "**Table 1.** Benchmark latency and position error over 3 random seeds. "
            "Wilcoxon signed-rank test yields p < 0.05.\n\n"
            "| Method | Latency (↓) | Pos Error (↓) | Mixed Length Error (↓) | Bad Length Error (↓) |\n"
            "| :--- | :---: | :---: | :---: | :---: |\n"
            "| Baseline | 1.2 s | 1.20 m | 1.20 | **1.20 m** |\n"
            "| Ours | **450 ms** | **45 cm** | **0.45 m** | 0.45 m |\n"
        )
        md_r2_bundle = load_manuscript(text=md_round2, source_type="markdown")
        md_r2_rep = audit_manuscript_tables(md_r2_bundle)
        # Only "Bad Length Error (↓)" (**1.20 m** vs 0.45 m) is a bold_mismatch;
        # Latency (450 ms < 1.2 s), Pos Error (45 cm < 1.20 m), Mixed Length Error (length vs unitless) -> 0 false positives!
        r2_bold_cols = [iss.column for iss in md_r2_rep.issues if iss.issue_type == "bold_mismatch"]
        self.assertEqual(r2_bold_cols, ["Bad Length Error (↓)"])
        # 62.5% matches (1.2 s - 450 ms) / 1.2 s -> 0 text_table_mismatch!
        self.assertEqual(md_r2_rep.text_table_mismatch_count, 0)
        # 2-sentence Markdown caption emits exactly 1 impossible_significance (no duplicate Text + Table 1)!
        self.assertEqual(md_r2_rep.impossible_significance_count, 1)

    # ------------------------------------------------------------------
    # 18. Double-Blind Anonymity & LaTeX/BibTeX Cross-Reference Compliance Audit
    # ------------------------------------------------------------------
    def test_18_compliance_audit_pdf_metadata_anonymity_and_crossref(self) -> None:
        import io
        from pypdf import PdfWriter

        # 18a. PDF metadata leaks (Author, Keywords email, Creator home path) vs safe Producer
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        writer.add_metadata(
            {
                "/Author": "Alice Researcher",
                "/Keywords": "transformers, alice@stanford.edu",
                "/Creator": r"C:\Users\alice\Documents\paper.tex",
                "/Producer": "pdfTeX-1.40.25",
            }
        )
        pdf_buf = io.BytesIO()
        writer.write(pdf_buf)
        pdf_bundle = load_manuscript(raw_bytes=pdf_buf.getvalue(), filename="leaky.pdf", source_type="pdf")
        self.assertEqual(pdf_bundle.pdf_metadata.get("/Author"), "Alice Researcher")

        pdf_comp = audit_manuscript_compliance(pdf_bundle, double_blind=True)
        meta_issues = [iss for iss in pdf_comp.issues if iss.issue_type == "pdf_metadata_leak"]
        self.assertEqual(sorted(iss.target for iss in meta_issues), ["/Author", "/Creator", "/Keywords"])
        self.assertEqual(pdf_comp.anonymity_issue_count, 3)

        # Single-blind skips all anonymity checks
        pdf_single = audit_manuscript_compliance(pdf_bundle, double_blind=False)
        self.assertFalse(pdf_single.double_blind_checked)
        self.assertEqual(pdf_single.anonymity_issue_count, 0)

        # Clean PDF metadata triggers zero leaks
        clean_writer = PdfWriter()
        clean_writer.add_blank_page(width=612, height=792)
        clean_writer.add_metadata(
            {
                "/Author": "Anonymous",
                "/Title": "Hits@10 Ranking Models",
                "/Creator": "LaTeX with hyperref",
                "/Producer": "pdfTeX-1.40.25",
            }
        )
        clean_buf = io.BytesIO()
        clean_writer.write(clean_buf)
        clean_pdf = load_manuscript(raw_bytes=clean_buf.getvalue(), filename="clean.pdf", source_type="pdf")
        clean_comp = audit_manuscript_compliance(clean_pdf, double_blind=True)
        self.assertEqual(clean_comp.issue_count, 0)

        # 18b. LaTeX scanner + double-blind leaks + crossref + duplicate bib
        tex_leaky = r"""
\documentclass[final,anonymous]{acmart}
\newcommand{\myref}[1]{\ref{#1}\label{#1}}
\def\quicklbl#1{\label{#1}}
\title{Anonymity and Cross-Reference Audit Test}
\author{Bob Lee}
\email{bob@university.edu}
\begin{document}
\begin{abstract}
Our code is available at \url{https://github.com/boblab/awesome-model}.
We also share an anonymous artifact at \url{https://anonymous.4open.science/r/anon-123}
and OSF \url{https://osf.io/abcd/?view_only=secret999}.
\end{abstract}
\section{Introduction}\label{sec:intro}
In our previous work \citep[see][p.~4]{prior2022,missing_cite}, we studied ranking.
See \ref{tab:missing} and \ref{sec:intro}.
Personal homepage: \href{https://cs.uni.edu/~blee/proj}{Project Page}.
Cloud link: https://drive.google.com/file/d/12345/view.
This work was supported by NSF Grant No. IIS-2024999.

\section{Related Work}\label{sec:intro}
We evaluate standard ResNet weights from \url{https://github.com/facebookresearch/resnet} as a baseline.

\begin{acks}
We thank Dr. Carol for helpful comments.
\end{acks}
\bibliography{refs}
\end{document}
"""
        bib_source = r"""
@article{prior2022,
  title={Optimal Control: Part I},
  author={Lee, Bob and Kim, Jin},
  journal={JMLR},
  year={2022},
  doi={10.1000/part1}
}
@article{part2_2022,
  title={Optimal Control: Part II},
  author={Lee, Bob and Kim, Jin},
  journal={JMLR},
  year={2022},
  doi={10.1000/part2}
}
@article{dup_doi_a,
  title={Unified Graph Learning},
  author={Smith, Alice},
  journal={NeurIPS},
  year={2023},
  doi={10.1000/graph2023}
}
@article{dup_doi_b,
  title={Unified Graph Learning (Camera Copy)},
  author={Smith, Alice},
  journal={NeurIPS},
  year={2023},
  doi={https://doi.org/10.1000/graph2023}
}
@misc{dup_arx_a,
  title={Fast Sparse Attention},
  author={Park, Min},
  year={2024},
  eprint={2401.00001v1},
  archivePrefix={arXiv}
}
@misc{dup_arx_b,
  title={Fast Sparse Attention Updated},
  author={Park, Min},
  year={2024},
  eprint={2401.00001v2},
  archivePrefix={arXiv}
}
@article{dup_title_a,
  title={Scalable Multi-Agent Reinforcement Learning for Urban Traffic},
  author={Cho, Hannah},
  journal={IEEE TITS},
  year={2023}
}
@article{dup_title_b,
  title={Scalable Multi-Agent Reinforcement Learning for Urban Traffic},
  author={Cho, Hannah},
  journal={IEEE TITS},
  year={2024}
}
"""
        bundle = load_manuscript(text=tex_leaky, source_type="latex", bibtex_text=bib_source)
        # Macro defs must NOT produce #1 labels/refs
        self.assertNotIn("#1", bundle.latex_labels)
        self.assertNotIn("#1", bundle.latex_refs)
        self.assertEqual(bundle.latex_duplicate_labels, ["sec:intro"])
        self.assertIn("prior2022", bundle.latex_cite_keys)
        self.assertIn("missing_cite", bundle.latex_cite_keys)

        comp = audit_manuscript_compliance(bundle, double_blind=True)
        issue_types = {iss.issue_type for iss in comp.issues}
        self.assertIn("author_block_leak", issue_types)
        self.assertIn("non_anonymous_url", issue_types)
        self.assertIn("acknowledgment_or_grant_leak", issue_types)
        self.assertIn("self_citation_phrasing", issue_types)
        self.assertIn("duplicate_latex_label", issue_types)
        self.assertIn("broken_latex_ref", issue_types)
        self.assertIn("undefined_citation_key", issue_types)
        self.assertIn("uncited_bib_entry", issue_types)
        self.assertIn("duplicate_bib_entry", issue_types)

        # Verify URL filtering precision: anonymous.4open.science, OSF view_only, and Related Work baseline NOT flagged
        flagged_urls = {iss.target for iss in comp.issues if iss.issue_type == "non_anonymous_url"}
        self.assertTrue(any("boblab/awesome-model" in u for u in flagged_urls))
        self.assertTrue(any("drive.google.com" in u for u in flagged_urls))
        self.assertTrue(any("~blee" in u for u in flagged_urls))
        self.assertFalse(any("anonymous.4open.science" in u for u in flagged_urls))
        self.assertFalse(any("osf.io" in u for u in flagged_urls))
        self.assertFalse(any("facebookresearch/resnet" in u for u in flagged_urls))

        # Verify >5 uncited entries collapsed into 1 consolidated issue while full list preserved
        self.assertEqual(len(comp.uncited_bib_keys), 7)
        uncited_issues = [iss for iss in comp.issues if iss.issue_type == "uncited_bib_entry"]
        self.assertEqual(len(uncited_issues), 1)

        # Verify duplicate bib pairs include DOI, arXiv, and title matches, NOT Part I vs Part II
        dup_pairs_set = {tuple(sorted(p)) for p in comp.duplicate_bib_pairs}
        self.assertIn(("dup_doi_a", "dup_doi_b"), dup_pairs_set)
        self.assertIn(("dup_arx_a", "dup_arx_b"), dup_pairs_set)
        self.assertIn(("dup_title_a", "dup_title_b"), dup_pairs_set)
        self.assertNotIn(("part2_2022", "prior2022"), dup_pairs_set)

        # English compliance markdown export must contain ZERO Hangul
        comp_md_en = format_compliance_audit_markdown(comp, lang="en")
        self.assertIn("### Double-Blind Anonymity & Cross-Reference Compliance Audit", comp_md_en)
        self.assertNotRegex(comp_md_en, r"[\uac00-\ud7a3]")

        # 18c. Properly anonymized LaTeX (\documentclass[anonymous,review], \nocite{*}, \externaldocument)
        tex_clean = r"""
\documentclass[anonymous,review]{acmart}
\externaldocument{supplementary}
\title{Clean Anonymized Paper}
\author{Bob Lee}
\email{bob@university.edu}
\begin{document}
\section{Introduction}
See \ref{supp:fig1} and \cite{prior2022}. \nocite{*}
\section*{Acknowledgments}
Omitted for blind review.
\end{document}
"""
        clean_tex_bundle = load_manuscript(text=tex_clean, source_type="latex", bibtex_text=bib_source.split("@article{dup_doi_a")[0])
        self.assertTrue(clean_tex_bundle.latex_has_nocite_star)
        clean_tex_comp = audit_manuscript_compliance(clean_tex_bundle, double_blind=True)
        self.assertEqual(clean_tex_comp.issue_count, 0)

        # 18d. Markdown lead email detection (flag real email, allow anonymous/permissions)
        md_leaky = (
            "# Title\nAlice Smith (alice@mit.edu)\n\n"
            "## Abstract\nWe study optimization.\n"
        )
        md_bundle_leaky = load_manuscript(text=md_leaky, source_type="markdown")
        md_comp = audit_manuscript_compliance(md_bundle_leaky, double_blind=True)
        self.assertEqual([iss.issue_type for iss in md_comp.issues], ["author_block_leak"])
        # Defect #9b regression: "## Abstract" must map to "Abstract" and NEVER create a ghost "Methodology" section
        self.assertIn("Abstract", md_bundle_leaky.sections)
        self.assertNotIn("Methodology", md_bundle_leaky.sections)

        # 18e. Challenger regression guards for Defects #2, #3, #4, #5, #6, #7
        # Defect #2: ~\cite, biblatex \parencite/\textcite/\autocite/\footcite, and Appendix-after-References leaks
        tex_d2 = r"""
\documentclass[anonymous]{article}
\begin{document}
\section{Introduction}
In our prior work~\cite{k1}, we studied this.
In our previous study \parencite{k1}, we improved speed.
We previously proposed an approach~\textcite{k1}.
\bibliography{refs}
\appendix
\section{Appendix}
Our code is available at \url{https://github.com/appendixlab/secret-repo}.
\end{document}
"""
        comp_d2 = audit_manuscript_compliance(load_manuscript(text=tex_d2, source_type="latex"), double_blind=True)
        sc_issues = [iss for iss in comp_d2.issues if iss.issue_type == "self_citation_phrasing"]
        self.assertEqual(len(sc_issues), 3)
        url_d2 = [iss for iss in comp_d2.issues if iss.issue_type == "non_anonymous_url"]
        self.assertTrue(any("appendixlab/secret-repo" in iss.target for iss in url_d2))

        md_d2 = (
            "# Paper\n\n## Introduction\nClean text.\n\n## References\n[1] Some Ref.\n\n"
            "## Appendix A\nOur code is available at https://github.com/mdappendix/secret.\n"
        )
        comp_md_d2 = audit_manuscript_compliance(load_manuscript(text=md_d2, source_type="markdown"), double_blind=True)
        self.assertTrue(any("mdappendix/secret" in iss.target for iss in comp_md_d2.issues))

        # Defect #3: NeurIPS \begin{ack}, "anonymous reviewers" false placeholder, numbered/inline MD acks,
        # "funded by NSF", and single non-duplicated grant issue for "supported by NSF Grant No. IIS-2026999."
        tex_d3 = r"""
\documentclass[anonymous]{article}
\begin{document}
\section{Introduction}
This work was supported by NSF Grant No. IIS-2026999.
Another line is funded by NSF award 2026888.
\begin{ack}
We thank the anonymous reviewers and Prof. Alice Smith from Stanford University.
\end{ack}
\end{document}
"""
        comp_d3 = audit_manuscript_compliance(load_manuscript(text=tex_d3, source_type="latex"), double_blind=True)
        ack_grant_d3 = [iss for iss in comp_d3.issues if iss.issue_type == "acknowledgment_or_grant_leak"]
        # Exactly 1 ack (\begin{ack}) + 1 for "supported by NSF Grant No. IIS-2026999" + 1 for "funded by NSF award 2026888" = 3
        self.assertEqual(len(ack_grant_d3), 3)
        self.assertTrue(any(iss.target == "Acknowledgments" for iss in ack_grant_d3))

        md_d3_num = "# Paper\n\n## 7. Acknowledgments\nWe thank Dr. Bob at MIT.\n"
        self.assertTrue(
            any(
                iss.issue_type == "acknowledgment_or_grant_leak"
                for iss in audit_manuscript_compliance(load_manuscript(text=md_d3_num, source_type="markdown")).issues
            )
        )
        md_d3_inline = "# Paper\n\n**Acknowledgments.** We thank Prof. Lee at KAIST.\n"
        self.assertTrue(
            any(
                iss.issue_type == "acknowledgment_or_grant_leak"
                for iss in audit_manuscript_compliance(load_manuscript(text=md_d3_inline, source_type="markdown")).issues
            )
        )

        # Defect #4: LaTeX \~ / \textasciitilde / nested \href URLs + sentence-scoped cues + third-party org guard
        tex_d4 = r"""
\documentclass[anonymous]{article}
\begin{document}
\begin{abstract}
The official PyTorch library is available at \url{https://github.com/pytorch/pytorch}.
Our code is available at \url{https://anonymous.4open.science/r/abc123}. We compare against \url{https://github.com/otherlab/baseline}.
\end{abstract}
\section{Method}
Our implementation is at \href{https://github.com/alice/my\_net}{\texttt{my\_net}}.
Personal pages: \url{https://cs.uni.edu/\~alice/proj} and \url{https://cs.uni.edu/\textasciitilde{}bob/proj}.
\end{document}
"""
        comp_d4 = audit_manuscript_compliance(load_manuscript(text=tex_d4, source_type="latex"), double_blind=True)
        urls_d4 = {iss.target for iss in comp_d4.issues if iss.issue_type == "non_anonymous_url"}
        self.assertIn("https://github.com/alice/my_net", urls_d4)
        self.assertIn("https://cs.uni.edu/~alice/proj", urls_d4)
        self.assertIn("https://cs.uni.edu/~bob/proj", urls_d4)
        self.assertFalse(any("pytorch/pytorch" in u for u in urls_d4))
        self.assertFalse(any("otherlab/baseline" in u for u in urls_d4))
        self.assertFalse(any("anonymous.4open.science" in u for u in urls_d4))

        # Defect #5: \documentclass[anonymous=false]{acmart} & review=false must NOT count as anonymized
        for bad_opt in ("anonymous=false", "review=false", "anonymous=true,final"):
            tex_d5 = rf"""
\documentclass[{bad_opt}]{{acmart}}
\author{{Alice Smith}}
\begin{{document}}Body.\end{{document}}
"""
            comp_d5 = audit_manuscript_compliance(load_manuscript(text=tex_d5, source_type="latex"), double_blind=True)
            self.assertTrue(
                any(iss.issue_type == "author_block_leak" for iss in comp_d5.issues),
                f"Expected author_block_leak for docclass option '{bad_opt}'",
            )
        tex_d5_ok = r"\documentclass[anonymous=true]{acmart}\author{Alice Smith}\begin{document}Body.\end{document}"
        self.assertEqual(
            audit_manuscript_compliance(load_manuscript(text=tex_d5_ok, source_type="latex"), double_blind=True).issue_count,
            0,
        )

        # Defect #6: verbatim / comment environments and inline \verb|...| must be stripped everywhere
        tex_d6 = r"""
\documentclass[anonymous]{article}
\begin{document}
\begin{comment}
\author{Hidden Comment Author}
\cite{ghost_comment}
\label{lbl:comment}
\end{comment}
\begin{verbatim}
\cite{ghost_verb_env}
\ref{ref:verb_env}
https://drive.google.com/file/d/should-ignore
\end{verbatim}
Inline example: \verb|\cite{ghost_inline}\ref{ref:inline}\externaldocument{fake}| and \verb*+\label{lbl:inline}+.
Real broken ref: \ref{real:broken}.
\end{document}
"""
        b_d6 = load_manuscript(text=tex_d6, source_type="latex")
        self.assertEqual(b_d6.latex_cite_keys, [])
        self.assertEqual(b_d6.latex_labels, [])
        self.assertEqual(b_d6.latex_refs, ["real:broken"])
        comp_d6 = audit_manuscript_compliance(b_d6, double_blind=True)
        self.assertEqual(comp_d6.anonymity_issue_count, 0)
        self.assertEqual(comp_d6.broken_ref_labels, ["real:broken"])

        # Defect #7: Korean compliance leaks exported in lang="en" must have ZERO Hangul and ZERO empty ()/('') artifacts
        tex_d7 = r"""
\documentclass{article}
\author{홍길동}
\begin{document}
\section{Introduction}
본 연구진의 선행 연구를 확장한다.
이 연구는 한국연구재단 과제번호 NRF-2025-001의 지원을 받았습니다.
\section*{감사의 글}
홍길동 교수님께 감사드립니다.
\end{document}
"""
        comp_d7 = audit_manuscript_compliance(load_manuscript(text=tex_d7, source_type="latex"), double_blind=True)
        self.assertGreaterEqual(comp_d7.anonymity_issue_count, 3)
        md_d7_en = format_compliance_audit_markdown(comp_d7, lang="en")
        self.assertNotRegex(md_d7_en, r"[\uac00-\ud7a3]")
        self.assertNotIn("('')", md_d7_en)
        self.assertNotIn("()", md_d7_en)
        self.assertNotIn("``", md_d7_en)

        # 18f. Round-2 Challenger regression guards (third-party framework URLs, Abstract Interpretation section, final=false)
        md_third_party_ok = (
            "# Clean Paper\n\n"
            "## Abstract\n"
            "We implement our method in PyTorch (https://github.com/pytorch/pytorch).\n\n"
            "## Methodology\n"
            "We train our model using HuggingFace Transformers (https://github.com/huggingface/transformers).\n"
            "We evaluate our method against the official baseline (https://github.com/facebookresearch/resnet).\n"
            "We implement our method in PyTorch (https://github.com/pytorch/pytorch) and release our code at https://anonymous.4open.science/r/demo.\n"
        )
        comp_tp_ok = audit_manuscript_compliance(
            load_manuscript(text=md_third_party_ok, source_type="markdown"),
            double_blind=True,
        )
        self.assertEqual(
            [iss for iss in comp_tp_ok.issues if iss.issue_type == "non_anonymous_url"],
            [],
        )

        # Compound sentence with third-party framework + author non-anonymous repo flags ONLY the author repo
        md_compound = (
            "# Paper\n\n## Experiments\n"
            "We implement our method in PyTorch (https://github.com/pytorch/pytorch) "
            "and release our code at https://github.com/alicelab/my-repo.\n"
            "Our code is available at https://github.com/facebookresearch/secret-sub.\n"
        )
        comp_compound = audit_manuscript_compliance(
            load_manuscript(text=md_compound, source_type="markdown"),
            double_blind=True,
        )
        urls_compound = {iss.target for iss in comp_compound.issues if iss.issue_type == "non_anonymous_url"}
        self.assertEqual(
            urls_compound,
            {
                "https://github.com/alicelab/my-repo",
                "https://github.com/facebookresearch/secret-sub",
            },
        )

        # Section titled "Abstract Interpretation Framework" must stay in Methodology, NOT swallowed into Abstract
        tex_abs_interp = r"""
\documentclass[anonymous,final=false,preprint=false,camera=false]{acmart}
\title{Static Analysis via Abstract Interpretation}
\author{Alice Smith}
\begin{document}
\begin{abstract}
Brief abstract text here.
\end{abstract}
\section{Introduction}
Intro text here.
\section{Abstract Interpretation Framework}
We formalize a sound Galois connection over interval lattices to verify numerical bounds across twenty distinct abstract transformer verification steps cleanly.
\end{document}
"""
        b_abs_interp = load_manuscript(text=tex_abs_interp, source_type="latex")
        self.assertIn("Abstract", b_abs_interp.sections)
        self.assertIn("Methodology", b_abs_interp.sections)
        self.assertIn("Galois connection", b_abs_interp.sections["Methodology"])
        # final=false, preprint=false, camera=false must NOT override anonymous!
        comp_abs_interp = audit_manuscript_compliance(b_abs_interp, double_blind=True)
        self.assertEqual(comp_abs_interp.issue_count, 0)

        # final=true MUST still override anonymous!
        tex_final_true = r"\documentclass[anonymous,final=true]{acmart}\author{Alice Smith}\begin{document}Body.\end{document}"
        comp_final_true = audit_manuscript_compliance(load_manuscript(text=tex_final_true, source_type="latex"), double_blind=True)
        self.assertTrue(any(iss.issue_type == "author_block_leak" for iss in comp_final_true.issues))

    # ------------------------------------------------------------------
    # 19. Revision Comparison (v1 vs v2), Rebuttal Verification & CLI `compare`
    # ------------------------------------------------------------------
    def test_19_revision_comparison_rebuttal_verification_and_cli_compare(self) -> None:
        from paper_referee.cli import main as cli_main

        v1_tex = r"""
\documentclass{article}
\title{Adaptive Routing Benchmark}
\author{Jane Doe}
\begin{document}
\begin{abstract}
We present an initial adaptive routing benchmark.
\end{abstract}
\section{Introduction}
Routing is important \cite{he2015resnet,oldref2019}.
This work was supported by NSF Grant No. CCF-2023001.
\begin{figure}\label{fig:orphan}\end{figure}
\section{Experiments}
\begin{table}[h]
\caption{Main benchmark.}
\label{tab:main}
\begin{tabular}{lc}
\toprule
Method & Acc ($\uparrow$) \\
\midrule
Base & \textbf{80.0} \\
Ours & 85.0 \\
\bottomrule
\end{tabular}
\end{table}
Table~\ref{tab:main} reports accuracy.
\end{document}
"""
        v1_bib = r"""
@misc{he2015resnet,
  title={Deep Residual Learning for Image Recognition},
  author={He, Kaiming and Zhang, Xiangyu},
  year={2015},
  howpublished={arXiv preprint arXiv:1512.03385}
}
@article{oldref2019,
  title={Legacy Routing Baseline},
  author={Old, Sam},
  journal={Transport J},
  year={2019}
}
"""
        v2_tex = r"""
\documentclass[anonymous]{article}
\title{Adaptive Routing Benchmark}
\author{Anonymous Authors}
\begin{document}
\begin{abstract}
We present a revised adaptive routing benchmark with expanded ablations and variance bars.
\end{abstract}
\section{Introduction}
Routing is important \cite{he2015resnet,newbase2024}.
Figure~\ref{fig:orphan} illustrates the architecture, and Eq.~\ref{eq:broken_v2} defines the loss.
\begin{figure}\label{fig:orphan}\end{figure}
\section{Experiments}
\begin{table}[h]
\caption{Main benchmark across 5 random seeds.}
\label{tab:main}
\begin{tabular}{lc}
\toprule
Method & Acc ($\uparrow$) \\
\midrule
Base & 80.0 $\pm$ 0.4 \\
Ours & \textbf{85.0 $\pm$ 0.3} \\
\bottomrule
\end{tabular}
\end{table}
Table~\ref{tab:main} reports accuracy with dispersion across 5 seeds.
\end{document}
"""
        v2_bib = r"""
@inproceedings{he2015resnet,
  title={Deep Residual Learning for Image Recognition},
  author={He, Kaiming and Zhang, Xiangyu},
  booktitle={Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition (CVPR)},
  year={2016},
  doi={10.1109/cvpr.2016.90}
}
@article{newbase2024,
  title={Modern Neural Routing},
  author={Kim, Hana},
  journal={Transportation Science},
  year={2024},
  doi={10.1287/trsc.2024.0001}
}
"""
        reg = VenueRegistry()
        venue = reg.get_venue("neurips_icml")
        b1 = load_manuscript(text=v1_tex, filename="v1.tex", source_type="latex", bibtex_text=v1_bib)
        b2 = load_manuscript(text=v2_tex, filename="v2.tex", source_type="latex", bibtex_text=v2_bib)

        diff = compare_manuscript_revisions(
            b1,
            b2,
            venue,
            check_urls=False,
            check_citations=False,
            check_tables=True,
            check_compliance=True,
            double_blind=True,
        )
        self.assertGreater(diff.abstract_word_delta, 0)
        self.assertGreater(diff.overall_change_ratio, 0.05)
        self.assertTrue(len(diff.section_deltas) >= 2)
        self.assertTrue(any("fig:orphan" in item for item in diff.resolved_issues_en))
        self.assertTrue(any("bold_mismatch" in item for item in diff.resolved_issues_en))
        self.assertTrue(any("author_block_leak" in item for item in diff.resolved_issues_en))
        self.assertTrue(any("eq:broken_v2" in item for item in diff.new_issues_en))
        self.assertTrue(any("newbase2024" in c for c in diff.added_citations))
        self.assertTrue(any("oldref2019" in c for c in diff.removed_citations))
        self.assertTrue(any("he2015resnet" in c and "CVPR" in c for c in diff.upgraded_citations))
        for txt_en in (*diff.resolved_issues_en, *diff.persisting_issues_en, *diff.new_issues_en):
            self.assertNotRegex(txt_en, r"[\uac00-\ud7a3]")

        # Optional Stage 1 score delta calculation
        s1_before = Stage1Report(
            venue_key=venue.key,
            venue_name=venue.name,
            overall_score=61.0,
            verdict="Major Revision",
            verdict_label_ko="수정 후 재심사 (Major Revision)",
            desk_pass_prob=0.65,
            reviewer_scores=[
                Stage1ReviewerScore(id="rev_1", name="R1", role="Theory Reviewer", score=58.0, top_verdict_label="Major Revision")
            ],
            part_scores=[
                Stage1PartScore(key="part_4_experiments", label="Part 4 · 실험", score=55.0)
            ],
            harness_report=diff.base_harness,
        )
        s1_after = Stage1Report(
            venue_key=venue.key,
            venue_name=venue.name,
            overall_score=76.5,
            verdict="Minor Revision",
            verdict_label_ko="수정 후 게재 (Minor Revision)",
            desk_pass_prob=0.88,
            reviewer_scores=[
                Stage1ReviewerScore(id="rev_1", name="R1", role="Theory Reviewer", score=74.0, top_verdict_label="Minor Revision")
            ],
            part_scores=[
                Stage1PartScore(key="part_4_experiments", label="Part 4 · 실험", score=78.0)
            ],
            harness_report=diff.revised_harness,
        )
        diff_s1 = compare_manuscript_revisions(
            b1,
            b2,
            venue,
            base_stage1=s1_before,
            revised_stage1=s1_after,
            check_urls=False,
            check_citations=False,
        )
        self.assertTrue(diff_s1.has_stage1_delta)
        self.assertAlmostEqual(diff_s1.overall_score_delta, 15.5, places=1)
        self.assertAlmostEqual(diff_s1.desk_pass_delta, 0.23, places=3)
        self.assertEqual(diff_s1.reviewer_deltas[0].score_delta, 16.0)
        self.assertEqual(diff_s1.part_deltas[0].score_delta, 23.0)

        # Reviewer comment point extraction
        comments = (
            "Reviewer 1:\n"
            "W1: Table 1 bold formatting is wrong and lacks std.\n"
            "Reviewer feedback also applies to the abstract.\n"
            "Q1: Upgrade the ResNet arXiv citation to CVPR 2016.\n"
            "Reviewer 2:\n"
            "1. Anonymize the author block and grant disclosure.\n"
            "- Reference Figure fig:orphan in the main text.\n"
        )
        pts = extract_reviewer_points(comments)
        self.assertEqual([p["id"] for p in pts], ["R1-W1", "R1-Q1", "R2-1", "R2-2"])
        self.assertIn("Reviewer feedback", pts[0]["text"])

        # Mocked stream_rebuttal_verification (OpenAI SSE)
        captured_prompts: list[str] = []

        def mock_sse_handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode("utf-8"))
            captured_prompts.append(body["messages"][-1]["content"])
            sse = (
                'data: {"choices":[{"delta":{"content":"## 1. Point-by-Point Fulfillment Verification Matrix\\n\\n"}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"R1-W1 Fulfilled; new regression eq:broken_v2 flagged."}}]}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})

        mock_client = httpx.Client(transport=httpx.MockTransport(mock_sse_handler))
        cfg = ProviderConfig(provider="openai", stage2_model="gpt-6.2-sol", api_key="sk-mock-rev")
        verif_text = "".join(
            stream_rebuttal_verification(
                b1,
                b2,
                diff_s1,
                reviewer_comments=comments,
                author_rebuttal="R1-W1: Fixed Table 1 bold and added 5-seed std.",
                venue_key=venue.key,
                config=cfg,
                registry=reg,
                lang="en",
                http_client=mock_client,
            )
        )
        self.assertIn("Fulfillment Verification Matrix", verif_text)
        self.assertIn("eq:broken_v2", verif_text)
        self.assertTrue(captured_prompts and "R1-W1" in captured_prompts[0])

        # English revision Markdown export must contain ZERO Hangul
        md_en = format_revision_diff_markdown(diff_s1, verification_markdown=verif_text, lang="en")
        self.assertIn("# Paper Referee Revision Comparison Report", md_en)
        self.assertIn("## Stage 1 Screening Score Delta", md_en)
        self.assertIn("## Rebuttal Fulfillment Verification", md_en)
        self.assertNotRegex(md_en, r"[\uac00-\ud7a3]")

        md_ko = format_revision_diff_markdown(diff_s1, verification_markdown=verif_text, lang="ko")
        self.assertIn("# Paper Referee 개정판 전후 비교 리포트", md_ko)

        # CLI `audit --single-blind` & `compare` end-to-end tests
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            p_v1 = tmp / "v1.tex"
            p_v1_bib = tmp / "v1.bib"
            p_v2 = tmp / "v2.tex"
            p_v2_bib = tmp / "v2.bib"
            p_audit_md = tmp / "audit_out.md"
            p_cmp_md = tmp / "compare_out.md"
            p_v1.write_text(v1_tex, encoding="utf-8")
            p_v1_bib.write_text(v1_bib, encoding="utf-8")
            p_v2.write_text(v2_tex, encoding="utf-8")
            p_v2_bib.write_text(v2_bib, encoding="utf-8")

            rc_audit = cli_main(
                [
                    "audit",
                    str(p_v1),
                    "--bib",
                    str(p_v1_bib),
                    "--single-blind",
                    "--no-urls",
                    "--no-citations",
                    "--lang",
                    "en",
                    "--out",
                    str(p_audit_md),
                ]
            )
            self.assertEqual(rc_audit, 0)
            audit_md_text = p_audit_md.read_text(encoding="utf-8")
            self.assertIn("Double-Blind `Skipped (Single-Blind)`", audit_md_text)
            self.assertNotRegex(audit_md_text, r"[\uac00-\ud7a3]")

            rc_cmp = cli_main(
                [
                    "compare",
                    str(p_v1),
                    str(p_v2),
                    "--v1-bib",
                    str(p_v1_bib),
                    "--v2-bib",
                    str(p_v2_bib),
                    "--no-urls",
                    "--no-citations",
                    "--lang",
                    "en",
                    "--out",
                    str(p_cmp_md),
                ]
            )
            self.assertEqual(rc_cmp, 0)
            cmp_md_text = p_cmp_md.read_text(encoding="utf-8")
            self.assertIn("# Paper Referee Revision Comparison Report", cmp_md_text)
            self.assertIn("eq:broken_v2", cmp_md_text)
            self.assertNotRegex(cmp_md_text, r"[\uac00-\ud7a3]")

        # Challenger regression guards for Defects #1, #8, #9a
        # Defect #1: extract_reviewer_points (bold Area Chair, R2 switch, prose across reviewers, multi-paragraph, unique IDs)
        pts_ac = extract_reviewer_points("**Area Chair:**\nPlease reconcile reviewer disagreements.")
        self.assertEqual(len(pts_ac), 1)
        self.assertEqual(pts_ac[0]["id"], "AC-1")
        self.assertEqual(pts_ac[0]["reviewer"], "Area Chair")
        self.assertNotEqual(pts_ac[0]["text"], "**")

        pts_r_switch = extract_reviewer_points("R1: Fix Table 1.\nR2: Add ablations.")
        self.assertEqual([(p["id"], p["reviewer"]) for p in pts_r_switch], [("R1-1", "Reviewer 1"), ("R2-1", "Reviewer 2")])

        pts_prose_switch = extract_reviewer_points(
            "Reviewer 1:\nW1: Missing baseline.\n\nReviewer 2:\nThe experiments lack error bars."
        )
        self.assertEqual([(p["id"], p["reviewer"]) for p in pts_prose_switch], [("R1-W1", "Reviewer 1"), ("R2-1", "Reviewer 2")])

        pts_paras = extract_reviewer_points("First para.\n\nSecond para.\n\nThird para.")
        self.assertEqual([p["id"] for p in pts_paras], ["P1", "P2", "P3"])

        pts_dup_tags = extract_reviewer_points("Reviewer 1:\nW1: First.\nW1: Second.")
        self.assertEqual([p["id"] for p in pts_dup_tags], ["R1-W1", "R1-W1-2"])

        # Defect #8a: consolidated uncited_bib_entry (7 -> 6) resolves 1, persists 6, introduces 0 new regressions
        seven_bib = "\n".join(
            f"@article{{u{i}, title={{Unique Study Number {i} on Optimization}}, author={{Author{i}, A.}}, year={{202{i % 5}}}}}"
            for i in range(1, 9)
        )
        tex_7uncited = r"\documentclass[anonymous]{article}\begin{document}\section{Intro}Cite \cite{u8}.\bibliography{refs}\end{document}"
        tex_6uncited = r"\documentclass[anonymous]{article}\begin{document}\section{Intro}Cite \cite{u8,u1}.\bibliography{refs}\end{document}"
        diff_uncited = compare_manuscript_revisions(
            load_manuscript(text=tex_7uncited, source_type="latex", bibtex_text=seven_bib),
            load_manuscript(text=tex_6uncited, source_type="latex", bibtex_text=seven_bib),
            venue,
            check_urls=False,
            check_citations=False,
        )
        self.assertTrue(any("u1" in item for item in diff_uncited.resolved_issues_en))
        self.assertEqual(len([it for it in diff_uncited.persisting_issues_en if "uncited_bib_entry" in it]), 6)
        self.assertEqual(len([it for it in diff_uncited.new_issues_en if "uncited_bib_entry" in it]), 0)

        # Defect #8b: shifted numeric citation [1] -> [2] remains persisting (NOT resolved + new)
        from paper_referee.models import CitationAuditItem, CitationAuditReport, CitationEntry, HarnessReport

        retracted_v1 = CitationEntry(
            key="ref_1", title="Retracted Medical Study", doi="10.1016/s0140-6736(97)11096-0", year=1998, source="text"
        )
        retracted_v2 = CitationEntry(
            key="ref_2", title="Retracted Medical Study", doi="10.1016/s0140-6736(97)11096-0", year=1998, source="text"
        )
        h_shift_v1 = HarnessReport(
            body_word_count=5000,
            citation_audit=CitationAuditReport(
                total_extracted=1, total_checked=1, retracted_count=1,
                items=[CitationAuditItem(entry=retracted_v1, status="retracted", is_retracted=True)],
            ),
        )
        h_shift_v2 = HarnessReport(
            body_word_count=5000,
            citation_audit=CitationAuditReport(
                total_extracted=2, total_checked=2, verified_count=1, retracted_count=1,
                items=[
                    CitationAuditItem(entry=CitationEntry(key="ref_1", title="New Good Paper", doi="10.1038/nature14539", year=2015), status="verified"),
                    CitationAuditItem(entry=retracted_v2, status="retracted", is_retracted=True),
                ],
            ),
        )
        b_shift_v1 = load_manuscript(text="# T\n## Abstract\nA.\n## Intro\nB.", source_type="markdown")
        b_shift_v2 = load_manuscript(text="# T\n## Abstract\nA.\n## Intro\nB.", source_type="markdown")
        diff_shift = compare_manuscript_revisions(
            b_shift_v1, b_shift_v2, venue, base_harness=h_shift_v1, revised_harness=h_shift_v2
        )
        self.assertEqual(len(diff_shift.resolved_issues_en), 0)
        self.assertEqual(len(diff_shift.new_issues_en), 0)
        self.assertEqual(len(diff_shift.persisting_issues_en), 1)
        self.assertIn("retracted", diff_shift.persisting_issues_en[0])

        # Defect #9a: Markdown/text preprint upgraded to published publisher DOI (even with empty venue & arXiv still mentioned)
        md_v1_up = (
            "# Title\n\n## Abstract\nShort abstract.\n\n## Introduction\nSee [1].\n\n## References\n"
            "[1] K. He, X. Zhang, S. Ren, and J. Sun. Deep Residual Learning for Image Recognition. "
            "arXiv preprint arXiv:1512.03385, 2015.\n"
        )
        md_v2_up = (
            "# Title\n\n## Abstract\nShort abstract revised.\n\n## Introduction\nSee [1].\n\n## References\n"
            "[1] K. He, X. Zhang, S. Ren, and J. Sun. Deep Residual Learning for Image Recognition. "
            "CVPR 2016. doi:10.1109/CVPR.2016.90 (arXiv:1512.03385).\n"
        )
        diff_md_up = compare_manuscript_revisions(
            load_manuscript(text=md_v1_up, source_type="markdown"),
            load_manuscript(text=md_v2_up, source_type="markdown"),
            venue,
            check_urls=False,
            check_citations=False,
        )
        self.assertEqual(len(diff_md_up.upgraded_citations), 1)
        self.assertIn("10.1109/cvpr.2016.90", diff_md_up.upgraded_citations[0].lower())

    # ------------------------------------------------------------------
    # 16. Full-Codebase 4-Way Parallel Challenger Regression Suite
    # ------------------------------------------------------------------
    def test_20_full_codebase_challenger_regressions(self) -> None:
        import math
        import unicodedata

        from paper_referee.citations import (
            _clean_latex_text,
            _crossref_is_retracted,
            normalize_doi,
        )
        from paper_referee.compliance import audit_manuscript_compliance
        from paper_referee.exporter import (
            format_citation_audit_markdown,
            format_compliance_audit_markdown,
            format_harness_warnings_en,
        )
        from paper_referee.models import (
            CitationAuditItem,
            CitationAuditReport,
            CitationEntry,
            ComplianceAuditReport,
            ComplianceIssue,
            HarnessReport,
            ManuscriptBundle,
        )
        from paper_referee.openalex import reconstruct_openalex_abstract

        # 1. NaN / Inf probability calibration and Stage 1 choice fallback
        self.assertEqual(probs_to_score_and_confidence([float("nan"), 0.0, 0.0, 1.0]), (50.0, 0.0))
        self.assertEqual(probs_to_score_and_confidence([float("-inf"), 0.0, 0.0, 1.0]), (50.0, 0.0))
        choice_body = (
            '{"choices":[{"message":{"content":"{\\"scores\\":[],\\"nouls\\":[],'
            '\\"choices\\":[{\\"question_key\\":\\"dom\\",\\"choice\\":\\"ai_ml\\",'
            '\\"top_probs\\":[{\\"option\\":\\"ai_ml\\",\\"prob\\":Infinity},'
            '{\\"option\\":\\"other\\",\\"prob\\":0.1}]}]}"}}]}'
        )
        cli_nan = httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(
                    200,
                    content=choice_body.encode("utf-8"),
                    headers={"content-type": "application/json"},
                )
            )
        )
        res_nan = evaluate_stage1_questions(
            ManuscriptBundle(source_type="markdown", title="T", full_text="Body."),
            {"dom": {"type": "choice", "instructions": "Pick", "criteria": {"ai_ml": "AI", "other": "Other"}}},
            ProviderConfig(
                provider="openai_compatible",
                base_url="http://localhost:11434/v1",
                stage1_model="qwen",
            ),
            http_client=cli_nan,
        )
        self.assertEqual(res_nan["answers"]["dom"]["confidence"], 0.0)
        self.assertEqual(res_nan["answers"]["dom"]["probabilities"], {"ai_ml": 0.5, "other": 0.5})
        json.dumps(res_nan, allow_nan=False)

        # 2. BibTeX # concat, inline % comments, uppercase AND, balanced DOI ), TeX letters, dead-DOI mismatch
        self.assertEqual(normalize_doi("10.1000/test(1)"), "10.1000/test(1)")
        self.assertIsNone(normalize_doi("10.5"))
        self.assertIsNone(normalize_doi("10.1000/foo, bar"))
        self.assertEqual(_clean_latex_text(r"\textbf{Graph} \textit{Net}"), "Graph Net")
        self.assertTrue(compute_author_overlap([r"M\o ller, S\o ren"], ["Søren Møller"])[1])
        self.assertTrue(compute_author_overlap([r"A.~Vaswani"], ["Ashish Vaswani"])[1])
        self.assertTrue(_crossref_is_retracted({"title": "Retraction Notice: Bad Paper"}))

        bib_edge = (
            '@misc{edge2020,\n'
            '  title = "Attention" # " Is All You Need", % comment\n'
            '  author = {Ashish Vaswani AND Noam Shazeer AND Niki Parmar},\n'
            '  year = {2020}\n'
            '}\n'
        )
        parsed_edge = parse_bibtex_entries(bib_edge)
        self.assertEqual(len(parsed_edge), 1)
        self.assertEqual(parsed_edge[0].title, "Attention Is All You Need")
        self.assertEqual(len(parsed_edge[0].authors), 3)

        def dead_doi_handler(request: httpx.Request) -> httpx.Response:
            u = str(request.url)
            if "filter=" in u:
                return httpx.Response(200, json={"results": []})
            if "search=" in u:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "doi": "https://doi.org/10.5555/3295222.3295349",
                                "title": "Attention Is All You Need",
                                "publication_year": 2017,
                                "is_retracted": False,
                            }
                        ]
                    },
                )
            return httpx.Response(404, json={})

        dead_item = audit_citations(
            [
                CitationEntry(
                    key="bad_doi",
                    title="Attention Is All You Need",
                    year=2017,
                    doi="10.9999/fake.doi.999",
                    source="bibtex",
                )
            ],
            http_client=httpx.Client(transport=httpx.MockTransport(dead_doi_handler)),
            resolve_preprint_upgrades=False,
        ).items[0]
        self.assertEqual(dead_item.status, "metadata_mismatch")
        self.assertEqual(reconstruct_openalex_abstract({"bad": [True, -1], "Hello": [0], "world": [1]}), "Hello world")

        # 3. Tables: scientific notation, siunitx shorthands, longtable ordering, 1e6 percentage tolerance, NeurIPS ack
        sci_tex = (
            r"\documentclass[anonymous]{article}\begin{document}"
            r"In Table 1, accuracy reaches 99.9\%."
            r"\begin{longtable}{lcc}\toprule M & FLOPs & Acc ($\uparrow$) \\ \midrule "
            r"Base & 1e6 & 70.0 \\ Ours & 1e6 & \textbf{80.0} \\ \bottomrule\end{longtable}"
            r"\begin{table}\begin{tabular}{lc}\toprule M & Latency ($\downarrow$) \\ \midrule "
            r"Ours & \textbf{\SI{450}{\ms}} \\ Base & \SI{1.2}{\s} \\ \bottomrule\end{tabular}\end{table}"
            r"\section*{Acknowledgments and Disclosure of Funding}We thank Prof. Alice at Stanford."
            r"\end{document}"
        )
        sci_bundle = load_manuscript(text=sci_tex, source_type="latex")
        sci_tbl = audit_manuscript_tables(sci_bundle)
        self.assertEqual(sci_tbl.tables_parsed, 2)
        self.assertEqual(sci_tbl.bold_mismatch_count, 0)
        self.assertEqual(sci_tbl.text_table_mismatch_count, 1)
        sci_comp = audit_manuscript_compliance(sci_bundle, double_blind=True)
        self.assertTrue(any(i.issue_type == "acknowledgment_or_grant_leak" for i in sci_comp.issues))

        # 4. Zero Hangul (including NFD Jamo) in English exports without dropping Retracted/Timeout warnings
        hangul_any = r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]"
        h_ko = HarnessReport(
            unreferenced_labels=["fig:결과"],
            external_url_status={"https://ex.com/t": "시간 초과"},
        )
        w_en = format_harness_warnings_en(h_ko)
        self.assertTrue(any("timeout" in w.lower() or "failed" in w.lower() for w in w_en))
        for w in w_en:
            self.assertNotRegex(w, hangul_any)

        ca_ko = CitationAuditReport(
            retracted_count=1,
            items=[
                CitationAuditItem(
                    entry=CitationEntry(key="김2024", title="자율주행"),
                    status="retracted",
                    reason="김2024 철회",
                )
            ],
            warnings_en=["Retracted Citation Warning: 1 (김2024)."],
        )
        cm_en = format_citation_audit_markdown(ca_ko, lang="en")
        self.assertIn("Retracted Citation Warning", cm_en)
        self.assertNotRegex(cm_en, hangul_any)

        nfd_txt = unicodedata.normalize("NFD", "우리 연구")
        comp_nfd = ComplianceAuditReport(
            issue_count=1,
            issues=[
                ComplianceIssue(
                    issue_type="self_citation_phrasing",
                    category="anonymity",
                    target=nfd_txt,
                    detail_ko="한국어",
                    detail_en="Found " + nfd_txt,
                )
            ],
        )
        self.assertNotRegex(format_compliance_audit_markdown(comp_nfd, lang="en"), hangul_any)


if __name__ == "__main__":
    unittest.main(verbosity=2)
