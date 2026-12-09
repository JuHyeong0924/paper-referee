# Paper Referee

[English](README.md) | **한국어**

![Paper Referee Cover](figs/referee_cover.png)

결정론적 원고 하네스 검증, LaTeX·Markdown 표 및 통계 일관성 감사, 이중맹검 익명성 및 LaTeX·BibTeX 교차참조 무결성 감사, OpenAlex·DataCite·CrossRef·doi.org 기반 4단계 참고문헌·철회 감사 및 arXiv 프리프린트 출판본 BibTeX 업그레이드, v1/v2 개정판 전후 비교 및 리버털 이행 검증, 확률 보정 기반 65개 학술지 스크리닝, 스트리밍 다중 심사위원 심층 리뷰를 통합한 2-Tier 멀티 프로바이더 학술 논문 심사 워크벤치입니다. 웹 UI와 CLI 모두 영어(`EN`)와 한국어(`KO`)를 지원합니다.

---

## 인터페이스

### 워크벤치 개요 및 동적 커스텀 학술지 합성
![Workbench overview](figs/referee_overview.png)

### Stage 1 확률 보정 스크리닝 및 참고문헌·철회 감사
![Stage 1 report and citation audit](figs/referee_stage1_audit.png)

### Stage 2 스트리밍 심층 심사, 리버털 및 수정 체크리스트
![Stage 2 streaming review](figs/referee_stage2_review.png)

---

## 아키텍처

```mermaid
flowchart TD
    START(["원고 입력: arXiv / PDF / LaTeX + BibTeX / Markdown"]) --> H["1. 결정론적 하네스 · 표/통계 · 이중맹검/교차참조 · 참고문헌/BibTeX 갱신"]
    H --> P1["2. Stage 1 확률 보정 스크리닝<br/>65개 Q1·A* 학술지 · 4인 패널 · 5대 파트 · 18개 arXiv 분류"]
    P1 -->|신뢰도 부족 또는 심사위원 이견 높음| OA["3. OpenAlex 유사 선행연구 수집"]
    OA --> P2["4. Stage 1 2차 재보정 평가"]
    P1 -->|신뢰도 충분| OUT["5. 최종 스코어카드, Stage 2 리뷰 및 v1/v2 개정판 이행 검증"]
    P2 --> OUT
```

### 핵심 기능

1. **결정론적 원고 하네스 (`harness.py`)**
   - **PDF**, **arXiv ID/URL**, **LaTeX (`.tex` + 선택 `.bib`)**, **Markdown (`.md`)** 원고를 지원합니다.
   - 초록, 참고문헌 제외 본문, 전체, 8대 섹션별 단어 수를 산출해 목표 학술지 권장 분량과 대조합니다.
   - LaTeX `%` 주석을 제거한 뒤 본문에서 인용되지 않은 `\label{tab:...}` 및 `\label{fig:...}` 라벨을 탐지합니다.
   - 템플릿 예시 링크를 걸러내고 본문에 기재된 외부 코드·데이터 URL의 실제 접속 가능 여부를 점검합니다.

2. **4단계 참고문헌·철회 감사 및 프리프린트 출판본 BibTeX 업그레이더 (`citations.py`)**
   - `.bib` 파일과 PDF·LaTeX·Markdown의 `References` 섹션에서 참고문헌을 추출합니다.
   - **OpenAlex**(병합된 arXiv DOI 인덱싱 포함 배치 DOI 조회), **DataCite**(배치 `10.48550/arxiv.*` 프리프린트 DOI 조회), **CrossRef**(재시도 백오프 적용 DOI·제목 검색 및 Retraction Watch `updated-by`·`update-to` 철회 여부 검사), **doi.org** CSL-JSON 폴백을 순차적으로 수행합니다.
   - 검사한 모든 인용을 `verified`, `retracted`, `metadata_mismatch`(DOI·제목 또는 출판 연도 불일치), `unverified`(환각 인용 의심 또는 미색인 문헌)로 분류합니다.
   - **arXiv 프리프린트 → 출판본 자동 업그레이드 및 결정론적 BibTeX 패처**: 엄격한 제목 유사도·저자 성(surname) 일치율·출판 연도 창 검증(프리프린트·저장소·정오표·철회 문헌 제외)을 통과한 정식 출판본을 찾아, 기존 인용 키·LaTeX 중괄호·주석·미변경 항목을 바이트 단위로 보존하면서 업그레이드 대상만 패치합니다. CLI(`paper-referee upgrade-bib`, `audit --upgrade-bib`)와 웹 워크벤치 내 전후 BibTeX diff 미리보기·복사·원클릭 `.bib` 다운로드(`POST /api/upgrade_bibtex`)를 모두 지원합니다.

3. **결정론적 표·통계 일관성 감사 (`tables.py`)**
   - 중괄호 깊이 및 중첩 환경 인식 LaTeX `tabular`/`tabular*`/`tabularx`/`longtable`/`sidewaystable` 상태 머신(`\textcolor`, `\colorbox`, `\scalebox`, `\resizebox`, `siunitx` 단위를 포함한 `\SI`/`\qty`, `\num`, `\multicolumn`, `\multirow`, 다중 `\midrule` 블록 지원) 및 수학 파이프 `$P(y|x)$`를 보호하는 Markdown 파이프 테이블 파서를 제공합니다. SI·IEC 단위(`K`/`M`/`G`, `mm`/`cm`/`m`/`km`, `ns`/`us`/`ms`/`s`/`min`/`hr`, `KB`/`MB`/`GB`/`KiB`/`MiB`/`GiB`)를 자동 정규화하고 단위 계열 호환성을 검증합니다.
   - **굵게(Bold) 최적값 일치 검사**(`bold_mismatch`, 반올림·과학표기 허용 오차 내 전역 및 다중 행 `\midrule` 블록별 최적값 대조), **밑줄(Underline) 2위 일치 검사**(`underline_mismatch`), **분산 지표 누락 검사**(`missing_dispersion`, 확률적 학습 문맥 성능표의 `±std`/CI 누락), **불가능한 통계 유의성 주장 검사**(`impossible_significance`, PDF/arXiv 포함 전체 형식에서 $n \in [2, 7]$ 시드·실행에 대한 Wilcoxon 부호순위·부호 검정의 양측 $2^{1-n}$ 및 단측 $2^{-n}$ 최소 가능 $p$-값 하한 검증), **본문-표 백분율 수치 대조**(`text_table_mismatch`, 직접값·100배 환산·단위 정규화 기반 동일 열 절대/상대 차이 검증)를 수행합니다.

4. **이중맹검 익명성 및 LaTeX·BibTeX 교차참조 무결성 감사 (`compliance.py`)**
   - **이중맹검 유출 탐지**: `pypdf` 기반 PDF 내부 `/Author`·`/Creator`·`/Producer`·`/Subject`·`/Keywords` 메타데이터 실명·경로 점검, 비익명 코드·클라우드 링크(`anonymous.4open.science` 및 PyTorch·HuggingFace 같은 제3자 라이브러리 제외), 미익명 LaTeX `\author`·`\affiliation`·`\institute`·`\thanks` 블록(`anonymous`·`review`·`final=false` 클래스 옵션 반영), NeurIPS·ACM·IEEE 사사 및 과제번호 노출, 1인칭 자기 인용 표현을 탐지합니다 (`--single-blind` 또는 웹 체크박스로 전환 가능).
   - **교차참조 및 서지 무결성 감사**: 주석·`verbatim`/`comment`·매크로 정의·인라인 `\verb`를 배제한 단일 패스 LaTeX 스캐너로 `.bib`/`thebibliography`에 누락된 `\cite*` 키, 본문 미인용 `.bib` 항목(`\nocite{*}` 지원), 대상 `\label`이 없는 깨진 `\ref`·`\eqref`·`\autoref`·`\cref`(`\externaldocument` 지원), 중복 `\label` 정의, 동일 DOI·arXiv ID·유사 제목/저자/연도를 공유하는 중복 `.bib` 항목(Part I/II·Part A/B 시리즈 제외)을 검출합니다.

5. **개정판 원고 전후 비교 (`v1` vs `v2`) 및 리버털 이행 검증 (`revision.py`)**
   - 초고(`v1`)와 수정본(`v2`)을 결정론적으로 대조해 초록·본문·섹션별 단어 수 증감, 토큰 기반 섹션 변경률, 하네스·인용·표·익명성/교차참조 경고의 해소·잔존·신규 회귀 분류, 추가·삭제·출판본 승격 참고문헌, 동일 4인 패널 기준 Stage 1 점수 변화량을 산출합니다.
   - 붙여 넣은 심사평 코멘트(`Reviewer 1`, `W1`, `Q1`, 번호·불릿 목록)를 구조화해 각 지적 사항이 수정본 본문 변경으로 실제 해소되었는지 아니면 답변서에만 적힌 근거 누락 주장인지 스트리밍으로 검증합니다 (`paper-referee compare`, `POST /api/revision/compare`, `POST /api/revision/verify_start`).

6. **단일 65개 Q1·CORE A* 학술지 카탈로그 및 동적 학술지 합성기 (`presets/q1_venues.json`, `venues.py`)**
   - **12개 학문 분야**를 아우르는 **65개 SCIE/SSCI Q1 저널 및 CORE A* 학회**, **12개 분야별 4인 심사위원 패널(총 48명 페르소나)**, **18개 공식 arXiv 분류**를 단일 JSON 카탈로그로 관리합니다.
   - **동적 커스텀 학술지 생성기**: 임의의 학술지나 학회 이름(예: *Journal of Operations Management*, *Technovation*)을 입력하면 실시간 OpenAlex 서지 근거(Gemini 사용 시 Google 검색 그라운딩 포함)를 수집해 `VenueSpec`과 **4인의 맞춤 심사위원 페르소나**를 생성하고 `data/custom_venues.json`에 저장합니다.

7. **멀티 프로바이더 LLM 엔진 및 통합 엔트로피 보정 (`providers.py`)**
   - 경량 런타임 의존성(`google-genai`, `httpx`, `pydantic`)만으로 **4대 프로바이더**를 지원하며 실시간 `/models` 조회와 모델 ID 직접 편집이 가능합니다.
   - `gemini-decision-1`에서는 Gemini Decisions API를 통해 70개 이상의 Stage 1 평가 문항을 **출력 토큰 0**으로 병렬 평가합니다.
   - 그 외 프로바이더와 모델에서는 4개 등급 확률 분포 $p = (p_0, p_1, p_2, p_3)$를 산출해 아래 수식으로 100점 환산 점수와 엔트로피 기반 신뢰도를 일관되게 계산합니다.
     $$\hat{s} = \frac{100}{3}\sum_{k=0}^{3} k\,p_k, \qquad c = 1 + \frac{1}{\ln 4}\sum_{k=0}^{3} p_k \ln(\max(p_k, 10^{-12}))$$

8. **영어·한국어 양방향 언어 설정 (`EN | KO` 웹 전환 및 `--lang` CLI)**
   - 웹 워크벤치 상단 `EN | KO` 버튼으로 UI 언어, 학술지 분류 및 설명, Stage 1 스코어카드를 즉시 전환하고 `localStorage`에 설정을 유지합니다.
   - Stage 2 심층 심사·리버털·수정 체크리스트·커버 레터 생성, 개정판 비교 및 리버털 이행 검증 리포트, 온라인 투고 규정 조회, 마크다운 리포트 내보내기까지 선택한 언어(`en` 또는 `ko`)로 일관되게 동작하며 영문 출력의 한글 무누출 정화를 보장합니다.

| 프로바이더 | Stage 1 기본 모델 | Stage 2 · 학술지 합성 기본 모델 | PDF 처리 방식 | API 키 환경 변수 |
| :--- | :--- | :--- | :--- | :--- |
| **Google Gemini** | `gemini-decision-1` | `gemini-4-hydrogen` (`gemini-4-neon`, `gemini-4-carbon`) | 네이티브 PDF (`v1beta` Decisions / `v1` Interactions) | `GEMINI_API_KEY` |
| **OpenAI** | `gpt-6-luna` | `gpt-6.2-sol` (`gpt-6.2-astra`, `gpt-6-luna`) | 인라인 PDF (`file_data`) 및 strict JSON Schema | `OPENAI_API_KEY` |
| **Anthropic Claude** | `claude-haiku-5-5` | `claude-fable-5-2` (`claude-sonnet-5`, `claude-opus-5-5`) | 네이티브 PDF (`document` 블록) · `anthropic-version: 2026-10-21` | `ANTHROPIC_API_KEY` |
| **OpenAI-Compatible** | `deepseek/deepseek-v4.1-flash` | `qwen/qwen3.8-max` (`z-ai/glm-5.3`, `moonshotai/kimi-k3.1-pro`) | 추출 텍스트 및 사용자 지정 Base URL (OpenRouter, Ollama, vLLM) | `OPENAI_COMPATIBLE_API_KEY` |

---

## 설치 방법

Python `>= 3.10` 환경이 필요합니다.

```bash
git clone https://github.com/JuHyeong0924/paper-referee.git
cd paper-referee
pip install -e .
```

`.env.example`을 `.env`로 복사한 뒤 사용할 프로바이더의 API 키를 입력합니다. 웹 UI에서 세션 단위로 키를 직접 입력해 디스크에 저장하지 않고 사용할 수도 있습니다.

```bash
cp .env.example .env
```

```dotenv
GEMINI_API_KEY=
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
OPENAI_COMPATIBLE_API_KEY=
OPENAI_COMPATIBLE_BASE_URL=https://openrouter.ai/api/v1
# 선택 사항: OpenAlex 일일 호출 한도 확대용 키
# OPENALEX_API_KEY=
```

---

## 사용법

### 웹 워크벤치 실행

```bash
paper-referee serve --host 127.0.0.1 --port 7860
# 또는 Python 모듈로 직접 실행
python -m paper_referee serve --host 127.0.0.1 --port 7860
```

브라우저에서 `http://127.0.0.1:7860`에 접속합니다. 상단 바의 **EN | KO** 버튼으로 화면과 생성 결과 언어를 전환할 수 있으며 **모델 설정** 버튼으로 프로바이더 변경, 실시간 `/models` 조회, 커스텀 OpenAI 호환 엔드포인트(`Ollama`, `vLLM`, `OpenRouter`) 설정을 수행할 수 있습니다. Stage 1 결과 화면에는 **표 수치 및 통계 보고 감사**와 **이중맹검 및 교차참조 무결성 감사** 패널이 함께 표시되며 출판본 갱신 가능한 프리프린트 전후 `.bib` diff 다운로드와 **`v1` vs `v2` 개정판 비교·리버털 검증** 워크스페이스를 바로 사용할 수 있습니다.

### CLI 명령어

```bash
# 1. 결정론적 원고 하네스, 표·통계, 이중맹검·교차참조 및 참고문헌 감사 (LLM API 키 불필요)
python -m paper_referee audit manuscript.tex --bib refs.bib --venue neurips_icml --lang ko --upgrade-bib refs_upgraded.bib --out audit.md
python -m paper_referee audit --arxiv 2305.10601 --venue acl_emnlp --single-blind --lang en --out audit.json

# 2. 독립형 arXiv·프리프린트 BibTeX 출판본 업그레이드 및 JSON diff 저장
python -m paper_referee upgrade-bib refs.bib --out refs_upgraded.bib --json upgrade_diff.json

# 3. v1 대비 v2 개정판 정량 비교 및 리버털 이행 검증 (--with-stage1 또는 --comments 선택)
python -m paper_referee compare v1.tex v2.tex --v1-bib v1.bib --v2-bib v2.bib --venue neurips_icml --lang ko --out revision_diff.md
python -m paper_referee compare v1.pdf v2.pdf --comments reviewer_comments.txt --rebuttal response.txt --provider gemini --lang ko --out rebuttal_audit.md

# 4. 커스텀 학술지 및 4인 맞춤 심사위원 패널 합성·등록
python -m paper_referee add-venue "Journal of Operations Management" --provider gemini

# 5. 헤드리스 Stage 1 + Stage 2 전체 심사 및 마크다운 리포트 내보내기 (--lang ko | en)
python -m paper_referee review paper.pdf --venue ieee_tpami --mode critique --lang ko --out review_ko.md
python -m paper_referee review paper.pdf --venue scs --mode rebuttal --provider openai --lang en --out rebuttal_en.md
```

---

## 프로젝트 구조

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
│   ├── referee_cover.png
│   ├── referee_overview.png
│   ├── referee_stage1_audit.png
│   └── referee_stage2_review.png
├── src/paper_referee/
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py              # serve, audit, upgrade-bib, compare, add-venue, review 하위 명령
│   ├── models.py           # Pydantic v2 스키마 및 엔트로피 보정 수식
│   ├── providers.py        # 4대 프로바이더 LLM 엔진 및 실시간 /models 조회
│   ├── venues.py           # 통합 Q1 VenueRegistry 및 동적 학술지 합성기
│   ├── harness.py          # PDF, arXiv, LaTeX (.tex+.bib), Markdown 하네스
│   ├── citations.py        # OpenAlex + DataCite + CrossRef + doi.org 인용 감사 및 BibTeX 업그레이더
│   ├── tables.py           # 결정론적 LaTeX·Markdown 표 및 통계 일관성 감사
│   ├── compliance.py       # 이중맹검 익명성 및 LaTeX·BibTeX 교차참조 무결성 감사
│   ├── revision.py         # v1/v2 개정판 전후 비교 및 리버털 이행 검증
│   ├── openalex.py         # 선행연구 수집 및 학술지 서지 근거 조회
│   ├── workflow.py         # 4-노드 StateGraph Stage 1 + Stage 2 오케스트레이션
│   ├── exporter.py         # 영어·한국어 마크다운 심사 리포트 내보내기
│   ├── presets/
│   │   └── q1_venues.json  # 65개 Q1·A* 학술지, 12개 분야 패널(48명), 18개 arXiv 분류
│   └── web/
│       ├── app.py          # Flask REST API, 세션 격리 및 비동기 스트리밍 폴링
│       ├── templates/index.html
│       └── static/
│           ├── style.css
│           └── app.js
└── tests/
    ├── test_core_referee.py
    └── test_web_referee.py
```

---

## 테스트

```bash
python -u -m unittest discover -s tests -v
```

29개 테스트 스위트는 확률 보정 및 NaN/Inf 경계값 검증, 65개 통합 학술지 레지스트리 및 커스텀 저널 영속성, 실제 PDF·LaTeX 하네스와 4단계 인용·철회 감사, 실시간 arXiv 프리프린트 출판본 매칭 및 바이트 보존형 BibTeX 라운드트립 패치, 단위 정규화 기반 LaTeX·Markdown 표·통계 일관성 감사(`siunitx`, `longtable`, 양측·단측 Wilcoxon 하한 및 PDF 범위 경계 포함), 이중맹검 PDF 메타데이터·URL·저자·사사 및 LaTeX·BibTeX 교차참조 무결성 감사, v1/v2 개정판 비교 및 리버털 이행 검증, CLI `audit --single-blind --upgrade-bib`·`upgrade-bib`·`compare`, OpenAI·Anthropic(`anthropic-version: 2026-10-21` 및 샘플링 파라미터 0개)·OpenAI-Compatible 목업 와이어/SSE 검증, 실시간 Gemini 2-Tier 스크리닝 및 학술지 합성, Flask REST·세션 격리·동시성 API(`POST /api/upgrade_bibtex`, `POST /api/revision/*`), 한글 무누출 영문 마크다운 내보내기, 저장소 위생 검사를 포함합니다.

---

## 라이선스

[MIT License](LICENSE)로 배포됩니다.
