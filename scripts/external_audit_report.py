#!/usr/bin/env python3
"""整本报告外部大模型独立盲审工具 (`external_audit_report.py`)。

默认使用流式 SSE 调用 `Doubao-Seed-2.1-Pro-max`（失败/不可用时自动回落 `Doubao-Seed-Evolving-max`），
挂载本地 `StandardsRepository` 现行标准白名单与 `GBZ 2.1/2.2` 限值真值表防幻觉，
并对每条盲审意见执行逐字原文引用核真与汇总输出。

用法示例：
  .venv/bin/python scripts/external_audit_report.py --all
  .venv/bin/python scripts/external_audit_report.py --project bostik_adhesive
  .venv/bin/python scripts/external_audit_report.py --docx path/to/report.docx
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ehs_eval.authoring import (
    ExternalAuditReport,
    render_single_audit_markdown,
    render_unified_summary_markdown,
    run_external_blind_audit,
)
from ehs_eval.config import WORKSPACE_DIR, load_dotenv_file
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin

DEFAULT_PROJECTS = (
    "changxing_resin",
    "xintai_fluoride",
    "dingpei_automation",
    "bostik_adhesive",
)


def _locate_project_docx(project_id: str) -> Path:
    out_dir = WORKSPACE_DIR / "outputs" / project_id
    docx_files = sorted(out_dir.glob("*.docx")) if out_dir.exists() else []
    if docx_files:
        return docx_files[0]
    return out_dir / f"{project_id}_职业病危害预评价报告书.docx"


def main() -> int:
    load_dotenv_file()
    parser = argparse.ArgumentParser(description="EHS 整本报告外部大模型独立盲审 CLI")
    parser.add_argument("--project", default="", help="逗号分隔的项目 ID")
    parser.add_argument("--all", action="store_true", help="依次盲审全部 4 个基准项目")
    parser.add_argument("--docx", default="", help="单独审查指定 .docx 文件路径（无需项目图谱）")
    parser.add_argument(
        "--model",
        default=os.environ.get("EHS_EXTERNAL_AUDIT_MODEL", "Doubao-Seed-2.1-Pro-max"),
        help="主力外部审查模型 ID",
    )
    parser.add_argument(
        "--fallback-models",
        default="Doubao-Seed-Evolving-max",
        help="主模型异常时的逗号分隔备选模型列表",
    )
    parser.add_argument("--timeout", type=float, default=480.0, help="单本流式审查墙钟超时（秒）")
    parser.add_argument("--strict-final", action="store_true", help="按最终交付版严格审查机构名称与签章占位")
    parser.add_argument("--no-cache", action="store_true", help="绕过本地 llm_cache 强制重新请求")
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="若目标项目已存在 *_external_audit.json 则直接复用并参与汇总",
    )
    parser.add_argument(
        "--output-dir",
        default=str(WORKSPACE_DIR / "external_audits"),
        help="盲审报告与汇总文件输出目录",
    )
    args = parser.parse_args()

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    models: list[str] = [args.model.strip()] if args.model.strip() else []
    for fm in args.fallback_models.split(","):
        m = fm.strip()
        if m and m not in models:
            models.append(m)

    targets: list[tuple[str, Path, bool]] = []
    if args.docx.strip():
        docx_p = Path(args.docx.strip()).expanduser().resolve()
        targets.append((docx_p.stem, docx_p, False))
    elif args.all or not args.project.strip():
        for pid in DEFAULT_PROJECTS:
            targets.append((pid, _locate_project_docx(pid), True))
    else:
        for pid in [p.strip() for p in args.project.split(",") if p.strip()]:
            targets.append((pid, _locate_project_docx(pid), True))

    kb = StandardsRepository()
    plugin = OHSPreEvalPlugin()
    reports: list[ExternalAuditReport] = []
    failed: list[tuple[str, str]] = []

    try:
        for pid, docx_path, use_graph in targets:
            json_path = out_dir / f"{pid}_external_audit.json"
            md_path = out_dir / f"{pid}_external_audit.md"
            raw_path = out_dir / f"{pid}_raw_response.txt"

            if args.skip_existing and json_path.exists():
                cached_report = ExternalAuditReport.model_validate_json(
                    json_path.read_text(encoding="utf-8")
                )
                reports.append(cached_report)
                print(
                    f"[skip] {pid}: 复用已有结果 {json_path.name} ({cached_report.score_total}分 / {cached_report.verdict})",
                    flush=True,
                )
                continue

            if not docx_path.exists():
                msg = f"目标文件不存在: {docx_path}"
                print(f"[fail] {pid}: {msg}", file=sys.stderr, flush=True)
                failed.append((pid, msg))
                continue

            graph = None
            bundle = None
            if use_graph:
                graph_path = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
                if graph_path.exists():
                    graph = CanonicalProjectGraph.model_validate_json(
                        graph_path.read_text(encoding="utf-8")
                    )
                    bundle = plugin.evaluate(graph, kb)

            print(
                f"[start] {pid}: 正在提交外部盲审 ({docx_path.name}, models={' -> '.join(models)}, timeout={args.timeout}s)...",
                flush=True,
            )
            try:
                report = run_external_blind_audit(
                    docx_path=docx_path,
                    project_id=pid,
                    kb=kb,
                    graph=graph,
                    bundle=bundle,
                    models=models,
                    timeout_seconds=args.timeout,
                    strict_final=args.strict_final,
                    bypass_cache=args.no_cache,
                    raw_output_path=raw_path,
                )
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                print(f"[fail] {pid}: {err_msg}", file=sys.stderr, flush=True)
                failed.append((pid, err_msg))
                continue

            json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
            md_path.write_text(render_single_audit_markdown(report), encoding="utf-8")
            reports.append(report)

            fatal = sum(1 for f in report.findings if f.severity == "致命")
            major = sum(1 for f in report.findings if f.severity == "重要")
            minor = sum(1 for f in report.findings if f.severity == "一般")
            total_f = len(report.findings)
            print(
                f"[done] {pid}: model={report.model_used} | {report.elapsed_s:.1f}s | "
                f"score={report.score_total} ({report.verdict}) | "
                f"致命/重要/一般={fatal}/{major}/{minor} | "
                f"核真={report.verified_quote_count}/{total_f} | "
                f"幻觉拦截={report.hallucination_flagged_count}",
                flush=True,
            )
    finally:
        kb.close()

    if reports:
        summary_md_path = out_dir / "external_audit_summary.md"
        summary_json_path = out_dir / "external_audit_summary.json"
        summary_md_path.write_text(render_unified_summary_markdown(reports), encoding="utf-8")
        summary_json_path.write_text(
            json.dumps(
                {
                    "reports": [r.model_dump() for r in reports],
                    "failed": [{"project_id": pid, "error": err} for pid, err in failed],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\n已生成统一汇总报告: {summary_md_path}", flush=True)

    return 1 if failed or not reports else 0


if __name__ == "__main__":
    raise SystemExit(main())
