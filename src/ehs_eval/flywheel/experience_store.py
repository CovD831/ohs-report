"""跨行业脱敏经验图谱与写作范式飞轮库构建与检索器 (ExperienceFlywheel)。

实现『随着生成报告与导入外部真稿越来越多，系统效果越来越好，且 0 串味污染』的核心机制：
1. 与只读国家标准库 (`standards_kb.sqlite`) 物理分离，独立存储于 `data/knowledge/experience_flywheel.sqlite`。
2. 知识飞轮表 `process_hazard_pattern`：从真稿危害识别表中提纯『行业门类 × 工序/作业环节 × 密闭方式 → 典型危害因素集合』，
   用于辅助新项目的工程危害完整性交叉复核（防漏识焊接臭氧/氮氧化物、投料粉尘、公辅工频电场/酸碱等）。
3. 文风飞轮表 `section_style_exemplar`：从高质量备案真稿与专家终稿中提取章节分析段落，强制执行实体脱敏
   （将具体企业名、类比企业名、园区路名、报告编号替换为 `{{COMPANY}}`、`{{ANALOG_COMPANY}}`、`{{LOCATION}}`、`{{REPORT_CODE}}`），
   生成时按『报告文种 × 章节主题 × 行业大类』检索高分结构范式，彻底杜绝把 A 厂名字带进 B 厂报告的串味事故。
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from pydantic import BaseModel

from ehs_eval.config import DATA_DIR
from ehs_eval.ingestion.docx_primitives import parse_docx_structure

FLYWHEEL_DB_PATH = DATA_DIR / "knowledge" / "experience_flywheel.sqlite"

# 常见企业专名、证照文号、机构名与全国地域敏感词脱敏规则
_CREDIT_CODE_RE = re.compile(r"(?<![A-Za-z0-9])9[1-3][0-9A-HJ-NPQRTUWXY]{16}(?![A-Za-z0-9])")
_FILING_24_RE = re.compile(r"(?<![A-Za-z0-9])(?:\d{4}-\d{6}-\d{2}-\d{2}-\d{6}|\d{24})(?![A-Za-z0-9])")
_APPROVAL_DOC_RE = re.compile(
    r"(?:[苏浙沪粤鲁皖川渝京津冀豫鄂湘闽赣辽吉黑陕甘宁青新琼桂云贵晋蒙藏][A-Za-z\u4e00-\u9fa5]{1,8}备[〔\[（(]?\d{4}[〕\]）)]?\d+号"
    r"|(?:(?<=号)|(?<=为)|(?<=：)|(?<=（)|(?<=、)|(?<=，)|(?<=。)|^)[\u4e00-\u9fa5A-Za-z]{2,8}备[〔\[（(]\d{4}[〕\]）)]\d+号)"
)
_INSTITUTION_RE = re.compile(
    r"(?:(?<=在)|(?<=由)|(?<=向)|(?<=委托)|(?<=经)|(?<=至)|(?<=于)|(?<=与)|(?<=为)|(?<=的)|(?<=《)|(?<=（)|(?<=、)|(?<=，)|(?<=。)|(?<=：)|^)"
    r"[^\s，。；、：（）()《》“”在由向委托经至于与为的]{2,14}?"
    r"(?:职业病防治院|疾病预防控制中心|疾控中心|卫生监督所|检测(?:技术)?有限公司|卫生院|医院)"
)
_COMPANY_SUFFIX_RE = re.compile(
    r"[^\s，。；、：（）()《》“”在由向委托经至于与为的位设地处对按]{2,24}?"
    r"(?:股份有限公司|有限责任公司|有限公司|分公司)"
)
# 全国通用地址/园区/道路脱敏（利用非贪婪与动词前瞻边界，绝不吞掉『位于』『地处』『设在』『邻近』等前导动词）
_ADDR_LEAD_VERBS = r"(?:(?<=位于)|(?<=地处)|(?<=设在)|(?<=设于)|(?<=坐落于)|(?<=坐落在)|(?<=厂址在)|(?<=地址在)|(?<=地址为)|(?<=邻近)|(?<=毗邻)|(?<=靠近)|(?<=在)|(?<=至)|(?<=到)|(?<=沿)|(?<=、)|(?<=，)|(?<=。)|(?<=：)|(?<=（)|(?<=《)|^)"
_PROV_PREFIX = (
    r"(?:(?:河北|山西|辽宁|吉林|黑龙江|江苏|浙江|安徽|福建|江西|山东|河南|湖北|湖南|广东|海南|四川|贵州|云南|陕西|甘肃|青海|台湾)省?"
    r"|(?:内蒙古|广西|西藏|宁夏|新疆)(?:壮族|回族|维吾尔)?(?:自治区)?"
    r"|(?:北京|天津|上海|重庆)市?)"
)
_ROAD_ADDR_RE = re.compile(
    _ADDR_LEAD_VERBS
    + r"(?:" + _PROV_PREFIX + r")?"
    + r"(?:[^\s，。；、：（）()《》“”位于地处设在坐落邻近毗靠沿距至由向从与及为的]{2,12}?"
    + r"(?:经济技术开发区|高新技术产业开发区|高新区|化学工业区|化工园区|新材料产业园|工业园区|产业园区|工业园|产业园|开发区|街道|镇|区|县|市))"
    + r"(?:[^\s，。；、：（）()《》“”位于地处设在坐落邻近毗靠]{0,18}?(?:大道|公路|大街|路|街|巷|弄|号|幢|栋)(?:\d+号?)?)?"
)
_STANDALONE_ROAD_RE = re.compile(
    r"(?:(?<=位于)|(?<=地处)|(?<=在)|(?<=沿)|(?<=至)|(?<=、)|(?<=，)|(?<=。)|(?<=：)|^)"
    r"[^\s，。；、：（）()《》“”位于地处设在坐落沿距至由向从与及为的]{2,8}?"
    r"(?:大道|路|街)(?:\d+号)?(?=[以东西南北侧旁，。；、）\s]|$)"
)
_REPORT_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9/])(?!(?:GBZ|GB|AQ|WS|HJ|HG|SH|SY|ISO|IEC)\b)[A-Z]{1,4}\d{4}-\d{2,4}(?![A-Za-z0-9])"
)


def desensitize_prose(text: str, known_entities: list[str] | None = None) -> str:
    """对真稿段落执行严格去专名脱敏，保留全部工程术语、标准号与物理量结构。"""
    s = text
    for ent in sorted(set(known_entities or []), key=len, reverse=True):
        if ent and len(ent) >= 2:
            s = s.replace(ent, "{{COMPANY}}")
    s = _CREDIT_CODE_RE.sub("{{CREDIT_CODE}}", s)
    s = _FILING_24_RE.sub("{{FILING_CODE}}", s)
    s = _APPROVAL_DOC_RE.sub("{{APPROVAL_CODE}}", s)
    s = _INSTITUTION_RE.sub("{{INSTITUTION}}", s)
    s = _COMPANY_SUFFIX_RE.sub("{{COMPANY}}", s)
    s = _ROAD_ADDR_RE.sub("{{LOCATION}}", s)
    s = _STANDALONE_ROAD_RE.sub("{{LOCATION}}", s)
    s = _REPORT_CODE_RE.sub("{{REPORT_CODE}}", s)
    return s


def classify_canonical_topic(heading: str) -> str | None:
    """将不同报告结构族（11章平铺 vs 6章+附录 vs 13章现状）的标题统一映射到规范工程主题键。"""
    h = heading.strip()
    mapping = [
        ("选址", "site_selection"),
        ("总体布局", "general_layout"),
        ("生产工艺", "process_analysis"),
        ("设备布局", "equipment_layout"),
        ("建筑卫生学", "building_hygiene"),
        ("通风", "ventilation_climate"),
        ("采光", "lighting"),
        ("辅助用室", "auxiliary_rooms"),
        ("危害因素识别", "hazard_identification"),
        ("防护设施", "protection_facilities"),
        ("个人使用的职业病防护用品", "ppe_evaluation"),
        ("个体防护", "ppe_evaluation"),
        ("应急救援", "emergency_rescue"),
        ("职业健康监护", "health_surveillance"),
        ("职业卫生管理", "ohs_management"),
        ("专项投资", "ehs_investment"),
        ("关键控制", "critical_control_points"),
        ("补充措施", "supplementary_recommendations"),
        ("结论", "final_conclusion"),
    ]
    for kw, topic in mapping:
        if kw in h:
            return topic
    return None


def infer_industry_family(doc_name: str, head_text: str) -> str:
    blob = f"{doc_name} {head_text}"
    if any(k in blob for k in ("树脂", "涂料", "胶", "化学", "示例材料B", "有机硅", "缓冲剂", "氟")):
        return "chemical_materials"
    if any(k in blob for k in ("电池", "示例新能源E", "光电")):
        return "new_energy_electronics"
    return "mechanical_manufacturing"


class ProcessHazardPattern(BaseModel):
    industry_family: str
    unit_or_workshop_generic: str
    process_or_post: str
    enclosure_note: str | None = None
    identified_hazards: list[str]
    source_corpus_count: int = 1


class StyleExemplar(BaseModel):
    report_kind: str
    industry_family: str
    canonical_topic: str
    desensitized_text: str
    char_length: int


class ExperienceFlywheelRepository:
    """脱敏行业经验与文风范例库读写仓储。"""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or FLYWHEEL_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._init_schema()

    def __enter__(self) -> ExperienceFlywheelRepository:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS process_hazard_pattern (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                industry_family TEXT NOT NULL,
                unit_generic TEXT NOT NULL,
                process_or_post TEXT NOT NULL,
                enclosure_note TEXT,
                hazards_csv TEXT NOT NULL,
                corpus_doc_tag TEXT NOT NULL,
                UNIQUE(industry_family, process_or_post, hazards_csv)
            );
            CREATE TABLE IF NOT EXISTS section_style_exemplar (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_kind TEXT NOT NULL,
                industry_family TEXT NOT NULL,
                canonical_topic TEXT NOT NULL,
                desensitized_text TEXT NOT NULL,
                char_length INTEGER NOT NULL,
                corpus_doc_tag TEXT NOT NULL,
                UNIQUE(report_kind, canonical_topic, desensitized_text)
            );
            CREATE INDEX IF NOT EXISTS idx_pat_ind ON process_hazard_pattern(industry_family);
            CREATE INDEX IF NOT EXISTS idx_sty_lookup ON section_style_exemplar(report_kind, canonical_topic, industry_family);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def ingest_corpus_docx(self, docx_path: Path, report_kind: str) -> tuple[int, int]:
        """从单份历史真稿中提纯脱敏工艺危害模式与高分章节写法范例。"""
        paras, tables, sections = parse_docx_structure(docx_path)
        if not paras:
            return 0, 0

        head_blob = " ".join(paras[:40])
        ind_fam = infer_industry_family(docx_path.name, head_blob)
        doc_tag = docx_path.stem[:24]

        # 收集本文档特定企业简称以便彻底脱敏
        short_brands = []
        for brand in ("示例化工A", "示例材料A", "示例化工A", "示例胶粘剂D", "示例企业H", "示例制造C", "示例新能源E", "示例企业I", "示例企业F", "示例企业G", "示例材料B", "示例材料B", "示例企业J", "示例企业K", "示例企业L"):
            if brand in head_blob or brand in docx_path.name:
                short_brands.append(brand)

        pat_added = 0
        for tb in tables:
            hdr_join = " | ".join(tb.headers)
            if any(k in hdr_join for k in ("职业病危害因素", "识别的职业病危害因素")) and any(
                p in hdr_join for p in ("岗位", "工种", "工序")
            ):
                for row in tb.data_rows:
                    if len(row) < 3:
                        continue
                    unit_g = desensitize_prose(row[0], short_brands)[:40]
                    proc_p = desensitize_prose(" / ".join(c for c in row[1:-1] if c and len(c) < 25)[:60], short_brands)
                    haz_raw = row[-1]
                    # 某些表格最后一列是接触时间，倒数第二列才是危害因素，按特征定位危害列
                    for c in reversed(row):
                        if any(hk in c for hk in ("粉尘", "噪声", "高温", "苯", "酸", "醇", "酯", "酮", "工频", "电焊", "氟", "氯", "氨")):
                            haz_raw = c
                            break
                    haz_list = sorted(
                        {
                            x.strip()
                            for x in re.split(r"[、，,;；/\s]+", haz_raw)
                            if x.strip() and 1 < len(x.strip()) <= 22 and not x.strip().isdigit()
                        }
                    )
                    if not proc_p or not haz_list:
                        continue
                    cur = self._conn.execute(
                        "INSERT OR IGNORE INTO process_hazard_pattern "
                        "(industry_family, unit_generic, process_or_post, enclosure_note, hazards_csv, corpus_doc_tag) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (ind_fam, unit_g or "生产单元", proc_p, None, "、".join(haz_list), doc_tag),
                    )
                    pat_added += cur.rowcount

        sty_added = 0
        for sec in sections:
            topic = classify_canonical_topic(sec.heading)
            if not topic:
                continue
            for p in sec.paragraphs:
                # 筛选信息密度适中（60~260字）、具有实质工程分析特征且不含表题的优质段落
                if not (60 <= len(p) <= 260):
                    continue
                if p.startswith("表") or "详见表" in p[:12]:
                    continue
                desens = desensitize_prose(p, short_brands)
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO section_style_exemplar "
                    "(report_kind, industry_family, canonical_topic, desensitized_text, char_length, corpus_doc_tag) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (report_kind, ind_fam, topic, desens, len(desens), doc_tag),
                )
                sty_added += cur.rowcount

        self._conn.commit()
        return pat_added, sty_added

    def recall_hazard_patterns(self, industry_family: str, keyword: str = "", limit: int = 15) -> list[ProcessHazardPattern]:
        q = (
            "SELECT industry_family, unit_generic, process_or_post, enclosure_note, hazards_csv "
            "FROM process_hazard_pattern WHERE industry_family = ?"
        )
        params: list = [industry_family]
        if keyword:
            q += " AND (process_or_post LIKE ? OR unit_generic LIKE ?)"
            params.extend([f"%{keyword}%", f"%{keyword}%"])
        q += f" LIMIT {int(limit)}"
        rows = self._conn.execute(q, params).fetchall()
        return [
            ProcessHazardPattern(
                industry_family=r["industry_family"],
                unit_or_workshop_generic=r["unit_generic"],
                process_or_post=r["process_or_post"],
                enclosure_note=r["enclosure_note"],
                identified_hazards=[x for x in r["hazards_csv"].split("、") if x],
            )
            for r in rows
        ]

    def recall_style_exemplars(
        self, report_kind: str, canonical_topic: str, industry_family: str | None = None, limit: int = 3
    ) -> list[StyleExemplar]:
        if industry_family:
            rows = self._conn.execute(
                "SELECT * FROM section_style_exemplar "
                "WHERE report_kind = ? AND canonical_topic = ? AND industry_family = ? "
                "ORDER BY id LIMIT ?",
                (report_kind, canonical_topic, industry_family, limit),
            ).fetchall()
            if len(rows) >= limit:
                return [self._to_exemplar(r) for r in rows]

        rows = self._conn.execute(
            "SELECT * FROM section_style_exemplar WHERE report_kind = ? AND canonical_topic = ? ORDER BY id LIMIT ?",
            (report_kind, canonical_topic, limit),
        ).fetchall()
        return [self._to_exemplar(r) for r in rows]

    def stats(self) -> dict[str, int]:
        p_cnt = self._conn.execute("SELECT COUNT(*) FROM process_hazard_pattern").fetchone()[0]
        s_cnt = self._conn.execute("SELECT COUNT(*) FROM section_style_exemplar").fetchone()[0]
        return {"process_hazard_patterns": p_cnt, "section_style_exemplars": s_cnt}

    def resanitize_existing_rows(self) -> dict[str, int]:
        """对已入库的所有范例与工艺模式行执行最新脱敏规则重洗（合并脱敏后产生的重复项）。"""
        updated_sty = 0
        deleted_sty = 0
        sty_rows = self._conn.execute(
            "SELECT id, report_kind, canonical_topic, desensitized_text FROM section_style_exemplar ORDER BY id"
        ).fetchall()
        for r in sty_rows:
            orig = r["desensitized_text"]
            cleaned = desensitize_prose(orig)
            if cleaned != orig:
                try:
                    self._conn.execute(
                        "UPDATE section_style_exemplar SET desensitized_text = ?, char_length = ? WHERE id = ?",
                        (cleaned, len(cleaned), r["id"]),
                    )
                    updated_sty += 1
                except sqlite3.IntegrityError:
                    self._conn.execute("DELETE FROM section_style_exemplar WHERE id = ?", (r["id"],))
                    deleted_sty += 1

        updated_pat = 0
        deleted_pat = 0
        pat_rows = self._conn.execute(
            "SELECT id, unit_generic, process_or_post FROM process_hazard_pattern ORDER BY id"
        ).fetchall()
        for r in pat_rows:
            u_new = desensitize_prose(r["unit_generic"])
            p_new = desensitize_prose(r["process_or_post"])
            if u_new != r["unit_generic"] or p_new != r["process_or_post"]:
                try:
                    self._conn.execute(
                        "UPDATE process_hazard_pattern SET unit_generic = ?, process_or_post = ? WHERE id = ?",
                        (u_new, p_new, r["id"]),
                    )
                    updated_pat += 1
                except sqlite3.IntegrityError:
                    self._conn.execute("DELETE FROM process_hazard_pattern WHERE id = ?", (r["id"],))
                    deleted_pat += 1

        self._conn.commit()
        return {
            "updated_exemplars": updated_sty,
            "deduped_exemplars": deleted_sty,
            "updated_patterns": updated_pat,
            "deduped_patterns": deleted_pat,
        }

    @staticmethod
    def _to_exemplar(r: sqlite3.Row) -> StyleExemplar:
        return StyleExemplar(
            report_kind=r["report_kind"],
            industry_family=r["industry_family"],
            canonical_topic=r["canonical_topic"],
            desensitized_text=r["desensitized_text"],
            char_length=r["char_length"],
        )
