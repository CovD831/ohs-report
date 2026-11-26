#!/usr/bin/env python3
"""EHS 报告全链路确定性体检仪 (`audit_report_health.py`)。

无需依赖外部人工审查，直接基于 `CanonicalProjectGraph`、`OHSPreEvalPlugin` 确定性表格包
以及已生成的 `.docx` 成稿，执行四层硬门禁体检：
- L1 (`TableAuditGate`): 50+ 张确定性表格的截断/错列/PDF脏行/内部符号/跨表算术闭合
- L2 (`WholeBookConsistencyGate`): 危害链条闭环/跨节矛盾/拓扑错配/全书机械复读/内部符号泄露
- L3 (`ClaimGroundingGate`): 实测未检出却写偏高、噪声<80却写80~85、无WBGT、未建设备实测等“脑补”检测
- L4 (`RenderedArtifactGate`): 回读 DOCX 真实表格、TOC 域、updateFields 及机构占位符

用法示例：
  .venv/bin/python scripts/audit_report_health.py --all
  .venv/bin/python scripts/audit_report_health.py --project changxing_resin --fail-on-error
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

from ehs_eval.authoring import (
    ClaimGroundingGate,
    DraftedReportDocument,
    DraftedSection,
    QualityFinding,
    RenderedArtifactGate,
    TableAuditGate,
    WholeBookConsistencyGate,
)
from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.ingestion.docx_primitives import parse_docx_structure
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin
from ehs_eval.plugins.protocol import ReportEvaluationBundle

DEFAULT_PROJECTS = (
    "changxing_resin",
    "xintai_fluoride",
    "dingpei_automation",
    "bostik_adhesive",
)

_CAPTION_OR_NOTE_RE = re.compile(r"^(?:续?表\s*\d|图\s*\d|注[：:])")


def reconstruct_draft_from_docx(
    docx_path: Path,
    graph: CanonicalProjectGraph,
    bundle: ReportEvaluationBundle,
) -> DraftedReportDocument:
    """从已导出 `.docx` 反解析全部章节正文，重建 `DraftedReportDocument` 供 L2/L3 体检。"""
    _, _, blocks = parse_docx_structure(docx_path)
    sec_map = {s.section_code: s for s in bundle.sections}
    tables_by_sec: dict[str, list] = {}
    for tb in bundle.tables:
        tables_by_sec.setdefault(tb.section_code, []).append(tb)

    paras_by_sec: dict[str, list[str]] = {}
    for blk in blocks:
        heading = blk.heading.strip()
        if "\t" in heading:
            continue
        m = re.match(r"^(\d+(?:\.\d+)*)\s+", heading)
        if not m:
            continue
        code = m.group(1)
        if code not in sec_map:
            continue
        body_paras = [
            p.strip()
            for p in blk.paragraphs
            if p.strip() and not _CAPTION_OR_NOTE_RE.match(p.strip())
        ]
        if body_paras and len(body_paras) >= len(paras_by_sec.get(code, [])):
            paras_by_sec[code] = body_paras

    drafted_secs: list[DraftedSection] = []
    for sec in bundle.sections:
        drafted_secs.append(
            DraftedSection(
                section_code=sec.section_code,
                title=sec.title,
                level=sec.level,
                authoring_mode=sec.authoring_mode,
                paragraphs=paras_by_sec.get(sec.section_code, []),
                mounted_tables=tables_by_sec.get(sec.section_code, []),
                render_flowchart=sec.render_flowchart,
                model_used="docx_reconstructed",
            )
        )

    return DraftedReportDocument(
        project_id=graph.project_id,
        project_title=graph.project_title.format_display("本建设项目"),
        company_name=graph.enterprise.company_name.format_display("建设单位"),
        report_kind=bundle.report_kind.value,
        guide_standard=bundle.guide_standard,
        sections=drafted_secs,
    )


def audit_single_project(
    project_id: str,
    *,
    kb: StandardsRepository,
    plugin: OHSPreEvalPlugin,
    strict_final: bool = False,
) -> list[QualityFinding]:
    graph_path = WORKSPACE_DIR / "projects" / f"{project_id}.graph.json"
    if not graph_path.exists():
        raise FileNotFoundError(f"未找到项目底座: {graph_path}")
    graph = CanonicalProjectGraph.model_validate_json(graph_path.read_text(encoding="utf-8"))
    bundle = plugin.evaluate(graph, kb)

    out_dir = WORKSPACE_DIR / "outputs" / project_id
    docx_files = sorted(out_dir.glob("*.docx")) if out_dir.exists() else []
    docx_path = docx_files[0] if docx_files else (out_dir / f"{project_id}_职业病危害预评价报告书.docx")

    findings: list[QualityFinding] = []
    findings.extend(TableAuditGate(bundle, graph).audit())

    if docx_path.exists():
        draft = reconstruct_draft_from_docx(docx_path, graph, bundle)
        findings.extend(WholeBookConsistencyGate(draft, bundle, graph).audit())
        findings.extend(ClaimGroundingGate(draft, graph).audit())
        findings.extend(RenderedArtifactGate(docx_path, graph, strict_final=strict_final).audit())
    else:
        findings.append(
            QualityFinding(
                "L4_ARTIFACT",
                "RA-00_FILE_MISSING",
                "error",
                str(docx_path),
                "尚未生成目标 DOCX 文件",
            )
        )

    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="EHS 全链路四层确定性健康体检仪")
    parser.add_argument("--project", default="", help="逗号分隔的项目 ID")
    parser.add_argument("--all", action="store_true", help="体检全部 4 个基准项目")
    parser.add_argument("--fail-on-error", action="store_true", help="存在 error 级别发现项时返回非零退出码")
    parser.add_argument("--strict-final", action="store_true", help="按最终交付版严格校验机构名等")
    parser.add_argument("--max-details", type=int, default=12, help="每个项目最多打印几条详情")
    args = parser.parse_args()

    if args.all or not args.project.strip():
        projects = list(DEFAULT_PROJECTS)
    else:
        projects = [p.strip() for p in args.project.split(",") if p.strip()]

    total_errors = 0
    total_warnings = 0

    with StandardsRepository() as kb:
        plugin = OHSPreEvalPlugin()
        for pid in projects:
            findings = audit_single_project(pid, kb=kb, plugin=plugin, strict_final=args.strict_final)
            errs = [f for f in findings if f.severity == "error"]
            warns = [f for f in findings if f.severity == "warning"]
            total_errors += len(errs)
            total_warnings += len(warns)

            rule_counts = Counter(f.rule_id for f in findings)
            summary_rules = ", ".join(f"{r}:{c}" for r, c in rule_counts.most_common()) or "CLEAN"
            print(
                f"=== [{pid}] errors={len(errs)}, warnings={len(warns)} | {summary_rules} ==="
            )
            for item in findings[: args.max_details]:
                print(
                    f"  - [{item.gate_layer}/{item.severity.upper()}] {item.rule_id} @ {item.location}: {item.message}"
                )
            if len(findings) > args.max_details:
                print(f"  ... 其余 {len(findings) - args.max_details} 条省略")

    print(f"\n[SUMMARY] projects={len(projects)} | total_errors={total_errors} | total_warnings={total_warnings}")
    if args.fail_on_error and total_errors > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
