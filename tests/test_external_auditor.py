"""外部大模型整本盲审器 (`external_auditor.py`) 离线单元测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from docx import Document

from ehs_eval.authoring import (
    ExternalAuditFinding,
    build_audit_reference_sheet,
    extract_docx_full_text,
    render_single_audit_markdown,
    render_unified_summary_markdown,
    run_external_blind_audit,
    verify_audit_findings,
)
from ehs_eval.domain import (
    CanonicalProjectGraph,
    CollectionCategory,
    EnterpriseProfile,
    FactStatus,
    ProcessLine,
    ProcessStep,
    ProjectNature,
    SourceRef,
    TracedValue,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.llm import MockLLMClient


def _tv(val):
    return TracedValue(
        value=val,
        status=FactStatus.VERIFIED,
        sources=[
            SourceRef(
                doc_id="TEST",
                doc_name="测试底稿.pdf",
                category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
            )
        ],
    )


class TestExternalAuditor(unittest.TestCase):
    def test_extract_docx_full_text_preserves_order_and_dedups_merged_cells(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            docx_path = Path(tmp) / "sample.docx"
            doc = Document()
            doc.add_paragraph("1 总论")
            tbl = doc.add_table(rows=2, cols=3)
            tbl.cell(0, 0).merge(tbl.cell(0, 2))
            tbl.cell(0, 0).text = "跨列总表头"
            tbl.cell(1, 0).text = "N-甲基吡咯烷酮"
            tbl.cell(1, 1).text = "清洗剂"
            tbl.cell(1, 2).text = "20.8 t/a"
            doc.add_paragraph("2 工程分析总结")
            doc.save(docx_path)

            full_text, table_count, block_count = extract_docx_full_text(docx_path)
            self.assertEqual(table_count, 1)
            self.assertEqual(block_count, 3)
            self.assertEqual(full_text.count("跨列总表头"), 1)
            self.assertLess(full_text.find("1 总论"), full_text.find("[表格#1]"))
            self.assertLess(full_text.find("[表格#1]"), full_text.find("2 工程分析总结"))

    def test_reference_sheet_and_hallucination_guardrails(self) -> None:
        kb = StandardsRepository()
        try:
            graph = CanonicalProjectGraph(
                project_id="test_guard",
                project_title=_tv("测试聚氨酯热熔胶扩建项目"),
                project_nature=ProjectNature.EXPANSION,
                enterprise=EnterpriseProfile(company_name=_tv("测试公司")),
                confirmed_focus_hazards=["N-甲基吡咯烷酮", "甲苯", "噪声"],
                process_lines=[
                    ProcessLine(
                        line_id="L1",
                        name="测试产线",
                        process_overview="反应工序",
                        steps=[
                            ProcessStep(
                                step_id="S1",
                                seq_no=1,
                                name="清洗",
                                description="溶剂清洗",
                                explicit_hazards_from_source=["N-甲基吡咯烷酮"],
                            )
                        ],
                    )
                ],
            )
            sheet, whitelist, no_oel = build_audit_reference_sheet(kb, graph, None, strict_final=False)
            self.assertIn("GBZ 158—2003", sheet)
            self.assertIn("GBZ/T 196—2025", sheet)
            self.assertIn("N-甲基吡咯烷酮: 【GBZ 2.1—2019 未收录限值", sheet)
            self.assertIn("甲苯", sheet)
            self.assertIn("N-甲基吡咯烷酮", no_oel)
            self.assertIn("NMP", no_oel)
            self.assertIn("GBZ/T196-2025", whitelist)

            sample_doc = (
                "1.3.2 引用《工作场所职业病危害警示标识》（GBZ 158—2003）及《建设项目职业病危害预评价技术标准》（GBZ/T 196—2025）。\n"
                "5.1.3 满足标准要求现行规范要求。\n"
            )
            findings = [
                ExternalAuditFinding(
                    severity="一般",
                    category="公文与AI味",
                    location="5.1.3",
                    quote="满足标准要求现行规范要求",
                    conflict_basis="存在正则替换碰撞语病。",
                    suggestion="删去冗余词。",
                ),
                ExternalAuditFinding(
                    severity="重要",
                    category="法规标准",
                    location="1.3.2",
                    quote="伪造一句根本不在报告里的句子测试未核验标记",
                    conflict_basis="GBZ 158-2003已被GBZ 158-2024代替，属于失效标准；GBZ/T 196—2025发布状态待核实。",
                    suggestion="改为GBZ 158-2024。",
                ),
                ExternalAuditFinding(
                    severity="致命",
                    category="法规标准",
                    location="5.3",
                    quote="GBZ 2.1—2019 暂未规定接触限值",
                    conflict_basis="GBZ 2.1—2019明确规定N-甲基吡咯烷酮PC-TWA为10mg/m³，限值引用错误。",
                    suggestion="补充10mg/m³。",
                ),
            ]
            checked = verify_audit_findings(
                findings,
                sample_doc,
                whitelisted_codes=whitelist,
                no_oel_factors=no_oel,
            )
            self.assertTrue(checked[0].quote_verified)
            self.assertEqual(checked[0].hallucination_warnings, [])

            self.assertFalse(checked[1].quote_verified)
            self.assertTrue(any("GBZ 158" in w for w in checked[1].hallucination_warnings))
            self.assertTrue(any("2025" in w for w in checked[1].hallucination_warnings))

            self.assertTrue(any("限值幻觉" in w for w in checked[2].hallucination_warnings))
        finally:
            kb.close()

    def test_run_external_blind_audit_end_to_end_with_mock_client(self) -> None:
        kb = StandardsRepository()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                docx_path = Path(tmp) / "dummy.docx"
                doc = Document()
                doc.add_paragraph("1.1 工序中逸散的有机废气经车间集气罩捕集后送入RTO焚烧处理。")
                doc.add_paragraph("3.1.3 废气送新增一级冷凝+二级活性炭装置（DA011）排放。")
                doc.save(docx_path)

                mock_payload = json.dumps(
                    {
                        "score_total": 72,
                        "verdict": "修改后通过",
                        "summary": "发现 1 处废气路由跨章矛盾。",
                        "dimension_scores": [
                            {"dimension": "跨章节与表正数据一致性", "max_score": 25, "score": 15, "note": "RTO与DA011未对齐"},
                            {"dimension": "工程工艺与防护应急逻辑自洽性", "max_score": 25, "score": 17, "note": ""},
                            {"dimension": "法规标准与职业卫生技术合规性", "max_score": 20, "score": 18, "note": ""},
                            {"dimension": "评价结论合规性与严密性", "max_score": 15, "score": 12, "note": ""},
                            {"dimension": "公文质量与去AI味审校", "max_score": 15, "score": 10, "note": ""},
                        ],
                        "findings": [
                            {
                                "severity": "critical",
                                "category": "工程工艺",
                                "location": "1.1、3.1.3",
                                "quote": "送入RTO焚烧处理；新增一级冷凝+二级活性炭装置（DA011）",
                                "conflict_basis": "前文写接入RTO，后文写直排DA011，废气治理路由前后不一致。",
                                "suggestion": "统一废气最终治理路线并核实RTO是否衔接。",
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
                mock = MockLLMClient([f"```json\n{mock_payload}\n```"])
                raw_out = Path(tmp) / "raw.txt"

                report = run_external_blind_audit(
                    docx_path=docx_path,
                    project_id="dummy_proj",
                    kb=kb,
                    models=["Doubao-Seed-2.1-Pro-max"],
                    raw_output_path=raw_out,
                    client=mock,
                )
                self.assertEqual(report.score_total, 72)
                self.assertEqual(report.verdict, "修改后通过")
                self.assertEqual(report.verified_quote_count, 1)
                self.assertEqual(report.hallucination_flagged_count, 0)
                self.assertEqual(report.findings[0].severity, "致命")
                self.assertTrue(mock.calls[0]["stream"])
                self.assertTrue(raw_out.exists())

                single_md = render_single_audit_markdown(report)
                summary_md = render_unified_summary_markdown([report])
                self.assertIn("原文已核验", single_md)
                self.assertIn("dummy_proj", summary_md)
        finally:
            kb.close()


if __name__ == "__main__":
    unittest.main()
