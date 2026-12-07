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
    VenueRegistry,
    VenueSpec,
    audit_citations,
    build_stage1_questions,
    export_review_markdown,
    generate_structured,
    inspect_manuscript_harness,
    list_available_models,
    load_manuscript,
    probs_to_score_and_confidence,
    run_stage1_screening,
    stream_stage2_review,
    stream_text_feedback,
    synthesize_custom_venue,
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
