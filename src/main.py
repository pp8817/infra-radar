# Infra-Radar Archive 전체 파이프라인(크롤링→필터→건물API→LLM→채점→DB→JSON 내보내기) 엔트리포인트다.

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from src.config_loader import (
    DEFAULT_DB_PATH,
    DEFAULT_EXPORT_PATH,
    load_companies_config,
    load_keywords_config,
    load_scoring_config,
)
from src.crawlers.base import is_target_region
from src.crawlers.jobkorea import JobkoreaCrawler
from src.crawlers.saramin import SaraminCrawler
from src.crawlers.work24 import Work24Crawler
from src.enrichers.building_api import BYPASS_TRACKS, EXEMPT_SITE_TYPES, BuildingEnricher
from src.enrichers.llm_analyzer import DailyQuotaExhaustedError, GeminiAnalyzer
from src.models import BuildingSpec, CrawlResult, LLMAnalysisResult, RawJob, ScoreBreakdown
from src.pipeline.filter import HardBlacklistFilter
from src.pipeline.lifecycle import LifecycleManager
from src.pipeline.scorer import JobScorer
from src.storage.db import Database
from src.storage.exporter import export_jobs_json

logger = logging.getLogger("infra_radar")


def build_mock_dataset() -> tuple[list[dict[str, Any]], list[CrawlResult], dict[str, BuildingSpec], dict[str, LLMAnalysisResult]]:
    """API 키나 실제 크롤링 없이 전체 파이프라인을 검증하기 위한 샘플 공고 5건(재공고 이력 1건 포함)을 생성한다."""
    historical_closed = [
        {
            "source": "saramin",
            "source_job_id": "MOCK-RND-OLD",
            "company_name": "에스앤아이코퍼레이션",
            "title": "[화성 동탄] 대기업 R&D센터 기계설비 유틸리티 운영 (마감 회차)",
            "work_address": "경기도 화성시 동탄대로 123",
            "work_type": "3조2교대",
            "employment_type": "계약직",
            "salary_raw": "월 310만원 (교대수당 포함)",
            "posted_at": "2026-11-10T00:00:00+00:00",
            "deadline_raw": "2026-11-24",
            "seen_at": "2026-11-24T00:00:00+00:00",
            "closed_at": "2026-11-24T00:00:00+00:00",
            "status": "closed",
            "building_area_sqm": 62000.0,
            "building_main_purpose": "교육연구시설",
            "building_lookup_status": "success",
            "total_score": 82,
            "role_focus": "MECHANICAL_HVAC",
            "url": "https://www.saramin.co.kr/zf_user/jobs/relay/view?rec_idx=MOCK-RND-OLD",
            "llm_analysis": LLMAnalysisResult(
                facility_tier="RND_UTILITY",
                role_focus="MECHANICAL_HVAC",
                entry_level_ok=True,
                requires_engineer_license=False,
                shift_type="3조2교대",
                key_equipments=["터보냉동기", "중앙공조(AHU)", "보일러/열원"],
                required_certs=["신입/경력무관"],
                preferred_certs=["공조냉동기계산업기사", "전기기능사"],
                salary_summary="월 310만원 / 교대수당 포함",
                risk_flags=["계약직 12개월 후 평가 전환"],
                one_line_summary="화성 동탄 대기업 R&D센터 기계설비 3조2교대 이전 모집 회차",
                score_breakdown=ScoreBreakdown(facility=25, equipment=25, entry_fit=15, shift=7, location=10, penalty=0),
                total_score=82,
            ).model_dump(),
        }
    ]

    mock_jobs = [
        # 1. 판교 대형 IDC 추천 케이스
        RawJob(
            source="jobkorea",
            source_job_id="MOCK-IDC-01",
            company_name="에스텍시스템",
            title="[판교 IDC] 데이터센터 기계·공조 설비 엔지니어 신입 채용",
            work_address="경기도 성남시 분당구 판교역로 240",
            work_type="4조2교대",
            employment_type="정규직",
            salary_raw="월 340만원 수준 (교대수당 포함)",
            posted_at="2026-12-18T00:00:00+00:00",
            deadline_raw="채용시 마감",
            content_text=(
                "담당업무: 판교 대형 IDC 내 항온항습기, 터보냉동기, 냉각탑, BMS/DCIM 감시 및 예방정비. "
                "자격요건: 신입 및 경력무관. 공조냉동기계기능사/산업기사, 전기기능사, 기계설비유지관리자 우대. "
                "근무형태: 4조2교대."
            ),
            url="https://www.jobkorea.co.kr/Recruit/GI_Read/MOCK-IDC-01",
        ),
        # 2. 분당 대학병원 추천 케이스 (API 폴백 + 화이트리스트 통과)
        RawJob(
            source="saramin",
            source_job_id="MOCK-HOSP-02",
            company_name="한화63시티",
            title="분당서울대병원 기계·열원 설비 운영(신입/경력무관)",
            work_address="경기도 성남시 분당구 구미로 173번길 일대",
            work_type="3조2교대",
            employment_type="정규직",
            salary_raw="연봉 3,800만원",
            posted_at="2026-12-20T00:00:00+00:00",
            deadline_raw="2027-01-10",
            content_text=(
                "담당업무: 대학병원 중앙공조(AHU), 흡수식냉온수기, 보일러 열원설비 운전 및 유지보수. "
                "일부 설비 개선 공사 입회 포함. 자격요건: 신입 가능, 공조냉동기계산업기사 및 전기기능사 우대."
            ),
            url="https://www.saramin.co.kr/zf_user/jobs/relay/view?rec_idx=MOCK-HOSP-02",
        ),
        # 3. 강남 소규모 빌딩 컷오프 탈락 케이스
        RawJob(
            source="jobkorea",
            source_job_id="MOCK-SMALL-03",
            company_name="소형빌딩관리",
            title="강남구 역삼동 일반 오피스 시설관리 신입",
            work_address="서울 강남구 테헤란로 100",
            work_type="주간",
            employment_type="계약직",
            salary_raw="월 250만원",
            posted_at="2026-12-21T00:00:00+00:00",
            deadline_raw="2027-01-05",
            content_text="담당업무: 일반 업무시설 시설 점검. 자격요건: 경력무관.",
            url="https://www.jobkorea.co.kr/Recruit/GI_Read/MOCK-SMALL-03",
        ),
        # 4. 수원 순수 전기직 감점 탈락 케이스
        RawJob(
            source="saramin",
            source_job_id="MOCK-ELEC-04",
            company_name="한국전기용역",
            title="수원 업무시설 전기 설비 운영 (특고압·수배전반 전담)",
            work_address="경기도 수원시 영통구 광교로 50",
            work_type="3조2교대",
            employment_type="정규직",
            salary_raw="월 290만원",
            posted_at="2026-12-22T00:00:00+00:00",
            deadline_raw="채용시 마감",
            content_text=(
                "담당업무: 수배전반, 특고압 변압기, UPS 점검 전담. 기계·공조 업무 없음. "
                "자격요건: 전기기사 필수, 관련 경력 3년 이상 필수."
            ),
            url="https://www.saramin.co.kr/zf_user/jobs/relay/view?rec_idx=MOCK-ELEC-04",
        ),
        # 5. 화성 대기업 R&D 유틸리티 재공고 케이스 (동일 dedup_key)
        RawJob(
            source="saramin",
            source_job_id="MOCK-RND-05",
            company_name="에스앤아이코퍼레이션",
            title="[화성 동탄] 대기업 R&D센터 기계설비 유틸리티 운영 신입",
            work_address="경기도 화성시 동탄대로 123",
            work_type="3조2교대",
            employment_type="계약직",
            salary_raw="월 320만원 (교대수당 포함)",
            posted_at="2026-12-19T00:00:00+00:00",
            deadline_raw="채용시 마감",
            content_text=(
                "담당업무: 대기업 R&D센터 클린룸/유틸리티 터보냉동기, 중앙공조(AHU), 보일러 열원 운영. "
                "자격요건: 신입 및 경력무관, 공조냉동기계산업기사/전기기능사 우대."
            ),
            url="https://www.saramin.co.kr/zf_user/jobs/relay/view?rec_idx=MOCK-RND-05",
        ),
    ]

    mock_buildings = {
        "MOCK-IDC-01": BuildingSpec(
            building_lookup_status="success",
            building_area_sqm=48500.0,
            building_main_purpose="방송통신시설",
            matched_whitelist=True,
            matched_whitelist_keyword="IDC",
        ),
        "MOCK-HOSP-02": BuildingSpec(
            building_lookup_status="fallback",
            building_area_sqm=None,
            building_main_purpose=None,
            matched_whitelist=True,
            matched_whitelist_keyword="분당서울대병원",
        ),
        "MOCK-SMALL-03": BuildingSpec(
            building_lookup_status="success",
            building_area_sqm=3200.0,
            building_main_purpose="업무시설",
            matched_whitelist=False,
        ),
        "MOCK-ELEC-04": BuildingSpec(
            building_lookup_status="success",
            building_area_sqm=18500.0,
            building_main_purpose="업무시설",
            matched_whitelist=False,
        ),
        "MOCK-RND-05": BuildingSpec(
            building_lookup_status="success",
            building_area_sqm=62000.0,
            building_main_purpose="교육연구시설",
            matched_whitelist=True,
            matched_whitelist_keyword="R&D센터",
        ),
    }

    # 일부 mock total_score에 의도적 산술 오차를 넣어 scorer.py 재계산 동작도 함께 확인한다.
    mock_analyses = {
        "MOCK-IDC-01": LLMAnalysisResult(
            facility_tier="IDC",
            role_focus="MECHANICAL_HVAC",
            entry_level_ok=True,
            requires_engineer_license=False,
            shift_type="4조2교대",
            key_equipments=["항온항습기", "터보냉동기", "냉각탑", "BMS/DCIM"],
            required_certs=["신입/경력무관"],
            preferred_certs=["공조냉동기계산업기사", "전기기능사", "기계설비유지관리자"],
            salary_summary="월 340만원 수준 / 교대수당 포함",
            risk_flags=[],
            one_line_summary="판교 대형 IDC 기계·공조 4조2교대 신입 진입 최상위 추천 공고",
            score_breakdown=ScoreBreakdown(facility=35, equipment=25, entry_fit=20, shift=10, location=7, penalty=0),
            total_score=99,  # 의도적 오차 -> scorer가 97로 교정
        ),
        "MOCK-HOSP-02": LLMAnalysisResult(
            facility_tier="HOSPITAL",
            role_focus="MECHANICAL_HVAC",
            entry_level_ok=True,
            requires_engineer_license=False,
            shift_type="3조2교대",
            key_equipments=["중앙공조(AHU)", "흡수식냉온수기", "보일러/열원"],
            required_certs=["신입 가능"],
            preferred_certs=["공조냉동기계산업기사", "전기기능사"],
            salary_summary="연봉 3,800만원 수준",
            risk_flags=["주소 일대 표기로 건축물대장 폴백(화이트리스트 통과)", "공사 입회 키워드 포함(운영 중심)"],
            one_line_summary="분당 대형 대학병원 열원·중앙공조 3조2교대 신입 가능 공고",
            score_breakdown=ScoreBreakdown(facility=30, equipment=25, entry_fit=20, shift=7, location=7, penalty=0),
            total_score=89,
        ),
        "MOCK-ELEC-04": LLMAnalysisResult(
            facility_tier="LARGE_OFFICE",
            role_focus="ELECTRICAL_ONLY",
            entry_level_ok=False,
            requires_engineer_license=True,
            shift_type="3조2교대",
            key_equipments=["수배전반", "특고압 변압기", "UPS"],
            required_certs=["전기기사 필수", "경력 3년 이상"],
            preferred_certs=[],
            salary_summary="월 290만원 수준",
            risk_flags=["순수 전기직(기계·공조 없음)", "전기기사 필수", "경력 3년 이상 필수"],
            one_line_summary="기계·공조 업무가 없는 순수 전기직 및 경력·기사 필수 공고",
            score_breakdown=ScoreBreakdown(facility=10, equipment=-20, entry_fit=-55, shift=7, location=10, penalty=0),
            total_score=10,  # 의도적 오차 -> scorer가 0으로 클램핑
        ),
        "MOCK-RND-05": LLMAnalysisResult(
            facility_tier="RND_UTILITY",
            role_focus="MECHANICAL_HVAC",
            entry_level_ok=True,
            requires_engineer_license=False,
            shift_type="3조2교대",
            key_equipments=["터보냉동기", "중앙공조(AHU)", "보일러/열원"],
            required_certs=["신입/경력무관"],
            preferred_certs=["공조냉동기계산업기사", "전기기능사"],
            salary_summary="월 320만원 / 교대수당 포함",
            risk_flags=["계약직 (과거 동일 현장 재공고 이력 있음)"],
            one_line_summary="화성 동탄 대기업 R&D 유틸리티 기계·공조 3조2교대 재공고",
            score_breakdown=ScoreBreakdown(facility=25, equipment=25, entry_fit=20, shift=7, location=10, penalty=0),
            total_score=87,
        ),
    }

    crawl_results = [
        CrawlResult(
            source="jobkorea",
            status="success",
            jobs=[j for j in mock_jobs if j.source == "jobkorea"],
        ),
        CrawlResult(
            source="saramin",
            status="success",
            jobs=[j for j in mock_jobs if j.source == "saramin"],
        ),
    ]
    return historical_closed, crawl_results, mock_buildings, mock_analyses


def build_search_queries(
    companies_cfg: dict[str, Any],
    keywords_cfg: dict[str, Any],
) -> list[str]:
    """2027 로드맵 3대 축(tracks) 기업/SI 검색어 + 고순도 키워드를 결합한다."""
    companies: list[str] = []
    tracks = companies_cfg.get("tracks")
    if isinstance(tracks, dict):
        for group_items in tracks.values():
            if isinstance(group_items, list):
                companies.extend(str(c).strip() for c in group_items if str(c).strip())
    else:
        companies.extend(str(c).strip() for c in companies_cfg.get("target_companies", []) if str(c).strip())

    high_purity = [
        str(k).strip()
        for k in (keywords_cfg.get("high_purity_keywords") or keywords_cfg.get("seed_keywords") or [])
        if str(k).strip()
    ]
    return list(dict.fromkeys([*companies, *high_purity]))


def run_pipeline(
    *,
    mock: bool = False,
    dry_run: bool = False,
    reanalyze: bool = False,
    db_path: str | Path = DEFAULT_DB_PATH,
    export_path: str | Path = DEFAULT_EXPORT_PATH,
) -> dict[str, Any]:
    load_dotenv()
    companies_cfg = load_companies_config()
    keywords_cfg = load_keywords_config()
    scoring_cfg = load_scoring_config()

    hard_filter = HardBlacklistFilter(keywords_cfg)
    building_enricher = BuildingEnricher(keywords_config=keywords_cfg, scoring_config=scoring_cfg)
    analyzer = GeminiAnalyzer(scoring_config=scoring_cfg)
    scorer = JobScorer(scoring_cfg)

    db = None if dry_run else Database(db_path)
    lifecycle = None if dry_run else LifecycleManager(
        db,
        miss_count_to_close=int(scoring_cfg.get("thresholds", {}).get("miss_count_to_close", 2)),
    )
    purged_rejected = 0
    if db is not None and not mock:
        purged_rejected = db.purge_expired_rejected_jobs(ttl_days=30)
        if purged_rejected:
            logger.info("만료된 rejected_jobs %d건 정리 완료 (30일 TTL)", purged_rejected)

    mock_buildings: dict[str, BuildingSpec] = {}
    mock_analyses: dict[str, LLMAnalysisResult] = {}

    if mock:
        historical_closed, crawl_results, mock_buildings, mock_analyses = build_mock_dataset()
        if lifecycle is not None:
            for item in historical_closed:
                lifecycle.record_seen_job(
                    source=item["source"],
                    source_job_id=item["source_job_id"],
                    company_name=item["company_name"],
                    title=item["title"],
                    work_address=item["work_address"],
                    work_type=item["work_type"],
                    employment_type=item["employment_type"],
                    salary_raw=item["salary_raw"],
                    posted_at=item["posted_at"],
                    deadline_raw=item["deadline_raw"],
                    building_area_sqm=item["building_area_sqm"],
                    building_main_purpose=item["building_main_purpose"],
                    building_lookup_status=item["building_lookup_status"],
                    total_score=item["total_score"],
                    llm_analysis=item["llm_analysis"],
                    url=item["url"],
                    role_focus=item["role_focus"],
                    seen_at=item["seen_at"],
                    status=item["status"],
                    closed_at=item["closed_at"],
                )
    else:
        search_queries = build_search_queries(companies_cfg, keywords_cfg)
        logger.info("3대 축 하이브리드 검색 쿼리 %d개 실행", len(search_queries))
        jk_skip = db.get_rejected_source_job_ids("jobkorea") if (db is not None and not reanalyze) else set()
        sr_skip = db.get_rejected_source_job_ids("saramin") if (db is not None and not reanalyze) else set()
        crawl_results = [
            JobkoreaCrawler(pre_filter=hard_filter, skip_job_ids=jk_skip).crawl(search_queries),
            SaraminCrawler(pre_filter=hard_filter, skip_job_ids=sr_skip).crawl(search_queries),
            Work24Crawler(pre_filter=hard_filter).crawl(
                [str(k) for k in keywords_cfg.get("high_purity_keywords", [])]
            ),
        ]

    stats: dict[str, Any] = {
        "fetched": 0,
        "dropped_blacklist": 0,
        "dropped_non_target_region": 0,
        "dropped_non_facility_whitelist": 0,
        "dropped_small_building": 0,
        "dropped_low_score": 0,
        "reused_cached": 0,
        "reused_rejected": 0,
        "purged_rejected": purged_rejected,
        "queued_pending": 0,
        "drained_pending": 0,
        "saved": 0,
        "llm_errors": 0,
        "quota_exhausted": False,
        "sources": {},
    }
    quota_exhausted = False

    def _evaluate_and_store_job(job: RawJob, *, from_pending: bool = False) -> None:
        nonlocal quota_exhausted
        job_pk = f"{job.source}_{job.source_job_id}"

        if not reanalyze and not mock and db is not None and db.is_rejected_job(job_pk):
            stats["reused_rejected"] += 1
            if from_pending:
                db.delete_pending_job(job_pk)
            return

        track = hard_filter.classify_track(job)
        site_type = hard_filter.classify_site_type(job)
        priority_tags = hard_filter.extract_priority_tags(job)
        dorm_ok = hard_filter.has_relocation_support(job)

        # 상세 파싱으로 확인된 실제 근무지가 비수도권이면 기숙사/핵심 예외 트랙이 아닌 한 스킵한다.
        if not mock and not is_target_region(job.work_address):
            if not (dorm_ok and (track in BYPASS_TRACKS or site_type in EXEMPT_SITE_TYPES)):
                stats["dropped_non_target_region"] += 1
                if from_pending and db is not None:
                    db.delete_pending_job(job_pk)
                logger.info("[DROP-지역] %s (%s): 비대상 지역 (%s)", job.title, job_pk, job.work_address)
                return

        # 1단계: 하드 블랙리스트 필터
        flt = hard_filter.evaluate(job)
        if not flt.passed:
            stats["dropped_blacklist"] += 1
            if from_pending and db is not None:
                db.delete_pending_job(job_pk)
            logger.info("[DROP-1단계] %s (%s): %s", job.title, job_pk, flt.reason)
            return

        # 1.5단계: Gemini 호출 전 설비/시설 화이트리스트 게이트 (비설비 공고 토큰 낭비 차단)
        if not mock and not hard_filter.passes_llm_whitelist(job):
            stats["dropped_non_facility_whitelist"] += 1
            if db is not None and not mock:
                db.record_rejected_job(job_pk, 0, "비설비 화이트리스트 미통과")
                if from_pending:
                    db.delete_pending_job(job_pk)
            logger.info("[DROP-화이트리스트] %s (%s): 핵심 설비/시설 키워드 없음", job.title, job_pk)
            return

        if quota_exhausted:
            if db is not None and not mock and not from_pending:
                db.enqueue_pending_job(job_pk, job.model_dump())
                stats["queued_pending"] += 1
            return

        # 2단계: 건축물대장 조회 — FM_BRIDGE만 연면적 필터 적용, MFG_UTILITY/MEP_OM/IDC_CRITICAL 우회
        if mock and job.source_job_id in mock_buildings:
            b_spec = mock_buildings[job.source_job_id]
        else:
            b_spec = building_enricher.lookup(job, site_type=site_type, track=track)

        should_drop, drop_reason = building_enricher.should_drop_small_building(
            b_spec, site_type=site_type, track=track
        )
        if should_drop:
            stats["dropped_small_building"] += 1
            if db is not None and not mock:
                db.record_rejected_job(job_pk, 0, drop_reason)
                if from_pending:
                    db.delete_pending_job(job_pk)
            logger.info("[DROP-2단계] %s (%s): %s", job.title, job_pk, drop_reason)
            return

        # 3단계: Gemini Flash 맥락 분석 + 파이썬 점수 재합산 및 버킷/교대 보정
        try:
            if mock and job.source_job_id in mock_analyses:
                raw_analysis = mock_analyses[job.source_job_id]
            else:
                raw_analysis = analyzer.analyze(
                    job,
                    b_spec,
                    track=track,
                    site_type=site_type,
                    priority_tags=priority_tags,
                    dorm_or_relocation_ok=dorm_ok,
                )
            analysis = scorer.recalculate(raw_analysis, job=job, site_type=site_type)
        except DailyQuotaExhaustedError as exc:
            quota_exhausted = True
            stats["quota_exhausted"] = True
            stats["llm_errors"] += 1
            if db is not None and not mock and not from_pending:
                db.enqueue_pending_job(job_pk, job.model_dump())
                stats["queued_pending"] += 1
            logger.warning(
                "[HALT-LLM] Gemini 일일 한도 소진 — 대기열(pending_jobs)에 보존합니다 (%s): %s",
                job_pk,
                exc,
            )
            return
        except Exception as exc:
            stats["llm_errors"] += 1
            logger.warning("[SKIP-3단계] LLM 분석 실패 (%s): %s", job_pk, exc)
            return

        if not scorer.should_save(analysis):
            stats["dropped_low_score"] += 1
            if db is not None and not mock:
                db.record_rejected_job(job_pk, analysis.total_score, f"점수 미달 ({analysis.total_score})")
                if from_pending:
                    db.delete_pending_job(job_pk)
            logger.info(
                "[DROP-3단계] %s (%s): 최종 점수 미달 (%d < %d)",
                job.title,
                job_pk,
                analysis.total_score,
                scorer.min_save_score,
            )
            return

        stats["saved"] += 1
        if from_pending:
            stats["drained_pending"] += 1
        if lifecycle is not None:
            lifecycle.record_seen_job(
                source=job.source,
                source_job_id=job.source_job_id,
                company_name=job.company_name,
                title=job.title,
                work_address=job.work_address,
                work_type=job.work_type,
                employment_type=job.employment_type,
                salary_raw=job.salary_raw,
                posted_at=job.posted_at,
                deadline_raw=job.deadline_raw,
                building_area_sqm=b_spec.building_area_sqm,
                building_main_purpose=b_spec.building_main_purpose,
                building_lookup_status=b_spec.building_lookup_status,
                total_score=analysis.total_score,
                llm_analysis=analysis.model_dump(),
                url=job.url,
                role_focus=analysis.role_focus,
                site_type=site_type,
                entry_bucket=analysis.entry_bucket,
                shift_tier=analysis.shift_tier,
                employment_risk=analysis.employment_risk,
                career_proof_keywords=analysis.career_proof_keywords,
                barrier_flags=list(analysis.barrier_flags),
                dorm_or_relocation_ok=dorm_ok,
                track=analysis.track or track,
                hands_on_systems=analysis.hands_on_systems,
                red_flags=analysis.red_flags,
                interview_check=analysis.interview_check,
            )
        if db is not None and from_pending:
            db.delete_pending_job(job_pk)

    for result in crawl_results:
        run_id = db.start_crawl_run(result.source) if db is not None else None
        seen_ids: set[str] = set()
        fetched_count = len(result.jobs)
        stats["fetched"] += fetched_count

        for job in result.jobs:
            job_pk = f"{job.source}_{job.source_job_id}"
            seen_ids.add(job_pk)

            # 0단계: 이미 DB에 분석된 공고는 API/LLM 재호출 없이 기존 분석을 재사용해 last_seen_at만 갱신한다.
            if not reanalyze and not mock and db is not None and lifecycle is not None:
                existing = db.get_job(job_pk)
                if existing is not None:
                    try:
                        cached_analysis = json.loads(existing.get("llm_analysis_json") or "{}")
                    except json.JSONDecodeError:
                        cached_analysis = {}
                    lifecycle.record_seen_job(
                        source=job.source,
                        source_job_id=job.source_job_id,
                        company_name=job.company_name or existing["company_name"],
                        title=job.title or existing["title"],
                        work_address=job.work_address or existing["work_address"],
                        work_type=job.work_type or existing["work_type"],
                        employment_type=job.employment_type or existing["employment_type"],
                        salary_raw=job.salary_raw or existing["salary_raw"],
                        posted_at=job.posted_at or existing["posted_at"],
                        deadline_raw=job.deadline_raw or existing["deadline_raw"],
                        building_area_sqm=existing["building_area_sqm"],
                        building_main_purpose=existing["building_main_purpose"],
                        building_lookup_status=existing["building_lookup_status"],
                        total_score=int(existing["total_score"]),
                        llm_analysis=cached_analysis,
                        url=job.url or existing["url"],
                        role_focus=str(cached_analysis.get("role_focus") or "OTHER"),
                        site_type=str(existing.get("site_type") or "fm_large"),
                        entry_bucket=str(existing.get("entry_bucket") or "safety_fm"),
                        shift_tier=str(existing.get("shift_tier") or "preferred"),
                        employment_risk=str(existing.get("employment_risk") or "unknown"),
                        career_proof_keywords=json.loads(existing.get("career_proof_keywords_json") or "[]"),
                        barrier_flags=json.loads(existing.get("barrier_flags_json") or "[]"),
                        dorm_or_relocation_ok=bool(existing.get("dorm_or_relocation_ok", False)),
                        track=str(existing.get("track") or "FM_BRIDGE"),
                        hands_on_systems=json.loads(existing.get("hands_on_systems_json") or "[]"),
                        red_flags=json.loads(existing.get("red_flags_json") or "[]"),
                        interview_check=str(existing.get("interview_check") or ""),
                    )
                    stats["reused_cached"] += 1
                    continue

            _evaluate_and_store_job(job, from_pending=False)

        if db is not None and lifecycle is not None and run_id is not None:
            miss_summary = lifecycle.process_missing_jobs(
                source=result.source,
                seen_job_ids=seen_ids,
                crawl_status=result.status,
                fetched_count=fetched_count,
            )
            db.finish_crawl_run(
                run_id=run_id,
                status=result.status,
                fetched_count=fetched_count,
                error_msg=result.error_msg,
            )
            stats["sources"][result.source] = {
                "status": result.status,
                "fetched": fetched_count,
                **miss_summary,
            }
        else:
            stats["sources"][result.source] = {"status": result.status, "fetched": fetched_count}

    # 이전 회차에 한도 소진으로 대기열에 적재된 미채점 공고를 최신순(LIFO)으로 우선 소화한다.
    if db is not None and not mock and not quota_exhausted:
        pending_rows = db.get_pending_jobs_latest_first()
        if pending_rows:
            logger.info("pending_jobs 대기열 %d건 최신순 채점 재개", len(pending_rows))
        for row in pending_rows:
            if quota_exhausted:
                break
            try:
                pending_job = RawJob.model_validate_json(row["raw_job_json"])
            except Exception as exc:
                logger.warning("[PENDING-SKIP] 역직렬화 실패 (%s): %s", row["id"], exc)
                db.delete_pending_job(str(row["id"]))
                continue
            _evaluate_and_store_job(pending_job, from_pending=True)

    if db is not None:
        payload = export_jobs_json(db, export_path, scoring_config=scoring_cfg)
        stats["export_summary"] = payload["summary"]

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Infra-Radar Archive 파이프라인 실행기")
    parser.add_argument("--mock", action="store_true", help="실제 크롤링/API 호출 없이 샘플 공고 5건으로 실행")
    parser.add_argument("--dry-run", action="store_true", help="DB 및 JSON 저장 없이 파이프라인만 시뮬레이션")
    parser.add_argument("--reanalyze", action="store_true", help="이미 DB에 저장된 공고도 API/LLM으로 다시 분석")
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="SQLite DB 경로")
    parser.add_argument("--output-path", default=str(DEFAULT_EXPORT_PATH), help="내보낼 jobs.json 경로")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    stats = run_pipeline(
        mock=args.mock,
        dry_run=args.dry_run,
        reanalyze=args.reanalyze,
        db_path=args.db_path,
        export_path=args.output_path,
    )
    logger.info("파이프라인 완료: %s", stats)


if __name__ == "__main__":
    main()
