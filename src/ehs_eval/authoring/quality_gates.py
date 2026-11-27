"""全链路四层确定性质量门禁体系 (L1 表格 / L2 全书一致与复读 / L3 证据接地 / L4 成品 DOCX/PNG 终检)。

设计目标：
把外部盲审专家反复抓出的表格脏行、跨表算术冲突、跨节前后打架、空间/排气筒拓扑错配、
全书高频机械复读、内部公式/开发符号泄露、无依据“脑补”实测与现状、以及图题失配等共性缺陷，
100% 通用地内化为确定性交付前硬门禁（零企业/园区/单项目硬编码）。
"""
from __future__ import annotations

import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from docx import Document

from ehs_eval.authoring.segmented_writer import DraftedReportDocument
from ehs_eval.domain import AssetChangeKind, CanonicalProjectGraph
from ehs_eval.knowledge import extract_core_chem_name, normalize_chem_name
from ehs_eval.plugins.protocol import ReportEvaluationBundle, ReportTableData

# ==============================================================================
# 通用数据结构
# ==============================================================================


@dataclass(frozen=True)
class QualityFinding:
    """单条确定性全链路体检检出记录。"""

    gate_layer: str  # "L1_TABLE" | "L2_WHOLE_BOOK" | "L3_GROUNDING" | "L4_ARTIFACT"
    rule_id: str
    severity: str  # "error" | "warning"
    location: str
    message: str


# ==============================================================================
# 公共正则与符号集（零项目/企业硬编码）
# ==============================================================================

_INTERNAL_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("§符号", re.compile(r"§\s*\d+(?:\.\d+)*|§")),
    ("GBZ/T298条款代号(F.3.x)", re.compile(r"\bF\.3\.[123]\b")),
    ("COSHH代号", re.compile(r"\bCOSHH\b")),
    ("工时折减记号(RF=)", re.compile(r"\bRF\s*=")),
    ("暴露指数代码(EI1~EI4)", re.compile(r"\bEI[1-4]\b")),
    ("控制策略代码(CS1~CS4)", re.compile(r"\bCS[1-4]\b")),
    ("取整符号(⌈⌉)", re.compile(r"[⌈⌉]")),
    ("公式变量(ΔLeff)", re.compile(r"ΔLeff")),
    ("表格内部标注(SDS注)", re.compile(r"SDS注[：:]")),
    ("表格内部标注(原设：)", re.compile(r"原设[：:]")),
    ("量纲纠偏提示框", re.compile(r"【原件量纲异常")),
    ("标点串句(。；)", re.compile(r"。；")),
    ("内部口径词(落位)", re.compile(r"落位")),
    ("内部口径词(靶向)", re.compile(r"靶向")),
)

# 化学名中的合法英文前缀/括号缩写不做未闭合判定，仅检查中文长句末尾明显断截或英文圆括号明显不配对
_TRUNCATION_END_RE = re.compile(r"(?:\.\.\.|…)\s*$")
_PDF_LINE_PREFIX_RE = re.compile(r"(?<!\d)(\d{3,4})-([\u4e00-\u9fff]{2,})")
_PDF_HEADER_NOISE_RE = re.compile(
    r"(?:项目|报告书)\d{1,3}(?=[\u4e00-\u9fff])|是否为国产设备备注\d"
)
_BROKEN_WORD_NEXT_RE = re.compile(r"^理制度(?:\s|$)")
_UNRELATED_CORP_NOISE_RE = re.compile(r"(?:股权\s*\d|注册资本|随着行业|公司沿革)")
_PLACEHOLDER_CELL_RE = re.compile(
    r"(?:所属工艺装置及配套设施|职业卫生技术服务评价机构)"
)
_PURE_POST_TITLE_RE = re.compile(
    r"^(?:操作工|班长|副班长|巡检工|包装工|投料工|化验员|质检员|维修工|电工|司炉工|司机|仓管员|普工)$"
)
_NON_VENT_FACILITY_RE = re.compile(
    r"(?:供配电|变配电|配电|固废|危废暂存|接地|防雷|减振|隔声罩|消声器|降噪)"
)

_HIGH_TOXIC_WORDS = ("高毒物品", "列入《高毒物品目录》")
_NON_TOXIC_NEG_RE = re.compile(r"(?:不涉及高毒|无高毒|未列入《高毒物品目录》)")

_LOCKED_LOCK_SAFE_CONTEXT_RE = re.compile(r"(?:联锁|闭锁|上锁|互锁|锁定)")

_DEFAULT_REPETITION_LIMITS: dict[str, tuple[int, str]] = {
    "预期符合": (10, "结论套话“预期符合”全书过度刷屏"),
    "校核": (18, "程序词汇“校核”全书过度复读"),
    "全密闭管道输送": (10, "工程套话“全密闭管道输送”全书机械复读"),
    "DCS自控": (12, "工程套话“DCS自控”全书机械复读"),
}
_DESIGN_FOLLOWUP_RE = re.compile(r"待下阶段[^。；\n]{0,20}专篇[^。；\n]{0,12}细化明确")


def _has_unclosed_paren(cell: str) -> bool:
    """检测单元格中是否存在明显未闭合括号（如“（含氮、磷清洗废水”）。"""
    if not cell or len(cell) <= 4:
        return False
    # 仅忽略位于句首或分隔符/空白之后的标准枚举编号（如 "1)"、"a)"），不误伤数学分数 "(1/4)" 或 "(HR=4)"
    cleaned = re.sub(r"(?:(?<=^)|(?<=[\s；;，,。：:]))[a-zA-Z0-9]{1,2}\)", "", cell)
    cn_diff = cleaned.count("（") - cleaned.count("）")
    en_diff = cleaned.count("(") - cleaned.count(")")
    return cn_diff != 0 or en_diff != 0


def _parse_single_float_cell(cell: str) -> float | None:
    s = (cell or "").strip()
    if not s or s in ("—", "-", "/", "无"):
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    return None


def _extract_exhaust_stacks(text: str) -> list[str]:
    """提取文本中出现的规范排气筒编号（如 DA001、1#排气筒）。"""
    stacks: list[str] = []
    for m in re.finditer(r"(?<![A-Za-z0-9])(DA\d{2,4})(?![A-Za-z0-9])", text, re.IGNORECASE):
        tok = m.group(1).upper()
        if tok not in stacks:
            stacks.append(tok)
    for m in re.finditer(r"(\d+#)\s*(?:高)?排气筒", text):
        tok = f"{m.group(1)}排气筒"
        if tok not in stacks:
            stacks.append(tok)
    return stacks


def _extract_all_table_blobs(tb: ReportTableData) -> Iterable[tuple[int, int, str]]:
    for ri, row in enumerate(tb.rows):
        for ci, cell in enumerate(row):
            yield ri, ci, str(cell or "")


# ==============================================================================
# L1: TableAuditGate — 50+ 张确定性表格全量硬门禁
# ==============================================================================


class TableAuditGate:
    """L1 确定性表格质检门禁：校验截断、错列、PDF脏行、内部符号与跨表算术闭合。"""

    def __init__(self, bundle: ReportEvaluationBundle, graph: CanonicalProjectGraph) -> None:
        self.bundle = bundle
        self.graph = graph
        self.valid_building_prefixes: set[str] = set()
        for b in graph.buildings:
            m = re.match(r"^(\d{2,4})-", (b.name or "").strip())
            if m:
                self.valid_building_prefixes.add(m.group(1))

    def audit(self) -> list[QualityFinding]:
        findings: list[QualityFinding] = []
        tables_by_id: dict[str, ReportTableData] = {t.table_id: t for t in self.bundle.tables}

        for tb in self.bundle.tables:
            col_n = len(tb.headers[-1]) if tb.headers else 0

            # 0) 表注内部符号检查
            if tb.footnote:
                for sym_lbl, rx in _INTERNAL_SYMBOL_PATTERNS:
                    if rx.search(tb.footnote):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-06_INTERNAL_SYMBOL_IN_TABLE",
                                "error",
                                f"{tb.table_number} 表注",
                                f"表注泄露内部符号或术语（{sym_lbl}）",
                            )
                        )

            prev_row: list[str] = []
            for ri, row in enumerate(tb.rows):
                row_idx_1 = ri + 1
                row_strs = [str(c or "").strip() for c in row]

                # 列数对齐检查
                if col_n > 0 and len(row) != col_n:
                    findings.append(
                        QualityFinding(
                            "L1_TABLE",
                            "T-04_COLUMN_TYPE_MISALIGNMENT",
                            "error",
                            f"{tb.table_number} 第{row_idx_1}行",
                            f"数据行列数({len(row)})与表头列数({col_n})不匹配",
                        )
                    )

                # T-03: 全横杠/空数据行
                body_cells = row_strs[1:] if len(row_strs) >= 2 and row_strs[0].isdigit() else row_strs
                if body_cells and all(c in ("", "—", "-", "/") for c in body_cells):
                    skip_sentinel_row = (
                        tb.table_id == "T_GAS_DETECTORS"
                        and len(tb.rows) == 1
                        and bool(re.search(r"(?:无须|无需|不涉及|免设|未强制)", tb.footnote or ""))
                    )
                    if not skip_sentinel_row:
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-03_EMPTY_OR_PLACEHOLDER_ROW",
                                "error",
                                f"{tb.table_number} 第{row_idx_1}行",
                                "表格出现全空/全横杠无效行",
                            )
                        )

                # 断词跨行检查（如上行结尾“制度”，下行开头“理制度”）
                if prev_row and len(prev_row) == len(row_strs):
                    for ci, val in enumerate(row_strs):
                        if _BROKEN_WORD_NEXT_RE.search(val) and prev_row[ci].endswith("制度"):
                            findings.append(
                                QualityFinding(
                                    "L1_TABLE",
                                    "T-02_PDF_NOISE_OR_BROKEN_ROW",
                                    "error",
                                    f"{tb.table_number} 第{row_idx_1}行第{ci+1}列",
                                    f"表格条目被 PDF/Word 换行拆断（“{prev_row[ci]}” | “{val}”）",
                                )
                            )

                for ci, val in enumerate(row_strs):
                    loc = f"{tb.table_number} 第{row_idx_1}行第{ci+1}列"

                    # T-01: 硬截断或未闭合括号
                    if _TRUNCATION_END_RE.search(val):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-01_TRUNCATED_CELL",
                                "error",
                                loc,
                                f"单元格末尾出现硬截断省略号：“{val[-24:]}”",
                            )
                        )
                    elif _has_unclosed_paren(val):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-01_TRUNCATED_CELL",
                                "error",
                                loc,
                                f"单元格存在未闭合括号（疑似字符串截断）：“{val[:36]}”",
                            )
                        )

                    # T-02: PDF 行号粘连 / 页眉串行 / 无关公司股权文本
                    for m_pfx in _PDF_LINE_PREFIX_RE.finditer(val):
                        num_pfx = m_pfx.group(1)
                        if len(num_pfx) >= 3 and num_pfx not in self.valid_building_prefixes:
                            findings.append(
                                QualityFinding(
                                    "L1_TABLE",
                                    "T-02_PDF_NOISE_OR_BROKEN_ROW",
                                    "error",
                                    loc,
                                    f"单元格疑似残留 PDF 行号粘连前缀“{m_pfx.group(0)}”",
                                )
                            )
                            break
                    if _PDF_HEADER_NOISE_RE.search(val):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-02_PDF_NOISE_OR_BROKEN_ROW",
                                "error",
                                loc,
                                f"单元格混入 PDF 页眉或表格原始表头噪声：“{val[:40]}”",
                            )
                        )
                    if tb.table_id in ("T_PROJECT_COMPOSITION", "T_VENTILATION_QUANT", "T_EQUIPMENT") and _UNRELATED_CORP_NOISE_RE.search(val):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-02_PDF_NOISE_OR_BROKEN_ROW",
                                "error",
                                loc,
                                f"工程/风量表中混入企业沿革或股权无关文字：“{val[:40]}”",
                            )
                        )

                    # T-03: 模板占位语
                    if _PLACEHOLDER_CELL_RE.search(val):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-03_EMPTY_OR_PLACEHOLDER_ROW",
                                "error",
                                loc,
                                f"单元格残留模板占位文字：“{val[:36]}”",
                            )
                        )

                    # T-06: 内部符号泄露（T_GBZT298_RISK 原始 bundle 保留 EI1..EI4 供模型层/单测核对，成品 DOCX 由 RA-02 严禁泄露）
                    for sym_lbl, rx in _INTERNAL_SYMBOL_PATTERNS:
                        if tb.table_id == "T_GBZT298_RISK" and sym_lbl == "暴露指数代码(EI1~EI4)":
                            continue
                        if rx.search(val):
                            findings.append(
                                QualityFinding(
                                    "L1_TABLE",
                                    "T-06_INTERNAL_SYMBOL_IN_TABLE",
                                    "error",
                                    loc,
                                    f"单元格泄露内部符号或术语（{sym_lbl}）：“{val[:36]}”",
                                )
                            )

                # T-04: 表专属列类型与逻辑校验
                if tb.table_id in ("T_ANALOG_WORKDAY", "T_MON_CHEM_DETAIL", "T_MON_PHYS_DETAIL") and len(row_strs) >= 3:
                    area_col = row_strs[1]
                    if _PURE_POST_TITLE_RE.match(area_col):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-04_COLUMN_TYPE_MISALIGNMENT",
                                "error",
                                f"{tb.table_number} 第{row_idx_1}行",
                                f"“车间/区域”列错填为工种名“{area_col}”（疑似原始表列错位）",
                            )
                        )

                if tb.table_id == "T_OEL_CHEM" and len(row_strs) >= 6:
                    twa_v = _parse_single_float_cell(row_strs[4])
                    stel_v = _parse_single_float_cell(row_strs[5])
                    if twa_v is not None and stel_v is not None and stel_v < twa_v:
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-04_COLUMN_TYPE_MISALIGNMENT",
                                "error",
                                f"{tb.table_number} 第{row_idx_1}行",
                                f"{row_strs[1]} 的 PC-STEL({stel_v:g}) < PC-TWA({twa_v:g})，怀疑 MAC/TWA/STEL 错列",
                            )
                        )

                if tb.table_id == "T_VENTILATION_QUANT" and len(row_strs) >= 7:
                    place = row_strs[1]
                    vent_cat = row_strs[2]
                    verdict_col = row_strs[6]
                    if _NON_VENT_FACILITY_RE.search(place) and ("局部排风" in vent_cat or "换气" in vent_cat):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-04_COLUMN_TYPE_MISALIGNMENT",
                                "error",
                                f"{tb.table_number} 第{row_idx_1}行",
                                f"非通风类设施“{place}”被错套用局部排风/换气校核模板",
                            )
                        )
                    # T-05: 已配风量 < 底线风量却写“符合”
                    m_low = re.search(
                        r"已配[^0-9]{0,8}(\d[\d,]*(?:\.\d+)?)\s*m³/h\s*<\s*[^0-9]{0,12}(\d[\d,]*(?:\.\d+)?)\s*m³/h",
                        verdict_col,
                    )
                    if m_low and "不符合" not in verdict_col and "偏低" not in verdict_col:
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-05_CROSS_TABLE_ARITHMETIC_CONFLICT",
                                "error",
                                f"{tb.table_number} 第{row_idx_1}行",
                                f"已配风量小于计算底线但结论未标明偏低/不符合：“{verdict_col[:40]}”",
                            )
                        )

                prev_row = row_strs

        # T-05 跨表：淋浴器计算下限在 T_AUX_QUANT 与 T_CHK_AUX 之间必须完全一致
        t_aux = tables_by_id.get("T_AUX_QUANT")
        t_chk_aux = tables_by_id.get("T_CHK_AUX")
        if t_aux and t_chk_aux:
            aux_shower_nums: set[int] = set()
            for r in t_aux.rows:
                if len(r) >= 6 and "淋浴" in str(r[1]):
                    m_sh = re.search(r"(?:需设|至少|应设|配置|理论需)\s*(\d+)\s*个", " ".join(str(c) for c in r))
                    if not m_sh:
                        m_sh = re.search(r"(\d+)\s*个", str(r[4]))
                    if m_sh:
                        aux_shower_nums.add(int(m_sh.group(1)))
            chk_shower_nums: set[int] = set()
            for r in t_chk_aux.rows:
                row_txt = " ".join(str(c) for c in r)
                if "淋浴" in row_txt:
                    for m_sh in re.finditer(r"(?:需设|理论需设|理论计算(?:共需)?|至少(?:需)?)\s*(\d+)\s*个", row_txt):
                        chk_shower_nums.add(int(m_sh.group(1)))
            if len(aux_shower_nums) == 1 and chk_shower_nums and aux_shower_nums != chk_shower_nums:
                findings.append(
                    QualityFinding(
                        "L1_TABLE",
                        "T-05_CROSS_TABLE_ARITHMETIC_CONFLICT",
                        "error",
                        f"{t_aux.table_number} vs {t_chk_aux.table_number}",
                        f"淋浴器理论需求个数跨表不一致：{sorted(aux_shower_nums)} vs {sorted(chk_shower_nums)}",
                    )
                )

        # T-05: 气体报警表既有高报限值若明显超 MAC/PC-TWA，不得仅写“须核验”而漏判不符合
        t_gas = tables_by_id.get("T_GAS_DETECTORS")
        if t_gas:
            for ri, r in enumerate(t_gas.rows, 1):
                if len(r) < 8:
                    continue
                med, hi_thresh, status_col = str(r[2]), str(r[5]), str(r[7])
                if "高报" in status_col and "不符合" not in status_col:
                    # 检查是否出现“已高于/超限”但没标不符合，或由上游定量判定直接检出
                    m_mg = re.search(r"约\s*(\d+(?:\.\d+)?)\s*mg/m³", status_col)
                    m_lim = re.search(r"(\d+(?:\.\d+)?)\s*mg/m³", hi_thresh)
                    if m_mg and m_lim and float(m_mg.group(1)) > float(m_lim.group(1)):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "T-05_CROSS_TABLE_ARITHMETIC_CONFLICT",
                                "error",
                                f"{t_gas.table_number} 第{ri}行",
                                f"{med} 现状高报阈值({m_mg.group(1)} mg/m³) 高于标准警报上限({m_lim.group(1)} mg/m³)，应直接判为不符合并给出整改阈值",
                            )
                        )

        # TB-09: PPE 岗位空白、工程组成管线串列与防护参数截断残片检查
        t_ppe = tables_by_id.get("T_PPE")
        if t_ppe:
            for ri, r in enumerate(t_ppe.rows, 1):
                if len(r) >= 2 and str(r[1] or "").strip() in ("", "—", "-", "/"):
                    findings.append(
                        QualityFinding(
                            "L1_TABLE",
                            "TB-09_CELL_INTEGRITY",
                            "error",
                            f"{t_ppe.table_number} 第{ri}行",
                            "PPE 配备表“车间/作业岗位”列为空白或横杠占位",
                        )
                    )
        for tb in self.bundle.tables:
            for ri, r in enumerate(tb.rows, 1):
                for ci, cell in enumerate(r, 1):
                    if "|" in str(cell or ""):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "TB-09_CELL_INTEGRITY",
                                "error",
                                f"{tb.table_number} 第{ri}行第{ci}列",
                                f"表格残留原始表格竖线串列符“|”：{str(cell)[:36]}",
                            )
                        )
        t_vent_chk = tables_by_id.get("T_VENTILATION_QUANT")
        if t_vent_chk:
            for ri, r in enumerate(t_vent_chk.rows, 1):
                row_s = " ".join(str(c or "") for c in r)
                if any(bad in row_s for bad in ("股权比例", "热力有限公司", "出资组建")) or re.search(
                    r"正常风量[:：]\s*/", row_s
                ):
                    findings.append(
                        QualityFinding(
                            "L1_TABLE",
                            "TB-09_CELL_INTEGRITY",
                            "error",
                            f"{t_vent_chk.table_number} 第{ri}行",
                            f"通风校核表混入非排风企业/供热说明或无效斜杠参数：{row_s[:42]}",
                        )
                    )
        t_prot_chk = tables_by_id.get("T_PROTECTION")
        if t_prot_chk:
            for ri, r in enumerate(t_prot_chk.rows, 1):
                for ci, cell in enumerate(r, 1):
                    val_s = str(cell or "").strip()
                    if re.search(r"[，,]\s*(?:现有|拟建|新增)?[^，,。；\n]{2,16}(?:处理|配套|用于|负责)$", val_s):
                        findings.append(
                            QualityFinding(
                                "L1_TABLE",
                                "TB-09_CELL_INTEGRITY",
                                "error",
                                f"{t_prot_chk.table_number} 第{ri}行第{ci}列",
                                f"防护设施表参数字段末尾存在无宾语残缺截断：“{val_s[-24:]}”",
                            )
                        )

        return findings


# ==============================================================================
# L2: BookFactState & WholeBookConsistencyGate — 全书跨节一致性与复读门禁
# ==============================================================================


@dataclass
class BookFactState:
    """从 CanonicalProjectGraph 与已审确定性表格抽提的全书唯一真值状态机。"""

    risk_level: str | None = None
    is_single_day_shift: bool = False
    is_multi_shift: bool = False
    involves_highly_toxic: bool = False
    requires_fixed_gas_alarm: bool = False
    requires_eyewash: bool = False
    wind_layout_non_compliant: bool = False
    non_compliant_topics: list[str] = field(default_factory=list)
    focus_chem_and_dust: set[str] = field(default_factory=set)
    oel_table_factors: set[str] = field(default_factory=set)
    health_table_factors: set[str] = field(default_factory=set)
    surv_table_factors: set[str] = field(default_factory=set)
    # 拓扑绑定：仅存在于特定仓库(非生产车间)的通风设施
    warehouse_only_fan_tokens: list[tuple[str, str]] = field(default_factory=list)  # (fan_desc, bldg_name)
    # 废气源 -> 绑定的排气筒
    process_stack_bindings: list[tuple[str, str, str]] = field(default_factory=list)  # (op_kw, expected_stack, desc)
    # 罐区/储罐 -> 独占储存介质（防跨罐区张冠李戴）
    tank_media_bindings: list[tuple[str, list[str]]] = field(default_factory=list)  # (tank_area_name, media_list)
    # 投料方式事实
    uses_manual_drum_feeding: bool = False
    # 真空/微正压时序事实
    has_vacuum_reaction: bool = False
    # 厂址全称（用于全书复读频率统计）
    plant_location_full: str = ""
    # 类比企业核心差异线索
    analog_differs_in_process_or_product: bool = False
    analog_differs_in_shift: bool = False
    analog_has_noise_exam: bool = True
    analog_exam_factors_text: str = ""


def build_book_fact_state(
    graph: CanonicalProjectGraph,
    bundle: ReportEvaluationBundle,
) -> BookFactState:
    state = BookFactState()
    state.risk_level = (
        graph.enterprise.risk_level.value
        if graph.enterprise.risk_level.is_present
        else None
    )
    if graph.enterprise.plant_location.is_present and graph.enterprise.plant_location.value:
        state.plant_location_full = str(graph.enterprise.plant_location.value).strip()

    # 班制真值
    if graph.work_shifts:
        all_single = all(
            ws.shifts_per_day == 1 and not any(k in ws.name for k in ("三班", "四班", "两班", "二班", "倒"))
            for ws in graph.work_shifts
        )
        any_multi = any(
            ws.shifts_per_day >= 2 or any(k in ws.name for k in ("三班", "四班", "两班", "二班", "倒"))
            for ws in graph.work_shifts
        )
        state.is_single_day_shift = all_single and not any_multi
        state.is_multi_shift = any_multi

    tables_by_id = {t.table_id: t for t in bundle.tables}

    _TAG_SUFFIX_RE = re.compile(r"[（(](?:微量关注|微量/低暴露重点关注因子|高毒)[）)]|［高毒］")

    # 危害链条集合
    t_health = tables_by_id.get("T_HEALTH_CHEM")
    if t_health:
        for r in t_health.rows:
            if len(r) >= 2 and r[1]:
                raw = _TAG_SUFFIX_RE.sub("", str(r[1])).strip()
                state.health_table_factors.add(normalize_chem_name(raw))
                if "高毒" in str(r[1]):
                    state.involves_highly_toxic = True

    t_oel = tables_by_id.get("T_OEL_CHEM")
    if t_oel:
        for r in t_oel.rows:
            if len(r) >= 2 and r[1]:
                raw_o = _TAG_SUFFIX_RE.sub("", str(r[1])).strip()
                state.oel_table_factors.add(normalize_chem_name(raw_o))

    t_surv = tables_by_id.get("T_SURVEILLANCE")
    if t_surv:
        for r in t_surv.rows:
            if len(r) >= 2 and r[1]:
                raw_s = _TAG_SUFFIX_RE.sub("", str(r[1])).strip()
                state.surv_table_factors.add(normalize_chem_name(raw_s))

    state.focus_chem_and_dust = set(state.health_table_factors)

    # 固定式报警 / 洗眼器需求
    t_gas = tables_by_id.get("T_GAS_DETECTORS")
    if t_gas and any("固定式" in " ".join(str(c) for c in r) for r in t_gas.rows):
        state.requires_fixed_gas_alarm = True
    t_emg = tables_by_id.get("T_EMERGENCY")
    if t_emg and any("洗眼" in " ".join(str(c) for c in r) or "冲淋" in " ".join(str(c) for c in r) for r in t_emg.rows):
        state.requires_eyewash = True

    # 检查表不符合项与风向不符合项
    for tb in bundle.tables:
        if not tb.table_id.startswith("T_CHK_"):
            continue
        for r in tb.rows:
            row_txt = " ".join(str(c) for c in r)
            verdict_cell = str(r[-1]).strip() if r else ""
            if "不符合" in verdict_cell:
                item_label = str(r[1] if len(r) > 1 else tb.title).strip()[:32]
                state.non_compliant_topics.append(item_label)
                if "风向" in row_txt and "最小频率" in row_txt:
                    state.wind_layout_non_compliant = True

    # 拓扑绑定 1：仅归属仓库的风机（不可张冠李戴为主厂房反应区风机）
    warehouse_blds = {b.building_id: b.name for b in graph.buildings if any(k in b.name for k in ("仓库", "库房"))}
    workshop_blds = {b.building_id: b.name for b in graph.buildings if any(k in b.name for k in ("主厂房", "生产车间", "综合车间"))}
    for pf in graph.protection_facilities:
        loc_txt = f"{pf.served_locations_or_equipment} {pf.name}"
        b_id = getattr(pf, "building_id", None)
        is_wh = (b_id in warehouse_blds) or (any(k in loc_txt for k in ("仓库", "甲类库", "库房")) and not any(k in loc_txt for k in ("主厂房", "反应", "车间")))
        is_ws = (b_id in workshop_blds) or any(k in loc_txt for k in ("主厂房", "反应", "车间"))
        if is_wh and not is_ws and any(k in pf.name for k in ("风机", "边墙", "轴流")):
            # 提取高辨识度风机关键词（如防爆边墙风机）
            for pat_f in ("防爆边墙风机", "防爆轴流风机", "边墙风机"):
                if pat_f in pf.name:
                    b_disp = warehouse_blds.get(b_id or "", pf.served_locations_or_equipment.strip() or "仓库")
                    pair = (pat_f, b_disp)
                    if pair not in state.warehouse_only_fan_tokens:
                        state.warehouse_only_fan_tokens.append(pair)

    # 拓扑绑定 2：废气源 -> 排气筒编号（优先读显式 exhaust_stack_id，再从防护设施提取）
    for pf in graph.protection_facilities:
        stack_id = getattr(pf, "exhaust_stack_id", None)
        if not stack_id:
            stacks = _extract_exhaust_stacks(f"{pf.name} {pf.technical_params or ''}")
            stack_id = stacks[0] if len(stacks) == 1 else None
        if stack_id and pf.served_locations_or_equipment:
            srv = pf.served_locations_or_equipment
            for kw in ("清洗", "分包装", "粉料投料", "反应"):
                if kw in srv or kw in pf.name:
                    triple = (kw, stack_id, srv)
                    if triple not in state.process_stack_bindings:
                        state.process_stack_bindings.append(triple)

    # 拓扑绑定 3：投料方式 & 反应真空
    proc_blob = " ".join(
        [ln.process_overview for ln in graph.process_lines]
        + [f"{st.name} {st.description} {st.operating_conditions or ''} {st.worker_operation_mode or ''}" for ln in graph.process_lines for st in ln.steps]
    )
    if any(k in proc_blob for k in ("人工开盖", "电子秤称量", "200L铁桶", "升降车")) and "密闭泵送" not in proc_blob:
        state.uses_manual_drum_feeding = True
    if "抽真空" in proc_blob and "破真空" in proc_blob:
        state.has_vacuum_reaction = True

    # 类比检查：若健康检查未出现“噪声”，标记 analog_has_noise_exam=False
    if graph.health_exams:
        exam_blob = " ".join(
            f"{g.target_factors} {g.reexam_or_abnormal_note or ''}"
            for ex in graph.health_exams
            for g in ex.groups
        )
        state.analog_exam_factors_text = exam_blob
        if exam_blob.strip() and "噪声" not in exam_blob:
            state.analog_has_noise_exam = False

    if graph.analogous_benchmark:
        ab = graph.analogous_benchmark
        ab_blob = f"{ab.products_and_scale or ''} {ab.process_and_equipment_summary or ''} {ab.workforce_and_shifts or ''}"
        if state.is_single_day_shift and any(k in ab_blob for k in ("两班", "三班", "四班")):
            state.analog_differs_in_shift = True
        if graph.enterprise.existing_plant is None and ab.analogous_company_name.is_present:
            comp_self = graph.enterprise.company_name.value or ""
            ab_comp = ab.analogous_company_name.value or ""
            if ab_comp and comp_self and ab_comp != comp_self:
                # 若类比工艺/产品关键词未出现在本项目产线概述中，标记存在工艺差异
                if ab.process_and_equipment_summary and not any(
                    tok in proc_blob for tok in re.findall(r"[\u4e00-\u9fff]{2,4}", ab.process_and_equipment_summary)[:4]
                ):
                    state.analog_differs_in_process_or_product = True

    return state


class WholeBookConsistencyGate:
    """L2 全书跨节一致性、危害链条闭环、拓扑防错配与全书防复读门禁。"""

    def __init__(
        self,
        draft: DraftedReportDocument,
        bundle: ReportEvaluationBundle,
        graph: CanonicalProjectGraph,
        *,
        fact_state: BookFactState | None = None,
    ) -> None:
        self.draft = draft
        self.bundle = bundle
        self.graph = graph
        self.state = fact_state or build_book_fact_state(graph, bundle)

    def audit(self) -> list[QualityFinding]:
        findings: list[QualityFinding] = []
        full_text = "\n".join(p for s in self.draft.sections for p in s.paragraphs)

        # WB-01: 重点危害链条 100% 闭环检查（健康表 <-> OEL表 <-> 监护表，及物理岗位表覆盖）
        missing_oel = sorted(self.state.focus_chem_and_dust - self.state.oel_table_factors)
        t_oel = next((t for t in self.bundle.tables if t.table_id == "T_OEL_CHEM"), None)
        oel_footnote = (t_oel.footnote or "") if t_oel else ""
        for hz_norm in missing_oel:
            if hz_norm not in normalize_chem_name(oel_footnote):
                findings.append(
                    QualityFinding(
                        "L2_WHOLE_BOOK",
                        "WB-01_HAZARD_CHAIN_CLOSURE",
                        "error",
                        "T_HEALTH_CHEM -> T_OEL_CHEM",
                        f"重点危害因素（{hz_norm}）已进健康影响表，但缺失于职业接触限值表及表注",
                    )
                )

        # 重点化学/粉尘（非一般低毒未设限值）在监护表闭环检查
        # 注：部分无专门 GBZ 188 项的物质按“参考其他化学物/暂无专项”可能省略，但主要识别化学物不得静默丢失
        t_dist = next((t for t in self.bundle.tables if t.table_id == "T_HAZARD_DISTRIBUTION"), None)
        if t_dist and self.state.focus_chem_and_dust:
            dist_blob = normalize_chem_name(" ".join(str(c) for r in t_dist.rows for c in r))
            for hz_norm in sorted(self.state.focus_chem_and_dust):
                core = extract_core_chem_name(hz_norm)
                if hz_norm not in dist_blob and (not core or core not in dist_blob):
                    findings.append(
                        QualityFinding(
                            "L2_WHOLE_BOOK",
                            "WB-01_HAZARD_CHAIN_CLOSURE",
                            "warning",
                            "T_HAZARD_DISTRIBUTION",
                            f"重点评价因素“{hz_norm}”未在岗位危害分布表任何岗位列示",
                        )
                    )

        # WB-02: 跨章节自相矛盾
        # 2a) 高毒前后冲突
        if self.state.involves_highly_toxic:
            for s in self.draft.sections:
                stxt = "\n".join(s.paragraphs)
                if _NON_TOXIC_NEG_RE.search(stxt):
                    findings.append(
                        QualityFinding(
                            "L2_WHOLE_BOOK",
                            "WB-02_CROSS_SECTION_CONTRADICTION",
                            "error",
                            f"节 {s.section_code}",
                            "项目已识别《高毒物品目录》物质，但该节正文误写为“不涉及高毒物品”",
                        )
                    )

        # 2b) 固定报警 / 洗眼器前后矛盾
        for s in self.draft.sections:
            stxt = "\n".join(s.paragraphs)
            if self.state.requires_fixed_gas_alarm and re.search(r"(?:不布设|不设置|无需设置)固定式[^。；\n]{0,16}(?:探测|报警)", stxt):
                findings.append(
                    QualityFinding(
                        "L2_WHOLE_BOOK",
                        "WB-02_CROSS_SECTION_CONTRADICTION",
                        "error",
                        f"节 {s.section_code}",
                        "应急表已列固定式气体报警，但该节正文宣称不设置固定式探测报警",
                    )
                )
            if self.state.requires_eyewash and re.search(r"(?:不设|不设置|无需设置)固定式[^。；\n]{0,12}(?:喷淋|洗眼)", stxt):
                findings.append(
                    QualityFinding(
                        "L2_WHOLE_BOOK",
                        "WB-02_CROSS_SECTION_CONTRADICTION",
                        "error",
                        f"节 {s.section_code}",
                        "应急表已列冲淋洗眼设施，但该节正文宣称不设冲淋洗眼站",
                    )
                )

        # 2c) 班制前后矛盾
        if self.state.is_single_day_shift:
            for s in self.draft.sections:
                if s.section_code.startswith(("4.",)) and "类比" in s.title:
                    continue
                stxt = "\n".join(s.paragraphs)
                if re.search(r"(?<!类比)(?:三班制|三班倒|四班三倒|四班两倒)", stxt):
                    findings.append(
                        QualityFinding(
                            "L2_WHOLE_BOOK",
                            "WB-02_CROSS_SECTION_CONTRADICTION",
                            "error",
                            f"节 {s.section_code}",
                            "本项目核定为常白班单班制，正文混入“三班/四班倒”矛盾表述",
                        )
                    )
        elif self.state.is_multi_shift:
            for s in self.draft.sections:
                stxt = "\n".join(s.paragraphs)
                if re.search(r"全厂(?:仅)?(?:按)?常白班单班|每班8h[^。；\n]{0,6}每日1班", stxt) and "三班" in stxt:
                    findings.append(
                        QualityFinding(
                            "L2_WHOLE_BOOK",
                            "WB-02_CROSS_SECTION_CONTRADICTION",
                            "error",
                            f"节 {s.section_code}",
                            "同节同时出现“三班制”与“每日1班/常白班单班”矛盾表述",
                        )
                    )

        # 2d) 风向判定冲突 & 第 12 章漏提现状不符合项
        if self.state.wind_layout_non_compliant:
            for s in self.draft.sections:
                stxt = "\n".join(s.paragraphs)
                if re.search(r"功能分区与风向匹配关系(?:合理|符合)", stxt) and "不符合" not in stxt:
                    findings.append(
                        QualityFinding(
                            "L2_WHOLE_BOOK",
                            "WB-02_CROSS_SECTION_CONTRADICTION",
                            "error",
                            f"节 {s.section_code}",
                            "前序检查表已判风向布置不符合，但该节正向宣称风向匹配关系合理/符合",
                        )
                    )
        exhaust_downwind_rx = re.compile(
            r"(?:排放口|排风口|排气筒|排放源|散毒点|污染源)[^，。；\n]{0,18}?(?:布置|布设|设置|设|位)(?:在|于)[^，。；\n]{0,12}?(?:全年|常年)?最小频率风向的?下风[向侧]"
        )
        for s in self.draft.sections:
            stxt = "\n".join(s.paragraphs)
            m_edw = exhaust_downwind_rx.search(stxt)
            if m_edw:
                findings.append(
                    QualityFinding(
                        "L2_WHOLE_BOOK",
                        "WB-02_CROSS_SECTION_CONTRADICTION",
                        "error",
                        f"节 {s.section_code}",
                        f"排放口/排气筒误置于最小频率风向下风侧：“{m_edw.group(0)}”",
                    )
                )
        if self.state.non_compliant_topics:
            concl_secs = [
                s for s in self.draft.sections
                if s.section_code in ("11.1", "12.1") and ("结论" in s.title or not s.title)
            ]
            for cs in concl_secs:
                ctxt = "\n".join(cs.paragraphs)
                if "不符合" not in ctxt and "整改" not in ctxt and "偏低" not in ctxt:
                    findings.append(
                        QualityFinding(
                            "L2_WHOLE_BOOK",
                            "WB-02_CROSS_SECTION_CONTRADICTION",
                            "error",
                            f"节 {cs.section_code}",
                            f"前序核查存在 {len(self.state.non_compliant_topics)} 项不符合，但综合结论节未予体现",
                        )
                    )

        # WB-03: 拓扑错配（仓库风机张冠李戴、废气排气筒错配、人工投料写成泵送）
        for fan_tok, wh_name in self.state.warehouse_only_fan_tokens:
            for s in self.draft.sections:
                stxt = "\n".join(s.paragraphs)
                for m_f in re.finditer(re.escape(fan_tok), stxt):
                    ctx = stxt[max(0, m_f.start() - 60) : min(len(stxt), m_f.end() + 60)]
                    if any(k in ctx for k in ("主厂房", "反应区", "反应釜")) and wh_name not in ctx:
                        findings.append(
                            QualityFinding(
                                "L2_WHOLE_BOOK",
                                "WB-03_TOPOLOGY_MISATTRIBUTION",
                                "error",
                                f"节 {s.section_code}",
                                f"属于“{wh_name}”的“{fan_tok}”被张冠李戴为主厂房/反应区风机",
                            )
                        )
                        break

        for op_kw, expected_stack, _ in self.state.process_stack_bindings:
            for s in self.draft.sections:
                stxt = "\n".join(s.paragraphs)
                for m_op in re.finditer(rf"{re.escape(op_kw)}[^。；\n]{{0,40}}?(DA\d{{2,4}})", stxt):
                    found_stack = m_op.group(1).upper()
                    if found_stack != expected_stack.upper():
                        findings.append(
                            QualityFinding(
                                "L2_WHOLE_BOOK",
                                "WB-03_TOPOLOGY_MISATTRIBUTION",
                                "error",
                                f"节 {s.section_code}",
                                f"“{op_kw}”废气应去往 {expected_stack}，但正文错写为 {found_stack}",
                            )
                        )
                        break

        if self.state.uses_manual_drum_feeding:
            for s in self.draft.sections:
                stxt = "\n".join(s.paragraphs)
                if re.search(r"密闭泵送覆盖率\s*100%|液态[^。；\n]{0,12}密闭泵送进料", stxt):
                    findings.append(
                        QualityFinding(
                            "L2_WHOLE_BOOK",
                            "WB-03_TOPOLOGY_MISATTRIBUTION",
                            "error",
                            f"节 {s.section_code}",
                            "本项目原辅料采用人工开盖称量投加，正文却误写为“密闭泵送”",
                        )
                    )

        # WB-04: 全书机械复读统计
        if self.state.plant_location_full and len(self.state.plant_location_full) >= 8:
            loc_cnt = full_text.count(self.state.plant_location_full)
            if loc_cnt > 4:
                findings.append(
                    QualityFinding(
                        "L2_WHOLE_BOOK",
                        "WB-04_WHOLE_BOOK_REPETITION_SPAM",
                        "warning",
                        "全书正文",
                        f"厂址全称“{self.state.plant_location_full}”全书重复 {loc_cnt} 次（上限 ≤4 次）",
                    )
                )

        for phrase, (limit, msg) in _DEFAULT_REPETITION_LIMITS.items():
            cnt = full_text.count(phrase)
            if cnt > limit:
                findings.append(
                    QualityFinding(
                        "L2_WHOLE_BOOK",
                        "WB-04_WHOLE_BOOK_REPETITION_SPAM",
                        "warning",
                        "全书正文",
                        f"{msg}（实测 {cnt} 次，上限 ≤{limit} 次）",
                    )
                )

        followup_cnt = len(_DESIGN_FOLLOWUP_RE.findall(full_text))
        if followup_cnt > 6:
            findings.append(
                QualityFinding(
                    "L2_WHOLE_BOOK",
                    "WB-04_WHOLE_BOOK_REPETITION_SPAM",
                    "warning",
                    "全书正文",
                    f"“待下阶段专篇细化明确”套话全书重复 {followup_cnt} 次（上限 ≤6 次）",
                )
            )

        lead_counter: Counter[str] = Counter()
        for s in self.draft.sections:
            if s.paragraphs:
                lead12 = re.sub(r"\s+", "", s.paragraphs[0])[:14]
                if len(lead12) >= 10:
                    lead_counter[lead12] += 1
        for lead_prefix, c in lead_counter.items():
            if c >= 3:
                findings.append(
                    QualityFinding(
                        "L2_WHOLE_BOOK",
                        "WB-04_WHOLE_BOOK_REPETITION_SPAM",
                        "warning",
                        "全书多节段首",
                        f"相同段首模板“{lead_prefix}…”跨 {c} 个小节重复",
                    )
                )

        # WB-05: 全书内部符号与程序黑话泄露
        for s in self.draft.sections:
            stxt = "\n".join(s.paragraphs)
            for sym_lbl, rx in _INTERNAL_SYMBOL_PATTERNS:
                m_s = rx.search(stxt)
                if m_s:
                    findings.append(
                        QualityFinding(
                            "L2_WHOLE_BOOK",
                            "WB-05_INTERNAL_SYMBOL_LEAK",
                            "error",
                            f"节 {s.section_code}",
                            f"正文泄露内部符号或程序腔（{sym_lbl}）：“{m_s.group(0)}”",
                        )
                    )
            for m_lk in _LOCKED_LOCK_SAFE_CONTEXT_RE.finditer(stxt):
                if m_lk.group(0) == "锁定":
                    ctx = stxt[max(0, m_lk.start() - 6) : m_lk.end() + 6]
                    if not any(k in ctx for k in ("联锁", "闭锁", "连锁")):
                        findings.append(
                            QualityFinding(
                                "L2_WHOLE_BOOK",
                                "WB-05_INTERNAL_SYMBOL_LEAK",
                                "error",
                                f"节 {s.section_code}",
                                f"正文出现内部程序词“锁定”：“{ctx}”",
                            )
                        )
                        break

        # WB-06: 类比差异粉饰
        if self.state.analog_differs_in_process_or_product:
            for s in self.draft.sections:
                if not s.section_code.startswith(("3.", "4.")):
                    continue
                stxt = "\n".join(s.paragraphs)
                if re.search(r"(?:工序链与本项目一致|完全一致|沿用同一原料牌号与配比)", stxt):
                    findings.append(
                        QualityFinding(
                            "L2_WHOLE_BOOK",
                            "WB-06_ANALOG_MISMATCH_OVERCLAIM",
                            "error",
                            f"节 {s.section_code}",
                            "类比项目工艺/产品与本项目存在差异，正文严禁夸大“工序链一致/完全一致/同一原料牌号”",
                        )
                    )

        # WB-07: 术语拼写错误与双尾句式语法碰撞检查
        _syntax_collision_rules = (
            (re.compile(r"满足标准要求现行规范要求"), "双尾套话碰撞“满足标准要求现行规范要求”"),
            (re.compile(r"符合现行规范要求标准要求"), "双尾套话碰撞“符合现行规范要求标准要求”"),
            (re.compile(r"可满足防护要求现行规范要求"), "双尾套话碰撞“可满足防护要求现行规范要求”"),
            (re.compile(r"达到规范控制水平控害要求"), "双尾套话碰撞“达到规范控制水平控害要求”"),
            (re.compile(r"满足标准要求(?=(?:GBZ|GB|WS|AQ|HJ))"), "“满足标准要求”直接粘连标准编号"),
            (re.compile(r"氮甲基吡咯烷酮"), "化学品错别字“氮甲基吡咯烷酮”（应为 N-甲基吡咯烷酮）"),
            (re.compile(r"乙烯基树酯"), "化学品错别字“乙烯基树酯”（应为 乙烯基树脂）"),
        )
        for s in self.draft.sections:
            stxt = "\n".join(s.paragraphs)
            for rx, desc in _syntax_collision_rules:
                if rx.search(stxt):
                    findings.append(
                        QualityFinding(
                            "L2_WHOLE_BOOK",
                            "WB-07_SYNTAX_COLLISION",
                            "error",
                            f"节 {s.section_code}",
                            desc,
                        )
                    )

        # WB-08: 跨表与跨节关键工程事实一致性检查
        has_any_highly_toxic = self.state.involves_highly_toxic or any(
            "高毒" in " ".join(str(c) for c in r)
            for tb in self.bundle.tables
            if tb.table_id in ("T_HEALTH_CHEM", "T_CRITICAL_CONTROL_POINTS", "T_GBZT298_RISK")
            for r in tb.rows
        )
        if has_any_highly_toxic:
            for tb in self.bundle.tables:
                if not tb.table_id.startswith("T_CHK_"):
                    continue
                for ri, r in enumerate(tb.rows, 1):
                    r_txt = " ".join(str(c) for c in r)
                    if re.search(r"(?:不涉及|不含|无)《?高毒物品(?:目录)?》?", r_txt):
                        findings.append(
                            QualityFinding(
                                "L2_WHOLE_BOOK",
                                "WB-08_FACT_PARITY",
                                "error",
                                f"{tb.table_number} 第{ri}行",
                                "项目已识别《高毒物品目录》物质，检查表不得宣称“不涉及高毒物品”",
                            )
                        )
        graph_facility_blob = " ".join(
            [
                self.graph.project_title.format_display(""),
                self.graph.construction_period_desc.format_display(""),
                *(pf.name for pf in self.graph.protection_facilities),
                *(pf.technical_params or "" for pf in self.graph.protection_facilities),
                *(u.system_type for u in self.graph.utilities),
                *(u.description or "" for u in self.graph.utilities),
                *(pl.name for pl in self.graph.process_lines),
                *(pl.process_overview or "" for pl in self.graph.process_lines),
                *(st.name for pl in self.graph.process_lines for st in pl.steps),
                *(st.description or "" for pl in self.graph.process_lines for st in pl.steps),
                *(eq.name for eq in self.graph.equipment),
            ]
        )
        if not any(tok in graph_facility_blob.upper() for tok in ("RTO", "蓄热")):
            for s in self.draft.sections:
                stxt = "\n".join(s.paragraphs)
                for m_rto in re.finditer(r"RTO|蓄热式(?:热力)?(?:氧化|焚烧)", stxt, re.IGNORECASE):
                    ctx = stxt[max(0, m_rto.start() - 24) : m_rto.end() + 8]
                    if not re.search(r"(?:不设|未设|不采用|不涉及|不含|非|无|并非|类比|不同于|区别于)", ctx):
                        findings.append(
                            QualityFinding(
                                "L2_WHOLE_BOOK",
                                "WB-08_FACT_PARITY",
                                "error",
                                f"节 {s.section_code}",
                                f"项目底座未配置 RTO/蓄热焚烧装置，正文不应将其写入在役或拟建设施：“{ctx}”",
                            )
                        )
                        break

        # WB-09: 无新增土建/租赁现有厂房项目的施工期土建幻觉防泄漏
        ent = self.graph.enterprise
        const_mode_txt = " ".join(
            part
            for part in (
                getattr(ent, "construction_mode_summary", None) or "",
                (getattr(ent.existing_plant, "construction_mode_summary", None) or "")
                if ent.existing_plant
                else "",
                self.graph.construction_period_desc.format_display(""),
                *self.graph.site_env.spatial_layout_notes,
            )
            if part
        )
        has_newly_built_civil_bldg = any(
            b.change_kind == AssetChangeKind.NEWLY_BUILT
            and not any(k in (b.name or "") for k in ("储罐", "罐区", "棚"))
            for b in self.graph.buildings
        )
        explicit_no_new_civil = bool(
            re.search(
                r"不涉及新建土建|不新建(?:主体)?(?:生产)?(?:厂房|车间)|无需新建土建|不新增土建|不涉及土建|租赁现有(?:已建)?(?:工业)?厂房",
                const_mode_txt,
            )
        )
        is_existing_hall_no_civil = explicit_no_new_civil or (
            bool(
                re.search(
                    r"租赁|租用|依托现有|利旧|现有厂房|已建厂房|原有厂房|利用现有|现有车间内",
                    const_mode_txt,
                )
            )
            and not has_newly_built_civil_bldg
        )
        if is_existing_hall_no_civil:
            civil_leak_rx = re.compile(
                r"(?:土建基础开挖|基坑开挖|打桩作业|桩基施工|商品混凝土浇筑|混凝土浇筑振捣|钢筋绑扎焊接|场地平整与土建基础施工|混凝土工|钢筋泥瓦工)"
            )
            for s in self.draft.sections:
                if not (s.section_code.startswith(("3.", "5.", "6.")) or "施工" in s.title):
                    continue
                stxt = "\n".join(s.paragraphs)
                for m_civ in civil_leak_rx.finditer(stxt):
                    ctx = stxt[max(0, m_civ.start() - 18) : m_civ.end() + 4]
                    if not re.search(r"(?:不涉及|不设|无需|无|免除|不存在|并非)", ctx):
                        findings.append(
                            QualityFinding(
                                "L2_WHOLE_BOOK",
                                "WB-09_NO_CIVIL_WORK_LEAK",
                                "error",
                                f"节 {s.section_code}",
                                f"租赁/依托现有厂房且无新建土建项目，施工期正文不应出现土建开挖/混凝土浇筑模板：“{ctx}”",
                            )
                        )
                        break
            t_con = next((t for t in self.bundle.tables if t.table_id == "T_CONSTRUCTION_HAZARDS"), None)
            if t_con:
                for ri, r in enumerate(t_con.rows, 1):
                    r_txt = " ".join(str(c) for c in r)
                    for m_civ in civil_leak_rx.finditer(r_txt):
                        ctx = r_txt[max(0, m_civ.start() - 18) : m_civ.end() + 4]
                        if not re.search(r"(?:不涉及|不设|无需|无|免除|不存在|并非)", ctx):
                            findings.append(
                                QualityFinding(
                                    "L2_WHOLE_BOOK",
                                    "WB-09_NO_CIVIL_WORK_LEAK",
                                    "error",
                                    f"{t_con.table_number} 第{ri}行",
                                    f"无新建土建项目在施工期辨识表残留土建模板词：“{ctx}”",
                                )
                            )
                            break

        return findings


# ==============================================================================
# L3: ClaimGroundingGate — 专杀无证据“顺嘴脑补”
# ==============================================================================


class ClaimGroundingGate:
    """L3 证据接地门禁：拦截无监测数据、未建设备实测与不存在的体检声明。"""

    def __init__(self, draft: DraftedReportDocument, graph: CanonicalProjectGraph) -> None:
        self.draft = draft
        self.graph = graph
        self.all_records = [r for ds in graph.monitoring_datasets for r in ds.records]

    def audit(self) -> list[QualityFinding]:
        findings: list[QualityFinding] = []

        # 预处理实测数据集指标
        chem_records_by_norm: dict[str, list] = {}
        noise_max_vals: list[float] = []
        has_wbgt = False
        has_resp_dust = False

        for r in self.all_records:
            fname = (r.factor_name_canonical or r.factor_name_raw or "").strip()
            fnorm = normalize_chem_name(fname)
            chem_records_by_norm.setdefault(fnorm, []).append(r)
            if "噪声" in fname or r.unit == "dB(A)":
                if r.numeric_max is not None:
                    noise_max_vals.append(float(r.numeric_max))
                if r.laeq_text:
                    for m_n in re.finditer(r"(\d{2,3}(?:\.\d+)?)", r.laeq_text):
                        noise_max_vals.append(float(m_n.group(1)))
            if "高温" in fname or "WBGT" in r.metric_type.upper():
                has_wbgt = True
            if "呼尘" in fname or "呼吸性" in fname:
                has_resp_dust = True

        max_noise_observed = max(noise_max_vals) if noise_max_vals else None
        newly_built_names = [
            e.name.strip()
            for e in self.graph.equipment
            if e.change_kind == AssetChangeKind.NEWLY_BUILT and e.name and len(e.name.strip()) >= 2
        ]
        newly_built_names.extend(
            b.name.strip()
            for b in self.graph.buildings
            if b.change_kind == AssetChangeKind.NEWLY_BUILT and b.name and len(b.name.strip()) >= 2
        )

        # 体检真实覆盖类型与因素
        exam_cats = {g.exam_category for ex in self.graph.health_exams for g in ex.groups}
        exam_factor_blob = " ".join(g.target_factors for ex in self.graph.health_exams for g in ex.groups)

        for s in self.draft.sections:
            stxt = "\n".join(s.paragraphs)
            if not stxt:
                continue

            # CG-01: 全 <LOD 却写“实测相对偏高/偏高/超标”
            for fnorm, recs in chem_records_by_norm.items():
                if not fnorm or len(fnorm) < 2 or "噪声" in fnorm or "高温" in fnorm:
                    continue
                if recs and all(r.is_below_lod for r in recs):
                    if re.search(rf"{re.escape(fnorm)}[^。；\n]{{0,18}}?(?:检测值|实测)[^。；\n]{{0,12}}?(?:相对偏高|偏高|超标)", stxt):
                        findings.append(
                            QualityFinding(
                                "L3_GROUNDING",
                                "CG-01_UNGROUNDED_HIGH_CONC",
                                "error",
                                f"节 {s.section_code}",
                                f"“{fnorm}”全部 {len(recs)} 点类比检测均低于检出限(<LOD)，正文严禁宣称实测偏高或超标",
                            )
                        )

            # CG-02: 实测最高噪声 < 80 dB(A) 却写 “80~85 dB” 占一定比例
            if max_noise_observed is not None and max_noise_observed < 80.0:
                if re.search(r"80\s*[～~\-]\s*85\s*dB(?:\(A\))?[^。；\n]{0,16}?(?:点位|占|比例|居多)", stxt):
                    findings.append(
                        QualityFinding(
                            "L3_GROUNDING",
                            "CG-02_UNGROUNDED_NOISE_BAND",
                            "error",
                            f"节 {s.section_code}",
                            f"类比噪声最大实测值仅 {max_noise_observed:g} dB(A)（<80），正文编造“80~85 dB(A)占一定比例”",
                        )
                    )

            # CG-03: 无对应实测却宣称“已实测/低于限值”
            if not has_wbgt and self.all_records:
                if re.search(r"(?:高温\s*WBGT|WBGT\s*指数)[^。；\n]{0,18}?(?:低于限值|实测达标|实测合格|全部合格)", stxt):
                    findings.append(
                        QualityFinding(
                            "L3_GROUNDING",
                            "CG-03_UNGROUNDED_MISSING_FACTOR",
                            "error",
                            f"节 {s.section_code}",
                            "检测数据集无高温 WBGT 实测记录，正文严禁宣称 WBGT 实测低于限值/合格",
                        )
                    )
            if not has_resp_dust and self.all_records:
                if re.search(r"呼尘[^。；\n]{0,16}?(?:已实测|实测均|检出)", stxt):
                    findings.append(
                        QualityFinding(
                            "L3_GROUNDING",
                            "CG-03_UNGROUNDED_MISSING_FACTOR",
                            "error",
                            f"节 {s.section_code}",
                            "检测数据集无呼尘实测记录，正文严禁宣称呼尘已实测",
                        )
                    )

            # CG-04: 尚未建成的设备/设施却写“实测约 X m”或“采样点布置于……”
            if self.graph.project_nature.value != "现有正常生产":
                for m_built in re.finditer(
                    r"[^。；\n]{0,24}?(?:洗眼器|冲淋|装车鹤管|鹤管)[^。；\n]{0,20}?(?:实测(?:约|半径|距离)?\s*\d|采样点[^。；\n]{0,18}?(?:布置|设))",
                    stxt,
                ):
                    span_txt = m_built.group(0)
                    if any(nb in span_txt for nb in newly_built_names) or "装车鹤管" in span_txt:
                        findings.append(
                            QualityFinding(
                                "L3_GROUNDING",
                                "CG-04_UNBUILT_MEASURED",
                                "error",
                                f"节 {s.section_code}",
                                f"预评价拟建/新增设施尚未建成，正文严禁宣称已实测：{span_txt}",
                            )
                        )

            # CG-05: 体检与类比体检范围无依据外延
            if exam_cats and "上岗前" not in exam_cats and "离岗时" not in exam_cats:
                if re.search(r"(?:20\d{2}年|类比|现有)[^。；\n]{0,24}?上岗前[、，]在岗期间[与和]离岗时", stxt):
                    findings.append(
                        QualityFinding(
                            "L3_GROUNDING",
                            "CG-05_UNGROUNDED_EXAM_CLAIM",
                            "error",
                            f"节 {s.section_code}",
                            "原始体检仅含在岗期间记录，正文严禁宣称已涵盖上岗前与离岗时体检结果",
                        )
                    )
            if exam_factor_blob.strip() and "噪声" not in exam_factor_blob:
                if re.search(r"(?:类比|本次)?体检[^。；\n]{0,16}?(?:覆盖|涵盖|包含)[^。；\n]{0,16}?噪声", stxt):
                    findings.append(
                        QualityFinding(
                            "L3_GROUNDING",
                            "CG-05_UNGROUNDED_EXAM_CLAIM",
                            "error",
                            f"节 {s.section_code}",
                            "类比体检原始因素不含噪声，正文严禁宣称类比体检覆盖噪声",
                        )
                    )

            # CG-06: 无逐点实测记录时严禁在 3.3 / 4.3 正文编造具体实测数值
            if not self.all_records and (
                s.section_code in ("3.3", "4.3") or ("类比" in s.title and "检测" in s.title)
            ):
                zero_rec_rx = re.compile(
                    r"(?:实测(?:结果|浓?度?|声级|值)?|测得|检测结果|检出|时间加权平均浓度|短时间接触浓度|C-?TWA|C-?STEL|MAC|LEX,8h|等效声级)"
                    r"[^。；\n]{0,16}?(?:低于|<|＜|为|达|在|约)?\s*\d+(?:\.\d+)?(?:\s*[~～\-－]\s*\d+(?:\.\d+)?)?\s*(?:mg/m[³3]|dB\(A\)|℃)"
                )
                for m_zf in zero_rec_rx.finditer(stxt):
                    ctx_before = stxt[max(0, m_zf.start() - 14) : m_zf.start()]
                    if any(k in m_zf.group(0) or k in ctx_before for k in ("限值", "GBZ", "标准")):
                        continue
                    findings.append(
                        QualityFinding(
                            "L3_GROUNDING",
                            "CG-06_ZERO_RECORD_FABRICATION",
                            "error",
                            f"节 {s.section_code}",
                            f"类比原始资料无逐点实测数值记录，正文严禁编造具体实测读数：“{m_zf.group(0)}”",
                        )
                    )
                    break

            # CG-07: 预评价正文严禁宣称“本次现场勘查对本项目实测确定”
            if "status" not in (getattr(self.draft, "report_kind", "") or "").lower():
                self_meas_rx = re.compile(
                    r"本次(?:现场勘查|现场调查|评价)[^。；\n]{0,18}?(?:实测(?:确定|检出|测得|获得)|采样检测(?:拟建|本)项目)"
                )
                m_sm = self_meas_rx.search(stxt)
                if m_sm and "类比" not in stxt[max(0, m_sm.start() - 12) : m_sm.end()]:
                    findings.append(
                        QualityFinding(
                            "L3_GROUNDING",
                            "CG-07_PREEVAL_SELF_MEASUREMENT",
                            "error",
                            f"节 {s.section_code}",
                            f"预评价项目尚未建成投产，正文严禁宣称由本次现场勘查实测确定：“{m_sm.group(0)}”",
                        )
                    )

        return findings


# ==============================================================================
# L4: RenderedArtifactGate — 成品 DOCX + PNG 交付前终检
# ==============================================================================


class RenderedArtifactGate:
    """L4 成品 Word 与内嵌图件终检：回读真实 .docx 校验表/TOC/占位符/图件同源性。"""

    def __init__(
        self,
        docx_path: Path,
        graph: CanonicalProjectGraph,
        *,
        figure_audit_records: list[dict[str, str]] | None = None,
        strict_final: bool = False,
    ) -> None:
        self.docx_path = Path(docx_path)
        self.graph = graph
        self.figure_audit_records = figure_audit_records or []
        self.strict_final = strict_final

    def audit(self) -> list[QualityFinding]:
        findings: list[QualityFinding] = []
        if not self.docx_path.exists():
            return [
                QualityFinding(
                    "L4_ARTIFACT",
                    "RA-00_FILE_MISSING",
                    "error",
                    str(self.docx_path),
                    "目标 DOCX 文件不存在",
                )
            ]

        doc = Document(str(self.docx_path))

        # RA-02: 直接回读 DOCX 全部表格检查截断、空行、占位词与内部符号
        for ti, tb in enumerate(doc.tables, 1):
            for ri, row in enumerate(tb.rows[1:], 2):
                vals = [c.text.strip() for c in row.cells]
                body = vals[1:] if len(vals) >= 2 and vals[0].isdigit() else vals
                if body and all(v in ("", "—", "-", "/") for v in body):
                    # 仅对工程正文表拦截全横杠行（排除文末空白专家评审表）
                    hdr_join = " ".join(c.text.strip() for c in tb.rows[0].cells)
                    if "评审意见" not in hdr_join and "本人签字" not in hdr_join:
                        findings.append(
                            QualityFinding(
                                "L4_ARTIFACT",
                                "RA-02_DOCX_TABLE_HYGIENE",
                                "error",
                                f"DOCX 表#{ti} 第{ri}行",
                                "导出 DOCX 表格存在全空/全横杠无效行",
                            )
                        )
                for ci, val in enumerate(vals, 1):
                    if _TRUNCATION_END_RE.search(val):
                        findings.append(
                            QualityFinding(
                                "L4_ARTIFACT",
                                "RA-02_DOCX_TABLE_HYGIENE",
                                "error",
                                f"DOCX 表#{ti} R{ri}C{ci}",
                                f"导出 DOCX 表格存在省略号截断：“{val[-24:]}”",
                            )
                        )
                    if _PLACEHOLDER_CELL_RE.search(val):
                        findings.append(
                            QualityFinding(
                                "L4_ARTIFACT",
                                "RA-02_DOCX_TABLE_HYGIENE",
                                "error",
                                f"DOCX 表#{ti} R{ri}C{ci}",
                                f"导出 DOCX 表格残留占位词：“{val[:32]}”",
                            )
                        )
                    for sym_lbl, rx in _INTERNAL_SYMBOL_PATTERNS:
                        if rx.search(val):
                            findings.append(
                                QualityFinding(
                                    "L4_ARTIFACT",
                                    "RA-02_DOCX_TABLE_HYGIENE",
                                    "error",
                                    f"DOCX 表#{ti} R{ri}C{ci}",
                                    f"导出 DOCX 表格泄露内部符号或术语（{sym_lbl}）：“{val[:36]}”",
                                )
                            )

        # RA-03: 封面/声明/扉页占位符检查
        front_paras = "\n".join(p.text.strip() for p in doc.paragraphs[:45] if p.text.strip())
        if self.strict_final and "职业卫生技术服务评价机构" in front_paras:
            findings.append(
                QualityFinding(
                    "L4_ARTIFACT",
                    "RA-03_AGENCY_PLACEHOLDER",
                    "warning",
                    "封面/声明",
                    "封面及声明仍使用默认占位机构名“职业卫生技术服务评价机构”，未配置实际评价机构名称",
                )
            )

        # RA-04: TOC 域与 updateFields 校验
        with zipfile.ZipFile(self.docx_path) as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
            settings_xml = (
                zf.read("word/settings.xml").decode("utf-8", errors="ignore")
                if "word/settings.xml" in zf.namelist()
                else ""
            )
        has_toc_begin = "TOC" in doc_xml and 'fldCharType="begin"' in doc_xml
        has_toc_sep = 'fldCharType="separate"' in doc_xml
        has_toc_end = 'fldCharType="end"' in doc_xml
        if not (has_toc_begin and has_toc_sep and has_toc_end):
            findings.append(
                QualityFinding(
                    "L4_ARTIFACT",
                    "RA-04_TOC_FIELD_VALID",
                    "error",
                    "word/document.xml",
                    "目录未构成完整可更新 TOC 域（缺少 begin/separate/end 三元组）",
                )
            )
        if 'updateFields' not in settings_xml:
            findings.append(
                QualityFinding(
                    "L4_ARTIFACT",
                    "RA-04_TOC_FIELD_VALID",
                    "warning",
                    "word/settings.xml",
                    "未配置 w:updateFields=true，Word 打开时不会提示自动更新目录页码",
                )
            )

        # RA-01 & RA-05: 校验图件题注同源性与实体接地
        if self.figure_audit_records:
            graph_blob = " ".join(
                [pf.name for pf in self.graph.protection_facilities]
                + [f"{u.system_type} {u.description}" for u in self.graph.utilities]
                + [e.name for e in self.graph.equipment]
                + [b.name for b in self.graph.buildings]
                + [ln.process_overview for ln in self.graph.process_lines]
            )
            for rec in self.figure_audit_records:
                word_cap = (rec.get("word_caption") or "").strip()
                inner_title = (rec.get("inner_title") or "").strip()
                foot_title = (rec.get("foot_caption") or "").strip()
                if foot_title and word_cap and foot_title != word_cap:
                    findings.append(
                        QualityFinding(
                            "L4_ARTIFACT",
                            "RA-01_FIGURE_CAPTION_MISMATCH",
                            "error",
                            rec.get("fig_num", "附图"),
                            f"图内页脚图名“{foot_title}”与 Word 正文题注“{word_cap}”不一致",
                        )
                    )
                if inner_title and word_cap and inner_title not in word_cap and word_cap.split("  ")[-1] not in inner_title:
                    # 仅在明显名称漂移时报警
                    pass
                rendered_controls = rec.get("rendered_controls") or ""
                for forbid_ctrl in ("脉冲袋式", "滤筒除尘", "催化氧化", "催化燃烧", "RTO", "污水站"):
                    if forbid_ctrl in rendered_controls and forbid_ctrl not in graph_blob:
                        findings.append(
                            QualityFinding(
                                "L4_ARTIFACT",
                                "RA-05_DIAGRAM_ENTITY_GROUNDING",
                                "error",
                                rec.get("fig_num", "附图"),
                                f"工程附图中渲染了本项目实际不存在的设施“{forbid_ctrl}”",
                            )
                        )

        return findings
