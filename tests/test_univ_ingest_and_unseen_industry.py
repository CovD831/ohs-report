"""100% 跨行业通用深层收资抽取与未见异构行业盲测验证套件 (`test_univ_ingest_and_unseen_industry.py`)。

验证范围：
1. 零过拟合静态防线：专属 5 个模块源码中严禁出现任何特定企业名、特定园区/电网热力名硬编码；
2. 既有 4 套标杆项目深层抽取跃升：反应方程式/物理机理、温压窗口、气相副产物、多产线自动拆分、
   9 大类公辅及环保工程 (`graph.utilities`)、厂界四至与总平面相对方位 (`spatial_layout_notes`)、评价单元 100% 覆盖闭合；
3. 跨行业未见样本盲测（零针对性调优）：
   - 动力锂离子电池制造：《1、示例新能源E（银河基地）职业卫生预评（备案稿）0818.docx》
   - 机械制造与增材砂型：《示例企业H  职业卫生预评（备案稿）.docx》
   - 有机硅改性多产线：《示例企业F预评-（备案稿）.docx》
   断言项目概况、产品/物料、设备、真实岗位、多产线与反应/物理机理、公辅工程、四至及空间布局均通用提取且零答案泄露；
4. `project_graph.audit_integrity()` 公辅/储运/建筑覆盖闭合与空置孤儿单元精准告警；
5. `vision_extractor` 空间提示词增强与 `upload_sniffer` 将 `VisionDiagramResult.measured_spacings` 合入 `spatial_layout_notes`；
6. 测试全程在内存与临时目录运行，严禁改写 `data/workspace/projects/*.graph.json` 正式落盘文件。
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path

from ehs_eval.config import CORPUS_DIR, PROJECT_ROOT, RAW_PROJECTS_DIR, WORKSPACE_DIR
from ehs_eval.domain import (
    AssetChangeKind,
    BuildingFacility,
    CanonicalProjectGraph,
    CollectionCategory,
    EnterpriseProfile,
    EvaluationUnit,
    ExistingPlantState,
    ProjectNature,
    ProtectionFacility,
    PublicUtilityItem,
    SourceRef,
    TracedValue,
    WorkforcePost,
)
from ehs_eval.ingestion import PreEvalReverseCleaner, RawProjectPackIngestor
from ehs_eval.ingestion.upload_sniffer import FlexibleUploadIngestor
from ehs_eval.ingestion.vision_extractor import (
    VisionDiagramResult,
    _VISION_SYSTEM_PROMPT,
    _VISION_USER_PROMPT,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.llm.client import MockLLMClient

# 1x1 透明 PNG 用于测试多模态识图合并链路
_TINY_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


PROJECTS_WORKSPACE_DIR = WORKSPACE_DIR / "projects"
SRC_DIR = PROJECT_ROOT / "src"


def _snapshot_workspace_graphs() -> dict[str, str]:
    if not PROJECTS_WORKSPACE_DIR.exists():
        return {}
    snap: dict[str, str] = {}
    for p in sorted(PROJECTS_WORKSPACE_DIR.glob("*.graph.json")):
        snap[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snap


class TestUniversalIngestAndUnseenIndustry(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._workspace_before = _snapshot_workspace_graphs()
        cls.kb = StandardsRepository()
        cls.ingestor = RawProjectPackIngestor(cls.kb)
        cls.cleaner = PreEvalReverseCleaner(cls.kb)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()
        after = _snapshot_workspace_graphs()
        if after != cls._workspace_before:
            raise AssertionError(
                f"严禁在测试中改写 data/workspace/projects/*.graph.json！变更前后快照不一致: "
                f"before={cls._workspace_before}, after={after}"
            )

    def test_zero_company_or_park_hardcoding_in_owned_files(self) -> None:
        """第一铁律静态守护：5 个专属源码文件中严禁出现任何特定企业名或地域园区硬编码。"""
        owned_files = [
            SRC_DIR / "ehs_eval" / "ingestion" / "raw_pack_ingestor.py",
            SRC_DIR / "ehs_eval" / "ingestion" / "reverse_cleaner.py",
            SRC_DIR / "ehs_eval" / "ingestion" / "vision_extractor.py",
            SRC_DIR / "ehs_eval" / "ingestion" / "upload_sniffer.py",
            SRC_DIR / "ehs_eval" / "domain" / "project_graph.py",
        ]
        forbidden_re = re.compile(
            r"示例化工A|示例材料B|示例制造C|示例胶粘剂D|示例新能源E|示例企业H|示例企业F|示例企业I|示例企业G|华东电网|滨江热力|常卫职验字"
        )
        violations: list[str] = []
        for path in owned_files:
            self.assertTrue(path.exists(), f"专属文件缺失: {path}")
            for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                m = forbidden_re.search(line)
                if m:
                    violations.append(f"{path.name}:{line_no} 命中禁用特判词『{m.group(0)}』 -> {line.strip()}")
        self.assertEqual(violations, [], f"发现违反 100% 通用性铁律的硬编码:\n" + "\n".join(violations))

    def test_changxing_resin_deep_chemistry_utilities_spatial_and_coverage(self) -> None:
        """合成树脂扩建收资包：缩聚反应机理+温压窗口+缩合水副产物、9大公辅、四至与空间方位、单元10/10全覆盖。"""
        g = self.ingestor.ingest_directory(
            RAW_PROJECTS_DIR / "changxing_resin", project_id="changxing_resin"
        )

        # 1. 工艺步骤、反应机理、温压窗口与气相副产物
        self.assertEqual(len(g.process_lines), 1)
        steps = g.process_lines[0].steps
        self.assertEqual([s.name for s in steps], ["反应釜入料", "升温恒温", "稀释与调整", "过滤和成品储运"])
        mechs_blob = " ".join(s.reaction_equation_or_mechanism or "" for s in steps)
        conds_blob = " ".join(s.operating_conditions or "" for s in steps)
        byps_all = [b for s in steps for b in s.intermediate_or_byproducts]
        self.assertIn("缩聚反应", mechs_blob)
        self.assertIn("190～240℃", conds_blob)
        self.assertIn("抽真空", conds_blob)
        self.assertIn("反应缩合水", byps_all)
        # 严禁将投料原辅料误识别为副产物
        self.assertNotIn("邻苯二甲酸酐", byps_all)

        # 2. 公用辅助及环保治理工程 (utilities)
        self.assertGreaterEqual(len(g.utilities), 7)
        util_types_blob = " | ".join(u.system_type for u in g.utilities)
        for must_kw in ("给排水", "供配电", "供热", "空压制氮与制冷", "废气", "废水", "固废及危废"):
            self.assertIn(must_kw, util_types_blob)
        util_chems = {c for u in g.utilities for c in u.involved_chemicals_or_fuels}
        self.assertTrue({"柴油", "导热油", "氮气"} <= util_chems, f"公辅介质提取不全: {util_chems}")
        self.assertTrue(any(u.change_kind == AssetChangeKind.RETROFITTED for u in g.utilities))
        self.assertTrue(any(u.change_kind == AssetChangeKind.RELIED_EXISTING for u in g.utilities))
        self.assertTrue(any(u.key_parameters and "2000kVA" in u.key_parameters for u in g.utilities))

        # 3. 厂界四至邻接与总平面空间方位实证
        se = g.site_env
        self.assertIn("力菱", se.east_adjacent or "")
        self.assertIn("万福路", se.south_adjacent or "")
        self.assertIn("示例化工A", se.west_adjacent or "")
        self.assertIn("兴港路", se.north_adjacent or "")
        self.assertGreaterEqual(len(se.spatial_layout_notes), 3)
        notes_blob = " ".join(se.spatial_layout_notes)
        self.assertIn("办公楼", notes_blob)
        self.assertIn("最小频率风向", notes_blob)

        # 4. 评价单元覆盖闭合：10/10 覆盖，零 UNCOVERED_EVALUATION_UNIT 误报
        audit = g.audit_integrity()
        self.assertTrue(audit.is_clean, f"图谱审计未通过: {audit.issues}")
        self.assertEqual(audit.covered_unit_count, audit.in_scope_unit_count)
        self.assertFalse(any(i.code == "UNCOVERED_EVALUATION_UNIT" for i in audit.issues))

    def test_xintai_fluoride_multiline_equations_utilities_and_coverage(self) -> None:
        """无机氟盐技改收资包：3条独立产线拆分、化学反应方程式、气相副产物、周边环境表四至与26/26单元全覆盖。"""
        g = self.ingestor.ingest_directory(
            RAW_PROJECTS_DIR / "xintai_fluoride", project_id="xintai_fluoride"
        )

        # 1. 多产线通用拆分 + 化学方程式 + 温压窗口 + 气相副产物
        self.assertGreaterEqual(len(g.process_lines), 3)
        line_names = " | ".join(pl.name for pl in g.process_lines)
        for expected_ln in ("氢氟酸", "氯化钙", "氟化盐"):
            self.assertIn(expected_ln, line_names)

        all_steps = [st for pl in g.process_lines for st in pl.steps]
        mechs_blob = " ； ".join(st.reaction_equation_or_mechanism or "" for st in all_steps)
        conds_blob = " ； ".join(st.operating_conditions or "" for st in all_steps)
        byps_set = {b for st in all_steps for b in st.intermediate_or_byproducts}
        self.assertIn("CaCO3+2HCl", mechs_blob.replace(" ", ""))
        self.assertIn("Na2B4O7+4KCl+16HF", mechs_blob.replace(" ", ""))
        self.assertIn("70℃~100℃", conds_blob)
        self.assertIn("常压", conds_blob)
        self.assertIn("二氧化碳", byps_set)
        self.assertIn("氯化氢", byps_set)

        # 2. 公辅工程与新建罐区参数提取
        self.assertGreaterEqual(len(g.utilities), 7)
        tank_utils = [u for u in g.utilities if "储罐" in u.system_type]
        self.assertTrue(tank_utils)
        self.assertEqual(tank_utils[0].change_kind, AssetChangeKind.NEWLY_BUILT)
        self.assertIn("200m3", tank_utils[0].key_parameters or "")

        # 3. 周边环境表提取四至邻接与总平面空间布局
        se = g.site_env
        self.assertIn("空地", se.east_adjacent or "")
        self.assertIn("海丰路", se.south_adjacent or "")
        self.assertIn("新特化工", se.west_adjacent or "")
        self.assertIn("热电", se.north_adjacent or "")
        self.assertGreaterEqual(len(se.spatial_layout_notes), 1)

        # 4. 26 个在围评价单元（含罐区、仓库、水洗塔、分析室、公辅）100% 覆盖闭合
        audit = g.audit_integrity()
        self.assertTrue(audit.is_clean, f"图谱审计未通过: {audit.issues}")
        self.assertEqual(audit.in_scope_unit_count, 26)
        self.assertEqual(audit.covered_unit_count, 26)
        self.assertEqual(audit.issues, [])

    def test_dingpei_and_bostik_reverse_clean_deep_extraction(self) -> None:
        """示例制造C与示例胶粘剂D逆向清洗：物理挤出/聚氨酯聚合机理、公辅工程、四至及空间方位、零评价结论泄露。"""
        g_dp, _ = self.cleaner.clean_report(
            CORPUS_DIR / "pre_eval" / "示例自动化制造有限公司  新建项目 职业卫生预评（备案稿）.docx",
            project_id="dingpei_automation",
        )
        self.assertEqual(len(g_dp.process_lines), 1)
        dp_mechs = " ".join(s.reaction_equation_or_mechanism or "" for s in g_dp.process_lines[0].steps)
        dp_conds = " ".join(s.operating_conditions or "" for s in g_dp.process_lines[0].steps)
        self.assertIn("热熔塑化挤出", dp_mechs)
        self.assertIn("190℃", dp_conds)
        self.assertGreaterEqual(len(g_dp.utilities), 7)
        self.assertTrue(any("6000m3/h" in (u.key_parameters or "") for u in g_dp.utilities))
        self.assertIn("锐美德", g_dp.site_env.east_adjacent or "")
        self.assertIn("安泰空气", g_dp.site_env.south_adjacent or "")
        self.assertIn("搏益医疗", g_dp.site_env.west_adjacent or "")
        self.assertIn("鼎优塑胶", g_dp.site_env.north_adjacent or "")
        self.assertGreaterEqual(len(g_dp.site_env.spatial_layout_notes), 2)
        self.assertEqual(g_dp.audit_integrity().issues, [])

        g_bs, _ = self.cleaner.clean_report(
            CORPUS_DIR / "pre_eval" / "示例胶粘剂D--职业卫生预评（备案稿）0510.docx",
            project_id="bostik_adhesive",
        )
        self.assertEqual(len(g_bs.process_lines), 1)
        bs_steps_by_name = {s.name: s for s in g_bs.process_lines[0].steps}
        self.assertIn("反应", bs_steps_by_name)
        self.assertIn("聚合反应", bs_steps_by_name["反应"].reaction_equation_or_mechanism or "")
        self.assertIn("90～140℃", bs_steps_by_name["反应"].operating_conditions or "")
        # 确保『溶化成小块』不会误触发锂电『化成』机理
        if "除水" in bs_steps_by_name:
            self.assertNotIn("化成", bs_steps_by_name["除水"].reaction_equation_or_mechanism or "")
        self.assertGreaterEqual(len(g_bs.utilities), 7)
        self.assertIn("长春路", g_bs.site_env.east_adjacent or "")
        self.assertIn("万福路", g_bs.site_env.south_adjacent or "")
        self.assertIn("裕博", g_bs.site_env.west_adjacent or "")
        self.assertIn("兴港路", g_bs.site_env.north_adjacent or "")
        self.assertGreaterEqual(len(g_bs.site_env.spatial_layout_notes), 2)
        for u in [*g_dp.utilities, *g_bs.utilities]:
            self.assertNotIn("符合《", u.description)
            self.assertNotIn("满足GBZ", u.description)
        self.assertEqual(g_bs.audit_integrity().issues, [])

    def test_unseen_lithium_battery_zhengli_blind_test(self) -> None:
        """未见异构行业盲测①（动力锂电池制造）：示例新能源E银河基地预评报告通用深层抽取与零答案泄露。"""
        docx_path = CORPUS_DIR / "pre_eval" / "1、示例新能源E（银河基地）职业卫生预评（备案稿）0818.docx"
        g, gt = self.cleaner.clean_report(docx_path, project_id="blind_zhengli_battery")

        # 1. 项目概况与行业分类（严禁误抓评价机构名，精准识别[C3841]与GWh产能）
        self.assertEqual(g.enterprise.company_name.value, "江苏示例新能源E电池技术有限公司")
        self.assertNotIn("久安", g.enterprise.company_name.value)
        self.assertEqual(g.project_nature, ProjectNature.NEW)
        self.assertEqual(g.enterprise.industry_code.value, "C3841")
        self.assertIn("锂离子电池", g.enterprise.industry_name.value)
        self.assertEqual(g.enterprise.risk_level.value, "严重")
        self.assertAlmostEqual(g.total_investment_wan.value, 200000.0)
        self.assertAlmostEqual(g.ehs_investment_wan.value, 500.0)
        self.assertTrue(
            any("锂离子电池" in p.name and p.capacity_after == 6.0 and "GWh" in p.unit for p in g.products),
            f"GWh 产品产能提取异常: {[(p.name, p.capacity_after, p.unit) for p in g.products]}",
        )

        # 2. 原辅物料、生产设备与 1610 人真实岗位（严禁把首列合计行算入导致翻倍至 3220）
        self.assertGreaterEqual(len(g.materials), 30)
        mat_blob = " ".join(m.name for m in g.materials)
        for must_mat in ("磷酸铁锂", "镍钴锰酸锂", "PVDF", "NMP"):
            self.assertIn(must_mat, mat_blob)
        self.assertGreaterEqual(len(g.equipment), 150)

        self.assertEqual(g.project_headcount_total.value, 1610)
        self.assertEqual(len(g.workforce_posts), 16)
        self.assertEqual(sum(p.headcount_total for p in g.workforce_posts), 1610)
        self.assertTrue(any(s.hours_per_shift == 12.0 for s in g.work_shifts))

        # 3. 锂电涂布烘干相变机理、温压窗口与 NMP 挥发物
        self.assertEqual(len(g.process_lines), 1)
        steps_by_name = {s.name: s for s in g.process_lines[0].steps}
        self.assertIn("配料", steps_by_name)
        self.assertIn("涂布", steps_by_name)
        self.assertIn("110℃", steps_by_name["配料"].operating_conditions or "")
        self.assertIn("涂布", steps_by_name["涂布"].reaction_equation_or_mechanism or "")
        self.assertIn("105-120℃", steps_by_name["涂布"].operating_conditions or "")
        self.assertIn("N-甲基吡咯烷酮", steps_by_name["涂布"].intermediate_or_byproducts)

        # 4. 公辅工程（20kV变电站、45t/d废水处理站、NMP废气回收等）与厂界四至/空间方位
        self.assertGreaterEqual(len(g.utilities), 6)
        util_params_blob = " ； ".join(u.key_parameters or "" for u in g.utilities)
        self.assertIn("20kV", util_params_blob)
        self.assertIn("45t/d", util_params_blob)
        se = g.site_env
        self.assertIn("银河路", se.east_adjacent or "")
        self.assertIn("久隆路", se.south_adjacent or "")
        self.assertIn("祥和环保", se.west_adjacent or "")
        self.assertIn("香园路", se.north_adjacent or "")
        self.assertGreaterEqual(len(se.spatial_layout_notes), 4)

        # 5. 图谱自洽与严格零答案泄露断言
        audit = g.audit_integrity()
        self.assertTrue(audit.is_clean, f"示例新能源E盲测图谱自洽异常: {audit.issues}")
        self.assertEqual(audit.issues, [])
        self.assertTrue(all(len(p.declared_hazards) == 0 for p in g.workforce_posts))
        for ds in g.monitoring_datasets:
            for rec in ds.records:
                self.assertIsNone(rec.source_judgment)
        self.assertGreater(len(gt.human_identified_hazards), 0)

    def test_unseen_mechanical_pump_grundfos_blind_test(self) -> None:
        """未见异构行业盲测②（机械制造+3D打印砂型）：示例企业H水泵技改预评双产线拆分、物理机理与零泄露。"""
        docx_path = CORPUS_DIR / "pre_eval" / "示例企业H  职业卫生预评（备案稿）.docx"
        g, gt = self.cleaner.clean_report(docx_path, project_id="blind_grundfos_pump")

        # 1. 项目概况、行业分类与套/a产能
        self.assertEqual(g.enterprise.company_name.value, "示例企业H水泵（常熟）有限公司")
        self.assertEqual(g.project_nature, ProjectNature.TECH_UPGRADE)
        self.assertIsNotNone(g.enterprise.existing_plant)
        self.assertEqual(g.enterprise.industry_code.value, "C3441")
        self.assertIn("泵及真空设备制造", g.enterprise.industry_name.value)
        self.assertAlmostEqual(g.total_investment_wan.value, 1325.0)
        self.assertTrue(
            any(p.capacity_after == 70000.0 and "套" in p.unit for p in g.products),
            f"水泵产能提取异常: {[(p.name, p.capacity_after, p.unit) for p in g.products]}",
        )

        # 2. 原辅料、设备与 10 人真实岗位（严禁将『指标名称:劳动定员/年工作日』概览表误作岗位表！）
        self.assertEqual(len(g.materials), 13)
        mat_names = " ".join(m.name for m in g.materials)
        for must_m in ("钢管", "切削液", "无铅焊丝"):
            self.assertIn(must_m, mat_names)
        self.assertEqual(len(g.equipment), 21)
        eq_names = " ".join(e.name for e in g.equipment)
        for must_eq in ("切割机", "超声波清洗机", "氩弧焊机"):
            self.assertIn(must_eq, eq_names)

        self.assertEqual(g.project_headcount_total.value, 10)
        self.assertEqual(len(g.workforce_posts), 10)
        self.assertEqual(sum(p.headcount_total for p in g.workforce_posts), 10)
        post_names = {p.post_name for p in g.workforce_posts}
        for real_post in ("下料", "机加工", "清洗", "焊接", "抛丸", "投料"):
            self.assertIn(real_post, post_names)
        for bogus_indicator in ("劳动定员", "年工作日", "工作制度"):
            self.assertNotIn(bogus_indicator, post_names)

        # 3. 双独立产线通用拆分（水泵组件 + 3D打印砂型）及冷热加工/增材机理
        self.assertEqual(len(g.process_lines), 2)
        self.assertIn("水泵组件", g.process_lines[0].name)
        self.assertIn("3D打印砂型", g.process_lines[1].name)
        line1_steps = {s.name: s for s in g.process_lines[0].steps}
        line2_steps = {s.name: s for s in g.process_lines[1].steps}
        self.assertIn("超声波清洗", line1_steps["清洗"].reaction_equation_or_mechanism or "")
        self.assertIn("70-80℃", line1_steps["清洗"].operating_conditions or "")
        self.assertIn("焊接", line1_steps["焊接"].reaction_equation_or_mechanism or "")
        self.assertIn("电焊烟尘", line1_steps["焊接"].intermediate_or_byproducts)
        self.assertIn("增材成型", line2_steps["3D打印"].reaction_equation_or_mechanism or "")

        # 4. 公辅工程、厂界四至与总平面空间布局
        self.assertGreaterEqual(len(g.utilities), 5)
        self.assertTrue(any("1600kVA" in (u.key_parameters or "") for u in g.utilities))
        se = g.site_env
        self.assertIn("武夷山路", se.east_adjacent or "")
        self.assertIn("三一路", se.south_adjacent or "")
        self.assertEqual(se.west_adjacent, "空地")
        self.assertIn("变电站", se.north_adjacent or "")
        self.assertGreaterEqual(len(se.spatial_layout_notes), 3)

        # 5. 图谱自洽与严格零答案泄露断言
        audit = g.audit_integrity()
        self.assertTrue(audit.is_clean, f"示例企业H盲测图谱自洽异常: {audit.issues}")
        self.assertEqual(audit.issues, [])
        self.assertTrue(all(len(p.declared_hazards) == 0 for p in g.workforce_posts))
        for ds in g.monitoring_datasets:
            for rec in ds.records:
                self.assertIsNone(rec.source_judgment)
        self.assertGreater(len(gt.human_identified_hazards), 0)

    def test_unseen_multiproduct_silicone_qizhu_blind_test(self) -> None:
        """未见异构行业盲测③（有机硅改性及包装桶组装）：4条独立产线自动拆分与定员闭合。"""
        docx_path = CORPUS_DIR / "pre_eval" / "示例企业F预评-（备案稿）.docx"
        g, gt = self.cleaner.clean_report(docx_path, project_id="blind_qizhu_silicone")

        self.assertEqual(g.enterprise.company_name.value, "苏州示例企业F新材料有限公司")
        self.assertEqual(g.project_headcount_total.value, 20)
        self.assertEqual(sum(p.headcount_total for p in g.workforce_posts), 20)
        self.assertEqual(len(g.process_lines), 4)
        self.assertGreaterEqual(len(g.utilities), 6)
        self.assertGreaterEqual(len(g.site_env.spatial_layout_notes), 3)
        self.assertEqual(g.audit_integrity().issues, [])
        self.assertGreater(len(gt.human_identified_hazards), 0)

    def test_audit_integrity_covers_utilities_and_buildings_but_flags_vacant_orphan(self) -> None:
        """验证 audit_integrity 对公辅/储运/建筑/防护关联单元闭合覆盖，同时精准拦截真正空置/无关联孤儿单元。"""
        src = SourceRef(
            doc_id="doc_ut",
            doc_name="可研报告.pdf",
            category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
            page=1,
            quote_snippet="工程组成",
        )
        base_graph = CanonicalProjectGraph(
            project_id="proj_cov_check",
            project_title=TracedValue.verified("公辅与储运覆盖自洽测试项目", src),
            project_nature=ProjectNature.EXPANSION,
            project_headcount_total=TracedValue.verified(10, src, unit="人"),
            enterprise=EnterpriseProfile(
                company_name=TracedValue.verified("示范化工材料有限公司", src),
                existing_plant=ExistingPlantState(established_year="2018"),
            ),
            evaluation_units=[
                EvaluationUnit(unit_id="U_PROD", seq_no=1, name="合成生产车间", unit_category="生产单元"),
                EvaluationUnit(
                    unit_id="U_TANK",
                    seq_no=2,
                    name="甲类液体储罐区",
                    unit_category="储运单元",
                    included_buildings=["1#甲类储罐组"],
                ),
                EvaluationUnit(unit_id="U_UTIL", seq_no=3, name="公用及辅助生产单元", unit_category="公用辅助单元"),
                EvaluationUnit(unit_id="U_ENV", seq_no=4, name="RTO废气焚烧系统", unit_category="公用辅助单元"),
            ],
            workforce_posts=[
                WorkforcePost(
                    post_id="P_01",
                    unit_id="U_PROD",
                    department_or_workshop="合成生产车间",
                    post_name="合成操作工",
                    headcount_total=10,
                )
            ],
            buildings=[
                BuildingFacility(
                    building_id="BLD_01",
                    name="1#甲类储罐组",
                    functional_zone="仓储罐区",
                    sources=[src],
                )
            ],
            utilities=[
                PublicUtilityItem(
                    utility_id="UT_01",
                    system_type="供配电及空压系统",
                    description="10kV变配电室及螺杆空压站",
                    sources=[src],
                )
            ],
            protection_facilities=[
                ProtectionFacility(
                    facility_id="PF_01",
                    category="防毒与废气净化",
                    name="RTO蓄热式废气焚烧装置",
                    served_locations_or_equipment="合成车间及储罐区尾气",
                    sources=[src],
                )
            ],
        )
        clean_audit = base_graph.audit_integrity()
        self.assertTrue(clean_audit.is_clean)
        self.assertEqual(clean_audit.in_scope_unit_count, 4)
        self.assertEqual(clean_audit.covered_unit_count, 4)
        self.assertEqual(clean_audit.issues, [])

        # 追加真正空置的孤儿公辅单元与无任何实体挂载的孤儿生产单元 -> 必须精准告警
        base_graph.evaluation_units.extend(
            [
                EvaluationUnit(unit_id="U_VACANT", seq_no=5, name="空置公辅单元", unit_category="公用辅助单元"),
                EvaluationUnit(unit_id="U_ORPHAN_PROD", seq_no=6, name="远期独立精馏车间", unit_category="生产单元"),
            ]
        )
        dirty_audit = base_graph.audit_integrity()
        uncov_msgs = [i.message for i in dirty_audit.issues if i.code == "UNCOVERED_EVALUATION_UNIT"]
        self.assertEqual(len(uncov_msgs), 2)
        self.assertTrue(any("空置公辅单元" in m for m in uncov_msgs))
        self.assertTrue(any("远期独立精馏车间" in m for m in uncov_msgs))

    def test_vision_spatial_layout_and_four_sides_merging(self) -> None:
        """验证 vision_extractor 空间提示词与 upload_sniffer 合并 measured_spacings 至 spatial_layout_notes。"""
        self.assertIn("相对空间方位", _VISION_SYSTEM_PROMPT)
        self.assertIn("四至", _VISION_USER_PROMPT)
        self.assertIn("measured_spacings", _VISION_USER_PROMPT)

        stub_res = VisionDiagramResult(
            diagram_kind="site_layout",
            title="厂区总平面布置图",
            dominant_wind="东南风",
            spatial_zones=["综合办公楼", "1#合成车间", "甲类仓库"],
            measured_spacings=[
                "1#合成车间距综合办公楼 38m",
                "综合办公楼位于厂区东北角（全年最小频率风向下风侧）",
                "1#合成车间南侧为甲类仓库，间距 22m",
                "东临园区创业大道",
                "北侧紧邻园区主干道",
            ],
            summary_prose="厂区按生产区、仓储区与办公区分区布置，办公区位于最小频率风向下风侧。",
            confidence=0.92,
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            img_path = tmp_dir / "厂区总平面布置图.png"
            img_path.write_bytes(_TINY_PNG_BYTES)

            mock_vlm = MockLLMClient([json.dumps(stub_res.model_dump(), ensure_ascii=False)])
            intake = FlexibleUploadIngestor(self.kb).ingest_uploaded_files(
                source_files=[img_path],
                staging_dir=tmp_dir / "staging",
                project_id="test_vision_spatial",
                project_title_hint="总图视觉空间合并测试",
                vision_client=mock_vlm,
            )
            se = intake.graph.site_env
            self.assertEqual(se.dominant_wind_direction.value, "东南风")
            self.assertEqual(se.east_adjacent, "东临园区创业大道")
            self.assertEqual(se.north_adjacent, "北侧紧邻园区主干道")
            # 『1#合成车间南侧为甲类仓库』属于厂内建筑相对方位，绝不能误填为厂界南至！
            self.assertIsNone(se.south_adjacent)
            # 全部 measured_spacings 与空间向 summary_prose 均须合入 spatial_layout_notes
            for sp in stub_res.measured_spacings:
                self.assertIn(sp, se.spatial_layout_notes)
            self.assertIn(stub_res.summary_prose, se.spatial_layout_notes)


if __name__ == "__main__":
    unittest.main()
