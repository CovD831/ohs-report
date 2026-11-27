"""Round 5 代码优先结构化槽位直出架构 + 底座单一真值源(SSOT)全面收口回归测试集。"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

from ehs_eval.authoring import (
    ReportAuditGate,
    SegmentedReportAuthor,
    build_audit_reference_sheet,
)
from ehs_eval.config import STANDARDS_KB_PATH, WORKSPACE_DIR
from ehs_eval.domain import (
    CanonicalProjectGraph,
    CollectionCategory,
    EnterpriseProfile,
    FactStatus,
    ProjectNature,
    SourceRef,
    TracedValue,
)
from ehs_eval.flywheel import ExperienceFlywheelRepository
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin
from ehs_eval.plugins.ohs_pre_eval.analyzers import identify_and_profile_hazards
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import (
    detect_confined_space_carriers,
    project_uses_rto_or_incinerator,
)
from ehs_eval.plugins.protocol import ReportEvaluationBundle, ReportTableData, SectionDefinition


def _tv(val, unit: str | None = None):
    return TracedValue(
        value=val,
        unit=unit,
        status=FactStatus.VERIFIED,
        sources=[SourceRef(doc_id="TEST_R5", doc_name="通用测试底稿.pdf", category=CollectionCategory.C02_FEASIBILITY_OVERVIEW)],
    )


class UniversalRound5SlotArchitectureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository(STANDARDS_KB_PATH)
        cls.flywheel = ExperienceFlywheelRepository(WORKSPACE_DIR.parent / "knowledge" / "experience_flywheel.sqlite")
        cls.plugin = OHSPreEvalPlugin()

    def _load_graph(self, pid: str) -> CanonicalProjectGraph:
        return CanonicalProjectGraph.model_validate_json(
            (WORKSPACE_DIR / "projects" / f"{pid}.graph.json").read_text(encoding="utf-8")
        )

    def test_code_first_section_split_and_deterministic_slot_generation(self) -> None:
        author = SegmentedReportAuthor(kb=self.kb, flywheel=self.flywheel, llm_client=None)

        cx_g = self._load_graph("changxing_resin")
        cx_bundle = self.plugin.evaluate(cx_g, self.kb)
        cx_llm = [s.section_code for s in cx_bundle.sections if s.authoring_mode == "llm_guided"]
        self.assertLessEqual(len(cx_llm), 22, f"改扩建项目 llm_guided 节过多: {cx_llm}")
        for code in ("1.4", "3.1.1", "3.1.4", "3.8", "4.3", "9.2", "9.3", "12.1"):
            sec = next(s for s in cx_bundle.sections if s.section_code == code)
            self.assertEqual(sec.authoring_mode, "deterministic_prose", f"{code} 应迁为确定性槽位直出")

        dp_g = self._load_graph("dingpei_automation")
        dp_bundle = self.plugin.evaluate(dp_g, self.kb)
        dp_llm = [s.section_code for s in dp_bundle.sections if s.authoring_mode == "llm_guided"]
        self.assertLessEqual(len(dp_llm), 16, f"新建项目 llm_guided 节过多: {dp_llm}")
        dp_draft = author.draft_report(dp_g, dp_bundle, use_llm=False)
        dp_sec_map = {s.section_code: s for s in dp_draft.sections}
        self.assertEqual(dp_sec_map["11.1"].model_used, "deterministic_slot")
        self.assertEqual(dp_sec_map["8.2"].model_used, "deterministic_slot")
        self.assertEqual(dp_sec_map["1.3.1"].model_used, "deterministic_rule")
        self.assertIn("20 人", "\n".join(dp_sec_map["2.1.4"].paragraphs))

    def test_g14_ungrounded_numeric_gate_blocks_and_heals_fabricated_measurements(self) -> None:
        g = CanonicalProjectGraph(
            project_id="tmp_g14",
            project_title=_tv("通用数字白名单测试项目"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(company_name=_tv("测试企业"), risk_level=_tv("严重")),
        )
        sec = SectionDefinition(section_code="8.2", title="职业健康监护分析", level=2, authoring_mode="llm_guided")
        tb = ReportTableData(
            section_code="8.2",
            table_id="T_DUMMY",
            table_number="表8.2-1",
            title="监护表",
            headers=[["序号", "项目"]],
            rows=[["1", "噪声（限值85 dB(A)）"]],
        )
        bundle = ReportEvaluationBundle(
            report_kind=self.plugin.report_kind,
            guide_standard="GBZ/T 196—2025",
            sections=[sec],
            tables=[tb],
            verdict_cards=[],
        )
        gate = ReportAuditGate(bundle, self.kb)

        ok_prose = "对照表8.2-1，预期正常生产噪声控制在85 dB(A)以下。"
        self.assertFalse(any(v.rule_id == "G-14_UNGROUNDED_NUMERIC" for v in gate.audit_section_prose("8.2", ok_prose)))

        bad_prose = "本次检测点位实测噪声强度78.6～85.3 dB(A)、粉尘浓度0.4～2.1 mg/m³（详见表8.2-1）。"
        viols = gate.audit_section_prose("8.2", bad_prose)
        self.assertTrue(any(v.rule_id == "G-14_UNGROUNDED_NUMERIC" for v in viols))
        healed, _ = gate.auto_heal_prose("8.2", [bad_prose], viols)
        self.assertNotIn("85.3", healed[0])
        self.assertNotIn("2.1 mg/m³", healed[0])

    def test_bostik_round5_non_rto_small_vessel_and_clipping_ssot(self) -> None:
        g = self._load_graph("bostik_adhesive")
        self.assertFalse(project_uses_rto_or_incinerator(g))
        self.assertNotIn("RTO", detect_confined_space_carriers(g))

        bundle = self.plugin.evaluate(g, self.kb)
        tbls = {t.table_id: t for t in bundle.tables}

        for tid in ("T_COMPARABILITY", "T_ABNORMAL_CONFINED", "T_HEALTH_PHYS"):
            blob = " | ".join(" ".join(r) for r in tbls[tid].rows)
            self.assertNotIn("RTO", blob, f"{tid} 不应出现 RTO: {blob}")
            self.assertNotIn("RRTO", blob, f"{tid} 不应出现 RRTO")

        abn_fn = tbls["T_ABNORMAL_CONFINED"].footnote or ""
        self.assertIn("1.0 m³", abn_fn)

        vent_blob = " | ".join(" ".join(r) for r in tbls["T_VENTILATION_QUANT"].rows)
        self.assertIn("除尘后依托现有DA001排气筒排放", vent_blob)
        self.assertIn("吸附处理后依托现有DA007排气筒排放", vent_blob)

        author = SegmentedReportAuthor(kb=self.kb, flywheel=self.flywheel, llm_client=None)
        draft = author.draft_report(g, bundle, use_llm=False)
        sec_132 = next(s for s in draft.sections if s.section_code == "1.3.2")
        s132_txt = "\n".join(sec_132.paragraphs)
        self.assertIn("GB/T 50493—2019", s132_txt)
        self.assertIn("GB 18664—2025", s132_txt)

    def test_dingpei_xintai_changxing_round5_ssot_fixes(self) -> None:
        # 1) 示例制造C：应急检查表第1条与T_GAS_DETECTORS同源、丙烯腈/丁二烯法定监护、CCP提示缺失除尘设施
        dp_g = self._load_graph("dingpei_automation")
        dp_bundle = self.plugin.evaluate(dp_g, self.kb)
        dp_tbls = {t.table_id: t for t in dp_bundle.tables}
        self.assertNotIn("报警信号远传24h", dp_tbls["T_CHK_EMERGENCY"].rows[0][3])
        self.assertIn("不强制设固定式", dp_tbls["T_CHK_EMERGENCY"].rows[0][3])
        surv_map = {r[1]: r for r in dp_tbls["T_SURVEILLANCE"].rows}
        for ac in ("丙烯腈", "1,3-丁二烯"):
            key = next((k for k in surv_map if ac in k), None)
            self.assertIsNotNone(key, f"监护表缺失 {ac}")
            self.assertNotIn("未单列法定强制项", " ".join(surv_map[key]))
        ccp_row0 = " ".join(dp_tbls["T_CCP"].rows[0])
        self.assertIn("尚未单独配置粉尘捕集", ccp_row0)

        # 2) 示例材料B：防护类别去重、垃圾危害词过滤、盐酸99%标注合理性提示
        xt_g = self._load_graph("xintai_fluoride")
        xt_hz = identify_and_profile_hazards(xt_g, self.kb)
        self.assertFalse(any("汇总" in h.canonical_name for h in xt_hz))
        xt_bundle = self.plugin.evaluate(xt_g, self.kb)
        xt_tbls = {t.table_id: t for t in xt_bundle.tables}
        self.assertNotIn("防毒、防毒", xt_tbls["T_PROTECTION"].rows[0][1])
        hcl_blob = " | ".join(" ".join(r) for r in xt_tbls["T_MATERIALS"].rows if "盐酸" in r[1])
        self.assertIn("极限浓度约37%", hcl_blob)

        # 3) 示例化工A：化验室工程描述清洗、6x7000风机口径核对、盲审卡含矽尘>80%全三档
        cx_g = self._load_graph("changxing_resin")
        cx_bundle = self.plugin.evaluate(cx_g, self.kb)
        cx_tbls = {t.table_id: t for t in cx_bundle.tables}
        lab_blob = " | ".join(" ".join(r) for r in cx_tbls["T_PROJECT_COMPOSITION"].rows if "化验" in r[1])
        self.assertNotIn("酯化温度", lab_blob)
        fan_rows = [r for r in cx_tbls["T_PROTECTION"].rows if "7000m" in " ".join(r)]
        self.assertTrue(fan_rows and "42,000" in fan_rows[0][4], f"风机行未标注42000核算口径: {fan_rows}")

        sheet, _, _ = build_audit_reference_sheet(self.kb, cx_g, cx_bundle)
        self.assertRegex(sheet, r"游离SiO2含量[＞>]\s*80\s*%")

    def test_zero_enterprise_hardcoding_in_round5_sources(self) -> None:
        forbidden = ("示例化工A", "示例材料B", "示例制造C", "示例胶粘剂D", "Bostik", "T-1410", "T-1502", "二车间", "36000", "680L", "120888")
        targets = [
            Path("src/ehs_eval/knowledge/repository.py"),
            Path("src/ehs_eval/authoring/external_auditor.py"),
            Path("src/ehs_eval/authoring/audit_gate.py"),
            Path("src/ehs_eval/authoring/segmented_writer.py"),
            Path("src/ehs_eval/plugins/ohs_pre_eval/sections.py"),
            Path("src/ehs_eval/plugins/ohs_pre_eval/hazard_inference.py"),
            Path("src/ehs_eval/plugins/ohs_pre_eval/analyzers.py"),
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
