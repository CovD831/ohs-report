"""工作台项目状态持久化仓储 (`ehs_eval.web.state_store`)。

存储布局：
`WORKSPACE_DIR / "workbench" / <project_id> /`
  - `workspace_state.json`  (原子替换写入，线程安全)
  - `uploads/`              (原始企业收资上传件及解包目录)
  - `exports/`              (正式/草稿 Word、溯源档案、催收单与审阅留痕)

安全与并发约束：
- 按 `project_id` 分配独立 `threading.RLock`，避免跨项目阻塞；
- 所有写入采用临时文件 + `os.replace` 原子落盘，防止后台生成线程与前端轮询并发读写出现半写 JSON。
"""
from __future__ import annotations

import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.web.schemas import (
    Gate1State,
    Gate2State,
    Gate3State,
    GenerationProgressResponse,
    SectionDiffSnapshot,
)

_VALID_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fa5][A-Za-z0-9_\u4e00-\u9fa5-]{0,95}$")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class PersistedSectionState(BaseModel):
    """单节正文、锁状态、输入摘要哈希与合规门禁结果持久化记录。"""

    section_code: str
    title: str
    level: int
    authoring_mode: str
    paragraphs: list[str] = Field(default_factory=list)
    model_used: str = "pending"
    is_generated: bool = False
    is_stale: bool = False
    human_locked: bool = False
    last_edited_by: str | None = None
    last_edited_at: str | None = None
    input_hash: str | None = None
    audit_violations: list[str] = Field(default_factory=list)
    pending_diff: SectionDiffSnapshot | None = None
    auto_healed_notes: list[str] = Field(default_factory=list)


class PersistedProjectState(BaseModel):
    """单个工作台项目的完整状态快照（SSOT 底座 + 三道闸口 + 章节草稿 + 审阅留痕）。"""

    project_id: str
    state_revision: int = 0
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    graph: CanonicalProjectGraph
    gate1: Gate1State
    gate2: Gate2State
    gate3: Gate3State
    sections: dict[str, PersistedSectionState] = Field(default_factory=dict)
    section_order: list[str] = Field(default_factory=list)
    review_records: list[dict[str, Any]] = Field(default_factory=list)
    exported_files: dict[str, str] = Field(default_factory=dict)
    generation_progress: GenerationProgressResponse


class WorkbenchStateStore:
    """线程安全的本地 JSON 工作台状态仓储。"""

    def __init__(self, workbench_dir: Path | None = None) -> None:
        self.workbench_dir = (workbench_dir or (WORKSPACE_DIR / "workbench")).resolve()
        self.workbench_dir.mkdir(parents=True, exist_ok=True)
        self._locks_guard = threading.Lock()
        self._project_locks: dict[str, threading.RLock] = {}

    def canonicalize_project_id(self, project_id: str) -> str:
        """严格校验并规范化 project_id，拒绝空串、`.`、`..` 及任何路径穿越输入。"""
        raw = (project_id or "").strip()
        if not raw or raw in (".", "..") or not _VALID_PROJECT_ID_RE.fullmatch(raw):
            raise ValueError(f"非法的项目 ID: {project_id!r}")
        root = self.workbench_dir.resolve()
        candidate = (root / raw).resolve()
        if not candidate.is_relative_to(root) or candidate == root:
            raise ValueError(f"项目目录路径越界: {project_id!r}")
        return raw

    def _resolve_project_dir(self, project_id: str) -> Path:
        """只读计算项目目录路径（绝不创建目录）。"""
        safe_id = self.canonicalize_project_id(project_id)
        root = self.workbench_dir.resolve()
        pdir = (root / safe_id).resolve()
        if not pdir.is_relative_to(root) or pdir == root:
            raise ValueError(f"项目目录路径越界: {project_id!r}")
        return pdir

    def get_lock(self, project_id: str) -> threading.RLock:
        safe_id = self.canonicalize_project_id(project_id)
        with self._locks_guard:
            lock = self._project_locks.get(safe_id)
            if lock is None:
                lock = threading.RLock()
                self._project_locks[safe_id] = lock
            return lock

    def project_dir(self, project_id: str, *, create: bool = True) -> Path:
        pdir = self._resolve_project_dir(project_id)
        if create:
            pdir.mkdir(parents=True, exist_ok=True)
        return pdir

    def state_file(self, project_id: str) -> Path:
        """返回状态文件路径（纯只读路径计算，不执行 mkdir）。"""
        return self._resolve_project_dir(project_id) / "workspace_state.json"

    def uploads_dir(self, project_id: str, *, create: bool = True) -> Path:
        d = self._resolve_project_dir(project_id) / "uploads"
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def exports_dir(self, project_id: str, *, create: bool = True) -> Path:
        d = self._resolve_project_dir(project_id) / "exports"
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def exists(self, project_id: str) -> bool:
        try:
            sf = self.state_file(project_id)
        except ValueError:
            return False
        return sf.is_file()

    def list_project_ids(self) -> list[str]:
        if not self.workbench_dir.exists():
            return []
        ids: list[str] = []
        for child in sorted(self.workbench_dir.iterdir()):
            if child.is_dir() and (child / "workspace_state.json").is_file():
                ids.append(child.name)
        return ids

    def load(self, project_id: str) -> PersistedProjectState:
        safe_id = self.canonicalize_project_id(project_id)
        lock = self.get_lock(safe_id)
        with lock:
            sf = self.state_file(safe_id)
            if not sf.is_file():
                raise FileNotFoundError(f"工作台项目不存在: {safe_id}")
            raw = sf.read_text(encoding="utf-8")
            return PersistedProjectState.model_validate_json(raw)

    def save(self, state: PersistedProjectState, *, touch_timestamp: bool = True) -> None:
        safe_id = self.canonicalize_project_id(state.project_id)
        lock = self.get_lock(safe_id)
        with lock:
            if touch_timestamp:
                state.updated_at = utc_now_iso()
            sf = self.state_file(safe_id)
            sf.parent.mkdir(parents=True, exist_ok=True)
            payload = state.model_dump_json(indent=2)
            tmp_path: str | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=sf.parent,
                    prefix=".workspace_state_",
                    suffix=".tmp",
                    delete=False,
                ) as tf:
                    tmp_path = tf.name
                    tf.write(payload)
                    tf.flush()
                    os.fsync(tf.fileno())
                os.replace(tmp_path, sf)
                tmp_path = None
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
