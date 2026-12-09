"""Verification suite for separated Minimal Academic Workbench Web Studio and repo hygiene."""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

import httpx

from paper_referee import ReviewerPersona, VenueRegistry, VenueSpec
from paper_referee import cli as referee_cli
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
            self.assertIn('id="tableAuditBox"', html)
            self.assertIn('id="complianceAuditBox"', html)
            self.assertIn('id="doubleBlindToggle"', html)
            self.assertIn('id="revisionSection"', html)
            self.assertIn('id="upgradeBibBtn"', html)
            self.assertIn('id="bibUpgradeDiffBox"', html)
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

            # Defect #10 regression: non-integer / negative / boolean max_citations must return JSON 400 (never 500)
            for bad_max in ("abc", -5, True):
                res_bad_max = client.post(
                    "/api/stage1",
                    json={
                        "venue_key": "neurips_icml",
                        "provider": "gemini",
                        "max_citations": bad_max,
                    },
                )
                self.assertEqual(res_bad_max.status_code, 400)
                self.assertFalse(res_bad_max.get_json()["ok"])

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

    def test_01b_web_upgrade_bibtex_table_audit_and_en_zero_hangul_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            custom_store = Path(tmpdir) / "custom_venues.json"
            app = create_app(custom_store_path=custom_store)
            client = app.test_client()

            tex_bytes = (
                r"\documentclass{article}" "\n"
                r"\title{Web Table Audit and Preprint Upgrade Verification}" "\n"
                r"\begin{document}" "\n"
                r"\begin{abstract}Testing table consistency and BibTeX upgrading via Flask.\end{abstract}" "\n"
                r"\section{Experiments}" "\n"
                r"We train across 3 random seeds. Using a Wilcoxon signed-rank test across 3 seeds, "
                r"our gain is statistically significant ($p < 0.05$). "
                r"In Table~\ref{tab:web}, our method achieves 92.3\% accuracy \cite{he2015resnet}." "\n"
                r"\begin{table}[h]" "\n"
                r"\caption{Benchmark table.}" "\n"
                r"\label{tab:web}" "\n"
                r"\begin{tabular}{lc}" "\n"
                r"\toprule" "\n"
                r"Method & Acc ($\uparrow$) \\" "\n"
                r"\midrule" "\n"
                r"Base A & \textbf{81.0} \\" "\n"
                r"Base B & 83.2 \\" "\n"
                r"Ours & 85.4 \\" "\n"
                r"\bottomrule" "\n"
                r"\end{tabular}" "\n"
                r"\end{table}" "\n"
                r"\end{document}" "\n"
            ).encode("utf-8")
            bib_bytes = (
                "@misc{he2015resnet,\n"
                "  title={{Deep Residual Learning for Image Recognition}},\n"
                "  author={He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},\n"
                "  year={2015},\n"
                "  howpublished={arXiv preprint arXiv:1512.03385}\n"
                "}\n"
            ).encode("utf-8")

            res_up = client.post(
                "/api/upload_manuscript",
                data={
                    "file": (io.BytesIO(tex_bytes), "table_paper.tex"),
                    "bib_file": (io.BytesIO(bib_bytes), "refs.bib"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(res_up.status_code, 200)

            def fake_eval(bundle, questions, config, **_kwargs):
                return _make_mock_stage1_answers(questions)

            def mock_oa_handler(req: httpx.Request) -> httpx.Response:
                url = str(req.url)
                if "api.openalex.org/works" in url and "filter=" in url:
                    return httpx.Response(
                        200,
                        json={
                            "results": [
                                {
                                    "doi": "https://doi.org/10.48550/arxiv.1512.03385",
                                    "title": "Deep Residual Learning for Image Recognition",
                                    "publication_year": 2015,
                                    "type": "preprint",
                                    "is_retracted": False,
                                    "ids": {"arxiv": "https://arxiv.org/abs/1512.03385"},
                                    "primary_location": {"source": {"display_name": "arXiv", "type": "repository"}},
                                    "authorships": [
                                        {"author": {"display_name": "Kaiming He"}},
                                        {"author": {"display_name": "Xiangyu Zhang"}},
                                        {"author": {"display_name": "Shaoqing Ren"}},
                                        {"author": {"display_name": "Jian Sun"}},
                                    ],
                                }
                            ]
                        },
                    )
                if "api.openalex.org/works" in url and "search=" in url:
                    return httpx.Response(
                        200,
                        json={
                            "results": [
                                {
                                    "doi": "https://doi.org/10.1109/cvpr.2016.90",
                                    "title": "Deep Residual Learning for Image Recognition",
                                    "publication_year": 2016,
                                    "type": "conference-paper",
                                    "is_retracted": False,
                                    "primary_location": {
                                        "source": {
                                            "display_name": "IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
                                            "host_organization_name": "IEEE",
                                            "type": "conference",
                                        }
                                    },
                                    "biblio": {"volume": "2016", "first_page": "770", "last_page": "778"},
                                    "authorships": [
                                        {"author": {"display_name": "Kaiming He"}},
                                        {"author": {"display_name": "Xiangyu Zhang"}},
                                        {"author": {"display_name": "Shaoqing Ren"}},
                                        {"author": {"display_name": "Jian Sun"}},
                                    ],
                                }
                            ]
                        },
                    )
                return httpx.Response(404, json={})

            real_client = httpx.Client(transport=httpx.MockTransport(mock_oa_handler))
            orig_audit = __import__("paper_referee.harness", fromlist=["audit_citations"]).audit_citations

            def mocked_audit(entries, **kwargs):
                kwargs["http_client"] = real_client
                return orig_audit(entries, **kwargs)

            with (
                mock.patch("paper_referee.workflow.evaluate_stage1_questions", side_effect=fake_eval),
                mock.patch("paper_referee.harness.audit_citations", side_effect=mocked_audit),
            ):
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
            rep = res_s1.get_json()["report"]
            h = rep["harness_report"]
            self.assertEqual(h["citation_audit"]["upgradable_count"], 1)
            self.assertTrue(h["citation_audit"]["warnings_en"])
            for w_en in h["citation_audit"]["warnings_en"]:
                self.assertNotRegex(w_en, r"[\uac00-\ud7a3]")
            ta = h["table_audit"]
            self.assertEqual(ta["tables_parsed"], 1)
            self.assertEqual(ta["bold_mismatch_count"], 1)
            self.assertEqual(ta["impossible_significance_count"], 1)
            self.assertEqual(ta["text_table_mismatch_count"], 1)

            # POST /api/upgrade_bibtex reusing session audit (no external network call needed)
            with mock.patch(
                "paper_referee.web.app.audit_and_upgrade_bibtex",
                side_effect=AssertionError("Should reuse session citation_audit without re-auditing"),
            ):
                res_bib = client.post("/api/upgrade_bibtex", json={})
            self.assertEqual(res_bib.status_code, 200)
            bib_data = res_bib.get_json()
            self.assertTrue(bib_data["ok"])
            self.assertTrue(bib_data["reused_session_audit"])
            self.assertEqual(bib_data["upgraded_count"], 1)
            self.assertIn("@inproceedings{he2015resnet,", bib_data["upgraded_bibtex"])
            self.assertIn("10.1109/cvpr.2016.90", bib_data["upgraded_bibtex"])

            # Verify lang="en" export has ZERO Hangul with both upgradable citations and table audit issues
            res_exp_en = client.post("/api/export_markdown", json={"lang": "en"})
            self.assertEqual(res_exp_en.status_code, 200)
            md_en = res_exp_en.get_data(as_text=True)
            self.assertIn("### Citation & Retraction Audit", md_en)
            self.assertIn("Upgradable Preprints `1`", md_en)
            self.assertIn("### Table & Statistical Consistency Audit", md_en)
            self.assertIn("Bold Mismatch", md_en)
            self.assertIn("Impossible Significance", md_en)
            self.assertIn("Text-Table Mismatch", md_en)
            en_main_body = md_en.split("### Harness, Context & Loop Execution Log")[0]
            self.assertNotRegex(
                en_main_body,
                r"[\uac00-\ud7a3]",
                "English export with upgradable citations and table audit issues must contain ZERO Hangul",
            )
            # Verify entire English export (including execution log) is Hangul-free
            self.assertNotRegex(
                md_en,
                r"[\uac00-\ud7a3]",
                "English export warnings/logs must also remain Hangul-free",
            )

    def test_01c_web_compliance_and_revision_workflow_and_en_zero_hangul(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            custom_store = Path(tmpdir) / "custom_venues.json"
            app = create_app(custom_store_path=custom_store)
            client = app.test_client()

            v1_tex = (
                r"\documentclass{article}" "\n"
                r"\title{Web Revision and Compliance Audit Study}" "\n"
                r"\author{Alice Smith}" "\n"
                r"\email{alice@uni.edu}" "\n"
                r"\begin{document}" "\n"
                r"\begin{abstract}Our code is at \url{https://github.com/alicelab/demo}.\end{abstract}" "\n"
                r"\section{Introduction}See \ref{tab:missing} and \cite{he2015resnet,ghost_key}." "\n"
                r"\end{document}" "\n"
            ).encode("utf-8")
            v1_bib = (
                "@misc{he2015resnet,\n"
                "  title={Deep Residual Learning for Image Recognition},\n"
                "  author={He, Kaiming and Zhang, Xiangyu},\n"
                "  year={2015},\n"
                "  howpublished={arXiv preprint arXiv:1512.03385}\n"
                "}\n"
            ).encode("utf-8")
            v2_tex = (
                r"\documentclass[anonymous]{article}" "\n"
                r"\title{Web Revision and Compliance Audit Study}" "\n"
                r"\author{Anonymous Authors}" "\n"
                r"\begin{document}" "\n"
                r"\begin{abstract}Our code is at \url{https://anonymous.4open.science/r/demo-123}.\end{abstract}" "\n"
                r"\section{Introduction}See \ref{tab:main} and \cite{he2015resnet,new2024}." "\n"
                r"\begin{table}\label{tab:main}\end{table}" "\n"
                r"\end{document}" "\n"
            ).encode("utf-8")
            v2_bib = (
                "@inproceedings{he2015resnet,\n"
                "  title={Deep Residual Learning for Image Recognition},\n"
                "  author={He, Kaiming and Zhang, Xiangyu},\n"
                "  booktitle={CVPR},\n"
                "  year={2016},\n"
                "  doi={10.1109/cvpr.2016.90}\n"
                "}\n"
                "@article{new2024,\n"
                "  title={Additional Strong Baseline},\n"
                "  author={Park, Min},\n"
                "  journal={NeurIPS},\n"
                "  year={2024}\n"
                "}\n"
            ).encode("utf-8")

            # Upload leaky v1 and test Stage 1 with double_blind=True vs double_blind=False
            res_up = client.post(
                "/api/upload_manuscript",
                data={
                    "file": (io.BytesIO(v1_tex), "v1.tex"),
                    "bib_file": (io.BytesIO(v1_bib), "v1.bib"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(res_up.status_code, 200)

            def fake_eval(bundle, questions, config, **_kwargs):
                return _make_mock_stage1_answers(questions)

            # Defect #10 regression: non-integer / negative / boolean max_citations must return JSON 400 (never 500)
            for bad_max in ("abc", -5, True):
                res_bad_max = client.post(
                    "/api/stage1",
                    json={
                        "venue_key": "neurips_icml",
                        "provider": "gemini",
                        "max_citations": bad_max,
                    },
                )
                self.assertEqual(res_bad_max.status_code, 400)
                self.assertFalse(res_bad_max.get_json()["ok"])

            with mock.patch("paper_referee.workflow.evaluate_stage1_questions", side_effect=fake_eval):
                res_db = client.post(
                    "/api/stage1",
                    json={
                        "venue_key": "neurips_icml",
                        "provider": "gemini",
                        "stage1_model": "gemini-decision-1",
                        "check_urls": False,
                        "check_citations": False,
                        "double_blind": True,
                    },
                )
            self.assertEqual(res_db.status_code, 200)
            comp_db = res_db.get_json()["report"]["harness_report"]["compliance_audit"]
            self.assertTrue(comp_db["double_blind_checked"])
            self.assertGreaterEqual(comp_db["anonymity_issue_count"], 2)
            self.assertGreaterEqual(comp_db["crossref_issue_count"], 2)
            self.assertTrue(comp_db["warnings_en"])
            for w_en in comp_db["warnings_en"]:
                self.assertNotRegex(w_en, r"[\uac00-\ud7a3]")

            # English Stage 1 export with compliance issues must contain ZERO Hangul
            res_exp_s1_en = client.post("/api/export_markdown", json={"lang": "en"})
            self.assertEqual(res_exp_s1_en.status_code, 200)
            md_s1_en = res_exp_s1_en.get_data(as_text=True)
            self.assertIn("### Double-Blind Anonymity & Cross-Reference Compliance Audit", md_s1_en)
            self.assertNotRegex(md_s1_en, r"[\uac00-\ud7a3]")

            with mock.patch("paper_referee.workflow.evaluate_stage1_questions", side_effect=fake_eval):
                res_sb = client.post(
                    "/api/stage1",
                    json={
                        "venue_key": "neurips_icml",
                        "provider": "gemini",
                        "stage1_model": "gemini-decision-1",
                        "check_urls": False,
                        "check_citations": False,
                        "double_blind": False,
                    },
                )
            self.assertEqual(res_sb.status_code, 200)
            comp_sb = res_sb.get_json()["report"]["harness_report"]["compliance_audit"]
            self.assertFalse(comp_sb["double_blind_checked"])
            self.assertEqual(comp_sb["anonymity_issue_count"], 0)
            self.assertGreaterEqual(comp_sb["crossref_issue_count"], 2)

            # POST /api/revision/compare
            res_cmp = client.post(
                "/api/revision/compare",
                data={
                    "v1_file": (io.BytesIO(v1_tex), "v1.tex"),
                    "v1_bib": (io.BytesIO(v1_bib), "v1.bib"),
                    "v2_file": (io.BytesIO(v2_tex), "v2.tex"),
                    "v2_bib": (io.BytesIO(v2_bib), "v2.bib"),
                    "venue_key": "neurips_icml",
                    "check_citations": "false",
                    "double_blind": "true",
                    "lang": "en",
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(res_cmp.status_code, 200)
            cmp_data = res_cmp.get_json()
            self.assertTrue(cmp_data["ok"])
            diff = cmp_data["diff"]
            self.assertGreaterEqual(len(diff["resolved_issues_en"]), 4)
            self.assertEqual(len(diff["new_issues_en"]), 0)
            self.assertTrue(any("he2015resnet" in u for u in diff["upgraded_citations"]))
            self.assertTrue(any("new2024" in c for c in diff["added_citations"]))

            # POST /api/revision/verify_start + poll GET /api/stage2/status/<job_id>
            def fake_verify_stream(*_args, **_kwargs):
                yield "## 1. Point-by-Point Fulfillment Verification Matrix\n\n"
                yield "All anonymity leaks and undefined citation keys were cleanly resolved in v2."

            with mock.patch("paper_referee.web.app.stream_rebuttal_verification", side_effect=fake_verify_stream):
                res_vs = client.post(
                    "/api/revision/verify_start",
                    json={
                        "venue_key": "neurips_icml",
                        "reviewer_comments": "Reviewer 1:\nW1: Anonymize code URL and author block.\nW2: Fix broken ref.",
                        "author_rebuttal": "R1-W1: Switched to anonymous.4open.science and anonymous class option.",
                        "provider": "openai",
                        "stage2_model": "gpt-6.2-sol",
                        "api_key": "sk-mock-verify",
                        "lang": "en",
                    },
                )
                self.assertEqual(res_vs.status_code, 200)
                job_id = res_vs.get_json()["job_id"]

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
            self.assertIn("Fulfillment Verification Matrix", status_data["text"])

            # POST /api/revision/export_markdown (EN zero-Hangul & KO)
            res_rev_en = client.post("/api/revision/export_markdown", json={"lang": "en"})
            self.assertEqual(res_rev_en.status_code, 200)
            self.assertIn("text/markdown", res_rev_en.content_type)
            rev_md_en = res_rev_en.get_data(as_text=True)
            self.assertIn("# Paper Referee Revision Comparison Report", rev_md_en)
            self.assertIn("## Rebuttal Fulfillment Verification", rev_md_en)
            self.assertNotRegex(
                rev_md_en,
                r"[\uac00-\ud7a3]",
                "English revision comparison export must contain ZERO Hangul",
            )

            res_rev_ko = client.post("/api/revision/export_markdown", json={"lang": "ko"})
            self.assertEqual(res_rev_ko.status_code, 200)
            self.assertIn("# Paper Referee 개정판 전후 비교 리포트", res_rev_ko.get_data(as_text=True))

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
        self.assertIn('fetch("api/upgrade_bibtex"', js)
        self.assertIn('fetch("api/revision/compare"', js)
        self.assertIn('fetch("api/revision/verify_start"', js)
        self.assertIn('fetch("api/revision/export_markdown"', js)
        self.assertIn("audit.warnings_en", js)
        self.assertIn("X-Studio-Session", js)
        self.assertIn("SESSION_ID", js)
        self.assertIn("hasIntersection", js)
        self.assertIn("displayStage2Model", js)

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

    # ------------------------------------------------------------------
    # 4. Security, Validation, Concurrency & CLI Regression Suite
    # ------------------------------------------------------------------
    def test_04_json_body_validation_and_empty_post_compatibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            app = create_app(custom_store_path=Path(tmpdir) / "custom_venues.json")
            client = app.test_client()

            json_routes = (
                "/api/list_models",
                "/api/venues/synthesize",
                "/api/load_arxiv",
                "/api/stage1",
                "/api/stage2/start",
                "/api/journal_guidelines",
                "/api/upgrade_bibtex",
                "/api/export_markdown",
                "/api/revision/verify_start",
                "/api/revision/export_markdown",
            )
            bad_payloads = (
                json.dumps([1, 2, 3]),
                json.dumps("hello"),
                json.dumps(123),
                json.dumps(True),
                json.dumps(None),
                "{malformed json",
            )
            for route in json_routes:
                for raw_body in bad_payloads:
                    res = client.post(route, data=raw_body, content_type="application/json")
                    self.assertEqual(res.status_code, 400, f"{route} failed on payload {raw_body!r}")
                    data = res.get_json()
                    self.assertIsNotNone(data, f"{route} did not return JSON on payload {raw_body!r}")
                    self.assertFalse(data["ok"])

            # Empty POST body (content-length 0) must keep working on export & upgrade_bibtex routes
            tex_bytes = (
                r"\documentclass{article}\title{Empty Body Test}\begin{document}"
                r"\begin{abstract}Short abstract.\end{abstract}"
                r"\section{Intro}Cite \cite{demo2024}.\end{document}"
            ).encode("utf-8")
            bib_bytes = (
                "@article{demo2024, title={Demo Paper}, author={Kim, A.}, journal={ICML}, year={2024}}\n"
            ).encode("utf-8")
            res_up = client.post(
                "/api/upload_manuscript",
                data={
                    "file": (io.BytesIO(tex_bytes), "paper.tex"),
                    "bib_file": (io.BytesIO(bib_bytes), "refs.bib"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(res_up.status_code, 200)

            with mock.patch(
                "paper_referee.workflow.evaluate_stage1_questions",
                side_effect=lambda _b, q, _c, **_kw: _make_mock_stage1_answers(q),
            ):
                res_s1 = client.post(
                    "/api/stage1",
                    json={"venue_key": "neurips_icml", "check_urls": False, "check_citations": False},
                )
            self.assertEqual(res_s1.status_code, 200)

            res_exp_empty = client.post("/api/export_markdown", data=b"")
            self.assertEqual(res_exp_empty.status_code, 200)
            self.assertIn("text/markdown", res_exp_empty.content_type)

            from paper_referee.models import CitationAuditReport

            with mock.patch(
                "paper_referee.web.app.audit_and_upgrade_bibtex",
                return_value=(bib_bytes.decode("utf-8"), [], CitationAuditReport()),
            ):
                res_bib_empty = client.post("/api/upgrade_bibtex", data=b"")
                res_bib_form = client.post(
                    "/api/upgrade_bibtex",
                    data={"bib_file": (io.BytesIO(bib_bytes), "refs.bib"), "max_citations": "10"},
                    content_type="multipart/form-data",
                )
            self.assertEqual(res_bib_empty.status_code, 200)
            self.assertTrue(res_bib_empty.get_json()["ok"])
            self.assertEqual(res_bib_form.status_code, 200)
            self.assertTrue(res_bib_form.get_json()["ok"])

            res_cmp = client.post(
                "/api/revision/compare",
                data={
                    "v1_file": (io.BytesIO(tex_bytes), "v1.tex"),
                    "v2_file": (io.BytesIO(tex_bytes), "v2.tex"),
                    "venue_key": "neurips_icml",
                    "check_citations": "false",
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(res_cmp.status_code, 200)
            res_rev_empty = client.post("/api/revision/export_markdown", data=b"")
            self.assertEqual(res_rev_empty.status_code, 200)
            self.assertIn("text/markdown", res_rev_empty.content_type)

    def test_05_cross_session_job_isolation_and_stale_worker_race_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            app = create_app(custom_store_path=Path(tmpdir) / "custom_venues.json")
            client = app.test_client()

            hdr_a = {"X-Studio-Session": "sess-alpha"}
            hdr_b = {"X-Studio-Session": "sess-beta"}

            tex_v1 = (
                r"\documentclass{article}\title{Paper Alpha}\begin{document}"
                r"\begin{abstract}Alpha abstract.\end{abstract}\section{Intro}Alpha text.\end{document}"
            ).encode("utf-8")
            tex_v2 = (
                r"\documentclass{article}\title{Paper Beta}\begin{document}"
                r"\begin{abstract}Beta abstract.\end{abstract}\section{Intro}Beta text.\end{document}"
            ).encode("utf-8")

            res_up = client.post(
                "/api/upload_manuscript",
                data={"file": (io.BytesIO(tex_v1), "alpha.tex")},
                content_type="multipart/form-data",
                headers=hdr_a,
            )
            self.assertEqual(res_up.status_code, 200)

            with mock.patch(
                "paper_referee.workflow.evaluate_stage1_questions",
                side_effect=lambda _b, q, _c, **_kw: _make_mock_stage1_answers(q),
            ):
                res_s1 = client.post(
                    "/api/stage1",
                    json={"venue_key": "neurips_icml", "check_urls": False, "check_citations": False},
                    headers=hdr_a,
                )
            self.assertEqual(res_s1.status_code, 200)

            # Slow Stage 2 worker blocked on Event to test isolation & stale-write race guard
            gate = threading.Event()
            started = threading.Event()

            def slow_stage2(*_args, **_kwargs):
                started.set()
                gate.wait(timeout=5.0)
                yield "STALE_STAGE2_OUTPUT_SHOULD_NOT_OVERWRITE"

            with mock.patch("paper_referee.web.app.stream_stage2_review", side_effect=slow_stage2):
                res_start = client.post(
                    "/api/stage2/start",
                    json={"mode": "critique", "provider": "openai", "api_key": "sk-mock", "lang": "en"},
                    headers=hdr_a,
                )
                self.assertEqual(res_start.status_code, 200)
                job_id = res_start.get_json()["job_id"]
                self.assertTrue(started.wait(timeout=3.0))

                # Session A can read its own job; Session B and default session must get 404
                self.assertEqual(client.get(f"/api/stage2/status/{job_id}", headers=hdr_a).status_code, 200)
                self.assertEqual(client.get(f"/api/stage2/status/{job_id}", headers=hdr_b).status_code, 404)
                self.assertEqual(client.get(f"/api/stage2/status/{job_id}").status_code, 404)

                # Advance stage1_gen by uploading new manuscript and re-running Stage 1 before slow worker finishes
                res_up2 = client.post(
                    "/api/upload_manuscript",
                    data={"file": (io.BytesIO(tex_v2), "beta.tex")},
                    content_type="multipart/form-data",
                    headers=hdr_a,
                )
                self.assertEqual(res_up2.status_code, 200)
                with mock.patch(
                    "paper_referee.workflow.evaluate_stage1_questions",
                    side_effect=lambda _b, q, _c, **_kw: _make_mock_stage1_answers(q),
                ):
                    res_s1_new = client.post(
                        "/api/stage1",
                        json={"venue_key": "neurips_icml", "check_urls": False, "check_citations": False},
                        headers=hdr_a,
                    )
                self.assertEqual(res_s1_new.status_code, 200)

                gate.set()
                for _ in range(40):
                    st = client.get(f"/api/stage2/status/{job_id}", headers=hdr_a).get_json()
                    if st["status"] in ("done", "error"):
                        break
                    time.sleep(0.05)

            md_new = client.post("/api/export_markdown", json={"lang": "en"}, headers=hdr_a).get_data(as_text=True)
            self.assertNotIn("STALE_STAGE2_OUTPUT_SHOULD_NOT_OVERWRITE", md_new)

            # Same cross-session & stale-write verification for revision verify_start
            res_cmp1 = client.post(
                "/api/revision/compare",
                data={
                    "v1_file": (io.BytesIO(tex_v1), "v1.tex"),
                    "v2_file": (io.BytesIO(tex_v2), "v2.tex"),
                    "venue_key": "neurips_icml",
                    "check_citations": "false",
                },
                content_type="multipart/form-data",
                headers=hdr_a,
            )
            self.assertEqual(res_cmp1.status_code, 200)

            rev_gate = threading.Event()
            rev_started = threading.Event()

            def slow_verify(*_args, **_kwargs):
                rev_started.set()
                rev_gate.wait(timeout=5.0)
                yield "STALE_REBUTTAL_VERIFY_TEXT"

            with mock.patch("paper_referee.web.app.stream_rebuttal_verification", side_effect=slow_verify):
                res_vs = client.post(
                    "/api/revision/verify_start",
                    json={
                        "reviewer_comments": "R1: Clarify method.",
                        "provider": "openai",
                        "api_key": "sk-mock",
                        "lang": "en",
                    },
                    headers=hdr_a,
                )
                self.assertEqual(res_vs.status_code, 200)
                rev_job_id = res_vs.get_json()["job_id"]
                self.assertTrue(rev_started.wait(timeout=3.0))

                self.assertEqual(client.get(f"/api/stage2/status/{rev_job_id}", headers=hdr_a).status_code, 200)
                self.assertEqual(client.get(f"/api/stage2/status/{rev_job_id}", headers=hdr_b).status_code, 404)

                # Newer compare advances revision_gen
                res_cmp2 = client.post(
                    "/api/revision/compare",
                    data={
                        "v1_file": (io.BytesIO(tex_v2), "v1b.tex"),
                        "v2_file": (io.BytesIO(tex_v1), "v2b.tex"),
                        "venue_key": "neurips_icml",
                        "check_citations": "false",
                    },
                    content_type="multipart/form-data",
                    headers=hdr_a,
                )
                self.assertEqual(res_cmp2.status_code, 200)

                rev_gate.set()
                for _ in range(40):
                    st = client.get(f"/api/stage2/status/{rev_job_id}", headers=hdr_a).get_json()
                    if st["status"] in ("done", "error"):
                        break
                    time.sleep(0.05)

            rev_md = client.post("/api/revision/export_markdown", json={"lang": "en"}, headers=hdr_a).get_data(as_text=True)
            self.assertNotIn("STALE_REBUTTAL_VERIFY_TEXT", rev_md)

            # api_venues_synthesize must invoke synthesize_custom_venue outside lock with registry=None, save=False
            captured_synth_call: dict = {}

            def fake_synth_lock_check(journal_name, cfg, registry=None, save=True, **_kw):
                captured_synth_call["registry"] = registry
                captured_synth_call["save"] = save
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
                return VenueSpec(
                    key="custom_lock_test",
                    name=journal_name,
                    short_name=journal_name,
                    domain="ai_ml",
                    scope_summary="Test scope.",
                    custom_personas=personas,
                    is_custom=True,
                )

            with mock.patch("paper_referee.web.app.synthesize_custom_venue", side_effect=fake_synth_lock_check):
                res_syn = client.post(
                    "/api/venues/synthesize",
                    json={"journal_name": "Lock Safe Journal", "provider": "openai", "api_key": "sk-mock"},
                )
            self.assertEqual(res_syn.status_code, 200)
            self.assertIsNone(captured_synth_call["registry"])
            self.assertFalse(captured_synth_call["save"])
            self.assertEqual(res_syn.get_json()["venue"]["key"], "custom_lock_test")

    def test_06_max_citations_deleted_venue_export_413_and_secret_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            app = create_app(custom_store_path=Path(tmpdir) / "custom_venues.json")
            client = app.test_client()

            tex_bytes = (
                r"\documentclass{article}\title{Validation Test}\begin{document}"
                r"\begin{abstract}Short.\end{abstract}\section{Intro}Text.\end{document}"
            ).encode("utf-8")
            bib_bytes = "@article{k1, title={Paper}, author={Lee}, year={2024}}\n".encode("utf-8")
            self.assertEqual(
                client.post(
                    "/api/upload_manuscript",
                    data={
                        "file": (io.BytesIO(tex_bytes), "val.tex"),
                        "bib_file": (io.BytesIO(bib_bytes), "val.bib"),
                    },
                    content_type="multipart/form-data",
                ).status_code,
                200,
            )

            # Infinity, -Infinity, NaN, float 3.5, bool, negative, >500 -> 400 JSON everywhere
            raw_bad_json_vals = (
                '{"venue_key":"neurips_icml","max_citations":Infinity}',
                '{"venue_key":"neurips_icml","max_citations":-Infinity}',
                '{"venue_key":"neurips_icml","max_citations":NaN}',
                '{"venue_key":"neurips_icml","max_citations":3.5}',
                '{"venue_key":"neurips_icml","max_citations":true}',
                '{"venue_key":"neurips_icml","max_citations":-1}',
                '{"venue_key":"neurips_icml","max_citations":501}',
                '{"venue_key":"neurips_icml","max_citations":"abc"}',
            )
            for payload in raw_bad_json_vals:
                r1 = client.post("/api/stage1", data=payload, content_type="application/json")
                self.assertEqual(r1.status_code, 400, f"/api/stage1 failed on {payload}")
                self.assertFalse(r1.get_json()["ok"])
                r2 = client.post("/api/upgrade_bibtex", data=payload, content_type="application/json")
                self.assertEqual(r2.status_code, 400, f"/api/upgrade_bibtex failed on {payload}")
                self.assertFalse(r2.get_json()["ok"])

            for bad_form_val in ("Infinity", "NaN", "3.5", "-1", "501", "abc"):
                r3 = client.post(
                    "/api/revision/compare",
                    data={
                        "v1_file": (io.BytesIO(tex_bytes), "v1.tex"),
                        "v2_file": (io.BytesIO(tex_bytes), "v2.tex"),
                        "max_citations": bad_form_val,
                        "check_citations": "false",
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(r3.status_code, 400, f"/api/revision/compare failed on {bad_form_val}")
                self.assertFalse(r3.get_json()["ok"])

            # Valid max_citations=0 succeeds
            with mock.patch(
                "paper_referee.workflow.evaluate_stage1_questions",
                side_effect=lambda _b, q, _c, **_kw: _make_mock_stage1_answers(q),
            ):
                r_zero = client.post(
                    "/api/stage1",
                    json={"venue_key": "neurips_icml", "check_urls": False, "check_citations": False, "max_citations": 0},
                )
            self.assertEqual(r_zero.status_code, 200)

            # Deleted custom venue export must return clean 400 JSON (never HTTP 500)
            registry: VenueRegistry = app.extensions["venue_registry"]
            personas = [
                ReviewerPersona(id=f"rev_{i}", name=f"P{i}", role=f"R{i}", focus="F", system_prompt="S")
                for i in range(1, 5)
            ]
            registry.add_custom_venue(
                VenueSpec(
                    key="custom_temp_del",
                    name="Temp Deleted Journal",
                    short_name="TDJ",
                    domain="ai_ml",
                    scope_summary="Scope.",
                    custom_personas=personas,
                    is_custom=True,
                ),
                personas,
                persist=True,
            )
            with mock.patch(
                "paper_referee.workflow.evaluate_stage1_questions",
                side_effect=lambda _b, q, _c, **_kw: _make_mock_stage1_answers(q),
            ):
                res_s1_custom = client.post(
                    "/api/stage1",
                    json={"venue_key": "custom_temp_del", "check_urls": False, "check_citations": False},
                )
            self.assertEqual(res_s1_custom.status_code, 200)
            self.assertEqual(client.delete("/api/venues/custom_temp_del").status_code, 200)
            res_exp_deleted = client.post("/api/export_markdown", json={"lang": "en"})
            self.assertEqual(res_exp_deleted.status_code, 400)
            self.assertFalse(res_exp_deleted.get_json()["ok"])

            # Secret redaction on HTTP 500 and background job error
            fake_google_key = ("AI" + "za") + "SyFakeSecretKey98765"
            secret_err = RuntimeError(
                "Client error for url 'https://alice:hunter2pass@proxy.internal/v1/models"
                f"?api_key=MY_API_SECRET&token=TOK_SECRET&password=PW_SECRET' "
                f"Authorization: Bearer BEAR_SECRET sk-proj-SECRET123 {fake_google_key}"
            )
            with mock.patch("paper_referee.web.app.list_available_models", side_effect=secret_err):
                res_500 = client.post("/api/list_models", json={"provider": "openai", "api_key": "sk-mock"})
            self.assertEqual(res_500.status_code, 500)
            err_msg = res_500.get_json()["error"]
            for leaked in ("hunter2pass", "MY_API_SECRET", "TOK_SECRET", "PW_SECRET", "BEAR_SECRET", "sk-proj-SECRET123", fake_google_key):
                self.assertNotIn(leaked, err_msg)
            self.assertIn("https://***@proxy.internal/v1/models", err_msg)

            # Background Stage 2 error redaction
            with mock.patch("paper_referee.web.app.stream_stage2_review", side_effect=secret_err):
                # Re-run Stage 1 on built-in venue first so Stage 2 can start
                with mock.patch(
                    "paper_referee.workflow.evaluate_stage1_questions",
                    side_effect=lambda _b, q, _c, **_kw: _make_mock_stage1_answers(q),
                ):
                    self.assertEqual(
                        client.post(
                            "/api/stage1",
                            json={"venue_key": "neurips_icml", "check_urls": False, "check_citations": False},
                        ).status_code,
                        200,
                    )
                res_s2_err = client.post(
                    "/api/stage2/start",
                    json={"mode": "critique", "provider": "openai", "api_key": "sk-mock"},
                )
                self.assertEqual(res_s2_err.status_code, 200)
                jid = res_s2_err.get_json()["job_id"]
                st_err = None
                for _ in range(40):
                    st_err = client.get(f"/api/stage2/status/{jid}").get_json()
                    if st_err["status"] in ("done", "error"):
                        break
                    time.sleep(0.05)
            self.assertIsNotNone(st_err)
            self.assertEqual(st_err["status"], "error")
            for leaked in ("hunter2pass", "MY_API_SECRET", "TOK_SECRET", "BEAR_SECRET", "sk-proj-SECRET123", fake_google_key):
                self.assertNotIn(leaked, st_err["error"])

            # JSON 413 Request Entity Too Large handler
            app.config["MAX_CONTENT_LENGTH"] = 512
            res_413 = client.post(
                "/api/upload_manuscript",
                data={"file": (io.BytesIO(b"A" * 2048), "huge.md")},
                content_type="multipart/form-data",
            )
            self.assertEqual(res_413.status_code, 413)
            data_413 = res_413.get_json()
            self.assertIsNotNone(data_413)
            self.assertFalse(data_413["ok"])
            self.assertIn("55 MB", data_413["error"])

    def test_07_cli_negative_max_citations_review_no_tables_and_audit_md_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tex_path = tmp / "sample.tex"
            tex_path.write_text(
                r"\documentclass{article}" "\n"
                r"\title{CLI Audit Warning Manuscript}" "\n"
                r"\author{Alice Smith}" "\n"
                r"\begin{document}" "\n"
                r"\begin{abstract}Short abstract.\end{abstract}" "\n"
                r"\section{Introduction}Hello world." "\n"
                r"\begin{figure}\label{fig:unused}\end{figure}" "\n"
                r"\end{document}" "\n",
                encoding="utf-8",
            )
            bib_path = tmp / "refs.bib"
            bib_path.write_text("@article{k1, title={T}, author={A}, year={2024}}\n", encoding="utf-8")

            # Negative --max-citations must exit with code 2 on audit, upgrade-bib, review, compare
            bad_cli_invocations = (
                ["audit", str(tex_path), "--max-citations", "-1"],
                ["upgrade-bib", str(bib_path), "--max-citations", "-1"],
                ["review", str(tex_path), "--max-citations", "-1"],
                ["compare", str(tex_path), str(tex_path), "--max-citations", "-1"],
            )
            for argv in bad_cli_invocations:
                with self.assertRaises(SystemExit) as ctx:
                    with mock.patch("sys.stderr", new_callable=io.StringIO):
                        referee_cli.main(argv)
                self.assertEqual(ctx.exception.code, 2, f"Expected exit code 2 for {argv}")

            # audit --out *.md must retain harness warnings under ## Warnings (EN zero-Hangul) and ## 경고 (KO)
            out_en = tmp / "audit_en.md"
            out_ko = tmp / "audit_ko.md"
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                rc_en = referee_cli.main(
                    ["audit", str(tex_path), "--no-urls", "--no-citations", "--lang", "en", "--out", str(out_en)]
                )
                rc_ko = referee_cli.main(
                    ["audit", str(tex_path), "--no-urls", "--no-citations", "--lang", "ko", "--out", str(out_ko)]
                )
            self.assertEqual(rc_en, 0)
            self.assertEqual(rc_ko, 0)
            md_en = out_en.read_text(encoding="utf-8")
            md_ko = out_ko.read_text(encoding="utf-8")
            self.assertIn("## Warnings", md_en)
            self.assertIn("fig:unused", md_en)
            self.assertNotRegex(md_en, r"[\uac00-\ud7a3]", "CLI audit --lang en Markdown must contain ZERO Hangul")
            self.assertIn("## 경고", md_ko)
            self.assertIn("fig:unused", md_ko)

            # review --no-tables must pass check_tables=False to run_stage1_screening
            captured_review_kwargs: dict = {}

            def fake_run_stage1(bundle, venue_key, cfg, registry, **kwargs):
                captured_review_kwargs.update(kwargs)
                from paper_referee.workflow import run_stage1_screening as real_run

                return real_run(
                    bundle,
                    venue_key,
                    cfg,
                    registry,
                    eval_fn=lambda _b, q, _c, **_kw: _make_mock_stage1_answers(q),
                    **kwargs,
                )

            rev_out = tmp / "review.md"
            with (
                mock.patch("paper_referee.cli.run_stage1_screening", side_effect=fake_run_stage1),
                mock.patch("sys.stdout", new_callable=io.StringIO),
            ):
                rc_rev = referee_cli.main(
                    [
                        "review",
                        str(tex_path),
                        "--no-urls",
                        "--no-citations",
                        "--no-tables",
                        "--skip-stage2",
                        "--lang",
                        "en",
                        "--out",
                        str(rev_out),
                    ]
                )
            self.assertEqual(rc_rev, 0)
            self.assertIn("check_tables", captured_review_kwargs)
            self.assertFalse(captured_review_kwargs["check_tables"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
