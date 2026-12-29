# 건축물대장 컷오프/폴백, 선별 Vision 규칙, scorer 산술 재계산 및 --mock E2E 파이프라인을 검증한다.

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.enrichers.building_api import BuildingEnricher
from src.enrichers.llm_analyzer import GeminiAnalyzer
from src.main import run_pipeline
from src.models import BuildingSpec, LLMAnalysisResult, RawJob, ScoreBreakdown
from src.pipeline.scorer import JobScorer


class TestStage2Pipeline(unittest.TestCase):
    def test_small_building_cutoff_and_special_purpose_exception(self) -> None:
        enricher = BuildingEnricher(api_key="")

        small_office = BuildingSpec(
            building_lookup_status="success",
            building_area_sqm=4500.0,
            building_main_purpose="업무시설",
            matched_whitelist=False,
        )
        drop, _ = enricher.should_drop_small_building(small_office)
        self.assertTrue(drop)

        small_idc = BuildingSpec(
            building_lookup_status="success",
            building_area_sqm=4500.0,
            building_main_purpose="방송통신시설",
            matched_whitelist=False,
        )
        drop, _ = enricher.should_drop_small_building(small_idc)
        self.assertFalse(drop)

        fallback_spec = BuildingSpec(
            building_lookup_status="fallback",
            building_area_sqm=None,
            matched_whitelist=True,
        )
        drop, _ = enricher.should_drop_small_building(fallback_spec)
        self.assertFalse(drop)

    def test_selective_vision_rule(self) -> None:
        analyzer = GeminiAnalyzer(api_key="")

        # 본문이 짧고 이미지가 있으면 Vision 사용
        short_job = RawJob(
            source="jobkorea",
            source_job_id="v1",
            company_name="테스트",
            title="설비",
            content_text="상세 이미지 참조",
            content_image_urls=["https://example.com/1.png"],
        )
        self.assertTrue(analyzer.should_use_vision(short_job))

        # 본문이 충분하고 핵심 섹션이 있으면 Vision 미사용
        long_job = RawJob(
            source="jobkorea",
            source_job_id="v2",
            company_name="테스트",
            title="설비",
            content_text="담당업무: 항온항습기 및 터보냉동기 운영 유지보수. " * 15,
            content_image_urls=["https://example.com/1.png"],
        )
        self.assertFalse(analyzer.should_use_vision(long_job))

        # 이미지 URL이 없으면 본문이 짧아도 Vision 미사용
        no_img_job = RawJob(
            source="jobkorea",
            source_job_id="v3",
            company_name="테스트",
            title="설비",
            content_text="짧음",
            content_image_urls=[],
        )
        self.assertFalse(analyzer.should_use_vision(no_img_job))

    def test_scorer_recalculates_and_clamps(self) -> None:
        scorer = JobScorer()
        wrong_sum = LLMAnalysisResult(
            score_breakdown=ScoreBreakdown(
                facility=35,
                equipment=25,
                entry_fit=20,
                shift=10,
                location=7,
                penalty=0,
            ),
            total_score=50,  # 의도적 오차
        )
        fixed = scorer.recalculate(wrong_sum)
        self.assertEqual(fixed.total_score, 97)

        negative_sum = LLMAnalysisResult(
            score_breakdown=ScoreBreakdown(
                facility=0,
                equipment=-20,
                entry_fit=-55,
                shift=0,
                location=0,
                penalty=-25,
            ),
            total_score=-100,
        )
        clamped = scorer.recalculate(negative_sum)
        self.assertEqual(clamped.total_score, 0)

    def test_mock_end_to_end_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "infra_radar.db"
            out_path = Path(tmpdir) / "jobs.json"
            stats = run_pipeline(mock=True, db_path=db_path, export_path=out_path)

            self.assertEqual(stats["fetched"], 5)
            self.assertEqual(stats["dropped_small_building"], 1)
            self.assertEqual(stats["dropped_low_score"], 1)
            self.assertEqual(stats["saved"], 3)
            self.assertTrue(db_path.exists())
            self.assertTrue(out_path.exists())

            payload = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["summary"]["open_count"], 3)
            self.assertEqual(payload["summary"]["closed_count"], 1)
            self.assertEqual(payload["summary"]["recommended_count"], 3)

            # 의도적 오차(99)가 97로 교정되었는지 확인
            idc_job = next(j for j in payload["open_jobs"] if j["source_job_id"] == "MOCK-IDC-01")
            self.assertEqual(idc_job["total_score"], 97)

            # 재공고 케이스 확인
            rnd_job = next(j for j in payload["open_jobs"] if j["source_job_id"] == "MOCK-RND-05")
            self.assertEqual(rnd_job["series"]["repost_count"], 1)
            self.assertEqual(len(rnd_job["series"]["history"]), 2)


if __name__ == "__main__":
    unittest.main()
