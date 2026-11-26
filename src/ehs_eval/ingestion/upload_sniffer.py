"""任意命名企业收资文件智能嗅探、安全解包与多源冲突/低置信度检测器 (`upload_sniffer.py`)。

支持：
1. `.zip` 安全解包（防 Zip-Slip 路径穿越、过滤 `__MACOSX` 与隐藏文件）。
2. 基于内容特征的文档嗅探（PDF 文本层/页数/关键词、DOCX 段落与表头、XLSX 物料/设备/岗位台账）。
3. 规范化暂存并委托 `RawProjectPackIngestor` 构建 `CanonicalProjectGraph`，合并 `.xlsx` 独立台账。
4. 跨文档多源冲突检测（总投资、注册资本、定员守恒等）与低置信度/OCR 核验项生成。
"""
from __future__ import annotations

import csv
import hashlib
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import openpyxl
import pymupdf
from pydantic import BaseModel

from ehs_eval.domain import (
    BuildingFacility,
    CanonicalProjectGraph,
    CollectionCategory,
    EquipmentAsset,
    EvaluationUnit,
    ExtractorKind,
    MaterialItem,
    PhysicalState,
    SourceDocumentManifest,
    SourceRef,
    TracedValue,
    WorkforcePost,
)
from ehs_eval.ingestion.docx_primitives import parse_docx_structure
from ehs_eval.ingestion.pdf_primitives import extract_pdf_pages
from ehs_eval.ingestion.raw_pack_ingestor import RawProjectPackIngestor
from ehs_eval.ingestion.vision_extractor import (
    SUPPORTED_IMAGE_SUFFIXES,
    VisionDiagramResult,
    extract_diagram_with_vision,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.llm.client import LLMClient
from ehs_eval.web.schemas import (
    LowConfidenceCheckItem,
    SniffedFileSummary,
    SourceConflictCandidate,
    SourceConflictItem,
)

_REG_CAP_RE = re.compile(r"注册(?:资本|资金)[为：:\s]*([\d,.]+)\s*(万(?:美元|元|人民币)|亿元)")
_TOTAL_INV_RE = re.compile(r"(?:总投资|项目总投资)[为：:\s]*([\d,.]+)\s*(万元|亿元)")
MAX_ZIP_EXTRACT_BYTES = 150 * 1024 * 1024  # 150 MiB total extracted cap
_ZIP_CHUNK_SIZE = 65536
_SUMMARY_ROW_TOKENS = ("合计", "总计", "小计", "汇总")


def _safe_float(val: object) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"[-+]?\d+(?:\.\d+)?", str(val).replace(",", ""))
    return float(m.group(0)) if m else None


def _safe_int(val: object) -> int | None:
    f = _safe_float(val)
    return int(round(f)) if f is not None else None


def _is_summary_row(name: str, row: tuple | list) -> bool:
    """识别并跳过台账中的合计/总计/小计/汇总行。"""
    candidates = [name]
    if row and row[0] is not None:
        candidates.append(str(row[0]).strip())
    for c in candidates:
        if not c:
            continue
        compact = re.sub(r"\s+", "", c)
        if len(compact) <= 16 and any(tok in compact for tok in _SUMMARY_ROW_TOKENS):
            return True
    return False


def _unit_scale_to_tons(text: object) -> float | None:
    """识别质量单位并返回折算为吨 (t) 的乘数；无法判定则返回 None。"""
    if text is None:
        return None
    low = str(text).lower().replace(" ", "")
    if not low:
        return None
    if "万吨" in low or "万t" in low:
        return 10000.0
    if "kg" in low or "千克" in low or "公斤" in low:
        return 0.001
    if re.search(r"(?:^|[^a-z])t(?:/a|/年|$|[^a-z])", low) or "吨" in low:
        return 1.0
    return None


def _parse_mass_in_tons(
    cell_val: object, header_text: str, unit_val: object = None
) -> float | None:
    """解析物料用量/储量并统一折算至吨 (t / t/a)。"""
    num = _safe_float(cell_val)
    if num is None:
        return None
    scale = (
        _unit_scale_to_tons(cell_val)
        or _unit_scale_to_tons(unit_val)
        or _unit_scale_to_tons(header_text)
        or 1.0
    )
    if scale == 0.001:
        return round(num / 1000.0, 6)
    if scale == 10000.0:
        return round(num * 10000.0, 6)
    return num


def _rewrite_source_ref_doc_names(obj: object, staged_to_orig: dict[str, str]) -> None:
    """将底座内所有 SourceRef.doc_name 中的暂存文件名还原为原始上传文件名。"""
    if not staged_to_orig:
        return
    if isinstance(obj, SourceRef):
        if obj.doc_name in staged_to_orig:
            obj.doc_name = staged_to_orig[obj.doc_name]
        return
    if isinstance(obj, BaseModel):
        for fname in type(obj).model_fields:
            _rewrite_source_ref_doc_names(getattr(obj, fname), staged_to_orig)
    elif isinstance(obj, list):
        for item in obj:
            _rewrite_source_ref_doc_names(item, staged_to_orig)
    elif isinstance(obj, dict):
        for val in obj.values():
            _rewrite_source_ref_doc_names(val, staged_to_orig)


def _map_state(raw: object) -> PhysicalState:
    s = str(raw or "")
    if "气" in s:
        return PhysicalState.GAS
    if "液" in s or "水" in s or "油" in s:
        return PhysicalState.LIQUID
    if "粉" in s or "颗" in s:
        return PhysicalState.SOLID_POWDER
    if "膏" in s or "浆" in s:
        return PhysicalState.PASTE_SLURRY
    if "固" in s or "片" in s or "块" in s:
        return PhysicalState.SOLID_BULK
    return PhysicalState.UNKNOWN


@dataclass
class IntakeResult:
    """企业任意上传文件收资与嗅探结果。"""

    graph: CanonicalProjectGraph
    sniffed_files: list[SniffedFileSummary] = field(default_factory=list)
    conflicts: list[SourceConflictItem] = field(default_factory=list)
    ocr_checks: list[LowConfidenceCheckItem] = field(default_factory=list)


class FlexibleUploadIngestor:
    """支持任意文件名、ZIP 解包与 XLSX 台账融合的企业收资入口。"""

    def __init__(self, kb: StandardsRepository) -> None:
        self.kb = kb

    def _unpack_zip(self, zip_path: Path, unpack_root: Path) -> list[Path]:
        """安全解包 .zip：防 Zip-Slip 路径穿越、强制 150MB 总字节上限、兼容 Windows GB18030 文件名。"""
        extracted: list[Path] = []
        unpack_root.mkdir(parents=True, exist_ok=True)
        resolved_root = unpack_root.resolve()

        # 探测是否存在未设 UTF-8 标志位 (0x800) 且含非 UTF-8 字节的条目（典型 Windows GB18030 ZIP）
        use_gb18030 = False
        with zipfile.ZipFile(zip_path, "r") as probe_zf:
            for info in probe_zf.infolist():
                if (info.flag_bits & 0x800) == 0:
                    try:
                        info.filename.encode("cp437").decode("utf-8")
                    except (UnicodeEncodeError, UnicodeDecodeError):
                        use_gb18030 = True
                        break

        zip_kwargs = {"metadata_encoding": "gb18030"} if use_gb18030 else {}
        total_extracted_bytes = 0

        with zipfile.ZipFile(zip_path, "r", **zip_kwargs) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                raw_name = info.filename.replace("\\", "/")
                parts = Path(raw_name).parts
                if (
                    any(p == ".." for p in parts)
                    or raw_name.startswith("/")
                    or (parts and re.match(r"^[A-Za-z]:", parts[0]))
                ):
                    raise ValueError(f"检测到不安全的压缩包路径 (Zip-Slip): {info.filename}")
                if "__MACOSX" in parts or any(p.startswith(".") for p in parts):
                    continue

                target = (resolved_root / raw_name).resolve()
                if not target.is_relative_to(resolved_root):
                    raise ValueError(f"检测到压缩包路径逃逸 (Zip-Slip): {info.filename}")

                if info.file_size > MAX_ZIP_EXTRACT_BYTES or (
                    total_extracted_bytes + info.file_size > MAX_ZIP_EXTRACT_BYTES
                ):
                    raise ValueError(
                        f"压缩包解压总大小超过上限 ({MAX_ZIP_EXTRACT_BYTES // (1024 * 1024)} MB): {info.filename}"
                    )

                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with zf.open(info, "r") as src, open(target, "wb") as dst:
                        while True:
                            chunk = src.read(_ZIP_CHUNK_SIZE)
                            if not chunk:
                                break
                            total_extracted_bytes += len(chunk)
                            if total_extracted_bytes > MAX_ZIP_EXTRACT_BYTES:
                                raise ValueError(
                                    f"压缩包实际解压字节超过上限 ({MAX_ZIP_EXTRACT_BYTES // (1024 * 1024)} MB): {info.filename}"
                                )
                            dst.write(chunk)
                except ValueError:
                    if target.exists():
                        target.unlink(missing_ok=True)
                    raise
                extracted.append(target)
        return extracted

    def _sniff_pdf(
        self, pdf_path: Path, license_counter: int
    ) -> tuple[CollectionCategory, str, str, bool, int, str | None]:
        """基于前10页文本密度与内容特征嗅探 PDF 类别。"""
        with pymupdf.open(pdf_path) as doc:
            page_count = len(doc)

        pages = extract_pdf_pages(pdf_path)[:10]
        non_empty = sum(1 for p in pages if len(p.text.strip()) > 25)
        has_text_layer = non_empty > 0
        sample_text = "\n".join(p.text for p in pages)
        fname = pdf_path.name

        if "备案证号" in sample_text or "投资项目备案" in sample_text:
            return (
                CollectionCategory.C01_APPROVAL_LICENSE,
                "投资项目备案证",
                "01_备案证.pdf",
                has_text_layer,
                page_count,
                None,
            )

        if (
            "统一社会信用代码" in sample_text
            or "营业执照" in sample_text
            or (not has_text_layer and page_count <= 2 and ("执照" in fname or "license" in fname.lower() or page_count == 1))
        ):
            note = "纯图像扫描件，待Gate1核验" if not has_text_layer else None
            return (
                CollectionCategory.C01_APPROVAL_LICENSE,
                "营业执照",
                f"02_营业执照_{license_counter}.pdf",
                has_text_layer,
                page_count,
                note,
            )

        if any(k in sample_text for k in ("可行性研究", "项目申请报告", "工程技术方案", "扩产前后")):
            return (
                CollectionCategory.C02_FEASIBILITY_OVERVIEW,
                "项目申请报告/可行性研究报告",
                "03_可研报告.pdf",
                has_text_layer,
                page_count,
                None,
            )

        if any(k in sample_text for k in ("职业健康检查总结", "检出疑似职业病", "职业禁忌证", "实检人数")):
            return (
                CollectionCategory.C18_HEALTH_SURVEILLANCE,
                "职业健康检查总结报告",
                "06_体检总结.pdf",
                has_text_layer,
                page_count,
                None,
            )

        if any(k in sample_text for k in ("检测报告", "CTWA", "LEX,8h")) or (
            not has_text_layer and page_count > 2 and "检测" in fname
        ):
            note = "多页检测扫描件，待Gate1核验" if not has_text_layer else None
            return (
                CollectionCategory.C17_MONITORING_REPORT,
                "职业卫生检测报告",
                "05_检测报告.pdf",
                has_text_layer,
                page_count,
                note,
            )

        return (
            CollectionCategory.C19_OTHER_TECH_DOCS,
            "其他技术资料",
            f"19_{pdf_path.name}",
            has_text_layer,
            page_count,
            "未命中明确内容特征，归类为其他技术资料",
        )

    def _sniff_docx(self, docx_path: Path) -> tuple[CollectionCategory, str, str, int, str | None]:
        """基于前40段与表头嗅探 DOCX 类别。"""
        paragraphs, tables, _ = parse_docx_structure(docx_path)
        sample_paras = "\n".join(paragraphs[:40])
        table_headers = " ".join(" ".join(t.headers) + " " + t.caption for t in tables[:20])
        combined = sample_paras + "\n" + table_headers

        if "现状评价" in combined or any(
            k in table_headers for k in ("检测结果", "防护设施", "职业病危害因素")
        ):
            return (
                CollectionCategory.C03_EXISTING_PROJECT,
                "原有项目现状评价报告",
                "04_现状评价.docx",
                len(tables),
                None,
            )

        return (
            CollectionCategory.C19_OTHER_TECH_DOCS,
            "其他技术文档",
            f"19_{docx_path.name}",
            len(tables),
            "未命中现状评价特征，归类为其他技术文档",
        )

    def _parse_tabular_sheets(
        self,
        sheets: list[tuple[str, list[tuple]]],
        file_path: Path,
        doc_id: str,
    ) -> tuple[list[MaterialItem], list[EquipmentAsset], list[WorkforcePost]]:
        """解析表格化台账（XLSX/CSV）中的物料、设备与岗位定员，自动换算 kg/万t 并跳过合计行。"""
        materials: list[MaterialItem] = []
        equipment: list[EquipmentAsset] = []
        posts: list[WorkforcePost] = []

        for sheet_name, rows in sheets:
            if not rows:
                continue

            header_idx = 0
            headers: list[str] = []
            for idx, r in enumerate(rows[:5]):
                vals = [str(c).strip() if c is not None else "" for c in r]
                if sum(1 for v in vals if v) >= 2:
                    header_idx = idx
                    headers = vals
                    break
            if not headers:
                continue

            header_joined = " ".join(headers)
            data_rows = rows[header_idx + 1 :]

            # 1. 物料台账
            if any(k in header_joined for k in ("物料名称", "原辅料", "原料名称")) and any(
                k in header_joined for k in ("年用量", "消耗量", "用量")
            ):
                col_map = {h: i for i, h in enumerate(headers) if h}
                name_col = next((col_map[h] for h in col_map if any(k in h for k in ("物料名称", "原辅料", "原料名称"))), None)
                usage_col = next((col_map[h] for h in col_map if any(k in h for k in ("年用量", "消耗量", "用量"))), None)
                store_col = next((col_map[h] for h in col_map if "储量" in h), None)
                unit_col = next((col_map[h] for h in col_map if h == "单位" or "计量单位" in h), None)
                state_col = next((col_map[h] for h in col_map if "物态" in h or "状态" in h), None)
                cas_col = next((col_map[h] for h in col_map if "CAS" in h.upper()), None)
                usage_header = headers[usage_col] if usage_col is not None else ""
                store_header = headers[store_col] if store_col is not None else ""

                for r_idx, row in enumerate(data_rows, start=header_idx + 2):
                    if name_col is None or name_col >= len(row) or not row[name_col]:
                        continue
                    name = str(row[name_col]).strip()
                    if not name or _is_summary_row(name, row):
                        continue
                    src = SourceRef(
                        doc_id=doc_id,
                        doc_name=file_path.name,
                        category=CollectionCategory.C08_RAW_MATERIALS_MSDS,
                        section_or_clause=f"Sheet:{sheet_name}",
                        row_index=r_idx,
                        quote_snippet=name,
                        extractor=ExtractorKind.DOC_PARSER,
                    )
                    unit_val = row[unit_col] if unit_col is not None and unit_col < len(row) else None
                    usage_val = (
                        _parse_mass_in_tons(row[usage_col], usage_header, unit_val)
                        if usage_col is not None and usage_col < len(row)
                        else None
                    )
                    store_val = (
                        _parse_mass_in_tons(row[store_col], store_header, unit_val)
                        if store_col is not None and store_col < len(row)
                        else None
                    )
                    state_val = _map_state(row[state_col]) if state_col is not None and state_col < len(row) else PhysicalState.UNKNOWN
                    cas_val = [str(row[cas_col]).strip()] if cas_col is not None and cas_col < len(row) and row[cas_col] else []

                    materials.append(
                        MaterialItem(
                            material_id=f"XLSX_MAT_{len(materials)+1}",
                            name=name,
                            canonical_chemical_names=[name],
                            cas_numbers=cas_val,
                            physical_state=state_val,
                            annual_usage=TracedValue.verified(usage_val, src, unit="t/a") if usage_val is not None else TracedValue.pending(),
                            max_storage_amount=TracedValue.verified(store_val, src, unit="t") if store_val is not None else TracedValue.pending(),
                            sources=[src],
                        )
                    )

            # 2. 设备台账
            elif "设备名称" in header_joined and any(k in header_joined for k in ("规格", "型号", "数量")):
                col_map = {h: i for i, h in enumerate(headers) if h}
                name_col = next((col_map[h] for h in col_map if "设备名称" in h), None)
                spec_col = next((col_map[h] for h in col_map if any(k in h for k in ("规格", "型号"))), None)
                qty_col = next((col_map[h] for h in col_map if "数量" in h), None)
                tag_col = next((col_map[h] for h in col_map if "位号" in h), None)
                workshop_col = next((col_map[h] for h in col_map if any(k in h for k in ("车间", "单元", "工段", "部门"))), None)

                for r_idx, row in enumerate(data_rows, start=header_idx + 2):
                    if name_col is None or name_col >= len(row) or not row[name_col]:
                        continue
                    name = str(row[name_col]).strip()
                    if not name or _is_summary_row(name, row):
                        continue
                    src = SourceRef(
                        doc_id=doc_id,
                        doc_name=file_path.name,
                        category=CollectionCategory.C06_EQUIPMENT_LIST,
                        section_or_clause=f"Sheet:{sheet_name}",
                        row_index=r_idx,
                        quote_snippet=name,
                        extractor=ExtractorKind.DOC_PARSER,
                    )
                    qty_parsed = _safe_int(row[qty_col]) if qty_col is not None and qty_col < len(row) else None
                    equipment.append(
                        EquipmentAsset(
                            equipment_id=f"XLSX_EQ_{len(equipment)+1}",
                            workshop_or_line=(
                                str(row[workshop_col]).strip()
                                if workshop_col is not None and workshop_col < len(row) and row[workshop_col]
                                else sheet_name
                            ),
                            name=name,
                            specification=(
                                str(row[spec_col]).strip()
                                if spec_col is not None and spec_col < len(row) and row[spec_col]
                                else None
                            ),
                            quantity_total=qty_parsed if qty_parsed is not None and qty_parsed >= 0 else 1,
                            tag_no=(
                                str(row[tag_col]).strip()
                                if tag_col is not None and tag_col < len(row) and row[tag_col]
                                else None
                            ),
                            sources=[src],
                        )
                    )

            # 3. 岗位定员台账
            elif any(k in header_joined for k in ("岗位", "工种")) and any(k in header_joined for k in ("人数", "定员")):
                col_map = {h: i for i, h in enumerate(headers) if h}
                name_col = next((col_map[h] for h in col_map if any(k in h for k in ("岗位", "工种"))), None)
                cnt_col = next((col_map[h] for h in col_map if any(k in h for k in ("人数", "定员"))), None)
                shift_col = next((col_map[h] for h in col_map if "班制" in h), None)
                dept_col = next((col_map[h] for h in col_map if any(k in h for k in ("车间", "单元", "部门", "工段"))), None)

                for r_idx, row in enumerate(data_rows, start=header_idx + 2):
                    if name_col is None or name_col >= len(row) or not row[name_col]:
                        continue
                    name = str(row[name_col]).strip()
                    if not name or _is_summary_row(name, row):
                        continue
                    src = SourceRef(
                        doc_id=doc_id,
                        doc_name=file_path.name,
                        category=CollectionCategory.C10_WORKFORCE_SHIFTS,
                        section_or_clause=f"Sheet:{sheet_name}",
                        row_index=r_idx,
                        quote_snippet=name,
                        extractor=ExtractorKind.DOC_PARSER,
                    )
                    hc = _safe_int(row[cnt_col]) if cnt_col is not None and cnt_col < len(row) else 0
                    dept_val = (
                        str(row[dept_col]).strip()
                        if dept_col is not None and dept_col < len(row) and row[dept_col]
                        else sheet_name
                    )
                    posts.append(
                        WorkforcePost(
                            post_id=f"XLSX_POST_{len(posts)+1}",
                            unit_id="U01",
                            department_or_workshop=dept_val,
                            post_name=name,
                            headcount_total=hc or 0,
                            shift_name=str(row[shift_col]).strip() if shift_col is not None and shift_col < len(row) and row[shift_col] else None,
                            sources=[src],
                        )
                    )

        return materials, equipment, posts

    def _parse_xlsx(
        self, xlsx_path: Path
    ) -> tuple[list[MaterialItem], list[EquipmentAsset], list[WorkforcePost], int, str, str]:
        """解析独立 .xlsx 台账中的物料、设备与岗位定员。"""
        sha256_hex = hashlib.sha256(xlsx_path.read_bytes()).hexdigest()
        doc_id = f"xlsx_{sha256_hex[:8]}"
        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
        try:
            sheets = [(sn, list(wb[sn].iter_rows(values_only=True))) for sn in wb.sheetnames]
            sheet_count = len(wb.sheetnames)
        finally:
            wb.close()
        materials, equipment, posts = self._parse_tabular_sheets(sheets, xlsx_path, doc_id)
        return materials, equipment, posts, sheet_count, doc_id, sha256_hex

    def _parse_csv(
        self, csv_path: Path
    ) -> tuple[list[MaterialItem], list[EquipmentAsset], list[WorkforcePost], int, str, str]:
        """解析独立 .csv 台账（兼容 UTF-8-SIG 与 GB18030 编码）。"""
        raw_bytes = csv_path.read_bytes()
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
        doc_id = f"csv_{sha256_hex[:8]}"
        try:
            text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw_bytes.decode("gb18030", errors="replace")
        rows = [tuple(r) for r in csv.reader(text.splitlines())]
        materials, equipment, posts = self._parse_tabular_sheets([(csv_path.stem, rows)], csv_path, doc_id)
        return materials, equipment, posts, 1, doc_id, sha256_hex

    def _detect_conflicts_and_ocr(
        self,
        graph: CanonicalProjectGraph,
        staged_map: dict[str, Path],
        sniffed_files: list[SniffedFileSummary],
        staged_to_orig: dict[str, str] | None = None,
        vision_results_by_file: dict[str, VisionDiagramResult] | None = None,
    ) -> tuple[list[SourceConflictItem], list[LowConfidenceCheckItem]]:
        """跨文档冲突检测与低置信度/OCR/多模态识图核验项生成。"""
        conflicts: list[SourceConflictItem] = []
        ocr_checks: list[LowConfidenceCheckItem] = []
        name_map = staged_to_orig or {}
        vision_map = vision_results_by_file or {}

        # 1. 注册资本跨文档核对 (03可研 vs 04现状评价)
        reg_candidates: list[SourceConflictCandidate] = []
        for key, path in staged_map.items():
            display_name = name_map.get(key, path.name)
            if key.startswith("03_") and path.suffix.lower() == ".pdf":
                for p in extract_pdf_pages(path)[:15]:
                    m = _REG_CAP_RE.search(p.text)
                    if m:
                        reg_candidates.append(
                            SourceConflictCandidate(
                                value=f"{m.group(1)}{m.group(2)}",
                                display_text=f"{m.group(1)} {m.group(2)}",
                                source_doc=display_name,
                                page_or_loc=f"第{p.page_num}页",
                                quote_snippet=m.group(0),
                            )
                        )
                        break
            elif key.startswith("04_") and path.suffix.lower() == ".docx":
                paras, _, _ = parse_docx_structure(path)
                for idx, para in enumerate(paras[:80], start=1):
                    m = _REG_CAP_RE.search(para)
                    if m:
                        reg_candidates.append(
                            SourceConflictCandidate(
                                value=f"{m.group(1)}{m.group(2)}",
                                display_text=f"{m.group(1)} {m.group(2)}",
                                source_doc=display_name,
                                page_or_loc=f"第{idx}段",
                                quote_snippet=m.group(0),
                            )
                        )
                        break

        if len(reg_candidates) >= 2 and len({c.value for c in reg_candidates}) > 1:
            conflicts.append(
                SourceConflictItem(
                    conflict_id="CONFLICT_REGISTERED_CAPITAL",
                    field_path="enterprise.registered_capital",
                    label="注册资本跨文档不一致",
                    candidates=reg_candidates,
                )
            )

        # 2. 总投资跨文档核对 (01备案证 vs 03可研)
        inv_candidates: list[SourceConflictCandidate] = []
        for key, path in staged_map.items():
            display_name = name_map.get(key, path.name)
            if (key.startswith("01_") or key.startswith("03_")) and path.suffix.lower() == ".pdf":
                for p in extract_pdf_pages(path)[:10]:
                    m = _TOTAL_INV_RE.search(p.text)
                    if m:
                        inv_candidates.append(
                            SourceConflictCandidate(
                                value=f"{m.group(1)}{m.group(2)}",
                                display_text=f"{m.group(1)} {m.group(2)}",
                                source_doc=display_name,
                                page_or_loc=f"第{p.page_num}页",
                                quote_snippet=m.group(0),
                            )
                        )
                        break
        if len(inv_candidates) >= 2 and len({c.value for c in inv_candidates}) > 1:
            conflicts.append(
                SourceConflictItem(
                    conflict_id="CONFLICT_TOTAL_INVESTMENT",
                    field_path="total_investment_wan",
                    label="项目总投资跨文档不一致",
                    candidates=inv_candidates,
                )
            )

        # 3. 定员守恒核对
        if graph.project_headcount_total.is_present and graph.workforce_posts:
            declared = graph.project_headcount_total.value
            summed = sum(p.headcount_total for p in graph.workforce_posts)
            if declared is not None and summed > 0 and declared != summed:
                conflicts.append(
                    SourceConflictItem(
                        conflict_id="CONFLICT_HEADCOUNT_SUM",
                        field_path="project_headcount_total",
                        label="总定员与各岗位定员加和不一致",
                        candidates=[
                            SourceConflictCandidate(
                                value=declared,
                                display_text=f"声明总定员 {declared} 人",
                                source_doc="项目概况",
                            ),
                            SourceConflictCandidate(
                                value=summed,
                                display_text=f"岗位台账加和 {summed} 人",
                                source_doc="岗位定员表",
                            ),
                        ],
                    )
                )

        # 4. 低置信度 / OCR / 多模态识图核验项
        for sf in sniffed_files:
            if not sf.has_text_layer:
                vres = vision_map.get(sf.file_name)
                has_rich_vision = bool(
                    vres
                    and (
                        vres.dominant_wind
                        or vres.spatial_zones
                        or vres.measured_spacings
                        or vres.enterprise_fields
                    )
                )
                if has_rich_vision and vres is not None:
                    summary_txt = self._format_vision_confidence_note(vres)
                    ocr_checks.append(
                        LowConfidenceCheckItem(
                            check_id=f"VISION_{sf.file_name}",
                            field_path="source_documents",
                            label=f"多模态识图核验 ({sf.detected_label})",
                            current_value=summary_txt,
                            source_doc=sf.file_name,
                            reason=(
                                f"已通过多模态视觉模型提取关键工程/证照信息（置信度 {vres.confidence:.0%}），"
                                "请在闸口①结合原图确认或修订"
                            ),
                        )
                    )
                else:
                    ocr_checks.append(
                        LowConfidenceCheckItem(
                            check_id=f"OCR_{sf.file_name}",
                            field_path="source_documents",
                            label=f"纯图像扫描件核验 ({sf.detected_label})",
                            current_value=sf.confidence_note or "待人工/OCR确认",
                            source_doc=sf.file_name,
                            reason="文件无内嵌文本层，需人工或 OCR 核对关键字段",
                        )
                    )

        if any("万美元" in str(c.value) for c in reg_candidates):
            ocr_checks.append(
                LowConfidenceCheckItem(
                    check_id="CURRENCY_USD_WAN",
                    field_path="enterprise.registered_capital",
                    label="外币注册资本单位确认",
                    current_value=reg_candidates[0].display_text,
                    unit="万美元",
                    source_doc=reg_candidates[0].source_doc,
                    reason="检测到外币单位（万美元），请确认是否需折算人民币",
                )
            )

        return conflicts, ocr_checks

    @staticmethod
    def _allocate_staged_name(base_name: str, used_names: set[str]) -> str:
        """若同一嗅探类别命中多个文件，自动追加 `_{idx}` 后缀避免暂存目录覆盖。"""
        if base_name not in used_names:
            used_names.add(base_name)
            return base_name
        p = Path(base_name)
        idx = 2
        while True:
            cand = f"{p.stem}_{idx}{p.suffix}"
            if cand not in used_names:
                used_names.add(cand)
                return cand
            idx += 1

    @staticmethod
    def _resolve_unit_id(
        graph: CanonicalProjectGraph,
        hint_name: str | None,
        fallback_sources: list[SourceRef],
    ) -> str:
        """将台账岗位/设备映射至已有评价单元，若无评价单元则自动创建以免 audit_integrity 报 ORPHAN。"""
        if graph.evaluation_units:
            if hint_name:
                for u in graph.evaluation_units:
                    if u.unit_id == hint_name or u.name == hint_name or hint_name in u.name or u.name in hint_name:
                        return u.unit_id
            in_scope = next((u for u in graph.evaluation_units if u.is_in_scope), None)
            return (in_scope or graph.evaluation_units[0]).unit_id

        unit = EvaluationUnit(
            unit_id="U01",
            seq_no=1,
            name=hint_name or "主体生产单元",
            unit_category="主体生产单元",
            is_in_scope=True,
            sources=fallback_sources[:1],
        )
        graph.evaluation_units.append(unit)
        return unit.unit_id

    @staticmethod
    def _classify_image_file(
        img_path: Path, vision: VisionDiagramResult | None
    ) -> tuple[CollectionCategory, str]:
        fname = img_path.name
        low = fname.lower()
        kind = vision.diagram_kind if vision else ""
        if (
            kind == "business_license"
            or any(k in fname for k in ("营业执照", "执照", "备案"))
            or "license" in low
        ):
            return CollectionCategory.C01_APPROVAL_LICENSE, "营业执照/证照扫描图"
        if kind == "process_flow" or any(k in fname for k in ("工艺", "流程")):
            return CollectionCategory.C07_PROCESS_DESCRIPTION, "工艺流程图扫描件"
        return CollectionCategory.C05_SITE_LAYOUT_BUILDINGS, "总平面及车间布置图"

    @staticmethod
    def _format_vision_confidence_note(vision: VisionDiagramResult) -> str:
        parts: list[str] = []
        if vision.dominant_wind:
            parts.append(f"主导风向{vision.dominant_wind.strip()}")
        if vision.spatial_zones:
            parts.append(f"识别分区 {len(vision.spatial_zones)} 处")
        if vision.measured_spacings:
            parts.append(f"间距标注 {len(vision.measured_spacings)} 项")
        if vision.enterprise_fields:
            parts.append(f"工商字段 {len(vision.enterprise_fields)} 项")
        if parts:
            return f"多模态识图：{'；'.join(parts)}"
        if vision.summary_prose:
            return f"多模态识图：{vision.summary_prose[:64]}"
        return "纯图像扫描件，待Gate1核验"

    @staticmethod
    def _infer_functional_zone(zone_name: str) -> str:
        if any(k in zone_name for k in ("办公", "研发", "行政", "食堂", "宿舍", "门卫")):
            return "行政办公区"
        if any(k in zone_name for k in ("罐区", "仓库", "储罐", "堆场", "仓储", "危废")):
            return "仓储罐区"
        if any(k in zone_name for k in ("公辅", "变电", "配电", "空压", "锅炉", "污水", "RTO", "废气", "消防", "水泵")):
            return "公辅区"
        return "生产区"

    def _merge_vision_result_into_graph(
        self,
        graph: CanonicalProjectGraph,
        *,
        file_name: str,
        doc_id: str,
        category: CollectionCategory,
        vision: VisionDiagramResult,
    ) -> None:
        """将多模态识图结果按『仅补空不覆盖』原则带溯源凭证合并至底座图谱。"""
        quote_parts: list[str] = []
        if vision.title:
            quote_parts.append(f"图名：{vision.title}")
        if vision.dominant_wind:
            quote_parts.append(f"主导风向：{vision.dominant_wind}")
        if vision.spatial_zones:
            quote_parts.append(f"分区：{'、'.join(vision.spatial_zones[:8])}")
        if vision.measured_spacings:
            quote_parts.append(f"间距：{'；'.join(vision.measured_spacings[:6])}")
        if vision.summary_prose:
            quote_parts.append(vision.summary_prose)
        quote_snippet = "；".join(quote_parts)[:480] or f"多模态识图解析《{file_name}》"

        sref = SourceRef(
            doc_id=doc_id,
            doc_name=file_name,
            category=category,
            page=1,
            quote_snippet=quote_snippet,
            extractor=ExtractorKind.VISION_OCR,
        )

        # 1. 主导风向与厂区四至/总图空间信息 -> site_env & buildings
        if vision.dominant_wind and not graph.site_env.dominant_wind_direction.is_present:
            graph.site_env.dominant_wind_direction = TracedValue.verified(
                vision.dominant_wind.strip(), sref
            )

        if vision.spatial_zones or vision.measured_spacings or vision.summary_prose:
            if not any(s.doc_id == doc_id for s in graph.site_env.sources):
                graph.site_env.sources.append(sref)

            # 从间距/周边标注中提取四至方位（若对应方位尚为空）
            for item in [*vision.measured_spacings, vision.summary_prose]:
                if not item:
                    continue
                item_clean = item.strip()
                for prefixes, attr in (
                    (("东侧", "东临", "东邻", "东面"), "east_adjacent"),
                    (("南侧", "南临", "南邻", "南面"), "south_adjacent"),
                    (("西侧", "西临", "西邻", "西面"), "west_adjacent"),
                    (("北侧", "北临", "北邻", "北面"), "north_adjacent"),
                ):
                    if getattr(graph.site_env, attr) is not None:
                        continue
                    for pfx in prefixes:
                        if pfx in item_clean:
                            # 若方位词前紧跟厂内单体建筑（如『生产车间南侧为罐区』），属于内部相对方位而非厂界四至
                            head_before = item_clean.split(pfx, 1)[0].strip()
                            if head_before and any(
                                b_kw in head_before for b_kw in ("车间", "厂房", "仓库", "办公楼", "罐区", "锅炉")
                            ) and not any(s_kw in head_before for s_kw in ("厂区", "厂界", "厂址", "地块", "项目")):
                                continue
                            setattr(graph.site_env, attr, item_clean[:120])
                            break

            # 将多模态识图提取的实测间距与相对空间方位合并进 site_env.spatial_layout_notes
            for sp in vision.measured_spacings:
                sp_clean = sp.strip()
                if sp_clean and sp_clean not in graph.site_env.spatial_layout_notes:
                    graph.site_env.spatial_layout_notes.append(sp_clean[:180])
            if (
                vision.summary_prose
                and vision.diagram_kind in ("site_layout", "equipment_layout", "wind_rose")
                and any(k in vision.summary_prose for k in ("风向", "上风", "下风", "间距", "位于", "分区"))
            ):
                sp_sum = vision.summary_prose.strip()[:180]
                if sp_sum and sp_sum not in graph.site_env.spatial_layout_notes:
                    graph.site_env.spatial_layout_notes.append(sp_sum)

            layout_bits: list[str] = []
            if vision.spatial_zones:
                layout_bits.append(f"总图功能分区：{'、'.join(vision.spatial_zones)}")
            if vision.measured_spacings:
                layout_bits.append(f"关键间距与方位：{'；'.join(vision.measured_spacings)}")
            if vision.summary_prose and not layout_bits:
                layout_bits.append(vision.summary_prose)
            if layout_bits and not graph.site_env.sensitive_targets_500m:
                graph.site_env.sensitive_targets_500m = "；".join(layout_bits)[:420]

            existing_bld_names = {b.name.strip() for b in graph.buildings if b.name}
            spacing_summary = "；".join(vision.measured_spacings[:4]) if vision.measured_spacings else None
            for zone in vision.spatial_zones:
                z_clean = zone.strip()
                if not z_clean or z_clean in existing_bld_names:
                    continue
                graph.buildings.append(
                    BuildingFacility(
                        building_id=f"VIS_BLD_{len(graph.buildings) + 1}",
                        name=z_clean,
                        functional_zone=self._infer_functional_zone(z_clean),
                        layout_by_floor=spacing_summary or (vision.summary_prose[:120] or None),
                        sources=[sref],
                    )
                )
                existing_bld_names.add(z_clean)

        # 2. 营业执照/证照工商字段 -> enterprise（仅补 pending 字段）
        if vision.enterprise_fields:
            ent_alias_map: dict[str, str] = {
                "company_name": "company_name",
                "企业名称": "company_name",
                "名称": "company_name",
                "unified_social_credit_code": "unified_social_credit_code",
                "统一社会信用代码": "unified_social_credit_code",
                "信用代码": "unified_social_credit_code",
                "legal_representative": "legal_representative",
                "法定代表人": "legal_representative",
                "registered_capital": "registered_capital",
                "注册资本": "registered_capital",
                "注册资金": "registered_capital",
                "registered_address": "registered_address",
                "住所": "registered_address",
                "注册地址": "registered_address",
                "plant_location": "plant_location",
                "建设地点": "plant_location",
                "生产地址": "plant_location",
                "厂址": "plant_location",
                "founded_date": "founded_date",
                "成立日期": "founded_date",
                "industry_name": "industry_name",
                "行业名称": "industry_name",
                "industry_code": "industry_code",
                "行业代码": "industry_code",
            }
            for raw_k, raw_v in vision.enterprise_fields.items():
                val_str = str(raw_v or "").strip()
                if not val_str:
                    continue
                target_attr = ent_alias_map.get(raw_k.strip()) or ent_alias_map.get(raw_k.strip().lower())
                if not target_attr or not hasattr(graph.enterprise, target_attr):
                    continue
                cur_tv = getattr(graph.enterprise, target_attr)
                if isinstance(cur_tv, TracedValue) and not cur_tv.is_present:
                    field_ref = SourceRef(
                        doc_id=doc_id,
                        doc_name=file_name,
                        category=category,
                        page=1,
                        quote_snippet=f"{raw_k}: {val_str}"[:480],
                        extractor=ExtractorKind.VISION_OCR,
                    )
                    setattr(graph.enterprise, target_attr, TracedValue.verified(val_str, field_ref))

    def ingest_uploaded_files(
        self,
        source_files: list[Path],
        staging_dir: Path,
        project_id: str,
        project_title_hint: str | None = None,
        *,
        vision_client: LLMClient | None = None,
    ) -> IntakeResult:
        """解包、嗅探、暂存、多模态识图并解析任意命名的企业上传文件。"""
        staging_dir.mkdir(parents=True, exist_ok=True)
        unpacked_dir = staging_dir / "unpacked"
        staged_pack_dir = staging_dir / "pack"
        staged_pack_dir.mkdir(parents=True, exist_ok=True)

        expanded_files: list[Path] = []
        for f in source_files:
            if f.suffix.lower() == ".zip":
                expanded_files.extend(self._unpack_zip(f, unpacked_dir))
            else:
                expanded_files.append(f)

        sniffed_files: list[SniffedFileSummary] = []
        staged_map: dict[str, Path] = {}
        staged_to_orig: dict[str, str] = {}
        staged_meta: dict[str, tuple[Path, CollectionCategory, str, bool, int]] = {}
        used_staged_names: set[str] = set()
        xlsx_materials: list[MaterialItem] = []
        xlsx_equipment: list[EquipmentAsset] = []
        xlsx_posts: list[WorkforcePost] = []
        tabular_manifests: list[SourceDocumentManifest] = []
        image_manifests: list[SourceDocumentManifest] = []
        vision_items: list[tuple[str, str, CollectionCategory, VisionDiagramResult]] = []
        vision_results_by_file: dict[str, VisionDiagramResult] = {}
        license_counter = 1

        for f in expanded_files:
            suf = f.suffix.lower()
            if suf == ".pdf":
                cat, label, raw_staged_name, has_text, pages, note = self._sniff_pdf(f, license_counter)
                if raw_staged_name.startswith("02_"):
                    license_counter += 1
                staged_name = self._allocate_staged_name(raw_staged_name, used_staged_names)
                dst = staged_pack_dir / staged_name
                shutil.copy2(f, dst)
                staged_map[staged_name] = dst
                staged_to_orig[staged_name] = f.name

                if not has_text:
                    vres = extract_diagram_with_vision(f, llm_client=vision_client)
                    if vres is not None:
                        vision_results_by_file[f.name] = vres
                        if cat == CollectionCategory.C19_OTHER_TECH_DOCS:
                            if vres.diagram_kind in ("site_layout", "equipment_layout", "wind_rose"):
                                cat = CollectionCategory.C05_SITE_LAYOUT_BUILDINGS
                                label = "总平面及车间布置图（扫描件）"
                            elif vres.diagram_kind == "business_license":
                                cat = CollectionCategory.C01_APPROVAL_LICENSE
                                label = "营业执照（扫描件）"
                            elif vres.diagram_kind == "process_flow":
                                cat = CollectionCategory.C07_PROCESS_DESCRIPTION
                                label = "工艺流程图（扫描件）"
                        has_rich = bool(
                            vres.dominant_wind
                            or vres.spatial_zones
                            or vres.measured_spacings
                            or vres.enterprise_fields
                        )
                        if has_rich:
                            note = self._format_vision_confidence_note(vres)
                        sha_hex = hashlib.sha256(dst.read_bytes()).hexdigest()
                        vision_items.append((f.name, f"vis_{sha_hex[:8]}", cat, vres))

                staged_meta[staged_name] = (dst, cat, label, has_text, pages)
                sniffed_files.append(
                    SniffedFileSummary(
                        file_name=f.name,
                        detected_category=cat.value,
                        detected_label=label,
                        has_text_layer=has_text,
                        page_or_sheet_count=pages,
                        confidence_note=note,
                    )
                )
            elif suf in SUPPORTED_IMAGE_SUFFIXES:
                vres = extract_diagram_with_vision(f, llm_client=vision_client)
                cat, label = self._classify_image_file(f, vres)
                raw_bytes = f.read_bytes()
                sha_hex = hashlib.sha256(raw_bytes).hexdigest()
                doc_id = f"img_{sha_hex[:8]}"
                note = (
                    self._format_vision_confidence_note(vres)
                    if vres is not None
                    else "工程图纸/扫描图像，待Gate1核验"
                )
                if vres is not None:
                    vision_results_by_file[f.name] = vres
                    vision_items.append((f.name, doc_id, cat, vres))
                image_manifests.append(
                    SourceDocumentManifest(
                        doc_id=doc_id,
                        file_name=f.name,
                        category=cat,
                        sha256=sha_hex,
                        size_bytes=len(raw_bytes),
                        page_count=1,
                        has_text_layer=False,
                        extracted_summary=note,
                    )
                )
                sniffed_files.append(
                    SniffedFileSummary(
                        file_name=f.name,
                        detected_category=cat.value,
                        detected_label=label,
                        has_text_layer=False,
                        page_or_sheet_count=1,
                        confidence_note=note,
                    )
                )
            elif suf == ".docx":
                cat, label, raw_staged_name, tables_cnt, note = self._sniff_docx(f)
                staged_name = self._allocate_staged_name(raw_staged_name, used_staged_names)
                dst = staged_pack_dir / staged_name
                shutil.copy2(f, dst)
                staged_map[staged_name] = dst
                staged_to_orig[staged_name] = f.name
                staged_meta[staged_name] = (dst, cat, label, True, tables_cnt)
                sniffed_files.append(
                    SniffedFileSummary(
                        file_name=f.name,
                        detected_category=cat.value,
                        detected_label=label,
                        has_text_layer=True,
                        page_or_sheet_count=tables_cnt,
                        confidence_note=note,
                    )
                )
            elif suf in (".xlsx", ".csv"):
                if suf == ".xlsx":
                    mats, eqs, posts, sheets_cnt, doc_id, sha256_hex = self._parse_xlsx(f)
                    label = "物料/设备/岗位台账 (XLSX)"
                else:
                    mats, eqs, posts, sheets_cnt, doc_id, sha256_hex = self._parse_csv(f)
                    label = "物料/设备/岗位台账 (CSV)"
                xlsx_materials.extend(mats)
                xlsx_equipment.extend(eqs)
                xlsx_posts.extend(posts)
                if mats:
                    tab_cat = CollectionCategory.C08_RAW_MATERIALS_MSDS
                elif eqs:
                    tab_cat = CollectionCategory.C06_EQUIPMENT_LIST
                elif posts:
                    tab_cat = CollectionCategory.C10_WORKFORCE_SHIFTS
                else:
                    tab_cat = CollectionCategory.C08_RAW_MATERIALS_MSDS
                tabular_manifests.append(
                    SourceDocumentManifest(
                        doc_id=doc_id,
                        file_name=f.name,
                        category=tab_cat,
                        sha256=sha256_hex,
                        size_bytes=f.stat().st_size,
                        page_count=sheets_cnt,
                        has_text_layer=True,
                        extracted_summary=f"物料{len(mats)}项、设备{len(eqs)}台套、岗位{len(posts)}个",
                    )
                )
                sniffed_files.append(
                    SniffedFileSummary(
                        file_name=f.name,
                        detected_category=tab_cat.value,
                        detected_label=label,
                        has_text_layer=True,
                        page_or_sheet_count=sheets_cnt,
                    )
                )

        if staged_map:
            graph = RawProjectPackIngestor(self.kb).ingest_directory(staged_pack_dir, project_id=project_id)
            # 还原原始上传文件名，避免报告溯源中泄露暂存重命名
            registered_orig_names: set[str] = set()
            for manifest in graph.source_documents:
                if manifest.file_name in staged_to_orig:
                    manifest.file_name = staged_to_orig[manifest.file_name]
                if manifest.file_name in vision_results_by_file:
                    manifest.extracted_summary = self._format_vision_confidence_note(
                        vision_results_by_file[manifest.file_name]
                    )
                registered_orig_names.add(manifest.file_name)
            _rewrite_source_ref_doc_names(graph, staged_to_orig)
            # 补登记同类多文件或其他未被 RawProjectPackIngestor 直接登记的暂存文件
            for staged_name, (dst_path, cat, label, has_text, cnt) in staged_meta.items():
                orig_name = staged_to_orig[staged_name]
                if orig_name not in registered_orig_names:
                    sha_hex = hashlib.sha256(dst_path.read_bytes()).hexdigest()
                    vres = vision_results_by_file.get(orig_name)
                    summ = self._format_vision_confidence_note(vres) if vres is not None else label
                    graph.source_documents.append(
                        SourceDocumentManifest(
                            doc_id=f"extra_{sha_hex[:8]}",
                            file_name=orig_name,
                            category=cat,
                            sha256=sha_hex,
                            size_bytes=dst_path.stat().st_size,
                            page_count=cnt if dst_path.suffix.lower() == ".pdf" else None,
                            has_text_layer=has_text,
                            extracted_summary=summ,
                        )
                    )
                    registered_orig_names.add(orig_name)
        else:
            from ehs_eval.domain import EnterpriseProfile, ProjectNature

            hint_src = SourceRef(
                doc_id="user_hint",
                doc_name="用户上传表单",
                extractor=ExtractorKind.HUMAN_VERIFIED,
            )
            graph = CanonicalProjectGraph(
                project_id=project_id,
                project_title=TracedValue.verified(project_title_hint or project_id, hint_src),
                project_nature=ProjectNature.NEW,
                enterprise=EnterpriseProfile(company_name=TracedValue.pending("待企业补充")),
            )

        for extra_manifests in (tabular_manifests, image_manifests):
            if extra_manifests:
                existing_doc_ids = {m.doc_id for m in graph.source_documents}
                for tm in extra_manifests:
                    if tm.doc_id not in existing_doc_ids:
                        graph.source_documents.append(tm)
                        existing_doc_ids.add(tm.doc_id)

        # 将多模态识图提取的风向、功能分区、间距标注与工商证照字段补入数字底座
        for fname, v_doc_id, v_cat, vres in vision_items:
            self._merge_vision_result_into_graph(
                graph,
                file_name=fname,
                doc_id=v_doc_id,
                category=v_cat,
                vision=vres,
            )

        if xlsx_materials:
            graph.materials.extend(xlsx_materials)
        if xlsx_equipment:
            for eq in xlsx_equipment:
                if not eq.unit_id and graph.evaluation_units:
                    eq.unit_id = self._resolve_unit_id(graph, eq.workshop_or_line, eq.sources)
            graph.equipment.extend(xlsx_equipment)
        if xlsx_posts:
            for post in xlsx_posts:
                post.unit_id = self._resolve_unit_id(graph, post.department_or_workshop, post.sources)
            graph.workforce_posts.extend(xlsx_posts)

        if project_title_hint and not graph.project_title.is_present:
            src = SourceRef(
                doc_id="user_hint",
                doc_name="用户上传表单",
                extractor=ExtractorKind.HUMAN_VERIFIED,
            )
            graph.project_title = TracedValue.verified(project_title_hint, src)

        conflicts, ocr_checks = self._detect_conflicts_and_ocr(
            graph,
            staged_map,
            sniffed_files,
            staged_to_orig=staged_to_orig,
            vision_results_by_file=vision_results_by_file,
        )

        return IntakeResult(
            graph=graph,
            sniffed_files=sniffed_files,
            conflicts=conflicts,
            ocr_checks=ocr_checks,
        )


def sniff_and_ingest_uploads(
    source_files: list[Path],
    staging_dir: Path,
    project_id: str,
    *,
    kb: StandardsRepository | None = None,
    project_title_hint: str | None = None,
    vision_client: LLMClient | None = None,
) -> IntakeResult:
    """顶层便捷入口：嗅探、多模态识图并解析任意企业上传文件集合。"""
    if kb is not None:
        return FlexibleUploadIngestor(kb).ingest_uploaded_files(
            source_files=source_files,
            staging_dir=staging_dir,
            project_id=project_id,
            project_title_hint=project_title_hint,
            vision_client=vision_client,
        )
    with StandardsRepository() as owned_kb:
        return FlexibleUploadIngestor(owned_kb).ingest_uploaded_files(
            source_files=source_files,
            staging_dir=staging_dir,
            project_id=project_id,
            project_title_hint=project_title_hint,
            vision_client=vision_client,
        )
