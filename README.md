# Infra-Radar Archive (v1.0 MVP)

잡코리아·사람인의 시설관리·설비·IDC 채용 공고 중 물경력(소규모 빌딩·호백명마·영선)을 자동 제거하고, 신입(공조냉동기계산업기사 + 전기기능사)이 진입할 수 있는 대형 설비 운영 공고를 누적 아카이빙하는 1인용 정적 대시보드입니다.

- 기획 및 기술 명세서: [`SPEC.md`](./SPEC.md)
- 단계별 구현/채점 프롬프트: [`PROMPTS.md`](./PROMPTS.md)

## 디렉토리 구조

```text
.
├── .github/workflows/crawl.yml     # 일일 크롤링 + DB/JSON 자동 커밋
├── config/
│   ├── keywords.yaml               # 시드 키워드, 블랙리스트, 화이트리스트
│   └── scoring.yaml                # 스코어링 가중치 및 임계값
├── src/
│   ├── crawlers/                   # 잡코리아·사람인 Playwright 크롤러
│   ├── enrichers/                  # 주소 정제, 건축물대장 API, Gemini Flash 분석
│   ├── pipeline/                   # 1단계 필터, 채점 재계산, 생명주기/아카이브
│   ├── storage/                    # SQLite CRUD, docs/data/jobs.json 내보내기
│   └── main.py                     # 파이프라인 엔트리포인트
├── data/infra_radar.db             # SQLite 아카이브 DB
├── docs/                           # GitHub Pages 정적 웹 대시보드
└── tests/                          # 단위/통합 테스트
```

## 로컬 실행 방법

### 1. 의존성 설치

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

### 2. 테스트 및 목(Mock) 파이프라인 실행

API 키나 실제 크롤링 없이 샘플 공고 5건(IDC, 대학병원, 소규모 빌딩 컷오프, 순수 전기직 감점, 재공고 케이스)으로 전체 파이프라인을 검증할 수 있습니다.

```bash
python3 -m unittest discover -s tests -v
python3 -m src.main --mock
```

### 3. 실제 실행

`.env.example`을 `.env`로 복사해 API 키를 입력한 뒤 실행합니다.

```bash
cp .env.example .env
python3 -m src.main --dry-run   # DB/JSON 저장 없이 점검
python3 -m src.main             # 전체 실행 및 아카이브 갱신
```

### 4. 로컬 대시보드 확인

```bash
python3 -m http.server 8765 -d docs
```

브라우저에서 `http://localhost:8765`를 열면 대시보드를 확인할 수 있습니다.

## 필요한 API 키 발급처

| 환경변수 | 용도 | 발급처 |
| --- | --- | --- |
| `GEMINI_API_KEY` | Gemini Flash (`gemini-3.5-flash-lite`) 공고 맥락 분석·채점 | [Google AI Studio](https://aistudio.google.com/) |
| `MOLIT_BUILDING_API_KEY` | 국토교통부 건축물대장 표제부 조회 (`getBrTitleInfo`) | [공공데이터포털](https://www.data.go.kr/) (`국토교통부_건축물대장정보 서비스`) |
| `ADDRESS_API_KEY` | 근무지 주소 정제 및 법정동코드·번지 추출 | [카카오 개발자 콘솔](https://developers.kakao.com/) REST API 키 (`ADDRESS_API_PROVIDER=kakao`) 또는 [도로명주소 개발자센터](https://business.juso.go.kr/) (`ADDRESS_API_PROVIDER=juso`) |

## GitHub Actions 및 GitHub Pages 설정

1. 저장소 **Settings → Secrets and variables → Actions**에서 아래 3개 Secrets를 등록합니다.
   - `GEMINI_API_KEY`
   - `MOLIT_BUILDING_API_KEY`
   - `ADDRESS_API_KEY`
2. 저장소 **Settings → Actions → General → Workflow permissions**에서 `Read and write permissions`를 활성화합니다.
3. 저장소 **Settings → Pages → Build and deployment**에서 **Source: Deploy from a branch**, **Branch: `main` / `/docs`**로 지정합니다.
4. `.github/workflows/crawl.yml`은 매일 오전 09:00 KST(`0 0 * * *`)에 자동 실행되며, **Actions** 탭의 `workflow_dispatch` 버튼으로 수동 실행할 수도 있습니다.

## 참고

- 잡코리아·사람인의 실제 HTML 구조가 변경되면 `src/crawlers/jobkorea.py`와 `src/crawlers/saramin.py` 상단의 `SELECTORS` 상수만 수정하면 됩니다.
- 개인 지원 상태와 수동 메모는 브라우저 `localStorage`에 저장되며, 상단 헤더의 **내 메모 JSON 백업 / 복원** 버튼으로 이전할 수 있습니다.
