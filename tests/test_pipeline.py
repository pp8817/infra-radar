# 건축물대장 컷오프/폴백, 선별 Vision 규칙, scorer 산술 재계산 및 --mock E2E 파이프라인을 검증한다.

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config_loader import load_companies_config, load_keywords_config
from src.crawlers.base import is_target_region
from src.crawlers.saramin import SaraminCrawler
from src.enrichers.building_api import BuildingEnricher
from src.enrichers.llm_analyzer import DailyQuotaExhaustedError, GeminiAnalyzer
from src.main import build_search_queries, run_pipeline
from src.models import BuildingSpec, CrawlResult, LLMAnalysisResult, RawJob, ScoreBreakdown
from src.pipeline.scorer import JobScorer
from src.storage.db import Database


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

        # oem_cs / idc / utility_vendor 예외 트랙은 건축물대장 조회 및 컷오프 면제
        for exempt_type in ("oem_cs", "idc", "utility_vendor"):
            spec = enricher.lookup(
                RawJob(source="jobkorea", source_job_id="ex1", company_name="FST", title="Chiller CS"),
                site_type=exempt_type,
            )
            self.assertEqual(spec.building_lookup_status, "skipped")
            drop, _ = enricher.should_drop_small_building(small_office, site_type=exempt_type)
            self.assertFalse(drop)

        # 트랙 기반 우회: MEP_OM/MFG_UTILITY/IDC_CRITICAL는 우회, FM_BRIDGE만 연면적 컷오프 적용
        for bypass_track in ("MEP_OM", "MFG_UTILITY", "IDC_CRITICAL"):
            spec = enricher.lookup(
                RawJob(source="saramin", source_job_id="tr1", company_name="트레인", title="성능점검"),
                site_type="fm_small",
                track=bypass_track,
            )
            self.assertEqual(spec.building_lookup_status, "skipped")
            drop, _ = enricher.should_drop_small_building(small_office, site_type="fm_small", track=bypass_track)
            self.assertFalse(drop)

        drop_fm, _ = enricher.should_drop_small_building(small_office, site_type="fm_small", track="FM_BRIDGE")
        self.assertTrue(drop_fm)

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

        # 주야비 교대는 bridge로 보정되고 40점 이상이면 저장 허용
        bridge_job = RawJob(
            source="saramin",
            source_job_id="br1",
            company_name="맥서브",
            title="대형 사옥 기전 기사 (주야비)",
            work_type="주야비",
        )
        bridge_res = scorer.recalculate(
            LLMAnalysisResult(
                score_breakdown=ScoreBreakdown(facility=25, equipment=15, entry_fit=10, shift=3, location=0, penalty=-10),
                shift_tier="preferred",
            ),
            job=bridge_job,
            site_type="fm_large",
        )
        self.assertEqual(bridge_res.shift_tier, "bridge")
        self.assertEqual(bridge_res.total_score, 43)
        self.assertTrue(scorer.should_save(bridge_res))

        # oem_cs + 전공/영어 허들은 stretch_oem_bms로 보정
        stretch_res = scorer.recalculate(
            LLMAnalysisResult(
                score_breakdown=ScoreBreakdown(facility=35, equipment=20, entry_fit=-10, shift=10, location=5, penalty=0),
                barrier_flags=["business_english"],
            ),
            site_type="oem_cs",
        )
        self.assertEqual(stretch_res.entry_bucket, "stretch_oem_bms")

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

    def test_is_target_region_pre_filter(self) -> None:
        self.assertTrue(is_target_region("경기 화성시 동탄"))
        self.assertTrue(is_target_region("경기 성남시 분당구"))
        self.assertTrue(is_target_region("서울 강남구"))
        self.assertTrue(is_target_region("서울 영등포구"))
        self.assertTrue(is_target_region(""))  # 지역 정보 불명확 시 누락 방지
        self.assertFalse(is_target_region("충북 음성군"))
        self.assertFalse(is_target_region("전남광주 화순군"))
        self.assertFalse(is_target_region("서울 광진구"))
        self.assertFalse(is_target_region("부산 해운대구"))

    def test_gemini_exponential_backoff_retries_on_503(self) -> None:
        analyzer = GeminiAnalyzer(
            api_key="dummy-key",
            max_retries=3,
            backoff_base_seconds=1.0,
            backoff_max_seconds=10.0,
        )
        calls = {"count": 0}
        expected = LLMAnalysisResult(total_score=88, one_line_summary="ok")

        class FakeModels:
            def generate_content(self, **_kwargs):
                calls["count"] += 1
                if calls["count"] < 3:
                    raise RuntimeError("503 UNAVAILABLE: high demand")
                return types.SimpleNamespace(parsed=expected, text="")

        class FakeClient:
            def __init__(self, api_key: str) -> None:
                self.models = FakeModels()

        fake_genai = types.ModuleType("google.genai")
        fake_genai.Client = FakeClient
        fake_genai_types = types.ModuleType("google.genai.types")
        fake_genai_types.GenerateContentConfig = lambda **kwargs: kwargs
        fake_genai_types.Part = types.SimpleNamespace(from_bytes=lambda **kwargs: kwargs)
        fake_genai.types = fake_genai_types
        fake_google = types.ModuleType("google")
        fake_google.genai = fake_genai

        job = RawJob(
            source="jobkorea",
            source_job_id="retry-1",
            company_name="테스트",
            title="판교 IDC 기계설비",
            content_text="담당업무: 항온항습기 운영 " * 20,
        )
        sleep_calls: list[float] = []
        with (
            patch.dict(
                sys.modules,
                {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_genai_types},
            ),
            patch("src.enrichers.llm_analyzer.time.sleep", side_effect=lambda s: sleep_calls.append(s)),
            patch("src.enrichers.llm_analyzer.random.uniform", return_value=0.0),
        ):
            res = analyzer.analyze(job, BuildingSpec())

        self.assertEqual(calls["count"], 3)
        self.assertEqual(sleep_calls, [1.0, 2.0])
        self.assertEqual(res.one_line_summary, "ok")

    def test_gemini_halts_immediately_on_daily_quota_error(self) -> None:
        analyzer = GeminiAnalyzer(api_key="dummy-key", max_retries=3, backoff_base_seconds=1.0)
        calls = {"count": 0}

        class FakeModels:
            def generate_content(self, **_kwargs):
                calls["count"] += 1
                raise RuntimeError("429 RESOURCE_EXHAUSTED: GenerateRequestsPerDayPerProjectPerModel-FreeTier limit 500")

        class FakeClient:
            def __init__(self, api_key: str) -> None:
                self.models = FakeModels()

        fake_genai = types.ModuleType("google.genai")
        fake_genai.Client = FakeClient
        fake_genai_types = types.ModuleType("google.genai.types")
        fake_genai_types.GenerateContentConfig = lambda **kwargs: kwargs
        fake_genai_types.Part = types.SimpleNamespace(from_bytes=lambda **kwargs: kwargs)
        fake_genai.types = fake_genai_types
        fake_google = types.ModuleType("google")
        fake_google.genai = fake_genai

        job = RawJob(
            source="saramin",
            source_job_id="quota-1",
            company_name="테스트",
            title="판교 IDC 기계설비",
            content_text="담당업무: 항온항습기 운영 " * 20,
        )
        sleep_calls: list[float] = []
        with (
            patch.dict(
                sys.modules,
                {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_genai_types},
            ),
            patch("src.enrichers.llm_analyzer.time.sleep", side_effect=lambda s: sleep_calls.append(s)),
        ):
            with self.assertRaises(DailyQuotaExhaustedError):
                analyzer.analyze(job, BuildingSpec())

        self.assertEqual(calls["count"], 1)
        self.assertEqual(sleep_calls, [])

    def test_pipeline_reuses_cached_analysis_for_existing_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache.db"
            out_path = Path(tmpdir) / "jobs.json"
            db = Database(db_path)
            db.upsert_job_series("k1", "에스텍시스템", "분당구", "mechanical_hvac")
            db.upsert_job(
                {
                    "id": "jobkorea_CACHED-1",
                    "source": "jobkorea",
                    "source_job_id": "CACHED-1",
                    "dedup_key": "k1",
                    "company_name": "에스텍시스템",
                    "title": "판교 IDC 기계설비",
                    "work_address": "경기도 성남시 분당구 판교역로 240",
                    "status": "open",
                    "miss_count": 1,
                    "first_seen_at": "2026-12-20T00:00:00+00:00",
                    "last_seen_at": "2026-12-29T00:00:00+00:00",
                    "building_lookup_status": "success",
                    "total_score": 88,
                    "llm_analysis_json": {"role_focus": "MECHANICAL_HVAC", "total_score": 88},
                    "url": "https://example.com/1",
                }
            )
            cached_job = RawJob(
                source="jobkorea",
                source_job_id="CACHED-1",
                company_name="에스텍시스템",
                title="판교 IDC 기계설비",
                work_address="경기도 성남시 분당구 판교역로 240",
                content_text="담당업무: 항온항습기",
            )
            with (
                patch("src.main.JobkoreaCrawler.crawl", return_value=CrawlResult(source="jobkorea", status="success", jobs=[cached_job])),
                patch("src.main.SaraminCrawler.crawl", return_value=CrawlResult(source="saramin", status="success", jobs=[])),
                patch("src.main.GeminiAnalyzer.analyze", side_effect=AssertionError("LLM must not be called for cached job")),
            ):
                stats = run_pipeline(mock=False, db_path=db_path, export_path=out_path)

            self.assertEqual(stats["reused_cached"], 1)
            self.assertEqual(stats["llm_errors"], 0)
            updated = db.get_job("jobkorea_CACHED-1")
            assert updated is not None
            self.assertEqual(updated["miss_count"], 0)

    def test_hybrid_search_queries_combine_companies_and_high_purity_keywords(self) -> None:
        companies_cfg = load_companies_config()
        keywords_cfg = load_keywords_config()
        queries = build_search_queries(companies_cfg, keywords_cfg)
        for expected in (
            "에스앤아이코퍼레이션",
            "KT에스테이트",
            "존슨콘트롤즈",
            "한화63시티",
            "자이에스앤디",
            "Equinix",
            "윈팩",
            "FST 칠러",
            "GST CS",
            "슈나이더 일렉트릭",
            "Schneider BMS",
            "BEMS",
            "EPMS",
            "LG CNS 데이터센터",
            "KT클라우드 데이터센터",
            "서브원 설비",
            "CBRE 시설관리",
            "JLL 시설관리",
            "에스텍시스템 시설",
            "아스타아이비에스 설비",
            "삼구아이앤씨 유틸리티",
            "프로에스콤 시설",
            "Chiller",
            "TCU",
            "HVAC",
            "공조냉동",
            "데이터센터",
            "UPS",
        ):
            self.assertIn(expected, queries)
        self.assertNotIn("LG CNS", queries)
        self.assertNotIn("에스텍시스템", queries)
        self.assertNotIn("시설관리", queries)
        self.assertNotIn("건물관리", queries)
        self.assertEqual(len(queries), len(set(queries)))

    def test_saramin_circuit_breaker_stops_after_3_consecutive_timeouts(self) -> None:
        import httpx

        crawler = SaraminCrawler(max_pages_per_keyword=2, max_consecutive_timeouts=3, timeout_ms=20000)
        attempts = {"count": 0}

        class FakeClient:
            def __init__(self, **_kwargs) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def get(self, *_args, **_kwargs):
                attempts["count"] += 1
                raise httpx.ReadTimeout("timed out")

        with patch("src.crawlers.saramin.httpx.Client", FakeClient):
            res = crawler.crawl(["q1", "q2", "q3", "q4"])

        self.assertEqual(attempts["count"], 3)
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.jobs, [])

    def test_pending_jobs_lifo_drain_and_rejected_cache_ttl(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "queue.db"
            out_path = Path(tmpdir) / "jobs.json"
            db = Database(db_path)

            # 1) 30일 지난 rejected_jobs는 TTL 정리 대상, 최근 건은 유지
            db.record_rejected_job("saramin_OLD", 10, "old", evaluated_at="2026-10-01T00:00:00+00:00")
            db.record_rejected_job("saramin_FRESH", 20, "fresh")
            purged = db.purge_expired_rejected_jobs(ttl_days=30)
            self.assertEqual(purged, 1)
            self.assertFalse(db.is_rejected_job("saramin_OLD"))
            self.assertTrue(db.is_rejected_job("saramin_FRESH"))
            self.assertEqual(db.get_rejected_source_job_ids("saramin"), {"FRESH"})

            # 2) 1회차: quota_exhausted 발생 시 공고가 버려지지 않고 pending_jobs에 적재
            j_old = RawJob(
                source="saramin",
                source_job_id="P-OLD",
                company_name="에스앤아이코퍼레이션",
                title="판교 IDC 시설관리",
                work_address="경기 성남시 분당구",
                posted_at="2026-12-20T00:00:00+00:00",
                content_text="담당업무: 항온항습기 UPS",
            )
            j_new = RawJob(
                source="saramin",
                source_job_id="P-NEW",
                company_name="FST",
                title="화성 Chiller CS엔지니어",
                work_address="경기 화성시 동탄",
                posted_at="2026-12-30T00:00:00+00:00",
                content_text="담당업무: 칠러 Set-up 트러블슈팅",
            )
            with (
                patch("src.main.JobkoreaCrawler.crawl", return_value=CrawlResult(source="jobkorea", status="success", jobs=[])),
                patch("src.main.SaraminCrawler.crawl", return_value=CrawlResult(source="saramin", status="success", jobs=[j_old, j_new])),
                patch("src.main.Work24Crawler.crawl", return_value=CrawlResult(source="work24", status="success", jobs=[])),
                patch("src.main.GeminiAnalyzer.analyze", side_effect=DailyQuotaExhaustedError("429 RPD")),
            ):
                s1 = run_pipeline(mock=False, db_path=db_path, export_path=out_path)

            self.assertTrue(s1["quota_exhausted"])
            self.assertEqual(s1["queued_pending"], 2)
            self.assertEqual(db.count_pending_jobs(), 2)

            # 3) 2회차: 크롤링이 0건이어도 pending_jobs를 최신순(P-NEW -> P-OLD)으로 꺼내 채점
            #    P-NEW는 통과(85점), P-OLD는 탈락(20점 -> rejected_jobs 기록)
            call_order: list[str] = []

            def fake_analyze(job, _spec, **_kwargs):
                call_order.append(job.source_job_id)
                if job.source_job_id == "P-NEW":
                    return LLMAnalysisResult(
                        score_breakdown=ScoreBreakdown(facility=35, equipment=25, entry_fit=10, shift=10, location=5, penalty=0),
                        entry_bucket="tier1_cs_idc",
                    )
                return LLMAnalysisResult(
                    score_breakdown=ScoreBreakdown(facility=10, equipment=10, entry_fit=0, shift=0, location=0, penalty=0),
                )

            with (
                patch("src.main.JobkoreaCrawler.crawl", return_value=CrawlResult(source="jobkorea", status="success", jobs=[])),
                patch("src.main.SaraminCrawler.crawl", return_value=CrawlResult(source="saramin", status="success", jobs=[])),
                patch("src.main.Work24Crawler.crawl", return_value=CrawlResult(source="work24", status="success", jobs=[])),
                patch("src.main.GeminiAnalyzer.analyze", side_effect=fake_analyze),
            ):
                s2 = run_pipeline(mock=False, db_path=db_path, export_path=out_path)

            self.assertEqual(call_order, ["P-NEW", "P-OLD"])
            self.assertEqual(s2["drained_pending"], 1)
            self.assertEqual(db.count_pending_jobs(), 0)
            self.assertIsNotNone(db.get_job("saramin_P-NEW"))
            self.assertTrue(db.is_rejected_job("saramin_P-OLD"))

            # 4) 3회차: 이미 탈락 기록된 P-OLD가 다시 올라와도 LLM을 재호출하지 않음
            with (
                patch("src.main.JobkoreaCrawler.crawl", return_value=CrawlResult(source="jobkorea", status="success", jobs=[])),
                patch("src.main.SaraminCrawler.crawl", return_value=CrawlResult(source="saramin", status="success", jobs=[j_old])),
                patch("src.main.Work24Crawler.crawl", return_value=CrawlResult(source="work24", status="success", jobs=[])),
                patch("src.main.GeminiAnalyzer.analyze", side_effect=AssertionError("Must not re-evaluate rejected job")),
            ):
                s3 = run_pipeline(mock=False, db_path=db_path, export_path=out_path)

            self.assertEqual(s3["reused_rejected"], 1)


if __name__ == "__main__":
    unittest.main()
