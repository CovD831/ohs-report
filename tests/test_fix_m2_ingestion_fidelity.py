"""上线前质量歼灭战 · 模块1 真值回归与保真验收测试。

直接对 4 套真实数据源（示例化工A、示例材料B、苏州示例制造C、示例胶粘剂D）实跑解析管线，
逐条验收地址/法人清洗、可研新购设备与技改物料融合、检测去重、类比定员隔离、纵向合并单元格定员、
产品/行业代码、气象防覆盖、急救物资去重、利旧状态、物态推断、现有管理制度与类比达标摘要。
"""
from __future__ import annotations

import unittest

from ehs_eval.config import CORPUS_DIR, RAW_PROJECTS_DIR
from ehs_eval.domain import AssetChangeKind, PhysicalState, ProjectNature
from ehs_eval.ingestion import PreEvalReverseCleaner, RawProjectPackIngestor
from ehs_eval.ingestion.raw_pack_ingestor import _clean_plant_location
from ehs_eval.knowledge import StandardsRepository


class TestFixM2IngestionFidelity(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.ingestor = RawProjectPackIngestor(cls.kb)
        cls.cleaner = PreEvalReverseCleaner(cls.kb)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def test_clean_plant_location_helper(self) -> None:
        """验证脏地址清洗 helper 对半角冒号/下划线与重复省市园区前缀的通用折叠能力。"""
        cx_dirty = "江苏省:苏州市_常熟经济技术开发区江苏省常熟经济开发区沿江工业区兴港路15号"
        self.assertEqual(
            _clean_plant_location(cx_dirty),
            "江苏省常熟经济技术开发区沿江工业区兴港路15号",
        )
        xt_dirty = "江苏省:苏州市_苏州常熟市海虞镇 江苏常熟新材料产业园海丰路88号"
        xt_clean = _clean_plant_location(xt_dirty)
        self.assertNotIn(":", xt_clean)
        self.assertNotIn("_", xt_clean)
        self.assertEqual(xt_clean.count("江苏"), 1)
        self.assertEqual(xt_clean, "江苏省常熟市海虞镇常熟新材料产业园海丰路88号")

    def test_changxing_resin_real_pack_fidelity(self) -> None:
        """示例化工A真实收资包：脏地址清洗、法人张某、表1.2-3新购27台/套设备置顶、过滤脏行、物料更新、新增定员8人。"""
        g = self.ingestor.ingest_directory(
            RAW_PROJECTS_DIR / "changxing_resin", project_id="changxing_resin"
        )

        # 1. 地址清洗与法人完整姓名
        loc = g.enterprise.plant_location.value
        self.assertEqual(loc, "江苏省常熟经济技术开发区沿江工业区兴港路15号")
        self.assertNotIn(":", loc)
        self.assertNotIn("_", loc)
        self.assertEqual(g.enterprise.legal_representative.value, "张某")

        # 2. 新购 28 台/套核心设备（表1.2-3 的 27 台套 + 可研正文新增 100m³ 新戊二醇储罐 1 台）置顶 + 遵从可研『不利用现有生产设备』仅保留依托公辅设备（全厂现状设备规模记入 existing_equipment_summary）
        new_eq = [e for e in g.equipment if e.change_kind == AssetChangeKind.NEWLY_BUILT]
        old_eq = [e for e in g.equipment if e.change_kind == AssetChangeKind.RELIED_EXISTING]
        self.assertEqual(len(new_eq), 28)
        self.assertEqual(sum(e.quantity_total for e in new_eq), 28)
        self.assertGreater(len(old_eq), 0)
        self.assertLess(len(old_eq), 40)
        self.assertIn("182", g.enterprise.existing_plant.existing_equipment_summary or "")
        # 新购设备必须全部排在 graph.equipment 最前面
        self.assertTrue(
            all(e.change_kind == AssetChangeKind.NEWLY_BUILT for e in g.equipment[: len(new_eq)])
        )
        new_names_blob = " ".join(e.name for e in new_eq)
        for must_eq in ("反应釜", "油水分离器", "冷凝器", "稀释槽", "热媒锅炉", "新戊二醇储罐"):
            self.assertIn(must_eq, new_names_blob)
        # 过滤掉误把产品小标题当设备的脏行
        self.assertFalse(any(e.name == "不饱和聚酯树脂" for e in g.equipment))

        # 3. 物料融合与检测记录完整性
        self.assertGreaterEqual(len(g.materials), 100)
        styrene = [m for m in g.materials if m.name == "苯乙烯"]
        self.assertTrue(styrene)
        self.assertTrue(any(m.annual_usage.value == 18556.8 for m in styrene))
        self.assertGreaterEqual(len(g.monitoring_datasets[0].records), 115)

        # 4. 扩建新增定员 8 人与全厂依托定员口径清晰
        self.assertEqual(g.project_headcount_total.value, 8)
        self.assertIsNotNone(g.enterprise.existing_plant)
        self.assertGreater(g.enterprise.existing_plant.existing_headcount_total.value, 100)
        self.assertIn("8", g.analogous_benchmark.workforce_and_shifts or "")
        self.assertTrue(g.audit_integrity().is_clean)

    def test_xintai_fluoride_real_pack_fidelity(self) -> None:
        """示例材料B真实收资包：脏地址清洗、表9.1-1新购16项33台/套设备、表6.1-1物料融合与取消剔除、噪声超标精准1点。"""
        g = self.ingestor.ingest_directory(
            RAW_PROJECTS_DIR / "xintai_fluoride", project_id="xintai_fluoride"
        )

        # 1. 地址与法人
        loc = g.enterprise.plant_location.value
        self.assertNotIn(":", loc)
        self.assertNotIn("_", loc)
        self.assertEqual(loc.count("江苏"), 1)
        self.assertEqual(g.enterprise.legal_representative.value, "盛晓东")

        # 2. 新购设备 16 项共 33 台/套排在最前面 + 利旧设备严格收敛至可研表 9.1-2 的 78 项 187 台/套（避免 409 行现状设备撑爆报告）
        new_eq = [e for e in g.equipment if e.change_kind == AssetChangeKind.NEWLY_BUILT]
        old_eq = [e for e in g.equipment if e.change_kind == AssetChangeKind.RELIED_EXISTING]
        self.assertEqual(len(new_eq), 16)
        self.assertEqual(sum(e.quantity_total for e in new_eq), 33)
        self.assertEqual(len(old_eq), 78)
        self.assertEqual(sum(e.quantity_total for e in old_eq), 187)
        self.assertIn("187", g.enterprise.existing_plant.existing_equipment_summary or "")
        self.assertTrue(
            all(e.change_kind == AssetChangeKind.NEWLY_BUILT for e in g.equipment[: len(new_eq)])
        )
        new_names_blob = " ".join(e.name for e in new_eq)
        for must_eq in ("水洗塔", "氢氟酸装车鹤管", "碳酸钙投料系统", "中和池", "压滤机", "氯化钙储罐", "空压机"):
            self.assertIn(must_eq, new_names_blob)

        # 3. 技改物料融合：补充碳酸钙/氟化锂、更新外购盐酸/生石灰、剔除已取消二氧化钛/二氧化锆/碳酸钾
        self.assertGreaterEqual(len(g.materials), 20)
        mat_by_name = {m.name: m for m in g.materials}
        self.assertIn("碳酸钙", mat_by_name)
        self.assertAlmostEqual(mat_by_name["碳酸钙"].annual_usage.value, 87583.25)
        self.assertIn("66155.125", mat_by_name["碳酸钙"].sources[0].quote_snippet or "")

        self.assertIn("氟化锂", mat_by_name)
        self.assertAlmostEqual(mat_by_name["氟化锂"].annual_usage.value, 2054.4)

        self.assertIn("外购盐酸", mat_by_name)
        self.assertAlmostEqual(mat_by_name["外购盐酸"].annual_usage.value, 115190.253)

        self.assertIn("生石灰", mat_by_name)
        self.assertAlmostEqual(mat_by_name["生石灰"].annual_usage.value, 16485.224)

        # 彻底取消的氟钛酸钾/氟锆酸钾专属原料必须剔除
        for cancelled in ("二氧化钛", "二氧化锆", "碳酸钾"):
            self.assertNotIn(cancelled, mat_by_name, f"已取消原料 {cancelled} 不应残留")
        # 无水氟化氢不与『氟化氢（ 无水）』重复
        hf_items = [m for m in g.materials if "氟化氢" in m.name]
        self.assertEqual(len(hf_items), 1)

        # 4. 检测记录去重：洗桶上料操作位 86.0 dB(A) 精准计为 1 个超标点
        dets = g.monitoring_datasets[0].records
        self.assertGreaterEqual(len(dets), 120)
        noise_exceed = [
            r for r in dets if "噪声" in r.factor_name_raw and (r.numeric_max or 0.0) >= 85.0
        ]
        self.assertEqual(
            len(noise_exceed),
            1,
            f"示例材料B噪声超标点数必须精准为 1，实际为 {len(noise_exceed)}: {[(r.sampling_point, r.raw_result_text) for r in noise_exceed]}",
        )
        self.assertIn("洗桶上料", noise_exceed[0].sampling_point or "")
        self.assertEqual(noise_exceed[0].raw_result_text, "86.0")
        self.assertTrue(g.audit_integrity().is_clean)

    def test_dingpei_automation_reverse_clean_fidelity(self) -> None:
        """示例制造C逆向清洗：严禁摄入类比企业25人岗位、还原20人/常白班/7真实岗位、产品/行业代码、风速3.4、急救箱19项、量具材质None。"""
        docx_path = (
            CORPUS_DIR
            / "pre_eval"
            / "示例自动化制造有限公司  新建项目 职业卫生预评（备案稿）.docx"
        )
        g, gt = self.cleaner.clean_report(docx_path, project_id="dingpei_automation")

        self.assertEqual(g.project_nature, ProjectNature.NEW)
        self.assertIsNone(g.enterprise.existing_plant)
        self.assertEqual(g.analogous_benchmark.analogous_company_name.value, "常熟示例企业J科技有限公司")

        # 1. 定员 20 人、常白班 8h、7 个真实生产岗位（严禁把类比企业烘料/注塑 25 人写入）
        self.assertEqual(g.project_headcount_total.value, 20)
        self.assertEqual(sum(p.headcount_total for p in g.workforce_posts), 20)
        self.assertEqual(len(g.workforce_posts), 7)
        post_names = [p.post_name for p in g.workforce_posts]
        for expected_kw in ("人工配比", "原料试验", "混料", "挤出", "分条", "压孔", "收卷"):
            self.assertTrue(any(expected_kw in pn for pn in post_names), f"缺失真实岗位: {expected_kw}")
        for forbidden_kw in ("烘料", "注塑"):
            self.assertFalse(any(forbidden_kw in pn for pn in post_names), f"误摄入类比企业岗位: {forbidden_kw}")
        # 严格防答案泄露：岗位不得带入原报告识别结论，检测记录不得带入判定结论
        self.assertTrue(all(len(p.declared_hazards) == 0 for p in g.workforce_posts))
        for ds in g.monitoring_datasets:
            for rec in ds.records:
                self.assertIsNone(rec.source_judgment)

        self.assertTrue(any(s.name == "常白班" and s.hours_per_shift == 8.0 for s in g.work_shifts))

        # 2. 真实产品方案与行业代码
        self.assertTrue(any(p.name == "塑料载带" and p.capacity_after == 300.0 for p in g.products))
        self.assertEqual(g.enterprise.industry_code.value, "C2929")
        self.assertEqual(g.enterprise.industry_name.value, "塑料零件及其他塑料制品制造")
        self.assertEqual(g.enterprise.risk_level.value, "严重")

        # 3. 气象年平均风速防覆盖（3.4 m/s，非 2.0 m/s）
        self.assertAlmostEqual(g.site_env.annual_avg_wind_speed_m_s.value, 3.4)
        self.assertAlmostEqual(g.site_env.annual_avg_temp_c.value, 15.3)
        self.assertEqual(g.site_env.dominant_wind_direction.value, "SE")
        self.assertEqual(g.site_env.min_freq_wind_direction.value, "SW")

        # 4. 急救药箱物资去重（19项，而非45项）
        first_aid = [e for e in g.emergency_configs if e.category == "急救药箱物资"]
        self.assertEqual(len(first_aid), 19)
        self.assertEqual(len(g.emergency_configs), 26)

        # 5. 未注明材质/温压的量具保持 None，绝不填『不锈钢/碳钢衬塑』
        for eq_name in ("千分尺", "电子秤"):
            matched = [e for e in g.equipment if e.name == eq_name]
            self.assertTrue(matched, f"缺少设备 {eq_name}")
            self.assertIsNone(matched[0].construction_material)
            self.assertIsNone(matched[0].operating_temp_c)
            self.assertIsNone(matched[0].operating_pressure_mpa)
        self.assertTrue(g.audit_integrity().is_clean)

    def test_bostik_adhesive_reverse_clean_fidelity(self) -> None:
        """示例胶粘剂D逆向清洗：合并单元格50人不翻倍、作业点归位、7建筑+5设备利旧、10物料物态、行业C2646、13项制度与类比达标摘要。"""
        docx_path = CORPUS_DIR / "pre_eval" / "示例胶粘剂D--职业卫生预评（备案稿）0510.docx"
        g, gt = self.cleaner.clean_report(docx_path, project_id="bostik_adhesive")

        self.assertEqual(g.project_nature, ProjectNature.EXPANSION)

        # 1. 纵向合并单元格定员精准为 50 人（绝不翻倍成 100 人），且作业点正确落入 work_locations
        self.assertEqual(g.project_headcount_total.value, 50)
        self.assertEqual(sum(p.headcount_total for p in g.workforce_posts), 50)
        post_map = {p.post_name: p for p in g.workforce_posts}
        self.assertIn("PMP操作工", post_map)
        self.assertIn("PMP包装工", post_map)
        self.assertIn("一车间", post_map["PMP操作工"].work_locations)
        self.assertIn("洁净室", post_map["PMP包装工"].work_locations)
        self.assertNotEqual(post_map["PMP操作工"].operation_mode, "一车间")
        self.assertNotEqual(post_map["PMP包装工"].operation_mode, "洁净室")

        # 2. 产品方案与行业代码 C2646
        self.assertEqual(g.enterprise.industry_code.value, "C2646")
        self.assertEqual(g.enterprise.industry_name.value, "密封用填料及类似品制造")
        self.assertEqual(g.enterprise.risk_level.value, "严重")
        prod_map = {p.name: p for p in g.products}
        self.assertIn("聚氨酯热熔胶", prod_map)
        self.assertAlmostEqual(prod_map["聚氨酯热熔胶"].capacity_delta, 70.0)
        self.assertIn("聚氨酯胶", prod_map)
        self.assertAlmostEqual(prod_map["聚氨酯胶"].capacity_before, 6143.0)

        # 3. 气象风速 3.4 m/s
        self.assertAlmostEqual(g.site_env.annual_avg_wind_speed_m_s.value, 3.4)

        # 4. 7 栋建构筑物全为利旧 + 5 台利旧设备准确识别
        self.assertEqual(len(g.buildings), 7)
        self.assertTrue(all(b.change_kind == AssetChangeKind.RELIED_EXISTING for b in g.buildings))
        relied_eq = [e for e in g.equipment if e.change_kind == AssetChangeKind.RELIED_EXISTING]
        new_eq = [e for e in g.equipment if e.change_kind == AssetChangeKind.NEWLY_BUILT]
        self.assertEqual(len(relied_eq), 5)
        self.assertEqual(len(new_eq), 23)
        self.assertEqual(
            {e.name for e in relied_eq},
            {"升降车", "电子秤", "压盘机", "布袋除尘装置", "二级活性炭装置"},
        )
        # 叉车/电子秤未注明材质保持 None
        for nm in ("叉车", "电子秤"):
            eq_obj = next(e for e in g.equipment if e.name == nm)
            self.assertIsNone(eq_obj.construction_material)

        # 5. 10 项原辅料 physical_state 全部推断到位（零 UNKNOWN）
        self.assertEqual(len(g.materials), 10)
        self.assertTrue(all(m.physical_state != PhysicalState.UNKNOWN for m in g.materials))
        mat_map = {m.name: m.physical_state for m in g.materials}
        self.assertEqual(mat_map["聚醚多元醇"], PhysicalState.LIQUID)
        self.assertEqual(mat_map["聚酯多元醇"], PhysicalState.LIQUID)
        self.assertEqual(mat_map["清洗剂（NMP）"], PhysicalState.LIQUID)
        self.assertEqual(mat_map["硅烷偶联剂"], PhysicalState.LIQUID)
        self.assertEqual(mat_map["异氰酸酯类"], PhysicalState.SOLID_BULK)
        self.assertEqual(mat_map["抗氧化剂"], PhysicalState.SOLID_POWDER)

        # 6. 现有企业管理制度 13 项 + 正文类比检测达标摘要
        self.assertIsNotNone(g.enterprise.existing_plant)
        self.assertEqual(len(g.enterprise.existing_plant.management_rules), 13)
        self.assertEqual(g.enterprise.existing_plant.dedicated_staff_count.value, 1)
        self.assertIsNotNone(g.analogous_benchmark)
        self.assertIn("MDI", g.analogous_benchmark.testing_report_code or "")
        self.assertIn("GBZ", g.analogous_benchmark.testing_report_code or "")
        self.assertTrue(g.monitoring_datasets)
        self.assertIn("MDI", g.monitoring_datasets[0].title)
        self.assertTrue(g.audit_integrity().is_clean)


if __name__ == "__main__":
    unittest.main()
