"""Verification suite for separated Minimal Academic Workbench Web Studio and repo hygiene."""

from __future__ import annotations

import io
from pathlib import Path
import re
import tempfile
import time
import unittest
from unittest import mock

from paper_referee import ReviewerPersona, VenueRegistry, VenueSpec
from paper_referee.web import create_app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "src" / "paper_referee" / "web"


def _make_mock_stage1_answers(questions: dict) -> dict:
    answers: dict = {}
    for qk, qv in questions.items():
        qtype = qv["type"]
        if qtype == "choice":
            opts = list(qv["criteria"].keys())
            first = "nlp_llm" if "nlp_llm" in opts else ("cs.CL" if "cs.CL" in opts else opts[0])
            probs = {k: (0.72 if k == first else round(0.28 / max(1, len(opts) - 1), 4)) for k in opts}
            answers[qk] = {"type": "choice", "choice": first, "confidence": 0.85, "probabilities": probs}
        elif qtype == "noul":
            prob = 0.91 if qk in ("desk_pass", "fit_neurips_icml", "fit_acl_emnlp") else 0.22
            answers[qk] = {"type": "noul", "noul": prob, "confidence": 0.86}
        elif qtype == "score":
            answers[qk] = {
                "type": "score",
                "score": 2.15,
                "confidence": 0.78,
                "probabilities": {"0": 0.05, "1": 0.15, "2": 0.55, "3": 0.25},
                "legend": {str(i): desc for i, desc in enumerate(qv["criteria"])},
            }
    return {"answers": answers, "usage": {"total_input_tokens": 1800, "total_output_tokens": 0}}


class TestWebReferee(unittest.TestCase):
    # ------------------------------------------------------------------
    # 1. Flask Web Studio API & UI Contract Verification
    # ------------------------------------------------------------------
    def test_01_web_endpoints_manuscript_stage1_stage2_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            custom_store = Path(tmpdir) / "custom_venues.json"
            app = create_app(custom_store_path=custom_store)
            client = app.test_client()

            # 1a. GET /
            res_home = client.get("/")
            self.assertEqual(res_home.status_code, 200)
            html = res_home.get_data(as_text=True)
            self.assertIn('id="citationAuditBox"', html)
            self.assertIn('id="arxivRecBox"', html)
            self.assertIn('class="lang-switch"', html)
            self.assertIn('data-lang="en"', html)
            self.assertIn('data-lang="ko"', html)
            self.assertIn('href="static/style.css"', html)
            self.assertIn('src="static/app.js"', html)
            self.assertNotIn("sampleChips", html)
            self.assertNotIn('value="2305.10601"', html)

            # 1b. GET /api/providers (4 providers, zero raw keys leaked)
            res_prov = client.get("/api/providers")
            self.assertEqual(res_prov.status_code, 200)
            prov_text = res_prov.get_data(as_text=True)
            self.assertNotIn("AI" + "za", prov_text)
            prov_data = res_prov.get_json()
            self.assertTrue(prov_data["ok"])
            self.assertEqual(
                set(prov_data["providers"].keys()),
                {"gemini", "openai", "anthropic", "openai_compatible"},
            )
            for val in prov_data["server_keys"].values():
                self.assertIsInstance(val, bool)

            # 1c. GET /api/venues (unified 65-venue Q1 catalog)
            res_v = client.get("/api/venues")
            self.assertEqual(res_v.status_code, 200)
            vdata = res_v.get_json()
            self.assertEqual(vdata["catalog_id"], "q1_venues")
            self.assertEqual(len(vdata["venues"]), 65)
            self.assertNotIn("sample_papers", vdata)

            # 1d. DELETE built-in venue must be rejected (400)
            res_del_builtin = client.delete("/api/venues/scs")
            self.assertEqual(res_del_builtin.status_code, 400)
            self.assertFalse(res_del_builtin.get_json()["ok"])

            # 1e. POST /api/venues/synthesize & DELETE custom venue
            def fake_synth(journal_name, cfg, registry=None, save=True, **_kw):
                personas = [
                    ReviewerPersona(
                        id=f"rev_{i}",
                        name=f"Persona {i}",
                        role=f"Role {i}",
                        focus=f"Focus {i}",
                        system_prompt=f"Prompt {i}",
                    )
                    for i in range(1, 5)
                ]
                spec = VenueSpec(
                    key="custom_jom",
                    name=journal_name,
                    short_name=journal_name,
                    domain="or_optimization",
                    publisher="Wiley",
                    issn="0272-6963",
                    scope_summary="Empirical operations management research.",
                    custom_personas=personas,
                    is_custom=True,
                )
                return registry.add_custom_venue(spec, personas, persist=True) if (save and registry) else spec

            with mock.patch("paper_referee.web.app.synthesize_custom_venue", side_effect=fake_synth):
                res_synth = client.post(
                    "/api/venues/synthesize",
                    json={"journal_name": "Journal of Operations Management", "provider": "openai", "api_key": "sk-mock"},
                )
            self.assertEqual(res_synth.status_code, 200)
            synth_data = res_synth.get_json()
            self.assertTrue(synth_data["ok"])
            self.assertEqual(synth_data["venue"]["key"], "custom_jom")
            self.assertEqual(len(synth_data["personas"]), 4)
            self.assertEqual(len(synth_data["venues"]), 66)

            res_del_custom = client.delete("/api/venues/custom_jom")
            self.assertEqual(res_del_custom.status_code, 200)
            self.assertEqual(len(res_del_custom.get_json()["venues"]), 65)

            # 1f. POST /api/upload_manuscript (LaTeX .tex + .bib)
            tex_bytes = (
                r"\documentclass{article}"
                r"\title{Web Studio LaTeX Verification Manuscript}"
                r"\begin{document}"
                r"\begin{abstract}Testing separated Flask upload with BibTeX and unreferenced labels.\end{abstract}"
                r"\section{Introduction}See Table~\ref{tab:main} and \cite{lecun2015,wakefield1998}."
                r"\begin{table}\label{tab:main}\end{table}"
                r"\begin{figure}\label{fig:orphan}\end{figure}"
                r"\end{document}"
            ).encode("utf-8")
            bib_bytes = (
                "@article{lecun2015, title={Deep learning}, author={LeCun, Y.}, year={2015}, doi={10.1038/nature14539}}\n"
                "@article{wakefield1998, title={Ileal-lymphoid-nodular hyperplasia}, author={Wakefield, A.}, year={1998}, doi={10.1016/S0140-6736(97)11096-0}}\n"
            ).encode("utf-8")

            res_up = client.post(
                "/api/upload_manuscript",
                data={
                    "file": (io.BytesIO(tex_bytes), "manuscript.tex"),
                    "bib_file": (io.BytesIO(bib_bytes), "refs.bib"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(res_up.status_code, 200)
            up_data = res_up.get_json()
            self.assertTrue(up_data["ok"])
            self.assertEqual(up_data["source_type"], "latex")
            self.assertTrue(up_data["has_bibtex"])
            self.assertEqual(up_data["citations_count"], 2)

            # 1g. POST /api/stage1 (live OpenAlex citation audit + mocked LLM decision answers across 65 venues)
            def fake_eval(bundle, questions, config, **_kwargs):
                return _make_mock_stage1_answers(questions)

            with mock.patch("paper_referee.workflow.evaluate_stage1_questions", side_effect=fake_eval):
                res_s1 = client.post(
                    "/api/stage1",
                    json={
                        "venue_key": "neurips_icml",
                        "provider": "gemini",
                        "stage1_model": "gemini-decision-1",
                        "check_urls": False,
                        "check_citations": True,
                    },
                )
            self.assertEqual(res_s1.status_code, 200)
            s1_data = res_s1.get_json()
            self.assertTrue(s1_data["ok"])
            rep = s1_data["report"]
            self.assertIn("flowchart TD", s1_data["mermaid_graph"])
            self.assertEqual(rep["harness_report"]["unreferenced_labels"], ["fig:orphan"])
            ca = rep["harness_report"]["citation_audit"]
            self.assertEqual(ca["verified_count"], 1)
            self.assertEqual(ca["retracted_count"], 1)
            self.assertEqual(len(rep["reviewer_scores"]), 4)
            self.assertEqual(len(rep["part_scores"]), 5)
            self.assertEqual(len(rep["arxiv_recommendations"]), 18)
            self.assertEqual(len(rep["all_venue_fits"]), 65)

            # 1h. POST /api/stage2/start (with lang="en") + polling GET /api/stage2/status/<job_id>
            captured_stage2_kwargs: dict = {}

            def fake_stage2_stream(*_args, **kwargs):
                captured_stage2_kwargs.update(kwargs)
                yield "## 1. Major Weaknesses\n\n"
                yield "Table 1 is referenced, while `fig:orphan` is unreferenced and retracted citation `wakefield1998` must be removed."

            with mock.patch("paper_referee.web.app.stream_stage2_review", side_effect=fake_stage2_stream):
                res_s2_start = client.post(
                    "/api/stage2/start",
                    json={
                        "mode": "critique",
                        "provider": "openai",
                        "stage2_model": "gpt-6.2-sol",
                        "api_key": "sk-mock-stage2",
                        "lang": "en",
                    },
                )
                self.assertEqual(res_s2_start.status_code, 200)
                job_id = res_s2_start.get_json()["job_id"]

                status_data = None
                for _ in range(40):
                    res_poll = client.get(f"/api/stage2/status/{job_id}")
                    self.assertEqual(res_poll.status_code, 200)
                    status_data = res_poll.get_json()
                    if status_data["status"] in ("done", "error"):
                        break
                    time.sleep(0.05)

            self.assertIsNotNone(status_data)
            self.assertEqual(status_data["status"], "done")
            self.assertEqual(captured_stage2_kwargs.get("lang"), "en")
            self.assertGreaterEqual(status_data["chunks_count"], 2)
            self.assertIn("fig:orphan", status_data["text"])
            self.assertIsNone(status_data["error"])

            # 1i. POST /api/export_markdown (inherits lang="en" from Stage 2, and explicit lang="ko")
            res_exp_en = client.post("/api/export_markdown", json={})
            self.assertEqual(res_exp_en.status_code, 200)
            self.assertIn("text/markdown", res_exp_en.content_type)
            md_en = res_exp_en.get_data(as_text=True)
            self.assertIn("# Paper Referee Review Report", md_en)
            self.assertIn("## Stage 2 Deep Analysis", md_en)
            self.assertIn("Citation & Retraction Audit", md_en)
            self.assertIn("Below Recommended", md_en)
            en_main_body = md_en.split("### Harness, Context & Loop Execution Log")[0]
            self.assertNotIn("권장 하한 미달", en_main_body)
            self.assertNotRegex(
                en_main_body,
                r"[\uac00-\ud7a3]",
                "English Stage 1 & Citation Audit export sections must not leak Korean text",
            )
            self.assertIn("Retracted", md_en)
            self.assertIn("fig:orphan", md_en)

            res_exp_ko = client.post("/api/export_markdown", json={"lang": "ko"})
            self.assertEqual(res_exp_ko.status_code, 200)
            md_ko = res_exp_ko.get_data(as_text=True)
            self.assertIn("# Paper Referee 심사 리포트", md_ko)
            self.assertIn("## Stage 2 심층 분석", md_ko)

    # ------------------------------------------------------------------
    # 2. Static Relative Paths & Minimal Workbench Design Discipline
    # ------------------------------------------------------------------
    def test_02_static_relative_paths_and_minimal_ui_invariants(self) -> None:
        html = (WEB_DIR / "templates" / "index.html").read_text(encoding="utf-8")
        css = (WEB_DIR / "static" / "style.css").read_text(encoding="utf-8")
        js = (WEB_DIR / "static" / "app.js").read_text(encoding="utf-8")

        self.assertNotRegex(html, r"""["']/static/""")
        self.assertNotRegex(html, r"""["']/api/""")
        self.assertNotRegex(js, r"""["']/static/""")
        self.assertNotRegex(js, r"""["']/api/""")
        self.assertIn('href="static/style.css"', html)
        self.assertIn('src="static/app.js"', html)
        self.assertIn('fetch("api/stage1"', js)
        self.assertIn('fetch("api/venues/synthesize"', js)

        # Minimal Academic Workbench invariants (anti-AI-cliché discipline)
        self.assertNotIn("linear-gradient", css)
        self.assertNotIn("999px", css)
        self.assertNotIn("sampleChips", html)
        self.assertNotIn('value="2305.10601"', html)
        self.assertEqual(VenueRegistry().sample_papers, {})

    # ------------------------------------------------------------------
    # 3. Repo-Wide Hygiene & Legacy / Seminar Cleanup Verification
    # ------------------------------------------------------------------
    def test_03_repo_wide_hygiene_and_legacy_cleanup(self) -> None:
        for forbidden_rel in (
            "notebooks",
            "scripts/build_" + "co" + "lab_notebook.py",
            "src/review_agent.py",
            "scripts/run_web_ui.py",
            "tests/test_review_agent.py",
            "slides",
            "docs/presentation_guide.md",
            "src/paper_referee/presets/core_venues.json",
            "src/paper_referee/presets/sem_" + "lab_q1.json",
        ):
            self.assertFalse(
                (PROJECT_ROOT / forbidden_rel).exists(),
                f"Removed artifact should not exist: {forbidden_rel}",
            )

        self.assertTrue((PROJECT_ROOT / "src/paper_referee/presets/q1_venues.json").is_file())
        readme_en = PROJECT_ROOT / "README.md"
        readme_ko = PROJECT_ROOT / "README.ko.md"
        self.assertTrue(readme_en.is_file(), "README.md must exist")
        self.assertTrue(readme_ko.is_file(), "README.ko.md must exist")
        self.assertIn("README.ko.md", readme_en.read_text(encoding="utf-8"))
        self.assertIn("README.md", readme_ko.read_text(encoding="utf-8"))
        license_path = PROJECT_ROOT / "LICENSE"
        self.assertTrue(license_path.is_file(), "MIT LICENSE file must exist")
        license_text = license_path.read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("JuHyeong0924", license_text)

        forbidden_case_sensitive = [
            "AI" + "za",
            "gpt-" + "4o",
            "gpt-" + "4.1",
            "claude-" + "3",
            "claude-" + "sonnet-4",
            "Paper Review" + " Studio",
        ]
        forbidden_case_insensitive = [
            "wn" + "gud",
            "gra" + "dio",
            "sem_" + "lab",
            "co" + "lab",
            "paper_review_" + "studio",
            "paper-review-" + "studio",
        ]

        skip_dirs = {"__pycache__", ".git", ".pytest_cache", ".venv", "build", "dist"}
        for path in PROJECT_ROOT.rglob("*"):
            if any(part in skip_dirs or part.endswith(".egg-info") for part in path.parts):
                continue
            if not path.is_file():
                continue
            if path.name == ".env":
                continue

            self.assertNotEqual(path.suffix.lower(), ".pptx", f"Forbidden .pptx file found: {path}")

            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue

            for tok in forbidden_case_sensitive:
                self.assertNotIn(tok, content, f"Forbidden token '{tok}' found in {path}")
            low_content = content.lower()
            for tok in forbidden_case_insensitive:
                self.assertNotIn(tok, low_content, f"Forbidden token '{tok}' found in {path}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
