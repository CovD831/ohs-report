"""化学名称、CAS 号与国家标准编号的确定性规范化工具（严禁不安全的前缀模糊匹配）。"""
from __future__ import annotations

import re
import unicodedata

_DASH_TRANSLATION = str.maketrans(
    {
        "—": "-",
        "–": "-",
        "－": "-",
        "−": "-",
        "‐": "-",
        "‑": "-",
        "‒": "-",
        "―": "-",
    }
)


def normalize_chem_name(name: str | None) -> str:
    """NFKC 规范化，统一全半角括号/逗号/连接符，剔除全部空白并转小写，绝不截断化学名。"""
    if not name:
        return ""
    s = unicodedata.normalize("NFKC", str(name))
    s = s.translate(_DASH_TRANSLATION)
    s = s.replace("（", "(").replace("）", ")").replace("［", "[").replace("］", "]").replace("，", ",")
    s = re.sub(r"\s+", "", s)
    return s.lower()


def extract_core_chem_name(name: str | None) -> str:
    """仅剥离尾部的状态、计价或异构体括号说明（如 '二甲苯（全部异构体）' -> '二甲苯'）。"""
    n = normalize_chem_name(name)
    return re.sub(r"(?:\([^()]*\))+$", "", n).strip()


def normalize_cas(cas: str | None) -> str:
    """提取合法的 CAS 登录号（digits-digits-digit），兼容全角连字符与全角数字。"""
    if not cas:
        return ""
    s = unicodedata.normalize("NFKC", str(cas)).translate(_DASH_TRANSLATION).strip()
    m = re.search(r"\b(\d{2,7}-\d{2}-\d)\b", s)
    return m.group(1) if m else ""


def normalize_standard_key(code: str | None) -> str:
    """提取不含年代号的标准族主键（如 'GBZ 2.1—2019' -> 'GBZ2.1'）。"""
    if not code:
        return ""
    s = unicodedata.normalize("NFKC", str(code)).strip().upper()
    s = s.translate(_DASH_TRANSLATION)
    s = re.sub(r"[-]\s*(19|20)\d{2}\b.*$", "", s)
    return re.sub(r"\s+", "", s)
