# Crawl Health Guard, 연속 2회 미노출 마감 전환, 재공고 그룹핑 및 JSON 내보내기를 검증한다.

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.pipeline.lifecycle import LifecycleManager
from src.storage.db import Database
from src.storage.exporter import export_jobs_json


class TestLifecycleAndExporter(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test.db"
        self.export_path = Path(self.tmpdir.name) / "jobs.json"
        self.db = Database(self.db_path)
        self.lifecycle = LifecycleManager(self.db, miss_count_to_close=2)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _record(
        self,
        source: str,
        source_job_id: str,
        *,
        company: str = "에스텍시스템",
        title: str = "판교 IDC 기계설비 엔지니어",
        address: str = "경기도 성남시 분당구 판교역로 100",
        role_focus: str = "MECHANICAL_HVAC",
        posted_at: str = "2026-12-01T00:00:00+00:00",
        seen_at: str = "2026-12-10T00:00:00+00:00",
        score: int = 90,
        status: str = "open",
        closed_at: str | None = None,
    ) -> str:
        return self.lifecycle.record_seen_job(
            source=source,
            source_job_id=source_job_id,
            company_name=company,
            title=title,
            work_address=address,
            work_type="4조2교대",
            employment_type="정규직",
            salary_raw="월 330만원",
            posted_at=posted_at,
            deadline_raw="채용시 마감",
            building_area_sqm=45000.0,
            building_main_purpose="방송통신시설",
            building_lookup_status="success",
            total_score=score,
            llm_analysis={
                "facility_tier": "IDC",
                "role_focus": role_focus,
                "entry_level_ok": True,
                "shift_type": "4조2교대",
                "total_score": score,
            },
            url=f"https://example.com/{source}/{source_job_id}",
            role_focus=role_focus,
            seen_at=seen_at,
            status=status,
            closed_at=closed_at,
        )

    def test_crawl_health_guard_prevents_false_close(self) -> None:
        self._record("jobkorea", "100")

        # 크롤링 실패 시 miss_count 증가 금지
        res_failed = self.lifecycle.process_missing_jobs(
            source="jobkorea",
            seen_job_ids=set(),
            crawl_status="failed",
            fetched_count=0,
        )
        self.assertEqual(res_failed["guarded"], 1)
        job = self.db.get_job("jobkorea_100")
        assert job is not None
        self.assertEqual(job["miss_count"], 0)
        self.assertEqual(job["status"], "open")

        # success여도 수집 건수가 0건이면 miss_count 증가 금지
        res_empty = self.lifecycle.process_missing_jobs(
            source="jobkorea",
            seen_job_ids=set(),
            crawl_status="success",
            fetched_count=0,
        )
        self.assertEqual(res_empty["guarded"], 1)
        job = self.db.get_job("jobkorea_100")
        assert job is not None
        self.assertEqual(job["miss_count"], 0)
        self.assertEqual(job["status"], "open")

    def test_two_consecutive_misses_close_and_reopen_on_reappear(self) -> None:
        self._record("saramin", "200", seen_at="2026-12-10T00:00:00+00:00")

        # 1회 미노출: open 유지, miss_count == 1
        self.lifecycle.process_missing_jobs(
            source="saramin",
            seen_job_ids={"saramin_other"},
            crawl_status="success",
            fetched_count=5,
        )
        job = self.db.get_job("saramin_200")
        assert job is not None
        self.assertEqual(job["miss_count"], 1)
        self.assertEqual(job["status"], "open")
        self.assertIsNone(job["closed_at"])

        # 2회 연속 미노출: closed 전환 및 closed_at = last_seen_at
        self.lifecycle.process_missing_jobs(
            source="saramin",
            seen_job_ids={"saramin_other"},
            crawl_status="success",
            fetched_count=5,
        )
        job = self.db.get_job("saramin_200")
        assert job is not None
        self.assertEqual(job["miss_count"], 2)
        self.assertEqual(job["status"], "closed")
        self.assertEqual(job["closed_at"], "2026-12-10T00:00:00+00:00")

        # 재노출 시 open 복구 및 miss_count 초기화
        self._record("saramin", "200", seen_at="2026-12-12T00:00:00+00:00")
        job = self.db.get_job("saramin_200")
        assert job is not None
        self.assertEqual(job["status"], "open")
        self.assertEqual(job["miss_count"], 0)
        self.assertIsNone(job["closed_at"])

    def test_repost_grouping_and_avg_open_days(self) -> None:
        key1 = self._record(
            "jobkorea",
            "301",
            posted_at="2026-11-01T00:00:00+00:00",
            seen_at="2026-11-11T00:00:00+00:00",
            status="closed",
            closed_at="2026-11-11T00:00:00+00:00",
        )
        key2 = self._record(
            "jobkorea",
            "302",
            company="(주)에스텍시스템",
            posted_at="2026-12-01T00:00:00+00:00",
            seen_at="2026-12-21T00:00:00+00:00",
            status="open",
        )
        self.assertEqual(key1, key2)

        series = self.db.get_job_series(key1)
        assert series is not None
        self.assertEqual(series["repost_count"], 1)
        self.assertEqual(series["avg_open_days"], 15.0)

        payload = export_jobs_json(self.db, self.export_path)
        self.assertEqual(payload["summary"]["open_count"], 1)
        self.assertEqual(payload["summary"]["closed_count"], 1)
        self.assertEqual(payload["summary"]["recommended_count"], 1)
        self.assertEqual(len(payload["open_jobs"][0]["series"]["history"]), 2)

        written = json.loads(self.export_path.read_text(encoding="utf-8"))
        self.assertEqual(written["open_jobs"][0]["id"], "jobkorea_302")


if __name__ == "__main__":
    unittest.main()
