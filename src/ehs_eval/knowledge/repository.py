"""只读权威标准与化学品知识库访问仓储 (StandardsRepository)。

核心安全保障：
1. 强制通过 SQLite URI `mode=ro` 只读连接访问 `standards_kb.sqlite`。
2. 职业接触限值 (OEL) 检索实行严格四级消歧（CAS 精确匹配 -> 标准名精确匹配 -> 已核实同义词精确匹配 -> 去括号主名最短精确匹配），
   **绝对禁止前缀 `LIKE 'X%'` 匹配**（防止将『甲苯』误配为『甲苯-2,4-二异氰酸酯』）。
3. 剧毒/高毒判定严格对齐《高毒物品目录（2003年版）》（卫法监发〔2003〕142号），绝不因 GHS 缺项而误判丙酮等常规溶剂为高毒。
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
import weakref
from pathlib import Path

from pydantic import BaseModel, Field

from ehs_eval.config import STANDARDS_KB_PATH
from ehs_eval.knowledge.normalizer import (
    extract_core_chem_name,
    normalize_cas,
    normalize_chem_name,
    normalize_standard_key,
)


class OELRecord(BaseModel):
    """单条职业接触限值记录（涵盖化学毒物、粉尘、物理因素）。"""

    factor_name: str
    factor_type: str
    cas: str | None = None
    oel_type: str
    value_raw: str
    value_num: float | None = None
    unit: str
    conditions: str | None = None
    note: str | None = None
    source_standard: str
    matched_via: str = Field(..., description="命中路径：cas / exact_name / synonym / core_name")


class ChemicalSafetyProfile(BaseModel):
    """化学物质综合职业卫生与安全特征档案。"""

    query_name: str
    canonical_name: str | None = None
    cas: str | None = None
    in_hazchem_catalog: bool = False
    in_highly_toxic_catalog: bool = False
    highly_toxic_doc_code: str | None = None
    iarc_group: str | None = None
    ghs_classifications: list[str] = Field(default_factory=list)
    health_effects: list[str] = Field(default_factory=list)
    exposure_routes: list[str] = Field(default_factory=list)
    oel_limits: list[OELRecord] = Field(default_factory=list)


class SurveillanceRuleItem(BaseModel):
    """GBZ 188—2025 职业健康监护技术规范条目。"""

    factor: str
    section: str | None = None
    check_type: str
    target_disease_or_contraindication: str | None = None
    cycle: str | None = None
    mandatory_items: str | None = None
    source_standard: str


class StandardStatusInfo(BaseModel):
    """国家/行业标准现行有效性核验结果。"""

    code_key: str
    latest_active_code: str | None = None
    name: str | None = None
    state: str = Field(..., description="现行/实施中 / 待实施 / 废止 / 未收录")
    replaced_by_or_replaces: str | None = None
    repealed_codes: list[str] = Field(default_factory=list)


class IndustryRiskMatch(BaseModel):
    """建设项目职业病危害风险分类目录匹配结果。"""

    industry_code: str
    industry_name: str
    risk_level: str
    source: str


class RegulationCitation(BaseModel):
    """分层法律法规引用条目。"""

    name: str
    hierarchy_level: str
    citation_text: str


class ChecklistStandardRule(BaseModel):
    """标准符合性检查表规则条目（源自 GBZ 1 / GBZ/T 194 / GB/T 16758 / GBZ/T 225 等）。"""

    theme: str
    requirement: str
    standard_code: str
    clause: str | None = None
    check_point: str | None = None



class StandardsRepository:
    """权威标准与化学品知识库只读查询器。"""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path or STANDARDS_KB_PATH
        if not self._db_path.exists():
            raise FileNotFoundError(
                f"权威标准库不存在: {self._db_path}，请先运行 scripts/build_standards_kb.py"
            )
        self._conn = sqlite3.connect(f"file:{self._db_path}?mode=ro", uri=True)
        self._conn.row_factory = sqlite3.Row
        self._finalizer = weakref.finalize(self, self._conn.close)

    def close(self) -> None:
        self._finalizer()

    def __enter__(self) -> StandardsRepository:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def lookup_oel(
        self,
        factor_name: str,
        *,
        cas: str | None = None,
        free_sio2_pct: float | None = None,
    ) -> list[OELRecord]:
        """严格四级消歧检索 OEL 职业接触限值（含粉尘游离 SiO2 分档）。"""
        cas_clean = normalize_cas(cas)
        n_norm = normalize_chem_name(factor_name)
        if not n_norm and not cas_clean:
            return []

        # 特殊专业规则：若给定游离二氧化硅含量 >= 10%，按 GBZ 2.1 矽尘分档精确路由
        if free_sio2_pct is not None and free_sio2_pct >= 10.0 and ("尘" in factor_name or "粉" in factor_name):
            if free_sio2_pct <= 50.0:
                cond_kw = "10 %≤游离SiO2含量≤50 %"
            elif free_sio2_pct <= 80.0:
                cond_kw = "50 %＜游离SiO2含量≤80 %"
            else:
                cond_kw = "游离SiO2含量＞80 %"
            rows = self._conn.execute(
                "SELECT * FROM oel_limit WHERE name_norm = '矽尘' AND conditions = ? ORDER BY id",
                (cond_kw,),
            ).fetchall()
            if rows:
                return [self._row_to_oel(r, "silica_sio2_tier") for r in rows]

        # 第一级：CAS 精确匹配（仅当该名称不明显指向别的物理因素）
        if cas_clean:
            rows = self._conn.execute(
                "SELECT * FROM oel_limit WHERE cas_norm = ? ORDER BY LENGTH(factor_name), id",
                (cas_clean,),
            ).fetchall()
            if rows:
                # 若同一 CAS 对应多个条目（如总尘与呼尘），仅保留与同 factor_name 族的记录
                primary_name = rows[0]["factor_name"]
                matched = [r for r in rows if r["factor_name"] == primary_name]
                return [self._row_to_oel(r, "cas") for r in matched]

        # 第二级：规范化全名精确匹配
        rows = self._conn.execute(
            "SELECT * FROM oel_limit WHERE name_norm = ? ORDER BY id", (n_norm,)
        ).fetchall()
        if rows:
            return [self._row_to_oel(r, "exact_name") for r in rows]

        # 第三级：经人工/精确字典核实的同义词表匹配（如 '2-丁酮' -> '甲乙酮（2-丁酮）'）
        syn = self._conn.execute(
            "SELECT canonical_oel_name FROM chemical_synonym WHERE alias_norm = ? ORDER BY id LIMIT 1",
            (n_norm,),
        ).fetchone()
        if syn:
            canon_norm = normalize_chem_name(syn["canonical_oel_name"])
            rows = self._conn.execute(
                "SELECT * FROM oel_limit WHERE name_norm = ? ORDER BY id", (canon_norm,)
            ).fetchall()
            if not rows:
                canon_core = extract_core_chem_name(syn["canonical_oel_name"])
                if canon_core:
                    rows = self._conn.execute(
                        "SELECT * FROM oel_limit WHERE core_name_norm = ? ORDER BY LENGTH(factor_name), id",
                        (canon_core,),
                    ).fetchall()
                    if rows:
                        best_name = rows[0]["factor_name"]
                        rows = [r for r in rows if r["factor_name"] == best_name]
            if rows:
                return [self._row_to_oel(r, "synonym") for r in rows]

        # 第四级：去尾部括号主名精确相等（如 '二甲苯' 命中 '二甲苯（全部异构体）'，绝不命中 '甲苯-2,4-二异氰酸酯'）
        core = extract_core_chem_name(factor_name)
        if core:
            rows = self._conn.execute(
                "SELECT * FROM oel_limit WHERE core_name_norm = ? ORDER BY LENGTH(factor_name), id",
                (core,),
            ).fetchall()
            if rows:
                best_name = rows[0]["factor_name"]
                matched = [r for r in rows if r["factor_name"] == best_name]
                return [self._row_to_oel(r, "core_name") for r in matched]

        return []

    def lookup_chemical_safety(
        self, name: str, *, cas: str | None = None
    ) -> ChemicalSafetyProfile:
        """聚合查询某化学品的危化品属性、高毒目录属性、IARC 致癌分级、GHS 分类、健康效应及 OEL。"""
        oels = self.lookup_oel(name, cas=cas)
        resolved_cas = normalize_cas(cas) or (oels[0].cas if oels and oels[0].cas else None)
        canonical_name = oels[0].factor_name if oels else None
        n_norm = normalize_chem_name(name)
        strip_name = name.strip()

        # 1. 高毒物品目录精确核对（仅按 CAS 或精确名称/精确别名核对，杜绝近似匹配误伤丙酮！）
        ht_row = None
        if resolved_cas:
            ht_row = self._conn.execute(
                "SELECT * FROM highly_toxic_item WHERE cas = ? LIMIT 1", (resolved_cas,)
            ).fetchone()
        if not ht_row and n_norm:
            ht_row = self._conn.execute(
                "SELECT * FROM highly_toxic_item WHERE name_norm = ? OR LOWER(alias) = ? LIMIT 1",
                (n_norm, n_norm),
            ).fetchone()

        # 2. 危险化学品目录核对
        hc_row = None
        if resolved_cas:
            hc_row = self._conn.execute(
                "SELECT * FROM hazchem_item WHERE cas = ? LIMIT 1", (resolved_cas,)
            ).fetchone()
        if not hc_row:
            hc_row = self._conn.execute(
                "SELECT * FROM hazchem_item WHERE name = ? OR alias = ? LIMIT 1",
                (strip_name, strip_name),
            ).fetchone()
            if hc_row and not resolved_cas:
                resolved_cas = normalize_cas(hc_row["cas"])

        # 3. GHS 分类与 IARC 致癌分类
        ghs_rows = []
        if resolved_cas:
            ghs_rows = self._conn.execute(
                "SELECT hazard_raw FROM ghs_class WHERE cas = ?", (resolved_cas,)
            ).fetchall()
        if not ghs_rows:
            ghs_rows = self._conn.execute(
                "SELECT hazard_raw FROM ghs_class WHERE name = ? OR alias = ?",
                (strip_name, strip_name),
            ).fetchall()
        ghs_list: list[str] = []
        for r in ghs_rows:
            for seg in (r["hazard_raw"] or "").split(";"):
                seg = seg.strip()
                if seg and seg not in ghs_list:
                    ghs_list.append(seg)

        iarc_group = None
        if resolved_cas:
            iarc_row = self._conn.execute(
                "SELECT group_ FROM iarc_class WHERE cas = ? LIMIT 1", (resolved_cas,)
            ).fetchone()
            if iarc_row:
                iarc_group = iarc_row["group_"]

        # 4. 健康损害效应与侵入途径
        he_rows = []
        if resolved_cas:
            he_rows = self._conn.execute(
                "SELECT effect, route FROM health_effect WHERE cas = ?", (resolved_cas,)
            ).fetchall()
        if not he_rows:
            lookup_nm = canonical_name or strip_name
            he_rows = self._conn.execute(
                "SELECT effect, route FROM health_effect WHERE factor = ?", (lookup_nm,)
            ).fetchall()

        effects: list[str] = []
        routes: list[str] = []
        for r in he_rows:
            if r["effect"] and r["effect"] not in effects:
                effects.append(r["effect"])
            if r["route"] and r["route"] not in routes:
                routes.append(r["route"])

        return ChemicalSafetyProfile(
            query_name=name,
            canonical_name=canonical_name or (hc_row["name"] if hc_row else None),
            cas=resolved_cas,
            in_hazchem_catalog=hc_row is not None,
            in_highly_toxic_catalog=ht_row is not None,
            highly_toxic_doc_code=ht_row["doc_code"] if ht_row else None,
            iarc_group=iarc_group,
            ghs_classifications=ghs_list,
            health_effects=effects,
            exposure_routes=routes,
            oel_limits=oels,
        )

    def is_recognized_hazard_factor(
        self, factor_name: str, *, cas: str | None = None
    ) -> bool:
        """核验某词条是否属于法定《职业病危害因素分类目录》或具备 GBZ 2.1/2.2 接触限值/高毒目录属性。

        用于拦截原辅材料台账或复合表列中混入的无挥发/无接触限值惰性多元醇、树脂聚合物或包装材料，
        防止『1,1,1-三羟基丙烷』等普通原料冒充职业病危害因素进入限值表。
        """
        fn = factor_name.strip()
        if not fn:
            return False
        if any(
            eq_kw in fn
            for eq_kw in (
                "除尘器",
                "集尘罩",
                "吸尘",
                "振动筛",
                "给料机",
                "风机",
                "排风",
                "净化塔",
                "过滤器",
            )
        ):
            return False
        if any(pf in fn for pf in ("噪声", "高温", "工频电场", "电焊弧光", "紫外辐射", "振动")):
            return True
        if "尘" in fn or fn in ("炭黑", "白炭黑"):
            return True
        if self.lookup_oel(fn, cas=cas):
            return True
        cas_clean = normalize_cas(cas)
        n_norm = normalize_chem_name(fn)
        core = extract_core_chem_name(fn)
        if cas_clean:
            hit = self._conn.execute(
                "SELECT 1 FROM hazard_factor WHERE cas_norm = ? UNION SELECT 1 FROM highly_toxic_item WHERE cas = ? LIMIT 1",
                (cas_clean, cas_clean),
            ).fetchone()
            if hit:
                return True
        if n_norm:
            hit = self._conn.execute(
                "SELECT 1 FROM hazard_factor WHERE name_norm = ? OR core_name_norm = ? "
                "UNION SELECT 1 FROM highly_toxic_item WHERE name_norm = ? LIMIT 1",
                (n_norm, core or n_norm, n_norm),
            ).fetchone()
            if hit:
                return True
        return False

    def lookup_health_surveillance(
        self, factor_name: str, *, cas: str | None = None
    ) -> list[SurveillanceRuleItem]:
        """查询 GBZ 188—2025 职业健康检查项目、周期及职业禁忌证（含同类族标准参照路由）。"""
        cas_clean = normalize_cas(cas)
        rows = []
        if cas_clean:
            rows = self._conn.execute(
                "SELECT * FROM surveillance_rule WHERE factor LIKE ? ORDER BY id",
                (f"%{cas_clean}%",),
            ).fetchall()
        if not rows:
            core = extract_core_chem_name(factor_name)
            all_candidates = self._conn.execute("SELECT * FROM surveillance_rule ORDER BY id").fetchall()
            exact_matches = [
                r
                for r in all_candidates
                if normalize_chem_name(r["factor"]) == normalize_chem_name(factor_name)
                or extract_core_chem_name(r["factor"]) == core
            ]
            rows = exact_matches

        # GBZ 188—2025 标准明文参照路由（如二甲苯参照5.20甲苯；盐酸/硫酸/顺酐/苯酐参照5.56酸雾或酸酐；氟化物参照5.18；其他粉尘参照6.4）
        if not rows:
            fn = factor_name.strip()
            fallback_target: str | None = None
            if "二甲苯" in fn and "异氰酸" not in fn:
                fallback_target = "甲苯"
            elif "二氧化氮" in fn or "一氧化氮" in fn or "氮氧化物" in fn:
                fallback_target = "氮氧化物"
            elif "三氧化铬" in fn or "铬酸" in fn or "重铬酸" in fn:
                fallback_target = "铬及其无机化合物"
            elif "二甲基苯胺" in fn or "苯胺" in fn:
                fallback_target = "苯的氨基与硝基化合物"
            elif "氟" in fn and "有机氟" not in fn:
                fallback_target = "氟及其无机化合物"
            elif any(k in fn for k in ("氯化氢", "盐酸", "硫酸", "硝酸", "磷酸", "酸酐", "顺酐", "苯酐", "丙烯酸")):
                fallback_target = "酸雾或酸酐"
            elif "电焊弧光" in fn or "紫外" in fn:
                fallback_target = "紫外辐射"
            elif "矽尘" in fn:
                fallback_target = "矽尘"
            elif "煤尘" in fn:
                fallback_target = "煤尘"
            elif "石棉" in fn:
                fallback_target = "石棉粉尘"
            elif "电焊烟尘" in fn:
                fallback_target = "电焊烟尘"
            elif any(k in fn for k in ("木粉尘", "棉尘", "谷物粉尘", "皮毛粉尘", "烟草尘", "茶尘", "有机粉尘")):
                fallback_target = "有机粉尘"
            elif "尘" in fn or fn in ("炭黑", "白炭黑"):
                fallback_target = "其他致尘肺病的无机粉尘"

            if fallback_target:
                fb_core = extract_core_chem_name(fallback_target)
                all_candidates = self._conn.execute("SELECT * FROM surveillance_rule ORDER BY id").fetchall()
                rows = [
                    r
                    for r in all_candidates
                    if extract_core_chem_name(r["factor"]) == fb_core
                    or normalize_chem_name(r["factor"]) == normalize_chem_name(fallback_target)
                ]

        return [
            SurveillanceRuleItem(
                factor=r["factor"],
                section=r["section"],
                check_type=r["check_type"],
                target_disease_or_contraindication=r["target_disease"],
                cycle=r["cycle"],
                mandatory_items=r["must_items"],
                source_standard=r["source"] or "GBZ 188—2025",
            )
            for r in rows
        ]

    def lookup_industry_risk(self, code_or_name: str) -> list[IndustryRiskMatch]:
        """按国民经济行业代码（如 C2651 / C265）或行业名称匹配职业病危害风险分类（2021版目录）。"""
        q = code_or_name.strip()
        if not q:
            return []
        # 若输入 4 位小类代码（如 C2651），目录通常登记在 3 位中类（C265）或 4 位小类，按精确及上级中类回退
        code_upper = q.upper()
        candidates = [code_upper]
        if len(code_upper) >= 4 and code_upper[0].isalpha():
            candidates.append(code_upper[:4])
            candidates.append(code_upper[:3])
        for cand in dict.fromkeys(candidates):
            rows = self._conn.execute(
                "SELECT * FROM risk_category WHERE UPPER(industry_code) = ?", (cand,)
            ).fetchall()
            if rows:
                return [
                    IndustryRiskMatch(
                        industry_code=r["industry_code"],
                        industry_name=r["industry_name"],
                        risk_level=r["risk_level"],
                        source=r["source"],
                    )
                    for r in rows
                ]

        rows = self._conn.execute(
            "SELECT * FROM risk_category WHERE industry_name = ?", (q,)
        ).fetchall()
        return [
            IndustryRiskMatch(
                industry_code=r["industry_code"],
                industry_name=r["industry_name"],
                risk_level=r["risk_level"],
                source=r["source"],
            )
            for r in rows
        ]

    @staticmethod
    def _extract_standard_year(code: str | None) -> int | None:
        if not code:
            return None
        s = unicodedata.normalize("NFKC", str(code))
        s = s.replace("—", "-").replace("–", "-").replace("－", "-").replace("−", "-")
        m = re.search(r"-\s*((?:19|20)\d{2})\b", s)
        return int(m.group(1)) if m else None

    @staticmethod
    def _compact_standard_code(code: str) -> str:
        s = unicodedata.normalize("NFKC", code).upper()
        s = s.replace("—", "-").replace("–", "-").replace("－", "-").replace("−", "-")
        return re.sub(r"\s+", "", s)

    @staticmethod
    def _standard_key_variants(ckey: str) -> list[str]:
        variants = [ckey]
        m_t = re.match(r"^([A-Z]+)/T(\d.*)$", ckey)
        if m_t:
            variants.append(f"{m_t.group(1)}{m_t.group(2)}")
        else:
            m_plain = re.match(r"^([A-Z]+)(\d.*)$", ckey)
            if m_plain:
                variants.append(f"{m_plain.group(1)}/T{m_plain.group(2)}")
        return list(dict.fromkeys(variants))

    def verify_standard(self, code: str) -> StandardStatusInfo:
        """核验标准号（或中文标准书名）是否现行有效，自动识别已废止旧版本与强/推转换并给出最新现行版本。"""
        raw_clean = re.sub(r"^[《「【\s]+|[》」】\s]+$", "", str(code or "")).strip()
        if raw_clean and not re.search(r"[A-Za-z]", raw_clean):
            by_name = self._conn.execute(
                "SELECT * FROM standard_db WHERE name = ? OR name LIKE ? "
                "ORDER BY CASE WHEN state IN ('现行', '实施中') THEN 0 ELSE 1 END, LENGTH(name), code DESC",
                (raw_clean, f"%{raw_clean}%"),
            ).fetchall()
            if by_name:
                top_n = by_name[0]
                return StandardStatusInfo(
                    code_key=top_n["code_key"] or raw_clean,
                    latest_active_code=top_n["code"],
                    name=top_n["name"],
                    state=top_n["state"] or "现行",
                    replaced_by_or_replaces=top_n["replace_of"],
                )
            cl_by_name = self._conn.execute(
                "SELECT code_key, code, title FROM standard_clause WHERE title = ? OR title LIKE ? ORDER BY year DESC LIMIT 1",
                (raw_clean, f"%{raw_clean}%"),
            ).fetchone()
            if cl_by_name:
                return StandardStatusInfo(
                    code_key=cl_by_name["code_key"] or raw_clean,
                    latest_active_code=cl_by_name["code"],
                    name=cl_by_name["title"],
                    state="现行",
                )

        ckey = normalize_standard_key(code)
        if not ckey:
            return StandardStatusInfo(code_key="", state="未收录")

        query_year = self._extract_standard_year(code)
        query_compact = self._compact_standard_code(code)
        key_variants = self._standard_key_variants(ckey)
        placeholders = ",".join("?" for _ in key_variants)
        rows = self._conn.execute(
            f"SELECT * FROM standard_db WHERE code_key IN ({placeholders})",
            key_variants,
        ).fetchall()

        if not rows:
            # 回退检查 standard_clause 中已登记的最新导则（如 GBZ/T 196—2025）
            cl_row = self._conn.execute(
                f"SELECT code, title, year FROM standard_clause WHERE code_key IN ({placeholders}) "
                "ORDER BY year DESC LIMIT 1",
                key_variants,
            ).fetchone()
            if cl_row:
                latest_code = cl_row["code"]
                latest_year = self._extract_standard_year(latest_code)
                if latest_year is None and cl_row["year"] and str(cl_row["year"]).isdigit():
                    latest_year = int(cl_row["year"])
                if query_year is not None and latest_year is not None and query_year < latest_year:
                    return StandardStatusInfo(
                        code_key=ckey,
                        latest_active_code=latest_code,
                        name=cl_row["title"],
                        state="废止",
                        repealed_codes=[query_compact],
                    )
                return StandardStatusInfo(
                    code_key=ckey,
                    latest_active_code=latest_code,
                    name=cl_row["title"],
                    state="现行",
                )
            return StandardStatusInfo(code_key=ckey, state="未收录")

        active = [r for r in rows if r["state"] in ("现行", "实施中", "待实施")]
        active.sort(
            key=lambda r: (
                self._extract_standard_year(r["code"]) or 0,
                1 if r["code_key"] == ckey else 0,
                r["code"] or "",
            ),
            reverse=True,
        )
        repealed = [r["code"] for r in rows if r["state"] == "废止"]
        repealed_compact = {self._compact_standard_code(c) for c in repealed}

        if active:
            top = active[0]
            latest_code = top["code"]
            latest_year = self._extract_standard_year(latest_code)
            is_older_year = (
                query_year is not None
                and latest_year is not None
                and query_year < latest_year
            )
            if is_older_year or query_compact in repealed_compact:
                rep_out = list(repealed)
                if query_compact not in repealed_compact:
                    rep_out.append(query_compact)
                return StandardStatusInfo(
                    code_key=ckey,
                    latest_active_code=latest_code,
                    name=top["name"],
                    state="废止",
                    replaced_by_or_replaces=top["replace_of"],
                    repealed_codes=rep_out,
                )
            return StandardStatusInfo(
                code_key=ckey,
                latest_active_code=latest_code,
                name=top["name"],
                state=top["state"],
                replaced_by_or_replaces=top["replace_of"],
                repealed_codes=repealed,
            )

        # 若本族标准均已废止，检查是否有合并替代新标（如 GB/T 38144.1-2019 -> GB 38144-2025）
        replacement_row = None
        for r in self._conn.execute(
            "SELECT * FROM standard_db WHERE state IN ('现行', '实施中', '待实施') AND replace_of IS NOT NULL"
        ).fetchall():
            rep_norm = self._compact_standard_code(r["replace_of"])
            if query_compact in rep_norm or any(kv in rep_norm for kv in key_variants):
                replacement_row = r
                break

        top_rep = rows[0]
        return StandardStatusInfo(
            code_key=ckey,
            latest_active_code=replacement_row["code"] if replacement_row else None,
            name=replacement_row["name"] if replacement_row else top_rep["name"],
            state="废止",
            replaced_by_or_replaces=replacement_row["replace_of"] if replacement_row else top_rep["replace_of"],
            repealed_codes=repealed,
        )

    def get_standard_clauses(self, code: str, clause_prefix: str | None = None) -> list[dict]:
        """获取指定标准的官方条文文本（如 GBZ/T 196—2025 各章要求、GB 30871 受限空间条文）。"""
        ckey = normalize_standard_key(code)
        if clause_prefix:
            rows = self._conn.execute(
                "SELECT code, clause, chapter_title, text FROM standard_clause "
                "WHERE code_key = ? AND (clause = ? OR clause LIKE ?) ORDER BY id",
                (ckey, clause_prefix, f"{clause_prefix}.%"),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT code, clause, chapter_title, text FROM standard_clause "
                "WHERE code_key = ? ORDER BY id",
                (ckey,),
            ).fetchall()
        return [dict(r) for r in rows]

    def select_applicable_regulations(
        self,
        *,
        has_toxic_chemicals: bool = True,
        has_highly_toxic: bool = False,
        has_hazchem: bool = False,
        has_dust: bool = False,
        has_high_temp: bool = False,
        has_female_workers: bool = True,
        is_new_or_expansion: bool = True,
        province: str = "江苏",
    ) -> list[RegulationCitation]:
        """按项目实际工程特征与所在地动态筛选适用法规，并严格按『法律 -> 行政法规 -> 部门规章 -> 地方性法规』法阶排序。"""
        rows = self._conn.execute(
            "SELECT name, hierarchy_level, citation_text, corpus_freq FROM law_regulation "
            "ORDER BY corpus_freq DESC, id ASC"
        ).fetchall()
        selected: list[RegulationCitation] = []
        for r in rows:
            nm = r["name"]
            cit = r["citation_text"]
            lvl = r["hierarchy_level"]
            if "高毒物品" in nm and not has_highly_toxic:
                continue
            if "使用有毒物品" in nm and not (has_toxic_chemicals or has_highly_toxic):
                continue
            if "危险化学品" in nm and not has_hazchem:
                continue
            if "尘肺" in nm and not has_dust:
                continue
            if ("防暑降温" in nm or "高温中暑" in nm) and not has_high_temp:
                continue
            if "女职工" in nm and not has_female_workers:
                continue
            if "三同时" in nm and not is_new_or_expansion:
                continue
            if lvl == "地方性法规/文件":
                if not province or province not in (nm + cit):
                    continue
            # 过滤特种行业及纯行政内部督办通知
            if any(excl in nm for excl in ("煤矿", "放射", "医疗机构", "未成年工", "证照分离", "防治规划")):
                continue
            selected.append(
                RegulationCitation(
                    name=nm,
                    hierarchy_level=lvl,
                    citation_text=cit,
                )
            )

        level_rank = {
            "法律": 0,
            "行政法规": 1,
            "部门规章/规范性文件": 2,
            "地方性法规/文件": 3,
        }
        selected.sort(
            key=lambda item: (
                level_rank.get(item.hierarchy_level, 9),
                0 if "职业病防治法" in item.name else (1 if "安全生产法" in item.name else 2),
            )
        )
        return selected

    def select_gbz1_rules(self, themes: tuple[str, ...]) -> list[ChecklistStandardRule]:
        """按主题检索 GBZ 1—2010《工业企业设计卫生标准》设计卫生条款。"""
        if not themes:
            return []
        placeholders = ",".join("?" for _ in themes)
        rows = self._conn.execute(
            f"SELECT clause, theme, rule, source FROM gbz1_rule WHERE theme IN ({placeholders}) ORDER BY id",
            themes,
        ).fetchall()
        return [
            ChecklistStandardRule(
                theme=r["theme"],
                requirement=r["rule"],
                standard_code=r["source"] or "GBZ 1—2010",
                clause=r["clause"],
            )
            for r in rows
        ]

    def select_protection_rules(self) -> list[ChecklistStandardRule]:
        """检索防尘、防毒、通风、防噪及防暑工程防护标准核查条款。"""
        rows = self._conn.execute(
            "SELECT hazard_category, measure, std_code, clause, check_point FROM protection_rule ORDER BY id"
        ).fetchall()
        return [
            ChecklistStandardRule(
                theme=r["hazard_category"],
                requirement=r["measure"],
                standard_code=r["std_code"] or "GBZ 1—2010",
                clause=r["clause"],
                check_point=r["check_point"],
            )
            for r in rows
        ]

    def select_emergency_rules(self) -> list[ChecklistStandardRule]:
        """检索急性职业损伤应急救援、气体报警联锁、冲淋洗眼及受限空间标准核查条款。"""
        rows = self._conn.execute(
            "SELECT scenario, item, require, std_code, clause FROM emergency_rule ORDER BY id"
        ).fetchall()
        return [
            ChecklistStandardRule(
                theme=f"{r['scenario']}-{r['item']}",
                requirement=r["require"],
                standard_code=r["std_code"] or "GBZ 1—2010",
                clause=r["clause"],
            )
            for r in rows
        ]

    def select_management_rules(self, exclude_confined_space: bool = True) -> list[ChecklistStandardRule]:
        """检索职业卫生管理机构、制度、培训、告知、警示标识、档案与经费概算核查条款。"""
        sql = "SELECT category, require, std_code, clause FROM management_rule"
        if exclude_confined_space:
            sql += " WHERE category != '受限空间'"
        sql += " ORDER BY id"
        rows = self._conn.execute(sql).fetchall()
        return [
            ChecklistStandardRule(
                theme=r["category"],
                requirement=r["require"],
                standard_code=r["std_code"] or "GBZ/T 225—2010",
                clause=r["clause"],
            )
            for r in rows
        ]

    def lookup_occupational_disease_name(self, factor_name: str, category: str) -> str:
        """对照《职业病分类和目录》（国卫职健发〔2024〕39号）匹配可能导致的法定职业病名称。"""
        fn = factor_name.strip()
        if "噪声" in fn:
            return "职业性噪声聋、爆震聋"
        if "高温" in fn:
            return "职业性中暑"
        if "工频电场" in fn:
            return "神经衰弱综合征（非目录特异法定职业病）"
        if "紫外" in fn or "弧光" in fn:
            return "职业性急性电光性眼炎、电光性皮炎"
        if "振动" in fn:
            return "职业性手臂振动病"
        if category == "粉尘" or "尘" in fn or "石棉" in fn:
            if "矽" in fn:
                return "矽肺"
            if "煤" in fn:
                return "煤工尘肺"
            if "石棉" in fn:
                return "石棉肺"
            if "石墨" in fn:
                return "石墨尘肺"
            if "滑石" in fn:
                return "滑石尘肺"
            if "水泥" in fn:
                return "水泥尘肺"
            if "电焊" in fn:
                return "电焊工尘肺"
            if "炭黑" in fn or "碳黑" in fn:
                return "碳黑尘肺"
            if "棉" in fn:
                return "棉尘病"
            if "云母" in fn:
                return "云母尘肺"
            if "铝" in fn:
                return "铝尘肺"
            if "铸" in fn:
                return "铸工尘肺"
            if "陶" in fn:
                return "陶工尘肺"
            return "其他尘肺或慢性职业性呼吸系统疾病"

        core = extract_core_chem_name(fn)
        if core in ("二氧化氮", "一氧化氮", "氮氧化物"):
            return "氮氧化合物中毒"
        core_candidates = [core] if core else []
        stripped_locant = re.sub(r"^(?:\d+,)*\d+-", "", core) if core else ""
        if stripped_locant and stripped_locant != core:
            core_candidates.append(stripped_locant)

        def _disease_matches(chem: str, disease_raw: str) -> bool:
            if not chem:
                return False
            dn = normalize_chem_name(disease_raw)
            if dn == f"{chem}中毒" or dn == f"{chem}病" or dn == f"{chem}鼻病":
                return True
            if dn.startswith(f"{chem}及其") or dn.startswith(f"{chem}所致"):
                return True
            if dn.startswith(f"{chem}(") and dn.endswith("中毒"):
                return True
            m_head = re.match(r"^(.+?)(?:中毒|所致)", dn)
            if m_head and chem in m_head.group(1).split("、"):
                return True
            return False

        rows = self._conn.execute("SELECT name FROM occupational_disease ORDER BY id").fetchall()
        hits = [
            r["name"]
            for r in rows
            if any(_disease_matches(cand, r["name"]) for cand in core_candidates)
        ]
        if hits:
            return "、".join(dict.fromkeys(hits[:3]))
        if any(acid in fn for acid in ("酸", "碱", "氢氧化钠", "氢氧化钾", "过氧化氢", "酸酐", "丙烯酸")):
            return "职业性化学性皮肤灼伤、职业性化学性眼灼伤、职业性急性化学物中毒性呼吸系统疾病"
        return "职业性急性/慢性化学物中毒、接触性皮炎（依接触浓度与靶器官判定）"

    def select_applicable_technical_standards(
        self,
        *,
        has_toxic_chemicals: bool = True,
        has_dust: bool = True,
        has_noise: bool = True,
        has_high_temp: bool = True,
        has_hazchem: bool = True,
    ) -> list[str]:
        """生成经现行有效性校验的『1.3.2 技术规范和标准』完整清单（自动锁定最新有效年代号，零废止标准）。"""
        curated_candidates: list[tuple[str, str, bool]] = [
            ("GBZ/T 196—2025", "建设项目职业病危害预评价技术标准", True),
            ("GBZ 1—2010", "工业企业设计卫生标准", True),
            ("GBZ 2.1—2019", "工作场所有害因素职业接触限值 第1部分：化学有害因素（含第1号修改单）", True),
            ("GBZ 2.2—2007", "工作场所有害因素职业接触限值 第2部分：物理因素", True),
            ("GBZ 188—2025", "职业健康监护技术规范", True),
            ("GBZ 158—2003", "工作场所职业病危害警示标识", True),
            ("GBZ/T 224—2010", "职业卫生名词术语", True),
            ("GBZ/T 225—2010", "用人单位职业病防治指南", True),
            ("GB 5083—2023", "生产设备安全卫生设计总则", True),
            ("GB 50187—2012", "工业企业总平面设计规范", True),
            ("GB 50016—2014", "建筑设计防火规范（2018年版）", True),
            ("GB 50019—2015", "工业建筑供暖通风与空气调节设计规范", True),
            ("GB 50033—2013", "建筑采光设计标准", True),
            ("GB/T 50034—2024", "建筑照明设计标准", True),
            ("GB/T 16758—2008", "排风罩的分类及技术条件", True),
            ("WS/T 757—2016", "局部排风设施控制风速检测与评估技术规范", True),
            ("GB 39800.1—2020", "个体防护装备配备规范 第1部分：总则", True),
            ("GB 39800.2—2020", "个体防护装备配备规范 第2部分：石油、化工、天然气", has_hazchem),
            ("GB 18664—2025", "呼吸防护装备的选择、使用和维护", True),
            ("GB 2626—2019", "呼吸防护 自吸过滤式防颗粒物呼吸器", has_dust),
            ("GB 2890—2022", "呼吸防护 自吸过滤式防毒面具", has_toxic_chemicals),
            ("GBZ/T 194—2007", "工作场所防止职业中毒卫生工程防护措施规范", has_toxic_chemicals),
            ("GBZ/T 195—2007", "有机溶剂作业场所个人职业病防护用品使用规范", has_toxic_chemicals),
            ("GBZ/T 203—2007", "高毒物品作业岗位职业病危害告知规范", has_toxic_chemicals),
            ("GBZ/T 205—2007", "密闭空间作业职业危害防护规范", has_toxic_chemicals),
            ("GBZ/T 206—2007", "密闭空间直读式仪器气体检测规范", has_toxic_chemicals),
            ("GBZ/T 223—2009", "工作场所有毒气体检测报警装置设置规范", has_toxic_chemicals),
            ("GB/T 50493—2019", "石油化工可燃气体和有毒气体检测报警设计标准", has_toxic_chemicals or has_hazchem),
            ("GB 38144—2025", "眼面部防护 应急喷淋和洗眼设备", has_toxic_chemicals),
            ("GBZ/T 298—2017", "工作场所化学有害因素职业健康风险评估技术导则", has_toxic_chemicals),
            ("GB/T 50087—2013", "工业企业噪声控制设计规范", has_noise),
            ("GBZ/T 229.4—2012", "工作场所职业病危害作业分级 第4部分：噪声", has_noise),
            ("GB 23466—2025", "护听器的选择指南", has_noise),
            ("GBZ/T 229.3—2025", "工作场所职业病危害作业分级 第3部分：高温", has_high_temp),
            ("GBZ/T 229.1—2025", "工作场所职业病危害作业分级 第1部分：生产性粉尘", has_dust),
            ("GBZ/T 229.2—2025", "工作场所职业病危害作业分级 第2部分：化学物", has_toxic_chemicals),
            ("GB 30871—2022", "危险化学品企业特殊作业安全规范", has_hazchem),
            ("GB 15603—2022", "危险化学品仓库储存通则", has_hazchem),
            ("GB 2894—2008", "安全标志及其使用导则", True),
            ("GB/T 3869—1997", "体力劳动强度分级", True),
        ]
        result: list[str] = []
        for raw_code, fallback_title, cond in curated_candidates:
            if not cond:
                continue
            st = self.verify_standard(raw_code)
            raw_compact = raw_code.replace(" ", "").replace("—", "-")
            rep_compact = {c.replace(" ", "").replace("—", "-") for c in st.repealed_codes}
            if (st.state == "废止" or raw_compact in rep_compact) and st.latest_active_code:
                use_code = st.latest_active_code.replace("-", "—")
                use_title = st.name or fallback_title
            elif st.state == "废止" or raw_compact in rep_compact:
                continue
            else:
                use_code = raw_code
                st_clean = re.sub(r"\s+", " ", (st.name or "").replace("\u3000", "")).strip()
                st_clean = re.sub(r"\s*[（(][^）)]*代替[^）)]*[）)]\s*$", "", st_clean).strip()
                use_title = (
                    st_clean
                    if st_clean and "（已废止）" not in st_clean and "(已废止)" not in st_clean
                    else fallback_title
                )
            result.append(f"《{use_title}》（{use_code}）")
        return result

    @staticmethod
    def _row_to_oel(r: sqlite3.Row, matched_via: str) -> OELRecord:
        return OELRecord(
            factor_name=r["factor_name"],
            factor_type=r["factor_type"],
            cas=r["cas_norm"] or r["cas"],
            oel_type=r["oel_type"],
            value_raw=r["value"],
            value_num=r["value_num"],
            unit=r["unit"],
            conditions=r["conditions"],
            note=r["note"],
            source_standard=r["source_standard"],
            matched_via=matched_via,
        )
