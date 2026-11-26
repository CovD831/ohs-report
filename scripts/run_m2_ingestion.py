#!/usr/bin/env python3
"""执行 M2 双通道资料清洗与飞轮资产构建：
1. 正向解析示例化工A、示例材料B 2 套真实企业收资包 -> CanonicalProjectGraph JSON
2. 逆向去结论清洗苏州示例制造C（新建）、示例胶粘剂D（化工扩建） 2 份预评真稿 -> 模拟输入 Graph JSON + 独立盲测金标 GT JSON
3. 扫描全部 8 份预评价 + 2 份现状评价真稿 -> 提纯构建无企业专名污染的 experience_flywheel.sqlite
"""
from __future__ import annotations

import json
from pathlib import Path

from ehs_eval.config import CORPUS_DIR, RAW_PROJECTS_DIR, WORKSPACE_DIR
from ehs_eval.flywheel import FLYWHEEL_DB_PATH, ExperienceFlywheelRepository
from ehs_eval.ingestion import PreEvalReverseCleaner, RawProjectPackIngestor
from ehs_eval.knowledge import StandardsRepository


def main() -> None:
    proj_out_dir = WORKSPACE_DIR / "projects"
    gt_out_dir = WORKSPACE_DIR / "benchmarks"
    proj_out_dir.mkdir(parents=True, exist_ok=True)
    gt_out_dir.mkdir(parents=True, exist_ok=True)

    with StandardsRepository() as kb:
        ingestor = RawProjectPackIngestor(kb)
        cleaner = PreEvalReverseCleaner(kb)

        print("=== [通道 A] 正向真实企业收资包结构化入库 ===")
        for pid in ("changxing_resin", "xintai_fluoride"):
            graph = ingestor.ingest_directory(RAW_PROJECTS_DIR / pid, project_id=pid)
            audit = graph.audit_integrity()
            out_path = proj_out_dir / f"{pid}.graph.json"
            out_path.write_text(graph.model_dump_json(indent=2), encoding="utf-8")
            det_cnt = sum(len(ds.records) for ds in graph.monitoring_datasets)
            print(
                f"  [{pid}] title={graph.project_title.value!r} | nature={graph.project_nature.value} "
                f"| inv={graph.total_investment_wan.format_display()} | risk={graph.enterprise.risk_level.format_display()} "
                f"| units={len(graph.evaluation_units)} | posts={len(graph.workforce_posts)} "
                f"| mats={len(graph.materials)} | equips={len(graph.equipment)} | dets={det_cnt} "
                f"| exams={graph.health_exams[0].total_examined if graph.health_exams else 0}人 "
                f"| audit_clean={audit.is_clean} (issues={len(audit.issues)})"
            )
            for iss in audit.issues:
                print(f"      - [{iss.severity}] {iss.code}: {iss.message}")

        print("\n=== [通道 B] 预评备案真稿去结论逆向清洗（模拟输入 + 盲测金标分离） ===")
        reverse_targets = [
            ("dingpei_automation", CORPUS_DIR / "pre_eval" / "示例自动化制造有限公司  新建项目 职业卫生预评（备案稿）.docx"),
            ("bostik_adhesive", CORPUS_DIR / "pre_eval" / "示例胶粘剂D--职业卫生预评（备案稿）0510.docx"),
        ]
        for pid, docx_file in reverse_targets:
            graph, gt = cleaner.clean_report(docx_file, project_id=pid)
            audit = graph.audit_integrity()
            (proj_out_dir / f"{pid}.graph.json").write_text(graph.model_dump_json(indent=2), encoding="utf-8")
            (gt_out_dir / f"{pid}.gt.json").write_text(gt.model_dump_json(indent=2), encoding="utf-8")
            det_cnt = sum(len(ds.records) for ds in graph.monitoring_datasets)
            print(
                f"  [{pid}] company={graph.enterprise.company_name.value!r} | nature={graph.project_nature.value} "
                f"| inv={graph.total_investment_wan.format_display()} | blds={len(graph.buildings)} "
                f"| mats={len(graph.materials)} | equips={len(graph.equipment)} | posts={len(graph.workforce_posts)} "
                f"| analog={graph.analogous_benchmark.analogous_company_name.value if graph.analogous_benchmark else None!r} "
                f"| dets={det_cnt} | stripped_verdicts={len(gt.human_compliance_verdicts)} | audit_clean={audit.is_clean}"
            )

    print("\n=== [飞轮沉淀] 10 份真稿跨行业危害图谱与脱敏章节范式入库 ===")
    if FLYWHEEL_DB_PATH.exists():
        FLYWHEEL_DB_PATH.unlink()
    fw = ExperienceFlywheelRepository(FLYWHEEL_DB_PATH)
    try:
        for f in sorted((CORPUS_DIR / "pre_eval").glob("*.docx")):
            p_add, s_add = fw.ingest_corpus_docx(f, report_kind="ohs_pre_eval")
            print(f"  [pre_eval] {f.name[:26]:<26} -> +{p_add:2d} 工艺危害模式, +{s_add:3d} 脱敏段落范例")
        for f in sorted((CORPUS_DIR / "status_eval").glob("*.docx")):
            p_add, s_add = fw.ingest_corpus_docx(f, report_kind="ohs_status_eval")
            print(f"  [status  ] {f.name[:26]:<26} -> +{p_add:2d} 工艺危害模式, +{s_add:3d} 脱敏段落范例")
        st = fw.stats()
        print(f"  => 飞轮库总计: {st['process_hazard_patterns']} 条跨行业工艺危害映射, {st['section_style_exemplars']} 条零专名脱敏范例")
    finally:
        fw.close()


if __name__ == "__main__":
    main()
