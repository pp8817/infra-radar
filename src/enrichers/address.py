# 카카오 로컬 API 또는 행안부 도로명주소 API로 주소에서 법정동코드와 번지를 추출한다.

from __future__ import annotations

import logging
import os
from typing import Optional

import httpx

from src.models import NormalizedAddress

logger = logging.getLogger(__name__)

KAKAO_ADDRESS_URL = "https://dapi.kakao.com/v2/local/search/address.json"
JUSO_ADDRESS_URL = "https://business.juso.go.kr/addrlink/addrLinkApi.do"


def _pad4(value: str | None) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return digits.zfill(4) if digits else "0000"


class AddressNormalizer:
    """근무지 주소를 표준화해 건축물대장 조회용 코드(sigunguCd, bjdongCd, bun, ji)를 반환한다."""

    def __init__(
        self,
        api_key: str | None = None,
        provider: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("ADDRESS_API_KEY", "")
        self.provider = (provider or os.getenv("ADDRESS_API_PROVIDER", "kakao")).lower()
        self.timeout = timeout

    def normalize(self, raw_address: str) -> Optional[NormalizedAddress]:
        addr = (raw_address or "").strip()
        if not addr or not self.api_key:
            return None

        try:
            if self.provider == "juso":
                return self._lookup_juso(addr)
            return self._lookup_kakao(addr)
        except Exception as exc:
            logger.warning("주소 정제 API 호출 실패 (%s): %s", addr, exc)
            return None

    def _lookup_kakao(self, raw_address: str) -> Optional[NormalizedAddress]:
        headers = {"Authorization": f"KakaoAK {self.api_key}"}
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(KAKAO_ADDRESS_URL, params={"query": raw_address}, headers=headers)
            resp.raise_for_status()
            docs = resp.json().get("documents", [])
        if not docs:
            return None
        address_info = docs[0].get("address") or {}
        b_code = str(address_info.get("b_code") or "")
        if len(b_code) < 10:
            return None
        return NormalizedAddress(
            raw_address=raw_address,
            normalized_address=str(docs[0].get("address_name") or raw_address),
            sigungu_cd=b_code[:5],
            bjdong_cd=b_code[5:10],
            bun=_pad4(address_info.get("main_address_no")),
            ji=_pad4(address_info.get("sub_address_no")),
            district_name=str(address_info.get("region_2depth_name") or ""),
        )

    def _lookup_juso(self, raw_address: str) -> Optional[NormalizedAddress]:
        params = {
            "confmKey": self.api_key,
            "currentPage": 1,
            "countPerPage": 1,
            "keyword": raw_address,
            "resultType": "json",
        }
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(JUSO_ADDRESS_URL, params=params)
            resp.raise_for_status()
            juso_list = resp.json().get("results", {}).get("juso", [])
        if not juso_list:
            return None
        item = juso_list[0]
        adm_cd = str(item.get("admCd") or "")
        if len(adm_cd) < 10:
            return None
        return NormalizedAddress(
            raw_address=raw_address,
            normalized_address=str(item.get("jibunAddr") or item.get("roadAddr") or raw_address),
            sigungu_cd=adm_cd[:5],
            bjdong_cd=adm_cd[5:10],
            bun=_pad4(item.get("lnbrMnnm")),
            ji=_pad4(item.get("lnbrSlno")),
            district_name=str(item.get("sggNm") or ""),
        )
