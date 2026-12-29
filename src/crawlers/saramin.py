# 사람인 채용 검색 목록 및 상세 페이지를 파싱하는 Playwright 크롤러다.

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, urljoin

from src.crawlers.base import BaseCrawler
from src.models import RawJob

SARAMIN_BASE_URL = "https://www.saramin.co.kr"
SARAMIN_JOB_ID_RE = re.compile(r"rec_idx=(\d+)")

# 실제 사이트 DOM 변경 시 이 상수만 수정한다.
SELECTORS = {
    "list_links": "a[href*='rec_idx=']",
    "company_name": ".company_name, .title_inner a.company, [class*='company']",
    "title": "h1.tit_job, .title_inner h1, h1",
    "work_address": ".jv_summary .cont dl:has-text('근무지역') dd, .area_location",
    "work_type": ".jv_summary .cont dl:has-text('근무일시') dd, .jv_summary .cont dl:has-text('근무형태') dd",
    "employment_type": ".jv_summary .cont dl:has-text('근무형태') dd",
    "salary_raw": ".jv_summary .cont dl:has-text('급여') dd",
    "posted_at": ".info_period dt:has-text('시작일') + dd",
    "deadline_raw": ".info_period dt:has-text('마감일') + dd, .info_period .end",
    "content_container": ".jv_cont.jv_detail, .wrap_jv_cont, main",
    "content_images": ".jv_cont.jv_detail img, .user_content img",
}


class SaraminCrawler(BaseCrawler):
    source_name = "saramin"

    def build_search_url(self, keyword: str, page_no: int) -> str:
        encoded = quote(keyword)
        return (
            f"{SARAMIN_BASE_URL}/zf_user/search/recruit"
            f"?searchword={encoded}&recruitPage={page_no}&exp_cd=1,4"
        )

    def parse_list_page(self, page: Any, list_url: str) -> list[tuple[str, str]]:
        page.goto(list_url, wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        links = page.locator(SELECTORS["list_links"])
        found: list[tuple[str, str]] = []
        seen: set[str] = set()
        for idx in range(links.count()):
            href = links.nth(idx).get_attribute("href") or ""
            match = SARAMIN_JOB_ID_RE.search(href)
            if not match:
                continue
            job_id = match.group(1)
            if job_id in seen:
                continue
            seen.add(job_id)
            detail_url = f"{SARAMIN_BASE_URL}/zf_user/jobs/relay/view?rec_idx={job_id}"
            if href.startswith("http"):
                detail_url = urljoin(SARAMIN_BASE_URL, href)
            found.append((job_id, detail_url))
        return found

    def parse_detail_page(self, page: Any, source_job_id: str, detail_url: str) -> RawJob | None:
        page.goto(detail_url, wait_until="domcontentloaded")
        page.wait_for_timeout(1000)

        title = self.safe_text(page, SELECTORS["title"])
        company_name = self.safe_text(page, SELECTORS["company_name"])
        if not title and not company_name:
            return None

        return RawJob(
            source="saramin",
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
