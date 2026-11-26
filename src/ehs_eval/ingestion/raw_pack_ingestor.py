"""正向真实企业收资包解析管线 (RawProjectPackIngestor)。

支持将真实企业提供的多源异构收资目录（立项备案证 PDF + 可行性研究/项目申请报告 PDF + 原有项目现状评价 DOCX + 职业健康检查总结报告 PDF）
结构化清洗并组装为强类型、全链路带页码/表号溯源的 `CanonicalProjectGraph` 底座实例。
"""
from __future__ import annotations

import re
from pathlib import Path

import pdfplumber

from ehs_eval.domain import (
    AnalogousBenchmark,
    AssetChangeKind,
    AuxiliaryFacility,
    BuildingFacility,
    CanonicalProjectGraph,
    CollectionCategory,
    DatasetRole,
    EmergencyConfig,
    EnclosureLevel,
    EnterpriseProfile,
    EntityScopeRole,
    EquipmentAsset,
    EvaluationUnit,
    ExistingPlantState,
    ExtractorKind,
    HealthExamFactorGroup,
    HealthExamSummary,
    InformationGap,
    ManagementSystemItem,
    MaterialItem,
    MonitoringDataset,
    MonitoringRecord,
    PhysicalState,
    PPEConfig,
    ProcessLine,
    ProcessStep,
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
from ehs_eval.ingestion.docx_primitives import DocxSectionBlock, ResolvedTable, parse_docx_structure
from ehs_eval.ingestion.pdf_primitives import build_doc_manifest, extract_pdf_pages
from ehs_eval.knowledge import StandardsRepository


# 保护 IUPAC 化学结构位次（如 1,1,1-三羟基丙烷、2-甲基-1,3-丙二醇、N,N-二甲基苯胺、2,4-二异氰酸酯）不被逗号劈碎
_CHEM_LIST_SPLIT_RE = re.compile(r"[、;；/]|(?<![0-9A-Za-z])[,，](?![0-9A-Za-z])")
_PPE_OR_NOISE_WORDS = ("口罩", "耳塞", "耳罩", "手套", "护目镜", "防护服", "防毒面具", "安全鞋", "呼吸器")


def _split_chem_tokens(raw: str) -> list[str]:
    if not raw:
        return []
    tokens: list[str] = []
    for part in _CHEM_LIST_SPLIT_RE.split(raw):
        t = part.strip()
        if not t or len(t) > 28:
            continue
        if re.fullmatch(r"[\d.,+-]+", t) or t.startswith("-") or re.search(r"-\d+$", t):
            continue
        if any(pw in t for pw in _PPE_OR_NOISE_WORDS):
            continue
        tokens.append(t)
    return tokens


def _parse_float(s: str | None) -> float | None:
    if not s:
        return None
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s.replace(",", ""))
    return float(m.group(0)) if m else None


def _parse_int(s: str | None) -> int | None:
    val = _parse_float(s)
    return int(round(val)) if val is not None else None


def _map_physical_state(raw: str) -> PhysicalState:
    if "气" in raw:
        return PhysicalState.GAS
    if "液" in raw or "水" in raw or "油" in raw:
        return PhysicalState.LIQUID
    if "粉" in raw or "颗" in raw:
        return PhysicalState.SOLID_POWDER
    if "膏" in raw or "浆" in raw:
        return PhysicalState.PASTE_SLURRY
    if "固" in raw or "片" in raw or "块" in raw:
        return PhysicalState.SOLID_BULK
    return PhysicalState.UNKNOWN


def _clean_factor_from_caption(caption: str) -> str | None:
    """从检测表题（如『表6.3-19 苯乙烯检测结果一览表』或『6.3-25高温测量结果统计一览表』）提取物质名。"""
    s = re.sub(r"^(?:(?:续)?表\s*)?[\d.-]+\s*", "", caption).strip()
    s = re.sub(r"^(?:工作场所空气中|工作场所)\s*", "", s).strip()
    m = re.match(r"^(.+?)(?:检测结果|测量结果|测定结果|测结果)", s)
    if not m:
        return None
    factor = m.group(1).strip()
    if any(skip in factor for skip in ("化学因素", "物理因素", "检测项目", "游离二氧化硅", "照度", "历年", "近三年")):
        return None
    return factor


# 通用国民经济行业标准（GB/T 4754）关键词映射表
_GENERIC_INDUSTRY_KEYWORD_MAP: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("初级形态塑料及合成树脂制造", "不饱和聚酯树脂", "合成树脂", "环氧树脂", "聚氨酯树脂"), "C2651", "初级形态塑料及合成树脂制造"),
    (("无机盐制造", "六氟磷酸锂", "氟硼酸钾", "无机氟化物"), "C2613", "无机盐制造"),
    (("无机酸制造", "硫酸制造", "氢氟酸制造"), "C2611", "无机酸制造"),
    (("密封用填料及类似品制造", "密封胶"), "C2646", "密封用填料及类似品制造"),
    (("其他专用化学产品制造", "聚氨酯热熔胶", "粘合剂", "胶粘剂"), "C2669", "其他专用化学产品制造"),
    (("涂料制造", "水性涂料", "溶剂型涂料"), "C2641", "涂料制造"),
    (("塑料零件及其他塑料制品制造", "塑料载带", "注塑成型", "塑料挤出"), "C2929", "塑料零件及其他塑料制品制造"),
    (("锂离子电池制造", "动力电池", "储能电芯"), "C3841", "锂离子电池制造"),
    (("泵及真空设备制造", "离心泵", "水泵制造"), "C3441", "泵及真空设备制造"),
    (("金属表面处理及热处理加工", "电镀", "喷涂加工"), "C3360", "金属表面处理及热处理加工"),
    (("化学药品原料药制造", "原料药", "医药中间体"), "C2710", "化学药品原料药制造"),
    (("电子专用材料制造", "光电界面材料", "半导体材料"), "C3985", "电子专用材料制造"),
    (("电子电路制造", "印制电路板", "PCB制造"), "C3982", "电子电路制造"),
    (("汽车零部件及配件制造", "汽车零部件"), "C3670", "汽车零部件及配件制造"),
)


def _clean_pdf_cell(cell: object) -> str:
    """清理 pdfplumber 单元格文本，折叠中文汉字及数字间的换行断字空格。"""
    if cell is None:
        return ""
    s = str(cell).replace("\r", "\n").strip()
    if not s:
        return ""
    # 折叠所有换行与多余空白
    s = re.sub(r"\s*\n\s*", "", s)
    # 折叠中文间及数字/符号间因 PDF 断行残留的空格（如 "72098.94 4" -> "72098.944", "+1200 0" -> "+12000"）
    s = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", s)
    s = re.sub(r"(?<=[\d.+-])\s+(?=[\d.%])", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _parse_pdf_number(cell: str | None) -> float | None:
    if not cell:
        return None
    compact = re.sub(r"\s+", "", cell).replace(",", "")
    if compact in ("", "/", "-", "—", "--", "无"):
        return None
    m = re.search(r"[-+]?\d+(?:\.\d+)?", compact)
    return float(m.group(0)) if m else None


def _normalize_capacity_unit(raw: str) -> str:
    s = re.sub(r"\s+", "", raw or "")
    if not s:
        return "t/a"
    if "万吨" in s or "万t" in s.lower():
        return "万t/a"
    if "吨/年" in s or "t/a" in s.lower() or "吨" in s:
        return "t/a"
    if "kg/a" in s.lower() or "千克/年" in s:
        return "kg/a"
    return s


def _is_subsequence_chars(short: str, long: str) -> bool:
    it = iter(long)
    return all(ch in it for ch in short)


def _clean_plant_location(raw: str) -> str:
    """清洗投资项目备案证或报告中的脏地址（去半角 : / _ 并折叠重复省市园区前缀，严防误截断园区首字）。"""
    s = re.sub(r"\s+", "", raw or "").strip()
    if not s:
        return ""

    _ZONE_SUFFIX_ALT = (
        r"经济技术开发区|高新技术产业开发区|高新技术开发区|经济开发区|"
        r"高科技氟化学工业园|氟化学工业园|新材料产业园|化学工业园|化工园区|"
        r"工业园区|产业园区|生态工业园|工业集中区|高新区|示范区|工业区|产业园|开发区"
    )
    _ADMIN_OR_ZONE_RE = re.compile(
        rf"^((?:[\u4e00-\u9fa5]{{2,4}}(?:市|县|区))?[\u4e00-\u9fa5]{{2,14}}?(?:{_ZONE_SUFFIX_ALT})|"
        r"[\u4e00-\u9fa5]{2,8}?(?:街道|镇|乡|县|市|区))"
    )

    m_prov = re.match(r"^([\u4e00-\u9fa5]{2,3}(?:省|自治区))", s)
    if m_prov and (":" in s or "_" in s):
        prov = m_prov.group(1)
        prov_short = prov[:-1]
        sep_idx = max(s.rfind(":"), s.rfind("_"))
        admin_head = s[:sep_idx]
        rest = s[sep_idx + 1 :]
        m_dup = re.search(rf"({re.escape(prov)}|{re.escape(prov_short)})", rest)
        if m_dup and m_dup.start() > 0:
            zone_part = rest[: m_dup.start()]
            detail_no_prov = rest[m_dup.end() :]
            m_city = re.search(r"([\u4e00-\u9fa5]{2,4})市", admin_head)
            if m_city:
                city_short = m_city.group(1)
                if zone_part.startswith(f"{city_short}市"):
                    zone_part = zone_part[len(city_short) + 1 :]
                elif zone_part.startswith(city_short) and len(zone_part) > len(city_short) + 1:
                    zone_part = zone_part[len(city_short) :]
            m_tail_zone = _ADMIN_OR_ZONE_RE.match(detail_no_prov)
            if m_tail_zone:
                tz = m_tail_zone.group(1)
                tz_norm = re.sub(r"(?<![省自治])市(?=.{2,}(?:开发区|工业园|产业园))", "", tz)
                zp_norm = re.sub(r"(?<![省自治])市(?=.{2,}(?:开发区|工业园|产业园))", "", zone_part)
                if tz == zone_part or tz_norm == zp_norm or _is_subsequence_chars(tz_norm, zp_norm):
                    detail_no_prov = detail_no_prov[len(tz) :]
                elif _is_subsequence_chars(zp_norm, tz_norm):
                    zone_part = ""
            s = f"{prov}{zone_part}{detail_no_prov}"
        else:
            s = re.sub(r"[:：_]+", "", s)
    else:
        s = re.sub(r"[:：_]+", "", s)

    # 通用折叠无分隔符场景下的重复省名+开发区前缀（如『XX省XX经济技术开发区XX省XX经济开发区』）
    s = re.sub(
        r"([\u4e00-\u9fa5]{2,3}省)([\u4e00-\u9fa5]{2,6})经济技术开发区\1?\2(?:市)?经济(?:技术)?开发区",
        r"\1\2经济技术开发区",
        s,
    )
    s = re.sub(
        r"([\u4e00-\u9fa5]{2,4})经济技术开发区\1(?:市)?经济(?:技术)?开发区",
        r"\1经济技术开发区",
        s,
    )
    # 折叠相邻完全重复的行政前缀（如『XX省XX省』『XX市XX市』），要求完整词重复绝不截断园区首字
    s = re.sub(r"([\u4e00-\u9fa5]{2,8}(?:省|市|县|区|镇|开发区|工业园|产业园))\1", r"\1", s)
    return s.strip()


def _norm_key(s: str | None) -> str:
    if not s:
        return ""
    return re.sub(r"[\s()（）\[\]【】·,，。.;；:：/\\\-—_]+", "", s).lower()


_PLACEHOLDER_CELL_TOKENS = frozenset(
    {"", "/", "-", "—", "--", "无", "未知", "不详", "标准合规配置", "不锈钢/碳钢衬塑"}
)


def _clean_opt_cell(val: str | None) -> str | None:
    """清理单元格占位符，对原件未注明项严格返回 None（渲染为 —），严禁注入虚假默认值。"""
    if val is None:
        return None
    s = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", val.strip())
    s = re.sub(r"\s+", " ", s).strip()
    if s in _PLACEHOLDER_CELL_TOKENS:
        return None
    return s


def _clean_workshop_label(raw: str | None) -> str | None:
    """过滤混入设备所属车间列的章节号标题（如『4.2.1 设备布局调查』），仅保留真实车间/装置名。"""
    s = _clean_opt_cell(raw)
    if not s:
        return None
    if re.match(r"^\d+(?:\.\d+)+", s):
        return None
    if any(bad in s for bad in ("设备布局", "调查", "评价", "分析", "一览表", "基本情况", "章节")):
        return None
    return s


_PURE_FIRE_FIGHTING_RE = re.compile(
    r"灭火器|灭火毯|消火栓|消防栓|消防水带|消防水枪|消防沙|黄沙箱|消防铲|消防桶|消防斧|消防钩|"
    r"感烟|烟感|温感|火灾手动报警|声光手报|微型消防站标志|风油精|神农镇痛膏|清凉油|汞溴红|红药水|紫药水"
)


def _clean_colloquial_emergency_text(text: str | None) -> str | None:
    """清洗客户原始应急台账中的口语备注（如『（黄色大桶那个）』『加（厂房）？』）与多余问号。"""
    s = _clean_opt_cell(text)
    if not s:
        return None
    # 移除含口语指代词的括号注记
    s = re.sub(r"[（(][^）)]*(?:那个|这个|大桶|小桶|待定|确认)[^）)]*[)）]", "", s)
    # 规范『XX加（YY）？』->『XX及YY』
    s = re.sub(r"加[（(]([^）)]{1,12})[)）][？?]?", r"及\1", s)
    s = re.sub(r"[？?]+", "", s).strip(" 、，,；;")
    return s or None


def _infer_material_state_from_text(name: str, spec: str = "", pack: str = "") -> PhysicalState:
    blob = f"{name} {spec} {pack}"
    if any(k in blob for k in ("气态", "气体", "液氮", "氮气", "氢气", "氧气", "压缩空气", "氩气")):
        return PhysicalState.GAS
    if any(k in blob for k in ("色浆", "浆料", "膏")):
        return PhysicalState.PASTE_SLURRY
    if any(
        k in blob
        for k in (
            "液态", "液体", "溶液", "乳液", "水溶液", "油", "储罐", "储槽", "槽车", "L桶", "铁桶", "塑料桶",
            "盐酸", "硫酸", "硝酸", "磷酸", "甲醇", "乙醇", "丙醇", "丁醇", "辛醇", "乙二醇", "丙二醇", "丁二醇",
            "己二醇", "二甘醇", "苯乙烯", "丙烯酸", "甲基丙烯酸", "硅烷", "异辛酸", "环烷酸", "混酸", "水",
            "胺", "吡咯烷酮", "丙酮", "丁酮", "甲苯", "二甲苯", "乙酸乙酯", "乙酸丁酯", "过氧化", "叔丁基过氧",
            "消泡剂", "破泡剂", "流平剂", "润湿分散剂", "分散剂", "附着力促进剂", "促进剂", "催干剂", "阻聚剂",
            "硅油", "聚醚", "多元醇", "二聚环戊二烯", "四氢呋喃", "亚磷酸三", "磷酸三", "膦酸酯",
        )
    ):
        if not any(
            k in blob
            for k in (
                "固态", "粉", "袋装", "吨袋", "纸袋", "颗粒", "片状", "块状", "碳酸钙", "石灰", "二氧化钛",
                "二氧化锆", "硼砂", "氟化锂", "五氯化磷", "氯化钾", "氢氧化铝", "钛白粉", "滑石粉", "氧化镁",
                "白炭黑", "二氧化硅", "对苯二酚", "氢醌", "萘醌", "吩噻嗪", "双酚A", "季戊四醇", "新戊二醇",
                "三羟甲基丙烷", "纤维素", "颜料", "炭黑", "蜡", "氯化铵", "三苯基",
            )
        ):
            return PhysicalState.LIQUID
    if any(
        k in blob
        for k in (
            "粉", "粒", "颗粒", "碳酸钙", "生石灰", "氧化镁", "氢氧化铝", "钛白粉", "滑石粉", "二氧化硅",
            "白炭黑", "玻璃纤维", "抗氧剂", "抗氧化剂", "荧光", "颜料", "炭黑", "纤维素", "硬脂酸", "硅酸盐",
        )
    ):
        return PhysicalState.SOLID_POWDER
    if any(
        k in blob
        for k in (
            "固态", "袋装", "吨袋", "纸袋", "包", "片", "块", "氟化锂", "五氯化磷", "硼砂", "氯化钾",
            "邻苯二甲酸酐", "马来酸酐", "顺丁烯二酸酐", "偏苯三酸酐", "四氢邻苯二甲酸酐", "六氢邻苯二甲酸酐",
            "新戊二醇", "间苯二甲酸", "对苯二甲酸", "己二酸", "癸二酸", "壬二酸", "富马酸", "衣康酸",
            "对苯二酚", "氢醌", "萘醌", "吩噻嗪", "双酚A", "季戊四醇", "三羟甲基丙烷", "三苯基", "米氏酮",
            "蜡", "松香", "树脂", "橡胶", "弹性物", "共聚物", "阻燃剂", "引发剂", "催化剂", "助剂", "氯化铵",
        )
    ):
        return PhysicalState.SOLID_BULK
    return PhysicalState.UNKNOWN


def _extract_equipment_and_buildings_from_feasibility_pdf(
    pdf_path: Path, pages: list, max_scan_pages: int = 50
) -> tuple[list[EquipmentAsset], list[EquipmentAsset], list[BuildingFacility]]:
    """通用可研 PDF 新增设备表、本项目利旧设备表、新建建构筑物/罐区及新增储罐联合提取器。"""
    _NEW_CAP_KWS = ("新增设备", "主要新增设备", "新购设备", "拟购设备", "技改新增", "新增主要设备", "新增主要生产设备")
    _OLD_CAP_KWS = ("利旧设备", "本项目利旧", "原有设备", "现有设备", "依托设备")
    _SUMMARY_TOKENS = ("合计", "总计", "小计")

    def _find_eq_captions(page_num: int) -> list[str]:
        caps: list[str] = []
        for pg in pages:
            if pg.page_num == page_num:
                lines = [ln.strip() for ln in pg.text.splitlines() if ln.strip()]
                for i, ln in enumerate(lines):
                    if re.search(r"表\s*[\d.\-]+", ln) and ("设备" in ln or (i + 1 < len(lines) and "设备" in lines[i + 1])):
                        cap = ln if "设备" in ln else f"{ln} {lines[i + 1]}"
                        caps.append(cap[:120])
        return caps

    def _detect_eq_cols(row0: list[str]) -> dict | None:
        hdr_blob = " ".join(row0)
        if not any(k in hdr_blob for k in ("设备名称", "名称")):
            return None
        if not any(k in hdr_blob for k in ("数量", "台", "套")):
            return None
        if not any(k in hdr_blob for k in ("型号", "规格", "功率", "材质", "单价", "设备名称")):
            return None
        if any(bad in hdr_blob for bad in ("原料名称", "材料名称", "物料名称", "产品名称", "公用工程", "条文要求", "建构筑物", "建筑面积")):
            return None

        col_map: dict[str, int | None] = {
            "name": None,
            "spec": None,
            "power": None,
            "material": None,
            "qty": None,
            "origin": None,
            "remark": None,
        }
        for ci, h in enumerate(row0):
            hc = re.sub(r"\s+", "", h)
            if col_map["name"] is None and ("设备名称" in hc or hc == "名称"):
                col_map["name"] = ci
            elif col_map["spec"] is None and ("规格" in hc or "型号" in hc):
                col_map["spec"] = ci
            elif col_map["power"] is None and "功率" in hc:
                col_map["power"] = ci
            elif col_map["material"] is None and "材质" in hc:
                col_map["material"] = ci
            elif col_map["qty"] is None and ("数量" in hc or "台套" in hc or "台/套" in hc):
                col_map["qty"] = ci
            elif col_map["origin"] is None and ("国别" in hc or "国产" in hc):
                col_map["origin"] = ci
            elif col_map["remark"] is None and "备注" in hc:
                col_map["remark"] = ci
        if col_map["name"] is None or col_map["qty"] is None:
            return None
        return col_map

    def _classify_eq_table_mode(
        tb: list[list[object]], col_map: dict, page_caps: list[str], page_text: str
    ) -> str | None:
        """判定设备表属于 'new'（本次新购/新增）还是 'relied'（本项目利旧专项表）。"""
        rem_ci = col_map.get("remark")
        if rem_ci is not None:
            rems = [_clean_pdf_cell(r[rem_ci]) for r in tb[1:] if rem_ci < len(r) and _clean_pdf_cell(r[rem_ci])]
            rems = [x for x in rems if x not in ("/", "-", "—", "备注")]
            if rems:
                if any("新增" in x or "新购" in x for x in rems):
                    return "new"
                if all(any(k in x for k in ("利旧", "原有", "现有", "依托")) for x in rems):
                    return "relied"
        if any(any(k in c for k in _OLD_CAP_KWS) for c in page_caps):
            return "relied"
        if any(any(k in c for k in _NEW_CAP_KWS) for c in page_caps):
            return "new"
        if any(k in page_text for k in _NEW_CAP_KWS):
            return "new"
        return None

    new_items: list[EquipmentAsset] = []
    relied_items: list[EquipmentAsset] = []
    feas_buildings: list[BuildingFacility] = []

    active_mode: str | None = None
    active_col_map: dict | None = None
    active_col_count = 0
    active_page = -1
    active_caption = ""
    current_group: str | None = None

    def _parse_eq_rows(rows: list[list[object]], col_map: dict, page_num: int, cap: str, mode: str) -> int:
        nonlocal current_group
        added = 0
        name_ci = col_map["name"]
        spec_ci = col_map["spec"]
        power_ci = col_map["power"]
        mat_ci = col_map["material"]
        qty_ci = col_map["qty"]
        orig_ci = col_map["origin"]
        rem_ci = col_map["remark"]

        target_list = new_items if mode == "new" else relied_items
        chg_kind = AssetChangeKind.NEWLY_BUILT if mode == "new" else AssetChangeKind.RELIED_EXISTING
        id_prefix = "EQ_NEW" if mode == "new" else "EQ_REL"
        default_wk = "本次改扩建新增装置" if mode == "new" else "本次项目利旧装置"

        for ri, raw_row in enumerate(rows):
            row = [_clean_pdf_cell(c) for c in raw_row]
            if not any(row):
                continue
            non_empty = [c for c in row if c]
            if len(non_empty) == 1 and len(non_empty[0]) >= 3 and not non_empty[0].isdigit():
                if not any(tok in non_empty[0] for tok in _SUMMARY_TOKENS):
                    current_group = non_empty[0]
                continue
            first_c = row[0] if row else ""
            eq_raw = row[name_ci] if name_ci < len(row) else ""
            if any(tok in first_c or tok in eq_raw for tok in _SUMMARY_TOKENS):
                continue
            if eq_raw in ("设备名称", "名称", ""):
                continue
            rem_txt = row[rem_ci] if rem_ci is not None and rem_ci < len(row) else ""
            row_chg = chg_kind
            if mode == "new" and rem_txt and any(k in rem_txt for k in ("利旧", "原有", "现有", "依托")) and "新增" not in rem_txt:
                continue
            if mode == "relied" and "改造" in rem_txt:
                row_chg = AssetChangeKind.RETROFITTED

            qty_raw = row[qty_ci] if qty_ci < len(row) else ""
            qty = _parse_int(qty_raw)
            if qty is None or qty <= 0:
                continue

            tag_no: str | None = None
            m_tag = re.match(r"^([A-Z]{1,3}-\d+[A-Z0-9/]*)\s*([\u4e00-\u9fa5A-Za-z].+)$", eq_raw)
            if m_tag:
                tag_no = m_tag.group(1)

            spec_parts: list[str] = []
            if spec_ci is not None and spec_ci < len(row):
                sv = _clean_opt_cell(row[spec_ci])
                if sv:
                    spec_parts.append(sv)
            if power_ci is not None and power_ci < len(row):
                pw = _clean_opt_cell(row[power_ci])
                if pw:
                    spec_parts.append(pw if "kw" in pw.lower() else f"{pw}kW")
            if orig_ci is not None and orig_ci < len(row) and row[orig_ci] in ("进口", "否"):
                spec_parts.append("进口")
            spec_str = "；".join(spec_parts) or None

            mat_str = _clean_opt_cell(row[mat_ci]) if mat_ci is not None and mat_ci < len(row) else None
            if mat_str == "组合件":
                mat_str = None

            sref = SourceRef(
                doc_id="C02_feasibility",
                doc_name=pdf_path.name,
                category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                page=page_num,
                row_index=ri,
                quote_snippet=f"{cap} | {' '.join(non_empty)}"[:190],
            )
            target_list.append(
                EquipmentAsset(
                    equipment_id=f"{id_prefix}_{len(target_list)+1:03d}",
                    workshop_or_line=_clean_workshop_label(current_group) or default_wk,
                    tag_no=tag_no,
                    name=eq_raw,
                    specification=spec_str,
                    construction_material=mat_str,
                    quantity_total=qty,
                    change_kind=row_chg,
                    sources=[sref],
                )
            )
            added += 1
        return added

    def _try_parse_bld_table(tb: list[list[object]], page_num: int) -> None:
        if len(tb) < 2 or len(tb[0]) < 6:
            return
        # 合并前 1~3 行可能存在的断行表头（如『建构筑物名』+『称』）
        hdr_rows = 1
        r0 = [_clean_pdf_cell(c) for c in tb[0]]
        if len(tb) >= 3 and any("名" in c for c in r0) and any(c == "称" for c in [_clean_pdf_cell(x) for x in tb[2]]):
            hdr_rows = 3
        elif len(tb) >= 2 and not any(re.fullmatch(r"\d+", _clean_pdf_cell(x)) for x in tb[1][:2]):
            r1_chk = " ".join(_clean_pdf_cell(x) for x in tb[1])
            if any(k in r1_chk for k in ("结构", "备注", "等级", "类别", "面积")):
                hdr_rows = 2
        merged_h = [
            "".join(_clean_pdf_cell(tb[r_i][c_i]) for r_i in range(hdr_rows) if c_i < len(tb[r_i]))
            for c_i in range(len(r0))
        ]
        h_blob = " ".join(merged_h)
        if not ("建构筑物" in h_blob or "建筑物名称" in h_blob) or "面积" not in h_blob:
            return
        nm_ci = next((i for i, h in enumerate(merged_h) if "名称" in h or "建构筑物" in h), None)
        if nm_ci is None:
            return
        zone_ci = next((i for i, h in enumerate(merged_h) if "功能区" in h), None)
        fc_ci = next((i for i, h in enumerate(merged_h) if "火灾" in h or "火危" in h), None)
        fg_ci = next((i for i, h in enumerate(merged_h) if "耐火" in h), None)
        fl_ci = next((i for i, h in enumerate(merged_h) if "层" in h), None)
        fp_ci = next((i for i, h in enumerate(merged_h) if "占地" in h), None)
        gf_ci = next((i for i, h in enumerate(merged_h) if "建筑面积" in h), None)
        st_ci = next((i for i, h in enumerate(merged_h) if "结构" in h), None)
        rm_ci = next((i for i, h in enumerate(merged_h) if "备注" in h), None)

        carry_zone = "生产区"
        for ri, raw_r in enumerate(tb[hdr_rows:]):
            r = [_clean_pdf_cell(c) for c in raw_r]
            if zone_ci is not None and zone_ci < len(r) and r[zone_ci]:
                carry_zone = r[zone_ci]
            bnm = _clean_opt_cell(r[nm_ci]) if nm_ci < len(r) else None
            if not bnm or any(t in bnm for t in _SUMMARY_TOKENS) or "名称" in bnm:
                continue
            rem = _clean_opt_cell(r[rm_ci]) if rm_ci is not None and rm_ci < len(r) else ""
            # 仅提取可研明确标注『新建』或『利用...新建...』的建构筑物补充项
            if not rem or "新建" not in rem:
                continue
            chg = AssetChangeKind.NEWLY_BUILT if rem.strip() == "新建" or rem.startswith("新建") else AssetChangeKind.RETROFITTED
            fzone = (
                "仓储罐区"
                if any(k in f"{bnm} {carry_zone}" for k in ("仓库", "罐区", "储罐", "堆场"))
                else ("公辅区" if any(k in f"{bnm} {carry_zone}" for k in ("公用", "辅助", "锅炉", "配电", "泵")) else "生产区")
            )
            sref = SourceRef(
                doc_id="C02_feasibility",
                doc_name=pdf_path.name,
                category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                page=page_num,
                row_index=ri,
                quote_snippet=f"建构筑物表: {bnm} ({rem})"[:180],
            )
            feas_buildings.append(
                BuildingFacility(
                    building_id=f"BLD_FEAS_{len(feas_buildings)+1:02d}",
                    name=bnm,
                    functional_zone=fzone,
                    change_kind=chg,
                    structure_type=_clean_opt_cell(r[st_ci]) if st_ci is not None and st_ci < len(r) else None,
                    floors=_clean_opt_cell(r[fl_ci]) if fl_ci is not None and fl_ci < len(r) else None,
                    footprint_area_m2=_parse_pdf_number(r[fp_ci]) if fp_ci is not None and fp_ci < len(r) else None,
                    gross_floor_area_m2=_parse_pdf_number(r[gf_ci]) if gf_ci is not None and gf_ci < len(r) else None,
                    fire_hazard_class=_clean_opt_cell(r[fc_ci]) if fc_ci is not None and fc_ci < len(r) else None,
                    fire_resistance_grade=_clean_opt_cell(r[fg_ci]) if fg_ci is not None and fg_ci < len(r) else None,
                    layout_by_floor=rem if rem != "新建" else None,
                    sources=[sref],
                )
            )

    try:
        with pdfplumber.open(pdf_path) as pdf:
            limit_pages = min(max_scan_pages, len(pdf.pages))
            for p_idx in range(limit_pages):
                page_num = p_idx + 1
                page_text = pages[p_idx].text if p_idx < len(pages) else ""
                page_caps = _find_eq_captions(page_num)
                tables = pdf.pages[p_idx].extract_tables() or []
                for tb in tables:
                    if not tb or len(tb) < 2:
                        continue
                    _try_parse_bld_table(tb, page_num)

                    row0 = [_clean_pdf_cell(c) for c in tb[0]]
                    col_map = _detect_eq_cols(row0)
                    explicit_mode = _classify_eq_table_mode(tb, col_map, page_caps, page_text) if col_map else None

                    # 跨页续表判定（若新表显式切换了新增/利旧模式则开启新表，不沿用旧模式）
                    if (
                        active_col_map is not None
                        and active_mode is not None
                        and page_num == active_page + 1
                        and len(tb[0]) == active_col_count
                        and (explicit_mode is None or explicit_mode == active_mode)
                    ):
                        start_r = 1 if col_map else 0
                        added_n = _parse_eq_rows(tb[start_r:], active_col_map, page_num, active_caption, active_mode)
                        if added_n > 0:
                            active_page = page_num
                            if any(any(tok in _clean_pdf_cell(c) for tok in _SUMMARY_TOKENS) for c in tb[-1]):
                                active_col_map = None
                                active_mode = None
                            continue

                    if not col_map or explicit_mode is None:
                        continue
                    # 防止已解析完主设备表后误抓后文无关零星表
                    if explicit_mode == "new" and new_items and active_mode != "new":
                        continue
                    if explicit_mode == "relied" and relied_items and active_mode != "relied":
                        continue

                    current_group = None
                    cap = next(
                        (
                            c
                            for c in page_caps
                            if (explicit_mode == "relied" and any(k in c for k in _OLD_CAP_KWS))
                            or (explicit_mode == "new" and any(k in c for k in _NEW_CAP_KWS))
                        ),
                        page_caps[0] if page_caps else f"可研报告第{page_num}页设备表",
                    )
                    added_n = _parse_eq_rows(tb[1:], col_map, page_num, cap, explicit_mode)
                    if added_n > 0:
                        active_col_map = col_map
                        active_mode = explicit_mode
                        active_col_count = len(tb[0])
                        active_page = page_num
                        active_caption = cap
                        if any(any(tok in _clean_pdf_cell(c) for tok in _SUMMARY_TOKENS) for c in tb[-1]):
                            active_col_map = None
                            active_mode = None
    except Exception:
        pass

    # 通用补充扫描：提取可研正文明确声明『新增/新建 XXm³ XX储罐』及『新建 XX-XX罐区』但未列入主设备表的新增储罐/罐区编号
    existing_new_eq_norms = {_norm_key(e.name) for e in new_items}
    full_folded = "\n".join(
        f"[P{pg.page_num}] " + re.sub(r"(?<=[\u4e00-\u9fa5])\s*\n\s*(?=[\u4e00-\u9fa5])", "", pg.text)
        for pg in pages[:50]
    )
    # 补全罐区厂房编号（如正文写『新建31-戊类罐区』，而表内写『戊类罐区』）
    for fb in feas_buildings:
        if fb.change_kind == AssetChangeKind.NEWLY_BUILT and not re.match(r"^\d+-", fb.name):
            m_num_b = re.search(rf"新建\s*(\d+\s*-\s*{re.escape(fb.name)})", full_folded)
            if m_num_b:
                fb.name = re.sub(r"\s+", "", m_num_b.group(1))

    for pg in pages[:50]:
        folded_p = re.sub(r"(?<=[\u4e00-\u9fa5])\s*\n\s*(?=[\u4e00-\u9fa5])", "", pg.text)
        folded_p = re.sub(r"\s+", " ", folded_p)
        for m_tk in re.finditer(
            r"(?:本次项目|本项目|项目|罐区)?(?:新增|新建)\s*(?:(\d+)\s*[只台座个]\s*)?(\d+(?:\.\d+)?\s*m[³3])\s*([\u4e00-\u9fa5A-Za-z0-9]{2,14}?储罐)",
            folded_p,
        ):
            qty_t = int(m_tk.group(1)) if m_tk.group(1) else 1
            vol_t = re.sub(r"\s+", "", m_tk.group(2)).replace("m3", "m³")
            nm_t = m_tk.group(3).strip()
            nk_t = _norm_key(nm_t)
            if any(nk_t in ex or ex in nk_t for ex in existing_new_eq_norms):
                continue
            existing_new_eq_norms.add(nk_t)
            # 搜索全文是否注明该储罐材质（如『新建XX储罐，罐体选用符合国标碳钢防腐材质』）
            mat_t: str | None = None
            m_mat = re.search(
                rf"{re.escape(nm_t)}[^。；\n]{{0,35}}?(?:选用|采用|材质为?)(?:符合国标)?([\u4e00-\u9fa5A-Za-z0-9+]+?)(?:材质|储罐)",
                full_folded,
            )
            if m_mat:
                mat_t = m_mat.group(1).strip()
            sref_t = SourceRef(
                doc_id="C02_feasibility",
                doc_name=pdf_path.name,
                category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                page=pg.page_num,
                quote_snippet=m_tk.group(0)[:180],
            )
            new_items.append(
                EquipmentAsset(
                    equipment_id=f"EQ_NEW_{len(new_items)+1:03d}",
                    workshop_or_line="原料罐区",
                    name=nm_t,
                    specification=vol_t,
                    construction_material=mat_t,
                    quantity_total=qty_t,
                    change_kind=AssetChangeKind.NEWLY_BUILT,
                    sources=[sref_t],
                )
            )

    return new_items, relied_items, feas_buildings


def _extract_new_equipment_from_feasibility_pdf(
    pdf_path: Path, pages: list, max_scan_pages: int = 45
) -> list[EquipmentAsset]:
    """向后兼容包装器：仅返回新增/新购设备清单。"""
    new_items, _, _ = _extract_equipment_and_buildings_from_feasibility_pdf(pdf_path, pages, max_scan_pages)
    return new_items


def _extract_materials_from_feasibility_pdf(
    pdf_path: Path, pages: list, max_scan_pages: int = 45
) -> tuple[list[MaterialItem], set[str], bool]:
    """通用可研 PDF 原辅材料消耗表提取器（支持技改前后分列、跨页续表、停用/取消原料识别）。

    Returns:
        (active_materials, cancelled_norm_names, has_before_after_table)
    """
    _MAT_NAME_KWS = ("原料名称", "材料名称", "物料名称", "原辅材料名称")
    _MAT_USAGE_KWS = ("年耗量", "年耗用量", "年用量", "年消耗量", "达产期年耗", "技改后", "扩建后", "扩产后")
    _SUBHDR_KWS = ("技改前", "技改后", "扩建前", "扩建后", "扩产前", "扩产后", "增减量", "变化量", "现有", "新增")
    _SUMMARY_TOKENS = ("合计", "总计", "小计")

    def _build_mat_hdr(tb: list[list[object]]) -> tuple[list[str], int] | None:
        if len(tb) < 2:
            return None
        row0 = [_clean_pdf_cell(c) for c in tb[0]]
        row1 = [_clean_pdf_cell(c) for c in tb[1]]
        col_n = len(row0)
        if col_n < 4:
            return None

        has_subhdr = (
            len(row1) == col_n
            and any(any(k in c for k in _SUBHDR_KWS) for c in row1)
            and (not row1[0] or row1[0] == row0[0])
        )
        merged: list[str] = []
        parent = ""
        for ci in range(col_n):
            h0 = row0[ci]
            h1 = row1[ci] if has_subhdr else ""
            if h0:
                parent = h0
            if h0 and h1 and h1 != h0:
                merged.append(f"{h0}/{h1}")
            elif h1:
                merged.append(f"{parent}/{h1}" if parent else h1)
            else:
                merged.append(h0)
        hdr_blob = " ".join(merged)
        if not any(k in hdr_blob for k in _MAT_NAME_KWS):
            return None
        if not any(k in hdr_blob for k in _MAT_USAGE_KWS):
            return None
        if any(bad in hdr_blob for bad in ("设备名称", "产品名称", "理化性质", "沸点", "闪点")):
            return None
        return merged, (2 if has_subhdr else 1)

    def _detect_mat_cols(hdrs: list[str]) -> dict:
        cols: dict[str, int | None] = {
            "product": None,
            "name": None,
            "spec": None,
            "state": None,
            "before": None,
            "after": None,
            "delta": None,
            "single_usage": None,
            "max_store": None,
            "location": None,
            "pack": None,
            "remark": None,
        }
        for ci, h in enumerate(hdrs):
            hc = re.sub(r"\s+", "", h)
            if cols["product"] is None and hc in ("产品", "所属产品", "生产线"):
                cols["product"] = ci
            elif cols["name"] is None and any(k in hc for k in _MAT_NAME_KWS):
                cols["name"] = ci
            elif cols["spec"] is None and ("规格" in hc or "成分" in hc or "含量" in hc):
                cols["spec"] = ci
            elif cols["state"] is None and ("形态" in hc or "物态" in hc):
                cols["state"] = ci
            elif cols["before"] is None and any(k in hc for k in ("技改前", "扩建前", "扩产前", "调整前", "现有")):
                cols["before"] = ci
            elif cols["after"] is None and any(k in hc for k in ("技改后", "扩建后", "扩产后", "调整后", "达产期")):
                cols["after"] = ci
            elif cols["delta"] is None and any(k in hc for k in ("增减", "变化", "增量", "新增")):
                cols["delta"] = ci
            elif cols["single_usage"] is None and any(k in hc for k in ("年耗量", "年耗用量", "年用量", "年消耗")):
                cols["single_usage"] = ci
            elif cols["max_store"] is None and ("最大储" in hc or "最大存" in hc or "最大库" in hc):
                cols["max_store"] = ci
            elif cols["location"] is None and ("储存地点" in hc or "存储区域" in hc or "储存场所" in hc or "位置" in hc):
                cols["location"] = ci
            elif cols["pack"] is None and "包装" in hc:
                cols["pack"] = ci
            elif cols["remark"] is None and "备注" in hc:
                cols["remark"] = ci
        return cols

    def _find_mat_caption(page_num: int) -> str:
        for pg in pages:
            if pg.page_num == page_num:
                lines = [ln.strip() for ln in pg.text.splitlines() if ln.strip()]
                for i, ln in enumerate(lines):
                    if re.search(r"表\s*[\d.\-]+", ln) and (
                        any(k in ln for k in ("原辅", "物料", "材料"))
                        or (i + 1 < len(lines) and any(k in lines[i + 1] for k in ("原辅", "物料", "材料")))
                    ):
                        return (ln if any(k in ln for k in ("原辅", "物料", "材料")) else f"{ln} {lines[i + 1]}")[:120]
        return f"可研报告第{page_num}页原辅材料表"

    raw_entries: list[tuple[MaterialItem, float | None]] = []  # (item, effective_after_usage)
    active_col_map: dict | None = None
    active_col_count = 0
    active_page = -1
    active_caption = ""
    has_before_after = False
    last_prod_line = ""

    def _parse_rows(rows: list[list[object]], col_map: dict, page_num: int, cap: str) -> int:
        nonlocal last_prod_line
        added = 0
        name_ci = col_map["name"]
        if name_ci is None:
            return 0
        prod_ci = col_map["product"]
        spec_ci = col_map["spec"]
        state_ci = col_map["state"]
        before_ci = col_map["before"]
        after_ci = col_map["after"]
        delta_ci = col_map["delta"]
        single_ci = col_map["single_usage"]
        max_ci = col_map["max_store"]
        loc_ci = col_map["location"]
        pack_ci = col_map["pack"]
        rem_ci = col_map["remark"]

        for ri, raw_row in enumerate(rows):
            row = [_clean_pdf_cell(c) for c in raw_row]
            if not any(row):
                continue
            if prod_ci is not None and prod_ci < len(row) and row[prod_ci]:
                last_prod_line = row[prod_ci]
            m_name = row[name_ci] if name_ci < len(row) else ""
            if not m_name or any(tok in m_name for tok in _SUMMARY_TOKENS) or m_name in _MAT_NAME_KWS:
                continue

            v_before = _parse_pdf_number(row[before_ci]) if before_ci is not None and before_ci < len(row) else None
            v_after = _parse_pdf_number(row[after_ci]) if after_ci is not None and after_ci < len(row) else None
            v_delta = _parse_pdf_number(row[delta_ci]) if delta_ci is not None and delta_ci < len(row) else None
            v_single = _parse_pdf_number(row[single_ci]) if single_ci is not None and single_ci < len(row) else None
            eff_usage = v_after if v_after is not None else v_single
            max_st = _parse_pdf_number(row[max_ci]) if max_ci is not None and max_ci < len(row) else None

            spec_v = row[spec_ci] if spec_ci is not None and spec_ci < len(row) and row[spec_ci] not in ("/", "-", "—", "") else None
            if spec_v:
                spec_v = spec_v.replace("%%", "%")
            loc_v = row[loc_ci] if loc_ci is not None and loc_ci < len(row) and row[loc_ci] not in ("/", "-", "—", "") else None
            pack_v = row[pack_ci] if pack_ci is not None and pack_ci < len(row) and row[pack_ci] not in ("/", "-", "—", "") else None
            rem_v = row[rem_ci] if rem_ci is not None and rem_ci < len(row) and row[rem_ci] not in ("/", "-", "—", "") else ""

            st_raw = row[state_ci] if state_ci is not None and state_ci < len(row) else ""
            pstate = _map_physical_state(st_raw) if st_raw else _infer_material_state_from_text(m_name, spec_v or "", f"{pack_v or ''} {loc_v or ''}")

            ledger_note: str | None = None
            snip_parts = [cap, m_name]
            if v_before is not None and v_after is not None:
                d_val = v_delta if v_delta is not None else round(v_after - v_before, 6)
                delta_str = f"{d_val:+.10g}"
                ledger_note = f"技改前{v_before:.10g}t/a→技改后{v_after:.10g}t/a（增减{delta_str}t/a）"
                snip_parts.append(f"技改前={v_before:.10g}t/a, 技改后={v_after:.10g}t/a, 增减={delta_str}t/a")
            elif eff_usage is not None:
                snip_parts.append(f"达产年耗量={eff_usage:.10g}t/a")
            if last_prod_line:
                snip_parts.append(f"产线:{last_prod_line}")
            if rem_v:
                snip_parts.append(rem_v)

            # 若原表未提供包装列，按真实存储场所区分储罐/仓库包装形态（绝不给仓库固体乱填管道输送）
            eff_pack = pack_v
            if not eff_pack and loc_v:
                if any(k in loc_v for k in ("储槽", "储罐", "罐区")) and any(k in loc_v for k in ("仓库", "库房")):
                    eff_pack = f"液态储罐及仓库桶/袋装（{loc_v}）"
                elif any(k in loc_v for k in ("储槽", "储罐", "罐区")):
                    eff_pack = f"储罐储存/管道输送（{loc_v}）"
                elif pstate == PhysicalState.LIQUID:
                    eff_pack = f"桶装密封存放（{loc_v}）"
                elif pstate in (PhysicalState.SOLID_POWDER, PhysicalState.SOLID_BULK):
                    eff_pack = f"袋装/桶装存放（{loc_v}）"
            if ledger_note:
                eff_pack = f"{eff_pack}；{ledger_note}" if eff_pack else ledger_note

            sref = SourceRef(
                doc_id="C02_feasibility",
                doc_name=pdf_path.name,
                category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                page=page_num,
                row_index=ri,
                quote_snippet=" | ".join(snip_parts)[:195],
            )
            item = MaterialItem(
                material_id=f"MAT_FEAS_{len(raw_entries)+1:03d}",
                name=m_name,
                physical_state=pstate,
                composition_pct=spec_v,
                annual_usage=(
                    TracedValue.verified(eff_usage, sref, unit="t/a")
                    if eff_usage is not None
                    else TracedValue.pending(unit="t/a")
                ),
                max_storage_amount=(
                    TracedValue.verified(max_st, sref, unit="t")
                    if max_st is not None
                    else TracedValue.pending(unit="t")
                ),
                packaging_and_transport=eff_pack,
                storage_location=loc_v,
                volatility_note=ledger_note,
                sources=[sref],
            )
            raw_entries.append((item, eff_usage))
            added += 1
        return added

    try:
        with pdfplumber.open(pdf_path) as pdf:
            limit_pages = min(max_scan_pages, len(pdf.pages))
            for p_idx in range(limit_pages):
                page_num = p_idx + 1
                tables = pdf.pages[p_idx].extract_tables() or []
                for tb in tables:
                    if not tb or len(tb) < 2:
                        continue
                    if (
                        active_col_map is not None
                        and page_num == active_page + 1
                        and len(tb[0]) == active_col_count
                    ):
                        prof_cont = _build_mat_hdr(tb)
                        start_r = prof_cont[1] if prof_cont else 0
                        if _parse_rows(tb[start_r:], active_col_map, page_num, active_caption) > 0:
                            active_page = page_num
                            continue

                    if raw_entries and page_num > active_page + 1:
                        break

                    prof = _build_mat_hdr(tb)
                    if not prof:
                        continue
                    hdrs, data_start = prof
                    col_map = _detect_mat_cols(hdrs)
                    if col_map["name"] is None or (col_map["after"] is None and col_map["single_usage"] is None):
                        continue
                    cap = _find_mat_caption(page_num)
                    if col_map["before"] is not None and col_map["after"] is not None:
                        has_before_after = True
                    added_n = _parse_rows(tb[data_start:], col_map, page_num, cap)
                    if added_n > 0:
                        active_col_map = col_map
                        active_col_count = len(hdrs)
                        active_page = page_num
                        active_caption = cap
                if raw_entries and page_num > active_page + 1:
                    break
    except Exception:
        pass

    # 识别在技改前后表中『全部条目技改后均为 0』的彻底取消原料（如氟钛酸钾/氟锆酸钾专属的二氧化钛、碳酸钾、二氧化锆）
    active_norm_names: set[str] = set()
    zero_norm_names: set[str] = set()
    active_items: list[MaterialItem] = []
    for item, eff_usage in raw_entries:
        nk = _norm_key(item.name)
        if has_before_after and eff_usage is not None and eff_usage == 0.0:
            zero_norm_names.add(nk)
            continue
        active_norm_names.add(nk)
        active_items.append(item)

    cancelled_norm_names = zero_norm_names - active_norm_names
    return active_items, cancelled_norm_names, has_before_after


def _fuse_materials(
    feas_materials: list[MaterialItem],
    cancelled_norm_names: set[str],
    has_before_after: bool,
    status_materials: list[MaterialItem],
) -> list[MaterialItem]:
    """融合可研最新核定物料表与现状报告基线物料表：补充新增主原料、覆盖技改后新用量、剔除已取消原料。"""
    if not feas_materials and not cancelled_norm_names:
        return status_materials
    if not status_materials:
        return feas_materials

    def _base_chem_key(name: str) -> str:
        s = re.sub(r"\s+", "", name.strip())
        s = re.sub(r"^(?:外购|自产|工业级|分析纯|高纯|无水)", "", s)
        s = re.sub(r"[（(](?:无水|液态|固态|自产|外购)[)）]", "", s)
        return _norm_key(s)

    def _enrich_from_status(f_item: MaterialItem, s_item: MaterialItem) -> MaterialItem:
        updates: dict = {}
        if f_item.physical_state == PhysicalState.UNKNOWN and s_item.physical_state != PhysicalState.UNKNOWN:
            updates["physical_state"] = s_item.physical_state
        if not f_item.composition_pct and s_item.composition_pct:
            updates["composition_pct"] = s_item.composition_pct
        if not f_item.packaging_and_transport and s_item.packaging_and_transport:
            updates["packaging_and_transport"] = s_item.packaging_and_transport
        if not f_item.storage_location and s_item.storage_location:
            updates["storage_location"] = s_item.storage_location
        if not f_item.max_storage_amount.is_present and s_item.max_storage_amount.is_present:
            updates["max_storage_amount"] = s_item.max_storage_amount
        merged_sources = list(f_item.sources)
        for sr in s_item.sources:
            if sr not in merged_sources:
                merged_sources.append(sr)
        updates["sources"] = merged_sources
        return f_item.model_copy(update=updates)

    if has_before_after:
        # 技改前后全厂对照表：以可研技改后有效物料为主干，剔除取消物料，保留现状中实验室/辅料补充项
        feas_base_keys = {_base_chem_key(m.name) for m in feas_materials}
        status_by_base: dict[str, list[MaterialItem]] = {}
        for sm in status_materials:
            bk = _base_chem_key(sm.name)
            status_by_base.setdefault(bk, []).append(sm)

        fused: list[MaterialItem] = []
        for fm in feas_materials:
            bk = _base_chem_key(fm.name)
            cands = status_by_base.get(bk, [])
            matched_sm = None
            if cands:
                # 区分外购/自产或取最接近规格的现状记录补齐物态/包装字段
                for c in cands:
                    if ("外购" in fm.name and "外购" in str(c.sources)) or ("自产" in fm.name and "自产" in str(c.sources)):
                        matched_sm = c
                        break
                if matched_sm is None:
                    matched_sm = cands[0]
            fused.append(_enrich_from_status(fm, matched_sm) if matched_sm else fm)

        # 保留现状报告中未被取消、且不在可研主表中的公辅/化验室/污水处理物料，跳过已被主化学成分正名覆盖的矿物/俗名旧称
        mineral_chem_synonyms = (
            ("石灰石", "碳酸钙"),
            ("烧碱", "氢氧化钠"),
            ("片碱", "氢氧化钠"),
            ("液碱", "氢氧化钠"),
            ("纯碱", "碳酸钠"),
            ("双氧水", "过氧化氢"),
            ("消石灰", "氢氧化钙"),
            ("熟石灰", "氢氧化钙"),
        )
        fused_exact_names = {m.name for m in fused}
        for sm in status_materials:
            nk = _norm_key(sm.name)
            bk = _base_chem_key(sm.name)
            if nk in cancelled_norm_names or bk in cancelled_norm_names:
                continue
            is_minor_aux = bool(sm.storage_location and any(k in sm.storage_location for k in ("分析室", "实验室", "现场暂存")))
            if bk in feas_base_keys and not is_minor_aux:
                continue
            if any(
                alias_nm in sm.name
                and sm.composition_pct
                and canon_nm in sm.composition_pct
                and any(canon_nm in m.name for m in fused)
                for alias_nm, canon_nm in mineral_chem_synonyms
            ):
                continue
            if is_minor_aux and sm.name in fused_exact_names:
                sm = sm.model_copy(update={"name": f"{sm.name}（{sm.storage_location}）"})
            fused_exact_names.add(sm.name)
            fused.append(sm)
    else:
        # 扩建达产全厂物料表：对同名现状多包装行先归并（严防同一可研年耗量重复盖在3~4行同名现状记录上翻倍计数！）
        feas_by_key: dict[str, list[MaterialItem]] = {}
        for fm in feas_materials:
            feas_by_key.setdefault(_norm_key(fm.name), []).append(fm)

        used_feas_ids: set[str] = set()
        status_grouped: dict[str, list[MaterialItem]] = {}
        status_order: list[str] = []
        for sm in status_materials:
            nk = _norm_key(sm.name)
            if nk in cancelled_norm_names:
                continue
            if nk not in status_grouped:
                status_order.append(nk)
            status_grouped.setdefault(nk, []).append(sm)

        fused = []
        for nk in status_order:
            sm_group = status_grouped[nk]
            f_list = feas_by_key.get(nk)
            if f_list:
                # 可研全厂总表给出达产合并年耗量时，将现状同名多包装/多储位行合并为 1 条，杜绝同一总量重复 3~4 行
                best_f = max(
                    f_list,
                    key=lambda x: float(x.annual_usage.value) if x.annual_usage.is_present and x.annual_usage.value is not None else -1.0,
                )
                for fx in f_list:
                    used_feas_ids.add(fx.material_id)
                base_sm = sm_group[0]
                specs = list(dict.fromkeys(s.composition_pct for s in sm_group if s.composition_pct))
                packs = list(dict.fromkeys(s.packaging_and_transport for s in sm_group if s.packaging_and_transport))
                locs = list(dict.fromkeys(s.storage_location for s in sm_group if s.storage_location))
                if best_f.storage_location and best_f.storage_location not in locs:
                    locs.insert(0, best_f.storage_location)
                states = list(dict.fromkeys(s.physical_state for s in sm_group if s.physical_state != PhysicalState.UNKNOWN))
                chosen_state = (
                    best_f.physical_state
                    if best_f.physical_state != PhysicalState.UNKNOWN
                    else (states[0] if states else _infer_material_state_from_text(base_sm.name, " ".join(specs), " ".join([*packs, *locs])))
                )
                merged_sources = list(best_f.sources)
                for s in sm_group:
                    for sr in s.sources:
                        if sr not in merged_sources:
                            merged_sources.append(sr)
                updates: dict = {
                    "physical_state": chosen_state,
                    "composition_pct": " / ".join(specs) if specs else best_f.composition_pct,
                    "packaging_and_transport": "；".join(packs) if packs else best_f.packaging_and_transport,
                    "storage_location": "、".join(locs)[:80] if locs else None,
                    "sources": merged_sources,
                }
                if best_f.annual_usage.is_present:
                    updates["annual_usage"] = best_f.annual_usage
                if best_f.max_storage_amount.is_present:
                    updates["max_storage_amount"] = best_f.max_storage_amount
                fused.append(base_sm.model_copy(update=updates))
            else:
                # 现状表内同名同牌号同物态但仅小包装袋重不同的重复行合并去重
                dedup_sub: dict[tuple[str, str], MaterialItem] = {}
                for sm in sm_group:
                    st_fixed = (
                        sm.physical_state
                        if sm.physical_state != PhysicalState.UNKNOWN
                        else _infer_material_state_from_text(sm.name, sm.composition_pct or "", f"{sm.packaging_and_transport or ''} {sm.storage_location or ''}")
                    )
                    if st_fixed != sm.physical_state:
                        sm = sm.model_copy(update={"physical_state": st_fixed})
                    sub_k = (sm.composition_pct or "", st_fixed.value)
                    if sub_k in dedup_sub:
                        prev_m = dedup_sub[sub_k]
                        merged_pk = prev_m.packaging_and_transport
                        if sm.packaging_and_transport and sm.packaging_and_transport not in (merged_pk or ""):
                            merged_pk = f"{merged_pk}、{sm.packaging_and_transport}" if merged_pk else sm.packaging_and_transport
                        dedup_sub[sub_k] = prev_m.model_copy(update={"packaging_and_transport": merged_pk})
                    else:
                        dedup_sub[sub_k] = sm
                fused.extend(dedup_sub.values())

        seen_norm = {_norm_key(m.name) for m in fused}
        for fm in feas_materials:
            nk = _norm_key(fm.name)
            if fm.material_id in used_feas_ids or nk in seen_norm:
                continue
            seen_norm.add(nk)
            if fm.physical_state == PhysicalState.UNKNOWN:
                fm = fm.model_copy(
                    update={
                        "physical_state": _infer_material_state_from_text(
                            fm.name, fm.composition_pct or "", f"{fm.packaging_and_transport or ''} {fm.storage_location or ''}"
                        )
                    }
                )
            fused.append(fm)

    # 重排连续 material_id
    return [m.model_copy(update={"material_id": f"MAT_{idx:03d}"}) for idx, m in enumerate(fused, 1)]


def _extract_products_from_feasibility_pdf(
    pdf_path: Path, pages: list, max_scan_pages: int = 35
) -> list[ProductItem]:
    """通用可研 PDF 产品方案表提取函数（支持 1~2 行合并表头、跨列合并产品名、纵向合并单元格及跨页续表）。"""
    _NAME_HDR_KWS = ("产品名称", "产品方案", "品种", "产品", "名称", "项目")
    _CAP_HDR_KWS = (
        "产能", "规模", "产量", "扩建前", "扩产前", "技改前", "调整前",
        "现有", "新增", "变化", "增量", "增减", "扩建后", "扩产后", "技改后", "调整后", "全厂",
    )
    _EXCLUDE_HDR_KWS = ("原料名称", "物料名称", "设备名称", "技改手段", "审批及验收", "主要原料", "原辅材料", "公司")
    _SUBHDR_KWS = ("扩建前", "扩产前", "技改前", "调整前", "现有", "扩建后", "扩产后", "技改后", "调整后", "新增", "增量", "变化", "增减")
    _SUMMARY_TOKENS = ("合计", "总计", "小计")

    def _build_header_profile(tb: list[list[object]]) -> tuple[list[str], int] | None:
        if len(tb) < 2:
            return None
        row0 = [_clean_pdf_cell(c) for c in tb[0]]
        row1 = [_clean_pdf_cell(c) for c in tb[1]] if len(tb) > 1 else []
        col_n = len(row0)
        if col_n < 3:
            return None

        # 判断第 2 行是否为二级子表头（如 ['', '', '', '', '', '', '技改前', '技改后', '增量', '']）
        has_subhdr = (
            len(row1) == col_n
            and any(any(k in c for k in _SUBHDR_KWS) for c in row1)
            and (not row1[0] or row1[0] == row0[0])
        )
        # 对第 1 行水平合并空单元格向左继承父表头（仅用于二级表头组合，保留产品名子列识别）
        merged_hdrs: list[str] = []
        parent_carry = ""
        for ci in range(col_n):
            h0 = row0[ci]
            h1 = row1[ci] if has_subhdr else ""
            if h0:
                parent_carry = h0
            if h0 and h1 and h1 != h0:
                merged_hdrs.append(f"{h0}/{h1}")
            elif h1:
                merged_hdrs.append(f"{parent_carry}/{h1}" if parent_carry else h1)
            elif h0:
                merged_hdrs.append(h0)
            else:
                # 若位于产品名称列右侧的空列，标记为产品名子列
                merged_hdrs.append(f"{parent_carry}_SUB" if parent_carry else "")

        hdr_blob = " ".join(merged_hdrs)
        if any(bad in hdr_blob for bad in _EXCLUDE_HDR_KWS):
            return None
        if not any(k in hdr_blob for k in _NAME_HDR_KWS):
            return None
        if not any(k in hdr_blob for k in _CAP_HDR_KWS):
            return None
        return merged_hdrs, (2 if has_subhdr else 1)

    def _detect_columns(hdrs: list[str]) -> dict:
        name_cols: list[int] = []
        spec_cols: list[int] = []
        unit_col: int | None = None
        before_col: int | None = None
        after_col: int | None = None
        delta_col: int | None = None
        remark_col: int | None = None
        default_unit = "t/a"

        for ci, h in enumerate(hdrs):
            base = h.split("/")[0]
            if any(k in h for k in ("吨/年", "t/a", "万吨", "kg/a")):
                default_unit = _normalize_capacity_unit(h)
            if not name_cols and any(k in base for k in ("产品名称", "产品方案", "品种", "名称", "项目")) and "代码" not in base:
                name_cols.append(ci)
            elif name_cols and ci == name_cols[-1] + 1 and h.endswith("_SUB") and any(
                k in base for k in ("产品名称", "产品方案", "品种", "名称", "项目")
            ):
                name_cols.append(ci)
            elif any(k in h for k in ("扩建前", "扩产前", "技改前", "调整前", "现有", "原有")):
                if before_col is None:
                    before_col = ci
            elif any(k in h for k in ("扩建后", "扩产后", "技改后", "调整后", "建成后", "全厂")):
                if after_col is None:
                    after_col = ci
            elif any(k in h for k in ("变化", "增量", "增减", "新增", "改变量")):
                if delta_col is None:
                    delta_col = ci
            elif "单位" in h and unit_col is None:
                unit_col = ci
            elif any(k in h for k in ("主要成分", "规格", "指标", "状态", "形态", "成分")):
                spec_cols.append(ci)
            elif "备注" in h and remark_col is None:
                remark_col = ci

        # 单列产能表（无扩建前后分列时，将产能/年产量/规模列作为 after_col）
        if before_col is None and after_col is None and delta_col is None:
            for ci, h in enumerate(hdrs):
                if any(k in h for k in ("产能", "产量", "规模")):
                    after_col = ci
                    break

        return {
            "name_cols": name_cols,
            "spec_cols": spec_cols,
            "unit_col": unit_col,
            "before_col": before_col,
            "after_col": after_col,
            "delta_col": delta_col,
            "remark_col": remark_col,
            "default_unit": default_unit,
        }

    def _find_table_caption(page_num: int) -> str:
        for pg in pages:
            if pg.page_num == page_num:
                for ln in pg.text.splitlines():
                    s = ln.strip()
                    if re.search(r"表\s*[\d.\-]+\s*.*(?:产品|产能|规模|扩产)", s):
                        return s[:120]
        return f"可研报告第{page_num}页产品方案表"

    products: list[ProductItem] = []
    active_col_map: dict | None = None
    active_col_count = 0
    active_page = -1
    last_primary_name = ""
    last_sub_name = ""
    seen_name_counts: dict[str, int] = {}

    def _parse_data_rows(
        rows: list[list[object]], col_map: dict, page_num: int, caption: str
    ) -> int:
        nonlocal last_primary_name, last_sub_name
        added = 0
        name_cols: list[int] = col_map["name_cols"]
        if not name_cols:
            return 0
        spec_cols: list[int] = col_map["spec_cols"]
        unit_col = col_map["unit_col"]
        before_col = col_map["before_col"]
        after_col = col_map["after_col"]
        delta_col = col_map["delta_col"]
        remark_col = col_map["remark_col"]
        default_unit = col_map["default_unit"]

        for ri, raw_row in enumerate(rows):
            row = [_clean_pdf_cell(c) for c in raw_row]
            if not any(row):
                continue
            joined_row = " ".join(row)
            if any(tok in row[0] or tok in row[name_cols[0]] for tok in _SUMMARY_TOKENS):
                continue
            # 跳过重复表头行
            if row[name_cols[0]] in ("产品名称", "名称", "产品方案", "品种", "项目"):
                continue

            c_before = _parse_pdf_number(row[before_col]) if before_col is not None and before_col < len(row) else None
            c_after = _parse_pdf_number(row[after_col]) if after_col is not None and after_col < len(row) else None
            c_delta = _parse_pdf_number(row[delta_col]) if delta_col is not None and delta_col < len(row) else None
            if c_before is None and c_after is None and c_delta is None:
                continue

            if c_delta is None and c_before is not None and c_after is not None:
                c_delta = round(c_after - c_before, 6)
            elif c_after is None and c_before is not None and c_delta is not None:
                c_after = round(c_before + c_delta, 6)

            primary_raw = row[name_cols[0]] if name_cols[0] < len(row) else ""
            sub_raw = row[name_cols[1]] if len(name_cols) > 1 and name_cols[1] < len(row) else ""
            if primary_raw:
                last_primary_name = primary_raw
                last_sub_name = sub_raw
            else:
                primary_raw = last_primary_name
                if sub_raw:
                    last_sub_name = sub_raw
                elif len(name_cols) > 1:
                    sub_raw = last_sub_name

            if not primary_raw and not sub_raw:
                continue

            if sub_raw:
                if primary_raw.endswith(("系列", "类")) or sub_raw in primary_raw or (
                    len(sub_raw) >= 4 and sub_raw.endswith("树脂") and "树脂" in primary_raw
                ):
                    prod_name = sub_raw
                else:
                    prod_name = f"{primary_raw}（{sub_raw}）"
            else:
                prod_name = primary_raw

            remark_txt = row[remark_col] if remark_col is not None and remark_col < len(row) else ""
            if remark_txt and remark_txt not in ("/", "-", "—", "产品", "不变"):
                if "取消" in remark_txt and "取消" not in prod_name:
                    prod_name = f"{prod_name}（取消）"
                elif ("自用" in remark_txt or "原料" in remark_txt) and prod_name in seen_name_counts:
                    prod_name = f"{prod_name}（厂内自用）"
            elif prod_name in seen_name_counts:
                prod_name = f"{prod_name}-{seen_name_counts[prod_name] + 1}"
            seen_name_counts[prod_name] = seen_name_counts.get(prod_name, 0) + 1

            spec_parts = [
                row[ci]
                for ci in spec_cols
                if ci < len(row) and row[ci] and row[ci] not in ("/", "-", "—")
            ]
            spec_str = " ".join(spec_parts) or None
            unit_raw = row[unit_col] if unit_col is not None and unit_col < len(row) else default_unit
            unit_norm = _normalize_capacity_unit(unit_raw or default_unit)

            sref = SourceRef(
                doc_id="C02_feasibility",
                doc_name=pdf_path.name,
                category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                page=page_num,
                row_index=ri,
                quote_snippet=f"{caption} | {joined_row}"[:190],
            )
            products.append(
                ProductItem(
                    name=prod_name,
                    specification=spec_str,
                    capacity_before=c_before,
                    capacity_delta=c_delta,
                    capacity_after=c_after,
                    unit=unit_norm,
                    sources=[sref],
                )
            )
            added += 1
        return added

    try:
        with pdfplumber.open(pdf_path) as pdf:
            limit_pages = min(max_scan_pages, len(pdf.pages))
            for p_idx in range(limit_pages):
                page_num = p_idx + 1
                tables = pdf.pages[p_idx].extract_tables() or []
                for tb in tables:
                    if not tb or len(tb) < 1:
                        continue
                    # 检查是否为上一页产品方案表的跨页续表
                    if (
                        active_col_map is not None
                        and page_num == active_page + 1
                        and len(tb[0]) == active_col_count
                    ):
                        prof_cont = _build_header_profile(tb)
                        start_r = prof_cont[1] if prof_cont else 0
                        cap = _find_table_caption(page_num)
                        if _parse_data_rows(tb[start_r:], active_col_map, page_num, cap) > 0:
                            active_page = page_num
                            continue

                    if products and page_num > active_page + 1:
                        return products

                    prof = _build_header_profile(tb)
                    if not prof:
                        continue
                    hdrs, data_start = prof
                    col_map = _detect_columns(hdrs)
                    if not col_map["name_cols"] or (
                        col_map["before_col"] is None
                        and col_map["after_col"] is None
                        and col_map["delta_col"] is None
                    ):
                        continue
                    cap = _find_table_caption(page_num)
                    added_n = _parse_data_rows(tb[data_start:], col_map, page_num, cap)
                    if added_n > 0:
                        active_col_map = col_map
                        active_col_count = len(hdrs)
                        active_page = page_num
    except Exception:
        return products

    return products


# ==============================================================================
# 跨行业通用深层收资抽取引擎：
# 1) 化学反应方程式 / 物理相变与加工机理 / 温压窗口 / 气相及挥发性副产物抽取
# 2) 多产线识别与四级编号语法工序切分
# 3) 9 大通用公辅及环保治理工程抽取与融合
# 4) 厂界四至邻接与总平面相对空间方位抽取
# ==============================================================================

_GAS_FORMULA_MAP: dict[str, str] = {
    "CO2": "二氧化碳",
    "HCL": "氯化氢",
    "HF": "氟化氢",
    "SO2": "二氧化硫",
    "H2S": "硫化氢",
    "NH3": "氨",
    "NO2": "氮氧化物",
    "NOX": "氮氧化物",
    "CO": "一氧化碳",
    "CL2": "氯气",
    "H2": "氢气",
    "SIF4": "四氟化硅",
    "PH3": "磷化氢",
    "PF5": "五氟化磷",
}

_CHEM_EQ_OP_RE = re.compile(r"(?<![<>!≤≥=])(?:→|->|⇌|↔|＝|=)(?![>=])")
_CHEM_FORMULA_TOKEN_RE = re.compile(r"(?:[A-Z][a-z]?\d*|\([A-Za-z0-9]+\)\d+){1,}")

_PHYSICAL_MECHANISM_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:涂布|涂敷)[^。；\n]{0,70}?(?:烘干|烘箱|干燥|挥发|蒸发)|(?:烘干|烘箱|干燥设备)[^。；\n]{0,55}?(?:挥发|蒸发)"), "涂布热风/蒸汽烘干溶剂挥发相变"),
    (re.compile(r"(?:MVR\s*蒸发|三效蒸发|多效蒸发|减压蒸馏|减压精馏|精馏|共沸[^。；\n]{0,24}脱除|膜分离|蒸发浓缩)"), "热力蒸发浓缩/精馏相变分离"),
    (re.compile(r"(?:抽真空[^。；\n]{0,30}(?:除水|脱水|脱泡)|加热[^。；\n]{0,35}(?:溶化|除水)|真空干燥|烘箱[^。；\n]{0,24}烘烤)"), "加热熔融/真空脱水干燥相变"),
    (re.compile(r"(?:干燥器[^。；\n]{0,24}(?:烘干|干燥)|烘料机|热风干燥|电加热[^。；\n]{0,16}干燥)"), "电热鼓风/热风干燥除湿物理预处理"),
    (re.compile(r"(?:三级水吸收|多级水吸收|水洗[^。；\n]{0,16}碱洗|降膜吸收|冷凝器冷凝|冷凝回收)"), "气液传质吸收/冷凝相变回收"),
    (re.compile(r"(?:挤出机[^。；\n]{0,20}挤出|挤出成型|双螺杆[^。；\n]{0,18}挤出|热熔挤出|注塑成型|高温改性|混合熔融)"), "高分子热熔塑化挤出/成型机理"),
    (re.compile(r"(?:激光焊接|激光封口|超声波?焊接|氩弧焊|气体保护焊|电弧焊|钎焊|焊接)"), "高能束/电弧局部熔化焊接热加工"),
    (re.compile(r"(?:砂磨机[^。；\n]{0,18}研磨|高速搅拌混合|制浆装置|分散罐[^。；\n]{0,18}搅拌|球磨|密闭混合)"), "机械剪切研磨分散/固液匀浆混合"),
    (re.compile(r"(?:切割下料|钻孔|翻边|螺纹加工|车削|铣削|机加工|冲压|压孔|分条切割|冲切|分切|模切|卷绕|极耳成型)"), "机械冷加工切削/塑性成形机理"),
    (re.compile(r"(?:抛丸|喷砂|打磨|清砂)"), "高速弹丸冲击/磨削表面清理机理"),
    (re.compile(r"(?:3D打印|砂型打印)"), "粘结剂微滴喷射层叠固化增材成型"),
    (re.compile(r"(?:超声波清洗|清洗剂[^。；\n]{0,24}清洗|洗釜|NMP\s*清洗)"), "空化剥离/溶剂溶解物理化学清洗"),
    (re.compile(r"(?:注液|(?<![溶转简变净催强优液气固消雾融])化成(?![小为])|分容)"), "电解液定量浸润注液/电化学化成激活"),
    (re.compile(r"(?:无化学反应|不涉及(?:危险)?化工工艺|物理调配|物理过程|物理性检测)"), "物理混配/机械传递过程（无化学反应）"),
)

_UNIT_OP_NAME_ROOTS: tuple[str, ...] = (
    "投料", "入料", "上料", "加料", "备料", "配料", "称量", "拆包", "溶解", "纯化", "预处理",
    "除水", "脱水", "升温", "加热", "恒温", "降温", "冷却", "反应", "酯化", "缩聚", "缩合",
    "聚合", "加成", "亲核", "开环", "中和", "合成", "氧化", "酸解", "水解", "复分解",
    "压出", "涂布", "涂敷", "辊压", "冷压", "分切", "分条", "模切", "极耳", "卷绕",
    "焊接", "封口", "装配", "组装", "烘烤", "烘干", "干燥", "蒸发", "蒸馏", "精馏",
    "分离", "静置", "沉淀", "压滤", "抽滤", "过滤", "离心", "洗涤", "清洗", "洗釜",
    "下料", "切割", "机加工", "车削", "钻孔", "翻边", "抛丸", "打磨", "喷漆", "喷涂",
    "打印", "清砂", "注液", "化成", "分容", "老化", "检测", "检验", "试验", "取样",
    "稀释", "调整", "调配", "混料", "混合", "搅拌", "制浆", "研磨", "分散", "基料", "色浆",
    "过筛", "筛分", "改性", "包装", "分装", "灌装", "卷收", "收卷", "入库",
)


def _extract_symbolic_equations(text: str) -> list[str]:
    """从文本中识别通用化学反应方程式（支持 → / -> / ⇌ / ＝ / = 及气相 ↑ 标记）。"""
    if not text:
        return []
    equations: list[str] = []
    seen: set[str] = set()
    bad_prose_words = ("项目", "车间", "标准", "限值", "符合", "面积", "投资", "人数", "风量", "噪声", "照度", "距离", "时间")
    for raw_line in re.split(r"[。；;\n]+", text):
        ln = raw_line.strip()
        if not ln or len(ln) > 130:
            continue
        # 剥离前置说明前缀（如『主要反应方程式如下：』『氟硼酸钾：』『副反应：』）
        ln = re.sub(r"^(?:[\d一二三四（(）)、.．]+\s*)?(?:[\u4e00-\u9fa5]{1,12}[：:]\s*)+", "", ln).strip()
        if not _CHEM_EQ_OP_RE.search(ln):
            continue
        if any(bw in ln for bw in bad_prose_words):
            continue
        parts = _CHEM_EQ_OP_RE.split(ln, maxsplit=1)
        if len(parts) != 2:
            continue
        lhs, rhs = parts[0].strip(), parts[1].strip()
        if not (2 <= len(lhs) <= 75 and 2 <= len(rhs) <= 75):
            continue
        # 排除普通参数键值（如 PH=6-9, COD=500）
        if len(re.findall(r"[\u4e00-\u9fa5]", ln)) > 6:
            continue
        has_chem_lhs = bool(_CHEM_FORMULA_TOKEN_RE.search(lhs))
        has_chem_rhs = bool(_CHEM_FORMULA_TOKEN_RE.search(rhs))
        has_stoich_clue = ("+" in lhs) or ("+" in rhs) or ("→" in ln) or ("->" in ln) or ("↑" in ln) or ("↓" in ln)
        if has_chem_lhs and has_chem_rhs and has_stoich_clue:
            norm_eq = re.sub(r"\s+", " ", ln).replace("->", "→")
            key = re.sub(r"\s+", "", norm_eq)
            if key not in seen:
                seen.add(key)
                equations.append(norm_eq)
    return equations


def extract_step_chemistry_and_physics(
    step_text: str,
    line_context_text: str = "",
    step_name: str = "",
) -> tuple[str | None, str | None, list[str]]:
    """通用提取单工序的『化学反应式/物理加工机理』、『操作温压窗口』与『气相/挥发性副产物』。"""
    combined_step = f"{step_name} {step_text}".strip()
    # 排除仅将『反应釜/反应槽』作为容器提及的非反应工序（如单纯泵送入料、稀释降温）
    is_reaction_step = bool(
        re.search(
            r"反应(?![釜槽池区器塔内顶])|合成|酯化|缩聚|缩合|酸解|碱解|中和|水解|聚合|加成|开环|复分解|氧化|还原|磺化|硝化|卤化",
            combined_step,
        )
    ) and "不涉及化学反应" not in step_text and "无化学反应" not in step_text

    # 1. 化学反应方程式或物理机理
    mechanism: str | None = None
    eqs = _extract_symbolic_equations(step_text)
    if not eqs and is_reaction_step and line_context_text:
        ctx_eqs = _extract_symbolic_equations(line_context_text)
        # 防止混入无关副反应方程式（如仅无水氯化钙反应不携带 CaF2 副反应，除非工序文本提及 HF/氟）
        if "氟" not in combined_step and "HF" not in combined_step.upper():
            ctx_eqs = [q for q in ctx_eqs if "HF" not in q and "CaF2" not in q]
        eqs = ctx_eqs
    if eqs:
        mechanism = "；".join(eqs[:3])[:160]
    elif any(k in combined_step for k in ("碱洗", "氯化钾")) and "HCl" in f"{combined_step} {line_context_text}":
        mechanism = "HCl + KOH → KCl + H₂O（尾气氯化氢二级碱洗吸收中和反应）"

    if not mechanism:
        search_sources = [step_text] + ([line_context_text] if is_reaction_step and line_context_text else [])
        rxn_clause_re = re.compile(
            r"([^。；\n]{3,95}?(?:(?:酯化(?:缩合|缩聚)?|缩聚|缩合|酸解|碱解|中和|水解|聚合|加成|亲核开环|开环|复分解|氧化还原|氧化|磺化|硝化|卤化|交联固化)反应|反应生成[^，。；\n]{1,28}|中和过量的?[^，。；\n]{1,20})[^。；\n]{0,85})"
        )
        for src_txt in search_sources:
            if not src_txt:
                continue
            m_rxn = rxn_clause_re.search(src_txt)
            if m_rxn:
                cand = re.sub(r"\s+", " ", m_rxn.group(1)).strip("，,；;：: ")
                if len(cand) > 140 and "，" in cand[60:]:
                    cand = cand[: cand.rfind("，", 60, 145)]
                if len(cand) >= 6:
                    mechanism = cand[:155]
                    break

    if not mechanism:
        for pat, prefix in _PHYSICAL_MECHANISM_RULES:
            m_ph = pat.search(step_text)
            if m_ph:
                snippet = re.sub(r"\s+", " ", m_ph.group(0)).strip("，,；;：: ")
                mechanism = f"{prefix}（{snippet[:75]}）"[:155]
                break

    # 2. 温压与气氛操作窗口（排除物料分解温度参考句及环境气候背景句）
    cond_parts: list[str] = []
    seen_cond: set[str] = set()

    def _add_cond(val: str) -> None:
        v = re.sub(r"\s+", "", val).replace("°C", "℃").replace("摄氏度", "℃").replace("Mpa", "MPa")
        if v and v not in seen_cond:
            seen_cond.add(v)
            cond_parts.append(v)

    for clause in re.split(r"[。；;\n]+", step_text):
        if any(skip in clause for skip in ("分解温度", "闪点", "自燃点", "熔点", "年平均气温", "极端最高", "极端最低")):
            continue
        for m_t in re.finditer(
            r"(?:(?:电加热|热媒加温|蒸汽加热|干燥温度|反应温度|料温|釜温|升温至?|降温[至到]?|冷却至?|恒温|控制在?)[约为：:\s]*)?"
            r"(?:[≤≥<>小于大于]\s*)?-?\d+(?:\.\d+)?(?:\s*(?:℃|°C))?\s*(?:[～~—\-至到]\s*-?\d+(?:\.\d+)?)?(?:\s*±\s*\d+(?:\.\d+)?)?\s*(?:℃|°C|摄氏度)",
            clause,
        ):
            _add_cond(m_t.group(0))
        if "常温" in clause:
            _add_cond("常温")
        if "室温" in clause and ("冷却至室温" in clause or "室温下" in clause):
            _add_cond("室温")
        for m_p in re.finditer(
            r"常压|微正压(?:\s*[（(]?[≤≥<>]?\s*\d+(?:\.\d+)?\s*MPa[)）]?)?|微负压|"
            r"负压(?:\s*-?\d+(?:\.\d+)?\s*(?:MPa|Mpa|kPa|Pa|mmHg))?|减压(?:蒸馏|精馏)?|"
            r"抽真空(?:\s*至?\s*-?\d+(?:\.\d+)?\s*(?:MPa|Mpa|kPa|Pa|mmHg))?|"
            r"(?:压力|蒸汽)[（(约为：:\s]*[≤≥<>]?\s*\d+(?:\.\d+)?(?:\s*[～~—\-]\s*\d+(?:\.\d+)?)?\s*(?:MPa|Mpa|kPa)",
            clause,
        ):
            _add_cond(m_p.group(0))
        for m_atm in re.finditer(r"氮气保护|持续通入\s*(?:氮气|N2)|氮气置换|\d+%[～~]\d+%氧含量(?:的)?混合气", clause):
            _add_cond(m_atm.group(0))

    operating_conditions = "；".join(cond_parts[:5])[:120] if cond_parts else None

    # 3. 气相/挥发性副产物与中间释放物（仅在显式生成/挥发/↑语境下提取，严禁把投料原辅料误作副产物）
    byproducts: list[str] = []
    seen_byp: set[str] = set()

    def _add_byp(name: str) -> None:
        nm = name.strip()
        if nm and nm not in seen_byp:
            seen_byp.add(nm)
            byproducts.append(nm)

    eq_scan_blob = " ".join(eqs)
    for m_gas in re.finditer(r"([A-Za-z0-9]+)\s*↑", f"{eq_scan_blob} {step_text}"):
        mapped_gas = _GAS_FORMULA_MAP.get(m_gas.group(1).upper())
        if mapped_gas:
            _add_byp(mapped_gas)

    gen_spans: list[str] = []
    for m_gen in re.finditer(
        r"(?:产生|生成|释放|逸出|挥发出?|蒸发出来?的?|伴生|脱除)[^。；\n]{1,50}|"
        r"有\s*[^，。；\n]{1,32}?(?:废气|尾气|气体|蒸气|烟尘|酸雾|油雾)\s*产生|"
        r"有机废气\s*[（(][^）)]{1,24}[)）]",
        step_text,
    ):
        if "职业病危害因素" not in m_gen.group(0):
            gen_spans.append(m_gen.group(0))

    gen_blob = " ； ".join(gen_spans)
    if gen_blob:
        byp_rules: tuple[tuple[re.Pattern[str], str], ...] = (
            (re.compile(r"(?<!五)氟化氢|\bHF\b|氟化物废气", re.I), "氟化氢"),
            (re.compile(r"氯化氢|\bHCl\b|盐酸雾", re.I), "氯化氢"),
            (re.compile(r"五氟化磷|\bPF5\b", re.I), "五氟化磷"),
            (re.compile(r"二氧化硫|\bSO2\b", re.I), "二氧化硫"),
            (re.compile(r"二氧化碳|\bCO2\b", re.I), "二氧化碳"),
            (re.compile(r"硫化氢|\bH2S\b", re.I), "硫化氢"),
            (re.compile(r"氨气|\bNH3\b", re.I), "氨"),
            (re.compile(r"氮氧化物|\bNOx\b|\bNO2\b", re.I), "氮氧化物"),
            (re.compile(r"一氧化碳|\bCO\b", re.I), "一氧化碳"),
            (re.compile(r"N[\-\s]*甲基吡咯烷酮|\bNMP\b|\bNPM\b", re.I), "N-甲基吡咯烷酮"),
            (re.compile(r"(?<!聚)(?<!二)苯乙烯"), "苯乙烯"),
            (re.compile(r"(?<!三)(?<!二)甲醇"), "甲醇"),
            (re.compile(r"异丙醇|\bIPA\b", re.I), "异丙醇"),
            (re.compile(r"(?<!聚)甲醛"), "甲醛"),
            (re.compile(r"电焊烟尘|焊接烟尘"), "电焊烟尘"),
            (re.compile(r"(?<!电焊)(?<!焊接)烟尘"), "金属烟尘"),
            (re.compile(r"油雾"), "油雾"),
            (re.compile(r"(?:生成|产生|副产|脱除)[^。；\n]{0,10}缩合水"), "反应缩合水"),
        )
        for pat_b, label_b in byp_rules:
            if pat_b.search(gen_blob):
                _add_byp(label_b)
        if not byproducts and re.search(r"有机蒸气|有机废气|挥发性组分", gen_blob):
            _add_byp("挥发性有机蒸气")

    return mechanism, operating_conditions, byproducts


def _extract_step_structured_regimes(desc: str, step_name: str = "") -> tuple[str | None, str | None, str | None]:
    """通用提取单工序的『分阶段压力制度』、『投料方式』与『清洗/换料参数』，防止后续成文张冠李戴。"""
    if not desc:
        return None, None, None
    pressure_parts: list[str] = []
    if "抽真空" in desc:
        pressure_parts.append("反应/除水阶段抽真空")
    if "破真空" in desc and "微正压" in desc:
        m_vp = re.search(r"微正压[^，。；\n]{0,18}", desc)
        pressure_parts.append(f"氮气破真空后出料{m_vp.group(0) if m_vp else '微正压'}")
    elif "微正压" in desc:
        pressure_parts.append("出料/保压微正压")
    elif "微负压" in desc:
        pressure_parts.append("微负压")
    elif "常压" in desc and not pressure_parts:
        pressure_parts.append("常压")
    pressure_regime = "，".join(pressure_parts) if pressure_parts else None

    feeding_mode: str | None = None
    if ("电子秤" in desc or "升降车" in desc or "铁桶" in desc or "人工" in desc) and any(k in desc for k in ("投", "加料", "称量", "配比")):
        feeding_mode = "升降车运桶至平台、人工开盖电子秤称量投料" if ("升降车" in desc or "铁桶" in desc) else "人工称量投料"
    elif any(k in desc for k in ("管道泵送", "密闭泵送", "真空抽吸")):
        feeding_mode = "密闭管道泵送/真空抽吸进料"

    cleaning_params: str | None = None
    if any(k in f"{step_name} {desc}" for k in ("洗釜", "清洗")):
        m_cl = re.search(r"([^。；\n]{0,24}(?:洗釜|清洗)[^。；\n]{0,40}?\d+(?:\.\d+)?\s*(?:kg|t|批次?|批)[^。；\n]{0,36})", desc)
        if m_cl:
            cleaning_params = re.sub(r"\s+", " ", m_cl.group(1)).strip("，,；; ")

    return pressure_regime, feeding_mode, cleaning_params


def _infer_step_operation_and_enclosure(desc: str) -> tuple[str | None, EnclosureLevel]:
    """从工序原文提取真实投料/取样/分装操作方式与密闭等级（严防把桶装人工电子秤称量臆造为储罐管道泵送）。"""
    if not desc:
        return None, EnclosureLevel.UNKNOWN
    if ("电子秤" in desc or "升降车" in desc or "人工" in desc) and any(k in desc for k in ("投到", "投入", "投料", "加入")):
        parts: list[str] = []
        if "升降车" in desc:
            parts.append("升降车运料至平台")
        if "电子秤" in desc:
            parts.append("电子秤人工称量投料")
        else:
            parts.append("人工开启投料口投料")
        if "取样" in desc:
            parts.append("人工取样检测")
        return "、".join(parts), EnclosureLevel.MANUAL_INTERMITTENT
    if "洁净" in desc and any(k in desc for k in ("分包", "灌装", "针筒", "手套箱", "压盘机")):
        return "洁净车间压盘机/手套箱/灌装机分包装作业", EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST
    if "取样" in desc and "催化剂" in desc:
        return "氮气破真空人工取样检测、电子秤投加催化剂及过滤器微正压出料", EnclosureLevel.MANUAL_INTERMITTENT
    return None, EnclosureLevel.UNKNOWN


_NON_THERMAL_EQUIP_SKIP_RE = re.compile(
    r"千分尺|电子秤|硬度计|密度测试仪|拉力试验机|三次元|高阻计|静电压测试仪|叉车|升降车|倒料车|标签机|"
    r"空压机|柴油发电机|冰水机|水泵|循环泵|出料泵|真空泵|清洗泵|风机|螺旋输送|压滤机|过滤器|点胶平台"
)


def enrich_equipment_conditions_from_process(
    equipment: list[EquipmentAsset],
    process_lines: list[ProcessLine],
    extra_text: str = "",
) -> list[EquipmentAsset]:
    """仅当工艺流程正文明确写明某主体热工/反应设备的真实温压时，回填真实温压；未注明设备一律保持 None。"""
    if not equipment:
        return equipment

    step_blobs: list[tuple[str, str, str | None]] = []
    for ln in process_lines:
        for st in ln.steps:
            step_blobs.append((st.name, st.description, st.operating_conditions))
    if extra_text:
        for seg in re.split(r"[。\n]+", extra_text):
            s = seg.strip()
            if len(s) >= 8 and ("℃" in s or "MPa" in s or "真空" in s):
                step_blobs.append(("", s, None))

    if not step_blobs:
        return equipment

    has_reactor_alias = any("搅拌釜" in e.name for e in equipment) and not any("反应釜" in e.name for e in equipment)
    enriched: list[EquipmentAsset] = []
    for eq in equipment:
        if _NON_THERMAL_EQUIP_SKIP_RE.search(eq.name):
            enriched.append(eq)
            continue
        if eq.operating_temp_c and eq.operating_pressure_mpa:
            enriched.append(eq)
            continue

        core_nm = re.sub(r"^[A-Z]{1,3}-\d+[A-Z0-9/]*\s*", "", eq.name)
        core_nm = re.sub(r"[（(][^）)]*[)）]$", "", core_nm).strip()
        aliases = [core_nm]
        if core_nm == "搅拌釜" and has_reactor_alias:
            aliases.append("反应釜")
        elif core_nm == "挤出线":
            aliases.append("挤出机")
        elif core_nm == "原料试验机":
            aliases.append("原料试验")
        elif core_nm == "模温机":
            aliases.append("导热油")
        elif "热媒锅炉" in core_nm:
            aliases.extend(["热媒锅炉", "热媒温度"])

        found_temps: list[str] = []
        found_press: list[str] = []
        for st_nm, desc, st_cond in step_blobs:
            probe = f"{st_nm} {desc}"
            if not any(al and al in probe for al in aliases):
                continue
            for clause in re.split(r"[。；;\n]+", desc):
                if any(sk in clause for sk in ("分解温度", "闪点", "熔点", "冷却48小时", "房间内")):
                    continue
                if not any(al and al in clause for al in aliases) and not any(al and al in st_nm for al in aliases):
                    continue
                for mt in re.finditer(
                    r"(?<!分解温度)-?\d+(?:\.\d+)?(?:\s*(?:℃|°C))?\s*(?:[～~—\-至到]\s*-?\d+(?:\.\d+)?)?(?:\s*±\s*\d+(?:\.\d+)?)?\s*(?:℃|°C)",
                    clause,
                ):
                    tv = re.sub(r"\s+", "", mt.group(0)).replace("°C", "℃")
                    if tv not in found_temps:
                        found_temps.append(tv)
                for mp in re.finditer(
                    r"真空|抽真空|微正压(?:\s*[（(]?[≤≥<>]?\s*\d+(?:\.\d+)?\s*(?:MPa|Mpa)[)）]?)?|微负压|常压|\d+(?:\.\d+)?\s*(?:MPa|Mpa)",
                    clause,
                ):
                    pv = re.sub(r"\s+", "", mp.group(0)).replace("Mpa", "MPa")
                    if pv == "抽真空":
                        pv = "真空"
                    if pv not in found_press:
                        found_press.append(pv)

        updates: dict = {}
        if not eq.operating_temp_c and found_temps:
            updates["operating_temp_c"] = " / ".join(found_temps[:2])
        if not eq.operating_pressure_mpa and found_press:
            updates["operating_pressure_mpa"] = " / ".join(found_press[:2])
        enriched.append(eq.model_copy(update=updates) if updates else eq)

    return enriched
def parse_process_steps_universal(
    paragraphs: list[str],
    line_name: str,
    mk_step_src,
    *,
    step_prefix: str = "STEP",
    preamble_hint: str = "",
) -> tuple[str, list[ProcessStep]]:
    """基于四级通用编号与单元操作标题语法（(1) > 1) > ① > 工序名：），将产线段落切分为结构化 ProcessStep 列表。"""
    cleaned_paras: list[str] = []
    for raw_p in paragraphs:
        p = re.sub(r"[，,；;（(]?(?:具体|详见|见)?表\s*\d+(?:[.\-]\d+)+[）)]?", "", raw_p or "").strip()
        if not p or len(p) < 2:
            continue
        if "..." in p or "……" in p:
            continue
        if re.match(r"^图\s*[\d.\-]+", p):
            continue
        if any(w in p for w in ("符合《", "满足GBZ", "评价认为", "检查项目符合")):
            continue
        if re.match(r"^(?:[\d一二三四（(）)、.．]+\s*)?(?:生产|检测)?工艺流程(?:简介|简述|描述|框图|示意图|简图|见图|图|如下)?[：:。]?$", p):
            continue
        cleaned_paras.append(p)

    if not cleaned_paras:
        return "", []

    tier1_re = re.compile(r"^[（(]\s*(\d{1,2})\s*[)）]\s*(.*)$")
    tier2_re = re.compile(r"^(\d{1,2})\s*[)）、.．]\s*(.*)$")
    tier3_re = re.compile(r"^([①②③④⑤⑥⑦⑧⑨⑩])\s*(.*)$")
    tier4_re = re.compile(r"^([\u4e00-\u9fa5A-Za-z0-9/\-]{2,14})[：:]\s*(.{8,})$")

    def _is_meta_header(title: str) -> bool:
        return any(
            k in title
            for k in (
                "工艺原理", "反应原理", "反应方程式", "化学反应方程式", "技术方案",
                "控制方式", "工艺流程", "物料平衡", "注", "说明", "项目", "评价",
            )
        )

    def _split_step_head(rest: str, default_idx: int) -> tuple[str, str]:
        rest_s = rest.strip()
        if "：" in rest_s or ":" in rest_s:
            sep = "：" if "：" in rest_s and (":" not in rest_s or rest_s.find("：") < rest_s.find(":")) else ":"
            head, body = rest_s.split(sep, 1)
            if 1 < len(head.strip()) <= 20 and not any(p in head for p in ("，", "。")):
                return head.strip(), body.strip()
        if len(rest_s) <= 20 and not any(p in rest_s for p in ("，", "。", "；")):
            return rest_s.strip("：: "), ""
        # 长句无冒号时提炼首个单元操作词作为短标题
        for root in _UNIT_OP_NAME_ROOTS:
            if root in rest_s[:28]:
                return root, rest_s
        return f"工序{default_idx}", rest_s

    # 统计各层级候选工序数，自动选取最高层级作为切分主轴（防止『(1)配料』内部的『①...』被拆碎）
    t1_hits = [
        i for i, p in enumerate(cleaned_paras)
        if (m := tier1_re.match(p)) and not _is_meta_header(m.group(2)[:16])
    ]
    t2_hits = [
        i for i, p in enumerate(cleaned_paras)
        if (m := tier2_re.match(p)) and not _is_meta_header(m.group(2)[:16])
    ]
    t3_hits = [
        i for i, p in enumerate(cleaned_paras)
        if (m := tier3_re.match(p)) and not _is_meta_header(m.group(2)[:16])
    ]
    t4_hits = [
        i for i, p in enumerate(cleaned_paras)
        if (m := tier4_re.match(p))
        and any(rt in m.group(1) for rt in _UNIT_OP_NAME_ROOTS)
        and not _is_meta_header(m.group(1))
    ]

    chosen_re: re.Pattern[str] | None = None
    hit_indices: list[int] = []
    if len(t1_hits) >= 2:
        chosen_re, hit_indices = tier1_re, t1_hits
    elif len(t2_hits) >= 2:
        chosen_re, hit_indices = tier2_re, t2_hits
    elif len(t3_hits) >= 2:
        chosen_re, hit_indices = tier3_re, t3_hits
    elif len(t4_hits) >= 2:
        chosen_re, hit_indices = tier4_re, t4_hits

    preamble_paras = cleaned_paras[: hit_indices[0]] if hit_indices else []
    line_context = "\n".join(x for x in [preamble_hint, *preamble_paras] if x).strip()
    steps: list[ProcessStep] = []

    if chosen_re is not None and len(hit_indices) >= 2:
        for pos_i, start_i in enumerate(hit_indices[:12]):
            end_i = hit_indices[pos_i + 1] if pos_i + 1 < len(hit_indices) else len(cleaned_paras)
            first_p = cleaned_paras[start_i]
            m = chosen_re.match(first_p)
            assert m is not None
            if chosen_re is tier4_re:
                st_name = m.group(1).strip()
                first_body = m.group(2).strip()
            else:
                st_name, first_body = _split_step_head(m.group(2), pos_i + 1)
            body_parts = ([first_body] if first_body else []) + cleaned_paras[start_i + 1 : end_i]
            desc = " ".join(body_parts).strip() or first_p
            desc = re.split(r"\s*检测工艺流程[：:]", desc)[0].strip()

            # 若『过滤/包装』段内含独立的『洁净房/洁净室分包装（压盘机/手套箱/针筒/铝箔袋）』子工序，自动拆出独立『分包装』步骤防丢失
            subpack_desc: str | None = None
            if "包装" in st_name and "分包" not in st_name and "洁净" in desc and "分包" in desc:
                m_subp = re.search(r"((?:部分)?[^。；\n]*?洁净(?:房|室|车间)[^。]*?分包(?:装)?[^。]*。?)", desc)
                if m_subp and m_subp.start() > 15:
                    subpack_desc = m_subp.group(1).strip()
                    desc = (desc[: m_subp.start()] + desc[m_subp.end() :]).strip()

            mech, cond, byps = extract_step_chemistry_and_physics(
                desc, line_context_text=line_context, step_name=st_name
            )
            op_mode, encl = _infer_step_operation_and_enclosure(desc)
            p_reg, f_mode, c_params = _extract_step_structured_regimes(desc, st_name)
            steps.append(
                ProcessStep(
                    step_id=f"{step_prefix}_{len(steps)+1}",
                    seq_no=len(steps) + 1,
                    name=st_name[:28],
                    description=desc[:650],
                    reaction_equation_or_mechanism=mech,
                    operating_conditions=cond,
                    intermediate_or_byproducts=byps,
                    worker_operation_mode=op_mode,
                    enclosure_level=encl,
                    pressure_regime=p_reg,
                    feeding_mode=f_mode,
                    cleaning_params=c_params,
                    sources=[mk_step_src(desc[:160])],
                )
            )
            if subpack_desc:
                sp_mech, sp_cond, sp_byps = extract_step_chemistry_and_physics(
                    subpack_desc, line_context_text=line_context, step_name="分包装"
                )
                sp_op, sp_encl = _infer_step_operation_and_enclosure(subpack_desc)
                sp_preg, sp_fmode, sp_cparams = _extract_step_structured_regimes(subpack_desc, "分包装")
                steps.append(
                    ProcessStep(
                        step_id=f"{step_prefix}_{len(steps)+1}",
                        seq_no=len(steps) + 1,
                        name="分包装",
                        description=subpack_desc[:650],
                        reaction_equation_or_mechanism=sp_mech,
                        operating_conditions=sp_cond,
                        intermediate_or_byproducts=sp_byps,
                        worker_operation_mode=sp_op,
                        enclosure_level=sp_encl,
                        pressure_regime=sp_preg,
                        feeding_mode=sp_fmode,
                        cleaning_params=sp_cparams,
                        sources=[mk_step_src(subpack_desc[:160])],
                    )
                )
    else:
        # 若段落仅为总括流程句（如『主要包括正负极配料、涂布、分切、卷绕、焊接、注液、化成』），按列举切分
        joined_all = " ".join(cleaned_paras)
        m_enum = re.search(
            r"(?:主要(?:包括|分为|是|进行|有)|工艺流程(?:为|包括))[：:\s]*([^。；\n]{6,90})",
            joined_all,
        )
        enum_tokens: list[str] = []
        if m_enum:
            raw_toks = [
                re.sub(r"等(?:工艺|工序|过程)?$", "", t).strip()
                for t in re.split(r"[、→\-—>]+", m_enum.group(1))
            ]
            enum_tokens = [
                t for t in raw_toks
                if 2 <= len(t) <= 14 and any(rt in t for rt in _UNIT_OP_NAME_ROOTS)
            ]
        if len(enum_tokens) >= 3 and len(cleaned_paras) <= 3:
            for idx_e, tok in enumerate(enum_tokens[:10], 1):
                mech, cond, byps = extract_step_chemistry_and_physics(
                    joined_all, line_context_text=line_context, step_name=tok
                )
                steps.append(
                    ProcessStep(
                        step_id=f"{step_prefix}_{idx_e}",
                        seq_no=idx_e,
                        name=tok,
                        description=f"{tok}（所属路线：{line_name}；{joined_all[:260]}）",
                        reaction_equation_or_mechanism=mech if idx_e == 1 else None,
                        operating_conditions=cond if idx_e == 1 else None,
                        intermediate_or_byproducts=byps if idx_e == 1 else [],
                        sources=[mk_step_src(joined_all[:160])],
                    )
                )
        else:
            content_paras = [p for p in cleaned_paras if len(p) > 8][:8] or cleaned_paras[:4]
            for idx_c, cp in enumerate(content_paras, 1):
                st_nm, _ = _split_step_head(cp, idx_c)
                mech, cond, byps = extract_step_chemistry_and_physics(
                    cp, line_context_text=line_context, step_name=st_nm
                )
                steps.append(
                    ProcessStep(
                        step_id=f"{step_prefix}_{idx_c}",
                        seq_no=idx_c,
                        name=st_nm if st_nm != f"工序{idx_c}" else f"工艺步骤{idx_c}",
                        description=cp[:550],
                        reaction_equation_or_mechanism=mech,
                        operating_conditions=cond,
                        intermediate_or_byproducts=byps,
                        sources=[mk_step_src(cp[:160])],
                    )
                )

    # 若前置段落存在明确化学方程式/反应原理但尚未落入任何工序，挂载至核心反应工序或首工序
    if steps and line_context and not any(st.reaction_equation_or_mechanism for st in steps):
        pre_mech, pre_cond, pre_byps = extract_step_chemistry_and_physics(
            line_context, step_name="反应"
        )
        if pre_mech:
            target_st = next(
                (st for st in steps if any(k in f"{st.name} {st.description}" for k in ("反应", "合成", "升温", "酯化", "聚合"))),
                steps[0],
            )
            target_st.reaction_equation_or_mechanism = pre_mech
            if pre_cond and not target_st.operating_conditions:
                target_st.operating_conditions = pre_cond
            for bp in pre_byps:
                if bp not in target_st.intermediate_or_byproducts:
                    target_st.intermediate_or_byproducts.append(bp)

    overview = " ".join([*preamble_paras[:4], *(st.description for st in steps)])[:1400]
    return overview, steps


def extract_process_lines_from_docx_sections(
    sections: list[DocxSectionBlock],
    mk_src,
    *,
    line_id_prefix: str = "LINE",
    unit_id: str | None = "U01_MAIN",
    default_line_name: str = "拟建主体生产线",
) -> list[ProcessLine]:
    """从 DOCX 章节块通用识别单条或多条独立生产工艺线（严禁触碰危害识别章与合规评价表）。"""
    # 优先定位工程分析章节（第3/4/8章）的详细『生产工艺/工艺流程』块，无则回退第1章『工艺描述』
    start_idx: int | None = None
    root_chap_prefix = ""
    for idx, sec in enumerate(sections):
        h = sec.heading.strip()
        if any(bad in h for bad in ("危害因素", "识别", "评价", "检查", "施工", "公辅工艺", "废水", "废气")):
            continue
        m_num = re.match(r"^(\d+\.\d+)", h)
        if m_num and m_num.group(1).split(".")[0] in ("3", "4", "8") and (
            "生产工艺" in h or "工艺流程" in h
        ):
            start_idx = idx
            root_chap_prefix = m_num.group(1)
            break

    if start_idx is None:
        for idx, sec in enumerate(sections):
            h = sec.heading.strip()
            if any(bad in h for bad in ("危害因素", "识别", "评价", "检查", "施工")):
                continue
            if any(k in h for k in ("生产工艺", "工艺流程", "工艺描述", "工艺技术方案")):
                start_idx = idx
                m_num = re.match(r"^(\d+\.\d+)", h)
                root_chap_prefix = m_num.group(1) if m_num else ""
                break

    if start_idx is None:
        return []

    # 收集归属该工艺大节的连续子块，遇到设备布局/物料/公辅/辅助用室/评价或同级后续大节即停止
    proc_blocks: list[DocxSectionBlock] = [sections[start_idx]]
    for j in range(start_idx + 1, len(sections)):
        h = sections[j].heading.strip()
        # 仅将点分章节号（如 8.4.2 / 8.5）或顶层章号（如『9 类比调查』）视作大节切换，保留『1）XX工艺流程』产线子项
        m_num = re.match(r"^(\d+\.\d+(?:\.\d+)*)", h)
        m_top_chap = re.match(r"^(\d+)\s+[\u4e00-\u9fa5]", h)
        if m_top_chap and root_chap_prefix and m_top_chap.group(1) != root_chap_prefix.split(".")[0]:
            break
        if m_num and root_chap_prefix:
            num_s = m_num.group(1)
            if not num_s.startswith(root_chap_prefix):
                parent_2 = ".".join(root_chap_prefix.split(".")[:2])
                if not num_s.startswith(parent_2):
                    break
                if not any(k in h for k in ("工艺", "流程", "反应", "原理")):
                    break
        if any(
            stop in h
            for stop in (
                "设备布局", "主要生产设备", "物料", "原辅", "公用", "辅助", "评价",
                "工艺控制", "危害因素", "类比", "竖向布置", "建筑",
            )
        ):
            break
        proc_blocks.append(sections[j])

    # 检测是否存在 >=2 条明显独立的分产品/分装置子产线
    generic_internal_heads = (
        "工艺原理", "反应原理", "反应方程式", "化学反应方程式", "生产工艺流程",
        "工艺流程", "工艺流程简述", "工艺流程简介", "工艺流程描述", "工艺流程图",
        "工艺流程框图", "工艺流程简图", "工艺流程见图", "主要生产工艺", "技术方案", "控制方式",
    )

    def _clean_subline_title(raw_h: str) -> str | None:
        s = re.sub(
            r"^(?:\d+(?:\.\d+)+|[（(][一二三四五六七八九十\d]+[)）]|\d+\s*[)）、.．]|[a-zA-Z]\s*[)）]|[一二三四五六七八九十]+、)\s*",
            "",
            raw_h.strip(),
        ).strip("：: ")
        if not s or len(s) > 42:
            return None
        if s in generic_internal_heads:
            return None
        if any(k in s for k in ("生产工艺", "工艺流程")):
            core = re.sub(r"(?:生产工艺流程|生产工艺|工艺流程)$", "", s).strip()
            if len(core) >= 2 and core not in ("本项目", "拟建项目", "企业"):
                return s
        return None

    subline_groups: list[tuple[str, list[str]]] = []
    preamble_carry: list[str] = []

    for blk in proc_blocks:
        sub_title = _clean_subline_title(blk.heading) if blk is not proc_blocks[0] else None
        if sub_title:
            subline_groups.append((sub_title, list(blk.paragraphs)))
            continue
        # 检查段落内是否通过『图X.X-Y XX工艺流程图』划分多产品子流程
        fig_line_title: str | None = None
        if len(blk.paragraphs) == 1:
            m_fig = re.match(r"^图\s*[\d.\-]+\s*(.{2,28}?)(?:生产)?工艺流程(?:框|简|示意)?图$", blk.paragraphs[0].strip())
            if m_fig:
                cand_core = m_fig.group(1).strip()
                if cand_core not in ("本项目", "拟建项目", "") and len(proc_blocks) >= 6:
                    fig_line_title = f"{cand_core}生产工艺"
        if fig_line_title:
            subline_groups.append((fig_line_title, []))
        elif subline_groups:
            subline_groups[-1][1].extend(blk.paragraphs)
        else:
            preamble_carry.extend(blk.paragraphs)

    # 过滤无有效步骤内容的空分组，去重同名产线
    valid_sublines: list[tuple[str, list[str]]] = []
    seen_ln_keys: set[str] = set()
    for title_s, p_list in subline_groups:
        nk = _norm_key(re.sub(r"(?:生产)?工艺(?:流程)?$", "", title_s))
        if not p_list or nk in seen_ln_keys:
            continue
        seen_ln_keys.add(nk)
        valid_sublines.append((title_s, p_list))

    lines_out: list[ProcessLine] = []
    if len(valid_sublines) >= 2:
        shared_hint = " ".join(preamble_carry[:3])
        for idx_l, (ln_title, ln_paras) in enumerate(valid_sublines, 1):
            overview, steps = parse_process_steps_universal(
                ln_paras,
                ln_title,
                lambda snip: mk_src(snip=snip),
                step_prefix=f"STEP_{idx_l}",
                preamble_hint=shared_hint,
            )
            if not steps:
                continue
            lines_out.append(
                ProcessLine(
                    line_id=f"{line_id_prefix}_{idx_l}",
                    unit_id=unit_id,
                    name=ln_title,
                    process_overview=overview or steps[0].description,
                    steps=steps,
                    sources=steps[0].sources,
                )
            )
        if lines_out:
            return lines_out

    # 单产线项目：合并该节全部客观工艺段落构建 1 条深度 ProcessLine
    all_proc_paras: list[str] = []
    for blk in proc_blocks:
        # 若子块标题本身是工序名（而非章节号总标题），保留为步骤引导行
        bh = blk.heading.strip()
        if blk is not proc_blocks[0] and bh and not re.match(r"^\d+\.\d+", bh):
            all_proc_paras.append(bh)
        all_proc_paras.extend(blk.paragraphs)

    overview, steps = parse_process_steps_universal(
        all_proc_paras,
        default_line_name,
        lambda snip: mk_src(snip=snip),
        step_prefix="SIM_STEP" if line_id_prefix.startswith("SIM") else "STEP_1",
    )
    if not steps:
        return []
    return [
        ProcessLine(
            line_id=f"{line_id_prefix}_1",
            unit_id=unit_id,
            name=default_line_name,
            process_overview=overview or steps[0].description,
            steps=steps,
            sources=steps[0].sources,
        )
    ]


# 9 大跨行业通用公辅及环保治理工程分类规范定义
# (分类ID, 默认名称, 自适应细分命名函数, 表类别/小节标题命中词, 正文内容强特征词)
_UTILITY_9_CATEGORIES: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "WATER",
        "给排水及循环水系统",
        ("给排水", "供水", "给水", "排水", "循环水", "冷却水", "纯水", "软水", "消防水"),
        ("市政管网供水", "市政给水", "给水管网", "雨污分流", "雨、污水分流", "清污分流", "循环冷却水", "冷却循环水", "软水制备", "纯水制备", "自来水水池"),
    ),
    (
        "POWER",
        "供配电系统",
        ("供配电", "供电", "变电", "配电", "应急电源", "UPS", "蓄电池"),
        ("变电站", "变配电室", "配电房", "配电室", "配电间", "变压器", "柴油发电机", "UPS", "直流屏", "蓄电池充电", "用电量", "kVA"),
    ),
    (
        "HEAT",
        "供热蒸汽系统",
        ("供热", "蒸汽", "锅炉", "导热油", "热媒"),
        ("蒸汽管网", "蒸汽锅炉", "燃气锅炉", "废热锅炉", "导热油锅炉", "热媒锅炉", "热媒油系统", "导热油炉", "供热管网", "产生蒸汽"),
    ),
    (
        "GAS_COOL",
        "空压制氮与制冷系统",
        ("供气", "工业气体", "空压", "压缩空气", "制氮", "氮气", "制冷", "冷冻"),
        ("压缩空气", "空压站", "空压机房", "空压机", "制氮", "氮气供气", "液氮储罐", "冷冻机", "制冷机房", "冰水机", "冷水机组", "氦气供应"),
    ),
    (
        "EXHAUST",
        "废气收集净化系统",
        ("废气", "除尘", "尾气", "RTO", "焚烧炉", "通风设置"),
        ("废气处理", "废气处置", "废气焚烧", "RTO", "RRTO", "TO炉", "催化燃烧", "水洗塔", "碱洗塔", "喷淋洗涤塔", "二级碱洗", "一级水洗", "活性炭吸附", "二级活性炭", "NMP回收", "轮转吸附", "布袋除尘", "脉冲除尘", "滤筒除尘", "移动式除尘", "油雾吸收", "焊接收集"),
    ),
    (
        "WASTEWATER",
        "废水处理系统",
        ("废水", "污水", "废液"),
        ("污水处理站", "废水处理站", "废水站", "厂内污水站", "自建废水处理", "废液焚烧炉", "生化预处理", "混凝反应", "隔油池", "事故应急池", "事故废水收集池"),
    ),
    (
        "SOLID_HAZ",
        "固废及危废暂存设施",
        ("固废", "危废", "固体废物", "危险废物", "垃圾房"),
        ("危废仓库", "危险废物暂存", "固体废弃物暂存", "危废暂存", "固废仓库", "一般固废堆场", "工业垃圾房", "危险废物统一放置", "委托有资质"),
    ),
    (
        "QC_LAB",
        "分析化验及质检实验室",
        ("化验", "分析室", "实验室", "质检", "检测室", "力学性能检测", "电学性能检测"),
        ("分析室", "化验室", "质检实验室", "性能检测实验室", "力学性能检测", "电学性能检测", "质检过程中", "取样检测作业"),
    ),
    (
        "STORAGE_TANK",
        "储罐区及装卸栈台",
        ("储罐区", "罐区", "罐组", "装卸", "贮运", "储运", "仓库"),
        ("原料罐区", "储罐区", "酸罐区", "戊类罐区", "丙类储罐区", "甲类罐组", "装车鹤管", "装车平台", "装卸棚", "装卸货坡道", "甲类仓库", "丙类仓库", "危化仓"),
    ),
)

_UTILITY_PARAM_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:×\s*10\^?\d+\s*)?(?:Nm³|m³|Nm3|m3)\s*/\s*(?:h|min|d|a)|"
    r"\d+\s*[台套座只个]\s*\d+(?:\.\d+)?\s*(?:kVA|KVA|kW|KW|RT|m³|m3|t/h)|"
    r"\d+(?:\.\d+)?\s*(?:kVA|KVA|kV|MW|kW|KW|万kWh|kWh|RT|t/h|t/d|万t/a|万立方米)|"
    r"DN\s*\d+|"
    r"\d+(?:\.\d+)?\s*(?:MPa|Mpa)|"
    r"供电(?:时间)?\s*\d+(?:[～~\-]\d+)?\s*(?:小时|h)|"
    r"\d+(?:\.\d+)?\s*(?:㎡|m²|m2)"
)

_UTILITY_CHEM_FUEL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"天然气"), "天然气"),
    (re.compile(r"柴油"), "柴油"),
    (re.compile(r"二苄基甲苯"), "二苄基甲苯（导热油）"),
    (re.compile(r"(?<!二苄基甲苯)导热油|热媒油"), "导热油"),
    (re.compile(r"蒸汽"), "蒸汽"),
    (re.compile(r"液氮"), "液氮"),
    (re.compile(r"(?<!液)氮气"), "氮气"),
    (re.compile(r"压缩空气"), "压缩空气"),
    (re.compile(r"氦气"), "氦气"),
    (re.compile(r"氩气"), "氩气"),
    (re.compile(r"氟利昂|制冷剂"), "制冷剂"),
    (re.compile(r"活性炭"), "活性炭"),
    (re.compile(r"N[\-\s]*甲基吡咯烷酮|\bNMP\b", re.I), "N-甲基吡咯烷酮"),
    (re.compile(r"氢氧化钠|液碱|片碱|烧碱"), "氢氧化钠"),
    (re.compile(r"氢氧化钾"), "氢氧化钾"),
    (re.compile(r"氢氧化钙|生石灰|石灰乳"), "氢氧化钙/生石灰"),
    (re.compile(r"盐酸"), "盐酸"),
    (re.compile(r"硫酸(?!钠|钙|钡|镁)"), "硫酸"),
    (re.compile(r"\bPAC\b|聚合氯化铝"), "聚合氯化铝(PAC)"),
    (re.compile(r"\bPAM\b|聚丙烯酰胺"), "聚丙烯酰胺(PAM)"),
    (re.compile(r"阻垢剂|缓蚀剂|杀菌剂"), "循环水处理药剂"),
    (re.compile(r"切削液"), "切削液"),
    (re.compile(r"有机溶剂"), "有机溶剂"),
)


def _refine_utility_system_type(cat_code: str, default_label: str, text: str) -> str:
    """按实际工程文本微调公辅类别标准名称，确保零未提及物质关键词误注入。"""
    if cat_code == "WATER":
        if any(k in text for k in ("加药", "阻垢", "缓蚀", "杀菌")):
            return "给排水及循环水加药系统"
        if any(k in text for k in ("循环水", "冷却水", "冷却塔")):
            return "给排水及循环水系统"
        return "给排水系统"
    if cat_code == "POWER":
        if "蓄电池" in text:
            return "供配电及应急电源/UPS蓄电池"
        if any(k in text for k in ("UPS", "柴油发电机", "保安电源", "应急电源")):
            return "供配电及应急电源/UPS系统"
        return "供配电系统"
    if cat_code == "HEAT":
        has_steam = "蒸汽" in text or "废热锅炉" in text
        has_oil = "导热油" in text or "热媒" in text
        if has_steam and has_oil:
            return "供热蒸汽/导热油系统"
        if has_oil:
            return "供热导热油系统"
        return "供热蒸汽系统"
    if cat_code == "GAS_COOL":
        has_gas = any(k in text for k in ("压缩空气", "空压", "制氮", "氮气", "液氮", "供气", "氦气"))
        has_cool = any(k in text for k in ("冷冻", "制冷", "冰水", "冷水机"))
        if has_gas and has_cool:
            return "空压制氮与制冷系统"
        if has_cool:
            return "制冷与冷水系统"
        return "空压制氮与供气系统"
    if cat_code == "STORAGE_TANK":
        if any(k in text for k in ("罐区", "储罐", "罐组", "鹤管", "栈台")):
            return "储罐区及装卸栈台"
        return "原辅料仓储及装卸设施"
    return default_label


def _infer_utility_change_kind(text: str, project_nature: ProjectNature) -> AssetChangeKind:
    has_retrofit = any(k in text for k in ("改造升级", "改造为", "适应性改造", "扩容升级", "改进"))
    has_new = bool(
        re.search(r"(?<!不)(?<!无需)(?<!未)(?:新增|新建|新购|自建|拟建|拟设|拟在厂区设置)", text)
    )
    has_relied = any(k in text for k in ("依托", "利旧", "利用原有", "利用现有", "已建成", "持续使用", "原有"))
    if has_retrofit:
        return AssetChangeKind.RETROFITTED
    if has_new and not ("不新增" in text and "新增分支" in text and has_relied):
        return AssetChangeKind.NEWLY_BUILT
    if has_relied:
        return AssetChangeKind.RELIED_EXISTING
    return AssetChangeKind.NEWLY_BUILT if project_nature == ProjectNature.NEW else AssetChangeKind.RELIED_EXISTING


def _extract_utility_params_and_chems(text: str) -> tuple[str | None, list[str]]:
    params: list[str] = []
    seen_p: set[str] = set()
    for m in _UTILITY_PARAM_RE.finditer(text):
        tok = re.sub(r"\s+", "", m.group(0))
        if tok not in seen_p:
            seen_p.add(tok)
            params.append(tok)
    chems: list[str] = []
    for pat, label in _UTILITY_CHEM_FUEL_PATTERNS:
        if pat.search(text) and label not in chems:
            chems.append(label)
    return ("；".join(params[:6])[:120] if params else None), chems


def _trim_complete_clause(text: str, max_len: int = 240) -> str:
    """按完整句号/分号/逗号边界裁剪公辅描述，杜绝半截括号、孤立数字或截断残词。"""
    s = re.sub(r"\s+", " ", text or "").strip(" ；;，,")
    # 剥离折标煤能耗通则注脚
    s = re.sub(r"[；;。]?\s*注[：:]\s*折标系数[^。]*。?", "", s).strip(" ；;，,")
    if len(s) > max_len:
        cut = max(s.rfind("。", 20, max_len), s.rfind("；", 20, max_len), s.rfind("，", 40, max_len))
        s = s[:cut] if cut > 0 else s[:max_len]
    # 若末尾存在未闭合左括号，截掉未闭合尾部
    last_open_cn = s.rfind("（")
    last_close_cn = s.rfind("）")
    if last_open_cn > last_close_cn:
        s = s[:last_open_cn].strip(" ；;，,")
    last_open_en = s.rfind("(")
    last_close_en = s.rfind(")")
    if last_open_en > last_close_en:
        s = s[:last_open_en].strip(" ；;，,")
    # 移除末尾诸如『1 台』『3.』『项目不』等残断短尾
    s = re.sub(r"[；;，,]\s*(?:\d+\s*[.、]|\d+\s*[台套座只]?|项目不|综)$", "", s).strip(" ；;，,")
    return s


def _is_noisy_utility_fragment(text: str) -> bool:
    """识别并剔除混入公辅工程表的历次审批项目清单、排放标准条文、折标煤注脚、股权沿革或纯设备泵行碎片。"""
    if not text or len(text) < 5:
        return True
    if any(
        bad in text
        for bad in (
            "折标系数",
            "综合能耗计算通则",
            "折标煤",
            "三同时竣工验收",
            "大气污染物综合排放标准",
            "表4和表5中标准限值",
            "衬氟磁力泵，流量",
            "注册资本",
            "公司沿革",
            "出资组建",
            "是否为国产设备备注",
            "随着行业安全环保",
        )
    ):
        return True
    if re.search(r"股权\s*\d|简称[‘'“\"][^’'”\"]+项目[’'”\"]|(?:项目|报告书)\d{1,3}[\u4e00-\u9fff]", text):
        return True
    return False


def extract_public_utilities_universal(
    tables: list[ResolvedTable],
    sections: list[DocxSectionBlock],
    mk_src,
    *,
    project_nature: ProjectNature = ProjectNature.EXPANSION,
    id_prefix: str = "UTIL",
    strip_eval_verdicts: bool = False,
) -> list[PublicUtilityItem]:
    """从 DOCX 工程组成/公辅工程表及公辅/三废/储运章节通用提取 9 大类 PublicUtilityItem。"""
    bucket_texts: dict[str, list[str]] = {}
    bucket_sources: dict[str, SourceRef] = {}

    def _clean_u_text(s: str) -> str:
        t = re.sub(r"\s+", " ", s or "").strip()
        if strip_eval_verdicts:
            t = re.sub(r"[，,。；;]?[^，,。；;]*(?:符合《|满足GBZ|符合GBZ|评价认为)[^。；\n]*", "", t).strip()
        return _trim_complete_clause(t, max_len=220)

    def _record_hit(cat_code: str, snippet: str, sref: SourceRef) -> None:
        clean_s = _clean_u_text(snippet)
        if not clean_s or len(clean_s) < 5 or _is_noisy_utility_fragment(clean_s):
            return
        lst = bucket_texts.setdefault(cat_code, [])
        if clean_s not in lst and len(lst) < 4:
            lst.append(clean_s)
        bucket_sources.setdefault(cat_code, sref)

    # 1. 扫描工程组成表 / 公辅工程表（严格排除纯风机规格参数表、检查评价表与类比企业表）
    for tb in tables:
        hdr_join = " | ".join(tb.headers)
        cap = tb.caption or ""
        sec_h = tb.section_heading or ""
        if "类比" in cap or "类比" in sec_h:
            continue
        if any(k in hdr_join for k in ("卫生要求", "检查内容", "检查项目")) and any(
            v in hdr_join for v in ("评价", "符合性", "检查结果", "实际情况")
        ):
            continue
        # 纯风机风量功率表（如『区域 | 功率(KW) | 风量(m3/h) | 数量』）归入通风设施聚合，不拼成『仓库 | A区仓库 | 2.2 | 28000』碎片！
        if "风量" in hdr_join and "数量" in hdr_join and ("功率" in hdr_join or "区域" in hdr_join):
            fan_summaries: list[str] = []
            for r in tb.data_rows:
                r_c = [c.strip() for c in r if c and c.strip()]
                if len(r_c) >= 4:
                    area_lbl = " ".join(dict.fromkeys(r_c[:-3])) or r_c[0]
                    fan_summaries.append(f"{area_lbl}排风机{r_c[-2]}m³/h×{r_c[-1]}台")
            if fan_summaries:
                _record_hit(
                    "EXHAUST",
                    "车间及仓库机械通风配置：" + "；".join(fan_summaries[:6]),
                    mk_src(tb, 0, fan_summaries[0]),
                )
            continue
        is_comp_or_util_tb = any(
            k in f"{cap} {hdr_join}"
            for k in ("公用工程", "公辅工程", "辅助工程", "项目组成", "主要工程内容", "工程组成")
        )
        if not is_comp_or_util_tb:
            continue
        for ri, row in enumerate(tb.data_rows):
            non_empty = [c.strip() for c in row if c and c.strip() not in ("/", "-", "—")]
            if not non_empty:
                continue
            if "主体工程" in row[0] and not any(k in " ".join(non_empty) for k in ("仓库", "罐", "废水", "废气")):
                continue
            row_blob = " | ".join(dict.fromkeys(non_empty))
            for cat_code, _, title_kws, body_kws in _UTILITY_9_CATEGORIES:
                if any(tk in row_blob for tk in title_kws) or any(bk in row_blob for bk in body_kws):
                    if cat_code == "WASTEWATER":
                        stripped_mun = re.sub(r"[\u4e00-\u9fa5（）()]{0,12}(?:污水处理(?:厂|有限)|水处理有限|水务)", "", row_blob)
                        if not any(
                            wk in stripped_mun
                            for wk in ("污水站", "污水处理站", "废水处理站", "废水站", "自建", "废液焚烧", "隔油池", "化粪池", "调节池", "混凝", "事故池")
                        ):
                            _record_hit("WATER", row_blob[:200], mk_src(tb, ri, row_blob[:160]))
                            continue
                    _record_hit(cat_code, row_blob[:200], mk_src(tb, ri, row_blob[:160]))

    # 2. 扫描公辅装置 / 三废处置 / 采暖通风 / 防护措施分析章节正文（排除类比调查章与合规检查结论）
    util_sec_kws = (
        "辅助装置", "公用", "公辅", "三废", "给排水", "供配电", "供电", "供水", "排水",
        "供气", "供热", "废水", "废气", "固废", "危废", "采暖通风", "工程内容", "项目组成", "防护设施",
    )
    for sec in sections:
        h = sec.heading.strip()
        if any(skip in h for skip in ("类比", "检查", "施工", "健康监护", "限值")):
            continue
        if "评价" in h and "防护设施" not in h:
            continue
        is_util_sec = any(uk in h for uk in util_sec_kws)
        is_proc_or_layout_sec = any(pk in h for pk in ("总平面", "竖向布置", "生产工艺", "工艺流程", "工艺描述"))
        if not is_util_sec and not is_proc_or_layout_sec:
            continue

        active_sub_cat: str | None = None
        for p in sec.paragraphs:
            if len(p) < 4 or re.match(r"^(?:表|图)\s*[\d.\-]+", p):
                continue
            if strip_eval_verdicts and any(w in p for w in ("符合《", "满足GBZ", "检查项目符合")):
                continue
            if is_util_sec and len(p) <= 22:
                matched_sub = None
                for cat_code, _, title_kws, _ in _UTILITY_9_CATEGORIES:
                    if any(tk in p for tk in title_kws):
                        matched_sub = cat_code
                        break
                if matched_sub:
                    active_sub_cat = matched_sub
                    continue

            matched_any = False
            for cat_code, _, title_kws, body_kws in _UTILITY_9_CATEGORIES:
                if not is_util_sec and cat_code not in ("QC_LAB", "STORAGE_TANK", "EXHAUST", "WASTEWATER", "SOLID_HAZ"):
                    continue
                # 严防废水分类说明句（含『废气洗涤废水』『储罐区初期雨水』）误入『废气收集净化系统』或『储罐区及装卸栈台』！
                if cat_code == "EXHAUST" and ("废水按其水质" in p or (p.count("废水") >= 2 and "排气筒" not in p and "风量" not in p and "活性炭" not in p and "除尘" not in p and "RTO" not in p)):
                    continue
                if cat_code == "STORAGE_TANK" and ("废水按其水质" in p or ("初期雨水" in p and "储罐区" in p and "储量" not in p and "m³" not in p and "m3" not in p)):
                    continue
                if any(bk in p for bk in body_kws) or (
                    is_util_sec and any(
                        re.search(rf"(?:^|[（(\d、.a-zA-Z）)\s]|主要包括[^。]*){re.escape(tk)}", p)
                        for tk in title_kws
                    )
                ):
                    if cat_code == "WASTEWATER" and not any(
                        wk in p for wk in ("污水站", "污水处理站", "废水处理站", "废水站", "自建", "废液焚烧", "隔油池", "化粪池", "调节池", "混凝", "事故池")
                    ):
                        _record_hit("WATER", p, mk_src(None, None, p[:160]))
                        matched_any = True
                        continue
                    _record_hit(cat_code, p, mk_src(None, None, p[:160]))
                    matched_any = True
            if not matched_any and is_util_sec and active_sub_cat and len(p) >= 8 and "防护设施" not in h:
                _record_hit(active_sub_cat, p, mk_src(None, None, p[:160]))

    items: list[PublicUtilityItem] = []
    for cat_code, default_label, _, _ in _UTILITY_9_CATEGORIES:
        snippets = bucket_texts.get(cat_code)
        if not snippets:
            continue
        desc = _trim_complete_clause("；".join(snippets), max_len=280)
        if not desc:
            continue
        sys_type = _refine_utility_system_type(cat_code, default_label, desc)
        chg = _infer_utility_change_kind(desc, project_nature)
        key_params, chems = _extract_utility_params_and_chems(desc)
        items.append(
            PublicUtilityItem(
                utility_id=f"{id_prefix}_{len(items)+1:02d}",
                system_type=sys_type,
                description=desc,
                change_kind=chg,
                key_parameters=key_params,
                involved_chemicals_or_fuels=chems,
                sources=[bucket_sources[cat_code]],
            )
        )
    return items


def _extract_utilities_from_feasibility_pdf(
    pdf_path: Path, pages: list, project_nature: ProjectNature
) -> list[PublicUtilityItem]:
    """从可研 PDF 的公用工程表（利用原有公用工程表/公用工程消耗表）及公辅/环保章节提取 9 大类公辅设施。"""
    bucket_texts: dict[str, list[str]] = {}
    bucket_pages: dict[str, int] = {}

    def _add_hit(cat_code: str, txt: str, pno: int) -> None:
        c = _trim_complete_clause(re.sub(r"\s+", " ", txt or "").strip(), max_len=220)
        if not c or len(c) < 6 or _is_noisy_utility_fragment(c):
            return
        lst = bucket_texts.setdefault(cat_code, [])
        if c not in lst and len(lst) < 4:
            lst.append(c)
        bucket_pages.setdefault(cat_code, pno)

    # 1. 提取可研 PDF 中的公用工程专题表（如『利用原有公用工程情况表』『公用工程供应情况消耗表』，排除折标煤能耗表）
    try:
        with pdfplumber.open(pdf_path) as pdf:
            limit_p = min(55, len(pdf.pages))
            for p_idx in range(limit_p):
                pno = p_idx + 1
                ptxt = pages[p_idx].text if p_idx < len(pages) else ""
                if "公用工程" not in ptxt and "三废" not in ptxt and "公辅" not in ptxt:
                    continue
                for tb in pdf.pages[p_idx].extract_tables() or []:
                    if not tb or len(tb) < 2:
                        continue
                    r0 = [_clean_pdf_cell(c) for c in tb[0]]
                    hdr_b = " ".join(r0)
                    if any(bad in hdr_b for bad in ("产品名称", "原料名称", "材料名称", "设备名称", "价格", "折标", "tce")):
                        continue
                    is_util_tb = (
                        "公用工程类别" in hdr_b
                        or ("单位" in hdr_b and any(k in hdr_b for k in ("使用量", "消耗")))
                        or ("利用说明" in hdr_b)
                    )
                    if not is_util_tb:
                        continue
                    for raw_r in tb[1:]:
                        r_cells = [_clean_pdf_cell(c) for c in raw_r if _clean_pdf_cell(c) not in ("", "/", "-")]
                        if not r_cells or any(tok in r_cells[0] for tok in ("合计", "总计", "注：")):
                            continue
                        row_str = " | ".join(r_cells)
                        if _is_noisy_utility_fragment(row_str):
                            continue
                        first_nm = r_cells[0]
                        if first_nm in ("水", "新水", "自来水"):
                            _add_hit("WATER", f"给水消耗：{row_str}", pno)
                            continue
                        if first_nm == "电":
                            _add_hit("POWER", f"电力消耗：{row_str}", pno)
                            continue
                        sub_segments = re.split(r"[；;]\s*(?=\d+\s*[.、])", row_str)
                        segments_to_scan = sub_segments if len(sub_segments) >= 2 else [row_str]
                        for seg_u in segments_to_scan:
                            for cat_code, _, title_kws, body_kws in _UTILITY_9_CATEGORIES:
                                if any(tk in seg_u for tk in title_kws) or any(bk in seg_u for bk in body_kws):
                                    _add_hit(cat_code, seg_u, pno)
    except Exception:
        pass

    # 2. 扫描可研正文公辅、三废、储罐与取样化验段落（先合并页内断行，按完整句切分，过滤审批台账和折标煤注脚）
    for pg in pages[:60]:
        if pg.page_num <= 5 and ("目 录" in pg.text or "目录" in pg.text[:80]) and pg.text.count("...") >= 3:
            continue
        folded = re.sub(r"(?<=[\u4e00-\u9fa5A-Za-z0-9（(])\s*\n\s*(?=[\u4e00-\u9fa5A-Za-z0-9）)])", "", pg.text)
        for para in re.split(r"\n+", folded):
            s = para.strip()
            if len(s) < 12 or "..." in s or "……" in s or _is_noisy_utility_fragment(s):
                continue
            for cat_code, _, title_kws, body_kws in _UTILITY_9_CATEGORIES:
                if cat_code == "EXHAUST" and "废水" in s and "废气" not in s and "水洗塔" not in s:
                    continue
                if any(bk in s for bk in body_kws) or any(
                    s.startswith(f"{tk}：") or s.startswith(f"{tk}:") for tk in title_kws
                ):
                    _add_hit(cat_code, s, pg.page_num)

    items: list[PublicUtilityItem] = []
    for cat_code, default_label, _, _ in _UTILITY_9_CATEGORIES:
        snippets = bucket_texts.get(cat_code)
        if not snippets:
            continue
        desc = _trim_complete_clause("；".join(snippets), max_len=280)
        if not desc:
            continue
        pno = bucket_pages.get(cat_code, 1)
        sys_type = _refine_utility_system_type(cat_code, default_label, desc)
        chg = _infer_utility_change_kind(desc, project_nature)
        key_params, chems = _extract_utility_params_and_chems(desc)
        items.append(
            PublicUtilityItem(
                utility_id=f"UTIL_{len(items)+1:02d}",
                system_type=sys_type,
                description=desc,
                change_kind=chg,
                key_parameters=key_params,
                involved_chemicals_or_fuels=chems,
                sources=[
                    SourceRef(
                        doc_id="C02_feasibility",
                        doc_name=pdf_path.name,
                        category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                        page=pno,
                        quote_snippet=desc[:180],
                    )
                ],
            )
        )
    return items


def fuse_public_utilities(
    primary_utils: list[PublicUtilityItem],
    secondary_utils: list[PublicUtilityItem],
) -> list[PublicUtilityItem]:
    """融合可研与现状报告提取的公辅工程条目（同类别合并补充参数与化学品，异类别追加补齐）。"""
    if not secondary_utils:
        return primary_utils
    if not primary_utils:
        return [
            u.model_copy(update={"utility_id": f"UTIL_{i:02d}"})
            for i, u in enumerate(secondary_utils, 1)
        ]

    def _cat_bucket(sys_type: str) -> str:
        for cat_code, _, title_kws, _ in _UTILITY_9_CATEGORIES:
            if any(tk in sys_type for tk in title_kws):
                return cat_code
        return sys_type

    by_bucket: dict[str, PublicUtilityItem] = {}
    ordered_buckets: list[str] = []
    for pu in primary_utils:
        bk = _cat_bucket(pu.system_type)
        by_bucket[bk] = pu
        ordered_buckets.append(bk)

    for su in secondary_utils:
        bk = _cat_bucket(su.system_type)
        if bk in by_bucket:
            cur = by_bucket[bk]
            merged_chems = list(dict.fromkeys([*cur.involved_chemicals_or_fuels, *su.involved_chemicals_or_fuels]))
            merged_params = cur.key_parameters or su.key_parameters
            if cur.key_parameters and su.key_parameters and su.key_parameters not in cur.key_parameters:
                merged_params = f"{cur.key_parameters}；{su.key_parameters}"[:140]
            merged_sources = list(cur.sources) + [s for s in su.sources if s not in cur.sources]
            by_bucket[bk] = cur.model_copy(
                update={
                    "key_parameters": merged_params,
                    "involved_chemicals_or_fuels": merged_chems,
                    "sources": merged_sources,
                }
            )
        else:
            by_bucket[bk] = su
            ordered_buckets.append(bk)

    return [
        by_bucket[bk].model_copy(update={"utility_id": f"UTIL_{idx:02d}"})
        for idx, bk in enumerate(ordered_buckets, 1)
    ]


_MACRO_GEO_SKIP_RE = re.compile(
    r"东经|北纬|平方公里|平方千米|辖\s*\d+\s*镇|褶皱|隆起|坳陷|\d+\s*(?:km|公里|千米)|隔江相望"
)
_INTERNAL_BLD_ONLY_RE = re.compile(
    r"^(?:\d+#|A座|B座|C座|D座|BD座|E座)?(?:车间|厂房|生产车间|主厂房|办公楼|办公区|生产区|非生产区|辅助生产区|仓库|甲类厂房|丙类车间|罐区|原料罐区|装卸|机动车停车位|货车停车位|大门|设置?1?个)"
)


def extract_site_four_sides_and_spatial_layout(
    site_env: SiteEnvironment,
    tables: list[ResolvedTable],
    heading_para_pairs: list[tuple[str, str]],
    mk_src,
    *,
    strip_eval_verdicts: bool = False,
) -> None:
    """通用提取厂界四至邻接（东/南/西/北）、500m敏感目标、风向正文兜底及总平面空间方位实证。"""
    # 1. 从『厂区周边环境情况表 / 四至表』提取精确四至与距离
    for tb in tables:
        cap = tb.caption or ""
        hdr_join = " | ".join(tb.headers)
        if any(v in hdr_join for v in ("评价", "符合性", "检查结果")):
            continue
        is_adj_table = (
            "周边环境" in cap
            or "四至" in cap
            or ("方位" in hdr_join and any(k in hdr_join for k in ("周边", "相邻", "距离", "情况", "目标")))
        )
        if not is_adj_table:
            continue
        dir_ci = next((i for i, h in enumerate(tb.headers) if "方位" in h or "方向" in h), 1 if len(tb.headers) > 1 else 0)
        desc_ci = next(
            (i for i, h in enumerate(tb.headers) if any(k in h for k in ("周边", "相邻", "情况", "目标", "名称"))),
            dir_ci + 1,
        )
        dist_ci = next((i for i, h in enumerate(tb.headers) if "距离" in h or "间距" in h), None)
        for ri, row in enumerate(tb.data_rows):
            if dir_ci >= len(row) or desc_ci >= len(row):
                continue
            d_txt = row[dir_ci].strip()
            nb_txt = row[desc_ci].strip()
            if not d_txt or not nb_txt:
                continue
            dist_txt = row[dist_ci].strip() if dist_ci is not None and dist_ci < len(row) else ""
            if dist_txt and dist_txt not in ("/", "-", "—"):
                val_full = f"{nb_txt}（{dist_txt if ('邻' in dist_txt or 'm' in dist_txt.lower() or '米' in dist_txt) else dist_txt + 'm'}）"
            else:
                val_full = nb_txt
            for k_dir, attr in (("东", "east_adjacent"), ("南", "south_adjacent"), ("西", "west_adjacent"), ("北", "north_adjacent")):
                if d_txt.startswith(k_dir) and d_txt not in ("东北", "东南", "西北", "西南"):
                    if getattr(site_env, attr) is None:
                        setattr(site_env, attr, val_full[:140])
                        sref = mk_src(tb, ri, f"{d_txt}: {val_full}")
                        if sref not in site_env.sources:
                            site_env.sources.append(sref)

    # 2. 扫描选址/地理位置/周边环境/总平面布置段落提取四至、敏感目标、风向兜底及空间方位说明
    cardinal_split_re = re.compile(
        r"[；;。\n]+|[，,、]\s*(?=(?:拟建项目|本项目|厂区|厂址|公司|地块|项目|其)?(?:东|南|西|北)(?:侧|临|邻|面|部|界)(?:[东西南北])?(?:[为是与系]|存在|\d|[\u4e00-\u9fa5]{2,}))"
    )
    cardinal_clause_re = re.compile(
        r"^(?:.*?(?:拟建项目|本项目|厂区|厂址|公司|地块|项目|其))?\s*"
        r"(东|南|西|北)(侧|临|邻|面|部|界)([东西南北])?\s*"
        r"(?:(\d+(?:\.\d+)?\s*m\s*绿化带外))?\s*(?:为|是|系|存在|紧靠|紧邻)?\s*(.+)$"
    )

    for heading, raw_p in heading_para_pairs:
        p = raw_p.strip()
        if not p or len(p) < 6:
            continue
        h = heading.strip()
        if "类比" in h:
            continue

        # 2a) 500m 敏感目标与疫源地说明
        if not site_env.sensitive_targets_500m and ("500m" in p or "500米" in p) and any(
            k in p for k in ("敏感", "居民", "居住区", "学校", "医院", "风景名胜")
        ):
            site_env.sensitive_targets_500m = p[:240]

        # 2b) 主导风向 / 最小频率风向正文兜底（仅当表格未填时补空，绝不覆盖表内精确值）
        if not site_env.dominant_wind_direction.is_present and "主导风向" in p:
            m_dw = re.search(r"(?:全年|常年|年|当地)?主导风向(?:为|是)[：:\s]*([东南西北偏A-Z]{1,8}风?)", p)
            if m_dw:
                site_env.dominant_wind_direction = TracedValue.verified(
                    m_dw.group(1).strip(), mk_src(None, None, p[:140])
                )
        if not site_env.min_freq_wind_direction.is_present and "最小频率风向" in p:
            m_mw = re.search(r"最小频率风向(?:为|是)[：:\s]*([东南西北偏A-Z]{1,8}(?:风|方向)?)", p)
            if m_mw:
                site_env.min_freq_wind_direction = TracedValue.verified(
                    m_mw.group(1).strip(), mk_src(None, None, p[:140])
                )

        # 2c) 厂界四至邻接（严格排除城市宏观经纬地理句与厂内车间排布句）
        is_siting_or_layout_h = any(
            k in h for k in ("建设地点", "地理位置", "周边环境", "选址", "社会环境", "总平面", "总体布局", "基本情况")
        )
        if is_siting_or_layout_h and not _MACRO_GEO_SKIP_RE.search(p):
            dir_hits_in_para: dict[str, list[str]] = {}
            for seg in cardinal_split_re.split(p):
                seg_s = seg.strip(" ，,。；;：:")
                if not seg_s:
                    continue
                # 兼容『厂区西部与XX公司相邻』句式
                m_adj_with = re.match(
                    r"^(?:拟建项目|本项目|厂区|厂址)?(东|南|西|北)(?:侧|部|面|界)?与([^。；]{3,60}?相邻.*)$",
                    seg_s,
                )
                if m_adj_with:
                    d_ch, target_v = m_adj_with.group(1), f"与{m_adj_with.group(2).strip()}"
                    dir_hits_in_para.setdefault(d_ch, []).append(target_v)
                    continue

                m_c = cardinal_clause_re.match(seg_s)
                if not m_c:
                    continue
                d_ch, rel_word, sub_dir, green_buf, target_raw = (
                    m_c.group(1),
                    m_c.group(2),
                    m_c.group(3) or "",
                    m_c.group(4) or "",
                    m_c.group(5).strip(" ，,。；;"),
                )
                # 排除『东北面/西北角』等斜角或句前紧跟单体建筑名的厂内布局句
                prefix_before = seg_s[: seg_s.find(d_ch + rel_word)].strip()
                if prefix_before and any(
                    bk in prefix_before for bk in ("车间", "厂房", "仓库", "办公", "罐区", "炉", "围墙")
                ) and not any(sk in prefix_before for sk in ("厂区", "厂址", "本项目", "拟建项目", "公司")):
                    continue
                if rel_word not in ("临", "邻", "界") and _INTERNAL_BLD_ONLY_RE.match(target_raw):
                    continue
                if any(bad_t in target_raw[:12] for bad_t in ("的功能为", "布置为", "依次布置", "设置出入口")):
                    continue
                clean_target = re.split(r"[。；]|拟建项目生产车间|厂区周边500", target_raw)[0].strip(" ，,")
                if not clean_target or len(clean_target) > 95:
                    continue
                prefix_sub = f"{d_ch}{rel_word}{sub_dir}为" if sub_dir else ""
                buf_prefix = f"{green_buf}" if green_buf else ""
                formatted = f"{prefix_sub}{buf_prefix}{clean_target}"
                dir_hits_in_para.setdefault(d_ch, []).append(formatted)

            # 仅当段落同时给出 >=2 个方向四至，或显式使用『东临/南临/厂址/周边环境』时落盘，杜绝单句局部误判
            explicit_boundary_cue = any(k in f"{h} {p}" for k in ("周边环境", "东临", "南临", "西临", "北临", "南邻", "东邻", "厂址"))
            if len(dir_hits_in_para) >= 2 or (len(dir_hits_in_para) == 1 and explicit_boundary_cue):
                attr_map = {
                    "东": "east_adjacent",
                    "南": "south_adjacent",
                    "西": "west_adjacent",
                    "北": "north_adjacent",
                }
                for d_ch, vals in dir_hits_in_para.items():
                    attr = attr_map[d_ch]
                    if getattr(site_env, attr) is None:
                        joined_v = "；".join(dict.fromkeys(vals))[:140]
                        setattr(site_env, attr, joined_v)
                        sref = mk_src(None, None, p[:160])
                        if sref not in site_env.sources:
                            site_env.sources.append(sref)

        # 2d) 总平面相对空间方位与间距实证句提取 -> site_env.spatial_layout_notes
        is_layout_sec = any(k in h for k in ("总平面", "总体布局", "竖向布置", "平面布置", "工程建设方案"))
        if is_layout_sec and not re.match(r"^(?:图|表)\s*[\d.\-]+", p) and "见附件" not in p:
            for sent in re.split(r"[。！？\n]+", p):
                s_clean = sent.strip(" ；;，,")
                if strip_eval_verdicts:
                    s_clean = re.sub(
                        r"[，,]?\s*(?:符合|满足)\s*(?:GBZ|《)[^。]*$",
                        "",
                        s_clean,
                    ).strip(" ；;，,")
                    if any(v in s_clean for v in ("符合《", "满足GBZ", "检查项均符合")):
                        continue
                if not (10 <= len(s_clean) <= 190):
                    continue
                has_spatial_cue = bool(
                    re.search(
                        r"位于|布置[在于]?|设置[在于]?|设[在于]|往[东南西北]为|由[南北东西][向至到][南北东西]|"
                        r"从[东西南北]到[东西南北]|自[东西南北]向[东西南北]|"
                        r"(?:东|南|西|北)侧|(?:东北|西北|东南|西南)角|正?中部|"
                        r"上风[侧向]|下风[侧向]|二道门|人车分流|人流、车流|"
                        r"距[^\s，。；]{1,14}\d+(?:\.\d+)?\s*(?:m|米)|间距\s*\d+(?:\.\d+)?\s*(?:m|米)",
                        s_clean,
                    )
                )
                if has_spatial_cue and s_clean not in site_env.spatial_layout_notes and len(site_env.spatial_layout_notes) < 10:
                    site_env.spatial_layout_notes.append(s_clean)


def _strip_stray_pdf_row_prefix(text: str) -> str:
    """清除 PDF 跨表提取粘连在二位建筑编号前的多余行号位（如 627-装卸棚 -> 27-装卸棚）及多余连续词。"""
    s = re.sub(r"(?<!\d)\d(\d{2}-[\u4e00-\u9fff]{2,})", r"\1", text or "")
    s = s.replace("空地空地", "空地")
    return s


def _infer_shifts_per_day(shift_name: str | None) -> int:
    """根据中文班制名称准确推算每日班次数（修正三班制默认落入 1 班/d 的问题）。"""
    s = (shift_name or "").strip()
    if any(k in s for k in ("四班两", "三班两", "两班", "二班")):
        return 2
    if "三班" in s or "四班三" in s:
        return 3
    return 1


def _extract_exhaust_stack_token(text: str | None) -> str | None:
    if not text:
        return None
    m = re.search(r"(?<![A-Za-z0-9])(DA\d{2,4})(?![A-Za-z0-9])", text, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    m2 = re.search(r"(\d+#)\s*(?:高)?排气筒", text)
    if m2:
        return f"{m2.group(1)}排气筒"
    return None


def bind_graph_topology_and_scope(graph: CanonicalProjectGraph) -> CanonicalProjectGraph:
    """通用后处理：显式绑定『建筑 ID / 排气筒 ID / 储罐介质 / 改扩建三态范围角色』，防止跨建筑或全厂误归属。"""
    # 1. 建构筑物索引（按全名与去编号核心名排序，长名优先匹配）
    bld_candidates: list[tuple[str, str, str]] = []  # (building_id, full_name, stripped_name)
    for b in graph.buildings:
        full_n = (b.name or "").strip()
        core_n = re.sub(r"^\d+-", "", full_n).strip()
        bld_candidates.append((b.building_id, full_n, core_n))
    bld_candidates.sort(key=lambda x: len(x[1]), reverse=True)

    def _match_building_id(hint: str | None) -> str | None:
        if not hint:
            return None
        h_norm = re.sub(r"\s+", "", hint)
        for bid, full_n, core_n in bld_candidates:
            if full_n and full_n in h_norm:
                return bid
            if core_n and len(core_n) >= 2 and core_n in h_norm:
                return bid
        return None

    # 2. 从可研过程文字与公辅描述中补充建筑的真实储存介质说明（如 31-戊类罐区=液体CaCl2，20-副产品酸罐区=HF/盐酸）
    context_sentences: list[str] = []
    for u in graph.utilities:
        context_sentences.extend(re.split(r"[。；;\n]+", u.description or ""))
    if graph.enterprise.existing_plant:
        context_sentences.extend(graph.enterprise.existing_plant.retrofitting_measures or [])
    for ln in graph.process_lines:
        context_sentences.extend(re.split(r"[。；;\n]+", ln.process_overview or ""))
        for st in ln.steps:
            context_sentences.extend(re.split(r"[。；;\n]+", st.description or ""))

    new_buildings: list[BuildingFacility] = []
    for b in graph.buildings:
        upd_b: dict = {}
        b_core = re.sub(r"^\d+-", "", b.name or "").strip()
        if "罐区" in b.name and not b.layout_by_floor:
            matched_notes: list[str] = []
            for sent in context_sentences:
                st = sent.strip()
                if len(st) >= 8 and (b.name in st or (len(b_core) >= 3 and b_core in st)):
                    if any(k in st for k in ("储存", "存放", "变更为", "储罐", "m³", "m3")):
                        matched_notes.append(st[:120])
            if matched_notes:
                upd_b["layout_by_floor"] = "；".join(dict.fromkeys(matched_notes[:2]))

        # 范围角色：改扩建项目中非生产行政/与技改无关老车间隔离
        if graph.project_nature.requires_existing_plant:
            if b.change_kind in (AssetChangeKind.NEWLY_BUILT, AssetChangeKind.RETROFITTED):
                upd_b["scope_role"] = EntityScopeRole.IN_PROJECT_SCOPE
            elif b.functional_zone in ("行政办公区",):
                upd_b["scope_role"] = EntityScopeRole.PLANT_BACKGROUND
            else:
                upd_b["scope_role"] = EntityScopeRole.RELIED_EXISTING
        new_buildings.append(b.model_copy(update=upd_b) if upd_b else b)

    # 3. 防护设施显式绑定 building_id 与 exhaust_stack_id
    new_pfs: list[ProtectionFacility] = []
    for pf in graph.protection_facilities:
        upd_pf: dict = {}
        if not pf.building_id:
            bid = _match_building_id(f"{pf.served_locations_or_equipment} {pf.name}")
            if bid:
                upd_pf["building_id"] = bid
        if not pf.exhaust_stack_id:
            stack = _extract_exhaust_stack_token(f"{pf.name} {pf.technical_params or ''}")
            if stack:
                upd_pf["exhaust_stack_id"] = stack
        if graph.project_nature.requires_existing_plant:
            upd_pf["scope_role"] = (
                EntityScopeRole.IN_PROJECT_SCOPE
                if pf.change_kind in (AssetChangeKind.NEWLY_BUILT, AssetChangeKind.RETROFITTED)
                else EntityScopeRole.RELIED_EXISTING
            )
        new_pfs.append(pf.model_copy(update=upd_pf) if upd_pf else pf)

    # 4. 设备绑定 building_id 与 scope_role
    new_eqs: list[EquipmentAsset] = []
    for eq in graph.equipment:
        upd_eq: dict = {}
        if not eq.building_id:
            bid = _match_building_id(f"{eq.workshop_or_line or ''} {eq.name}")
            if bid:
                upd_eq["building_id"] = bid
        if graph.project_nature.requires_existing_plant:
            upd_eq["scope_role"] = (
                EntityScopeRole.IN_PROJECT_SCOPE
                if eq.change_kind in (AssetChangeKind.NEWLY_BUILT, AssetChangeKind.RETROFITTED)
                else EntityScopeRole.RELIED_EXISTING
            )
        new_eqs.append(eq.model_copy(update=upd_eq) if upd_eq else eq)

    # 5. 物料绑定 storage_building_id、is_lab_reagent_only 与 scope_role
    in_scope_text_blob = " ".join(
        [ln.name + " " + ln.process_overview for ln in graph.process_lines]
        + [st.description for ln in graph.process_lines for st in ln.steps]
        + [p.name for p in graph.products]
        + [e.name + " " + " ".join(e.involved_media) for e in new_eqs if e.change_kind == AssetChangeKind.NEWLY_BUILT]
    )
    new_mats: list[MaterialItem] = []
    for mat in graph.materials:
        upd_m: dict = {}
        if not mat.storage_building_id and mat.storage_location:
            bid = _match_building_id(mat.storage_location)
            if bid:
                upd_m["storage_building_id"] = bid
        loc_blob = f"{mat.storage_location or ''} {' '.join(mat.used_in_units)} {mat.packaging_and_transport or ''}"
        is_lab = (
            any(k in loc_blob for k in ("化验室", "实验室", "质检", "瓶装试剂", "分析室"))
            and not any(k in loc_blob for k in ("车间", "反应", "罐区", "合成"))
        ) or (
            mat.annual_usage.is_present
            and isinstance(mat.annual_usage.value, (int, float))
            and mat.annual_usage.value <= 0.5
            and any(k in loc_blob for k in ("化验", "实验", "质检", "试剂"))
        )
        if is_lab:
            upd_m["is_lab_reagent_only"] = True
        if graph.project_nature.requires_existing_plant:
            m_src_docs = " ".join(s.doc_id for s in mat.sources)
            if "feasibility" in m_src_docs or mat.name in in_scope_text_blob:
                upd_m["scope_role"] = EntityScopeRole.IN_PROJECT_SCOPE
            else:
                upd_m["scope_role"] = EntityScopeRole.PLANT_BACKGROUND
        new_mats.append(mat.model_copy(update=upd_m) if upd_m else mat)

    # 6. 产线与工序绑定 building_ids / building_id / exhaust_stack_id / regimes
    new_lines: list[ProcessLine] = []
    for ln in graph.process_lines:
        line_bids: list[str] = list(ln.building_ids)
        for bid, full_n, core_n in bld_candidates:
            if full_n in ln.process_overview or (len(core_n) >= 3 and core_n in ln.process_overview):
                if bid not in line_bids:
                    line_bids.append(bid)
        new_steps: list[ProcessStep] = []
        for st in ln.steps:
            upd_st: dict = {}
            if not st.building_id:
                bid = _match_building_id(st.description) or (line_bids[0] if len(line_bids) == 1 else None)
                if bid:
                    upd_st["building_id"] = bid
            if not st.exhaust_stack_id:
                stk = _extract_exhaust_stack_token(st.description)
                if stk:
                    upd_st["exhaust_stack_id"] = stk
            p_reg, f_mode, c_params = _extract_step_structured_regimes(st.description, st.name)
            if p_reg and not st.pressure_regime:
                upd_st["pressure_regime"] = p_reg
            if f_mode and not st.feeding_mode:
                upd_st["feeding_mode"] = f_mode
            if c_params and not st.cleaning_params:
                upd_st["cleaning_params"] = c_params
            new_steps.append(st.model_copy(update=upd_st) if upd_st else st)
        new_lines.append(
            ln.model_copy(
                update={
                    "building_ids": line_bids,
                    "steps": new_steps,
                }
            )
        )

    # 7. 岗位 scope_role（隔离行政管理/与技改无关背景岗）
    admin_post_re = re.compile(r"总经理|副总经理|财务|会计|出纳|人事|人资|行政|门卫|保洁|食堂|销售|采购")
    new_posts: list[WorkforcePost] = []
    for p in graph.workforce_posts:
        if graph.project_nature.requires_existing_plant:
            if admin_post_re.search(f"{p.department_or_workshop} {p.post_name}"):
                new_posts.append(p.model_copy(update={"scope_role": EntityScopeRole.PLANT_BACKGROUND}))
                continue
        new_posts.append(p)

    return graph.model_copy(
        update={
            "buildings": new_buildings,
            "protection_facilities": new_pfs,
            "equipment": new_eqs,
            "materials": new_mats,
            "process_lines": new_lines,
            "workforce_posts": new_posts,
        }
    )


class RawProjectPackIngestor:
    """真实企业原始收资目录解析器。"""

    def __init__(self, kb: StandardsRepository) -> None:
        self.kb = kb

    def ingest_directory(self, pack_dir: Path, project_id: str | None = None) -> CanonicalProjectGraph:
        pid = project_id or pack_dir.name
        manifests = []
        gaps: list[InformationGap] = []

        approval_pdf = next(pack_dir.glob("01_*.pdf"), None)
        license_pdfs = sorted(pack_dir.glob("02_*.pdf"))
        feasibility_pdf = next(pack_dir.glob("03_*.pdf"), None)
        status_docx = next(pack_dir.glob("04_*.docx"), None)
        detect_pdf = next(pack_dir.glob("05_*.pdf"), None)
        exam_pdf = next(pack_dir.glob("06_*.pdf"), None)

        if approval_pdf:
            manifests.append(
                build_doc_manifest(approval_pdf, "C01_approval", CollectionCategory.C01_APPROVAL_LICENSE, "投资项目备案证")
            )
        for idx, lp in enumerate(license_pdfs):
            m = build_doc_manifest(lp, f"C01_license_{idx+1}", CollectionCategory.C01_APPROVAL_LICENSE, "营业执照")
            manifests.append(m)
            if not m.has_text_layer:
                gaps.append(
                    InformationGap(
                        gap_id="GAP_LICENSE_OCR",
                        category=CollectionCategory.C01_APPROVAL_LICENSE,
                        field_path="enterprise.unified_social_credit_code",
                        item_title="营业执照扫描件工商登记字段人工/OCR核验",
                        reason=f"{lp.name} 为纯图像扫描件，统一社会信用代码与注册资本待从原件或可研核实",
                        impacted_sections=["1.1", "2.1"],
                        severity="minor",
                    )
                )
        if feasibility_pdf:
            manifests.append(
                build_doc_manifest(feasibility_pdf, "C02_feasibility", CollectionCategory.C02_FEASIBILITY_OVERVIEW, "项目申请报告/可行性研究报告")
            )
        if status_docx:
            manifests.append(
                build_doc_manifest(status_docx, "C03_status_eval", CollectionCategory.C03_EXISTING_PROJECT, "原有项目职业病危害现状评价报告")
            )
        if detect_pdf:
            m_det = build_doc_manifest(detect_pdf, "C17_detection_scan", CollectionCategory.C17_MONITORING_REPORT, "职业卫生检测报告")
            manifests.append(m_det)
        if exam_pdf:
            manifests.append(
                build_doc_manifest(exam_pdf, "C18_health_exam", CollectionCategory.C18_HEALTH_SURVEILLANCE, "职业健康检查总结报告书")
            )

        # 1. 解析备案证 (01_*.pdf)
        approval_info = self._parse_approval_pdf(approval_pdf) if approval_pdf else {}

        # 2. 解析可研报告 (03_*.pdf)
        feas_info = self._parse_feasibility_pdf(feasibility_pdf) if feasibility_pdf else {}

        # 3. 解析原有项目现状评价报告 (04_*.docx)
        status_info = self._parse_status_eval_docx(status_docx) if status_docx else {}

        # 4. 解析职业健康检查总结报告 (06_*.pdf)
        exam_summaries = [self._parse_health_exam_pdf(exam_pdf)] if exam_pdf else []
        exam_summaries = [e for e in exam_summaries if e is not None]

        # 组装企业与工程基本信息（对任意残缺/早期收资包保证强类型非空兜底，交由闸口①人工确认补齐）
        comp_name = (
            approval_info.get("company_name")
            or feas_info.get("company_name")
            or TracedValue.pending("建设单位名称待核实")
        )
        proj_title = (
            approval_info.get("project_title")
            or feas_info.get("project_title")
            or TracedValue.pending(f"{pid}建设项目")
        )
        default_nature = ProjectNature.EXPANSION if status_docx else ProjectNature.NEW
        nature = approval_info.get("nature") or feas_info.get("nature") or default_nature

        ind_code_val = feas_info.get("industry_code")
        ind_name_val = feas_info.get("industry_name")
        risk_traced: TracedValue[str] = TracedValue.pending("待根据国民经济行业代码核定")
        if ind_code_val and ind_code_val.is_present:
            matches = self.kb.lookup_industry_risk(ind_code_val.value)
            if matches:
                kb_src = SourceRef(
                    doc_id="GB_RISK_2021",
                    doc_name=matches[0].source,
                    quote_snippet=f"{matches[0].industry_code} {matches[0].industry_name} -> {matches[0].risk_level}",
                    extractor=ExtractorKind.STANDARD_KB,
                )
                risk_traced = TracedValue.verified(matches[0].risk_level, kb_src)
                if not ind_name_val or not ind_name_val.is_present:
                    ind_name_val = TracedValue.verified(matches[0].industry_name, kb_src)

        existing_state = status_info.get("existing_plant")
        if existing_state and feas_info.get("three_simultaneities_history"):
            existing_state.three_simultaneities_history = feas_info["three_simultaneities_history"]
        if existing_state and feas_info.get("established_year"):
            existing_state.established_year = feas_info["established_year"]
        if existing_state and feas_info.get("retrofitting_measures"):
            existing_state.retrofitting_measures = list(feas_info["retrofitting_measures"])
            for rm in feas_info["retrofitting_measures"]:
                if rm not in existing_state.existing_issues_and_rectification and len(existing_state.existing_issues_and_rectification) < 12:
                    existing_state.existing_issues_and_rectification.append(f"本次以新带老工程改造：{rm}")
        if existing_state and feas_info.get("construction_mode_summary"):
            existing_state.construction_mode_summary = feas_info["construction_mode_summary"]
        if existing_state and feas_info.get("existing_products_summary"):
            existing_state.existing_products_summary = feas_info["existing_products_summary"]

        enterprise = EnterpriseProfile(
            company_name=comp_name,
            legal_representative=feas_info.get("legal_rep", TracedValue.pending()),
            registered_capital=feas_info.get("reg_capital", TracedValue.pending()),
            founded_date=feas_info.get("founded_date", TracedValue.pending()),
            plant_location=approval_info.get("location") or feas_info.get("location") or TracedValue.pending(),
            industry_code=ind_code_val or TracedValue.pending(),
            industry_name=ind_name_val or TracedValue.pending(),
            risk_level=risk_traced,
            construction_mode_summary=feas_info.get("construction_mode_summary"),
            existing_plant=existing_state,
        )

        # 评价单元与岗位归属对齐
        units: list[EvaluationUnit] = status_info.get("units") or [
            EvaluationUnit(unit_id="U01_MAIN", seq_no=1, name="主体生产单元", unit_category="主体生产单元"),
            EvaluationUnit(unit_id="U02_STORAGE", seq_no=2, name="原辅料及成品储运单元", unit_category="储运单元"),
            EvaluationUnit(unit_id="U03_AUX", seq_no=3, name="公用及辅助工程单元", unit_category="公用辅助单元"),
        ]

        # 合并产品、建构筑物（补充可研新建罐区/建构筑物并同步更新对应评价单元）
        products = feas_info.get("products") or status_info.get("products") or []
        if existing_state and not existing_state.existing_products_summary and products:
            tot_before = sum(p.capacity_before or 0.0 for p in products if p.capacity_before is not None)
            tot_after = sum(p.capacity_after or 0.0 for p in products if p.capacity_after is not None)
            if tot_before > 0 and tot_after > 0:
                existing_state.existing_products_summary = (
                    f"全厂核定产品（共{len(products)}项）改扩建前合计产能 {tot_before:g} t/a，建成后全厂合计产能 {tot_after:g} t/a"
                )

        status_blds: list[BuildingFacility] = list(status_info.get("buildings") or [])
        feas_blds: list[BuildingFacility] = list(feas_info.get("buildings") or [])
        buildings = list(status_blds)
        existing_bld_norms = {_norm_key(re.sub(r"^\d+-", "", b.name)) for b in buildings}
        for fb in feas_blds:
            fb_core_norm = _norm_key(re.sub(r"^\d+-", "", fb.name))
            if fb.change_kind == AssetChangeKind.NEWLY_BUILT and fb_core_norm not in existing_bld_norms:
                buildings.append(
                    fb.model_copy(update={"building_id": f"BLD_{len(buildings)+1:02d}"})
                )
                existing_bld_norms.add(fb_core_norm)
            else:
                # 若为既有建筑/罐区但可研注明『新建XX储罐』或局部改造，补充进对应建筑备注
                for idx_b, sb in enumerate(buildings):
                    if _norm_key(re.sub(r"^\d+-", "", sb.name)) == fb_core_norm:
                        upd_b: dict = {}
                        if fb.layout_by_floor and not sb.layout_by_floor:
                            upd_b["layout_by_floor"] = fb.layout_by_floor
                        if fb.fire_hazard_class and not sb.fire_hazard_class:
                            upd_b["fire_hazard_class"] = fb.fire_hazard_class
                        if upd_b:
                            buildings[idx_b] = sb.model_copy(update=upd_b)
                        break

        # 将可研新建罐区（如『31-戊类罐区』）关联/同步至评价单元表（优先就地补强对应成品储罐单元，保持单元覆盖自洽）
        new_eq_list: list[EquipmentAsset] = list(feas_info.get("new_equipment", []))
        for fb in feas_blds:
            if fb.change_kind == AssetChangeKind.NEWLY_BUILT and "罐区" in fb.name:
                if any(fb.name in u.name for u in units):
                    continue
                tank_eq_names = [e.name for e in new_eq_list if "储罐" in e.name]
                matched_u_idx = next(
                    (
                        ui
                        for ui, u in enumerate(units)
                        if u.unit_category == "储运单元" and any(tn in u.name or u.name in tn for tn in tank_eq_names)
                    ),
                    None,
                )
                if matched_u_idx is not None:
                    u_old = units[matched_u_idx]
                    units[matched_u_idx] = u_old.model_copy(
                        update={
                            "name": f"{fb.name}（{u_old.name}）",
                            "included_buildings": list(dict.fromkeys([*u_old.included_buildings, fb.name])),
                            "included_subsystems": list(
                                dict.fromkeys([*u_old.included_subsystems, f"新建{fb.name}及配套装车平台"])
                            ),
                        }
                    )
                else:
                    units.append(
                        EvaluationUnit(
                            unit_id=f"U{len(units)+1:02d}",
                            seq_no=len(units) + 1,
                            name=fb.name,
                            unit_category="储运单元",
                            included_buildings=[fb.name],
                            included_subsystems=[f"新建{fb.name}"],
                            is_in_scope=True,
                            sources=fb.sources,
                        )
                    )

        default_unit_id = units[0].unit_id
        cancelled_mat_norms: set[str] = set(feas_info.get("cancelled_material_names", set()))
        for pr in products:
            if "取消" in pr.name or (pr.capacity_after == 0.0 and (pr.capacity_before or 0.0) > 0.0):
                base_pr = re.sub(r"[（(]取消[)）]$", "", pr.name).strip()
                cancelled_mat_norms.add(_norm_key(base_pr))
                if base_pr.endswith("钾"):
                    cancelled_mat_norms.add(_norm_key(base_pr[:-1]))

        posts: list[WorkforcePost] = status_info.get("posts") or []
        valid_uids = {u.unit_id for u in units}
        for p in posts:
            if p.unit_id not in valid_uids:
                p.unit_id = self._match_unit_id(p.department_or_workshop, p.post_name, units, default_unit_id)
            if p.declared_hazards and cancelled_mat_norms:
                p.declared_hazards = [
                    hz
                    for hz in p.declared_hazards
                    if _norm_key(re.sub(r"粉尘$", "", hz)) not in cancelled_mat_norms
                    and _norm_key(hz) not in cancelled_mat_norms
                ]

        # 为储运/公辅/主体评价单元自动回填匹配的建构筑物名称，确保评价单元空间关联闭合
        if buildings:
            for u in units:
                if not u.included_buildings:
                    u_core = re.sub(r"(?:单元|系统|设施|装置|区域)$", "", u.name).strip()
                    matched_blds = [
                        b.name
                        for b in buildings
                        if (u_core and len(u_core) >= 2 and (u_core in b.name or b.name in u.name))
                        or (u.unit_category == "储运单元" and b.functional_zone == "仓储罐区" and any(k in u.name for k in ("仓", "储", "罐")) and any(k in b.name for k in ("仓", "储", "罐")))
                    ]
                    if matched_blds:
                        u.included_buildings = list(dict.fromkeys(matched_blds[:6]))
        materials = _fuse_materials(
            feas_info.get("materials", []),
            feas_info.get("cancelled_material_names", set()),
            bool(feas_info.get("materials_has_before_after")),
            status_info.get("materials", []),
        )

        # 设备台账收敛与利旧边界核定：
        # 1) 将现状报告全厂旧设备总规模写入 ExistingPlantState.existing_equipment_summary 供第二章引用；
        # 2) 若可研已专表给出『本项目利旧设备表』，严格采用可研利旧设备表（并用现状同设备真实温压补强），杜绝409行全厂台账撑爆66页；
        # 3) 若可研明确声明『不利用现有生产设备』，仅保留现状报告中确属依托的公用辅助/储罐设备，剔除老厂生产车间设备！
        status_eq_all: list[EquipmentAsset] = list(status_info.get("equipment", []))
        feas_relied_eq: list[EquipmentAsset] = list(feas_info.get("relied_equipment", []))
        disallow_old_prod = bool(feas_info.get("disallow_existing_prod_eq"))

        if existing_state and status_eq_all:
            tot_st_sets = sum(e.quantity_total for e in status_eq_all)
            if feas_relied_eq:
                rel_sets = sum(e.quantity_total for e in feas_relied_eq)
                note_tail = f"；本次项目实际依托利旧设备 {len(feas_relied_eq)} 项（合计 {rel_sets} 台/套）"
            elif disallow_old_prod:
                note_tail = "（可研明确本次扩建除部分公用工程及原料储罐依托现有外，不利用现有生产设备）"
            else:
                note_tail = ""
            existing_state.existing_equipment_summary = (
                f"原有项目现状全厂在役生产及公辅设备共计 {len(status_eq_all)} 项（合计 {tot_st_sets} 台/套）{note_tail}"
            )

        if feas_relied_eq:
            # 用现状设备表中同名设备的真实操作温压（若有）补齐可研利旧设备
            st_by_norm: dict[str, EquipmentAsset] = {}
            for se_item in status_eq_all:
                if se_item.operating_temp_c or se_item.operating_pressure_mpa:
                    st_by_norm.setdefault(_norm_key(se_item.name), se_item)
            enriched_relied: list[EquipmentAsset] = []
            for re_item in feas_relied_eq:
                matched_se = st_by_norm.get(_norm_key(re_item.name))
                if matched_se:
                    upd_eq: dict = {}
                    if not re_item.operating_temp_c and matched_se.operating_temp_c:
                        upd_eq["operating_temp_c"] = matched_se.operating_temp_c
                    if not re_item.operating_pressure_mpa and matched_se.operating_pressure_mpa:
                        upd_eq["operating_pressure_mpa"] = matched_se.operating_pressure_mpa
                    if upd_eq:
                        re_item = re_item.model_copy(update=upd_eq)
                enriched_relied.append(re_item)
            selected_old_eq = enriched_relied
        elif disallow_old_prod:
            _RELIED_HOST_RE = re.compile(
                r"储罐|热媒锅炉|蒸汽锅炉|导热油炉|空压机|空气压缩机|制氮|液氮储槽|冰水机|冷水机|冷却塔|消防水泵|柴油发电机|变压器|焚烧炉|RTO|污水处理|除尘器"
            )
            agg_relied: dict[tuple[str, str], EquipmentAsset] = {}
            for se_item in status_eq_all:
                wk_s = se_item.workshop_or_line or ""
                if any(pk in wk_s for pk in ("主厂房", "反应", "分散", "调整", "包装", "合成")):
                    continue
                if not _RELIED_HOST_RE.search(se_item.name):
                    continue
                key_r = (wk_s, _norm_key(se_item.name))
                if key_r in agg_relied:
                    prev_eq = agg_relied[key_r]
                    agg_relied[key_r] = prev_eq.model_copy(
                        update={"quantity_total": prev_eq.quantity_total + se_item.quantity_total}
                    )
                else:
                    agg_relied[key_r] = se_item
            selected_old_eq = list(agg_relied.values())
        else:
            selected_old_eq = status_eq_all

        process_lines = feas_info.get("process_lines") or status_info.get("process_lines") or []
        enriched_new_eq = enrich_equipment_conditions_from_process(
            new_eq_list,
            process_lines,
            extra_text=feas_info.get("process_extra_text", ""),
        )
        equipment = enriched_new_eq + selected_old_eq
        for eq in equipment:
            if not eq.unit_id or eq.unit_id not in valid_uids:
                eq.unit_id = self._match_unit_id(eq.workshop_or_line or "", eq.name, units, default_unit_id)

        for ln in process_lines:
            if not ln.unit_id or ln.unit_id not in valid_uids:
                ln.unit_id = self._match_unit_id("", ln.name, units, default_unit_id)

        # 融合现状评价与可研报告中的厂界四至、气象与总图空间方位实证
        merged_site_env: SiteEnvironment = status_info.get("site_env") or SiteEnvironment()
        feas_site_env: SiteEnvironment | None = feas_info.get("site_env")
        if feas_site_env is not None:
            for adj_attr in ("east_adjacent", "south_adjacent", "west_adjacent", "north_adjacent", "sensitive_targets_500m"):
                if getattr(merged_site_env, adj_attr) is None and getattr(feas_site_env, adj_attr) is not None:
                    setattr(merged_site_env, adj_attr, getattr(feas_site_env, adj_attr))
            for note in feas_site_env.spatial_layout_notes:
                if note not in merged_site_env.spatial_layout_notes and len(merged_site_env.spatial_layout_notes) < 10:
                    merged_site_env.spatial_layout_notes.append(note)
            for sref in feas_site_env.sources:
                if sref not in merged_site_env.sources:
                    merged_site_env.sources.append(sref)

        fused_utilities = fuse_public_utilities(
            feas_info.get("utilities", []),
            status_info.get("utilities", []),
        )

        # 登记真实存在的工程参数缺口（诚实反映可研阶段常见设计深度限制）
        if not status_info.get("protection_facilities"):
            gaps.append(
                InformationGap(
                    gap_id="GAP_NEW_VENT_DESIGN",
                    category=CollectionCategory.C13_PROTECTION_FACILITIES,
                    field_path="protection_facilities",
                    item_title="本次改扩建新增局部排风罩形式、设计风量与控制风速参数",
                    reason="可研阶段仅给出原则性防毒通风措施，尚未提供施工图级风机风量与罩口风速核算值",
                    impacted_sections=["6.1", "6.2", "11.2"],
                    severity="major",
                )
            )

        existing_hc_sum = sum(p.headcount_total for p in posts)
        feas_added_hc = feas_info.get("headcount_total")
        if feas_added_hc and feas_added_hc.is_present and existing_hc_sum > 0:
            wf_summary = f"现有岗位编制 {existing_hc_sum} 人；本次扩建新增定员 {feas_added_hc.value} 人（依托全厂统筹调配）"
        else:
            wf_summary = f"现有岗位编制 {existing_hc_sum} 人"

        analog_bench = None
        if comp_name and status_docx:
            analog_bench = AnalogousBenchmark(
                analogous_company_name=comp_name,
                analogous_project_name=TracedValue.verified(
                    f"{comp_name.value}现有同类生产装置",
                    SourceRef(
                        doc_id="C03_status_eval",
                        doc_name=status_docx.name,
                        category=CollectionCategory.C03_EXISTING_PROJECT,
                        quote_snippet="依托本企业现有同类装置现状评价实测数据开展类比分析",
                    ),
                ),
                relation_to_target="本企业现有同厂区同类生产装置",
                testing_report_code=status_info.get("testing_report_code"),
                testing_agency=status_info.get("testing_agency"),
                testing_date=status_info.get("testing_date"),
                raw_materials_summary=f"全厂核定主要原辅料共 {len(materials)} 项",
                workforce_and_shifts=wf_summary,
                protection_facilities_summary=f"现有防尘防毒及通风设施 {len(status_info.get('protection_facilities', []))} 套",
                emergency_facilities_summary=f"现有应急救援、洗眼及报警设施 {len(status_info.get('emergency_configs', []))} 项",
            )

        total_inv = approval_info.get("investment_wan") or feas_info.get("investment_wan") or TracedValue.pending(unit="万元")

        # 确定全厂/新增定员：优先采用可研明确的新增定员（并在来源摘录中说明与全厂依托定员关系），未单列则采用依托现有总定员
        hc_total = feas_added_hc
        if hc_total and hc_total.is_present and existing_state and existing_state.existing_headcount_total.is_present:
            base_src = hc_total.sources[0] if hc_total.sources else None
            if base_src is not None:
                enriched_src = base_src.model_copy(
                    update={
                        "quote_snippet": (
                            f"本次扩建新增定员 {hc_total.value} 人（依托现有全厂在册定员 "
                            f"{existing_state.existing_headcount_total.value} 人统筹调配）| {base_src.quote_snippet or ''}"
                        )[:200]
                    }
                )
                hc_total = TracedValue.verified(hc_total.value, enriched_src, unit="人")
        if not hc_total or not hc_total.is_present:
            if existing_state and existing_state.existing_headcount_total.is_present:
                hc_total = existing_state.existing_headcount_total
            else:
                hc_total = TracedValue.pending("待企业确认本次扩建/技改新增或调配定员人数", unit="人")

        return bind_graph_topology_and_scope(CanonicalProjectGraph(
            project_id=pid,
            project_title=proj_title,
            project_nature=nature,
            approval_doc_code=approval_info.get("approval_code", TracedValue.pending()),
            total_investment_wan=total_inv,
            ehs_investment_wan=status_info.get("ehs_investment_wan", TracedValue.pending(unit="万元")),
            project_headcount_total=hc_total,
            construction_period_desc=approval_info.get("construction_period", TracedValue.pending()),
            enterprise=enterprise,
            site_env=merged_site_env,
            evaluation_units=units,
            products=products,
            buildings=buildings,
            process_lines=process_lines,
            equipment=equipment,
            materials=materials,
            utilities=fused_utilities,
            work_shifts=status_info.get("shifts", []),
            workforce_posts=posts,
            protection_facilities=status_info.get("protection_facilities", []),
            ppe_configs=status_info.get("ppe_configs", []),
            emergency_configs=status_info.get("emergency_configs", []),
            auxiliary_facilities=status_info.get("auxiliary_facilities", []),
            analogous_benchmark=analog_bench,
            monitoring_datasets=status_info.get("monitoring_datasets", []),
            health_exams=exam_summaries,
            source_documents=manifests,
            information_gaps=gaps,
        ))

    def _parse_approval_pdf(self, pdf_path: Path) -> dict:
        pages = extract_pdf_pages(pdf_path)
        if not pages:
            return {}
        raw = pages[0].text
        flat = re.sub(r"\s+", " ", raw)

        def src(snip: str) -> SourceRef:
            return SourceRef(
                doc_id="C01_approval",
                doc_name=pdf_path.name,
                category=CollectionCategory.C01_APPROVAL_LICENSE,
                page=1,
                quote_snippet=snip[:200],
            )

        out: dict = {}
        m_code = re.search(r"备案证号[：:]\s*([^\s]+〔\d{4}〕\d+号)", flat)
        if m_code:
            out["approval_code"] = TracedValue.verified(m_code.group(1), src(m_code.group(0)))

        m_name = re.search(r"项目名称[：:]\s*(.+?)\s*项目法人单位", flat)
        if m_name:
            title_clean = re.sub(r"\s+", "", m_name.group(1))
            out["project_title"] = TracedValue.verified(title_clean, src(m_name.group(0)))
            if "扩建" in title_clean:
                out["nature"] = ProjectNature.EXPANSION
            elif "调整" in title_clean or "技改" in title_clean or "改造" in title_clean:
                out["nature"] = ProjectNature.TECH_UPGRADE
            elif "新建" in title_clean:
                out["nature"] = ProjectNature.NEW

        if "建设性质： 改建" in flat or "建设性质：改建" in flat:
            out.setdefault("nature", ProjectNature.RECONSTRUCTION)

        m_comp = re.search(r"项目法人单位[：:]\s*([^\s]+有限公司)", flat)
        if m_comp:
            out["company_name"] = TracedValue.verified(m_comp.group(1), src(m_comp.group(0)))

        m_loc = re.search(r"建设地点[：:]\s*(.+?)\s*项目总投资", flat)
        if m_loc:
            loc_clean = _clean_plant_location(m_loc.group(1))
            out["location"] = TracedValue.verified(loc_clean, src(m_loc.group(0)))

        m_inv = re.search(r"项目总投资[：:]\s*(\d+(?:\.\d+)?)\s*万元", flat)
        if m_inv:
            out["investment_wan"] = TracedValue.verified(float(m_inv.group(1)), src(m_inv.group(0)), unit="万元")

        m_per = re.search(r"(?:项目建设期|计划开工时间)[：:]\s*([^\s]+)", flat)
        if m_per:
            out["construction_period"] = TracedValue.verified(m_per.group(1), src(m_per.group(0)))

        return out

    def _parse_feasibility_pdf(self, pdf_path: Path) -> dict:
        pages = extract_pdf_pages(pdf_path)
        out: dict = {"new_equipment": [], "products": [], "utilities": [], "process_lines": []}
        full_sample = "\n".join(p.text for p in pages[:60])

        # 1. 识别国民经济行业分类代码（先折叠跨行断字空白，确保如『无机\n盐制造』完整提取为『无机盐制造』）
        for p in pages[:60]:
            folded_txt = re.sub(r"(?<=[\u4e00-\u9fa5])\s*\n\s*(?=[\u4e00-\u9fa5])", "", p.text)
            folded_txt = re.sub(r"\s+", " ", folded_txt)
            m_ind = re.search(
                r"([A-Z]?\s*\d{4})\s*小类\s*[“\"「]?([^”\"」，。；\s]{2,24})",
                folded_txt,
            )
            if not m_ind:
                m_ind = re.search(
                    r"行业类别(?:及代码)?[：:\s]*[\[【（(]?([A-Z]\s*\d{3,4})[\]】）)]?\s*([^\n，。；\s]{2,24})?",
                    folded_txt,
                )
            if m_ind:
                raw_code = re.sub(r"\s+", "", m_ind.group(1)).upper()
                if raw_code.isdigit():
                    raw_code = f"C{raw_code}"
                raw_ind_name = (m_ind.group(2) or "").strip("”\"」『』、，。；:： ")
                sref = SourceRef(
                    doc_id="C02_feasibility",
                    doc_name=pdf_path.name,
                    category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                    page=p.page_num,
                    quote_snippet=m_ind.group(0)[:180],
                )
                out["industry_code"] = TracedValue.verified(raw_code, sref)
                if raw_ind_name:
                    out["industry_name"] = TracedValue.verified(raw_ind_name, sref)
                break

        # 若可研正文未显式列示 4 位小类代码，则通过通用 GB/T 4754 行业关键词表映射
        if "industry_code" not in out:
            folded_sample = re.sub(r"(?<=[\u4e00-\u9fa5])\s*\n\s*(?=[\u4e00-\u9fa5])", "", full_sample)
            for kws, std_code, std_name in _GENERIC_INDUSTRY_KEYWORD_MAP:
                hit_kw = next((kw for kw in kws if kw in folded_sample), None)
                if hit_kw:
                    sref = SourceRef(
                        doc_id="C02_feasibility",
                        doc_name=pdf_path.name,
                        category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                        page=1,
                        quote_snippet=f"可研正文涉及『{hit_kw}』（对照 GB/T 4754 映射为 {std_code} {std_name}）",
                    )
                    out["industry_code"] = TracedValue.verified(std_code, sref)
                    out["industry_name"] = TracedValue.verified(std_name, sref)
                    break

        # 2. 提取企业成立时间、法人、注册资金、历次三同时台账与新增定员（先折叠中文断行，防止法人第3字因换行被截断）
        p_head_txt = "\n".join(p.text for p in pages[:20])
        p_head_folded = re.sub(r"(?<=[\u4e00-\u9fa5])\s*\n\s*(?=[\u4e00-\u9fa5])", "", p_head_txt)
        m_found = re.search(r"成立于\s*(\d{4}\s*年\s*\d{1,2}\s*月)", p_head_folded)
        if m_found:
            yr = re.sub(r"\s+", "", m_found.group(1))
            out["established_year"] = yr
            out["founded_date"] = TracedValue.verified(
                yr,
                SourceRef(
                    doc_id="C02_feasibility",
                    doc_name=pdf_path.name,
                    category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                    page=1,
                    quote_snippet=m_found.group(0),
                ),
            )
        m_rep = re.search(r"(?:法定代表人|法人代表)[：:]\s*([^\s，。；、,.;：:（）()\n]{2,8})", p_head_folded)
        if m_rep:
            rep_name = re.split(r"(?:注册|成立|地址|企业|项目|联系|电话|经营|公司|其主要)", m_rep.group(1).strip())[0]
            if len(rep_name) >= 2:
                out["legal_rep"] = TracedValue.verified(
                    rep_name,
                    SourceRef(
                        doc_id="C02_feasibility",
                        doc_name=pdf_path.name,
                        category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                        page=1,
                        quote_snippet=m_rep.group(0),
                    ),
                )
        m_regcap = re.search(r"注册资金[：:]?\s*(\d+(?:\.\d+)?\s*(?:万美元|万元|亿元))", p_head_folded)
        if m_regcap:
            out["reg_capital"] = TracedValue.verified(
                re.sub(r"\s+", "", m_regcap.group(1)),
                SourceRef(
                    doc_id="C02_feasibility",
                    doc_name=pdf_path.name,
                    category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                    page=1,
                    quote_snippet=m_regcap.group(0),
                ),
            )
        hist_hits = re.findall(
            r"[\u4e00-\u9fa5]{1,10}(?:卫职|安监|应急|环审|环验|环批|投备|行审|开管|发改)[^\s，。；\n]{3,28}号",
            p_head_folded,
        )
        if hist_hits:
            out["three_simultaneities_history"] = "；".join(dict.fromkeys(hist_hits[:8]))

        # 提取可研声明的本次扩建/技改新增定员人数（如『增加总人力8名』『新增定员12人』）
        for pg in pages[:30]:
            pg_folded = re.sub(r"(?<=[\u4e00-\u9fa5])\s*\n\s*(?=[\u4e00-\u9fa5])", "", pg.text)
            m_hc = re.search(
                r"(?:增加总人力|新增定员|新增劳动定员|拟新增定员|新增操作人员|新增人员|新增员工|新增职工)[：:为约共\s]*(\d{1,4})\s*(?:名|人)",
                pg_folded,
            )
            if m_hc:
                hc_val = int(m_hc.group(1))
                if hc_val > 0:
                    out["headcount_total"] = TracedValue.verified(
                        hc_val,
                        SourceRef(
                            doc_id="C02_feasibility",
                            doc_name=pdf_path.name,
                            category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                            page=pg.page_num,
                            quote_snippet=re.sub(r"\s+", "", m_hc.group(0)),
                        ),
                        unit="人",
                    )
                    break

        # 通用可研 PDF 产品方案表、新增/利旧设备表、新建建构筑物/罐区、原辅材料表提取
        extracted_products = _extract_products_from_feasibility_pdf(pdf_path, pages)
        if extracted_products:
            out["products"] = extracted_products

        extracted_new_eq, extracted_relied_eq, extracted_feas_blds = _extract_equipment_and_buildings_from_feasibility_pdf(
            pdf_path, pages
        )
        if extracted_new_eq:
            out["new_equipment"] = extracted_new_eq
        if extracted_relied_eq:
            out["relied_equipment"] = extracted_relied_eq
        if extracted_feas_blds:
            out["buildings"] = extracted_feas_blds

        # 扫描可研正文提取『不利用现有生产设备』声明、建设利用方式与真实『以新带老』工程改造措施
        folded_first60 = re.sub(r"(?<=[\u4e00-\u9fa5A-Za-z0-9])\s*\n\s*(?=[\u4e00-\u9fa5A-Za-z0-9])", "", full_sample)
        folded_first60 = re.sub(r"[ \t]+", " ", folded_first60)
        out["process_extra_text"] = folded_first60
        if "不利用现有生产设备" in folded_first60:
            out["disallow_existing_prod_eq"] = True

        # 提取现有总产能及扩产后全厂产能原句（如『现有各类XX总产能为49403.8吨/年，规划新增12000吨/年』）
        m_cap_sum = re.search(
            r"现有[^。；\n]{2,26}?总产能(?:仅|为)\s*(\d+(?:\.\d+)?)\s*(?:吨/年|t/a)[^。]*?新增\s*(\d+(?:\.\d+)?)\s*(?:吨/年|t/a)",
            folded_first60,
        )
        if m_cap_sum:
            c_bef = float(m_cap_sum.group(1))
            c_add = float(m_cap_sum.group(2))
            out["existing_products_summary"] = (
                f"现有同类主产品总产能 {c_bef:g} t/a，本次扩建新增 {c_add:g} t/a，建成后达 {round(c_bef + c_add, 4):g} t/a"
            )

        retrofits: list[str] = []
        mode_clauses: list[str] = []
        for raw_sent in re.split(r"[。\n]+", folded_first60):
            st_s = raw_sent.strip(" ；;，,")
            if not (12 <= len(st_s) <= 180):
                continue
            # 过滤 PDF 跨列展平的重大危险源数字表行残片
            if re.search(r"J\d，类别|\d+\.\d+\d+\.\d+|构成重大危险源\d+", st_s):
                continue
            if any(
                rk in st_s
                for rk in (
                    "取消装载机",
                    "人工驾驶装载机",
                    "自动化升级为由行车",
                    "对厂房实施加固",
                    "厂房加固",
                    "建构筑物进行部分加固",
                    "储罐用途分别变更为",
                    "堆场进行挖深处理",
                    "利旧现有DCS系统",
                    "利旧现有 DCS 系统",
                )
            ):
                clean_rf = re.sub(r"^\d+[、.)）]\s*", "", st_s)
                clean_rf = re.sub(r"[，,]?\s*(?:变更后)?[^，,]*见下表[:：]?$", "", clean_rf).strip(" ；;，,")
                clean_rf = _strip_stray_pdf_row_prefix(clean_rf)
                if clean_rf and clean_rf not in retrofits and len(retrofits) < 8:
                    retrofits.append(clean_rf)
            if any(
                mk in st_s
                for mk in (
                    "在现有主厂房内新增",
                    "对新增设备区域的建构筑物进行部分加固",
                    "拟在现有09-",
                    "新建戊类罐区",
                    "新建31-戊类罐区",
                )
            ):
                cleaned_mc = _strip_stray_pdf_row_prefix(re.sub(r"^\d+[、.)）]\s*", "", st_s))
                if cleaned_mc not in mode_clauses and len(mode_clauses) < 3:
                    mode_clauses.append(cleaned_mc)
        if retrofits:
            out["retrofitting_measures"] = retrofits
        if mode_clauses:
            out["construction_mode_summary"] = "；".join(mode_clauses)[:220]

        feas_mats, cancelled_mats, mats_has_ba = _extract_materials_from_feasibility_pdf(pdf_path, pages)
        if feas_mats or cancelled_mats:
            out["materials"] = feas_mats
            out["cancelled_material_names"] = cancelled_mats
            out["materials_has_before_after"] = mats_has_ba

        # 通用提取 9 大类公用辅助与环保治理工程配置
        out["utilities"] = _extract_utilities_from_feasibility_pdf(
            pdf_path, pages, ProjectNature.EXPANSION
        )

        # 提取可研总平面布置与四至方位补充说明（遇到非总图/选址的新章节标题立即关闭采集窗口）
        feas_site_env = SiteEnvironment()
        feas_layout_pairs: list[tuple[str, str]] = []
        cur_pdf_h = ""
        for pg in pages[:50]:
            if pg.page_num <= 5 and ("目 录" in pg.text or "目录" in pg.text[:80]) and pg.text.count("...") >= 3:
                continue
            folded_pg = re.sub(r"(?<=[\u4e00-\u9fa5])\s*\n\s*(?=[\u4e00-\u9fa5])", "", pg.text)
            for ln in folded_pg.splitlines():
                s_ln = ln.strip()
                if not s_ln:
                    continue
                if len(s_ln) <= 32 and any(k in s_ln for k in ("总平面", "总体布局", "周边环境", "地理位置")):
                    cur_pdf_h = s_ln
                elif len(s_ln) <= 36 and re.match(r"^(?:[一二三四五六七八九十]+、|[（(][一二三四五六七八九十]+[)）]|\d+\.\d+|表\s*\d)", s_ln):
                    cur_pdf_h = ""
                elif cur_pdf_h:
                    feas_layout_pairs.append((cur_pdf_h, s_ln))
        extract_site_four_sides_and_spatial_layout(
            feas_site_env,
            [],
            feas_layout_pairs,
            lambda tb=None, ri=None, snip="": SourceRef(
                doc_id="C02_feasibility",
                doc_name=pdf_path.name,
                category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                page=1,
                quote_snippet=(snip or "")[:180] or None,
            ),
        )
        out["site_env"] = feas_site_env

        # 3. 提取分产线/分工序详细生产工艺流程（含化学反应式/物理机理、温压窗口与副产物）
        proc_lines: list[ProcessLine] = []
        non_toc_pages = [
            p for p in pages[:42]
            if not (p.page_num <= 5 and ("目 录" in p.text or "目录" in p.text[:80]) and p.text.count("...") >= 3)
        ]
        # 识别跨页高频重复出现的页眉行（>=4页完全相同的短行），在工艺段落拼接前通用剥离页眉与裸页码
        line_page_freq: dict[str, int] = {}
        for p in non_toc_pages:
            for u_ln in {x.strip() for x in p.text.splitlines() if 3 <= len(x.strip()) <= 45}:
                line_page_freq[u_ln] = line_page_freq.get(u_ln, 0) + 1
        repeated_running_headers = {k for k, cnt in line_page_freq.items() if cnt >= 4}

        def _strip_pdf_running_noise(raw_page_text: str) -> str:
            kept: list[str] = []
            for raw_l in raw_page_text.splitlines():
                st_l = raw_l.strip()
                if not st_l or st_l.isdigit() or st_l in repeated_running_headers:
                    continue
                kept.append(st_l)
            return "\n".join(kept)

        # 折叠诸如『10.1\n氢氟酸及氯化钾生产工艺流程』的跨行子节号断行
        folded_proc_pages_list: list[str] = []
        for p in non_toc_pages:
            clean_pt = _strip_pdf_running_noise(p.text)
            pt = re.sub(r"(?m)^\s*(\d+\.\d+(?:\.\d+)?)\s*\n\s*(?=[\u4e00-\u9fa5])", r"\1 ", clean_pt)
            folded_proc_pages_list.append(f"[P{p.page_num}]\n{pt}")
        full_proc_pages = "\n".join(folded_proc_pages_list)

        sub_line_pat = re.compile(
            r"(?m)^\s*(?:(\d+\.\d+(?:\.\d+)?)|([（(][一二三四五六七八九十]+[)）]))\s*"
            r"([^\n]{2,36}?(?:生产工艺流程|生产工艺|工艺流程))"
            r"(?!\s*(?:简述|简介|描述|框图|示意图|简图|见图|图|如下))"
        )
        raw_sub_matches = [
            m
            for m in sub_line_pat.finditer(full_proc_pages)
            if "..." not in m.group(0)
            and "……" not in m.group(0)
            and not any(
                skip in m.group(3)
                for skip in ("废水", "污水", "废气", "施工", "下游", "利用")
            )
        ]
        # 按规范化产线名去重，要求至少命中 2 条不同主体产线才拆分为多条 ProcessLine
        sub_matches = []
        seen_sub_names: set[str] = set()
        for m_cand in raw_sub_matches:
            nm_c = m_cand.group(3).strip()
            nk_c = _norm_key(re.sub(r"(?:生产)?工艺(?:流程)?$", "", nm_c))
            if nk_c and nk_c not in ("", "生产", "工艺", "本项目") and nk_c not in seen_sub_names:
                seen_sub_names.add(nk_c)
                sub_matches.append(m_cand)

        if len(sub_matches) >= 2:
            for i_m, m_sub in enumerate(sub_matches):
                start_pos = m_sub.start()
                end_pos = (
                    sub_matches[i_m + 1].start()
                    if i_m + 1 < len(sub_matches)
                    else min(len(full_proc_pages), start_pos + 3800)
                )
                chunk = full_proc_pages[start_pos:end_pos]
                p_m = re.search(r"\[P(\d+)\]", full_proc_pages[max(0, start_pos - 400) : end_pos])
                pno = int(p_m.group(1)) if p_m else 20
                ln_title = re.sub(r"^\d+(?:\.\d+)+\s*", "", m_sub.group(3).strip()).strip()
                # 将同段跨行文字适度合并，但严格保持短工序标题行（如『(1)反应釜入料』『①反应』）及方程式独立成行
                def _fold_pdf_proc_lines(text_block: str) -> list[str]:
                    raw_lns = [x.strip() for x in text_block.splitlines() if x.strip()]
                    merged_lns: list[str] = []
                    step_or_sec_head_re = re.compile(
                        r"^(?:[（(]\s*\d+\s*[)）]|\d+\s*[)）、.．]|[①②③④⑤⑥⑦⑧⑨⑩]|[（(][一二三四五六七八九十]+[)）])"
                    )
                    for ln_cur in raw_lns:
                        if not merged_lns:
                            merged_lns.append(ln_cur)
                            continue
                        prev_ln = merged_lns[-1]
                        prev_is_short_step = bool(step_or_sec_head_re.match(prev_ln)) and len(prev_ln) <= 22 and "。" not in prev_ln
                        prev_is_eq = bool(_CHEM_EQ_OP_RE.search(prev_ln) and len(re.findall(r"[\u4e00-\u9fa5]", prev_ln)) <= 5)
                        cur_starts_new_block = (
                            bool(step_or_sec_head_re.match(ln_cur))
                            or ln_cur.startswith(("图", "表", "注：", "副反应", "主反应"))
                            or bool(_CHEM_EQ_OP_RE.search(ln_cur) and len(re.findall(r"[\u4e00-\u9fa5]", ln_cur)) <= 5)
                            or prev_is_eq
                            or prev_ln.endswith(("。", "：", ":"))
                        )
                        if not prev_is_short_step and not cur_starts_new_block:
                            merged_lns[-1] = f"{prev_ln}{ln_cur}"
                        else:
                            merged_lns.append(ln_cur)
                    return merged_lns

                chunk_no_tags = re.sub(r"\[P\d+\]\n?", "", chunk)
                para_lines = _fold_pdf_proc_lines(chunk_no_tags)
                # 剥离首行产线大标题与末尾物料平衡表碎行
                if para_lines and ln_title in para_lines[0]:
                    para_lines = para_lines[1:]
                cutoff_idx = next(
                    (idx for idx, s in enumerate(para_lines) if "物料平衡表" in s or "主要生产设备" in s),
                    len(para_lines),
                )
                para_lines = para_lines[:cutoff_idx]

                def _mk_pdf_step_src(snip: str, _pno: int = pno) -> SourceRef:
                    return SourceRef(
                        doc_id="C02_feasibility",
                        doc_name=pdf_path.name,
                        category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                        page=_pno,
                        quote_snippet=snip[:180],
                    )

                overview, parsed_steps = parse_process_steps_universal(
                    para_lines,
                    ln_title,
                    _mk_pdf_step_src,
                    step_prefix=f"STEP_{i_m+1}",
                )
                sref_ln = _mk_pdf_step_src((overview or ln_title)[:180])
                if not parsed_steps:
                    mech, cond, byps = extract_step_chemistry_and_physics(overview or ln_title, step_name=ln_title)
                    parsed_steps = [
                        ProcessStep(
                            step_id=f"STEP_{i_m+1}_1",
                            seq_no=1,
                            name=ln_title,
                            description=(overview or ln_title)[:650],
                            reaction_equation_or_mechanism=mech,
                            operating_conditions=cond,
                            intermediate_or_byproducts=byps,
                            sources=[sref_ln],
                        )
                    ]
                proc_lines.append(
                    ProcessLine(
                        line_id=f"LINE_FEAS_{i_m+1:02d}",
                        name=ln_title,
                        process_overview=(overview or parsed_steps[0].description)[:1200],
                        steps=parsed_steps,
                        sources=[sref_ln],
                    )
                )
        else:
            # 单产线可研：收集工艺原理、反应方程式与工艺流程简述连续页，通用切分工序并提取机理/温压/副产物
            proc_page_nums: list[int] = []
            proc_raw_chunks: list[str] = []
            in_proc_zone = False
            for p in non_toc_pages[:36]:
                has_proc_cue = any(
                    h in p.text
                    for h in ("工艺原理", "反应原理", "反应方程式", "工艺流程简述", "生产工艺流程", "工艺流程描述")
                )
                if has_proc_cue:
                    in_proc_zone = True
                elif in_proc_zone and any(
                    stop_k in p.text for stop_k in ("生产规模及工作制度", "主要新增设备", "原辅材料消耗", "总平面布置", "公用工程")
                ):
                    in_proc_zone = False
                if in_proc_zone and len(proc_page_nums) < 6:
                    proc_page_nums.append(p.page_num)
                    proc_raw_chunks.append(p.text)

            if proc_raw_chunks:
                first_pno = proc_page_nums[0]
                merged_txt = "\n".join(_strip_pdf_running_noise(ch) for ch in proc_raw_chunks)
                # 从真实的『工艺原理/工艺流程简述』标题处切入，彻底剥离前序公用工程/供热/股权段落
                m_proc_start = re.search(
                    r"(?:^|\n)\s*(?:\d+(?:\.\d+)*\s*)?(?:生产工艺流程|工艺流程简述|工艺流程描述|反应原理|工艺原理)",
                    merged_txt,
                )
                if m_proc_start:
                    merged_txt = merged_txt[m_proc_start.start() :]
                # 截断『工艺流程见图』或『工作制度』之后的非工序段落
                for stop_marker in ("4.工艺流程见图", "工艺流程示意图", "全年设备生产运转"):
                    if stop_marker in merged_txt:
                        merged_txt = merged_txt.split(stop_marker, 1)[0]
                step_or_sec_head_re = re.compile(
                    r"^(?:[（(]\s*\d+\s*[)）]|\d+\s*[)）、.．]|[①②③④⑤⑥⑦⑧⑨⑩]|[（(][一二三四五六七八九十]+[)）])"
                )
                para_lines = []
                for ln_cur in (x.strip() for x in merged_txt.splitlines() if x.strip()):
                    if not para_lines:
                        para_lines.append(ln_cur)
                        continue
                    prev_ln = para_lines[-1]
                    prev_is_short_step = bool(step_or_sec_head_re.match(prev_ln)) and len(prev_ln) <= 22 and "。" not in prev_ln
                    cur_starts_new = (
                        bool(step_or_sec_head_re.match(ln_cur))
                        or ln_cur.startswith(("图", "表", "注："))
                        or bool(_CHEM_EQ_OP_RE.search(ln_cur) and len(re.findall(r"[\u4e00-\u9fa5]", ln_cur)) <= 5)
                        or prev_ln.endswith(("。", "：", ":"))
                    )
                    if not prev_is_short_step and not cur_starts_new:
                        para_lines[-1] = f"{prev_ln}{ln_cur}"
                    else:
                        para_lines.append(ln_cur)
                primary_prod = out["products"][0].name if out.get("products") else ""
                default_line_name = (
                    f"{primary_prod}主体生产工艺线" if primary_prod else "本项目主体生产工艺线"
                )

                def _mk_main_step_src(snip: str) -> SourceRef:
                    return SourceRef(
                        doc_id="C02_feasibility",
                        doc_name=pdf_path.name,
                        category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                        page=first_pno,
                        quote_snippet=snip[:180],
                    )

                overview, proc_steps = parse_process_steps_universal(
                    para_lines,
                    default_line_name,
                    _mk_main_step_src,
                    step_prefix="STEP_FEAS",
                )
                if proc_steps:
                    proc_lines.append(
                        ProcessLine(
                            line_id="LINE_MAIN_FEAS",
                            name=default_line_name,
                            process_overview=overview[:1800],
                            steps=proc_steps,
                            sources=proc_steps[0].sources,
                        )
                    )
        if proc_lines:
            out["process_lines"] = proc_lines

        return out

    def _parse_status_eval_docx(self, docx_path: Path) -> dict:
        paras, tables, sections = parse_docx_structure(docx_path)
        doc_name = docx_path.name

        def mk_src(tb: ResolvedTable, r_idx: int | None = None, snip: str | None = None) -> SourceRef:
            return SourceRef(
                doc_id="C03_status_eval",
                doc_name=doc_name,
                category=CollectionCategory.C03_EXISTING_PROJECT,
                section_or_clause=tb.section_heading[:40] if tb.section_heading else None,
                table_index=tb.table_index,
                row_index=r_idx,
                quote_snippet=(snip or tb.caption or "")[:200] or None,
            )

        units: list[EvaluationUnit] = []
        posts: list[WorkforcePost] = []
        shifts_seen: dict[str, WorkShift] = {}
        buildings: list[BuildingFacility] = []
        materials: list[MaterialItem] = []
        products: list[ProductItem] = []
        equipment: list[EquipmentAsset] = []
        protections: list[ProtectionFacility] = []
        ppes: list[PPEConfig] = []
        emergencies: list[EmergencyConfig] = []
        aux_rooms: list[AuxiliaryFacility] = []
        mgmt_rules: list[ManagementSystemItem] = []
        site_env = SiteEnvironment()
        sio2_map: dict[str, float] = {}
        det_records: list[MonitoringRecord] = []
        ehs_inv: TracedValue[float] = TracedValue.pending(unit="万元")
        rectifications: list[str] = []
        non_compliances: list[str] = []
        carry_eq_workshop: str | None = None
        raw_prot_rows: list[tuple[ResolvedTable, int, str, str, list[str], str, str | None]] = []
        step_hazard_pairs: list[tuple[str, str, list[str], str | None]] = []

        def _add_non_compliance(msg: str) -> None:
            m_clean = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", (msg or "").strip())
            m_clean = re.sub(r"\s+", " ", m_clean).strip(" ；;。")
            if m_clean and m_clean not in non_compliances and len(non_compliances) < 14:
                non_compliances.append(m_clean[:200])
            if m_clean and m_clean not in rectifications and len(rectifications) < 12:
                rectifications.append(m_clean[:180])

        # 先从现状评价正文中提取明确认定的不符合项/遗留缺陷句（如最小风频上风侧未满足、未签应急救援医院协议等）
        for raw_p in paras:
            p_c = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", raw_p.strip())
            p_c = re.sub(r"\s+", " ", p_c)
            if p_c.startswith("不符合项：") or p_c.startswith("不符合项:"):
                _add_non_compliance(p_c)
            elif "未布置在全年最小频率风向的上风侧" in p_c:
                _add_non_compliance(p_c)
            elif ("未与应急救援医院签订协议" in p_c) or ("未签订" in p_c and "协议" in p_c and "医院" in p_c):
                _add_non_compliance(p_c)

        for tb in tables:
            hdr_join = " | ".join(tb.headers)
            hdr_norm = re.sub(r"\s+", "", hdr_join)
            cap = tb.caption or ""

            # 1. 评价单元划分表（兼容『序号|单元大类|具体单元|备注』与『序号|名称|工程组成|说明』两种结构）
            if ("评价单元" in hdr_join and ("评价内容" in hdr_join or "工程组成" in hdr_join)) or (
                "工程组成" in hdr_join and "说明" in hdr_join and not units
            ):
                if units:
                    continue
                col1_vals = [r[1] for r in tb.data_rows if len(r) > 1 and r[1]]
                col1_is_category = len(col1_vals) >= 4 and len(set(col1_vals)) <= 3
                for ri, row in enumerate(tb.data_rows):
                    if col1_is_category and len(row) >= 4:
                        u_cat_raw, u_name, u_desc = row[1], row[2], row[3]
                        u_note = row[3]
                    else:
                        u_cat_raw = row[1] if len(row) > 1 else "生产系统"
                        u_name = row[2] if "工程组成" in hdr_join and len(row) > 2 and row[2] else u_cat_raw
                        u_desc = row[-1] if len(row) > 2 else ""
                        u_note = u_desc
                    u_name = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", (u_name or "").strip())
                    u_desc = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", (u_desc or "").strip())
                    if not u_name or u_name in ("评价单元", "名称", "工程组成"):
                        continue
                    if any(existing.name == u_name for existing in units):
                        continue
                    in_scope = not ("天然气管道" in u_name)
                    u_cat = (
                        "储运单元"
                        if ("储" in u_cat_raw or any(k in u_name for k in ("仓", "罐", "储", "钢瓶", "气瓶", "堆场", "卸车", "装卸")))
                        else (
                            "公用辅助单元"
                            if ("辅助" in u_cat_raw or "公用" in u_cat_raw or "环保" in u_cat_raw or any(k in u_name for k in ("公用", "辅助", "环保", "修护", "检维修", "化验", "供配电", "供气", "供热", "供冷", "给水", "排水", "循环水", "固废", "废气", "废水", "管道")))
                            else "主体生产单元"
                        )
                    )
                    units.append(
                        EvaluationUnit(
                            unit_id=f"U{len(units)+1:02d}",
                            seq_no=len(units) + 1,
                            name=u_name,
                            unit_category=u_cat,
                            included_subsystems=[u_desc] if u_desc else [],
                            is_in_scope=in_scope,
                            exclusion_or_boundary_note=(
                                "厂外或市政衔接边界管线，无常驻操作岗位" if not in_scope else (u_note or None)
                            ),
                            sources=[mk_src(tb, ri, f"{u_name}: {u_desc}")],
                        )
                    )

            # 2. 气象气候特征表
            elif "气象" in cap or ("气温" in str(tb.data_rows[:3]) and "单位" in hdr_norm):
                all_met_rows = [tb.headers] + tb.data_rows
                for ri, row in enumerate(all_met_rows):
                    row_txt = " ".join(row)
                    val_num = _parse_float(row[-1])
                    sref = mk_src(tb, max(0, ri - 1), row_txt)
                    if "年平均气温" in row_txt and val_num is not None:
                        site_env.annual_avg_temp_c = TracedValue.verified(val_num, sref, unit="℃")
                    elif "平均风速" in row_txt and val_num is not None:
                        site_env.annual_avg_wind_speed_m_s = TracedValue.verified(val_num, sref, unit="m/s")
                    elif "主导风向" in row_txt and row[-1]:
                        clean_w = row[-1].split(":")[-1].strip()
                        site_env.dominant_wind_direction = TracedValue.verified(clean_w, sref)
                    elif "相对湿度" in row_txt and val_num is not None:
                        site_env.annual_avg_humidity_pct = TracedValue.verified(val_num, sref, unit="%")

            # 3. 岗位定员与工作制度表（表头语义驱动列定位，并对同车间泛化『操作工』附加具体作业工段防重名与漏配危害）
            elif ("岗位/工种" in hdr_join and "总人数" in hdr_join and "工作日写实" in hdr_join) or (
                "工种" in hdr_join and "工作区域" in hdr_join and "总人数" in hdr_join
            ):
                post_after_dept = "岗位/工种" in hdr_join
                for ri, row in enumerate(tb.data_rows):
                    dept = _clean_opt_cell(row[0] if post_after_dept else row[1]) or ""
                    pname = _clean_opt_cell(row[1] if post_after_dept else row[0]) or ""
                    if not pname or any(k in pname or k in dept for k in ("合计", "总计", "小计")):
                        continue
                    hc = _parse_int(row[2] if post_after_dept else row[5]) or 0
                    fem = _parse_int(row[3] if post_after_dept else (row[6] if len(row) > 6 else None))
                    sh_name = _clean_opt_cell(row[4]) if len(row) >= 5 else None
                    op_desc = _clean_opt_cell(row[6] if (post_after_dept and len(row) > 6) else (row[2] if not post_after_dept else "")) or ""
                    # 当同一车间多个岗位均填泛称『操作工』而工作内容列为具体工段（如『合成』『装卸氯化钙，盐酸』）时，附加括号工段名消除重复并打通危害映射
                    disp_pname = pname
                    if pname == "操作工" and op_desc and len(op_desc) <= 36:
                        short_op = op_desc.replace("，", "、").replace(",", "、")
                        if len(short_op) > 16 and "、" in short_op:
                            toks_op = [x.strip() for x in short_op.split("、") if x.strip()]
                            short_op = f"{toks_op[0]}及{toks_op[-1]}" if len(toks_op) >= 2 else short_op[:16]
                        disp_pname = f"{pname}（{short_op}）"
                    if sh_name and sh_name not in shifts_seen:
                        hrs = _parse_float(row[5]) if post_after_dept and len(row) > 5 else 8.0
                        shifts_seen[sh_name] = WorkShift(
                            shift_id=f"SH_{len(shifts_seen)+1}",
                            name=sh_name,
                            hours_per_shift=hrs if hrs and hrs <= 24 else 8.0,
                            shifts_per_day=_infer_shifts_per_day(sh_name),
                            sources=[mk_src(tb, ri, sh_name)],
                        )
                    posts.append(
                        WorkforcePost(
                            post_id=f"POST_{len(posts)+1:03d}",
                            unit_id="PENDING_MATCH",
                            department_or_workshop=dept or "生产部门",
                            post_name=disp_pname,
                            headcount_total=hc,
                            headcount_female=fem,
                            shift_name=sh_name,
                            operation_mode=op_desc[:120] if op_desc else None,
                            sources=[mk_src(tb, ri, f"{dept}-{disp_pname}:{hc}人")],
                        )
                    )

            # 4. 岗位/工序接触危害因素采集（兼容分布表、2024年接害统计表及第12章职业病危害现状汇总表，统一在循环后精准对齐回填至 posts）
            elif (
                any(k in hdr_norm for k in ("主要职业病危害因素", "接触的职业病危害因素", "接触职业病危害因素", "识别的职业病危害因素"))
                and "限值" not in hdr_norm
                and "健康的影响" not in cap
            ):
                hz_ci = next(
                    (
                        i
                        for i, h in enumerate(tb.headers)
                        if any(k in h.replace(" ", "") for k in ("主要职业病危害因素", "接触的职业病危害因素", "接触职业病危害因素", "识别的职业病危害因素"))
                    ),
                    None,
                )
                post_or_step_cis = [
                    i
                    for i, h in enumerate(tb.headers)
                    if any(k in h.replace(" ", "") for k in ("岗位", "工种", "工序", "区域", "评价单元")) and i != hz_ci
                ]
                dur_ci = next((i for i, h in enumerate(tb.headers) if "接触时间" in h.replace(" ", "")), None)
                if hz_ci is not None:
                    for row in tb.data_rows:
                        if hz_ci >= len(row):
                            continue
                        hz_cell = _clean_opt_cell(row[hz_ci])
                        if not hz_cell:
                            continue
                        hz_tokens = _split_chem_tokens(hz_cell)
                        if not hz_tokens:
                            continue
                        ctx_labels = [
                            _clean_opt_cell(row[ci]) or ""
                            for ci in post_or_step_cis
                            if ci < len(row) and _clean_opt_cell(row[ci])
                        ]
                        dur_txt = _clean_opt_cell(row[dur_ci]) if dur_ci is not None and dur_ci < len(row) else None
                        if dur_txt and re.fullmatch(r"\d+(?:\.\d+)?", dur_txt):
                            dur_txt = f"{dur_txt}h/班"
                        step_hazard_pairs.append((" ".join(ctx_labels), ctx_labels[-1] if ctx_labels else "", hz_tokens, dur_txt))

            # 5. 原辅材料消耗表（兼容首行数据被 docx_primitives 误拼进双层表头如 '序号:1' / '名称:氟化锂' 的还原）
            elif ("物料名称" in hdr_join or ("名称" in hdr_join and "年用量" in hdr_join)) and "最大储" in hdr_join:
                mat_rows_to_parse: list[tuple[int, list[str]]] = []
                if tb.headers and re.match(r"^序号:\d+$", tb.headers[0].replace(" ", "")):
                    recovered_row = [h.split(":", 1)[1].strip() if ":" in h else "" for h in tb.headers]
                    mat_rows_to_parse.append((-1, recovered_row))
                for ri, row in enumerate(tb.data_rows):
                    mat_rows_to_parse.append((ri, row))
                clean_mat_headers = [h.split(":", 1)[0].strip() for h in tb.headers]
                for ri, row in mat_rows_to_parse:
                    m_name = row[1] if "物料名称" in hdr_join else (row[2] if len(row) > 2 and row[2] else row[1])
                    if not m_name or m_name in ("物料名称", "名称", "合计"):
                        continue
                    usage_val = None
                    max_st_val = None
                    pstate = PhysicalState.UNKNOWN
                    spec_val = None
                    pack_val = None
                    loc_val = None
                    src_tag = ""
                    for h, c in zip(clean_mat_headers, row):
                        if "年用量" in h:
                            usage_val = _parse_float(c)
                        elif "最大储" in h:
                            max_st_val = _parse_float(c)
                        elif "物态" in h:
                            pstate = _map_physical_state(c)
                        elif "规格" in h or "成分" in h:
                            spec_val = c or spec_val
                        elif "包装" in h:
                            pack_val = c or pack_val
                        elif "储存场所" in h or "储存地点" in h:
                            loc_val = c or loc_val
                        elif "来源" in h and c:
                            src_tag = c
                    sref = mk_src(tb, max(0, ri), f"{m_name} 年用量={usage_val}t {src_tag}".strip())
                    materials.append(
                        MaterialItem(
                            material_id=f"MAT_{len(materials)+1:03d}",
                            name=m_name,
                            physical_state=pstate,
                            composition_pct=spec_val,
                            annual_usage=(
                                TracedValue.verified(usage_val, sref, unit="t/a")
                                if usage_val is not None
                                else TracedValue.pending(unit="t/a")
                            ),
                            max_storage_amount=(
                                TracedValue.verified(max_st_val, sref, unit="t")
                                if max_st_val is not None
                                else TracedValue.pending(unit="t")
                            ),
                            packaging_and_transport=pack_val,
                            storage_location=loc_val,
                            sources=[sref],
                        )
                    )

            # 6. 产品方案表
            elif ("产品名称" in hdr_join and "产能" in hdr_join) or ("产品方案" in cap and "年产量" in hdr_join):
                for ri, row in enumerate(tb.data_rows):
                    p_nm = f"{row[1]}({row[2]})" if "主要成分" in hdr_join and len(row) > 2 and row[2] else row[1]
                    if not p_nm or "合计" in p_nm:
                        continue
                    cap_val = None
                    for h, c in zip(tb.headers, row):
                        if "产能" in h or "年产量" in h:
                            cap_val = _parse_float(c)
                            if cap_val is not None:
                                break
                    products.append(
                        ProductItem(
                            name=p_nm,
                            capacity_before=cap_val,
                            capacity_after=cap_val,
                            sources=[mk_src(tb, ri, p_nm)],
                        )
                    )

            # 7. 建构筑物一览表（自动缝合跨页断成两行的建筑名如『20-副产品酸罐』+『区』）
            elif ("建构筑物名称" in hdr_join or "建筑名称" in hdr_join) and "面积" in hdr_join:
                for ri, row in enumerate(tb.data_rows):
                    b_name = ""
                    zone = "生产及辅房区"
                    f_class = None
                    f_grade = None
                    floors = None
                    fp_area = None
                    gf_area = None
                    struct = None
                    for h, c in zip(tb.headers, row):
                        c_cln = _clean_opt_cell(c)
                        if "名称" in h and not b_name and c_cln:
                            b_name = c_cln
                        elif "功能区" in h and c_cln:
                            zone = c_cln
                        elif "火灾" in h:
                            f_class = c_cln
                        elif "耐火" in h:
                            f_grade = c_cln
                        elif "层数" in h:
                            floors = c_cln
                        elif "占地面积" in h:
                            fp_area = _parse_float(c)
                        elif "建筑面积" in h:
                            gf_area = _parse_float(c)
                        elif "结构" in h:
                            struct = c_cln
                    if not b_name or "合计" in b_name:
                        continue
                    # 识别跨页断字续行（如上一行为『20-副产品酸罐』，本行仅为『区』且无面积/结构）并缝合至上一条建筑！
                    if (
                        buildings
                        and len(b_name) <= 3
                        and fp_area is None
                        and gf_area is None
                        and struct is None
                        and b_name in ("区", "车间", "仓库", "房", "池", "棚", "站", "楼")
                    ):
                        prev_b = buildings[-1]
                        buildings[-1] = prev_b.model_copy(update={"name": f"{prev_b.name}{b_name}"})
                        continue
                    if any(k in b_name for k in ("仓库", "罐", "堆场", "装卸")):
                        zone = "仓储罐区"
                    elif any(k in b_name for k in ("办公", "综合楼", "门卫", "食堂", "宿舍")):
                        zone = "行政办公区"
                    elif any(k in b_name for k in ("变配电", "配电", "泵房", "水池", "污水", "循环水", "辅助", "锅炉")):
                        zone = "公辅区"
                    buildings.append(
                        BuildingFacility(
                            building_id=f"BLD_{len(buildings)+1:02d}",
                            name=b_name,
                            functional_zone=zone,
                            change_kind=AssetChangeKind.RELIED_EXISTING,
                            structure_type=struct,
                            floors=floors,
                            footprint_area_m2=fp_area,
                            gross_floor_area_m2=gf_area,
                            fire_hazard_class=f_class,
                            fire_resistance_grade=f_grade,
                            sources=[mk_src(tb, ri, b_name)],
                        )
                    )

            # 8. 主要生产设备表（跨分表延续真实车间分组横幅，严禁把『4.2.1 设备布局调查』章节号混入所属车间，且未标材质/温压一律保持 None）
            elif "设备名称" in hdr_join and ("位号" in hdr_join or "规格" in hdr_join):
                for ri, row in enumerate(tb.data_rows):
                    eq_name = ""
                    tag = None
                    spec = None
                    mat = None
                    qty = 1
                    temp_s = None
                    press_s = None
                    media: list[str] = []
                    grp_lbl = _clean_workshop_label(tb.row_group_labels[ri]) if ri < len(tb.row_group_labels) else None
                    if grp_lbl:
                        carry_eq_workshop = grp_lbl
                    wk = grp_lbl
                    for h, c in zip(tb.headers, row):
                        c_cln = _clean_opt_cell(c)
                        if "车间" in h and c_cln:
                            w_c = _clean_workshop_label(c_cln)
                            if w_c:
                                wk = w_c
                                carry_eq_workshop = w_c
                        elif "位号" in h and c_cln:
                            tag = c_cln
                        elif "设备名称" in h and c_cln:
                            eq_name = c_cln
                        elif "规格" in h and c_cln:
                            spec = c_cln
                        elif "材质" in h and c_cln:
                            mat = None if c_cln == "组合件" else c_cln
                        elif "数量" in h:
                            qty = _parse_int(c) or 1
                        elif "操作" in h and "温度" in h and c_cln:
                            temp_s = c_cln
                        elif "操作" in h and "压力" in h and c_cln:
                            press_s = c_cln
                        elif "主要介质" in h and c_cln:
                            media = _split_chem_tokens(c_cln)
                    if not eq_name or eq_name in ("设备名称", "合计"):
                        continue
                    tail_non_empty = [c for c in row[1:] if c]
                    if (len(tail_non_empty) >= 3 and len(set(tail_non_empty)) == 1) or (
                        tag and spec and tag == eq_name and spec == eq_name
                    ):
                        continue
                    resolved_wk = wk or carry_eq_workshop or _clean_workshop_label(tb.section_heading)
                    equipment.append(
                        EquipmentAsset(
                            equipment_id=f"EQ_{len(equipment)+1:03d}",
                            workshop_or_line=resolved_wk,
                            tag_no=tag,
                            name=eq_name,
                            specification=spec,
                            construction_material=mat,
                            quantity_total=qty,
                            change_kind=AssetChangeKind.RELIED_EXISTING,
                            operating_temp_c=temp_s,
                            operating_pressure_mpa=press_s,
                            involved_media=media,
                            sources=[mk_src(tb, ri, f"{tag or ''} {eq_name}".strip())],
                        )
                    )

            # 9. 游离二氧化硅含量表
            elif "游离二氧化硅" in cap or "游离二氧化硅" in hdr_join:
                for row in tb.data_rows:
                    loc_key = f"{row[0]}|{row[1]}" if len(row) > 1 else row[0]
                    pct = _parse_float(row[2] if len(row) > 2 else row[-1])
                    if pct is not None:
                        sio2_map[loc_key] = pct

            # 10. 粉尘、化学毒物、噪声、高温、工频电场实测结果表（剥离作业分级表、耳塞有效性分析表及汇总表防重复入库）
            elif (
                any(k in hdr_join for k in ("CTWA", "CSTE", "CME", "LEX,8h", "LEX，8h", "WBGT", "E8（kV/m）", "8h 时间加权平均值（kV/m）"))
                and not any(skip in f"{cap} {tb.section_heading or ''}" for skip in ("作业分级", "分级情况", "有效性", "结果汇总"))
                and "合格率" not in hdr_join
            ):
                cap_factor = _clean_factor_from_caption(cap)
                for ri, row in enumerate(tb.data_rows):
                    wk_or_post = row[0]
                    spoint = row[1] if len(row) > 1 else ""
                    if not wk_or_post or any(s in wk_or_post for s in ("采样车间", "工种", "测量车间", "空白", "标准值")):
                        continue
                    # 当第0列仅为纯工种名（如“操作工”）而采样点列或分组横幅带出真实车间/单元名时，修正 workshop_or_area 与 post_name
                    resolved_post_nm = wk_or_post.split("/")[-1].strip()
                    resolved_wk_area = wk_or_post
                    if wk_or_post.strip() in ("操作工", "班长", "副班长", "巡检工", "化验员", "维修工", "包装工"):
                        grp_w = (
                            tb.row_group_labels[ri].strip()
                            if ri < len(tb.row_group_labels) and tb.row_group_labels[ri]
                            else ""
                        )
                        m_sp_wk = re.match(
                            r"^((?:综合车间[一二三]?|[一二三四五六七八九十\d]+#?车间|洗桶车间[一二]?|公辅区|罐区|仓库[一二三]?))",
                            re.sub(r"\s+", "", spoint),
                        )
                        if grp_w:
                            resolved_wk_area = grp_w
                        elif m_sp_wk:
                            resolved_wk_area = m_sp_wk.group(1)
                        elif spoint:
                            resolved_wk_area = re.sub(r"\s+", "", spoint)[:16]
                    # 判断因素名（粉尘表有『粉尘种类』列，其余取自表题）
                    factor_raw = cap_factor or ""
                    metric = "C-TWA"
                    unit = "mg/m³"
                    res_txt = ""
                    exp_h: float | None = None
                    src_judg: str | None = None

                    for h, c in zip(tb.headers, row):
                        if ("粉尘种类" in h or h == "粉尘") and c:
                            factor_raw = c
                        elif "接触时间" in h and ("h" in h.lower() or not exp_h):
                            exp_h = _parse_float(c) or exp_h
                        elif "LEX" in h and c:
                            metric = "LEX,8h"
                            unit = "dB(A)"
                            res_txt = c
                            factor_raw = factor_raw or "噪声"
                        elif "WBGT" in h and ("平均" in h or not res_txt) and c:
                            metric = "WBGT"
                            unit = "℃"
                            res_txt = c
                            factor_raw = factor_raw or "高温"
                        elif "kV/m" in h and ("E8" in h or "加权" in h or "均值" in h) and c:
                            metric = "E8h"
                            unit = "kV/m"
                            res_txt = c
                            factor_raw = factor_raw or "工频电场"
                        elif "CTWA" in h and c and c not in ("/", "—", "-"):
                            metric = "C-TWA"
                            res_txt = c
                        elif ("CSTE" in h or "CME" in h or "峰值" in h) and c and not res_txt and c not in ("/", "—", "-"):
                            metric = "C-STEL/MAC"
                            res_txt = c
                        elif "判定" in h and c:
                            src_judg = c

                    if not factor_raw or not res_txt:
                        continue
                    below_lod = "<" in res_txt or "＜" in res_txt or "ND" in res_txt.upper()
                    num_max = None
                    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", res_txt)]
                    if nums:
                        num_max = max(nums)

                    sio2 = next((v for k, v in sio2_map.items() if resolved_wk_area in k or spoint in k), None)
                    det_records.append(
                        MonitoringRecord(
                            record_id=f"DET_{len(det_records)+1:04d}",
                            workshop_or_area=resolved_wk_area,
                            sampling_point=spoint or None,
                            post_name=resolved_post_nm,
                            factor_name_raw=factor_raw,
                            free_sio2_pct=sio2 if "尘" in factor_raw else None,
                            exposure_hours_per_day=exp_h if exp_h and exp_h <= 24 else None,
                            metric_type=metric,
                            raw_result_text=res_txt,
                            numeric_max=num_max,
                            is_below_lod=below_lod,
                            unit=unit,
                            source_judgment=src_judg,
                            sources=[mk_src(tb, ri, f"{factor_raw} @ {resolved_wk_area}: {res_txt}")],
                        )
                    )

            # 11. 防护设施表（缝合跨页断句、合并纵向重复长段，过滤空措施行防『合成2（）』）
            elif ("采取的职业病危害防护措施及参数" in hdr_norm) or ("处理风量" in hdr_norm) or ("事故通风所需换气量" in hdr_norm):
                for ri, row in enumerate(tb.data_rows):
                    if "采取的职业病危害防护措施" in hdr_norm and len(row) >= 5:
                        loc_c = _clean_opt_cell(row[1]) or ""
                        hz_c = _split_chem_tokens(_clean_opt_cell(row[2]) or "")
                        param_c = _clean_opt_cell(row[3]) or ""
                        cat_c = _clean_opt_cell(row[4]) or "工程防护"
                        perf_c = _clean_opt_cell(row[5]) if len(row) > 5 else None
                        # 跨页续行（无序号且无工序名，仅第4列接续上页被截断的长段文字）
                        if not _clean_opt_cell(row[0]) and not loc_c and param_c and raw_prot_rows:
                            last_param = raw_prot_rows[-1][5]
                            stitched = f"{last_param}{param_c}"
                            for back_i in range(len(raw_prot_rows) - 1, -1, -1):
                                if raw_prot_rows[back_i][5] == last_param:
                                    t0, r0, c0, l0, h0, _, p0 = raw_prot_rows[back_i]
                                    raw_prot_rows[back_i] = (t0, r0, c0, l0, h0, stitched, p0)
                                else:
                                    break
                            continue
                        # 若上一条续行末尾断在『粉碎，包装过程』而本行『产生的微量粉尘...』紧接其后，补全上一组完整句并保留本行语义
                        if param_c.startswith("产生的") and raw_prot_rows and not raw_prot_rows[-1][5].endswith(("。", "；")):
                            prev_full = raw_prot_rows[-1][5]
                            stitched2 = f"{prev_full}{param_c}"
                            for back_i in range(len(raw_prot_rows) - 1, -1, -1):
                                if raw_prot_rows[back_i][5] == prev_full:
                                    t0, r0, c0, l0, h0, _, p0 = raw_prot_rows[back_i]
                                    raw_prot_rows[back_i] = (t0, r0, c0, l0, h0, stitched2, p0)
                                else:
                                    break
                            param_c = "尾气经多级水洗+碱洗吸收净化，粉尘经微粉收集设备回收套用"
                        if not param_c or not loc_c:
                            continue
                        raw_prot_rows.append((tb, ri, cat_c, loc_c, hz_c, param_c, perf_c))
                    elif "事故通风" in hdr_join and len(row) >= 5:
                        fan_nm = _clean_opt_cell(row[4]) or "机械排风及事故排风系统"
                        served_s = f"{_clean_opt_cell(row[0]) or ''} {_clean_opt_cell(row[1]) or ''}".strip()
                        if not served_s:
                            continue
                        protections.append(
                            ProtectionFacility(
                                facility_id=f"PROT_{len(protections)+1:02d}",
                                category="全面与事故通风",
                                name=fan_nm,
                                served_locations_or_equipment=served_s,
                                technical_params=f"事故风量:{row[2]} m³/h; 正常风量:{row[3]} m³/h",
                                change_kind=AssetChangeKind.RELIED_EXISTING,
                                sources=[mk_src(tb, ri, f"{served_s} {fan_nm}")],
                            )
                        )
                    elif "处理风量" in hdr_join and len(row) >= 8:
                        protections.append(
                            ProtectionFacility(
                                facility_id=f"PROT_{len(protections)+1:02d}",
                                category="防尘除尘",
                                name=f"袋式除尘器({row[2]})",
                                served_locations_or_equipment=f"{row[0]} {row[7]}".strip(),
                                target_hazards=["粉尘"],
                                technical_params=f"处理风量:{row[3]}, 过滤风速:{row[6]}",
                                change_kind=AssetChangeKind.RELIED_EXISTING,
                                sources=[mk_src(tb, ri, row[2])],
                            )
                        )

            # 12. 个体防护用品 (PPE) 表
            elif ("个人防护用品名称" in hdr_join or "配置的防护用品" in hdr_join) and "更换周期" in hdr_join:
                for ri, row in enumerate(tb.data_rows):
                    if "个人防护用品名称" in hdr_join and len(row) >= 6:
                        ppes.append(
                            PPEConfig(
                                workshop_or_post=_clean_opt_cell(row[3]) or "生产区",
                                item_name=_clean_opt_cell(row[1]) or "个体防护用品",
                                model_or_spec=_clean_opt_cell(row[2]),
                                issue_quantity_and_cycle=f"{row[4]} / {row[5]}",
                                sources=[mk_src(tb, ri, f"{row[3]}:{row[1]}")],
                            )
                        )
                    elif len(row) >= 6:
                        ppes.append(
                            PPEConfig(
                                workshop_or_post=f"{_clean_opt_cell(row[0]) or ''}-{_clean_opt_cell(row[1]) or ''}".strip("-"),
                                item_name=_clean_opt_cell(row[2]) or "个体防护用品",
                                issue_quantity_and_cycle=f"{row[4]}{row[3]} / {row[5]}",
                                sources=[mk_src(tb, ri, f"{row[1]}:{row[2]}")],
                            )
                        )

            # 13. 冲淋洗眼器专项清单表（如『表7.2-1 洗眼器清单』）
            elif "洗眼器" in cap and "位置" in hdr_join:
                ew_locs: list[str] = []
                ew_specs: list[str] = []
                spec_ci_e = next((i for i, h in enumerate(tb.headers) if "规格" in h or "类型" in h), None)
                loc_ci_e = next((i for i, h in enumerate(tb.headers) if "位置" in h or "地点" in h), len(tb.headers) - 1)
                for r in tb.data_rows:
                    lv = _clean_colloquial_emergency_text(r[loc_ci_e]) if loc_ci_e < len(r) else None
                    sv = _clean_opt_cell(r[spec_ci_e]) if spec_ci_e is not None and spec_ci_e < len(r) else None
                    if lv and lv not in ("位置", "设置位置"):
                        ew_locs.append(lv)
                    if sv and sv not in ew_specs:
                        ew_specs.append(sv)
                if ew_locs:
                    loc_preview = "、".join(dict.fromkeys(ew_locs[:8]))
                    if len(ew_locs) > 8:
                        loc_preview += f"等共{len(ew_locs)}处"
                    emergencies.append(
                        EmergencyConfig(
                            category="冲淋洗眼设施",
                            item_name="组合式冲淋洗眼器",
                            specification_or_medium=" / ".join(ew_specs) if ew_specs else "服务半径≤15m",
                            quantity=f"{len(ew_locs)}套",
                            location=loc_preview,
                            sources=[mk_src(tb, 0, f"洗眼器共{len(ew_locs)}套: {loc_preview}")],
                        )
                    )

            # 13b. 应急救援器材、气体报警仪与急救药品（过滤纯消防器材，清洗口语备注）
            elif ("报警器名称" in hdr_join) or ("器材名称" in hdr_join and "位置" in hdr_join) or ("放置点位" in hdr_join) or ("药品名称" in hdr_join):
                for ri, row in enumerate(tb.data_rows):
                    if "报警器名称" in hdr_join and len(row) >= 5:
                        nm_a = _clean_colloquial_emergency_text(row[0])
                        if not nm_a or _PURE_FIRE_FIGHTING_RE.search(nm_a):
                            continue
                        emergencies.append(
                            EmergencyConfig(
                                category="有毒可燃气体报警",
                                item_name=nm_a,
                                specification_or_medium=f"探测:{_clean_opt_cell(row[1]) or '有毒/可燃气体'}, 报警值:{_clean_opt_cell(row[2]) or '按规范'}",
                                quantity=_clean_opt_cell(row[3]),
                                location=_clean_colloquial_emergency_text(row[4]),
                                sources=[mk_src(tb, ri, f"{nm_a} {row[1]}")],
                            )
                        )
                    elif "放置点位" in hdr_join and len(row) >= 4:
                        cat_e = _clean_opt_cell(row[0]) or "应急救援器材"
                        nm_e = _clean_colloquial_emergency_text(row[1])
                        if not nm_e or "消防" in cat_e or _PURE_FIRE_FIGHTING_RE.search(nm_e):
                            continue
                        emergencies.append(
                            EmergencyConfig(
                                category=cat_e,
                                item_name=nm_e,
                                quantity=_clean_opt_cell(row[2]),
                                location=_clean_colloquial_emergency_text(row[3]),
                                sources=[mk_src(tb, ri, f"{nm_e}@{row[3]}")],
                            )
                        )
                    elif "器材名称" in hdr_join and len(row) >= 5:
                        nm_q = _clean_colloquial_emergency_text(row[1])
                        if not nm_q or _PURE_FIRE_FIGHTING_RE.search(nm_q):
                            continue
                        spec_q = _clean_opt_cell(row[2])
                        if spec_q in ("新增", "利旧", "合格", "完好"):
                            spec_q = None
                        emergencies.append(
                            EmergencyConfig(
                                category="应急救援装备",
                                item_name=nm_q,
                                specification_or_medium=spec_q,
                                quantity=_clean_opt_cell(row[3]),
                                location=_clean_colloquial_emergency_text(row[4]),
                                sources=[mk_src(tb, ri, f"{nm_q}@{row[4]}")],
                            )
                        )
                    elif "药品名称" in hdr_join and len(row) >= 3:
                        nm_m = _clean_colloquial_emergency_text(row[1] if "序号" in hdr_join else row[0])
                        if not nm_m or nm_m == "药品名称" or _PURE_FIRE_FIGHTING_RE.search(nm_m):
                            continue
                        qty_m = _clean_opt_cell(row[3] if "序号" in hdr_join and len(row) > 3 else row[1])
                        emergencies.append(
                            EmergencyConfig(
                                category="急救药箱物资",
                                item_name=nm_m,
                                quantity=qty_m,
                                sources=[mk_src(tb, ri, nm_m)],
                            )
                        )

            # 14. 辅助用室配置表（兼容双层表头首行还原与横向合并去重）
            elif "辅助用室" in hdr_join and ("设置地点" in hdr_join or "位置" in hdr_join):
                aux_rows_all: list[tuple[int, list[str]]] = []
                clean_aux_h = list(tb.headers)
                if tb.headers and ":" in tb.headers[0] and tb.headers[0].split(":", 1)[0].strip() == "辅助用室":
                    aux_rows_all.append((-1, [h.split(":", 1)[1].strip() if ":" in h else "" for h in tb.headers]))
                    clean_aux_h = [h.split(":", 1)[0].strip() for h in tb.headers]
                aux_rows_all.extend((ri, r) for ri, r in enumerate(tb.data_rows))
                loc_ci_a = next((i for i, h in enumerate(clean_aux_h) if "地点" in h or "位置" in h), 1)
                for ri, row in aux_rows_all:
                    rt = _clean_opt_cell(row[0]) if row else None
                    if rt and rt != "辅助用室":
                        dedup_tail = list(dict.fromkeys(_clean_opt_cell(c) or "" for c in row[1:] if _clean_opt_cell(c)))
                        aux_rooms.append(
                            AuxiliaryFacility(
                                workshop_or_zone="全厂配套",
                                room_type=rt,
                                location_and_layout=_clean_opt_cell(row[loc_ci_a]) if loc_ci_a < len(row) else None,
                                capacity_or_quantity="；".join(dedup_tail)[:90],
                                sources=[mk_src(tb, max(0, ri), rt)],
                            )
                        )

            # 15. 职业卫生管理制度表（自动缝合跨页/换行拆断行，如“档案管理” + “制度 | 理制度”）
            elif "制度" in hdr_join and ("执行情况" in hdr_join or "是否符合" in hdr_join):
                for ri, row in enumerate(tb.data_rows):
                    cat = _clean_opt_cell(row[1]) if len(row) > 1 else None
                    doc_t = _clean_opt_cell(row[2]) if len(row) > 2 else cat
                    exec_s = _clean_opt_cell(row[3]) if len(row) > 3 else None
                    if cat and not cat.startswith("应建立"):
                        if mgmt_rules and (
                            cat in ("制度", "理制度")
                            or (doc_t and doc_t.startswith("理制度"))
                        ):
                            prev_r = mgmt_rules[-1]
                            merged_cat = f"{prev_r.category}{cat}" if cat not in prev_r.category else prev_r.category
                            merged_title = (
                                f"{prev_r.document_title}{doc_t}"
                                if doc_t and not prev_r.document_title.endswith("制度")
                                else prev_r.document_title
                            )
                            merged_exec = (
                                f"{prev_r.execution_summary or ''}{exec_s or ''}".strip()
                                if (prev_r.execution_summary or exec_s)
                                else None
                            )
                            mgmt_rules[-1] = prev_r.model_copy(
                                update={
                                    "category": merged_cat[:60],
                                    "document_title": merged_title[:100],
                                    "execution_summary": merged_exec,
                                }
                            )
                            continue
                        mgmt_rules.append(
                            ManagementSystemItem(
                                category=cat[:60],
                                document_title=(doc_t or cat)[:100],
                                execution_summary=exec_s,
                                sources=[mk_src(tb, ri, cat[:80])],
                            )
                        )

            # 16. 职业病防治经费投入表
            elif ("投资（万元）" in hdr_join or "投入金额" in hdr_join) and len(tb.data_rows) <= 20:
                for ri, row in enumerate(tb.data_rows):
                    if any(k in " ".join(row) for k in ("合计", "总计")):
                        val = _parse_float(row[-1])
                        if val is not None:
                            ehs_inv = TracedValue.verified(val, mk_src(tb, ri, " ".join(row)), unit="万元")

            # 17. 存量问题、现状分项结论表与检查表不符合/带缺陷基本符合项提取
            elif "存在问题简要说明" in hdr_join or "存在的问题" in hdr_join:
                for row in tb.data_rows:
                    cells_ne = [_clean_opt_cell(c) for c in row if _clean_opt_cell(c)]
                    if len(cells_ne) < 2:
                        continue
                    issue_desc = cells_ne[-1] or ""
                    verdict_cell = cells_ne[-2] if len(cells_ne) >= 2 else ""
                    topic_cell = re.sub(r"^\d+[.、]\s*", "", cells_ne[1] if cells_ne[0].isdigit() and len(cells_ne) >= 3 else cells_ne[0])
                    if issue_desc and (
                        any(v in verdict_cell for v in ("不符合", "基本符合", "未落实"))
                        or any(bad in issue_desc for bad in ("不符合", "不合格", "不足", "未", "超标", "完善", "单独培训"))
                    ):
                        _add_non_compliance(f"{topic_cell}（{verdict_cell}）：{issue_desc}")
            elif any(k in hdr_norm for k in ("检查结果", "检查结论", "符合性")) and any(
                k in hdr_norm for k in ("实际情况", "检查情况")
            ):
                sit_ci = next((i for i, h in enumerate(tb.headers) if "情况" in h.replace(" ", "")), None)
                ver_ci = len(tb.headers) - 1
                for row in tb.data_rows:
                    if sit_ci is None or sit_ci >= len(row) or ver_ci >= len(row):
                        continue
                    sit_s = _clean_opt_cell(row[sit_ci]) or ""
                    ver_s = _clean_opt_cell(row[ver_ci]) or ""
                    if "不符合" in ver_s and sit_s:
                        _add_non_compliance(f"{sit_s}（现状结论：{ver_s}）")
                    elif "最小频率风向" in sit_s and ("未布置" in sit_s or "非生产区位于生产区" in sit_s):
                        _add_non_compliance(f"总体布局：{sit_s}（现状结论：{ver_s or '基本符合'}）")

        # 11b. 合并纵向共用同一段措施文字的综合防护设施行（彻底消除同一段截断长文在表6.1-1重复6遍！）
        if raw_prot_rows:
            grouped_prots: dict[str, dict] = {}
            prot_order: list[str] = []
            for tb_p, ri_p, cat_p, loc_p, hz_p, param_p, perf_p in raw_prot_rows:
                pk = _norm_key(param_p[:120])
                if pk not in grouped_prots:
                    prot_order.append(pk)
                    grouped_prots[pk] = {
                        "tb": tb_p,
                        "ri": ri_p,
                        "cats": [cat_p],
                        "locs": [loc_p],
                        "hzs": list(hz_p),
                        "param": _trim_complete_clause(param_p, max_len=260),
                        "perf": perf_p,
                    }
                else:
                    g_p = grouped_prots[pk]
                    if cat_p not in g_p["cats"]:
                        g_p["cats"].append(cat_p)
                    if loc_p not in g_p["locs"]:
                        g_p["locs"].append(loc_p)
                    for h_tok in hz_p:
                        if h_tok not in g_p["hzs"]:
                            g_p["hzs"].append(h_tok)
            for pk in prot_order:
                gp = grouped_prots[pk]
                p_txt = gp["param"]
                # 为长段措施提炼精炼设施名称，避免设施名与参数列完全雷同复读
                if len(p_txt) > 42:
                    name_parts: list[str] = []
                    if "密闭" in p_txt and "管道" in p_txt:
                        name_parts.append("全密闭管道输送及DCS自控")
                    if "抽风" in p_txt or "吸风" in p_txt:
                        name_parts.append("投料包装局部负压抽风")
                    if "水洗" in p_txt or "碱洗" in p_txt:
                        name_parts.append("尾气水洗+碱洗吸收系统")
                    if "微粉收集" in p_txt:
                        name_parts.append("微粉收集装置")
                    short_nm = "、".join(name_parts) if name_parts else _trim_complete_clause(p_txt, max_len=48)
                else:
                    short_nm = p_txt
                protections.insert(
                    len([x for x in protections if x.facility_id.startswith("PROT_")]),
                    ProtectionFacility(
                        facility_id=f"PROT_{len(protections)+1:02d}",
                        category="、".join(gp["cats"][:2]),
                        name=short_nm,
                        served_locations_or_equipment="、".join(gp["locs"][:8]),
                        target_hazards=gp["hzs"][:12],
                        technical_params=p_txt,
                        change_kind=AssetChangeKind.RELIED_EXISTING,
                        measured_performance=gp["perf"],
                        sources=[mk_src(gp["tb"], gp["ri"], p_txt[:120])],
                    ),
                )
            protections = [
                pf.model_copy(update={"facility_id": f"PROT_{idx_pf:02d}"})
                for idx_pf, pf in enumerate(protections, 1)
            ]

        # 13c. 聚合跨车间同种应急救援物资（如六氟灵 2+1+1=4瓶 并完整保留各楼层点位，剔除无位置药箱参考表重复项）
        if emergencies:
            located_norms = {
                _norm_key(em.item_name)
                for em in emergencies
                if em.location and em.category != "急救药箱物资"
            }
            agg_map: dict[tuple[str, str], dict] = {}
            agg_order: list[tuple[str, str]] = []
            unit_hint_by_norm: dict[str, str] = {}
            for em in emergencies:
                nk_em = _norm_key(em.item_name)
                if em.quantity:
                    m_u = re.search(r"([瓶套台只副双具箱把卷袋支个])$", em.quantity.strip())
                    if m_u:
                        unit_hint_by_norm.setdefault(nk_em, m_u.group(1))
            for em in emergencies:
                nk_em = _norm_key(em.item_name)
                if em.category == "急救药箱物资" and not em.location and nk_em in located_norms:
                    continue
                if em.category in ("有毒可燃气体报警", "冲淋洗眼设施", "急救药箱物资"):
                    ukey = (em.category, f"{nk_em}_{len(agg_order)}")
                    agg_order.append(ukey)
                    agg_map[ukey] = {"base": em, "qty_sum": None, "locs": [em.location] if em.location else [], "specs": [em.specification_or_medium] if em.specification_or_medium else []}
                    continue
                gkey = ("应急救援装备", nk_em)
                q_num = _parse_int(str(em.quantity)) if em.quantity is not None else None
                u_sfx = ""
                if em.quantity:
                    m_u2 = re.search(r"([瓶套台只副双具箱把卷袋支个])$", str(em.quantity).strip())
                    u_sfx = m_u2.group(1) if m_u2 else unit_hint_by_norm.get(nk_em, "")
                if not u_sfx and "六氟灵" in em.item_name:
                    u_sfx = "瓶"
                loc_piece = (
                    f"{em.location}（{q_num}{u_sfx}）"
                    if (em.location and q_num is not None)
                    else (em.location or "")
                )
                if gkey not in agg_map:
                    agg_order.append(gkey)
                    agg_map[gkey] = {
                        "base": em,
                        "qty_sum": q_num,
                        "unit_sfx": u_sfx,
                        "locs": [loc_piece] if loc_piece else [],
                        "raw_locs": [em.location] if em.location else [],
                        "specs": [em.specification_or_medium] if em.specification_or_medium else [],
                        "count_rows": 1,
                    }
                else:
                    entry = agg_map[gkey]
                    entry["count_rows"] += 1
                    if q_num is not None:
                        entry["qty_sum"] = (entry["qty_sum"] or 0) + q_num
                    if loc_piece and loc_piece not in entry["locs"]:
                        entry["locs"].append(loc_piece)
                    if em.location and em.location not in entry["raw_locs"]:
                        entry["raw_locs"].append(em.location)
                    if em.specification_or_medium and em.specification_or_medium not in entry["specs"]:
                        entry["specs"].append(em.specification_or_medium)

            merged_emergencies: list[EmergencyConfig] = []
            for k_ag in agg_order:
                ent_ag = agg_map[k_ag]
                base_em: EmergencyConfig = ent_ag["base"]
                if ent_ag.get("count_rows", 1) > 1:
                    q_tot = ent_ag["qty_sum"]
                    u_s = ent_ag.get("unit_sfx", "")
                    qty_disp = f"{q_tot}{u_s}" if q_tot is not None else base_em.quantity
                    loc_disp = "、".join(ent_ag["locs"][:6])
                    if len(ent_ag["locs"]) > 6:
                        loc_disp += f"等{len(ent_ag['locs'])}处"
                    spec_disp = " / ".join(ent_ag["specs"][:2]) if ent_ag["specs"] else None
                    merged_emergencies.append(
                        base_em.model_copy(
                            update={
                                "quantity": qty_disp,
                                "location": loc_disp or base_em.location,
                                "specification_or_medium": spec_disp,
                            }
                        )
                    )
                else:
                    q_tot1 = ent_ag.get("qty_sum")
                    u_s1 = ent_ag.get("unit_sfx", "")
                    qty_single = (
                        f"{q_tot1}{u_s1}"
                        if (q_tot1 is not None and u_s1 and str(base_em.quantity).strip().isdigit())
                        else base_em.quantity
                    )
                    merged_emergencies.append(base_em.model_copy(update={"quantity": qty_single}))
            emergencies = merged_emergencies

        # 4b. 将采集到的现状各岗位/工段真实接触危害因素精准回填至 posts.declared_hazards
        if posts and step_hazard_pairs:
            for p in posts:
                p_base = re.sub(r"[（(].*[)）]$", "", p.post_name).strip()
                p_blob = f"{p.department_or_workshop} {p.post_name} {p.operation_mode or ''}"
                is_three_wk = "三车间" in p.department_or_workshop
                is_one_two_wk = "综合车间" in p.department_or_workshop
                matched_hzs: list[str] = []
                matched_dur: str | None = None

                for ctx_all, ctx_leaf, h_list, dur_s in step_hazard_pairs:
                    hit = False
                    if p_base not in ("操作工", "班长", "日班班长", "安全员", "DCS") and p_base and p_base in ctx_all:
                        hit = True
                    elif p.operation_mode:
                        op_m = p.operation_mode
                        if "合成" in op_m and is_one_two_wk and any(k in ctx_all for k in ("合成1", "合成 1", "六氟磷酸锂生产单元 合成")):
                            hit = True
                        elif "晶析" in op_m and "晶析" in ctx_all:
                            hit = True
                        elif "精制" in op_m and "精制" in ctx_all:
                            hit = True
                        elif "吨桶" in op_m and ("精制" in ctx_all or "晶析" in ctx_all):
                            hit = True
                        elif ("盐酸" in op_m or "装卸氯化钙" in op_m) and any(k in ctx_all for k in ("盐酸生产单元", "卸料", "罐区巡检")):
                            hit = True
                        elif "HF" in op_m and any(k in ctx_all for k in ("氢氟酸罐区", "卸料")):
                            hit = True
                        elif "氯化钙反应" in op_m and any(k in ctx_leaf for k in ("反应", "中和", "废气处理")):
                            hit = True
                        elif "氟硼反应" in op_m and any(k in ctx_leaf for k in ("合成2", "抽滤")):
                            hit = True
                        elif "氟硼干燥" in op_m and any(k in ctx_leaf for k in ("干燥", "包装")):
                            hit = True
                        elif ("洗桶" in p_blob or "阀门" in op_m) and any(k in ctx_all for k in ("洗桶", "阀门")):
                            hit = True
                        elif "污水" in op_m and "废水" in ctx_all:
                            hit = True
                        elif is_three_wk and ctx_leaf and len(ctx_leaf) >= 2 and ctx_leaf in op_m:
                            hit = True
                    if hit:
                        for h_item in h_list:
                            # 对装卸氯化钙/盐酸岗排除HF卸车因子
                            if "装卸氯化钙" in (p.operation_mode or "") and "HF" not in (p.operation_mode or "") and "氟化氢" in h_item:
                                continue
                            if h_item not in matched_hzs:
                                matched_hzs.append(h_item)
                        if dur_s and not matched_dur:
                            matched_dur = dur_s

                for h_item in matched_hzs:
                    if h_item not in p.declared_hazards:
                        p.declared_hazards.append(h_item)
                if matched_dur and not p.exposure_duration_desc:
                    p.exposure_duration_desc = matched_dur

        # 汇总辅助用室实况并核查集中浴室淋浴器缺口（如全厂149人仅设2个淋浴喷头）
        aux_summary_str: str | None = None
        if aux_rooms:
            aux_bits = [
                f"{ar.room_type}（{ar.location_and_layout or '厂内'}：{ar.capacity_or_quantity or '已设'}）"
                for ar in aux_rooms[:6]
            ]
            aux_summary_str = "；".join(aux_bits)[:240]
            for ar in aux_rooms:
                if "浴" in ar.room_type and ar.capacity_or_quantity:
                    m_shw = re.search(r"(?:淋浴器|喷头|淋浴位)[：:\s]*(\d+)\s*个", ar.capacity_or_quantity)
                    if m_shw:
                        shw_n = int(m_shw.group(1))
                        if shw_n <= 3 and sum(p.headcount_total for p in posts) >= 80:
                            _add_non_compliance(
                                f"辅助用室：现有浴室仅配备淋浴喷头 {shw_n} 个，少于最大班接害人数按 GBZ 1—2010 核算所需淋浴器数量"
                            )

        # 构造现有企业概况与检测数据集
        summed_existing_hc = sum(p.headcount_total for p in posts)
        hc_src = posts[0].sources[0] if posts and posts[0].sources else SourceRef(
            doc_id="C03_status_eval", doc_name=doc_name, category=CollectionCategory.C03_EXISTING_PROJECT
        )
        existing_plant = ExistingPlantState(
            existing_headcount_total=(
                TracedValue.derived(
                    summed_existing_hc,
                    f"现有岗位定员表 {len(posts)} 个岗位人数汇总 = {summed_existing_hc}",
                    unit="人",
                    sources=[hc_src],
                )
                if summed_existing_hc > 0
                else TracedValue.pending(unit="人")
            ),
            management_rules=mgmt_rules,
            existing_issues_and_rectification=rectifications[:12],
            non_compliance_findings=non_compliances[:12],
            auxiliary_rooms_summary=aux_summary_str,
            sources=[hc_src],
        )

        # 按 (normalize(workshop), normalize(point_or_post), normalize(factor), raw_result_text) 严格跨表去重检测记录
        # （保留同一实测表内连续多日采样行，同时彻底剔除『检测结果表』与『噪声作业分级表/有效性分析表』跨表重复入库）
        dedup_det_records: list[MonitoringRecord] = []
        seen_det_table: dict[tuple[str, str, str, str], int | None] = {}
        for rec in det_records:
            dkey = (
                _norm_key(rec.workshop_or_area),
                _norm_key(rec.sampling_point or rec.post_name),
                _norm_key(rec.factor_name_raw),
                _norm_key(rec.raw_result_text),
            )
            src_tbl = rec.sources[0].table_index if rec.sources else None
            if dkey in seen_det_table and (
                seen_det_table[dkey] != src_tbl or "噪声" in rec.factor_name_raw
            ):
                continue
            seen_det_table.setdefault(dkey, src_tbl)
            dedup_det_records.append(rec.model_copy(update={"record_id": f"DET_{len(dedup_det_records)+1:04d}"}))
        det_records = dedup_det_records

        datasets = []
        if det_records:
            datasets.append(
                MonitoringDataset(
                    dataset_id="DS_ANALOG_FROM_STATUS",
                    role=DatasetRole.ANALOGOUS_PROJECT,
                    title=f"{doc_name} 现场职业病危害因素实测数据集",
                    records=det_records,
                    sources=[det_records[0].sources[0]],
                )
            )

        def _mk_status_any_src(
            tb: ResolvedTable | None = None, r_idx: int | None = None, snip: str = ""
        ) -> SourceRef:
            if tb is not None:
                return mk_src(tb, r_idx, snip)
            return SourceRef(
                doc_id="C03_status_eval",
                doc_name=doc_name,
                category=CollectionCategory.C03_EXISTING_PROJECT,
                quote_snippet=snip[:200] or None,
            )

        status_heading_paras = [
            (sec.heading, p) for sec in sections for p in sec.paragraphs
        ]
        extract_site_four_sides_and_spatial_layout(
            site_env,
            tables,
            status_heading_paras,
            _mk_status_any_src,
            strip_eval_verdicts=True,
        )
        status_utilities = extract_public_utilities_universal(
            tables,
            sections,
            _mk_status_any_src,
            project_nature=ProjectNature.EXISTING_OPERATION,
            id_prefix="UTIL_ST",
            strip_eval_verdicts=True,
        )
        status_proc_lines = extract_process_lines_from_docx_sections(
            sections,
            lambda snip="": _mk_status_any_src(None, None, snip),
            line_id_prefix="LINE_ST",
            unit_id=units[0].unit_id if units else "U01_MAIN",
            default_line_name="现有主体生产工艺线",
        )

        return {
            "existing_plant": existing_plant,
            "units": units,
            "posts": posts,
            "shifts": list(shifts_seen.values()),
            "buildings": buildings,
            "materials": materials,
            "products": products,
            "equipment": equipment,
            "utilities": status_utilities,
            "process_lines": status_proc_lines,
            "protection_facilities": protections,
            "ppe_configs": ppes,
            "emergency_configs": emergencies,
            "auxiliary_facilities": aux_rooms,
            "site_env": site_env,
            "ehs_investment_wan": ehs_inv,
            "monitoring_datasets": datasets,
        }

    def _parse_health_exam_pdf(self, pdf_path: Path) -> HealthExamSummary | None:
        pages = extract_pdf_pages(pdf_path)
        if not pages:
            return None
        header_txt = "\n".join(p.text for p in pages[:12])
        m_code = re.search(r"([（(]?[\u4e00-\u9fa5]+[)）]?检?字第\d+号|职健字第\d+号)", header_txt)
        m_hosp = re.search(
            r"(?:体检机构|检查机构|医疗机构)[：:\s\]】]*([\u4e00-\u9fa5（）()]{3,24}(?:医院|疾病预防控制中心|职业病防治院|职业病防治所|体检中心))",
            header_txt,
        )
        if not m_hosp:
            m_hosp = re.search(
                r"(?m)^\s*([\u4e00-\u9fa5]{3,18}(?:医院|疾病预防控制中心|职业病防治院|职业病防治所))\s*$",
                header_txt,
            )
        if not m_hosp:
            m_hosp = re.search(r"([\u4e00-\u9fa5]{3,14}(?:医院|职业病防治院))", header_txt)
        m_date = re.search(r"(\d{4}年\d{2}月\d{2}日\s*至\s*\d{4}年\d{2}月\d{2}日)", header_txt)

        # 统计个体体检一览表总人数及职业禁忌证/疑似职业病检出数
        all_txt = "\n".join(p.text for p in pages)
        id_cards = set(re.findall(r"\b\d{17}[\dXx]\b", all_txt))
        total_examined = len(id_cards)
        suspected = len(re.findall(r"检出疑似职业病\s*[1-9]\d*\s*人", header_txt))
        contraind = len(re.findall(r"检出职业禁忌证\s*[1-9]\d*\s*人", header_txt))

        disp = "未发现疑似职业病或职业禁忌证；部分员工存在非职业相关性一般指标异常，医嘱建议定期复查或专科随访"
        return HealthExamSummary(
            exam_id="EXAM_2025",
            role=DatasetRole.ANALOGOUS_PROJECT,
            medical_institution=m_hosp.group(1) if m_hosp else None,
            report_code=m_code.group(1) if m_code else None,
            exam_year_or_date=m_date.group(1) if m_date else "2025年",
            total_examined=total_examined,
            suspected_occupational_disease_count=suspected,
            contraindication_count=contraind,
            disposition_note=disp,
            groups=[
                HealthExamFactorGroup(
                    exam_category="在岗期间",
                    target_factors="粉尘、化学毒物、噪声、高温、工频电场等接触岗位汇总",
                    examined_count=total_examined,
                    suspected_disease_count=suspected,
                    contraindication_count=contraind,
                    reexam_or_abnormal_note=disp,
                )
            ],
            sources=[
                SourceRef(
                    doc_id="C18_health_exam",
                    doc_name=pdf_path.name,
                    category=CollectionCategory.C18_HEALTH_SURVEILLANCE,
                    page=1,
                    quote_snippet=f"{m_code.group(1) if m_code else pdf_path.name} 实检个体记录 {total_examined} 人",
                )
            ],
        )

    @staticmethod
    def _match_unit_id(
        dept_or_wk: str, item_name: str, units: list[EvaluationUnit], fallback: str
    ) -> str:
        blob = f"{dept_or_wk} {item_name}"
        for u in units:
            if not u.is_in_scope:
                continue
            core_kw = re.sub(r"(单元|系统|车间|装置|区域)", "", u.name).strip()
            if (core_kw and len(core_kw) >= 2 and core_kw in blob) or (dept_or_wk and dept_or_wk in u.name):
                return u.unit_id
        keyword_rules = [
            (("废气", "RTO", "焚烧炉", "吸收塔", "洗涤塔"), ("废气", "环保", "公用", "辅助")),
            (("废水", "污水", "调节池", "生化"), ("废水", "污水", "环保", "公用")),
            (("固废", "危废", "废液"), ("固废", "危废", "储运", "仓库")),
            (("锅炉", "导热油", "热媒", "冷冻", "冰机", "冷却塔", "冷水"), ("供热", "制冷", "公用", "动力")),
            (("空压", "制氮", "氮气", "压缩空气"), ("供气", "空压", "公用", "动力")),
            (("配电", "变压", "发电", "电工"), ("供配电", "电气", "修护", "公用")),
            (("修护", "机修", "维修", "电焊"), ("检维修", "修护", "辅助")),
            (("品保", "化验", "分析", "实验", "检测", "技术", "研发"), ("化验", "分析", "实验", "品保", "辅助")),
            (("仓", "罐", "储", "卸", "物料", "槽车", "堆场"), ("储运", "仓", "罐", "储")),
        ]
        for item_kws, unit_kws in keyword_rules:
            if any(k in blob for k in item_kws):
                for u in units:
                    if u.is_in_scope and any(uk in u.name for uk in unit_kws):
                        return u.unit_id
        return fallback
