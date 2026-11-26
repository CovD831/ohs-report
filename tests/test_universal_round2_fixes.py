"""Round 2 通用性工程与去AI味修复综合验证集（100% 跨行业通用合成算例 + AST 零硬编码校验）。"""
from __future__ import annotations

import ast
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from docx import Document
from PIL import Image

from ehs_eval.authoring import (
    DraftedReportDocument,
    DraftedSection,
    FactAuditCritic,
    FactAuditIssue,
    ReportAuditGate,
    SectionFactAuditResult,
    apply_deterministic_humanizer,
    build_book_fact_state,
    detect_ai_writing_tells,
    diversify_whole_book_repetitions,
    should_fact_audit_section,
)
from ehs_eval.domain import (
    AssetChangeKind,
    BuildingFacility,
    CanonicalProjectGraph,
    CollectionCategory,
    DatasetRole,
    EmergencyConfig,
    EntityScopeRole,
    EnterpriseProfile,
    EquipmentAsset,
    FactStatus,
    MaterialItem,
    MonitoringDataset,
    MonitoringRecord,
    PhysicalState,
    ProcessLine,
    ProcessStep,
    ProjectNature,
    ProtectionFacility,
    PublicUtilityItem,
    SourceRef,
    TracedValue,
    WorkShift,
)
from ehs_eval.export.diagram_renderer import render_wind_rose_png
from ehs_eval.export.docx_renderer import ProfessionalDocxRenderer, _normalize_official_text
from ehs_eval.ingestion.raw_pack_ingestor import bind_graph_topology_and_scope
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.llm import LLMConfig, LLMResponse
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin
from ehs_eval.plugins.ohs_pre_eval.analyzers import derive_critical_control_points, identify_and_profile_hazards
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import (
    build_gas_detector_schedule_rows,
    build_ventilation_quant_rows,
    detect_confined_space_carriers,
)
from ehs_eval.plugins.ohs_pre_eval.hazard_inference import extract_material_hazard_candidates
from ehs_eval.plugins.protocol import EngineeringVerdictCard, SectionDefinition, VerdictConclusion


def _tv(val, unit=None):
    return TracedValue(
        value=val,
        unit=unit,
        status=FactStatus.VERIFIED,
        sources=[SourceRef(doc_id="SYN", doc_name="通用合成本底.pdf", category=CollectionCategory.C02_FEASIBILITY_OVERVIEW)],
    )


class _MockAuditorLLMClient:
    def __init__(self, result: SectionFactAuditResult) -> None:
        self._result = result
        self.calls: int = 0

    def complete_text(self, prompt: str, **kwargs) -> LLMResponse:  # pragma: no cover
        return LLMResponse(content="", model="mock-auditor")

    def complete_structured(self, prompt: str, response_model, **kwargs):
        self.calls += 1
        return self._result


class TestUniversalRound2Fixes(unittest.TestCase):
    def test_topology_binding_and_lab_reagent_isolation(self) -> None:
        graph = CanonicalProjectGraph(
            project_id="syn_topo",
            project_title=_tv("通用精细合成改扩建项目"),
            project_nature=ProjectNature.TECH_UPGRADE,
            enterprise=EnterpriseProfile(
                company_name=_tv("通用合成测试企业"),
                plant_location=_tv("某示范工业园环一路1号"),
                risk_level=_tv("严重"),
            ),
            buildings=[
                BuildingFacility(building_id="B01", name="甲类车间一", functional_zone="生产区"),
                BuildingFacility(building_id="B02", name="乙类仓库二", functional_zone="仓储区"),
                BuildingFacility(building_id="B03", name="综合研发质检楼", functional_zone="公辅研发区"),
            ],
            materials=[
                MaterialItem(
                    material_id="M01",
                    name="丙酮",
                    physical_state=PhysicalState.LIQUID,
                    annual_usage=_tv(80.0, "t/a"),
                    storage_location="仅质检化验室通风橱内试剂瓶用量约500mL",
                ),
                MaterialItem(
                    material_id="M02",
                    name="二氯甲烷",
                    physical_state=PhysicalState.LIQUID,
                    annual_usage=_tv(45.0, "t/a"),
                    storage_location="甲类车间一暂存并进反应釜",
                ),
                MaterialItem(
                    material_id="M03",
                    name="二氧化硅（白炭黑气相法）",
                    physical_state=PhysicalState.SOLID_POWDER,
                    annual_usage=_tv(12.0, "t/a"),
                ),
            ],
            equipment=[
                EquipmentAsset(
                    equipment_id="E01",
                    name="1#搪瓷反应釜",
                    specification="3000L",
                    change_kind=AssetChangeKind.NEWLY_BUILT,
                ),
                EquipmentAsset(
                    equipment_id="E02",
                    name="实验室缓冲罐（容积50L，内径300mm）",
                    specification="50L、内径300mm",
                    change_kind=AssetChangeKind.NEWLY_BUILT,
                ),
            ],
            protection_facilities=[
                ProtectionFacility(
                    facility_id="PF01",
                    category="事故通风",
                    name="防爆边墙风机",
                    served_locations_or_equipment="乙类仓库二防爆通风",
                    technical_params="9300m³/h×2",
                ),
                ProtectionFacility(
                    facility_id="PF02",
                    category="排气净化",
                    name="反应尾气深冷+碱洗(DA003)",
                    served_locations_or_equipment="甲类车间一",
                    exhaust_stack_id="DA003",
                ),
                ProtectionFacility(
                    facility_id="PF03",
                    category="降噪设施",
                    name="空压机隔声罩及减振基础",
                    served_locations_or_equipment="公用工程站",
                ),
            ],
            utilities=[
                PublicUtilityItem(
                    utility_id="U01",
                    system_type="依托现有",
                    description="依托现有循环冷却水站及变配电室供水供电",
                    change_kind=AssetChangeKind.RELIED_EXISTING,
                ),
                PublicUtilityItem(
                    utility_id="U02",
                    system_type="管道天然气",
                    description="导热油炉使用园区管道天然气供热，不涉及煤气发生炉",
                    change_kind=AssetChangeKind.RELIED_EXISTING,
                ),
            ],
            process_lines=[
                ProcessLine(
                    line_id="L01",
                    name="合成工段",
                    process_overview="升降机运桶后人工开盖秤量投料，真空抽负压脱水（产生反应缩合水并冷凝回用），氮气破真空出料，洗釜废气接入DA003。",
                    steps=[
                        ProcessStep(
                            step_id="S1",
                            seq_no=1,
                            name="合成与清洗",
                            description="人工开盖电子秤投料；抽真空反应产生缩合水；洗釜废气经DA003排放。",
                        )
                    ],
                )
            ],
            work_shifts=[WorkShift(shift_id="WS1", name="白班", shifts_per_day=1, hours_per_shift=8.0)],
        )

        bound = bind_graph_topology_and_scope(graph)
        pf_wh = next(p for p in bound.protection_facilities if p.facility_id == "PF01")
        self.assertEqual(pf_wh.building_id, "B02")
        self.assertEqual(bound.process_lines[0].steps[0].exhaust_stack_id, "DA003")
        self.assertTrue(bound.process_lines[0].steps[0].pressure_regime)
        self.assertTrue(bound.process_lines[0].steps[0].feeding_mode)
        m01 = next(m for m in bound.materials if m.material_id == "M01")
        self.assertTrue(m01.is_lab_reagent_only)
        self.assertEqual(pf_wh.scope_role, EntityScopeRole.IN_PROJECT_SCOPE)

        with StandardsRepository() as kb:
            cands = extract_material_hazard_candidates(bound.materials[2], kb)
            self.assertTrue(all("石英" not in c[0] for c in cands))
            ester_cands = extract_material_hazard_candidates(
                MaterialItem(material_id="MX", name="阻燃剂(含三氯氧磷基团合成磷酸酯)"), kb
            )
            self.assertFalse(any("三氯氧磷" in c[0] for c in ester_cands))
            hazards = identify_and_profile_hazards(bound, kb)
            h_names = [h.canonical_name for h in hazards]
            self.assertNotIn("反应缩合水", h_names)
            self.assertFalse(any("矽尘" in n for n in h_names))
            det_rows = build_gas_detector_schedule_rows(bound, hazards, kb)
            # 仅质检试剂用丙酮不应对主车间强制配置固定式丙酮报警仪
            self.assertFalse(any("丙酮" in r[2] and "固定式" in r[7] for r in det_rows))
            vent_rows = build_ventilation_quant_rows(bound, hazards)
            # 纯降噪/隔声罩设施不混入通风换气表
            self.assertFalse(any("空压机隔声罩" in r[1] for r in vent_rows))
            ccps = derive_critical_control_points(bound, hazards, [])
            self.assertFalse(any("丙酮" in c.factor_name for c in ccps))

        carriers = detect_confined_space_carriers(bound)
        self.assertTrue(any("反应釜" in c for c in carriers))
        self.assertFalse(any("实验室缓冲罐" in c for c in carriers))

    def test_toxicology_alarm_setpoint_and_thermodynamics(self) -> None:
        graph = CanonicalProjectGraph(
            project_id="syn_tox",
            project_title=_tv("热熔聚氨酯合成及丙烯酸树脂试验线"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(
                company_name=_tv("通用材料科研企业"),
                plant_location=_tv("某市高新区创新路9号"),
                risk_level=_tv("严重"),
            ),
            materials=[
                MaterialItem(
                    material_id="M1",
                    name="二苯基甲烷二异氰酸酯(MDI)",
                    physical_state=PhysicalState.SOLID_BULK,
                    annual_usage=_tv(30.0, "t/a"),
                ),
                MaterialItem(
                    material_id="M2",
                    name="苯乙烯",
                    physical_state=PhysicalState.LIQUID,
                    annual_usage=_tv(50.0, "t/a"),
                ),
                MaterialItem(
                    material_id="M3",
                    name="甲基丙烯酸甲酯",
                    physical_state=PhysicalState.LIQUID,
                    annual_usage=_tv(20.0, "t/a"),
                ),
                MaterialItem(
                    material_id="M4",
                    name="氟化氢",
                    physical_state=PhysicalState.GAS,
                    annual_usage=_tv(5.0, "t/a"),
                ),
            ],
            emergency_configs=[
                EmergencyConfig(
                    config_id="EC_DET",
                    category="气体检测报警",
                    item_name="固定式氟化氢有毒气体报警仪",
                    location="反应区",
                    specification_or_medium="氟化氢固定式报警仪（设定一级报警 5 ppm）",
                    quantity=1,
                )
            ],
            process_lines=[
                ProcessLine(
                    line_id="L1",
                    name="热熔聚合线",
                    process_overview="MDI 在 120℃ 热熔后与苯乙烯、甲基丙烯酸甲酯共聚反应。",
                    steps=[
                        ProcessStep(
                            step_id="S1",
                            seq_no=1,
                            name="热熔聚合",
                            description="MDI 在 120℃ 热熔后与苯乙烯、甲基丙烯酸甲酯共聚反应",
                            operating_conditions="120℃，0.1MPa",
                            input_materials=["二苯基甲烷二异氰酸酯(MDI)", "苯乙烯", "甲基丙烯酸甲酯"],
                        )
                    ],
                )
            ],
        )
        with StandardsRepository() as kb:
            plugin = OHSPreEvalPlugin()
            bundle = plugin.evaluate(graph, kb)
            t_gas = next(t for t in bundle.tables if t.table_id == "T_GAS_DETECTORS")
            hf_rows = [r for r in t_gas.rows if "氟化氢" in r[2]]
            self.assertTrue(hf_rows, f"应识别氟化氢气体探测行: {t_gas.rows}")
            self.assertTrue(any("不符合" in r[-1] for r in hf_rows), f"HF 5ppm 超限设定值必须判不符合: {hf_rows}")

            haz_tox = identify_and_profile_hazards(graph, kb)
            sty_hz = next(h for h in haz_tox if h.canonical_name == "苯乙烯")
            self.assertIn("2A", sty_hz.iarc_group or "", f"苯乙烯应标注 IARC 2A: {sty_hz}")

            t_risk = next(t for t in bundle.tables if t.table_id == "T_GBZT298_RISK")
            mma_rows = [r for r in t_risk.rows if "甲基丙烯酸甲酯" in " ".join(r)]
            self.assertTrue(mma_rows and not any("腐蚀性酸雾" in col for col in mma_rows[0]), f"MMA 不得误匹配甲基丙烯酸腐蚀性酸雾: {mma_rows}")

    def test_publication_sanitization_agency_env_and_honest_wind_rose(self) -> None:
        raw = "按GBZ/T 298 §5.2 F.3.2 COSHH控制分级 RF=0.8 EI1=3 CS2 ⌈5/2⌉ ΔLeff=17.4 SDS注：低挥发 原设：2套 已落位 并拟靶向治理。；"
        norm = _normalize_official_text(raw)
        for bad in ("§", "F.3.2", "COSHH", "RF=", "EI1=", "CS2", "⌈", "⌉", "ΔLeff", "SDS注", "原设：", "。；"):
            self.assertNotIn(bad, norm)
        hum = apply_deterministic_humanizer("6.1.1", raw + " 现场调查锁定3种危害，真空阀门联锁保护保持开启。")
        for bad in ("§", "F.3.2", "COSHH", "RF=", "落位", "靶向", "。；", "调查锁定"):
            self.assertNotIn(bad, hum)
        self.assertIn("联锁保护", hum)
        lk_tells = detect_ai_writing_tells("10.1", "据逐项校核，锁定氟化氢与联锁风机。")
        self.assertTrue(any(t.pattern_id == "P12_LOCKED_JARGON_LEAK" for t in lk_tells))

        png_nofreq = render_wind_rose_png("SSE", "NNW", "某工业园示范路", fig_label="图3.1-1")
        with Image.open(BytesIO(png_nofreq)) as im:
            self.assertGreater(im.width, 1000)

        graph = CanonicalProjectGraph(
            project_id="syn_doc",
            project_title=_tv("通用机械装配项目"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(
                company_name=_tv("通用装配有限公司"),
                plant_location=_tv("某市高新路66号"),
                risk_level=_tv("一般"),
            ),
        )
        with StandardsRepository() as kb:
            bundle = OHSPreEvalPlugin().evaluate(graph, kb)
            draft = DraftedReportDocument(
                project_id="syn_doc",
                project_title="通用机械装配项目",
                company_name="通用装配有限公司",
                report_kind=bundle.report_kind.value,
                guide_standard=bundle.guide_standard,
                sections=[
                    DraftedSection(
                        section_code=s.section_code,
                        title=s.title,
                        level=s.level,
                        authoring_mode=s.authoring_mode,
                        paragraphs=[] if s.authoring_mode == "container_only" else ["本节依据工程资料编制（表3.1-1）。"],
                    )
                    for s in bundle.sections
                ],
            )
            with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"EHS_AGENCY_NAME": "测试第三方职卫机构有限公司"}):
                files = ProfessionalDocxRenderer().render_all(draft, graph, bundle, Path(td))
                doc = Document(str(files["report_docx"]))
                front = "\n".join(p.text for p in doc.paragraphs[:45])
                self.assertIn("测试第三方职卫机构有限公司", front)
                self.assertNotIn("职业卫生技术服务评价机构", front)

    def test_auditor_from_env_and_fact_critic_accept_and_rollback(self) -> None:
        with patch.dict(os.environ, {"EHS_AUDITOR_MODEL": ""}, clear=False):
            self.assertIsNone(LLMConfig.auditor_from_env())
        with patch.dict(
            os.environ,
            {
                "EHS_LLM_BASE_URL": "https://example.invalid/v1",
                "EHS_LLM_API_KEY": "k-main",
                "EHS_AUDITOR_MODEL": "auditor-x",
            },
            clear=False,
        ):
            cfg = LLMConfig.auditor_from_env()
            self.assertIsNotNone(cfg)
            assert cfg is not None
            self.assertEqual(cfg.model, "auditor-x")
            self.assertEqual(cfg.api_key, "k-main")

        self.assertTrue(should_fact_audit_section("6.1.1"))
        self.assertFalse(should_fact_audit_section("1.3.1"))

        sec = SectionDefinition(section_code="3.5", title="工艺流程", level=2)
        graph = CanonicalProjectGraph(
            project_id="syn_fc",
            project_title=_tv("通用合成项目"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(company_name=_tv("通用企业"), plant_location=_tv("某园区")),
            work_shifts=[WorkShift(shift_id="W1", name="单班常白班", shifts_per_day=1, hours_per_shift=8.0)],
        )
        with StandardsRepository() as kb:
            bundle = OHSPreEvalPlugin().evaluate(graph, kb)
            fstate = build_book_fact_state(graph, bundle)

        orig = ["1#反应釜拟设置局部排风系统（见表3.5-1），车间实行三班倒连续生产，依据GBZ 1—2010布置防护设施。"]
        good_mock = _MockAuditorLLMClient(
            SectionFactAuditResult(
                passed=False,
                issues=[
                    FactAuditIssue(
                        issue_type="SHIFT_PROCESS",
                        severity="error",
                        quoted_span="三班倒连续生产",
                        ground_truth="单班常白班",
                        fix_instruction="改为单班常白班",
                    )
                ],
                revised_paragraphs=[
                    "1#反应釜拟设置局部排风系统（见表3.5-1），车间实行单班常白班生产，依据GBZ 1—2010布置防护设施。"
                ],
            )
        )
        sample_card = EngineeringVerdictCard(
            card_id="C_3_5",
            section_code="3.5",
            topic="工艺流程",
            conclusion=VerdictConclusion.EXPECTED_COMPLIANT,
            engineering_facts=["车间实行单班常白班生产"],
            locked_numbers={"班制": "1班/d"},
        )
        revised, issues, accepted = FactAuditCritic(good_mock).audit_and_revise_section(sec, orig, fstate, sample_card, [])
        self.assertTrue(accepted)
        self.assertIn("单班常白班", revised[0])
        self.assertEqual(len(issues), 1)

        bad_mock = _MockAuditorLLMClient(
            SectionFactAuditResult(
                passed=False,
                issues=[
                    FactAuditIssue(
                        issue_type="UNGROUNDED_CLAIM",
                        severity="error",
                        quoted_span="拟设置局部排风系统",
                        ground_truth="已实测",
                        fix_instruction="篡改表号与确定度",
                    )
                ],
                revised_paragraphs=[
                    "1#反应釜已实测达标局部排风系统（见表9.9-9），车间实行单班常白班生产，依据GBZ 1—2010布置防护设施。"
                ],
            )
        )
        kept, _, bad_accepted = FactAuditCritic(bad_mock).audit_and_revise_section(sec, orig, fstate, None, [])
        self.assertFalse(bad_accepted)
        self.assertEqual(kept, orig)

    def test_ast_zero_enterprise_hardcoding_in_round2_modules(self) -> None:
        forbidden = ("示例胶粘剂D", "示例化工A", "示例材料B", "示例制造C", "创晋", "星科", "示例企业G", "示例企业H", "示例新能源E", "示例企业F")
        src_root = Path("/Users/abab/Desktop/ohs-report/src/ehs_eval")
        target_files = [
            src_root / "authoring/quality_gates.py",
            src_root / "authoring/fact_critic.py",
            src_root / "authoring/humanizer.py",
            src_root / "authoring/segmented_writer.py",
            src_root / "ingestion/raw_pack_ingestor.py",
            src_root / "ingestion/reverse_cleaner.py",
            src_root / "plugins/ohs_pre_eval/hazard_inference.py",
            src_root / "plugins/ohs_pre_eval/analyzers.py",
            src_root / "plugins/ohs_pre_eval/risk_models.py",
            src_root / "plugins/ohs_pre_eval/engineering_calculators.py",
            src_root / "plugins/ohs_pre_eval/plugin.py",
            src_root / "export/docx_renderer.py",
            src_root / "export/diagram_renderer.py",
            src_root / "llm/client.py",
        ]
        for py in target_files:
            tree = ast.parse(py.read_text(encoding="utf-8"))
            docstring_nodes: set[int] = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    body = getattr(node, "body", None)
                    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                        docstring_nodes.add(id(body[0].value))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstring_nodes:
                    for kw in forbidden:
                        self.assertNotIn(kw, node.value, f"{py} 存在企业/园区硬编码字面量: {kw}")

    def test_gate_g11_topology_and_chk_defects_enforcement(self) -> None:
        from ehs_eval.plugins.protocol import ReportTableData
        graph = CanonicalProjectGraph(
            project_id="syn_g11",
            project_title=_tv("通用化工合成项目"),
            project_nature=ProjectNature.TECH_UPGRADE,
            enterprise=EnterpriseProfile(company_name=_tv("通用企业"), plant_location=_tv("某工业区1号"), risk_level=_tv("严重")),
            buildings=[
                BuildingFacility(building_id="B01", name="主厂房", functional_zone="生产区"),
                BuildingFacility(building_id="B02", name="仓库二", functional_zone="仓储区"),
            ],
            protection_facilities=[
                ProtectionFacility(
                    facility_id="PF01",
                    building_id="B02",
                    category="事故通风",
                    name="防爆边墙风机",
                    served_locations_or_equipment="仓库二",
                )
            ],
        )
        with StandardsRepository() as kb:
            bundle = OHSPreEvalPlugin().evaluate(graph, kb)
            chk_tb = next((t for t in bundle.tables if t.table_id.startswith("T_CHK_")), None)
            self.assertIsNotNone(chk_tb)
            assert chk_tb is not None
            chk_tb.rows.append(["99", "最小频率风向布置核查", "GBZ 1", "位于下风侧", "不符合"])
            fstate = build_book_fact_state(graph, bundle)
            gate = ReportAuditGate(bundle, kb, fact_state=fstate)
            vios_fan = gate.audit_section_prose("6.2", "主厂房采用防爆边墙风机全面通风（见表6.1-2）。")
            self.assertTrue(any(v.rule_id == "G-11_FOREIGN_ENTITY_OR_CONTRADICTION" for v in vios_fan))
            vios_concl = gate.audit_section_prose("12.1", "本项目生产区卫生防护均满足规定。")
            self.assertTrue(any(v.rule_id == "G-11_FOREIGN_ENTITY_OR_CONTRADICTION" for v in vios_concl))
            healed_concl, _ = gate.auto_heal_prose("12.1", ["本项目生产区卫生防护均满足规定。"], vios_concl)
            self.assertIn("不符合", "\n".join(healed_concl))

    def test_hazard_distribution_full_closure_and_repetition_diversifier(self) -> None:
        from ehs_eval.domain import WorkforcePost

        mats = [
            MaterialItem(material_id=f"M{i}", name=nm, physical_state=PhysicalState.LIQUID, annual_usage=_tv(120.0, "t/a"))
            for i, nm in enumerate(
                ("甲苯", "二甲苯", "乙苯", "乙酸乙酯", "乙酸丁酯", "丙酮", "丁酮", "异丙醇", "苯酚", "苯乙烯"),
                1,
            )
        ]
        graph = CanonicalProjectGraph(
            project_id="syn_wb01",
            project_title=_tv("多溶剂合成化工项目"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(company_name=_tv("通用合成企业"), plant_location=_tv("某园一路"), risk_level=_tv("严重")),
            materials=mats,
            workforce_posts=[
                WorkforcePost(
                    post_id="P1",
                    unit_id="U01",
                    post_name="门卫值班",
                    department_or_workshop="厂前区",
                    headcount_total=2,
                    operation_mode="日常值守",
                ),
            ],
        )
        with StandardsRepository() as kb:
            bundle = OHSPreEvalPlugin().evaluate(graph, kb)
            t_dist = next(t for t in bundle.tables if t.table_id == "T_HAZARD_DISTRIBUTION")
            dist_blob = " ".join(" ".join(r) for r in t_dist.rows)
            for nm in ("甲苯", "二甲苯", "乙苯", "乙酸乙酯", "乙酸丁酯", "丙酮", "异丙醇", "苯酚", "苯乙烯"):
                self.assertIn(nm, dist_blob, f"重点危害因素 {nm} 必须闭环落入 T_HAZARD_DISTRIBUTION")

        # 测试全书复读轮换（保留《表题》及数字/表号，压低 校核 / 预期符合 / 待下阶段...专篇...细化明确 / 重复段首）
        secs = [
            DraftedSection(
                section_code=f"3.{i}",
                title=f"分析分节{i}",
                level=2,
                authoring_mode="llm_guided",
                paragraphs=[
                    f"同一主厂房甲乙丙丁共用长开场白内容完全一致，经逐项校核后风量8500 m³/h（见表3.{i}-1）预期符合《规范校核》。相关参数待下阶段职业病防护设施设计专篇细化明确。",
                    "再次校核风机风压120Pa并确认预期符合，另部分指标待下阶段防护设施设计专篇细化明确。",
                ],
            )
            for i in range(1, 8)
        ]
        diversify_whole_book_repetitions(secs)
        joined = "\n".join(p for s in secs for p in s.paragraphs)
        self.assertLessEqual(joined.replace("《规范校核》", "").count("校核"), 8)
        self.assertLessEqual(joined.count("预期符合"), 8)
        self.assertLessEqual(joined.count("细化明确"), 4)
        self.assertIn("《规范校核》", joined)
        self.assertIn("8500 m³/h", joined)
        self.assertIn("围绕分析分节3", secs[2].paragraphs[0])

    def test_diagram_gas_filter_and_solid_waste_rto_isolation(self) -> None:
        from ehs_eval.config import WORKSPACE_DIR
        from ehs_eval.export.diagram_renderer import (
            _build_orthogonal_controls,
            _inspect_real_plant_features,
            _select_fixed_gas_detector_note,
            render_process_hazard_flowchart_png,
        )

        # 1) _select_fixed_gas_detector_note 严禁拾取火灾显示盘/感温火灾探测器
        graph = CanonicalProjectGraph(
            project_id="syn_gas",
            project_title=_tv("通用树脂项目"),
            project_nature=ProjectNature.NEW,
            enterprise=EnterpriseProfile(company_name=_tv("通用企业"), plant_location=_tv("某路1号")),
            emergency_configs=[
                EmergencyConfig(config_id="E1", category="消防报警", item_name="火灾显示盘", location="主厂房", quantity=1),
                EmergencyConfig(config_id="E2", category="气体监测", item_name="有毒气体报警仪", specification_or_medium="声光报警联锁排风", location="主厂房", quantity=2),
            ],
            utilities=[
                PublicUtilityItem(
                    utility_id="U1",
                    system_type="固废及危废暂存设施",
                    description="危险废物暂存后委托资质单位焚烧处置（非本厂RTO废气焚烧炉）",
                )
            ],
        )
        note = _select_fixed_gas_detector_note(graph)
        self.assertIsNotNone(note)
        assert note is not None
        self.assertNotIn("火灾", note)
        self.assertIn("声光报警", note)

        feats = _inspect_real_plant_features(graph, [("主厂房", "生产区", "甲类")])
        self.assertFalse(bool(feats["has_rto"]), "固废委外焚烧严禁触发 has_rto")

        # 2) 示例胶粘剂D产线分步排气筒隔离与零虚构 RTO 验证
        b_path = WORKSPACE_DIR / "projects" / "bostik_adhesive.graph.json"
        if b_path.exists():
            bg = CanonicalProjectGraph.model_validate_json(b_path.read_text(encoding="utf-8"))
            pl = bg.process_lines[0]
            ctrl_feed = _build_orthogonal_controls(
                ["其他粉尘", "甲醇"], "投料", pl.name, facility_context="集气罩+布袋除尘装置（DA001）", step_stack_id="DA001"
            )
            self.assertNotIn("RTO", ctrl_feed)
            self.assertIn("DA001", ctrl_feed)
            b_png = render_process_hazard_flowchart_png(
                pl, ["其他粉尘", "二苯基甲烷二异氰酸酯", "甲基丙烯酸甲酯", "甲醇", "N-甲基吡咯烷酮", "高温", "噪声"],
                protection_facilities=bg.protection_facilities,
                utilities=bg.utilities,
            )
            with Image.open(BytesIO(b_png)) as im:
                self.assertGreaterEqual(im.height, 860)


if __name__ == "__main__":
    unittest.main()
