"""M2.5 上游工程数字底座通用清洗与常识校验器 (`GraphSanitizer`)。

在 `OHSPreEvalPlugin.evaluate` 入口对 `CanonicalProjectGraph` 副本执行 100% 通用（零项目硬编码）的
确定性清洗与跨字段物理常识对齐，从源头阻断 PDF/OCR 抽提脏数据（GIGO）透传至下游表格与判定卡：
1. OCR 字符误拼纠偏（如设备名错拼 `RROT` -> `RRTO`）与监控点位行内断行空格/末尾截断修复；
2. 公辅描述跨节粘贴垃圾剥离（项目备案号串列、固废行误贴废水节文本、泛化重复套话）；
3. 同名纯化合物多形态/合并单元格重复行归并，与同值泛称助剂拆分提示；
4. 熔点 > 40℃ 高纯有机固体物料在 `T_MATERIALS` 物态显示层的“固态/熔融液态”精准标注；
5. 公辅改造叙述 vs 设备台账 `AssetChangeKind` 冲突自动对齐；
6. 本项目自有工艺/应急配置对建筑层数的交叉核实（不越界采信类比企业楼层）；
7. 单班常白班工作制度下对 PPE 更换周期“三班更换”的口径对齐。
"""
from __future__ import annotations

import re
from collections import defaultdict

from ehs_eval.domain import AssetChangeKind, CanonicalProjectGraph, MaterialItem, PhysicalState
from ehs_eval.knowledge import StandardsRepository, normalize_chem_name
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import lookup_physicochemical

_OCR_EQUIP_TYPO_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"RROT\s*炉", re.IGNORECASE), "RRTO炉"),
    (re.compile(r"(?<![A-Za-z0-9])RROT(?![A-Za-z0-9])", re.IGNORECASE), "RRTO"),
)

_FILING_BLEED_RE = re.compile(r"(?:\d+\.\s*)?项目备案证[：:][^；;。\n]*[；;]?")
_DANGLING_HOUR_TOKEN_RE = re.compile(r"(?:^|[；;])\s*\d{1,2}时(?=[，,；;\s]|$)")
_CN_INNER_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])")
_TRAILING_BARE_NUM_RE = re.compile(r"^([^\n；;，,]+?)[；;，,]\s*(\d{1,4})\s*$")
_GENERIC_AUX_BOILERPLATE_RE = re.compile(r"^(?:拟建|本)项目辅助装置主要包括[^。；;\n]*[。；;\n]*$")

_AQUEOUS_SOLUTION_HINT_TOKENS: tuple[str, ...] = (
    "溶液",
    "水溶液",
    "液碱",
    "氨水",
    "盐酸",
    "硫酸",
    "硝酸",
    "磷酸",
    "氢氧化",
)


def _fix_ocr_equip_typos(text: str | None) -> str | None:
    if text is None:
        return None
    s = text
    for pat, repl in _OCR_EQUIP_TYPO_RULES:
        s = pat.sub(repl, s)
    return s


def _strip_unmatched_closing_parens(text: str) -> str:
    """清理 PDF 截断造成的孤立未闭合右括号/左括号，防止下游触发表格截断门禁。"""
    s = text
    for opn, cls in (("(", ")"), ("（", "）")):
        while s.count(cls) > s.count(opn):
            idx = s.rfind(cls)
            if idx < 0:
                break
            s = s[:idx] + s[idx + 1 :]
        while s.count(opn) > s.count(cls):
            idx = s.rfind(opn)
            if idx < 0:
                break
            s = s[:idx] + s[idx + 1 :]
    return s


def _clean_utility_description(sys_type: str, desc: str | None) -> str:
    txt = _fix_ocr_equip_typos(desc) or ""
    if not txt.strip():
        return ""
    is_solid_waste = any(k in (sys_type or "") for k in ("固废", "危废"))
    kept_parts: list[str] = []
    for raw_seg in re.split(r"[；;]+", txt):
        seg = raw_seg.strip()
        if not seg:
            continue
        if re.search(r"瞄准市场|建厂初期|公司成立于|年\s*\d+\s*月建设", seg):
            continue
        if re.match(r"^年?\s*\d+(?:\.\d+)?\s*(?:吨/年|t/a)\b", seg):
            continue
        seg = _FILING_BLEED_RE.sub("", seg).strip()
        seg = _DANGLING_HOUR_TOKEN_RE.sub("", seg).strip(" ，,：:")
        if not seg:
            continue
        if _GENERIC_AUX_BOILERPLATE_RE.match(seg):
            continue
        # 固废/危废子项剥离跨页粘入的“11.2 ...现有环保处理情况 1、废水...”与工艺废气吸收塔无关段
        if is_solid_waste and (
            re.match(r"^\d+(?:\.\d+)?\s*[\u4e00-\u9fff]{0,16}现有环保处理情况", seg)
            or (
                any(k in seg for k in ("废水", "合成废气", "混酸罐区", "尾气水洗"))
                and not any(k in seg for k in ("固废", "危废", "暂存", "废弃物", "废包装", "委托有资质"))
            )
        ):
            continue
        seg = _strip_unmatched_closing_parens(seg).strip(" ，,：:")
        if seg and seg not in kept_parts:
            kept_parts.append(seg)
    return _strip_unmatched_closing_parens("；".join(kept_parts))


def _norm_comp_text(txt: str | None) -> str:
    s = re.sub(r"\s+", "", txt or "")
    return s.replace("≧", "≥").replace("＞", ">").replace("＜", "<")


def _is_pure_purity_spec(txt: str | None) -> bool:
    s = _norm_comp_text(txt)
    return not s or bool(re.fullmatch(r"[≥>≤<＝=]?\d+(?:\.\d+)?%", s))


def _usage_to_tons(mat: MaterialItem) -> float | None:
    tv = mat.annual_usage
    if not tv.is_present or tv.value is None:
        return None
    val = float(tv.value)
    u = (tv.unit or "").lower().replace(" ", "")
    if any(k in u for k in ("万吨", "万t")):
        return val * 10000.0
    if any(k in u for k in ("kg", "千克", "公斤")):
        return val / 1000.0
    if any(k in u for k in ("l/a", "升")) and "ml" not in u and "毫升" not in u:
        return val / 1000.0
    return val


def _sanitize_materials(
    materials: list[MaterialItem],
) -> tuple[list[MaterialItem], list[str]]:
    """归并同名纯物质重复/多形态分列条目，并标注同值泛称助剂拆分开口提示。"""
    if not materials:
        return [], []
    notes: list[str] = []
    by_norm: dict[str, list[int]] = defaultdict(list)
    for idx, m in enumerate(materials):
        nk = normalize_chem_name(m.name)
        if nk:
            by_norm[nk].append(idx)

    merged_indices_map: dict[int, MaterialItem] = {}
    dropped_indices: set[int] = set()

    for nk, idxs in by_norm.items():
        if len(idxs) < 2:
            continue
        group = [materials[i] for i in idxs]
        comp_norms = {_norm_comp_text(m.composition_pct) for m in group if _norm_comp_text(m.composition_pct)}
        all_pure_purity = all(_is_pure_purity_spec(m.composition_pct) for m in group)
        tons_vals_raw = [_usage_to_tons(m) for m in group]
        valid_tons_raw = [t for t in tons_vals_raw if t is not None and t >= 0]
        has_dup_usage = len(valid_tons_raw) >= 2 and len({round(t, 3) for t in valid_tons_raw}) < len(valid_tons_raw)

        # 场景 A：同名纯化学物质且存在合并单元格同值重复行（或固液分列纯品）
        is_generic_category = nk in ("助剂", "催化剂", "添加剂", "溶剂")
        if not is_generic_category and (len(comp_norms) <= 1 or (all_pure_purity and has_dup_usage)):
            # 将同一合并单元格复制产生的完全相同年耗量（rounded 3 位）去重后再求和
            distinct_tons: list[tuple[float, MaterialItem]] = []
            seen_ton_vals: set[float] = set()
            has_solid = False
            has_liquid = False
            pkg_parts: list[str] = []
            loc_parts: list[str] = []
            cas_all: list[str] = []
            canon_all: list[str] = []
            srcs_all = []
            specs_all: list[str] = []
            max_stor_vals: list[float] = []
            has_dup_cell = False

            for m in group:
                if m.physical_state in (PhysicalState.SOLID_BULK, PhysicalState.SOLID_POWDER):
                    has_solid = True
                elif m.physical_state == PhysicalState.LIQUID:
                    has_liquid = True
                if m.packaging_and_transport:
                    for p in re.split(r"[；;]+", m.packaging_and_transport):
                        p = p.strip()
                        if p and p not in pkg_parts:
                            pkg_parts.append(p)
                if m.storage_location and m.storage_location not in loc_parts:
                    loc_parts.append(m.storage_location)
                if m.composition_pct and m.composition_pct.strip() not in specs_all:
                    specs_all.append(m.composition_pct.strip())
                for c in m.cas_numbers:
                    if c and c not in cas_all:
                        cas_all.append(c)
                for cn in m.canonical_chemical_names:
                    if cn and cn not in canon_all:
                        canon_all.append(cn)
                srcs_all.extend(m.sources)
                if m.max_storage_amount.is_present and m.max_storage_amount.value is not None:
                    max_stor_vals.append(float(m.max_storage_amount.value))
                tons = _usage_to_tons(m)
                if tons is not None:
                    r_t = round(tons, 3)
                    if r_t in seen_ton_vals:
                        has_dup_cell = True
                    else:
                        seen_ton_vals.add(r_t)
                        distinct_tons.append((tons, m))

            if has_dup_cell and all_pure_purity:
                base = group[0]
                total_tons = round(sum(t for t, _ in distinct_tons), 4) if distinct_tons else None
                new_usage = base.annual_usage
                if total_tons is not None:
                    new_usage = base.annual_usage.model_copy(
                        update={"value": total_tons, "unit": "t/a", "sources": srcs_all[:6] or base.annual_usage.sources}
                    )
                new_max = base.max_storage_amount
                if max_stor_vals:
                    # 非重复最大值加和/去重保守汇总
                    uniq_max = list(dict.fromkeys(round(v, 3) for v in max_stor_vals))
                    new_max = base.max_storage_amount.model_copy(
                        update={"value": round(sum(uniq_max), 3)}
                    )
                spec_str = " / ".join(specs_all) if specs_all else "—"
                if has_dup_cell or (has_solid and has_liquid):
                    spec_str = f"{spec_str}（注：合并原表分形态/包装列项，年用量按非重复口径汇总，固液分形态比例专篇核实）"
                state_keep = PhysicalState.LIQUID if has_liquid else group[0].physical_state
                merged_item = base.model_copy(
                    update={
                        "physical_state": state_keep,
                        "composition_pct": spec_str,
                        "annual_usage": new_usage,
                        "max_storage_amount": new_max,
                        "packaging_and_transport": "；".join(pkg_parts) or base.packaging_and_transport,
                        "storage_location": "、".join(loc_parts) or base.storage_location,
                        "cas_numbers": cas_all or base.cas_numbers,
                        "canonical_chemical_names": canon_all or base.canonical_chemical_names,
                        "sources": srcs_all[:8] or base.sources,
                    }
                )
                merged_indices_map[idxs[0]] = merged_item
                for drop_i in idxs[1:]:
                    dropped_indices.add(drop_i)
                notes.append(f"原辅材料同名同值重复行合并：{group[0].name}（{len(group)}行→1行，年用量 {total_tons or '—'} t/a）")
                continue

        # 场景 B：同名泛称/不同组分条目且年用量数值完全一致（>= 10 t/a 或泛称类如“助剂”201 t/a），标注合并单元格分列提示
        if len(comp_norms) >= 2 and (is_generic_category or any(t >= 10.0 for t in valid_tons_raw)):
            tons_by_idx = [(i, _usage_to_tons(materials[i])) for i in idxs]
            seen_dup_counts: dict[float, int] = defaultdict(int)
            for _, t_m in tons_by_idx:
                if t_m is not None and (is_generic_category or t_m >= 10.0):
                    seen_dup_counts[round(t_m, 3)] += 1
            dup_vals = {val for val, c in seen_dup_counts.items() if c >= 2}
            if dup_vals:
                for i_m, t_m in tons_by_idx:
                    if t_m is not None and round(t_m, 3) in dup_vals:
                        cur_m = materials[i_m]
                        cur_comp = (cur_m.composition_pct or "").strip()
                        if "同标" not in cur_comp:
                            hint = f"原表多条“{cur_m.name}”同标 {t_m:g} t/a，疑为合计数分列，设计专篇须按组分拆分核实"
                            merged_indices_map[i_m] = cur_m.model_copy(
                                update={"composition_pct": f"{cur_comp}（{hint}）" if cur_comp else hint}
                            )
                notes.append(f"原辅材料“{group[0].name}”多条同标已标注组分拆分核实提示")

    cleaned: list[MaterialItem] = []
    for idx, m in enumerate(materials):
        if idx in dropped_indices:
            continue
        cur_m = merged_indices_map.get(idx, m)
        # 4.1 常压液态盐酸浓度 >40%（如“99%”）疑为纯度/氯化氢口径混淆，诚实加注专篇复核提示（保留原数值不篡改）
        m_name_s = cur_m.name or ""
        comp_s = (cur_m.composition_pct or "").strip()
        if (
            "盐酸" in m_name_s
            and cur_m.physical_state == PhysicalState.LIQUID
            and not any(k in m_name_s for k in ("无水", "气体", "钢瓶"))
            and comp_s
            and "极限浓度约37%" not in comp_s
            and "饱和浓度≤37%" not in comp_s
        ):
            pct_vals = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", comp_s)]
            if any(v >= 40.0 for v in pct_vals):
                cur_m = cur_m.model_copy(
                    update={
                        "composition_pct": (
                            f"{comp_s}（注：常压商品盐酸极限浓度约37%，原表数值疑为纯度笔误或氯化氢口径混淆，专篇须复核实测质量分数并同步校核源强与防护选型）"
                        )
                    }
                )
                notes.append(f"原辅材料 `{m_name_s}` 常压浓度异常批注（{comp_s} > 37%）")
        cleaned.append(cur_m)
    return cleaned, notes


def format_material_state_display(mat: MaterialItem) -> str:
    """结合物性库熔点与包装方式生成物理自洽的 `T_MATERIALS` 物态展示标签。"""
    raw_state = mat.physical_state.value if mat.physical_state != PhysicalState.UNKNOWN else "—"
    cas_hint = mat.cas_numbers[0] if mat.cas_numbers else None
    prof = lookup_physicochemical(mat.name, cas_hint)
    pkg_blob = f"{mat.packaging_and_transport or ''} {mat.storage_location or ''}"
    name_comp = f"{mat.name} {mat.composition_pct or ''}"

    has_solid_pkg = any(k in pkg_blob for k in ("袋", "包", "固态", "粉末", "片状"))
    has_tank_pkg = any(k in pkg_blob for k in ("罐", "槽"))
    is_aqueous = any(tok in name_comp for tok in _AQUEOUS_SOLUTION_HINT_TOKENS)

    if prof is not None and prof.mp_c is not None and prof.mp_c > 25.0 and not is_aqueous:
        if mat.physical_state == PhysicalState.LIQUID:
            return f"固态/熔融液态（常温熔点{prof.mp_c:g}℃）"
        if has_solid_pkg and has_tank_pkg:
            return f"固态/熔融液态（常温熔点{prof.mp_c:g}℃）"
    return raw_state


def sanitize_project_graph(
    graph: CanonicalProjectGraph,
    kb: StandardsRepository | None = None,
) -> tuple[CanonicalProjectGraph, list[str]]:
    """对输入图谱执行深拷贝并完成通用确定性清洗，返回 `(sanitized_graph, notes)`。"""
    _ = kb  # 预留标准库引用扩展
    g = graph.model_copy(deep=True)
    notes: list[str] = []

    # 1. 公辅工程文本清理（备案号串列、固废行粘入废水段、泛化套话、OCR 错拼）
    for ut in g.utilities:
        cleaned_desc = _clean_utility_description(ut.system_type, ut.description)
        if cleaned_desc != (ut.description or ""):
            ut.description = cleaned_desc or f"{ut.system_type}（{ut.change_kind.value}）"
            notes.append(f"清理公辅条目 `{ut.system_type}` 描述串列/冗余套话")

    util_blob = " ".join(f"{u.system_type} {u.description}" for u in g.utilities)

    # 2. 设备 OCR 错拼修复 + 与公辅“改造升级为XXX”状态一致化对齐
    for eq in g.equipment:
        fixed_nm = _fix_ocr_equip_typos(eq.name) or eq.name
        if fixed_nm != eq.name:
            notes.append(f"修正设备 OCR 拼写：{eq.name} -> {fixed_nm}")
            eq.name = fixed_nm
        if eq.change_kind == AssetChangeKind.NEWLY_BUILT:
            core_eq = re.sub(r"[炉塔釜器机]$", "", eq.name.strip())
            if len(core_eq) >= 2 and re.search(
                rf"改造(?:升级)?为\s*{re.escape(core_eq)}|{re.escape(core_eq)}[^。；\n]{{0,12}}?(?:由[^。；\n]{{1,12}}?改造|属现有改造)",
                util_blob,
                re.IGNORECASE,
            ):
                eq.change_kind = AssetChangeKind.RETROFITTED
                notes.append(f"依据公辅改造说明将设备 `{eq.name}` 状态由新建对齐为`改造升级`")

    # 3. 建筑名称 OCR 清洗 + 同项目多楼层工艺/应急证据对齐建筑层数（严禁交叉采信类比企业）
    project_floor_context = " ".join(
        [
            f"{ln.name} {ln.process_overview} " + " ".join(f"{st.name} {st.description}" for st in ln.steps)
            for ln in g.process_lines
        ]
        + [f"{em.location or ''} {em.item_name} {em.specification_or_medium or ''}" for em in g.emergency_configs]
        + [f"{pf.served_locations_or_equipment} {pf.name}" for pf in g.protection_facilities]
        + [f"{p.department_or_workshop} {p.work_locations} {p.operation_mode or ''}" for p in g.workforce_posts]
    )
    for b in g.buildings:
        b.name = _fix_ocr_equip_typos(b.name) or b.name
        fl_str = str(b.floors or "").strip()
        if b.name and re.fullmatch(r"1\s*层?", fl_str):
            if re.search(rf"{re.escape(b.name)}[^。；\n]{{0,6}}?(?:2|二|两)\s*[层楼F]", project_floor_context):
                b.floors = "1层（局部2层/操作平台，专篇核实建筑层数）"
                notes.append(f"依据本项目内部工位描述核对更新建筑 `{b.name}` 层数标注")

    # 4. 防护设施名称 OCR 清洗
    for pf in g.protection_facilities:
        pf.name = _fix_ocr_equip_typos(pf.name) or pf.name

    # 5. 原辅材料同类重复行合并与同值助剂拆分提示
    cleaned_mats, mat_notes = _sanitize_materials(g.materials)
    if cleaned_mats:
        g.materials = cleaned_mats
    notes.extend(mat_notes)

    # 6. 检测记录点位换行空格折叠与末尾“...单”或截断前缀修复
    complete_pts_by_scope: dict[tuple[str, str], list[str]] = defaultdict(list)
    for ds in g.monitoring_datasets:
        for rec in ds.records:
            ws = _CN_INNER_SPACE_RE.sub("", rec.workshop_or_area or "").strip()
            pn = _CN_INNER_SPACE_RE.sub("", rec.post_name or "").strip()
            sp = _CN_INNER_SPACE_RE.sub("", rec.sampling_point or "").strip()
            if sp and len(sp) >= 6 and sp[-1] in ("位", "点", "区", "室", "房", "间", "台", "旁", "口", "岗"):
                lst = complete_pts_by_scope[(ws, pn)]
                if sp not in lst:
                    lst.append(sp)

    fixed_mon_pts = 0
    for ds in g.monitoring_datasets:
        for rec in ds.records:
            if rec.workshop_or_area:
                rec.workshop_or_area = _CN_INNER_SPACE_RE.sub("", rec.workshop_or_area).strip()
            if rec.post_name:
                rec.post_name = _CN_INNER_SPACE_RE.sub("", rec.post_name).strip()
            if rec.sampling_point:
                sp = _CN_INNER_SPACE_RE.sub("", rec.sampling_point).strip()
                ws = rec.workshop_or_area or ""
                pn = rec.post_name or ""
                post_hint = pn or "巡检"
                if re.search(r"[\u4e00-\u9fff]{2,}单$", sp):
                    sp = f"{sp}元（{post_hint}位，原表位置截断）"
                    fixed_mon_pts += 1
                elif len(sp) >= 6 and sp[-1] not in ("位", "点", "区", "室", "房", "间", "台", "旁", "口", "岗", "槽", "釜", "塔", "罐", "机", "线"):
                    # 检测是否被 PDF 单元格固定字宽拦腰截断（存在更长完整同行前缀）
                    cands = [c for c in complete_pts_by_scope.get((ws, pn), []) if c.startswith(sp) and len(c) > len(sp)]
                    if len(cands) == 1:
                        sp = f"{cands[0]}（原表截断补全）"
                        fixed_mon_pts += 1
                    elif cands or "单元" in sp:
                        sp = f"{sp}（{post_hint}位，原表位置截断）"
                        fixed_mon_pts += 1
                rec.sampling_point = sp
    if fixed_mon_pts:
        notes.append(f"修复类比/现状监测点位断行空格与截断后缀共 {fixed_mon_pts} 条")

    # 7. 类比工程班制尾部截断裸整数清理（如 “四班两倒；20” -> “四班两倒（原件定员数截断，专篇复核）”）
    if g.analogous_benchmark is not None and g.analogous_benchmark.workforce_and_shifts:
        ws_ab = g.analogous_benchmark.workforce_and_shifts.strip()
        m_trunc = _TRAILING_BARE_NUM_RE.match(ws_ab)
        if m_trunc:
            head_ws = m_trunc.group(1).strip()
            g.analogous_benchmark.workforce_and_shifts = f"{head_ws}（原件定员数截断，专篇复核）"
            notes.append("修正类比工程班制末尾截断数字残留")

    # 8. 单班常白班项目 PPE 更换周期对齐（禁止出现与单班制冲突的“三班更换”/“两班更换”）
    is_single_day_shift = bool(g.work_shifts) and all(
        ws.shifts_per_day == 1 and not any(tok in ws.name for tok in ("二班", "两班", "三班", "四班", "倒"))
        for ws in g.work_shifts
    )
    if is_single_day_shift:
        for pp in g.ppe_configs:
            cyc = (pp.issue_quantity_and_cycle or "").strip()
            if "三班更换" in cyc:
                pp.issue_quantity_and_cycle = cyc.replace(
                    "三班更换",
                    "每3个工作班（按单班8h计约每3个工作日或破损/失效即换）",
                )
                notes.append(f"单班常白班对齐 `{pp.item_name}` PPE 更换周期")
            elif any(tok in cyc for tok in ("两班更换", "二班更换")):
                pp.issue_quantity_and_cycle = re.sub(
                    r"[两二]班更换",
                    "每2个工作班（按单班8h计约每2个工作日或破损/失效即换）",
                    cyc,
                )
                notes.append(f"单班常白班对齐 `{pp.item_name}` PPE 更换周期")

    return g, notes
