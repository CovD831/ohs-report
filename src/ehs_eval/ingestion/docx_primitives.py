"""Word (.docx) 结构化解析原语：文档顺序块遍历器 + 合并单元格与双层表头还原器。

彻底解决旧版解析器的三大顽疾：
1. 按 XML 文档流顺序遍历段落与表格，精准捕获每张表紧邻的表题（如『表6.3-19 苯乙烯检测结果一览表』）及所属章节路径。
2. 将合并单元格展开为规整二维矩阵，自动识别单层表头与双层复合表头（如『操作参数:温度℃』），不再因只读第0行而丢列。
3. 自动识别整行横跨的分组标题行（如车间分组名或测量时间备注行），将其作为上下文标签保留而非当作脏数据行或损坏表头。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

_HEADING_NUM_RE = re.compile(r"^(\d+(?:\.\d+){0,4}|第[一二三四五六七八九十\d]+[章节篇])\s*[^\d\s.]")
_TABLE_CAPTION_RE = re.compile(r"^(?:续)?表\s*\d+(?:[.-]\d+)*|\d+\.\d+-\d+\s*\S+表")


def clean_cell_text(text: str | None) -> str:
    if not text:
        return ""
    s = re.sub(r"[\r\n\t]+", " ", text)
    return re.sub(r"\s+", " ", s).strip()


def is_spanning_banner_row(row: list[str]) -> bool:
    """判断一行是否为整行合并横幅（如『综合车间一』或『测量时间：2024.03.28』）。"""
    non_empty = [c for c in row if c]
    if not non_empty:
        return True
    if len(row) >= 3 and len(set(non_empty)) == 1 and len(non_empty) >= len(row) - 1:
        return True
    return False


@dataclass
class ResolvedTable:
    """经过合并格展开、双层表头融合与分组横幅识别后的规整表格。"""

    table_index: int
    section_heading: str
    caption: str
    headers: list[str]
    data_rows: list[list[str]]
    row_group_labels: list[str | None] = field(default_factory=list)
    banner_notes: list[str] = field(default_factory=list)

    def to_dicts(self) -> list[dict[str, str]]:
        """将每行转为列名->值的字典（重名列自动追加序号后缀防覆盖）。"""
        unique_headers: list[str] = []
        counts: dict[str, int] = {}
        for h in self.headers:
            base = h or "col"
            counts[base] = counts.get(base, 0) + 1
            unique_headers.append(base if counts[base] == 1 else f"{base}_{counts[base]}")
        out: list[dict[str, str]] = []
        for idx, r in enumerate(self.data_rows):
            d = {unique_headers[col_i]: (r[col_i] if col_i < len(r) else "") for col_i in range(len(unique_headers))}
            if idx < len(self.row_group_labels) and self.row_group_labels[idx]:
                d["_group"] = self.row_group_labels[idx] or ""
            out.append(d)
        return out


@dataclass
class DocxSectionBlock:
    heading: str
    paragraphs: list[str] = field(default_factory=list)
    tables: list[ResolvedTable] = field(default_factory=list)


def resolve_docx_table(
    tb: Table,
    *,
    table_index: int,
    section_heading: str = "",
    caption: str = "",
) -> ResolvedTable:
    """将 python-docx Table 展开为二维矩阵并智能还原单/双层表头。"""
    raw_grid: list[list[str]] = []
    for row in tb.rows:
        vals = [clean_cell_text(c.text) for c in row.cells]
        if any(vals):
            raw_grid.append(vals)

    if not raw_grid:
        return ResolvedTable(table_index, section_heading, caption, [], [])

    col_count = max(len(r) for r in raw_grid)
    norm_grid = [r + [""] * (col_count - len(r)) for r in raw_grid]

    # 剥离顶部可能出现的横幅备注行
    banners: list[str] = []
    start_idx = 0
    while start_idx < len(norm_grid) - 1 and is_spanning_banner_row(norm_grid[start_idx]):
        banners.append(next((c for c in norm_grid[start_idx] if c), ""))
        start_idx += 1

    r0 = norm_grid[start_idx]
    headers = list(r0)
    data_start = start_idx + 1

    # 检测第 start_idx+1 行是否为双层子表头（仅当 r0 存在横向合并即相邻重复列名，且下一行不是横幅备注或纯数字数据行）
    has_horizontal_span = any(r0[i] and r0[i] == r0[i - 1] for i in range(1, col_count))
    if has_horizontal_span and start_idx + 1 < len(norm_grid):
        r1 = norm_grid[start_idx + 1]
        if is_spanning_banner_row(r1):
            banners.append(next((c for c in r1 if c), ""))
            data_start = start_idx + 2
        else:
            # 判断 r1 是否在横向合并列位置给出了互不相同的子列名（如 1 / 2 / 3 / 均值 或 温度 / 压力）
            sub_differs = any(
                r0[i] == r0[i - 1] and r1[i] != r1[i - 1] for i in range(1, col_count)
            )
            same_vertical_merge = any(r0[i] and r0[i] == r1[i] for i in range(col_count))
            if sub_differs or same_vertical_merge:
                merged_hdr: list[str] = []
                for c0, c1 in zip(r0, r1):
                    if not c1 or c0 == c1:
                        merged_hdr.append(c0 or c1)
                    elif not c0:
                        merged_hdr.append(c1)
                    else:
                        merged_hdr.append(f"{c0}:{c1}")
                headers = merged_hdr
                data_start = start_idx + 2

    data_rows: list[list[str]] = []
    group_labels: list[str | None] = []
    current_group: str | None = None

    for row in norm_grid[data_start:]:
        if row == r0:
            # 跳过跨页或拆表重复粘贴的表头行
            continue
        if is_spanning_banner_row(row):
            label = next((c for c in row if c), "")
            if "时间" in label or "日期" in label or "依据" in label:
                banners.append(label)
            else:
                current_group = label
            continue
        data_rows.append(row)
        group_labels.append(current_group)

    return ResolvedTable(
        table_index=table_index,
        section_heading=section_heading,
        caption=caption,
        headers=headers,
        data_rows=data_rows,
        row_group_labels=group_labels,
        banner_notes=banners,
    )


def parse_docx_structure(docx_path: Path) -> tuple[list[str], list[ResolvedTable], list[DocxSectionBlock]]:
    """一次遍历提取全文段落、带表题的规整表格列表及按章节归组的块列表。"""
    doc = Document(str(docx_path))
    all_paras: list[str] = []
    all_tables: list[ResolvedTable] = []
    sections: list[DocxSectionBlock] = [DocxSectionBlock(heading="FRONT_MATTER")]

    current_heading = "FRONT_MATTER"
    pending_caption = ""
    last_resolved_caption = ""
    last_col_count = 0
    saw_para_since_last_table = True
    t_idx = 0

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            txt = clean_cell_text(p.text)
            if not txt:
                continue
            saw_para_since_last_table = True
            all_paras.append(txt)
            style_name = (p.style.name if p.style else "") or ""

            if _TABLE_CAPTION_RE.match(txt) and len(txt) <= 90:
                pending_caption = txt
                sections[-1].paragraphs.append(txt)
                continue

            is_heading = (
                "Heading" in style_name
                or "标题" in style_name
                or (len(txt) <= 65 and bool(_HEADING_NUM_RE.match(txt)) and not txt.endswith("。"))
            )
            if is_heading:
                current_heading = txt
                pending_caption = ""
                sections.append(DocxSectionBlock(heading=current_heading))
            else:
                # 若普通短段落含 "表"、"一览表"、"结果" 也可视作紧邻表题候选
                if len(txt) <= 75 and any(w in txt for w in ("一览表", "结果表", "情况表", "清单", "检测结果", "测量结果")):
                    pending_caption = txt
                sections[-1].paragraphs.append(txt)

        elif isinstance(child, CT_Tbl):
            tb = Table(child, doc)
            effective_caption = pending_caption
            if not effective_caption and not saw_para_since_last_table and len(tb.columns) == last_col_count:
                # Word 跨页拆表时连续出现同列数 w:tbl 且中间无非空段落，自动继承上一分表表题
                effective_caption = last_resolved_caption
            resolved = resolve_docx_table(
                tb,
                table_index=t_idx,
                section_heading=current_heading,
                caption=effective_caption,
            )
            all_tables.append(resolved)
            sections[-1].tables.append(resolved)
            last_resolved_caption = effective_caption
            last_col_count = len(tb.columns)
            pending_caption = ""
            saw_para_since_last_table = False
            t_idx += 1

    return all_paras, all_tables, sections
