"""Opus 5.5 盲审根治回归测试套件：模块 2（毒理/法定职业病/监护/HF急救/滤毒盒/风险矩阵/通风/合规诚实度）。"""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import (
    AnalogousBenchmark,
    AuxiliaryFacility,
    BuildingFacility,
    CanonicalProjectGraph,
    DatasetRole,
    EnterpriseProfile,
    ExistingPlantState,
    MaterialItem,
    MonitoringDataset,
    MonitoringRecord,
    PhysicalState,
    ProductItem,
    ProjectNature,
    PublicUtilityItem,
    SourceRef,
    TracedValue,
    WorkShift,
    WorkforcePost,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin
from ehs_eval.plugins.ohs_pre_eval.analyzers import (
    build_surveillance_plan,
    identify_and_profile_hazards,
    is_low_temp_solid_polymer_extrusion,
)
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import (
    _select_respiratory_filter,
    build_physicochemical_table_rows,
    lookup_physicochemical,
)
from ehs_eval.plugins.ohs_pre_eval.plugin import _infer_post_hazards
from ehs_eval.plugins.ohs_pre_eval.risk_models import _score_hr
from ehs_eval.plugins.protocol import VerdictConclusion

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECTS_DIR = WORKSPACE_DIR / "projects"

OWNED_MODULE_PATHS = (
    REPO_ROOT / "src" / "ehs_eval" / "plugins" / "ohs_pre_eval" / "analyzers.py",
    REPO_ROOT / "src" / "ehs_eval" / "plugins" / "ohs_pre_eval" / "hazard_inference.py",
    REPO_ROOT / "src" / "ehs_eval" / "plugins" / "ohs_pre_eval" / "risk_models.py",
    REPO_ROOT / "src" / "ehs_eval" / "plugins" / "ohs_pre_eval" / "engineering_calculators.py",
    REPO_ROOT / "src" / "ehs_eval" / "plugins" / "ohs_pre_eval" / "plugin.py",
)

_SRC = SourceRef(doc_id="OPUS_CURE_M2", doc_name="opus_cure_m2_test.pdf")


def _tv(val, unit: str | None = None):
    if val is None:
        return TracedValue.pending()
    return TracedValue.verified(val, _SRC, unit=unit)


def _load_graph(stem: str) -> CanonicalProjectGraph:
    return CanonicalProjectGraph.model_validate_json((PROJECTS_DIR / f"{stem}.graph.json").read_text("utf-8"))


class TestOpusCureToxAndCalc(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.plugin = OHSPreEvalPlugin()
        cls.graphs = {
            stem: _load_graph(stem)
            for stem in ("changxing_resin", "xintai_fluoride", "dingpei_automation", "bostik_adhesive")
        }
        cls.bundles = {
            stem: cls.plugin.evaluate(g, cls.kb)
            for stem, g in cls.graphs.items()
        }

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    # ------------------------------------------------------------------
    # 1. 第一铁律：100% 零企业名硬编码 + 零内部代号/旧术语外泄
    # ------------------------------------------------------------------
    def test_zero_company_hardcoding_and_zero_internal_code_leakage(self) -> None:
        forbidden_company_tokens = ("示例化工A", "示例材料B", "示例制造C", "示例胶粘剂D", "示例新能源E", "示例企业H")
        forbidden_source_tokens = ("『", "』", "［高毒］", "H_eff", "N_calc", "其他粉尘a", "本节已挂载")

        for mod_path in OWNED_MODULE_PATHS:
            src_text = mod_path.read_text("utf-8")
            for bad_raw in forbidden_source_tokens:
                self.assertNotIn(bad_raw, src_text, f"{mod_path.name} 包含禁用符号/字段: {bad_raw}")

            tree = ast.parse(src_text, filename=str(mod_path))
            docstring_ids: set[int] = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    if node.body and isinstance(node.body[0], ast.Expr):
                        val = node.body[0].value
                        if isinstance(val, ast.Constant) and isinstance(val.value, str):
                            docstring_ids.add(id(val))

            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstring_ids:
                    for comp in forbidden_company_tokens:
                        self.assertNotIn(
                            comp,
                            node.value,
                            f"{mod_path.name}:{node.lineno} 运行时字符串存在企业名硬编码 '{comp}': {node.value!r}",
                        )

        forbidden_bundle_leaks = (
            "U01_",
            "隐蔽产害雷达",
            "Brief-Scala",
            "超限倍数",
            "推荐 1~1 个",
            "工序主机设备",
            "本工序在用物料",
        )
        for stem, bundle in self.bundles.items():
            text_chunks: list[str] = []
            for tb in bundle.tables:
                text_chunks.append(tb.title)
                if tb.footnote:
                    text_chunks.append(tb.footnote)
                for hr in tb.headers:
                    text_chunks.extend(hr)
                for row in tb.rows:
                    text_chunks.extend(row)
                if tb.table_id in ("T_HEALTH_CHEM", "T_SURVEILLANCE"):
                    for row in tb.rows:
                        if "白炭黑" in row[1] or "非晶态" in row[1]:
                            row_txt = " ".join(row)
                            self.assertNotIn("碳黑尘肺", row_txt, f"[{stem}] 白炭黑误标碳黑尘肺: {row}")
                            self.assertNotIn("炭黑尘肺", row_txt, f"[{stem}] 白炭黑误标炭黑尘肺: {row}")
            for card in bundle.verdict_cards:
                text_chunks.append(card.topic)
                text_chunks.extend(card.engineering_facts)
                text_chunks.extend(card.locked_numbers.keys())
                text_chunks.extend(card.locked_numbers.values())
            full_text = "\n".join(text_chunks)
            for leak in forbidden_bundle_leaks:
                self.assertNotIn(leak, full_text, f"[{stem}] 评价包泄漏内部代号/禁用旧词 '{leak}'")
            if stem == "bostik_adhesive":
                self.assertNotIn("碳黑尘肺", full_text)
            self.assertIsNone(
                re.search(r"(?<!经)济技术开发区", full_text),
                f"[{stem}] 评价包出现截断地名 '济技术开发区'",
            )

    # ------------------------------------------------------------------
    # 2. 大宗主料必入重点与风险矩阵/气体探头校核（≥100 t/a vs <1 t/a 痕量）
    # ------------------------------------------------------------------
    def test_bulk_primary_chemicals_rank_first_and_no_fake_trace_detectors(self) -> None:
        # 树脂项目：苯乙烯 18556.8 t/a、马来酸酐 5294.4 t/a、邻苯二甲酸酐 3403.82 t/a 必入表5.4-1及探头校核
        cx_bundle = self.bundles["changxing_resin"]
        cx_risk_tb = next(t for t in cx_bundle.tables if t.table_id == "T_GBZT298_RISK")
        cx_risk_factors = [r[1] for r in cx_risk_tb.rows]
        for bulk_chem in ("苯乙烯", "马来酸酐", "邻苯二甲酸酐"):
            self.assertIn(bulk_chem, cx_risk_factors, f"大宗主料 {bulk_chem} 漏入表5.4-1风险矩阵")

        cx_det_tb = next(t for t in cx_bundle.tables if t.table_id == "T_GAS_DETECTORS")
        cx_det_media = " ".join(r[2] for r in cx_det_tb.rows)
        self.assertIn("苯乙烯", cx_det_media)

        # 氟盐项目：外购盐酸 + 自产盐酸（~18.58万 t/a）-> 氯化氢及盐酸周用量 >3000 t/wk（EI3=5），绝非 0.35 t/wk！
        xt_bundle = self.bundles["xintai_fluoride"]
        xt_risk_tb = next(t for t in xt_bundle.tables if t.table_id == "T_GBZT298_RISK")
        hcl_row = next((r for r in xt_risk_tb.rows if "氯化氢" in r[1]), None)
        self.assertIsNotNone(hcl_row)
        assert hcl_row is not None
        self.assertIn("EI3=5", hcl_row[7])
        self.assertNotIn("0.35t/wk", hcl_row[7])

        xt_det_tb = next(t for t in xt_bundle.tables if t.table_id == "T_GAS_DETECTORS")
        hcl_det_locs = [r[1] for r in xt_det_tb.rows if "氯化氢" in r[2]]
        self.assertTrue(any("储罐" in loc or "反应" in loc for loc in hcl_det_locs), f"大宗盐酸未覆盖罐区/反应区探头: {hcl_det_locs}")

        # 热熔胶项目（无储罐）：<1 t/a 痕量硅烷水解甲醇与残单 MMA 严禁虚构储罐探头或称“主要大宗核心介质”
        bk_bundle = self.bundles["bostik_adhesive"]
        bk_det_tb = next(t for t in bk_bundle.tables if t.table_id == "T_GAS_DETECTORS")
        for r in bk_det_tb.rows:
            self.assertNotIn("储罐", r[1], f"无储罐项目虚构了储罐探头位置: {r}")
            self.assertNotIn(r[2], ("甲醇", "甲基丙烯酸甲酯"), f"<1 t/a 痕量衍生组分被误配固定探头: {r}")

        bk_ccp_tb = next(t for t in bk_bundle.tables if t.table_id == "T_CCP")
        for r in bk_ccp_tb.rows:
            if r[3] in ("甲醇", "甲基丙烯酸甲酯"):
                self.assertNotIn("主要大宗", r[4])
            self.assertNotIn("挤出/注塑", r[2])

    # ------------------------------------------------------------------
    # 3. 高分子低温热熔（≤230℃）热力学降权与冷/热/涉酸/锂盐/热熔胶岗位精准分流
    # ------------------------------------------------------------------
    def test_low_temp_polymer_thermodynamics_and_post_hazard_mapping(self) -> None:
        dp_graph = self.graphs["dingpei_automation"]
        self.assertTrue(is_low_temp_solid_polymer_extrusion(dp_graph))

        dp_bundle = self.bundles["dingpei_automation"]
        dp_risk_tb = next(t for t in dp_bundle.tables if t.table_id == "T_GBZT298_RISK")
        for r in dp_risk_tb.rows:
            self.assertNotIn("4级-高风险", r[8], f"低温塑料粒子挤出痕量残单误判高风险: {r}")
            self.assertNotIn("5级-极高风险", r[8], f"低温塑料粒子挤出痕量残单误判极高风险: {r}")
            if r[2] == "化学有害因素":
                self.assertIn("远低于高分子热裂解温度", r[7])

        dp_det_tb = next(t for t in dp_bundle.tables if t.table_id == "T_GAS_DETECTORS")
        self.assertEqual(dp_det_tb.rows, [["—"] * 8], "低温固态塑料粒子挤出不应强制配24h固定毒气报警仪")

        # 核验冷态机械岗 vs 热态挤出/试验/混料烘干岗
        dp_hazards = identify_and_profile_hazards(dp_graph, self.kb)
        dp_focus = [h for h in dp_hazards if h.is_focus_hazard]
        for idx_c, cold_post_nm in enumerate(("分条岗位", "分切岗位", "压孔岗位", "收卷岗位", "组装岗位", "检验岗位")):
            p_cold = WorkforcePost(post_id=f"PC_{idx_c}", unit_id="U1", department_or_workshop="生产车间", post_name=cold_post_nm, headcount_total=2)
            _, hz_list, _ = _infer_post_hazards(p_cold, dp_hazards, dp_focus, self.kb, [], graph=dp_graph)
            self.assertEqual(hz_list, ["噪声"], f"冷态岗位 {cold_post_nm} 误挂高温或毒物: {hz_list}")

        for idx_h, hot_post_nm in enumerate(("原料试验岗位", "试模岗位", "混料烘干岗位", "挤出岗位")):
            p_hot = WorkforcePost(post_id=f"PH_{idx_h}", unit_id="U1", department_or_workshop="生产车间", post_name=hot_post_nm, headcount_total=2)
            _, hz_list, _ = _infer_post_hazards(p_hot, dp_hazards, dp_focus, self.kb, [], graph=dp_graph)
            self.assertIn("噪声", hz_list)
            self.assertIn("高温", hz_list)

        # 核验涉盐酸/氯化钙/尾气岗必含氯化氢及盐酸，六氟磷酸锂岗保留五氯化磷/五氟化磷/氟化锂/氟化氢
        xt_graph = self.graphs["xintai_fluoride"]
        xt_hazards = identify_and_profile_hazards(xt_graph, self.kb)
        xt_focus = [h for h in xt_hazards if h.is_focus_hazard]
        p_hcl = WorkforcePost(
            post_id="P_HCL",
            unit_id="U1",
            department_or_workshop="生产四部",
            post_name="操作工",
            operation_mode="氯化钙酸解反应、盐酸卸车及尾气吸收巡检",
            headcount_total=8,
        )
        _, hcl_hz, _ = _infer_post_hazards(p_hcl, xt_hazards, xt_focus, self.kb, [], graph=xt_graph)
        self.assertIn("氯化氢及盐酸", hcl_hz)

        p_lipf6 = WorkforcePost(
            post_id="P_LIPF6",
            unit_id="U1",
            department_or_workshop="综合车间",
            post_name="六氟磷酸锂合成晶析岗",
            operation_mode="六氟磷酸锂合成、晶析及动态干燥巡检",
            headcount_total=12,
        )
        _, lipf6_hz, _ = _infer_post_hazards(p_lipf6, xt_hazards, xt_focus, self.kb, [], graph=xt_graph)
        for req_li in ("五氯化磷", "五氟化磷", "氟化锂", "氟化氢"):
            self.assertIn(req_li, lipf6_hz, f"六氟磷酸锂岗位漏失特征毒物 {req_li}: {lipf6_hz}")

        # 核验热熔胶分包装/洁净岗识别二苯基甲烷二异氰酸酯与高温
        bk_graph = self.graphs["bostik_adhesive"]
        bk_hazards = identify_and_profile_hazards(bk_graph, self.kb)
        bk_focus = [h for h in bk_hazards if h.is_focus_hazard]
        p_pack = WorkforcePost(
            post_id="P_PACK",
            unit_id="U1",
            department_or_workshop="一车间",
            post_name="洁净分包装操作工",
            operation_mode="热熔胶压出及洁净间分包装",
            headcount_total=4,
        )
        _, pack_hz, _ = _infer_post_hazards(p_pack, bk_hazards, bk_focus, self.kb, [], graph=bk_graph)
        self.assertIn("二苯基甲烷二异氰酸酯", pack_hz)
        self.assertIn("高温", pack_hz)

    # ------------------------------------------------------------------
    # 4. 有机钴盐 / 对苯二酚 / 三氧化铬(六价铬) / 金属镍 OEL 穿透映射
    # ------------------------------------------------------------------
    def test_cobalt_hydroquinone_chromium_nickel_oel_mapping(self) -> None:
        g = CanonicalProjectGraph(
            project_id="test_co_hq_cr_ni",
            project_title=_tv("催化剂与特种表面处理建设项目"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(company_name=_tv("测试表面技术有限公司"), risk_level=_tv("严重")),
            materials=[
                MaterialItem(material_id="M1", name="异辛酸钴促进剂", composition_pct="2-乙基己酸钴 10%", physical_state=PhysicalState.LIQUID),
                MaterialItem(material_id="M2", name="对苯二酚阻聚剂", physical_state=PhysicalState.SOLID_POWDER),
                MaterialItem(material_id="M3", name="三氧化铬", physical_state=PhysicalState.SOLID_POWDER),
                MaterialItem(material_id="M4", name="金属镍粉", physical_state=PhysicalState.SOLID_POWDER),
            ],
            monitoring_datasets=[
                MonitoringDataset(
                    dataset_id="DS1",
                    role=DatasetRole.ANALOGOUS_PROJECT,
                    title="类比检测",
                    records=[
                        MonitoringRecord(record_id="R1", workshop_or_area="车间", post_name="操作工", factor_name_raw="三氧化铬", metric_type="PC-TWA", raw_result_text="0.01", numeric_max=0.01, unit="mg/m³"),
                        MonitoringRecord(record_id="R2", workshop_or_area="车间", post_name="操作工", factor_name_raw="金属镍", metric_type="PC-TWA", raw_result_text="0.12", numeric_max=0.12, unit="mg/m³"),
                    ],
                )
            ],
        )
        bundle = self.plugin.evaluate(g, self.kb)
        oel_tb = next(t for t in bundle.tables if t.table_id == "T_OEL_CHEM")

        def _get_oel_row(kw: str) -> list[str]:
            hit = next((r for r in oel_tb.rows if kw in r[1]), None)
            self.assertIsNotNone(hit, f"OEL 表未找到含 '{kw}' 的条目，实有: {[r[1] for r in oel_tb.rows]}")
            assert hit is not None
            return hit

        co_row = _get_oel_row("钴及其化合物")
        self.assertEqual(co_row[4], "0.05")
        hq_row = _get_oel_row("氢醌")
        self.assertEqual(hq_row[4], "1")
        cr_row = _get_oel_row("铬")
        self.assertEqual(cr_row[4], "0.05")
        self.assertIn("G1", cr_row[6])
        ni_row = _get_oel_row("镍及其无机化合物")
        self.assertTrue(ni_row[4].startswith("1"))
        self.assertIn("G1", ni_row[6])

        mon_tb = next(t for t in bundle.tables if t.table_id == "T_MON_CHEM_DETAIL")
        for r in mon_tb.rows:
            self.assertNotIn("暂无限值", r[7], f"铬/镍实测限值匹配失败: {r}")
            self.assertNotIn("暂无接触限值", r[7], f"铬/镍实测限值匹配失败: {r}")

    # ------------------------------------------------------------------
    # 5. HF 红线 + 核心化学毒理/法定职业病/GBZ 188—2025 监护 + CAS 纠偏
    # ------------------------------------------------------------------
    def test_hf_redlines_and_core_toxicology_surveillance_corrections(self) -> None:
        g = CanonicalProjectGraph(
            project_id="test_tox_surv_all",
            project_title=_tv("多品类精细化工毒理与监护验证项目"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(company_name=_tv("测试精细化工有限公司"), risk_level=_tv("严重")),
            materials=[
                MaterialItem(material_id="M1", name="无水氟化氢", physical_state=PhysicalState.GAS, annual_usage=_tv(500.0, unit="t/a")),
                MaterialItem(material_id="M2", name="二苯基甲烷二异氰酸酯", physical_state=PhysicalState.SOLID_BULK, annual_usage=_tv(200.0, unit="t/a")),
                MaterialItem(material_id="M3", name="顺丁烯二酸酐", physical_state=PhysicalState.SOLID_BULK, annual_usage=_tv(300.0, unit="t/a")),
                MaterialItem(material_id="M4", name="甲醇", physical_state=PhysicalState.LIQUID, annual_usage=_tv(150.0, unit="t/a")),
                MaterialItem(material_id="M5", name="甲基丙烯酸甲酯", physical_state=PhysicalState.LIQUID, annual_usage=_tv(80.0, unit="t/a")),
                MaterialItem(material_id="M6", name="浓硫酸", physical_state=PhysicalState.LIQUID, annual_usage=_tv(120.0, unit="t/a")),
                MaterialItem(material_id="M7", name="盐酸", physical_state=PhysicalState.LIQUID, annual_usage=_tv(120.0, unit="t/a")),
                MaterialItem(material_id="M8", name="硝酸", physical_state=PhysicalState.LIQUID, annual_usage=_tv(60.0, unit="t/a")),
                MaterialItem(material_id="M9", name="N,N-二甲基苯胺", physical_state=PhysicalState.LIQUID, annual_usage=_tv(15.0, unit="t/a")),
                MaterialItem(material_id="M10", name="硝基苯", physical_state=PhysicalState.LIQUID, annual_usage=_tv(20.0, unit="t/a")),
                MaterialItem(material_id="M11", name="沉淀SiO2（白炭黑）", physical_state=PhysicalState.SOLID_POWDER, annual_usage=_tv(50.0, unit="t/a")),
            ],
            workforce_posts=[
                WorkforcePost(post_id="P_NOX", unit_id="U1", department_or_workshop="公辅车间", post_name="巡检工", headcount_total=2, declared_hazards=["氮氧化物"]),
            ],
        )
        hazards = identify_and_profile_hazards(g, self.kb)
        surv_list = build_surveillance_plan(hazards, self.kb)
        phys_list = build_physicochemical_table_rows(g, hazards)

        def _hz(kw: str):
            h = next((x for x in hazards if kw in x.canonical_name), None)
            self.assertIsNotNone(h, f"hazards 中未找到 '{kw}'，实有: {[x.canonical_name for x in hazards]}")
            assert h is not None
            return h

        def _surv(kw: str) -> dict[str, str]:
            s = next((x for x in surv_list if kw in x["factor"]), None)
            self.assertIsNotNone(s, f"surveillance 中未找到 '{kw}'，实有: {[x['factor'] for x in surv_list]}")
            assert s is not None
            return s

        def _phys(kw: str) -> list[str]:
            p = next((x for x in phys_list if kw in x[1]), None)
            self.assertIsNotNone(p, f"physicochemical 中未找到 '{kw}'，实有: {[x[1] for x in phys_list]}")
            assert p is not None
            return p

        # 5.1 氟化氢红线
        hf = _hz("氟化氢")
        for req_d in ("职业性化学性皮肤灼伤", "职业性化学性眼灼伤", "职业性急性氟及其无机化合物中毒", "职业性氟及其无机化合物中毒（工业性氟病）"):
            self.assertIn(req_d, hf.occupational_disease_name)
        self.assertNotIn("接触性皮炎", hf.occupational_disease_name)
        hf_surv = _surv("氟化氢")
        self.assertIn("尿氟", hf_surv["on_job_items"])
        self.assertIn("骨", hf_surv["on_job_items"])
        self.assertIn("肺通气功能", hf_surv["on_job_items"])

        bundle = self.plugin.evaluate(g, self.kb)
        emg_tb = next(t for t in bundle.tables if t.table_id == "T_EMERGENCY")
        emg_blob = " ".join(" ".join(r) for r in emg_tb.rows)
        self.assertIn("2.5% 葡萄糖酸钙凝胶", emg_blob)
        self.assertIn("六氟灵", emg_blob)
        self.assertIn("10% 葡萄糖酸钙注射液", emg_blob)

        # 5.2 MDI 与酸酐：职业性哮喘、肺通气功能、过敏史/变应原；MDI HR 禁写生殖毒性/高毒目录
        for sens_nm in ("二苯基甲烷二异氰酸酯", "马来酸酐"):
            self.assertIn("职业性哮喘", _hz(sens_nm).occupational_disease_name)
            self.assertIn("肺通气功能", _surv(sens_nm)["pre_job_items"])
            self.assertIn("过敏史", _surv(sens_nm)["pre_job_items"])
            self.assertIn("支气管哮喘", _surv(sens_nm)["contraindication"])
            self.assertIn("慢性阻塞性肺病", _surv(sens_nm)["contraindication"])

        hr_lvl, hr_txt = _score_hr(_hz("二苯基甲烷二异氰酸酯"))
        self.assertEqual(hr_lvl, 5)
        self.assertIn("强呼吸及皮肤致敏物", hr_txt)
        self.assertNotIn("生殖毒性", hr_txt)
        self.assertNotIn("高毒物品目录", hr_txt)

        # 5.3 甲醇与 MMA
        meoh = _hz("甲醇")
        self.assertEqual(meoh.exposure_route, "呼吸道吸入、皮肤吸收")
        self.assertIn("视神经及视网膜病变", meoh.occupational_disease_name)
        self.assertIn("视野", _surv("甲醇")["on_job_items"])
        self.assertIn("神经系统", _surv("甲醇")["on_job_items"])
        self.assertNotIn("肝脾B超", _surv("甲醇")["on_job_items"])
        self.assertNotIn("肝脾B超", _surv("甲醇")["pre_job_items"])

        mma = _hz("甲基丙烯酸甲酯")
        self.assertIn("职业性接触性皮炎", mma.occupational_disease_name)
        self.assertIn("职业性哮喘", mma.occupational_disease_name)

        # 5.4 硫酸 / 盐酸 / 硝酸：牙酸蚀病与口腔科牙齿检查
        for acid_nm in ("硫酸", "氯化氢及盐酸", "硝酸"):
            self.assertIn("职业性牙酸蚀病", _hz(acid_nm).occupational_disease_name)
            self.assertIn("口腔科", _surv(acid_nm)["on_job_items"])

        # 5.5 二甲基苯胺 / 硝基苯：高铁血红蛋白与网织红细胞
        for met_nm in ("二甲基苯胺", "硝基苯"):
            self.assertIn("高铁血红蛋白血症", _hz(met_nm).occupational_disease_name)
            self.assertIn("高铁血红蛋白", _surv(met_nm)["on_job_items"])
            self.assertIn("网织红细胞", _surv(met_nm)["on_job_items"])

        # 5.6 非晶态二氧化硅/白炭黑 CAS 112926-00-8 & 氮氧化物 CAS 10102-44-0（按NO2计）
        sio2_hz = _hz("白炭黑")
        self.assertEqual(sio2_hz.cas, "112926-00-8")
        self.assertNotIn("碳黑尘肺", sio2_hz.occupational_disease_name)
        self.assertEqual(_phys("白炭黑")[2], "112926-00-8")

        nox_hz = _hz("氮氧化物")
        self.assertEqual(nox_hz.cas, "10102-44-0（按NO2计）")
        self.assertEqual(_phys("氮氧化物")[2], "10102-44-0（按NO2计）")

        # 5.7 表9.2-1 全量扫描无截断尾巴（如 "b) 职业禁忌证：" 或 "1)"）
        surv_tb = next(t for t in bundle.tables if t.table_id == "T_SURVEILLANCE")
        for r in surv_tb.rows:
            for cell in r:
                self.assertFalse(cell.endswith(("职业禁忌证：", "职业禁忌证:", "目标职业病：", "1)")), f"监护表单元格截断: {cell}")

    # ------------------------------------------------------------------
    # 6. GB 2890—2022 呼吸滤毒盒纠偏：惰性/单纯窒息气禁滤毒盒 + 水解释酸物质选 B/E+P2/P3
    # ------------------------------------------------------------------
    def test_respiratory_filters_asphyxiants_and_water_reactive_halides(self) -> None:
        for gas_nm in ("二氧化碳", "氮气", "氩气", "甲烷"):
            prof = lookup_physicochemical(gas_nm)
            spec, _, _ = _select_respiratory_filter(gas_nm, "化学有害因素", prof)
            self.assertIn("过滤式防毒面具无效", spec, f"{gas_nm} 未声明过滤式无效: {spec}")
            self.assertIn("正压式空气呼吸器（SCBA）", spec)
            self.assertNotIn("AX型", spec)

        for halide_nm in ("三氯氧磷", "五氯化磷", "五氟化磷", "氯化亚砜", "氯硅烷"):
            prof = lookup_physicochemical(halide_nm)
            spec, _, _ = _select_respiratory_filter(halide_nm, "化学有害因素", prof)
            self.assertIn("B型（灰色）或 E型（黄色）", spec, f"{halide_nm} 滤盒选型错误: {spec}")
            self.assertIn("P2/P3 防颗粒物复合滤毒盒", spec)
            self.assertIn("严禁选棕色A型有机盒", spec)

        # MDI 第8章与第10章呼吸防护口径一致（A型有机蒸气+防颗粒物复合滤盒面罩）
        mdi_prof = lookup_physicochemical("二苯基甲烷二异氰酸酯")
        mdi_spec, _, _ = _select_respiratory_filter("二苯基甲烷二异氰酸酯", "化学有害因素", mdi_prof)
        self.assertIn("A型（棕色）有机蒸气+防颗粒物复合滤盒面罩", mdi_spec)

    # ------------------------------------------------------------------
    # 7. 尊重原件实况：现状不符合项、类比班制/产能/写实、实配风量与偏低建筑预警
    # ------------------------------------------------------------------
    def test_preserve_existing_nonconformities_analog_truth_and_ventilation_margins(self) -> None:
        g = CanonicalProjectGraph(
            project_id="test_preserve_reality",
            project_title=_tv("特种胶粘剂技改扩建项目"),
            project_nature=ProjectNature.TECH_UPGRADE,
            project_headcount_total=_tv(8, unit="人"),
            enterprise=EnterpriseProfile(
                company_name=_tv("测试胶粘材料有限公司"),
                risk_level=_tv("严重"),
                existing_plant=ExistingPlantState(
                    established_year="2015年",
                    non_compliance_findings=[
                        "厂区总平面布置中办公楼未位于最小频率风向下风侧，总体布局不符合要求",
                        "企业尚未与周边医院签订职业病急性中毒医疗救援协议",
                    ],
                    relied_capacity_margins=[
                        "依托现有脉冲布袋除尘系统设计处理风量 1350 m³/h，现有已用 1000 m³/h，本项目需 200 m³/h",
                    ],
                ),
            ),
            work_shifts=[WorkShift(shift_id="WS1", name="三班三运转", shifts_per_day=3, hours_per_shift=8.0, hours_per_week=40.0)],
            products=[ProductItem(name="改性胶粘剂", capacity_after=70.0, unit="t/a")],
            materials=[
                MaterialItem(material_id="M1", name="苯乙烯", physical_state=PhysicalState.LIQUID, annual_usage=_tv(50.0, unit="t/a")),
                MaterialItem(material_id="M2", name="二苯基甲烷二异氰酸酯", physical_state=PhysicalState.SOLID_BULK, annual_usage=_tv(15.0, unit="t/a")),
            ],
            workforce_posts=[
                WorkforcePost(post_id="P1", unit_id="U1", department_or_workshop="合成车间", post_name="反应操作工", headcount_total=180, shift_name="三班三运转"),
            ],
            buildings=[
                BuildingFacility(building_id="B_WH", name="成品仓库", functional_zone="仓储区", footprint_area_m2=994.0, height_m=8.0, floors=1, fire_hazard_class="丙类"),
                BuildingFacility(building_id="B_RX", name="合成车间", functional_zone="生产区", footprint_area_m2=2000.0, height_m=6.0, floors=1, fire_hazard_class="甲类"),
            ],
            auxiliary_facilities=[
                AuxiliaryFacility(workshop_or_zone="全厂", room_type="车间浴室", location_and_layout="生活楼", capacity_or_quantity="男浴室：沐浴喷头2个"),
            ],
            utilities=[
                PublicUtilityItem(
                    utility_id="UT1",
                    system_type="废气净化系统",
                    description="新增有机废气冷凝+活性炭系统风机风量 6,000 m³/h。",
                ),
            ],
            analogous_benchmark=AnalogousBenchmark(
                analogous_company_name=_tv("同类胶粘材料企业"),
                analogous_project_name=_tv("同类850t/a胶粘剂工程"),
                products_and_scale="胶粘剂 850 t/a",
                workforce_and_shifts="四班两倒（12h/班）",
                protection_facilities_summary="设局部集气罩与活性炭净化装置（投资112万元）",
            ),
        )

        bundle = self.plugin.evaluate(g, self.kb)
        tb_by_id = {t.table_id: t for t in bundle.tables}
        card_by_sec = {c.section_code: c for c in bundle.verdict_cards}

        # 7.1 表3.8-1 1级定义准确，且第2章(2.3)与第3章(3.8)车间卫生特征分级一致为2级
        hyg_tb = tb_by_id["T_HYGIENE_GRADE"]
        self.assertIn("极易经皮肤吸收引起急性中毒的剧毒物质", hyg_tb.rows[0][1])
        self.assertEqual(card_by_sec["2.3"].locked_numbers["现有主体车间卫生特征分级"], "2级")
        self.assertEqual(card_by_sec["3.8"].locked_numbers["主体车间卫生特征分级"], "2级")

        # 7.2 现状不符合项如实保留（风向、淋浴器 2<10、医疗协议未签）
        self.assertIn("不符合", tb_by_id["T_CHK_LAYOUT"].rows[1][4])
        self.assertEqual(card_by_sec["3.3.2"].conclusion, VerdictConclusion.BASICALLY_COMPLIANT)

        self.assertIn("不符合", tb_by_id["T_CHK_AUX_ROOMS"].rows[0][4])
        self.assertIn("2<10", tb_by_id["T_CHK_AUX_ROOMS"].rows[0][4].replace(" ", ""))
        self.assertEqual(card_by_sec["3.8"].conclusion, VerdictConclusion.BASICALLY_COMPLIANT)

        self.assertIn("不符合", tb_by_id["T_CHK_EMERGENCY"].rows[3][4])
        self.assertEqual(card_by_sec["7.2"].conclusion, VerdictConclusion.BASICALLY_COMPLIANT)

        # 7.3 类比可比性表：产能 70 vs 850 -> 本项目产能小于类比装置；三班 vs 四班两倒 -> 存在差异；剥离 112万元
        comp_rows = {r[0]: r for r in tb_by_id["T_COMPARABILITY"].rows}
        self.assertIn("本项目产能小于类比装置", comp_rows["产品方案与生产规模"][3])
        self.assertIn("存在差异", comp_rows["工作班制与气候条件"][3])
        self.assertNotIn("112万元", comp_rows["职业病防护与应急方式"][2])

        # 7.4 无类比写实行时表4.2-1改题为拟建项目分析表；无化学实测时禁称“实测合格率100%”
        self.assertEqual(tb_by_id["T_ANALOG_WORKDAY"].title, "拟建项目各岗位作业方式与预期接触时长分析表")
        card_43_txt = " ".join(card_by_sec["4.3"].engineering_facts)
        self.assertNotIn("合格率均为 100%", card_43_txt)

        # 7.5 通风表：成品仓库不强套 12次/h；展示 6,000 m³/h 实配风量与 1350-1000=350 m³/h 依托余量
        vent_tb = tb_by_id["T_VENTILATION_QUANT"]
        vent_places = [r[1] for r in vent_tb.rows]
        self.assertFalse(any("成品仓库" in p for p in vent_places), f"丙类成品仓库不应被强套12次/h毒气事故排风: {vent_places}")
        vent_blob = " ".join(" ".join(r) for r in vent_tb.rows)
        self.assertIn("6,000 m³/h", vent_blob)
        self.assertIn("350 m³/h", vent_blob)

        # 7.6 当表6.1-2存在“偏低待补强”行（如树脂基准中的甲类车间），6.1.1判定卡必须如实点名并判 BASICALLY_COMPLIANT
        cx_bundle = self.bundles["changxing_resin"]
        cx_vent_tb = next(t for t in cx_bundle.tables if t.table_id == "T_VENTILATION_QUANT")
        deficit_rows = [r[1] for r in cx_vent_tb.rows if "偏低待补强" in r[6]]
        self.assertTrue(len(deficit_rows) >= 1)
        cx_card_611 = next(c for c in cx_bundle.verdict_cards if c.section_code.endswith(".1.1") and c.topic.startswith("防尘与防毒通风"))
        self.assertEqual(cx_card_611.conclusion, VerdictConclusion.BASICALLY_COMPLIANT)
        self.assertIn(deficit_rows[0], " ".join(cx_card_611.engineering_facts))


if __name__ == "__main__":
    unittest.main()
