"""Round 3 通用性工程修正、防漏防撞与质量门禁综合回归测试集。"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from ehs_eval.authoring import (
    ClaimGroundingGate,
    DraftedReportDocument,
    DraftedSection,
    ExternalAuditFinding,
    ReportAuditGate,
    TableAuditGate,
    WholeBookConsistencyGate,
    apply_deterministic_humanizer,
    build_audit_reference_sheet,
    diversify_whole_book_repetitions,
    verify_audit_findings,
)
from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import (
    AssetChangeKind,
    BuildingFacility,
    CanonicalProjectGraph,
    CollectionCategory,
    EnterpriseProfile,
    EquipmentAsset,
    EvaluationUnit,
    FactStatus,
    MaterialItem,
    MonitoringRecord,
    PhysicalState,
    ProcessLine,
    ProcessStep,
    ProjectNature,
    PublicUtilityItem,
    SourceRef,
    TracedValue,
    WorkforcePost,
    WorkShift,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin
from ehs_eval.plugins.ohs_pre_eval.analyzers import (
    EvaluatedHazardFactor,
    build_compliance_checklists,
    build_surveillance_plan,
    match_record_oel,
)
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import (
    _extract_design_airflow_m3h,
    build_ehs_investment_schedule_rows,
    build_gas_detector_schedule_rows,
    build_public_utility_hazard_rows,
    build_ventilation_quant_rows,
    format_gb30871_confined_space_measures,
    lookup_physicochemical,
)
from ehs_eval.plugins.ohs_pre_eval.risk_models import _score_ei1_volatility_or_dust
from ehs_eval.plugins.protocol import ReportEvaluationBundle, ReportKind, ReportTableData, SectionDefinition


def _tv(val, unit: str | None = None):
    return TracedValue(
        value=val,
        unit=unit,
        status=FactStatus.VERIFIED,
        sources=[SourceRef(doc_id="TEST", doc_name="通用测试底稿.pdf", category=CollectionCategory.C02_FEASIBILITY_OVERVIEW)],
    )


def _make_base_graph(*, construction_mode_summary: str | None = None) -> CanonicalProjectGraph:
    return CanonicalProjectGraph(
        project_id="round3_synthetic",
        project_title=_tv("通用化工新材料建设项目"),
        project_nature=ProjectNature.NEW,
        enterprise=EnterpriseProfile(
            company_name=_tv("通用测试新材料有限公司"),
            plant_location=_tv("某市工业园纬二路10号"),
            industry_name=_tv("化学原料和化学制品制造业"),
            risk_level=_tv("较重"),
            construction_mode_summary=construction_mode_summary,
        ),
        evaluation_units=[
            EvaluationUnit(unit_id="U1", seq_no=1, name="综合车间一"),
            EvaluationUnit(unit_id="U2", seq_no=2, name="公用工程单元"),
        ],
        buildings=[
            BuildingFacility(
                building_id="B1",
                name="综合车间一",
                change_kind=AssetChangeKind.RELIED_EXISTING if construction_mode_summary else AssetChangeKind.NEWLY_BUILT,
                functional_zone="生产区",
            )
        ],
        equipment=[
            EquipmentAsset(equipment_id="EQ1", unit_id="U1", name="密闭反应釜", quantity_total=2),
            EquipmentAsset(equipment_id="EQ2", unit_id="U1", name="旋风脉冲除尘器", quantity_total=1),
        ],
        work_shifts=[WorkShift(shift_id="S1", name="常白班", shifts_per_day=1, hours_per_shift=8.0)],
        workforce_posts=[
            WorkforcePost(
                post_id="P1",
                unit_id="U1",
                department_or_workshop="综合车间一",
                post_name="投料反应操作工",
                headcount_total=4,
            ),
            WorkforcePost(
                post_id="P2",
                unit_id="U2",
                department_or_workshop="综合管理部",
                post_name="行政及门卫安保人员",
                headcount_total=2,
            ),
        ],
    )


class TestUniversalRound3Fixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.plugin = OHSPreEvalPlugin()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def test_external_auditor_cas_and_family_oel_resolution_plus_wbgt_guard(self) -> None:
        graph = _make_base_graph()
        graph.materials = [
            MaterialItem(material_id="M1", name="苯酚", cas_numbers=["108-95-2"]),
            MaterialItem(material_id="M2", name="三氧化铬", cas_numbers=["1333-82-0"]),
            MaterialItem(material_id="M3", name="三氧化二锑"),
            MaterialItem(material_id="M4", name="碳酸钙粉尘"),
            MaterialItem(material_id="M5", name="氟化锂"),
            MaterialItem(material_id="M6", name="白炭黑"),
            MaterialItem(material_id="M7", name="N-甲基吡咯烷酮", cas_numbers=["872-50-4"]),
        ]
        table_factors = [
            "苯酚",
            "三氧化铬",
            "三氧化二锑",
            "碳酸钙粉尘",
            "氟化锂",
            "白炭黑",
            "N-甲基吡咯烷酮",
        ]
        bundle = ReportEvaluationBundle(
            report_kind=ReportKind.OHS_PRE_EVAL,
            guide_standard="GBZ/T 196—2025",
            sections=[SectionDefinition(section_code="1.1", title="评价依据", level=2)],
            tables=[
                ReportTableData(
                    table_id="T_HEALTH_CHEM",
                    section_code="5.1",
                    table_number="表5.1-1",
                    title="化学有害因素健康影响表",
                    headers=[["序号", "危害因素", "备注"]],
                    rows=[[str(i + 1), nm, "测试"] for i, nm in enumerate(table_factors)],
                )
            ],
            verdict_cards=[],
        )
        sheet, whitelisted, no_oel_factors = build_audit_reference_sheet(self.kb, graph=graph, bundle=bundle)
        self.assertIn("`GBZ 2.2—2007` 第10.2.2条", sheet)
        for covered in ("苯酚", "三氧化铬", "三氧化二锑", "碳酸钙粉尘", "氟化锂", "白炭黑"):
            self.assertNotIn(covered, no_oel_factors, msg=f"{covered} 应命中 CAS 或家族 OEL 而非落入无限值集合")
        self.assertIn("N-甲基吡咯烷酮", no_oel_factors)

        # 验证 GBZ 2.2—2007 §10.2.2 (+1℃) 误报拦截护栏
        fake_wbgt_finding = ExternalAuditFinding(
            severity="重要",
            category="法规标准",
            location="表4.3-2",
            quote="依据 GBZ 2.2—2007 第10.2.2条，工作地点室外温度达到或超过30℃时WBGT限值增加1℃，本处取33℃。",
            conflict_basis="报告写室外温度≥30℃时WBGT接触限值+1℃达到33℃，怀疑擅自放宽限值并怀疑10.2.2条不存在",
            suggestion="删除+1℃条款",
        )
        kept = verify_audit_findings(
            [fake_wbgt_finding],
            "依据 GBZ 2.2—2007 第10.2.2条，工作地点室外温度达到或超过30℃时WBGT限值增加1℃，本处取33℃。",
            whitelisted_codes=whitelisted,
            no_oel_factors=no_oel_factors,
        )
        self.assertEqual(len(kept), 1)
        self.assertTrue(
            any("10.2.2" in w for w in kept[0].hallucination_warnings),
            msg=f"Expected §10.2.2 guardrail warning, got: {kept[0].hallucination_warnings}",
        )

    def test_diversify_whole_book_and_humanizer_prevent_syntax_collision_and_typos(self) -> None:
        # 构造 >6 次 "预期符合" 的多种搭配（句末、带标准宾语、不带空格接标准号）
        paras = [
            f"第{i}点检测数据预期符合。" for i in range(1, 5)
        ] + [
            "粉尘岗位预测浓（强）度预期符合国家现行职业卫生限值要求。",
            "噪声岗位8h等效声级预期符合现行规范标准要求。",
            "局部排风风速核验预期符合设计风速控制要求。",
            "高温作业WBGT指数预期符合 GBZ 2.2—2007 第10.2.2条限值。",
            "化学物PC-TWA浓（强）度预期符合国家标准。",
            "混合工种接触水平预期符合评价标准。",
            "新增岗位预期符合现行要求。",
        ]
        dsecs = [DraftedSection(section_code="6.1", title="防护设施分析", level=2, authoring_mode="llm_guided", paragraphs=paras)]
        diversify_whole_book_repetitions(dsecs)
        joined = "\n".join(dsecs[0].paragraphs)
        for bad in (
            "满足标准要求现行规范要求",
            "符合现行规范要求标准要求",
            "可满足防护要求现行规范要求",
            "达到规范控制水平控害要求",
            "满足标准要求GBZ",
            "满足标准要求 GBZ",
            "满足现行标准要求 GBZ",
        ):
            self.assertNotIn(bad, joined)
        self.assertLessEqual(joined.count("预期符合"), 6)

        cleaned = apply_deterministic_humanizer(
            "1.3.2",
            "本项目使用氮甲基吡咯烷酮与乙烯基树酯，满足标准要求现行规范要求，满足标准要求GBZ 2.1—2019，"
            "按《建设项目职业病危害预评价技术导则》（GBZ/T 196—2025）开展评价。",
        )
        self.assertIn("N-甲基吡咯烷酮", cleaned)
        self.assertIn("乙烯基树脂", cleaned)
        self.assertIn("《建设项目职业病危害预评价技术标准》（GBZ/T 196—2025）", cleaned)
        self.assertNotIn("满足标准要求现行规范要求", cleaned)
        self.assertNotIn("满足标准要求GBZ", cleaned)

    def test_risk_models_known_liquid_monomer_not_misclassified_as_dust(self) -> None:
        hz_mma = EvaluatedHazardFactor(raw_name="甲基丙烯酸甲酯", canonical_name="甲基丙烯酸甲酯", category="化学有害因素")
        solid_carrier = MaterialItem(
            material_id="M_POLY",
            name="含甲基丙烯酸甲酯的固体改性树脂粒料",
            physical_state=PhysicalState.SOLID_POWDER,
        )
        score, desc = _score_ei1_volatility_or_dust(hz_mma, lookup_physicochemical("甲基丙烯酸甲酯"), solid_carrier)
        self.assertNotIn("粉尘", desc)
        self.assertGreaterEqual(score, 2)

    def test_wbgt_exposure_rate_and_surveillance_and_checklist_guards(self) -> None:
        rec = MonitoringRecord(
            record_id="MR1",
            workshop_or_area="注塑工位",
            post_name="注塑操作工",
            factor_name_raw="高温（Ⅰ级轻劳动）",
            metric_type="WBGT",
            raw_result_text="29.5",
            numeric_max=29.5,
            unit="℃",
            exposure_time_rate_pct=50.0,
            exposure_hours_per_day=8.0,
        )
        matched_oel, eff_limit, display_str = match_record_oel(rec, self.kb.lookup_oel("高温"), factor_name="高温")
        self.assertIsNotNone(matched_oel)
        self.assertAlmostEqual(float(eff_limit or 0), 32.0, places=1)
        self.assertIn("32", display_str)

        hz_non_statutory = EvaluatedHazardFactor(
            raw_name="N-甲基吡咯烷酮",
            canonical_name="N-甲基吡咯烷酮",
            category="化学有害因素",
            cas="872-50-4",
            is_focus_hazard=True,
        )
        surv_rows = build_surveillance_plan([hz_non_statutory], self.kb)
        self.assertEqual(len(surv_rows), 1)
        self.assertIn("企业自主健康观察参考", surv_rows[0]["cycle"])
        self.assertIn("企业自主健康观察参考", surv_rows[0]["contraindication"])

        # 非罐区机械类+微量高毒物质验证检查表动态防泄漏与高毒口径一致
        graph = _make_base_graph()
        graph.materials = [MaterialItem(material_id="M_AN", name="ABS塑料颗粒", physical_state=PhysicalState.SOLID_POWDER)]
        hz_noise = EvaluatedHazardFactor(raw_name="噪声", canonical_name="噪声", category="物理因素", is_focus_hazard=True)
        hz_trace_ht = EvaluatedHazardFactor(
            raw_name="丙烯腈",
            canonical_name="丙烯腈",
            category="化学有害因素",
            is_highly_toxic=True,
            is_focus_hazard=False,
        )
        chks = build_compliance_checklists(graph, [hz_noise, hz_trace_ht], "Ⅲ级", self.kb)
        equip_layout_blob = " ".join(" ".join(r) for r in chks.get("equip_layout", []))
        self.assertNotIn("原辅材料不涉及《高毒物品目录》物质", equip_layout_blob)
        warn_blob = " ".join(" ".join(r) for r in chks.get("warning_signs", []))
        self.assertNotIn("酸碱罐区、高噪泵房", warn_blob)

    def test_public_utilities_investment_and_confined_space_fixes(self) -> None:
        graph = _make_base_graph()
        graph.utilities = [
            PublicUtilityItem(
                utility_id="UT1",
                system_type="空压制氮与供气系统",
                description="仅配置压缩空气机房供给气动仪表，无制氮装置。",
            ),
            PublicUtilityItem(
                utility_id="UT2",
                system_type="厂区给排水系统",
                description="生产排水经收集后直接接管排入市政污水管网，由园区污水处理厂集中处理，厂内不建污水站。",
            ),
        ]
        util_rows = build_public_utility_hazard_rows(graph, [])
        util_blob = " ".join(" ".join(r) for r in util_rows)
        self.assertNotIn("氮气窒息", util_blob)
        self.assertNotIn("缺氧窒息", util_blob)
        self.assertNotIn("废水调节池", util_blob)

        # 情况三（总投资与专项经费均缺失）不崩溃且动态带出设备文案（不幻觉 RTO/碱洗塔）
        note, rows = build_ehs_investment_schedule_rows(graph, has_toxic_alarm=False)
        self.assertEqual(len(rows), 7)
        self.assertIn("除尘", rows[0][2])
        self.assertNotIn("RTO", rows[0][2])
        self.assertIn("初步设计", note)

        # 受限空间载体超过 5 项仍保留至多 12 项
        carriers = [f"设备容器{i}" for i in range(1, 10)]
        msg = format_gb30871_confined_space_measures(carriers)
        for i in range(1, 10):
            self.assertIn(f"设备容器{i}", msg)

    def test_quality_gates_tb09_wb07_wb08_wb09_detection_and_negation_safety(self) -> None:
        graph = _make_base_graph(construction_mode_summary="租赁现有已建工业厂房实施设备安装，不涉及新建土建厂房")
        bundle = ReportEvaluationBundle(
            report_kind=ReportKind.OHS_PRE_EVAL,
            guide_standard="GBZ/T 196—2025",
            sections=[
                SectionDefinition(section_code="1.1", title="评价依据", level=2),
                SectionDefinition(section_code="5.1.4", title="施工期及试运行职业病危害辨识", level=3),
            ],
            tables=[
                ReportTableData(
                    table_id="T_PPE",
                    section_code="6.2",
                    table_number="表6.2-1",
                    title="PPE 表",
                    headers=[["序号", "车间/作业岗位", "防护用品"]],
                    rows=[["1", "—", "防尘口罩"]],
                ),
                ReportTableData(
                    table_id="T_PROJECT_COMPOSITION",
                    section_code="3.1",
                    table_number="表3.1-3",
                    title="项目组成表",
                    headers=[["序号", "项目组成", "内容"]],
                    rows=[["1", "公用工程", "给水 | 依托市政管网"]],
                ),
                ReportTableData(
                    table_id="T_PROTECTION",
                    section_code="6.1",
                    table_number="表6.1-1",
                    title="防护设施表",
                    headers=[["序号", "名称", "参数"]],
                    rows=[["1", "除尘系统", "风量3000m³/h，现有除尘装置处理"]],
                ),
                ReportTableData(
                    table_id="T_HEALTH_CHEM",
                    section_code="5.1",
                    table_number="表5.1-1",
                    title="健康影响表",
                    headers=[["序号", "危害因素", "毒性分级"]],
                    rows=[["1", "丙烯腈（高毒）", "高毒"]],
                ),
                ReportTableData(
                    table_id="T_CHK_EQUIP_LAYOUT",
                    section_code="6.1",
                    table_number="表6.1-6",
                    title="检查表",
                    headers=[["序号", "项目", "结论"]],
                    rows=[["1", "原辅材料不涉及《高毒物品目录》物质", "符合"]],
                ),
                ReportTableData(
                    table_id="T_CONSTRUCTION_HAZARDS",
                    section_code="5.1.4",
                    table_number="表5.1-4",
                    title="施工期辨识表",
                    headers=[["序号", "工序", "工种", "危害因素"]],
                    rows=[["1", "基坑开挖与打桩", "土建工", "水泥粉尘"]],
                ),
            ],
            verdict_cards=[],
        )
        tb_findings = TableAuditGate(bundle, graph).audit()
        self.assertIn("TB-09_CELL_INTEGRITY", {f.rule_id for f in tb_findings})
        self.assertGreaterEqual(sum(1 for f in tb_findings if f.rule_id == "TB-09_CELL_INTEGRITY"), 3)

        bad_draft = DraftedReportDocument(
            project_id=graph.project_id,
            project_title="通用测试",
            company_name="通用测试公司",
            report_kind="ohs_pre_eval",
            guide_standard="GBZ/T 196—2025",
            sections=[
                DraftedSection(
                    section_code="1.1",
                    title="评价依据",
                    level=2,
                    authoring_mode="llm_guided",
                    paragraphs=["使用氮甲基吡咯烷酮且满足标准要求现行规范要求，尾部经RTO蓄热焚烧处理。"],
                ),
                DraftedSection(
                    section_code="5.1.4",
                    title="施工期职业病危害辨识",
                    level=3,
                    authoring_mode="llm_guided",
                    paragraphs=["现场需开展土建基础开挖和商品混凝土浇筑。"],
                ),
            ],
        )
        wb_findings = WholeBookConsistencyGate(bad_draft, bundle, graph).audit()
        wb_rules = {f.rule_id for f in wb_findings}
        self.assertIn("WB-07_SYNTAX_COLLISION", wb_rules)
        self.assertIn("WB-08_FACT_PARITY", wb_rules)
        self.assertIn("WB-09_NO_CIVIL_WORK_LEAK", wb_rules)

        # 验证合规否定语境不误报 WB-08 / WB-09
        clean_bundle = bundle.model_copy(
            update={
                "tables": [
                    tb
                    for tb in bundle.tables
                    if tb.table_id not in ("T_CHK_EQUIP_LAYOUT", "T_CONSTRUCTION_HAZARDS")
                ]
            }
        )
        safe_draft = DraftedReportDocument(
            project_id=graph.project_id,
            project_title="通用测试",
            company_name="通用测试公司",
            report_kind="ohs_pre_eval",
            guide_standard="GBZ/T 196—2025",
            sections=[
                DraftedSection(
                    section_code="1.1",
                    title="评价依据",
                    level=2,
                    authoring_mode="llm_guided",
                    paragraphs=["本项目不采用RTO焚烧工艺，类比项目曾设RTO而本项目改用二级活性炭吸附。"],
                ),
                DraftedSection(
                    section_code="5.1.4",
                    title="施工期职业病危害辨识",
                    level=3,
                    authoring_mode="llm_guided",
                    paragraphs=["本项目租赁现有已建厂房，不涉及土建基础开挖及打桩作业。"],
                ),
            ],
        )
        safe_rules = {f.rule_id for f in WholeBookConsistencyGate(safe_draft, clean_bundle, graph).audit()}
        self.assertNotIn("WB-07_SYNTAX_COLLISION", safe_rules)
        self.assertNotIn("WB-08_FACT_PARITY", safe_rules)
        self.assertNotIn("WB-09_NO_CIVIL_WORK_LEAK", safe_rules)

    def test_four_real_benchmarks_round3_table_integrity_and_sanity(self) -> None:
        projects = ("changxing_resin", "xintai_fluoride", "dingpei_automation", "bostik_adhesive")
        for pid in projects:
            g_path = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
            self.assertTrue(g_path.exists(), msg=f"Missing graph file: {g_path}")
            graph = CanonicalProjectGraph.model_validate_json(g_path.read_text(encoding="utf-8"))
            bundle = self.plugin.evaluate(graph, self.kb)
            findings = TableAuditGate(bundle, graph).audit()
            errors = [f for f in findings if f.severity == "error"]
            self.assertEqual(errors, [], msg=f"{pid} TableAuditGate errors: {errors}")

            t_map = {t.table_id: t for t in bundle.tables}
            t_comp = t_map.get("T_PROJECT_COMPOSITION")
            if t_comp:
                for row in t_comp.rows:
                    for cell in row:
                        self.assertNotIn("|", str(cell))

            t_ppe = t_map.get("T_PPE")
            if t_ppe:
                for row in t_ppe.rows:
                    self.assertNotIn(str(row[1]).strip(), ("", "—", "-", "/"))

            t_wf = t_map.get("T_WORKFORCE")
            if t_wf:
                for row in t_wf.rows:
                    if len(row) >= 7:
                        self.assertNotIn(str(row[6]).strip(), ("", "—", "-", "/"))
                        if any(k in str(row[2]) for k in ("行政", "后勤", "门卫", "财务", "人资")):
                            self.assertNotIn("自动化监控与现场巡检操作", str(row[6]))

            card_11 = next((c for c in bundle.verdict_cards if c.section_code == "1.1"), None)
            self.assertIsNotNone(card_11)
            card_11_txt = " ".join(card_11.engineering_facts) if card_11 else ""
            if pid in ("xintai_fluoride", "dingpei_automation"):
                self.assertNotIn("RTO", card_11_txt)
            elif pid == "bostik_adhesive":
                self.assertIn("不并入厂区既有 RTO/焚烧处理系统", card_11_txt)

            # 全局零 "|"、无 "正常风量:/"、无企业股权混入通风表
            for tb in bundle.tables:
                for row in tb.rows:
                    for cell in row:
                        self.assertNotIn("|", str(cell), msg=f"{pid} {tb.table_id} 仍残余竖线: {cell}")

            if pid == "dingpei_automation":
                t_con = t_map["T_CONSTRUCTION_HAZARDS"]
                con_blob = " ".join(" ".join(r) for r in t_con.rows)
                self.assertNotIn("混凝土工", con_blob)
                self.assertNotIn("场地平整与土建基础施工", con_blob)

                t_pub = t_map["T_PUBLIC_UTILITY_HAZARDS"]
                for r in t_pub.rows:
                    r_txt = " ".join(r)
                    if "空压机" in r_txt or "变压器" in r_txt or "高低压开关柜" in r_txt:
                        self.assertNotEqual(r[1], "给排水系统", msg=f"公辅误归给排水: {r}")

                t_oel_n = t_map["T_OEL_NOISE"]
                self.assertIn("工频电场", t_oel_n.footnote or "")
                self.assertIn("5 kV/m", t_oel_n.footnote or "")

            if pid == "changxing_resin":
                t_vent = t_map["T_VENTILATION_QUANT"]
                vent_blob = " ".join(" ".join(r) for r in t_vent.rows)
                self.assertNotIn("热力有限公司", vent_blob)
                self.assertNotIn("正常风量:/", vent_blob)
                comp_blob = " ".join(" ".join(r) for r in t_map["T_PROJECT_COMPOSITION"].rows)
                self.assertNotIn("瞄准市场", comp_blob)

            if pid == "bostik_adhesive":
                det_blob = " ".join(" ".join(r) for r in t_map["T_GAS_DETECTORS"].rows)
                self.assertIn("硫化氢", det_blob)
                vent_blob = " ".join(" ".join(r) for r in t_map["T_VENTILATION_QUANT"].rows)
                self.assertNotIn("1,019,", vent_blob)

            if pid == "xintai_fluoride":
                vent_blob = " ".join(" ".join(r) for r in t_map["T_VENTILATION_QUANT"].rows)
                self.assertNotIn("681,90", vent_blob)

    def test_zero_record_fabrication_and_utility_airflow_guards(self) -> None:
        graph = _make_base_graph()
        graph.utilities = [
            PublicUtilityItem(
                utility_id="U_WATER",
                system_type="给排水系统",
                description="市政给水；拟建项目辅助装置主要包括供电、供气、仓库和给排水等。",
            ),
            PublicUtilityItem(
                utility_id="U_AIR",
                system_type="空压制氮与供气系统",
                description="仅配置螺杆空压机供应压缩空气，无制氮装置。",
            ),
            PublicUtilityItem(
                utility_id="U_PWR",
                system_type="供配电系统",
                description="依托园区10kV电网及厂内配电室变压器供电。",
            ),
        ]
        pub_rows = build_public_utility_hazard_rows(graph, [])
        for r in pub_rows:
            if "空压机" in r[2] or "变压器" in r[2]:
                self.assertNotEqual(r[1], "给排水系统")

        # 多台风机总风量与正常风量优先解析
        nq1, eq1 = _extract_design_airflow_m3h("4个，每台风机：风量9300 m³/h；事故风量:35366.4 m³/h; 正常风量:17668.2 m³/h")
        self.assertAlmostEqual(float(nq1 or 0), 17668.2, places=1)
        self.assertAlmostEqual(float(eq1 or 0), 35366.4, places=1)
        nq2, _ = _extract_design_airflow_m3h("防爆边墙风机，4个，每台风机：风量9300 m³/h")
        self.assertAlmostEqual(float(nq2 or 0), 37200.0, places=0)

        # 超大面积综合厂房不按整栋毛面积套算12次/h数值 + 过滤公司沿革余量误串
        graph.buildings = [
            BuildingFacility(building_id="B_BIG", name="一车间", footprint_area_m2=6000.0, floors=1, fire_hazard_class="丙类")
        ]
        graph.process_lines = [
            ProcessLine(
                line_id="PL_LEAK",
                name="测试产线",
                process_overview="某热力有限公司出资组建余量55t/h，排风设计风量30000m³/h余量充足",
                steps=[ProcessStep(step_id="S1", seq_no=1, name="投料", description="密闭投料")],
            )
        ]
        vent_rows = build_ventilation_quant_rows(graph, [EvaluatedHazardFactor(raw_name="甲醇", canonical_name="甲醇", category="化学有害因素")])
        big_row = next(r for r in vent_rows if "一车间" in r[1])
        self.assertIn("不按整栋毛面积套算", big_row[5])
        self.assertIn("按涉毒局部封闭隔间净体积核算事故排风", big_row[6])
        self.assertFalse(any("热力有限公司" in " ".join(r) for r in vent_rows))

        # 污水站自动补齐 H2S 固定式报警
        graph.buildings.append(BuildingFacility(building_id="B_WW", name="污水站", footprint_area_m2=120.0, floors=1))
        det_rows = build_gas_detector_schedule_rows(graph, [], self.kb)
        self.assertTrue(any("硫化氢" in r[2] and "污水站" in r[1] for r in det_rows))

        # CG-06 & G-12 零实测数值脑补拦截（保留国标限值引用白名单）
        bundle = ReportEvaluationBundle(
            report_kind=ReportKind.OHS_PRE_EVAL,
            guide_standard="GBZ/T 196—2025",
            sections=[SectionDefinition(section_code="4.3", title="类比企业检测结果分析", level=2)],
            tables=[
                ReportTableData(
                    table_id="T_ANALOG_MON_COMPLIANCE",
                    section_code="4.3",
                    table_number="表4.3-1",
                    title="类比检测资料核查表",
                    headers=[["序号", "项目", "说明"]],
                    rows=[["1", "汇总", "仅定性达标汇总"]],
                )
            ],
            verdict_cards=[],
        )
        bad_sec = DraftedSection(
            section_code="4.3",
            title="类比企业检测结果分析",
            level=2,
            authoring_mode="llm_guided",
            paragraphs=["反应工序乙酸乙酯实测0.4～2.1 mg/m³，MDI时间加权平均浓度低于0.005 mg/m³。"],
        )
        bad_doc = DraftedReportDocument(
            project_id=graph.project_id,
            project_title="通用测试",
            company_name="通用测试公司",
            report_kind="ohs_pre_eval",
            guide_standard="GBZ/T 196—2025",
            sections=[bad_sec],
        )
        cg_findings = ClaimGroundingGate(bad_doc, graph).audit()
        self.assertIn("CG-06_ZERO_RECORD_FABRICATION", {f.rule_id for f in cg_findings})

        rag = ReportAuditGate(bundle, self.kb)
        vios = rag.audit_section_prose("4.3", bad_sec.paragraphs[0])
        self.assertIn("G-12_ZERO_RECORD_FABRICATION", {v.rule_id for v in vios})

        safe_vios = rag.audit_section_prose(
            "4.3",
            "类比企业归档报告结论显示工作场所各检测指标均低于GBZ 2.1—2019限值 5 mg/m³，因未附逐点原始明细表，本项目采用风险评估法补充预测。",
        )
        self.assertNotIn("G-12_ZERO_RECORD_FABRICATION", {v.rule_id for v in safe_vios})


if __name__ == "__main__":
    unittest.main()
