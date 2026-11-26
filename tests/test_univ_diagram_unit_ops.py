"""跨行业通用单元操作流程图引擎 + 四至/空间实证总平面分区图单元测试 (Module 4 · univ-diagram-generalize)。"""
from __future__ import annotations

from io import BytesIO
import unittest

from docx import Document
from PIL import Image

from ehs_eval.authoring.segmented_writer import DraftedReportDocument
from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import (
    BuildingFacility,
    CanonicalProjectGraph,
    CollectionCategory,
    EnclosureLevel,
    EnterpriseProfile,
    EvaluationUnit,
    ProcessLine,
    ProcessStep,
    ProjectNature,
    SiteEnvironment,
    SourceRef,
    TracedValue,
)
import ehs_eval.export.diagram_renderer as diagram_renderer
from ehs_eval.export.diagram_renderer import (
    _clean_hazard_label,
    _extract_clean_process_steps,
    _filter_line_relevant_hazards,
    _infer_step_hazards_and_controls,
    render_plant_zonation_map_png,
    render_process_hazard_flowchart_png,
)
from ehs_eval.export.docx_renderer import ProfessionalDocxRenderer
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _src() -> SourceRef:
    return SourceRef(
        doc_id="doc_univ",
        doc_name="工程技术方案.pdf",
        category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
        page=1,
        quote_snippet="跨行业通用流程图盲测样本",
    )


def _assert_300dpi_png(
    tc: unittest.TestCase,
    png_bytes: bytes,
    label: str,
    *,
    min_h: int = 860,
    max_h: int = 2200,
) -> Image.Image:
    tc.assertTrue(png_bytes.startswith(PNG_MAGIC), f"{label} 缺少 PNG 文件头魔数")
    img = Image.open(BytesIO(png_bytes))
    img.load()
    tc.assertEqual(img.width, 1800, f"{label} 标准宽度应为 1800px，实际 {img.width}px")
    tc.assertGreaterEqual(img.height, min_h, f"{label} 高度过小: {img.height}px")
    tc.assertLessEqual(img.height, max_h, f"{label} 高度过大: {img.height}px")
    dpi = img.info.get("dpi")
    tc.assertIsNotNone(dpi, f"{label} 缺少 DPI 元数据")
    tc.assertEqual(round(dpi[0]), 300)
    tc.assertEqual(round(dpi[1]), 300)
    return img


class TestUnivDiagramUnitOps(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.plugin = OHSPreEvalPlugin()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def test_narrow_domain_bucketing_removed_and_hazard_footnote_cleaned(self) -> None:
        """验证窄化行业硬分桶 _detect_process_domain 已彻底移除，且国标表注角标与设备词干扰被100%清洗。"""
        self.assertFalse(
            hasattr(diagram_renderer, "_detect_process_domain"),
            "diagram_renderer 中严禁残留窄化行业硬分桶 _detect_process_domain",
        )
        self.assertEqual(_clean_hazard_label("其他粉尘a"), "其他粉尘")
        self.assertEqual(_clean_hazard_label("炭黑粉尘a"), "炭黑粉尘")
        self.assertEqual(_clean_hazard_label("矽尘a（总尘）"), "矽尘（总尘）")
        self.assertEqual(_clean_hazard_label("电焊烟尘b"), "电焊烟尘")
        self.assertEqual(_clean_hazard_label("［高毒］氟化氢"), "氟化氢")
        self.assertEqual(_clean_hazard_label("双酚A"), "双酚A")

    def test_unseen_industry_1_lithium_battery_line(self) -> None:
        """盲测行业①：动力锂电池『匀浆→涂布烘干→辊压模切→注液化成』产线（含箭头链与显式多步反应机理）。"""
        li_line = ProcessLine(
            line_id="L_LIB_01",
            name="方形动力锂离子电池电芯生产线",
            process_overview=(
                "本产线主要工艺路线为：匀浆→涂布烘干→辊压模切→注液化成。"
                "正极磷酸铁锂、导电炭黑与PVDF、N-甲基吡咯烷酮（NMP）在双行星真空匀浆机内分散制浆；"
                "浆料经狭缝涂布机均匀涂覆于铝箔并进入120~135℃密闭烘道烘干回收NMP；"
                "极片经双辊辊压机压实与激光模切机裁切成型；"
                "干燥电芯在手套箱/干燥房注入六氟磷酸锂碳酸酯电解液并开展首次充电化成（微量水副反应：LiPF6 + H2O → LiF + POF3 + 2HF↑）。"
            ),
            steps=[],
        )
        dirty_hazards = [
            "其他粉尘a",
            "炭黑粉尘a",
            "N-甲基吡咯烷酮",
            "碳酸甲乙酯",
            "氟化氢",
            "激光辐射",
            "高温",
            "噪声",
            "涂布机",  # 设备名干扰
            "锂电池",  # 产品名干扰
            "锑及其化合物",  # 机修次要杂质干扰
        ]
        rel = _filter_line_relevant_hazards(li_line, dirty_hazards)
        self.assertIn("其他粉尘", rel)
        self.assertIn("炭黑粉尘", rel)
        self.assertNotIn("其他粉尘a", rel)
        self.assertNotIn("涂布机", rel)
        self.assertNotIn("锂电池", rel)
        self.assertNotIn("锑及其化合物", rel)

        steps = _extract_clean_process_steps(li_line, rel)
        self.assertEqual(len(steps), 4)
        step_names = [s.name for s in steps]
        self.assertEqual(step_names, ["匀浆", "涂布烘干", "辊压模切", "注液化成"])
        # 验证化成工序自动提取了真实化学副反应机理
        self.assertIsNotNone(steps[3].reaction_equation_or_mechanism)
        self.assertIn("LiPF6", steps[3].reaction_equation_or_mechanism or "")

        # 验证各工序正交防护零错配
        h_coat, c_coat = _infer_step_hazards_and_controls(steps[1], rel, line_context=li_line.name)
        self.assertNotIn("粉尘a", h_coat)
        self.assertIn("N-甲基吡咯烷酮", h_coat)
        self.assertIn("冷凝回收/NMP回收", c_coat)
        self.assertIn("保温隔热层", c_coat)

        h_roll, c_roll = _infer_step_hazards_and_controls(steps[2], rel, line_context=li_line.name)
        self.assertNotIn("氟化氢", h_roll)
        self.assertIn("脉冲袋式/滤筒除尘器", c_roll)
        self.assertIn("弧光/激光联锁屏蔽护罩", c_roll)

        h_inj, c_inj = _infer_step_hazards_and_controls(steps[3], rel, line_context=li_line.name)
        self.assertTrue("氟化氢" in h_inj or "碳酸" in h_inj)
        self.assertIn("多级水洗/酸碱喷淋吸收塔", c_inj)

        png = render_process_hazard_flowchart_png(li_line, dirty_hazards)
        _assert_300dpi_png(self, png, "lithium_battery_flowchart")

        # 同时验证 ≥7 个结构化真实步骤智能归并为 6 步且保留 reaction_equation_or_mechanism
        structured_7 = [
            ProcessStep(step_id="S1", seq_no=1, name="粉料拆袋称量", description="正负极活性粉料负压拆袋称量", explicit_hazards_from_source=["其他粉尘a"]),
            ProcessStep(step_id="S2", seq_no=2, name="真空分散匀浆", description="加入NMP溶剂高速真空搅拌制浆", equipment_names=["真空匀浆机"], explicit_hazards_from_source=["N-甲基吡咯烷酮", "噪声"]),
            ProcessStep(step_id="S3", seq_no=3, name="极片狭缝涂布烘干", description="双面涂布并经130℃烘道烘干回收NMP", operating_conditions="130℃ 微负压", equipment_names=["涂布烘道"], explicit_hazards_from_source=["N-甲基吡咯烷酮", "高温"]),
            ProcessStep(step_id="S4", seq_no=4, name="双辊辊压与激光模切", description="极片压实并激光裁切极耳", equipment_names=["辊压机", "激光模切机"], explicit_hazards_from_source=["其他粉尘a", "激光辐射", "噪声"]),
            ProcessStep(step_id="S5", seq_no=5, name="卷绕入壳与真空烘烤", description="电芯卷绕装入铝壳并85℃真空除水", operating_conditions="85℃ 真空", explicit_hazards_from_source=["高温", "噪声"]),
            ProcessStep(step_id="S6", seq_no=6, name="手套箱注液与负压化成", description="注入LiPF6电解液并化成成膜", reaction_equation_or_mechanism="LiPF6 + H2O → LiF + POF3 + 2HF↑", equipment_names=["自动注液机", "化成柜"], explicit_hazards_from_source=["碳酸二甲酯", "氟化氢"]),
            ProcessStep(step_id="S7", seq_no=7, name="分容老化与OCV测试包装", description="恒温老化分容检测合格后包装入库", explicit_hazards_from_source=["噪声"]),
        ]
        li_struct_line = ProcessLine(line_id="L_LIB_02", name="高比能动力电芯智能产线", process_overview="", steps=structured_7)
        comp_steps = _extract_clean_process_steps(li_struct_line, dirty_hazards)
        self.assertGreaterEqual(len(comp_steps), 5)
        self.assertLessEqual(len(comp_steps), 6)
        self.assertTrue(any("LiPF6" in (s.reaction_equation_or_mechanism or "") for s in comp_steps))
        for cs in comp_steps:
            for hz in cs.explicit_hazards_from_source:
                self.assertNotIn("粉尘a", hz)
        png_struct = render_process_hazard_flowchart_png(li_struct_line, dirty_hazards)
        _assert_300dpi_png(self, png_struct, "lithium_battery_structured_flowchart")

    def test_unseen_industry_2_mechanical_pump_line(self) -> None:
        """盲测行业②：机械水泵『数控车削→氩弧焊接→抛丸打磨→静电喷涂→水压测试』产线。"""
        pump_line = ProcessLine(
            line_id="L_PUMP_01",
            name="不锈钢离心水泵机加工与总装生产线",
            process_overview=(
                "不锈钢离心泵主体生产工序：数控车削→氩弧焊接→抛丸打磨→静电喷涂→水压测试。"
                "泵体毛坯经数控车床与加工中心精密车削镗孔；"
                "叶轮与泵壳采用TIG氩弧焊机焊接成型；"
                "焊件进入密闭抛丸机与打磨工位去除氧化皮及焊渣毛刺；"
                "泵体表面经静电喷涂房喷涂面漆并流平烘干固化；"
                "总装后在高压水压试验台开展1.6~2.5MPa保压气密与水压测试。"
            ),
            steps=[],
        )
        pump_hazards = [
            "其他粉尘a",
            "砂轮磨尘",
            "电焊烟尘",
            "锰及其无机化合物",
            "氮氧化物",
            "臭氧",
            "紫外辐射",
            "二甲苯",
            "乙酸乙酯",
            "非甲烷总烃",
            "高温",
            "噪声",
        ]
        rel = _filter_line_relevant_hazards(pump_line, pump_hazards)
        # 含氩弧焊接产线必须保留电焊烟尘、锰、紫外辐射！
        self.assertIn("电焊烟尘", rel)
        self.assertIn("锰及其无机化合物", rel)
        self.assertIn("紫外辐射", rel)
        self.assertNotIn("其他粉尘a", rel)

        steps = _extract_clean_process_steps(pump_line, rel)
        self.assertEqual([s.name for s in steps], ["数控车削", "氩弧焊接", "抛丸打磨", "静电喷涂", "水压测试"])

        # 1) 数控车削：噪声/粉尘，绝不配水洗塔或焊烟净化器或活性炭
        _, c_cnc = _infer_step_hazards_and_controls(steps[0], rel, line_context=pump_line.name)
        self.assertIn("减振垫/隔声罩", c_cnc)
        self.assertNotIn("焊烟净化器", c_cnc)
        self.assertNotIn("水洗", c_cnc)

        # 2) 氩弧焊接：移动/工位排烟罩 → 焊烟净化器 + 弧光/激光联锁屏蔽护罩，绝不配活性炭或酸碱喷淋塔
        h_weld, c_weld = _infer_step_hazards_and_controls(steps[1], rel, line_context=pump_line.name)
        self.assertIn("电焊烟尘", h_weld)
        self.assertIn("移动/工位排烟罩 → 焊烟净化器", c_weld)
        self.assertIn("弧光/激光联锁屏蔽护罩 + 专用防护滤光屏", c_weld)
        self.assertNotIn("活性炭", c_weld)
        self.assertNotIn("酸碱喷淋吸收塔", c_weld)

        # 3) 抛丸打磨：微负压集尘罩 → 脉冲袋式/滤筒除尘器净化，绝不误塞喷漆二甲苯/活性炭
        h_blast, c_blast = _infer_step_hazards_and_controls(steps[2], rel, line_context=pump_line.name)
        self.assertNotIn("二甲苯", h_blast)
        self.assertIn("微负压集尘罩 → 脉冲袋式/滤筒除尘器净化", c_blast)
        self.assertNotIn("活性炭", c_blast)

        # 4) 静电喷涂：局部集气罩负压排风 → 活性炭吸附/催化燃烧净化
        h_spray, c_spray = _infer_step_hazards_and_controls(steps[3], rel, line_context=pump_line.name)
        self.assertTrue("二甲苯" in h_spray or "乙酸乙酯" in h_spray or "非甲烷总烃" in h_spray)
        self.assertIn("局部集气罩负压排风 → 活性炭吸附/催化燃烧净化", c_spray)

        # 5) 水压测试：低噪声设备选型 + 基础减振垫/隔声罩消声，绝不配活性炭或焊烟
        h_test, c_test = _infer_step_hazards_and_controls(steps[4], rel, line_context=pump_line.name)
        self.assertEqual(h_test, "噪声")
        self.assertEqual(c_test, "低噪声设备选型 + 基础减振垫/隔声罩消声")

        png = render_process_hazard_flowchart_png(pump_line, pump_hazards)
        _assert_300dpi_png(self, png, "mechanical_pump_flowchart")

    def test_unseen_industry_3_biopharma_fermentation_line(self) -> None:
        """盲测行业③：生物医药『配料灭菌→发酵培养→板框压滤→真空干燥→分装』产线。"""
        bio_line = ProcessLine(
            line_id="L_BIO_01",
            name="重组酶制剂生物发酵提取生产线",
            process_overview=(
                "工艺流程：配料灭菌→发酵培养→板框压滤→真空干燥→分装。"
                "葡萄糖、蛋白胨及无机盐投料配制培养基，经121℃、0.12MPa高温蒸汽灭菌；"
                "接入菌种在不锈钢发酵罐37℃通气搅拌有氧发酵培养，流加氨水调节pH；"
                "成熟发酵液经板框压滤机固液分离收集菌丝体及滤液；"
                "湿品经乙醇洗涤后送入真空干燥箱（55℃、负压）脱除溶剂与水分；"
                "干粉在洁净室全自动分装机称量分装封口入库。"
            ),
            steps=[],
        )
        bio_hazards = ["其他粉尘a", "氨", "乙醇", "高温", "噪声", "发酵罐"]
        rel = _filter_line_relevant_hazards(bio_line, bio_hazards)
        self.assertNotIn("其他粉尘a", rel)
        self.assertNotIn("发酵罐", rel)
        self.assertIn("其他粉尘", rel)
        self.assertIn("氨", rel)
        self.assertIn("乙醇", rel)

        steps = _extract_clean_process_steps(bio_line, rel)
        self.assertEqual([s.name for s in steps], ["配料灭菌", "发酵培养", "板框压滤", "真空干燥", "分装"])
        self.assertIn("121℃", steps[0].operating_conditions or "")

        # 配料灭菌含粉尘 + 高温
        _, c_ster = _infer_step_hazards_and_controls(steps[0], rel, line_context=bio_line.name)
        self.assertIn("脉冲袋式/滤筒除尘器", c_ster)
        self.assertIn("保温隔热层", c_ster)

        # 发酵培养流加氨水 -> 无机氨吸收，噪声控制
        h_ferm, c_ferm = _infer_step_hazards_and_controls(steps[1], rel, line_context=bio_line.name)
        self.assertIn("氨", h_ferm)
        self.assertIn("多级水洗/酸碱喷淋吸收塔", c_ferm)

        # 洁净分装 -> 粉尘负压集尘 + 减振降噪
        h_fill, c_fill = _infer_step_hazards_and_controls(steps[4], rel, line_context=bio_line.name)
        self.assertIn("其他粉尘", h_fill)
        self.assertIn("脉冲袋式/滤筒除尘器", c_fill)

        png = render_process_hazard_flowchart_png(bio_line, bio_hazards)
        _assert_300dpi_png(self, png, "biopharma_fermentation_flowchart")

    def test_unseen_industry_4_semiconductor_etching_and_pv_silver_paste(self) -> None:
        """盲测行业④&⑤：半导体晶圆湿法/干法刻蚀产线与光伏导电银浆研磨产线（纯叙述无箭头链测试）。"""
        semi_line = ProcessLine(
            line_id="L_SEMI_01",
            name="功率半导体晶圆光刻与湿法刻蚀产线",
            process_overview=(
                "硅片首先在超声波清洗机经纯水清洗甩干预处理；"
                "随后进入黄光区光刻机完成涂胶、紫外曝光与显影；"
                "晶圆转入湿法刻蚀槽采用氢氟酸与硝酸混酸刻蚀氧化层（SiO2 + 6HF = H2SiF6 + 2H2O）；"
                "刻蚀完成后经纯水水洗与等离子去胶机去除光刻胶；"
                "最后开展电性能测试与洁净包装入库。"
            ),
            steps=[],
        )
        semi_haz = ["氟化氢", "硝酸", "异丙醇", "紫外辐射", "噪声"]
        semi_steps = _extract_clean_process_steps(semi_line, semi_haz)
        self.assertGreaterEqual(len(semi_steps), 4)
        self.assertLessEqual(len(semi_steps), 6)
        self.assertTrue(any("SiO2" in (s.reaction_equation_or_mechanism or "") for s in semi_steps))
        etch_st = next(s for s in semi_steps if "刻蚀" in s.name or "刻蚀" in s.description)
        h_etch, c_etch = _infer_step_hazards_and_controls(etch_st, ["氟化氢", "硝酸", "噪声"], line_context=semi_line.name)
        self.assertIn("氟化氢", h_etch)
        self.assertIn("多级水洗/酸碱喷淋吸收塔", c_etch)
        self.assertNotIn("活性炭", c_etch)
        _assert_300dpi_png(self, render_process_hazard_flowchart_png(semi_line, semi_haz), "semiconductor_etch_flowchart")

        pv_line = ProcessLine(
            line_id="L_PV_01",
            name="光伏电池正面导电银浆生产线",
            process_overview=(
                "超细银粉、玻璃粉与有机载体（松油醇、二乙二醇丁醚）按配方自动称量配料；"
                "经高速分散机预混后送入三辊研磨机反复研磨分散至微米级细度；"
                "浆料在真空脱泡釜内负压脱泡并通过精密过滤器滤除团聚颗粒；"
                "取样检验粘度与细度合格后由全自动灌装机定量分装入库。"
            ),
            steps=[],
        )
        pv_haz = ["其他粉尘a", "松油醇", "二乙二醇丁醚", "非甲烷总烃", "噪声"]
        pv_steps = _extract_clean_process_steps(pv_line, pv_haz)
        self.assertEqual(len(pv_steps), 4)
        _assert_300dpi_png(self, render_process_hazard_flowchart_png(pv_line, pv_haz), "pv_silver_paste_flowchart")

    def test_all_four_benchmark_projects_universal_extraction(self) -> None:
        """验证现有 4 套标杆项目在零窄化硬分桶下全部提炼 4~6 步真实工序、零角标残留、零跨行业错配。"""
        for pid in ("changxing_resin", "xintai_fluoride", "dingpei_automation", "bostik_adhesive"):
            graph_path = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
            graph = CanonicalProjectGraph.model_validate_json(graph_path.read_text(encoding="utf-8"))
            bundle = self.plugin.evaluate(graph, self.kb)
            hazards = [
                r[1]
                for t in bundle.tables
                if t.table_id in ("T_HEALTH_CHEM", "T_HEALTH_PHYS")
                for r in t.rows
                if len(r) >= 2
            ]
            proj_ctx = " ".join(
                [
                    str(graph.project_title.value or ""),
                    *(m.name for m in graph.materials[:12]),
                    *(e.name for e in graph.equipment[:12]),
                    *(p.post_name for p in graph.workforce_posts[:12]),
                ]
            )
            for pl in graph.process_lines:
                rel = _filter_line_relevant_hazards(pl, hazards, project_context=proj_ctx)
                for rh in rel:
                    self.assertFalse(rh.endswith(("粉尘a", "粉尘b", "烟尘a")), f"{pid} 危害标签残留国标角标: {rh}")
                steps = _extract_clean_process_steps(pl, rel, project_context=proj_ctx)
                self.assertGreaterEqual(len(steps), 4, f"{pid}/{pl.name} 工序数不足 4: {[s.name for s in steps]}")
                self.assertLessEqual(len(steps), 6, f"{pid}/{pl.name} 工序数超过 6: {[s.name for s in steps]}")
                for st in steps:
                    hz_txt, ctrl_txt = _infer_step_hazards_and_controls(
                        st, rel, line_context=f"{pl.name} {proj_ctx} {pl.process_overview}"
                    )
                    self.assertNotIn("粉尘a", hz_txt, f"{pid}/{st.name} 产害框残留角标: {hz_txt}")
                    if pid == "xintai_fluoride":
                        self.assertNotIn("活性炭", ctrl_txt, f"{pid}/{st.name} 无机酸产线错配活性炭: {ctrl_txt}")
                        self.assertNotIn("RTO", ctrl_txt, f"{pid}/{st.name} 无机酸产线错配RTO: {ctrl_txt}")
                        self.assertNotIn("催化燃烧", ctrl_txt, f"{pid}/{st.name} 无机酸产线错配催化燃烧: {ctrl_txt}")
                png = render_process_hazard_flowchart_png(pl, hazards, project_context=proj_ctx)
                _assert_300dpi_png(self, png, f"{pid}_{pl.name}")

    def test_plant_zonation_map_with_site_env_four_boundaries_and_spatial_notes(self) -> None:
        """测试总平面分区图融入 site_env 四至邻接条、右上双箭头风向标、《空间方位与卫生间距核查摘要》及 docx_renderer 透传。"""
        s = _src()
        base_graph = CanonicalProjectGraph(
            project_id="proj_zonation_univ",
            project_title=TracedValue.verified("年产10GWh动力锂电池电芯建设工程", s),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(
                company_name=TracedValue.verified("江苏新能动力科技有限公司", s),
            ),
            evaluation_units=[EvaluationUnit(unit_id="U1", seq_no=1, name="电芯制造厂房")],
            buildings=[
                BuildingFacility(building_id="B1", name="1# 电芯匀浆涂布与注液厂房", functional_zone="生产区", fire_hazard_class="丙类"),
                BuildingFacility(building_id="B2", name="甲类电解液及NMP储罐区", functional_zone="仓储罐区", fire_hazard_class="甲类"),
                BuildingFacility(building_id="B3", name="NMP回收站及污水处理站", functional_zone="公辅区", fire_hazard_class="丁类"),
                BuildingFacility(building_id="B4", name="行政研发综合办公楼", functional_zone="行政办公区", fire_hazard_class="民用"),
            ],
        )

        # 1) 向后兼容：不传 site_env 且默认空四至
        png_plain = render_plant_zonation_map_png(base_graph, ccp_titles=["涂布烘道（NMP）", "拆袋投料（其他粉尘a）"])
        img_plain = _assert_300dpi_png(self, png_plain, "zonation_plain", min_h=1000, max_h=1500)

        # 2) 传入完整真实四至 + 双风向 + 4条空间方位实证（自动精炼截取前3条）
        rich_env = SiteEnvironment(
            north_adjacent="北侧紧邻园区兴港大道（红线宽30m），隔路为规划工业用地",
            south_adjacent="南侧毗邻滨江装备制造产业园标准厂房（间距48m）",
            west_adjacent="西侧为25m宽园区防护绿化带及市政河道",
            east_adjacent="东侧隔经一路与物流仓储中心相望（间距55m）",
            dominant_wind_direction=TracedValue.verified("东南偏东风（ESE）", s),
            min_freq_wind_direction=TracedValue.verified("西南偏西风（WSW）", s),
            spatial_layout_notes=[
                "1#电芯厂房与甲类电解液罐区集中布置于厂区东北侧（全年最小频率风向WSW上风侧），远离厂前区。",
                "行政研发综合办公楼布置于厂区西南侧（最小频率风向下风侧），与甲类罐区净距68m，满足GB 50016与GBZ 1要求。",
                "NMP回收站及污水站位于厂区东南角独立公辅区，与主体厂房间设16m环形消防及卫生隔离通道。",
                "第四条冗余说明应被自动精炼裁剪以防图面拥挤。",
            ],
        )
        png_rich = render_plant_zonation_map_png(
            base_graph,
            ccp_titles=["涂布烘道（NMP）", "注液工位（氟化氢）"],
            site_env=rich_env,
        )
        img_rich = _assert_300dpi_png(self, png_rich, "zonation_with_site_env", min_h=1140, max_h=1680)
        # 融入四至外框与底部空间核查摘要框后，画布高度确定性增加且像素内容显著丰富
        self.assertGreater(img_rich.height, img_plain.height + 80)

        # 3) 验证 docx_renderer._append_engineering_diagram 自动透传 graph.site_env
        graph_with_env = base_graph.model_copy(update={"site_env": rich_env})
        draft = DraftedReportDocument(
            project_id=graph_with_env.project_id,
            report_kind="ohs_pre_eval",
            project_title="年产10GWh动力锂电池电芯建设工程",
            company_name="江苏新能动力科技有限公司",
            guide_standard="GBZ/T 196—2025",
            sections=[],
            audit_passed=True,
        )
        doc = Document()
        meta = ProfessionalDocxRenderer._append_engineering_diagram(
            doc,
            "2.3.1",
            "plant_zonation",
            graph=graph_with_env,
            draft=draft,
            ccp_titles=["涂布烘道（NMP）"],
        )
        self.assertIsNotNone(meta)
        self.assertEqual(meta[0], "图2.3.1-1")
        self.assertEqual(len(doc.inline_shapes), 1)


if __name__ == "__main__":
    unittest.main()
