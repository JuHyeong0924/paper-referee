/* Paper Referee Frontend Controller
 * Strictly uses relative "api/..." endpoints for reverse-proxy and subpath compatibility.
 */

(() => {
  "use strict";

  const LANG_STORAGE_KEY = "paper_referee_lang";
  const SESSION_STORAGE_KEY = "paper_referee_session_id";

  function getOrCreateSessionId() {
    try {
      const saved = sessionStorage.getItem(SESSION_STORAGE_KEY);
      if (saved) return saved;
    } catch (_err) {
      // Storage unavailable
    }
    const generated = (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function")
      ? crypto.randomUUID()
      : `sess_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
    try {
      sessionStorage.setItem(SESSION_STORAGE_KEY, generated);
    } catch (_err) {
      // Storage unavailable
    }
    return generated;
  }

  const SESSION_ID = getOrCreateSessionId();

  function sessionHeaders(extra = {}) {
    return { "X-Studio-Session": SESSION_ID, ...extra };
  }

  const SECTION_SHADES = {
    "Abstract": "#18181b",
    "Introduction": "#3f3f46",
    "Related Work": "#52525b",
    "Methodology": "#27272a",
    "Experiments / Results": "#71717a",
    "Discussion / Conclusion": "#a1a1aa",
    "References": "#d4d4d8",
    "Appendix": "#e4e4e7",
    "Main Body": "#3f3f46",
  };

  const CITE_STATUS_LABELS = {
    verified: "Verified",
    retracted: "Retracted",
    metadata_mismatch: "Mismatch",
    unverified: "Unverified",
  };

  const CATEGORY_EN_MAP = {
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
  };

  const DOMAIN_EN_MAP = {
    ai_ml: "AI, Machine Learning & RL",
    bio_medical: "Biomedicine & Healthcare",
    cv_multimodal: "Computer Vision & Multimodal",
    nlp_llm: "NLP, LLMs & Agents",
    other: "Other Related Disciplines",
    systems_robotics: "Computer Systems & Robotics",
    transport_its: "Intelligent Transportation & ITS",
    transport_logistics: "Logistics, Supply Chain & Routing",
    urban_sustainability: "Sustainable Cities, EVs & Decarbonization",
    software_systems_security: "Software, Data Systems & Security",
    economics_is_policy: "Information Systems, Policy & Economics",
    safety_reliability: "Safety, Reliability & Risk Engineering",
  };

  const PROFILE_EN_MAP = {
    policy_governance: "Transport Policy & Econometrics Panel",
    traffic_its: "Traffic Flow, Autonomous Driving & ITS Panel",
    urban_environment: "Urban Decarbonization & Sustainability Panel",
    energy_grid: "Power Systems & Energy Grid Panel",
    or_optimization: "Mathematical Optimization & OR Panel",
    ml_ai: "Machine Learning & Applied AI Panel",
    nlp_agent: "NLP & LLM Agents Panel",
    nature_multidisciplinary: "High-Impact Multidisciplinary Science Panel",
    cv_robotics: "Computer Vision, Robotics & Control Panel",
    systems_se: "Data Systems, Software & Security Panel",
    biomed_health: "Biomedicine, Clinical AI & Digital Health Panel",
    safety_reliability: "Reliability Engineering & System Safety Panel",
  };

  const PART_EN_MAP = {
    part_1_problem: "Part 1 · Abstract & Problem Framing",
    part_2_novelty: "Part 2 · Novelty & Prior-Art Differentiation",
    part_3_method: "Part 3 · Methodology & Mathematical Rigor",
    part_4_experiments: "Part 4 · Experimental Design, Tables & Figures",
    part_5_limitations: "Part 5 · Limitations & Reproducibility",
  };

  const PART_RADAR_KO = ["P1 문제", "P2 차별성", "P3 방법론", "P4 실험", "P5 재현성"];
  const PART_RADAR_EN = ["P1 Problem", "P2 Novelty", "P3 Method", "P4 Exper.", "P5 Reprod."];

  const VERDICT_EN_BY_IDX = {
    0: "Reject",
    1: "Major Revision",
    2: "Minor Revision",
    3: "Accept",
  };

  const WORD_STATUS_EN_MAP = {
    "적정 범위": "Within Range",
    "권장 하한 미달": "Below Recommended",
    "권장 상한 초과": "Above Recommended",
  };

  const I18N = {
    ko: {
      top_model_settings: "모델 설정",
      top_export: "내보내기 (.md)",
      lbl_provider: "프로바이더",
      lbl_stage1_model: "스크리닝 모델",
      lbl_stage2_model: "리뷰 · 저널 합성 모델",
      lbl_api_key: "API 키",
      btn_list_models: "모델 조회",
      ph_base_url: "https://openrouter.ai/api/v1 또는 http://localhost:11434/v1",
      btn_toggle_base_url: "엔드포인트 URL 설정",
      pane_manuscript: "원고",
      lbl_arxiv_id: "arXiv ID 또는 URL",
      ph_arxiv_id: "예: 2305.10601 또는 https://arxiv.org/abs/2305.10601",
      btn_load: "불러오기",
      note_arxiv: "공개 arXiv 원고의 메타데이터와 PDF를 메모리로 불러와 본문 분량과 참고문헌을 검사합니다.",
      lbl_pdf_file: "PDF 파일 (최대 50 MB)",
      btn_upload: "업로드",
      note_pdf: "초록 및 섹션별 단어 수, 외부 링크 유효성, 참고문헌 인용과 철회 여부를 점검합니다.",
      lbl_tex_file: "원고 파일 (.tex / .md)",
      lbl_bib_file: "참고문헌 파일 (.bib, 선택)",
      note_latex: "LaTeX 주석 제외, 미참조 표·그림 라벨 탐지, BibTeX DOI 및 철회 문헌 대조를 수행합니다.",
      manuscript_none: "선택된 원고 없음",
      pane_venue: "목표 학술지",
      lbl_domain: "분야",
      opt_all_domains: "전체",
      lbl_venue: "학술지 / 학회",
      btn_delete: "삭제",
      btn_add_venue: "+ 학술지 직접 추가",
      btn_guidelines: "투고 규정 조회",
      drawer_custom_title: "임의 학술지 추가 (OpenAlex 서지 근거 및 4인 심사 패널 생성)",
      btn_close: "닫기",
      ph_custom_journal: "예: Journal of Operations Management, Technovation, Nature Energy",
      btn_add: "추가",
      chk_urls: "외부 링크 검사",
      chk_citations: "참고문헌 · 철회 감사",
      chk_double_blind: "더블 블라인드 익명성 감사",
      btn_run_stage1: "심사 실행",
      btn_guidelines_short: "투고 규정",
      kv_harness: "원고 하네스",
      kv_sections: "섹션 분량",
      kv_arxiv: "arXiv 분류 추천",
      sec_citation_audit: "참고문헌 검증 및 철회 감사",
      sec_table_audit: "표·통계 일관성 감사",
      sec_compliance_audit: "더블 블라인드 익명성 · 교차참조 감사",
      th_comp_cat: "범주",
      th_comp_sev: "심각도",
      th_comp_type: "검사 항목",
      th_comp_target: "대상",
      th_comp_detail: "상세 진단",
      rev_section_title: "개정판 전후 비교 · 리버털 검증",
      rev_section_note: "기준 원고(v1)와 개정 원고(v2)의 분량·섹션 변경률·이슈 해결 여부·인용 변화 및 리버털 이행 여부를 검증합니다.",
      rev_btn_export: "비교 리포트 저장 (.md)",
      rev_pane_v1: "기준 원고 (v1)",
      rev_pane_v2: "개정 원고 (v2)",
      rev_lbl_v1_file: "v1 원고 파일 (.pdf / .tex / .md)",
      rev_lbl_v1_bib: "v1 참고문헌 파일 (.bib, 선택)",
      rev_lbl_v2_file: "v2 원고 파일 (.pdf / .tex / .md)",
      rev_lbl_v2_bib: "v2 참고문헌 파일 (.bib, 선택)",
      rev_chk_stage1: "Stage 1 점수 변화 포함",
      rev_btn_compare: "전후 비교 실행",
      rev_sec_stage1: "Stage 1 점수 변화",
      rev_sec_sections: "섹션별 분량 및 텍스트 변경률",
      rev_sec_issues: "결정론적 이슈 해결 · 지속 · 신규 회귀",
      rev_sec_bib: "참고문헌 변경 내역",
      rev_sec_verify: "리버털 이행 검증 (LLM 감사)",
      rev_verify_hint: "공허한 약속(Hollow Claim) 및 신규 회귀 탐지",
      rev_lbl_comments: "심사위원 코멘트 (필수)",
      rev_ph_comments: "Reviewer 1:\nW1: Table 1에 표준편차가 누락되었습니다.\nQ1: 학습률 스케줄을 명시하세요.",
      rev_lbl_rebuttal: "저자 리버털 / 답변서 (선택)",
      rev_ph_rebuttal: "R1-W1: Table 1에 5-seed 표준편차를 추가했습니다.",
      rev_btn_verify: "이행 검증 실행",
      err_rev_files: "기준 원고(v1)와 개정 원고(v2) 파일을 모두 선택해 주세요.",
      loading_rev_compare: "v1 ↔ v2 전후 비교 분석 중...",
      err_rev_compare: "전후 비교 실패",
      err_rev_comments: "검증할 심사위원 코멘트를 입력해 주세요.",
      err_rev_verify_start: "이행 검증 시작 오류",
      err_rev_export: "비교 리포트 내보내기 실패",
      btn_upgrade_bib: "BibTeX 업그레이드",
      btn_download_bib: ".bib 다운로드",
      btn_copy_bib: "복사",
      bib_copied: "복사됨",
      loading_upgrade_bib: "출판본 BibTeX 패치 생성 중...",
      err_upgrade_bib: "BibTeX 업그레이드 실패",
      no_bib_upgrades: "업그레이드 가능한 프리프린트 항목이 없습니다.",
      th_tbl_id: "표",
      th_tbl_sev: "심각도",
      th_tbl_type: "검사 항목",
      th_tbl_loc: "위치",
      th_tbl_detail: "상세 진단",
      sec_reviewer_panel: "심사위원 패널 평가",
      sec_part_breakdown: "파트별 세분화 평가",
      sec_part_hint: "취약 파트 상세 리뷰 연동",
      th_part: "파트",
      th_score: "점수",
      th_scale: "척도",
      th_conf: "신뢰도",
      th_status: "상태",
      th_deep: "심층 분석",
      sec_venue_rank: "학술지 적합도 비교",
      sec_venue_rank_hint: "행 클릭 시 해당 학술지 재심사",
      sec_verdict_dist: "판정 분포 및 균형",
      sec_verdict_dist_hint: "4인 평균 확률",
      trace_summary: "실행 로그 · OpenAlex 선행연구 · StateGraph 보기",
      tab_critique: "종합 심사",
      tab_rebuttal: "리버털 초안",
      tab_checklist: "수정 체크리스트",
      tab_cover_letter: "커버 레터",
      tab_persona: "개별 심사위원",
      btn_save_md: "마크다운 저장",
      btn_run_stage2: "생성 실행",
      lbl_focus: "분석 초점",
      opt_focus_weakest: "가장 취약한 파트 자동 선택",
      opt_focus_disagreement: "심사위원 간 주요 이견 집중",
      lbl_extra_q: "추가 요청 (선택)",
      ph_extra_q: "예: Table 2 통계 검정 보강 방안을 구체적으로 제안해 주세요.",
      lbl_participating_reviewers: "참여 심사위원",
      stage2_idle: "모드를 선택한 뒤 생성 실행을 누르세요.",
      err_prefix: "오류",
      key_connected_suffix: "연결됨",
      key_manual: "직접 입력됨",
      key_missing: "미설정",
      ph_key_server_suffix: "사용 중 (직접 입력 시 덮어쓰기)",
      ph_key_enter_suffix: "입력",
      loading_models: "모델 목록 조회 중...",
      err_list_models: "모델 조회 실패",
      err_enter_journal: "학술지 또는 학회 이름을 입력해 주세요.",
      loading_synth: "OpenAlex 조회 및 4인 심사 패널 생성 중...",
      err_synth: "학술지 추가 실패",
      err_delete: "삭제 실패",
      err_delete_prefix: "삭제 오류",
      err_enter_arxiv: "arXiv ID 또는 URL을 입력해 주세요.",
      loading_arxiv: "arXiv 원고 불러오는 중...",
      err_arxiv: "arXiv 불러오기 실패",
      err_pick_file: "업로드할 파일을 선택해 주세요.",
      loading_upload: "원고 분석 중...",
      err_upload: "업로드 실패",
      loading_guidelines_short: "조회 중...",
      loading_guidelines: "투고 규정을 조회하고 있습니다...",
      err_guidelines: "투고 규정 조회 실패",
      err_guidelines_prefix: "조회 오류",
      err_stage1: "심사 실행 오류",
      err_stage2_start: "생성 시작 오류",
      err_stage2_poll: "상태 조회 오류",
      err_stage2_gen: "생성 오류",
      err_export: "내보내기 실패",
      err_export_prefix: "내보내기 오류",
      panel_label: "심사 패널",
      radar_aria: "파트 균형 차트",
      venue_selected: "선택됨",
      venue_switch: "전환",
      th_cite_status: "상태",
      th_cite_work: "인용 문헌",
      th_cite_match: "대조 결과",
      th_cite_reason: "사유",
      part_weak: "보완 필요",
      part_solid: "양호",
      btn_deep_review: "상세 리뷰",
      trace_ext_urls: "외부 링크 검사",
      trace_openalex: "OpenAlex 선행연구",
    },
    en: {
      top_model_settings: "Model Settings",
      top_export: "Export (.md)",
      lbl_provider: "Provider",
      lbl_stage1_model: "Screening Model",
      lbl_stage2_model: "Review & Synthesis Model",
      lbl_api_key: "API Key",
      btn_list_models: "List Models",
      ph_base_url: "https://openrouter.ai/api/v1 or http://localhost:11434/v1",
      btn_toggle_base_url: "Endpoint Base URL",
      pane_manuscript: "Manuscript",
      lbl_arxiv_id: "arXiv ID or URL",
      ph_arxiv_id: "e.g., 2305.10601 or https://arxiv.org/abs/2305.10601",
      btn_load: "Load",
      note_arxiv: "Fetches public arXiv metadata and PDF into memory to audit manuscript length and references.",
      lbl_pdf_file: "PDF File (Max 50 MB)",
      btn_upload: "Upload",
      note_pdf: "Audits abstract and section word counts, external URL reachability, citations, and retractions.",
      lbl_tex_file: "Manuscript File (.tex / .md)",
      lbl_bib_file: "Bibliography File (.bib, optional)",
      note_latex: "Strips LaTeX comments, detects unreferenced float labels, and checks BibTeX DOIs and retractions.",
      manuscript_none: "No manuscript loaded",
      pane_venue: "Target Venue",
      lbl_domain: "Discipline",
      opt_all_domains: "All",
      lbl_venue: "Journal / Conference",
      btn_delete: "Delete",
      btn_add_venue: "+ Add Custom Venue",
      btn_guidelines: "Author Guidelines",
      drawer_custom_title: "Add Any Venue (OpenAlex Grounding & 4-Reviewer Panel Synthesis)",
      btn_close: "Close",
      ph_custom_journal: "e.g., Journal of Operations Management, Technovation, Nature Energy",
      btn_add: "Add",
      chk_urls: "Check External URLs",
      chk_citations: "Citation & Retraction Audit",
      chk_double_blind: "Double-Blind Anonymity Audit",
      btn_run_stage1: "Run Screening",
      btn_guidelines_short: "Guidelines",
      kv_harness: "Harness Audit",
      kv_sections: "Section Words",
      kv_arxiv: "arXiv Category",
      sec_citation_audit: "Citation & Retraction Audit",
      sec_table_audit: "Table & Statistical Consistency Audit",
      sec_compliance_audit: "Double-Blind Anonymity & Cross-Reference Audit",
      th_comp_cat: "Category",
      th_comp_sev: "Severity",
      th_comp_type: "Check",
      th_comp_target: "Target",
      th_comp_detail: "Diagnostic Detail",
      rev_section_title: "Revision Comparison & Rebuttal Verification",
      rev_section_note: "Compare base (v1) vs revised (v2) word deltas, section change ratios, issue resolution, bibliography updates, and rebuttal fulfillment.",
      rev_btn_export: "Export Comparison (.md)",
      rev_pane_v1: "Base Manuscript (v1)",
      rev_pane_v2: "Revised Manuscript (v2)",
      rev_lbl_v1_file: "v1 Manuscript (.pdf / .tex / .md)",
      rev_lbl_v1_bib: "v1 Bibliography (.bib, optional)",
      rev_lbl_v2_file: "v2 Manuscript (.pdf / .tex / .md)",
      rev_lbl_v2_bib: "v2 Bibliography (.bib, optional)",
      rev_chk_stage1: "Include Stage 1 Score Delta",
      rev_btn_compare: "Compare Revisions",
      rev_sec_stage1: "Stage 1 Score Shifts",
      rev_sec_sections: "Section-by-Section Word & Change Deltas",
      rev_sec_issues: "Deterministic Issue Resolution · Persisting · New Regressions",
      rev_sec_bib: "Bibliography Changes",
      rev_sec_verify: "Rebuttal Fulfillment Verification (LLM Audit)",
      rev_verify_hint: "Detects hollow rebuttal claims and newly introduced v2 regressions",
      rev_lbl_comments: "Reviewer Comments (Required)",
      rev_ph_comments: "Reviewer 1:\nW1: Table 1 is missing standard deviations.\nQ1: Clarify the learning-rate schedule.",
      rev_lbl_rebuttal: "Author Rebuttal / Response Letter (Optional)",
      rev_ph_rebuttal: "R1-W1: Added 5-seed standard deviations to Table 1.",
      rev_btn_verify: "Verify Fulfillment",
      err_rev_files: "Please select both v1 and v2 manuscript files.",
      loading_rev_compare: "Comparing v1 vs v2 manuscripts...",
      err_rev_compare: "Revision comparison failed",
      err_rev_comments: "Please enter reviewer comments to verify.",
      err_rev_verify_start: "Failed to start rebuttal verification",
      err_rev_export: "Failed to export comparison report",
      btn_upgrade_bib: "Upgrade Preprint BibTeX",
      btn_download_bib: "Download .bib",
      btn_copy_bib: "Copy",
      bib_copied: "Copied",
      loading_upgrade_bib: "Generating upgraded BibTeX patch...",
      err_upgrade_bib: "BibTeX upgrade failed",
      no_bib_upgrades: "No upgradable preprint entries found.",
      th_tbl_id: "Table",
      th_tbl_sev: "Severity",
      th_tbl_type: "Check",
      th_tbl_loc: "Location",
      th_tbl_detail: "Diagnostic Detail",
      sec_reviewer_panel: "Reviewer Panel Evaluation",
      sec_part_breakdown: "5-Part Manuscript Breakdown",
      sec_part_hint: "Click any row for targeted deep review",
      th_part: "Section",
      th_score: "Score",
      th_scale: "Scale",
      th_conf: "Conf.",
      th_status: "Status",
      th_deep: "Deep Review",
      sec_venue_rank: "Venue Scope-Fit Ranking",
      sec_venue_rank_hint: "Click a venue to re-screen",
      sec_verdict_dist: "Verdict Distribution & Balance",
      sec_verdict_dist_hint: "4-reviewer mean probs",
      trace_summary: "Execution Trace · OpenAlex Prior Art · StateGraph",
      tab_critique: "Deep Review",
      tab_rebuttal: "Rebuttal Draft",
      tab_checklist: "Revision Checklist",
      tab_cover_letter: "Cover Letter",
      tab_persona: "Individual Reviewers",
      btn_save_md: "Save Markdown",
      btn_run_stage2: "Generate",
      lbl_focus: "Analysis Focus",
      opt_focus_weakest: "Auto-select weakest sections",
      opt_focus_disagreement: "Focus on reviewer disagreements",
      lbl_extra_q: "Additional Request (Optional)",
      ph_extra_q: "e.g., Suggest concrete statistical tests to strengthen Table 2.",
      lbl_participating_reviewers: "Active Reviewers",
      stage2_idle: "Choose a mode and click Generate.",
      err_prefix: "Error",
      key_connected_suffix: "connected",
      key_manual: "Entered manually",
      key_missing: "Not set",
      ph_key_server_suffix: "active (type here to override)",
      ph_key_enter_suffix: "enter key",
      loading_models: "Querying available models...",
      err_list_models: "Failed to query models",
      err_enter_journal: "Please enter a journal or conference name.",
      loading_synth: "Querying OpenAlex & synthesizing 4-reviewer panel...",
      err_synth: "Failed to synthesize venue",
      err_delete: "Failed to delete venue",
      err_delete_prefix: "Delete error",
      err_enter_arxiv: "Please enter an arXiv ID or URL.",
      loading_arxiv: "Loading arXiv manuscript...",
      err_arxiv: "Failed to load arXiv paper",
      err_pick_file: "Please select a manuscript file to upload.",
      loading_upload: "Parsing manuscript...",
      err_upload: "Upload failed",
      loading_guidelines_short: "Loading...",
      loading_guidelines: "Fetching official author guidelines...",
      err_guidelines: "Failed to fetch guidelines",
      err_guidelines_prefix: "Lookup error",
      err_stage1: "Stage 1 screening failed",
      err_stage2_start: "Failed to start Stage 2",
      err_stage2_poll: "Status polling error",
      err_stage2_gen: "Generation error",
      err_export: "Markdown export failed",
      err_export_prefix: "Export error",
      panel_label: "Review Panel",
      radar_aria: "Section balance radar chart",
      venue_selected: "Selected",
      venue_switch: "Switch",
      th_cite_status: "Status",
      th_cite_work: "Cited Reference",
      th_cite_match: "Matched Record",
      th_cite_reason: "Diagnostic Note",
      part_weak: "Needs Revision",
      part_solid: "Solid",
      btn_deep_review: "Deep Review",
      trace_ext_urls: "External URL Checks",
      trace_openalex: "OpenAlex Prior Art",
    },
  };

  function detectInitialLang() {
    try {
      const saved = localStorage.getItem(LANG_STORAGE_KEY);
      if (saved === "en" || saved === "ko") return saved;
    } catch (_err) {
      // Storage unavailable
    }
    const navLang = (navigator.language || "").toLowerCase();
    return navLang.startsWith("ko") ? "ko" : "en";
  }

  const state = {
    lang: detectInitialLang(),
    providers: {},
    serverKeys: {},
    venues: [],
    personasByVenue: {},
    paperParts: {},
    selectedVenueKey: "neurips_icml",
    activeActionMode: "critique",
    stage1Busy: false,
    stage2HasRun: false,
    loadedManuscript: null,
    lastStage1Report: null,
    lastBibUpgrade: null,
    lastRevisionDiff: null,
    lastMermaidText: "",
    lastVenueFits: [],
    venueRankExpanded: false,
    activePollTimer: null,
    revisionPollTimer: null,
    baseUrlManuallyShown: false,
  };

  function isEn() {
    return state.lang === "en";
  }

  function t(key) {
    const dict = I18N[state.lang] || I18N.ko;
    return dict[key] ?? I18N.ko[key] ?? key;
  }

  function formatCategory(rawCat) {
    if (!isEn()) return rawCat;
    return CATEGORY_EN_MAP[rawCat] || rawCat;
  }

  function formatPartLabel(partKey, fallbackLabel) {
    if (!isEn()) return fallbackLabel || partKey;
    return PART_EN_MAP[partKey] || fallbackLabel || partKey;
  }

  function formatDomainLabel(code, fallbackKo) {
    if (!isEn()) return fallbackKo || code || "";
    return DOMAIN_EN_MAP[code] || fallbackKo || code || "";
  }

  function formatProfileLabel(profileKey, fallbackKo) {
    if (!isEn()) return fallbackKo || profileKey || "";
    if (fallbackKo && fallbackKo.includes("Custom")) {
      return "Custom Synthesized 4-Reviewer Panel";
    }
    return PROFILE_EN_MAP[profileKey] || fallbackKo || profileKey || "";
  }

  function formatWordStatus(rawStatus) {
    if (!isEn()) return rawStatus || "적정 범위";
    return WORD_STATUS_EN_MAP[rawStatus] || rawStatus || "Within Range";
  }

  const el = {
    toggleEngineBtn: document.getElementById("toggleEngineBtn"),
    enginePanel: document.getElementById("enginePanel"),
    providerSelect: document.getElementById("providerSelect"),
    stage1ModelInput: document.getElementById("stage1ModelInput"),
    stage2ModelInput: document.getElementById("stage2ModelInput"),
    stage1ModelList: document.getElementById("stage1ModelList"),
    stage2ModelList: document.getElementById("stage2ModelList"),
    apiKeyInput: document.getElementById("apiKeyInput"),
    inlineKeyHint: document.getElementById("inlineKeyHint"),
    providerKeyBadge: document.getElementById("providerKeyBadge"),
    providerKeyBadgeText: document.getElementById("providerKeyBadgeText"),
    baseUrlRow: document.getElementById("baseUrlRow"),
    baseUrlInput: document.getElementById("baseUrlInput"),
    toggleBaseUrlBtn: document.getElementById("toggleBaseUrlBtn"),
    listModelsBtn: document.getElementById("listModelsBtn"),
    listModelsFeedback: document.getElementById("listModelsFeedback"),
    modelsStatusTag: document.getElementById("modelsStatusTag"),

    activePackBadge: document.getElementById("activePackBadge"),
    arxivIdInput: document.getElementById("arxivIdInput"),
    loadArxivBtn: document.getElementById("loadArxivBtn"),
    pdfFileInput: document.getElementById("pdfFileInput"),
    uploadPdfBtn: document.getElementById("uploadPdfBtn"),
    textManuscriptInput: document.getElementById("textManuscriptInput"),
    bibFileInput: document.getElementById("bibFileInput"),
    uploadLatexBtn: document.getElementById("uploadLatexBtn"),
    manuscriptStatus: document.getElementById("manuscriptStatus"),

    domainFilterSelect: document.getElementById("domainFilterSelect"),
    venueSelect: document.getElementById("venueSelect"),
    customVenueBadge: document.getElementById("customVenueBadge"),
    deleteCustomVenueBtn: document.getElementById("deleteCustomVenueBtn"),
    venueFocusHint: document.getElementById("venueFocusHint"),
    venuePersonaPreview: document.getElementById("venuePersonaPreview"),
    toggleCustomVenueBtn: document.getElementById("toggleCustomVenueBtn"),
    customVenueDrawer: document.getElementById("customVenueDrawer"),
    closeCustomDrawerBtn: document.getElementById("closeCustomDrawerBtn"),
    customJournalNameInput: document.getElementById("customJournalNameInput"),
    synthesizeVenueBtn: document.getElementById("synthesizeVenueBtn"),
    synthesizeStatus: document.getElementById("synthesizeStatus"),

    checkGuidelinesBtn: document.getElementById("checkGuidelinesBtn"),
    stage1GuidelinesBtn: document.getElementById("stage1GuidelinesBtn"),
    guidelinesStatus: document.getElementById("guidelinesStatus"),
    guidelinesBox: document.getElementById("guidelinesBox"),

    checkUrlsToggle: document.getElementById("checkUrlsToggle"),
    checkCitationsToggle: document.getElementById("checkCitationsToggle"),
    doubleBlindToggle: document.getElementById("doubleBlindToggle"),
    stage1Status: document.getElementById("stage1Status"),
    runStage1Btn: document.getElementById("runStage1Btn"),

    stage1ResultSection: document.getElementById("stage1ResultSection"),
    upgradeBibBtn: document.getElementById("upgradeBibBtn"),
    bibUpgradeDiffBox: document.getElementById("bibUpgradeDiffBox"),
    tableAuditBox: document.getElementById("tableAuditBox"),
    tableAuditBadges: document.getElementById("tableAuditBadges"),
    tableAuditNote: document.getElementById("tableAuditNote"),
    tableAuditWarnings: document.getElementById("tableAuditWarnings"),
    tableAuditWrap: document.getElementById("tableAuditWrap"),
    complianceAuditBox: document.getElementById("complianceAuditBox"),
    complianceAuditBadges: document.getElementById("complianceAuditBadges"),
    complianceAuditWarnings: document.getElementById("complianceAuditWarnings"),
    complianceAuditWrap: document.getElementById("complianceAuditWrap"),
    stage2Section: document.getElementById("stage2Section"),
    headerExportBtn: document.getElementById("headerExportBtn"),
    exportMdBtn: document.getElementById("exportMdBtn"),
    focusSelect: document.getElementById("focusSelect"),
    personaCheckboxes: document.getElementById("personaCheckboxes"),
    stage2QuestionInput: document.getElementById("stage2QuestionInput"),
    stage2Status: document.getElementById("stage2Status"),
    runStage2Btn: document.getElementById("runStage2Btn"),
    deepOutput: document.getElementById("deepOutput"),

    revisionSection: document.getElementById("revisionSection"),
    revV1FileInput: document.getElementById("revV1FileInput"),
    revV1BibInput: document.getElementById("revV1BibInput"),
    revV2FileInput: document.getElementById("revV2FileInput"),
    revV2BibInput: document.getElementById("revV2BibInput"),
    revDoubleBlindToggle: document.getElementById("revDoubleBlindToggle"),
    revCitationsToggle: document.getElementById("revCitationsToggle"),
    revWithStage1Toggle: document.getElementById("revWithStage1Toggle"),
    revisionCompareStatus: document.getElementById("revisionCompareStatus"),
    runRevisionCompareBtn: document.getElementById("runRevisionCompareBtn"),
    exportRevisionMdBtn: document.getElementById("exportRevisionMdBtn"),
    revisionResultWrap: document.getElementById("revisionResultWrap"),
    revisionMetricStrip: document.getElementById("revisionMetricStrip"),
    revisionStage1DeltaBox: document.getElementById("revisionStage1DeltaBox"),
    revisionStage1Summary: document.getElementById("revisionStage1Summary"),
    revisionStage1Wrap: document.getElementById("revisionStage1Wrap"),
    revisionSectionWrap: document.getElementById("revisionSectionWrap"),
    revisionIssuesWrap: document.getElementById("revisionIssuesWrap"),
    revisionBibWrap: document.getElementById("revisionBibWrap"),
    reviewerCommentsInput: document.getElementById("reviewerCommentsInput"),
    authorRebuttalInput: document.getElementById("authorRebuttalInput"),
    rebuttalVerifyStatus: document.getElementById("rebuttalVerifyStatus"),
    runRebuttalVerifyBtn: document.getElementById("runRebuttalVerifyBtn"),
    rebuttalVerifyOutput: document.getElementById("rebuttalVerifyOutput"),
  };

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function cleanMetaText(str) {
    return String(str ?? "").replace(/[\s;,|]+$/g, "").replace(/^[\s;,|]+/g, "").trim();
  }

  function fmtInt(n) {
    return Number(n || 0).toLocaleString("en-US");
  }

  function currentProviderPayload() {
    const provider = el.providerSelect.value;
    const baseUrl = el.baseUrlInput.value.trim();
    const apiKey = el.apiKeyInput.value.trim();
    return {
      provider,
      stage1_model: el.stage1ModelInput.value.trim() || undefined,
      stage2_model: el.stage2ModelInput.value.trim() || undefined,
      api_key: apiKey || null,
      base_url: baseUrl || null,
    };
  }

  function displayStage1Model(pCfg) {
    return pCfg.stage1_model || (state.providers[pCfg.provider] && state.providers[pCfg.provider].stage1_default) || pCfg.provider;
  }

  function displayStage2Model(pCfg) {
    return pCfg.stage2_model || (state.providers[pCfg.provider] && state.providers[pCfg.provider].stage2_default) || pCfg.provider;
  }

  // -------------------------------------------------------------------
  // Language Switching & Static/Dynamic i18n
  // -------------------------------------------------------------------
  function applyStaticI18n() {
    document.documentElement.lang = state.lang;
    document.querySelectorAll(".lang-btn[data-lang]").forEach(btn => {
      const active = btn.dataset.lang === state.lang;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    document.querySelectorAll("[data-i18n]").forEach(node => {
      const key = node.dataset.i18n;
      if (key === "stage2_idle" && state.stage2HasRun) return;
      node.textContent = t(key);
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach(node => {
      const key = node.dataset.i18nPlaceholder;
      node.placeholder = t(key);
    });
  }

  function renderManuscriptStatus() {
    const m = state.loadedManuscript;
    if (!m) {
      el.manuscriptStatus.className = "doc-status";
      el.manuscriptStatus.textContent = t("manuscript_none");
      return;
    }
    el.manuscriptStatus.className = "doc-status loaded";
    if (m.kind === "arxiv") {
      el.manuscriptStatus.textContent = isEn()
        ? `${m.filename} · ${m.page_count} pp · ${m.size_mb} MB · ${m.citations_count} citations extracted`
        : `${m.filename} · ${m.page_count}쪽 · ${m.size_mb} MB · 추출 인용 ${m.citations_count}건`;
    } else {
      const extra = m.has_bibtex ? " + BibTeX" : "";
      el.manuscriptStatus.textContent = isEn()
        ? `${m.filename} [${m.source_type}${extra}] · ${m.citations_count} citations extracted`
        : `${m.filename} [${m.source_type}${extra}] · 추출 인용 ${m.citations_count}건`;
    }
  }

  function setLanguage(lang) {
    const normalized = lang === "en" ? "en" : "ko";
    state.lang = normalized;
    try {
      localStorage.setItem(LANG_STORAGE_KEY, normalized);
    } catch (_err) {
      // Storage unavailable
    }
    applyStaticI18n();
    syncProviderUI(el.providerSelect.value, { keepModels: true });
    renderManuscriptStatus();
    if (state.venues.length) {
      renderDomainAndFocusOptions();
      renderVenueSelect(state.selectedVenueKey);
    }
    if (state.lastStage1Report) {
      renderStage1(state.lastStage1Report, state.lastMermaidText, { preserveStage2: true });
    }
    if (state.lastRevisionDiff) {
      renderRevisionDiff(state.lastRevisionDiff);
    }
  }

  // -------------------------------------------------------------------
  // Markdown Renderer
  // -------------------------------------------------------------------
  function formatMathExpr(expr) {
    let s = expr;
    s = s.replace(/\\(?:text|mathrm|mathbf|mathit|operatorname|rm)\{([^}]*)\}/g, "$1");
    s = s.replace(/\\frac\{([^}]*)\}\{([^}]*)\}/g, "($1/$2)");
    s = s.replace(/\\sqrt\{([^}]*)\}/g, "√($1)");
    s = s
      .replace(/\\leq?\b/g, "≤")
      .replace(/\\geq?\b/g, "≥")
      .replace(/\\neq\b/g, "≠")
      .replace(/\\times\b/g, "×")
      .replace(/\\approx\b/g, "≈")
      .replace(/\\pm\b/g, "±")
      .replace(/\\Delta\b/g, "Δ")
      .replace(/\\sigma\b/g, "σ")
      .replace(/\\mu\b/g, "μ")
      .replace(/\\theta\b/g, "θ")
      .replace(/\\alpha\b/g, "α")
      .replace(/\\beta\b/g, "β")
      .replace(/\\lambda\b/g, "λ")
      .replace(/\\cdot\b/g, "·")
      .replace(/\\rightarrow\b|\\to\b/g, "→")
      .replace(/\\%/g, "%")
      .replace(/\\_/g, "_")
      .replace(/\\/g, "");
    return `<code>${s}</code>`;
  }

  function renderSimpleMarkdown(md) {
    const lines = String(md || "").split(/\r?\n/);
    const out = [];
    let inUl = false;
    let inOl = false;
    let inTable = false;
    let inCode = false;
    let codeLines = [];

    const closeUl = () => { if (inUl) { out.push("</ul>"); inUl = false; } };
    const closeOl = () => { if (inOl) { out.push("</ol>"); inOl = false; } };
    const closeLists = () => { closeUl(); closeOl(); };
    const closeTable = () => { if (inTable) { out.push("</tbody></table>"); inTable = false; } };

    const fmtInline = (txt) => {
      let h = escapeHtml(txt).replace(/\u0000/g, "");
      const tokens = [];
      const stash = (frag) => {
        const idx = tokens.length;
        tokens.push(frag);
        return `\u0000TOK${idx}\u0000`;
      };
      const fmtEmphasisAndMath = (seg) => {
        let s = seg;
        s = s.replace(/\$\$([^$]+)\$\$/g, (_, e) => stash(formatMathExpr(e)));
        s = s.replace(/(?<!\\)\$(?!\s|\d+(?:[.,]\d+)?(?:\s|\/|,|\)|$))([^$\n]+?)(?<!\s)\$(?!\d)/g, (_, e) => stash(formatMathExpr(e)));
        s = s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
        s = s.replace(/(?<!\*)\*([^*]+?)\*(?!\*)/g, "<em>$1</em>");
        return s;
      };
      h = h.replace(/`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, code, label, url) => {
        if (code !== undefined) {
          return stash(`<code>${code}</code>`);
        }
        const safeLabel = fmtEmphasisAndMath(
          label.replace(/`([^`]+)`/g, (_m, c) => stash(`<code>${c}</code>`))
        );
        return stash(`<a href="${url}" target="_blank" rel="noopener noreferrer">${safeLabel}</a>`);
      });
      h = fmtEmphasisAndMath(h);
      let prev;
      do {
        prev = h;
        h = h.replace(/\u0000TOK(\d+)\u0000/g, (_, idx) => tokens[Number(idx)] ?? "");
      } while (h !== prev);
      return h;
    };

    for (const rawLine of lines) {
      const trimmed = rawLine.trim();
      if (trimmed.startsWith("```")) {
        closeLists();
        closeTable();
        if (!inCode) {
          inCode = true;
          codeLines = [];
        } else {
          out.push(`<pre class="trace-pre"><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
          inCode = false;
          codeLines = [];
        }
        continue;
      }
      if (inCode) {
        codeLines.push(rawLine);
        continue;
      }
      if (!trimmed) {
        closeLists();
        closeTable();
        continue;
      }
      if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
        closeLists();
        const cells = trimmed.slice(1, -1).split("|").map(c => c.trim());
        if (cells.every(c => /^:?-{2,}:?$/.test(c))) continue;
        if (!inTable) {
          out.push('<table class="md-table"><thead><tr>' + cells.map(c => `<th>${fmtInline(c)}</th>`).join("") + "</tr></thead><tbody>");
          inTable = true;
        } else {
          out.push("<tr>" + cells.map(c => `<td>${fmtInline(c)}</td>`).join("") + "</tr>");
        }
        continue;
      }
      closeTable();

      if (/^---+$/.test(trimmed)) { closeLists(); out.push("<hr />"); continue; }
      if (trimmed.startsWith("#### ")) { closeLists(); out.push(`<h4>${fmtInline(trimmed.slice(5))}</h4>`); continue; }
      if (trimmed.startsWith("### ")) { closeLists(); out.push(`<h4>${fmtInline(trimmed.slice(4))}</h4>`); continue; }
      if (trimmed.startsWith("## ")) { closeLists(); out.push(`<h3>${fmtInline(trimmed.slice(3))}</h3>`); continue; }
      if (trimmed.startsWith("# ")) { closeLists(); out.push(`<h3>${fmtInline(trimmed.slice(2))}</h3>`); continue; }
      if (trimmed.startsWith("> ")) { closeLists(); out.push(`<blockquote>${fmtInline(trimmed.slice(2))}</blockquote>`); continue; }

      const chkMatch = trimmed.match(/^[-*]\s+\[([ xX])\]\s+(.+)$/);
      if (chkMatch) {
        closeOl();
        if (!inUl) { out.push("<ul>"); inUl = true; }
        const doneCls = chkMatch[1].toLowerCase() === "x" ? "done" : "";
        out.push(`<li class="chk-item"><span class="chk-box ${doneCls}"></span><span>${fmtInline(chkMatch[2])}</span></li>`);
        continue;
      }
      if (/^[-*•]\s+/.test(trimmed)) {
        closeOl();
        if (!inUl) { out.push("<ul>"); inUl = true; }
        out.push(`<li>${fmtInline(trimmed.replace(/^[-*•]\s+/, ""))}</li>`);
        continue;
      }
      const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);
      if (olMatch) {
        closeUl();
        if (!inOl) { out.push("<ol>"); inOl = true; }
        out.push(`<li>${fmtInline(olMatch[1])}</li>`);
        continue;
      }
      closeLists();
      out.push(`<p style="margin:6px 0;">${fmtInline(trimmed)}</p>`);
    }
    if (inCode) out.push(`<pre class="trace-pre"><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
    closeLists();
    closeTable();
    return out.join("\n");
  }

  // -------------------------------------------------------------------
  // Provider Configuration & Live Model Discovery
  // -------------------------------------------------------------------
  function populateDatalist(datalistEl, models) {
    datalistEl.innerHTML = (models || [])
      .map(m => `<option value="${escapeHtml(m)}"></option>`)
      .join("");
  }

  function updateTopbarSummary() {
    const providerKey = el.providerSelect.value;
    const meta = state.providers[providerKey] || {};
    const s1 = el.stage1ModelInput.value.trim() || meta.stage1_default || "";
    const s2 = el.stage2ModelInput.value.trim() || meta.stage2_default || "";
    const hasServerKey = Boolean(state.serverKeys[providerKey]);
    const hasManualKey = Boolean(el.apiKeyInput.value.trim());
    const ready = hasServerKey || hasManualKey || providerKey === "openai_compatible";

    el.providerKeyBadge.className = `status-dot ${ready ? "ok" : "missing"}`;
    el.providerKeyBadgeText.textContent = `${providerKey} · ${s1} / ${s2}`;
  }

  function syncProviderUI(providerKey, opts = {}) {
    const meta = state.providers[providerKey];
    if (!meta) return;
    if (!opts.keepModels) {
      populateDatalist(el.stage1ModelList, meta.stage1_models || []);
      populateDatalist(el.stage2ModelList, meta.stage2_models || []);
      el.stage1ModelInput.value = meta.stage1_default || "";
      el.stage2ModelInput.value = meta.stage2_default || "";
    }

    if (providerKey === "openai_compatible") {
      el.baseUrlRow.classList.remove("hidden");
      if (!el.baseUrlInput.value.trim()) {
        el.baseUrlInput.value = meta.default_base_url || "https://openrouter.ai/api/v1";
      }
    } else if (!state.baseUrlManuallyShown) {
      el.baseUrlRow.classList.add("hidden");
      el.baseUrlInput.value = "";
    }

    const hasServerKey = Boolean(state.serverKeys[providerKey]);
    const hasManualKey = Boolean(el.apiKeyInput.value.trim());
    const envName = meta.env_var || "API_KEY";

    if (hasServerKey) {
      el.inlineKeyHint.className = "inline-key-hint ok";
      el.inlineKeyHint.textContent = `${envName} ${t("key_connected_suffix")}`;
      el.apiKeyInput.placeholder = `${envName} ${t("ph_key_server_suffix")}`;
    } else {
      el.inlineKeyHint.className = "inline-key-hint missing";
      el.inlineKeyHint.textContent = hasManualKey ? t("key_manual") : t("key_missing");
      el.apiKeyInput.placeholder = `${envName} (${t("ph_key_enter_suffix")})`;
    }

    el.modelsStatusTag.textContent = `${meta.label} · ${meta.stage1_default} / ${meta.stage2_default}`;
    updateTopbarSummary();
  }

  async function refreshProvidersFromServer() {
    try {
      const res = await fetch("api/providers", { headers: sessionHeaders() });
      const data = await res.json();
      if (data.ok) {
        state.providers = data.providers || {};
        state.serverKeys = data.server_keys || {};
        syncProviderUI(el.providerSelect.value, { keepModels: Boolean(el.stage1ModelInput.value.trim()) });
      }
    } catch (_err) {
      // Bootstrap payload already embedded
    }
  }

  async function handleListModels() {
    const btn = el.listModelsBtn;
    btn.disabled = true;
    el.listModelsFeedback.innerHTML = `<span class="spinner"></span>${escapeHtml(t("loading_models"))}`;
    try {
      const res = await fetch("api/list_models", {
        method: "POST",
        headers: sessionHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify(currentProviderPayload()),
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || t("err_list_models"));
      const meta = state.providers[data.provider] || {};
      const merged1 = Array.from(new Set([...(meta.stage1_models || []), ...(data.models || [])]));
      const merged2 = Array.from(new Set([...(meta.stage2_models || []), ...(data.models || [])]));
      populateDatalist(el.stage1ModelList, merged1);
      populateDatalist(el.stage2ModelList, merged2);
      el.listModelsFeedback.textContent = isEn()
        ? `Loaded ${data.count} ${data.provider} models`
        : `${data.provider} 모델 ${data.count}개 반영됨`;
      el.modelsStatusTag.textContent = isEn()
        ? `${data.provider} · ${data.count} models`
        : `${data.provider} · ${data.count}개 모델`;
    } catch (err) {
      el.listModelsFeedback.textContent = `${t("err_prefix")}: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  }

  // -------------------------------------------------------------------
  // Venues Filtering & Custom Venue Synthesis
  // -------------------------------------------------------------------
  function renderDomainAndFocusOptions() {
    const customCount = state.venues.filter(v => v.is_custom).length;
    el.activePackBadge.textContent = isEn()
      ? `${state.venues.length} Q1 Venues` + (customCount ? ` (${customCount} Custom)` : "")
      : `Q1 ${state.venues.length}개` + (customCount ? ` (Custom ${customCount})` : "");

    const prevFilter = el.domainFilterSelect.value || "all";
    const categories = Array.from(
      new Set(state.venues.map(v => (v.is_custom ? "직접 추가한 학술지" : (v.category || v.domain || "기타"))))
    );
    el.domainFilterSelect.innerHTML =
      `<option value="all">${escapeHtml(t("opt_all_domains"))}</option>` +
      categories
        .map(c => `<option value="${escapeHtml(c)}">${escapeHtml(formatCategory(c))}</option>`)
        .join("");
    if (categories.includes(prevFilter)) {
      el.domainFilterSelect.value = prevFilter;
    }

    const prevFocus = el.focusSelect.value || "auto_weakest";
    el.focusSelect.innerHTML =
      `<option value="auto_weakest">${escapeHtml(t("opt_focus_weakest"))}</option>` +
      `<option value="reviewer_disagreement">${escapeHtml(t("opt_focus_disagreement"))}</option>` +
      Object.entries(state.paperParts)
        .map(([pk, pm]) => `<option value="${escapeHtml(pk)}">${escapeHtml(formatPartLabel(pk, pm.label))}</option>`)
        .join("");
    if (Array.from(el.focusSelect.options).some(o => o.value === prevFocus)) {
      el.focusSelect.value = prevFocus;
    }
  }

  function applyVenuesPayload(data, selectVenueKey = null) {
    state.venues = data.venues || [];
    state.personasByVenue = data.personas_by_venue || {};
    state.paperParts = data.paper_parts || {};
    renderDomainAndFocusOptions();
    renderVenueSelect(selectVenueKey || state.selectedVenueKey);
  }

  function renderVenueSelect(preferredKey = null) {
    const filterCat = el.domainFilterSelect.value || "all";
    const filtered = filterCat === "all"
      ? state.venues
      : state.venues.filter(v => (v.is_custom ? "직접 추가한 학술지" : (v.category || v.domain || "기타")) === filterCat);

    const groups = new Map();
    for (const v of filtered) {
      const cat = v.is_custom ? "직접 추가한 학술지" : (v.category || v.domain || "기타");
      if (!groups.has(cat)) groups.set(cat, []);
      groups.get(cat).push(v);
    }

    el.venueSelect.innerHTML = "";
    for (const [catName, list] of groups.entries()) {
      const og = document.createElement("optgroup");
      og.label = formatCategory(catName);
      for (const v of list) {
        const opt = document.createElement("option");
        opt.value = v.key;
        if (v.is_custom) {
          const customLabel = cleanMetaText(isEn() ? (v.name || v.short_name) : (v.short_name || v.name));
          const clippedCustom = customLabel.length > 52 ? `${customLabel.slice(0, 49)}...` : customLabel;
          opt.textContent = `[Custom] ${clippedCustom}`;
        } else if (isEn()) {
          const enLabel = cleanMetaText(v.name || v.short_name);
          opt.textContent = enLabel.length > 58 ? `${enLabel.slice(0, 55)}...` : enLabel;
        } else {
          opt.textContent = v.short_name || v.name;
        }
        og.appendChild(opt);
      }
      el.venueSelect.appendChild(og);
    }

    const keys = filtered.map(v => v.key);
    if (preferredKey && keys.includes(preferredKey)) {
      el.venueSelect.value = preferredKey;
    } else if (keys.includes("neurips_icml")) {
      el.venueSelect.value = "neurips_icml";
    } else if (keys.length) {
      el.venueSelect.value = keys[0];
    }
    state.selectedVenueKey = el.venueSelect.value;
    updateSelectedVenueMeta();
  }

  function updateSelectedVenueMeta() {
    const vkey = el.venueSelect.value;
    state.selectedVenueKey = vkey;
    const venue = state.venues.find(v => v.key === vkey);
    if (!venue) {
      el.venueFocusHint.innerHTML = "";
      el.venuePersonaPreview.innerHTML = "";
      return;
    }

    el.customVenueBadge.classList.toggle("hidden", !venue.is_custom);
    el.deleteCustomVenueBtn.classList.toggle("hidden", !venue.is_custom);

    const pub = cleanMetaText(venue.publisher);
    const issn = cleanMetaText(venue.issn);
    const metaParts = [];
    if (pub) metaParts.push(pub);
    if (issn) metaParts.push(`ISSN ${issn}`);
    if (isEn()) {
      metaParts.push(`Abstract ≤ ${fmtInt(venue.abstract_word_limit)} words`);
      metaParts.push(`Body ${fmtInt(venue.word_limit_min)}–${fmtInt(venue.word_limit_max)} words`);
    } else {
      metaParts.push(`초록 ${fmtInt(venue.abstract_word_limit)}단어 이하`);
      metaParts.push(`본문 ${fmtInt(venue.word_limit_min)}~${fmtInt(venue.word_limit_max)}단어`);
    }

    const noteText = cleanMetaText(
      isEn()
        ? (venue.scope_summary || venue.review_style_notes)
        : (venue.review_style_notes || venue.scope_summary)
    );
    el.venueFocusHint.innerHTML =
      `<div class="venue-meta-top">${escapeHtml(metaParts.join(" · "))}</div>` +
      `<div>${escapeHtml(noteText)}</div>`;

    const personas = state.personasByVenue[vkey] || venue.custom_personas || [];
    el.venuePersonaPreview.innerHTML = personas.length
      ? `<strong>${escapeHtml(t("panel_label"))}</strong> · ${personas.map(p => escapeHtml(p.role)).join(" / ")}`
      : "";

    const prevChecked = new Set(
      Array.from(document.querySelectorAll('input[name="stage2Persona"]:checked')).map(c => c.value)
    );
    const hasExisting = document.querySelectorAll('input[name="stage2Persona"]').length > 0;
    const hasIntersection = personas.some(p => prevChecked.has(p.id));
    el.personaCheckboxes.innerHTML = personas
      .map(p => {
        const checked = (!hasExisting || !hasIntersection || prevChecked.has(p.id)) ? "checked" : "";
        const displayName = isEn() ? (p.role || p.name) : p.name;
        return `
          <label class="persona-chk-chip">
            <input type="checkbox" name="stage2Persona" value="${escapeHtml(p.id)}" ${checked} />
            <span>${escapeHtml(displayName)}</span>
          </label>
        `;
      })
      .join("");
  }

  async function loadVenues(selectVenueKey = null) {
    const res = await fetch("api/venues", { headers: sessionHeaders() });
    const data = await res.json();
    if (data.ok) {
      applyVenuesPayload(data, selectVenueKey);
    }
  }

  async function handleSynthesizeCustomVenue() {
    const journalName = el.customJournalNameInput.value.trim();
    if (!journalName) {
      el.synthesizeStatus.textContent = t("err_enter_journal");
      return;
    }
    el.synthesizeVenueBtn.disabled = true;
    el.synthesizeStatus.innerHTML = `<span class="spinner"></span>${escapeHtml(t("loading_synth"))}`;
    try {
      const res = await fetch("api/venues/synthesize", {
        method: "POST",
        headers: sessionHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          journal_name: journalName,
          lang: state.lang,
          ...currentProviderPayload(),
        }),
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || t("err_synth"));
      el.domainFilterSelect.value = "all";
      applyVenuesPayload(data, data.venue.key);
      el.synthesizeStatus.textContent = isEn()
        ? `Added ${cleanMetaText(data.venue.name)} (${(data.personas || []).length} personas)`
        : `${cleanMetaText(data.venue.name)} 추가 완료 (심사위원 ${(data.personas || []).length}명)`;
      el.customJournalNameInput.value = "";
    } catch (err) {
      el.synthesizeStatus.textContent = `${t("err_prefix")}: ${err.message}`;
    } finally {
      el.synthesizeVenueBtn.disabled = false;
    }
  }

  async function handleDeleteCustomVenue() {
    const vkey = el.venueSelect.value;
    if (!vkey) return;
    el.deleteCustomVenueBtn.disabled = true;
    try {
      const res = await fetch("api/venues/" + encodeURIComponent(vkey), {
        method: "DELETE",
        headers: sessionHeaders(),
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || t("err_delete"));
      applyVenuesPayload(data);
    } catch (err) {
      el.synthesizeStatus.textContent = `${t("err_delete_prefix")}: ${err.message}`;
    } finally {
      el.deleteCustomVenueBtn.disabled = false;
    }
  }

  // -------------------------------------------------------------------
  // Manuscript Loaders
  // -------------------------------------------------------------------
  async function loadArxivPaper() {
    const arxivId = el.arxivIdInput.value.trim();
    if (!arxivId) {
      el.manuscriptStatus.textContent = t("err_enter_arxiv");
      return;
    }
    el.loadArxivBtn.disabled = true;
    el.manuscriptStatus.className = "doc-status";
    el.manuscriptStatus.innerHTML = `<span class="spinner"></span>${escapeHtml(t("loading_arxiv"))}`;
    try {
      const res = await fetch("api/load_arxiv", {
        method: "POST",
        headers: sessionHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ arxiv_id: arxivId }),
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || t("err_arxiv"));
      state.loadedManuscript = {
        kind: "arxiv",
        filename: data.filename,
        page_count: data.page_count,
        size_mb: data.size_mb,
        citations_count: data.citations_count,
      };
      renderManuscriptStatus();
    } catch (err) {
      state.loadedManuscript = null;
      el.manuscriptStatus.className = "doc-status";
      el.manuscriptStatus.textContent = `${t("err_prefix")}: ${err.message}`;
    } finally {
      el.loadArxivBtn.disabled = false;
    }
  }

  async function uploadManuscript(fileInput, bibInput = null) {
    if (!fileInput.files || !fileInput.files.length) {
      el.manuscriptStatus.textContent = t("err_pick_file");
      return;
    }
    const fd = new FormData();
    fd.append("file", fileInput.files[0]);
    if (bibInput && bibInput.files && bibInput.files.length) {
      fd.append("bib_file", bibInput.files[0]);
    }
    el.manuscriptStatus.className = "doc-status";
    el.manuscriptStatus.innerHTML = `<span class="spinner"></span>${escapeHtml(t("loading_upload"))}`;
    try {
      const res = await fetch("api/upload_manuscript", {
        method: "POST",
        headers: sessionHeaders(),
        body: fd,
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || t("err_upload"));
      state.loadedManuscript = {
        kind: "upload",
        filename: data.filename,
        source_type: data.source_type,
        has_bibtex: Boolean(data.has_bibtex),
        citations_count: data.citations_count,
      };
      renderManuscriptStatus();
    } catch (err) {
      state.loadedManuscript = null;
      el.manuscriptStatus.className = "doc-status";
      el.manuscriptStatus.textContent = `${t("err_prefix")}: ${err.message}`;
    }
  }

  // -------------------------------------------------------------------
  // Online Guidelines Lookup
  // -------------------------------------------------------------------
  async function fetchJournalGuidelines() {
    const vkey = el.venueSelect.value;
    el.checkGuidelinesBtn.disabled = true;
    el.stage1GuidelinesBtn.disabled = true;
    el.guidelinesStatus.innerHTML = `<span class="spinner"></span>${escapeHtml(t("loading_guidelines_short"))}`;
    el.guidelinesBox.classList.remove("hidden");
    el.guidelinesBox.innerHTML = `<div class="status-line"><span class="spinner"></span>${escapeHtml(t("loading_guidelines"))}</div>`;
    try {
      const res = await fetch("api/journal_guidelines", {
        method: "POST",
        headers: sessionHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          venue_key: vkey,
          lang: state.lang,
          ...currentProviderPayload(),
        }),
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || t("err_guidelines"));
      el.guidelinesBox.innerHTML = `
        <div class="guideline-head">
          <span class="mono-muted">${escapeHtml(data.venue_name)} · ${escapeHtml(data.provider)} / ${escapeHtml(data.model_name)}</span>
          <button type="button" class="btn-text" id="closeGuidelinesBoxBtn">${escapeHtml(t("btn_close"))}</button>
        </div>
        ${renderSimpleMarkdown(data.guidelines)}
      `;
      document.getElementById("closeGuidelinesBoxBtn").addEventListener("click", () => {
        el.guidelinesBox.classList.add("hidden");
      });
      el.guidelinesStatus.textContent = "";
    } catch (err) {
      el.guidelinesBox.innerHTML = `<div style="color:var(--err);">${escapeHtml(t("err_guidelines_prefix"))}: ${escapeHtml(err.message)}</div>`;
      el.guidelinesStatus.textContent = "";
    } finally {
      el.checkGuidelinesBtn.disabled = false;
      el.stage1GuidelinesBtn.disabled = false;
    }
  }

  // -------------------------------------------------------------------
  // Minimal Monochrome Radar SVG & Stage 1 Rendering
  // -------------------------------------------------------------------
  function renderPartsRadarSvg(parts, weakSet) {
    if (!parts || !parts.length) return "";
    const cx = 148, cy = 112, maxR = 68;
    const shortLabels = isEn() ? PART_RADAR_EN : PART_RADAR_KO;
    const n = parts.length;
    const angleAt = i => (-Math.PI / 2) + (2 * Math.PI * i / n);
    const pt = (i, r) => [cx + r * Math.cos(angleAt(i)), cy + r * Math.sin(angleAt(i))];

    const rings = [25, 50, 75, 100].map(pct => {
      const r = maxR * (pct / 100);
      const pts = Array.from({ length: n }, (_, i) => pt(i, r).map(v => v.toFixed(1)).join(",")).join(" ");
      return `<polygon points="${pts}" fill="none" stroke="${pct === 100 ? "#d4d4d8" : "#e4e4e7"}" stroke-width="1" />`;
    }).join("");

    const spokes = Array.from({ length: n }, (_, i) => {
      const [x, y] = pt(i, maxR);
      return `<line x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="#e4e4e7" stroke-width="1" />`;
    }).join("");

    const dataPts = parts.map((p, i) => pt(i, maxR * (Math.max(0, Math.min(100, Number(p.score))) / 100)));
    const polyStr = dataPts.map(d => d.map(v => v.toFixed(1)).join(",")).join(" ");

    const dotsAndLabels = parts.map((p, i) => {
      const [dx, dy] = dataPts[i];
      const [lx, ly] = pt(i, maxR + 22);
      const isWeak = weakSet.has(p.key);
      const dotColor = isWeak ? "#b91c1c" : "#18181b";
      const anchor = Math.abs(lx - cx) < 12 ? "middle" : (lx > cx ? "start" : "end");
      const label = shortLabels[i] || `P${i + 1}`;
      return `
        <circle cx="${dx.toFixed(1)}" cy="${dy.toFixed(1)}" r="3.2" fill="${dotColor}" stroke="#ffffff" stroke-width="1.2" />
        <text x="${lx.toFixed(1)}" y="${(ly - 1).toFixed(1)}" text-anchor="${anchor}" font-family="IBM Plex Sans KR, sans-serif" font-size="10.5" font-weight="500" fill="${isWeak ? "#b91c1c" : "#3f3f46"}">${label}</text>
        <text x="${lx.toFixed(1)}" y="${(ly + 11).toFixed(1)}" text-anchor="${anchor}" font-family="IBM Plex Mono, monospace" font-size="10" fill="${isWeak ? "#b91c1c" : "#71717a"}">${Number(p.score).toFixed(1)}</text>
      `;
    }).join("");

    return `
      <svg width="296" height="224" viewBox="0 0 296 224" aria-label="${escapeHtml(t("radar_aria"))}">
        ${rings}
        ${spokes}
        <polygon points="${polyStr}" fill="rgba(24, 24, 27, 0.08)" stroke="#18181b" stroke-width="1.5" />
        ${dotsAndLabels}
      </svg>
    `;
  }

  function fmtDelta(val, digits = 1, suffix = "") {
    const num = Number(val || 0);
    const sign = num > 0 ? "+" : "";
    const cls = num > 0 ? "delta-pos" : (num < 0 ? "delta-neg" : "delta-zero");
    return `<span class="${cls} num">${sign}${num.toFixed(digits)}${suffix}</span>`;
  }

  function renderVenueRankRow(vf, rank) {
    const pct = Math.round((vf.fit_prob || 0) * 100);
    const barColor = vf.is_selected
      ? (vf.fit_prob >= 0.45 ? "#18181b" : "#b91c1c")
      : (rank <= 3 ? "#52525b" : "#a1a1aa");
    const rowCls = [
      "venue-row",
      vf.is_selected ? "selected" : "clickable",
    ].join(" ");
    const actionLabel = vf.is_selected ? t("venue_selected") : t("venue_switch");
    const dataAttr = vf.is_selected ? "" : `data-switch-venue="${escapeHtml(vf.venue_key)}"`;
    return `
      <div class="${rowCls}" ${dataAttr} title="${escapeHtml(vf.venue_name)} (${pct}%)">
        <div class="venue-rank num">${rank}</div>
        <div class="venue-name-cell">${escapeHtml(vf.venue_name)}</div>
        <div class="bar-track"><div class="bar-fill" style="width:${pct}%; background:${barColor};"></div></div>
        <div class="venue-pct num">${pct}%</div>
        <div class="venue-action-text">${escapeHtml(actionLabel)}</div>
      </div>
    `;
  }

  function renderVenueRankList() {
    const listEl = document.getElementById("venueRankList");
    const toggleWrap = document.getElementById("venueToggleWrap");
    const fits = state.lastVenueFits || [];
    const total = fits.length;
    document.getElementById("venueRankHeading").textContent = isEn()
      ? `Venue Scope-Fit Ranking (${total})`
      : `학술지 적합도 비교 (${total}개)`;

    const TOP_N = 8;
    if (state.venueRankExpanded || total <= TOP_N) {
      listEl.innerHTML = fits.map((vf, idx) => renderVenueRankRow(vf, idx + 1)).join("");
    } else {
      let html = fits.slice(0, TOP_N).map((vf, idx) => renderVenueRankRow(vf, idx + 1)).join("");
      const selIdx = fits.findIndex(v => v.is_selected);
      if (selIdx >= TOP_N) {
        html += renderVenueRankRow(fits[selIdx], selIdx + 1);
      }
      listEl.innerHTML = html;
    }

    listEl.querySelectorAll("[data-switch-venue]").forEach(row => {
      row.addEventListener("click", () => runStage1(row.dataset.switchVenue));
    });

    if (total > TOP_N) {
      toggleWrap.classList.remove("hidden");
      const toggleText = state.venueRankExpanded
        ? (isEn() ? `Show Top ${TOP_N} Only` : `상위 ${TOP_N}개만 보기`)
        : (isEn() ? `Show ${total - TOP_N} More` : `나머지 ${total - TOP_N}개 더 보기`);
      toggleWrap.innerHTML = `
        <button type="button" class="btn-text" id="venueRankExpandBtn">
          ${escapeHtml(toggleText)}
        </button>
      `;
      document.getElementById("venueRankExpandBtn").addEventListener("click", () => {
        state.venueRankExpanded = !state.venueRankExpanded;
        renderVenueRankList();
      });
    } else {
      toggleWrap.classList.add("hidden");
    }
  }

  const TABLE_ISSUE_LABELS = {
    ko: {
      bold_mismatch: "Bold 최적값 불일치",
      underline_mismatch: "Underline 2위 불일치",
      missing_dispersion: "분산/±std 누락",
      impossible_significance: "불가능한 통계 유의성",
      text_table_mismatch: "본문-표 수치 불일치",
    },
    en: {
      bold_mismatch: "Bold Mismatch",
      underline_mismatch: "Underline Mismatch",
      missing_dispersion: "Missing Dispersion",
      impossible_significance: "Impossible Significance",
      text_table_mismatch: "Text-Table Mismatch",
    },
  };

  const COMPLIANCE_ISSUE_LABELS = {
    ko: {
      pdf_metadata_leak: "PDF 메타데이터 노출",
      non_anonymous_url: "비익명 외부 링크",
      author_block_leak: "저자·소속 블록 노출",
      acknowledgment_or_grant_leak: "사사·연구비 노출",
      self_citation_phrasing: "1인칭 자기인용 표현",
      undefined_citation_key: "미정의 인용 키",
      uncited_bib_entry: "미인용 참고문헌",
      broken_latex_ref: "깨진 LaTeX 참조",
      duplicate_latex_label: "중복 LaTeX 라벨",
      duplicate_bib_entry: "중복 참고문헌",
    },
    en: {
      pdf_metadata_leak: "PDF Metadata Leak",
      non_anonymous_url: "Non-Anonymous URL",
      author_block_leak: "Author Block Leak",
      acknowledgment_or_grant_leak: "Acknowledgment / Grant Leak",
      self_citation_phrasing: "Self-Citation Phrasing",
      undefined_citation_key: "Undefined Citation Key",
      uncited_bib_entry: "Uncited Bib Entry",
      broken_latex_ref: "Broken LaTeX Ref",
      duplicate_latex_label: "Duplicate LaTeX Label",
      duplicate_bib_entry: "Duplicate Bib Entry",
    },
  };

  function renderBibUpgradeDiff(payload) {
    const box = el.bibUpgradeDiffBox;
    if (!box) return;
    if (!payload) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    const diffs = payload.diffs || [];
    box.classList.remove("hidden");
    if (!diffs.length) {
      box.innerHTML = `
        <div class="bib-upgrade-head">
          <span class="mono-muted">${escapeHtml(t("no_bib_upgrades"))}</span>
          <button type="button" class="btn-text" id="closeBibDiffBtn">${escapeHtml(t("btn_close"))}</button>
        </div>
      `;
      document.getElementById("closeBibDiffBtn").addEventListener("click", () => {
        state.lastBibUpgrade = null;
        box.classList.add("hidden");
      });
      return;
    }

    const headTitle = isEn()
      ? `Upgraded ${diffs.length} Preprint BibTeX Entr${diffs.length === 1 ? "y" : "ies"}`
      : `프리프린트 BibTeX ${diffs.length}건 출판본 업그레이드 완료`;

    box.innerHTML = `
      <div class="bib-upgrade-head">
        <strong>${escapeHtml(headTitle)}</strong>
        <div class="row-inline">
          <button type="button" class="btn-outline btn-xs" id="copyUpgradedBibBtn">${escapeHtml(t("btn_copy_bib"))}</button>
          <button type="button" class="btn-primary btn-xs" id="downloadUpgradedBibBtn">${escapeHtml(t("btn_download_bib"))}</button>
          <button type="button" class="btn-text" id="closeBibDiffBtn">${escapeHtml(t("btn_close"))}</button>
        </div>
      </div>
      <div class="bib-diff-list">
        ${diffs.map(d => `
          <div class="bib-diff-card">
            <div class="bib-diff-head num">
              <code>${escapeHtml(d.key)}</code>
              <span class="mono-muted">@${escapeHtml(d.old_entry_type)} → @${escapeHtml(d.new_entry_type)} · ${escapeHtml(d.published_venue)} (${escapeHtml(d.published_year ?? "?")}) · <code>${escapeHtml(d.published_doi)}</code></span>
            </div>
            <div class="bib-diff-grid">
              <pre class="bib-diff-pre bib-diff-before">${escapeHtml(d.before_bib)}</pre>
              <pre class="bib-diff-pre bib-diff-after">${escapeHtml(d.after_bib)}</pre>
            </div>
          </div>
        `).join("")}
      </div>
    `;

    document.getElementById("closeBibDiffBtn").addEventListener("click", () => {
      state.lastBibUpgrade = null;
      box.classList.add("hidden");
    });
    document.getElementById("copyUpgradedBibBtn").addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      try {
        await navigator.clipboard.writeText(payload.upgraded_bibtex || "");
        btn.textContent = t("bib_copied");
        setTimeout(() => { btn.textContent = t("btn_copy_bib"); }, 1500);
      } catch (_err) {
        // Clipboard unavailable
      }
    });
    document.getElementById("downloadUpgradedBibBtn").addEventListener("click", () => {
      const blob = new Blob([payload.upgraded_bibtex || ""], { type: "application/x-bibtex;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "upgraded_refs.bib";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    });
  }

  async function handleUpgradeBibtex() {
    const btn = el.upgradeBibBtn;
    const box = el.bibUpgradeDiffBox;
    if (!btn || !box) return;
    btn.disabled = true;
    box.classList.remove("hidden");
    box.innerHTML = `<div class="status-line"><span class="spinner"></span>${escapeHtml(t("loading_upgrade_bib"))}</div>`;
    try {
      const res = await fetch("api/upgrade_bibtex", {
        method: "POST",
        headers: sessionHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({}),
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || t("err_upgrade_bib"));
      state.lastBibUpgrade = data;
      renderBibUpgradeDiff(data);
    } catch (err) {
      state.lastBibUpgrade = null;
      box.innerHTML = `<div style="color:var(--err); font-size:12px;">${escapeHtml(t("err_prefix"))}: ${escapeHtml(err.message)}</div>`;
    } finally {
      btn.disabled = false;
    }
  }

  function renderTableAudit(ta) {
    if (!el.tableAuditBox) return;
    const audit = ta || {
      source_type: "pdf",
      format_limited: false,
      tables_parsed: 0,
      tables_audited: 0,
      issue_count: 0,
      bold_mismatch_count: 0,
      underline_mismatch_count: 0,
      missing_dispersion_count: 0,
      impossible_significance_count: 0,
      text_table_mismatch_count: 0,
      tables: [],
      issues: [],
      warnings: [],
      warnings_en: [],
    };

    const issues = audit.issues || [];
    const errCnt = issues.filter(it => it.severity === "error").length;
    const warnCnt = issues.filter(it => it.severity !== "error").length;

    el.tableAuditBadges.innerHTML = `
      <span class="cite-cnt-muted">${isEn() ? "Parsed" : "파싱 표"} ${audit.tables_parsed}</span>
      <span class="cite-cnt-muted">${isEn() ? "Audited" : "감사"} ${audit.tables_audited}</span>
      <span class="${errCnt > 0 ? "cite-cnt-err" : "cite-cnt-ok"}">${isEn() ? "Errors" : "오류"} ${errCnt}</span>
      <span class="${warnCnt > 0 ? "cite-cnt-warn" : "cite-cnt-muted"}">${isEn() ? "Warnings" : "경고"} ${warnCnt}</span>
    `;

    if (audit.format_limited) {
      el.tableAuditNote.classList.remove("hidden");
      el.tableAuditNote.textContent = isEn()
        ? "PDF/arXiv scope note: table styling/structure checks require LaTeX (.tex) or Markdown (.md); plain-text impossible significance checks were executed."
        : "PDF/arXiv 범위 안내: 표 스타일·구조 검사는 LaTeX(.tex) 또는 Markdown(.md) 원고에서 수행되며, 현재 원고에는 본문 기반 불가능 통계 유의성 검사만 적용되었습니다.";
    } else {
      el.tableAuditNote.classList.add("hidden");
      el.tableAuditNote.textContent = "";
    }

    const warnList = isEn() ? (audit.warnings_en || []) : (audit.warnings || []);
    if (warnList.length) {
      el.tableAuditWarnings.classList.remove("hidden");
      el.tableAuditWarnings.innerHTML = warnList.map(w => `<div>${escapeHtml(w)}</div>`).join("");
    } else {
      el.tableAuditWarnings.classList.add("hidden");
      el.tableAuditWarnings.innerHTML = "";
    }

    if (!issues.length) {
      const emptyMsg = isEn()
        ? (audit.tables_parsed > 0
            ? `No table or statistical consistency issues detected across ${audit.tables_parsed} parsed table(s).`
            : "No table or statistical consistency issues detected.")
        : (audit.tables_parsed > 0
            ? `파싱된 ${audit.tables_parsed}개 표와 본문에서 통계·표 일관성 이슈가 탐지되지 않았습니다.`
            : "탐지된 표·통계 일관성 이슈가 없습니다.");
      el.tableAuditWrap.innerHTML = `<div style="padding:12px; font-size:12px; color:var(--muted);">${escapeHtml(emptyMsg)}</div>`;
      return;
    }

    const typeLabels = isEn() ? TABLE_ISSUE_LABELS.en : TABLE_ISSUE_LABELS.ko;
    el.tableAuditWrap.innerHTML = `
      <table>
        <thead>
          <tr>
            <th>${escapeHtml(t("th_tbl_id"))}</th>
            <th>${escapeHtml(t("th_tbl_sev"))}</th>
            <th>${escapeHtml(t("th_tbl_type"))}</th>
            <th>${escapeHtml(t("th_tbl_loc"))}</th>
            <th>${escapeHtml(t("th_tbl_detail"))}</th>
          </tr>
        </thead>
        <tbody>
          ${issues.map(iss => {
            const isErr = iss.severity === "error";
            const rowCls = isErr ? "tbl-row-err" : "tbl-row-warn";
            const sevText = isErr ? (isEn() ? "Error" : "오류") : (isEn() ? "Warning" : "경고");
            const locParts = [iss.column, iss.row].filter(Boolean);
            const locText = locParts.length ? locParts.join(" / ") : "-";
            const detailText = isEn() ? (iss.detail_en || iss.detail_ko) : (iss.detail_ko || iss.detail_en);
            return `
              <tr class="${rowCls}">
                <td class="num"><code>${escapeHtml(iss.table_id || "-")}</code></td>
                <td><span class="sev-label ${escapeHtml(iss.severity)}">${escapeHtml(sevText)}</span></td>
                <td>${escapeHtml(typeLabels[iss.issue_type] || iss.issue_type)}</td>
                <td style="font-size:12px; color:var(--ink-secondary);">${escapeHtml(locText)}</td>
                <td style="font-size:12px; color:var(--ink-secondary);">${escapeHtml(detailText)}</td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
    `;
  }

  function renderComplianceAudit(comp) {
    if (!el.complianceAuditBox) return;
    const audit = comp || {
      double_blind_checked: true,
      issue_count: 0,
      anonymity_issue_count: 0,
      crossref_issue_count: 0,
      issues: [],
      warnings: [],
      warnings_en: [],
    };
    const issues = audit.issues || [];
    const errCnt = issues.filter(it => it.severity === "error").length;
    const warnCnt = issues.filter(it => it.severity !== "error").length;
    const modeTag = audit.double_blind_checked
      ? (isEn() ? "Double-Blind ON" : "더블 블라인드 ON")
      : (isEn() ? "Single-Blind" : "싱글 블라인드");

    el.complianceAuditBadges.innerHTML = `
      <span class="cite-cnt-muted">${escapeHtml(modeTag)}</span>
      <span class="${audit.anonymity_issue_count > 0 ? "cite-cnt-err" : "cite-cnt-ok"}">${isEn() ? "Anonymity" : "익명성"} ${audit.anonymity_issue_count}</span>
      <span class="${audit.crossref_issue_count > 0 ? "cite-cnt-warn" : "cite-cnt-ok"}">${isEn() ? "Cross-Ref" : "교차참조"} ${audit.crossref_issue_count}</span>
      <span class="${errCnt > 0 ? "cite-cnt-err" : "cite-cnt-muted"}">${isEn() ? "Errors" : "오류"} ${errCnt}</span>
      <span class="${warnCnt > 0 ? "cite-cnt-warn" : "cite-cnt-muted"}">${isEn() ? "Warnings" : "경고"} ${warnCnt}</span>
    `;

    const warnList = isEn() ? (audit.warnings_en || []) : (audit.warnings || []);
    if (warnList.length) {
      el.complianceAuditWarnings.classList.remove("hidden");
      el.complianceAuditWarnings.innerHTML = warnList.map(w => `<div>${escapeHtml(w)}</div>`).join("");
    } else {
      el.complianceAuditWarnings.classList.add("hidden");
      el.complianceAuditWarnings.innerHTML = "";
    }

    if (!issues.length) {
      const emptyMsg = isEn()
        ? "No double-blind anonymity or cross-reference integrity issues detected."
        : "탐지된 더블 블라인드 익명성 위반 또는 교차참조 무결성 이슈가 없습니다.";
      el.complianceAuditWrap.innerHTML = `<div style="padding:12px; font-size:12px; color:var(--muted);">${escapeHtml(emptyMsg)}</div>`;
      return;
    }

    const typeLabels = isEn() ? COMPLIANCE_ISSUE_LABELS.en : COMPLIANCE_ISSUE_LABELS.ko;
    el.complianceAuditWrap.innerHTML = `
      <table>
        <thead>
          <tr>
            <th>${escapeHtml(t("th_comp_cat"))}</th>
            <th>${escapeHtml(t("th_comp_sev"))}</th>
            <th>${escapeHtml(t("th_comp_type"))}</th>
            <th>${escapeHtml(t("th_comp_target"))}</th>
            <th>${escapeHtml(t("th_comp_detail"))}</th>
          </tr>
        </thead>
        <tbody>
          ${issues.map(iss => {
            const isErr = iss.severity === "error";
            const rowCls = isErr ? "tbl-row-err" : "tbl-row-warn";
            const catText = iss.category === "anonymity"
              ? (isEn() ? "Anonymity" : "익명성")
              : (isEn() ? "Cross-Ref" : "교차참조");
            const sevText = isErr ? (isEn() ? "Error" : "오류") : (isEn() ? "Warning" : "경고");
            const detailText = isEn() ? (iss.detail_en || iss.detail_ko) : (iss.detail_ko || iss.detail_en);
            return `
              <tr class="${rowCls}">
                <td>${escapeHtml(catText)}</td>
                <td><span class="sev-label ${escapeHtml(iss.severity)}">${escapeHtml(sevText)}</span></td>
                <td>${escapeHtml(typeLabels[iss.issue_type] || iss.issue_type)}</td>
                <td class="num"><code>${escapeHtml((iss.target || "-").slice(0, 64))}</code></td>
                <td style="font-size:12px; color:var(--ink-secondary);">${escapeHtml(detailText)}</td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
    `;
  }

  function renderCitationAudit(ca) {
    const badgesEl = document.getElementById("citationBadges");
    const warnEl = document.getElementById("citationWarnings");
    const wrapEl = document.getElementById("citationTableWrap");

    const audit = ca || {
      total_extracted: 0,
      total_checked: 0,
      verified_count: 0,
      retracted_count: 0,
      metadata_mismatch_count: 0,
      unverified_count: 0,
      upgradable_count: 0,
      items: [],
      warnings: [],
      warnings_en: [],
    };
    const upgCount = Number(audit.upgradable_count || 0);

    badgesEl.innerHTML = `
      <span class="cite-cnt-ok">Verified ${audit.verified_count}</span>
      <span class="${audit.retracted_count > 0 ? "cite-cnt-err" : "cite-cnt-muted"}">Retracted ${audit.retracted_count}</span>
      <span class="${audit.metadata_mismatch_count > 0 ? "cite-cnt-warn" : "cite-cnt-muted"}">Mismatch ${audit.metadata_mismatch_count}</span>
      <span class="cite-cnt-muted">Unverified ${audit.unverified_count}</span>
      <span class="${upgCount > 0 ? "cite-cnt-info" : "cite-cnt-muted"}">Upgradable ${upgCount}</span>
    `;

    if (el.upgradeBibBtn) {
      const canUpgradeBib = Boolean(
        upgCount > 0 && state.loadedManuscript && state.loadedManuscript.has_bibtex
      );
      el.upgradeBibBtn.classList.toggle("hidden", !canUpgradeBib);
    }

    const citeWarnings = isEn() ? (audit.warnings_en || []) : (audit.warnings || []);
    if (citeWarnings.length) {
      warnEl.classList.remove("hidden");
      warnEl.innerHTML = citeWarnings.map(w => `<div>${escapeHtml(w)}</div>`).join("");
    } else {
      warnEl.classList.add("hidden");
      warnEl.innerHTML = "";
    }

    const items = audit.items || [];
    if (!items.length) {
      const emptyMsg = isEn()
        ? `No references extracted or citation audit disabled (extracted ${audit.total_extracted}).`
        : `추출된 참고문헌이 없거나 인용 감사가 비활성화되었습니다 (추출 ${audit.total_extracted}건).`;
      wrapEl.innerHTML = `<div style="padding:12px; font-size:12px; color:var(--muted);">${escapeHtml(emptyMsg)}</div>`;
      return;
    }

    const priority = { retracted: 0, metadata_mismatch: 1, unverified: 2, verified: 3 };
    const sorted = [...items].sort((a, b) => (priority[a.status] ?? 9) - (priority[b.status] ?? 9));

    wrapEl.innerHTML = `
      <table>
        <thead>
          <tr>
            <th>Key</th>
            <th>${escapeHtml(t("th_cite_status"))}</th>
            <th>${escapeHtml(t("th_cite_work"))}</th>
            <th>${escapeHtml(t("th_cite_match"))}</th>
            <th>${escapeHtml(t("th_cite_reason"))}</th>
          </tr>
        </thead>
        <tbody>
          ${sorted.map(item => {
            const rowCls = item.status === "retracted"
              ? "cite-row-retracted"
              : (item.status === "metadata_mismatch" ? "cite-row-mismatch" : "");
            const citedTitle = item.entry.title || (item.entry.raw_text || "").slice(0, 72) || "-";
            const citedYear = item.entry.year ?? "?";
            const matchedInfo = (item.matched_title || item.matched_doi)
              ? `${escapeHtml((item.matched_title || "-").slice(0, 62))} (${escapeHtml(item.matched_source || "-")}, ${escapeHtml(item.matched_year ?? "?")}${item.matched_doi ? `, <code>${escapeHtml(item.matched_doi)}</code>` : ""})`
              : "-";
            const up = item.published_upgrade;
            const upHtml = up
              ? `<div class="cite-upgrade-note">↑ ${escapeHtml(up.published_venue || "-")} (${escapeHtml(up.published_year ?? "?")}) · <code>${escapeHtml(up.published_doi)}</code></div>`
              : "";
            return `
              <tr class="${rowCls}">
                <td class="num"><code>${escapeHtml(item.entry.key || "-")}</code></td>
                <td><span class="status-label ${escapeHtml(item.status)}">${escapeHtml(CITE_STATUS_LABELS[item.status] || item.status)}</span></td>
                <td>${escapeHtml(citedTitle.slice(0, 78))} <span class="mono-muted">(${escapeHtml(citedYear)})</span></td>
                <td>${matchedInfo}</td>
                <td style="font-size:12px; color:var(--muted);">${escapeHtml(item.reason || "")}${upHtml}</td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
    `;
  }

  function buildScopeMessageEn(report) {
    const domain = formatDomainLabel(report.detected_domain_code, report.detected_domain_label);
    const fits = report.all_venue_fits || [];
    const scopePct = Math.round((report.venue_scope_fit_prob || 0) * 100);
    if (report.scope_mismatch) {
      const top3 = fits.filter(v => !v.is_selected).slice(0, 3)
        .map(v => `${v.venue_name} (${Math.round((v.fit_prob || 0) * 100)}%)`)
        .join(" · ");
      return `Detected domain '${domain}' diverges from '${report.venue_name}' (${scopePct}% fit). Top matches across ${fits.length} venues: ${top3 || report.suggested_venue}.`;
    }
    const topV = fits[0];
    const topStr = topV
      ? ` Top match across ${fits.length} venues: '${topV.venue_name}' (${Math.round((topV.fit_prob || 0) * 100)}%).`
      : "";
    return `Detected domain '${domain}' fits '${report.venue_name}' (${scopePct}% fit).${topStr}`;
  }

  function renderStage1(report, mermaidText, opts = {}) {
    state.lastStage1Report = report;
    state.lastMermaidText = mermaidText || report.mermaid_graph || "";

    el.stage1ResultSection.classList.remove("hidden");
    el.stage2Section.classList.remove("hidden");
    el.headerExportBtn.disabled = false;
    if (!opts.preserveStage2) {
      el.deepOutput.classList.add("hidden");
    }

    const h = report.harness_report || {};
    const ca = h.citation_audit || {};
    const ld = report.loop_delta || {};
    const elapsed = Number(report.stage1_elapsed_sec || 0).toFixed(2);
    const loopHit = Boolean(report.loop_triggered);
    const relCount = (report.related_papers || []).length;

    document.getElementById("stage1Badge").textContent = isEn()
      ? `${report.provider} / ${report.stage1_model} · ${report.question_count} Qs · ${elapsed}s`
      : `${report.provider} / ${report.stage1_model} · ${report.question_count}문항 · ${elapsed}s`;

    // Executive Summary Header
    const banner = document.getElementById("verdictBanner");
    const domainDisplay = formatDomainLabel(report.detected_domain_code, report.detected_domain_label);
    const scopeDisplay = isEn() ? buildScopeMessageEn(report) : report.scope_message;
    banner.innerHTML = `
      <div class="verdict-meta">${escapeHtml(report.venue_name)} · ${isEn() ? "Domain" : "감지 분야"} ${escapeHtml(domainDisplay)}</div>
      <div class="verdict-title">${escapeHtml(h.extracted_title)}</div>
      <div class="verdict-scope ${report.scope_mismatch ? "mismatch" : ""}">${escapeHtml(scopeDisplay)}</div>
    `;

    // Score Readout
    const scoreVal = Number(report.overall_score || 0).toFixed(1);
    const verdictCls = report.scope_mismatch ? "err" : (report.binary_pass ? "ok" : "warn");
    const verdictDisplay = isEn()
      ? (report.verdict || VERDICT_EN_BY_IDX[report.verdict_idx] || "Major Revision")
      : (report.verdict_label_ko || report.verdict);
    document.getElementById("scoreGaugeWrap").innerHTML = `
      <div class="score-main num">${scoreVal} <span class="score-denom">/ 100</span></div>
      <div class="score-verdict ${verdictCls}">${escapeHtml(verdictDisplay)}</div>
    `;

    // 1-Line Trace Breadcrumb
    const steps = isEn()
      ? [
          `Harness (${fmtInt(h.body_word_count)} body words, ${ca.total_checked || 0} refs)`,
          `Pass 1 (${Number(ld.pass1_score_100 ?? report.overall_score).toFixed(1)})`,
        ]
      : [
          `하네스 (본문 ${fmtInt(h.body_word_count)}단어, 인용 ${ca.total_checked || 0}건)`,
          `1차 평가 (${Number(ld.pass1_score_100 ?? report.overall_score).toFixed(1)}점)`,
        ];
    if (loopHit) {
      if (isEn()) {
        steps.push(`OpenAlex (+${relCount} works)`);
        steps.push(`Pass 2 (${ld.score_100_delta >= 0 ? "+" : ""}${Number(ld.score_100_delta).toFixed(1)})`);
      } else {
        steps.push(`OpenAlex 보강 (+${relCount}편)`);
        steps.push(`2차 재보정 (${ld.score_100_delta >= 0 ? "+" : ""}${Number(ld.score_100_delta).toFixed(1)}점)`);
      }
    }
    steps.push(isEn() ? `Done (${elapsed}s)` : `완료 (${elapsed}s)`);
    document.getElementById("pipelineBar").innerHTML = steps
      .map(s => `<span class="trace-step-active">${escapeHtml(s)}</span>`)
      .join('<span class="meta-sep">→</span>');

    // Loop Delta Line
    const deltaEl = document.getElementById("deltaStrip");
    if (ld.has_delta) {
      deltaEl.classList.remove("hidden");
      deltaEl.innerHTML = isEn()
        ? `Recalibration Delta · Score ${Number(ld.pass1_score_100).toFixed(1)}→${Number(ld.pass2_score_100).toFixed(1)} (${fmtDelta(ld.score_100_delta, 1)}) · ` +
          `Min Conf ${Number(ld.pass1_min_conf).toFixed(2)}→${Number(ld.pass2_min_conf).toFixed(2)} (${fmtDelta(ld.min_conf_delta, 3)}) · ` +
          `Novelty ${Number(ld.pass1_novelty_100).toFixed(1)}→${Number(ld.pass2_novelty_100).toFixed(1)} (${fmtDelta(ld.novelty_100_delta, 1)})`
        : `보정 변화량 · 종합 ${Number(ld.pass1_score_100).toFixed(1)}→${Number(ld.pass2_score_100).toFixed(1)} (${fmtDelta(ld.score_100_delta, 1)}) · ` +
          `최저 신뢰도 ${Number(ld.pass1_min_conf).toFixed(2)}→${Number(ld.pass2_min_conf).toFixed(2)} (${fmtDelta(ld.min_conf_delta, 3)}) · ` +
          `차별성 ${Number(ld.pass1_novelty_100).toFixed(1)}→${Number(ld.pass2_novelty_100).toFixed(1)} (${fmtDelta(ld.novelty_100_delta, 1)})`;
    } else {
      deltaEl.classList.add("hidden");
    }

    // 5-Column Stat Strip
    const binCls = report.binary_pass ? "v-ok" : "v-err";
    const deskPct = Math.round((report.desk_pass_prob || 0) * 100);
    const scopePct = Math.round((report.venue_scope_fit_prob || 0) * 100);
    const binLabel = isEn()
      ? (report.binary_pass ? "Pass (Review)" : "Desk Reject")
      : report.binary_pass_label;
    document.getElementById("metricStrip").innerHTML = isEn()
      ? `
        <div class="stat-cell"><div class="stat-k">Desk Decision</div><div class="stat-v ${binCls}">${escapeHtml(binLabel)}</div></div>
        <div class="stat-cell"><div class="stat-k">Composite Verdict</div><div class="stat-v">${escapeHtml(verdictDisplay)}</div></div>
        <div class="stat-cell"><div class="stat-k">Scope / Desk Prob</div><div class="stat-v num">${scopePct}% / ${deskPct}%</div></div>
        <div class="stat-cell"><div class="stat-k">Conf / Disagreement</div><div class="stat-v num">${Number(report.confidence || 0).toFixed(2)} / ${Number(report.reviewer_disagreement_std || 0).toFixed(3)}</div></div>
        <div class="stat-cell"><div class="stat-k">Passes / Elapsed</div><div class="stat-v num">${report.passes_run} / ${elapsed}s</div></div>
      `
      : `
        <div class="stat-cell"><div class="stat-k">1차 합·불</div><div class="stat-v ${binCls}">${escapeHtml(binLabel)}</div></div>
        <div class="stat-cell"><div class="stat-k">종합 판정</div><div class="stat-v">${escapeHtml(verdictDisplay)}</div></div>
        <div class="stat-cell"><div class="stat-k">스코프 / 데스크</div><div class="stat-v num">${scopePct}% / ${deskPct}%</div></div>
        <div class="stat-cell"><div class="stat-k">신뢰도 / 이견 std</div><div class="stat-v num">${Number(report.confidence || 0).toFixed(2)} / ${Number(report.reviewer_disagreement_std || 0).toFixed(3)}</div></div>
        <div class="stat-cell"><div class="stat-k">패스 / 소요 시간</div><div class="stat-v num">${report.passes_run}회 / ${elapsed}s</div></div>
      `;

    // Harness Key-Value Row
    const [minW, maxW] = h.recommended_word_range || [0, 0];
    const wcStatus = h.word_count_status || "적정 범위";
    const wcStatusLabel = formatWordStatus(wcStatus);
    const extUrls = h.external_urls || [];
    const extStatusMap = h.external_url_status || {};
    const extVals = Object.values(extStatusMap);
    const okUrls = extVals.filter(v => String(v).includes("정상") || String(v).includes("200")).length;
    const orphanLabels = h.unreferenced_labels || [];
    const harnessParts = isEn()
      ? [
          `<span class="h-item ${h.abstract_exceeded ? "warn" : "ok"} num">Abstract ${fmtInt(h.abstract_word_count)} / ${fmtInt(h.abstract_max_words)} words</span>`,
          `<span class="h-item ${wcStatus === "적정 범위" ? "ok" : "warn"} num">Body ${fmtInt(h.body_word_count)} words (Rec. ${fmtInt(minW)}–${fmtInt(maxW)}, ${escapeHtml(wcStatusLabel)})</span>`,
          `<span class="h-item num">Total ${fmtInt(h.total_word_count)} words · ${h.page_count} pp · ${h.file_size_mb} MB</span>`,
        ]
      : [
          `<span class="h-item ${h.abstract_exceeded ? "warn" : "ok"} num">초록 ${fmtInt(h.abstract_word_count)} / ${fmtInt(h.abstract_max_words)}단어</span>`,
          `<span class="h-item ${wcStatus === "적정 범위" ? "ok" : "warn"} num">본문 ${fmtInt(h.body_word_count)}단어 (권장 ${fmtInt(minW)}~${fmtInt(maxW)}, ${escapeHtml(wcStatusLabel)})</span>`,
          `<span class="h-item num">전체 ${fmtInt(h.total_word_count)}단어 · ${h.page_count}쪽 · ${h.file_size_mb} MB</span>`,
        ];
    if (orphanLabels.length) {
      harnessParts.push(
        isEn()
          ? `<span class="h-item err">${orphanLabels.length} unreferenced LaTeX label(s) (${escapeHtml(orphanLabels.join(", "))})</span>`
          : `<span class="h-item err">미참조 LaTeX 라벨 ${orphanLabels.length}건 (${escapeHtml(orphanLabels.join(", "))})</span>`
      );
    } else if (h.source_type === "latex") {
      harnessParts.push(
        isEn()
          ? '<span class="h-item ok">All LaTeX float labels referenced</span>'
          : '<span class="h-item ok">LaTeX 라벨 참조 정상</span>'
      );
    }
    if (extUrls.length) {
      harnessParts.push(
        isEn()
          ? `<span class="h-item ${extVals.length && okUrls === extVals.length ? "ok" : "warn"} num">External URLs ${okUrls}/${extVals.length || extUrls.length} OK</span>`
          : `<span class="h-item ${extVals.length && okUrls === extVals.length ? "ok" : "warn"} num">외부 링크 ${okUrls}/${extVals.length || extUrls.length} 정상</span>`
      );
    } else {
      harnessParts.push(
        isEn()
          ? '<span class="h-item">No external URLs</span>'
          : '<span class="h-item">외부 링크 없음</span>'
      );
    }
    document.getElementById("harnessBar").innerHTML = `<div class="harness-items">${harnessParts.join("")}</div>`;

    // Section Word Distribution Row
    const secRow = document.getElementById("sectionWordsRow");
    const secBox = document.getElementById("sectionWordsBox");
    const secEntries = Object.entries(h.section_word_counts || {}).filter(([, v]) => Number(v) > 0);
    if (secEntries.length) {
      const secTotal = secEntries.reduce((acc, [, v]) => acc + Number(v), 0) || 1;
      secRow.classList.remove("hidden");
      const unitWord = isEn() ? " words" : "단어";
      secBox.innerHTML = `
        <div class="sec-dist-bar">
          ${secEntries.map(([name, cnt]) => {
            const pct = (Number(cnt) / secTotal) * 100;
            return `<div style="width:${pct.toFixed(1)}%; background:${SECTION_SHADES[name] || "#71717a"};" title="${escapeHtml(name)}: ${fmtInt(cnt)}${unitWord}"></div>`;
          }).join("")}
        </div>
        <div class="sec-inline-list num">
          ${secEntries.map(([name, cnt]) => {
            const pct = Math.round((Number(cnt) / secTotal) * 100);
            return `<span><strong>${escapeHtml(name)}</strong> ${fmtInt(cnt)} (${pct}%)</span>`;
          }).join("")}
        </div>
      `;
    } else {
      secRow.classList.add("hidden");
    }

    // arXiv Recommendations Row
    const arxivRow = document.getElementById("arxivRecRow");
    const arxivBox = document.getElementById("arxivRecBox");
    const arxTop3 = (report.arxiv_recommendations || []).slice(0, 3);
    if (report.arxiv_primary && report.arxiv_primary.code) {
      const ap = report.arxiv_primary;
      const others = arxTop3.filter(r => r.code !== ap.code).slice(0, 2);
      const arxName = rec => (isEn() ? (rec.name || rec.label_ko) : (rec.label_ko || rec.name));
      arxivRow.classList.remove("hidden");
      arxivBox.innerHTML = `
        <div class="arxiv-inline num">
          <span class="arxiv-primary-item">Primary ${escapeHtml(ap.code)} (${Math.round((ap.prob || 0) * 100)}%) ${escapeHtml(arxName(ap))}</span>
          ${others.map(c => `<span>Cross-list ${escapeHtml(c.code)} (${Math.round((c.prob || 0) * 100)}%) ${escapeHtml(arxName(c))}</span>`).join("")}
        </div>
      `;
    } else {
      arxivRow.classList.add("hidden");
    }

    // Citation & Retraction Audit + Table & Statistical Consistency Audit
    renderCitationAudit(ca);
    if (!opts.preserveStage2) {
      state.lastBibUpgrade = null;
      renderBibUpgradeDiff(null);
    } else if (state.lastBibUpgrade) {
      renderBibUpgradeDiff(state.lastBibUpgrade);
    }
    renderTableAudit(h.table_audit);
    renderComplianceAudit(h.compliance_audit);

    // 4-Reviewer Panel
    const profileDisplay = formatProfileLabel(report.persona_profile, report.persona_profile_label);
    document.getElementById("reviewerPanelBadge").textContent = `${report.venue_name} · ${profileDisplay}`;
    document.getElementById("reviewerCards").innerHTML = (report.reviewer_scores || []).map(r => {
      const p = r.probabilities || {};
      const p0 = Math.round((p["0"] || 0) * 100);
      const p1 = Math.round((p["1"] || 0) * 100);
      const p2 = Math.round((p["2"] || 0) * 100);
      const p3 = Math.round((p["3"] || 0) * 100);
      const pctScore = Math.max(0, Math.min(100, Number(r.score) || 0));
      const revVerdict = isEn()
        ? (VERDICT_EN_BY_IDX[r.top_verdict_idx] || r.top_verdict_label)
        : r.top_verdict_label;
      const revHeading = isEn() ? r.role : r.name;
      const revSubrole = isEn() ? r.id : r.role;
      return `
        <div class="rev-col">
          <div>
            <div class="rev-role">${escapeHtml(revSubrole)}</div>
            <div class="rev-name">${escapeHtml(revHeading)}</div>
            ${isEn() ? "" : `<div class="rev-focus">${escapeHtml(r.focus || "")}</div>`}
          </div>
          <div>
            <div class="rev-score-row">
              <span class="rev-score-big num">${pctScore.toFixed(1)}</span>
              <span class="mono-muted">conf ${Number(r.confidence).toFixed(2)}</span>
            </div>
            <div class="rev-verdict">${escapeHtml(revVerdict)}</div>
            <div class="mini-bar-track" style="margin-top:8px;">
              <div class="mini-bar-fill" style="width:${pctScore.toFixed(1)}%;"></div>
            </div>
            <div class="rev-probs num">
              <span>R ${p0}%</span>
              <span>Mj ${p1}%</span>
              <span>Mn ${p2}%</span>
              <span>A ${p3}%</span>
            </div>
          </div>
        </div>
      `;
    }).join("");

    // 5-Part Breakdown Table
    const weakSet = new Set((report.weakest_parts || []).map(w => w.key));
    const partsTbody = document.getElementById("partsTbody");
    partsTbody.innerHTML = (report.part_scores || []).map(p => {
      const isWeak = weakSet.has(p.key);
      return `
        <tr>
          <td><strong>${escapeHtml(formatPartLabel(p.key, p.label))}</strong></td>
          <td class="num">${Number(p.score).toFixed(1)}</td>
          <td class="num">${Number(p.raw_score_0_3).toFixed(2)} / 3.0</td>
          <td class="num">${Number(p.confidence).toFixed(2)}</td>
          <td><span class="status-label ${isWeak ? "retracted" : "verified"}">${escapeHtml(isWeak ? t("part_weak") : t("part_solid"))}</span></td>
          <td style="text-align:right;"><button class="btn-outline btn-xs" type="button" data-drill-part="${escapeHtml(p.key)}">${escapeHtml(t("btn_deep_review"))}</button></td>
        </tr>
      `;
    }).join("");
    partsTbody.querySelectorAll("[data-drill-part]").forEach(btn => {
      btn.addEventListener("click", () => {
        el.focusSelect.value = btn.dataset.drillPart;
        el.stage2Section.scrollIntoView({ behavior: "smooth", block: "start" });
        runStage2(btn.dataset.drillPart);
      });
    });

    // Venue Fit Ranking
    state.lastVenueFits = report.all_venue_fits || [];
    if (!opts.preserveStage2) {
      state.venueRankExpanded = false;
    }
    renderVenueRankList();

    // Verdict Probabilities & Radar
    const vp = report.avg_verdict_probs || {};
    const barSpecs = isEn()
      ? [
          ["Accept", vp["3"] || 0, "#18181b"],
          ["Minor Revision", vp["2"] || 0, "#52525b"],
          ["Major Revision", vp["1"] || 0, "#71717a"],
          ["Reject", vp["0"] || 0, "#a1a1aa"],
        ]
      : [
          ["게재 (Accept)", vp["3"] || 0, "#18181b"],
          ["수정 후 게재 (Minor)", vp["2"] || 0, "#52525b"],
          ["수정 후 재심 (Major)", vp["1"] || 0, "#71717a"],
          ["불합격 (Reject)", vp["0"] || 0, "#a1a1aa"],
        ];
    document.getElementById("probBars").innerHTML = barSpecs.map(([label, prob, color]) => {
      const pct = Math.round(prob * 100);
      return `
        <div class="prob-row">
          <div>${label}</div>
          <div class="bar-track"><div class="bar-fill" style="width:${pct}%; background:${color};"></div></div>
          <div class="num" style="text-align:right; font-family:var(--mono);">${pct}%</div>
        </div>
      `;
    }).join("");
    document.getElementById("radarWrap").innerHTML = renderPartsRadarSvg(report.part_scores || [], weakSet);

    // Trace & Mermaid
    document.getElementById("traceList").innerHTML = (report.trace_log || []).map(it => `<li>${escapeHtml(it)}</li>`).join("");
    let extraHtml = "";
    if (Object.keys(extStatusMap).length) {
      extraHtml += `<strong>${escapeHtml(t("trace_ext_urls"))}</strong><ul>` +
        Object.entries(extStatusMap).map(([u, st]) => `<li><code>${escapeHtml(u)}</code> → ${escapeHtml(st)}</li>`).join("") +
        "</ul>";
    }
    if ((report.related_papers || []).length) {
      extraHtml += `<strong>${escapeHtml(t("trace_openalex"))}</strong><ul>` +
        report.related_papers.map(rp => `<li><code>${escapeHtml(rp.work_id)}</code> (${escapeHtml(rp.published)} · ${escapeHtml(rp.venue)}) ${escapeHtml(rp.title)}</li>`).join("") +
        "</ul>";
    }
    document.getElementById("relatedBox").innerHTML = extraHtml;
    document.getElementById("mermaidPre").textContent = state.lastMermaidText;
  }

  async function runStage1(overrideVenueKey = null) {
    if (state.stage1Busy) return;
    if (overrideVenueKey) {
      el.domainFilterSelect.value = "all";
      renderVenueSelect(overrideVenueKey);
    }
    state.stage1Busy = true;
    el.runStage1Btn.disabled = true;
    el.runStage2Btn.disabled = true;
    el.headerExportBtn.disabled = true;
    const pCfg = currentProviderPayload();
    const s1ModelLabel = displayStage1Model(pCfg);
    el.stage1Status.innerHTML = isEn()
      ? `<span class="spinner"></span>Running ${escapeHtml(s1ModelLabel)} screening...`
      : `<span class="spinner"></span>${escapeHtml(s1ModelLabel)} 심사 실행 중...`;
    try {
      const res = await fetch("api/stage1", {
        method: "POST",
        headers: sessionHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          venue_key: el.venueSelect.value,
          check_urls: el.checkUrlsToggle.checked,
          check_citations: el.checkCitationsToggle.checked,
          double_blind: el.doubleBlindToggle ? el.doubleBlindToggle.checked : true,
          lang: state.lang,
          ...pCfg,
        }),
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || t("err_stage1"));
      renderStage1(data.report, data.mermaid_graph);
      const secStr = Number(data.report.stage1_elapsed_sec || 0).toFixed(2);
      el.stage1Status.textContent = isEn() ? `Done (${secStr}s)` : `완료 (${secStr}s)`;
    } catch (err) {
      el.stage1Status.textContent = `${t("err_prefix")}: ${err.message}`;
    } finally {
      el.runStage1Btn.disabled = false;
      el.runStage2Btn.disabled = false;
      el.headerExportBtn.disabled = el.stage1ResultSection.classList.contains("hidden");
      state.stage1Busy = false;
    }
  }

  // -------------------------------------------------------------------
  // Stage 2 Streaming Review (Async Job + 1.5s Polling)
  // -------------------------------------------------------------------
  function stopStage2Polling() {
    if (state.activePollTimer !== null) {
      clearInterval(state.activePollTimer);
      state.activePollTimer = null;
    }
  }

  async function runStage2(overrideFocus = null) {
    if (overrideFocus) {
      el.focusSelect.value = overrideFocus;
    }
    stopStage2Polling();
    state.stage2HasRun = true;
    const pCfg = currentProviderPayload();
    const s2ModelLabel = displayStage2Model(pCfg);
    const personaIds = Array.from(document.querySelectorAll('input[name="stage2Persona"]:checked')).map(c => c.value);

    el.runStage2Btn.disabled = true;
    el.stage2Status.innerHTML = isEn()
      ? `<span class="spinner"></span>Starting ${escapeHtml(s2ModelLabel)}...`
      : `<span class="spinner"></span>${escapeHtml(s2ModelLabel)} 생성 시작 중...`;

    let jobId = null;
    try {
      const startRes = await fetch("api/stage2/start", {
        method: "POST",
        headers: sessionHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          venue_key: el.venueSelect.value,
          mode: state.activeActionMode,
          focus: el.focusSelect.value,
          persona_ids: personaIds,
          question: el.stage2QuestionInput.value.trim(),
          lang: state.lang,
          ...pCfg,
        }),
      });
      const startData = await startRes.json();
      if (!startData.ok) throw new Error(startData.error || t("err_stage2_start"));
      jobId = startData.job_id;
    } catch (err) {
      el.stage2Status.textContent = `${t("err_prefix")}: ${err.message}`;
      el.runStage2Btn.disabled = false;
      return;
    }

    let lastRenderedLen = 0;
    let scrolledOnce = false;
    let pollInFlight = false;

    const pollOnce = async () => {
      if (pollInFlight) return;
      pollInFlight = true;
      try {
        const res = await fetch("api/stage2/status/" + encodeURIComponent(jobId), {
          headers: sessionHeaders(),
        });
        const data = await res.json();
        if (!data.ok) throw new Error(data.error || t("err_stage2_poll"));

        const elapsedSec = Math.floor(Number(data.elapsed_sec || 0));
        const partialText = data.text || "";
        if (partialText && partialText.length !== lastRenderedLen) {
          lastRenderedLen = partialText.length;
          el.deepOutput.classList.remove("hidden");
          el.deepOutput.innerHTML = renderSimpleMarkdown(partialText);
          if (!scrolledOnce) {
            scrolledOnce = true;
            el.deepOutput.scrollIntoView({ behavior: "smooth", block: "start" });
          }
        }

        if (data.status === "running") {
          el.stage2Status.innerHTML = isEn()
            ? `<span class="spinner"></span>Generating with ${escapeHtml(s2ModelLabel)} (${elapsedSec}s · ${data.chunks_count || 0} chunks)...`
            : `<span class="spinner"></span>${escapeHtml(s2ModelLabel)} 작성 중 (${elapsedSec}s · ${data.chunks_count || 0} chunks)...`;
        } else if (data.status === "done") {
          stopStage2Polling();
          el.deepOutput.classList.remove("hidden");
          el.deepOutput.innerHTML = renderSimpleMarkdown(partialText);
          el.stage2Status.textContent = isEn()
            ? `${s2ModelLabel} complete (${Number(data.elapsed_sec || 0).toFixed(1)}s · ${data.chunks_count || 0} chunks)`
            : `${s2ModelLabel} 완료 (${Number(data.elapsed_sec || 0).toFixed(1)}s · ${data.chunks_count || 0} chunks)`;
          el.runStage2Btn.disabled = false;
        } else if (data.status === "error") {
          stopStage2Polling();
          el.stage2Status.textContent = `${t("err_prefix")}: ${data.error || t("err_stage2_gen")}`;
          el.runStage2Btn.disabled = false;
        }
      } catch (err) {
        stopStage2Polling();
        el.stage2Status.textContent = `${t("err_prefix")}: ${err.message}`;
        el.runStage2Btn.disabled = false;
      } finally {
        pollInFlight = false;
      }
    };

    state.activePollTimer = setInterval(pollOnce, 1500);
    pollOnce();
  }

  async function exportMarkdownReport() {
    try {
      const res = await fetch("api/export_markdown", {
        method: "POST",
        headers: sessionHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ lang: state.lang }),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.error || t("err_export"));
      }
      const mdBlob = await res.blob();
      const disp = res.headers.get("Content-Disposition") || "";
      const match = disp.match(/filename="?([^"]+)"?/i);
      const filename = match ? match[1] : "paper_review_report.md";
      const url = URL.createObjectURL(mdBlob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      el.stage2Status.textContent = `${t("err_export_prefix")}: ${err.message}`;
    }
  }

  // -------------------------------------------------------------------
  // Revision Comparison (v1 vs v2) & Rebuttal Fulfillment Verification
  // -------------------------------------------------------------------
  function stopRevisionPolling() {
    if (state.revisionPollTimer !== null) {
      clearInterval(state.revisionPollTimer);
      state.revisionPollTimer = null;
    }
  }

  function fmtSignedInt(n) {
    const num = Number(n || 0);
    const sign = num > 0 ? "+" : "";
    return `${sign}${fmtInt(num)}`;
  }

  function renderRevisionDiff(diff) {
    if (!diff || !el.revisionResultWrap) return;
    state.lastRevisionDiff = diff;
    el.revisionResultWrap.classList.remove("hidden");
    if (el.exportRevisionMdBtn) {
      el.exportRevisionMdBtn.disabled = false;
    }

    const resolved = isEn() ? (diff.resolved_issues_en || []) : (diff.resolved_issues || []);
    const persisting = isEn() ? (diff.persisting_issues_en || []) : (diff.persisting_issues || []);
    const newlyAdded = isEn() ? (diff.new_issues_en || []) : (diff.new_issues || []);
    const changePct = (Number(diff.overall_change_ratio || 0) * 100).toFixed(1);
    const scoreCellVal = diff.has_stage1_delta && diff.overall_score_delta !== null
      ? `${Number(diff.overall_score_before).toFixed(1)} → ${Number(diff.overall_score_after).toFixed(1)} (${Number(diff.overall_score_delta) >= 0 ? "+" : ""}${Number(diff.overall_score_delta).toFixed(1)})`
      : (isEn() ? "Deterministic Only" : "결정론 비교");

    el.revisionMetricStrip.innerHTML = isEn()
      ? `
        <div class="stat-cell"><div class="stat-k">Abstract Words</div><div class="stat-v num">${fmtInt(diff.abstract_words_before)} → ${fmtInt(diff.abstract_words_after)} (${fmtSignedInt(diff.abstract_word_delta)})</div></div>
        <div class="stat-cell"><div class="stat-k">Body Words</div><div class="stat-v num">${fmtInt(diff.body_words_before)} → ${fmtInt(diff.body_words_after)} (${fmtSignedInt(diff.body_word_delta)})</div></div>
        <div class="stat-cell"><div class="stat-k">Text Change Ratio</div><div class="stat-v num">${changePct}%</div></div>
        <div class="stat-cell"><div class="stat-k">Issues (Res / Pers / New)</div><div class="stat-v num"><span class="cite-cnt-ok">${resolved.length}</span> / <span class="cite-cnt-warn">${persisting.length}</span> / <span class="${newlyAdded.length > 0 ? "cite-cnt-err" : "cite-cnt-muted"}">${newlyAdded.length}</span></div></div>
        <div class="stat-cell"><div class="stat-k">Stage 1 Score Shift</div><div class="stat-v num">${escapeHtml(scoreCellVal)}</div></div>
      `
      : `
        <div class="stat-cell"><div class="stat-k">초록 단어 수</div><div class="stat-v num">${fmtInt(diff.abstract_words_before)} → ${fmtInt(diff.abstract_words_after)} (${fmtSignedInt(diff.abstract_word_delta)})</div></div>
        <div class="stat-cell"><div class="stat-k">본문 단어 수</div><div class="stat-v num">${fmtInt(diff.body_words_before)} → ${fmtInt(diff.body_words_after)} (${fmtSignedInt(diff.body_word_delta)})</div></div>
        <div class="stat-cell"><div class="stat-k">전체 텍스트 변경률</div><div class="stat-v num">${changePct}%</div></div>
        <div class="stat-cell"><div class="stat-k">이슈 (해결 / 지속 / 신규)</div><div class="stat-v num"><span class="cite-cnt-ok">${resolved.length}</span> / <span class="cite-cnt-warn">${persisting.length}</span> / <span class="${newlyAdded.length > 0 ? "cite-cnt-err" : "cite-cnt-muted"}">${newlyAdded.length}</span></div></div>
        <div class="stat-cell"><div class="stat-k">Stage 1 점수 변화</div><div class="stat-v num">${escapeHtml(scoreCellVal)}</div></div>
      `;

    if (diff.has_stage1_delta) {
      el.revisionStage1DeltaBox.classList.remove("hidden");
      const vBefore = isEn() ? diff.verdict_before : (diff.verdict_before_ko || diff.verdict_before);
      const vAfter = isEn() ? diff.verdict_after : (diff.verdict_after_ko || diff.verdict_after);
      el.revisionStage1Summary.textContent = `${vBefore || "-"} → ${vAfter || "-"}`;
      const rows = [
        ...(diff.reviewer_deltas || []).map(r => ({ group: isEn() ? "Reviewer" : "심사위원", ...r })),
        ...(diff.part_deltas || []).map(p => ({ group: isEn() ? "Part" : "파트", ...p })),
      ];
      el.revisionStage1Wrap.innerHTML = `
        <table>
          <thead>
            <tr>
              <th>${isEn() ? "Dimension" : "구분"}</th>
              <th>${isEn() ? "Item" : "항목"}</th>
              <th>v1</th>
              <th>v2</th>
              <th>${isEn() ? "Delta" : "변화량"}</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map(item => `
              <tr>
                <td class="mono-muted">${escapeHtml(item.group)}</td>
                <td>${escapeHtml(isEn() ? (item.label_en || item.key) : item.label)}</td>
                <td class="num">${Number(item.score_before).toFixed(1)}</td>
                <td class="num">${Number(item.score_after).toFixed(1)}</td>
                <td class="num">${fmtDelta(item.score_delta, 1)}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      `;
    } else {
      el.revisionStage1DeltaBox.classList.add("hidden");
      el.revisionStage1Wrap.innerHTML = "";
    }

    const secDeltas = diff.section_deltas || [];
    el.revisionSectionWrap.innerHTML = secDeltas.length
      ? `
        <table>
          <thead>
            <tr>
              <th>${isEn() ? "Section" : "섹션"}</th>
              <th>${isEn() ? "v1 Words" : "v1 단어"}</th>
              <th>${isEn() ? "v2 Words" : "v2 단어"}</th>
              <th>${isEn() ? "Delta" : "증감"}</th>
              <th>${isEn() ? "Change Ratio" : "변경률"}</th>
            </tr>
          </thead>
          <tbody>
            ${secDeltas.map(sd => `
              <tr>
                <td><strong>${escapeHtml(sd.section)}</strong></td>
                <td class="num">${fmtInt(sd.words_before)}</td>
                <td class="num">${fmtInt(sd.words_after)}</td>
                <td class="num">${fmtSignedInt(sd.word_delta)}</td>
                <td class="num">${(Number(sd.change_ratio || 0) * 100).toFixed(1)}%</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      `
      : `<div style="padding:12px; font-size:12px; color:var(--muted);">${escapeHtml(isEn() ? "No section breakdown detected." : "검출된 섹션 분량 정보가 없습니다.")}</div>`;

    const renderListCol = (cls, title, items, emptyText) => `
      <div class="rev-issue-col ${cls}">
        <div class="rev-issue-col-head">
          <span>${escapeHtml(title)}</span>
          <span class="mono-muted num">${items.length}</span>
        </div>
        ${items.length
          ? `<ul class="rev-issue-list">${items.map(it => `<li>${escapeHtml(it)}</li>`).join("")}</ul>`
          : `<div style="font-size:12px; color:var(--muted);">${escapeHtml(emptyText)}</div>`}
      </div>
    `;

    const noneTxt = isEn() ? "None" : "없음";
    el.revisionIssuesWrap.innerHTML =
      renderListCol("col-resolved", isEn() ? "Resolved Issues" : "해결된 이슈", resolved, noneTxt) +
      renderListCol("col-persisting", isEn() ? "Persisting Issues" : "미해결 지속 이슈", persisting, noneTxt) +
      renderListCol("col-new", isEn() ? "New Regressions" : "신규 발생 회귀", newlyAdded, noneTxt);

    el.revisionBibWrap.innerHTML =
      renderListCol("col-resolved", isEn() ? "Added Citations" : "신규 추가 인용", diff.added_citations || [], noneTxt) +
      renderListCol("col-persisting", isEn() ? "Removed Citations" : "삭제된 인용", diff.removed_citations || [], noneTxt) +
      renderListCol("col-resolved", isEn() ? "Upgraded Preprints" : "출판본 업그레이드", diff.upgraded_citations || [], noneTxt);
  }

  async function runRevisionCompare() {
    if (!el.revV1FileInput.files?.length || !el.revV2FileInput.files?.length) {
      el.revisionCompareStatus.textContent = t("err_rev_files");
      return;
    }
    const fd = new FormData();
    fd.append("v1_file", el.revV1FileInput.files[0]);
    fd.append("v2_file", el.revV2FileInput.files[0]);
    if (el.revV1BibInput.files?.length) fd.append("v1_bib", el.revV1BibInput.files[0]);
    if (el.revV2BibInput.files?.length) fd.append("v2_bib", el.revV2BibInput.files[0]);
    fd.append("venue_key", el.venueSelect.value || "neurips_icml");
    fd.append("double_blind", String(el.revDoubleBlindToggle ? el.revDoubleBlindToggle.checked : true));
    fd.append("check_citations", String(el.revCitationsToggle ? el.revCitationsToggle.checked : true));
    fd.append("with_stage1", String(el.revWithStage1Toggle ? el.revWithStage1Toggle.checked : false));
    fd.append("lang", state.lang);
    const pCfg = currentProviderPayload();
    fd.append("provider", pCfg.provider);
    if (pCfg.stage1_model) fd.append("stage1_model", pCfg.stage1_model);
    if (pCfg.stage2_model) fd.append("stage2_model", pCfg.stage2_model);
    if (pCfg.api_key) fd.append("api_key", pCfg.api_key);
    if (pCfg.base_url) fd.append("base_url", pCfg.base_url);

    el.runRevisionCompareBtn.disabled = true;
    el.revisionCompareStatus.innerHTML = `<span class="spinner"></span>${escapeHtml(t("loading_rev_compare"))}`;
    try {
      const res = await fetch("api/revision/compare", {
        method: "POST",
        headers: sessionHeaders(),
        body: fd,
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || t("err_rev_compare"));
      renderRevisionDiff(data.diff);
      el.rebuttalVerifyOutput.classList.add("hidden");
      el.revisionCompareStatus.textContent = isEn() ? "Comparison complete" : "비교 완료";
    } catch (err) {
      el.revisionCompareStatus.textContent = `${t("err_prefix")}: ${err.message}`;
    } finally {
      el.runRevisionCompareBtn.disabled = false;
    }
  }

  async function runRebuttalVerify() {
    const comments = (el.reviewerCommentsInput.value || "").trim();
    if (!comments) {
      el.rebuttalVerifyStatus.textContent = t("err_rev_comments");
      return;
    }
    stopRevisionPolling();
    const pCfg = currentProviderPayload();
    const s2ModelLabel = displayStage2Model(pCfg);
    el.runRebuttalVerifyBtn.disabled = true;
    el.rebuttalVerifyStatus.innerHTML = isEn()
      ? `<span class="spinner"></span>Starting rebuttal verification (${escapeHtml(s2ModelLabel)})...`
      : `<span class="spinner"></span>${escapeHtml(s2ModelLabel)} 리버털 이행 검증 시작 중...`;

    let jobId = null;
    try {
      const startRes = await fetch("api/revision/verify_start", {
        method: "POST",
        headers: sessionHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          venue_key: el.venueSelect.value || "neurips_icml",
          reviewer_comments: comments,
          author_rebuttal: (el.authorRebuttalInput.value || "").trim(),
          lang: state.lang,
          ...pCfg,
        }),
      });
      const startData = await startRes.json();
      if (!startData.ok) throw new Error(startData.error || t("err_rev_verify_start"));
      jobId = startData.job_id;
    } catch (err) {
      el.rebuttalVerifyStatus.textContent = `${t("err_prefix")}: ${err.message}`;
      el.runRebuttalVerifyBtn.disabled = false;
      return;
    }

    let lastLen = 0;
    let pollInFlight = false;
    const pollOnce = async () => {
      if (pollInFlight) return;
      pollInFlight = true;
      try {
        const res = await fetch("api/stage2/status/" + encodeURIComponent(jobId), {
          headers: sessionHeaders(),
        });
        const data = await res.json();
        if (!data.ok) throw new Error(data.error || t("err_stage2_poll"));
        const elapsedSec = Math.floor(Number(data.elapsed_sec || 0));
        const partialText = data.text || "";
        if (partialText && partialText.length !== lastLen) {
          lastLen = partialText.length;
          el.rebuttalVerifyOutput.classList.remove("hidden");
          el.rebuttalVerifyOutput.innerHTML = renderSimpleMarkdown(partialText);
        }
        if (data.status === "running") {
          el.rebuttalVerifyStatus.innerHTML = isEn()
            ? `<span class="spinner"></span>Auditing fulfillment (${elapsedSec}s · ${data.chunks_count || 0} chunks)...`
            : `<span class="spinner"></span>이행 여부 검증 중 (${elapsedSec}s · ${data.chunks_count || 0} chunks)...`;
        } else if (data.status === "done") {
          stopRevisionPolling();
          el.rebuttalVerifyOutput.classList.remove("hidden");
          el.rebuttalVerifyOutput.innerHTML = renderSimpleMarkdown(partialText);
          el.rebuttalVerifyStatus.textContent = isEn()
            ? `Verification complete (${Number(data.elapsed_sec || 0).toFixed(1)}s)`
            : `이행 검증 완료 (${Number(data.elapsed_sec || 0).toFixed(1)}s)`;
          el.runRebuttalVerifyBtn.disabled = false;
        } else if (data.status === "error") {
          stopRevisionPolling();
          el.rebuttalVerifyStatus.textContent = `${t("err_prefix")}: ${data.error || t("err_stage2_gen")}`;
          el.runRebuttalVerifyBtn.disabled = false;
        }
      } catch (err) {
        stopRevisionPolling();
        el.rebuttalVerifyStatus.textContent = `${t("err_prefix")}: ${err.message}`;
        el.runRebuttalVerifyBtn.disabled = false;
      } finally {
        pollInFlight = false;
      }
    };

    state.revisionPollTimer = setInterval(pollOnce, 1500);
    pollOnce();
  }

  async function exportRevisionMarkdown() {
    try {
      const res = await fetch("api/revision/export_markdown", {
        method: "POST",
        headers: sessionHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ lang: state.lang }),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.error || t("err_rev_export"));
      }
      const mdBlob = await res.blob();
      const disp = res.headers.get("Content-Disposition") || "";
      const match = disp.match(/filename="?([^"]+)"?/i);
      const filename = match ? match[1] : "revision_diff.md";
      const url = URL.createObjectURL(mdBlob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      el.revisionCompareStatus.textContent = `${t("err_export_prefix")}: ${err.message}`;
    }
  }

  // -------------------------------------------------------------------
  // Event Binding & Bootstrapping
  // -------------------------------------------------------------------
  function bindEvents() {
    document.querySelectorAll(".lang-btn[data-lang]").forEach(btn => {
      btn.addEventListener("click", () => setLanguage(btn.dataset.lang));
    });

    el.toggleEngineBtn.addEventListener("click", () => {
      const isHidden = el.enginePanel.classList.toggle("hidden");
      el.toggleEngineBtn.setAttribute("aria-expanded", String(!isHidden));
    });

    el.providerSelect.addEventListener("change", () => syncProviderUI(el.providerSelect.value));
    el.stage1ModelInput.addEventListener("input", updateTopbarSummary);
    el.stage2ModelInput.addEventListener("input", updateTopbarSummary);
    el.apiKeyInput.addEventListener("input", () => syncProviderUI(el.providerSelect.value, { keepModels: true }));
    el.toggleBaseUrlBtn.addEventListener("click", () => {
      state.baseUrlManuallyShown = !state.baseUrlManuallyShown;
      el.baseUrlRow.classList.toggle("hidden", !state.baseUrlManuallyShown && el.providerSelect.value !== "openai_compatible");
    });
    el.listModelsBtn.addEventListener("click", handleListModels);

    document.querySelectorAll(".input-tab").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".input-tab").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        const tab = btn.dataset.inputTab;
        document.getElementById("tabPaneArxiv").classList.toggle("hidden", tab !== "arxiv");
        document.getElementById("tabPanePdf").classList.toggle("hidden", tab !== "pdf");
        document.getElementById("tabPaneLatex").classList.toggle("hidden", tab !== "latex");
      });
    });

    el.loadArxivBtn.addEventListener("click", loadArxivPaper);
    el.arxivIdInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") loadArxivPaper();
    });
    el.uploadPdfBtn.addEventListener("click", () => uploadManuscript(el.pdfFileInput));
    el.pdfFileInput.addEventListener("change", () => {
      if (el.pdfFileInput.files && el.pdfFileInput.files.length) uploadManuscript(el.pdfFileInput);
    });
    el.uploadLatexBtn.addEventListener("click", () => uploadManuscript(el.textManuscriptInput, el.bibFileInput));

    el.domainFilterSelect.addEventListener("change", () => renderVenueSelect());
    el.venueSelect.addEventListener("change", updateSelectedVenueMeta);
    el.deleteCustomVenueBtn.addEventListener("click", handleDeleteCustomVenue);

    el.toggleCustomVenueBtn.addEventListener("click", () => {
      el.customVenueDrawer.classList.toggle("hidden");
      if (!el.customVenueDrawer.classList.contains("hidden")) {
        el.customJournalNameInput.focus();
      }
    });
    el.closeCustomDrawerBtn.addEventListener("click", () => el.customVenueDrawer.classList.add("hidden"));
    el.synthesizeVenueBtn.addEventListener("click", handleSynthesizeCustomVenue);
    el.customJournalNameInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") handleSynthesizeCustomVenue();
    });

    el.checkGuidelinesBtn.addEventListener("click", fetchJournalGuidelines);
    el.stage1GuidelinesBtn.addEventListener("click", fetchJournalGuidelines);

    el.runStage1Btn.addEventListener("click", () => runStage1(null));
    if (el.upgradeBibBtn) {
      el.upgradeBibBtn.addEventListener("click", handleUpgradeBibtex);
    }

    document.querySelectorAll(".mode-tab").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".mode-tab").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        state.activeActionMode = btn.dataset.mode;
      });
    });
    el.runStage2Btn.addEventListener("click", () => runStage2(null));
    el.exportMdBtn.addEventListener("click", exportMarkdownReport);
    el.headerExportBtn.addEventListener("click", exportMarkdownReport);

    if (el.runRevisionCompareBtn) {
      el.runRevisionCompareBtn.addEventListener("click", runRevisionCompare);
    }
    if (el.runRebuttalVerifyBtn) {
      el.runRebuttalVerifyBtn.addEventListener("click", runRebuttalVerify);
    }
    if (el.exportRevisionMdBtn) {
      el.exportRevisionMdBtn.addEventListener("click", exportRevisionMarkdown);
    }
  }

  async function init() {
    const bootEl = document.getElementById("studioBootstrapData");
    if (bootEl) {
      try {
        const boot = JSON.parse(bootEl.textContent || "{}");
        state.providers = boot.providers || {};
        state.serverKeys = boot.server_keys || {};
      } catch (_err) {
        // Fallback to API
      }
    }
    bindEvents();
    applyStaticI18n();
    renderManuscriptStatus();
    syncProviderUI(el.providerSelect.value);
    await Promise.all([refreshProvidersFromServer(), loadVenues()]);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
