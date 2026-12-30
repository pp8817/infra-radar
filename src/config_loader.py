# YAML 설정 파일(keywords.yaml, scoring.yaml)을 로드하는 유틸리티 모듈이다.

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "infra_radar.db"
DEFAULT_EXPORT_PATH = PROJECT_ROOT / "docs" / "data" / "jobs.json"


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data if isinstance(data, dict) else {}


def load_companies_config(path: Path | None = None) -> dict[str, Any]:
    target = path or (CONFIG_DIR / "companies.yaml")
    if not target.exists():
        return {}
    return load_yaml(target)


def load_keywords_config(path: Path | None = None) -> dict[str, Any]:
    return load_yaml(path or (CONFIG_DIR / "keywords.yaml"))


def load_scoring_config(path: Path | None = None) -> dict[str, Any]:
    return load_yaml(path or (CONFIG_DIR / "scoring.yaml"))
