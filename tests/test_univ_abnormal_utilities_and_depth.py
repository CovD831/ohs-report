"""模块2单元测试：通用公辅与环保单元辨识、反应机理与三段式暴露推演、非正常工况/检维修/受限空间（GB 30871—2022）专节、施工试车专节及国标角标清洗。"""
from __future__ import annotations

import ast
import pathlib
import unittest

from ehs_eval.authoring import ReportAuditGate, SegmentedReportAuthor
from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import (
    AssetChangeKind,
    BuildingFacility,
    CanonicalProjectGraph,
    EnclosureLevel,
    EnterpriseProfile,
    EquipmentAsset,
    EvaluationUnit,
    ExistingPlantState,
    MaterialItem,
    PhysicalState,
    ProcessLine,
    ProcessStep,
    ProductItem,
    ProjectNature,
    ProtectionFacility,
    PublicUtilityItem,
    SiteEnvironment,
    SourceRef,
    TracedValue,
    WorkforcePost,
    WorkShift,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin
from ehs_eval.plugins.ohs_pre_eval.analyzers import (
    canonicalize_factor_token,
    identify_and_profile_hazards,
    strip_gbz_footnote_suffix,
)
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import (
    build_abnormal_and_confined_space_rows,
    build_public_utility_hazard_rows,
    detect_confined_space_carriers,
)

_SRC = SourceRef(doc_id="UNIV_M2_TEST", doc_name="univ_domain_depth_fixture.pdf")


def _tv(val, unit: str | None = None):
    if val is None:
        return TracedValue.pending()
    return TracedValue.verified(val, _SRC, unit=unit)


class TestUnivAbnormalUtilitiesAndDepth(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.plugin = OHSPreEvalPlugin()
        cls.author = SegmentedReportAuthor(kb=cls.kb, flywheel=None, llm_client=None)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def _load_real_graph(self, pid: str) -> CanonicalProjectGraph:
        p = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
        return CanonicalProjectGraph.model_validate_json(p.read_text(encoding="utf-8"))

    # =========================================================================
    # 1. GBZ 2.1 表注小写角标伪影通用剥离 & OEL 回退查询 & 大写化学名保护
    # =========================================================================

    def test_gbz21_footnote_suffix_stripping_and_oel_fallback(self) -> None:
        # 表注小写字母 a~d 通用剥离
        self.assertEqual(strip_gbz_footnote_suffix("其他粉尘a"), "其他粉尘")
        self.assertEqual(canonicalize_factor_token("其他粉尘a"), "其他粉尘")
        self.assertEqual(canonicalize_factor_token("木粉尘b"), "木粉尘")
        self.assertEqual(canonicalize_factor_token("棉尘c"), "棉尘")
        self.assertEqual(canonicalize_factor_token("石棉纤维d"), "石棉纤维")
        self.assertEqual(canonicalize_factor_token("电焊烟尘a"), "电焊烟尘")
        self.assertEqual(canonicalize_factor_token("其他粉尘a（总尘）"), "其他粉尘（总尘）")

        # 绝不误伤大写字母结尾化学物质（双酚A、维生素A、辅酶A）
        self.assertEqual(strip_gbz_footnote_suffix("双酚A"), "双酚A")
        self.assertEqual(canonicalize_factor_token("双酚A"), "双酚A")
        self.assertEqual(canonicalize_factor_token("维生素A"), "维生素A")
        self.assertEqual(canonicalize_factor_token("辅酶A"), "辅酶A")

        # 危害识别全链路：输入“其他粉尘a”与“双酚A”，输出规范名零角标且 100% 命中标准 OEL
        g = CanonicalProjectGraph(
            project_id="test_fn_strip",
            project_title=_tv("粉体与树脂配料测试项目"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(company_name=_tv("通用材料测试有限公司")),
            materials=[
                MaterialItem(material_id="M1", name="双酚A", cas_numbers=["80-05-7"], physical_state=PhysicalState.SOLID_POWDER),
            ],
            workforce_posts=[
                WorkforcePost(
                    post_id="P1",
                    unit_id="U1",
                    department_or_workshop="配料车间",
                    post_name="投料工",
                    headcount_total=6,
                    declared_hazards=["其他粉尘a", "双酚A", "棉尘c"],
                )
            ],
            evaluation_units=[EvaluationUnit(unit_id="U1", seq_no=1, name="配料车间单元")],
        )
        hazards = identify_and_profile_hazards(g, self.kb)
        by_canon = {h.canonical_name: h for h in hazards}

        self.assertIn("其他粉尘", by_canon)
        self.assertNotIn("其他粉尘a", by_canon)
        self.assertEqual(by_canon["其他粉尘"].primary_limit_num, 8.0)
        self.assertEqual(by_canon["其他粉尘"].pctwa_str, "8")
        self.assertIn("超限倍数 2.0", by_canon["其他粉尘"].excursion_or_note)

        self.assertIn("双酚A", by_canon)
        self.assertEqual(by_canon["双酚A"].primary_limit_num, 5.0)
        self.assertEqual(by_canon["双酚A"].pctwa_str, "5")

        self.assertIn("棉尘", by_canon)
        self.assertNotIn("棉尘c", by_canon)
        self.assertEqual(by_canon["棉尘"].primary_limit_num, 1.0)

    # =========================================================================
    # 2. 形态一：精细化工改扩建（全要素公辅、反应式、四至空间实证、受限空间八项硬措施）
    # =========================================================================

    def test_chemical_expansion_utilities_mechanisms_3stage_and_gb30871_lock(self) -> None:
        g_chem = CanonicalProjectGraph(
            project_id="univ_chem_exp",
            project_title=_tv("年产2万吨特种丙烯酸酯扩建项目"),
            project_nature=ProjectNature.EXPANSION,
            total_investment_wan=_tv(8000.0, unit="万元"),
            ehs_investment_wan=_tv(240.0, unit="万元"),
            project_headcount_total=_tv(36, unit="人"),
            enterprise=EnterpriseProfile(
                company_name=_tv("华东精细合成新材料有限公司"),
                risk_level=_tv("严重"),
                existing_plant=ExistingPlantState(
                    established_year="2018年",
                    existing_headcount_total=_tv(120, unit="人"),
                ),
            ),
            site_env=SiteEnvironment(
                east_adjacent="园区经三路",
                south_adjacent="规划工业空地",
                west_adjacent="通用物流仓储企业",
                north_adjacent="园区纬二路",
                sensitive_targets_500m="厂界外500m范围内无居民区、医院及学校",
                spatial_layout_notes=[
                    "甲类合成车间位于厂区北侧（全年最小频率风向上风侧）",
                    "综合办公楼独立布置于厂区西南侧厂前区，距甲类车间 45 m",
                    "液体原料储罐区布置于厂区东北角并设 1.2 m 防火防渗围堰",
                ],
                dominant_wind_direction=_tv("东南风"),
                min_freq_wind_direction=_tv("东北风"),
            ),
            evaluation_units=[
                EvaluationUnit(unit_id="U1", seq_no=1, name="酯化合成生产单元", unit_category="主体生产单元"),
                EvaluationUnit(unit_id="U2", seq_no=2, name="罐区及装卸栈台单元", unit_category="储运单元"),
                EvaluationUnit(unit_id="U3", seq_no=3, name="公用辅助及三废治理单元", unit_category="公用辅助单元"),
            ],
            products=[ProductItem(name="特种丙烯酸酯单体", capacity_before=10000, capacity_delta=20000, capacity_after=30000, unit="t/a")],
            buildings=[
                BuildingFacility(building_id="B1", name="甲类合成车间", functional_zone="生产区", footprint_area_m2=1200, height_m=12, floors=2, fire_hazard_class="甲类"),
                BuildingFacility(building_id="B2", name="液体原料储罐区", functional_zone="仓储罐区", footprint_area_m2=600, floors="--", fire_hazard_class="甲类"),
                BuildingFacility(building_id="B3", name="危废暂存库", functional_zone="仓储罐区", footprint_area_m2=180, height_m=5, floors=1, fire_hazard_class="丙类"),
                BuildingFacility(building_id="B4", name="污水站调节池", functional_zone="公辅区", footprint_area_m2=300, floors=1),
                BuildingFacility(building_id="B5", name="变配电及UPS蓄电池间", functional_zone="公辅区", footprint_area_m2=220, floors=1, fire_hazard_class="丁类"),
                BuildingFacility(building_id="B6", name="质检分析化验楼", functional_zone="行政办公区", footprint_area_m2=400, height_m=8, floors=2),
            ],
            materials=[
                MaterialItem(material_id="M1", name="丙烯酸", cas_numbers=["79-10-7"], physical_state=PhysicalState.LIQUID, annual_usage=_tv(12000.0, unit="t/a")),
                MaterialItem(material_id="M2", name="正丁醇", cas_numbers=["71-36-3"], physical_state=PhysicalState.LIQUID, annual_usage=_tv(9500.0, unit="t/a")),
                MaterialItem(material_id="M3", name="甲苯", cas_numbers=["108-88-3"], physical_state=PhysicalState.LIQUID, annual_usage=_tv(800.0, unit="t/a")),
                MaterialItem(material_id="M4", name="对苯二酚阻聚剂", physical_state=PhysicalState.SOLID_POWDER, annual_usage=_tv(15.0, unit="t/a")),
            ],
            equipment=[
                EquipmentAsset(equipment_id="E1", unit_id="U1", tag_no="R-101", name="酯化反应釜", construction_material="316L不锈钢", quantity_total=4, operating_temp_c="115~125℃", operating_pressure_mpa="-0.06 MPa", enclosure_level=EnclosureLevel.FULL_CLOSED_DCS),
                EquipmentAsset(equipment_id="E2", unit_id="U1", tag_no="T-102", name="碱洗中和塔", construction_material="304不锈钢", quantity_total=2, enclosure_level=EnclosureLevel.FULL_CLOSED_DCS),
                EquipmentAsset(equipment_id="E3", unit_id="U2", tag_no="V-201", name="丙烯酸储罐", quantity_total=2),
                EquipmentAsset(equipment_id="E4", unit_id="U2", name="万向密闭装卸鹤管", quantity_total=2),
                EquipmentAsset(equipment_id="E5", unit_id="U3", name="燃气导热油锅炉", operating_temp_c="260℃", quantity_total=1),
                EquipmentAsset(equipment_id="E6", unit_id="U3", name="螺杆空压及PSA制氮机组", quantity_total=2),
                EquipmentAsset(equipment_id="E7", unit_id="U3", name="脉冲袋式除尘器", quantity_total=1),
            ],
            utilities=[
                PublicUtilityItem(utility_id="UT1", system_type="燃气导热油供热系统", description="配置1台400万大卡天然气导热油炉供酯化升温", involved_chemicals_or_fuels=["天然气"]),
                PublicUtilityItem(utility_id="UT2", system_type="空压制氮站", description="提供仪表压缩空气与反应釜99.9%氮气置换保护"),
                PublicUtilityItem(utility_id="UT3", system_type="循环冷却水及加药系统", description="敞开式逆流冷却塔配自动阻垢剂与液碱调节装置", involved_chemicals_or_fuels=["氢氧化钠"]),
                PublicUtilityItem(utility_id="UT4", system_type="废气碱液喷淋+RTO蓄热焚烧系统", description="酯化与罐区尾气经碱液喷淋塔预处理后送RTO焚烧排放"),
            ],
            protection_facilities=[
                ProtectionFacility(facility_id="PF1", category="防尘除尘", name="阻聚剂投料脉冲袋式除尘器", served_locations_or_equipment="甲类合成车间投料口", technical_params="设计风量:6000 m³/h"),
                ProtectionFacility(facility_id="PF2", category="防毒通风", name="碱液喷淋吸收塔+RTO蓄热焚烧系统", served_locations_or_equipment="酯化反应釜及储罐区", technical_params="处理风量:25000 m³/h"),
                ProtectionFacility(facility_id="PF3", category="防毒通风", name="危废库活性炭吸附箱", served_locations_or_equipment="危废暂存库", technical_params="处理风量:4000 m³/h"),
            ],
            process_lines=[
                ProcessLine(
                    line_id="PL1",
                    unit_id="U1",
                    name="特种丙烯酸酯连续酯化产线",
                    process_overview="丙烯酸与正丁醇在甲苯带水剂存在下于酯化反应釜内负压加热酯化生成丙烯酸丁酯与水，经碱洗中和、减压脱溶精馏后密闭灌装。",
                    steps=[
                        ProcessStep(
                            step_id="S1",
                            seq_no=1,
                            name="密闭计量与固体阻聚剂投料",
                            description="丙烯酸与正丁醇由罐区密闭泵送计量入釜，人工经负压投料站投入微量固体阻聚剂。",
                            operating_conditions="常温微负压",
                            equipment_names=["丙烯酸计量泵", "负压投料站"],
                            input_materials=["丙烯酸", "正丁醇", "对苯二酚阻聚剂"],
                            enclosure_level=EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
                            worker_operation_mode="DCS远程进料与间歇辅助拆袋投料（每班约0.5h）",
                            explicit_hazards_from_source=["丙烯酸", "其他粉尘a"],
                        ),
                        ProcessStep(
                            step_id="S2",
                            seq_no=2,
                            name="催化酯化反应与共沸脱水",
                            description="升温回流共沸带水完成酯化反应。",
                            reaction_equation_or_mechanism="CH2=CHCOOH + C4H9OH ⇌ CH2=CHCOOC4H9 + H2O（酸催化可逆酯化共沸脱水反应）",
                            operating_conditions="115~125℃，-0.06 MPa",
                            equipment_names=["R-101酯化反应釜", "共沸冷凝分水器"],
                            input_materials=["丙烯酸", "正丁醇", "甲苯"],
                            intermediate_or_byproducts=["丙烯酸丁酯"],
                            enclosure_level=EnclosureLevel.FULL_CLOSED_DCS,
                            worker_operation_mode="DCS中控室远程监盘+每2h现场巡检15min",
                        ),
                        ProcessStep(
                            step_id="S3",
                            seq_no=3,
                            name="碱洗中和与减压精馏灌装",
                            description="粗酯经液碱中和残酸后减压脱除甲苯，合格成品自动灌装。",
                            operating_conditions="70~95℃，-0.08 MPa",
                            equipment_names=["T-102碱洗中和塔", "自动灌装机"],
                            input_materials=["氢氧化钠"],
                            enclosure_level=EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
                            worker_operation_mode="自动灌装封口及在线密闭取样化验",
                        ),
                    ],
                )
            ],
            work_shifts=[WorkShift(shift_id="WS1", name="四班三倒", hours_per_shift=8.0, shifts_per_day=3, hours_per_week=40.0)],
            workforce_posts=[
                WorkforcePost(post_id="P1", unit_id="U1", department_or_workshop="甲类合成车间", post_name="酯化反应操作工", headcount_total=16, shift_name="四班三倒", operation_mode="DCS监控与定时巡检"),
                WorkforcePost(post_id="P2", unit_id="U2", department_or_workshop="储运罐区", post_name="罐区装卸工", headcount_total=8, shift_name="四班三倒", operation_mode="鹤管装卸连接与罐区巡检"),
                WorkforcePost(post_id="P3", unit_id="U3", department_or_workshop="品保化验室", post_name="分析化验员", headcount_total=6, shift_name="常白班", operation_mode="通风柜取样滴定与气相色谱分析"),
                WorkforcePost(post_id="P4", unit_id="U3", department_or_workshop="公辅机修部", post_name="机修电工", headcount_total=6, shift_name="常白班", operation_mode="配电巡检与机泵阀门检维修"),
            ],
        )

        bundle = self.plugin.evaluate(g_chem, self.kb)
        sec_map = {s.section_code: s for s in bundle.sections}
        tbl_map = {t.table_id: t for t in bundle.tables}
        card_map = {c.section_code: c for c in bundle.verdict_cards}

        # 1) 章节结构升级验证：5.1.2 / 5.1.3 / 5.1.4 均为 llm_guided 专节，表号为 表5.1-1 ~ 表5.1-4
        self.assertEqual(sec_map["5.1.2"].authoring_mode, "llm_guided")
        self.assertIn("公用辅助", sec_map["5.1.2"].title)
        self.assertEqual(sec_map["5.1.3"].authoring_mode, "llm_guided")
        self.assertIn("受限空间", sec_map["5.1.3"].title)
        self.assertEqual(sec_map["5.1.4"].authoring_mode, "llm_guided")
        self.assertIn("建设施工", sec_map["5.1.4"].title)

        self.assertEqual(tbl_map["T_HAZARD_DISTRIBUTION"].table_number, "表5.1-1")
        self.assertEqual(tbl_map["T_PUBLIC_UTILITY_HAZARDS"].section_code, "5.1.2")
        self.assertEqual(tbl_map["T_PUBLIC_UTILITY_HAZARDS"].table_number, "表5.1-2")
        self.assertEqual(tbl_map["T_ABNORMAL_CONFINED"].section_code, "5.1.3")
        self.assertEqual(tbl_map["T_ABNORMAL_CONFINED"].table_number, "表5.1-3")
        self.assertEqual(tbl_map["T_CONSTRUCTION_HAZARDS"].section_code, "5.1.4")
        self.assertEqual(tbl_map["T_CONSTRUCTION_HAZARDS"].table_number, "表5.1-4")

        # 2) T_PUBLIC_UTILITY_HAZARDS 全面覆盖 9+ 类公辅与环保治理子单元
        pu_rows = tbl_map["T_PUBLIC_UTILITY_HAZARDS"].rows
        self.assertGreaterEqual(len(pu_rows), 8)
        pu_blob = " | ".join(" ".join(r) for r in pu_rows)
        for expected_kw in ("导热油", "制氮", "循环冷却水", "污水站", "RTO", "袋式除尘", "危废", "化验", "储罐区", "蓄电池"):
            self.assertIn(expected_kw, pu_blob, f"公辅表缺失关键子项: {expected_kw}")
        self.assertIn("硫酸及三氧化硫", pu_blob, "UPS铅酸蓄电池间应识别硫酸雾风险")

        # 3) 3.3.1 注入厂界四至邻接与总平面空间方位实证
        facts_331 = "\n".join(card_map["3.3.1"].engineering_facts)
        self.assertIn("园区经三路", facts_331)
        self.assertIn("距甲类车间 45 m", facts_331)
        self.assertIn("东北风", facts_331)

        # 4) 3.5.1 与 5.1.1 注入化学反应式、副产物及三段式暴露推演
        facts_351 = "\n".join(card_map["3.5.1"].engineering_facts)
        self.assertIn("CH2=CHCOOH + C4H9OH", facts_351)
        self.assertIn("丙烯酸丁酯", facts_351)
        self.assertIn("1) 危害来源：", facts_351)
        self.assertIn("2) 工程密闭与自动化水平：", facts_351)
        self.assertIn("3) 接触方式、频次与暴露预测：", facts_351)
        self.assertNotIn("其他粉尘a", facts_351)

        facts_511 = "\n".join(card_map["5.1.1"].engineering_facts)
        self.assertIn("CH2=CHCOOH + C4H9OH", facts_511)
        self.assertIn("1) 危害来源：", facts_511)
        self.assertIn("2) 工程密闭与自动化水平：", facts_511)
        self.assertIn("3) 接触方式、频次与暴露预测：", facts_511)

        # 5) T_ABNORMAL_CONFINED 涵盖开停车氮气吹扫、法兰拆检动火（含不锈钢六价铬）、袋式除尘/活性炭/喷淋塔三项环保换料、超温泄放及 [受限空间]
        abn_rows = tbl_map["T_ABNORMAL_CONFINED"].rows
        abn_blob = " | ".join(" ".join(r) for r in abn_rows)
        for must_abn in ("吹扫置换", "法兰拆检", "六价铬化合物", "滤袋", "废活性炭", "喷淋吸收塔", "[受限空间]", "GB 30871—2022"):
            self.assertIn(must_abn, abn_blob, f"非正常与受限空间表缺失: {must_abn}")

        # 6) 7.1 与 11.2 判定卡同步锁入 GB 30871—2022 受限空间八项硬措施
        for sec_c in ("7.1", "11.2"):
            c_txt = "\n".join(card_map[sec_c].engineering_facts)
            for measure_kw in (
                "GB 30871—2022",
                "盲板",
                "LOTO",
                "先通风、再检测、后作业",
                "19.5%~23.5% VOL",
                "连续动态监测",
                "双人专职监护",
                "SCBA",
                "救生三脚架",
            ):
                self.assertIn(measure_kw, c_txt, f"{sec_c} 判定卡未锁入受限空间硬措施: {measure_kw}")

        # 7) 全文确定性成文 + ReportAuditGate 零违规通过
        draft = self.author.draft_report(g_chem, bundle, use_llm=False)
        self.assertTrue(draft.audit_passed, f"化工扩建全篇门禁违规: {draft.remaining_violations}")

    # =========================================================================
    # 3. 形态二：未见过的锂电池制造（匀浆→涂布烘干→辊压→注液化成，LiPF6水解HF+NMP回收）
    # =========================================================================

    def test_unseen_lithium_battery_industry_zero_overfit(self) -> None:
        g_li = CanonicalProjectGraph(
            project_id="univ_lithium_cell",
            project_title=_tv("年产10GWh动力锂离子电池电芯新建项目"),
            project_nature=ProjectNature.NEW,
            total_investment_wan=_tv(150000.0, unit="万元"),
            ehs_investment_wan=_tv(1800.0, unit="万元"),
            project_headcount_total=_tv(120, unit="人"),
            enterprise=EnterpriseProfile(company_name=_tv("新能源动力电池科技有限公司"), risk_level=_tv("严重")),
            evaluation_units=[
                EvaluationUnit(unit_id="U_ELEC", seq_no=1, name="极片匀浆涂布单元", unit_category="主体生产单元"),
                EvaluationUnit(unit_id="U_ASSY", seq_no=2, name="装配注液与化成单元", unit_category="主体生产单元"),
                EvaluationUnit(unit_id="U_UTIL", seq_no=3, name="NMP回收及动力站单元", unit_category="公用辅助单元"),
            ],
            materials=[
                MaterialItem(material_id="M1", name="正极溶剂（NMP）", composition_pct="N-甲基吡咯烷酮 99.9%", physical_state=PhysicalState.LIQUID, annual_usage=_tv(3500.0, unit="t/a")),
                MaterialItem(material_id="M2", name="人造石墨负极粉", physical_state=PhysicalState.SOLID_POWDER, annual_usage=_tv(8000.0, unit="t/a")),
                MaterialItem(material_id="M3", name="导电炭黑（Super P）", physical_state=PhysicalState.SOLID_POWDER, annual_usage=_tv(320.0, unit="t/a")),
                MaterialItem(material_id="M4", name="锂电电解液（LiPF6/EMC/DMC/EC）", composition_pct="六氟磷酸锂12.5%、碳酸甲乙酯50%、碳酸二甲酯20%、碳酸乙烯酯17.5%", physical_state=PhysicalState.LIQUID, annual_usage=_tv(4200.0, unit="t/a")),
            ],
            equipment=[
                EquipmentAsset(equipment_id="E1", unit_id="U_ELEC", name="双行星真空匀浆罐", quantity_total=6, enclosure_level=EnclosureLevel.FULL_CLOSED_DCS),
                EquipmentAsset(equipment_id="E2", unit_id="U_ELEC", name="双面高速挤压涂布烘干机", operating_temp_c="110~130℃", quantity_total=4, enclosure_level=EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST),
                EquipmentAsset(equipment_id="E3", unit_id="U_ASSY", name="干燥房全自动真空注液机", quantity_total=4, enclosure_level=EnclosureLevel.FULL_CLOSED_DCS),
                EquipmentAsset(equipment_id="E4", unit_id="U_UTIL", name="NMP储罐", quantity_total=4),
                EquipmentAsset(equipment_id="E5", unit_id="U_UTIL", name="分子筛转轮除湿及冷冻机站", quantity_total=3),
            ],
            utilities=[
                PublicUtilityItem(utility_id="UT1", system_type="NMP冷凝回收与沸石转轮净化系统", description="正极涂布烘道高浓NMP废气经多级冷凝回收+转轮吸附达标排放", involved_chemicals_or_fuels=["N-甲基吡咯烷酮"]),
                PublicUtilityItem(utility_id="UT2", system_type="低露点除湿空调及冷冻水系统", description="向注液干燥房提供露点≤-45℃除湿新风及冷冻水"),
            ],
            process_lines=[
                ProcessLine(
                    line_id="L_BAT",
                    unit_id="U_ELEC",
                    name="动力电芯极片涂布至注液化成产线",
                    process_overview="正负极粉体真空上料至双行星匀浆罐分散制浆，经涂布机120℃烘道蒸干回收NMP溶剂，辊压模切后进入干燥房真空注液并高温负压化成。",
                    steps=[
                        ProcessStep(step_id="S1", seq_no=1, name="真空上料与匀浆分散", description="石墨、导电炭黑真空投料与NMP密闭搅拌制浆", equipment_names=["双行星真空匀浆罐"], input_materials=["人造石墨负极粉", "导电炭黑", "NMP"]),
                        ProcessStep(step_id="S2", seq_no=2, name="极片涂布与烘道干燥", description="浆料涂覆集流体并在烘道蒸发回收NMP", reaction_equation_or_mechanism="物理热风对流干燥相变：涂层液态NMP受热汽化并经密闭风管送冷凝塔回收", operating_conditions="110~130℃微负压", equipment_names=["双面高速挤压涂布烘干机"], input_materials=["正极浆料"]),
                        ProcessStep(step_id="S3", seq_no=3, name="干燥房注液与负压化成", description="注入六氟磷酸锂碳酸酯电解液并充放电成膜", reaction_equation_or_mechanism="LiPF6 + H2O → LiF + POF3 + 2HF（痕量水分接触副反应）及负极界面SEI膜电化学还原成膜", operating_conditions="露点≤-45℃常温", equipment_names=["全自动真空注液机"], input_materials=["锂电电解液"], intermediate_or_byproducts=["氟化氢"]),
                    ],
                )
            ],
        )

        hazards = identify_and_profile_hazards(g_li, self.kb)
        hz_names = {h.canonical_name for h in hazards}
        for expected in ("N-甲基吡咯烷酮", "石墨粉尘", "炭黑粉尘", "六氟磷酸锂", "碳酸甲乙酯", "碳酸二甲酯", "碳酸乙烯酯"):
            self.assertIn(expected, hz_names, f"锂电项目漏识核心危害因素: {expected}")
        self.assertTrue(any("氟化氢" in n for n in hz_names), f"锂电项目漏识 LiPF6 水解副产物氟化氢: {hz_names}")

        bundle = self.plugin.evaluate(g_li, self.kb)
        # 新建项目第4章为危害识别：4.1.1~4.1.4 -> 表4.1-1 ~ 表4.1-4
        tbl_by_id = {t.table_id: t for t in bundle.tables}
        self.assertEqual(tbl_by_id["T_PUBLIC_UTILITY_HAZARDS"].table_number, "表4.1-2")
        self.assertEqual(tbl_by_id["T_ABNORMAL_CONFINED"].table_number, "表4.1-3")
        self.assertEqual(tbl_by_id["T_CONSTRUCTION_HAZARDS"].table_number, "表4.1-4")

        carriers = detect_confined_space_carriers(g_li)
        self.assertTrue(any("匀浆罐" in c or "NMP储罐" in c for c in carriers))

        draft = self.author.draft_report(g_li, bundle, use_llm=False)
        self.assertTrue(draft.audit_passed, f"锂电新建项目门禁违规: {draft.remaining_violations}")

    # =========================================================================
    # 4. 形态三 & 四：纯机械制造装配车间 + 塑料挤出车间 —— 绝对零虚构受限空间与零化学套话！
    # =========================================================================

    def test_pure_mechanical_and_plastic_extrusion_zero_hallucinated_confined_space_or_reaction(self) -> None:
        # 1) 纯数控机加工与水泵装配车间（无反应釜、无储罐、无地坑池体、无袋式除尘/活性炭/喷淋塔）
        g_mech = CanonicalProjectGraph(
            project_id="univ_pure_mech",
            project_title=_tv("年产5万台精密不锈钢离心泵机械加工及组装项目"),
            project_nature=ProjectNature.NEW,
            total_investment_wan=_tv(4500.0, unit="万元"),
            ehs_investment_wan=_tv(60.0, unit="万元"),
            project_headcount_total=_tv(45, unit="人"),
            enterprise=EnterpriseProfile(company_name=_tv("精密流体机械有限公司"), risk_level=_tv("一般")),
            evaluation_units=[
                EvaluationUnit(unit_id="U1", seq_no=1, name="数控机加工与总装单元", unit_category="主体生产单元"),
                EvaluationUnit(unit_id="U2", seq_no=2, name="公用配电及仓储单元", unit_category="公用辅助单元"),
            ],
            buildings=[
                BuildingFacility(building_id="B1", name="机加工总装厂房", functional_zone="生产区", footprint_area_m2=2400, height_m=8, floors=1, fire_hazard_class="戊类"),
                BuildingFacility(building_id="B2", name="成品仓库", functional_zone="仓储区", footprint_area_m2=600, floors=1, fire_hazard_class="戊类"),
                BuildingFacility(building_id="B3", name="变配电室", functional_zone="公辅区", footprint_area_m2=120, floors=1, fire_hazard_class="丁类"),
            ],
            materials=[
                MaterialItem(material_id="M1", name="304不锈钢泵壳毛坯", physical_state=PhysicalState.SOLID_BULK, annual_usage=_tv(650.0, unit="t/a")),
                MaterialItem(material_id="M2", name="氩弧焊丝", physical_state=PhysicalState.SOLID_BULK, annual_usage=_tv(3.5, unit="t/a")),
            ],
            equipment=[
                EquipmentAsset(equipment_id="E1", unit_id="U1", name="数控车床", quantity_total=12),
                EquipmentAsset(equipment_id="E2", unit_id="U1", name="立式加工中心", quantity_total=8),
                EquipmentAsset(equipment_id="E3", unit_id="U1", name="自动装配流水线", quantity_total=2),
                EquipmentAsset(equipment_id="E4", unit_id="U1", name="整机水压性能测试台", quantity_total=2),
                EquipmentAsset(equipment_id="E5", unit_id="U1", name="配电控制箱", quantity_total=4),
                EquipmentAsset(equipment_id="E6", unit_id="U2", name="静音螺杆空压机", quantity_total=1),
            ],
            process_lines=[
                ProcessLine(
                    line_id="L1",
                    unit_id="U1",
                    name="水泵数控切削与总装测试线",
                    process_overview="不锈钢毛坯经数控车床与立式加工中心精密车铣钻孔，转入自动装配线压装叶轮与电机，最后在整机水压测试台完成密封压力检验包装入库。",
                )
            ],
            workforce_posts=[
                WorkforcePost(post_id="P1", unit_id="U1", department_or_workshop="机加工区", post_name="数控机床操作工", headcount_total=25, shift_name="常白班"),
                WorkforcePost(post_id="P2", unit_id="U1", department_or_workshop="总装区", post_name="装配测试工", headcount_total=20, shift_name="常白班"),
            ],
        )

        # 受限空间载体必须为 []（“配电控制箱”绝不可被误判为受限空间箱体！）
        self.assertEqual(detect_confined_space_carriers(g_mech), [])
        mech_hz = identify_and_profile_hazards(g_mech, self.kb)
        abn_mech_rows = build_abnormal_and_confined_space_rows(g_mech, mech_hz)
        abn_mech_blob = " | ".join(" ".join(r) for r in abn_mech_rows)
        self.assertNotIn("[受限空间]", abn_mech_blob)
        self.assertNotIn("清釜", abn_mech_blob)
        self.assertNotIn("废活性炭", abn_mech_blob)
        self.assertNotIn("喷淋吸收塔", abn_mech_blob)
        self.assertNotIn("滤袋", abn_mech_blob)

        mech_bundle = self.plugin.evaluate(g_mech, self.kb)
        mech_cards = {c.section_code: c for c in mech_bundle.verdict_cards}
        mech_tbls = {t.table_id: t for t in mech_bundle.tables}

        # 物理加工厂绝不硬塞化学反应套话
        facts_251 = "\n".join(mech_cards["2.5.1"].engineering_facts)
        self.assertIn("不涉及化学合成反应", facts_251)
        self.assertNotIn("酯化", facts_251)
        self.assertNotIn("缩聚", facts_251)

        # 无受限空间项目：4.1.3 明确核查不涉及受限空间，6.1(应急)与 10.2(深化建议)绝不硬塞受限空间八项措施，警示牌不写受限空间人孔
        self.assertIn("不涉及反应釜、储罐", "\n".join(mech_cards["4.1.3"].engineering_facts))
        self.assertNotIn("救生三脚架", "\n".join(mech_cards["6.1"].engineering_facts))
        self.assertNotIn("救生三脚架", "\n".join(mech_cards["10.2"].engineering_facts))
        signs_blob = " | ".join(" ".join(r) for r in mech_tbls["T_WARNING_SIGNS"].rows)
        self.assertNotIn("受限空间人孔", signs_blob)

        mech_draft = self.author.draft_report(g_mech, mech_bundle, use_llm=False)
        self.assertTrue(mech_draft.audit_passed, f"纯机械项目门禁违规: {mech_draft.remaining_violations}")

        # 2) 真实塑料挤出标杆项目（dingpei_automation）：含“恒温恒湿试验箱”但无釜罐池体 -> 零受限空间！
        dp = self._load_real_graph("dingpei_automation")
        self.assertEqual(detect_confined_space_carriers(dp), [])
        dp_bundle = self.plugin.evaluate(dp, self.kb)
        dp_abn = next(t for t in dp_bundle.tables if t.table_id == "T_ABNORMAL_CONFINED")
        dp_abn_blob = " | ".join(" ".join(r) for r in dp_abn.rows)
        self.assertNotIn("[受限空间]", dp_abn_blob)
        dp_251 = "\n".join(next(c for c in dp_bundle.verdict_cards if c.section_code == "2.5.1").engineering_facts)
        self.assertIn("不发生主化学合成反应", dp_251)

    # =========================================================================
    # 5. 四套真实标杆全链路零角标、表号连续闭合及源码零企业名过拟合护栏
    # =========================================================================

    def test_four_benchmarks_zero_footnote_leak_and_source_ast_generality_guard(self) -> None:
        for pid in ("changxing_resin", "xintai_fluoride", "dingpei_automation", "bostik_adhesive"):
            g = self._load_real_graph(pid)
            bundle = self.plugin.evaluate(g, self.kb)

            # 全套表格与判定卡不得残留任何 `其他粉尘a` 角标
            for tb in bundle.tables:
                for row in tb.rows:
                    for cell in row:
                        self.assertNotIn("其他粉尘a", cell, f"{pid} {tb.table_id} 残留角标: {cell}")
            for card in bundle.verdict_cards:
                for f in card.engineering_facts:
                    self.assertNotIn("其他粉尘a", f, f"{pid} {card.section_code} 判定卡残留角标: {f}")

            # 校验新增三张表均已挂载且表号连续无断档
            tids = {t.table_id for t in bundle.tables}
            self.assertTrue(
                {"T_PUBLIC_UTILITY_HAZARDS", "T_ABNORMAL_CONFINED", "T_CONSTRUCTION_HAZARDS"}.issubset(tids),
                f"{pid} 缺失新增专节表",
            )

            draft = self.author.draft_report(g, bundle, use_llm=False)
            gate = ReportAuditGate(bundle, self.kb)
            self.assertTrue(draft.audit_passed, f"{pid} 存在门禁违规: {draft.remaining_violations}")
            for sec in draft.sections:
                if sec.paragraphs:
                    self.assertEqual(gate.audit_section_prose(sec.section_code, "\n".join(sec.paragraphs)), [])

        # AST 字符串字面量静态审计：4 个核心模块运行时字符串中零特定企业名硬编码、零禁用符号、零 `其他粉尘a`
        root = pathlib.Path(__file__).resolve().parents[1]
        company_tokens = ("示例化工A", "示例材料B", "示例制造C", "示例胶粘剂D", "示例新能源E", "示例企业H")
        forbidden_tokens = ("『", "』", "［高毒］", "H_eff", "N_calc", "其他粉尘a", "本节已挂载")
        for rel in (
            "src/ehs_eval/plugins/ohs_pre_eval/analyzers.py",
            "src/ehs_eval/plugins/ohs_pre_eval/engineering_calculators.py",
            "src/ehs_eval/plugins/ohs_pre_eval/hazard_inference.py",
            "src/ehs_eval/plugins/ohs_pre_eval/plugin.py",
        ):
            src = (root / rel).read_text(encoding="utf-8")
            for ft in forbidden_tokens:
                self.assertNotIn(ft, src, f"{rel} 源码含禁用词条: {ft}")
            tree = ast.parse(src, filename=rel)
            # 收集模块/类/函数 docstring 节点 ID 以便排除纯注释文档说明，严格检查所有业务代码字符串常量
            docstring_ids: set[int] = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    if (
                        node.body
                        and isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Constant)
                        and isinstance(node.body[0].value.value, str)
                    ):
                        docstring_ids.add(id(node.body[0].value))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstring_ids:
                    for comp_kw in company_tokens:
                        self.assertNotIn(
                            comp_kw,
                            node.value,
                            f"{rel}:{node.lineno} 运行时字符串硬编码了特定企业名 {comp_kw}: {node.value!r}",
                        )


if __name__ == "__main__":
    unittest.main()
