"""Round 4 通用性 SSOT 纠偏、DB 真值对齐与全书一致性防呆回归测试集。"""
from __future__ import annotations

import ast
import dataclasses
import sqlite3
import unittest
from pathlib import Path

from ehs_eval.authoring import (
    ClaimGroundingGate,
    DraftedReportDocument,
    DraftedSection,
    ExternalAuditFinding,
    ReportAuditGate,
    WholeBookConsistencyGate,
    build_audit_reference_sheet,
    verify_audit_findings,
)
from ehs_eval.config import STANDARDS_KB_PATH, WORKSPACE_DIR
from ehs_eval.domain import (
    AssetChangeKind,
    CanonicalProjectGraph,
    CollectionCategory,
    EnterpriseProfile,
    EquipmentAsset,
    FactStatus,
    MaterialItem,
    PhysicalState,
    ProjectNature,
    SourceRef,
    TracedValue,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin
from ehs_eval.plugins.ohs_pre_eval.analyzers import (
    EvaluatedHazardFactor,
    build_surveillance_plan,
    identify_and_profile_hazards,
)
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import (
    _extract_design_airflow_m3h,
    build_public_utility_hazard_rows,
    build_ventilation_quant_rows,
)
from ehs_eval.plugins.ohs_pre_eval.risk_models import _extract_max_process_temp_for_hazard
from ehs_eval.plugins.protocol import ReportEvaluationBundle, ReportKind, ReportTableData, SectionDefinition


def _tv(val, unit: str | None = None):
    return TracedValue(
        value=val,
        unit=unit,
        status=FactStatus.VERIFIED,
        sources=[SourceRef(doc_id="TEST_R4", doc_name="通用测试底稿.pdf", category=CollectionCategory.C02_FEASIBILITY_OVERVIEW)],
    )


class UniversalRound4SSOTTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.db_path = STANDARDS_KB_PATH
        cls.kb = StandardsRepository(cls.db_path)
        cls.plugin = OHSPreEvalPlugin()

    def _load_graph(self, pid: str) -> CanonicalProjectGraph:
        return CanonicalProjectGraph.model_validate_json(
            (WORKSPACE_DIR / "projects" / f"{pid}.graph.json").read_text(encoding="utf-8")
        )

    def test_kb_and_repository_ssot_titles(self) -> None:
        stds = self.kb.select_applicable_technical_standards(
            has_toxic_chemicals=True,
            has_dust=True,
            has_noise=True,
            has_high_temp=True,
            has_hazchem=True,
        )
        joined = "\n".join(stds)
        self.assertIn("《密闭空间作业职业危害防护规范》（GBZ/T 205—2007）", joined)
        self.assertIn("《密闭空间直读式仪器气体检测规范》（GBZ/T 206—2007）", joined)
        self.assertNotIn("密闭空间直读式仪器气体检测规范》（GBZ/T 205", joined)

        with sqlite3.connect(self.db_path) as con:
            rows = con.execute(
                "SELECT citation_text FROM law_regulation WHERE name = '建设项目职业病危害风险分类管理目录'"
            ).fetchall()
        self.assertTrue(rows)
        self.assertIn("国卫办职健发〔2021〕5号", rows[0][0])

    def test_external_auditor_gbzt298_sqrt_guardrail(self) -> None:
        sheet, wl, _ = build_audit_reference_sheet(self.kb)
        self.assertIn("HR × ER", sheet)
        self.assertIn("GBZ/T 205—2007", sheet)
        self.assertIn("GBZ/T 206—2007", sheet)
        self.assertIn("GBZ/T205-2007", {c.replace("—", "-") for c in wl} | wl)
        self.assertIn("GBZ/T206-2007", {c.replace("—", "-") for c in wl} | wl)

        fake_finding = ExternalAuditFinding(
            severity="致命",
            category="工程工艺",
            location="5.4",
            quote="R=√(HR×ER)",
            conflict_basis="GBZ/T 298—2017 中 R 应为 HR×ER 直接相乘，并非开方 √(HR×ER)，原文公式错误",
            suggestion="改为 R = HR×ER",
        )
        verified = verify_audit_findings(
            [fake_finding],
            "表5.4-1 采用 R=√(HR×ER) 计算半定量风险指数",
            whitelisted_codes=wl,
            no_oel_factors=set(),
        )
        self.assertTrue(
            any("GBZ/T 298" in w and "√(HR×ER)" in w for w in verified[0].hallucination_warnings),
            f"未拦截 GBZ/T 298 R=HR×ER 误判: {verified[0].hallucination_warnings}",
        )

    def test_multi_fan_airflow_sum_and_furnace_temp_sanitize(self) -> None:
        self.assertEqual(_extract_design_airflow_m3h("36000m³/h×7台、10000m³/h×1台"), (262000.0, None))
        self.assertEqual(
            _extract_design_airflow_m3h("现有布袋除尘装置设计处理风量为1350m³/h，已使用约1000m³/h，约需200m³/h"),
            (1350.0, None),
        )

        synthetic_g = CanonicalProjectGraph(
            project_id="tmp_temp_bleed",
            project_title=_tv("合成树脂测试"),
            project_nature=ProjectNature.EXPANSION,
            enterprise=EnterpriseProfile(company_name=_tv("测试企业"), risk_level=_tv("严重")),
            materials=[MaterialItem(material_id="M1", name="甲苯", physical_state=PhysicalState.LIQUID)],
            equipment=[
                EquipmentAsset(
                    equipment_id="E1",
                    name="T-1410调整槽",
                    operating_temp_c="40℃ / 750℃",
                )
            ],
        )
        hz = EvaluatedHazardFactor(
            canonical_name="甲苯",
            raw_name="甲苯",
            category="化学有害因素",
            cas="108-88-3",
            is_focus_hazard=True,
            is_highly_toxic=False,
            exposure_route="呼吸道吸入",
            health_effect_summary="中枢神经损害",
            occupational_disease_name="职业性急性甲苯中毒",
            mac_str="—",
            pctwa_str="50",
            pcstel_str="100",
            excursion_or_note="皮",
            derived_sources=["投料调整"],
        )
        extracted_t = _extract_max_process_temp_for_hazard(synthetic_g, hz, synthetic_g.materials[0])
        self.assertIsNotNone(extracted_t)
        self.assertLess(extracted_t, 100.0)

        xylene_hz = dataclasses.replace(hz, canonical_name="二甲苯（全部异构体）", raw_name="二甲苯", cas="1330-20-7")
        surv_rows = build_surveillance_plan([xylene_hz], self.kb)
        self.assertEqual(len(surv_rows), 1)
        self.assertIn("二甲苯", surv_rows[0]["contraindication"])

    def test_dingpei_round4_ssot_parity(self) -> None:
        g = self._load_graph("dingpei_automation")
        bundle = self.plugin.evaluate(g, self.kb)
        tbls = {t.table_id: t for t in bundle.tables}
        cards = {c.section_code: c for c in bundle.verdict_cards}

        # 1) 租赁既有厂房不显示新建/新购
        bld_statuses = [r[-1] for r in tbls["T_BUILDINGS"].rows]
        self.assertTrue(all("新建/新购" not in s for s in bld_statuses), f"仍残留新建/新购: {bld_statuses}")
        self.assertTrue(any("租赁" in s for s in bld_statuses))

        # 2) T_OEL_CHEM、T_SURVEILLANCE、T_WARNING_SIGNS 覆盖非重点化学/高毒物
        oel_names = " | ".join(r[1] for r in tbls["T_OEL_CHEM"].rows)
        for req in ("丙烯腈", "1,3-丁二烯", "苯乙烯", "苯酚", "其他粉尘"):
            self.assertIn(req, oel_names)

        surv_names = " | ".join(r[1] for r in tbls["T_SURVEILLANCE"].rows)
        for req in ("丙烯腈", "1,3-丁二烯", "苯乙烯", "苯酚"):
            self.assertIn(req, surv_names)

        sign_blob = " | ".join(" ".join(r) for r in tbls["T_WARNING_SIGNS"].rows)
        self.assertIn("丙烯腈", sign_blob)
        self.assertIn("高毒", sign_blob)

        # 3) 无固定式报警仪项目，2.4/10.2 不输出报警联锁和安装高度矛盾
        self.assertEqual(tbls["T_GAS_DETECTORS"].rows, [["—"] * 8])
        c24 = " ".join(cards["2.4"].engineering_facts)
        self.assertNotIn("最高等级密闭负压与报警联锁管控", c24)
        c102 = " ".join(cards["10.2"].engineering_facts)
        self.assertNotIn("重于空气距地坪", c102)

        # 4) 3.1（新建项目无第2章现状章）锁定本项目核定劳动定员 20 人
        self.assertEqual(cards["3.1"].locked_numbers.get("本项目核定劳动定员"), "20 人")

    def test_bostik_round4_ventilation_and_utility_ssot(self) -> None:
        g = self._load_graph("bostik_adhesive")
        hazards = identify_and_profile_hazards(g, self.kb)
        vent_rows = build_ventilation_quant_rows(g, hazards)
        vent_names = [r[1] for r in vent_rows]
        self.assertTrue(any("一车间" in nm for nm in vent_names))
        self.assertFalse(any("二车间" in nm for nm in vent_names), f"不应包含未承接本项目的二车间: {vent_names}")
        w1_row = next(r for r in vent_rows if "一车间" in r[1])
        self.assertIn("262,000", w1_row[6], f"一车间总排风量未累计 36000*7+10000*1=262000: {w1_row}")

        util_rows = build_public_utility_hazard_rows(g, hazards)
        util_blob = " | ".join(" ".join(r) for r in util_rows)
        self.assertNotIn("RTO", util_blob)
        self.assertNotIn("焚烧炉", util_blob)

    def test_changxing_and_xintai_round4_fixes(self) -> None:
        cx_g = self._load_graph("changxing_resin")
        cx_bundle = self.plugin.evaluate(cx_g, self.kb)
        cx_tbls = {t.table_id: t for t in cx_bundle.tables}
        cx_cards = {c.section_code: c for c in cx_bundle.verdict_cards}

        eq_temps = {r[3]: r[7] for r in cx_tbls["T_EQUIPMENT"].rows}
        self.assertNotIn("750", eq_temps.get("T-1410调整槽", ""))
        self.assertNotIn("750", eq_temps.get("T-1502调整槽", ""))

        comp_blob = " | ".join(" ".join(r) for r in cx_tbls["T_PROJECT_COMPOSITION"].rows)
        self.assertIn("两套 UPS", comp_blob)
        self.assertNotRegex(comp_blob, r"两套\s*UP(?!S)")
        self.assertNotRegex(comp_blob, r"\|\s*项目不(?![\u4e00-\u9fff])")
        self.assertNotIn("4压缩", comp_blob)

        sio2_row = next(r for r in cx_tbls["T_OEL_CHEM"].rows if "矽尘" in r[1])
        self.assertIn("50%", sio2_row[4])
        self.assertIn("80%", sio2_row[4])

        self.assertIn("识别危害因素总数", cx_cards["5.2"].locked_numbers)
        c12_1 = " ".join(cx_cards["12.1"].engineering_facts)
        self.assertIn("GBZ/T 298—2017", c12_1)

        xt_g = self._load_graph("xintai_fluoride")
        xt_bundle = self.plugin.evaluate(xt_g, self.kb)
        xt_tbls = {t.table_id: t for t in xt_bundle.tables}
        ppe_blob = " | ".join(" ".join(r) for r in xt_tbls["T_PPE"].rows)
        if any("AX型" in " ".join(r) for r in xt_tbls["T_PPE_NOISE_QUANT"].rows):
            self.assertIn("AX 型", ppe_blob)
        if any("SNR 20~25" in " ".join(r) for r in xt_tbls["T_PPE_NOISE_QUANT"].rows):
            self.assertIn("SNR 20~25 dB", ppe_blob)

    def test_gates_g13_cg07_and_exhaust_wind_direction(self) -> None:
        g = CanonicalProjectGraph(
            project_id="tmp_gate_r4",
            project_title=_tv("通用预评价测试项目"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(company_name=_tv("测试公司"), risk_level=_tv("严重")),
        )
        sec_42 = SectionDefinition(section_code="4.2", title="类比写实", level=2)
        sec_32 = SectionDefinition(section_code="3.2", title="总平面布置", level=2)
        tb = ReportTableData(
            section_code="3.2",
            table_id="T_DUMMY",
            table_number="表3.2-1",
            title="测试表",
            headers=[["序号", "项目", "结论"]],
            rows=[["1", "平面", "符合"]],
        )
        bundle = ReportEvaluationBundle(
            report_kind=self.plugin.report_kind,
            guide_standard="GBZ/T 196—2025",
            sections=[sec_32, sec_42],
            tables=[tb],
            verdict_cards=[],
        )
        gate = ReportAuditGate(bundle, self.kb)

        bad_42 = "本次现场勘查对拟建项目操作工接触水平进行实测确定。"
        v42 = gate.audit_section_prose("4.2", bad_42)
        self.assertTrue(any(v.rule_id == "G-13_PREEVAL_SELF_MEASUREMENT" for v in v42))
        healed_42, _ = gate.auto_heal_prose("4.2", [bad_42], v42)
        self.assertNotIn("本次现场勘查", healed_42[0])

        bad_32 = "排气筒排风口设于厂区最小频率风向下风向边缘（详见表3.2-1）。"
        v32 = gate.audit_section_prose("3.2", bad_32)
        self.assertTrue(any(v.rule_id == "G-11_FOREIGN_ENTITY_OR_CONTRADICTION" for v in v32))
        healed_32, _ = gate.auto_heal_prose("3.2", [bad_32], v32)
        self.assertIn("上风向", healed_32[0])

        doc = DraftedReportDocument(
            project_id="tmp_gate_r4",
            project_title="通用预评价测试项目",
            company_name="测试公司",
            report_kind="ohs_pre_eval",
            guide_standard="GBZ/T 196—2025",
            sections=[
                DraftedSection(section_code="3.2", title="总平面布置", level=2, authoring_mode="llm_guided", paragraphs=[bad_32]),
                DraftedSection(section_code="4.2", title="类比写实", level=2, authoring_mode="llm_guided", paragraphs=[bad_42]),
            ],
        )
        wb_findings = WholeBookConsistencyGate(doc, bundle, g).audit()
        self.assertTrue(any(f.rule_id == "WB-02_CROSS_SECTION_CONTRADICTION" for f in wb_findings))
        cg_findings = ClaimGroundingGate(doc, g).audit()
        self.assertTrue(any(f.rule_id == "CG-07_PREEVAL_SELF_MEASUREMENT" for f in cg_findings))

    def test_zero_enterprise_hardcoding_in_modified_sources(self) -> None:
        forbidden = ("示例化工A", "示例材料B", "示例制造C", "示例胶粘剂D", "常熟", "苏州", "湖州", "Bostik", "T-1410", "T-1502", "二车间", "36000")
        targets = [
            Path("src/ehs_eval/knowledge/repository.py"),
            Path("src/ehs_eval/authoring/external_auditor.py"),
            Path("src/ehs_eval/authoring/audit_gate.py"),
            Path("src/ehs_eval/authoring/quality_gates.py"),
            Path("src/ehs_eval/plugins/ohs_pre_eval/analyzers.py"),
            Path("src/ehs_eval/plugins/ohs_pre_eval/risk_models.py"),
            Path("src/ehs_eval/plugins/ohs_pre_eval/engineering_calculators.py"),
            Path("src/ehs_eval/plugins/ohs_pre_eval/plugin.py"),
        ]
        for path in targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    for tok in forbidden:
                        self.assertNotIn(tok, node.value, f"{path} 字符串常量中严禁出现 {tok!r}: {node.value[:80]!r}")


if __name__ == "__main__":
    unittest.main()
