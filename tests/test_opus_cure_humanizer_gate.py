"""Opus 5.5 盲审模块3专项根治测试：飞轮深度掩码、工程实体边界白名单、G-11 防串味/防矛盾门禁与去会计腔/清零“评价：”刷屏。"""
from __future__ import annotations

import ast
import pathlib
import re
import unittest

from ehs_eval.authoring import (
    ReportAuditGate,
    SegmentedReportAuthor,
    apply_deterministic_humanizer,
    detect_ai_writing_tells,
)
from ehs_eval.authoring.segmented_writer import (
    _mask_foreign_entities_in_flywheel_example,
    extract_valid_confined_space_carriers,
)
from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.flywheel import FLYWHEEL_DB_PATH, ExperienceFlywheelRepository
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.llm.client import MockLLMClient
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin
from ehs_eval.plugins.protocol import (
    EngineeringVerdictCard,
    ReportEvaluationBundle,
    ReportKind,
    ReportTableData,
    SectionDefinition,
    VerdictConclusion,
)


class TestOpusCureHumanizerGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.flywheel = ExperienceFlywheelRepository(FLYWHEEL_DB_PATH)
        cls.plugin = OHSPreEvalPlugin()
        cls.graphs: dict[str, CanonicalProjectGraph] = {}
        cls.bundles: dict[str, ReportEvaluationBundle] = {}
        for pid in ("changxing_resin", "xintai_fluoride", "dingpei_automation", "bostik_adhesive"):
            gpath = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
            g = CanonicalProjectGraph.model_validate_json(gpath.read_text(encoding="utf-8"))
            cls.graphs[pid] = g
            cls.bundles[pid] = cls.plugin.evaluate(g, cls.kb)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.flywheel.close()
        cls.kb.close()

    # =========================================================================
    # 1. 经验飞轮深度脱敏掩码 + 本项目工程实体严格边界白名单注入
    # =========================================================================

    def test_flywheel_example_deep_masking_strips_locations_hosts_and_numbers(self) -> None:
        """验证飞轮范例注入前已将外厂区划地名、重型主机/净化装置及数字全部掩码，同时保留现行国标编号与功能分区词。"""
        raw_exemplar = (
            "本项目位于江苏省苏州市相城区渭塘镇常熟经济技术开发区兴港路18号，"
            "生产区内设置双面涂布机、涂布机烘道、复合辊压、模切机、熔融混合挤出机组、切粒机、注塑机、破碎机、球磨机、发酵罐及反应釜，"
            "工艺有机废气经RRTO蓄热焚烧炉、催化燃烧装置、导热油炉及喷淋塔净化后达标排放（总投资2865万元，风量25000m³/h，行业代码C2641，详见表4.3-1），"
            "行政办公区与仓储区通道清晰，满足《工业企业设计卫生标准》（GBZ 1—2010）及 GBZ/T 196—2025 的规定。"
        )
        masked = _mask_foreign_entities_in_flywheel_example(raw_exemplar)

        # 外厂地名、主机、净化设备与具体数字必须 100% 掩码消除
        for forbidden in (
            "江苏省",
            "苏州市",
            "相城区",
            "渭塘镇",
            "常熟经济技术开发区",
            "兴港路",
            "涂布机",
            "烘道",
            "复合辊压",
            "模切机",
            "挤出机",
            "切粒机",
            "注塑机",
            "破碎机",
            "球磨机",
            "发酵罐",
            "反应釜",
            "RRTO",
            "蓄热焚烧",
            "催化燃烧",
            "导热油炉",
            "喷淋塔",
            "2865",
            "25000",
            "C2641",
            "表4.3-1",
        ):
            self.assertNotIn(forbidden, masked, f"飞轮范例未彻底掩码外厂特征词 {forbidden}: {masked}")

        self.assertIn("[项目所在地]", masked)
        self.assertIn("[主体设备]", masked)
        self.assertIn("[净化装置]", masked)
        self.assertIn("[N]", masked)
        # 厂内通用功能分区与现行国家标准编号必须无损保留
        self.assertIn("生产区", masked)
        self.assertIn("行政办公区", masked)
        self.assertIn("仓储区", masked)
        self.assertIn("GBZ 1—2010", masked)
        self.assertIn("GBZ/T 196—2025", masked)

    def test_section_prompt_injects_flywheel_warning_and_entity_boundary_whitelist(self) -> None:
        """验证 _build_section_prompt 同时注入飞轮严禁代入警告与本项目厂址/建设方式/班制/设备/受限空间强约束白名单。"""
        author = SegmentedReportAuthor(kb=self.kb, flywheel=self.flywheel, llm_client=None)

        # 1) 示例胶粘剂D（反应釜间歇聚合扩建，依托现有车间，手套箱/真空烘箱/恒温干燥箱绝非受限空间）
        bk_graph = self.graphs["bostik_adhesive"]
        bk_bundle = self.bundles["bostik_adhesive"]
        sec_proc = next(s for s in bk_bundle.sections if "生产工艺" in s.title and s.authoring_mode == "llm_guided")
        card_proc = next((c for c in bk_bundle.verdict_cards if c.section_code == sec_proc.section_code), None)
        bk_prompt = author._build_section_prompt(
            sec_proc, bk_graph, card_proc, [], "chemical_materials"
        )
        self.assertIn(
            "**【飞轮句式仅作行文语感参考，其中[主体设备]等严禁代入！一切事实100%以本项目工程判定卡与下方实体白名单为准！】**",
            bk_prompt,
        )
        self.assertIn("【本项目工程实体与工艺边界强约束（越界编造即判废稿！）】", bk_prompt)
        self.assertIn("不涉及新建主体生产车间土建", bk_prompt)
        self.assertIn("涂布机", bk_prompt)  # 出现在严禁跨行业串味黑名单中
        self.assertIn("切粒机", bk_prompt)
        self.assertNotIn("{{LOCATION}}", bk_prompt)
        self.assertNotIn("{{COMPANY}}", bk_prompt)

        bk_carriers = extract_valid_confined_space_carriers(bk_graph)
        for box_name in ("手套箱", "真空烘箱", "恒温干燥箱"):
            self.assertNotIn(box_name, " ".join(bk_carriers))

        # 2) 示例制造C（常白班 + 塑料挤出 + 无受限空间载体 + 租赁标准厂房）
        dp_graph = self.graphs["dingpei_automation"]
        dp_bundle = self.bundles["dingpei_automation"]
        dp_sec = next(s for s in dp_bundle.sections if s.authoring_mode == "llm_guided")
        dp_card = next((c for c in dp_bundle.verdict_cards if c.section_code == dp_sec.section_code), None)
        dp_prompt = author._build_section_prompt(
            dp_sec, dp_graph, dp_card, [], "mechanical_manufacturing"
        )
        self.assertIn("常白班", dp_prompt)
        self.assertIn("严禁编造“倒班作业”", dp_prompt)
        self.assertIn("未识别出反应釜/储罐/地下池槽等受限空间载体", dp_prompt)
        # 示例制造C自身有挤出线，黑名单中不应误禁“挤出机”，但必须禁“破碎机/涂布机”
        blacklist_line = next(
            ln for ln in dp_prompt.splitlines() if "严禁跨行业串味黑名单" in ln
        )
        self.assertNotIn("挤出机", blacklist_line)
        self.assertIn("破碎机", blacklist_line)
        self.assertIn("涂布机", blacklist_line)

        # 验证示例制造C确定性受限空间节（10.5）与施工节（2.9）绝不把恒温恒湿试验箱当受限空间、不编造混凝土浇筑建厂房
        dp_draft = author.draft_report(dp_graph, dp_bundle, use_llm=False)
        self.assertTrue(dp_draft.audit_passed, dp_draft.remaining_violations)
        dp_cs_sec = next(
            s for s in dp_draft.sections if s.section_code.endswith(".5") and "受限空间" in s.title
        )
        dp_cs_txt = "\n".join(dp_cs_sec.paragraphs)
        self.assertIn("不涉及反应釜、储罐", dp_cs_txt)
        self.assertNotIn("涉及恒温恒湿试验箱等", dp_cs_txt)
        self.assertIn("《密闭空间作业职业危害防护规范》（GBZ/T 205—2007）", dp_cs_txt)
        dp_const_sec = next(s for s in dp_draft.sections if s.section_code.endswith(".9") and "施工" in s.title)
        self.assertNotIn("商品混凝土浇筑", "\n".join(dp_const_sec.paragraphs))
        # 验证涉毒项目 §1.3.1 与 §1.3.2 自动修正 797 号令与 GBZ/T 205—2007 标准书名
        cx_draft = author.draft_report(
            self.graphs["changxing_resin"], self.bundles["changxing_resin"], use_llm=False
        )
        sec_131 = "\n".join(next(s for s in cx_draft.sections if s.section_code == "1.3.1").paragraphs)
        sec_132 = "\n".join(next(s for s in cx_draft.sections if s.section_code == "1.3.2").paragraphs)
        self.assertIn("797号", sec_131)
        self.assertNotIn("国务院令〔2002〕第352号", sec_131)
        self.assertIn("《密闭空间作业职业危害防护规范》（GBZ/T 205—2007）", sec_132)
        self.assertNotIn("密闭空间直读式仪器气体检测规范》（GBZ/T 205", sec_132)

    # =========================================================================
    # 2. G-11 外厂幻觉实体、受限空间伪载体与跨表正矛盾拦截及确定性自愈
    # =========================================================================

    def test_g11_foreign_entity_hallucination_intercept_and_surgical_auto_heal(self) -> None:
        """验证 G-11 精准拦截示例胶粘剂D涂布/切粒、示例制造C相城区/破碎机、示例化工A预留地块新建/甲醛储罐、示例材料B干燥包装机组，且支持自愈。"""
        # 1) 示例胶粘剂D：拦截涂布机/涂布头/熔融涂布/复合辊压/切粒机/催化燃烧/甲醇装卸区
        bk_gate = ReportAuditGate(self.bundles["bostik_adhesive"], self.kb)
        bk_mounted = bk_gate.tables_by_sec.get("1.1", [])
        bk_ref = f"（详见{bk_mounted[0].table_number}）" if bk_mounted else ""
        bk_hallucinated = (
            f"本项目采用反应釜间歇聚合工艺生产热熔胶{bk_ref}，"
            "熔融物料经涂布机与涂布头实施熔融涂布，随后进入复合辊压与切粒机造粒，"
            "有机废气接入催化燃烧装置处理，并在甲醇装卸区配置静电接地夹。"
        )
        vios_bk = bk_gate.audit_section_prose("1.1", bk_hallucinated)
        rids_bk = {v.rule_id for v in vios_bk}
        self.assertIn("G-11_FOREIGN_ENTITY_HALLUCINATION", rids_bk)

        healed_bk, notes_bk = bk_gate.auto_heal_prose("1.1", [bk_hallucinated], vios_bk)
        healed_bk_txt = "\n".join(healed_bk)
        self.assertTrue(any("幻觉实体" in n for n in notes_bk))
        for bad_tok in ("涂布机", "涂布头", "熔融涂布", "复合辊压", "切粒机", "催化燃烧", "甲醇装卸区"):
            self.assertNotIn(bad_tok, healed_bk_txt)
        self.assertEqual(bk_gate.audit_section_prose("1.1", healed_bk_txt), [])

        # 2) 示例制造C：拦截相城区 + 破碎机 + 干燥包装机组
        dp_gate = ReportAuditGate(self.bundles["dingpei_automation"], self.kb)
        dp_tref = dp_gate.tables_by_sec["2.1.1"][0].table_number
        dp_hallucinated = (
            f"拟建项目位于苏州市相城区工业坊内（主要指标详见{dp_tref}），"
            "车间配置挤出线及边角料破碎机与干燥包装机组。"
        )
        vios_dp = dp_gate.audit_section_prose("2.1.1", dp_hallucinated)
        self.assertIn("G-11_FOREIGN_ENTITY_HALLUCINATION", {v.rule_id for v in vios_dp})
        healed_dp, _ = dp_gate.auto_heal_prose("2.1.1", [dp_hallucinated], vios_dp)
        healed_dp_txt = "\n".join(healed_dp)
        self.assertNotIn("相城区", healed_dp_txt)
        self.assertNotIn("破碎机", healed_dp_txt)
        self.assertNotIn("干燥包装机组", healed_dp_txt)
        self.assertIn(dp_tref, healed_dp_txt)
        self.assertEqual(dp_gate.audit_section_prose("2.1.1", healed_dp_txt), [])

        # 3) 示例化工A：拦截“预留地块新建 / 新建生产车间 / 甲醛储罐”，同时放行其真实存在的 RRTO 且不误杀否定陈述！
        cx_gate = ReportAuditGate(self.bundles["changxing_resin"], self.kb)
        cx_tref = cx_gate.tables_by_sec["3.1.1"][0].table_number
        cx_hallucinated = (
            f"本项目在厂区东侧预留地块新建生产车间一座，配套设置甲醛储罐（详见{cx_tref}）。"
        )
        vios_cx = cx_gate.audit_section_prose("3.1.1", cx_hallucinated)
        self.assertIn("G-11_FOREIGN_ENTITY_HALLUCINATION", {v.rule_id for v in vios_cx})

        cx_truthful_negation = (
            f"本项目依托现有主厂房新增反应釜，不涉及新建生产车间，亦未设置甲醛储罐，工艺尾气接入现有RRTO焚烧处理（详见{cx_tref}）。"
        )
        self.assertEqual(cx_gate.audit_section_prose("3.1.1", cx_truthful_negation), [])

        # 4) 示例材料B：拦截“氯化钾溶液干燥包装机组”
        xt_gate = ReportAuditGate(self.bundles["xintai_fluoride"], self.kb)
        xt_vios = xt_gate.audit_section_prose("9.3", "专项经费重点用于氯化钾溶液干燥包装机组布袋除尘设施改造（详见表9.3-1）。")
        self.assertIn("G-11_FOREIGN_ENTITY_HALLUCINATION", {v.rule_id for v in xt_vios})

    def test_g11_pseudo_confined_space_and_table_prose_contradictions(self) -> None:
        """验证 G-11 拦截受限空间伪载体（试验箱/手套箱/真空烘箱/马弗炉/配电柜）及表正“不符合/偏低 vs 全部符合/风向”矛盾。"""
        synthetic_bundle = ReportEvaluationBundle(
            report_kind=ReportKind.OHS_PRE_EVAL,
            guide_standard="GBZ/T 196—2025",
            sections=[
                SectionDefinition(section_code="3.3.2", title="总体布局符合性评价", level=3),
                SectionDefinition(section_code="6.1.1", title="防尘与防毒通风净化", level=3),
                SectionDefinition(section_code="11.5", title="受限空间作业建议", level=2),
            ],
            tables=[
                ReportTableData(
                    table_id="T_LAYOUT_CHECK",
                    section_code="3.3.2",
                    table_number="表3.3-2",
                    title="总体布局符合性检查表",
                    headers=[["序号", "核查条款", "本项目情况", "结论"]],
                    rows=[
                        ["1", "GBZ 1 §5.2 风向布置", "行政办公楼位于全年最小频率风向的下风侧；现有北跨间距不足", "不符合"],
                    ],
                ),
                ReportTableData(
                    table_id="T_VENT_CALC",
                    section_code="6.1.1",
                    table_number="表6.1-2",
                    title="建筑物全面与事故通风定量核算表",
                    headers=[["建筑名称", "实配风量", "标准风量", "校核判定"]],
                    rows=[
                        ["仓库二", "106099 m³/h", "107208 m³/h", "偏低待补强"],
                    ],
                ),
            ],
            verdict_cards=[
                EngineeringVerdictCard(
                    card_id="C_332",
                    section_code="3.3.2",
                    topic="总体布局",
                    conclusion=VerdictConclusion.BASICALLY_COMPLIANT,
                    engineering_facts=["行政办公楼位于全年最小频率风向的下风侧。"],
                ),
            ],
        )
        gate = ReportAuditGate(synthetic_bundle, self.kb)

        # Case A: 受限空间伪载体幻觉拦截与自愈
        bad_cs = "本项目涉及反应釜、恒温恒湿试验箱、手套箱、真空烘箱、鼓风干燥箱、马弗炉及配电柜等典型受限空间。"
        vios_cs = gate.audit_section_prose("11.5", bad_cs)
        self.assertIn("G-11_FOREIGN_ENTITY_OR_CONTRADICTION", {v.rule_id for v in vios_cs})
        healed_cs, _ = gate.auto_heal_prose("11.5", [bad_cs], vios_cs)
        self.assertEqual(gate.audit_section_prose("11.5", "\n".join(healed_cs)), [])
        self.assertNotIn("手套箱", "\n".join(healed_cs))
        self.assertIn("反应釜", "\n".join(healed_cs))

        # 否定陈述（不属于受限空间）绝不误报
        ok_cs = "车间配置的恒温恒湿试验箱、手套箱、真空烘箱与配电柜均不属于受限空间。"
        self.assertEqual(gate.audit_section_prose("11.5", ok_cs), [])

        # Case B: 表 6.1-2 含“偏低待补强”，正文却宣称“均落在限值区间”
        bad_vent = "各车间及仓库全面与事故排风共19项校核均落在限值区间，风量配置详见表6.1-2。"
        vios_vent = gate.audit_section_prose("6.1.1", bad_vent)
        self.assertIn("G-11_FOREIGN_ENTITY_OR_CONTRADICTION", {v.rule_id for v in vios_vent})
        healed_vent, _ = gate.auto_heal_prose("6.1.1", [bad_vent], vios_vent)
        self.assertEqual(gate.audit_section_prose("6.1.1", "\n".join(healed_vent)), [])
        self.assertNotIn("均落在限值区间", "\n".join(healed_vent))
        self.assertIn("表6.1-2", "\n".join(healed_vent))

        # Case C: 表 3.3-2 含“不符合”且办公楼位于最小频率风向下风侧，正文却写“全部符合”+“办公楼在最小频率风向上风侧”
        bad_layout = "行政办公区与集中控制室布设在全年最小频率风向的上风侧，经对照表3.3-2核查，各项条款全部符合标准规定。"
        vios_layout = gate.audit_section_prose("3.3.2", bad_layout)
        self.assertIn("G-11_FOREIGN_ENTITY_OR_CONTRADICTION", {v.rule_id for v in vios_layout})
        healed_layout, _ = gate.auto_heal_prose("3.3.2", [bad_layout], vios_layout)
        healed_layout_txt = "\n".join(healed_layout)
        self.assertEqual(gate.audit_section_prose("3.3.2", healed_layout_txt), [])
        self.assertNotIn("全部符合", healed_layout_txt)
        self.assertIn("下风侧", healed_layout_txt)

    # =========================================================================
    # 3. 反会计腔净化、高频复读降密与全书“评价：”标签硬上限（≤ 5 处，第11章 0 处）
    # =========================================================================

    def test_accounting_jargon_and_repetitive_boilerplate_purified_by_humanizer_and_g10(self) -> None:
        """验证 Opus 5.5 抓出的全部会计腔、程序拼接语与车轱辘专篇套话被 G-10 拦截并由 humanizer 无损净化。"""
        accounting_slop = (
            "按32个作业及管理岗位分摊至8名定员，人均兼岗4个，核算账目与定员总量闭合，产品与原料在表中双向锁定。\n"
            "现有厂区局部排风核定为0套。评价：现有职业病防护设施为0套，生活卫生辅助用室核定为0类；制度未出现制度空转，工程实体配置均已锁定，行业归类锁定C2651。\n"
            "针对投料产害痛点与清釜风险痛点，主机设备处理本工序在用物料过程释放有机蒸气，建设单位须在下阶段职业病防护设施设计专篇及施工图设计中予以明确并核算；"
            "排风罩风速核定为0.6 m/s，建设单位须在下阶段职业病防护设施设计专篇及施工图设计中予以明确并核算，各分项金额与80.00万元概算严格守恒、账目守恒。\n"
            "（1）建议完善局部排风联锁装置。评价：符合。\n"
            "（2）建议健全应急演练记录台账。评价：预期符合。"
        )
        tells = detect_ai_writing_tells("11.2", accounting_slop)
        hard_ids = {t.pattern_id for t in tells if t.severity == "hard"}
        self.assertIn("P08_CORPORATE_BUZZWORD", hard_ids)
        self.assertIn("P25_ACCOUNTING_PROGRAMMATIC_JARGON", hard_ids)
        self.assertIn("P26_VERDICT_TAG_SPAM", hard_ids)
        self.assertIn("P27_BOILERPLATE_OVER_REPETITION", hard_ids)

        purified = apply_deterministic_humanizer("11.2", accounting_slop)

        for banned in (
            "账目守恒",
            "严格守恒",
            "核算账目",
            "双向锁定",
            "均已锁定",
            "行业归类锁定",
            "核定为0套",
            "核定为0类",
            "人均兼岗",
            "未出现制度空转",
            "痛点",
            "主机设备处理本工序在用物料过程释放",
            "建设单位须在下阶段职业病防护设施设计专篇及施工图设计中予以明确并核算",
            "评价：",
        ):
            self.assertNotIn(banned, purified, f"净化后仍残留禁用口头禅 {banned}:\n{purified}")

        self.assertIn("关键产害环节", purified)
        self.assertIn("暴露薄弱点", purified)
        self.assertIn("C2651", purified)
        self.assertIn("0.6 m/s", purified)
        self.assertIn("80.00万元", purified)
        self.assertEqual(
            [t for t in detect_ai_writing_tells("11.2", purified) if t.severity == "hard"],
            [],
        )

    def test_whole_book_evaluation_tag_cap_le_5_even_under_llm_spam(self) -> None:
        """验证无论离线成文还是大模型每节连刷多处“评价：”，全书“评价：”严格 ≤ 5 处且补充建议章为 0 处。"""
        # 1) 四套标杆项目全书确定性成文检查
        det_author = SegmentedReportAuthor(kb=self.kb, flywheel=self.flywheel, llm_client=None)
        for pid, graph in self.graphs.items():
            bundle = self.bundles[pid]
            draft = det_author.draft_report(graph, bundle, use_llm=False)
            self.assertTrue(draft.audit_passed, f"{pid} 门禁未通过: {draft.remaining_violations}")
            full_text = "\n".join(p for s in draft.sections for p in s.paragraphs)
            eval_count = len(re.findall(r"评价：", full_text))
            self.assertLessEqual(eval_count, 5, f"{pid} 全书“评价：”次数超限 ({eval_count} > 5)")

            for s in draft.sections:
                if "建议" in s.title or s.section_code.startswith(("10.", "11.", "12.")):
                    self.assertNotIn(
                        "评价：",
                        "\n".join(s.paragraphs),
                        f"{pid} {s.section_code} {s.title} 不应出现“评价：”标签",
                    )

        # 2) 模拟恶劣 LLM 在整本报告每一个章节连写 2 处“评价：”，验证最终成稿全书“评价：” ≤ 5 且审计 100% 通过
        cx_graph = self.graphs["changxing_resin"]
        cx_bundle = self.bundles["changxing_resin"]
        tables_by_sec: dict[str, list[ReportTableData]] = {}
        for tb in cx_bundle.tables:
            tables_by_sec.setdefault(tb.section_code, []).append(tb)

        spam_responses: list[str] = []
        for sec in cx_bundle.sections:
            if sec.authoring_mode != "llm_guided":
                continue
            t_refs = "、".join(t.table_number for t in tables_by_sec.get(sec.section_code, []))
            ref_clause = f"（核查明细详见{t_refs}）" if t_refs else ""
            spam_responses.append(
                f"车间主体装置按工艺流程密闭运行并配套局部排风系统{ref_clause}。\n"
                "评价：工程控制措施配置到位。\n"
                "评价：各项技术参数满足 GBZ 1—2010 的规定。"
            )

        mock_spammer = MockLLMClient(spam_responses)
        llm_author = SegmentedReportAuthor(
            kb=self.kb,
            flywheel=self.flywheel,
            llm_client=mock_spammer,
            max_gate_retries=0,
            enable_humanizer_critic=False,
        )
        spam_draft = llm_author.draft_report(cx_graph, cx_bundle, use_llm=True)
        full_spam_text = "\n".join(p for s in spam_draft.sections for p in s.paragraphs)
        total_eval_tags = len(re.findall(r"评价：", full_spam_text))
        self.assertLessEqual(total_eval_tags, 5, f"LLM 刷屏场景下全书“评价：”仍达 {total_eval_tags} 处")
        ch11_text = "\n".join(
            p for s in spam_draft.sections if s.section_code.startswith("11.") for p in s.paragraphs
        )
        self.assertNotIn("评价：", ch11_text)

    def test_skill_doc_sync_and_zero_company_hardcoding_in_owned_modules(self) -> None:
        """验证 SKILL.md 同步记录反会计腔与 ≤5 处“评价：”铁律，且专属源码 100% 零特定企业硬编码。"""
        root = pathlib.Path(__file__).resolve().parents[1]
        skill_md = (root / ".agents/skills/ohs-engineering-humanizer/SKILL.md").read_text(encoding="utf-8")
        for required_doc_kw in ("账目守恒", "双向锁定", "人均兼岗", "≤ 5", "评价：符合。", "G-11"):
            self.assertIn(required_doc_kw, skill_md)

        company_names = ("示例化工A", "示例材料B", "示例制造C", "示例胶粘剂D", "示例新能源E", "示例企业H", "示例企业K", "示例企业G")
        for rel_path in (
            "src/ehs_eval/authoring/humanizer.py",
            "src/ehs_eval/authoring/segmented_writer.py",
            "src/ehs_eval/authoring/audit_gate.py",
        ):
            src = (root / rel_path).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel_path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    for comp in company_names:
                        self.assertNotIn(
                            comp,
                            node.value,
                            f"{rel_path} 存在特定企业名硬编码 '{comp}': {node.value[:80]}",
                        )


if __name__ == "__main__":
    unittest.main()
