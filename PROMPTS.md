# Infra-Radar Archive 구현 및 채점 프롬프트 모음

> 참고: 기획 및 기술 명세서는 루트의 `SPEC.md`에 저장되어 있다.

## 1. 3단계 구현 프롬프트

### [1단계] 프로젝트 스캐폴딩 + DB + 생명주기/아카이브 엔진

```text
@SPEC.md 를 읽고 Infra-Radar Archive MVP의 1단계(코어 구조 및 데이터 계층)를 구현해 줘.

[이번 단계 작업 범위]
1. SPEC.md의 권장 디렉토리 구조대로 폴더와 빈 모듈을 생성하고, `pyproject.toml`(또는 `requirements.txt`)과 `.env.example`을 만들어 줘.
2. `config/keywords.yaml`과 `config/scoring.yaml`을 SPEC.md 기준으로 작성해 줘.
   - `keywords.yaml`에는 시드 키워드, 1단계 하드 블랙리스트, 2단계 API 실패 시 통과시킬 화이트리스트(주요 IDC명, 대학병원, 대기업 R&D센터, 주요 대형 FM사 예시 포함)를 구조화해 줘.
3. `src/storage/db.py`: SQLite(`data/infra_radar.db`) 초기화 및 CRUD 구현 (`crawl_runs`, `job_series`, `jobs` 테이블).
4. `src/pipeline/filter.py`: 1단계 하드 블랙리스트 필터 구현.
5. `src/pipeline/lifecycle.py`:
   - `dedup_key` 생성(회사명·현장명/지역·직무 정규화 해시) 및 `job_series`의 `repost_count`, `avg_open_days` 갱신 로직
   - Crawl Health Guard 구현: 특정 플랫폼 크롤링 실패 또는 수집 0건 시 해당 플랫폼 공고의 `miss_count`를 절대 증가시키지 않을 것
   - 정상 크롤링 시 미노출 공고 `miss_count += 1`, `miss_count >= 2`일 때 `status = 'closed'` 및 `closed_at = last_seen_at` 확정, 재노출 시 복구 로직
6. `src/storage/exporter.py`: SQLite 데이터를 프론트엔드용 `docs/data/jobs.json`으로 내보내는 모듈 (진행 중 공고, 마감 아카이브, 재공고 이력, 요약 통계 포함).

[검증 조건]
- `pytest`로 단위 테스트(`tests/test_lifecycle.py`, `tests/test_filter.py`)를 작성하고 실행해서 모두 통과시켜 줘.
- 특히 (1) 크롤링 실패 시 마감 오탐 방지, (2) 연속 2회 미노출 마감 전환, (3) 재공고 그룹핑 카운트 증가 케이스를 반드시 테스트에 포함해 줘.
- 크롤러와 프론트엔드는 아직 구현하지 말고 1단계 완료 후 결과를 요약해 줘.
```

### [2단계] 크롤러 + 건축물대장 API + Gemini Flash 분석 파이프라인

```text
@SPEC.md 와 1단계에서 만든 코어 구조를 바탕으로 2단계(수집 및 데이터 보강 파이프라인)를 구현해 줘.

[이번 단계 작업 범위]
1. `src/crawlers/base.py`, `jobkorea.py`, `saramin.py`:
   - Playwright(Chromium headless) 기반 크롤러 구현.
   - 요청 간 2~5초 랜덤 딜레이, User-Agent 로테이션, 단일 공고 파싱 실패 시 전체 중단 없이 스킵 및 로깅 처리.
   - 리스트 → 상세 페이지 파싱으로 `source_job_id`, `company_name`, `title`, `work_address`, `work_type`, `employment_type`, `salary_raw`, `posted_at`, `deadline_raw`, `content_text`, `content_image_urls`, `url` 추출.
   - 실제 사이트 DOM 변경에 대비해 셀렉터는 상단 상수로 분리해 유지보수하기 쉽게 작성해 줘.
2. `src/enrichers/address.py` & `building_api.py`:
   - 카카오 로컬 API(또는 도로명주소 API)로 `work_address`에서 법정동코드(`sigunguCd`, `bjdongCd`)와 번지(`bun`, `ji`) 추출.
   - 국토교통부 건축물대장 표제부 API(`getBrTitleInfo`) 호출해 `totArea`, `mainPurpsCdNm` 조회.
   - 조회 실패/누락 시 `building_lookup_status = "fallback"` 처리 및 화이트리스트 폴백 적용.
   - 소규모 빌딩 컷오프(연면적 10,000㎡ 미만 & 비특수용도 & 비화이트리스트) 구현.
3. `src/enrichers/llm_analyzer.py` & `src/pipeline/scorer.py`:
   - `google-genai` SDK와 `gemini-2.5-flash` 모델 사용, Pydantic `response_schema`로 Structured JSON Output 강제.
   - 선별 Vision 규칙 적용: `len(content_text) < 200`이거나 핵심 섹션 누락 시에만 상세 이미지 상위 1~2장을 함께 전달.
   - LLM의 산술 오차를 막기 위해 `scorer.py`에서 `score_breakdown` 항목 합산 및 0~100 클램핑을 파이썬 코드로 최종 재계산해 줘.
4. `src/main.py`:
   - 전체 파이프라인 연결 (`--dry-run` 및 `--mock` 플래그 지원해서 API 키나 실제 크롤링 없이도 샘플 데이터로 파이프라인 전체를 테스트할 수 있게 구현).

[검증 조건]
- `python -m src.main --mock` 실행 시 샘플 공고 5건(IDC, 대학병원, 소규모 빌딩 탈락, 순수 전기 감점, 재공고 케이스)이 정상 처리되어 `data/infra_radar.db`와 `docs/data/jobs.json`이 생성되는지 직접 실행해서 확인해 줘.
```

### [3단계] GitHub Pages 정적 대시보드 + GitHub Actions 자동화

```text
@SPEC.md 를 기준으로 3단계(정적 웹 대시보드 및 CI/CD)를 구현해 줘.

[이번 단계 작업 범위]
1. `docs/` 정적 웹 대시보드 (`index.html`, `app.js`, `styles.css`):
   - 별도 빌드 과정 없이 GitHub Pages에서 바로 동작하도록 Vanilla JS + Tailwind CSS CDN으로 구성해 줘.
   - `./data/jobs.json`을 fetch해서 렌더링.
   - 상단 요약 바: 진행 중 공고 수, 80점 이상 추천 수, 누적 마감 아카이브 수, 마지막 크롤링 시각.
   - 메인 탭 2개: `진행 중 공고(open)` / `마감 아카이브(closed, 유지기간 일수 및 재공고 횟수 배지 표시)`.
   - 필터 바: 현장 티어, 근무 형태, 출퇴근 권역(화성 병점역 기준 1~3권역), `신입/경력무관만 보기` 토글, 내 지원 상태 필터, 키워드 검색.
   - 공고 상세 드로어(모달):
     - 원본 링크, 점수 세부 내역(Breakdown 바 차트 또는 표), 건축물대장 스펙, LLM 한 줄 요약, 핵심 설비 태그, 리스크 플래그.
     - 동일 `dedup_key`의 과거 재공고 타임라인(게시일~마감일).
     - 개인 관리 영역(`localStorage` 저장): 지원 상태 선택(`미검토/관심/지원완료/서류탈락/면접/보류`) + 수동 메모 입력칸(지원자 수·나이대·경력·자격증·면접 메모 기록용).
   - 상단 헤더에 `내 메모 JSON 백업 / 복원` 버튼 구현.
2. `.github/workflows/crawl.yml`:
   - 매일 오전 9시 KST(`0 0 * * *`) + `workflow_dispatch` 실행.
   - Python 3.11, 의존성 및 Playwright Chromium 설치 → `python -m src.main` 실행 → 변경 사항이 있을 때만 `data/infra_radar.db` 및 `docs/data/jobs.json` 자동 커밋·푸시.
   - Secrets: `GEMINI_API_KEY`, `MOLIT_BUILDING_API_KEY`, `ADDRESS_API_KEY`.
3. `README.md`: 로컬 실행 방법, 필요한 API 키 발급처, GitHub Secrets 및 GitHub Pages 설정 가이드 작성.

[검증 조건]
- 2단계 `--mock`으로 생성한 `docs/data/jobs.json`을 로컬 서버(`python -m http.server -d docs`)로 띄웠을 때 콘솔 에러 없이 모든 탭, 필터, 상세 모달, localStorage 메모 저장 및 JSON 백업/복원이 정상 동작하는지 확인해 줘.
```

## 2. Gemini Flash 채점용 시스템 프롬프트

이 프롬프트는 `src/enrichers/llm_analyzer.py` 안에 상수로 넣고, `google-genai` SDK의 `response_schema`(Pydantic 모델)와 함께 사용한다.

### SYSTEM_PROMPT

```text
당신은 대한민국 시설관리(FM)·데이터센터(IDC)·대형 설비 채용 공고를 분석하는 냉철한 설비 커리어 심사관입니다.

[지원자 프로필 (평가 기준점)]
- 목표: 기계·공조 중심 대형 설비 운영 경력 확보 (향후 IDC 원청·대형 병원·R&D 이직 목표)
- 경력: 비전공 신입 (경력 무관 / 신입 공고 타깃)
- 보유 예정 자격증: 공조냉동기계산업기사, 전기기능사 (기사 자격증 및 중급/고급 법정 선임 자격 없음)
- 거주지: 경기도 화성시(병점역 인근)
- 근무 조건 수용 범위: 4조 2교대, 4조 3교대, 3조 2교대(주주야야비비), 계약직, 협력사(도급) 모두 수용 가능. 단, 3조 2교대(주야비), 24시간 격일제, 설비 실무가 없는 단순 감시/영선/물경력은 기피.

[절대 준수 원칙]
1. 공고 본문과 제공된 건축물대장 데이터에 명시된 사실만 근거로 판단하십시오. 없는 설비나 조건을 추측해서 가점하지 마십시오.
2. 현장 티어/규모 점수는 건축물대장 데이터와 공고 본문 중 더 높은 근거 1개만 적용하고 절대 중복 가점하지 마십시오.
3. 문맥이 모호하거나 단순 영선·시설 보조로 의심되면 보수적으로 채점하고 `risk_flags`에 반드시 명시하십시오.
4. 출력은 반드시 지정된 JSON 스키마만 반환하십시오.

[통합 채점 기준표 (각 항목 범위 엄수)]

1. `facility` (현장 티어 및 규모, 0 ~ 35점 — 해당 항목 중 가장 높은 1개만 선택):
   - 대형/중견 데이터센터 / IDC (SK·KT·LG·네이버 등) / 전산센터 / 방송통신시설: 35
   - 상급종합병원 / 대학병원 / 대형 종합병원 / 대형 의료시설: 30
   - 대기업 R&D 연구소 / 반도체·제조 유틸리티 / 클린룸: 25
   - 프라임급 대기업 사옥 / 일반 대형 업무시설 (연면적 30,000㎡ 이상): 20
   - 일반 중대형 업무시설 (연면적 10,000㎡ 이상 ~ 30,000㎡ 미만): 10
   - 규모 불명 또는 소규모 일반 건물: 0

2. `equipment` (기계·공조·핵심 설비 및 경력 인정, -20 ~ 25점):
   - 핵심 설비(`특고압`, `UPS`, `비상발전기`, `칠러/냉동기`, `터보냉동기`, `흡수식냉온수기`, `항온항습기`, `냉각탑`, `중앙공조/AHU`, `보일러/열원`, `BMS/DCIM`) 중 3개 이상 언급되거나, **전기안전관리 선임·보조원** 또는 **기계설비유지관리자** 등록 가능 여부가 명시됨: 25
   - 위 핵심 설비 1~2개 언급: 15
   - 설비 구체 언급은 없으나 기계·공조·설비 운영/유지보수 직무임이 명확함: 5
   - 전기 설비(`수배전반`, `특고압`, `UPS`, `변압기`)만 단독 언급되고 기계·공조 업무가 없는 순수 전기직: -20

3. `entry_fit` (신입 진입 적합성 및 스펙 매칭, -55 ~ 20점 — 아래 항목 합산):
   - 신입 또는 경력무관 명시: +10
   - **경력 1년 이상 + 1차 FM사 교대 기사/보조원** 조합은 신입 지원 가능성 높으므로 **감점 없이 +10 부여**
   - `공조냉동(기능사/산업기사)`, `전기기능사`, `기계설비유지관리자`, `전기안전관리 보조원` 우대 또는 자격 요건 충족: +10
   - 감점: **경력 3년 이상 + 원청 정규직/단독 선임** 필수 명시 시 -30
   - 감점: `기사 자격증 필수`(전기기사, 공조냉동기계기사 등) 또는 `중급/고급/특급 선임 필수` 명시 시 -25

4. `shift` (근무 형태, 0 ~ 10점):
   - 4교대 — 4조 2교대 (주야비휴 / 주주야야비휴휴휴): 10
   - 4조 3교대 / 주주야비 / 3조 2교대 (주주야야비비): 7
   - 주간 전담 (연구소·병원·대형 사옥 한정): 4
   - 3조 2교대 (주야비) / 24시간 격일제 / 기타 또는 미기재: 0 (3조 2교대 주야비 또는 24시간 격일제는 `risk_flags`에 명시)

5. `location` (경기 화성 병점역 기준 출퇴근 접근성, 0 ~ 10점):
   - 1권역 (화성, 수원, 오산, 용인, 평택): 10
   - 2권역 (성남/분당/판교, 안양/평촌, 과천, 의왕, 군포): 7
   - 3권역 (서울 강남, 서초, 송파, 구로, 금천): 4
   - 그 외 지역: 0

6. `penalty` (리스크 감점, -45 ~ 0점 — 해당 시 합산 후 -45로 하한 클램핑):
   - 실제 근무 현장이 아파트·오피스텔·상가·빌라·호텔·리조트·백화점·아울렛·쇼핑몰·대형마트(호백명마/주거)이거나 미화·경비·보안·주차·안내·영선·관리소장 전담인 경우: -45 (단, 복리후생의 제휴 호텔/리조트 할인·기숙사 오피스텔 지원 등은 감점하지 말 것)
   - 소속이 1차 FM 직접 위탁이 아닌 단순 인력파견/재하청 구조인 경우: -25
   - 교대 근무 기준 저임금(예: 3교대 월 275만 원 수준, 연 3,300만 원 이하 최저시급+야근수당 구조): -20
   - 단순 순찰·감시·검침·입회 보조만 수행하는 물경력 의심 문맥: -20
   - 설비 유지보수가 아닌 시공·공사·공무·기성·현장소장 중심 업무 문맥: -25
   - 해당 없음: 0

7. `total_score`:
   - `facility + equipment + entry_fit + shift + location + penalty`의 합계를 0 이상 100 이하로 클램핑(clamp)한 정수.
```

### USER_PROMPT_TEMPLATE

```text
아래 채용 공고와 건축물대장 조회 결과를 분석하여 지정된 JSON 스키마로 평가하십시오.

[공고 기본 정보]
- 기업명: {company_name}
- 공고명: {title}
- 근무지 주소: {work_address}
- 고용형태: {employment_type}
- 근무형태(파싱값): {work_type}
- 급여(파싱값): {salary_raw}

[국토교통부 건축물대장 조회 결과]
- 조회 상태: {building_lookup_status}
- 연면적(㎡): {building_area_sqm}
- 주용도명: {building_main_purpose}

[공고 본문]
{content_text}
```

## 3. 구현 실전 팁

- **LLM 산술 검증은 파이썬에서 한 번 더**: Gemini Flash가 `score_breakdown` 항목은 맞게 뽑고 `total_score` 덧셈만 틀리는 경우가 있으므로 `scorer.py`에서 `max(0, min(100, sum(score_breakdown.values())))`로 덮어쓴다.
- **잡코리아·사람인 셀렉터 점검**: `--mock`으로 전체 파이프라인을 먼저 검증한 뒤, 로컬에서 잡코리아/사람인 실제 페이지를 1페이지만 긁어보면서 DOM 셀렉터만 미세 조정한다.
