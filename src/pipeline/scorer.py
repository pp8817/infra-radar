# LLM 분석 결과의 score_breakdown을 파이썬에서 재합산·클램핑해 산술 오차를 제거한다.

from __future__ import annotations

from typing import Any

from src.config_loader import load_scoring_config
from src.models import LLMAnalysisResult, ScoreBreakdown


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


class JobScorer:
    """scoring.yaml 범위 기준으로 항목별 점수를 클램핑하고 total_score를 재계산한다."""

    def __init__(self, scoring_config: dict[str, Any] | None = None) -> None:
        cfg = scoring_config if scoring_config is not None else load_scoring_config()
        thresholds = cfg.get("thresholds", {})
        self.min_save_score = int(thresholds.get("min_save_score", 60))
        self.recommend_score = int(thresholds.get("recommend_score", 80))
        self.ranges: dict[str, dict[str, int]] = cfg.get(
            "score_ranges",
            {
                "facility": {"min": 0, "max": 35},
                "equipment": {"min": -20, "max": 25},
                "entry_fit": {"min": -55, "max": 20},
                "shift": {"min": 0, "max": 10},
                "location": {"min": 0, "max": 10},
                "penalty": {"min": -45, "max": 0},
                "total": {"min": 0, "max": 100},
            },
        )

    def recalculate(self, analysis: LLMAnalysisResult) -> LLMAnalysisResult:
        raw_bd = analysis.score_breakdown
        clamped_bd = ScoreBreakdown(
            facility=_clamp(raw_bd.facility, self.ranges["facility"]["min"], self.ranges["facility"]["max"]),
            equipment=_clamp(raw_bd.equipment, self.ranges["equipment"]["min"], self.ranges["equipment"]["max"]),
            entry_fit=_clamp(raw_bd.entry_fit, self.ranges["entry_fit"]["min"], self.ranges["entry_fit"]["max"]),
            shift=_clamp(raw_bd.shift, self.ranges["shift"]["min"], self.ranges["shift"]["max"]),
            location=_clamp(raw_bd.location, self.ranges["location"]["min"], self.ranges["location"]["max"]),
            penalty=_clamp(raw_bd.penalty, self.ranges["penalty"]["min"], self.ranges["penalty"]["max"]),
        )
        raw_sum = (
            clamped_bd.facility
            + clamped_bd.equipment
            + clamped_bd.entry_fit
            + clamped_bd.shift
            + clamped_bd.location
            + clamped_bd.penalty
        )
        total = _clamp(raw_sum, self.ranges["total"]["min"], self.ranges["total"]["max"])
        return analysis.model_copy(update={"score_breakdown": clamped_bd, "total_score": total})

    def should_save(self, analysis: LLMAnalysisResult) -> bool:
        return analysis.total_score >= self.min_save_score

    def is_recommended(self, analysis: LLMAnalysisResult) -> bool:
        return analysis.total_score >= self.recommend_score
