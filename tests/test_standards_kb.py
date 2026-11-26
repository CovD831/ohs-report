"""针对只读权威标准与化学品知识库 (StandardsRepository) 的回归与边界守卫测试。"""
from __future__ import annotations

import sqlite3
import unittest

from ehs_eval.knowledge import StandardsRepository


class TestStandardsRepository(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.repo = StandardsRepository()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.repo.close()

    def test_readonly_protection_blocks_mutation(self) -> None:
        """物理与连接双层只读保护：任何写库企图必须被 SQLite 立即拒绝。"""
        with self.assertRaises(sqlite3.OperationalError):
            self.repo._conn.execute("DELETE FROM oel_limit WHERE 1=0")

    def test_toluene_never_matches_tdi_prefix_trap(self) -> None:
        """防前缀误配守卫：检索『甲苯』绝不能命中『甲苯-2,4-二异氰酸酯』(限值相差500倍)。"""
        records = self.repo.lookup_oel("甲苯")
        self.assertTrue(records, "甲苯 应命中 GBZ 2.1 限值")
        names = {r.factor_name for r in records}
        self.assertEqual(names, {"甲苯"})
        twa = next(r for r in records if r.oel_type == "PC-TWA")
        self.assertEqual(twa.value_num, 50.0)
        self.assertEqual(twa.unit, "mg/m3")

    def test_ester_and_ether_derivatives_do_not_corrupt_to_parent_molecule(self) -> None:
        """防分子结构污染守卫：旧库 fuzzy=1 曾把『丙烯酸异辛酯』当成『丙烯酸』，新库必须拦截。"""
        self.assertEqual(self.repo.lookup_oel("丙烯酸异辛酯"), [])
        self.assertEqual(self.repo.lookup_oel("乙二醇单酚基醚"), [])

    def test_legitimate_synonym_and_core_name_resolution(self) -> None:
        """合法别名与括号主名精确消歧：『2-丁酮』->『甲乙酮（2-丁酮）』，『二甲苯』->『二甲苯（全部异构体）』。"""
        mek = self.repo.lookup_oel("2-丁酮")
        self.assertTrue(mek)
        self.assertIn("甲乙酮", mek[0].factor_name)
        twa = next(r for r in mek if r.oel_type == "PC-TWA")
        self.assertEqual(twa.value_num, 300.0)

        xylene = self.repo.lookup_oel("二甲苯")
        self.assertTrue(xylene)
        self.assertIn("二甲苯", xylene[0].factor_name)

        noise = self.repo.lookup_oel("噪声")
        self.assertTrue(noise)
        self.assertEqual(noise[0].source_standard, "GBZ 2.2—2007")

    def test_silica_dust_sio2_tier_routing(self) -> None:
        """游离 SiO2 >= 10% 的粉尘必须自动按矽尘分档匹配总尘与呼尘限值。"""
        silica = self.repo.lookup_oel("石英砂投料粉尘", free_sio2_pct=35.0)
        self.assertEqual(len(silica), 2)
        self.assertEqual(silica[0].factor_name, "矽尘")
        self.assertIn("10 %≤游离SiO2含量≤50 %", silica[0].conditions or "")
        total_dust = next(r for r in silica if "总尘" in r.oel_type)
        self.assertEqual(total_dust.value_num, 1.0)

    def test_acetone_is_not_highly_toxic_while_benzene_is(self) -> None:
        """防高毒误标守卫：丙酮绝不能被判为高毒物品，而苯必须命中《高毒物品目录（2003年版）》。"""
        acetone = self.repo.lookup_chemical_safety("丙酮", cas="67-64-1")
        self.assertFalse(acetone.in_highly_toxic_catalog)
        self.assertTrue(acetone.in_hazchem_catalog)
        self.assertTrue(acetone.oel_limits)

        benzene = self.repo.lookup_chemical_safety("苯", cas="71-43-2")
        self.assertTrue(benzene.in_highly_toxic_catalog)
        self.assertEqual(benzene.highly_toxic_doc_code, "卫法监发〔2003〕142号")
        self.assertEqual(benzene.iarc_group, "1")

    def test_gbz188_surveillance_does_not_leak_benzene_into_styrene(self) -> None:
        """GBZ 188 检索『苯』只返回苯的监护规则，不串入『苯乙烯』或『苯胺』。"""
        rules = self.repo.lookup_health_surveillance("苯")
        self.assertTrue(rules)
        for r in rules:
            self.assertFalse(r.factor.startswith("苯乙烯"))
            self.assertFalse(r.factor.startswith("苯胺"))

    def test_industry_risk_and_standard_validity(self) -> None:
        """行业风险分类回退（C2651 -> C265 严重）与标准现行/废止状态核验。"""
        resin_risk = self.repo.lookup_industry_risk("C2651")
        self.assertTrue(resin_risk)
        self.assertEqual(resin_risk[0].risk_level, "严重")

        std_5083 = self.repo.verify_standard("GB 5083-1999")
        self.assertEqual(std_5083.state, "废止")
        self.assertEqual(std_5083.latest_active_code, "GB5083-2023")
        self.assertIn("GB5083-1999", [c.replace(" ", "") for c in std_5083.repealed_codes])

        std_5083_new = self.repo.verify_standard("GB 5083-2023")
        self.assertEqual(std_5083_new.state, "现行")

        clauses_196 = self.repo.get_standard_clauses("GBZ/T 196—2025", "10.2.3.1")
        self.assertEqual(len(clauses_196), 1)
        self.assertIn("工程概况分析", clauses_196[0]["text"])

    def test_nfkc_whitespace_normalization_and_curated_synonyms(self) -> None:
        """NFKC/全角/空白清洗与高频同义词：TDI、其他粉尘、1，2-二氯乙烷、氟及其化合物、氮氧化物、烧碱、滑石粉。"""
        from ehs_eval.knowledge.normalizer import normalize_cas

        self.assertEqual(normalize_cas("71－43－2"), "71-43-2")

        for query in (
            "TDI",
            "tdi",
            "甲苯-2,4-二异氰酸酯",
            "其他粉尘",
            "1，2-二氯乙烷",
            "氟及其化合物",
            "氟及其化合物（不含氟化氢）",
            "二氧化氮",
            "一氧化氮",
            "烧碱",
            "火碱",
            "滑石粉",
        ):
            oels = self.repo.lookup_oel(query)
            self.assertTrue(oels, f"{query} 应命中 GBZ 2.1 职业接触限值")

        tdi_oels = self.repo.lookup_oel("TDI")
        self.assertIn("二异氰酸酯", tdi_oels[0].factor_name)
        other_dust = self.repo.lookup_oel("其他粉尘")
        self.assertEqual(other_dust[0].factor_name, "其他粉尘a")
        dce = self.repo.lookup_oel("1，2-二氯乙烷")
        self.assertEqual(dce[0].factor_name, "1,2-二氯乙烷")

    def test_verify_standard_year_comparison_and_gbt_variants(self) -> None:
        """旧年代标准必须判为废止并给出最新现行版本，兼容 GB 与 GB/T 互转及 GB 38144—2025。"""
        gbz21_old = self.repo.verify_standard("GBZ 2.1—2007")
        self.assertEqual(gbz21_old.state, "废止")
        self.assertIn("2019", gbz21_old.latest_active_code or "")

        gb18664_old = self.repo.verify_standard("GB 18664—2002")
        self.assertEqual(gb18664_old.state, "废止")
        self.assertIn("2025", gb18664_old.latest_active_code or "")

        gb30871_old = self.repo.verify_standard("GB 30871—2014")
        self.assertEqual(gb30871_old.state, "废止")
        self.assertIn("2022", gb30871_old.latest_active_code or "")

        gb50034_old = self.repo.verify_standard("GB 50034-2013")
        self.assertEqual(gb50034_old.state, "废止")
        self.assertIn("50034", gb50034_old.latest_active_code or "")
        self.assertIn("2024", gb50034_old.latest_active_code or "")

        tech_stds = self.repo.select_applicable_technical_standards()
        joined = "\n".join(tech_stds)
        self.assertIn("GB 38144—2025", joined)
        self.assertNotIn("GB 38144.1—2025", joined)
        self.assertNotIn("GB 38144.2—2025", joined)

    def test_recognized_hazard_rejects_equipment_nouns(self) -> None:
        """设备/环保设施名词绝不能误命中『尘』『振动』捷径成为职业病危害因素。"""
        for eq_noun in (
            "除尘器",
            "脉冲布袋除尘器",
            "集尘罩",
            "吸尘装置",
            "高频振动筛",
            "振动给料机",
            "离心风机",
            "局部排风罩",
            "酸雾净化塔",
            "精密过滤器",
        ):
            self.assertFalse(
                self.repo.is_recognized_hazard_factor(eq_noun),
                f"设备/设施名词 {eq_noun} 不应被识别为职业病危害因素",
            )
        self.assertTrue(self.repo.is_recognized_hazard_factor("手传振动"))
        self.assertTrue(self.repo.is_recognized_hazard_factor("电焊烟尘"))
        self.assertTrue(self.repo.is_recognized_hazard_factor("其他粉尘"))

    def test_occupational_disease_and_surveillance_precision(self) -> None:
        """法定职业病精确边界匹配（防铅->四乙基铅、苯->甲苯）及有机粉尘/二甲苯二异氰酸酯监护路由。"""
        lead_dis = self.repo.lookup_occupational_disease_name("铅", "化学因素")
        self.assertIn("铅及其化合物中毒", lead_dis)
        self.assertNotIn("四乙基铅", lead_dis)

        benz_dis = self.repo.lookup_occupational_disease_name("苯", "化学因素")
        self.assertIn("苯中毒", benz_dis)
        self.assertNotIn("甲苯中毒", benz_dis)
        self.assertNotIn("二甲苯中毒", benz_dis)

        dust_cases = [
            ("煤尘", "煤工尘肺"),
            ("石棉", "石棉肺"),
            ("石墨粉尘", "石墨尘肺"),
            ("滑石粉尘", "滑石尘肺"),
            ("水泥粉尘", "水泥尘肺"),
            ("电焊烟尘", "电焊工尘肺"),
        ]
        for dust_name, expected in dust_cases:
            self.assertEqual(self.repo.lookup_occupational_disease_name(dust_name, "粉尘"), expected)

        for organic_dust in ("木粉尘", "棉尘", "谷物粉尘"):
            rules = self.repo.lookup_health_surveillance(organic_dust)
            self.assertTrue(rules, f"{organic_dust} 应命中有机粉尘监护规则")
            self.assertEqual(rules[0].factor, "有机粉尘")
            self.assertEqual(rules[0].section, "6.6")

        xdi_rules = self.repo.lookup_health_surveillance("二甲苯二异氰酸酯")
        self.assertFalse(any("甲苯" in r.factor for r in xdi_rules), "二甲苯二异氰酸酯不应误路由至甲苯")

    def test_dynamic_regulation_selection_excludes_project_files(self) -> None:
        """动态法规筛选：不含非法规项目文件；非高毒项目自动排除《高毒物品目录》。"""
        regs_normal = self.repo.select_applicable_regulations(
            has_toxic_chemicals=True, has_highly_toxic=False, has_hazchem=True
        )
        names_normal = {r.name for r in regs_normal}
        self.assertIn("中华人民共和国职业病防治法", names_normal)
        self.assertNotIn("高毒物品目录", names_normal)

        regs_ht = self.repo.select_applicable_regulations(
            has_toxic_chemicals=True, has_highly_toxic=True, has_hazchem=True
        )
        names_ht = {r.name for r in regs_ht}
        self.assertTrue(any("高毒物品" in n for n in names_ht))

        # 验证法规库零失效旧文号、零错别字且严格按『法律 -> 行政法规 -> 部门规章 -> 地方法规』分层排序
        citations_blob = "\n".join(r.citation_text for r in regs_ht)
        self.assertIn("国卫职健发〔2024〕39号", citations_blob)
        self.assertNotIn("2013）48号", citations_blob)
        self.assertNotIn("2007〕第69号", citations_blob)
        self.assertNotIn("应急顶案", citations_blob)
        self.assertNotIn("www.zybwhsb.com", citations_blob)
        self.assertEqual(regs_ht[0].name, "中华人民共和国职业病防治法")

    def test_gbz188_surveillance_rules_have_zero_pdf_artifacts_and_cover_physical_dust(self) -> None:
        """GBZ 188—2025 监护表必须彻底清除『1 年。 5.』、『同5.X.1.1』及截断尾巴，并覆盖噪声/高温/粉尘/氟化物/酸雾。"""
        bad_rows = self.repo._conn.execute(
            "SELECT id, factor, cycle, target_disease, must_items FROM surveillance_rule "
            "WHERE cycle LIKE '% 5.%' OR target_disease LIKE '%同5.%' OR target_disease LIKE '%检查内容%' "
            "OR must_items LIKE '%、' OR must_items LIKE '%胸部X射线摄'"
        ).fetchall()
        self.assertEqual(len(bad_rows), 0, f"surveillance_rule 残留未清洗 PDF 碎片: {[dict(r) for r in bad_rows[:5]]}")

        for factor in ("噪声", "高温", "其他粉尘", "氟及其化合物（不含氟化氢）", "马来酸酐", "二甲苯（全部异构体）"):
            rules = self.repo.lookup_health_surveillance(factor)
            self.assertTrue(rules, f"{factor} 应命中 GBZ 188—2025 具体监护规则而非泛化总则")


if __name__ == "__main__":
    unittest.main()
