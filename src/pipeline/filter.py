# 1단계 하드 블랙리스트(비타깃 현장·직무·제조노이즈·파견·아웃소싱) 필터를 제공한다.

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.config_loader import load_keywords_config
from src.models import RawJob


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
                    "시설", "설비", "전기", "기계", "공조", "냉동", "HVAC",
                    "기전", "유틸리티", "데이터센터", "IDC", "방재", "에너지", "FM", "유지보수",
                ],
            )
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
