# 1단계 하드 블랙리스트(비타깃 현장·직무·제조노이즈·파견·아웃소싱) 필터를 제공한다.

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.config_loader import load_keywords_config
from src.models import RawJob, SiteType, TrackType


@dataclass
class FilterResult:
    passed: bool
    reason: str = ""
    matched_keyword: str = ""
    soft_review_hits: list[str] = field(default_factory=list)


class HardBlacklistFilter:
    """목록 카드(제목·회사명·고용형태)와 상세 메타에서 비타깃 공고를 즉시 제거한다."""

    def __init__(self, keywords_config: dict[str, Any] | None = None) -> None:
        cfg = keywords_config if keywords_config is not None else load_keywords_config()
        blacklist = cfg.get("hard_blacklist", {})
        self.avoid_sites: list[str] = [str(k) for k in blacklist.get("avoid_sites", [])]
        self.avoid_roles: list[str] = [str(k) for k in blacklist.get("avoid_roles", [])]
        self.avoid_shifts: list[str] = [str(k) for k in blacklist.get("avoid_shifts", [])]
        self.avoid_employment_types: list[str] = [
            str(k) for k in blacklist.get("avoid_employment_types", ["파견"])
        ]
        self.avoid_companies: list[str] = [str(k) for k in blacklist.get("avoid_companies", [])]
        self.soft_review_keywords: list[str] = [
            str(k) for k in cfg.get("soft_review_keywords", ["공사", "공무", "시공", "기성"])
        ]
        self.llm_whitelist_keywords: list[str] = [
            str(k)
            for k in cfg.get(
                "llm_whitelist_keywords",
                [
                    "시설", "설비", "전기", "기계", "공조", "냉동", "HVAC", "칠러", "Chiller", "TCU",
                    "기전", "유틸리티", "데이터센터", "IDC", "방재", "에너지", "FM", "유지보수",
                    "UPS", "BMS", "EPMS", "BAS", "DDC", "시운전", "Set-up", "셋업", "트러블슈팅",
                ],
            )
        ]
        self.priority_tag_keywords: list[str] = [
            str(k)
            for k in cfg.get(
                "priority_tag_keywords",
                [
                    "칠러", "Chiller", "TCU", "냉동기", "UPS", "발전기", "수배전", "ALTS", "CTTS",
                    "BMS", "EPMS", "BAS", "시운전", "Set-up", "셋업", "트러블슈팅", "Troubleshooting", "PM/BM",
                ],
            )
        ]
        self.relocation_keywords: list[str] = [
            str(k)
            for k in cfg.get("relocation_keywords", ["기숙사", "사택", "주거지원", "숙소 제공", "이주비"])
        ]

    def evaluate_card(
        self,
        *,
        title: str,
        company_name: str = "",
        employment_type: str = "",
        work_type: str = "",
        ignore_keywords: set[str] | None = None,
    ) -> FilterResult:
        """목록 카드 단계에서 제목·회사명·고용형태·근무형태만으로 사전 스킵 여부를 판별한다."""
        ignored = {k.lower() for k in (ignore_keywords or set())}

        company_lower = (company_name or "").lower()
        for kw in self.avoid_companies:
            if kw and kw.lower() not in ignored and kw.lower() in company_lower:
                return FilterResult(passed=False, reason=f"단순 파견/아웃소싱 제외: {kw}", matched_keyword=kw)

        emp_lower = (employment_type or "").lower()
        for kw in self.avoid_employment_types:
            if kw and kw.lower() not in ignored and kw.lower() in emp_lower:
                return FilterResult(passed=False, reason=f"고용형태 제외: {kw}", matched_keyword=kw)

        hard_check_text = f"{title} {work_type}".lower()
        checks = (
            ("기피 현장", self.avoid_sites),
            ("직무 불일치/노이즈", self.avoid_roles),
            ("비추천 근무형태", self.avoid_shifts),
        )
        for label, keywords in checks:
            for keyword in keywords:
                if keyword and keyword.lower() not in ignored and keyword.lower() in hard_check_text:
                    return FilterResult(
                        passed=False,
                        reason=f"{label}: {keyword}",
                        matched_keyword=keyword,
                    )

        return FilterResult(passed=True)

    def passes_llm_whitelist(self, job: RawJob) -> bool:
        """제목·근무형태·본문 앞부분에 설비/시설 핵심어가 최소 1개 이상 있어야 LLM 채점을 호출한다."""
        haystack = f"{job.title} {job.work_type} {(job.content_text or '')[:400]}".lower()
        return any(kw and kw.lower() in haystack for kw in self.llm_whitelist_keywords)

    def extract_priority_tags(self, job: RawJob) -> list[str]:
        """우선 태깅 대상 기술 키워드를 본문·제목에서 추출한다."""
        haystack = f"{job.title} {job.work_type} {job.content_text}".lower()
        found: list[str] = []
        for kw in self.priority_tag_keywords:
            if kw and kw.lower() in haystack and kw not in found:
                found.append(kw)
        return found

    def has_relocation_support(self, job: RawJob) -> bool:
        """기숙사·사택 등 거처 이동 지원 키워드 포함 여부를 반환한다."""
        haystack = f"{job.title} {job.work_type} {job.content_text}".lower()
        return any(kw and kw.lower() in haystack for kw in self.relocation_keywords)

    def classify_site_type(self, job: RawJob) -> SiteType:
        """건축물대장 예외 트랙 적용을 위해 공고의 site_type을 사전 분류한다."""
        haystack = f"{job.company_name} {job.title} {(job.content_text or '')[:400]}".lower()

        if any(k in haystack for k in ("fst", "gst", "현대공조", "존슨콘트롤즈", "johnson controls", "칠러", "chiller", "tcu", "시운전", "set-up", "cs엔지니어")):
            return "oem_cs"
        if any(k in haystack for k in ("idc", "데이터센터", "전산센터", "equinix", "kt클라우드", "lg cns 데이터센터", "방재기사")):
            return "idc"
        if any(k in haystack for k in ("삼구아이앤씨", "티에스이엔씨", "스템코", "윈팩", "압축기", "수처리", "슈나이더", "schneider", "bms", "epms", "bems", "bas", "ddc", "유틸리티", "클린룸")):
            return "utility_vendor"
        if any(k in haystack for k in ("지식산업센터", "지산", "테크노밸리")):
            return "fm_knowledgesic"
        if any(k in haystack for k in ("대학병원", "종합병원", "상급종합병원", "국립암센터", "r&d", "연구소", "사옥", "에스앤아이", "맥서브", "kt에스테이트", "hdc랩스", "한화63시티", "자이에스앤디", "cbre", "jll", "에스텍시스템", "아스타아이비에스", "ibs인더스트리")):
            return "fm_large"
        return "fm_small"

    def classify_track(self, job: RawJob) -> TrackType:
        """공고의 운영 성격에 따라 4개 핵심 트랙(IDC_CRITICAL/MEP_OM/MFG_UTILITY/FM_BRIDGE)을 분류한다."""
        haystack = f"{job.company_name} {job.title} {(job.content_text or '')[:500]}".lower()

        if any(
            k in haystack
            for k in (
                "idc", "데이터센터", "전산센터", "equinix", "kt클라우드", "lg cns 데이터센터",
                "alts", "ctts", "dcim",
            )
        ):
            return "IDC_CRITICAL"

        if any(
            k in haystack
            for k in (
                "기계설비 성능점검", "성능점검", "커미셔닝", "tab", "냉동기 서비스",
                "트레인", "trane", "캐리어", "carrier", "센추리", "존슨콘트롤즈", "johnson controls",
                "슈나이더", "schneider", "지멘스", "하니웰", "현대공조",
                "fst", "gst", "칠러", "chiller", "tcu", "hvac", "자동제어", "bms", "epms", "bems", "bas", "ddc",
            )
        ):
            return "MEP_OM"

        if any(
            k in haystack
            for k in (
                "유틸리티", "utility", "설비보전", "압축공기", "냉각수", "수처리", "공무", "동력",
                "삼구아이앤씨", "티에스이엔씨", "스템코", "윈팩", "클린룸", "반도체", "제약", "공장",
            )
        ):
            return "MFG_UTILITY"

        return "FM_BRIDGE"

    def evaluate(self, job: RawJob) -> FilterResult:
        # 본문 복리후생("제휴 호텔/리조트 할인", "기숙사 오피스텔") 오탐을 막기 위해 제목·회사명·고용형태·근무형태만 즉시 Drop 검사한다.
        card_res = self.evaluate_card(
            title=job.title,
            company_name=job.company_name,
            employment_type=job.employment_type,
            work_type=job.work_type,
        )
        if not card_res.passed:
            return card_res

        combined_text = f"{job.title} {job.work_type} {job.content_text}".lower()
        soft_hits = [kw for kw in self.soft_review_keywords if kw and kw.lower() in combined_text]
        return FilterResult(passed=True, soft_review_hits=soft_hits)
