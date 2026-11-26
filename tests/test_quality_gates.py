"""四层确定性全链路内审门禁 (L1 表格 / L2 全书一致与复读 / L3 证据接地 / L4 成品 DOCX) 单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from docx import Document

from ehs_eval.authoring import (
    ClaimGroundingGate,
    DraftedReportDocument,
    DraftedSection,
    RenderedArtifactGate,
    TableAuditGate,
    WholeBookConsistencyGate,
)
from ehs_eval.domain import (
    AssetChangeKind,
    BuildingFacility,
    CanonicalProjectGraph,
    CollectionCategory,
    DatasetRole,
    EnterpriseProfile,
    EquipmentAsset,
    FactStatus,
    HealthExamFactorGroup,
    HealthExamSummary,
    MonitoringDataset,
    MonitoringRecord,
    ProcessLine,
    ProcessStep,
    ProjectNature,
    ProtectionFacility,
    SourceRef,
    TracedValue,
    WorkShift,
)
from ehs_eval.plugins.protocol import (
    ReportEvaluationBundle,
    ReportKind,
    ReportTableData,
    SectionDefinition,
)


def _tv(val, unit=None):
    return TracedValue(
        value=val,
        unit=unit,
        status=FactStatus.VERIFIED,
        sources=[SourceRef(doc_id="TEST", doc_name="测试.pdf", category=CollectionCategory.C02_FEASIBILITY_OVERVIEW)],
    )


def _make_sample_graph() -> CanonicalProjectGraph:
    return CanonicalProjectGraph(
        project_id="test_gates",
        project_title=_tv("通用合成材料技改项目"),
        project_nature=ProjectNature.TECH_UPGRADE,
        enterprise=EnterpriseProfile(
            company_name=_tv("通用测试化工有限公司"),
            plant_location=_tv("某市工业园区示范路88号"),
            risk_level=_tv("严重"),
        ),
        buildings=[
            BuildingFacility(building_id="B01", name="主厂房", functional_zone="生产区"),
            BuildingFacility(building_id="B02", name="仓库二", functional_zone="仓储罐区"),
        ],
        equipment=[
            EquipmentAsset(
                equipment_id="E01",
                name="1#反应釜",
                change_kind=AssetChangeKind.NEWLY_BUILT,
            ),
            EquipmentAsset(
                equipment_id="E02",
                name="装车鹤管",
                change_kind=AssetChangeKind.NEWLY_BUILT,
            ),
        ],
        protection_facilities=[
            ProtectionFacility(
                facility_id="PF01",
                building_id="B02",
                category="事故通风",
                name="防爆边墙风机",
                served_locations_or_equipment="仓库二",
                technical_params="9300m³/h×4",
            ),
            ProtectionFacility(
                facility_id="PF02",
                exhaust_stack_id="DA011",
                category="防毒通风",
                name="清洗废气一级冷凝+二级活性炭(DA011)",
                served_locations_or_equipment="设备清洗",
                technical_params="6000m³/h",
            ),
        ],
        process_lines=[
            ProcessLine(
                line_id="L1",
                name="合成与清洗",
                process_overview="升降车将200L铁桶运上平台，人工开盖电子秤称量投料；抽真空反应后氮气破真空出料。",
                steps=[
                    ProcessStep(
                        step_id="S1",
                        seq_no=1,
                        name="人工投料",
                        description="人工开盖电子秤称量投料",
                        feeding_mode="人工开盖电子秤称量",
                    )
                ],
            )
        ],
        work_shifts=[WorkShift(shift_id="WS1", name="常白班", shifts_per_day=1, hours_per_shift=8.0)],
        monitoring_datasets=[
            MonitoringDataset(
                dataset_id="MD1",
                role=DatasetRole.ANALOGOUS_PROJECT,
                title="类比检测",
                records=[
                    MonitoringRecord(
                        record_id="R1",
                        workshop_or_area="稀释区",
                        post_name="操作工",
                        factor_name_raw="苯乙烯",
                        factor_name_canonical="苯乙烯",
                        raw_result_text="<1.7",
                        numeric_max=1.7,
                        is_below_lod=True,
                        unit="mg/m³",
                    ),
                    MonitoringRecord(
                        record_id="R2",
                        workshop_or_area="搅拌区",
                        post_name="操作工",
                        factor_name_raw="噪声",
                        factor_name_canonical="噪声",
                        metric_type="LEX,8h",
                        raw_result_text="75.1",
                        numeric_max=75.1,
                        unit="dB(A)",
                    ),
                ],
            )
        ],
        health_exams=[
            HealthExamSummary(
                exam_id="HE1",
                total_examined=50,
                groups=[HealthExamFactorGroup(exam_category="在岗期间", target_factors="苯乙烯、粉尘", examined_count=50)],
            )
        ],
    )


class TestQualityGates(unittest.TestCase):
    def test_l1_table_audit_catches_truncation_noise_misalignment_and_symbols(self) -> None:
        graph = _make_sample_graph()
        bundle = ReportEvaluationBundle(
            report_kind=ReportKind.OHS_PRE_EVAL,
            guide_standard="GBZ/T 196—2025",
            sections=[SectionDefinition(section_code="3.1", title="工程概况", level=2)],
            tables=[
                ReportTableData(
                    table_id="T_ANALOG_WORKDAY",
                    section_code="4.2",
                    table_number="表4.2-1",
                    title="测试表",
                    headers=[["序号", "车间/区域", "岗位/工种", "备注"]],
                    rows=[
                        ["1", "操作工", "投料工", "正常文本…"],
                        ["2", "627-装卸棚", "巡检工", "（原设：按规范）§5.2 COSHH"],
                        ["3", "—", "—", "—"],
                    ],
                    footnote="依据 GBZ/T 298 F.3.2 评估",
                ),
                ReportTableData(
                    table_id="T_VENTILATION_QUANT",
                    section_code="6.1",
                    table_number="表6.1-2",
                    title="通风表",
                    headers=[["序号", "评价单元/场所或设施", "通风类别与罩型", "参数", "标准", "基准", "结论"]],
                    rows=[
                        ["1", "供配电（接地装置）", "局部排风排毒", "—", "≥0.5m/s", "0.5m/s", "已配风量 10,000 m³/h < 底线 50,000 m³/h，预期符合"],
                    ],
                ),
            ],
            verdict_cards=[],
        )
        findings = TableAuditGate(bundle, graph).audit()
        rule_ids = {f.rule_id for f in findings}
        self.assertIn("T-01_TRUNCATED_CELL", rule_ids)
        self.assertIn("T-02_PDF_NOISE_OR_BROKEN_ROW", rule_ids)
        self.assertIn("T-03_EMPTY_OR_PLACEHOLDER_ROW", rule_ids)
        self.assertIn("T-04_COLUMN_TYPE_MISALIGNMENT", rule_ids)
        self.assertIn("T-05_CROSS_TABLE_ARITHMETIC_CONFLICT", rule_ids)
        self.assertIn("T-06_INTERNAL_SYMBOL_IN_TABLE", rule_ids)

    def test_l2_whole_book_gate_catches_topology_contradiction_and_leaks(self) -> None:
        graph = _make_sample_graph()
        bundle = ReportEvaluationBundle(
            report_kind=ReportKind.OHS_PRE_EVAL,
            guide_standard="GBZ/T 196—2025",
            sections=[
                SectionDefinition(section_code="3.5", title="工艺", level=2),
                SectionDefinition(section_code="6.1", title="防护", level=2),
                SectionDefinition(section_code="12.1", title="结论", level=2),
            ],
            tables=[
                ReportTableData(
                    table_id="T_HEALTH_CHEM",
                    section_code="5.2",
                    table_number="表5.2-1",
                    title="健康影响",
                    headers=[["序号", "危害因素"]],
                    rows=[["1", "苯乙烯（高毒）"]],
                ),
                ReportTableData(
                    table_id="T_OEL_CHEM",
                    section_code="5.3",
                    table_number="表5.3-1",
                    title="限值",
                    headers=[["序号", "名称", "CAS", "MAC", "PC-TWA", "PC-STEL", "备注"]],
                    rows=[["1", "甲醇", "67-56-1", "—", "25", "50", "皮"]],
                ),
                ReportTableData(
                    table_id="T_CHK_LAYOUT",
                    section_code="3.3.2",
                    table_number="表3.3-2",
                    title="布局检查",
                    headers=[["序号", "项目", "依据", "核查", "评价"]],
                    rows=[["1", "生产区位于最小频率风向上风侧", "GBZ 1", "位于下风侧", "不符合"]],
                ),
            ],
            verdict_cards=[],
        )
        draft = DraftedReportDocument(
            project_id="test_gates",
            project_title="测试",
            company_name="测试公司",
            report_kind="ohs_pre_eval",
            guide_standard="GBZ/T 196—2025",
            sections=[
                DraftedSection(
                    section_code="3.5",
                    title="工艺",
                    level=2,
                    authoring_mode="llm_guided",
                    paragraphs=[
                        "液态原料密闭泵送覆盖率100%，采用三班倒作业，不涉及高毒物品。参考§5.2与F.3.2，数据已落位。"
                    ],
                ),
                DraftedSection(
                    section_code="6.1",
                    title="防护",
                    level=2,
                    authoring_mode="llm_guided",
                    paragraphs=[
                        "主厂房反应区配备防爆边墙风机用于事故排风；设备清洗废气排入DA007。"
                    ],
                ),
                DraftedSection(
                    section_code="12.1",
                    title="结论",
                    level=2,
                    authoring_mode="llm_guided",
                    paragraphs=["本项目总体预期符合职业卫生要求。"],
                ),
            ],
        )
        findings = WholeBookConsistencyGate(draft, bundle, graph).audit()
        rule_ids = {f.rule_id for f in findings}
        self.assertIn("WB-01_HAZARD_CHAIN_CLOSURE", rule_ids)
        self.assertIn("WB-02_CROSS_SECTION_CONTRADICTION", rule_ids)
        self.assertIn("WB-03_TOPOLOGY_MISATTRIBUTION", rule_ids)
        self.assertIn("WB-05_INTERNAL_SYMBOL_LEAK", rule_ids)

    def test_l3_claim_grounding_gate_catches_ungrounded_claims(self) -> None:
        graph = _make_sample_graph()
        draft = DraftedReportDocument(
            project_id="test_gates",
            project_title="测试",
            company_name="测试公司",
            report_kind="ohs_pre_eval",
            guide_standard="GBZ/T 196—2025",
            sections=[
                DraftedSection(
                    section_code="4.3",
                    title="检测结果",
                    level=2,
                    authoring_mode="llm_guided",
                    paragraphs=[
                        "稀释区苯乙烯检测值相对偏高，噪声80~85 dB(A)点位占一定比例，高温WBGT实测低于限值。"
                        "1#反应釜旁洗眼器实测约13.8 m，类比体检覆盖噪声。"
                    ],
                )
            ],
        )
        findings = ClaimGroundingGate(draft, graph).audit()
        rule_ids = {f.rule_id for f in findings}
        self.assertIn("CG-01_UNGROUNDED_HIGH_CONC", rule_ids)
        self.assertIn("CG-02_UNGROUNDED_NOISE_BAND", rule_ids)
        self.assertIn("CG-03_UNGROUNDED_MISSING_FACTOR", rule_ids)
        self.assertIn("CG-04_UNBUILT_MEASURED", rule_ids)
        self.assertIn("CG-05_UNGROUNDED_EXAM_CLAIM", rule_ids)

    def test_l4_rendered_artifact_gate_catches_bad_docx_and_diagram_mismatch(self) -> None:
        graph = _make_sample_graph()
        with tempfile.TemporaryDirectory() as td:
            dpath = Path(td) / "bad.docx"
            doc = Document()
            doc.add_paragraph("职业卫生技术服务评价机构")
            tb = doc.add_table(rows=2, cols=2)
            tb.rows[0].cells[0].text = "序号"
            tb.rows[0].cells[1].text = "内容"
            tb.rows[1].cells[0].text = "1"
            tb.rows[1].cells[1].text = "截断残句…"
            doc.save(str(dpath))

            findings = RenderedArtifactGate(
                dpath,
                graph,
                figure_audit_records=[
                    {
                        "fig_num": "图3.5-1",
                        "word_caption": "图3.5-1  工艺流程示意图",
                        "foot_caption": "图3-1  不同名称框图",
                        "rendered_controls": "脉冲袋式除尘器",
                    }
                ],
                strict_final=True,
            ).audit()
            rule_ids = {f.rule_id for f in findings}
            self.assertIn("RA-01_FIGURE_CAPTION_MISMATCH", rule_ids)
            self.assertIn("RA-02_DOCX_TABLE_HYGIENE", rule_ids)
            self.assertIn("RA-03_AGENCY_PLACEHOLDER", rule_ids)
            self.assertIn("RA-04_TOC_FIELD_VALID", rule_ids)
            self.assertIn("RA-05_DIAGRAM_ENTITY_GROUNDING", rule_ids)


if __name__ == "__main__":
    unittest.main()
