# Gemini Flash API(Structured JSON Output + 선별 Vision)로 채용 공고를 분석하고 채점한다.

from __future__ import annotations

import logging
import os
import random
import time
from typing import Any

import httpx

from src.config_loader import load_scoring_config
from src.models import BuildingSpec, LLMAnalysisResult, RawJob

logger = logging.getLogger(__name__)

GEMINI_MODEL_NAME = "gemini-3.5-flash-lite"

SYSTEM_PROMPT = """당신은 2027년 하반기 취업을 준비하는 신입 지원자의 관점에서 채용 공고의 "핵심 설비 밀도 및 경력 확장성"을 냉철하게 채점하는 설비 커리어 심사관입니다.

[지원자 프로필 전제]
- 목표 시기: 2027년 하반기 진입
- 자격증/학력: 전기기능사 + 공조냉동기계산업기사(과정평가형) 보유, 정보처리기사 연계 전기기사 취득 예정, 데이터과학부(비전공)
- 거주지: 경기도 화성시(병점역 인근)
- 확장 수집 트랙 (4개 중 1개 필수 분류):
  * MFG_UTILITY: 제조업 유틸리티·공무·설비보전·동력·압축공기·냉각수·수처리·반도체/제약 공장
  * MEP_OM: 기계설비 성능점검·커미셔닝·TAB·냉동기/칠러 OEM·서비스(Trane/JCI/Carrier/센추리/FST/GST)·자동제어/BMS
  * IDC_CRITICAL: 데이터센터/IDC 핵심 인프라 운영(ALTS/CTTS/UPS/항온항습기/냉각탑/DCIM)
  * FM_BRIDGE: 대형 상주형 빌딩·병원·R&D·지식산업센터 1차 FM 기전/통합 운영

[절대 준수 원칙]
1. 공고 본문과 제공된 데이터에 명시된 사실만 근거로 판단하십시오. 없는 설비나 조건을 추측하지 마십시오.
2. track이 MFG_UTILITY, MEP_OM, IDC_CRITICAL인 경우 건축물대장 연면적 미조회/소규모로 감점하지 마십시오.
3. 전공 필수(관련학과 필수) 문구는 점수 감점하지 말고 barrier_flags에 "major_req"로만 분리 기록하십시오.
4. 출력은 지정된 JSON 스키마만 반환하십시오.

[고득점 가점 기준 (0~100)]

1. `facility` (현장·트랙 체급, 0 ~ 35점 — 가장 높은 1개만 선택):
   - 대형/중견 IDC(IDC_CRITICAL), 글로벌/대형 HVAC OEM·커미셔닝·성능점검(MEP_OM: Trane/JCI/Carrier/센추리/FST/GST/Schneider/BMS), 주요 제조 유틸리티(MFG_UTILITY: 화성·평택·용인·동탄 등): 35
   - 상급종합병원/대학병원, 반도체·제약 유틸리티 협력사(삼구/티에스이엔씨/윈팩 등): 30
   - 대기업 R&D센터, 1차 FM 대형 사옥(FM_BRIDGE, 30,000㎡+): 25
   - 대형 지식산업센터(30,000㎡+): 18
   - 중대형 업무시설(10,000~30,000㎡): 10 / 그 외: 0

2. `equipment` (직접 정비/운영 핵심 설비 밀도 & 선임 연계성, -20 ~ 25점):
   - `수배전`, `변압기`, `UPS/발전기`, `냉동기/칠러`, `압축공기`, `AHU`, `BMS/SCADA` 중 2개 이상을 직접 운전·예방정비(PM)·트러블슈팅하거나 `전기안전관리보조원`, `기계설비유지관리자`, `계측/진단/시운전`, `예방정비(PM)` 명시: 25
   - 위 핵심 설비 1개 이상 명시: 15
   - 설비·기전 운영 실무는 명확하나 구체 설비명 부족: 5
   - 단순 순찰·영선·사진촬영 보조 또는 설비 무관: -20

3. `entry_fit` (신입/경력무관 진입 현실성, -55 ~ 20점):
   - 신입 또는 경력무관 명시 (또는 1차 FM 교대/OEM 주니어 1~2년 표기): +10
   - 전기기능사/공조냉동기계산업기사/기계설비유지관리자/전기안전관리보조원/데이터·IT 역량(BMS/SCADA/SQL) 우대 또는 부합: +10
   - 분리 태깅 (감점 없음): 전공 필수/관련학과 필수는 **감점 없이** `barrier_flags`에 `major_req`만 추가
   - 감점: 비즈니스 영어 필수(-10, `business_english`), 기사/중급 선임 필수(-20, `license_gap`)
   - 즉시 제외 수준 감점: 신입/경력무관 명시 없이 **3년 이상 필수 경력직만** 모집 시 -45 (`senior_preferred`)

4. `shift` (교대 적합성, 0 ~ 10점):
   - preferred (4조2교대/4조3교대/일반 3조2교대/OEM·MEP·MFG 주간): 10 (주간 전담 FM은 6)
   - bridge (주야비/주주야야비비): 3 (shift_tier="bridge", 차단하지 말 것)
   - avoid_flag (24시간 격일/나홀로): 0

5. `location` (트랙별 지역 가중치 + 기숙사 보정, 0 ~ 10점):
   - MFG_UTILITY: 화성(동탄·남양)·평택·수원·용인 남부 → 10 / 성남·안양·군포·과천 → 6 / 서울 남부 또는 타 지역+기숙사 → 5 / 그 외 → 0
   - MEP_OM / FM_BRIDGE / IDC_CRITICAL: 안양·군포·과천·금천(가산)·판교·화성·수원 → 10 / 용인·평택·오산·성남·강남·서초·송파·구로 → 7 / 타 지역+기숙사 → 5 / 그 외 → 0

6. `penalty` (강력 감점 또는 0점 처리 기준, -45 ~ 0점 — 합산 후 -45 하한 클램핑):
   - 단순 순찰·검침·민원·영선(전등/소모품 단순 교체)·출입통제·단순 화면 관제 위주: -45
   - 성능점검 공고 중 단순 사진 촬영·보고서 작성 보조만 요구하는 곳: -45
   - 승강기 유지보수, 단순 TMS 소모품 교체 하청 등 전기·공조 통합 사다리에서 벗어나는 직무: -45
   - 호백명마/주거(아파트/오피스텔/호텔/마트) 또는 배터리/EV/펌웨어/임베디드: -45 (단, 복리후생의 제휴 할인·기숙사 오피스텔 지원은 감점 금지)
   - 단순 인력파견/재하청: -20 / 교대 저임금(연 3,300만 원 이하): -15 (`low_wage_shift`) / 시공·현장소장 중심: -25
   - 위 물경력·제외 사유가 명백해 total_score를 0으로 만들어야 하면 `red_flags`에 사유를 반드시 기재하십시오.

7. 추가 출력 필드 (필수):
   - `track`: "MFG_UTILITY" | "MEP_OM" | "FM_BRIDGE" | "IDC_CRITICAL"
   - `hands_on_systems`: 공고에 명시된 핵심 설비 배열 (예: ["수배전", "칠러", "BMS"])
   - `red_flags`: 물경력/리스크 의심 사유 배열 (없으면 [])
   - `interview_check`: 면접 시 확인해야 할 1줄 질문 (예: "전기안전관리보조원 선임 및 경력증명서 전기 직무 기재 가능 여부")
   - `career_proof_keywords`: 경력증명서·이력서에 남을 핵심 실무 키워드 2~5개
   - `shift_tier`: "preferred" | "bridge" | "avoid_flag"
   - `employment_risk`: "regular" | "contract_or_subcontract" | "unknown"
   - `entry_bucket`: "tier1_cs_idc" | "stretch_oem_bms" | "safety_fm" | "backup_knowledgesic"
   - `barrier_flags`: 해당 허들 배열 (없으면 [])

8. `total_score`:
   - `facility + equipment + entry_fit + shift + location + penalty`의 합계를 0 이상 100 이하로 클램핑(clamp)한 정수.
"""

USER_PROMPT_TEMPLATE = """아래 채용 공고와 건축물대장 조회 결과를 분석하여 지정된 JSON 스키마로 평가하십시오.

[공고 기본 정보]
- 기업명: {company_name}
- 공고명: {title}
- 근무지 주소: {work_address}
- 고용형태: {employment_type}
- 근무형태(파싱값): {work_type}
- 급여(파싱값): {salary_raw}

[사전 분류 및 태깅 정보]
- 사전 분류 track: {track} (MFG_UTILITY/MEP_OM/IDC_CRITICAL은 건축물대장 연면적 필터 우회)
- 사전 분류 site_type: {site_type}
- 매칭된 우선 기술 키워드: {priority_tags}
- 기숙사/사택 키워드 감지: {dorm_or_relocation_ok}

[국토교통부 건축물대장 조회 결과]
- 조회 상태: {building_lookup_status}
- 연면적(㎡): {building_area_sqm}
- 주용도명: {building_main_purpose}

[공고 본문]
{content_text}
"""


_RETRYABLE_ERROR_MARKERS = (
    "429",
    "500",
    "502",
    "503",
    "504",
    "UNAVAILABLE",
    "RESOURCE_EXHAUSTED",
    "overloaded",
    "timeout",
    "temporarily",
)


class DailyQuotaExhaustedError(RuntimeError):
    """Gemini 무료 일일 요청 한도(RPD)가 소진되었을 때 즉시 중단하기 위한 예외다."""


_DAILY_QUOTA_MARKERS = (
    "generaterequestsperday",
    "per day limit exceeded",
    "requests per day",
)


def _is_daily_quota_error(exc: Exception) -> bool:
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(marker in msg for marker in _DAILY_QUOTA_MARKERS)


def _is_retryable_error(exc: Exception) -> bool:
    if _is_daily_quota_error(exc):
        return False
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(marker.lower() in msg for marker in _RETRYABLE_ERROR_MARKERS)


class GeminiAnalyzer:
    """Google Gemini Flash SDK를 호출해 구조화된 공고 분석 JSON을 반환한다."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model_name: str | None = None,
        scoring_config: dict[str, Any] | None = None,
        max_retries: int = 3,
        backoff_base_seconds: float = 2.0,
        backoff_max_seconds: float = 30.0,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")
        self.model_name = model_name or os.getenv("GEMINI_MODEL", GEMINI_MODEL_NAME)
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        self.backoff_max_seconds = backoff_max_seconds
        cfg = scoring_config if scoring_config is not None else load_scoring_config()
        vision_cfg = cfg.get("vision", {})
        self.vision_min_text_length = int(vision_cfg.get("min_text_length", 200))
        self.vision_required_sections = [
            str(s) for s in vision_cfg.get("required_sections", ["담당업무", "자격요건"])
        ]
        self.vision_max_images = int(vision_cfg.get("max_images", 2))

    def should_use_vision(self, job: RawJob) -> bool:
        """본문이 짧거나 핵심 섹션이 누락되고 이미지 URL이 존재할 때만 선별 Vision을 활성화한다."""
        if not job.content_image_urls:
            return False
        text = (job.content_text or "").strip()
        if len(text) < self.vision_min_text_length:
            return True
        has_core_section = any(sec in text for sec in self.vision_required_sections)
        return not has_core_section

    def build_user_prompt(
        self,
        job: RawJob,
        building_spec: BuildingSpec,
        *,
        track: str = "FM_BRIDGE",
        site_type: str = "fm_large",
        priority_tags: list[str] | None = None,
        dorm_or_relocation_ok: bool = False,
    ) -> str:
        area_text = (
            f"{building_spec.building_area_sqm:,.1f}"
            if building_spec.building_area_sqm is not None
            else "조회 불가"
        )
        tags_text = ", ".join(priority_tags) if priority_tags else "없음"
        return USER_PROMPT_TEMPLATE.format(
            company_name=job.company_name,
            title=job.title,
            work_address=job.work_address or "미기재",
            employment_type=job.employment_type or "미기재",
            work_type=job.work_type or "미기재",
            salary_raw=job.salary_raw or "미기재",
            track=track,
            site_type=site_type,
            priority_tags=tags_text,
            dorm_or_relocation_ok="감지됨" if dorm_or_relocation_ok else "미감지",
            building_lookup_status=building_spec.building_lookup_status,
            building_area_sqm=area_text,
            building_main_purpose=building_spec.building_main_purpose or "미상",
            content_text=(job.content_text or "").strip()[:6000],
        )

    def _download_image_bytes(self, url: str) -> tuple[bytes, str] | None:
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(url)
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "image/jpeg").split(";")[0].strip()
                return resp.content, content_type or "image/jpeg"
        except Exception as exc:
            logger.warning("Vision 이미지 다운로드 실패 (%s): %s", url, exc)
            return None

    def analyze(
        self,
        job: RawJob,
        building_spec: BuildingSpec,
        *,
        track: str = "FM_BRIDGE",
        site_type: str = "fm_large",
        priority_tags: list[str] | None = None,
        dorm_or_relocation_ok: bool = False,
    ) -> LLMAnalysisResult:
        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY가 설정되어 있지 않습니다.")

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.api_key)
        prompt = self.build_user_prompt(
            job,
            building_spec,
            track=track,
            site_type=site_type,
            priority_tags=priority_tags,
            dorm_or_relocation_ok=dorm_or_relocation_ok,
        )
        contents: list[Any] = [prompt]

        if self.should_use_vision(job):
            for img_url in job.content_image_urls[: self.vision_max_images]:
                downloaded = self._download_image_bytes(img_url)
                if downloaded is None:
                    continue
                img_bytes, mime_type = downloaded
                contents.append(types.Part.from_bytes(data=img_bytes, mime_type=mime_type))

        response = None
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = client.models.generate_content(
                    model=self.model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_PROMPT,
                        response_mime_type="application/json",
                        response_schema=LLMAnalysisResult,
                        temperature=0.1,
                    ),
                )
                break
            except Exception as exc:
                last_exc = exc
                if _is_daily_quota_error(exc):
                    raise DailyQuotaExhaustedError(str(exc)) from exc
                if attempt >= self.max_retries or not _is_retryable_error(exc):
                    raise
                delay = min(
                    self.backoff_max_seconds,
                    self.backoff_base_seconds * (2 ** attempt),
                ) + random.uniform(0.0, 1.0)
                logger.warning(
                    "Gemini 일시 오류 재시도 (%d/%d, %.1f초 대기): %s",
                    attempt + 1,
                    self.max_retries,
                    delay,
                    exc,
                )
                time.sleep(delay)

        if response is None:
            raise last_exc or RuntimeError("Gemini 응답을 받지 못했습니다.")

        if getattr(response, "parsed", None) is not None:
            if isinstance(response.parsed, LLMAnalysisResult):
                return response.parsed
            return LLMAnalysisResult.model_validate(response.parsed)
        return LLMAnalysisResult.model_validate_json(response.text)
