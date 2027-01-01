# SQLite 저장 데이터를 프론트엔드 정적 대시보드용 docs/data/jobs.json으로 내보낸다.

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from src.config_loader import load_scoring_config
from src.pipeline.lifecycle import compute_open_days
from src.storage.db import Database, utc_now_iso


def detect_location_tier(work_address: str, scoring_config: dict[str, Any]) -> int:
    tiers = scoring_config.get("location_tiers", {})
    for tier_num, key in ((1, "tier_1"), (2, "tier_2"), (3, "tier_3")):
        keywords = tiers.get(key, {}).get("keywords", [])
        if any(kw in work_address for kw in keywords):
            return tier_num
    return 0


def _parse_analysis(raw_json: str | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(raw_json, dict):
        return raw_json
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _parse_json_list(raw_json: str | list[Any] | None) -> list[str]:
    if isinstance(raw_json, list):
        return [str(x) for x in raw_json]
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
        return [str(x) for x in parsed] if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


def build_export_payload(
    db: Database,
    scoring_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = scoring_config if scoring_config is not None else load_scoring_config()
    recommend_score = int(cfg.get("thresholds", {}).get("recommend_score", 80))

    all_jobs = db.get_all_jobs()
    series_map = db.get_all_series_map()

    history_by_series: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for job in all_jobs:
        history_by_series[str(job["dedup_key"])].append(
            {
                "id": job["id"],
                "source": job["source"],
                "title": job["title"],
                "status": job["status"],
                "posted_at": job["posted_at"],
                "first_seen_at": job["first_seen_at"],
                "last_seen_at": job["last_seen_at"],
                "closed_at": job["closed_at"],
                "deadline_raw": job["deadline_raw"],
                "open_days": compute_open_days(job),
                "total_score": job["total_score"],
                "url": job["url"],
            }
        )

    for items in history_by_series.values():
        items.sort(key=lambda x: x.get("posted_at") or x.get("first_seen_at") or "")

    open_jobs: list[dict[str, Any]] = []
    closed_jobs: list[dict[str, Any]] = []

    for job in all_jobs:
        analysis = _parse_analysis(job.get("llm_analysis_json"))
        dedup_key = str(job["dedup_key"])
        series_info = series_map.get(dedup_key, {})
        career_proof_keywords = _parse_json_list(job.get("career_proof_keywords_json")) or _parse_json_list(
            analysis.get("career_proof_keywords")
        )
        barrier_flags = _parse_json_list(job.get("barrier_flags_json")) or _parse_json_list(
            analysis.get("barrier_flags")
        )
        site_type = str(job.get("site_type") or analysis.get("site_type") or "fm_large")
        entry_bucket = str(analysis.get("entry_bucket") or job.get("entry_bucket") or "safety_fm")
        shift_tier = str(analysis.get("shift_tier") or job.get("shift_tier") or "preferred")
        employment_risk = str(analysis.get("employment_risk") or job.get("employment_risk") or "unknown")
        dorm_or_relocation_ok = bool(job.get("dorm_or_relocation_ok", False))
        track = str(analysis.get("track") or job.get("track") or "FM_BRIDGE")
        hands_on_systems = _parse_json_list(job.get("hands_on_systems_json")) or _parse_json_list(
            analysis.get("hands_on_systems")
        )
        red_flags = _parse_json_list(job.get("red_flags_json")) or _parse_json_list(
            analysis.get("red_flags")
        )
        interview_check = str(analysis.get("interview_check") or job.get("interview_check") or "")

        record = {
            "id": job["id"],
            "source": job["source"],
            "source_job_id": job["source_job_id"],
            "dedup_key": dedup_key,
            "company_name": job["company_name"],
            "title": job["title"],
            "work_address": job["work_address"],
            "work_type": job["work_type"],
            "employment_type": job["employment_type"],
            "salary_raw": job["salary_raw"],
            "status": job["status"],
            "miss_count": job["miss_count"],
            "posted_at": job["posted_at"],
            "deadline_raw": job["deadline_raw"],
            "first_seen_at": job["first_seen_at"],
            "last_seen_at": job["last_seen_at"],
            "closed_at": job["closed_at"],
            "open_days": compute_open_days(job),
            "building_area_sqm": job["building_area_sqm"],
            "building_main_purpose": job["building_main_purpose"],
            "building_lookup_status": job["building_lookup_status"],
            "total_score": int(job["total_score"]),
            "is_recommended": int(job["total_score"]) >= recommend_score,
            "location_tier": detect_location_tier(str(job.get("work_address", "")), cfg),
            "site_type": site_type,
            "entry_bucket": entry_bucket,
            "shift_tier": shift_tier,
            "employment_risk": employment_risk,
            "career_proof_keywords": career_proof_keywords,
            "barrier_flags": barrier_flags,
            "dorm_or_relocation_ok": dorm_or_relocation_ok,
            "track": track,
            "hands_on_systems": hands_on_systems,
            "red_flags": red_flags,
            "interview_check": interview_check,
            "llm_analysis": analysis,
            "url": job["url"],
            "series": {
                "dedup_key": dedup_key,
                "repost_count": int(series_info.get("repost_count", 0)),
                "avg_open_days": series_info.get("avg_open_days"),
                "history": history_by_series.get(dedup_key, []),
            },
        }
        if job["status"] == "closed":
            closed_jobs.append(record)
        else:
            open_jobs.append(record)

    open_jobs.sort(key=lambda x: (-x["total_score"], x.get("last_seen_at") or ""))
    closed_jobs.sort(key=lambda x: (x.get("closed_at") or x.get("last_seen_at") or ""), reverse=True)

    return {
        "generated_at": utc_now_iso(),
        "last_crawled_at": db.get_latest_crawl_time(),
        "summary": {
            "open_count": len(open_jobs),
            "recommended_count": sum(1 for j in open_jobs if j["is_recommended"]),
            "tier1_count": sum(1 for j in open_jobs if j.get("entry_bucket") == "tier1_cs_idc"),
            "stretch_count": sum(1 for j in open_jobs if j.get("entry_bucket") == "stretch_oem_bms"),
            "bridge_count": sum(1 for j in open_jobs if j.get("shift_tier") == "bridge"),
            "pending_count": db.count_pending_jobs(),
            "closed_count": len(closed_jobs),
            "total_count": len(all_jobs),
            "track_counts": {
                "MFG_UTILITY": sum(1 for j in open_jobs if j.get("track") == "MFG_UTILITY"),
                "MEP_OM": sum(1 for j in open_jobs if j.get("track") == "MEP_OM"),
                "FM_BRIDGE": sum(1 for j in open_jobs if j.get("track") == "FM_BRIDGE"),
                "IDC_CRITICAL": sum(1 for j in open_jobs if j.get("track") == "IDC_CRITICAL"),
            },
        },
        "open_jobs": open_jobs,
        "closed_jobs": closed_jobs,
    }


def export_jobs_json(
    db: Database,
    output_path: str | Path,
    scoring_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = build_export_payload(db, scoring_config=scoring_config)
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload
