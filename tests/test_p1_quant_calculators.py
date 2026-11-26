"""Wave 1 · P1 职业卫生五大硬核定量工程计算算子内核全量边界与真实图谱实跑测试。"""
from __future__ import annotations

import math
import unittest
from decimal import Decimal
from pathlib import Path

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
    EvaluatedMonitoringSummary,
    determine_workshop_hygiene_grade,
    evaluate_monitoring_compliance,
    identify_and_profile_hazards,
)
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import (
    PHYSICOCHEMICAL_DB,
    build_auxiliary_room_quant_rows,
    build_ehs_investment_schedule_rows,
    build_gas_detector_schedule_rows,
    build_physicochemical_table_rows,
    build_ppe_and_noise_quant_rows,
    build_ventilation_quant_rows,
    compute_hearing_protection_metrics,
    lookup_physicochemical,
)
from ehs_eval.plugins.ohs_pre_eval.risk_models import (
    ChemicalRiskRow,
    compute_brief_scala_rf,
    evaluate_gbzt298_risk_matrix,
)


_TEST_SRC = SourceRef(doc_id="TEST_DOC", doc_name="unit_test_fixture.pdf")


def _tv(val, unit: str | None = None):
    if val is None:
        return TracedValue.pending()
    return TracedValue.verified(val, _TEST_SRC, unit=unit)


def _make_minimal_graph(
    *,
    shifts: list[WorkShift] | None = None,
    enclosure: EnclosureLevel = EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    materials: list[MaterialItem] | None = None,
    buildings: list[BuildingFacility] | None = None,
    prot: list[ProtectionFacility] | None = None,
    emg: list[EmergencyConfig] | None = None,
    posts: list[WorkforcePost] | None = None,
    headcount_total: int | None = 60,
    headcount_female: int | None = None,
    total_inv_wan: float | None = 2000.0,
    ehs_inv_wan: float | None = 120.0,
    risk_level: str | None = "严重",
) -> CanonicalProjectGraph:
    return CanonicalProjectGraph(
        project_id="unit_test_proj",
        project_title=_tv("测试化工项目"),
        project_nature=ProjectNature.NEW,
        total_investment_wan=_tv(total_inv_wan, unit="万元"),
        ehs_investment_wan=_tv(ehs_inv_wan, unit="万元"),
        project_headcount_total=_tv(headcount_total, unit="人"),
        project_headcount_female=_tv(headcount_female, unit="人"),
        enterprise=EnterpriseProfile(
            company_name=_tv("测试化工有限公司"),
            risk_level=_tv(risk_level),
        ),
        process_lines=[
            ProcessLine(
                line_id="L1",
                name="主工艺线",
                process_overview="主工艺反应与分装",
                steps=[
                    ProcessStep(
                        step_id="S1",
                        seq_no=1,
                        name="反应操作",
                        description="密闭反应与取样",
                        enclosure_level=enclosure,
                    )
                ],
            )
        ],
        materials=materials or [],
        buildings=buildings or [],
        protection_facilities=prot or [],
        emergency_configs=emg or [],
        work_shifts=shifts or [],
        workforce_posts=posts or [],
    )


class TestBriefScalaAndGBZT298(unittest.TestCase):
    def test_brief_scala_rf_boundaries(self) -> None:
        # 标准 8h/40h 及以下
        rf, note = compute_brief_scala_rf(8.0, 40.0)
        self.assertEqual(rf, 1.0)
        self.assertEqual(note, "标准8h/40h工时，RF=1.00")

        rf_short, _ = compute_brief_scala_rf(6.0, 30.0)
        self.assertEqual(rf_short, 1.0)

        # 12h 班制：RF_d = (8/12) * (12/16) = 0.50
        rf12, note12 = compute_brief_scala_rf(12.0, 40.0)
        self.assertAlmostEqual(rf12, 0.50, places=4)
        self.assertIn("0.50", note12)

        # 10h 班制：RF_d = (8/10) * (14/16) = 0.70
        rf10, _ = compute_brief_scala_rf(10.0, 40.0)
        self.assertAlmostEqual(rf10, 0.70, places=4)

        # 周工时超长 60h：RF_w = (40/60) * (108/128) = 0.5625
        rfw60, note_w60 = compute_brief_scala_rf(8.0, 60.0)
        self.assertAlmostEqual(rfw60, 0.5625, places=4)
        self.assertIn("RF_w", note_w60)

        # 日、周均超长时取最严格（最小）值
        rf_both, _ = compute_brief_scala_rf(12.0, 48.0)  # min(0.50, 0.78125) = 0.50
        self.assertAlmostEqual(rf_both, 0.50, places=4)

        rf_both2, _ = compute_brief_scala_rf(9.0, 60.0)  # min(0.8333, 0.5625) = 0.5625
        self.assertAlmostEqual(rf_both2, 0.5625, places=4)

        # 极端工时下限保护 0.2
        rf_floor, note_floor = compute_brief_scala_rf(20.0, 40.0)  # raw 0.10 -> clamp 0.2
        self.assertEqual(rf_floor, 0.2)
        self.assertIn("下限保护", note_floor)

        # 非法参数抛出 ValueError
        with self.assertRaises(ValueError):
            compute_brief_scala_rf(0.0, 40.0)
        with self.assertRaises(ValueError):
            compute_brief_scala_rf(8.0, 200.0)

    def test_gbzt298_hr_scoring_and_physical_exclusion(self) -> None:
        graph = _make_minimal_graph(enclosure=EnclosureLevel.MANUAL_INTERMITTENT)
        hazards = [
            EvaluatedHazardFactor(raw_name="噪声", canonical_name="噪声", category="物理因素", primary_limit_num=85.0),
            EvaluatedHazardFactor(raw_name="高温", canonical_name="高温", category="物理因素", primary_limit_num=30.0),
            EvaluatedHazardFactor(raw_name="苯", canonical_name="苯", category="化学有害因素", cas="71-43-2", is_highly_toxic=True, iarc_group="1", primary_limit_num=6.0),
            EvaluatedHazardFactor(raw_name="TDI", canonical_name="甲苯二异氰酸酯", category="化学有害因素", primary_limit_num=0.1),
            EvaluatedHazardFactor(raw_name="苯乙烯", canonical_name="苯乙烯", category="化学有害因素", iarc_group="2A", primary_limit_num=50.0),
            EvaluatedHazardFactor(raw_name="NMP", canonical_name="N-甲基吡咯烷酮", category="化学有害因素", primary_limit_num=None),
            EvaluatedHazardFactor(raw_name="极低限值物", canonical_name="极低限值物", category="化学有害因素", primary_limit_num=0.5),
            EvaluatedHazardFactor(raw_name="中限值物", canonical_name="中限值物", category="化学有害因素", primary_limit_num=10.0),
            EvaluatedHazardFactor(raw_name="甲苯", canonical_name="甲苯", category="化学有害因素", primary_limit_num=50.0),
            EvaluatedHazardFactor(raw_name="低毒溶剂", canonical_name="低毒溶剂", category="化学有害因素", primary_limit_num=80.0),
            EvaluatedHazardFactor(raw_name="其他粉尘", canonical_name="其他粉尘", category="粉尘", primary_limit_num=8.0),
        ]
        rows = evaluate_gbzt298_risk_matrix(graph, hazards, [])
        names = {r.factor_name for r in rows}
        self.assertNotIn("噪声", names)
        self.assertNotIn("高温", names)

        by_name = {r.factor_name: r for r in rows}
        self.assertEqual(by_name["苯"].hr_level, 5)
        self.assertEqual(by_name["甲苯二异氰酸酯"].hr_level, 5)
        self.assertEqual(by_name["苯乙烯"].hr_level, 4)
        self.assertEqual(by_name["N-甲基吡咯烷酮"].hr_level, 4)
        self.assertEqual(by_name["极低限值物"].hr_level, 4)
        self.assertEqual(by_name["中限值物"].hr_level, 3)
        self.assertEqual(by_name["甲苯"].hr_level, 3)
        self.assertEqual(by_name["低毒溶剂"].hr_level, 2)
        self.assertEqual(by_name["其他粉尘"].hr_level, 3)  # limit 8.0 in [2.0, 20.0]

    def test_gbzt298_three_way_er_routing_and_brief_scala_amplification(self) -> None:
        # 1) 接触比值法(F.3.1)：人工间歇工艺 + 12h班制(RF=0.50) + 实测占标率 0.35 -> 折减后 0.70 -> ER=3
        graph_f31 = _make_minimal_graph(
            shifts=[WorkShift(shift_id="S1", name="三班两倒", hours_per_shift=12.0, shifts_per_day=2, hours_per_week=40.0)],
            enclosure=EnclosureLevel.MANUAL_INTERMITTENT,
        )
        hz_tol = EvaluatedHazardFactor(raw_name="甲苯", canonical_name="甲苯", category="化学有害因素", primary_limit_num=50.0)
        ms_tol = EvaluatedMonitoringSummary(
            factor_name="甲苯",
            category="化学有害因素",
            sample_points=4,
            min_max_display="10~17.5 mg/m³",
            max_numeric=17.5,
            oel_display="PC-TWA: 50 mg/m³",
            max_occupancy_ratio=0.35,
            exceed_count=0,
            pass_rate_pct=100.0,
            verdict="符合",
        )
        rows_f31 = evaluate_gbzt298_risk_matrix(graph_f31, [hz_tol], [ms_tol])
        self.assertEqual(len(rows_f31), 1)
        r31 = rows_f31[0]
        self.assertEqual(r31.method_used, "接触比值法(F.3.1)")
        self.assertEqual(r31.er_level, 3)
        self.assertIn("0.700", r31.er_basis)
        self.assertEqual(r31.risk_index, 3)  # sqrt(3*3) = 3

        # 2) 综合指数法(F.3.3)：全密闭 DCS + 实测占标率
        graph_f33 = _make_minimal_graph(
            enclosure=EnclosureLevel.FULL_CLOSED_DCS,
            materials=[MaterialItem(material_id="M1", name="甲苯", annual_usage=_tv(20.0, unit="t/a"))],
        )
        rows_f33 = evaluate_gbzt298_risk_matrix(graph_f33, [hz_tol], [ms_tol])
        self.assertEqual(rows_f33[0].method_used, "综合指数法(F.3.3)")
        self.assertIn("E/OEL_adj", rows_f33[0].er_basis)
        self.assertIn("EI2=1", rows_f33[0].er_basis)

        # 3) 接触指数法(F.3.2)：无类比检测且无中国 OEL（如 NMP）
        graph_f32 = _make_minimal_graph(
            enclosure=EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
            materials=[MaterialItem(material_id="M2", name="清洗剂（NMP）", annual_usage=_tv(25.0, unit="t/a"))],
        )
        hz_nmp = EvaluatedHazardFactor(raw_name="NMP", canonical_name="N-甲基吡咯烷酮", category="化学有害因素", primary_limit_num=None)
        rows_f32 = evaluate_gbzt298_risk_matrix(graph_f32, [hz_nmp], [])
        self.assertEqual(len(rows_f32), 1)
        r32 = rows_f32[0]
        self.assertEqual(r32.method_used, "接触指数法(F.3.2)")
        self.assertEqual(r32.hr_level, 4)
        # NMP: BP=202℃ -> EI1=2, SEMI_CLOSED -> EI2=2, 25t/a=0.5t/wk -> EI3=3, default 4h -> EI4=3
        # geom = (2*2*3*3)**0.25 = 36**0.25 = 2.449 -> round_half_up = 2
        self.assertEqual(r32.er_level, 2)
        self.assertEqual(r32.risk_index, 3)  # sqrt(4*2) = 2.828 -> 3
        self.assertEqual(r32.risk_label, "3级-中等风险")
        self.assertEqual(r32.coshh_control_band, "CS2 局部排风工程控制")


class TestEngineeringCalculators(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def test_physicochemical_db_coverage_and_table_rows(self) -> None:
        # 必须涵盖 >= 85 种工业化学品
        self.assertGreaterEqual(len(PHYSICOCHEMICAL_DB), 85)
        # 别名与 CAS 号精准检索
        self.assertEqual(lookup_physicochemical("顺酐").canonical_name, "马来酸酐")
        self.assertEqual(lookup_physicochemical("苯酐").canonical_name, "邻苯二甲酸酐")
        self.assertEqual(lookup_physicochemical("丁酮").canonical_name, "甲乙酮")
        self.assertEqual(lookup_physicochemical("氢氟酸").canonical_name, "氟化氢")
        self.assertEqual(lookup_physicochemical("30%盐酸").canonical_name, "氯化氢")
        self.assertEqual(lookup_physicochemical("清洗剂（NMP）").canonical_name, "N-甲基吡咯烷酮")
        self.assertEqual(lookup_physicochemical("未知名称", cas="100-42-5").canonical_name, "苯乙烯")

        graph = _make_minimal_graph(
            materials=[
                MaterialItem(
                    material_id="M1",
                    name="定制特种单体X",
                    cas_numbers=["99999-99-9"],
                    boiling_point_c=58.0,
                    flash_point_c=-5.0,
                    volatility_note="实测易挥发",
                    physical_state=PhysicalState.LIQUID,
                )
            ]
        )
        hazards = [
            EvaluatedHazardFactor(raw_name="苯乙烯", canonical_name="苯乙烯", category="化学有害因素", cas="100-42-5"),
            EvaluatedHazardFactor(raw_name="甲醇", canonical_name="甲醇", category="化学有害因素", cas="67-56-1"),
        ]
        rows = build_physicochemical_table_rows(graph, hazards)
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertEqual(len(row), 9)
        self.assertTrue(any("苯乙烯" in r[1] and "100-42-5" in r[2] for r in rows))
        self.assertTrue(any("定制特种单体X" in r[1] and "58" in r[4] and "实测易挥发" in r[8] for r in rows))

    def test_gas_detector_thresholds_and_mounting_height_physics(self) -> None:
        graph = _make_minimal_graph()
        hazards = [
            EvaluatedHazardFactor(raw_name="氟化氢", canonical_name="氟化氢", category="化学有害因素", is_highly_toxic=True, mac_str="2", primary_limit_num=2.0),
            EvaluatedHazardFactor(raw_name="苯乙烯", canonical_name="苯乙烯", category="化学有害因素", pctwa_str="50", pcstel_str="100", primary_limit_num=50.0),
            EvaluatedHazardFactor(raw_name="一氧化碳", canonical_name="一氧化碳", category="化学有害因素", pctwa_str="20", pcstel_str="30", primary_limit_num=20.0),
            EvaluatedHazardFactor(raw_name="氨", canonical_name="氨", category="化学有害因素", pctwa_str="20", pcstel_str="30", primary_limit_num=20.0),
        ]
        rows = build_gas_detector_schedule_rows(graph, hazards, self.kb)
        self.assertGreaterEqual(len(rows), 4)
        for row in rows:
            self.assertEqual(len(row), 8)
            self.assertIn("联锁事故风机", row[6])

        by_med = {r[2]: r for r in rows}
        # 氟化氢：MAC=2 -> 预报 1, 警报 2；相对密度 0.69 < 0.95 -> 释放源上方 0.5~2.0 m
        self.assertIn("1 mg/m³", by_med["氟化氢"][4])
        self.assertIn("2 mg/m³", by_med["氟化氢"][5])
        self.assertIn("释放源上方 0.5~2.0 m", by_med["氟化氢"][6])

        # 苯乙烯：PC-STEL=100 -> 预报 50, 警报 100；相对密度 3.60 > 1.05 -> 距地坪 0.3~0.6 m
        self.assertIn("50 mg/m³", by_med["苯乙烯"][4])
        self.assertIn("100 mg/m³", by_med["苯乙烯"][5])
        self.assertIn("距地坪 0.3~0.6 m", by_med["苯乙烯"][6])

        # 一氧化碳：相对密度 0.97 -> 呼吸带高度 1.5~1.8 m
        self.assertIn("呼吸带高度 1.5~1.8 m", by_med["一氧化碳"][6])

        # 氨：相对密度 0.59 -> 释放源上方 0.5~2.0 m
        self.assertIn("释放源上方 0.5~2.0 m", by_med["氨"][6])

    def test_ventilation_quant_height_clamping_and_airflow(self) -> None:
        graph = _make_minimal_graph(
            buildings=[
                BuildingFacility(
                    building_id="B1",
                    name="甲类合成车间",
                    footprint_area_m2=1000.0,
                    height_m=10.0,  # >6m 必须折算为有效高度 6.0m -> V_net = 6000 -> Q6=36000, Q_emg=72000
                    floors=1,
                    fire_hazard_class="甲类",
                ),
                BuildingFacility(
                    building_id="B2",
                    name="原料仓库",
                    footprint_area_m2=500.0,
                    height_m=None,  # 缺省按 6.0m -> V_net = 3000 -> Q6=18000, Q_emg=36000
                    floors=1,
                    fire_hazard_class="乙类",
                ),
            ],
            prot=[
                ProtectionFacility(
                    facility_id="P1",
                    category="全面与事故通风",
                    name="防爆轴流风机",
                    served_locations_or_equipment="原料仓库",
                    technical_params="事故风量:40000 m³/h; 正常风量:20000 m³/h",
                ),
                ProtectionFacility(
                    facility_id="P2",
                    category="防尘除尘",
                    name="拆袋投料脉冲袋式除尘器",
                    served_locations_or_equipment="甲类合成车间投料口",
                    technical_params="处理风量:8000 m³/h",
                ),
            ],
        )
        rows = build_ventilation_quant_rows(graph, [])
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertEqual(len(row), 7)
        # B1 折算 6.0m -> V_net=6,000.0, Q6=36,000, Q_emg,min=72,000
        self.assertIn("6.0 m", rows[0][3])
        self.assertIn("36,000 m³/h", rows[0][5])
        self.assertIn("72,000 m³/h", rows[0][5])
        # B2 已配事故风量 40,000 >= 36,000 -> 符合
        self.assertIn("符合", rows[1][6])
        self.assertIn("40,000", rows[1][6])
        # 袋式除尘器核验 0.5~1.0 m/s 与 >=16 m/s
        dust_row = next(r for r in rows if "除尘" in r[2])
        self.assertIn("0.5~1.0 m/s", dust_row[4])
        self.assertIn("≥16 m/s", dust_row[4])

    def test_ppe_boiling_point_redline_and_noise_snr_tmax(self) -> None:
        # 噪声护听器与 tmax 数学公式边界校验
        hm90 = compute_hearing_protection_metrics(90.0, snr_db=29.0)
        self.assertEqual(hm90["delta_eff_db"], 17.4)
        self.assertEqual(hm90["l_eff_db"], 72.6)
        self.assertAlmostEqual(float(hm90["t_max_hours"]), round(8.0 * (10.0 ** (-0.5)), 2), places=2)
        self.assertIn("最佳保护区", str(hm90["zone_verdict"]))

        hm88 = compute_hearing_protection_metrics(88.0, snr_db=29.0)
        self.assertAlmostEqual(float(hm88["t_max_hours"]), 4.01, places=2)  # 8 * 10^(-0.3) = 4.0095

        hm82 = compute_hearing_protection_metrics(82.0, snr_db=29.0)
        self.assertIsNone(hm82["t_max_hours"])
        self.assertIn("过度保护", str(hm82["zone_verdict"]))

        # PPE 过滤件严格选型
        graph = _make_minimal_graph()
        hazards = [
            EvaluatedHazardFactor(raw_name="苯乙烯", canonical_name="苯乙烯", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="甲醇", canonical_name="甲醇", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="二氯甲烷", canonical_name="二氯甲烷", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氟化氢", canonical_name="氟化氢", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="氨", canonical_name="氨", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="硫化氢", canonical_name="硫化氢", category="化学有害因素"),
            EvaluatedHazardFactor(raw_name="其他粉尘", canonical_name="其他粉尘", category="粉尘"),
        ]
        mon_noise = [
            EvaluatedMonitoringSummary(
                factor_name="噪声",
                category="物理因素",
                sample_points=5,
                min_max_display="78.2~91.0 dB(A)",
                max_numeric=91.0,
                oel_display="85 dB(A)",
                max_occupancy_ratio=None,
                exceed_count=1,
                pass_rate_pct=80.0,
                verdict="超标(1点)",
            )
        ]
        rows = build_ppe_and_noise_quant_rows(graph, hazards, mon_noise)
        self.assertEqual(len(rows), 8)
        for row in rows:
            self.assertEqual(len(row), 7)

        by_target = {r[2].split("（")[0]: r for r in rows}
        self.assertIn("A型（棕色）", by_target["苯乙烯"][3])
        self.assertIn("AX型", by_target["甲醇"][3])
        self.assertIn("禁配普通A型", by_target["甲醇"][3])
        self.assertIn("AX型", by_target["二氯甲烷"][3])
        self.assertIn("E型（黄色）", by_target["氟化氢"][3])
        self.assertIn("K型（绿色）", by_target["氨"][3])
        self.assertIn("B型（灰色）", by_target["硫化氢"][3])
        self.assertIn("SCBA", by_target["硫化氢"][3])
        self.assertIn("KN95", by_target["其他粉尘"][3])

        noise_row = rows[-1]
        self.assertIn("91 dB(A)", noise_row[2])
        self.assertIn("17.4 dB(A)", noise_row[5])
        self.assertIn("73.6 dB(A)", noise_row[5])
        self.assertIn("tmax", noise_row[5])

    def test_auxiliary_room_quant_and_women_room_thresholds(self) -> None:
        # 场景 A：常白班 150 人，明确女工 120 人（>100人 -> 必设独立妇女卫生室）
        g_large_f = _make_minimal_graph(
            shifts=[WorkShift(shift_id="S1", name="常白班", hours_per_shift=8.0, shifts_per_day=1, hours_per_week=40.0)],
            headcount_total=150,
            headcount_female=120,
        )
        summary_a, rows_a = build_auxiliary_room_quant_rows(g_large_f, "1级")
        self.assertEqual(summary_a["max_shift_headcount"], "150")
        self.assertEqual(summary_a["calc_base_headcount"], str(math.ceil(0.93 * 150)))  # 140
        self.assertEqual(summary_a["female_max_shift"], "120")
        self.assertIn("必设独立妇女卫生室", summary_a["women_room_verdict"])
        self.assertEqual(len(rows_a), 6)
        # 1级浴室（GBZ 1—2010 表10 为 3人/个）：ceil(140 / 3) = 47 个
        self.assertIn("最少 47 个", rows_a[0][4])
        # 女厕 >100人：7 + ceil(20/30) = 8 个
        self.assertIn("最少 8 个", rows_a[4][4])

        # 场景 B：常白班 100 人，女工 50 人（40~100人 -> 简易冲洗器）
        g_mid_f = _make_minimal_graph(
            shifts=[WorkShift(shift_id="S1", name="常白班", hours_per_shift=8.0, shifts_per_day=1, hours_per_week=40.0)],
            headcount_total=100,
            headcount_female=50,
        )
        summary_b, _ = build_auxiliary_room_quant_rows(g_mid_f, "2级")
        self.assertIn("简易温水箱及冲洗器", summary_b["women_room_verdict"])

        # 场景 C：未拆分男女工，三班倒 90 人 -> 最大班 30 人，默认 75%:25% -> 女工 <40 人不强制单设
        g_no_gender = _make_minimal_graph(
            shifts=[WorkShift(shift_id="S1", name="三班三倒", hours_per_shift=8.0, shifts_per_day=3, hours_per_week=40.0)],
            headcount_total=90,
            headcount_female=None,
        )
        summary_c, _ = build_auxiliary_room_quant_rows(g_no_gender, "3级")
        self.assertEqual(summary_c["max_shift_headcount"], "30")
        self.assertEqual(summary_c["calc_base_headcount"], str(math.ceil(0.93 * 30)))  # 28
        self.assertIn("75%:25%", summary_c["gender_basis"])
        self.assertIn("不强制单设", summary_c["women_room_verdict"])

    def test_ehs_investment_honesty_and_exact_conservation(self) -> None:
        # 情况 1：已核实专项经费 83.33 万元 -> 6 大科目之和必须严格等于 83.33（零舍入尾差）
        g_verified = _make_minimal_graph(total_inv_wan=5000.0, ehs_inv_wan=83.33, risk_level="严重")
        note_v, rows_v = build_ehs_investment_schedule_rows(g_verified, has_toxic_alarm=True)
        self.assertEqual(len(rows_v), 7)  # 6 科目 + 合计
        cat_sum = sum(Decimal(r[3]) for r in rows_v[:6])
        self.assertEqual(cat_sum, Decimal("83.33"))
        self.assertEqual(rows_v[6][3], "83.33")
        self.assertIn("83.33", note_v)
        # has_toxic_alarm=True 时第 3 科目占比 18.0%，False 时 8.0%
        self.assertEqual(rows_v[2][4], "18.0%")
        _, rows_no_alarm = build_ehs_investment_schedule_rows(g_verified, has_toxic_alarm=False)
        self.assertEqual(rows_no_alarm[2][4], "8.0%")

        # 情况 2：原件未单列 ehs_investment_wan（严重类，总投资 5000 万 -> 1.5%~3.0% = 75.00~150.00 万建议参考区间）
        g_unverified = _make_minimal_graph(total_inv_wan=5000.0, ehs_inv_wan=None, risk_level="严重")
        note_u, rows_u = build_ehs_investment_schedule_rows(g_unverified, has_toxic_alarm=True)
        self.assertIn("参考区间", note_u)
        self.assertIn("75.00~150.00", note_u)
        self.assertIn("须在初步设计概算中分科目单列核定", rows_u[-1][5])
        self.assertNotIn("已核实", rows_u[-1][1])

        # 情况 3：一般类，总投资 500 万 -> 0.8%~1.5% = 4.00~7.50 万
        g_gen = _make_minimal_graph(total_inv_wan=500.0, ehs_inv_wan=None, risk_level="一般")
        note_g, _ = build_ehs_investment_schedule_rows(g_gen, has_toxic_alarm=False)
        self.assertIn("4.00~7.50", note_g)

        # 情况 4：总投资与专项经费均缺失 -> 严禁捏造数字
        g_empty = _make_minimal_graph(total_inv_wan=None, ehs_inv_wan=None, risk_level=None)
        note_e, rows_e = build_ehs_investment_schedule_rows(g_empty, has_toxic_alarm=False)
        self.assertIn("待初步设计概算", rows_e[-1][3])
        self.assertIn("暂未提供", note_e)


class TestRealBenchmarkProjectGraphs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def _load_graph(self, pid: str) -> CanonicalProjectGraph:
        p = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
        return CanonicalProjectGraph.model_validate_json(p.read_text(encoding="utf-8"))

    def test_all_four_real_graphs_run_all_p1_calculators_cleanly(self) -> None:
        for pid in ("changxing_resin", "xintai_fluoride", "dingpei_automation", "bostik_adhesive"):
            graph = self._load_graph(pid)
            hazards = identify_and_profile_hazards(graph, self.kb)
            mon_summaries = evaluate_monitoring_compliance(graph, hazards, self.kb)
            hygiene_grade, _ = determine_workshop_hygiene_grade(hazards)

            # 1. GBZ/T 298 风险评估矩阵
            risk_rows = evaluate_gbzt298_risk_matrix(graph, hazards, mon_summaries)
            for rr in risk_rows:
                self.assertIsInstance(rr, ChemicalRiskRow)
                self.assertIn(rr.hr_level, (1, 2, 3, 4, 5))
                self.assertIn(rr.er_level, (1, 2, 3, 4, 5))
                self.assertIn(rr.risk_index, (1, 2, 3, 4, 5))
                self.assertNotEqual(rr.category, "物理因素")

            if pid == "changxing_resin":
                self.assertGreaterEqual(len(risk_rows), 5)
                # 示例化工A存在 12h 三班两倒，应体现 RF=0.50 折减
                self.assertTrue(
                    any("RF=0.50" in r.er_basis or "RF=0.50" in r.verdict_note for r in risk_rows),
                    "changxing_resin 12h 班制未触发 Brief-Scala RF=0.50 折减",
                )
            elif pid == "xintai_fluoride":
                self.assertGreaterEqual(len(risk_rows), 5)
                hf_row = next((r for r in risk_rows if "氟化氢" in r.factor_name), None)
                self.assertIsNotNone(hf_row)
                self.assertEqual(hf_row.hr_level, 5)
            elif pid == "bostik_adhesive":
                # 示例胶粘剂D无类比检测且含 NMP/异氰酸酯 -> 路由至 F.3.2
                self.assertGreaterEqual(len(risk_rows), 2)
                self.assertTrue(all(r.method_used == "接触指数法(F.3.2)" for r in risk_rows))

            # 2. 理化与挥发特征表
            phys_rows = build_physicochemical_table_rows(graph, hazards)
            for row in phys_rows:
                self.assertEqual(len(row), 9)
            if pid in ("changxing_resin", "xintai_fluoride", "bostik_adhesive"):
                self.assertGreaterEqual(len(phys_rows), 2)

            # 3. 气体报警仪定量校核表
            alarm_rows = build_gas_detector_schedule_rows(graph, hazards, self.kb)
            for row in alarm_rows:
                self.assertEqual(len(row), 8)
            if pid in ("changxing_resin", "xintai_fluoride"):
                self.assertGreaterEqual(len(alarm_rows), 3)

            # 4. 通风定量校核表
            vent_rows = build_ventilation_quant_rows(graph, hazards)
            self.assertGreaterEqual(len(vent_rows), 1)
            for row in vent_rows:
                self.assertEqual(len(row), 7)

            # 5. PPE 与噪声定量校核表
            ppe_rows = build_ppe_and_noise_quant_rows(graph, hazards, mon_summaries)
            self.assertGreaterEqual(len(ppe_rows), 1)
            for row in ppe_rows:
                self.assertEqual(len(row), 7)
            self.assertTrue(any("17.4 dB(A)" in r[5] for r in ppe_rows))

            # 6. 辅助用室定员定量核算表
            aux_summary, aux_rows = build_auxiliary_room_quant_rows(graph, hygiene_grade)
            self.assertEqual(len(aux_rows), 6)
            self.assertGreaterEqual(int(aux_summary["calc_base_headcount"]), 1)

            # 7. 6 大科目防治经费概算表（所有 4 个标杆项目均有核定 ehs_investment_wan，必须严格守恒）
            inv_note, inv_rows = build_ehs_investment_schedule_rows(graph, has_toxic_alarm=len(alarm_rows) > 0)
            self.assertEqual(len(inv_rows), 7)
            self.assertTrue(bool(inv_note))
            if graph.ehs_investment_wan.is_present and graph.ehs_investment_wan.value:
                expected_dec = Decimal(str(graph.ehs_investment_wan.value)).quantize(Decimal("0.01"))
                actual_sum = sum(Decimal(r[3]) for r in inv_rows[:6])
                self.assertEqual(actual_sum, expected_dec, f"{pid} 经费分项加和不守恒")


if __name__ == "__main__":
    unittest.main()
