# [기획 및 기술 명세서] Infra-Radar Archive (v1.0 MVP)

## 1. 프로젝트 개요

- 목적: 잡코리아·사람인의 시설관리/설비 공고 중 물경력(소규모 빌딩·호백명마·영선)을 자동 제거하고, 신입(공조냉동기계산업기사 + 전기기능사)이 진입해 대형 설비 운영 경력을 쌓을 수 있는 기계·공조 중심 알짜 공고를 누적 아카이빙하는 1인용 정적 웹 대시보드.
- 핵심 가치:
  1. 단순 일회성 알림이 아닌 공고 생명주기(최초 발견일·게시일·마감일·유지기간·재공고 횟수) 누적 추적
  2. 건축물대장 API + 화이트리스트 폴백으로 공고 본문에 숨겨진 건물 규모·용도 역추적
  3. 비용 0원 인프라(GitHub Actions + SQLite/JSON + GitHub Pages)
- 지원자 통계(지원자 수·나이대·경력·자격증): 플랫폼 비공개 및 차단 리스크로 자동 크롤링에서 제외하고, UI 내 사용자 수동 메모 영역으로 분리.

## 2. 시스템 아키텍처 및 기술 스택

### 기술 스택

- 언어/크롤러: Python 3.11+, Playwright (Chromium headless)
- 데이터 보강:
  - 주소 정제: 행정안전부 도로명주소 API 또는 카카오 로컬 API
  - 건물 스펙: 국토교통부 건축물대장 표제부 조회 API (`getBrTitleInfo`)
  - 맥락 분석/채점: Google Gemini Flash API (`gemini-2.5-flash` 등 최신 Flash 모델, Structured JSON Output)
- 저장소: SQLite (`data/infra_radar.db`, Git 커밋 또는 Artifact 관리) → 빌드 시 프론트엔드용 `docs/data/jobs.json` 내보내기
- 스케줄링: GitHub Actions (초기 MVP는 차단 방지를 위해 1일 1회 오전 9시 KST 실행, 안정화 후 2회 확장)
- 프론트엔드: GitHub Pages (`docs/` 정적 호스팅 — Vanilla JS + Tailwind CDN 또는 Vite/React 정적 빌드)

### 권장 디렉토리 구조

```text
infra-radar/
├── .github/workflows/crawl.yml     # 일일 크롤링 + DB 갱신 + docs/data/jobs.json 커밋
├── config/
│   ├── keywords.yaml               # 시드 키워드, 블랙리스트, 화이트리스트 사업장/FM사
│   └── scoring.yaml                # 스코어링 가중치 및 임계값
├── src/
│   ├── crawlers/
│   │   ├── base.py                 # 공통 인터페이스 및 재시도/딜레이 로직
│   │   ├── jobkorea.py             # 잡코리아 크롤러
│   │   └── saramin.py              # 사람인 크롤러
│   ├── enrichers/
│   │   ├── address.py              # 도로명/지번 정규화 및 법정동코드 추출
│   │   ├── building_api.py         # 건축물대장 API + 화이트리스트 폴백
│   │   └── llm_analyzer.py         # Gemini Flash 텍스트/선별 Vision 분석
│   ├── pipeline/
│   │   ├── filter.py               # 1단계 하드/소프트 필터
│   │   ├── scorer.py               # 최종 점수 산출 (중복 가점 방지 로직 포함)
│   │   └── lifecycle.py            # 마감 판정(2회 미노출) 및 재공고 그룹핑
│   ├── storage/
│   │   ├── db.py                   # SQLite CRUD
│   │   └── exporter.py             # docs/data/jobs.json 생성
│   └── main.py                     # 전체 파이프라인 엔트리포인트
├── data/
│   └── infra_radar.db
└── docs/                           # GitHub Pages 루트
    ├── index.html
    ├── app.js
    ├── styles.css
    └── data/
        └── jobs.json
```

## 3. 크롤링 및 데이터 수집 명세

### A. 검색 시드(Seed) 조건 (초기안 대비 보강)

- 타깃 직무/키워드: 시설관리, 설비엔지니어, 기계설비, 공조냉동, 데이터센터 시설, IDC 설비
  - 주의: 전기기사 단독 시드는 노이즈가 커서 제외. 전기 관련은 우대/보조 키워드로만 판별.
- 근무지역: 경기도 전체 + 서울 주요 권역(강남·서초·송파·구로·금천·영등포·마포)
- 경력: 신입, 경력무관
- 기업형태 필터 제거(중요): 대기업·중견기업 필터를 걸면 실제 현장을 운영하는 FM 협력사/도급사 공고가 대거 누락되므로 기업형태 필터는 걸지 않고, 대신 2~3단계 건물 스펙 및 LLM 분석으로 필터링.
- 고용형태: 정규직, 계약직, 도급, 파견(단, 단순 파견 잡무는 3단계에서 감점)

### B. 파싱 필드 및 선별 Vision 규칙

- 수집 필드: `source` (jobkorea/saramin), `source_job_id`, `company_name`, `title`, `work_address`, `work_type`, `employment_type`, `salary_raw`, `posted_at`, `deadline_raw`, `content_text`, `content_image_urls`, `url`
- 선별 Vision(비용·토큰 절감):
  - 모든 공고에 이미지를 보내지 않는다.
  - `len(content_text) < 200` 이거나 본문에 핵심 키워드(담당업무/자격요건)가 없고 상세 이미지 URL이 존재할 때만 상위 1~2장의 이미지를 Gemini Flash Vision에 전달.
- 차단 방어: 요청 간 랜덤 딜레이(2~5초), User-Agent 로테이션, 단일 공고 파싱 실패 시 전체 파이프라인 중단 금지(해당 공고만 스킵 및 에러 로그 기록).

## 4. 다단계 필터링 및 스코어링 명세 (총점 100점 만점 기준)

초기 기획안의 과잉 탈락(공사/시공 단어 무조건 Drop)과 점수 중복(2단계·3단계 이중 가점) 문제를 수정한 최종 로직이다.

### [1단계] 하드 블랙리스트 (즉시 Drop)

제목 또는 본문에서 명확한 기피 현장/비관련 직무만 즉시 제거한다.

- 기피 현장(호백명마/주거): 아울렛, 백화점, 쇼핑몰, 스타필드, 이마트, 홈플러스, 롯데마트, 호텔, 리조트, 신라스테이, 면세점, 아파트, 오피스텔, 입주민, 관리사무소
- 직무 불일치: 미화, 경비, 보안요원, 주차관리, 인테리어, CAD 설계, 영선 전담
- 비추천 근무형태: 격일제, 24시간 격일, 나홀로 근무, 원맨
- 보강: 공사, 공무, 시공, 기성은 대형 설비 운영팀 공고에도 간혹 섞이므로 1단계에서 무조건 Drop하지 않고 3단계 LLM 문맥 판별(시공/현장소장 중심 공고일 때만 -25점 감점 또는 제외)로 이관.

### [2단계] 건물 스펙 역추적 + 화이트리스트 폴백

1. `work_address`를 도로명/카카오 로컬 API로 표준화(`sigunguCd`, `bjdongCd`, `bun`, `ji` 추출).
2. 국토교통부 건축물대장 표제부 API 호출 → `totArea`(연면적, ㎡), `mainPurpsCdNm`(주용도명) 조회.
3. API 실패·누락 폴백(필수):
   - 공고 주소가 대표지번 누락, "OO동 일대", 집합건축물 동호수 문제로 조회 실패 시 즉시 탈락시키지 않고 `building_lookup_status = "fallback"`으로 기록.
   - `config/keywords.yaml`의 화이트리스트(주요 IDC명, 대학병원, 대기업 R&D캠퍼스, 대형 FM사 + 현장명 패턴) 매칭 시 정상 통과.
4. 소규모 빌딩 컷오프:
   - API 조회에 성공했고, `totArea`가 10,000㎡ 미만이며, 주용도가 방송통신시설/의료시설/교육연구시설/공장이 아니고, 화이트리스트에도 해당하지 않을 때만 즉시 Drop.

### [3단계] Gemini Flash 맥락 분석 및 최종 채점

LLM은 본문(또는 이미지)과 2단계 건물 스펙을 함께 입력받아 아래 단일 통합 점수표(중복 가점 금지)에 따라 JSON을 반환한다.

#### 통합 스코어링 기준 (최대 100점, 0~100 클램핑)

1. 현장 티어 및 규모 (최대 35점 — 건축물대장 결과와 LLM 판별 중 높은 값 1개만 적용)
   - 데이터센터 / IDC / 전산센터 (방송통신시설 포함): +35점
   - 대학병원 / 대형 종합병원 (의료시설 포함): +30점
   - 대기업 R&D 연구소 / 반도체·제조 유틸리티 / 클린룸: +25점
   - 일반 대형 업무시설 (연면적 30,000㎡ 이상): +20점
   - 일반 중대형 업무시설 (연면적 10,000㎡ 이상 ~ 30,000㎡ 미만): +10점
2. 기계·공조 실무 및 핵심 설비 언급 (최대 25점)
   - 터보냉동기, 흡수식냉온수기, 항온항습기, 냉각탑, 중앙공조(AHU), 보일러/열원, BMS/DCIM 중 3개 이상 언급: +25점 / 1~2개 언급: +15점
   - 전기 설비(수배전반, 특고압, UPS)만 단독으로 언급되고 기계·공조 업무가 없는 순수 전기직: -20점
3. 신입 진입 적합성 및 스펙 매칭 (최대 20점)
   - 신입 또는 경력무관 명시: +10점
   - 공조냉동(기능사/산업기사), 전기기능사, 기계설비유지관리자 우대 또는 자격 요건 부합: +10점
   - 감점 조건: 경력 3년 이상 필수 (-30점), 기사 자격증 필수 또는 중급/고급 선임 필수 (-25점)
4. 근무 형태 (최대 10점)
   - 4조 2교대 (주야비휴 / 주주야야비휴휴휴): +10점
   - 4조 3교대 / 3조 2교대 (주주야야비비): +7점
   - 주간 전담(연구소·병원·사옥 한정): +4점
   - 3조 2교대 (주야비) / 24시간 격일제 / 기타: 0점 (리스크 플래그 명시)
5. 출퇴근 접근성 — 경기 화성(병점역) 기준 권역 (최대 10점)
   - 1권역(화성, 수원, 오산, 용인, 평택): +10점
   - 2권역(성남(분당/판교), 안양(평촌), 과천, 의왕, 군포): +7점
   - 3권역(서울 강남/서초/송파/구로/금천): +4점
6. 리스크 감점 (소프트 페널티)
   - 단순 감시·순찰·입회 보조만 수행하는 파견/물경력 의심 문맥: -20점
   - 유지보수가 아닌 시공·공무·현장소장 중심 업무 문맥: -25점

- 노출 기준: 최종 점수 60점 이상만 DB 저장 및 대시보드 노출 (80점 이상: 추천 배지).

#### Gemini Flash 출력 JSON 스키마 예시

```json
{
  "facility_tier": "IDC | HOSPITAL | RND_UTILITY | LARGE_OFFICE | UNKNOWN",
  "role_focus": "MECHANICAL_HVAC | INTEGRATED | ELECTRICAL_ONLY | CONSTRUCTION | OTHER",
  "entry_level_ok": true,
  "requires_engineer_license": false,
  "shift_type": "4조2교대 | 3조2교대 | 주간 | 기타",
  "key_equipments": ["항온항습기", "터보냉동기", "BMS"],
  "required_certs": ["공조냉동기계기능사 이상"],
  "preferred_certs": ["전기기능사", "공조냉동기계산업기사"],
  "salary_summary": "월 330만원 수준 / 교대수당 포함",
  "risk_flags": ["계약직 24개월 전환검토"],
  "one_line_summary": "판교 대형 IDC 기계·공조 4조2교대 신입 가능 공고",
  "score_breakdown": {
    "facility": 35,
    "equipment": 25,
    "entry_fit": 20,
    "shift": 10,
    "location": 7,
    "penalty": 0
  },
  "total_score": 97
}
```

## 5. 데이터 모델 및 생명주기(아카이브) 로직

### A. SQLite 테이블 설계

1. `crawl_runs`: 크롤링 실행 로그 (`run_id`, `source`, `started_at`, `finished_at`, `status` [success/failed], `fetched_count`, `error_msg`)
2. `job_series`: 재공고 그룹 테이블 (`dedup_key` PK, `normalized_company`, `normalized_site`, `normalized_role`, `repost_count`, `avg_open_days`)
3. `jobs`: 개별 공고 마스터
   - `id` (PK: `{source}_{source_job_id}`)
   - `dedup_key` (FK → `job_series.dedup_key`)
   - `status` (`open` | `closed`)
   - `miss_count` (연속 미노출 횟수, 기본값 0)
   - `posted_at` (공고상 등록일, nullable)
   - `deadline_raw` (공고상 마감일 텍스트, 예: `"2027-10-15"` 또는 `"채용시 마감"`)
   - `first_seen_at` (봇 최초 발견 시각)
   - `last_seen_at` (봇 마지막 확인 시각)
   - `closed_at` (마감 확정 시각, nullable)
   - `building_area_sqm`, `building_main_purpose`, `building_lookup_status`
   - `total_score`, `llm_analysis_json`, `url` 등

### B. 마감 판정 및 장애 방어 로직 (중요)

- 크롤링 장애 가드(Crawl Health Guard): 특정 플랫폼(`jobkorea` 또는 `saramin`)의 해당 회차 크롤링이 에러로 실패하거나 수집 건수가 0건이면, 해당 플랫폼 공고들의 `miss_count`를 절대 증가시키지 않는다. (일시적 차단으로 전체 공고가 한꺼번에 마감 처리되는 버그 방지)
- 마감 전환 규칙: 정상 크롤링 회차에서 기존 `open` 공고가 리스트에 없으면 `miss_count += 1`. `miss_count >= 2` (연속 2회 미노출) 도달 시 `status = 'closed'`, `closed_at = last_seen_at`으로 확정. 다시 노출되면 `status = 'open'`, `miss_count = 0`, `closed_at = NULL`로 복구.
- 재공고 그룹핑 (`dedup_key`):
  - `hash(normalize(company_name) + normalize(site_name_or_gu_dong) + role_focus)`로 생성.
  - 동일 `dedup_key`에 새 `source_job_id`가 들어오면 `job_series.repost_count`를 증가시켜, UI에서 "과거 N회 재공고됨 / 평균 M일 유지" 배지를 표시.

## 6. 프론트엔드 대시보드 명세 (GitHub Pages)

`docs/data/jobs.json`을 정적으로 fetch하여 렌더링하는 SPA/정적 웹 페이지.

### 화면 구성

1. 상단 요약 바: 현재 활성 공고 수 / 80점 이상 추천 수 / 누적 아카이브 수 / 마지막 크롤링 시각.
2. 메인 탭 (2개):
   - 탭 1: 진행 중 공고 (`open`) — 기본 점수 내림차순 정렬.
   - 탭 2: 마감 아카이브 (`closed`) — 최근 마감순 정렬, 각 카드에 게시~마감 유지기간(예: 14일) 및 재공고 N회 표시.
3. 필터 바:
   - 현장 티어 (IDC, 대형병원, R&D/유틸리티, 대형빌딩)
   - 근무 형태 (4조2교대, 3조2교대, 주간)
   - 권역 (1권역 화성·수원·용인, 2권역 분당·판교·안양, 3권역 서울 남부)
   - 토글: 신입/경력무관만 보기, 내 상태 필터(미검토/관심/지원완료/보류)
   - 검색창 (회사명, 공고명, 설비 키워드)
4. 공고 상세 드로어(모달):
   - 원본 공고 링크, 점수 세부 내역(Breakdown), 건축물대장 스펙(연면적·주용도), LLM 한 줄 요약, 핵심 설비 태그, 리스크 플래그.
   - 재공고 타임라인: 같은 `dedup_key`의 과거 공고 게시일·마감일 이력 표시.
   - 개인 관리 & 수동 메모 영역 (`localStorage` 저장):
     - 지원 상태 드롭다운: 미검토 / 관심 / 지원완료 / 서류탈락 / 면접 / 보류
     - 수동 메모 입력칸: 사용자가 직접 사이트에서 확인한 지원자 수, 연령대, 경력 분포, 자격증 현황 및 면접 메모 자유 기재.
     - 상단 헤더에 내 메모 JSON 백업 / 복원 버튼 제공 (브라우저 캐시 삭제·기기 변경 대비).

## 7. GitHub Actions CI/CD 및 환경변수

- 스케줄: `cron: '0 0 * * *'` (매일 오전 09:00 KST) + `workflow_dispatch` (수동 실행 지원)
- GitHub Secrets:
  - `GEMINI_API_KEY`
  - `MOLIT_BUILDING_API_KEY` (공공데이터포털 건축물대장 API)
  - `ADDRESS_API_KEY` (행안부 도로명주소 또는 카카오 REST API 키)
- 실행 흐름:
  1. Checkout repo → Python & Playwright 설치
  2. `python -m src.main` 실행 (크롤링 → 필터 → API/LLM 보강 → SQLite 갱신 → `docs/data/jobs.json` 내보내기)
  3. 변경 사항이 있을 때만 `data/infra_radar.db` 및 `docs/data/jobs.json` 자동 커밋·푸시 → GitHub Pages 자동 배포
