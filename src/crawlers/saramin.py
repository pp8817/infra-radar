# 사람인 검색 목록 및 상세(relay/view, view-detail)를 httpx+BeautifulSoup으로 수집하는 크롤러다.

from __future__ import annotations

import logging
import re
from typing import Any

import httpx
from bs4 import BeautifulSoup

from src.crawlers.base import BaseCrawler, is_target_region
from src.models import CrawlResult, RawJob

logger = logging.getLogger(__name__)

SARAMIN_BASE_URL = "https://www.saramin.co.kr"
SARAMIN_JOB_ID_RE = re.compile(r"rec_idx=(\d+)")

# 실제 사이트 DOM 변경 시 이 상수만 수정한다.
SELECTORS = {
    "list_items": ".item_recruit",
    "item_title": ".job_tit a",
    "item_company": ".corp_name a",
    "item_conditions": ".job_condition span",
    "item_deadline": ".job_date .date",
    "detail_images": "img",
}


def _parse_meta_description(meta_desc: str) -> dict[str, str]:
    """사람인 relay/view의 meta description에서 회사명, 급여, 마감일 등을 보조 추출한다."""
    result: dict[str, str] = {}
    if not meta_desc:
        return result
    deadline_match = re.search(r"마감일\s*:\s*([0-9\-./]+|상시채용|채용시)", meta_desc)
    if deadline_match:
        result["deadline_raw"] = deadline_match.group(1).strip()
    parts = [p.strip() for p in meta_desc.split(",") if p.strip()]
    if parts:
        result["company_name"] = parts[0]
    for part in parts:
        if any(k in part for k in ("만원", "연봉", "월급", "시급", "면접 후 결정", "회사내규")):
            result.setdefault("salary_raw", part)
    return result


class SaraminCrawler(BaseCrawler):
    source_name = "saramin"

    def __init__(
        self,
        *,
        max_consecutive_timeouts: int = 3,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.max_consecutive_timeouts = max_consecutive_timeouts

    def build_search_url(self, keyword: str, page_no: int) -> str:
        from urllib.parse import quote

        encoded = quote(keyword)
        # 경력 필터 완화(신입·경력무관·경력 1~3년 허용), 서울·경기·인천 + 최신 등록순
        return (
            f"{SARAMIN_BASE_URL}/zf_user/search/recruit"
            f"?searchword={encoded}&recruitPage={page_no}&loc_mcd=101000,102000,108000&sort=RD"
        )

    def _headers(self, referer: str | None = None) -> dict[str, str]:
        headers = {
            "User-Agent": self.pick_user_agent(),
            "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        if referer:
            headers["Referer"] = referer
        return headers

    def parse_list_html(self, html: str) -> list[dict[str, str]]:
        soup = BeautifulSoup(html, "html.parser")
        items: list[dict[str, str]] = []
        seen: set[str] = set()

        for card in soup.select(SELECTORS["list_items"]):
            title_el = card.select_one(SELECTORS["item_title"])
            if not title_el:
                continue
            href = str(title_el.get("href") or "")
            match = SARAMIN_JOB_ID_RE.search(href)
            if not match:
                continue
            job_id = match.group(1)
            if job_id in seen:
                continue
            seen.add(job_id)

            company_el = card.select_one(SELECTORS["item_company"])
            conds = [s.get_text(" ", strip=True) for s in card.select(SELECTORS["item_conditions"])]
            deadline_el = card.select_one(SELECTORS["item_deadline"])

            items.append(
                {
                    "source_job_id": job_id,
                    "title": title_el.get_text(" ", strip=True),
                    "company_name": company_el.get_text(" ", strip=True) if company_el else "",
                    "work_address": conds[0] if len(conds) >= 1 else "",
                    "employment_type": conds[3] if len(conds) >= 4 else "",
                    "deadline_raw": deadline_el.get_text(" ", strip=True) if deadline_el else "",
                    "url": f"{SARAMIN_BASE_URL}/zf_user/jobs/relay/view?rec_idx={job_id}",
                }
            )

        # 카드 셀렉터가 바뀐 경우를 위한 링크 폴백
        if not items:
            for link in soup.select("a[href*='rec_idx=']"):
                href = str(link.get("href") or "")
                match = SARAMIN_JOB_ID_RE.search(href)
                if not match:
                    continue
                job_id = match.group(1)
                if job_id in seen:
                    continue
                seen.add(job_id)
                items.append(
                    {
                        "source_job_id": job_id,
                        "title": link.get_text(" ", strip=True),
                        "company_name": "",
                        "work_address": "",
                        "employment_type": "",
                        "deadline_raw": "",
                        "url": f"{SARAMIN_BASE_URL}/zf_user/jobs/relay/view?rec_idx={job_id}",
                    }
                )
        return items

    def fetch_detail_job(self, client: httpx.Client, summary: dict[str, str]) -> RawJob | None:
        job_id = summary["source_job_id"]
        view_url = f"{SARAMIN_BASE_URL}/zf_user/jobs/relay/view?rec_idx={job_id}"
        detail_url = f"{SARAMIN_BASE_URL}/zf_user/jobs/relay/view-detail?rec_idx={job_id}"

        meta_info: dict[str, str] = {}
        og_title = ""
        try:
            view_resp = client.get(view_url, headers=self._headers())
            view_resp.raise_for_status()
            view_soup = BeautifulSoup(view_resp.text, "html.parser")
            desc_el = view_soup.select_one("meta[name='description']")
            if desc_el and desc_el.get("content"):
                meta_info = _parse_meta_description(str(desc_el.get("content")))
            og_el = view_soup.select_one("meta[property='og:title']")
            if og_el and og_el.get("content"):
                og_title = str(og_el.get("content")).strip()
        except Exception as exc:
            logger.debug("[saramin] view 메타 조회 실패 (id=%s): %s", job_id, exc)

        content_text = ""
        image_urls: list[str] = []
        try:
            detail_resp = client.get(detail_url, headers=self._headers(referer=view_url))
            detail_resp.raise_for_status()
            detail_soup = BeautifulSoup(detail_resp.text, "html.parser")
            content_text = " ".join(detail_soup.get_text(" ", strip=True).split())
            raw_imgs = [
                str(img.get("src"))
                for img in detail_soup.select(SELECTORS["detail_images"])
                if str(img.get("src") or "").startswith("http")
            ]
            image_urls = [
                u for u in raw_imgs if not any(noise in u.lower() for noise in ("logo", "icon", "badge"))
            ][:10]
        except Exception as exc:
            logger.warning("[saramin] view-detail 조회 실패 (id=%s): %s", job_id, exc)

        title = summary.get("title") or og_title
        company_name = summary.get("company_name") or meta_info.get("company_name", "")
        if not title and not company_name:
            return None

        work_address = summary.get("work_address", "")
        addr_match = re.search(r"근무지\s+([가-힣0-9A-Za-z·()\- ]{2,40})", content_text)
        if not work_address and addr_match:
            work_address = addr_match.group(1).strip()

        return RawJob(
            source="saramin",
            source_job_id=job_id,
            company_name=company_name or "미상 기업",
            title=title or "제목 미상",
            work_address=work_address,
            work_type="",
            employment_type=summary.get("employment_type", ""),
            salary_raw=meta_info.get("salary_raw", ""),
            posted_at=None,
            deadline_raw=meta_info.get("deadline_raw") or summary.get("deadline_raw", ""),
            content_text=content_text[:8000],
            content_image_urls=image_urls,
            url=view_url,
        )

    def crawl(self, keywords: list[str]) -> CrawlResult:
        """사람인 검색/상세 엔드포인트를 httpx로 수집하며 연속 타임아웃 서킷 브레이커를 적용한다."""
        collected: dict[str, RawJob] = {}
        consecutive_timeouts = 0
        circuit_opened = False
        try:
            with httpx.Client(follow_redirects=True, timeout=self.timeout_ms / 1000.0) as client:
                for keyword in keywords:
                    if circuit_opened:
                        break
                    for page_no in range(1, self.max_pages_per_keyword + 1):
                        if circuit_opened:
                            break
                        list_url = self.build_search_url(keyword, page_no)
                        logger.info("[saramin] 검색 목록 조회: %s (p.%d)", keyword, page_no)
                        try:
                            resp = client.get(list_url, headers=self._headers())
                            resp.raise_for_status()
                            consecutive_timeouts = 0
                            summaries = self.parse_list_html(resp.text)
                        except httpx.TimeoutException as exc:
                            consecutive_timeouts += 1
                            logger.warning(
                                "[saramin] 목록 타임아웃 (%s p.%d, 연속 %d/%d): %s",
                                keyword,
                                page_no,
                                consecutive_timeouts,
                                self.max_consecutive_timeouts,
                                exc,
                            )
                            if consecutive_timeouts >= self.max_consecutive_timeouts:
                                logger.warning(
                                    "[saramin] 연속 %d회 타임아웃으로 서킷 브레이커 작동 — 조기 중단합니다.",
                                    consecutive_timeouts,
                                )
                                circuit_opened = True
                                break
                            continue
                        except Exception as exc:
                            logger.warning("[saramin] 목록 파싱 실패 (%s p.%d): %s", keyword, page_no, exc)
                            continue

                        skipped_region = 0
                        skipped_blacklist = 0
                        kept_summaries = []
                        for summary in summaries:
                            if not is_target_region(summary.get("work_address", "")):
                                skipped_region += 1
                                continue
                            if self.pre_filter is not None:
                                pf = self.pre_filter.evaluate_card(
                                    title=summary.get("title", ""),
                                    company_name=summary.get("company_name", ""),
                                    employment_type=summary.get("employment_type", ""),
                                )
                                if not pf.passed:
                                    skipped_blacklist += 1
                                    continue
                            kept_summaries.append(summary)
                        if skipped_region or skipped_blacklist:
                            logger.info(
                                "[saramin] 카드 사전 필터 스킵 (%s p.%d): 지역=%d건, 블랙리스트=%d건",
                                keyword,
                                page_no,
                                skipped_region,
                                skipped_blacklist,
                            )

                        for summary in kept_summaries[: self.max_jobs_per_keyword]:
                            job_id = summary["source_job_id"]
                            if job_id in collected or job_id in self.skip_job_ids:
                                continue
                            self.polite_delay()
                            try:
                                raw_job = self.fetch_detail_job(client, summary)
                                if raw_job:
                                    collected[job_id] = raw_job
                            except Exception as exc:
                                logger.warning("[saramin] 공고 상세 파싱 스킵 (id=%s): %s", job_id, exc)
                        self.polite_delay()

            if circuit_opened and not collected:
                return CrawlResult(
                    source="saramin",
                    status="failed",
                    jobs=[],
                    error_msg=f"연속 {self.max_consecutive_timeouts}회 타임아웃으로 조기 중단 (IP 차단/지연 의심)",
                )
            return CrawlResult(source="saramin", status="success", jobs=list(collected.values()))
        except Exception as exc:
            logger.exception("[saramin] 크롤링 전체 실패: %s", exc)
            return CrawlResult(
                source="saramin",
                status="failed",
                jobs=list(collected.values()),
                error_msg=str(exc),
            )

    def parse_list_page(self, page: Any, list_url: str) -> list[tuple[str, str]]:
        # BaseCrawler 인터페이스 호환용 (실제 실행은 crawl()에서 httpx 사용)
        page.goto(list_url, wait_until="domcontentloaded")
        return [(item["source_job_id"], item["url"]) for item in self.parse_list_html(page.content())]

    def parse_detail_page(self, page: Any, source_job_id: str, detail_url: str) -> RawJob | None:
        # BaseCrawler 인터페이스 호환용 (실제 실행은 crawl()에서 httpx 사용)
        with httpx.Client(follow_redirects=True, timeout=self.timeout_ms / 1000.0) as client:
            return self.fetch_detail_job(client, {"source_job_id": source_job_id, "url": detail_url})
