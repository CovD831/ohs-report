"""多模态图纸与无文本扫描 PDF 视觉解析器 (`vision_extractor.py`)。

核心能力：
1. 将无电子文本层的扫描 PDF（经 PyMuPDF 按指定 DPI 渲染）与工程图片（.png/.jpg/.jpeg/.webp）转换为 OpenAI 兼容 Data URL。
2. 调用 `LLMClient.complete_vision_structured(..., VisionDiagramResult)` 结构化提取：
   - 总平面布置图 / 车间设备布置图：风玫瑰主导风向、功能分区清单、关键卫生/防火间距标注；
   - 营业执照/立项证照扫描件：企业名称、统一社会信用代码、法定代表人、注册资本、注册地址等工商字段；
   - 工艺流程图：核心工序节点摘要。
3. 零崩溃降级：在离线测试、未配置 API Key 或上游 VLM 网关不可用时，平滑返回基于文件元信息的兜底 `VisionDiagramResult` (`confidence=0.45`)，绝不阻断企业收资上传主链路。
"""
from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

import pymupdf as fitz
from pydantic import BaseModel, Field

from ehs_eval.llm.client import LLMClient, LLMConfig, OpenAICompatibleLLMClient

SUPPORTED_IMAGE_SUFFIXES: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".webp")

_IMAGE_MIME_MAP: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

_VISION_SYSTEM_PROMPT = (
    "你是资深国家注册职业卫生评价师与工业总图设计审查专家。"
    "请仔细识读提供的工程图纸（厂区总平面布置图、车间设备平面图、风玫瑰图、工艺流程图）或企业证照扫描件，"
    "精准提取厂界四至邻接物、风向玫瑰、功能分区、相邻建构筑物相对空间方位（东/南/西/北/中部及上下风向关系）与实测间距标注，"
    "严格基于图面可见标注进行结构化提取，绝不编造图面未标注的参数。"
)

_VISION_USER_PROMPT = (
    "请识别该工程图纸或企业证照扫描件，并输出 JSON：\n"
    "1. diagram_kind：从 site_layout / equipment_layout / wind_rose / business_license / process_flow / other_scan 中择一；\n"
    "2. title：图名或证照标题；\n"
    "3. dominant_wind：若图面含风玫瑰或主导风向标注，填写规范风向（如『东南风』『偏东风』），否则为 null；\n"
    "4. spatial_zones：识别到的厂区/车间功能分区或主要建（构）筑物名称列表；\n"
    "5. measured_spacings：图面明确可见的空间方位、厂界四至邻接与实测间距列表，务必完整提取：\n"
    "   - 相邻建构筑物实测间距（如『生产车间距综合办公楼 35m』『甲类仓库距储罐区 25m』）；\n"
    "   - 厂区各建构筑物相对空间方位与风向排布（如『办公楼位于厂区东北角（最小频率风向下风侧）』『储罐区位于生产车间南侧』）；\n"
    "   - 厂界东/南/西/北四至道路、河流或相邻企业标注（如『北侧紧邻园区主干道』『东侧为规划空地』）；\n"
    "6. enterprise_fields：若为营业执照/备案证等证照，提取键值对（可用键：company_name, unified_social_credit_code, legal_representative, registered_capital, registered_address, plant_location, founded_date）；\n"
    "7. summary_prose：用 1~2 句客观工程中文概括图面核心职业卫生与空间布局信息；\n"
    "8. confidence：识别置信度（0~1 浮点数）。"
)


class VisionDiagramResult(BaseModel):
    """多模态识图结构化结果。"""

    diagram_kind: str = "other_scan"
    title: str = ""
    dominant_wind: str | None = None
    spatial_zones: list[str] = Field(default_factory=list)
    measured_spacings: list[str] = Field(default_factory=list)
    enterprise_fields: dict[str, str] = Field(default_factory=dict)
    summary_prose: str = ""
    confidence: float = 0.85


def render_pdf_pages_to_data_urls(
    pdf_path: Path,
    max_pages: int = 3,
    dpi: int = 140,
) -> list[str]:
    """使用 PyMuPDF (`fitz`) 将 PDF 前 `max_pages` 页渲染为 PNG Data URL 列表。"""
    urls: list[str] = []
    with fitz.open(pdf_path) as doc:
        limit = min(len(doc), max(1, max_pages))
        for page_idx in range(limit):
            pix = doc[page_idx].get_pixmap(dpi=dpi)
            png_bytes = pix.tobytes("png")
            b64 = base64.b64encode(png_bytes).decode("ascii")
            urls.append(f"data:image/png;base64,{b64}")
    return urls


def image_file_to_data_url(img_path: Path) -> str:
    """将本地图片文件 (.png/.jpg/.jpeg/.webp) 编码为 Data URL。"""
    suf = img_path.suffix.lower()
    mime = _IMAGE_MIME_MAP.get(suf)
    if not mime:
        raise ValueError(f"不支持的图片格式: {img_path.suffix}")
    raw = img_path.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _infer_diagram_kind_from_name(file_name: str) -> str:
    low = file_name.lower()
    if any(k in file_name for k in ("营业执照", "执照", "备案证")) or "license" in low:
        return "business_license"
    if any(k in file_name for k in ("风玫瑰", "风向")) or "wind" in low:
        return "wind_rose"
    if any(k in file_name for k in ("总平", "总图", "厂区平面", "布局")) or "site_layout" in low or "layout" in low:
        return "site_layout"
    if any(k in file_name for k in ("车间", "设备布置", "设备平面")) or "equipment" in low:
        return "equipment_layout"
    if any(k in file_name for k in ("工艺", "流程")) or "process" in low or "flow" in low:
        return "process_flow"
    return "other_scan"


def _build_metadata_fallback_result(file_path: Path, *, reason: str = "") -> VisionDiagramResult:
    kind = _infer_diagram_kind_from_name(file_path.name)
    stem = file_path.stem
    note = f"（{reason}）" if reason else ""
    return VisionDiagramResult(
        diagram_kind=kind,
        title=stem,
        dominant_wind=None,
        spatial_zones=[],
        measured_spacings=[],
        enterprise_fields={},
        summary_prose=f"已登记扫描图纸/图像原件《{stem}》{note}，建议在闸口①结合原图人工核验关键参数。",
        confidence=0.45,
    )


def _can_auto_instantiate_live_vision() -> bool:
    if os.environ.get("EHS_VISION_AUTO", "1").strip().lower() in ("0", "false", "no"):
        return False
    if os.environ.get("EHS_DISABLE_LIVE_VISION", "").strip().lower() in ("1", "true", "yes"):
        return False
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    if "unittest" in sys.modules and os.environ.get("EHS_VISION_FORCE_LIVE", "").strip().lower() not in (
        "1",
        "true",
        "yes",
    ):
        return False
    cfg = LLMConfig.from_env()
    return bool(cfg.api_key)


def extract_diagram_with_vision(
    file_path: Path,
    *,
    llm_client: LLMClient | None = None,
    max_pages: int = 3,
    dpi: int = 140,
) -> VisionDiagramResult | None:
    """对图片文件或无文本扫描 PDF 执行多模态结构化识图；失败或未配置密钥时优雅降级。"""
    suf = file_path.suffix.lower()
    if suf not in SUPPORTED_IMAGE_SUFFIXES and suf != ".pdf":
        return None

    client = llm_client
    if client is None and _can_auto_instantiate_live_vision():
        client = OpenAICompatibleLLMClient()

    if client is None:
        return _build_metadata_fallback_result(file_path, reason="离线/未启用在线识图")

    try:
        if suf == ".pdf":
            data_urls = render_pdf_pages_to_data_urls(file_path, max_pages=max_pages, dpi=dpi)
        else:
            data_urls = [image_file_to_data_url(file_path)]
        if not data_urls:
            return _build_metadata_fallback_result(file_path, reason="未渲染到有效页面")

        prompt = f"文件名：{file_path.name}\n\n{_VISION_USER_PROMPT}"
        return client.complete_vision_structured(
            prompt,
            data_urls,
            VisionDiagramResult,
            system_prompt=_VISION_SYSTEM_PROMPT,
        )
    except Exception:
        return _build_metadata_fallback_result(file_path, reason="多模态识图服务暂不可用，已降级登记")
