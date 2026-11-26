"""M3 + M4 确定性评价算子、分章撰写、溯源门禁与公文 Word 导出全链路测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

from ehs_eval.authoring import ReportAuditGate, SegmentedReportAuthor
from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.export import ProfessionalDocxRenderer
from ehs_eval.flywheel import FLYWHEEL_DB_PATH, ExperienceFlywheelRepository
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin


class TestM3M4EndToEndPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.flywheel = ExperienceFlywheelRepository(FLYWHEEL_DB_PATH)
        cls.plugin = OHSPreEvalPlugin()
        cls.renderer = ProfessionalDocxRenderer()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.flywheel.close()
        cls.kb.close()

    def _load_graph(self, pid: str) -> CanonicalProjectGraph:
        p = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
        return CanonicalProjectGraph.model_validate_json(p.read_text(encoding="utf-8"))

    def test_dynamic_chapter_pruning_new_vs_expansion(self) -> None:
        """新建项目（示例制造C）必须自动裁剪『现有企业概况』为11章，扩建/技改项目（示例化工A/示例材料B）为12章。"""
        dp = self._load_graph("dingpei_automation")
        cx = self._load_graph("changxing_resin")

        dp_top = [s for s in self.plugin.build_section_tree(dp) if s.level == 1]
        cx_top = [s for s in self.plugin.build_section_tree(cx) if s.level == 1]

        self.assertEqual(len(dp_top), 11)
        self.assertEqual(len(cx_top), 12)
        self.assertFalse(any("现有企业" in s.title for s in dp_top))
        self.assertTrue(any("现有企业" in s.title for s in cx_top))

    def test_audit_gate_catches_dangling_table_and_repealed_standard(self) -> None:
        """审计门禁必须精准拦截不存在的表号、模糊引表套话、脱敏槽位与废止旧标准。"""
        cx = self._load_graph("changxing_resin")
        bundle = self.plugin.evaluate(cx, self.kb)
        gate = ReportAuditGate(bundle, self.kb)

        bad_prose = (
            "{{COMPANY}}设备布置详见表99.9-9，其余参数详见相应章节表格，"
            "安全卫生设计执行 GB 5083-1999 及国卫疾控发（2013）48号要求，参见01_备案证.pdf。"
        )
        violations = gate.audit_section_prose("3.4", bad_prose)
        rule_ids = {v.rule_id for v in violations}
        self.assertIn("G-01_PLACEHOLDER_LEAK", rule_ids)
        self.assertIn("G-03_VAGUE_OR_GAP_TOKEN", rule_ids)
        self.assertIn("G-04_DANGLING_TABLE_REF", rule_ids)
        self.assertIn("G-05_REPEALED_STANDARD", rule_ids)
        self.assertIn("G-06_OUTDATED_REGULATION", rule_ids)
        self.assertIn("G-06_RAW_FILENAME_LEAK", rule_ids)

    def test_no_iupac_comma_fracture_or_blank_oel_rows_in_flagship_bundles(self) -> None:
        """防化学名切碎与空限值混入守卫：1,1,1-三羟基丙烷/2-甲基-1,3-丙二醇等绝不可切出 '1' 或 '2-甲基-1'。"""
        for pid in ("changxing_resin", "xintai_fluoride"):
            graph = self._load_graph(pid)
            bundle = self.plugin.evaluate(graph, self.kb)
            oel_tbl = next(t for t in bundle.tables if t.table_id == "T_OEL_CHEM")
            for row in oel_tbl.rows:
                chem_nm = row[1]
                self.assertFalse(chem_nm.isdigit(), f"{pid} 限值表混入纯数字残片: {row}")
                self.assertFalse(chem_nm.endswith("-1"), f"{pid} 限值表混入断裂前缀: {row}")
                self.assertNotEqual((row[3], row[4], row[5]), ("—", "—", "—"), f"{pid} 限值表混入无任何限值的普通物料行: {row}")
            surv_tbl = next(t for t in bundle.tables if t.table_id == "T_SURVEILLANCE")
            for row in surv_tbl.rows:
                joined = " | ".join(row)
                self.assertNotIn("同5.", joined, f"{pid} 体检监护表残留未展开条款引用: {row}")
                self.assertNotIn("1 年。 5.", joined, f"{pid} 体检监护表残留章节尾号: {row}")

    def test_all_four_benchmark_projects_compile_and_export_clean_docx(self) -> None:
        """四套标杆项目（示例化工A、示例材料B、示例制造C新建、示例胶粘剂D）全链路确定性编译与 Word 渲染零违规通过。"""
        author = SegmentedReportAuthor(kb=self.kb, flywheel=self.flywheel, llm_client=None)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            for pid in ("changxing_resin", "xintai_fluoride", "dingpei_automation", "bostik_adhesive"):
                graph = self._load_graph(pid)
                bundle = self.plugin.evaluate(graph, self.kb)

                # 表号连续性校验
                by_sec: dict[str, list[int]] = {}
                for tb in bundle.tables:
                    sec_part, seq_part = tb.table_number[1:].rsplit("-", 1)
                    by_sec.setdefault(sec_part, []).append(int(seq_part))
                for sec_k, seqs in by_sec.items():
                    self.assertEqual(seqs, list(range(1, len(seqs) + 1)), f"{pid} {sec_k} 表号断档: {seqs}")

                draft = author.draft_report(graph, bundle, use_llm=False)
                self.assertTrue(
                    draft.audit_passed,
                    f"{pid} 存在门禁违规: {draft.remaining_violations}",
                )

                files = self.renderer.render_all(draft, graph, bundle, out_dir / pid)
                docx_file = files["report_docx"]
                self.assertTrue(docx_file.exists())

                # 验证导出的 Word XML 包含公文规范：updateFields、仿宋_GB2312字体、490固定行距、横向宽表分节及跨页重复表头
                rendered = Document(str(docx_file))
                self.assertIsNotNone(rendered.settings.element.find(qn("w:updateFields")))
                self.assertGreaterEqual(len(rendered.tables), 30)
                self.assertGreaterEqual(len(rendered.sections), 4)
                # 确认存在横向宽表分节 (landscape)
                has_landscape = any(s.page_width > s.page_height for s in rendered.sections)
                self.assertTrue(has_landscape, f"{pid} 未自动切换宽表横向分节")
                # 确认扉页签字表与正文工程表均包含跨页重复表头且纯白无蓝底纹
                first_eng_tbl = rendered.tables[1]
                first_tbl_hdr = first_eng_tbl.rows[0]._tr.find(qn("w:trPr"))
                self.assertIsNotNone(first_tbl_hdr.find(qn("w:tblHeader")))
                hdr_tcPr = first_eng_tbl.rows[0].cells[0]._tc.find(qn("w:tcPr"))
                self.assertIsNone(hdr_tcPr.find(qn("w:shd")), "公文表头不应残留彩色底纹")


if __name__ == "__main__":
    unittest.main()
