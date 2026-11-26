"""双色全链路溯源依据提取器 (`ehs_eval.web.provenance_extractor`)。

将每一节正文、工程判定卡 (`EngineeringVerdictCard`)、挂载表格与企业数字底座 (`CanonicalProjectGraph`)
自动解析为两类语义严格隔离的溯源徽标 (`ProvenanceBadge`)：
1. 墨蓝硬依据 (`basis_type="standard_or_source"`):
   - 判定卡锁定受控数值 (`card.locked_numbers`) 及其在企业原始收资文件中的精确页码/表号摘录 (`SourceRef`)；
   - 经 `standards_kb.sqlite` 核验的现行国家/行业标准与法规条款 (`card.standard_citations` 与正文标准号)；
   - 与当前章节主题对应的底座 `SourceRef` 原始凭证（如备案证号、企业概况、气象参数、类比检测、体检报告、工艺产线）。
2. 琥珀色设计建议 (`basis_type="design_advice"`):
   - 明确识别正文、表格与判定卡中的工程推荐参考值、地区气候统计参考值及“须在下阶段职业病防护设施设计专篇/施工图设计核实”事项，
     绝不将设计建议伪装为企业实测事实，直接供给 S7 右侧溯源侧栏与闸口 ③ 终审确认清单。
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Iterable

from ehs_eval.authoring.segmented_writer import DraftedSection
from ehs_eval.domain import CanonicalProjectGraph, SourceRef, TracedValue
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.protocol import (
    EngineeringVerdictCard,
    ReportTableData,
    SectionDefinition,
    VerdictConclusion,
)
from ehs_eval.web.schemas import ProvenanceBadge

_STD_CODE_RE = re.compile(
    r"((?:GBZ/T|GBZ|GB/T|GB|WS/T|AQ/T|AQ)\s*\d+(?:\.\d+)?[—\-](?:19|20)\d{2})"
)
_KNOWN_FILE_EXT_RE = re.compile(r"\.(?:pdf|docx?|xlsx?|csv|txt|md|png|jpe?g)$", re.IGNORECASE)
_PAGE_LOC_RE = re.compile(r"(?:p\.?\s*|第\s*)(\d+)\s*页?", re.IGNORECASE)


def make_doc_id(file_name: str) -> str:
    """基于文件名生成确定性 12 位文档 ID，供全链路原件跳转与预览索引一致使用。"""
    normalized = Path((file_name or "").strip()).name
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:12]


def parse_page_from_locator(page_or_loc: str | None) -> int | None:
    """从定位字符串（如 `p.1`、`第12页`）解析 1-based 页码。"""
    if not page_or_loc:
        return None
    m = _PAGE_LOC_RE.search(page_or_loc)
    if not m:
        return None
    try:
        val = int(m.group(1))
        return val if val >= 1 else None
    except ValueError:
        return None


def match_registered_source_file(
    doc_name: str | None,
    registered_names: Iterable[str],
) -> str | None:
    """将 SourceRef/冲突候选中的文档名安全对齐到项目已登记的原始文件名。"""
    if not doc_name:
        return None
    raw = Path(doc_name.strip()).name
    if not raw:
        return None
    reg_list = [Path(r.strip()).name for r in registered_names if r and r.strip()]
    if raw in reg_list:
        return raw

    raw_stem = _DOC_EXT_RE.sub("", _DOC_PREFIX_RE.sub("", raw)).strip().lower()
    raw_ext = Path(raw).suffix.lower()
    if raw_stem:
        # 优先同扩展名匹配（如 04_现状评价报告.docx -> 04_原有项目_现状评价报告.docx）
        for cand in reg_list:
            if raw_ext and Path(cand).suffix.lower() != raw_ext:
                continue
            cand_stem = _DOC_EXT_RE.sub("", _DOC_PREFIX_RE.sub("", cand)).strip().lower()
            if raw_stem == cand_stem or raw_stem in cand_stem or cand_stem in raw_stem:
                return cand
        for cand in reg_list:
            if raw in cand or cand in raw:
                return cand

    if _KNOWN_FILE_EXT_RE.search(raw):
        return raw
    return None


def verify_standard_badge_state(
    std_code: str,
    kb: StandardsRepository | None,
) -> tuple[str, str]:
    """调用 StandardsRepository.verify_standard 动态核验标准现行状态，返回 `(standard_state, locator)`。"""
    if kb is None:
        return "未收录", "标准库未收录"
    try:
        info = kb.verify_standard(std_code)
    except Exception:
        return "未收录", "标准库未收录"

    raw_state = (info.state or "").strip()
    if raw_state in ("现行", "实施中", "待实施"):
        return "现行", "现行有效标准"
    if raw_state == "废止":
        if info.latest_active_code:
            return "废止", f"已废止标准（现行替代：{info.latest_active_code}）"
        return "废止", "已废止标准"
    return "未收录", "标准库未收录"

# 琥珀色『设计建议 / 待专篇核实』正则规则：(匹配正则, 规范标题, 补充说明)
_DESIGN_ADVICE_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(r"(?:控制风速|罩口风速|设计风速)[^。；\n]{0,24}(?:0\.5\s*[~～\-]\s*1\.0|≥\s*0\.5)\s*m/s"),
        "局部排风罩控制风速建议值",
        "属工程防护设计推荐参考值，非企业实测值，须在职业病防护设施设计专篇阶段逐点核算。",
    ),
    (
        re.compile(r"(?:0\.5\s*[~～\-]\s*1\.0\s*m/s|≥\s*0\.5\s*m/s)"),
        "排风控制风速参考阈值",
        "属通用卫生工程建议参数，须在下阶段设计专篇结合罩型与风量水力计算确认。",
    ),
    (
        re.compile(r"换气次数\s*[≥>=]?\s*12\s*次/h"),
        "事故排风换气次数规范建议",
        "依据 GBZ 1 / GB 50019 提出的事故排风设计下限要求，须在施工图暖通专业落实联锁风量。",
    ),
    (
        re.compile(r"(?:服务半径[^。；\n]{0,10}15\s*m|15\s*m\s*服务半径)"),
        "冲淋洗眼器服务半径规范要求",
        "属 GB 38144 规范配置建议，须在施工图总图与管道布置阶段复核点位与防冻供水。",
    ),
    (
        re.compile(r"外表面温度\s*[≤<=]?\s*50\s*℃"),
        "热源绝热保温外表面温度建议",
        "属防暑防烫工程设计建议指标，须在施工图保温选型中落实。",
    ),
    (
        re.compile(r"(?:降噪\s*\d+\s*[~～\-]\s*\d+\s*dB|SNR\s*[≥>=]?\s*25\s*dB)"),
        "降噪与护听器衰减设计参考值",
        "属工程控制与个体防护选型建议值，投产后须以控制效果评价实测声级为准。",
    ),
    (
        re.compile(r"(?:气候统计参考值|当地气象部门公开常年气候统计)"),
        "地区气候统计参考值",
        "项目原始资料未提供完整气象实测项，采用当地气象公开常年气候统计参考值，已与企业原件区分标注。",
    ),
    (
        re.compile(r"(?:设计专篇|施工图设计|下阶段[^。；\n]{0,16}(?:核实|核算|明确|确定))"),
        "待下阶段设计专篇核实事项",
        "当前处于可行性研究/预评价阶段，本项施工图级详细参数须转入《职业病防护设施设计专篇》闭环落实。",
    ),
)


_DOC_PREFIX_RE = re.compile(r"^\d+[_\-.\s]+")
_DOC_EXT_RE = re.compile(r"\.(?:pdf|docx?|xlsx?|csv|txt|png|jpe?g)$", re.IGNORECASE)
_TRAILING_LEAKED_LABEL_RE = re.compile(r"\s*(?:项目总投资|项目法人单位|建设性质)\s*$")


def _humanize_doc_name(doc_name: str, max_len: int = 16) -> str:
    """去除文件名前缀编号与扩展名，保留简洁可读标题。"""
    name = _DOC_PREFIX_RE.sub("", doc_name.strip())
    name = _DOC_EXT_RE.sub("", name).strip()
    if not name:
        name = doc_name.strip()
    if len(name) > max_len:
        return name[: max_len - 1] + "…"
    return name


def _clean_quote(s: str | None, max_len: int = 68) -> str:
    """清洗原文摘录中的下划线、多余空白与尾部串行字段标签。"""
    if not s:
        return ""
    cleaned = re.sub(r"[_\s]+", " ", s).strip()
    cleaned = _TRAILING_LEAKED_LABEL_RE.sub("", cleaned).strip()
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned


def format_source_ref(ref: SourceRef) -> str:
    """将 SourceRef 格式化为紧凑的单行证据定位符（如 `投资项目备案证 · p.1`）。"""
    title = _humanize_doc_name(ref.doc_name)
    loc_parts: list[str] = []
    if ref.page is not None:
        loc_parts.append(f"p.{ref.page}")
    if ref.section_or_clause:
        loc_parts.append(f"§{ref.section_or_clause}")
    if ref.table_index is not None:
        loc = f"表#{ref.table_index + 1}"
        if ref.row_index is not None:
            loc += f" 行{ref.row_index + 1}"
        loc_parts.append(loc)
    if loc_parts:
        return f"{title} · {' '.join(loc_parts)}"
    return title


def _sentence_around(text: str, start: int, end: int, max_len: int = 110) -> str:
    """截取命中片段所在完整短句，便于审阅人快速定位上下文。"""
    left = max(text.rfind("。", 0, start), text.rfind("；", 0, start), text.rfind("\n", 0, start))
    right_candidates = [pos for pos in (text.find("。", end), text.find("；", end), text.find("\n", end)) if pos != -1]
    right = min(right_candidates) if right_candidates else len(text)
    snippet = text[left + 1 : right].strip()
    if not snippet:
        snippet = text[max(0, start - 24) : min(len(text), end + 36)].strip()
    if len(snippet) > max_len:
        return snippet[: max_len - 1] + "…"
    return snippet


def _traced_value_locator(tv: TracedValue) -> tuple[str, str | None, SourceRef | None]:
    """返回 (source_locator, quote_snippet, first_source_ref)。"""
    if tv.sources:
        first = tv.sources[0]
        return format_source_ref(first), first.quote_snippet, first
    if tv.derivation_formula:
        return f"确定性推导 ({tv.derivation_formula})", tv.note, None
    return "企业底座台账", tv.note, None


def _source_coords_from_ref(
    ref: SourceRef | None,
    registered_names: list[str],
    *,
    fallback_file_name: str | None = None,
) -> dict[str, str | int | None]:
    """从 SourceRef 提取标准化的原件跳转坐标字典。"""
    candidate_name = (ref.doc_name if ref else None) or fallback_file_name
    matched = match_registered_source_file(candidate_name, registered_names)
    if not matched:
        return {
            "doc_id": None,
            "source_file_name": None,
            "page": ref.page if ref else None,
            "table_index": ref.table_index if ref else None,
            "row_index": ref.row_index if ref else None,
        }
    page = ref.page if ref else None
    if page is None and ref and ref.section_or_clause:
        page = parse_page_from_locator(ref.section_or_clause)
    if page is None and matched.lower().endswith(".pdf"):
        page = 1
    return {
        "doc_id": make_doc_id(matched),
        "source_file_name": matched,
        "page": page,
        "table_index": ref.table_index if ref else None,
        "row_index": ref.row_index if ref else None,
    }


def _collect_section_graph_evidence(
    sec: SectionDefinition,
    graph: CanonicalProjectGraph,
) -> list[tuple[str, str, str, SourceRef | None, str | None]]:
    """按章节主题从 CanonicalProjectGraph 抽取对应原件 SourceRef。

    返回 `(label, detail, locator, source_ref, fallback_file_name)`。
    """
    out: list[tuple[str, str, str, SourceRef | None, str | None]] = []
    code = sec.section_code
    title = sec.title

    def add_tv(label: str, tv: TracedValue) -> None:
        if not tv.is_present:
            return
        loc, quote, ref = _traced_value_locator(tv)
        disp = tv.format_display()
        cleaned_q = _clean_quote(quote)
        has_extra_context = bool(
            cleaned_q
            and cleaned_q != disp
            and cleaned_q not in disp
            and not (disp in cleaned_q and len(cleaned_q) - len(disp) <= 6)
        )
        detail = f"{disp}（原文：{cleaned_q}）" if has_extra_context else disp
        out.append((label, detail, loc, ref, None))

    def add_refs(label: str, refs: Iterable[SourceRef], fallback_detail: str) -> None:
        for ref in refs:
            loc = format_source_ref(ref)
            cleaned_q = _clean_quote(ref.quote_snippet, max_len=80)
            detail = cleaned_q if cleaned_q else fallback_detail
            out.append((label, detail, loc, ref, None))
            break

    # 第1章 总论 / 第3.1.1 工程概况
    if code in ("1.1", "2.1.1", "3.1.1") or "基本情况" in title:
        add_tv("建设单位", graph.enterprise.company_name)
        add_tv("项目名称", graph.project_title)
        add_tv("立项备案文号", graph.approval_doc_code)
        add_tv("工程总投资", graph.total_investment_wan)
        add_tv("注册资本", graph.enterprise.registered_capital)
        add_tv("建设地点", graph.enterprise.plant_location)
        add_tv("行业与风险分类", graph.enterprise.risk_level)

    if code == "1.3.3":
        for doc in graph.source_documents[:6]:
            out.append(
                (
                    f"原始收资件 · {doc.category.value.split('_', 1)[0]}",
                    f"{doc.file_name}（{doc.extracted_summary or doc.category.value}）",
                    f"SHA-256:{doc.sha256[:12]}",
                    None,
                    doc.file_name,
                )
            )

    if code == "1.4" or "评价单元" in title:
        in_scope = [u for u in graph.evaluation_units if u.is_in_scope]
        first_ref = in_scope[0].sources[0] if (in_scope and in_scope[0].sources) else None
        out.append(
            (
                "评价单元划分依据",
                f"纳入评价范围 {len(in_scope)}/{len(graph.evaluation_units)} 个单元",
                format_source_ref(first_ref) if first_ref else "闸口②方案契约",
                first_ref,
                None,
            )
        )

    # 第2章 现有企业概况
    if code.startswith("2.") and graph.enterprise.existing_plant:
        ep = graph.enterprise.existing_plant
        add_tv("现有在册定员", ep.existing_headcount_total)
        add_refs("现有企业现状依据", ep.sources, f"现行制度 {len(ep.management_rules)} 项，三同时历史已核查")
        if graph.health_exams:
            ex = graph.health_exams[0]
            add_refs(
                "现有职业健康检查报告",
                ex.sources,
                f"{ex.medical_institution or '体检机构'} 实检 {ex.total_examined} 人，疑似职业病 {ex.suspected_occupational_disease_count} 人",
            )

    # 选址与自然气象
    if "气象" in title or "选址" in title:
        add_tv("拟建厂址", graph.enterprise.plant_location)
        add_tv("全年主导风向", graph.site_env.dominant_wind_direction)
        add_tv("年平均气温", graph.site_env.annual_avg_temp_c)
        add_tv("年平均风速", graph.site_env.annual_avg_wind_speed_m_s)
        add_tv("年平均相对湿度", graph.site_env.annual_avg_humidity_pct)
        add_refs("厂址环境原件", graph.site_env.sources, "选址与周边环境四至调查资料")

    # 岗位定员
    if "定员" in title or "班制" in title or "工作日写实" in title:
        add_tv("核定劳动定员", graph.project_headcount_total)
        for p in graph.workforce_posts[:2]:
            if p.sources:
                add_refs(f"岗位台账({p.post_name})", p.sources, f"{p.department_or_workshop}-{p.post_name} ({p.headcount_total}人)")

    # 建构筑物 / 总体布局
    if "布局" in title or "平面" in title or "建筑卫生" in title:
        for b in graph.buildings[:2]:
            if b.sources:
                add_refs(f"建构筑物({b.name})", b.sources, f"{b.functional_zone} / 火灾危险性 {b.fire_hazard_class or '—'}")

    # 产品与原辅料
    if "产品" in title or "原辅材料" in title:
        for pr in graph.products[:2]:
            if pr.sources:
                add_refs(f"产品方案({pr.name})", pr.sources, f"建成后产能 {pr.capacity_after or '按设计'} {pr.unit}")
        for mat in graph.materials[:3]:
            if mat.sources:
                add_refs(f"原辅料({mat.name})", mat.sources, f"{mat.physical_state.value} / 年耗 {mat.annual_usage.format_display('—')}")

    # 生产工艺（3.5.X）
    if ".5." in code or "工艺" in title:
        matched_line = None
        for ln in graph.process_lines:
            if ln.name in title or title.replace("工艺流程分析", "") in ln.name:
                matched_line = ln
                break
        if matched_line is None and graph.process_lines:
            matched_line = graph.process_lines[0]
        if matched_line:
            add_refs(f"工艺流程原件({matched_line.name})", matched_line.sources, matched_line.process_overview[:90])

    # 主要设备
    if "设备" in title:
        for eq in graph.equipment[:2]:
            if eq.sources:
                add_refs(f"设备台账({eq.name})", eq.sources, f"{eq.workshop_or_line or '生产区'} × {eq.quantity_total} 台/套")

    # 类比调查、检测、体检
    if "类比" in title or "检测" in title or "健康监护" in title:
        if graph.analogous_benchmark and graph.analogous_benchmark.sources:
            add_refs(
                "类比工程资料",
                graph.analogous_benchmark.sources,
                graph.analogous_benchmark.analogous_project_name.format_display("同行业同类装置"),
            )
        for ds in graph.monitoring_datasets[:2]:
            first_ref = ds.sources[0] if ds.sources else None
            loc = format_source_ref(first_ref) if first_ref else (ds.report_code or ds.title)
            out.append(
                (
                    f"类比检测数据集({ds.role.value})",
                    f"{ds.title}（实测 {len(ds.records)} 点次，机构：{ds.testing_agency or '具备资质检测机构'}）",
                    loc,
                    first_ref,
                    None,
                )
            )
        for ex in graph.health_exams[:2]:
            first_ref = ex.sources[0] if ex.sources else None
            loc = format_source_ref(first_ref) if first_ref else (ex.report_code or "职业健康检查报告")
            out.append(
                (
                    "职业健康检查实证",
                    f"{ex.exam_year_or_date or '近年度'} 实检 {ex.total_examined} 人，疑似职业病 {ex.suspected_occupational_disease_count} 人，职业禁忌证 {ex.contraindication_count} 人",
                    loc,
                    first_ref,
                    None,
                )
            )

    # 防护设施 / 应急 / PPE / 专项经费
    if "防护设施" in title:
        for pf in graph.protection_facilities[:2]:
            if pf.sources:
                add_refs(f"防护设施({pf.name})", pf.sources, pf.technical_params or pf.served_locations_or_equipment)
    if "应急" in title:
        for em in graph.emergency_configs[:2]:
            if em.sources:
                add_refs(f"应急配置({em.item_name})", em.sources, em.specification_or_medium or (em.location or "生产现场"))
    if "个体防护" in title or "防护用品" in title or "PPE" in title:
        for pp in graph.ppe_configs[:2]:
            if pp.sources:
                add_refs(f"PPE配备({pp.workshop_or_post})", pp.sources, f"{pp.item_name} ({pp.model_or_spec or '合规选型'})")
    if "经费" in title:
        add_tv("工程总投资", graph.total_investment_wan)
        add_tv("职业病防治专项经费", graph.ehs_investment_wan)

    return out


def _resolve_locked_number_source(key: str, graph: CanonicalProjectGraph) -> tuple[str, SourceRef | None]:
    """尝试把判定卡 locked_numbers 的语义键关联到具体原始文件定位符及 SourceRef。"""
    if "总投资" in key and graph.total_investment_wan.sources:
        ref = graph.total_investment_wan.sources[0]
        return format_source_ref(ref), ref
    if "风险分类" in key and graph.enterprise.risk_level.sources:
        ref = graph.enterprise.risk_level.sources[0]
        return format_source_ref(ref), ref
    if "定员" in key or "岗位" in key:
        if graph.project_headcount_total.sources:
            ref = graph.project_headcount_total.sources[0]
            return format_source_ref(ref), ref
        if graph.enterprise.existing_plant and graph.enterprise.existing_plant.existing_headcount_total.sources:
            ref = graph.enterprise.existing_plant.existing_headcount_total.sources[0]
            return format_source_ref(ref), ref
    if "检测" in key or "超标" in key:
        for ds in graph.monitoring_datasets:
            if ds.sources:
                return format_source_ref(ds.sources[0]), ds.sources[0]
            if ds.report_code:
                return f"检测报告 {ds.report_code}", None
    if "原辅材料" in key:
        for m in graph.materials:
            if m.sources:
                return format_source_ref(m.sources[0]), m.sources[0]
    if "设备" in key:
        for e in graph.equipment:
            if e.sources:
                return format_source_ref(e.sources[0]), e.sources[0]
    if "建构筑物" in key:
        for b in graph.buildings:
            if b.sources:
                return format_source_ref(b.sources[0]), b.sources[0]
    if "卫生特征" in key:
        return "GBZ 1—2010 §7.1 确定性推导", None
    if "危害因素" in key or "评价因素" in key or "化学" in key or "粉尘" in key or "物理" in key:
        return "GBZ 2.1/2.2 危害识别引擎", None
    return "确定性判定卡锁定值", None


def _resolve_locked_number_locator(key: str, graph: CanonicalProjectGraph) -> str:
    """兼容旧调用签名：返回定位符文本。"""
    loc, _ = _resolve_locked_number_source(key, graph)
    return loc


def extract_section_provenance(
    section: SectionDefinition | DraftedSection,
    paragraphs: list[str] | None,
    card: EngineeringVerdictCard | None,
    graph: CanonicalProjectGraph,
    *,
    mounted_tables: list[ReportTableData] | None = None,
    kb: StandardsRepository | None = None,
) -> list[ProvenanceBadge]:
    """为指定章节提取双色溯源依据徽标清单（墨蓝硬依据 + 琥珀设计建议）。"""
    sec_def = (
        section
        if isinstance(section, SectionDefinition)
        else SectionDefinition(
            section_code=section.section_code,
            title=section.title,
            level=section.level,
            authoring_mode=section.authoring_mode,
            render_flowchart=section.render_flowchart,
        )
    )
    paras = paragraphs if paragraphs is not None else (
        section.paragraphs if isinstance(section, DraftedSection) else []
    )
    tables = mounted_tables if mounted_tables is not None else (
        section.mounted_tables if isinstance(section, DraftedSection) else []
    )
    code_key = sec_def.section_code.replace(".", "_")
    registered_names = [d.file_name for d in graph.source_documents if d.file_name]

    owned_kb: StandardsRepository | None = None
    active_kb = kb
    if active_kb is None:
        try:
            owned_kb = StandardsRepository()
            active_kb = owned_kb
        except Exception:
            active_kb = None

    badges: list[ProvenanceBadge] = []
    seen_keys: set[tuple[str, str, str]] = set()

    def push(
        basis_type: str,
        label: str,
        detail: str,
        locator: str | None,
        *,
        quote_excerpt: str | None = None,
        standard_code: str | None = None,
        standard_state: str | None = None,
        doc_id: str | None = None,
        source_file_name: str | None = None,
        page: int | None = None,
        table_index: int | None = None,
        row_index: int | None = None,
    ) -> None:
        norm_key = (basis_type, label.strip(), (locator or detail[:40]).strip())
        if norm_key in seen_keys:
            return
        seen_keys.add(norm_key)
        prefix = "B" if basis_type == "standard_or_source" else "A"
        badges.append(
            ProvenanceBadge(
                badge_id=f"{prefix}_{code_key}_{len(badges) + 1:02d}",
                basis_type=basis_type,
                label=label.strip(),
                detail=detail.strip(),
                source_locator=locator.strip() if locator else None,
                quote_excerpt=quote_excerpt,
                standard_code=standard_code,
                standard_state=standard_state,
                doc_id=doc_id,
                source_file_name=source_file_name,
                page=page,
                table_index=table_index,
                row_index=row_index,
            )
        )

    try:
        # ==================== 1. 墨蓝硬依据 (standard_or_source) ====================
        if card:
            for k, v in card.locked_numbers.items():
                loc, ref = _resolve_locked_number_source(k, graph)
                coords = _source_coords_from_ref(ref, registered_names)
                push(
                    "standard_or_source",
                    f"锁定指标 · {k}",
                    f"{k} = {v}",
                    loc,
                    quote_excerpt=_clean_quote(f"{k} = {v}", max_len=180) or None,
                    **coords,
                )

            for std in card.standard_citations:
                m_code = _STD_CODE_RE.search(std)
                std_code = m_code.group(1) if m_code else None
                short_lbl = std_code or "现行法规/标准"
                if std_code:
                    std_state, std_loc = verify_standard_badge_state(std_code, active_kb)
                else:
                    std_state, std_loc = "现行", "法律法规依据"
                push(
                    "standard_or_source",
                    short_lbl,
                    std,
                    std_loc,
                    standard_code=std_code,
                    standard_state=std_state,
                )

            for ref in card.sources[:4]:
                cleaned_q = _clean_quote(ref.quote_snippet, max_len=80)
                full_q = _clean_quote(ref.quote_snippet, max_len=180)
                coords = _source_coords_from_ref(ref, registered_names)
                push(
                    "standard_or_source",
                    f"原件取证 · {_humanize_doc_name(ref.doc_name)}",
                    cleaned_q or f"源自 {_humanize_doc_name(ref.doc_name)}",
                    format_source_ref(ref),
                    quote_excerpt=full_q or None,
                    **coords,
                )

        # 章节关联的企业底座原件 SourceRef
        for lbl, detail, loc, ref, fallback_fn in _collect_section_graph_evidence(sec_def, graph):
            coords = _source_coords_from_ref(ref, registered_names, fallback_file_name=fallback_fn)
            push(
                "standard_or_source",
                lbl,
                detail,
                loc,
                quote_excerpt=_clean_quote(detail, max_len=180) or None,
                **coords,
            )

        # 从正文补充扫描现行标准号（避免遗漏 deterministic_prose 节）
        full_prose = "\n".join(paras)
        extra_std_count = 0
        existing_std_blob = " ".join(b.detail for b in badges if b.basis_type == "standard_or_source")
        for m in _STD_CODE_RE.finditer(full_prose):
            std_tok = m.group(1)
            if std_tok not in existing_std_blob:
                std_state, std_loc = verify_standard_badge_state(std_tok, active_kb)
                push(
                    "standard_or_source",
                    std_tok,
                    f"正文引用技术标准 {std_tok}",
                    f"正文引用 · {std_loc}",
                    standard_code=std_tok,
                    standard_state=std_state,
                )
                existing_std_blob += " " + std_tok
                extra_std_count += 1
                if extra_std_count >= 5:
                    break

        # ==================== 2. 琥珀设计建议 (design_advice) ====================
        if card:
            if card.conclusion == VerdictConclusion.INSUFFICIENT_DATA:
                push(
                    "design_advice",
                    "待设计专篇核实结论",
                    f"本节判定为『{card.conclusion.value}』，施工图级参数尚未最终定型，须转入下阶段设计专篇核实。",
                    f"章节 {sec_def.section_code} · 判定卡",
                )
            for rec in card.required_recommendations:
                if rec.strip():
                    push(
                        "design_advice",
                        "待专篇落实工程建议",
                        rec.strip(),
                        f"章节 {sec_def.section_code} · 设计建议",
                    )

        # 扫描正文 + 挂载表格注脚/单元格中的工程建议参数与参考值
        scan_blobs: list[tuple[str, str]] = []
        if full_prose.strip():
            scan_blobs.append((full_prose, f"正文 {sec_def.section_code} · 设计建议"))
        for tb in tables:
            tb_texts: list[str] = []
            if tb.footnote:
                tb_texts.append(tb.footnote)
            for row in tb.rows[:25]:
                row_joined = " ".join(row)
                if any(
                    kw in row_joined
                    for kw in ("气候统计参考值", "0.5 m/s", "0.5~1.0", "换气次数", "专篇", "施工图", "≤50℃", "降噪")
                ):
                    tb_texts.append(row_joined)
            if tb_texts:
                scan_blobs.append(("\n".join(tb_texts), f"{tb.table_number} · 表格参考/建议"))

        seen_advice_concepts: set[str] = set()
        _WIND_SPEED_LABELS = {"局部排风罩控制风速建议值", "排风控制风速参考阈值"}
        for blob, loc_tag in scan_blobs:
            for pat, lbl, hint in _DESIGN_ADVICE_RULES:
                concept = "control_wind_speed" if lbl in _WIND_SPEED_LABELS else lbl
                if concept in seen_advice_concepts:
                    continue
                m = pat.search(blob)
                if m:
                    seen_advice_concepts.add(concept)
                    snippet = _sentence_around(blob, m.start(), m.end())
                    push(
                        "design_advice",
                        lbl,
                        f"「{snippet}」—— {hint}",
                        loc_tag,
                    )

        return badges
    finally:
        if owned_kb is not None:
            owned_kb.close()
