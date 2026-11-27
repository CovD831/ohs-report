"""建设项目职业病危害预评价报告插件实现 (`OHSPreEvalPlugin` — GBZ/T 196—2025 V2.1)。

核心输出：
1. 动态连续编排三级章节树（新建项目 11 章 / 改扩建技改项目 12 章，约 68~74 个章节节点，按真实产线动态展开 3.5.X）。
2. 全套约 34~36 张确定性工程明细表与 9 张法定标准符合性检查表（`ReportTableData`），表号统一按二级节前缀连续自动编排（如 `表3.1-1`~`表3.1-4`、`表5.3-1`~`表5.3-3`），彻底杜绝断档与悬空引用。
3. 每个 `llm_guided` 章节配备一张高信息密度的 `EngineeringVerdictCard`（包含本节锁定数值、挂载表号、经现行有效性校验的标准全称及明确合规结论）。
"""
from __future__ import annotations

import re

from ehs_eval.domain import AssetChangeKind, CanonicalProjectGraph, EnclosureLevel, ExtractorKind, PhysicalState, SourceRef
from ehs_eval.knowledge import StandardsRepository, normalize_chem_name
from ehs_eval.plugins.ohs_pre_eval.analyzers import (
    PHYSICAL_FACTORS_CANONICAL,
    _extract_location_short,
    _strip_dust_fraction_suffix,
    build_compliance_checklists,
    build_surveillance_plan,
    canonicalize_factor_token,
    clean_post_hazards,
    derive_critical_control_points,
    determine_workshop_hygiene_grade,
    evaluate_monitoring_compliance,
    evaluate_single_monitoring_record,
    format_pe_display,
    identify_and_profile_hazards,
    is_low_temp_solid_polymer_extrusion,
    project_involves_hf,
    strip_gbz_footnote_suffix,
)
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import (
    build_abnormal_and_confined_space_rows,
    build_auxiliary_room_quant_rows,
    build_ehs_investment_schedule_rows,
    build_gas_detector_schedule_rows,
    build_physicochemical_table_rows,
    build_ppe_and_noise_quant_rows,
    build_public_utility_hazard_rows,
    build_ventilation_quant_rows,
    detect_confined_space_carriers,
    format_confined_action_phrase,
    format_gb30871_confined_space_measures,
    project_uses_rto_or_incinerator,
    summarize_non_detector_chemical_rationale,
)
from ehs_eval.plugins.ohs_pre_eval.graph_sanitizer import (
    format_material_state_display,
    sanitize_project_graph,
)
from ehs_eval.plugins.ohs_pre_eval.risk_models import (
    compute_brief_scala_rf,
    evaluate_gbzt298_risk_matrix,
)
from ehs_eval.plugins.ohs_pre_eval.sections import build_pre_eval_sections
from ehs_eval.plugins.protocol import (
    EngineeringVerdictCard,
    ReportEvaluationBundle,
    ReportKind,
    ReportTableData,
    SectionDefinition,
    VerdictConclusion,
)

_ORIGIN_LABEL_MAP: dict[str, str] = {
    "source_extracted": "原件提取",
    "kb_matched": "标准库匹配",
    "deterministic_derived": "确定性推导",
    "template_fallback": "工程参考模板",
}


def _kb_source(doc_id: str, doc_name: str, clause: str | None = None) -> SourceRef:
    return SourceRef(
        doc_id=doc_id,
        doc_name=doc_name,
        section_or_clause=clause,
        extractor=ExtractorKind.STANDARD_KB,
    )


def _collect_sources(*objs: object, limit: int = 8) -> list[SourceRef]:
    """从任意领域实体、TracedValue、表格或 SourceRef 列表中聚合去重溯源凭证。"""
    out: list[SourceRef] = []
    seen: set[tuple[str, int | None, int | None, str | None]] = set()

    def _visit(item: object) -> None:
        if item is None or len(out) >= limit:
            return
        if isinstance(item, SourceRef):
            key = (item.doc_id, item.page, item.table_index, item.section_or_clause)
            if key not in seen:
                seen.add(key)
                out.append(item)
            return
        if isinstance(item, (list, tuple)):
            for sub in item:
                _visit(sub)
                if len(out) >= limit:
                    return
            return
        srcs = getattr(item, "sources", None)
        if isinstance(srcs, list):
            for s in srcs:
                _visit(s)
                if len(out) >= limit:
                    return

    for obj in objs:
        _visit(obj)
        if len(out) >= limit:
            break
    return out


_ADMIN_OFFICE_RE = re.compile(
    r"(?:总经理|厂长|经理|副理|总监|财务|会计|人资|人力|人事|行政|总务|销售|行销|营业|产销|业务|采购|文员|客服|IT|证券|办公室|营管|管理层|管理人员|管理员)"
)
_SECURITY_LOGISTICS_RE = re.compile(r"(?:门卫|保安|食堂|保洁|保卫|绿化)")
_SHOPFLOOR_POST_RE = re.compile(
    r"(?:操作工|班长|物料班|成品班|维修工|修护班|公用班|电工|过磅员|技术员|反应班|分散班|包装|分包装|洁净|投料|配比|混料|挤出|注塑|烘料|烘干|分切|分条|压孔|打孔|收卷|组装|装配|检验|试验|试模|焊工|化验|洗桶|酸解|合成|晶析|精制|吨桶|卸车|装卸|DCS|中控)"
)
_WORKSHOP_MGMT_RE = re.compile(r"(?:课长|副课长|安全员|安全课|安全部|安环|生产部)")
_INTERNAL_UNIT_CODE_RE = re.compile(r"^U\d+_[A-Z0-9_]*$", re.IGNORECASE)
_HEADING_PREFIX_NOISE_RE = re.compile(r"^\d+(?:\.\d+)+\s*")
_NON_ENGINEERING_GAP_KWS = (
    "营业执照",
    "工商登记",
    "扫描件",
    "OCR",
    "备案证",
    "委托书",
    "信用代码",
    "法定代表人",
    "注册资本",
)


def _clean_unit_or_workshop_display(
    raw_val: str | None,
    uid_to_name: dict[str, str] | None = None,
    fallback: str = "主体生产车间",
) -> str:
    """消除内部工程代号（如 U01_MAIN）与章节标题误入噪声（如“4.2.1 设备布局调查”）。"""
    if not raw_val or not raw_val.strip():
        return fallback
    s = raw_val.strip()
    if uid_to_name and s in uid_to_name:
        s = uid_to_name[s].strip()
    if _INTERNAL_UNIT_CODE_RE.match(s):
        return fallback
    s = _HEADING_PREFIX_NOISE_RE.sub("", s).strip()
    if not s or _INTERNAL_UNIT_CODE_RE.match(s) or any(
        noise in s for noise in ("设备布局调查", "工程分析", "调查表", "一览表", "章节")
    ):
        return fallback
    return s


def _clean_operation_mode_text(raw: str | None, fallback: str = "自动化监控与现场巡检操作") -> str:
    """剥离解析批注痕迹（如“原表纵向合并单元格，按岗位均分示意”）。"""
    if not raw or not raw.strip():
        return fallback
    s = raw.strip()
    s = re.sub(r"[（(][^（）()]*原表纵向合并单元格[^（）()]*[）)]", "", s)
    s = re.sub(r"原表纵向合并单元格[，,；;\s]*(?:按岗位均分示意)?", "", s)
    s = re.sub(r"按岗位均分示意", "", s).strip(" ；;，,")
    return s or fallback


def _strip_currency_phrases(text: str | None) -> str:
    """剔除类比防护设施描述中夹带的投资金额数字（如“112万元”），防止污染工程技术对比表。"""
    if not text:
        return ""
    s = re.sub(r"[（(][^（）()]*?\d+(?:\.\d+)?\s*万元[^（）()]*?[）)]", "", text)
    s = re.sub(r"[，,；;\s]*(?:总?投资|经费|耗资|约)?\s*\d+(?:\.\d+)?\s*万元", "", s)
    return s.strip(" ，,；;")


def _strip_trailing_unclosed_paren(s: str) -> str:
    """移除末尾截断导致的未闭合左括号残片（如 '...（包含'）。"""
    out = s.strip(" ，,；;、")
    for _ in range(3):
        cn_open = out.rfind("（") if out.count("（") > out.count("）") else -1
        en_open = out.rfind("(") if out.count("(") > out.count(")") else -1
        cut_at = max(cn_open, en_open)
        if cut_at >= 6:
            out = out[:cut_at].strip(" ，,；;、")
        else:
            break
    return out


def _trim_complete_clause(text: str | None, max_len: int = 120) -> str:
    """按自然分句边界（。；，、）裁剪文本，杜绝“…”或“...”硬截断残片及未闭合括号。"""
    if not text:
        return ""
    s = re.sub(r"\s+", " ", str(text)).strip().rstrip("….")
    if not s or len(s) <= max_len:
        return _strip_trailing_unclosed_paren(s)
    cut = s[:max_len]
    for sep in ("。", "；", ";", "，", ",", "、"):
        pos = cut.rfind(sep)
        if pos >= max(10, max_len // 4):
            return _strip_trailing_unclosed_paren(cut[:pos])
    return _strip_trailing_unclosed_paren(cut)


_PUB_SECTION_SIGN_RE = re.compile(r"§\s*(\d+(?:\.\d+)*(?:\s*[~～—\-]\s*\d+(?:\.\d+)*)?)")


def sanitize_table_text_for_publication(text: object) -> str:
    """发布边界文本净化器：清除表格、脚注与判定卡中的内部符号（§、F.3.x、COSHH、RF=、EI1..4、CS1..4、⌈⌉、ΔLeff、SDS注、原设：、。；等）。"""
    if text is None:
        return ""
    s = str(text)
    if not s or s.strip() in ("—", "-", "/"):
        return s.strip()
    s = _PUB_SECTION_SIGN_RE.sub(r"第\1条", s)
    s = s.replace("§", "")
    s = re.sub(r"接触比值法\s*[（(]F\.3\.1[)）]", "接触比值法", s)
    s = re.sub(r"接触指数法\s*[（(]F\.3\.2[)）]", "接触指数法", s)
    s = re.sub(r"综合指数法\s*[（(]F\.3\.3[)）]", "综合指数法", s)
    s = re.sub(r"\bF\.3\.[123]\b", "附录F", s)
    s = s.replace("COSHH控制分级", "职业健康控制分级")
    s = re.sub(r"\bCOSHH\b", "控制分级", s)
    s = re.sub(r"\bRF\s*=\s*([0-9.]+)", r"工时折减系数\1", s)
    s = re.sub(r"\bCS([1-4])\b", r"\1级控制", s)
    s = re.sub(r"⌈([^⌉]+)⌉", r"向上取整(\1)", s)
    s = re.sub(r"ΔLeff\s*=\s*", "有效降噪值=", s)
    s = s.replace("ΔLeff", "有效降噪值")
    s = re.sub(r"SDS注[：:]", "理化说明：", s)
    s = re.sub(r"原设[：:]", "现状配置：", s)
    s = re.sub(r"[；;]?\s*【原件量纲异常纠偏提示[：:]([^】]*)】", r"（\1）", s)
    s = re.sub(r"[；;]?\s*【原件量纲异常[^】]*】", "", s)
    s = s.replace("。；", "。").replace("；。", "。").replace("，）", "）").replace("；）", "）")
    s = re.sub(r"(?<!\^)\(\((?!\d+\s*[-+]\s*\d)", "(", s).replace("（（", "（")
    s = s.replace("氮甲基吡咯烷酮", "N-甲基吡咯烷酮").replace("乙烯基树酯", "乙烯基树脂").replace("RROT", "RRTO").replace("rrot", "RRTO")
    if "|" in s:
        s = re.sub(r"^\s*[^|\n]{1,18}\|\s*", "", s).replace("|", "，")
    s = re.sub(r"正常风量[:：]\s*/\s*m[³3]/h", "正常风量:按需核定", s)
    s = s.replace("…", "").replace("...", "")
    return s.strip()


def _infer_post_hazards(
    post,
    hazards: list,
    focus_hazards: list,
    kb: StandardsRepository,
    excluded_hazards: list[str],
    graph: CanonicalProjectGraph | None = None,
) -> tuple[str, list[str], str]:
    """按岗位/部门及具体作业内容（operation_mode）精准识别接害因素，严格分流冷/热工序并补齐关键酸/锂盐/异氰酸酯暴露。

    返回 `(role_kind, hazards_or_labels, default_operation_mode)`。
    """
    dept = _clean_unit_or_workshop_display(post.department_or_workshop, None, "")
    pname = (post.post_name or "").strip()
    clean_op = _clean_operation_mode_text(post.operation_mode, "")
    steps_txt = " ".join(post.involved_steps or [])
    combined = f"{dept} {pname}".strip()
    op_ctx = f"{dept} {pname} {clean_op} {steps_txt}".strip()
    low_temp_polymer = is_low_temp_solid_polymer_extrusion(graph) if graph is not None else False

    all_hz = list(focus_hazards) + [h for h in hazards if h not in focus_hazards]
    chem_names = [h.canonical_name for h in all_hz if h.category == "化学有害因素"]
    dust_names = [h.canonical_name for h in all_hz if h.category == "粉尘"]
    phys_names = [h.canonical_name for h in all_hz if h.category == "物理因素"]

    # 0. 冷态纯机械分切/分条/压孔/收卷/组装及纯物理外观尺寸检验岗：仅识别噪声，严禁挂高温与热解毒物！
    is_cold_mech_post = bool(
        re.search(r"分切|分条|压孔|打孔|收卷|卷收|组装|装配|贴标", op_ctx)
        and not re.search(r"挤出|注塑|热熔|烘|反应|合成|酸|碱|溶剂|涂布|焊接|分包装", op_ctx)
    )
    is_physical_qc_post = bool(
        re.search(r"^检验|成品检验|外观检验|尺寸检验|巡检检验|检验岗", pname)
        and not re.search(r"化验|化学|分析|试剂|色谱|滴定|实验|酸|溶剂", op_ctx)
        and (low_temp_polymer or not chem_names)
    )
    if is_cold_mech_post or is_physical_qc_post:
        return (
            "production",
            ["噪声"],
            clean_op or ("成品外观尺寸检验及产线巡检" if is_physical_qc_post else "常温机械分切/压孔/收卷操作"),
        )

    cleaned_ph = clean_post_hazards(post.declared_hazards, kb, excluded_hazards=excluded_hazards)
    if cleaned_ph:
        # 若原岗位声明列表漏掉了显式作业内容中的盐酸/六氟磷酸锂/热熔胶MDI或高温，同步精准补齐
        if re.search(r"盐酸|氯化氢|氯化钙|酸解|混酸|尾气", op_ctx) and "氯化氢及盐酸" in chem_names and "氯化氢及盐酸" not in cleaned_ph:
            cleaned_ph.insert(0, "氯化氢及盐酸")
        if re.search(r"分包装|洁净", op_ctx) and "二苯基甲烷二异氰酸酯" in chem_names:
            if "二苯基甲烷二异氰酸酯" not in cleaned_ph:
                cleaned_ph.insert(0, "二苯基甲烷二异氰酸酯")
            if "高温" not in cleaned_ph:
                cleaned_ph.append("高温")
        if re.search(r"原料试验|试模|混料|烘干|烘料|挤出|注塑", op_ctx):
            for req_p in ("噪声", "高温"):
                if req_p not in cleaned_ph:
                    cleaned_ph.append(req_p)
        return "production", cleaned_ph[:7], clean_op or "密闭巡检及局部排风操作"

    # 1. 门卫/保安/食堂/保洁（优先于“总务”部门词判定，确保“总务课 门卫班”归入非直接接害巡检岗）
    if _SECURITY_LOGISTICS_RE.search(pname) or (
        _SECURITY_LOGISTICS_RE.search(dept) and not _SHOPFLOOR_POST_RE.search(pname)
    ) or (
        "后勤" in combined and not re.search(r"人力|人资|人事|行政", pname) and not _SHOPFLOOR_POST_RE.search(pname)
    ):
        return (
            "security_logistics",
            ["厂区环境巡检（非生产直接接害）"],
            "厂区出入口值守与外围巡检（非生产直接接害）",
        )

    # 2. 行政/财务/销售/人资/采购/高层等纯办公管理岗（排除明确一线班组岗位名如“物料班”“成品班”“操作工”）
    if not _SHOPFLOOR_POST_RE.search(pname) and (
        _ADMIN_OFFICE_RE.search(pname)
        or (_ADMIN_OFFICE_RE.search(dept) and not _WORKSHOP_MGMT_RE.search(pname))
    ):
        return (
            "admin_office",
            ["办公视屏作业环境（不直接接触生产性毒物与粉尘）"],
            "办公区电脑视屏作业（非生产接害管理岗）",
        )

    # 3. DCS / 中控岗
    if re.search(r"DCS|中控|主控", combined, re.IGNORECASE):
        return (
            "dcs_control",
            ["中控室视屏监控（定期进入装置区巡检间歇接触噪声）"],
            "DCS 中央控制室视屏监控与定时巡检",
        )

    # 4. 车间/安全巡检管理岗
    if not _SHOPFLOOR_POST_RE.search(pname) and _WORKSHOP_MGMT_RE.search(combined):
        return (
            "workshop_mgmt",
            ["现场巡检管理（间歇接触生产区噪声及巡检环境微量有害因素）"],
            "生产现场巡回督导与安全巡检",
        )

    # 5. 真正的生产/仓储/公辅/质检/机修岗位：按岗位、车间与具体作业内容（op_ctx）精准匹配
    incidental_sewage = ("硫化氢", "氨")
    primary_chem = [n for n in chem_names if not any(s in n for s in incidental_sewage)] or chem_names

    def _pick_matching(pool: list[str], kws: tuple[str, ...], limit: int = 4) -> list[str]:
        out: list[str] = []
        for nm in pool:
            if any(k in nm for k in kws) and nm not in out:
                out.append(nm)
                if len(out) >= limit:
                    break
        return out

    matched: list[str] = []
    excluded_norm = {normalize_chem_name(x) for x in (excluded_hazards or []) if x and x.strip()}

    has_lipf6_project = any("六氟磷酸锂" in n or "五氯化磷" in n or "五氟化磷" in n for n in chem_names)
    is_lipf6_post = bool(
        "六氟磷酸锂" in op_ctx
        or (
            has_lipf6_project
            and re.search(r"综合车间|六氟磷酸锂", dept)
            and re.search(r"合成|晶析|干燥|精制|过滤|母液|动态|静态|原料|吨桶|尾气", op_ctx)
        )
    )

    # 5A. 六氟磷酸锂（LiPF6）生产及配套岗位：完整保留五氯化磷、五氟化磷、氟化锂、氟化氢等特征链条毒物
    if is_lipf6_post:
        for req_li in ("氟化氢", "五氯化磷", "五氟化磷", "氟化锂", "六氟磷酸锂", "氯化氢及盐酸"):
            if (req_li in chem_names or req_li in ("五氯化磷", "五氟化磷", "氟化锂", "氟化氢")) and normalize_chem_name(req_li) not in excluded_norm:
                matched.append(req_li)
        if re.search(r"干燥|精制|合成", op_ctx) and "高温" in phys_names:
            matched.append("高温")
        matched.append("噪声")
        dedup_li = list(dict.fromkeys(x for x in matched if x))
        return "production", dedup_li[:7], clean_op or "密闭合成晶析巡检及局部排风操作"

    # 5B. 热熔胶分包装 / 洁净包装岗：识别二苯基甲烷二异氰酸酯与高温
    if re.search(r"分包装|洁净", op_ctx) and "二苯基甲烷二异氰酸酯" in chem_names:
        matched.append("二苯基甲烷二异氰酸酯")
        if "N-甲基吡咯烷酮" in chem_names and re.search(r"清洗|反应|合胶", op_ctx):
            matched.append("N-甲基吡咯烷酮")
        matched.extend(dust_names[:1])
        matched.extend(["高温", "噪声"])
        dedup_adh = list(dict.fromkeys(x for x in matched if x))
        return "production", dedup_adh[:6], clean_op or "热态密闭压出分包装及局部负压排风操作"

    # 5C. 涉盐酸 / 氯化钙 / 酸解 / 尾气吸收岗位：强制识别氯化氢及盐酸
    if re.search(r"盐酸|氯化氢|氯化钙|酸解|混酸|尾气", op_ctx) and any("氯化氢" in c or "盐酸" in c for c in chem_names):
        matched.append("氯化氢及盐酸")
        if re.search(r"氢氟酸|氟|混酸|尾气|水洗|综合车间", op_ctx) and "氟化氢" in chem_names:
            matched.append("氟化氢")
        if re.search(r"碱|中和|尾气|吸收", op_ctx):
            matched.extend(_pick_matching(chem_names, ("氢氧化钠", "氢氧化钾"), limit=1))
        if re.search(r"氯化钙|石灰|石粉|投料|压滤|干燥|包装|粉碎", op_ctx):
            matched.extend(dust_names[:2])
        if re.search(r"干燥|蒸发|反应|酸解", op_ctx) and "高温" in phys_names:
            matched.append("高温")
        matched.append("噪声")
        dedup_hcl = list(dict.fromkeys(x for x in matched if x))
        return "production", dedup_hcl[:6], clean_op or "密闭管道酸解吸收巡检与局部负压排风操作"

    # 5D. 固态塑料粒子冷态配比称量岗（不含加热/挤出/烘干）：仅粉尘+噪声
    if low_temp_polymer and re.search(r"配比|称量", op_ctx) and not re.search(r"烘|混料|挤出|注塑|热|试验|试模", op_ctx):
        matched.extend(dust_names[:2] or ["其他粉尘"])
        matched.append("噪声")
        return "production", list(dict.fromkeys(matched)), clean_op or "固态塑料粒子拆袋称量配比操作"

    # 5E. 热态高分子混料烘干 / 挤出注塑 / 原料试验试模岗：必须包含噪声、高温
    if re.search(r"原料试验|试模|混料|烘干|烘料|挤出|注塑|热熔|成型|塑胶|塑料", op_ctx):
        if re.search(r"混料|烘料|烘干|投料|挤出|试验|试模", op_ctx):
            matched.extend(dust_names[:2])
        matched.extend(["噪声", "高温"])
        if re.search(r"挤出|注塑|热熔|原料试验|试模|成型", op_ctx):
            matched.extend(
                _pick_matching(
                    chem_names,
                    ("苯乙烯", "丙烯腈", "丁二烯", "苯酚", "一氧化碳", "甲醛", "氯乙烯", "甲基丙烯酸甲酯"),
                    limit=3,
                )
            )
    elif re.search(r"污水|三废|环保|废水|废气", op_ctx):
        matched.extend(_pick_matching(chem_names, ("硫化氢", "氨", "氢氧化", "盐酸", "氯化氢", "氟化氢"), limit=4))
        if re.search(r"污水|生化|厌氧|三废", op_ctx):
            if not any("硫化氢" in x for x in matched) and normalize_chem_name("硫化氢") not in excluded_norm:
                matched.insert(0, "硫化氢")
            if not any("氨" in x for x in matched) and normalize_chem_name("氨") not in excluded_norm:
                matched.append("氨")
        matched.append("噪声")
    elif re.search(r"空压|机泵|冷冻|制冷|配电|电工|动力|供热|锅炉|公用", op_ctx):
        matched.extend(_pick_matching(phys_names, ("噪声", "工频电场", "高温"), limit=3))
        if not matched:
            matched = ["噪声", "工频电场"]
    elif re.search(r"机修|修护|维修|电焊|焊工|设备部|保全", op_ctx):
        matched.extend(
            _pick_matching(dust_names + chem_names + phys_names, ("电焊烟尘", "锰", "臭氧", "氮氧化物", "电焊弧光", "噪声"), limit=5)
        )
        if not any("焊" in x or "锰" in x for x in matched):
            matched = ["电焊烟尘", "锰及其无机化合物", "噪声"]
    elif re.search(r"化验|品保|品管|质检|品质|QC|研发|检测|实验|技术部|技术员", op_ctx, re.IGNORECASE):
        matched.extend(primary_chem[:4])
        matched.append("噪声")
    elif "洗桶" in op_ctx:
        matched.append("噪声")
        matched.extend(_pick_matching(primary_chem, ("氟化氢", "氯化氢", "盐酸", "氢氧化", "吡咯烷酮", "丙酮", "甲醇"), limit=3) or primary_chem[:2])
    elif re.search(r"仓库|仓储|物料|成品|过磅|装卸|卸车|罐区|储运", op_ctx):
        matched.extend(dust_names[:2])
        matched.extend(primary_chem[:3])
        matched.append("噪声")
    else:
        # 主体合成/投料/包装/操作岗：匹配核心化学单体/粉尘与噪声高温
        matched.extend(primary_chem[:4])
        matched.extend(dust_names[:2])
        matched.extend(_pick_matching(phys_names, ("噪声", "高温"), limit=2))

    dedup_matched = list(dict.fromkeys(x for x in matched if x))
    if not dedup_matched:
        dedup_matched = [h.canonical_name for h in focus_hazards[:3]] or ["噪声"]
    return "production", dedup_matched[:6], clean_op or "密闭巡检及局部排风操作"


def _clean_process_excerpt(raw: str, max_chars: int = 520, fallback_desc: str = "") -> str:
    """清洗可研提取的工艺概述：去除股权/市政无关段落、破损残头、图表注与断句尾巴，按完整句号边界截取。"""
    if not raw or not raw.strip():
        return fallback_desc
    s = raw.strip()
    # 合并 PDF 断行造成的中文词内多余空格
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    s = re.sub(r"\s+", " ", s)
    # 规范计量单位
    s = re.sub(r"10\s*4\s*Nm", "10⁴ Nm", s)
    s = re.sub(r"(?<![A-Za-z])Mpa(?![A-Za-z])", "MPa", s)
    s = re.sub(r"(?<![A-Za-z0-9])m3(?![A-Za-z0-9/])", "m³", s)
    # 去除嵌入的表号/图号/页眉公司项目名水印
    s = re.sub(r"[，,；;（(]?(?:具体|详见|见)?表\s*\d+(?:[.-]\d+)+[）)]?", "", s)
    s = re.sub(r"图\s*\d+(?:[.-]\d+)+\s*[^\s。；]*", "", s)
    s = re.sub(r"[\u4e00-\u9fff]+有限公司\s+[\u4e00-\u9fff、]+项目(?:\s+[\u4e00-\u9fff、（）()]+物料平衡表)?", "", s)
    s = re.sub(r"2\.\s*反应方程式[（(][^）)]*[）)]\s*(?:注：[^。]+。)?", "", s)

    # 按中文句号切分并剔除无关可研市政/股权/消防段落与单元识别导语
    boilerplate_kws = (
        "股权比例",
        "热力有限公司",
        "城市投资",
        "供热管网",
        "消防中队",
        "消防站",
        "天然气管道",
        "低发热值",
        "为了便于识别",
        "单元进行识别",
        "可能存在的职业病危害因素进行识别",
        "物料平衡表",
    )
    raw_sents = [seg.strip() for seg in re.split(r"(?<=。)", s) if seg.strip()]
    clean_sents: list[str] = []
    for idx_s, seg in enumerate(raw_sents):
        # 剔除首段明显截断的半截句（如 "术开发区..."）
        if idx_s == 0 and re.match(r"^[术区县市省的了和与、，]", seg):
            continue
        if any(k in seg for k in boilerplate_kws):
            continue
        # 剔除仅剩标题序号、不以句号结尾的截断尾片（如 "2."、"(4)过滤和成品储运"、"生产工"）
        seg = re.sub(r"^\s*(?:\d+[.、]|[（(]\d+[）)])\s*", "", seg).strip()
        if not seg or len(seg) < 8:
            continue
        if not seg.endswith("。"):
            # 若是一条较长的有效工艺描述但末尾缺句号且不是截断残片，保留到最后一个逗号/分号前或补句号
            if len(seg) >= 30 and not re.search(r"(?:生产工|被集|的|经|向|后|为|和|与)$", seg):
                seg = seg.rstrip("，,；;：:") + "。"
            else:
                continue
        # 剔除句中夹带的残断短语（如 "消防：区内设有..." 拼接到下句前）
        if "工业气体：" in seg and "反应" not in seg and "投料" not in seg:
            continue
        clean_sents.append(seg)

    if not clean_sents:
        return fallback_desc

    out_parts: list[str] = []
    total_len = 0
    for seg in clean_sents:
        if out_parts and total_len + len(seg) > max_chars:
            break
        out_parts.append(seg)
        total_len += len(seg)
    res = "".join(out_parts).strip()
    if not res:
        return fallback_desc
    return res


def _summarize_health_exams(exams: list) -> dict:
    """按最新体检年度汇总全部批次实检人数与检出情况（修复同年度多批次只取首条漏加 Bug）。"""
    if not exams:
        return {}

    def _extract_yr(ex) -> str:
        m = re.search(r"(20\d{2})", ex.exam_year_or_date or "")
        return m.group(1) if m else ""

    years = [y for y in (_extract_yr(ex) for ex in exams) if y]
    if years:
        latest_yr = max(years)
        target = [ex for ex in exams if _extract_yr(ex) == latest_yr]
        year_label = f"{latest_yr}年度"
    else:
        target = list(exams)
        year_label = target[0].exam_year_or_date or "近年度"

    insts = list(dict.fromkeys(ex.medical_institution for ex in target if ex.medical_institution))
    codes = list(dict.fromkeys(ex.report_code for ex in target if ex.report_code))
    return {
        "year_label": year_label,
        "batch_count": len(target),
        "total_examined": sum(int(ex.total_examined or 0) for ex in target),
        "suspected": sum(int(ex.suspected_occupational_disease_count or 0) for ex in target),
        "contraindication": sum(int(ex.contraindication_count or 0) for ex in target),
        "institutions": "、".join(insts) or "具备资质职业健康检查机构",
        "report_codes": "、".join(codes) or "年度职业健康检查总结报告",
    }


def _filter_engineering_gaps(gaps: list) -> list[str]:
    """仅保留与职业病防护设施设计/通风风量/建筑卫生学相关的工程参数缺口，严禁混入营业执照 OCR 等证照类缺口。"""
    out: list[str] = []
    for g in gaps:
        title = (g.item_title or "").strip()
        reason = (g.reason or "").strip()
        if not title:
            continue
        blob = f"{title} {reason}"
        if any(kw in blob for kw in _NON_ENGINEERING_GAP_KWS):
            continue
        if title not in out:
            out.append(title)
    return out


def _summarize_project_tech_profile(graph: CanonicalProjectGraph, hazards: list) -> dict:
    """基于项目真实设备、原辅材料、防护设施与公辅系统动态归纳工艺及环保路线，彻底杜绝跨行业化工串味。"""
    eq_names = list(dict.fromkeys(e.name for e in graph.equipment if e.name))
    mat_names = list(dict.fromkeys(re.sub(r"\s+", "", m.name).strip() for m in graph.materials if m.name))
    pf_blob = " ".join(f"{f.category} {f.name} {f.technical_params or ''}" for f in graph.protection_facilities)
    ut_blob = " ".join(f"{u.system_type} {u.description}" for u in graph.utilities)
    pl_blob = " ".join(f"{pl.name} {pl.process_overview}" for pl in graph.process_lines)
    eq_blob = " ".join(eq_names)
    mat_blob = " ".join(mat_names)
    all_blob = f"{eq_blob} {mat_blob} {pf_blob} {ut_blob} {pl_blob}"

    has_reactor = any(k in eq_blob for k in ("反应釜", "搅拌釜", "蒸发罐", "溶解地槽", "合成塔"))
    has_tanks = any(k in all_blob for k in ("储罐", "储槽", "罐区"))
    has_rto = project_uses_rto_or_incinerator(graph)
    has_scrubber = any(k in f"{pf_blob} {ut_blob} {pl_blob}" for k in ("碱洗", "水洗塔", "水吸收", "碱液喷淋", "喷淋塔", "酸雾吸收"))
    has_carbon = "活性炭" in f"{pf_blob} {ut_blob} {pl_blob}"
    has_dust_col = any(k in f"{pf_blob} {eq_blob} {pl_blob}" for k in ("袋式除尘", "脉冲除尘", "布袋除尘", "滤筒除尘", "集尘器", "料气分离除尘", "微粉收集"))
    has_dcs = any(k in all_blob for k in ("DCS", "主控室", "中控室"))
    confined_carriers = detect_confined_space_carriers(graph)

    is_solid_plastic = (
        any(k in f"{eq_blob} {mat_blob} {pl_blob}" for k in ("挤出", "注塑", "塑料粒子", "分条机", "压孔机", "卷收机", "烘料"))
        and not has_reactor
    )
    is_mechanical_assembly = (
        any(k in f"{eq_blob} {pl_blob}" for k in ("车床", "铣床", "加工中心", "数控", "冲床", "折弯", "抛丸", "总装", "装配线", "组装线", "水压测试"))
        and not has_reactor
        and not has_rto
    )
    is_inorganic_fluoride = (
        any(k in all_blob for k in ("氢氟酸", "氟化氢", "六氟磷酸锂", "氟硼酸钾", "氯化钙", "混酸", "无机盐"))
        and not has_rto
        and not has_carbon
        and "涂布" not in pl_blob
    )
    is_adhesive_mixing = (
        any(k in all_blob for k in ("热熔胶", "胶机", "异氰酸酯", "多元醇", "搅拌釜"))
        and not has_rto
        and not has_scrubber
    )

    sample_eq = "、".join(eq_names[:6]) or "主体生产设备"
    sample_mat = "、".join(mat_names[:6]) or "生产原辅材料"

    if is_mechanical_assembly:
        has_weld = any(k in all_blob for k in ("焊", "氩弧", "二保焊"))
        has_paint = any(k in all_blob for k in ("喷涂", "刷漆", "涂装", "固化"))
        return {
            "kind": "mechanical_assembly",
            "process_fallback": (
                f"本项目以金属构件与标准零部件（{sample_mat}等）为主要原料，依托{sample_eq}等装备，"
                "按机械切削成形、部件焊接打磨、表面处理组装及性能测试等工序组织生产。"
            ),
            "layout_vertical": (
                "厂区及车间明确划分为机械加工区、焊接打磨区、总装测试区、仓储物流区与行政办公区，人流物流通道分设；"
                "高噪加工及焊接烟尘工段分区集中布置并配套局部排烟除尘与机械排风设施。"
            ),
            "process_advancement": (
                f"本项目核心机加工与装配检测采用{sample_eq}等自动化/数控化装备，装夹切削与测试过程由数控程序控制，"
                "有效减少人工近距离接触高速旋转刀具、焊接弧光及重物搬运，符合机械安全卫生与源头控害要求。"
            ),
            "existing_facilities_desc": (
                "现有厂区配套工位焊烟净化/集尘装置、车间机械全面排风及机床减振隔声措施随主体产线同步运行。"
            ),
            "hazard_scope_desc": (
                "除主体机加工、连接打磨、涂装组装及整机测试工序外，已同步覆盖原材料仓储、空压站、供配电、质检计量及设备日常检维修全环节。"
            ),
            "prediction_controls": "数控密闭防护罩、焊接打磨工位局部排烟集尘净化、机床基础减振隔声及车间机械全面通风措施",
            "abnormal_risk_desc": (
                "正常生产工况下，预计各作业岗位粉尘、焊接烟尘与化学因素浓度可满足 GBZ 2.1—2019 限值要求，操作岗位 8h 等效声级受控；"
                "但在工装换型调试、局部排烟滤芯堵塞或零星补焊检修期间，短时噪声与烟尘浓度可能升高，须严格落实停机挂牌上锁与个体呼吸听力防护。"
            ),
            "dust_toxic_controls": (
                f"{'焊接工位设置移动式或悬臂式局部排烟罩接入焊烟净化器；' if has_weld else ''}"
                f"{'涂装烘干工位设置负压集气罩接入有机废气净化系统；' if has_paint else ''}"
                "打磨抛丸工位配置密闭集尘罩与脉冲滤筒/袋式除尘装置，车间同步保持机械全面通风换气。"
            ),
            "emergency_desc": (
                "结合机械制造与装配工艺特征，在机台设置急停联锁按钮（E-Stop）与安全联锁护罩，在车间配置事故应急照明、现场急救药箱及便携式检测与防护器材，并与周边医疗机构建立外伤及突发职业损伤急救绿色通道。"
            ),
            "sign_locations": "机械加工区、焊接打磨区、空压机房及配电室入口",
            "conclusion_process_desc": "采用数控机械加工、自动化辅助装配及局部负压排烟集尘工艺",
            "fallback_prot_rows": [
                ["1", "防尘排烟净化", "焊接打磨工位局部排烟集尘罩及焊烟/滤筒除尘器", "焊接、打磨及抛丸工段", "罩口控制风速≥0.5~1.0 m/s 接滤筒除尘净化", "新建配套"],
                ["2", "防毒与全面通风", "局部集气排风及车间机械全面通风换气系统", "切削加工、清洗涂装及总装车间", "车间机械换气≥6次/h，局部有机废气负压捕集", "新建配套"],
                ["3", "防噪声与振动", "数控全封闭护罩、机床减振垫及空压机独立隔声间", "机加工区、测试台及空压机房", "基础减振+护罩隔声（降噪15~25 dB(A)）", "同步配套"],
                ["4", "防暑降温与照明", "车间岗位送风/机械排风降温及高显色防眩照明", "主体加工装配车间及办公质检区", "质检办公设空调，作业面照度≥300 lx", "同步配套"],
            ],
        }

    if is_solid_plastic:
        return {
            "kind": "solid_plastic",
            "process_fallback": (
                f"本项目以固态塑料粒子（{sample_mat}等）为主要原料，依托{sample_eq}等自动化装备，"
                "依次经原料烘干混料、电加热熔融挤出成型、精密分条、压孔及卷收检验等连续加工工序制得成品。"
            ),
            "layout_vertical": (
                "厂区及厂房内部明确划分为主体挤出成型加工区、原辅料及成品仓储区、公用空压及环保废气处理区与行政办公区，"
                "物流与人流通道分设；产热及微量挥发工段布置于机械排风顺畅区域，避免与办公区交叉干扰。"
            ),
            "process_advancement": (
                f"本项目采用固态塑料粒子烘干混料、电加热熔融挤出成型及精密分条压孔收卷等连续化机械加工工艺（主要配置{sample_eq}），"
                "挤出温控与牵引卷收实行 PLC 自动调节，减少人工直接接触高温熔体与颗粒物料，工艺整体符合清洁生产与源头控害原则。"
            ),
            "existing_facilities_desc": (
                "现有厂区配套局部集气罩、活性炭吸附废气净化装置、机械通风设施及设备减振降噪措施随主体产线同步运行，点检维护台账齐全。"
            ),
            "hazard_scope_desc": (
                "除主体烘料混料、熔融挤出、分条压孔及收卷工序外，已同步覆盖原辅料仓储搬运、废气活性炭吸附装置、空压机房、质量检验及设备检维修全环节。"
            ),
            "prediction_controls": "设备密闭化操作、烘料及挤出口局部集气罩负压捕集、活性炭吸附净化及机械全面通风措施",
            "abnormal_risk_desc": (
                "正常生产工况下，预计各作业岗位化学有害因素与粉尘接触浓度可满足 GBZ 2.1—2019 限值要求，巡检与操作岗位 8h 等效声级控制在 85 dB(A) 以内；"
                "但在挤出温控异常过热分解、局部排风罩风量不足或设备检修维护期间，局部短时间有害气体与噪声水平可能升高，须加强联锁巡检与个体防护。"
            ),
            "dust_toxic_controls": (
                "针对塑料粒子投料烘料及电加热熔融挤出工段，采用密闭料斗与挤出口上方局部集气罩负压收集微量热解有机废气，"
                "经配套活性炭吸附装置净化后高空达标排放；分条、压孔及收卷加工区配套机械全面通风与粉尘清扫防扬尘措施。"
            ),
            "emergency_desc": (
                "结合本项目固态塑料粒子挤出成型工艺特征，在车间及公辅区规范配置应急照明、车间急救药箱、便携式气体检测与呼吸防护器材及局部事故排风设施，建立完善急性职业损伤应急预案与周边医疗联动机制。"
            ),
            "sign_locations": "挤出加工区、烘料投料位、空压机房及废气处理区入口",
            "conclusion_process_desc": "采用固态塑料粒子混料、电加热熔融挤出及精密分条压孔收卷等连续自动化加工工艺",
            "fallback_prot_rows": [
                ["1", "防毒通风净化", "烘料与挤出口局部集气罩及活性炭吸附废气处理系统", "挤出成型及烘料工段", "负压集气罩（罩口控制风速≥0.5 m/s）接活性炭吸附净化", "新建配套"],
                ["2", "防尘与全面通风", "密闭投料料斗及厂房机械全面通风系统", "混料投料、分条压孔及包装区", "密闭上料+车间机械换气（≥6次/h）", "新建配套"],
                ["3", "防噪声与振动", "低噪声设备选型、减振垫及空压机独立隔声间", "挤出线、分条压孔机及空压机房", "基础减振+建筑隔声（降噪15~25 dB(A)）", "同步配套"],
                ["4", "防暑降温保温", "挤出机加热段隔热护罩+车间机械通风降温", "熔融挤出工段及检验办公区", "加热筒隔热保温；检验办公区设空调", "同步配套"],
            ],
        }

    if is_inorganic_fluoride:
        return {
            "kind": "inorganic_fluoride",
            "process_fallback": (
                f"本项目围绕无机氟化工及酸碱盐合成工艺（主要配置{sample_eq}），采用密闭管道输送酸液与盐溶液、"
                "多级水吸收与碱液喷淋中和合成及蒸发压滤工序组织生产。"
            ),
            "layout_vertical": (
                "厂区明确划分为主体氟化工合成车间、酸碱储罐区、公用辅助及尾气水洗碱洗环保区与厂前行政办公区，人流物流分设；"
                "竖向设计充分利用位差与耐腐蚀密闭泵送系统，酸性尾气全部密闭接入吸收净化系统。"
            ),
            "process_advancement": (
                "本项目液态混酸、氢氟酸及氯化钾/盐酸等物料采用耐腐蚀无缝钢管与密闭泵送系统输送，"
                "核心吸收合成、中和蒸发及液位温压参数由 DCS 主控室集中远传监控，操作人员以定时巡检为主；"
                "固体粉料（氟化锂、石灰石、硼砂等）投料与粉碎包装工段配套局部负压抽风及微粉收集装置，工艺密闭与自动化水平较高。"
            ),
            "existing_facilities_desc": (
                "现有厂区配套密闭管道输送、投料包装局部抽风与微粉收集除尘、多级水洗+两级碱液喷淋吸收塔及设备减振隔声设施随主体装置同步运行，维护点检台账齐全。"
            ),
            "hazard_scope_desc": (
                "除主体合成吸收、中和蒸发、压滤及投料包装工序外，已同步覆盖酸碱储罐装卸、洗桶车间、水洗碱洗尾气吸收系统、空压制氮、公用工程检维修及化验分析全环节。"
            ),
            "prediction_controls": "耐腐蚀密闭管道输送、投料包装局部负压抽风除尘、多级水洗+两级碱液喷淋吸收塔中和净化及 DCS 远传监控措施",
            "abnormal_risk_desc": (
                "正常生产工况下，预计各作业岗位化学有害因素与粉尘接触浓度可满足 GBZ 2.1—2019 限值要求；"
                "但在耐腐蚀法兰密封失效泄漏、吸收塔循环碱液泵故障或清釜进罐检维修状态下，局部氟化氢、氯化氢浓度存在短时间骤升风险，必须严格执行有毒气体检测报警联锁与受限空间准入审批。"
            ),
            "dust_toxic_controls": (
                "液态氢氟酸、盐酸、混酸及盐溶液均采用耐腐蚀密闭储罐与密闭管道泵送输送；"
                "氟化锂、石灰石、硼砂等固体粉料投料口、粉碎及包装工位设置局部负压吸风罩配料气分离/微粉收集除尘装置；"
                "合成反应釜、蒸发罐、溶解地槽及储罐呼吸排放的氟化氢、氯化氢等酸性尾气经密闭管网收集后接入多级水洗+两级碱液喷淋吸收塔中和净化达标排放。"
            ),
            "emergency_desc": (
                "在氟化氢、氯化氢等高毒及腐蚀性介质生产区与酸碱储罐区布设固定式有毒气体检测报警仪，声光报警信号远传至 24h 值守主控室并与事故排风风机自动联锁（事故排风换气次数≥12 次/h）；"
                "酸碱及含氟介质作业点 15 m 服务半径内设置不间断供水组合式冲淋洗眼器，配套葡萄糖酸钙凝胶、正压式空气呼吸器、重型防化服与现场急救箱。"
            ),
            "sign_locations": "合成车间、酸碱储罐区、洗桶车间、尾气吸收区及泵房入口",
            "conclusion_process_desc": "采用耐腐蚀密闭管道输送、DCS 远传控制及多级水洗碱洗尾气吸收工艺",
            "fallback_prot_rows": [
                ["1", "防毒通风净化", "密闭管道输送+酸性尾气多级水洗+两级碱液喷淋吸收塔", "主体合成车间及酸碱储罐区", "密闭负压收集接水洗+两级碱洗中和吸收达标排放", "新建/依托升级"],
                ["2", "防尘除尘系统", "粉料投料口局部抽风罩及料气分离/微粉收集除尘装置", "固体投料、粉碎及包装工段", "局部负压吸风罩+微粉除尘收集套用", "新建/利旧"],
                ["3", "防噪声与振动", "低噪声机泵风机选型、减振底座及独立隔声控制室", "机泵、空压机、洗桶区及主控室", "基础减振+建筑隔声（降噪15~25 dB(A)）", "同步配套"],
                ["4", "防暑降温保温", "蒸发器、溶解槽及蒸汽管道绝热保温+机械通风空调", "蒸发产热工段及主控化验室", "外表面温度≤50℃；主控室设空调", "同步配套"],
            ],
        }

    if is_adhesive_mixing:
        return {
            "kind": "adhesive_mixing",
            "process_fallback": (
                f"本项目采用聚氨酯热熔胶密闭合胶工艺（主要配置{sample_eq}），以{sample_mat}等为主要原辅材料，"
                "经计量投料、真空除水、温控混合反应、密闭压出、过滤及自动分包装等工序制得成品。"
            ),
            "layout_vertical": (
                "厂区及车间明确划分为密闭合胶反应区、过滤压出包装区、原辅料及成品仓储区与辅助办公区，人流物流分设；"
                "搅拌釜及压出包装工位配套局部负压排风系统，有效防止异氰酸酯及清洗剂（NMP）蒸气无组织扩散。"
            ),
            "process_advancement": (
                f"本项目聚氨酯热熔胶生产依托{sample_eq}等密闭反应与成型装备，实行密闭投料、真空除水反应、温控模温加热及密闭压出过滤包装，"
                "有效减少异氰酸酯与有机清洗剂（NMP）敞口暴露，整体工艺自动化与密闭化水平较高。"
            ),
            "existing_facilities_desc": (
                "现有厂区配套密闭搅拌釜、投料及压出包装工位局部负压排风、有机废气净化装置及设备减振降噪措施随主体产线同步运行。"
            ),
            "hazard_scope_desc": (
                "除主体投料、真空除水反应、压出过滤及分包装工序外，已同步覆盖原辅料仓储搬运、清洗泵清洗维护、废气净化系统及公用辅助设备巡检全环节。"
            ),
            "prediction_controls": "密闭搅拌釜真空操作、投料压出与包装工位局部负压排风罩、有机废气净化处理及机械全面通风措施",
            "abnormal_risk_desc": (
                "正常生产工况下，预计各作业岗位异氰酸酯、清洗剂（NMP）、粉尘及噪声接触水平可满足 GBZ 2.1—2019 与 GBZ 2.2—2007 限值要求；"
                "但在搅拌釜清洗维护、过滤器拆换或局部排风故障等非正常工况下，短时间有机蒸气暴露风险增大，必须严格执行局部强排风与正压/滤毒呼吸防护。"
            ),
            "dust_toxic_controls": (
                "多元醇、异氰酸酯及清洗剂（NMP）等物料在密闭搅拌釜内完成真空除水与混合反应；"
                "投料口、压出过滤及分包装工位配置密闭/半密闭局部负压排风罩捕集微量挥发蒸气与粉尘，统一接入配套有机废气净化装置处理后达标排放，车间同步设置机械全面与事故排风系统。"
            ),
            "emergency_desc": (
                "针对挥发性有机溶剂（如清洗剂）及厂内污水站等气态释放源布设固定式气体检测报警及事故排风联锁（事故排风换气次数≥12 次/h），其余高沸点固态/熔融物料及 <1 t/a 痕量衍生组分依 GBZ/T 223—2009 实施局部负压排风与定期定点采样管控；"
                "在化学品投料及清洗工位 15 m 服务半径内配备组合式冲淋洗眼器、正压式空气呼吸器与现场急救药箱。"
            ),
            "sign_locations": "合胶反应区、过滤包装区、清洗区及化学品仓库入口",
            "conclusion_process_desc": "采用密闭搅拌釜真空除水反应、密闭压出过滤及自动化包装工艺",
            "fallback_prot_rows": [
                ["1", "防毒通风净化", "密闭搅拌釜+投料/压出/包装局部负压排风及有机废气净化系统", "一车间合胶及包装工段", "局部负压排风罩（控制风速≥0.5 m/s）接废气净化装置", "新建/依托升级"],
                ["2", "防尘与全面通风", "粉料投料局部集尘罩及车间全面/事故排风系统", "投料及分包装工段", "局部集尘+事故排风换气≥12次/h", "新建配套"],
                ["3", "防噪声与振动", "低噪声真空泵/搅拌器选型与基础减振降噪", "搅拌釜、真空泵及清洗泵区域", "基础减振+柔性接头", "同步配套"],
                ["4", "防暑降温保温", "搅拌釜/模温机绝热保温层+车间机械通风降温", "合胶加热工段及控制区", "设备表面保温≤50℃；控制区设空调", "同步配套"],
            ],
        }

    # 通用有机化工/树脂合成及其他工业项目：严格依据实际检出设施动态拼接，绝不凭空编造磁力泵/碱洗塔/RTO
    exhaust_routes: list[str] = []
    if has_rto:
        exhaust_routes.append("RRTO/RTO 蓄热焚烧炉")
    if has_scrubber:
        exhaust_routes.append("水洗及碱液喷淋吸收塔")
    if has_carbon:
        exhaust_routes.append("活性炭吸附装置")
    if not exhaust_routes:
        exhaust_routes.append("配套工业废气收集净化装置")
    exhaust_str = "及".join(exhaust_routes)

    dust_str = (
        "固体粉料投料与加工工位设置负压集尘罩并配套脉冲袋式除尘器（或专用集尘装置）；"
        if has_dust_col
        else "固体粉料投料及包装工位配套局部负压集气/除尘装置；"
    )
    transfer_str = (
        "大宗液态原辅材料采用密闭储罐经流量计与密闭管道泵送计量进料，"
        if has_tanks
        else "生产原辅材料优先采用密闭管道输送或机械化密闭投料，"
    )
    control_str = "由 DCS/PLC 系统集中远传监控" if has_dcs else "采用自动化仪表温压监控与联锁控制"

    return {
        "kind": "general_chemical",
        "process_fallback": (
            f"本项目主要依托{sample_eq}等工艺装备，以{sample_mat}等为主要原辅材料，采用密闭计量投料、受控加工反应及成品密闭包装工艺组织生产。"
        ),
        "layout_vertical": (
            f"厂区明确划分为主体生产区、{'仓储及储罐区' if has_tanks else '原辅料及成品仓储区'}、公用辅助环保区及厂前行政办公区，人流物流分设；"
            "竖向设计结合工艺流程实现物料顺畅输送，产热及废气排放工位配套机械排风设施。"
        ),
        "process_advancement": (
            f"本项目{transfer_str}关键工艺温压、液位及搅拌运行参数{control_str}；"
            "仅固体粉料投料、在线取样及成品分装存在间歇半敞口节点并配套局部负压抽风，工艺整体符合清洁生产与源头控害原则。"
        ),
        "existing_facilities_desc": (
            f"现有厂区配套{'脉冲袋式除尘、' if has_dust_col else ''}{exhaust_str}、防爆全面/事故通风风机及设备减振隔声设施随主体装置同步运行，维护点检台账齐全。"
        ),
        "hazard_scope_desc": (
            f"除主体工艺生产、投料、取样与成品包装工序外，已同步覆盖{'储罐装卸、' if has_tanks else '原辅料仓储、'}"
            "环保废气废水处理装置、空压制氮与供热系统、化验分析及设备检维修全环节。"
        ),
        "prediction_controls": f"密闭管道输送、局部负压集气/集尘捕集、{exhaust_str}及自动化监控提升措施",
        "abnormal_risk_desc": (
            "正常生产工况下，预计各作业岗位化学有害因素与粉尘接触浓度可满足 GBZ 2.1—2019 限值要求，巡检岗位 8h 等效声级控制在 85 dB(A) 以内；"
            + (
                f"但在法兰密封失效泄漏、尾气风机故障或{format_confined_action_phrase(confined_carriers)}非正常检维修状态下，局部短时间浓度存在骤升超标风险，必须严格执行气体检测报警联锁与受限空间准入审批。"
                if confined_carriers
                else "但在管阀密封失效泄漏、局部排风故障或停机检维修状态下，局部短时间浓度存在升高风险，必须严格执行气体检测报警联锁与检维修个体防护。"
            )
        ),
        "dust_toxic_controls": (
            f"{transfer_str}{dust_str}"
            f"主体生产、取样及分装工序产生的挥发气体经局部负压排风罩密闭收集后接入{exhaust_str}达标排放，生产厂房同步配套全面及事故机械通风系统。"
        ),
        "emergency_desc": (
            f"在挥发性化学品{'及储罐/工艺区' if has_tanks else '生产与储存区'}设置固定式有毒/可燃气体检测报警仪，"
            "声光报警信号远传至 24h 值守控制室并与事故排风风机自动联锁（事故排风换气次数≥12 次/h，室内外分设手动开关）；"
            "腐蚀性及高毒介质作业点 15 m 服务半径内设置不间断供水组合式冲淋洗眼器，配套正压式空气呼吸器与现场急救箱。"
        ),
        "sign_locations": f"{'主体反应区、储罐区、' if has_tanks else '主体生产区、化学品仓库、'}泵房及环保处理区入口",
        "conclusion_process_desc": f"采用密闭化输送与{'DCS ' if has_dcs else ''}自动化控制工艺",
        "fallback_prot_rows": [
            ["1", "防毒通风净化", f"密闭输送+投料/取样局部排风及{exhaust_str}", "主体工艺车间及储运区", "负压收集（罩口控制风速≥0.5 m/s）接配套废气净化装置", "新建/依托升级"],
            ["2", "防尘除尘系统", "投料口集尘罩及脉冲袋式除尘器", "固体粉料投料及加工包装工段", "密闭集尘罩+脉冲反吹滤袋除尘", "新建/利旧"],
            ["3", "防噪声与振动", "低噪声选型、减振底座、柔性接头及隔声控制室", "动力机泵、空压机、风机及控制室", "设备基础减振+建筑隔声（降噪15~25 dB(A)）", "同步配套"],
            ["4", "防暑降温保温", "产热设备及热媒/蒸汽管道绝热保温层+机械通风空调", "产热工段及中控化验室", "外表面温度≤50℃；控制室设分体/中央空调", "同步配套"],
        ],
    }


def _build_site_spatial_facts(graph: CanonicalProjectGraph) -> list[str]:
    """提取并格式化厂界四至邻接实况与总平面空间方位/卫生间距实证（注入 3.3.1 总平面布置节）。"""
    se = graph.site_env
    out: list[str] = []

    adj_parts: list[str] = []
    for label, val in (
        ("东侧", se.east_adjacent),
        ("南侧", se.south_adjacent),
        ("西侧", se.west_adjacent),
        ("北侧", se.north_adjacent),
    ):
        if val and val.strip():
            clean_v = val.strip().rstrip("。；;，,")
            if clean_v.startswith(label) or clean_v.startswith(f"{label[0]}临"):
                adj_parts.append(clean_v)
            else:
                adj_parts.append(f"{label}邻接{clean_v}")
    if adj_parts:
        sens_tail = (
            f"；周边 500 m 敏感目标核查：{se.sensitive_targets_500m.strip().rstrip('。；;')}"
            if se.sensitive_targets_500m and se.sensitive_targets_500m.strip()
            else ""
        )
        out.append(f"厂界四至邻接实证：{'；'.join(adj_parts)}{sens_tail}。")
    elif se.sensitive_targets_500m and se.sensitive_targets_500m.strip():
        out.append(f"厂区周边环境与间距核查：{se.sensitive_targets_500m.strip().rstrip('。；;')}。")

    clean_spatial_notes: list[str] = []
    for raw_note in se.spatial_layout_notes:
        sn = (raw_note or "").strip().rstrip("。；;，,")
        if sn and sn not in clean_spatial_notes:
            clean_spatial_notes.append(sn)
            if len(clean_spatial_notes) >= 6:
                break
    if clean_spatial_notes:
        out.append(f"总平面建（构）筑物空间方位与卫生间距实证：{'；'.join(clean_spatial_notes)}。")

    dom_w = se.dominant_wind_direction.format_display("").strip() if se.dominant_wind_direction.is_present else ""
    min_w = se.min_freq_wind_direction.format_display("").strip() if se.min_freq_wind_direction.is_present else ""
    if dom_w or min_w:
        w_clauses: list[str] = []
        if dom_w:
            w_clauses.append(f"区域常年主导风向为{dom_w}")
        if min_w:
            w_clauses.append(f"全年最小频率风向为{min_w}（产生有害物质的生产装置布置于最小频率风向上风侧，行政办公区设于下风侧）")
        out.append(f"风向与功能分区匹配核查：{'，'.join(w_clauses)}。")

    return out


def _build_reaction_and_mechanism_facts(
    graph: CanonicalProjectGraph,
    hazards: list,
    *,
    target_line=None,
) -> list[str]:
    """动态构建化学反应方程式/物理工艺机理及中间体副产物实证（100% 由真实实体属性驱动，物理加工厂绝不硬塞化学反应套话）。"""
    lines_to_scan = [target_line] if target_line is not None else list(graph.process_lines)
    explicit_mechs: list[str] = []
    explicit_conds: list[str] = []
    explicit_byps: list[str] = []

    for ln in lines_to_scan:
        if ln is None:
            continue
        for st in ln.steps:
            if st.reaction_equation_or_mechanism and st.reaction_equation_or_mechanism.strip():
                m_txt = st.reaction_equation_or_mechanism.strip().rstrip("。；;")
                entry = f"{st.name}：{m_txt}" if st.name and not st.name.startswith("工艺") else m_txt
                if entry not in explicit_mechs:
                    explicit_mechs.append(entry)
            if st.operating_conditions and st.operating_conditions.strip():
                c_txt = st.operating_conditions.strip().rstrip("。；;")
                if c_txt not in explicit_conds:
                    explicit_conds.append(c_txt)
            for byp in st.intermediate_or_byproducts:
                b_clean = strip_gbz_footnote_suffix((byp or "").strip())
                if b_clean and b_clean not in explicit_byps:
                    explicit_byps.append(b_clean)

    # 同步扫描危害因素来源中明确由副产物/水解/热解推导出的组分
    derived_byps: list[str] = list(explicit_byps)
    for hz in hazards:
        if any(any(k in src for k in ("副产物", "中间体", "水解", "热解", "裂解")) for src in hz.derived_sources):
            cname = strip_gbz_footnote_suffix(hz.canonical_name)
            if cname and cname not in derived_byps and cname != "其他粉尘":
                derived_byps.append(cname)

    facts: list[str] = []
    if explicit_mechs:
        mech_join = "；".join(explicit_mechs[:4])
        cond_suffix = f"（关键操作温压条件：{'；'.join(explicit_conds[:4])}）" if explicit_conds else ""
        is_chem_rxn = any(
            k in mech_join
            for k in ("→", "->", "=", "＝", "反应式", "酯化", "缩聚", "酸解", "中和", "水解", "聚合", "氧化", "还原", "化学合成")
        )
        if is_chem_rxn:
            facts.append(f"工艺反应方程式与核心机理实证：{mech_join}{cond_suffix}。")
        else:
            facts.append(f"物理加工与热熔相变机理实证（不发生主化学合成反应）：{mech_join}{cond_suffix}。")
    else:
        # 基于设备、物料与产线描述严谨区分“化学反应型”、“物理热熔/涂布干燥型”与“冷态机械装配型”
        eq_blob = " ".join(
            f"{e.name} {e.operating_temp_c or ''} {e.operating_pressure_mpa or ''}" for e in graph.equipment
        )
        pl_text = " ".join(f"{ln.name} {ln.process_overview}" for ln in lines_to_scan if ln is not None)
        mat_blob = " ".join(m.name for m in graph.materials[:12])
        temp_samples = list(
            dict.fromkeys(
                f"{e.name}({e.operating_temp_c})"
                for e in graph.equipment
                if e.operating_temp_c and any(ch.isdigit() for ch in e.operating_temp_c)
            )
        )[:3]
        temp_note = f"（代表性温控参数：{'、'.join(temp_samples)}）" if temp_samples else ""

        has_chem_reaction = any(
            k in f"{pl_text} {eq_blob}"
            for k in ("反应釜", "聚合", "缩聚", "酯化", "中和", "酸解", "水解", "合成", "发酵", "化成", "异氰酸")
        )
        has_thermal_phase = any(
            k in f"{pl_text} {eq_blob}"
            for k in ("挤出", "注塑", "热熔", "烘料", "涂布", "烘干", "干燥", "蒸发", "晶析", "烧结", "熔炼")
        )

        if has_chem_reaction:
            facts.append(
                f"化学反应与物质转化机理：工艺过程围绕原料（{mat_blob[:42] or '反应介质'}）在密闭受控装置内完成定向化学合成/中和聚合转化{temp_note}，"
                "气液相挥发源强主要受反应放热温升、真空抽吸负压度及投料/取样压差驱动。"
            )
        elif has_thermal_phase:
            facts.append(
                f"物理相变与热加工传递机理：本工序以物理配料混合、受控加热熔融/干燥相变及机械成型为主{temp_note}，不发生主化学合成反应；"
                "有害因素释放机理主要源于高温热态下溶剂挥发或高分子材料痕量热解单体逸出，以及加热单元热辐射与动力机械噪声传递。"
            )
        else:
            facts.append(
                "物理机械加工与能量传递机理：本过程属常温物理加工、机械成形与装配检验作业，不涉及化学合成反应；"
                "产害机理主要源于高速切削/冲压/传动机械动能摩擦振动辐射噪声，以及连接打磨等工序的局部颗粒物与烟尘释放。"
            )

    if derived_byps:
        facts.append(
            f"反应中间体及特征热解/水解副产物辨识：除直接投加的原辅材料外，结合反应化学计量与热加工条件识别出 {'、'.join(derived_byps[:6])} 等中间体或衍生释放物，已全量纳入接触限值核查与排风净化设计。"
        )

    return facts


def _build_three_stage_exposure_facts(
    graph: CanonicalProjectGraph,
    hazards: list,
    mon_summaries: list,
    *,
    target_line=None,
    max_items: int = 4,
) -> list[str]:
    """按代表性工序/单元组织“1) 危害来源 → 2) 工程密闭与自动化水平 → 3) 接触方式、频次与暴露预测”三段式暴露推演。"""
    focus_hz = [h for h in hazards if h.is_focus_hazard] or hazards
    mon_by_name = {strip_gbz_footnote_suffix(_strip_dust_fraction_suffix(m.factor_name)): m for m in mon_summaries}

    pf_by_kw = [pf for pf in graph.protection_facilities if pf.name]
    prod_posts = [
        p for p in graph.workforce_posts
        if not _ADMIN_OFFICE_RE.search(f"{p.department_or_workshop} {p.post_name}")
        and not _SECURITY_LOGISTICS_RE.search(f"{p.department_or_workshop} {p.post_name}")
    ]

    def _pred_snippet(hz_names: list[str]) -> str:
        clean_nms = [strip_gbz_footnote_suffix(x) for x in hz_names if x][:4]
        measured_bits: list[str] = []
        for nm in clean_nms:
            ms = mon_by_name.get(nm)
            if ms is not None:
                measured_bits.append(f"{nm}类比实测 {ms.min_max_display}（{ms.verdict}）")
        if measured_bits:
            return f"结合{'；'.join(measured_bits[:2])}外推，预计正常工况下岗位呼吸带接触水平符合 GBZ 2.1—2019 / GBZ 2.2—2007 限值要求"
        return "在局部负压捕集与密闭自动控制正常投运条件下，预计稳态作业呼吸带浓（强）度低于 GBZ 2.1—2019 与 GBZ 2.2—2007 职业接触限值"

    deductions: list[str] = []

    # 路径 A：若指定产线包含具名真实工序节点（非泛化页码段如“工艺步骤1”/“工艺流程段1”），按真实工序推演
    meaningful_steps = []
    if target_line is not None and target_line.steps:
        meaningful_steps = [
            st for st in target_line.steps
            if st.name and not re.match(r"^工艺(?:步骤|流程段)\d+", st.name.strip())
        ]

    if meaningful_steps:
        for st in meaningful_steps[:max_items]:
            st_hz = [
                strip_gbz_footnote_suffix(canonicalize_factor_token(x) or x)
                for x in [*st.explicit_hazards_from_source, *st.intermediate_or_byproducts]
                if x
            ]
            if not st_hz:
                st_hz = [strip_gbz_footnote_suffix(h.canonical_name) for h in focus_hz[:3]]
            st_hz = list(dict.fromkeys(st_hz))[:4] or ["噪声"]

            fallback_mats = [m.name for m in graph.materials[:2] if m.name]
            fallback_eqs = [e.name for e in graph.equipment[:2] if e.name]
            src_mats = "、".join(st.input_materials[:3] or fallback_mats) or "工艺原料"
            src_eqs = "、".join(st.equipment_names[:3] or fallback_eqs) or f"{st.name}工段装置"
            cond_tag = f"（{st.operating_conditions}）" if st.operating_conditions else ""
            stage1 = f"依托{src_eqs}{cond_tag}对{src_mats}进行加工转化时伴生或逸散 {'、'.join(st_hz)}"

            encl_lbl = (
                st.enclosure_level.value
                if st.enclosure_level != EnclosureLevel.UNKNOWN
                else "设备密闭结合局部负压排风罩捕集"
            )
            matched_pf = next(
                (pf.name for pf in pf_by_kw if st.name[:2] in (pf.served_locations_or_equipment or "")),
                None,
            )
            stage2 = f"{encl_lbl}" + (f"（配套{matched_pf[:32]}）" if matched_pf else "")

            op_mode = st.worker_operation_mode or "自动化控制与定时巡检操作"
            stage3 = f"实行{op_mode}，{_pred_snippet(st_hz)}"
            deductions.append(
                f"【工序“{st.name}”三段式暴露推演】1) 危害来源：{stage1}；2) 工程密闭与自动化水平：{stage2}；3) 接触方式、频次与暴露预测：{stage3}。"
            )
        return deductions

    # 路径 B：按项目真实代表性生产岗位（或评价单元）聚合设备、密闭等级与班制接触频次构建三段式暴露推演
    kb_dummy_excl = graph.excluded_hazards
    seen_dept_post: set[str] = set()
    for p in prod_posts:
        if len(deductions) >= max_items:
            break
        dp_key = f"{p.department_or_workshop}-{p.post_name}"
        if dp_key in seen_dept_post:
            continue
        seen_dept_post.add(dp_key)

        cleaned_decl = [strip_gbz_footnote_suffix(x) for x in p.declared_hazards if x and x.strip()]
        if cleaned_decl:
            p_hz = list(dict.fromkeys(cleaned_decl))[:4]
        else:
            p_hz = [strip_gbz_footnote_suffix(h.canonical_name) for h in focus_hz[:4]] or ["噪声"]

        matched_eqs = [
            e for e in graph.equipment
            if e.name and (
                (e.workshop_or_line and e.workshop_or_line in p.department_or_workshop)
                or (e.unit_id and e.unit_id == p.unit_id)
                or any(tok in e.name for tok in (p.post_name[:2], p.department_or_workshop[:2]) if len(tok) >= 2)
            )
        ]
        if not matched_eqs:
            matched_eqs = graph.equipment[:3]
        eq_desc = "、".join(dict.fromkeys(e.name for e in matched_eqs[:3])) or "生产工艺装置"

        encl_vals = [e.enclosure_level.value for e in matched_eqs if e.enclosure_level != EnclosureLevel.UNKNOWN]
        matched_pfs = [
            pf.name.split("，")[0]
            for pf in pf_by_kw
            if p.department_or_workshop[:2] in (pf.served_locations_or_equipment or "")
        ]
        if encl_vals:
            encl_str = encl_vals[0]
        elif any(k in f"{p.operation_mode or ''} {eq_desc}" for k in ("DCS", "反应釜", "塔", "储罐")):
            encl_str = "管道密闭输送与DCS/PLC自动化温压联锁，投料取样位设局部负压排风"
        else:
            encl_str = "机台围护密闭、PLC自动控制并配工位局部排风/全面机械通风"
        if matched_pfs:
            encl_str = f"{encl_str}（依托{'、'.join(dict.fromkeys(matched_pfs[:2]))[:34]}）"

        op_str = p.operation_mode or "定时巡检与辅助操作"
        shift_str = p.shift_name or "轮班/常白班"
        dur_str = (
            p.exposure_duration_desc
            or (f"单班接触约 {p.exposure_hours_per_shift:g} h" if p.exposure_hours_per_shift else "间歇巡检操作 2~6 h/班")
        )
        stage1 = f"依托{eq_desc}运行，产生或逸散 {'、'.join(p_hz)}"
        stage3 = f"{shift_str}、{op_str}（{dur_str}），{_pred_snippet(p_hz)}"
        deductions.append(
            f"【“{dp_key}”三段式暴露推演】1) 危害来源：{stage1}；2) 工程密闭与自动化水平：{encl_str}；3) 接触方式、频次与暴露预测：{stage3}。"
        )

    if not deductions:
        top_hz = [strip_gbz_footnote_suffix(h.canonical_name) for h in focus_hz[:4]] or ["噪声"]
        eq_sample = "、".join(dict.fromkeys(e.name for e in graph.equipment[:3])) or "主体生产装置"
        deductions.append(
            f"【主体生产单元三段式暴露推演】1) 危害来源：{eq_sample}生产运行过程涉及 {'、'.join(top_hz)}；"
            "2) 工程密闭与自动化水平：采用设备密闭化、自动化控制与局部负压排风净化协同控害；"
            f"3) 接触方式、频次与暴露预测：操作工以巡检监控及间歇辅助投料分装为主，{_pred_snippet(top_hz)}。"
        )

    _ = kb_dummy_excl
    return deductions


class OHSPreEvalPlugin:
    """职业病危害预评价确定性评价插件（对齐 GBZ/T 196—2025 全颗粒度备案标准）。"""

    report_kind = ReportKind.OHS_PRE_EVAL
    guide_standard = "GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"

    def build_section_tree(self, graph: CanonicalProjectGraph) -> list[SectionDefinition]:
        base_sections = build_pre_eval_sections(graph)
        c_haz = "5" if graph.project_nature.requires_existing_plant else "4"
        upgraded: list[SectionDefinition] = []
        for sec in base_sections:
            if sec.section_code == f"{c_haz}.1.1":
                upgraded.append(
                    sec.model_copy(
                        update={
                            "title": "生产工艺过程职业病危害因素识别",
                        }
                    )
                )
            elif sec.section_code == f"{c_haz}.1.2":
                upgraded.append(
                    sec.model_copy(
                        update={
                            "title": "生产环境、公用辅助及劳动过程中的职业病危害因素识别",
                            "authoring_mode": "llm_guided",
                            "target_chars_range": (420, 680),
                        }
                    )
                )
            elif sec.section_code == f"{c_haz}.1.3":
                upgraded.append(
                    SectionDefinition(
                        section_code=f"{c_haz}.1.3",
                        title="非正常工况、检维修及受限空间作业职业病危害识别",
                        level=3,
                        authoring_mode="llm_guided",
                        standard_basis_clause="GBZ/T 196—2025 §10.2.5.1",
                        target_chars_range=(480, 780),
                    )
                )
                upgraded.append(
                    SectionDefinition(
                        section_code=f"{c_haz}.1.4",
                        title="建设施工及设备安装调试阶段职业病危害分析",
                        level=3,
                        authoring_mode="llm_guided",
                        standard_basis_clause="GBZ/T 196—2025 §10.2.5.1",
                        target_chars_range=(360, 580),
                    )
                )
            else:
                upgraded.append(sec)
        return upgraded

    def evaluate(
        self, graph: CanonicalProjectGraph, kb: StandardsRepository
    ) -> ReportEvaluationBundle:
        graph, _sanitizer_notes = sanitize_project_graph(graph, kb)
        sections = self.build_section_tree(graph)
        hazards = identify_and_profile_hazards(graph, kb)
        focus_hazards = [h for h in hazards if h.is_focus_hazard] or hazards[:25]
        mon_summaries = evaluate_monitoring_compliance(graph, hazards, kb)
        ccps = derive_critical_control_points(graph, hazards, mon_summaries)
        hygiene_grade, hygiene_reason = determine_workshop_hygiene_grade(hazards)
        surv_plan = build_surveillance_plan(hazards, kb)
        gas_det_rows = build_gas_detector_schedule_rows(graph, hazards, kb)
        has_real_gas_detectors = bool(gas_det_rows) and any(
            any(c not in ("—", "-", "", "/") for c in r) for r in gas_det_rows
        )
        pf_ut_blob = " ".join(
            [f"{pf.category} {pf.name} {pf.technical_params or ''} {pf.served_locations_or_equipment}" for pf in graph.protection_facilities]
            + [f"{ut.system_type} {ut.description}" for ut in graph.utilities]
            + [f"{pl.name} {pl.process_overview}" for pl in graph.process_lines]
        )
        has_gas_alarm_defect = any(
            len(r) > 7 and any(k in r[7] for k in ("不符合", "超限", "高于", "超标", "待补配", "待增设"))
            for r in gas_det_rows
        )
        has_missing_dust_collector = (
            any(h.category == "粉尘" for h in hazards)
            and ("活性炭" in pf_ut_blob or bool(graph.protection_facilities))
            and not any(k in pf_ut_blob for k in ("除尘", "集尘", "滤筒", "布袋", "袋式", "旋风", "微粉收集", "水膜"))
        )
        checklists = build_compliance_checklists(
            graph,
            hazards,
            hygiene_grade,
            kb,
            has_real_gas_detectors=has_real_gas_detectors,
            has_gas_alarm_defect=has_gas_alarm_defect,
            has_missing_dust_collector=has_missing_dust_collector,
        )

        has_existing = graph.project_nature.requires_existing_plant
        c_eng = "3" if has_existing else "2"
        c_ana = "4" if has_existing else "3"
        c_haz = "5" if has_existing else "4"
        c_prot = "6" if has_existing else "5"
        c_emg = "7" if has_existing else "6"
        c_ppe = "8" if has_existing else "7"
        c_mgmt = "9" if has_existing else "8"
        c_ccp = "10" if has_existing else "9"
        c_adv = "11" if has_existing else "10"
        c_con = "12" if has_existing else "11"

        tables: list[ReportTableData] = []
        prefix_counter: dict[str, int] = {}
        excluded_norm = {normalize_chem_name(x) for x in graph.excluded_hazards if x and x.strip()}
        loc_short = _extract_location_short(graph)

        # 常用聚合溯源锚点
        ent = graph.enterprise
        enterprise_sources = _collect_sources(
            ent.company_name,
            ent.unified_social_credit_code,
            ent.legal_representative,
            ent.registered_capital,
            ent.plant_location,
            ent.industry_code,
            ent.risk_level,
            graph.project_title,
            graph.approval_doc_code,
            graph.total_investment_wan,
            graph.ehs_investment_wan,
            graph.project_headcount_total,
        )
        doc_fallback_sources = [
            SourceRef(
                doc_id=d.doc_id,
                doc_name=d.file_name,
                category=d.category,
                extractor=ExtractorKind.DOC_PARSER,
            )
            for d in graph.source_documents[:4]
        ]

        def add_table(
            sec_code: str,
            tid: str,
            title: str,
            headers: list[list[str]],
            rows: list[list[str]],
            footnote: str | None = None,
            *,
            prefer_landscape: bool = False,
            sources: list[SourceRef] | None = None,
            data_origin: str = "deterministic_derived",
            origin_label: str | None = None,
        ) -> ReportTableData:
            if not rows:
                rows = [["—"] * len(headers[-1])]
            clean_title = sanitize_table_text_for_publication(title)
            clean_headers = [[sanitize_table_text_for_publication(c) for c in hrow] for hrow in headers]
            clean_rows = [[sanitize_table_text_for_publication(c) for c in r] for r in rows]
            clean_footnote = sanitize_table_text_for_publication(footnote) if footnote else None
            # 对标真实备案稿表号规则：三级子节（如 3.1.2）统一按所属二级节前缀（表3.1-X）连续编号
            num_prefix = ".".join(sec_code.split(".")[:2])
            idx = prefix_counter.get(num_prefix, 0) + 1
            prefix_counter[num_prefix] = idx
            t_num = f"表{num_prefix}-{idx}"
            col_n = len(clean_headers[-1])
            resolved_origin = data_origin if data_origin in _ORIGIN_LABEL_MAP else "deterministic_derived"
            resolved_label = origin_label or _ORIGIN_LABEL_MAP[resolved_origin]
            tb = ReportTableData(
                table_id=tid,
                section_code=sec_code,
                table_number=t_num,
                title=clean_title,
                headers=clean_headers,
                rows=clean_rows,
                footnote=clean_footnote,
                prefer_landscape=prefer_landscape or (col_n >= 8),
                sources=sources or [],
                data_origin=resolved_origin,
                origin_label=resolved_label,
            )
            tables.append(tb)
            return tb

        # ==================== 第 1 章表格 ====================
        uid_to_name = {
            u.unit_id: _clean_unit_or_workshop_display(u.name, None, "主体生产单元")
            for u in graph.evaluation_units
        }

        def _format_unit_subsystems(u) -> str:
            u_clean = _clean_unit_or_workshop_display(u.name, None, "主体生产单元")
            cleaned_subs: list[str] = []
            for sub in u.included_subsystems:
                sc = (sub or "").strip()
                if not sc:
                    continue
                if sc == u_clean or sc == f"{u_clean}：{u_clean}":
                    continue
                if sc.startswith(f"{u_clean}：") or sc.startswith(f"{u_clean}:"):
                    sc = sc.split("：", 1)[-1].split(":", 1)[-1].strip()
                if sc and sc != u_clean and sc not in cleaned_subs:
                    cleaned_subs.append(sc)
            if cleaned_subs:
                return "；".join(cleaned_subs[:6])
            scope_desc = (getattr(u, "scope_description", None) or "").strip()
            # 关联真实建构筑物、设备、工艺线或公辅系统，避免 2 字前缀误碰撞（如“综合车间一”与“综合车间二”）
            derived: list[str] = []
            for pl in graph.process_lines:
                if pl.unit_id == u.unit_id or (len(u_clean) >= 3 and (u_clean in pl.name or pl.name in u_clean)):
                    if pl.name not in derived:
                        derived.append(pl.name)
            for eq in graph.equipment:
                w_line = (eq.workshop_or_line or "").strip()
                if eq.unit_id == u.unit_id or (w_line and (w_line == u_clean or (len(u_clean) >= 3 and (u_clean in w_line or w_line in u_clean)))):
                    if eq.name not in derived:
                        derived.append(eq.name)
                    if len(derived) >= 4:
                        break
            for b in graph.buildings:
                if getattr(b, "unit_id", None) == u.unit_id or (len(u_clean) >= 3 and (u_clean in b.name or b.name in u_clean)):
                    if b.name not in derived:
                        derived.append(b.name)
            if derived:
                return "、".join(derived[:5])
            if scope_desc and scope_desc != u_clean:
                return _trim_complete_clause(scope_desc, 80)
            cat_fallback = {
                "储存及装卸运输": "原辅料仓储、储罐收发及槽车/叉车装卸设施",
                "公用工程与辅助设施": "供配电、给排水、供热、空压制氮及检维修等公用系统",
                "环保与三废治理": "废气收集净化、废水调节中和及固危废暂存设施",
                "分析化验与质检": "理化取样分析室、通风柜及质检试验仪器",
            }.get(u.unit_category or "", f"{u_clean}主体生产装置与工位控制区")
            return cat_fallback

        t_units = add_table(
            "1.4",
            "T_EVAL_UNITS",
            "评价单元划分及范围界定一览表",
            [["序号", "评价单元名称", "单元类别", "主要工程及装置内容", "评价边界说明"]],
            [
                [
                    str(u.seq_no),
                    _clean_unit_or_workshop_display(u.name, None, "主体生产单元"),
                    u.unit_category,
                    _format_unit_subsystems(u),
                    ("纳入本次评价范围" if u.is_in_scope else f"不纳入（{u.exclusion_or_boundary_note or '厂外市政衔接管线'}）"),
                ]
                for u in graph.evaluation_units
            ],
            sources=_collect_sources(graph.evaluation_units, enterprise_sources, doc_fallback_sources),
            data_origin="source_extracted" if graph.evaluation_units else "template_fallback",
        )

        # ==================== 第 2 章表格（改扩建/技改专设） ====================
        t_ex_mgmt = None
        if has_existing and graph.enterprise.existing_plant:
            ep = graph.enterprise.existing_plant
            has_ep_rules = bool(ep.management_rules)
            mgmt_rows = (
                [
                    [
                        str(i + 1),
                        r.category,
                        r.document_title,
                        (
                            r.execution_summary
                            or ("现行有效并常态化执行" if getattr(r, "is_established", True) else "拟随本项目同步修订完善")
                        ),
                    ]
                    for i, r in enumerate(ep.management_rules)
                ]
                if has_ep_rules
                else [
                    ["1", "组织机构与责任制", "职业病防治责任制度、职业卫生管理机构职责", "已建立并运行"],
                    ["2", "告知与警示标识", "职业病危害警示与告知制度", "劳动合同告知及现场标识已设置"],
                    ["3", "防护设施与PPE", "职业病防护设施维护检修制度、防护用品管理制度", "定期点检维护并发放领用"],
                    ["4", "监测与健康监护", "职业病危害日常监测及定期检测制度、职业健康监护管理制度", "委托年度检测与在岗体检"],
                    ["5", "应急与档案培训", "职业病危害事故应急救援预案、职业卫生宣传教育培训及档案管理制度", "按年度计划演练归档"],
                ]
            )
            t_ex_mgmt = add_table(
                "2.2",
                "T_EXISTING_MGMT",
                "现有企业职业卫生管理规章制度及运行情况一览表",
                [["序号", "制度类别", "现行制度/规程名称", "执行现状"]],
                mgmt_rows,
                sources=_collect_sources(ep.management_rules, ep, enterprise_sources),
                data_origin="source_extracted" if has_ep_rules else "template_fallback",
            )

        # ==================== 第 3 章工程分析表格矩阵 ====================
        # 表3.1-1 主要技术经济指标表
        const_mode_str = (
            getattr(ent, "construction_mode_summary", None)
            or (getattr(ent.existing_plant, "construction_mode_summary", None) if ent.existing_plant else None)
            or (
                "依托现有工业厂房及预留场地，不新增厂外征地"
                if has_existing
                else f"规划工业厂房（用地/建筑面积 {graph.gross_floor_area_m2.format_display('按租赁/规划指标')}）"
            )
        )
        decl_hc_int = (
            int(graph.project_headcount_total.value)
            if graph.project_headcount_total.is_present and graph.project_headcount_total.value is not None
            else None
        )
        sum_posts_hc = sum(p.headcount_total for p in graph.workforce_posts)
        is_split_hc = has_existing and decl_hc_int is not None and sum_posts_hc > decl_hc_int
        econ_headcount_disp = (
            f"本项目新增 {decl_hc_int} 人（依托现有全厂关联岗位 {sum_posts_hc} 人编制调配）"
            if is_split_hc
            else graph.project_headcount_total.format_display("依托调配")
        )
        econ_rows = [
            ["1", "项目名称", "—", graph.project_title.format_display("本建设项目")],
            ["2", "建设性质", "—", graph.project_nature.value],
            ["3", "国民经济行业类别", "—", f"{graph.enterprise.industry_code.format_display('')} {graph.enterprise.industry_name.format_display('制造业')}".strip()],
            ["4", "职业病危害风险分类", "—", graph.enterprise.risk_level.format_display("严重")],
            ["5", "项目总投资", "万元", graph.total_investment_wan.format_display("专篇阶段核实")],
            ["6", "职业病防治专项经费概算", "万元", graph.ehs_investment_wan.format_display("纳入工程概算单列保障")],
            ["7", "建设用地及依托方式", "—", _trim_complete_clause(const_mode_str, 260) or "按厂区工程方案配置"],
            ["8", "劳动定员", "人", econ_headcount_disp],
            ["9", "工作制度", "—", "；".join(f"{s.name}（{s.hours_per_shift:g}h/班）" for s in graph.work_shifts) or "生产班组轮班制（8h/班），管理常白班"],
        ]
        t_econ = add_table(
            f"{c_eng}.1.1",
            "T_TECH_ECON",
            "建设项目主要技术经济指标一览表",
            [["序号", "指标名称", "单位", "指标数据及说明"]],
            econ_rows,
            sources=_collect_sources(enterprise_sources, graph.work_shifts, doc_fallback_sources),
            data_origin="source_extracted",
        )

        # 表3.1-2 常年主要气象参数表（严格区分项目材料提取值与地区公开气象统计参考值）
        se = graph.site_env
        region_tag = loc_short if loc_short != "项目所在地" else "项目所在地"
        used_regional_ref = not (
            se.dominant_wind_direction.is_present
            and se.annual_avg_temp_c.is_present
            and se.annual_avg_wind_speed_m_s.is_present
            and se.annual_avg_humidity_pct.is_present
        )

        def _met_cell(tv, ref_val: str) -> str:
            if tv.is_present:
                return tv.format_display(ref_val)
            return f"{ref_val}（{region_tag}气候统计参考值）"

        met_rows = [
            ["1", "气候特征分区", "—", f"{region_tag}所属气候区（具体气象设计参数以当地气象部门统计资料为准）"],
            ["2", "全年主导风向", "—", _met_cell(se.dominant_wind_direction, "按当地常年主导风向核定")],
            ["3", "年平均气温", "℃", _met_cell(se.annual_avg_temp_c, "按当地气象统计核定")],
            ["4", "年平均风速", "m/s", _met_cell(se.annual_avg_wind_speed_m_s, "按当地气象统计核定")],
            ["5", "年平均相对湿度", "%", _met_cell(se.annual_avg_humidity_pct, "按当地气象统计核定")],
            ["6", "自然疫源地及地方病区情况", "—", "非自然疫源地，非地方病高发区"],
        ]
        t_meteo = add_table(
            f"{c_eng}.1.2",
            "T_METEOROLOGY",
            "项目所在地常年主要气象与环境特征一览表",
            [["序号", "项目", "单位", "参数及特征"]],
            met_rows,
            footnote=(
                f"注：带“{region_tag}气候统计参考值”标注项需结合当地气象部门公开常年气候统计资料在设计专篇阶段复核，其余引自企业项目技术文件。"
                if used_regional_ref
                else "注：以上气象参数引自本项目工程及现状评价技术资料。"
            ),
            sources=_collect_sources(
                se,
                se.dominant_wind_direction,
                se.annual_avg_temp_c,
                se.annual_avg_wind_speed_m_s,
                se.annual_avg_humidity_pct,
                ent.plant_location,
            ),
            data_origin="template_fallback" if used_regional_ref else "source_extracted",
        )

        def _fallback_util_desc(sys_name: str) -> str:
            if any(k in sys_name for k in ("给水", "排水", "循环水", "给排水")):
                return "依托现有厂区给水管网供水，生产及生活排水经雨污分流管网分类收集接管处置"
            if any(k in sys_name for k in ("供电", "配电", "应急电源", "UPS")):
                return "依托现有厂区变配电室及高低压配电回路供电（关键控制及应急照明设UPS备用电源）"
            if any(k in sys_name for k in ("供气", "空压", "氮气", "制氮")):
                return "依托现有空压站/制氮机及厂区供气管网输送仪表风及工艺用压缩空气"
            if any(k in sys_name for k in ("固废", "危废")):
                return "依托现有厂区规范化一般固废暂存库与防渗危废暂存间分类暂存并委托有资质单位合规处置"
            if any(k in sys_name for k in ("化验", "质检", "实验")):
                return "依托现有分析化验及质检实验室（配备通风柜与常规理化仪器，承担原料复验与中控取样分析）"
            if any(k in sys_name for k in ("废水", "污水")):
                return "生产及化验废水经厂区预处理后接入工业园区集中污水处理厂达标排放"
            if any(k in sys_name for k in ("仓储", "仓库", "储罐", "装卸")):
                return f"{sys_name}依托现有或按消防及防渗泄漏规范分区设置"
            return f"{sys_name}按总平面布置、职业卫生及防火规范配置"

        def _clean_composition_desc(raw_desc: str | None, sys_name: str) -> str:
            txt = (raw_desc or "").strip()
            if not txt:
                return _fallback_util_desc(sys_name)
            if any(k in sys_name for k in ("化验", "质检", "实验")) and any(
                k in txt for k in ("酯化温度", "釜内温度", "压料阀门", "中间槽")
            ) and not any(k in txt for k in ("通风柜", "实验室", "色谱", "天平", "仪器")):
                return _fallback_util_desc(sys_name)
            is_solid_waste = any(k in sys_name for k in ("固废", "危废"))
            # 清理 PDF 原表串列前缀（如 "排水系统 | 1.雨污..."、"辅助及公用工程 | 给水 |"）与孤立章节数字（如 "4压缩空气"、"24固废处理"）及冗余泛化套话
            cleaned_segments: list[str] = []
            for seg in re.split(r"[；;]+", txt):
                cur = seg.strip()
                if not cur:
                    continue
                if re.search(r"瞄准市场|建厂初期|公司成立于|年\s*\d+\s*月建设", cur):
                    continue
                if re.match(r"^年?\s*\d+(?:\.\d+)?\s*(?:吨/年|t/a)", cur):
                    continue
                cur = re.sub(r"^(?:拟建|本)项目辅助装置主要包括[^。；;\n]*[。；;\n]*", "", cur).strip()
                if not cur:
                    continue
                cur = re.sub(r"^(?:辅助及公用工程|公用辅助工程|公用辅助系统|储运工程)\s*\|\s*", "", cur)
                cur = re.sub(r"^(?:\d+(?:\.\d+)?\s*)?[^|]{1,18}\|\s*", "", cur)
                cur = re.sub(r"\s*\|\s*", "；", cur)
                for sub_s in re.split(r"[；;]+", cur):
                    part = re.sub(
                        r"^\d{1,2}(?![.\d、台套点个层kKmM℃°%])(?=[\u4e00-\u9fff]{2,})",
                        "",
                        sub_s.strip(),
                    ).strip(" ，,：:")
                    if not part or re.fullmatch(r"项目[不未]?", part):
                        continue
                    if re.match(r"^(?:拟建|本)项目辅助装置主要包括", part):
                        continue
                    if is_solid_waste and (
                        re.match(r"^\d+(?:\.\d+)?\s*[\u4e00-\u9fff]{0,16}现有环保处理情况", part)
                        or (
                            any(k in part for k in ("废水", "合成废气", "混酸罐区", "尾气水洗"))
                            and not any(k in part for k in ("固废", "危废", "暂存", "废弃物", "废包装", "委托有资质"))
                        )
                    ):
                        continue
                    if part not in cleaned_segments:
                        cleaned_segments.append(part)
            if not cleaned_segments:
                return _fallback_util_desc(sys_name)
            joined = "；".join(cleaned_segments)
            if re.fullmatch(rf"{re.escape(sys_name)}\s*[（(][^）)]*[）)]", joined):
                return _fallback_util_desc(sys_name)
            if len(joined) <= 180:
                res_s = joined
            else:
                acc: list[str] = []
                cur_len = 0
                for seg_item in cleaned_segments:
                    add_len = len(seg_item) + (1 if acc else 0)
                    if cur_len + add_len <= 180:
                        acc.append(seg_item)
                        cur_len += add_len
                    else:
                        break
                res_s = "；".join(acc) if acc else _trim_complete_clause(joined, 180)
            for _opn, _cls in (("(", ")"), ("（", "）")):
                while res_s.count(_cls) > res_s.count(_opn):
                    _i = res_s.rfind(_cls)
                    res_s = res_s[:_i] + res_s[_i + 1 :]
                while res_s.count(_opn) > res_s.count(_cls):
                    _i = res_s.rfind(_opn)
                    res_s = res_s[:_i] + res_s[_i + 1 :]
            return res_s

        # 表3.1-3 项目组成及公用辅助工程依托利旧表
        comp_rows: list[list[str]] = []
        for u in graph.evaluation_units:
            if not u.is_in_scope:
                continue
            comp_rows.append(
                [
                    u.unit_category,
                    _clean_unit_or_workshop_display(u.name, None, "主体生产单元"),
                    _format_unit_subsystems(u),
                    "改扩建新增与现有装置统筹衔接" if has_existing else "新建配置",
                ]
            )
        for ut in graph.utilities:
            comp_rows.append(
                [
                    "公用及环保工程",
                    ut.system_type,
                    _clean_composition_desc(ut.description, ut.system_type),
                    ut.change_kind.value,
                ]
            )
        t_proj_comp = add_table(
            f"{c_eng}.1.3",
            "T_PROJECT_COMPOSITION",
            "建设项目组成、公用辅助工程及依托利旧情况一览表",
            [["工程类别", "子项/系统名称", "主要工程内容与规模参数", "建设/依托状态"]],
            comp_rows,
            sources=_collect_sources(graph.evaluation_units, graph.utilities, enterprise_sources),
            data_origin="source_extracted" if (graph.evaluation_units or graph.utilities) else "template_fallback",
        )

        # 表3.1-4 岗位设置与劳动定员表
        def _default_op_mode_for_post(post) -> str:
            p_blob = f"{post.department_or_workshop or ''} {post.post_name or ''}"
            if _ADMIN_OFFICE_RE.search(p_blob) or _SECURITY_LOGISTICS_RE.search(p_blob):
                return "行政办公与管理支持（非直接接害）"
            return "自动化监控与现场巡检操作"

        t_posts = add_table(
            f"{c_eng}.1.4",
            "T_WORKFORCE",
            "岗位设置、定员及工作制度一览表",
            [["序号", "部门/车间", "岗位/工种", "定员(人)", "其中女工(人)", "工作班制", "主要作业方式"]],
            [
                [
                    str(i + 1),
                    _clean_unit_or_workshop_display(p.department_or_workshop, uid_to_name, "主体生产车间"),
                    p.post_name,
                    str(p.headcount_total),
                    str(p.headcount_female) if p.headcount_female is not None else "—",
                    p.shift_name or "常白班/轮班",
                    _clean_operation_mode_text(p.operation_mode, _default_op_mode_for_post(p)),
                ]
                for i, p in enumerate(graph.workforce_posts)
            ],
            footnote=(
                (
                    f"注：下表列示本项目关联车间及公辅全部岗位编制共 {sum_posts_hc} 人（{len(graph.workforce_posts)} 个岗位），"
                    f"其中本项目实际新增定员 {decl_hc_int} 人并入对应生产班组协同作业，其余岗位依托现有在册人员统筹配置。"
                    if is_split_hc
                    else f"注：岗位明细汇总共 {sum_posts_hc} 人（全表共 {len(graph.workforce_posts)} 个岗位）。"
                )
                if graph.workforce_posts
                else None
            ),
            sources=_collect_sources(graph.workforce_posts, graph.project_headcount_total, graph.work_shifts),
            data_origin="source_extracted" if graph.workforce_posts else "template_fallback",
        )

        # 表3.2-1 选址符合性检查表
        t_chk_siting = add_table(
            f"{c_eng}.2",
            "T_CHK_SITING",
            "建设项目选址卫生要求符合性检查及评价表",
            [["序号", "卫生要求", "检查依据", "本项目核查情况", "评价"]],
            checklists["siting"],
            sources=_collect_sources(
                ent.plant_location,
                se,
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "§5.1"),
            ),
            data_origin="deterministic_derived",
        )

        # 表3.3-1 建构筑物表 + 表3.3-2 总体布局检查表
        plant_has_tanks_ui = any(
            k in f"{e.name} {e.specification or ''}"
            for e in graph.equipment
            for k in ("储罐", "贮罐", "酸罐")
        ) or any(
            k in (b.name or "") for b in graph.buildings for k in ("储罐", "贮罐", "罐区", "酸罐")
        )
        ep_const_str = (
            (getattr(ent.existing_plant, "construction_mode_summary", None) or "")
            if ent.existing_plant
            else ""
        )
        explicit_no_new_civil = bool(
            re.search(
                r"不涉及新建土建|不新建(?:主体)?(?:生产)?(?:厂房|车间)|无需新建土建|不新增土建|不涉及土建|租赁现有(?:已建)?(?:工业)?厂房",
                f"{const_mode_str} {ep_const_str}",
            )
        )
        t_blds = None
        if graph.buildings:
            t_blds = add_table(
                f"{c_eng}.3.1",
                "T_BUILDINGS",
                "主要建（构）筑物特征参数一览表",
                [["序号", "功能分区", "建(构)筑物名称", "结构/层数", "占地面积(m²)", "建筑面积(m²)", "火灾危险性", "耐火等级", "状态"]],
                [
                    [
                        str(i + 1),
                        (
                            "仓储区"
                            if b.functional_zone == "仓储罐区" and not plant_has_tanks_ui and "罐" not in (b.name or "")
                            else b.functional_zone
                        ),
                        b.name,
                        f"{b.structure_type or '—'} / {b.floors or '—'}",
                        f"{b.footprint_area_m2:g}" if b.footprint_area_m2 is not None else "—",
                        f"{b.gross_floor_area_m2:g}" if b.gross_floor_area_m2 is not None else "—",
                        b.fire_hazard_class or "—",
                        b.fire_resistance_grade or "—",
                        (
                            "依托现有（租赁既有厂房）"
                            if explicit_no_new_civil
                            and b.change_kind == AssetChangeKind.NEWLY_BUILT
                            and not any(k in (b.name or "") for k in ("储罐", "罐区", "棚"))
                            else b.change_kind.value
                        ),
                    ]
                    for i, b in enumerate(graph.buildings)
                ],
                prefer_landscape=True,
                sources=_collect_sources(graph.buildings, enterprise_sources),
                data_origin="source_extracted",
            )

        t_chk_layout = add_table(
            f"{c_eng}.3.2",
            "T_CHK_LAYOUT",
            "建设项目总体布局符合性检查及评价表",
            [["序号", "卫生要求", "检查依据", "本项目核查情况", "评价"]],
            checklists["layout"],
            sources=_collect_sources(
                graph.buildings,
                se,
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "§5.2"),
                _kb_source("GB 50187—2012", "《工业企业总平面设计规范》"),
            ),
            data_origin="deterministic_derived",
        )

        # 表3.4-1 产品方案及产能变化表 + 表3.4-2 原辅材料表
        has_products = bool(graph.products)
        prod_rows = (
            [
                [
                    str(i + 1),
                    pr.name,
                    pr.specification or "合格品",
                    f"{pr.capacity_before:g}" if pr.capacity_before is not None else ("0" if not has_existing else "—"),
                    (f"{pr.capacity_delta:+g}" if pr.capacity_delta is not None else "—"),
                    f"{pr.capacity_after:g}" if pr.capacity_after is not None else "按设计规模",
                    pr.unit,
                ]
                for i, pr in enumerate(graph.products)
            ]
            if has_products
            else [["1", graph.project_title.format_display("本项目产品"), "工业合格品", "—", "按立项规模", "按立项规模", "t/a"]]
        )
        t_prods = add_table(
            f"{c_eng}.4",
            "T_PRODUCTS",
            "建设项目产品方案及建设前后产能变化对照表",
            [["序号", "产品/副产品名称", "规格/主要指标", "现有产能", "本次变化量", "建成后产能", "单位"]],
            prod_rows,
            sources=_collect_sources(graph.products, graph.project_title, enterprise_sources),
            data_origin="source_extracted" if has_products else "template_fallback",
        )

        def _clean_mat_composition(m) -> str:
            comp_txt = (m.composition_pct or "").strip() or "—"
            if "盐酸" in (m.name or "") and m.physical_state == PhysicalState.LIQUID and "37%" not in comp_txt:
                m_pct = re.search(r"(\d+(?:\.\d+)?)\s*%", comp_txt)
                if m_pct and float(m_pct.group(1)) >= 40.0:
                    comp_txt = f"{comp_txt}（注：常压商品盐酸极限浓度约37%，原件数值疑为笔误，设计专篇须核实）"
            return comp_txt

        mat_names_joined = " ".join(m.name for m in graph.materials)
        derived_trace_items = [
            h.canonical_name
            for h in hazards
            if h.category == "化学有害因素"
            and h.canonical_name in ("甲基丙烯酸甲酯", "甲醇")
            and h.canonical_name not in mat_names_joined
            and any("穿透" in s or "水解" in s or "裂解" in s for s in h.derived_sources)
        ]
        mat_footnote = None
        if graph.materials:
            mat_footnote = f"注：全项目登记原辅材料共计 {len(graph.materials)} 项，上表全量列示各项原辅材料及用量参数。"
            if derived_trace_items:
                mat_footnote += f" 此外，丙烯酸酯类/甲氧基硅烷等树脂或偶联剂组分在热加工、固化及微量水解反应环节可衍生或释放{'、'.join(derived_trace_items)}（已在第5章危害识别、毒理与接触限值中并表溯源）。"

        t_mats = add_table(
            f"{c_eng}.4",
            "T_MATERIALS",
            "主要原辅材料用量、物态及储存情况一览表",
            [["序号", "物料名称", "物态", "规格/主要组分", "年耗用量", "最大储量", "包装及储运方式"]],
            [
                [
                    str(i + 1),
                    m.name,
                    format_material_state_display(m),
                    _clean_mat_composition(m),
                    m.annual_usage.format_display("按配方核定"),
                    m.max_storage_amount.format_display("—"),
                    m.packaging_and_transport or "密闭包装/输送",
                ]
                for i, m in enumerate(graph.materials)
            ],
            footnote=mat_footnote,
            sources=_collect_sources(graph.materials, [m.annual_usage for m in graph.materials[:10]], doc_fallback_sources),
            data_origin="source_extracted" if graph.materials else "template_fallback",
        )

        phys_chem_rows = build_physicochemical_table_rows(graph, hazards)
        t_physchem = add_table(
            f"{c_eng}.4",
            "T_PHYSICOCHEM",
            "主要化学物质及原辅材料组分理化与挥发特征一览表",
            [["序号", "物质名称", "CAS号", "分子量", "沸点(℃)", "闪点(℃)", "20℃饱和蒸气压(kPa)", "相对蒸气密度(空气=1)", "挥发/扬尘逸散特征判定"]],
            phys_chem_rows,
            footnote=(
                f"注：共核查列示 {len(phys_chem_rows)} 项代表性化学物质及原辅材料组分理化常数（依据化学品安全技术说明书 SDS 与工业化学物理化数据库），用于指导局部排风罩选型、气体报警仪安装高度及 GB 2890 呼吸过滤件选型。"
                if phys_chem_rows
                else "注：本项目以物理机械加工为主，原辅材料无重点挥发性化学组分理化参数条目。"
            ),
            prefer_landscape=True,
            sources=_collect_sources(
                graph.materials[:8],
                _kb_source("GBZ 2.1—2019", "《工作场所有害因素职业接触限值 第1部分：化学有害因素》"),
            ),
            data_origin="kb_matched",
        )

        def _clean_eq_temp_display(eq_name: str, temp_str: str | None) -> str | None:
            if not temp_str:
                return None
            if "/" in temp_str and not re.search(r"炉|窑|RTO|RRTO|焚烧|煅烧|熔融|裂解", eq_name or ""):
                parts = [p.strip() for p in temp_str.split("/") if p.strip()]
                parsed_nums: list[tuple[str, float]] = []
                for pt in parts:
                    m_n = re.search(r"-?\d+(?:\.\d+)?", pt)
                    if m_n:
                        parsed_nums.append((pt, float(m_n.group(0))))
                if any(v <= 150.0 for _, v in parsed_nums) and any(v >= 450.0 for _, v in parsed_nums):
                    kept = [pt for pt, v in parsed_nums if v < 450.0]
                    if kept:
                        return " / ".join(kept)
            return temp_str

        # 表3.6-1 主要生产及公辅设备表 + 表3.6-2 工艺与设备布局检查表（严禁泄漏 U01_MAIN 或填充虚构材质/温压）
        t_equips = add_table(
            f"{c_eng}.6",
            "T_EQUIPMENT",
            "主要生产及公辅设备配置一览表",
            [["序号", "所属车间/单元", "位号", "设备名称", "规格型号", "材质", "数量(台/套)", "操作温压参数", "状态"]],
            [
                [
                    str(i + 1),
                    _clean_unit_or_workshop_display(eq.workshop_or_line or eq.unit_id, uid_to_name, "主体生产车间"),
                    eq.tag_no or "—",
                    eq.name,
                    eq.specification or "—",
                    eq.construction_material or "—",
                    str(eq.quantity_total),
                    " / ".join(x for x in (_clean_eq_temp_display(eq.name, eq.operating_temp_c), eq.operating_pressure_mpa) if x) or "—",
                    eq.change_kind.value,
                ]
                for i, eq in enumerate(graph.equipment)
            ],
            footnote=(
                f"注：全项目主要生产及公辅环保设备台账共计 {len(graph.equipment)} 项（合计 {sum(e.quantity_total for e in graph.equipment)} 台/套），上表全量列示。"
                if graph.equipment
                else None
            ),
            prefer_landscape=True,
            sources=_collect_sources(graph.equipment, doc_fallback_sources),
            data_origin="source_extracted" if graph.equipment else "template_fallback",
        )

        t_chk_equip = add_table(
            f"{c_eng}.6",
            "T_CHK_EQUIP_LAYOUT",
            "生产工艺与设备布局符合性检查及评价表",
            [["序号", "卫生要求", "检查依据", "本项目核查情况", "评价"]],
            checklists["proc_equip"],
            sources=_collect_sources(
                graph.equipment,
                graph.process_lines,
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "§6.1"),
                _kb_source("GB 5083—2023", "《生产设备安全卫生设计总则》"),
            ),
            data_origin="deterministic_derived",
        )

        # 表3.7-1 采光照明设计标准表 + 表3.7-2 建筑卫生学检查表
        t_illum = add_table(
            f"{c_eng}.7",
            "T_ILLUMINATION_STD",
            "主要工作场所人工照明照度标准值对照表（依据 GB/T 50034—2024）",
            [["序号", "工作场所/功能区域", "参考平面及其高度", "照度标准值(lx)", "照明方式与灯具选型要求"]],
            [
                ["1", "主体生产加工及工艺操作区", "0.75m 水平面", "200~300", "一般照明+局部照明（防爆区采用防爆LED灯，腐蚀区采用防腐防水灯）"],
                ["2", "DCS 中央控制室、分析化验室", "0.75m 水平面", "300~500", "无眩光均匀照明，配不间断应急电源"],
                ["3", "原料及成品仓库、储罐装卸区", "地面 / 0.75m 水平面", "100~150", "分区防爆/防潮照明"],
                ["4", "配电室、空压机房、水泵房", "0.75m 水平面", "200", "一般照明+备用应急照明"],
                ["5", "车间疏散走道及安全出口", "地面", "≥5.0（应急）", "自带蓄电池疏散指示与应急照明灯"],
            ],
            sources=[_kb_source("GB/T 50034—2024", "《建筑照明设计标准》")],
            data_origin="kb_matched",
        )

        t_chk_bldg = add_table(
            f"{c_eng}.7",
            "T_CHK_BLDG_HYGIENE",
            "厂房建筑卫生学设计符合性检查及评价表",
            [["序号", "卫生要求", "检查依据", "本项目核查情况", "评价"]],
            checklists["bldg_hyg"],
            sources=_collect_sources(
                graph.buildings,
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "§6.2"),
                _kb_source("GB 50019—2015", "《工业建筑供暖通风与空气调节设计规范》"),
            ),
            data_origin="deterministic_derived",
        )

        # 表3.8-1 车间卫生特征分级标准表 + 表3.8-2 辅助用室检查表（按 1~4 级精确对齐列位！）
        if "1级" in hygiene_grade:
            hyg_verdict_cells = [f"★ 主体车间：{hygiene_grade}", "主体非高毒区：2级", "公辅/机修/仓储：3级", "行政办公及中控：4级"]
        elif "2级" in hygiene_grade:
            hyg_verdict_cells = ["不涉及", f"★ 主体生产车间：{hygiene_grade}", "公辅/仓储车间：3级", "行政办公及中控：4级"]
        elif "3级" in hygiene_grade:
            hyg_verdict_cells = ["不涉及", "不涉及", f"★ 主体生产车间：{hygiene_grade}", "行政办公及中控：4级"]
        else:
            hyg_verdict_cells = ["不涉及", "不涉及", "不涉及", f"★ 主体生产及办公区：{hygiene_grade}"]

        t_hyg_grade = add_table(
            f"{c_eng}.8",
            "T_HYGIENE_GRADE",
            "工业企业车间卫生特征分级标准及本项目判定一览表（依据 GBZ 1—2010）",
            [["卫生特征分级", "1级", "2级", "3级", "4级"]],
            [
                [
                    "有毒物质特征",
                    "极易经皮肤吸收引起急性中毒的剧毒物质（如四乙基铅、有机磷剧毒物等）",
                    "其他《高毒物品目录》物质、易经皮肤吸收或具强腐蚀刺激性化学物（含生产性高温作业）",
                    "其他低毒化学物质",
                    "不接触生产性毒物与高温",
                ],
                ["粉尘及一般污染特征", "—", "高分散度剧烈污染粉尘", "一般生产性粉尘、易污染衣服油污", "一般清洁作业"],
                ["车间浴室设置要求", "必须设置淋浴室", "必须设置淋浴室", "宜设置淋浴室（或集中浴室）", "可不设车间浴室"],
                ["更/存衣室设置要求", "便服室、工作服室分室设置", "便服、工作服分室或同室分柜存放", "同室分柜存放", "设一般存衣柜"],
                ["本项目判定结果", *hyg_verdict_cells],
            ],
            sources=_collect_sources(
                graph.auxiliary_facilities,
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "§7.1 表5"),
            ),
            data_origin="deterministic_derived",
        )

        aux_summary, aux_quant_rows = build_auxiliary_room_quant_rows(graph, hygiene_grade)
        t_aux_quant = add_table(
            f"{c_eng}.8",
            "T_AUX_ROOM_QUANT",
            "车间卫生辅助用室及生活用室按最大班定员定量配置核算表（依据 GBZ 1—2010 第7章）",
            [["序号", "辅助用室类别", "核算基数与适用条款", "GBZ 1—2010 配置定额标准", "定量配置下限/推荐值", "现状核查与深化设计要求"]],
            aux_quant_rows,
            footnote=(
                f"注：{aux_summary['headcount_source']}；{aux_summary['shift_basis']}；"
                f"折算人数基数为 ⌈0.93×{aux_summary['max_shift_headcount']}⌉={aux_summary['calc_base_headcount']} 人；"
                f"{aux_summary['gender_basis']}。"
            ),
            sources=_collect_sources(
                graph.auxiliary_facilities,
                graph.workforce_posts[:4],
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "第7章"),
            ),
            data_origin="deterministic_derived",
        )

        t_chk_aux = add_table(
            f"{c_eng}.8",
            "T_CHK_AUX_ROOMS",
            "辅助用室设置符合性检查及评价表",
            [["序号", "卫生要求", "检查依据", "本项目核查情况", "评价"]],
            checklists["aux_room"],
            sources=_collect_sources(
                graph.auxiliary_facilities,
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "§7.1~7.5"),
            ),
            data_origin="deterministic_derived",
        )

        # ==================== 第 4 章类比调查与检测表格 ====================
        tech_profile = _summarize_project_tech_profile(graph, hazards)
        rep_mat_names_dedup = list(
            dict.fromkeys(re.sub(r"\s+", "", m.name).strip() for m in graph.materials if m.name and m.name.strip())
        )
        ab = graph.analogous_benchmark
        ab_disp = (
            ab.analogous_project_name.format_display(ab.analogous_company_name.format_display("同行业同类生产装置"))
            if ab
            else "同行业同类生产装置"
        )
        proj_scale_parts = [
            f"{pr.name} {pr.capacity_after if pr.capacity_after is not None else (pr.capacity_delta or '')}{pr.unit}".strip()
            for pr in graph.products[:3]
            if pr.name
        ]
        proj_scale_str = "；".join(proj_scale_parts) if proj_scale_parts else "按备案设计产能"
        ab_scale_str = (ab.products_and_scale or "同类产品生产装置").strip() if ab else "同类产品生产装置"

        def _parse_first_tonnage(txt: str) -> float | None:
            m_t = re.search(r"(\d+(?:\.\d+)?)\s*(万)?\s*(?:t/a|吨/年|t)", txt, re.IGNORECASE)
            if not m_t:
                return None
            v = float(m_t.group(1))
            return v * 10000.0 if m_t.group(2) else v

        proj_tons_cmp = _parse_first_tonnage(proj_scale_str)
        ab_tons_cmp = _parse_first_tonnage(ab_scale_str)
        if proj_tons_cmp is not None and ab_tons_cmp is not None and ab_tons_cmp > 0:
            if proj_tons_cmp < ab_tons_cmp * 0.8:
                scale_verdict = "本项目产能小于类比装置（源强偏保守可控）"
            elif proj_tons_cmp > ab_tons_cmp * 1.2:
                scale_verdict = "本项目产能大于类比装置（须按规模放大校核排风余量）"
            else:
                scale_verdict = "产能规模相当"
        else:
            scale_verdict = "同类产品方案"

        proj_shift_summary = (
            "；".join(f"{s.name}（{s.hours_per_shift:g}h/班）" for s in graph.work_shifts)
            or "轮班/常白班"
        )
        ab_shift_summary = (ab.workforce_and_shifts if ab and ab.workforce_and_shifts else "同厂区/同气候带运行").strip()

        def _extract_shift_regimen_tag(txt: str) -> str:
            if "四班两" in txt or "12h" in txt.lower() or "12小时" in txt:
                return "4B2D_12H"
            if "四班三" in txt:
                return "4B3D_8H"
            if "三班" in txt:
                return "3B_8H"
            if "两班" in txt or "二班" in txt:
                return "2B"
            if "常白" in txt or "单班" in txt or "白班" in txt:
                return "1B_DAY"
            return ""

        proj_reg_tag = _extract_shift_regimen_tag(proj_shift_summary)
        ab_reg_tag = _extract_shift_regimen_tag(ab_shift_summary)
        if proj_reg_tag and ab_reg_tag and proj_reg_tag != ab_reg_tag:
            shift_cmp_verdict = "存在差异（班制与日接触时长不同，须折算比较）"
        else:
            shift_cmp_verdict = "基本一致" if (ab and ab.workforce_and_shifts) else "同地域同气候条件"

        ab_prot_clean = (
            _strip_currency_phrases(ab.protection_facilities_summary)
            if (ab and ab.protection_facilities_summary)
            else "配备同类局部排风、净化及应急救援设施"
        ) or "配备同类局部排风、净化及应急救援设施"

        ab_raw_summary = (ab.raw_materials_summary if ab and ab.raw_materials_summary else "").strip()
        ab_proc_summary = (ab.process_and_equipment_summary if ab and ab.process_and_equipment_summary else "").strip()
        mat_overlap_cnt = sum(1 for rm in rep_mat_names_dedup[:8] if rm and rm in ab_raw_summary)
        if not ab_raw_summary:
            mat_verdict = "原件未单列类比原料清单，结合化学物性对比分析"
        elif mat_overlap_cnt >= 2:
            mat_verdict = "核心原辅料一致或属同系物"
        else:
            mat_verdict = "存在物料差异（已对类比缺测物质改用半定量接触指数法评估）"

        ind_verdict = (
            "属同一工业大类"
            if (ab and getattr(ab, "analogous_company_name", None) and ab.analogous_company_name.is_present)
            else "同类生产工艺（跨类比工程引用）"
        )
        proc_verdict = (
            "密闭化与工艺特征相近"
            if (ab_proc_summary and any(k in ab_proc_summary for k in ("密闭", "反应", "挤出", "搅拌", "自动", "包装")))
            else "局部工序及设备型式存在差异，预测时予以逐项修正"
        )
        prot_verdict = (
            "均配置局部排风与个体防护设施"
            if ab_prot_clean
            else "防护配置口径须以本项目专篇核算为准"
        )
        comp_diff_warn = (
            "注：类比工程仅作为同类型工况暴露水平参考；针对原料组分、产能或设备密闭度与类比项目存在差异的物质，均结合本项目工程源强独立核算，不直接照搬类比合格结论。"
        )
        t_comp = add_table(
            f"{c_ana}.1",
            "T_COMPARABILITY",
            "建设项目与类比项目多维可比性对照表",
            [["类比对照指标", "本项目情况", "类比项目情况", "可比性判定"]],
            [
                ["企业及工程名称", f"{graph.enterprise.company_name.format_display('建设单位')}{graph.project_title.format_display('本建设项目')}", ab_disp, "同地域/同类主体"],
                ["国民经济行业分类", f"{graph.enterprise.industry_code.format_display('')} {graph.enterprise.industry_name.format_display('制造业')}", "同国民经济行业小类或相邻化工/制造门类", ind_verdict],
                ["产品方案与生产规模", proj_scale_str, ab_scale_str, scale_verdict],
                ["主要原辅材料", f"涉及 {'、'.join(rep_mat_names_dedup[:6])} 等 {len(graph.materials)} 项", ab_raw_summary or "核心生产原辅材料体系相近", mat_verdict],
                ["生产工艺与自动化水平", f"采用机械化/密闭化与自动化控制（共 {len(graph.process_lines)} 条主工艺路线）", ab_proc_summary or "同类型工艺装置及自动化控制", proc_verdict],
                ["职业病防护与应急方式", tech_profile["prediction_controls"], ab_prot_clean, prot_verdict],
                ["工作班制与气候条件", f"定员 {graph.project_headcount_total.format_display('按设计编制')}（{proj_shift_summary}），位于{loc_short}", ab_shift_summary, shift_cmp_verdict],
            ],
            footnote=comp_diff_warn,
            sources=_collect_sources(ab, enterprise_sources, graph.monitoring_datasets),
            data_origin="deterministic_derived",
        )

        # 表4.2-1 类比工作日写实表：优先输出原件真实类比写实行（ab.workday_survey_rows）；若无则诚实改标为拟建项目作业方式与预期接触时长表！
        ab_real_workday_rows = [list(r) for r in (getattr(ab, "workday_survey_rows", None) or []) if len(r) == 9]
        has_real_analog_workday = bool(ab_real_workday_rows)
        survey_rows: list[list[str]] = []
        if has_real_analog_workday:
            survey_rows = ab_real_workday_rows
        else:
            for i, p in enumerate(graph.workforce_posts):
                role_kind, post_hz_list, default_op = _infer_post_hazards(
                    p, hazards, focus_hazards, kb, graph.excluded_hazards, graph=graph
                )
                clean_p_op = _clean_operation_mode_text(p.operation_mode, default_op)
                if role_kind == "admin_office":
                    op_desc = "行政办公与计算机视屏作业"
                    dur_desc = "常白班办公（非直接接害）"
                    labor_desc = "Ⅰ级（轻体力劳动）"
                elif role_kind == "security_logistics":
                    op_desc = "厂区出入口值守与外围巡检"
                    dur_desc = "轮班值守（非直接接害）"
                    labor_desc = "Ⅰ级（轻体力劳动）"
                elif role_kind == "dcs_control":
                    op_desc = clean_p_op
                    dur_desc = p.exposure_duration_desc or "控制室监盘为主，定时巡检约 1~2 h/班"
                    labor_desc = "Ⅰ级（轻体力劳动）"
                elif role_kind == "workshop_mgmt":
                    op_desc = clean_p_op
                    dur_desc = p.exposure_duration_desc or "间歇巡检 1~2 h/班"
                    labor_desc = "Ⅰ级（轻体力劳动）"
                else:
                    op_desc = clean_p_op
                    dur_desc = p.exposure_duration_desc or "2~6 h/班（巡检间歇接触）"
                    labor_desc = "Ⅰ~Ⅱ级（轻/中等体力劳动）"
                survey_rows.append(
                    [
                        str(i + 1),
                        _clean_unit_or_workshop_display(p.department_or_workshop, uid_to_name, "主体生产车间"),
                        p.post_name,
                        str(p.headcount_total),
                        p.shift_name or "轮班/常白班",
                        op_desc,
                        "、".join(post_hz_list[:6]),
                        dur_desc,
                        labor_desc,
                    ]
                )
        workday_table_title = (
            "类比企业代表性岗位工作日写实及体力劳动强度调查表"
            if has_real_analog_workday
            else "拟建项目各岗位作业方式与预期接触时长分析表"
        )
        t_workday = add_table(
            f"{c_ana}.2",
            "T_ANALOG_WORKDAY",
            workday_table_title,
            [["序号", "车间/区域", "岗位/工种", "人数", "班制", "主要作业内容与方式", "主要接触职业病危害因素", "接触时间/频次", "体力劳动强度"]],
            survey_rows,
            footnote=(
                "注：上表引自类比企业现场工作日写实原始调查记录。"
                if has_real_analog_workday
                else "注：类比装置未单列工作日写实原始记录，本表依据拟建项目岗位编制与同类工艺操作规程梳理预期作业方式与接触时长。"
            ),
            prefer_landscape=True,
            sources=_collect_sources(graph.workforce_posts, ab),
            data_origin="source_extracted" if has_real_analog_workday else ("deterministic_derived" if graph.workforce_posts else "template_fallback"),
        )

        # 表4.3 类比检测明细与汇总表（当 len(all_recs)==0 时不挂载空白全“—”表，改为 1 张《类比项目职业病危害检测合规情况核查表》）
        all_recs = []
        for ds in graph.monitoring_datasets:
            for r in ds.records:
                canon_r = canonicalize_factor_token(r.factor_name_raw)
                if not canon_r:
                    continue
                base_r = _strip_dust_fraction_suffix(canon_r)
                if (
                    normalize_chem_name(canon_r) in excluded_norm
                    or normalize_chem_name(base_r) in excluded_norm
                ):
                    continue
                all_recs.append(r)

        chem_dust_recs = [
            r for r in all_recs
            if r.unit not in ("dB(A)", "℃", "kV/m")
            and not any(pf in (canonicalize_factor_token(r.factor_name_raw) or r.factor_name_raw) for pf in PHYSICAL_FACTORS_CANONICAL)
        ]
        phys_recs = [r for r in all_recs if r not in chem_dust_recs]

        hz_lookup = {h.raw_name: h for h in hazards} | {h.canonical_name: h for h in hazards}
        mon_sources = _collect_sources(
            graph.monitoring_datasets,
            [r for r in all_recs[:12]],
            _kb_source("GBZ 2.1—2019", "《工作场所有害因素职业接触限值 第1部分：化学有害因素》"),
            _kb_source("GBZ 2.2—2007", "《工作场所有害因素职业接触限值 第2部分：物理因素》"),
        )

        chem_detail_rows: list[list[str]] = []
        chem_exceed_details: list[str] = []
        for i, r in enumerate(chem_dust_recs):
            oel_disp_r, verdict_r, _, _, _ = evaluate_single_monitoring_record(r, kb, hz_lookup)
            canon_nm = canonicalize_factor_token(r.factor_name_raw) or r.factor_name_raw
            pt_nm = r.sampling_point or r.post_name or r.workshop_or_area or "作业巡检位"
            if "超标" in verdict_r or "不符合" in verdict_r:
                detail = f"{pt_nm}{canon_nm}实测 {r.raw_result_text} {r.unit}".strip()
                if detail not in chem_exceed_details:
                    chem_exceed_details.append(detail)
            chem_detail_rows.append(
                [
                    str(i + 1),
                    r.workshop_or_area,
                    r.sampling_point or r.post_name or "作业巡检位",
                    canon_nm,
                    f"{r.exposure_hours_per_day:g}" if r.exposure_hours_per_day is not None else "—",
                    r.metric_type,
                    f"{r.raw_result_text} {r.unit}".strip(),
                    format_pe_display(oel_disp_r),
                    verdict_r,
                ]
            )

        phys_detail_rows: list[list[str]] = []
        phys_exceed_details: list[str] = []
        for i, r in enumerate(phys_recs):
            oel_disp_r, verdict_r, _, _, has_oel_r = evaluate_single_monitoring_record(r, kb, hz_lookup)
            if not has_oel_r:
                oel_disp_r = (
                    "85 dB(A)" if "噪声" in r.factor_name_raw
                    else ("5 kV/m" if "工频" in r.factor_name_raw else "按体力劳动强度分级限值")
                )
            canon_nm = canonicalize_factor_token(r.factor_name_raw) or r.factor_name_raw
            pt_nm = r.sampling_point or r.post_name or r.workshop_or_area or "设备巡检位"
            if "超标" in verdict_r or "不符合" in verdict_r:
                detail = f"{pt_nm}{canon_nm}实测 {r.raw_result_text} {r.unit}".strip()
                if detail not in phys_exceed_details:
                    phys_exceed_details.append(detail)
            phys_res_disp = f"{r.metric_type}: {r.raw_result_text} {r.unit}".strip()
            extra_phys_bits: list[str] = []
            if getattr(r, "laeq_text", None) and r.laeq_text not in phys_res_disp:
                extra_phys_bits.append(f"LAeq={r.laeq_text}")
            if getattr(r, "exposure_time_rate_pct", None) is not None:
                extra_phys_bits.append(f"接触时间率={r.exposure_time_rate_pct:g}%")
            if extra_phys_bits:
                phys_res_disp = f"{phys_res_disp}（{'，'.join(extra_phys_bits)}）"
            phys_detail_rows.append(
                [
                    str(i + 1),
                    r.workshop_or_area,
                    r.sampling_point or r.post_name or "设备巡检位",
                    canon_nm,
                    f"{r.exposure_hours_per_day:g}" if r.exposure_hours_per_day is not None else "—",
                    phys_res_disp,
                    oel_disp_r,
                    verdict_r,
                ]
            )

        t_mon_chem: ReportTableData | None = None
        t_mon_phys: ReportTableData | None = None
        t_mon_sum: ReportTableData | None = None
        t_mon_compliance: ReportTableData | None = None

        if all_recs:
            if chem_detail_rows:
                t_mon_chem = add_table(
                    f"{c_ana}.3",
                    "T_MON_CHEM_DETAIL",
                    "类比工作场所空气中化学有害因素及粉尘检测结果一览表",
                    [["序号", "车间/区域", "检测岗位/采样点", "检测项目", "接触时间(h/d)", "指标类型", "检测结果", "职业接触限值", "结果判定"]],
                    chem_detail_rows,
                    footnote=f"注：类比化学毒物及粉尘实测记录共计 {len(chem_dust_recs)} 点次，上表全量列示。",
                    prefer_landscape=True,
                    sources=_collect_sources(graph.monitoring_datasets, chem_dust_recs[:10]),
                    data_origin="source_extracted",
                )

            if phys_detail_rows:
                t_mon_phys = add_table(
                    f"{c_ana}.3",
                    "T_MON_PHYS_DETAIL",
                    "类比工作场所物理因素（噪声、高温、工频电场等）测量结果一览表",
                    [["序号", "车间/区域", "测量岗位/点位", "物理因素", "接触时间(h/d)", "测量指标与结果", "职业接触限值(GBZ 2.2)", "结果判定"]],
                    phys_detail_rows,
                    footnote=f"注：类比物理因素实测记录共计 {len(phys_recs)} 点次，上表全量列示。",
                    prefer_landscape=True,
                    sources=_collect_sources(graph.monitoring_datasets, phys_recs[:10]),
                    data_origin="source_extracted",
                )

            t_mon_sum = add_table(
                f"{c_ana}.3",
                "T_MONITORING_SUMMARY",
                "类比现场职业病危害因素检测结果及合格率汇总表",
                [["序号", "危害因素名称", "因素类别", "检测点位数", "实测结果范围/最大值", "最大占标率", "合格率(%)", "判定结论"]],
                [
                    [
                        str(i + 1),
                        ms.factor_name,
                        ms.category,
                        str(ms.sample_points),
                        ms.min_max_display,
                        (f"{ms.max_occupancy_ratio*100:.1f}%" if ms.max_occupancy_ratio is not None else "—"),
                        f"{ms.pass_rate_pct:.1f}%",
                        ms.verdict,
                    ]
                    for i, ms in enumerate(mon_summaries)
                ],
                sources=mon_sources,
                data_origin="deterministic_derived" if mon_summaries else "template_fallback",
            )
        else:
            ab_scale_note = f"{ab_disp}（{ab.products_and_scale}）" if (ab and ab.products_and_scale) else ab_disp
            has_verified_analog_report = bool(ab and (ab.testing_report_code or ab.testing_agency))
            ab_agency_note = (
                f"{ab.testing_agency or '具备资质职业卫生技术服务机构'}（{ab.testing_date or '定期检测有效期内'}，"
                f"报告编号：{ab.testing_report_code or '归档备查'}）"
                if has_verified_analog_report
                else "现阶段类比资料中未单列工作场所空气化学毒物及粉尘逐点检测报告编号"
            )
            chem_mon_row_note = (
                "类比装置定期检测报告归档显示所检指标符合限值（未附逐点原始明细表，下文同步采用 GBZ/T 298—2017 半定量校核）"
                if has_verified_analog_report
                else "现有类比资料未附工作场所空气化学有害因素逐点实测数据，本项目不作化学实测合格率宣称，采用 GBZ/T 298—2017 接触指数法(F.3.2)评估"
            )
            phys_mon_row_note = (
                "类比装置工作场所物理因素定期检测归档备查"
                if has_verified_analog_report
                else "现有类比资料未附物理因素逐点实测明细，按同类机泵/搅拌设备声源特征结合 GBZ 2.2—2007 开展工程降噪校核"
            )
            t_mon_compliance = add_table(
                f"{c_ana}.3",
                "T_ANALOG_MON_COMPLIANCE",
                "类比项目职业病危害检测资料核查及外推方法说明表",
                [["序号", "核查项目", "类比检测资料核查实况与评价方法说明", "依据及核查来源"]],
                [
                    ["1", "类比工程及装置概况", ab_scale_note, "类比项目工程对比资料"],
                    ["2", "检测报告归档情况", ab_agency_note, "项目技术资料核查"],
                    ["3", "化学有害因素与粉尘实测核查", chem_mon_row_note, "GBZ 2.1—2019；GBZ/T 298—2017"],
                    ["4", "物理因素（噪声、高温等）实测核查", phys_mon_row_note, "GBZ 2.2—2007"],
                    ["5", "接触水平预测评价路线", "结合同类工艺工程防护配置与 GBZ/T 298—2017 接触指数法(F.3.2)开展保守定量风险预测", "GBZ/T 196—2025"],
                ],
                footnote="注：严格依据原件实际提供的检测资料如实登记，对未提供逐点实测数据的因子统一采用 GBZ/T 298—2017 半定量方法评估。",
                sources=_collect_sources(ab, mon_sources),
                data_origin="source_extracted" if has_verified_analog_report else "deterministic_derived",
            )

        # 表4.4-1 类比职业健康检查结果汇总表
        has_exams = bool(graph.health_exams)
        exam_summary = _summarize_health_exams(graph.health_exams)
        exam_rows = (
            [
                [
                    ex.exam_year_or_date or "近年度",
                    ex.medical_institution or "具备资质职业健康检查机构",
                    ex.report_code or "年度职业健康检查总结报告",
                    str(ex.total_examined),
                    str(ex.suspected_occupational_disease_count),
                    str(ex.contraindication_count),
                    ex.disposition_note or "未检出疑似职业病及职业禁忌证，一般异常人员按医嘱复查",
                ]
                for ex in graph.health_exams
            ]
            if has_exams
            else [["近三年", "具备资质职业健康检查机构", "在岗期间定期体检汇总", "全员覆盖", "0", "0", "未发现职业病及疑似职业病病例"]]
        )
        t_exam = add_table(
            f"{c_ana}.4",
            "T_ANALOG_HEALTH_EXAM",
            "类比企业职业健康检查开展及结果汇总表",
            [["体检年度/日期", "体检医疗机构", "报告编号", "实检人数", "疑似职业病(人)", "职业禁忌证(人)", "检查结论与复查处置情况"]],
            exam_rows,
            footnote=(
                f"注：{exam_summary['year_label']}共汇总 {exam_summary['batch_count']} 个批次职业健康检查，合计实检 {exam_summary['total_examined']} 人。"
                if exam_summary and exam_summary.get("batch_count", 0) > 1
                else None
            ),
            sources=_collect_sources(graph.health_exams, ab),
            data_origin="source_extracted" if has_exams else "template_fallback",
        )

        # ==================== 第 5 章危害因素识别、毒理与三张限值表 ====================
        # 表5.1-1 建设项目职业病危害因素分布总表（同步传播 confirmed_focus_hazards & excluded_hazards，彻底隔离非接害行政/后勤岗）
        # 构建实测按岗位/车间索引，补齐表5.1-1岗位危害与表5.3-1化学限值表(WB-01)100%闭合
        mon_hz_by_post: dict[str, list[str]] = {}
        for ds in graph.monitoring_datasets:
            for rec in ds.records:
                cf = _strip_dust_fraction_suffix(canonicalize_factor_token(rec.factor_name_raw) or rec.factor_name_raw)
                if not cf or normalize_chem_name(cf) in excluded_norm:
                    continue
                for mk in (rec.post_name or "", rec.workshop_or_area or ""):
                    if mk.strip():
                        lst = mon_hz_by_post.setdefault(mk.strip(), [])
                        if cf not in lst:
                            lst.append(cf)

        dist_rows: list[list[str]] = []
        exposed_row_indices: list[int] = []
        covered_dist_norms: set[str] = set()
        for idx_p, p in enumerate(graph.workforce_posts, 1):
            role_kind, row_hz, default_op = _infer_post_hazards(
                p, hazards, focus_hazards, kb, graph.excluded_hazards, graph=graph
            )
            if role_kind == "production":
                p_clean_nm = (p.post_name or "").replace("岗位", "").strip()
                w_clean_nm = (p.department_or_workshop or "").strip()
                for mk, m_factors in mon_hz_by_post.items():
                    if (p_clean_nm and (p_clean_nm in mk or mk in p_clean_nm)) or (w_clean_nm and (w_clean_nm in mk or mk in w_clean_nm)):
                        for mf in m_factors:
                            if mf not in row_hz and len(row_hz) < 16:
                                row_hz.append(mf)
                for item_h in row_hz:
                    covered_dist_norms.add(normalize_chem_name(item_h))
                op_cell = _clean_operation_mode_text(p.operation_mode, default_op)
            else:
                for item_h in row_hz:
                    if item_h != "非直接接害作业":
                        covered_dist_norms.add(normalize_chem_name(item_h))
                op_cell = default_op
            if role_kind not in ("admin_office", "security_logistics"):
                exposed_row_indices.append(len(dist_rows))
            dist_rows.append(
                [
                    str(idx_p),
                    _clean_unit_or_workshop_display(uid_to_name.get(p.unit_id), uid_to_name, "主体生产单元"),
                    _clean_unit_or_workshop_display(p.department_or_workshop, uid_to_name, "主体生产车间"),
                    p.post_name,
                    op_cell,
                    "、".join(row_hz),
                ]
            )
        if not dist_rows:
            for idx_u, u in enumerate([x for x in graph.evaluation_units if x.is_in_scope], 1):
                u_hz = [h.canonical_name for h in focus_hazards[:10]]
                for item_h in u_hz:
                    covered_dist_norms.add(normalize_chem_name(item_h))
                exposed_row_indices.append(len(dist_rows))
                dist_rows.append(
                    [
                        str(idx_u),
                        u.name,
                        u.unit_category,
                        "装置操作及巡检岗",
                        "DCS自动化监控与定检取样",
                        "、".join(u_hz),
                    ]
                )
        # 单一危害总账全表闭环：确保全项目 hazards 中所有未排除化学、粉尘与物理因素均在表5.1-1落位
        active_req_factors: list[str] = []
        for h in hazards:
            if h.category in ("化学有害因素", "粉尘", "物理因素"):
                cn = h.canonical_name
                if normalize_chem_name(cn) not in excluded_norm and cn not in active_req_factors:
                    active_req_factors.append(cn)
        for chz in (graph.confirmed_focus_hazards or []):
            c_tok = _strip_dust_fraction_suffix(canonicalize_factor_token(chz) or chz.strip())
            if c_tok and normalize_chem_name(c_tok) not in excluded_norm:
                matched_hz = hz_lookup.get(c_tok)
                disp_name = matched_hz.canonical_name if matched_hz else c_tok
                if disp_name not in active_req_factors:
                    active_req_factors.append(disp_name)

        missing_from_dist = [
            nm for nm in active_req_factors
            if normalize_chem_name(nm) not in covered_dist_norms
        ]
        if missing_from_dist:
            for m_item in missing_from_dist:
                cands: list[int] = []
                if "工频电场" in m_item:
                    cands = [
                        i for i in exposed_row_indices
                        if any(k in f"{dist_rows[i][2]} {dist_rows[i][3]}" for k in ("电工", "配电", "变电", "公辅", "维修", "机修"))
                    ]
                    if not cands:
                        cands = [
                            i for i in exposed_row_indices
                            if any(k in dist_rows[i][3] for k in ("巡检", "操作", "包装", "装置", "生产"))
                        ]
                elif "粉尘" in m_item:
                    cands = [
                        i for i in exposed_row_indices
                        if any(k in f"{dist_rows[i][2]} {dist_rows[i][3]} {dist_rows[i][4]}" for k in ("投料", "混料", "配料", "挤出", "包装", "造粒", "操作", "粉碎", "拆包"))
                    ]
                elif "高温" in m_item:
                    cands = [
                        i for i in exposed_row_indices
                        if any(k in f"{dist_rows[i][2]} {dist_rows[i][3]} {dist_rows[i][4]}" for k in ("反应", "合成", "挤出", "热熔", "合胶", "干燥", "蒸发", "操作", "包装", "巡检", "生产"))
                    ]
                if not cands:
                    cands = [
                        i for i in exposed_row_indices
                        if dist_rows[i][3] in ("装置操作及巡检岗",) or any(
                            k in dist_rows[i][3]
                            for k in (
                                "操作", "合成", "投料", "混料", "配料", "挤出", "反应",
                                "稀释", "包装", "灌装", "巡检", "生产", "工艺", "制造",
                                "化验", "质检", "储运", "装卸", "辅助",
                            )
                        )
                    ] or exposed_row_indices[:1]
                target_idxs = cands[:2] if ("粉尘" in m_item or m_item in ("高温", "工频电场")) else cands[:1]
                for r_idx in target_idxs:
                    existing_items = [x.strip() for x in dist_rows[r_idx][5].split("、") if x.strip() and x.strip() != "非直接接害作业"]
                    if m_item not in existing_items:
                        existing_items.append(m_item)
                        dist_rows[r_idx][5] = "、".join(existing_items)
                        covered_dist_norms.add(normalize_chem_name(m_item))
            still_missing = [nm for nm in active_req_factors if normalize_chem_name(nm) not in covered_dist_norms]
            if still_missing:
                default_unit = next((u.name for u in graph.evaluation_units if u.is_in_scope), "主体生产单元")
                dist_rows.append(
                    [
                        str(len(dist_rows) + 1),
                        default_unit,
                        "工艺/化验与检维修辅助区",
                        "采样化验及异常工况巡检岗",
                        "密闭采样、通风柜分析与定期巡检",
                        "、".join(still_missing),
                    ]
                )

        t_dist = add_table(
            f"{c_haz}.1.1",
            "T_HAZARD_DISTRIBUTION",
            "建设项目各评价单元及岗位主要职业病危害因素分布一览表",
            [["序号", "评价单元", "车间/区域", "作业岗位/工种", "设备密闭与作业方式", "主要职业病危害因素"]],
            dist_rows,
            prefer_landscape=True,
            sources=_collect_sources(graph.workforce_posts, graph.materials[:6], graph.monitoring_datasets),
            data_origin="deterministic_derived",
        )

        # 表5.1-2 公用辅助及环保治理单元职业病危害因素辨识表（挂于 5.1.2）
        pub_util_rows = build_public_utility_hazard_rows(graph, hazards)
        t_pub_util = add_table(
            f"{c_haz}.1.2",
            "T_PUBLIC_UTILITY_HAZARDS",
            "公用辅助工程及环保治理单元职业病危害因素辨识一览表",
            [["序号", "公辅/环保单元名称", "主要设备或工艺操作", "识别出的主要职业病危害因素", "产生机理与接触方式(巡检/加药/装卸)", "工程与管理控制要求"]],
            pub_util_rows,
            prefer_landscape=True,
            sources=_collect_sources(
                graph.utilities,
                graph.protection_facilities[:6],
                graph.buildings[:6],
                _kb_source("GBZ/T 196—2025", "《建设项目职业病危害预评价技术标准》", "§10.2.5.1"),
            ),
            data_origin="deterministic_derived",
        )

        # 表5.1-3 非正常工况、检维修及受限空间作业职业病危害辨识表（挂于 5.1.3）
        confined_carriers = detect_confined_space_carriers(graph)
        small_sub_1m3_vessels: list[str] = []
        for eq in graph.equipment:
            if re.search(r"釜|罐|槽", eq.name or "") and eq.specification:
                m_vol = re.search(r"(?:容积|V\s*=)?\s*(\d+(?:\.\d+)?)\s*(L|升|m[³3])", eq.specification, re.IGNORECASE)
                if m_vol:
                    v_num = float(m_vol.group(1))
                    v_m3 = v_num / 1000.0 if m_vol.group(2).lower() in ("l", "升") else v_num
                    if v_m3 < 1.0:
                        small_sub_1m3_vessels.append(f"{eq.name}（{eq.specification}）")
        small_vessel_tail = (
            f" 另：新增小型容器/釜体（{'、'.join(list(dict.fromkeys(small_sub_1m3_vessels))[:6])}，单台容积 <1.0 m³）不属人员进入式受限空间，清釜检修严禁探身或人员入内，须采用密闭/机械冲洗。"
            if small_sub_1m3_vessels
            else ""
        )
        abnormal_rows = build_abnormal_and_confined_space_rows(graph, hazards)
        t_abnormal = add_table(
            f"{c_haz}.1.3",
            "T_ABNORMAL_CONFINED",
            "非正常工况、检维修及受限空间特殊作业职业病危害因素辨识一览表",
            [["序号", "非正常工况/特殊作业类别", "涉及装置、设备或作业部位", "主要职业病危害因素（含峰值/急性风险）", "非稳态暴露机理与风险特征", "针对性工程隔离与作业管控措施"]],
            abnormal_rows,
            footnote=(
                "注：带“[受限空间]”标识项须严格执行 GB 30871—2022《危险化学品企业特殊作业安全规范》与 GBZ/T 205—2007《密闭空间作业职业危害防护规范》八项硬性准入与监护要求。"
                + small_vessel_tail
                if confined_carriers
                else "注：经核查全项目设备与建（构）筑物台账，本项目不涉及反应釜、储罐、地下池槽等人员进入式受限空间载体。"
                + small_vessel_tail
            ),
            prefer_landscape=True,
            sources=_collect_sources(
                graph.equipment[:8],
                graph.protection_facilities[:4],
                _kb_source("GB 30871—2022", "《危险化学品企业特殊作业安全规范》"),
                _kb_source("GBZ/T 205—2007", "《密闭空间作业职业危害防护规范》"),
            ),
            data_origin="deterministic_derived",
        )

        # 表5.1-4 建设施工及设备安装调试阶段工种危害因素表（独立挂于 5.1.4 专节，依托/租赁现有厂房时剔除土方打桩空话）
        const_eq_sample = "、".join(dict.fromkeys(e.name for e in graph.equipment[:4] if e.name)) or "主体生产及公辅设备"
        has_chem_trial = any(m.physical_state in (PhysicalState.LIQUID, PhysicalState.GAS, PhysicalState.PASTE_SLURRY) for m in graph.materials)
        ep_const_str_514 = (
            (getattr(ent.existing_plant, "construction_mode_summary", None) or "")
            if ent.existing_plant
            else ""
        )
        has_newly_built_civil_bldg = any(
            b.change_kind == AssetChangeKind.NEWLY_BUILT
            and not any(k in (b.name or "") for k in ("储罐", "罐区", "棚"))
            for b in graph.buildings
        )
        is_leased_or_existing_hall = explicit_no_new_civil or (
            bool(
                re.search(
                    r"租赁|依托现有|利旧|现有车间内",
                    f"{const_mode_str} {ep_const_str_514}",
                )
            )
            and not has_newly_built_civil_bldg
        )
        const_rows = (
            [
                ["1", "既有/租赁厂房局部隔断改造与设备基础微调", "安装钳工、装修调试工", "局部钻孔微尘、电动工具噪声、手传振动"],
                ["2", "钢结构平台制作与工艺管线安装焊接", "电焊工、氩弧焊工、管道铆工", "电焊烟尘、锰及其无机化合物、氮氧化物、一氧化碳、臭氧、电焊弧光、噪声"],
                ["3", f"核心设备（{const_eq_sample}等）车间内起重吊装就位", "起重工、装配钳工、安装工", "机械噪声、局部不良体位肌肉骨骼负荷"],
                ["4", "设备管线防锈防腐补漆与保温绝热施工", "油漆防腐工、绝热保温工", "有机溶剂局部微量挥发气、保温棉其他粉尘"],
                [
                    "5",
                    "管道吹扫试压及单机/联动试车",
                    "电气仪表调试工、试车操作工",
                    (
                        "吹扫高强度噪声、工频电场、联动试车投料介质微量挥发物"
                        if has_chem_trial
                        else "空载/负载试运转机械噪声、工频电场、局部调试热辐射"
                    ),
                ],
            ]
            if is_leased_or_existing_hall
            else [
                ["1", "场地平整与土建基础施工/厂房改造", "土建工、混凝土工、钢筋泥瓦工", "水泥粉尘、矽尘、其他粉尘、噪声、手传振动、高温"],
                ["2", "钢结构平台制作与工艺管线安装焊接", "电焊工、氩弧焊工、管道铆工", "电焊烟尘、锰及其无机化合物、氮氧化物、一氧化碳、臭氧、电焊弧光、噪声"],
                ["3", f"核心设备（{const_eq_sample}等）起重吊装就位", "起重工、装配钳工、安装工", "噪声、高温（夏季施工）、局部不良体位肌肉骨骼负荷"],
                ["4", "设备管线防锈防腐刷漆与保温绝热施工", "油漆防腐工、绝热保温工", "甲苯、二甲苯（全部异构体）、乙酸乙酯等有机溶剂蒸气、岩棉/玻璃棉等其他粉尘"],
                [
                    "5",
                    "管道吹扫试压、无损探伤及单机/联动试车",
                    "探伤工、电气仪表调试工、试车操作工",
                    (
                        "吹扫高强度噪声、工频电场、联动试车投料介质微量挥发物（外委γ/X射线探伤须持辐射安全许可错峰清场）"
                        if has_chem_trial
                        else "空载/负载试运转机械噪声、工频电场、局部调试粉尘或热辐射"
                    ),
                ],
            ]
        )
        t_const_haz = add_table(
            f"{c_haz}.1.4",
            "T_CONSTRUCTION_HAZARDS",
            "建设施工及设备安装调试阶段各工种接触主要职业病危害因素一览表",
            [["序号", "施工阶段/工序", "主要作业工种", "接触的主要职业病危害因素"]],
            const_rows,
            sources=[_kb_source("GBZ/T 196—2025", "《建设项目职业病危害预评价技术标准》", "施工及试车阶段识别")],
            data_origin="deterministic_derived",
        )

        # 表5.2-1 化学有害因素与粉尘健康影响及法定职业病表 + 表5.2-2 物理因素健康影响表（全项目识别因子 100% 闭环）
        chem_focus = [h for h in focus_hazards if h.category in ("化学有害因素", "粉尘")]
        chem_only_focus = [h for h in focus_hazards if h.category == "化学有害因素"]
        dust_only_focus = [h for h in focus_hazards if h.category == "粉尘"]
        phys_focus = [h for h in focus_hazards if h.category == "物理因素"]
        all_chem_dust = list(chem_focus) + [
            h for h in hazards if h.category in ("化学有害因素", "粉尘") and h not in chem_focus
        ]
        all_phys = list(phys_focus) + [
            h for h in hazards if h.category == "物理因素" and h not in phys_focus
        ]

        t_health_chem = add_table(
            f"{c_haz}.2",
            "T_HEALTH_CHEM",
            "主要化学有害因素及粉尘毒理健康损害与可能导致的法定职业病一览表",
            [["序号", "职业病危害因素", "类别", "CAS号", "主要侵入途径", "主要健康损害与靶器官", "可能导致的法定职业病（国卫职健发〔2024〕39号）"]],
            [
                [
                    str(i + 1),
                    hz.canonical_name + ("（高毒）" if hz.is_highly_toxic else ""),
                    hz.category,
                    hz.cas or "—",
                    hz.exposure_route,
                    _trim_complete_clause(hz.health_effect_summary, 80),
                    hz.occupational_disease_name,
                ]
                for i, hz in enumerate(all_chem_dust)
            ],
            prefer_landscape=True,
            sources=[
                _kb_source("国卫职健发〔2024〕39号", "《职业病分类和目录》"),
                _kb_source("GBZ 2.1—2019", "《工作场所有害因素职业接触限值 第1部分：化学有害因素》"),
            ],
            data_origin="kb_matched",
        )

        t_health_phys = add_table(
            f"{c_haz}.2",
            "T_HEALTH_PHYS",
            "主要物理因素对人体健康的影响及可能导致的法定职业病一览表",
            [["序号", "物理因素名称", "接触环节与来源", "对人体健康的主要影响", "可能导致的法定职业病"]],
            [
                [
                    str(i + 1),
                    hz.canonical_name,
                    "、".join(hz.derived_sources[:2]) or "运转动力设备及加热装置",
                    hz.health_effect_summary,
                    hz.occupational_disease_name,
                ]
                for i, hz in enumerate(all_phys)
            ],
            sources=[
                _kb_source("国卫职健发〔2024〕39号", "《职业病分类和目录》"),
                _kb_source("GBZ 2.2—2007", "《工作场所有害因素职业接触限值 第2部分：物理因素》"),
            ],
            data_origin="kb_matched",
        )

        # 表5.3-1 化学有害因素及粉尘职业接触限值表（采用 GBZ 2.1—2019 规范术语“峰接触浓度（PE）”）
        chem_with_oel = [
            hz for hz in all_chem_dust if (hz.mac_str != "—" or hz.pctwa_str != "—" or hz.pcstel_str != "—")
        ]
        chem_no_oel = [hz.canonical_name for hz in all_chem_dust if hz not in chem_with_oel]
        oel_footnote = "注：“—”表示标准未规定该项指标限值；对仅规定 PC-TWA 未规定 PC-STEL 的化学有害因素与粉尘，依据 GBZ 2.1—2019 §4.2.2 控制峰接触浓度（PE）；“皮”指可经完整皮肤吸收，“敏”指具有致敏作用，“G1”指确认人类致癌物。"
        if chem_no_oel:
            oel_footnote += f" 现行 GBZ 2.1—2019 暂未规定接触限值的已识别目录组分（{'、'.join(chem_no_oel)}）参照 GBZ/T 298—2017 开展职业健康风险评估。"

        def _format_oel_pctwa_cell(hz: EvaluatedHazardFactor) -> str:
            if hz.canonical_name == "矽尘":
                sio2_recs = kb.lookup_oel("矽尘")
                tiers: dict[str, dict[str, str]] = {}
                for rec in sio2_recs:
                    cond = (rec.conditions or "").strip()
                    ot = (rec.oel_type or "").upper()
                    if cond:
                        if "总尘" in ot:
                            tiers.setdefault(cond, {})["总尘"] = rec.value_raw
                        elif "呼尘" in ot:
                            tiers.setdefault(cond, {})["呼尘"] = rec.value_raw
                if len(tiers) >= 2:
                    tier_parts = [
                        f"{cond.replace(' %', '%')}（总尘{vals.get('总尘', '—')}/呼尘{vals.get('呼尘', '—')}）"
                        for cond, vals in tiers.items()
                    ]
                    return "；".join(tier_parts)
            return hz.pctwa_str

        t_oel_chem = add_table(
            f"{c_haz}.3",
            "T_OEL_CHEM",
            "工作场所化学有害因素及粉尘职业接触限值一览表（依据 GBZ 2.1—2019）",
            [["序号", "有害因素名称", "CAS号", "MAC (mg/m³)", "PC-TWA (mg/m³)", "PC-STEL (mg/m³)", "峰接触浓度（PE）及临界不良健康效应备注"]],
            [
                [
                    str(i + 1),
                    hz.canonical_name + ("" if hz.is_focus_hazard else "（微量关注）"),
                    hz.cas or "—",
                    hz.mac_str,
                    _format_oel_pctwa_cell(hz),
                    hz.pcstel_str,
                    format_pe_display(hz.excursion_or_note),
                ]
                for i, hz in enumerate(chem_with_oel or chem_focus)
            ],
            footnote=oel_footnote,
            sources=[_kb_source("GBZ 2.1—2019", "《工作场所有害因素职业接触限值 第1部分：化学有害因素》")],
            data_origin="kb_matched",
        )

        has_power_freq_ef = any("工频电场" in h.canonical_name for h in hazards) or any(
            "工频电场" in " ".join(str(c) for c in r)
            for tb in tables
            if tb.table_id == "T_PUBLIC_UTILITY_HAZARDS"
            for r in tb.rows
        )
        t_oel_noise = add_table(
            f"{c_haz}.3",
            "T_OEL_NOISE",
            "工作场所噪声职业接触限值表（依据 GBZ 2.2—2007）",
            [["每日接触噪声时间", "接触限值(dB(A))", "非噪声工作地点噪声声级设计要求"]],
            [
                ["每周工作5d，每天工作8h（LEX,8h）", "85", "噪声车间办公室 ≤70 dB(A)；非噪声车间办公室 ≤60 dB(A)"],
                ["每周工作5d，每天工作≠8h（LEX,8h 等效计算）", "85", "会议室、科研实验设计室 ≤55~60 dB(A)"],
                ["每周工作≠5d（计算40h等效声级 LEX,W）", "85", "脉冲噪声峰值声压级 Lpeak ≤140 dB（每日接触≤100次）"],
            ],
            footnote=(
                "注：工作场所工频电场（50 Hz）8h 职业接触限值为 5 kV/m（依据 GBZ 2.2—2007 第6条）。"
                if has_power_freq_ef
                else None
            ),
            sources=[_kb_source("GBZ 2.2—2007", "《工作场所有害因素职业接触限值 第2部分：物理因素》", "§11")],
            data_origin="kb_matched",
        )

        t_oel_heat = add_table(
            f"{c_haz}.3",
            "T_OEL_WBGT",
            "工作场所高温作业 WBGT 指数接触限值表（依据 GBZ 2.2—2007，单位：℃）",
            [["接触时间率", "Ⅰ级（轻劳动）", "Ⅱ级（中等劳动）", "Ⅲ级（重劳动）", "Ⅳ级（极重劳动）"]],
            [
                ["100%", "30", "28", "26", "25"],
                ["75%", "31", "29", "28", "26"],
                ["50%", "32", "30", "29", "28"],
                ["25%", "33", "32", "31", "30"],
            ],
            footnote="注：依据 GBZ 2.2—2007 第10.2.2条，本地区夏季通风室外计算温度 ≥30℃ 时，上述 WBGT 指数限值相应增加 1℃。",
            sources=[_kb_source("GBZ 2.2—2007", "《工作场所有害因素职业接触限值 第2部分：物理因素》", "§10")],
            data_origin="kb_matched",
        )

        # 表5.4-1 GBZ/T 298—2017 半定量职业健康风险评估矩阵表
        max_h_shift = max((float(s.hours_per_shift) for s in graph.work_shifts), default=8.0)
        max_h_week = max((float(s.hours_per_week) for s in graph.work_shifts), default=40.0)
        brief_rf, brief_rf_note = compute_brief_scala_rf(max_h_shift, max_h_week)
        brief_rf_note_clean = (
            brief_rf_note.replace("GBZ 2.1 附录A Brief-Scala折减：", "GBZ 2.1—2019 附录A 工时折减校核：")
            .replace("Brief-Scala", "工时折减")
            .replace("RF_d=", "日折减系数=")
            .replace("RF_w=", "周折减系数=")
            .replace("RF=", "工时折减系数=")
        )
        risk_rows_objs = evaluate_gbzt298_risk_matrix(graph, hazards, mon_summaries)
        risk_table_rows = (
            [
                [
                    str(r.seq_no),
                    r.factor_name,
                    r.category,
                    r.method_used,
                    f"{r.hr_level}级",
                    r.hr_basis,
                    f"{r.er_level}级",
                    r.er_basis,
                    f"R={r.risk_index}（{r.risk_label}）",
                    r.coshh_control_band,
                    r.verdict_note,
                ]
                for r in risk_rows_objs
            ]
            if risk_rows_objs
            else [
                [
                    "1",
                    "本项目不涉及重点化学有害因素或生产性粉尘",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "本项目职业病危害以噪声等物理因素为主，不适用化学物半定量风险指数分级",
                ]
            ]
        )
        t_risk = add_table(
            f"{c_haz}.4",
            "T_GBZT298_RISK",
            "工作场所主要化学有害因素及粉尘半定量职业健康风险评估矩阵表（依据 GBZ/T 298—2017）",
            [["序号", "危害因素", "类别", "评估方法", "危害等级(HR)", "HR赋分依据", "接触等级(ER)", "ER核算依据", "风险指数(R)与等级", "COSHH控制分级", "风险评价结论"]],
            risk_table_rows,
            footnote=(
                f"注：风险指数 R=√(HR×ER)（四舍五入取 1~5 级）；GBZ 2.1—2019 附录A 超长工时折减校核说明：{brief_rf_note_clean}"
                f"（按项目最长单班时长 {max_h_shift:g} h/班、周工时 {max_h_week:g} h/wk 计，工时折减系数为 {brief_rf:.2f}）。"
            ),
            prefer_landscape=True,
            sources=_collect_sources(
                graph.work_shifts,
                graph.monitoring_datasets,
                _kb_source("GBZ/T 298—2017", "《工作场所化学有害因素职业健康风险评估技术导则》"),
                _kb_source("GBZ 2.1—2019", "《工作场所有害因素职业接触限值 第1部分：化学有害因素》", "附录A"),
            ),
            data_origin="deterministic_derived",
        )

        # ==================== 第 6 章防护设施表格 ====================
        has_prot_facs = bool(graph.protection_facilities)
        heat_eq_samples = list(
            dict.fromkeys(
                e.name for e in graph.equipment
                if e.name and (
                    any(k in e.name for k in ("釜", "炉", "换热", "蒸发", "加热", "烘", "熔", "挤出", "模温"))
                    or (e.operating_temp_c and any(c.isdigit() for c in e.operating_temp_c))
                )
            )
        )[:4]
        heat_eq_phrase = "、".join(heat_eq_samples) if heat_eq_samples else "高温产热设备及热媒/蒸汽管道"

        def _clean_prot_tech_param(raw_param: str | None, pf_name: str | None = None) -> str:
            txt = (raw_param or "").strip()
            if not txt:
                return "密闭负压捕集排风"
            # 修复上游 220 字截断遗留的残缺无宾语尾巴（如 "...本项目投料粉尘约需200m³/h，现有除尘装置处理"）
            txt = re.sub(
                r"[，,]\s*(?:现有|拟建|新增)?[^，,。；\n]{2,16}(?:处理|配套|用于|负责)$",
                "。",
                txt,
            ).strip()
            m_bag_fv = re.search(r"过滤风速[:：\s]*(\d+(?:\.\d+)?)\s*m/s", txt, re.IGNORECASE)
            if m_bag_fv and float(m_bag_fv.group(1)) > 0.1 and "常规为" not in txt:
                txt = f"{txt}（原件标注值疑为风管风速或单位笔误，袋式除尘常规为0.6~1.5 m/min，设计专篇须复核）"
            if pf_name:
                m_cnt_q = re.search(
                    r"(\d+)\s*[台个套][^。；\n]{0,12}?风量\s*(\d[\d,]*(?:\.\d+)?)\s*(?:m[³3]/h|CMH)",
                    pf_name,
                    re.IGNORECASE,
                )
                m_stated_emg = re.search(r"事故风量[:：\s]*(\d[\d,]*(?:\.\d+)?)\s*(?:m[³3]/h|CMH)?", txt, re.IGNORECASE)
                if m_cnt_q and m_stated_emg:
                    rated_total = int(m_cnt_q.group(1)) * float(m_cnt_q.group(2).replace(",", ""))
                    stated_q = float(m_stated_emg.group(1).replace(",", ""))
                    if rated_total > 0 and stated_q > 1.4 * rated_total:
                        txt = f"{txt}（注：本组 {m_cnt_q.group(1)} 台额定总风量为 {rated_total:,.0f} m³/h，原件所列 {stated_q:,.0f} m³/h 系同区域风机组合计口径，专篇按台组拆分校核）"
            return txt

        prot_rows_data = (
            [
                [
                    str(i + 1),
                    "、".join(dict.fromkeys(tok.strip() for tok in re.split(r"[、，,]+", pf.category or "") if tok.strip())) or pf.category,
                    pf.name,
                    pf.served_locations_or_equipment,
                    _clean_prot_tech_param(pf.technical_params, pf.name),
                    pf.change_kind.value,
                ]
                for i, pf in enumerate(graph.protection_facilities)
            ]
            if has_prot_facs
            else tech_profile["fallback_prot_rows"]
        )
        t_prot = add_table(
            f"{c_prot}.1.1",
            "T_PROTECTION",
            "主要职业病防护设施配置及技术参数一览表",
            [["序号", "防护类别", "防护设施名称", "服务车间/工序部位", "工程技术参数与净化路线", "状态"]],
            prot_rows_data,
            sources=_collect_sources(
                graph.protection_facilities,
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "§6"),
            ),
            data_origin="source_extracted" if has_prot_facs else "template_fallback",
        )

        vent_quant_rows = build_ventilation_quant_rows(graph, hazards)
        has_12_ach_vent = any(
            ("≥12 次/h" in str(r[4]) or "12次/h" in str(r[4]))
            and "不套用" not in str(r[4])
            and "不套用涉毒 12 次/h" not in str(r[5])
            for r in vent_quant_rows
        )
        t_vent = add_table(
            f"{c_prot}.1.1",
            "T_VENTILATION_QUANT",
            "局部排风设施控制风速与车间全面/事故通风量定量校核表（依据 WS/T 757—2016、GBZ 1—2010）",
            [["序号", "评价单元/场所或设施", "通风类别与罩型", "空间几何或设计参数", "标准控制指标(WS/T 757 / GBZ 1)", "定量核算基准值(风量/风速)", "合规校核结论"]],
            vent_quant_rows,
            footnote=(
                "注：依据 GB 50019—2015 及 GBZ 1—2010 §6.1.6，房间层高超过 6.0 m 时按有效换气高度 6.0 m 核算有效净体积，涉毒车间强制事故排风换气次数底线 ≥12 次/h。"
                if has_12_ach_vent
                else "注：依据 GB 50019—2015 与 WS/T 757—2016，房间层高超过 6.0 m 时按有效换气高度 6.0 m 核算有效净体积，并按各工位逸散特征分室核定局部排风控制风速与全面机械通风量。"
            ),
            prefer_landscape=True,
            sources=_collect_sources(
                graph.protection_facilities,
                graph.buildings[:6],
                _kb_source("WS/T 757—2016", "《局部排风设施控制风速检测与评估技术规范》"),
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "§6.1.6"),
                _kb_source("GB 50019—2015", "《工业建筑供暖通风与空气调节设计规范》"),
            ),
            data_origin="deterministic_derived",
        )

        t_chk_prot = add_table(
            f"{c_prot}.2",
            "T_CHK_PROTECTION",
            "职业病防护设施设计符合性检查及评价表",
            [["序号", "卫生要求", "检查依据", "本项目核查情况", "评价"]],
            checklists["protection"],
            sources=_collect_sources(
                graph.protection_facilities,
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "§6"),
                _kb_source("GB/T 16758—2008", "《排风罩的分类及技术条件》"),
            ),
            data_origin="deterministic_derived",
        )

        # ==================== 第 7 章应急救援表格 ====================
        has_hf_project = project_involves_hf(graph, hazards)
        non_ohs_emg_exclude = (
            "灭火器", "消火栓", "消防水带", "消防沙", "感烟", "感温", "火灾报警", "手动报警按钮",
            "消防广播", "风油精", "神农镇痛膏", "清凉油", "仁丹", "汞溴红", "红药水", "紫药水",
        )

        def _clean_emg_text(val: str | None, fallback: str = "—") -> str:
            if not val or not val.strip():
                return fallback
            s = re.sub(r"[（(][^（）()]*那个[^（）()]*[）)]", "", val.strip())
            return s.strip() or fallback

        filtered_emg_cfgs = [
            em for em in graph.emergency_configs
            if not any(ex in f"{em.item_name} {em.specification_or_medium or ''}" for ex in non_ohs_emg_exclude)
        ]
        has_emg_cfg = bool(filtered_emg_cfgs)
        emg_rows_data = (
            [
                [
                    str(i + 1),
                    _clean_emg_text(em.category, "应急救援设施"),
                    (
                        "2.5% 葡萄糖酸钙凝胶（软膏）"
                        if ("葡萄糖酸钙" in em.item_name and "注射" not in em.item_name and "2.5%" not in em.item_name)
                        else _clean_emg_text(em.item_name, "应急器材")
                    ),
                    _clean_emg_text(em.specification_or_medium, "—"),
                    str(em.quantity or "按规范点位"),
                    _clean_emg_text(em.location, "生产车间及化学品作业区"),
                ]
                for i, em in enumerate(filtered_emg_cfgs)
            ]
            if has_emg_cfg
            else [
                ["1", "气体检测报警", "固定式有毒/可燃气体检测报警仪", "声光报警并与事故排风联锁", "按释放源半径配置", "生产工艺区及化学品作业区"],
                ["2", "应急冲洗设施", "组合式不锈钢冲淋洗眼器", "服务半径≤15m，连续供水≥15min（GB 38144—2025）", "各层及储运区成套配置", "腐蚀及毒物作业点15m内"],
                ["3", "呼吸与个体急救", "正压式空气呼吸器、重型/轻型防化服", "气瓶备压≥25 MPa", "≥2套/重点车间", "控制室应急救援柜"],
                ["4", "医疗急救物资", "车间现场急救药箱", "配灼伤冲洗液、无菌敷料及专科急救药品", "每车间≥1只", "车间值班室/控制室"],
            ]
        )
        # 氢氟酸/氟化氢/六氟磷酸锂红线：强制核查并配齐 2.5% 葡萄糖酸钙凝胶 + 六氟灵洗消液 + 协议医院备 10% 葡萄糖酸钙注射液
        if has_hf_project:
            emg_joined = " ".join(" ".join(r) for r in emg_rows_data)
            if "2.5%" not in emg_joined and "葡萄糖酸钙凝胶" not in emg_joined and "葡萄糖酸钙软膏" not in emg_joined:
                emg_rows_data.append(
                    [
                        str(len(emg_rows_data) + 1),
                        "HF化学灼伤特效急救",
                        "2.5% 葡萄糖酸钙凝胶（软膏）",
                        "氢氟酸皮肤灼伤钙离子螯合外用特效制剂",
                        "各涉氟车间急救箱常备（≥4支/点）",
                        "涉氟合成车间、酸罐区及化验室急救箱",
                    ]
                )
            if "六氟灵" not in emg_joined and "敌腐特灵" not in emg_joined:
                emg_rows_data.append(
                    [
                        str(len(emg_rows_data) + 1),
                        "HF眼/皮肤特效洗消",
                        "六氟灵（敌腐特灵）特效洗眼及皮肤洗消液",
                        "多价两性螯合洗消剂，涉氟飞溅黄金1分钟即刻冲洗",
                        "各涉氟楼层及装卸区成套配置",
                        "涉氟装置区冲淋洗眼器旁专用急救箱",
                    ]
                )
            if "10%" not in emg_joined or "注射液" not in emg_joined:
                emg_rows_data.append(
                    [
                        str(len(emg_rows_data) + 1),
                        "院企联动特效救治",
                        "协议救治医院常备 10% 葡萄糖酸钙注射液",
                        "重度氢氟酸灼伤及低钙血症院内静脉/局部注射救治药品",
                        "定点协议医院急诊常备",
                        f"{loc_short}周边协议救治医院急诊科",
                    ]
                )

        t_emg = add_table(
            f"{c_emg}.1",
            "T_EMERGENCY",
            "急性职业损伤应急救援设施、气体报警及急救物资配置一览表",
            [["序号", "类别", "设施/器材名称", "技术规格或探测介质", "配备数量", "设置位置"]],
            emg_rows_data,
            sources=_collect_sources(
                graph.emergency_configs,
                _kb_source("GBZ/T 223—2009", "《工作场所有毒气体检测报警装置设置规范》"),
                _kb_source("GB 38144—2025", "《眼面部防护 应急喷淋和洗眼设备》"),
            ),
            data_origin="source_extracted" if has_emg_cfg else "template_fallback",
        )

        gas_det_rows = build_gas_detector_schedule_rows(graph, hazards, kb)
        has_real_gas_detectors = bool(gas_det_rows) and any(
            any(c not in ("—", "-", "", "/") for c in r) for r in gas_det_rows
        )
        non_det_rationale = summarize_non_detector_chemical_rationale(graph, hazards, gas_det_rows)
        gas_det_footnote_base = (
            "注：有毒气体报警设定值严格依据 GBZ/T 223—2009（预报值 ≤1/2 MAC 或 1/2 PC-STEL，警报值 ≤MAC 或 PC-STEL；无 MAC/PC-STEL 者按 GBZ 2.1—2019 峰接触浓度（PE）折算），可燃气体依据 GB/T 50493—2019（一级 ≤25% LEL、二级 ≤50% LEL），均须远传 24h 值守控制室并联锁事故风机。"
            if has_real_gas_detectors
            else "注：本项目主要生产工艺不涉及气态或大宗高挥发性有毒/可燃介质释放源，不强制要求布设固定式气体检测报警仪。"
        )
        gas_det_footnote = (
            f"{gas_det_footnote_base} 未单设固定式气体探头化学介质补充依据：{non_det_rationale}"
            if non_det_rationale
            else gas_det_footnote_base
        )
        t_gas_det = add_table(
            f"{c_emg}.1",
            "T_GAS_DETECTORS",
            "工作场所固定式有毒/可燃气体检测报警仪设置点位、预报/警报阈值及安装高度校核表（依据 GBZ/T 223—2009、GB/T 50493—2019）",
            [["序号", "监测场所/工段", "探测介质", "探测器类别", "预报值(GBZ/T 223)", "警报值(联锁阈值)", "安装高度与覆盖半径要求", "现状/拟配核查"]],
            gas_det_rows,
            footnote=gas_det_footnote,
            prefer_landscape=True,
            sources=_collect_sources(
                graph.emergency_configs,
                _kb_source("GBZ/T 223—2009", "《工作场所有毒气体检测报警装置设置规范》"),
                _kb_source("GB/T 50493—2019", "《石油化工可燃气体和有毒气体检测报警设计标准》"),
            ),
            data_origin="deterministic_derived",
        )

        t_chk_emg = add_table(
            f"{c_emg}.2",
            "T_CHK_EMERGENCY",
            "职业病危害事故应急救援措施符合性检查及评价表",
            [["序号", "卫生要求", "检查依据", "本项目核查情况", "评价"]],
            checklists["emergency"],
            sources=_collect_sources(
                graph.emergency_configs,
                _kb_source("GBZ 1—2010", "《工业企业设计卫生标准》", "§8"),
                _kb_source("GB 38144—2025", "《眼面部防护 应急喷淋和洗眼设备》"),
            ),
            data_origin="deterministic_derived",
        )

        # ==================== 第 8 章个体防护用品表格 ====================
        has_ppe_cfg = bool(graph.ppe_configs)
        ppe_quant_rows = build_ppe_and_noise_quant_rows(graph, hazards, mon_summaries)
        need_ax_upgrade = any("AX型" in " ".join(r) for r in ppe_quant_rows)
        need_snr_upgrade = any("SNR 20~25" in " ".join(r) for r in ppe_quant_rows)
        if has_ppe_cfg:
            ppe_rows_data = []
            last_ppe_post = "主体生产及公辅作业岗位"
            for i, pp in enumerate(graph.ppe_configs):
                cur_post = (pp.workshop_or_post or "").strip()
                if cur_post:
                    last_ppe_post = cur_post
                else:
                    cur_post = last_ppe_post
                spec_str = (pp.model_or_spec or "").strip() or "符合 GB 39800.1 / LA认证型号"
                item_blob = f"{pp.item_name} {spec_str}"
                if (
                    need_ax_upgrade
                    and any(k in item_blob for k in ("防毒", "过滤", "半面罩", "6001", "A型"))
                    and "AX" not in spec_str
                ):
                    spec_str = f"{spec_str}（依表{c_ppe}.1-2核定，接触低沸点物质时须升级为 AX 型滤毒盒，GB 2890—2022）"
                elif (
                    need_snr_upgrade
                    and any(k in item_blob for k in ("耳塞", "耳罩", "护听", "3M 1100", "防噪"))
                    and "SNR 20~25" not in spec_str
                ):
                    spec_str = f"{spec_str}（依 GB 23466—2025 核定宜配 SNR 20~25 dB 防过度保护型号）"
                ppe_rows_data.append(
                    [
                        str(i + 1),
                        cur_post,
                        pp.item_name,
                        spec_str,
                        pp.issue_quantity_and_cycle or "按失效期定期更换",
                    ]
                )
        else:
            ppe_rows_data = [
                ["1", "工艺生产与巡检岗", "自吸过滤式防毒半面罩/全面罩、防化护目镜、防护手套、防噪耳塞", "按接触介质选配对应滤毒盒（GB 2890—2022）", "面罩1副/年，滤毒盒按破穿周期更换"],
                ["2", "粉体投料与加工包装岗", "防颗粒物呼吸器、工作服、安全鞋、防噪耳塞", "KN95 等级（GB 2626—2019）、SNR≥25 dB", "口罩每班更换，耳塞按月更换"],
                ["3", "储运装卸与分析化验岗", "防毒半面罩、防化学飞溅护目镜、耐酸碱手套及围裙", "GB 39800.1—2020 规范选型", "按岗位标准配发并失效即换"],
                ["4", "机修电焊及公辅巡检岗", "焊接防护面罩、KN95防尘口罩、绝缘鞋、防噪耳塞", "GB 18664—2025、GB 23466—2025", "定期检验更换"],
            ]
        has_ppe_quant_guidance = any(
            any(tok in " ".join(r) for tok in ("AX型", "SNR 20~25", "复合滤盒"))
            for r in ppe_quant_rows
        )
        t_ppe = add_table(
            f"{c_ppe}.1",
            "T_PPE",
            "作业岗位个体防护装备（PPE）配备及选型一览表",
            [["序号", "车间/作业岗位", "拟配备个人防护用品名称", "防护等级/执行标准与型号要求", "配发数量及更换周期"]],
            ppe_rows_data,
            footnote=(
                f"注：企业原始配置中的普通防毒/防噪护具在实际采购与领用时，须同步执行同节《接害岗位呼吸防护过滤件选型与护听器降噪定量校核表》核定的滤件型号（如 A/AX 型或复合滤盒）及推荐 SNR 范围（如噪声防护推荐 SNR 20~25 dB 以防过度保护）。"
                if has_ppe_quant_guidance
                else None
            ),
            sources=_collect_sources(
                graph.ppe_configs,
                _kb_source("GB 39800.1—2020", "《个体防护装备配备规范 第1部分：总则》"),
            ),
            data_origin="source_extracted" if has_ppe_cfg else "template_fallback",
        )
        t_ppe_quant = add_table(
            f"{c_ppe}.1",
            "T_PPE_NOISE_QUANT",
            "接害岗位呼吸防护过滤件选型（GB 2890—2022）及护听器有效降噪（GB 23466—2025）定量校核表",
            [["序号", "接害岗位/作业场景", "目标危害因素及关键理化特征", "推荐个体防护装备与过滤件选型", "执行强制标准", "定量防护效用校核(APF / SNR×0.6 / tmax)", "选型合规判定"]],
            ppe_quant_rows,
            footnote="注：有机蒸气按沸点 65℃ 严守红线区分 A 型与 AX 型过滤件；护听器有效降噪按 GB 23466—2025 取 ΔLeff=SNR×0.6，耳内最佳保护声级为 70~80 dB(A)。",
            prefer_landscape=True,
            sources=_collect_sources(
                graph.ppe_configs,
                graph.monitoring_datasets,
                _kb_source("GB 2890—2022", "《呼吸防护 自吸过滤式防毒面具》"),
                _kb_source("GB 23466—2025", "《听力防护装备的选择、使用和维护》"),
                _kb_source("GB 2626—2019", "《呼吸防护 自吸过滤式防颗粒物呼吸器》"),
            ),
            data_origin="deterministic_derived",
        )

        t_chk_ppe = add_table(
            f"{c_ppe}.2",
            "T_CHK_PPE",
            "个人使用的职业病防护用品配置符合性检查及评价表",
            [["序号", "检查内容", "检查依据", "本项目核查情况", "评价"]],
            checklists["ppe"],
            sources=_collect_sources(
                graph.ppe_configs,
                _kb_source("GB 39800.1—2020", "《个体防护装备配备规范 第1部分：总则》"),
                _kb_source("GB 18664—2025", "《呼吸防护装备的选择、使用和维护》"),
            ),
            data_origin="deterministic_derived",
        )

        # ==================== 第 9 章职业卫生管理、体检与经费表格 ====================
        # 动态基于 focus_hazards 构建警示标识表（彻底消除写死的“反应釜/苯乙烯/氟化氢”并传播闸口②过滤结果）
        sign_rows: list[list[str]] = [
            ["1", "厂区及主体生产车间入口", "综合职业病危害信息", "职业病危害公告栏", "公布规章制度、操作规程、应急措施及年度最新检测结果"],
        ]
        non_focus_chem = [
            h
            for h in hazards
            if not h.is_focus_hazard
            and h.category == "化学有害因素"
            and (h.is_highly_toxic or len(chem_only_focus) <= 6)
        ]
        sign_chem_list = list(chem_only_focus) + non_focus_chem
        if sign_chem_list:
            chem_sign_names = "、".join(h.canonical_name for h in sign_chem_list[:6])
            ht_prefix = (
                "【警告/高毒】当心中毒、当心腐蚀；"
                if any(h.is_highly_toxic for h in sign_chem_list)
                else "【警告】当心中毒、当心腐蚀；"
            )
            loc_str = (
                "主体工艺生产区、化学品储运区及取样操作位"
                if chem_only_focus
                else "涉微量/残留高毒化学品加料、热熔挤出及局部抽风工位"
            )
            sign_rows.append(
                [
                    str(len(sign_rows) + 1),
                    loc_str,
                    chem_sign_names,
                    f"【禁止】禁止烟火；{ht_prefix}【指令】必须戴防毒面具、必须戴护目镜、注意通风",
                    "醒目位置悬挂对应化学毒物中文警示说明告知卡（载明理化特性、健康危害、应急急救措施，高毒物品依 GBZ/T 203—2007 设置）",
                ]
            )
        if dust_only_focus:
            dust_sign_names = "、".join(h.canonical_name for h in dust_only_focus[:5])
            sign_rows.append(
                [
                    str(len(sign_rows) + 1),
                    "粉料投料口、打磨加工及包装除尘区",
                    dust_sign_names,
                    "【警告】注意防尘；【指令】必须戴防尘口罩",
                    "设置粉尘危害中文告知卡与局部排风开启提示牌",
                ]
            )
        if phys_focus:
            phys_sign_names = "、".join(h.canonical_name for h in phys_focus[:5])
            phys_icons: list[str] = []
            if any("噪声" in h.canonical_name for h in phys_focus):
                phys_icons.append("【警告】噪声有害；【指令】必须戴护耳器")
            if any("高温" in h.canonical_name for h in phys_focus):
                phys_icons.append("【警告】注意高温")
            if any("弧光" in h.canonical_name or "紫外" in h.canonical_name for h in phys_focus):
                phys_icons.append("【警告】当心弧光；【指令】必须戴防护面罩")
            if any("工频" in h.canonical_name for h in phys_focus):
                phys_icons.append("【警告】当心电磁辐射")
            sign_rows.append(
                [
                    str(len(sign_rows) + 1),
                    "高噪设备机房、产热工段及公辅配电区",
                    phys_sign_names,
                    "；".join(phys_icons) or "【警告】注意职业病危害；【指令】必须佩戴相应护具",
                    "在≥85 dB(A)高噪边界划定警示线并设听力保护指令牌及物理因素告知卡",
                ]
            )
        if confined_carriers:
            sign_rows.append(
                [
                    str(len(sign_rows) + 1),
                    "冲淋洗眼器、急救柜及受限空间人孔处",
                    "急性灼伤、缺氧及残余有害气体",
                    "【提示】急救点、应急喷淋洗眼器；【警告】受限空间危险、未经审批严禁入内",
                    "绿底白字提示标识保持无遮挡，受限空间人孔悬挂 GB 30871 准入警示牌",
                ]
            )
        elif chem_only_focus:
            sign_rows.append(
                [
                    str(len(sign_rows) + 1),
                    "车间现场急救药箱及应急器材存放点",
                    "急性化学刺激或外伤应急处置",
                    "【提示】急救点、紧急出口",
                    "绿底白字提示标识醒目无遮挡，载明应急救援联系电话",
                ]
            )

        t_signs = add_table(
            f"{c_mgmt}.1",
            "T_WARNING_SIGNS",
            "工作场所职业病危害警示标识及中文告知卡设置一览表（依据 GBZ 158—2003）",
            [["序号", "作业场所/岗位部位", "主要职业病危害因素", "图形标识类别与名称", "告知卡与参数牌设置要求"]],
            sign_rows,
            sources=[
                _kb_source("GBZ 158—2003", "《工作场所职业病危害警示标识》"),
                _kb_source("GBZ/T 203—2007", "《高毒物品作业岗位职业病危害告知规范》"),
            ],
            data_origin="deterministic_derived",
        )

        t_chk_mgmt = add_table(
            f"{c_mgmt}.1",
            "T_CHK_MANAGEMENT",
            "职业卫生管理措施符合性检查及评价表",
            [["序号", "检查项目", "检查依据", "本项目核查情况", "评价"]],
            checklists["management"],
            sources=_collect_sources(
                graph.enterprise.existing_plant,
                enterprise_sources,
                _kb_source("GBZ/T 225—2010", "《用人单位职业病防治指南》"),
            ),
            data_origin="deterministic_derived",
        )

        t_surv = add_table(
            f"{c_mgmt}.2",
            "T_SURVEILLANCE",
            "拟建项目重点职业病危害因素健康监护检查项目、周期及职业禁忌证一览表（依据 GBZ 188—2025）",
            [["序号", "职业病危害因素", "上岗前必检项目", "在岗期间必检项目", "在岗检查周期", "主要目标疾病及职业禁忌证"]],
            [
                [
                    str(i + 1),
                    r["factor"],
                    r["pre_job_items"],
                    r["on_job_items"],
                    r["cycle"],
                    r["contraindication"],
                ]
                for i, r in enumerate(surv_plan)
            ],
            prefer_landscape=True,
            sources=[_kb_source("GBZ 188—2025", "《职业健康监护技术规范》")],
            data_origin="kb_matched",
        )

        # 表9.3-1 职业病防治专项经费概算构成表（升级接入 6 大法定科目精确守恒/诚实口径概算引擎）
        ehs_inv_disp = graph.ehs_investment_wan.format_display("专篇阶段分项核定")
        budget_summary_note, budget_rows = build_ehs_investment_schedule_rows(
            graph,
            has_toxic_alarm=any(h.is_highly_toxic for h in hazards) or bool(graph.emergency_configs),
        )
        t_budget = add_table(
            f"{c_mgmt}.3",
            "T_EHS_BUDGET",
            "建设项目职业病防治专项经费概算构成一览表（依据 GBZ/T 196—2025 §10.2.9）",
            [["序号", "专项经费科目", "核心建设/购置内容明细", "估算金额(万元)", "占专项经费比例", "核定口径与说明"]],
            budget_rows,
            footnote=f"注：{budget_summary_note}",
            sources=_collect_sources(
                graph.total_investment_wan,
                graph.ehs_investment_wan,
                _kb_source("GBZ/T 196—2025", "《建设项目职业病危害预评价技术标准》", "§10.2.9"),
            ),
            data_origin="deterministic_derived",
        )

        # ==================== 第 10 章关键控制点一览表 ====================
        t_ccp = add_table(
            f"{c_ccp}.1",
            "T_CCP",
            "建设项目职业病危害关键控制点（CCP）及控制措施一览表",
            [["序号", "关键控制岗位/作业区域", "设备密闭与接触方式", "关键控制危害因素", "纳入关键控制点判据", "针对性工程与管理控制措施"]],
            [
                [
                    str(c.seq_no),
                    c.unit_and_posts,
                    c.enclosure_and_mode,
                    c.factor_name,
                    c.trigger_reason,
                    c.engineering_and_mgmt_controls,
                ]
                for c in ccps
            ],
            prefer_landscape=True,
            sources=_collect_sources(
                graph.workforce_posts[:6],
                graph.monitoring_datasets,
                _kb_source("GBZ/T 196—2025", "《建设项目职业病危害预评价技术标准》"),
            ),
            data_origin="deterministic_derived",
        )

        # ==================== 构建全套 `EngineeringVerdictCard` ====================
        total_exceed = sum(m.exceed_count for m in mon_summaries)
        chem_cnt = sum(1 for h in hazards if h.category == "化学有害因素")
        dust_cnt = sum(1 for h in hazards if h.category == "粉尘")
        phys_cnt = sum(1 for h in hazards if h.category == "物理因素")
        ergo_hazards = [h for h in hazards if h.category == "人机工效学因素"]
        ergo_cnt = len(ergo_hazards)
        ht_names = [h.canonical_name for h in hazards if h.is_highly_toxic]
        in_scope_units = [u.name for u in graph.evaluation_units if u.is_in_scope]
        out_scope_units = [f"{u.name}（{u.exclusion_or_boundary_note}）" for u in graph.evaluation_units if not u.is_in_scope]

        tables_by_sec_map: dict[str, list[ReportTableData]] = {}
        for tb in tables:
            tables_by_sec_map.setdefault(tb.section_code, []).append(tb)

        cards: list[EngineeringVerdictCard] = []

        def add_card(
            sec_code: str,
            topic: str,
            conclusion: VerdictConclusion,
            facts: list[str],
            locked_nums: dict[str, str],
            stds: list[str],
            recs: list[str] | None = None,
            *,
            sources: list[SourceRef] | None = None,
        ) -> None:
            mounted_srcs = [tb.sources for tb in tables_by_sec_map.get(sec_code, [])]
            merged_sources = _collect_sources(sources, mounted_srcs, enterprise_sources if not sources and not mounted_srcs else None)
            cards.append(
                EngineeringVerdictCard(
                    card_id=f"CARD_{sec_code.replace('.', '_')}",
                    section_code=sec_code,
                    topic=sanitize_table_text_for_publication(topic),
                    conclusion=conclusion,
                    engineering_facts=[sanitize_table_text_for_publication(f) for f in facts],
                    locked_numbers={
                        k: sanitize_table_text_for_publication(v)
                        for k, v in locked_nums.items()
                    },
                    standard_citations=[sanitize_table_text_for_publication(s) for s in stds],
                    required_recommendations=[sanitize_table_text_for_publication(r) for r in (recs or [])],
                    sources=merged_sources,
                )
            )

        pf_route_blob = " ".join(
            f"{pf.name} {pf.technical_params or ''} {pf.served_locations_or_equipment}"
            for pf in graph.protection_facilities
        )
        project_has_rto_in_pf = any(
            k in pf_route_blob for k in ("RTO", "RRTO", "焚烧", "蓄热氧化")
        )
        ep_rto_parts: list[str] = [
            *(f"{u.system_type} {u.description or ''}" for u in graph.utilities),
            *(b.name for b in graph.buildings),
        ]
        if ent.existing_plant is not None:
            ep_obj = ent.existing_plant
            ep_rto_parts.extend(
                [
                    ep_obj.existing_products_summary or "",
                    ep_obj.three_simultaneities_history or "",
                    *(ep_obj.relied_capacity_margins or []),
                ]
            )
        existing_plant_has_rto = any(
            k in " ".join(ep_rto_parts).upper() for k in ("RTO", "RRTO", "焚烧", "蓄热")
        )
        project_routes_non_rto = (
            existing_plant_has_rto
            and bool(graph.protection_facilities)
            and not project_has_rto_in_pf
            and any(k in pf_route_blob for k in ("活性炭", "DA0", "布袋除尘", "水洗塔", "碱洗塔"))
        )
        non_rto_boundary_fact = (
            "废气路由核定边界：本项目新增工艺废气由局部集气罩/管道收集后接入专属防尘或活性炭净化装置排放，"
            "不并入厂区既有 RTO/焚烧处理系统，严禁在概述或沿革段写成“新增废气送入 RTO 焚烧处理”。"
            if project_routes_non_rto
            else ""
        )

        # 第 1 章判定卡
        has_chem_toxins_any = chem_cnt > 0
        stds_11 = [
            "《中华人民共和国职业病防治法》（2018年修正）",
            *(
                ["《使用有毒物品作业场所劳动保护条例》（国务院令第352号公布，2024年国务院令第797号修订）"]
                if has_chem_toxins_any
                else []
            ),
            "《建设项目职业病防护设施“三同时”监督管理办法》（原安监总局令第90号）",
            "《建设项目职业病危害风险分类管理目录》（国卫办职健发〔2021〕5号）",
        ]
        add_card(
            "1.1",
            "项目立项背景、建设单位沿革与投资性质",
            VerdictConclusion.COMPLIANT,
            [
                f"建设单位：{graph.enterprise.company_name.format_display('建设单位')}（成立于 {graph.enterprise.founded_date.format_display('园区建厂阶段')}，法定代表人：{graph.enterprise.legal_representative.format_display('已登记')}，注册资本：{graph.enterprise.registered_capital.format_display('已核定')}）。",
                f"建设项目名称：{graph.project_title.format_display('本建设项目')}（项目性质：{graph.project_nature.value}）。",
                f"立项审批/备案文号：{graph.approval_doc_code.format_display('已依法取得投资备案证')}；建设地点：{graph.enterprise.plant_location.format_display('现有工业园区厂区内')}。",
                f"国民经济行业分类：{graph.enterprise.industry_code.format_display('')} {graph.enterprise.industry_name.format_display('制造业')}，对照《建设项目职业病危害风险分类管理目录》（国卫办职健发〔2021〕5号），本项目职业病危害风险分类判定为“{graph.enterprise.risk_level.format_display('严重')}”。",
                *([non_rto_boundary_fact] if non_rto_boundary_fact else []),
            ],
            {
                "工程总投资": graph.total_investment_wan.format_display("按备案规模"),
                "职业病危害风险分类": graph.enterprise.risk_level.format_display("严重"),
            },
            stds_11,
        )

        clean_in_scope_units = [_clean_unit_or_workshop_display(u, None, "主体生产单元") for u in in_scope_units]
        add_card(
            "1.4",
            "评价范围界定与评价单元划分",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_units.table_number}《{t_units.title}》。",
                f"纳入本次预评价范围的评价单元共 {len(clean_in_scope_units)} 个：{'、'.join(clean_in_scope_units)}。",
                (f"明确排除在本次评价红线外的依托项：{'；'.join(out_scope_units)}。" if out_scope_units else "建设项目主体生产装置、储运设施及配套公辅工程全部纳入本次评价范围。"),
            ],
            {"纳入评价单元数": f"{len(clean_in_scope_units)} 个"},
            ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"],
        )

        # 第 2 章判定卡（改扩建/技改）
        if has_existing and graph.enterprise.existing_plant:
            ep = graph.enterprise.existing_plant
            raw_hist = (ep.three_simultaneities_history or "").strip()
            clean_hist = "" if _HEADING_PREFIX_NOISE_RE.match(raw_hist) else raw_hist
            ep_const_mode = getattr(ep, "construction_mode_summary", None) or getattr(ent, "construction_mode_summary", None)
            existing_eq_list_21 = list(
                dict.fromkeys(
                    e.name.strip()
                    for e in graph.equipment
                    if e.name and e.name.strip() and e.change_kind != AssetChangeKind.NEWLY_BUILT
                )
            )
            new_eq_list_21 = list(
                dict.fromkeys(
                    e.name.strip()
                    for e in graph.equipment
                    if e.name and e.name.strip() and e.change_kind == AssetChangeKind.NEWLY_BUILT
                )
            )
            eq_boundary_fact_21 = ""
            if existing_eq_list_21:
                ex_eq_str = "、".join(existing_eq_list_21[:12]) + ("等" if len(existing_eq_list_21) > 12 else "")
                new_tail = (
                    f"（本次改扩建/技改拟新增设备如{'、'.join(new_eq_list_21[:8])}{'等' if len(new_eq_list_21) > 8 else ''}属于拟建新增设施，严禁混入既有现状设备）"
                    if new_eq_list_21
                    else ""
                )
                eq_boundary_fact_21 = f"既有厂区依托/利旧及改造主体设备边界：仅限于 {ex_eq_str}{new_tail}。"
            add_card(
                "2.1",
                "现有企业规模、定员及历史“三同时”履行脉络",
                VerdictConclusion.COMPLIANT,
                [
                    f"企业成立于 {ep.established_year or '建厂初期'}，现有厂区在册核定岗位人数 {ep.existing_headcount_total.format_display('按在册编制')}（涉及 {len(graph.workforce_posts)} 个作业及管理岗位）。",
                    *(
                        [f"本次改扩建/技改实施方式：{ep_const_mode}。"]
                        if ep_const_mode
                        else []
                    ),
                    *([eq_boundary_fact_21] if eq_boundary_fact_21 else []),
                    (f"企业历次建设项目职业卫生及安全环保验收备案情况：{clean_hist}。" if clean_hist else "企业现有主体装置已依法开展职业病危害现状评价及日常定期检测。"),
                    *([non_rto_boundary_fact] if non_rto_boundary_fact else []),
                    f"历年职业病发生情况：{ep.occupational_disease_history}。",
                ],
                {"现有岗位总定员": ep.existing_headcount_total.format_display("按在册编制")},
                ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"],
            )
            exam_fact_22 = (
                f"最近一期（{exam_summary['year_label']}，共 {exam_summary['batch_count']} 批次，{exam_summary['institutions']}，报告号 {exam_summary['report_codes']}）职业健康检查合计实检 {exam_summary['total_examined']} 人，检出疑似职业病 {exam_summary['suspected']} 人、职业禁忌证 {exam_summary['contraindication']} 人。"
                if exam_summary
                else "企业定期组织接触职业病危害人员开展在岗期间职业健康检查并建立监护档案。"
            )
            planned_mgmt_rules = [
                r for r in ep.management_rules
                if not getattr(r, "is_established", True)
                or any(k in (r.execution_summary or "") for k in ("拟制定", "拟设置", "拟签订", "拟完善", "拟建立"))
            ]
            active_mgmt_cnt = max(0, len(ep.management_rules) - len(planned_mgmt_rules))
            if ep.management_rules and planned_mgmt_rules:
                mgmt_fact_22 = (
                    f"现有企业已登记职业卫生管理制度与操作规程共 {len(ep.management_rules)} 项，其中现行有效运行 {active_mgmt_cnt} 项，"
                    f"另有 {len(planned_mgmt_rules)} 项（{'、'.join(r.document_title for r in planned_mgmt_rules[:4])}）为依托本次项目同步制定/完善项（不得笼统宣称 13 项已全部现行运行）。"
                )
            else:
                mgmt_fact_22 = f"现有企业已建立健全职业卫生管理制度与操作规程共 {len(ep.management_rules) or 13} 项，配备专（兼）职 EHS 管理人员统筹日常职业病防治工作。"
            add_card(
                "2.2",
                "现有职业卫生管理机构、规章制度与健康监护执行现状",
                VerdictConclusion.BASICALLY_COMPLIANT if planned_mgmt_rules else VerdictConclusion.COMPLIANT,
                [
                    (f"相关核查与统计明细见{t_ex_mgmt.table_number}《{t_ex_mgmt.title}》。" if t_ex_mgmt else ""),
                    mgmt_fact_22,
                    exam_fact_22,
                ],
                {
                    "制度档案总项数": f"{len(ep.management_rules) or 13} 项",
                    **(
                        {"现行已运行项": f"{active_mgmt_cnt} 项", "拟同步制定完善项": f"{len(planned_mgmt_rules)} 项"}
                        if planned_mgmt_rules
                        else {}
                    ),
                },
                ["《工作场所职业卫生管理规定》（国家卫生健康委令第5号）", "GBZ 188—2025《职业健康监护技术规范》"],
            )

            fac_counts_23: list[str] = []
            locked_23: dict[str, str] = {"现有主体车间卫生特征分级": hygiene_grade}
            if graph.protection_facilities:
                fac_counts_23.append(f"防尘防毒局部排风及全面/事故通风设施 {len(graph.protection_facilities)} 套")
                locked_23["现有防护设施数"] = f"{len(graph.protection_facilities)} 套"
            if graph.ppe_configs:
                fac_counts_23.append(f"个体防护装备配发方案 {len(graph.ppe_configs)} 项")
            if filtered_emg_cfgs:
                fac_counts_23.append(f"有毒可燃气体报警、冲淋洗眼及急救器材 {len(filtered_emg_cfgs)} 项")
                locked_23["现有应急配置项"] = f"{len(filtered_emg_cfgs)} 项"
            if graph.auxiliary_facilities:
                fac_counts_23.append(f"生活卫生辅助用室 {len(graph.auxiliary_facilities)} 类")

            ep_eq_sum = getattr(ep, "existing_equipment_summary", None)
            ep_aux_sum = getattr(ep, "auxiliary_rooms_summary", None)
            facts_23 = [
                f"依据 GBZ 1—2010 统一核定现有及改扩建主体生产车间卫生特征分级为 {hygiene_grade}（与第{c_eng}章核定结果一致）。",
                (f"现有厂区台账已登记{'、'.join(fac_counts_23)}。" if fac_counts_23 else tech_profile["existing_facilities_desc"]),
                *(
                    [tech_profile["existing_facilities_desc"]]
                    if fac_counts_23
                    else []
                ),
                *([f"现有生产装置概况：{ep_eq_sum}。"] if ep_eq_sum else []),
                *([f"现有辅助用室实况：{ep_aux_sum}。"] if ep_aux_sum else []),
            ]
            add_card(
                "2.3",
                "现有职业病防护设施、PPE 与应急辅助用室运行现状",
                VerdictConclusion.COMPLIANT,
                facts_23,
                locked_23,
                ["GBZ 1—2010《工业企业设计卫生标准》"],
            )

            merged_ep_issues: list[str] = []
            for raw_iss in [
                *(getattr(ep, "non_compliance_findings", None) or []),
                *(ep.existing_issues_and_rectification or []),
            ]:
                ci = (raw_iss or "").strip().rstrip("。；;")
                if ci and ci not in merged_ep_issues:
                    merged_ep_issues.append(ci)
            ep_retro = [x.strip().rstrip("。；;") for x in (getattr(ep, "retrofitting_measures", None) or []) if x and x.strip()]
            # 同步汇总检查表识别出的既有不符合项（如淋浴器数量不足、风向遗留项、医疗协议未签）
            for chk_key in ("layout", "bldg_hyg", "aux_room", "protection", "emergency", "management"):
                for r_chk in checklists.get(chk_key, []):
                    if "不符合" in r_chk[4] and r_chk[3] not in merged_ep_issues:
                        merged_ep_issues.append(f"{r_chk[3]}（{r_chk[4]}）")
            if planned_mgmt_rules:
                planned_titles = "、".join(r.document_title for r in planned_mgmt_rules[:4])
                merged_ep_issues.append(f"现有规章制度台账中有 {len(planned_mgmt_rules)} 项待随项目补齐完善（{planned_titles}）")

            add_card(
                "2.4",
                "现有工程职业卫生薄弱点梳理与“以新带老”整改要求",
                VerdictConclusion.BASICALLY_COMPLIANT if merged_ep_issues else VerdictConclusion.COMPLIANT,
                [
                    *(
                        [f"经现状核查识别出的既有厂区不符合项及薄弱环节：{'；'.join(merged_ep_issues[:6])}。"]
                        if merged_ep_issues
                        else ["原有项目现状检测各化学毒物与粉尘浓度总体达标，局部机泵巡检区噪声及警示告知牌需持续动态维护。"]
                    ),
                    *(
                        [f"针对性“以新带老”工程与管理整改措施：{'；'.join(ep_retro[:5])}。"]
                        if ep_retro
                        else ["本次改扩建/技改工程须严格贯彻“以新带老”原则，将新增装置排风联锁、自动化投料改造与现有厂区辅助用室、照明、应急协议及防护设施补强同步实施。"]
                    ),
                ],
                {},
                ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"],
                recs=(ep_retro[:3] if ep_retro else ["结合本次改扩建同步完成既有厂区遗留不符合项及防护辅助设施“以新带老”整改"]),
            )

        # 第 3 章工程分析判定卡
        add_card(
            f"{c_eng}.1.1",
            "项目基本情况、投资规模与主要技术经济指标",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_econ.table_number}《{t_econ.title}》。",
                f"项目名称：{graph.project_title.format_display('本建设项目')}，建设性质：{graph.project_nature.value}，项目总投资：{graph.total_investment_wan.format_display('已核定')}。",
            ],
            {"总投资": graph.total_investment_wan.format_display("已核定")},
            ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"],
        )

        add_card(
            f"{c_eng}.1.2",
            "拟建地点地理位置、常年气象参数与周边环境",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_meteo.table_number}《{t_meteo.title}》。",
                f"建设地点位于 {graph.enterprise.plant_location.format_display('规划工业园区内')}，区域常年主导风向为 {se.dominant_wind_direction.format_display('按当地常年主导风向核定')}，年平均气温 {se.annual_avg_temp_c.format_display('按当地气象统计核定')}，年平均风速 {se.annual_avg_wind_speed_m_s.format_display('按当地气象统计核定')}，不处于自然疫源地。",
            ],
            {},
            ["GBZ 1—2010《工业企业设计卫生标准》"],
        )

        add_card(
            f"{c_eng}.1.3",
            "项目工程组成、公用辅助系统与利旧依托关系",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_proj_comp.table_number}《{t_proj_comp.title}》。",
                f"项目涵盖主体生产装置、仓储配套及给排水、供配电、压缩空气、废气收集净化等 {len(graph.utilities) or 6} 项公用辅助与环保系统。",
            ],
            {"纳入评价单元数": f"{len(in_scope_units)} 个"},
            ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"],
        )

        decl_hc_int = (
            int(graph.project_headcount_total.value)
            if graph.project_headcount_total.is_present and graph.project_headcount_total.value
            else None
        )
        sum_posts_hc = sum(p.headcount_total for p in graph.workforce_posts)
        if has_existing and decl_hc_int is not None and sum_posts_hc > decl_hc_int:
            hc_reconcile_fact = (
                f"核定劳动定员 {decl_hc_int} 人；表列 {len(graph.workforce_posts)} 个作业及管理岗位（对应现有厂区关联车间及公辅班组在册 {sum_posts_hc} 名人员），"
                f"本项目新增人员并入对应生产班组按 {'、'.join(s.name for s in graph.work_shifts) or '轮班制'} 协同作业（并非跨全部岗位兼职）。"
            )
        else:
            hc_reconcile_fact = (
                f"核定劳动定员 {graph.project_headcount_total.format_display('按设计编制核定')}，共梳理作业及管理岗位 {len(graph.workforce_posts)} 个，"
                f"实行 {'、'.join(s.name for s in graph.work_shifts) or '轮班制（8h/班）与常白班'}。"
            )
        add_card(
            f"{c_eng}.1.4",
            "生产工作班制、岗位设置与女工定员分析",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_posts.table_number}《{t_posts.title}》。",
                hc_reconcile_fact,
            ],
            {
                "劳动定员": graph.project_headcount_total.format_display("按设计编制核定"),
                "岗位数": f"{len(graph.workforce_posts)} 个",
            },
            ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"],
        )

        add_card(
            f"{c_eng}.2",
            "建设项目选址卫生学符合性评价",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_chk_siting.table_number}《{t_chk_siting.title}》。",
                "项目位于政府批准设立的工业/化工园区规划工业用地内，避开了自然疫源地、饮用水源保护区及居民文教密集区，选址符合 GBZ 1—2010 要求。",
            ],
            {},
            ["GBZ 1—2010《工业企业设计卫生标准》"],
        )

        site_spatial_facts = _build_site_spatial_facts(graph)
        add_card(
            f"{c_eng}.3.1",
            "厂区总平面功能分区与多层厂房竖向布置分析",
            VerdictConclusion.EXPECTED_COMPLIANT,
            [
                (f"相关核查与统计明细见{t_blds.table_number}《{t_blds.title}》（共登记 {len(graph.buildings)} 项建构筑物）。" if t_blds else "项目利用园区标准工业厂房按功能分区布置。"),
                *site_spatial_facts,
                tech_profile["layout_vertical"],
            ],
            {"建构筑物项数": f"{len(graph.buildings)} 项"},
            ["GBZ 1—2010《工业企业设计卫生标准》", "GB 50187—2012《工业企业总平面设计规范》"],
            sources=_collect_sources(graph.buildings[:6], se),
        )

        layout_noncomp_rows = [r for r in checklists["layout"] if "不符合" in r[4]]
        add_card(
            f"{c_eng}.3.2",
            "总体布局标准符合性检查表评价",
            VerdictConclusion.BASICALLY_COMPLIANT if layout_noncomp_rows else VerdictConclusion.EXPECTED_COMPLIANT,
            [
                (
                    f"相关核查与统计明细见{t_chk_layout.table_number}《{t_chk_layout.title}》，共核查 {len(checklists['layout'])} 项核心条款；"
                    f"其中功能分区与通道间距满足规范，但存在既有厂区遗留不符合项：{layout_noncomp_rows[0][3]}（判定：{layout_noncomp_rows[0][4]}）。"
                    if layout_noncomp_rows
                    else f"相关核查与统计明细见{t_chk_layout.table_number}《{t_chk_layout.title}》，共核查 {len(checklists['layout'])} 项核心条款，功能分区、风向朝向与卫生间距均符合标准要求。"
                ),
            ],
            {},
            ["GBZ 1—2010《工业企业设计卫生标准》", "GB 50187—2012《工业企业总平面设计规范》"],
            recs=(["针对既有厂区风向方位历史遗留项，强化产毒装置全密闭负压收集与厂界定期监测"] if layout_noncomp_rows else []),
        )

        stds_34 = [
            "《危险化学品目录（2015版）》（2022年调整）",
            "《高毒物品目录》（卫法监发〔2003〕142号）",
            *(
                ["《使用有毒物品作业场所劳动保护条例》（国务院令第352号公布，2024年国务院令第797号修订）"]
                if has_chem_toxins_any
                else []
            ),
        ]
        add_card(
            f"{c_eng}.4",
            "产品方案产能变化与原辅材料理化毒理源强分析",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_prods.table_number}《{t_prods.title}》、{t_mats.table_number}《{t_mats.title}》与{t_physchem.table_number}《{t_physchem.title}》。",
                f"全项目登记原辅材料共 {len(graph.materials)} 项，代表性核心物料包括：{'、'.join(rep_mat_names_dedup[:12])}。",
                (
                    (
                        f"其中列入《高毒物品目录（2003年版）》的物质为：{'、'.join(ht_names)}，须实施最高等级密闭负压与报警联锁管控。"
                        if has_real_gas_detectors
                        else f"其中列入《高毒物品目录（2003年版）》的痕量/残留组分包括：{'、'.join(ht_names)}，须在涉毒工位实施局部负压排风、中文警示告知与定期检测监护（不涉及大量高毒液体/气体突发泄漏源，无需强设固定式有毒气体报警联锁）。"
                    )
                    if ht_names
                    else "经逐一比对《高毒物品目录（2003年版）》，主要原辅材料不涉及法定高毒目录物质。"
                ),
            ],
            {"原辅材料总数": f"{len(graph.materials)} 项"},
            stds_34,
        )

        # 动态为每条产线 3.5.1 .. 3.5.K 生成高密度工艺分析判定卡（按完整句号边界清洗截取，杜绝残句与无关股权段落）
        if graph.process_lines:
            for idx_l, pline in enumerate(graph.process_lines, 1):
                clean_ov = _clean_process_excerpt(
                    pline.process_overview,
                    max_chars=520,
                    fallback_desc=tech_profile["process_fallback"],
                )
                step_snippets: list[str] = []
                for st in pline.steps[:4]:
                    cleaned_st = _clean_process_excerpt(st.description, max_chars=240, fallback_desc="")
                    if cleaned_st and cleaned_st not in clean_ov and cleaned_st not in step_snippets:
                        step_snippets.append(cleaned_st)
                step_joined = ""
                if step_snippets:
                    acc_parts: list[str] = []
                    acc_len = 0
                    for sn in step_snippets:
                        if acc_parts and acc_len + len(sn) > 460:
                            break
                        acc_parts.append(sn)
                        acc_len += len(sn)
                    step_joined = " ".join(acc_parts)
                mech_facts_l = _build_reaction_and_mechanism_facts(graph, hazards, target_line=pline)
                three_stage_l = _build_three_stage_exposure_facts(
                    graph, hazards, mon_summaries, target_line=pline, max_items=3
                )
                add_card(
                    f"{c_eng}.5.{idx_l}",
                    f"{pline.name}工艺机理与分工序暴露推演分析",
                    VerdictConclusion.EXPECTED_COMPLIANT,
                    [
                        f"产线名称：{pline.name}。",
                        f"核心工艺原理与流程实证：{clean_ov}",
                        *mech_facts_l,
                        *([f"分阶段操作细节：{step_joined}"] if step_joined else []),
                        *three_stage_l,
                    ],
                    {},
                    ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》", "GBZ 1—2010《工业企业设计卫生标准》"],
                    sources=_collect_sources(pline, graph.equipment[:6]),
                )
            eval_sub_idx = len(graph.process_lines) + 1
        else:
            mech_facts_0 = _build_reaction_and_mechanism_facts(graph, hazards, target_line=None)
            three_stage_0 = _build_three_stage_exposure_facts(
                graph, hazards, mon_summaries, target_line=None, max_items=3
            )
            add_card(
                f"{c_eng}.5.1",
                "主体生产工艺原理与作业流程分析",
                VerdictConclusion.EXPECTED_COMPLIANT,
                [
                    tech_profile["process_fallback"],
                    *mech_facts_0,
                    *three_stage_0,
                ],
                {},
                ["GBZ 1—2010《工业企业设计卫生标准》"],
            )
            eval_sub_idx = 2

        add_card(
            f"{c_eng}.5.{eval_sub_idx}",
            "生产工艺机械化、密闭化、自动化先进性评价",
            VerdictConclusion.EXPECTED_COMPLIANT,
            [
                tech_profile["process_advancement"],
            ],
            {},
            ["GBZ 1—2010《工业企业设计卫生标准》", "GB 5083—2023《生产设备安全卫生设计总则》"],
        )

        add_card(
            f"{c_eng}.6",
            "主要生产设备选型与设备布局符合性评价",
            VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"相关核查与统计明细见{t_equips.table_number}《{t_equips.title}》与{t_chk_equip.table_number}《{t_chk_equip.title}》。",
                f"全项目主要生产及公辅环保设备共计 {len(graph.equipment)} 项（总计 {sum(e.quantity_total for e in graph.equipment)} 台/套），按工艺流程顺畅紧凑布置并留足操作巡检与检修安全通道。",
            ],
            {"设备台账项数": f"{len(graph.equipment)} 项"},
            ["GB 5083—2023《生产设备安全卫生设计总则》", "GBZ 1—2010《工业企业设计卫生标准》"],
        )

        bldg_noncomp_rows = [r for r in checklists["bldg_hyg"] if "不符合" in r[4]]
        add_card(
            f"{c_eng}.7",
            "采暖通风、空气调节、采光照明及建筑材料卫生学评价",
            VerdictConclusion.BASICALLY_COMPLIANT if bldg_noncomp_rows else VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"相关核查与统计明细见{t_illum.table_number}《{t_illum.title}》与{t_chk_bldg.table_number}《{t_chk_bldg.title}》。",
                (
                    f"生产厂房采用自然通风与机械排风结合的气流组织；现状核查存在待整改遗留项：{bldg_noncomp_rows[0][3]}（{bldg_noncomp_rows[0][4]}）。"
                    if bldg_noncomp_rows
                    else "生产厂房采用自然通风与机械全面/局部排风相结合的气流组织，中控室及化验室设空调系统调节微小气候，防腐地面易清扫冲洗，人工照明照度对标 GB/T 50034—2024。"
                ),
            ],
            {},
            ["GBZ 1—2010《工业企业设计卫生标准》", "GB 50019—2015《工业建筑供暖通风与空气调节设计规范》", "GB/T 50034—2024《建筑照明设计标准》"],
        )

        aux_deficit_rows = [r for r in checklists["aux_room"] if ("不符合" in r[4] or "待增设补齐" in r[4])]
        aux_card_conclusion = (
            VerdictConclusion.BASICALLY_COMPLIANT
            if aux_deficit_rows
            else (VerdictConclusion.COMPLIANT if graph.auxiliary_facilities else VerdictConclusion.INSUFFICIENT_DATA)
        )
        ent_aux_note_38 = getattr(ent, "auxiliary_rooms_note", None) or (getattr(ent.existing_plant, "auxiliary_rooms_summary", None) if ent.existing_plant else None)
        aux_status_fact_38 = (
            f"现状核查与整改要求：{aux_deficit_rows[0][3]}（判定：{aux_deficit_rows[0][4]}）。"
            if aux_deficit_rows
            else (
                f"目前已登记配套辅助用室 {len(graph.auxiliary_facilities)} 类。"
                if graph.auxiliary_facilities
                else (f"辅助用室配置说明：{ent_aux_note_38}。" if ent_aux_note_38 else "须在防护设施设计专篇阶段按核算定额落实车间浴室、更衣室及盥洗设施配置。")
            )
        )
        add_card(
            f"{c_eng}.8",
            "车间卫生特征分级核定与辅助用室符合性评价",
            aux_card_conclusion,
            [
                f"相关核查与统计明细见{t_hyg_grade.table_number}《{t_hyg_grade.title}》、{t_aux_quant.table_number}《{t_aux_quant.title}》与{t_chk_aux.table_number}《{t_chk_aux.title}》。",
                hygiene_reason,
                f"依据 GBZ 1—2010 第7章按最大班定员 {aux_summary['max_shift_headcount']} 人（0.93折算人数基数 {aux_summary['calc_base_headcount']} 人）定量核算车间淋浴器（最少 {aux_summary['shower_min_required']} 个）、盥洗龙头、存衣柜及男女厕蹲位配置下限，妇女卫生室判定结论：{aux_summary['women_room_verdict']}。",
                aux_status_fact_38,
            ],
            {"主体车间卫生特征分级": hygiene_grade, "车间淋浴器核算下限": f"{aux_summary['shower_min_required']} 个"},
            ["GBZ 1—2010《工业企业设计卫生标准》"],
            recs=(
                [f"按 {hygiene_grade} 车间卫生特征定额增设补齐淋浴器（不少于 {aux_summary['shower_min_required']} 个）及分柜更衣室"]
                if (aux_deficit_rows or not graph.auxiliary_facilities)
                else []
            ),
        )

        # 第 4 章类比调查判定卡
        cmp_diff_notes: list[str] = []
        if "存在差异" in shift_cmp_verdict:
            cmp_diff_notes.append(f"班制差异（本项目 {proj_shift_summary} vs 类比 {ab_shift_summary}，须按工时折算比较）")
        if "小于类比" in scale_verdict or "大于类比" in scale_verdict:
            cmp_diff_notes.append(f"产能规模差异（{scale_verdict}）")
        cmp_diff_tail = f"；同时如实辨识出{'、'.join(cmp_diff_notes)}" if cmp_diff_notes else ""
        headcount_locked_str = graph.project_headcount_total.format_display("")
        ana1_facts = [
            f"相关核查与统计明细见{t_comp.table_number}《{t_comp.title}》。",
            f"选取“{ab_disp}”作为类比对象（关联关系：{ab.relation_to_target if ab else '同类工艺'}），在行业分类、核心原辅材料、生产工艺路线及地域气象条件上具备良好可比性{cmp_diff_tail}。",
        ]
        ana1_locked: dict[str, str] = {}
        if re.search(r"\d+", headcount_locked_str):
            ana1_facts.append(f"本项目核定劳动定员 {headcount_locked_str}，类比分析时与类比企业既有定员差异已单列区分，严禁混同。")
            ana1_locked["本项目核定劳动定员"] = headcount_locked_str
        add_card(
            f"{c_ana}.1",
            "类比项目选择依据与多维工程可比性论证",
            VerdictConclusion.COMPLIANT,
            ana1_facts,
            ana1_locked,
            ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"],
        )

        add_card(
            f"{c_ana}.2",
            (
                "类比企业工作日写实、体力劳动强度与防护管理现场调查"
                if has_real_analog_workday
                else "拟建项目岗位作业方式、预期接触时长与体力劳动强度分析"
            ),
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_workday.table_number}《{t_workday.title}》。",
                (
                    f"类比现场写实调查覆盖 {len(survey_rows)} 个代表性岗位，主体生产实行自动化控制与定时巡检相结合模式，体力劳动强度主要为 Ⅰ~Ⅱ 级。"
                    if has_real_analog_workday
                    else f"因原件未附类比装置独立工作日写实原始记录，本节依据拟建项目 {len(survey_rows)} 个岗位编制与同类工艺操作规程梳理各岗位作业方式、预期接触频次与体力劳动强度（主要为 Ⅰ~Ⅱ 级）。"
                ),
            ],
            {"梳理代表性岗位数": f"{len(survey_rows)} 个"},
            ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》", "GB/T 3869—1997《体力劳动强度分级》"],
        )

        # 构造 4.3 与 5.4 的实测合规与超标精准锁死句（当无化学实测记录时，严禁虚构“化学毒物检测合格率100%”！）
        if all_recs:
            mon_tbl_list = [tb for tb in (t_mon_chem, t_mon_phys, t_mon_sum) if tb is not None]
            mon_tbl_ref_str = "、".join(f"{tb.table_number}《{tb.title}》" for tb in mon_tbl_list)
            exceed_fact_lines: list[str] = []
            if len(chem_dust_recs) == 0:
                if total_exceed == 0:
                    exceed_fact_lines.append(
                        f"本次类比实测仅包含物理因素测量 {len(phys_recs)} 点次（合格率 100%，0 点次超标），"
                        "现有类比资料中未单列工作场所空气中化学有害因素及粉尘实测数据（严禁宣称化学毒物实测合格率，下文采用工程类比与 GBZ/T 298 接触指数法评估）。"
                    )
                else:
                    exceed_fact_lines.append(
                        f"本次类比实测仅包含物理因素测量 {len(phys_recs)} 点次（未提供化学毒物及粉尘空气实测数据），"
                        f"超标点位具体为：{'；'.join(phys_exceed_details[:6])}。"
                    )
            elif total_exceed == 0:
                if len(phys_recs) > 0:
                    exceed_fact_lines.append("本次类比检测中化学有害因素、生产性粉尘及物理因素各检测点次合格率均为 100%（0 点次超标）。")
                else:
                    exceed_fact_lines.append("本次类比检测中化学有害因素及生产性粉尘各检测点次合格率均为 100%（0 点次超标）。")
            else:
                if not chem_exceed_details and phys_exceed_details:
                    exceed_fact_lines.append(
                        f"本次类比检测中已测化学毒物与粉尘点位合格率均为 100%（0 点次超标）；"
                        f"全部超标仅出现在物理因素检测点位，具体超标岗位与因子为：{'；'.join(phys_exceed_details[:6])}。"
                    )
                elif chem_exceed_details and not phys_exceed_details:
                    exceed_fact_lines.append(
                        f"本次类比检测中物理因素检测合格率为 100%（0 点次超标）；"
                        f"超标点位具体为：{'；'.join(chem_exceed_details[:6])}。"
                    )
                else:
                    all_ex_str = "；".join((chem_exceed_details + phys_exceed_details)[:8])
                    exceed_fact_lines.append(f"本次类比检测具体超标岗位与因子为：{all_ex_str}。")
            add_card(
                f"{c_ana}.3",
                "类比工作场所职业病危害实测数据合规分析",
                VerdictConclusion.NON_COMPLIANT if total_exceed > 0 else VerdictConclusion.COMPLIANT,
                [
                    f"相关核查与统计明细见{mon_tbl_ref_str}。",
                    f"共纳入分析 {len(mon_summaries)} 种职业病危害因素、合计 {len(all_recs)} 个检测点次（其中化学毒物及粉尘 {len(chem_dust_recs)} 点次、物理因素 {len(phys_recs)} 点次），超标点位数为 {total_exceed} 个。",
                    *exceed_fact_lines,
                ],
                {
                    "检测危害因素种数": f"{len(mon_summaries)} 种",
                    "总检测点次": f"{len(all_recs)} 点次",
                    "超标点数": f"{total_exceed} 个",
                },
                ["GBZ 2.1—2019《工作场所有害因素职业接触限值 第1部分：化学有害因素》", "GBZ 2.2—2007《工作场所有害因素职业接触限值 第2部分：物理因素》"],
            )
        else:
            assert t_mon_compliance is not None
            has_verified_ab_rep = bool(ab and (ab.testing_report_code or ab.testing_agency))
            add_card(
                f"{c_ana}.3",
                "类比工作场所检测资料核查与预测评价方法说明",
                VerdictConclusion.COMPLIANT,
                [
                    f"相关核查与统计明细见{t_mon_compliance.table_number}《{t_mon_compliance.title}》。",
                    (
                        f"类比对象“{ab_disp}”已归档定期检测报告（{ab.testing_report_code or ab.testing_agency}），但未附逐点原始检测详表，下文结合 GBZ/T 298—2017 开展定量风险校核。"
                        if has_verified_ab_rep
                        else f"现有类比资料中未单列类比对象“{ab_disp}”工作场所空气中化学有害因素及粉尘实测数据（严禁虚构化学实测合格率），本项目统一采用 GBZ/T 298—2017 接触指数法(F.3.2)结合工程源强开展预测评估。"
                    ),
                    "本节零实测数值硬红线：现有类比资料仅提供定性达标汇总，未附逐点原始检测数值记录，正文中严禁自行编造任何具体的实测浓度、声级或温湿度数值（如具体 mg/m³、dB(A) 实测范围），仅可客观转述归档汇总达标结论并说明数据局限性。",
                ],
                {},
                ["GBZ 2.1—2019《工作场所有害因素职业接触限值 第1部分：化学有害因素》", "GBZ/T 298—2017《工作场所化学有害因素职业健康风险评估技术导则》"],
            )

        exam_fact_44 = (
            f"类比企业{exam_summary['year_label']}职业健康检查（共 {exam_summary['batch_count']} 批次）合计实检 {exam_summary['total_examined']} 人，检出疑似职业病 {exam_summary['suspected']} 人、职业禁忌证 {exam_summary['contraindication']} 人。"
            if exam_summary
            else "类比企业定期开展在岗期间职业健康检查，未发生职业病病例。"
        )
        add_card(
            f"{c_ana}.4",
            "类比企业职业健康监护结果、资料不确定度评估与类比综合结论",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_exam.table_number}《{t_exam.title}》。",
                exam_fact_44,
                "资料不确定度与可信度边界分析（GBZ/T 196—2025）：类比检测基于同类正常满负荷工况；针对类比原件未单列逐岗工作日写实记录或逐点化学检测原始明细的部分，本项目采用现行工程规程及工艺参数按保守最不利工况折算接触时长，并通过 GBZ/T 298—2017 半定量风险评估补充校核；工程建成试生产及控制效果评价阶段须开展现场个体采样检测与实际工时复核。",
            ],
            {},
            ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》", "GBZ 188—2025《职业健康监护技术规范》"],
        )

        # 第 5 章危害识别、毒理与预测评价判定卡
        ergo_count_suffix = f"、人机工效学因素 {ergo_cnt} 项" if ergo_cnt > 0 else ""
        mech_facts_511 = _build_reaction_and_mechanism_facts(graph, hazards, target_line=None)
        three_stage_511 = _build_three_stage_exposure_facts(
            graph, hazards, mon_summaries, target_line=None, max_items=4
        )
        add_card(
            f"{c_haz}.1.1",
            "生产工艺过程职业病危害因素逐环节识别与三段式暴露推演",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_dist.table_number}《{t_dist.title}》。",
                f"全项目共识别出职业病危害因素 {len(hazards)} 项（其中化学有害因素 {chem_cnt} 项、粉尘 {dust_cnt} 项、物理因素 {phys_cnt} 项{ergo_count_suffix}），经源强与暴露频次筛选确定重点评价因素 {len(focus_hazards)} 项：{'、'.join(h.canonical_name for h in focus_hazards[:15])}。",
                *mech_facts_511,
                *three_stage_511,
                tech_profile["hazard_scope_desc"],
            ],
            {
                "识别危害因素总数": f"{len(hazards)} 项",
                "重点评价因素数": f"{len(focus_hazards)} 项",
                "化学因素": f"{chem_cnt} 项",
                "粉尘因素": f"{dust_cnt} 项",
                "物理因素": f"{phys_cnt} 项",
            },
            ["《职业病危害因素分类目录》（国卫疾控发〔2015〕92号）", "GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"],
        )

        pub_util_names_str = "、".join(r[1] for r in pub_util_rows[:6])
        add_card(
            f"{c_haz}.1.2",
            "生产环境、公用辅助工程及劳动过程中的职业病危害因素识别",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_pub_util.table_number}《{t_pub_util.title}》（共对 {len(pub_util_rows)} 类公用辅助及环保治理子单元完成危害辨识，涵盖：{pub_util_names_str}）。",
                f"公用辅助与环保单元接触特征：各辅助及三废治理设施主要通过日常定时巡检、水处理/吸收液人工配药加药、除尘灰斗卸灰、废吸附介质更换及原料/危废出入库装卸等间歇作业方式产生职业暴露。",
                f"生产环境因素：{loc_short}夏季高温高湿气候及车间内主要产热装置（{heat_eq_phrase}）散热对室内微小气候的影响，以及局部封闭区域自然采光受限需依赖人工照明。",
                "劳动过程因素：倒班作业人员昼夜节律变化引起的作息疲劳、中控室长期视屏监控导致的视觉紧张，以及人工辅助投料、物料搬运装卸过程中的不良体位与局部肌肉骨骼负荷。",
                *(
                    [
                        f"人机工效学专项识别结论：本项目识别出 {'、'.join(h.canonical_name for h in ergo_hazards)} 等人机工效学因素（对应《职业病分类和目录》国卫职健发〔2024〕39号新增职业性肌肉骨骼疾病防控范围），须通过工位高度优化、自动化辅助工具及合理工间轮岗降低腕部及局部重复劳损风险。"
                    ]
                    if ergo_hazards
                    else []
                ),
            ],
            {},
            ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》", "《职业病分类和目录》（国卫职健发〔2024〕39号）"],
            sources=_collect_sources(se, graph.utilities, graph.workforce_posts[:4], graph.equipment[:4]),
        )

        abn_cat_names = "、".join(r[1] for r in abnormal_rows)
        confined_fact_513 = (
            f"受限空间高危作业专项辨识：经逐项扫描设备台账与构筑物结构，本项目存在 {'、'.join(confined_carriers)} 等典型受限空间载体；"
            f"在{format_confined_action_phrase(confined_carriers)}或内件动火检修期间，容器或池体内壁残存物料/污泥受扰动易瞬间释放高浓度有毒气体，且氮气吹扫置换残留或器壁氧化/微生物耗氧极易引发氧含量低于 19.5% VOL 的闪电式缺氧窒息，必须严格执行 GB 30871—2022 与 GBZ/T 205—2007 受限空间八项硬性准入与监护措施。"
            if confined_carriers
            else "受限空间载体排查结论：经核查全项目设备台账与建（构）筑物结构，本项目为机台式/敞开式加工车间，不涉及反应釜、储罐、地下污水调节池或大型密闭塔槽等人员进入式受限空间载体，检维修管控重点集中于停机断电挂牌上锁（LOTO）、局部排风维护与热态部件防烫。"
        )
        stds_513 = (
            [
                "GBZ/T 196—2025《建设项目职业病危害预评价技术标准》",
                "GB 30871—2022《危险化学品企业特殊作业安全规范》",
                "GBZ/T 205—2007《密闭空间作业职业危害防护规范》",
                "GBZ 2.1—2019《工作场所有害因素职业接触限值 第1部分：化学有害因素》",
            ]
            if confined_carriers
            else [
                "GBZ/T 196—2025《建设项目职业病危害预评价技术标准》",
                "GB 5083—2023《生产设备安全卫生设计总则》",
                "GBZ 2.1—2019《工作场所有害因素职业接触限值 第1部分：化学有害因素》",
            ]
        )
        add_card(
            f"{c_haz}.1.3",
            "非正常工况、设备检维修及受限空间特殊作业职业病危害识别",
            VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"相关核查与统计明细见{t_abnormal.table_number}《{t_abnormal.title}》（共识别 {len(abnormal_rows)} 类非稳态及特殊检维修场景：{abn_cat_names}）。",
                "非稳态峰值暴露机理分析：在开停车吹扫置换、机泵机械密封与阀门法兰拆检、动火补焊及环保治理设施（滤袋清灰、废活性炭拆换或喷淋塔填料冲洗）维护期间，密闭围护系统暂时打开，残液挥发、吸附质脱附或积尘扰动易在作业人员呼吸带形成远高于稳态生产的短时峰值暴露，伴随电焊烟尘、锰及其无机化合物、氮氧化物及紫外弧光接触。",
                confined_fact_513,
                *([small_vessel_tail.strip()] if small_vessel_tail.strip() else []),
            ],
            {},
            stds_513,
            sources=_collect_sources(graph.equipment[:6], graph.protection_facilities[:4]),
        )

        const_fact_514 = (
            f"施工安装分阶段危害特征（不涉及新建土建）：本项目依托/租赁既有工业厂房布置，仅涉车间内局部隔断安装及设备基础微调（产生少量钻孔微尘与电动工具噪声，不涉及大宗土方开挖与大规模混凝土浇筑振捣）；钢结构平台与工艺管线安装焊接产生电焊烟尘、锰及其无机化合物、氮氧化物、一氧化碳、臭氧及电焊弧光；局部防锈补漆与保温施工涉及微量溶剂挥发气与保温棉其他粉尘；{const_eq_sample}等单机空载调试及管道试车吹扫存在短时机械/气流噪声与试车介质微量暴露风险。"
            if is_leased_or_existing_hall
            else f"施工安装分阶段危害特征：土建基础施工与厂房改造主要产生水泥粉尘、矽尘、混凝土振捣手传振动及施工机械噪声；钢结构平台与工艺管线安装焊接集中产生电焊烟尘、锰及其无机化合物、氮氧化物、一氧化碳、臭氧及电焊弧光；设备管线防锈刷漆与绝热保温施工涉及甲苯、二甲苯、乙酸乙酯等有机溶剂蒸气及岩棉/玻璃棉粉尘；{const_eq_sample}等单机空载调试及水压/气密联动试车吹扫阶段存在瞬态高强度气流噪声与试车介质微量泄漏风险。"
        )
        const_mgmt_514 = (
            "外包安装承包商协同管控要求：建设单位须将设备吊装、管道焊接、防腐保温及电气调试承包商纳入统一 EHS 监管，在发包合同中明确安装调试期职业病防治责任，督促现场配备移动式焊烟净化器与局部排风风扇，严格落实接害作业工种个体呼吸听力防护及特种作业许可管理。"
            if is_leased_or_existing_hall
            else "外包承包商协同管控要求：建设单位须将土建、安装、防腐保温及无损检测承包商纳入统一 EHS 监管，在发包合同中明确施工期职业病防治责任，督促现场配备移动式焊烟净化器与受限/密闭部位强制轴流排风机，外委射线无损探伤须核验辐射安全许可证并实行夜间错峰清场警戒，落实接害施工工种岗前体检与个体防护监督。"
        )
        add_card(
            f"{c_haz}.1.4",
            "建设施工、防腐保温及设备单机与联动试车阶段职业病危害分析",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_const_haz.table_number}《{t_const_haz.title}》。",
                const_fact_514,
                const_mgmt_514,
            ],
            {},
            [
                "GBZ/T 196—2025《建设项目职业病危害预评价技术标准》",
                "GBZ 1—2010《工业企业设计卫生标准》",
                "GB 39800.1—2020《个体防护装备配备规范 第1部分：总则》",
            ],
            sources=_collect_sources(graph.equipment[:4], enterprise_sources),
        )

        add_card(
            f"{c_haz}.2",
            "主要化学毒物、粉尘与物理因素健康损害及法定职业病分析",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_health_chem.table_number}《{t_health_chem.title}》与{t_health_phys.table_number}《{t_health_phys.title}》。",
                f"全项目共识别职业病危害因素 {len(hazards)} 项（其中化学有害因素与粉尘合计 {len(all_chem_dust)} 项、物理因素 {len(all_phys)} 项；经初筛重点评价因素 {len(focus_hazards)} 项，其余 {max(0, len(hazards) - len(focus_hazards))} 项微量或低暴露因子已并表列示健康损害与职业禁忌证）。",
                (f"重点关注列入《高毒物品目录》物质：{'、'.join(ht_names)}，具强烈皮肤黏膜腐蚀/全身急性中毒风险。" if ht_names else "项目不涉及《高毒物品目录》物质，重点防范有机蒸气麻醉刺激、酸碱化学灼伤、粉尘致尘肺及高噪听力损伤。"),
            ],
            {
                "识别危害因素总数": f"{len(hazards)} 项",
                "重点评价因素数": f"{len(focus_hazards)} 项",
                "重点化学及粉尘因素": f"{len(chem_focus)} 项",
                "物理因素": f"{len(phys_focus)} 项",
            },
            ["《职业病分类和目录》（国卫职健发〔2024〕39号）", "GBZ 2.1—2019《工作场所有害因素职业接触限值 第1部分：化学有害因素》"],
        )

        # 5.4 半定量风险最高等级与类比超标精准锁定
        max_risk_idx = max((r.risk_index for r in risk_rows_objs), default=0)
        high_risk_items = [r for r in risk_rows_objs if r.risk_index >= 4]
        med_risk_items = [r for r in risk_rows_objs if r.risk_index == 3]
        if high_risk_items:
            high_names = "、".join(f"{r.factor_name}（R={r.risk_index}，{r.risk_label}）" for r in high_risk_items[:8])
            risk_level_fact = (
                f"GBZ/T 298—2017 半定量风险评估最高风险等级为 {max_risk_idx} 级（高风险），共检出 4 级及以上高风险条目 {len(high_risk_items)} 项（{high_names}），"
                "须严格通过工艺密闭、局部负压排风净化及个体防护措施削减暴露风险。"
            )
        elif risk_rows_objs:
            max_label = next(r.risk_label for r in risk_rows_objs if r.risk_index == max_risk_idx)
            risk_level_fact = (
                f"GBZ/T 298—2017 半定量风险评估最高风险等级为 {max_risk_idx} 级（{max_label}），"
                f"未出现 4 级及以上高风险条目（其中中等风险 {len(med_risk_items)} 项）。"
            )
        else:
            risk_level_fact = "本项目不涉及重点化学有害因素及粉尘，不适用 GBZ/T 298—2017 化学物半定量风险分级。"

        if all_recs:
            if len(chem_dust_recs) == 0:
                mon_extrap_fact = (
                    f"类比现场实测包含物理因素 {len(phys_recs)} 点次（超标 {total_exceed} 点次），未包含化学有害因素空气实测数据；"
                    f"结合拟采取的{tech_profile['prediction_controls']}，化学及粉尘因素统一应用 GBZ/T 298—2017 接触指数法(F.3.2)完成半定量暴露预测。"
                )
            elif total_exceed == 0:
                mon_extrap_fact = (
                    f"结合类比现场实测结果（化学毒物、粉尘与物理因素实测点次合格率均为 100%，超标点数 0 个）"
                    f"与拟采取的{tech_profile['prediction_controls']}进行外推预测；"
                    "对暂无现场实测数据的组分同步应用 GBZ/T 298—2017 接触指数法(F.3.2)完成半定量风险评估。"
                )
            elif not chem_exceed_details and phys_exceed_details:
                mon_extrap_fact = (
                    f"结合类比现场实测结果（已测化学毒物与粉尘点位 0 超标；仅物理因素存在 {total_exceed} 个超标点位，具体为：{'；'.join(phys_exceed_details[:6])}）"
                    f"与拟采取的{tech_profile['prediction_controls']}进行外推预测；针对超标噪声岗位须同步采取隔声降噪与佩戴高降噪护听器管控。"
                )
            else:
                all_ex_54 = "；".join((chem_exceed_details + phys_exceed_details)[:6])
                mon_extrap_fact = (
                    f"结合类比现场实测结果（超标点数 {total_exceed} 个，具体超标岗位与因子为：{all_ex_54}）"
                    f"与拟采取的{tech_profile['prediction_controls']}进行外推预测，并对超标对应工位提出强化工程排风与降噪削减要求。"
                )
            locked_54 = {"类比超标点数": f"{total_exceed} 个"}
        else:
            mon_extrap_fact = (
                f"因原件未附类比工作场所空气化学毒物实测明细，结合拟采取的{tech_profile['prediction_controls']}，"
                "对拟建项目各化学有害因素与粉尘统一应用 GBZ/T 298—2017 接触指数法(F.3.2)开展半定量风险预测评估。"
            )
            locked_54 = {}

        add_card(
            f"{c_haz}.4",
            "正常生产与异常检维修状态下各岗位接触水平预测及风险评估",
            VerdictConclusion.EXPECTED_COMPLIANT if total_exceed == 0 else VerdictConclusion.BASICALLY_COMPLIANT,
            [
                f"相关核查与统计明细见{t_risk.table_number}《{t_risk.title}》（共对 {len(risk_rows_objs)} 项化学有害因素及粉尘开展半定量风险指数与 COSHH 控制分级核算；{brief_rf_note_clean}）。",
                risk_level_fact,
                mon_extrap_fact,
                tech_profile["abnormal_risk_desc"],
            ],
            locked_54,
            ["GBZ 2.1—2019《工作场所有害因素职业接触限值 第1部分：化学有害因素》", "GBZ 2.2—2007《工作场所有害因素职业接触限值 第2部分：物理因素》", "GBZ/T 298—2017《工作场所化学有害因素职业健康风险评估技术导则》"],
        )

        # 第 6 章防护设施判定卡（若表6.1-2存在“偏低待补强”行，必须如实点名该偏低建筑，严禁写全部达标！）
        vent_deficit_bldgs = [r[1] for r in vent_quant_rows if any(k in r[6] for k in ("偏低待补强", "不足"))]
        ep_relied_margins = list(getattr(ent.existing_plant, "relied_capacity_margins", None) or []) if ent.existing_plant else []
        if vent_deficit_bldgs:
            vent_611_conclusion = VerdictConclusion.BASICALLY_COMPLIANT
        elif graph.protection_facilities or any("实配" in r[2] or "依托" in r[2] for r in vent_quant_rows):
            vent_611_conclusion = VerdictConclusion.EXPECTED_COMPLIANT
        else:
            vent_611_conclusion = VerdictConclusion.INSUFFICIENT_DATA

        add_card(
            f"{c_prot}.1.1",
            "防尘与防毒通风净化工程设施设计有效性分析",
            vent_611_conclusion,
            [
                f"相关核查与统计明细见{t_prot.table_number}《{t_prot.title}》与{t_vent.table_number}《{t_vent.title}》。",
                tech_profile["dust_toxic_controls"],
                f"依据 WS/T 757—2016、GBZ 1—2010 §6.1.6 与 GB 50019—2015 对厂房全面通风、涉毒事故排风及局部排风罩控制风速开展共 {len(vent_quant_rows)} 项定量校核。",
                *(
                    [f"依托环保排风余量实证：{'；'.join(ep_relied_margins[:3])}。"]
                    if ep_relied_margins
                    else []
                ),
                *(
                    [
                        f"通风定量校核预警：{t_vent.table_number}核查显示 {'、'.join(vent_deficit_bldgs)} 已配事故排风量低于按单层全室有效净体积核算的 12 次/h 底线（偏低待补强），须在职业病防护设施设计专篇阶段核实独立涉毒防火隔间折算净体积或增配防爆事故排风机补强。"
                    ]
                    if vent_deficit_bldgs
                    else []
                ),
                *(["施工图及防护设施设计专篇阶段须进一步逐工位核算局部排风罩罩口控制风速（0.5~1.0 m/s）与管道风速。"] if not graph.protection_facilities else []),
            ],
            {"登记防护设施条数": f"{len(prot_rows_data)} 项"},
            ["GBZ 1—2010《工业企业设计卫生标准》", "WS/T 757—2016《局部排风设施控制风速检测与评估技术规范》", "GBZ/T 194—2007《工作场所防止职业中毒卫生工程防护措施规范》", "GB/T 16758—2008《排风罩的分类及技术条件》"],
            recs=(
                [f"针对 {'、'.join(vent_deficit_bldgs)} 事故排风量偏低问题，在防护设施设计专篇中复核涉毒隔间净体积或扩容事故风机"]
                if vent_deficit_bldgs
                else ["在职业病防护设施设计专篇阶段补充各局部排风罩罩型尺寸、控制风速及系统风量水力计算书"]
            ),
        )

        has_noise_exceed_612 = any("噪声" in s for s in phys_exceed_details)
        add_card(
            f"{c_prot}.1.2",
            "防噪声振动与防暑防寒工程措施分析",
            VerdictConclusion.BASICALLY_COMPLIANT if has_noise_exceed_612 else VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"采购低噪声动力设备、泵及风机，设置减振底座、弹性软接头及独立机房建筑隔声，中控室采用双层隔声门窗；{heat_eq_phrase}敷设保温绝热层（外表面温度≤50℃），车间辅以机械排风，中控与化验室设空调降温。",
                *(
                    [
                        f"类比高噪超标岗位工程治理量化硬要求（{'；'.join(phys_exceed_details[:4])}）：严守“工程控制优先于个体防护”原则，须优先对高噪产噪机组加设全封闭/半封闭吸隔声罩（设计隔声量 ≥15~20 dB(A)）、安装阻尼弹簧/橡胶复合减振器（减振传递率衰减 ≥80%）及消声器，确保工程降噪治理后操作岗位 8h 等效声级 LEX,8h ≤ 85 dB(A)；个体防噪护听器仅作辅助补充防护。"
                    ]
                    if has_noise_exceed_612
                    else []
                ),
            ],
            {},
            ["GBZ 1—2010《工业企业设计卫生标准》", "GB/T 50087—2013《工业企业噪声控制设计规范》"],
            recs=(
                [
                    f"针对高噪超标区域（{'；'.join(phys_exceed_details[:2])}）在设计专篇明确隔声罩（隔声量≥15~20 dB(A)）与减振器量化设计参数，确保工程降噪后 LEX,8h ≤ 85 dB(A)"
                ]
                if has_noise_exceed_612
                else []
            ),
            sources=_collect_sources(graph.protection_facilities, graph.equipment[:6]),
        )

        prot_noncomp_rows = [r for r in checklists["protection"] if "不符合" in r[4]]
        add_card(
            f"{c_prot}.2",
            "职业病防护设施标准符合性检查表评价",
            VerdictConclusion.BASICALLY_COMPLIANT if prot_noncomp_rows else (VerdictConclusion.EXPECTED_COMPLIANT if graph.protection_facilities else VerdictConclusion.INSUFFICIENT_DATA),
            [
                (
                    f"相关核查与统计明细见{t_chk_prot.table_number}《{t_chk_prot.title}》；新增防护路线可行，但既有厂区存在待治理项：{prot_noncomp_rows[0][3]}（{prot_noncomp_rows[0][4]}）。"
                    if prot_noncomp_rows
                    else f"相关核查与统计明细见{t_chk_prot.table_number}《{t_chk_prot.title}》，对照 GBZ 1—2010 与 GB/T 16758—2008 逐项核查，总体技术路线合理可行，施工图阶段进一步深化风量风速参数后可满足标准要求。"
                ),
            ],
            {},
            ["GBZ 1—2010《工业企业设计卫生标准》", "GB/T 16758—2008《排风罩的分类及技术条件》"],
        )

        # 第 7 章应急救援判定卡（涉 HF 强制锁入特效三件套；若存在受限空间载体同步锁入 GB 30871—2022 八项硬措施）
        confined_eight_measures = format_gb30871_confined_space_measures(confined_carriers) if confined_carriers else ""
        hf_emg_fact_71 = (
            "涉氟介质（氢氟酸/氟化氢/六氟磷酸锂）特效急救核查：针对氟离子深部组织穿透与脱钙坏死剧毒特性，现场冲淋洗眼点旁专项配齐六氟灵（敌腐特灵）洗消液与 2.5% 葡萄糖酸钙凝胶（软膏），并与周边协议救治医院建立急救绿色通道确保常备 10% 葡萄糖酸钙注射液。"
            if has_hf_project
            else ""
        )
        emg_stds_71 = [
            "GBZ 1—2010《工业企业设计卫生标准》",
            "GBZ/T 223—2009《工作场所有毒气体检测报警装置设置规范》",
            "GB/T 50493—2019《石油化工可燃气体和有毒气体检测报警设计标准》",
            "GB 38144—2025《眼面部防护 应急喷淋和洗眼设备》",
            *(
                ["《使用有毒物品作业场所劳动保护条例》（国务院令第352号公布，2024年国务院令第797号修订）"]
                if has_chem_toxins_any
                else []
            ),
            *(
                [
                    "GB 30871—2022《危险化学品企业特殊作业安全规范》",
                    "GBZ/T 205—2007《密闭空间作业职业危害防护规范》",
                ]
                if confined_carriers
                else []
            ),
        ]
        no_gas_detector_fact = (
            "固定式气体检测报警约束：本工程不涉及大量高挥发有毒或可燃气体突发大量释放源，"
            "按 GBZ/T 223—2009 与 GB/T 50493—2019 不强制要求布设固定式气体检测报警仪（已登记便携式检查或仅局部可燃尾气监测者依附表口径表述），正文中严禁自行编造固定式探测器台数、监测介质或报警设定值。"
            if not has_real_gas_detectors
            else ""
        )
        portable_vs_fixed_fact = (
            "监测配置口径边界：企业现状台账系在投料或作业工位配备便携式气体检测仪用于巡检监测，"
            "尚未全面布设固定式声光报警联锁仪；下阶段职业病防护设施设计专篇须按附表点位与安装高度要求补齐固定式报警联锁系统，严禁在正文中将便携式检测仪混写为已建固定式报警系统。"
            if (has_real_gas_detectors and any("便携式" in " ".join(r) for r in gas_det_rows))
            else ""
        )
        add_card(
            f"{c_emg}.1",
            "气体检测报警联锁、冲淋洗眼、事故通风与应急预案体系分析",
            VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"相关核查与统计明细见{t_emg.table_number}《{t_emg.title}》与{t_gas_det.table_number}《{t_gas_det.title}》。",
                tech_profile["emergency_desc"],
                *([no_gas_detector_fact] if no_gas_detector_fact else []),
                *([portable_vs_fixed_fact] if portable_vs_fixed_fact else []),
                *([f"未单设固定式气体探头化学介质技术说明：{non_det_rationale}"] if non_det_rationale else []),
                *([hf_emg_fact_71] if hf_emg_fact_71 else []),
                *([confined_eight_measures] if confined_eight_measures else []),
            ],
            {"应急设施与物资条数": f"{len(emg_rows_data)} 项"},
            emg_stds_71,
        )

        emg_noncomp_rows = [r for r in checklists["emergency"] if "不符合" in r[4]]
        add_card(
            f"{c_emg}.2",
            "应急救援措施符合性检查表评价",
            VerdictConclusion.BASICALLY_COMPLIANT if emg_noncomp_rows else VerdictConclusion.EXPECTED_COMPLIANT,
            [
                (
                    f"相关核查与统计明细见{t_chk_emg.table_number}《{t_chk_emg.title}》；现场报警与冲洗配置总体可行，但核查发现既有管理遗留不符合项：{emg_noncomp_rows[0][3]}（{emg_noncomp_rows[0][4]}）。"
                    if emg_noncomp_rows
                    else f"相关核查与统计明细见{t_chk_emg.table_number}《{t_chk_emg.title}》，经核查报警联锁、应急冲洗、个人急救装备及医疗救援联动机制符合现行规范要求。"
                ),
            ],
            {},
            ["GBZ 1—2010《工业企业设计卫生标准》", "GBZ/T 223—2009《工作场所有毒气体检测报警装置设置规范》"],
            recs=(["试生产前与周边具备职业中毒/化学灼伤救治能力的医疗机构补签正式医疗救援协议并组织联合演练"] if emg_noncomp_rows else []),
        )

        # 第 8 章 PPE 判定卡
        ppe_haz_summary = "、".join(h.canonical_name for h in focus_hazards[:6]) or "化学有害因素、粉尘及噪声"
        add_card(
            f"{c_ppe}.1",
            "各接害岗位个体防护装备选型与配发周期分析",
            VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"相关核查与统计明细见{t_ppe.table_number}《{t_ppe.title}》与{t_ppe_quant.table_number}《{t_ppe_quant.title}》。",
                f"针对本项目各作业岗位接触的重点职业病危害因素（{ppe_haz_summary}等），严格依据 GB 2890—2022（按沸点 65℃ 红线区分 A/AX 型有机滤毒盒及 B/E/K 型无机酸碱滤盒）、GB 2626—2019 与 GB 23466—2025（SNR×0.6 有效降噪及无防护最长暴露时长核算）完成分类选配与定量效用校核。",
            ],
            {"PPE配备方案条数": f"{len(ppe_rows_data)} 项"},
            ["GB 39800.1—2020《个体防护装备配备规范 第1部分：总则》", "GB 2890—2022《呼吸防护 自吸过滤式防毒面具》", "GB 18664—2025《呼吸防护装备的选择、使用和维护》", "GB 23466—2025《听力防护装备的选择、使用和维护》"],
        )

        add_card(
            f"{c_ppe}.2",
            "个人使用的职业病防护用品符合性检查表评价",
            VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"相关核查与统计明细见{t_chk_ppe.table_number}《{t_chk_ppe.title}》，防护选型与更换管理符合 GB 39800.1—2020 要求。",
            ],
            {},
            ["GB 39800.1—2020《个体防护装备配备规范 第1部分：总则》"],
        )

        # 第 9 章职业卫生管理、体检与经费判定卡
        existing_ep_91 = graph.enterprise.existing_plant if has_existing else None
        if existing_ep_91 and existing_ep_91.management_rules:
            established_rule_cnt = sum(
                1
                for r in existing_ep_91.management_rules
                if getattr(r, "is_established", True)
                and not any(k in (r.execution_summary or "") for k in ("拟制定", "拟设置", "拟签订", "拟完善", "拟建立"))
            )
        else:
            established_rule_cnt = 13
        need_rule_completion = has_existing and 0 < established_rule_cnt < 13
        add_card(
            f"{c_mgmt}.1",
            "职业卫生管理机构、规章制度与工作场所警示标识符合性评价",
            VerdictConclusion.BASICALLY_COMPLIANT if need_rule_completion else VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"相关核查与统计明细见{t_signs.table_number}《{t_signs.title}》与{t_chk_mgmt.table_number}《{t_chk_mgmt.title}》。",
                (
                    f"建设单位现已建立 {established_rule_cnt} 项职业卫生管理制度，设立管理机构并配备专（兼）职管理人员；投产前须结合本次改扩建工程同步补齐至 13 项法定管理制度与岗位操作规程，落实劳动合同如实告知并在重点危害区域规范设置公告栏、警示标识及中文警示说明。"
                    if need_rule_completion
                    else "建设单位设立职业卫生管理机构并配备专（兼）职管理人员，健全 13 项法定管理制度与岗位操作规程，落实劳动合同如实告知并在重点危害区域规范设置公告栏、警示标识及中文警示说明。"
                ),
            ],
            {},
            ["《工作场所职业卫生管理规定》（国家卫生健康委令第5号）", "GBZ 158—2003《工作场所职业病危害警示标识》", "GBZ/T 225—2010《用人单位职业病防治指南》"],
            recs=(
                [f"投产前将现有 {established_rule_cnt} 项职业卫生管理制度补齐至全套 13 项法定制度并修订发布对应岗位操作规程"]
                if need_rule_completion
                else []
            ),
        )

        add_card(
            f"{c_mgmt}.2",
            "拟建项目职业健康监护执行计划符合性评价",
            VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"相关核查与统计明细见{t_surv.table_number}《{t_surv.title}》。",
                f"已针对筛选出的 {len(surv_plan)} 项重点接触职业病危害因素逐一明确上岗前、在岗期间及离岗时的必检医学项目、检查周期与职业禁忌证，严格执行一人一档管理。",
            ],
            {"重点监护危害因素数": f"{len(surv_plan)} 项"},
            ["GBZ 188—2025《职业健康监护技术规范》"],
        )

        add_card(
            f"{c_mgmt}.3",
            "职业病防治专项经费概算与保障机制评价",
            VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"相关核查与统计明细见{t_budget.table_number}《{t_budget.title}》。",
                budget_summary_note,
                f"项目总投资 {graph.total_investment_wan.format_display('已核定')}，职业病防治专项经费（{ehs_inv_disp}）全面覆盖防尘防毒通风净化、防噪防暑、应急报警冲淋、辅助用室、个体防护警示标识及评价检测体检培训 6 大法定科目，专款专用。",
            ],
            {
                "项目总投资": graph.total_investment_wan.format_display("已核定"),
                "防治专项经费": ehs_inv_disp,
            },
            ["《中华人民共和国职业病防治法》（2018年修正）", "GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"],
        )

        # 第 10 章关键控制点判定卡
        add_card(
            f"{c_ccp}.1",
            "职业病危害关键控制点（CCP）筛选判据与针对性管控措施",
            VerdictConclusion.COMPLIANT,
            [
                f"相关核查与统计明细见{t_ccp.table_number}《{t_ccp.title}》。",
                f"综合毒性等级、挥发逸散风险、接触频度及类比实测水平，确定本项目职业病危害关键控制项共 {len(ccps)} 项（涵盖 {'、'.join(c.factor_name for c in ccps[:10])}），作为下阶段职业病防护设施设计专篇与日常监督的核心管控靶点。",
            ],
            {"关键控制点项数": f"{len(ccps)} 项"},
            ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》"],
        )

        def _collect_mandatory_remediation_and_uncertainties() -> tuple[list[str], list[str], list[str]]:
            """全报告通用强制整改项、竣工验收前置否决项与资料不确定性聚合器。"""
            eng_recs: list[str] = []
            vetoes: list[str] = []
            uncerts: list[str] = []

            def _add_unique(lst: list[str], msg: str) -> None:
                m = (msg or "").strip().rstrip("。；;")
                if m and m not in lst:
                    lst.append(m)

            # 1. 辅助用室缺口（如淋浴器数量不足）
            for r in checklists.get("aux_room", []):
                if any(k in r[4] for k in ("不符合", "待增设", "补齐")):
                    msg = f"按卫生特征分级定额增设补齐辅助用室缺失项：{r[3]}"
                    _add_unique(eng_recs, msg)
                    _add_unique(vetoes, msg)

            # 2. 气体检测报警超限或点位缺配
            alarm_bad_rows = [
                r for r in gas_det_rows
                if len(r) > 7 and any(k in r[7] for k in ("不符合", "超限", "高于", "超标", "待补配", "待增设"))
            ]
            if alarm_bad_rows:
                meds = "、".join(dict.fromkeys(r[2] for r in alarm_bad_rows))
                msg = f"在所有涉毒涉燃释放源补齐/校准固定式有毒可燃气体检测报警仪（涉及 {meds}），报警值严格调校至 ≤MAC/PC-STEL 或 GBZ/T 223—2009 限值（如 HF ≤2 mg/m³、HCl ≤7.5 mg/m³）并实现 24h 远传与事故风机自动联锁"
                _add_unique(eng_recs, msg)
                _add_unique(vetoes, msg)

            # 3. 应急救援检查不符合项（如专科医疗救援协议缺失）
            for r in checklists.get("emergency", []):
                if "不符合" in r[4]:
                    msg = f"整改应急救援配置与联动缺陷：{r[3]}"
                    _add_unique(eng_recs, msg)
                    _add_unique(vetoes, msg)

            # 4. 通风定量校核：12次/h 事故排风量不足、大空间未划定涉毒隔间边界/净体积
            for r in t_vent.rows:
                row_txt = " ".join(r)
                verdict_txt = r[6] if len(r) > 6 else ""
                if any(k in verdict_txt for k in ("偏低待补强", "不足")) or re.search(r"差[值额]?\s*-\s*\d+", row_txt):
                    msg = f"复核 {r[1]} 防火隔间净体积并增配防爆事故排风机，确保涉毒事故排风换气次数达到 ≥12 次/h 强制底线（{r[5]}）"
                    _add_unique(eng_recs, msg)
                    _add_unique(vetoes, msg)
                elif any(k in row_txt for k in ("未划定", "未明确净体积", "大空间")) and "不套用" not in row_txt:
                    msg = f"针对 {r[1]} 须结合工艺布局划定涉毒封闭隔间边界，在防护设施设计专篇中明确各隔间净体积、事故排风量及风机最低选型风量（≥12 次/h）"
                    _add_unique(eng_recs, msg)
                    _add_unique(vetoes, msg)

            # 5. 防护设施异常过滤风速参数（如袋式除尘器参数误标注 ≥5 m/s）
            for r in t_prot.rows:
                name_blob = f"{r[1]} {r[2]}"
                param_blob = r[4] if len(r) > 4 else ""
                if any(k in name_blob for k in ("袋式", "布袋")) and "除尘" in name_blob:
                    m_vel = re.search(r"(\d+(?:\.\d+)?)\s*m\s*/\s*s", param_blob, re.IGNORECASE)
                    if m_vel and float(m_vel.group(1)) >= 5.0:
                        msg = f"核实 {r[2]} 原件标注的异常速度参数（{m_vel.group(0)} 疑为风管风速误填），设计专篇须按滤袋实际过滤面积重新核算过滤风速并严格控制在 0.6~1.5 m/min（0.01~0.025 m/s）合理区间"
                        _add_unique(eng_recs, msg)
                        _add_unique(vetoes, msg)

            # 6. 粉尘工序缺失除尘预处理直入活性炭吸附
            prot_noncomps_txt = " ".join(r[3] for r in checklists.get("protection", []) if "不符合" in r[4])
            if has_missing_dust_collector or any("不符合" in r[4] for r in checklists.get("protection", [])):
                for r in checklists.get("protection", []):
                    if "不符合" in r[4]:
                        _add_unique(eng_recs, f"补齐职业病防护设施缺陷：{r[3]}")
                        _add_unique(vetoes, f"落实防护设施补配整改：{r[3]}")
                if has_missing_dust_collector and "未单独配置" not in prot_noncomps_txt and "除尘" not in prot_noncomps_txt:
                    msg = "严禁投料混料粉尘未经除尘预处理直接接入活性炭吸附层，须在产尘工位前置增设脉冲滤筒/袋式局部排风除尘装置（罩口控制风速 ≥0.5~1.0 m/s、除尘效率 ≥99%），经除尘后方可接入有机废气净化系统"
                    _add_unique(eng_recs, msg)
                    _add_unique(vetoes, msg)

            # 7. 类比噪声/化学超标 -> 量化工程控制目标（工程控制优先于个体防护）
            if any("噪声" in s for s in phys_exceed_details):
                ex_noise = "；".join(phys_exceed_details[:4])
                msg = f"针对类比高噪超标点位（{ex_noise}），坚持“工程控制优先于个体防护”原则：设计专篇须明确吸隔声罩（设计隔声量 ≥15~20 dB(A)）与减振底座（减振效率 ≥80%）等量化降噪参数，确保工程治理后岗位 LEX,8h ≤ 85 dB(A)，个体护听器仅作补充"
                _add_unique(eng_recs, msg)
                _add_unique(vetoes, msg)
            if chem_exceed_details:
                msg = f"针对类比化学物/粉尘超标岗位（{'；'.join(chem_exceed_details[:4])}），强化密闭负压捕集与事故排风联锁确保投产达标"
                _add_unique(eng_recs, msg)
                _add_unique(vetoes, msg)

            # 8. 护听器过度保护调整建议
            if any("SNR 20~25" in " ".join(r) or "过度保护" in " ".join(r) for r in t_ppe_quant.rows):
                _add_unique(eng_recs, "护听器选型由过高衰减型号调整为推荐 SNR 20~25 dB 型号（确保耳内有效声级维持在 70~80 dB(A)，防止过度保护漏听设备报警声）")

            # 9. 盐酸 99% 等物料参数异常复核
            for m_item in graph.materials:
                if "极限浓度约37%" in (m_item.composition_pct or "") or "饱和浓度≤37%" in (m_item.composition_pct or ""):
                    _add_unique(eng_recs, f"核实并修正原辅材料 `{m_item.name}` 实际浓度（常压商品盐酸极限浓度约37%），防护设施设计专篇须据此同步校核源强与通风换气量")
                    break

            # 10. 管理制度与职业健康管理缺项
            for r in checklists.get("management", []):
                if "不符合" in r[4] or "补齐" in r[4]:
                    _add_unique(eng_recs, f"投产前完成职业卫生管理整改与制度完善：{r[3]}")
                    if "制度" in f"{r[1]} {r[3]}":
                        _add_unique(vetoes, f"投产前补齐至 13 项法定职业卫生管理制度并发布实施（{r[3]}）")
                    else:
                        _add_unique(vetoes, f"投产前落实职业卫生管理整改闭环（{r[3]}）")

            # 11. 类比工作日写实缺失之不确定性边界
            if not has_real_analog_workday:
                _add_unique(
                    uncerts,
                    "类比基础资料不确定性声明（GBZ/T 196—2025）：因类比原件未单列逐岗工作日写实原始调查记录，本评价各岗位接触时长系依据设计班制与同类规程保守估算；建设项目竣工试运行开展职业病危害控制效果评价时，必须补充现场实测工作日写实与全班个体采样检测对预测结果进行复核校验",
                )

            return eng_recs, veto_list_uniq(vetoes), uncerts

        def veto_list_uniq(items: list[str]) -> list[str]:
            return list(dict.fromkeys(items))

        mand_eng_recs, veto_items_12, uncertainty_notes_12 = _collect_mandatory_remediation_and_uncertainties()

        # 第 11 章补充建议判定卡（严格过滤非工程证照/OCR类缺口；若存在受限空间载体同步锁入 GB 30871—2022 八项硬措施）
        eng_gap_titles = _filter_engineering_gaps(graph.information_gaps)
        adv_112_stds = [
            "GB/T 16758—2008《排风罩的分类及技术条件》",
            "GBZ/T 223—2009《工作场所有毒气体检测报警装置设置规范》",
            "GB 38144—2025《眼面部防护 应急喷淋和洗眼设备》",
            *(
                [
                    "GB 30871—2022《危险化学品企业特殊作业安全规范》",
                    "GBZ/T 205—2007《密闭空间作业职业危害防护规范》",
                ]
                if confined_carriers
                else []
            ),
        ]
        adv_112_recs = list(eng_gap_titles)
        for m_rec in mand_eng_recs:
            if m_rec not in adv_112_recs:
                adv_112_recs.append(m_rec)
        if confined_carriers:
            cs_full_txt = "、".join(confined_carriers)
            cs_act_txt = format_confined_action_phrase(confined_carriers)
            adv_112_recs.append(
                f"对{cs_full_txt}等受限空间{cs_act_txt}严格落实 GB 30871—2022 八项硬措施（盲板隔绝、断电 LOTO、先通风再检测后作业、19.5%~23.5% VOL 氧含量标准、连续监测、双人监护、正压 SCBA 与救生三脚架）"
            )
        add_card(
            f"{c_adv}.2",
            "职业病防护设施设计专篇阶段的工程防护与建筑卫生学深化建议",
            VerdictConclusion.BASICALLY_COMPLIANT if veto_items_12 else VerdictConclusion.COMPLIANT,
            [
                *(
                    [f"针对现阶段识别出的待深化工程防护与通风建筑参数（{'；'.join(eng_gap_titles)}），建设单位在委托设计单位编制《职业病防护设施设计专篇》时须逐项完成定量水力与风量计算。"]
                    if eng_gap_titles
                    else ["设计单位应在《职业病防护设施设计专篇》及施工图阶段进一步落实各局部排风罩型式优选、罩口控制风速核算与风量水力平衡调试。"]
                ),
                *(
                    [f"本次评价梳理出的关键工程隐患及定量整改硬要求如下：{'；'.join(f'（{i+1}）{r}' for i, r in enumerate(mand_eng_recs))}。"]
                    if mand_eng_recs
                    else []
                ),
                (
                    "投料口、取样口及加工包装工位集气罩口平均控制风速应保持在 0.5~1.0 m/s（柜式排风罩≥0.5 m/s）；有毒或可燃气体报警器安装高度应根据被测气体相对空气密度（重于空气距地坪 0.3~0.6 m，轻于空气高出释放源 0.5~2.0 m）精确布设并与事故风机联锁调试。"
                    if has_real_gas_detectors
                    else "投料口、取样口及加工包装工位集气罩口平均控制风速应保持在 0.5~1.0 m/s（柜式排风罩≥0.5 m/s），保持局部排风罩罩口微负压稳定捕集。"
                ),
                *([confined_eight_measures] if confined_eight_measures else []),
            ],
            {},
            adv_112_stds,
            recs=adv_112_recs,
            sources=_collect_sources(graph.protection_facilities, graph.emergency_configs, enterprise_sources),
        )

        add_card(
            f"{c_adv}.3",
            "个体防护装备有效性管理、职业卫生培训与现场警示告知建议",
            VerdictConclusion.COMPLIANT,
            [
                f"建立滤毒罐/滤毒盒破穿时间核算与强制定期更换台账，严禁防尘口罩与防毒面具混用；对新入职及转岗员工 100% 开展岗前职业卫生培训与考核，在{tech_profile['sign_locations']}规范悬挂 GBZ 158 图形标识与中文警示说明卡。",
            ],
            {},
            ["GB 39800.1—2020《个体防护装备配备规范 第1部分：总则》", "GBZ 158—2003《工作场所职业病危害警示标识》"],
        )

        # 第 12 章（或新建第 11 章）综合结论判定卡（强制锁死竣工验收前置否决项与类比不确定性声明）
        veto_concl_tail = (
            "；同时存在以下竣工验收前置否决项（须在职业病防护设施设计专篇与施工阶段逐项整改落实，未验收达标不得投入生产使用）："
            + "；".join(f"[{i+1}] {v}" for i, v in enumerate(veto_items_12))
            if veto_items_12
            else ""
        )
        uncert_concl_tail = (
            f" {'；'.join(uncertainty_notes_12)}。"
            if uncertainty_notes_12
            else ""
        )
        add_card(
            f"{c_con}.1",
            "建设项目职业病危害预评价六项分条法定结论与可行性综合判定",
            VerdictConclusion.BASICALLY_COMPLIANT if veto_items_12 else VerdictConclusion.EXPECTED_COMPLIANT,
            [
                f"（1）职业病危害风险分类结论：“{graph.enterprise.company_name.format_display()}{graph.project_title.format_display()}”属于“{graph.enterprise.industry_code.format_display('')} {graph.enterprise.industry_name.format_display('制造业')}”，判定为职业病危害“{graph.enterprise.risk_level.format_display('严重')}”的建设项目。",
                "（2）选址与总体布局评价结论：项目选址符合工业园区总体规划，功能分区明确，总平面及竖向布置符合 GBZ 1—2010 与 GB 50187—2012 要求。",
                f"（3）生产工艺与设备布局评价结论：项目配置主要设备 {len(graph.equipment)} 项，{tech_profile['conclusion_process_desc']}，生产工艺与设备布局符合 GBZ 1—2010 与 GB 5083—2023 要求。",
                f"（4）主要职业病危害因素及接触水平预测结论：项目存在职业病危害因素共 {len(hazards)} 项（重点评价因素 {len(focus_hazards)} 项，关键控制点 {len(ccps)} 项）；在各项工程防护正常运行条件下，预计正常生产各岗位浓（强）度可符合 GBZ 2.1—2019 与 GBZ 2.2—2007 接触限值要求"
                + (
                    f"（注：现行 GBZ 2.1—2019 暂未制定接触限值的 {'、'.join(chem_no_oel[:6])} 等物质，已参照 GBZ/T 298—2017 完成半定量职业健康风险评估与密闭通风受控判定）。"
                    if chem_no_oel
                    else "。"
                )
                + uncert_concl_tail,
                f"（5）防护设施、应急救援、PPE、建筑卫生学、辅助用室及管理经费评价结论：主体车间卫生特征分级判定为 {hygiene_grade}；拟采取的防尘防毒防噪防暑设施、应急救援配置、个体防护选型、健康监护计划及防治经费概算总体符合国家职业卫生法规标准{veto_concl_tail}（局部排风风量风速等施工图参数须在职业病防护设施设计专篇阶段进一步核定落实）。",
                "（6）综合可行性结论：本建设项目在认真落实可行性研究报告拟采取的各项职业病防护措施、严格执行职业病防护设施“三同时”制度，并按期完成上述全部整改建议及竣工验收前置否决项（未整改达标不得投入生产使用）的前提下，在职业病防治方面是可行的。",
            ],
            {
                "职业病危害风险分类": graph.enterprise.risk_level.format_display("严重"),
                "识别危害因素总数": f"{len(hazards)} 项",
                "重点评价因素数": f"{len(focus_hazards)} 项",
                "关键控制点项数": f"{len(ccps)} 项",
                "主体车间卫生特征分级": hygiene_grade,
            },
            ["GBZ/T 196—2025《建设项目职业病危害预评价技术标准》", "GBZ 1—2010《工业企业设计卫生标准》"],
        )

        return ReportEvaluationBundle(
            report_kind=self.report_kind,
            guide_standard=self.guide_standard,
            sections=sections,
            tables=tables,
            verdict_cards=cards,
        )
