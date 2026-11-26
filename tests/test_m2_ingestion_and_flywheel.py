"""M2 双通道资料清洗、四套标杆底座图谱完整性与飞轮防串味污染测试。"""
from __future__ import annotations

import json
import unittest

from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import CanonicalProjectGraph, ProjectNature
from ehs_eval.flywheel import FLYWHEEL_DB_PATH, ExperienceFlywheelRepository
from ehs_eval.ingestion import ReverseGroundTruth


class TestM2IngestionAndFlywheel(unittest.TestCase):
    def _load_graph(self, pid: str) -> CanonicalProjectGraph:
        path = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
        self.assertTrue(path.exists(), f"Missing ingested graph: {path}")
        return CanonicalProjectGraph.model_validate_json(path.read_text(encoding="utf-8"))

    def test_changxing_resin_real_pack_completeness_and_provenance(self) -> None:
        g = self._load_graph("changxing_resin")
        self.assertEqual(g.enterprise.company_name.value, "示例树脂化工有限公司")
        self.assertEqual(g.approval_doc_code.value, "常开管投备〔2026〕53号")
        self.assertEqual(g.total_investment_wan.value, 5000.0)
        self.assertEqual(g.total_investment_wan.unit, "万元")
        self.assertEqual(g.enterprise.industry_code.value, "C2651")
        self.assertEqual(g.enterprise.risk_level.value, "严重")
        self.assertGreaterEqual(len(g.materials), 100)
        self.assertGreaterEqual(len(g.equipment), 28)
        self.assertGreaterEqual(len(g.workforce_posts), 30)

        # 天然气管道单元必须被显式标注为厂外/边界管线 out-of-scope，防止产生假未覆盖单元
        pipe_units = [u for u in g.evaluation_units if "天然气管道" in u.name]
        self.assertEqual(len(pipe_units), 1)
        self.assertFalse(pipe_units[0].is_in_scope)

        dets = g.monitoring_datasets[0].records
        self.assertGreaterEqual(len(dets), 115)
        factors = {r.factor_name_raw for r in dets}
        for must in ("苯乙烯", "二甲苯", "甲醇", "2-丁酮", "噪声", "高温", "工频电场"):
            self.assertIn(must, factors)

        self.assertTrue(g.health_exams)
        self.assertEqual(g.health_exams[0].medical_institution, "常熟东明医院")
        self.assertGreater(g.health_exams[0].total_examined, 30)

        audit = g.audit_integrity()
        self.assertTrue(audit.is_clean)

    def test_xintai_fluoride_real_pack_unlocks_previously_zero_section_project(self) -> None:
        """验证旧版 0 节生成的『示例材料B』在新底座中完整提取了氟化工核心工程与检测数据。"""
        g = self._load_graph("xintai_fluoride")
        self.assertEqual(g.enterprise.company_name.value, "示例材料B科技有限公司")
        self.assertEqual(g.approval_doc_code.value, "常海备〔2025〕197号")
        self.assertEqual(g.total_investment_wan.value, 2680.0)
        self.assertEqual(g.enterprise.industry_code.value, "C2613")
        self.assertEqual(g.enterprise.risk_level.value, "严重")
        self.assertGreaterEqual(len(g.equipment), 90)
        self.assertGreaterEqual(len(g.materials), 20)

        dets = g.monitoring_datasets[0].records
        self.assertGreaterEqual(len(dets), 120)
        factors = {r.factor_name_raw for r in dets}
        for must in ("氟化氢", "氟及其化合物", "氯化氢", "噪声", "工频电场"):
            self.assertIn(must, factors)

        self.assertTrue(g.health_exams)
        self.assertEqual(g.health_exams[0].medical_institution, "常熟博爱医院")
        self.assertTrue(g.audit_integrity().is_clean)

    def test_reverse_cleaned_projects_prevent_answer_leakage(self) -> None:
        """验证逆向清洗的新建机械与精细化工项目严格剥离评价结论，且新建项目不含现有企业冗余块。"""
        dp = self._load_graph("dingpei_automation")
        self.assertEqual(dp.project_nature, ProjectNature.NEW)
        self.assertIsNone(dp.enterprise.existing_plant)
        self.assertIsNotNone(dp.analogous_benchmark)
        self.assertEqual(dp.analogous_benchmark.analogous_company_name.value, "常熟示例企业J科技有限公司")
        # 模拟输入的检测记录中 source_judgment 必须全部置空，严禁带入原报告结论
        for ds in dp.monitoring_datasets:
            for rec in ds.records:
                self.assertIsNone(rec.source_judgment)

        dp_gt = ReverseGroundTruth.model_validate_json(
            (WORKSPACE_DIR / "benchmarks" / "dingpei_automation.gt.json").read_text(encoding="utf-8")
        )
        self.assertGreater(len(dp_gt.human_compliance_verdicts), 20)
        self.assertGreater(len(dp_gt.human_ccp_items), 0)

        bostik = self._load_graph("bostik_adhesive")
        self.assertEqual(bostik.project_nature, ProjectNature.EXPANSION)
        self.assertEqual(bostik.total_investment_wan.value, 556.8)
        self.assertEqual(bostik.ehs_investment_wan.value, 10.0)
        self.assertTrue(bostik.audit_integrity().is_clean)

    def test_experience_flywheel_has_zero_brand_name_contamination(self) -> None:
        """飞轮防串味铁律：所有入库的章节写法范例不得残留任何源报告的具体企业品牌名。"""
        fw = ExperienceFlywheelRepository(FLYWHEEL_DB_PATH)
        try:
            st = fw.stats()
            self.assertGreaterEqual(st["process_hazard_patterns"], 40)
            self.assertGreaterEqual(st["section_style_exemplars"], 150)

            forbidden_brands = (
                "示例化工A",
                "示例材料A",
                "示例胶粘剂D",
                "示例制造C",
                "示例企业H",
                "示例材料B",
                "示例新能源E",
                "示例企业I",
                "示例企业F",
                "示例企业J",
            )
            rows = fw._conn.execute("SELECT desensitized_text, corpus_doc_tag FROM section_style_exemplar").fetchall()
            for r in rows:
                for brand in forbidden_brands:
                    self.assertNotIn(
                        brand,
                        r["desensitized_text"],
                        f"脱敏范例残留源企业名称 '{brand}' (来源: {r['corpus_doc_tag']})",
                    )
        finally:
            fw.close()


if __name__ == "__main__":
    unittest.main()
