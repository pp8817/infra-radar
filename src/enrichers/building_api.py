# 국토교통부 건축물대장 표제부 API(getBrTitleInfo) 조회와 화이트리스트 폴백·소규모 빌딩 컷오프를 담당한다.

from __future__ import annotations

import logging
import os
from typing import Any

import httpx

from src.config_loader import load_keywords_config, load_scoring_config
from src.enrichers.address import AddressNormalizer
from src.models import BuildingSpec, RawJob

logger = logging.getLogger(__name__)

MOLIT_BR_TITLE_URL = "https://apis.data.go.kr/1613000/BldRgstHubService/getBrTitleInfo"

# 고객사 팹 출장·상주 또는 자체 특수 설비 위주 트랙은 본사 연면적 기반 컷오프를 면제한다.
EXEMPT_SITE_TYPES: frozenset[str] = frozenset({"oem_cs", "idc", "utility_vendor"})
BYPASS_TRACKS: frozenset[str] = frozenset({"MEP_OM", "MFG_UTILITY", "IDC_CRITICAL"})


class BuildingEnricher:
    """건축물대장 연면적·주용도를 조회하고 실패 시 화이트리스트 폴백으로 통과 여부를 판정한다."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        address_normalizer: AddressNormalizer | None = None,
        keywords_config: dict[str, Any] | None = None,
        scoring_config: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("MOLIT_BUILDING_API_KEY", "")
        self.address_normalizer = address_normalizer or AddressNormalizer()
        self.keywords_config = keywords_config if keywords_config is not None else load_keywords_config()
        self.scoring_config = scoring_config if scoring_config is not None else load_scoring_config()
        self.timeout = timeout

        self.small_building_cutoff = float(
            self.scoring_config.get("thresholds", {}).get("small_building_cutoff_sqm", 10000)
        )
        self.special_purposes: list[str] = [
            str(p) for p in self.keywords_config.get("special_building_purposes", [])
        ]
        whitelist = self.keywords_config.get("whitelist", {})
        self.whitelist_keywords: list[str] = []
        for values in whitelist.values():
            if isinstance(values, list):
                self.whitelist_keywords.extend(str(v) for v in values if v)

    def match_whitelist(self, job: RawJob) -> str | None:
        haystack = f"{job.company_name} {job.title} {job.work_address} {job.content_text}".lower()
        for keyword in self.whitelist_keywords:
            if keyword.lower() in haystack:
                return keyword
        return None

    def lookup(
        self,
        job: RawJob,
        site_type: str | None = None,
        track: str | None = None,
    ) -> BuildingSpec:
        matched_kw = self.match_whitelist(job)
        if track in BYPASS_TRACKS or site_type in EXEMPT_SITE_TYPES:
            return BuildingSpec(
                building_lookup_status="skipped",
                matched_whitelist=bool(matched_kw),
                matched_whitelist_keyword=matched_kw,
            )

        norm_addr = self.address_normalizer.normalize(job.work_address)

        if not norm_addr or not self.api_key:
            return BuildingSpec(
                building_lookup_status="fallback",
                matched_whitelist=bool(matched_kw),
                matched_whitelist_keyword=matched_kw,
                normalized_address=norm_addr,
            )

        params = {
            "serviceKey": self.api_key,
            "sigunguCd": norm_addr.sigungu_cd,
            "bjdongCd": norm_addr.bjdong_cd,
            "bun": norm_addr.bun,
            "ji": norm_addr.ji,
            "_type": "json",
            "numOfRows": 10,
            "pageNo": 1,
        }
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(MOLIT_BR_TITLE_URL, params=params)
                resp.raise_for_status()
                items = (
                    resp.json()
                    .get("response", {})
                    .get("body", {})
                    .get("items", {})
                    .get("item", [])
                )
            if isinstance(items, dict):
                items = [items]
            if not items:
                return BuildingSpec(
                    building_lookup_status="fallback",
                    matched_whitelist=bool(matched_kw),
                    matched_whitelist_keyword=matched_kw,
                    normalized_address=norm_addr,
                )

            # 복수 동이 존재하면 연면적이 가장 큰 대표 건축물을 선택한다.
            best = max(items, key=lambda it: float(it.get("totArea") or 0.0))
            tot_area = float(best.get("totArea") or 0.0)
            purpose = str(best.get("mainPurpsCdNm") or "").strip() or None
            return BuildingSpec(
                building_lookup_status="success",
                building_area_sqm=round(tot_area, 2),
                building_main_purpose=purpose,
                matched_whitelist=bool(matched_kw),
                matched_whitelist_keyword=matched_kw,
                normalized_address=norm_addr,
            )
        except Exception as exc:
            logger.warning("건축물대장 API 조회 실패 (%s): %s", job.work_address, exc)
            return BuildingSpec(
                building_lookup_status="fallback",
                matched_whitelist=bool(matched_kw),
                matched_whitelist_keyword=matched_kw,
                normalized_address=norm_addr,
            )

    def should_drop_small_building(
        self,
        spec: BuildingSpec,
        site_type: str | None = None,
        track: str | None = None,
    ) -> tuple[bool, str]:
        """상주형 빌딩(FM_BRIDGE)이면서 예외 트랙이 아니고, 조회 성공 + 10,000㎡ 미만 + 비특수용도 + 비화이트리스트일 때만 Drop한다."""
        if track in BYPASS_TRACKS or site_type in EXEMPT_SITE_TYPES:
            return False, ""
        if spec.building_lookup_status != "success":
            return False, ""
        if spec.building_area_sqm is None or spec.building_area_sqm >= self.small_building_cutoff:
            return False, ""
        purpose = spec.building_main_purpose or ""
        if any(sp in purpose for sp in self.special_purposes):
            return False, ""
        if spec.matched_whitelist:
            return False, ""
        return (
            True,
            f"소규모 빌딩 컷오프 ({spec.building_area_sqm:,.0f}㎡ < {self.small_building_cutoff:,.0f}㎡, 용도: {purpose or '미상'})",
        )
