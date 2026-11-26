"""Claude Opus 5.5 盲审 D4 图件与公文版式瑕疵通用根治验收测试集 (Module 4 · cure-docx-diagrams)。

覆盖验证：
1. 图内编号 100% 对齐正文真实题注（fig_label 向后兼容），彻底清除 "300 DPI"、"SSOT"、"OEL"、"（输入：SE）"、"默认长三角常熟"、虚构 15.8%/1.8% 风频等开发/调试痕迹；
2. 工艺产害流程图零跨行业误配词（无“灭菌”不写灭菌、无“聚合”不写聚合、无“萃取/精馏”不写萃取精馏、非 NMP 工序不写 NMP回收），过滤页码残片/公辅液氮储罐/动词乱句设备，严格保序并保留取样、加催化剂、分包装、兑稀等关键节点；
3. 总平面分区图贴合真实建筑与公辅（综合业务楼归入④厂前办公区、无罐区项目动态显示②原料与成品仓储区、无污水站/制氮项目动态显示真实公辅、过滤便携式四合一检测仪、四至括号完整闭合）；
4. Word 导出：总图与工艺图自动置入 A4 横向分节保证印刷字号清晰可读，空专家表诚实标注“（送审稿）”与闭环说明，非空专家表标注“（备案稿）”，彻底杜绝“济技术开发区”截断。
"""
from __future__ import annotations

from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from docx import Document
from docx.enum.section import WD_ORIENT
from PIL import Image, ImageDraw

from ehs_eval.authoring import SegmentedReportAuthor
from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import (
    BuildingFacility,
    CanonicalProjectGraph,
    CollectionCategory,
    EmergencyConfig,
    EnterpriseProfile,
    EquipmentAsset,
    MaterialItem,
    ProcessLine,
    ProjectNature,
    PublicUtilityItem,
    SiteEnvironment,
    SourceRef,
    TracedValue,
)
from ehs_eval.export.diagram_renderer import (
    _clean_location_name,
    _extract_clean_process_steps,
    _extract_equipment_mentions,
    _normalize_diagram_text,
    render_eval_procedure_png,
    render_plant_zonation_map_png,
    render_process_hazard_flowchart_png,
    render_qc_procedure_png,
    render_wind_rose_png,
)
from ehs_eval.export.docx_renderer import ProfessionalDocxRenderer, _normalize_official_text
from ehs_eval.flywheel import FLYWHEEL_DB_PATH, ExperienceFlywheelRepository
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin


@contextmanager
def _capture_drawn_texts():
    """拦截记录 PIL ImageDraw.ImageDraw.text 绘制到画布上的每一段真实可见文本。"""
    drawn: list[str] = []
    orig_text = ImageDraw.ImageDraw.text

    def _spy(self, xy, text, *args, **kwargs):
        if text:
            drawn.append(str(text))
        return orig_text(self, xy, text, *args, **kwargs)

    with patch.object(ImageDraw.ImageDraw, "text", _spy):
        yield drawn


def _src() -> SourceRef:
    return SourceRef(
        doc_id="doc_opus_cure",
        doc_name="可研技术文件.pdf",
        category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
        page=1,
        quote_snippet="Opus D4 制图与版式根治测试",
    )


def _collect_docx_all_text(doc: Document) -> str:
    parts: list[str] = []
    for p in doc.paragraphs:
        if p.text:
            parts.append(p.text)
    for tbl in doc.tables:
        for r in tbl.rows:
            for c in r.cells:
                if c.text:
                    parts.append(c.text)
    return "\n".join(parts)


class TestOpusCureDiagrams(unittest.TestCase):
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
    # 1. 图内编号对齐、开发术语清零、风玫瑰去虚构百分比与地址修复
    # ------------------------------------------------------------------
    def test_fig_label_alignment_and_zero_dev_or_debug_jargon(self) -> None:
        # 向后兼容无参调用 + 传入真实正文图号调用
        self.assertTrue(render_eval_procedure_png().startswith(b"\x89PNG"))
        self.assertTrue(render_qc_procedure_png().startswith(b"\x89PNG"))

        with _capture_drawn_texts() as eval_texts:
            png_eval = render_eval_procedure_png(fig_label="图1.7-1")
        with Image.open(BytesIO(png_eval)) as im:
            self.assertEqual(round(im.info["dpi"][0]), 300)
        joined_eval = "\n".join(eval_texts)
        self.assertIn("图1.7-1", joined_eval)
        self.assertNotIn("图 1-1", joined_eval)
        self.assertNotIn("300 DPI", joined_eval)

        with _capture_drawn_texts() as qc_texts:
            render_qc_procedure_png(fig_label="图1.8-1")
        joined_qc = "\n".join(qc_texts)
        self.assertIn("图1.8-1", joined_qc)
        self.assertNotIn("图 1-2", joined_qc)
        self.assertIn("工程基础数据一致性核查", joined_qc)
        for forbidden in ("SSOT", "OEL", "GBZ 331", "300 DPI"):
            self.assertNotIn(forbidden, joined_qc, f"质控图残留开发或待核实术语: {forbidden}")

        # 风玫瑰图：示例制造C地址（修复“号创晋产业园”）+ 示例化工A缺省主导风（修复“输入：缺省”与“15.8%”）
        with _capture_drawn_texts() as wr_dp_texts:
            render_wind_rose_png(
                "SE",
                "SW",
                "常熟市辛庄镇新阳大道156号创晋产业园13幢",
                fig_label="图2.1.2-1",
            )
        joined_wr_dp = "\n".join(wr_dp_texts)
        self.assertIn("图2.1.2-1", joined_wr_dp)
        self.assertNotIn("图 2-1", joined_wr_dp)
        self.assertIn("（常熟市辛庄镇创晋产业园）", joined_wr_dp)
        self.assertNotIn("（号创晋产业园）", joined_wr_dp)
        self.assertIn("主导风向与最小频率风向方位关系示意", joined_wr_dp)
        for forbidden in ("（输入：", "输入：SE", "输入：SW", "缺省", "长三角常熟", "15.8%", "1.8%", "300 DPI", "夏季各方位"):
            self.assertNotIn(forbidden, joined_wr_dp, f"风玫瑰图残留禁用字样: {forbidden}")

        with _capture_drawn_texts() as wr_cx_texts:
            render_wind_rose_png(
                None,
                "西南方向",
                "江苏省常熟经济技术开发区沿江工业区兴港路15号",
                fig_label="图3.1.2-1",
            )
        joined_wr_cx = "\n".join(wr_cx_texts)
        self.assertIn("图3.1.2-1", joined_wr_cx)
        self.assertIn("江苏省常熟经济技术开发区", joined_wr_cx)
        for forbidden in ("（输入：", "缺省", "默认长三角", "15.8%", "1.8%", "300 DPI"):
            self.assertNotIn(forbidden, joined_wr_cx)

        # 当显式传入真实风频统计表时，正常展示真实百分比
        with _capture_drawn_texts() as wr_real_texts:
            render_wind_rose_png(
                "SE",
                "WSW",
                "江苏省常熟市海虞镇常熟新材料产业园海丰路88号",
                fig_label="图3.1.2-1",
                summer_dominant_wind="SE",
                wind_frequencies={"SE": 16.4, "ESE": 12.1, "WSW": 2.1},
            )
        joined_wr_real = "\n".join(wr_real_texts)
        self.assertIn("常熟新材料产业园", joined_wr_real)
        self.assertIn("16.4%", joined_wr_real)
        self.assertIn("2.1%", joined_wr_real)

    def test_location_and_official_text_truncation_guards(self) -> None:
        self.assertEqual(
            _clean_location_name("常熟市辛庄镇新阳大道156号创晋产业园13幢")[1],
            "常熟市辛庄镇创晋产业园",
        )
        full_xt, short_xt = _clean_location_name("江苏省常熟市海虞镇常熟新材料产业园海丰路88号")
        self.assertIn("常熟新材料产业园", full_xt)
        self.assertIn("常熟新材料产业园", short_xt)

        self.assertEqual(_normalize_diagram_text("工况：4 0℃ 以下"), "工况：40℃ 以下")
        self.assertEqual(
            _normalize_official_text("位于济技术开发区周边", zone_full_name="常熟经济技术开发区"),
            "位于常熟经济技术开发区周边",
        )
        self.assertEqual(_normalize_official_text("位于济技术开发区周边"), "位于经济技术开发区周边")

    # ------------------------------------------------------------------
    # 2. 工艺流程图：误匹配词清零、工序保序、设备名词净化、关键节点保留
    # ------------------------------------------------------------------
    def test_process_flowchart_cures_across_bostik_changxing_xintai_dingpei(self) -> None:
        # 1) 设备提取器绝不把动词短语当设备
        self.assertEqual(
            _extract_equipment_mentions("打开反应釜投料口，人工将物料依次投到反应釜内，盖上反应釜投料口盖子"),
            ["反应釜"],
        )
        self.assertEqual(
            _extract_equipment_mentions("先将石灰石加入到反应釜中，再向反应釜中加入外购盐酸"),
            ["反应釜"],
        )

        # 2) 示例材料B 3 条产线逐一严苛核验
        xt = self._load_graph("xintai_fluoride")
        xt_bundle = self.plugin.evaluate(xt, self.kb)
        xt_haz = [r[1] for t in xt_bundle.tables if t.table_id in ("T_HEALTH_CHEM", "T_HEALTH_PHYS") for r in t.rows]

        # 产线 0：氢氟酸及氯化钾（严禁出现“灭菌”或“生产工艺流程如下： 1”）
        with _capture_drawn_texts() as xt0_texts:
            render_process_hazard_flowchart_png(xt.process_lines[0], xt_haz, fig_label="图3.5.1-1")
        j_xt0 = "\n".join(xt0_texts)
        self.assertIn("图3.5.1-1", j_xt0)
        self.assertNotIn("图 3-1", j_xt0)
        for bad in ("灭菌", "生产工艺流程如下", "NMP回收", "300 DPI"):
            self.assertNotIn(bad, j_xt0, f"示例材料B HF/KCl 工艺图出现禁用词: {bad}")

        # 产线 1：氯化钙（第 1 步必须是石灰石加酸反应，严禁倒排至第 6 步；严禁出现“聚合”、“萃取精馏”、“496 10.2”、设备动词乱句）
        cacl2_steps = _extract_clean_process_steps(xt.process_lines[1], xt_haz)
        self.assertIn("石灰石", cacl2_steps[0].name + cacl2_steps[0].description)
        self.assertEqual(cacl2_steps[0].equipment_names, ["反应釜"])
        with _capture_drawn_texts() as xt1_texts:
            render_process_hazard_flowchart_png(xt.process_lines[1], xt_haz, fig_label="图3.5.2-1")
        j_xt1 = "\n".join(xt1_texts)
        self.assertIn("图3.5.2-1", j_xt1)
        self.assertIn("氯化氢", j_xt1)
        for bad in ("聚合", "萃取", "精馏", "496 10.2", "设备：加入到反应釜", "加入到反应釜、", "灭菌", "NMP回收"):
            self.assertNotIn(bad, j_xt1, f"示例材料B CaCl2 工艺图出现禁用词: {bad}")

        # 产线 2：氟化盐 KBF4（溶解步严禁串入“石灰石粉尘”，合成步必须同时标出氟化氢与氯化氢）
        with _capture_drawn_texts() as xt2_texts:
            render_process_hazard_flowchart_png(xt.process_lines[2], xt_haz, fig_label="图3.5.3-1")
        j_xt2 = "\n".join(xt2_texts)
        self.assertIn("图3.5.3-1", j_xt2)
        self.assertNotIn("石灰石粉尘", j_xt2)
        self.assertIn("氟化氢", j_xt2)
        self.assertIn("氯化氢", j_xt2)

        # 3) 示例胶粘剂D PUR 热熔胶产线（保留取样、加催化剂、洁净房分包装、洗釜；投料步不含 NMP；相邻步骤不重复同一机理；设备无乱句）
        bk = self._load_graph("bostik_adhesive")
        bk_bundle = self.plugin.evaluate(bk, self.kb)
        bk_haz = [r[1] for t in bk_bundle.tables if t.table_id in ("T_HEALTH_CHEM", "T_HEALTH_PHYS") for r in t.rows]
        bk_steps = _extract_clean_process_steps(bk.process_lines[0], bk_haz)
        rxns_non_empty = [s.reaction_equation_or_mechanism for s in bk_steps if s.reaction_equation_or_mechanism]
        self.assertEqual(len(rxns_non_empty), len(set(rxns_non_empty)), f"示例胶粘剂D工序重复同一机理: {rxns_non_empty}")

        with _capture_drawn_texts() as bk_texts:
            render_process_hazard_flowchart_png(bk.process_lines[0], bk_haz, fig_label="图3.5.1-1")
        j_bk = "\n".join(bk_texts)
        self.assertIn("取样", j_bk)
        self.assertIn("催化剂", j_bk)
        self.assertIn("分包装", j_bk)
        for bad in ("打开反应釜", "工将物料依次投到反应釜", "盖上反应釜", "灭菌"):
            self.assertNotIn(bad, j_bk, f"示例胶粘剂D工艺图出现乱句或误配词: {bad}")

        # 4) 示例化工A不饱和聚酯树脂产线（过滤公辅“液氮储罐蒸发器”，保留苯乙烯兑稀，零“NMP回收”、零“灭菌”、零“4 0℃”、零断词）
        cx = self._load_graph("changxing_resin")
        cx_bundle = self.plugin.evaluate(cx, self.kb)
        cx_haz = [r[1] for t in cx_bundle.tables if t.table_id in ("T_HEALTH_CHEM", "T_HEALTH_PHYS") for r in t.rows]
        with _capture_drawn_texts() as cx_texts:
            render_process_hazard_flowchart_png(cx.process_lines[0], cx_haz, fig_label="图3.5.1-1")
        j_cx = "\n".join(cx_texts)
        self.assertIn("苯乙烯", j_cx)
        self.assertIn("兑稀", j_cx)
        for bad in ("液氮储罐", "液氮蒸发器", "NMP回收", "灭菌", "4 0℃", "预与溶剂"):
            self.assertNotIn(bad, j_cx, f"示例化工A工艺图残留瑕疵: {bad}")

        # 5) 示例制造C塑料载带产线（剔除末尾孤立“检测工艺流程：”）
        dp = self._load_graph("dingpei_automation")
        with _capture_drawn_texts() as dp_texts:
            render_process_hazard_flowchart_png(
                dp.process_lines[0],
                ["非甲烷总烃", "其他粉尘", "噪声", "高温"],
                fig_label="图2.5.1-1",
            )
        j_dp = "\n".join(dp_texts)
        self.assertNotIn("检测工艺流程：", j_dp)
        self.assertNotIn("NMP回收", j_dp)

    # ------------------------------------------------------------------
    # 3. 总平面分区图：建筑精准归区、动态无罐区/无污水站、过滤便携检测仪、括号完整
    # ------------------------------------------------------------------
    def test_plant_zonation_dynamic_zones_and_portable_detector_filter(self) -> None:
        # 1) 示例胶粘剂D：综合业务楼与门卫必须归入 ④ 厂前行政办公与生活服务区，绝不在 ① 主体生产区
        bk = self._load_graph("bostik_adhesive")
        from ehs_eval.export.diagram_renderer import _classify_building_zone

        self.assertEqual(_classify_building_zone("生产区", "综合业务楼"), 3)
        self.assertEqual(_classify_building_zone("公辅区", "门卫"), 3)
        self.assertEqual(_classify_building_zone("行政办公区", "研发楼"), 3)

        # 2) 示例制造C（租赁厂房塑料挤出，无储罐、无污水站、无制氮站）
        dp = self._load_graph("dingpei_automation")
        with _capture_drawn_texts() as dp_z_texts:
            render_plant_zonation_map_png(dp, fig_label="图2.3.1-1")
        j_dp_z = "\n".join(dp_z_texts)
        self.assertIn("图2.3.1-1", j_dp_z)
        self.assertIn("② 原料与成品仓储区", j_dp_z)
        self.assertIn("③ 配电、空压、废气处理及公辅设施区", j_dp_z)
        for hallucinated in ("罐区", "化学品装卸", "污水站", "污水处理站", "空压制氮", "300 DPI"):
            self.assertNotIn(hallucinated, j_dp_z, f"示例制造C总平面图凭空画出不存在设施: {hallucinated}")

        # 3) 示例材料B（含便携式四合一检测仪干扰 + 四至括号“（50m）”、“空地（相邻）” + 现状表号“根据表3.3-1检查”）
        xt = self._load_graph("xintai_fluoride")
        xt_with_portable = xt.model_copy(
            update={
                "emergency_configs": [
                    EmergencyConfig(
                        category="气体报警仪",
                        item_name="便携式四合一气体检测仪",
                        specification_or_medium="艾伊科技AGH6100（便携四合一）",
                        location="个体随身携带",
                    ),
                    *xt.emergency_configs,
                ]
            }
        )
        with _capture_drawn_texts() as xt_z_texts:
            render_plant_zonation_map_png(xt_with_portable, fig_label="图3.3.1-1")
        j_xt_z = "\n".join(xt_z_texts)
        self.assertIn("图3.3.1-1", j_xt_z)
        self.assertNotIn("AGH6100", j_xt_z)
        self.assertNotIn("四合一", j_xt_z)
        self.assertNotIn("根据表3.3-1检查", j_xt_z)
        self.assertIn("（50m）", j_xt_z)
        self.assertIn("空地（相邻）", j_xt_z)
        self.assertIn("海丰路（相邻）", j_xt_z)
        self.assertNotIn("20-副产品酸罐\n", j_xt_z)
        # 验证无悬空半截左括号
        for line_txt in xt_z_texts:
            if "（" in line_txt:
                self.assertEqual(line_txt.count("（"), line_txt.count("）"), f"总图出现未闭合括号: {line_txt!r}")

    # ------------------------------------------------------------------
    # 4. Word 端到端：封面送审稿/备案稿诚实切换、总图与工艺图横向大版心、零“济技术开发区”
    # ------------------------------------------------------------------
    def test_docx_honest_cover_stage_landscape_diagrams_and_no_zone_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)

            # A) 未传入专家评审意见时 -> 封面显示“（送审稿）”，文末注明“（供专家技术评审会后逐条填写闭环归档）”
            bk = self._load_graph("bostik_adhesive")
            bk_bundle = self.plugin.evaluate(bk, self.kb)
            bk_draft = self.author.draft_report(bk, bk_bundle, use_llm=False)
            out_sub = self.renderer.render_all(bk_draft, bk, bk_bundle, root / "bk_submit")
            doc_sub = Document(str(out_sub["report_docx"]))
            cover_paras = [p.text.strip() for p in doc_sub.paragraphs[:18] if p.text.strip()]
            self.assertIn("（送审稿）", cover_paras)
            self.assertNotIn("（备案稿）", cover_paras)

            full_bk_txt = _collect_docx_all_text(doc_sub)
            self.assertIn("（供专家技术评审会后逐条填写闭环归档）", full_bk_txt)
            # 确认全书零断头“济技术开发区”
            self.assertEqual(len(re.findall(r"(?<!经)济技术开发区", full_bk_txt)), 0)

            # 验证总平面图与工艺流程图自动置入横向分节且内嵌显示宽度显著放大（≥18.5cm）
            landscape_secs = [s for s in doc_sub.sections if s.orientation == WD_ORIENT.LANDSCAPE]
            self.assertGreaterEqual(len(landscape_secs), 2)
            shape_widths_cm = [sh.width.cm for sh in doc_sub.inline_shapes]
            self.assertEqual(len(shape_widths_cm), 5)
            # 第 4 张（总平面图）与第 5 张（工艺流程图）位于横向分节，宽度远超纵向 15.6cm
            self.assertGreaterEqual(shape_widths_cm[3], 18.0, f"总平面图内嵌宽度过小: {shape_widths_cm[3]:.2f}cm")
            self.assertGreaterEqual(shape_widths_cm[4], 18.0, f"工艺流程图内嵌宽度过小: {shape_widths_cm[4]:.2f}cm")

            # B) 传入真实专家评审修改意见时 -> 封面切换为“（备案稿）”
            out_fil = self.renderer.render_all(
                bk_draft,
                bk,
                bk_bundle,
                root / "bk_filing",
                expert_review_items=[
                    {
                        "opinion": "补充洁净室分包装岗位局部排风风量核算。",
                        "response": "已在第6章表6.1-2补充洁净室分包装工位排风罩参数。",
                        "section_ref": "6.1 / 表6.1-2",
                    }
                ],
            )
            doc_fil = Document(str(out_fil["report_docx"]))
            cover_fil = [p.text.strip() for p in doc_fil.paragraphs[:18] if p.text.strip()]
            self.assertIn("（备案稿）", cover_fil)
            self.assertNotIn("（送审稿）", cover_fil)
            full_fil_txt = _collect_docx_all_text(doc_fil)
            self.assertNotIn("（供专家技术评审会后逐条填写闭环归档）", full_fil_txt)
            self.assertIn("补充洁净室分包装岗位局部排风风量核算", full_fil_txt)

    def test_ast_zero_enterprise_hardcoding_in_export_renderers(self) -> None:
        """AST 级校验 diagram_renderer.py 与 docx_renderer.py 代码字面量零企业硬编码。"""
        import ast

        forbidden_corps = ("示例胶粘剂D", "示例化工A", "示例材料B", "示例制造C", "创晋", "星科", "示例企业G", "示例企业H", "示例新能源E", "示例企业F")
        for rel_p in ("src/ehs_eval/export/diagram_renderer.py", "src/ehs_eval/export/docx_renderer.py"):
            src_file = Path(__file__).resolve().parents[1] / rel_p
            tree = ast.parse(src_file.read_text(encoding="utf-8"), filename=rel_p)
            # 排除模块/函数级 docstring 后扫描全部运行时字符串常量
            doc_nodes: set[int] = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if (
                        node.body
                        and isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Constant)
                        and isinstance(node.body[0].value.value, str)
                    ):
                        doc_nodes.add(id(node.body[0].value))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_nodes:
                    for corp in forbidden_corps:
                        self.assertNotIn(
                            corp,
                            node.value,
                            f"{rel_p}:{getattr(node, 'lineno', '?')} 运行时字符串硬编码企业名 {corp!r}: {node.value!r}",
                        )


if __name__ == "__main__":
    unittest.main()
