"""M4 公文级 Word (.docx) 1:1 备案版式渲染导出器与溯源/缺口清单导出器 (ProfessionalDocxRenderer — V2.1)。

严格复刻真实职业卫生预评价备案稿 OpenXML 规范（数据源自 `report_format_spec.json`）：
1. 全局字体栈：中文统一 `仿宋_GB2312`，西文与数字统一 `Times New Roman`，全篇纯黑 `#000000`（剔除一切互联网灰蓝标题与彩色斑马纹）。
2. 公文网格：正文四号（`14.0 pt`），固定行距 `24.5 pt`（`w:line="490" w:lineRule="exact"`，标准 28 行/页公文版心），段前 `0`、段后 `0`，首行缩进 `2 字符`（`w:firstLineChars="200"` / `28.0 pt`）。
3. 标题规范：一级章标题四号（`14.0 pt`）加粗居中，二级/三级标题四号（`14.0 pt`）加粗顶格左对齐，均带 `w:keepNext` 防孤行。
4. 前置页面与分节体系（`w:sectPr`）：
   - Section 0（无页眉横线、无页码）：备案稿标准封面（含企业名 `22pt`、项目名 `18/22pt`、报告种类 `22pt`、`（备案稿）` `22pt`、报告书编号 `16pt`、机构名 `18pt`、中文大写纪年 `16pt`）+ 扉页评价项目组签字表 + 法定责任声明页（落款右对齐）。
   - Section 1（罗马数字页码 `I, II`）：Word 原生 `TOC \\o "1-3"` 动态目录域 + 预渲染点状前导符目录项。
   - Section 2+（阿拉伯数字从第 `1` 页起始）：带 `0.5pt` 下边框实线的运行页眉（报告全称 + 报告编号）与运行页脚（机构名 + `第 X 页 共 Y 页` 动态域）；遇到 `prefer_landscape=True` 的多列宽表时，自动插入 **A4 横向（Landscape `29.7cm × 21.0cm`）独立分节** 并在表后恢复纵向分节。
5. 表格与流程图：五号（`10.5 pt`）`仿宋_GB2312` 纯白底黑细线公文表（外框上下 `0.75pt`、内网 `0.5pt`），跨页自动重复表头（`w:tblHeader`），并在 `1.7 / 1.8` 节原生绘制程序框图。
"""
from __future__ import annotations

from datetime import datetime
import hashlib
from io import BytesIO
import math
import os
from pathlib import Path
import re

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image

from ehs_eval.authoring.segmented_writer import DraftedReportDocument
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.domain.engineering import ProcessLine
from ehs_eval.export.diagram_renderer import (
    _clean_location_name,
    _clean_process_line_title,
    render_eval_procedure_png,
    render_plant_zonation_map_png,
    render_process_hazard_flowchart_png,
    render_qc_procedure_png,
    render_wind_rose_png,
)
from ehs_eval.plugins.protocol import ReportEvaluationBundle, ReportTableData

OFFICIAL_EA_FONT = "仿宋_GB2312"
OFFICIAL_ASCII_FONT = "Times New Roman"

_XML_ILLEGAL_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_UNIT_NM3_RE = re.compile(r"(?<![A-Za-z])[Nn][Mm]3(?![0-9])")
_UNIT_M3_RE = re.compile(r"(?<![A-Za-z])m3(?![0-9])")
_UNIT_M2_RE = re.compile(r"(?<![A-Za-z])m2(?![0-9])")
_UNIT_MPA_RE = re.compile(r"(?<![A-Za-z])Mpa(?![A-Za-z])")
_DIRTY_LOC_RE = re.compile(
    r"([\u4e00-\u9fff]{2,6}(?:省|自治区|市))[:：]([\u4e00-\u9fff]{2,6}(?:市|区|县|州))_([^\s，。；;,]{2,60})"
)

# 法定收资枚举码 -> 正式公文中文分类名称（杜绝 Word 尾页出现 C01_ / C02_ 内部枚举前缀）
_FORMAL_CATEGORY_MAP: dict[str, str] = {
    "C01_立项批文与营业执照": "建设项目立项备案与主体证照",
    "C02_可研或初设项目概况": "可行性研究/工程设计技术文件",
    "C03_原有项目情况及历史评价": "现有工程概况与历史职业卫生评价文件",
    "C04_公用辅助工程参数": "公用辅助工程设计技术资料",
    "C05_总平面布置与建构筑物": "总平面布置与建（构）筑物设计资料",
    "C06_生产及公辅设备清单": "主要生产及公辅设备台账",
    "C07_生产工艺流程与操作说明": "生产工艺流程与操作规程技术资料",
    "C08_原辅材料清单及SDS": "原辅材料清单及化学品安全技术说明书（SDS）",
    "C09_产品方案及年产量": "产品方案及设计产能技术资料",
    "C10_劳动组织与岗位定员班制": "劳动组织、岗位定员与工作班制资料",
    "C11_辅助用室配置": "职业卫生辅助用室配置资料",
    "C12_采光照明与通风空调设计": "采光照明与通风空调设计资料",
    "C13_职业病及安全防护设施参数": "职业病防护设施设计参数资料",
    "C14_个体防护用品配备清单": "个体防护用品配备与管理资料",
    "C15_应急救援设施预案与物资": "职业卫生应急救援设施与预案资料",
    "C16_管理机构制度与防治经费": "职业卫生管理制度与专项经费概算资料",
    "C17_类比或现场检测报告": "职业病危害检测与健康监护支撑报告",
    "C18_职业健康检查报告": "职业健康检查总结报告",
    "C19_其他技术资料(环评/纪要等)": "其他工程及环保支撑技术文件",
}


def _xml_safe(text: object) -> str:
    """剔除 OpenXML 不允许的 ASCII 控制字符（如 \\x00/\\x0b/\\x0c），防止 python-docx 序列化崩溃。"""
    if text is None:
        return ""
    return _XML_ILLEGAL_CTRL_RE.sub("", str(text))


def _normalize_official_text(text: object, *, zone_full_name: str = "") -> str:
    """公文版式文本与计量单位统一清洗（m3→m³、m2→m²、Nm3→Nm³、Mpa→MPa、阴阳括号、脏地址符、断头开发区名修复）。"""
    s = _xml_safe(text)
    if not s:
        return ""
    s = s.replace("『", "“").replace("』", "”")
    s = _UNIT_NM3_RE.sub("Nm³", s)
    s = _UNIT_M3_RE.sub("m³", s)
    s = _UNIT_M2_RE.sub("m²", s)
    s = _UNIT_MPA_RE.sub("MPa", s)
    # 修复数字与温度/压力单位之间的 OCR 断行空格（如 "4 0℃" -> "40℃"）
    s = re.sub(r"(?<=\d)\s+(?=\d+\s*(?:℃|％|%|MPa|kPa|mmHg|Nm³|m³|m²|mg/m³))", "", s)
    s = re.sub(r"(?<=\d)\s+(?=℃|％|%|MPa|kPa|mmHg)", "", s)
    # 修复阴阳括号（重复两次处理可能连续出现的情形）
    for _ in range(2):
        s = re.sub(r"\(([^()（）]{1,160})）", r"（\1）", s)
        s = re.sub(r"（([^()（）]{1,160})\)", r"（\1）", s)
    # 清洗形如 "江苏省:苏州市_常熟经济技术开发区..." 的脏分隔符与重复省市前缀
    if ":" in s or "_" in s or "：" in s:
        s = _DIRTY_LOC_RE.sub(lambda m: _clean_location_name(m.group(0))[0], s)
    # 彻底兜底修复上游可能截断的“济技术开发区”（优先按当前项目真实开发区全称还原，否则补齐“经济技术开发区”）
    if "济技术开发区" in s:
        if zone_full_name and zone_full_name.endswith("经济技术开发区"):
            s = re.sub(r"(?<!经)济技术开发区", zone_full_name, s)
        else:
            s = re.sub(r"(?<!经)济技术开发区", "经济技术开发区", s)
    # 出版边界终检净化：转换残留内部代号（§、F.3.x、COSHH、RF=、EI1..4、CS1..4、⌈⌉、ΔLeff、SDS注、原设、量纲框、。；）
    s = re.sub(r"§\s*(\d+(?:\.\d+)*(?:\s*[~～—\-]\s*\d+(?:\.\d+)*)?)", r"第\1条", s).replace("§", "")
    s = re.sub(r"接触比值法\s*[（(]F\.3\.1[)）]", "接触比值法", s)
    s = re.sub(r"接触指数法\s*[（(]F\.3\.2[)）]", "接触指数法", s)
    s = re.sub(r"综合指数法\s*[（(]F\.3\.3[)）]", "综合指数法", s)
    s = re.sub(r"\bF\.3\.[123]\b", "附录F", s)
    s = s.replace("COSHH控制分级", "职业健康控制分级")
    s = re.sub(r"\bCOSHH\b", "控制分级", s)
    s = re.sub(r"\bRF\s*=\s*([0-9.]+)", r"工时折减系数\1", s)
    s = re.sub(r"\bEI1\s*=\s*", "挥发/扬尘等级", s)
    s = re.sub(r"\bEI2\s*=\s*", "密闭管控等级", s)
    s = re.sub(r"\bEI3\s*=\s*", "用量规模等级", s)
    s = re.sub(r"\bEI4\s*=\s*", "接触时长等级", s)
    s = re.sub(r"\bEI_ratio\s*=\s*", "接触比值等级", s)
    s = re.sub(r"\bE/OEL_adj\s*=\s*", "实测浓度与调折限值比值=", s)
    s = re.sub(r"\bCS([1-4])\b", r"\1级控制", s)
    s = re.sub(r"⌈([^⌉]+)⌉", r"向上取整(\1)", s)
    s = re.sub(r"ΔLeff\s*=\s*", "有效降噪值=", s).replace("ΔLeff", "有效降噪值")
    s = re.sub(r"SDS注[：:]", "理化说明：", s)
    s = re.sub(r"原设[：:]", "现状配置：", s)
    s = re.sub(r"[；;]?\s*【原件量纲异常纠偏提示[：:]([^】]*)】", r"（\1）", s)
    s = re.sub(r"[；;]?\s*【原件量纲异常[^】]*】", "", s)
    s = s.replace("。；", "。").replace("；。", "。")
    return s


def _display_char_len(text: str) -> float:
    """估算文本在公文表格中的等效中文字符宽度（中文/全角=1.0，ASCII=0.55）。"""
    total = 0.0
    for ch in text:
        if ord(ch) > 127:
            total += 1.0
        else:
            total += 0.55
    return total


def _percentile(values: list[float], pct: float = 0.80) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(math.ceil(len(s) * pct)) - 1))
    return s[idx]


_WIDE_COL_KWS: tuple[str, ...] = (
    "卫生要求",
    "检查内容",
    "检查项目",
    "核查情况",
    "检查依据",
    "健康损害",
    "靶器官",
    "主要影响",
    "法定职业病",
    "控制措施",
    "核算依据",
    "赋分依据",
    "必检项目",
    "目标疾病",
    "规格",
    "技术参数",
    "净化路线",
    "特征判定",
    "指标数据及说明",
    "主要作业",
    "接触职业病危害因素",
    "主要职业病危害因素",
    "评价边界",
    "工程及装置内容",
    "工程内容",
    "制度/规程",
    "参数及特征",
    "包装及储运",
    "参考平面",
    "照明方式",
    "核算基数",
    "配置定额",
    "定量配置",
    "现状核查",
    "本项目情况",
    "类比项目情况",
    "设备密闭",
    "超限倍数",
    "设计要求",
    "服务车间",
    "通风类别",
    "空间几何",
    "标准控制指标",
    "定量核算",
    "探测介质",
    "安装高度",
    "拟配备",
    "防护等级",
    "更换周期",
    "推荐个体防护",
    "定量防护效用",
    "图形标识",
    "告知卡",
    "建设/购置内容",
    "核定口径",
    "判据",
    "修改补充",
    "评审意见",
    "检查结论与复查",
    "工程附图名称",
    "装配状态",
    "归档技术资料名称",
    "主要承担工作",
    "关键理化特征",
    "接触环节",
)

_NARROW_COL_KWS: tuple[str, ...] = (
    "单位",
    "物态",
    "状态",
    "数量",
    "定员",
    "人数",
    "女工",
    "班制",
    "类别",
    "危害等级",
    "接触等级",
    "耐火等级",
    "周期",
    "评价",
    "判定",
    "合格率",
    "占标率",
    "分子量",
    "沸点",
    "闪点",
    "页数",
    "点位数",
    "接触时间",
    "指标类型",
    "金额",
    "比例",
    "现有产能",
    "本次变化量",
    "建成后产能",
    "占地面积",
    "建筑面积",
    "火灾危险性",
    "材质",
    "蒸气压",
    "蒸气密度",
    "1级",
    "2级",
    "3级",
    "4级",
    "Ⅰ级",
    "Ⅱ级",
    "Ⅲ级",
    "Ⅳ级",
    "疑似职业病",
    "体力劳动",
    "等级",
)

_MEDIUM_COL_KWS: tuple[str, ...] = (
    "位号",
    "CAS",
    "检测结果",
    "实测结果",
    "测量指标",
    "接触限值",
    "MAC",
    "PC-TWA",
    "PC-STEL",
    "预报值",
    "警报值",
    "风险指数",
    "控制分级",
    "评估方法",
    "车间",
    "区域",
    "岗位",
    "工种",
    "评价单元",
    "功能分区",
    "建(构)筑物",
    "建（构）筑物",
    "设备名称",
    "物质名称",
    "物料名称",
    "危害因素",
    "有害因素",
    "物理因素",
    "产品",
    "辅助用室",
    "工作场所",
    "场所",
    "设施",
    "探测",
    "结构/层数",
    "温压",
    "执行标准",
    "强制标准",
    "体检",
    "报告编号",
    "风险评价结论",
    "合规校核结论",
    "现状/拟配",
    "频次",
    "章节",
    "图件编号",
    "设置位置",
)


def _compute_smart_column_widths_cm(
    headers: list[list[str]],
    rows: list[list[str]],
    avail_width_cm: float,
) -> list[float]:
    """基于表头语义层级与数据列 P80 等效字符长度的智能不等宽列宽分配引擎（总和精确等于 avail_width_cm）。"""
    if not headers or not headers[-1]:
        return []
    col_n = len(headers[-1])
    if col_n == 1:
        return [round(avail_width_cm, 2)]

    # 合并表头语义与计算每列数据 P80 等效字符宽
    col_specs: list[tuple[str, float, float, float]] = []  # (tier, min_w, max_w, weight)
    for ci in range(col_n):
        hdr_pieces = [_normalize_official_text(h[ci]).strip() for h in headers if ci < len(h) and h[ci]]
        hdr_leaf = hdr_pieces[-1] if hdr_pieces else ""
        hdr_joined = " ".join(hdr_pieces)
        hdr_len = _display_char_len(hdr_leaf)

        cell_lens = [
            _display_char_len(_normalize_official_text(r[ci]).strip())
            for r in rows
            if ci < len(r) and str(r[ci]).strip() and str(r[ci]).strip() != "—"
        ]
        p80 = _percentile(cell_lens, 0.80) if cell_lens else max(hdr_len, 4.0)

        # 1. 极窄列：序号
        if hdr_leaf in ("序号", "编号") or (hdr_leaf.startswith("序号") and len(hdr_leaf) <= 4):
            tier = "seq"
            min_w, max_w = 0.90, 1.15
            weight = 0.05
        # 2. 宽叙述列（优先匹配，但排除 "(人)" 计数列）
        elif (
            any(wk in hdr_joined for wk in _WIDE_COL_KWS)
            or ("禁忌证" in hdr_joined and "(人)" not in hdr_joined and "（人）" not in hdr_joined)
            or p80 >= 22.0
        ):
            tier = "wide"
            min_w = 2.60 if col_n <= 8 else 2.20
            max_w = 7.80
            weight = 1.80 * (math.sqrt(max(p80, 10.0)) + 0.65 * math.log1p(max(p80, 10.0)))
        # 3. 窄指标列（若表内实际 P80 超过 14 字则弹性升为中等列防止折碎）
        elif any(nk in hdr_joined for nk in _NARROW_COL_KWS) and p80 <= 14.0 and "风险评价结论" not in hdr_joined and "合规校核结论" not in hdr_joined:
            tier = "narrow"
            min_w = 1.30
            max_w = 1.95 if p80 <= 9.0 else 2.35
            weight = 0.32 * math.sqrt(max(p80, hdr_len, 3.0))
        # 4. 中等列
        elif any(mk in hdr_joined for mk in _MEDIUM_COL_KWS):
            tier = "medium"
            min_w = 1.95 if col_n >= 9 else 2.00
            max_w = 2.80 if col_n >= 7 else 3.60
            weight = 0.90 * math.sqrt(max(p80, hdr_len, 5.0))
        # 5. 默认按数据 P80 长度自适应分档
        else:
            if p80 <= 7.0 and hdr_len <= 6.0:
                tier = "narrow"
                min_w, max_w = 1.35, 2.00
                weight = 0.38 * math.sqrt(max(p80, 4.0))
            elif p80 <= 16.0:
                tier = "medium"
                min_w, max_w = 2.00, 3.20
                weight = 0.90 * math.sqrt(max(p80, 6.0))
            else:
                tier = "wide"
                min_w, max_w = 2.60, 7.60
                weight = 1.70 * (math.sqrt(max(p80, 12.0)) + 0.55 * math.log1p(max(p80, 12.0)))

        col_specs.append((tier, min_w, max_w, max(0.05, weight)))

    # 初始下限分配；若列数极多导致下限之和超过可用宽度，则按比例压缩下限（保底 0.85cm）
    widths = [sp[1] for sp in col_specs]
    min_sum = sum(widths)
    if min_sum > avail_width_cm:
        scale = avail_width_cm / min_sum
        widths = [max(0.85, w * scale) for w in widths]
        # 再次归一防止超出
        cur_sum = sum(widths)
        if cur_sum > avail_width_cm:
            widths = [w * (avail_width_cm / cur_sum) for w in widths]
    else:
        # 注水分配剩余预算：按权重优先分给未达 max_w 的列
        remaining = avail_width_cm - min_sum
        for _ in range(12):
            if remaining <= 1e-4:
                break
            active = [i for i, sp in enumerate(col_specs) if widths[i] < sp[2] - 1e-4]
            if not active:
                break
            tot_w = sum(col_specs[i][3] for i in active)
            if tot_w <= 0:
                break
            allocated = 0.0
            for i in active:
                share = remaining * (col_specs[i][3] / tot_w)
                room = col_specs[i][2] - widths[i]
                add = min(share, room)
                widths[i] += add
                allocated += add
            if allocated <= 1e-5:
                break
            remaining -= allocated

        # 若所有列均达上限仍有盈余（如 3~4 列少列表），优先把盈余分给宽列、其次中列、再其次非序号列
        if remaining > 1e-4:
            for allowed_tiers in (("wide",), ("wide", "medium"), ("wide", "medium", "narrow")):
                targets = [i for i, sp in enumerate(col_specs) if sp[0] in allowed_tiers]
                if targets:
                    tot_w = sum(col_specs[i][3] for i in targets)
                    for i in targets:
                        widths[i] += remaining * (col_specs[i][3] / tot_w)
                    remaining = 0.0
                    break

    # 精确四舍五入至 0.01 cm，并将尾差补齐到最宽列，确保 sum(widths) == avail_width_cm
    rounded = [round(w, 2) for w in widths]
    diff = round(avail_width_cm - sum(rounded), 2)
    if abs(diff) > 0:
        widest_idx = max(range(col_n), key=lambda i: rounded[i])
        rounded[widest_idx] = round(rounded[widest_idx] + diff, 2)
    return rounded


def _cm_to_dxa(cm_val: float) -> int:
    """将厘米转换为 OpenXML twips (dxa): 1 cm = 1440 / 2.54 dxa。"""
    return max(1, int(round(cm_val * 1440.0 / 2.54)))


def _apply_fixed_table_widths(table, col_widths_cm: list[float]) -> None:
    """写入完整 OpenXML 固定列宽标记（tblW / tblLayout=fixed / tblCellMar / tblGrid / tcW）。"""
    if not col_widths_cm:
        return
    col_dxas = [_cm_to_dxa(w) for w in col_widths_cm]
    total_dxa = sum(col_dxas)

    table.autofit = False
    tbl = table._tbl
    tblPr = tbl.tblPr

    for tag in ("w:tblW", "w:tblLayout", "w:tblCellMar"):
        old = tblPr.find(qn(tag))
        if old is not None:
            tblPr.remove(old)

    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:w"), str(total_dxa))
    tblW.set(qn("w:type"), "dxa")
    tblPr.append(tblW)

    tblLayout = OxmlElement("w:tblLayout")
    tblLayout.set(qn("w:type"), "fixed")
    tblPr.append(tblLayout)

    tblCellMar = parse_xml(
        f'<w:tblCellMar {nsdecls("w")}>'
        '  <w:top w:w="40" w:type="dxa"/>'
        '  <w:left w:w="80" w:type="dxa"/>'
        '  <w:bottom w:w="40" w:type="dxa"/>'
        '  <w:right w:w="80" w:type="dxa"/>'
        "</w:tblCellMar>"
    )
    tblPr.append(tblCellMar)

    # 重建精确的 <w:tblGrid><w:gridCol w:w="..."/></w:tblGrid>
    old_grid = tbl.find(qn("w:tblGrid"))
    if old_grid is not None:
        tbl.remove(old_grid)
    new_grid = OxmlElement("w:tblGrid")
    for dxa in col_dxas:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(dxa))
        new_grid.append(gc)
    tblPr.addnext(new_grid)

    # 为每个单元格显式写入 cell.width 与 <w:tcW w:w="..." w:type="dxa"/>
    for row in table.rows:
        for ci, cell in enumerate(row.cells):
            if ci >= len(col_widths_cm):
                break
            cell.width = Cm(col_widths_cm[ci])
            tcPr = cell._tc.get_or_add_tcPr()
            old_tcW = tcPr.find(qn("w:tcW"))
            if old_tcW is not None:
                tcPr.remove(old_tcW)
            tcW = OxmlElement("w:tcW")
            tcW.set(qn("w:w"), str(col_dxas[ci]))
            tcW.set(qn("w:type"), "dxa")
            tcPr.insert(0, tcW)


def _format_formal_category(raw_cat: str) -> str:
    """将内部收资枚举值（如 C01_立项批文与营业执照）映射为正式公文中文名称。"""
    if raw_cat in _FORMAL_CATEGORY_MAP:
        return _FORMAL_CATEGORY_MAP[raw_cat]
    cleaned = re.sub(r"^C\d+_", "", str(raw_cat or "").strip())
    return _normalize_official_text(cleaned.replace("_", "、")) or "建设项目支撑技术文件"


def _sanitize_archive_doc_title(doc_id: str, file_name: str, category_value: str) -> str:
    """将原始磁盘文件名转化为公文规范中文技术资料书名号名称，严禁印出 .pdf/.docx 或内部评测原稿文件名。"""
    raw_id = str(doc_id or "").strip()
    raw_name = str(file_name or "").strip()

    # 严格拦截评测原稿/语料源文件名泄漏（如 SIM_CORPUS_SOURCE / 预评 / 备案稿）
    if (
        raw_id == "SIM_CORPUS_SOURCE"
        or "SIM_CORPUS" in raw_id.upper()
        or any(k in raw_name for k in ("预评", "备案稿", "评审稿", "送审稿", "SIM_CORPUS"))
    ):
        return "《建设项目工程技术方案与生产工艺基础资料汇编》"

    # 剥离扩展名与前导编号前缀（01_ / C01_ 等）
    stem = re.sub(r"\.(?:pdf|docx?|xlsx?|pptx?|csv|txt|zip|rar|png|jpe?g)$", "", raw_name, flags=re.IGNORECASE).strip()
    stem = re.sub(r"^(?:C\d+[_-]?|\d{1,2}[_-]+)", "", stem).strip()

    # 提取年份或批文号以便规范化书名
    year_m = re.search(r"(20\d{2})", stem)
    year_tag = f"（{year_m.group(1)}年度）" if year_m else ""

    if "备案证" in stem:
        code_m = re.search(r"([A-Za-z\u4e00-\u9fff]+备\s*\d{4}[-—]?\d+号?)", stem)
        if code_m:
            return f"《江苏省投资项目备案证（{code_m.group(1)}）》"
        return "《建设单位投资项目备案证》"
    if "营业执照" in stem:
        if "副本" in stem:
            return "《建设单位营业执照（副本）》"
        if "正本" in stem:
            return "《建设单位营业执照（正本）》"
        return "《建设单位营业执照》"
    if "可研" in stem or "可行性研究" in stem or "项目申请报告" in stem:
        return "《建设项目可行性研究报告（项目申请报告）》"
    if "现状评价" in stem:
        return "《原有项目职业病危害现状评价报告书》"
    if "类比检测" in stem or "危害因素检测" in stem or "职业卫生检测" in stem:
        return f"《类比工作场所职业病危害因素定期检测报告{year_tag}》"
    if "类比体检" in stem or "健康检查" in stem or "职业健康" in stem:
        return f"《类比企业职业健康检查总结报告书{year_tag}》"
    if "环评" in stem or "环境影响" in stem:
        return "《建设项目环境影响评价技术文件》"
    if "平面" in stem or "总图" in stem:
        return "《厂区总平面布置及车间设备布置图》"
    if "SDS" in stem.upper() or "MSDS" in stem.upper():
        return "《原辅材料化学品安全技术说明书（SDS）汇编》"

    # 通用兜底清洗：去下划线与冗余空格并包书名号
    cleaned = _normalize_official_text(re.sub(r"[_]+", "—", stem)).strip("—- ")
    if not cleaned:
        cleaned = _format_formal_category(category_value)
    if not (cleaned.startswith("《") and cleaned.endswith("》")):
        cleaned = f"《{cleaned}》"
    return cleaned


def _md_cell_safe(text: object) -> str:
    return _xml_safe(text).replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")

_CN_DIGITS = {
    "0": "〇",
    "1": "一",
    "2": "二",
    "3": "三",
    "4": "四",
    "5": "五",
    "6": "六",
    "7": "七",
    "8": "八",
    "9": "九",
}
_CN_MONTHS = {
    1: "一月",
    2: "二月",
    3: "三月",
    4: "四月",
    5: "五月",
    6: "六月",
    7: "七月",
    8: "八月",
    9: "九月",
    10: "十月",
    11: "十一月",
    12: "十二月",
}


def _format_chinese_year_month(dt: datetime) -> str:
    yr = "".join(_CN_DIGITS[ch] for ch in f"{dt.year:04d}")
    mo = _CN_MONTHS.get(dt.month, f"{dt.month}月")
    return f"{yr}年{mo}"


def _set_official_font(
    run,
    size_pt: float,
    *,
    bold: bool = False,
    ea_font: str = OFFICIAL_EA_FONT,
) -> None:
    run.font.name = OFFICIAL_ASCII_FONT
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.font.color.rgb = RGBColor(0, 0, 0)
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), OFFICIAL_ASCII_FONT)
    rfonts.set(qn("w:hAnsi"), OFFICIAL_ASCII_FONT)
    rfonts.set(qn("w:cs"), OFFICIAL_ASCII_FONT)
    rfonts.set(qn("w:eastAsia"), ea_font)


def _set_exact_line_spacing(
    para,
    *,
    line_twips: int = 490,
    before_twips: int = 0,
    after_twips: int = 0,
    first_line_chars: int = 0,
) -> None:
    """设置精确公文行距（490 twips = 24.5 pt）与字符单位首行缩进（200 = 2字符）。"""
    pPr = para._p.get_or_add_pPr()
    spacing = pPr.find(qn("w:spacing"))
    if spacing is None:
        spacing = OxmlElement("w:spacing")
        pPr.append(spacing)
    spacing.set(qn("w:before"), str(before_twips))
    spacing.set(qn("w:after"), str(after_twips))
    spacing.set(qn("w:line"), str(line_twips))
    spacing.set(qn("w:lineRule"), "exact")

    ind = pPr.find(qn("w:ind"))
    if ind is None:
        ind = OxmlElement("w:ind")
        pPr.append(ind)
    if first_line_chars > 0:
        ind.set(qn("w:firstLineChars"), str(first_line_chars))
        ind.set(qn("w:firstLine"), str(int(first_line_chars * 2.8)))  # 200 -> 560 twips (28 pt)
    else:
        for attr in ("w:firstLineChars", "w:firstLine", "w:left", "w:leftChars"):
            if qn(attr) in ind.attrib:
                del ind.attrib[qn(attr)]


def _enable_update_fields_on_open(doc: Document) -> None:
    settings = doc.settings.element
    if settings.find(qn("w:updateFields")) is None:
        uf = OxmlElement("w:updateFields")
        uf.set(qn("w:val"), "true")
        settings.append(uf)


def _normalize_builtin_styles(doc: Document) -> None:
    """净化 python-docx 默认模板中的深蓝 Heading 样式，确保全篇与目录纯黑仿宋。"""
    for style_name in ("Normal", "Heading 1", "Heading 2", "Heading 3", "Heading 4"):
        if style_name not in doc.styles:
            continue
        st = doc.styles[style_name]
        st.font.name = OFFICIAL_ASCII_FONT
        st.font.size = Pt(14.0)
        st.font.color.rgb = RGBColor(0, 0, 0)
        st.font.bold = style_name != "Normal"
        rpr = st.element.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            rfonts = OxmlElement("w:rFonts")
            rpr.insert(0, rfonts)
        rfonts.set(qn("w:ascii"), OFFICIAL_ASCII_FONT)
        rfonts.set(qn("w:hAnsi"), OFFICIAL_ASCII_FONT)
        rfonts.set(qn("w:eastAsia"), OFFICIAL_EA_FONT)


def _append_xml_field(para, field_instr: str, placeholder_text: str = "1", size_pt: float = 10.5) -> None:
    """向段落追加原生 Word 动态域（如 PAGE / NUMPAGES）。"""
    r_begin = para.add_run()
    _set_official_font(r_begin, size_pt)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    r_begin._r.append(fld_begin)

    r_instr = para.add_run()
    _set_official_font(r_instr, size_pt)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {field_instr} "
    r_instr._r.append(instr)

    r_sep = para.add_run()
    _set_official_font(r_sep, size_pt)
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    r_sep._r.append(fld_sep)

    r_val = para.add_run(placeholder_text)
    _set_official_font(r_val, size_pt)

    r_end = para.add_run()
    _set_official_font(r_end, size_pt)
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    r_end._r.append(fld_end)


def _set_section_page_num_format(section, fmt: str = "decimal", start: int | None = None) -> None:
    sectPr = section._sectPr
    pgNum = sectPr.find(qn("w:pgNumType"))
    if pgNum is None:
        pgNum = OxmlElement("w:pgNumType")
        sectPr.append(pgNum)
    pgNum.set(qn("w:fmt"), fmt)
    if start is not None:
        pgNum.set(qn("w:start"), str(start))
    elif qn("w:start") in pgNum.attrib:
        del pgNum.attrib[qn("w:start")]


def _configure_portrait_geometry(section) -> None:
    section.orientation = WD_ORIENT.PORTRAIT
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.54)
    section.bottom_margin = Cm(2.54)
    section.left_margin = Cm(2.80)
    section.right_margin = Cm(2.50)
    section.header_distance = Cm(1.50)
    section.footer_distance = Cm(1.50)


def _configure_landscape_geometry(section) -> None:
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width = Cm(29.7)
    section.page_height = Cm(21.0)
    section.top_margin = Cm(2.80)
    section.bottom_margin = Cm(2.50)
    section.left_margin = Cm(2.50)
    section.right_margin = Cm(2.50)
    section.header_distance = Cm(1.50)
    section.footer_distance = Cm(1.50)


def _configure_blank_header_footer(section) -> None:
    section.header.is_linked_to_previous = False
    section.footer.is_linked_to_previous = False
    hp = section.header.paragraphs[0]
    hp.text = ""
    pPr = hp._p.get_or_add_pPr()
    pPr.append(parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="nil"/></w:pBdr>'))
    fp = section.footer.paragraphs[0]
    fp.text = ""


def _configure_running_header_footer(
    section,
    *,
    header_title: str,
    report_code: str,
    agency_name: str,
    content_width_cm: float,
    is_draft: bool = False,
) -> None:
    section.header.is_linked_to_previous = False
    section.footer.is_linked_to_previous = False

    # 页眉：左侧报告全称（草稿模式追加 [内部审阅草稿]）+ 右对齐制表符报告书编号 + 0.5pt 纯黑下边框线
    hp = section.header.paragraphs[0]
    hp.text = ""
    hp.alignment = WD_ALIGN_PARAGRAPH.LEFT
    hp.paragraph_format.tab_stops.add_tab_stop(Cm(content_width_cm), WD_TAB_ALIGNMENT.RIGHT)
    pPr = hp._p.get_or_add_pPr()
    pPr.append(
        parse_xml(
            f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="4" w:space="2" w:color="000000"/></w:pBdr>'
        )
    )
    safe_title = _normalize_official_text(header_title)
    draft_tag = " [内部审阅草稿]" if is_draft else ""
    max_title_len = 36 if is_draft else 46
    short_hdr = (
        f"{safe_title}{draft_tag}"
        if len(safe_title) <= max_title_len
        else f"{safe_title[:max_title_len - 2]}…{draft_tag}"
    )
    r_hl = hp.add_run(f"{short_hdr}\t{_normalize_official_text(report_code)}")
    _set_official_font(r_hl, 9.5)

    # 页脚：左侧评价机构名称 + 右侧“第 PAGE 页”（与全部真实备案原稿严格对齐，消除 NUMPAGES 含封面目录偏差）
    fp = section.footer.paragraphs[0]
    fp.text = ""
    fp.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fp.paragraph_format.tab_stops.add_tab_stop(Cm(content_width_cm), WD_TAB_ALIGNMENT.RIGHT)
    r_fl = fp.add_run(f"{_normalize_official_text(agency_name)}\t第 ")
    _set_official_font(r_fl, 9.5)
    _append_xml_field(fp, "PAGE", "1", size_pt=9.5)
    r_fr = fp.add_run(" 页")
    _set_official_font(r_fr, 9.5)


def _apply_official_black_table_borders(table, *, outer_sz: int = 6, inner_sz: int = 4) -> None:
    """设置纯白底、外框 0.75pt (sz=6) / 内格线 0.5pt (sz=4) 的纯黑公文表格边框。"""
    tblPr = table._tbl.tblPr
    existing = tblPr.find(qn("w:tblBorders"))
    if existing is not None:
        tblPr.remove(existing)
    borders_xml = (
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="{outer_sz}" w:space="0" w:color="000000"/>'
        f'  <w:left w:val="single" w:sz="{inner_sz}" w:space="0" w:color="000000"/>'
        f'  <w:bottom w:val="single" w:sz="{outer_sz}" w:space="0" w:color="000000"/>'
        f'  <w:right w:val="single" w:sz="{inner_sz}" w:space="0" w:color="000000"/>'
        f'  <w:insideH w:val="single" w:sz="{inner_sz}" w:space="0" w:color="000000"/>'
        f'  <w:insideV w:val="single" w:sz="{inner_sz}" w:space="0" w:color="000000"/>'
        f"</w:tblBorders>"
    )
    tblPr.append(parse_xml(borders_xml))


def _set_row_min_height_and_flags(row, *, min_pt: float = 18.0, is_header: bool = False, cant_split: bool = True) -> None:
    trPr = row._tr.get_or_add_trPr()
    if is_header and trPr.find(qn("w:tblHeader")) is None:
        trPr.append(OxmlElement("w:tblHeader"))
    if cant_split and trPr.find(qn("w:cantSplit")) is None:
        trPr.append(OxmlElement("w:cantSplit"))
    trH = trPr.find(qn("w:trHeight"))
    if trH is None:
        trH = OxmlElement("w:trHeight")
        trPr.append(trH)
    trH.set(qn("w:val"), str(int(min_pt * 20)))
    trH.set(qn("w:hRule"), "atLeast")


class ProfessionalDocxRenderer:
    """正式备案级职业病危害预评价报告 Word 渲染器与配套审计交付件生成器。"""

    def render_all(
        self,
        draft: DraftedReportDocument,
        graph: CanonicalProjectGraph,
        bundle: ReportEvaluationBundle,
        output_dir: Path,
        *,
        agency_name: str | None = None,
        report_code: str | None = None,
        is_draft: bool = False,
        agency_profile: dict[str, str] | None = None,
        expert_review_items: list[dict[str, str]] | None = None,
    ) -> dict[str, Path]:
        output_dir.mkdir(parents=True, exist_ok=True)
        docx_path = output_dir / f"{graph.project_id}_职业病危害预评价报告书.docx"
        gap_path = output_dir / f"{graph.project_id}_企业补充资料清单.md"
        audit_path = output_dir / f"{graph.project_id}_全链路数据溯源审计档案.md"

        now = datetime.now()
        stable_seq = int(hashlib.sha256(graph.project_id.encode("utf-8")).hexdigest()[:8], 16) % 9000 + 1000
        prof = agency_profile or {}
        env_agency = (os.getenv("EHS_AGENCY_NAME") or "").strip()
        eff_agency = (prof.get("agency_name") or "").strip() or (agency_name or "").strip() or env_agency or "职业卫生技术服务评价机构"
        eff_code = (prof.get("report_code") or "").strip() or report_code or f"Y{now.year}-{stable_seq}"

        self._render_docx(
            draft,
            graph,
            docx_path,
            agency_name=eff_agency,
            report_code=eff_code,
            now=now,
            is_draft=is_draft,
            bundle=bundle,
            agency_profile=agency_profile,
            expert_review_items=expert_review_items,
        )
        gap_path.write_text(self._render_gap_markdown(graph), encoding="utf-8")
        audit_path.write_text(self._render_provenance_markdown(draft, graph, bundle), encoding="utf-8")

        return {
            "report_docx": docx_path,
            "gap_checklist_md": gap_path,
            "provenance_audit_md": audit_path,
        }

    def _render_docx(
        self,
        draft: DraftedReportDocument,
        graph: CanonicalProjectGraph,
        docx_path: Path,
        *,
        agency_name: str,
        report_code: str,
        now: datetime,
        is_draft: bool = False,
        bundle: ReportEvaluationBundle | None = None,
        agency_profile: dict[str, str] | None = None,
        expert_review_items: list[dict[str, str]] | None = None,
    ) -> None:
        doc = Document()
        _enable_update_fields_on_open(doc)
        _normalize_builtin_styles(doc)

        prof = agency_profile or {}
        eff_agency = (prof.get("agency_name") or "").strip() or agency_name
        eff_code = (prof.get("report_code") or "").strip() or report_code
        qual_code = (prof.get("agency_qualification_code") or "").strip()
        default_signer = "（见签字原件）" if not agency_profile else ""
        project_leader = _normalize_official_text((prof.get("project_leader") or "").strip() or default_signer)
        report_authors = _normalize_official_text((prof.get("report_authors") or "").strip() or default_signer)
        reviewer_tier1 = _normalize_official_text((prof.get("reviewer_tier1") or "").strip() or default_signer)
        reviewer_tier2 = _normalize_official_text((prof.get("reviewer_tier2") or "").strip() or default_signer)
        approver_tier3 = _normalize_official_text((prof.get("approver_tier3") or "").strip() or default_signer)

        safe_company = _normalize_official_text(draft.company_name)
        safe_title = _normalize_official_text(draft.project_title)
        safe_agency = _normalize_official_text(eff_agency)
        safe_code = _normalize_official_text(eff_code)

        # 动态提取项目真实开发区全称（用于修复上游偶发截断的“济技术开发区”，100%零企业硬编码）
        raw_loc_val = (
            str(graph.enterprise.plant_location.value)
            if graph.enterprise.plant_location.is_present and graph.enterprise.plant_location.value
            else ""
        )
        clean_loc_full, _ = _clean_location_name(raw_loc_val)
        zone_m = re.search(r"([\u4e00-\u9fff]{2,4}经济技术开发区)", clean_loc_full)
        zone_full_name = zone_m.group(1) if zone_m else ""

        has_expert_review = bool(
            expert_review_items
            and any(any(str(v).strip() for v in item.values()) for item in expert_review_items)
        )

        # 提取用于工程附图的 CCP 标题与重点危害因素列表（全量采集以便工艺图按产线精准匹配）
        ccp_titles: list[str] = []
        fallback_hazards: list[str] = []
        if bundle is not None:
            for tb in bundle.tables:
                if tb.table_id == "T_CCP":
                    for row in tb.rows:
                        if len(row) >= 4 and row[1] and row[1] != "—":
                            ccp_titles.append(f"{row[1]}（{row[3]}）" if row[3] and row[3] != "—" else row[1])
                elif tb.table_id in ("T_HEALTH_CHEM", "T_HEALTH_PHYS"):
                    for row in tb.rows:
                        if len(row) >= 2 and row[1] and row[1] != "—":
                            clean_h = _normalize_official_text(row[1].replace("［高毒］", ""), zone_full_name=zone_full_name).strip()
                            if clean_h and clean_h not in fallback_hazards:
                                fallback_hazards.append(clean_h)
        for ch in graph.confirmed_focus_hazards:
            if ch and ch not in fallback_hazards:
                fallback_hazards.append(ch)
        if not fallback_hazards:
            for post in graph.workforce_posts:
                for dh in post.declared_hazards:
                    if dh and dh not in fallback_hazards:
                        fallback_hazards.append(dh)

        # ==================== Section 0: 封面 + 扉页签字表 + 声明页 ====================
        sec0 = doc.sections[0]
        _configure_portrait_geometry(sec0)
        _configure_blank_header_footer(sec0)

        # 1. 送审稿 / 备案稿 / 草稿标准封面（未附专家评审修改条目时诚实标识为“（送审稿）”）
        for _ in range(2):
            p_sp = doc.add_paragraph()
            _set_exact_line_spacing(p_sp, line_twips=490)

        p_comp = doc.add_paragraph()
        p_comp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_comp, line_twips=640, after_twips=80)
        _set_official_font(p_comp.add_run(safe_company), 22.0, bold=True)

        proj_font_pt = 18.0 if len(safe_title) > 20 else 22.0
        p_proj = doc.add_paragraph()
        p_proj.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_proj, line_twips=580, after_twips=120)
        _set_official_font(p_proj.add_run(safe_title), proj_font_pt, bold=True)

        p_kind = doc.add_paragraph()
        p_kind.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_kind, line_twips=640, before_twips=80, after_twips=80)
        _set_official_font(p_kind.add_run("职业病危害预评价报告书"), 22.0, bold=True)

        p_stage = doc.add_paragraph()
        p_stage.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_stage, line_twips=600, after_twips=240)
        if is_draft:
            stage_text = "（内部审阅草稿 · 严禁对外报备）"
        elif has_expert_review:
            stage_text = "（备案稿）"
        else:
            stage_text = "（送审稿）"
        _set_official_font(p_stage.add_run(stage_text), 18.0 if is_draft else 22.0, bold=True)

        p_rcode = doc.add_paragraph()
        p_rcode.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_rcode, line_twips=520)
        _set_official_font(p_rcode.add_run(f"报告书编号：{safe_code}"), 16.0, bold=True)

        for _ in range(5):
            p_sp = doc.add_paragraph()
            _set_exact_line_spacing(p_sp, line_twips=490)

        p_ag = doc.add_paragraph()
        p_ag.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_ag, line_twips=540, after_twips=80)
        _set_official_font(p_ag.add_run(safe_agency), 18.0, bold=True)

        cn_date = _format_chinese_year_month(now)
        p_dt = doc.add_paragraph()
        p_dt.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_dt, line_twips=520)
        _set_official_font(p_dt.add_run(cn_date), 16.0, bold=True)

        doc.add_page_break()

        # 2. 扉页（评价项目组人员签字核查页）
        p_fy_title = doc.add_paragraph()
        p_fy_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_fy_title, line_twips=540, after_twips=200)
        _set_official_font(p_fy_title.add_run(f"{safe_company}{safe_title}\n职业病危害预评价报告书"), 16.0, bold=True)

        meta_items: list[tuple[str, str]] = [
            ("委托（建设）单位", safe_company),
            ("建设项目名称", safe_title),
            ("建设性质", _xml_safe(graph.project_nature.value)),
            ("评价技术服务机构", safe_agency),
        ]
        if qual_code:
            meta_items.append(("机构资质证书编号", _xml_safe(qual_code)))
        meta_items.append(("报告书编号", safe_code))

        for meta_k, meta_v in meta_items:
            pm = doc.add_paragraph()
            _set_exact_line_spacing(pm, line_twips=490)
            r_k = pm.add_run(f"{meta_k}：")
            _set_official_font(r_k, 14.0, bold=True)
            r_v = pm.add_run(meta_v)
            _set_official_font(r_v, 14.0, bold=False)

        p_sig_cap = doc.add_paragraph()
        p_sig_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_sig_cap.paragraph_format.keep_with_next = True
        _set_exact_line_spacing(p_sig_cap, line_twips=490, before_twips=200)
        _set_official_font(p_sig_cap.add_run("评价项目组及技术审核人员签字表"), 14.0, bold=True)

        sig_tbl = doc.add_table(rows=6, cols=6)
        sig_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _apply_official_black_table_borders(sig_tbl, outer_sz=6, inner_sz=4)
        sig_widths_cm = [2.5, 2.0, 2.6, 2.7, 3.9, 2.0]
        sig_headers = ["职责", "姓名", "所学专业", "职称/资格证号", "主要承担工作内容", "本人签字"]
        sig_rows = [
            ["项目负责人", project_leader, "预防医学/化工安全", "高级工程师/评价师", "方案制定、现场调查、报告统稿及结论把关", ""],
            ["报告编写人", report_authors, "化学工程/职业卫生工程", "工程师/评价师", "工程分析、产害识别、类比核算及防护/监护评价", ""],
            ["一级校核人", reviewer_tier1, "职业卫生工程", "工程师/评价师", "正文与附表数值一致性及引用标准现行有效性校核", ""],
            ["二级审核人", reviewer_tier2, "公共卫生/安全工程", "高级工程师", "工艺源项闭环完整性、防护深度与定量模型审核", ""],
            ["三级审定人（授权签字人）", approver_tier3, "职业卫生评价", "研究员级高工", "国家法规红线终审及评价报告书质量控制审定签发", ""],
        ]
        for ci, h_txt in enumerate(sig_headers):
            cell = sig_tbl.rows[0].cells[ci]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            cp = cell.paragraphs[0]
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _set_official_font(cp.add_run(h_txt), 10.5, bold=True)
        _set_row_min_height_and_flags(sig_tbl.rows[0], min_pt=22.0, is_header=True)

        for ri, s_row in enumerate(sig_rows, 1):
            _set_row_min_height_and_flags(sig_tbl.rows[ri], min_pt=28.0)
            for ci, val in enumerate(s_row):
                cell = sig_tbl.rows[ri].cells[ci]
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                cp = cell.paragraphs[0]
                cp.alignment = WD_ALIGN_PARAGRAPH.CENTER if ci != 4 else WD_ALIGN_PARAGRAPH.LEFT
                _set_official_font(cp.add_run(_normalize_official_text(val)), 10.5)
        _apply_fixed_table_widths(sig_tbl, sig_widths_cm)

        doc.add_page_break()

        # 3. 声明页（对标原报告右对齐机构与法人落款）
        p_decl_hdr = doc.add_paragraph()
        p_decl_hdr.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_decl_hdr, line_twips=540, before_twips=120, after_twips=240)
        _set_official_font(p_decl_hdr.add_run("声  明"), 16.0, bold=True)

        decl_body_list = [
            f"{safe_agency}严格遵守《中华人民共和国职业病防治法》、《建设项目职业病防护设施“三同时”监督管理办法》及《建设项目职业病危害预评价技术标准》（GBZ/T 196—2025）等国家有关法律、法规、规章和技术标准，在“{safe_company}{safe_title}”职业病危害预评价工作全过程中坚持科学、客观、真实、公正的原则，并对所出具的《{safe_company}{safe_title}职业病危害预评价报告书》承担相应法律责任。",
            "本报告书所依据的基础工程技术资料由建设单位提供，其真实性、完整性由委托单位负责；未经本评价机构书面同意，任何单位和个人不得擅自删改、伪造或将本报告用于与本次建设项目职业卫生“三同时”无关的其他商业用途。",
        ]
        for d_txt in decl_body_list:
            pd = doc.add_paragraph()
            pd.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            _set_exact_line_spacing(pd, line_twips=490, first_line_chars=200)
            _set_official_font(pd.add_run(_normalize_official_text(d_txt)), 14.0)

        for _ in range(4):
            p_sp = doc.add_paragraph()
            _set_exact_line_spacing(p_sp, line_twips=490)

        for sign_line in (
            f"评价机构名称：{safe_agency}（盖章）",
            "评价机构负责人（法定代表人）签字：              ",
            f"日    期：{cn_date}",
        ):
            ps = doc.add_paragraph()
            ps.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            _set_exact_line_spacing(ps, line_twips=490)
            _set_official_font(ps.add_run(_normalize_official_text(sign_line)), 14.0)

        # ==================== Section 1: 目录节（独立罗马数字页码 I, II） ====================
        sec_toc = doc.add_section(WD_SECTION.NEW_PAGE)
        _configure_portrait_geometry(sec_toc)
        _set_section_page_num_format(sec_toc, fmt="upperRoman", start=1)
        sec_toc.header.is_linked_to_previous = False
        sec_toc.footer.is_linked_to_previous = False
        hp_toc = sec_toc.header.paragraphs[0]
        hp_toc.text = ""
        hp_toc._p.get_or_add_pPr().append(parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="nil"/></w:pBdr>'))
        fp_toc = sec_toc.footer.paragraphs[0]
        fp_toc.text = ""
        fp_toc.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _append_xml_field(fp_toc, "PAGE", "I", size_pt=10.5)

        p_toc_title = doc.add_paragraph()
        p_toc_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_toc_title, line_twips=490, after_twips=160)
        _set_official_font(p_toc_title.add_run("目  录"), 14.0, bold=True)

        self._append_native_and_cached_toc(doc, draft, graph)

        # ==================== Section 2+: 正文分节渲染（支持宽表自动切换 A4 横向分节） ====================
        full_report_name = f"{safe_company}{safe_title}职业病危害预评价报告书"
        sec_body = doc.add_section(WD_SECTION.NEW_PAGE)
        _configure_portrait_geometry(sec_body)
        _set_section_page_num_format(sec_body, fmt="decimal", start=1)
        _configure_running_header_footer(
            sec_body,
            header_title=full_report_name,
            report_code=safe_code,
            agency_name=safe_agency,
            content_width_cm=15.7,
            is_draft=is_draft,
        )
        is_current_landscape = False
        just_switched_section = True

        def ensure_orientation(want_landscape: bool) -> bool:
            nonlocal is_current_landscape, just_switched_section
            if want_landscape == is_current_landscape:
                return False
            new_sec = doc.add_section(WD_SECTION.NEW_PAGE)
            _set_section_page_num_format(new_sec, fmt="decimal", start=None)
            if want_landscape:
                _configure_landscape_geometry(new_sec)
                _configure_running_header_footer(
                    new_sec,
                    header_title=full_report_name,
                    report_code=safe_code,
                    agency_name=safe_agency,
                    content_width_cm=24.7,
                    is_draft=is_draft,
                )
            else:
                _configure_portrait_geometry(new_sec)
                _configure_running_header_footer(
                    new_sec,
                    header_title=full_report_name,
                    report_code=safe_code,
                    agency_name=safe_agency,
                    content_width_cm=15.7,
                    is_draft=is_draft,
                )
            is_current_landscape = want_landscape
            just_switched_section = True
            return True

        first_ch1_rendered = False
        rendered_figures: list[tuple[str, str, str, str]] = []
        for sec in draft.sections:
            ensure_orientation(False)

            # 一级章标题：新章独立分页（紧接 WD_SECTION.NEW_PAGE 切换后不再叠加冗余 page_break 防止空白页）
            if sec.level == 1:
                if first_ch1_rendered and not just_switched_section:
                    doc.add_page_break()
                first_ch1_rendered = True
            just_switched_section = False

            h_para = doc.add_heading(level=min(sec.level, 4))
            h_para.paragraph_format.keep_with_next = True
            h_para.alignment = WD_ALIGN_PARAGRAPH.CENTER if sec.level == 1 else WD_ALIGN_PARAGRAPH.LEFT
            _set_exact_line_spacing(h_para, line_twips=490, before_twips=0, after_twips=0, first_line_chars=0)
            _set_official_font(
                h_para.add_run(_normalize_official_text(f"{sec.section_code} {sec.title}")),
                14.0,
                bold=True,
            )

            # 正文段落：四号（14pt）仿宋_GB2312，固定行距 24.5pt (490 twips)，首行缩进 2 字符 (200)
            for para_txt in sec.paragraphs:
                bp = doc.add_paragraph()
                bp.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                _set_exact_line_spacing(bp, line_twips=490, before_twips=0, after_twips=0, first_line_chars=200)
                _set_official_font(
                    bp.add_run(_normalize_official_text(para_txt, zone_full_name=zone_full_name)),
                    14.0,
                    bold=False,
                )

            # 300-DPI 高清工程附图/产害工艺流程图内嵌（信息密集的总平面图与工艺流程图自动置入横向分节，确保印刷最小汉字 ≥8pt~9pt）
            if sec.render_flowchart:
                want_fig_landscape = sec.render_flowchart == "plant_zonation" or sec.render_flowchart.startswith(
                    "process_line:"
                )
                ensure_orientation(want_fig_landscape)
                just_switched_section = False
                fig_meta = self._append_engineering_diagram(
                    doc,
                    sec.section_code,
                    sec.render_flowchart,
                    graph=graph,
                    draft=draft,
                    ccp_titles=ccp_titles,
                    fallback_hazards=fallback_hazards,
                    is_landscape=is_current_landscape,
                )
                if fig_meta is not None:
                    rendered_figures.append(fig_meta)

            # 挂载确定性表格（仅多行宽表切换横向分节；1行占位表保持纵向避免乒乓空切残页）
            for tb_data in sec.mounted_tables:
                want_landscape = bool(tb_data.prefer_landscape and len(tb_data.rows) > 1)
                ensure_orientation(want_landscape)
                just_switched_section = False
                self._append_engineering_table(
                    doc,
                    tb_data,
                    is_landscape=is_current_landscape,
                    zone_full_name=zone_full_name,
                )

        # ==================== 尾页合订：备案闭环交付套件（独立分页） ====================
        ensure_orientation(False)
        if not just_switched_section:
            doc.add_page_break()
        self._append_closing_delivery_kit(
            doc,
            graph,
            draft,
            rendered_figures=rendered_figures,
            expert_review_items=expert_review_items,
        )

        doc.save(str(docx_path))

    @staticmethod
    def _estimate_toc_pages(
        draft: DraftedReportDocument,
        graph: CanonicalProjectGraph | None = None,
    ) -> tuple[dict[str, int], int, int]:
        """按正文折行、一级章分页、附图占位、智能列宽折算表行数及横纵分节换页模拟真实预估页码。"""
        cur_page = 1
        cur_fill = 0.0  # 当前页已占用比例 [0.0, 1.0)
        is_land = False
        just_switched = True
        first_ch1 = False

        def advance_page() -> None:
            nonlocal cur_page, cur_fill
            cur_page += 1
            cur_fill = 0.0

        def consume_fraction(frac: float) -> None:
            nonlocal cur_page, cur_fill
            cur_fill += frac
            while cur_fill >= 1.0 - 1e-6:
                cur_page += 1
                cur_fill -= 1.0

        def sim_orient(want_land: bool) -> None:
            nonlocal is_land, just_switched
            if want_land == is_land:
                return
            if cur_fill > 1e-4 or not just_switched:
                advance_page()
            is_land = want_land
            just_switched = True

        sec_pages: dict[str, int] = {}
        for sec in draft.sections:
            sim_orient(False)
            if sec.level == 1:
                if first_ch1 and not just_switched and cur_fill > 1e-4:
                    advance_page()
                first_ch1 = True
            just_switched = False

            # 标题带 keep_with_next，若当前页剩余不足 2 行则顺延至下一页
            if cur_fill >= 26.0 / 28.0:
                advance_page()
            sec_pages[sec.section_code] = cur_page

            hdr_lines = max(1, math.ceil(len(f"{sec.section_code} {sec.title}") / 32.0))
            consume_fraction(hdr_lines / 28.0)

            for para_txt in sec.paragraphs:
                norm_p = _normalize_official_text(para_txt)
                p_lines = max(1, math.ceil((len(norm_p) + 2) / 34.0))
                consume_fraction(p_lines / 28.0)

            if sec.render_flowchart:
                want_fig_land = sec.render_flowchart == "plant_zonation" or sec.render_flowchart.startswith(
                    "process_line:"
                )
                sim_orient(want_fig_land)
                just_switched = False
                if want_fig_land:
                    if cur_fill > 0.05:
                        advance_page()
                    consume_fraction(0.95)
                else:
                    if cur_fill > 0.05 and cur_fill + (13.0 / 28.0) > 1.0:
                        advance_page()
                    consume_fraction(13.0 / 28.0)

            for tb_data in sec.mounted_tables:
                want_land = bool(tb_data.prefer_landscape and len(tb_data.rows) > 1)
                sim_orient(want_land)
                just_switched = False

                avail_w = 24.7 if want_land else 15.7
                col_widths = _compute_smart_column_widths_cm(tb_data.headers, tb_data.rows, avail_w)
                col_n = len(col_widths)
                font_pt = 9.5 if col_n >= 9 else 10.5
                cpls = [max(1.0, max(0.5, w - 0.28) * 28.3465 / font_pt) for w in col_widths]

                total_tbl_lines = 1.5  # 表题
                for h_row in tb_data.headers:
                    row_l = 1
                    for ci in range(col_n):
                        txt = _normalize_official_text(h_row[ci] if ci < len(h_row) else "")
                        row_l = max(row_l, math.ceil(max(1.0, _display_char_len(txt)) / cpls[ci]))
                    total_tbl_lines += row_l + 0.35
                for d_row in tb_data.rows:
                    row_l = 1
                    for ci in range(col_n):
                        txt = _normalize_official_text(d_row[ci] if ci < len(d_row) else "")
                        row_l = max(row_l, math.ceil(max(1.0, _display_char_len(txt)) / cpls[ci]))
                    total_tbl_lines += row_l + 0.25
                if tb_data.footnote:
                    total_tbl_lines += max(1.0, math.ceil(len(tb_data.footnote) / (52.0 if want_land else 34.0)))

                rows_per_page = 16.0 if want_land else 24.0
                consume_fraction(total_tbl_lines / rows_per_page)

        # 文末两节：附图与法定归档附件目录 + 专家评审意见修改说明对照表
        sim_orient(False)
        if not just_switched and cur_fill > 1e-4:
            advance_page()
        closing_appendix_page = cur_page

        src_cnt = len(graph.source_documents) if graph is not None else 3
        fig_cnt = sum(1 for s in draft.sections if s.render_flowchart) + 1
        est_appendix_lines = 6 + fig_cnt * 2.2 + (src_cnt + 3) * 1.8
        consume_fraction(est_appendix_lines / 24.0)
        advance_page()
        closing_review_page = cur_page

        return sec_pages, closing_appendix_page, closing_review_page

    @staticmethod
    def _append_native_and_cached_toc(
        doc: Document,
        draft: DraftedReportDocument,
        graph: CanonicalProjectGraph | None = None,
    ) -> None:
        """写入带 Word 原生 TOC 域包裹的预渲染三级目录（含精准模拟页码及文末两节无编号一级标题）。"""
        toc_secs = [s for s in draft.sections if s.level <= 3]
        if not toc_secs:
            return

        sec_pages, appendix_page, review_page = ProfessionalDocxRenderer._estimate_toc_pages(draft, graph)
        toc_entries: list[tuple[int, str, int]] = [
            (sec.level, _normalize_official_text(f"{sec.section_code} {sec.title}"), sec_pages.get(sec.section_code, 1))
            for sec in toc_secs
        ]
        toc_entries.append((1, "附图与法定归档附件目录", appendix_page))
        toc_entries.append((1, "专家评审意见修改说明对照表", review_page))

        for idx, (level, label, est_page) in enumerate(toc_entries):
            p = doc.add_paragraph()
            left_chars = 0 if level == 1 else (100 if level == 2 else 200)
            _set_exact_line_spacing(p, line_twips=440, before_twips=0, after_twips=0)
            if left_chars > 0:
                p.paragraph_format.left_indent = Pt(left_chars * 0.14)
            p.paragraph_format.tab_stops.add_tab_stop(
                Cm(15.6), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS
            )

            if idx == 0:
                r_b = p.add_run()
                fb = OxmlElement("w:fldChar")
                fb.set(qn("w:fldCharType"), "begin")
                r_b._r.append(fb)

                r_i = p.add_run()
                ins = OxmlElement("w:instrText")
                ins.set(qn("xml:space"), "preserve")
                ins.text = ' TOC \\o "1-3" \\h \\z \\u '
                r_i._r.append(ins)

                r_s = p.add_run()
                fs = OxmlElement("w:fldChar")
                fs.set(qn("w:fldCharType"), "separate")
                r_s._r.append(fs)

            font_sz = 14.0 if level == 1 else 12.0
            r_txt = p.add_run(f"{label}\t{est_page}")
            _set_official_font(r_txt, font_sz, bold=(level == 1))

            if idx == len(toc_entries) - 1:
                r_e = p.add_run()
                fe = OxmlElement("w:fldChar")
                fe.set(qn("w:fldCharType"), "end")
                r_e._r.append(fe)

    @staticmethod
    def _append_engineering_diagram(
        doc: Document,
        sec_code: str,
        chart_kind: str,
        *,
        graph: CanonicalProjectGraph,
        draft: DraftedReportDocument,
        ccp_titles: list[str] | None = None,
        fallback_hazards: list[str] | None = None,
        is_landscape: bool = False,
    ) -> tuple[str, str, str, str] | None:
        """调用 diagram_renderer 生成 300-DPI PNG 并居中内嵌至 word/media/，图内图签与正文题注 100% 一致。"""
        png_bytes: bytes
        fig_num = f"图{sec_code}-1"
        fig_name: str
        fig_status: str

        if chart_kind == "eval_procedure":
            png_bytes = render_eval_procedure_png(fig_label=fig_num)
            fig_name = "建设项目职业病危害预评价工作程序图"
            fig_status = "已内嵌标准公文程序图"
        elif chart_kind == "qc_procedure":
            png_bytes = render_qc_procedure_png(fig_label=fig_num)
            fig_name = "职业病危害预评价全过程三级质量控制流程图"
            fig_status = "已内嵌三级质控流程图"
        elif chart_kind == "wind_rose":
            dom_w = (
                graph.site_env.dominant_wind_direction.value
                if graph.site_env.dominant_wind_direction.is_present
                else None
            )
            min_w = (
                graph.site_env.min_freq_wind_direction.value
                if graph.site_env.min_freq_wind_direction.is_present
                else None
            )
            loc_nm = (
                str(graph.enterprise.plant_location.value)
                if graph.enterprise.plant_location.is_present and graph.enterprise.plant_location.value
                else ""
            )
            png_bytes = render_wind_rose_png(
                dominant_wind=str(dom_w) if dom_w is not None else None,
                min_freq_wind=str(min_w) if min_w is not None else None,
                location_name=loc_nm,
                fig_label=fig_num,
            )
            fig_name = "建设项目所在地主导风向与最小频率风向方位关系示意图"
            fig_status = "已内嵌风向方位玫瑰图（园区区位图由建设单位附蓝图）"
        elif chart_kind == "plant_zonation":
            png_bytes = render_plant_zonation_map_png(
                graph,
                ccp_titles=ccp_titles or None,
                site_env=graph.site_env,
                fig_label=fig_num,
            )
            fig_name = "厂区总平面功能分区、风向方位关系及职业卫生防护设施布置示意图"
            fig_status = "已内嵌横向高清功能分区图（签章总平面布置图另附）"
        elif chart_kind.startswith("process_line:"):
            try:
                line_idx = int(chart_kind.split(":", 1)[1])
            except ValueError:
                line_idx = 0
            if 0 <= line_idx < len(graph.process_lines):
                pline = graph.process_lines[line_idx]
            else:
                pline = ProcessLine(
                    line_id="L1",
                    name=draft.project_title,
                    process_overview="原料备料投料；反应或热加工成型；冷却过滤调配；成品检验包装入库",
                )
            proj_ctx_parts = [
                draft.project_title,
                *(m.name for m in graph.materials[:12]),
                *(e.name for e in graph.equipment[:12]),
                *(p.post_name for p in graph.workforce_posts[:12]),
            ]
            proj_ctx = " ".join(p for p in proj_ctx_parts if p)
            png_bytes = render_process_hazard_flowchart_png(
                pline,
                fallback_hazards=fallback_hazards or None,
                project_context=proj_ctx,
                fig_label=fig_num,
                protection_facilities=graph.protection_facilities,
                utilities=graph.utilities,
            )
            clean_line_name = _clean_process_line_title(_normalize_official_text(pline.name))
            fig_name = f"{clean_line_name}生产工艺流程及产尘、产毒、噪声节点与防护去向标注图"
            fig_status = "已内嵌横向高清工艺产害流程图"
        else:
            return None

        fig_title = f"{fig_num}  {fig_name}"

        # 横向分节适配 23.5cm 大版心（最高 14.6cm），纵向分节适配 15.6cm 版心（最高 21.5cm）
        target_w_cm = 23.5 if is_landscape else 15.6
        max_h_cm = 14.6 if is_landscape else 21.5
        bio = BytesIO(png_bytes)
        with Image.open(BytesIO(png_bytes)) as im:
            im_w, im_h = im.size
        est_h_cm = target_w_cm * (im_h / max(im_w, 1))

        p_img = doc.add_paragraph()
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.paragraph_format.keep_with_next = True
        p_img.paragraph_format.space_before = Pt(4 if is_landscape else 6)
        p_img.paragraph_format.space_after = Pt(2 if is_landscape else 4)
        run_img = p_img.add_run()
        if est_h_cm > max_h_cm:
            run_img.add_picture(bio, height=Cm(max_h_cm))
        else:
            run_img.add_picture(bio, width=Cm(target_w_cm))

        p_cap = doc.add_paragraph()
        p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_exact_line_spacing(p_cap, line_twips=420 if is_landscape else 440, before_twips=20, after_twips=60)
        _set_official_font(p_cap.add_run(_normalize_official_text(fig_title)), 12.0, bold=True)
        return (fig_num, fig_name, sec_code, fig_status)

    @staticmethod
    def _append_closing_delivery_kit(
        doc: Document,
        graph: CanonicalProjectGraph,
        draft: DraftedReportDocument,
        *,
        rendered_figures: list[tuple[str, str, str, str]] | None = None,
        expert_review_items: list[dict[str, str]] | None = None,
    ) -> None:
        """合订文末“备案闭环交付套件”：附图与法定归档附件目录 + 专家评审意见修改说明对照表（均以无编号一级标题纳入目录）。"""
        has_existing = graph.project_nature.requires_existing_plant
        c_eng = "3" if has_existing else "2"
        c_emg = "7" if has_existing else "6"

        # ---------- 第一部分：附图与法定归档附件目录（无编号一级标题样式，自动纳入 TOC） ----------
        p_d1 = doc.add_heading(level=1)
        p_d1.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_d1.paragraph_format.keep_with_next = True
        _set_exact_line_spacing(p_d1, line_twips=520, before_twips=40, after_twips=100)
        _set_official_font(p_d1.add_run("附图与法定归档附件目录"), 14.0, bold=True)

        p_sub1 = doc.add_paragraph()
        p_sub1.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p_sub1.paragraph_format.keep_with_next = True
        _set_exact_line_spacing(p_sub1, line_twips=460, before_twips=40, after_twips=40)
        _set_official_font(p_sub1.add_run("一、标准工程附图清单（依据 GBZ/T 196—2025 附录D）"), 12.0, bold=True)

        fig_headers = ["序号", "图件编号", "工程附图名称", "对应报告章节", "内嵌与装配状态"]
        fig_rows: list[list[str]] = []
        if rendered_figures:
            for seq_i, (f_num, f_name, f_sec, f_stat) in enumerate(rendered_figures, 1):
                fig_rows.append([str(seq_i), f_num, f_name, f_sec, f_stat])
        else:
            line_cnt = max(1, len(graph.process_lines))
            fig_rows = [
                ["1", "图1.7-1", "建设项目职业病危害预评价工作程序图", "1.7", "已内嵌300-DPI标准公文程序图"],
                ["2", "图1.8-1", "职业病危害预评价全过程三级质量控制流程图", "1.8", "已内嵌300-DPI三级质控流程图"],
                ["3", f"图{c_eng}.1.2-1", "建设项目所在地全年及夏季16方位风向玫瑰示意图", f"{c_eng}.1.2", "已内嵌300-DPI风向玫瑰图（园区区位图由建设单位附蓝图）"],
                ["4", f"图{c_eng}.3.1-1", "厂区总平面功能分区、风向关系及重点危害/报警/冲淋洗眼布置示意图", f"{c_eng}.3.1", "已内嵌300-DPI分区示意图（签章总平面布置图另附）"],
                ["5", f"图{c_eng}.5.1-1", f"生产工艺流程及产尘、产毒、噪声节点与防护去向标注图（共 {line_cnt} 条产线）", f"{c_eng}.5", "已按产线逐条内嵌300-DPI工艺产害流程图"],
            ]
        fig_rows.append(
            [
                str(len(fig_rows) + 1),
                "另附CAD蓝图",
                "主要生产车间设备布置、局部排风罩与气体报警点位平面图",
                f"{c_eng}.6 / {c_emg}.1",
                "下阶段职业病防护设施设计专篇附施工图CAD蓝图归档",
            ]
        )

        fig_widths_cm = [1.05, 2.25, 5.80, 2.10, 4.50]
        fig_tbl = doc.add_table(rows=1 + len(fig_rows), cols=5)
        fig_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _apply_official_black_table_borders(fig_tbl, outer_sz=6, inner_sz=4)
        _set_row_min_height_and_flags(fig_tbl.rows[0], min_pt=20.0, is_header=True, cant_split=True)
        for ci, h_txt in enumerate(fig_headers):
            cell = fig_tbl.rows[0].cells[ci]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            cp = cell.paragraphs[0]
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _set_official_font(cp.add_run(h_txt), 10.5, bold=True)
        for ri, r_vals in enumerate(fig_rows, 1):
            _set_row_min_height_and_flags(fig_tbl.rows[ri], min_pt=19.0, cant_split=True)
            for ci, val in enumerate(r_vals):
                cell = fig_tbl.rows[ri].cells[ci]
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                cp = cell.paragraphs[0]
                cp.alignment = WD_ALIGN_PARAGRAPH.CENTER if ci in (0, 1, 3) else WD_ALIGN_PARAGRAPH.LEFT
                _set_official_font(cp.add_run(_normalize_official_text(val)), 10.5, bold=False)
        _apply_fixed_table_widths(fig_tbl, fig_widths_cm)

        p_sub2 = doc.add_paragraph()
        p_sub2.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p_sub2.paragraph_format.keep_with_next = True
        _set_exact_line_spacing(p_sub2, line_twips=460, before_twips=140, after_twips=40)
        _set_official_font(
            p_sub2.add_run("二、已核验归档原始技术资料及法定备案要件清单（依据 GBZ/T 196—2025 附录E）"),
            12.0,
            bold=True,
        )

        arch_headers = ["序号", "归档技术资料名称", "法定收资类别", "页数", "核验与归档状态"]
        arch_rows: list[list[str]] = []
        for idx_d, sdoc in enumerate(graph.source_documents, 1):
            clean_title = _sanitize_archive_doc_title(sdoc.doc_id, sdoc.file_name, sdoc.category.value)
            formal_cat = _format_formal_category(sdoc.category.value)
            pg_str = str(sdoc.page_count) if sdoc.page_count is not None else "—"
            status_str = (
                f"已核验归档（共 {sdoc.page_count} 页）"
                if sdoc.page_count is not None
                else "已核验归档"
            )
            arch_rows.append([str(idx_d), clean_title, formal_cat, pg_str, status_str])

        base_seq = len(arch_rows)
        statutory_tail = [
            ("《建设项目职业病危害预评价委托书及项目组任命书》", "法定委托与质控要件", "—", "随卷归档备查"),
            ("《内部三级质量控制审核记录单与出版审批单》", "职业卫生技术服务质控要件", "—", "三级签字完备后随卷归档"),
            ("《专家评审意见、签到表及修改说明复核确认单》", "专家评审闭环归档要件", "—", "评审闭环后随备案稿合订归档"),
        ]
        for offset, (fname, fcat, fpg, fstat) in enumerate(statutory_tail, 1):
            arch_rows.append([str(base_seq + offset), fname, fcat, fpg, fstat])

        arch_widths_cm = [1.05, 5.85, 3.60, 1.30, 3.90]
        arch_tbl = doc.add_table(rows=1 + len(arch_rows), cols=5)
        arch_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _apply_official_black_table_borders(arch_tbl, outer_sz=6, inner_sz=4)
        _set_row_min_height_and_flags(arch_tbl.rows[0], min_pt=20.0, is_header=True, cant_split=True)
        for ci, h_txt in enumerate(arch_headers):
            cell = arch_tbl.rows[0].cells[ci]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            cp = cell.paragraphs[0]
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _set_official_font(cp.add_run(h_txt), 10.5, bold=True)
        for ri, r_vals in enumerate(arch_rows, 1):
            _set_row_min_height_and_flags(arch_tbl.rows[ri], min_pt=19.0, cant_split=True)
            for ci, val in enumerate(r_vals):
                cell = arch_tbl.rows[ri].cells[ci]
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                cp = cell.paragraphs[0]
                cp.alignment = WD_ALIGN_PARAGRAPH.CENTER if ci in (0, 3) else WD_ALIGN_PARAGRAPH.LEFT
                _set_official_font(cp.add_run(_normalize_official_text(val)), 10.5, bold=False)
        _apply_fixed_table_widths(arch_tbl, arch_widths_cm)

        # ---------- 第二部分：专家评审意见修改说明对照表（独立起页，无编号一级标题样式） ----------
        doc.add_page_break()

        p_d2 = doc.add_heading(level=1)
        p_d2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_d2.paragraph_format.keep_with_next = True
        _set_exact_line_spacing(p_d2, line_twips=520, before_twips=40, after_twips=100)
        _set_official_font(p_d2.add_run("专家评审意见修改说明对照表"), 14.0, bold=True)

        has_expert_review = bool(
            expert_review_items
            and any(any(str(v).strip() for v in item.values()) for item in expert_review_items)
        )
        p_meta_rev = doc.add_paragraph()
        p_meta_rev.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p_meta_rev.paragraph_format.keep_with_next = True
        _set_exact_line_spacing(p_meta_rev, line_twips=440, before_twips=20, after_twips=60)
        rev_stage_note = "" if has_expert_review else "（供专家技术评审会后逐条填写闭环归档）"
        _set_official_font(
            p_meta_rev.add_run(
                _normalize_official_text(f"建设项目名称：{draft.company_name}{draft.project_title}{rev_stage_note}")
            ),
            12.0,
            bold=False,
        )

        last_col_hdr = "对应备案稿章节/表号" if has_expert_review else "对应修改后章节/表号"
        rev_headers = ["序号", "专家组及专家个人评审意见原文", "报告修改补充落实情况详述", last_col_hdr]
        rev_rows: list[list[str]] = []
        if has_expert_review and expert_review_items:
            for idx_r, item in enumerate(expert_review_items, 1):
                opinion = (
                    item.get("opinion")
                    or item.get("expert_opinion")
                    or item.get("review_opinion")
                    or item.get("comment")
                    or ""
                )
                response = (
                    item.get("response")
                    or item.get("modification")
                    or item.get("revision")
                    or item.get("resolution")
                    or item.get("action")
                    or ""
                )
                sec_ref = (
                    item.get("section_ref")
                    or item.get("chapter_or_table")
                    or item.get("section")
                    or item.get("location")
                    or ""
                )
                rev_rows.append([str(idx_r), str(opinion), str(response), str(sec_ref)])
        else:
            rev_rows = [[str(i), "", "", ""] for i in range(1, 7)]

        rev_widths_cm = [1.10, 5.50, 6.40, 2.70]
        rev_tbl = doc.add_table(rows=1 + len(rev_rows), cols=4)
        rev_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _apply_official_black_table_borders(rev_tbl, outer_sz=6, inner_sz=4)
        _set_row_min_height_and_flags(rev_tbl.rows[0], min_pt=22.0, is_header=True, cant_split=True)
        for ci, h_txt in enumerate(rev_headers):
            cell = rev_tbl.rows[0].cells[ci]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            cp = cell.paragraphs[0]
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _set_official_font(cp.add_run(h_txt), 10.5, bold=True)

        row_min_h = 24.0 if has_expert_review else 36.0
        for ri, r_vals in enumerate(rev_rows, 1):
            _set_row_min_height_and_flags(rev_tbl.rows[ri], min_pt=row_min_h, cant_split=True)
            for ci, val in enumerate(r_vals):
                cell = rev_tbl.rows[ri].cells[ci]
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                cp = cell.paragraphs[0]
                cp.alignment = WD_ALIGN_PARAGRAPH.CENTER if ci in (0, 3) else WD_ALIGN_PARAGRAPH.LEFT
                _set_official_font(cp.add_run(_normalize_official_text(val)), 10.5, bold=False)
        _apply_fixed_table_widths(rev_tbl, rev_widths_cm)

        p_sign_rev = doc.add_paragraph()
        p_sign_rev.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        _set_exact_line_spacing(p_sign_rev, line_twips=490, before_twips=240, after_twips=40)
        _set_official_font(
            p_sign_rev.add_run("专家组长复核签字：________________    复核日期：______年____月____日"),
            14.0,
            bold=False,
        )

    @staticmethod
    def _append_engineering_table(
        doc: Document,
        tb_data: ReportTableData,
        *,
        is_landscape: bool = False,
        zone_full_name: str = "",
    ) -> None:
        """渲染纯白底、黑细线、五号（10.5pt）仿宋_GB2312 的备案级智能不等宽公文表格。"""
        cap_p = doc.add_paragraph()
        cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        cap_p.paragraph_format.keep_with_next = True
        _set_exact_line_spacing(cap_p, line_twips=440, before_twips=80, after_twips=40)
        _set_official_font(
            cap_p.add_run(
                _normalize_official_text(f"{tb_data.table_number}  {tb_data.title}", zone_full_name=zone_full_name)
            ),
            12.0,
            bold=True,
        )

        col_n = len(tb_data.headers[-1])
        is_all_dash_sentinel = (
            len(tb_data.rows) == 1
            and len(tb_data.rows[0]) == col_n
            and all(str(c or "").strip() in ("—", "-") for c in tb_data.rows[0])
        )
        total_rows = len(tb_data.headers) + len(tb_data.rows)
        table = doc.add_table(rows=total_rows, cols=col_n)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        _apply_official_black_table_borders(table, outer_sz=6, inner_sz=4)

        # 超多列（≥9列）采用 9.5pt 保版面舒展，其余标准表一律采用原报告实测的五号 10.5pt！
        cell_font_pt = 9.5 if col_n >= 9 else 10.5
        avail_width_cm = 24.7 if is_landscape else 15.7
        col_widths_cm = _compute_smart_column_widths_cm(tb_data.headers, tb_data.rows, avail_width_cm)

        for hi, h_row in enumerate(tb_data.headers):
            row_obj = table.rows[hi]
            _set_row_min_height_and_flags(row_obj, min_pt=20.0, is_header=True, cant_split=True)
            for ci in range(col_n):
                cell = row_obj.cells[ci]
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                cp = cell.paragraphs[0]
                cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
                cp.paragraph_format.space_before = Pt(1.5)
                cp.paragraph_format.space_after = Pt(1.5)
                _set_official_font(
                    cp.add_run(
                        _normalize_official_text(
                            h_row[ci] if ci < len(h_row) else "",
                            zone_full_name=zone_full_name,
                        )
                    ),
                    cell_font_pt,
                    bold=True,
                )

        hdr_offset = len(tb_data.headers)
        if is_all_dash_sentinel and col_n > 1:
            row_obj = table.rows[hdr_offset]
            _set_row_min_height_and_flags(row_obj, min_pt=20.0, is_header=False, cant_split=True)
            merged_cell = row_obj.cells[0].merge(row_obj.cells[col_n - 1])
            merged_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            cp = merged_cell.paragraphs[0]
            cp.alignment = WD_ALIGN_PARAGRAPH.LEFT
            cp.paragraph_format.space_before = Pt(2.0)
            cp.paragraph_format.space_after = Pt(2.0)
            banner_txt = re.sub(r"^注[：:]\s*", "", tb_data.footnote or "经核查，本项目不涉及该项配置").strip()
            _set_official_font(
                cp.add_run(_normalize_official_text(banner_txt, zone_full_name=zone_full_name)),
                cell_font_pt,
                bold=False,
            )
            _apply_fixed_table_widths(table, col_widths_cm)
        else:
            for ri, d_row in enumerate(tb_data.rows):
                row_obj = table.rows[hdr_offset + ri]
                max_cell_len = max((len(str(c)) for c in d_row), default=0)
                _set_row_min_height_and_flags(row_obj, min_pt=18.0, is_header=False, cant_split=(max_cell_len <= 110))
                for ci in range(col_n):
                    cell = row_obj.cells[ci]
                    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                    cp = cell.paragraphs[0]
                    val_txt = _normalize_official_text(
                        d_row[ci] if ci < len(d_row) else "",
                        zone_full_name=zone_full_name,
                    )
                    cp.alignment = WD_ALIGN_PARAGRAPH.CENTER if len(val_txt) <= 12 else WD_ALIGN_PARAGRAPH.LEFT
                    cp.paragraph_format.space_before = Pt(1.5)
                    cp.paragraph_format.space_after = Pt(1.5)
                    _set_official_font(cp.add_run(val_txt), cell_font_pt, bold=False)

            _apply_fixed_table_widths(table, col_widths_cm)

        if tb_data.footnote:
            fn_p = doc.add_paragraph()
            _set_exact_line_spacing(fn_p, line_twips=360, before_twips=20, after_twips=60)
            _set_official_font(
                fn_p.add_run(_normalize_official_text(tb_data.footnote, zone_full_name=zone_full_name)),
                10.5,
                bold=False,
            )

    @staticmethod
    def _render_gap_markdown(graph: CanonicalProjectGraph) -> str:
        lines = [
            f"# 《{graph.project_title.format_display()}》企业待补充及下阶段核实资料清单",
            "",
            f"- **建设单位**：{graph.enterprise.company_name.format_display()}",
            "- **生成原则**：凡企业现阶段收资包尚未提供的施工图级/扫描件细项，系统均遵循零脑补原则不在报告中编造参数，统一汇总于本清单供建设单位在设计专篇或专家评审前补充。",
            "",
            "| 序号 | 资料分类 | 待补充/核实事项 | 原因说明 | 关联报告章节 | 优先级 |",
            "| :---: | :--- | :--- | :--- | :--- | :---: |",
        ]
        if not graph.information_gaps:
            lines.append("| 1 | — | 核心收资项已齐备 | 当前阶段基础资料闭合 | — | — |")
        else:
            for idx, g in enumerate(graph.information_gaps, 1):
                secs = "、".join(g.impacted_sections) or "全篇"
                lines.append(
                    f"| {idx} | `{_md_cell_safe(g.category.value)}` | **{_md_cell_safe(g.item_title)}** | {_md_cell_safe(g.reason)} | {_md_cell_safe(secs)} | `{_md_cell_safe(g.severity)}` |"
                )
        return "\n".join(lines) + "\n"

    @staticmethod
    def _render_provenance_markdown(
        draft: DraftedReportDocument,
        graph: CanonicalProjectGraph,
        bundle: ReportEvaluationBundle,
    ) -> str:
        lines = [
            f"# 《{draft.project_title}》全链路数据溯源与确定性判定审计档案",
            "",
            f"- **项目ID**：`{graph.project_id}`",
            f"- **建设单位**：{draft.company_name}",
            f"- **执行导则**：{bundle.guide_standard}",
            f"- **章节节点总数**：`{len(draft.sections)}` 节",
            f"- **确定性规范表格数**：`{len(bundle.tables)}` 张",
            f"- **门禁审计结论**：{'✅ 全量通过（0 违规）' if draft.audit_passed else '⚠️ 存在待复核告警'}",
            "",
            "## 一、 原始输入资料 SHA-256 登记簿",
            "",
            "| 文档ID | 文件名 | 收资类别 | 页数 | 文本层 | SHA-256 前16位 |",
            "| :--- | :--- | :--- | :---: | :---: | :--- |",
        ]
        for d in graph.source_documents:
            lines.append(
                f"| `{d.doc_id}` | {d.file_name} | {d.category.value} | {d.page_count or '—'} | {'✅' if d.has_text_layer else '扫描件'} | `{d.sha256[:16]}` |"
            )

        lines.extend(
            [
                "",
                "## 二、 分章节生成轨迹与工程判定卡锁定摘要",
                "",
                "| 节号 | 章节标题 | 成文方式 / 使用模型 | 字数 | 重写次数 | 挂载表格 | 锁定结论与关键指标 |",
                "| :--- | :--- | :--- | :---: | :---: | :--- | :--- |",
            ]
        )
        cards_map = {c.section_code: c for c in bundle.verdict_cards}
        for s in draft.sections:
            if s.authoring_mode == "container_only":
                continue
            c = cards_map.get(s.section_code)
            t_str = "、".join(t.table_number for t in s.mounted_tables) or "—"
            p_chars = sum(len(p) for p in s.paragraphs)
            lock_str = (
                f"**{c.conclusion.value}** "
                + ("(" + ", ".join(f"{k}:{v}" for k, v in c.locked_numbers.items()) + ")" if c.locked_numbers else "")
                if c
                else "定式法条与程序"
            )
            lines.append(
                f"| `{s.section_code}` | {s.title} | `{s.model_used}` | {p_chars} | {s.retry_count} | {t_str} | {lock_str} |"
            )

        return "\n".join(lines) + "\n"
