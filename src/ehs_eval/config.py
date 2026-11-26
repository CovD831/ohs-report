"""全局路径与环境配置管理。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = Path(os.environ.get("EHS_DATA_DIR", str(PROJECT_ROOT / "data")))
STANDARDS_KB_PATH = Path(
    os.environ.get("EHS_STANDARDS_KB_PATH", str(DATA_DIR / "knowledge" / "standards_kb.sqlite"))
)
RAW_PROJECTS_DIR = DATA_DIR / "raw_projects"
CORPUS_DIR = DATA_DIR / "corpus"
WORKSPACE_DIR = DATA_DIR / "workspace"


def load_dotenv_file(dotenv_path: Path | None = None) -> dict[str, str]:
    """轻量读取项目根 .env 文件（不覆盖已显式注入的进程环境变量）。"""
    path = dotenv_path or (PROJECT_ROOT / ".env")
    loaded: dict[str, str] = {}
    if not path.exists():
        return loaded
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip("'").strip('"')
        loaded[key] = val
        if key not in os.environ:
            os.environ[key] = val
    return loaded


@dataclass(frozen=True)
class RuntimePaths:
    root: Path = PROJECT_ROOT
    data_dir: Path = DATA_DIR
    standards_kb: Path = STANDARDS_KB_PATH
    raw_projects_dir: Path = RAW_PROJECTS_DIR
    corpus_dir: Path = CORPUS_DIR
    workspace_dir: Path = WORKSPACE_DIR
