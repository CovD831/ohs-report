"""GBZ/T 298—2017 半定量职业健康风险评估矩阵 + Brief-Scala 超长工时折减引擎。

本模块 100% 确定性数学与国标公式推导，零 LLM 依赖：
1. `compute_brief_scala_rf`: 对照 GBZ 2.1—2019 附录 A，计算日/周超长工时折减系数 RF（取最严格值，下限保护 0.2）。
2. `evaluate_gbzt298_risk_matrix`: 依据 GBZ/T 298—2017 对化学有害因素与生产性粉尘执行 HR 确定性赋分、
   三路自适应 ER 路由（接触比值法 F.3.1 / 综合指数法 F.3.3 / 接触指数法 F.3.2）、风险指数 R 与 COSHH 控制分级。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.domain.engineering import EnclosureLevel, MaterialItem, PhysicalState
from ehs_eval.knowledge import extract_core_chem_name, normalize_chem_name
from ehs_eval.plugins.ohs_pre_eval.analyzers import (
    EvaluatedHazardFactor,
    EvaluatedMonitoringSummary,
    PHYSICAL_FACTORS_CANONICAL,
    _annual_usage_to_tons,
    _strip_dust_fraction_suffix,
    canonicalize_factor_token,
    compute_hazard_annual_tons_map,
    is_low_temp_solid_polymer_extrusion,
)
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import (
    ChemPhysProfile,
    lookup_physicochemical,
)


@dataclass
class ChemicalRiskRow:
    """GBZ/T 298—2017 半定量职业健康风险评估结果行。"""

    seq_no: int
    factor_name: str
    category: str
    method_used: str  # "接触比值法(F.3.1)" / "综合指数法(F.3.3)" / "接触指数法(F.3.2)"
    hr_level: int  # 1..5
    hr_basis: str
    er_level: int  # 1..5
    er_basis: str
    risk_index: int  # 1..5
    risk_label: str  # 1级-可忽略风险 / 2级-低风险 / 3级-中等风险 / 4级-高风险 / 5级-极高风险
    coshh_control_band: str  # CS1 全面通风 / CS2 局部排风工程控制 / CS3 密闭围护自动化 / CS4 专家定制特殊控制
    verdict_note: str


_RISK_LABELS: dict[int, str] = {
    1: "1级-可忽略风险",
    2: "2级-低风险",
    3: "3级-中等风险",
    4: "4级-高风险",
    5: "5级-极高风险",
}

_HR5_SUBSTRING_TOKENS: tuple[str, ...] = (
    "二异氰酸酯",
    "异氰酸酯",
    "甲醛",
    "环氧乙烷",
    "六价铬",
    "三氧化铬",
    "铬酸盐",
    "氟化氢",
    "氢氟酸",
    "氰化氢",
    "砷化氢",
    "光气",
    "氯乙烯",
    "1,3-丁二烯",
)
_HR5_EXACT_TOKENS: frozenset[str] = frozenset({"苯", "tdi", "mdi", "hdi"})

_HR4_SUBSTRING_TOKENS: tuple[str, ...] = (
    "苯乙烯",
    "丙烯腈",
    "二氯甲烷",
    "甲基吡咯烷酮",
    "二甲基甲酰胺",
    "二甲基乙酰胺",
    "硫酸",
    "盐酸",
    "氯化氢",
    "氢氧化钠",
    "氢氧化钾",
    "硝酸",
    "磷酸",
    "氢溴酸",
    "马来酸酐",
    "顺酐",
    "邻苯二甲酸酐",
    "苯酐",
    "偏苯三酸酐",
    "丙烯酸",
    "甲基丙烯酸",
    "苯酚",
    "苯胺",
    "硝基苯",
    "钴及其化合物",
    "环氧丙烷",
    "环氧氯丙烷",
    "三氯乙烯",
    "四氯乙烯",
    "三氯甲烷",
    "二氯乙烷",
    "过氧化甲乙酮",
    "过氧化苯甲酰",
    "硫化氢",
    "氯气",
    "氨",
    "五氯化磷",
    "三氯氧磷",
    "五氟化磷",
    "氯化亚砜",
    "氯硅烷",
    "六氟磷酸锂",
)
_HR4_EXACT_TOKENS: frozenset[str] = frozenset({"nmp", "dmf", "dmac"})

_HR3_SUBSTRING_TOKENS: tuple[str, ...] = (
    "甲苯",
    "氟化物",
    "氟及其化合物",
    "二氧化氮",
    "氮氧化物",
    "滑石粉",
    "矽尘",
    "一氧化碳",
    "二氧化硫",
    "正己烷",
)


def _round_half_up_int(val: float, lo: int = 1, hi: int = 5) -> int:
    rounded = int(Decimal(val).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return max(lo, min(hi, rounded))


def compute_brief_scala_rf(hours_per_shift: float, hours_per_week: float) -> tuple[float, str]:
    """对照 GBZ 2.1—2019 附录 A 计算 Brief-Scala 超长工时折减系数 RF。

    - 当 h > 8 h/d 时：RF_d = (8 / h) * ((24 - h) / 16)
    - 当 h_w > 40 h/wk 时：RF_w = (40 / h_w) * ((168 - h_w) / 128)
    - 取严格值（最小者），并执行下限保护 0.2。
    - 若 h <= 8 且 h_w <= 40，返回 (1.0, "标准8h/40h工时，RF=1.00")。
    """
    if hours_per_shift <= 0 or hours_per_shift > 24:
        raise ValueError(f"单班工作时长 hours_per_shift 须在 (0, 24] 范围内，当前为 {hours_per_shift}")
    if hours_per_week <= 0 or hours_per_week > 168:
        raise ValueError(f"周工作时长 hours_per_week 须在 (0, 168] 范围内，当前为 {hours_per_week}")

    if hours_per_shift <= 8.0 and hours_per_week <= 40.0:
        return 1.0, "标准8h/40h工时，RF=1.00"

    parts: list[str] = []
    candidates: list[float] = []

    if hours_per_shift > 8.0:
        rf_d = (8.0 / hours_per_shift) * ((24.0 - hours_per_shift) / 16.0)
        candidates.append(rf_d)
        parts.append(
            f"日折减 RF_d=(8/{hours_per_shift:g})×((24-{hours_per_shift:g})/16)={rf_d:.4f}"
        )

    if hours_per_week > 40.0:
        rf_w = (40.0 / hours_per_week) * ((168.0 - hours_per_week) / 128.0)
        candidates.append(rf_w)
        parts.append(
            f"周折减 RF_w=(40/{hours_per_week:g})×((168-{hours_per_week:g})/128)={rf_w:.4f}"
        )

    raw_min = min(candidates)
    clamped = raw_min < 0.2
    rf_final = round(max(0.2, raw_min), 4)

    clamp_note = "（触发下限保护取0.20）" if clamped else ""
    note = f"GBZ 2.1 附录A Brief-Scala折减：{'；'.join(parts)}，取严格值 RF={rf_final:.2f}{clamp_note}"
    return rf_final, note


def _score_hr(hz: EvaluatedHazardFactor) -> tuple[int, str]:
    """HR 危害特征分级确定性赋分（1..5，严格按具体化学物真实毒理属性定级，杜绝笼统错标生殖毒性或高毒目录）。"""
    canon = hz.canonical_name
    norm = normalize_chem_name(canon)
    core = extract_core_chem_name(canon)
    raw_core = extract_core_chem_name(hz.raw_name)
    note_txt = f"{hz.excursion_or_note} {hz.oel_summary}"

    # HR = 5
    reasons_5: list[str] = []
    if hz.is_highly_toxic:
        reasons_5.append("列入《高毒物品目录》")
    if hz.iarc_group == "1" and "丙烯腈" not in canon:
        reasons_5.append("IARC 1类确认人类致癌物")
    if "二异氰酸酯" in canon or "异氰酸酯" in canon or core in ("tdi", "mdi", "hdi") or raw_core in ("tdi", "mdi", "hdi"):
        reasons_5.append("强呼吸及皮肤致敏物（GBZ 2.1 标“敏”，可诱发职业性哮喘）")
    elif (
        core == "苯"
        or raw_core == "苯"
        or hz.cas == "71-43-2"
        or any(tok in canon or tok in norm for tok in _HR5_SUBSTRING_TOKENS)
    ):
        if not reasons_5:
            reasons_5.append("高毒急性中毒/强腐蚀灼伤或确认致癌高危物质")
    if reasons_5:
        return 5, f"HR=5（{'、'.join(reasons_5)}，就高定级）"

    # HR = 4
    reasons_4: list[str] = []
    if hz.iarc_group in ("2A", "2B") or "丙烯腈" in canon:
        g_lbl = "2B" if "丙烯腈" in canon else hz.iarc_group
        reasons_4.append(f"GBZ 2.1/IARC {g_lbl}类致癌物")
    if (
        core in _HR4_EXACT_TOKENS
        or raw_core in _HR4_EXACT_TOKENS
        or any(k in canon for k in ("甲基吡咯烷酮", "二甲基甲酰胺", "二甲基乙酰胺"))
    ):
        reasons_4.append("具明确生殖/发育毒性及强经皮吸收有机溶剂")
    elif any(k in canon for k in ("马来酸酐", "顺酐", "邻苯二甲酸酐", "苯酐", "偏苯三酸酐", "酸酐", "钴及其化合物")):
        reasons_4.append("强呼吸及皮肤致敏物（可诱发职业性哮喘）")
    elif "甲基丙烯酸甲酯" in canon:
        reasons_4.append("上呼吸道及皮肤刺激致敏物（反复接触易诱发皮炎及哮喘）")
    elif (
        any(
            k in canon
            for k in (
                "硫酸", "盐酸", "氯化氢", "氢氧化钠", "氢氧化钾", "硝酸", "磷酸", "氢溴酸",
                "苯酚", "五氯化磷", "三氯氧磷", "五氟化磷", "氯化亚砜", "氯硅烷", "六氟磷酸锂",
            )
        )
        or (("丙烯酸" in canon or "甲基丙烯酸" in canon) and "酯" not in canon)
    ):
        reasons_4.append("强腐蚀性/急性化学灼伤及黏膜剧烈刺激物质")
    elif any(k in canon for k in ("苯胺", "硝基苯")):
        reasons_4.append("易经皮吸收致急性高铁血红蛋白血症高危芳胺/硝基物")
    elif any(
        (tok in canon or tok in norm)
        and not (tok in ("丙烯酸", "甲基丙烯酸") and "酯" in canon)
        for tok in _HR4_SUBSTRING_TOKENS
    ):
        reasons_4.append("重点高危有机单体/溶剂或急性中毒风险物质")

    if "敏" in note_txt:
        if not any("致敏" in r for r in reasons_4):
            reasons_4.append("GBZ 2.1 标注致敏（敏）")
    if "皮" in note_txt:
        if not any("经皮" in r for r in reasons_4):
            reasons_4.append("GBZ 2.1 标注经皮吸收（皮）")
    if hz.primary_limit_num is not None and hz.primary_limit_num < 2.0:
        reasons_4.append(f"接触限值 {hz.primary_limit_num:g} {hz.primary_limit_unit} < 2.0 mg/m³")
    if reasons_4:
        return 4, f"HR=4（{'、'.join(reasons_4)}）"

    # HR = 3
    if hz.primary_limit_num is not None and 2.0 <= hz.primary_limit_num <= 20.0:
        return 3, f"HR=3（接触限值 {hz.primary_limit_num:g} {hz.primary_limit_unit}，处于 2.0~20.0 mg/m³ 区间）"
    if any(tok in canon or tok in norm for tok in _HR3_SUBSTRING_TOKENS):
        return 3, "HR=3（中等毒性有机溶剂/刺激性气体或矽尘/滑石粉）"

    # HR = 2 (保守评估下限取 2)
    if hz.primary_limit_num is not None and 20.0 < hz.primary_limit_num <= 100.0:
        return 2, f"HR=2（接触限值 {hz.primary_limit_num:g} {hz.primary_limit_unit}，处于 20.0~100.0 mg/m³ 区间）"
    if hz.primary_limit_num is not None and hz.primary_limit_num > 100.0:
        return 2, f"HR=2（低毒物质，接触限值 {hz.primary_limit_num:g} {hz.primary_limit_unit}，保守取2级）"
    return 2, "HR=2（一般粉尘/低毒化学物或暂无中国OEL，按保守原则取2级）"


def _detect_dominant_enclosure(graph: CanonicalProjectGraph) -> tuple[EnclosureLevel, int, str]:
    """推导项目主体工艺密闭与工程防护等级，返回 (EnclosureLevel, EI2, 说明)。"""
    counts: dict[EnclosureLevel, int] = {}
    for line in graph.process_lines:
        for step in line.steps:
            if step.enclosure_level != EnclosureLevel.UNKNOWN:
                counts[step.enclosure_level] = counts.get(step.enclosure_level, 0) + 1
    for eq in graph.equipment:
        if eq.enclosure_level != EnclosureLevel.UNKNOWN:
            counts[eq.enclosure_level] = counts.get(eq.enclosure_level, 0) + 1

    if counts:
        dominant = max(counts.items(), key=lambda kv: kv[1])[0]
    else:
        # 从工艺描述与防护设施文本保守推断
        text_blob = " ".join(
            [ln.process_overview for ln in graph.process_lines]
            + [st.description + " " + (st.worker_operation_mode or "") for ln in graph.process_lines for st in ln.steps]
            + [pf.name + " " + (pf.technical_params or "") for pf in graph.protection_facilities]
        )
        if any(k in text_blob for k in ("全密闭", "DCS", "PLC", "管道输送", "管道化")):
            dominant = EnclosureLevel.FULL_CLOSED_DCS
        elif any(k in text_blob for k in ("局部排风", "局部抽风", "集气罩", "袋式除尘", "负压")):
            dominant = EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST
        elif any(k in text_blob for k in ("人工投料", "间歇", "手工", "拆袋")):
            dominant = EnclosureLevel.MANUAL_INTERMITTENT
        elif any(k in text_blob for k in ("敞口", "露天敞开")):
            dominant = EnclosureLevel.OPEN_OPERATION
        else:
            dominant = EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST if graph.protection_facilities else EnclosureLevel.MANUAL_INTERMITTENT

    mapping = {
        EnclosureLevel.FULL_CLOSED_DCS: (1, "全密闭DCS/管道输送"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST: (2, "半密闭配局部排风"),
        EnclosureLevel.MANUAL_INTERMITTENT: (3, "间歇人工操作"),
        EnclosureLevel.OPEN_OPERATION: (4, "敞口作业"),
        EnclosureLevel.UNKNOWN: (3, "密闭等级待核实按间歇人工计"),
    }
    ei2, desc = mapping[dominant]
    return dominant, ei2, desc


def _extract_max_process_temp_for_hazard(
    graph: CanonicalProjectGraph,
    hz: EvaluatedHazardFactor,
    mat: MaterialItem | None,
) -> float | None:
    """提取物料或危害因素在工艺工序/加热设备中的真实最高操作温度（℃），支撑热熔态 EI1 判定。"""
    tokens = [
        t for t in (
            hz.canonical_name,
            hz.raw_name,
            mat.name if mat else None,
            *(mat.canonical_chemical_names if mat else []),
        )
        if t and len(t) >= 2
    ]
    matched_temps: list[float] = []
    fallback_thermal_temps: list[float] = []
    temp_rx = re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:[～~—\-至到]\s*(-?\d+(?:\.\d+)?)\s*)?[℃°C]")
    furnace_rx = re.compile(r"炉|窑|RTO|RRTO|焚烧|煅烧|熔融|裂解")

    def _collect_temps(txt: str, bucket: list[float], *, allow_extreme: bool = True) -> None:
        raw_vals: list[float] = []
        for m in temp_rx.finditer(txt):
            for grp in (m.group(1), m.group(2)):
                if not grp:
                    continue
                try:
                    val = float(grp)
                except ValueError:
                    continue
                if -50.0 <= val <= 1500.0:
                    raw_vals.append(val)
        if not allow_extreme and any(v <= 150.0 for v in raw_vals) and any(v >= 450.0 for v in raw_vals):
            raw_vals = [v for v in raw_vals if v < 450.0]
        bucket.extend(raw_vals)

    for ln in graph.process_lines:
        for st in ln.steps:
            st_blob = " ".join(
                p for p in (
                    st.name,
                    st.description,
                    st.operating_conditions or "",
                    " ".join(st.input_materials),
                )
                if p
            )
            _collect_temps(st_blob, fallback_thermal_temps)
            if any(tok in st_blob for tok in tokens):
                _collect_temps(st_blob, matched_temps)

    for eq in graph.equipment:
        eq_blob = " ".join(p for p in (eq.name, eq.operating_temp_c or "", " ".join(eq.involved_media)) if p)
        is_furnace_eq = bool(furnace_rx.search(eq.name or ""))
        if eq.operating_temp_c:
            _collect_temps(eq.operating_temp_c, fallback_thermal_temps, allow_extreme=is_furnace_eq)
        if any(tok in eq_blob for tok in tokens):
            _collect_temps(eq_blob, matched_temps, allow_extreme=is_furnace_eq)

    pool = matched_temps or fallback_thermal_temps
    return max(pool) if pool else None


def _score_ei1_volatility_or_dust(
    hz: EvaluatedHazardFactor,
    prof: ChemPhysProfile | None,
    mat: MaterialItem | None,
    *,
    is_low_temp_trace_monomer: bool = False,
    max_process_temp_c: float | None = None,
) -> tuple[int, str]:
    """EI1：物质挥发性（沸点/蒸气压）或粉尘逸散属性赋分（1..5，支持热熔态操作温窗纠偏）。"""
    if is_low_temp_trace_monomer:
        return 1, "加工温度≤230℃远低于高分子热裂解温度290~450℃，仅热熔机头极微量残单逸散"
    if "甲醛" in hz.canonical_name and mat is not None and "多聚甲醛" in mat.name:
        return 2, "固态多聚甲醛受热微量解聚逸散"
    mp = prof.mp_c if prof else None
    bp = mat.boiling_point_c if (mat and mat.boiling_point_c is not None) else (prof.bp_c if prof else None)
    vp = prof.vp_kpa_20c if prof else None
    is_known_liquid_or_gas = (
        prof is not None
        and (prof.bp_c is not None or prof.vp_kpa_20c is not None)
        and (prof.mp_c is None or prof.mp_c <= 25.0)
    )

    if hz.category == "粉尘" or (mat and mat.physical_state == PhysicalState.SOLID_POWDER and not is_known_liquid_or_gas):
        if any(k in hz.canonical_name for k in ("矽尘", "二氧化硅", "炭黑", "滑石粉")) and "白炭黑" not in hz.canonical_name and "非晶态" not in hz.canonical_name:
            return 4, "微细/高危害粉体扬尘"
        return 3, "一般生产性粉尘"

    if mp is not None and mp > 25.0:
        if max_process_temp_c is not None and max_process_temp_c >= mp + 20.0:
            if bp is not None and (bp - max_process_temp_c) <= 60.0:
                return 3, f"热态工艺挥发(MP={mp:g}℃，工艺温窗达{max_process_temp_c:g}℃)"
            return 2, f"热熔态微挥发/蒸气逸散(MP={mp:g}℃，工艺温窗达{max_process_temp_c:g}℃)"
        if vp is not None and vp >= 0.01:
            return 2, f"常温固态热态微挥发(MP={mp:g}℃)"
        return 1, f"常温固态极低挥发(MP={mp:g}℃)"
    if (mat and mat.physical_state == PhysicalState.GAS) or (bp is not None and bp < 20.0) or (vp is not None and vp >= 100.0):
        return 5, f"常温气态/极低沸点(BP={bp:g}℃)" if bp is not None else "常温气态极易逸散"
    if (bp is not None and bp <= 65.0) or (vp is not None and vp >= 10.0):
        return 4, f"高挥发(BP={bp:g}℃)" if bp is not None else f"高蒸气压(VP={vp:g} kPa)"
    if (bp is not None and bp <= 150.0) or (vp is not None and vp >= 0.5):
        return 3, f"中等挥发(BP={bp:g}℃)" if bp is not None else f"中等蒸气压(VP={vp:g} kPa)"
    if bp is not None and bp > 250.0:
        return 1, f"极低挥发高沸点(BP={bp:g}℃)"
    if bp is not None:
        return 2, f"低挥发高沸点(BP={bp:g}℃)"
    return 3, "理化参数缺省按中等挥发保守计"


def _score_ei3_weekly_usage(
    mat: MaterialItem | None,
    *,
    effective_tons_yr: float | None = None,
    is_low_temp_trace_monomer: bool = False,
) -> tuple[int, str]:
    """EI3：年用量折算周用量等级（1..5，优先采用双向核心化学名归并后的真实有效年耗量）。"""
    if is_low_temp_trace_monomer:
        return 1, "固态粒子痕量残单(<10kg/wk)"
    if effective_tons_yr is not None and effective_tons_yr >= 0:
        tons_yr = effective_tons_yr
    elif mat is not None:
        tons_yr = _annual_usage_to_tons(mat.annual_usage)
    else:
        return 3, "未匹配单耗按中等周用量计"
    if tons_yr < 0:
        return 3, "年用量待核实按中等周用量计"
    tons_wk = tons_yr / 50.0
    if tons_wk < 0.01:
        return 1, f"周用量{tons_wk*1000:.1f}kg(<10kg/wk)"
    if tons_wk < 0.1:
        return 2, f"周用量{tons_wk*1000:.1f}kg(10~100kg/wk)"
    if tons_wk < 1.0:
        return 3, f"周用量{tons_wk:.2f}t/wk(0.1~1t/wk)"
    if tons_wk < 10.0:
        return 4, f"周用量{tons_wk:.2f}t/wk(1~10t/wk)"
    return 5, f"周用量{tons_wk:.1f}t/wk(≥10t/wk)"


def _parse_exposure_hours_from_desc(desc: str | None) -> float | None:
    if not desc:
        return None
    m_h = re.search(r"(\d+(?:\.\d+)?)\s*(?:h|小时)", desc, re.IGNORECASE)
    if m_h:
        return float(m_h.group(1))
    m_min = re.search(r"(\d+(?:\.\d+)?)\s*(?:min|分钟)", desc, re.IGNORECASE)
    if m_min:
        return round(float(m_min.group(1)) / 60.0, 2)
    return None


def _score_ei4_exposure_duration(
    graph: CanonicalProjectGraph,
    hz: EvaluatedHazardFactor,
    max_shift_hours: float,
) -> tuple[int, str]:
    """EI4：单班接触时长等级（1..5）。"""
    targets = {
        normalize_chem_name(hz.canonical_name),
        extract_core_chem_name(hz.canonical_name),
        normalize_chem_name(hz.raw_name),
    }
    post_hours: list[float] = []
    for p in graph.workforce_posts:
        matched = any(
            normalize_chem_name(canonicalize_factor_token(dh) or dh) in targets
            for dh in p.declared_hazards
        )
        if not matched:
            continue
        if p.exposure_hours_per_shift is not None and p.exposure_hours_per_shift > 0:
            post_hours.append(float(p.exposure_hours_per_shift))
        else:
            parsed = _parse_exposure_hours_from_desc(p.exposure_duration_desc)
            if parsed is not None and parsed > 0:
                post_hours.append(parsed)

    if post_hours:
        h = max(post_hours)
        src_lbl = f"岗位单班接触{h:g}h"
    else:
        # 巡检/密闭操作保守取单班时长的 50%（至少 2h），若超长班则按班时计
        h = max_shift_hours if max_shift_hours > 8.0 else min(max_shift_hours, 4.0)
        src_lbl = f"按班制折算单班接触{h:g}h"

    if h <= 1.0:
        return 1, src_lbl
    if h <= 2.0:
        return 2, src_lbl
    if h <= 4.0:
        return 3, src_lbl
    if h <= 8.0:
        return 4, src_lbl
    return 5, src_lbl


def _ratio_to_er_level(ratio_adj: float) -> int:
    if ratio_adj < 0.1:
        return 1
    if ratio_adj < 0.5:
        return 2
    if ratio_adj < 1.0:
        return 3
    if ratio_adj < 2.0:
        return 4
    return 5


def _determine_coshh_band(risk_index: int, hr_level: int) -> str:
    if risk_index >= 5 or (risk_index == 4 and hr_level == 5):
        return "CS4 专家定制特殊控制"
    if risk_index == 4:
        return "CS3 密闭围护自动化"
    if risk_index == 3:
        return "CS2 局部排风工程控制"
    if risk_index == 2 and hr_level >= 4:
        return "CS2 局部排风工程控制"
    return "CS1 全面通风"


def _build_verdict_note(risk_index: int, hr_level: int, method_used: str, rf: float) -> str:
    rf_tag = f"（已计入超长工时折减 RF={rf:.2f}）" if rf < 1.0 else ""
    if risk_index >= 4:
        return f"高风险重点管控项{rf_tag}：须落实全密闭自动化、局部强排风、固定式气体报警联锁与严格PPE及年度健康监护（{method_used}）"
    if risk_index == 3:
        return f"中等风险控制项{rf_tag}：须保障局部排风罩控制风速达标、规范佩戴对应滤件PPE并定期委托检测（{method_used}）"
    if hr_level >= 4:
        return f"低风险但固有毒害等级高(HR={hr_level}){rf_tag}：严防跑冒滴漏及急性事故逸散，保持现有工程防护稳定运行（{method_used}）"
    return f"风险水平可控{rf_tag}：维持全面通风与常规职业卫生管理及定期监测即可满足要求（{method_used}）"


def _synthesize_material_fallback_hazards(graph: CanonicalProjectGraph) -> list[EvaluatedHazardFactor]:
    """当 hazards 仅含物理因素（如部分新建项目原件未列 OEL 化学台账）时，从高用量可识别物料构建 F.3.2 评估对象。"""
    synthesized: list[EvaluatedHazardFactor] = []
    seen: set[str] = set()
    sorted_mats = sorted(graph.materials, key=lambda m: _annual_usage_to_tons(m.annual_usage), reverse=True)
    for m in sorted_mats:
        prof = lookup_physicochemical(m.name, m.cas_numbers[0] if m.cas_numbers else None)
        if prof is None and m.canonical_chemical_names:
            for cn in m.canonical_chemical_names:
                prof = lookup_physicochemical(cn, m.cas_numbers[0] if m.cas_numbers else None)
                if prof is not None:
                    break
        if prof is None:
            continue
        nk = normalize_chem_name(prof.canonical_name)
        if nk in seen:
            continue
        seen.add(nk)
        cat = "粉尘" if m.physical_state == PhysicalState.SOLID_POWDER else "化学有害因素"
        synthesized.append(
            EvaluatedHazardFactor(
                raw_name=m.name,
                canonical_name=prof.canonical_name,
                category=cat,
                cas=prof.cas,
                is_highly_toxic=False,
                is_hazchem=True,
                iarc_group=None,
                is_focus_hazard=True,
                primary_limit_num=None,
                oel_summary="暂按 GBZ/T 298 接触指数法(F.3.2)评估",
                derived_sources=[f"原辅料台账({m.name})"],
            )
        )
        if len(synthesized) >= 20:
            break
    return synthesized


def evaluate_gbzt298_risk_matrix(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
    mon_summaries: list[EvaluatedMonitoringSummary],
) -> list[ChemicalRiskRow]:
    """依据 GBZ/T 298—2017 对化学有害因素与生产性粉尘执行半定量职业健康风险评估矩阵计算。"""
    # 1. 仅保留化学有害因素与生产性粉尘，严格排除物理因素；100% 保证年耗量 ≥100 t/a 的大宗工艺化学品进入评估矩阵前排
    low_temp_polymer = is_low_temp_solid_polymer_extrusion(graph)
    usage_by_norm = compute_hazard_annual_tons_map(graph)

    def _get_usage_entry(hz: EvaluatedHazardFactor) -> tuple[float | None, MaterialItem | None]:
        prof_h = lookup_physicochemical(hz.canonical_name, hz.cas) or lookup_physicochemical(hz.raw_name, hz.cas)
        for key_cand in (
            normalize_chem_name(hz.canonical_name),
            extract_core_chem_name(hz.canonical_name),
            normalize_chem_name(hz.raw_name),
            extract_core_chem_name(hz.raw_name),
            normalize_chem_name(prof_h.canonical_name) if prof_h else "",
        ):
            if key_cand and key_cand in usage_by_norm:
                entry = usage_by_norm[key_cand]
                return float(entry[0]), entry[1]  # type: ignore[return-value]
        return None, None

    chem_dust = [
        h for h in hazards
        if h.category != "物理因素" and not any(pf in h.canonical_name for pf in PHYSICAL_FACTORS_CANONICAL)
    ]
    focus_cd = [h for h in chem_dust if h.is_focus_hazard]
    bulk_cd = sorted(
        [h for h in chem_dust if (_get_usage_entry(h)[0] or -1.0) >= 100.0],
        key=lambda h: -(_get_usage_entry(h)[0] or 0.0),
    )

    if bulk_cd or focus_cd:
        target_hazards = list(bulk_cd)
        for h in focus_cd:
            if h not in target_hazards:
                target_hazards.append(h)
        if low_temp_polymer:
            # 低温固态塑料粒子热熔挤出：同步展示痕量残单的低风险半定量论证（R=2 低风险，不误判 R=4 高风险）
            for h in chem_dust:
                if h not in target_hazards and len(target_hazards) < 12:
                    target_hazards.append(h)
        target_hazards = target_hazards[: max(22, len(bulk_cd))]
    elif chem_dust:
        target_hazards = chem_dust[:20]
    else:
        target_hazards = _synthesize_material_fallback_hazards(graph)

    if not target_hazards:
        return []

    # 2. 计算项目最严格工时折减系数 RF
    max_h_shift = max((float(s.hours_per_shift) for s in graph.work_shifts), default=8.0)
    max_h_week = max((float(s.hours_per_week) for s in graph.work_shifts), default=40.0)
    rf, _ = compute_brief_scala_rf(max_h_shift, max_h_week)

    # 3. 识别项目主体工艺密闭与排风等级
    dom_enclosure, ei2_val, ei2_desc = _detect_dominant_enclosure(graph)
    use_f33_when_monitored = dom_enclosure in (
        EnclosureLevel.FULL_CLOSED_DCS,
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    )

    # 4. 建立类比检测汇总索引与物料索引
    mon_by_norm: dict[str, EvaluatedMonitoringSummary] = {}
    for ms in mon_summaries:
        if ms.category == "物理因素":
            continue
        base = _strip_dust_fraction_suffix(ms.factor_name)
        for k in (normalize_chem_name(ms.factor_name), normalize_chem_name(base), extract_core_chem_name(base)):
            if k:
                prev = mon_by_norm.get(k)
                if prev is None or (ms.max_occupancy_ratio or 0.0) > (prev.max_occupancy_ratio or 0.0):
                    mon_by_norm[k] = ms

    mat_by_norm: dict[str, MaterialItem] = {}
    for m in sorted(graph.materials, key=lambda x: _annual_usage_to_tons(x.annual_usage), reverse=True):
        for token in [m.name, *m.canonical_chemical_names]:
            nk = normalize_chem_name(token)
            ck = extract_core_chem_name(token)
            if nk and nk not in mat_by_norm:
                mat_by_norm[nk] = m
            if ck and ck not in mat_by_norm:
                mat_by_norm[ck] = m
            p = lookup_physicochemical(token, m.cas_numbers[0] if m.cas_numbers else None)
            if p is not None:
                pk = normalize_chem_name(p.canonical_name)
                if pk not in mat_by_norm:
                    mat_by_norm[pk] = m

    rows: list[ChemicalRiskRow] = []
    eff_tons_by_factor: dict[str, float] = {}

    for hz in target_hazards:
        hr_level, hr_basis = _score_hr(hz)
        prof = lookup_physicochemical(hz.canonical_name, hz.cas) or lookup_physicochemical(hz.raw_name, hz.cas)

        eff_tons_val, usage_mat = _get_usage_entry(hz)
        # 匹配物料
        mat = (
            usage_mat
            or mat_by_norm.get(normalize_chem_name(hz.canonical_name))
            or mat_by_norm.get(extract_core_chem_name(hz.canonical_name))
            or mat_by_norm.get(normalize_chem_name(hz.raw_name))
            or (mat_by_norm.get(normalize_chem_name(prof.canonical_name)) if prof else None)
        )
        if eff_tons_val is None and mat is not None:
            raw_t = _annual_usage_to_tons(mat.annual_usage)
            if raw_t >= 0:
                eff_tons_val = raw_t
        if "甲醛" in hz.canonical_name and mat is not None and "多聚甲醛" in mat.name and eff_tons_val is not None:
            # 固态多聚甲醛仅受热解聚释放极微量游离甲醛（按≤5%有效挥发折算）
            eff_tons_val = eff_tons_val * 0.05
        if eff_tons_val is not None:
            eff_tons_by_factor[hz.canonical_name] = eff_tons_val

        # 匹配类比检测汇总
        ms = (
            mon_by_norm.get(normalize_chem_name(hz.canonical_name))
            or mon_by_norm.get(extract_core_chem_name(hz.canonical_name))
            or mon_by_norm.get(normalize_chem_name(hz.raw_name))
            or (mon_by_norm.get(normalize_chem_name(prof.canonical_name)) if prof else None)
        )

        # 判断是否具备有效类比占标率与中国 OEL
        raw_ratio: float | None = None
        is_lod_mon = False
        if ms is not None:
            if ms.max_occupancy_ratio is not None:
                raw_ratio = float(ms.max_occupancy_ratio)
            elif ms.max_numeric is not None and hz.primary_limit_num is not None and hz.primary_limit_num > 0:
                raw_ratio = float(ms.max_numeric) / float(hz.primary_limit_num)
            elif "低于检出限" in ms.verdict and hz.primary_limit_num is not None and hz.primary_limit_num > 0:
                raw_ratio = 0.05
                is_lod_mon = True

        is_low_temp_trace = low_temp_polymer and hz.category == "化学有害因素" and ms is None
        max_proc_temp = _extract_max_process_temp_for_hazard(graph, hz, mat)
        ei1_val, ei1_desc = _score_ei1_volatility_or_dust(
            hz, prof, mat, is_low_temp_trace_monomer=is_low_temp_trace, max_process_temp_c=max_proc_temp,
        )
        # 封闭管道输运的燃料/公辅气体（如管道天然气/甲烷）按 EI2=1 全密闭管道计，避免被人工投料工段拉高
        row_ei2_val, row_ei2_desc = ei2_val, ei2_desc
        util_gas_blob = " ".join(f"{u.system_type} {u.description}" for u in graph.utilities)
        if any(g in hz.canonical_name for g in ("甲烷", "天然气", "液化石油气")) and any(
            pk in util_gas_blob for pk in ("管道", "密闭", "阀组")
        ):
            row_ei2_val, row_ei2_desc = 1, "全密闭管道输送及自动化监控"
        ei3_val, ei3_desc = _score_ei3_weekly_usage(
            mat, effective_tons_yr=eff_tons_val, is_low_temp_trace_monomer=is_low_temp_trace
        )
        ei4_val, ei4_desc = _score_ei4_exposure_duration(graph, hz, max_h_shift)
        if is_low_temp_trace and ei4_val > 2:
            ei4_val = 2
            ei4_desc = "低温挤出局部集气罩下间歇巡检(≤2h)"

        if raw_ratio is not None and hz.primary_limit_num is not None:
            ratio_adj = round(raw_ratio / rf, 3)
            er_ratio = _ratio_to_er_level(ratio_adj)
            lod_prefix = "低于检出限按<0.10计，" if is_lod_mon else ""
            rf_part = f"经RF={rf:.2f}折减后 " if rf < 1.0 else ""

            if use_f33_when_monitored:
                method_used = "综合指数法(F.3.3)"
                geom_5 = (er_ratio * ei1_val * row_ei2_val * ei3_val * ei4_val) ** 0.2
                er_geom = _round_half_up_int(geom_5)
                # 若实测修正占标率已超标(>=1.0)，保守就高不掩盖超标风险
                er_level = max(er_geom, er_ratio) if ratio_adj >= 1.0 else er_geom
                er_basis = (
                    f"{lod_prefix}{rf_part}E/OEL_adj={ratio_adj:.3f}(EI_ratio={er_ratio})；"
                    f"EI1={ei1_val}({ei1_desc})、EI2={row_ei2_val}({row_ei2_desc})、"
                    f"EI3={ei3_val}({ei3_desc})、EI4={ei4_val}({ei4_desc}) → 综合ER={er_level}"
                )
            else:
                method_used = "接触比值法(F.3.1)"
                er_level = er_ratio
                er_basis = (
                    f"{lod_prefix}类比实测占标率={raw_ratio:.3f}，{rf_part}"
                    f"E/OEL_adj={ratio_adj:.3f} → ER={er_level}"
                )
        else:
            # 无类比实测数据或无中国 OEL -> 自动路由至接触指数法(F.3.2)，区分“已有中国OEL但无实测”与“国内暂无限值”
            method_used = "接触指数法(F.3.2)"
            geom_4 = (ei1_val * row_ei2_val * ei3_val * ei4_val) ** 0.25
            er_level = _round_half_up_int(geom_4)
            f32_prefix = (
                "项目暂无类比空气实测浓度，采用接触指数法(F.3.2)："
                if hz.primary_limit_num is not None
                else "国内 GBZ 2.1 暂无限值且项目暂无类比空气实测浓度，采用接触指数法(F.3.2)："
            )
            er_basis = (
                f"{f32_prefix}"
                f"EI1={ei1_val}({ei1_desc})、EI2={row_ei2_val}({row_ei2_desc})、"
                f"EI3={ei3_val}({ei3_desc})、EI4={ei4_val}({ei4_desc}) → "
                f"几何均值({ei1_val}×{row_ei2_val}×{ei3_val}×{ei4_val})^(1/4)={geom_4:.2f} → ER={er_level}"
            )

        risk_index = _round_half_up_int(math.sqrt(hr_level * er_level))
        risk_label = _RISK_LABELS[risk_index]
        coshh_band = _determine_coshh_band(risk_index, hr_level)
        verdict_note = _build_verdict_note(risk_index, hr_level, method_used, rf)

        rows.append(
            ChemicalRiskRow(
                seq_no=0,
                factor_name=hz.canonical_name,
                category=hz.category,
                method_used=method_used,
                hr_level=hr_level,
                hr_basis=hr_basis,
                er_level=er_level,
                er_basis=er_basis,
                risk_index=risk_index,
                risk_label=risk_label,
                coshh_control_band=coshh_band,
                verdict_note=verdict_note,
            )
        )

    rows.sort(
        key=lambda r: (
            -r.risk_index,
            -(1 if eff_tons_by_factor.get(r.factor_name, -1.0) >= 100.0 else 0),
            -r.hr_level,
            -r.er_level,
            -(eff_tons_by_factor.get(r.factor_name, 0.0) if eff_tons_by_factor.get(r.factor_name, -1.0) > 0 else 0.0),
            r.factor_name,
        )
    )
    for i, r in enumerate(rows, start=1):
        r.seq_no = i
    return rows
