# 1단계 하드 블랙리스트 필터링 규칙을 검증하는 단위 테스트다.

from __future__ import annotations

import unittest

from src.models import RawJob
from src.pipeline.filter import HardBlacklistFilter


class TestHardBlacklistFilter(unittest.TestCase):
    def setUp(self) -> None:
        self.flt = HardBlacklistFilter()

    def _make_job(self, title: str, content_text: str = "", work_type: str = "") -> RawJob:
        return RawJob(
            source="jobkorea",
            source_job_id="1",
            company_name="테스트FM",
            title=title,
            content_text=content_text,
            work_type=work_type,
        )

    def test_drops_avoid_site(self) -> None:
        job = self._make_job("스타필드 하남 시설관리 채용", "공조냉동 유지보수")
        res = self.flt.evaluate(job)
        self.assertFalse(res.passed)
        self.assertIn("스타필드", res.matched_keyword)

    def test_drops_avoid_role(self) -> None:
        job = self._make_job("빌딩 영선 전담 및 주차관리 모집", "시설 보조")
        res = self.flt.evaluate(job)
        self.assertFalse(res.passed)

    def test_drops_avoid_shift(self) -> None:
        job = self._make_job("오피스 설비 담당", "근무형태 확인", work_type="24시간 격일")
        res = self.flt.evaluate(job)
        self.assertFalse(res.passed)

    def test_allows_welfare_hotel_resort_in_content(self) -> None:
        job = self._make_job(
            "판교 IDC 기계·공조 설비 엔지니어",
            "담당업무: 항온항습기 및 터보냉동기 운영. 복리후생: 제휴 호텔·리조트 할인, 기숙사 오피스텔 제공.",
        )
        res = self.flt.evaluate(job)
        self.assertTrue(res.passed)

    def test_keeps_construction_keyword_for_llm_review(self) -> None:
        job = self._make_job("판교 IDC 기계설비 엔지니어", "유지보수 및 설비 개선 공사 입회")
        res = self.flt.evaluate(job)
        self.assertTrue(res.passed)
        self.assertIn("공사", res.soft_review_hits)


if __name__ == "__main__":
    unittest.main()
