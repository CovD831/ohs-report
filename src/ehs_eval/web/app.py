"""EHS 8步人机协同工作台 FastAPI 服务端入口 (`ehs_eval.web.app`)。

完整实现 `schemas.py` 约定的全部 15 个 REST API 路由，挂载静态资源 `/static` 与首页 `/`：
- 强制三道硬闸口拦截（HTTP 409）
- 多文件/ZIP 企业收资上传与内容嗅探入库
- 后台分节受控成文与实时轮询
- 双色溯源依据视图、人工修订锁定、专家指令定向重写
- 正式备案级 Word (.docx) 及全套审计附件导出下载
- 脱敏经验飞轮沉淀回流
"""
from __future__ import annotations

import re
import shutil
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from ehs_eval.web.schemas import (
    ExportRequest,
    ExportResponse,
    FlywheelPromoteRequest,
    Gate1ApproveRequest,
    Gate2ApproveRequest,
    Gate3ApproveRequest,
    GenerateRequest,
    GenerationProgressResponse,
    ProjectEvidenceDetailResponse,
    ProjectListItem,
    ProjectSourceFileItem,
    ProjectWorkspaceSummary,
    ReportViewResponse,
    SectionDiffDecisionRequest,
    SectionRewriteRequest,
    SectionUpdateRequest,
    SectionViewItem,
    SourcePreviewResponse,
    StandardInspectionResponse,
)
from ehs_eval.web.security import install_security_middlewares
from ehs_eval.web.state_store import WorkbenchStateStore
from ehs_eval.web.workflow_engine import (
    ProjectNotFoundError,
    WorkflowConflictError,
    WorkflowEngine,
    _sanitize_project_id,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _sanitize_upload_filename(raw_filename: str | None, fallback_idx: int) -> str:
    """安全清洗上传文件名，拒绝路径分隔符、`.`、`..` 及空名。"""
    candidate = Path((raw_filename or "").replace("\\", "/")).name
    cleaned = re.sub(r"[/\\\x00]+", "_", candidate).strip()
    while cleaned.startswith("."):
        cleaned = cleaned.lstrip(".")
    if not cleaned or cleaned in (".", ".."):
        return f"upload_{fallback_idx}.bin"
    return cleaned


def create_app(
    *,
    workbench_dir: Path | None = None,
    auto_seed: bool = True,
) -> FastAPI:
    """工厂函数：构建带独立状态仓储的 FastAPI 应用（便于测试隔离与生产部署）。"""
    store = WorkbenchStateStore(workbench_dir=workbench_dir)
    engine = WorkflowEngine(store=store)
    seed_lock = threading.Lock()
    seeded_flag = {"done": False}

    def ensure_seeded() -> None:
        if not auto_seed or seeded_flag["done"]:
            return
        with seed_lock:
            if not seeded_flag["done"]:
                engine.seed_default_projects()
                seeded_flag["done"] = True

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        ensure_seeded()
        yield

    application = FastAPI(
        title="EHS 职业病危害预评价 8步人机协同工作台",
        version="2.2.0",
        lifespan=lifespan,
    )
    application.state.engine = engine

    @application.middleware("http")
    async def _no_cache_dev_assets(request: Request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    install_security_middlewares(application)

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    application.mount("/static", StaticFiles(directory=str(STATIC_DIR), check_dir=False), name="static")

    @application.get("/api/healthz", include_in_schema=True)
    def healthz() -> dict[str, str]:
        """容器与反代健康探针端点（始终免鉴权放行）。"""
        return {"status": "ok", "service": "ehs-workbench"}

    @application.get("/", include_in_schema=False)
    def serve_index():
        index_html = STATIC_DIR / "index.html"
        if index_html.exists():
            return FileResponse(str(index_html), media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})
        return HTMLResponse(
            "<html><body><h2>EHS 8步人机协同工作台后端运行中</h2>"
            "<p>前端静态资源 <code>src/ehs_eval/web/static/index.html</code> 尚未就绪，可访问 <a href='/docs'>/docs</a> 调试全部 15 个 REST API。</p>"
            "</body></html>",
            headers={"Cache-Control": "no-cache"},
        )

    def _run(fn, *args, **kwargs):
        ensure_seeded()
        try:
            return fn(*args, **kwargs)
        except ProjectNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkflowConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    # 1. GET /api/projects
    @application.get("/api/projects", response_model=list[ProjectListItem])
    def list_projects() -> list[ProjectListItem]:
        return _run(engine.list_projects)

    # 2. POST /api/projects/upload
    @application.post("/api/projects/upload", response_model=ProjectWorkspaceSummary)
    async def upload_project_files(
        files: list[UploadFile] = File(...),
        project_title: str | None = Form(default=None),
        project_id: str | None = Form(default=None),
    ) -> ProjectWorkspaceSummary:
        await run_in_threadpool(ensure_seeded)
        if not files:
            raise HTTPException(status_code=400, detail="至少需要上传 1 个文件。")

        # 预先规范化 project_id，确保上传原件直接落盘到 `workbench/{pid}/uploads/`
        from datetime import datetime

        raw_pid = (project_id or "").strip()
        if raw_pid:
            try:
                resolved_pid = store.canonicalize_project_id(raw_pid)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if store.exists(resolved_pid):
                raise HTTPException(
                    status_code=409,
                    detail=f"项目 ID '{resolved_pid}' 已存在，请更换新的项目 ID 或留空由系统自动生成。",
                )
        else:
            resolved_pid = _sanitize_project_id(
                (project_title or "").strip() or f"upload_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            )
            if store.exists(resolved_pid):
                resolved_pid = f"{resolved_pid}_{datetime.now().strftime('%H%M%S')}"

        dest_dir = store.uploads_dir(resolved_pid)
        dest_root = dest_dir.resolve()
        saved_paths: list[Path] = []
        used_names: set[str] = set()

        def _save_single_file(src_file, dst: Path) -> None:
            with dst.open("wb") as fout:
                shutil.copyfileobj(src_file, fout)

        for idx, uf in enumerate(files, start=1):
            safe_name = _sanitize_upload_filename(uf.filename, idx)
            if safe_name in used_names:
                stem = Path(safe_name).stem
                suf = Path(safe_name).suffix
                safe_name = f"{stem}_{idx}{suf}"
            used_names.add(safe_name)

            target_path = (dest_dir / safe_name).resolve()
            if not target_path.is_relative_to(dest_root):
                await uf.close()
                raise HTTPException(status_code=400, detail=f"非法上传文件名: {uf.filename}")

            await run_in_threadpool(_save_single_file, uf.file, target_path)
            await uf.close()
            saved_paths.append(target_path)

        return await run_in_threadpool(
            _run,
            engine.create_project_from_upload,
            uploaded_paths=saved_paths,
            project_id=resolved_pid,
            project_title=project_title,
        )

    # 3. GET /api/projects/{pid}
    @application.get("/api/projects/{pid}", response_model=ProjectWorkspaceSummary)
    def get_project_workspace(pid: str) -> ProjectWorkspaceSummary:
        return _run(engine.get_project_summary, pid)

    # 4. POST /api/projects/{pid}/gates/gate1/approve
    @application.post("/api/projects/{pid}/gates/gate1/approve", response_model=ProjectWorkspaceSummary)
    def approve_gate1(pid: str, req: Gate1ApproveRequest) -> ProjectWorkspaceSummary:
        return _run(engine.approve_gate1, pid, req)

    # 5. GET /api/projects/{pid}/gap-letter
    @application.get("/api/projects/{pid}/gap-letter")
    def get_gap_letter(pid: str) -> PlainTextResponse:
        from urllib.parse import quote

        md_text = _run(engine.render_gap_letter_markdown, pid)
        encoded_fn = quote(f"{pid}_企业补充资料沟通单.md")
        return PlainTextResponse(
            content=md_text,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f"attachment; filename=\"gap_letter.md\"; filename*=UTF-8''{encoded_fn}",
            },
        )

    # 6. POST /api/projects/{pid}/gates/gate2/approve
    @application.post("/api/projects/{pid}/gates/gate2/approve", response_model=ProjectWorkspaceSummary)
    def approve_gate2(pid: str, req: Gate2ApproveRequest) -> ProjectWorkspaceSummary:
        return _run(engine.approve_gate2, pid, req)

    # 7. POST /api/projects/{pid}/generate
    @application.post("/api/projects/{pid}/generate", response_model=GenerationProgressResponse)
    def start_generation(pid: str, req: GenerateRequest) -> GenerationProgressResponse:
        return _run(engine.start_generation, pid, req)

    # 8. GET /api/projects/{pid}/generation-status
    @application.get("/api/projects/{pid}/generation-status", response_model=GenerationProgressResponse)
    def get_generation_status(pid: str) -> GenerationProgressResponse:
        return _run(engine.get_generation_status, pid)

    # 9. GET /api/projects/{pid}/report-view
    @application.get("/api/projects/{pid}/report-view", response_model=ReportViewResponse)
    def get_report_view(pid: str) -> ReportViewResponse:
        return _run(engine.get_report_view, pid)

    # 10. PUT /api/projects/{pid}/sections/{sec_code}
    @application.put("/api/projects/{pid}/sections/{sec_code}", response_model=SectionViewItem)
    def update_section(pid: str, sec_code: str, req: SectionUpdateRequest) -> SectionViewItem:
        return _run(engine.update_section, pid, sec_code, req)

    # 11. POST /api/projects/{pid}/sections/{sec_code}/rewrite
    @application.post("/api/projects/{pid}/sections/{sec_code}/rewrite", response_model=SectionViewItem)
    def rewrite_section(pid: str, sec_code: str, req: SectionRewriteRequest) -> SectionViewItem:
        return _run(engine.rewrite_section, pid, sec_code, req)

    # 11b. POST /api/projects/{pid}/sections/{sec_code}/diff-decision
    @application.post("/api/projects/{pid}/sections/{sec_code}/diff-decision", response_model=SectionViewItem)
    def decide_section_diff(pid: str, sec_code: str, req: SectionDiffDecisionRequest) -> SectionViewItem:
        return _run(engine.decide_section_diff, pid, sec_code, req)

    # 12. POST /api/projects/{pid}/gates/gate3/approve
    @application.post("/api/projects/{pid}/gates/gate3/approve", response_model=ProjectWorkspaceSummary)
    def approve_gate3(pid: str, req: Gate3ApproveRequest) -> ProjectWorkspaceSummary:
        return _run(engine.approve_gate3, pid, req)

    # 13. POST /api/projects/{pid}/export
    @application.post("/api/projects/{pid}/export", response_model=ExportResponse)
    def export_report(pid: str, req: ExportRequest) -> ExportResponse:
        return _run(engine.export_report, pid, req)

    # 14. GET /api/projects/{pid}/download/{artifact_kind}
    @application.get("/api/projects/{pid}/download/{artifact_kind}")
    def download_artifact(pid: str, artifact_kind: str) -> FileResponse:
        file_path = _run(engine.get_artifact_path, pid, artifact_kind)
        media_type = (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            if artifact_kind in ("report_docx", "draft_report_docx")
            else "text/markdown; charset=utf-8"
        )
        return FileResponse(
            path=str(file_path),
            filename=file_path.name,
            media_type=media_type,
        )

    # 15. POST /api/projects/{pid}/flywheel/promote
    @application.post("/api/projects/{pid}/flywheel/promote")
    def promote_to_flywheel(pid: str, req: FlywheelPromoteRequest) -> dict[str, Any]:
        return _run(engine.promote_to_flywheel, pid, req)

    # 16. GET /api/standards/inspect
    @application.get("/api/standards/inspect", response_model=StandardInspectionResponse)
    def inspect_standard(q: str = "") -> StandardInspectionResponse:
        return _run(engine.inspect_standard_or_hazard, q)

    # 17. GET /api/projects/{pid}/evidence
    @application.get("/api/projects/{pid}/evidence", response_model=ProjectEvidenceDetailResponse)
    def get_project_evidence(pid: str, section_code: str | None = None) -> ProjectEvidenceDetailResponse:
        return _run(engine.get_project_evidence, pid, section_code)

    # 18. GET /api/projects/{pid}/sources
    @application.get("/api/projects/{pid}/sources", response_model=list[ProjectSourceFileItem])
    def list_project_sources(pid: str) -> list[ProjectSourceFileItem]:
        return _run(engine.list_project_sources, pid)

    # 19. GET /api/projects/{pid}/sources/{doc_id}/file
    @application.get("/api/projects/{pid}/sources/{doc_id}/file")
    def get_project_source_file(pid: str, doc_id: str) -> FileResponse:
        item, disk_path = _run(engine.resolve_project_source_file, pid, doc_id)
        encoded_name = quote(item.file_name)
        return FileResponse(
            path=str(disk_path),
            media_type=item.mime_type,
            headers={
                "Content-Disposition": f"inline; filename*=UTF-8''{encoded_name}",
                "Cache-Control": "private, max-age=300",
            },
        )

    # 20. GET /api/projects/{pid}/sources/{doc_id}/preview
    @application.get("/api/projects/{pid}/sources/{doc_id}/preview", response_model=SourcePreviewResponse)
    def preview_project_source(
        pid: str,
        doc_id: str,
        page: int | None = None,
        table_index: int | None = None,
        row_index: int | None = None,
        q: str | None = None,
    ) -> SourcePreviewResponse:
        return _run(
            engine.preview_project_source,
            pid,
            doc_id,
            page=page,
            table_index=table_index,
            row_index=row_index,
            q=q,
        )

    return application


app = create_app()
