# 공고 수집, 건물 스펙, LLM 분석 및 크롤링 결과에 사용하는 공통 데이터 모델을 정의한다.

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


JobSource = Literal["jobkorea", "saramin", "work24", "company_career"]
FacilityTier = Literal["IDC", "HOSPITAL", "RND_UTILITY", "LARGE_OFFICE", "UNKNOWN"]
RoleFocus = Literal["MECHANICAL_HVAC", "INTEGRATED", "ELECTRICAL_ONLY", "CONSTRUCTION", "OTHER"]
ShiftType = Literal["4조2교대", "4조3교대", "3조2교대", "주간", "기타"]
BuildingLookupStatus = Literal["success", "fallback", "not_found", "skipped"]
CrawlStatus = Literal["success", "failed"]

SiteType = Literal["oem_cs", "idc", "utility_vendor", "fm_large", "fm_knowledgesic", "fm_small"]
TrackType = Literal["MFG_UTILITY", "MEP_OM", "FM_BRIDGE", "IDC_CRITICAL"]
ShiftTier = Literal["preferred", "bridge", "avoid_flag"]
EmploymentRisk = Literal["regular", "contract_or_subcontract", "unknown"]
EntryBucket = Literal["tier1_cs_idc", "stretch_oem_bms", "safety_fm", "backup_knowledgesic"]
BarrierFlag = Literal["major_req", "business_english", "senior_preferred", "license_gap", "low_wage_shift"]


class RawJob(BaseModel):
    source: JobSource
    source_job_id: str
    company_name: str
    title: str
    work_address: str = ""
    work_type: str = ""
    employment_type: str = ""
    salary_raw: str = ""
    posted_at: Optional[str] = None
    deadline_raw: str = ""
    content_text: str = ""
    content_image_urls: list[str] = Field(default_factory=list)
    url: str = ""


class NormalizedAddress(BaseModel):
    raw_address: str
    normalized_address: str = ""
    sigungu_cd: str = ""
    bjdong_cd: str = ""
    bun: str = ""
    ji: str = ""
    district_name: str = ""


class BuildingSpec(BaseModel):
    building_lookup_status: BuildingLookupStatus = "fallback"
    building_area_sqm: Optional[float] = None
    building_main_purpose: Optional[str] = None
    matched_whitelist: bool = False
    matched_whitelist_keyword: Optional[str] = None
    normalized_address: Optional[NormalizedAddress] = None


class ScoreBreakdown(BaseModel):
    facility: int = 0
    equipment: int = 0
    entry_fit: int = 0
    shift: int = 0
    location: int = 0
    penalty: int = 0


class LLMAnalysisResult(BaseModel):
    facility_tier: FacilityTier = "UNKNOWN"
    role_focus: RoleFocus = "OTHER"
    entry_level_ok: bool = False
    requires_engineer_license: bool = False
    shift_type: ShiftType = "기타"
    key_equipments: list[str] = Field(default_factory=list)
    required_certs: list[str] = Field(default_factory=list)
    preferred_certs: list[str] = Field(default_factory=list)
    salary_summary: str = ""
    risk_flags: list[str] = Field(default_factory=list)
    one_line_summary: str = ""
    career_proof_keywords: list[str] = Field(default_factory=list)
    shift_tier: ShiftTier = "preferred"
    employment_risk: EmploymentRisk = "unknown"
    entry_bucket: EntryBucket = "safety_fm"
    barrier_flags: list[BarrierFlag] = Field(default_factory=list)
    track: TrackType = "FM_BRIDGE"
    hands_on_systems: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    interview_check: str = ""
    score_breakdown: ScoreBreakdown = Field(default_factory=ScoreBreakdown)
    total_score: int = 0


class CrawlResult(BaseModel):
    source: JobSource
    status: CrawlStatus = "success"
    jobs: list[RawJob] = Field(default_factory=list)
    error_msg: str = ""
