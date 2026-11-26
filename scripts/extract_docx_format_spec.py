#!/usr/bin/env python3
"""从真实备案稿 (.docx) 中精确提取 OpenXML 版式规范 (页面/分节/页眉页脚/封面扉页/各级标题/正文行距/表格边框三线或网格)。

输出结构化规范文件：data/knowledge/report_format_spec.json
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

ROOT = Path(__file__).resolve().parent.parent
CORPUS_PRE = ROOT / "data" / "corpus" / "pre_eval"
CORPUS_STATUS = ROOT / "data" / "corpus" / "status_eval"
GEN_DOCX = ROOT / "data" / "workspace" / "outputs" / "changxing_resin" / "changxing_resin_职业病危害预评价报告书.docx"
OUT_JSON = ROOT / "data" / "knowledge" / "report_format_spec.json"


def _twips_to_cm(val: str | int | None) -> float | None:
    if val is None:
        return None
    try:
        return round(int(val) / 567.0, 2)
    except ValueError:
        return None


def _half_pt_to_pt(val: str | int | None) -> float | None:
    if val is None:
        return None
    try:
        return round(int(val) / 2.0, 1)
    except ValueError:
        return None


def _twips_to_pt(val: str | int | None) -> float | None:
    if val is None:
        return None
    try:
        return round(int(val) / 20.0, 1)
    except ValueError:
        return None


def inspect_docx_format(docx_path: Path) -> dict:
    doc = Document(str(docx_path))

    # 1. 页面与分节设置（检查是否有横向分节符、页眉、页脚）
    sections_info = []
    for idx, sec in enumerate(doc.sections):
        sectPr = sec._sectPr
        pgSz = sectPr.find(qn("w:pgSz"))
        pgMar = sectPr.find(qn("w:pgMar"))
        orient = pgSz.get(qn("w:orient"), "portrait") if pgSz is not None else "portrait"
        w_cm = _twips_to_cm(pgSz.get(qn("w:w"))) if pgSz is not None else None
        h_cm = _twips_to_cm(pgSz.get(qn("w:h"))) if pgSz is not None else None
        margins = {}
        if pgMar is not None:
            for k in ("top", "bottom", "left", "right", "header", "footer"):
                margins[k] = _twips_to_cm(pgMar.get(qn(f"w:{k}")))

        hdr_txt = " | ".join(p.text.strip() for p in sec.header.paragraphs if p.text.strip()) if sec.header else ""
        hdr_tbl_txt = ""
        if sec.header and sec.header.tables:
            hdr_tbl_txt = " | ".join(
                c.text.strip() for r in sec.header.tables[0].rows for c in r.cells if c.text.strip()
            )
        ftr_txt = " | ".join(p.text.strip() for p in sec.footer.paragraphs if p.text.strip()) if sec.footer else ""
        # 检查页脚是否含 PAGE / NUMPAGES 域代码
        ftr_xml = sec.footer._element.xml if sec.footer else ""
        has_page_field = "PAGE" in ftr_xml

        sections_info.append(
            {
                "section_index": idx,
                "orientation": orient,
                "size_cm": [w_cm, h_cm],
                "margins_cm": margins,
                "header_text": (hdr_txt or hdr_tbl_txt)[:120],
                "header_has_border_or_table": bool(sec.header and sec.header.tables) or ("pBdr" in (sec.header._element.xml if sec.header else "")),
                "footer_text": ftr_txt[:120],
                "footer_has_page_num_field": has_page_field,
            }
        )

    # 2. 封面与前导扉页结构（前 45 个非空段落 + 前 2 张表）
    front_paras = []
    for p in doc.paragraphs[:60]:
        t = p.text.strip()
        if not t:
            continue
        r0 = p.runs[0] if p.runs else None
        rPr = r0._element.find(qn("w:rPr")) if r0 is not None else None
        rFonts = rPr.find(qn("w:rFonts")) if rPr is not None else None
        sz = rPr.find(qn("w:sz")) if rPr is not None else None
        ea_font = rFonts.get(qn("w:eastAsia")) if rFonts is not None else None
        pPr_f = p._p.find(qn("w:pPr"))
        jc_el = pPr_f.find(qn("w:jc")) if pPr_f is not None else None
        jc_val = jc_el.get(qn("w:val")) if jc_el is not None else None
        front_paras.append(
            {
                "text": t[:80],
                "style": p.style.name if p.style else "",
                "align": jc_val,
                "eastAsia_font": ea_font,
                "size_pt": _half_pt_to_pt(sz.get(qn("w:val"))) if sz is not None else None,
                "bold": bool(r0 and r0.bold),
            }
        )
        if len(front_paras) >= 25:
            break

    # 3. 段落样式与实际各级标题/正文排版统计
    style_profiles: dict[str, Counter] = {}
    body_spacing_counter: Counter = Counter()
    body_indent_counter: Counter = Counter()
    body_font_counter: Counter = Counter()

    for p in doc.paragraphs:
        t = p.text.strip()
        if not t:
            continue
        st_name = p.style.name if p.style else "Normal"
        pPr = p._p.find(qn("w:pPr"))
        spacing = pPr.find(qn("w:spacing")) if pPr is not None else None
        ind = pPr.find(qn("w:ind")) if pPr is not None else None

        r0 = next((r for r in p.runs if r.text.strip()), None)
        ea_f, ascii_f, pt_sz, is_b = None, None, None, None
        if r0 is not None:
            rPr = r0._element.find(qn("w:rPr"))
            if rPr is not None:
                rf = rPr.find(qn("w:rFonts"))
                if rf is not None:
                    ea_f = rf.get(qn("w:eastAsia"))
                    ascii_f = rf.get(qn("w:ascii"))
                sz_el = rPr.find(qn("w:sz"))
                if sz_el is not None:
                    pt_sz = _half_pt_to_pt(sz_el.get(qn("w:val")))
                is_b = r0.bold

        # 若直接格式为空，回退读 style 本身定义
        if pt_sz is None and p.style and p.style.font and p.style.font.size:
            pt_sz = round(p.style.font.size.pt, 1)
        if ea_f is None and p.style is not None:
            st_rPr = p.style.element.find(qn("w:rPr"))
            if st_rPr is not None:
                st_rf = st_rPr.find(qn("w:rFonts"))
                if st_rf is not None:
                    ea_f = st_rf.get(qn("w:eastAsia"))

        line_val = spacing.get(qn("w:line")) if spacing is not None else None
        line_rule = spacing.get(qn("w:lineRule")) if spacing is not None else None
        before_pt = _twips_to_pt(spacing.get(qn("w:before"))) if spacing is not None else None
        after_pt = _twips_to_pt(spacing.get(qn("w:after"))) if spacing is not None else None
        fl_chars = ind.get(qn("w:firstLineChars")) if ind is not None else None
        fl_pt = _twips_to_pt(ind.get(qn("w:firstLine"))) if ind is not None else None

        sig = f"ea={ea_f}|ascii={ascii_f}|pt={pt_sz}|bold={is_b}|line={line_val}({line_rule})|bef={before_pt}|aft={after_pt}"
        style_profiles.setdefault(st_name, Counter())[sig] += 1

        if st_name in ("Normal", "Body Text", "正文") and len(t) > 40:
            body_spacing_counter[f"line={line_val}({line_rule})|bef={before_pt}|aft={after_pt}"] += 1
            body_indent_counter[f"firstLineChars={fl_chars}|firstLinePt={fl_pt}"] += 1
            body_font_counter[f"ea={ea_f}|ascii={ascii_f}|pt={pt_sz}"] += 1

    # 4. 表格边框（三线表 vs 网格表）、字号、行高、底纹、单元格边距抽样
    tbl_border_patterns: Counter = Counter()
    tbl_font_counter: Counter = Counter()
    tbl_shading_counter: Counter = Counter()
    tbl_height_counter: Counter = Counter()

    for tb in doc.tables[:25]:
        tblPr = tb._tbl.find(qn("w:tblPr"))
        bdrs = tblPr.find(qn("w:tblBorders")) if tblPr is not None else None
        bdr_desc = {}
        if bdrs is not None:
            for side in ("top", "bottom", "left", "right", "insideH", "insideV"):
                el = bdrs.find(qn(f"w:{side}"))
                if el is not None:
                    bdr_desc[side] = f"{el.get(qn('w:val'))}:{el.get(qn('w:sz'))}"
        tbl_border_patterns[json.dumps(bdr_desc, sort_keys=True)] += 1

        if tb.rows:
            r0 = tb.rows[0]
            trPr = r0._tr.find(qn("w:trPr"))
            trH = trPr.find(qn("w:trHeight")) if trPr is not None else None
            if trH is not None:
                tbl_height_counter[f"{_twips_to_pt(trH.get(qn('w:val')))}pt({trH.get(qn('w:hRule'))})"] += 1
            c0 = r0.cells[0]
            tcPr = c0._tc.find(qn("w:tcPr"))
            shd = tcPr.find(qn("w:shd")) if tcPr is not None else None
            if shd is not None:
                tbl_shading_counter[shd.get(qn("w:fill")) or "none"] += 1
            for row in tb.rows[:3]:
                for cell in row.cells[:3]:
                    for p in cell.paragraphs:
                        for r in p.runs:
                            if r.text.strip():
                                rPr = r._element.find(qn("w:rPr"))
                                rf = rPr.find(qn("w:rFonts")) if rPr is not None else None
                                sz = rPr.find(qn("w:sz")) if rPr is not None else None
                                tbl_font_counter[
                                    f"ea={rf.get(qn('w:eastAsia')) if rf is not None else None}|pt={_half_pt_to_pt(sz.get(qn('w:val'))) if sz is not None else None}|bold={r.bold}"
                                ] += 1
                                break

    return {
        "file": docx_path.name,
        "section_breaks_count": len(doc.sections),
        "has_landscape_sections": any(s["orientation"] == "landscape" for s in sections_info),
        "sections_sample": sections_info[:5],
        "front_matter_sample": front_paras[:20],
        "top_styles": {k: v.most_common(2) for k, v in style_profiles.items()},
        "body_font_top": body_font_counter.most_common(3),
        "body_spacing_top": body_spacing_counter.most_common(3),
        "body_indent_top": body_indent_counter.most_common(3),
        "table_borders_top": tbl_border_patterns.most_common(4),
        "table_fonts_top": tbl_font_counter.most_common(4),
        "table_header_shading_top": tbl_shading_counter.most_common(4),
        "table_row_height_top": tbl_height_counter.most_common(4),
    }


def main() -> None:
    targets = [
        CORPUS_PRE / "示例化工A--预评（备案稿7-31）.docx",
        CORPUS_PRE / "示例胶粘剂D--职业卫生预评（备案稿）0510.docx",
        CORPUS_PRE / "示例自动化制造有限公司  新建项目 职业卫生预评（备案稿）.docx",
        CORPUS_PRE / "1、示例新能源E（银河基地）职业卫生预评（备案稿）0818.docx",
        CORPUS_STATUS / "示例化工A（常熟）--职业病危害现状评价报告.docx",
        GEN_DOCX,
    ]
    report = {}
    for t in targets:
        if t.exists():
            report[t.name] = inspect_docx_format(t)
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved format profile to {OUT_JSON}")
    for name, info in report.items():
        print(f"\n=== {name} ===")
        print("  sections:", info["section_breaks_count"], "landscape:", info["has_landscape_sections"])
        print("  sec[0]:", info["sections_sample"][0])
        if len(info["sections_sample"]) > 1:
            print("  sec[1]:", info["sections_sample"][1])
        print("  body_font:", info["body_font_top"])
        print("  body_spacing:", info["body_spacing_top"])
        print("  body_indent:", info["body_indent_top"])
        print("  tbl_borders:", info["table_borders_top"][:2])
        print("  tbl_fonts:", info["table_fonts_top"][:3])
        print("  tbl_shading:", info["table_header_shading_top"])


if __name__ == "__main__":
    main()
