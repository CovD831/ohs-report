"""针对 L2 统一工程数据底座 (CanonicalProjectGraph & TracedValue) 的契约与自洽性测试。"""
from __future__ import annotations

import unittest

from pydantic import ValidationError

from ehs_eval.domain import (
    CanonicalProjectGraph,
    CollectionCategory,
    DatasetRole,
    EnterpriseProfile,
    EvaluationUnit,
    ExistingPlantState,
    FactStatus,
    MonitoringDataset,
    MonitoringRecord,
    ProjectNature,
    SourceRef,
    TracedValue,
    WorkforcePost,
)


def _sample_src(page: int = 68) -> SourceRef:
    return SourceRef(
        doc_id="doc_feasibility",
        doc_name="03_项目申请报告_可研.pdf",
        category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
        page=page,
        quote_snippet="工程项目总投资 5000 万元",
    )


class TestCanonicalDomainGraph(unittest.TestCase):
    def test_traced_value_rejects_unverified_naked_value(self) -> None:
        """构造期强断言：status=VERIFIED 但无 SourceRef 溯源锚点必须立即报错。"""
        with self.assertRaises(ValidationError):
            TracedValue[float](value=5000.0, unit="万元", status=FactStatus.VERIFIED, sources=[])

        with self.assertRaises(ValidationError):
            TracedValue[str](value="   ", status=FactStatus.VERIFIED, sources=[_sample_src()])

    def test_traced_value_display_semantics_distinguish_four_states(self) -> None:
        """四种缺值/有效状态渲染语义严格分离，不再混用 '/' 与 '待补充'。"""
        v_ok = TracedValue.verified(5000.0, _sample_src(), unit="万元")
        v_na = TracedValue[str].not_applicable("纯新建项目无依托原有工程")
        v_pend = TracedValue[str].pending("企业未提交夏季通风计算温度")
        v_und = TracedValue[str](status=FactStatus.UNDETERMINED_BY_STD, note="GBZ/T 230 缺分级基础数据")

        self.assertEqual(v_ok.format_display(), "5000.0 万元")
        self.assertEqual(v_na.format_display(), "—")
        self.assertEqual(v_pend.format_display(), "（企业待补充）")
        self.assertEqual(v_und.format_display(), "GBZ/T 230 缺分级基础数据")

    def test_graph_integrity_catches_expansion_missing_existing_and_orphan_units(self) -> None:
        """图谱自洽审计：扩建项目缺现有概况、岗位引用不存在单元、定员加和失配均须精准捕获。"""
        src = _sample_src(1)
        graph = CanonicalProjectGraph(
            project_id="proj_test_01",
            project_title=TracedValue.verified("年产12000吨不饱和聚酯树脂扩建项目", src),
            project_nature=ProjectNature.EXPANSION,
            project_headcount_total=TracedValue.verified(46, src, unit="人"),
            enterprise=EnterpriseProfile(
                company_name=TracedValue.verified("示例树脂化工有限公司", src),
                existing_plant=None,  # 故意缺失以验证拦截
            ),
            evaluation_units=[
                EvaluationUnit(unit_id="U01", seq_no=1, name="树脂生产车间"),
                EvaluationUnit(unit_id="U02", seq_no=2, name="空置公辅单元"),
            ],
            workforce_posts=[
                WorkforcePost(
                    post_id="P1",
                    unit_id="U01",
                    department_or_workshop="制造课",
                    post_name="反应班操作工",
                    headcount_total=20,
                ),
                WorkforcePost(
                    post_id="P2",
                    unit_id="U99_NONEXISTENT",
                    department_or_workshop="品保课",
                    post_name="化验员",
                    headcount_total=5,
                ),
            ],
        )
        audit = graph.audit_integrity()
        self.assertFalse(audit.is_clean)
        codes = {i.code for i in audit.issues}
        self.assertIn("MISSING_EXISTING_PLANT_FOR_EXPANSION", codes)
        self.assertIn("ORPHAN_POST_UNIT", codes)
        self.assertIn("UNCOVERED_EVALUATION_UNIT", codes)
        self.assertIn("HEADCOUNT_MISMATCH", codes)

    def test_graph_supports_both_pre_eval_and_status_eval_monitoring_roles(self) -> None:
        """底座多报告复用验证：同一图谱模型天然支持预评类比检测与现状评价现场实测数据集。"""
        src = _sample_src(10)
        graph = CanonicalProjectGraph(
            project_id="proj_clean_02",
            project_title=TracedValue.verified("示范扩建工程", src),
            project_nature=ProjectNature.EXPANSION,
            total_investment_wan=TracedValue.verified(5000.0, src, unit="万元"),
            ehs_investment_wan=TracedValue.derived(
                80.0, "5000.0 * 0.016 = 80.0", unit="万元", sources=[src]
            ),
            project_headcount_total=TracedValue.verified(15, src, unit="人"),
            enterprise=EnterpriseProfile(
                company_name=TracedValue.verified("示范新材料有限公司", src),
                existing_plant=ExistingPlantState(established_year="2015"),
            ),
            evaluation_units=[
                EvaluationUnit(unit_id="U01", seq_no=1, name="合成车间"),
                EvaluationUnit(
                    unit_id="U_PIPE",
                    seq_no=2,
                    name="市政天然气外网管道",
                    is_in_scope=False,
                    exclusion_or_boundary_note="市政产权管网，不在本厂评价红线内",
                ),
            ],
            workforce_posts=[
                WorkforcePost(
                    post_id="P1",
                    unit_id="U01",
                    department_or_workshop="合成车间",
                    post_name="DCS巡检工",
                    headcount_total=15,
                )
            ],
            monitoring_datasets=[
                MonitoringDataset(
                    dataset_id="ds_analog",
                    role=DatasetRole.ANALOGOUS_PROJECT,
                    title="2025年度类比工程检测",
                    records=[
                        MonitoringRecord(
                            record_id="R1",
                            workshop_or_area="合成一车间",
                            post_name="反应巡检",
                            factor_name_raw="苯乙烯",
                            raw_result_text="<0.6",
                            numeric_max=0.6,
                            is_below_lod=True,
                        )
                    ],
                ),
                MonitoringDataset(
                    dataset_id="ds_status",
                    role=DatasetRole.CURRENT_SITE_MEASUREMENT,
                    title="现状评价现场三日连续采样实测",
                ),
            ],
        )
        audit = graph.audit_integrity()
        self.assertTrue(audit.is_clean)
        self.assertEqual(audit.issues, [])
        self.assertEqual(audit.in_scope_unit_count, 1)
        self.assertEqual(audit.covered_unit_count, 1)


if __name__ == "__main__":
    unittest.main()
