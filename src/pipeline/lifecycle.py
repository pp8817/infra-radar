# 공고 생명주기(마감 판정, 재노출 복구, Crawl Health Guard) 및 재공고 그룹핑을 관리한다.

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from src.storage.db import Database, utc_now_iso

_COMPANY_NOISE_RE = re.compile(r"(\(주\)|주식회사|㈜|\s+|[,./·\-]+)")
_DISTRICT_RE = re.compile(r"([가-힣]+(?:시|군|구|동))")


def _normalize_token(text: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", text.lower())


def normalize_company(company_name: str) -> str:
    cleaned = _COMPANY_NOISE_RE.sub("", company_name.lower())
    return _normalize_token(cleaned) or "unknowncompany"


def normalize_site(work_address: str, site_hint: str = "") -> str:
    if site_hint.strip():
        return _normalize_token(site_hint)
    matches = _DISTRICT_RE.findall(work_address)
    if matches:
        # 주소에서 가장 구체적인 구/동 최대 2개 토큰 결합
        return _normalize_token("".join(matches[-2:]))
    return _normalize_token(work_address) or "unknownsite"


def normalize_role(role_focus: str) -> str:
    return _normalize_token(role_focus) or "other"


def generate_dedup_key(company_name: str, site_or_address: str, role_focus: str, site_hint: str = "") -> str:
    """회사명·현장명/지역·직무를 정규화한 뒤 SHA-256 앞 16자리 해시를 반환한다."""
    norm_company = normalize_company(company_name)
    norm_site = normalize_site(site_or_address, site_hint=site_hint)
    norm_role = normalize_role(role_focus)
    raw = f"{norm_company}|{norm_site}|{norm_role}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def parse_iso_date(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        normalized = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def compute_open_days(job: dict[str, Any]) -> int | None:
    start_dt = parse_iso_date(job.get("posted_at")) or parse_iso_date(job.get("first_seen_at"))
    end_dt = parse_iso_date(job.get("closed_at")) or parse_iso_date(job.get("last_seen_at"))
    if not start_dt or not end_dt:
        return None
    delta_days = (end_dt.date() - start_dt.date()).days
    return max(0, delta_days)


class LifecycleManager:
    """Crawl Health Guard, 연속 미노출 마감 전환 및 재공고 통계 갱신을 수행한다."""

    def __init__(self, db: Database, miss_count_to_close: int = 2) -> None:
        self.db = db
        self.miss_count_to_close = miss_count_to_close

    def record_seen_job(
        self,
        *,
        source: str,
        source_job_id: str,
        company_name: str,
        title: str,
        work_address: str,
        work_type: str,
        employment_type: str,
        salary_raw: str,
        posted_at: str | None,
        deadline_raw: str,
        building_area_sqm: float | None,
        building_main_purpose: str | None,
        building_lookup_status: str,
        total_score: int,
        llm_analysis: dict[str, Any],
        url: str,
        role_focus: str = "OTHER",
        site_hint: str = "",
        seen_at: str | None = None,
        status: str = "open",
        closed_at: str | None = None,
        site_type: str = "fm_large",
        entry_bucket: str = "safety_fm",
        shift_tier: str = "preferred",
        employment_risk: str = "unknown",
        career_proof_keywords: list[str] | None = None,
        barrier_flags: list[str] | None = None,
        dorm_or_relocation_ok: bool = False,
        track: str = "FM_BRIDGE",
        hands_on_systems: list[str] | None = None,
        red_flags: list[str] | None = None,
        interview_check: str = "",
    ) -> str:
        now_ts = seen_at or utc_now_iso()
        job_id = f"{source}_{source_job_id}"
        dedup_key = generate_dedup_key(company_name, work_address, role_focus, site_hint=site_hint)

        self.db.upsert_job_series(
            dedup_key=dedup_key,
            normalized_company=normalize_company(company_name),
            normalized_site=normalize_site(work_address, site_hint=site_hint),
            normalized_role=normalize_role(role_focus),
            updated_at=now_ts,
        )

        existing = self.db.get_job(job_id)
        first_seen_at = existing["first_seen_at"] if existing else now_ts

        # 재노출된 공고는 open 복구 및 miss_count 초기화 (명시적 closed 시드 저장은 예외)
        effective_status = status
        effective_closed_at = closed_at if status == "closed" else None
        effective_miss = 0

        self.db.upsert_job(
            {
                "id": job_id,
                "source": source,
                "source_job_id": source_job_id,
                "dedup_key": dedup_key,
                "company_name": company_name,
                "title": title,
                "work_address": work_address,
                "work_type": work_type,
                "employment_type": employment_type,
                "salary_raw": salary_raw,
                "status": effective_status,
                "miss_count": effective_miss,
                "posted_at": posted_at,
                "deadline_raw": deadline_raw,
                "first_seen_at": first_seen_at,
                "last_seen_at": now_ts,
                "closed_at": effective_closed_at,
                "building_area_sqm": building_area_sqm,
                "building_main_purpose": building_main_purpose,
                "building_lookup_status": building_lookup_status,
                "total_score": total_score,
                "llm_analysis_json": llm_analysis,
                "url": url,
                "site_type": site_type,
                "entry_bucket": entry_bucket,
                "shift_tier": shift_tier,
                "employment_risk": employment_risk,
                "career_proof_keywords_json": career_proof_keywords or [],
                "barrier_flags_json": barrier_flags or [],
                "dorm_or_relocation_ok": int(bool(dorm_or_relocation_ok)),
                "track": track,
                "hands_on_systems_json": hands_on_systems or [],
                "red_flags_json": red_flags or [],
                "interview_check": interview_check,
            }
        )
        self.refresh_series_stats(dedup_key, updated_at=now_ts)
        return dedup_key

    def refresh_series_stats(self, dedup_key: str, updated_at: str | None = None) -> None:
        jobs = self.db.get_jobs_by_dedup_key(dedup_key)
        if not jobs:
            return
        repost_count = max(0, len(jobs) - 1)
        durations = [d for d in (compute_open_days(job) for job in jobs) if d is not None]
        avg_open_days = round(sum(durations) / len(durations), 1) if durations else None
        self.db.update_series_stats(
            dedup_key=dedup_key,
            repost_count=repost_count,
            avg_open_days=avg_open_days,
            updated_at=updated_at,
        )

    def process_missing_jobs(
        self,
        *,
        source: str,
        seen_job_ids: set[str],
        crawl_status: str,
        fetched_count: int,
    ) -> dict[str, int]:
        """Crawl Health Guard를 적용해 미노출 공고의 miss_count 증가 및 마감을 판정한다."""
        if crawl_status != "success" or fetched_count <= 0:
            return {"guarded": 1, "incremented": 0, "closed": 0}

        open_jobs = self.db.get_open_jobs_by_source(source)
        incremented = 0
        closed = 0
        touched_series: set[str] = set()

        for job in open_jobs:
            job_id = str(job["id"])
            if job_id in seen_job_ids:
                continue
            new_miss = int(job["miss_count"]) + 1
            incremented += 1
            if new_miss >= self.miss_count_to_close:
                self.db.update_job_miss_and_status(
                    job_id=job_id,
                    miss_count=new_miss,
                    status="closed",
                    closed_at=job["last_seen_at"],
                )
                closed += 1
                touched_series.add(str(job["dedup_key"]))
            else:
                self.db.update_job_miss_and_status(
                    job_id=job_id,
                    miss_count=new_miss,
                    status="open",
                    closed_at=None,
                )

        for dedup_key in touched_series:
            self.refresh_series_stats(dedup_key)

        return {"guarded": 0, "incremented": incremented, "closed": closed}
