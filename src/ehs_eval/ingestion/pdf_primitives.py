"""PDF 结构化解析与文件指纹登记原语（基于 PyMuPDF 与 pdfplumber，页码精确从 1 起算）。"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import pdfplumber
import pymupdf

from ehs_eval.domain.provenance import CollectionCategory, SourceDocumentManifest


@dataclass
class PdfPageText:
    page_num: int  # 1-based
    text: str


@dataclass
class PdfExtractedTable:
    page_num: int  # 1-based
    table_index_on_page: int
    rows: list[list[str]]


def build_doc_manifest(
    file_path: Path,
    doc_id: str,
    category: CollectionCategory,
    summary: str | None = None,
) -> SourceDocumentManifest:
    """计算原始资料文件的 SHA-256 指纹并检测页数与文本层状态。"""
    sha = hashlib.sha256(file_path.read_bytes()).hexdigest()
    size = file_path.stat().st_size
    pages: int | None = None
    has_text = True

    if file_path.suffix.lower() == ".pdf":
        with pymupdf.open(file_path) as doc:
            pages = len(doc)
            sample_n = min(pages, 15)
            non_empty = sum(1 for i in range(sample_n) if len(doc[i].get_text().strip()) > 25)
            has_text = non_empty > 0

    return SourceDocumentManifest(
        doc_id=doc_id,
        file_name=file_path.name,
        category=category,
        sha256=sha,
        size_bytes=size,
        page_count=pages,
        has_text_layer=has_text,
        extracted_summary=summary,
    )


def extract_pdf_pages(pdf_path: Path) -> list[PdfPageText]:
    """提取 PDF 全部页面文本（1-based 页码）。"""
    out: list[PdfPageText] = []
    with pymupdf.open(pdf_path) as doc:
        for idx, page in enumerate(doc):
            out.append(PdfPageText(page_num=idx + 1, text=page.get_text()))
    return out


def extract_pdf_tables_in_range(
    pdf_path: Path,
    start_page: int = 1,
    end_page: int | None = None,
) -> list[PdfExtractedTable]:
    """提取指定页码区间（1-based 闭区间）内的全部表格。"""
    results: list[PdfExtractedTable] = []
    with pdfplumber.open(pdf_path) as pdf:
        last = min(len(pdf.pages), end_page or len(pdf.pages))
        for pno in range(max(1, start_page), last + 1):
            raw_tables = pdf.pages[pno - 1].extract_tables() or []
            for ti, tb in enumerate(raw_tables):
                cleaned_rows = [
                    [re.sub(r"\s+", " ", (cell or "")).strip() for cell in row]
                    for row in tb
                    if row and any((c or "").strip() for c in row)
                ]
                if cleaned_rows:
                    results.append(PdfExtractedTable(page_num=pno, table_index_on_page=ti, rows=cleaned_rows))
    return results
