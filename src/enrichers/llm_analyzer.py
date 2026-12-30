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

SYSTEM_PROMPT = """당신은 대한민국 시설관리(FM)·데이터센터(IDC)·대형 설비 채용 공고를 분석하는 냉철한 설비 커리어 심사관입니다.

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
"""

USER_PROMPT_TEMPLATE = """아래 채용 공고와 건축물대장 조회 결과를 분석하여 지정된 JSON 스키마로 평가하십시오.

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

    def build_user_prompt(self, job: RawJob, building_spec: BuildingSpec) -> str:
        area_text = (
            f"{building_spec.building_area_sqm:,.1f}"
            if building_spec.building_area_sqm is not None
            else "조회 불가"
        )
        return USER_PROMPT_TEMPLATE.format(
            company_name=job.company_name,
            title=job.title,
            work_address=job.work_address or "미기재",
            employment_type=job.employment_type or "미기재",
            work_type=job.work_type or "미기재",
            salary_raw=job.salary_raw or "미기재",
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

    def analyze(self, job: RawJob, building_spec: BuildingSpec) -> LLMAnalysisResult:
        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY가 설정되어 있지 않습니다.")

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.api_key)
        prompt = self.build_user_prompt(job, building_spec)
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
