"""上线前质量歼灭战 · 模块4：Word 智能不等宽表格、精确 TOC/页脚/尾页净化与 300-DPI 工艺图精炼重绘回归测试。"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
import re
import tempfile
import unittest

from docx import Document
from docx.oxml.ns import qn
from PIL import Image, ImageDraw

from ehs_eval.authoring import SegmentedReportAuthor
from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.export.diagram_renderer import (
    _NO_LEADING_PUNCT,
    _clean_location_name,
    _extract_clean_process_steps,
    _filter_line_relevant_hazards,
    _infer_step_hazards_and_controls,
    _load_cjk_font,
    _measure_text,
    _prioritize_core_ccp_titles,
    _wrap_cjk_text,
    render_plant_zonation_map_png,
    render_process_hazard_flowchart_png,
    render_wind_rose_png,
)
from ehs_eval.export.docx_renderer import (
    ProfessionalDocxRenderer,
    _compute_smart_column_widths_cm,
    _normalize_official_text,
    _sanitize_archive_doc_title,
)
from ehs_eval.flywheel import FLYWHEEL_DB_PATH, ExperienceFlywheelRepository
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin


def _read_table_grid_widths(table) -> list[int]:
    grid = table._tbl.find(qn("w:tblGrid"))
    if grid is None:
        return []
    return [int(gc.get(qn("w:w"))) for gc in grid.findall(qn("w:gridCol"))]


def _collect_all_docx_text(doc: Document) -> str:
    chunks: list[str] = []
    for p in doc.paragraphs:
        if p.text:
            chunks.append(p.text)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if cell.text:
                    chunks.append(cell.text)
    for sec in doc.sections:
        for p in sec.header.paragraphs:
            if p.text:
                chunks.append(p.text)
        for p in sec.footer.paragraphs:
            if p.text:
                chunks.append(p.text)
    return "\n".join(chunks)


class TestFixDocxLayoutAndDiagrams(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.flywheel = ExperienceFlywheelRepository(FLYWHEEL_DB_PATH)
        cls.plugin = OHSPreEvalPlugin()
        cls.author = SegmentedReportAuthor(kb=cls.kb, flywheel=cls.flywheel, llm_client=None)
        cls.renderer = ProfessionalDocxRenderer()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.flywheel.close()
        cls.kb.close()

    def _load_graph(self, pid: str) -> CanonicalProjectGraph:
        p = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
        return CanonicalProjectGraph.model_validate_json(p.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------
    # 1. 智能不等宽列宽引擎测试
    # ------------------------------------------------------------------
    def test_smart_column_widths_checklist_and_risk_table(self) -> None:
        # 5列检查表（纵向 15.7cm）
        chk_hdr = [["序号", "卫生要求", "检查依据", "本项目核查情况", "评价"]]
        chk_rows = [
            [
                "1",
                "产生职业病危害的工业企业选址应避开人口密集区及自然疫源地，并符合园区规划。",
                "GBZ 1—2010 §5.1.1",
                "拟建厂址位于合规化工园区内，周边500m无居民住宅及学校医院等敏感目标，符合选址要求。",
                "符合",
            ]
        ]
        w_chk = _compute_smart_column_widths_cm(chk_hdr, chk_rows, 15.7)
        self.assertEqual(len(w_chk), 5)
        self.assertAlmostEqual(sum(w_chk), 15.7, places=2)
        self.assertGreaterEqual(w_chk[0], 0.90)
        self.assertLessEqual(w_chk[0], 1.15)
        self.assertGreaterEqual(w_chk[4], 1.30)
        self.assertLessEqual(w_chk[4], 1.95)
        self.assertGreater(w_chk[3], 4.0)
        self.assertGreater(max(w_chk) / min(w_chk), 3.5)

        # 11列 GBZ/T 298 风险评价表（横向 24.7cm）
        risk_hdr = [
            [
                "序号",
                "危害因素",
                "类别",
                "评估方法",
                "危害等级(HR)",
                "HR赋分依据",
                "接触等级(ER)",
                "ER核算依据",
                "风险指数(R)与等级",
                "COSHH控制分级",
                "风险评价结论",
            ]
        ]
        risk_rows = [
            [
                "1",
                "苯乙烯",
                "化学毒物",
                "综合指数法",
                "3",
                "GBZ/T 298 表2 急性毒性LD50及IARC 2A类致癌性综合赋分HR=3",
                "2",
                "结合密闭管输、局部排风罩控制风速及类比检测占标率<50%核算综合接触等级ER=2",
                "R=2.45 (低风险)",
                "CS2 工程控制",
                "风险可接受，持续落实密闭排风",
            ]
        ]
        w_risk = _compute_smart_column_widths_cm(risk_hdr, risk_rows, 24.7)
        self.assertEqual(len(w_risk), 11)
        self.assertAlmostEqual(sum(w_risk), 24.7, places=2)
        self.assertLessEqual(w_risk[0], 1.15)
        self.assertGreater(w_risk[5], 3.2)
        self.assertGreater(w_risk[7], 3.2)
        self.assertGreater(max(w_risk) / min(w_risk), 3.0)

    # ------------------------------------------------------------------
    # 2. 公文文本清洗、地址清洗与文件名防泄漏测试
    # ------------------------------------------------------------------
    def test_official_text_and_archive_title_normalization(self) -> None:
        raw = "供气量6.5×104 Nm3/h，压力1.6~2.5Mpa，储罐200m3，面积500m2，在『示例化工A(常熟）项目（一期)』位于江苏省:苏州市_常熟经济技术开发区江苏省常熟经济开发区沿江工业区兴港路15号。"
        norm = _normalize_official_text(raw)
        self.assertIn("Nm³", norm)
        self.assertIn("MPa", norm)
        self.assertIn("200m³", norm)
        self.assertIn("500m²", norm)
        self.assertIn("“示例化工A（常熟）项目（一期）”", norm)
        self.assertNotIn("『", norm)
        self.assertNotIn("』", norm)
        self.assertNotIn("江苏省:苏州市_", norm)

        full_loc, short_loc = _clean_location_name(
            "江苏省:苏州市_常熟经济技术开发区江苏省常熟经济开发区沿江工业区兴港路15号"
        )
        self.assertNotIn(":", full_loc)
        self.assertNotIn("_", full_loc)
        self.assertEqual(full_loc.count("江苏"), 1)
        self.assertEqual(short_loc, "江苏省常熟经济技术开发区")

        full_loc2, short_loc2 = _clean_location_name(
            "江苏省:苏州市_苏州常熟市海虞镇江苏常熟新材料产业园海丰路88号"
        )
        self.assertNotIn(":", full_loc2)
        self.assertNotIn("_", full_loc2)
        self.assertEqual(full_loc2.count("江苏"), 1)
        self.assertEqual(full_loc2.count("苏州"), 1)
        self.assertIn("常熟新材料产业园", short_loc2)

        # SIM_CORPUS_SOURCE 与预评备案稿文件名必须严格屏蔽
        t1 = _sanitize_archive_doc_title("SIM_CORPUS_SOURCE", "示例胶粘剂D--职业卫生预评（备案稿）0510.docx", "C02_可研或初设项目概况")
        t2 = _sanitize_archive_doc_title("SIM_CORPUS_SOURCE", "示例自动化制造有限公司  新建项目 职业卫生预评（备案稿）.docx", "C02_可研或初设项目概况")
        self.assertEqual(t1, "《建设项目工程技术方案与生产工艺基础资料汇编》")
        self.assertEqual(t2, "《建设项目工程技术方案与生产工艺基础资料汇编》")

    # ------------------------------------------------------------------
    # 3. 避头点折行逻辑（杜绝孤立行首标点）
    # ------------------------------------------------------------------
    def test_wrap_cjk_text_no_leading_punctuation(self) -> None:
        probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        font = _load_cjk_font(30, bold=False)
        sample = (
            "本装置采用管道密闭输送，并设置局部排风罩；经冷凝回收后送入二级活性炭吸附或RTO蓄热焚烧净化。"
            "在反应釜（190～240℃）、稀释槽（58～68℃）及灌装工位均设置有毒气体报警仪、喷淋洗眼器！"
        )
        for max_w in (180, 240, 310, 385, 450, 520, 610):
            lines = _wrap_cjk_text(probe, sample, font, max_w)
            self.assertTrue(lines)
            for ln in lines:
                w, _ = _measure_text(probe, ln, font)
                self.assertLessEqual(w, max_w, f"宽度超限 max_w={max_w}: {ln!r} ({w})")
                self.assertNotIn(
                    ln[0],
                    _NO_LEADING_PUNCT,
                    f"发现行首孤立标点 max_w={max_w}: {ln!r} in {lines}",
                )

    # ------------------------------------------------------------------
    # 4. 工艺图工序提炼（4~6步）与产害/防护理化属性精准匹配
    # ------------------------------------------------------------------
    def test_process_flowchart_steps_and_chemistry_matching_across_benchmarks(self) -> None:
        # (a) 示例化工A线：剔除热力/股权/消防噪声，4~6步，主产害含苯乙烯/酸酐不含锑/锰
        cx = self._load_graph("changxing_resin")
        cx_bundle = self.plugin.evaluate(cx, self.kb)
        cx_haz = [
            r[1].replace("［高毒］", "").strip()
            for t in cx_bundle.tables
            if t.table_id in ("T_HEALTH_CHEM", "T_HEALTH_PHYS")
            for r in t.rows
            if len(r) >= 2
        ]
        cx_line = cx.process_lines[0]
        cx_rel = _filter_line_relevant_hazards(cx_line, cx_haz)
        self.assertTrue(any("苯乙烯" in h for h in cx_rel[:6]), f"示例化工A首要危害应含苯乙烯: {cx_rel[:6]}")
        cx_steps = _extract_clean_process_steps(cx_line, cx_rel)
        self.assertGreaterEqual(len(cx_steps), 4)
        self.assertLessEqual(len(cx_steps), 6)
        for st in cx_steps:
            self.assertLessEqual(len(st.name), 18)
            self.assertLessEqual(len(st.description), 68)
            self.assertNotIn("股权比例", st.description)
            self.assertNotIn("热力有限公司", st.description)
            self.assertNotIn("消防中队", st.description)
            hz, _ = _infer_step_hazards_and_controls(st, cx_rel, line_context=cx_line.name)
            self.assertNotIn("锑", hz)
            self.assertNotIn("锰", hz)
        cx_png = render_process_hazard_flowchart_png(cx_line, cx_haz)
        with Image.open(BytesIO(cx_png)) as im:
            self.assertGreaterEqual(im.height, 860)
            self.assertLessEqual(im.height, 2200)

        # (b) 示例材料B 3 条无机氟/酸产线：每条 4~6 步，防护严禁出现活性炭或 RTO！
        xt = self._load_graph("xintai_fluoride")
        xt_bundle = self.plugin.evaluate(xt, self.kb)
        xt_haz = [
            r[1].replace("［高毒］", "").strip()
            for t in xt_bundle.tables
            if t.table_id in ("T_HEALTH_CHEM", "T_HEALTH_PHYS")
            for r in t.rows
            if len(r) >= 2
        ]
        for pl in xt.process_lines:
            rel = _filter_line_relevant_hazards(pl, xt_haz)
            steps = _extract_clean_process_steps(pl, rel)
            self.assertGreaterEqual(len(steps), 4, f"{pl.name} 工序数过少: {len(steps)}")
            self.assertLessEqual(len(steps), 6, f"{pl.name} 工序数过多: {len(steps)}")
            for st in steps:
                _, ctrl = _infer_step_hazards_and_controls(st, rel, line_context=f"{pl.name} {pl.process_overview}")
                self.assertNotIn("活性炭", ctrl, f"无机酸产线 {pl.name}/{st.name} 严禁错配活性炭: {ctrl}")
                self.assertNotIn("RTO", ctrl, f"无机酸产线 {pl.name}/{st.name} 严禁错配RTO: {ctrl}")
            png = render_process_hazard_flowchart_png(pl, xt_haz)
            with Image.open(BytesIO(png)) as im:
                self.assertGreaterEqual(im.height, 860)
                self.assertLessEqual(im.height, 2200)

        # (c) 示例制造C塑料热熔挤出线：4~6 步，匹配热熔机头集气罩→二级活性炭
        dp = self._load_graph("dingpei_automation")
        dp_ctx = f"{dp.project_title.value} " + " ".join(m.name for m in dp.materials[:8]) + " " + " ".join(e.name for e in dp.equipment[:8])
        dp_steps = _extract_clean_process_steps(dp.process_lines[0], ["非甲烷总烃", "苯乙烯", "其他粉尘", "噪声", "高温"], project_context=dp_ctx)
        self.assertGreaterEqual(len(dp_steps), 4)
        self.assertLessEqual(len(dp_steps), 6)
        extrusion_step = next(s for s in dp_steps if "挤出" in s.name or "热熔" in s.name)
        _, dp_ctrl = _infer_step_hazards_and_controls(extrusion_step, ["非甲烷总烃", "苯乙烯", "噪声", "高温"], line_context=dp_ctx)
        self.assertIn("热熔机头集气罩", dp_ctrl)
        self.assertIn("二级活性炭吸附装置", dp_ctrl)

        # (d) 厂区总平面分区图紧凑高度与核心 CCP 优先排序
        ranked_ccp = _prioritize_core_ccp_titles(
            ["直接操作岗（锑及其化合物）", "直接操作岗（硫化氢）", "直接操作岗（苯乙烯）", "反应釜投料（顺丁烯二酸酐）"]
        )
        self.assertIn("苯乙烯", ranked_ccp[0])
        z_png = render_plant_zonation_map_png(dp, ccp_titles=ranked_ccp)
        with Image.open(BytesIO(z_png)) as im:
            self.assertGreaterEqual(im.height, 1000)
            self.assertLessEqual(im.height, 1500)

        # (e) 风玫瑰图地址脏符渲染无异常
        wr_png = render_wind_rose_png(
            "东南偏东风",
            "西南偏西风",
            "江苏省:苏州市_常熟经济技术开发区江苏省常熟经济开发区沿江工业区兴港路15号",
        )
        self.assertTrue(wr_png.startswith(b"\x89PNG\r\n\x1a\n"))

    # ------------------------------------------------------------------
    # 5. 四大标杆工程端到端 Word 导出全面核验
    # ------------------------------------------------------------------
    def test_end_to_end_docx_quality_gates_across_all_four_benchmarks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_root = Path(tmpdir)
            for pid in ("changxing_resin", "xintai_fluoride", "dingpei_automation", "bostik_adhesive"):
                graph = self._load_graph(pid)
                bundle = self.plugin.evaluate(graph, self.kb)
                draft = self.author.draft_report(graph, bundle, use_llm=False)
                files = self.renderer.render_all(draft, graph, bundle, out_root / pid)

                docx_path = files["report_docx"]
                audit_md = files["provenance_audit_md"].read_text(encoding="utf-8")
                self.assertIn("SHA-256", audit_md)

                doc = Document(str(docx_path))
                full_text = _collect_all_docx_text(doc)

                # 1. 全篇零『』、零脏地址、零原稿文件名与枚举码泄漏、零 SHA-256 印在 Word 中
                self.assertNotIn("『", full_text, f"{pid} Word 残留『")
                self.assertNotIn("』", full_text, f"{pid} Word 残留』")
                self.assertNotIn("江苏省:苏州市_", full_text, f"{pid} Word 残留脏地址符")
                self.assertNotIn("SIM_CORPUS_SOURCE", full_text, f"{pid} Word 泄漏 SIM_CORPUS_SOURCE")
                self.assertNotIn("示例胶粘剂D--职业卫生预评", full_text, f"{pid} Word 泄漏示例胶粘剂D原稿文件名")
                self.assertNotIn("示例自动化制造有限公司  新建项目", full_text, f"{pid} Word 泄漏示例制造C原稿文件名")
                self.assertNotIn("C01_立项批文", full_text, f"{pid} Word 泄漏枚举前缀 C01_")
                self.assertNotIn("C02_可研", full_text, f"{pid} Word 泄漏枚举前缀 C02_")
                self.assertNotIn("SHA-256", full_text, f"{pid} Word 不应印出 SHA-256")
                self.assertNotIn("生产工艺流程生产工艺流程", full_text, f"{pid} 图题出现叠字")

                # 2. 正文页脚严格为 “第 PAGE 页”，不含 NUMPAGES
                for sec in doc.sections[2:]:
                    ftr_xml = sec.footer._element.xml
                    self.assertIn("PAGE", ftr_xml, f"{pid} 正文页脚缺少 PAGE 域")
                    self.assertNotIn("NUMPAGES", ftr_xml, f"{pid} 正文页脚不应含 NUMPAGES 域")

                # 3. 扉页签字表固定列宽与默认签字占位
                sig_tbl = doc.tables[0]
                sig_grid = _read_table_grid_widths(sig_tbl)
                self.assertEqual(len(sig_grid), 6)
                self.assertIn("（见签字原件）", sig_tbl.rows[1].cells[1].text)
                self.assertIsNotNone(sig_tbl._tbl.tblPr.find(qn("w:tblLayout")))

                # 4. 正文工程表格全部设置 fixed 布局，且多列检查表/风险表 gridCol 差异倍数 > 2.5x
                max_ratio_seen = 1.0
                for tbl in doc.tables[1:]:
                    tbl_pr = tbl._tbl.tblPr
                    layout_el = tbl_pr.find(qn("w:tblLayout"))
                    self.assertIsNotNone(layout_el, f"{pid} 存在未设置 w:tblLayout 的表格")
                    self.assertEqual(layout_el.get(qn("w:type")), "fixed")
                    g_widths = _read_table_grid_widths(tbl)
                    if len(g_widths) >= 5 and min(g_widths) > 0:
                        max_ratio_seen = max(max_ratio_seen, max(g_widths) / min(g_widths))
                self.assertGreater(max_ratio_seen, 2.5, f"{pid} 表格列宽未体现智能不等宽差异: {max_ratio_seen:.2f}x")

                # 5. 目录包含文末两节无编号一级标题，且预估页码具备真实动态跨度
                toc_lines = [p.text for p in doc.paragraphs if "\t" in p.text and re.search(r"\t\d+$", p.text)]
                toc_joined = "\n".join(toc_lines)
                self.assertIn("附图与法定归档附件目录", toc_joined)
                self.assertIn("专家评审意见修改说明对照表", toc_joined)
                last_toc_page = int(toc_lines[-1].rsplit("\t", 1)[1])
                if pid in ("changxing_resin", "xintai_fluoride"):
                    self.assertGreater(last_toc_page, 60, f"{pid} 动态 TOC 末页预估过小: {last_toc_page}")

                # 6. 尾页归档附件表零 .pdf/.docx 文件名，专家评审表预留 6 行且行高 36pt (720 dxa)
                arch_tbl = doc.tables[-2]
                arch_txt = "\n".join(c.text for r in arch_tbl.rows for c in r.cells)
                self.assertFalse(re.search(r"\.(?:pdf|docx?)\b", arch_txt, flags=re.I), f"{pid} 归档表残留磁盘扩展名: {arch_txt}")
                self.assertIn("已核验归档", arch_txt)

                rev_tbl = doc.tables[-1]
                self.assertEqual(len(rev_tbl.rows), 7, f"{pid} 专家评审表应为1表头+6留空行")
                tr_h = rev_tbl.rows[1]._tr.find(qn("w:trPr")).find(qn("w:trHeight"))
                self.assertEqual(int(tr_h.get(qn("w:val"))), 720, f"{pid} 专家评审表留空行高应为 36pt (720 twips)")

                # 7. 附图目录图号与正文图号 1:1 匹配
                fig_tbl = doc.tables[-3]
                fig_nums_in_dir = [r.cells[1].text.strip() for r in fig_tbl.rows[1:]]
                self.assertIn("图1.7-1", fig_nums_in_dir)
                self.assertIn("图1.8-1", fig_nums_in_dir)
                if pid == "xintai_fluoride":
                    self.assertIn("图3.5.1-1", fig_nums_in_dir)
                    self.assertIn("图3.5.2-1", fig_nums_in_dir)
                    self.assertIn("图3.5.3-1", fig_nums_in_dir)


if __name__ == "__main__":
    unittest.main()
