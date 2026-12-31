# 고용24(구 워크넷) 채용 OpenAPI 보조 수집 어댑터다. WORK24_API_KEY 설정 시에만 동작한다.

from __future__ import annotations

import logging
import os
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from src.crawlers.base import BaseCrawler
from src.models import CrawlResult, RawJob

logger = logging.getLogger(__name__)

WORK24_API_URL = "https://www.work24.go.kr/cm/openApi/call/wk/callOpenApiSvcInfo210L01.do"


class Work24Crawler(BaseCrawler):
    """고용24 OpenAPI를 통해 경기·서울 설비/시설/기전 공고를 보조 수집한다."""

    source_name = "work24"

    def __init__(self, *, api_key: str | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.api_key = api_key if api_key is not None else os.getenv("WORK24_API_KEY", "")

    def build_search_url(self, keyword: str, page_no: int) -> str:
        from urllib.parse import quote

        return (
            f"{WORK24_API_URL}?authKey={quote(self.api_key)}"
            f"&callTp=L&returnType=XML&startPage={page_no}&display=20&keyword={quote(keyword)}"
        )

    def parse_xml(self, xml_text: str) -> list[RawJob]:
        jobs: list[RawJob] = []
        root = ET.fromstring(xml_text)
        for item in root.findall(".//wanted"):
            auth_no = (item.findtext("wantedAuthNo") or "").strip()
            title = (item.findtext("title") or "").strip()
            company = (item.findtext("company") or "").strip()
            if not auth_no or not title:
                continue
            jobs.append(
                RawJob(
                    source="work24",
                    source_job_id=auth_no,
                    company_name=company or "미상 기업",
                    title=title,
                    work_address=(item.findtext("region") or "").strip(),
                    work_type=(item.findtext("holidayTpNm") or "").strip(),
                    employment_type=(item.findtext("empTpNm") or "").strip(),
                    salary_raw=(item.findtext("sal") or "").strip(),
                    posted_at=(item.findtext("regDt") or "").strip() or None,
                    deadline_raw=(item.findtext("closeDt") or "").strip(),
                    content_text=f"{title} {(item.findtext('region') or '').strip()} {(item.findtext('sal') or '').strip()}",
                    url=(item.findtext("wantedInfoUrl") or "").strip(),
                )
            )
        return jobs

    def crawl(self, keywords: list[str]) -> CrawlResult:
        if not self.api_key:
            logger.info("[work24] WORK24_API_KEY 미설정 — 보조 수집을 건너뜁니다.")
            return CrawlResult(source="work24", status="success", jobs=[])

        collected: dict[str, RawJob] = {}
        try:
            with httpx.Client(timeout=self.timeout_ms / 1000.0) as client:
                for keyword in keywords:
                    try:
                        resp = client.get(self.build_search_url(keyword, 1))
                        resp.raise_for_status()
                        for job in self.parse_xml(resp.text):
                            collected.setdefault(job.source_job_id, job)
                    except Exception as exc:
                        logger.warning("[work24] 키워드 조회 실패 (%s): %s", keyword, exc)
            return CrawlResult(source="work24", status="success", jobs=list(collected.values()))
        except Exception as exc:
            logger.warning("[work24] 보조 수집 실패: %s", exc)
            return CrawlResult(source="work24", status="failed", jobs=[], error_msg=str(exc))

    def parse_list_page(self, page: Any, list_url: str) -> list[tuple[str, str]]:
        return []

    def parse_detail_page(self, page: Any, source_job_id: str, detail_url: str) -> RawJob | None:
        return None
