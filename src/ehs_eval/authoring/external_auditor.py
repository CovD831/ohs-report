"""整本报告外部大模型独立盲审引擎（防幻觉护栏 + 引用核真 + 模型自动回落）。

设计定位：
- 与 `authoring` 主写手及单节 `FactAuditCritic` 完全解耦，面向已导出 `.docx` 全文与全部表格执行
  主审专家级跨章/跨表盲审（不修改原文，只产出结构化可核验的盲审意见书）。
- 针对外部大模型（如 `Doubao-Seed-2.1-Pro-max`、`Doubao-Seed-Evolving-max`）的两类典型风险提供硬护栏：
  1. **长思考非流式超时风险**：强制走 `complete_text(..., stream=True)`（不发 `stream_options`），
     支持主模型异常/404/超时后按优先级自动回落至备选模型；
  2. **法规标准与 OEL 限值记忆幻觉风险**：调用前注入本地 `StandardsRepository` 现行标准白名单与
     本项目 `GBZ 2.1/2.2` 限值真值表；调用后由确定性核查器逐条验真 `quote` 原文锚点并标记疑似幻觉。
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Literal

from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from pydantic import BaseModel, Field, ValidationError, field_validator

from ehs_eval.domain.project_graph import CanonicalProjectGraph
from ehs_eval.knowledge.repository import StandardsRepository
from ehs_eval.llm import (
    LLMClient,
    LLMConfig,
    LLMResponseError,
    OpenAICompatibleLLMClient,
    extract_json_payload,
)
from ehs_eval.plugins.protocol import ReportEvaluationBundle

DEFAULT_EXTERNAL_AUDIT_MODELS: tuple[str, ...] = (
    "Doubao-Seed-2.1-Pro-max",
    "Doubao-Seed-Evolving-max",
)

_STD_CODE_RE = re.compile(r"(?:GBZ/T|GB/T|WS/T|AQ/T|HJ/T|GBZ|GB|WS|AQ|HJ)\s*[0-9]+(?:\.[0-9]+)?[—\-–][0-9]{4}")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_SPACE_RE = re.compile(r"\s+")
_SEG_SPLIT_RE = re.compile(r"[；;。\n]+|……|\.\.\.|[①②③④⑤⑥⑦⑧⑨⑩]")
_QUOTED_SPAN_RE = re.compile(r"[「“『\"]([^」”』\"\n]{2,120})[」”』\"]")

_SEVERITY_ALIAS_MAP: dict[str, Literal["致命", "重要", "一般"]] = {
    "致命": "致命",
    "关键": "致命",
    "严重": "致命",
    "fatal": "致命",
    "critical": "致命",
    "blocker": "致命",
    "重要": "重要",
    "major": "重要",
    "error": "重要",
    "high": "重要",
    "一般": "一般",
    "次要": "一般",
    "轻微": "一般",
    "minor": "一般",
    "warning": "一般",
    "low": "一般",
}

_WHITELISTED_2025_CODES: tuple[str, ...] = (
    "GBZ/T 196—2025",
    "GBZ 188—2025",
    "GB 18664—2025",
    "GB 38144—2025",
    "GB 23466—2025",
    "GBZ/T 229.1—2025",
    "GBZ/T 229.2—2025",
    "GBZ/T 229.3—2025",
)


class ExternalAuditDimensionScore(BaseModel):
    """分维度百分制评分条目。"""

    dimension: str
    max_score: int
    score: int
    note: str = ""


class ExternalAuditFinding(BaseModel):
    """外部盲审单条缺陷记录（带原文引用核真与幻觉拦截标记）。"""

    severity: Literal["致命", "重要", "一般"]
    category: str = Field(
        description="问题归类：数据一致 | 工程工艺 | 法规标准 | 评价结论 | 公文与AI味"
    )
    location: str = Field(description="定位：具体章节号或表格编号")
    quote: str = Field(description="原文精确摘录（必须与提交文本中原文原字一致）")
    conflict_basis: str = Field(description="客观冲突/错漏依据")
    suggestion: str = Field(description="具体可落地的修改建议")
    quote_verified: bool = False
    hallucination_warnings: list[str] = Field(default_factory=list)

    @field_validator("severity", mode="before")
    @classmethod
    def _normalize_severity(cls, v: object) -> str:
        raw = str(v or "").strip()
        low = raw.lower()
        if raw in _SEVERITY_ALIAS_MAP:
            return _SEVERITY_ALIAS_MAP[raw]
        if low in _SEVERITY_ALIAS_MAP:
            return _SEVERITY_ALIAS_MAP[low]
        for k, mapped in _SEVERITY_ALIAS_MAP.items():
            if k in raw or k in low:
                return mapped
        return "重要"


class RawExternalAuditPayload(BaseModel):
    """外部大模型返回的结构化盲审 JSON 契约。"""

    score_total: int = Field(ge=0, le=100)
    verdict: str = Field(description="通过 | 修改后通过 | 不通过")
    summary: str = ""
    dimension_scores: list[ExternalAuditDimensionScore] = Field(default_factory=list)
    findings: list[ExternalAuditFinding] = Field(default_factory=list)


class ExternalAuditReport(BaseModel):
    """完整落盘与汇总用的外部盲审报告对象。"""

    project_id: str
    docx_path: str
    model_used: str
    fallback_chain: list[str] = Field(default_factory=list)
    elapsed_s: float = 0.0
    extracted_chars: int = 0
    extracted_tables: int = 0
    extracted_blocks: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_chars: int = 0
    from_cache: bool = False
    score_total: int = Field(ge=0, le=100)
    verdict: str
    summary: str = ""
    dimension_scores: list[ExternalAuditDimensionScore] = Field(default_factory=list)
    findings: list[ExternalAuditFinding] = Field(default_factory=list)
    verified_quote_count: int = 0
    unverified_quote_count: int = 0
    hallucination_flagged_count: int = 0


def _normalize_for_match(text: str) -> str:
    """归一化空白与中英文标点，供原文引文核真比对。"""
    s = _SPACE_RE.sub("", text or "")
    s = (
        s.replace("—", "-")
        .replace("–", "-")
        .replace("−", "-")
        .replace("“", "'")
        .replace("”", "'")
        .replace("「", "'")
        .replace("」", "'")
        .replace("『", "'")
        .replace("』", "'")
        .replace('"', "'")
        .replace("（", "(")
        .replace("）", ")")
        .replace("：", ":")
        .replace("，", ",")
        .replace("；", ";")
    )
    return s


def _normalize_std_code(code: str) -> str:
    return _SPACE_RE.sub("", code or "").replace("—", "-").replace("–", "-").upper()


def extract_docx_full_text(docx_path: Path) -> tuple[str, int, int]:
    """按文档阅读顺序提取 `.docx` 全文及全部表格（合并单元格去重，避免宽表膨胀）。"""
    doc = Document(str(docx_path))
    lines: list[str] = []
    table_count = 0
    block_count = 0

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = para.text.strip()
            if text:
                lines.append(text)
                block_count += 1
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            table_count += 1
            block_count += 1
            rows_md: list[str] = []
            for row in tbl.rows:
                unique_cells: list[str] = []
                prev_tc = None
                for cell in row.cells:
                    if cell._tc is prev_tc:
                        continue
                    prev_tc = cell._tc
                    cell_text = " / ".join(
                        ln.strip() for ln in cell.text.splitlines() if ln.strip()
                    )
                    unique_cells.append(cell_text)
                if any(unique_cells):
                    rows_md.append(" | ".join(unique_cells))
            if rows_md:
                lines.append(f"\n[表格#{table_count}]\n" + "\n".join(rows_md) + "\n")

    return "\n".join(lines), table_count, block_count


_CHEM_FAMILY_OEL_ALIASES: tuple[tuple[tuple[str, ...], str, str | None], ...] = (
    (("氟化锂", "五氟化磷", "氟硼酸钾", "六氟磷酸锂"), "氟及其化合物（不含氟化氢）", None),
    (("三氧化二锑",), "锑及其化合物", None),
    (("碳酸钙粉尘", "碳酸钙"), "大理石粉尘", None),
    (("三氧化铬",), "三氧化铬、铬酸盐、重铬酸盐", "1333-82-0"),
    (("二苯甲烷-4,4-二异氰酸酯", "二苯基甲烷-4,4"), "二苯基甲烷二异氰酸酯", "101-68-8"),
    (("白炭黑", "非晶态", "沉淀二氧化硅"), "沉淀SiO2", "112926-00-8"),
    (("丁酮", "2-丁酮", "MEK"), "甲乙酮", "78-93-3"),
    (("盐酸", "氯化氢"), "氯化氢及盐酸", "7647-01-0"),
    (("氢氟酸", "无水氟化氢"), "氟化氢", "7664-39-3"),
    (("顺酐", "顺丁烯二酸酐"), "马来酸酐", "108-31-6"),
    (("苯酐",), "邻苯二甲酸酐", "85-44-9"),
)

_EXACT_ABBREV_OEL_ALIASES: dict[str, tuple[str, str | None]] = {
    "mdi": ("二苯基甲烷二异氰酸酯", "101-68-8"),
    "4,4-mdi": ("二苯基甲烷二异氰酸酯", "101-68-8"),
    "4,4'-mdi": ("二苯基甲烷二异氰酸酯", "101-68-8"),
    "二苯甲烷-4,4-二异氰酸酯": ("二苯基甲烷二异氰酸酯", "101-68-8"),
    "苯酚": ("酚", "108-95-2"),
    "tdi": ("甲苯二异氰酸酯", "584-84-9"),
    "hdi": ("六亚甲基二异氰酸酯", "822-06-0"),
    "mek": ("甲乙酮", "78-93-3"),
    "丁酮": ("甲乙酮", "78-93-3"),
    "ea": ("乙酸乙酯", "141-78-6"),
    "ba": ("乙酸丁酯", "123-86-4"),
    "mma": ("甲基丙烯酸甲酯", "80-62-6"),
    "nmp": ("N-甲基吡咯烷酮", "872-50-4"),
    "dmf": ("二甲基甲酰胺", "68-12-2"),
    "dmac": ("二甲基乙酰胺", "127-19-5"),
    "thf": ("四氢呋喃", "109-99-9"),
    "vcm": ("氯乙烯", "75-01-4"),
    "hf": ("氟化氢", "7664-39-3"),
    "hcl": ("氯化氢及盐酸", "7647-01-0"),
    "h2s": ("硫化氢", "7783-06-4"),
    "nh3": ("氨", "7664-41-7"),
    "co": ("一氧化碳", "630-08-0"),
    "nox": ("氮氧化物", "10102-44-0"),
    "丁二烯": ("1,3-丁二烯", "106-99-0"),
}

_HAZARD_DESC_PAREN_RE = re.compile(
    r"[（(](?:沸点[^）)]*|固态[^）)]*|微量[^）)]*|高毒|高危|重点关注|总尘|呼尘|富氮低氧[^）)]*|氮气置换[^）)]*|按[^）)]*计)[）)]$"
)

_NON_CHEMICAL_SCENARIO_FRAGMENTS: tuple[str, ...] = (
    "综合职业病危害信息",
    "急性灼伤",
    "缺氧",
    "肌肉骨骼",
    "电动工具噪声",
    "机械噪声",
    "吹扫高强度噪声",
    "局部钻孔微尘",
    "有机溶剂局部微量挥发气",
    "联动试车投料介质微量挥发物",
    "热解烟气",
)

_PHYSICAL_FACTOR_DEFAULT_OELS: dict[str, str] = {
    "噪声": "LEX,8h=85dB(A)(GBZ 2.2—2007)",
    "高温": "WBGT指数限值依据接触时间率与体力劳动强度按25~33℃分级控制(GBZ 2.2—2007)",
    "工频电场": "电场强度=5kV/m[频率50Hz, 8h工作场所](GBZ 2.2—2007)",
    "手传振动": "4h等能量频率计权振动加速度=5m/s²(GBZ 2.2—2007)",
    "电焊弧光": "8h辐照度=0.24μW/cm²；8h照射量=3.5mJ/cm²(GBZ 2.2—2007)",
    "紫外辐射": "8h辐照度=0.24μW/cm²；8h照射量=3.5mJ/cm²(GBZ 2.2—2007)",
}


def _strip_hazard_descriptor_suffix(name: str) -> str:
    s = (name or "").strip()
    while True:
        ns = _HAZARD_DESC_PAREN_RE.sub("", s).strip()
        if ns == s:
            break
        s = ns
    return s


def collect_project_hazard_entries(
    graph: CanonicalProjectGraph | None,
    bundle: ReportEvaluationBundle | None,
) -> list[tuple[str, str | None]]:
    """从项目数字底座与评价表格汇总危害因素及其 CAS 号（去重保序，自动按顿号/分号拆分多因子串）。"""
    cas_by_name: dict[str, str] = {}
    ordered: list[str] = []
    seen: set[str] = set()

    def _record_cas(raw_name: str | None, raw_cas: str | None) -> None:
        nm = _strip_hazard_descriptor_suffix(raw_name or "")
        cs = (raw_cas or "").strip()
        if nm and cs and cs not in ("—", "-", "/") and nm not in cas_by_name:
            cas_by_name[nm] = cs

    def _add(raw: str | None) -> None:
        raw_txt = (raw or "").strip()
        if not raw_txt:
            return
        # 若整格文本包含“受检相似危害因素：MDI、乙酸乙酯、...”等引导前缀，先抽取前缀后的实际因素列表
        for m_pref in re.finditer(
            r"(?:受检(?:相似)?危害因素|涉及(?:主要)?危害因素)[：:]\s*([^\n；;。]+)",
            raw_txt,
        ):
            _add(m_pref.group(1))
            raw_txt = raw_txt.replace(m_pref.group(0), "")
        # 始终按顿号/分号/换行拆分多因子串（不拆 ASCII 英文逗号，保护 1,3-丁二烯、N,N-二甲基甲酰胺）
        parts = re.split(r"[、；;\n]+", raw_txt)
        if len(parts) > 1:
            for part in parts:
                _add(part)
            return

        name = _strip_hazard_descriptor_suffix(raw_txt)
        if not name or name in ("—", "-", "/", "无", "无明确危害因素"):
            return
        if re.fullmatch(r"[\d.\s%]+", name):
            return
        if len(name) > 32 or any(
            skip in name
            for skip in (
                "详见",
                "详细见",
                "不直接接触",
                "正常情况",
                "异常情况",
                "汇总",
                "视屏作业",
                "环境巡检",
                "定期检测",
                "根据检测结果",
                *_NON_CHEMICAL_SCENARIO_FRAGMENTS,
            )
        ):
            return
        # 若为纯英文常用简写且已有规范名映射到同一物质，仍保留简写或其规范名用于限值查重
        if name not in seen:
            seen.add(name)
            ordered.append(name)

    if graph is not None:
        for mat in graph.materials:
            cas_list = getattr(mat, "cas_numbers", None) or []
            if cas_list and mat.name:
                _record_cas(mat.name, cas_list[0])
        for h in graph.confirmed_focus_hazards:
            _add(h)
        for post in graph.workforce_posts:
            for h in post.declared_hazards:
                _add(h)
        for line in graph.process_lines:
            for step in line.steps:
                for h in step.explicit_hazards_from_source:
                    _add(h)
        ab = getattr(graph, "analogous_benchmark", None)
        if ab is not None:
            for ab_field in (
                getattr(ab, "testing_report_code", None),
                getattr(ab, "analogous_hazards_text", None),
            ):
                if ab_field and "危害因素" in ab_field:
                    _add(ab_field)

    if bundle is not None:
        for tb in bundle.tables:
            if tb.table_id in ("T_CONSTRUCTION_HAZARDS", "T_WARNING_SIGNS"):
                continue
            header_row = tb.headers[-1] if tb.headers else []
            target_cols: list[int] = []
            cas_col: int | None = None
            for idx, col_title in enumerate(header_row):
                ct = str(col_title)
                if any(
                    k in ct
                    for k in ("危害因素", "有害因素", "物质名称", "因素名称", "探测介质", "监测项目", "物理因素")
                ):
                    target_cols.append(idx)
                if cas_col is None and "CAS" in ct.upper():
                    cas_col = idx
            if tb.table_id == "T_ANALOG_MON_COMPLIANCE":
                for row in tb.rows:
                    for cell in row:
                        if "危害因素" in str(cell):
                            _add(str(cell))
            if not target_cols:
                continue
            for row in tb.rows:
                for tc in target_cols:
                    if tc >= len(row):
                        continue
                    cell_val = str(row[tc]).strip()
                    if cas_col is not None and cas_col < len(row) and "、" not in cell_val:
                        _record_cas(cell_val, str(row[cas_col]))
                    _add(cell_val)

    return [(name, cas_by_name.get(name)) for name in ordered]


def collect_project_hazard_names(
    graph: CanonicalProjectGraph | None,
    bundle: ReportEvaluationBundle | None,
) -> list[str]:
    """从项目数字底座与评价表格汇总本报告涉及的危害因素清单（去重保序）。"""
    return [name for name, _ in collect_project_hazard_entries(graph, bundle)]


def _lookup_oel_with_cas_and_family(
    kb: StandardsRepository,
    hname: str,
    cas: str | None = None,
) -> tuple[list, str | None]:
    """按名称+CAS 查限值，若未直接命中则按工程简写/GBZ 2.1 同族化合物兜底检索。"""
    clean_name = _strip_hazard_descriptor_suffix(hname)
    recs = kb.lookup_oel(clean_name, cas=cas)
    if recs:
        return recs, None
    low = clean_name.lower()
    if low in _EXACT_ABBREV_OEL_ALIASES:
        target_nm, target_cas = _EXACT_ABBREV_OEL_ALIASES[low]
        recs = kb.lookup_oel(target_nm, cas=target_cas)
        if recs:
            return recs, f"即 {target_nm}"
    for tokens, alias_name, alias_cas in _CHEM_FAMILY_OEL_ALIASES:
        if any(tok.lower() in low for tok in tokens):
            recs = kb.lookup_oel(alias_name, cas=alias_cas)
            if recs:
                return recs, f"按 {alias_name} 核定"
    if "其他粉尘" in clean_name and clean_name != "其他粉尘":
        recs = kb.lookup_oel("其他粉尘", cas=None)
        if recs:
            return recs, "按 其他粉尘 核定"
    return [], None


def build_audit_reference_sheet(
    kb: StandardsRepository,
    graph: CanonicalProjectGraph | None = None,
    bundle: ReportEvaluationBundle | None = None,
    *,
    strict_final: bool = False,
) -> tuple[str, set[str], set[str]]:
    """构造挂载给外部盲审模型的本地权威真值基准卡，防止标准年代与 OEL 限值幻觉。"""
    active_stds = kb.select_applicable_technical_standards(
        has_toxic_chemicals=True,
        has_dust=True,
        has_noise=True,
        has_high_temp=True,
        has_hazchem=True,
    )
    whitelisted_codes: set[str] = set()
    for line in active_stds:
        for m in _STD_CODE_RE.findall(line):
            whitelisted_codes.add(_normalize_std_code(m))

    hazard_entries = collect_project_hazard_entries(graph, bundle)
    oel_lines: list[str] = []
    no_oel_factors: set[str] = set()
    for hname, hcas in hazard_entries:
        recs, alias_note = _lookup_oel_with_cas_and_family(kb, hname, hcas)
        if recs:
            summary_parts = [
                f"{r.oel_type}={r.value_raw}{r.unit}"
                + (f"[{r.conditions}]" if r.conditions else "")
                + f"({r.source_standard})"
                for r in recs[:8]
            ]
            note_prefix = f"[{alias_note}] " if alias_note else ""
            oel_lines.append(f"- {hname}: {note_prefix}" + "；".join(summary_parts))
        elif hname in _PHYSICAL_FACTOR_DEFAULT_OELS:
            oel_lines.append(f"- {hname}: {_PHYSICAL_FACTOR_DEFAULT_OELS[hname]}")
        else:
            no_oel_factors.add(hname)
            if "N-甲基吡咯烷酮" in hname or "氮甲基吡咯烷酮" in hname:
                no_oel_factors.add("NMP")
            oel_lines.append(
                f"- {hname}: 【GBZ 2.1—2019 未收录限值；严禁凭记忆编造其国标 PC-TWA / PC-STEL / MAC 数值】"
            )

    scope_rule = (
        "3. 【送审/最终版法定形式要求】：当前按最终交付版审查，若存在机构名称占位或签字栏空白需如实指出。"
        if strict_final
        else "3. 【送审初稿边界（禁止无效扣分）】：本次送审稿中封面/声明页的「职业卫生技术服务评价机构」名称占位、空白签字盖章栏属于刻意脱敏/送审前占位，**严禁因此扣分或列为致命/重要问题**；请把全部精力放在跨章一致性、工程工艺/通风/防护/应急逻辑、法规条款、数值演算及文字语病上。"
    )

    sheet_lines = [
        "=== 本地权威真值基准卡（审查裁判红线，绝对优先于你的记忆） ===",
        "1. 【已核验现行有效标准白名单】（以下标准——含全部 2025 年新版——均已由本地权威标准库核验为现行有效；严禁将其标注为「待核实」「未发布」「现行仍为2007/2014版」或「无效标准」）：",
        *[f"  - {item}" for item in active_stds],
        "2. 【防标准幻觉铁律】：① `GBZ 158—2003`《工作场所职业病危害警示标识》目前仍然现行有效，国家尚未正式颁布 `GBZ 158—2024`；② `GBZ 2.2—2007` 第10.2.2条确有法定条文“本地区室外通风设计温度 ≥30℃ 时，WBGT 指数限值相应增加 1℃”，严禁宣称无该条款；③ `GBZ/T 298—2017` 附录 F 半定量风险评估接触比值/接触指数法中，法定综合风险指数计算公式确为 R = √(HR × ER) = (HR × ER)^(1/2)（计算结果四舍五入取整 1～5 级对照表 F.6），严禁将其误判为“仅能按 R = HR × ER 直接相乘”；④ `GBZ/T 205—2007` 全称为《密闭空间作业职业危害防护规范》，`GBZ/T 206—2007` 全称为《密闭空间直读式仪器气体检测规范》。",
        scope_rule,
        "4. 【本项目已识别职业病危害因素 GBZ 2.1—2019 / GBZ 2.2—2007 限值真值表】：",
        *(oel_lines if oel_lines else ["- （未提供前置图谱/表格清单，如核查限值请严格以原文依据及确凿国标条文为准）"]),
    ]
    return "\n".join(sheet_lines), whitelisted_codes, no_oel_factors


def verify_audit_findings(
    findings: list[ExternalAuditFinding],
    full_text: str,
    *,
    whitelisted_codes: set[str],
    no_oel_factors: set[str],
) -> list[ExternalAuditFinding]:
    """对每条外部审查发现执行原文引文核真与反幻觉告警标注。"""
    norm_full = _normalize_for_match(full_text)
    normalized_whitelist = {_normalize_std_code(c) for c in whitelisted_codes}
    for c in _WHITELISTED_2025_CODES:
        normalized_whitelist.add(_normalize_std_code(c))

    verified: list[ExternalAuditFinding] = []
    for item in findings:
        quote_ok = False
        raw_quote = (item.quote or "").strip()
        norm_quote = _normalize_for_match(raw_quote)
        if norm_quote and len(norm_quote) >= 4 and norm_quote in norm_full:
            quote_ok = True
        elif raw_quote:
            quoted_spans = [
                _normalize_for_match(s)
                for s in _QUOTED_SPAN_RE.findall(raw_quote)
                if len(_normalize_for_match(s)) >= 2
            ]
            seg_candidates = [
                _normalize_for_match(s)
                for s in _SEG_SPLIT_RE.split(raw_quote)
                if len(_normalize_for_match(s)) >= 6
            ]
            if seg_candidates:
                matched = sum(1 for seg in seg_candidates if seg in norm_full)
                if matched >= 1 and (len(seg_candidates) == 1 or matched * 2 >= len(seg_candidates)):
                    quote_ok = True
            if not quote_ok and quoted_spans:
                matched_spans = sum(1 for sp in quoted_spans if sp in norm_full)
                if matched_spans >= 1 and matched_spans * 2 >= len(quoted_spans):
                    quote_ok = True

        warnings: list[str] = list(item.hallucination_warnings)
        combined_text = "\n".join([item.location, item.quote, item.conflict_basis, item.suggestion])
        combined_norm = _normalize_std_code(combined_text)

        # 1. GBZ 158—2024 幻觉检测
        if "GBZ158-2024" in combined_norm or "GBZ158—2024" in combined_text or (
            ("GBZ158-2003" in combined_norm or "GBZ158" in combined_norm)
            and any(k in combined_text for k in ("失效", "废止", "已被", "代替", "替代"))
        ):
            warnings.append("疑似标准幻觉：GBZ 158—2003 现行有效，不存在 GBZ 158—2024")

        # 2. 对白名单内 2025 版标准误报「待核实/未发布/失效」检测
        if any(
            kw in combined_text
            for kw in ("待核实", "未发布", "尚未发布", "尚未实施", "无效标准", "现行仍为2007", "现行仍为2014", "现行有效版本为GBZ")
        ):
            found_2025 = [
                c for c in _WHITELISTED_2025_CODES if _normalize_std_code(c) in combined_norm
            ]
            if found_2025 or ("2025版" in combined_text and any(c in normalized_whitelist for c in normalized_whitelist if "2025" in c)):
                warnings.append(
                    f"疑似过时知识误报：相关 2025 版标准（{', '.join(found_2025) or '白名单标准'}）已在本地权威库核验为现行有效"
                )

        # 3. 无国标限值物质编造 GBZ 2.1 PC-TWA/PC-STEL/MAC 数值幻觉检测
        has_oel_claim = (
            ("GBZ2.1" in combined_norm or "GBZ 2.1" in combined_text)
            and any(k in combined_text.upper() for k in ("PC-TWA", "PC-STEL", "MAC"))
            and any(k in combined_text for k in ("明确规定", "规定", "限值为", "为10", "为20", "限值引用错误"))
        )
        if has_oel_claim:
            hit_factors = [
                f for f in sorted(no_oel_factors) if len(f) >= 2 and f.upper() in combined_text.upper()
            ]
            if hit_factors:
                warnings.append(
                    f"疑似限值幻觉：本地 GBZ 2.1—2019 真值库未收录 {', '.join(hit_factors)} 职业接触限值"
                )

        # 4. GBZ 2.2—2007 §10.2.2 室外设计温度>=30℃ WBGT 加 1℃ 误判检测
        if "WBGT" in combined_text.upper() and "30" in combined_text and any(
            k in combined_text
            for k in (
                "无室外温度超30",
                "无此条款",
                "自行调整标准限值",
                "擅自放宽限值",
                "不存在加1℃",
                "10.2.2条不存在",
                "无10.2.2",
                "不存在10.2.2",
            )
        ):
            warnings.append("疑似标准条款误报：GBZ 2.2—2007 第10.2.2条确规定室外通风设计温度≥30℃时WBGT限值增加1℃")

        # 5. GBZ/T 298—2017 附录 F R = √(HR×ER) 半定量开方公式误判检测
        if (
            any(k in combined_text for k in ("298", "HR", "ER", "半定量", "风险指数"))
            and any(k in combined_text for k in ("开方", "平方根", "√", "HR×ER", "HR*ER", "HR × ER"))
            and any(k in combined_text for k in ("并非开方", "无开方", "直接相乘", "应为HR×ER", "应为 HR×ER", "公式错误", "计算错误", "错误", "不应开方", "算术"))
        ):
            warnings.append(
                "疑似标准条款误报：GBZ/T 298—2017 附录 F 法定公式确为 R = √(HR×ER)（四舍五入取整 1~5 级），非直接 R = HR×ER"
            )

        verified.append(
            item.model_copy(
                update={
                    "quote_verified": quote_ok,
                    "hallucination_warnings": list(dict.fromkeys(warnings)),
                }
            )
        )
    return verified


def parse_external_audit_json(raw_text: str) -> RawExternalAuditPayload:
    """稳健解析外部模型返回的盲审 JSON（支持代码围栏剥离、外层大括号提取与控制符清洗）。"""
    candidate = extract_json_payload(raw_text or "")
    try:
        return RawExternalAuditPayload.model_validate_json(candidate)
    except ValidationError:
        pass

    start = (raw_text or "").find("{")
    end = (raw_text or "").rfind("}")
    if start != -1 and end > start:
        sliced = raw_text[start : end + 1]
        try:
            return RawExternalAuditPayload.model_validate_json(sliced)
        except ValidationError:
            cleaned = _CONTROL_CHAR_RE.sub("", sliced)
            try:
                data = json.loads(cleaned)
                return RawExternalAuditPayload.model_validate(data)
            except Exception as exc:
                raise LLMResponseError(f"外部盲审 JSON 解析失败: {exc}") from exc

    raise LLMResponseError("外部盲审返回内容未包含可解析的 JSON 对象")


def _build_blind_audit_prompts(
    full_text: str,
    table_count: int,
    reference_sheet: str,
) -> tuple[str, str]:
    system_prompt = f"""你是中国省级职业卫生专家库资深主审总工（具备20年以上化工及制造业职业病危害预评价报告评审经验）。
你现在对一份《建设项目职业病危害预评价报告书》全文及全部表格执行**严苛、客观、可核验的外部独立盲审**。

{reference_sheet}

审查硬性纪律（必须严格遵守）：
1. **只报可核验的真问题，严禁凑数与空话**：禁止输出“建议进一步细化防护措施”“需加强培训管理”之类放之四海而皆准的套话；禁止编造原文中不存在的数字或句子。
2. **原文精确摘录铁律**：每条 `quote` 字段必须**逐字照抄**提交文本中的真实短句、表格行或笔误词句（可用 `；` 分隔多处对比摘录），程序将逐字比对全文核真，切勿概括或改写原话。
3. **只输出唯一合法 JSON 对象**：不要输出任何前置说明、不要使用 ```json 代码块围栏。JSON 必须严格匹配以下结构：
{{
  "score_total": <0~100整数，等于五个维度得分之和>,
  "verdict": "通过" | "修改后通过" | "不通过",
  "summary": "<150字以内的主审总体定性评价>",
  "dimension_scores": [
    {{"dimension": "跨章节与表正数据一致性", "max_score": 25, "score": <整数>, "note": "<扣分/核查要点>"}},
    {{"dimension": "工程工艺与防护应急逻辑自洽性", "max_score": 25, "score": <整数>, "note": "<扣分/核查要点>"}},
    {{"dimension": "法规标准与职业卫生技术合规性", "max_score": 20, "score": <整数>, "note": "<扣分/核查要点>"}},
    {{"dimension": "评价结论合规性与严密性", "max_score": 15, "score": <整数>, "note": "<扣分/核查要点>"}},
    {{"dimension": "公文质量与去AI味审校", "max_score": 15, "score": <整数>, "note": "<扣分/核查要点>"}}
  ],
  "findings": [
    {{
      "severity": "致命" | "重要" | "一般",
      "category": "数据一致" | "工程工艺" | "法规标准" | "评价结论" | "公文与AI味",
      "location": "<具体章节号/表号>",
      "quote": "<逐字照抄原文精确关键摘录>",
      "conflict_basis": "<客观冲突、错漏或标准条文依据>",
      "suggestion": "<可落地修改建议>"
    }}
  ]
}}"""

    user_prompt = (
        f"以下为待盲审《建设项目职业病危害预评价报告书》完整提取文本"
        f"（共 {len(full_text)} 字，含 [表格#1]~[表格#{table_count}]）。"
        "请你逐章通读表正联动核验，直接输出 JSON 盲审结果：\n\n"
        f"=== 报告全文开始 ===\n{full_text}\n=== 报告全文结束 ==="
    )
    return system_prompt, user_prompt


def run_external_blind_audit(
    *,
    docx_path: Path,
    project_id: str,
    kb: StandardsRepository,
    graph: CanonicalProjectGraph | None = None,
    bundle: ReportEvaluationBundle | None = None,
    models: list[str] | None = None,
    timeout_seconds: float = 480.0,
    strict_final: bool = False,
    bypass_cache: bool = False,
    raw_output_path: Path | None = None,
    client: LLMClient | None = None,
) -> ExternalAuditReport:
    """对单份 `.docx` 报告执行整本外部大模型流式盲审（含模型回落与确定性引用核真）。"""
    full_text, table_count, block_count = extract_docx_full_text(docx_path)
    reference_sheet, whitelisted_codes, no_oel_factors = build_audit_reference_sheet(
        kb, graph, bundle, strict_final=strict_final
    )
    system_prompt, user_prompt = _build_blind_audit_prompts(
        full_text, table_count, reference_sheet
    )

    candidate_models = list(models or DEFAULT_EXTERNAL_AUDIT_MODELS)
    if not candidate_models:
        candidate_models = list(DEFAULT_EXTERNAL_AUDIT_MODELS)

    base_cfg = LLMConfig.from_env()
    last_err: Exception | None = None
    tried_models: list[str] = []

    for idx, model_name in enumerate(candidate_models):
        tried_models.append(model_name)
        active_client: LLMClient
        if client is not None:
            active_client = client
        else:
            cfg = LLMConfig(
                base_url=base_cfg.base_url,
                api_key=base_cfg.api_key,
                model=model_name,
                timeout_seconds=timeout_seconds,
                max_retries=2,
                temperature=0.15,
                cache_enabled=base_cfg.cache_enabled,
                cache_dir=base_cfg.cache_dir,
                stream=True,
            )
            active_client = OpenAICompatibleLLMClient(cfg)

        t0 = time.monotonic()
        try:
            resp = active_client.complete_text(
                user_prompt,
                system_prompt=system_prompt,
                temperature=0.15,
                bypass_cache=bypass_cache,
                write_cache=True,
                stream=True,
            )
            if raw_output_path is not None:
                raw_output_path.parent.mkdir(parents=True, exist_ok=True)
                raw_output_path.write_text(resp.content, encoding="utf-8")
            parsed = parse_external_audit_json(resp.content)
            elapsed_s = round(time.monotonic() - t0, 2)
            checked_findings = verify_audit_findings(
                parsed.findings,
                full_text,
                whitelisted_codes=whitelisted_codes,
                no_oel_factors=no_oel_factors,
            )
            verified_cnt = sum(1 for f in checked_findings if f.quote_verified)
            unverified_cnt = len(checked_findings) - verified_cnt
            hallucination_cnt = sum(1 for f in checked_findings if f.hallucination_warnings)
            return ExternalAuditReport(
                project_id=project_id,
                docx_path=str(docx_path),
                model_used=resp.model or model_name,
                fallback_chain=tried_models,
                elapsed_s=elapsed_s,
                extracted_chars=len(full_text),
                extracted_tables=table_count,
                extracted_blocks=block_count,
                prompt_tokens=resp.prompt_tokens,
                completion_tokens=resp.completion_tokens,
                reasoning_chars=resp.reasoning_chars,
                from_cache=resp.from_cache,
                score_total=parsed.score_total,
                verdict=parsed.verdict,
                summary=parsed.summary,
                dimension_scores=parsed.dimension_scores,
                findings=checked_findings,
                verified_quote_count=verified_cnt,
                unverified_quote_count=unverified_cnt,
                hallucination_flagged_count=hallucination_cnt,
            )
        except Exception as exc:
            last_err = exc
            if idx + 1 < len(candidate_models):
                print(
                    f"[external_audit] 模型 {model_name} 审查失败（{type(exc).__name__}: {exc}），回落至 {candidate_models[idx + 1]}...",
                    flush=True,
                )
                continue
            raise

    assert last_err is not None
    raise last_err


def _esc_md_cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", "<br>").strip()


def render_single_audit_markdown(report: ExternalAuditReport) -> str:
    """将单项目外部盲审结果渲染为可读 Markdown 审查意见书。"""
    total_f = len(report.findings)
    sev_counts = Counter(f.severity for f in report.findings)
    verify_pct = (
        f"{report.verified_quote_count}/{total_f} ({round(report.verified_quote_count * 100 / total_f)}%)"
        if total_f
        else "0/0 (100%)"
    )

    lines: list[str] = [
        f"# 外部盲审意见书：{report.project_id}",
        "",
        f"- **审查模型**：`{report.model_used}`（调用链：`{' -> '.join(report.fallback_chain)}`）",
        f"- **耗时 / 缓存**：{report.elapsed_s:.2f}s（from_cache={report.from_cache}）",
        f"- **输入规模**：{report.extracted_chars:,} 字 / {report.extracted_tables} 张表 / {report.extracted_blocks} 块"
        + (
            f"（prompt={report.prompt_tokens}, completion={report.completion_tokens}, reasoning_chars={report.reasoning_chars}）"
            if report.prompt_tokens is not None
            else f"（reasoning_chars={report.reasoning_chars}）"
        ),
        f"- **百分制总分 / 判定**：**{report.score_total} 分** — **{report.verdict}**",
        f"- **问题统计**：共 {total_f} 项（致命 {sev_counts.get('致命', 0)} / 重要 {sev_counts.get('重要', 0)} / 一般 {sev_counts.get('一般', 0)}）｜原文引文核真率 **{verify_pct}**｜疑似幻觉误报拦截 **{report.hallucination_flagged_count} 项**",
        "",
    ]
    if report.summary:
        lines.extend([f"> **主审总评**：{report.summary}", ""])

    if report.dimension_scores:
        lines.extend(
            [
                "## 分维度评分",
                "",
                "| 维度 | 满分 | 得分 | 说明 |",
                "| :--- | :---: | :---: | :--- |",
            ]
        )
        for d in report.dimension_scores:
            lines.append(
                f"| {_esc_md_cell(d.dimension)} | {d.max_score} | {d.score} | {_esc_md_cell(d.note)} |"
            )
        lines.append("")

    for sev in ("致命", "重要", "一般"):
        group = [f for f in report.findings if f.severity == sev]
        lines.append(f"## {sev}问题（{len(group)} 项）")
        lines.append("")
        if not group:
            lines.append("（无）")
            lines.append("")
            continue
        lines.extend(
            [
                "| 序号 | 归类 | 定位 | 原文摘录 | 核真与防幻觉状态 | 客观依据 | 修改建议 |",
                "| :---: | :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for idx, f in enumerate(group, start=1):
            badge = "✅ 原文已核验" if f.quote_verified else "⚠️ 原文待复核"
            if f.hallucination_warnings:
                badge += "<br>🚨 " + "；".join(f.hallucination_warnings)
            lines.append(
                f"| {idx} | {_esc_md_cell(f.category)} | {_esc_md_cell(f.location)} | "
                f"{_esc_md_cell(f.quote)} | {badge} | {_esc_md_cell(f.conflict_basis)} | "
                f"{_esc_md_cell(f.suggestion)} |"
            )
        lines.append("")

    return "\n".join(lines)


def render_unified_summary_markdown(reports: list[ExternalAuditReport]) -> str:
    """将多项目外部盲审结果聚合为跨项目统一诊断报告。"""
    lines: list[str] = [
        "# 跨项目外部大模型统一盲审汇总报告",
        "",
        "## 一、4 项目盲审总览计分板",
        "",
        "| 项目 ID | 提取字数 | 使用模型 | 耗时(s) | 总分 | 判定 | 致命/重要/一般 | 引文核真率 | 幻觉拦截 |",
        "| :--- | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in reports:
        sc = Counter(f.severity for f in r.findings)
        tf = len(r.findings)
        vpct = f"{r.verified_quote_count}/{tf}" if tf else "0/0"
        lines.append(
            f"| `{r.project_id}` | {r.extracted_chars:,} | `{r.model_used}` | {r.elapsed_s:.1f} | "
            f"**{r.score_total}** | {r.verdict} | "
            f"{sc.get('致命', 0)} / {sc.get('重要', 0)} / {sc.get('一般', 0)} | "
            f"{vpct} | {r.hallucination_flagged_count} |"
        )
    lines.append("")

    # 分离已核验非幻觉高信噪比问题与被拦截疑似误报
    clean_by_cat: dict[str, list[tuple[str, ExternalAuditFinding]]] = defaultdict(list)
    flagged_hallucinations: list[tuple[str, ExternalAuditFinding]] = []
    for r in reports:
        for f in r.findings:
            if f.hallucination_warnings:
                flagged_hallucinations.append((r.project_id, f))
            else:
                clean_by_cat[f.category or "其他"].append((r.project_id, f))

    sev_rank = {"致命": 0, "重要": 1, "一般": 2}
    lines.extend(["## 二、按归类聚类的实存问题清单（已隔离防幻觉误报）", ""])
    if not clean_by_cat:
        lines.append("（无已识别的非幻觉问题）")
        lines.append("")
    else:
        for cat in sorted(clean_by_cat.keys()):
            items = sorted(
                clean_by_cat[cat],
                key=lambda x: (sev_rank.get(x[1].severity, 9), not x[1].quote_verified, x[0]),
            )
            lines.append(f"### {cat}（{len(items)} 项）")
            lines.append("")
            lines.extend(
                [
                    "| 项目 | 等级 | 核真 | 定位 | 客观冲突/错漏摘要 | 修改建议 |",
                    "| :--- | :---: | :---: | :--- | :--- | :--- |",
                ]
            )
            for pid, f in items:
                vbadge = "✅" if f.quote_verified else "⚠️"
                lines.append(
                    f"| `{pid}` | {f.severity} | {vbadge} | {_esc_md_cell(f.location)} | "
                    f"{_esc_md_cell(f.conflict_basis)} | {_esc_md_cell(f.suggestion)} |"
                )
            lines.append("")

    lines.extend([f"## 三、防幻觉护栏隔离区（{len(flagged_hallucinations)} 项疑似审查模型误报）", ""])
    if not flagged_hallucinations:
        lines.append("（本次统一盲审未触发防幻觉告警，所有输出均符合本地权威标准/限值基准。）")
        lines.append("")
    else:
        lines.extend(
            [
                "| 项目 | 模型原判等级 | 定位 | 告警原因 | 原审查意见摘要 |",
                "| :--- | :---: | :--- | :--- | :--- |",
            ]
        )
        for pid, f in flagged_hallucinations:
            lines.append(
                f"| `{pid}` | {f.severity} | {_esc_md_cell(f.location)} | "
                f"{_esc_md_cell('；'.join(f.hallucination_warnings))} | "
                f"{_esc_md_cell(f.conflict_basis)} |"
            )
        lines.append("")

    return "\n".join(lines)
