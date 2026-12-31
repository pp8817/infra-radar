# 잡코리아 채용 검색 목록 및 상세 페이지를 JSON-LD 우선으로 파싱하는 Playwright 크롤러다.

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import quote, urljoin

from src.crawlers.base import BaseCrawler, is_target_region
from src.models import RawJob

logger = logging.getLogger(__name__)

JOBKOREA_BASE_URL = "https://www.jobkorea.co.kr"
JOBKOREA_JOB_ID_RE = re.compile(r"/Recruit/GI_Read/(\d+)")

# 실제 사이트 DOM 변경 시 이 상수만 수정한다.
SELECTORS = {
    "list_links": "a[href*='/Recruit/GI_Read/']",
    "ld_json": "script[type='application/ld+json']",
    "company_name": "h2.underline, .coName, .gir-company-name, [class*='CompanyName'], a.co_name",
    "title": "main h1, h1.font-bold, .tit, [class*='JobTitle']",
    "content_container": "main, #gib_frame, .artReadJobSum, .detail_content",
    "content_images": "main img, #gib_frame img, .detail_content img, .artReadDetail img",
}

_EMP_MAP = {
    "FULL_TIME": "정규직",
    "PART_TIME": "파트타임",
    "CONTRACTOR": "계약직",
    "TEMPORARY": "계약직/파견",
    "INTERN": "인턴",
}


def _extract_after_label(text: str, labels: tuple[str, ...]) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for idx, line in enumerate(lines):
        if line in labels and idx + 1 < len(lines):
            return lines[idx + 1]
    return ""


def _parse_jobposting_jsonld(raw_scripts: list[str]) -> dict[str, Any]:
    for raw in raw_scripts:
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        candidates = data if isinstance(data, list) else [data]
        for item in candidates:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return {}


class JobkoreaCrawler(BaseCrawler):
    source_name = "jobkorea"

    def __init__(self, *, max_pages_per_keyword: int = 3, **kwargs: Any) -> None:
        super().__init__(max_pages_per_keyword=max_pages_per_keyword, **kwargs)

    def build_search_url(self, keyword: str, page_no: int) -> str:
        encoded = quote(keyword)
        # 경력 필터 완화 + 수도권 지역 필터 파라미터(local=I000,B000,K000) + 최신 등록순(Ord=RegDtDesc)
        return (
            f"{JOBKOREA_BASE_URL}/Search/?stext={encoded}&tabType=recruit"
            f"&Page_No={page_no}&local=I000,B000,K000&Ord=RegDtDesc"
        )

    def _apply_metro_region_filter(self, page: Any) -> None:
        """잡코리아 Next.js 검색 화면에서 지역 UI 필터(서울/경기/인천) 적용을 보조 시도한다."""
        try:
            loc_btn = page.locator("button:has-text('지역')").first
            if loc_btn.count() == 0:
                return
            loc_btn.click(timeout=2000)
            page.wait_for_timeout(300)
            for city in ("서울", "경기", "인천"):
                city_btn = page.locator(f"button:has-text('{city}')").first
                if city_btn.count() == 0:
                    continue
                city_btn.click(timeout=1500)
                page.wait_for_timeout(150)
                all_btn = page.get_by_text(f"{city}전체", exact=True).first
                if all_btn.count() == 0:
                    all_btn = page.get_by_text("전체", exact=True).first
                if all_btn.count() > 0:
                    all_btn.click(timeout=1500)
                    page.wait_for_timeout(150)
            apply_btn = page.locator("button:has-text('적용하기')").first
            if apply_btn.count() > 0 and apply_btn.is_visible():
                apply_btn.click(timeout=2000)
                page.wait_for_timeout(800)
        except Exception as exc:
            logger.debug("[jobkorea] 지역 UI 필터 적용 스킵(URL/카드 필터로 대체): %s", exc)

    def parse_list_page(self, page: Any, list_url: str) -> list[tuple[str, str]]:
        page.goto(list_url, wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        self._apply_metro_region_filter(page)
        links = page.locator(SELECTORS["list_links"])
        found: list[tuple[str, str]] = []
        seen: set[str] = set()
        skipped_region = 0
        skipped_blacklist = 0
        for idx in range(links.count()):
            link = links.nth(idx)
            href = link.get_attribute("href") or ""
            match = JOBKOREA_JOB_ID_RE.search(href)
            if not match:
                continue
            job_id = match.group(1)
            if job_id in seen:
                continue
            seen.add(job_id)

            # 상위 카드 텍스트에서 지역 및 블랙리스트(파견·아웃소싱·비타깃 직무)를 상세 방문 전 스킵한다.
            card_text = ""
            try:
                card_text = link.evaluate(
                    """el => {
                        const card = el.closest('article, li, [data-sentry-component="CardJob"], [class*="Box_"], div[class*="card"]')
                            || el.parentElement?.parentElement?.parentElement;
                        return card ? (card.innerText || '') : '';
                    }"""
                )
            except Exception:
                card_text = ""
            if card_text and not is_target_region(card_text):
                skipped_region += 1
                continue
            if self.pre_filter is not None:
                title_text = ""
                try:
                    title_text = (link.inner_text(timeout=1500) or "").strip()
                except Exception:
                    title_text = ""
                # 제목 분리가 되면 제목 기준으로만 직무/현장 블랙리스트를 검사하고,
                # 불가피하게 카드 전체 텍스트를 쓸 때는 복리후생 오탐 위험 키워드를 제외한다.
                if title_text:
                    pf = self.pre_filter.evaluate_card(
                        title=title_text,
                        company_name=card_text,
                        employment_type=card_text,
                    )
                elif card_text:
                    pf = self.pre_filter.evaluate_card(
                        title=card_text,
                        company_name=card_text,
                        employment_type=card_text,
                        ignore_keywords={"주차", "안내", "보안"},
                    )
                else:
                    pf = None
                if pf is not None and not pf.passed:
                    skipped_blacklist += 1
                    continue

            found.append((job_id, urljoin(JOBKOREA_BASE_URL, href.split("?")[0])))
        if skipped_region or skipped_blacklist:
            logger.info(
                "[jobkorea] 카드 사전 필터 스킵: 지역=%d건, 블랙리스트=%d건",
                skipped_region,
                skipped_blacklist,
            )
        return found

    def _safe_nonempty_heading(self, page: Any, selector: str) -> str:
        try:
            locator = page.locator(selector)
            for idx in range(min(locator.count(), 10)):
                text = (locator.nth(idx).inner_text(timeout=2000) or "").strip()
                if text:
                    return text
        except Exception:
            return ""
        return ""

    def parse_detail_page(self, page: Any, source_job_id: str, detail_url: str) -> RawJob | None:
        page.goto(detail_url, wait_until="domcontentloaded")
        page.wait_for_timeout(1200)

        # 1) JSON-LD(JobPosting) 우선 파싱
        ld_scripts: list[str] = []
        try:
            ld_scripts = page.locator(SELECTORS["ld_json"]).all_text_contents()
        except Exception:
            ld_scripts = []
        ld = _parse_jobposting_jsonld(ld_scripts)

        body_text = ""
        try:
            body_text = (page.locator("body").inner_text(timeout=4000) or "").strip()
        except Exception:
            body_text = ""

        # 2) 필드 추출 (JSON-LD -> DOM/라벨 보조)
        title = str(ld.get("title") or "").strip() or self._safe_nonempty_heading(page, SELECTORS["title"])
        hiring_org = ld.get("hiringOrganization") if isinstance(ld.get("hiringOrganization"), dict) else {}
        company_name = str(hiring_org.get("name") or "").strip() or self._safe_nonempty_heading(
            page, SELECTORS["company_name"]
        )
        if not title and not company_name:
            return None

        job_loc = ld.get("jobLocation")
        if isinstance(job_loc, list) and job_loc:
            job_loc = job_loc[0]
        addr_obj = job_loc.get("address") if isinstance(job_loc, dict) and isinstance(job_loc.get("address"), dict) else {}
        ld_address = " ".join(
            str(addr_obj.get(k) or "").strip()
            for k in ("addressRegion", "addressLocality", "streetAddress")
            if addr_obj.get(k)
        ).strip()
        work_address = (
            _extract_after_label(body_text, ("근무지주소", "근무지역", "지역"))
            or ld_address
        )

        emp_raw = ld.get("employmentType")
        if isinstance(emp_raw, list):
            emp_raw = emp_raw[0] if emp_raw else ""
        employment_type = _EMP_MAP.get(str(emp_raw), str(emp_raw or "")).strip() or _extract_after_label(
            body_text, ("고용형태",)
        )

        work_type = _extract_after_label(body_text, ("근무시간", "근무형태", "근무일시"))
        salary_raw = _extract_after_label(body_text, ("급여",))
        posted_at = str(ld.get("datePosted") or "").strip() or None
        deadline_raw = str(ld.get("validThrough") or "").strip() or _extract_after_label(body_text, ("마감일", "접수마감"))

        content_text = self.safe_text(page, SELECTORS["content_container"]) or body_text
        image_urls = self.safe_attr_list(page, SELECTORS["content_images"], "src")
        # 광고/트래킹/아이콘 이미지를 최대한 걸러낸다.
        filtered_imgs = [
            u for u in image_urls if not any(noise in u.lower() for noise in ("logo", "icon", "banner", "criteo", "ad."))
        ]

        return RawJob(
            source="jobkorea",
            source_job_id=source_job_id,
            company_name=company_name or "미상 기업",
            title=title or "제목 미상",
            work_address=work_address,
            work_type=work_type,
            employment_type=employment_type,
            salary_raw=salary_raw,
            posted_at=posted_at,
            deadline_raw=deadline_raw,
            content_text=content_text[:8000],
            content_image_urls=filtered_imgs,
            url=detail_url,
        )
