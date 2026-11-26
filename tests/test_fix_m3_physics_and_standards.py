"""上线前质量歼灭战 · 模块2（物理化学、传感器、呼吸滤毒盒与 GBZ 1 分级硬伤清零）全量回归测试。"""
from __future__ import annotations

import math
import pathlib
import unittest

from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.domain.engineering import (
    BuildingFacility,
    EnclosureLevel,
    MaterialItem,
    PhysicalState,
    ProcessLine,
    ProcessStep,
    ProjectNature,
)
from ehs_eval.domain.enterprise import EnterpriseProfile
from ehs_eval.domain.monitoring import MonitoringRecord
from ehs_eval.domain.provenance import SourceRef, TracedValue
from ehs_eval.domain.workforce_controls import (
    EmergencyConfig,
    ProtectionFacility,
    WorkforcePost,
    WorkShift,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval.analyzers import (
    EvaluatedHazardFactor,
    build_compliance_checklists,
    canonicalize_factor_token,
    derive_critical_control_points,
    determine_workshop_hygiene_grade,
    evaluate_monitoring_compliance,
    identify_and_profile_hazards,
    match_record_oel,
)
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import (
    PHYSICOCHEMICAL_DB,
    build_auxiliary_room_quant_rows,
    build_ehs_investment_schedule_rows,
    build_gas_detector_schedule_rows,
    build_physicochemical_table_rows,
    build_ppe_and_noise_quant_rows,
    build_ventilation_quant_rows,
    lookup_physicochemical,
)
from ehs_eval.plugins.ohs_pre_eval.hazard_inference import (
    infer_hidden_hazard_radar,
)
from ehs_eval.plugins.ohs_pre_eval.risk_models import evaluate_gbzt298_risk_matrix

_SRC = SourceRef(doc_id="M3_TEST", doc_name="m3_physics_test.pdf")


def _tv(val, unit: str | None = None):
    if val is None:
        return TracedValue.pending()
    return TracedValue.verified(val, _SRC, unit=unit)


def _make_graph(**kwargs) -> CanonicalProjectGraph:
    return CanonicalProjectGraph(
        project_id=kwargs.get("project_id", "m3_test_proj"),
        project_title=_tv(kwargs.get("title", "模块2测试项目")),
        project_nature=ProjectNature.NEW,
        total_investment_wan=_tv(kwargs.get("total_inv_wan", 3000.0), unit="万元"),
        ehs_investment_wan=_tv(kwargs.get("ehs_inv_wan", 100.0), unit="万元"),
        project_headcount_total=_tv(kwargs.get("headcount_total", 40), unit="人"),
        project_headcount_female=_tv(kwargs.get("headcount_female", None), unit="人"),
        enterprise=EnterpriseProfile(
            company_name=_tv("测试企业有限公司"),
            risk_level=_tv(kwargs.get("risk_level", "严重")),
        ),
        process_lines=kwargs.get("process_lines", []),
        materials=kwargs.get("materials", []),
        buildings=kwargs.get("buildings", []),
        protection_facilities=kwargs.get("prot", []),
        emergency_configs=kwargs.get("emg", []),
        work_shifts=kwargs.get("shifts", []),
        workforce_posts=kwargs.get("posts", []),
    )


class TestFixM3PhysicsAndStandards(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def _load_real_graph(self, pid: str) -> CanonicalProjectGraph:
        p = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
        return CanonicalProjectGraph.model_validate_json(p.read_text(encoding="utf-8"))

    # =========================================================================
    # 1. GBZ 1—2010 车间卫生特征 1级 vs 2级 法定定义 & 辅助用室核算
    # =========================================================================

    def test_gbz1_hygiene_grade_statutory_1_vs_2_and_all_4_benchmarks(self) -> None:
        # 真正 1级：极易经皮吸收剧毒物质（四乙基铅、有机磷剧毒物、三硝基甲苯、五氯酚钠、联苯胺、苯胺）
        for g1_name in ("四乙基铅", "对硫磷（有机磷农药）", "三硝基甲苯", "五氯酚钠", "联苯胺", "苯胺"):
            grade, _ = determine_workshop_hygiene_grade(
                [EvaluatedHazardFactor(raw_name=g1_name, canonical_name=g1_name, category="化学有害因素", is_highly_toxic=True)]
            )
            self.assertEqual(grade, "1级", f"{g1_name} 应判 1级，实际为 {grade}")

        # 普通《高毒物品目录》物质一律属于 GBZ 1 表5 的 2级，绝不误判 1级
        for g2_ht in ("氟化氢", "氨", "硫化氢", "一氧化碳", "丙烯腈", "苯", "氯气", "二氧化氮", "N,N-二甲基苯胺"):
            grade, _ = determine_workshop_hygiene_grade(
                [EvaluatedHazardFactor(raw_name=g2_ht, canonical_name=g2_ht, category="化学有害因素", is_highly_toxic=True)]
            )
            self.assertEqual(grade, "2级", f"普通高毒物质 {g2_ht} 应判 2级，实际为 {grade}")

        # 强腐蚀刺激经皮物质（MDI/NMP/苯乙烯/顺酐/酸碱）及生产性高温作业 -> 2级
        for g2_other in ("氢氧化钠", "二苯基甲烷二异氰酸酯", "N-甲基吡咯烷酮", "苯乙烯", "马来酸酐"):
            grade, _ = determine_workshop_hygiene_grade(
                [EvaluatedHazardFactor(raw_name=g2_other, canonical_name=g2_other, category="化学有害因素")]
            )
            self.assertEqual(grade, "2级", f"{g2_other} 应判 2级")

        grade_heat, _ = determine_workshop_hygiene_grade(
            [
                EvaluatedHazardFactor(raw_name="高温", canonical_name="高温", category="物理因素"),
                EvaluatedHazardFactor(raw_name="噪声", canonical_name="噪声", category="物理因素"),
            ]
        )
        self.assertEqual(grade_heat, "2级", "生产性高温作业按 GBZ 1 表5 应判 2级")

        grade_dust, _ = determine_workshop_hygiene_grade(
            [EvaluatedHazardFactor(raw_name="其他粉尘", canonical_name="其他粉尘", category="粉尘")]
        )
        self.assertEqual(grade_dust, "3级")

        grade_noise, _ = determine_workshop_hygiene_grade(
            [EvaluatedHazardFactor(raw_name="噪声", canonical_name="噪声", category="物理因素")]
        )
        self.assertEqual(grade_noise, "4级")

        # 4 个真实标杆项目必须全部精准判定为 2级，彻底消除误判 1级剧毒车间的硬伤
        for pid in ("changxing_resin", "xintai_fluoride", "dingpei_automation", "bostik_adhesive"):
            g = self._load_real_graph(pid)
            hz = identify_and_profile_hazards(g, self.kb)
            grade, _ = determine_workshop_hygiene_grade(hz)
            self.assertEqual(grade, "2级", f"{pid} 车间卫生特征分级应为 2级，实际为 {grade}")

    def test_aux_room_gbz1_table10_quotas_citations_admin_exclusion_single_shift_and_female_fix(self) -> None:
        # 1) GBZ 1—2010 表10 淋浴器人数定额上限：1级3人/个、2级6人/个、3级9人/个、4级12人/个
        g_single = _make_graph(
            headcount_total=20,
            shifts=[WorkShift(shift_id="S1", name="常白班", hours_per_shift=8.0, shifts_per_day=1, hours_per_week=40.0)],
        )
        # 20人单一常白班 -> 最大班 20 人 (100% 不除以3!), N_calc = ceil(0.93*20) = 19
        expected_showers = {
            "1级": (3, math.ceil(19 / 3)),   # 7
            "2级": (6, math.ceil(19 / 6)),   # 4
            "3级": (9, math.ceil(19 / 9)),   # 3
            "4级": (12, math.ceil(19 / 12)), # 2
        }
        for grade, (div, min_cnt) in expected_showers.items():
            summary, rows = build_auxiliary_room_quant_rows(g_single, grade)
            self.assertEqual(summary["max_shift_headcount"], "20")
            self.assertEqual(summary["calc_base_headcount"], "19")
            self.assertIn(f"{div}人/个", rows[0][3])
            self.assertNotIn("3~4人/个", rows[0][3])
            self.assertNotIn("5~6人/个", rows[0][3])
            self.assertEqual(rows[0][4], f"最少 {min_cnt} 个")
            # 条款号核验：厕所 §7.3.4，妇女卫生室 §7.4，且无 N_calc 代码变量
            self.assertIn("§7.3.4", rows[3][2])
            self.assertIn("§7.3.4", rows[4][2])
            self.assertIn("§7.4", rows[5][2])
            for row in rows:
                for cell in row:
                    self.assertNotIn("§7.3.3", cell)
                    self.assertNotIn("§7.5", cell)
                    self.assertNotIn("N_calc", cell)

        # 检查合规检查表也使用 GBZ 1—2010 §7.4
        checklists = build_compliance_checklists(g_single, [], "2级", self.kb)
        self.assertIn("§7.4", checklists["aux_room"][3][2])
        self.assertNotIn("§7.5", checklists["aux_room"][3][2])

        # 2) 自动剔除非生产接害行政/财务/人资/销售/采购/门卫人员（不计入车间淋浴与工作服更衣柜基数）
        #    同时验证女工人数不被二次乘比例缩水！
        g_mixed = _make_graph(
            headcount_total=60,
            shifts=[
                WorkShift(shift_id="S1", name="常白班", hours_per_shift=8.0, shifts_per_day=1, hours_per_week=40.0),
                WorkShift(shift_id="S2", name="三班倒", hours_per_shift=8.0, shifts_per_day=3, hours_per_week=40.0),
            ],
            posts=[
                WorkforcePost(post_id="P1", unit_id="U1", department_or_workshop="生产车间", post_name="操作工", headcount_total=30, headcount_female=6, shift_name="三班倒"),
                WorkforcePost(post_id="P2", unit_id="U1", department_or_workshop="生产车间", post_name="包装工", headcount_total=10, headcount_female=6, shift_name="常白班"),
                WorkforcePost(post_id="P3", unit_id="U2", department_or_workshop="管理部", post_name="总经理", headcount_total=1, headcount_female=0, shift_name="常白班"),
                WorkforcePost(post_id="P4", unit_id="U2", department_or_workshop="财务部", post_name="财务", headcount_total=4, headcount_female=4, shift_name="常白班"),
                WorkforcePost(post_id="P5", unit_id="U2", department_or_workshop="人资部", post_name="人事专员", headcount_total=3, headcount_female=3, shift_name="常白班"),
                WorkforcePost(post_id="P6", unit_id="U2", department_or_workshop="销售部", post_name="销售员", headcount_total=6, headcount_female=3, shift_name="常白班"),
                WorkforcePost(post_id="P7", unit_id="U2", department_or_workshop="后勤", post_name="门卫", headcount_total=6, headcount_female=0, shift_name="常白班"),
            ],
        )
        # 生产接害定员 = 30 + 10 = 40 人（剔除 20 名行政/财务/人事/销售/门卫）；
        # 生产最大班 = 30/3 + 10 = 20 人 -> N_calc = ceil(0.93*20) = 19 -> 2级淋浴最少 ceil(19/6) = 4 个
        # 全厂最大班女工 = 6/3 + 6 + 4 + 3 + 3 = 18 人（常白班女工按 100% 计，绝不被缩水！）
        s_mix, r_mix = build_auxiliary_room_quant_rows(g_mixed, "2级")
        self.assertEqual(s_mix["workshop_exposed_headcount"], "40")
        self.assertEqual(s_mix["excluded_admin_headcount"], "20")
        self.assertEqual(s_mix["max_shift_headcount"], "20")
        self.assertEqual(s_mix["female_max_shift"], "18")
        self.assertEqual(r_mix[0][4], "最少 4 个")
        self.assertIn("40 套", r_mix[2][4])

        # 真实项目验证：示例化工A与示例材料B自动剔除行政人员，且女工最大班不被二次缩水
        cx = self._load_real_graph("changxing_resin")
        s_cx, _ = build_auxiliary_room_quant_rows(cx, "2级")
        self.assertGreater(int(s_cx["excluded_admin_headcount"]), 30)
        self.assertEqual(int(s_cx["female_max_shift"]), 32)

        xt = self._load_real_graph("xintai_fluoride")
        s_xt, _ = build_auxiliary_room_quant_rows(xt, "2级")
        self.assertGreater(int(s_xt["excluded_admin_headcount"]), 15)
        self.assertEqual(int(s_xt["female_max_shift"]), 30)

    # =========================================================================
    # 2. 气体检测报警仪物理相态与传感器原理铁律 A / B / C
    # =========================================================================

    def test_gas_detector_iron_laws_a_b_c(self) -> None:
        # 铁律 A：粉尘、金属烟、固态无机盐碱、低挥发固体严禁生成固定式有毒气体探头行，CCP 也不得写设置固定式探头
        solid_hazards = [
            EvaluatedHazardFactor(raw_name="锑及其化合物", canonical_name="锑及其化合物（按Sb 计）", category="化学有害因素", is_highly_toxic=True, pctwa_str="0.5", primary_limit_num=0.5),
            EvaluatedHazardFactor(raw_name="锰及其无机化合物", canonical_name="锰及其无机化合物（按MnO2 计）", category="化学有害因素", is_highly_toxic=True, pctwa_str="0.15", primary_limit_num=0.15),
            EvaluatedHazardFactor(raw_name="电焊烟尘", canonical_name="电焊烟尘", category="粉尘", pctwa_str="4", primary_limit_num=4.0),
            EvaluatedHazardFactor(raw_name="氟及其化合物（不含氟化氢）", canonical_name="氟及其化合物（不含氟化氢）", category="化学有害因素", is_highly_toxic=True, pctwa_str="2", primary_limit_num=2.0),
            EvaluatedHazardFactor(raw_name="氢氧化钠", canonical_name="氢氧化钠", category="化学有害因素", mac_str="2", primary_limit_num=2.0),
            EvaluatedHazardFactor(raw_name="氢氧化钾", canonical_name="氢氧化钾", category="化学有害因素", mac_str="2", primary_limit_num=2.0),
            EvaluatedHazardFactor(raw_name="三氧化铬", canonical_name="三氧化铬", category="化学有害因素", is_highly_toxic=True, pctwa_str="0.05", primary_limit_num=0.05),
            EvaluatedHazardFactor(raw_name="六价铬化合物", canonical_name="六价铬化合物", category="化学有害因素", iarc_group="1", pctwa_str="0.05", primary_limit_num=0.05),
            EvaluatedHazardFactor(raw_name="碳酸钙粉尘", canonical_name="碳酸钙粉尘", category="粉尘"),
            EvaluatedHazardFactor(raw_name="滑石粉尘", canonical_name="滑石粉尘", category="粉尘"),
            EvaluatedHazardFactor(raw_name="二氧化硅(非晶态)/白炭黑", canonical_name="二氧化硅(非晶态)/白炭黑", category="粉尘"),
            EvaluatedHazardFactor(raw_name="六氟磷酸锂", canonical_name="六氟磷酸锂", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="二苯基甲烷二异氰酸酯", canonical_name="二苯基甲烷二异氰酸酯", category="化学有害因素", pctwa_str="0.05", pcstel_str="0.1", primary_limit_num=0.05),
        ]
        g_solids = _make_graph()
        det_rows_solid = build_gas_detector_schedule_rows(g_solids, solid_hazards, self.kb)
        self.assertEqual(det_rows_solid, [], f"固态/粉尘/金属烟绝不能生成固定式气体探头: {det_rows_solid}")

        ccps_solid = derive_critical_control_points(g_solids, solid_hazards, [])
        for c in ccps_solid:
            self.assertNotIn(
                "设置固定式有毒气体检测报警仪",
                c.engineering_and_mgmt_controls,
                f"固态/粉尘 CCP({c.factor_name}) 严禁写设置固定式有毒气体检测报警仪",
            )

        # 铁律 B & C：氧气探测器精准识别 + 控制器主机剥离 + 氯化氢关联 MAC=7.5 + 无机毒气标电化学传感器（严禁标 PID）
        g_det = _make_graph(
            emg=[
                EmergencyConfig(category="有毒可燃气体报警", item_name="氧气浓度探测器", location="综合车间一", quantity="14", specification_or_medium="探测:氧含量"),
                EmergencyConfig(category="有毒可燃气体报警", item_name="气体报警控制器", location="中控室", quantity="2", specification_or_medium="集中显示"),
                EmergencyConfig(category="有毒可燃气体报警", item_name="报警主机", location="厂务办公室", quantity="1", specification_or_medium="总线接收"),
                EmergencyConfig(category="有毒可燃气体报警", item_name="有毒气体探测器", location="厂区周界", quantity="4", specification_or_medium="探测:氯化氢"),
                EmergencyConfig(category="有毒可燃气体报警", item_name="有毒气体探测器", location="综合车间二", quantity="20", specification_or_medium="探测:氟化氢"),
            ]
        )
        inorg_hazards = [
            EvaluatedHazardFactor(raw_name="氨", canonical_name="氨", category="化学有害因素", is_highly_toxic=True, pctwa_str="20", pcstel_str="30", primary_limit_num=20.0),
            EvaluatedHazardFactor(raw_name="硫化氢", canonical_name="硫化氢", category="化学有害因素", is_highly_toxic=True, mac_str="10", primary_limit_num=10.0),
            EvaluatedHazardFactor(raw_name="一氧化碳", canonical_name="一氧化碳", category="化学有害因素", is_highly_toxic=True, pctwa_str="20", pcstel_str="30", primary_limit_num=20.0),
            EvaluatedHazardFactor(raw_name="氯气", canonical_name="氯气", category="化学有害因素", is_highly_toxic=True, mac_str="1", primary_limit_num=1.0),
            EvaluatedHazardFactor(raw_name="氮氧化物", canonical_name="氮氧化物（一氧化氮和二氧化氮）", category="化学有害因素", pctwa_str="5", pcstel_str="10", primary_limit_num=5.0),
        ]
        det_rows = build_gas_detector_schedule_rows(g_det, inorg_hazards, self.kb)
        o2_row = next((r for r in det_rows if "氧气" in r[2]), None)
        self.assertIsNotNone(o2_row)
        self.assertEqual(o2_row[3], "环境氧气探测器（电化学测氧传感器）")
        self.assertIn("19.5% VOL", o2_row[4])
        self.assertIn("GB/T 50493—2019 §5.5.3", o2_row[4])
        self.assertIn("23.5% VOL", o2_row[5])
        self.assertIn("距地坪 1.5~2.0 m（作业人员呼吸带高度）", o2_row[6])
        self.assertNotIn("PID", o2_row[3])

        ctrl_rows = [r for r in det_rows if "控制器主机" in r[3]]
        self.assertEqual(len(ctrl_rows), 2)
        for cr in ctrl_rows:
            self.assertEqual(cr[3], "区域报警控制器主机（非现场探头，集中声光显示）")

        hcl_row = next((r for r in det_rows if "氯化氢" in r[2]), None)
        self.assertIsNotNone(hcl_row)
        self.assertIn("电化学有毒气体传感器", hcl_row[3])
        self.assertNotIn("PID", hcl_row[3])
        self.assertIn("3.75", hcl_row[4])
        self.assertIn("7.5", hcl_row[5])

        for gas_key in ("氟化氢", "氯化氢", "氨", "硫化氢", "一氧化碳", "氯气", "二氧化氮"):
            g_row = next((r for r in det_rows if gas_key in r[2]), None)
            self.assertIsNotNone(g_row, f"缺失气体探测行: {gas_key}")
            self.assertIn("电化学有毒气体传感器", g_row[3], f"{gas_key} 必须标电化学有毒气体传感器")
            self.assertNotIn("PID", g_row[3], f"{gas_key} 严禁标 PID")

        # 真实示例材料B项目：44 台氧气探测仪全部分类为环境氧气探测器，厂区周界氯化氢准确计算 3.75/7.5，且无固态氟化物探头
        xt = self._load_real_graph("xintai_fluoride")
        xt_hz = identify_and_profile_hazards(xt, self.kb)
        xt_det = build_gas_detector_schedule_rows(xt, xt_hz, self.kb)
        xt_o2 = [r for r in xt_det if "氧气" in r[2]]
        self.assertEqual(len(xt_o2), 4)
        for r in xt_o2:
            self.assertEqual(r[3], "环境氧气探测器（电化学测氧传感器）")
            self.assertIn("19.5% VOL", r[4])
            self.assertIn("23.5% VOL", r[5])
        self.assertFalse(any("不含氟化氢" in r[2] or "不含氟化 氢" in r[2] for r in xt_det))

    # =========================================================================
    # 3. 呼吸防护滤毒盒严格按 GB 2890—2022 区分“有机 vs 无机 vs 颗粒物”
    # =========================================================================

    def test_respiratory_filter_gb2890_chemical_class_first_and_65c_redline(self) -> None:
        g = _make_graph()
        hazards_batch1 = [
            EvaluatedHazardFactor(raw_name="其他粉尘", canonical_name="其他粉尘", category="粉尘"),
            EvaluatedHazardFactor(raw_name="锰及其无机化合物", canonical_name="锰及其无机化合物", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="锑及其化合物", canonical_name="锑及其化合物", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氟及其化合物（不含氟化氢）", canonical_name="氟及其化合物（不含氟化氢）", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氢氧化钠", canonical_name="氢氧化钠", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="三氧化铬", canonical_name="三氧化铬", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氟化氢", canonical_name="氟化氢", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氯化氢及盐酸", canonical_name="氯化氢及盐酸", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氮氧化物", canonical_name="氮氧化物（一氧化氮和二氧化氮）", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氨", canonical_name="氨", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="硫化氢", canonical_name="硫化氢", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="一氧化碳", canonical_name="一氧化碳", category="化学有害因素"),
        ]
        rows1 = build_ppe_and_noise_quant_rows(g, hazards_batch1, [])
        by_name1 = {r[2].split("（")[0]: r[3] for r in rows1[:-1]}

        # 纯颗粒物/金属烟/固态盐碱/三氧化铬：GB 2626 KN95/KP95 或 P2/P3，严禁配棕色 A 型盒
        for k in ("其他粉尘", "锰及其无机化合物", "锑及其化合物", "氟及其化合物", "氢氧化钠", "三氧化铬"):
            self.assertIn("GB 2626—2019", by_name1[k], f"{k} 应选防颗粒物过滤元件")
            self.assertNotIn("A型（棕色）", by_name1[k], f"{k} 严禁选棕色 A 型活性炭盒")

        # 氮氧化物：E型（黄色）+ SCBA，严禁配棕色 AX/A 有机活性炭罐
        self.assertIn("E型（黄色）", by_name1["氮氧化物"])
        self.assertIn("SCBA", by_name1["氮氧化物"])
        self.assertNotIn("AX型（棕色）", by_name1["氮氧化物"])
        self.assertIn("E型（黄色）", by_name1["氟化氢"])
        self.assertIn("E型（黄色）", by_name1["氯化氢及盐酸"])
        self.assertIn("K型（绿色）", by_name1["氨"])
        self.assertIn("B型（灰色）", by_name1["硫化氢"])
        self.assertIn("SCBA", by_name1["硫化氢"])
        self.assertIn("CO 专用", by_name1["一氧化碳"])

        # 有机气体与蒸气：严格 65℃ 红线（>65℃ A型，≤65℃ AX型）
        hazards_org = [
            EvaluatedHazardFactor(raw_name="丙烯腈", canonical_name="丙烯腈", category="化学有害因素"),      # 77.3℃ -> A型
            EvaluatedHazardFactor(raw_name="甲乙酮", canonical_name="甲乙酮", category="化学有害因素"),      # 79.6℃ -> A型
            EvaluatedHazardFactor(raw_name="苯乙烯", canonical_name="苯乙烯", category="化学有害因素"),      # 145.2℃ -> A型
            EvaluatedHazardFactor(raw_name="乙酸乙酯", canonical_name="乙酸乙酯", category="化学有害因素"),  # 77.1℃ -> A型
            EvaluatedHazardFactor(raw_name="NMP", canonical_name="N-甲基吡咯烷酮", category="化学有害因素"), # 202℃ -> A型
            EvaluatedHazardFactor(raw_name="甲醇", canonical_name="甲醇", category="化学有害因素"),          # 64.7℃ -> AX型
            EvaluatedHazardFactor(raw_name="丙酮", canonical_name="丙酮", category="化学有害因素"),          # 56.1℃ -> AX型
            EvaluatedHazardFactor(raw_name="二氯甲烷", canonical_name="二氯甲烷", category="化学有害因素"),  # 39.8℃ -> AX型
            EvaluatedHazardFactor(raw_name="氯乙烯", canonical_name="氯乙烯", category="化学有害因素"),      # -13.4℃ -> AX型
            EvaluatedHazardFactor(raw_name="1,3-丁二烯", canonical_name="1,3-丁二烯", category="化学有害因素"), # -4.4℃ -> AX型
            EvaluatedHazardFactor(raw_name="甲醛", canonical_name="甲醛", category="化学有害因素"),          # -19.5℃ -> AX型
            EvaluatedHazardFactor(raw_name="环氧乙烷", canonical_name="环氧乙烷", category="化学有害因素"),  # 10.7℃ -> AX型
        ]
        rows_org = build_ppe_and_noise_quant_rows(g, hazards_org, [])
        by_org = {r[2].split("（")[0]: r[3] for r in rows_org[:-1]}
        for a_chem in ("丙烯腈", "甲乙酮", "苯乙烯", "乙酸乙酯", "N-甲基吡咯烷酮"):
            self.assertIn("A型（棕色）", by_org[a_chem], f"{a_chem} (BP>65℃) 应选 A型")
            self.assertNotIn("AX型", by_org[a_chem])
        for ax_chem in ("甲醇", "丙酮", "二氯甲烷", "氯乙烯", "1,3-丁二烯", "甲醛", "环氧乙烷"):
            self.assertIn("AX型（棕色）", by_org[ax_chem], f"{ax_chem} (BP≤65℃) 应选 AX型")

        # 理化表最后一列：绝不对 BP>65℃ 的丙烯腈/甲乙酮写“禁配普通A型”
        phys_rows = build_physicochemical_table_rows(g, hazards_org[:2])
        for r in phys_rows:
            self.assertNotIn("禁配普通A型", r[8], f"{r[1]} (BP>65℃) 严禁写禁配普通A型")

    # =========================================================================
    # 4. 理化常数物态/CO蒸气压/盐酸区分 + 通风过滤/量纲纠偏 + 经费表注
    # =========================================================================

    def test_physicochemical_state_co_vp_ventilation_filtering_and_investment_note(self) -> None:
        # 1) CO 蒸气压为 None，表中显示“—（常温永久气体）”，不再含错误的 3500
        self.assertIsNone(PHYSICOCHEMICAL_DB["一氧化碳"].vp_kpa_20c)
        g = _make_graph()
        phys_hz = [
            EvaluatedHazardFactor(raw_name="一氧化碳", canonical_name="一氧化碳", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氢氧化钾", canonical_name="氢氧化钾", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氢氧化钠", canonical_name="氢氧化钠", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="苯酚", canonical_name="苯酚", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="MDI", canonical_name="二苯基甲烷二异氰酸酯", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="顺酐", canonical_name="马来酸酐", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="苯酐", canonical_name="邻苯二甲酸酐", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氯化氢及盐酸", canonical_name="氯化氢及盐酸", category="化学有害因素"),
        ]
        phys_rows = build_physicochemical_table_rows(g, phys_hz)
        by_p = {r[1]: r for r in phys_rows}

        self.assertEqual(by_p["一氧化碳"][6], "—（常温永久气体）")
        self.assertNotIn("3500", by_p["一氧化碳"][6])
        self.assertIn("常温气体", by_p["一氧化碳"][8])

        for solid_name in ("氢氧化钾", "氢氧化钠", "苯酚", "二苯基甲烷二异氰酸酯", "马来酸酐", "邻苯二甲酸酐"):
            self.assertIn("常温固态", by_p[solid_name][8], f"{solid_name} 必判为常温固态")
            self.assertNotIn("高沸点液体", by_p[solid_name][8], f"{solid_name} 绝不判成高沸点液体")

        self.assertIn("无水HCl", by_p["氯化氢及盐酸"][4])
        self.assertIn("盐酸", by_p["氯化氢及盐酸"][8])

        # 2) 通风表：过滤非封闭涉毒车间 + 超大面积综合厂房局部隔间提示 + 过滤风速 20 M/S 量纲异常纠偏
        g_vent = _make_graph(
            buildings=[
                BuildingFacility(building_id="B1", name="综合生产车间", footprint_area_m2=6000.0, height_m=10.0, floors=1, fire_hazard_class="丙类"),
                BuildingFacility(building_id="B2", name="变配电室", footprint_area_m2=300.0, floors=1, fire_hazard_class="丁类"),
                BuildingFacility(building_id="B3", name="循环水泵房", footprint_area_m2=100.0, floors=1, fire_hazard_class="戊类"),
                BuildingFacility(building_id="B4", name="门卫", footprint_area_m2=50.0, floors=1, fire_hazard_class="民用"),
                BuildingFacility(building_id="B5", name="办公楼", footprint_area_m2=800.0, floors=3, fire_hazard_class="民用"),
                BuildingFacility(building_id="B6", name="集货台", footprint_area_m2=500.0, floors=1, fire_hazard_class="乙类"),
                BuildingFacility(building_id="B7", name="露天罐区", footprint_area_m2=1500.0, floors="--", fire_hazard_class="甲类"),
                BuildingFacility(building_id="B8", name="原辅料暂存区", footprint_area_m2=200.0, floors=1, fire_hazard_class="戊类"),
            ],
            prot=[
                ProtectionFacility(
                    facility_id="P1",
                    category="防尘除尘",
                    name="袋式除尘器(JKF3-6)",
                    served_locations_or_equipment="调整一楼",
                    technical_params="处理风量:3000CMH, 过滤风速:20M/S",
                )
            ],
        )
        vent_rows = build_ventilation_quant_rows(g_vent, [])
        bldg_names = [r[1] for r in vent_rows]
        self.assertTrue(any("综合生产车间" in n for n in bldg_names))
        for forbidden_b in ("变配电室", "循环水泵房", "门卫", "办公楼", "集货台", "露天罐区", "原辅料暂存区"):
            self.assertFalse(any(forbidden_b in n for n in bldg_names), f"不应为 {forbidden_b} 强推12次/h事故排风")

        big_row = next(r for r in vent_rows if "综合生产车间" in r[1])
        self.assertIn("按涉毒局部封闭隔间净体积核算事故排风", big_row[6])
        self.assertNotIn("H_eff", big_row[3])
        self.assertNotIn("V_net", big_row[3])

        dust_row = next(r for r in vent_rows if "JKF3-6" in r[1])
        self.assertIn("量纲异常纠偏提示", dust_row[6])
        self.assertIn("20 M/S", dust_row[6])

        # 3) 经费表注：明确写明分项比例为行业工程估算参考值
        inv_note, inv_rows = build_ehs_investment_schedule_rows(g, has_toxic_alarm=True)
        self.assertIn("分项比例为行业工程估算参考值，具体金额以初步设计概算为准", inv_note)
        self.assertIn("分项比例为行业工程估算参考值，具体金额以初步设计概算为准", inv_rows[0][5])

    # =========================================================================
    # 5. 隐蔽雷达调优(示例胶粘剂D/示例制造C)、沉淀二氧化硅、F.3.2 文案、WBGT 50%、标点清零
    # =========================================================================

    def test_bostik_dingpei_radar_silica_wbgt_risk_f32_and_zero_forbidden_tokens(self) -> None:
        # 1) 示例胶粘剂D：污水站 H2S/NH3 与热熔微量 CO 设 auto_include=False，不再进入默认 focus_hazards 和 CCP；
        #    同时精准识别硅烷偶联剂水解甲醇与聚醚多元醇
        bk = self._load_real_graph("bostik_adhesive")
        bk_radar = infer_hidden_hazard_radar(bk, self.kb)
        for non_auto in ("硫化氢", "氨", "一氧化碳"):
            hits = [r for r in bk_radar if r.name == non_auto]
            self.assertTrue(hits, f"示例胶粘剂D雷达应保留 {non_auto} 供 Gate2 按需勾选")
            self.assertTrue(all(not r.auto_include for r in hits), f"示例胶粘剂D非原辅料衍生项 {non_auto} 须设 auto_include=False")

        bk_hz = identify_and_profile_hazards(bk, self.kb)
        bk_focus_names = {h.canonical_name for h in bk_hz if h.is_focus_hazard}
        for bad in ("硫化氢", "氨", "一氧化碳"):
            self.assertNotIn(bad, bk_focus_names, f"示例胶粘剂D默认 focus_hazards 不应混入 {bad}")
        for must in ("二苯基甲烷二异氰酸酯", "N-甲基吡咯烷酮", "甲基丙烯酸甲酯", "甲醇", "聚醚多元醇"):
            self.assertIn(must, bk_focus_names, f"示例胶粘剂D缺失核心组分: {must}")

        bk_ccps = derive_critical_control_points(bk, bk_hz, [])
        bk_ccp_names = {c.factor_name for c in bk_ccps}
        for bad in ("硫化氢", "氨", "一氧化碳"):
            self.assertNotIn(bad, bk_ccp_names)

        # 2) 示例制造C：噪声、高温、其他粉尘位列核心重点因子与前三位真实岗位 CCP；丙烯腈统一 G2B 不写 IARC 1类
        dp = self._load_real_graph("dingpei_automation")
        dp_hz = identify_and_profile_hazards(dp, self.kb)
        dp_ms = evaluate_monitoring_compliance(dp, dp_hz, self.kb)
        dp_ccps = derive_critical_control_points(dp, dp_hz, dp_ms)
        top3_names = {c.factor_name.rstrip("a") for c in dp_ccps[:3]}
        self.assertEqual(top3_names, {"其他粉尘", "噪声", "高温"})
        for c in dp_ccps[:3]:
            self.assertIn("挤出岗位", c.unit_and_posts)
            self.assertNotIn("注塑岗位", c.unit_and_posts)

        an_hz = next(h for h in dp_hz if h.canonical_name == "丙烯腈")
        self.assertEqual(an_hz.iarc_group, "2B")
        an_ccp = next((c for c in dp_ccps if c.factor_name == "丙烯腈"), None)
        if an_ccp is not None:
            self.assertNotIn("IARC 1类", an_ccp.trigger_reason)

        # 3) 沉淀二氧化硅 -> 二氧化硅(非晶态)/白炭黑（匹配 5 mg/m³ OEL）
        self.assertEqual(canonicalize_factor_token("沉淀二氧化硅"), "二氧化硅(非晶态)/白炭黑")
        self.assertEqual(canonicalize_factor_token("沉淀二氧化硅（总尘）"), "二氧化硅(非晶态)/白炭黑")
        xt = self._load_real_graph("xintai_fluoride")
        xt_hz = identify_and_profile_hazards(xt, self.kb)
        sio2_hz = next((h for h in xt_hz if h.canonical_name == "二氧化硅(非晶态)/白炭黑"), None)
        self.assertIsNotNone(sio2_hz)
        self.assertEqual(sio2_hz.primary_limit_num, 5.0)

        # 4) risk_models.py F.3.2 文案：已有中国 OEL 物质无实测时写“项目暂无类比空气实测浓度，采用接触指数法(F.3.2)”，不误写“无中国OEL”
        bk_risk = evaluate_gbzt298_risk_matrix(bk, bk_hz, [])
        mdi_risk = next(r for r in bk_risk if r.factor_name == "二苯基甲烷二异氰酸酯")
        self.assertIn("项目暂无类比空气实测浓度，采用接触指数法(F.3.2)", mdi_risk.er_basis)
        self.assertNotIn("无中国OEL", mdi_risk.er_basis)
        nmp_risk = next(r for r in bk_risk if r.factor_name == "N-甲基吡咯烷酮")
        self.assertIn("暂无限值", nmp_risk.er_basis)

        # 5) 高温 WBGT 接触时间率匹配：50% 接触时间率匹配 50% 列（Ⅰ级 32℃ / Ⅱ级 30℃ / Ⅲ级 29℃），非固定 100%: 30℃
        wbgt_oels = self.kb.lookup_oel("高温")
        rec_50_h = MonitoringRecord(
            record_id="W1",
            unit_name="生产单元",
            workshop_or_area="注塑车间",
            sampling_point="挤出机旁",
            post_name="注塑岗位",
            factor_name_raw="高温",
            exposure_hours_per_day=4.0,  # 4h/8h = 50%
            metric_type="WBGT",
            raw_result_text="31.2",
            numeric_max=31.2,
            unit="℃",
        )
        oel_50, lim_50, disp_50 = match_record_oel(rec_50_h, wbgt_oels, "高温")
        self.assertIsNotNone(oel_50)
        self.assertIn("接触时间率50%", oel_50.conditions or "")
        self.assertEqual(lim_50, 32.0)
        self.assertIn("接触时间率50%", disp_50)

        rec_50_lvl2 = rec_50_h.model_copy(update={"metric_type": "WBGT(接触时间率50%, 体力劳动强度Ⅱ级)"})
        oel_50_2, lim_50_2, _ = match_record_oel(rec_50_lvl2, wbgt_oels, "高温")
        self.assertIsNotNone(oel_50_2)
        self.assertIn("接触时间率50%", oel_50_2.conditions or "")
        self.assertIn("Ⅱ级", oel_50_2.conditions or "")
        self.assertEqual(lim_50_2, 30.0)

        rec_25 = rec_50_h.model_copy(update={"exposure_hours_per_day": 1.5, "metric_type": "WBGT"})
        oel_25, lim_25, _ = match_record_oel(rec_25, wbgt_oels, "高温")
        self.assertIn("接触时间率25%", oel_25.conditions or "")
        self.assertEqual(lim_25, 33.0)

        # 6) 源码静态护栏：4 个核心模块清零『...』、［高毒］及表注中的 H_eff / N_calc 代码变量名
        root = pathlib.Path(__file__).resolve().parents[1]
        for rel in (
            "src/ehs_eval/plugins/ohs_pre_eval/hazard_inference.py",
            "src/ehs_eval/plugins/ohs_pre_eval/analyzers.py",
            "src/ehs_eval/plugins/ohs_pre_eval/engineering_calculators.py",
            "src/ehs_eval/plugins/ohs_pre_eval/risk_models.py",
        ):
            src_txt = (root / rel).read_text(encoding="utf-8")
            for forbidden in ("『", "』", "［高毒］", "H_eff", "N_calc"):
                self.assertNotIn(forbidden, src_txt, f"{rel} 仍残留禁用符号或代码变量名: {forbidden}")


if __name__ == "__main__":
    unittest.main()
