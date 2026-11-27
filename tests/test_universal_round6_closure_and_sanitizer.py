"""第 6 轮全系统通用不变量、图谱清洗与闭环回归测试。

覆盖：
1. GraphSanitizer 通用清洗（OCR 错拼、物料重复行合并/物态标注/盐酸99%批注、固废串段剥离、检测点位截断、类比班制截断、单班 PPE 周期对齐）。
2. 单一危害总账全表闭环（表4.1-1/5.1-1、表5.2-1/5.2-2、表5.1-2、表8.2-1）。
3. 铁律 A 守护与非探头覆盖化学介质确定性技术说明（表7.1-2 footnote + Card 7.1）、表3.1-3/2.1-3 零复制雷同与定员新增/全厂切分。
4. 第 11.2/12.1 节竣工验收前置否决项及不确定性聚合、SegmentedWriter 边界与 AuditGate 单层建筑楼层防护。
5. AST 零项目/企业硬编码扫描（含 `graph_sanitizer.py`）。
"""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

from ehs_eval.authoring.audit_gate import ReportAuditGate
from ehs_eval.authoring.quality_gates import TableAuditGate
from ehs_eval.authoring.segmented_writer import SegmentedReportAuthor, extract_valid_confined_space_carriers
from ehs_eval.domain import AssetChangeKind, CanonicalProjectGraph
from ehs_eval.knowledge import StandardsRepository, normalize_chem_name
from ehs_eval.plugins.ohs_pre_eval.analyzers import identify_and_profile_hazards
from ehs_eval.plugins.ohs_pre_eval.graph_sanitizer import (
    format_material_state_display,
    sanitize_project_graph,
)
from ehs_eval.plugins.ohs_pre_eval.plugin import OHSPreEvalPlugin

PROJECTS_DIR = Path(__file__).resolve().parent.parent / "data" / "workspace" / "projects"


class TestUniversalRound6ClosureAndSanitizer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.plugin = OHSPreEvalPlugin()
        cls.graphs = {
            pid: CanonicalProjectGraph.model_validate_json(
                (PROJECTS_DIR / f"{pid}.graph.json").read_text(encoding="utf-8")
            )
            for pid in ("bostik_adhesive", "changxing_resin", "xintai_fluoride", "dingpei_automation")
        }
        cls.bundles = {
            pid: cls.plugin.evaluate(g, cls.kb) for pid, g in cls.graphs.items()
        }

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    @staticmethod
    def _norm_cmp(txt: str) -> str:
        s = re.sub(r"\s+", "", normalize_chem_name(txt))
        return s.replace("（", "(").replace("）", ")")

    def test_sanitize_project_graph_benchmarks(self) -> None:
        # 1. 示例化工A：RROT->RRTO 及改造升级状态对齐、马来酸酐合并、邻苯二甲酸酐物态、助剂同标提示
        cx_clean, _ = sanitize_project_graph(self.graphs["changxing_resin"], self.kb)
        rrto_eq = [e for e in cx_clean.equipment if "RRTO" in e.name]
        self.assertTrue(rrto_eq, "应修复 RROT 为 RRTO")
        self.assertFalse(any("RROT" in e.name for e in cx_clean.equipment))
        self.assertTrue(all(e.change_kind == AssetChangeKind.RETROFITTED for e in rrto_eq))

        ma_mats = [m for m in cx_clean.materials if normalize_chem_name(m.name) == normalize_chem_name("马来酸酐")]
        self.assertEqual(len(ma_mats), 1, f"马来酸酐未去重合并: {ma_mats}")
        self.assertAlmostEqual(float(ma_mats[0].annual_usage.value or 0), 5692.4, places=1)

        pa_mat = next(m for m in cx_clean.materials if m.name == "邻苯二甲酸酐")
        self.assertEqual(format_material_state_display(pa_mat), "固态/熔融液态（常温熔点130.8℃）")

        aux_mats = [m for m in cx_clean.materials if m.name == "助剂"]
        self.assertTrue(aux_mats and all("同标" in (m.composition_pct or "") for m in aux_mats))

        # 2. 示例材料B：固废剥离废水残段、检测点位清洗、盐酸 99% 常压异常批注
        xt_clean, _ = sanitize_project_graph(self.graphs["xintai_fluoride"], self.kb)
        sw_ut = next(u for u in xt_clean.utilities if "固废" in u.system_type)
        self.assertNotIn("废水", sw_ut.description)
        self.assertNotIn("11.2", sw_ut.description)

        pts = [r.sampling_point for ds in xt_clean.monitoring_datasets for r in ds.records if r.sampling_point]
        self.assertTrue(pts)
        for pt in pts:
            self.assertFalse(re.search(r"[\u4e00-\u9fff]{2,}单$", pt), f"检测点位末尾截断未修: {pt}")
            self.assertFalse(re.search(r"[\u4e00-\u9fff]\s+[\u4e00-\u9fff]", pt), f"检测点位含中文断行空格: {pt}")

        hcl_99_mats = [m for m in xt_clean.materials if "盐酸" in m.name and "99%" in (m.composition_pct or "")]
        self.assertGreaterEqual(len(hcl_99_mats), 1)
        self.assertTrue(all("极限浓度约37%" in (m.composition_pct or "") for m in hcl_99_mats))

        # 3. 示例胶粘剂D：类比班制尾部截断裸数字清除
        bk_clean, _ = sanitize_project_graph(self.graphs["bostik_adhesive"], self.kb)
        assert bk_clean.analogous_benchmark is not None
        self.assertNotRegex(bk_clean.analogous_benchmark.workforce_and_shifts, r"[；;]\s*20\s*$")

        # 4. 示例制造C：单班常白班不出现“三班更换”
        dp_clean, _ = sanitize_project_graph(self.graphs["dingpei_automation"], self.kb)
        self.assertTrue(all("三班更换" not in (p.issue_quantity_and_cycle or "") for p in dp_clean.ppe_configs))

    def test_single_master_hazard_closure_and_no_utility_orphans(self) -> None:
        for pid, raw_g in self.graphs.items():
            sg, _ = sanitize_project_graph(raw_g, self.kb)
            hazards = identify_and_profile_hazards(sg, self.kb)
            tbls = {t.table_id: t for t in self.bundles[pid].tables}

            dist_items = {
                self._norm_cmp(tok)
                for r in tbls["T_HAZARD_DISTRIBUTION"].rows
                for tok in r[5].split("、")
                if tok.strip() and tok.strip() != "非直接接害作业"
            }
            health_items = {
                self._norm_cmp(re.sub(r"（高毒）$", "", r[1]))
                for tid in ("T_HEALTH_CHEM", "T_HEALTH_PHYS")
                for r in tbls[tid].rows
                if r[1] and r[1] != "—"
            }
            for h in hazards:
                hk = self._norm_cmp(h.canonical_name)
                self.assertIn(hk, dist_items, f"{pid} T_HAZARD_DISTRIBUTION 缺失: {h.canonical_name}")
                self.assertIn(hk, health_items, f"{pid} T_HEALTH_CHEM/PHYS 缺失: {h.canonical_name}")

            if pid in ("bostik_adhesive", "dingpei_automation", "xintai_fluoride"):
                surv_items = {
                    self._norm_cmp(re.sub(r"[（(](?:微量/低暴露重点关注因子|高毒)[）)]", "", r[1]))
                    for r in tbls["T_SURVEILLANCE"].rows
                    if r[1] and r[1] != "—"
                }
                for h in hazards:
                    self.assertIn(self._norm_cmp(h.canonical_name), surv_items, f"{pid} T_SURVEILLANCE 缺失: {h.canonical_name}")

        # 示例胶粘剂D：表5.1-1含物理因素、表5.1-2变配电房无孤儿NOx/CO
        bk_tbls = {t.table_id: t for t in self.bundles["bostik_adhesive"].tables}
        for r in bk_tbls["T_HAZARD_DISTRIBUTION"].rows:
            self.assertIn("高温", r[5])
            self.assertIn("工频电场", r[5])
        pwr_row = next(r for r in bk_tbls["T_PUBLIC_UTILITY_HAZARDS"].rows if "配电" in r[1])
        self.assertNotIn("氮氧化物", pwr_row[3])
        self.assertNotIn("一氧化碳", pwr_row[3])
        self.assertIn("专用排烟管", pwr_row[4])

        # 示例制造C：聚丙烯/聚乙烯粉尘及工频电场闭环，且 1,3-丁二烯理化表无固定式报警矛盾
        dp_tbls = {t.table_id: t for t in self.bundles["dingpei_automation"].tables}
        dp_dist_blob = " ".join(r[5] for r in dp_tbls["T_HAZARD_DISTRIBUTION"].rows)
        for req in ("聚丙烯粉尘", "聚乙烯粉尘", "碳酸钙粉尘", "工频电场"):
            self.assertIn(req, dp_dist_blob)
        bd_row = next(r for r in dp_tbls["T_PHYSICOCHEM"].rows if "丁二烯" in r[1])
        self.assertNotIn("须全密闭负压及固定式报警联锁", bd_row[8])
        self.assertIn("不强制设固定式报警联锁", bd_row[8])

    def test_gas_detector_rationale_composition_headcount_and_veto_closure(self) -> None:
        # 1. 示例胶粘剂D：铁律A保护 + footnote/7.1非探头说明 + 表3.1-3去雷同 + 11.2无清釜
        bk_tbls = {t.table_id: t for t in self.bundles["bostik_adhesive"].tables}
        bk_cards = {c.section_code: c for c in self.bundles["bostik_adhesive"].verdict_cards}
        det_media = [r[2] for r in bk_tbls["T_GAS_DETECTORS"].rows]
        self.assertNotIn("二苯基甲烷二异氰酸酯", det_media)
        self.assertNotIn("甲醇", det_media)
        fn = bk_tbls["T_GAS_DETECTORS"].footnote or ""
        c71 = " ".join(bk_cards["7.1"].engineering_facts)
        for txt in (fn, c71):
            self.assertIn("二苯基甲烷二异氰酸酯", txt)
            self.assertIn("GBZ/T 223—2009", txt)
        comp_descs = [r[2] for r in bk_tbls["T_PROJECT_COMPOSITION"].rows if r[0] == "公用及环保工程"]
        self.assertFalse(any(d.startswith("本项目辅助装置主要包括") for d in comp_descs))
        self.assertEqual(len(comp_descs), len(set(comp_descs)), f"存在雷同公辅行: {comp_descs}")
        c112_bk = " ".join(bk_cards["11.2"].engineering_facts + bk_cards["11.2"].required_recommendations)
        self.assertNotIn("清釜", c112_bk)

        # 2. 示例化工A：新增8人 vs 全厂149人切分 + 表格门禁零报错 + 11.2/12.1 前置否决与不确定性
        cx_tbls = {t.table_id: t for t in self.bundles["changxing_resin"].tables}
        cx_cards = {c.section_code: c for c in self.bundles["changxing_resin"].verdict_cards}
        hc_cell = next(r[3] for r in cx_tbls["T_TECH_ECON"].rows if "劳动定员" in r[1])
        self.assertIn("新增 8 人", hc_cell)
        self.assertIn("149 人", hc_cell)
        self.assertIn("149 人", cx_tbls["T_WORKFORCE"].footnote or "")
        self.assertIn("新增定员 8 人", cx_tbls["T_WORKFORCE"].footnote or "")
        cx_findings = TableAuditGate(self.bundles["changxing_resin"], self.graphs["changxing_resin"]).audit()
        self.assertEqual([f for f in cx_findings if f.severity == "error"], [])
        c121_cx = " ".join(cx_cards["12.1"].engineering_facts)
        self.assertIn("竣工验收前置否决项", c121_cx)
        self.assertIn("107,208", c121_cx)
        self.assertIn("20M/S", c121_cx.upper())
        self.assertIn("工作日写实", c121_cx)

        # 3. 示例材料B：2.1利旧新建分离、6.1.2降噪量化、9.1制度11项、12.1全量前置否决
        xt_cards = {c.section_code: c for c in self.bundles["xintai_fluoride"].verdict_cards}
        c21_xt = " ".join(xt_cards["2.1"].engineering_facts)
        self.assertIn("严禁混入既有现状设备", c21_xt)
        c612_xt = " ".join(xt_cards["6.1.2"].engineering_facts)
        self.assertIn("15~20 dB(A)", c612_xt)
        self.assertIn("LEX,8h ≤ 85 dB(A)", c612_xt)
        c91_xt = " ".join(xt_cards["9.1"].engineering_facts)
        self.assertIn("11 项", c91_xt)
        self.assertIn("补齐至 13 项", c91_xt)
        c121_xt = " ".join(xt_cards["12.1"].engineering_facts)
        self.assertIn("竣工验收前置否决项", c121_xt)
        self.assertIn("医疗救援协议", c121_xt)
        self.assertIn("86.0 dB(A)", c121_xt)
        self.assertIn("工作日写实", c121_xt)

        # 4. 示例制造C：11.1前置否决不重复自相矛盾
        dp_cards = {c.section_code: c for c in self.bundles["dingpei_automation"].verdict_cards}
        c111_dp = " ".join(dp_cards["11.1"].engineering_facts)
        self.assertIn("竣工验收前置否决项", c111_dp)
        self.assertEqual(c111_dp.count("局部排风除尘"), 1)

    def test_segmented_writer_boundary_and_audit_gate_floor_guard(self) -> None:
        # 1. 示例材料B设备提示词按利旧/新增分区、示例化工A受限空间全量对齐、示例胶粘剂D标注建筑登记层数
        xt_clean, _ = sanitize_project_graph(self.graphs["xintai_fluoride"], self.kb)
        xt_sec21 = next(s for s in self.bundles["xintai_fluoride"].sections if s.section_code == "2.1")
        xt_blk = SegmentedReportAuthor._build_project_entity_boundary_block(xt_clean, xt_sec21)
        self.assertIn("已有/利旧/改造设备", xt_blk)
        self.assertIn("本次新增/拟购设备", xt_blk)

        cx_clean, _ = sanitize_project_graph(self.graphs["changxing_resin"], self.kb)
        cx_cs = extract_valid_confined_space_carriers(cx_clean)
        self.assertGreater(len(cx_cs), 8)
        cx_sec22 = next(s for s in self.bundles["changxing_resin"].sections if s.section_code == "2.2")
        cx_blk = SegmentedReportAuthor._build_project_entity_boundary_block(cx_clean, cx_sec22)
        for carrier in cx_cs:
            self.assertIn(carrier, cx_blk)

        bk_clean, _ = sanitize_project_graph(self.graphs["bostik_adhesive"], self.kb)
        bk_sec331 = next(s for s in self.bundles["bostik_adhesive"].sections if s.section_code == "3.3.1")
        bk_blk = SegmentedReportAuthor._build_project_entity_boundary_block(bk_clean, bk_sec331)
        self.assertIn("一车间（登记层数:1层）", bk_blk)

        # 2. AuditGate 拦截“1#车间二层”及通用笔误“RROT”“氢酚A”自愈
        bk_gate = ReportAuditGate(self.bundles["bostik_adhesive"], self.kb)
        bad_floor = "聚氨酯热熔胶生产线在1#车间二层设置投料工位，设备为RROT炉，原料含氢酚A。"
        vios = bk_gate.audit_section_prose("3.3.1", bad_floor)
        self.assertTrue(any("单层建筑层数冲突" in v.message for v in vios), f"未拦截单层二层幻觉: {vios}")
        healed, _ = bk_gate.auto_heal_prose("3.3.1", [bad_floor], vios)
        self.assertIn("1#车间一层", healed[0])
        self.assertIn("RRTO", healed[0])
        self.assertNotIn("RROT", healed[0])
        self.assertIn("双酚A", healed[0])
        self.assertNotIn("氢酚A", healed[0])

    def test_zero_enterprise_hardcoding_in_round6_sources(self) -> None:
        forbidden = (
            "示例化工A", "示例材料B", "示例制造C", "示例胶粘剂D", "Bostik",
            "T-1410", "T-1502", "二车间", "36000", "680L", "120888",
        )
        root = Path(__file__).resolve().parent.parent
        targets = [
            root / "src/ehs_eval/plugins/ohs_pre_eval/graph_sanitizer.py",
            root / "src/ehs_eval/plugins/ohs_pre_eval/analyzers.py",
            root / "src/ehs_eval/plugins/ohs_pre_eval/engineering_calculators.py",
            root / "src/ehs_eval/plugins/ohs_pre_eval/plugin.py",
            root / "src/ehs_eval/authoring/external_auditor.py",
            root / "src/ehs_eval/authoring/segmented_writer.py",
            root / "src/ehs_eval/authoring/audit_gate.py",
        ]
        for path in targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    for tok in forbidden:
                        self.assertNotIn(
                            tok,
                            node.value,
                            f"{path.name} 字符串常量严禁硬编码 {tok!r}: {node.value[:80]!r}",
                        )


if __name__ == "__main__":
    unittest.main()
