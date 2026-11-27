"""M3 隐蔽产害源推导雷达与源项组分穿透引擎 (P0 — 7大隐蔽产害雷达 + 括号/配方/CAS组分穿透)。

核心职责：
1. 修复原辅材料名称中括号组分被误剥离的断层：同时提取括号外主名、括号内组分及英文缩写、
   `composition_pct` 组分百分比、`cas_numbers` CAS 编号映射与 `canonical_chemical_names`。
2. 保留明确识别出的有毒/生殖毒性/致敏有机溶剂或工艺特征释放物（例如 `N-甲基吡咯烷酮`，
   即便中国 GBZ 2.1—2019 暂无境内 OEL，也绝不静默丢弃，标注参照 ACGIH TLV / GBZ/T 298 评估）。
3. 提供 7 大工程推导规则雷达 `infer_hidden_hazard_radar(graph, kb) -> list[InferredHazardRadarItem]`：
   - 混合物及括号组分穿透
   - 高分子热加工裂解及单体
   - 化学反应中间体与副产物
   - 公辅环保与三废设施
   - 机修电焊与受限空间
   - QC品保实验室试剂
   - 2024新目录人机工效学
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ehs_eval.domain import CanonicalProjectGraph, MaterialItem
from ehs_eval.knowledge import StandardsRepository, normalize_cas, normalize_chem_name

RADAR_GROUP_MIXTURE = "混合物及括号组分穿透"
RADAR_GROUP_POLYMER = "高分子热加工裂解及单体"
RADAR_GROUP_BYPRODUCT = "化学反应中间体与副产物"
RADAR_GROUP_UTILITY = "公辅环保与三废设施"
RADAR_GROUP_MAINT_WELD = "机修电焊与受限空间"
RADAR_GROUP_QC_LAB = "QC品保实验室试剂"
RADAR_GROUP_ERGONOMICS = "2024新目录人机工效学"

_PHYSICAL_KEYWORDS = ("噪声", "高温", "工频电场", "电焊弧光", "紫外辐射", "手传振动")


@dataclass
class InferredHazardRadarItem:
    """单条隐蔽产害源智能防漏雷达条目（供后端源项融合及 Gate 2 雷达卡片展示）。"""

    name: str  # 规范危害因素名
    category: str  # 粉尘 / 化学有害因素 / 物理因素 / 人机工效学因素
    radar_group: str  # 7大雷达分组之一
    trigger_evidence: str  # 触发依据描述
    auto_include: bool = True  # 是否自动进入 identify_and_profile_hazards


# 常见工业化学缩写、异构体及别名 -> 规范中文危害因素名（键均为小写归一化形式）
CHEM_ABBREV_AND_ALIAS_MAP: dict[str, str] = {
    # 有机溶剂与异氰酸酯英文缩写
    "nmp": "N-甲基吡咯烷酮",
    "n-甲基吡咯烷酮": "N-甲基吡咯烷酮",
    "1-甲基-2-吡咯烷酮": "N-甲基吡咯烷酮",
    "n-甲基-2-吡咯烷酮": "N-甲基吡咯烷酮",
    "甲基吡咯烷酮": "N-甲基吡咯烷酮",
    "mdi": "二苯基甲烷二异氰酸酯",
    "4,4'-mdi": "二苯基甲烷二异氰酸酯",
    "2,4'-mdi": "二苯基甲烷二异氰酸酯",
    "4,4-mdi": "二苯基甲烷二异氰酸酯",
    "2,4-mdi": "二苯基甲烷二异氰酸酯",
    "4,4'-二苯基甲烷二异氰酸酯": "二苯基甲烷二异氰酸酯",
    "2,4'-二苯基甲烷二异氰酸酯": "二苯基甲烷二异氰酸酯",
    "4,4-二苯基甲烷二异氰酸酯": "二苯基甲烷二异氰酸酯",
    "2,4-二苯基甲烷二异氰酸酯": "二苯基甲烷二异氰酸酯",
    "二苯基甲烷二异氰酸酯": "二苯基甲烷二异氰酸酯",
    "tdi": "甲苯-2,4-二异氰酸酯",
    "2,4-tdi": "甲苯-2,4-二异氰酸酯",
    "2,6-tdi": "甲苯-2,4-二异氰酸酯",
    "甲苯二异氰酸酯": "甲苯-2,4-二异氰酸酯",
    "甲苯-2,4-二异氰酸酯": "甲苯-2,4-二异氰酸酯",
    "hdi": "六亚甲基二异氰酸酯",
    "1,6-己二异氰酸酯": "六亚甲基二异氰酸酯",
    "六亚甲基二异氰酸酯": "六亚甲基二异氰酸酯",
    "dmf": "N,N-二甲基甲酰胺",
    "二甲基甲酰胺": "N,N-二甲基甲酰胺",
    "n,n-二甲基甲酰胺": "N,N-二甲基甲酰胺",
    "dmac": "N,N-二甲基乙酰胺",
    "二甲基乙酰胺": "N,N-二甲基乙酰胺",
    "n,n-二甲基乙酰胺": "N,N-二甲基乙酰胺",
    "thf": "四氢呋喃",
    "四氢呋喃": "四氢呋喃",
    "ea": "乙酸乙酯",
    "乙酸乙酯": "乙酸乙酯",
    "ba": "乙酸丁酯",
    "乙酸丁酯": "乙酸丁酯",
    "乙酸正丁酯": "乙酸丁酯",
    "mek": "甲乙酮",
    "2-丁酮": "甲乙酮",
    "丁酮": "甲乙酮",
    "甲乙酮": "甲乙酮",
    "ipa": "异丙醇",
    "异丙醇": "异丙醇",
    "mma": "甲基丙烯酸甲酯",
    "异丁烯酸甲酯": "甲基丙烯酸甲酯",
    "异丁烯甲酯": "甲基丙烯酸甲酯",
    "甲基丙烯酸甲酯": "甲基丙烯酸甲酯",
    "vcm": "氯乙烯",
    "氯乙烯": "氯乙烯",
    "hf": "氟化氢",
    "氢氟酸": "氟化氢",
    "无水氟化氢": "氟化氢",
    "氟化氢": "氟化氢",
    "hcl": "氯化氢及盐酸",
    "盐酸": "氯化氢及盐酸",
    "氯化氢": "氯化氢及盐酸",
    "h2s": "硫化氢",
    "硫化氢": "硫化氢",
    "nh3": "氨",
    "液氨": "氨",
    "氨水": "氨",
    "co": "一氧化碳",
    "一氧化碳": "一氧化碳",
    "nox": "氮氧化物",
    "no2": "氮氧化物",
    "二氧化氮": "氮氧化物",
    "一氧化氮": "氮氧化物",
    "o3": "臭氧",
    "臭氧": "臭氧",
    "h2so4": "硫酸及三氧化硫",
    "硫酸": "硫酸及三氧化硫",
    "naoh": "氢氧化钠",
    "烧碱": "氢氧化钠",
    "片碱": "氢氧化钠",
    "液碱": "氢氧化钠",
    "koh": "氢氧化钾",
    "顺酐": "马来酸酐",
    "顺丁烯二酸酐": "马来酸酐",
    "苯酐": "邻苯二甲酸酐",
    "偏苯三酸酐": "偏苯三酸酐",
    "1,2,4-苯三酸酐": "偏苯三酸酐",
    "tma": "偏苯三酸酐",
    "四氢邻苯二甲酸酐": "四氢邻苯二甲酸酐",
    "四氢苯酐": "四氢邻苯二甲酸酐",
    "六氢邻苯二甲酸酐": "六氢邻苯二甲酸酐",
    "六氢苯酐": "六氢邻苯二甲酸酐",
    "丁二烯": "1,3-丁二烯",
    "1,3-丁二烯": "1,3-丁二烯",
    "苯酚": "苯酚",
    "对苯二酚": "氢醌",
    "氢醌": "氢醌",
    "氢醌(对苯二酚)": "氢醌",
    "对苯二酚(氢醌)": "氢醌",
    "1,4-苯二酚": "氢醌",
    "异辛酸钴": "钴及其化合物（按Co计）",
    "2-乙基己酸钴": "钴及其化合物（按Co计）",
    "环烷酸钴": "钴及其化合物（按Co计）",
    "辛酸钴": "钴及其化合物（按Co计）",
    "萘酸钴": "钴及其化合物（按Co计）",
    "钴及其化合物": "钴及其化合物（按Co计）",
    "钴及其化合物(按co计)": "钴及其化合物（按Co计）",
    "三氧化铬": "三氧化铬",
    "铬酸": "三氧化铬",
    "铬酸雾": "三氧化铬",
    "六价铬": "六价铬化合物",
    "金属镍": "镍及其无机化合物（按Ni计）",
    "镍": "镍及其无机化合物（按Ni计）",
    "金属镍与难溶性镍化合物": "镍及其无机化合物（按Ni计）",
    "难溶性镍化合物": "镍及其无机化合物（按Ni计）",
    "镍及其无机化合物": "镍及其无机化合物（按Ni计）",
    "镍及其无机化合物(按ni计)": "镍及其无机化合物（按Ni计）",
    "苯胺": "苯胺",
    "n,n-二甲基苯胺": "N,N-二甲基苯胺",
    "二甲基苯胺": "N,N-二甲基苯胺",
    "硝基苯": "硝基苯",
    "硝酸": "硝酸",
    "hno3": "硝酸",
    "三氯氧磷": "三氯氧磷",
    "磷酰氯": "三氯氧磷",
    "pocl3": "三氯氧磷",
    "五氯化磷": "五氯化磷",
    "pcl5": "五氯化磷",
    "五氟化磷": "五氟化磷",
    "pf5": "五氟化磷",
    "氟化锂": "氟化锂",
    "lif": "氟化锂",
    "氯化亚砜": "氯化亚砜",
    "二氯亚砜": "氯化亚砜",
    "socl2": "氯化亚砜",
    "氯硅烷": "氯硅烷",
    "三氯氢硅": "氯硅烷",
    "四氯化硅": "氯硅烷",
    "二氯二甲基硅烷": "氯硅烷",
    "二氧化碳": "二氧化碳",
    "co2": "二氧化碳",
    "三氧化二锑": "锑及其化合物（按Sb计）",
    "锑及其化合物": "锑及其化合物（按Sb计）",
    "碳酸钙": "碳酸钙粉尘",
    "碳酸钙颗粒": "碳酸钙粉尘",
    "碳酸钙粉尘": "碳酸钙粉尘",
    "重质碳酸钙": "碳酸钙粉尘",
    "轻质碳酸钙": "碳酸钙粉尘",
    "滑石粉": "滑石粉尘",
    "炭黑": "炭黑粉尘",
    "碳黑": "炭黑粉尘",
    "导电炭黑": "炭黑粉尘",
    "乙炔黑": "炭黑粉尘",
    "superp": "炭黑粉尘",
    "石墨": "石墨粉尘",
    "人造石墨": "石墨粉尘",
    "天然石墨": "石墨粉尘",
    "石墨负极": "石墨粉尘",
    "dmc": "碳酸二甲酯",
    "emc": "碳酸甲乙酯",
    "dec": "碳酸二乙酯",
    "ec": "碳酸乙烯酯",
    "lipf6": "六氟磷酸锂",
    "二甲苯": "二甲苯（全部异构体）",
    "溶剂石脑油": "溶剂汽油",
    "沉淀二氧化硅": "二氧化硅(非晶态)/白炭黑",
    "沉淀sio2": "二氧化硅(非晶态)/白炭黑",
    "沉淀sio2(白炭黑)": "二氧化硅(非晶态)/白炭黑",
    "白炭黑": "二氧化硅(非晶态)/白炭黑",
    "白炭黑粉尘": "二氧化硅(非晶态)/白炭黑",
    "气相二氧化硅": "二氧化硅(非晶态)/白炭黑",
    "无定形二氧化硅": "二氧化硅(非晶态)/白炭黑",
    "聚醚多元醇": "聚醚多元醇",
    "聚丙二醇": "聚醚多元醇",
}

# 常见工业高关注化学品 CAS 编号 -> 规范危害因素名
COMMON_CAS_TO_HAZARD: dict[str, str] = {
    "872-50-4": "N-甲基吡咯烷酮",
    "101-68-8": "二苯基甲烷二异氰酸酯",
    "5873-54-1": "二苯基甲烷二异氰酸酯",
    "26447-40-5": "二苯基甲烷二异氰酸酯",
    "100-42-5": "苯乙烯",
    "107-13-1": "丙烯腈",
    "106-99-0": "1,3-丁二烯",
    "80-62-6": "甲基丙烯酸甲酯",
    "584-84-9": "甲苯-2,4-二异氰酸酯",
    "91-08-7": "甲苯-2,4-二异氰酸酯",
    "26471-62-5": "甲苯-2,4-二异氰酸酯",
    "822-06-0": "六亚甲基二异氰酸酯",
    "68-12-2": "N,N-二甲基甲酰胺",
    "127-19-5": "N,N-二甲基乙酰胺",
    "109-99-9": "四氢呋喃",
    "141-78-6": "乙酸乙酯",
    "123-86-4": "乙酸丁酯",
    "78-93-3": "甲乙酮",
    "67-63-0": "异丙醇",
    "75-01-4": "氯乙烯",
    "7664-39-3": "氟化氢",
    "7647-01-0": "氯化氢及盐酸",
    "50-00-0": "甲醛",
    "108-95-2": "苯酚",
    "71-43-2": "苯",
    "108-88-3": "甲苯",
    "1330-20-7": "二甲苯（全部异构体）",
    "67-56-1": "甲醇",
    "67-64-1": "丙酮",
    "75-09-2": "二氯甲烷",
    "7783-06-4": "硫化氢",
    "7664-41-7": "氨",
    "630-08-0": "一氧化碳",
    "7664-93-9": "硫酸及三氧化硫",
    "79-10-7": "丙烯酸",
    "108-31-6": "马来酸酐",
    "85-44-9": "邻苯二甲酸酐",
    "1317-65-3": "碳酸钙粉尘",
    "471-34-1": "碳酸钙粉尘",
    "9002-88-4": "聚乙烯粉尘",
    "9003-07-0": "聚丙烯粉尘",
    "18540-29-9": "六价铬化合物",
    "1333-82-0": "三氧化铬",
    "7440-02-0": "镍及其无机化合物（按Ni计）",
    "7440-48-4": "钴及其化合物（按Co计）",
    "136-52-7": "钴及其化合物（按Co计）",
    "61789-51-3": "钴及其化合物（按Co计）",
    "123-31-9": "氢醌",
    "552-30-7": "偏苯三酸酐",
    "62-53-3": "苯胺",
    "121-69-7": "N,N-二甲基苯胺",
    "98-95-3": "硝基苯",
    "7697-37-2": "硝酸",
    "10025-87-3": "三氯氧磷",
    "10026-13-8": "五氯化磷",
    "7647-19-0": "五氟化磷",
    "7789-24-4": "氟化锂",
    "7719-09-7": "氯化亚砜",
    "10025-78-2": "氯硅烷",
    "124-38-9": "二氧化碳",
    "10102-44-0": "氮氧化物",
    "112926-00-8": "二氧化硅(非晶态)/白炭黑",
    "7631-86-9": "二氧化硅(非晶态)/白炭黑",
    "25322-69-4": "聚醚多元醇",
    "616-38-6": "碳酸二甲酯",
    "623-53-0": "碳酸甲乙酯",
    "105-58-8": "碳酸二乙酯",
    "96-49-1": "碳酸乙烯酯",
    "21324-40-3": "六氟磷酸锂",
    "7782-42-5": "石墨粉尘",
}

# 标准库中 OEL 表名与行业通用规范名存在别名差异时的只读回退映射（仅用于补齐 OEL 数值）
KB_OEL_LOOKUP_ALIAS: dict[str, str] = {
    "苯酚": "酚",
    "六亚甲基二异氰酸酯": "1,6-己二异氰酸酯",
    "碳酸钙粉尘": "大理石粉尘",
    "三氧化铬": "三氧化铬、铬酸盐、重铬酸盐",
    "六价铬": "三氧化铬、铬酸盐、重铬酸盐",
    "六价铬化合物": "三氧化铬、铬酸盐、重铬酸盐",
    "铬酸盐": "三氧化铬、铬酸盐、重铬酸盐",
    "重铬酸盐": "三氧化铬、铬酸盐、重铬酸盐",
    "金属镍": "镍及其无机化合物(按Ni计)",
    "镍": "镍及其无机化合物(按Ni计)",
    "金属镍与难溶性镍化合物": "镍及其无机化合物(按Ni计)",
    "难溶性镍化合物": "镍及其无机化合物(按Ni计)",
    "镍及其无机化合物": "镍及其无机化合物(按Ni计)",
    "镍及其无机化合物（按Ni计）": "镍及其无机化合物(按Ni计)",
    "钴及其化合物（按Co计）": "钴及其化合物",
    "钴及其化合物": "钴及其化合物",
    "异辛酸钴": "钴及其化合物",
    "2-乙基己酸钴": "钴及其化合物",
    "环烷酸钴": "钴及其化合物",
    "对苯二酚": "氢醌",
    "氢醌（对苯二酚）": "氢醌",
    "五氟化磷": "氟及其化合物",
    "氟化锂": "氟及其化合物",
    "锑及其化合物（按Sb计）": "锑及其化合物",
    "硫酸": "硫酸及三氧化硫",
    "二氧化硅(非晶态)/白炭黑": "沉淀SiO2（白炭黑）",
    "氯化氢": "氯化氢及盐酸",
}

# 明确属于职业病危害化学品、但现行中国 GBZ 2.1—2019 暂无境内限值（或按别名回退）的权威职业危害词典
KNOWN_NON_OEL_OCCUPATIONAL_HAZARDS: dict[str, dict[str, str]] = {
    "N-甲基吡咯烷酮": {
        "cas": "872-50-4",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照 ACGIH TLV / GBZ/T 298 接触指数法评估）",
        "excursion_or_note": "皮（生殖发育毒性1B类，参照 ACGIH TLV-TWA 15 ppm）",
        "health_effect_summary": "具明确生殖发育毒性，对眼、上呼吸道及皮肤黏膜具刺激性，极易经完整皮肤吸收",
        "exposure_route": "呼吸道吸入、皮肤接触",
        "occupational_disease_name": "职业性化学物中毒或靶器官损害（生殖及黏膜重点监护）",
    },
    "苯酚": {
        "cas": "108-95-2",
        "category": "化学有害因素",
        "oel_summary": "PC-TWA: 10 mg/m³（参照 GBZ 2.1 酚）",
        "excursion_or_note": "皮；超限倍数 2.0",
        "health_effect_summary": "可经皮肤和呼吸道迅速吸收，引起皮肤黏膜腐蚀灼伤及中枢神经、肝肾毒性",
        "exposure_route": "呼吸道吸入、皮肤接触",
        "occupational_disease_name": "职业性急性/慢性酚中毒、化学性皮肤灼伤",
    },
    "六亚甲基二异氰酸酯": {
        "cas": "822-06-0",
        "category": "化学有害因素",
        "oel_summary": "PC-TWA: 0.03 mg/m³（参照 GBZ 2.1 1,6-己二异氰酸酯）",
        "excursion_or_note": "敏；超限倍数 3.0",
        "health_effect_summary": "强烈刺激眼与呼吸道黏膜，具有显著呼吸道致敏性，可诱发职业性哮喘",
        "exposure_route": "呼吸道吸入、皮肤接触",
        "occupational_disease_name": "职业性哮喘、变应性接触性皮炎",
    },
    "碳酸钙粉尘": {
        "cas": "471-34-1",
        "category": "粉尘",
        "oel_summary": "PC-TWA(总尘): 8 mg/m³；PC-TWA(呼尘): 4 mg/m³（参照 GBZ 2.1 大理石粉尘）",
        "excursion_or_note": "超限倍数 2.0",
        "health_effect_summary": "长期吸入高浓度粉尘可致呼吸道刺激、慢性支气管炎及肺部尘肺样改变",
        "exposure_route": "呼吸道吸入",
        "occupational_disease_name": "其他尘肺（呼吸系统慢性损害）",
    },
    "六价铬化合物": {
        "cas": "18540-29-9",
        "category": "化学有害因素",
        "oel_summary": "PC-TWA: 0.05 mg/m³（按 Cr 计，参照 GBZ 2.1 铬酸盐/重铬酸盐）",
        "excursion_or_note": "G1；敏；超限倍数 3.0",
        "health_effect_summary": "IARC 1类确认人类致癌物，可致铬鼻病、皮肤溃疡、过敏性皮炎及肺癌",
        "exposure_route": "呼吸道吸入、皮肤接触",
        "occupational_disease_name": "铬鼻病、六价铬化合物所致肺癌",
    },
    "二氧化硅(非晶态)/白炭黑": {
        "cas": "112926-00-8",
        "category": "粉尘",
        "oel_summary": "PC-TWA(总尘): 5 mg/m³（参照 GBZ 2.1—2019 沉淀SiO2/白炭黑）",
        "excursion_or_note": "超限倍数 2.0",
        "health_effect_summary": "无定形二氧化硅微细粉尘，长期高浓度吸入可致上呼吸道刺激及肺部慢性炎性损害",
        "exposure_route": "呼吸道吸入",
        "occupational_disease_name": "其他尘肺或慢性呼吸系统损害",
    },
    "聚醚多元醇": {
        "cas": "25322-69-4",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照 GBZ/T 298 接触指数法评估，关注热态气溶胶/蒸气）",
        "excursion_or_note": "低毒黏稠聚合物，高温加热搅拌可产生微细气溶胶",
        "health_effect_summary": "对眼及上呼吸道黏膜具轻度刺激性，热熔搅拌或喷雾环节易形成微细气溶胶",
        "exposure_route": "呼吸道吸入（气溶胶）、皮肤接触",
        "occupational_disease_name": "职业性化学物刺激或靶器官损害",
    },
    "碳酸二甲酯": {
        "cas": "616-38-6",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照 GBZ/T 298 接触指数法评估）",
        "excursion_or_note": "易燃挥发性碳酸酯溶剂，防高浓度蒸气吸入",
        "health_effect_summary": "对眼、鼻及上呼吸道黏膜具刺激作用，高浓度吸入可致中枢神经轻度麻醉反应",
        "exposure_route": "呼吸道吸入、皮肤接触",
        "occupational_disease_name": "职业性化学物中毒或靶器官损害",
    },
    "碳酸甲乙酯": {
        "cas": "623-53-0",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照 GBZ/T 298 接触指数法评估）",
        "excursion_or_note": "易燃挥发性电解液碳酸酯溶剂",
        "health_effect_summary": "对眼及上呼吸道黏膜具刺激性，脱脂接触可致皮肤干燥或接触性皮炎",
        "exposure_route": "呼吸道吸入、皮肤接触",
        "occupational_disease_name": "职业性化学物中毒或接触性皮炎",
    },
    "碳酸二乙酯": {
        "cas": "105-58-8",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照 GBZ/T 298 接触指数法评估）",
        "excursion_or_note": "易燃有机碳酸酯溶剂",
        "health_effect_summary": "对眼及呼吸道黏膜有刺激作用，长期皮肤接触可致脱脂刺激",
        "exposure_route": "呼吸道吸入、皮肤接触",
        "occupational_disease_name": "职业性化学物刺激或靶器官损害",
    },
    "碳酸乙烯酯": {
        "cas": "96-49-1",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照 GBZ/T 298 接触指数法评估）",
        "excursion_or_note": "高沸点极性碳酸酯，对眼黏膜具强刺激性",
        "health_effect_summary": "对眼结膜与角膜具明显刺激损伤风险，皮肤接触可引起轻度刺激",
        "exposure_route": "眼及皮肤接触、呼吸道吸入（热态蒸气）",
        "occupational_disease_name": "职业性化学性眼灼伤或接触性皮炎",
    },
    "六氟磷酸锂": {
        "cas": "21324-40-3",
        "category": "化学有害因素",
        "oel_summary": "PC-TWA: 2 mg/m³（按无机氟化物 F 计；遇潮水解产物氟化氢 MAC: 2 mg/m³）",
        "excursion_or_note": "遇水或潮湿空气迅速水解生成高毒强腐蚀氟化氢气体",
        "health_effect_summary": "强烈腐蚀眼、呼吸道黏膜与皮肤，遇潮释放氟化氢可致严重化学灼伤、肺水肿、低钙血症及工业性氟病",
        "exposure_route": "呼吸道吸入、皮肤及眼黏膜接触",
        "occupational_disease_name": "职业性化学性皮肤灼伤、职业性化学性眼灼伤、职业性急性氟及其无机化合物中毒、职业性氟及其无机化合物中毒（工业性氟病）",
    },
    "五氯化磷": {
        "cas": "10026-13-8",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照 ACGIH TLV-TWA 0.85 mg/m³；遇湿水解释放氯化氢 MAC: 7.5 mg/m³）",
        "excursion_or_note": "遇水剧烈分解产生氯化氢与磷酸雾，强刺激腐蚀性",
        "health_effect_summary": "对眼、呼吸道黏膜及皮肤有强烈刺激与化学腐蚀灼伤作用，高浓度吸入可致中毒性肺水肿及牙酸蚀",
        "exposure_route": "呼吸道吸入、皮肤及眼黏膜接触",
        "occupational_disease_name": "职业性牙酸蚀病、职业性化学性皮肤灼伤、职业性化学性眼灼伤、职业性急性化学物中毒性呼吸系统疾病",
    },
    "五氟化磷": {
        "cas": "7647-19-0",
        "category": "化学有害因素",
        "oel_summary": "PC-TWA: 2 mg/m³（按无机氟化物 F 计；遇湿水解释放氟化氢 MAC: 2 mg/m³）",
        "excursion_or_note": "遇湿剧烈水解释放高毒氟化氢气体",
        "health_effect_summary": "强刺激与深部化学腐蚀毒性气体，遇潮生成氟化氢致严重灼伤、肺水肿及骨骼氟损害",
        "exposure_route": "呼吸道吸入、皮肤及眼黏膜接触",
        "occupational_disease_name": "职业性化学性皮肤灼伤、职业性化学性眼灼伤、职业性急性氟及其无机化合物中毒、职业性氟及其无机化合物中毒（工业性氟病）",
    },
    "氟化锂": {
        "cas": "7789-24-4",
        "category": "化学有害因素",
        "oel_summary": "PC-TWA: 2 mg/m³；PC-STEL: 5 mg/m³（参照 GBZ 2.1 氟及其无机化合物，按F计）",
        "excursion_or_note": "无机氟盐粉体，遇强酸释放氟化氢",
        "health_effect_summary": "吸入粉尘刺激呼吸道黏膜，长期过量接触可引起骨骼氟蓄积（工业性氟病）",
        "exposure_route": "呼吸道吸入、皮肤及眼接触",
        "occupational_disease_name": "职业性氟及其无机化合物中毒（工业性氟病）、职业性急性氟及其无机化合物中毒",
    },
    "偏苯三酸酐": {
        "cas": "552-30-7",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照 ACGIH TLV 0.0005 mg/m³，强呼吸道致敏酸酐）",
        "excursion_or_note": "敏（典型酸酐类强呼吸与皮肤致敏物）",
        "health_effect_summary": "强烈刺激眼与呼吸道黏膜，具有显著呼吸道致敏性，易诱发职业性哮喘与变应性皮炎",
        "exposure_route": "呼吸道吸入、皮肤及眼黏膜接触",
        "occupational_disease_name": "职业性哮喘、职业性变应性接触性皮炎",
    },
    "四氢邻苯二甲酸酐": {
        "cas": "85-43-8",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照邻苯二甲酸酐 MAC: 1 mg/m³ 管控，酸酐致敏物）",
        "excursion_or_note": "敏（酸酐类呼吸及皮肤致敏物）",
        "health_effect_summary": "对眼、皮肤及呼吸道黏膜有刺激与致敏作用，可诱发职业性哮喘及接触性皮炎",
        "exposure_route": "呼吸道吸入、皮肤及眼黏膜接触",
        "occupational_disease_name": "职业性哮喘、职业性变应性接触性皮炎",
    },
    "六氢邻苯二甲酸酐": {
        "cas": "85-42-7",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照邻苯二甲酸酐 MAC: 1 mg/m³ 管控，酸酐致敏物）",
        "excursion_or_note": "敏（酸酐类呼吸及皮肤致敏物）",
        "health_effect_summary": "强呼吸道致敏酸酐，吸入蒸气或粉尘极易诱发职业性哮喘与过敏性鼻炎",
        "exposure_route": "呼吸道吸入、皮肤及眼黏膜接触",
        "occupational_disease_name": "职业性哮喘、职业性变应性接触性皮炎",
    },
    "氯化亚砜": {
        "cas": "7719-09-7",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（参照 ACGIH TLV-C 1 mg/m³；遇水水解生成 HCl 与 SO2）",
        "excursion_or_note": "遇水剧烈水解释放氯化氢与二氧化硫强酸性气体",
        "health_effect_summary": "发烟强腐蚀液体，对眼、皮肤和呼吸道黏膜造成严重化学灼伤与肺水肿",
        "exposure_route": "呼吸道吸入、皮肤及眼黏膜接触",
        "occupational_disease_name": "职业性化学性皮肤灼伤、职业性化学性眼灼伤、职业性牙酸蚀病、职业性急性化学物中毒性呼吸系统疾病",
    },
    "氯硅烷": {
        "cas": "10025-78-2",
        "category": "化学有害因素",
        "oel_summary": "参照分解产物氯化氢 MAC: 7.5 mg/m³ 管控",
        "excursion_or_note": "遇潮湿空气剧烈水解释放大量氯化氢酸雾",
        "health_effect_summary": "强烈腐蚀眼、皮肤及呼吸道，引发严重化学性灼伤与牙酸蚀",
        "exposure_route": "呼吸道吸入、皮肤及眼黏膜接触",
        "occupational_disease_name": "职业性化学性皮肤灼伤、职业性化学性眼灼伤、职业性牙酸蚀病",
    },
    "硝酸": {
        "cas": "7697-37-2",
        "category": "化学有害因素",
        "oel_summary": "参照 GBZ 2.1 二氧化氮 PC-TWA: 5 mg/m³、PC-STEL: 10 mg/m³ 管控（防酸雾与氮氧化物）",
        "excursion_or_note": "强氧化强腐蚀性酸雾，伴生二氧化氮有毒气体",
        "health_effect_summary": "强烈腐蚀皮肤、眼角膜及呼吸道黏膜，长期接触酸雾可致职业性牙酸蚀病，高浓蒸气可致肺水肿",
        "exposure_route": "呼吸道吸入（酸雾/蒸气）、皮肤及眼黏膜接触",
        "occupational_disease_name": "职业性牙酸蚀病、职业性化学性皮肤灼伤、职业性化学性眼灼伤、氮氧化合物中毒",
    },
    "氮气": {
        "cas": "7727-37-9",
        "category": "化学有害因素",
        "oel_summary": "无毒性限值（作业环境氧含量须保持 19.5%~23.5% VOL，防单纯性缺氧窒息）",
        "excursion_or_note": "单纯窒息性惰性气体（过滤式防毒面具无效）",
        "health_effect_summary": "高浓度泄漏挤占空气氧分压引起急性缺氧窒息，密闭空间内具闪电式昏迷风险",
        "exposure_route": "呼吸道吸入（高浓致缺氧窒息）",
        "occupational_disease_name": "急性缺氧窒息（非目录特异化学中毒，受限空间重点管控）",
    },
    "氩气": {
        "cas": "7440-37-1",
        "category": "化学有害因素",
        "oel_summary": "无毒性限值（作业环境氧含量须保持 19.5%~23.5% VOL，防单纯性缺氧窒息）",
        "excursion_or_note": "单纯窒息性惰性气体（过滤式防毒面具无效）",
        "health_effect_summary": "高浓度积聚置换氧气导致急性缺氧窒息",
        "exposure_route": "呼吸道吸入（高浓致缺氧窒息）",
        "occupational_disease_name": "急性缺氧窒息（受限空间重点管控）",
    },
    "甲烷": {
        "cas": "74-82-8",
        "category": "化学有害因素",
        "oel_summary": "国内 GBZ 2.1 暂无限值（易燃单纯窒息性气体，按 LEL 及氧含量≥19.5% VOL 管控）",
        "excursion_or_note": "单纯窒息性易燃气体（过滤式防毒面具无效）",
        "health_effect_summary": "常温无色无味单纯窒息性气体，高浓度置换氧气引起头痛、呼吸困难及缺氧窒息",
        "exposure_route": "呼吸道吸入（高浓致缺氧窒息）",
        "occupational_disease_name": "急性缺氧窒息",
    },
}

# 用于从自由文本 composition_pct 中直接扫描的明确化学组分关键词（按长词优先匹配）
_COMPOSITION_DIRECT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"N[\-\s]*甲基[\-\s]*(?:2[\-\s]*)?吡咯烷酮|\bNMP\b", re.IGNORECASE), "N-甲基吡咯烷酮"),
    (re.compile(r"(?:4[,，]\s*4['`′]?|2[,，]\s*4['`′]?)[\-\s]*二苯基甲烷二异氰酸酯|二苯基甲烷二异氰酸酯|(?:4[,，]\s*4['`′]?|2[,，]\s*4['`′]?)[\-\s]*MDI\b|\bMDI\b", re.IGNORECASE), "二苯基甲烷二异氰酸酯"),
    (re.compile(r"甲苯[\-\s]*(?:2[,，]\s*4[\-\s]*)?二异氰酸酯|(?:2[,，]\s*4[\-\s]*)?TDI\b|\bTDI\b", re.IGNORECASE), "甲苯-2,4-二异氰酸酯"),
    (re.compile(r"六亚甲基二异氰酸酯|1[,，]\s*6[\-\s]*己二异氰酸酯|\bHDI\b", re.IGNORECASE), "六亚甲基二异氰酸酯"),
    (re.compile(r"甲基丙烯酸甲酯|异丁烯酸?甲酯|\bMMA\b", re.IGNORECASE), "甲基丙烯酸甲酯"),
    (re.compile(r"N[,，]\s*N[\-\s]*二甲基甲酰胺|二甲基甲酰胺|\bDMF\b", re.IGNORECASE), "N,N-二甲基甲酰胺"),
    (re.compile(r"N[,，]\s*N[\-\s]*二甲基乙酰胺|二甲基乙酰胺|\bDMAC\b", re.IGNORECASE), "N,N-二甲基乙酰胺"),
    (re.compile(r"四氢呋喃|\bTHF\b", re.IGNORECASE), "四氢呋喃"),
    (re.compile(r"乙酸乙酯", re.IGNORECASE), "乙酸乙酯"),
    (re.compile(r"乙酸正?丁酯", re.IGNORECASE), "乙酸丁酯"),
    (re.compile(r"甲乙酮|2[\-\s]*丁酮|\bMEK\b", re.IGNORECASE), "甲乙酮"),
    (re.compile(r"异丙醇|\bIPA\b", re.IGNORECASE), "异丙醇"),
    (re.compile(r"(?<!聚)氯乙烯|\bVCM\b", re.IGNORECASE), "氯乙烯"),
    (re.compile(r"氟化氢|氢氟酸|\bHF\b", re.IGNORECASE), "氟化氢"),
    (re.compile(r"氯化氢|盐酸|\bHCl\b", re.IGNORECASE), "氯化氢及盐酸"),
    (re.compile(r"(?<!聚)(?<!二)苯乙烯", re.IGNORECASE), "苯乙烯"),
    (re.compile(r"(?<!聚)丙烯腈", re.IGNORECASE), "丙烯腈"),
    (re.compile(r"1[,，]\s*3[\-\s]*丁二烯", re.IGNORECASE), "1,3-丁二烯"),
    (re.compile(r"二甲苯", re.IGNORECASE), "二甲苯（全部异构体）"),
    (re.compile(r"(?<!二)(?<!三)(?<!羟)甲苯(?!二异氰酸酯|磺酸)", re.IGNORECASE), "甲苯"),
    (re.compile(r"碳酸钙", re.IGNORECASE), "碳酸钙粉尘"),
    (re.compile(r"(?<!聚)甲醛", re.IGNORECASE), "甲醛"),
    (re.compile(r"(?<!双)(?<!间)(?<!对)(?<!邻)(?<!氯)(?<!硝基)苯酚", re.IGNORECASE), "苯酚"),
    (re.compile(r"丙酮", re.IGNORECASE), "丙酮"),
    (re.compile(r"(?<!三)(?<!二)甲醇", re.IGNORECASE), "甲醇"),
    (re.compile(r"二氯甲烷", re.IGNORECASE), "二氯甲烷"),
    (re.compile(r"马来酸酐|顺丁烯二酸酐|顺酐", re.IGNORECASE), "马来酸酐"),
    (re.compile(r"邻苯二甲酸酐|苯酐", re.IGNORECASE), "邻苯二甲酸酐"),
    (re.compile(r"偏苯三酸酐|\bTMA\b", re.IGNORECASE), "偏苯三酸酐"),
    (re.compile(r"异辛酸钴|2[\-\s]*乙基己酸钴|环烷酸钴|辛酸钴|萘酸钴", re.IGNORECASE), "钴及其化合物（按Co计）"),
    (re.compile(r"对苯二酚|氢醌|1[,，]\s*4[\-\s]*苯二酚", re.IGNORECASE), "氢醌"),
    (re.compile(r"三氯氧磷|磷酰氯|\bPOCl3\b", re.IGNORECASE), "三氯氧磷"),
    (re.compile(r"五氯化磷|\bPCl5\b", re.IGNORECASE), "五氯化磷"),
    (re.compile(r"五氟化磷|\bPF5\b", re.IGNORECASE), "五氟化磷"),
    (re.compile(r"氟化锂|\bLiF\b", re.IGNORECASE), "氟化锂"),
    (re.compile(r"氯化亚砜|二氯亚砜|\bSOCl2\b", re.IGNORECASE), "氯化亚砜"),
    (re.compile(r"三氯氢硅|四氯化硅|二氯二甲基硅烷|氯硅烷", re.IGNORECASE), "氯硅烷"),
    (re.compile(r"N[,，]\s*N[\-\s]*二甲基苯胺", re.IGNORECASE), "N,N-二甲基苯胺"),
    (re.compile(r"(?<!二甲基)(?<!羟乙基)(?<!对甲)(?<!二苯)苯胺", re.IGNORECASE), "苯胺"),
    (re.compile(r"硝基苯", re.IGNORECASE), "硝基苯"),
    (re.compile(r"硝酸(?!钠|钾|钙|铵|银|镁|钡)", re.IGNORECASE), "硝酸"),
    (re.compile(r"三氧化铬|六价铬|铬酸铅|铬酸盐|重铬酸盐", re.IGNORECASE), "三氧化铬"),
    (re.compile(r"(?<!甲基)丙烯酸(?!酯|树脂|丁酯|甲酯|乙酯)", re.IGNORECASE), "丙烯酸"),
    (re.compile(r"甲基丙烯酸(?!甲酯|缩水甘油酯|酯|树脂)", re.IGNORECASE), "甲基丙烯酸"),
    (re.compile(r"氢氧化钠|烧碱|片碱|液碱", re.IGNORECASE), "氢氧化钠"),
    (re.compile(r"氢氧化钾", re.IGNORECASE), "氢氧化钾"),
    (re.compile(r"硫化氢", re.IGNORECASE), "硫化氢"),
    (re.compile(r"硫酸(?!钠|钾|钙|钡|镁|铵|铜|锌|铝|铁|亚铁)", re.IGNORECASE), "硫酸及三氧化硫"),
    (re.compile(r"沉淀二氧化硅|沉淀\s*SiO2|气相二氧化硅|白炭黑|无定形二氧化硅", re.IGNORECASE), "二氧化硅(非晶态)/白炭黑"),
    (re.compile(r"聚醚多元醇|聚丙二醇", re.IGNORECASE), "聚醚多元醇"),
    (re.compile(r"六氟磷酸锂|\bLiPF6\b", re.IGNORECASE), "六氟磷酸锂"),
    (re.compile(r"碳酸二甲酯|\bDMC\b", re.IGNORECASE), "碳酸二甲酯"),
    (re.compile(r"碳酸甲乙酯|\bEMC\b", re.IGNORECASE), "碳酸甲乙酯"),
    (re.compile(r"碳酸二乙酯|\bDEC\b", re.IGNORECASE), "碳酸二乙酯"),
    (re.compile(r"碳酸乙烯酯", re.IGNORECASE), "碳酸乙烯酯"),
    (re.compile(r"人造石墨|天然石墨|石墨粉", re.IGNORECASE), "石墨粉尘"),
    (re.compile(r"导电炭黑|乙炔黑|\bSuper[\-\s]*P\b", re.IGNORECASE), "炭黑粉尘"),
)

_GBZ_FOOTNOTE_SUFFIX_RE = re.compile(
    r"(粉尘|烟尘|纤维|棉尘|木粉尘|茶尘|烟草尘|麻尘|石棉|水泥粉尘|煤尘|矽尘)[a-f](?=[（(]|$)"
)

# 括号提取与分隔正则
_PAREN_CONTENT_RE = re.compile(r"[（(]([^（）()]+)[）)]")
_OUTER_PAREN_RE = re.compile(r"[（(][^（）()]*[）)]")
# 切分多组分列表，保护 IUPAC 数字/字母位次（如 4,4'-MDI、1,3-丁二烯、N,N-二甲基甲酰胺）
_COMPONENT_SPLIT_RE = re.compile(r"[、;；/]|(?<![0-9A-Za-z])[,，](?![0-9A-Za-z])")
_CONC_SUFFIX_RE = re.compile(
    r"(?:(?:[≥≤≧≦><＞＜~～\-—]|\s)*(?:\d+(?:\.\d+)?)\s*(?:（含）|（不含）)?\s*(?:[~～\-—至]\s*\d+(?:\.\d+)?\s*(?:（含）|（不含）)?)?\s*%?)+$"
)


def _normalize_chem_punctuation(text: str) -> str:
    """将化学名中的全角逗号、反引号、弯引号及多余空白统一为标准 ASCII 形式。"""
    s = text.strip()
    s = s.replace("，", ",").replace("`", "'").replace("’", "'").replace("‘", "'").replace("′", "'")
    s = s.replace("－", "-").replace("–", "-").replace("—", "-")
    s = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", s)
    return s.strip()


def resolve_chemical_alias(token: str) -> str:
    """将英文缩写、全角异构体名或常见别名映射为规范职业危害中文名。"""
    raw = _GBZ_FOOTNOTE_SUFFIX_RE.sub(r"\1", _normalize_chem_punctuation(token)).strip()
    if not raw:
        return ""
    low = re.sub(r"\s+", "", raw).lower()
    if low in CHEM_ABBREV_AND_ALIAS_MAP:
        return CHEM_ABBREV_AND_ALIAS_MAP[low]
    # 去除末尾 "等" 字再匹配
    low_no_deng = low.rstrip("等")
    if low_no_deng in CHEM_ABBREV_AND_ALIAS_MAP:
        return CHEM_ABBREV_AND_ALIAS_MAP[low_no_deng]
    return raw


def infer_hazard_category(name: str, kb: StandardsRepository) -> str:
    """根据因素名称与知识库属性判定因素类别（化学有害因素 / 粉尘 / 物理因素 / 人机工效学因素）。"""
    if "腕管" in name or "重复作业" in name or "工效学" in name:
        return "人机工效学因素"
    if any(pf in name for pf in _PHYSICAL_KEYWORDS):
        return "物理因素"
    if "尘" in name or "白炭黑" in name or "二氧化硅" in name or name in ("炭黑", "白炭黑", "碳酸钙粉尘"):
        return "粉尘"
    meta = KNOWN_NON_OEL_OCCUPATIONAL_HAZARDS.get(name)
    if meta and meta.get("category"):
        return meta["category"]
    oels = kb.lookup_oel(name) or (
        kb.lookup_oel(KB_OEL_LOOKUP_ALIAS[name]) if name in KB_OEL_LOOKUP_ALIAS else []
    )
    if oels and oels[0].factor_type in ("粉尘", "物理因素"):
        return oels[0].factor_type
    return "化学有害因素"


def is_known_occupational_hazard(name: str, kb: StandardsRepository) -> bool:
    """判断规范名是否属于权威职业危害因素（含 GBZ 2.1/2.2、法定目录或已知无国内限值高关注溶剂）。"""
    if not name or len(name.strip()) == 0:
        return False
    nm = name.strip()
    if nm in KNOWN_NON_OEL_OCCUPATIONAL_HAZARDS:
        return True
    if nm in KB_OEL_LOOKUP_ALIAS and kb.lookup_oel(KB_OEL_LOOKUP_ALIAS[nm]):
        return True
    if kb.lookup_oel(nm):
        return True
    if kb.is_recognized_hazard_factor(nm):
        return True
    return False


def _clean_candidate_piece(piece: str) -> str:
    """清理单段物料/组分字符串：去前导浓度/杂词与尾随百分比范围。"""
    s = _normalize_chem_punctuation(piece)
    s = re.sub(
        r"^(?:其余主要为|主要成分为|主要为|含有?|约含|外购|自产|副产|回收|工业级|工业|高纯度|无水|发烟|浓|稀|食品级|电子级|液态|液体|固态|固体)\s*",
        "",
        s,
    )
    s = re.sub(r"^\d+(?:\.\d+)?%\s*", "", s)
    s = _CONC_SUFFIX_RE.sub("", s).strip()
    s = re.sub(r"(?:水溶液|溶液)$", "", s).strip() if len(s) >= 4 else s
    s = s.rstrip("等，,。.;；:： ")
    return s.strip()


def extract_material_hazard_candidates(
    mat: MaterialItem, kb: StandardsRepository
) -> list[tuple[str, str, str]]:
    """穿透单个原辅料的全部字段，提取 `(规范危害名, 类别, 触发依据)` 列表。

    提取通道：
    1. 物料名称括号外主名；
    2. 物料名称括号内子串（按 `、/,/;` 拆分并识别 NMP/MDI/TDI/HDI/DMF/DMAC/THF/EA/BA/MEK/IPA/MMA/VCM/HF 等缩写）；
    3. `mat.composition_pct` 中的化学名与百分比组分；
    4. `mat.cas_numbers`（常见 CAS 映射 + 知识库 CAS 精确查询）；
    5. `mat.canonical_chemical_names`。
    """
    found: dict[str, tuple[str, str, str]] = {}

    def _try_add(raw_token: str, evidence: str, *, allow_single_char: bool = False) -> None:
        cleaned = _clean_candidate_piece(raw_token)
        if not cleaned:
            return
        mapped = resolve_chemical_alias(cleaned)
        if not mapped:
            return
        # 避免将普通非危害短词或数字残片误判
        if not allow_single_char and len(mapped) < 2 and mapped not in ("氨", "酚", "苯", "氯", "汞", "铅", "锰", "铬"):
            return
        if mapped in ("反应缩合水", "缩合水", "工艺水", "蒸汽冷凝水", "纯水", "去离子水", "软化水", "循环水"):
            return
        if re.fullmatch(r"[\d.,+\-%]+", mapped) or mapped.startswith("-") or re.search(r"-\d+$", mapped):
            return
        # 过滤不含任何中文字母的未知纯英文代号（已命中缩写字典的已被映射为中文）
        if not re.search(r"[\u4e00-\u9fa5]", mapped):
            return
        if is_known_occupational_hazard(mapped, kb):
            if mapped not in found:
                cat = infer_hazard_category(mapped, kb)
                found[mapped] = (mapped, cat, evidence)

    # ① 括号外主名（兼顾剥离工业品用途/形态尾缀如“人造石墨负极粉”->“人造石墨”、“对苯二酚阻聚剂”->“对苯二酚”、“金属镍粉”->“金属镍”）
    outer_name = _OUTER_PAREN_RE.sub("", mat.name or "").strip()
    outer_name = re.sub(r"^\d+(?:\.\d+)?%\s*", "", outer_name).strip()
    if outer_name:
        mat_all_txt = f"{mat.name or ''} {mat.composition_pct or ''}"
        if re.fullmatch(r"(?:超细|纳米|微细)?二氧化硅(?:粉尘|微粉|颗粒)?", outer_name) and "石英" not in mat_all_txt:
            _try_add("二氧化硅(非晶态)/白炭黑", f"原辅料“{mat.name}”非晶态二氧化硅主组分识别")
        else:
            _try_add(outer_name, f"原辅料“{mat.name}”主名称识别")
        stripped_form = re.sub(
            r"(?:负极材料|正极材料|负极粉|正极粉|导电剂|阻聚剂|促进剂|引发剂|催化剂|固化剂|防老剂|抗氧剂|稳定剂|微粉|细粉|粉末|粉体|粉料)$",
            "",
            outer_name,
        ).strip()
        if stripped_form and stripped_form != outer_name:
            _try_add(stripped_form, f"原辅料“{mat.name}”主组分识别")
        if (
            len(outer_name) >= 3
            and outer_name.endswith("粉")
            and not any(outer_name.endswith(keep_f) for keep_f in ("滑石粉", "淀粉", "面粉", "木粉", "炭黑粉", "石墨粉"))
        ):
            _try_add(outer_name[:-1].strip(), f"原辅料“{mat.name}”粉体主组分识别")

    # ② 括号内子串穿透（修复之前 re.sub 直接删除括号内关键化学名的 Bug；同时拦截成品酯/阻燃剂括号内的合成前体工艺注解！）
    norm_mat_cas = {normalize_cas(c) for c in (mat.cas_numbers or []) if normalize_cas(c)}
    _outer_finished_rx = re.compile(r"酯|阻燃剂|共聚物|热熔胶|塑料|稳定剂|增塑剂")
    _precursor_only_rx = re.compile(r"三氯氧磷|光气|氯化亚砜|氢氰酸|环氧乙烷|\bPOCl3\b", re.IGNORECASE)
    for inner in _PAREN_CONTENT_RE.findall(mat.name or ""):
        inner_norm = _normalize_chem_punctuation(inner)
        if not inner_norm or "不含" in inner_norm or re.match(r"^(?:非|无)\s*[\u4e00-\u9fff]", inner_norm):
            continue
        if (
            outer_name
            and _outer_finished_rx.search(outer_name)
            and _precursor_only_rx.search(inner_norm)
            and not any(tok in inner_norm for tok in ("%", "％", "含"))
            and not (norm_mat_cas & {"10025-87-3", "7719-09-7", "75-21-8", "75-44-5", "74-90-8"})
        ):
            continue
        # 先整段尝试，再按分隔符拆分
        _try_add(inner_norm, f"原辅料“{mat.name}”括号组分解析")
        for seg in _COMPONENT_SPLIT_RE.split(inner_norm):
            _try_add(seg, f"原辅料“{mat.name}”括号组分解析")

    # ③ composition_pct 组分与百分比穿透（若为共聚物/聚合物树脂描述如“丙烯腈-丁二烯-苯乙烯共聚物”，交由高分子热加工雷达推导，避免误作游离液体单体）
    comp = (mat.composition_pct or "").strip()
    is_polymer_copolymer_desc = any(k in comp for k in ("共聚物", "均聚物", "聚合物")) and not any(
        k in comp for k in ("%", "％")
    )
    if comp and not is_polymer_copolymer_desc and comp not in ("--", "-", "/", "—", "工业级", "合格品"):
        comp_ev = f"原辅料“{mat.name}”括号组分及 composition_pct（{comp[:40]}）解析"
        # 3a) 正则精确扫描高关注化学组分（处理 `异丁烯甲酯0.1-1%`、`4，4`-二苯基甲烷二异氰酸酯` 等复杂写法）
        for pat, target_name in _COMPOSITION_DIRECT_PATTERNS:
            if pat.search(comp):
                if target_name not in found and is_known_occupational_hazard(target_name, kb):
                    found[target_name] = (target_name, infer_hazard_category(target_name, kb), comp_ev)
        # 3b) 切分段落并查别名与标准库
        comp_norm = _normalize_chem_punctuation(comp)
        for seg in _COMPONENT_SPLIT_RE.split(comp_norm):
            # 同样检查子串内部括号
            for sub_in in _PAREN_CONTENT_RE.findall(seg):
                _try_add(sub_in, comp_ev)
            seg_outer = _OUTER_PAREN_RE.sub("", seg)
            _try_add(seg_outer, comp_ev)

    # ④ CAS 编号穿透（内置常见 CAS + 知识库 CAS 精确查询）
    for raw_cas in mat.cas_numbers or []:
        c_norm = normalize_cas(raw_cas)
        if not c_norm:
            continue
        cas_ev = f"原辅料“{mat.name}”CAS号（{c_norm}）精确解析"
        if c_norm in COMMON_CAS_TO_HAZARD:
            hz_nm = COMMON_CAS_TO_HAZARD[c_norm]
            if hz_nm not in found:
                found[hz_nm] = (hz_nm, infer_hazard_category(hz_nm, kb), cas_ev)
        else:
            oels_cas = kb.lookup_oel("", cas=c_norm)
            if oels_cas:
                hz_nm = _GBZ_FOOTNOTE_SUFFIX_RE.sub(r"\1", oels_cas[0].factor_name).strip()
                if hz_nm not in found:
                    found[hz_nm] = (hz_nm, infer_hazard_category(hz_nm, kb), cas_ev)

    # ⑤ canonical_chemical_names 显式规范名
    for cname in mat.canonical_chemical_names or []:
        _try_add(cname, f"原辅料“{mat.name}”规范化学组分名（{cname}）解析")

    return list(found.values())


def infer_hidden_hazard_radar(
    graph: CanonicalProjectGraph, kb: StandardsRepository
) -> list[InferredHazardRadarItem]:
    """执行 7 大隐蔽产害源推导引擎，返回全量防漏雷达清单（供 Gate 2 展示与 `identify_and_profile_hazards` 融合）。"""
    items: list[InferredHazardRadarItem] = []
    seen_keys: dict[tuple[str, str], InferredHazardRadarItem] = {}

    def _emit(
        name: str,
        category: str,
        radar_group: str,
        evidence: str,
        *,
        auto_include: bool = True,
    ) -> None:
        key = (normalize_chem_name(name), radar_group)
        if key in seen_keys:
            existing = seen_keys[key]
            if auto_include and not existing.auto_include:
                existing.auto_include = True
            return
        item = InferredHazardRadarItem(
            name=name,
            category=category,
            radar_group=radar_group,
            trigger_evidence=evidence,
            auto_include=auto_include,
        )
        seen_keys[key] = item
        items.append(item)

    # 收集全项目工程文本特征，用于精准判定热加工/公辅/机修/QC/工效学场景
    title_str = graph.project_title.format_display("")
    equip_blob = " ".join(
        f"{e.name} {e.specification or ''} {e.construction_material or ''} {e.operating_temp_c or ''} {' '.join(e.involved_media)}"
        for e in graph.equipment
    )
    bldg_blob = " ".join(f"{b.name} {b.functional_zone} {b.layout_by_floor or ''}" for b in graph.buildings)
    util_blob = " ".join(
        f"{u.system_type} {u.description} {' '.join(u.involved_chemicals_or_fuels)}"
        for u in graph.utilities
    )
    post_blob = " ".join(
        f"{p.department_or_workshop} {p.post_name} {p.operation_mode or ''}"
        for p in graph.workforce_posts
    )
    unit_blob = " ".join(f"{u.name} {' '.join(u.included_subsystems)}" for u in graph.evaluation_units)
    proc_blob = " ".join(
        f"{ln.name} {ln.process_overview} "
        + " ".join(f"{st.name} {st.description} {st.reaction_equation_or_mechanism or ''}" for st in ln.steps)
        for ln in graph.process_lines
    )
    all_ctx_blob = f"{title_str} {equip_blob} {bldg_blob} {util_blob} {post_blob} {unit_blob} {proc_blob}"
    monitored_norms: set[str] = {
        normalize_chem_name(resolve_chemical_alias(rec.factor_name_raw or ""))
        for ds in graph.monitoring_datasets
        for rec in ds.records
        if rec.factor_name_raw
    }

    def _has_monitoring_evidence(factor_name: str) -> bool:
        return normalize_chem_name(factor_name) in monitored_norms

    # -------------------- 1. 混合物及括号组分穿透 --------------------
    for mat in graph.materials:
        mat_hits = extract_material_hazard_candidates(mat, kb)
        # 若命中源自括号、composition_pct、cas_numbers 或别名穿透（区别于裸主名直出），归入雷达第1组
        outer_plain = _OUTER_PAREN_RE.sub("", mat.name or "").strip()
        for hz_nm, hz_cat, ev in mat_hits:
            from_penetration = (
                "括号" in ev
                or "composition_pct" in ev
                or "CAS" in ev
                or normalize_chem_name(hz_nm) != normalize_chem_name(outer_plain)
            )
            if from_penetration:
                _emit(hz_nm, hz_cat, RADAR_GROUP_MIXTURE, ev, auto_include=True)

        # 硅烷偶联剂（甲氧基硅烷/三甲氧基硅烷）遇湿水解产生甲醇副产物精准识别
        mat_sil_text = f"{mat.name} {mat.composition_pct or ''} {' '.join(mat.canonical_chemical_names)}"
        if "甲氧基硅烷" in mat_sil_text or ("硅烷偶联剂" in mat_sil_text and "甲氧基" in mat_sil_text):
            _emit(
                "甲醇",
                "化学有害因素",
                RADAR_GROUP_BYPRODUCT,
                f"原辅料“{mat.name}”（含甲氧基硅烷偶联剂）遇湿水解副产物甲醇推导",
                auto_include=True,
            )
        if re.search(r"六氟磷酸锂|\bLiPF6\b", mat_sil_text, re.IGNORECASE):
            _emit(
                "氟化氢",
                "化学有害因素",
                RADAR_GROUP_BYPRODUCT,
                f"原辅料“{mat.name}”（含六氟磷酸锂 LiPF6）遇痕量水/潮气水解生成剧毒氟化氢推导",
                auto_include=True,
            )
        if "多聚甲醛" in mat_sil_text:
            _emit(
                "甲醛",
                "化学有害因素",
                RADAR_GROUP_BYPRODUCT,
                f"原辅料“{mat.name}”（多聚甲醛）受热反应解聚释放微量甲醛推导",
                auto_include=_has_monitoring_evidence("甲醛"),
            )

    # 五氯化磷 + 氟化氢（或氟化锂）氟化合成六氟磷酸锂体系：自动推导中间体五氟化磷(PF5)及副产氯化氢
    all_mat_blob = " ".join(f"{m.name} {m.composition_pct or ''}" for m in graph.materials)
    if "五氯化磷" in all_mat_blob and ("氟化氢" in all_mat_blob or "氢氟酸" in all_mat_blob or "氟化锂" in all_mat_blob):
        _emit(
            "五氟化磷",
            "化学有害因素",
            RADAR_GROUP_BYPRODUCT,
            "五氯化磷与氟化氢氟化合成工序生成气态中间体五氟化磷（PF5）推导",
            auto_include=True,
        )
        _emit(
            "氯化氢及盐酸",
            "化学有害因素",
            RADAR_GROUP_BYPRODUCT,
            "五氯化磷与氟化氢氟化置换反应副产大量氯化氢气体推导",
            auto_include=True,
        )

    # -------------------- 2. 高分子热加工裂解及单体 --------------------
    has_thermal_proc = any(
        kw in all_ctx_blob
        for kw in (
            "挤出", "注塑", "烘料", "热熔", "造粒", "吹膜", "压延", "吸塑", "载带",
            "模温机", "导热油", "加热", "反应釜", "搅拌釜", "烘箱", "干燥箱", "热压",
            "塑料", "聚氨酯", "合成树脂", "热加工", "熔融",
        )
    )
    for mat in graph.materials:
        mat_text = f"{mat.name} {mat.composition_pct or ''} {' '.join(mat.canonical_chemical_names)}"
        mat_upper = mat_text.upper()
        is_polymer_mat = has_thermal_proc or any(
            k in mat_text for k in ("塑料", "粒子", "树脂", "母粒", "颗粒", "多元醇", "填充料")
        )
        if not is_polymer_mat:
            continue

        # ABS（丙烯腈-丁二烯-苯乙烯共聚物）
        if re.search(r"\bABS\b|ABS塑料|丙烯腈[\-—\s]*丁二烯[\-—\s]*苯乙烯", mat_text, re.IGNORECASE):
            ev = f"原辅料“{mat.name}”挤出/注塑热加工单体释放推导（ABS热解）"
            _emit("苯乙烯", "化学有害因素", RADAR_GROUP_POLYMER, ev, auto_include=True)
            _emit("丙烯腈", "化学有害因素", RADAR_GROUP_POLYMER, ev, auto_include=True)
            _emit("1,3-丁二烯", "化学有害因素", RADAR_GROUP_POLYMER, ev, auto_include=True)
            _emit("其他粉尘", "粉尘", RADAR_GROUP_POLYMER, f"原辅料“{mat.name}”投料混料及破碎环节粉尘推导", auto_include=True)

        # PS（聚苯乙烯）
        if re.search(r"(?<![A-Z])(?:GP|HI)?PS(?![A-Z])|PS塑料|聚苯乙烯", mat_text, re.IGNORECASE):
            ev = f"原辅料“{mat.name}”挤出/注塑热加工单体释放推导（PS热解）"
            _emit("苯乙烯", "化学有害因素", RADAR_GROUP_POLYMER, ev, auto_include=True)
            _emit("其他粉尘", "粉尘", RADAR_GROUP_POLYMER, f"原辅料“{mat.name}”投料/混料粉尘推导", auto_include=True)

        # PE（聚乙烯）— 热熔挤出微量 CO 无实测时设 auto_include=False，留在 Gate2 雷达提示
        if re.search(r"(?<![A-Z])(?:HD|LD|LLD)?PE(?![A-Z])|PE塑料|聚乙烯(?!醇|吡咯)", mat_text, re.IGNORECASE):
            _emit("聚乙烯粉尘", "粉尘", RADAR_GROUP_POLYMER, f"原辅料“{mat.name}”投料、分切及混料产尘推导", auto_include=True)
            _emit("一氧化碳", "化学有害因素", RADAR_GROUP_POLYMER, f"原辅料“{mat.name}”热熔挤出微量热裂解推导", auto_include=_has_monitoring_evidence("一氧化碳"))

        # PP（聚丙烯）
        if re.search(r"(?<![A-Z])PP(?![A-Z])|PP塑料|聚丙烯(?!酰胺|腈)", mat_text, re.IGNORECASE):
            _emit("聚丙烯粉尘", "粉尘", RADAR_GROUP_POLYMER, f"原辅料“{mat.name}”投料、混料及切粒产尘推导", auto_include=True)
            _emit("一氧化碳", "化学有害因素", RADAR_GROUP_POLYMER, f"原辅料“{mat.name}”热熔加工微量裂解推导", auto_include=_has_monitoring_evidence("一氧化碳"))

        # PC（聚碳酸酯）
        if re.search(r"(?<![A-Z])PC(?![A-Z])|PC塑料|聚碳酸酯", mat_text, re.IGNORECASE):
            ev = f"原辅料“{mat.name}”高温熔融热解产物推导（PC热解）"
            _emit("苯酚", "化学有害因素", RADAR_GROUP_POLYMER, ev, auto_include=True)
            _emit("一氧化碳", "化学有害因素", RADAR_GROUP_POLYMER, ev, auto_include=_has_monitoring_evidence("一氧化碳"))
            _emit("其他粉尘", "粉尘", RADAR_GROUP_POLYMER, f"原辅料“{mat.name}”投料混料产尘推导", auto_include=True)

        # PVC（聚氯乙烯）
        if re.search(r"\bPVC\b|聚氯乙烯", mat_upper):
            ev = f"原辅料“{mat.name}”热加工脱氯化氢及残留单体释放推导（PVC热解）"
            _emit("氯化氢及盐酸", "化学有害因素", RADAR_GROUP_POLYMER, ev, auto_include=True)
            _emit("氯乙烯", "化学有害因素", RADAR_GROUP_POLYMER, ev, auto_include=True)

        # POM（聚甲醛工程塑料粒子，严格排除化工交联剂“多聚甲醛”）
        if re.search(r"\bPOM\b|(?<!多)聚甲醛", mat_upper):
            _emit("甲醛", "化学有害因素", RADAR_GROUP_POLYMER, f"原辅料“{mat.name}”热加工裂解甲醛单体释放推导", auto_include=True)

        # PTFE / 氟树脂
        if re.search(r"\bPTFE\b|聚四氟乙烯|氟树脂", mat_upper):
            _emit("氟化氢", "化学有害因素", RADAR_GROUP_POLYMER, f"原辅料“{mat.name}”高温烧结/热加工含氟裂解气推导", auto_include=True)

        # 碳酸钙颗粒/填料
        if "碳酸钙" in mat_text:
            _emit("碳酸钙粉尘", "粉尘", RADAR_GROUP_POLYMER, f"原辅料“{mat.name}”碳酸钙填料投料/混合产尘推导", auto_include=True)

    # 聚氨酯热熔胶合成（项目级或物料组合触发）
    has_pu_hotmelt = (
        ("聚氨酯" in all_ctx_blob and ("热熔胶" in all_ctx_blob or "反应" in all_ctx_blob or "搅拌釜" in all_ctx_blob))
        or (
            any("多元醇" in m.name for m in graph.materials)
            and any("异氰酸" in (m.name + (m.composition_pct or "")) or "MDI" in (m.name + (m.composition_pct or "")).upper() for m in graph.materials)
        )
    )
    if has_pu_hotmelt:
        ev_pu = "聚氨酯热熔胶（多元醇+异氰酸酯）加热除水与聚合反应源项推导"
        _emit("二苯基甲烷二异氰酸酯", "化学有害因素", RADAR_GROUP_POLYMER, ev_pu, auto_include=True)
        # 热熔加热微量裂解 CO 非原辅料直接组分且无实测记录时，保留在 Gate 2 雷达而不自动污染重点因子和 CCP
        _emit("一氧化碳", "化学有害因素", RADAR_GROUP_POLYMER, f"{ev_pu}（热熔加热微量裂解，供核查）", auto_include=_has_monitoring_evidence("一氧化碳"))
        if any("聚醚多元醇" in m.name or "聚丙二醇" in (m.composition_pct or "") for m in graph.materials):
            _emit("聚醚多元醇", "化学有害因素", RADAR_GROUP_POLYMER, "聚氨酯热熔胶主原料聚醚多元醇（聚丙二醇）加热除水及搅拌气溶胶推导", auto_include=True)
        if "布袋除尘" in equip_blob or any(k in m.name for m in graph.materials for k in ("抗氧", "荧光", "粉", "填充")):
            _emit(
                "其他粉尘",
                "粉尘",
                RADAR_GROUP_POLYMER,
                "固体助剂（抗氧化剂/荧光剂等）人工投料及配套布袋除尘工位产尘推导",
                auto_include=True,
            )

    # -------------------- 3. 化学反应中间体与副产物 --------------------
    for line in graph.process_lines:
        for step in line.steps:
            for byp in step.intermediate_or_byproducts:
                mapped = resolve_chemical_alias(byp)
                if mapped and mapped not in ("反应缩合水", "缩合水", "工艺水", "蒸汽冷凝水") and is_known_occupational_hazard(mapped, kb):
                    _emit(
                        mapped,
                        infer_hazard_category(mapped, kb),
                        RADAR_GROUP_BYPRODUCT,
                        f"工艺线“{line.name}”工序“{step.name}”中间体/副产物（{byp}）显式申报",
                        auto_include=True,
                    )
            for exp_hz in step.explicit_hazards_from_source:
                mapped = resolve_chemical_alias(exp_hz)
                if mapped and is_known_occupational_hazard(mapped, kb):
                    _emit(
                        mapped,
                        infer_hazard_category(mapped, kb),
                        RADAR_GROUP_BYPRODUCT,
                        f"工艺线“{line.name}”工序“{step.name}”源资料显式产害因素（{exp_hz}）",
                        auto_include=True,
                    )

    # -------------------- 4. 公辅环保与三废设施 --------------------
    # 非原辅料直接组分且无实测记录的衍生项（污水站 H2S/NH3、燃烧烟气 CO/NOx、机修电焊等）设 auto_include=False，
    # 保留在前端 Gate 2 隐蔽产害雷达供评价师按需勾选，不再强行塞入默认 focus_hazards 污染洁净室包装岗和 CCP。
    util_bldg_eq = f"{bldg_blob} {util_blob} {equip_blob} {unit_blob}"
    if any(k in util_bldg_eq for k in ("污水站", "污水处理", "调节池", "厌氧", "生化池", "废水处理")):
        ev_ww = "厂区建（构）筑物/公辅设施含污水站或废水生化调节设施（密闭池体清淤及巡检风险，非主体原辅料）"
        _emit("硫化氢", "化学有害因素", RADAR_GROUP_UTILITY, ev_ww, auto_include=_has_monitoring_evidence("硫化氢"))
        _emit("氨", "化学有害因素", RADAR_GROUP_UTILITY, ev_ww, auto_include=_has_monitoring_evidence("氨"))

    if any(k in util_bldg_eq for k in ("蓄电池", "充电间", "电瓶充电", "叉车充电")):
        _emit(
            "硫酸及三氧化硫",
            "化学有害因素",
            RADAR_GROUP_UTILITY,
            "公辅设施含铅酸蓄电池充电作业（析出硫酸雾）",
            auto_include=_has_monitoring_evidence("硫酸及三氧化硫"),
        )

    has_own_rto = any(
        k in f"{equip_blob} {pf_blob_str} {pl_blob_str}"
        for pf_blob_str in (" ".join(f"{pf.category} {pf.name}" for pf in graph.protection_facilities),)
        for pl_blob_str in (" ".join(f"{pl.name} {pl.process_overview}" for pl in graph.process_lines),)
        for k in ("RTO", "RRTO", "焚烧炉", "蓄热", "催化燃烧")
    )
    own_non_rto = bool(graph.protection_facilities or graph.equipment) and any(
        k in f"{' '.join(pf.name for pf in graph.protection_facilities)} {' '.join(pl.process_overview for pl in graph.process_lines)}"
        for k in ("活性炭", "冷凝", "喷淋", "水洗", "碱洗", "袋式除尘", "布袋")
    ) and not has_own_rto
    comb_src_blob = f"{bldg_blob} {equip_blob} {unit_blob}" + ("" if own_non_rto else f" {util_blob}")
    has_combustion_heat = any(k in comb_src_blob for k in ("锅炉", "RTO", "焚烧炉", "燃气导热油", "热风炉"))
    has_thermal_oil = any(k in util_bldg_eq for k in ("导热油", "模温机", "热媒炉"))
    if has_combustion_heat or has_thermal_oil:
        heat_ev = (
            "公辅/热媒系统含导热油炉、模温机或锅炉焚烧加热装置"
            if own_non_rto
            else "公辅/热媒系统含导热油炉、模温机、锅炉或 RTO 焚烧加热装置"
        )
        _emit(
            "高温",
            "物理因素",
            RADAR_GROUP_UTILITY,
            heat_ev,
            auto_include=True,
        )
    if has_combustion_heat:
        ev_comb = "公辅环保设施含锅炉/RTO/焚烧炉燃烧烟气排放与检维修风险"
        _emit("氮氧化物", "化学有害因素", RADAR_GROUP_UTILITY, ev_comb, auto_include=_has_monitoring_evidence("氮氧化物"))
        _emit("一氧化碳", "化学有害因素", RADAR_GROUP_UTILITY, ev_comb, auto_include=_has_monitoring_evidence("一氧化碳"))

    if any(k in util_bldg_eq for k in ("变配电", "配电房", "配电室", "变压器", "供配电")):
        _emit(
            "工频电场",
            "物理因素",
            RADAR_GROUP_UTILITY,
            "厂区配套变配电房/配电室及高压变压设施巡检接触",
            auto_include=True,
        )

    # -------------------- 5. 机修电焊与受限空间 --------------------
    weld_maint_ctx = f"{post_blob} {equip_blob} {unit_blob} {bldg_blob}"
    has_explicit_weld = any(k in weld_maint_ctx for k in ("电焊", "焊机", "焊接", "氩弧焊", "气焊"))
    has_maint = any(k in weld_maint_ctx for k in ("机修", "检维修", "修护", "维修间", "设备维修"))
    if has_explicit_weld or has_maint:
        ev_w = "岗位/设备或单元涉及机修电焊及检维修作业"
        _emit("电焊烟尘", "粉尘", RADAR_GROUP_MAINT_WELD, ev_w, auto_include=_has_monitoring_evidence("电焊烟尘"))
        _emit("锰及其无机化合物", "化学有害因素", RADAR_GROUP_MAINT_WELD, ev_w, auto_include=_has_monitoring_evidence("锰及其无机化合物"))
        _emit("氮氧化物", "化学有害因素", RADAR_GROUP_MAINT_WELD, ev_w, auto_include=_has_monitoring_evidence("氮氧化物"))
        _emit("臭氧", "化学有害因素", RADAR_GROUP_MAINT_WELD, ev_w, auto_include=_has_monitoring_evidence("臭氧"))
        _emit("电焊弧光", "物理因素", RADAR_GROUP_MAINT_WELD, ev_w, auto_include=_has_monitoring_evidence("电焊弧光"))
        if any(ss in weld_maint_ctx for ss in ("不锈钢", "304", "316")):
            _emit(
                "六价铬化合物",
                "化学有害因素",
                RADAR_GROUP_MAINT_WELD,
                "设备材质涉不锈钢且存在检维修电焊，焊烟含六价铬化合物风险",
                auto_include=False,
            )

    # -------------------- 6. QC品保实验室试剂 --------------------
    qc_ctx = f"{post_blob} {equip_blob} {bldg_blob} {unit_blob}"
    if any(k in qc_ctx for k in ("化验", "实验", "品保", "QC", "试验机", "试验箱", "分析室", "研发", "检测室")):
        _emit(
            "异丙醇",
            "化学有害因素",
            RADAR_GROUP_QC_LAB,
            "项目配置原料试验机/试验箱或品保化验分析环节，提示核查实验室试样清洗与滴定有机/酸碱试剂清单",
            auto_include=False,
        )

    # -------------------- 7. 2024新目录人机工效学 --------------------
    ergo_ctx = f"{title_str} {equip_blob} {post_blob} {proc_blob}"
    if any(
        k in ergo_ctx
        for k in ("流水线", "装配", "载带", "分条", "分切", "卷收", "压孔", "包装", "分包装", "贴标", "封口", "点胶")
    ):
        _emit(
            "长时间腕部重复作业（职业性腕管综合征风险）",
            "人机工效学因素",
            RADAR_GROUP_ERGONOMICS,
            "涉及载带成型分切/贴标封口包装或流水线高频重复手腕操作（对应《职业病分类和目录》2024版新增职业性肌肉骨骼疾病，供5.1.2劳动过程分析）",
            auto_include=False,
        )

    return items
