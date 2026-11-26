"""可选独立审查模型（跨模型 FactAuditCritic）：基于 BookFactState 真值机审校关键章节。

定位：
- 与 `authoring` 主写手模型解耦，可由 `LLMConfig.auditor_from_env()` 指向不同厂商强模型（默认关闭，
  开启 `--enable-fact-critic` 后启用）。
- 仅基于 `BookFactState` 工程真值、本节确定性挂载表格与工程判定卡，检查段落是否存在：
  1) 拓扑错配（风机错配到非所在厂房、废气错配到非绑定排气筒、物料错配到非对应罐区）；
  2) 工艺与班制幻觉（三班倒 vs 单班常白班、人工投料夸大为密闭管道、无依据实测达标）；
  3) 跨表/表正矛盾（检查表“不符合”被洗白、低于检出限却写偏高、未检出物理因素被编造结论）。
- 发现实质误差时仅做 1 次局部外科手术式修订，再经 `apply_deterministic_humanizer` 与
  `verify_fact_and_certainty_lock` 严格把关后落盘；任何异常或漂移一律安全回退原文。
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

from ehs_eval.authoring.humanizer import (
    apply_deterministic_humanizer,
    verify_fact_and_certainty_lock,
)
from ehs_eval.authoring.quality_gates import BookFactState
from ehs_eval.llm import LLMClient
from ehs_eval.plugins.protocol import (
    EngineeringVerdictCard,
    ReportTableData,
    SectionDefinition,
)

_KEY_FACT_AUDIT_PREFIXES: tuple[str, ...] = (
    "3.1",
    "3.3",
    "3.5",
    "4.2",
    "4.3",
    "5.1",
    "5.4",
    "6.1",
    "6.3",
    "7.1",
    "9.2",
    "12.1",
)

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


class FactAuditIssue(BaseModel):
    """单条跨模型事实验证检出记录。"""

    issue_type: str = Field(description="问题类型：TOPOLOGY | SHIFT_PROCESS | TABLE_PROSE_CONFLICT | UNGROUNDED_CLAIM")
    severity: str = Field(description="严重程度：error | warning")
    quoted_span: str = Field(description="原文中存在事实偏差或依据不足的具体片段")
    ground_truth: str = Field(description="BookFactState 或挂载表格对应的客观工程真值")
    fix_instruction: str = Field(description="外科手术式最小修订指令")


class SectionFactAuditResult(BaseModel):
    """单节事实验证与定点修订结构化结果。"""

    passed: bool = Field(description="该节是否完全符合工程真值且无表正冲突")
    issues: list[FactAuditIssue] = Field(default_factory=list, description="检出的事实问题列表")
    revised_paragraphs: list[str] = Field(
        default_factory=list,
        description="仅当 passed=false 时输出的修订后段落数组，保持原文结构、表号与国标编号不变",
    )


def should_fact_audit_section(section_code: str) -> bool:
    """判定该节是否属于需启用 FactAuditCritic 深度校核的工程/评价核心章节。"""
    code = (section_code or "").strip()
    if not code:
        return False
    return any(code == pfx or code.startswith(f"{pfx}.") for pfx in _KEY_FACT_AUDIT_PREFIXES)


def _format_fact_state_digest(fact_state: BookFactState) -> str:
    """将全书唯一真值状态机压缩为结构化审校清单。"""
    lines: list[str] = []
    if fact_state.risk_level:
        lines.append(f"- 风险类别：{fact_state.risk_level}")
    if fact_state.is_single_day_shift:
        lines.append("- 工作班制：单班常白班（严禁写成两班倒/三班倒/连续四班）")
    elif fact_state.is_multi_shift:
        lines.append("- 工作班制：多班制倒班")
    lines.append(
        "- 高毒物品涉及情况："
        + ("涉及（严禁写成不涉及或无高毒物品）" if fact_state.involves_highly_toxic else "不涉及高毒物品")
    )
    lines.append(
        "- 固定式有毒/可燃气体报警仪："
        + ("需设置固定式报警仪（见气体探测表）" if fact_state.requires_fixed_gas_alarm else "无须强制设固定式")
    )
    lines.append(
        "- 应急喷淋与洗眼器："
        + ("需配置（见应急设施表）" if fact_state.requires_eyewash else "无强腐蚀急性损伤物料强制要求")
    )
    if fact_state.wind_layout_non_compliant:
        lines.append("- 总体布局风向核查：存在不符合项（严禁写成总体布局完全符合/处于下风向无影响）")
    if fact_state.non_compliant_topics:
        lines.append("- 检查表客观不符合/待整改事项：" + "；".join(fact_state.non_compliant_topics[:8]))
    if fact_state.uses_manual_drum_feeding:
        lines.append("- 投料实况：存在人工开桶/拆袋/电子秤投料（严禁夸张为全流程全密闭管道自动投料）")
    if fact_state.has_vacuum_reaction:
        lines.append("- 工艺压力/时序：存在抽真空与氮气/正压出料等间歇切换工序")
    if fact_state.warehouse_only_fan_tokens:
        items = [f"{fan} -> 仅位于[{bldg}]" for fan, bldg in fact_state.warehouse_only_fan_tokens[:6]]
        lines.append("- 仓库/局部专用风机拓扑（严禁错配到其他车间）：" + "；".join(items))
    if fact_state.process_stack_bindings:
        items = [f"{op} -> 排气筒{stk}" for op, stk, _ in fact_state.process_stack_bindings[:8]]
        lines.append("- 废气排气筒唯一绑定（严禁跨工序串用排气筒编号）：" + "；".join(items))
    if fact_state.tank_media_bindings:
        items = [f"{area}: {'/'.join(meds)}" for area, meds in fact_state.tank_media_bindings[:6]]
        lines.append("- 罐区/储罐介质唯一绑定：" + "；".join(items))
    if fact_state.analog_exam_factors_text:
        lines.append(f"- 类比企业体检已覆盖因素：{fact_state.analog_exam_factors_text}")
    if fact_state.analog_differs_in_shift:
        lines.append("- 类比与本项目班制差异：存在班制/工时差异（须体现折减修正）")
    return "\n".join(lines)


def _format_mounted_tables_digest(mounted_tables: list[ReportTableData]) -> str:
    """提炼本节挂载表格的表头与关键数据行摘要，控制 Token 体积。"""
    if not mounted_tables:
        return "（本节无挂载确定性表格）"
    blocks: list[str] = []
    for tb in mounted_tables[:4]:
        hdr = " | ".join(str(c) for c in (tb.headers[-1] if tb.headers else []))
        row_lines = [" | ".join(str(c) for c in r) for r in tb.rows[:12]]
        if len(tb.rows) > 12:
            row_lines.append(f"...（其余 {len(tb.rows) - 12} 行略，全表共 {len(tb.rows)} 行）")
        blocks.append(f"[{tb.table_number} {tb.title}]\n表头：{hdr}\n" + "\n".join(row_lines))
    return "\n\n".join(blocks)


class FactAuditCritic:
    """独立事实验证与保真外科修订器（基于强推理模型或独立审查通道）。"""

    def __init__(self, auditor_client: LLMClient) -> None:
        self.auditor_client = auditor_client

    def audit_and_revise_section(
        self,
        sec: SectionDefinition,
        paragraphs: list[str],
        fact_state: BookFactState,
        card: EngineeringVerdictCard | None,
        mounted_tables: list[ReportTableData],
    ) -> tuple[list[str], list[FactAuditIssue], bool]:
        """审校单节段落；仅在安全无漂移时采纳修订稿，否则原样保留原文。

        返回 `(final_paragraphs, issues, revised_accepted)`。
        """
        if not paragraphs:
            return paragraphs, [], False

        orig_joined = "\n".join(paragraphs)
        card_digest = ""
        if card is not None:
            facts_preview = "；".join(card.engineering_facts[:3])
            card_digest = (
                f"核心结论：{card.conclusion.value}\n"
                f"核心事实：{facts_preview or '见下表'}\n"
                f"锁定关键数值：{card.locked_numbers}"
            )
        prompt = (
            f"请作为独立职业卫生资深总工审查员，核查《{sec.section_code} {sec.title}》正文是否严格忠实于下方工程真值与挂载表格。\n\n"
            f"【全书工程真值状态机（唯一真值来源）】\n{_format_fact_state_digest(fact_state)}\n\n"
            f"【本节工程判定卡】\n{card_digest or '（无）'}\n\n"
            f"【本节挂载确定性表格摘要】\n{_format_mounted_tables_digest(mounted_tables)}\n\n"
            f"【待审查正文段落（共 {len(paragraphs)} 段）】\n"
            + "\n".join(f"[{idx}] {p}" for idx, p in enumerate(paragraphs, 1))
            + "\n\n【审查与修订硬约束】\n"
            "1. 仅当原文确实存在事实矛盾、空间/排气筒拓扑张冠李戴、高毒/班制/符合性冲突或无依据编造具体实测值时，设 passed=false 并给出 issues 与 revised_paragraphs。\n"
            "2. 若正文忠实无矛盾，设 passed=true，revised_paragraphs 留空数组即可。\n"
            "3. 修订时只做最小外科改动：保留原文全部正确表号（表X.X-X）、现行国标编号与未被指错的工程参数；严禁将预评价“拟设置/待核定”篡改为“已实测达标”，严禁使用“落位、靶向、§、F.3.x、COSHH、EI1~EI4”等内部符号。"
        )
        system_prompt = (
            "你是独立第三方职业卫生技术审查专家，职责是抓出文稿与工程底表/事实真值之间的矛盾和拓扑错配。"
            "只输出符合 Schema 的 JSON。"
        )

        try:
            res = self.auditor_client.complete_structured(
                prompt,
                SectionFactAuditResult,
                system_prompt=system_prompt,
                temperature=0.1,
            )
        except Exception:
            return paragraphs, [], False

        if res.passed or not res.revised_paragraphs:
            return paragraphs, list(res.issues), False

        purified = apply_deterministic_humanizer(sec.section_code, "\n".join(res.revised_paragraphs))
        cand_paras = [p.strip() for p in purified.splitlines() if p.strip()]
        if not cand_paras:
            return paragraphs, list(res.issues), False

        cand_joined = "\n".join(cand_paras)
        if len(cand_joined) < max(50, int(len(orig_joined) * 0.45)):
            return paragraphs, list(res.issues), False

        drifts = verify_fact_and_certainty_lock(orig_joined, cand_joined)
        if drifts:
            # 若唯一漂移是被 issues 明确指认需纠正的错数本身，允许放行该错数修正；其余表号/国标/确定度红线一律回退
            quoted_nums: set[str] = set()
            for iss in res.issues:
                quoted_nums.update(_NUM_RE.findall(iss.quoted_span or ""))
            fatal_drifts: list[str] = []
            for d in drifts:
                if d.startswith("丢失或篡改原文数值：") and quoted_nums:
                    lost = {tok.strip() for tok in d.split("：", 1)[1].split(",") if tok.strip()}
                    if lost.issubset(quoted_nums):
                        continue
                fatal_drifts.append(d)
            if fatal_drifts:
                return paragraphs, list(res.issues), False

        return cand_paras, list(res.issues), True
