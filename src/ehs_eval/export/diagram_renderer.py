"""公文级 300-DPI 工程附图与产害工艺流程图确定性渲染引擎 (Wave 1 · P2)。

严格遵循国家职业卫生备案公文黑白打印清晰美观标准：
- 纯白背景 `#FFFFFF`、深黑墨线 `#111827`、公文深灰 `#374151` / 虚线 `#4B5563`
- 2x 超采样抗锯齿绘制后经 LANCZOS 缩放输出 300-DPI PNG 字节流
- 中文字体自适应探测与安全折行，确保中文、希腊字母、`℃`、`m³/h`、`≤`、`→` 清晰无乱码且绝不溢出边界
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import math
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont

from ehs_eval.domain.engineering import EnclosureLevel, ProcessLine, ProcessStep, SiteEnvironment
from ehs_eval.domain.project_graph import CanonicalProjectGraph

# ---------------------------------------------------------------------------
# 配色与画布常量（公文黑白打印体系）
# ---------------------------------------------------------------------------
BG_WHITE = "#FFFFFF"
INK_BLACK = "#111827"
INK_DARK = "#374151"
INK_MUTED = "#4B5563"
FILL_HEADER = "#F3F4F6"
FILL_SUBTLE = "#F9FAFB"
FILL_BUFFER = "#F4F5F7"
BORDER_LIGHT = "#9CA3AF"
BORDER_HAIR = "#D1D5DB"

SS = 2  # 2x 超采样倍率

# 16 方位标准风向顺时针序列
COMPASS_16: tuple[str, ...] = (
    "N",
    "NNE",
    "NE",
    "ENE",
    "E",
    "ESE",
    "SE",
    "SSE",
    "S",
    "SSW",
    "SW",
    "WSW",
    "W",
    "WNW",
    "NW",
    "NNW",
)

COMPASS_16_CN: dict[str, str] = {
    "N": "北(N)",
    "NNE": "北东北(NNE)",
    "NE": "东北(NE)",
    "ENE": "东东北(ENE)",
    "E": "东(E)",
    "ESE": "东南偏东(ESE)",
    "SE": "东南(SE)",
    "SSE": "东南偏南(SSE)",
    "S": "南(S)",
    "SSW": "西南偏南(SSW)",
    "SW": "西南(SW)",
    "WSW": "西南偏西(WSW)",
    "W": "西(W)",
    "WNW": "西北偏西(WNW)",
    "NW": "西北(NW)",
    "NNW": "北西北(NNW)",
}


# ---------------------------------------------------------------------------
# 中文字体自适应加载器与安全折行
# ---------------------------------------------------------------------------
@lru_cache(maxsize=4)
def _discover_cjk_font_spec(bold: bool) -> tuple[str, int]:
    """探测系统可用中文字体路径及 TTC 子字体索引（绝不退化为不支持中文的 load_default）。"""
    # (path, index_regular, index_bold)
    candidates: list[tuple[str, int, int]] = [
        # macOS 系统字体
        ("/System/Library/Fonts/Supplemental/Songti.ttc", 6, 1),
        ("/System/Library/Fonts/PingFang.ttc", 0, 2),
        ("/System/Library/Fonts/STHeiti Medium.ttc", 1, 1),
        ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0, 2),
        ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0, 0),
        # Linux 常见 Noto / WenQuanYi / 系统字体
        ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc", 0, 0),
        ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc", 0, 0),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0, 0),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0, 0),
        ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", 0, 0),
        ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", 0, 0),
        ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0, 0),
        ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0, 0),
        # Windows 常见字体
        ("C:/Windows/Fonts/simsun.ttc", 0, 0),
        ("C:/Windows/Fonts/msyh.ttc", 0, 0),
        ("C:/Windows/Fonts/msyhbd.ttc", 0, 0),
        ("C:/Windows/Fonts/simhei.ttf", 0, 0),
    ]

    if bold:
        # Bold 时优先找独立粗体文件（Linux Noto Bold / Windows 微软雅黑粗体），再退回 TTC 粗体索引
        candidates = [
            ("/System/Library/Fonts/Supplemental/Songti.ttc", 6, 1),
            ("/System/Library/Fonts/PingFang.ttc", 0, 2),
            ("/System/Library/Fonts/STHeiti Medium.ttc", 1, 1),
            ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0, 2),
            ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0, 0),
            ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc", 0, 0),
            ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0, 0),
            ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0, 0),
            ("/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc", 0, 0),
            ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", 0, 0),
            ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0, 0),
            ("C:/Windows/Fonts/msyhbd.ttc", 0, 0),
            ("C:/Windows/Fonts/simhei.ttf", 0, 0),
            ("C:/Windows/Fonts/simsun.ttc", 0, 0),
        ]

    for path_str, reg_idx, bold_idx in candidates:
        p = Path(path_str)
        if not p.is_file():
            continue
        idx = bold_idx if bold else reg_idx
        for try_idx in (idx, 0):
            try:
                font = ImageFont.truetype(str(p), 24, index=try_idx)
                if font.getmask("中").getbbox() is not None:
                    return str(p), try_idx
            except Exception:
                continue

    # Linux 兜底递归扫描 /usr/share/fonts
    linux_font_dir = Path("/usr/share/fonts")
    if linux_font_dir.is_dir():
        for ext in ("*.ttc", "*.ttf", "*.otf"):
            for fp in sorted(linux_font_dir.rglob(ext)):
                name_low = fp.name.lower()
                if not any(k in name_low for k in ("cjk", "noto", "wqy", "zenhei", "microhei", "hei", "song", "kai")):
                    continue
                try:
                    font = ImageFont.truetype(str(fp), 24, index=0)
                    if font.getmask("中").getbbox() is not None:
                        return str(fp), 0
                except Exception:
                    continue

    raise RuntimeError("未找到可用的中文字体（macOS/Linux/Windows CJK 字体探测均失败），拒绝退化为默认位图字体")


@lru_cache(maxsize=64)
def _load_cjk_font(size_px: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """加载自适应中文字体，支持中文、希腊字母、℃、m³/h、≤、→ 等全量工程字符。"""
    font_path, font_index = _discover_cjk_font_spec(bold)
    return ImageFont.truetype(font_path, max(8, int(size_px)), index=font_index)


_TOKEN_RE = re.compile(r"[A-Za-z0-9_./%+-]+|.")
_NO_LEADING_PUNCT = set("，。、；：！？）】］》〉」』”’％%℃.,;:!?)")

_LOCATION_UNIT_RE_NM3 = re.compile(r"(?<![A-Za-z])[Nn][Mm]3(?![0-9])")
_LOCATION_UNIT_RE_M3 = re.compile(r"(?<![A-Za-z])m3(?![0-9])")
_LOCATION_UNIT_RE_M2 = re.compile(r"(?<![A-Za-z])m2(?![0-9])")
_LOCATION_UNIT_RE_MPA = re.compile(r"(?<![A-Za-z])Mpa(?![A-Za-z])")


def _normalize_diagram_text(text: str) -> str:
    """规范化附图中的单位、标点、数字断空及地址残损。"""
    if not text:
        return ""
    s = str(text).strip()
    s = s.replace("『", "“").replace("』", "”")
    s = _LOCATION_UNIT_RE_NM3.sub("Nm³", s)
    s = _LOCATION_UNIT_RE_M3.sub("m³", s)
    s = _LOCATION_UNIT_RE_M2.sub("m²", s)
    s = _LOCATION_UNIT_RE_MPA.sub("MPa", s)
    # 修复 PDF OCR 数字中间断空（如 "4 0℃" -> "40℃"、"1 00m³" -> "100m³"）
    s = re.sub(
        r"(?<=\d)\s+(?=\d+\s*(?:℃|％|%|MPa|kPa|Pa|mmHg|Nm³|m³|m²|mg/m³|t/a|kg|g|L|mL|ml|h|min|s|m(?![A-Za-z])))",
        "",
        s,
    )
    s = re.sub(r"(?<=\d)\s+(?=℃|％|%|MPa|kPa|mmHg)", "", s)
    s = re.sub(r"(?<!经)济技术开发区", "经济技术开发区", s)
    for _ in range(2):
        s = re.sub(r"\(([^()（）]{1,80})）", r"（\1）", s)
        s = re.sub(r"（([^()（）]{1,80})\)", r"（\1）", s)
    return s


def _balance_parentheses(text: str) -> str:
    """修复尾部缺失右括号（如 '（50m' -> '（50m）'）或剥离残缺半截左括号（如 '（其…'）。"""
    if not text:
        return ""
    s = text.strip()
    while s and s[0] in "）)":
        s = s[1:].strip()
    for open_p, close_p in (("（", "）"), ("(", ")")):
        last_open = s.rfind(open_p)
        if last_open != -1 and close_p not in s[last_open + 1 :]:
            inner = s[last_open + 1 :].strip(" ，,、；;：:")
            if not inner or "…" in inner or "..." in inner or len(inner) > 24:
                s = s[:last_open].rstrip(" ，,、；;：:")
            else:
                s = s[:last_open] + open_p + inner + close_p
    return s


def _format_fig_label(fig_label: str | None, default_label: str) -> str:
    """规范化图号标签（支持传入 '图3.5.1-1' 或 '3.5.1-1'，缺省回退旧版默认图号以保持向后兼容）。"""
    if not fig_label or not str(fig_label).strip():
        return default_label
    lbl = _normalize_diagram_text(str(fig_label)).strip()
    if not lbl.startswith("图"):
        lbl = f"图{lbl}"
    return lbl


def _clean_location_name(location_name: str) -> tuple[str, str]:
    """清洗厂址字符串中的 ':' / '_' 脏分隔符与重复省市/开发区前缀，返回 (完整洁净地址, 精炼标题地名)。"""
    raw = _normalize_diagram_text(location_name)
    if not raw:
        return "", ""
    # 移除脏分隔符与多余空白
    parts = [p.strip() for p in re.split(r"[:：_\s]+", raw) if p.strip()]
    merged = "".join(parts)
    merged = re.sub(r"(?<!经)济技术开发区", "经济技术开发区", merged)

    # 去重重复省/自治区名称（保留首次出现，避免在园区名前残留裸省名）
    prov_end = 0
    prov_m = re.match(r"^([\u4e00-\u9fff]{2,3})(?:省|自治区)", merged)
    if prov_m:
        prov_stem = prov_m.group(1)
        prov_end = prov_m.end()
        tail = re.sub(rf"{re.escape(prov_stem)}(?:省|自治区)", "", merged[prov_end:])
        tail = re.sub(
            rf"{re.escape(prov_stem)}(?=[\u4e00-\u9fff]{{2,4}}(?:市|县|区|镇|经济|高新|新材料|化工|工业|产业|开发))",
            "",
            tail,
        )
        merged = merged[:prov_end] + tail

    # 去重紧邻重复市名（如 "苏州市苏州常熟市" -> "苏州市常熟市"），绝不跨镇误删园区专名中的县市名（如保留 "海虞镇常熟新材料产业园"）
    city_m = re.match(r"([\u4e00-\u9fff]{2,4})市", merged[prov_end:])
    if city_m:
        city_stem = city_m.group(1)
        city_abs_end = prov_end + city_m.end()
        tail = merged[city_abs_end:]
        tail = re.sub(rf"^{re.escape(city_stem)}市?", "", tail)
        tail = re.sub(rf"{re.escape(city_stem)}市", "", tail)
        merged = merged[:city_abs_end] + tail

    # 去重重复县/市/区或开发区简称，例如 "常熟经济技术开发区常熟经济开发区" -> "常熟经济技术开发区"
    merged = re.sub(
        r"([\u4e00-\u9fff]{2,4})经济技术开发区\1经济开发区",
        r"\1经济技术开发区",
        merged,
    )
    merged = re.sub(
        r"([\u4e00-\u9fff]{2,4})([\u4e00-\u9fff]{0,4}(?:开发区|产业园|工业园))\1(?:[\u4e00-\u9fff]{0,4}(?:开发区|产业园|工业园))",
        r"\1\2",
        merged,
    )
    # 清理连续紧邻重复的 2~4 字地名词
    merged = re.sub(r"([\u4e00-\u9fff]{2,4})\1", r"\1", merged)

    # 先剥离夹在镇/区与产业园之间的道路门牌段（禁止跨越省/市/县/区/镇/园边界，防止吞掉前置市镇名！）
    merged_no_road = re.sub(
        r"[^\W\d_省市县区镇乡园]{1,6}(?:大道|公路|马路|路|街|弄|巷)\s*\d+(?:[-—]\d+)?号?",
        "",
        merged,
    )
    merged_no_road = re.sub(r"\d+(?:[-—]\d+)?(?:号|幢|栋|室|层|单元).*$", "", merged_no_road).strip()
    probe_loc = merged_no_road or merged

    short_name = probe_loc
    park_m = re.search(
        r"(?:经济技术开发区|高新技术产业开发区|经济开发区|新材料产业园|化学工业园|化工园区|工业园区|产业园|开发区|工业区)",
        probe_loc,
    )
    if park_m:
        cand_loc = re.sub(r"^[号路街道弄巷幢栋层室]+", "", probe_loc[: park_m.end()])
        # 若同时存在“XX省”+“地级XX市”+“下辖县级市/国家级园区”（如“江苏省苏州市常熟经济技术开发区”），精炼省去中间地级市名
        cand_loc = re.sub(
            r"^([\u4e00-\u9fff]{2,3}(?:省|自治区))([\u4e00-\u9fff]{2,4}市)(?=[\u4e00-\u9fff]{2,4}(?:市|县|经济技术开发区|高新技术产业开发区|新材料产业园))",
            r"\1",
            cand_loc,
        )
        short_name = cand_loc
    elif len(probe_loc) > 18:
        adm_m = re.match(
            r"^([\u4e00-\u9fff]{2,3}(?:省|自治区))?([\u4e00-\u9fff]{2,4}市)?([\u4e00-\u9fff]{2,5}(?:市|县|区|镇|街道))?",
            probe_loc,
        )
        cand = "".join(g for g in (adm_m.groups() if adm_m else ()) if g)
        short_name = cand if len(cand) >= 4 else probe_loc[:18]

    short_name = re.sub(r"^[号路街道弄巷幢栋]+", "", short_name)
    return merged, short_name


def _measure_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> tuple[int, int]:
    if not text:
        return 0, 0
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])


def _font_line_height(draw: ImageDraw.ImageDraw, font: ImageFont.FreeTypeFont) -> int:
    bbox = draw.textbbox((0, 0), "国Ay℃≤→", font=font)
    return max(12, int(bbox[3] - bbox[1]))


def _wrap_cjk_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width_px: int,
) -> list[str]:
    """按像素宽度自动折行（兼顾中文逐字、英文词块与避头点禁则），绝不溢出框边界且杜绝标点孤立出现在行首。"""
    if not text:
        return []
    safe_width = max(24, int(max_width_px))
    lines: list[str] = []

    for para in text.splitlines():
        if not para.strip():
            lines.append("")
            continue
        tokens = _TOKEN_RE.findall(para.strip())
        current = ""
        for tok in tokens:
            if not current:
                if _measure_text(draw, tok, font)[0] <= safe_width:
                    current = tok
                else:
                    # 超长英文/符号串强制按字符折行
                    for ch in tok:
                        cand = current + ch
                        if current and _measure_text(draw, cand, font)[0] > safe_width:
                            lines.append(current)
                            current = ch
                        else:
                            current = cand
                continue

            cand = current + tok
            if _measure_text(draw, cand, font)[0] <= safe_width:
                current = cand
            else:
                if tok in _NO_LEADING_PUNCT:
                    # 避头点规则：把前一行末字符连同当前标点一并移至下一行，杜绝句号/分号/逗号掉到行首
                    if len(current) >= 2:
                        split_idx = len(current) - 1
                        while split_idx > 1 and current[split_idx] in _NO_LEADING_PUNCT:
                            split_idx -= 1
                        head_part = current[:split_idx]
                        carry_part = current[split_idx:]
                        if head_part and _measure_text(draw, carry_part + tok, font)[0] <= safe_width:
                            lines.append(head_part)
                            current = carry_part + tok
                        else:
                            lines.append(current)
                            current = ""
                    else:
                        lines.append(current)
                        current = ""
                else:
                    lines.append(current)
                    if _measure_text(draw, tok, font)[0] <= safe_width:
                        current = tok.lstrip() if tok == " " else tok
                    else:
                        current = ""
                        for ch in tok:
                            cand_ch = current + ch
                            if current and _measure_text(draw, cand_ch, font)[0] > safe_width:
                                lines.append(current)
                                current = ch
                            else:
                                current = cand_ch
        if current:
            lines.append(current)
    return lines


# ---------------------------------------------------------------------------
# 2x 超采样画布与基础矢量绘图原语
# ---------------------------------------------------------------------------
def _new_canvas(final_w: int, final_h: int) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (final_w * SS, final_h * SS), BG_WHITE)
    draw = ImageDraw.Draw(img)
    return img, draw


def _finalize_png_bytes(img_2x: Image.Image, final_w: int, final_h: int) -> bytes:
    resized = img_2x.resize((final_w, final_h), Image.Resampling.LANCZOS)
    buf = BytesIO()
    resized.save(buf, format="PNG", dpi=(300, 300), optimize=True)
    return buf.getvalue()


def _draw_dashed_line(
    draw: ImageDraw.ImageDraw,
    p1: tuple[float, float],
    p2: tuple[float, float],
    fill: str = INK_MUTED,
    width: int = 3,
    dash_len: float = 16.0,
    gap_len: float = 10.0,
) -> None:
    x1, y1 = p1
    x2, y2 = p2
    dx, dy = x2 - x1, y2 - y1
    dist = math.hypot(dx, dy)
    if dist < 1e-3:
        return
    ux, uy = dx / dist, dy / dist
    pos = 0.0
    step = dash_len + gap_len
    while pos < dist:
        end = min(pos + dash_len, dist)
        sx, sy = x1 + ux * pos, y1 + uy * pos
        ex, ey = x1 + ux * end, y1 + uy * end
        draw.line([(sx, sy), (ex, ey)], fill=fill, width=width)
        pos += step


def _draw_dashed_polygon(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    fill: str = INK_DARK,
    width: int = 3,
    dash_len: float = 16.0,
    gap_len: float = 10.0,
) -> None:
    if len(points) < 2:
        return
    for i in range(len(points)):
        _draw_dashed_line(draw, points[i], points[(i + 1) % len(points)], fill=fill, width=width, dash_len=dash_len, gap_len=gap_len)


def _draw_dashed_rect(
    draw: ImageDraw.ImageDraw,
    bbox: tuple[float, float, float, float],
    outline: str = INK_MUTED,
    width: int = 3,
    fill: str | None = None,
    dash_len: float = 16.0,
    gap_len: float = 10.0,
) -> None:
    x0, y0, x1, y1 = bbox
    if fill is not None:
        draw.rectangle([x0, y0, x1, y1], fill=fill)
    _draw_dashed_line(draw, (x0, y0), (x1, y0), fill=outline, width=width, dash_len=dash_len, gap_len=gap_len)
    _draw_dashed_line(draw, (x1, y0), (x1, y1), fill=outline, width=width, dash_len=dash_len, gap_len=gap_len)
    _draw_dashed_line(draw, (x1, y1), (x0, y1), fill=outline, width=width, dash_len=dash_len, gap_len=gap_len)
    _draw_dashed_line(draw, (x0, y1), (x0, y0), fill=outline, width=width, dash_len=dash_len, gap_len=gap_len)


def _draw_arrow_head(
    draw: ImageDraw.ImageDraw,
    tip: tuple[float, float],
    angle_rad: float,
    fill: str = INK_BLACK,
    head_len: float = 20.0,
    head_half_w: float = 9.0,
) -> None:
    tx, ty = tip
    bx = tx - head_len * math.cos(angle_rad)
    by = ty - head_len * math.sin(angle_rad)
    px = -math.sin(angle_rad) * head_half_w
    py = math.cos(angle_rad) * head_half_w
    draw.polygon([(tx, ty), (bx + px, by + py), (bx - px, by - py)], fill=fill)


def _draw_arrow_line(
    draw: ImageDraw.ImageDraw,
    p1: tuple[float, float],
    p2: tuple[float, float],
    fill: str = INK_BLACK,
    width: int = 4,
    dashed: bool = False,
    head_len: float = 20.0,
    head_half_w: float = 9.0,
) -> None:
    x1, y1 = p1
    x2, y2 = p2
    dx, dy = x2 - x1, y2 - y1
    dist = math.hypot(dx, dy)
    if dist < 1e-3:
        return
    angle = math.atan2(dy, dx)
    # 线段终点略缩进箭头长度，保证尖端干净
    trim = min(head_len * 0.72, dist * 0.4)
    sx2 = x2 - trim * math.cos(angle)
    sy2 = y2 - trim * math.sin(angle)
    if dashed:
        _draw_dashed_line(draw, p1, (sx2, sy2), fill=fill, width=width)
    else:
        draw.line([p1, (sx2, sy2)], fill=fill, width=width)
    _draw_arrow_head(draw, p2, angle, fill=fill, head_len=head_len, head_half_w=head_half_w)


def _draw_elbow_arrow(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    fill: str = INK_BLACK,
    width: int = 3,
    dashed: bool = False,
    head_len: float = 18.0,
    head_half_w: float = 8.5,
) -> None:
    if len(points) < 2:
        return
    for i in range(len(points) - 2):
        if dashed:
            _draw_dashed_line(draw, points[i], points[i + 1], fill=fill, width=width)
        else:
            draw.line([points[i], points[i + 1]], fill=fill, width=width)
    _draw_arrow_line(
        draw,
        points[-2],
        points[-1],
        fill=fill,
        width=width,
        dashed=dashed,
        head_len=head_len,
        head_half_w=head_half_w,
    )


def _draw_wrapped_lines(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    x: float,
    y: float,
    font: ImageFont.FreeTypeFont,
    fill: str,
    line_gap: int,
    *,
    align: str = "left",
    box_width: float = 0.0,
) -> float:
    lh = _font_line_height(draw, font)
    cur_y = y
    for line in lines:
        if line:
            tw, _ = _measure_text(draw, line, font)
            if align == "center" and box_width > 0:
                tx = x + (box_width - tw) / 2.0
            elif align == "right" and box_width > 0:
                tx = x + box_width - tw
            else:
                tx = x
            draw.text((tx, cur_y), line, font=font, fill=fill)
        cur_y += lh + line_gap
    return cur_y


def _draw_outer_frame_and_title(
    draw: ImageDraw.ImageDraw,
    w_2x: int,
    h_2x: int,
    title: str,
    subtitle: str,
    footer_left: str,
    footer_right: str = "",
) -> float:
    """绘制公文工程图外框、主标题栏及底部图签，返回正文区起始 Y 坐标（2x）。"""
    margin = 48
    # 双线外框
    draw.rectangle([margin, margin, w_2x - margin, h_2x - margin], outline=INK_BLACK, width=5)
    draw.rectangle([margin + 10, margin + 10, w_2x - margin - 10, h_2x - margin - 10], outline=INK_DARK, width=2)

    title_font = _load_cjk_font(56, bold=True)
    sub_font = _load_cjk_font(36, bold=False)
    foot_font = _load_cjk_font(32, bold=False)

    inner_w = w_2x - 2 * (margin + 44)
    title_lines = _wrap_cjk_text(draw, title, title_font, inner_w)
    sub_lines = _wrap_cjk_text(draw, subtitle, sub_font, inner_w)

    cur_y = margin + 36
    cur_y = _draw_wrapped_lines(
        draw,
        title_lines,
        margin + 44,
        cur_y,
        title_font,
        INK_BLACK,
        line_gap=10,
        align="center",
        box_width=inner_w,
    )
    cur_y += 6
    cur_y = _draw_wrapped_lines(
        draw,
        sub_lines,
        margin + 44,
        cur_y,
        sub_font,
        INK_DARK,
        line_gap=8,
        align="center",
        box_width=inner_w,
    )
    cur_y += 16
    # 标题下双分隔线
    draw.line([(margin + 32, cur_y), (w_2x - margin - 32, cur_y)], fill=INK_BLACK, width=4)
    draw.line([(margin + 32, cur_y + 8), (w_2x - margin - 32, cur_y + 8)], fill=INK_MUTED, width=2)

    # 底部图签栏（不含任何内部 DPI 元数据字样）
    foot_y = h_2x - margin - 58
    draw.line([(margin + 10, foot_y - 12), (w_2x - margin - 10, foot_y - 12)], fill=BORDER_LIGHT, width=2)
    draw.text((margin + 34, foot_y), footer_left, font=foot_font, fill=INK_DARK)
    if footer_right:
        rw, _ = _measure_text(draw, footer_right, foot_font)
        draw.text((w_2x - margin - 34 - rw, foot_y), footer_right, font=foot_font, fill=INK_DARK)

    return cur_y + 34


# ---------------------------------------------------------------------------
# 2. GBZ/T 196—2025 附录 B 建设项目职业病危害预评价工作程序图
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _ProcNode:
    code: str
    title: str
    detail: str
    phase: str


def render_eval_procedure_png(fig_label: str | None = None) -> bytes:
    """绘制符合 GBZ/T 196—2025 附录 B 的《建设项目职业病危害预评价工作程序图》。"""
    nodes = [
        _ProcNode("01", "接受建设单位委托", "签订技术服务合同，核验立项备案批文与委托评价范围", "准备阶段"),
        _ProcNode("02", "收集可研及前期设计资料与现场踏勘", "核查选址四至、总平面布置、工程技术方案及原辅材料参数", "准备阶段"),
        _ProcNode("03", "工程分析与类比企业现场调查", "剖析生产工艺产害环节、设备密闭性及类比装置运行状况", "准备阶段"),
        _ProcNode("04", "编制预评价方案并技术审核批准", "划分评价单元、确定重点职业病危害因素与评价方法", "准备阶段"),
        _ProcNode("05", "职业病危害因素识别与接触水平预测", "定性定量识别危害源项，结合类比检测与GBZ/T 298分级评估", "实施评价"),
        _ProcNode("06", "防护设施/应急救援/个体防护/辅助用室评价", "逐项对标 GBZ 1、GBZ 2.1/2.2、GB 38144 及法规强制要求", "实施评价"),
        _ProcNode("07", "汇总补充对策措施建议与综合评价结论", "提出工程防护、应急管理补救措施及建设项目可行性结论", "报告与评审"),
        _ProcNode("08", "三级内部质量控制审核", "一级校核 → 二级审核 → 三级授权签字人审定签发", "报告与评审"),
        _ProcNode("09", "专家组技术评审与修改复核备案归档", "按专家评审意见逐条闭环修改、复核确认并归档备查", "报告与评审"),
    ]

    final_w = 1650
    w_2x = final_w * SS
    margin = 48
    title_font = _load_cjk_font(42, bold=True)
    detail_font = _load_cjk_font(34, bold=False)
    side_title_font = _load_cjk_font(36, bold=True)
    side_body_font = _load_cjk_font(32, bold=False)
    phase_font = _load_cjk_font(34, bold=True)

    # 布局横向尺寸（2x）
    phase_x = margin + 40
    phase_w = 156
    main_x = phase_x + phase_w + 32
    main_w = 1680
    side_x = main_x + main_w + 120
    side_w = w_2x - margin - 40 - side_x

    pad_x = 30
    pad_y = 20
    line_gap = 8
    step_gap = 52

    # 预先计算每个节点高度，绝不固定截断
    main_layouts: list[tuple[_ProcNode, list[str], list[str], int]] = []
    probe_draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    title_lh = _font_line_height(probe_draw, title_font)
    detail_lh = _font_line_height(probe_draw, detail_font)

    for node in nodes:
        t_lines = _wrap_cjk_text(probe_draw, f"{node.code}  {node.title}", title_font, main_w - 2 * pad_x)
        d_lines = _wrap_cjk_text(probe_draw, node.detail, detail_font, main_w - 2 * pad_x)
        h = (
            pad_y * 2
            + len(t_lines) * title_lh
            + max(0, len(t_lines) - 1) * line_gap
            + 10
            + len(d_lines) * detail_lh
            + max(0, len(d_lines) - 1) * line_gap
        )
        main_layouts.append((node, t_lines, d_lines, h))

    header_est = 300
    footer_est = 120
    body_h = sum(item[3] for item in main_layouts) + step_gap * (len(main_layouts) - 1)
    h_2x = header_est + body_h + footer_est + 40
    final_h = math.ceil(h_2x / SS)

    lbl = _format_fig_label(fig_label, "图 1-1")
    img_2x, draw = _new_canvas(final_w, final_h)
    cur_y = _draw_outer_frame_and_title(
        draw,
        w_2x,
        h_2x,
        "建设项目职业病危害预评价工作程序图",
        "依据《建设项目职业病危害预评价技术标准》（GBZ/T 196—2025）附录 B",
        f"{lbl}  建设项目职业病危害预评价工作程序图",
        "依据 GBZ/T 196—2025 附录 B",
    )

    node_boxes: list[tuple[float, float, float, float, str]] = []
    for idx, (node, t_lines, d_lines, box_h) in enumerate(main_layouts):
        x0, y0, x1, y1 = main_x, cur_y, main_x + main_w, cur_y + box_h
        is_key = idx in (3, 4, 7, 8)
        fill_c = FILL_HEADER if idx in (0, 8) else (FILL_SUBTLE if is_key else BG_WHITE)
        border_w = 5 if idx in (3, 7, 8) else 3
        draw.rounded_rectangle([x0, y0, x1, y1], radius=18, fill=fill_c, outline=INK_BLACK, width=border_w)

        ty = y0 + pad_y
        ty = _draw_wrapped_lines(
            draw, t_lines, x0 + pad_x, ty, title_font, INK_BLACK, line_gap, align="center", box_width=main_w - 2 * pad_x
        )
        ty += 2
        _draw_wrapped_lines(
            draw, d_lines, x0 + pad_x, ty, detail_font, INK_DARK, line_gap, align="center", box_width=main_w - 2 * pad_x
        )

        node_boxes.append((x0, y0, x1, y1, node.phase))
        if idx < len(main_layouts) - 1:
            cx = main_x + main_w / 2.0
            _draw_arrow_line(draw, (cx, y1), (cx, y1 + step_gap), fill=INK_BLACK, width=4)
        cur_y = y1 + step_gap

    # 左侧阶段分组栏
    phase_groups = [
        ("准备阶段", 0, 3),
        ("实施评价", 4, 5),
        ("报告与评审", 6, 8),
    ]
    for p_label, i_start, i_end in phase_groups:
        py0 = node_boxes[i_start][1] + 4
        py1 = node_boxes[i_end][3] - 4
        draw.rounded_rectangle([phase_x, py0, phase_x + phase_w, py1], radius=12, fill=FILL_SUBTLE, outline=INK_DARK, width=3)
        # 水平居中逐行竖排/短行显示
        p_lines = _wrap_cjk_text(draw, p_label, phase_font, phase_w - 20)
        p_lh = _font_line_height(draw, phase_font)
        total_ph = len(p_lines) * p_lh + max(0, len(p_lines) - 1) * 8
        py_text = py0 + (py1 - py0 - total_ph) / 2.0
        _draw_wrapped_lines(draw, p_lines, phase_x + 10, py_text, phase_font, INK_BLACK, 8, align="center", box_width=phase_w - 20)
        # 连线至阶段首尾中点
        mid_py = (py0 + py1) / 2.0
        _draw_dashed_line(draw, (phase_x + phase_w, mid_py), (main_x, mid_py), fill=INK_MUTED, width=3)

    # 右侧平行虚线分支框 1：资料核实补充（关联 02~04）
    b1_y0 = node_boxes[1][1] + 10
    b1_title = "资料核实补充"
    b1_body = (
        "• 核查可研/初设变更及批复一致性\n"
        "• 补充原辅料 SDS、设备位号及定员台账\n"
        "• 退回建设单位完善总平面与卫生特征参数"
    )
    b1_t_lines = _wrap_cjk_text(draw, b1_title, side_title_font, side_w - 44)
    b1_b_lines = _wrap_cjk_text(draw, b1_body, side_body_font, side_w - 44)
    b1_h = (
        40
        + len(b1_t_lines) * _font_line_height(draw, side_title_font)
        + 14
        + len(b1_b_lines) * (_font_line_height(draw, side_body_font) + 8)
    )
    b1_y1 = max(b1_y0 + b1_h, node_boxes[2][3] - 10)
    _draw_dashed_rect(draw, (side_x, b1_y0, side_x + side_w, b1_y1), outline=INK_DARK, width=3, fill=FILL_SUBTLE)
    sy = _draw_wrapped_lines(draw, b1_t_lines, side_x + 22, b1_y0 + 18, side_title_font, INK_BLACK, 8, align="center", box_width=side_w - 44)
    draw.line([(side_x + 20, sy + 2), (side_x + side_w - 20, sy + 2)], fill=BORDER_LIGHT, width=2)
    _draw_wrapped_lines(draw, b1_b_lines, side_x + 22, sy + 14, side_body_font, INK_DARK, 8, align="left", box_width=side_w - 44)

    # 02 -> 资料核实补充 -> 04 虚线箭头
    n2_mid_y = (node_boxes[1][1] + node_boxes[1][3]) / 2.0
    n4_mid_y = (node_boxes[3][1] + node_boxes[3][3]) / 2.0
    _draw_arrow_line(draw, (main_x + main_w, n2_mid_y), (side_x, n2_mid_y), fill=INK_MUTED, width=3, dashed=True)
    _draw_elbow_arrow(
        draw,
        [(side_x + side_w * 0.5, b1_y1), (side_x + side_w * 0.5, n4_mid_y), (main_x + main_w, n4_mid_y)],
        fill=INK_MUTED,
        width=3,
        dashed=True,
    )

    # 右侧平行虚线分支框 2：类比检测 / GBZ/T 298 建模（关联 03 与 05）
    b2_y0 = max(b1_y1 + 110, node_boxes[4][1] - 40)
    b2_title = "类比检测 / GBZ/T 298 分级"
    b2_body = (
        "• 类比现场调查：收集同类工艺检测报告与\n"
        "  防护设施实测风速/降噪数据\n"
        "• 半定量风险评估：依据 GBZ/T 298—2017 开展\n"
        "  化学有害因素危害风险分级评估"
    )
    b2_t_lines = _wrap_cjk_text(draw, b2_title, side_title_font, side_w - 44)
    b2_b_lines = _wrap_cjk_text(draw, b2_body, side_body_font, side_w - 44)
    b2_h = (
        40
        + len(b2_t_lines) * _font_line_height(draw, side_title_font)
        + 14
        + len(b2_b_lines) * (_font_line_height(draw, side_body_font) + 8)
    )
    b2_y1 = max(b2_y0 + b2_h, node_boxes[5][3] - 20)
    _draw_dashed_rect(draw, (side_x, b2_y0, side_x + side_w, b2_y1), outline=INK_DARK, width=3, fill=FILL_SUBTLE)
    sy2 = _draw_wrapped_lines(draw, b2_t_lines, side_x + 22, b2_y0 + 18, side_title_font, INK_BLACK, 8, align="center", box_width=side_w - 44)
    draw.line([(side_x + 20, sy2 + 2), (side_x + side_w - 20, sy2 + 2)], fill=BORDER_LIGHT, width=2)
    _draw_wrapped_lines(draw, b2_b_lines, side_x + 22, sy2 + 14, side_body_font, INK_DARK, 8, align="left", box_width=side_w - 44)

    n3_mid_y = (node_boxes[2][1] + node_boxes[2][3]) / 2.0
    n5_mid_y = (node_boxes[4][1] + node_boxes[4][3]) / 2.0
    _draw_elbow_arrow(
        draw,
        [(main_x + main_w, n3_mid_y), (side_x + side_w * 0.5, n3_mid_y), (side_x + side_w * 0.5, b2_y0)],
        fill=INK_MUTED,
        width=3,
        dashed=True,
    )
    _draw_arrow_line(draw, (side_x, n5_mid_y), (main_x + main_w, n5_mid_y), fill=INK_MUTED, width=3, dashed=True)

    # 右侧下部：内审/评审修改闭环虚线框（08/09 -> 07）
    b3_y0 = node_boxes[7][1]
    b3_y1 = node_boxes[8][3]
    b3_title = "闭环整改复核"
    b3_body = "• 未通过三级审核或专家评审时，退回修改并留存复核记录"
    b3_t_lines = _wrap_cjk_text(draw, b3_title, side_title_font, side_w - 44)
    b3_b_lines = _wrap_cjk_text(draw, b3_body, side_body_font, side_w - 44)
    _draw_dashed_rect(draw, (side_x, b3_y0, side_x + side_w, b3_y1), outline=INK_MUTED, width=3, fill=BG_WHITE)
    sy3 = _draw_wrapped_lines(draw, b3_t_lines, side_x + 22, b3_y0 + 22, side_title_font, INK_BLACK, 8, align="center", box_width=side_w - 44)
    _draw_wrapped_lines(draw, b3_b_lines, side_x + 22, sy3 + 12, side_body_font, INK_DARK, 8, align="left", box_width=side_w - 44)
    n8_mid_y = (node_boxes[7][1] + node_boxes[7][3]) / 2.0
    n7_mid_y = (node_boxes[6][1] + node_boxes[6][3]) / 2.0
    _draw_arrow_line(draw, (main_x + main_w, n8_mid_y), (side_x, n8_mid_y), fill=INK_MUTED, width=3, dashed=True)
    _draw_elbow_arrow(
        draw,
        [(side_x + side_w * 0.5, b3_y0), (side_x + side_w * 0.5, n7_mid_y), (main_x + main_w, n7_mid_y)],
        fill=INK_MUTED,
        width=3,
        dashed=True,
    )

    return _finalize_png_bytes(img_2x, final_w, final_h)


# ---------------------------------------------------------------------------
# 3. GBZ/T 196—2025 第11章 三级质量控制流程图
# ---------------------------------------------------------------------------
def render_qc_procedure_png(fig_label: str | None = None) -> bytes:
    """绘制符合 GBZ/T 196—2025 第11章《质量控制》的《职业病危害预评价全过程三级质量控制流程图》。"""
    qc_steps = [
        ("01", "合同评审与项目组任命", "核查机构资质业务范围、评价项目负责人及专业技术人员配备，下达《项目任务书》"),
        ("02", "拟建厂址踏勘与基础资料真实性核验", "核验可研及设计文件签章版本、现场踏勘记录表与收资签收清单完整性"),
        ("03", "评价方案编制与技术部门审核", "审查评价单元划分、职业病危害因素识别范围与类比工程代表性"),
        ("04", "报告初稿编制与源项及限值交叉复核", "开展工程基础数据一致性核查、职业接触限值现行有效性核验及定量计算书复核"),
        ("05", "一级审核［校核人：表文数值与标准号全面核对］", "逐页校对正文与附表数据一致性、引用法规标准现行有效性及公文版式规范"),
        ("06", "二级审核［审核人：工艺源项完整性与工程深度把关］", "审查工序、设备与物料产害分析完整性、防护设施风量及应急措施可行性"),
        ("07", "三级审定［授权签字人/技术负责人：法规红线与结论签发］", "终审国家法规强制性条款符合性、评价结论严谨性并签署出版审批单"),
        ("08", "专家评审意见逐条闭环修改与质控归档（附录E）", "编制专家评审意见修改对照说明，经专家组复核确认后全套质控档案归档备查"),
    ]

    final_w = 1650
    w_2x = final_w * SS
    margin = 48
    title_font = _load_cjk_font(40, bold=True)
    detail_font = _load_cjk_font(33, bold=False)
    side_title_font = _load_cjk_font(35, bold=True)
    side_body_font = _load_cjk_font(31, bold=False)

    main_x = margin + 72
    main_w = 1900
    side_x = main_x + main_w + 116
    side_w = w_2x - margin - 44 - side_x

    pad_x = 30
    pad_y = 20
    line_gap = 8
    step_gap = 52

    probe_draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    title_lh = _font_line_height(probe_draw, title_font)
    detail_lh = _font_line_height(probe_draw, detail_font)

    layouts: list[tuple[str, list[str], list[str], int]] = []
    for code, ttl, dtl in qc_steps:
        t_lines = _wrap_cjk_text(probe_draw, f"{code}  {ttl}", title_font, main_w - 2 * pad_x)
        d_lines = _wrap_cjk_text(probe_draw, dtl, detail_font, main_w - 2 * pad_x)
        h = (
            pad_y * 2
            + len(t_lines) * title_lh
            + max(0, len(t_lines) - 1) * line_gap
            + 10
            + len(d_lines) * detail_lh
            + max(0, len(d_lines) - 1) * line_gap
        )
        layouts.append((code, t_lines, d_lines, h))

    header_est = 300
    footer_est = 120
    body_h = sum(it[3] for it in layouts) + step_gap * (len(layouts) - 1)
    h_2x = header_est + body_h + footer_est + 40
    final_h = math.ceil(h_2x / SS)

    lbl = _format_fig_label(fig_label, "图 1-2")
    img_2x, draw = _new_canvas(final_w, final_h)
    cur_y = _draw_outer_frame_and_title(
        draw,
        w_2x,
        h_2x,
        "职业病危害预评价全过程三级质量控制流程图",
        "依据《建设项目职业病危害预评价技术标准》（GBZ/T 196—2025）第11章《质量控制》",
        f"{lbl}  职业病危害预评价全过程三级质量控制流程图",
        "依据 GBZ/T 196—2025 第11章",
    )

    boxes: list[tuple[float, float, float, float]] = []
    for idx, (_code, t_lines, d_lines, bh) in enumerate(layouts):
        x0, y0, x1, y1 = main_x, cur_y, main_x + main_w, cur_y + bh
        is_qc_gate = idx in (4, 5, 6)
        fill_c = FILL_HEADER if is_qc_gate else (FILL_SUBTLE if idx in (2, 7) else BG_WHITE)
        border_w = 5 if is_qc_gate else 3
        draw.rounded_rectangle([x0, y0, x1, y1], radius=18, fill=fill_c, outline=INK_BLACK, width=border_w)

        ty = y0 + pad_y
        ty = _draw_wrapped_lines(
            draw, t_lines, x0 + pad_x, ty, title_font, INK_BLACK, line_gap, align="center", box_width=main_w - 2 * pad_x
        )
        ty += 2
        _draw_wrapped_lines(
            draw, d_lines, x0 + pad_x, ty, detail_font, INK_DARK, line_gap, align="center", box_width=main_w - 2 * pad_x
        )
        boxes.append((x0, y0, x1, y1))
        if idx < len(layouts) - 1:
            cx = main_x + main_w / 2.0
            _draw_arrow_line(draw, (cx, y1), (cx, y1 + step_gap), fill=INK_BLACK, width=4)
        cur_y = y1 + step_gap

    # 右侧上框：前期过程质控见证记录（对应 01~03）
    r1_y0 = boxes[0][1]
    r1_y1 = boxes[2][3]
    _draw_dashed_rect(draw, (side_x, r1_y0, side_x + side_w, r1_y1), outline=INK_DARK, width=3, fill=FILL_SUBTLE)
    r1_t = _wrap_cjk_text(draw, "前期质控留痕清单", side_title_font, side_w - 44)
    r1_b = _wrap_cjk_text(
        draw,
        "• 合同评审记录表 & 人员任命书\n"
        "• 现场踏勘记录与原件签收清单\n"
        "• 预评价方案技术审查批准记录",
        side_body_font,
        side_w - 44,
    )
    sy = _draw_wrapped_lines(draw, r1_t, side_x + 22, r1_y0 + 24, side_title_font, INK_BLACK, 8, align="center", box_width=side_w - 44)
    draw.line([(side_x + 20, sy + 4), (side_x + side_w - 20, sy + 4)], fill=BORDER_LIGHT, width=2)
    _draw_wrapped_lines(draw, r1_b, side_x + 22, sy + 18, side_body_font, INK_DARK, 10, align="left", box_width=side_w - 44)
    for bi in (0, 1, 2):
        ym = (boxes[bi][1] + boxes[bi][3]) / 2.0
        _draw_dashed_line(draw, (main_x + main_w, ym), (side_x, ym), fill=INK_MUTED, width=3)

    # 右侧中框：三级审核不合格退回闭环（05/06/07 -> 04）
    r2_y0 = boxes[4][1]
    r2_y1 = boxes[6][3]
    _draw_dashed_rect(draw, (side_x, r2_y0, side_x + side_w, r2_y1), outline=INK_BLACK, width=3, fill=FILL_SUBTLE)
    r2_t = _wrap_cjk_text(draw, "审核不通过退回闭环", side_title_font, side_w - 44)
    r2_b = _wrap_cjk_text(
        draw,
        "• 任一级审核发现数值矛盾、漏项或法规红线问题，立即出具《质控修改意见单》\n"
        "• 退回项目组修改并重新发起复核\n"
        "• 严禁跳级签发，三级签字记录须齐备",
        side_body_font,
        side_w - 44,
    )
    sy2 = _draw_wrapped_lines(draw, r2_t, side_x + 22, r2_y0 + 24, side_title_font, INK_BLACK, 8, align="center", box_width=side_w - 44)
    draw.line([(side_x + 20, sy2 + 4), (side_x + side_w - 20, sy2 + 4)], fill=BORDER_LIGHT, width=2)
    _draw_wrapped_lines(draw, r2_b, side_x + 22, sy2 + 18, side_body_font, INK_DARK, 10, align="left", box_width=side_w - 44)

    for bi in (4, 5, 6):
        ym = (boxes[bi][1] + boxes[bi][3]) / 2.0
        _draw_arrow_line(draw, (main_x + main_w, ym), (side_x, ym), fill=INK_MUTED, width=3, dashed=True)
    n4_ym = (boxes[3][1] + boxes[3][3]) / 2.0
    _draw_elbow_arrow(
        draw,
        [(side_x + side_w * 0.5, r2_y0), (side_x + side_w * 0.5, n4_ym), (main_x + main_w, n4_ym)],
        fill=INK_BLACK,
        width=3,
        dashed=True,
    )

    # 右侧下框：附录E归档要件
    r3_y0 = boxes[7][1] - 10
    r3_y1 = boxes[7][3] + 10
    _draw_dashed_rect(draw, (side_x, r3_y0, side_x + side_w, r3_y1), outline=INK_DARK, width=3, fill=BG_WHITE)
    r3_t = _wrap_cjk_text(draw, "附录 E 归档要件", side_title_font, side_w - 44)
    r3_b = _wrap_cjk_text(
        draw,
        "备案稿正本、三级审核签字单、专家评审意见及修改确认单全卷归档",
        side_body_font,
        side_w - 44,
    )
    sy3 = _draw_wrapped_lines(draw, r3_t, side_x + 22, r3_y0 + 18, side_title_font, INK_BLACK, 6, align="center", box_width=side_w - 44)
    _draw_wrapped_lines(draw, r3_b, side_x + 22, sy3 + 8, side_body_font, INK_DARK, 6, align="left", box_width=side_w - 44)
    n8_ym = (boxes[7][1] + boxes[7][3]) / 2.0
    _draw_dashed_line(draw, (main_x + main_w, n8_ym), (side_x, n8_ym), fill=INK_MUTED, width=3)

    return _finalize_png_bytes(img_2x, final_w, final_h)


# ---------------------------------------------------------------------------
# 4. 建设项目区域 16 方位全年及夏季风向玫瑰示意图
# ---------------------------------------------------------------------------
_CN_WIND_ALIASES: list[tuple[str, str]] = [
    # 16 方位中文全称优先（按长到短匹配）
    ("北东北", "NNE"),
    ("东北偏北", "NNE"),
    ("东东北", "ENE"),
    ("东北偏东", "ENE"),
    ("东南偏东", "ESE"),
    ("东偏南", "ESE"),
    ("东东南", "ESE"),
    ("东南偏南", "SSE"),
    ("南偏东", "SSE"),
    ("南东南", "SSE"),
    ("西南偏南", "SSW"),
    ("南偏西", "SSW"),
    ("南西南", "SSW"),
    ("西南偏西", "WSW"),
    ("西偏南", "WSW"),
    ("西西南", "WSW"),
    ("西北偏西", "WNW"),
    ("西偏北", "WNW"),
    ("西西北", "WNW"),
    ("西北偏北", "NNW"),
    ("北偏西", "NNW"),
    ("北西北", "NNW"),
    ("北偏东", "NNE"),
    # 8 方位
    ("东北", "NE"),
    ("东南", "SE"),
    ("西南", "SW"),
    ("西北", "NW"),
    # 4 主方位及偏某风
    ("偏东", "E"),
    ("偏南", "S"),
    ("偏西", "W"),
    ("偏北", "N"),
    ("东", "E"),
    ("南", "S"),
    ("西", "W"),
    ("北", "N"),
]

_EN_WIND_RE = re.compile(r"(?<![A-Z])(NNE|ENE|ESE|SSE|SSW|WSW|WNW|NNW|NE|SE|SW|NW|N|E|S|W)(?![A-Z])")


def _parse_wind_direction(text: str | None) -> str | None:
    """解析中文或英文 16 方位风向表达（如 '东南风' / '主导风向ESE' / '东南偏东风' / 'NE'）。"""
    if not text:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    upper = raw.upper()
    en_match = _EN_WIND_RE.search(upper)
    if en_match:
        return en_match.group(1)
    for cn_key, code in _CN_WIND_ALIASES:
        if cn_key in raw:
            return code
    return None


def _angular_dist_sectors(i: int, j: int) -> int:
    diff = abs(i - j) % 16
    return min(diff, 16 - diff)


def _build_wind_weights(
    dom_code: str,
    min_code: str,
    *,
    summer_dom_code: str | None = None,
    real_frequencies: dict[str, float] | None = None,
) -> tuple[list[float], list[float] | None, float]:
    """生成 16 方位极坐标绘图权重或真实风频（未传入真实统计数据时仅作相对方位权重，绝不虚构具体风频百分比）。"""
    if real_frequencies:
        ann: list[float] = []
        for code in COMPASS_16:
            ann.append(max(0.2, float(real_frequencies.get(code, 0.0))))
        max_scale = max(20.0, math.ceil(max(ann) / 5.0) * 5.0)
        return ann, None, max_scale

    dom_idx = COMPASS_16.index(dom_code)
    min_idx = COMPASS_16.index(min_code)

    annual: list[float] = []
    for i in range(16):
        d_dom = _angular_dist_sectors(i, dom_idx)
        d_min = _angular_dist_sectors(i, min_idx)
        val = 0.28 + 0.60 * math.exp(-(d_dom**2) / 3.0) - 0.16 * math.exp(-(d_min**2) / 1.4)
        val = max(0.10, min(0.92, val))
        annual.append(round(val, 3))
    annual[dom_idx] = 0.88
    annual[min_idx] = 0.12

    summer: list[float] | None = None
    if summer_dom_code is not None:
        s_idx = COMPASS_16.index(summer_dom_code)
        summer = []
        for i in range(16):
            d_sdom = _angular_dist_sectors(i, s_idx)
            d_min = _angular_dist_sectors(i, min_idx)
            s_val = 0.24 + 0.66 * math.exp(-(d_sdom**2) / 2.6) - 0.14 * math.exp(-(d_min**2) / 1.4)
            s_val = max(0.10, min(0.94, s_val))
            summer.append(round(s_val, 3))
        summer[s_idx] = 0.92
        summer[min_idx] = 0.11

    return annual, summer, 1.0


def render_wind_rose_png(
    dominant_wind: str | None,
    min_freq_wind: str | None,
    location_name: str = "",
    *,
    fig_label: str | None = None,
    summer_dominant_wind: str | None = None,
    wind_frequencies: dict[str, float] | None = None,
) -> bytes:
    """绘制《建设项目所在区域风向方位与最小频率风向关系玫瑰示意图》（零调试字样、零虚构风频百分比）。"""
    parsed_dom = _parse_wind_direction(dominant_wind)
    parsed_min = _parse_wind_direction(min_freq_wind)
    parsed_sum = _parse_wind_direction(summer_dominant_wind)

    has_dom_input = parsed_dom is not None
    has_min_input = parsed_min is not None
    dom_code = parsed_dom if parsed_dom is not None else "ESE"
    min_code = parsed_min if parsed_min is not None else ("WSW" if dom_code != "WSW" else "SW")

    has_real_freq = bool(wind_frequencies and any(v > 0 for v in wind_frequencies.values()))
    annual_vals, summer_vals, max_scale = _build_wind_weights(
        dom_code,
        min_code,
        summer_dom_code=parsed_sum,
        real_frequencies=wind_frequencies if has_real_freq else None,
    )

    final_w = 1800
    final_h = 1180
    w_2x = final_w * SS
    h_2x = final_h * SS
    img_2x, draw = _new_canvas(final_w, final_h)

    full_loc, short_loc = _clean_location_name(location_name)
    loc_suffix = f"（{short_loc}）" if short_loc else ""
    if full_loc:
        subtitle = f"建设项目厂址所在区域：{full_loc}"
    else:
        subtitle = "主导风向与最小频率风向方位关系示意（依据项目气象资料与 GBZ 1—2010 绘制）"

    title_core = (
        "建设项目区域 16 方位全年及夏季风向玫瑰图"
        if (parsed_sum is not None or has_real_freq)
        else "建设项目所在地主导风向与最小频率风向方位关系示意图"
    )
    lbl = _format_fig_label(fig_label, "图 2-1")
    foot_caption = (
        f"{lbl}  区域 16 方位风向频率玫瑰图"
        if has_real_freq
        else f"{lbl}  建设项目所在地主导风向与最小频率风向方位关系示意图"
    )

    top_y = _draw_outer_frame_and_title(
        draw,
        w_2x,
        h_2x,
        f"{title_core}{loc_suffix}",
        subtitle,
        foot_caption,
        "依据 GBZ 1—2010 第5.2条",
    )

    # 左侧极坐标玫瑰图区域
    cx = 920.0
    cy = top_y + (h_2x - 130 - top_y) * 0.48
    max_r = 630.0

    ring_font = _load_cjk_font(30, bold=False)
    dir_font = _load_cjk_font(38, bold=True)
    dir_sub_font = _load_cjk_font(31, bold=False)

    # 绘制 4 层等距极坐标参考环
    for step_idx in (1, 2, 3, 4):
        r = max_r * (step_idx / 4.0)
        bbox = [cx - r, cy - r, cx + r, cy + r]
        if step_idx == 4:
            draw.ellipse(bbox, outline=INK_BLACK, width=3)
        else:
            segs = 72
            for s in range(segs):
                if s % 2 == 1:
                    continue
                a0 = 2 * math.pi * s / segs
                a1 = 2 * math.pi * (s + 0.7) / segs
                draw.line(
                    [(cx + r * math.cos(a0), cy + r * math.sin(a0)), (cx + r * math.cos(a1), cy + r * math.sin(a1))],
                    fill=BORDER_LIGHT,
                    width=2,
                )

    # 绘制 16 方位辐射轴线及外圈方位标注
    for i, code in enumerate(COMPASS_16):
        theta = -math.pi / 2.0 + i * (2 * math.pi / 16.0)
        ux, uy = math.cos(theta), math.sin(theta)
        is_cardinal = code in ("N", "E", "S", "W")
        draw.line(
            [(cx, cy), (cx + max_r * ux, cy + max_r * uy)],
            fill=INK_DARK if is_cardinal else BORDER_LIGHT,
            width=3 if is_cardinal else 2,
        )
        lr = max_r + 60
        lx = cx + lr * ux
        ly = cy + lr * uy
        use_font = dir_font if is_cardinal or code in (dom_code, min_code, parsed_sum) else dir_sub_font
        label_str = code
        if code == "N":
            label_str = "N(北)"
        elif code == "E":
            label_str = "E(东)"
        elif code == "S":
            label_str = "S(南)"
        elif code == "W":
            label_str = "W(西)"
        tw, th = _measure_text(draw, label_str, use_font)
        draw.text((lx - tw / 2.0, ly - th / 2.0), label_str, font=use_font, fill=INK_BLACK if is_cardinal else INK_DARK)

    # 仅在传入真实风频统计数据时标注百分比刻度，绝不编造虚构百分比
    if has_real_freq:
        scale_theta = -math.pi / 2.0 + math.pi / 16.0
        for step_idx in (1, 2, 3, 4):
            pct_val = max_scale * (step_idx / 4.0)
            r = max_r * (step_idx / 4.0)
            sx = cx + r * math.cos(scale_theta) + 8
            sy = cy + r * math.sin(scale_theta) - 16
            lbl_pct = f"{pct_val:.0f}%"
            tw, th = _measure_text(draw, lbl_pct, ring_font)
            draw.rectangle([sx - 4, sy - 2, sx + tw + 4, sy + th + 2], fill=BG_WHITE)
            draw.text((sx, sy), lbl_pct, font=ring_font, fill=INK_MUTED)

    dom_idx = COMPASS_16.index(dom_code)
    min_idx = COMPASS_16.index(min_code)
    sum_pts: list[tuple[float, float]] = []
    if has_real_freq:
        ann_pts: list[tuple[float, float]] = []
        for i in range(16):
            theta = -math.pi / 2.0 + i * (2 * math.pi / 16.0)
            ra = max_r * (annual_vals[i] / max_scale)
            ann_pts.append((cx + ra * math.cos(theta), cy + ra * math.sin(theta)))
            if summer_vals is not None:
                rs = max_r * (summer_vals[i] / max_scale)
                sum_pts.append((cx + rs * math.cos(theta), cy + rs * math.sin(theta)))

        draw.polygon(ann_pts, fill="#ECEEF2")
        for step_idx in (1, 2, 3):
            r = max_r * (step_idx / 4.0)
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline="#CBD5E1", width=2)
        for i in range(16):
            theta = -math.pi / 2.0 + i * (2 * math.pi / 16.0)
            draw.line([(cx, cy), (cx + max_r * math.cos(theta), cy + max_r * math.sin(theta))], fill="#D1D5DB", width=1)

        if sum_pts:
            _draw_dashed_polygon(draw, sum_pts, fill=INK_DARK, width=5, dash_len=18.0, gap_len=10.0)
        draw.polygon(ann_pts, outline=INK_BLACK, width=6)

        for i, (ax, ay) in enumerate(ann_pts):
            if i == dom_idx:
                draw.ellipse([ax - 12, ay - 12, ax + 12, ay + 12], fill=INK_BLACK, outline=BG_WHITE, width=2)
            elif i == min_idx:
                draw.ellipse([ax - 11, ay - 11, ax + 11, ay + 11], fill=BG_WHITE, outline=INK_BLACK, width=4)
            else:
                draw.ellipse([ax - 5, ay - 5, ax + 5, ay + 5], fill=INK_BLACK)
    else:
        # 无逐方位风频统计表时，严禁绘制伪造 16 边形频率轮廓，仅绘制诚实的方位关系矢量箭头
        for step_idx in (1, 2, 3):
            r = max_r * (step_idx / 4.0)
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline="#CBD5E1", width=2)
        dom_theta = -math.pi / 2.0 + dom_idx * (2 * math.pi / 16.0)
        dom_tip = (cx + max_r * 0.84 * math.cos(dom_theta), cy + max_r * 0.84 * math.sin(dom_theta))
        _draw_arrow_line(draw, (cx, cy), dom_tip, fill=INK_BLACK, width=7, head_len=28.0)
        draw.ellipse([dom_tip[0] - 12, dom_tip[1] - 12, dom_tip[0] + 12, dom_tip[1] + 12], fill=INK_BLACK, outline=BG_WHITE, width=2)

        min_theta = -math.pi / 2.0 + min_idx * (2 * math.pi / 16.0)
        min_tip = (cx + max_r * 0.44 * math.cos(min_theta), cy + max_r * 0.44 * math.sin(min_theta))
        _draw_arrow_line(draw, (cx, cy), min_tip, fill=INK_DARK, width=5, dashed=True, head_len=24.0)
        draw.ellipse([min_tip[0] - 11, min_tip[1] - 11, min_tip[0] + 11, min_tip[1] + 11], fill=BG_WHITE, outline=INK_BLACK, width=4)

        if parsed_sum is not None:
            sum_idx = COMPASS_16.index(parsed_sum)
            sum_theta = -math.pi / 2.0 + sum_idx * (2 * math.pi / 16.0)
            sum_tip = (cx + max_r * 0.72 * math.cos(sum_theta), cy + max_r * 0.72 * math.sin(sum_theta))
            _draw_arrow_line(draw, (cx, cy), sum_tip, fill=INK_MUTED, width=5, dashed=True, head_len=24.0)
            sum_pts.append(sum_tip)

    # 玫瑰图正下方注释（无真实风频时不标注任何虚构百分比）
    note_font = _load_cjk_font(33, bold=True)
    sub_note_font = _load_cjk_font(29, bold=False)
    if has_real_freq:
        dom_note = (
            f"主导风向：{COMPASS_16_CN[dom_code]}（{annual_vals[dom_idx]:.1f}%）   "
            f"最小频率风向：{COMPASS_16_CN[min_code]}（{annual_vals[min_idx]:.1f}%）"
        )
        sub_note = "注：各方位风向频率依据气象统计实测资料标绘"
    else:
        dom_note = f"主导风向：{COMPASS_16_CN[dom_code]}     最小频率风向：{COMPASS_16_CN[min_code]}"
        sub_note = "注：主导风向与最小频率风向方位关系示意（原件未附逐方位风频统计表，不标具体百分比）"
    nw, _ = _measure_text(draw, dom_note, note_font)
    draw.text((cx - nw / 2.0, cy + max_r + 92), dom_note, font=note_font, fill=INK_BLACK)
    snw, _ = _measure_text(draw, sub_note, sub_note_font)
    draw.text((cx - snw / 2.0, cy + max_r + 140), sub_note, font=sub_note_font, fill=INK_DARK)

    # 右侧信息栏（均衡排布三框，消除右侧留白）
    panel_x = 1790
    panel_w = w_2x - 84 - panel_x
    p_title_font = _load_cjk_font(38, bold=True)
    p_body_font = _load_cjk_font(34, bold=False)
    p_small_font = _load_cjk_font(32, bold=False)

    # Box 1: 图例框
    b1_y0 = top_y + 12
    b1_h = 380 if sum_pts else 326
    b1_y1 = b1_y0 + b1_h
    draw.rectangle([panel_x, b1_y0, panel_x + panel_w, b1_y1], fill=FILL_SUBTLE, outline=INK_BLACK, width=3)
    draw.rectangle([panel_x, b1_y0, panel_x + panel_w, b1_y0 + 68], fill=FILL_HEADER, outline=INK_BLACK, width=3)
    draw.text((panel_x + 28, b1_y0 + 13), "一、图 例 说 明", font=p_title_font, fill=INK_BLACK)

    ly = b1_y0 + 94
    draw.line([(panel_x + 36, ly + 18), (panel_x + 148, ly + 18)], fill=INK_BLACK, width=6)
    draw.ellipse([panel_x + 86, ly + 12, panel_x + 98, ly + 24], fill=INK_BLACK)
    leg_main_lbl = "全年各方位风向频率分布（实线填充）" if has_real_freq else "主导风向与最小频率风向方位矢量（实/虚线箭头）"
    draw.text((panel_x + 172, ly), leg_main_lbl, font=p_body_font, fill=INK_BLACK)
    ly += 62
    if sum_pts and parsed_sum is not None:
        _draw_dashed_line(draw, (panel_x + 36, ly + 18), (panel_x + 148, ly + 18), fill=INK_DARK, width=5, dash_len=16, gap_len=9)
        draw.text((panel_x + 172, ly), f"夏季主导风向方位矢量：{COMPASS_16_CN[parsed_sum]}（虚线）", font=p_body_font, fill=INK_DARK)
        ly += 62
    draw.ellipse([panel_x + 56, ly + 7, panel_x + 80, ly + 31], fill=INK_BLACK)
    draw.text((panel_x + 172, ly), f"主导风向方位极值点：{COMPASS_16_CN[dom_code]}", font=p_body_font, fill=INK_BLACK)
    ly += 60
    draw.ellipse([panel_x + 56, ly + 7, panel_x + 80, ly + 31], fill=BG_WHITE, outline=INK_BLACK, width=4)
    draw.text((panel_x + 172, ly), f"最小频率风向方位点：{COMPASS_16_CN[min_code]}", font=p_body_font, fill=INK_BLACK)

    # Box 2: 气象风向参数框（彻底清除调试回显与地域硬编码）
    b2_y0 = b1_y1 + 32
    dom_status_txt = COMPASS_16_CN[dom_code] if has_dom_input else f"{COMPASS_16_CN[dom_code]}（按区域盛行风向示意，以当地气象站为准）"
    min_status_txt = COMPASS_16_CN[min_code] if has_min_input else f"{COMPASS_16_CN[min_code]}（按最小频率方位示意，以当地气象站为准）"
    b2_lines = [
        f"• 厂址所在区域：{full_loc or '建设项目规划工业园区'}",
        f"• 常年主导风向：{dom_status_txt}",
        f"• 全年最小频率风向：{min_status_txt}",
        (
            "• 标绘依据：依据气象部门逐方位实测风频统计表绘制"
            if has_real_freq
            else "• 标绘性质：主导风向与最小频率风向方位关系示意"
        ),
    ]
    if parsed_sum is not None:
        b2_lines.insert(2, f"• 夏季主导风向：{COMPASS_16_CN[parsed_sum]}")

    wrapped_b2: list[str] = []
    for ln in b2_lines:
        wrapped_b2.extend(_wrap_cjk_text(draw, ln, p_body_font, panel_w - 56))
    b2_lh = _font_line_height(draw, p_body_font) + 12
    b2_y1 = b2_y0 + 88 + len(wrapped_b2) * b2_lh + 24
    draw.rectangle([panel_x, b2_y0, panel_x + panel_w, b2_y1], fill=BG_WHITE, outline=INK_BLACK, width=3)
    draw.rectangle([panel_x, b2_y0, panel_x + panel_w, b2_y0 + 68], fill=FILL_HEADER, outline=INK_BLACK, width=3)
    draw.text((panel_x + 28, b2_y0 + 13), "二、风向特征与标绘说明", font=p_title_font, fill=INK_BLACK)
    _draw_wrapped_lines(draw, wrapped_b2, panel_x + 28, b2_y0 + 86, p_body_font, INK_DARK, 12)

    # Box 3: GBZ 1—2010 布局准则框
    b3_y0 = b2_y1 + 32
    gbz_lines_raw = [
        "【GBZ 1—2010《工业企业设计卫生标准》第5.2条总平面布置要求】",
        "1. 产生有害物质的生产区宜布置在当地全年最小频率风向的上风侧，使逸散气体吹向厂界外侧空旷地带；",
        "2. 非生产区（行政办公、生活服务用房）宜布置在当地全年最小频率风向的下风侧，并与产害装置保持卫生防护间距；",
        f"3. 结合本区域主导风向（{COMPASS_16_CN[dom_code]}）与最小频率风向（{COMPASS_16_CN[min_code]}），生产装置区与行政办公区须分区独立布置。",
    ]
    wrapped_b3: list[str] = []
    for ln in gbz_lines_raw:
        wrapped_b3.extend(_wrap_cjk_text(draw, ln, p_small_font, panel_w - 56))
    b3_lh = _font_line_height(draw, p_small_font) + 12
    b3_y1 = max(b3_y0 + 88 + len(wrapped_b3) * b3_lh + 24, h_2x - 138)
    _draw_dashed_rect(draw, (panel_x, b3_y0, panel_x + panel_w, b3_y1), outline=INK_BLACK, width=3, fill=FILL_SUBTLE)
    draw.rectangle([panel_x, b3_y0, panel_x + panel_w, b3_y0 + 68], fill=FILL_HEADER, outline=INK_BLACK, width=3)
    draw.text((panel_x + 28, b3_y0 + 13), "三、GBZ 1—2010 风向布置校核准则", font=p_title_font, fill=INK_BLACK)
    _draw_wrapped_lines(draw, wrapped_b3, panel_x + 28, b3_y0 + 86, p_small_font, INK_BLACK, 12)

    return _finalize_png_bytes(img_2x, final_w, final_h)


# ---------------------------------------------------------------------------
# 5. 跨行业通用单元操作流程图引擎 + 纯理化属性正交防护映射
# ---------------------------------------------------------------------------
_NON_PROCESS_NOISE_KEYWORDS: tuple[str, ...] = (
    "股权比例",
    "投资有限公司",
    "热力有限公司",
    "供热管网",
    "消防中队",
    "消防站",
    "电网",
    "供电能力",
    "天然气管道",
    "可供气量",
    "工业气体：",
    "液氮储罐",
    "液氮蒸发器",
    "压缩空气由企业空压站",
    "市政给水管网",
    "生活污水依托",
    "折标系数",
    "综合能耗计算通则",
    "为了便于识别",
    "分布一览表",
    "取消厂区现有",
    "产能由现有的",
    "因此对现有",
    "不改变原有",
    "物料平衡表",
    "工艺流程框图",
    "反应方程式",
    "注：HOROH",
    "拟新增各类设备",
)

_RAW_DUMP_STEP_NAME_RE = re.compile(
    r"(?:^工艺流程段|^工艺步骤\d+|分布一览表|生产工艺流程$|^拟建主体生产线$)"
)

_GBZ_FOOTNOTE_TAIL_RE = re.compile(r"(?<=[\u4e00-\u9fff）)])[a-f]$")
_GBZ_MID_FOOTNOTE_RE = re.compile(r"(?<=[\u4e00-\u9fff])[a-f](?=[（(]|$)")
_STATUS_BRACKET_RE = re.compile(
    r"［[^］]*］|\[(?:高毒|剧毒|致癌|致敏)[^\]]*\]|（(?:高毒|剧毒)）|\((?:高毒|剧毒)\)"
)

_NON_HAZARD_EXACT_TOKENS: frozenset[str] = frozenset(
    {
        "水",
        "纯水",
        "软水",
        "缩合水",
        "反应缩合水",
        "冷凝水",
        "水蒸气",
        "计量",
        "投料",
        "备料",
        "配料",
        "上料",
        "混料",
        "升温",
        "加热",
        "搅拌",
        "反应",
        "稀释",
        "兑稀",
        "调整",
        "调配",
        "过滤",
        "压滤",
        "冷却",
        "干燥",
        "烘干",
        "涂布",
        "辊压",
        "模切",
        "挤出",
        "注塑",
        "分条",
        "压孔",
        "收卷",
        "焊接",
        "车削",
        "打磨",
        "喷涂",
        "发酵",
        "注液",
        "化成",
        "组装",
        "测试",
        "检验",
        "灌装",
        "分装",
        "包装",
        "入库",
        "反应釜",
        "调整槽",
        "中间槽",
        "稀释槽",
        "储罐",
        "储槽",
        "生产线",
        "生产工艺",
        "工艺流程",
    }
)

_NON_HAZARD_EQUIP_PRODUCT_SUFFIXES: tuple[str, ...] = (
    "反应釜",
    "搅拌釜",
    "冷却釜",
    "调整槽",
    "中间槽",
    "稀释槽",
    "高位槽",
    "溶解地槽",
    "吸收塔",
    "水洗塔",
    "碱洗塔",
    "喷淋塔",
    "储罐",
    "储槽",
    "压滤机",
    "抽滤机",
    "过滤器",
    "冷凝器",
    "分离器",
    "蒸发器",
    "挤出线",
    "挤出机",
    "注塑机",
    "涂布机",
    "辊压机",
    "模切机",
    "注液机",
    "分条机",
    "压孔机",
    "卷收机",
    "试验机",
    "试验箱",
    "包装机",
    "灌装机",
    "封口机",
    "分装机",
    "车床",
    "铣床",
    "焊机",
    "抛丸机",
    "打磨机",
    "发酵罐",
    "生产线",
    "生产装置",
    "塑料粒子",
    "聚酯树脂",
    "不饱和聚酯",
    "多元醇",
    "丙烯酸树脂",
    "缩合水",
    "热熔胶",
    "塑料载带",
    "锂电池",
)

_VALID_HAZARD_SUFFIXES: tuple[str, ...] = (
    "粉尘",
    "烟尘",
    "磨尘",
    "尘",
    "烟",
    "雾",
    "气",
    "废气",
    "蒸气",
    "毒物",
    "辐射",
    "噪声",
    "高温",
    "振动",
    "电场",
    "磁场",
)

_SECONDARY_MAINT_HAZARDS: tuple[str, ...] = (
    "锑",
    "锰",
    "电焊",
    "焊烟",
    "臭氧",
    "工频",
    "紫外",
    "六价铬",
    "硫化氢",
    "一氧化碳",
    "氨",
)

# 理化分类词典（纯物理相态与化学属性，零企业/窄行业硬编码）
_DUST_AEROSOL_KWS: tuple[str, ...] = (
    "粉尘",
    "矽尘",
    "煤尘",
    "石棉",
    "水泥",
    "炭黑",
    "石墨",
    "滑石",
    "云母",
    "木粉",
    "棉尘",
    "磨尘",
    "金属尘",
    "烟尘",
    "颗粒物",
    "气溶胶",
    "白炭黑",
    "二氧化硅",
    "石灰石",
    "碳酸钙",
    "氧化钙",
    "生石灰",
    "氧化铝",
    "玻璃纤维",
    "银粉",
)

_WELDING_FUME_KWS: tuple[str, ...] = (
    "电焊烟尘",
    "焊烟",
    "焊接烟尘",
)

_INORGANIC_ACID_ALKALI_GAS_KWS: tuple[str, ...] = (
    "氟化氢",
    "氢氟酸",
    "氟及其化合物",
    "氟化物",
    "氟硼酸",
    "六氟磷酸锂",
    "五氯化磷",
    "三氯氧磷",
    "氯化氢",
    "盐酸",
    "硫酸",
    "三氧化硫",
    "硝酸",
    "氮氧化物",
    "一氧化氮",
    "二氧化氮",
    "磷酸",
    "混酸",
    "酸雾",
    "氨",
    "二氧化硫",
    "SO2",
    "氯气",
    "氰化氢",
    "氰化物",
    "硫化氢",
    "磷化氢",
    "砷化氢",
    "氢氧化钠",
    "氢氧化钾",
    "碳酸钠",
    "碱雾",
    "HF",
    "HCl",
)

_VOLATILE_ORGANIC_KWS: tuple[str, ...] = (
    "醇",
    "甲醇",
    "乙醇",
    "异丙醇",
    "乙二醇",
    "丙二醇",
    "丁醇",
    "酯",
    "乙酸乙酯",
    "乙酸丁酯",
    "碳酸二甲酯",
    "碳酸甲乙酯",
    "碳酸二乙酯",
    "丙烯酸",
    "甲基丙烯酸",
    "酸酐",
    "顺丁烯二酸酐",
    "马来酸酐",
    "邻苯二甲酸酐",
    "酮",
    "丙酮",
    "丁酮",
    "甲乙酮",
    "环己酮",
    "甲基异丁基甲酮",
    "苯",
    "甲苯",
    "二甲苯",
    "乙苯",
    "苯乙烯",
    "苯酚",
    "苯胺",
    "烯",
    "丙烯腈",
    "丁二烯",
    "氯乙烯",
    "三氯乙烯",
    "四氯乙烯",
    "烷",
    "正己烷",
    "环己烷",
    "二氯甲烷",
    "三氯甲烷",
    "二氯乙烷",
    "环氧乙烷",
    "环氧丙烷",
    "环氧氯丙烷",
    "四氢呋喃",
    "二噁烷",
    "异氰酸酯",
    "二异氰酸酯",
    "TDI",
    "MDI",
    "HDI",
    "吡咯烷酮",
    "NMP",
    "二甲基甲酰胺",
    "DMF",
    "二甲基乙酰胺",
    "DMAC",
    "二甲基亚砜",
    "DMSO",
    "松油醇",
    "二乙二醇丁醚",
    "乙二醇乙醚",
    "甲醛",
    "乙醛",
    "糠醛",
    "非甲烷总烃",
    "总挥发性有机",
    "VOC",
    "有机废气",
    "有机热解气",
    "热熔塑料降解",
    "溶剂汽油",
    "抽余油",
    "松节油",
)

_UV_LASER_EMF_KWS: tuple[str, ...] = (
    "紫外辐射",
    "紫外线",
    "激光辐射",
    "激光",
    "高频电磁场",
    "超高频辐射",
    "微波辐射",
    "工频电场",
    "电磁场",
    "电磁辐射",
)


@dataclass(frozen=True)
class _UnitOpSpec:
    """跨行业通用工业单元操作词典原语。"""

    op_id: str
    phase_order: int
    default_title: str
    triggers: tuple[str, ...]
    equip_triggers: tuple[str, ...]
    enclosure: EnclosureLevel
    is_auxiliary: bool = False


# 覆盖化工、新能源锂电、光伏浆料、机械机加工/焊接/涂装、橡塑成型、生物医药、半导体电子等全工业门类的通用单元操作词典
# 铁律：严禁在 default_title 中硬塞未经原文触发的窄化工艺词（如“灭菌”、“聚合”、“萃取精馏”、“电镀”等）！
_UNIT_OP_LEXICON: tuple[_UnitOpSpec, ...] = (
    _UnitOpSpec(
        "prep_weigh_feed",
        10,
        "原辅料备料与计量投料",
        ("备料", "拆袋", "称量", "配料", "配比", "领料", "人工投料", "粉体原料", "固体加料", "投料"),
        ("投料站", "投料系统", "配料秤", "计量秤", "自动上料机", "倒料车"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
        is_auxiliary=True,
    ),
    _UnitOpSpec(
        "dissolve_pump_charge",
        14,
        "溶解调液与密闭泵送进料",
        ("溶解地槽", "蒸汽溶解", "泵浦", "计量打入", "加料槽", "高位槽", "液体料", "进料", "加料"),
        ("溶解地槽", "高位槽", "计量泵", "耐酸泵", "送料泵"),
        EnclosureLevel.FULL_CLOSED_DCS,
        is_auxiliary=True,
    ),
    _UnitOpSpec(
        "slurry_disperse_grind_mix",
        18,
        "打浆分散与研磨混料",
        ("匀浆", "打浆", "制浆", "分散", "砂磨", "球磨", "三辊研磨", "研磨", "混料", "混合", "混炼", "捏合"),
        ("匀浆机", "分散机", "砂磨机", "球磨机", "三辊机", "混料机", "高混机", "配混料斗"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "bio_sterilize",
        20,
        "高温灭菌与培养基预处理",
        ("配料灭菌", "蒸汽灭菌", "高温灭菌", "湿热灭菌", "灭菌"),
        ("灭菌柜", "连消塔"),
        EnclosureLevel.FULL_CLOSED_DCS,
        is_auxiliary=True,
    ),
    _UnitOpSpec(
        "dehydrate_degas_vac",
        22,
        "真空脱水与脱泡预处理",
        ("真空除水", "搅拌除水", "除水", "脱水", "抽真空", "真空脱泡", "脱泡"),
        ("真空泵", "气液分离罐"),
        EnclosureLevel.FULL_CLOSED_DCS,
        is_auxiliary=True,
    ),
    _UnitOpSpec(
        "smelt_cast_forge",
        26,
        "熔炼浇铸与热处理",
        ("熔炼", "熔化", "浇铸", "压铸", "锻造", "退火", "淬火", "回火", "热处理", "烧结"),
        ("中频炉", "熔炼炉", "压铸机", "锻压机", "热处理炉", "烧结炉"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "polymerize_polycondense",
        29,
        "聚合与缩聚反应",
        ("缩聚", "聚合", "预聚", "共聚"),
        ("聚合釜",),
        EnclosureLevel.FULL_CLOSED_DCS,
    ),
    _UnitOpSpec(
        "chem_react_synthesis",
        30,
        "化学反应与合成转化",
        ("酯化", "缩合", "复分解", "合成反应", "催化反应", "加氢", "裂解", "进行反应", "升温反应", "反应"),
        ("反应釜", "合成釜"),
        EnclosureLevel.FULL_CLOSED_DCS,
    ),
    _UnitOpSpec(
        "acidolysis_gas_absorb",
        32,
        "水洗吸收与气液传质",
        ("酸解", "三级水吸收", "一级水吸收", "水吸收", "水洗吸收", "逆流吸收", "加盐酸"),
        ("酸解反应釜", "三级水洗塔", "水吸收塔", "吸收塔"),
        EnclosureLevel.FULL_CLOSED_DCS,
    ),
    _UnitOpSpec(
        "neutralize_alkali_scrub",
        35,
        "酸碱中和与水洗碱洗",
        ("中和", "二级碱洗", "碱洗", "水洗后", "喷淋吸收", "调节pH"),
        ("中和池", "中和槽", "碱洗塔", "水洗塔", "喷淋塔"),
        EnclosureLevel.FULL_CLOSED_DCS,
    ),
    _UnitOpSpec(
        "bio_fermentation",
        36,
        "生物发酵与细胞培养",
        ("发酵培养", "发酵", "种子培养", "细胞培养", "接种", "酶解", "生物转化"),
        ("发酵罐", "种子罐", "生物反应器"),
        EnclosureLevel.FULL_CLOSED_DCS,
    ),
    _UnitOpSpec(
        "semi_litho_etch_deposition",
        37,
        "光刻显影与刻蚀沉积",
        ("光刻", "显影", "干法刻蚀", "湿法刻蚀", "等离子刻蚀", "刻蚀", "蚀刻", "气相沉积", "CVD", "PVD", "离子注入", "去胶"),
        ("光刻机", "刻蚀机", "刻蚀槽", "沉积炉", "离子注入机"),
        EnclosureLevel.FULL_CLOSED_DCS,
    ),
    _UnitOpSpec(
        "coating_baking",
        38,
        "涂布与烘道烘干",
        ("涂布烘干", "狭缝涂布", "极片涂布", "涂布", "刮涂", "烘道"),
        ("涂布机", "烘道"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "calender_die_cut_wind",
        40,
        "辊压压延与模切成型",
        ("辊压模切", "辊压", "压延", "冷压", "模切", "极耳成型", "制片", "卷绕", "叠片"),
        ("辊压机", "模切机", "卷绕机", "叠片机"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "melt_extrusion_molding",
        41,
        "热熔塑化成型",
        ("热熔挤出", "熔融混炼挤出", "熔融挤出", "挤出", "热熔", "塑化", "注塑", "吹膜", "吹塑", "拉条"),
        ("挤出线", "挤出机", "双螺杆挤出机", "注塑机", "吹膜机"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "machining_cutting",
        42,
        "精密机加工与切削",
        ("数控车削", "机加工", "车削", "铣削", "钻削", "镗削", "磨削", "切削", "CNC加工"),
        ("数控车床", "车床", "铣床", "加工中心", "钻床", "镗床"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "stamping_punching",
        43,
        "冲压剪切与连续压孔",
        ("冲压", "压孔", "折弯", "冲裁", "剪切成型"),
        ("压孔机", "冲床", "冲压机", "折弯机", "剪板机"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "welding_brazing",
        45,
        "焊接钎焊与热切割",
        ("氩弧焊接", "二保焊", "激光焊接", "激光焊", "氩弧焊", "电弧焊", "钎焊", "点焊", "焊接", "等离子切割"),
        ("氩弧焊机", "二保焊机", "激光焊机", "电焊机", "焊接机器人", "焊机"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "blasting_grinding_polishing",
        47,
        "表面清理与打磨抛光",
        ("抛丸打磨", "抛丸", "喷砂", "打磨", "抛光", "去毛刺", "砂轮磨削"),
        ("抛丸机", "喷砂机", "打磨机", "抛光机", "砂轮机"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "ultrasonic_rinse_clean",
        48,
        "清洗漂洗与溶剂洗釜",
        ("超声波清洗", "纯水清洗", "清洗甩干", "纯水水洗", "洗釜", "设备清洗"),
        ("超声波清洗机", "清洗过滤器"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
        is_auxiliary=True,
    ),
    _UnitOpSpec(
        "pickling_plating_surface",
        49,
        "酸洗脱脂与表面处理",
        ("酸洗", "脱脂", "磷化", "钝化", "电镀", "阳极氧化", "表面处理"),
        ("酸洗槽", "电镀槽", "磷化线"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "spraying_curing",
        50,
        "涂装喷涂与烘烤固化",
        ("静电喷涂", "喷涂", "喷漆", "喷粉", "刷漆", "浸漆", "涂装", "烘烤固化", "UV固化", "固化"),
        ("喷涂房", "喷漆房", "静电喷涂线", "固化炉"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "condense_cool_discharge",
        52,
        "冷凝分离与降温出料",
        ("油水分离", "冷凝", "冷却拉条", "冷却釜", "冷却", "降温", "压出", "压料至中间槽", "出料"),
        ("冷凝器", "油水分离器", "冷却釜", "冷却器", "冷却辊"),
        EnclosureLevel.FULL_CLOSED_DCS,
        is_auxiliary=True,
    ),
    _UnitOpSpec(
        "filter_centrifuge_separate",
        55,
        "压滤抽滤与固液分离",
        ("板框压滤", "抽滤洗涤", "压滤", "抽滤", "离心分离", "离心", "精密过滤", "袋式过滤", "过滤", "静置沉淀", "筛分"),
        ("板框压滤机", "压滤机", "抽滤机", "离心机", "产品过滤器", "袋式过滤器", "振动筛"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "extract_separate",
        56,
        "溶剂萃取分离",
        ("溶剂萃取", "萃取分离", "萃取"),
        ("萃取塔",),
        EnclosureLevel.FULL_CLOSED_DCS,
    ),
    _UnitOpSpec(
        "rectify_distill",
        57,
        "精馏与蒸馏提纯",
        ("减压精馏", "精馏", "蒸馏", "汽提"),
        ("精馏塔",),
        EnclosureLevel.FULL_CLOSED_DCS,
    ),
    _UnitOpSpec(
        "evaporate_concentrate",
        58,
        "蒸发浓缩",
        ("MVR蒸发", "MVR", "蒸发器", "蒸发浓缩", "减压浓缩", "浓缩"),
        ("MVR蒸发器", "蒸发器"),
        EnclosureLevel.FULL_CLOSED_DCS,
    ),
    _UnitOpSpec(
        "vacuum_spray_dry_granulate",
        60,
        "脱水干燥",
        ("真空干燥", "喷雾干燥", "流化床干燥", "风干脱水", "烘干", "干燥", "制粒", "造粒"),
        ("真空干燥箱", "喷雾干燥塔", "干燥机", "烘箱", "制粒机"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "dilute_blend_adjust",
        64,
        "稀释兑稀与调配均质",
        ("稀释槽", "兑稀", "稀释", "调整槽", "调黏", "调配", "调酸", "均质"),
        ("稀释槽", "兑稀釜", "调整槽", "调配槽", "中间槽"),
        EnclosureLevel.FULL_CLOSED_DCS,
    ),
    _UnitOpSpec(
        "electrolyte_inject_formation",
        68,
        "电解液注液与化成定容",
        ("注液化成", "注液", "化成", "分容", "老化", "除气封口"),
        ("注液机", "化成柜", "分容柜", "老化房"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "slit_wind_assemble",
        72,
        "精密分切收卷与组装",
        ("分条", "分切", "切粒", "收卷", "卷收", "总装", "组装", "装配"),
        ("分条机", "分切机", "切粒机", "卷收机", "收卷机", "装配线"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
    _UnitOpSpec(
        "test_inspect_sample",
        76,
        "取样化验与性能测试",
        ("水压测试", "气密测试", "电性能测试", "取样检测", "取样", "测试", "物性试验", "原料试验", "检验", "质检"),
        ("水压试验台", "测试台", "原料试验机", "恒温恒湿试验箱", "密闭取样阀"),
        EnclosureLevel.MANUAL_INTERMITTENT,
        is_auxiliary=True,
    ),
    _UnitOpSpec(
        "tank_storage",
        79,
        "储罐/储槽密闭储存",
        ("泵入厂区", "泵入氯化钾", "氢氟酸储罐", "氯化钙储槽", "溶液储槽", "成品储槽", "储罐储存"),
        ("储罐", "储槽"),
        EnclosureLevel.FULL_CLOSED_DCS,
        is_auxiliary=True,
    ),
    _UnitOpSpec(
        "fill_pack_warehouse_dispatch",
        84,
        "定量灌装分包装与储运",
        ("灌装", "分包装", "分包", "分装", "装车外售", "装车", "称重包装", "自动包装", "包装入库", "成品储运", "封口", "包装", "入库"),
        ("自动灌装机", "灌装机", "分装机", "压盘机", "真空封口机", "包装机", "装车鹤管"),
        EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
    ),
)

# 严格限定工业设备名词前缀（仅允许标准位号+合法技术定语，彻底杜绝把“打开反应釜/工将物料依次投到反应釜/加入到反应釜”当设备！）
_EQUIP_EXTRACT_RE = re.compile(
    r"((?:[A-Z]{1,4}-?\d{2,5}[A-Z]?|\d+#|TIG)?"
    r"(?:不锈钢|搪瓷|防爆|全自动|半自动|密闭|真空|双行星|双螺杆|板框|袋式|产品|清洗|三级|二级|一级|多级|"
    r"酸解|合成|聚合|MVR|高压|激光|氩弧|二保|静电|超声波|恒温恒湿|恒温|氢氟酸|氯化钙|氯化钾|混酸|碳酸钙|氟化锂)?"
    r"(?:水吸收塔|水洗塔|碱洗塔|吸收塔|喷淋塔|精馏塔|萃取塔|板框压滤机|压滤机|抽滤机|离心机|袋式过滤器|过滤器|"
    r"MVR蒸发器|蒸发器|真空干燥箱|恒温恒湿试验箱|恒温干燥箱|干燥机|干燥箱|烘箱|制粒机|发酵罐|种子罐|灭菌柜|"
    r"反应釜|搅拌釜|合成釜|聚合釜|冷却釜|兑稀釜|稀释槽|调整槽|调配槽|中间槽|高位槽|溶解地槽|中和池|中和槽|酸洗槽|电镀槽|刻蚀槽|"
    r"冷凝器|油水分离器|气液分离罐|匀浆机|分散机|砂磨机|球磨机|三辊研磨机|三辊机|混料机|高混机|"
    r"涂布烘道|涂布机|烘道|辊压机|模切机|注液机|化成柜|分容柜|挤出线|挤出机|注塑机|吹膜机|"
    r"分条机|分切机|切粒机|压孔机|冲压机|卷收机|收卷机|压盘机|手套箱|"
    r"数控车床|加工中心|车床|铣床|氩弧焊机|二保焊机|激光焊机|电焊机|焊机|抛丸机|喷砂机|打磨机|"
    r"喷涂房|喷漆房|静电喷涂线|固化炉|刻蚀机|光刻机|水压试验台|原料试验机|拉力试验机|"
    r"灌装机|分装机|真空封口机|封口机|包装机|氢氟酸储罐|氯化钙储罐|氯化钙储槽|溶液储槽|储罐|储槽|装车鹤管|真空泵|计量泵|电子秤))"
)

_TEMP_COND_RE = re.compile(r"(?:-?\d+(?:\.\d+)?\s*[~～\-—至]\s*)?-?\d+(?:\.\d+)?\s*℃")
_PRESS_COND_RE = re.compile(
    r"(?:负压\s*-\d+(?:\.\d+)?\s*(?:MPa|kPa|mmHg)|-\d+\s*mmHg|\d+(?:\.\d+)?\s*(?:~|～|-)\s*\d+(?:\.\d+)?\s*MPa|"
    r"\d+(?:\.\d+)?\s*MPa|常压|微负压|负压|真空|N2保护|氮气保护|低压蒸汽)"
)

# 化学反应方程式（如 CaCO3+2HCl=CaCl2+H2O+CO2↑ / Na2B4O7+4KCl+16HF→4KBF4+2NaCl+2HCl↑+7H2O）
_CHEM_EQ_EXTRACT_RE = re.compile(
    r"((?:[0-9]*[A-Z][A-Za-z0-9()·]*\s*\+\s*)+[0-9]*[A-Z][A-Za-z0-9()·]*\s*(?:=|＝|→|->|⇌)\s*"
    r"[0-9]*[A-Z][A-Za-z0-9()↑↓·]*(?:\s*\+\s*[0-9]*[A-Z][A-Za-z0-9()↑↓·]*)*)"
)
_MECH_SENTENCE_RE = re.compile(
    r"([^。；;\n]{4,48}?(?:反应原理为|在[^。；;，,]{2,18}下发生[\u4e00-\u9fff]{2,8}反应|发生[\u4e00-\u9fff]{2,8}反应生成)[^。；;\n]{2,36})"
)


def _clean_hazard_label(raw: str) -> str:
    """清洗危害因素名称：剥离［高毒］/（高毒）状态签、规范化括号与空格、消除 GBZ 2.1 词条尾部表注角标。"""
    if not raw:
        return ""
    s = _STATUS_BRACKET_RE.sub("", str(raw)).strip()
    s = _normalize_diagram_text(s).strip(" ，,、；;。:")
    s = re.sub(r"（按\s*([A-Za-z0-9]+)\s*计）", r"（按\1计）", s)
    s = _GBZ_MID_FOOTNOTE_RE.sub("", s)
    s = _GBZ_FOOTNOTE_TAIL_RE.sub("", s)
    return s.strip()


def _is_non_hazard_interference(label: str) -> bool:
    """剔除误混入候选危害列表的设备名、工序动作词或产品名干扰。"""
    if not label:
        return True
    stem = re.sub(r"（[^）]*）|\([^)]*\)", "", label).strip()
    if not stem or len(stem) > 30:
        return True
    if stem in _NON_HAZARD_EXACT_TOKENS:
        return True
    if any(stem.endswith(vs) for vs in _VALID_HAZARD_SUFFIXES):
        return False
    if stem.endswith(_NON_HAZARD_EQUIP_PRODUCT_SUFFIXES):
        return True
    return False


def _clean_process_line_title(raw_name: str) -> str:
    """剥离产线名末尾已有的 '生产工艺流程' / '工艺流程分析' 等后缀，防图题叠字。"""
    s = _normalize_diagram_text(raw_name).strip()
    cleaned = re.sub(r"(?:生产)?工艺流程(?:分析|简述|框图|示意图|图)?$", "", s).strip()
    return cleaned or s


def _condense_step_text(text: str, max_chars: int = 66) -> str:
    """精炼单步工艺描述为 ≤max_chars 的紧凑工程短语，去除 PDF 断字空格，完整保留成对右括号且绝不留半截括号。"""
    s = _normalize_diagram_text(text)
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    # 剥离末尾孤立章节/检测引导空标题（如 "检测工艺流程： 工艺中涉及部分成品的检测工序，均属于物理性检测："）
    s = re.sub(r"(?:检测|辅助|检验)工艺流程[：:][^。]*?[：:]\s*$", "", s)
    s = re.sub(r"^.*?(?:生产)?工艺流程(?:简述|如下|为|见图[^\s。；;]*)[：:\s]*(?:\d+\s*[、.]?\s*)?", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ，,、；;。:|")
    s = _balance_parentheses(s)
    if len(s) <= max_chars:
        return s
    cut = s[:max_chars]
    for sep in ("。", "；", "，", "、", " "):
        pos = cut.rfind(sep)
        if pos >= max_chars * 0.52:
            res = _balance_parentheses(cut[:pos].rstrip(" ，,、；;。"))
            return res + "。"
    res = _balance_parentheses(cut.rstrip(" ，,、；;。"))
    return res


def _extract_reaction_mechanisms(raw_text: str) -> list[str]:
    """在剥离公式前，从工艺原文通用提取化学反应方程式或反应机理简述。"""
    if not raw_text:
        return []
    s = _normalize_diagram_text(raw_text)
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    found: list[str] = []
    for m in _CHEM_EQ_EXTRACT_RE.finditer(s):
        eq = re.sub(r"\s+", " ", m.group(1)).strip()
        if len(eq) >= 7 and eq not in found:
            found.append(eq)
    for m in _MECH_SENTENCE_RE.finditer(s):
        mech = m.group(1).strip(" ，,、；;。:")
        mech = re.sub(r"^.*?反应原理为", "", mech).strip(" ：:")
        if 6 <= len(mech) <= 54 and not any(nk in mech for nk in _NON_PROCESS_NOISE_KEYWORDS):
            if mech not in found:
                found.append(mech)
    return found[:4]


def _extract_operating_conditions(text: str) -> str | None:
    """通用提取文本中的温度、压力/真空、保护气等关键工况参数。"""
    if not text:
        return None
    norm = _normalize_diagram_text(text)
    parts: list[str] = []
    for m in _TEMP_COND_RE.finditer(norm):
        val = re.sub(r"\s+", "", m.group(0))
        if val not in parts:
            parts.append(val)
    for m in _PRESS_COND_RE.finditer(norm):
        val = re.sub(r"\s+", "", m.group(0))
        if val not in parts:
            parts.append(val)
    if not parts:
        return None
    return "，".join(parts[:3])


_UTILITY_STORAGE_EQUIP_NOISE: tuple[str, ...] = (
    "液氮储罐",
    "液氮蒸发器",
    "热媒锅炉",
    "柴油发电机",
    "消防水泵",
)


def _extract_equipment_mentions(text: str, limit: int = 3, *, exclude_utility: bool = True) -> list[str]:
    """通用提取文本中真实的工业设备名词（彻底杜绝捕获动词短语如 '打开反应釜'、'加入到反应釜'）。"""
    if not text:
        return []
    norm = _normalize_diagram_text(text)
    out: list[str] = []
    for m in _EQUIP_EXTRACT_RE.finditer(norm):
        eq = m.group(1).strip()
        if exclude_utility and any(un in eq for un in _UTILITY_STORAGE_EQUIP_NOISE):
            continue
        if len(eq) >= 2 and eq not in out:
            out.append(eq)
        if len(out) >= limit:
            break
    return out


def _sanitize_equipment_list(raw_equips: list[str], fallback_text: str = "", limit: int = 3) -> list[str]:
    """清洗设备列表中的动词残片与公辅储罐干扰，仅保留纯正设备名词。"""
    cleaned: list[str] = []
    for raw_e in raw_equips:
        if not raw_e or not str(raw_e).strip():
            continue
        extracted = _extract_equipment_mentions(str(raw_e), limit=2)
        if extracted:
            for item in extracted:
                if item not in cleaned:
                    cleaned.append(item)
        else:
            cand = _normalize_diagram_text(str(raw_e)).strip()
            if (
                2 <= len(cand) <= 16
                and not any(v in cand for v in ("打开", "盖上", "加入", "投到", "依次", "再向", "进入", "转入", "将物料"))
                and not any(un in cand for un in _UTILITY_STORAGE_EQUIP_NOISE)
                and cand not in cleaned
            ):
                cleaned.append(cand)
        if len(cleaned) >= limit:
            break
    if not cleaned and fallback_text:
        cleaned = _extract_equipment_mentions(fallback_text, limit=limit)
    return cleaned[:limit]


def _clean_raw_process_blob(raw_text: str) -> list[str]:
    """清理 PDF 原文噪声（页码章节残片如 '79064.496 10.2'、引导空句如 '生产工艺流程如下： 1'、公辅储罐段），返回干净工艺子句列表。"""
    s = _normalize_diagram_text(raw_text)
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    # 剥离 PDF 页码+章节号残片（如 "79064.496 10.2"、"496 10.2"）
    s = re.sub(r"\b\d+(?:\.\d+)?\s+\d+\.\d+(?:\.\d+)?\b", "。", s)
    # 剥离重复出现的公司名+项目名页眉与图号引用
    s = re.sub(r"[\u4e00-\u9fff]{2,14}(?:有限公司|股份有限公司)\s*[\u4e00-\u9fff、，,（）()]{4,40}项目", "。", s)
    s = re.sub(r"图\d+(?:\.\d+)*-\d+[^\n。；;]{0,40}", "。", s)
    # 将段落内嵌编号小标题（如 "1、氢氟酸工艺流程简述"、"1、反应原理"、"主要反应方程式如下："）转为分句边界
    s = re.sub(
        r"(?:[（(]?\d+[)）、.]\s*)?(?:[\u4e00-\u9fff]{0,12}(?:生产)?工艺流程简述|反应原理|主要反应方程式如下|化学反应方程式)[：:\s]*",
        "。",
        s,
    )
    s = re.sub(r"[^。；;\n]{0,36}?生产工艺流程(?:如下|为|见)[：:\s]*(?:\d+\s*[、.]?)?", "。", s)
    s = re.sub(r"(?:检测|辅助)工艺流程[：:][^。；;\n]*?(?:均属于物理性检测)?[：:]?", "。", s)
    # 剥离独立化学反应方程式（已由 _extract_reaction_mechanisms 单独提取保存）
    s = _CHEM_EQ_EXTRACT_RE.sub("。", s)
    s = re.sub(r"\s+", " ", s)

    clauses: list[str] = []
    for seg in re.split(r"[。；;\n]+", s):
        c = seg.strip()
        c = re.sub(r"^(?:[（(]?\d+[)）、.]|[①②③④⑤⑥⑦⑧⑨⑩])\s*", "", c).strip(" ，,、；;：:")
        c = re.sub(r"^\d+(?:\.\d+)+\s*", "", c).strip(" ，,、；;：:")
        if len(c) < 4:
            continue
        if any(nk in c for nk in _NON_PROCESS_NOISE_KEYWORDS):
            continue
        cjk_cnt = sum(1 for ch in c if "\u4e00" <= ch <= "\u9fff")
        if cjk_cnt < 3:
            continue
        if re.search(r"(?:生产)?工艺流程(?:简述|分析|如下)?$", c) and len(c) <= 22:
            continue
        c = _balance_parentheses(c)
        if c and c not in clauses:
            clauses.append(c)
    return clauses


def _is_clean_structured_steps(steps: list[ProcessStep]) -> bool:
    """判断 line.steps 是否已包含 ≥3 个干净有效的真实工序节点（保留真实长工艺段落如示例化工A/示例胶粘剂D/示例材料B）。"""
    if len(steps) < 3:
        return False
    valid_cnt = 0
    for st in steps:
        nm = (st.name or "").strip()
        if not nm or len(nm) > 28 or _RAW_DUMP_STEP_NAME_RE.search(nm):
            return False
        if re.match(r"^\d+[、.]", nm) and "工艺流程" in nm:
            return False
        blob = f"{nm} {st.description or ''}"
        if any(nk in blob for nk in ("股权比例", "热力有限公司", "消防中队")):
            return False
        if len(st.description or "") > 1200:
            return False
        valid_cnt += 1
    return valid_cnt >= 3


def _sanitize_reaction_text(rxn: str | None, step_name: str, step_desc: str) -> str | None:
    """清洗单步反应机理：剔除未经原文触发的伪模板词（如 MVR 蒸发被塞入 '精馏'）。"""
    if not rxn or not rxn.strip():
        return None
    s = _normalize_diagram_text(rxn).strip()
    ctx = f"{step_name} {step_desc}"
    if "精馏" in s and "精馏" not in ctx:
        s = s.replace("/精馏", "").replace("精馏", "")
    if "萃取" in s and "萃取" not in ctx:
        s = s.replace("/萃取", "").replace("萃取", "")
    if "灭菌" in s and "灭菌" not in ctx:
        s = s.replace("灭菌", "脱水")
    return _condense_step_text(s, 54).rstrip("。")


def _enrich_step_name_and_summary(name: str, desc: str) -> tuple[str, str]:
    """保留原文关键暴露节点（取样、加催化剂、洁净房分包装、兑稀），避免在精炼标题或截断摘要时丢失。"""
    clean_nm = _condense_step_text(name, 20).rstrip("。…")
    clean_desc_raw = _normalize_diagram_text(desc)
    clean_desc_raw = re.sub(r"(?:检测|辅助)工艺流程[：:].*$", "", clean_desc_raw).strip()

    # 1) 压出步骤内嵌取样与加催化剂（如示例胶粘剂D）
    if "压出" in clean_nm and ("取样" in clean_desc_raw or "催化剂" in clean_desc_raw):
        parts_nm = []
        if "取样" in clean_desc_raw:
            parts_nm.append("取样")
        if "催化剂" in clean_desc_raw:
            parts_nm.append("加催化剂")
        parts_nm.append("微正压压出" if "微正压" in clean_desc_raw else "压出")
        clean_nm = "、".join(parts_nm)[:20]
        sents = [seg.strip() for seg in re.split(r"[。；;]+", clean_desc_raw) if seg.strip()]
        key_sents = [
            sg for sg in sents if any(k in sg for k in ("取样", "催化剂", "出料", "压出"))
        ]
        if key_sents:
            clean_desc_raw = "；".join(_condense_step_text(ks, 26).rstrip("。…") for ks in key_sents[:3])

    # 2) 过滤/包装步骤内嵌洁净房分包装（如示例胶粘剂D针筒/铝箔袋分包）
    elif any(k in clean_desc_raw for k in ("分包装", "分包成", "洁净房")) and "分包" not in clean_nm:
        if "过滤" in clean_nm:
            clean_nm = "过滤热封与洁净房分包装"
        else:
            clean_nm = f"{clean_nm[:10]}与洁净房分包装"[:20]
        sents = [seg.strip() for seg in re.split(r"[。；;]+", clean_desc_raw) if seg.strip()]
        first_s = _condense_step_text(sents[0], 30).rstrip("。…") if sents else ""
        pack_s = next((sg for sg in sents if any(k in sg for k in ("分包", "洁净房", "针筒", "灌装机"))), "")
        if pack_s:
            pack_short = _condense_step_text(pack_s, 38).rstrip("。…")
            clean_desc_raw = f"{first_s}；{pack_short}" if first_s else pack_short

    # 3) 稀释与调整步骤内嵌苯乙烯兑稀（如示例化工A，避免叠词“与稀释与调整”）
    elif ("稀释" in clean_nm or "调整" in clean_nm) and "苯乙烯" in clean_desc_raw and "苯乙烯" not in clean_nm and "兑稀" not in clean_nm:
        clean_nm = "苯乙烯兑稀与调配调整"

    # 4) 泛化“反应”标题具体化（如示例材料B石灰石入釜加盐酸反应）
    elif clean_nm == "反应" and "石灰石" in clean_desc_raw and "盐酸" in clean_desc_raw:
        clean_nm = "石灰石入釜与加酸反应"

    return clean_nm, _condense_step_text(clean_desc_raw, 68)


def _deduplicate_step_mechanisms(steps: list[ProcessStep]) -> list[ProcessStep]:
    """消除多工序逐字重复同一条反应机理（优先保留在主反应/合成/化成步骤，清除上下游物理步骤上的重复机理）。"""
    if len(steps) <= 1:
        return steps
    rxn_primary_kws = ("反应", "合成", "缩聚", "酯化", "聚合", "酸解", "化成")
    by_norm_rxn: dict[str, list[int]] = {}
    for idx, st in enumerate(steps):
        rxn = (st.reaction_equation_or_mechanism or "").strip()
        if not rxn:
            continue
        key = re.sub(r"\s+", "", rxn)
        by_norm_rxn.setdefault(key, []).append(idx)

    keep_indices: set[int] = set()
    for _key, indices in by_norm_rxn.items():
        if len(indices) == 1:
            keep_indices.add(indices[0])
        else:
            # 优先保留标题明确含主反应关键词的工序，其次保留首次出现的工序
            prim = [i for i in indices if any(k in steps[i].name for k in rxn_primary_kws)]
            keep_indices.add(prim[0] if prim else indices[0])

    out: list[ProcessStep] = []
    for idx, st in enumerate(steps):
        if st.reaction_equation_or_mechanism and idx not in keep_indices:
            out.append(st.model_copy(update={"reaction_equation_or_mechanism": None}))
        else:
            out.append(st)
    return out


def _expand_three_step_structured_line(steps: list[ProcessStep]) -> list[ProcessStep]:
    """当原结构化 steps 仅 3 步且末步串联了多个独立单元操作（如 MVR蒸发 + 冷却抽滤 + 储槽外售）时，按原文先后顺序原位拆分为 4~5 步。"""
    if len(steps) != 3:
        return steps
    expanded: list[ProcessStep] = []
    for st in steps:
        # 检查是否“中和、压滤”合并步
        if "、" in st.name and len(expanded) < 4:
            parts_nm = [p.strip() for p in st.name.split("、") if p.strip()]
            sents = [seg.strip() for seg in re.split(r"[，。；;]+", st.description or "") if seg.strip()]
            if len(parts_nm) == 2 and len(sents) >= 2:
                mid = max(1, len(sents) // 2)
                for p_nm, p_desc in ((parts_nm[0], "，".join(sents[:mid])), (parts_nm[1], "，".join(sents[mid:]))):
                    expanded.append(
                        st.model_copy(
                            update={
                                "step_id": f"{st.step_id}_{len(expanded)+1}",
                                "name": p_nm,
                                "description": p_desc,
                                "equipment_names": _extract_equipment_mentions(p_desc, limit=2),
                            }
                        )
                    )
                continue
        # 检查单步描述内是否串联了蒸发 + 抽滤/储槽外售等多句独立工序
        sents = [seg.strip() for seg in re.split(r"[。；;]+", st.description or "") if len(seg.strip()) >= 6]
        if len(sents) >= 2 and any(k in sents[-1] for k in ("抽滤", "压滤", "储槽", "储罐", "外售", "包装", "入库")):
            head_desc = "；".join(sents[:-1]) if len(sents) > 2 else sents[0]
            tail_desc = "；".join(sents[1:]) if len(sents) == 2 else sents[-1]
            tail_spec = _match_unit_op(tail_desc)
            tail_nm = _safe_dynamic_op_title(tail_desc, tail_spec) if tail_spec else "固液分离与成品储运"
            expanded.append(
                st.model_copy(
                    update={
                        "step_id": f"{st.step_id}_A",
                        "description": head_desc,
                        "equipment_names": _extract_equipment_mentions(head_desc, limit=2),
                    }
                )
            )
            expanded.append(
                ProcessStep(
                    step_id=f"{st.step_id}_B",
                    seq_no=len(expanded) + 1,
                    name=tail_nm,
                    description=tail_desc,
                    operating_conditions=_extract_operating_conditions(tail_desc),
                    equipment_names=_extract_equipment_mentions(tail_desc, limit=3),
                    enclosure_level=tail_spec.enclosure if tail_spec else EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
                )
            )
            continue
        expanded.append(st)
    return [s.model_copy(update={"seq_no": idx}) for idx, s in enumerate(expanded, start=1)]


def _sanitize_step_fields(step: ProcessStep, seq_no: int) -> ProcessStep:
    """清洗并标准化单个 ProcessStep（保留真实反应机理、工况参数、纯正设备名与关键暴露节点）。"""
    clean_haz = [
        ch
        for ch in (_clean_hazard_label(h) for h in step.explicit_hazards_from_source)
        if ch and not _is_non_hazard_interference(ch)
    ]
    clean_byp = [
        ch
        for ch in (_clean_hazard_label(h) for h in step.intermediate_or_byproducts)
        if ch and not _is_non_hazard_interference(ch)
    ]
    rich_name, rich_desc = _enrich_step_name_and_summary(step.name, step.description)
    clean_rxn = _sanitize_reaction_text(step.reaction_equation_or_mechanism, rich_name, step.description)
    clean_cond = (
        _condense_step_text(step.operating_conditions, 34).rstrip("。")
        if step.operating_conditions and step.operating_conditions.strip()
        else _extract_operating_conditions(step.description)
    )
    clean_eq = _sanitize_equipment_list(step.equipment_names, fallback_text=step.description, limit=3)
    return step.model_copy(
        update={
            "seq_no": seq_no,
            "name": rich_name,
            "description": rich_desc,
            "reaction_equation_or_mechanism": clean_rxn,
            "operating_conditions": clean_cond,
            "equipment_names": clean_eq,
            "explicit_hazards_from_source": list(dict.fromkeys(clean_haz)),
            "intermediate_or_byproducts": list(dict.fromkeys(clean_byp)),
        }
    )


def _clean_phrase_head_for_merge(name: str) -> str:
    """提取工序名首个完整语义词块用于合并命名，严禁硬截断产生 '灭菌除水与真空预与溶剂稀释与调配均' 式残词。"""
    parts = [p.strip() for p in re.split(r"[与/及、，]+", name.strip()) if p.strip()]
    head = parts[0] if parts else name.strip()
    return head[:10]


def _merge_two_steps(a: ProcessStep, b: ProcessStep, seq_no: int) -> ProcessStep:
    """将两个相邻工序无损归并为一个复合节点（完整语义词块拼接，绝不硬截断半个词）。"""
    na, nb = a.name.strip(), b.name.strip()
    if na == nb or nb in na:
        merged_name = na[:20]
    elif na in nb:
        merged_name = nb[:20]
    elif len(na) + len(nb) + 1 <= 18 and "与" not in na and "与" not in nb:
        merged_name = f"{na}与{nb}"
    else:
        ha = _clean_phrase_head_for_merge(na)
        hb = _clean_phrase_head_for_merge(nb)
        merged_name = ha if ha == hb else f"{ha}与{hb}"

    descs = [d.rstrip("。") for d in (a.description, b.description) if d and d.strip()]
    merged_desc = _condense_step_text("；".join(dict.fromkeys(descs)), 68)
    rxns = [r for r in (a.reaction_equation_or_mechanism, b.reaction_equation_or_mechanism) if r and r.strip()]
    merged_rxn = _condense_step_text("；".join(dict.fromkeys(rxns)), 54).rstrip("。") if rxns else None
    conds = [c for c in (a.operating_conditions, b.operating_conditions) if c and c.strip()]
    merged_cond = _condense_step_text("；".join(dict.fromkeys(conds)), 34).rstrip("。") if conds else None
    merged_eq = list(dict.fromkeys([*a.equipment_names, *b.equipment_names]))[:3]
    merged_in = list(dict.fromkeys([*a.input_materials, *b.input_materials]))
    merged_byp = list(dict.fromkeys([*a.intermediate_or_byproducts, *b.intermediate_or_byproducts]))
    merged_haz = list(dict.fromkeys([*a.explicit_hazards_from_source, *b.explicit_hazards_from_source]))

    return ProcessStep(
        step_id=a.step_id,
        seq_no=seq_no,
        name=merged_name[:20],
        description=merged_desc,
        reaction_equation_or_mechanism=merged_rxn,
        operating_conditions=merged_cond,
        equipment_names=merged_eq,
        input_materials=merged_in,
        intermediate_or_byproducts=merged_byp,
        worker_operation_mode=a.worker_operation_mode or b.worker_operation_mode,
        enclosure_level=a.enclosure_level if a.enclosure_level != EnclosureLevel.UNKNOWN else b.enclosure_level,
        explicit_hazards_from_source=merged_haz,
        sources=[*a.sources, *b.sources],
    )


_CORE_STEP_WEIGHT_KWS: tuple[str, ...] = (
    "反应",
    "合成",
    "缩聚",
    "酯化",
    "聚合",
    "酸解",
    "发酵",
    "刻蚀",
    "涂布",
    "挤出",
    "注塑",
    "焊接",
    "电镀",
    "喷涂",
    "注液",
    "化成",
    "精馏",
    "分包",
    "取样",
    "兑稀",
    "清洗",
    "洗釜",
)


def _step_merge_cost(a: ProcessStep, b: ProcessStep) -> int:
    """评估相邻两工序合并代价：保护反应、取样、兑稀、分包装、洗釜等高暴露节点不被吞并。"""
    cost = 0
    for st in (a, b):
        if st.reaction_equation_or_mechanism:
            cost += 30
        if any(k in f"{st.name} {st.description}" for k in ("分包装", "分包成", "洁净房", "取样", "兑稀", "洗釜")):
            cost += 26
        if any(k in st.name for k in _CORE_STEP_WEIGHT_KWS):
            cost += 18
        cost += min(10, len(st.explicit_hazards_from_source) * 3)
    return cost


def _compress_steps_to_max(steps: list[ProcessStep], max_steps: int = 6) -> list[ProcessStep]:
    """按原工序真实顺序清洗精炼，超过 max_steps 时仅合并低代价相邻辅助步骤，并消除重复机理。"""
    ordered = [_sanitize_step_fields(s, idx) for idx, s in enumerate(steps, start=1)]
    ordered = _deduplicate_step_mechanisms(ordered)
    if len(ordered) <= max_steps:
        return ordered

    cur = list(ordered)
    while len(cur) > max_steps:
        best_idx = min(range(len(cur) - 1), key=lambda i: (_step_merge_cost(cur[i], cur[i + 1]), i))
        merged = _merge_two_steps(cur[best_idx], cur[best_idx + 1], best_idx + 1)
        cur = [*cur[:best_idx], merged, *cur[best_idx + 2 :]]

    cur = _deduplicate_step_mechanisms(cur)
    return [s.model_copy(update={"seq_no": idx}) for idx, s in enumerate(cur, start=1)]


def _safe_dynamic_op_title(text: str, spec: _UnitOpSpec) -> str:
    """严格根据原文真实出现的关键词生成单元操作标题，100% 杜绝未经原文触发的窄化行业词！"""
    if spec.op_id == "bio_sterilize":
        return "高温灭菌与预处理" if "灭菌" in text else "脱水干燥与预处理"
    if spec.op_id == "dehydrate_degas_vac":
        if "脱泡" in text:
            return "真空脱泡预处理"
        if "除水" in text or "脱水" in text:
            return "真空除水与脱水干燥"
        return "抽真空预处理"
    if spec.op_id == "polymerize_polycondense":
        if "缩聚" in text:
            return "酯化与缩聚反应" if "酯化" in text else "缩聚反应"
        return "聚合反应" if "聚合" in text or "预聚" in text else "化学合成反应"
    if spec.op_id == "chem_react_synthesis":
        if "石灰石" in text or "盐酸" in text:
            return "加酸反应转化"
        if "酯化" in text:
            return "酯化合成反应"
        return "釜式合成与化学反应"
    if spec.op_id == "acidolysis_gas_absorb":
        if "三级水吸收" in text:
            return "三级水洗吸收"
        if "水吸收" in text or "水洗" in text:
            return "水洗吸收"
        return "酸解反应与吸收"
    if spec.op_id == "evaporate_concentrate":
        return "MVR蒸发浓缩" if "MVR" in text.upper() else "蒸发浓缩"
    if spec.op_id == "rectify_distill":
        return "精馏提纯" if "精馏" in text else "蒸馏浓缩"
    if spec.op_id == "extract_separate":
        return "溶剂萃取分离" if "萃取" in text else "液液分离"
    if spec.op_id == "melt_extrusion_molding":
        if "挤出" in text and "注塑" not in text:
            return "热熔塑化挤出成型"
        if "注塑" in text and "挤出" not in text:
            return "热熔注塑成型"
        return "热熔塑化成型"
    if spec.op_id == "coating_baking":
        return "涂布与烘道烘干" if ("涂布" in text or "刮涂" in text) else "烘道加热烘干"
    if spec.op_id == "vacuum_spray_dry_granulate":
        if "喷雾" in text:
            return "喷雾干燥"
        if "真空干燥" in text:
            return "真空干燥"
        if "制粒" in text or "造粒" in text:
            return "干燥与制粒"
        return "脱水干燥"
    if spec.op_id == "pickling_plating_surface":
        if "电镀" in text:
            return "电镀与表面处理"
        if "酸洗" in text:
            return "酸洗磷化表面处理"
        return "脱脂与表面预处理"
    if spec.op_id == "dilute_blend_adjust":
        if "兑稀" in text or "稀释" in text:
            return "稀释兑稀与调配均质"
        return "调配均质与调整"
    return spec.default_title[:20]


def _match_unit_op(text: str) -> _UnitOpSpec | None:
    """将工艺子句匹配到最贴切的跨行业通用工业单元操作原语（严格校验专有触发词）。"""
    best_spec: _UnitOpSpec | None = None
    best_score = 0
    for spec in _UNIT_OP_LEXICON:
        # 严格守卫：医药“灭菌”、高分子“聚合/缩聚”、化工“萃取”、“精馏”必须原文明确含对应词根！
        if spec.op_id == "bio_sterilize" and "灭菌" not in text and "连消" not in text:
            continue
        if spec.op_id == "polymerize_polycondense" and not any(k in text for k in ("聚合", "缩聚", "预聚", "共聚")):
            continue
        if spec.op_id == "extract_separate" and "萃取" not in text:
            continue
        if spec.op_id == "rectify_distill" and not any(k in text for k in ("精馏", "蒸馏", "汽提")):
            continue
        trig_hits = [kw for kw in spec.triggers if kw in text]
        eq_hits = [ek for ek in spec.equip_triggers if ek in text]
        if not trig_hits and not eq_hits:
            continue
        max_trig_len = max((len(k) for k in trig_hits), default=0)
        score = max_trig_len * 10 + len(trig_hits) * 4 + len(eq_hits) * 6
        if score > best_score:
            best_score = score
            best_spec = spec
    return best_spec


def _derive_step_title_from_clause(clause: str, spec: _UnitOpSpec) -> str:
    """结合原文实句关键词生成贴合本产线真实工艺的精炼工序名（≤18字，零跨行业误配词）。"""
    clean_c = re.sub(r"^(?:先将|再将|将|通过|采用|利用|待|经|由|进行)\s*", "", clause.strip())
    if clean_c in ("装车外售", "装车"):
        return "成品密闭装车外售"
    if clean_c.startswith("泵入") and ("储槽" in clean_c or "储罐" in clean_c):
        tank_eqs = _extract_equipment_mentions(clean_c, limit=1)
        return f"{tank_eqs[0]}密闭储存" if tank_eqs else "储罐/储槽密闭储存"
    if 2 <= len(clean_c) <= 14 and not any(p in clean_c for p in ("，", "。", "：", "（")):
        return clean_c

    hit_trigs: list[str] = []
    for kw in sorted(spec.triggers, key=len, reverse=True):
        if kw in clause and kw not in ("进行反应", "反应", "进入", "泵入厂区", "泵入氯化钾"):
            if not any(kw in existing for existing in hit_trigs):
                hit_trigs.append(kw)
        if len(hit_trigs) >= 2:
            break

    eqs = _extract_equipment_mentions(clause, limit=1)
    if eqs and hit_trigs:
        eq_short = re.sub(r"^[A-Za-z0-9#-]+", "", eqs[0])
        if eq_short not in hit_trigs[0] and len(eq_short) + len(hit_trigs[0]) <= 15:
            return f"{eq_short}{hit_trigs[0]}"
    if len(hit_trigs) >= 2 and len(hit_trigs[0]) + len(hit_trigs[1]) + 1 <= 15:
        return f"{hit_trigs[0]}与{hit_trigs[1]}"
    return _safe_dynamic_op_title(clause, spec)


_ARROW_SPLIT_RE = re.compile(r"\s*(?:→|->|—>|⇒|➡)\s*")
_CONTROL_ARROW_NOISE = ("除尘器", "吸收塔", "净化器", "活性炭", "催化燃烧", "RTO", "达标排放", "高空排放", "排气筒", "级审核")


def _try_parse_explicit_arrow_chain(raw_text: str) -> list[str]:
    """解析原文中显式的工序箭头链（如 '匀浆 → 涂布烘干 → 辊压模切 → 注液化成'），过滤化学式与环保去向链。"""
    if not any(sym in raw_text for sym in ("→", "->", "—>", "⇒", "➡")):
        return []
    s = _normalize_diagram_text(raw_text)
    for seg in re.split(r"[。\n；;]+", s):
        if not any(sym in seg for sym in ("→", "->", "—>", "⇒", "➡")):
            continue
        # 剥离冒号或引导词前缀（如 "主要生产工艺流程为：" / "主体生产工序：" / "工艺路线："）
        seg_clean = re.sub(
            r"^.*?(?:工艺流程(?:简述|为|如下)?|工艺路线(?:为)?|工序流程(?:为)?|生产工序(?:为)?|主要工序(?:为)?)[：:\s]*",
            "",
            seg,
        ).strip()
        parts = [p.strip(" ，,、：:（）()\"'“”") for p in _ARROW_SPLIT_RE.split(seg_clean) if p.strip()]
        if parts and ("：" in parts[0] or ":" in parts[0]):
            parts[0] = re.split(r"[：:]", parts[0])[-1].strip(" ，,、（）()\"'“”")
        if len(parts) < 3:
            continue
        valid_nodes: list[str] = []
        is_valid_chain = True
        for p in parts:
            cjk_n = sum(1 for ch in p if "\u4e00" <= ch <= "\u9fff")
            if cjk_n < 2 or len(p) > 20 or "=" in p or "+" in p:
                is_valid_chain = False
                break
            if any(cn in p for cn in _CONTROL_ARROW_NOISE):
                is_valid_chain = False
                break
            valid_nodes.append(p)
        if is_valid_chain and len(valid_nodes) >= 3:
            return list(dict.fromkeys(valid_nodes))
    return []


def _try_parse_explicit_enumeration(raw_text: str) -> list[str]:
    """解析原文显式工序枚举（如 '分为投料、除水、降温、反应、压出等工序' 或编号工序标题）。"""
    s = _normalize_diagram_text(raw_text)
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    enum_m = re.search(r"分为([^。；;\n]{4,120}?)(?:等)?(?:工序|工段|步骤|工艺环节)", s)
    if enum_m:
        body = enum_m.group(1)
        if "单元" not in body:
            items = [
                x.strip(" ，,、：:和及与")
                for x in re.split(r"[、，,→]+", body)
                if x.strip(" ，,、：:和及与")
            ]
            clean_items = [it for it in items if 2 <= len(it) <= 18]
            if len(clean_items) >= 3:
                return list(dict.fromkeys(clean_items))
    return []


_COMPOUND_CLAUSE_SPLIT_RE = re.compile(
    r"；|，(?=(?:再向|再将|再经|再由|然后|随后|接着|之后|用生石灰|中和后|滤液进入|反应结束后|待反应液|稀释结束后|"
    r"泵入|泵送至|压料至|移槽至|转入|送至|送入|放至|放入))|"
    r"(?<=[\u4e00-\u9fff）)])(?=经[\u4e00-\u9fff0-9]{1,6}?(?:水吸收|吸收|水洗|碱洗|酸洗|压滤|抽滤|离心|冷凝|蒸发|精馏|干燥))|"
    r"(?<=[\u4e00-\u9fff）)])(?=进行(?:装车|灌装|分装|包装|入库))"
)


def _expand_compound_clauses(clauses: list[str]) -> list[str]:
    """当长复合句内串联多个单元操作（如 '晶析HF经三级水吸收，泵入储罐进行装车外售'）时，按通用汉语工艺连词切分为子句。"""
    expanded: list[str] = []
    for cl in clauses:
        parts = [p.strip(" ，,、；;：:") for p in _COMPOUND_CLAUSE_SPLIT_RE.split(cl) if p and p.strip(" ，,、；;：:")]
        for p in parts:
            cjk_n = sum(1 for ch in p if "\u4e00" <= ch <= "\u9fff")
            if cjk_n >= 3 and p not in expanded:
                expanded.append(p)
    return expanded


def _attach_mechanisms_to_steps(steps: list[ProcessStep], mechanisms: list[str]) -> list[ProcessStep]:
    """将从原文提取的真实化学反应方程式/机理精准挂载到对应的反应/合成/酸解/中和/化成工序框上。"""
    if not mechanisms or not steps:
        return steps
    rxn_step_kws = ("反应", "合成", "缩聚", "酯化", "聚合", "酸解", "中和", "水吸收", "碱洗", "发酵", "刻蚀", "化成", "电镀")
    # 优先匹配工序标题本身含反应/合成/化成关键词的节点，再退回匹配描述文本
    name_indices = [i for i, st in enumerate(steps) if any(k in st.name for k in rxn_step_kws)]
    desc_indices = [
        i for i, st in enumerate(steps) if i not in name_indices and any(k in st.description for k in rxn_step_kws)
    ]
    target_indices = [*name_indices, *desc_indices]
    if not target_indices:
        return steps

    updated = list(steps)
    primary_idx = target_indices[0]
    if not updated[primary_idx].reaction_equation_or_mechanism:
        updated[primary_idx] = updated[primary_idx].model_copy(
            update={"reaction_equation_or_mechanism": _condense_step_text(mechanisms[0], 54).rstrip("。")}
        )
    if len(mechanisms) >= 2 and len(target_indices) >= 2:
        sec_idx = target_indices[1]
        if not updated[sec_idx].reaction_equation_or_mechanism:
            updated[sec_idx] = updated[sec_idx].model_copy(
                update={"reaction_equation_or_mechanism": _condense_step_text(mechanisms[1], 54).rstrip("。")}
            )
    return updated


def _enrich_named_nodes_to_steps(
    node_names: list[str],
    clauses: list[str],
    project_context: str,
    mechanisms: list[str],
) -> list[ProcessStep]:
    """将显式箭头链或枚举提取的真实工序名集合转化为带原文描述、温压工况、核心设备与反应机理的 ProcessStep 序列（4~6步）。"""
    names = list(node_names)
    # 若显式箭头链仅 3 个复合节点（如 '配料混料 → 涂布烘干 → 注液化成'），尝试拆分四字双动词节点或补充首尾检验包装至 4 步
    if len(names) == 3:
        split_expanded: list[str] = []
        for nm in names:
            if len(nm) == 4 and len(split_expanded) + (len(names) - names.index(nm)) < 5:
                a, b = nm[:2], nm[2:]
                if _match_unit_op(a) and _match_unit_op(b) and _match_unit_op(a) != _match_unit_op(b):
                    split_expanded.extend([a, b])
                    continue
            split_expanded.append(nm)
        names = split_expanded
        if len(names) == 3:
            names.append("成品检验与包装入库")

    # 排除总览型箭头链或枚举句本身，确保每个工序只匹配各自的专属分步叙述句
    detail_clauses = [
        c
        for c in clauses
        if "→" not in c
        and "->" not in c
        and sum(1 for n_tok in names if n_tok in c) < 3
    ]

    ctx_equips = _extract_equipment_mentions(project_context, limit=12)
    steps: list[ProcessStep] = []
    for idx, nm in enumerate(names, start=1):
        spec = _match_unit_op(nm)
        key_tokens = [nm]
        if len(nm) >= 4:
            key_tokens.extend([nm[:2], nm[-2:]])
        matched_clauses = [c for c in detail_clauses if any(kt in c for kt in key_tokens if len(kt) >= 2)]
        if matched_clauses:
            desc = _condense_step_text("；".join(matched_clauses[:2]), 64)
            cond = _extract_operating_conditions(" ".join(matched_clauses))
            eqs = _extract_equipment_mentions(" ".join(matched_clauses), limit=3)
        else:
            eqs = []
            cond = None
            if spec:
                eqs = [ce for ce in ctx_equips if any(et in ce for et in spec.equip_triggers)][:3]
            eq_hint = f"（依托{'、'.join(eqs[:2])}）" if eqs else ""
            desc = _condense_step_text(
                f"按工艺规程开展{nm}作业{eq_hint}，落实密闭隔离与局部排风/减振降噪控制",
                64,
            )
        if not eqs and spec:
            eqs = [ce for ce in ctx_equips if any(et in ce for et in spec.equip_triggers)][:3]

        steps.append(
            ProcessStep(
                step_id=f"UOP_{idx:02d}",
                seq_no=idx,
                name=_condense_step_text(nm, 18).rstrip("。…"),
                description=desc,
                operating_conditions=cond,
                equipment_names=eqs,
                enclosure_level=spec.enclosure if spec else EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
            )
        )

    steps = _attach_mechanisms_to_steps(steps, mechanisms)
    return _compress_steps_to_max(steps, max_steps=6)


def _reconstruct_steps_from_context_unit_ops(
    existing_steps: list[ProcessStep],
    project_context: str,
    mechanisms: list[str],
) -> list[ProcessStep]:
    """当工艺正文为空或不足 4 步时，严格保留已提取真实步骤先后顺序，仅在缺失首尾通用环节时适度补齐至 4~6 步。"""
    steps: list[ProcessStep] = list(existing_steps)
    seen_ops: set[str] = set()
    for st in steps:
        sp = _match_unit_op(f"{st.name} {st.description}")
        if sp:
            seen_ops.add(sp.op_id)

    # 仅当 existing_steps 完全为空时，才允许从 project_context 设备/岗位中按自然工序生命周期重构！
    # 若已有 1~3 个从产线原文提取的真实步骤，绝不用全厂其他产线的设备把原工序倒排打乱！
    if not steps and project_context.strip():
        by_op: dict[str, ProcessStep] = {}
        order_map: dict[str, int] = {}
        if any(
            k in project_context for k in ("粒子", "粉", "颗粒", "母粒", "填充料", "配比", "配料", "拆袋", "称量", "多元醇", "树脂", "原料")
        ):
            by_op["prep_weigh_feed"] = ProcessStep(
                step_id="CTX_PREP",
                seq_no=1,
                name="原辅料称量配比与混料投料",
                description="原辅材料按工艺配方准确称量配比、混合后密闭或微负压投入生产装置",
                enclosure_level=EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
            )
            order_map["prep_weigh_feed"] = 10

        ctx_equips = _extract_equipment_mentions(project_context, limit=16)
        for spec in _UNIT_OP_LEXICON:
            if spec.op_id in by_op or spec.op_id in ("bio_sterilize", "polymerize_polycondense", "extract_separate", "rectify_distill"):
                continue
            matched_eqs = [ce for ce in ctx_equips if any(et in ce for et in spec.equip_triggers)]
            matched_trigs = [kw for kw in spec.triggers if len(kw) >= 2 and kw in project_context and kw not in ("反应", "混合", "投料")]
            if not matched_eqs and not matched_trigs:
                continue
            safe_ttl = _safe_dynamic_op_title(project_context, spec)
            eq_phrase = f"（{'、'.join(matched_eqs[:2])}）" if matched_eqs else ""
            by_op[spec.op_id] = ProcessStep(
                step_id=f"CTX_{spec.phase_order:02d}",
                seq_no=1,
                name=safe_ttl,
                description=_condense_step_text(
                    f"物料经{safe_ttl}{eq_phrase}开展工艺加工，配套相应密闭排风与安全防护",
                    64,
                ),
                equipment_names=matched_eqs[:3],
                enclosure_level=spec.enclosure,
            )
            order_map[spec.op_id] = spec.phase_order

        ordered_keys = sorted(by_op.keys(), key=lambda k: order_map.get(k, 50))
        steps = [by_op[k].model_copy(update={"seq_no": idx}) for idx, k in enumerate(ordered_keys, start=1)]

    # 若不足 4 步，在首/尾按真实前后关系补齐通用备料或检验包装储运节点，绝不倒排已有步骤！
    existing_blob = " ".join(f"{s.name} {s.description}" for s in steps)
    if len(steps) < 4 and not any(k in existing_blob for k in ("投料", "备料", "配料", "配比", "进料", "加入到", "剩余的物料")):
        steps.insert(
            0,
            ProcessStep(
                step_id="GEN_PREP",
                seq_no=1,
                name="原辅料备料与计量进料",
                description="原辅材料检验合格后按工艺配比计量并密闭/负压投入主体生产装置",
                enclosure_level=EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
            ),
        )
    generic_tail_fallbacks = [
        ("GEN_MAIN", "主体工艺反应/成型加工", "物料在受控工艺条件下完成核心物理加工或化学转化工序", ("反应", "吸收", "挤出", "发酵", "刻蚀", "焊接", "研磨")),
        ("GEN_POST", "分离精制与后处理调配", "半成品经冷却、固液分离或调配均质，产害介质密闭收集净化", ("压滤", "抽滤", "过滤", "蒸发", "干燥", "稀释", "碱洗")),
        ("GEN_PACK", "成品质量检验与包装储运", "成品经抽样检验合格后定量灌装/包装或转入储罐/仓库外售", ("装车", "包装", "分装", "灌装", "入库", "外售")),
    ]
    for fb_id, fb_name, fb_desc, skip_kws in generic_tail_fallbacks:
        if len(steps) >= 4:
            break
        cur_blob = " ".join(f"{s.name} {s.description}" for s in steps)
        if not any(sk in cur_blob for sk in skip_kws):
            steps.append(
                ProcessStep(
                    step_id=fb_id,
                    seq_no=len(steps) + 1,
                    name=fb_name,
                    description=fb_desc,
                    enclosure_level=EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
                )
            )
    while len(steps) < 4:
        steps.append(
            ProcessStep(
                step_id=f"GEN_TAIL_{len(steps)+1}",
                seq_no=len(steps) + 1,
                name="成品质量检验与储运出厂",
                description="产品按质量标准抽样检验合格后规范储运出厂",
                enclosure_level=EnclosureLevel.MANUAL_INTERMITTENT,
            )
        )

    steps = [s.model_copy(update={"seq_no": idx}) for idx, s in enumerate(steps, start=1)]
    steps = _attach_mechanisms_to_steps(steps, mechanisms)
    return _compress_steps_to_max(steps, max_steps=6)


def _extract_clean_process_steps(
    line: ProcessLine,
    fallback_hazards: list[str] | None = None,
    project_context: str = "",
) -> list[ProcessStep]:
    """100% 跨行业通用工序提炼器（零窄化行业硬分桶、严格保序！）：
    1. 若 line.steps 已含 ≥3 个干净真实工序，严格保持原工序先后顺序（3步串联句自动原位拆分至4~5步，>6步智能归并）；
    2. 否则依次通过【显式箭头链解析 → 显式枚举解析 → 跨行业通用单元操作子句顺序切分】提炼 4~6 步干净工序。
    """
    _ = fallback_hazards
    if line.steps and _is_clean_structured_steps(line.steps):
        ordered_raw = sorted(line.steps, key=lambda s: s.seq_no)
        if len(ordered_raw) == 3:
            ordered_raw = _expand_three_step_structured_line(ordered_raw)
        if len(ordered_raw) >= 4:
            return _compress_steps_to_max(ordered_raw, max_steps=6)

    merged_raw = "\n".join(
        part
        for part in [
            line.process_overview or "",
            *(s.description for s in line.steps if s.description),
        ]
        if part and part.strip()
    )
    mechanisms = _extract_reaction_mechanisms(merged_raw)
    clauses = _clean_raw_process_blob(merged_raw)

    # 策略 1：优先解析原文显式工序箭头链
    arrow_nodes = _try_parse_explicit_arrow_chain(f"{line.name}\n{merged_raw}")
    if len(arrow_nodes) >= 3:
        return _enrich_named_nodes_to_steps(arrow_nodes, clauses, project_context, mechanisms)

    # 策略 2：解析原文显式工序枚举
    enum_nodes = _try_parse_explicit_enumeration(merged_raw)
    if len(enum_nodes) >= 3:
        return _enrich_named_nodes_to_steps(enum_nodes, clauses, project_context, mechanisms)

    # 策略 3：若原文为 4~6 条工整分句，严格按原文顺序逐句提炼工序名
    if 4 <= len(clauses) <= 6:
        direct_steps: list[ProcessStep] = []
        distinct_titles: set[str] = set()
        for idx, cl in enumerate(clauses, start=1):
            spec = _match_unit_op(cl)
            ttl = _derive_step_title_from_clause(cl, spec) if spec else _condense_step_text(cl, 14).rstrip("。…")
            distinct_titles.add(ttl)
            direct_steps.append(
                ProcessStep(
                    step_id=f"CLS_{idx:02d}",
                    seq_no=idx,
                    name=ttl[:20],
                    description=_condense_step_text(cl, 66),
                    operating_conditions=_extract_operating_conditions(cl),
                    equipment_names=_extract_equipment_mentions(cl, limit=3),
                    enclosure_level=spec.enclosure if spec else EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST,
                )
            )
        if len(distinct_titles) >= 4:
            direct_steps = _attach_mechanisms_to_steps(direct_steps, mechanisms)
            return _compress_steps_to_max(direct_steps, max_steps=6)

    # 策略 4：长工艺叙述子句展开 + 严格保序单元操作切分（同支线连续同操作合并，并列双支线如 HF 吸收装车 + KCl 碱洗装车保留各自独立步骤！）
    fine_clauses = _expand_compound_clauses(clauses)
    seq_ops: list[tuple[str, _UnitOpSpec, list[str]]] = []

    for cl in fine_clauses:
        spec = _match_unit_op(cl)
        if spec is None:
            continue
        if seq_ops and seq_ops[-1][0] == spec.op_id:
            seq_ops[-1][2].append(cl)
        else:
            seq_ops.append((spec.op_id, spec, [cl]))

    extracted_steps: list[ProcessStep] = []
    ctx_equips = _extract_equipment_mentions(project_context, limit=12)
    for idx, (_op_id, spec, cls_list) in enumerate(seq_ops, start=1):
        joined_cls = "；".join(cls_list[:2])
        title = _derive_step_title_from_clause(cls_list[0], spec)
        cond = _extract_operating_conditions(" ".join(cls_list))
        eqs = _extract_equipment_mentions(" ".join(cls_list), limit=3)
        if not eqs:
            eqs = [ce for ce in ctx_equips if any(et in ce for et in spec.equip_triggers)][:3]
        extracted_steps.append(
            ProcessStep(
                step_id=f"UOP_{idx:02d}",
                seq_no=idx,
                name=title[:20],
                description=_condense_step_text(joined_cls, 66),
                operating_conditions=cond,
                equipment_names=eqs,
                enclosure_level=spec.enclosure,
            )
        )

    if len(extracted_steps) >= 4:
        extracted_steps = _attach_mechanisms_to_steps(extracted_steps, mechanisms)
        return _compress_steps_to_max(extracted_steps, max_steps=6)

    # 策略 5：严格保序补齐至 4~6 步
    return _reconstruct_steps_from_context_unit_ops(extracted_steps, project_context, mechanisms)


_CHEM_ALIAS_PAIRS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("氟化氢", ("HF", "氢氟酸", "含氟", "六氟磷酸锂")),
    ("氟及其化合物", ("HF", "氢氟酸", "氟硼酸", "氟化", "六氟磷酸锂")),
    ("氯化氢", ("HCl", "盐酸")),
    ("二氧化碳", ("CO2",)),
    ("氢氧化钾", ("KOH", "碱洗")),
    ("氢氧化钠", ("NaOH", "烧碱", "液碱", "碱洗")),
    ("氨", ("氨水", "液氨", "氨气", "含氨", "流加氨", "NH3")),
    ("顺丁烯二酸酐", ("马来酸酐", "顺酐")),
    ("邻苯二甲酸酐", ("苯酐",)),
    ("二苯基甲烷二异氰酸酯", ("MDI", "异氰酸酯")),
    ("甲苯二异氰酸酯", ("TDI", "异氰酸酯")),
    ("N-甲基吡咯烷酮", ("NMP", "氮甲基吡咯烷酮", "吡咯烷酮")),
    ("N,N-二甲基甲酰胺", ("DMF",)),
    ("电焊烟尘", ("焊接", "氩弧焊", "二保焊", "电焊", "钎焊")),
    ("锰及其无机化合物", ("焊接", "氩弧焊", "二保焊", "电焊")),
    ("紫外辐射", ("焊接", "氩弧焊", "电弧", "UV固化")),
)

# 具名材质粉尘及专属强碱/生石灰药剂必须在本产线/本工序出现对应物料词根时才可匹配（杜绝跨产线串扰！）
_SPECIFIC_DUST_ROOTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("石灰石", ("石灰石", "碳酸钙")),
    ("碳酸钙", ("碳酸钙", "石灰石")),
    ("氧化钙", ("氧化钙", "生石灰", "石灰液")),
    ("氢氧化钾", ("氢氧化钾", "KOH", "二级碱洗", "氯化钾")),
    ("聚乙烯", ("聚乙烯",)),
    ("聚丙烯", ("聚丙烯",)),
    ("炭黑", ("炭黑",)),
    ("玻璃纤维", ("玻璃纤维", "玻纤")),
    ("木粉", ("木材", "木粉", "锯末")),
    ("矽尘", ("石英", "硅砂", "矽", "二氧化硅")),
    ("水泥", ("水泥",)),
    ("煤尘", ("煤",)),
    ("砂轮磨尘", ("砂轮", "打磨", "抛光", "去毛刺")),
)


def _specific_dust_allowed(hazard: str, text: str) -> bool:
    for dust_key, roots in _SPECIFIC_DUST_ROOTS:
        if dust_key in hazard:
            return any(r in text for r in roots)
    return True


def _hazard_matches_text(hazard: str, text: str) -> bool:
    """判断某个已清洗的危害因素（或其化学同义词/分子式）是否在给定文本中直接出现。"""
    if not _specific_dust_allowed(hazard, text):
        return False
    stem = re.sub(r"（[^）]*）|\([^)]*\)", "", hazard).strip()
    if stem and len(stem) >= 2 and stem in text:
        return True
    if stem == "氨" and re.search(r"氨(?![基酸]|基|酯)", text):
        return True
    for key_sub, aliases in _CHEM_ALIAS_PAIRS:
        if key_sub in hazard and any(al in text for al in aliases):
            return True
    return False


def _filter_line_relevant_hazards(
    line: ProcessLine,
    fallback_hazards: list[str] | None,
    project_context: str = "",
) -> list[str]:
    """基于跨行业通用词法锚定与理化相态相容性对产线危害因素相关性打分排序（隔离跨产线专有粉尘/毒物串扰）。"""
    cleaned_fb: list[str] = []
    for raw_h in fallback_hazards or []:
        ch = _clean_hazard_label(raw_h)
        if ch and not _is_non_hazard_interference(ch) and ch not in cleaned_fb:
            cleaned_fb.append(ch)

    line_only_ctx = (
        f"{line.name} {line.process_overview} "
        + " ".join(
            f"{s.name} {s.description} {s.reaction_equation_or_mechanism or ''} "
            f"{' '.join(s.input_materials)} {' '.join(s.explicit_hazards_from_source)} {' '.join(s.intermediate_or_byproducts)}"
            for s in line.steps
        )
    ).strip()
    clean_line_clauses = _clean_raw_process_blob(line.process_overview or "")
    has_own_line_text = len(clean_line_clauses) >= 2 or len(line.steps) >= 3
    eff_ctx = line_only_ctx if has_own_line_text else f"{line_only_ctx} {project_context}"
    full_ctx = f"{line_only_ctx} {project_context}"

    # 若产线原文/方程式明确点名了关键危害气体（如 HF、HCl、苯乙烯、顺酐）而候选列表遗漏，确定性补入候选集
    if re.search(r"(?:16HF|\bHF\b|氟化氢|氢氟酸)", line_only_ctx) and not any("氟化氢" in h for h in cleaned_fb):
        cleaned_fb.insert(0, "氟化氢")
    if re.search(r"(?:\bHCl\b|氯化氢|盐酸)", line_only_ctx) and not any("氯化氢" in h or "盐酸" in h for h in cleaned_fb):
        cleaned_fb.insert(0, "氯化氢及盐酸")
    if not cleaned_fb:
        return []

    has_welding = any(k in eff_ctx for k in ("焊", "钎", "电弧", "氩弧", "二保焊", "等离子切割"))
    has_sewage = any(k in eff_ctx for k in ("污水", "废水", "厌氧", "生化池", "化粪", "污泥"))
    has_inorganic_wet = any(
        k in eff_ctx
        for k in ("氢氟酸", "氟化氢", "HF", "盐酸", "氯化氢", "HCl", "硫酸", "硝酸", "氯化钙", "氯化钾", "氟硼酸", "氟化盐", "氢氧化钾", "氢氧化钠", "石灰石", "碳酸钙")
    )
    has_organic_proc = any(
        k in eff_ctx
        for k in (
            "树脂", "醇", "酯", "酮", "苯", "烃", "烯", "酸酐", "异氰酸酯", "吡咯烷酮", "NMP", "DMF",
            "塑料", "热熔", "挤出", "注塑", "涂布", "喷涂", "喷漆", "涂料", "溶剂", "胶", "注液", "电解液", "发酵",
        )
    )
    is_pure_inorganic_wet = has_inorganic_wet and not has_organic_proc

    scored: list[tuple[int, int, str]] = []
    for idx, h in enumerate(cleaned_fb):
        # 本产线自身文本充足时，严格剔除其他产线特有的具名粉尘（如氟化盐线剔除氯化钙线的石灰石粉尘）
        if has_own_line_text and not _specific_dust_allowed(h, line_only_ctx):
            continue
        score = 0
        if _hazard_matches_text(h, line_only_ctx):
            score += 36
        elif _hazard_matches_text(h, full_ctx):
            score += 18

        if h in ("噪声", "高温") or h == "其他粉尘":
            score += 6
        elif "粉尘" in h and _specific_dust_allowed(h, eff_ctx):
            score += 6
        if has_organic_proc and any(vk in h for vk in _VOLATILE_ORGANIC_KWS):
            score += 10
        if has_inorganic_wet and any(ik in h for ik in _INORGANIC_ACID_ALKALI_GAS_KWS):
            score += 12

        if any(wk in h for wk in ("锑", "锰", "电焊", "焊烟", "臭氧", "紫外", "六价铬")):
            if has_welding or _hazard_matches_text(h, eff_ctx):
                score += 20
            else:
                score -= 35

        if any(sk in h for sk in ("硫化氢", "氨")) and not has_sewage and not _hazard_matches_text(h, eff_ctx):
            score -= 30

        if is_pure_inorganic_wet and any(vk in h for vk in _VOLATILE_ORGANIC_KWS) and not _hazard_matches_text(h, eff_ctx):
            score -= 35

        scored.append((score, -idx, h))

    scored.sort(reverse=True)
    positives = [h for sc, _, h in scored if sc >= 0]
    return positives if positives else [h for _, _, h in scored[:6]]


def _build_orthogonal_controls(
    hazards: list[str],
    step_blob: str,
    line_context: str,
    *,
    facility_context: str = "",
    step_stack_id: str = "",
) -> str:
    """纯理化属性正交防护映射（严禁对非 NMP 工序输出 NMP回收，并按工序物理特征差异化匹配工程控制）："""
    is_welding_step = any(k in step_blob for k in ("焊", "钎", "电弧", "氩弧", "二保焊", "等离子切割"))
    has_wet_acid_op = any(
        k in f"{step_blob} {line_context}"
        for k in ("酸", "碱", "氟", "氯", "水吸收", "水洗", "碱洗", "酸洗", "电镀", "刻蚀", "蚀刻", "吸收塔", "发酵", "氨")
    )

    has_weld_fume = any(any(wk in h for wk in _WELDING_FUME_KWS) for h in hazards) or (
        is_welding_step and any("锰" in h or "烟" in h or "尘" in h for h in hazards)
    )
    has_general_dust = any(
        any(dk in h for dk in _DUST_AEROSOL_KWS) and not any(wk in h for wk in _WELDING_FUME_KWS)
        for h in hazards
    )
    if is_welding_step and has_weld_fume and not any(k in step_blob for k in ("打磨", "抛丸", "喷砂", "投料")):
        has_general_dust = False

    has_inorganic_acid_alkali = False
    for h in hazards:
        if any(ik in h for ik in _INORGANIC_ACID_ALKALI_GAS_KWS):
            if is_welding_step and h in ("氮氧化物", "一氧化氮", "二氧化氮") and not has_wet_acid_op:
                continue
            has_inorganic_acid_alkali = True
            break

    has_volatile_organic = any(any(vk in h for vk in _VOLATILE_ORGANIC_KWS) for h in hazards)
    has_high_temp = any("高温" in h or "热辐射" in h for h in hazards)
    has_noise = any("噪声" in h for h in hazards)
    has_uv_laser_emf = any(any(rk in h for rk in _UV_LASER_EMF_KWS) for h in hazards)

    controls: list[str] = []

    has_real_fac_ctx = bool(facility_context.strip())
    comb_fac_ctx = f"{step_blob} {line_context} {facility_context}"
    uniq_fac_stacks = list(dict.fromkeys(re.findall(r"\bDA\d{2,4}\b", facility_context)))
    eff_stack_tok = step_stack_id.strip() or ("/".join(uniq_fac_stacks[:2]) if len(uniq_fac_stacks) == 1 else "")
    stack_tag = f"（排气筒{eff_stack_tok}）" if eff_stack_tok else ""

    # 1) 粉尘 / 金属烟尘 / 固态气溶胶
    if has_weld_fume:
        controls.append("移动/工位排烟罩 → 焊烟净化器")
    if has_general_dust:
        if has_real_fac_ctx:
            if any(k in comb_fac_ctx for k in ("滤筒", "脉冲", "布袋", "袋式")):
                dust_collector = "脉冲袋式/滤筒除尘器" if "袋" in comb_fac_ctx else "滤筒除尘装置"
                controls.append(f"微负压集尘罩 → {dust_collector}净化{stack_tag}")
            elif "旋风" in comb_fac_ctx:
                controls.append(f"微负压集尘罩 → 旋风/高效除尘器净化{stack_tag}")
            else:
                controls.append(f"微负压集尘罩 → 局部负压除尘净化系统{stack_tag}")
        else:
            controls.append("微负压集尘罩 → 脉冲袋式/滤筒除尘器净化")

    # 2) 水溶性无机酸碱或无机毒气（严禁错配活性炭或 RTO！）
    if has_inorganic_acid_alkali:
        if any(k in step_blob for k in ("装车", "储罐", "储槽")):
            controls.append(f"装卸鹤管气相回流/呼吸阀收集 → 多级水洗/酸碱喷淋吸收塔净化{stack_tag}")
        else:
            controls.append(f"密闭负压收集 → 多级水洗/酸碱喷淋吸收塔达标排放{stack_tag}")

    # 3) 挥发性有机溶剂 / 单体 / 有机废气（严禁对非 NMP 项目输出 "NMP回收"！）
    if has_volatile_organic:
        combined_ctx = f"{step_blob} {line_context} {facility_context}"
        step_no_hm = step_blob.replace("热熔胶", "")
        has_nmp = any(
            "NMP" in x.upper() or "吡咯烷酮" in x
            for x in [*hazards, step_blob]
        )
        is_melt_extrusion = any(k in step_no_hm for k in ("挤出", "热熔", "塑化", "注塑", "吹膜")) and not any(
            k in step_no_hm for k in ("缩聚", "酯化", "涂布", "异氰酸酯", "反应釜", "分包", "针筒")
        )
        is_clean_room_or_pack = any(k in step_blob for k in ("分包装", "分包", "洁净房", "灌装", "分装", "取样", "成品桶"))
        is_vessel_wash = any(k in step_blob for k in ("洗釜", "设备清洗"))
        is_kettle_rxn = any(
            k in step_blob for k in ("缩聚", "酯化", "聚合", "合成", "反应釜", "除水", "脱水", "精馏")
        ) and not is_melt_extrusion and not is_clean_room_or_pack
        is_dilute_blend = any(k in step_blob for k in ("稀释", "兑稀", "调配", "调整槽"))
        rto_probe_str = facility_context if has_real_fac_ctx else combined_ctx
        has_rto = bool(re.search(r"(?<![A-Za-z])R?RTO(?![A-Za-z])|废气焚烧|蓄热焚烧|废气焚烧炉", rto_probe_str, re.IGNORECASE))
        has_cat_comb = any(k in rto_probe_str for k in ("催化燃烧", "催化氧化", "CO催化"))
        voc_tail_generic = (
            "蓄热焚烧(RTO/RRTO)净化"
            if has_rto
            else (
                "活性炭吸附/催化燃烧净化"
                if (has_cat_comb or not has_real_fac_ctx)
                else "冷凝+活性炭吸附净化装置"
            )
        )

        if has_nmp:
            if is_vessel_wash:
                controls.append(f"密闭洗釜循环回用+局部集气罩 → 冷凝回收/NMP回收及活性炭净化{stack_tag}")
            else:
                controls.append(f"密闭负压收集+烘道排风 → 冷凝回收/NMP回收系统净化{stack_tag}")
        elif is_melt_extrusion:
            melt_tail = (
                "蓄热焚烧(RTO/RRTO)净化"
                if has_rto
                else (
                    "二级活性炭吸附装置"
                    if (not has_cat_comb and (not has_real_fac_ctx or "活性炭" in combined_ctx))
                    else voc_tail_generic
                )
            )
            controls.append(f"热熔机头集气罩局部负压排风 → {melt_tail}{stack_tag}")
        elif is_kettle_rxn:
            tail_treat = "蓄热焚烧(RTO/RRTO)净化" if has_rto else voc_tail_generic
            controls.append(f"反应釜密闭回流冷凝+投料口负压抽风 → {tail_treat}{stack_tag}")
        elif is_dilute_blend:
            tail_treat = "洗涤+蓄热焚烧(RTO/RRTO)净化" if has_rto else "冷凝+二级活性炭吸附净化"
            controls.append(f"密闭移槽+微负压集气罩 → {tail_treat}{stack_tag}")
        elif is_clean_room_or_pack:
            controls.append(f"灌装/分装工位局部负压排风罩 → 活性炭吸附净化系统{stack_tag}")
        else:
            controls.append(f"局部集气罩负压排风 → {voc_tail_generic}{stack_tag}")

    # 4) 生产性高温 / 热辐射
    if has_high_temp:
        controls.append("热源设备及管线保温隔热层 + 车间机械排风/岗位送风降温")

    # 5) 机械与流体动力噪声
    if has_noise:
        controls.append("低噪声设备选型 + 基础减振垫/隔声罩消声")

    # 6) 紫外辐射 / 激光 / 高频电磁场
    if has_uv_laser_emf:
        controls.append("弧光/激光联锁屏蔽护罩 + 专用防护滤光屏")

    if not controls:
        controls.append("设备密闭隔离 + 车间全面机械排风换气")

    return "；".join(dict.fromkeys(controls))


def _infer_step_hazards_and_controls(
    step: ProcessStep,
    fallback_hazards: list[str] | None,
    *,
    line_context: str = "",
    peer_step_blobs: list[str] | None = None,
    step_index: int = 0,
    facility_context: str = "",
    step_stack_id: str = "",
) -> tuple[str, str]:
    """根据本工序单元操作物理/化学机制及步骤级物料隔离推导『产害因素』与『工程防护去向』。"""
    explicit_src: list[str] = []
    for raw_h in step.explicit_hazards_from_source:
        ch = _clean_hazard_label(raw_h)
        if ch and not _is_non_hazard_interference(ch) and ch not in explicit_src:
            explicit_src.append(ch)
    byproducts: list[str] = []
    for raw_b in step.intermediate_or_byproducts:
        ch = _clean_hazard_label(raw_b)
        if ch and not _is_non_hazard_interference(ch) and ch not in byproducts:
            byproducts.append(ch)

    step_blob = (
        f"{step.name} {step.description} {step.reaction_equation_or_mechanism or ''} "
        f"{' '.join(step.equipment_names)} {' '.join(step.input_materials)} {step.operating_conditions or ''}"
    )
    fb: list[str] = []
    for raw_h in fallback_hazards or []:
        ch = _clean_hazard_label(raw_h)
        if ch and not _is_non_hazard_interference(ch) and ch not in fb:
            fb.append(ch)

    # 仅当原始工序显式给出了完整危害列表（≥2项或仅单因素水压测试/老化）时直接使用，且仍补齐方程式明示的 HF/HCl！
    # 绝不让单条副产物（如 CO2 或 反应缩合水）短路吞掉本步主危害（如 HCl、石灰石粉尘、高温、噪声）！
    use_explicit_only = len(explicit_src) >= 2 or (
        len(explicit_src) == 1 and any(k in step_blob for k in ("测试", "分容", "老化"))
    )
    if use_explicit_only:
        explicit = list(explicit_src)
        for bp in byproducts:
            if bp not in explicit:
                explicit.append(bp)
        if re.search(r"(?:16HF|\bHF\b|氟化氢|氢氟酸)", step_blob) and not any("氟化氢" in m for m in explicit):
            explicit.insert(0, next((h for h in fb if "氟化氢" in h), "氟化氢"))
        if re.search(r"(?:\bHCl\b|氯化氢|盐酸)", step_blob) and not any("氯化氢" in m or "盐酸" in m for m in explicit):
            explicit.append(next((h for h in fb if "氯化氢" in h or "盐酸" in h), "氯化氢及盐酸"))
    else:
        matched: list[str] = list(explicit_src)
        is_welding = any(k in step_blob for k in ("焊", "钎", "电弧", "氩弧", "二保焊", "等离子切割"))
        is_laser_uv = any(k in step_blob for k in ("激光", "UV固化", "紫外", "高频", "中频炉"))
        is_pure_test_or_cold_mech = any(
            k in step_blob
            for k in ("水压测试", "气密测试", "电性能测试", "力学性能检测", "电学性能检测", "辊压", "模切", "冲压", "压孔", "分条", "收卷", "卷收", "抛丸", "喷砂", "打磨", "组装", "装配")
        ) and not any(k in step_blob for k in ("喷涂", "喷漆", "涂布", "注液", "化成", "酸洗", "电镀", "反应", "稀释", "兑稀", "灌装", "分包"))
        is_machining = any(k in step_blob for k in ("车削", "铣削", "钻削", "镗削", "数控", "车床", "铣床", "加工中心", "机加工"))

        step_blob_no_dryroom = (
            step_blob.replace("干燥房", "")
            .replace("干燥电芯", "")
            .replace("手套箱", "")
            .replace("投料口", "")
            .replace("投料盖", "")
        )

        is_dust_op = any(
            k in step_blob_no_dryroom
            for k in (
                "备料", "拆袋", "称量", "配料", "配比", "投料", "固体加料", "粉体原料", "混料", "匀浆", "打浆", "粉碎", "研磨", "筛分",
                "抛丸", "喷砂", "打磨", "抛光", "辊压", "模切", "切粒", "制粒", "干燥", "分装",
                "粉", "固体", "粒子", "石灰石", "碳酸钙", "生石灰", "氧化钙", "硼砂",
            )
        ) and not any(
            k in step_blob
            for k in ("装车", "泵入", "三级水吸收", "MVR蒸发", "水压测试", "注液", "针筒", "洗釜", "设备清洗", "包装泵", "成品桶", "溶液储槽")
        )

        is_chem_op = (
            any(
                k in step_blob
                for k in (
                    "反应", "合成", "缩聚", "酯化", "聚合", "酸解", "中和", "水吸收", "吸收", "水洗", "碱洗", "晶析",
                    "发酵", "灭菌", "刻蚀", "蚀刻", "显影", "去胶", "酸洗", "脱脂", "磷化", "电镀",
                    "涂布", "烘干", "匀浆", "打浆", "研磨", "分散", "喷涂", "喷漆", "涂装", "固化",
                    "热熔", "挤出", "塑化", "熔融", "注塑", "吹膜", "除水", "脱水", "冷凝", "压出", "出料",
                    "压滤", "抽滤", "离心", "精馏", "蒸馏", "萃取", "蒸发", "真空干燥",
                    "稀释", "兑稀", "调配", "调黏", "调整槽", "注液", "化成", "电解液",
                    "储罐", "储槽", "装车", "灌装", "分包装", "分包", "取样", "过滤", "洗釜", "设备清洗",
                )
            )
            and not is_pure_test_or_cold_mech
        )

        is_heat_op = any(
            k in step_blob_no_dryroom
            for k in ("升温", "加热", "熔融", "热熔", "熔炼", "浇铸", "锻造", "酯化", "缩聚", "烘干", "烘道", "固化", "灭菌", "蒸发", "蒸汽", "热媒", "干燥", "焊", "℃")
        ) and not any(k in step_blob for k in ("室温", "常温", "冷却至室温", "40℃以下", "30±5℃", "非高温"))

        is_noise_op = any(
            k in step_blob
            for k in (
                "搅拌", "匀浆", "打浆", "分散", "研磨", "混料", "挤出", "注塑", "涂布", "辊压", "模切",
                "车削", "铣削", "机加工", "冲压", "压孔", "分条", "分切", "切粒", "收卷", "卷收",
                "焊", "抛丸", "喷砂", "打磨", "喷涂", "压滤", "抽滤", "离心", "蒸发", "MVR",
                "发酵", "空压", "风机", "泵", "测试", "水压", "灌装", "分装", "分包", "包装", "装车",
            )
        )

        dust_fb = [
            h
            for h in fb
            if any(dk in h for dk in _DUST_AEROSOL_KWS)
            and not any(wk in h for wk in _WELDING_FUME_KWS)
            and _specific_dust_allowed(h, step_blob)
        ]
        chem_fb = [
            h
            for h in fb
            if not any(pk in h for pk in ("噪声", "高温", "热辐射"))
            and not any(dk in h for dk in _DUST_AEROSOL_KWS)
            and not any(wk in h for wk in _WELDING_FUME_KWS)
            and not any(rk in h for rk in _UV_LASER_EMF_KWS)
            and _specific_dust_allowed(h, step_blob)
            and not (any(sk in h for sk in ("锑", "锰", "臭氧", "六价铬")) and not is_welding and not _hazard_matches_text(h, step_blob))
        ]

        # 1) 本工序文本或化学方程式直接命中的危害因素最优先（如 16HF -> 氟化氢、苯乙烯 -> 苯乙烯、NMP -> N-甲基吡咯烷酮）
        for h in fb:
            if h in ("噪声", "高温"):
                continue
            if not is_welding and any(wk in h for wk in ("锑", "锰", "电焊", "焊烟", "臭氧", "紫外")):
                continue
            if _hazard_matches_text(h, step_blob) and h not in matched:
                matched.append(h)

        if re.search(r"(?:16HF|\bHF\b|氟化氢|氢氟酸)", step_blob) and not any("氟化氢" in m for m in matched):
            hf_cand = next((h for h in fb if "氟化氢" in h), "氟化氢")
            matched.insert(0, hf_cand)
        if re.search(r"(?:\bHCl\b|氯化氢|盐酸)", step_blob) and not any("氯化氢" in m or "盐酸" in m for m in matched):
            hcl_cand = next((h for h in fb if "氯化氢" in h or "盐酸" in h), "氯化氢及盐酸")
            matched.append(hcl_cand)

        for bp in byproducts:
            if bp not in matched:
                matched.append(bp)

        # 2) 焊接/热切割专属产害
        if is_welding:
            weld_hits = [h for h in fb if any(wk in h for wk in ("电焊烟尘", "焊烟", "锰", "氮氧化物", "臭氧", "一氧化碳", "紫外"))]
            for wh in weld_hits or ["电焊烟尘", "锰及其无机化合物", "紫外辐射"]:
                if wh not in matched:
                    matched.append(wh)

        # 3) 车削机加工
        if is_machining:
            mach_hits = [h for h in fb if any(mk in h for mk in ("油雾", "矿物油", "乳化液", "金属粉尘", "砂轮磨尘", "其他粉尘"))]
            for mh in mach_hits[:2]:
                if mh not in matched:
                    matched.append(mh)

        # 4) 固态粉尘操作
        if is_dust_op:
            for dh in (dust_fb[:2] if dust_fb else ["其他粉尘"]):
                if dh not in matched:
                    matched.append(dh)

        # 5) 化学毒物按工序因果链过滤
        if is_chem_op:
            step_chem_hits: list[str] = []
            if any(k in step_blob for k in ("匀浆", "打浆", "涂布", "烘干")) and any("吡咯烷酮" in h or "NMP" in h for h in chem_fb):
                step_chem_hits = [h for h in chem_fb if any(k in h for k in ("吡咯烷酮", "NMP", "非甲烷总烃"))]
            elif any(k in step_blob for k in ("注液", "化成", "电解液")):
                step_chem_hits = [
                    h for h in chem_fb if any(k in h for k in ("碳酸", "酯", "氟化氢", "六氟磷酸锂", "氟", "非甲烷总烃"))
                ] or ["碳酸甲乙酯/碳酸二甲酯", "氟化氢"]
            elif any(k in step_blob for k in ("喷涂", "喷漆", "涂装", "调漆")):
                step_chem_hits = [
                    h for h in chem_fb if any(k in h for k in ("苯", "甲苯", "二甲苯", "乙酸", "酯", "酮", "非甲烷总烃", "VOC"))
                ] or ["二甲苯", "乙酸乙酯", "非甲烷总烃"]
            else:
                direct_chem_matches = [h for h in matched if h in chem_fb]
                if direct_chem_matches:
                    step_chem_hits = direct_chem_matches[:3]
                else:
                    filtered_chem_fb: list[str] = []
                    for ch in chem_fb:
                        if ("吡咯烷酮" in ch or "NMP" in ch.upper()) and not _hazard_matches_text(ch, step_blob):
                            if peer_step_blobs and any(_hazard_matches_text(ch, pb) for pb in peer_step_blobs):
                                continue
                        if peer_step_blobs and step_index < len(peer_step_blobs):
                            earlier_blobs = peer_step_blobs[: step_index + 1]
                            later_blobs = peer_step_blobs[step_index + 1 :]
                            if not any(_hazard_matches_text(ch, eb) for eb in earlier_blobs) and any(
                                _hazard_matches_text(ch, lb) for lb in later_blobs
                            ):
                                continue
                        filtered_chem_fb.append(ch)
                    step_chem_hits = filtered_chem_fb[:3]

            if not step_chem_hits and not [m for m in matched if m not in ("其他粉尘", "二氧化碳") and "粉尘" not in m]:
                if any(ik in f"{step_blob} {line_context}" for ik in _INORGANIC_ACID_ALKALI_GAS_KWS):
                    step_chem_hits = ["氯化氢及盐酸" if "盐酸" in f"{step_blob} {line_context}" or "HCl" in step_blob else "氟化氢"]
                elif any(vk in f"{step_blob} {line_context}" for vk in _VOLATILE_ORGANIC_KWS) and not is_dust_op:
                    step_chem_hits = ["非甲烷总烃"]

            for ch in step_chem_hits[:3]:
                if ch not in matched:
                    matched.append(ch)

        # 6) 物理因素
        if is_laser_uv:
            uv_hits = [h for h in fb if any(rk in h for rk in _UV_LASER_EMF_KWS)]
            matched.append(uv_hits[0] if uv_hits else ("激光辐射" if "激光" in step_blob else "紫外辐射"))
        if is_heat_op and "高温" not in matched:
            matched.append("高温")
        if is_noise_op and "噪声" not in matched:
            matched.append("噪声")

        if not matched:
            matched = [h for h in fb if h in ("其他粉尘", "噪声")][:2] or ["噪声"]
        explicit = list(dict.fromkeys(matched))

    # 去重同义包含关系（如同时存在“氯化氢及盐酸”与“氯化氢”时仅保留“氯化氢及盐酸”）
    if "氯化氢及盐酸" in explicit and "氯化氢" in explicit:
        explicit = [x for x in explicit if x != "氯化氢"]
    haz_text = "、".join(explicit[:5])
    ctrl_text = _build_orthogonal_controls(
        explicit,
        step_blob,
        line_context,
        facility_context=facility_context,
        step_stack_id=step_stack_id,
    )
    return haz_text, ctrl_text


def render_process_hazard_flowchart_png(
    line: ProcessLine,
    fallback_hazards: list[str] | None = None,
    *,
    project_context: str = "",
    fig_label: str | None = None,
    protection_facilities: list | None = None,
    utilities: list | None = None,
) -> bytes:
    """绘制《[产线名称] 生产工艺流程及产尘、产毒、噪声节点与防护去向标注图》（锚定真实防护设施与排气筒、零截断、零误配词）。"""
    clean_line_name = _clean_process_line_title(line.name)
    relevant_hazards = _filter_line_relevant_hazards(line, fallback_hazards, project_context=project_context)
    steps = _extract_clean_process_steps(line, relevant_hazards, project_context=project_context)
    pf_records: list[tuple[str, str, str, str]] = []
    for pf in protection_facilities or []:
        p_name = str(getattr(pf, "name", "") or "").strip()
        p_srv = str(getattr(pf, "served_locations_or_equipment", "") or "").strip()
        p_param = str(getattr(pf, "technical_params", "") or "").strip()
        sid = str(getattr(pf, "exhaust_stack_id", None) or "").strip()
        if not sid:
            m_st = re.findall(r"\bDA\d{2,4}\b", f"{p_name} {p_param}")
            sid = m_st[0] if len(dict.fromkeys(m_st)) == 1 else ""
        if p_name or sid:
            pf_records.append((p_name, p_srv, p_param, sid))

    util_exhaust_parts: list[str] = []
    for ut in utilities or []:
        st_type = str(getattr(ut, "system_type", "") or "")
        if any(bad in st_type for bad in ("固废", "危废", "废水", "排水")):
            continue
        if any(k in st_type for k in ("废气", "除尘", "尾气", "环保")):
            desc_clean = str(getattr(ut, "description", "") or "")
            desc_clean = re.sub(r"[^。；\n]*(?:固废|危废|废液焚烧|委外焚烧)[^。；\n]*[。；]?", "", desc_clean)
            if desc_clean.strip():
                util_exhaust_parts.append(f"{st_type} {desc_clean}".strip())

    def _resolve_step_facility_and_stack(st_obj: ProcessStep) -> tuple[str, str]:
        st_txt = f"{st_obj.name} {st_obj.description} {' '.join(st_obj.equipment_names)}"
        op_kws = (
            "投料", "反应", "合成", "清洗", "洗釜", "分包装", "洁净房", "过滤",
            "包装", "挤出", "混料", "干燥", "吸收", "储罐", "装车", "稀释", "调配", "喷涂", "焊接", "打磨",
        )
        matched_recs: list[tuple[str, str, str, str]] = []
        st_sid = str(getattr(st_obj, "exhaust_stack_id", None) or "").strip()
        for rec in pf_records:
            p_name, p_srv, _, rec_sid = rec
            if st_sid and rec_sid and st_sid.upper() == rec_sid.upper():
                matched_recs.append(rec)
                continue
            srv_blob = f"{p_srv} {p_name}"
            if any(k in st_txt and k in srv_blob for k in op_kws):
                matched_recs.append(rec)
        # 严格优先采纳匹配至本工序的防护设施与排气筒；全量无精准匹配时再退回产线废气设施上下文
        if matched_recs:
            ctx_parts = [f"{r[0]} {r[2]} {r[3]}".strip() for r in matched_recs]
            cand_stacks = list(dict.fromkeys(r[3].upper() for r in matched_recs if r[3]))
            eff_sid = st_sid or ("/".join(cand_stacks[:2]) if cand_stacks else "")
            return " ".join(ctx_parts), eff_sid
        if pf_records:
            all_ctx = " ".join(f"{r[0]} {r[2]}".strip() for r in pf_records if any(k in r[0] for k in ("除尘", "活性炭", "喷淋", "水洗", "碱洗", "RTO", "冷凝")))
            return all_ctx, st_sid
        return " ".join(util_exhaust_parts), st_sid

    facility_ctx = " ".join(
        [f"{r[0]} {r[2]} {r[3]}".strip() for r in pf_records] + util_exhaust_parts
    )
    line_ctx = f"{line.name} {project_context} {line.process_overview} {facility_ctx}"
    peer_blobs = [
        f"{s.name} {s.description} {s.reaction_equation_or_mechanism or ''} {' '.join(s.equipment_names)} {' '.join(s.input_materials)}"
        for s in steps
    ]

    final_w = 1800
    w_2x = final_w * SS
    margin = 48

    # 大幅提升字号比例，配合横向/高清版心确保 A4 打印最小汉字 ≥ 8pt~9pt
    step_title_font = _load_cjk_font(42, bold=True)
    step_body_font = _load_cjk_font(34, bold=False)
    anno_font = _load_cjk_font(34, bold=False)
    anno_bold_font = _load_cjk_font(36, bold=True)

    proc_x = margin + 36
    proc_w = 1480
    arrow_gap = 96
    anno_x = proc_x + proc_w + arrow_gap
    anno_w = w_2x - margin - 36 - anno_x

    pad_x = 26
    pad_y = 18
    line_gap = 8
    row_gap = 44

    probe_draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    st_lh = _font_line_height(probe_draw, step_title_font)
    sb_lh = _font_line_height(probe_draw, step_body_font)
    an_lh = _font_line_height(probe_draw, anno_font)
    an_bold_lh = _font_line_height(probe_draw, anno_bold_font)

    row_layouts: list[dict[str, object]] = []
    for idx_s, st in enumerate(steps):
        title_str = f"{st.seq_no}. {st.name}"
        body_parts: list[str] = []
        if st.reaction_equation_or_mechanism and st.reaction_equation_or_mechanism.strip():
            body_parts.append(f"机理：{_condense_step_text(st.reaction_equation_or_mechanism, 48)}")
        if st.operating_conditions and st.operating_conditions not in " ".join(body_parts):
            body_parts.append(f"工况：{_condense_step_text(st.operating_conditions, 30)}")
        if st.equipment_names:
            eq_txt = "、".join(st.equipment_names[:3])
            if eq_txt and eq_txt not in " ".join(body_parts):
                body_parts.append(f"设备：{eq_txt}")
        if st.description:
            desc_budget = 48 if body_parts else 68
            desc_short = _condense_step_text(st.description, desc_budget)
            if desc_short and desc_short not in " ".join(body_parts):
                if st.reaction_equation_or_mechanism:
                    body_parts.append(desc_short)
                else:
                    body_parts.insert(0, desc_short)
        body_str = _condense_step_text(" | ".join(body_parts), 104)

        t_lines = _wrap_cjk_text(probe_draw, title_str, step_title_font, proc_w - 2 * pad_x)[:2]
        b_lines = _wrap_cjk_text(probe_draw, body_str, step_body_font, proc_w - 2 * pad_x)
        if len(b_lines) > 3:
            last_ln = _balance_parentheses(b_lines[2][:-1].rstrip("，、；： "))
            b_lines = [*b_lines[:2], last_ln]
        proc_h = (
            pad_y * 2
            + len(t_lines) * st_lh
            + max(0, len(t_lines) - 1) * line_gap
            + 8
            + len(b_lines) * sb_lh
            + max(0, len(b_lines) - 1) * line_gap
            + 28
        )

        step_fac_ctx, step_sid = _resolve_step_facility_and_stack(st)
        haz_text, ctrl_text = _infer_step_hazards_and_controls(
            st,
            relevant_hazards,
            line_context=line_ctx,
            peer_step_blobs=peer_blobs,
            step_index=idx_s,
            facility_context=step_fac_ctx,
            step_stack_id=step_sid,
        )
        haz_lines = _wrap_cjk_text(probe_draw, f"产害因素：{haz_text}", anno_bold_font, anno_w - 2 * pad_x)
        ctrl_lines = _wrap_cjk_text(probe_draw, f"工程防护：{ctrl_text}", anno_font, anno_w - 2 * pad_x)
        anno_h = (
            pad_y * 2
            + len(haz_lines) * an_bold_lh
            + max(0, len(haz_lines) - 1) * line_gap
            + 14
            + len(ctrl_lines) * an_lh
            + max(0, len(ctrl_lines) - 1) * line_gap
            + 28
        )

        row_h = max(proc_h, anno_h, 162)
        row_layouts.append(
            {
                "t_lines": t_lines,
                "b_lines": b_lines,
                "haz_lines": haz_lines,
                "ctrl_lines": ctrl_lines,
                "row_h": row_h,
            }
        )

    title_font_hdr = _load_cjk_font(56, bold=True)
    sub_font_hdr = _load_cjk_font(36, bold=False)
    inner_hdr_w = w_2x - 2 * (margin + 44)
    full_title = f"《{clean_line_name}》生产工艺流程及产尘、产毒、噪声节点与防护去向标注图"
    sub_title = "左侧主线：工序节点、反应/物理机理及核心设备与温压参数   |   右侧标注：产害因素识别与工程防护措施去向"
    hdr_t_lines = _wrap_cjk_text(probe_draw, full_title, title_font_hdr, inner_hdr_w)
    hdr_s_lines = _wrap_cjk_text(probe_draw, sub_title, sub_font_hdr, inner_hdr_w)
    exact_header_h = (
        margin
        + 36
        + len(hdr_t_lines) * (_font_line_height(probe_draw, title_font_hdr) + 10)
        + 6
        + len(hdr_s_lines) * (_font_line_height(probe_draw, sub_font_hdr) + 8)
        + 16
        + 34
    )
    col_hdr_h = 74
    footer_est = 140
    body_h = sum(int(r["row_h"]) for r in row_layouts) + row_gap * max(0, len(row_layouts) - 1)
    h_2x = max(860 * SS, exact_header_h + col_hdr_h + body_h + footer_est)
    final_h = math.ceil(h_2x / SS)
    h_2x = final_h * SS

    lbl = _format_fig_label(fig_label, "图 3-1")
    img_2x, draw = _new_canvas(final_w, final_h)
    cur_y = _draw_outer_frame_and_title(
        draw,
        w_2x,
        h_2x,
        full_title,
        sub_title,
        f"{lbl}  {clean_line_name}生产工艺流程及产尘、产毒、噪声节点与防护去向标注图",
        "依据 GBZ/T 196—2025 工程分析规范",
    )

    # 列头标识条
    col_hdr_font = _load_cjk_font(36, bold=True)
    draw.rectangle([proc_x, cur_y, proc_x + proc_w, cur_y + 56], fill=FILL_HEADER, outline=INK_BLACK, width=2)
    draw.text((proc_x + 24, cur_y + 9), "生产工艺流程节点（工序 × 反应/机理 × 设备/温压）", font=col_hdr_font, fill=INK_BLACK)
    draw.rectangle([anno_x, cur_y, anno_x + anno_w, cur_y + 56], fill=FILL_HEADER, outline=INK_BLACK, width=2)
    draw.text((anno_x + 24, cur_y + 9), "【产害与控制标注框】职业病危害因素与工程防护去向", font=col_hdr_font, fill=INK_BLACK)
    cur_y += 74

    for idx, row in enumerate(row_layouts):
        row_h = int(row["row_h"])
        y0, y1 = cur_y, cur_y + row_h
        mid_y = (y0 + y1) / 2.0

        # 左侧圆角工序框
        draw.rounded_rectangle(
            [proc_x, y0, proc_x + proc_w, y1],
            radius=18,
            fill=BG_WHITE,
            outline=INK_BLACK,
            width=4,
        )
        ty = y0 + pad_y
        ty = _draw_wrapped_lines(
            draw,
            row["t_lines"],  # type: ignore[arg-type]
            proc_x + pad_x,
            ty,
            step_title_font,
            INK_BLACK,
            line_gap,
        )
        ty += 2
        _draw_wrapped_lines(
            draw,
            row["b_lines"],  # type: ignore[arg-type]
            proc_x + pad_x,
            ty,
            step_body_font,
            INK_DARK,
            line_gap,
        )

        # 水平虚线箭头连接至右侧【产害与控制标注框】
        _draw_arrow_line(
            draw,
            (proc_x + proc_w, mid_y),
            (anno_x, mid_y),
            fill=INK_DARK,
            width=3,
            dashed=True,
        )

        # 右侧标注框
        _draw_dashed_rect(
            draw,
            (anno_x, y0, anno_x + anno_w, y1),
            outline=INK_BLACK,
            width=3,
            fill=FILL_SUBTLE,
        )
        ay = y0 + pad_y
        ay = _draw_wrapped_lines(
            draw,
            row["haz_lines"],  # type: ignore[arg-type]
            anno_x + pad_x,
            ay,
            anno_bold_font,
            INK_BLACK,
            line_gap,
        )
        draw.line([(anno_x + 20, ay + 2), (anno_x + anno_w - 20, ay + 2)], fill=BORDER_HAIR, width=2)
        _draw_wrapped_lines(
            draw,
            row["ctrl_lines"],  # type: ignore[arg-type]
            anno_x + pad_x,
            ay + 10,
            anno_font,
            INK_DARK,
            line_gap,
        )

        # 工序间向下实线箭头
        if idx < len(row_layouts) - 1:
            px_mid = proc_x + proc_w / 2.0
            _draw_arrow_line(draw, (px_mid, y1), (px_mid, y1 + row_gap), fill=INK_BLACK, width=4)

        cur_y = y1 + row_gap

    return _finalize_png_bytes(img_2x, final_w, final_h)


# ---------------------------------------------------------------------------
# 6. 厂区总平面功能分区、四至邻接、风向实证及应急设施布置示意图
# ---------------------------------------------------------------------------
def _classify_building_zone(functional_zone: str, name: str) -> int:
    """将建构筑物归入四大标准功能分区索引（0:生产区, 1:仓储/罐区, 2:公辅环保区, 3:厂前行政办公生活区）。
    优先按建筑物真实名称语义归类，防止上游默认 '生产区' 把 '综合业务楼 / 门卫' 错塞进①主体生产区！
    """
    nm = (name or "").strip()
    fz = (functional_zone or "").strip()

    # 1) 先按建筑名称强语义归类
    if any(
        k in nm
        for k in (
            "办公", "行政", "综合业务楼", "业务楼", "综合楼", "研发楼", "研发中心", "科研楼",
            "门卫", "警卫", "保安", "食堂", "餐厅", "宿舍", "倒班", "浴室", "更衣", "停车", "车棚", "活动室",
        )
    ):
        return 3
    if any(
        k in nm
        for k in (
            "污水", "废水", "事故池", "尾水", "废气", "焚烧", "RTO", "TO炉", "空压", "制氮", "冷冻", "制冷",
            "循环水", "软水", "水池", "水泵房", "消防泵", "消防水", "配电", "变电", "发电机", "锅炉", "热媒",
            "危废", "固废", "废弃物", "空桶", "化验", "实验",
        )
    ):
        return 2
    if any(
        k in nm
        for k in ("仓库", "原料库", "成品库", "包材库", "暂存区", "原辅料暂存", "集货台", "装卸", "栈台", "储罐", "罐区", "酸罐", "罐泵", "堆场", "气瓶间")
    ):
        return 1
    if any(k in nm for k in ("车间", "主厂房", "生产厂房", "装置")):
        return 0

    # 2) 再按 functional_zone 兜底归类
    blob = f"{fz} {nm}"
    if any(k in blob for k in ("办公", "行政", "生活", "厂前", "非生产区")):
        return 3
    if any(k in blob for k in ("储", "罐", "库", "甲类", "丙类")):
        return 1
    if any(k in blob for k in ("公辅", "公用", "动力", "辅助及公用")):
        return 2
    return 0


def _draw_compass_rose(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float) -> None:
    """绘制规范指北针（N↑）。"""
    font_n = _load_cjk_font(32, bold=True)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=BG_WHITE, outline=INK_BLACK, width=3)
    top = (cx, cy - r + 10)
    bot = (cx, cy + r - 12)
    left = (cx - 15, cy + 11)
    right = (cx + 15, cy + 11)
    draw.polygon([top, (cx, cy), left], fill=INK_BLACK)
    draw.polygon([top, (cx, cy), right], fill=BG_WHITE, outline=INK_BLACK)
    draw.line([(cx, cy), bot], fill=INK_BLACK, width=3)
    nw, nh = _measure_text(draw, "N", font_n)
    draw.text((cx - nw / 2.0, cy - r - nh - 6), "N", font=font_n, fill=INK_BLACK)


def _draw_wind_indicator(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    wind_code: str,
    label: str,
    dashed: bool = False,
) -> None:
    """按气象风向（风吹来方向 -> 吹向方向）绘制风向指示箭头。"""
    idx = COMPASS_16.index(wind_code)
    theta_from = -math.pi / 2.0 + idx * (2 * math.pi / 16.0)
    theta_to = theta_from + math.pi
    half_len = 42.0
    p1 = (cx - half_len * math.cos(theta_to), cy - half_len * math.sin(theta_to))
    p2 = (cx + half_len * math.cos(theta_to), cy + half_len * math.sin(theta_to))
    _draw_arrow_line(
        draw, p1, p2, fill=INK_BLACK if not dashed else INK_DARK, width=4, dashed=dashed, head_len=16, head_half_w=8
    )
    lbl_font = _load_cjk_font(29, bold=not dashed)
    draw.text((cx + 52, cy - 18), label, font=lbl_font, fill=INK_BLACK if not dashed else INK_DARK)


def _draw_dual_wind_compass_dial(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    r: float,
    dom_code: str,
    min_code: str,
) -> None:
    """在总图右上角绘制带指北十字刻度及『主导风向（实线）+ 最小频率风向（虚线）』双箭头的复合风向标。"""
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=BG_WHITE, outline=INK_BLACK, width=3)
    draw.line([(cx - r + 6, cy), (cx + r - 6, cy)], fill=BORDER_HAIR, width=2)
    draw.line([(cx, cy - r + 6), (cx, cy + r - 6)], fill=BORDER_HAIR, width=2)

    card_font = _load_cjk_font(24, bold=True)
    nw, nh = _measure_text(draw, "N", card_font)
    draw.text((cx - nw / 2.0, cy - r - nh - 4), "N", font=card_font, fill=INK_BLACK)

    min_idx = COMPASS_16.index(min_code)
    min_to = -math.pi / 2.0 + min_idx * (2 * math.pi / 16.0) + math.pi
    mr = r * 0.78
    _draw_arrow_line(
        draw,
        (cx - mr * math.cos(min_to), cy - mr * math.sin(min_to)),
        (cx + mr * math.cos(min_to), cy + mr * math.sin(min_to)),
        fill=INK_MUTED,
        width=3,
        dashed=True,
        head_len=14,
        head_half_w=7,
    )

    dom_idx = COMPASS_16.index(dom_code)
    dom_to = -math.pi / 2.0 + dom_idx * (2 * math.pi / 16.0) + math.pi
    dr = r * 0.82
    _draw_arrow_line(
        draw,
        (cx - dr * math.cos(dom_to), cy - dr * math.sin(dom_to)),
        (cx + dr * math.cos(dom_to), cy + dr * math.sin(dom_to)),
        fill=INK_BLACK,
        width=5,
        dashed=False,
        head_len=16,
        head_half_w=8,
    )
    draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=INK_BLACK)


def _safe_clip_caption_to_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    avail_px: int,
) -> str:
    """将单行图例标注裁剪至可用像素宽度内，同时确保括号配对闭合、绝不留下 '（其…' 式断字！"""
    clean = _balance_parentheses(text)
    if _measure_text(draw, clean, font)[0] <= avail_px:
        return clean
    # 优先按分隔符完整保留前几个词项
    if " / " in clean:
        head_only = _balance_parentheses(clean.split(" / ")[0])
        if _measure_text(draw, head_only, font)[0] <= avail_px:
            return head_only
    lines = _wrap_cjk_text(draw, clean, font, max(60, avail_px - 36))
    if not lines:
        return clean[:8]
    raw_first = lines[0].rstrip(" ，,、；;：:/")
    # 优先回退到完整分隔符并确保闭合括号，绝不留 "..." 或 "…" 残字
    if "、" in raw_first and len(raw_first.rsplit("、", 1)[0]) >= 6 and ("（" in raw_first and "）" not in raw_first.rsplit("（", 1)[-1]):
        raw_first = raw_first.rsplit("、", 1)[0]
    cn_open = raw_first.rfind("（") if raw_first.count("（") > raw_first.count("）") else -1
    if cn_open >= 6:
        raw_first = raw_first[:cn_open].rstrip(" ，,、；;：:/")
    return _balance_parentheses(raw_first)


def _draw_marker_badge(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    tag: str,
    caption: str,
    *,
    inverted: bool = False,
    max_width: float | None = None,
) -> float:
    """绘制标准方框图例符号及邻侧清晰文字（零半截断括号），返回占据总高度。"""
    tag_font = _load_cjk_font(29, bold=True)
    cap_font = _load_cjk_font(29, bold=False)
    tw, th = _measure_text(draw, tag, tag_font)
    bw = max(102, tw + 24)
    bh = max(46, th + 16)
    fill_c = INK_BLACK if inverted else BG_WHITE
    txt_c = BG_WHITE if inverted else INK_BLACK
    draw.rectangle([x, y, x + bw, y + bh], fill=fill_c, outline=INK_BLACK, width=3)
    draw.text((x + (bw - tw) / 2.0, y + (bh - th) / 2.0 - 2), tag, font=tag_font, fill=txt_c)

    cap_x = x + bw + 14
    if max_width is not None:
        avail = max(80, int(max_width - bw - 14))
        cap_text = _safe_clip_caption_to_width(draw, caption, cap_font, avail)
        draw.text((cap_x, y + (bh - th) / 2.0 - 2), cap_text, font=cap_font, fill=INK_BLACK)
    else:
        draw.text((cap_x, y + (bh - th) / 2.0 - 2), _balance_parentheses(caption), font=cap_font, fill=INK_BLACK)
    return bh


def _prioritize_core_ccp_titles(ccp_titles: list[str] | None) -> list[str]:
    """优先展示核心主体工艺危害的 CCP 摘要（精炼超长多岗位前缀以确保括号内核心危害因素完整呈现）。"""
    cleaned: list[str] = []
    seen_keys: set[str] = set()
    for raw_c in ccp_titles or []:
        if not raw_c or not str(raw_c).strip():
            continue
        c = _normalize_diagram_text(str(raw_c)).strip()
        c = _GBZ_MID_FOOTNOTE_RE.sub("", c)
        c = re.sub(r"(粉尘|烟尘|纤维)[a-f](?=[）)\s]|$)", r"\1", c)
        c = _balance_parentheses(c)
        # 若岗位前缀串联了多个顿号岗位（如 "A岗、B岗、C岗（苯乙烯）"），精炼为 "A岗等（苯乙烯）"，防止危害因素被截断
        m_pair = re.match(r"^([^（）()]{12,}?)（([^（）()]+)）$", c)
        if m_pair and "、" in m_pair.group(1):
            first_post = m_pair.group(1).split("、")[0].strip()
            c = f"{first_post}等（{m_pair.group(2)}）"
        norm_k = re.sub(r"\s+", "", c)
        if c and norm_k not in seen_keys:
            seen_keys.add(norm_k)
            cleaned.append(c)
    if not cleaned:
        return []
    primary = [c for c in cleaned if not any(sk in c for sk in _SECONDARY_MAINT_HAZARDS)]
    secondary = [c for c in cleaned if any(sk in c for sk in _SECONDARY_MAINT_HAZARDS)]
    return primary + secondary


def _clean_adjacent_text(raw_adj: str | None) -> str:
    """清洗四至邻接描述文本（剥离冗余方位前缀，完整保留（50m）/（相邻）右括号！）。"""
    if not raw_adj or not str(raw_adj).strip():
        return ""
    s = _normalize_diagram_text(str(raw_adj)).strip()
    s = re.sub(r"^(?:项目|厂区|拟建厂址|厂界)?(?:东|南|西|北)(?:侧|面|临|至|界)(?:紧邻|毗邻|隔路相望|为|是)?[：:\s]*", "", s)
    return _balance_parentheses(_condense_step_text(s, 44).rstrip("。"))


def _clean_spatial_note(raw_note: str) -> str:
    """清洗空间方位说明：剥离旧现状报告表号引用（如 '根据表3.3-1检查，'）及引导套话。"""
    s = _normalize_diagram_text(raw_note).strip()
    s = re.sub(r"^根据表\s*\d+(?:\.\d+)*-\d+\s*检查[，,：:\s]*", "", s)
    s = re.sub(r"[，,]?\s*具体情况详见厂区平面布置图", "", s)
    return _balance_parentheses(_condense_step_text(s, 86))


_PORTABLE_DETECTOR_KWS: tuple[str, ...] = (
    "便携",
    "四合一",
    "个体",
    "手持",
    "袖珍",
    "随身",
    "采样器",
    "检测管",
    "AGH6100",
)


def _select_fixed_gas_detector_note(graph: CanonicalProjectGraph) -> str | None:
    """仅选取真实固定式在线有毒/可燃气体探测报警器（100% 过滤便携式四合一检测仪！）。"""
    for e in graph.emergency_configs:
        blob = f"{e.category or ''} {e.item_name or ''} {e.specification_or_medium or ''} {e.location or ''}"
        if any(pk in blob for pk in _PORTABLE_DETECTOR_KWS):
            continue
        if any(k in blob for k in ("报警", "探测器", "探头", "在线监测", "固定式", "测氧仪")) and not any(
            fk in blob for fk in ("烟感", "感烟", "感温", "火灾", "火警", "显示盘", "手动报警", "手报", "消防")
        ):
            spec = _normalize_diagram_text(e.specification_or_medium or e.item_name or "")
            if spec and len(spec) <= 28:
                return _balance_parentheses(spec)
            return "固定式声光报警联锁事故排风"
    return None


def _inspect_real_plant_features(
    graph: CanonicalProjectGraph,
    repaired_buildings: list[tuple[str, str, str | None]],
) -> dict[str, object]:
    """动态探查项目真实建构筑物、储罐、污水站、制氮与公辅配置，严禁无中生有画出不存在的罐区或污水站！"""
    bldg_names = " ".join(nm for nm, _, _ in repaired_buildings)
    unit_names = " ".join(u.name for u in graph.evaluation_units)
    equip_names = " ".join(e.name for e in graph.equipment)
    prot_names = " ".join(f"{p.category} {p.name}" for p in graph.protection_facilities)
    spatial_blob = " ".join(graph.site_env.spatial_layout_notes or [])
    util_descs = " ".join(f"{u.system_type} {u.description or ''}" for u in graph.utilities)

    # 1) 是否真实存在储罐/罐区（排除小型气液分离罐/缓冲罐及泛化废水描述）
    equip_no_small_pot = equip_names.replace("气液分离罐", "").replace("缓冲罐", "")
    has_tank_farm = any(
        tk in f"{bldg_names} {unit_names} {equip_no_small_pot}"
        for tk in ("储罐", "罐区", "酸罐", "球罐", "储槽", "装车鹤管", "罐泵")
    ) or ("罐区" in spatial_blob and "无罐区" not in spatial_blob)

    # 2) 是否真实建有厂内污水/废水处理站（排除“生活污水接管市政污水厂”）
    has_wastewater_station = any(
        wk in bldg_names for wk in ("污水", "废水", "事故池")
    ) or any(
        wk in (u.description or "")
        and not any(mun in (u.description or "") for mun in ("接管至", "依托当地污水管网", "市政污水管网"))
        for u in graph.utilities
        for wk in ("污水处理站", "废水处理站", "调节池", "生化池", "事故废水收集池")
    )

    # 3) 是否真实含制氮/液氮系统
    raw_util_desc_only = " ".join(u.description or "" for u in graph.utilities)
    has_nitrogen = any(nk in f"{bldg_names} {equip_names} {raw_util_desc_only}" for nk in ("制氮", "液氮", "氮气站", "氮气供气"))

    # 4) 清洗公辅条目显示名（杜绝在无制氮/无厂内污水站的租赁厂房项目上印出“空压制氮”或“污水处理站”）
    clean_util_items: list[str] = []
    has_power = "配电" in bldg_names or "变电" in bldg_names
    has_air = "空压" in f"{bldg_names} {equip_names} {raw_util_desc_only}"
    has_exhaust = any(ek in f"{bldg_names} {equip_names} {prot_names} {util_descs}" for ek in ("废气", "活性炭", "除尘", "水洗", "碱洗", "喷淋", "RTO", "焚烧"))
    has_heat = any(hk in f"{bldg_names} {equip_names} {raw_util_desc_only}" for hk in ("锅炉", "导热油", "热媒", "蒸汽"))

    for u in graph.utilities:
        st_nm = _normalize_diagram_text(u.system_type).strip()
        desc_u = u.description or ""
        if "供配电" in st_nm or "供电" in st_nm:
            has_power = True
            clean_util_items.append("供配电及配电房系统")
        elif "空压" in st_nm or "供气" in st_nm:
            has_air = True
            clean_util_items.append("空压制氮与供气系统" if has_nitrogen else "空压压缩空气供气系统")
        elif "废气" in st_nm:
            has_exhaust = True
            clean_util_items.append("废气收集净化处理系统")
        elif "废水" in st_nm or "污水" in st_nm:
            if has_wastewater_station:
                clean_util_items.append("厂区废水处理及事故收集设施")
        elif "供热" in st_nm or "锅炉" in st_nm or "导热油" in st_nm:
            has_heat = True
            clean_util_items.append(st_nm)
        elif "危废" in st_nm or "固废" in st_nm:
            clean_util_items.append("一般固废及危废规范暂存设施")
        elif "给排水" in st_nm:
            clean_util_items.append("市政给排水及循环冷却水系统")
        elif len(st_nm) <= 18 and "储罐" not in st_nm and "仓储" not in st_nm:
            clean_util_items.append(st_nm)

    # 动态生成第③区标题
    if has_wastewater_station:
        z3_title = "③ 公用辅助与环保处理设施区（动力/废气/污水）"
    else:
        parts_z3: list[str] = []
        if has_power:
            parts_z3.append("配电")
        if has_air:
            parts_z3.append("空压制氮" if has_nitrogen else "空压")
        if has_heat:
            parts_z3.append("供热")
        if has_exhaust:
            parts_z3.append("废气处理")
        if parts_z3:
            z3_title = f"③ {'、'.join(parts_z3[:3])}及公辅设施区"
        else:
            z3_title = "③ 公用辅助动力及环保设施区"

    z2_title = "② 仓储与罐区（原辅料/成品库及储罐区）" if has_tank_farm else "② 原料与成品仓储区"
    exhaust_util_desc = " ".join(
        re.sub(r"[^。；\n]*(?:固废|危废|废液焚烧|委外焚烧)[^。；\n]*[。；]?", "", u.description or "")
        for u in graph.utilities
        if any(k in (u.system_type or "") for k in ("废气", "尾气", "焚烧", "环保"))
        and not any(bk in (u.system_type or "") for bk in ("固废", "危废"))
    )
    has_rto = any(
        bool(re.search(r"(?<![A-Za-z])R?RTO(?![A-Za-z])|废气焚烧炉|蓄热焚烧", x, re.IGNORECASE))
        for x in (bldg_names, prot_names, equip_names, exhaust_util_desc)
    )
    mat_chem_probe = " ".join(m.name for m in graph.materials) + " " + unit_names + " " + bldg_names
    for benign_solid in ("聚碳酸酯", "聚对苯二甲酸", "不饱和聚酯树脂", "聚氨酯", "丙烯酸树脂", "硬脂酸", "塑料"):
        mat_chem_probe = mat_chem_probe.replace(benign_solid, "")
    has_corrosive_or_toxic_chem = any(
        ck in mat_chem_probe
        for ck in ("盐酸", "氢氟酸", "硫酸", "硝酸", "磷酸", "混酸", "氟", "氯气", "氢氧化", "液碱", "苯乙烯", "异氰酸酯", "MDI", "TDI", "酸酐", "甲醇", "乙醇", "异丙醇", "乙二醇", "丙酮", "丁酮", "二甲苯", "乙酸乙酯", "吡咯烷酮", "NMP", "DMF", "氨", "甲醛")
    )

    return {
        "has_tank_farm": has_tank_farm,
        "has_wastewater_station": has_wastewater_station,
        "has_nitrogen": has_nitrogen,
        "has_rto": has_rto,
        "has_exhaust": has_exhaust,
        "has_corrosive_or_toxic_chem": has_corrosive_or_toxic_chem,
        "clean_util_items": list(dict.fromkeys(clean_util_items)),
        "z2_title": z2_title,
        "z3_title": z3_title,
    }


def render_plant_zonation_map_png(
    graph: CanonicalProjectGraph,
    ccp_titles: list[str] | None = None,
    site_env: SiteEnvironment | None = None,
    fig_label: str | None = None,
) -> bytes:
    """绘制贴合项目真实建构筑物与公辅配置的《厂区总平面功能分区、风向关系及重点防护布置示意图》。"""
    final_w = 1800
    w_2x = final_w * SS
    margin = 48
    inner_x = margin + 40
    inner_w = w_2x - 2 * inner_x

    eff_env = site_env if site_env is not None else graph.site_env

    company = _normalize_diagram_text(
        graph.enterprise.company_name.value
        if graph.enterprise.company_name.is_present and graph.enterprise.company_name.value
        else "建设单位"
    )
    proj_title = _normalize_diagram_text(
        graph.project_title.value
        if graph.project_title.is_present and graph.project_title.value
        else "拟建工程项目"
    )
    dom_raw = eff_env.dominant_wind_direction.value if eff_env.dominant_wind_direction.is_present else None
    min_raw = eff_env.min_freq_wind_direction.value if eff_env.min_freq_wind_direction.is_present else None
    dom_code = _parse_wind_direction(dom_raw) or "ESE"
    min_code = _parse_wind_direction(min_raw) or ("WSW" if dom_code != "WSW" else "SW")

    north_adj = _clean_adjacent_text(eff_env.north_adjacent)
    south_adj = _clean_adjacent_text(eff_env.south_adjacent)
    west_adj = _clean_adjacent_text(eff_env.west_adjacent)
    east_adj = _clean_adjacent_text(eff_env.east_adjacent)
    has_adjacent = any((north_adj, south_adj, west_adj, east_adj))

    spatial_notes: list[str] = []
    for raw_note in eff_env.spatial_layout_notes or []:
        cn = _clean_spatial_note(str(raw_note))
        if cn and cn not in spatial_notes:
            spatial_notes.append(cn)
        if len(spatial_notes) >= 3:
            break

    # 修复断行拆碎的建筑名称（如 '20-副产品酸罐' + '区' -> '20-副产品酸罐区'）并过滤空残片
    repaired_buildings: list[tuple[str, str, str | None]] = []
    for b in graph.buildings:
        nm = _normalize_diagram_text(b.name).strip()
        if not nm or nm in ("--", "/"):
            continue
        if nm in ("区", "房", "库", "站") and repaired_buildings:
            prev_nm, prev_fz, prev_fc = repaired_buildings[-1]
            repaired_buildings[-1] = (f"{prev_nm}{nm}", prev_fz, prev_fc)
            continue
        fc = b.fire_hazard_class if b.fire_hazard_class and b.fire_hazard_class not in ("--", "/") else None
        repaired_buildings.append((nm, b.functional_zone, fc))

    feats = _inspect_real_plant_features(graph, repaired_buildings)
    has_tank_farm = bool(feats["has_tank_farm"])
    has_wastewater_station = bool(feats["has_wastewater_station"])
    has_rto = bool(feats["has_rto"])
    has_corrosive_or_toxic_chem = bool(feats["has_corrosive_or_toxic_chem"])
    z2_title = str(feats["z2_title"])
    z3_title = str(feats["z3_title"])

    # 分组统计四大分区真实建构筑物
    zone_buildings: dict[int, list[str]] = {0: [], 1: [], 2: [], 3: []}
    for nm, fz, fc in repaired_buildings:
        zi = _classify_building_zone(fz, nm)
        desc = nm
        if fc:
            fc_lbl = fc if fc.endswith("类") or fc == "民用" else f"{fc}类"
            if fc_lbl not in desc:
                desc += f"（{fc_lbl}）"
        if desc not in zone_buildings[zi]:
            zone_buildings[zi].append(desc)

    if not zone_buildings[0]:
        prod_units = [
            _normalize_diagram_text(u.name)
            for u in graph.evaluation_units
            if not any(k in u.name for k in ("储", "罐", "公用", "辅助", "办公"))
        ][:4]
        zone_buildings[0] = prod_units or ["主体生产车间"]
    if not zone_buildings[1]:
        zone_buildings[1] = ["原料与成品库及储罐区"] if has_tank_farm else ["原辅料暂存库与成品仓库"]
    if not zone_buildings[2]:
        clean_utils = list(feats["clean_util_items"])[:4]  # type: ignore[arg-type]
        zone_buildings[2] = clean_utils or ["供配电、空压及环保配套设施"]
    if not zone_buildings[3]:
        zone_buildings[3] = ["行政办公区及辅助生活服务用室"]

    probe_draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    zone_hdr_font = _load_cjk_font(36, bold=True)
    zone_item_font = _load_cjk_font(31, bold=False)
    adj_bold_font = _load_cjk_font(29, bold=True)
    adj_body_font = _load_cjk_font(28, bold=False)
    note_hdr_font = _load_cjk_font(33, bold=True)
    note_body_font = _load_cjk_font(29, bold=False)
    item_lh = _font_line_height(probe_draw, zone_item_font) + 6

    side_strip_w = 196.0 if has_adjacent else 0.0
    side_strip_gap = 18.0 if has_adjacent else 0.0
    horiz_strip_h = 64.0 if has_adjacent else 0.0
    horiz_strip_gap = 14.0 if has_adjacent else 0.0

    plot_x0 = inner_x + (side_strip_w + side_strip_gap if has_adjacent else 0.0)
    plot_x1 = inner_x + inner_w - (side_strip_w + side_strip_gap if has_adjacent else 0.0)
    plot_w = plot_x1 - plot_x0

    gap_x = 110.0 if has_adjacent else 124.0
    gap_y = 82.0
    col_w = (plot_w - gap_x) / 2.0
    b_w = col_w - 48.0

    def _estimate_zone_items_height(items: list[str]) -> float:
        shown = items[:4]
        total = 82.0
        for it in shown:
            wrapped = _wrap_cjk_text(probe_draw, f"▪ {it}", zone_item_font, int(b_w - 24))
            bh = len(wrapped) * item_lh + 16
            total += bh + 12
        return total

    z2_badge_cnt = 3 if has_tank_farm else (2 if has_corrosive_or_toxic_chem else 1)
    z2_reserve = 70.0 + z2_badge_cnt * 58.0

    z1_need = _estimate_zone_items_height(zone_buildings[0]) + 262
    z2_need = _estimate_zone_items_height(zone_buildings[1]) + z2_reserve
    row_top_h = max(z1_need, z2_need, 628.0 if has_adjacent else 486.0)

    z3_need = _estimate_zone_items_height(zone_buildings[2]) + 88
    z4_need = _estimate_zone_items_height(zone_buildings[3]) + 88
    row_bot_h = max(z3_need, z4_need, 416.0 if has_adjacent else 308.0)

    wrapped_spatial_lines: list[str] = []
    spatial_box_h = 0.0
    spatial_gap_h = 0.0
    if spatial_notes:
        for idx_n, sn in enumerate(spatial_notes, start=1):
            wrapped_spatial_lines.extend(
                _wrap_cjk_text(probe_draw, f"{idx_n}. {sn}", note_body_font, int(inner_w - 56))
            )
        note_lh = _font_line_height(probe_draw, note_body_font) + 8
        spatial_box_h = 56.0 + 18.0 + len(wrapped_spatial_lines) * note_lh + 16.0
        spatial_gap_h = 20.0

    title_font_hdr = _load_cjk_font(56, bold=True)
    sub_font_hdr = _load_cjk_font(36, bold=False)
    inner_hdr_w = w_2x - 2 * (margin + 44)
    map_title = "厂区总平面功能分区、风向方位关系及职业卫生防护设施布置示意图"
    map_sub = f"{company} — {proj_title}（功能分区逻辑示意，建筑精确坐标以签章总平面图为准）"
    hdr_t_lines = _wrap_cjk_text(probe_draw, map_title, title_font_hdr, inner_hdr_w)
    hdr_s_lines = _wrap_cjk_text(probe_draw, map_sub, sub_font_hdr, inner_hdr_w)
    est_top_y = (
        margin
        + 36
        + len(hdr_t_lines) * (_font_line_height(probe_draw, title_font_hdr) + 10)
        + 6
        + len(hdr_s_lines) * (_font_line_height(probe_draw, sub_font_hdr) + 8)
        + 16
        + 34
    )

    nav_h = 152.0
    legend_h = 268.0
    adj_extra_h = 2.0 * (horiz_strip_h + horiz_strip_gap) if has_adjacent else 0.0
    total_h_2x = (
        est_top_y
        + nav_h
        + 22.0
        + adj_extra_h
        + row_top_h
        + gap_y
        + row_bot_h
        + 22.0
        + spatial_box_h
        + spatial_gap_h
        + legend_h
        + margin
        + 84.0
    )
    final_h = max(1060, math.ceil(total_h_2x / SS))
    h_2x = final_h * SS
    img_2x, draw = _new_canvas(final_w, final_h)

    lbl = _format_fig_label(fig_label, "图 4-1")
    top_y = _draw_outer_frame_and_title(
        draw,
        w_2x,
        h_2x,
        map_title,
        map_sub,
        f"{lbl}  厂区总平面功能分区、风向方位关系及职业卫生防护设施布置示意图",
        "依据 GBZ 1—2010 / GB 38144—2025 / GB 50016",
    )

    # 顶部风向导航栏 + 右上角主导/最小频率双箭头复合风向标
    draw.rectangle([inner_x, top_y, inner_x + inner_w, top_y + nav_h], fill=FILL_SUBTLE, outline=INK_BLACK, width=3)
    _draw_compass_rose(draw, inner_x + 84, top_y + nav_h * 0.55, 40)
    _draw_wind_indicator(
        draw, inner_x + 246, top_y + nav_h * 0.50, dom_code, f"主导风向：{COMPASS_16_CN[dom_code]}", dashed=False
    )
    _draw_wind_indicator(
        draw,
        inner_x + 940,
        top_y + nav_h * 0.50,
        min_code,
        f"最小频率风向：{COMPASS_16_CN[min_code]}（产害区宜居上风侧）",
        dashed=True,
    )
    dial_div_x = inner_x + inner_w - 566
    draw.line([(dial_div_x, top_y + 16), (dial_div_x, top_y + nav_h - 16)], fill=BORDER_LIGHT, width=2)
    dial_lbl_font = _load_cjk_font(25, bold=True)
    dial_sub_font = _load_cjk_font(24, bold=False)
    draw.text((dial_div_x + 18, top_y + 22), "风向方位标（实线主导/虚线最小）", font=dial_lbl_font, fill=INK_BLACK)
    draw.text((dial_div_x + 18, top_y + 64), f"▪ 主导：{dom_code}   ▪ 最小：{min_code}", font=dial_sub_font, fill=INK_DARK)
    draw.text((dial_div_x + 18, top_y + 102), "▪ 箭头指向下风扩散去向", font=dial_sub_font, fill=INK_MUTED)
    _draw_dual_wind_compass_dial(draw, inner_x + inner_w - 78, top_y + nav_h * 0.58, 44, dom_code, min_code)

    cur_block_y = top_y + nav_h + 22.0

    # 【北侧厂界】邻接实况条
    if has_adjacent:
        n_txt = f"【北侧厂界】{north_adj or '园区规划工业用地 / 厂界道路'}"
        _draw_dashed_rect(
            draw,
            (plot_x0, cur_block_y, plot_x1, cur_block_y + horiz_strip_h),
            outline=INK_DARK,
            width=3,
            fill=FILL_HEADER,
        )
        n_txt = _safe_clip_caption_to_width(draw, n_txt, adj_bold_font, int(plot_w - 40))
        nw, nh = _measure_text(draw, n_txt, adj_bold_font)
        draw.text(
            (plot_x0 + (plot_w - nw) / 2.0, cur_block_y + (horiz_strip_h - nh) / 2.0 - 2),
            n_txt,
            font=adj_bold_font,
            fill=INK_BLACK,
        )
        cur_block_y += horiz_strip_h + horiz_strip_gap

    leg_y1 = h_2x - margin - 82.0
    leg_y0 = leg_y1 - legend_h
    spatial_y1 = leg_y0 - spatial_gap_h
    spatial_y0 = spatial_y1 - spatial_box_h

    map_y0 = cur_block_y
    map_y1 = spatial_y0 - 22.0 - (horiz_strip_h + horiz_strip_gap if has_adjacent else 0.0)
    avail_map_h = max(680.0, map_y1 - map_y0 - gap_y)
    if row_top_h + row_bot_h > 0:
        ratio_top = row_top_h / (row_top_h + row_bot_h)
        row_top_h = avail_map_h * ratio_top
        row_bot_h = avail_map_h - row_top_h

    # 【西侧厂界】、【东侧厂界】与【南侧厂界】邻接实况条
    if has_adjacent:
        def _draw_side_adjacent_strip(sx0: float, sx1: float, hdr_lbl: str, body_txt: str) -> None:
            _draw_dashed_rect(draw, (sx0, map_y0, sx1, map_y1), outline=INK_DARK, width=3, fill=FILL_SUBTLE)
            sw = sx1 - sx0
            draw.rectangle([sx0, map_y0, sx1, map_y0 + 58], fill=FILL_HEADER, outline=INK_DARK, width=2)
            hw, hh = _measure_text(draw, hdr_lbl, adj_bold_font)
            draw.text((sx0 + (sw - hw) / 2.0, map_y0 + (58 - hh) / 2.0 - 2), hdr_lbl, font=adj_bold_font, fill=INK_BLACK)
            # 仅当整行超宽时将末尾短括号间距如 '（15m）' 独立成行防跨行拆碎；短文本如 '空地（相邻）' 保持单行完整
            clean_b = _balance_parentheses(body_txt)
            if _measure_text(draw, clean_b, adj_body_font)[0] > int(sw - 24):
                norm_b = re.sub(r"(?<=[\u4e00-\u9fff])(（[^（）]{1,8}）)$", r"\n\1", clean_b)
            else:
                norm_b = clean_b
            lines = _wrap_cjk_text(draw, norm_b, adj_body_font, int(sw - 24))
            lh = _font_line_height(draw, adj_body_font)
            tot_h = len(lines) * lh + max(0, len(lines) - 1) * 10
            start_y = max(map_y0 + 74, map_y0 + 58 + (map_y1 - map_y0 - 58 - tot_h) / 2.0)
            _draw_wrapped_lines(
                draw, lines, sx0 + 12, start_y, adj_body_font, INK_DARK, 10, align="center", box_width=sw - 24
            )

        _draw_side_adjacent_strip(
            inner_x,
            inner_x + side_strip_w,
            "【西侧厂界】",
            west_adj or "园区规划用地/厂界道路",
        )
        _draw_side_adjacent_strip(
            inner_x + inner_w - side_strip_w,
            inner_x + inner_w,
            "【东侧厂界】",
            east_adj or "园区规划用地/厂界道路",
        )

        south_y0 = map_y1 + horiz_strip_gap
        s_txt = f"【南侧厂界】{south_adj or '园区规划工业用地 / 厂界道路'}"
        _draw_dashed_rect(
            draw,
            (plot_x0, south_y0, plot_x1, south_y0 + horiz_strip_h),
            outline=INK_DARK,
            width=3,
            fill=FILL_HEADER,
        )
        s_txt = _safe_clip_caption_to_width(draw, s_txt, adj_bold_font, int(plot_w - 40))
        sw_txt, sh_txt = _measure_text(draw, s_txt, adj_bold_font)
        draw.text(
            (plot_x0 + (plot_w - sw_txt) / 2.0, south_y0 + (horiz_strip_h - sh_txt) / 2.0 - 2),
            s_txt,
            font=adj_bold_font,
            fill=INK_BLACK,
        )

    z1_box = (plot_x0, map_y0, plot_x0 + col_w, map_y0 + row_top_h)
    z2_box = (plot_x0 + col_w + gap_x, map_y0, plot_x1, map_y0 + row_top_h)
    z3_box = (plot_x0, map_y0 + row_top_h + gap_y, plot_x0 + col_w, map_y1)
    z4_box = (plot_x0 + col_w + gap_x, map_y0 + row_top_h + gap_y, plot_x1, map_y1)

    v_corridor = (plot_x0 + col_w, map_y0, plot_x0 + col_w + gap_x, map_y1)
    h_corridor = (plot_x0, map_y0 + row_top_h, plot_x1, map_y0 + row_top_h + gap_y)
    draw.rectangle(v_corridor, fill=FILL_BUFFER)
    draw.rectangle(h_corridor, fill=FILL_BUFFER)
    _draw_dashed_line(
        draw, (plot_x0 + col_w + gap_x * 0.5, map_y0 + 10), (plot_x0 + col_w + gap_x * 0.5, map_y1 - 10), fill=BORDER_LIGHT, width=3
    )
    _draw_dashed_line(
        draw, (plot_x0 + 10, map_y0 + row_top_h + gap_y * 0.5), (plot_x1 - 10, map_y0 + row_top_h + gap_y * 0.5), fill=BORDER_LIGHT, width=3
    )

    corr_font = _load_cjk_font(29, bold=True)
    corr_txt = "安全卫生防护隔离通道带（GBZ 1 / GB 50016 分区防火卫生间距）"
    cw, ch = _measure_text(draw, corr_txt, corr_font)
    cx_mid = plot_x0 + plot_w * 0.5
    cy_mid = map_y0 + row_top_h + gap_y * 0.5
    draw.rectangle(
        [cx_mid - cw * 0.5 - 16, cy_mid - ch * 0.5 - 6, cx_mid + cw * 0.5 + 16, cy_mid + ch * 0.5 + 6],
        fill=BG_WHITE,
        outline=BORDER_LIGHT,
        width=2,
    )
    draw.text((cx_mid - cw * 0.5, cy_mid - ch * 0.5 - 2), corr_txt, font=corr_font, fill=INK_DARK)

    def _draw_zone_frame(
        box: tuple[float, float, float, float],
        title: str,
        items: list[str],
        fill_bg: str,
        dashed_border: bool = False,
        reserve_bottom: float = 24.0,
    ) -> float:
        x0, y0, x1, y1 = box
        if dashed_border:
            _draw_dashed_rect(draw, box, outline=INK_BLACK, width=4, fill=fill_bg)
        else:
            draw.rectangle([x0, y0, x1, y1], fill=fill_bg, outline=INK_BLACK, width=4)
        draw.rectangle([x0, y0, x1, y0 + 64], fill=FILL_HEADER, outline=INK_BLACK, width=3)
        hdr_txt = _safe_clip_caption_to_width(draw, title, zone_hdr_font, int(x1 - x0 - 36))
        draw.text((x0 + 18, y0 + 11), hdr_txt, font=zone_hdr_font, fill=INK_BLACK)

        shown = items[:4]
        b_y = y0 + 82
        b_x = x0 + 24
        box_inner_w = (x1 - x0) - 48
        for it in shown:
            wrapped = _wrap_cjk_text(draw, f"▪ {_balance_parentheses(it)}", zone_item_font, int(box_inner_w - 24))
            lh = _font_line_height(draw, zone_item_font) + 6
            bh = len(wrapped) * lh + 16
            if b_y + bh > y1 - reserve_bottom:
                break
            draw.rectangle([b_x, b_y, b_x + box_inner_w, b_y + bh], fill=BG_WHITE, outline=INK_DARK, width=2)
            _draw_wrapped_lines(draw, wrapped, b_x + 12, b_y + 8, zone_item_font, INK_BLACK, 6)
            b_y += bh + 12
        return b_y

    def _infer_zone_bearing_tag(items: list[str], extra_kw: tuple[str, ...]) -> str:
        if not spatial_notes:
            return ""
        b_names = [re.sub(r"（[^（）]*）", "", it).strip() for it in items if len(it.strip()) >= 2]
        kws = [k for k in (*b_names, *extra_kw) if len(k) >= 2]
        for note in spatial_notes:
            for clause in re.split(r"[；;。]", note):
                if any(k in clause for k in kws):
                    m_dir = re.search(r"(东北侧|东南侧|西北侧|西南侧|东侧|南侧|西侧|北侧|东北角|东南角|西北角|西南角|东部|南部|西部|北部|中部)", clause)
                    if m_dir:
                        return f"〔{m_dir.group(1)}〕"
        return ""

    z1_hdr = f"① 主体生产装置区（产害重点控制区）{_infer_zone_bearing_tag(zone_buildings[0], ('车间', '生产', '装置'))}"
    z2_hdr = f"{z2_title}{_infer_zone_bearing_tag(zone_buildings[1], ('罐', '库', '储', '仓储', '仓'))}"
    z3_hdr = f"{z3_title}{_infer_zone_bearing_tag(zone_buildings[2], ('公用', '环保', 'RTO', '污水', '空压', '变配电'))}"
    z4_hdr = f"④ 厂前行政办公与生活服务区{_infer_zone_bearing_tag(zone_buildings[3], ('办公', '研发', '宿舍', '食堂', '综合楼', '厂前'))}"

    z1_next_y = _draw_zone_frame(z1_box, z1_hdr, zone_buildings[0], BG_WHITE, reserve_bottom=254)
    z2_next_y = _draw_zone_frame(z2_box, z2_hdr, zone_buildings[1], BG_WHITE, reserve_bottom=z2_reserve - 6)
    z3_next_y = _draw_zone_frame(z3_box, z3_hdr, zone_buildings[2], FILL_SUBTLE, reserve_bottom=78)
    z4_next_y = _draw_zone_frame(z4_box, z4_hdr, zone_buildings[3], FILL_SUBTLE, dashed_border=True, reserve_bottom=78)

    ccp_list = _prioritize_core_ccp_titles(ccp_titles)
    ccp_summary = " / ".join(ccp_list[:2]) if ccp_list else "主体产害工序投料、加工及包装工位"
    fixed_gas_note = _select_fixed_gas_detector_note(graph)

    badge_max_w = col_w - 48
    my = max(z1_next_y + 8, z1_box[3] - 250)
    if my + 224 <= z1_box[3] - 6:
        my += _draw_marker_badge(draw, z1_box[0] + 24, my, "[CCP]", f"关键控制点：{ccp_summary}", inverted=True, max_width=badge_max_w) + 12
        if fixed_gas_note or has_corrosive_or_toxic_chem:
            gas_lbl = f"固定式气体报警/监测点（{fixed_gas_note or '声光报警联锁排风'}）"
            my += _draw_marker_badge(draw, z1_box[0] + 24, my, "[GAS]", gas_lbl, max_width=badge_max_w) + 12
        else:
            my += _draw_marker_badge(draw, z1_box[0] + 24, my, "[VENT]", "产尘产热工位局部排风罩与机械全面通风", max_width=badge_max_w) + 12
        if has_corrosive_or_toxic_chem or any("洗眼" in (e.item_name or "") or "喷淋" in (e.item_name or "") for e in graph.emergency_configs):
            my += _draw_marker_badge(draw, z1_box[0] + 24, my, "[EW]", "应急喷淋洗眼器（GB 38144—2025 R≤15m）", max_width=badge_max_w) + 12
        else:
            my += _draw_marker_badge(draw, z1_box[0] + 24, my, "[AID]", "车间现场应急急救药箱与个体防护用品柜", max_width=badge_max_w) + 12
        _draw_marker_badge(draw, z1_box[0] + 24, my, "[SIGN]", "车间入口职业病危害公告栏与岗位告知卡", max_width=badge_max_w)

    # 第②区徽标：无储罐项目绝不凭空画“罐区报警/化学品装卸洗眼器”！
    my2 = max(z2_next_y + 8, z2_box[3] - (z2_badge_cnt * 58.0 + 12.0))
    if has_tank_farm:
        if my2 + 168 <= z2_box[3] - 6:
            my2 += _draw_marker_badge(draw, z2_box[0] + 24, my2, "[GAS]", "储罐及装卸区固定式泄漏探测报警联锁", max_width=badge_max_w) + 12
            my2 += _draw_marker_badge(draw, z2_box[0] + 24, my2, "[EW]", "化学品装卸及罐区应急喷淋洗眼器（R≤15m）", max_width=badge_max_w) + 12
            _draw_marker_badge(draw, z2_box[0] + 24, my2, "[SIGN]", "防火防爆、当心中毒及安全疏散警示标识", max_width=badge_max_w)
    elif has_corrosive_or_toxic_chem:
        if my2 + 110 <= z2_box[3] - 6:
            my2 += _draw_marker_badge(draw, z2_box[0] + 24, my2, "[VENT]", "化学品原料库机械排风与防渗漏漫流围堰", max_width=badge_max_w) + 12
            _draw_marker_badge(draw, z2_box[0] + 24, my2, "[SIGN]", "化学品安全技术说明书告知牌与警示标识", max_width=badge_max_w)
    else:
        if my2 + 52 <= z2_box[3] - 6:
            _draw_marker_badge(draw, z2_box[0] + 24, z2_box[3] - 62, "[SIGN]", "仓储定置分区标识、消防与安全疏散通道", max_width=badge_max_w)

    # 第③区徽标：无污水站项目绝不凭空画“污水站”！
    if has_wastewater_station and has_rto:
        z3_tag, z3_badge_txt = "[GAS]", "污水站及RTO废气处理设施监控与隔声降噪"
    elif has_wastewater_station:
        z3_tag, z3_badge_txt = "[GAS]", "污水处理站及废气净化设施监控与隔声降噪"
    else:
        z3_tag, z3_badge_txt = "[CTRL]", "空压/风机隔声减振与废气净化装置运行监控"
    if z3_next_y + 52 <= z3_box[3] - 8:
        _draw_marker_badge(draw, z3_box[0] + 24, z3_box[3] - 62, z3_tag, z3_badge_txt, max_width=badge_max_w)
    if z4_next_y + 52 <= z4_box[3] - 8:
        _draw_marker_badge(draw, z4_box[0] + 24, z4_box[3] - 62, "[SIGN]", "厂前区职业卫生管理公示栏与应急集合点", max_width=badge_max_w)

    if spatial_notes and wrapped_spatial_lines:
        draw.rectangle([inner_x, spatial_y0, inner_x + inner_w, spatial_y1], fill=BG_WHITE, outline=INK_BLACK, width=3)
        draw.rectangle([inner_x, spatial_y0, inner_x + inner_w, spatial_y0 + 56], fill=FILL_HEADER, outline=INK_BLACK, width=3)
        draw.text(
            (inner_x + 24, spatial_y0 + 10),
            "总平面空间方位与卫生间距核查摘要（依据工程资料提取）",
            font=note_hdr_font,
            fill=INK_BLACK,
        )
        _draw_wrapped_lines(
            draw,
            wrapped_spatial_lines,
            inner_x + 28,
            spatial_y0 + 72,
            note_body_font,
            INK_DARK,
            8,
        )

    # 底部完整标准图例框
    draw.rectangle([inner_x, leg_y0, inner_x + inner_w, leg_y1], fill=FILL_SUBTLE, outline=INK_BLACK, width=3)
    draw.rectangle([inner_x, leg_y0, inner_x + inner_w, leg_y0 + 54], fill=FILL_HEADER, outline=INK_BLACK, width=3)
    draw.text((inner_x + 24, leg_y0 + 9), "标准图例与卫生防护设施配置说明", font=zone_hdr_font, fill=INK_BLACK)

    col1_x = inner_x + 28
    col2_x = inner_x + inner_w * 0.51
    r1_y = leg_y0 + 72
    r2_y = r1_y + 64
    r3_y = r2_y + 64

    leg_col_w = inner_w * 0.47
    _draw_marker_badge(draw, col1_x, r1_y, "[CCP]", "职业病危害关键控制点（重点工程防护与监测）", inverted=True, max_width=leg_col_w)
    if fixed_gas_note or has_corrosive_or_toxic_chem or has_tank_farm:
        _draw_marker_badge(draw, col1_x, r2_y, "[GAS]", "固定式气体探测器（声光报警联锁事故排风）", max_width=leg_col_w)
        _draw_marker_badge(draw, col2_x, r1_y, "[EW]", "应急喷淋洗眼器（GB 38144—2025 R≤15m 可达）", max_width=leg_col_w)
    else:
        _draw_marker_badge(draw, col1_x, r2_y, "[VENT]", "局部负压集气排风罩与机械全面排风设施", max_width=leg_col_w)
        _draw_marker_badge(draw, col2_x, r1_y, "[CTRL]", "高噪声动力设备减振隔声与净化设施运行监控", max_width=leg_col_w)
    _draw_marker_badge(draw, col2_x, r2_y, "[SIGN]", "职业病危害公告栏、警示标识及应急集合点", max_width=leg_col_w)

    leg_note_font = _load_cjk_font(28, bold=False)
    draw.text(
        (col1_x, r3_y + 4),
        f"注：实线框为生产及仓储公辅区；虚线框为行政办公生活区；风向按 {COMPASS_16_CN[dom_code]}（主导）/ {COMPASS_16_CN[min_code]}（最小频率）标绘。",
        font=leg_note_font,
        fill=INK_DARK,
    )

    return _finalize_png_bytes(img_2x, final_w, final_h)


__all__ = [
    "render_eval_procedure_png",
    "render_qc_procedure_png",
    "render_wind_rose_png",
    "render_process_hazard_flowchart_png",
    "render_plant_zonation_map_png",
]
