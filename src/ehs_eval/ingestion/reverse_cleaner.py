"""预评价真稿『去结论逆向清洗管线』(PreEvalReverseCleaner)。

设计目标：
针对仅有历史备案成品报告、需模拟真实企业上游收资输入的跨行业评估与盲测场景：
1. 将成品报告严格一分为二：
   - `simulated_input: CanonicalProjectGraph`：仅保留企业客观设计参数与类比原始实测记录（严格剥离『相似性结论』、『CCP判定』、『符合性评价列』与『评价结论/整改建议』，杜绝答案泄露！）。
   - `ground_truth: ReverseGroundTruth`：将原报告人工划分的评价单元、识别的危害因素集合、CCP 清单及章节字数统计单独保存为盲测金标，供后续生成后客观评分。
"""
from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from pydantic import BaseModel, Field

from ehs_eval.domain import (
    AnalogousBenchmark,
    AssetChangeKind,
    AuxiliaryFacility,
    BuildingFacility,
    CanonicalProjectGraph,
    CollectionCategory,
    DatasetRole,
    EmergencyConfig,
    EnterpriseProfile,
    EquipmentAsset,
    EvaluationUnit,
    ExistingPlantState,
    ExtractorKind,
    HealthExamSummary,
    ManagementSystemItem,
    MaterialItem,
    MonitoringDataset,
    MonitoringRecord,
    PhysicalState,
    PPEConfig,
    ProcessLine,
    ProductItem,
    ProjectNature,
    ProtectionFacility,
    PublicUtilityItem,
    SiteEnvironment,
    SourceRef,
    TracedValue,
    WorkforcePost,
    WorkShift,
)
from ehs_eval.ingestion.docx_primitives import ResolvedTable, parse_docx_structure
from ehs_eval.ingestion.pdf_primitives import build_doc_manifest
from ehs_eval.ingestion.raw_pack_ingestor import (
    _clean_plant_location,
    _infer_shifts_per_day,
    bind_graph_topology_and_scope,
    enrich_equipment_conditions_from_process,
    extract_process_lines_from_docx_sections,
    extract_public_utilities_universal,
    extract_site_four_sides_and_spatial_layout,
)
from ehs_eval.knowledge import StandardsRepository

# 严禁进入模拟原始输入的评价结论性词汇（用于逆向提取过滤与防泄露断言）
FORBIDDEN_EVAL_COLUMNS = ("评价", "符合性", "有效性", "相似性", "CCP判定", "检查结果", "判定结果")


class ReverseGroundTruth(BaseModel):
    """从备案真稿中剥离出的人工专家金标（仅用于盲测验收，严禁喂入生成提示词！）。"""

    source_report_file: str
    human_units: list[str] = Field(default_factory=list)
    human_identified_hazards: list[str] = Field(default_factory=list)
    human_ccp_items: list[dict[str, str]] = Field(default_factory=list)
    human_compliance_verdicts: list[dict[str, str]] = Field(default_factory=list)
    total_paragraphs: int = 0
    total_tables: int = 0


def _num(s: str | None) -> float | None:
    if not s:
        return None
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s.replace(",", ""))
    return float(m.group(0)) if m else None


def _norm_key(s: str | None) -> str:
    if not s:
        return ""
    return re.sub(r"[\s()（）\[\]【】·,，。.;；:：/\\\-—_]+", "", s).lower()


def _infer_physical_state(name: str, comp: str = "", pack: str = "", raw_state: str = "") -> PhysicalState:
    """结合表内『形态』列及物料名称/组分/包装特征推断物理状态，消除全填 UNKNOWN。"""
    if raw_state:
        if "气" in raw_state:
            return PhysicalState.GAS
        if "液" in raw_state or "水" in raw_state or "油" in raw_state:
            return PhysicalState.LIQUID
        if "膏" in raw_state or "浆" in raw_state:
            return PhysicalState.PASTE_SLURRY
        if "粉" in raw_state or "粒" in raw_state or "颗" in raw_state:
            return PhysicalState.SOLID_POWDER
        if "固" in raw_state or "片" in raw_state or "块" in raw_state:
            # 若原表仅写『固态』且名称/组分明确为粒子/粉体，细分为 SOLID_POWDER
            if any(k in f"{name} {comp}" for k in ("粒", "粉", "硬脂酸钙", "碳酸钙")):
                return PhysicalState.SOLID_POWDER
            return PhysicalState.SOLID_BULK

    blob = f"{name} {comp} {pack}"
    if any(k in blob for k in ("气态", "气体", "氮气", "压缩空气")):
        return PhysicalState.GAS
    if any(k in name for k in ("色浆", "浆料", "膏")):
        return PhysicalState.PASTE_SLURRY
    # 纯 4,4'-MDI / 2,4'-MDI（二苯基甲烷二异氰酸酯）常温为白色至淡黄色固体，先于铁桶容器判定
    if any(k in blob for k in ("异氰酸酯", "二苯基甲烷二异氰酸酯", "MDI")):
        return PhysicalState.SOLID_BULK
    if any(k in blob for k in ("抗氧剂", "抗氧化剂", "荧光", "硬脂酸钙", "碳酸钙", "滑石粉", "钛白粉", "纸袋", "袋装", "粉", "粒")):
        if "树脂" in name and "袋" not in pack and "粉" not in blob:
            return PhysicalState.SOLID_BULK
        return PhysicalState.SOLID_POWDER
    if any(k in blob for k in ("多元醇", "聚丙二醇", "吡咯烷酮", "NMP", "清洗剂", "硅烷", "偶联剂", "催化剂", "二乙基醚", "溶剂", "溶液", "铁桶", "塑料桶", "200L")):
        return PhysicalState.LIQUID
    if any(k in blob for k in ("树脂", "牛皮纸桶", "固态", "块", "片")):
        return PhysicalState.SOLID_BULK
    return PhysicalState.UNKNOWN


def _detect_vmerge_col_flags(docx_path: Path, table_index: int, col_idx: int) -> list[str | None]:
    """读取原 Word XML 中指定表格某列的 w:vMerge 标记，用于识别纵向合并的定员单元格。"""
    try:
        doc = Document(str(docx_path))
        if table_index < 0 or table_index >= len(doc.tables):
            return []
        tb = doc.tables[table_index]
        flags: list[str | None] = []
        ns_vm = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}vMerge"
        ns_val = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val"
        for row in tb.rows[1:]:
            if col_idx >= len(row.cells):
                flags.append(None)
                continue
            tcPr = row.cells[col_idx]._tc.tcPr
            vm = tcPr.find(ns_vm) if tcPr is not None else None
            if vm is None:
                flags.append(None)
            else:
                flags.append(vm.get(ns_val, "continue"))
        return flags
    except Exception:
        return []


_PROD_CAPACITY_UNIT_PAT = (
    r"(?:万吨|吨|万t/a|t/a|kg/a|GWh|GWH|MWh|亿Ah|万Ah|Ah|"
    r"亿㎡|万㎡|㎡|亿m2|万m2|m2|万套/a|套/a|万套|套|"
    r"万台/a|台/a|万台|台|万件/a|件/a|万件|件|万只/a|只/a|万只|只|万组|组)"
)


def _normalize_prod_unit(unit_raw: str) -> str:
    u = unit_raw.strip()
    if "万吨" in u or u.lower() == "万t/a":
        return "万t/a"
    if "吨" in u or u.lower() == "t/a":
        return "t/a"
    if u.upper() == "GWH":
        return "GWh/a"
    if u.upper() == "MWH":
        return "MWh/a"
    if not u.endswith("/a") and any(u.endswith(k) for k in ("套", "台", "件", "只", "组", "㎡", "m2", "Ah")):
        return f"{u}/a"
    return u


def _extract_products_from_text(
    paras: list[str], nature: ProjectNature, mk_src
) -> tuple[list[ProductItem], str | None]:
    """从报告正文通用提取本项目产品方案及（改扩建项目）现有企业各产品产能（支持质量、电量、面积与台套多行业单位）。"""
    products: list[ProductItem] = []
    seen: set[str] = set()
    existing_summary: str | None = None

    def _add_prod(
        name: str,
        cap_val: float,
        unit_raw: str,
        *,
        is_existing_only: bool,
        snip: str,
    ) -> None:
        clean_nm = re.sub(r"^(?:年产|年生产|新增|扩建|项目)", "", name).strip("：:，,。；;()（）“”\"\"等 ")
        clean_nm = re.sub(r"能力$", "", clean_nm).strip()
        if not clean_nm or len(clean_nm) > 30:
            return
        if not re.search(r"[\u4e00-\u9fa5A-Za-z]", clean_nm) or clean_nm.isdigit():
            return
        if any(bad in clean_nm for bad in ("投资", "建筑面积", "占地", "工作", "员工", "设备")):
            return
        if clean_nm in seen:
            return
        seen.add(clean_nm)
        unit = _normalize_prod_unit(unit_raw)
        if is_existing_only:
            c_before, c_delta, c_after = cap_val, 0.0, cap_val
        elif nature == ProjectNature.NEW:
            c_before, c_delta, c_after = 0.0, cap_val, cap_val
        else:
            c_before, c_delta, c_after = None, cap_val, cap_val
        products.append(
            ProductItem(
                name=clean_nm,
                capacity_before=c_before,
                capacity_delta=c_delta,
                capacity_after=c_after,
                unit=unit,
                sources=[mk_src(snip=snip)],
            )
        )

    pat_num_first = re.compile(
        rf"(?:年产|年生产|形成年生产|形成年产)\s*(\d+(?:\.\d+)?)\s*({_PROD_CAPACITY_UNIT_PAT})\s*([\u4e00-\u9fa5A-Za-z0-9\-、（）()]{{2,26}}?)(?=[，,。；;\n]|能力|$)"
    )
    pat_name_first = re.compile(
        rf"(?:年产|年生产)\s*([\u4e00-\u9fa5A-Za-z0-9\-]{{2,22}}?)\s*(\d+(?:\.\d+)?)\s*({_PROD_CAPACITY_UNIT_PAT})"
    )

    # 1. 本项目生产规模 / 产品方案 / 建设规模
    for p in paras[:160]:
        if "类比" in p or "现有企业" in p:
            continue
        if any(k in p for k in ("生产规模", "产品方案", "建设规模")):
            for m in pat_num_first.finditer(p):
                _add_prod(m.group(3), float(m.group(1)), m.group(2), is_existing_only=False, snip=p[:160])
            for m in pat_name_first.finditer(p):
                _add_prod(m.group(1), float(m.group(2)), m.group(3), is_existing_only=False, snip=p[:160])
            if products:
                break

    # 2. 改扩建项目现有企业产品产能
    if nature.requires_existing_plant:
        for p in paras:
            m_ex = re.search(r"(?:现有企业|目前实际产品生产能力为?|本公司[^。；\n]*?)\s*年产([^。；\n]+)", p)
            if m_ex:
                clause = m_ex.group(1)
                existing_summary = f"现有企业年产{clause}".strip("，, ")
                for m_item in re.finditer(
                    rf"([\u4e00-\u9fa5A-Za-z][\u4e00-\u9fa5A-Za-z0-9\-]{{1,18}}?)(?<!\d)\s*(\d+(?:\.\d+)?)\s*({_PROD_CAPACITY_UNIT_PAT})",
                    clause,
                ):
                    _add_prod(
                        m_item.group(1),
                        float(m_item.group(2)),
                        m_item.group(3),
                        is_existing_only=True,
                        snip=m_ex.group(0)[:160],
                    )
                break

    return products, existing_summary


def _extract_declared_workforce_and_shifts(
    paras: list[str], mk_src
) -> tuple[TracedValue[int], list[WorkShift]]:
    """从正文基本情况 / 生产制度段落提取项目核定定员与工作班制（严格排除类比企业段落）。"""
    declared_hc: TracedValue[int] = TracedValue.pending(unit="人")
    shifts: list[WorkShift] = []

    for p in paras:
        if "类比" in p:
            continue
        if not declared_hc.is_present:
            # 优先匹配『本次新增/计划新增/初步确定劳动定员』，避免误抓前句『现有员工人数210人』
            m_hc = re.search(
                r"(?:拟新增定员|新增定员|新增员工人数|计划新增|初步确定劳动定员|劳动定员|核定定员|拟建项目建成投产后员工|建成投产后员工|项目定员)[：:约为新增共\s]*(\d{1,5})\s*(?:人|名)",
                p,
            )
            if not m_hc:
                m_hc = re.search(r"(?<!现有)(?:员工人数)[：:约为新增共\s]*(\d{1,5})\s*(?:人|名)", p)
            if m_hc:
                val = int(m_hc.group(1))
                if val > 0:
                    declared_hc = TracedValue.verified(val, mk_src(snip=p[:180]), unit="人")
        if not shifts and any(k in p for k in ("工作制度", "劳动定员", "生产班制", "每班", "工作制", "实行")):
            m_sh = re.search(
                r"(两班\s*\d+(?:\.\d+)?\s*小时(?:工作)?制|常白班|四班三倒|四班两倒|三班两倒|三班倒|两班倒|三班制|两班制|单班制|一班制|白班制?)",
                p,
            )
            if m_sh:
                sh_name = re.sub(r"\s+", "", m_sh.group(1))
                m_hrs = re.search(r"(?:每班|两班|三班|单班)(?:工作)?\s*(\d+(?:\.\d+)?)\s*(?:小时|h)", p, re.I)
                hrs = float(m_hrs.group(1)) if m_hrs else 8.0
                m_days = re.search(r"年(?:工作(?:时间|日)?|生产天数)[为约：\s]*(\d{2,3})\s*天", p)
                ann_days = int(m_days.group(1)) if m_days else 300
                spd = _infer_shifts_per_day(sh_name)
                shifts.append(
                    WorkShift(
                        shift_id="SH_1",
                        name=sh_name,
                        hours_per_shift=hrs if 0 < hrs <= 24 else 8.0,
                        shifts_per_day=spd,
                        days_per_week=5.0,
                        hours_per_week=min(168.0, hrs * 5.0),
                        annual_work_days=ann_days,
                        sources=[mk_src(snip=p[:180])],
                    )
                )
        if declared_hc.is_present and shifts:
            break

    return declared_hc, shifts


def _extract_construction_mode_from_paras(paras: list[str], nature: ProjectNature) -> str | None:
    """通用识别『租赁已建工业厂房』或『依托现有厂房改造扩建』建设属性，防止正文误编造新建土建车间。"""
    for p in paras[:220]:
        if "类比" in p:
            continue
        if "租赁" in p and ("厂房" in p or "建筑面积" in p):
            return "租赁现有已建工业厂房实施设备安装，不涉及新建土建厂房"
    for p in paras:
        if "类比" in p:
            continue
        if "租赁" in p and "不涉及新建厂房" in p:
            return "租赁现有已建工业厂房实施设备安装，不涉及新建土建厂房"
        if nature.requires_existing_plant and any(k in p for k in ("利用原有厂房", "利用现有厂房", "依托现有厂房")):
            return "依托现有已建工业厂房实施生产线扩建/改造，不涉及新建土建厂房"
    return None


def _extract_protection_and_margins_from_docx(
    paras: list[str],
    tables: list[ResolvedTable],
    nature: ProjectNature,
    mk_src,
) -> tuple[list[ProtectionFacility], list[str], str | None]:
    """从工程分析/防护措施分析段落与通风设施表提取真实废气治理路线、车间实配风机及依托设施风量余量核算。"""
    prot_facs: list[ProtectionFacility] = []
    relied_margins: list[str] = []
    vent_fan_summary: str | None = None
    seen_pf_keys: set[str] = set()

    def _strip_verdict_tail(text: str) -> str:
        s = re.sub(r"\s+", " ", text or "").strip()
        s = re.sub(r"[，,。；;]?[^，,。；;]*(?:符合《|满足GBZ|符合GBZ|评价认为|超标的可能性)[^。；\n]*", "", s)
        return s.strip(" ；;，,。")

    # 1. 解析车间/仓库通风风机设置表（如『区域 | 功率(KW) | 风量(m3/h) | 数量』）
    for tb in tables:
        hdr_join = " | ".join(tb.headers)
        cap = tb.caption or ""
        if "类比" in cap or "类比" in (tb.section_heading or ""):
            continue
        if "风量" in hdr_join and "数量" in hdr_join and ("功率" in hdr_join or "区域" in hdr_join):
            by_zone: dict[str, list[str]] = {}
            for r in tb.data_rows:
                rc = [c.strip() for c in r if c and c.strip()]
                if len(rc) >= 4:
                    z_main = rc[0]
                    z_sub = rc[1] if len(rc) >= 5 and rc[1] != rc[0] else ""
                    flow_s, cnt_s = rc[-2], rc[-1]
                    tag_z = f"{z_sub} {flow_s}m³/h×{cnt_s}台".strip()
                    lst_z = by_zone.setdefault(z_main, [])
                    if tag_z not in lst_z:
                        lst_z.append(tag_z)
            fan_bits: list[str] = []
            for z_nm, specs_z in by_zone.items():
                spec_join = "、".join(specs_z[:6])
                fan_bits.append(f"{z_nm}机械排风机（{spec_join}）")
                prot_facs.append(
                    ProtectionFacility(
                        facility_id=f"SIM_PF_{len(prot_facs)+1:02d}",
                        unit_id="U01_MAIN" if "车间" in z_nm else "U02_AUX",
                        category="全面机械通风",
                        name=f"{z_nm}机械排风系统",
                        served_locations_or_equipment=z_nm,
                        technical_params=spec_join,
                        change_kind=(
                            AssetChangeKind.RELIED_EXISTING
                            if nature.requires_existing_plant
                            else AssetChangeKind.NEWLY_BUILT
                        ),
                        sources=[mk_src(tb, 0, f"{z_nm}: {spec_join}")],
                    )
                )
            if fan_bits:
                vent_fan_summary = "；".join(fan_bits)

    # 2. 解析正文中的真实废气捕集净化路线（含排气筒编号/高度、设计风量）及依托现有环保设施风量余量核算
    margin_re = re.compile(
        r"([^。；\n]*?设计处理风量为?\s*(\d+(?:\.\d+)?)\s*(?:m3/h|m³/h)[^。]*?已(?:使用|用)约?\s*(\d+(?:\.\d+)?)\s*(?:m3/h|m³/h)[^。]*?(?:本项目[^，。]*?(?:约需|需约?)\s*(\d+(?:\.\d+)?)\s*(?:m3/h|m³/h))[^。]*)"
    )
    for p in paras:
        if "类比" in p:
            continue
        for m_mg in margin_re.finditer(p):
            mg_clean = _strip_verdict_tail(m_mg.group(1)).replace("m3/h", "m³/h")
            if mg_clean and all(mg_clean[:24] not in ex for ex in relied_margins):
                relied_margins.append(mg_clean)

        if any(k in p for k in ("排气筒", "DA0")) and any(
            k in p for k in ("活性炭", "布袋除尘", "袋式除尘", "冷凝", "水洗", "碱洗", "RTO", "集气罩")
        ):
            clean_p = _strip_verdict_tail(p).replace("m3/h", "m³/h")
            if len(clean_p) < 12:
                continue
            # 以排气筒编号或处理工艺核心词去重（同一路线在报告第1章与第8/11章常重复出现）
            da_m = re.search(r"(DA\d+|\d+#排气筒|\d+米\d*#?排气筒)", clean_p)
            dedup_k = da_m.group(1) if da_m else _norm_key(clean_p[:36])
            if dedup_k in seen_pf_keys:
                continue
            seen_pf_keys.add(dedup_k)

            is_relied_pf = any(k in clean_p for k in ("依托现有", "利用已建", "依托已建")) and "新增DA" not in clean_p
            chg_pf = (
                AssetChangeKind.RELIED_EXISTING
                if is_relied_pf
                else (AssetChangeKind.NEWLY_BUILT if ("新增" in clean_p or nature == ProjectNature.NEW) else AssetChangeKind.RELIED_EXISTING)
            )
            cat_pf = "防尘除尘" if ("除尘" in clean_p and "活性炭" not in clean_p) else "防毒与废气净化"

            # 提炼设施短名称与服务工段
            if "布袋除尘" in clean_p:
                nm_pf = f"集气罩+布袋除尘装置（{da_m.group(1) if da_m else '达标排放'}）"
                srv_pf = "粉料投料工段"
            elif "一级冷凝" in clean_p and "二级活性炭" in clean_p:
                nm_pf = f"管道/集气罩收集+新增一级冷凝+二级活性炭装置（{da_m.group(1) if da_m else '达标排放'}）"
                srv_pf = "工艺反应、设备清洗及过滤/包装工段"
            elif "分包装" in clean_p and "二级活性炭" in clean_p:
                nm_pf = f"集气罩+依托现有二级活性炭吸附装置（{da_m.group(1) if da_m else '达标排放'}）"
                srv_pf = "洁净房分包装工段"
            elif "二级活性炭" in clean_p:
                flow_m = re.search(r"(\d+(?:\.\d+)?\s*m³/h)", clean_p)
                f_tag = f"，风量{flow_m.group(1)}" if flow_m else ""
                nm_pf = f"局部集气罩+二级活性炭吸附装置（{da_m.group(1) if da_m else '高空排放'}{f_tag}）"
                srv_pf = "原料试验及熔融挤出工段" if "挤出" in clean_p else "有机废气产生工段"
            else:
                nm_pf = clean_p[:56]
                srv_pf = "主体生产车间"

            prot_facs.append(
                ProtectionFacility(
                    facility_id=f"SIM_PF_{len(prot_facs)+1:02d}",
                    unit_id="U01_MAIN",
                    category=cat_pf,
                    name=nm_pf,
                    served_locations_or_equipment=srv_pf,
                    technical_params=clean_p[:220],
                    change_kind=chg_pf,
                    sources=[mk_src(snip=clean_p[:180])],
                )
            )

    return prot_facs, relied_margins, vent_fan_summary


def _extract_existing_management_rules(
    paras: list[str], tables: list[ResolvedTable], mk_src
) -> tuple[str | None, TracedValue[int], list[ManagementSystemItem]]:
    """提取改扩建依托现有企业的职业卫生管理机构、专职人数及现行管理制度清单（剥离评价结论）。"""
    org_name: str | None = None
    staff_cnt: TracedValue[int] = TracedValue.pending(unit="人")
    rules: list[ManagementSystemItem] = []
    seen_titles: set[str] = set()

    def _rule_topic_key(title: str) -> str:
        s = _norm_key(title)
        if "防治计划" in s and "实施方案" in s:
            return "topic_plan"
        if ("危害因素检测" in s or "检测及评价" in s or "检测管理" in s):
            return "topic_monitoring"
        if ("教育" in s and "培训" in s) or "培训制度" in s:
            return "topic_training"
        return s

    def _add_rule(cat: str, title: str, exec_sum: str | None, src: SourceRef) -> None:
        t_clean = re.sub(r"\s+", "", title).strip("《》\"\"「」 、，。；;")
        if len(t_clean) < 4 or t_clean in ("制度", "理制度", "管理制度"):
            return
        nk = _rule_topic_key(t_clean)
        if not nk or nk in seen_titles:
            return
        seen_titles.add(nk)
        rules.append(
            ManagementSystemItem(
                category=cat[:40],
                document_title=t_clean[:80],
                is_established=True,
                execution_summary=exec_sum[:120] if exec_sum else None,
                sources=[src],
            )
        )

    # 1. 从管理机构/制度正文段落提取（如 9.3.1 / 9.3.2）
    for p in paras:
        if not org_name and "职业卫生防治领导小组" in p:
            org_name = "职业卫生防治领导小组"
        elif not org_name and "职业卫生管理机构" in p and "现有企业设置了" in p:
            org_name = "职业卫生管理机构"
        if not staff_cnt.is_present:
            m_st = re.search(r"有\s*(\d+)\s*名专职(?:职业卫生)?管理人员", p)
            if m_st:
                staff_cnt = TracedValue.verified(int(m_st.group(1)), mk_src(snip=p[:160]), unit="人")

        m_list = re.search(r"职业(?:安全)?卫生管理制度[，,]包括([^。]+?)等", p)
        if m_list:
            for item in re.split(r"[、,，;；]", m_list.group(1)):
                nm = item.strip()
                if len(nm) >= 4:
                    _add_rule("现有职业卫生管理制度", nm, "现有企业已建立并执行", mk_src(snip=p[:180]))

    # 2. 从职业卫生管理检查表提取现有企业已建立的具体制度/档案/预案客观事实（坚决剥离『评价/符合』列）
    for tb in tables:
        cap = tb.caption or ""
        if "职业卫生管理检查" in cap or ("职业卫生管理" in (tb.section_heading or "") and "检查结果" in " ".join(tb.headers)):
            for ri, row in enumerate(tb.data_rows):
                if len(row) < 4:
                    continue
                req_txt = row[1].strip()
                fact_txt = row[3].strip()
                if not fact_txt:
                    continue
                sref = mk_src(tb, ri, fact_txt)
                # 提取书名号《...》内的具体制度/预案名称（同一检查项含多份配套预案时合并为一项，保持 13 项规范制度口径）
                book_titles = re.findall(r"《([^》]{3,36})》", fact_txt)
                if book_titles:
                    combined_title = "、".join(dict.fromkeys(book_titles))
                    if "应急" in req_txt:
                        clean_cat = "应急救援预案与演练"
                    elif "检测" in req_txt or "监测" in req_txt:
                        clean_cat = "危害因素监测及评价"
                    else:
                        clean_cat = re.split(r"[，,。；;]", req_txt)[0][:24] or "职业卫生管理制度"
                    _add_rule(clean_cat, combined_title, fact_txt, sref)
                else:
                    # 归纳该行客观制度/规程/档案/告知/培训项（培训优先于『管理人员』）
                    if "培训" in fact_txt:
                        _add_rule("职业卫生培训", "职业卫生上岗前与在岗期间培训制度", fact_txt, sref)
                    elif "管理机构" in fact_txt or "专职的职业卫生管理人员" in fact_txt:
                        _add_rule("管理机构与人员职责", "职业卫生管理机构及专职管理人员职责制度", fact_txt, sref)
                    elif "操作规程" in fact_txt:
                        _add_rule("岗位操作规程", "职业卫生岗位操作规程", fact_txt, sref)
                    elif "档案" in fact_txt:
                        _add_rule("职业卫生档案管理", "职业卫生档案与劳动者健康监护档案管理制度", fact_txt, sref)
                    elif "警示标识" in fact_txt or "公告栏" in fact_txt:
                        _add_rule("危害告知与警示", "职业病危害警示标识与公告栏管理制度", fact_txt, sref)
                    elif "劳动合同" in fact_txt:
                        _add_rule("合同危害告知", "劳动合同职业病危害告知制度", fact_txt, sref)

    return org_name, staff_cnt, rules


class PreEvalReverseCleaner:
    """从已完成备案的预评价报告逆向提取纯净模拟输入包 + 独立盲测金标。"""

    def __init__(self, kb: StandardsRepository) -> None:
        self.kb = kb

    def clean_report(
        self, docx_path: Path, project_id: str
    ) -> tuple[CanonicalProjectGraph, ReverseGroundTruth]:
        paras, tables, sections = parse_docx_structure(docx_path)
        doc_name = docx_path.name
        manifest = build_doc_manifest(
            docx_path,
            doc_id="SIM_CORPUS_SOURCE",
            category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
            summary="由备案真稿经去结论逆向清洗生成的模拟企业收资输入",
        )

        def mk_src(tb: ResolvedTable | None = None, r_idx: int | None = None, snip: str = "") -> SourceRef:
            return SourceRef(
                doc_id="SIM_CORPUS_SOURCE",
                doc_name=doc_name,
                category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                section_or_clause=(tb.section_heading[:35] if tb and tb.section_heading else None),
                table_index=(tb.table_index if tb else None),
                row_index=r_idx,
                quote_snippet=snip[:180] or None,
                extractor=ExtractorKind.DOC_PARSER,
            )

        # 1. 从基本情况键值行、封面与前导段落通用提取建设单位、项目名、性质、投资额、备案号（严格排除评价技术服务机构名！）
        head_blob = "\n".join(paras[:80])
        full_blob = "\n".join(paras)

        agency_names: set[str] = set()
        for p in paras[:40]:
            m_ag = re.search(r"(?:评价机构名称|报告编制单位(?:名称)?|技术服务机构)[：:]\s*([^\s，。；\n]+)", p)
            if m_ag:
                agency_names.add(m_ag.group(1).strip())

        def _is_agency_name(nm: str) -> bool:
            if any(nm == ag or ag in nm or nm in ag for ag in agency_names if ag):
                return True
            return any(k in nm for k in ("检测", "技术服务", "环境安全科技", "安全评价", "卫生院", "疾控", "咨询"))

        company = ""
        proj_title = ""
        explicit_nature_str = ""

        # 1a) 优先读取 1.1 / 8.1.1 基本情况中的标准键值段落
        for p in paras[:120]:
            if not company:
                m_cu = re.match(r"^(?:建设单位|用人单位|项目单位|委托单位)[：:]\s*(.+)$", p)
                if m_cu and not _is_agency_name(m_cu.group(1).strip()):
                    company = m_cu.group(1).strip()
            if not proj_title:
                m_pt = re.match(r"^(?:项目名称|建设项目名称)[：:]\s*(.+)$", p)
                if m_pt:
                    proj_title = m_pt.group(1).strip()
            if not explicit_nature_str:
                m_nt = re.match(r"^(?:项目性质|建设性质)[：:]\s*(.+)$", p)
                if m_nt:
                    explicit_nature_str = m_nt.group(1).strip()

        # 1b) 若基本情况未单列建设单位或项目名称，再从封面标题智能拆分（支持『XX有限公司XX项目职业病危害预评价报告书』合段标题）
        for p in paras[:18]:
            p_clean = re.sub(r"职业病危害预评价报告书?$", "", p).strip()
            if not company and p_clean.endswith(("有限公司", "股份有限公司")) and not _is_agency_name(p_clean):
                company = p_clean
            elif not company and ("有限公司" in p_clean) and ("项目" in p_clean) and not _is_agency_name(p_clean):
                m_split = re.match(r"^([\u4e00-\u9fa5（）()]{4,28}?(?:股份)?有限公司)(.+)$", p_clean)
                if m_split and not _is_agency_name(m_split.group(1)):
                    company = m_split.group(1).strip()
                    if not proj_title and "项目" in m_split.group(2):
                        proj_title = m_split.group(2).strip()
            elif not proj_title and ("项目" in p_clean) and ("评价报告" not in p) and len(p_clean) <= 75 and "遵守国家" not in p_clean:
                proj_title = p_clean

        if not company:
            for m_c in re.finditer(r"([\u4e00-\u9fa5（）()]{4,26}?(?:股份)?有限公司)", head_blob):
                cand_c = m_c.group(1)
                if not _is_agency_name(cand_c):
                    company = cand_c
                    break
            if not company:
                company = docx_path.stem

        if not proj_title:
            proj_title = docx_path.stem

        nature_probe = f"{explicit_nature_str} {proj_title}"
        nature = ProjectNature.NEW
        if "扩建" in explicit_nature_str:
            nature = ProjectNature.EXPANSION
        elif any(k in explicit_nature_str for k in ("技改", "技术改造", "改造")):
            nature = ProjectNature.TECH_UPGRADE
        elif "改建" in explicit_nature_str:
            nature = ProjectNature.RECONSTRUCTION
        elif "新建" in explicit_nature_str:
            nature = ProjectNature.NEW
        elif "扩建" in nature_probe:
            nature = ProjectNature.EXPANSION
        elif "技改" in nature_probe or "改造" in nature_probe:
            nature = ProjectNature.TECH_UPGRADE
        elif "改建" in nature_probe:
            nature = ProjectNature.RECONSTRUCTION

        m_inv = re.search(
            r"(?:项目总投资|总投资|拟投资|投资规模)[：:约为\s]*(\d+(?:\.\d+)?(?:\s*万元\s*\+\s*\d+(?:\.\d+)?)?)\s*万元",
            full_blob,
        )
        if m_inv:
            inv_parts = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", m_inv.group(1))]
            inv_wan = TracedValue.verified(round(sum(inv_parts), 4), mk_src(snip=m_inv.group(0)), unit="万元")
        else:
            inv_wan = TracedValue.pending(unit="万元")

        m_ehs_inv = re.search(
            r"(?:职业病防治专项经费|职业病防治经费(?:预算)?|职业病防护设施拟投入)[约为：:\s]*(\d+(?:\.\d+)?)\s*万元?",
            full_blob,
        )
        ehs_inv_wan = (
            TracedValue.verified(float(m_ehs_inv.group(1)), mk_src(snip=m_ehs_inv.group(0)), unit="万元")
            if m_ehs_inv
            else TracedValue.pending(unit="万元")
        )

        m_app = re.search(r"([（(]?[\u4e00-\u9fa5]+备[〔\[\(]\d{4}[〕\]\)]\d+号[)）]?)", full_blob)
        app_code = (
            TracedValue.verified(m_app.group(1).strip("（）()"), mk_src(snip=m_app.group(0)))
            if m_app
            else TracedValue.pending()
        )

        # 提取建设地点、国民经济行业代码/名称及对应风险分类（兼容圆括号 ()、全角（）、方括号 [] 及书名括号【】）
        m_loc = re.search(r"(?:拟建地点|建设地点)[：:]\s*([^\n。；]{4,70})", full_blob)
        plant_loc = (
            TracedValue.verified(_clean_plant_location(m_loc.group(1).strip()), mk_src(snip=m_loc.group(0)))
            if m_loc
            else TracedValue.pending()
        )

        ind_code_tv: TracedValue[str] = TracedValue.pending()
        ind_name_tv: TracedValue[str] = TracedValue.pending()
        risk_tv: TracedValue[str] = TracedValue.pending("待根据国民经济行业代码核定")
        m_ind = re.search(
            r"所属行业[：:]\s*([^\n（(\[【A-Z]{2,32})[（(\[【\s]*([A-Z]\d{3,4})[）)\]】]?",
            full_blob,
        )
        if not m_ind:
            m_ind = re.search(
                r"属于\s*([^\n（(\[【A-Z，。；]{2,32})[（(\[【\s]*([A-Z]\d{3,4})[）)\]】]?",
                full_blob,
            )
        if m_ind:
            ind_nm_raw = m_ind.group(1).strip("：: 、，。［[【（(")
            ind_cd_raw = m_ind.group(2).strip().upper()
            ind_src = mk_src(snip=m_ind.group(0))
            ind_code_tv = TracedValue.verified(ind_cd_raw, ind_src)
            ind_name_tv = TracedValue.verified(ind_nm_raw, ind_src)
            matches = self.kb.lookup_industry_risk(ind_cd_raw)
            if matches:
                kb_src = SourceRef(
                    doc_id="GB_RISK_2021",
                    doc_name=matches[0].source,
                    quote_snippet=f"{matches[0].industry_code} {matches[0].industry_name} -> {matches[0].risk_level}",
                    extractor=ExtractorKind.STANDARD_KB,
                )
                risk_tv = TracedValue.verified(matches[0].risk_level, kb_src)
        if not risk_tv.is_present:
            m_rk = re.search(r"职业病危害风险(?:分类|类别)?[：:]\s*(严重|一般)", full_blob)
            if m_rk:
                risk_tv = TracedValue.verified(m_rk.group(1), mk_src(snip=m_rk.group(0)))

        # 提取产品方案、核定定员与工作班制（严格排除类比企业段落）
        products, existing_products_summary = _extract_products_from_text(paras, nature, mk_src)
        declared_hc_tv, work_shifts = _extract_declared_workforce_and_shifts(paras, mk_src)
        declared_hc_val = int(declared_hc_tv.value) if declared_hc_tv.is_present and declared_hc_tv.value else None

        # 2. 遍历表格：严格分流『客观设计事实 → Graph』与『专家评价结论 → GroundTruth』
        buildings: list[BuildingFacility] = []
        equipment: list[EquipmentAsset] = []
        materials: list[MaterialItem] = []
        posts: list[WorkforcePost] = []
        fallback_post_candidates: list[tuple[str, str, SourceRef]] = []
        ppes: list[PPEConfig] = []
        emergencies: list[EmergencyConfig] = []
        seen_emergency_keys: set[str] = set()
        aux_rooms: list[AuxiliaryFacility] = []
        det_records: list[MonitoringRecord] = []
        exam_summaries: list[HealthExamSummary] = []
        site_env = SiteEnvironment()
        analog_bench: AnalogousBenchmark | None = None
        analog_survey_rows_raw: list[dict[str, str]] = []
        analog_haz_rows: list[str] = []
        analog_post_haz_map: dict[str, str] = {}
        analog_emerg_agg: dict[str, dict[str, object]] = {}
        analog_test_dates: list[str] = []

        gt_units: list[str] = []
        gt_hazards: set[str] = set()
        gt_ccps: list[dict[str, str]] = []
        gt_verdicts: list[dict[str, str]] = []

        for tb in tables:
            hdr_join = " | ".join(tb.headers)
            cap = tb.caption or ""

            # [金标剥离 1] 检查及评价表（含『检查结果 / 评价 / 符合性』结论列，严禁入输入！）
            if any(k in hdr_join for k in ("卫生要求", "检查内容", "检查项目")) and any(
                v in hdr_join for v in ("评价", "符合性")
            ):
                for row in tb.data_rows:
                    if len(row) >= 4:
                        gt_verdicts.append({"table": cap, "item": row[1][:60], "verdict": row[-1][:40]})
                continue

            # [金标剥离 2] CCP 关键控制点判定表（仅入金标，不入输入！）
            if "CCP" in cap or "关键控制点" in hdr_join:
                for row in tb.data_rows:
                    gt_ccps.append({"row": " | ".join(row)})
                continue

            # [金标剥离 3] 拟建项目危害因素分布识别结果表（其识别出的危害因素入金标，仅客观区域/岗位可辅助核对定员，严禁泄露危害因素！）
            if ("危害因素分布" in cap or "主要职业病危害因素" in hdr_join or "职业病危害因素" in tb.headers[-1:]) and "类比" not in cap and "类比" not in (tb.section_heading or "") and "施工" not in cap and "安装" not in cap:
                post_col_i = next((i for i, h in enumerate(tb.headers) if h.replace(" ", "") == "岗位"), None)
                area_col_i = next((i for i, h in enumerate(tb.headers) if any(k in h for k in ("区域", "车间", "评价单元"))), None)
                for ri, row in enumerate(tb.data_rows):
                    u_cand = row[1] if "车间" in tb.headers[0] and len(row) > 1 else row[0]
                    if u_cand and u_cand not in gt_units and u_cand not in ("评价单元", "车间"):
                        gt_units.append(u_cand)
                    if post_col_i is not None and post_col_i < len(row):
                        p_cand = row[post_col_i].strip()
                        a_cand = row[area_col_i].strip() if area_col_i is not None and area_col_i < len(row) else "生产车间"
                        if p_cand and p_cand not in ("岗位", "合计") and not any(x[1] == p_cand for x in fallback_post_candidates):
                            fallback_post_candidates.append((a_cand or "生产车间", p_cand, mk_src(tb, ri, f"{a_cand}-{p_cand}")))
                    for factor in re.split(r"[、;；/\s]+|(?<![0-9A-Za-z])[,，](?![0-9A-Za-z])", row[-1]):
                        f_clean = factor.strip()
                        if f_clean and len(f_clean) <= 20:
                            gt_hazards.add(f_clean)
                continue

            # [客观输入 1] 气象因素表（严格区分『年平均风速』与『最大/最小平均风速』，防止合并行覆盖！）
            if "气象" in cap:
                for ri, row in enumerate(tb.data_rows):
                    txt = " ".join(row)
                    val_str = row[2] if len(row) > 2 else row[-1]
                    v_num = _num(val_str)
                    if "平均气温" in txt and "最高" not in txt and "最低" not in txt and v_num is not None:
                        site_env.annual_avg_temp_c = TracedValue.verified(v_num, mk_src(tb, ri, txt), unit="℃")
                    elif "平均风速" in txt and "最大" not in txt and "最小" not in txt and v_num is not None:
                        site_env.annual_avg_wind_speed_m_s = TracedValue.verified(v_num, mk_src(tb, ri, txt), unit="m/s")
                    elif "主导风向" in txt and val_str:
                        wd = re.sub(r"^.*?主导风向\s*[:：]?\s*", "", val_str).strip()
                        if wd:
                            site_env.dominant_wind_direction = TracedValue.verified(wd, mk_src(tb, ri, txt))
                    elif "最小频率风向" in txt and val_str:
                        mwd = re.sub(r"^.*?最小频率风向\s*[:：]?\s*", "", val_str).strip()
                        if mwd:
                            site_env.min_freq_wind_direction = TracedValue.verified(mwd, mk_src(tb, ri, txt))
                    elif "相对湿度" in txt and v_num is not None:
                        site_env.annual_avg_humidity_pct = TracedValue.verified(v_num, mk_src(tb, ri, txt), unit="%")

            # [客观输入 2] 建构筑物一览表（准确识别『现有/利旧/依托』状态，兼容双层表头首行数据还原）
            elif ("建筑" in cap or "构筑物" in cap) and "面积" in hdr_join.replace(" ", "") and not buildings:
                cap_relied = any(k in cap for k in ("现有", "原有", "利旧", "依托"))
                bld_rows: list[tuple[int, list[str]]] = []
                clean_bld_hdrs = list(tb.headers)
                if tb.headers and re.match(r"^序号:\d+$", tb.headers[0].replace(" ", "")):
                    bld_rows.append((-1, [h.split(":", 1)[1].strip() if ":" in h else "" for h in tb.headers]))
                    clean_bld_hdrs = [h.split(":", 1)[0].strip() for h in tb.headers]
                bld_rows.extend((ri, r) for ri, r in enumerate(tb.data_rows))

                name_cols_b = [i for i, h in enumerate(clean_bld_hdrs) if "名称" in h]
                for ri, row in bld_rows:
                    if name_cols_b:
                        parts_nm = [row[ci].strip() for ci in name_cols_b if ci < len(row) and row[ci].strip()]
                        parts_nm = list(dict.fromkeys(parts_nm))
                        b_nm = "（".join(parts_nm[:2]) + ("）" if len(parts_nm) >= 2 else "") if parts_nm else ""
                    else:
                        b_nm = row[1] if "序号" in clean_bld_hdrs[0] and len(row) > 1 else row[0]
                    if not b_nm or "合计" in b_nm:
                        continue
                    fp_a, gf_a, fl, fc, fg, st, ht = None, None, None, None, None, None, None
                    row_blob = " ".join(row)
                    for h, c in zip(clean_bld_hdrs, row):
                        c_clean = c.strip() if c else ""
                        if c_clean in ("/", "-", "—"):
                            c_clean = ""
                        if "占地" in h:
                            fp_a = _num(c_clean)
                        elif "建筑面积" in h:
                            gf_a = _num(c_clean)
                        elif "高度" in h:
                            ht = _num(c_clean)
                        elif "层数" in h:
                            fl = c_clean or None
                        elif "火灾" in h or "火危" in h:
                            fc = c_clean or None
                        elif "耐火" in h:
                            fg = c_clean or None
                        elif "结构" in h:
                            st = c_clean or None
                    fzone = (
                        "仓储罐区"
                        if any(k in f"{b_nm} {row_blob}" for k in ("仓库", "罐区", "堆场", "储罐"))
                        else (
                            "行政办公区"
                            if any(k in f"{b_nm} {row_blob}" for k in ("办公", "综合楼", "综合业务", "业务楼", "研发", "门卫", "食堂", "宿舍"))
                            else (
                                "公辅区"
                                if any(k in f"{b_nm} {row_blob}" for k in ("配电", "变电", "水泵", "锅炉", "污水", "垃圾", "动力", "空压"))
                                else "生产区"
                            )
                        )
                    )
                    b_change = (
                        AssetChangeKind.RELIED_EXISTING
                        if (cap_relied or any(k in row_blob for k in ("利旧", "依托", "现有", "原有")))
                        else AssetChangeKind.NEWLY_BUILT
                    )
                    buildings.append(
                        BuildingFacility(
                            building_id=f"BLD_{len(buildings)+1:02d}",
                            name=b_nm,
                            functional_zone=fzone,
                            change_kind=b_change,
                            structure_type=st,
                            floors=fl,
                            height_m=ht,
                            footprint_area_m2=fp_a,
                            gross_floor_area_m2=gf_a,
                            fire_hazard_class=fc,
                            fire_resistance_grade=fg,
                            sources=[mk_src(tb, max(0, ri), b_nm)],
                        )
                    )

            # [客观输入 3] 主要生产设备清单（表头语义驱动列定位：兼容标准5列表、类别/工序多列表、以及技改前/后/增减量表）
            elif "生产设备清单" in cap and "类比" not in cap and not equipment:
                h_norm_list = [re.sub(r"\s+", "", h) for h in tb.headers]
                name_ci = next((i for i, h in enumerate(h_norm_list) if "设备名称" in h or h == "名称"), 1 if len(tb.headers) > 1 else 0)
                spec_ci = next((i for i, h in enumerate(h_norm_list) if "型号" in h or "规格" in h), None)
                qty_after_ci = next((i for i, h in enumerate(h_norm_list) if "数量" in h and any(k in h for k in ("技改后", "扩建后", "调整后"))), None)
                qty_delta_ci = next((i for i, h in enumerate(h_norm_list) if "数量" in h and any(k in h for k in ("增减", "新增", "变化"))), None)
                qty_plain_ci = next((i for i, h in enumerate(h_norm_list) if ("数量" in h or "台/套" in h) and i not in (qty_after_ci, qty_delta_ci) and "前" not in h), None)
                wk_ci = next((i for i, h in enumerate(h_norm_list) if any(k in h for k in ("类别", "车间", "产线", "生产线")) and i != name_ci), None)
                step_ci = next((i for i, h in enumerate(h_norm_list) if "工序" in h), None)
                rem_ci = next((i for i, h in enumerate(h_norm_list) if "备注" in h or "用途" in h), None)

                for ri, row in enumerate(tb.data_rows):
                    eq_nm = row[name_ci].strip() if name_ci < len(row) and row[name_ci] else ""
                    if not eq_nm or "合计" in eq_nm or eq_nm in ("设备名称", "名称"):
                        continue
                    spec_raw = row[spec_ci].strip() if spec_ci is not None and spec_ci < len(row) and row[spec_ci] else ""
                    spec = None if spec_raw in ("", "/", "-", "—") else spec_raw

                    qty_val: float | None = None
                    if qty_after_ci is not None and qty_after_ci < len(row):
                        qty_val = _num(row[qty_after_ci])
                    if qty_val is None and qty_delta_ci is not None and qty_delta_ci < len(row):
                        d_v = _num(row[qty_delta_ci])
                        qty_val = abs(d_v) if d_v is not None else None
                    if qty_val is None and qty_plain_ci is not None and qty_plain_ci < len(row):
                        qty_val = _num(row[qty_plain_ci])
                    qty = int(round(qty_val)) if qty_val is not None and qty_val > 0 else 1

                    wk_parts = []
                    if wk_ci is not None and wk_ci < len(row) and row[wk_ci].strip():
                        wk_parts.append(row[wk_ci].strip())
                    if step_ci is not None and step_ci < len(row) and row[step_ci].strip():
                        wk_parts.append(row[step_ci].strip())
                    wk_label = "-".join(dict.fromkeys(wk_parts)) or None

                    rem_raw = row[rem_ci].strip() if rem_ci is not None and rem_ci < len(row) and row[rem_ci] else ""
                    eq_change = AssetChangeKind.NEWLY_BUILT
                    if any(k in rem_raw for k in ("利旧", "依托", "现有", "原有")) and "新增" not in rem_raw:
                        eq_change = AssetChangeKind.RELIED_EXISTING
                    elif "改造" in rem_raw or "利旧改造" in rem_raw or "改进" in rem_raw:
                        eq_change = AssetChangeKind.RETROFITTED
                    equipment.append(
                        EquipmentAsset(
                            equipment_id=f"EQ_{len(equipment)+1:03d}",
                            workshop_or_line=wk_label,
                            name=eq_nm,
                            specification=spec,
                            construction_material=None,
                            operating_temp_c=None,
                            operating_pressure_mpa=None,
                            quantity_total=qty,
                            change_kind=eq_change,
                            sources=[mk_src(tb, ri, f"{eq_nm} ({rem_raw})" if rem_raw else eq_nm)],
                        )
                    )

            # [客观输入 4] 原辅材料清单（表头语义驱动列定位，兼容序号首列、技改前后分列、单位换算及双层首行还原）
            elif any(k in cap for k in ("原辅材料", "原辅料")) and "类比" not in cap and not materials:
                mat_rows_rc: list[tuple[int, list[str]]] = []
                clean_mat_hdrs = list(tb.headers)
                if tb.headers and (
                    re.match(r"^序号:\d+$", tb.headers[0].replace(" ", ""))
                    or (tb.headers[0].startswith("名称:") and len(tb.headers) > 1 and tb.headers[1].startswith("名称:"))
                ):
                    mat_rows_rc.append((-1, [h.split(":", 1)[1].strip() if ":" in h else "" for h in tb.headers]))
                    clean_mat_hdrs = [h.split(":", 1)[0].strip() for h in tb.headers]
                mat_rows_rc.extend((ri, r) for ri, r in enumerate(tb.data_rows))

                mh_norm = [re.sub(r"\s+", "", h) for h in clean_mat_hdrs]
                m_name_ci = next(
                    (i for i, h in enumerate(mh_norm) if any(k in h for k in ("原辅料名称", "原料名称", "材料名称", "物料名称"))),
                    None,
                )
                if m_name_ci is None:
                    name_idxs = [i for i, h in enumerate(mh_norm) if h == "名称"]
                    m_name_ci = name_idxs[-1] if name_idxs else (1 if mh_norm and "序号" in mh_norm[0] and len(mh_norm) > 1 else 0)

                for ri, row in mat_rows_rc:
                    m_nm = row[m_name_ci].strip() if m_name_ci < len(row) and row[m_name_ci] else ""
                    if not m_nm or m_nm in ("名称", "原辅料名称", "原料名称", "合计", "总计"):
                        continue
                    usage_v, usage_after_v, max_v, comp, pack, loc_s = None, None, None, None, None, None
                    raw_state = ""
                    usage_unit_str = "t/a"
                    for h, c in zip(clean_mat_hdrs, row):
                        hc = re.sub(r"\s+", "", h)
                        c_str = (c or "").strip()
                        if any(k in hc for k in ("技改后", "扩建后", "调整后", "总使用量")) and any(
                            u_k in hc for u_k in ("用量", "耗量", "使用量")
                        ):
                            usage_after_v = _num(c_str)
                            if "kg" in f"{hc} {c_str}".lower() and usage_after_v is not None and "t" not in hc.lower():
                                usage_after_v = round(usage_after_v / 1000.0, 6)
                        elif any(k in hc for k in ("年用量", "年消耗", "年耗量", "年使用量")) and "前" not in hc and "增减" not in hc:
                            usage_v = _num(c_str)
                            if "kg" in c_str.lower() and "kg/" not in c_str.lower() and usage_v is not None and "t" not in c_str.lower():
                                usage_v = round(usage_v / 1000.0, 6)
                        elif "最大" in hc:
                            max_v = _num(c_str)
                        elif "形态" in hc or "物态" in hc or "状态" in hc or "相态" in hc:
                            raw_state = c_str
                        elif "组分" in hc or "成分" in hc or ("规格" in hc and "存储规格" not in hc and "储存规格" not in hc and "包装规格" not in hc):
                            comp = c_str or comp
                        elif "储存场所" in hc or "储存地点" in hc:
                            loc_s = c_str or loc_s
                        elif "包装" in hc or "储存形式" in hc or "存储规格" in hc or "储存规格" in hc:
                            pack = c_str or pack
                    eff_usage_v = usage_after_v if usage_after_v is not None else usage_v
                    pstate = _infer_physical_state(m_nm, comp or "", pack or "", raw_state)
                    sref = mk_src(tb, max(0, ri), m_nm)
                    materials.append(
                        MaterialItem(
                            material_id=f"MAT_{len(materials)+1:03d}",
                            name=m_nm,
                            physical_state=pstate,
                            composition_pct=comp if comp not in ("/", "-", "—") else None,
                            annual_usage=(
                                TracedValue.verified(eff_usage_v, sref, unit=usage_unit_str)
                                if eff_usage_v is not None
                                else TracedValue.pending(unit=usage_unit_str)
                            ),
                            max_storage_amount=(
                                TracedValue.verified(max_v, sref, unit="t")
                                if max_v is not None
                                else TracedValue.pending(unit="t")
                            ),
                            packaging_and_transport=pack if pack not in ("/", "-", "—") else None,
                            storage_location=loc_s if loc_s not in ("/", "-", "—") else None,
                            sources=[sref],
                        )
                    )

            # [客观输入 5] 本项目生产岗位定员表（自动识别『指标名称』汇总表 vs 真实分岗位明细表；严禁摄入『类比』写实表！）
            elif (
                ("岗位定员" in cap.replace(" ", "") or "岗位定员" in hdr_join.replace(" ", ""))
                and "类比" not in cap
                and "类比" not in (tb.section_heading or "")
                and not posts
            ):
                ph_norm = [re.sub(r"\s+", "", h) for h in tb.headers]
                # 若表头为『序号 | 指标名称 | 单位 | 本项目』，属于定员与班制汇总指标卡而非分岗位名册
                if any("指标名称" in h for h in ph_norm) and not any("岗位" in h or "工种" in h for h in ph_norm):
                    for ri, row in enumerate(tb.data_rows):
                        row_txt = " ".join(row)
                        v_n = _num(row[-1]) if row else None
                        if "定员" in row_txt and v_n and v_n > 0 and not declared_hc_tv.is_present:
                            declared_hc_tv = TracedValue.verified(int(round(v_n)), mk_src(tb, ri, row_txt), unit="人")
                            declared_hc_val = int(round(v_n))
                    continue

                post_ci = next((i for i, h in enumerate(ph_norm) if "岗位" in h or "工种" in h), 1 if len(ph_norm) > 1 else 0)
                wk_ci = next(
                    (i for i, h in enumerate(ph_norm) if any(k in h for k in ("车间", "场所", "区域", "部门", "单元")) and i != post_ci),
                    None,
                )
                hc_col_idx = next(
                    (i for i, h in enumerate(ph_norm) if any(k in h for k in ("合计人数", "总人数", "劳动定员", "定员"))),
                    None,
                )
                male_ci = next((i for i, h in enumerate(ph_norm) if "男" in h and "女" not in h), None)
                fem_ci = next((i for i, h in enumerate(ph_norm) if "女" in h), None)

                vmerge_flags = (
                    _detect_vmerge_col_flags(docx_path, tb.table_index, hc_col_idx)
                    if hc_col_idx is not None
                    else []
                )
                raw_post_rows: list[dict] = []
                for ri, row in enumerate(tb.data_rows):
                    first_cell = row[0].strip() if row and row[0] else ""
                    p_nm = row[post_ci].strip() if post_ci < len(row) and row[post_ci] else ""
                    if (
                        not p_nm
                        or p_nm in ("岗位", "工种", "--", "-", "/", "—")
                        or any(tok in p_nm or tok in first_cell for tok in ("合计", "总计", "小计", "汇总"))
                    ):
                        continue
                    wk = row[wk_ci].strip() if wk_ci is not None and wk_ci < len(row) and row[wk_ci].strip() else "生产车间"
                    hc = 1
                    fem_cnt: int | None = None
                    if hc_col_idx is not None and hc_col_idx < len(row):
                        hc = int(_num(row[hc_col_idx]) or 1)
                    elif male_ci is not None or fem_ci is not None:
                        m_v = int(_num(row[male_ci]) or 0) if male_ci is not None and male_ci < len(row) else 0
                        f_v = int(_num(row[fem_ci]) or 0) if fem_ci is not None and fem_ci < len(row) else 0
                        hc = max(1, m_v + f_v)
                        fem_cnt = f_v
                    if fem_cnt is None and fem_ci is not None and fem_ci < len(row):
                        fv = _num(row[fem_ci])
                        if fv is not None and fv >= 0:
                            fem_cnt = int(round(fv))

                    sh_nm = None
                    op_desc = None
                    work_locs: list[str] = []
                    for h, c in zip(tb.headers, row):
                        h_clean = h.replace(" ", "")
                        c_val = c.strip() if c else ""
                        if "班制" in h_clean and c_val:
                            sh_nm = c_val
                        elif "作业点" in h_clean or "工作地点" in h_clean:
                            if c_val and c_val not in ("/", "-", "—"):
                                work_locs.extend(
                                    tok.strip() for tok in re.split(r"[、,，/；;]", c_val) if tok.strip()
                                )
                        elif "工作内容" in h_clean or "作业方式" in h_clean:
                            op_desc = c_val or op_desc
                    raw_post_rows.append(
                        {
                            "ri": ri,
                            "wk": wk or "生产车间",
                            "p_nm": p_nm,
                            "hc": hc,
                            "fem": fem_cnt,
                            "sh_nm": sh_nm,
                            "work_locs": work_locs,
                            "op_desc": op_desc,
                            "vmerge": vmerge_flags[ri] if ri < len(vmerge_flags) else None,
                        }
                    )

                # 检测纵向合并单元格导致的定员重复（仅当全表所有行定员完全相同且命中合并/总定员特征时均分）
                if len(raw_post_rows) >= 2:
                    all_same_hc = len({r["hc"] for r in raw_post_rows}) == 1
                    shared_val = raw_post_rows[0]["hc"]
                    has_vmerge_cont = any(r["vmerge"] == "continue" for r in raw_post_rows[1:])
                    has_repeated_restart_vmerge = (
                        all(r["vmerge"] == "restart" for r in raw_post_rows) and all_same_hc
                    )
                    matches_declared = declared_hc_val is not None and shared_val == declared_hc_val
                    if all_same_hc and (matches_declared or has_vmerge_cont or has_repeated_restart_vmerge):
                        base_q, rem = divmod(shared_val, len(raw_post_rows))
                        for idx_r, r_item in enumerate(raw_post_rows):
                            r_item["hc"] = base_q + (1 if idx_r < rem else 0)
                            if not r_item["op_desc"]:
                                r_item["op_desc"] = f"设备操作与包装（各岗位共用核定总定员{shared_val}人，原表纵向合并单元格）"

                for r_item in raw_post_rows:
                    posts.append(
                        WorkforcePost(
                            post_id=f"POST_{len(posts)+1:02d}",
                            unit_id="U01_MAIN",
                            department_or_workshop=r_item["wk"],
                            post_name=r_item["p_nm"],
                            headcount_total=r_item["hc"],
                            headcount_female=r_item["fem"],
                            shift_name=r_item["sh_nm"] or (work_shifts[0].name if work_shifts else None),
                            work_locations=r_item["work_locs"],
                            operation_mode=r_item["op_desc"],
                            sources=[mk_src(tb, r_item["ri"], f"{r_item['wk']}-{r_item['p_nm']}")],
                        )
                    )

            # [客观输入 6 — 严格剥离『相似性』结论列！] 类比企业参数对照表（严防将职业病防护经费串入防护设施行！）
            elif "类比项目与" in cap or ("类比因子" in hdr_join and "类比企业" in hdr_join):
                analog_comp = ""
                loc_s, raw_mat_s, prot_s, emerg_s, auto_s, analog_haz_comp = None, None, None, None, None, None
                prod_parts: list[str] = []
                proc_parts: list[str] = []
                wf_parts: list[str] = []
                for row in tb.data_rows:
                    if len(row) < 3:
                        continue
                    # 注意：只读取 row[0](因子名) 与 row[2](类比企业客观事实)，坚决丢弃 row[3](相似性评价结论)！
                    k = (row[0] or "").strip()
                    analog_fact = (row[2] or "").strip()
                    if not analog_fact:
                        continue
                    if "名称" in k or "类比企业" in k:
                        analog_comp = analog_fact or analog_comp
                    elif "厂址" in k or "建设地点" in k:
                        loc_s = analog_fact
                    elif "产品" in k or "规模" in k:
                        if analog_fact not in prod_parts:
                            prod_parts.append(analog_fact)
                    elif "原辅" in k or "原料" in k or "材料" in k:
                        raw_mat_s = analog_fact
                    elif "工艺" in k or "设备" in k:
                        if analog_fact not in proc_parts:
                            proc_parts.append(analog_fact)
                    elif "操作方式" in k or "自动化" in k:
                        auto_s = analog_fact
                    elif "危害因素" in k:
                        analog_haz_comp = analog_fact
                    elif "应急" in k and not any(bad in k for bad in ("经费", "投资", "费用", "预算")):
                        emerg_s = analog_fact
                    elif "防护" in k and not any(bad in k for bad in ("经费", "投资", "费用", "预算")):
                        prot_s = analog_fact
                    elif "制度" in k or "定员" in k or "人数" in k:
                        if analog_fact not in wf_parts:
                            wf_parts.append(analog_fact)
                if not analog_comp:
                    m_ac = re.search(r"([\u4e00-\u9fa5（）()]{4,25}有限公司)作为(?:拟建项目|本项目)的类比对象", full_blob)
                    analog_comp = m_ac.group(1) if m_ac else f"{company}（同类车间）"
                rel_target = (
                    "本企业原有同类生产装置"
                    if company and company[:4] in analog_comp
                    else "同地区同行业外部类比企业"
                )
                analog_bench = AnalogousBenchmark(
                    analogous_company_name=TracedValue.verified(analog_comp, mk_src(tb, 0, analog_comp)),
                    relation_to_target=rel_target,
                    location_and_climate=loc_s,
                    products_and_scale="；".join(prod_parts) if prod_parts else None,
                    raw_materials_summary=raw_mat_s,
                    process_and_equipment_summary="；".join(proc_parts) if proc_parts else None,
                    automation_and_enclosure=auto_s,
                    workforce_and_shifts="；".join(wf_parts) if wf_parts else None,
                    protection_facilities_summary=prot_s,
                    emergency_facilities_summary=emerg_s,
                    analogous_hazards_text=analog_haz_comp,
                    sources=[mk_src(tb, 0, "类比企业客观调查参数（已剥离相似性结论列）")],
                )

            # [客观输入 6B] 类比企业真实工作日写实表（完整保留类比车间/岗位/人数/作业内容/接触时间/劳动强度，绝不张冠李戴！）
            elif (
                ("类比" in cap or "类比" in (tb.section_heading or ""))
                and "工作日写实" in cap
                and "体力劳动强度" not in cap
                and "设备" not in cap
                and not analog_survey_rows_raw
            ):
                ws_hdrs = [re.sub(r"\s+", "", h) for h in tb.headers]
                ws_data: list[list[str]] = []
                if ws_hdrs and ":" in ws_hdrs[0] and not any("序号" == h for h in ws_hdrs):
                    ws_data.append([h.split(":", 1)[1].strip() if ":" in h else "" for h in tb.headers])
                    ws_hdrs = [re.sub(r"\s+", "", h.split(":", 1)[0]) for h in tb.headers]
                ws_data.extend(tb.data_rows)

                post_i = next((i for i, h in enumerate(ws_hdrs) if "岗位" in h and "定员" not in h), None)
                wk_i = next(
                    (i for i, h in enumerate(ws_hdrs) if any(k in h for k in ("区域", "车间", "部门", "场所")) and i != post_i),
                    None,
                )
                hc_i = next((i for i, h in enumerate(ws_hdrs) if "定员" in h or "人数" in h), None)
                sh_i = next((i for i, h in enumerate(ws_hdrs) if "班制" in h or "工作制" in h), None)
                content_i = next((i for i, h in enumerate(ws_hdrs) if "工作内容" in h or "作业内容" in h), None)
                loc_i = next((i for i, h in enumerate(ws_hdrs) if "工作地点" in h or "作业点" in h), None)
                haz_i = next((i for i, h in enumerate(ws_hdrs) if "危害因素" in h), None)
                time_i = next((i for i, h in enumerate(ws_hdrs) if "接触时间" in h or "时间分配" in h), None)
                cyc_i = next((i for i, h in enumerate(ws_hdrs) if "周期" in h), None)
                grade_i = next((i for i, h in enumerate(ws_hdrs) if "体力劳动" in h or "劳动强度" in h), None)

                for r in ws_data:
                    p_v = r[post_i].strip() if post_i is not None and post_i < len(r) else ""
                    if not p_v or p_v in ("岗位", "工种", "合计"):
                        continue
                    wk_v = r[wk_i].strip() if wk_i is not None and wk_i < len(r) and r[wk_i].strip() else "类比生产车间"
                    hc_v = r[hc_i].strip() if hc_i is not None and hc_i < len(r) and r[hc_i].strip() else "—"
                    sh_v = r[sh_i].strip() if sh_i is not None and sh_i < len(r) and r[sh_i].strip() else ""
                    cnt_v = r[content_i].strip() if content_i is not None and content_i < len(r) else ""
                    loc_v = r[loc_i].strip() if loc_i is not None and loc_i < len(r) else ""
                    if loc_v and loc_v not in cnt_v and loc_v != wk_v:
                        cnt_full = f"{cnt_v}（{loc_v}）" if cnt_v else loc_v
                    else:
                        cnt_full = cnt_v or "设备操作"
                    hz_v = r[haz_i].strip() if haz_i is not None and haz_i < len(r) else ""
                    tm_v = r[time_i].strip() if time_i is not None and time_i < len(r) else ""
                    cy_v = r[cyc_i].strip() if cyc_i is not None and cyc_i < len(r) else ""
                    if tm_v and cy_v in ("1天", "每天", "1d") and "/" not in tm_v and "天" not in tm_v:
                        tm_v = f"{tm_v}/d"
                    gr_v = r[grade_i].strip() if grade_i is not None and grade_i < len(r) and r[grade_i].strip() else "—"
                    analog_survey_rows_raw.append(
                        {
                            "wk": wk_v,
                            "post": p_v,
                            "hc": hc_v,
                            "shift": sh_v,
                            "content": cnt_full,
                            "haz": hz_v,
                            "time": tm_v or "—",
                            "grade": gr_v,
                        }
                    )

            # [客观输入 6C] 类比企业自身职业病危害因素分布表（保留如聚甲醛/聚酰胺热裂解甲醛/氨等类比厂特征危害）
            elif (
                ("类比" in cap or "类比" in (tb.section_heading or ""))
                and ("职业病危害因素" in cap or "危害因素识别" in cap or "危害因素分布" in cap)
            ):
                ah_norm = [re.sub(r"\s+", "", h) for h in tb.headers]
                p_ci = next((i for i, h in enumerate(ah_norm) if "岗位" in h), 0)
                w_ci = next((i for i, h in enumerate(ah_norm) if "车间" in h or "区域" in h), None)
                hz_ci = next((i for i, h in enumerate(ah_norm) if "危害因素" in h), 1 if len(ah_norm) > 1 else 0)
                src_ci = next((i for i, h in enumerate(ah_norm) if "产生环节" in h or "来源" in h), None)
                cnt_ci = next((i for i, h in enumerate(ah_norm) if "工作内容" in h), None)
                for r in tb.data_rows:
                    p_txt = r[p_ci].strip() if p_ci < len(r) else ""
                    hz_txt = r[hz_ci].strip() if hz_ci < len(r) else ""
                    if not p_txt or not hz_txt or hz_txt in ("/", "-", "—"):
                        continue
                    w_txt = r[w_ci].strip() if w_ci is not None and w_ci < len(r) else ""
                    src_txt = r[src_ci].strip() if src_ci is not None and src_ci < len(r) else ""
                    cnt_txt = r[cnt_ci].strip() if cnt_ci is not None and cnt_ci < len(r) else ""
                    hz_merged = hz_txt
                    if src_txt:
                        for extra_f in ("甲醛", "氨"):
                            if extra_f in src_txt and extra_f not in hz_merged:
                                hz_merged = f"{hz_merged}、{extra_f}（{src_txt}）"
                    for map_k in filter(
                        None,
                        [
                            f"{w_txt}|{p_txt}|{cnt_txt}" if (w_txt and cnt_txt) else "",
                            f"{w_txt}|{p_txt}" if w_txt else "",
                            p_txt,
                        ],
                    ):
                        if map_k not in analog_post_haz_map:
                            analog_post_haz_map[map_k] = hz_merged
                    line_tag = f"{w_txt}/{p_txt}" if w_txt and w_txt != p_txt else p_txt
                    entry_hz = f"{line_tag}：{hz_merged}"
                    if entry_hz not in analog_haz_rows:
                        analog_haz_rows.append(entry_hz)

            # [客观输入 6D] 类比项目应急救援设施一览表（汇总冲淋洗眼器总台数、SCBA套数、气体报警器等）
            elif (
                ("类比" in cap or "类比" in (tb.section_heading or ""))
                and ("应急救援设施" in cap or "应急设施" in cap)
                and "药箱" not in cap
                and "检查" not in cap
            ):
                ae_hdr = [re.sub(r"\s+", "", h) for h in tb.headers]
                nm_i = next((i for i, h in enumerate(ae_hdr) if "名称" in h), 1 if len(ae_hdr) > 1 else 0)
                loc_i = next((i for i, h in enumerate(ae_hdr) if "位置" in h or "地点" in h), 2 if len(ae_hdr) > 2 else None)
                qty_i = next((i for i, h in enumerate(ae_hdr) if "数量" in h), len(ae_hdr) - 1)
                for r in tb.data_rows:
                    nm_v = r[nm_i].strip() if nm_i < len(r) else ""
                    if not nm_v or nm_v in ("名称", "合计"):
                        continue
                    loc_v = r[loc_i].strip() if loc_i is not None and loc_i < len(r) else ""
                    qty_v = r[qty_i].strip() if qty_i < len(r) else ""
                    slot = analog_emerg_agg.setdefault(
                        nm_v, {"count": 0, "unit": "", "locs": [], "raw_qtys": []}
                    )
                    m_pure_q = re.fullmatch(r"(\d+)\s*([台套个副箱把顶双卷]?)", qty_v)
                    if m_pure_q:
                        q_int = int(m_pure_q.group(1))
                        u_ch = m_pure_q.group(2) or ("台" if "洗眼" in nm_v else "个")
                        slot["count"] = int(slot["count"]) + q_int
                        if not slot["unit"]:
                            slot["unit"] = u_ch
                        if loc_v:
                            cast_locs = slot["locs"]
                            assert isinstance(cast_locs, list)
                            cast_locs.append(f"{loc_v}{q_int}{u_ch}")
                    elif qty_v:
                        cast_rq = slot["raw_qtys"]
                        assert isinstance(cast_rq, list)
                        cast_rq.append(f"{loc_v}:{qty_v}" if loc_v else qty_v)

            # [客观输入 7 — 严格剥离『结果判定』结论列！] 类比项目检测结果表（兼容嵌套多级表头、LAeq/接触时间/接触时间率保真）
            elif (
                ("类比" in cap or (tb.section_heading or "").strip().startswith("9.4"))
                and ("检测结果" in cap or "测量结果" in cap)
                and "汇总" not in cap
                and "合格率" not in hdr_join
            ):
                base_factor = "噪声" if "噪声" in cap else ("高温" if "高温" in cap else "化学因素")
                for h_cell in tb.headers:
                    m_dt_rng = re.search(r"\d{4}[/.-]\d{1,2}[/.-]\d{1,2}\s*[-~～至]\s*\d{4}[/.-]\d{1,2}[/.-]\d{1,2}", h_cell or "")
                    if m_dt_rng and m_dt_rng.group(0) not in analog_test_dates:
                        analog_test_dates.append(m_dt_rng.group(0))

                # 识别表体前 4 行内的嵌套多行真实列头（如元数据横幅下方的『测量时间 | 车间/测量岗位 | 测量地点 | 接触时间 | LAeq | LEX,W』）
                embedded_hdr_idxs: list[int] = []
                for check_i, check_r in enumerate(tb.data_rows[:4]):
                    r_blob_chk = " ".join(c for c in check_r if c)
                    if any(k in r_blob_chk for k in ("测量时间", "车间/测量岗位", "测量地点", "接触时间率", "接触时间(h")):
                        embedded_hdr_idxs.append(check_i)

                if embedded_hdr_idxs:
                    max_cols = max(len(tb.data_rows[idx]) for idx in embedded_hdr_idxs)
                    merged_sub_hdr: list[str] = []
                    for ci in range(max_cols):
                        col_tokens: list[str] = []
                        for idx in embedded_hdr_idxs:
                            val_c = re.sub(r"\s+", "", tb.data_rows[idx][ci]) if ci < len(tb.data_rows[idx]) else ""
                            if val_c and val_c not in col_tokens:
                                col_tokens.append(val_c)
                        merged_sub_hdr.append(":".join(col_tokens))

                    date_ci = next((i for i, h in enumerate(merged_sub_hdr) if "测量时间" in h or "采样时间" in h or "日期" in h), None)
                    wk_post_ci = next((i for i, h in enumerate(merged_sub_hdr) if "车间" in h or "岗位" in h), None)
                    loc_ci = next((i for i, h in enumerate(merged_sub_hdr) if "测量地点" in h or "检测点" in h or "采样点" in h), None)
                    exp_hrs_ci = next((i for i, h in enumerate(merged_sub_hdr) if "接触时间" in h and "率" not in h), None)
                    exp_rate_ci = next((i for i, h in enumerate(merged_sub_hdr) if "接触时间率" in h), None)
                    grade_ci = next((i for i, h in enumerate(merged_sub_hdr) if "体力劳动强度" in h), None)
                    laeq_mean_ci = next((i for i, h in enumerate(merged_sub_hdr) if "LAeq" in h and "均值" in h), None)
                    if laeq_mean_ci is None:
                        laeq_cols = [i for i, h in enumerate(merged_sub_hdr) if "LAeq" in h]
                        laeq_mean_ci = laeq_cols[-1] if laeq_cols else None
                    lex_ci = next((i for i, h in enumerate(merged_sub_hdr) if "LEX" in h), None)
                    wbgt_idx_ci = next(
                        (i for i, h in enumerate(merged_sub_hdr) if h.startswith("指数") or ("指数" in h and "WBGT" not in h)),
                        None,
                    )
                    if wbgt_idx_ci is None:
                        wbgt_cols = [i for i, h in enumerate(merged_sub_hdr) if "WBGT" in h]
                        wbgt_idx_ci = wbgt_cols[-1] if wbgt_cols else None

                    data_start_ri = embedded_hdr_idxs[-1] + 1
                    last_primary_loc = ""
                    for ri in range(data_start_ri, len(tb.data_rows)):
                        row = tb.data_rows[ri]
                        non_empty = [c for c in row if c and c.strip()]
                        if len(non_empty) < 4 or any(
                            skip in (row[0] or "") for skip in ("检测依据", "测量时间", "检测项目", "仪器", "备注")
                        ):
                            continue
                        dt_s = row[date_ci].strip() if date_ci is not None and date_ci < len(row) else ""
                        wp_raw = row[wk_post_ci].strip() if wk_post_ci is not None and wk_post_ci < len(row) else ""
                        if "/" in wp_raw:
                            wk_v, post_v = [seg.strip() for seg in wp_raw.split("/", 1)]
                        else:
                            wk_v, post_v = (wp_raw or "类比生产车间"), (wp_raw or "操作岗")
                        loc_s = row[loc_ci].strip() if loc_ci is not None and loc_ci < len(row) else ""
                        if loc_s and re.search(r"\d+#", loc_s):
                            last_primary_loc = loc_s
                            eff_loc_s = loc_s
                        elif loc_s and last_primary_loc and any(k in loc_s for k in ("辅助", "巡检", "休息")):
                            eff_loc_s = f"{last_primary_loc}-{loc_s}"
                        else:
                            eff_loc_s = loc_s
                        sp_full = f"{eff_loc_s}（{dt_s}）" if (eff_loc_s and dt_s) else (eff_loc_s or dt_s or None)

                        exp_h = _num(row[exp_hrs_ci]) if exp_hrs_ci is not None and exp_hrs_ci < len(row) else None
                        exp_rate = _num(row[exp_rate_ci]) if exp_rate_ci is not None and exp_rate_ci < len(row) else None
                        laeq_s = row[laeq_mean_ci].strip() if laeq_mean_ci is not None and laeq_mean_ci < len(row) else None
                        grade_s = row[grade_ci].strip() if grade_ci is not None and grade_ci < len(row) else ""

                        res_col = lex_ci if base_factor == "噪声" else wbgt_idx_ci
                        raw_res = row[res_col].strip() if res_col is not None and res_col < len(row) else ""
                        v_num = _num(raw_res)
                        if v_num is None:
                            continue

                        if base_factor == "噪声":
                            lex_hdr = merged_sub_hdr[lex_ci] if lex_ci is not None else ""
                            metric_s = "LEX,W" if ("W" in lex_hdr.upper() and "8H" not in lex_hdr.upper()) else "LEX,8h"
                            unit_s = "dB(A)"
                        elif base_factor == "高温":
                            metric_s = f"WBGT({grade_s})" if grade_s else "WBGT"
                            unit_s = "℃"
                        else:
                            metric_s = "C-TWA"
                            unit_s = "mg/m³"

                        det_records.append(
                            MonitoringRecord(
                                record_id=f"SIM_DET_{len(det_records)+1:03d}",
                                workshop_or_area=wk_v,
                                sampling_point=sp_full,
                                post_name=post_v,
                                sampling_date=dt_s or None,
                                factor_name_raw=base_factor,
                                exposure_hours_per_day=exp_h if (exp_h is not None and 0 <= exp_h <= 24) else None,
                                exposure_time_rate_pct=(
                                    exp_rate if (exp_rate is not None and 0 <= exp_rate <= 100) else None
                                ),
                                laeq_text=laeq_s if laeq_s not in ("", "/", "-", "—") else None,
                                metric_type=metric_s,
                                raw_result_text=raw_res,
                                numeric_max=v_num,
                                unit=unit_s,
                                source_judgment=None,  # 严格置空防泄露！
                                sources=[mk_src(tb, ri, f"{wk_v}/{post_v} {loc_s} {base_factor}:{raw_res}")],
                            )
                        )
                else:
                    dh_norm = [re.sub(r"\s+", "", h) for h in tb.headers]
                    item_ci = next((i for i, h in enumerate(dh_norm) if "检测项目" in h or "危害因素" in h), None)
                    res_ci = next(
                        (
                            i
                            for i, h in enumerate(dh_norm)
                            if any(k in h for k in ("CTWA", "C-TWA", "LEX,8h", "LEX，8h", "LEX,W", "WBGT", "检测结果"))
                            and "限值" not in h
                        ),
                        None,
                    )
                    has_seq = bool(dh_norm and "序号" in dh_norm[0])
                    for ri, row in enumerate(tb.data_rows):
                        non_empty = [c for c in row if c]
                        if len(non_empty) < 3 or any(
                            skip in row[0] for skip in ("检测项目", "检测依据", "仪器", "气象", "生产情况", "车间", "序号", "测量时间")
                        ):
                            continue
                        cand_factor = (
                            row[item_ci].strip()
                            if item_ci is not None and item_ci < len(row) and row[item_ci].strip()
                            else ""
                        )
                        if (
                            not cand_factor
                            or base_factor in ("噪声", "高温")
                            or re.match(r"^\d{4}[-/.年]\d{1,2}", cand_factor)
                            or re.fullmatch(r"[\d/\s:.,+-]+", cand_factor)
                        ):
                            factor_nm = base_factor
                        else:
                            factor_nm = cand_factor
                        unit_s = "dB(A)" if "噪声" in factor_nm else ("℃" if "高温" in factor_nm else "mg/m³")
                        metric_s = "LEX,8h" if "噪声" in factor_nm else ("WBGT" if "高温" in factor_nm else "C-TWA")
                        if res_ci is not None and res_ci < len(row) and row[res_ci].strip() not in ("", "/", "-", "—"):
                            raw_txt = row[res_ci].strip()
                            below_lod = "<" in raw_txt or "＜" in raw_txt or "ND" in raw_txt.upper()
                            v_parsed = _num(raw_txt)
                            if v_parsed is not None:
                                wk_v = row[1] if has_seq and len(row) > 1 else row[0]
                                sp_v = row[2] if has_seq and len(row) > 2 else (row[1] if len(row) > 1 else None)
                                det_records.append(
                                    MonitoringRecord(
                                        record_id=f"SIM_DET_{len(det_records)+1:03d}",
                                        workshop_or_area=wk_v,
                                        sampling_point=sp_v,
                                        post_name=wk_v,
                                        factor_name_raw=factor_nm,
                                        metric_type=metric_s,
                                        raw_result_text=raw_txt,
                                        numeric_max=v_parsed,
                                        is_below_lod=below_lod,
                                        unit=unit_s,
                                        source_judgment=None,  # 严格置空防泄露！
                                        sources=[mk_src(tb, ri, f"{factor_nm}:{raw_txt}")],
                                    )
                                )
                                continue
                        # 兼容无明确单列结果表头的多测次数值行（忽略末尾判定列，且绝不把日期当车间！）
                        nums = []
                        for c in row[2:-1]:
                            v = _num(c)
                            if v is not None and 15.0 <= v <= 130.0:
                                nums.append(v)
                        if nums:
                            first_is_date = bool(re.match(r"^\d{4}[-/.年]\d{1,2}", (row[0] or "").strip()))
                            wk_fb = (row[1] if first_is_date and len(row) > 1 else row[0]) or "类比生产车间"
                            sp_fb = (row[2] if first_is_date and len(row) > 2 else (row[1] if len(row) > 1 else None))
                            det_records.append(
                                MonitoringRecord(
                                    record_id=f"SIM_DET_{len(det_records)+1:03d}",
                                    workshop_or_area=wk_fb,
                                    sampling_point=sp_fb,
                                    post_name=wk_fb.split("/")[-1] if "/" in wk_fb else wk_fb,
                                    sampling_date=row[0].strip() if first_is_date else None,
                                    factor_name_raw=factor_nm,
                                    metric_type=metric_s,
                                    raw_result_text=str(nums[-1]),
                                    numeric_max=nums[-1],
                                    unit=unit_s,
                                    source_judgment=None,  # 严格置空防泄露！
                                    sources=[mk_src(tb, ri, f"{factor_nm}:{nums[-1]}")],
                                )
                            )

            # [客观输入 8] 类比体检情况表
            elif "体检情况" in cap and not exam_summaries:
                for ri, row in enumerate(tb.data_rows):
                    cnt = int(_num(row[1]) or 0) if len(row) > 1 else 0
                    if cnt > 0:
                        exam_summaries.append(
                            HealthExamSummary(
                                exam_id="SIM_EXAM_1",
                                role=DatasetRole.ANALOGOUS_PROJECT,
                                exam_year_or_date=row[0],
                                total_examined=cnt,
                                sources=[mk_src(tb, ri, f"{row[0]} 体检 {cnt} 人")],
                            )
                        )

            # [客观输入 9] 拟配备 PPE / 应急物资 / 辅助用室设置
            elif ("个人防护用品配备" in cap and "类比" not in cap) and not ppes:
                for ri, row in enumerate(tb.data_rows):
                    if "序号" in tb.headers[0] and len(row) >= 4:
                        ppes.append(
                            PPEConfig(
                                workshop_or_post="生产车间作业岗",
                                item_name=row[1],
                                model_or_spec=row[2],
                                issue_quantity_and_cycle=row[3],
                                sources=[mk_src(tb, ri, row[1])],
                            )
                        )
                    elif len(row) >= 4:
                        ppes.append(
                            PPEConfig(
                                workshop_or_post=row[0],
                                target_hazards=[row[1]],
                                item_name=row[2],
                                issue_quantity_and_cycle=row[3],
                                sources=[mk_src(tb, ri, f"{row[0]}:{row[2]}")],
                            )
                        )
            elif ("应急防护装备" in cap or "急救箱配置" in cap) and "类比" not in cap and "类比" not in (tb.section_heading or ""):
                em_cat = "急救药箱物资" if "急救箱" in cap else "应急救援装备"
                eh_norm = [re.sub(r"\s+", "", h) for h in tb.headers]
                has_em_seq = bool(eh_norm and "序号" in eh_norm[0])
                nm_ci = next((i for i, h in enumerate(eh_norm) if "名称" in h), 1 if has_em_seq and len(eh_norm) > 1 else 0)
                qty_ci = next(
                    (i for i, h in enumerate(eh_norm) if "数量" in h),
                    3 if has_em_seq and len(eh_norm) > 3 else (1 if len(eh_norm) > 1 else None),
                )
                spec_ci = next((i for i, h in enumerate(eh_norm) if "规格" in h or "型号" in h), None)
                loc_ci = next((i for i, h in enumerate(eh_norm) if "位置" in h or "地点" in h), None)
                for ri, row in enumerate(tb.data_rows):
                    nm = row[nm_ci].strip() if nm_ci < len(row) and row[nm_ci] else ""
                    nk = _norm_key(nm)
                    if not nm or nm in ("名称", "药品名称", "应急救援器材名称") or nk in seen_emergency_keys:
                        continue
                    seen_emergency_keys.add(nk)
                    q_raw = row[qty_ci].strip() if qty_ci is not None and qty_ci < len(row) and row[qty_ci] else None
                    if q_raw:
                        q_raw = re.sub(r"^I(?=[瓶支袋盒卷套个])", "1", q_raw)
                        if "有效期" in q_raw:
                            q_raw = None
                    spec_v = row[spec_ci].strip() if spec_ci is not None and spec_ci < len(row) and row[spec_ci] else None
                    loc_v = row[loc_ci].strip() if loc_ci is not None and loc_ci < len(row) and row[loc_ci] else None
                    emergencies.append(
                        EmergencyConfig(
                            category=em_cat,
                            item_name=nm,
                            specification_or_medium=spec_v if spec_v not in ("", "/", "-", "—") else None,
                            quantity=q_raw,
                            location=loc_v if loc_v not in ("", "/", "-", "—") else None,
                            change_kind=AssetChangeKind.NEWLY_BUILT if nature == ProjectNature.NEW else AssetChangeKind.RELIED_EXISTING,
                            sources=[mk_src(tb, ri, nm)],
                        )
                    )
            elif "辅助用室设置情况" in cap:
                aux_rows_rc: list[tuple[int, list[str]]] = []
                clean_aux_hdrs = list(tb.headers)
                if tb.headers and any(":" in h for h in tb.headers) and any(
                    k in " ".join(tb.headers) for k in ("更衣室", "浴室", "盥洗室", "厕所", "休息室")
                ):
                    aux_rows_rc.append((-1, [h.split(":", 1)[1].strip() if ":" in h else "" for h in tb.headers]))
                    clean_aux_hdrs = [h.split(":", 1)[0].strip() for h in tb.headers]
                aux_rows_rc.extend((ri, r) for ri, r in enumerate(tb.data_rows))

                ah_clean = [re.sub(r"\s+", "", h) for h in clean_aux_hdrs]
                loc_aux_ci = next((i for i, h in enumerate(ah_clean) if "位置" in h or "地点" in h), 2)
                qty_aux_ci = next((i for i, h in enumerate(ah_clean) if "数量" in h), None)
                cfg_aux_ci = next((i for i, h in enumerate(ah_clean) if "配置" in h or "情况" in h or "说明" in h), len(ah_clean) - 1)

                for ri, row in aux_rows_rc:
                    r_type = row[1].strip() if len(row) > 1 and row[1] else (row[0].strip() if row else "")
                    if r_type and "辅助用室" not in r_type and r_type not in ("类别", "名称"):
                        q_part = row[qty_aux_ci].strip() if qty_aux_ci is not None and qty_aux_ci < len(row) else ""
                        cfg_part = row[cfg_aux_ci].strip() if cfg_aux_ci is not None and cfg_aux_ci < len(row) else ""
                        if q_part and cfg_part and q_part != cfg_part:
                            cap_qty_s = f"{q_part}处（{cfg_part}）" if q_part.isdigit() else f"{q_part}（{cfg_part}）"
                        else:
                            cap_qty_s = cfg_part or q_part or None
                        aux_rooms.append(
                            AuxiliaryFacility(
                                workshop_or_zone="拟建厂房" if nature == ProjectNature.NEW else "现有厂区",
                                room_type=r_type,
                                location_and_layout=row[loc_aux_ci].strip() if loc_aux_ci < len(row) else None,
                                capacity_or_quantity=cap_qty_s,
                                change_kind=(
                                    AssetChangeKind.NEWLY_BUILT
                                    if nature == ProjectNature.NEW
                                    else AssetChangeKind.RELIED_EXISTING
                                ),
                                sources=[mk_src(tb, max(0, ri), r_type)],
                            )
                        )

        # 3. 通用深层抽取：多产线/反应机理与温压副产物、真实设备温压回填、公辅工程、防护设施及风量余量核算、厂界四至
        primary_prod_nm = products[0].name if products else ""
        default_ln_nm = f"{primary_prod_nm}生产工艺线" if primary_prod_nm else "拟建主体生产线"
        proc_lines: list[ProcessLine] = extract_process_lines_from_docx_sections(
            sections,
            lambda snip="": mk_src(snip=snip),
            line_id_prefix="SIM_LINE",
            unit_id="U01_MAIN",
            default_line_name=default_ln_nm,
        )
        equipment = enrich_equipment_conditions_from_process(equipment, proc_lines)
        construction_mode_summary = _extract_construction_mode_from_paras(paras, nature)
        prot_facs, relied_margins, vent_fan_summary = _extract_protection_and_margins_from_docx(
            paras, tables, nature, mk_src
        )

        utilities: list[PublicUtilityItem] = extract_public_utilities_universal(
            tables,
            sections,
            mk_src,
            project_nature=nature,
            id_prefix="SIM_UTIL",
            strip_eval_verdicts=True,
        )

        heading_para_pairs = [(sec.heading, p) for sec in sections for p in sec.paragraphs]
        extract_site_four_sides_and_spatial_layout(
            site_env,
            tables,
            heading_para_pairs,
            mk_src,
            strip_eval_verdicts=True,
        )

        # 3.2 改扩建依托现有车间洗眼器/呼吸器与辅助用室正文兜底，以及厂区未设员工浴室客观缺口识别
        if nature.requires_existing_plant:
            has_non_med_emerg = any(e.category != "急救药箱物资" for e in emergencies)
            if not has_non_med_emerg:
                eyewash_slot = next((v for k, v in analog_emerg_agg.items() if "洗眼" in k), None)
                ew_cnt = int(eyewash_slot["count"]) if eyewash_slot and int(eyewash_slot["count"]) > 0 else 0
                scba_slot = next((v for k, v in analog_emerg_agg.items() if "呼吸器" in k or "SCBA" in k.upper()), None)
                scba_cnt = int(scba_slot["count"]) if scba_slot and int(scba_slot["count"]) > 0 else 0
                for sec in sections:
                    if "类比" in sec.heading:
                        continue
                    if "应急" in sec.heading:
                        sec_txt = " ".join(sec.paragraphs)
                        if "冲淋洗眼器" in sec_txt and "洗眼器" not in seen_emergency_keys:
                            seen_emergency_keys.add("洗眼器")
                            q_ew = f"依托现有车间配置（现有厂区实配{ew_cnt}台）" if ew_cnt else "依托现有车间配置"
                            emergencies.append(
                                EmergencyConfig(
                                    category="冲淋洗眼器",
                                    item_name="冲淋洗眼器",
                                    location="生产车间及腐蚀性/化学品作业点（服务半径≤15m）",
                                    quantity=q_ew,
                                    change_kind=AssetChangeKind.RELIED_EXISTING,
                                    sources=[mk_src(snip="依托现有车间设置的冲淋洗眼器")],
                                )
                            )
                        if ("正压式呼吸器" in sec_txt or "空气呼吸器" in sec_txt) and "正压式空气呼吸器" not in seen_emergency_keys:
                            seen_emergency_keys.add("正压式空气呼吸器")
                            q_scba = f"依托现有配置（控制室/应急柜实配{scba_cnt}套）" if scba_cnt else "依托现有应急救援柜配置"
                            emergencies.append(
                                EmergencyConfig(
                                    category="应急救援装备",
                                    item_name="正压式空气呼吸器(SCBA)",
                                    location="生产车间应急救援柜/控制室",
                                    quantity=q_scba,
                                    change_kind=AssetChangeKind.RELIED_EXISTING,
                                    sources=[mk_src(snip="生产车间应急救援柜配置正压式呼吸器、防毒面具等")],
                                )
                            )

        existing_aux_summary: str | None = None
        auxiliary_rooms_note: str | None = None
        hygiene_grade_m = re.search(r"车间卫生特征等级按\s*([1234一二三四]\s*级)\s*评定|职业卫生防护等级为\s*([1234一二三四]\s*级)", full_blob)
        hygiene_grade_str = re.sub(r"\s+", "", hygiene_grade_m.group(1) or hygiene_grade_m.group(2)) if hygiene_grade_m else None

        if not aux_rooms:
            aux_sec_paras: list[str] = []
            for sec in sections:
                if "辅助用室" in sec.heading and "类比" not in sec.heading:
                    aux_sec_paras.extend(sec.paragraphs)
            sec_blob_aux = " ".join(aux_sec_paras)
            if sec_blob_aux and any(k in sec_blob_aux for k in ("现有企业设置", "依托现有")):
                locker_m = re.search(r"更衣柜[^。；]*?每人设置\s*\d+\s*个", sec_blob_aux)
                locker_note = locker_m.group(0) if locker_m else "按定员配置更衣柜"
                found_rooms: list[str] = []
                for r_kw, r_cap in (
                    ("浴室", "依托现有企业已设员工浴室"),
                    ("更衣室", f"依托现有更衣室（{locker_note}）"),
                    ("盥洗室", "依托现有车间盥洗室"),
                    ("休息室", "依托现有休息室"),
                    ("厕所", "依托现有卫生间/厕所"),
                    ("食堂", "依托现有就餐食堂"),
                ):
                    if r_kw in sec_blob_aux or (r_kw == "厕所" and "卫生间" in sec_blob_aux):
                        found_rooms.append(r_kw)
                        aux_rooms.append(
                            AuxiliaryFacility(
                                workshop_or_zone="依托现有厂区",
                                hygiene_feature_grade=hygiene_grade_str,
                                room_type=r_kw,
                                location_and_layout="现有厂区综合楼及生产车间辅助区",
                                capacity_or_quantity=r_cap,
                                change_kind=AssetChangeKind.RELIED_EXISTING,
                                sources=[mk_src(snip=sec_blob_aux[:160])],
                            )
                        )
                if found_rooms:
                    existing_aux_summary = (
                        f"本项目卫生辅助用室依托现有企业已建{'、'.join(found_rooms)}"
                        + (f"（{locker_note}）" if locker_m else "")
                    )

        has_bath = any("浴室" in a.room_type for a in aux_rooms)
        if not has_bath and any(("设置员工浴室" in p or "未设置浴室" in p or "未设浴室" in p) for p in paras):
            auxiliary_rooms_note = (
                f"厂区当前辅助用室配置（{'、'.join(a.room_type for a in aux_rooms) or '更衣室、厕所、休息室'}）"
                f"暂未设置员工浴室"
                + (f"（车间卫生特征{hygiene_grade_str}）" if hygiene_grade_str else "")
                + "，需在厂区内增设员工浴室"
            )
        elif existing_aux_summary:
            auxiliary_rooms_note = existing_aux_summary

        # 3.5 若原稿无独立『本项目岗位定员表』（仅正文声明总定员且在工程分析列出真实生产岗位），按客观岗位名回填且严禁泄露危害因素！
        if not posts and fallback_post_candidates:
            total_to_assign = declared_hc_val or len(fallback_post_candidates)
            q, rem = divmod(total_to_assign, len(fallback_post_candidates))
            sh_label = work_shifts[0].name if work_shifts else None
            for idx_p, (wk_nm, p_nm, p_src) in enumerate(fallback_post_candidates):
                hc_p = q + (1 if idx_p < rem else 0)
                posts.append(
                    WorkforcePost(
                        post_id=f"POST_{idx_p+1:02d}",
                        unit_id="U01_MAIN",
                        department_or_workshop=wk_nm,
                        post_name=p_nm,
                        headcount_total=hc_p,
                        shift_name=sh_label,
                        work_locations=[wk_nm],
                        operation_mode=f"设备操作（核定全车间总定员{total_to_assign}人，按岗位均分示意）",
                        sources=[p_src],
                    )
                )

        main_bld_names = [b.name for b in buildings if b.functional_zone == "生产区"][:6]
        aux_bld_names = [b.name for b in buildings if b.functional_zone != "生产区"][:6]
        units = [
            EvaluationUnit(
                unit_id="U01_MAIN",
                seq_no=1,
                name="主体生产车间单元",
                unit_category="主体生产单元",
                included_buildings=main_bld_names,
            ),
            EvaluationUnit(
                unit_id="U02_AUX",
                seq_no=2,
                name="仓储及公用辅助单元",
                unit_category="公用辅助单元",
                included_buildings=aux_bld_names,
            ),
        ]
        if not equipment and not posts:
            units[0].included_subsystems = ["主体生产装置"]
        units[1].included_subsystems = (
            [u.system_type for u in utilities]
            if utilities
            else ["原料及成品仓储、供配电、空压冷却"]
        )

        sum_hc = sum(p.headcount_total for p in posts)
        if declared_hc_tv.is_present:
            hc_traced = declared_hc_tv
        elif sum_hc > 0:
            hc_traced = TracedValue.derived(sum_hc, f"岗位表汇总={sum_hc}", unit="人", sources=[mk_src(snip="岗位定员汇总")])
        else:
            hc_traced = TracedValue.pending(unit="人")

        # 4. 改扩建项目：提取现有企业成立时间、管理机构/专职人员、现行管理制度、历史三同时时间线、辅助用室及风量余量核算
        existing_plant: ExistingPlantState | None = None
        if nature.requires_existing_plant:
            m_est = re.search(r"成立于\s*(\d{4}\s*年\s*\d{1,2}\s*月)", full_blob)
            est_yr = re.sub(r"\s+", "", m_est.group(1)) if m_est else None
            org_nm, staff_cnt_tv, mgmt_rules = _extract_existing_management_rules(paras, tables, mk_src)

            # 提取真实历史『三同时』及现状评价履行时间线段落（严格跳过『5.1.4 职业卫生“三同时”』等章节号或法规条文！）
            three_sim_timeline: list[str] = []
            for p in paras:
                p_str = p.strip()
                if re.match(r"^\d+(?:\.\d+)+", p_str) or len(p_str) < 20:
                    continue
                if re.search(r"于\s*\d{4}\s*年\s*\d{1,2}\s*月\s*(?:完成|委托|取得|通过)", p_str) and any(
                    k in p_str for k in ("预评价", "设计专篇", "控制效果评价", "现状评价", "竣工验收")
                ):
                    if p_str not in three_sim_timeline:
                        three_sim_timeline.append(p_str)
            three_sim_joined = "；".join(three_sim_timeline)[:650] if three_sim_timeline else None

            existing_plant = ExistingPlantState(
                established_year=est_yr,
                existing_products_summary=existing_products_summary or "依托现有厂房及公用工程实施扩建/技改",
                management_org_name=org_nm,
                dedicated_staff_count=staff_cnt_tv,
                management_rules=mgmt_rules,
                three_simultaneities_history=three_sim_joined,
                construction_mode_summary=construction_mode_summary,
                relied_capacity_margins=relied_margins,
                auxiliary_rooms_summary=existing_aux_summary,
                sources=[mk_src(snip=(existing_products_summary or "现有工程概况")[:180])],
            )

        # 5. 类比工作日写实表行整合、类比特征危害/应急与车间实配风机整合、及正文类比检测达标摘要提取
        analog_det_summary: str | None = None
        analog_det_factors: str | None = None
        for p in paras:
            if not analog_det_factors and "类比检测" in p:
                m_fac = re.search(r"主要职业病危害因素为[：:]\s*([^。]+)", p)
                if m_fac:
                    analog_det_factors = m_fac.group(1).strip()
            if "类比项目" in p and any(k in p for k in ("符合", "均未超过", "均低于", "合格")) and any(k in p for k in ("GBZ", "限值")):
                analog_det_summary = p.strip()
        if not analog_det_summary:
            for sec in sections:
                if "类比" in sec.heading and ("检测" in sec.heading or "监测" in sec.heading):
                    for p in sec.paragraphs:
                        if any(k in p for k in ("符合", "均未超过", "均低于", "合格")) and any(k in p for k in ("GBZ", "限值", "要求", "标准")):
                            analog_det_summary = p.strip()
                            break

        if analog_bench is not None:
            ab_updates: dict[str, object] = {}
            if analog_test_dates and not analog_bench.testing_date:
                ab_updates["testing_date"] = "；".join(analog_test_dates)

            # 组装 9 列规范类比工作日写实表行：[序号, 车间/区域, 岗位/工种, 人数, 班制, 作业内容与方式, 接触危害因素, 接触时间/频次, 体力劳动强度]
            if analog_survey_rows_raw:
                fb_shift = ""
                if analog_bench.workforce_and_shifts:
                    m_ash = re.search(r"([^；;，,]*?(?:班|倒)[^；;，,]*)", analog_bench.workforce_and_shifts)
                    if m_ash:
                        fb_shift = m_ash.group(1).strip()
                formatted_survey: list[list[str]] = []
                for s_idx, sr in enumerate(analog_survey_rows_raw, start=1):
                    raw_cnt_base = sr["content"].split("（", 1)[0].strip()
                    if sr["haz"] in ("/", "-", "—", "无"):
                        hz_resolved = "/"
                    else:
                        hz_resolved = (
                            sr["haz"]
                            or analog_post_haz_map.get(f"{sr['wk']}|{sr['post']}|{raw_cnt_base}")
                            or analog_post_haz_map.get(f"{sr['wk']}|{sr['post']}")
                            or analog_post_haz_map.get(sr["post"])
                            or analog_det_factors
                            or analog_bench.analogous_hazards_text
                            or "—"
                        )
                    formatted_survey.append(
                        [
                            str(s_idx),
                            sr["wk"],
                            sr["post"],
                            sr["hc"],
                            sr["shift"] or fb_shift or "—",
                            sr["content"],
                            hz_resolved,
                            sr["time"],
                            sr["grade"],
                        ]
                    )
                ab_updates["workday_survey_rows"] = formatted_survey

            # 汇总类比企业自身特征危害因素（保留热裂解甲醛/氨或有机溶剂/异氰酸酯及实测情况）
            haz_summary_bits: list[str] = []
            if analog_bench.analogous_hazards_text:
                haz_summary_bits.append(f"可比性表识别：{analog_bench.analogous_hazards_text}")
            if analog_haz_rows:
                haz_summary_bits.append("分岗位危害分布：" + "；".join(analog_haz_rows[:8]))
            if analog_det_factors and analog_det_factors not in " ".join(haz_summary_bits):
                haz_summary_bits.append(f"类比受检因子：{analog_det_factors}")
            if haz_summary_bits:
                ab_updates["analogous_hazards_text"] = "｜".join(haz_summary_bits)[:900]

            # 汇总类比企业应急救援台账（洗眼器总台数/SCBA套数/报警器）与车间实配机械通风风机风量
            em_vent_bits: list[str] = []
            if analog_emerg_agg:
                em_items_fmt: list[str] = []
                for nm_k, slot_v in analog_emerg_agg.items():
                    cnt_i = int(slot_v["count"])
                    u_s = str(slot_v["unit"] or "台")
                    locs_l = list(slot_v["locs"]) if isinstance(slot_v["locs"], list) else []
                    rq_l = list(slot_v["raw_qtys"]) if isinstance(slot_v["raw_qtys"], list) else []
                    if cnt_i > 0:
                        loc_tail = f"（{'、'.join(locs_l[:6])}{'等' if len(locs_l) > 6 else ''}）" if locs_l else ""
                        em_items_fmt.append(f"{nm_k}共{cnt_i}{u_s}{loc_tail}")
                    elif rq_l:
                        em_items_fmt.append(f"{nm_k}（{'；'.join(rq_l[:3])}{'等' if len(rq_l) > 3 else ''}）")
                if em_items_fmt:
                    em_str = "、".join(em_items_fmt)
                    em_vent_bits.append(f"类比企业应急设施配置：{em_str}")
                    if not analog_bench.emergency_facilities_summary:
                        ab_updates["emergency_facilities_summary"] = em_str[:400]
            if vent_fan_summary and nature.requires_existing_plant:
                em_vent_bits.append(f"车间实配通风风机：{vent_fan_summary}")
            if em_vent_bits:
                ab_updates["emergency_and_vent_summary"] = "；".join(em_vent_bits)[:700]

            if existing_plant and existing_plant.management_rules and not analog_bench.occupational_mgmt_summary:
                ab_updates["occupational_mgmt_summary"] = (
                    f"{existing_plant.management_org_name or '职业卫生管理机构'}，"
                    f"已建立现行职业卫生管理制度 {len(existing_plant.management_rules)} 项"
                )
            if analog_det_summary or analog_det_factors:
                note_parts = []
                if analog_det_factors:
                    note_parts.append(f"受检相似危害因素：{analog_det_factors}")
                if analog_det_summary:
                    note_parts.append(analog_det_summary[:180])
                summary_str = "；".join(note_parts)
                if not analog_bench.testing_report_code:
                    ab_updates["testing_report_code"] = summary_str[:220]
                ab_sources = list(analog_bench.sources)
                ab_sources.append(mk_src(snip=summary_str[:180]))
                ab_updates["sources"] = ab_sources
            if ab_updates:
                analog_bench = analog_bench.model_copy(update=ab_updates)

        monitoring_datasets: list[MonitoringDataset] = []
        if det_records:
            monitoring_datasets.append(
                MonitoringDataset(
                    dataset_id="SIM_DS_ANALOG",
                    role=DatasetRole.ANALOGOUS_PROJECT,
                    title="类比项目客观检测记录（已剥离原报告判定结论）",
                    test_dates="；".join(analog_test_dates) if analog_test_dates else None,
                    records=det_records,
                    sources=[det_records[0].sources[0]],
                )
            )
        elif analog_det_summary or analog_det_factors:
            summary_title = (
                f"类比检测达标摘要（附件另附；受检因子：{analog_det_factors or '详见正文'}；"
                f"{(analog_det_summary or '')[:120]}）"
            )
            monitoring_datasets.append(
                MonitoringDataset(
                    dataset_id="SIM_DS_ANALOG_PROSE",
                    role=DatasetRole.ANALOGOUS_PROJECT,
                    title=summary_title,
                    records=[],
                    sources=[mk_src(snip=f"{analog_det_factors or ''} {analog_det_summary or ''}"[:180])],
                )
            )

        graph = bind_graph_topology_and_scope(CanonicalProjectGraph(
            project_id=project_id,
            project_title=TracedValue.verified(proj_title, mk_src(snip=proj_title)),
            project_nature=nature,
            approval_doc_code=app_code,
            total_investment_wan=inv_wan,
            ehs_investment_wan=ehs_inv_wan,
            project_headcount_total=hc_traced,
            enterprise=EnterpriseProfile(
                company_name=TracedValue.verified(company, mk_src(snip=company)),
                plant_location=plant_loc,
                industry_code=ind_code_tv,
                industry_name=ind_name_tv,
                risk_level=risk_tv,
                construction_mode_summary=construction_mode_summary,
                auxiliary_rooms_note=auxiliary_rooms_note,
                existing_plant=existing_plant,
            ),
            site_env=site_env,
            evaluation_units=units,
            products=products,
            buildings=buildings,
            process_lines=proc_lines,
            equipment=[eq.model_copy(update={"unit_id": "U01_MAIN"}) for eq in equipment],
            materials=materials,
            utilities=utilities,
            work_shifts=work_shifts,
            workforce_posts=posts,
            protection_facilities=prot_facs,
            ppe_configs=ppes,
            emergency_configs=emergencies,
            auxiliary_facilities=aux_rooms,
            analogous_benchmark=analog_bench,
            monitoring_datasets=monitoring_datasets,
            health_exams=exam_summaries,
            source_documents=[manifest],
        ))

        ground_truth = ReverseGroundTruth(
            source_report_file=doc_name,
            human_units=gt_units,
            human_identified_hazards=sorted(gt_hazards),
            human_ccp_items=gt_ccps,
            human_compliance_verdicts=gt_verdicts,
            total_paragraphs=len(paras),
            total_tables=len(tables),
        )
        return graph, ground_truth
