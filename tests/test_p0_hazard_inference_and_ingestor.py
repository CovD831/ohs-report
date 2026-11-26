"""Wave 1 · P0 单元测试：源项组分穿透、7大隐蔽产害雷达、可研 PDF 去硬编码提取与合规红线门禁 G-09。"""
from __future__ import annotations

import unittest
from pathlib import Path

from ehs_eval.authoring.audit_gate import ReportAuditGate
from ehs_eval.config import RAW_PROJECTS_DIR, WORKSPACE_DIR
from ehs_eval.domain import (
    BuildingFacility,
    CanonicalProjectGraph,
    EnterpriseProfile,
    EquipmentAsset,
    MaterialItem,
    ProcessLine,
    ProcessStep,
    ProjectNature,
    SiteEnvironment,
    TracedValue,
    WorkforcePost,
)
from ehs_eval.ingestion.raw_pack_ingestor import (
    RawProjectPackIngestor,
    _extract_products_from_feasibility_pdf,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin
from ehs_eval.plugins.ohs_pre_eval.analyzers import (
    build_compliance_checklists,
    derive_critical_control_points,
    evaluate_monitoring_compliance,
    identify_and_profile_hazards,
)
from ehs_eval.plugins.ohs_pre_eval.hazard_inference import (
    InferredHazardRadarItem,
    RADAR_GROUP_BYPRODUCT,
    RADAR_GROUP_ERGONOMICS,
    RADAR_GROUP_MAINT_WELD,
    RADAR_GROUP_MIXTURE,
    RADAR_GROUP_POLYMER,
    RADAR_GROUP_QC_LAB,
    RADAR_GROUP_UTILITY,
    extract_material_hazard_candidates,
    infer_hidden_hazard_radar,
)


class TestP0HazardInferenceAndIngestor(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.plugin = OHSPreEvalPlugin()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def _load_graph(self, pid: str) -> CanonicalProjectGraph:
        path = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
        self.assertTrue(path.exists(), f"Missing graph fixture: {path}")
        return CanonicalProjectGraph.model_validate_json(path.read_text(encoding="utf-8"))

    def test_bracket_component_and_abbrev_and_cas_penetration(self) -> None:
        """修复括号剥离 Bug：验证括号内英文缩写、composition_pct、CAS 号及副产物全通道穿透。"""
        mats = [
            MaterialItem(material_id="M1", name="清洗剂（NMP）", composition_pct="N-甲基吡咯烷酮≥99.5%"),
            MaterialItem(material_id="M2", name="异氰酸酯类（4,4'-MDI/2,4'-MDI）"),
            MaterialItem(material_id="M3", name="增粘树脂（异丁烯甲酯）", composition_pct="异丁烯甲酯0.1-1%"),
            MaterialItem(material_id="M4", name="复合溶剂（DMF、THF、EA/BA、MEK、IPA）"),
            MaterialItem(material_id="M5", name="特种固化剂（TDI；HDI）"),
            MaterialItem(material_id="M6", name="未知商品名A", cas_numbers=["872-50-4", "101-68-8", "100-42-5"]),
            MaterialItem(material_id="M7", name="含氟蚀刻液（HF/DMAC）"),
            MaterialItem(material_id="M8", name="氯乙烯单体（VCM）"),
        ]
        all_names: set[str] = set()
        for m in mats:
            hits = extract_material_hazard_candidates(m, self.kb)
            all_names.update(h[0] for h in hits)

        expected = {
            "N-甲基吡咯烷酮",
            "二苯基甲烷二异氰酸酯",
            "甲基丙烯酸甲酯",
            "N,N-二甲基甲酰胺",
            "四氢呋喃",
            "乙酸乙酯",
            "乙酸丁酯",
            "甲乙酮",
            "异丙醇",
            "甲苯-2,4-二异氰酸酯",
            "六亚甲基二异氰酸酯",
            "苯乙烯",
            "氟化氢",
            "N,N-二甲基乙酰胺",
            "氯乙烯",
        }
        self.assertTrue(
            expected.issubset(all_names),
            f"穿透漏识组分：{expected - all_names}（实际提取：{all_names}）",
        )

    def test_dingpei_and_bostik_acceptance_hard_metrics(self) -> None:
        """硬验收指标：示例制造C与示例胶粘剂D（无现状报告项目）化学+粉尘均 ≥ 4 项、CCP 均 ≥ 3 项，且保留 NMP。"""
        # 1. 示例制造C（新建塑料载带）
        dp = self._load_graph("dingpei_automation")
        dp_bundle = self.plugin.evaluate(dp, self.kb)
        self.assertGreater(len(dp_bundle.tables), 20)
        dp_hazards = identify_and_profile_hazards(dp, self.kb)
        dp_cd = [h for h in dp_hazards if h.category in ("化学有害因素", "粉尘")]
        dp_cd_names = {h.canonical_name for h in dp_cd}
        self.assertGreaterEqual(len(dp_cd), 4, f"示例制造C化学+粉尘不足4项: {dp_cd_names}")
        for must in ("苯乙烯", "丙烯腈", "1,3-丁二烯"):
            self.assertIn(must, dp_cd_names, f"示例制造C漏识核心热解单体: {must}")
        self.assertTrue(
            {"聚乙烯粉尘", "碳酸钙粉尘"}.issubset(dp_cd_names),
            f"示例制造C漏识核心粉尘: {dp_cd_names}",
        )
        dp_ms = evaluate_monitoring_compliance(dp, dp_hazards, self.kb)
        dp_ccps = derive_critical_control_points(dp, dp_hazards, dp_ms)
        self.assertGreaterEqual(len(dp_ccps), 3, f"示例制造C CCP 不足 3 项: {[c.factor_name for c in dp_ccps]}")

        # 2. 示例胶粘剂D粘合剂（聚氨酯热熔胶扩建）
        bk = self._load_graph("bostik_adhesive")
        bk_bundle = self.plugin.evaluate(bk, self.kb)
        self.assertGreater(len(bk_bundle.tables), 20)
        bk_hazards = identify_and_profile_hazards(bk, self.kb)
        bk_cd = [h for h in bk_hazards if h.category in ("化学有害因素", "粉尘")]
        bk_cd_names = {h.canonical_name for h in bk_cd}
        self.assertGreaterEqual(len(bk_cd), 4, f"示例胶粘剂D化学+粉尘不足4项: {bk_cd_names}")
        for must in ("二苯基甲烷二异氰酸酯", "N-甲基吡咯烷酮", "甲基丙烯酸甲酯"):
            self.assertIn(must, bk_cd_names, f"示例胶粘剂D漏识核心组分: {must}")

        # 验证 N-甲基吡咯烷酮即使国内 GBZ 2.1 暂无限值也被保留，且 oel_summary 明确标示参照评估方式
        nmp_hz = next(h for h in bk_hazards if h.canonical_name == "N-甲基吡咯烷酮")
        self.assertIn("GBZ 2.1", nmp_hz.oel_summary)
        self.assertIn("GBZ/T 298", nmp_hz.oel_summary)
        self.assertEqual(nmp_hz.cas, "872-50-4")

        bk_ms = evaluate_monitoring_compliance(bk, bk_hazards, self.kb)
        bk_ccps = derive_critical_control_points(bk, bk_hazards, bk_ms)
        self.assertGreaterEqual(len(bk_ccps), 3, f"示例胶粘剂D CCP 不足 3 项: {[c.factor_name for c in bk_ccps]}")

    def test_all_seven_hidden_hazard_radar_groups(self) -> None:
        """验证 7 大隐蔽产害雷达分组均可按工程特征准确触发并输出规范 InferredHazardRadarItem。"""
        synth_graph = CanonicalProjectGraph(
            project_id="synth_7radar",
            project_title=TracedValue.pending("精密载带注塑及化工合成新建项目"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(company_name=TracedValue.pending("苏州精密测试有限公司")),
            materials=[
                MaterialItem(material_id="M1", name="清洗剂（NMP）", composition_pct="N-甲基吡咯烷酮 99%"),
                MaterialItem(material_id="M2", name="PVC颗粒", composition_pct="聚氯乙烯"),
                MaterialItem(material_id="M3", name="POM粒子", composition_pct="聚甲醛"),
                MaterialItem(material_id="M4", name="PTFE氟树脂", composition_pct="聚四氟乙烯"),
            ],
            process_lines=[
                ProcessLine(
                    line_id="L1",
                    name="合成与挤出线",
                    process_overview="反应合成、热熔挤出及载带分切包装",
                    steps=[
                        ProcessStep(
                            step_id="S1",
                            seq_no=1,
                            name="热反应段",
                            description="高温缩合",
                            intermediate_or_byproducts=["氯化氢", "甲醛"],
                            explicit_hazards_from_source=["苯乙烯"],
                        )
                    ],
                )
            ],
            buildings=[
                BuildingFacility(building_id="B1", name="污水站调节池"),
                BuildingFacility(building_id="B2", name="变配电房"),
                BuildingFacility(building_id="B3", name="蓄电池充电间"),
            ],
            equipment=[
                EquipmentAsset(equipment_id="E1", name="RTO焚烧炉", specification="850℃"),
                EquipmentAsset(equipment_id="E2", name="氩弧焊机", construction_material="304不锈钢"),
                EquipmentAsset(equipment_id="E3", name="原料试验机"),
                EquipmentAsset(equipment_id="E4", name="载带分切包装流水线"),
            ],
            workforce_posts=[
                WorkforcePost(post_id="P1", unit_id="U1", department_or_workshop="机修车间", post_name="电焊机修工", headcount_total=2),
                WorkforcePost(post_id="P2", unit_id="U1", department_or_workshop="品保部", post_name="QC化验员", headcount_total=2),
            ],
        )

        radar = infer_hidden_hazard_radar(synth_graph, self.kb)
        self.assertTrue(all(isinstance(x, InferredHazardRadarItem) for x in radar))
        groups = {x.radar_group for x in radar}
        expected_groups = {
            RADAR_GROUP_MIXTURE,
            RADAR_GROUP_POLYMER,
            RADAR_GROUP_BYPRODUCT,
            RADAR_GROUP_UTILITY,
            RADAR_GROUP_MAINT_WELD,
            RADAR_GROUP_QC_LAB,
            RADAR_GROUP_ERGONOMICS,
        }
        self.assertEqual(groups, expected_groups, f"雷达分组缺失: {expected_groups - groups}")

        names = {x.name for x in radar}
        for must in (
            "N-甲基吡咯烷酮",
            "氯化氢及盐酸",
            "氯乙烯",
            "甲醛",
            "氟化氢",
            "硫化氢",
            "氨",
            "硫酸及三氧化硫",
            "工频电场",
            "电焊烟尘",
            "锰及其无机化合物",
            "臭氧",
            "电焊弧光",
            "六价铬化合物",
            "长时间腕部重复作业（职业性腕管综合征风险）",
        ):
            self.assertIn(must, names, f"雷达漏报预期因素: {must}")

    def test_raw_pack_ingestor_generic_pdf_products_and_industry_fix(self) -> None:
        """验证去硬编码后的通用 PDF 提取：示例材料B完整行业名『无机盐制造』、示例化工A/示例材料B真实可研产品方案表精准提取。"""
        ingestor = RawProjectPackIngestor(self.kb)

        # 1. 示例材料B真实可研 PDF
        xt_pdf = RAW_PROJECTS_DIR / "xintai_fluoride" / "03_项目申请报告_可研_液体氯化钙氢氟酸氯化钾产品结构调整.pdf"
        self.assertTrue(xt_pdf.exists(), f"Missing PDF: {xt_pdf}")
        xt_info = ingestor._parse_feasibility_pdf(xt_pdf)
        self.assertEqual(xt_info["industry_code"].value, "C2613")
        self.assertEqual(xt_info["industry_name"].value, "无机盐制造")
        xt_prods = xt_info["products"]
        self.assertGreaterEqual(len(xt_prods), 9)
        xt_by_name = {p.name: p for p in xt_prods}
        self.assertIn("六氟磷酸锂", xt_by_name)
        self.assertAlmostEqual(xt_by_name["六氟磷酸锂"].capacity_after, 12000.0)
        self.assertIn("氟硼酸钾", xt_by_name)
        self.assertAlmostEqual(xt_by_name["氟硼酸钾"].capacity_before, 8510.856)
        self.assertAlmostEqual(xt_by_name["氟硼酸钾"].capacity_after, 6774.668)
        self.assertIn("氯化钙", xt_by_name)
        self.assertAlmostEqual(xt_by_name["氯化钙"].capacity_after, 180000.0)
        self.assertIn("氢氟酸", xt_by_name)
        self.assertAlmostEqual(xt_by_name["氢氟酸"].capacity_after, 10000.0)
        self.assertGreaterEqual(len(xt_info["process_lines"]), 3)

        # 2. 示例化工A真实可研 PDF
        cx_pdf = RAW_PROJECTS_DIR / "changxing_resin" / "03_项目申请报告_可研.pdf"
        self.assertTrue(cx_pdf.exists(), f"Missing PDF: {cx_pdf}")
        cx_info = ingestor._parse_feasibility_pdf(cx_pdf)
        self.assertEqual(cx_info["industry_code"].value, "C2651")
        self.assertEqual(cx_info["industry_name"].value, "初级形态塑料及合成树脂制造")
        cx_prods = cx_info["products"]
        self.assertEqual(len(cx_prods), 5)
        self.assertTrue(any(p.capacity_before == 35300.0 and p.capacity_after == 47300.0 and p.capacity_delta == 12000.0 for p in cx_prods))
        self.assertTrue(any("乙烯基树脂" in p.name and p.capacity_after == 6000.0 for p in cx_prods))
        self.assertTrue(any("饱和聚酯树脂" in p.name and p.capacity_after == 5000.0 for p in cx_prods))

        # 源码回归护栏：确认 raw_pack_ingestor.py 中彻底清除了 35300/47300 与 6774.668 硬编码分支
        src_text = (Path(__file__).resolve().parents[1] / "src/ehs_eval/ingestion/raw_pack_ingestor.py").read_text(encoding="utf-8")
        self.assertNotIn("35300", src_text)
        self.assertNotIn("47300", src_text)
        self.assertNotIn("6774.668", src_text)

    def test_analyzers_compliance_checklist_fixes(self) -> None:
        """验证 analyzers.py 合规修复：卫健委5号令管理机构条款与 GBZ 1 最小频率风向条款。"""
        graph = self._load_graph("dingpei_automation")
        graph.site_env = SiteEnvironment(
            dominant_wind_direction=TracedValue.pending("东南风"),
            min_freq_wind_direction=TracedValue.verified(
                "西北风",
                graph.project_title.sources[0],
            ),
        )
        hazards = identify_and_profile_hazards(graph, self.kb)
        checklists = build_compliance_checklists(graph, hazards, "2级", self.kb)

        mgmt_row1 = checklists["management"][0]
        self.assertNotIn("严重/较重", mgmt_row1[1])
        self.assertIn("职业病危害严重的用人单位，或劳动者超过一百人的存在职业病危害的用人单位", mgmt_row1[1])

        siting_row3 = checklists["siting"][2]
        self.assertEqual(siting_row3[2], "GBZ 1—2010 §5.1.4")
        self.assertIn("西北风", siting_row3[3])

        layout_row2 = checklists["layout"][1]
        self.assertEqual(layout_row2[2], "GBZ 1—2010 §5.2.1.4")
        self.assertIn("全年最小频率风向的上风侧", layout_row2[1])
        self.assertIn("西北风", layout_row2[3])

    def test_audit_gate_repealed_standards_typos_and_g09_auto_heal(self) -> None:
        """验证 audit_gate.py 新增废止/误写标准拦截替换与 G-09_REGULATORY_CONCEPT_REDLINE 自愈闭环。"""
        dp = self._load_graph("dingpei_automation")
        bundle = self.plugin.evaluate(dp, self.kb)
        gate = ReportAuditGate(bundle, self.kb)

        bad_prose = (
            "本工程通风检测按 AQ/T 4274-2016 执行，预评价依据 AQ/T 8009-2013，"
            "洗眼器参照 GB/T 38144.1—2019、GB/T 38144.2—2019、GB 38144.1—2025 及 GB 38144.2—2025，"
            "呼吸与听力护具按 GB/T 18664—2002、GB/T 23466—2009、GB/T 11651—2008 选型，"
            "总图和设备安全引用笔误 GBZ 50187-2012 和 GBZ 5083-1999。"
            "职业病危害较重企业（一般、较重、严重三类中的严重/较重类别）体检包含选检项目。"
        )
        vios = gate.audit_section_prose("1.1", bad_prose)
        rule_ids = {v.rule_id for v in vios}
        self.assertIn("G-05_REPEALED_STANDARD", rule_ids)
        self.assertIn("G-09_REGULATORY_CONCEPT_REDLINE", rule_ids)

        healed_paras, notes = gate.auto_heal_prose("1.1", [bad_prose], vios)
        healed_text = "\n".join(healed_paras)
        self.assertGreaterEqual(len(notes), 2)

        # 验证全部目标替换均已精准落实
        for must_have in (
            "WS/T 757—2016",
            "GBZ/T 196—2025",
            "GB 38144—2025",
            "GB 18664—2025",
            "GB 23466—2025",
            "GB 39800.1—2020",
            "GB 50187—2012",
            "GB 5083—2023",
            "一般、严重",
            "专项检查项目",
        ):
            self.assertIn(must_have, healed_text, f"自愈后缺少规范标准/表述: {must_have}")

        for must_gone in (
            "AQ/T 4274",
            "AQ/T 8009",
            "38144.1",
            "38144.2",
            "GB/T 18664",
            "GB/T 23466",
            "GB/T 11651",
            "GBZ 50187",
            "GBZ 5083",
            "职业病危害较重",
            "严重/较重",
            "一般、较重、严重",
            "选检项目",
        ):
            self.assertNotIn(must_gone, healed_text, f"自愈后仍残留违规项: {must_gone}")

        # 自愈后再过审计门禁必须 0 违规
        after_vios = gate.audit_section_prose("1.1", healed_text)
        self.assertEqual(after_vios, [], f"自愈后仍存在门禁违规: {after_vios}")


if __name__ == "__main__":
    unittest.main()
