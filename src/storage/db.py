# SQLite(data/infra_radar.db) 스키마 초기화 및 crawl_runs/job_series/jobs CRUD를 담당한다.

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Database:
    """Infra-Radar Archive용 SQLite 데이터베이스 래퍼."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS crawl_runs (
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL CHECK(status IN ('running', 'success', 'failed')),
                    fetched_count INTEGER NOT NULL DEFAULT 0,
                    error_msg TEXT
                );

                CREATE TABLE IF NOT EXISTS job_series (
                    dedup_key TEXT PRIMARY KEY,
                    normalized_company TEXT NOT NULL,
                    normalized_site TEXT NOT NULL,
                    normalized_role TEXT NOT NULL,
                    repost_count INTEGER NOT NULL DEFAULT 0,
                    avg_open_days REAL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    source_job_id TEXT NOT NULL,
                    dedup_key TEXT NOT NULL,
                    company_name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    work_address TEXT DEFAULT '',
                    work_type TEXT DEFAULT '',
                    employment_type TEXT DEFAULT '',
                    salary_raw TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'closed')),
                    miss_count INTEGER NOT NULL DEFAULT 0,
                    posted_at TEXT,
                    deadline_raw TEXT DEFAULT '',
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    closed_at TEXT,
                    building_area_sqm REAL,
                    building_main_purpose TEXT,
                    building_lookup_status TEXT DEFAULT 'fallback',
                    total_score INTEGER NOT NULL DEFAULT 0,
                    llm_analysis_json TEXT NOT NULL DEFAULT '{}',
                    url TEXT DEFAULT '',
                    FOREIGN KEY (dedup_key) REFERENCES job_series(dedup_key)
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_source_status ON jobs(source, status);
                CREATE INDEX IF NOT EXISTS idx_jobs_dedup_key ON jobs(dedup_key);
                CREATE INDEX IF NOT EXISTS idx_jobs_total_score ON jobs(total_score DESC);
                """
            )
            # 2027 로드맵 확장 컬럼 멱등 마이그레이션
            existing_cols = {
                str(row["name"]) for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            migrations = [
                ("site_type", "ALTER TABLE jobs ADD COLUMN site_type TEXT DEFAULT 'fm_large'"),
                ("entry_bucket", "ALTER TABLE jobs ADD COLUMN entry_bucket TEXT DEFAULT 'safety_fm'"),
                ("shift_tier", "ALTER TABLE jobs ADD COLUMN shift_tier TEXT DEFAULT 'preferred'"),
                ("employment_risk", "ALTER TABLE jobs ADD COLUMN employment_risk TEXT DEFAULT 'unknown'"),
                ("career_proof_keywords_json", "ALTER TABLE jobs ADD COLUMN career_proof_keywords_json TEXT DEFAULT '[]'"),
                ("barrier_flags_json", "ALTER TABLE jobs ADD COLUMN barrier_flags_json TEXT DEFAULT '[]'"),
                ("dorm_or_relocation_ok", "ALTER TABLE jobs ADD COLUMN dorm_or_relocation_ok INTEGER DEFAULT 0"),
                ("track", "ALTER TABLE jobs ADD COLUMN track TEXT DEFAULT 'FM_BRIDGE'"),
                ("hands_on_systems_json", "ALTER TABLE jobs ADD COLUMN hands_on_systems_json TEXT DEFAULT '[]'"),
                ("red_flags_json", "ALTER TABLE jobs ADD COLUMN red_flags_json TEXT DEFAULT '[]'"),
                ("interview_check", "ALTER TABLE jobs ADD COLUMN interview_check TEXT DEFAULT ''"),
            ]
            for col_name, ddl in migrations:
                if col_name not in existing_cols:
                    conn.execute(ddl)

            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_entry_bucket ON jobs(entry_bucket, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_shift_tier ON jobs(shift_tier, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_site_type ON jobs(site_type)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_track ON jobs(track, status)")

            # 이미 채점 완료되어 탈락한 공고 캐시 (30일 TTL, 본문 미저장)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rejected_jobs (
                    id TEXT PRIMARY KEY,
                    total_score INTEGER NOT NULL DEFAULT 0,
                    reason TEXT DEFAULT '',
                    evaluated_at TEXT NOT NULL
                )
                """
            )
            # LLM 한도 소진 등으로 아직 채점 못 받은 공고의 무손실 대기열 (최신 공고 우선 소비)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_jobs (
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    source_job_id TEXT NOT NULL,
                    posted_at TEXT,
                    queued_at TEXT NOT NULL,
                    raw_job_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pending_jobs_priority ON pending_jobs(COALESCE(posted_at, queued_at) DESC)"
            )

    def start_crawl_run(self, source: str, started_at: str | None = None) -> int:
        ts = started_at or utc_now_iso()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO crawl_runs (source, started_at, status, fetched_count)
                VALUES (?, ?, 'running', 0)
                """,
                (source, ts),
            )
            return int(cursor.lastrowid)

    def finish_crawl_run(
        self,
        run_id: int,
        status: str,
        fetched_count: int,
        error_msg: str = "",
        finished_at: str | None = None,
    ) -> None:
        ts = finished_at or utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE crawl_runs
                SET finished_at = ?, status = ?, fetched_count = ?, error_msg = ?
                WHERE run_id = ?
                """,
                (ts, status, fetched_count, error_msg or None, run_id),
            )

    def get_latest_crawl_time(self) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT MAX(finished_at) AS latest
                FROM crawl_runs
                WHERE status = 'success'
                """
            ).fetchone()
            if row and row["latest"]:
                return str(row["latest"])
            return None

    def upsert_job_series(
        self,
        dedup_key: str,
        normalized_company: str,
        normalized_site: str,
        normalized_role: str,
        updated_at: str | None = None,
    ) -> None:
        ts = updated_at or utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO job_series (
                    dedup_key, normalized_company, normalized_site, normalized_role,
                    repost_count, avg_open_days, updated_at
                ) VALUES (?, ?, ?, ?, 0, NULL, ?)
                ON CONFLICT(dedup_key) DO UPDATE SET
                    normalized_company = excluded.normalized_company,
                    normalized_site = excluded.normalized_site,
                    normalized_role = excluded.normalized_role,
                    updated_at = excluded.updated_at
                """,
                (dedup_key, normalized_company, normalized_site, normalized_role, ts),
            )

    def get_job_series(self, dedup_key: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM job_series WHERE dedup_key = ?",
                (dedup_key,),
            ).fetchone()
            return dict(row) if row else None

    def update_series_stats(
        self,
        dedup_key: str,
        repost_count: int,
        avg_open_days: float | None,
        updated_at: str | None = None,
    ) -> None:
        ts = updated_at or utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE job_series
                SET repost_count = ?, avg_open_days = ?, updated_at = ?
                WHERE dedup_key = ?
                """,
                (repost_count, avg_open_days, ts, dedup_key),
            )

    def upsert_job(self, job_data: dict[str, Any]) -> None:
        analysis_json = job_data.get("llm_analysis_json")
        if isinstance(analysis_json, dict):
            analysis_json = json.dumps(analysis_json, ensure_ascii=False)
        elif not analysis_json:
            analysis_json = "{}"

        proof_kws = job_data.get("career_proof_keywords_json")
        if isinstance(proof_kws, list):
            proof_kws = json.dumps(proof_kws, ensure_ascii=False)
        elif not proof_kws:
            proof_kws = "[]"

        barrier_flags = job_data.get("barrier_flags_json")
        if isinstance(barrier_flags, list):
            barrier_flags = json.dumps(barrier_flags, ensure_ascii=False)
        elif not barrier_flags:
            barrier_flags = "[]"

        hands_on = job_data.get("hands_on_systems_json")
        if isinstance(hands_on, list):
            hands_on = json.dumps(hands_on, ensure_ascii=False)
        elif not hands_on:
            hands_on = "[]"

        red_flags = job_data.get("red_flags_json")
        if isinstance(red_flags, list):
            red_flags = json.dumps(red_flags, ensure_ascii=False)
        elif not red_flags:
            red_flags = "[]"

        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, source, source_job_id, dedup_key, company_name, title,
                    work_address, work_type, employment_type, salary_raw,
                    status, miss_count, posted_at, deadline_raw,
                    first_seen_at, last_seen_at, closed_at,
                    building_area_sqm, building_main_purpose, building_lookup_status,
                    total_score, llm_analysis_json, url,
                    site_type, entry_bucket, shift_tier, employment_risk,
                    career_proof_keywords_json, barrier_flags_json, dorm_or_relocation_ok,
                    track, hands_on_systems_json, red_flags_json, interview_check
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?
                )
                ON CONFLICT(id) DO UPDATE SET
                    dedup_key = excluded.dedup_key,
                    company_name = excluded.company_name,
                    title = excluded.title,
                    work_address = excluded.work_address,
                    work_type = excluded.work_type,
                    employment_type = excluded.employment_type,
                    salary_raw = excluded.salary_raw,
                    status = excluded.status,
                    miss_count = excluded.miss_count,
                    posted_at = COALESCE(excluded.posted_at, jobs.posted_at),
                    deadline_raw = excluded.deadline_raw,
                    last_seen_at = excluded.last_seen_at,
                    closed_at = excluded.closed_at,
                    building_area_sqm = excluded.building_area_sqm,
                    building_main_purpose = excluded.building_main_purpose,
                    building_lookup_status = excluded.building_lookup_status,
                    total_score = excluded.total_score,
                    llm_analysis_json = excluded.llm_analysis_json,
                    url = excluded.url,
                    site_type = excluded.site_type,
                    entry_bucket = excluded.entry_bucket,
                    shift_tier = excluded.shift_tier,
                    employment_risk = excluded.employment_risk,
                    career_proof_keywords_json = excluded.career_proof_keywords_json,
                    barrier_flags_json = excluded.barrier_flags_json,
                    dorm_or_relocation_ok = excluded.dorm_or_relocation_ok,
                    track = excluded.track,
                    hands_on_systems_json = excluded.hands_on_systems_json,
                    red_flags_json = excluded.red_flags_json,
                    interview_check = excluded.interview_check
                """,
                (
                    job_data["id"],
                    job_data["source"],
                    job_data["source_job_id"],
                    job_data["dedup_key"],
                    job_data["company_name"],
                    job_data["title"],
                    job_data.get("work_address", ""),
                    job_data.get("work_type", ""),
                    job_data.get("employment_type", ""),
                    job_data.get("salary_raw", ""),
                    job_data.get("status", "open"),
                    job_data.get("miss_count", 0),
                    job_data.get("posted_at"),
                    job_data.get("deadline_raw", ""),
                    job_data["first_seen_at"],
                    job_data["last_seen_at"],
                    job_data.get("closed_at"),
                    job_data.get("building_area_sqm"),
                    job_data.get("building_main_purpose"),
                    job_data.get("building_lookup_status", "fallback"),
                    int(job_data.get("total_score", 0)),
                    analysis_json,
                    job_data.get("url", ""),
                    job_data.get("site_type", "fm_large"),
                    job_data.get("entry_bucket", "safety_fm"),
                    job_data.get("shift_tier", "preferred"),
                    job_data.get("employment_risk", "unknown"),
                    proof_kws,
                    barrier_flags,
                    int(bool(job_data.get("dorm_or_relocation_ok", False))),
                    job_data.get("track", "FM_BRIDGE"),
                    hands_on,
                    red_flags,
                    str(job_data.get("interview_check") or ""),
                ),
            )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def get_open_jobs_by_source(self, source: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE source = ? AND status = 'open'",
                (source,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_all_jobs(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY total_score DESC, last_seen_at DESC").fetchall()
            return [dict(r) for r in rows]

    def get_jobs_by_dedup_key(self, dedup_key: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM jobs
                WHERE dedup_key = ?
                ORDER BY COALESCE(posted_at, first_seen_at) ASC, id ASC
                """,
                (dedup_key,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_all_series_map(self) -> dict[str, dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM job_series").fetchall()
            return {str(r["dedup_key"]): dict(r) for r in rows}

    def update_job_miss_and_status(
        self,
        job_id: str,
        miss_count: int,
        status: str,
        closed_at: str | None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET miss_count = ?, status = ?, closed_at = ?
                WHERE id = ?
                """,
                (miss_count, status, closed_at, job_id),
            )

    def purge_expired_rejected_jobs(self, ttl_days: int = 30) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=ttl_days)).replace(microsecond=0).isoformat()
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM rejected_jobs WHERE evaluated_at < ?", (cutoff,))
            return cur.rowcount

    def record_rejected_job(
        self,
        job_id: str,
        total_score: int,
        reason: str = "",
        evaluated_at: str | None = None,
    ) -> None:
        ts = evaluated_at or utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO rejected_jobs (id, total_score, reason, evaluated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    total_score = excluded.total_score,
                    reason = excluded.reason,
                    evaluated_at = excluded.evaluated_at
                """,
                (job_id, int(total_score), reason, ts),
            )

    def is_rejected_job(self, job_id: str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT 1 FROM rejected_jobs WHERE id = ?", (job_id,)).fetchone()
            return row is not None

    def get_rejected_source_job_ids(self, source: str) -> set[str]:
        prefix = f"{source}_"
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id FROM rejected_jobs WHERE id LIKE ?",
                (f"{prefix}%",),
            ).fetchall()
            return {str(r["id"])[len(prefix):] for r in rows}

    def enqueue_pending_job(
        self,
        job_id: str,
        raw_job: dict[str, Any],
        queued_at: str | None = None,
    ) -> None:
        ts = queued_at or utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_jobs (id, source, source_job_id, posted_at, queued_at, raw_job_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    posted_at = COALESCE(excluded.posted_at, pending_jobs.posted_at),
                    queued_at = excluded.queued_at,
                    raw_job_json = excluded.raw_job_json
                """,
                (
                    job_id,
                    str(raw_job.get("source") or ""),
                    str(raw_job.get("source_job_id") or ""),
                    raw_job.get("posted_at"),
                    ts,
                    json.dumps(raw_job, ensure_ascii=False),
                ),
            )

    def get_pending_jobs_latest_first(self, limit: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM pending_jobs ORDER BY COALESCE(posted_at, queued_at) DESC, queued_at DESC"
        params: tuple[Any, ...] = ()
        if limit is not None:
            sql += " LIMIT ?"
            params = (int(limit),)
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def delete_pending_job(self, job_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM pending_jobs WHERE id = ?", (job_id,))

    def count_pending_jobs(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM pending_jobs").fetchone()
            return int(row["cnt"]) if row else 0
