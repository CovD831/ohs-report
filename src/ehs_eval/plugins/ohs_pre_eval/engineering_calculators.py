"""M3 专业工程定量校核引擎：理化挥发查表、气体报警阈值、通风定量核算、PPE/噪声效用、辅助用室定员与6大科目经费概算。

本模块 100% 确定性数学与国标公式推导，零 LLM 依赖：
1. 理化与挥发性特征查表引擎（内置 100 种高频工业化学品/单体/酸碱/有害气体/粉尘常数库 + MaterialItem 融合）。
2. 有毒/可燃气体检测报警仪设置与阈值定量校核（GBZ/T 223—2009、GB/T 50493—2019）。
3. 局部排风罩与车间全面/事故通风定量校核（WS/T 757—2016、GB/T 16758—2008、GBZ 1—2010 §6.1.6、GB 50019—2015）。
4. PPE 过滤件型号（GB 2890—2022）与护听器 SNR×0.6（GB 23466—2025）+ 最长无防护暴露时长 tmax 反算。
5. 辅助用室定员定量核算（GBZ 1—2010 第7章）与 6 大法定科目防治经费概算表（严守诚实底线）。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from ehs_eval.domain import AssetChangeKind, CanonicalProjectGraph
from ehs_eval.domain.engineering import MaterialItem, PhysicalState
from ehs_eval.knowledge import StandardsRepository, extract_core_chem_name, normalize_cas, normalize_chem_name
from ehs_eval.plugins.ohs_pre_eval.analyzers import (
    EvaluatedHazardFactor,
    EvaluatedMonitoringSummary,
    PHYSICAL_FACTORS_CANONICAL,
    _annual_usage_to_tons,
    _strip_dust_fraction_suffix,
    canonicalize_factor_token,
    compute_hazard_annual_tons_map,
    extract_existing_shower_count,
    is_low_temp_solid_polymer_extrusion,
    strip_gbz_footnote_suffix,
)


@dataclass(frozen=True)
class ChemPhysProfile:
    """工业化学品理化常数与挥发/密度档案。"""

    canonical_name: str
    cas: str
    mw: float | None
    bp_c: float | None
    mp_c: float | None
    fp_c: float | None
    vp_kpa_20c: float | None
    rel_vapor_density: float | None  # 空气=1
    solubility_and_state: str
    is_combustible_gas_or_vapor: bool = False
    lel_pct: float | None = None


# 内置 100 种高频工业化学品/单体/酸碱/有害气体/粉尘权威理化常数库
# 字段顺序: (cas, mw, bp_c, mp_c, fp_c, vp_kpa_20c, rel_vapor_density_air1, solubility_and_state, is_combustible, lel_pct)
_RAW_PHYSICOCHEMICAL_SPECS: dict[str, tuple[str, float | None, float | None, float | None, float | None, float | None, float | None, str, bool, float | None]] = {
    # 1-10: 树脂单体与二元醇/酸酐/芳烃
    "苯乙烯": ("100-42-5", 104.15, 145.2, -30.6, 31.0, 0.67, 3.60, "常温无色油状液体，不溶于水，易聚合挥发", True, 1.1),
    "马来酸酐": ("108-31-6", 98.06, 202.0, 52.8, 102.0, 0.02, 3.38, "白色片状/针状结晶固体或熔融液，溶于水生成马来酸，具强刺激性", True, 1.4),
    "邻苯二甲酸酐": ("85-44-9", 148.12, 284.5, 130.8, 152.0, 0.0002, 5.10, "白色片状/针状固体或熔融液，微溶于冷水，热态易升华", True, 1.7),
    "丙二醇": ("57-55-6", 76.09, 188.2, -59.0, 99.0, 0.011, 2.62, "无色黏稠吸湿性液体，与水混溶", True, 2.6),
    "二甘醇": ("111-46-6", 106.12, 244.8, -10.4, 124.0, 0.0003, 3.66, "无色吸湿性黏稠液体，与水混溶", True, 1.6),
    "乙二醇": ("107-21-1", 62.07, 197.3, -12.9, 111.0, 0.008, 2.14, "无色黏稠液体，与水混溶，雾滴具经口/吸入毒性", True, 3.2),
    "新戊二醇": ("126-30-7", 104.15, 210.0, 127.0, 107.0, 0.001, 3.59, "白色结晶固体，易溶于水及醇类", True, 1.4),
    "甲苯": ("108-88-3", 92.14, 110.6, -95.0, 4.0, 2.91, 3.18, "无色透明易挥发液体，不溶于水", True, 1.2),
    "二甲苯": ("1330-20-7", 106.16, 138.4, -47.9, 25.0, 0.88, 3.66, "无色透明液体，不溶于水，易挥发", True, 1.0),
    "苯": ("71-43-2", 78.11, 80.1, 5.5, -11.0, 10.0, 2.70, "无色透明易挥发芳香液体，微溶于水，高毒确认致癌物", True, 1.2),
    # 11-25: 芳烃/醇/酮/酯/丙烯酸酯/单体
    "乙苯": ("100-41-4", 106.17, 136.2, -95.0, 15.0, 0.95, 3.66, "无色芳香液体，不溶于水", True, 1.0),
    "甲醇": ("67-56-1", 32.04, 64.7, -97.6, 11.0, 12.9, 1.11, "无色透明易挥发液体，与水混溶，低沸点", True, 6.0),
    "乙醇": ("64-17-5", 46.07, 78.4, -114.1, 12.0, 5.95, 1.59, "无色透明易挥发液体，与水混溶", True, 3.3),
    "异丙醇": ("67-63-0", 60.10, 82.6, -89.0, 12.0, 4.40, 2.07, "无色透明易挥发液体，与水混溶", True, 2.0),
    "正丁醇": ("71-36-3", 74.12, 117.7, -89.8, 35.0, 0.58, 2.55, "无色液体，微溶于水", True, 1.4),
    "异丁醇": ("78-83-1", 74.12, 107.9, -108.0, 28.0, 1.17, 2.55, "无色液体，微溶于水", True, 1.7),
    "丙酮": ("67-64-1", 58.08, 56.1, -94.7, -20.0, 24.6, 2.00, "无色透明极易挥发低沸点液体，与水混溶", True, 2.5),
    "甲乙酮": ("78-93-3", 72.11, 79.6, -86.6, -9.0, 10.5, 2.49, "无色透明易挥发液体，溶于水", True, 1.8),
    "环己酮": ("108-94-1", 98.14, 155.6, -31.0, 44.0, 0.50, 3.38, "无色至淡黄色油状液体，微溶于水", True, 1.1),
    "甲基异丁基甲酮": ("108-10-1", 100.16, 116.5, -84.0, 14.0, 2.00, 3.45, "无色透明液体，微溶于水", True, 1.4),
    "乙酸乙酯": ("141-78-6", 88.11, 77.1, -83.6, -4.0, 9.73, 3.04, "无色透明易挥发液体，微溶于水", True, 2.0),
    "乙酸丁酯": ("123-86-4", 116.16, 126.1, -78.0, 22.0, 1.15, 4.00, "无色透明液体，微溶于水", True, 1.7),
    "乙酸乙烯酯": ("108-05-4", 86.09, 72.7, -93.2, -8.0, 11.9, 2.97, "无色易挥发液体，微溶于水，易聚合", True, 2.6),
    "丙烯酸": ("79-10-7", 72.06, 141.0, 13.0, 50.0, 0.41, 2.49, "无色强腐蚀刺激性液体，与水混溶，易聚合", True, 2.4),
    "甲基丙烯酸": ("79-41-4", 86.09, 161.0, 15.0, 67.0, 0.09, 2.97, "无色腐蚀性液体，溶于水", True, 1.6),
    # 26-45: 丙烯酸酯/醛/环氧化物/氯代烃/烷烃/醚
    "甲基丙烯酸甲酯": ("80-62-6", 100.12, 100.5, -48.0, 10.0, 3.87, 3.45, "无色易挥发液体，微溶于水，致敏易聚合", True, 2.1),
    "丙烯酸丁酯": ("141-32-2", 128.17, 145.0, -64.0, 38.0, 0.53, 4.42, "无色液体，微溶于水，致敏", True, 1.5),
    "丙烯腈": ("107-13-1", 53.06, 77.3, -83.5, -1.0, 11.5, 1.83, "无色易挥发高毒液体，溶于水，易经皮吸收", True, 3.0),
    "1,3-丁二烯": ("106-99-0", 54.09, -4.4, -108.9, -76.0, 245.0, 1.87, "常温无色易燃高毒气体，微溶于水", True, 2.0),
    "氯乙烯": ("75-01-4", 62.50, -13.4, -153.8, -78.0, 333.0, 2.16, "常温无色易燃气体，微溶于水，确认致癌物", True, 3.6),
    "甲醛": ("50-00-0", 30.03, -19.5, -92.0, 50.0, 435.0, 1.04, "常温刺激性气体（常以37%水溶液福尔马林存在），易溶于水", True, 7.0),
    "乙醛": ("75-07-0", 44.05, 20.2, -123.5, -39.0, 100.7, 1.52, "低沸点无色易挥发液体/气体，与水混溶", True, 4.0),
    "环氧乙烷": ("75-21-8", 44.05, 10.7, -112.5, -20.0, 146.0, 1.52, "常温易燃高毒气体/低温液化气，与水混溶", True, 3.0),
    "环氧丙烷": ("75-56-9", 58.08, 34.2, -112.0, -37.0, 59.0, 2.00, "低沸点无色极易挥发液体，溶于水", True, 2.3),
    "环氧氯丙烷": ("106-89-8", 92.52, 116.1, -57.2, 31.0, 1.60, 3.19, "无色氯仿味液体，微溶于水，高毒致敏", True, 3.8),
    "二氯甲烷": ("75-09-2", 84.93, 39.8, -96.7, None, 47.0, 2.93, "低沸点无色极易挥发重质液体，微溶于水", False, None),
    "三氯甲烷": ("67-66-3", 119.38, 61.2, -63.5, None, 21.1, 4.12, "低沸点无色重质易挥发液体，微溶于水", False, None),
    "1,2-二氯乙烷": ("107-06-2", 98.96, 83.5, -35.7, 13.0, 8.50, 3.41, "无色油状易挥发高毒液体，微溶于水", True, 6.2),
    "三氯乙烯": ("79-01-6", 131.39, 87.2, -84.8, None, 7.70, 4.53, "无色透明易挥发重质液体，不溶于水，致癌物", False, None),
    "四氯乙烯": ("127-18-4", 165.83, 121.1, -22.3, None, 1.89, 5.72, "无色透明重质液体，不溶于水", False, None),
    "正己烷": ("110-54-3", 86.18, 68.7, -95.3, -22.0, 16.2, 2.97, "无色透明高挥发易燃液体，不溶于水，具周围神经毒性", True, 1.1),
    "正庚烷": ("142-82-5", 100.20, 98.4, -90.6, -4.0, 4.60, 3.46, "无色易挥发易燃液体，不溶于水", True, 1.05),
    "环己烷": ("110-82-7", 84.16, 80.7, 6.5, -20.0, 10.4, 2.90, "无色易挥发易燃液体，不溶于水", True, 1.3),
    "四氢呋喃": ("109-99-9", 72.11, 66.0, -108.5, -14.0, 17.3, 2.49, "无色透明易挥发易燃液体，与水混溶", True, 1.8),
    "乙腈": ("75-05-8", 41.05, 81.6, -45.7, 2.0, 9.70, 1.42, "无色易挥发液体，与水混溶，可经皮吸收", True, 3.0),
    # 46-65: 酰胺/异氰酸酯/酚胺/过氧化物/碳酸酯/有机酸
    "N,N-二甲基甲酰胺": ("68-12-2", 73.09, 153.0, -61.0, 58.0, 0.37, 2.52, "无色高沸点极性溶剂，与水混溶，极易经皮吸收", True, 2.2),
    "N,N-二甲基乙酰胺": ("127-19-5", 87.12, 165.0, -20.0, 63.0, 0.20, 3.01, "无色高沸点极性溶剂，与水混溶，经皮及生殖毒性", True, 1.8),
    "N-甲基吡咯烷酮": ("872-50-4", 99.13, 202.0, -24.0, 91.0, 0.04, 3.42, "无色至淡黄色高沸点极性溶剂，与水混溶，具生殖毒性1B", True, 1.3),
    "二苯基甲烷二异氰酸酯": ("101-68-8", 250.25, 314.0, 38.0, 211.0, 0.00001, 8.63, "白色至淡黄色固体/熔融液，遇水剧烈反应，极强呼吸道致敏物", False, None),
    "甲苯二异氰酸酯": ("584-84-9", 174.16, 251.0, 20.5, 132.0, 0.0015, 6.01, "无色至淡黄色刺激性液体，遇水反应放CO2，极强致敏高毒物", True, 0.9),
    "六亚甲基二异氰酸酯": ("822-06-0", 168.19, 255.0, -67.0, 140.0, 0.0007, 5.80, "无色至微黄色液体，遇水反应，强呼吸道致敏物", True, 0.9),
    "苯酚": ("108-95-2", 94.11, 181.7, 40.9, 79.0, 0.047, 3.25, "无色针状结晶或熔融液，溶于水，强腐蚀经皮吸收", True, 1.8),
    "苯胺": ("62-53-3", 93.13, 184.1, -6.0, 70.0, 0.04, 3.21, "无色至棕色油状液体，微溶于水，高毒易经皮致高铁血红蛋白血症", True, 1.3),
    "N,N-二甲基苯胺": ("121-69-7", 121.18, 194.2, 2.5, 63.0, 0.07, 4.18, "淡黄色至棕色油状液体，微溶于水，高毒易经皮吸收", True, 1.2),
    "吡啶": ("110-86-1", 79.10, 115.2, -41.6, 20.0, 2.00, 2.73, "无色恶臭液体，与水混溶", True, 1.8),
    "过氧化甲乙酮": ("1338-23-4", 210.22, 118.0, -30.0, 65.0, 0.10, 7.25, "无色强氧化性液体（常以邻苯二甲酸酯稀释），具强腐蚀性", True, None),
    "过氧化苯甲酰": ("94-36-0", 242.23, None, 103.0, None, 0.0001, None, "白色结晶或颗粒固体，不溶于水，强氧化剂遇热易分解", False, None),
    "碳酸二甲酯": ("616-38-6", 90.08, 90.1, 4.6, 18.0, 5.60, 3.11, "无色透明易燃液体，不溶于水", True, 4.2),
    "碳酸乙烯酯": ("96-49-1", 88.06, 248.0, 36.4, 145.0, 0.003, 3.04, "白色结晶固体或无色熔融液，溶于水", True, 3.6),
    "碳酸甲乙酯": ("623-53-0", 104.10, 107.0, -53.0, 23.0, 3.60, 3.59, "无色透明易燃液体，不溶于水", True, 1.8),
    "碳酸二乙酯": ("105-58-8", 118.13, 126.0, -43.0, 25.0, 1.33, 4.07, "无色易燃液体，不溶于水", True, 1.4),
    "乙酸": ("64-19-7", 60.05, 117.9, 16.6, 39.0, 1.54, 2.07, "无色刺激性腐蚀液体，与水混溶", True, 4.0),
    "甲酸": ("64-18-6", 46.03, 100.8, 8.4, 48.0, 4.30, 1.59, "无色发烟强腐蚀液体，与水混溶", True, 18.0),
    "过氧化氢": ("7722-84-1", 34.01, 150.2, -0.4, None, 0.18, 1.17, "无色强氧化腐蚀水溶液，与水混溶", False, None),
    "双酚A": ("80-05-7", 228.29, 360.5, 158.0, 227.0, 0.0, None, "白色结晶颗粒/粉体，难溶于水，具眼刺激及内分泌干扰性", False, None),
    # 66-85: 无机酸碱/有毒与可燃气体
    "氟化氢": ("7664-39-3", 20.01, 19.5, -83.6, None, 103.0, 0.69, "常温无色发烟高毒强腐蚀气体/低温液体（水溶液为氢氟酸），极易溶于水", False, None),
    "氯化氢": ("7647-01-0", 36.46, -85.1, -114.2, None, 4260.0, 1.26, "常温无色强刺激腐蚀气体（水溶液为盐酸），极易溶于水", False, None),
    "硫酸": ("7664-93-9", 98.08, 337.0, 10.3, None, 0.0001, 3.38, "无色油状强腐蚀液体，与水混溶剧烈放热，易形成酸雾", False, None),
    "硝酸": ("7697-37-2", 63.01, 83.0, -41.6, None, 6.40, 2.17, "无色至黄色发烟强氧化腐蚀液体，易分解产生NOx", False, None),
    "磷酸": ("7664-38-2", 98.00, 158.0, 42.4, None, 0.004, 3.38, "无色黏稠腐蚀性液体，与水混溶", False, None),
    "氢溴酸": ("10035-10-6", 80.91, -66.8, -86.9, None, 2100.0, 2.79, "无色至淡黄色发烟强酸性气体/水溶液，极易溶于水", False, None),
    "氢氧化钠": ("1310-73-2", 40.00, 1388.0, 318.4, None, 0.0, None, "白色强腐蚀固体（片碱）或水溶液（液碱），易溶于水放热", False, None),
    "氢氧化钾": ("1310-58-3", 56.11, 1327.0, 360.0, None, 0.0, None, "白色潮解性强碱固体或水溶液，极易溶于水放热", False, None),
    "氨": ("7664-41-7", 17.03, -33.3, -77.7, None, 857.0, 0.59, "常温无色刺激性气体（水溶液为氨水），极易溶于水，比空气轻", True, 15.0),
    "硫化氢": ("7783-06-4", 34.08, -60.3, -85.5, None, 1810.0, 1.18, "常温无色臭鸡蛋味高毒易燃气体，微溶于水，极易致闪电式中毒", True, 4.0),
    "二氧化硫": ("7446-09-5", 64.06, -10.0, -75.5, None, 330.0, 2.21, "常温无色强烈刺激性有毒气体，易溶于水", False, None),
    "氯气": ("7782-50-5", 70.91, -34.0, -101.5, None, 678.0, 2.45, "常温黄绿色剧毒强氧化窒息性气体，溶于水", False, None),
    "一氧化碳": ("630-08-0", 28.01, -191.5, -205.0, None, None, 0.97, "常温无色无味高毒易燃永久气体，难溶于水，与空气密度相近", True, 12.5),
    "二氧化碳": ("124-38-9", 44.01, -78.5, -56.6, None, 5730.0, 1.52, "常温无色无味窒息性气体，溶于水，易在低洼处积聚", False, None),
    "二氧化氮": ("10102-44-0", 46.01, 21.1, -11.2, None, 96.0, 1.59, "红棕色强刺激高毒气体（氮氧化物主要毒性组分），溶于水生成硝酸", False, None),
    "一氧化氮": ("10102-43-9", 30.01, -151.8, -163.6, None, None, 1.03, "无色有毒气体，遇空气迅速氧化为二氧化氮", False, None),
    "臭氧": ("10028-15-6", 48.00, -111.9, -192.5, None, None, 1.66, "淡蓝色腥臭味强氧化刺激性气体，微溶于水", False, None),
    "磷化氢": ("7803-51-2", 34.00, -87.7, -133.8, None, 3460.0, 1.17, "无色蒜臭味剧毒自燃气体，微溶于水", True, 1.8),
    "砷化氢": ("7784-42-1", 77.95, -62.5, -116.9, None, 1500.0, 2.69, "无色大蒜味剧毒溶血性气体，微溶于水", True, 5.1),
    "氰化氢": ("74-90-8", 27.03, 25.6, -13.4, -17.8, 82.7, 0.93, "无色苦杏仁味剧毒易燃低沸点液体/气体，与水混溶", True, 5.6),
    # 86-100: 新能源/氟化工/树脂固体与粉体/燃料气体
    "六氟磷酸锂": ("21324-40-3", 151.91, None, 200.0, None, 0.0, None, "白色结晶粉末，遇水或潮气迅速分解放出剧毒氟化氢气体", False, None),
    "五氯化磷": ("10026-13-8", 208.24, 166.8, 160.5, None, 0.002, 7.18, "淡黄色发烟结晶固体，遇水剧烈水解放出大量氯化氢", False, None),
    "碳酸钙": ("471-34-1", 100.09, None, 825.0, None, 0.0, None, "白色微细无机粉体，难溶于水，拆袋投料易扬尘", False, None),
    "滑石粉": ("14807-96-6", 379.27, None, 1500.0, None, 0.0, None, "白色滑腻无机硅酸盐粉体，不溶于水，长期吸入可致滑石尘肺", False, None),
    "二氧化硅": ("14808-60-7", 60.08, 2230.0, 1710.0, None, 0.0, None, "白色无定形或结晶粉体（游离SiO2≥10%为矽尘），不溶于水", False, None),
    "二聚环戊二烯": ("77-73-6", 132.20, 170.0, 32.5, 32.0, 0.19, 4.56, "无色结晶固体或液体，不溶于水，有樟脑样气味", True, 0.8),
    "对苯二甲酸": ("100-21-0", 166.13, None, 300.0, 260.0, 0.0, None, "白色结晶性粉末，不溶于水，投料易产生粉尘", False, None),
    "间苯二甲酸": ("121-91-5", 166.13, None, 345.0, None, 0.0, None, "白色结晶粉末，微溶于水，投料易扬尘", False, None),
    "己二酸": ("124-04-9", 146.14, 337.5, 152.1, 196.0, 0.0, None, "白色结晶粉末，微溶于冷水，拆袋投料易扬尘", False, None),
    "富马酸": ("110-17-8", 116.07, 290.0, 287.0, 230.0, 0.0, None, "白色结晶粉末，微溶于水，刺激眼黏膜", False, None),
    "氧化钙": ("1305-78-8", 56.08, 2850.0, 2572.0, None, 0.0, None, "白色碱性粉体/块状固体，遇水放热生成强碱氢氧化钙", False, None),
    "炭黑": ("1333-86-4", 12.01, None, 3550.0, None, 0.0, None, "黑色极细微粉体，不溶于水，极易扬尘", False, None),
    "二氧化钛": ("13463-67-7", 79.87, 2972.0, 1843.0, None, 0.0, None, "白色微细无机粉体，不溶于水，投料易扬尘", False, None),
    "甲烷": ("74-82-8", 16.04, -161.5, -182.5, -188.0, None, 0.55, "常温无色无味易燃气体（天然气主组分），比空气轻", True, 5.0),
    "氢气": ("1333-74-0", 2.02, -252.9, -259.2, None, None, 0.07, "常温无色极易燃气体，密度极轻，易在屋顶聚集", True, 4.0),
    "聚醚多元醇": ("25322-69-4", None, 287.0, -30.0, 200.0, 0.001, None, "无色至微黄色黏稠液体，难挥发，热态搅拌易形成微细气溶胶", False, None),
    # 101-115: 非晶态白炭黑、水解释酸卤化物、有机金属盐/阻聚剂/铬镍及惰性窒息气体
    "二氧化硅(非晶态)/白炭黑": ("112926-00-8", 60.08, 2230.0, 1710.0, None, 0.0, None, "白色无定形微细粉体（沉淀/气相白炭黑，非晶态SiO2），不溶于水，拆袋投料易扬尘", False, None),
    "三氯氧磷": ("10025-87-3", 153.33, 105.8, 1.2, None, 3.73, 5.29, "无色至微黄色发烟强腐蚀液体，遇水或潮气剧烈水解生成磷酸与氯化氢酸雾", False, None),
    "五氟化磷": ("7647-19-0", 125.97, -84.6, -93.8, None, 1000.0, 4.34, "常温无色剧烈发烟刺激性有毒气体，遇潮气迅速水解放出剧毒氟化氢气体", False, None),
    "氟化锂": ("7789-24-4", 25.94, 1676.0, 848.0, None, 0.0, None, "白色结晶性粉末，微溶于水，遇强酸反应生成氟化氢，拆袋投料易扬尘", False, None),
    "氯化亚砜": ("7719-09-7", 118.97, 74.6, -104.5, None, 12.9, 4.10, "无色至淡黄色发烟强腐蚀液体，遇水剧烈分解放出二氧化硫和氯化氢气体", False, None),
    "氯硅烷": ("10025-78-2", 135.45, 31.8, -126.5, -28.0, 66.7, 4.67, "无色极易挥发发烟易燃液体（以三氯氢硅计），遇水剧烈水解放出氯化氢", True, 1.2),
    "偏苯三酸酐": ("552-30-7", 192.13, 390.0, 165.0, 227.0, 0.00001, 6.63, "白色片状结晶固体，遇热水解，粉尘及热态蒸气具强呼吸道致敏性", False, None),
    "氢醌": ("123-31-9", 110.11, 287.0, 172.0, 165.0, 0.00002, 3.80, "白色针状结晶固体（对苯二酚），溶于水，粉尘对眼角膜与皮肤具刺激损害", False, None),
    "钴及其化合物": ("7440-48-4", 58.93, 2927.0, 1495.0, None, 0.0, None, "金属微粒或有机/无机钴盐（如异辛酸钴助剂），具显著呼吸与皮肤致敏性", False, None),
    "三氧化二锑": ("1309-64-4", 291.52, 1425.0, 656.0, None, 0.0, None, "白色微细结晶粉末，难溶于水，投料配比易产生粉尘", False, None),
    "三氧化铬": ("1333-82-0", 99.99, 250.0, 197.0, None, 0.0, None, "暗红色潮解性强氧化腐蚀结晶（铬酸酐），溶于水生成铬酸，确认人类致癌物", False, None),
    "镍及其无机化合物": ("7440-02-0", 58.69, 2730.0, 1455.0, None, 0.0, None, "银白色金属或无机镍化合物粉尘/烟尘，不溶于水，致敏及确认人类致癌物", False, None),
    "硝基苯": ("98-95-3", 123.11, 210.9, 5.7, 88.0, 0.02, 4.25, "淡黄色油状液体，难溶于水，高毒极易经皮吸收致高铁血红蛋白血症", True, 1.8),
    "氮气": ("7727-37-9", 28.01, -195.8, -210.0, None, None, 0.97, "常温无色无味惰性永久气体，高浓度置换空气导致单纯性缺氧窒息", False, None),
    "氩气": ("7440-37-1", 39.95, -185.9, -189.4, None, None, 1.38, "常温无色无味惰性永久气体，比空气重，受限空间积聚可致单纯性缺氧窒息", False, None),
}

PHYSICOCHEMICAL_DB: dict[str, ChemPhysProfile] = {
    name: ChemPhysProfile(
        canonical_name=name,
        cas=spec[0],
        mw=spec[1],
        bp_c=spec[2],
        mp_c=spec[3],
        fp_c=spec[4],
        vp_kpa_20c=spec[5],
        rel_vapor_density=spec[6],
        solubility_and_state=spec[7],
        is_combustible_gas_or_vapor=spec[8],
        lel_pct=spec[9],
    )
    for name, spec in _RAW_PHYSICOCHEMICAL_SPECS.items()
}

# 别名映射表（均经 normalize_chem_name 标准化后检索）
_PHYS_ALIASES: dict[str, str] = {
    "顺酐": "马来酸酐",
    "顺丁烯二酸酐": "马来酸酐",
    "苯酐": "邻苯二甲酸酐",
    "二乙二醇": "二甘醇",
    "1,2-丙二醇": "丙二醇",
    "二甲苯(全部异构体)": "二甲苯",
    "邻二甲苯": "二甲苯",
    "间二甲苯": "二甲苯",
    "对二甲苯": "二甲苯",
    "丁酮": "甲乙酮",
    "2-丁酮": "甲乙酮",
    "mek": "甲乙酮",
    "mibk": "甲基异丁基甲酮",
    "氯仿": "三氯甲烷",
    "dmf": "N,N-二甲基甲酰胺",
    "二甲基甲酰胺": "N,N-二甲基甲酰胺",
    "dmac": "N,N-二甲基乙酰胺",
    "二甲基乙酰胺": "N,N-二甲基乙酰胺",
    "nmp": "N-甲基吡咯烷酮",
    "清洗剂(nmp)": "N-甲基吡咯烷酮",
    "mdi": "二苯基甲烷二异氰酸酯",
    "异氰酸酯": "二苯基甲烷二异氰酸酯",
    "异氰酸酯类": "二苯基甲烷二异氰酸酯",
    "tdi": "甲苯二异氰酸酯",
    "hdi": "六亚甲基二异氰酸酯",
    "氢氟酸": "氟化氢",
    "无水氟化氢": "氟化氢",
    "氟化氢(无水)": "氟化氢",
    "氟化氢(按f计)": "氟化氢",
    "盐酸": "氯化氢",
    "氯化氢及盐酸": "氯化氢",
    "硫酸及三氧化硫": "硫酸",
    "三氧化硫": "硫酸",
    "氨水": "氨",
    "液氨": "氨",
    "氮氧化物": "二氧化氮",
    "氮氧化物(一氧化氮和二氧化氮)": "二氧化氮",
    "nox": "二氧化氮",
    "矽尘": "二氧化硅",
    "石英": "二氧化硅",
    "沉淀二氧化硅": "二氧化硅(非晶态)/白炭黑",
    "沉淀sio2(白炭黑)": "二氧化硅(非晶态)/白炭黑",
    "沉淀sio2": "二氧化硅(非晶态)/白炭黑",
    "二氧化硅(非晶态)/白炭黑": "二氧化硅(非晶态)/白炭黑",
    "白炭黑": "二氧化硅(非晶态)/白炭黑",
    "白炭黑粉尘": "二氧化硅(非晶态)/白炭黑",
    "气相二氧化硅": "二氧化硅(非晶态)/白炭黑",
    "无定形二氧化硅": "二氧化硅(非晶态)/白炭黑",
    "对苯二酚": "氢醌",
    "氢醌(对苯二酚)": "氢醌",
    "1,4-苯二酚": "氢醌",
    "异辛酸钴": "钴及其化合物",
    "2-乙基己酸钴": "钴及其化合物",
    "环烷酸钴": "钴及其化合物",
    "辛酸钴": "钴及其化合物",
    "钴及其化合物(按co计)": "钴及其化合物",
    "锑及其化合物": "三氧化二锑",
    "锑及其化合物(按sb计)": "三氧化二锑",
    "六价铬": "三氧化铬",
    "六价铬化合物": "三氧化铬",
    "三氧化铬、铬酸盐、重铬酸盐(按cr计)": "三氧化铬",
    "金属镍": "镍及其无机化合物",
    "镍": "镍及其无机化合物",
    "镍及其无机化合物(按ni计)": "镍及其无机化合物",
    "三氯氢硅": "氯硅烷",
    "四氯化硅": "氯硅烷",
    "二氯亚砜": "氯化亚砜",
    "亚硫酰氯": "氯化亚砜",
    "氧氯化磷": "三氯氧磷",
    "磷酰氯": "三氯氧磷",
    "聚丙二醇": "聚醚多元醇",
    "生石灰": "氧化钙",
    "片碱": "氢氧化钠",
    "液碱": "氢氧化钠",
    "烧碱": "氢氧化钠",
    "苛性钾": "氢氧化钾",
    "冰醋酸": "乙酸",
    "醋酸": "乙酸",
    "双氧水": "过氧化氢",
    "天然气": "甲烷",
    "沼气": "甲烷",
    "dmc": "碳酸二甲酯",
    "ec": "碳酸乙烯酯",
    "emc": "碳酸甲乙酯",
    "dec": "碳酸二乙酯",
    "pta": "对苯二甲酸",
    "反丁烯二酸": "富马酸",
    "钛白粉": "二氧化钛",
    "丁二烯": "1,3-丁二烯",
    "二氯乙烷": "1,2-二氯乙烷",
    "三氯甲烷(氯仿)": "三氯甲烷",
    "甲乙酮过氧化物": "过氧化甲乙酮",
    "过氧化二苯甲酰": "过氧化苯甲酰",
    "三氟化硼": "氟化氢",
}

_NORM_PHYS_INDEX: dict[str, ChemPhysProfile] = {}
_CAS_PHYS_INDEX: dict[str, ChemPhysProfile] = {}
for _cname, _prof in PHYSICOCHEMICAL_DB.items():
    _NORM_PHYS_INDEX[normalize_chem_name(_cname)] = _prof
    _NORM_PHYS_INDEX[extract_core_chem_name(_cname)] = _prof
    if _prof.cas:
        _CAS_PHYS_INDEX[normalize_cas(_prof.cas)] = _prof
for _alias, _target in _PHYS_ALIASES.items():
    if _target in PHYSICOCHEMICAL_DB:
        _NORM_PHYS_INDEX[normalize_chem_name(_alias)] = PHYSICOCHEMICAL_DB[_target]


def lookup_physicochemical(name: str, cas: str | None = None) -> ChemPhysProfile | None:
    """确定性检索内置 100 种工业化学品理化常数库（支持规范名、去括号核心名、别名与 CAS 号）。"""
    # 氮氧化物优先映射至主要毒性组分二氧化氮（避免因 KB 中 NO 的 CAS 抢先命中一氧化氮）
    if name and "氮氧化物" in name:
        return PHYSICOCHEMICAL_DB["二氧化氮"]

    if cas:
        ncas = normalize_cas(cas)
        if ncas and ncas in _CAS_PHYS_INDEX:
            return _CAS_PHYS_INDEX[ncas]

    if not name or not name.strip():
        return None

    cleaned = _strip_dust_fraction_suffix(re.sub(r"\s+", "", name.strip()))
    # 剥离浓度前缀如 "30%盐酸"、"98%硫酸" 及末尾表注小写脚注字母
    cleaned_no_pct = re.sub(r"^\d+(?:\.\d+)?%\s*", "", cleaned).strip()
    cleaned_no_fn = re.sub(r"(?<=[\u4e00-\u9fa5])[a-z]$", "", cleaned_no_pct).strip()

    for cand in (cleaned, cleaned_no_pct, cleaned_no_fn):
        norm = normalize_chem_name(cand)
        if norm in _NORM_PHYS_INDEX:
            return _NORM_PHYS_INDEX[norm]
        core = extract_core_chem_name(cand)
        if core in _NORM_PHYS_INDEX:
            return _NORM_PHYS_INDEX[core]
        # 提取括号内的缩写如 "清洗剂（NMP）" -> "nmp"
        for paren_m in re.findall(r"\(([^()]+)\)", norm):
            if paren_m in _NORM_PHYS_INDEX:
                return _NORM_PHYS_INDEX[paren_m]
    return None


_INORGANIC_GAS_OR_ACID_NAMES: tuple[str, ...] = (
    "氟化氢", "氢氟酸", "氯化氢", "盐酸", "硫酸", "三氧化硫", "硝酸", "磷酸",
    "二氧化硫", "氮氧化物", "二氧化氮", "一氧化氮", "氢溴酸", "臭氧",
    "氨", "硫化氢", "一氧化碳", "二氧化碳", "氯气", "磷化氢", "砷化氢", "氰化氢", "光气",
    "三氯氧磷", "五氯化磷", "五氟化磷", "氯化亚砜", "氯硅烷", "氮气", "氩气",
)

_PERMANENT_GAS_NAMES: frozenset[str] = frozenset({"一氧化碳", "一氧化氮", "甲烷", "氢气", "臭氧", "氮气", "氩气"})


def _is_inorganic_chemical(name: str, prof: ChemPhysProfile | None = None) -> bool:
    blob = re.sub(r"\s+", "", f"{name} {prof.canonical_name if prof else ''}")
    return any(tok in blob for tok in _INORGANIC_GAS_OR_ACID_NAMES)


def _fmt_opt_num(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "—"
    if abs(val) >= 100:
        return f"{val:.1f}"
    if abs(val) < 0.01 and val != 0:
        return f"{val:.4g}"
    s = f"{val:.{decimals}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def _classify_dispersion_feature(
    prof: ChemPhysProfile | None,
    mat: MaterialItem | None,
    category: str = "",
    display_name: str = "",
    suppress_gas_alarm_mandate: bool = False,
) -> str:
    mp = prof.mp_c if prof is not None else None
    bp = (mat.boiling_point_c if mat and mat.boiling_point_c is not None else None)
    if bp is None and prof is not None:
        bp = prof.bp_c
    vp = prof.vp_kpa_20c if prof is not None else None
    state = mat.physical_state if mat else PhysicalState.UNKNOWN
    name_blob = f"{display_name} {prof.canonical_name if prof else ''}"

    if category == "粉尘" or state == PhysicalState.SOLID_POWDER:
        return "固态粉体（拆袋/投料/筛分/包装易产生生产性粉尘，需密闭负压抽风除尘）"

    # 氯化氢气体与盐酸水溶液区分标注
    if "氯化氢" in name_blob or "盐酸" in name_blob:
        return "常温气体（无水氯化氢，沸点-85.1℃）/发烟强酸性水溶液（工业盐酸敞口易挥发氯化氢酸雾，须全密闭负压及电化学报警联锁）"

    # 1. 常温物态判定先看熔点 mp_c：mp_c > 25℃ 必判为常温固态，绝不判成“高沸点液体”
    if mp is not None and mp > 25.0:
        if prof and ("熔融" in prof.solubility_and_state or "升华" in prof.solubility_and_state):
            return f"常温固态（熔点 {mp:g}℃>25℃）/热态易挥发升华（拆袋防尘、加热熔融态防热蒸气逸散）"
        return f"常温固态（熔点 {mp:g}℃>25℃，常温蒸气逸散极弱，投料破碎/配液环节防扬尘、碱雾或热解烟气）"

    # 2. 常温气体：bp_c < 20℃ 或显式气态或 20℃饱和蒸气压 >= 100 kPa
    if state == PhysicalState.GAS or (bp is not None and bp < 20.0) or (vp is not None and vp >= 100.0):
        if suppress_gas_alarm_mandate:
            return "常温气态单体（本工程仅于低温物理热熔挤出环节微量残单逸散，无游离气瓶/储罐大宗释放源，依 GBZ/T 223—2009 不强制设固定式报警联锁，采用局部负压集气与活性炭净化管控）"
        return "常温气体/极低沸点易逸散（极易扩散积聚，须全密闭负压及固定式报警联锁）"

    # 3. 严格按 GB 2890—2022 沸点 65℃ 红线区分低沸点有机液体（禁配普通A型）vs 高挥发但沸点>65℃液体（可用A型）
    if bp is not None and bp <= 65.0:
        if _is_inorganic_chemical(display_name, prof):
            return f"低沸点易挥发无机液体（沸点 {bp:g}℃≤65℃，须局部强排风并按无机气体属性选配专用滤件）"
        return f"高挥发性低沸点有机液体（沸点 {bp:g}℃≤65℃，易形成高浓度蒸气，局部强排风且呼吸滤件禁配普通A型，须选AX型或供气式）"

    if (bp is not None and bp > 65.0) and (vp is not None and vp >= 10.0):
        return f"高挥发性液体（沸点 {bp:g}℃>65℃，易挥发逸散，须局部强排风并选配A型有机气体滤毒盒）"

    if (bp is not None and bp <= 150.0) or (vp is not None and vp >= 0.5):
        return "中等挥发性液体（投料/灌装/取样/敞口环节易挥发逸散，需设局部排风罩）"

    if state == PhysicalState.SOLID_BULK or (bp is None and (vp is None or vp == 0.0)):
        return "常温固态块状/颗粒或难挥发物（常温蒸气逸散极弱，投料破碎/热加工环节防扬尘或热解烟气）"

    return "低挥发性高沸点液体（常温逸散较弱，高温反应/喷雾/敞口操作需防热蒸气或气溶胶）"


# =====================================================================
# 1. 理化与挥发性特征查表引擎
# =====================================================================

def build_physicochemical_table_rows(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
) -> list[list[str]]:
    """融合内置 100 种工业化学品理化常数库与 MaterialItem 字段，输出 9 列理化与挥发性特征校核表。

    列序：`[序号, 物质名称, CAS号, 分子量, 沸点(℃), 闪点(℃), 20℃饱和蒸气压(kPa), 相对蒸气密度(空气=1), 挥发/扬尘逸散特征判定]`。
    """
    low_temp_polymer = is_low_temp_solid_polymer_extrusion(graph)
    mat_by_norm: dict[str, MaterialItem] = {}
    sorted_mats = sorted(graph.materials, key=lambda m: _annual_usage_to_tons(m.annual_usage), reverse=True)
    for m in sorted_mats:
        for key_raw in [m.name, *m.canonical_chemical_names]:
            nk = normalize_chem_name(key_raw)
            ck = extract_core_chem_name(key_raw)
            if nk and nk not in mat_by_norm:
                mat_by_norm[nk] = m
            if ck and ck not in mat_by_norm:
                mat_by_norm[ck] = m
            p = lookup_physicochemical(key_raw, m.cas_numbers[0] if m.cas_numbers else None)
            if p is not None:
                pk = normalize_chem_name(p.canonical_name)
                if pk not in mat_by_norm:
                    mat_by_norm[pk] = m

    rows: list[list[str]] = []
    seen_keys: set[str] = set()

    def _append_entry(
        display_name: str,
        prof: ChemPhysProfile | None,
        mat: MaterialItem | None,
        category: str,
        cas_hint: str | None = None,
    ) -> None:
        dedup_k = normalize_chem_name(prof.canonical_name if prof else display_name)
        if not dedup_k or dedup_k in seen_keys:
            return
        seen_keys.add(dedup_k)

        cas_val = (
            (prof.cas if prof and prof.cas else None)
            or (cas_hint if cas_hint else None)
            or (mat.cas_numbers[0] if mat and mat.cas_numbers else None)
            or "—"
        )
        if "氮氧化物" in display_name:
            cas_val = "10102-44-0（按NO2计）"
        elif "白炭黑" in display_name or "非晶态" in display_name:
            cas_val = "112926-00-8"
        mw_val = prof.mw if prof else None
        bp_val = (mat.boiling_point_c if mat and mat.boiling_point_c is not None else None)
        if bp_val is None and prof:
            bp_val = prof.bp_c
        fp_val = (mat.flash_point_c if mat and mat.flash_point_c is not None else None)
        if fp_val is None and prof:
            fp_val = prof.fp_c
        vp_val = prof.vp_kpa_20c if prof else None
        rvd_val = prof.rel_vapor_density if prof else None
        if rvd_val is None and mw_val is not None and bp_val is not None and bp_val <= 350.0:
            rvd_val = round(mw_val / 29.0, 2)

        disp_feature = _classify_dispersion_feature(
            prof,
            mat,
            category,
            display_name=display_name,
            suppress_gas_alarm_mandate=low_temp_polymer,
        )
        if mat and mat.volatility_note and mat.volatility_note.strip():
            raw_vnote = re.sub(r"\s+", " ", mat.volatility_note).strip()
            if not re.search(r"(?:技改前|增减\s*[+\-]?\d|t/a\s*→)", raw_vnote):
                clipped_vnote = _clip_clean_clause(raw_vnote, 56)
                if clipped_vnote:
                    disp_feature = f"{disp_feature}（理化说明：{clipped_vnote}）"

        is_perm_gas = bool(
            vp_val is None
            and (
                (prof and prof.canonical_name in _PERMANENT_GAS_NAMES)
                or (bp_val is not None and bp_val < -100.0)
            )
        )
        is_hcl_aqueous = ("氯化氢" in display_name or "盐酸" in display_name)
        bp_disp = (
            f"{_fmt_opt_num(bp_val, 1)}（无水HCl；30%盐酸约90℃）"
            if (is_hcl_aqueous and bp_val is not None)
            else _fmt_opt_num(bp_val, 1)
        )
        if is_perm_gas:
            vp_disp = "—（常温永久气体）"
        elif is_hcl_aqueous and vp_val is not None:
            vp_disp = f"{_fmt_opt_num(vp_val, 3)}（无水HCl；盐酸水溶液随浓度变化）"
        else:
            vp_disp = _fmt_opt_num(vp_val, 3)

        rows.append(
            [
                str(len(rows) + 1),
                display_name,
                cas_val,
                _fmt_opt_num(mw_val, 2),
                bp_disp,
                _fmt_opt_num(fp_val, 1) if fp_val is not None else "无闪点/不适用",
                vp_disp,
                _fmt_opt_num(rvd_val, 2),
                disp_feature,
            ]
        )

    # 优先收录重点化学/粉尘危害因素
    chem_dust_hz = [
        h for h in hazards
        if h.category != "物理因素" and not any(pf in h.canonical_name for pf in PHYSICAL_FACTORS_CANONICAL)
    ]
    focus_first = [h for h in chem_dust_hz if h.is_focus_hazard] + [h for h in chem_dust_hz if not h.is_focus_hazard]
    for hz in focus_first:
        if len(rows) >= 25:
            break
        prof = lookup_physicochemical(hz.canonical_name, hz.cas) or lookup_physicochemical(hz.raw_name, hz.cas)
        mat = (
            mat_by_norm.get(normalize_chem_name(hz.canonical_name))
            or mat_by_norm.get(extract_core_chem_name(hz.canonical_name))
            or (mat_by_norm.get(normalize_chem_name(prof.canonical_name)) if prof else None)
        )
        if prof is None and mat is None:
            continue
        _append_entry(hz.canonical_name, prof, mat, hz.category, cas_hint=hz.cas)

    # 补充高用量原辅材料（尤其针对无化学 OEL 列表的新建项目，补充高挥发或重点溶剂/酸酐单体）
    for mat in sorted_mats:
        if len(rows) >= 30:
            break
        prof = lookup_physicochemical(mat.name, mat.cas_numbers[0] if mat.cas_numbers else None)
        if prof is None and mat.canonical_chemical_names:
            for cn in mat.canonical_chemical_names:
                prof = lookup_physicochemical(cn, mat.cas_numbers[0] if mat.cas_numbers else None)
                if prof is not None:
                    break
        has_own_phys = any(
            x is not None for x in (mat.boiling_point_c, mat.flash_point_c)
        ) or bool(mat.cas_numbers)
        if prof is not None or has_own_phys:
            disp_name = prof.canonical_name if prof else mat.name
            cat = "粉尘" if mat.physical_state == PhysicalState.SOLID_POWDER else "化学有害因素"
            _append_entry(disp_name, prof, mat, cat)

    return rows


# =====================================================================
# 2. 有毒/可燃气体检测报警仪设置与阈值定量校核（GBZ/T 223 & GB/T 50493）
# =====================================================================

def _chemical_excursion_mult(twa_val: float) -> float:
    if twa_val < 1.0:
        return 3.0
    if twa_val < 10.0:
        return 2.5
    if twa_val < 100.0:
        return 2.0
    return 1.5


def _parse_first_float(text: str | None) -> float | None:
    if not text or text == "—":
        return None
    m = re.search(r"\d+(?:\.\d+)?", text)
    return float(m.group(0)) if m else None


_ELECTROCHEMICAL_INORGANIC_TOXIC_GASES: tuple[str, ...] = (
    "氟化氢", "氢氟酸", "氯化氢", "盐酸", "氨", "硫化氢", "一氧化碳",
    "氯气", "氮氧化物", "二氧化氮", "一氧化氮", "二氧化硫", "氰化氢",
    "磷化氢", "砷化氢", "光气", "臭氧",
)

_GAS_DETECTOR_OEL_ALIASES: dict[str, str] = {
    "氯化氢": "氯化氢及盐酸",
    "盐酸": "氯化氢及盐酸",
    "氢氟酸": "氟化氢",
    "无水氟化氢": "氟化氢",
    "氮氧化物": "二氧化氮",
    "硫酸": "硫酸及三氧化硫",
}

_SOLID_NO_GAS_DETECTOR_KEYWORDS: tuple[str, ...] = (
    "粉尘", "烟尘", "矽尘", "炭黑", "白炭黑", "滑石粉", "碳酸钙", "二氧化硅",
    "锑及其化合物", "三氧化二锑", "锰及其无机化合物", "锰烟",
    "氟及其化合物（不含氟化氢）", "氟及其化合物(不含氟化氢)", "不含氟化氢", "氟化物", "氟化锂",
    "氢氧化钠", "氢氧化钾", "氧化钙",
    "三氧化铬", "六价铬", "铬酸盐", "重铬酸盐",
    "金属镍", "镍化合物", "镍及其无机化合物", "钴及其化合物", "氢醌", "对苯二酚",
    "六氟磷酸锂", "五氯化磷",
    "二苯基甲烷二异氰酸酯", "邻苯二甲酸酐", "偏苯三酸酐", "四氢邻苯二甲酸酐", "六氢邻苯二甲酸酐",
    "对苯二甲酸", "间苯二甲酸", "己二酸", "富马酸", "双酚A", "二氧化钛",
    "过氧化苯甲酰", "聚醚多元醇",
)

_SIMPLE_INERT_ASPHYXIANTS_NO_TOXIC_DETECTOR: tuple[str, ...] = (
    "二氧化碳", "氮气", "氩气", "氦气",
)

_NON_GAS_ALARM_EXCLUDE_TOKENS: tuple[str, ...] = (
    "火灾", "感烟", "感温", "手动报警", "广播", "扬声器", "噪声检测", "显示盘", "气象仪",
)


def is_non_volatile_solid_for_gas_detector(
    name: str,
    category: str = "",
    prof: ChemPhysProfile | None = None,
) -> bool:
    """铁律 A：粉尘、金属烟、固态非挥发无机盐/碱或 mp_c > 35 且 vp_kpa_20c < 0.01 的低挥发固体禁配固定式气体探测器。"""
    if category == "粉尘":
        return True
    blob = re.sub(r"\s+", "", f"{name} {prof.canonical_name if prof else ''}")
    if any(tok in blob for tok in _SOLID_NO_GAS_DETECTOR_KEYWORDS):
        if "氟化氢" in blob and "不含氟化氢" not in blob:
            return False
        return True
    if (
        prof is not None
        and prof.mp_c is not None
        and prof.mp_c > 35.0
        and prof.vp_kpa_20c is not None
        and prof.vp_kpa_20c < 0.01
    ):
        return True
    return False


def _is_electrochemical_inorganic_gas(name: str, prof: ChemPhysProfile | None = None) -> bool:
    blob = re.sub(r"\s+", "", f"{name} {prof.canonical_name if prof else ''}")
    return any(tok in blob for tok in _ELECTROCHEMICAL_INORGANIC_TOXIC_GASES)


def _compute_gbzt223_thresholds(
    factor_name: str,
    hz: EvaluatedHazardFactor | None,
    prof: ChemPhysProfile | None,
    kb: StandardsRepository | None,
) -> tuple[str, str, str]:
    """按 GBZ/T 223—2009 与 GB/T 50493—2019 计算 (探测器类别, 预报值, 警报值)。"""
    # 铁律 B：环境氧气探测器严禁按有毒气体/PID 处理
    if factor_name in ("氧气（O2）", "氧气", "氧含量", "O2") or any(k in factor_name for k in ("氧气", "氧含量", "氧浓度", "测氧")):
        return (
            "环境氧气探测器（电化学测氧传感器）",
            "欠氧报警值：19.5% VOL（GB/T 50493—2019 §5.5.3）",
            "欠氧报警值：19.5% VOL（过氧报警值：23.5% VOL，联锁事故通风）",
        )

    mac_val: float | None = None
    stel_val: float | None = None
    twa_val: float | None = None
    unit = "mg/m³"

    if kb is not None:
        oels = kb.lookup_oel(factor_name)
        if not oels and factor_name in _GAS_DETECTOR_OEL_ALIASES:
            oels = kb.lookup_oel(_GAS_DETECTOR_OEL_ALIASES[factor_name])
        if not oels and prof is not None:
            oels = kb.lookup_oel(prof.canonical_name)
            if not oels and prof.canonical_name in _GAS_DETECTOR_OEL_ALIASES:
                oels = kb.lookup_oel(_GAS_DETECTOR_OEL_ALIASES[prof.canonical_name])
        for o in oels:
            ot = (o.oel_type or "").upper()
            if o.value_num is None:
                continue
            if "MAC" in ot and mac_val is None:
                mac_val = o.value_num
                unit = o.unit or unit
            elif "STEL" in ot and stel_val is None:
                stel_val = o.value_num
                unit = o.unit or unit
            elif "TWA" in ot and twa_val is None:
                twa_val = o.value_num
                unit = o.unit or unit

    if hz is not None:
        if mac_val is None:
            mac_val = _parse_first_float(hz.mac_str)
        if stel_val is None:
            stel_val = _parse_first_float(hz.pcstel_str)
        if twa_val is None:
            twa_val = _parse_first_float(hz.pctwa_str)
        if hz.primary_limit_unit:
            unit = hz.primary_limit_unit

    is_comb = bool(prof and prof.is_combustible_gas_or_vapor)
    is_inorg_ec = _is_electrochemical_inorganic_gas(factor_name, prof)

    def _toxic_det_label() -> str:
        if is_inorg_ec:
            return (
                "有毒气体探测器（电化学有毒气体传感器，兼防爆可燃监测）"
                if is_comb
                else "有毒气体探测器（电化学有毒气体传感器）"
            )
        return "有毒气体探测器（兼防爆可燃监测）" if is_comb else "有毒气体探测器"

    if mac_val is not None and mac_val > 0:
        pre = round(0.5 * mac_val, 3)
        hi = round(mac_val, 3)
        return (
            _toxic_det_label(),
            f"{pre:g} {unit}（1/2 MAC）",
            f"{hi:g} {unit}（100% MAC）",
        )

    if stel_val is not None and stel_val > 0:
        pre = round(0.5 * stel_val, 3)
        hi = round(stel_val, 3)
        return (
            _toxic_det_label(),
            f"{pre:g} {unit}（1/2 PC-STEL）",
            f"{hi:g} {unit}（100% PC-STEL）",
        )

    if twa_val is not None and twa_val > 0:
        pe = _chemical_excursion_mult(twa_val)
        short_lim = round(twa_val * pe, 3)
        pre = round(0.5 * short_lim, 3)
        return (
            _toxic_det_label(),
            f"{pre:g} {unit}（1/2 峰接触浓度 PE={pe:g}×PC-TWA）",
            f"{short_lim:g} {unit}（峰接触浓度 PE={pe:g}×PC-TWA）",
        )

    # 无中国有毒 OEL 时按可燃气体 GB/T 50493 设定 LEL 报警阈值
    if is_comb or any(k in factor_name for k in ("可燃", "甲烷", "天然气", "氢气", "液化气", "溶剂")):
        lel_note = f"（LEL={prof.lel_pct:g}%）" if prof and prof.lel_pct else ""
        return (
            "可燃气体探测器",
            f"≤25% LEL{lel_note}",
            "≤50% LEL（二级高报联锁）",
        )

    if is_inorg_ec:
        return (
            "有毒气体探测器（电化学有毒气体传感器）",
            "1/2 参考短时接触限值（待按SDS核定）",
            "100% 参考短时接触限值（联锁排风）",
        )

    return (
        "有毒气体探测器（按介质选配电化学/红外/PID传感器）",
        "1/2 参考短时接触限值（待按SDS核定）",
        "100% 参考短时接触限值（联锁排风）",
    )


def _clip_clean_clause(text: str | None, max_len: int = 36) -> str:
    if not text:
        return ""
    s = re.sub(r"\s+", " ", text).strip()
    if len(s) > max_len:
        cut = s[:max_len]
        chosen = cut
        for sep in ("。", "；", "，", "、", ";", ","):
            idx = cut.rfind(sep)
            if idx >= 8:
                chosen = cut[:idx]
                break
        s = chosen.strip(" ，,；;、")
    for _ in range(3):
        cn_open = s.rfind("（") if s.count("（") > s.count("）") else -1
        en_open = s.rfind("(") if s.count("(") > s.count(")") else -1
        cut_at = max(cn_open, en_open)
        if cut_at >= 4:
            s = s[:cut_at].strip(" ，,；;、")
        else:
            break
    return s


def _evaluate_existing_alarm_setpoint(
    spec: str | None,
    med_disp: str,
    hz: EvaluatedHazardFactor | None,
    prof: ChemPhysProfile | None,
    kb: StandardsRepository | None,
) -> tuple[bool, str | None]:
    """核对现状已配报警仪设定值是否超出 GBZ/T 223 法定上限（MAC / PC-STEL / 2×PC-TWA）。"""
    if not spec or "氧气" in med_disp or "可燃" in med_disp:
        return True, None
    matches = list(re.finditer(r"(\d+(?:\.\d+)?)\s*(ppm|mg/m[³3])", spec, re.IGNORECASE))
    if not matches:
        return True, None

    mac_v = _parse_first_float(hz.mac_str) if hz else None
    stel_v = _parse_first_float(hz.pcstel_str) if hz else None
    twa_v = _parse_first_float(hz.pctwa_str) if hz else None
    if kb is not None and (mac_v is None and stel_v is None and twa_v is None):
        for o in kb.lookup_oel(med_disp):
            ot = (o.oel_type or "").upper()
            if o.value_num is None:
                continue
            if "MAC" in ot and mac_v is None:
                mac_v = o.value_num
            elif "STEL" in ot and stel_v is None:
                stel_v = o.value_num
            elif "TWA" in ot and twa_v is None:
                twa_v = o.value_num

    limit_mg: float | None = None
    limit_label = ""
    if mac_v and mac_v > 0:
        limit_mg, limit_label = mac_v, f"MAC({mac_v:g} mg/m³)"
    elif stel_v and stel_v > 0:
        limit_mg, limit_label = stel_v, f"PC-STEL({stel_v:g} mg/m³)"
    elif twa_v and twa_v > 0:
        limit_mg, limit_label = 2.0 * twa_v, f"2×PC-TWA({2.0 * twa_v:g} mg/m³)"
    if limit_mg is None:
        return True, None

    max_mg = 0.0
    max_raw = ""
    for m in matches:
        val = float(m.group(1))
        unit = m.group(2).lower()
        if unit == "ppm":
            if prof is None or not prof.mw:
                continue
            val_mg = val * float(prof.mw) / 24.45
        else:
            val_mg = val
        if val_mg > max_mg:
            max_mg = val_mg
            max_raw = m.group(0)

    if max_mg > limit_mg * 1.05:
        return (
            False,
            f"原报警设定值 {max_raw}（折合 {max_mg:.1f} mg/m³）超出 GBZ/T 223 上限 {limit_label}",
        )
    return True, None


def _mounting_height_and_radius_rule(
    prof: ChemPhysProfile | None,
    is_combustible_only: bool,
    *,
    is_oxygen: bool = False,
) -> str:
    if is_oxygen:
        return "距地坪 1.5~2.0 m（作业人员呼吸带高度）；覆盖惰气/氮气置换及密闭巡检区，声光报警远传24h控制室并自动联锁事故风机"

    rvd: float | None = None
    if prof is not None:
        if prof.rel_vapor_density is not None:
            rvd = prof.rel_vapor_density
        elif prof.mw is not None:
            rvd = round(prof.mw / 29.0, 2)

    if rvd is None:
        height_desc = "释放源就近 0.5~1.5 m 处（按实际介质相对密度核定）"
    elif rvd > 1.05:
        height_desc = f"距地坪 0.3~0.6 m（比空气重，相对密度 {rvd:.2f}）"
    elif rvd < 0.95:
        height_desc = f"释放源上方 0.5~2.0 m（比空气轻，相对密度 {rvd:.2f}）"
    else:
        height_desc = f"呼吸带高度 1.5~1.8 m 或释放源上方 0.5~1.0 m（与空气密度相近，相对密度 {rvd:.2f}）"

    if is_combustible_only:
        radius_desc = "室内水平覆盖半径≤5 m（露天≤10 m）；声光报警远传24h控制室并自动联锁事故风机"
    else:
        radius_desc = "室内水平覆盖半径≤1~2 m（露天≤4 m）；声光报警远传24h控制室并自动联锁事故风机"
    return f"{height_desc}；{radius_desc}"


def _extract_medium_from_alarm_spec(spec: str | None, item_name: str) -> str | None:
    blob = f"{item_name} {spec or ''}"
    if "四合一" in blob:
        return "可燃气体/O2/CO/H2S（四合一）"
    # 铁律 B：氧气浓度/氧含量/O2 探测仪优先精准识别，严禁落入有毒气体/PID
    if any(k in blob for k in ("氧气", "氧含量", "氧浓度", "测氧")) or re.search(r"\bO2\b", blob, re.IGNORECASE):
        return "氧气（O2）"
    m = re.search(r"探测[:：]\s*([^,，;；\s]+)", blob)
    if m:
        raw_m = m.group(1).strip()
        if any(k in raw_m for k in ("氧", "O2", "o2")):
            return "氧气（O2）"
        return raw_m
    for chem_name in PHYSICOCHEMICAL_DB:
        if len(chem_name) >= 2 and chem_name in blob:
            return chem_name
    for alias, target in _PHYS_ALIASES.items():
        if len(alias) >= 2 and alias in blob.lower():
            return target
    if "可燃" in blob:
        return "可燃气体"
    return None


def build_gas_detector_schedule_rows(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
    kb: StandardsRepository,
) -> list[list[str]]:
    """对照 GBZ/T 223—2009 与 GB/T 50493—2019，生成 8 列有毒/可燃气体检测报警仪设置与阈值定量校核表。

    列序：`[序号, 监测场所/工段, 探测介质, 探测器类别, 预报值(GBZ/T 223), 警报值(联锁阈值), 安装高度与覆盖半径要求, 现状/拟配核查]`。
    """
    hz_by_norm: dict[str, EvaluatedHazardFactor] = {}
    for h in hazards:
        hz_by_norm[normalize_chem_name(h.canonical_name)] = h
        hz_by_norm[extract_core_chem_name(h.canonical_name)] = h
        hz_by_norm[normalize_chem_name(h.raw_name)] = h

    rows: list[list[str]] = []
    covered_media: set[str] = set()
    process_or_tank_covered_media: set[str] = set()
    seen_loc_med: set[tuple[str, str]] = set()
    low_temp_polymer = is_low_temp_solid_polymer_extrusion(graph)
    usage_by_norm = compute_hazard_annual_tons_map(graph, kb)
    bldg_eq_blob = " ".join([b.name for b in graph.buildings] + [e.name for e in graph.equipment])
    plant_has_tanks = any(k in bldg_eq_blob for k in ("储罐", "贮罐", "罐区", "酸罐", "槽车"))

    # 1. 优先整合项目已有 emergency_configs 中的固定式/便携式气体报警仪配置（过滤火灾/感烟/广播/噪声仪等非气体项）
    alarm_entries = [
        e for e in graph.emergency_configs
        if any(k in f"{e.category} {e.item_name}" for k in ("报警", "探测", "检测仪", "控制器", "报警主机"))
        and not any(ex in f"{e.item_name} {e.specification_or_medium or ''}" for ex in _NON_GAS_ALARM_EXCLUDE_TOKENS)
    ]
    # 固定式探测器排在便携式前面
    alarm_entries.sort(
        key=lambda e: (
            1 if ("便携" in f"{e.item_name} {e.category}" or ("四合一" in f"{e.item_name} {e.specification_or_medium or ''}" and "固定" not in e.item_name)) else 0,
            e.location or "",
        )
    )
    portable_summary_count = 0

    for emg in alarm_entries:
        blob_emg = f"{emg.item_name} {emg.category} {emg.specification_or_medium or ''}"
        is_portable = (
            "便携" in blob_emg
            or ("四合一" in blob_emg and "固定" not in blob_emg)
        )
        if is_portable:
            portable_summary_count += 1
            continue

        loc = (emg.location or ("生产车间/储罐区" if plant_has_tanks else "主体生产车间")).strip()
        # 铁律 C：报警控制器主机或设于办公室的集中显示终端剥离，不标作现场可燃/有毒探头
        is_controller_host = (
            any(k in emg.item_name for k in ("控制器", "报警主机", "控制主机", "报警盘"))
            or ("办公室" in loc)
        )
        if is_controller_host:
            ctrl_key = (loc, "controller_host")
            if ctrl_key in seen_loc_med:
                continue
            seen_loc_med.add(ctrl_key)
            qty_s = f"已配 {emg.quantity} 台/套" if emg.quantity else "已规划配置"
            rows.append(
                [
                    str(len(rows) + 1),
                    loc,
                    "现场气体探测器汇总信号",
                    "区域报警控制器主机（非现场探头，集中声光显示）",
                    "接收现场各探测器预报信号并集中声光报警",
                    "接收现场高报信号并联动启动事故排风机",
                    "值班室/控制室墙面或机柜安装（距地坪 1.3~1.5 m，非现场探头，联锁事故风机）",
                    f"{qty_s}（现状配置：{emg.item_name}）；属集中控制显示主机，须确保24h有人值守及与现场探头可靠通讯",
                ]
            )
            continue

        med = _extract_medium_from_alarm_spec(emg.specification_or_medium, emg.item_name)
        if not med:
            med = "有毒气体（按现场介质核定）" if ("有毒" in emg.item_name and "可燃" not in emg.item_name) else "可燃气体"
        is_o2 = med == "氧气（O2）"
        prof = None if is_o2 else lookup_physicochemical(med)
        med_disp = "氧气（O2）" if is_o2 else (prof.canonical_name if prof else med)
        key = (loc, normalize_chem_name(med_disp))
        if key in seen_loc_med:
            continue
        seen_loc_med.add(key)
        norm_med = normalize_chem_name(med_disp)
        covered_media.add(norm_med)
        if not any(b_tok in loc for b_tok in ("周界", "厂界", "边界")):
            process_or_tank_covered_media.add(norm_med)

        hz = None if is_o2 else (hz_by_norm.get(norm_med) or hz_by_norm.get(extract_core_chem_name(med_disp)))
        det_type, pre_val, hi_val = _compute_gbzt223_thresholds(med_disp, hz, prof, kb)
        is_comb_only = det_type == "可燃气体探测器"
        install_req = _mounting_height_and_radius_rule(prof, is_comb_only, is_oxygen=is_o2)

        qty_s = f"已配 {emg.quantity} 台/套" if emg.quantity else "已规划配置"
        clean_spec = _clip_clean_clause(emg.specification_or_medium, 36)
        spec_note = f"（现状配置：{clean_spec}）" if clean_spec else ""
        setpoint_ok, setpoint_msg = _evaluate_existing_alarm_setpoint(
            emg.specification_or_medium, med_disp, hz, prof, kb
        )
        if not setpoint_ok and setpoint_msg:
            status_txt = f"{qty_s}{spec_note}；不符合（{setpoint_msg}，须在投产前下调校准并与事故排风联锁）"
        else:
            status_txt = (
                f"{qty_s}{spec_note}；须按GB/T 50493—2019 第5.5.3条核验欠氧(19.5% VOL)/过氧(23.5% VOL)报警设定值"
                if is_o2
                else f"{qty_s}{spec_note}；须按GBZ/T 223核验报警设定值并确保联锁事故风机"
            )

        rows.append(
            [
                str(len(rows) + 1),
                loc,
                med_disp,
                det_type,
                pre_val,
                hi_val,
                install_req,
                status_txt,
            ]
        )

    # 2. 扫描重点高毒/大宗易燃或有毒液体与气体危害因素，按 GB/T 50493 & GBZ/T 223 补齐固定式报警点位
    # 固态塑料粒子低温（≤230℃）物理热熔挤出项目无大宗游离挥发毒气源，不强制虚构24h固定式毒气探头
    priority_alert_names = (
        "氟化氢", "氯化氢", "氯气", "硫化氢", "氨", "一氧化碳", "二氧化氮", "氮氧化物",
        "二氧化硫", "氰化氢", "磷化氢", "砷化氢", "光气", "甲醛", "环氧乙烷", "环氧丙烷",
        "丙烯腈", "氯乙烯", "1,3-丁二烯", "苯", "苯乙烯", "甲苯", "二甲苯", "甲醇",
        "丙酮", "甲乙酮", "乙酸乙酯", "二氯甲烷", "正己烷", "马来酸酐", "丙烯酸",
        "甲苯二异氰酸酯", "甲烷", "氢气", "三氯氧磷", "五氟化磷", "氯化亚砜", "氯硅烷",
    )

    candidate_hazards: list[tuple[str, EvaluatedHazardFactor | None, ChemPhysProfile | None, str]] = []
    if not low_temp_polymer:
        for hz in hazards:
            if hz.category != "化学有害因素":
                continue
            if any(inrt in hz.canonical_name for inrt in _SIMPLE_INERT_ASPHYXIANTS_NO_TOXIC_DETECTOR):
                continue
            prof = lookup_physicochemical(hz.canonical_name, hz.cas) or lookup_physicochemical(hz.raw_name, hz.cas)
            # 铁律 A：粉尘、金属烟、固态非挥发无机盐/碱或低挥发固体严禁生成固定式气体探测器行
            if is_non_volatile_solid_for_gas_detector(hz.canonical_name, hz.category, prof):
                continue

            u_info = (
                usage_by_norm.get(normalize_chem_name(hz.canonical_name))
                or usage_by_norm.get(extract_core_chem_name(hz.canonical_name))
                or usage_by_norm.get(normalize_chem_name(hz.raw_name))
            )
            eff_tons = u_info[0] if u_info else None
            mat_obj = u_info[1] if u_info else None
            mat_has_tank = bool(u_info and u_info[2])

            # 严禁将仅限化验室微量使用的试剂、年耗量 <1 t/a 的痕量衍生/残单物质或少量固态多聚甲醛虚构固定探头！
            if mat_obj is not None and getattr(mat_obj, "is_lab_reagent_only", False):
                continue
            if graph.materials:
                if eff_tons is not None and eff_tons < 1.0 and not hz.is_highly_toxic:
                    continue
                if "甲醛" in hz.canonical_name and mat_obj is not None and "多聚甲醛" in getattr(mat_obj, "name", "") and (eff_tons or 0.0) <= 5.0:
                    continue

            is_gas_or_volatile = bool(
                prof and (
                    (prof.bp_c is not None and prof.bp_c <= 155.0)
                    or (prof.vp_kpa_20c is not None and prof.vp_kpa_20c >= 0.5)
                )
            )
            is_bulk_100t = eff_tons is not None and eff_tons >= 100.0
            # 高沸点/热熔致敏剂（如 MDI/NMP）不适用 %LEL 可燃气体探测，亦非高挥发气体释放源，交由局部排风与定期空气采样管控
            if prof and prof.bp_c is not None and prof.bp_c >= 200.0 and not is_bulk_100t and not mat_has_tank:
                continue
            is_priority = (
                hz.is_highly_toxic
                or is_bulk_100t
                or any(k in hz.canonical_name for k in priority_alert_names)
                or (hz.is_focus_hazard and is_gas_or_volatile)
            )
            if not is_priority:
                continue
            med_disp = prof.canonical_name if prof else hz.canonical_name
            norm_med = normalize_chem_name(med_disp)
            # 若大宗核心介质（≥100 t/a）仅在厂区周界布点而未覆盖储罐区/反应工段，仍须补齐装置与罐区点位！
            if norm_med in process_or_tank_covered_media:
                continue
            if norm_med in covered_media and not is_bulk_100t:
                continue

            has_tank_here = mat_has_tank or (plant_has_tanks and (eff_tons is None or eff_tons >= 10.0))
            if norm_med in covered_media and is_bulk_100t:
                loc = "储罐区/装卸栈台及主体反应吸收工段" if has_tank_here else "主体反应及投料吸收工段"
            else:
                loc = "主体反应装置及储罐/装卸泵区" if has_tank_here else "主体反应/投料及分装作业区"
                if hz.derived_sources:
                    src_hint = hz.derived_sources[0]
                    if "(" in src_hint and ")" in src_hint and "辨识" not in src_hint and "雷达" not in src_hint:
                        inner_src = src_hint.split("(", 1)[1].rstrip(")")
                        loc = f"{inner_src}及配套储罐/装卸区" if has_tank_here else f"{inner_src}作业工段"
            candidate_hazards.append((med_disp, hz, prof, loc))

    # 若危害列表无化学气体（如新建项目仅在物料清单中含大宗挥发溶剂），补充识别（同样严守铁律 A 与 1t/a 痕量门槛）
    if not rows and not candidate_hazards and not low_temp_polymer:
        for m in sorted(graph.materials, key=lambda x: _annual_usage_to_tons(x.annual_usage), reverse=True):
            m_tons = _annual_usage_to_tons(m.annual_usage)
            if 0 <= m_tons < 1.0:
                continue
            prof = lookup_physicochemical(m.name, m.cas_numbers[0] if m.cas_numbers else None)
            if prof is None or any(inrt in prof.canonical_name for inrt in _SIMPLE_INERT_ASPHYXIANTS_NO_TOXIC_DETECTOR):
                continue
            if is_non_volatile_solid_for_gas_detector(m.name, "粉尘" if m.physical_state == PhysicalState.SOLID_POWDER else "化学有害因素", prof):
                continue
            if (prof.bp_c is not None and prof.bp_c <= 210.0) or prof.is_combustible_gas_or_vapor:
                if normalize_chem_name(prof.canonical_name) not in covered_media:
                    candidate_hazards.append((prof.canonical_name, None, prof, m.storage_location or ("生产车间/储罐区" if plant_has_tanks else "生产车间/化学品暂存区")))

    # 若企业显式建有厂内污水站/厌氧池/废水调节池且表5.1-2已识别硫化氢，补齐污水站/调节池固定式 H2S 探测器
    if any(
        k in bldg_eq_blob
        for k in ("污水站", "污水处理站", "废水处理站", "厌氧池", "废水调节池")
    ) and normalize_chem_name("硫化氢") not in covered_media and not any(
        normalize_chem_name(item[0]) == normalize_chem_name("硫化氢")
        for item in candidate_hazards
    ):
        h2s_norm = normalize_chem_name("硫化氢")
        candidate_hazards.append(
            (
                "硫化氢",
                hz_by_norm.get(h2s_norm),
                lookup_physicochemical("硫化氢"),
                "污水站/废水调节池",
            )
        )

    for med_disp, hz, prof, loc in candidate_hazards:
        if len(rows) >= 16:
            break
        nk = normalize_chem_name(med_disp)
        if (loc, nk) in seen_loc_med:
            continue
        if nk in process_or_tank_covered_media:
            continue
        seen_loc_med.add((loc, nk))
        covered_media.add(nk)
        process_or_tank_covered_media.add(nk)
        det_type, pre_val, hi_val = _compute_gbzt223_thresholds(med_disp, hz, prof, kb)
        is_comb_only = det_type == "可燃气体探测器"
        install_req = _mounting_height_and_radius_rule(prof, is_comb_only)
        status_txt = (
            "拟按规范配置固定式探测报警仪（远传24h值守控制室DCS/GDS并联锁事故排风机）"
            if not portable_summary_count
            else f"现场已配便携式检测仪({portable_summary_count}项)，须按GBZ/T 223与GB/T 50493在释放源就近配置固定式探测器并联锁事故排风"
        )
        rows.append(
            [
                str(len(rows) + 1),
                loc,
                med_disp,
                det_type,
                pre_val,
                hi_val,
                install_req,
                status_txt,
            ]
        )

    if not rows and portable_summary_count > 0:
        rows.append(
            [
                "1",
                "生产车间/公辅值班室",
                "可燃气体/O2/CO/H2S（便携式四合一）",
                "便携式复合气体检测仪",
                "O2:19.5% / CO:15 mg/m³ / H2S:5 mg/m³ / 可燃:25% LEL",
                "CO:30 mg/m³ / H2S:10 mg/m³ / 可燃:50% LEL",
                "受限空间进入前及巡检检维修随身佩戴（呼吸带高度）",
                f"已配置便携式气体检测仪 {portable_summary_count} 项，符合巡检应急要求",
            ]
        )

    return rows


def summarize_non_detector_chemical_rationale(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
    gas_det_rows: list[list[str]],
) -> str:
    """针对未纳入固定式气体探测报警表（T_GAS_DETECTORS）的高沸点固体/熔融物或 <1 t/a 痕量组分生成确定性依据说明。"""
    covered_norms: set[str] = set()
    for r in gas_det_rows:
        if len(r) > 2 and r[2] not in ("—", "-", "", "/"):
            nk = normalize_chem_name(r[2])
            if nk:
                covered_norms.add(nk)
            core_k = extract_core_chem_name(r[2])
            if core_k:
                covered_norms.add(normalize_chem_name(core_k))
            for raw_alt, mapped_alt in _GAS_DETECTOR_OEL_ALIASES.items():
                if normalize_chem_name(mapped_alt) == nk:
                    covered_norms.add(normalize_chem_name(raw_alt))

    usage_by_norm = compute_hazard_annual_tons_map(graph)
    low_temp_polymer = is_low_temp_solid_polymer_extrusion(graph)
    non_volatile_names: list[str] = []
    trace_or_monomer_names: list[str] = []

    for hz in hazards:
        if hz.category != "化学有害因素":
            continue
        if any(inrt in hz.canonical_name for inrt in _SIMPLE_INERT_ASPHYXIANTS_NO_TOXIC_DETECTOR):
            continue
        nk = normalize_chem_name(hz.canonical_name)
        ck = normalize_chem_name(extract_core_chem_name(hz.canonical_name))
        if nk in covered_norms or (ck and ck in covered_norms):
            continue

        prof = lookup_physicochemical(hz.canonical_name, hz.cas) or lookup_physicochemical(hz.raw_name, hz.cas)
        u_info = (
            usage_by_norm.get(nk)
            or usage_by_norm.get(extract_core_chem_name(hz.canonical_name))
            or usage_by_norm.get(normalize_chem_name(hz.raw_name))
        )
        eff_tons = u_info[0] if u_info else None
        mat_obj = u_info[1] if u_info else None
        is_lab_only = bool(mat_obj is not None and getattr(mat_obj, "is_lab_reagent_only", False))
        is_non_vol = is_non_volatile_solid_for_gas_detector(hz.canonical_name, hz.category, prof) or (
            prof is not None and prof.bp_c is not None and prof.bp_c >= 200.0 and not hz.is_highly_toxic
        )
        is_trace = bool(
            (eff_tons is not None and eff_tons < 1.0 and not hz.is_highly_toxic)
            or is_lab_only
            or low_temp_polymer
        )

        if is_non_vol:
            if prof and prof.mp_c is not None and prof.bp_c is not None and prof.mp_c > 25.0:
                lbl = f"{hz.canonical_name}（熔点{prof.mp_c:g}℃/沸点{prof.bp_c:g}℃）"
            elif prof and prof.bp_c is not None:
                lbl = f"{hz.canonical_name}（沸点{prof.bp_c:g}℃/高沸点低挥发）"
            else:
                lbl = hz.canonical_name
            if lbl not in non_volatile_names:
                non_volatile_names.append(lbl)
        elif is_trace:
            if hz.canonical_name not in trace_or_monomer_names:
                trace_or_monomer_names.append(hz.canonical_name)

    parts: list[str] = []
    if non_volatile_names:
        parts.append(
            f"高沸点/低饱和蒸气压固态、熔融或难挥发介质（{'、'.join(non_volatile_names[:6])}）常温极难气化形成连续扩散气相源，常规电化学及光离子化（PID）固定式气相探头在热熔或液雾工况易发生吸附失活，依 GBZ/T 223—2009 与 GB/T 50493—2019 不单设固定式气体探头，改为实施设备密闭真空操作、局部负压排风抽吸及定期定点空气采样检测管控"
        )
    if trace_or_monomer_names:
        if low_temp_polymer:
            parts.append(
                f"低温热熔挤出微量残单（{'、'.join(trace_or_monomer_names[:6])}）无气瓶/储罐突发大量泄漏源，不单设固定式气体探头，依托局部负压集气罩+活性炭净化及定期定检管控"
            )
        else:
            parts.append(
                f"年耗量/衍生量 <1 t/a 或仅限化验室分析使用的挥发性组分（{'、'.join(trace_or_monomer_names[:6])}）无大宗工艺释放储罐，按 GBZ/T 223—2009 依托局部负压排风/通风柜、便携式巡检仪及定期采样检测管控，不单设 24h 固定式气体探头"
            )
    return "；".join(parts) + "。" if parts else ""


# =====================================================================
# 3. 局部排风罩与车间全面/事故通风定量校核（WS/T 757 / GBZ 1）
# =====================================================================

def _parse_floor_count(floors: int | str | None) -> int:
    if floors is None:
        return 1
    if isinstance(floors, int):
        return max(1, floors)
    nums = [int(x) for x in re.findall(r"\d+", str(floors)) if int(x) > 0]
    if not nums:
        return 1
    # 若写 "1/4（局部4层）"，取均值保守估算或首层主层数；若单数字 "4" 则取 4
    if "/" in str(floors) and len(nums) >= 2:
        return max(1, round(sum(nums[:2]) / 2))
    return max(1, nums[0])


def _extract_design_airflow_m3h(text: str | None) -> tuple[float | None, float | None]:
    """从设施或公辅参数文本中提取 (设计正常风量, 设计事故风量) 单位 m³/h（支持千分位与 ×N 台数累加）。"""
    if not text:
        return None, None
    emg_q: float | None = None
    norm_q: float | None = None

    def _to_val(num_s: str, mult_s: str | None) -> float:
        base = float(num_s.replace(",", ""))
        mult = int(mult_s) if (mult_s and int(mult_s) > 0) else 1
        return base * mult

    m_emg = re.search(
        r"事故(?:排风|通风)?(?:风量)?[:：\s]*(\d[\d,]*(?:\.\d+)?)\s*(?:m[³3]/h|CMH)?(?:\s*[×xX*]\s*(\d+)\s*台?)?",
        text,
        re.IGNORECASE,
    )
    if m_emg:
        emg_q = _to_val(m_emg.group(1), m_emg.group(2))

    # 1) 优先取明确汇总的“正常(排风/通风)风量”
    m_explicit_norm = re.search(
        r"正常(?:排风|通风)?风量[:：\s]*(\d[\d,]*(?:\.\d+)?)\s*(?:m[³3]/h|CMH)?(?:\s*[×xX*]\s*(\d+)\s*台?)?",
        text,
        re.IGNORECASE,
    )
    if m_explicit_norm:
        norm_q = _to_val(m_explicit_norm.group(1), m_explicit_norm.group(2))
    else:
        # 2) 若表述为“4个，每台风机：风量9300 m³/h”，乘以台数还原总风量
        m_pref_cnt = re.search(
            r"(\d+)\s*[台个套][^。；;\n]{0,16}?(?:每台(?:风机)?[:：]?\s*)?(?:风量|排风量|处理风量)[:：\s]*(\d[\d,]*(?:\.\d+)?)\s*(?:m[³3]/h|CMH)?",
            text,
            re.IGNORECASE,
        )
        if m_pref_cnt:
            norm_q = _to_val(m_pref_cnt.group(2), m_pref_cnt.group(1))
        else:
            multi_fan_matches = list(
                re.finditer(
                    r"(\d[\d,]*(?:\.\d+)?)\s*(?:m[³3]/h|CMH)\s*[×xX*]\s*(\d+)\s*台?",
                    text,
                    re.IGNORECASE,
                )
            )
            if len(multi_fan_matches) >= 2:
                norm_q = sum(_to_val(m.group(1), m.group(2)) for m in multi_fan_matches)
            else:
                m_norm = re.search(
                    r"(?:处理风量|设计风量|排风量|风机风量|总风量|风量)[:：\s]*(\d[\d,]*(?:\.\d+)?)\s*(?:m[³3]/h|CMH)?(?:\s*[×xX*]\s*(\d+)\s*台?)?",
                    text,
                    re.IGNORECASE,
                )
                if m_norm:
                    norm_q = _to_val(m_norm.group(1), m_norm.group(2))
                elif emg_q is None:
                    any_matches = [
                        m
                        for m in re.finditer(
                            r"(\d[\d,]*(?:\.\d+)?)\s*(?:m[³3]/h|CMH)(?:\s*[×xX*]\s*(\d+)\s*台?)?",
                            text,
                            re.IGNORECASE,
                        )
                        if float(m.group(1).replace(",", "")) >= 200.0
                        and not any(
                            neg in text[max(0, m.start() - 12) : m.start()]
                            for neg in ("已使用", "约需", "所需", "余量", "剩余", "现状")
                        )
                    ]
                    if len(any_matches) >= 2:
                        norm_q = sum(_to_val(m.group(1), m.group(2)) for m in any_matches)
                    elif len(any_matches) == 1:
                        norm_q = _to_val(any_matches[0].group(1), any_matches[0].group(2))
    return norm_q, emg_q


def build_ventilation_quant_rows(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
) -> list[list[str]]:
    """对照 WS/T 757—2016、GB/T 16758—2008、GBZ 1—2010 §6.1.6 与 GB 50019—2015，生成 7 列通风定量校核表。

    列序：`[序号, 评价单元/场所或设施, 通风类别与罩型, 空间几何或设计参数, 标准控制指标(WS/T 757 / GBZ 1), 定量核算基准值(风量/风速), 合规校核结论]`。
    """
    rows: list[list[str]] = []
    low_temp_polymer = is_low_temp_solid_polymer_extrusion(graph)

    # 严格过滤非封闭涉毒车间：变配电/配电室/循环水泵房/门卫/办公/集货台/露天罐区/戊类仓库等，不对其强推 12次/h 毒气事故排风
    non_prod_tokens = (
        "门卫", "食堂", "宿舍", "传达室", "车棚", "绿化", "消防水池", "消防泵房",
        "办公楼", "行政楼", "综合业务楼", "办公室",
        "变配电", "配电室", "配电房", "循环水泵房", "循环水池", "软水", "水池",
        "集货台", "露天罐区", "原料罐区", "储罐区", "酸罐区", "氢氟酸罐区", "罐区",
        "罐泵站", "装卸棚", "空桶区", "事故池", "尾水收集池", "堆场", "石灰石堆场",
        "污水处理区",
    )

    # 汇总按建筑ID/场所索引的已配置全面/事故通风设计风量，便于交叉校核
    emg_flow_by_bldg: dict[str, float] = {}
    emg_flow_by_bid: dict[str, float] = {}
    for pf in graph.protection_facilities:
        blob = f"{pf.name} {pf.technical_params or ''}"
        norm_q_pf, eq = _extract_design_airflow_m3h(blob)
        flow_val = eq or (
            norm_q_pf
            if any(k in blob for k in ("全面", "事故", "轴流", "边墙风机", "排风机", "排风系统", "机械排风"))
            else None
        )
        if flow_val:
            if getattr(pf, "building_id", None):
                bid_k = str(pf.building_id)
                emg_flow_by_bid[bid_k] = emg_flow_by_bid.get(bid_k, 0.0) + flow_val
            if pf.served_locations_or_equipment:
                loc_key = pf.served_locations_or_equipment.split()[0]
                emg_flow_by_bldg[loc_key] = emg_flow_by_bldg.get(loc_key, 0.0) + flow_val

    # 仅对本项目实际承接的命名生产车间做风量核算，跳过未被引用的既有独立分车间
    referenced_ws_blob = " ".join(
        [
            *(p.department_or_workshop or "" for p in graph.workforce_posts),
            *(pl.name or "" for pl in graph.process_lines),
            *(eq.workshop_or_line or "" for eq in graph.equipment),
            *(pf.served_locations_or_equipment or "" for pf in graph.protection_facilities),
            *(u.name or "" for u in graph.evaluation_units if u.is_in_scope),
        ]
    )
    numbered_ws_rx = re.compile(r"^(?:第?[一二三四五六七八九十\d]+|[甲乙丙丁A-D])号?(?:生产)?车间$")
    named_ws_in_refs = set(
        re.findall(r"(?:第?[一二三四五六七八九十\d]+|[甲乙丙丁A-D])号?(?:生产)?车间", referenced_ws_blob)
    )

    # Part A: 扫描封闭生产车间、甲/乙类库房与化验室 -> 定量核算全面通风与（涉毒场所）事故排风底线
    def _is_eligible_enclosed_building(b) -> bool:
        if not (b.footprint_area_m2 or b.gross_floor_area_m2):
            return False
        if any(nt in b.name for nt in non_prod_tokens):
            return False
        b_name_clean = (b.name or "").strip()
        if (
            b.change_kind == AssetChangeKind.RELIED_EXISTING
            and named_ws_in_refs
            and numbered_ws_rx.match(b_name_clean)
            and b_name_clean not in named_ws_in_refs
            and b.building_id not in emg_flow_by_bid
            and b_name_clean not in emg_flow_by_bldg
        ):
            return False
        fcls = (b.fire_hazard_class or "").strip()
        if "戊" in fcls or "戊类" in b.name or "民用" in fcls:
            return False
        # 无挥发毒气的常规成品仓库/包材库（非甲/乙类且原件未配事故风机）不强套 12 次/h 毒气事故排风
        if any(wh in b.name for wh in ("成品仓库", "成品库", "包材库", "五金库", "备件库")):
            if not any(fc in fcls for fc in ("甲", "乙")) and not any(k in b.name or b.name in k for k in emg_flow_by_bldg):
                return False
        # 露天构筑物（无层数标识且无建筑面积）不按封闭室内算 12次/h 事故排风
        if str(b.floors or "").strip() in ("--", "/", "-") and not b.gross_floor_area_m2:
            return False
        return True

    prod_buildings = [b for b in graph.buildings if _is_eligible_enclosed_building(b)]

    for b in prod_buildings[:10]:
        floors = _parse_floor_count(b.floors)
        if b.footprint_area_m2 and b.footprint_area_m2 > 0:
            area_s = float(b.footprint_area_m2)
            area_basis = f"占地面积 {area_s:g} m²"
        else:
            gfa = float(b.gross_floor_area_m2 or 0.0)
            area_s = round(gfa / floors, 1)
            area_basis = f"建筑面积 {gfa:g} m²/{floors}层→单层面积约 {area_s:g} m²"

        if b.height_m and b.height_m > 0:
            storey_h = float(b.height_m) / floors if (floors > 1 and b.height_m > 8.0) else float(b.height_m)
            if storey_h > 6.0:
                h_eff = 6.0
                h_note = f"层高 {storey_h:.1f} m（超过6 m按有效换气高度 6.0 m 折算）"
            else:
                h_eff = storey_h
                h_note = f"层高 {h_eff:.1f} m"
        else:
            h_eff = 6.0
            h_note = "层高缺省按有效换气高度 6.0 m 计"

        v_net = round(area_s * h_eff, 1)
        q_daily = round(6.0 * v_net, 0)
        q_emg_min = round(12.0 * v_net, 0)

        fire_tag = f"（{b.fire_hazard_class}）" if b.fire_hazard_class else ""
        is_lab = any(k in b.name for k in ("化验", "实验", "研发", "检测"))
        matched_emg_q = emg_flow_by_bid.get(b.building_id)
        if matched_emg_q is None:
            matched_emg_q = next((v for k, v in emg_flow_by_bldg.items() if k in b.name or b.name in k), None)

        has_toxic_chem_focus = any(
            h.category == "化学有害因素" and h.is_focus_hazard
            for h in hazards
        )
        # 固态塑料粒子低温（≤230℃）物理热熔挤出或明确无重点化学毒物的纯机械加工车间：按热湿与局部捕集换气（3~6次/h）核校，不强套毒物 ≥6次/12次 事故排风
        if (low_temp_polymer or (bool(hazards) and not has_toxic_chem_focus and not any(fc in fire_tag for fc in ("甲", "乙")))) and matched_emg_q is None and not is_lab:
            q_gen_low = round(3.0 * v_net, 0)
            q_gen_hi = round(6.0 * v_net, 0)
            rows.append(
                [
                    str(len(rows) + 1),
                    f"{b.name}{fire_tag}",
                    "车间机械全面换气+产尘/热熔工位局部排风",
                    f"{area_basis}，{h_note}，有效净体积 {v_net:,.1f} m³",
                    "一般生产车间按排除余热与局部散尘要求设全面换气（参考 3~6 次/h，GB 50019—2015）；局部排风罩口控制风速 ≥0.5 m/s（WS/T 757—2016）",
                    f"全面换气参考风量 {q_gen_low:,.0f}~{q_gen_hi:,.0f} m³/h（非大宗游离毒气车间，不套用涉毒 12 次/h 事故排风底线）",
                    "结合实配局部排风风机风量与车间机械换气核验，满足控害与降温要求",
                ]
            )
            continue

        is_oversized = area_s >= 3000.0
        vent_type = "实验室全面换气+通风柜排风" if is_lab else "车间机械全面通风+强制事故排风"

        oversized_note = (
            "；超大面积综合厂房须按涉毒局部封闭隔间净体积核算事故排风，不按整栋大空间简单套算"
            if is_oversized
            else ""
        )

        if matched_emg_q is not None:
            if is_oversized:
                verdict = f"已配排风量 {matched_emg_q:,.0f} m³/h{oversized_note}"
            elif matched_emg_q >= q_emg_min:
                verdict = f"符合（已配事故风量 {matched_emg_q:,.0f} m³/h ≥ 底线 {q_emg_min:,.0f} m³/h）"
            else:
                verdict = f"偏低待补强（已配事故风量 {matched_emg_q:,.0f} m³/h < 单层全室底线 {q_emg_min:,.0f} m³/h，须核对防火分区折算或增容）"
        else:
            verdict = f"须在设计专篇按此风量底线校核风机选型并设事故排风联锁{oversized_note}"

        quant_cell = (
            "超大面积综合厂房（单层面积≥3,000 m²）不按整栋毛面积套算 12 次/h；须在设计专篇按涉毒局部封闭隔间净体积分室核算（日常≥6 次/h、事故≥12 次/h）"
            if is_oversized
            else f"日常参考风量 {q_daily:,.0f} m³/h；强制事故排风底线 {q_emg_min:,.0f} m³/h"
        )

        rows.append(
            [
                str(len(rows) + 1),
                f"{b.name}{fire_tag}",
                vent_type,
                f"{area_basis}，{h_note}，有效净体积 {v_net:,.1f} m³",
                "日常机械通风 ≥6 次/h；事故排风 ≥12 次/h（GBZ 1—2010 §6.1.6、GB 50019—2015）",
                quant_cell,
                verdict,
            ]
        )

    # Part B: 扫描工程防护设施（局部排风罩/除尘器/吸收净化/通风柜，严格跳过供配电/固废/水泵房等非通风项）
    _non_vent_fac_rx = re.compile(
        r"供配电|变配电|配电室|固废|危废暂存|门卫|传达室|办公楼|宿舍|食堂|循环水泵|消防水池|雨水收集|事故应急池|纯水站"
    )
    _noise_only_rx = re.compile(r"减振|隔声|消声|吸声|降噪|防噪")
    _has_vent_kw_rx = re.compile(r"排风|送风|新风|通风|风机|除尘|集气|风量|抽风|空调|废气|洗涤塔|喷淋塔|活性炭|RTO|冷凝")
    seen_pf_sigs: set[str] = set()
    for pf in graph.protection_facilities:
        if len(rows) >= 22:
            break
        loc_disp = (pf.served_locations_or_equipment or "主体工段").strip()
        short_name = _clip_clean_clause(pf.name.strip().replace("\n", " "), 42)
        pf_head_blob = f"{pf.category} {pf.name} {loc_disp}"
        if _non_vent_fac_rx.search(pf_head_blob) and not any(
            vk in pf_head_blob for vk in ("排风", "送风", "新风", "通风", "风机", "除尘", "集气", "风量")
        ):
            continue
        pf_full_blob = f"{pf_head_blob} {pf.technical_params or ''}"
        if _noise_only_rx.search(pf_full_blob) and not _has_vent_kw_rx.search(pf_full_blob):
            continue
        sig = f"{loc_disp}|{pf.category}|{short_name[:18]}"
        if sig in seen_pf_sigs:
            continue
        seen_pf_sigs.add(sig)

        blob = f"{pf.category} {pf.name} {loc_disp} {pf.technical_params or ''}"
        norm_q, emg_q = _extract_design_airflow_m3h(blob)

        if any(k in blob for k in ("除尘", "粉尘", "拆袋", "袋式", "投料")):
            v_cat = "局部排风除尘（密闭/侧吸集尘罩）"
            std_ctrl = "拆袋投料罩口控制风速 0.5~1.0 m/s；风管防沉降风速 ≥16 m/s（WS/T 757、GB/T 16758）"
            quant_ref = f"设计风量 {norm_q:,.0f} m³/h；罩口控制风速 ≥0.5 m/s、支管风速 ≥16 m/s" if norm_q else "罩口控制风速 0.5~1.0 m/s；水平风管风速 ≥16 m/s"
        elif any(k in blob for k in ("化验", "实验", "通风柜")):
            v_cat = "实验室局部排风（通风柜）"
            std_ctrl = "通风柜操作口面风速 0.5~0.6 m/s（WS/T 757—2016）"
            quant_ref = "通风柜调节门开启至工作高度时面风速 0.5~0.6 m/s"
        elif any(k in blob for k in ("全面", "事故通风", "边墙风机", "轴流风机")):
            v_cat = "车间全面通风与事故排风系统"
            std_ctrl = "正常机械通风 ≥6 次/h；事故排风 ≥12 次/h 且与报警联锁（GBZ 1 §6.1.6）"
            parts = []
            if norm_q:
                parts.append(f"设计正常风量 {norm_q:,.0f} m³/h")
            if emg_q:
                parts.append(f"设计事故风量 {emg_q:,.0f} m³/h")
            quant_ref = "；".join(parts) if parts else "换气次数 正常≥6次/h / 事故≥12次/h"
        else:
            v_cat = "局部排风排毒（密闭罩/外部集气罩）"
            std_ctrl = "液体取样/灌装/敞口位局部排风罩口控制风速 ≥0.5 m/s（WS/T 757、GB/T 16758）"
            quant_ref = f"设计风量 {norm_q:,.0f} m³/h；罩口控制风速 ≥0.5 m/s" if norm_q else "罩口控制风速 ≥0.5 m/s（高毒/热源位取 0.5~1.0 m/s）"

        raw_param_text = re.sub(
            r"正常风量[:：]\s*/\s*m[³3]/h",
            "正常风量:按需核定",
            (pf.technical_params or "").strip().replace("\n", " "),
        )
        param_disp = _clip_clean_clause(raw_param_text, 160) or "设计参数待施工图细化"

        # 自动识别并纠偏提示原件量纲异常（如“过滤风速:20M/S”远超袋式除尘器常规 0.6~1.5 m/min）
        anomaly_note = ""
        m_fv = re.search(r"过滤风速[:：\s]*(\d+(?:\.\d+)?)\s*(m/s|m/min)", raw_param_text, re.IGNORECASE)
        if m_fv:
            fv_val = float(m_fv.group(1))
            fv_unit = m_fv.group(2)
            if (fv_unit.lower() == "m/s" and fv_val > 0.1) or (fv_unit.lower() == "m/min" and fv_val > 3.0):
                anomaly_note = (
                    f"；【原件量纲异常纠偏提示：标注过滤风速 {fv_val:g} {fv_unit} 远超袋式除尘器常规过滤风速 0.6~1.5 m/min（0.01~0.025 m/s），"
                    "疑为风管风速误标或单位笔误，须在设计专篇复核滤袋过滤面积与实际过滤风速】"
                )

        if pf.measured_performance:
            verdict = f"预期符合（类比/实测：{_clip_clean_clause(pf.measured_performance, 30)}）{anomaly_note}"
        elif norm_q or emg_q:
            verdict = f"预期符合（已明确风机风量参数，投产后须实测罩口控制风速验证）{anomaly_note}"
        else:
            verdict = f"须在设计专篇补充罩口尺寸、风量及控制风速计算书{anomaly_note}"

        rows.append(
            [
                str(len(rows) + 1),
                f"{loc_disp}（{short_name}）",
                v_cat,
                param_disp,
                std_ctrl,
                quant_ref,
                verdict,
            ]
        )

    # Part C: 提取公辅/环保说明及类比通风描述中的实配设计风机风量（如 6,000 m³/h、36,000 m³/h×7）与依托排风余量校核
    has_numeric_pf_airflow = any(
        any(_extract_design_airflow_m3h(f"{pf.name} {pf.technical_params or ''}"))
        for pf in graph.protection_facilities
    )
    extra_vent_sources: list[tuple[str, str]] = []
    for ut in graph.utilities:
        u_txt = f"{ut.system_type} {ut.description}"
        if any(nz in u_txt for nz in ("股权", "注册资本", "公司沿革", "出资组建", "城市投资")):
            continue
        if any(k in u_txt for k in ("废气", "尾气", "除尘", "通风", "排风", "活性炭", "喷淋")):
            extra_vent_sources.append((ut.system_type or "环保排风净化系统", f"{ut.description} {ut.key_parameters or ''}"))
    ab_vent_txt = getattr(graph.analogous_benchmark, "emergency_and_vent_summary", None) if graph.analogous_benchmark else None
    if ab_vent_txt:
        extra_vent_sources.append(("车间配套排风净化系统", ab_vent_txt))
    for pl in graph.process_lines:
        if "m³/h" in pl.process_overview or "m3/h" in pl.process_overview.lower():
            extra_vent_sources.append((f"{pl.name}配套排风系统", pl.process_overview))

    if not has_numeric_pf_airflow:
        seen_extra_q: set[float] = set()
        for src_title, src_txt in extra_vent_sources:
            nq, eq_val = _extract_design_airflow_m3h(src_txt)
            q_pick = nq or eq_val
            if q_pick and q_pick not in seen_extra_q:
                seen_extra_q.add(q_pick)
                mult_m = re.search(
                    r"(\d[\d,]*(?:\.\d+)?)\s*(?:m[³3]/h|CMH)\s*[×xX*]\s*(\d+)\s*台?",
                    src_txt,
                    re.IGNORECASE,
                )
                param_str = (
                    f"实配风机 {mult_m.group(1)} m³/h × {mult_m.group(2)} 台（总设计风量 {q_pick:,.0f} m³/h）"
                    if mult_m
                    else f"实配风机设计风量 {q_pick:,.0f} m³/h"
                )
                rows.append(
                    [
                        str(len(rows) + 1),
                        src_title,
                        "实配环保排风及局部集气净化系统",
                        param_str,
                        "局部排风罩口控制风速 ≥0.5 m/s；支管防沉降风速满足 WS/T 757—2016",
                        f"系统实配总风量 {q_pick:,.0f} m³/h；罩口控制风速 ≥0.5 m/s",
                        "预期符合（已提供实配风机风量参数，竣工阶段实测各罩口控制风速核验）",
                    ]
                )
                if len(seen_extra_q) >= 3:
                    break

    # 依托现有环保/排风设施风量余量定量校核（relied_capacity_margins）
    def _is_valid_vent_margin(seg_txt: str) -> bool:
        has_vent_tok = any(
            k in seg_txt for k in ("风量", "排风", "废气", "尾气", "除尘", "m³/h", "m3/h", "Nm³/h", "CMH")
        )
        has_bad_bleed = any(
            bad in seg_txt
            for bad in (
                "股权",
                "注册资本",
                "出资组建",
                "城市投资",
                "热力有限公司",
                "供热",
                "蒸汽",
                "t/h",
                "供气",
                "天然气",
                "消防站",
                "供电",
                "变压器",
            )
        )
        return has_vent_tok and not has_bad_bleed

    ep_obj = graph.enterprise.existing_plant
    margin_texts: list[str] = [
        m
        for m in (getattr(ep_obj, "relied_capacity_margins", None) or [])
        if m and _is_valid_vent_margin(m)
    ] if ep_obj else []
    for _, src_txt in extra_vent_sources:
        for seg in re.split(r"[。；;]", src_txt):
            if any(k in seg for k in ("余量", "富余")) or ("设计" in seg and ("已用" in seg or "现有" in seg) and ("m³/h" in seg or "m3/h" in seg.lower())):
                clean_seg = seg.strip()
                if clean_seg and _is_valid_vent_margin(clean_seg) and clean_seg not in margin_texts:
                    margin_texts.append(clean_seg)

    for mg_txt in margin_texts[:4]:
        m_cap = re.search(
            r"设计[^\d]*(\d[\d,]*(?:\.\d+)?)[^\d]+(?:现有|已用)[^\d]*(\d[\d,]*(?:\.\d+)?)[^\d]+(?:本项目|新增|需)[^\d]*(\d[\d,]*(?:\.\d+)?)",
            mg_txt,
        )
        if m_cap:
            d_q = float(m_cap.group(1).replace(",", ""))
            u_q = float(m_cap.group(2).replace(",", ""))
            r_q = float(m_cap.group(3).replace(",", ""))
            rem_q = d_q - u_q
            m_ok = rem_q >= r_q
            quant_str = f"设计风量 {d_q:,.0f} - 已用 {u_q:,.0f} = 富余 {rem_q:,.0f} m³/h（本项目需 {r_q:,.0f} m³/h）"
            verd_str = (
                f"符合（可用风量余量 {rem_q:,.0f} m³/h ≥ 新增需求 {r_q:,.0f} m³/h，满足依托条件）"
                if m_ok
                else f"偏低待补强（可用余量 {rem_q:,.0f} m³/h < 新增需求 {r_q:,.0f} m³/h，须扩容改造）"
            )
        else:
            quant_str = _clip_clean_clause(mg_txt, 160)
            is_short = any(k in mg_txt for k in ("不足", "不够", "超负荷"))
            verd_str = "偏低待补强（依托排风余量不足，须扩容）" if is_short else "符合（依托现有排风净化系统风量余量充足）"
        fac_lbl = "依托现有粉尘收集处理系统" if any(k in mg_txt for k in ("除尘", "布袋", "脉冲")) else "依托现有废气收集净化系统"
        rows.append(
            [
                str(len(rows) + 1),
                fac_lbl,
                "依托环保排风处理能力余量校核",
                _clip_clean_clause(mg_txt, 160),
                "现有已用风量 + 本项目新增风量 ≤ 系统设计总风量（GBZ 1—2010）",
                quant_str,
                verd_str,
            ]
        )

    # 若既无局部排风台账条目又无实配风量行，且存在粉尘/化学危害，补充标准局部排风控制风速底线行
    if not graph.protection_facilities and len(rows) == len(prod_buildings[:10]):
        has_dust = any(h.category == "粉尘" for h in hazards)
        has_chem = any(h.category == "化学有害因素" for h in hazards)
        if has_dust:
            rows.append(
                [
                    str(len(rows) + 1),
                    "粉体拆袋投料与包装工段（拟设）",
                    "局部排风除尘（侧吸罩/半密闭罩+脉冲袋式除尘）",
                    "尚未提供排风罩施工图参数",
                    "罩口控制风速 0.5~1.0 m/s；风管防沉降风速 ≥16 m/s（WS/T 757）",
                    "控制风速 0.5~1.0 m/s；支管/干管风速 ≥16 m/s",
                    "须在职业病防护设施设计专篇中落实局部除尘罩风量核算",
                ]
            )
        if has_chem or not has_dust:
            rows.append(
                [
                    str(len(rows) + 1),
                    "挥发溶剂取样/灌装及化验通风柜（拟设）",
                    "局部排风排毒（外部集气罩/实验室通风柜）",
                    "尚未提供排风罩施工图参数",
                    "液体取样/灌装罩口风速 ≥0.5 m/s；通风柜面风速 0.5~0.6 m/s（WS/T 757）",
                    "集气罩 ≥0.5 m/s；通风柜 0.5~0.6 m/s",
                    "须在职业病防护设施设计专篇中逐点核算局部排风风速与尾气净化效率",
                ]
            )

    return rows


# =====================================================================
# 4. PPE 过滤件型号（GB 2890—2022）与护听器 SNR×0.6（GB 23466—2025）+ tmax 反算
# =====================================================================

def compute_hearing_protection_metrics(
    source_level_db: float,
    snr_db: float = 29.0,
) -> dict[str, float | str | None]:
    """按 GB 23466—2025 计算护听器有效降噪 ΔLeff = SNR×0.6、耳内有效声级 Leff 及无防护最长暴露时长 tmax。"""
    delta_eff = round(snr_db * 0.6, 1)
    l_eff = round(source_level_db - delta_eff, 1)
    t_max_h: float | None = None
    if source_level_db > 85.0:
        t_max_h = round(8.0 * (10.0 ** ((85.0 - source_level_db) / 10.0)), 2)

    if 70.0 <= l_eff <= 80.0:
        zone_verdict = "处于 70~80 dB(A) 最佳保护区（选型合规）"
    elif l_eff < 70.0:
        zone_verdict = "耳内声级 <70 dB(A) 略偏过度保护（宜选用 SNR 20~25 dB 护听器以防漏听警报）"
    else:
        zone_verdict = "耳内声级 >80 dB(A) 防护余量不足（须强化工程降噪或升级高 SNR 耳罩/双层护听）"

    return {
        "source_level_db": round(source_level_db, 1),
        "snr_db": snr_db,
        "delta_eff_db": delta_eff,
        "l_eff_db": l_eff,
        "t_max_hours": t_max_h,
        "zone_verdict": zone_verdict,
    }


def _select_respiratory_filter(
    factor_name: str,
    category: str,
    prof: ChemPhysProfile | None,
) -> tuple[str, str, str]:
    """按 GB 2890—2022 与 GB 2626—2019 严格先判化学类别（惰性窒息气/水解释酸卤化物/颗粒物/无机酸/氨/B型/CO/有机）再判沸点 65℃ 红线。"""
    fname = re.sub(r"\s+", "", factor_name or "")
    pname = re.sub(r"\s+", "", prof.canonical_name) if prof else ""
    fblob = f"{fname} {pname}"

    # 0A. 单纯/化学窒息性无机无味或惰性气体及甲烷（二氧化碳/氮气/氩气/甲烷等）：精确匹配物质核心名，严防误伤“二苯基甲烷二异氰酸酯”等含“甲烷”基团化合物！
    simple_asphyxiant_norms = {
        "二氧化碳", "co2", "氮气", "氮", "n2", "氩气", "氩", "ar",
        "氦气", "氦", "he", "甲烷", "ch4", "天然气", "沼气", "氢气", "氢", "h2",
    }
    if (
        normalize_chem_name(factor_name) in simple_asphyxiant_norms
        or extract_core_chem_name(factor_name) in simple_asphyxiant_norms
        or (prof is not None and normalize_chem_name(prof.canonical_name) in simple_asphyxiant_norms)
    ):
        return (
            "过滤式防毒面具无效（禁配滤毒盒）；高浓度积聚或受限空间缺氧作业须佩戴正压式空气呼吸器（SCBA）",
            "GB 18664—2025",
            "单纯/惰性窒息性气体及甲烷无法被过滤式滤毒盒/AX活性炭罐有效吸附，缺氧或高浓环境强制配正压 SCBA（APF≥1000）",
        )

    # 0B. 遇水剧烈水解释酸物质（三氯氧磷、五氯化磷、五氟化磷、氯化亚砜、氯硅烷等）：强制选 B/E 型无机酸性气体 + P2/P3 复合滤毒盒（严禁选棕色 A 型有机盒！）
    if any(k in fblob for k in ("三氯氧磷", "五氯化磷", "五氟化磷", "三氯化磷", "氯化亚砜", "氯硅烷", "三氯氢硅", "四氯化硅")):
        return (
            "GB 2890—2022 B型（灰色）或 E型（黄色）酸性/无机气体 + P2/P3 防颗粒物复合滤毒盒（严禁选棕色A型有机盒；高浓泄漏配正压式 SCBA）",
            "GB 2890—2022；GB 2626—2019",
            "遇水/潮气剧烈水解释放氯化氢、氟化氢或二氧化硫等强酸气及酸雾，须配 B/E 型无机酸性气体+P2/P3复合滤盒（全面罩 APF=100）",
        )

    # 1. 纯颗粒物、金属烟尘、固态盐碱、铬酸雾（严禁给强氧化性三氧化铬或金属烟配棕色 A 型活性炭盒！）
    is_chromic = any(k in fblob for k in ("三氧化铬", "六价铬", "铬酸盐", "重铬酸盐"))
    if is_chromic:
        return (
            "GB 2626—2019 KP95/KN95 或 P2/P3 防颗粒物过滤元件（防铬酸雾/颗粒物；严禁配棕色A型有机活性炭盒以防强氧化放热风险）",
            "GB 2626—2019；GB 39800.1—2020",
            "铬酸雾及六价铬粉尘过滤效率 ≥95%，半面罩 APF=10 / 全面罩 APF=100（配耐腐面屏及防化服）",
        )

    if any(k in fblob for k in ("氢氧化钠", "氢氧化钾", "氧化钙")):
        return (
            "GB 2626—2019 KN95/KP95 或 P2/P3 防颗粒物过滤元件 + 耐强碱护目镜/面屏 + 丁基/氯丁橡胶耐碱手套",
            "GB 2626—2019；GB 39800.1—2020",
            "强碱粉尘/碱雾气溶胶过滤效率 ≥95%，APF=10，严防眼及皮肤化学灼伤",
        )

    is_particulate_or_metal_salt = (
        category == "粉尘"
        or any(
            k in fblob
            for k in (
                "粉尘", "烟尘", "矽尘", "滑石粉", "炭黑", "白炭黑", "二氧化硅", "尘",
                "锰及其无机化合物", "锰烟", "锑及其化合物", "三氧化二锑",
                "不含氟化氢", "氟化物", "氟化锂", "六氟磷酸锂", "金属镍", "镍化合物", "镍及其无机化合物",
                "钴及其化合物", "氢醌", "对苯二酚",
                "铅及其化合物", "镉及其化合物", "二氧化钛", "碳酸钙",
                "对苯二甲酸", "间苯二甲酸", "己二酸", "富马酸", "双酚A", "过氧化苯甲酰",
            )
        )
    )
    if is_particulate_or_metal_salt and not ("氟化氢" in fname and "不含氟化氢" not in fname):
        extra_lipf6 = "（六氟磷酸锂遇潮分解产HF，应急须备E型酸性滤盒或SCBA）" if "六氟磷酸锂" in fblob else ""
        return (
            f"GB 2626—2019 KN95/KP95 或 P2/P3 防颗粒物过滤元件{extra_lipf6}（高浓烟尘配复式半面罩+KN100/KP100滤棉）",
            "GB 2626—2019；GB 39800.1—2020",
            "颗粒物/金属烟/固态盐过滤效率 ≥95%，半面罩指定防护因数 APF=10（10×PC-TWA内有效）",
        )

    # 2. 一氧化碳
    if "一氧化碳" in fblob:
        return (
            "CO 专用防毒滤毒罐或 GB 18664 正压式空气呼吸器（SCBA）（普通A/B/E/K型无效）",
            "GB 18664—2025；GB 2890—2022",
            "常规有机/无机滤盒无法吸附CO，正压SCBA APF≥1000",
        )

    # 3. 氨及氨衍生物 -> K型（绿色）
    if any(k in fblob for k in ("氨", "甲胺", "乙胺")) and not any(x in fblob for x in ("聚氨酯", "甲酰胺", "乙酰胺", "苯胺")):
        return (
            "GB 2890—2022 K型（绿色）氨及有机氨衍生物滤毒盒（配全面罩/防化护目镜）",
            "GB 2890—2022；GB 39800.1—2020",
            "半面罩 APF=10 / 全面罩 APF=100；应急抢修配正压式 SCBA",
        )

    # 4. 硫化氢/氰化氢/氯气等无机毒气 -> B型（灰色）
    if any(k in fblob for k in ("硫化氢", "氰化氢", "氯气", "磷化氢", "砷化氢", "光气")):
        return (
            "GB 2890—2022 B型（灰色）无机气体滤毒盒（清淤/进罐及受限空间强制配 GB 18664 正压式空气呼吸器 SCBA）",
            "GB 2890—2022；GB 18664—2025",
            "常规巡检全面罩 APF=100；清淤/进罐/泄漏应急正压 SCBA APF≥1000（防闪电中毒）",
        )

    # 5. 氮氧化物（NO/NO2）-> 专项严禁配棕色 AX/A 有机活性炭罐防放热氧化风险！
    if any(k in fblob for k in ("氮氧化物", "二氧化氮", "一氧化氮")):
        return (
            "GB 2890—2022 E型（黄色）酸性气体滤毒盒（伴酸雾加配 P2 滤棉；高浓度氮氧化物或受限空间强制用正压式空气呼吸器 SCBA，严禁配棕色 AX/A 有机活性炭罐防放热氧化风险）",
            "GB 2890—2022；GB 18664—2025",
            "低浓度巡检 E型（黄色）酸性气体滤毒盒（APF=10/100），高浓度/受限空间强制正压 SCBA（APF≥1000），严禁误配有机活性炭罐",
        )

    # 6. 其他无机酸性气体与酸雾（HF/HCl/硫酸雾/SO2/硝酸/磷酸/氢溴酸）-> E型（黄色）
    if any(k in fblob for k in ("氟化氢", "氢氟酸", "氯化氢", "盐酸", "硫酸", "三氧化硫", "硝酸", "磷酸", "二氧化硫", "氢溴酸", "臭氧")):
        return (
            "GB 2890—2022 E型（黄色）酸性气体滤毒盒（伴酸雾加配 P2/KN95 防颗粒物前置滤棉，配耐酸碱面屏及防化服）",
            "GB 2890—2022；GB 2626—2019",
            "酸性气体+酸雾双效过滤，半面罩 APF=10 / 全面罩 APF=100；高浓泄漏配正压 SCBA",
        )

    # 7. 有机气体与蒸气：严格按 GB 2890—2022 沸点 65℃ 红线区分 A型（>65℃）vs AX型（≤65℃）
    bp = prof.bp_c if prof is not None else None
    if bp is not None and bp <= 65.0:
        return (
            f"GB 2890—2022 AX型（棕色）低沸点有机气体滤毒罐或供气式呼吸器（禁配普通A型防穿透；沸点 {bp:g}℃≤65℃）",
            "GB 2890—2022；GB 18664—2025",
            f"低沸点有机化合物（沸点 {bp:g}℃≤65℃）在普通A型活性炭床极易穿透，强制选AX型（单次使用）或长管/SCBA（APF≥1000）",
        )

    if bp is not None and bp > 65.0:
        if any(k in fblob for k in ("二异氰酸酯", "异氰酸酯", "马来酸酐", "顺酐", "邻苯二甲酸酐", "苯酐", "偏苯三酸酐", "四氢邻苯二甲酸酐", "六氢邻苯二甲酸酐")):
            return (
                f"GB 2890—2022 A型（棕色）有机蒸气+防颗粒物复合滤盒面罩 + 丁基/氟橡胶防化手套及防化护目镜（沸点 {bp:g}℃>65℃）",
                "GB 2890—2022；GB 2626—2019",
                f"热态蒸气与气溶胶复合暴露（沸点 {bp:g}℃>65℃），采用 A 型（棕色）有机蒸气+防颗粒物复合滤盒面罩（半面罩 APF=10 / 全面罩 APF=100）",
            )
        extra_skin = " + 丁基/氟橡胶防化手套及防化护目镜" if any(
            k in fblob for k in ("苯胺", "硝基苯", "苯酚", "二甲基甲酰胺", "二甲基乙酰胺", "吡咯烷酮", "丙烯酸")
        ) else ""
        return (
            f"GB 2890—2022 A型（棕色）有机气体滤毒盒{extra_skin}（沸点 {bp:g}℃>65℃）",
            "GB 2890—2022；GB 39800.1—2020",
            f"有机蒸气沸点 {bp:g}℃>65℃ 适用 A 型（棕色）有机气体滤毒盒，半面罩 APF=10 / 全面罩 APF=100",
        )

    return (
        "GB 2890—2022 A型（棕色）有机气体滤毒盒 + P2/KN95 预滤棉（或按介质SDS核定专用滤盒）",
        "GB 2890—2022；GB 39800.1—2020",
        "半面罩 APF=10 / 全面罩 APF=100，须按岗位接触浓度核验低于 10×OEL",
    )


def build_ppe_and_noise_quant_rows(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
    mon_summaries: list[EvaluatedMonitoringSummary],
) -> list[list[str]]:
    """生成 7 列 PPE 过滤件型号（GB 2890—2022）与护听器 SNR×0.6（GB 23466—2025）+ tmax 校核表。

    列序：`[序号, 接害岗位/作业场景, 目标危害因素及关键理化特征, 推荐个体防护装备与过滤件选型, 执行强制标准, 定量防护效用校核(APF / SNR×0.6 / tmax), 选型合规判定]`。
    """
    rows: list[list[str]] = []
    seen_factors: set[str] = set()

    # 辅助：按危害因素匹配接害岗位
    def _find_posts_for_factor(canon_name: str, raw_name: str) -> str:
        targets = {
            normalize_chem_name(canon_name),
            extract_core_chem_name(canon_name),
            normalize_chem_name(raw_name),
        }
        matched: list[str] = []
        for p in graph.workforce_posts:
            for dh in p.declared_hazards:
                dn = normalize_chem_name(canonicalize_factor_token(dh) or dh)
                if dn in targets or any(t and t in dn for t in targets if len(t) >= 2):
                    label = f"{p.department_or_workshop}-{p.post_name}"
                    if label not in matched:
                        matched.append(label)
                    break
        if matched:
            return "、".join(matched[:3])
        if "噪声" in canon_name:
            return "机泵/风机/空压机及主体生产巡检岗"
        return "投料、反应/生产操作、取样灌装及检维修岗"

    # 1. 化学毒物与粉尘呼吸防护选型（优先重点因素，最多取 12 项代表性危害）
    chem_dust = [
        h for h in hazards
        if h.category != "物理因素" and not any(pf in h.canonical_name for pf in PHYSICAL_FACTORS_CANONICAL)
    ]
    ordered_cd = [h for h in chem_dust if h.is_focus_hazard] + [h for h in chem_dust if not h.is_focus_hazard]

    for hz in ordered_cd:
        if len(rows) >= 12:
            break
        prof = lookup_physicochemical(hz.canonical_name, hz.cas) or lookup_physicochemical(hz.raw_name, hz.cas)
        norm_k = normalize_chem_name(prof.canonical_name if prof else hz.canonical_name)
        if norm_k in seen_factors:
            continue
        seen_factors.add(norm_k)

        ppe_spec, std_code, quant_note = _select_respiratory_filter(
            hz.canonical_name,
            hz.category,
            prof,
        )
        bp_tag = f"（沸点 {prof.bp_c:g}℃）" if prof and prof.bp_c is not None else (
            "（固态粉尘）" if hz.category == "粉尘" else ""
        )
        post_str = _find_posts_for_factor(hz.canonical_name, hz.raw_name)

        # 检查是否已有 PPE 配置提及对应危害
        has_existing_ppe = any(
            any(hz.canonical_name[:2] in th or (prof and prof.canonical_name[:2] in th) for th in pc.target_hazards)
            for pc in graph.ppe_configs
        )
        verdict = "预期符合（已列入PPE计划，须按此滤件型号采购验收）" if has_existing_ppe else "须按本推荐滤件型号纳入PPE配发台账并定期更换"

        rows.append(
            [
                str(len(rows) + 1),
                post_str,
                f"{hz.canonical_name}{bp_tag}",
                ppe_spec,
                std_code,
                quant_note,
                verdict,
            ]
        )

    # 若无化学/粉尘 hazards，但物料中含 NMP / 异氰酸酯 / 溶剂等，自动补齐呼吸防护行
    if not rows:
        for m in sorted(graph.materials, key=lambda x: _annual_usage_to_tons(x.annual_usage), reverse=True):
            prof = lookup_physicochemical(m.name, m.cas_numbers[0] if m.cas_numbers else None)
            if prof is None:
                continue
            nk = normalize_chem_name(prof.canonical_name)
            if nk in seen_factors:
                continue
            seen_factors.add(nk)
            cat = "粉尘" if m.physical_state == PhysicalState.SOLID_POWDER else "化学有害因素"
            ppe_spec, std_code, quant_note = _select_respiratory_filter(prof.canonical_name, cat, prof)
            bp_tag = f"（沸点 {prof.bp_c:g}℃）" if prof.bp_c is not None else ""
            rows.append(
                [
                    str(len(rows) + 1),
                    "投料、混合清洗及包装操作岗",
                    f"{prof.canonical_name}{bp_tag}",
                    ppe_spec,
                    std_code,
                    quant_note,
                    "须按本推荐滤件型号纳入PPE配发台账并建立更换记录",
                ]
            )
            if len(rows) >= 6:
                break

    # 2. 噪声护听器 SNR×0.6（GB 23466—2025）与无防护最长暴露时长 tmax 校核
    noise_ms = next((m for m in mon_summaries if "噪声" in m.factor_name and m.max_numeric is not None), None)
    if noise_ms is not None and noise_ms.max_numeric is not None:
        l_max = float(noise_ms.max_numeric)
        src_note = f"类比实测最高声级 Lmax={l_max:g} dB(A)"
    else:
        l_max = 90.0
        src_note = "无类比实测，按机泵/空压/粉碎典型声源预测 L=90.0 dB(A)"

    hm = compute_hearing_protection_metrics(l_max, snr_db=29.0)
    t_max = hm["t_max_hours"]
    if t_max is not None:
        t_min = round(float(t_max) * 60.0)
        tmax_str = f"；无护听器单班最长允许暴露时长 tmax=8×10^((85-{l_max:g})/10)={t_max:g} h（约 {t_min} min）"
    else:
        tmax_str = "；声级≤85 dB(A) 未超限，≥80 dB(A) 仍建议巡检佩戴护听器"

    rows.append(
        [
            str(len(rows) + 1),
            _find_posts_for_factor("噪声", "噪声"),
            f"生产性噪声（{src_note}）",
            "防噪耳塞（标称单值降噪值 SNR=29 dB，如慢回弹发泡耳塞）",
            "GB 23466—2025；GB 39800.1—2020",
            f"有效降噪值=29×0.6={hm['delta_eff_db']} dB(A)，耳内有效声级={hm['l_eff_db']} dB(A){tmax_str}",
            str(hm["zone_verdict"]),
        ]
    )

    return rows


# =====================================================================
# 5A. 辅助用室定员定量核算表（GBZ 1—2010 第7章）
# =====================================================================

_MULTI_SHIFT_NAME_TOKENS: tuple[str, ...] = ("四班", "三班", "两班", "二班", "倒班", "两倒", "三倒")
_SINGLE_DAY_SHIFT_TOKENS: tuple[str, ...] = ("常白", "白班", "日班", "单班", "一班", "行政", "8h常")

_NON_EXPOSED_ADMIN_KEYWORDS: tuple[str, ...] = (
    "总经理", "厂长", "副厂长", "副总经理", "财务", "人资", "人事", "人力资源",
    "行政", "销售", "行销", "营业", "采购", "文员", "客服", "门卫", "保安",
    "营管", "总务组", "产销", "管理层", "安全总监",
)


def _is_non_exposed_admin_post(post) -> bool:
    """判定是否为非生产接害行政/后勤/营销岗位（严禁计入车间淋浴器与工作服更衣柜基数）。"""
    pname = (post.post_name or "").strip()
    dept = (post.department_or_workshop or "").strip()
    blob = f"{dept} {pname}"
    # 明确的生产/仓储/维修/化验/公用一线岗位保留为接害人员
    if any(
        k in pname
        for k in (
            "操作工", "反应", "分散", "包装", "投料", "注塑", "烘料", "挤出",
            "维修", "修护", "电工", "公用班", "物料班", "成品班", "品管", "化验",
            "技术员", "班长", "DCS", "过磅",
        )
    ):
        return False
    if any(kw in blob for kw in _NON_EXPOSED_ADMIN_KEYWORDS):
        return True
    if any(d in dept for d in ("管理部", "财务", "采购", "销售", "营业", "总务", "人力资源")) and any(
        r in pname for r in ("管理员", "管理人员", "高级管理员", "课长", "主任", "专员", "助理")
    ):
        return True
    return False


def _is_single_day_shift_schedule(work_shifts) -> bool:
    """判断项目班制是否明确为单一常白班（shifts_per_day == 1 且无倒班名，或班制名全为常白班/白班）。"""
    if not work_shifts:
        return False
    for ws in work_shifts:
        nm = (ws.name or "").strip()
        if any(mt in nm for mt in _MULTI_SHIFT_NAME_TOKENS):
            return False
        if ws.shifts_per_day and ws.shifts_per_day > 1 and not any(st in nm for st in _SINGLE_DAY_SHIFT_TOKENS):
            return False
    return True


def _shift_divisor(shift_name: str | None, work_shifts) -> float:
    """根据班制名称计算在岗最大班折算比例（单班同时在岗人数 / 该岗位总人数）。"""
    s = (shift_name or "").strip()
    if any(k in s for k in _SINGLE_DAY_SHIFT_TOKENS):
        return 1.0
    if "四班三" in s or "四班两" in s or "四班" in s:
        return 0.25
    if "三班" in s:
        return 1.0 / 3.0
    if "两班" in s or "二班" in s:
        return 0.5
    if work_shifts:
        for ws in work_shifts:
            if s and s in ws.name:
                if "四班" in ws.name:
                    return 0.25
                if "三班" in ws.name:
                    return 1.0 / 3.0
                if "两班" in ws.name or "二班" in ws.name:
                    return 0.5
                return 1.0 / max(1, ws.shifts_per_day)
        if _is_single_day_shift_schedule(work_shifts):
            return 1.0
        if any("四班" in ws.name for ws in work_shifts):
            return 0.25
        if any("三班" in ws.name for ws in work_shifts):
            return 1.0 / 3.0
        if any("两班" in ws.name or "二班" in ws.name for ws in work_shifts):
            return 0.5
    return 1.0 / 3.0


def _parse_hygiene_grade_num(hygiene_grade: str) -> int:
    m = re.search(r"([1-4])\s*级", hygiene_grade or "")
    return int(m.group(1)) if m else 2


def build_auxiliary_room_quant_rows(
    graph: CanonicalProjectGraph,
    hygiene_grade: str,
) -> tuple[dict[str, str], list[list[str]]]:
    """依据 GBZ 1—2010 第7章及表10，从定员与班制推导最大班人数、0.93折算基数及各辅助用室定量配置表。

    核心规则：
    - 淋浴器人数定额严格对齐 GBZ 1—2010 表10：1级 3人/个、2级 6人/个、3级 9人/个、4级 12人/个；
    - 车间淋浴器、盥洗室与工作服更衣柜基数自动剔除非生产接害行政/营销/财务/人资/采购/门卫岗位；
    - 单一常白班项目最大班人数取生产定员本身（100%），不再强行除以3；
    - 男女厕所引用 GBZ 1—2010 §7.3.4，妇女卫生室引用 GBZ 1—2010 §7.4；
    - 女工最大班人数按岗位班制实数直接汇总（防止常白班女工被二次乘比例缩水）。

    返回 `(summary_dict, table_rows)`。
    """
    post_sum_non_out = sum(p.headcount_total for p in graph.workforce_posts if not p.is_outsourced)
    post_sum_all = sum(p.headcount_total for p in graph.workforce_posts)
    declared_total = (
        int(graph.project_headcount_total.value)
        if graph.project_headcount_total.is_present and graph.project_headcount_total.value
        else None
    )
    if declared_total is not None and post_sum_non_out >= max(20, declared_total * 2):
        total_hc = post_sum_non_out
        hc_source = (
            f"本项目新增定员 {declared_total} 人，辅助卫生用室依托现有厂区，"
            f"按全厂在册岗位定员 {total_hc} 人复核依托容量"
        )
    else:
        total_hc = declared_total or post_sum_non_out or post_sum_all or 20
        hc_source = (
            f"按项目核定总定员 {total_hc} 人"
            if declared_total
            else (f"按岗位明细汇总 {total_hc} 人" if (post_sum_non_out or post_sum_all) else "原件未明确总定员，暂按 20 人示例核算")
        )

    # 区分全厂岗位与车间生产接害岗位（剔除行政/财务/人资/销售/采购/门卫等非接害岗位）
    all_posts = [p for p in graph.workforce_posts if p.headcount_total > 0]
    exposed_posts = [p for p in all_posts if not _is_non_exposed_admin_post(p)]
    excluded_admin_hc = sum(p.headcount_total for p in all_posts if _is_non_exposed_admin_post(p))
    has_post_split = bool(all_posts) and bool(exposed_posts)

    is_single_day = _is_single_day_shift_schedule(graph.work_shifts)
    posts_with_shift = [p for p in all_posts if p.shift_name]

    def _calc_group_max_shift(posts_group, group_total_hc: int) -> tuple[int, str]:
        if is_single_day:
            shift_names = "、".join(s.name for s in graph.work_shifts)
            return group_total_hc, f"单一常白班（{shift_names}）按定员 100% 计最大班人数 = {group_total_hc} 人"
        if posts_with_shift and posts_group:
            raw_group_sum = sum(p.headcount_total for p in posts_group)
            on_shift = sum(p.headcount_total * _shift_divisor(p.shift_name, graph.work_shifts) for p in posts_group)
            scale = (group_total_hc / raw_group_sum) if (raw_group_sum > 0 and abs(raw_group_sum - group_total_hc) > 0) else 1.0
            n_ms = max(1, min(group_total_hc, math.ceil(on_shift * scale)))
            return n_ms, f"按岗位班制明细折算（白班全员+倒班单班在岗，合计最大班 {n_ms} 人）"
        if graph.work_shifts:
            shift_names = "、".join(s.name for s in graph.work_shifts)
            if any("四班" in s.name for s in graph.work_shifts):
                n_ms = max(1, math.ceil(group_total_hc / 4))
                return n_ms, f"按班制（{shift_names}）折算最大班人数 ≈ ⌈{group_total_hc}/4⌉ = {n_ms} 人"
            if any("三班" in s.name for s in graph.work_shifts):
                n_ms = max(1, math.ceil(group_total_hc / 3))
                return n_ms, f"按班制（{shift_names}）折算最大班人数 ≈ ⌈{group_total_hc}/3⌉ = {n_ms} 人"
            if any("两班" in s.name or "二班" in s.name for s in graph.work_shifts):
                n_ms = max(1, math.ceil(group_total_hc / 2))
                return n_ms, f"按班制（{shift_names}）折算最大班人数 ≈ ⌈{group_total_hc}/2⌉ = {n_ms} 人"
            return group_total_hc, f"按常白班（{shift_names}）取全员为最大班人数 = {group_total_hc} 人"
        n_ms = max(1, math.ceil(group_total_hc / 3))
        return n_ms, f"原件未拆班次，保守按三班制折算最大班人数 ≈ ⌈{group_total_hc}/3⌉ = {n_ms} 人（供设计专篇核定）"

    # 1) 全厂最大班人数（用于男女厕所与妇女卫生室等生活用室）
    n_max_shift_all, shift_basis_all = _calc_group_max_shift(all_posts, total_hc)

    # 2) 车间生产接害总定员与最大班人数（自动剔除非接害行政人员，用于浴室、盥洗室与工作服更衣柜）
    if has_post_split and excluded_admin_hc > 0:
        exposed_ratio = sum(p.headcount_total for p in exposed_posts) / max(1, post_sum_all)
        workshop_total_hc = (
            max(1, round(total_hc * exposed_ratio))
            if (declared_total and abs(post_sum_all - total_hc) > 0)
            else sum(p.headcount_total for p in exposed_posts)
        )
        n_workshop_max_shift, workshop_shift_basis = _calc_group_max_shift(exposed_posts, workshop_total_hc)
        admin_excl_note = f"（已剔除非生产接害行政/营销/后勤岗位 {excluded_admin_hc} 人，车间生产接害定员 {workshop_total_hc} 人）"
    else:
        workshop_total_hc = total_hc
        n_workshop_max_shift = n_max_shift_all
        workshop_shift_basis = shift_basis_all
        admin_excl_note = ""

    # GBZ 1—2010 车间淋浴/盥洗折算计算人数 = ceil(0.93 * 车间生产接害最大班人数)
    n_calc = max(1, math.ceil(0.93 * n_workshop_max_shift))

    # 男女工最大班人数（修复二次乘比例缩水 Bug：有岗位级女工实数时按岗位班制直接求和！）
    post_f_entries = [p for p in all_posts if p.headcount_female is not None]
    if graph.project_headcount_female.is_present and graph.project_headcount_female.value is not None:
        female_total_real = int(graph.project_headcount_female.value)
        if is_single_day:
            n_female_max = min(n_max_shift_all, female_total_real)
        else:
            f_ratio = min(1.0, max(0.0, female_total_real / max(1, total_hc)))
            n_female_max = min(n_max_shift_all, math.ceil(n_max_shift_all * f_ratio)) if female_total_real > 0 else 0
        n_male_max = max(0, n_max_shift_all - n_female_max)
        gender_basis = f"按项目核定女工实数（全厂女工 {female_total_real} 人）计算全厂最大班男 {n_male_max} 人 / 女 {n_female_max} 人"
    elif post_f_entries:
        female_total_real = sum(int(p.headcount_female or 0) for p in post_f_entries)
        scale_f = (total_hc / post_sum_all) if (declared_total and post_sum_all > 0 and abs(post_sum_all - total_hc) > 0) else 1.0
        if is_single_day:
            f_on_shift = float(female_total_real) * scale_f
        else:
            f_on_shift = sum(
                int(p.headcount_female or 0) * _shift_divisor(p.shift_name, graph.work_shifts)
                for p in post_f_entries
            ) * scale_f
        n_female_max = min(n_max_shift_all, math.ceil(f_on_shift)) if female_total_real > 0 else 0
        n_male_max = max(0, n_max_shift_all - n_female_max)
        gender_basis = f"按各岗位班制女工实数直接核算（全厂女工 {female_total_real} 人，常白班按100%计），全厂最大班男 {n_male_max} 人 / 女 {n_female_max} 人"
    else:
        if n_max_shift_all >= 2:
            n_female_max = max(1, round(n_max_shift_all * 0.25))
            n_male_max = max(1, n_max_shift_all - n_female_max)
        else:
            n_male_max, n_female_max = 1, 0
        gender_basis = f"现阶段建设单位尚未明确男女工实数，暂按工业常规 75%:25% 估算最大班男 {n_male_max} 人 / 女 {n_female_max} 人（供设计专篇核定参考）"

    grade_num = _parse_hygiene_grade_num(hygiene_grade)

    # 1. 车间浴室淋浴器（严格对照 GBZ 1—2010 表10：1级3人/个、2级6人/个、3级9人/个、4级12人/个）
    shower_div = {1: 3, 2: 6, 3: 9, 4: 12}[grade_num]
    shower_min = max(1, math.ceil(n_calc / shower_div))
    shower_rule_txt = {
        1: "1级车间：3人/个淋浴器（GBZ 1—2010 表10）",
        2: "2级车间：6人/个淋浴器（GBZ 1—2010 表10）",
        3: "3级车间：9人/个淋浴器（GBZ 1—2010 表10）",
        4: "4级车间：12人/个淋浴器（GBZ 1—2010 表10，按需配置）",
    }[grade_num]

    # 2. 盥洗室水龙头（GBZ 1—2010 §7.2.4）
    faucet_div = 30 if grade_num <= 2 else 40
    faucet_rec_div = 20 if grade_num <= 2 else 30
    faucet_min = max(1, math.ceil(n_calc / faucet_div))
    faucet_rec = max(faucet_min, math.ceil(n_calc / faucet_rec_div))
    faucet_rule_txt = (
        "1~2级车间：20~30人/个水龙头（配肥皂/洗手液及干手设施）"
        if grade_num <= 2
        else "3~4级车间：30~40人/个水龙头"
    )

    # 3. 更/存衣室与存衣柜（GBZ 1—2010 §7.2.3，按生产接害定员配工作服更衣柜）
    locker_mode = {
        1: f"便服室与工作服室分室隔离设置（含通风/烘干），按生产接害定员配 {workshop_total_hc} 套双室分柜",
        2: f"便服与工作服分室或同室分柜存放，按生产接害定员配 {workshop_total_hc} 套双格更衣柜",
        3: f"同室分柜或独立单人存衣柜，按生产接害定员配 {workshop_total_hc} 套",
        4: f"单人存衣柜，按生产接害定员配 {workshop_total_hc} 套",
    }[grade_num]

    # 4. 男厕蹲位 + 小便器（GBZ 1—2010 §7.3.4）
    if n_male_max <= 0:
        male_squat = 0
    elif n_male_max <= 100:
        male_squat = math.ceil(n_male_max / 25)
    else:
        male_squat = 4 + math.ceil((n_male_max - 100) / 50)
    male_urinal = male_squat  # 小便器数量不少于蹲位数

    # 5. 女厕蹲位（GBZ 1—2010 §7.3.4）
    if n_female_max <= 0:
        female_squat = 0
    elif n_female_max <= 100:
        female_squat = math.ceil(n_female_max / 15)
    else:
        female_squat = 7 + math.ceil((n_female_max - 100) / 30)

    # 6. 妇女卫生室触发判定（GBZ 1—2010 §7.4）
    if n_female_max > 100:
        women_room_verdict = f"必设独立妇女卫生室（最大班女工 {n_female_max} 人 > 100 人，设温水箱、冲洗器及休息设施）"
    elif n_female_max >= 40:
        women_room_verdict = f"须设简易温水箱及冲洗器（最大班女工 {n_female_max} 人处于 40~100 人区间）"
    else:
        women_room_verdict = f"不强制单设独立妇女卫生室（最大班女工 {n_female_max} 人 < 40 人，依托女厕做好洁净与经期关怀）"

    has_aux = len(graph.auxiliary_facilities) > 0
    actual_showers, has_bath_entry = extract_existing_shower_count(graph)
    aux_note = (
        f"厂区已登记 {len(graph.auxiliary_facilities)} 项辅助用室设施，须在设计专篇复核器具实配数量不低于本核算底线"
        if has_aux
        else "须在初步设计及防护设施设计专篇中按本核算器具底线落实配置"
    )
    if actual_showers is not None and actual_showers < shower_min and grade_num <= 2:
        shower_status_note = f"不符合（现有厂区登记淋浴器仅 {actual_showers} 个 < 核算底线 {shower_min} 个，须纳入“以新带老”增设补齐）"
    elif has_aux and not has_bath_entry and grade_num <= 2:
        shower_status_note = f"待增设补齐（厂区现未设员工淋浴室，须按本核算底线增设不少于 {shower_min} 个淋浴器）"
    else:
        shower_status_note = aux_note

    faucet_disp = (
        f"最少 {faucet_min} 个（推荐 {faucet_rec} 个）"
        if faucet_min == faucet_rec
        else f"最少 {faucet_min} 个（推荐 {faucet_min}~{faucet_rec} 个）"
    )

    summary_dict: dict[str, str] = {
        "total_headcount": str(total_hc),
        "workshop_exposed_headcount": str(workshop_total_hc),
        "excluded_admin_headcount": str(excluded_admin_hc),
        "max_shift_headcount": str(n_workshop_max_shift),
        "plant_max_shift_headcount": str(n_max_shift_all),
        "calc_base_headcount": str(n_calc),
        "male_max_shift": str(n_male_max),
        "female_max_shift": str(n_female_max),
        "hygiene_grade": hygiene_grade,
        "headcount_source": f"{hc_source}{admin_excl_note}",
        "shift_basis": workshop_shift_basis,
        "gender_basis": gender_basis,
        "women_room_verdict": women_room_verdict,
        "shower_min_required": str(shower_min),
        "actual_showers": str(actual_showers) if actual_showers is not None else "",
    }

    rows: list[list[str]] = [
        [
            "1",
            "车间浴室（淋浴器）",
            f"车间生产接害折算人数按 0.93×{n_workshop_max_shift} 向上取整得 {n_calc} 人{admin_excl_note}；卫生特征 {hygiene_grade}（GBZ 1—2010 §7.2.2、表10）",
            shower_rule_txt,
            f"最少 {shower_min} 个",
            shower_status_note,
        ],
        [
            "2",
            "盥洗室（水龙头）",
            f"车间生产接害折算人数 {n_calc} 人；卫生特征 {hygiene_grade}（GBZ 1—2010 §7.2.4）",
            faucet_rule_txt,
            faucet_disp,
            aux_note,
        ],
        [
            "3",
            "更/存衣室与存衣柜",
            f"生产接害定员 {workshop_total_hc} 人{admin_excl_note}；卫生特征 {hygiene_grade}（GBZ 1—2010 §7.2.3）",
            f"{grade_num}级车间工作服与便服存放制式要求",
            locker_mode,
            "确保更衣室良好通风，严禁工作服与便服混放交叉污染",
        ],
        [
            "4",
            "男厕所（蹲位+小便器）",
            f"全厂最大班男工 {n_male_max} 人（GBZ 1—2010 §7.3.4）",
            "≤100人按25人/蹲位，>100人每增50人增1蹲位；小便器与蹲位等数",
            f"蹲位最少 {male_squat} 个 + 小便器最少 {male_urinal} 个",
            "与作业点距离不宜过远，设机械排风及洗手设施",
        ],
        [
            "5",
            "女厕所（蹲位）",
            f"全厂最大班女工 {n_female_max} 人（GBZ 1—2010 §7.3.4）",
            "≤100人按15人/蹲位，>100人每增30人增1蹲位",
            f"蹲位最少 {female_squat} 个",
            gender_basis,
        ],
        [
            "6",
            "妇女卫生室",
            f"全厂最大班女工 {n_female_max} 人（GBZ 1—2010 §7.4）",
            ">100人必设；40~100人设简易冲洗器；<40人不强制单设",
            women_room_verdict,
            "按投产实际女职工实数动态复核",
        ],
    ]

    return summary_dict, rows


# =====================================================================
# 5B. 6 大法定科目《职业病防治“三同时”专项经费概算构成表》
# =====================================================================

def _build_ehs_investment_categories(
    graph: CanonicalProjectGraph,
) -> tuple[tuple[str, str], ...]:
    """按项目真实环保防护与热源设备构成动态生成 6 大法定科目建设内容明细，杜绝无中生有设施。"""
    pf_blob = " ".join(f"{pf.category} {pf.name} {pf.technical_params or ''}" for pf in graph.protection_facilities)
    eq_blob = " ".join(f"{e.name} {e.specification or ''}" for e in graph.equipment)
    ut_blob = " ".join(f"{u.system_type} {u.description}" for u in graph.utilities)
    all_eng = f"{pf_blob} {eq_blob} {ut_blob}"

    cat1_parts: list[str] = ["密闭投料/局部排风罩"]
    if any(k in all_eng for k in ("袋式", "布袋", "脉冲除尘", "滤筒", "集尘")):
        cat1_parts.append("除尘净化装置")
    if any(k in all_eng for k in ("酸碱", "碱洗", "喷淋塔", "水洗塔", "吸收塔")):
        cat1_parts.append("酸碱尾气吸收净化装置")
    if any(k in all_eng for k in ("活性炭", "RTO", "RRTO", "焚烧", "冷凝", "有机废气")):
        cat1_parts.append("有机废气净化装置")
    cat1_parts.append("车间全面/事故排风系统")

    if any(k in eq_blob for k in ("反应釜", "聚合釜", "合成釜", "搅拌釜")):
        heat_desc = "高温反应釜及热媒管道保温绝热"
    elif any(k in eq_blob for k in ("挤出", "注塑", "烘箱", "烘料", "模温")):
        heat_desc = "高温挤出/加热烘箱及热模管道保温绝热"
    else:
        heat_desc = "产热设备及热媒/蒸汽管道保温绝热"

    return (
        ("防尘防毒通风净化设施", "、".join(cat1_parts)),
        ("防噪减振与防暑隔热设施", f"高噪机泵/风机/加工设备减振基础、隔声罩与消声器、{heat_desc}、控制室空调降温系统"),
        (
            "应急救援喷淋洗眼与有毒气体检测报警联锁系统",
            "固定式及便携式有毒/可燃气体检测报警仪、事故排风联锁控制、15m服务半径冲淋洗眼器、SCBA与急救药箱",
        ),
        (
            "辅助卫生用室建设配套",
            "按车间卫生特征分级建设的浴室淋浴设施、分室/分柜更衣室、盥洗室、男女卫生间及工间休息饮水设施",
        ),
        (
            "个体防护装备与 GBZ 158 警示标识告知卡",
            "GB 2890 对应型号滤毒盒防毒面具、KN95防尘口罩、SNR防噪耳塞、防化服护目镜及公告栏/告知卡/警示标识",
        ),
        (
            "职业卫生“三同时”评价检测与上岗前健康检查培训经费",
            "预评价、防护设施设计专篇、竣工控制效果评价、投产后年度定期检测、上岗前职业健康检查及专项培训",
        ),
    )


def build_ehs_investment_schedule_rows(
    graph: CanonicalProjectGraph,
    has_toxic_alarm: bool,
) -> tuple[str, list[list[str]]]:
    """生成 6 大法定科目《职业病防治“三同时”专项经费概算构成表》（严守诚实底线，绝不捏造核定总额）。

    返回 `(summary_note, table_rows)`。
    列序：`[序号, 专项经费科目, 核心建设/购置内容明细, 估算金额(万元), 占专项经费比例, 核定口径与说明]`。
    """
    categories = _build_ehs_investment_categories(graph)
    weights = (
        (Decimal("0.36"), Decimal("0.14"), Decimal("0.18"), Decimal("0.12"), Decimal("0.08"), Decimal("0.12"))
        if has_toxic_alarm
        else (Decimal("0.40"), Decimal("0.18"), Decimal("0.08"), Decimal("0.14"), Decimal("0.08"), Decimal("0.12"))
    )

    ehs_inv_raw = (
        graph.ehs_investment_wan.value
        if graph.ehs_investment_wan.is_present
        and graph.ehs_investment_wan.value is not None
        and float(graph.ehs_investment_wan.value) > 0
        else None
    )
    total_inv_raw = (
        graph.total_investment_wan.value
        if graph.total_investment_wan.is_present
        and graph.total_investment_wan.value is not None
        and float(graph.total_investment_wan.value) > 0
        else None
    )
    risk_lvl = (
        str(graph.enterprise.risk_level.value)
        if graph.enterprise.risk_level.is_present and graph.enterprise.risk_level.value
        else ""
    )

    rows: list[list[str]] = []

    if ehs_inv_raw is not None:
        # 情况一：原件已核实职业病防治专项经费 -> 严格按权重拆分且总和精确等于 ehs_investment_wan
        total_dec = Decimal(str(ehs_inv_raw)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        allocated: list[Decimal] = [
            (total_dec * w).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) for w in weights
        ]
        diff = total_dec - sum(allocated)
        allocated[0] += diff  # 将四舍五入尾差吸收至权重最大的第 1 科目，确保总计严丝合缝

        for idx, ((cat_name, detail), amt, w) in enumerate(zip(categories, allocated, weights), start=1):
            rows.append(
                [
                    str(idx),
                    cat_name,
                    detail,
                    f"{amt:.2f}",
                    f"{(w * 100):.1f}%",
                    "分项比例为行业工程估算参考值，具体金额以初步设计概算为准，专款专用",
                ]
            )

        ratio_note = ""
        if total_inv_raw is not None:
            pct = float(total_dec) / float(total_inv_raw) * 100.0
            ratio_note = f"，占项目总投资（{total_inv_raw:g} 万元）的 {pct:.2f}%"
        rows.append(
            [
                "合计",
                "职业病防治专项经费总计（已核实总额）",
                "纳入项目工程建设总概算独立保障，施工与验收阶段据实结算",
                f"{total_dec:.2f}",
                "100.0%",
                f"总额对齐建设单位核定专项经费 {total_dec:.2f} 万元{ratio_note}；分项比例为行业工程估算参考值，具体金额以初步设计概算为准",
            ]
        )
        summary_note = (
            f"项目已核实职业病防治专项经费总额 {total_dec:.2f} 万元{ratio_note}；"
            "分项比例为行业工程估算参考值，具体金额以初步设计概算为准（各分项之和与核定总额保持守恒）。"
        )
        return summary_note, rows

    # 情况二：原件未单列 ehs_investment_wan -> 绝不捏造虚假已核定总金额！
    if "严重" in risk_lvl:
        low_rate, high_rate, rate_label = Decimal("0.015"), Decimal("0.030"), "严重类行业经验费率 1.5%~3.0%"
    elif "较重" in risk_lvl:
        low_rate, high_rate, rate_label = Decimal("0.012"), Decimal("0.020"), "较重类行业经验费率 1.2%~2.0%"
    else:
        low_rate, high_rate, rate_label = Decimal("0.008"), Decimal("0.015"), "一般类行业经验费率 0.8%~1.5%"

    if total_inv_raw is not None:
        tot_inv_dec = Decimal(str(total_inv_raw))
        ref_low = (tot_inv_dec * low_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        ref_high = (tot_inv_dec * high_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        for idx, ((cat_name, detail), w) in enumerate(zip(categories, weights), start=1):
            c_low = (ref_low * w).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            c_high = (ref_high * w).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            rows.append(
                [
                    str(idx),
                    cat_name,
                    detail,
                    f"参考区间 {c_low:.2f}~{c_high:.2f}",
                    f"{(w * 100):.1f}%",
                    "分项比例为行业工程估算参考值，具体金额以初步设计概算为准（原件未单列专项经费）",
                ]
            )
        rows.append(
            [
                "合计",
                "建议概算参考区间（未核定）",
                f"基于项目总投资 {total_inv_raw:g} 万元按{rate_label}推算",
                f"{ref_low:.2f}~{ref_high:.2f}（建议参考区间）",
                "100.0%",
                "原件未单列职业病防治专项经费，须在初步设计概算中分科目单列核定",
            ]
        )
        summary_note = (
            f"原件未单列职业病防治专项经费总额，严禁虚构核定数；现基于项目总投资 {total_inv_raw:g} 万元按{rate_label}，"
            f"提出建议概算参考区间 {ref_low:.2f}~{ref_high:.2f} 万元（分项比例为行业工程估算参考值，具体金额以初步设计概算为准）。"
        )
        return summary_note, rows

    # 情况三：总投资与专项经费均缺失 -> 如实标注待初步设计核定，不捏造任何金额
    for idx, ((cat_name, detail), w) in enumerate(zip(categories, weights), start=1):
        rows.append(
            [
                str(idx),
                cat_name,
                detail,
                "待初步设计概算核定",
                f"{(w * 100):.1f}%",
                "分项比例为行业工程估算参考值，具体金额以初步设计概算为准",
            ]
        )
    rows.append(
        [
            "合计",
            "建议概算参考口径（待核定）",
            f"建议按工程总投资的{rate_label}专项计列",
            "待初步设计概算单列核定",
            "100.0%",
            "须在初步设计概算中分科目单列核定并保障专款专用",
        ]
    )
    summary_note = (
        f"原件暂未提供项目总投资及职业病防治专项经费数额，建议在初步设计阶段按{rate_label}分 6 大法定科目单列核定（分项比例为行业工程估算参考值，具体金额以初步设计概算为准）。"
    )
    return summary_note, rows


# =====================================================================
# 6. 通用公用辅助及环保治理单元职业病危害深度辨识（T_PUBLIC_UTILITY_HAZARDS）
# =====================================================================

def _clean_hz_names(names: list[str], limit: int = 5) -> list[str]:
    out: list[str] = []
    for nm in names:
        c = strip_gbz_footnote_suffix(_strip_dust_fraction_suffix((nm or "").strip()))
        if c and c not in out:
            out.append(c)
            if len(out) >= limit:
                break
    return out


def _pick_project_hazards_by_keywords(
    hazards: list[EvaluatedHazardFactor],
    keywords: tuple[str, ...],
    *,
    category: str | None = None,
    limit: int = 4,
) -> list[str]:
    matched: list[str] = []
    ordered = [h for h in hazards if h.is_focus_hazard] + [h for h in hazards if not h.is_focus_hazard]
    for h in ordered:
        if category and h.category != category:
            continue
        cname = strip_gbz_footnote_suffix(h.canonical_name)
        if any(kw in cname for kw in keywords) and cname not in matched:
            matched.append(cname)
            if len(matched) >= limit:
                break
    return matched


def project_uses_rto_or_incinerator(graph: CanonicalProjectGraph) -> bool:
    """严格基于项目自身工程清单判定是否涉及 RTO/焚烧炉（避免既有全厂概述误染非 RTO 改扩建子项目）。"""
    rto_kws = ("RTO", "RRTO", "蓄热", "催化燃烧", "焚烧")
    non_rto_kws = ("活性炭", "冷凝", "喷淋", "水洗", "碱洗", "袋式除尘", "布袋")
    own_blob = " ".join(
        [
            *(f"{pf.category} {pf.name} {pf.technical_params or ''}" for pf in graph.protection_facilities),
            *(eq.name or "" for eq in graph.equipment),
            *(b.name or "" for b in graph.buildings),
            *(u.name or "" for u in graph.evaluation_units if u.is_in_scope),
            *(f"{pl.name} {pl.process_overview}" for pl in graph.process_lines),
        ]
    )
    if any(k in own_blob for k in rto_kws):
        return True
    if (graph.protection_facilities or graph.equipment) and any(k in own_blob for k in non_rto_kws):
        return False
    ut_blob = " ".join(f"{u.system_type} {u.description}" for u in graph.utilities)
    return any(k in ut_blob for k in rto_kws) and not re.search(
        r"(?:不并入|不接入|未设|不设|无|不涉及)[^。；\n]{0,12}(?:RTO|焚烧)", ut_blob
    )


def build_public_utility_hazard_rows(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
) -> list[list[str]]:
    """通用公用辅助及环保治理单元深度辨识引擎（零过拟合，100% 由底座真实实体自适应驱动）。

    扫描 `graph.utilities`、公辅类 `evaluation_units`、公辅类 `buildings`、`equipment`、`protection_facilities` 与 `workforce_posts`，
    输出 6 列：`[序号, 公辅/环保单元名称, 主要设备或工艺操作, 识别出的主要职业病危害因素, 产生机理与接触方式(巡检/加药/装卸), 工程与管理控制要求]`。
    """
    rows: list[list[str]] = []
    covered_util_indices: set[int] = set()

    ordered_hz = [h for h in hazards if h.is_focus_hazard] + [h for h in hazards if not h.is_focus_hazard]
    chem_hz_names = _clean_hz_names(
        [h.canonical_name for h in ordered_hz if h.category == "化学有害因素" and h.canonical_name not in ("硫化氢", "氨")],
        limit=6,
    )
    dust_hz_names = _clean_hz_names(
        [h.canonical_name for h in ordered_hz if h.category == "粉尘"],
        limit=4,
    )
    acid_alkali_hz = _pick_project_hazards_by_keywords(
        hazards,
        ("氟化氢", "氯化氢", "盐酸", "硫酸", "硝酸", "磷酸", "氢氧化钠", "氢氧化钾", "氨", "二氧化硫", "氮氧化物"),
        limit=4,
    )
    voc_hz = _clean_hz_names(
        [
            h.canonical_name
            for h in ordered_hz
            if h.category == "化学有害因素"
            and not _is_inorganic_chemical(h.canonical_name)
            and not any(s in h.canonical_name for s in ("氢氧化钠", "氢氧化钾", "六氟磷酸锂", "氟及其化合物", "锰及其", "锑及其", "六价铬", "三氧化铬"))
        ],
        limit=4,
    )

    eq_names = list(dict.fromkeys(e.name.strip() for e in graph.equipment if e.name and e.name.strip()))
    bldg_names = list(dict.fromkeys(b.name.strip() for b in graph.buildings if b.name and b.name.strip()))
    unit_names = list(
        dict.fromkeys(u.name.strip() for u in graph.evaluation_units if u.is_in_scope and u.name and u.name.strip())
    )
    pf_items = [pf for pf in graph.protection_facilities if pf.name and pf.name.strip()]
    post_items = [p for p in graph.workforce_posts if p.post_name]
    mat_blob = " ".join(f"{m.name} {m.composition_pct or ''}" for m in graph.materials)

    _neg_util_rx = re.compile(
        r"依托市政|委托园区处理|园区集中处理|厂外依托|无需自建|不新增|无独立|未设(?:污水|锅炉|冷却塔|RTO)|不涉及(?:污水站|污水处理|锅炉|RTO)|不设(?:污水|锅炉|冷却塔|RTO)"
    )

    def _is_active_utility(ut) -> bool:
        blob = f"{ut.system_type} {ut.description} {getattr(ut, 'key_parameters', '') or ''}"
        if _neg_util_rx.search(blob) and not any(k in blob for k in ("厂内收集池", "事故应急池", "依托现有站内")):
            return False
        return True

    def _match_utilities(kws: tuple[str, ...]) -> list:
        type_hits: list = []
        desc_hits: list = []
        for idx_u, ut in enumerate(graph.utilities):
            if not _is_active_utility(ut):
                continue
            if any(k in (ut.system_type or "") for k in kws):
                covered_util_indices.add(idx_u)
                type_hits.append(ut)
                continue
            cleaned_desc = re.sub(r"拟建项目辅助装置主要包括[^。；;\n]*", "", ut.description or "")
            desc_blob = f"{cleaned_desc} {' '.join(ut.involved_chemicals_or_fuels)}"
            if any(k in desc_blob for k in kws):
                covered_util_indices.add(idx_u)
                desc_hits.append(ut)
        return type_hits + desc_hits

    def _pick_util_title(uts: list, title_kws: tuple[str, ...], fallback: str) -> str:
        for ut in uts:
            st = (ut.system_type or "").strip()
            if st and any(k in st for k in title_kws):
                return st
        return fallback

    def _match_strings(pool: list[str], kws: tuple[str, ...], limit: int = 4) -> list[str]:
        out: list[str] = []
        for s in pool:
            if any(k in s for k in kws) and s not in out:
                out.append(s)
                if len(out) >= limit:
                    break
        return out

    def _add_row(unit_label: str, equip_ops: str, hz_list: list[str], mech_mode: str, controls: str) -> None:
        cleaned_hz = _clean_hz_names(hz_list, limit=6) or ["噪声"]
        rows.append(
            [
                str(len(rows) + 1),
                unit_label,
                equip_ops,
                "、".join(cleaned_hz),
                mech_mode,
                controls,
            ]
        )

    # 1. 供热系统（蒸汽锅炉 / 导热油炉 / 模温热媒系统）
    heat_kws = ("锅炉", "导热油", "热媒", "蒸汽发生器", "供热", "热风炉", "模温机")
    heat_uts = _match_utilities(("锅炉", "导热油", "热媒", "供热", "蒸汽"))
    heat_eqs = _match_strings(eq_names, heat_kws)
    heat_bldgs = _match_strings(bldg_names, ("锅炉", "导热油", "热媒", "供热"))
    heat_units = _match_strings(unit_names, ("供热", "锅炉", "热媒"))
    if heat_uts or heat_eqs or heat_bldgs or heat_units:
        heat_blob = " ".join(
            [f"{u.system_type} {u.description} {' '.join(u.involved_chemicals_or_fuels)}" for u in heat_uts]
            + heat_eqs
            + heat_bldgs
        )
        is_fuel_boiler = any(k in heat_blob for k in ("锅炉", "燃气", "天然气", "燃油", "燃煤", "热风炉"))
        u_title = (
            heat_bldgs[0]
            if heat_bldgs
            else _pick_util_title(
                heat_uts,
                heat_kws,
                "供热及热媒加热单元" if is_fuel_boiler else "模温/蒸汽换热辅机单元",
            )
        )
        param_hint = next((u.key_parameters for u in heat_uts if u.key_parameters), None)
        eq_desc_parts = heat_eqs or ([u.system_type for u in heat_uts[:2]]) or ["热媒循环及蒸汽供热管网"]
        eq_ops = "、".join(eq_desc_parts[:3]) + (f"（{param_hint}）" if param_hint else "") + "运行巡检与排污切换"
        if is_fuel_boiler:
            h_factors = ["高温", "噪声", "一氧化碳", "氮氧化物"]
            if any(k in heat_blob for k in ("燃煤", "重油", "柴油")):
                h_factors.append("二氧化硫")
            mech = "燃料燃烧过程伴生微量一氧化碳与氮氧化物，炉体及热媒管线散发热辐射与燃烧器/循环泵流体噪声；司炉或公用工定时巡检、点火及排污操作时接触"
            ctrl = "炉体与高温管线敷设绝热保温层（外表面≤50℃），燃气调压及锅炉间设可燃气体/CO报警联锁机械排风，巡检佩戴防噪耳塞"
        else:
            h_factors = ["高温", "噪声"]
            mech = "电加热模温机或外供低压蒸汽换热管路持续散发生产性热辐射与循环泵机械噪声（无燃料燃烧烟气）；操作及公用工巡检调温时接触"
            ctrl = "换热器、模温机及蒸汽阀门管路包覆保温隔热层并设防烫警示，保持区域机械排风散热，巡检规范佩戴护听器"
        _add_row(u_title, eq_ops, h_factors, mech, ctrl)

    # 2. 空压、制氮及真空气源系统（严禁因 system_type 默认类别词“空压制氮与供气系统”误触发氮气窒息）
    air_uts = _match_utilities(("空压", "压缩空气", "制氮", "供气", "氮气", "空分"))
    air_eqs = _match_strings(eq_names, ("空压机", "空气压缩机", "制氮", "储气罐", "冷干机", "真空泵", "氮气"))
    air_bldgs = _match_strings(bldg_names, ("空压", "制氮", "氮气", "气站"))
    air_units = _match_strings(unit_names, ("供气", "空压", "制氮", "液氮", "氮气"))
    if air_uts or air_eqs or air_bldgs or air_units:
        air_desc_blob = " ".join(
            [f"{u.description} {' '.join(u.involved_chemicals_or_fuels)}" for u in air_uts]
            + air_eqs
            + air_bldgs
            + air_units
        )
        has_n2 = any(k in air_desc_blob for k in ("制氮", "氮气", "液氮")) and not re.search(
            r"(?:无|不设|未设|不含|不使用)[^。；;，,]{0,8}(?:制氮|氮气|液氮)",
            air_desc_blob,
        )
        u_title = (
            "空压与制氮供气站"
            if has_n2
            else _pick_util_title(
                air_uts,
                ("空压", "压缩空气", "供气"),
                "压缩空气/真空气源系统",
            )
        )
        eq_ops = "、".join((air_eqs or air_units or ["螺杆空压机及储气干燥组件"])[:4]) + "连续运转及冷凝水排放"
        h_factors = ["噪声"] + (["氮气（密闭空间泄漏单纯性窒息风险）"] if has_n2 else [])
        mech = (
            "空压机、真空泵及减压阀组高速气流脉动产生持续中高强度噪声"
            + ("，制氮或液氮汽化管路若在通风不良处微漏可致局部氧含量下降" if has_n2 else "")
            + "；公用动力工定时巡检抄表与排污时接触"
        )
        ctrl = (
            "空压机独立隔声机房布置并设减振垫与进排气消声器；巡检佩戴 SNR≥25 dB 防噪耳塞"
            + ("，室内制氮/氮气汇流区保持机械排风并配测氧监控" if has_n2 else "")
        )
        _add_row(u_title, eq_ops, h_factors, mech, ctrl)

    # 3. 循环冷却水、冷冻站与给水加药系统
    water_uts = _match_utilities(("供水", "给水", "给排水", "循环水", "冷却水", "冷冻", "制冷", "纯水", "软水", "脱盐水"))
    water_eqs = _match_strings(eq_names, ("循环水泵", "冷却塔", "冷水机", "冷冻机", "冰机", "纯水", "软水", "脱盐水"))
    water_bldgs = _match_strings(bldg_names, ("循环水", "水泵房", "冷冻", "制冷", "纯水", "软水"))
    water_units = _match_strings(unit_names, ("给水", "供冷", "制冷", "循环水"))
    if water_uts or water_eqs or water_bldgs or water_units:
        w_blob = " ".join(
            [f"{u.system_type} {u.description} {' '.join(u.involved_chemicals_or_fuels)}" for u in water_uts]
            + water_eqs
            + water_bldgs
            + water_units
        )
        u_title = water_bldgs[0] if water_bldgs else _pick_util_title(
            water_uts,
            ("供水", "给水", "给排水", "循环水", "冷却水", "冷冻", "制冷", "纯水", "软水"),
            "循环冷却水及制冷给水单元",
        )
        eq_ops = "、".join((water_eqs or water_bldgs or ["循环冷却水泵、冷却塔风机及水质稳定加药装置"])[:3]) + "运转及药剂投加"
        w_hz = ["噪声"]
        if any(k in w_blob for k in ("液氨", "氨制冷")):
            w_hz.insert(0, "氨")
        if any(k in w_blob for k in ("盐酸", "酸碱再生", "加酸")):
            w_hz.append("氯化氢及盐酸")
        if any(k in w_blob for k in ("烧碱", "液碱", "片碱", "氢氧化钠", "加碱")):
            w_hz.append("氢氧化钠")
        if any(k in w_blob for k in ("次氯酸", "加氯", "杀菌剂")):
            w_hz.append("氯气")
        mech = "大流量循环水泵、冷却塔风机及冷水压缩机组运转产生流体与机械噪声，循环水阻垢杀菌或纯水再生药剂人工配制投加时存在药液飞溅接触（定时巡检与间歇加药）"
        ctrl = "水泵设减振底座与柔性软接头，加药计量箱密闭加盖；人工配药加药佩戴防化学飞溅护目镜与耐酸碱手套，就近设冲洗水源"
        _add_row(u_title, eq_ops, w_hz, mech, ctrl)

    # 4. 废水收集调节与污水处理系统（仅实际存在厂内废水站/调节池/污水处理设施时生成，直排园区市政管网不凭空虚构）
    ww_uts = _match_utilities(("污水", "废水"))
    ww_eqs = _match_strings(eq_names, ("污水", "废水", "调节池", "生化", "厌氧", "中和池", "污泥压滤"))
    ww_bldgs = _match_strings(bldg_names, ("污水", "废水", "调节池", "事故池", "尾水收集池"))
    ww_units = _match_strings(unit_names, ("废水", "污水", "排水", "三废"))
    ww_posts = [p for p in post_items if any(k in f"{p.department_or_workshop} {p.post_name}" for k in ("污水", "废水", "三废", "环保"))]
    ww_desc_blob = " ".join(
        [f"{u.description} {' '.join(u.involved_chemicals_or_fuels)}" for u in ww_uts]
        + ww_eqs
        + ww_bldgs
        + ww_units
    )
    ww_pos_blob = re.sub(
        r"(?:无|不建|不设|未建|未设|不含|取消)[^。；;，,]{0,10}(?:污水站|污水处理站|废水处理站|调节池|生化池|中和池)",
        "",
        ww_desc_blob,
    )
    has_onsite_ww_station = bool(ww_eqs or ww_bldgs or ww_posts) or any(
        k in ww_pos_blob
        for k in ("污水站", "污水处理站", "废水处理站", "调节池", "生化", "厌氧", "中和池", "污泥压滤", "事故池", "碱洗废水", "酸性废水", "生产废水")
    )
    is_sewer_only = (
        not has_onsite_ww_station
        and bool(ww_uts)
        and any(k in ww_desc_blob for k in ("市政管网", "污水管网", "接管至", "依托当地污水管网", "污水处理厂集中处理"))
    )
    if has_onsite_ww_station or (
        (ww_uts or (ww_units and any(k in " ".join(ww_units) for k in ("废水", "污水", "三废"))))
        and not is_sewer_only
    ):
        ww_blob = f"{ww_desc_blob} " + " ".join(u.system_type for u in ww_uts)
        is_bio_sewage = any(k in ww_blob for k in ("污水", "生化", "厌氧", "调节池", "高浓度废水", "三废"))
        u_title = ww_bldgs[0] if ww_bldgs else _pick_util_title(ww_uts, ("污水", "废水"), "废水收集与污水处理站")
        eq_ops = "、".join((ww_eqs or ww_bldgs or ["废水调节池、酸碱中和加药及污泥压滤装置"])[:4]) + "加药调节、巡检与卸泥"
        ww_hz: list[str] = []
        if is_bio_sewage:
            ww_hz.extend(["硫化氢", "氨"])
        ww_hz.extend(acid_alkali_hz[:3])
        ww_hz.append("噪声")
        mech = (
            ("有机/综合废水集水调节与厌氧生化降解产生硫化氢、氨等有毒恶臭气体，" if is_bio_sewage else "生产酸性/含盐废水收集与中和处理过程存在残余酸雾挥发，")
            + "酸碱混凝药剂投加、提升泵/罗茨风机运转及板框压滤卸泥过程伴生药液飞溅与设备噪声（巡检、加药及压滤卸泥接触）"
        )
        ctrl = (
            "废水池体加盖密闭负压收集尾气接入除臭/碱洗塔，池区设固定式 H2S/可燃气体报警仪及 15 m 内冲淋洗眼器；"
            "清淤检修严格执行 GB 30871—2022 受限空间审批与正压 SCBA 防护"
        )
        _add_row(u_title, eq_ops, ww_hz, mech, ctrl)

    # 5. 工业废气收集净化及溶剂回收装置（喷淋塔 / 活性炭 / RTO / 冷凝回收 / 焊烟净化）
    exh_uts = _match_utilities(("废气", "尾气", "RTO", "焚烧", "喷淋", "水洗", "碱洗", "活性炭", "NMP回收"))
    exh_pfs = [
        pf.name
        for pf in pf_items
        if any(k in f"{pf.category} {pf.name} {pf.technical_params or ''}" for k in ("喷淋", "水洗", "碱洗", "吸收塔", "洗涤塔", "活性炭", "RTO", "RRTO", "催化燃烧", "蓄热", "焚烧", "焊烟净化", "有机废气", "冷凝回收"))
    ]
    exh_eqs = _match_strings(eq_names, ("水洗塔", "碱洗塔", "吸收塔", "喷淋塔", "洗涤塔", "活性炭", "RTO", "RRTO", "焚烧炉", "尾气风机", "NMP回收"))
    exh_bldgs = _match_strings(bldg_names, ("废气", "焚烧炉", "RTO", "吸收塔"))
    exh_units = _match_strings(unit_names, ("废气", "尾气"))
    # 若工艺或工程概述中明确配套活性炭吸附（如无独立 utilities 记录的挤出/涂装车间），同样忠实纳入
    proc_pf_blob = " ".join([pl.process_overview for pl in graph.process_lines])
    has_proc_carbon = "活性炭" in proc_pf_blob
    if exh_uts or exh_pfs or exh_eqs or exh_bldgs or exh_units or has_proc_carbon:
        uses_rto = project_uses_rto_or_incinerator(graph)
        exh_ut_texts = [
            f"{u.system_type} " + (
                re.sub(r"[^。；\n]*?(?:RTO|RRTO|焚烧炉)[^。；\n]*", "", u.description or "")
                if not uses_rto
                else (u.description or "")
            )
            for u in exh_uts
        ]
        exh_blob = " ".join(exh_ut_texts + exh_pfs + exh_eqs + exh_bldgs + exh_units + [proc_pf_blob])
        has_scrub = any(k in exh_blob for k in ("水洗", "碱洗", "喷淋", "吸收塔", "洗涤塔"))
        has_rto = uses_rto and any(k in exh_blob for k in ("RTO", "RRTO", "蓄热", "催化燃烧", "焚烧"))
        has_carb = "活性炭" in exh_blob
        has_nmp_rec = any(k in exh_blob for k in ("NMP回收", "冷凝回收"))
        dev_parts: list[str] = []
        ex_hz: list[str] = []
        mech_parts: list[str] = []
        ctrl_parts: list[str] = []
        if has_scrub:
            dev_parts.append("多级水洗/酸碱喷淋吸收塔及循环泵")
            ex_hz.extend(acid_alkali_hz or ["氢氧化钠", "氯化氢及盐酸"])
            mech_parts.append("循环吸收液配制加药与pH维护接触酸碱腐蚀介质及捕集尾气微漏")
            ctrl_parts.append("加药区 15 m 内设组合式冲淋洗眼器，佩戴防化面屏、耐酸碱手套与 E/B/K 型防毒面具")
        if has_rto:
            dev_parts.append("RTO/蓄热焚烧氧化炉及助燃引风系统")
            ex_hz.extend(voc_hz[:3] + ["高温", "氮氧化物", "一氧化碳"])
            mech_parts.append("高温焚烧炉体热辐射及燃烧氧化伴生微量 NOx、CO（外围巡检切换接触）")
            ctrl_parts.append("焚烧炉设超温/LEL联锁切断与绝热保温层")
        if has_carb or has_nmp_rec:
            dev_parts.append("冷凝回收系统" if has_nmp_rec and not has_carb else "活性炭吸附净化箱及排风机")
            ex_hz.extend(voc_hz[:3] or chem_hz_names[:2])
            mech_parts.append("排风机日常巡检接触气动噪声，定期更换饱和活性炭/冷凝液排放时易接触脱附有机蒸气")
            ctrl_parts.append("负压状态下拆换废活性炭并密闭入危废库，作业佩戴 GB 2890 有机气体防毒面具")
        if not dev_parts:
            dev_parts.append("工业废气负压收集与净化引风装置")
            ex_hz.extend((chem_hz_names or voc_hz)[:3])
            mech_parts.append("引风机连续运转产生流体噪声，管道法兰与净化器巡检维护接触捕集废气")
            ctrl_parts.append("保持系统负压运行，引风机设减振隔声，检修佩戴防毒面具与护听器")
        ex_hz.append("噪声")
        eq_sample_note = f"（含{'、'.join((exh_eqs or exh_pfs)[:2])[:36]}）" if (exh_eqs or exh_pfs) else ""
        _add_row(
            exh_uts[0].system_type if exh_uts else "工业废气收集净化环保单元",
            "、".join(dev_parts) + eq_sample_note,
            ex_hz,
            "；".join(mech_parts),
            "；".join(ctrl_parts) + "；风机基础减振降噪",
        )

    # 6. 粉尘除尘净化与卸灰清理单元（仅当存在袋式/滤筒/旋风/微粉收集装置时生成）
    dust_pfs = [
        pf.name
        for pf in pf_items
        if any(k in f"{pf.category} {pf.name}" for k in ("袋式除尘", "布袋除尘", "脉冲除尘", "滤筒除尘", "旋风除尘", "集尘器", "微粉收集", "除尘装置"))
    ]
    dust_eqs = _match_strings(eq_names, ("袋式除尘", "布袋除尘", "脉冲除尘", "滤筒除尘", "集尘器", "除尘器", "微粉收集"))
    if dust_pfs or dust_eqs:
        d_devs = list(dict.fromkeys([*dust_eqs, *dust_pfs]))
        d_hz = (dust_hz_names[:3] or ["其他粉尘"]) + ["噪声"]
        _add_row(
            "粉尘收集除尘与灰斗卸灰单元",
            f"{'、'.join(d_devs[:3])[:48]}脉冲反吹清灰、灰斗卸灰及转运",
            d_hz,
            "压缩空气脉冲反吹与引风机高速运转产生噪声，灰斗定期卸灰打包及密封检查时易产生二次扬尘（间歇卸灰与日常压差巡检接触）",
            "灰斗卸料口采用星型卸灰阀或密闭软连接吨袋接灰，严禁敞口干式倾倒；卸灰操作规范佩戴 GB 2626—2019 KN95/KP95 防尘口罩与防噪耳塞",
        )

    # 7. 危废/固废暂存库及废包装容器清洗处置单元
    waste_uts = _match_utilities(("固废", "危废", "废液"))
    waste_bldgs = _match_strings(bldg_names, ("危废", "固废", "固体废弃物", "废液", "洗桶", "空桶"))
    waste_units = _match_strings(unit_names, ("固废", "危废", "洗桶"))
    waste_posts = [p for p in post_items if any(k in f"{p.department_or_workshop} {p.post_name}" for k in ("洗桶", "危废", "固废"))]
    if waste_uts or waste_bldgs or waste_units or waste_posts:
        has_drum_wash = any("洗桶" in x for x in [*waste_bldgs, *waste_units, *(p.post_name for p in waste_posts)])
        u_title = (
            "洗桶车间及危废固废暂存单元"
            if has_drum_wash
            else (waste_bldgs[0] if waste_bldgs else "危险废物及一般工业固废暂存库")
        )
        w_hz = (chem_hz_names[:3] or dust_hz_names[:2]) + ["噪声"]
        if has_drum_wash:
            eq_ops = "废包装桶自动/高压清洗线、残液抽吸归集及危废暂存库叉车出入库装卸"
            mech = "包装空桶清洗过程高压水射流与输送辊道产生高强度噪声，桶内残余化学品挥发或随水雾逸散；危废分类入库装卸时接触微量残气"
            ctrl = "洗桶工位设局部负压排风接入尾气洗涤系统并配防飞溅隔声挡板，设冲淋洗眼器；危废库防渗围堰+防爆机械排风，佩戴防毒面具、耐腐手套及防噪耳塞"
        else:
            eq_ops = "废活性炭、废包装桶/袋、过滤残渣或废液桶密封分类暂存与叉车装卸转运"
            mech = "沾染化学品的废包装物、废吸附介质或废液在暂存及委外装车搬运时存在微量残余挥发物逸散与叉车作业噪声（间歇出入库点检装卸接触）"
            ctrl = "危废暂存库设置防渗漏托盘/围堰、独立防爆机械排风与VOCs除臭净化，危险废物密闭加盖张贴标签，装卸搬运佩戴对应防毒半面罩与防护手套"
        _add_row(u_title, eq_ops, w_hz, mech, ctrl)

    # 8. 分析化验室、品保质检及研发试验单元
    lab_uts = _match_utilities(("化验", "实验", "质检", "分析", "检测"))
    lab_eqs = _match_strings(eq_names, ("试验机", "试验箱", "拉力", "粘度", "色谱", "光度", "滴定", "天平", "熔融指数", "硬度计", "三次元", "通风柜"))
    lab_bldgs = _match_strings(bldg_names, ("化验", "实验", "质检", "分析", "研发"))
    lab_units = _match_strings(unit_names, ("化验", "分析", "实验", "质检"))
    lab_posts = [p for p in post_items if re.search(r"化验|品保|品管|质检|品质|QC|实验|检验|试验", f"{p.department_or_workshop} {p.post_name}", re.IGNORECASE)]
    if lab_uts or lab_eqs or lab_bldgs or lab_units or lab_posts:
        lab_blob = " ".join(lab_eqs + lab_bldgs + lab_units + [f"{p.department_or_workshop} {p.post_name}" for p in lab_posts])
        is_wet_chem_lab = any(k in lab_blob for k in ("化验", "分析室", "通风柜", "滴定", "色谱")) or (bool(chem_hz_names) and not bool(lab_eqs))
        u_title = lab_units[0] if lab_units else (lab_bldgs[0] if lab_bldgs else ("分析化验与质量控制室" if is_wet_chem_lab else "原料及成品物性检验试验室"))
        if is_wet_chem_lab:
            eq_ops = "、".join((lab_eqs or ["实验室通风柜、精密分析仪器及在线取样器"])[:4]) + "中控取样、试剂配制与理化滴定分析"
            l_hz = (chem_hz_names[:4] or ["异丙醇"]) + (["噪声"] if lab_eqs else [])
            mech = "装置在线取样、样品前处理稀释、挥发性有机/酸碱分析试剂移液与加热消解过程逸散微量化学蒸气（取样及通风柜前间歇操作接触）"
            uses_strong_polar_solvent = any(k in " ".join(chem_hz_names) for k in ("吡咯烷酮", "二甲基甲酰胺", "二甲基乙酰胺", "二异氰酸酯"))
            glove_spec = "丁基/氟橡胶耐溶剂防化手套" if uses_strong_polar_solvent else "丁腈/耐酸耐溶剂防化手套"
            ctrl = f"挥发性及酸碱试剂操作一律在实验室通风柜内进行（调节门操作口面风速保持 0.5~0.6 m/s，WS/T 757—2016），设台式洗眼器，佩戴防化护目镜、{glove_spec}及防毒半面罩"
        else:
            eq_ops = "、".join(lab_eqs[:4]) + "抽样热态物性测试、力学拉伸及尺寸电性能检验"
            l_hz = (["高温"] if any(k in lab_blob for k in ("试验机", "恒温", "熔融", "烘")) else []) + (voc_hz[:2] if any("试验机" in x for x in lab_eqs) else []) + ["噪声"]
            mech = "原料热性能试验短时加热散发微量热气与局部散热，力学拉伸试验机短暂运转产生轻微机械噪声（常白班抽样检验间歇接触）"
            ctrl = "热态原料试验机上方配置局部排风罩保持良好机械换气，试验室设空调调节温湿度，高温夹具取放佩戴防烫手套"
        _add_row(u_title, eq_ops, l_hz, mech, ctrl)

    # 9. 原辅料仓储、储罐区及槽车装卸栈台
    sto_uts = _match_utilities(("储罐", "罐区", "装卸", "仓储", "仓库"))
    sto_eqs = _match_strings(eq_names, ("储罐", "贮罐", "鹤管", "卸料泵", "出料泵", "罐泵", "倒料车", "叉车"))
    sto_bldgs = _match_strings(bldg_names, ("罐区", "罐泵", "集货台", "装卸", "卸车", "仓库", "暂存区", "堆场"))
    sto_units = _match_strings(unit_names, ("储运", "罐区", "储罐", "仓库", "装卸", "卸车", "堆场"))
    if sto_uts or sto_eqs or sto_bldgs or sto_units:
        sto_blob = " ".join(sto_eqs + sto_bldgs + sto_units + [mat_blob])
        has_tank_farm = any(k in sto_blob for k in ("储罐", "贮罐", "罐区", "鹤管", "罐泵"))
        if has_tank_farm:
            u_title = "液体化学品储罐区及槽车装卸栈台"
            eq_ops = "、".join((sto_eqs or sto_bldgs or ["常压储罐组、密闭装卸鹤管及磁力/屏蔽卸料泵"])[:4]) + "槽车接卸、储罐呼吸与管输计量"
            s_hz = (chem_hz_names[:4] or acid_alkali_hz[:3] or voc_hz[:3]) + ["噪声"]
            mech = "槽车装卸鹤管快装接头连接/拆卸瞬间残液挥发、储罐大小呼吸排气及卸料机泵运转产噪（装卸连接作业与罐区定时巡检接触）"
            ctrl = "采用万向密闭鹤管下装/潜液装卸并设气相平衡回流管接入尾气净化系统，罐区设防渗围堰、固定式有毒/可燃气体探测器及 15 m 内冲淋洗眼器"
        else:
            u_title = "原辅材料及成品仓储装卸单元"
            eq_ops = "、".join((sto_bldgs or sto_units or ["原料仓库、成品库及叉车搬运设备"])[:3]) + "袋装/桶装物料出入库码垛与叉车转运"
            s_hz = (dust_hz_names[:2] + chem_hz_names[:2] + ["噪声"]) or ["其他粉尘", "噪声"]
            mech = "叉车及液压搬运车装卸行驶产生机械噪声，袋装粉粒料破包清扫或桶装原料抽检时存在微量扬尘/挥发接触（出入库装卸与盘点间歇接触）"
            ctrl = "仓库分区分类存放并保持机械全面通风（甲乙丙类化学品库设防爆排风及防泄漏托盘），轻拿轻放严防破袋，库管装卸工佩戴防尘/防毒口罩与安全鞋"
        _add_row(u_title, eq_ops, s_hz, mech, ctrl)

    # 10. 供配电系统、变配电室及应急电源/蓄电池充电间
    pwr_uts = _match_utilities(("供电", "供配电", "配电", "变电", "电源", "蓄电池"))
    pwr_eqs = _match_strings(eq_names, ("变压器", "配电柜", "开关柜", "发电机", "蓄电池", "充电", "UPS"))
    pwr_bldgs = _match_strings(bldg_names, ("变配电", "配电", "变电", "蓄电池", "充电间"))
    pwr_units = _match_strings(unit_names, ("供配电", "供电", "配电"))
    pwr_posts = [p for p in post_items if "电工" in p.post_name or "配电" in f"{p.department_or_workshop} {p.post_name}"]
    if pwr_uts or pwr_eqs or pwr_bldgs or pwr_units or pwr_posts:
        pwr_blob = " ".join(
            [f"{u.system_type} {u.description} {' '.join(u.involved_chemicals_or_fuels)}" for u in pwr_uts]
            + pwr_eqs
            + pwr_bldgs
            + pwr_units
        )
        has_battery = any(k in pwr_blob for k in ("蓄电池", "充电间", "电瓶充电", "叉车充电"))
        has_diesel_gen = "柴油发电机" in pwr_blob
        global_hz_norms = {normalize_chem_name(h.canonical_name) for h in hazards}
        has_nox_global = normalize_chem_name("氮氧化物") in global_hz_norms
        has_co_global = normalize_chem_name("一氧化碳") in global_hz_norms
        diesel_exhaust_in_hazards = has_nox_global or has_co_global
        u_title = pwr_bldgs[0] if pwr_bldgs else _pick_util_title(
            pwr_uts,
            ("供电", "供配电", "配电", "变电", "电源"),
            "厂区供配电及变配电室",
        )
        eq_ops = "10kV/0.4kV 高低压开关柜、电力变压器" + ("、蓄电池充放电装置" if has_battery else "") + ("、应急柴油发电机" if has_diesel_gen else "") + "带电运行与电工巡检"
        p_hz = ["工频电场", "噪声"]
        if has_battery:
            p_hz.append("硫酸及三氧化硫")
        if has_diesel_gen and diesel_exhaust_in_hazards:
            if has_nox_global:
                p_hz.append("氮氧化物")
            if has_co_global:
                p_hz.append("一氧化碳")
        diesel_mech_note = ""
        diesel_ctrl_note = ""
        if has_diesel_gen:
            if diesel_exhaust_in_hazards:
                diesel_mech_note = "；应急柴油发电机应急启动及短时试机排放微量氮氧化物、一氧化碳烟气，经专用排烟管道直排室外高空"
            else:
                diesel_mech_note = "；应急柴油发电机仅于停电应急或月度短时试机运行，其排烟经专用排烟管直排室外高空，巡检人员不长期接触"
            diesel_ctrl_note = "；应急柴油发电机设置独立隔声机房、防振基础及室外高空专用排烟管"
        mech = (
            "高压配电装置与电力变压器运行产生工频电磁场及铁芯电磁嗡鸣噪声"
            + ("，铅酸蓄电池充电末期电解液析气产生微量硫酸雾" if has_battery else "")
            + diesel_mech_note
            + "；值班维修电工定时巡检抄表与倒闸停送电操作时短时接触"
        )
        ctrl = (
            "变配电室独立隔离设置、干式/油浸变压器配减振器，高压柜前铺设绝缘胶垫并张贴当心触电与电磁辐射标识"
            + ("；蓄电池充电间设耐酸防爆机械排风" if has_battery else "")
            + diesel_ctrl_note
        )
        _add_row(u_title, eq_ops, p_hz, mech, ctrl)

    # 11. 补充任何尚未被上述10类吸收的自定义 graph.utilities 子项（如洁净除湿转轮、大宗特气站等）
    for idx_u, ut in enumerate(graph.utilities):
        if idx_u in covered_util_indices:
            continue
        fuel_hz = [
            strip_gbz_footnote_suffix(canonicalize_factor_token(ch) or ch)
            for ch in ut.involved_chemicals_or_fuels
            if ch and ch.strip()
        ]
        param_str = f"（{ut.key_parameters}）" if ut.key_parameters else ""
        clean_desc = (ut.description or "").strip()
        for _ in range(3):
            clean_desc = re.sub(r"^(?:[^|\n]{1,20}\|\s*)+", "", clean_desc)
        clean_desc = re.sub(r"\|\s*[^|]*$", "", clean_desc).replace("|", "，").strip(" ，,：:")
        desc_clause = _clip_clean_clause(clean_desc, 72) if clean_desc else ut.system_type
        _add_row(
            ut.system_type,
            f"{desc_clause}{param_str}",
            [*fuel_hz, "噪声"],
            f"公用辅助子系统（{ut.change_kind.value}）设备连续运行产生机械动力噪声及介质巡检接触",
            "落实动力设备减振隔声、管路密闭防漏及日常点检个体防护",
        )

    # 12. 极端最小化图谱兜底：若以上均无显式公辅记录，按车间基础动力配电与通风如实生成 1 条，绝不编造锅炉/污水池
    if not rows:
        _add_row(
            "车间供配电与辅助通风动力系统",
            "车间低压配电柜、照明及机械通风换气装置日常运行",
            ["噪声", "工频电场"],
            "配电柜与辅助排风机日常运行产生轻微电磁场与气流噪声；设备巡检电工间歇接触",
            "配电设施规范接地并铺设绝缘垫，通风机设减振吊架并定期清灰维护",
        )

    return rows


# =====================================================================
# 7. 非正常工况、检维修及受限空间（GB 30871—2022）通用辨识引擎（T_ABNORMAL_CONFINED）
# =====================================================================

_CONFINED_SPACE_EXCLUDE_RE = re.compile(
    r"(?:手套箱|试验箱|恒温恒湿试验箱|恒温箱|干燥箱|烘箱|培养箱|老化箱|配电箱|控制箱|接线箱|急救箱|药箱|消防箱|工具箱|包装箱|纸箱|周转箱|变速箱|齿轮箱|轴承箱|超声波清洗槽|洗手槽|洗眼|钢瓶|气瓶|喷雾罐|易拉罐|样品罐|气雾罐|滤毒罐|灭火器|微波炉|马弗炉|电磁炉|电烙铁)"
)

_CONFINED_SPACE_CARRIER_RE = re.compile(
    r"(?:反应釜|搅拌釜|聚合釜|合成釜|溶解釜|水解釜|中和釜|结晶釜|蒸馏釜|高压釜|水洗塔釜|塔釜|釜"
    r"|发酵罐|种子罐|反应罐|搅拌罐|配料罐|匀浆罐|浆料罐|溶解罐|储罐|贮罐|缓冲罐|计量罐|中间罐|母液罐|接收罐|闪蒸罐|蒸发罐|气液分离罐|冷凝液罐|浓酸罐|废液罐|真空罐|罐区"
    r"|高位槽|稀释槽|调整槽|混合槽|溶解槽|溶解地槽|受槽|储槽|酸槽|碱槽|电镀槽|酸洗槽"
    r"|吸收塔|水洗塔|碱洗塔|喷淋塔|精馏塔|蒸馏塔|合成塔|干燥塔|洗涤塔|脱气塔"
    r"|料仓|筒仓|灰仓|地坑|地槽|地下池|地下槽|地窖"
    r"|调节池|厌氧池|生化池|沉淀池|中和池|集水池|事故池|应急池|尾水收集池|循环水池|污水池|污水站|废水站"
    r"|热媒锅炉|蒸汽锅炉|导热油炉|焚烧炉|RTO|RRTO|回转窑|煅烧炉"
    r"|袋式除尘器|布袋除尘器|脉冲除尘器)"
)


_SMALL_VESSEL_DIAM_RE = re.compile(r"(?:[ΦφØ]|DN|内径|直径)\s*(\d+(?:\.\d+)?)\s*(?:mm)?", re.IGNORECASE)
_SMALL_VESSEL_VOL_RE = re.compile(r"(?:容积|V\s*=)?\s*(\d+(?:\.\d+)?)\s*(L|升|m[³3])", re.IGNORECASE)


def detect_confined_space_carriers(graph: CanonicalProjectGraph) -> list[str]:
    """通用扫描设备、建构筑物、公辅及防护设施中的真实受限空间载体（严格剔除试验箱/烘箱/配电箱及 ≤500mm 或 <1.0m³ 小型管道容器）。

    若纯组装/纯机加工/纯塑料挤出车间无任何大型釜、罐、塔、窖、地下池、地坑、大型袋式除尘箱体或锅炉炉膛，返回空列表 `[]`！
    """
    carriers: list[str] = []

    def _is_too_small(spec_blob: str) -> bool:
        if not spec_blob:
            return False
        m_d = _SMALL_VESSEL_DIAM_RE.search(spec_blob)
        if m_d and float(m_d.group(1)) <= 500.0:
            return True
        m_v = _SMALL_VESSEL_VOL_RE.search(spec_blob)
        if m_v:
            val = float(m_v.group(1))
            unit = m_v.group(2).lower()
            vol_m3 = val / 1000.0 if unit in ("l", "升") else val
            if vol_m3 < 1.0:
                return True
        return False

    def _check_candidate(raw_name: str | None, spec: str | None = None) -> None:
        if not raw_name:
            return
        nm = re.sub(r"\s+", "", raw_name.strip())
        if not nm or _CONFINED_SPACE_EXCLUDE_RE.search(nm):
            return
        if _is_too_small(f"{nm} {spec or ''}"):
            return
        # 小型单机配套敞口冷却水槽（如挤出冷却水槽、冲洗水槽）若项目无储罐/反应釜/污水池则不作受限空间载体
        if nm in ("冷却水槽", "挤出水槽", "冲洗水槽", "水箱"):
            return
        if _CONFINED_SPACE_CARRIER_RE.search(nm):
            disp = _clip_clean_clause(raw_name.strip().replace("\n", " "), 36)
            if disp and disp not in carriers:
                carriers.append(disp)

    for eq in graph.equipment:
        _check_candidate(eq.name, getattr(eq, "specification", None))
    for b in graph.buildings:
        _check_candidate(b.name)
        if b.layout_by_floor and any(k in b.layout_by_floor for k in ("地下池", "调节池", "地坑", "地窖", "污水池", "澄清池")):
            _check_candidate(f"{b.name}（地下池/地坑）")
    uses_rto = project_uses_rto_or_incinerator(graph)
    for ut in graph.utilities:
        ut_txt = f"{ut.system_type} {ut.description}"
        for tok in ("调节池", "生化池", "厌氧池", "澄清池", "污水池", "事故池", "热媒锅炉", "蒸汽锅炉", "RTO", "焚烧炉", "液氮储罐"):
            if tok in ("RTO", "焚烧炉") and not uses_rto:
                continue
            if tok in ut_txt and not re.search(rf"(?:不设|未设|无|不含|取消|依托园区|市政)[^。；;，,]{{0,10}}{re.escape(tok)}", ut_txt):
                _check_candidate(tok)
    for pf in graph.protection_facilities:
        if any(k in pf.name for k in ("袋式除尘器", "布袋除尘器", "脉冲除尘器", "水洗塔", "碱洗塔", "喷淋塔", "吸收塔", "RTO")):
            _check_candidate(pf.name.split("，")[0].split(",")[0], getattr(pf, "technical_params", None))

    return carriers


def format_confined_action_phrase(carriers: list[str]) -> str:
    """依据实际受限空间载体类型动态组合清理/检修动作短语，杜绝无釜/无罐项目出现“清釜进罐”错配。"""
    blob = " ".join(carriers)
    acts: list[str] = []
    if any(k in blob for k in ("釜", "反应", "蒸发")):
        acts.append("清釜")
    if any(k in blob for k in ("罐", "槽", "塔", "窑", "炉", "除尘")):
        acts.append("进罐/入塔")
    if any(k in blob for k in ("污水", "废水", "池", "井", "坑", "沟", "站")):
        acts.append("清淤")
    acts.append("内件检维修")
    return "、".join(acts)


def format_gb30871_confined_space_measures(carriers: list[str]) -> str:
    """生成对标 GB 30871—2022 与 GBZ/T 205—2007 的受限空间作业八项硬措施标准段落。"""
    carrier_txt = "、".join(carriers) if carriers else "受限空间设备设施"
    action_txt = format_confined_action_phrase(carriers)
    return (
        f"针对本项目识别出的受限空间载体（{carrier_txt}），{action_txt}必须严格执行《危险化学品企业特殊作业安全规范》（GB 30871—2022）"
        "与《密闭空间作业职业危害防护规范》（GBZ/T 205—2007）八项硬性管控措施："
        "①加装盲板或拆除一段管道实施可靠物理隔绝（严禁以水封或关闭阀门代替盲板）；"
        "②切断搅拌、输送及加热动力电源并执行断电上锁挂牌（LOTO）；"
        "③严格遵循“先通风、再检测、后作业”程序，强制机械通风置换后于作业前 30 min 内分段采样检测；"
        "④严格执行氧含量 19.5%~23.5% VOL 且有毒有害物质浓度低于 GBZ 2.1—2019 接触限值的准入合格标准；"
        "⑤作业全过程佩戴便携式复合气体检测报警仪实施连续动态监测（每 2 h 记录一次，浓度异常立即撤离）；"
        "⑥受限空间外配备经专项培训合格的双人专职监护并保持双向实时联络；"
        "⑦作业及应急救援强制配备正压式空气呼吸器（SCBA，严禁佩戴过滤式防毒面具盲目入内施救）；"
        "⑧人孔外就近配置全身式安全带、救生索及救生三脚架等非进入式应急救援装备。"
    )


def build_abnormal_and_confined_space_rows(
    graph: CanonicalProjectGraph,
    hazards: list[EvaluatedHazardFactor],
) -> list[list[str]]:
    """通用构建非正常工况、检维修及受限空间特殊作业辨识表（T_ABNORMAL_CONFINED）。

    严格依据项目真实设备、物料相态与环保设施动态匹配：
    1) 开停车及吹扫置换（或热加工清机排料 / 机械启停换模调试）；
    2) 日常检维修、密封拆检与动火补焊；
    3) 环保介质更换与清灰（袋式/滤筒除尘换袋清灰、活性炭拆换脱附、喷淋塔填料清理——仅含对应设施时生成！）；
    4) 异常波动与超温超压泄放（或过热裂解 / 机械突发卡阻过载）；
    5) `[受限空间]` 高危进罐/清釜/清淤作业（仅当 `detect_confined_space_carriers` 检出真实受限空间载体时生成！）。

    输出 6 列：`[序号, 非正常工况/特殊作业类别, 涉及装置、设备或作业部位, 主要职业病危害因素（含峰值/急性风险）, 非稳态暴露机理与风险特征, 针对性工程隔离与作业管控措施]`。
    """
    rows: list[list[str]] = []
    ordered_hz = [h for h in hazards if h.is_focus_hazard] + [h for h in hazards if not h.is_focus_hazard]
    chem_hz = _clean_hz_names(
        [h.canonical_name for h in ordered_hz if h.category == "化学有害因素" and h.canonical_name not in ("硫化氢", "氨")],
        limit=5,
    )
    dust_hz = _clean_hz_names([h.canonical_name for h in ordered_hz if h.category == "粉尘"], limit=4)
    acid_alkali_hz = _pick_project_hazards_by_keywords(
        hazards,
        ("氟化氢", "氯化氢", "盐酸", "硫酸", "硝酸", "磷酸", "氢氧化钠", "氢氧化钾", "氨", "二氧化硫"),
        limit=4,
    )
    voc_hz = _clean_hz_names(
        [
            h.canonical_name
            for h in ordered_hz
            if h.category == "化学有害因素"
            and not _is_inorganic_chemical(h.canonical_name)
            and not any(s in h.canonical_name for s in ("氢氧化钠", "氢氧化钾", "六氟磷酸锂", "氟及其化合物", "锰及其", "锑及其", "六价铬", "三氧化铬"))
        ],
        limit=4,
    )

    eq_names = list(dict.fromkeys(e.name.strip() for e in graph.equipment if e.name and e.name.strip()))
    eq_blob = " ".join(f"{e.name} {e.specification or ''} {e.construction_material or ''}" for e in graph.equipment)
    pf_blob = " ".join(f"{pf.category} {pf.name} {pf.technical_params or ''}" for pf in graph.protection_facilities)
    ut_blob = " ".join(f"{u.system_type} {u.description}" for u in graph.utilities)
    pl_blob = " ".join(f"{pl.name} {pl.process_overview}" for pl in graph.process_lines)
    all_fac_blob = f"{eq_blob} {pf_blob} {ut_blob} {pl_blob}"

    has_fluid_or_chem_vessel = any(
        k in all_fac_blob
        for k in ("反应釜", "搅拌釜", "合成", "精馏", "吸收塔", "水洗塔", "储罐", "稀释槽", "溶解", "涂布", "注液", "匀浆", "发酵", "萃取", "压滤", "管道输送")
    ) or any(m.physical_state in (PhysicalState.LIQUID, PhysicalState.GAS, PhysicalState.PASTE_SLURRY) for m in graph.materials)
    has_thermal_melt = any(
        k in all_fac_blob for k in ("挤出", "注塑", "热熔", "烘料", "烘箱", "干燥", "涂布烘", "烧结", "熔炼", "加热")
    )
    has_n2_purge = any(k in all_fac_blob for k in ("氮气", "制氮", "液氮", "反应釜", "搅拌釜", "储罐", "合成", "注液"))
    has_stainless = any(k in eq_blob for k in ("不锈钢", "304", "316"))

    def _append(cat_lbl: str, target_loc: str, hz_items: list[str], mech: str, ctrl: str) -> None:
        cleaned = _clean_hz_names(hz_items, limit=9) or ["噪声"]
        rows.append([str(len(rows) + 1), cat_lbl, target_loc, "、".join(cleaned), mech, ctrl])

    sample_eq = "、".join(eq_names[:4]) if eq_names else "主体生产装置及配套管路"

    # 1. 开停车及吹扫置换（或热态清机排料 / 机械换模调试）
    if has_fluid_or_chem_vessel:
        purge_hz = list(chem_hz[:4] or dust_hz[:2])
        if has_n2_purge:
            purge_hz.append("氮气（富氮低氧单纯性窒息风险）")
        purge_hz.append("噪声")
        _append(
            "开停车及管线装置吹扫置换",
            f"{sample_eq}及导淋/放空管路",
            purge_hz,
            "装置投料前氮气吹扫置换、计划停车退料排空及管路清洗阶段处于非稳态工况，导淋口、采样阀及放空口易短时逸出高浓度残余介质蒸气或富氮低氧气体，高速气流吹扫伴生瞬态强噪声",
            "停车退料密闭压入母液罐/事故槽，吹扫放空尾气严禁就地直排、必须接入尾气净化装置；氮气放空引至室外安全高处，作业人员站上风侧随身佩戴便携式测氧/有毒气体报警仪、对应防毒面具及护听器",
        )
    elif has_thermal_melt:
        melt_hz = (voc_hz[:3] or chem_hz[:2]) + ["高温", "噪声"]
        _append(
            "开机升温预热与停机清模排料",
            f"{sample_eq}加热机筒及模头工位",
            melt_hz,
            "挤出/成型设备开机升温调试、换批清机排胶及模头清理期间，高温熔融物料短暂敞口排出，热辐射及微量热解挥发物浓度瞬时高于正常连续生产稳态值",
            "清机排料全程提前开启模头上方局部集气排风罩与车间机械全面排风，热态废胶料立即投入带盖金属冷却桶减少敞口挥发，操作人员佩戴防毒半面罩与隔热防烫手套",
        )
    else:
        _append(
            "设备试车启停与工装换型调试",
            sample_eq,
            [*dust_hz[:2], "噪声"],
            "机械加工或装配产线换模调机、点动空载/负载试运转期间，安全防护门短暂开启核对工装精度，操作工近场接触瞬态机械运转噪声与局部粉尘",
            "换模调机严格执行停机断电上锁挂牌（LOTO）确认零机械能状态，点动调试恢复联锁防护罩并规范佩戴防噪耳塞与防割手套",
        )

    # 2. 日常检维修、密封拆检与动火补焊
    weld_hz = [
        "电焊烟尘",
        "锰及其无机化合物",
        *(["六价铬化合物"] if has_stainless else []),
        "氮氧化物",
        "臭氧",
        "电焊弧光",
    ]
    if has_fluid_or_chem_vessel:
        maint_hz = (chem_hz[:3] or acid_alkali_hz[:3]) + weld_hz + ["噪声"]
        _append(
            "日常检维修、机泵法兰拆检与动火补焊",
            f"{sample_eq}机泵密封、阀门法兰及管架动火点",
            maint_hz,
            "机泵机械密封更换、阀门法兰盲板拆装及过滤器清理时，泵腔管线死角残液易喷溅或瞬间挥发导致短时暴露超限；金属管架动火补焊产生高浓度电焊烟尘、锰烟、氮氧化物及强紫外弧光",
            "拆检前必须泄压退料并用水/惰性介质冲洗置换合格，佩戴防化面屏、耐酸碱/防溶剂手套及防毒全面罩（15 m 内确认冲淋洗眼器可用）；动火严格执行 GB 30871—2022 动火作业票审批，配移动式焊烟净化器与焊接防护面罩",
        )
    else:
        _append(
            "设备日常检维修、机械拆装与零星补焊",
            f"{sample_eq}传动机构及机修工位",
            [*weld_hz[:5], "噪声", *(["高温"] if has_thermal_melt else [])],
            "传动组件拆换、气动工具紧固及设备支架零星电弧补焊过程中，维修工近距离接触气动脉冲噪声、电焊烟尘、锰及其无机化合物、氮氧化物及电焊弧光辐射",
            "检修前切断设备主电源并执行上锁挂牌（LOTO），热态部件冷却至常温后拆装；零星焊接工位配置移动式焊烟净化装置，佩戴自动变光焊接面罩、GB 2626—2019 KN95 防尘口罩及防噪耳塞",
        )

    # 3. 环保治理介质更换与清灰维护（严格仅当项目存在对应环保设施时生成！）
    has_baghouse = any(k in all_fac_blob for k in ("袋式除尘", "布袋除尘", "脉冲除尘", "滤筒除尘", "集尘器", "除尘器", "微粉收集"))
    has_carbon = "活性炭" in all_fac_blob
    has_scrubber = any(k in all_fac_blob for k in ("水洗塔", "碱洗塔", "喷淋塔", "吸收塔", "洗涤塔"))

    if has_baghouse:
        bh_names = [
            x
            for x in ([e.name for e in graph.equipment] + [pf.name.split("，")[0] for pf in graph.protection_facilities])
            if any(k in x for k in ("除尘", "集尘", "微粉收集"))
        ]
        _append(
            "环保设施维护：除尘器清灰卸灰与滤袋（滤筒）更换",
            "、".join(dict.fromkeys(bh_names[:3])) or "脉冲袋式/滤筒除尘器箱体及灰斗",
            [*(dust_hz[:3] or ["其他粉尘"]), "噪声"],
            "除尘器停机打开检修门拆卸破损滤袋/滤筒或疏通灰斗搭桥积灰时，干燥微细粉尘受扰动在呼吸带形成远超正常稳态的高浓度二次扬尘峰值",
            "开箱前先连续执行脉冲反吹排空灰斗积灰；采用工业负压吸尘器湿式/负压清灰（严禁压缩空气吹扫扬尘），作业人员穿戴连体防尘服及复式半面罩/全面罩配 KN100/KP100 滤棉",
        )

    if has_carbon:
        _append(
            "环保设施维护：饱和废活性炭定期拆换与装袋",
            "有机废气活性炭吸附装置箱体",
            [*(voc_hz[:3] or chem_hz[:2] or ["苯乙烯"]), "其他粉尘"],
            "开启吸附箱抽屉取出饱和蜂窝炭/颗粒炭时，活性炭微孔富集的挥发性有机蒸气局部脱附逸散，伴随微量炭粉扬尘接触",
            "换炭前保持引风机微负压运行 ≥30 min 置换箱内游离蒸气，作业人员位于上风侧佩戴 GB 2890 对应 A/AX 型防毒面具与防静电手套，废活性炭当场密闭封袋转入危废库",
        )

    if has_scrubber:
        sc_names = [
            x
            for x in ([e.name for e in graph.equipment] + [pf.name.split("，")[0] for pf in graph.protection_facilities])
            if any(k in x for k in ("水洗塔", "碱洗塔", "喷淋塔", "吸收塔", "洗涤塔"))
        ]
        _append(
            "环保设施维护：尾气喷淋吸收塔填料冲洗与药液更换",
            "、".join(dict.fromkeys(sc_names[:3])) or "尾气水洗/酸碱喷淋吸收塔及循环槽",
            acid_alkali_hz or chem_hz[:3] or ["氢氧化钠", "氯化氢及盐酸"],
            "吸收塔排空饱和废液、高压冲洗除雾层与填料结垢及重新配制浓酸碱吸收液时，残存酸碱气体瞬间释放且存在强腐蚀药液喷溅灼伤风险",
            "作业前用清水循环洗涤置换至中性并开启风机强制通风，穿戴重型/轻型耐酸碱防化服、防化全面罩（配 E/B/K 型滤毒盒，进塔作业升级正压 SCBA），确认 15 m 内应急喷淋洗眼器畅通",
        )

    # 4. 异常波动与超温超压泄放（或热加工超温裂解 / 机械突发过载）
    if has_fluid_or_chem_vessel:
        upset_hz = (chem_hz[:4] or acid_alkali_hz[:3]) + (["高温"] if has_thermal_melt else [])
        _append(
            "异常工艺波动、冷却中断或局部密封泄漏应急",
            f"{sample_eq}及化学品储运泵区",
            upset_hz,
            "突发断水断电导致夹套冷却/冷凝回流中断引发温压异常波动、安全阀起跳泄放，或法兰垫片破损发生物料泄漏，致使工作场所短时毒物浓度骤升，具急性中毒或化学灼伤风险",
            "关键温压液位设 DCS 高报联锁紧急切断与备用冷却电源，安全泄放口密闭接缓冲吸收系统；泄漏触发固定式气体报警仪自动联锁开启 ≥12 次/h 事故排风，抢险人员强制佩戴正压式空气呼吸器（SCBA）逆风处置",
        )
    elif has_thermal_melt:
        _append(
            "温控失灵过热分解与局部排风故障工况",
            f"{sample_eq}电加热段及排风收集管路",
            [*(voc_hz[:3] or chem_hz[:2]), "高温"],
            "加热圈温控偶故障导致高分子物料在机筒/烘道内超温滞留热裂解冒烟，或局部排风风机故障停运导致热解有机废气无组织逸散至作业区",
            "加热系统设超温自动断电声光报警联锁，局部排风管路设压差/电流监控；发生过热或排风停机立即停止进料加热并开启全室事故排风，应急排查佩戴防毒面具",
        )
    else:
        _append(
            "设备异常卡阻过载与局部排风压降故障",
            sample_eq,
            ["噪声", *dust_hz[:2]],
            "刀具/模具崩裂或传动机构突发物料卡阻引发瞬态高强度冲击噪声，或局部集尘滤芯堵塞导致捕集风速下降",
            "机台配备急停按钮（E-Stop）与过载自动停机保护，集尘装置设压差报警提示及时清灰，排除卡阻故障前严格执行断电挂牌上锁",
        )

    # 5. 受限空间高危作业（重点标注 `[受限空间]` —— 严格仅当检出真实受限空间载体时生成！）
    confined_carriers = detect_confined_space_carriers(graph)
    if confined_carriers:
        has_sewage_carrier = any(k in " ".join(confined_carriers) for k in ("污水", "废水", "调节池", "生化池", "厌氧池", "中和池"))
        cs_hazards: list[str] = ["缺氧窒息（氮气置换残留或耗氧致 O2<19.5% VOL）"]
        if has_sewage_carrier:
            cs_hazards.extend(["硫化氢", "氨"])
        cs_hazards.extend((chem_hz[:3] or acid_alkali_hz[:3] or dust_hz[:2]))
        cs_actions = format_confined_action_phrase(confined_carriers)
        _append(
            f"[受限空间] {'、'.join(confined_carriers[:6])}等{cs_actions}",
            "、".join(confined_carriers),
            cs_hazards,
            "釜、罐、塔、地下池槽等受限空间内部封闭狭窄、自然通风极差，清理壁挂残渣/污泥或内件动火检修时残存毒物瞬间高浓度释放，且氮气吹扫残留或氧化/微生物耗氧极易导致严重缺氧（<19.5% VOL），盲目进入或无防护施救极易引发急性中毒与闪电式窒息",
            "严格执行 GB 30871—2022 与 GBZ/T 205—2007 八项硬措施：办理《受限空间安全作业票》、加装盲板隔绝（禁以关阀/水封代替）、动力电断电上锁挂牌（LOTO）、“先通风、再检测、后作业”（氧含量 19.5%~23.5% VOL 且毒物达标）、便携式复合气体连续监测、外部双人专职监护、强制配备正压式空气呼吸器（SCBA，严禁滤毒罐进罐抢险）及救生三脚架",
        )

    return rows

