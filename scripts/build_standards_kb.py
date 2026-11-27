#!/usr/bin/env python3
"""提纯并构建只读权威标准与化学品知识库 (data/knowledge/standards_kb.sqlite)。

设计纪律：
1. 物理隔离「权威标准事实」与「单项目业务数据」，彻底剔除旧库中混入的企业私有产线表
   （如 equipment_material 中的示例化工A表17、work_unit_rule 中的示例电厂表）及未核实的 "待补充" 脏行。
2. 剔除旧库 material_dictionary 中 fuzzy=1 的错误化学结构近似匹配
   （如曾将「丙烯酸异辛酯」误映射为「丙烯酸」、「乙二醇单酚基醚」误映射为「乙二醇」）。
3. 剔除旧库 law_item 中混入的「项目文件（非法规）」条目，融合 law_levels.csv。
4. 合并《高毒物品目录（2003年版）》(highly_toxic_catalog.csv) 与 GBZ/T 196—2025 官方章节条款，
   建立规范化检索键与高性能索引，输出带 SHA-256 指纹的 kb_manifest.json。
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from ehs_eval.knowledge.normalizer import (  # noqa: E402
    extract_core_chem_name as strip_parens_chem_name,
    normalize_cas as norm_cas,
    normalize_chem_name as norm_chem_name,
    normalize_standard_key as norm_std_code_key,
)

LEGACY_DB = ROOT / "legacy" / "data" / "ohs.db"
LEGACY_HIGHLY_TOXIC_CSV = ROOT / "legacy" / "knowledge" / "highly_toxic_catalog.csv"
LEGACY_LAW_LEVELS_CSV = ROOT / "legacy" / "knowledge" / "law_levels.csv"
LEGACY_CLAUSES_DIR = ROOT / "legacy" / "data" / "standard_clauses"

OUT_DIR = ROOT / "data" / "knowledge"
OUT_DB = OUT_DIR / "standards_kb.sqlite"
OUT_MANIFEST = OUT_DIR / "kb_manifest.json"


def copy_clean_table(
    src: sqlite3.Connection,
    dst: sqlite3.Connection,
    table: str,
    where_clause: str = "",
) -> int:
    schema_row = src.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if not schema_row or not schema_row[0]:
        raise RuntimeError(f"Missing source table in legacy DB: {table}")
    dst.execute(schema_row[0])
    query = f'SELECT * FROM "{table}"'
    if where_clause:
        query += f" WHERE {where_clause}"
    rows = src.execute(query).fetchall()
    if rows:
        placeholders = ",".join(["?"] * len(rows[0]))
        dst.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})', rows)
    return len(rows)


def build_kb() -> dict:
    if not LEGACY_DB.exists():
        raise FileNotFoundError(f"Legacy DB not found: {LEGACY_DB}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if OUT_DB.exists():
        OUT_DB.chmod(0o644)
        OUT_DB.unlink()

    src = sqlite3.connect(f"file:{LEGACY_DB}?mode=ro", uri=True)
    dst = sqlite3.connect(str(OUT_DB))
    dst.execute("PRAGMA journal_mode = DELETE")
    dst.execute("PRAGMA synchronous = NORMAL")

    table_counts: dict[str, int] = {}

    # 1. 直接提纯迁移的权威标准表
    direct_tables = [
        ("oel_limit", ""),
        ("bio_limit", ""),
        ("exposure_level", ""),
        ("hazard_factor", ""),
        ("hazchem_item", ""),
        ("ghs_class", ""),
        ("iarc_class", ""),
        ("health_effect", ""),
        ("occupational_disease", ""),
        ("surveillance_rule", ""),
        ("gbz1_rule", ""),
        ("illumination_std", ""),
        ("industry_class", ""),
        ("risk_category", ""),
        ("standard_db", ""),
        ("standard_ref", ""),
        ("ppe_item", ""),
        ("protection_rule", ""),
        ("emergency_rule", ""),
        ("management_rule", ""),
        ("method_catalog", ""),
        ("aux_unit_hazard", ""),
        ("accumulation_hl", ""),
    ]
    for tbl, cond in direct_tables:
        table_counts[tbl] = copy_clean_table(src, dst, tbl, cond)

    # 2. 构建严格的化学物质/危害因素精确同义词表（拒绝 fuzzy=1 分子结构误配）
    dst.execute(
        """
        CREATE TABLE chemical_synonym (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alias_raw TEXT NOT NULL,
            alias_norm TEXT NOT NULL,
            canonical_oel_name TEXT NOT NULL,
            cas TEXT,
            match_kind TEXT NOT NULL,
            source TEXT NOT NULL
        )
        """
    )
    syn_seen: set[tuple[str, str]] = set()
    syn_rows: list[tuple[str, str, str, str, str, str]] = []

    def add_syn(alias_raw: str, canonical: str, cas: str, kind: str, source: str) -> None:
        a_norm = norm_chem_name(alias_raw)
        if not a_norm or not canonical.strip():
            return
        key = (a_norm, canonical.strip())
        if key in syn_seen:
            return
        syn_seen.add(key)
        syn_rows.append((alias_raw.strip(), a_norm, canonical.strip(), norm_cas(cas), kind, source))

    # 2.0 经人工核验的高频规范同义词（优先写入，保障权威规范名命中）
    curated_synonyms: list[tuple[str, str, str]] = [
        ("其他粉尘", "其他粉尘a", ""),
        ("tdi", "甲苯-2,4-二异氰酸酯（TDI）", "584-84-9"),
        ("甲苯-2,4-二异氰酸酯", "甲苯-2,4-二异氰酸酯（TDI）", "584-84-9"),
        ("氟及其化合物", "氟及其化合物（不含氟化氢）（按F计）", ""),
        ("氟及其化合物（不含氟化氢）", "氟及其化合物（不含氟化氢）（按F计）", ""),
        ("二氧化氮", "氮氧化物（一氧化氮和二氧化氮）", "10102-44-0"),
        ("一氧化氮", "氮氧化物（一氧化氮和二氧化氮）", "10102-43-9"),
        ("烧碱", "氢氧化钠", "1310-73-2"),
        ("火碱", "氢氧化钠", "1310-73-2"),
        ("滑石粉", "滑石粉尘", "14807-96-6"),
    ]
    for alias_raw, canonical_name, cas_val in curated_synonyms:
        add_syn(alias_raw, canonical_name, cas_val, "curated_canonical", "build_standards_kb:curated")

    # 2a. 来自 hazard_factor_alias 中 exact 与 core_eq（排除 core_contain 防止子串泛化）
    for oel_name, cat_name, mtype, source in src.execute(
        "SELECT oel_name, catalog_name, match_type, COALESCE(source,'') "
        "FROM hazard_factor_alias WHERE match_type IN ('exact', 'core_eq')"
    ).fetchall():
        add_syn(cat_name, oel_name, "", mtype, f"hazard_factor_alias:{source}")

    # 2b. 来自 material_dictionary 中 fuzzy=0 的精确同义词（排除丙烯酸异辛酯->丙烯酸等脏行）
    # 以及极少数明确为同一有效成分的水溶液表述（以 '%...溶液' 形式核验）
    for mat, oel_factor, cas, fuzzy, verified, source in src.execute(
        "SELECT material, oel_factor, COALESCE(cas,''), fuzzy, verified, COALESCE(source,'') "
        "FROM material_dictionary"
    ).fetchall():
        if fuzzy == 0:
            add_syn(mat, oel_factor, cas, "exact_dict", f"material_dictionary:{source}")
        elif mat.endswith("水溶液") and mat[:-3] == oel_factor:
            add_syn(mat, oel_factor, cas, "aqueous_solution", f"material_dictionary:{source}")

    dst.executemany(
        "INSERT INTO chemical_synonym (alias_raw, alias_norm, canonical_oel_name, cas, match_kind, source) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        syn_rows,
    )
    table_counts["chemical_synonym"] = len(syn_rows)

    # 3. 导入《高毒物品目录（2003年版）》（卫法监发〔2003〕142号）精确表
    dst.execute(
        """
        CREATE TABLE highly_toxic_item (
            seq INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            name_norm TEXT NOT NULL,
            alias TEXT,
            english_name TEXT,
            cas TEXT,
            mac_mg_m3 TEXT,
            pc_twa_mg_m3 TEXT,
            pc_stel_mg_m3 TEXT,
            doc_code TEXT,
            source TEXT
        )
        """
    )
    ht_rows = []
    if LEGACY_HIGHLY_TOXIC_CSV.exists():
        with LEGACY_HIGHLY_TOXIC_CSV.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                nm = (row.get("毒物名称") or "").strip()
                if not nm:
                    continue
                al = (row.get("别名") or "").strip()
                cas = norm_cas(row.get("CAS"))
                ht_rows.append(
                    (
                        int(row["序号"]),
                        nm,
                        norm_chem_name(nm),
                        al,
                        (row.get("英文名称") or "").strip(),
                        cas,
                        (row.get("MAC") or "").strip(),
                        (row.get("PC-TWA") or "").strip(),
                        (row.get("PC-STEL") or "").strip(),
                        (row.get("发布文号") or "").strip(),
                        (row.get("来源") or "").strip(),
                    )
                )
    dst.executemany(
        "INSERT INTO highly_toxic_item VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ht_rows,
    )
    table_counts["highly_toxic_item"] = len(ht_rows)

    # 3b. 清洗并补全 GBZ 188—2025 职业健康监护规则表（消除 PDF 跨行截断、页尾节号残留、未展开的『同5.X.1.1』及补齐第6章粉尘/第9章物理因素）
    raw_surv_rows = dst.execute(
        "SELECT id, factor, section, check_type, target_disease, cycle, must_items FROM surveillance_rule ORDER BY id"
    ).fetchall()

    # 预索引同节『在岗期间』目标职业病，用于展开离岗时『同5.x.2.1』
    sec_onjob_disease: dict[str, str] = {}
    for _, _, sec_no, ctype, td, _, _ in raw_surv_rows:
        if sec_no and ctype == "在岗期间" and td:
            m_dis = re.search(r"职业病[：:]\s*([^；;。\n]+)", td)
            if m_dis:
                sec_onjob_disease[sec_no] = m_dis.group(1).strip()

    for sid, s_factor, sec_no, ctype, td, cyc, mi in raw_surv_rows:
        # (a) 清理检查周期尾部粘连的下节编号（如 '1 年。 5.' -> '1年'）
        clean_cyc = cyc
        if clean_cyc:
            clean_cyc = re.sub(r"\s+\d+(?:\.\d+)*\.?\s*$", "", clean_cyc).strip()
            clean_cyc = re.sub(r"(\d+)\s+年", r"\1年", clean_cyc)
            if len(clean_cyc) <= 8:
                clean_cyc = clean_cyc.rstrip("。.")

        # (b) 修复必检项目 PDF 换行截断残片
        clean_mi = mi.strip() if mi else None
        if clean_mi:
            clean_mi = re.sub(r"胸部X\s*射线摄$", "胸部X射线摄片", clean_mi)
            clean_mi = re.sub(r"肝脾B$", "肝脾B超", clean_mi)
            clean_mi = re.sub(r"肝肾B$", "肝肾B超", clean_mi)
            clean_mi = re.sub(r"骨盆正位X射线摄片、一$", "骨盆正位X射线摄片、一侧桡尺骨或一侧胫腓骨正侧位X射线摄片", clean_mi)
            clean_mi = re.sub(r"一侧桡、尺骨或一侧胫、腓骨$", "一侧桡尺骨或一侧胫腓骨正侧位X射线摄片", clean_mi)
            clean_mi = re.sub(r"血总钙和$", "血总钙和血游离钙", clean_mi)
            if clean_mi.endswith(("、", "，")):
                if ctype == "上岗前" and "含血嗜酸粒细胞计数" in clean_mi and "胸部" not in clean_mi:
                    clean_mi = clean_mi + "胸部X射线摄片、肺功能"
                else:
                    clean_mi = clean_mi.rstrip("、，,；; ")
            clean_mi = clean_mi.rstrip("。；; ")

        # (c) 清理目标疾病/职业禁忌证中粘连的『5.X.3.2 检查内容...』及未展开的『同5.X.1.1』
        clean_td = td.strip() if td else None
        if clean_td:
            clean_td = re.sub(r"\s*\d+\.\d+\.\d+\s*检查内容.*$", "", clean_td).strip()
            clean_td = re.sub(r"\s+\d+(?:\.\d+)*\.?\s*$", "", clean_td).strip()
            if re.match(r"^同\s*\d+\.\d+", clean_td):
                clean_td = sec_onjob_disease.get(
                    sec_no,
                    "目标靶器官器质性疾病及神经系统疾病（按 GBZ 188—2025 上岗前禁忌证条款执行）",
                )
            clean_td = re.sub(
                r"[；;]?\s*b\)\s*职业禁忌证[：:]\s*同\s*\d+(?:\.\d+)*[a-z)）\s]*[。.]?",
                "；职业禁忌证：目标靶器官慢性器质性疾病（按 GBZ 188—2025 上岗前禁忌证条款执行）",
                clean_td,
            )
            clean_td = re.sub(r"^a\)\s*职业病[：:]\s*", "目标职业病：", clean_td)
            clean_td = clean_td.rstrip("。 ")

        dst.execute(
            "UPDATE surveillance_rule SET target_disease=?, cycle=?, must_items=? WHERE id=?",
            (clean_td, clean_cyc, clean_mi, sid),
        )

    # 补充重点化学物精确职业禁忌证及 GBZ 188—2025 第6章（粉尘）、第9章（物理因素）权威监护条目
    key_prejob_contraindications = {
        "5.1": "中度以上贫血、卟啉病、多发性周围神经病",
        "5.4": "中枢神经系统器质性疾病、各类精神病、明显慢性肝病",
        "5.18": "地方性氟病、骨关节器质性疾病、慢性肾脏疾病",
        "5.19": "血常规检出异常（白细胞<4.0×10⁹/L或血小板<80×10⁹/L）、造血系统疾病",
        "5.20": "中枢神经系统器质性疾病",
        "5.25": "中枢神经系统器质性疾病、视网膜及视神经病",
        "5.31": "慢性阻塞性肺病、支气管哮喘、慢性间质性肺病",
        "5.56": "慢性阻塞性肺病、支气管哮喘、慢性间质性肺病、重度牙酸蚀症",
    }
    for sec_k, contra_txt in key_prejob_contraindications.items():
        dst.execute(
            "UPDATE surveillance_rule SET target_disease=? WHERE section=? AND check_type='上岗前' AND (target_disease IS NULL OR target_disease='')",
            (f"职业禁忌证：{contra_txt}", sec_k),
        )
        dst.execute(
            "UPDATE surveillance_rule SET target_disease=REPLACE(target_disease, '目标靶器官慢性器质性疾病（按 GBZ 188—2025 上岗前禁忌证条款执行）', ?) WHERE section=? AND check_type='在岗期间'",
            (contra_txt, sec_k),
        )

    supplemental_gbz188_rows = [
        # 第6章 生产性粉尘
        ("矽尘", "6.1", "上岗前", "职业禁忌证：活动性肺结核病、慢性阻塞性肺病、慢性间质性肺病、伴肺功能损害的疾病", None, "血常规、尿常规、肝功能、心电图、后前位X射线高千伏胸片或数字化摄影胸片（DR胸片）、肺功能", "GBZ 188—2025", 1),
        ("矽尘", "6.1", "在岗期间", "目标职业病：矽肺（按GBZ 70）；职业禁忌证：活动性肺结核病、慢性阻塞性肺病、慢性间质性肺病、伴肺功能损害的疾病", "接触矽尘浓度符合国家卫生标准：2年；超标或矽肺患者：1年", "后前位X射线高千伏胸片或数字化摄影胸片（DR胸片）、肺功能、心电图", "GBZ 188—2025", 1),
        ("煤尘", "6.2", "上岗前", "职业禁忌证：活动性肺结核病、慢性阻塞性肺病、慢性间质性肺病、伴肺功能损害的疾病", None, "血常规、尿常规、肝功能、心电图、后前位X射线高千伏胸片或DR胸片、肺功能", "GBZ 188—2025", 1),
        ("煤尘", "6.2", "在岗期间", "目标职业病：煤工尘肺（按GBZ 70）；职业禁忌证：活动性肺结核病、慢性呼吸系统疾病伴肺功能损害", "2年~3年", "后前位X射线高千伏胸片或DR胸片、肺功能、心电图", "GBZ 188—2025", 1),
        ("石棉粉尘", "6.3", "上岗前", "职业禁忌证：活动性肺结核病、慢性阻塞性肺病、慢性间质性肺病、伴肺功能损害的疾病", None, "血常规、尿常规、肝功能、心电图、后前位X射线高千伏胸片或DR胸片、肺功能", "GBZ 188—2025", 1),
        ("石棉粉尘", "6.3", "在岗期间", "目标职业病：石棉肺、石棉所致肺癌或间皮瘤；职业禁忌证：活动性肺结核病、慢性呼吸系统疾病", "1年~2年", "后前位X射线高千伏胸片或DR胸片、肺功能、心电图", "GBZ 188—2025", 1),
        ("其他致尘肺病的无机粉尘", "6.4", "上岗前", "职业禁忌证：活动性肺结核病、慢性阻塞性肺病、慢性间质性肺病、伴肺功能损害的疾病", None, "血常规、尿常规、肝功能、心电图、后前位X射线高千伏胸片或DR胸片、肺功能", "GBZ 188—2025", 1),
        ("其他致尘肺病的无机粉尘", "6.4", "在岗期间", "目标职业病：水泥尘肺、碳黑尘肺、滑石尘肺、电焊工尘肺或其他尘肺（按GBZ 70）；职业禁忌证：活动性肺结核病、伴肺功能损害疾病", "2年~3年（生产性粉尘作业分级Ⅰ级及以上为2年，0级为3年）", "后前位X射线高千伏胸片或DR胸片、肺功能、心电图", "GBZ 188—2025", 1),
        ("电焊烟尘", "6.4", "上岗前", "职业禁忌证：活动性肺结核病、慢性阻塞性肺病、慢性间质性肺病、伴肺功能损害的疾病", None, "血常规、尿常规、肝功能、心电图、后前位X射线高千伏胸片或DR胸片、肺功能", "GBZ 188—2025", 1),
        ("电焊烟尘", "6.4", "在岗期间", "目标职业病：电焊工尘肺（按GBZ 70）；职业禁忌证：活动性肺结核病、慢性阻塞性肺病、伴肺功能损害的疾病", "2年~3年", "后前位X射线高千伏胸片或DR胸片、肺功能、心电图", "GBZ 188—2025", 1),
        ("有机粉尘", "6.6", "上岗前", "职业禁忌证：活动性肺结核病、慢性阻塞性肺病、慢性间质性肺病、支气管哮喘", None, "血常规（含嗜酸粒细胞计数）、尿常规、肝功能、心电图、后前位X射线胸片、肺功能", "GBZ 188—2025", 1),
        ("有机粉尘", "6.6", "在岗期间", "目标职业病：职业性哮喘、过敏性肺炎；职业禁忌证：慢性阻塞性肺病、支气管哮喘、伴肺功能损害疾病", "2年", "血常规、后前位X射线胸片、肺功能", "GBZ 188—2025", 1),
        # 第5章 常见化工单体补充（苯乙烯）
        ("苯乙烯（CAS 号：100-42-5）", "5.21", "上岗前", "职业禁忌证：中枢神经系统器质性疾病、慢性肝病、慢性阻塞性肺病", None, "血常规、尿常规、肝功能、心电图、胸部X射线摄片", "GBZ 188—2025", 1),
        ("苯乙烯（CAS 号：100-42-5）", "5.21", "在岗期间", "目标职业病：职业性急性/慢性苯乙烯中毒、接触性皮炎；职业禁忌证：中枢神经系统器质性疾病、慢性肝病", "1年~2年", "血常规、尿常规、肝功能、心电图（选检尿曼德拉酸/苯乙醛酸）", "GBZ 188—2025", 1),
        # 第9章 物理因素
        ("噪声", "9.1", "上岗前", "职业禁忌证：各种原因引起永久性感音神经性听力损失（500Hz、1000Hz和2000Hz中任一频率纯音气导听阈＞25dB）、高频段双耳平均听阈≥40dB、任一耳传导性耳聋平均听阈≥40dB", None, "血常规、尿常规、肝功能、心电图、纯音气导听阈测试", "GBZ 188—2025", 1),
        ("噪声", "9.1", "在岗期间", "目标职业病：职业性噪声聋（按GBZ 49）；职业禁忌证：除噪声外其他原因引起的永久性感音神经性听力损失、中度以上传导性耳聋、噪声敏感者或器质性心血管疾病（按 GBZ 188—2025 核定）", "LEX,8h≥85 dB(A)：1年；80 dB(A)≤LEX,8h＜85 dB(A)：2年", "纯音气导听阈测试、心电图、血压测定", "GBZ 188—2025", 1),
        ("手传振动", "9.2", "上岗前", "职业禁忌证：多发性周围神经病、雷诺病", None, "血常规、尿常规、肝功能、心电图、冷水复温试验、神经肌电图（必要时）", "GBZ 188—2025", 1),
        ("手传振动", "9.2", "在岗期间", "目标职业病：职业性手臂振动病（按GBZ 7）；职业禁忌证：多发性周围神经病、雷诺病", "1年~2年", "血常规、心电图、冷水复温试验、指端振动觉及痛觉检查", "GBZ 188—2025", 1),
        ("高温", "9.3", "上岗前", "职业禁忌证：未控制的高血压、慢性肾炎、未控制的甲状腺功能亢进症、未控制的糖尿病、全身瘢痕面积≥20%以上、癫痫", None, "血常规、尿常规、肝功能、肾功能、空腹血糖、心电图、血清ALT", "GBZ 188—2025", 1),
        ("高温", "9.3", "在岗期间", "目标职业病：职业性中暑（按GBZ 41）；职业禁忌证：未控制的高血压、慢性肾炎、未控制的甲亢或糖尿病、癫痫", "1年（每年高温季节到来之前进行）", "血常规、尿常规、空腹血糖、心电图、血压测定", "GBZ 188—2025", 1),
        ("紫外辐射", "9.5", "上岗前", "职业禁忌证：活动性角膜疾病、白内障、慢性结膜炎、光敏性皮肤病", None, "血常规、尿常规、肝功能、心电图、眼科常规检查（视力、晶状体裂隙灯检查）、皮肤科检查", "GBZ 188—2025", 1),
        ("紫外辐射", "9.5", "在岗期间", "目标职业病：职业性急性电光性眼炎、职业性电光性皮炎、职业性白内障；职业禁忌证：活动性角膜疾病", "2年", "眼科专项检查（视力、结膜、角膜、晶状体裂隙灯）、皮肤科检查", "GBZ 188—2025", 1),
        ("工频电场", "9.7", "上岗前", "职业禁忌证：中枢神经系统器质性疾病、心脏起搏器植入术后或严重心律失常", None, "血常规、尿常规、肝功能、心电图", "GBZ 188—2025", 1),
        ("工频电场", "9.7", "在岗期间", "目标疾病：神经衰弱综合征及植物神经功能紊乱；职业禁忌证：严重心律失常、中枢神经器质性疾病", "2年", "血常规、心电图、内科神经系统常规检查", "GBZ 188—2025", 1),
    ]
    existing_surv_factors = {
        r[0] for r in dst.execute("SELECT DISTINCT factor FROM surveillance_rule").fetchall()
    }
    for s_row in supplemental_gbz188_rows:
        if s_row[0] not in existing_surv_factors:
            dst.execute(
                "INSERT INTO surveillance_rule (factor, section, check_type, target_disease, cycle, must_items, source, verified) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                s_row,
            )
    table_counts["surveillance_rule"] = dst.execute("SELECT COUNT(*) FROM surveillance_rule").fetchone()[0]

    # 4. 构建干净、现行有效且无重复异名的法律法规分层表（彻底升级已废止文号、修正错别字与非正式批注）
    dst.execute(
        """
        CREATE TABLE law_regulation (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            hierarchy_level TEXT NOT NULL,
            citation_text TEXT NOT NULL,
            corpus_freq INTEGER DEFAULT 0,
            source TEXT
        )
        """
    )
    valid_levels = {"法律", "行政法规", "部门规章/规范性文件", "地方性法规/文件"}
    law_map: dict[str, tuple[str, str, int, str]] = {}

    # 异名归一与失效旧文号强制修订字典
    canonical_law_overrides: dict[str, tuple[str, str, str] | None] = {
        "职业病分类和目录": (
            "职业病分类和目录",
            "部门规章/规范性文件",
            "《职业病分类和目录》（国卫职健发〔2024〕39号）",
        ),
        "中华人民共和国突发事件应对法": (
            "中华人民共和国突发事件应对法",
            "法律",
            "《中华人民共和国突发事件应对法》（中华人民共和国主席令第二十五号，2024年修订）",
        ),
        "中华人民共和国职业病防治法": (
            "中华人民共和国职业病防治法",
            "法律",
            "《中华人民共和国职业病防治法》（2018年12月29日第四次修正）",
        ),
        "中华人民共和国劳动法": (
            "中华人民共和国劳动法",
            "法律",
            "《中华人民共和国劳动法》（2018年12月29日第二次修正）",
        ),
        "危险化学品安全管理条例": (
            "危险化学品安全管理条例",
            "行政法规",
            "《危险化学品安全管理条例》（国务院令第591号公布，国务院令第645号修订）",
        ),
        "危险化学品安全管理条例（2013年修订）": None,
        "危险化学品目录": (
            "危险化学品目录（2015版）",
            "部门规章/规范性文件",
            "《危险化学品目录（2015版）》（应急管理部等十部门公告2022年第8号调整）",
        ),
        "危险化学品目录（2022版调整）": None,
        "危险化学品目录（2015年版）": None,
        "工伤保险条例": (
            "工伤保险条例",
            "行政法规",
            "《工伤保险条例》（国务院令第586号修订）",
        ),
        "工伤保险条例（2010年修改）": None,
        "建设项目职业病防护设施“三同时”监督管理办法": (
            "建设项目职业病防护设施“三同时”监督管理办法",
            "部门规章/规范性文件",
            "《建设项目职业病防护设施“三同时”监督管理办法》（国家安全生产监督管理总局令第90号）",
        ),
        '建设项目职业病防护设施"三同时"监督管理办法': None,
        "职业病危害项目申报办法": (
            "职业病危害项目申报办法",
            "部门规章/规范性文件",
            "《职业病危害项目申报办法》（国家安全生产监督管理总局令第48号）",
        ),
        "职业病危害建设项目申报办法": None,
        "关于启用新版“职业病危害项目的申报系统”的通知”": None,
        "用人单位职业病危害告知与警示标识管理规范的通知": (
            "用人单位职业病危害告知与警示标识管理规范",
            "部门规章/规范性文件",
            "《用人单位职业病危害告知与警示标识管理规范》（安监总厅安健〔2014〕111号）",
        ),
        "用人单位职业病危害告知与警示标识管理规范": (
            "用人单位职业病危害告知与警示标识管理规范",
            "部门规章/规范性文件",
            "《用人单位职业病危害告知与警示标识管理规范》（安监总厅安健〔2014〕111号）",
        ),
        "生产安全事故应急顶案管理办法(修改)": (
            "生产安全事故应急预案管理办法",
            "部门规章/规范性文件",
            "《生产安全事故应急预案管理办法》（应急管理部令第2号修正）",
        ),
        "突发公共卫生事件应急处理条例": (
            "突发公共卫生事件应急条例",
            "行政法规",
            "《突发公共卫生事件应急条例》（国务院令第588号修订）",
        ),
        "突发公共卫生事件应急条例": (
            "突发公共卫生事件应急条例",
            "行政法规",
            "《突发公共卫生事件应急条例》（国务院令第588号修订）",
        ),
        "女职工劳动保护特别规定": (
            "女职工劳动保护特别规定",
            "行政法规",
            "《女职工劳动保护特别规定》（国务院令第619号）",
        ),
        "劳动防护用品配备标准(试行)": None,  # 已被 GB 39800 系列国家标准替代废止
        "江苏省劳动防护用品配备标准": None,  # 2007年旧地方配备标准，已被 GB 39800 替代
        "关于贯彻落实<建设项目职业病防护设施“三同时”监督管理办法>的通知": (
            "江苏省关于贯彻落实《建设项目职业病防护设施“三同时”监督管理办法》的通知",
            "地方性法规/文件",
            "《关于贯彻落实〈建设项目职业病防护设施“三同时”监督管理办法〉的通知》（苏安监〔2017〕102号）",
        ),
        "关于贯彻落实〈建设项目职业病防护设施“三同时”监督管理办法〉的通知": None,
        "关于印发建设项目职业病防护设施“三同时”评审验收要点的通知": None,
        "江苏省安监局关于印发<建设项目职业病防护设施“三同时”评审验收要点>的通知": (
            "江苏省建设项目职业病防护设施“三同时”评审验收要点",
            "地方性法规/文件",
            "《关于印发〈建设项目职业病防护设施“三同时”评审验收要点〉的通知》（苏安监〔2017〕105号）",
        ),
        "江苏省工业企业职业健康管理制度及操作规程编制要点和范例": (
            "江苏省工业企业职业健康管理制度及操作规程编制要点和范例",
            "地方性法规/文件",
            "《江苏省工业企业职业健康管理制度及操作规程编制要点和范例》（苏安监〔2018〕152号）",
        ),
        "建设项目职业病危害风险分类管理目录": (
            "建设项目职业病危害风险分类管理目录",
            "部门规章/规范性文件",
            "《建设项目职业病危害风险分类管理目录》（国卫办职健发〔2021〕5号）",
        ),
    }

    def normalize_law_citation(raw_cit: str) -> str:
        s = raw_cit.strip().rstrip("”\"")
        s = re.sub(r"卫健委已于\d{4}年更新.*$", "", s).strip()
        s = s.replace("(", "（").replace(")", "）")
        s = s.replace("<", "〈").replace(">", "〉")
        return s

    def upsert_law(raw_nm: str, raw_lvl: str, raw_cit: str, cnt: int, src_tag: str) -> None:
        nm_clean = raw_nm.strip()
        if not nm_clean or raw_lvl not in valid_levels:
            return
        if nm_clean in canonical_law_overrides:
            ov = canonical_law_overrides[nm_clean]
            if ov is None:
                return
            nm_clean, raw_lvl, raw_cit = ov
        else:
            raw_cit = normalize_law_citation(raw_cit or f"《{nm_clean}》")
            if any(k in nm_clean or k in raw_cit for k in ("江苏省", "苏安监", "苏卫", "常卫")):
                raw_lvl = "地方性法规/文件"
        prev = law_map.get(nm_clean)
        if prev is None or cnt > prev[2]:
            law_map[nm_clean] = (raw_lvl, raw_cit, cnt, src_tag)

    for name, level, docs_cnt, raw_line, source in src.execute(
        "SELECT name, level, COALESCE(docs_count, 0), COALESCE(raw_line, ''), COALESCE(source, '') "
        "FROM law_item"
    ).fetchall():
        if name:
            upsert_law(name, level, raw_line, int(docs_cnt), source)

    if LEGACY_LAW_LEVELS_CSV.exists():
        with LEGACY_LAW_LEVELS_CSV.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                nm = (row.get("name") or "").strip()
                lvl = (row.get("level") or "").strip()
                if nm:
                    upsert_law(nm, lvl, row.get("raw_line") or f"《{nm}》", int(row.get("docs_count") or 0), "law_levels.csv")

    law_rows = [
        (nm, meta[0], meta[1], meta[2], meta[3])
        for nm, meta in sorted(law_map.items(), key=lambda x: (-x[1][2], x[0]))
    ]
    dst.executemany(
        "INSERT INTO law_regulation (name, hierarchy_level, citation_text, corpus_freq, source) "
        "VALUES (?, ?, ?, ?, ?)",
        law_rows,
    )
    table_counts["law_regulation"] = len(law_rows)

    # 5. 合并标准条文库（standard_clause + GBZ/T 196—2025 等 JSON 种子文件去重合并）
    dst.execute(
        """
        CREATE TABLE standard_clause (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL,
            code_key TEXT NOT NULL,
            year TEXT,
            title TEXT,
            clause TEXT NOT NULL,
            chapter_title TEXT,
            text TEXT NOT NULL,
            url TEXT,
            evidence TEXT,
            source TEXT,
            UNIQUE(code_key, year, clause)
        )
        """
    )
    clause_seen: set[tuple[str, str, str]] = set()
    clause_rows = []

    for code, ckey, yr, title, cl, txt, url, ev, source in src.execute(
        "SELECT code, code_key, COALESCE(year,''), title, clause, text, url, evidence, source "
        "FROM standard_clause"
    ).fetchall():
        if not code or not cl or not txt:
            continue
        k = (ckey or norm_std_code_key(code), str(yr or ""), str(cl).strip())
        if k in clause_seen:
            continue
        clause_seen.add(k)
        clause_rows.append((code, k[0], k[1], title, k[2], None, txt, url, ev, source))

    if LEGACY_CLAUSES_DIR.exists():
        for jf in sorted(LEGACY_CLAUSES_DIR.glob("*.json")):
            payload = json.loads(jf.read_text(encoding="utf-8"))
            items = payload.get("clauses", payload if isinstance(payload, list) else [])
            for item in items:
                if not isinstance(item, dict):
                    continue
                code = (item.get("code") or "").strip()
                cl = (item.get("clause") or "").strip()
                txt = (item.get("text") or "").strip()
                if not code or not cl or not txt:
                    continue
                m_yr = re.search(r"(19|20)\d{2}", code)
                yr = m_yr.group(0) if m_yr else str(item.get("year") or "")
                ckey = norm_std_code_key(code)
                k = (ckey, yr, cl)
                if k in clause_seen:
                    continue
                clause_seen.add(k)
                clause_rows.append(
                    (
                        code,
                        ckey,
                        yr,
                        item.get("title"),
                        cl,
                        item.get("chapter_title"),
                        txt,
                        item.get("url"),
                        item.get("evidence_level") or item.get("evidence"),
                        f"json:{jf.name}",
                    )
                )

    dst.executemany(
        "INSERT INTO standard_clause "
        "(code, code_key, year, title, clause, chapter_title, text, url, evidence, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        clause_rows,
    )
    table_counts["standard_clause"] = len(clause_rows)

    # 6. 为核心检索表补充规范化辅助列与索引，彻底消灭运行时全表模糊扫描
    dst.execute("ALTER TABLE oel_limit ADD COLUMN name_norm TEXT")
    dst.execute("ALTER TABLE oel_limit ADD COLUMN core_name_norm TEXT")
    dst.execute("ALTER TABLE oel_limit ADD COLUMN cas_norm TEXT")
    for row_id, fname, cas in dst.execute("SELECT id, factor_name, cas FROM oel_limit").fetchall():
        dst.execute(
            "UPDATE oel_limit SET name_norm=?, core_name_norm=?, cas_norm=? WHERE id=?",
            (norm_chem_name(fname), strip_parens_chem_name(fname), norm_cas(cas), row_id),
        )

    dst.execute("ALTER TABLE hazard_factor ADD COLUMN name_norm TEXT")
    dst.execute("ALTER TABLE hazard_factor ADD COLUMN core_name_norm TEXT")
    dst.execute("ALTER TABLE hazard_factor ADD COLUMN cas_norm TEXT")
    for row_id, hname, cas in dst.execute("SELECT id, name, cas FROM hazard_factor").fetchall():
        dst.execute(
            "UPDATE hazard_factor SET name_norm=?, core_name_norm=?, cas_norm=? WHERE id=?",
            (norm_chem_name(hname), strip_parens_chem_name(hname), norm_cas(cas), row_id),
        )

    dst.execute("ALTER TABLE standard_db ADD COLUMN code_key TEXT")
    for row_id, code in dst.execute("SELECT id, code FROM standard_db").fetchall():
        dst.execute(
            "UPDATE standard_db SET code_key=? WHERE id=?",
            (norm_std_code_key(code), row_id),
        )

    indexes = [
        "CREATE INDEX idx_oel_name_norm ON oel_limit(name_norm)",
        "CREATE INDEX idx_oel_core_name ON oel_limit(core_name_norm)",
        "CREATE INDEX idx_oel_cas ON oel_limit(cas_norm)",
        "CREATE INDEX idx_hf_name_norm ON hazard_factor(name_norm)",
        "CREATE INDEX idx_hf_core_name ON hazard_factor(core_name_norm)",
        "CREATE INDEX idx_hf_cas ON hazard_factor(cas_norm)",
        "CREATE INDEX idx_syn_alias ON chemical_synonym(alias_norm)",
        "CREATE INDEX idx_ht_cas ON highly_toxic_item(cas)",
        "CREATE INDEX idx_ht_name ON highly_toxic_item(name_norm)",
        "CREATE INDEX idx_ghs_cas ON ghs_class(cas)",
        "CREATE INDEX idx_ghs_name ON ghs_class(name)",
        "CREATE INDEX idx_hazchem_cas ON hazchem_item(cas)",
        "CREATE INDEX idx_hazchem_name ON hazchem_item(name)",
        "CREATE INDEX idx_iarc_cas ON iarc_class(cas)",
        "CREATE INDEX idx_surv_factor ON surveillance_rule(factor)",
        "CREATE INDEX idx_std_code_key ON standard_db(code_key)",
        "CREATE INDEX idx_clause_code_key ON standard_clause(code_key)",
        "CREATE INDEX idx_risk_ind_code ON risk_category(industry_code)",
        "CREATE INDEX idx_ind_code ON industry_class(code)",
    ]
    for idx_sql in indexes:
        dst.execute(idx_sql)

    dst.execute("PRAGMA user_version = 200")
    dst.commit()
    dst.execute("VACUUM")
    dst.close()
    src.close()

    # 将生成的标准库设为只读权限（444），从操作系统层面防止业务代码误写污染
    OUT_DB.chmod(0o444)

    sha256 = hashlib.sha256(OUT_DB.read_bytes()).hexdigest()
    manifest = {
        "schema_version": 200,
        "built_at": datetime.now(timezone.utc).isoformat(),
        "database_file": str(OUT_DB.relative_to(ROOT)),
        "size_bytes": OUT_DB.stat().st_size,
        "sha256": sha256,
        "excluded_legacy_polluted_tables": [
            "project (业务运行时大JSON混装表)",
            "equipment_material (混入示例化工A单项目表17私有数据)",
            "work_unit_rule (混入示例电厂单项目私有数据)",
            "hazard_toxicity (含未复核 '待补充' 爬取残片)",
            "material_dictionary.fuzzy=1 (含丙烯酸异辛酯->丙烯酸等错误分子映射)",
            "law_item.level='项目文件（非法规）' (混入可研项目书标题)",
        ],
        "table_counts": dict(sorted(table_counts.items())),
        "total_rows": sum(table_counts.values()),
    }
    OUT_MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    m = build_kb()
    print(f"Built {m['database_file']} ({m['size_bytes'] // 1024} KB, sha256={m['sha256'][:16]}...)")
    print(f"Total clean authoritative rows: {m['total_rows']} across {len(m['table_counts'])} tables.")
