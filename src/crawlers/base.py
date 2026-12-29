# Playwright 기반 크롤러 공통 인터페이스, User-Agent 로테이션, 랜덤 딜레이 및 재시도 로직을 제공한다.

from __future__ import annotations

import logging
import random
import time
from abc import ABC, abstractmethod
from typing import Any

from src.models import CrawlResult, RawJob

logger = logging.getLogger(__name__)

USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7_1) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
]


class BaseCrawler(ABC):
    """잡코리아·사람인 크롤러의 공통 베이스 클래스."""

    source_name: str = ""

    def __init__(
        self,
        *,
        min_delay: float = 2.0,
        max_delay: float = 5.0,
        max_pages_per_keyword: int = 1,
        max_jobs_per_keyword: int = 20,
        timeout_ms: int = 20000,
    ) -> None:
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.max_pages_per_keyword = max_pages_per_keyword
        self.max_jobs_per_keyword = max_jobs_per_keyword
        self.timeout_ms = timeout_ms

    def pick_user_agent(self) -> str:
        return random.choice(USER_AGENTS)

    def polite_delay(self) -> None:
        time.sleep(random.uniform(self.min_delay, self.max_delay))

    def safe_text(self, page: Any, selector: str) -> str:
        try:
            locator = page.locator(selector).first
            if locator.count() > 0:
                return (locator.inner_text(timeout=3000) or "").strip()
        except Exception:
            return ""
        return ""

    def safe_attr_list(self, page: Any, selector: str, attr: str = "src") -> list[str]:
        results: list[str] = []
        try:
            locator = page.locator(selector)
            count = locator.count()
            for idx in range(min(count, 10)):
                value = locator.nth(idx).get_attribute(attr)
                if value and value.startswith("http"):
                    results.append(value)
        except Exception:
            return results
        return results

    def crawl(self, keywords: list[str]) -> CrawlResult:
        """Playwright로 시드 키워드를 순회하며 공고를 수집하고 예외 시 안전하게 실패 결과를 반환한다."""
        from playwright.sync_api import sync_playwright

        collected: dict[str, RawJob] = {}
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    user_agent=self.pick_user_agent(),
                    locale="ko-KR",
                    viewport={"width": 1280, "height": 900},
                )
                page = context.new_page()
                page.set_default_timeout(self.timeout_ms)

                try:
                    for keyword in keywords:
                        for page_no in range(1, self.max_pages_per_keyword + 1):
                            list_url = self.build_search_url(keyword, page_no)
                            logger.info("[%s] 검색 목록 조회: %s (p.%d)", self.source_name, keyword, page_no)
                            try:
                                job_refs = self.parse_list_page(page, list_url)
                            except Exception as exc:
                                logger.warning("[%s] 목록 파싱 실패 (%s p.%d): %s", self.source_name, keyword, page_no, exc)
                                continue

                            for job_id, detail_url in job_refs[: self.max_jobs_per_keyword]:
                                if job_id in collected:
                                    continue
                                self.polite_delay()
                                try:
                                    raw_job = self.parse_detail_page(page, job_id, detail_url)
                                    if raw_job:
                                        collected[job_id] = raw_job
                                except Exception as exc:
                                    # 단일 공고 실패는 전체 파이프라인을 중단하지 않고 스킵한다.
                                    logger.warning(
                                        "[%s] 공고 상세 파싱 스킵 (id=%s): %s",
                                        self.source_name,
                                        job_id,
                                        exc,
                                    )
                            self.polite_delay()
                finally:
                    context.close()
                    browser.close()

            return CrawlResult(
                source=self.source_name,  # type: ignore[arg-type]
                status="success",
                jobs=list(collected.values()),
            )
        except Exception as exc:
            logger.exception("[%s] 크롤링 전체 실패: %s", self.source_name, exc)
            return CrawlResult(
                source=self.source_name,  # type: ignore[arg-type]
                status="failed",
                jobs=list(collected.values()),
                error_msg=str(exc),
            )

    @abstractmethod
    def build_search_url(self, keyword: str, page_no: int) -> str:
        raise NotImplementedError

    @abstractmethod
    def parse_list_page(self, page: Any, list_url: str) -> list[tuple[str, str]]:
        raise NotImplementedError

    @abstractmethod
    def parse_detail_page(self, page: Any, source_job_id: str, detail_url: str) -> RawJob | None:
        raise NotImplementedError
