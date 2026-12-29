# 1단계 하드 블랙리스트(기피 현장·직무·근무형태) 즉시 Drop 필터를 제공한다.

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
    """제목과 본문에서 명확한 기피 현장·비관련 직무·비추천 근무형태만 즉시 제거한다."""

    def __init__(self, keywords_config: dict[str, Any] | None = None) -> None:
        cfg = keywords_config if keywords_config is not None else load_keywords_config()
        blacklist = cfg.get("hard_blacklist", {})
        self.categories: dict[str, list[str]] = {
            "avoid_sites": [str(k) for k in blacklist.get("avoid_sites", [])],
            "avoid_roles": [str(k) for k in blacklist.get("avoid_roles", [])],
            "avoid_shifts": [str(k) for k in blacklist.get("avoid_shifts", [])],
        }
        self.soft_review_keywords: list[str] = [
            str(k) for k in cfg.get("soft_review_keywords", ["공사", "공무", "시공", "기성"])
        ]

    def evaluate(self, job: RawJob) -> FilterResult:
        # 본문 복리후생("제휴 호텔/리조트 할인", "기숙사 오피스텔") 오탐을 막기 위해 제목·근무형태만 즉시 Drop 검사한다.
        hard_check_text = f"{job.title} {job.work_type}".lower()
        combined_text = f"{job.title} {job.work_type} {job.content_text}".lower()

        category_labels = {
            "avoid_sites": "기피 현장",
            "avoid_roles": "직무 불일치",
            "avoid_shifts": "비추천 근무형태",
        }
        for category, keywords in self.categories.items():
            for keyword in keywords:
                if keyword and keyword.lower() in hard_check_text:
                    return FilterResult(
                        passed=False,
                        reason=f"{category_labels[category]}: {keyword}",
                        matched_keyword=keyword,
                    )

        soft_hits = [kw for kw in self.soft_review_keywords if kw and kw.lower() in combined_text]
        return FilterResult(passed=True, soft_review_hits=soft_hits)
