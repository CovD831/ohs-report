"""M3 职业病危害预评价确定性专业计算算子与法定检查表引擎 (V2.1 — 100% 零幻觉数学与法规推理内核)。

职责：
1. 危害因素识别与主次分层去噪（区分岗位直接接触/类比实测/高毒致癌/大宗挥发原料等“重点评价因素 is_focus_hazard”与次要痕量辅料，避免百行无效长表）。
2. 逐物质解构 MAC / PC-TWA / PC-STEL / 超限倍数及法定职业病名称（对齐 GBZ 2.1—2019 与国卫职健发〔2024〕39号）。
3. 类比实测记录逐条对照限值定量合规核算（同时输出点位级实测明细与按物质合格率汇总）。
4. 关键控制点（CCP）确定性筛选规则与车间卫生特征分级（GBZ 1—2010 1~4级）确定性推导。
5. 9 大类法定标准符合性检查表（`序号|卫生要求/检查内容|检查依据|检查情况|评价`）确定性构建引擎。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ehs_eval.domain import CanonicalProjectGraph, MonitoringRecord, PhysicalState
from ehs_eval.knowledge import (
    ChemicalSafetyProfile,
    OELRecord,
    StandardsRepository,
    SurveillanceRuleItem,
    extract_core_chem_name,
    normalize_chem_name,
)
from ehs_eval.plugins.ohs_pre_eval.hazard_inference import (
    KB_OEL_LOOKUP_ALIAS,
    KNOWN_NON_OEL_OCCUPATIONAL_HAZARDS,
    RADAR_GROUP_BYPRODUCT,
    RADAR_GROUP_MAINT_WELD,
    RADAR_GROUP_MIXTURE,
    RADAR_GROUP_POLYMER,
    RADAR_GROUP_QC_LAB,
    RADAR_GROUP_UTILITY,
    InferredHazardRadarItem,
    extract_material_hazard_candidates,
    infer_hidden_hazard_radar,
    is_known_occupational_hazard,
    resolve_chemical_alias,
)

NON_HAZARD_EXCLUSIONS = frozenset({"照度", "游离二氧化硅", "微气候", "微小气候", "温度", "相对湿度", "风速", "反应缩合水", "缩合水", "工艺水", "蒸汽冷凝水", "纯水", "去离子水", "软化水", "循环水"})
PHYSICAL_FACTORS_CANONICAL = ("噪声", "高温", "工频电场", "电焊弧光", "紫外辐射", "手传振动")


@dataclass
class EvaluatedHazardFactor:
    raw_name: str
    canonical_name: str
    category: str  # 粉尘 / 化学有害因素 / 物理因素
    cas: str | None = None
    is_highly_toxic: bool = False
    is_hazchem: bool = False
    iarc_group: str | None = None
    is_focus_hazard: bool = True
    mac_str: str = "—"
    pctwa_str: str = "—"
    pcstel_str: str = "—"
    excursion_or_note: str = "—"
    oel_summary: str = "现行 GBZ 2.1/2.2 未规定限值"
    primary_limit_num: float | None = None
    primary_limit_unit: str = "mg/m³"
    health_effect_summary: str = "刺激或慢性靶器官损害（详见 SDS 及临床监护要求）"
    occupational_disease_name: str = "职业性化学物中毒或靶器官损害"
    exposure_route: str = "呼吸道、皮肤接触"
    derived_sources: list[str] = field(default_factory=list)


@dataclass
class EvaluatedMonitoringSummary:
    factor_name: str
    category: str
    sample_points: int
    min_max_display: str
    max_numeric: float | None
    oel_display: str
    max_occupancy_ratio: float | None
    exceed_count: int
    pass_rate_pct: float
    verdict: str  # 符合 / 超标 / 低于检出限(符合) / 参考符合


@dataclass
class CriticalControlPointItem:
    seq_no: int
    unit_and_posts: str
    enclosure_and_mode: str
    factor_name: str
    trigger_reason: str
    engineering_and_mgmt_controls: str


_PPE_TOKENS = ("口罩", "耳塞", "耳罩", "手套", "护目镜", "防护服", "防毒面具", "安全鞋", "呼吸器")
_HEADER_NOISE_TOKENS = frozenset(
    {
        "职业病危害因素",
        "危害因素",
        "检测项目",
        "采样点",
        "作业岗位",
        "危害因素名称",
        "检测点",
        "工作场所",
        "职业病危害因素名称",
        "主要职业病危害因素",
        "其他职业病危害因素",
        "检测指标",
        "监测项目",
    }
)
_EQUIP_NOISE_TOKENS = ("除尘器", "集尘罩", "吸尘器", "振动筛", "排风机", "净化塔", "过滤器")
_DUST_FRACTION_SUFFIX_RE = re.compile(r"（(?:总尘|呼尘|总粉尘|呼吸性粉尘)）$")
_GBZ_TABLE_FOOTNOTE_SUFFIX_RE = re.compile(
    r"(粉尘|烟尘|纤维|棉尘|木粉尘|茶尘|烟草尘|麻尘|石棉|水泥粉尘|煤尘|矽尘)[a-f](?=[（(]|$)"
)
_GBZ_FOOTNOTE_CANDIDATE_STEM_RE = re.compile(
    r"(粉尘|烟尘|纤维|棉尘|木粉尘|茶尘|烟草尘|麻尘|石棉|水泥粉尘|煤尘|矽尘)$"
)


def strip_gbz_footnote_suffix(name: str) -> str:
    """通用剥离 GBZ 2.1 词条尾部的表注小写角标字母（如粉尘词条后附 a~d -> 标准词干），绝不误伤 '双酚A'/'维生素A' 等大写化学名。"""
    if not name:
        return ""
    return _GBZ_TABLE_FOOTNOTE_SUFFIX_RE.sub(r"\1", name).strip()


def _filter_nickel_oels(query_name: str, oels: list[OELRecord]) -> list[OELRecord]:
    """区分金属镍/难溶性镍化合物（PC-TWA 1 mg/m³）与可溶性镍化合物（PC-TWA 0.5 mg/m³）。"""
    if not oels or "镍" not in query_name or "羰基镍" in query_name:
        return oels
    if "可溶" in query_name and "难溶" not in query_name:
        sol = [o for o in oels if o.value_num == 0.5]
        return sol or oels
    insol = [o for o in oels if o.value_num == 1.0]
    return insol or oels


def _lookup_oel_with_footnote_fallback(
    kb: StandardsRepository,
    query_name: str,
    *,
    cas: str | None = None,
    free_sio2_pct: float | None = None,
) -> list[OELRecord]:
    """查询 OEL 并在剥离角标后未直接命中时自动回退尝试表注角标（a~d）及权威同义词映射（如铬、镍、钴、对苯二酚）。"""
    oels = kb.lookup_oel(query_name, cas=cas, free_sio2_pct=free_sio2_pct)
    if oels:
        return _filter_nickel_oels(query_name, oels)
    clean_q = strip_gbz_footnote_suffix(_strip_dust_fraction_suffix(query_name))
    if clean_q and _GBZ_FOOTNOTE_CANDIDATE_STEM_RE.search(clean_q):
        for fn_ch in ("a", "b", "c", "d"):
            oels = kb.lookup_oel(f"{clean_q}{fn_ch}", cas=cas, free_sio2_pct=free_sio2_pct)
            if oels:
                return oels
    for cand in dict.fromkeys([query_name.strip(), clean_q, resolve_chemical_alias(clean_q)]):
        if not cand:
            continue
        alias_target = KB_OEL_LOOKUP_ALIAS.get(cand)
        if alias_target:
            oels = kb.lookup_oel(alias_target, free_sio2_pct=free_sio2_pct)
            if oels:
                return _filter_nickel_oels(query_name, oels)
        if cand != query_name.strip():
            oels = kb.lookup_oel(cand, free_sio2_pct=free_sio2_pct)
            if oels:
                return _filter_nickel_oels(query_name, oels)
    if clean_q and clean_q.startswith("其他粉尘") and clean_q != "其他粉尘":
        oels = kb.lookup_oel("其他粉尘", free_sio2_pct=free_sio2_pct)
        if oels:
            return oels
    return []


def format_pe_display(note: str) -> str:
    """将旧版“超限倍数”表述统一转换为 GBZ 2.1—2019 现行规范术语“峰接触浓度（PE）”。"""
    if not note or "超限倍数" not in note:
        return note
    converted = re.sub(
        r"超限倍数\s*(\d+(?:\.\d+)?)",
        r"峰接触浓度（PE=\1×PC-TWA）",
        note,
    )
    return converted.replace("超限倍数", "峰接触浓度（PE）")


def _extract_location_short(graph: CanonicalProjectGraph) -> str:
    loc = graph.enterprise.plant_location.format_display("").strip()
    if not loc or loc in ("（企业待补充）", "—"):
        return "项目所在地"
    s = re.sub(r"^(?:中国)?(?:[\u4e00-\u9fa5]{2,3}省|[\u4e00-\u9fa5]{2,5}自治区)", "", loc).strip()
    if not s:
        s = loc
    # 优先完整提取“市/县/区 + 开发区/工业园”或首部完整开发区名称（防止截断首字）
    m_park = re.match(
        r"^([\u4e00-\u9fa5]{2,14}?(?:经济技术开发区|高新技术产业开发区|高新区|经济开发区|开发区|工业园区|产业园))",
        s,
    )
    if m_park:
        return m_park.group(1)
    m_city = re.match(
        r"^([\u4e00-\u9fa5]{2,5}?(?:市|州|盟)(?:[\u4e00-\u9fa5]{2,5}?(?:市|区|县|旗))?)",
        s,
    )
    if m_city:
        return m_city.group(1)
    return s[:14].rstrip("路号镇街道")


def _annual_usage_to_tons(tv) -> float:
    """将不同计量单位（kg/a、t/a、万t/a 等）的年用量统一折算为吨/年用于排序。"""
    if not tv.is_present or tv.value is None:
        return -1.0
    val = float(tv.value)
    u = (tv.unit or "").lower().replace(" ", "")
    if any(k in u for k in ("万吨", "万t")):
        return val * 10000.0
    if any(k in u for k in ("kg", "千克", "公斤")):
        return val / 1000.0
    if any(k in u for k in ("ml", "毫升")):
        return val / 1_000_000.0
    if ("g/a" in u or "克" in u) and "kg" not in u and "千克" not in u:
        return val / 1_000_000.0
    if ("l/a" in u or "升" in u) and "ml" not in u and "毫升" not in u:
        return val / 1000.0
    return val


def is_low_temp_solid_polymer_extrusion(graph: CanonicalProjectGraph) -> bool:
    """通用热力学判据：固态高分子塑料粒子（无游离液态单体）且热熔加工温度 ≤230℃（远低于 290~450℃ 热裂解温度）。"""
    if not graph.materials:
        return False
    # 若存在任何液态/气态/浆料原辅材料（如溶剂、液态单体、酸碱、异氰酸酯熔体），不适用纯固态塑料粒子低温挤出判据
    if any(
        m.physical_state in (PhysicalState.LIQUID, PhysicalState.GAS, PhysicalState.PASTE_SLURRY)
        for m in graph.materials
    ):
        return False
    mat_blob = " ".join(f"{m.name} {m.composition_pct or ''}" for m in graph.materials)
    if not re.search(
        r"塑料|粒子|母粒|聚乙烯|聚丙烯|聚苯乙烯|聚碳酸酯|\b(?:PP|PE|PS|ABS|PC|PA|PET|POM|PMMA)\b",
        mat_blob,
        re.IGNORECASE,
    ):
        return False
    eq_proc_blob = " ".join(
        [f"{e.name} {e.specification or ''} {e.operating_temp_c or ''}" for e in graph.equipment]
        + [
            f"{ln.name} {ln.process_overview} "
            + " ".join(f"{st.name} {st.description} {st.operating_conditions or ''}" for st in ln.steps)
            for ln in graph.process_lines
        ]
    )
    if any(k in eq_proc_blob for k in ("反应釜", "聚合釜", "合成塔", "酯化", "缩聚", "酸解", "水洗塔", "碱洗塔")):
        return False
    if not any(k in eq_proc_blob for k in ("挤出", "注塑", "吹膜", "压延", "吸塑", "载带", "热成型")):
        return False
    temps = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*(?:℃|°C)", eq_proc_blob)]
    if temps and max(temps) > 230.0:
        return False
    return True


def _strip_supply_prefix(name: str) -> str:
    s = re.sub(r"\s+", "", name or "")
    s = re.sub(r"^\d+(?:\.\d+)?%", "", s)
    s = re.sub(r"^(?:外购|自产|副产|回收|工业级|工业|无水|液态|液体|固态|固体|片状|颗粒)", "", s)
    s = re.sub(r"（现场暂存）|\(现场暂存\)", "", s)
    return s.strip()


def _extract_component_max_fraction(comp_text: str | None, target_hazard: str) -> float:
    """若组分字段标明了某杂质/残单百分比上限（如“异丁烯甲酯0.1-1%”），提取上限比例用于精确折算有效年耗量。"""
    if not comp_text:
        return 1.0
    alias_tokens = [target_hazard, extract_core_chem_name(target_hazard)]
    if "甲基丙烯酸甲酯" in target_hazard:
        alias_tokens.extend(["异丁烯甲酯", "异丁烯酸甲酯", "MMA"])
    elif "氟化氢" in target_hazard:
        alias_tokens.extend(["氢氟酸", "HF"])
    elif "氯化氢" in target_hazard:
        alias_tokens.extend(["氯化氢", "盐酸", "HCl"])
    elif "钴" in target_hazard:
        alias_tokens.extend(["2-乙基己酸钴", "异辛酸钴", "环烷酸钴"])
    for tok in alias_tokens:
        if not tok:
            continue
        m = re.search(
            rf"{re.escape(tok)}[^%;；,，\d]{{0,8}}(?:(\d+(?:\.\d+)?)\s*(?:（含）|（不含）)?\s*[~～\-—至]\s*)?(\d+(?:\.\d+)?)\s*%",
            comp_text,
            re.IGNORECASE,
        )
        if m:
            hi = float(m.group(2))
            if 0.0 < hi <= 100.0:
                return hi / 100.0
    return 1.0


def compute_hazard_annual_tons_map(
    graph: CanonicalProjectGraph,
    kb: StandardsRepository | None = None,
) -> dict[str, tuple[float, object, bool]]:
    """构建危害因素规范名 -> `(有效年耗量 t/a, 代表性 MaterialItem, 是否涉及储罐/槽车大宗储运)` 双向归并索引。"""
    result: dict[str, tuple[float, object, bool]] = {}
    seen_dup_rows: set[tuple[str, float]] = set()

    bldg_eq_blob = " ".join(
        [b.name for b in graph.buildings] + [e.name for e in graph.equipment]
    )
    plant_has_any_tank = any(k in bldg_eq_blob for k in ("储罐", "贮罐", "罐区", "酸罐", "槽车"))

    for mat in sorted(graph.materials, key=lambda m: _annual_usage_to_tons(m.annual_usage), reverse=True):
        tons_raw = _annual_usage_to_tons(mat.annual_usage)
        if tons_raw < 0:
            continue
        # 剔除同一物料同名同用量的完全重复台账行，保留外购+自产等不同来源的真实多股物料累加
        row_sig = (normalize_chem_name(mat.name), round(tons_raw, 3))
        is_exact_dup = row_sig in seen_dup_rows
        seen_dup_rows.add(row_sig)

        pkg_loc = f"{mat.packaging_and_transport or ''} {mat.storage_location or ''}"
        mat_has_tank = any(k in pkg_loc for k in ("储罐", "贮罐", "罐区", "槽车", "鹤管")) or (
            plant_has_any_tank
            and tons_raw >= 50.0
            and mat.physical_state in (PhysicalState.LIQUID, PhysicalState.GAS)
            and not any(k in pkg_loc for k in ("塑料桶", "铁桶", "纸桶", "袋"))
        )

        # 收集该物料对应的所有规范危害名与有效占比
        matched_targets: dict[str, float] = {}
        for raw_nm in [mat.name, _strip_supply_prefix(mat.name), *mat.canonical_chemical_names]:
            if not raw_nm:
                continue
            aliased = resolve_chemical_alias(raw_nm)
            canon = canonicalize_factor_token(aliased) or aliased
            if canon:
                matched_targets[canon] = max(matched_targets.get(canon, 0.0), 1.0)
                if "氯化氢" in canon or "盐酸" in canon:
                    matched_targets["氯化氢及盐酸"] = 1.0
                    matched_targets["氯化氢"] = 1.0
                elif "氟化氢" in canon or "氢氟酸" in canon:
                    matched_targets["氟化氢"] = 1.0
                elif "硫酸" in canon:
                    matched_targets["硫酸及三氧化硫"] = 1.0

        if kb is not None:
            for hz_nm, _, _ in extract_material_hazard_candidates(mat, kb):
                canon_h = canonicalize_factor_token(hz_nm) or hz_nm
                frac = _extract_component_max_fraction(mat.composition_pct, canon_h)
                matched_targets[canon_h] = max(matched_targets.get(canon_h, 0.0), frac)
                if "氯化氢" in canon_h:
                    matched_targets["氯化氢"] = max(matched_targets.get("氯化氢", 0.0), frac)
        else:
            comp = mat.composition_pct or ""
            for kw, canon_h in (
                ("异丁烯甲酯", "甲基丙烯酸甲酯"),
                ("甲基丙烯酸甲酯", "甲基丙烯酸甲酯"),
                ("二苯基甲烷二异氰酸酯", "二苯基甲烷二异氰酸酯"),
                ("N-甲基吡咯烷酮", "N-甲基吡咯烷酮"),
                ("氟化氢", "氟化氢"),
                ("氯化氢", "氯化氢及盐酸"),
                ("苯乙烯", "苯乙烯"),
                ("2-乙基己酸钴", "钴及其化合物（按Co计）"),
                ("异辛酸钴", "钴及其化合物（按Co计）"),
                ("三氧化二锑", "锑及其化合物（按Sb 计）"),
            ):
                if kw in f"{mat.name} {comp}":
                    frac = _extract_component_max_fraction(comp, canon_h)
                    matched_targets[canon_h] = max(matched_targets.get(canon_h, 0.0), frac)

        # 甲氧基硅烷偶联剂水解产生痕量甲醇：有效生成量不高于硅烷用量的 35%
        sil_blob = f"{mat.name} {mat.composition_pct or ''}"
        if "甲氧基硅烷" in sil_blob or ("硅烷偶联剂" in sil_blob and "甲氧基" in sil_blob):
            matched_targets["甲醇"] = min(matched_targets.get("甲醇", 0.35), 0.35)

        for target_nm, frac in matched_targets.items():
            eff_t = tons_raw * frac
            for k in dict.fromkeys([normalize_chem_name(target_nm), extract_core_chem_name(target_nm)]):
                if not k:
                    continue
                prev = result.get(k)
                if prev is None:
                    result[k] = (eff_t, mat, mat_has_tank)
                elif not is_exact_dup:
                    best_m = prev[1] if _annual_usage_to_tons(prev[1].annual_usage) >= tons_raw else mat
                    result[k] = (prev[0] + eff_t, best_m, prev[2] or mat_has_tank)
                else:
                    result[k] = (max(prev[0], eff_t), prev[1], prev[2] or mat_has_tank)

    return result
def _strip_dust_fraction_suffix(name: str) -> str:
    return _DUST_FRACTION_SUFFIX_RE.sub("", name).strip()


def canonicalize_factor_token(raw: str) -> str | None:
    s = raw.strip()
    if not s:
        return None
    # 折叠中文汉字间因 PDF 换行产生的多余空格及括号内空白
    s = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", s)
    s = re.sub(r"\s*([（(])\s*", "（", s)
    s = re.sub(r"\s*([）)])\s*", "）", s)
    s = strip_gbz_footnote_suffix(s)
    if not s or len(s) > 32:
        return None
    s = re.sub(r"^(?:其他职业病危害因素|主要职业病危害因素)[：:\s]*", "", s).strip()
    s = re.sub(r"^\d+[.、]\s*", "", s).strip()
    if not s or s in NON_HAZARD_EXCLUSIONS or s in _HEADER_NOISE_TOKENS:
        return None
    # 拦截数字碎片、日期时间戳、IUPAC 断裂前后缀、设备设施名词或劳保用品混入词
    if (
        re.fullmatch(r"[\d.,/:\s+-]+", s)
        or re.match(r"^\d{4}[-/.年]\d{1,2}", s)
        or s.startswith("-")
        or re.search(r"-\d+$", s)
    ):
        return None
    if any(pw in s for pw in _PPE_TOKENS) or any(eq in s for eq in _EQUIP_NOISE_TOKENS):
        return None
    if s in ("粉尘-总尘", "粉尘-呼尘", "粉尘"):
        return "其他粉尘"
    if "电焊弧光" in s:
        return "电焊弧光"
    if "紫外" in s:
        return "紫外辐射"
    if "氟及其化合物" in s:
        return "氟及其化合物（不含氟化氢）"
    if s in ("盐酸", "氯化氢", "外购盐酸", "自产盐酸", "副产盐酸"):
        return "氯化氢及盐酸"
    if s in ("氢氟酸", "无水氟化氢"):
        return "氟化氢"
    if s == "硫酸":
        return "硫酸及三氧化硫"
    if s in ("顺酐", "顺丁烯二酸酐"):
        return "马来酸酐"
    if s == "苯酐":
        return "邻苯二甲酸酐"
    if s in ("异辛酸钴", "2-乙基己酸钴", "环烷酸钴", "辛酸钴", "萘酸钴", "钴及其化合物"):
        return "钴及其化合物（按Co计）"
    if s in ("对苯二酚", "氢醌（对苯二酚）", "对苯二酚（氢醌）", "1,4-苯二酚", "三甲基氢醌", "甲基氢醌"):
        return "氢醌"
    if s in ("六价铬",):
        return "六价铬化合物"
    if s in ("金属镍", "镍", "金属镍与难溶性镍化合物", "难溶性镍化合物", "镍及其无机化合物", "镍及其无机化合物(按Ni计)"):
        return "镍及其无机化合物（按Ni计）"
    base_s = _strip_dust_fraction_suffix(s)
    if base_s in ("沉淀二氧化硅", "沉淀SiO2（白炭黑）", "沉淀SiO2", "白炭黑", "白炭黑粉尘", "气相二氧化硅", "无定形二氧化硅"):
        return "二氧化硅(非晶态)/白炭黑"
    if base_s in ("聚丙二醇",):
        return "聚醚多元醇"
    return s


def clean_post_hazards(
    raw_hazards: list[str],
    kb: StandardsRepository,
    *,
    excluded_hazards: list[str] | None = None,
) -> list[str]:
    """清洗岗位接触因素列表：剥离混入表列的普通非危害原辅材料、断裂残片及闸口②已排除项。"""
    excluded_norm = {normalize_chem_name(x) for x in (excluded_hazards or []) if x and x.strip()}
    cleaned: list[str] = []
    for raw in raw_hazards:
        canon = canonicalize_factor_token(raw)
        if not canon:
            continue
        base_q = _strip_dust_fraction_suffix(canon)
        if (
            normalize_chem_name(canon) in excluded_norm
            or normalize_chem_name(base_q) in excluded_norm
            or normalize_chem_name(raw) in excluded_norm
        ):
            continue
        if (
            kb.is_recognized_hazard_factor(base_q)
            or is_known_occupational_hazard(base_q, kb)
            or bool(_lookup_oel_with_footnote_fallback(kb, base_q))
        ):
            if base_q not in cleaned:
                cleaned.append(base_q)
    return cleaned


_RADAR_GROUP_NATURAL_SOURCE: dict[str, str] = {
    RADAR_GROUP_MIXTURE: "原辅料组分解析",
    RADAR_GROUP_POLYMER: "高分子热熔加工源项辨识",
    RADAR_GROUP_BYPRODUCT: "工艺副产物及公辅介质辨识",
    RADAR_GROUP_UTILITY: "工艺副产物及公辅介质辨识",
    RADAR_GROUP_MAINT_WELD: "检维修作业源项辨识",
    RADAR_GROUP_QC_LAB: "质检化验试剂辨识",
}


def _apply_authoritative_toxicology_overrides(
    canon_disp: str,
    cat: str,
    cas_val: str | None,
    iarc_val: str | None,
    route_str: str,
    eff_str: str,
    disease_nm: str,
) -> tuple[str | None, str | None, str, str, str]:
    """对易错核心毒物执行权威毒理、CAS、侵入途径与国卫职健发〔2024〕39号法定职业病纠偏。"""
    fn = canon_disp.strip()

    # 1. CAS 与致癌分类精确纠偏
    if "白炭黑" in fn or "非晶态" in fn:
        cas_val = "112926-00-8"
        disease_nm = "其他尘肺或慢性呼吸系统损害"
    elif "氮氧化物" in fn:
        cas_val = "10102-44-0（按NO2计）"
    elif "三氧化铬" in fn or "六价铬" in fn or "铬酸盐" in fn:
        cas_val = cas_val or "1333-82-0"
        iarc_val = "1"
        disease_nm = "职业性铬鼻病、六价铬化合物所致肺癌、职业性接触性皮炎"
    elif "镍及其无机化合物" in fn or fn in ("金属镍", "镍"):
        cas_val = cas_val or "7440-02-0"
        iarc_val = "1"
        disease_nm = "职业性接触性皮炎、职业性哮喘、镍化合物所致肺癌"
    elif "钴及其化合物" in fn:
        cas_val = cas_val or "7440-48-4"
        iarc_val = iarc_val or "2B"
        route_str = "呼吸道吸入、皮肤接触"
        eff_str = "具有显著呼吸道及皮肤致敏性，吸入粉尘或烟雾可诱发职业性哮喘、变应性鼻炎及间质性肺病"
        disease_nm = "职业性哮喘、职业性变应性接触性皮炎、硬金属肺病"

    # 2. 氢氟酸/氟化氢/六氟磷酸锂/无机氟化物红线（严禁写接触性皮炎！）
    if any(k in fn for k in ("氟化氢", "氢氟酸", "六氟磷酸锂", "五氟化磷")):
        route_str = "呼吸道吸入、皮肤及眼黏膜接触"
        eff_str = "高毒强腐蚀介质，氟离子穿透深部组织结合钙镁致剧痛性液化坏死、低钙血症、中毒性肺水肿及骨骼氟蓄积"
        disease_nm = (
            "职业性化学性皮肤灼伤、职业性化学性眼灼伤、"
            "职业性急性氟及其无机化合物中毒、职业性氟及其无机化合物中毒（工业性氟病）"
        )
    elif ("氟及其化合物" in fn or "氟化锂" in fn) and "有机氟" not in fn:
        route_str = "呼吸道吸入、皮肤及眼接触"
        disease_nm = "职业性氟及其无机化合物中毒（工业性氟病）、职业性急性氟及其无机化合物中毒、职业性化学性眼灼伤"

    # 3. 二异氰酸酯（MDI/TDI/HDI）与酸酐（顺酐/马来酸酐/邻苯二甲酸酐/偏苯三酸酐）必列职业性哮喘
    elif "二异氰酸酯" in fn or "异氰酸酯" in fn:
        route_str = "呼吸道吸入、皮肤及眼黏膜接触"
        eff_str = "强呼吸道及皮肤致敏物，强烈刺激眼和呼吸道黏膜，反复或低浓度吸入极易诱发职业性哮喘与变应性皮炎"
        disease_nm = "职业性哮喘、职业性变应性接触性皮炎"
    elif any(k in fn for k in ("马来酸酐", "顺丁烯二酸酐", "邻苯二甲酸酐", "偏苯三酸酐", "四氢邻苯二甲酸酐", "六氢邻苯二甲酸酐", "酸酐")):
        route_str = "呼吸道吸入（粉尘/热态升华蒸气）、皮肤及眼黏膜接触"
        eff_str = "典型酸酐类强呼吸及皮肤致敏物，对眼、上呼吸道黏膜及皮肤具刺激与致敏作用，易诱发职业性哮喘"
        disease_nm = "职业性哮喘、职业性变应性接触性皮炎、职业性化学性眼灼伤"

    # 4. 甲醇与甲基丙烯酸甲酯(MMA)精准纠偏
    elif fn == "甲醇":
        route_str = "呼吸道吸入、皮肤吸收"
        eff_str = "中枢神经系统麻醉及特异性视神经、视网膜损害，严重中毒致代谢性酸中毒与视力障碍甚至失明"
        disease_nm = "职业性急性甲醇中毒（视神经及视网膜病变）"
    elif "甲基丙烯酸甲酯" in fn:
        route_str = "呼吸道吸入、皮肤接触"
        eff_str = "皮肤及呼吸道致敏物，对眼和上呼吸道黏膜具刺激性，反复接触可致变应性接触性皮炎或职业性哮喘"
        disease_nm = "职业性接触性皮炎、职业性哮喘"

    # 5. 无机强酸及水解释酸卤化物补齐职业性牙酸蚀病
    elif any(k in fn for k in ("硫酸", "氯化氢", "盐酸", "硝酸", "三氯氧磷", "五氯化磷", "氯化亚砜", "氯硅烷")):
        route_str = "呼吸道吸入（酸雾/蒸气）、皮肤及眼黏膜接触"
        extra_nox = "、氮氧化合物中毒" if "硝酸" in fn else ""
        disease_nm = f"职业性牙酸蚀病、职业性化学性皮肤灼伤、职业性化学性眼灼伤、职业性急性化学物中毒性呼吸系统疾病{extra_nox}"

    # 6. 苯胺 / N,N-二甲基苯胺 / 硝基苯补齐高铁血红蛋白血症
    elif any(k in fn for k in ("苯胺", "硝基苯")) and "二苯胺" not in fn:
        route_str = "皮肤吸收、呼吸道吸入"
        eff_str = "极易经完整皮肤吸收，氧化血红蛋白引发急性高铁血红蛋白血症、溶血性贫血及中毒性肝肾损害"
        bladder_tag = "、苯胺所致膀胱癌" if fn == "苯胺" else ""
        disease_nm = f"职业性急性苯的氨基、硝基化合物中毒（高铁血红蛋白血症）、职业性慢性中毒性肝病{bladder_tag}"

    # 7. 氢醌（对苯二酚）与苯乙烯（IARC 2A 致癌分类）
    elif "氢醌" in fn or "对苯二酚" in fn:
        cas_val = cas_val or "123-31-9"
        route_str = "呼吸道吸入、皮肤及眼接触"
        eff_str = "刺激眼角膜与皮肤黏膜，长期接触可致角膜染色混浊、职业性皮肤白斑及血液系统影响"
        disease_nm = "职业性接触性皮炎、职业性白斑、职业性化学性眼灼伤"
    elif "苯乙烯" in fn and "聚苯乙烯" not in fn:
        cas_val = cas_val or "100-42-5"
        iarc_val = "2A"

    return cas_val, iarc_val, route_str, eff_str, disease_nm


def identify_and_profile_hazards(
    graph: CanonicalProjectGraph, kb: StandardsRepository
) -> list[EvaluatedHazardFactor]:
    """融合岗位声明、类比实测与核心高用量/挥发性原辅料，生成去重且带主次分层的项目危害因素档案。"""
    factor_origins: dict[str, set[str]] = {}
    direct_focus_keys: set[str] = set()
    sio2_by_factor: dict[str, float] = {}
    low_temp_polymer = is_low_temp_solid_polymer_extrusion(graph)
    usage_by_norm = compute_hazard_annual_tons_map(graph, kb)

    def register(
        raw_token: str,
        origin: str,
        *,
        is_direct: bool = False,
        sio2: float | None = None,
        require_recognized: bool = False,
    ) -> None:
        canon = canonicalize_factor_token(raw_token)
        if not canon:
            return
        if re.search(r"等接触岗位|岗位汇总|接触人员|体检汇总", canon):
            return
        base_canon = _strip_dust_fraction_suffix(canon)
        if require_recognized and not (
            kb.is_recognized_hazard_factor(base_canon)
            or is_known_occupational_hazard(base_canon, kb)
            or bool(_lookup_oel_with_footnote_fallback(kb, base_canon))
        ):
            return
        factor_origins.setdefault(base_canon, set()).add(origin)
        if is_direct:
            direct_focus_keys.add(base_canon)
        if sio2 is not None:
            sio2_by_factor[base_canon] = max(sio2_by_factor.get(base_canon, 0.0), sio2)

    for post in graph.workforce_posts:
        for h in post.declared_hazards:
            # 岗位表常合并“接触物料/主要职业病危害因素”，严格经权威危害目录/OEL核验后方可作为危害因素立项
            register(h, f"岗位台账({post.post_name})", is_direct=True, require_recognized=True)

    for ds in graph.monitoring_datasets:
        for rec in ds.records:
            register(rec.factor_name_raw, f"类比检测({rec.workshop_or_area})", is_direct=True, sio2=rec.free_sio2_pct)

    for ex in graph.health_exams:
        for grp in ex.groups:
            for tok in re.split(r"[、，,;；/\s]+", grp.target_factors or ""):
                if tok.strip():
                    register(tok.strip(), "职业健康监护台账识别", is_direct=True, require_recognized=True)

    # 按统一折算吨位后的年耗用量降序识别原辅材料组分（去重同名重复行，确保大宗≥100t/a及中大用量原料100%直入重点！）
    sorted_mats = sorted(
        graph.materials,
        key=lambda m: _annual_usage_to_tons(m.annual_usage),
        reverse=True,
    )
    distinct_hz_mat_rank = 0
    seen_mat_names_for_rank: set[str] = set()
    for mat in sorted_mats:
        extracted_hits = extract_material_hazard_candidates(mat, kb)
        if not extracted_hits:
            continue
        mnorm = normalize_chem_name(mat.name)
        if mnorm not in seen_mat_names_for_rank:
            seen_mat_names_for_rank.add(mnorm)
            distinct_hz_mat_rank += 1
        mat_tons = _annual_usage_to_tons(mat.annual_usage)
        for hz_nm, _, hz_ev in extracted_hits:
            is_dir = (distinct_hz_mat_rank <= 25) or (mat_tons >= 10.0)
            register(hz_nm, hz_ev, is_direct=is_dir)

    # 融合工艺工序中的中间体/副产物及原始资料显式产害因素
    for line in graph.process_lines:
        for step in line.steps:
            for byp in step.intermediate_or_byproducts:
                mapped_byp = resolve_chemical_alias(byp)
                if mapped_byp and is_known_occupational_hazard(mapped_byp, kb):
                    register(mapped_byp, f"工艺副产物/中间体({line.name}-{step.name})", is_direct=True)
            for exp_hz in step.explicit_hazards_from_source:
                mapped_exp = resolve_chemical_alias(exp_hz)
                if mapped_exp and is_known_occupational_hazard(mapped_exp, kb):
                    register(mapped_exp, f"工艺源资料显式识别({line.name}-{step.name})", is_direct=True)

    # 融合隐蔽产害推导项（转换为自然中文工程来源标签，杜绝内部模块名外泄！）
    radar_items = infer_hidden_hazard_radar(graph, kb)
    for r_item in radar_items:
        if not r_item.auto_include or r_item.category == "人机工效学因素":
            continue
        natural_grp = _RADAR_GROUP_NATURAL_SOURCE.get(r_item.radar_group, "工艺副产物及公辅介质辨识")
        if low_temp_polymer and r_item.radar_group == RADAR_GROUP_POLYMER and r_item.category == "化学有害因素":
            src_label = f"{natural_grp}（加工温度≤230℃远低于高分子热裂解温度，仅热熔机头极微量残单逸散）"
            register(r_item.name, src_label, is_direct=False)
        else:
            register(r_item.name, f"{natural_grp}（{r_item.trigger_evidence[:42]}）", is_direct=True)

    if graph.equipment and "噪声" not in factor_origins:
        register("噪声", "动力及运转设备源强推导", is_direct=True)
    if any(
        "热" in eq.name
        or "炉" in eq.name
        or "蒸发" in eq.name
        or "模温" in eq.name
        or "烘" in eq.name
        or "挤出" in eq.name
        or (eq.operating_temp_c and any(c.isdigit() for c in eq.operating_temp_c))
        or (eq.specification and "加热" in eq.specification)
        for eq in graph.equipment
    ):
        if "高温" not in factor_origins:
            register("高温", "加热反应/热媒设备源强推导", is_direct=True)

    # 融合人机协同闸口 ② 评价师确认的新增/救回重点危害因素与明确排除项
    excluded_norm = {normalize_chem_name(x) for x in graph.excluded_hazards if x.strip()}
    confirmed_focus_norm = {normalize_chem_name(x) for x in graph.confirmed_focus_hazards if x.strip()}
    for user_hz in graph.confirmed_focus_hazards:
        canon_u = canonicalize_factor_token(user_hz) or user_hz.strip()
        canon_u = _strip_dust_fraction_suffix(canon_u)
        if canon_u and normalize_chem_name(canon_u) not in excluded_norm:
            factor_origins.setdefault(canon_u, set()).add("评价师闸口②确认锁定")
            direct_focus_keys.add(canon_u)

    evaluated: list[EvaluatedHazardFactor] = []
    seen_norm_keys: set[str] = set()

    for fname, origins in factor_origins.items():
        sio2 = sio2_by_factor.get(fname)
        # 不再将“电焊弧光”改写为“紫外辐射”，直接查询其独立 OEL
        lookup_q = "电焊弧光" if "电焊弧光" in fname else fname
        known_meta = KNOWN_NON_OEL_OCCUPATIONAL_HAZARDS.get(fname)
        prof: ChemicalSafetyProfile = kb.lookup_chemical_safety(lookup_q)
        oels = prof.oel_limits or _lookup_oel_with_footnote_fallback(kb, lookup_q, free_sio2_pct=sio2)
        used_alias_fallback = False
        if not oels and fname in KB_OEL_LOOKUP_ALIAS:
            alias_q = KB_OEL_LOOKUP_ALIAS[fname]
            alias_prof = kb.lookup_chemical_safety(alias_q)
            alias_oels = alias_prof.oel_limits or _lookup_oel_with_footnote_fallback(kb, alias_q, free_sio2_pct=sio2)
            if alias_oels:
                oels = alias_oels
                used_alias_fallback = True
                if not prof.cas and alias_prof.cas:
                    prof = alias_prof.model_copy(update={"canonical_name": fname})
                elif not prof.in_highly_toxic_catalog and alias_prof.in_highly_toxic_catalog:
                    prof = prof.model_copy(
                        update={
                            "in_highly_toxic_catalog": alias_prof.in_highly_toxic_catalog,
                            "iarc_group": prof.iarc_group or alias_prof.iarc_group,
                        }
                    )
        if sio2 is not None and sio2 >= 10.0 and ("尘" in fname or "粉" in fname) and "白炭黑" not in fname and "非晶态" not in fname:
            sio2_oels = _lookup_oel_with_footnote_fallback(kb, lookup_q, free_sio2_pct=sio2)
            if sio2_oels:
                oels = sio2_oels

        raw_canon_name = fname if (used_alias_fallback or fname == "二氧化硅(非晶态)/白炭黑") else (prof.canonical_name or fname)
        resolved_canon_name = strip_gbz_footnote_suffix(
            re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", raw_canon_name)
        )
        # 统一丙烯腈致癌标识为 GBZ 2.1—2019 规定的 G2B，不再标作 IARC 1类
        resolved_iarc = "2B" if "丙烯腈" in resolved_canon_name else prof.iarc_group
        dedup_key = normalize_chem_name(resolved_canon_name)
        if dedup_key in excluded_norm or normalize_chem_name(fname) in excluded_norm:
            continue
        if dedup_key in seen_norm_keys:
            continue
        seen_norm_keys.add(dedup_key)

        if any(pf in fname for pf in PHYSICAL_FACTORS_CANONICAL):
            cat = "物理因素"
        elif "尘" in fname or "炭黑" in fname or "白炭黑" in fname or "二氧化硅" in fname:
            cat = "粉尘"
        else:
            cat = (oels[0].factor_type if oels else "化学有害因素")
            if cat not in ("粉尘", "物理因素"):
                cat = "化学有害因素"

        mac_s, twa_s, stel_s = "—", "—", "—"
        notes_acc: list[str] = []
        oel_parts: list[str] = []
        prim_num: float | None = None
        prim_unit = "mg/m³"
        twa_num: float | None = None
        dust_total_twa: OELRecord | None = None
        dust_resp_twa: OELRecord | None = None

        for o in oels:
            ot_upper = o.oel_type.upper()
            cond_tag = f"({o.conditions})" if o.conditions else ""
            oel_parts.append(f"{o.oel_type}{cond_tag}: {o.value_raw} {o.unit}")
            is_resp_oel = "呼尘" in (o.oel_type or "") or "呼尘" in (o.conditions or "")
            is_total_oel = "总尘" in (o.oel_type or "") or "总尘" in (o.conditions or "")
            if "MAC" in ot_upper and mac_s == "—":
                mac_s = o.value_raw
            elif "TWA" in ot_upper:
                if cat == "粉尘" or is_resp_oel or is_total_oel:
                    if is_resp_oel and dust_resp_twa is None:
                        dust_resp_twa = o
                    elif not is_resp_oel and dust_total_twa is None:
                        dust_total_twa = o
                elif twa_s == "—":
                    twa_s = f"{o.value_raw}{cond_tag}"
                    if o.value_num is not None:
                        twa_num = o.value_num
            elif "STEL" in ot_upper and stel_s == "—":
                stel_s = o.value_raw
            if o.note and o.note not in notes_acc:
                notes_acc.append(o.note)
            if prim_num is None and o.value_num is not None:
                prim_num = o.value_num
                prim_unit = o.unit

        # 粉尘同时存在总尘与呼尘 PC-TWA 时，完整呈现“总尘 X / 呼尘 Y”，避免丢弃呼尘限值
        if dust_total_twa is not None and dust_resp_twa is not None:
            twa_s = f"总尘 {dust_total_twa.value_raw} / 呼尘 {dust_resp_twa.value_raw}"
            if twa_num is None and dust_total_twa.value_num is not None:
                twa_num = dust_total_twa.value_num
        elif dust_total_twa is not None:
            ctag = f"({dust_total_twa.conditions})" if dust_total_twa.conditions else ""
            twa_s = f"{dust_total_twa.value_raw}{ctag}"
            if twa_num is None and dust_total_twa.value_num is not None:
                twa_num = dust_total_twa.value_num
        elif dust_resp_twa is not None:
            twa_s = f"呼尘 {dust_resp_twa.value_raw}"
            if twa_num is None and dust_resp_twa.value_num is not None:
                twa_num = dust_resp_twa.value_num

        # 按 GBZ 2.1—2019 §4.2.2 推导超限倍数：
        # 生产性粉尘统一为 2（2.0）；有 PC-TWA 无 PC-STEL 的化学有害因素按四档表推导
        excursion_str = "；".join(notes_acc) if notes_acc else "—"
        if cat == "粉尘" and twa_s != "—" and stel_s == "—":
            excursion_str = "超限倍数 2.0" + (f"（{notes_acc[0]}）" if notes_acc else "")
        elif cat == "化学有害因素" and twa_s != "—" and stel_s == "—":
            ref_twa = twa_num if twa_num is not None else prim_num
            if ref_twa is not None:
                if ref_twa < 1.0:
                    pe = "3.0"
                elif ref_twa < 10.0:
                    pe = "2.5"
                elif ref_twa < 100.0:
                    pe = "2.0"
                else:
                    pe = "1.5"
                excursion_str = f"超限倍数 {pe}" + (f"（{notes_acc[0]}）" if notes_acc else "")

        oel_str = (
            "；".join(oel_parts[:3])
            if oel_parts
            else (
                known_meta["oel_summary"]
                if known_meta and known_meta.get("oel_summary")
                else "国内 GBZ 2.1 暂无限值（参照 ACGIH TLV / GBZ/T 298 接触指数法评估）"
            )
        )
        if excursion_str == "—" and known_meta and known_meta.get("excursion_or_note"):
            excursion_str = known_meta["excursion_or_note"]

        eff_str = "；".join(prof.health_effects[:2]) if prof.health_effects else (
            known_meta["health_effect_summary"]
            if known_meta and known_meta.get("health_effect_summary")
            else (
                "长期接触可致感音神经性听力损伤及噪声聋，伴心血管与神经系统影响" if "噪声" in fname
                else ("热应激反应、水盐代谢紊乱，严重时引发热射病等职业性中暑" if "高温" in fname
                      else ("头晕、乏力、失眠等植物神经功能紊乱" if "工频" in fname
                            else ("电光性眼炎、结膜角膜上皮损伤及暴露皮肤红斑" if "弧光" in fname or "紫外" in fname
                                  else ("肺组织弥漫性纤维化（尘肺病）及慢性支气管炎" if cat == "粉尘"
                                        else "眼及上呼吸道黏膜刺激、皮肤腐蚀或靶器官慢性毒性损害"))))
            )
        )
        route_str = "、".join(prof.exposure_routes) if prof.exposure_routes else (
            known_meta["exposure_route"]
            if known_meta and known_meta.get("exposure_route")
            else (
                "听觉器官" if "噪声" in fname else ("体表热辐射与热对流" if "高温" in fname else ("全身电磁场暴露" if "工频" in fname else "呼吸道吸入、皮肤及眼黏膜接触"))
            )
        )
        canon_disp = resolved_canon_name
        disease_nm = (
            known_meta["occupational_disease_name"]
            if (known_meta and known_meta.get("occupational_disease_name") and not prof.oel_limits)
            else kb.lookup_occupational_disease_name(canon_disp, cat)
        )
        resolved_cas = prof.cas or (known_meta.get("cas") if known_meta else None)
        resolved_cas, resolved_iarc, route_str, eff_str, disease_nm = _apply_authoritative_toxicology_overrides(
            canon_disp,
            cat,
            resolved_cas,
            resolved_iarc,
            route_str,
            eff_str,
            disease_nm,
        )

        eff_tons_info = (
            usage_by_norm.get(dedup_key)
            or usage_by_norm.get(extract_core_chem_name(canon_disp))
            or usage_by_norm.get(normalize_chem_name(fname))
        )
        eff_tons = eff_tons_info[0] if eff_tons_info else -1.0

        if confirmed_focus_norm:
            is_focus = (
                dedup_key in confirmed_focus_norm
                or normalize_chem_name(fname) in confirmed_focus_norm
            )
        elif low_temp_polymer:
            # 高分子固态塑料粒子低温挤出（≤230℃）：主导重点评价因子锁定为噪声、高温、其他粉尘（及实测检出项）
            has_mon_src = any("类比检测" in s for s in origins)
            is_focus = (
                has_mon_src
                or canon_disp in ("噪声", "高温", "其他粉尘")
                or (cat == "粉尘" and "其他粉尘" not in factor_origins)
            )
        else:
            is_focus = (
                fname in direct_focus_keys
                or eff_tons >= 100.0
                or prof.in_highly_toxic_catalog
                or resolved_iarc in ("1", "2A")
                or cat in ("物理因素", "粉尘")
            )

        evaluated.append(
            EvaluatedHazardFactor(
                raw_name=fname,
                canonical_name=canon_disp,
                category=cat,
                cas=resolved_cas,
                is_highly_toxic=prof.in_highly_toxic_catalog,
                is_hazchem=prof.in_hazchem_catalog,
                iarc_group=resolved_iarc,
                is_focus_hazard=is_focus,
                mac_str=mac_s,
                pctwa_str=twa_s,
                pcstel_str=stel_s,
                excursion_or_note=excursion_str,
                oel_summary=oel_str,
                primary_limit_num=prim_num,
                primary_limit_unit=prim_unit,
                health_effect_summary=eff_str,
                occupational_disease_name=disease_nm,
                exposure_route=route_str,
                derived_sources=sorted(origins)[:4],
            )
        )

    def _hazard_sort_key(x: EvaluatedHazardFactor) -> tuple:
        cat_order = {"化学有害因素": 0, "粉尘": 1, "物理因素": 2}
        u_info = (
            usage_by_norm.get(normalize_chem_name(x.canonical_name))
            or usage_by_norm.get(extract_core_chem_name(x.canonical_name))
            or usage_by_norm.get(normalize_chem_name(x.raw_name))
        )
        tons = u_info[0] if u_info else -1.0
        is_bulk_100t = tons >= 100.0
        has_mon = any("类比检测" in s for s in x.derived_sources)
        return (
            not x.is_focus_hazard,
            cat_order.get(x.category, 9),
            not is_bulk_100t,
            not x.is_highly_toxic,
            not has_mon,
            -(round(tons, 2) if tons > 0 else 0.0),
            x.canonical_name,
        )

    evaluated.sort(key=_hazard_sort_key)
    return evaluated


def parse_monitoring_result(rec: MonitoringRecord) -> tuple[float | None, float | None, bool]:
    """解析单条检测记录的最小/最大值及 <LOD 标志（支持 raw_result_text 兜底解析）。"""
    raw = (rec.raw_result_text or "").strip()
    raw_upper = raw.upper()
    is_lod = (
        bool(rec.is_below_lod)
        or raw.startswith("<")
        or raw.startswith("＜")
        or raw_upper in ("ND", "N.D.", "N.D")
        or "未检出" in raw
        or "低于检出限" in raw
    )
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", raw)]
    if rec.numeric_max is not None:
        if not is_lod and len(nums) >= 2 and any(sep in raw for sep in ("~", "～", "-", "—")):
            return min(nums), max(nums), False
        return rec.numeric_max, rec.numeric_max, is_lod
    if not nums:
        return None, None, is_lod
    return min(nums), max(nums), is_lod


def _norm_unit(unit: str | None) -> str:
    if not unit:
        return ""
    u = unit.strip().lower().replace(" ", "")
    u = u.replace("m³", "m3").replace("cm²", "cm2").replace("μ", "u").replace("µ", "u").replace("°c", "℃")
    return u


def _convert_to_oel_unit(val: float, rec_unit: str | None, oel_unit: str | None) -> float | None:
    ru = _norm_unit(rec_unit)
    ou = _norm_unit(oel_unit)
    if not ru or not ou or ru == ou:
        return val
    conversions = {
        ("ug/m3", "mg/m3"): 1e-3,
        ("mg/m3", "ug/m3"): 1e3,
        ("v/m", "kv/m"): 1e-3,
        ("kv/m", "v/m"): 1e3,
        ("mw/cm2", "uw/cm2"): 1e3,
        ("uw/cm2", "mw/cm2"): 1e-3,
        ("j/cm2", "mj/cm2"): 1e3,
        ("mj/cm2", "j/cm2"): 1e-3,
    }
    factor = conversions.get((ru, ou))
    if factor is not None:
        return val * factor
    return None


def _is_nonlinear_scale(unit: str | None, factor_name: str) -> bool:
    u = _norm_unit(unit)
    if "db" in u or "℃" in u:
        return True
    return any(k in factor_name for k in ("噪声", "高温"))


def _chemical_excursion_factor(twa_val: float) -> float:
    if twa_val < 1.0:
        return 3.0
    if twa_val < 10.0:
        return 2.5
    if twa_val < 100.0:
        return 2.0
    return 1.5


def match_record_oel(
    rec: MonitoringRecord, oels: list[OELRecord], factor_name: str = ""
) -> tuple[OELRecord | None, float | None, str]:
    """按指标类型（呼尘/总尘、STEL/MAC/TWA、LEX/WBGT/辐照度）精确匹配单条记录对应的 OEL。

    返回 `(matched_oel, effective_limit_num, display_str)`。
    """
    if not oels:
        return None, None, "现行 GBZ 2.1/2.2 暂无接触限值"

    raw_blob = f"{rec.factor_name_raw} {rec.metric_type} {factor_name}"
    metric = (rec.metric_type or "").upper()
    is_resp = "呼尘" in raw_blob or "呼吸性" in raw_blob
    is_total = "总尘" in raw_blob or "总粉尘" in raw_blob

    candidates = list(oels)
    if is_resp:
        resp_cands = [o for o in candidates if "呼尘" in (o.oel_type or "") or "呼尘" in (o.conditions or "")]
        if resp_cands:
            candidates = resp_cands
    elif is_total:
        tot_cands = [o for o in candidates if "总尘" in (o.oel_type or "") or "总尘" in (o.conditions or "")]
        if tot_cands:
            candidates = tot_cands

    def _pick(pred) -> OELRecord | None:
        for o in candidates:
            if pred(o) and o.value_num is not None:
                return o
        return None

    chosen: OELRecord | None = None
    eff_limit: float | None = None
    eff_label: str = ""

    if "STEL" in metric and "MAC" in metric:
        chosen = _pick(lambda o: "MAC" in o.oel_type.upper()) or _pick(lambda o: "STEL" in o.oel_type.upper())
        if chosen is None:
            twa_o = _pick(lambda o: "TWA" in o.oel_type.upper())
            if twa_o is not None and twa_o.value_num is not None:
                chosen = twa_o
                mult = 2.0 if twa_o.factor_type == "粉尘" else _chemical_excursion_factor(twa_o.value_num)
                eff_limit = round(twa_o.value_num * mult, 4)
                eff_label = f"峰接触浓度(PE={mult:g}×{twa_o.oel_type}): {eff_limit:g} {twa_o.unit}"
    elif "STEL" in metric:
        chosen = _pick(lambda o: "STEL" in o.oel_type.upper())
        if chosen is None:
            twa_o = _pick(lambda o: "TWA" in o.oel_type.upper())
            if twa_o is not None and twa_o.value_num is not None:
                chosen = twa_o
                mult = 2.0 if twa_o.factor_type == "粉尘" else _chemical_excursion_factor(twa_o.value_num)
                eff_limit = round(twa_o.value_num * mult, 4)
                eff_label = f"峰接触浓度(PE={mult:g}×{twa_o.oel_type}): {eff_limit:g} {twa_o.unit}"
        if chosen is None:
            chosen = _pick(lambda o: "MAC" in o.oel_type.upper())
    elif "MAC" in metric:
        chosen = _pick(lambda o: "MAC" in o.oel_type.upper()) or _pick(lambda o: "STEL" in o.oel_type.upper())
    elif "TWA" in metric:
        chosen = _pick(lambda o: "TWA" in o.oel_type.upper())
    elif "40H" in metric or "LEX,40" in metric:
        chosen = _pick(lambda o: "40H" in o.oel_type.upper()) or _pick(lambda o: "8H" in o.oel_type.upper())
    elif "LEX" in metric or "噪声" in raw_blob:
        chosen = _pick(lambda o: "8H" in o.oel_type.upper()) or _pick(lambda o: "LEX" in o.oel_type.upper())
    elif "WBGT" in metric or "高温" in raw_blob:
        wbgt_ctx = f"{rec.metric_type or ''} {rec.factor_name_raw or ''} {rec.sampling_point or ''} {rec.post_name or ''} {factor_name}"
        m_rate = re.search(r"(100|75|50|25)\s*%", wbgt_ctx)
        if m_rate:
            rate_pct = int(m_rate.group(1))
        elif getattr(rec, "exposure_time_rate_pct", None) is not None and float(rec.exposure_time_rate_pct) > 0:
            pct_val = float(rec.exposure_time_rate_pct)
            if pct_val <= 25.0:
                rate_pct = 25
            elif pct_val <= 50.0:
                rate_pct = 50
            elif pct_val <= 75.0:
                rate_pct = 75
            else:
                rate_pct = 100
        elif rec.exposure_hours_per_day is not None and rec.exposure_hours_per_day > 0:
            pct_val = (float(rec.exposure_hours_per_day) / 8.0) * 100.0
            if pct_val <= 25.0:
                rate_pct = 25
            elif pct_val <= 50.0:
                rate_pct = 50
            elif pct_val <= 75.0:
                rate_pct = 75
            else:
                rate_pct = 100
        else:
            rate_pct = 100

        if re.search(r"(?:Ⅳ|IV|4)\s*级|极重体力", wbgt_ctx, re.IGNORECASE):
            labor_grade = "Ⅳ级"
        elif re.search(r"(?:Ⅲ|III|3)\s*级|重体力", wbgt_ctx, re.IGNORECASE):
            labor_grade = "Ⅲ级"
        elif re.search(r"(?:Ⅱ|II|2)\s*级|中等体力", wbgt_ctx, re.IGNORECASE):
            labor_grade = "Ⅱ级"
        else:
            labor_grade = "Ⅰ级"

        rate_token = f"接触时间率{rate_pct}%"
        labor_token = f"体力劳动强度{labor_grade}"
        chosen = (
            _pick(lambda o: "WBGT" in o.oel_type.upper() and rate_token in (o.conditions or "") and labor_token in (o.conditions or ""))
            or _pick(lambda o: "WBGT" in o.oel_type.upper() and rate_token in (o.conditions or ""))
            or _pick(lambda o: "WBGT" in o.oel_type.upper())
        )
    elif "辐照度" in raw_blob or "uw/cm2" in _norm_unit(rec.unit):
        chosen = _pick(lambda o: "辐照度" in o.oel_type)
    elif "照射量" in raw_blob or "mj/cm2" in _norm_unit(rec.unit):
        chosen = _pick(lambda o: "照射量" in o.oel_type)
    elif "电场" in raw_blob or "v/m" in _norm_unit(rec.unit):
        chosen = _pick(lambda o: "电场" in o.oel_type)

    if chosen is None:
        chosen = _pick(lambda o: True)

    if chosen is None:
        return None, None, "现行 GBZ 2.1/2.2 暂无接触限值"

    if eff_limit is None:
        eff_limit = chosen.value_num
        cond_tag = f"({chosen.conditions})" if chosen.conditions else ""
        eff_label = f"{chosen.oel_type}{cond_tag}: {chosen.value_raw} {chosen.unit}"

    return chosen, eff_limit, eff_label


def evaluate_single_monitoring_record(
    rec: MonitoringRecord,
    kb: StandardsRepository,
    hazards_by_name: dict[str, EvaluatedHazardFactor] | None = None,
) -> tuple[str, str, float | None, bool, bool]:
    """对单条监测记录执行确定性限值匹配与合规判定（保证明细表与汇总表 100% 一致）。

    返回 `(oel_display, verdict_str, occupancy_ratio, is_exceeded, has_matched_oel)`。
    """
    canon = canonicalize_factor_token(rec.factor_name_raw) or rec.factor_name_raw.strip()
    base_q = _strip_dust_fraction_suffix(canon)
    lookup_q = "电焊弧光" if "电焊弧光" in base_q else base_q
    oels = _lookup_oel_with_footnote_fallback(kb, lookup_q, free_sio2_pct=rec.free_sio2_pct)
    chosen, eff_limit, oel_disp = match_record_oel(rec, oels, canon)

    _, max_val, is_lod = parse_monitoring_result(rec)
    nonlinear = _is_nonlinear_scale(rec.unit, base_q)

    if chosen is None or eff_limit is None or eff_limit <= 0:
        if hazards_by_name and base_q in hazards_by_name and hazards_by_name[base_q].oel_summary:
            oel_disp = hazards_by_name[base_q].oel_summary
        if is_lod:
            return oel_disp, "低于检出限(参考符合)", None, False, False
        src_j = (rec.source_judgment or "").strip()
        if src_j in ("符合", "合格", "达标"):
            return oel_disp, "符合", None, False, False
        if "超标" in src_j or "不合格" in src_j:
            return oel_disp, "超标", None, True, False
        return oel_disp, "参考符合", None, False, False

    if is_lod:
        return oel_disp, "符合", None, False, True

    if max_val is None:
        return oel_disp, "待核实", None, False, True

    cmp_val = _convert_to_oel_unit(max_val, rec.unit, chosen.unit)
    if cmp_val is None:
        return oel_disp, "单位不匹配需核实", None, False, True

    is_exceeded = cmp_val > eff_limit
    verdict = "超标" if is_exceeded else "符合"
    occ_ratio = None if nonlinear else round(cmp_val / eff_limit, 3)
    return oel_disp, verdict, occ_ratio, is_exceeded, True


def evaluate_monitoring_compliance(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
    kb: StandardsRepository,
) -> list[EvaluatedMonitoringSummary]:
    """对类比/基线检测记录按危害因素分组计算检出区间、最大占标率、合格率与合规结论。"""
    excluded_norm = {normalize_chem_name(x) for x in graph.excluded_hazards if x and x.strip()}
    grouped: dict[str, list[MonitoringRecord]] = {}
    for ds in graph.monitoring_datasets:
        for rec in ds.records:
            canon = canonicalize_factor_token(rec.factor_name_raw)
            if not canon:
                continue
            base_canon = _strip_dust_fraction_suffix(canon)
            if (
                normalize_chem_name(canon) in excluded_norm
                or normalize_chem_name(base_canon) in excluded_norm
            ):
                continue
            grouped.setdefault(canon, []).append(rec)

    haz_by_name = {h.raw_name: h for h in hazards} | {h.canonical_name: h for h in hazards}
    summaries: list[EvaluatedMonitoringSummary] = []

    for fname, recs in grouped.items():
        base_fname = _strip_dust_fraction_suffix(fname)
        hz = haz_by_name.get(fname) or haz_by_name.get(base_fname)
        cat = hz.category if hz else (
            "物理因素" if any(p in base_fname for p in PHYSICAL_FACTORS_CANONICAL)
            else ("粉尘" if ("尘" in base_fname or "二氧化硅" in base_fname) else "化学有害因素")
        )
        unit = recs[0].unit

        detected_mins: list[float] = []
        detected_maxs: list[float] = []
        lod_vals: list[float] = []
        ratios: list[float] = []
        oel_displays: list[str] = []
        exceed = 0
        any_matched_oel = False

        for r in recs:
            r_min, r_max, r_lod = parse_monitoring_result(r)
            oel_d, _, occ_r, is_ex, has_oel = evaluate_single_monitoring_record(r, kb, haz_by_name)
            if has_oel:
                any_matched_oel = True
                if oel_d not in oel_displays:
                    oel_displays.append(oel_d)
            if is_ex:
                exceed += 1
            if r_lod:
                if r_max is not None:
                    lod_vals.append(r_max)
            else:
                if r_min is not None:
                    detected_mins.append(r_min)
                if r_max is not None:
                    detected_maxs.append(r_max)
                if occ_r is not None:
                    ratios.append(occ_r)

        all_lod = len(detected_maxs) == 0 and all(parse_monitoring_result(r)[2] for r in recs)
        max_val = max(detected_maxs) if detected_maxs else None
        min_val = min(detected_mins) if detected_mins else None

        if all_lod:
            if lod_vals:
                disp = f"<{max(lod_vals):g} {unit}".strip()
            else:
                disp = recs[0].raw_result_text or "低于检出限"
        elif min_val is not None and max_val is not None:
            if lod_vals:
                disp = f"<{min(lod_vals):g}~{max_val:g} {unit}".strip()
            elif min_val == max_val:
                disp = f"{max_val:g} {unit}".strip()
            else:
                disp = f"{min_val:g}~{max_val:g} {unit}".strip()
        else:
            disp = recs[0].raw_result_text

        oel_disp = "；".join(oel_displays[:2]) if oel_displays else (hz.oel_summary if hz else "参照现行限值")
        max_ratio = max(ratios) if ratios else None

        total_pts = len(recs)
        pass_rate = round((total_pts - exceed) * 100.0 / total_pts, 1) if total_pts > 0 else 100.0
        if exceed > 0:
            verdict = f"超标({exceed}点)"
        elif all_lod:
            verdict = "低于检出限(符合)" if any_matched_oel else "低于检出限(参考符合)"
        elif any_matched_oel:
            verdict = "符合"
        else:
            verdict = "参考符合"

        summaries.append(
            EvaluatedMonitoringSummary(
                factor_name=fname,
                category=cat,
                sample_points=total_pts,
                min_max_display=disp,
                max_numeric=max_val,
                oel_display=oel_disp,
                max_occupancy_ratio=max_ratio,
                exceed_count=exceed,
                pass_rate_pct=pass_rate,
                verdict=verdict,
            )
        )

    summaries.sort(key=lambda s: (-s.exceed_count, -(s.max_occupancy_ratio or 0.0), -s.sample_points))
    return summaries


_SOLID_OR_NONVOLATILE_NO_GAS_DETECTOR_TOKENS: tuple[str, ...] = (
    "粉尘",
    "烟尘",
    "矽尘",
    "炭黑",
    "白炭黑",
    "滑石粉",
    "碳酸钙",
    "二氧化硅",
    "锑及其化合物",
    "三氧化二锑",
    "锰及其无机化合物",
    "锰烟",
    "氟及其化合物（不含氟化氢）",
    "氟及其化合物(不含氟化氢)",
    "不含氟化氢",
    "氟化物",
    "氢氧化钠",
    "氢氧化钾",
    "氧化钙",
    "三氧化铬",
    "六价铬",
    "铬酸盐",
    "重铬酸盐",
    "金属镍",
    "镍化合物",
    "镍及其无机化合物",
    "钴及其化合物",
    "氢醌",
    "氟化锂",
    "六氟磷酸锂",
    "五氯化磷",
    "二苯基甲烷二异氰酸酯",
    "邻苯二甲酸酐",
    "偏苯三酸酐",
    "四氢邻苯二甲酸酐",
    "六氢邻苯二甲酸酐",
    "对苯二甲酸",
    "间苯二甲酸",
    "己二酸",
    "富马酸",
    "双酚A",
    "二氧化钛",
    "过氧化苯甲酰",
    "聚醚多元醇",
)

_NON_EXPOSED_ADMIN_POST_TOKENS: tuple[str, ...] = (
    "总经理",
    "厂长",
    "财务",
    "人资",
    "人事",
    "人力资源",
    "行政",
    "销售",
    "行销",
    "营业",
    "采购",
    "文员",
    "客服",
    "门卫",
    "保安",
    "营管",
    "总务组",
    "产销",
    "管理层",
    "安全总监",
)


def _is_non_volatile_solid_hazard(hz: EvaluatedHazardFactor) -> bool:
    """铁律 A：粉尘、金属烟、固态非挥发无机盐/碱/低挥发固体禁配固定式有毒气体探测器。"""
    if hz.category == "粉尘":
        return True
    blob = re.sub(r"\s+", "", f"{hz.canonical_name} {hz.raw_name}")
    if any(tok in blob for tok in _SOLID_OR_NONVOLATILE_NO_GAS_DETECTOR_TOKENS):
        # 注意区分“氟化氢”本身（常温气态）与“氟及其化合物（不含氟化氢）”（固态氟盐）
        if "氟化氢" in blob and "不含氟化氢" not in blob:
            return False
        return True
    return False


def _is_production_post(post) -> bool:
    blob = f"{post.department_or_workshop} {post.post_name}"
    if any(k in post.post_name for k in ("操作工", "反应", "分散", "包装", "投料", "注塑", "烘料", "挤出", "维修", "修护", "电工", "公用班", "物料班", "成品班", "品管", "化验", "班长", "DCS")):
        return True
    if any(tok in blob for tok in _NON_EXPOSED_ADMIN_POST_TOKENS):
        return False
    return True


def derive_critical_control_points(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
    mon_summaries: list[EvaluatedMonitoringSummary],
) -> list[CriticalControlPointItem]:
    """按严格工程判据生成关键控制点（CCP）清单（含设备密闭状态与接触方式列）。"""
    mon_map = {m.factor_name: m for m in mon_summaries}
    mon_map_norm = {normalize_chem_name(_strip_dust_fraction_suffix(m.factor_name)): m for m in mon_summaries}
    ccps_with_prio: list[tuple[int, CriticalControlPointItem]] = []

    prod_posts = [p for p in graph.workforce_posts if _is_production_post(p)]
    equip_blob = " ".join(f"{e.name} {e.specification or ''}" for e in graph.equipment)
    bldg_blob = " ".join(b.name for b in graph.buildings)
    proc_blob = " ".join(
        f"{ln.name} {ln.process_overview} " + " ".join(f"{st.name} {st.description}" for st in ln.steps)
        for ln in graph.process_lines
    )
    has_extrusion_molding = any(k in f"{equip_blob} {proc_blob}" for k in ("挤出", "注塑"))
    has_plant_tanks = any(k in f"{equip_blob} {bldg_blob}" for k in ("储罐", "贮罐", "罐区"))
    has_thermal_equip = any(
        k in f"{equip_blob} {proc_blob}"
        for k in ("挤出", "注塑", "烘料", "烘箱", "热熔", "反应釜", "搅拌釜", "导热油", "锅炉", "加热", "干燥", "模温")
    )
    usage_by_norm = compute_hazard_annual_tons_map(graph)

    # 构建按危害因素索引的监测记录岗位映射，用于无 declared_hazards 时回溯真实岗位
    mon_posts_by_norm: dict[str, list[str]] = {}
    for ds in graph.monitoring_datasets:
        for rec in ds.records:
            cn = canonicalize_factor_token(rec.factor_name_raw)
            if not cn:
                continue
            nk = normalize_chem_name(_strip_dust_fraction_suffix(cn))
            p_lbl = (rec.post_name or rec.workshop_or_area or "").strip()
            if p_lbl:
                lst = mon_posts_by_norm.setdefault(nk, [])
                if p_lbl not in lst:
                    lst.append(p_lbl)

    focus_list = [h for h in hazards if h.is_focus_hazard] or hazards
    extra_ht_carcinogen = [
        h for h in hazards
        if h not in focus_list and (h.is_highly_toxic or h.iarc_group == "1")
    ]
    iterate_list = focus_list + extra_ht_carcinogen
    primary_dust_emitted = False
    lab_only_norms = {
        normalize_chem_name(cn)
        for m in graph.materials
        if getattr(m, "is_lab_reagent_only", False)
        for cn in [m.name, *m.canonical_chemical_names]
        if cn
    }

    for hz in iterate_list:
        hz_norm = normalize_chem_name(_strip_dust_fraction_suffix(hz.canonical_name))
        if hz_norm in lab_only_norms and not hz.is_highly_toxic:
            continue
        ms = mon_map.get(hz.raw_name) or mon_map.get(hz.canonical_name) or mon_map_norm.get(hz_norm)
        u_info = (
            usage_by_norm.get(hz_norm)
            or usage_by_norm.get(extract_core_chem_name(hz.canonical_name))
            or usage_by_norm.get(normalize_chem_name(hz.raw_name))
        )
        eff_tons = u_info[0] if u_info else None
        is_trace_polymer_monomer = (
            has_extrusion_molding
            and bool(hz.derived_sources)
            and all(
                ("高分子热熔加工源项辨识" in s or "隐蔽产害雷达[高分子热加工裂解及单体]" in s)
                for s in hz.derived_sources
            )
            and hz.category == "化学有害因素"
            and ms is None
        )

        reasons: list[str] = []
        if is_trace_polymer_monomer:
            if hz.is_highly_toxic:
                reasons.append("列入《高毒物品目录》（低温挤出/注塑热熔机头微量残留单体逸散风险）")
            elif hz.iarc_group == "1":
                reasons.append("IARC 1类确认人类致癌物（低温挤出/注塑微量残留单体，须强化机头局部排风）")
            elif any(corr in hz.canonical_name for corr in ("苯酚", "甲醛", "氯化氢", "氟化氢")):
                reasons.append("热熔加工机头微量热解刺激性/腐蚀性气体释放风险")
            elif hz.canonical_name in ("苯乙烯", "丙烯腈"):
                reasons.append("高分子热熔挤出/注塑机头微量残留单体逸散风险，须设局部集气排风罩")
        else:
            if hz.is_highly_toxic:
                reasons.append("列入《高毒物品目录》")
            if hz.iarc_group == "1" and "丙烯腈" not in hz.canonical_name:
                reasons.append("IARC 1类确认人类致癌物")
            if (
                any(corr in hz.canonical_name for corr in ("氟化氢", "氯化氢", "硫酸", "硝酸", "氢氧化钠", "氢氧化钾", "马来酸酐", "邻苯二甲酸酐", "苯酚", "三氯氧磷", "五氯化磷"))
                or ("丙烯酸" in hz.canonical_name and "酯" not in hz.canonical_name)
            ):
                reasons.append("强腐蚀性/急性化学灼伤或黏膜剧烈刺激风险")
            if (
                any(sens in hz.canonical_name for sens in ("二异氰酸酯", "甲基丙烯酸甲酯", "酸酐", "钴及其化合物"))
                or "敏" in (hz.excursion_or_note or "")
            ):
                reasons.append("强呼吸/皮肤致敏性（异氰酸酯/酸酐或 GBZ 2.1 标注“敏”物质），投料反应与分装清理环节易诱发职业性哮喘或皮炎")
            if any(sol in hz.canonical_name for sol in ("N-甲基吡咯烷酮", "N,N-二甲基甲酰胺", "N,N-二甲基乙酰胺")):
                reasons.append("具明确生殖毒性/强经皮吸收有机溶剂，清洗及敞口操作环节暴露风险高")
            if "噪声" in hz.canonical_name:
                if ms and ms.max_numeric and ms.max_numeric >= 80.0:
                    reasons.append(f"类比实测最高达 {ms.max_numeric:g} dB(A)（≥80 dB(A) 噪声作业分级起点）")
                elif ms and ms.max_numeric and ms.max_numeric >= 75.0:
                    reasons.append(f"类比实测最高达 {ms.max_numeric:g} dB(A)（接近 80 dB(A) 行动值，机台集群运转须防叠加超标）")
                elif not ms and prod_posts:
                    reasons.append("动力运转设备及连续加工机台主要物理危害源，须落实减振隔声与护听器佩戴")
            if "高温" in hz.canonical_name:
                if ms and ms.max_numeric and ms.max_numeric >= 25.0:
                    reasons.append(f"类比实测 WBGT 最高达 {ms.max_numeric:g} ℃，热加工工序存在夏季高温热辐射与中暑风险")
                elif has_thermal_equip and not any(
                    h.is_highly_toxic
                    and h.category == "化学有害因素"
                    and not all(("源项辨识" in s or "隐蔽产害雷达" in s) for s in h.derived_sources)
                    for h in focus_list
                ):
                    reasons.append("涉及加热反应/烘干/热熔等热源设备，作业区存在生产性高温热辐射风险")
            if hz.category == "粉尘":
                if ms and ms.exceed_count > 0:
                    reasons.append(f"类比检测存在 {ms.exceed_count} 个超标点位")
                elif ms and ms.max_occupancy_ratio and ms.max_occupancy_ratio >= 0.5:
                    reasons.append(f"实测最大浓度达接触限值的 {ms.max_occupancy_ratio*100:.1f}%")
                elif not primary_dust_emitted and ("其他粉尘" in hz.canonical_name or "矽尘" in hz.canonical_name or "滑石粉" in hz.canonical_name or "炭黑" in hz.canonical_name):
                    reasons.append("投料、混料或包装环节主要生产性粉尘逸散源，须设密闭负压抽风除尘")
                    primary_dust_emitted = True
            if ms and ms.exceed_count > 0 and hz.category != "粉尘":
                reasons.append(f"类比检测存在 {ms.exceed_count} 个超标点位")
            elif ms and ms.max_occupancy_ratio and ms.max_occupancy_ratio >= 0.5 and hz.category != "粉尘":
                reasons.append(f"实测最大浓度达接触限值的 {ms.max_occupancy_ratio*100:.1f}%")
            # 严禁将年用量 <10 t/a 的痕量水解副产物（如 0.2 t/a 硅烷水解甲醇）称为“主要大宗核心介质”！
            if (
                hz.canonical_name in ("苯乙烯", "甲醇", "二甲苯（全部异构体）", "甲苯", "氟及其化合物（不含氟化氢）")
                and not reasons
                and (eff_tons is None or eff_tons >= 10.0)
            ):
                reasons.append("主要大宗高挥发/反应核心介质，投料/灌装/取样环节易逸散")

        if not reasons:
            continue

        hz_norms = {
            normalize_chem_name(hz.raw_name),
            normalize_chem_name(hz.canonical_name),
            hz_norm,
        }
        matched_posts: list[str] = []
        for p in graph.workforce_posts:
            if any(
                normalize_chem_name(_strip_dust_fraction_suffix(canonicalize_factor_token(dh) or dh)) in hz_norms
                for dh in p.declared_hazards
            ):
                lbl = f"{p.department_or_workshop}-{p.post_name}"
                if lbl not in matched_posts:
                    matched_posts.append(lbl)
        # 若岗位台账未显式列 declared_hazards，优先映射到项目真实生产岗位（去重，绝不重复印同一岗位4遍！）
        if not matched_posts:
            mon_p = mon_posts_by_norm.get(hz_norm, [])
            if mon_p and prod_posts:
                for p in prod_posts:
                    lbl = f"{p.department_or_workshop}-{p.post_name}"
                    p_core = p.post_name.replace("岗位", "").strip()
                    if p_core and any(p_core in mp or mp in lbl for mp in mon_p) and lbl not in matched_posts:
                        matched_posts.append(lbl)
            if not matched_posts and prod_posts:
                if hz.category == "粉尘":
                    kw_pool = ("配比", "投料", "混料", "挤出", "拆袋", "包装", "粉碎", "称量", "操作")
                elif "高温" in hz.canonical_name:
                    kw_pool = ("挤出", "混料", "反应", "干燥", "烘", "热", "试验", "分包装", "操作")
                elif "噪声" in hz.canonical_name:
                    kw_pool = ("挤出", "混料", "分条", "压孔", "收卷", "反应", "包装", "洗桶", "空压", "操作")
                else:
                    kw_pool = ("反应", "配比", "混料", "挤出", "合成", "灌装", "包装", "盐酸", "卸车", "化验", "操作")
                for p in prod_posts:
                    p_blob = f"{p.post_name} {p.operation_mode or ''}"
                    if any(k in p_blob for k in kw_pool):
                        lbl = f"{p.department_or_workshop}-{p.post_name}"
                        if lbl not in matched_posts:
                            matched_posts.append(lbl)
                        if len(matched_posts) >= 4:
                            break
                if not matched_posts:
                    for p in prod_posts:
                        lbl = f"{p.department_or_workshop}-{p.post_name}"
                        if lbl not in matched_posts:
                            matched_posts.append(lbl)
                        if len(matched_posts) >= 4:
                            break
            elif not matched_posts and mon_p:
                matched_posts = list(dict.fromkeys(mon_p))[:4]
        post_str = "、".join(dict.fromkeys(matched_posts)) if matched_posts else "直接生产操作、投料灌装及检维修巡检岗"

        is_solid_no_det = _is_non_volatile_solid_hazard(hz)
        is_isocyanate_or_anhydride = any(
            k in hz.canonical_name for k in ("二异氰酸酯", "异氰酸酯", "马来酸酐", "邻苯二甲酸酐", "偏苯三酸酐", "四氢邻苯二甲酸酐", "六氢邻苯二甲酸酐")
        )
        if "噪声" in hz.canonical_name:
            encl = "机台/空压机/风机运转区（操作与巡检接触）"
            ctrl = "优先选用低噪声设备并设减振基础、隔声罩/消声器；80 dB(A)以上区域设指令标识并督促规范佩戴护听器（GB/T 50087、GB 23466—2025）"
        elif "高温" in hz.canonical_name:
            encl = "烘料/挤出或反应热媒加热区域（机台旁操作与巡检）"
            ctrl = "加热机筒/釜体及热媒管道外覆高效保温隔热层，车间设岗位轴流送风与机械排风降温，夏季配备防暑降温饮品并落实工间轮换休息（GBZ 1—2010 §6.3.2、GBZ 2.2）"
        elif hz.category == "粉尘":
            encl = "拆袋投料/混料/包装口（半密闭负压抽风）"
            has_dust_pf = any(
                k in f"{pf.category} {pf.name} {pf.technical_params or ''}"
                for pf in graph.protection_facilities
                for k in ("除尘", "集尘", "布袋", "袋式", "滤筒", "旋风")
            )
            if has_dust_pf:
                ctrl = "拆袋投料与包装口设密闭局部排风罩配脉冲袋式除尘器（控制风速 0.5~1.0 m/s），规范佩戴 GB 2626—2019 KN95/KP95 防颗粒物呼吸器（GBZ 1、GB 39800.1）"
            else:
                ctrl = (
                    "当前可研防护设施台账仅单列有机废气净化，尚未单独配置粉尘捕集除尘单元；"
                    "下阶段设计专篇须在投料/混料口补充独立局部排风除尘装置（控制风速 0.5~1.0 m/s，严禁未经除尘直接接入活性炭床），"
                    "并规范佩戴 GB 2626—2019 KN95/KP95 防颗粒物呼吸器（GBZ 1、GB 39800.1）"
                )
        elif is_isocyanate_or_anhydride:
            encl = "密闭反应/投料及热态分包装工位（局部负压集气罩抽风）"
            ctrl = (
                "密闭投料与加热反应，在投料口、取样压出及分包装工位设置局部负压排风罩（控制风速≥0.5 m/s）；"
                "作业人员规范佩戴 GB 2890 A型有机蒸气+防颗粒物复合滤盒面罩、丁基/氟橡胶防化手套及防化护目镜，严防职业性哮喘与致敏接触"
            )
        elif is_solid_no_det:
            encl = "密闭投料/配液与局部负压抽风（防粉尘、烟尘或碱雾逸散）"
            corrosive_wash = (
                "；15 m 服务半径内配置应急冲淋洗眼器（GB 38144—2025）"
                if any("灼伤" in r or "腐蚀" in r for r in reasons)
                else ""
            )
            ctrl = (
                f"落实密闭投料与局部排风罩捕集（控制风速 0.5~1.0 m/s），规范佩戴 GB 2626—2019 KN95/KP95 防颗粒物呼吸器及防化护具（常温固态/烟尘不设固定式气体探头）{corrosive_wash}"
            )
        else:
            if is_trace_polymer_monomer:
                encl = "挤出/注塑机头及烘料口（局部集气罩负压抽风）"
            elif has_plant_tanks:
                encl = "管道密闭输送+DCS自动化（取样/灌装局部排风）"
            else:
                encl = "密闭反应/混合装置配工位局部负压排风罩"
            is_nonvolatile_acid = any(k in hz.canonical_name for k in ("硫酸", "磷酸"))
            is_trace_qty = eff_tons is not None and eff_tons < 1.0 and not hz.is_highly_toxic
            if is_nonvolatile_acid:
                extra_alarm = "；15 m 服务半径内配置应急冲淋洗眼器（GB 38144—2025）"
            elif (hz.is_highly_toxic or any("灼伤" in r for r in reasons)) and not is_trace_polymer_monomer and not is_trace_qty:
                hf_extra = (
                    "，现场备妥 2.5% 葡萄糖酸钙凝胶（软膏）与六氟灵洗消液"
                    if "氟化氢" in hz.canonical_name
                    else ""
                )
                extra_alarm = f"；设置固定式有毒气体检测报警仪并与事故排风联锁，15 m 服务半径内配置冲淋洗眼器{hf_extra}（GBZ/T 223、GB 38144—2025）"
            else:
                extra_alarm = ""
            ctrl = f"落实密闭化操作与局部排风罩捕集（控制风速≥0.5 m/s），配备对应型号滤毒盒防毒面具及防化护具{extra_alarm}"

        # 优先级：0=有实测记录/核心工艺直接接害与物理/粉尘主源，1=其他直接化学主源，2=高分子热加工微量裂解推导重点单体，3=补充高毒/1类致癌微量残单
        if hz not in focus_list:
            prio = 3
        elif is_trace_polymer_monomer:
            prio = 2
        elif ms is not None or hz.category in ("物理因素", "粉尘"):
            prio = 0
        else:
            prio = 1

        ccps_with_prio.append(
            (
                prio,
                CriticalControlPointItem(
                    seq_no=0,
                    unit_and_posts=post_str,
                    enclosure_and_mode=encl,
                    factor_name=hz.canonical_name,
                    trigger_reason="；".join(reasons),
                    engineering_and_mgmt_controls=ctrl,
                ),
            )
        )

    ccps_with_prio.sort(key=lambda pair: pair[0])
    ccps: list[CriticalControlPointItem] = []
    for idx, (_, item) in enumerate(ccps_with_prio, start=1):
        item.seq_no = idx
        ccps.append(item)
    return ccps


# GBZ 1—2010 §7.1 表5 车间卫生特征 1 级法定清单：仅限于极易经皮肤吸收引起中毒的剧毒物质
_GRADE1_EXTREME_SKIN_TOXIN_EXACT: frozenset[str] = frozenset(
    {"苯胺", "联苯胺", "四乙基铅", "三硝基甲苯", "五氯酚钠"}
)
_GRADE1_EXTREME_SKIN_TOXIN_SUBSTR: tuple[str, ...] = (
    "有机磷",
    "对硫磷",
    "内吸磷",
    "甲胺磷",
    "敌敌畏",
    "乐果",
    "甲基对硫磷",
    "磷胺",
    "马拉硫磷",
    "久效磷",
    "四乙基铅",
    "三硝基甲苯",
    "五氯酚钠",
    "联苯胺",
)


def _is_grade1_extreme_skin_toxin(hz: EvaluatedHazardFactor) -> bool:
    """严格对照 GBZ 1—2010 表5：仅命中极易经皮肤吸收引起中毒的剧毒物质才判 1 级。"""
    if hz.category != "化学有害因素":
        return False
    cname = hz.canonical_name.strip()
    rname = hz.raw_name.strip()
    if cname in _GRADE1_EXTREME_SKIN_TOXIN_EXACT or rname in _GRADE1_EXTREME_SKIN_TOXIN_EXACT:
        return True
    blob = f"{cname} {rname}"
    if any(tok in blob for tok in _GRADE1_EXTREME_SKIN_TOXIN_SUBSTR):
        return True
    return False


def determine_workshop_hygiene_grade(hazards: list[EvaluatedHazardFactor]) -> tuple[str, str]:
    """依据 GBZ 1—2010 第 7.1 条及表 5 确定车间卫生特征分级（1级~4级）及判定理由（仅基于生效重点因素）。

    法定定义（GBZ 1—2010 表5）：
    - 1级：极易经皮肤吸收引起中毒的剧毒物质（有机磷剧毒物、四乙基铅、三硝基甲苯、五氯酚钠、联苯胺、苯胺大量敞口等）；
    - 2级：其他《高毒物品目录》物质（如氟化氢、氨、硫化氢、一氧化碳、丙烯腈、苯、氯气、二氧化氮等）、
      易经皮肤吸收或有恶臭/强腐蚀刺激物质、生产性高温作业；
    - 3级：一般生产性粉尘或低毒化学因素；
    - 4级：不接触毒物、粉尘及高温的一般清洁生产作业。
    """
    active = [h for h in hazards if h.is_focus_hazard] or hazards

    grade1_hits = [h.canonical_name for h in active if _is_grade1_extreme_skin_toxin(h)]
    if grade1_hits:
        return (
            "1级",
            f"涉及 GBZ 1—2010 第 7.1 条表5 界定的极易经皮肤吸收引起中毒的剧毒物质（{'、'.join(grade1_hits[:3])}），判定主体车间卫生特征等级为 1 级（须设独立淋浴室、便服与工作服分室存衣室及应急冲洗设施）。",
        )

    ht = [h.canonical_name for h in active if h.is_highly_toxic]
    grade2_corrosive_or_skin = (
        "氟化氢", "氯化氢", "盐酸", "硫酸", "硝酸", "磷酸", "氢氧化钠", "氢氧化钾",
        "马来酸酐", "邻苯二甲酸酐", "丙烯酸", "苯乙烯", "甲苯", "二甲苯", "甲醇",
        "丙酮", "丁酮", "甲乙酮", "乙酸乙酯", "苯酚", "甲醛", "氨", "硫化氢",
        "一氧化碳", "丙烯腈", "氯气", "二氧化氮", "氮氧化物",
        "二异氰酸酯", "甲基吡咯烷酮", "二甲基甲酰胺", "二甲基乙酰胺",
        "炭黑", "石墨", "煤尘",
    )
    grade2_factors = [
        h.canonical_name
        for h in active
        if (
            h.is_highly_toxic
            or (
                h.category == "化学有害因素"
                and (
                    "皮" in h.excursion_or_note
                    or "敏" in h.excursion_or_note
                    or any(k in h.canonical_name for k in grade2_corrosive_or_skin)
                )
            )
            or (h.category == "粉尘" and any(k in h.canonical_name for k in ("炭黑", "煤尘", "石墨")))
            or ("高温" in h.canonical_name)
        )
    ]
    chem_active = [h.canonical_name for h in active if h.category == "化学有害因素"]
    if ht or grade2_factors or len(chem_active) >= 2:
        disp_f = list(dict.fromkeys([*ht, *grade2_factors, *chem_active]))
        reason_tags: list[str] = []
        if ht:
            reason_tags.append("《高毒物品目录》物质")
        if any("高温" in x for x in disp_f):
            reason_tags.append("生产性高温作业")
        if any(k in "".join(disp_f) for k in ("酸", "碱", "二异氰酸酯", "吡咯烷酮", "苯乙烯", "顺酐", "马来酸酐", "苯酚", "甲醛")):
            reason_tags.append("易经皮肤吸收或强刺激腐蚀化学物质")
        tag_desc = "、".join(reason_tags) if reason_tags else "易经皮肤吸收或刺激性化学物质"
        return (
            "2级",
            f"生产过程涉及{tag_desc}（{'、'.join(disp_f[:5])}等），不涉及四乙基铅/有机磷剧毒物等1级极易经皮剧毒物质，依据 GBZ 1—2010 第 7.1 条表5 精准判定主体生产车间卫生特征等级为 2 级（公辅与仓储区为 3~4 级）。",
        )

    dust_or_low_chem = [h.canonical_name for h in active if h.category in ("粉尘", "化学有害因素")]
    if dust_or_low_chem:
        return (
            "3级",
            f"主要接触一般生产性粉尘或低毒化学因素（{'、'.join(dust_or_low_chem[:4])}）及噪声等物理因素，依据 GBZ 1—2010 第 7.1 条表5 判定车间卫生特征等级为 3 级。",
        )

    return (
        "4级",
        "作业过程仅涉及噪声等一般物理因素，不接触生产性毒物、粉尘及高温作业，属一般清洁生产作业，依据 GBZ 1—2010 第 7.1 条表5 判定车间卫生特征等级为 4 级。",
    )


def _sanitize_surveillance_text(text: str | None, fallback: str) -> str:
    """消除知识库 PDF 抽取残留在句尾的悬空标号（如“b) 职业禁忌证：”、“目标职业病：1)”）及半截词。"""
    if not text or not text.strip():
        return fallback
    s = text.strip()
    s = re.sub(r"心电$", "心电图", s)
    s = re.sub(r"胸部X射线摄$", "胸部X射线摄片", s)
    s = re.sub(r"[。；;\s]*(?:[a-dA-D]|[1-9])[)）、.]\s*(?:职业禁忌证|目标职业病|目标疾病)?[：:\s]*$", "", s)
    s = re.sub(r"(?:职业禁忌证|目标职业病|目标疾病)[：:\s]*(?:[1-9][)）、.]\s*)?$", "", s)
    s = s.rstrip("；;、，, ")
    return s or fallback


def _curated_gbz188_surveillance_override(hz: EvaluatedHazardFactor) -> dict[str, str] | None:
    """针对 GBZ 188—2025 专项必检项与禁忌证易漏/易错的核心毒物执行确定性精准规则映射。"""
    fn = hz.canonical_name.strip()

    # 1. 氢氟酸 / 氟化氢 / 六氟磷酸锂 / 无机氟化物：必含尿氟、骨盆/骨骼X线摄片、肺通气功能
    if any(k in fn for k in ("氟化氢", "氢氟酸", "六氟磷酸锂", "五氟化磷", "氟及其化合物", "氟化锂")) and "有机氟" not in fn:
        return {
            "factor": fn,
            "pre_job_items": "内科常规、皮肤科与眼耳鼻喉科常规、血常规、尿常规、肝肾功能、心电图、胸部X射线摄片、肺通气功能、骨盆正位X射线摄片（骨骼X线摄片）",
            "on_job_items": "内科常规、皮肤科与眼耳鼻喉科检查、血常规、尿常规、尿氟（生物监测必检）、心电图、肺通气功能、骨盆正位及一侧桡尺骨/胫腓骨X射线摄片（骨骼X线摄片）",
            "cycle": "1年",
            "contraindication": (
                "目标职业病：职业性化学性皮肤灼伤（GBZ 51）、职业性化学性眼灼伤（GBZ 54）、"
                "职业性急性/慢性氟及其无机化合物中毒（工业性氟病，GBZ 5）；"
                "职业禁忌证：地方性氟病、骨关节器质性疾病、慢性肾脏疾病、伴肺功能损害的慢性器质性呼吸系统疾病"
            ),
            "basis": "GBZ 188—2025 §5.18",
        }

    # 2. 二异氰酸酯（MDI/TDI/HDI）与酸酐（马来酸酐/邻苯二甲酸酐/偏苯三酸酐等）：必含肺通气功能、特异性变应原/过敏史、职业性哮喘
    if "二异氰酸酯" in fn or "异氰酸酯" in fn or any(
        k in fn for k in ("马来酸酐", "顺丁烯二酸酐", "邻苯二甲酸酐", "偏苯三酸酐", "四氢邻苯二甲酸酐", "六氢邻苯二甲酸酐", "酸酐")
    ):
        sec_ref = "GBZ 188—2025 §5.23" if "异氰酸" in fn else "GBZ 188—2025 §5.56/致喘物专项"
        return {
            "factor": fn,
            "pre_job_items": "内科常规（重点询问过敏史、支气管哮喘家族史及特异性变应原筛查）、皮肤科与眼耳鼻喉科检查、血常规（含嗜酸粒细胞计数）、尿常规、肝功能、心电图、胸部X射线摄片、肺通气功能",
            "on_job_items": "内科常规（过敏史与呼吸道症状追踪）、皮肤科检查、血常规（含嗜酸粒细胞计数）、心电图、胸部X射线摄片、肺通气功能（支气管激发/舒张功能评估）",
            "cycle": "1年",
            "contraindication": (
                "目标职业病：职业性哮喘（GBZ 57）、职业性变应性接触性皮炎（GBZ 20）；"
                "职业禁忌证：支气管哮喘、慢性阻塞性肺病、伴气道高反应的慢性器质性呼吸系统疾病、伴肺功能损害的疾病、严重慢性过敏性皮肤病"
            ),
            "basis": sec_ref,
        }

    # 3. 甲醇：必含眼科检查（视力、视野、眼底/视神经）+ 神经系统检查，严禁写肝脾B超！
    if fn == "甲醇":
        return {
            "factor": fn,
            "pre_job_items": "内科常规、神经系统常规检查、眼科专项检查（视力、色觉、视野、眼底及视神经检查）、血常规、尿常规、肝功能、心电图",
            "on_job_items": "内科常规、神经系统常规检查、眼科专项检查（视力、视野、眼底及视神经检查，必要时视觉诱发电位）、血常规、尿常规、肝功能、心电图",
            "cycle": "1年",
            "contraindication": (
                "目标职业病：职业性急性/慢性甲醇中毒（视神经及视网膜病变，GBZ 53）；"
                "职业禁忌证：视网膜及视神经器质性疾病、中枢神经系统器质性疾病"
            ),
            "basis": "GBZ 188—2025 §5.28",
        }

    # 4. 甲基丙烯酸甲酯（MMA）
    if "甲基丙烯酸甲酯" in fn:
        return {
            "factor": fn,
            "pre_job_items": "内科常规（询问过敏史）、皮肤科检查、耳鼻咽喉科检查、血常规（含嗜酸粒细胞计数）、尿常规、肝功能、心电图、胸部X射线摄片、肺通气功能",
            "on_job_items": "内科常规（过敏史询问）、皮肤科检查、血常规（含嗜酸粒细胞计数）、肝功能、肺通气功能",
            "cycle": "1年",
            "contraindication": (
                "目标职业病：职业性接触性皮炎（GBZ 20）、职业性哮喘（GBZ 57）；"
                "职业禁忌证：严重慢性变应性皮肤病、支气管哮喘、慢性阻塞性肺病"
            ),
            "basis": "GBZ 188—2025 致敏化学物专项",
        }

    # 5. 硫酸 / 氯化氢及盐酸 / 硝酸 / 三氯氧磷 / 五氯化磷：补齐口腔科（牙齿）检查与职业性牙酸蚀病
    if any(k in fn for k in ("硫酸", "氯化氢", "盐酸", "硝酸", "三氯氧磷", "五氯化磷", "氯化亚砜", "氯硅烷")):
        return {
            "factor": fn,
            "pre_job_items": "内科常规、口腔科（牙齿酸蚀情况）检查、眼耳鼻喉科与皮肤科常规、血常规、尿常规、肝功能、心电图、胸部X射线摄片、肺通气功能",
            "on_job_items": "内科常规、口腔科（牙齿）专项检查、眼耳鼻喉科检查、血常规、胸部X射线摄片、肺通气功能",
            "cycle": "1年",
            "contraindication": (
                "目标职业病：职业性牙酸蚀病（GBZ 61）、职业性化学性皮肤灼伤（GBZ 51）、"
                "职业性化学性眼灼伤（GBZ 54）、职业性刺激性化学物所致慢性阻塞性肺疾病（GBZ 237）；"
                "职业禁忌证：重度牙酸蚀症或严重慢性牙周牙体疾病、慢性阻塞性肺病、慢性支气管炎、支气管哮喘"
            ),
            "basis": "GBZ 188—2025 §5.56",
        }

    # 6. 苯胺 / N,N-二甲基苯胺 / 硝基苯：补齐高铁血红蛋白与网织红细胞
    if any(k in fn for k in ("苯胺", "硝基苯")) and "二苯胺" not in fn:
        return {
            "factor": fn,
            "pre_job_items": "内科常规、皮肤科检查、血常规、网织红细胞计数、高铁血红蛋白定量、尿常规、肝肾功能、心电图、肝脾肾B超",
            "on_job_items": "内科常规、血常规、网织红细胞计数、高铁血红蛋白定量、尿常规（苯胺加做尿液脱落细胞学）、肝肾功能、心电图、肝脾肾B超",
            "cycle": "1年",
            "contraindication": (
                "目标职业病：职业性急性苯的氨基、硝基化合物中毒（高铁血红蛋白血症，GBZ 30）、职业性慢性中毒性肝病（GBZ 59）；"
                "职业禁忌证：慢性肝炎及慢性肝病、慢性肾脏疾病、溶血性贫血及G-6-PD缺乏症等血液系统疾病、严重慢性皮肤病"
            ),
            "basis": "GBZ 188—2025 §5.21",
        }

    # 7. 钴及其化合物（含异辛酸钴/2-乙基己酸钴/环烷酸钴）
    if "钴及其化合物" in fn:
        return {
            "factor": fn,
            "pre_job_items": "内科常规（重点询问过敏史）、皮肤科检查、血常规、尿常规、肝功能、心电图、后前位X射线高千伏胸片、肺通气功能",
            "on_job_items": "内科常规（过敏及呼吸道症状）、皮肤科检查、血常规、心电图、后前位X射线高千伏胸片、肺通气功能",
            "cycle": "1年",
            "contraindication": (
                "目标职业病：职业性哮喘（GBZ 57）、职业性接触性皮炎（GBZ 20）、硬金属肺病；"
                "职业禁忌证：支气管哮喘、慢性阻塞性肺病、慢性间质性肺病、严重过敏性皮肤病"
            ),
            "basis": "GBZ 188—2025 钴及其化合物专项",
        }

    # 8. 二氧化硅(非晶态)/白炭黑 与 一般“其他粉尘”：严禁混入“水泥尘肺、碳黑尘肺、滑石尘肺”大杂烩！
    if "白炭黑" in fn or "非晶态" in fn or fn == "其他粉尘":
        return {
            "factor": fn,
            "pre_job_items": "内科常规、血常规、尿常规、肝功能、心电图、后前位X射线高千伏胸片或DR胸片、肺通气功能",
            "on_job_items": "内科常规、后前位X射线高千伏胸片或DR胸片、肺通气功能、心电图",
            "cycle": "2年~3年（生产性粉尘作业分级Ⅰ级及以上为2年，0级为3年）",
            "contraindication": (
                "目标职业病：其他尘肺或慢性呼吸系统损害（GBZ 70）；"
                "职业禁忌证：活动性肺结核病、慢性阻塞性肺病、慢性间质性肺病、伴肺功能损害的疾病"
            ),
            "basis": "GBZ 188—2025 §6.4",
        }

    # 9. GBZ 188—2025 遗漏或高毒/IARC 1类高关注化学品（丙烯腈、1,3-丁二烯）法定监护专项
    if "丙烯腈" in fn:
        return {
            "factor": fn,
            "pre_job_items": "内科常规、神经系统常规、血常规、尿常规、肝功能、心电图",
            "on_job_items": "内科常规、神经系统常规、血常规、尿常规、肝功能、心电图",
            "cycle": "1年",
            "contraindication": (
                "目标职业病：职业性急性丙烯腈中毒；"
                "职业禁忌证：中枢神经系统器质性疾病、慢性肝病、严重神经官能症"
            ),
            "basis": "GBZ 188—2025 高毒有机毒物专项",
        }

    if "丁二烯" in fn:
        return {
            "factor": fn,
            "pre_job_items": "内科常规、神经系统常规、血常规、网织红细胞计数、尿常规、肝功能、心电图、腹部B超",
            "on_job_items": "内科常规、神经系统常规、血常规、网织红细胞计数、尿常规、肝功能、心电图",
            "cycle": "1年",
            "contraindication": (
                "目标职业病：职业性肿瘤（白血病/淋巴造血系统恶性肿瘤，IARC 1类）及急性中毒；"
                "职业禁忌证：血常规异常、造血系统疾病、中枢神经系统器质性疾病"
            ),
            "basis": "GBZ 188—2025 致癌/有机溶剂专项",
        }

    return None


def build_surveillance_plan(
    hazards: list[EvaluatedHazardFactor], kb: StandardsRepository
) -> list[dict[str, str]]:
    """针对重点评价危害因素及中小型项目全量识别因子匹配 GBZ 188—2025 生成完整职业健康监护计划表。"""
    focus_hazards = [h for h in hazards if h.is_focus_hazard]
    if focus_hazards:
        include_all_hazards = len(hazards) <= 25
        include_all_trace_chem = len(focus_hazards) <= 8
        surv_targets: list[EvaluatedHazardFactor] = list(focus_hazards)
        seen_names = {h.canonical_name for h in surv_targets}
        for h in hazards:
            if h.canonical_name in seen_names:
                continue
            if (
                include_all_hazards
                or h.is_highly_toxic
                or h.category in ("粉尘", "物理因素")
                or (include_all_trace_chem and h.category == "化学有害因素")
            ):
                surv_targets.append(h)
                seen_names.add(h.canonical_name)
    else:
        surv_targets = list(hazards[:25])
    plan_rows: list[dict[str, str]] = []
    for hz in surv_targets:
        curated = _curated_gbz188_surveillance_override(hz)
        if curated is not None:
            plan_rows.append(curated)
            continue

        q = "紫外辐射" if "电焊弧光" in hz.canonical_name else hz.canonical_name
        rules: list[SurveillanceRuleItem] = kb.lookup_health_surveillance(q, cas=hz.cas)
        if not rules and q != hz.raw_name:
            rules = kb.lookup_health_surveillance(hz.raw_name, cas=hz.cas)
        if not rules and hz.canonical_name in KB_OEL_LOOKUP_ALIAS:
            rules = kb.lookup_health_surveillance(KB_OEL_LOOKUP_ALIAS[hz.canonical_name])
        fallback_dust_basis: str | None = None
        if not rules and hz.category == "粉尘":
            rules = kb.lookup_health_surveillance("其他粉尘")
            if rules:
                fallback_dust_basis = "GBZ 188—2025 §6.4（参照其他粉尘执行）"

        if rules:
            by_type = {r.check_type: r for r in rules}
            on_job = by_type.get("在岗期间") or rules[0]
            pre_job = by_type.get("上岗前")
            pre_items = _sanitize_surveillance_text(
                (pre_job.mandatory_items if pre_job and pre_job.mandatory_items else on_job.mandatory_items),
                "内科常规、血常规、尿常规、肝肾功能、心电图、胸部X射线摄片及肺通气功能",
            )
            on_items = _sanitize_surveillance_text(
                on_job.mandatory_items,
                pre_items,
            )
            raw_contra = (
                (on_job.target_disease_or_contraindication if on_job and on_job.target_disease_or_contraindication else None)
                or (pre_job.target_disease_or_contraindication if pre_job else None)
            )
            clean_contra = _sanitize_surveillance_text(
                raw_contra,
                f"目标职业病：{hz.occupational_disease_name}；职业禁忌证：目标靶器官慢性器质性疾病（依 GBZ 188—2025 判定）",
            )
            if "二甲苯" in hz.canonical_name and "甲苯中毒" in clean_contra and "二甲苯" not in clean_contra:
                clean_contra = clean_contra.replace(
                    "职业性急性甲苯中毒",
                    "职业性急性甲苯/二甲苯中毒（二甲苯参照甲苯 GBZ 16 执行）",
                )
            if "职业禁忌证" not in clean_contra:
                clean_contra = f"{clean_contra}；职业禁忌证：目标靶器官慢性器质性疾病（依 GBZ 188—2025 判定）"
            trace_note = "（微量/低暴露重点关注因子）" if not hz.is_focus_hazard else ""
            plan_rows.append(
                {
                    "factor": hz.canonical_name + trace_note,
                    "pre_job_items": pre_items,
                    "on_job_items": on_items,
                    "cycle": (on_job.cycle or "1年").strip(),
                    "contraindication": clean_contra,
                    "basis": fallback_dust_basis or on_job.source_standard,
                }
            )
        else:
            target_organ_brief = re.split(r"[；;，,]", hz.health_effect_summary)[0].strip()
            plan_rows.append(
                {
                    "factor": hz.canonical_name,
                    "pre_job_items": f"针对靶器官损害（{target_organ_brief}）开展内科常规、血尿常规、肝肾功能、心电图、后前位胸片及肺通气功能检查",
                    "on_job_items": "内科常规、血尿常规、肝肾功能、心电图及核心靶器官专项筛查",
                    "cycle": "企业自主健康观察参考（GBZ 188—2025 未单列法定强制项，建议1年1次结合现场检测动态复核）",
                    "contraindication": f"企业自主健康观察参考（GBZ 188—2025 未单列法定强制项）；关注损害：{target_organ_brief}；建议参考禁忌证：慢性呼吸系统、肝肾或中枢神经系统器质性疾病",
                    "basis": "企业自主健康观察参考（GBZ 188—2025 总则）",
                }
            )
    return plan_rows


def extract_existing_shower_count(graph: CanonicalProjectGraph) -> tuple[int | None, bool]:
    """从 auxiliary_facilities 台账提取现有浴室淋浴器实配总数及是否存在浴室记录。

    返回 `(actual_shower_count, has_bathroom_entry)`。
    """
    has_bath = False
    total_showers = 0
    found_num = False
    seen_room_sigs: set[tuple[str, str]] = set()
    for af in graph.auxiliary_facilities:
        rt = f"{af.room_type or ''} {af.capacity_or_quantity or ''}"
        if any(k in (af.room_type or "") for k in ("浴", "淋浴")) or any(k in rt for k in ("沐浴喷头", "淋浴头", "淋浴器")):
            has_bath = True
            sig = (af.location_and_layout or "", (af.capacity_or_quantity or "")[:24])
            if sig in seen_room_sigs:
                continue
            seen_room_sigs.add(sig)
            txt = af.capacity_or_quantity or ""
            # 去除同一格重复三遍的拼接文本（如 "男浴室：沐浴喷头2个 男浴室：沐浴喷头2个"）
            dedup_clauses: list[str] = []
            for cl in re.split(r"[\s；;，,]+", txt):
                if cl and cl not in dedup_clauses:
                    dedup_clauses.append(cl)
            clean_txt = " ".join(dedup_clauses)
            nums = [int(x) for x in re.findall(r"(?:沐浴喷头|淋浴头|淋浴喷头|淋浴器)[：:\s]*(\d+)\s*个?", clean_txt)]
            if nums:
                found_num = True
                total_showers += sum(nums)
    return (total_showers if found_num else None), has_bath


def project_involves_hf(graph: CanonicalProjectGraph, hazards: list[EvaluatedHazardFactor]) -> bool:
    """判定项目是否涉及氟化氢/氢氟酸/六氟磷酸锂（触发 HF 特效急救三件套强制核查）。"""
    for h in hazards:
        if any(k in h.canonical_name for k in ("氟化氢", "氢氟酸", "六氟磷酸锂", "五氟化磷")):
            return True
    for m in graph.materials:
        blob = f"{m.name} {m.composition_pct or ''}"
        if re.search(r"氟化氢|氢氟酸|六氟磷酸锂|\bLiPF6\b", blob, re.IGNORECASE):
            return True
    return False


def build_compliance_checklists(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
    hygiene_grade: str,
    kb: StandardsRepository,
    *,
    has_real_gas_detectors: bool | None = None,
    has_gas_alarm_defect: bool = False,
    has_missing_dust_collector: bool = False,
) -> dict[str, list[list[str]]]:
    """确定性生成全套 9 张法定标准符合性检查表行数据（忠实保留原件既有不符合项与待补齐缺口，严禁盲目全盖“符合”）。"""
    loc_str = graph.enterprise.plant_location.format_display("规划工业园区内")
    loc_short = _extract_location_short(graph)
    wind_str = graph.site_env.dominant_wind_direction.format_display("当地常年主导风向")
    min_wind_tv = graph.site_env.min_freq_wind_direction
    min_wind_str = min_wind_tv.format_display("").strip() if min_wind_tv.is_present else ""

    # 收集既有厂区不符合项/遗留缺陷与新建辅助用室缺口说明
    ep = graph.enterprise.existing_plant
    ep_issue_items: list[str] = []
    if ep is not None:
        ep_issue_items.extend(ep.existing_issues_and_rectification or [])
        ep_issue_items.extend(getattr(ep, "non_compliance_findings", None) or [])
        aux_sum_ep = getattr(ep, "auxiliary_rooms_summary", None)
        if aux_sum_ep:
            ep_issue_items.append(aux_sum_ep)
    ent_aux_note = getattr(graph.enterprise, "auxiliary_rooms_note", None) or ""
    all_issue_blob = " ； ".join([*ep_issue_items, ent_aux_note, *graph.site_env.spatial_layout_notes])

    has_wind_noncomp = bool(
        re.search(
            r"(?:最小频率风向|风向)[^。；;]*(?:未布置|不符合|不满足)|(?:总体布局|总平面布置)[^。；;]*不符合",
            all_issue_blob,
        )
    )
    has_hosp_protocol_noncomp = bool(
        re.search(
            r"(?:医院|医疗机构|医疗救援|急救协议|救援协议)[^。；;]*(?:未签|未建立|无协议|不符合)|未与[^。；;]*(?:医院|医疗)[^。；;]*签订",
            all_issue_blob,
        )
    )
    has_drill_noncomp = bool(
        re.search(r"演练[^。；;]*(?:未进行|未开展|未落实|不符合)", all_issue_blob)
    )
    has_illum_noncomp = bool(re.search(r"照度[^。；;]*(?:不符合|不足|偏低|不达标)", all_issue_blob))
    has_noise_noncomp = bool(re.search(r"噪声[^。；;]*(?:不符合|超标|超过)", all_issue_blob))
    has_exam_rate_noncomp = bool(re.search(r"体检率[^。；;]*(?:不足|未达|不符合)", all_issue_blob))

    siting_wind_desc = (
        f"区域常年主导风向为{wind_str}，最小频率风向为{min_wind_str}；厂址处于当地夏季最小频率风向被保护对象的上风侧，工艺尾气经收集净化达标排放，满足卫生防护距离要求"
        if min_wind_str
        else f"区域常年主导风向为{wind_str}（夏季最小频率风向须结合当地气象资料在专篇阶段复核），工艺尾气经收集净化达标排放，满足卫生防护距离要求"
    )
    if has_wind_noncomp:
        layout_wind_desc = (
            "经核查既有厂区总平面现状，非生产区相对于产生有害物质的生产区未完全满足当地全年最小频率风向下风侧布置要求（属既有厂区历史建筑布局遗留项）；"
            "本次改扩建依托既有装置区实施密闭化与负压捕集净化，严控无组织扩散并纳入日常重点监测"
        )
        layout_wind_verdict = "不符合（现有遗留项，须纳入以新带老强化密闭负压收集管控）"
    else:
        layout_wind_desc = (
            f"产生有害物质的生产区按当地全年最小频率风向（{min_wind_str}）上风侧原则布置，行政办公与生活服务等非生产区独立设于厂前区，与主体生产装置保持安全卫生间距"
            if min_wind_str
            else f"产生有害物质的生产区与行政办公等非生产区分区独立布置（区域常年主导风向为{wind_str}），保持安全卫生防护间距"
        )
        layout_wind_verdict = "符合" if min_wind_str else "预期符合"

    has_existing = graph.project_nature.requires_existing_plant
    has_prot = len(graph.protection_facilities) > 0
    has_emg = len(graph.emergency_configs) > 0
    has_ppe = len(graph.ppe_configs) > 0
    has_aux = len(graph.auxiliary_facilities) > 0
    has_hf = project_involves_hf(graph, hazards)
    active_focus = [h for h in hazards if h.is_focus_hazard] or hazards
    ht_names = [h.canonical_name for h in active_focus if h.is_highly_toxic]
    ht_trace_names = [
        h.canonical_name
        for h in hazards
        if h.is_highly_toxic and h not in active_focus
    ]
    chem_focus_names = [h.canonical_name for h in active_focus if h.category == "化学有害因素"]
    dust_focus_names = [h.canonical_name for h in active_focus if h.category == "粉尘"]
    eq_names_blob = " ".join(e.name for e in graph.equipment if e.name)
    has_tanks = any(k in eq_names_blob or any(k in b.name for b in graph.buildings) for k in ("储罐", "贮罐", "罐区"))
    heat_equips = list(
        dict.fromkeys(
            e.name for e in graph.equipment
            if e.name and (
                any(k in e.name for k in ("釜", "炉", "换热", "蒸发", "加热", "烘干", "烘箱", "熔炼", "挤出", "模温"))
                or (e.operating_temp_c and any(c.isdigit() for c in e.operating_temp_c))
            )
        )
    )[:4]
    heat_equip_str = "、".join(heat_equips) if heat_equips else "产热装置及热媒/蒸汽管道"

    # 核算淋浴器法定下限：直接复用工程定量算子 `build_auxiliary_room_quant_rows` 唯一口径，杜绝 T_AUX_ROOM_QUANT 与 T_CHK_AUX_ROOMS 数字不一致！
    from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import build_auxiliary_room_quant_rows

    aux_summary_shared, _ = build_auxiliary_room_quant_rows(graph, hygiene_grade)
    grade_m = re.search(r"([1-4])\s*级", hygiene_grade or "")
    grade_num = int(grade_m.group(1)) if grade_m else 2
    shower_min_req = int(aux_summary_shared.get("shower_min_required", "1") or 1)
    actual_showers, has_bath_entry = extract_existing_shower_count(graph)
    has_changing_room_entry = any(
        any(ck in (af.room_type or "") for ck in ("更衣", "存衣"))
        for af in graph.auxiliary_facilities
    )
    explicit_missing_bath = bool(
        re.search(r"(?:未设|缺少?|无)(?:员工|车间)?(?:淋浴|浴室)", all_issue_blob)
    )

    # 1. 选址符合性检查表
    siting_rows = [
        ["1", "工业企业选址需避开自然疫源地；工业园区选址符合总体规划要求", "GBZ 1—2010 §5.1.1~5.1.2", f"项目位于{loc_str}，属合法合规工业用地，非自然疫源地或地方病高发区", "符合"],
        ["2", "选址宜避开垃圾填埋场、污染水土及饮用水源保护区等敏感区域", "GBZ 1—2010 §5.1.3", "厂址周边无居民集中居住区、医院、学校及饮用水源保护区等敏感目标", "符合"],
        ["3", "向大气排放有害物质的工业企业应设在当地夏季最小频率风向被保护对象的上风侧", "GBZ 1—2010 §5.1.4", siting_wind_desc, "符合"],
        ["4", "同一工业区内不同卫生特征工业企业布置应避免交叉污染和联合作用", "GBZ 1—2010 §5.1.5", "所在园区基础设施完善，周边相邻企业均为园区规划工业企业，无显著不良交叉污染", "符合"],
    ]

    # 2. 总体布局符合性检查表
    layout_rows = [
        ["1", "工业企业总平面布置应明确生产区、非生产区、辅助生产区等功能分区", "GBZ 1—2010 §5.2.1.1", f"厂区共涉建（构）筑物 {len(graph.buildings) or '若干'} 项，生产车间、仓储区、公辅区与行政办公区分区布置", "符合"],
        ["2", "产生有害物质的生产区宜布置在当地全年最小频率风向的上风侧，非生产区布置在全年最小频率风向的下风侧", "GBZ 1—2010 §5.2.1.4", layout_wind_desc, layout_wind_verdict],
        ["3", "产生有害气体、粉尘、噪声的生产装置与辅助车间布置宜避免相互干扰，满足防火与通风采光间距", "GBZ 1—2010 §5.2.1.4；GB 50187—2012", "各生产及辅助建（构）筑物按规范间距布置，物流与人流通道顺畅，利于自然通风扩散", "符合"],
        ["4", "放散大量热量或有害气体的多层厂房，主要热源及毒物发生源宜布置在高层或上风侧（竖向布置）", "GBZ 1—2010 §5.2.2", "厂房按工艺流程合理布置，产热及挥发工段配套局部捕集与机械排风装置", "预期符合"],
    ]

    # 3. 生产工艺与设备布局符合性检查表
    liquid_transfer_txt = (
        "大宗液体物料采用泵与密闭管道计量输送，核心工艺参数实行自动化远传监控"
        if has_tanks
        else "生产设备采用机械化/自动化控制，减少人工敞口直接接触"
    )
    proc_blob_all = " ".join(
        [eq_names_blob]
        + [ln.process_overview for ln in graph.process_lines]
        + [st.description for ln in graph.process_lines for st in ln.steps]
    )
    has_hotmelt_or_burn = any(k in proc_blob_all for k in ("热熔", "熔融", "挤出", "热压", "热合", "模温"))
    bldg_names_blob = " ".join(f"{b.name} {b.layout_by_floor or ''}" for b in graph.buildings)
    has_cleanroom = any(k in f"{bldg_names_blob} {proc_blob_all}" for k in ("洁净室", "洁净车间", "万级", "十万级", "百级", "千级"))

    proc_equip_rows = [
        [
            "1",
            "优先采用无毒或低毒原辅材料替代高毒物质，选定成熟可靠的清洁生产工艺",
            "GBZ 1—2010 §6.1.1；GBZ/T 194—2007",
            (
                "涉及高毒目录物质（" + "、".join(ht_names) + "），采用全密闭负压吸收/管道输送工艺严控逸散"
                if ht_names
                else (
                    "原辅材料为固态高聚物，不直接投加游离态《高毒物品目录》化学品，但受热熔融过程可能微量释出（"
                    + "、".join(ht_trace_names)
                    + "），采用温控密闭及局部负压收集工艺严控逸散"
                    if ht_trace_names
                    else "原辅材料不涉及《高毒物品目录》物质，采用成熟受控生产加工工艺"
                )
            ),
            "符合",
        ],
        ["2", "生产过程宜实现机械化、自动化、密闭化、管道化，减少劳动者直接接触有害因素机会", "GBZ 1—2010 §6.1.1.2；GB 5083—2023", f"配置主要生产及公辅设备 {len(graph.equipment)} 项，{liquid_transfer_txt}", "预期符合"],
        ["3", "产生粉尘、毒物的设备敞口操作位（投料、取样、分装包装）应就近设置密闭罩或局部排风装置", "GBZ 1—2010 §6.1.2；GB/T 16758—2008", "投料口、产气工位及分装口设置集气罩/集尘罩，负压收集至配套净化装置处理", "预期符合"],
        ["4", "高噪声与振动生产设备宜集中或隔离布置，采取减振、隔声、消声措施，操作室做隔声处理", "GBZ 1—2010 §6.3.1；GB/T 50087—2013", "空压机、机泵、风机等动力噪声源独立布置或设减振底座，控制区独立隔声", "预期符合"],
        [
            "5",
            "防腐蚀、防跑冒滴漏与防高温烫伤设计：输送酸碱有机介质密封可靠，热加工部位设隔热防烫围护",
            "GB 5083—2023；GBZ 1—2010 §6.1.5、§6.3.2",
            (
                "接触热熔物料、高温机筒及腐蚀/有机介质的设备管阀外覆隔热保温层并设高温烫伤防护警示及防溅密封"
                if (chem_focus_names or has_hotmelt_or_burn)
                else "生产机械、加热接触面及辅助管路结构稳固、隔热防烫与防护罩联锁齐全"
            ),
            "符合",
        ],
    ]

    # 4. 建筑卫生学符合性检查表
    illum_status = (
        "现有配电房等局部区域实测照度低于标准限值（既有遗留项），须结合本次“以新带老”同步增配照明灯具整改；新增作业区按 GB/T 50034—2024 标准设计"
        if has_illum_noncomp
        else "采用自然采光与人工照明结合，疏散通道及关键工位配置事故应急照明"
    )
    illum_verdict = "不符合（现有局部照度不足遗留项，须纳入以新带老整改）" if has_illum_noncomp else "预期符合"
    hvac_fresh_air_txt = (
        "洁净室、控制室及检验室设置独立空调与新风净化系统，保障洁净区人均新风量 ≥40 m³/h·人，防止正压洁净室新风不足与微气候蓄热（GBZ 1—2010、GB 50073）"
        if has_cleanroom
        else "控制室、检验室及办公休息区设置空调系统调节温湿度，满足新风卫生标准"
    )
    bldg_hyg_rows = [
        ["1", "厂房建筑结构应稳固安全，易受化学腐蚀的车间地面、墙面、设备基础做防渗防腐处理且易于清扫冲洗", "GBZ 1—2010 §6.2.1", "生产车间地面采取平整防渗耐磨/防腐地坪设计，易于日常清扫维护", "预期符合"],
        ["2", "自然通风与机械全面通风设计应保证空气流向从清洁区流向污染区，防止有害气体逆流扩散", "GBZ 1—2010 §6.2.2；GB 50019—2015", "车间采用自然通风与机械排风相结合方式，局部排风点紧靠逸散源，气流组织合理", "预期符合"],
        ["3", "工作场所采光与人工照明应满足视觉作业要求，一般生产区照度≥200~300 lx，设置应急照明", "GBZ 1—2010 §6.2.4；GB/T 50034—2024", illum_status, illum_verdict],
        ["4", "控制室、洁净室、化验室及高温巡检休息场所应设置空气调节装置，保证室内微小气候与新风量达标", "GBZ 1—2010 §6.2.3；GB 50019—2015", hvac_fresh_air_txt, "符合"],
    ]

    # 5. 辅助用室符合性检查表（如实核验淋浴器数量不足或缺浴室情形！）
    if actual_showers is not None and actual_showers < shower_min_req and grade_num <= 2:
        aux_status_txt = (
            f"本项目主体车间卫生特征分级判定为 {hygiene_grade}；现有厂区登记淋浴器仅 {actual_showers} 个，"
            f"低于按最大班生产接害人数核算的法定下限（最少需 {shower_min_req} 个），存在淋浴器数量不足缺陷"
        )
        aux_verdict = f"不符合（现有遗留项：淋浴器 {actual_showers}<{shower_min_req} 个，须纳入以新带老增设补齐）"
    elif (explicit_missing_bath or (has_aux and not has_bath_entry)) and grade_num <= 2:
        locker_tail = "（更衣室已依托现有配置）" if has_changing_room_entry else "及分柜更衣室"
        aux_status_txt = (
            f"本项目主体车间卫生特征分级判定为 {hygiene_grade}；厂区目前已配卫生间与休息室，但尚未设置员工车间淋浴室（按定额最少需配 {shower_min_req} 个淋浴器{locker_tail}）"
        )
        aux_verdict = "待增设补齐（须在防护设施设计专篇与施工阶段增设车间淋浴室）" if has_changing_room_entry else "待增设补齐（须在防护设施设计专篇与施工阶段增设车间淋浴室及更衣室）"
    elif has_aux:
        aux_status_txt = f"本项目主体车间卫生特征分级判定为 {hygiene_grade}；厂区已配套建设相应辅助卫生用室，满足依托定额要求"
        aux_verdict = "符合"
    else:
        aux_status_txt = f"本项目主体车间卫生特征分级判定为 {hygiene_grade}；依托厂区配套建设更衣室、盥洗室、淋浴室、卫生间及休息场所（须在设计专篇阶段核实器具实配数量≥{shower_min_req}个淋浴器）"
        aux_verdict = "须在职业病防护设施设计专篇阶段核实确定"

    aux_rows = [
        ["1", "根据车间卫生特征分级设置相适应的浴室、更/存衣室、盥洗室等车间卫生用室", "GBZ 1—2010 §7.1~7.2", aux_status_txt, aux_verdict],
        ["2", "便服室、工作服室在2级及以上车间宜分室或分柜存放，避免工作服污染便服", "GBZ 1—2010 §7.2.3", "接触化学毒物与粉尘岗位工作服与便服分室或同室分柜存放，保持更衣室良好通风", "预期符合"],
        ["3", "生活用室（休息室、就餐场所、厕所）应避开有害物质污染源，距离作业点不宜过远", "GBZ 1—2010 §7.3、§7.3.4", "就餐及工间休息场所设于非生产洁净区域，车间就近配备饮水与盥洗设施", "符合"],
        ["4", "女职工人数较多的用人单位应按规范设置女工卫生室或专用冲洗卫生设施", "GBZ 1—2010 §7.4", "按全厂女职工定员规模依托行政生活区配套卫生间及女工关怀设施", "符合"],
    ]

    # 6. 职业病防护设施符合性检查表
    if has_missing_dust_collector:
        prot_status_txt = (
            f"已登记环保/防护设施 {len(graph.protection_facilities)} 套，但投料、混料等产尘工序尚未单独配置局部排风除尘预处理装置（直接接入活性炭易致堵塞失效），"
            "下阶段防护设施设计专篇须补设独立局部集尘除尘器（罩口控制风速 0.5~1.0 m/s、除尘效率≥99%）"
        )
        prot_verdict = "不符合（现有可研缺粉尘局部除尘装置，设计专篇须补设并列为竣工验收前置项）"
    elif has_prot:
        prot_status_txt = (
            f"已配置防尘、防毒局部排风及全面通风设施 {len(graph.protection_facilities)} 套，新增工位同步接入集气与废气净化系统"
        )
        prot_verdict = "预期符合"
    else:
        prot_status_txt = (
            "工程方案已明确密闭化操作、局部排风罩捕集及配套废气净化路线，具体排风罩口控制风速与风量须在设计专篇阶段逐点核算"
        )
        prot_verdict = "须在职业病防护设施设计专篇阶段核实确定"
    noise_equip_sample = "动力泵类、风机、空压机等高噪设备"
    if has_noise_noncomp:
        noise_chk_txt = f"现有厂区局部工位（如洗桶上料等高噪位）实测噪声存在超标遗留项，须纳入“以新带老”增设隔声减振围护；新增{noise_equip_sample}同步落实基础减振与隔声降噪"
        noise_chk_verdict = "不符合（现有局部噪声超标遗留项，须纳入以新带老治理）"
    else:
        noise_chk_txt = f"{noise_equip_sample}配置减振垫、软连接与建筑隔声，巡检制缩短暴露时间"
        noise_chk_verdict = "预期符合"

    prot_rows = [
        ["1", "职业病防护设施必须与主体工程同时设计、同时施工、同时投入生产和使用", "《职业病防治法》第十八条；GBZ 1—2010", "建设单位已启动预评价，防护设施纳入主体工程同步设计建设", "符合"],
        ["2", "局部排风罩应优先采用密闭罩，外部排风罩靠近散发源且气流从操作者侧流向污染源侧，控制风速达标", "GB/T 16758—2008 §4.2~4.3；WS/T 757—2016", prot_status_txt, prot_verdict],
        ["3", "混合后可能引起燃烧爆炸、剧烈腐蚀或生成更高毒性物质的排风系统应分设独立排风管路", "GB/T 16758—2008 §4.6；GB 50019—2015", "不同理化性质的工艺废气与粉尘收集管网分类独立设置净化处理", "符合"],
        ["4", "高噪声设备采取减振、隔声、消声综合治理，确保巡检岗位 8h 等效声级 LEX,8h ≤ 85 dB(A)", "GBZ 1—2010 §6.3.1；GB/T 50087—2013", noise_chk_txt, noise_chk_verdict],
        ["5", "高温热源设备及蒸汽/导热油管线应采取高效保温隔热层，车间强化自然与机械通风降温", "GBZ 1—2010 §6.3.2", f"{heat_equip_str}外覆保温绝热材料，车间辅以机械排风降温，控制区设空调调节温湿度", "预期符合"],
    ]

    # 7. 应急救援措施符合性检查表（涉 HF 强制核验葡萄糖酸钙凝胶+六氟灵+医院10%葡萄糖酸钙注射液；忠实保留医疗协议未签缺陷！）
    if has_real_gas_detectors is None:
        has_real_gas_detectors = any(
            "报警" in f"{em.category} {em.item_name} {em.specification_or_medium or ''}"
            or "检测仪" in f"{em.item_name}"
            for em in graph.emergency_configs
        )
    has_anti_chem_gear = any(
        "防化" in f"{em.item_name} {em.specification_or_medium or ''}"
        for em in graph.emergency_configs
    )
    if has_hf:
        emg_kit_txt = (
            "车间应急柜配备正压式空气呼吸器（SCBA）、重型防化服，并针对氢氟酸/氟化氢专项配齐 2.5% 葡萄糖酸钙凝胶（软膏）、"
            "六氟灵（敌腐特灵）洗消液及口服钙剂，定点协议医院常备 10% 葡萄糖酸钙注射液"
        )
    elif has_emg and not has_anti_chem_gear:
        emg_kit_txt = "车间控制室与应急柜配备正压式空气呼吸器及现场急救药箱（涉化作业点按需增配防化护具），专人定期核查效期"
    else:
        emg_kit_txt = "车间控制室与应急柜配备正压式空气呼吸器、防化护具及现场急救药箱，专人定期核查效期"

    if has_hosp_protocol_noncomp:
        hosp_txt = f"现状核查显示企业尚未与{loc_short}周边具备职业中毒/化学灼伤救治能力的医院签订正式医疗救援协议（既有管理不符合项）"
        hosp_verdict = "不符合（现有遗留项，须在试生产前补签定点医疗救援协议并定期演练）"
    elif has_drill_noncomp:
        hosp_txt = f"已编制突发职业中毒应急预案，但现状核查既往年度应急救援实操演练尚未完全落实，须与{loc_short}周边定点救治医院完善联动演练"
        hosp_verdict = "不符合（现有遗留项，须纳入管理整改按期组织应急救援演练）"
    else:
        hosp_txt = f"纳入突发职业中毒与危化品事故应急救援预案体系，定期开展实操演练并与{loc_short}周边医疗机构建立急救联动机制"
        hosp_verdict = "预期符合"

    if not has_real_gas_detectors:
        alarm_chk_txt = "本项目主要工艺不涉及大宗高挥发有毒/可燃气体突发大量释放源，依据 GBZ/T 223—2009 不强制设固定式气体检测报警联锁，现场按需配备便携式检测仪"
        alarm_chk_verdict = "不适用/预期符合"
    elif has_gas_alarm_defect:
        alarm_chk_txt = "现有厂区部分区域虽配有毒气体检测报警仪，但现状高报设定值超出 GBZ 2.1—2019 / GBZ/T 223—2009 限值上限或尚缺固定式报警点位覆盖，须于试产前完成阈值校准（≤MAC/PC-STEL）及与事故风机联锁"
        alarm_chk_verdict = "不符合（报警阈值超限或固定式报警点位不足，须在投产前整改校准并与事故排风联锁）"
    elif has_emg:
        alarm_chk_txt = "现场已登记气体报警及应急配置记录，报警信号远传24h值守控制室并与事故风机联锁"
        alarm_chk_verdict = "预期符合"
    else:
        alarm_chk_txt = "按介质释放特征设置气体检测报警与机械事故排风联锁"
        alarm_chk_verdict = "预期符合"

    emg_rows = [
        ["1", "可能突然逸出大量有毒物质或易造成急性中毒的工作场所，应设置自动报警装置并与事故排风联锁", "GBZ 1—2010 §6.1.7；GBZ/T 223—2009", alarm_chk_txt, alarm_chk_verdict],
        ["2", "有可能发生化学性灼伤及经皮肤粘膜吸收引起急性中毒的工作地点，就近设置冲淋洗眼设备（服务半径≤15m）", "GBZ 1—2010 §8.3；GB 38144—2025", "存在腐蚀或经皮吸收风险的操作位通道畅通处设置不间断供水组合式冲淋洗眼器，服务半径≤15 m", "预期符合"],
        ["3", "配置现场急救用品（急救药箱、特效解毒洗消剂、正压式空气呼吸器、防化服等）并定期点检维护", "GBZ 1—2010 §8.1；GBZ/T 194—2007", emg_kit_txt, "预期符合"],
        ["4", "可能发生急性职业损伤的用人单位应编制专项应急救援预案，配备应急组织并与周边医疗机构建立救援联动", "《职业病防治法》；GBZ/T 225—2010", hosp_txt, hosp_verdict],
    ]

    # 8. 个体防护用品（PPE）符合性检查表
    ppe_match_parts: list[str] = []
    if chem_focus_names:
        ppe_match_parts.append(f"接触化学毒物（{'、'.join(chem_focus_names[:4])}等）岗位按介质属性匹配对应滤毒盒防毒面具及防化护具")
    if dust_focus_names:
        ppe_match_parts.append(f"粉尘作业岗（{'、'.join(dust_focus_names[:3])}）配 KN95 防颗粒物呼吸器")
    ppe_match_parts.append("≥80 dB(A) 高噪巡检岗配 SNR≥25 dB 防噪耳塞")
    ppe_match_desc = "；".join(ppe_match_parts)
    ppe_rows = [
        ["1", "用人单位必须按岗位接触的职业病危害因素种类与浓（强）度，为劳动者提供符合国家标准的个体防护装备", "GB 39800.1—2020；GB 18664—2025", (f"已制定覆盖各车间的 PPE 配备计划共 {len(graph.ppe_configs)} 条，按毒物/粉尘/噪声类别差异化配发" if has_ppe else "按岗位接触毒物、粉尘及噪声属性，分别配发防毒半面罩/全面罩、KN95防尘口罩、护目镜手套及防噪耳塞"), "符合" if has_ppe else "预期符合"],
        ["2", "有机蒸气、酸性气体、粉尘及高噪环境呼吸与听力护具选型须与防护对象理化属性严格匹配", "GB 2890—2022；GB 2626—2019；GB 23466—2025", ppe_match_desc, "预期符合"],
        ["3", "建立个体防护用品采购验收、发放登记、正确佩戴培训及滤毒盒/耳塞定期强制更换制度", "GBZ/T 225—2010；GBZ/T 195—2007", "建立个人领用台账，严禁超失效期使用滤毒罐/盒，现场巡查督促劳动者规范佩戴", "符合" if has_existing else "预期符合"],
    ]

    # 9. 职业卫生管理符合性检查表
    has_reactors = any(k in eq_names_blob for k in ("反应釜", "聚合釜", "合成釜", "搅拌釜"))
    has_acid_alkali_focus = any(
        any(ac in n for ac in ("酸", "碱", "氢氟酸", "氯化氢", "氢氧化钠"))
        for n in chem_focus_names
    )
    sign_zone_parts: list[str] = ["投料作业区"]
    if has_reactors:
        sign_zone_parts.append("反应区")
    elif eq_names_blob:
        sign_zone_parts.append("主体生产加工区")
    if has_tanks:
        sign_zone_parts.append("酸碱罐区" if has_acid_alkali_focus else "储罐与仓储区")
    elif any("仓" in b.name or "库" in b.name for b in graph.buildings):
        sign_zone_parts.append("原辅料及成品仓储区")
    sign_zone_parts.append("高噪设备区")

    sign_label_parts: list[str] = []
    if chem_focus_names:
        sign_label_parts.append("当心中毒/腐蚀" if has_acid_alkali_focus else "当心中毒")
    if dust_focus_names:
        sign_label_parts.append("注意防尘")
    sign_label_parts.append("噪声有害")
    sign_zone_txt = "、".join(sign_zone_parts)
    sign_label_txt = "、".join(sign_label_parts)

    ep_mgmt_rules = (
        graph.enterprise.existing_plant.management_rules
        if (has_existing and graph.enterprise.existing_plant)
        else []
    )
    ep_rule_cnt = len(ep_mgmt_rules) if ep_mgmt_rules else 13
    if has_existing and ep_mgmt_rules and ep_rule_cnt < 13:
        mgmt_rule_desc = (
            f"现有企业已建立 {ep_rule_cnt} 项职业卫生管理制度，对照 13 项法定管理制度与操作规程尚缺 {13 - ep_rule_cnt} 项，"
            "须于本项目投产前按国家卫健委令第5号补齐完善至全套 13 项并同步修订岗位操作规程"
        )
        mgmt_rule_verdict = f"基本符合（现有 {ep_rule_cnt} 项，投产前须补齐至 13 项法定制度）"
    elif has_existing:
        mgmt_rule_desc = f"现有企业已建立 {ep_rule_cnt} 项职业卫生管理制度，结合新项目工艺同步修订岗位操作规程"
        mgmt_rule_verdict = "符合"
    else:
        mgmt_rule_desc = "投产前按卫健委5号令编制全套13项职业卫生管理制度及各岗位职业卫生操作规程"
        mgmt_rule_verdict = "预期符合"

    mgmt_rows = [
        ["1", "职业病危害严重的用人单位，或劳动者超过一百人的存在职业病危害的用人单位应设置或指定职业卫生管理机构，配备专（兼）职职业卫生管理人员", "《工作场所职业卫生管理规定》（卫健委令第5号）", ("依托企业现有独立 EHS/安环管理机构及专职管理人员统筹管理" if has_existing else "拟设立安环管理部门并配备专（兼）职职业卫生管理人员，主要负责人及管理人员经培训合格"), "符合" if has_existing else "预期符合"],
        ["2", "建立健全职业卫生责任制、警示告知、日常监测、防护设施维护、PPE管理、健康监护等 13 项规章制度与操作规程", "《工作场所职业卫生管理规定》；GBZ/T 225—2010", mgmt_rule_desc, mgmt_rule_verdict],
        ["3", "在存在严重职业病危害的作业岗位醒目位置设置警示标识和中文警示说明，劳动合同如实履行危害告知", "GBZ 158—2003；GBZ/T 203—2007", f"在车间入口设公告栏，在{sign_zone_txt}分别张贴{sign_label_txt}及必须戴护具标识与告知卡", "预期符合"],
        ["4", "依法组织上岗前、在岗期间和离岗时的职业健康检查，建立一人一档职业健康监护档案，严禁安排禁忌证人员上岗", "《职业病防治法》；GBZ 188—2025", ("现状核查既往在岗职业健康体检覆盖率存在不足遗留项，须纳入管理整改确保接害人员 100% 参检归档" if has_exam_rate_noncomp else "制定覆盖全部重点接害岗位的年度体检计划，委托具备资质医疗机构体检并归档保存"), ("不符合（现有体检覆盖率不足遗留项，须全面整改补检）" if has_exam_rate_noncomp else ("符合" if has_existing else "预期符合"))],
        ["5", "每年至少委托具备资质的职业卫生技术服务机构开展一次工作场所职业病危害因素定期检测（严重类每3年现状评价）", "《工作场所职业卫生管理规定》第二十条", "投产后开展竣工控制效果评价，正式运行期间每年定期检测并向所在地卫健部门申报职业病危害项目", "预期符合"],
        ["6", "足额列支职业病防治专项经费，专款用于防护设施、应急设施、检测设备、PPE、体检及教育培训", "《职业病防治法》；GBZ/T 196—2025 §10.2.9", f"项目总投资 {graph.total_investment_wan.format_display('已核定')}，职业病防治专项经费纳入工程概算独立保障", "预期符合"],
    ]

    return {
        "siting": siting_rows,
        "layout": layout_rows,
        "proc_equip": proc_equip_rows,
        "bldg_hyg": bldg_hyg_rows,
        "aux_room": aux_rows,
        "protection": prot_rows,
        "emergency": emg_rows,
        "ppe": ppe_rows,
        "management": mgmt_rows,
    }
