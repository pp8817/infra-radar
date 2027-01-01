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

    def test_drops_dispatch_and_outsourcing_company(self) -> None:
        dispatch_job = RawJob(
            source="saramin",
            source_job_id="d1",
            company_name="에스텍시스템",
            title="데이터센터 설비 기사",
            employment_type="파견직",
        )
        self.assertFalse(self.flt.evaluate(dispatch_job).passed)

        # 프로에스콤은 1축 포함 대상이므로 시설 직무는 통과해야 한다.
        proescom = self.flt.evaluate_card(
            title="대형 사옥 시설 설비 기사",
            company_name="(주)프로에스콤",
            employment_type="정규직",
        )
        self.assertTrue(proescom.passed)

    def test_drops_battery_ev_firmware_but_allows_chiller_setup_cs(self) -> None:
        for title in ("이차전지 배터리 공정 설비", "EV 충전기 펌웨어 개발", "임베디드 제어기"):
            res = self.flt.evaluate_card(title=title, company_name="테스트")
            self.assertFalse(res.passed, msg=title)

        for title in ("반도체 Chiller CS엔지니어 신입", "칠러 Set-up 및 셋업 유지보수"):
            res = self.flt.evaluate_card(title=title, company_name="FST")
            self.assertTrue(res.passed, msg=title)

    def test_classify_site_type_and_priority_tags(self) -> None:
        cs_job = self._make_job("FST 반도체 Chiller Set-up CS엔지니어", "TCU 시운전 및 트러블슈팅")
        self.assertEqual(self.flt.classify_site_type(cs_job), "oem_cs")
        tags = self.flt.extract_priority_tags(cs_job)
        self.assertIn("Chiller", tags)
        self.assertIn("TCU", tags)
        self.assertIn("시운전", tags)

        idc_job = self._make_job("Equinix 데이터센터 설비 운영", "UPS 발전기 점검")
        self.assertEqual(self.flt.classify_site_type(idc_job), "idc")

        bms_job = self._make_job("Schneider BMS/EPMS 주니어", "DDC 자동제어 기숙사 제공")
        self.assertEqual(self.flt.classify_site_type(bms_job), "utility_vendor")
        self.assertTrue(self.flt.has_relocation_support(bms_job))

        jisan_job = self._make_job("동탄 지식산업센터 시설관리 기사", "중앙공조 운전")
        self.assertEqual(self.flt.classify_site_type(jisan_job), "fm_knowledgesic")

        winpac_job = self._make_job("윈팩 유틸리티 공무 설비", "압축기 수처리 냉각탑 운영")
        self.assertEqual(self.flt.classify_site_type(winpac_job), "utility_vendor")
        wtags = self.flt.extract_priority_tags(winpac_job)
        for expected in ("압축기", "수처리", "냉각탑", "공무"):
            self.assertIn(expected, wtags)

    def test_classify_track_and_drop_elevator(self) -> None:
        self.assertEqual(
            self.flt.classify_track(self._make_job("KT클라우드 데이터센터 운영", "ALTS CTTS UPS 점검")),
            "IDC_CRITICAL",
        )
        self.assertEqual(
            self.flt.classify_track(self._make_job("트레인 칠러 냉동기 서비스", "기계설비 성능점검 TAB")),
            "MEP_OM",
        )
        self.assertEqual(
            self.flt.classify_track(self._make_job("화성 공장 유틸리티 설비보전", "압축공기 냉각수")),
            "MFG_UTILITY",
        )
        self.assertEqual(
            self.flt.classify_track(self._make_job("에스앤아이코퍼레이션 사옥 시설기사", "일반 기전 운영")),
            "FM_BRIDGE",
        )
        self.assertFalse(self.flt.evaluate_card(title="승강기 유지보수 기사 모집", company_name="테스트").passed)

    def test_evaluate_card_ignore_keywords_prevents_welfare_false_positive(self) -> None:
        res = self.flt.evaluate_card(
            title="판교 IDC 설비엔지니어 / 무료 주차 지원 / 보안구역 출입",
            company_name="에스텍시스템",
            ignore_keywords={"주차", "안내", "보안"},
        )
        self.assertTrue(res.passed)

    def test_passes_llm_whitelist_gate(self) -> None:
        facility_job = self._make_job("LG CNS 데이터센터 운영", "항온항습기 및 UPS 유지보수")
        self.assertTrue(self.flt.passes_llm_whitelist(facility_job))

        non_facility_job = self._make_job("LG CNS 클라우드 프론트엔드 개발자", "React, TypeScript 개발 및 운영")
        self.assertFalse(self.flt.passes_llm_whitelist(non_facility_job))


if __name__ == "__main__":
    unittest.main()
