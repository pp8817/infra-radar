# 잡코리아 채용 검색 목록 및 상세 페이지를 파싱하는 Playwright 크롤러다.

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, urljoin

from src.crawlers.base import BaseCrawler
from src.models import RawJob

JOBKOREA_BASE_URL = "https://www.jobkorea.co.kr"
JOBKOREA_JOB_ID_RE = re.compile(r"/Recruit/GI_Read/(\d+)")

# 실제 사이트 DOM 변경 시 이 상수만 수정한다.
SELECTORS = {
    "list_links": "a[href*='/Recruit/GI_Read/']",
    "company_name": ".coName, .gir-company-name, [class*='CompanyName'], a.co_name",
    "title": "h1, .tit, [class*='JobTitle']",
    "work_address": ".tbList tr:has-text('근무지역') td, [class*='location'], .artReadCoInfo .tList",
    "work_type": ".tbList tr:has-text('근무일시') td, .tbList tr:has-text('근무형태') td",
    "employment_type": ".tbList tr:has-text('고용형태') td",
    "salary_raw": ".tbList tr:has-text('급여') td",
    "posted_at": ".date .t1, [class*='startDate'], .tbList tr:has-text('시작일') td",
    "deadline_raw": ".date .t2, [class*='endDate'], .tbList tr:has-text('마감일') td",
    "content_container": "#gib_frame, .artReadJobSum, .detail_content, main",
    "content_images": "#gib_frame img, .detail_content img, .artReadDetail img",
}


class JobkoreaCrawler(BaseCrawler):
    source_name = "jobkorea"

    def build_search_url(self, keyword: str, page_no: int) -> str:
        encoded = quote(keyword)
        # 신입/경력무관 필터(careerType=1,4) 기준 검색 URL
        return f"{JOBKOREA_BASE_URL}/Search/?stext={encoded}&tabType=recruit&Page_No={page_no}&careerType=1,4"

    def parse_list_page(self, page: Any, list_url: str) -> list[tuple[str, str]]:
        page.goto(list_url, wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        links = page.locator(SELECTORS["list_links"])
        found: list[tuple[str, str]] = []
        seen: set[str] = set()
        for idx in range(links.count()):
            href = links.nth(idx).get_attribute("href") or ""
            match = JOBKOREA_JOB_ID_RE.search(href)
            if not match:
                continue
            job_id = match.group(1)
            if job_id in seen:
                continue
            seen.add(job_id)
            found.append((job_id, urljoin(JOBKOREA_BASE_URL, href.split("?")[0])))
        return found

    def parse_detail_page(self, page: Any, source_job_id: str, detail_url: str) -> RawJob | None:
        page.goto(detail_url, wait_until="domcontentloaded")
        page.wait_for_timeout(1000)

        title = self.safe_text(page, SELECTORS["title"])
        company_name = self.safe_text(page, SELECTORS["company_name"])
        if not title and not company_name:
            return None

        return RawJob(
            source="jobkorea",
            source_job_id=source_job_id,
            company_name=company_name or "미상 기업",
            title=title or "제목 미상",
            work_address=self.safe_text(page, SELECTORS["work_address"]),
            work_type=self.safe_text(page, SELECTORS["work_type"]),
            employment_type=self.safe_text(page, SELECTORS["employment_type"]),
            salary_raw=self.safe_text(page, SELECTORS["salary_raw"]),
            posted_at=self.safe_text(page, SELECTORS["posted_at"]) or None,
            deadline_raw=self.safe_text(page, SELECTORS["deadline_raw"]),
            content_text=self.safe_text(page, SELECTORS["content_container"]),
            content_image_urls=self.safe_attr_list(page, SELECTORS["content_images"], "src"),
            url=detail_url,
        )
