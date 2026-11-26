"""Opus 5.5 外部盲审 D1/D2/D4 根治验收测试套件 (`test_opus_cure_ingestion.py`)。

逐条验证多源收资原件细账保真、现状不符合项与以新带老工程提取、类比工作日写实与特征危害隔离保真、
地址去重防截断、设备假默认值清零与真实温压回填、应急台账去消防与洗眼器/六氟灵聚合、
公辅与防护设施 OCR 碎句清洗、三同时时间线及辅助用室实况提取。
"""
from __future__ import annotations

import re
import unittest

from ehs_eval.config import CORPUS_DIR, PROJECT_ROOT, RAW_PROJECTS_DIR
from ehs_eval.domain import AssetChangeKind
from ehs_eval.ingestion import PreEvalReverseCleaner, RawProjectPackIngestor
from ehs_eval.ingestion.raw_pack_ingestor import _clean_plant_location
from ehs_eval.knowledge import StandardsRepository


class TestOpusCureIngestion(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.ingestor = RawProjectPackIngestor(cls.kb)
        cls.cleaner = PreEvalReverseCleaner(cls.kb)
        cls.g_cx = cls.ingestor.ingest_directory(
            RAW_PROJECTS_DIR / "changxing_resin", project_id="changxing_resin"
        )
        cls.g_xt = cls.ingestor.ingest_directory(
            RAW_PROJECTS_DIR / "xintai_fluoride", project_id="xintai_fluoride"
        )
        cls.g_dp, _ = cls.cleaner.clean_report(
            CORPUS_DIR / "pre_eval" / "示例自动化制造有限公司  新建项目 职业卫生预评（备案稿）.docx",
            project_id="dingpei_automation",
        )
        cls.g_bs, _ = cls.cleaner.clean_report(
            CORPUS_DIR / "pre_eval" / "示例胶粘剂D--职业卫生预评（备案稿）0510.docx",
            project_id="bostik_adhesive",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def test_01_address_truncation_bug_cured(self) -> None:
        """根治『江苏省常熟经济技术开发区』被误截断为『济技术开发区』的正则缺陷。"""
        for raw_addr, expected in [
            (
                "江苏省常熟经济技术开发区兴港路15-9号",
                "江苏省常熟经济技术开发区兴港路15-9号",
            ),
            (
                "江苏省常熟市经济开发区兴港路15-9号",
                "江苏省常熟市经济开发区兴港路15-9号",
            ),
            (
                "江苏省:苏州市_常熟经济技术开发区江苏省常熟经济开发区沿江工业区兴港路15号",
                "江苏省常熟经济技术开发区沿江工业区兴港路15号",
            ),
        ]:
            cleaned = _clean_plant_location(raw_addr)
            self.assertEqual(cleaned, expected)
            self.assertFalse(cleaned.startswith("济技术开发区"), f"地址被误截断: {cleaned}")

        for g in (self.g_cx, self.g_xt, self.g_dp, self.g_bs):
            loc = g.enterprise.plant_location.value or ""
            self.assertTrue(loc, f"{g.project_id} 厂址为空")
            self.assertNotIn("济技术开发区", loc.lstrip("江苏省常熟市经济技术开发区")[:0] + ("济技术开发区" if loc.startswith("济技术") else ""))
            self.assertFalse(loc.startswith("济技术"), f"{g.project_id} 地址开头误截断: {loc}")

    def test_02_zero_fake_equipment_placeholders_and_true_conditions_preserved(self) -> None:
        """严禁硬填『常温常压』『不锈钢/碳钢衬塑』『标准合规配置』；工序写明真实温压时提取真实值。"""
        fake_tokens = ("常温常压", "不锈钢/碳钢衬塑", "标准合规配置")
        for g in (self.g_cx, self.g_xt, self.g_dp, self.g_bs):
            for eq in g.equipment:
                blob = " | ".join(
                    str(x)
                    for x in (
                        eq.specification,
                        eq.construction_material,
                        eq.operating_temp_c,
                        eq.operating_pressure_mpa,
                    )
                    if x is not None
                )
                for bad in fake_tokens:
                    self.assertNotIn(bad, blob, f"{g.project_id} 设备 {eq.name} 残留虚假占位词 {bad}: {blob}")
                # 严禁将章节号如『4.2.1 设备布局调查』混入设备所属车间列
                if eq.workshop_or_line:
                    self.assertIsNone(
                        re.search(r"\d+\.\d+", eq.workshop_or_line),
                        f"{g.project_id} 设备 {eq.name} 车间列混入章节号: {eq.workshop_or_line}",
                    )

        # 示例制造C挤出线/原料试验机必须回填正文真实 190℃，而千分尺/电子秤保持 None
        dp_ext = [e for e in self.g_dp.equipment if "挤出" in e.name]
        self.assertTrue(dp_ext)
        self.assertTrue(any("190" in (e.operating_temp_c or "") for e in dp_ext))
        for gauge_nm in ("千分尺", "电子秤"):
            g_eq = next(e for e in self.g_dp.equipment if e.name == gauge_nm)
            self.assertIsNone(g_eq.operating_temp_c)
            self.assertIsNone(g_eq.operating_pressure_mpa)
            self.assertIsNone(g_eq.construction_material)

        # 示例胶粘剂D搅拌反应釜提取真实温压（70~160℃ / 90~140℃、真空/微正压），叉车/升降车/电子秤保持 None
        bs_reactors = [e for e in self.g_bs.equipment if "搅拌釜" in e.name or "反应釜" in e.name]
        self.assertTrue(bs_reactors)
        self.assertTrue(any(e.operating_temp_c and ("160" in e.operating_temp_c or "140" in e.operating_temp_c) for e in bs_reactors))
        self.assertTrue(any(e.operating_pressure_mpa and ("真空" in e.operating_pressure_mpa or "0.06" in e.operating_pressure_mpa) for e in bs_reactors))
        for non_th in ("叉车", "升降车", "电子秤"):
            nt_eq = next(e for e in self.g_bs.equipment if e.name == non_th)
            self.assertIsNone(nt_eq.operating_temp_c)
            self.assertIsNone(nt_eq.operating_pressure_mpa)

    def test_03_changxing_pack_scope_tanks_materials_emergency_and_findings(self) -> None:
        """示例化工A收资包：不利用现有生产设备、新增100m³新戊二醇储罐、邻苯二甲酸酐去重、过滤消防与口语备注、现状缺陷提取。"""
        g = self.g_cx
        new_eq = [e for e in g.equipment if e.change_kind == AssetChangeKind.NEWLY_BUILT]
        old_eq = [e for e in g.equipment if e.change_kind == AssetChangeKind.RELIED_EXISTING]
        # 27 台套表列新设备 + 1 台可研新增 100m³ 新戊二醇储罐 = 28 台套；老厂 182 台生产设备绝不混入本项目设备表
        self.assertEqual(len(new_eq), 28)
        self.assertTrue(any("新戊二醇储罐" in e.name and "100" in (e.specification or e.name) for e in new_eq))
        self.assertLess(len(old_eq), 35)
        self.assertFalse(any("反应釜" in e.name for e in old_eq))
        self.assertIn("182", g.enterprise.existing_plant.existing_equipment_summary or "")

        # 产品三本账完整保留（改扩建前 / 本次增减 / 建成后全厂）
        up_prods = [p for p in g.products if "不饱和聚酯树脂" in p.name]
        self.assertTrue(up_prods)
        self.assertIsNotNone(up_prods[0].capacity_before)
        self.assertIsNotNone(up_prods[0].capacity_delta)
        self.assertIsNotNone(up_prods[0].capacity_after)

        # 邻苯二甲酸酐同名同牌号（3403.82 t/a）严格去重为 1 条
        pa_items = [m for m in g.materials if m.name == "邻苯二甲酸酐"]
        self.assertEqual(len(pa_items), 1)

        # 应急物资过滤纯消防器材、清洗口语括号备注、保留真实洗眼器清单
        em_names = " | ".join(e.item_name for e in g.emergency_configs)
        em_locs = " | ".join(e.location or "" for e in g.emergency_configs)
        for fire_kw in ("灭火器", "消火栓", "感烟", "烟感", "消防沙"):
            self.assertNotIn(fire_kw, em_names)
        self.assertNotIn("黄色大桶", em_names + em_locs)
        self.assertNotIn("？", em_locs)
        self.assertTrue(any("洗眼器" in e.item_name for e in g.emergency_configs))

        # 公辅与防护设施无折标煤注脚、同点位同型号无重复行
        for u in g.utilities:
            self.assertNotIn("折标系数", u.description)
        pf_keys = [(pf.served_locations_or_equipment, pf.name, pf.technical_params) for pf in g.protection_facilities]
        self.assertEqual(len(pf_keys), len(set(pf_keys)))

        # 现状不符合项/遗留问题提取（配电房照度不符合、淋浴喷头仅 2 个、警示标识与高毒单独培训）与可研厂房加固改造措施
        nc_blob = " ； ".join(g.enterprise.existing_plant.non_compliance_findings)
        self.assertIn("照度", nc_blob)
        self.assertIn("淋浴", nc_blob)
        self.assertIn("警示标识", nc_blob)
        cx_retro_blob = " ； ".join(g.enterprise.existing_plant.retrofitting_measures)
        self.assertIn("加固", cx_retro_blob)

    def test_04_xintai_pack_31_tank_farm_3_ledger_hexafos_hazards_and_retrofit(self) -> None:
        """示例材料B收资包：31-戊类罐区与拼接修复、物料三本账、六氟灵 2+1+1=4瓶含楼层、真实接触危害、以新带老措施。"""
        g = self.g_xt
        bld_names = " | ".join(b.name for b in g.buildings)
        self.assertIn("31-戊类罐区", bld_names)
        self.assertIn("20-副产品酸罐区", bld_names)
        self.assertFalse(any(b.name == "罐区" for b in g.buildings))

        unit_names = " | ".join(u.name for u in g.evaluation_units)
        self.assertIn("31-戊类罐区", unit_names)

        # 原辅料三本账说明写入 volatility_note / packaging_and_transport
        caco3 = next(m for m in g.materials if m.name == "碳酸钙")
        ledger_blob = f"{caco3.volatility_note or ''} {caco3.packaging_and_transport or ''}"
        self.assertIn("66155.125", ledger_blob)
        self.assertIn("87583.25", ledger_blob)

        # 六氟灵按各车间加总为 4 瓶（2+1+1）并保留具体车间楼层位置
        hexafos = [e for e in g.emergency_configs if "六氟灵" in e.item_name]
        self.assertEqual(len(hexafos), 1)
        self.assertIn("4瓶", str(hexafos[0].quantity))
        self.assertIn("综合车间一", hexafos[0].location or "")
        self.assertIn("2 楼", hexafos[0].location or "")
        self.assertIn("综合车间二", hexafos[0].location or "")
        self.assertIn("卸车室", hexafos[0].location or "")

        # 岗位表保留真实接触危害因素（氯化氢、五氯化磷、五氟化磷、氟化锂、六氟磷酸锂），且剔除已取消产线的二氧化钛/二氧化锆
        post_haz_map = {f"{p.department_or_workshop}-{p.post_name}": set(p.declared_hazards) for p in g.workforce_posts}
        all_post_haz = {h for s in post_haz_map.values() for h in s}
        for must_h in ("氯化氢", "五氯化磷", "五氟化磷", "氟化锂", "六氟磷酸锂"):
            self.assertIn(must_h, all_post_haz, f"岗位表丢失真实危害因素: {must_h}")
        for cancelled_h in ("二氧化钛粉尘", "二氧化锆"):
            self.assertNotIn(cancelled_h, all_post_haz)

        # 防护设施表 6 遍重复截断残句去重校验
        xt_pf_descs = [pf.technical_params or pf.name for pf in g.protection_facilities]
        self.assertEqual(len(xt_pf_descs), len(set(xt_pf_descs)))

        # 现状不符合项（最小风频上风侧未满足、未签医疗救援协议、洗桶噪声超标、体检率不足）与可研真实以新带老工程措施
        ep = g.enterprise.existing_plant
        nc_blob = " ； ".join(ep.non_compliance_findings)
        retro_blob = " ； ".join(ep.retrofitting_measures)
        self.assertIn("最小频率风向", nc_blob)
        self.assertIn("协议", nc_blob)
        self.assertIn("超标", nc_blob)
        self.assertIn("装载机", retro_blob)
        self.assertIn("行车", retro_blob)
        self.assertIn("挖深", retro_blob)
        self.assertNotIn("J2，类别", retro_blob)

    def test_05_dingpei_reverse_clean_analogous_monitoring_lease_and_bath_gap(self) -> None:
        """示例制造C逆向清洗：类比2行真实写实、POM/PA裂解甲醛/氨保真、22万元不串列、噪声LAeq/接触时间与高温时间率、租赁厂房与未设浴室。"""
        g = self.g_dp
        ab = g.analogous_benchmark
        self.assertIsNotNone(ab)
        # 严禁将『22万元』防护经费串入防护设施行
        self.assertNotIn("22万元", ab.protection_facilities_summary or "")
        self.assertIn("活性炭", ab.protection_facilities_summary or "")

        # 类比工作日写实完整保留 2 行（烘料岗位 2人 3h/d、注塑岗位 23人 10h/d）及甲醛/氨特征危害
        self.assertEqual(len(ab.workday_survey_rows), 2)
        ws_blob = " | ".join(" ".join(r) for r in ab.workday_survey_rows)
        self.assertIn("烘料岗位", ws_blob)
        self.assertIn("23", ws_blob)
        self.assertIn("3h", ws_blob)
        self.assertIn("10h", ws_blob)
        self.assertIn("甲醛", ab.analogous_hazards_text or "")
        self.assertIn("氨", ab.analogous_hazards_text or "")

        # 噪声与高温检测表保真：车间列绝不是日期、无重复行、完整保留 LAeq / 接触时间 / 接触时间率
        recs = g.monitoring_datasets[0].records
        self.assertEqual(len(recs), 45)  # 噪声 27 条 + 高温 18 条
        for r in recs:
            self.assertIsNone(
                re.match(r"^\d{4}[/.-]\d{1,2}", r.workshop_or_area),
                f"检测表把日期误填入车间列: {r.workshop_or_area}",
            )
            self.assertIsNotNone(r.sampling_date)
            self.assertIsNone(r.source_judgment)
        noise_recs = [r for r in recs if r.factor_name_raw == "噪声"]
        heat_recs = [r for r in recs if r.factor_name_raw == "高温"]
        self.assertEqual(len(noise_recs), 27)
        self.assertEqual(len(heat_recs), 18)
        self.assertTrue(any(r.exposure_hours_per_day == 3.0 and r.laeq_text == "81.2" and "6#烘料机旁" in (r.sampling_point or "") for r in noise_recs))
        self.assertTrue(any(r.exposure_hours_per_day == 7.0 and r.laeq_text == "72.2" and "辅助岗位旁" in (r.sampling_point or "") for r in noise_recs))
        self.assertTrue(any(r.exposure_time_rate_pct == 50.0 for r in heat_recs))
        self.assertTrue(any(r.exposure_time_rate_pct == 100.0 for r in heat_recs))
        # 验证无完全重复的 (post_name, sampling_point, factor_name_raw)
        keys = [(r.post_name, r.sampling_point, r.factor_name_raw) for r in recs]
        self.assertEqual(len(keys), len(set(keys)))

        # 租赁已建工业厂房、年工作300天、6000m³/h+15m排气筒、更衣室恢复及未设员工浴室提示
        self.assertIn("租赁", g.enterprise.construction_mode_summary or "")
        self.assertIn("不涉及新建", g.enterprise.construction_mode_summary or "")
        self.assertEqual(g.work_shifts[0].annual_work_days, 300)
        pf_blob = " ； ".join(f"{pf.name} {pf.technical_params or ''}" for pf in g.protection_facilities)
        self.assertIn("6000", pf_blob)
        self.assertIn("15米", pf_blob)
        aux_types = {a.room_type for a in g.auxiliary_facilities}
        self.assertIn("更衣室", aux_types)
        self.assertIn("未设", g.enterprise.auxiliary_rooms_note or "")
        self.assertIn("浴室", g.enterprise.auxiliary_rooms_note or "")

    def test_06_bostik_reverse_clean_14_survey_rows_subpack_margins_and_timeline(self) -> None:
        """示例胶粘剂D逆向清洗：14行写实、22台洗眼器/2套SCBA/风机36000×7、112万不串列、洁净室分包装与升降车电子秤、风量余量、三同时历史。"""
        g = self.g_bs
        ab = g.analogous_benchmark
        self.assertIsNotNone(ab)
        self.assertNotIn("112万元", ab.protection_facilities_summary or "")
        self.assertEqual(len(ab.workday_survey_rows), 14)
        ws_blob = " | ".join(" ".join(r) for r in ab.workday_survey_rows)
        self.assertIn("HMPUR分包装工段", ws_blob)
        self.assertIn("10h", ws_blob)
        self.assertIn("冲淋洗眼器共22台", ab.emergency_and_vent_summary or "")
        self.assertIn("SCBA", ab.emergency_and_vent_summary or "")
        self.assertIn("36000m³/h×7台", ab.emergency_and_vent_summary or "")

        # 工艺保真：投料工序为升降车+电子秤人工投料（绝不臆造管道泵送），且独立拆分出洁净房『分包装』工序
        steps_by_name = {s.name: s for s in g.process_lines[0].steps}
        self.assertIn("投料", steps_by_name)
        self.assertIn("分包装", steps_by_name)
        self.assertIn("升降车", steps_by_name["投料"].worker_operation_mode or "")
        self.assertIn("电子秤", steps_by_name["投料"].worker_operation_mode or "")
        self.assertIn("针筒", steps_by_name["分包装"].description)
        self.assertIn("手套箱", steps_by_name["分包装"].description)

        # 依托现有环保设施风量余量核算（1350/1000/200 与 5528/3272/2000）及新增一级冷凝+二级活性炭→DA011
        ep = g.enterprise.existing_plant
        margins_blob = " ； ".join(ep.relied_capacity_margins)
        self.assertIn("1350", margins_blob)
        self.assertIn("1000", margins_blob)
        self.assertIn("200", margins_blob)
        self.assertIn("5528", margins_blob)
        self.assertIn("3272", margins_blob)
        self.assertIn("2000", margins_blob)
        pf_blob = " ； ".join(f"{pf.name} {pf.technical_params or ''}" for pf in g.protection_facilities)
        self.assertIn("一级冷凝", pf_blob)
        self.assertIn("DA011", pf_blob)

        # 应急物资绝不把『有效期内』填入数量列，且包含依托的冲淋洗眼器与正压式空气呼吸器
        for em in g.emergency_configs:
            self.assertNotIn("有效期", str(em.quantity or ""))
        em_names = " | ".join(e.item_name for e in g.emergency_configs)
        self.assertIn("冲淋洗眼器", em_names)
        self.assertIn("呼吸器", em_names)

        # 历史三同时履行时间线真实提取（2009年10月...2013年3月...2022年6月），绝不是章节号『5.1.4』！
        hist = ep.three_simultaneities_history or ""
        self.assertNotIn("5.1.4", hist)
        self.assertIn("2009年10月", hist)
        self.assertIn("2013年3月", hist)
        self.assertIn("2022年6月", hist)

        # 现有企业辅助用室（浴室、更衣室每人1个更衣柜、盥洗室、休息室、食堂）保真提取
        aux_types = {a.room_type for a in g.auxiliary_facilities}
        for must_room in ("浴室", "更衣室", "盥洗室", "休息室"):
            self.assertIn(must_room, aux_types)
        self.assertIn("每人设置1个", ep.auxiliary_rooms_summary or "")


if __name__ == "__main__":
    unittest.main()
