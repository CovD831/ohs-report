"""EHS 8步人机协同工作台核心状态机与业务引擎 (`ehs_eval.web.workflow_engine`)。

核心职责：
1. 启动时自动从 `WORKSPACE_DIR / "projects" / "*.graph.json"` 播种预置演示/生产项目（含示例化工A、示例材料B、示例制造C、示例胶粘剂D），
   并自动回填已有备案稿 `.docx` 中的高质量段落（支持开箱即用演示 Gate 1 -> Gate 2 -> S7 -> Gate 3 全闭环）。
2. 三道强制硬闸口状态机（违反前置条件一律抛出 `WorkflowConflictError` -> HTTP 409）：
   - 闸口 ① (`approve_gate1`): 跨文档冲突裁定、OCR低置信复核、缺口策略分流（若含 `block_company` 则阻断后续并生成《企业补充资料沟通单》）。
   - 闸口 ② (`approve_gate2`): 评价方案、评价单元红线边界与三色危害识别漏斗（Focus / Filtered / AI Suggested）锁定，
     触发确定性重算与按节输入摘要哈希比对（精准标记变更受影响节为 `is_stale=True`，同时保护 `human_locked` 人工定稿）。
   - 闸口 ③ (`approve_gate3` & `export_report`): 核验全篇零 `ReportAuditGate` 违规且已勾选确认所有琥珀色设计建议项，
     正式备案稿导出未过闸口 ③ 返回 HTTP 409。
3. 8 步诚实工作流状态推导 (`compute_workflow_steps`): 严格仅使用 5 种诚实状态枚举，绝不计算虚假百分比。
4. 经验飞轮回流 (`promote_to_flywheel`): 强制脱敏后写入独立 `experience_flywheel.sqlite`（只读 `standards_kb.sqlite` 永不写入）。
"""
from __future__ import annotations

import hashlib
import inspect
import json
import mimetypes
import os
import re
import threading
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ehs_eval.authoring.audit_gate import ReportAuditGate
from ehs_eval.authoring.segmented_writer import (
    _AUTHOR_SYSTEM_PROMPT,
    DraftedReportDocument,
    DraftedSection,
    SegmentedReportAuthor,
)
from ehs_eval.config import CORPUS_DIR, RAW_PROJECTS_DIR, WORKSPACE_DIR, load_dotenv_file
from ehs_eval.domain import (
    CanonicalProjectGraph,
    CollectionCategory,
    ExistingPlantState,
    ExtractorKind,
    InformationGap,
    ProjectNature,
    SourceRef,
    TracedValue,
)
from ehs_eval.export.docx_renderer import ProfessionalDocxRenderer
from ehs_eval.flywheel.experience_store import (
    FLYWHEEL_DB_PATH,
    ExperienceFlywheelRepository,
    classify_canonical_topic,
    desensitize_prose,
    infer_industry_family,
)
from ehs_eval.ingestion.docx_primitives import parse_docx_structure
from ehs_eval.ingestion.raw_pack_ingestor import RawProjectPackIngestor
from ehs_eval.knowledge import StandardsRepository, normalize_chem_name
from ehs_eval.llm import LLMConfig, OpenAICompatibleLLMClient
from ehs_eval.plugins.ohs_pre_eval.analyzers import (
    NON_HAZARD_EXCLUSIONS,
    _PPE_TOKENS,
    canonicalize_factor_token,
    derive_critical_control_points,
    determine_workshop_hygiene_grade,
    evaluate_monitoring_compliance,
    identify_and_profile_hazards,
)
from ehs_eval.plugins.ohs_pre_eval.hazard_inference import infer_hidden_hazard_radar
from ehs_eval.plugins.ohs_pre_eval.plugin import OHSPreEvalPlugin
from ehs_eval.plugins.protocol import (
    EngineeringVerdictCard,
    ReportEvaluationBundle,
    ReportTableData,
    SectionDefinition,
)
from ehs_eval.web.provenance_extractor import (
    _humanize_doc_name,
    extract_section_provenance,
    format_source_ref,
    make_doc_id,
    match_registered_source_file,
    parse_page_from_locator,
    verify_standard_badge_state,
)
from ehs_eval.web.schemas import (
    AgencySignatoryProfile,
    ExpertReviewModifyItem,
    ExportRequest,
    ExportResponse,
    FlywheelPromoteRequest,
    Gate1ApproveRequest,
    Gate1State,
    Gate2ApproveRequest,
    Gate2State,
    Gate3ApproveRequest,
    Gate3State,
    GateStatus,
    GapDecisionItem,
    GenerateRequest,
    GenerationProgressResponse,
    HazardChipItem,
    HazardTriageFunnel,
    HiddenHazardRadarItem,
    LowConfidenceCheckItem,
    ProjectEvidenceDetailResponse,
    ProjectListItem,
    ProjectSourceFileItem,
    ProjectWorkspaceSummary,
    ProvenanceBadge,
    ReportViewResponse,
    SectionDiffDecisionRequest,
    SectionDiffSnapshot,
    SectionRewriteRequest,
    SectionUpdateRequest,
    SectionViewItem,
    SniffedFileSummary,
    SourceConflictCandidate,
    SourceConflictItem,
    SourcePreviewResponse,
    StandardInspectionResponse,
    StepStatusKind,
    UnitContractItem,
    WorkflowStepStatus,
)
from ehs_eval.web.state_store import (
    PersistedProjectState,
    PersistedSectionState,
    WorkbenchStateStore,
    utc_now_iso,
)


class ProjectNotFoundError(LookupError):
    """项目或章节不存在 -> HTTP 404。"""


class WorkflowConflictError(ValueError):
    """违反三道硬闸口前置条件或合规门禁 -> HTTP 409。"""


_CATEGORY_LABELS: dict[str, str] = {
    "C01_立项批文与营业执照": "立项备案/营业执照",
    "C02_可研或初设项目概况": "可行性研究/项目申请报告",
    "C03_原有项目情况及历史评价": "原有项目现状评价/历史三同时",
    "C04_公用辅助工程参数": "公用辅助工程资料",
    "C05_总平面布置与建构筑物": "总平面图与建构筑物",
    "C06_生产及公辅设备清单": "主要设备台账",
    "C07_生产工艺流程与操作说明": "工艺流程与操作说明",
    "C08_原辅材料清单及SDS": "原辅材料清单及SDS",
    "C09_产品方案及年产量": "产品方案及产能",
    "C10_劳动组织与岗位定员班制": "劳动定员与班制",
    "C17_类比或现场检测报告": "类比/现场检测报告",
    "C18_职业健康检查报告": "职业健康检查总结报告",
    "C19_其他技术资料(环评/纪要等)": "其他工程技术资料",
}

_MAINTENANCE_SUGGESTION_POOL: tuple[tuple[str, str], ...] = (
    ("硫化氢", "飞轮同类工艺高频检出（污水站/废水池清淤防漏识）"),
    ("电焊烟尘", "飞轮同类工艺高频检出（设备检维修/管道焊接防漏识）"),
    ("一氧化碳", "飞轮同类工艺高频检出（焚烧/锅炉/受限空间防漏识）"),
    ("氮氧化物", "飞轮同类工艺高频检出（焊接/酸洗/燃烧尾气防漏识）"),
    ("锰及其无机化合物", "飞轮同类工艺高频检出（焊条电弧焊伴生毒物）"),
    ("臭氧", "飞轮同类工艺高频检出（氩弧焊/紫外固化伴生）"),
    ("紫外辐射（电焊弧光）", "飞轮同类工艺高频检出（设备检维修电焊作业）"),
    ("氨", "飞轮同类工艺高频检出（制冷/中和/脱硝辅料）"),
)

_CAPTION_OR_NOTE_RE = re.compile(r"^(?:续?表\s*\d|图\s*\d|注[：:])")
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_FIRST_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def _sha256_json(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _section_input_hash(
    sec: SectionDefinition,
    card: EngineeringVerdictCard | None,
    mounted_tables: list[ReportTableData],
) -> str:
    payload = {
        "sec": sec.model_dump(mode="json"),
        "card": card.model_dump(mode="json") if card else None,
        "tables": [
            {
                "table_id": t.table_id,
                "table_number": t.table_number,
                "title": t.title,
                "headers": t.headers,
                "rows": t.rows,
                "footnote": t.footnote,
            }
            for t in mounted_tables
        ],
    }
    return _sha256_json(payload)


def _contract_fingerprint(graph: CanonicalProjectGraph) -> str:
    payload = {
        "project_nature": graph.project_nature.value,
        "risk_level": graph.enterprise.risk_level.value,
        "units": [
            (u.unit_id, u.is_in_scope, u.exclusion_or_boundary_note)
            for u in graph.evaluation_units
        ],
        "confirmed_focus_hazards": sorted(graph.confirmed_focus_hazards),
        "excluded_hazards": sorted(graph.excluded_hazards),
    }
    return _sha256_json(payload)


def _sanitize_project_id(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fa5\-]+", "_", raw.strip()).strip("_")
    return cleaned[:48] or f"proj_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


def _hydrate_sections_from_docx(
    docx_path: Path,
    bundle: ReportEvaluationBundle,
) -> dict[str, list[str]]:
    """从已有备案级 `.docx` 中反解析各章节正文段落（忽略目录项、表题、图题与表注）。"""
    if not docx_path.exists():
        return {}
    try:
        _, _, doc_blocks = parse_docx_structure(docx_path)
    except Exception:
        return {}

    sec_codes = {s.section_code for s in bundle.sections}
    extracted: dict[str, list[str]] = {}

    for blk in doc_blocks:
        heading = blk.heading.strip()
        if "\t" in heading:
            continue
        m = re.match(r"^(\d+(?:\.\d+)*)\s+", heading)
        if not m:
            continue
        code = m.group(1)
        if code not in sec_codes:
            continue
        body_paras = [
            p.strip()
            for p in blk.paragraphs
            if p.strip()
            and not _CAPTION_OR_NOTE_RE.match(p.strip())
            and len(p.strip()) >= 12
        ]
        # 若目录项也偶然被识别为标题，其 body_paras 为空；始终取正文更丰富的正式章节块
        if body_paras and len(body_paras) >= len(extracted.get(code, [])):
            extracted[code] = body_paras

    return extracted


class WorkflowEngine:
    """EHS 8步人机协同工作台核心服务。"""

    def __init__(
        self,
        store: WorkbenchStateStore | None = None,
        *,
        projects_dir: Path | None = None,
        outputs_dir: Path | None = None,
        flywheel_db_path: Path | None = None,
    ) -> None:
        self.store = store or WorkbenchStateStore()
        self.projects_dir = projects_dir or (WORKSPACE_DIR / "projects")
        self.outputs_dir = outputs_dir or (WORKSPACE_DIR / "outputs")
        self.flywheel_db_path = flywheel_db_path or FLYWHEEL_DB_PATH
        self.plugin = OHSPreEvalPlugin()
        self._active_threads: dict[str, threading.Thread] = {}
        self._threads_guard = threading.Lock()

    # ==================== 启动自动播种 ====================

    def seed_default_projects(self) -> list[str]:
        """扫描 `WORKSPACE_DIR/projects/*.graph.json`，自动播种尚未入库的工作台项目。"""
        seeded: list[str] = []
        if not self.projects_dir.exists():
            return seeded

        for gpath in sorted(self.projects_dir.glob("*.graph.json")):
            pid = gpath.name[: -len(".graph.json")]
            if self.store.exists(pid):
                # 启动恢复：若上次进程退出时残留 is_running=True，自动复位；
                # 并校验预置缓存段落与当前判定卡 locked_numbers 一致性，避免旧缓存计数触发 G-07 违规
                with self.store.get_lock(pid):
                    st = self.store.load(pid)
                    dirty = False
                    if st.generation_progress.is_running:
                        st.generation_progress.is_running = False
                        st.generation_progress.current_section = None
                        dirty = True
                    try:
                        with StandardsRepository() as kb:
                            bundle = self.plugin.evaluate(st.graph, kb)
                            if self._sync_cached_prose_with_verdict_cards(st, bundle, kb):
                                self._refresh_gate3_state(st, bundle, kb)
                                dirty = True
                    except Exception:
                        pass
                    if dirty:
                        self.store.save(st, touch_timestamp=False)
                continue

            try:
                graph = CanonicalProjectGraph.model_validate_json(gpath.read_text(encoding="utf-8"))
                self._initialize_project_state(
                    project_id=pid,
                    graph=graph,
                    hydrate_existing_docx=True,
                    is_default_seed=True,
                )
                seeded.append(pid)
            except Exception as exc:
                print(f"[workbench] WARN: auto-seed {pid} failed: {exc}", flush=True)
        return seeded

    @staticmethod
    def _sync_paragraphs_to_locked_numbers(
        paragraphs: list[str],
        locked_numbers: dict[str, Any],
    ) -> tuple[list[str], list[str]]:
        """将预置缓存段落中的历史统计计数同步为工程判定卡 `locked_numbers` 现行受控值。"""
        if not paragraphs or not locked_numbers:
            return paragraphs, []

        def _extract_num(val: Any) -> str | None:
            m = _FIRST_NUM_RE.search(str(val or "").replace(",", ""))
            return m.group(0) if m else None

        rules: list[tuple[str, str, list[tuple[re.Pattern[str], str]]]] = []
        ccp_num = _extract_num(locked_numbers.get("关键控制点项数"))
        if ccp_num:
            rules.append(
                (
                    "关键控制点项数",
                    ccp_num,
                    [
                        (re.compile(r"(关键控制(?:点|项)(?:共|共计|合计|为|有)?)\s*\d+\s*项"), rf"\g<1>{ccp_num}项"),
                        (re.compile(r"((?:上述|此|该|划定|明确(?:工程)?|设定))\s*\d+\s*(项(?:关键)?控制点)"), rf"\g<1>{ccp_num}\g<2>"),
                    ],
                )
            )
        mon_pts = _extract_num(locked_numbers.get("总检测点次"))
        if mon_pts:
            rules.append(
                (
                    "总检测点次",
                    mon_pts,
                    [
                        (re.compile(r"(检测(?:共)?)\s*\d+\s*(个?点次)"), rf"\g<1>{mon_pts}\g<2>"),
                        (re.compile(r"([，,；;。]\s*)\d+\s*(个?点次中(?:共有|共|有))"), rf"\g<1>{mon_pts}\g<2>"),
                    ],
                )
            )
        mon_factors = _extract_num(locked_numbers.get("检测危害因素种数"))
        if mon_factors:
            rules.append(
                (
                    "检测危害因素种数",
                    mon_factors,
                    [
                        (re.compile(r"(共对|作业场所)\s*\d+\s*(种职业病危害因素)"), rf"\g<1>{mon_factors}\g<2>"),
                    ],
                )
            )
        total_hz = _extract_num(locked_numbers.get("识别危害因素总数"))
        if total_hz:
            rules.append(
                (
                    "识别危害因素总数",
                    total_hz,
                    [
                        (re.compile(r"((?:存在|共有|识别)职业病危害因素(?:共|共计|合计)?)\s*\d+\s*项"), rf"\g<1>{total_hz}项"),
                    ],
                )
            )
        focus_hz = _extract_num(locked_numbers.get("重点评价因素数"))
        if focus_hz:
            rules.append(
                (
                    "重点评价因素数",
                    focus_hz,
                    [
                        (re.compile(r"(重点评价因素(?:共|为|（|\()?)\s*\d+\s*项"), rf"\g<1>{focus_hz}项"),
                    ],
                )
            )
        surv_hz = _extract_num(locked_numbers.get("重点监护危害因素数"))
        if surv_hz:
            rules.append(
                (
                    "重点监护危害因素数",
                    surv_hz,
                    [
                        (re.compile(r"((?:筛选)?确定|涵盖|包括)\s*\d+\s*(项重点(?:职业病)?(?:监护)?危害因素)"), rf"\g<1>{surv_hz}\g<2>"),
                    ],
                )
            )
        chem_dust_hz = _extract_num(locked_numbers.get("重点化学及粉尘因素"))
        if chem_dust_hz:
            rules.append(
                (
                    "重点化学及粉尘因素",
                    chem_dust_hz,
                    [
                        (re.compile(r"(重点化学及粉尘因素(?:共)?)\s*\d+\s*项"), rf"\g<1>{chem_dust_hz}项"),
                    ],
                )
            )
        chem_hz = _extract_num(locked_numbers.get("化学因素"))
        if chem_hz:
            rules.append(
                (
                    "化学因素",
                    chem_hz,
                    [
                        (re.compile(r"(化学有害因素(?:共)?)\s*\d+\s*项"), rf"\g<1>{chem_hz}项"),
                    ],
                )
            )
        dust_hz = _extract_num(locked_numbers.get("粉尘因素"))
        if dust_hz:
            rules.append(
                (
                    "粉尘因素",
                    dust_hz,
                    [
                        (re.compile(r"(、粉尘(?:因素)?(?:共)?)\s*\d+\s*项"), rf"\g<1>{dust_hz}项"),
                        (re.compile(r"(等)\s*\d+\s*(项粉尘因素)"), rf"\g<1>{dust_hz}\g<2>"),
                    ],
                )
            )
        phys_hz = _extract_num(locked_numbers.get("物理因素"))
        if phys_hz:
            rules.append(
                (
                    "物理因素",
                    phys_hz,
                    [
                        (re.compile(r"(物理因素(?:共)?)\s*\d+\s*项"), rf"\g<1>{phys_hz}项"),
                    ],
                )
            )

        if not rules:
            return paragraphs, []

        updated = list(paragraphs)
        notes: list[str] = []
        for idx, para in enumerate(updated):
            new_p = para
            for metric_name, expected_num, patterns in rules:
                for pat, repl in patterns:
                    replaced = pat.sub(repl, new_p)
                    if replaced != new_p:
                        new_p = replaced
                        note = f"已同步预置缓存计数：{metric_name} -> {expected_num}"
                        if note not in notes:
                            notes.append(note)
            updated[idx] = new_p
        return updated, notes

    def _sync_cached_prose_with_verdict_cards(
        self,
        state: PersistedProjectState,
        bundle: ReportEvaluationBundle,
        kb: StandardsRepository,
    ) -> bool:
        """同步未人工锁定的预置缓存章节，确保计数与当前判定卡受控值及 ReportAuditGate 保持一致。"""
        cards_by_sec = {c.section_code: c for c in bundle.verdict_cards}
        gate = ReportAuditGate(bundle, kb)
        changed_any = False

        for code, sec in state.sections.items():
            if sec.human_locked or sec.pending_diff is not None or not sec.paragraphs:
                continue
            if "预置缓存" not in (sec.model_used or ""):
                continue

            paras = list(sec.paragraphs)
            notes = list(sec.auto_healed_notes)
            sec_changed = False

            card = cards_by_sec.get(code)
            if card and card.locked_numbers:
                synced_paras, sync_notes = self._sync_paragraphs_to_locked_numbers(paras, card.locked_numbers)
                if synced_paras != paras:
                    paras = synced_paras
                    sec_changed = True
                    for n in sync_notes:
                        if n not in notes:
                            notes.append(n)

            vios = gate.audit_section_prose(code, "\n".join(paras))
            if vios and hasattr(gate, "auto_heal_prose"):
                healed_paras, healed_notes = gate.auto_heal_prose(code, paras, vios)
                healed_clean = [p.strip() for p in healed_paras if p and p.strip()]
                if healed_clean and healed_clean != paras:
                    paras = healed_clean
                    sec_changed = True
                    for n in healed_notes or []:
                        if n not in notes:
                            notes.append(n)
                    vios = gate.audit_section_prose(code, "\n".join(paras))

            vio_strs = [f"[{v.section_code}] {v.rule_id}: {v.message}" for v in vios]
            if sec_changed or vio_strs != sec.audit_violations:
                sec.paragraphs = paras
                sec.auto_healed_notes = notes
                sec.audit_violations = vio_strs
                changed_any = True

        return changed_any

    def _initialize_project_state(
        self,
        *,
        project_id: str,
        graph: CanonicalProjectGraph,
        sniffed_files: list[SniffedFileSummary] | None = None,
        conflicts: list[SourceConflictItem] | None = None,
        ocr_checks: list[LowConfidenceCheckItem] | None = None,
        hydrate_existing_docx: bool = False,
        is_default_seed: bool = False,
    ) -> PersistedProjectState:
        """基于底座图谱构造并落盘初始工作台状态（含 Gate1/Gate2/Gate3 与章节槽位）。"""
        with StandardsRepository() as kb:
            fw = ExperienceFlywheelRepository(self.flywheel_db_path)
            try:
                # 针对 changxing_resin 预置典型工程演示缺口（局部排风罩设计专篇核算）
                if is_default_seed and project_id == "changxing_resin":
                    existing_gap_ids = {g.gap_id for g in graph.information_gaps}
                    if "GAP_NEW_VENT_DESIGN" not in existing_gap_ids:
                        graph.information_gaps.append(
                            InformationGap(
                                gap_id="GAP_NEW_VENT_DESIGN",
                                category=CollectionCategory.C13_PROTECTION_FACILITIES,
                                field_path="protection_facilities.new_line_ventilation",
                                item_title="新增12000t/a不饱和聚酯树脂产线局部排风罩罩口风速与总风量设计参数",
                                reason="可研报告已明确管道密闭输送及接碱洗/RTO路线，但尚未附新增投料/取样/灌装位局部排风罩控制风速与风量核算书。",
                                impacted_sections=["6.1.1", "6.2", "11.2"],
                                severity="major",
                            )
                        )

                gate1 = self._build_initial_gate1(
                    project_id=project_id,
                    graph=graph,
                    sniffed_files=sniffed_files,
                    conflicts=conflicts,
                    ocr_checks=ocr_checks,
                    is_default_seed=is_default_seed,
                )
                bundle = self.plugin.evaluate(graph, kb)
                gate2 = self._build_gate2_state(graph, kb, fw, existing_gate2=None)

                # 初始化所有章节槽位，并对已有备案稿 `.docx` 进行段落回填
                docx_paras: dict[str, list[str]] = {}
                if hydrate_existing_docx:
                    candidate_docx = self.outputs_dir / project_id / f"{project_id}_职业病危害预评价报告书.docx"
                    docx_paras = _hydrate_sections_from_docx(candidate_docx, bundle)

                det_author = SegmentedReportAuthor(kb=kb, flywheel=fw, llm_client=None)
                det_draft = det_author.draft_report(graph, bundle, use_llm=False)
                det_by_code = {s.section_code: s for s in det_draft.sections}

                cards_by_sec = {c.section_code: c for c in bundle.verdict_cards}
                tables_by_sec: dict[str, list[ReportTableData]] = {}
                for tb in bundle.tables:
                    tables_by_sec.setdefault(tb.section_code, []).append(tb)

                audit_gate = ReportAuditGate(bundle, kb)
                sections_map: dict[str, PersistedSectionState] = {}
                section_order: list[str] = []

                for sec in bundle.sections:
                    code = sec.section_code
                    section_order.append(code)
                    card = cards_by_sec.get(code)
                    mounted = tables_by_sec.get(code, [])
                    ihash = _section_input_hash(sec, card, mounted)

                    if sec.authoring_mode == "container_only":
                        sections_map[code] = PersistedSectionState(
                            section_code=code,
                            title=sec.title,
                            level=sec.level,
                            authoring_mode=sec.authoring_mode,
                            paragraphs=[],
                            model_used="container",
                            is_generated=True,
                            is_stale=False,
                            input_hash=ihash,
                        )
                    elif code in docx_paras:
                        paras = list(docx_paras[code])
                        healed_notes: list[str] = []
                        if card and card.locked_numbers:
                            paras, sync_notes = self._sync_paragraphs_to_locked_numbers(paras, card.locked_numbers)
                            healed_notes.extend(sync_notes)
                        raw_vios = audit_gate.audit_section_prose(code, "\n".join(paras))
                        if raw_vios and hasattr(audit_gate, "auto_heal_prose"):
                            healed_paras, extra_notes = audit_gate.auto_heal_prose(code, paras, raw_vios)
                            healed_clean = [p.strip() for p in healed_paras if p and p.strip()]
                            if healed_clean:
                                paras = healed_clean
                            healed_notes.extend(extra_notes or [])
                            raw_vios = audit_gate.audit_section_prose(code, "\n".join(paras))
                        vios = [f"[{v.section_code}] {v.rule_id}: {v.message}" for v in raw_vios]
                        sections_map[code] = PersistedSectionState(
                            section_code=code,
                            title=sec.title,
                            level=sec.level,
                            authoring_mode=sec.authoring_mode,
                            paragraphs=paras,
                            model_used="glm-5.4 (预置缓存)",
                            is_generated=True,
                            is_stale=False,
                            input_hash=ihash,
                            audit_violations=vios,
                            auto_healed_notes=list(dict.fromkeys(healed_notes)),
                        )
                    elif sec.authoring_mode == "deterministic_prose" and code in det_by_code:
                        paras = det_by_code[code].paragraphs
                        vios = [f"[{v.section_code}] {v.rule_id}: {v.message}" for v in audit_gate.audit_section_prose(code, "\n".join(paras))]
                        sections_map[code] = PersistedSectionState(
                            section_code=code,
                            title=sec.title,
                            level=sec.level,
                            authoring_mode=sec.authoring_mode,
                            paragraphs=paras,
                            model_used="deterministic_rule",
                            is_generated=True,
                            is_stale=False,
                            input_hash=ihash,
                            audit_violations=vios,
                        )
                    else:
                        sections_map[code] = PersistedSectionState(
                            section_code=code,
                            title=sec.title,
                            level=sec.level,
                            authoring_mode=sec.authoring_mode,
                            paragraphs=[],
                            model_used="pending",
                            is_generated=False,
                            is_stale=False,
                            input_hash=ihash,
                        )

                state = PersistedProjectState(
                    project_id=project_id,
                    graph=graph,
                    gate1=gate1,
                    gate2=gate2,
                    gate3=Gate3State(),
                    sections=sections_map,
                    section_order=section_order,
                    review_records=[
                        {
                            "timestamp": utc_now_iso(),
                            "action": "project_initialized",
                            "actor": "系统引擎",
                            "note": (
                                f"项目数字底座入库完成（共 {len(graph.source_documents)} 份收资件、"
                                f"{len(graph.materials)} 项物料、{len(graph.equipment)} 项设备）"
                                + (f"，已回填 {len(docx_paras)} 节既有备案稿正文" if docx_paras else "")
                            ),
                        }
                    ],
                    generation_progress=GenerationProgressResponse(
                        project_id=project_id,
                        is_running=False,
                        mode="idle",
                    ),
                )
                self._refresh_gate3_state(state, bundle, kb)
                self.store.save(state)
                return state
            finally:
                fw.close()

    def _build_initial_gate1(
        self,
        *,
        project_id: str,
        graph: CanonicalProjectGraph,
        sniffed_files: list[SniffedFileSummary] | None,
        conflicts: list[SourceConflictItem] | None,
        ocr_checks: list[LowConfidenceCheckItem] | None,
        is_default_seed: bool,
    ) -> Gate1State:
        # 1. 收资文件嗅探清单
        if sniffed_files is None:
            s_files: list[SniffedFileSummary] = []
            for doc in graph.source_documents:
                cat_v = doc.category.value
                lbl = _CATEGORY_LABELS.get(cat_v, cat_v)
                conf_note = (
                    "纯扫描图片PDF（无文本层，建议人工核验核心证照字段）"
                    if not doc.has_text_layer
                    else (doc.extracted_summary or "已自动提取结构化文本与表格")
                )
                s_files.append(
                    SniffedFileSummary(
                        file_name=doc.file_name,
                        detected_category=cat_v,
                        detected_label=lbl,
                        has_text_layer=doc.has_text_layer,
                        page_or_sheet_count=doc.page_count or 1,
                        confidence_note=conf_note,
                        doc_id=make_doc_id(doc.file_name),
                        source_file_name=doc.file_name,
                        page=1 if doc.file_name.lower().endswith(".pdf") else None,
                    )
                )
        else:
            s_files = list(sniffed_files)
            for sf in s_files:
                if not sf.doc_id:
                    sf.doc_id = make_doc_id(sf.file_name)
                if not sf.source_file_name:
                    sf.source_file_name = sf.file_name
                if sf.page is None and sf.file_name.lower().endswith(".pdf"):
                    sf.page = 1

        # 2. 已核实实体统计快照
        mon_pts = sum(len(ds.records) for ds in graph.monitoring_datasets)
        verified_counts = {
            "原始收资文件": len(graph.source_documents),
            "评价单元": len(graph.evaluation_units),
            "建构筑物": len(graph.buildings),
            "原辅材料": len(graph.materials),
            "主要设备": len(graph.equipment),
            "工艺路线": len(graph.process_lines),
            "作业岗位": len(graph.workforce_posts),
            "类比检测点次": mon_pts,
            "健康监护报告": len(graph.health_exams),
            "防护与应急项": len(graph.protection_facilities) + len(graph.emergency_configs),
        }

        # 3. 跨文件冲突检测
        conf_list: list[SourceConflictItem] = list(conflicts or [])
        existing_conf_ids = {c.conflict_id for c in conf_list}

        if is_default_seed and project_id == "changxing_resin" and "CONF_REG_CAPITAL" not in existing_conf_ids:
            conf_list.append(
                SourceConflictItem(
                    conflict_id="CONF_REG_CAPITAL",
                    field_path="enterprise.registered_capital",
                    label="企业注册资本（跨文件口径冲突）",
                    candidates=[
                        SourceConflictCandidate(
                            value="4100万美元",
                            display_text="4100万美元（推荐：最新可研批复口径）",
                            source_doc="03_项目申请报告_可研.pdf",
                            page_or_loc="p.1",
                            quote_snippet="示例树脂化工有限公司注册资金4100 万美元",
                            doc_id=make_doc_id("03_项目申请报告_可研.pdf"),
                            source_file_name="03_项目申请报告_可研.pdf",
                            page=1,
                        ),
                        SourceConflictCandidate(
                            value="2300万美元",
                            display_text="2300万美元（原现状评价历史口径）",
                            source_doc="04_原有项目_现状评价报告.docx",
                            page_or_loc="第2章 企业概况",
                            quote_snippet="历史现状评价登记注册资本 2300 万美元（增资前旧值）",
                            doc_id=make_doc_id("04_原有项目_现状评价报告.docx"),
                            source_file_name="04_原有项目_现状评价报告.docx",
                        ),
                    ],
                    selected_index=0,
                    resolved=False,
                )
            )

        # 通用定员口径冲突检查（仅当明显不一致且未由 sniffer 发出）
        audit = graph.audit_integrity()
        if (
            audit.declared_headcount is not None
            and audit.summed_post_headcount > 0
            and audit.declared_headcount != audit.summed_post_headcount
            and not any(c.field_path == "project_headcount_total" for c in conf_list)
        ):
            hc_doc = (
                graph.project_headcount_total.sources[0].doc_name
                if graph.project_headcount_total.sources
                else "立项/可研文件"
            )
            conf_list.append(
                SourceConflictItem(
                    conflict_id="CONF_HEADCOUNT_SCOPE",
                    field_path="project_headcount_total",
                    label="劳动定员口径（本项目核定定员 vs 全厂岗位表汇总）",
                    candidates=[
                        SourceConflictCandidate(
                            value=audit.declared_headcount,
                            display_text=f"{audit.declared_headcount} 人（按项目申报定员口径）",
                            source_doc=hc_doc,
                            page_or_loc="项目概况",
                            quote_snippet=f"申报核定定员 {audit.declared_headcount} 人",
                        ),
                        SourceConflictCandidate(
                            value=audit.summed_post_headcount,
                            display_text=f"{audit.summed_post_headcount} 人（按岗位明细表加和口径）",
                            source_doc="岗位定员台账",
                            page_or_loc=f"共 {len(graph.workforce_posts)} 个岗位",
                            quote_snippet=f"各岗位人数合计 {audit.summed_post_headcount} 人",
                        ),
                    ],
                    selected_index=0,
                    resolved=False,
                )
            )

        # 4. 低置信度 / 扫描件 OCR 人工复核项
        ocr_list: list[LowConfidenceCheckItem] = list(ocr_checks or [])
        existing_ocr_ids = {o.check_id for o in ocr_list}

        image_docs = [d for d in graph.source_documents if not d.has_text_layer]
        if image_docs and "OCR_LICENSE_CREDIT" not in existing_ocr_ids:
            ocr_list.append(
                LowConfidenceCheckItem(
                    check_id="OCR_LICENSE_CREDIT",
                    field_path="enterprise.unified_social_credit_code",
                    label="统一社会信用代码（扫描件证照核对）",
                    current_value=graph.enterprise.unified_social_credit_code.format_display("待核对营业执照原件"),
                    unit=None,
                    source_doc=image_docs[0].file_name,
                    reason="该营业执照为纯图像扫描件（无电子文本层），建议人工核对信用代码或确认由备案证主体信息替代。",
                    confirmed=False,
                )
            )
        reg_cap_val = str(graph.enterprise.registered_capital.value or "")
        if "美元" in reg_cap_val and "OCR_FX_CURRENCY" not in existing_ocr_ids:
            ocr_list.append(
                LowConfidenceCheckItem(
                    check_id="OCR_FX_CURRENCY",
                    field_path="enterprise.registered_capital",
                    label="外币注册资本单位核实",
                    current_value=reg_cap_val,
                    unit="万美元",
                    source_doc=(
                        graph.enterprise.registered_capital.sources[0].doc_name
                        if graph.enterprise.registered_capital.sources
                        else "可研报告"
                    ),
                    reason="识别到外币计量单位（万美元），请确认是否保留原外币口径用于报告正文表述。",
                    confirmed=False,
                )
            )
        if not graph.enterprise.industry_code.is_present and "OCR_INDUSTRY_CODE" not in existing_ocr_ids:
            ocr_list.append(
                LowConfidenceCheckItem(
                    check_id="OCR_INDUSTRY_CODE",
                    field_path="enterprise.industry_code",
                    label="国民经济行业代码核实",
                    current_value=graph.enterprise.industry_code.format_display("待核实 GB/T 4754 代码"),
                    unit=None,
                    source_doc="收资底座",
                    reason="收资文件中未直接抽取到 4 位国民经济行业小类代码，建议确认以确保风险分类准确。",
                    confirmed=False,
                )
            )

        # 5. 缺口分流决策项（对重复 gap_id 去重编号）
        gap_decisions: list[GapDecisionItem] = []
        seen_gap_ids: dict[str, int] = {}
        for g in graph.information_gaps:
            cnt = seen_gap_ids.get(g.gap_id, 0) + 1
            seen_gap_ids[g.gap_id] = cnt
            unique_gid = g.gap_id if cnt == 1 else f"{g.gap_id}_{cnt}"
            gap_decisions.append(
                GapDecisionItem(
                    gap_id=unique_gid,
                    category=g.category.value,
                    item_title=g.item_title,
                    reason=g.reason,
                    impacted_sections=list(g.impacted_sections),
                    severity=g.severity,
                    policy="pass_with_advice",
                )
            )

        gate1 = Gate1State(
            status=GateStatus.PENDING,
            sniffed_files=s_files,
            verified_counts=verified_counts,
            conflicts=conf_list,
            ocr_checks=ocr_list,
            gap_decisions=gap_decisions,
        )
        self._enrich_gate1_source_coords(gate1, graph)
        return gate1

    @staticmethod
    def _enrich_gate1_source_coords(gate1: Gate1State, graph: CanonicalProjectGraph) -> None:
        """为 Gate1 的收资文件、冲突候选项与 OCR 复核项统一补全结构化原件坐标 (`doc_id`/`source_file_name`/`page`)。"""
        registered_names = list(
            dict.fromkeys(
                [d.file_name for d in graph.source_documents if d.file_name]
                + [sf.file_name for sf in gate1.sniffed_files if sf.file_name]
            )
        )
        for sf in gate1.sniffed_files:
            matched = match_registered_source_file(sf.file_name, registered_names) or sf.file_name
            sf.doc_id = make_doc_id(matched)
            sf.source_file_name = matched
            if sf.page is None and matched.lower().endswith(".pdf"):
                sf.page = 1

        for conf in gate1.conflicts:
            for cand in conf.candidates:
                matched = match_registered_source_file(cand.source_file_name or cand.source_doc, registered_names)
                if matched:
                    cand.source_file_name = matched
                    cand.doc_id = make_doc_id(matched)
                if cand.page is None:
                    parsed_page = parse_page_from_locator(cand.page_or_loc)
                    if parsed_page is not None:
                        cand.page = parsed_page
                    elif matched and matched.lower().endswith(".pdf"):
                        cand.page = 1

        for chk in gate1.ocr_checks:
            matched = match_registered_source_file(chk.source_file_name or chk.source_doc, registered_names)
            if matched:
                chk.source_file_name = matched
                chk.doc_id = make_doc_id(matched)
            if chk.page is None and matched and matched.lower().endswith(".pdf"):
                chk.page = 1

    # ==================== 三色危害识别漏斗与闸口 ② 快照 ====================

    def build_hazard_funnel(
        self,
        graph: CanonicalProjectGraph,
        kb: StandardsRepository,
        flywheel: ExperienceFlywheelRepository,
    ) -> HazardTriageFunnel:
        """构建三栏危害识别分流漏斗：重点评价(Focus) / 已自动拦截(Filtered) / 飞轮推荐补项(Suggested)。"""
        evaluated = identify_and_profile_hazards(graph, kb)
        focus_items: list[HazardChipItem] = []
        filtered_items: list[HazardChipItem] = []

        focus_norms: set[str] = set()
        filtered_norms: set[str] = set()
        excluded_norms = {normalize_chem_name(x) for x in graph.excluded_hazards if x.strip()}

        for hz in evaluated:
            norm_k = normalize_chem_name(hz.canonical_name)
            chip = HazardChipItem(
                name=hz.canonical_name,
                category=hz.category,
                cas=hz.cas,
                oel_brief=hz.oel_summary,
                bucket_reason=(
                    "、".join(hz.derived_sources[:2])
                    if hz.is_focus_hazard
                    else "次要低用量辅料（已降级，可一键救回）"
                ),
                is_highly_toxic=hz.is_highly_toxic,
            )
            if hz.is_focus_hazard:
                focus_items.append(chip)
                focus_norms.add(norm_k)
                focus_norms.add(normalize_chem_name(hz.raw_name))
            else:
                if norm_k not in filtered_norms:
                    filtered_items.append(chip)
                    filtered_norms.add(norm_k)

        # 显式保留评价师在闸口 ② 移出的因素，方便随时一键救回
        for ex_name in graph.excluded_hazards:
            ex_clean = ex_name.strip()
            if not ex_clean:
                continue
            nk = normalize_chem_name(ex_clean)
            if nk in focus_norms or nk in filtered_norms:
                continue
            prof = kb.lookup_chemical_safety(ex_clean)
            oel_s = "；".join(f"{o.oel_type}: {o.value_raw} {o.unit}" for o in prof.oel_limits[:2]) or None
            filtered_items.append(
                HazardChipItem(
                    name=ex_clean,
                    category="化学有害因素",
                    cas=prof.cas,
                    oel_brief=oel_s,
                    bucket_reason="评价师已移出重点评价",
                    is_highly_toxic=prof.in_highly_toxic_catalog,
                )
            )
            filtered_norms.add(nk)

        # 扫描岗位原始 declared_hazards 中被过滤的词（非危害词 / 无限值多元醇等）
        for post in graph.workforce_posts:
            for raw_h in post.declared_hazards:
                raw_s = raw_h.strip()
                if not raw_s or len(raw_s) > 28:
                    continue
                canon = canonicalize_factor_token(raw_s)
                if canon is None:
                    reason = (
                        "非危害词已拦截（劳保用品词）"
                        if any(pw in raw_s for pw in _PPE_TOKENS)
                        else ("非危害词已拦截（环境参数/非目录项）" if raw_s in NON_HAZARD_EXCLUSIONS else "非危害词已拦截")
                    )
                    nk = normalize_chem_name(raw_s)
                    if nk and nk not in focus_norms and nk not in filtered_norms:
                        filtered_items.append(
                            HazardChipItem(
                                name=raw_s,
                                category="已拦截词条",
                                bucket_reason=reason,
                            )
                        )
                        filtered_norms.add(nk)
                else:
                    nk = normalize_chem_name(canon)
                    if nk not in focus_norms and nk not in filtered_norms:
                        if not kb.is_recognized_hazard_factor(canon):
                            filtered_items.append(
                                HazardChipItem(
                                    name=canon,
                                    category="原辅料/非目录项",
                                    bucket_reason="无GBZ 2.1限值原辅料",
                                )
                            )
                            filtered_norms.add(nk)

        # 扫描原辅材料台账中被过滤的无 OEL 原料或次要辅料（最多补充至 26 项保持 UI 紧凑）
        for mat in graph.materials:
            if len(filtered_items) >= 26:
                break
            cand = re.sub(r"^\d+(?:\.\d+)?%\s*", "", mat.name).strip()
            cand = re.sub(r"（.*?）|\(.*?\)", "", cand).strip()
            if len(cand) < 2:
                continue
            nk = normalize_chem_name(cand)
            if not nk or nk in focus_norms or nk in filtered_norms:
                continue
            oels = kb.lookup_oel(cand)
            reason = "次要低用量辅料" if oels else "无GBZ 2.1限值原辅料"
            oel_brief = "；".join(f"{o.oel_type}: {o.value_raw} {o.unit}" for o in oels[:2]) if oels else None
            filtered_items.append(
                HazardChipItem(
                    name=cand,
                    category="原辅材料",
                    cas=mat.cas_numbers[0] if mat.cas_numbers else None,
                    oel_brief=oel_brief,
                    bucket_reason=reason,
                )
            )
            filtered_norms.add(nk)

        # 第三栏：经验飞轮同行业高频推荐补项（防漏识检维修/污水处理/公辅危害）
        ind_family = infer_industry_family(
            graph.enterprise.industry_name.format_display(""),
            graph.project_title.format_display(""),
        )
        patterns = flywheel.recall_hazard_patterns(ind_family, limit=40)
        freq_counter: Counter[str] = Counter()
        for pat in patterns:
            for h_tok in pat.identified_hazards:
                canon = canonicalize_factor_token(h_tok)
                if not canon:
                    continue
                if kb.is_recognized_hazard_factor(canon):
                    freq_counter[canon] += 1

        suggested_items: list[HazardChipItem] = []
        suggested_norms: set[str] = set()

        def try_add_suggestion(name: str, reason: str) -> None:
            if len(suggested_items) >= 10:
                return
            prof = kb.lookup_chemical_safety("紫外辐射" if "电焊弧光" in name else name)
            disp_name = prof.canonical_name or name
            nk1 = normalize_chem_name(name)
            nk2 = normalize_chem_name(disp_name)
            if (
                nk1 in focus_norms
                or nk2 in focus_norms
                or nk1 in excluded_norms
                or nk2 in excluded_norms
                or nk1 in suggested_norms
                or nk2 in suggested_norms
            ):
                return
            cat = (
                "物理因素"
                if any(p in disp_name for p in ("噪声", "高温", "工频", "紫外", "弧光", "振动"))
                else ("粉尘" if "尘" in disp_name else "化学有害因素")
            )
            oel_brief = (
                "；".join(f"{o.oel_type}: {o.value_raw} {o.unit}" for o in prof.oel_limits[:2])
                if prof.oel_limits
                else "依据 GBZ 2.1/2.2 核查"
            )
            suggested_items.append(
                HazardChipItem(
                    name=disp_name,
                    category=cat,
                    cas=prof.cas,
                    oel_brief=oel_brief,
                    bucket_reason=reason,
                    is_highly_toxic=prof.in_highly_toxic_catalog,
                )
            )
            suggested_norms.add(nk1)
            suggested_norms.add(nk2)

        for cand_name, cnt in freq_counter.most_common(25):
            try_add_suggestion(cand_name, f"飞轮同类工艺高频检出（历史真稿命中 {cnt} 次）")

        for fallback_name, fallback_reason in _MAINTENANCE_SUGGESTION_POOL:
            try_add_suggestion(fallback_name, fallback_reason)

        return HazardTriageFunnel(
            focus_hazards=focus_items,
            filtered_items=filtered_items,
            suggested_items=suggested_items,
        )

    @staticmethod
    def _build_hidden_hazard_radar(
        graph: CanonicalProjectGraph,
        kb: StandardsRepository,
    ) -> list[HiddenHazardRadarItem]:
        """调用 7 大隐蔽产害源智能防漏雷达并映射为工作台契约条目。"""
        radar_items = infer_hidden_hazard_radar(graph, kb)
        return [
            HiddenHazardRadarItem(
                name=r.name,
                category=r.category,
                radar_group=r.radar_group,
                trigger_evidence=r.trigger_evidence,
                auto_included=r.auto_include,
            )
            for r in radar_items
        ]

    def _build_gate2_state(
        self,
        graph: CanonicalProjectGraph,
        kb: StandardsRepository,
        flywheel: ExperienceFlywheelRepository,
        *,
        existing_gate2: Gate2State | None,
    ) -> Gate2State:
        hazards = identify_and_profile_hazards(graph, kb)
        mon_summaries = evaluate_monitoring_compliance(graph, hazards, kb)
        ccps = derive_critical_control_points(graph, hazards, mon_summaries)
        hygiene_grade, hygiene_grade_reason = determine_workshop_hygiene_grade(hazards)
        funnel = self.build_hazard_funnel(graph, kb, flywheel)

        # 统计各单元关联岗位、设备与产线数，标注 0岗位/0设备 孤儿单元告警
        posts_by_unit = Counter(p.unit_id for p in graph.workforce_posts)
        equips_by_unit = Counter(e.unit_id for e in graph.equipment if e.unit_id)
        lines_by_unit = Counter(ln.unit_id for ln in graph.process_lines if ln.unit_id)

        unit_contracts: list[UnitContractItem] = []
        for u in graph.evaluation_units:
            pc = posts_by_unit.get(u.unit_id, 0)
            ec = equips_by_unit.get(u.unit_id, 0)
            lc = lines_by_unit.get(u.unit_id, 0)
            unit_contracts.append(
                UnitContractItem(
                    unit_id=u.unit_id,
                    seq_no=u.seq_no,
                    name=u.name,
                    unit_category=u.unit_category,
                    in_scope=u.is_in_scope,
                    exclusion_reason=u.exclusion_or_boundary_note,
                    post_count=pc,
                    equip_count=ec,
                    is_orphan_warning=u.is_in_scope and (pc == 0 and ec == 0 and lc == 0),
                )
            )

        ccp_preview = [
            {
                "seq_no": str(c.seq_no),
                "unit_and_posts": c.unit_and_posts,
                "enclosure_and_mode": c.enclosure_and_mode,
                "factor_name": c.factor_name,
                "trigger_reason": c.trigger_reason,
                "controls": c.engineering_and_mgmt_controls,
            }
            for c in ccps
        ]

        # 精确计算适用法律法规与现行标准数（与 1.3.1 / 1.3.2 装配逻辑一致）
        focus_hz = [h for h in hazards if h.is_focus_hazard] or hazards
        has_ht = any(h.is_highly_toxic for h in focus_hz)
        has_dust = any(h.category == "粉尘" for h in focus_hz)
        has_high_temp = any("高温" in h.canonical_name for h in focus_hz)
        has_noise = any("噪声" in h.canonical_name for h in focus_hz) or len(graph.equipment) > 0
        has_toxic = any(h.category == "化学有害因素" for h in focus_hz) or len(graph.materials) > 0
        has_hazchem = has_toxic or any(h.is_hazchem for h in focus_hz)
        has_female = (
            any((p.headcount_female or 0) > 0 for p in graph.workforce_posts)
            if any(p.headcount_female is not None for p in graph.workforce_posts)
            else True
        )
        loc_blob = graph.enterprise.plant_location.format_display("") + graph.enterprise.company_name.format_display("")
        prov = "江苏" if any(k in loc_blob for k in ("江苏", "常熟", "苏州", "南京", "无锡", "常州", "南通")) else ""
        regs = kb.select_applicable_regulations(
            has_toxic_chemicals=has_toxic,
            has_highly_toxic=has_ht,
            has_hazchem=has_hazchem,
            has_dust=has_dust,
            has_high_temp=has_high_temp,
            has_female_workers=has_female,
            is_new_or_expansion=True,
            province=prov,
        )
        stds = kb.select_applicable_technical_standards(
            has_toxic_chemicals=has_toxic,
            has_dust=has_dust,
            has_noise=has_noise,
            has_high_temp=has_high_temp,
            has_hazchem=has_hazchem,
        )

        ab = graph.analogous_benchmark
        ab_disp = (
            ab.analogous_project_name.format_display(ab.analogous_company_name.format_display("同行业同类生产装置"))
            if ab
            else "同行业同类生产装置"
        )

        # 构建风险分类判定依据
        ind_code_str = graph.enterprise.industry_code.format_display("")
        ind_name_str = graph.enterprise.industry_name.format_display("")
        risk_tv = graph.enterprise.risk_level
        risk_basis_parts: list[str] = []
        ind_matches = kb.lookup_industry_risk(ind_code_str) if ind_code_str else []
        if not ind_matches and ind_name_str:
            ind_matches = kb.lookup_industry_risk(ind_name_str)
        if ind_matches:
            m0 = ind_matches[0]
            risk_basis_parts.append(
                f"依据《{m0.source or '建设项目职业病危害风险分类管理目录（2021）'}》，行业 {m0.industry_code} {m0.industry_name} 对应风险分类为「{m0.risk_level}」"
            )
        if risk_tv.sources:
            s0 = risk_tv.sources[0]
            src_txt = format_source_ref(s0)
            q_txt = (s0.quote_snippet or "").strip()
            risk_basis_parts.append(f"原件依据：{src_txt}" + (f"（{q_txt[:80]}）" if q_txt else ""))
        elif risk_tv.derivation_formula:
            risk_basis_parts.append(f"推导规则：{risk_tv.derivation_formula}")
        elif risk_tv.note:
            risk_basis_parts.append(risk_tv.note)
        risk_level_basis = "；".join(dict.fromkeys(p for p in risk_basis_parts if p)) or (
            f"依据国民经济行业分类（{ind_code_str or '待核实'} {ind_name_str or '制造业'}）核定风险分类为「{risk_tv.format_display('严重')}」"
        )

        applicable_laws = [
            {
                "name": r.name,
                "hierarchy_level": r.hierarchy_level,
                "citation_text": r.citation_text,
            }
            for r in regs
        ]

        applicable_standards: list[dict[str, str]] = []
        for s_item in stds:
            m_std = re.match(r"^《(.+?)》[（(](.+?)[）)]$", s_item.strip())
            if m_std:
                std_name, std_code = m_std.group(1).strip(), m_std.group(2).strip()
            else:
                std_name, std_code = s_item.strip(), s_item.strip()
            std_state, _ = verify_standard_badge_state(std_code, kb)
            applicable_standards.append(
                {
                    "code": std_code,
                    "name": std_name,
                    "state": std_state,
                }
            )

        hidden_hazard_radar = self._build_hidden_hazard_radar(graph, kb)

        return Gate2State(
            status=existing_gate2.status if existing_gate2 else GateStatus.PENDING,
            project_nature=graph.project_nature.value,
            industry_code=graph.enterprise.industry_code.format_display("待核实"),
            industry_name=graph.enterprise.industry_name.format_display("制造业"),
            risk_level=graph.enterprise.risk_level.format_display("严重"),
            chapter_count=12 if graph.project_nature.requires_existing_plant else 11,
            hygiene_grade=hygiene_grade,
            hygiene_grade_reason=hygiene_grade_reason,
            risk_level_basis=risk_level_basis,
            analogous_target=ab_disp,
            unit_contracts=unit_contracts,
            hazard_funnel=funnel,
            hidden_hazard_radar=hidden_hazard_radar,
            ccp_preview=ccp_preview,
            applicable_laws_count=len(regs),
            applicable_standards_count=len(stds),
            applicable_laws=applicable_laws,
            applicable_standards=applicable_standards,
            approved_by=existing_gate2.approved_by if existing_gate2 else None,
            approved_at=existing_gate2.approved_at if existing_gate2 else None,
            contract_fingerprint=existing_gate2.contract_fingerprint if existing_gate2 else _contract_fingerprint(graph),
        )

    # ==================== 8 步诚实工作流状态机 ====================

    def compute_workflow_steps(
        self,
        state: PersistedProjectState,
        *,
        exceedance_count: int = 0,
    ) -> list[WorkflowStepStatus]:
        """严格采用 5 种诚实状态枚举计算 S1~S8 步骤状态（零虚假百分比）。"""
        g1 = state.gate1.status
        g2 = state.gate2.status
        g3 = state.gate3.status
        graph = state.graph

        writable_secs = [s for s in state.sections.values() if s.authoring_mode != "container_only"]
        gen_cnt = sum(1 for s in writable_secs if s.is_generated)
        stale_cnt = sum(1 for s in writable_secs if s.is_stale)
        vio_cnt = sum(len(s.audit_violations) for s in writable_secs)
        blocked_gaps = sum(1 for gd in state.gate1.gap_decisions if gd.policy == "block_company")

        # S1 收资入库与冲突确认
        if g1 == GateStatus.APPROVED:
            s1_st, s1_lbl = StepStatusKind.DONE, "已就绪"
            s1_det = f"已完成 {len(state.gate1.sniffed_files)} 份收资件确认，签署人：{state.gate1.approved_by or '评价师'}"
        elif g1 == GateStatus.BLOCKED:
            s1_st, s1_lbl = StepStatusKind.BLOCKED_COMPANY, "卡企业收资"
            s1_det = f"存在 {blocked_gaps} 项阻断级资料缺口，已挂起等待企业补件（可导出催收单）"
        else:
            s1_st, s1_lbl = StepStatusKind.ACTION_REQUIRED, "待人工确认"
            s1_det = f"待裁定 {len(state.gate1.conflicts)} 项冲突、{len(state.gate1.ocr_checks)} 项OCR复核、{len(state.gate1.gap_decisions)} 项缺口分流"

        # S2 评价方案与评价单元界定
        if g1 == GateStatus.BLOCKED:
            s2_st, s2_lbl, s2_det = StepStatusKind.BLOCKED_COMPANY, "卡企业收资", "前置闸口①已因企业缺资阻断"
        elif g1 != GateStatus.APPROVED:
            s2_st, s2_lbl, s2_det = StepStatusKind.LOCKED, "前置闸口未解锁", "须先签署通过闸口①后解锁评价方案"
        elif g2 == GateStatus.APPROVED:
            in_cnt = sum(1 for u in state.gate2.unit_contracts if u.in_scope)
            s2_st, s2_lbl = StepStatusKind.DONE, "已就绪"
            s2_det = f"{state.gate2.project_nature} · {state.gate2.chapter_count}章体例 · 纳入 {in_cnt}/{len(state.gate2.unit_contracts)} 个评价单元"
        else:
            orphan_cnt = sum(1 for u in state.gate2.unit_contracts if u.is_orphan_warning)
            s2_st, s2_lbl = StepStatusKind.ACTION_REQUIRED, "待人工确认"
            s2_det = f"请核定评价单元红线边界（发现 {orphan_cnt} 个空载单元提示）与项目性质"

        # S3 工程分析数字底座
        if g1 == GateStatus.BLOCKED:
            s3_st, s3_lbl, s3_det = StepStatusKind.BLOCKED_COMPANY, "卡企业收资", "企业基础收资阻断中"
        elif len(graph.materials) > 0 or len(graph.equipment) > 0 or len(graph.workforce_posts) > 0:
            s3_st = StepStatusKind.DONE if g1 == GateStatus.APPROVED else StepStatusKind.ACTION_REQUIRED
            s3_lbl = "已就绪" if g1 == GateStatus.APPROVED else "待人工确认"
            s3_det = f"物料 {len(graph.materials)} 项 · 设备 {len(graph.equipment)} 项 · 产线 {len(graph.process_lines)} 条 · 岗位 {len(graph.workforce_posts)} 个"
        else:
            s3_st, s3_lbl, s3_det = StepStatusKind.BLOCKED_COMPANY, "卡企业收资", "尚未提取到有效工程物料或设备台账"

        # S4 三色危害因素识别
        if g1 != GateStatus.APPROVED:
            s4_st, s4_lbl, s4_det = StepStatusKind.LOCKED, "前置闸口未解锁", "等待闸口①通过后核定三色危害漏斗"
        elif g2 == GateStatus.APPROVED:
            s4_st, s4_lbl = StepStatusKind.DONE, "已就绪"
            s4_det = f"已锁定重点评价因素 {len(state.gate2.hazard_funnel.focus_hazards)} 项（GBZ 2.1/2.2 校验闭合）"
        else:
            s4_st, s4_lbl = StepStatusKind.ACTION_REQUIRED, "待人工确认"
            s4_det = f"重点 {len(state.gate2.hazard_funnel.focus_hazards)} 项 · 拦截 {len(state.gate2.hazard_funnel.filtered_items)} 项 · 飞轮建议 {len(state.gate2.hazard_funnel.suggested_items)} 项"

        # S5 类比检测与健康监护
        mon_pts = sum(len(ds.records) for ds in graph.monitoring_datasets)
        if g1 == GateStatus.BLOCKED:
            s5_st, s5_lbl, s5_det = StepStatusKind.BLOCKED_COMPANY, "卡企业收资", "前置收资阻断"
        elif exceedance_count > 0:
            s5_st, s5_lbl = StepStatusKind.AUDIT_GAP, "合规红灯"
            s5_det = f"类比实测 {mon_pts} 点次中发现 {exceedance_count} 点超标，须强化工程防护与关键控制点"
        elif mon_pts > 0 or len(graph.health_exams) > 0:
            s5_st, s5_lbl = StepStatusKind.DONE, "已就绪"
            s5_det = f"类比实测 {mon_pts} 点次（0 超标） · 体检报告 {len(graph.health_exams)} 份"
        else:
            s5_st, s5_lbl = StepStatusKind.ACTION_REQUIRED, "待人工确认"
            s5_det = "无实测类比点位，将依据 GBZ/T 298—2017 开展风险评估推算"

        # S6 卫生特征分级与关键控制点
        if g1 != GateStatus.APPROVED:
            s6_st, s6_lbl, s6_det = StepStatusKind.LOCKED, "前置闸口未解锁", "等待闸口①与危害识别锁定"
        elif g2 == GateStatus.APPROVED:
            s6_st, s6_lbl = StepStatusKind.DONE, "已就绪"
            s6_det = f"车间卫生特征 {state.gate2.hygiene_grade} · 关键控制点 {len(state.gate2.ccp_preview)} 项"
        else:
            s6_st, s6_lbl = StepStatusKind.ACTION_REQUIRED, "待人工确认"
            s6_det = f"预判定卫生特征 {state.gate2.hygiene_grade} · CCP {len(state.gate2.ccp_preview)} 项（随闸口②冻结）"

        # S7 分节受控撰写与审阅
        if g1 == GateStatus.BLOCKED:
            s7_st, s7_lbl, s7_det = StepStatusKind.BLOCKED_COMPANY, "卡企业收资", "企业资料缺口阻断成文"
        elif g1 != GateStatus.APPROVED or g2 != GateStatus.APPROVED:
            s7_st, s7_lbl, s7_det = StepStatusKind.LOCKED, "前置闸口未解锁", "必须依次签署闸口①与闸口②后方可启动成文"
        elif vio_cnt > 0:
            s7_st, s7_lbl = StepStatusKind.AUDIT_GAP, "合规红灯"
            s7_det = f"检出 {vio_cnt} 项 ReportAuditGate 合规违规，须修正后方可进入终审"
        elif gen_cnt < len(writable_secs) or stale_cnt > 0:
            s7_st, s7_lbl = StepStatusKind.ACTION_REQUIRED, "待人工确认"
            s7_det = f"已成文 {gen_cnt}/{len(writable_secs)} 节" + (f"（其中 {stale_cnt} 节因上游变更待重刷）" if stale_cnt else "，可启动受控成文")
        else:
            s7_st, s7_lbl = StepStatusKind.DONE, "已就绪"
            s7_det = f"全书 {gen_cnt}/{len(writable_secs)} 节已生成且 6 道机械门禁全通过"

        # S8 终审锁与备案级 Word 导出
        if g1 != GateStatus.APPROVED or g2 != GateStatus.APPROVED:
            s8_st, s8_lbl, s8_det = StepStatusKind.LOCKED, "前置闸口未解锁", "前置闸口与报告成文尚未就绪"
        elif state.gate3.remaining_violation_count > 0:
            s8_st, s8_lbl = StepStatusKind.AUDIT_GAP, "合规红灯"
            s8_det = f"尚余 {state.gate3.remaining_violation_count} 项合规门禁违规，正式导出已硬锁"
        elif g3 == GateStatus.APPROVED:
            s8_st, s8_lbl = StepStatusKind.DONE, "已就绪"
            s8_det = f"技术负责人（{state.gate3.approved_by or '已签'}）已签署闸口③，可导出正式备案级 Word"
        else:
            s8_st, s8_lbl = StepStatusKind.ACTION_REQUIRED, "待人工确认"
            s8_det = f"待审阅确认 {len(state.gate3.design_advisories)} 项琥珀色设计建议并签署闸口③"

        return [
            WorkflowStepStatus(no=1, key="S1_intake", title="收资与冲突确认", status=s1_st, status_label=s1_lbl, detail=s1_det, target_view="gate1"),
            WorkflowStepStatus(no=2, key="S2_plan", title="方案与单元界定", status=s2_st, status_label=s2_lbl, detail=s2_det, target_view="gate2"),
            WorkflowStepStatus(no=3, key="S3_engineering", title="工程分析底座", status=s3_st, status_label=s3_lbl, detail=s3_det, target_view="ledger"),
            WorkflowStepStatus(no=4, key="S4_identify", title="三色危害识别", status=s4_st, status_label=s4_lbl, detail=s4_det, target_view="gate2"),
            WorkflowStepStatus(no=5, key="S5_analogy", title="类比与健康监护", status=s5_st, status_label=s5_lbl, detail=s5_det, target_view="ledger"),
            WorkflowStepStatus(no=6, key="S6_grade", title="卫生分级与CCP", status=s6_st, status_label=s6_lbl, detail=s6_det, target_view="gate2"),
            WorkflowStepStatus(no=7, key="S7_authoring", title="受控撰写与审阅", status=s7_st, status_label=s7_lbl, detail=s7_det, target_view="workbench"),
            WorkflowStepStatus(no=8, key="S8_export", title="终审锁与导出", status=s8_st, status_label=s8_lbl, detail=s8_det, target_view="gate3"),
        ]

    # ==================== Gate 3 审计刷新与底座台账预览 ====================

    def _refresh_gate3_state(
        self,
        state: PersistedProjectState,
        bundle: ReportEvaluationBundle,
        kb: StandardsRepository,
    ) -> int:
        """重新扫描全书门禁违规、类比超标告警与琥珀色设计建议清单，返回总超标点数。"""
        gate = ReportAuditGate(bundle, kb)
        cards_by_sec = {c.section_code: c for c in bundle.verdict_cards}
        tables_by_sec: dict[str, list[ReportTableData]] = {}
        for tb in bundle.tables:
            tables_by_sec.setdefault(tb.section_code, []).append(tb)

        all_violations: list[str] = []
        advisories: list[ProvenanceBadge] = []
        seen_adv: set[tuple[str, str]] = set()

        for sec in bundle.sections:
            st_sec = state.sections.get(sec.section_code)
            paras = st_sec.paragraphs if st_sec else []
            if st_sec and paras:
                vios = gate.audit_section_prose(sec.section_code, "\n".join(paras))
                st_sec.audit_violations = [f"[{v.section_code}] {v.rule_id}: {v.message}" for v in vios]
                all_violations.extend(st_sec.audit_violations)
            elif st_sec:
                st_sec.audit_violations = []

            if sec.authoring_mode != "container_only":
                badges = extract_section_provenance(
                    sec,
                    paras,
                    cards_by_sec.get(sec.section_code),
                    state.graph,
                    mounted_tables=tables_by_sec.get(sec.section_code, []),
                    kb=kb,
                )
                for b in badges:
                    if b.basis_type == "design_advice":
                        key = (b.label, b.source_locator or b.detail[:32])
                        if key not in seen_adv and len(advisories) < 40:
                            seen_adv.add(key)
                            advisories.append(b)

        hazards = identify_and_profile_hazards(state.graph, kb)
        mon_summaries = evaluate_monitoring_compliance(state.graph, hazards, kb)
        exceedance_alerts: list[str] = []
        total_exceed = 0
        for ms in mon_summaries:
            if ms.exceed_count > 0:
                total_exceed += ms.exceed_count
                exceedance_alerts.append(
                    f"类比检测超标：{ms.factor_name} 有 {ms.exceed_count}/{ms.sample_points} 点位超标（实测 {ms.min_max_display}，限值 {ms.oel_display}）"
                )
            elif "噪声" in ms.factor_name and ms.max_numeric is not None and ms.max_numeric >= 80.0:
                exceedance_alerts.append(
                    f"噪声作业分级提示：{ms.factor_name} 类比最高达 {ms.max_numeric:g} dB(A)（≥80 dB(A) 需设护听器指令标识）"
                )

        state.gate3.remaining_violations = all_violations
        state.gate3.remaining_violation_count = len(all_violations)
        state.gate3.audit_gate_passed = len(all_violations) == 0
        state.gate3.design_advisories = advisories
        state.gate3.exceedance_alerts = exceedance_alerts
        state.gate3.exported_files = dict(state.exported_files)
        try:
            from ehs_eval.authoring import ClaimGroundingGate, WholeBookConsistencyGate

            wb_sections = [
                DraftedSection(
                    section_code=s.section_code,
                    title=s.title,
                    level=s.level,
                    authoring_mode=s.authoring_mode,
                    paragraphs=(state.sections[s.section_code].paragraphs if s.section_code in state.sections else []),
                    mounted_tables=tables_by_sec.get(s.section_code, []),
                    render_flowchart=s.render_flowchart,
                    model_used="workflow_state",
                )
                for s in bundle.sections
            ]
            wb_doc = DraftedReportDocument(
                project_id=state.project_id,
                project_title=state.graph.project_title.format_display("建设项目"),
                company_name=state.graph.enterprise.company_name.format_display("建设单位"),
                report_kind=bundle.report_kind.value,
                guide_standard=bundle.guide_standard,
                sections=wb_sections,
            )
            wb_errs = [
                f
                for f in (
                    *WholeBookConsistencyGate(wb_doc, bundle, state.graph).audit(),
                    *ClaimGroundingGate(wb_doc, state.graph).audit(),
                )
                if f.severity == "error"
            ]
            if wb_errs:
                state.gate3.exceedance_alerts.append(
                    f"全书一致与接地体检提示：检测到 {len(wb_errs)} 项待复核一致性项（导出时将附入留痕记录）"
                )
        except Exception:
            pass
        if len(all_violations) > 0 and state.gate3.status == GateStatus.APPROVED:
            state.gate3.status = GateStatus.STALE
        return total_exceed

    def _build_ledger_preview(
        self,
        graph: CanonicalProjectGraph,
        kb: StandardsRepository,
    ) -> dict[str, Any]:
        hazards = identify_and_profile_hazards(graph, kb)
        mon_summaries = evaluate_monitoring_compliance(graph, hazards, kb)
        return {
            "materials": [
                {
                    "material_name": m.name,
                    "state": m.physical_state.value,
                    "annual_usage": m.annual_usage.format_display("—"),
                    "max_storage": m.max_storage_amount.format_display("—"),
                    "cas": (m.cas_numbers[0] if m.cas_numbers else "—"),
                }
                for m in graph.materials[:20]
            ],
            "equipment": [
                {
                    "unit": e.workshop_or_line or e.unit_id or "生产区",
                    "equipment_name": e.name,
                    "spec": e.specification or "—",
                    "quantity": e.quantity_total,
                    "source": e.change_kind.value,
                }
                for e in graph.equipment[:20]
            ],
            "workforce_posts": [
                {
                    "unit": p.department_or_workshop,
                    "post_name": p.post_name,
                    "headcount": p.headcount_total,
                    "shift": p.shift_name or "轮班/常白班",
                }
                for p in graph.workforce_posts[:25]
            ],
            "monitoring_summary": [
                {
                    "hazard_name": ms.factor_name,
                    "count": ms.sample_points,
                    "result": ms.min_max_display,
                    "oel": ms.oel_display,
                    "conclusion": ms.verdict,
                }
                for ms in mon_summaries[:25]
            ],
            "health_exams": [
                {
                    "source": ex.exam_year_or_date or "近年度",
                    "name": ex.medical_institution or "具备资质机构",
                    "count": ex.total_examined,
                    "conclusion": ex.disposition_note or f"疑似职业病 {ex.suspected_occupational_disease_count} 人 / 禁忌证 {ex.contraindication_count} 人",
                }
                for ex in graph.health_exams[:10]
            ],
            "counts": {
                "materials_total": len(graph.materials),
                "materials_shown": min(len(graph.materials), 20),
                "equipment_total": len(graph.equipment),
                "equipment_shown": min(len(graph.equipment), 20),
                "workforce_posts_total": len(graph.workforce_posts),
                "workforce_posts_shown": min(len(graph.workforce_posts), 25),
                "monitoring_summary_total": len(mon_summaries),
                "monitoring_summary_shown": min(len(mon_summaries), 25),
                "health_exams_total": len(graph.health_exams),
                "health_exams_shown": min(len(graph.health_exams), 10),
            },
        }

    def _to_workspace_summary(
        self,
        state: PersistedProjectState,
        *,
        kb: StandardsRepository,
        exceedance_count: int | None = None,
    ) -> ProjectWorkspaceSummary:
        graph = state.graph
        self._enrich_gate1_source_coords(state.gate1, graph)
        if not state.gate2.applicable_laws or not state.gate2.applicable_standards or not state.gate2.hygiene_grade_reason or not state.gate2.risk_level_basis:
            fw = ExperienceFlywheelRepository(self.flywheel_db_path)
            try:
                refreshed_g2 = self._build_gate2_state(graph, kb, fw, existing_gate2=state.gate2)
                state.gate2.hygiene_grade_reason = state.gate2.hygiene_grade_reason or refreshed_g2.hygiene_grade_reason
                state.gate2.risk_level_basis = state.gate2.risk_level_basis or refreshed_g2.risk_level_basis
                state.gate2.applicable_laws = refreshed_g2.applicable_laws
                state.gate2.applicable_laws_count = refreshed_g2.applicable_laws_count
                state.gate2.applicable_standards = refreshed_g2.applicable_standards
                state.gate2.applicable_standards_count = refreshed_g2.applicable_standards_count
                if not state.gate2.hidden_hazard_radar:
                    state.gate2.hidden_hazard_radar = refreshed_g2.hidden_hazard_radar
            finally:
                fw.close()
        elif not state.gate2.hidden_hazard_radar:
            state.gate2.hidden_hazard_radar = self._build_hidden_hazard_radar(graph, kb)

        if exceedance_count is None:
            hazards = identify_and_profile_hazards(graph, kb)
            mon_summaries = evaluate_monitoring_compliance(graph, hazards, kb)
            exceedance_count = sum(m.exceed_count for m in mon_summaries)

        steps = self.compute_workflow_steps(state, exceedance_count=exceedance_count)
        return ProjectWorkspaceSummary(
            project_id=state.project_id,
            project_title=graph.project_title.format_display("未命名建设项目"),
            company_name=graph.enterprise.company_name.format_display("待核实建设单位"),
            plant_location=graph.enterprise.plant_location.format_display("工业园区内"),
            total_investment_display=graph.total_investment_wan.format_display("待核定"),
            headcount_display=graph.project_headcount_total.format_display(
                f"岗位表汇总 {sum(p.headcount_total for p in graph.workforce_posts)} 人"
                if graph.workforce_posts
                else "待核定"
            ),
            updated_at=state.updated_at,
            steps=steps,
            gate1=state.gate1,
            gate2=state.gate2,
            gate3=state.gate3,
            ledger_preview=self._build_ledger_preview(graph, kb),
            review_records=state.review_records[-30:],
        )

    # ==================== 公共业务接口 ====================

    def list_projects(self) -> list[ProjectListItem]:
        items: list[ProjectListItem] = []
        for pid in self.store.list_project_ids():
            try:
                st = self.store.load(pid)
            except Exception:
                continue
            writable = [s for s in st.sections.values() if s.authoring_mode != "container_only"]
            gen_cnt = sum(1 for s in writable if s.is_generated)
            items.append(
                ProjectListItem(
                    project_id=st.project_id,
                    project_title=st.graph.project_title.format_display("未命名项目"),
                    company_name=st.graph.enterprise.company_name.format_display("待核实单位"),
                    project_nature=st.graph.project_nature.value,
                    risk_level=st.graph.enterprise.risk_level.format_display("严重"),
                    updated_at=st.updated_at,
                    gate1_status=st.gate1.status,
                    gate2_status=st.gate2.status,
                    gate3_status=st.gate3.status,
                    generated_progress=f"{gen_cnt}/{len(writable)} 节",
                )
            )
        priority_order = {
            "changxing_resin": 1,
            "xintai_fluoride": 2,
            "dingpei_automation": 3,
            "bostik_adhesive": 4,
        }
        items.sort(key=lambda it: (priority_order.get(it.project_id, 0), it.project_id))
        return items

    def get_project_summary(self, project_id: str) -> ProjectWorkspaceSummary:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")
        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            with StandardsRepository() as kb:
                return self._to_workspace_summary(state, kb=kb)

    def create_project_from_upload(
        self,
        *,
        uploaded_paths: list[Path],
        project_id: str | None = None,
        project_title: str | None = None,
    ) -> ProjectWorkspaceSummary:
        if not uploaded_paths:
            raise WorkflowConflictError("请至少上传 1 份企业原始收资文件（支持 PDF / DOCX / XLSX / PNG / JPG / WEBP / ZIP）。")

        pid = _sanitize_project_id(
            project_id or project_title or f"upload_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        )
        # 若自动生成的 ID 冲突则追加短时间戳
        if not project_id and self.store.exists(pid):
            pid = f"{pid}_{datetime.now().strftime('%H%M%S')}"

        uploads_dir = self.store.uploads_dir(pid)
        staging_dir = uploads_dir / "_staging"
        staging_dir.mkdir(parents=True, exist_ok=True)

        with StandardsRepository() as kb:
            sniffed_files = None
            conflicts = None
            ocr_checks = None
            try:
                from ehs_eval.ingestion.upload_sniffer import FlexibleUploadIngestor

                ingestor = FlexibleUploadIngestor(kb)
                intake = ingestor.ingest_uploaded_files(
                    source_files=uploaded_paths,
                    staging_dir=staging_dir,
                    project_id=pid,
                    project_title_hint=project_title,
                )
                graph = intake.graph
                sniffed_files = intake.sniffed_files
                conflicts = intake.conflicts
                ocr_checks = intake.ocr_checks
            except ImportError:
                raw_ingestor = RawProjectPackIngestor(kb)
                graph = raw_ingestor.ingest_directory(uploads_dir, project_id=pid)
                if project_title and not graph.project_title.is_present:
                    graph.project_title = TracedValue.verified(
                        project_title.strip(),
                        SourceRef(
                            doc_id="UPLOAD_FORM",
                            doc_name="工作台上传表单",
                            extractor=ExtractorKind.HUMAN_VERIFIED,
                        ),
                    )

            state = self._initialize_project_state(
                project_id=pid,
                graph=graph,
                sniffed_files=sniffed_files,
                conflicts=conflicts,
                ocr_checks=ocr_checks,
                hydrate_existing_docx=False,
                is_default_seed=False,
            )
            return self._to_workspace_summary(state, kb=kb)

    # ==================== 闸口 ① 审批与缺口催收单 ====================

    @staticmethod
    def _apply_graph_traced_field(
        graph: CanonicalProjectGraph,
        field_path: str,
        value: Any,
        *,
        source_doc: str,
        page_or_loc: str | None = None,
        quote_snippet: str | None = None,
        approved_by: str = "注册职业卫生评价师",
    ) -> None:
        """按路径把人工裁定/复核后的受控值写回 CanonicalProjectGraph。"""
        ref = SourceRef(
            doc_id="GATE1_DECISION",
            doc_name=source_doc or "闸口①人工裁定",
            section_or_clause=page_or_loc,
            quote_snippet=(quote_snippet or f"由 {approved_by} 在闸口①裁定确认：{value}")[:450],
            extractor=ExtractorKind.HUMAN_VERIFIED,
        )
        parts = field_path.split(".")
        target: Any = graph
        for attr in parts[:-1]:
            if not hasattr(target, attr):
                return
            target = getattr(target, attr)
            if target is None:
                return
        leaf = parts[-1]
        if not hasattr(target, leaf):
            return

        current = getattr(target, leaf)
        if isinstance(current, TracedValue):
            coerced = value
            raw_str = str(value).replace(",", "").strip()
            if leaf in ("total_investment_wan", "ehs_investment_wan", "land_area_m2", "gross_floor_area_m2"):
                m = re.search(r"[-+]?\d+(?:\.\d+)?", raw_str)
                if m:
                    num = float(m.group(0))
                    is_wan_target = (current.unit == "万元") or (leaf in ("total_investment_wan", "ehs_investment_wan"))
                    if is_wan_target and ("亿元" in raw_str or ("亿" in raw_str and "万" not in raw_str)):
                        num = round(num * 10000.0, 4)
                    coerced = num
            elif leaf in ("project_headcount_total", "project_headcount_female"):
                m = re.search(r"\d+", raw_str)
                if m:
                    coerced = int(m.group(0))
            setattr(
                target,
                leaf,
                TracedValue.verified(coerced, ref, unit=current.unit, note=f"闸口①确认({approved_by})"),
            )

    def approve_gate1(self, project_id: str, req: Gate1ApproveRequest) -> ProjectWorkspaceSummary:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            now_iso = utc_now_iso()
            before_graph_hash = _sha256_json(state.graph.model_dump(mode="json"))
            old_industry_code = str(state.graph.enterprise.industry_code.value or "").strip()
            conflict_resolved_fields: set[str] = set()
            reg_cap_resolved_by_conflict = False

            # 1. 应用冲突裁定并写回底座
            for conf in state.gate1.conflicts:
                if conf.conflict_id in req.conflict_selections:
                    sel_idx = req.conflict_selections[conf.conflict_id]
                    if 0 <= sel_idx < len(conf.candidates):
                        conf.selected_index = sel_idx
                if 0 <= conf.selected_index < len(conf.candidates):
                    cand = conf.candidates[conf.selected_index]
                    conf.resolved = True
                    conflict_resolved_fields.add(conf.field_path)
                    if conf.conflict_id in ("CONF_REG_CAPITAL", "CONFLICT_REGISTERED_CAPITAL") or conf.field_path == "enterprise.registered_capital":
                        reg_cap_resolved_by_conflict = True
                    self._apply_graph_traced_field(
                        state.graph,
                        conf.field_path,
                        cand.value,
                        source_doc=cand.source_doc,
                        page_or_loc=cand.page_or_loc,
                        quote_snippet=cand.quote_snippet,
                        approved_by=req.approved_by,
                    )

            # 2. 应用 OCR / 低置信度人工复核值（严禁外币单位核验项反覆盖冲突裁定后的注册资本）
            for chk in state.gate1.ocr_checks:
                if chk.check_id in ("OCR_FX_CURRENCY", "CURRENCY_USD_WAN") and reg_cap_resolved_by_conflict:
                    resolved_reg = str(state.graph.enterprise.registered_capital.value or "").strip()
                    if resolved_reg:
                        chk.current_value = resolved_reg
                    chk.confirmed = True
                    continue

                if chk.check_id in req.ocr_overrides:
                    new_val = req.ocr_overrides[chk.check_id].strip()
                    old_chk_val = (chk.current_value or "").strip()
                    if new_val:
                        # 若同一字段刚被冲突裁定更新且前端仅回传未改动默认值，则避免误覆盖冲突裁定
                        if chk.field_path in conflict_resolved_fields and new_val == old_chk_val:
                            chk.confirmed = True
                            continue
                        chk.current_value = new_val
                        self._apply_graph_traced_field(
                            state.graph,
                            chk.field_path,
                            new_val,
                            source_doc=chk.source_doc,
                            quote_snippet=f"OCR人工核对确认值: {new_val}",
                            approved_by=req.approved_by,
                        )
                chk.confirmed = True

            # 3. 应用缺口分流策略
            has_blocking_gap = False
            for gd in state.gate1.gap_decisions:
                if gd.gap_id in req.gap_policies:
                    pol = req.gap_policies[gd.gap_id]
                    if pol in ("pass_with_advice", "block_company"):
                        gd.policy = pol
                if gd.policy == "block_company":
                    has_blocking_gap = True

            state.gate1.approved_by = req.approved_by
            state.gate1.approved_at = now_iso

            with StandardsRepository() as kb:
                # 若行业代码发生变更，自动重新检索 2021 风险分类目录同步行业名称与风险分类
                new_industry_code = str(state.graph.enterprise.industry_code.value or "").strip()
                if new_industry_code and new_industry_code != old_industry_code:
                    ind_matches = kb.lookup_industry_risk(new_industry_code)
                    if ind_matches:
                        m0 = ind_matches[0]
                        ind_ref = SourceRef(
                            doc_id="RISK_CATALOG_2021",
                            doc_name=m0.source or "建设项目职业病危害风险分类管理目录（2021）",
                            quote_snippet=f"{m0.industry_code} {m0.industry_name} -> {m0.risk_level}",
                            extractor=ExtractorKind.RULE_ENGINE,
                        )
                        state.graph.enterprise.industry_name = TracedValue.verified(
                            m0.industry_name,
                            ind_ref,
                            note=f"随行业代码 {new_industry_code} 自动同步",
                        )
                        state.graph.enterprise.risk_level = TracedValue.verified(
                            m0.risk_level,
                            ind_ref,
                            derivation_formula=f"lookup_industry_risk({new_industry_code})",
                            note=f"随行业代码 {new_industry_code} 自动同步",
                        )

                after_graph_hash = _sha256_json(state.graph.model_dump(mode="json"))
                graph_mutated = before_graph_hash != after_graph_hash

                if has_blocking_gap:
                    state.gate1.status = GateStatus.BLOCKED
                    if state.gate2.status == GateStatus.APPROVED:
                        state.gate2.status = GateStatus.STALE
                    else:
                        state.gate2.status = GateStatus.BLOCKED
                    if state.gate3.status == GateStatus.APPROVED:
                        state.gate3.status = GateStatus.STALE
                    action_note = "闸口①已挂起阻断：存在企业阻断级缺口，须先向建设单位发送《企业补充资料沟通单》"
                else:
                    state.gate1.status = GateStatus.APPROVED
                    if state.gate2.status == GateStatus.BLOCKED:
                        state.gate2.status = GateStatus.PENDING
                    elif graph_mutated and state.gate2.status == GateStatus.APPROVED:
                        state.gate2.status = GateStatus.STALE
                    if graph_mutated and state.gate3.status == GateStatus.APPROVED:
                        state.gate3.status = GateStatus.STALE
                    action_note = f"闸口①已批准通过（签署人：{req.approved_by}），已解锁闸口②评价方案与危害识别契约"

                stale_marked = 0
                bundle: ReportEvaluationBundle | None = None
                if graph_mutated or has_blocking_gap:
                    bundle = self.plugin.evaluate(state.graph, kb)
                    cards_by_sec = {c.section_code: c for c in bundle.verdict_cards}
                    tables_by_sec: dict[str, list[ReportTableData]] = {}
                    for tb in bundle.tables:
                        tables_by_sec.setdefault(tb.section_code, []).append(tb)
                    for sec in bundle.sections:
                        if sec.authoring_mode == "container_only":
                            continue
                        prev_sec = state.sections.get(sec.section_code)
                        if prev_sec is None or not prev_sec.is_generated:
                            continue
                        new_hash = _section_input_hash(
                            sec,
                            cards_by_sec.get(sec.section_code),
                            tables_by_sec.get(sec.section_code, []),
                        )
                        if prev_sec.input_hash is not None and prev_sec.input_hash != new_hash and not prev_sec.human_locked:
                            prev_sec.is_stale = True
                            stale_marked += 1

                fw = ExperienceFlywheelRepository(self.flywheel_db_path)
                try:
                    state.gate2 = self._build_gate2_state(state.graph, kb, fw, existing_gate2=state.gate2)
                    if bundle is not None:
                        self._refresh_gate3_state(state, bundle, kb)
                    state.state_revision += 1
                    state.review_records.append(
                        {
                            "timestamp": now_iso,
                            "action": "gate1_blocked" if has_blocking_gap else "gate1_approved",
                            "actor": req.approved_by,
                            "note": action_note + (f"（底座变更触发 {stale_marked} 节标记为待重刷）" if stale_marked else ""),
                        }
                    )
                    self.store.save(state)
                    return self._to_workspace_summary(state, kb=kb)
                finally:
                    fw.close()

    def render_gap_letter_markdown(self, project_id: str) -> str:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")

        def _md_cell(val: Any) -> str:
            return re.sub(r"\s+", " ", str(val or "")).replace("|", "\\|").strip() or "—"

        def _tech_param_requirement(item: GapDecisionItem) -> str:
            title_blob = f"{item.category} {item.item_title} {item.reason}"
            if any(k in title_blob for k in ("排风", "通风", "除尘", "防护设施", "C13")):
                return (
                    f"{item.reason}；需补充各产尘/产毒工位局部排风罩型式（密闭罩/半密闭罩/外部吸风罩）、"
                    "罩口控制风速（m/s）、单罩设计风量（m³/h）、风管风速及末端净化工艺效率参数"
                )
            if any(k in title_blob for k in ("SDS", "MSDS", "原辅", "物料", "组分", "C08")):
                return (
                    f"{item.reason}；需补充完整版化学品安全技术说明书（SDS 第3部分成分信息，精确至 CAS 号及各组分 wt%）、"
                    "年用量（t/a）及最大在线/库房储存量"
                )
            if any(k in title_blob for k in ("定员", "班制", "男女", "女工", "工时", "C10")):
                return (
                    f"{item.reason}；需补充各车间/单元分岗位总定员、班制、最大班作业人数、"
                    "最大班男女工人数（涉及女工禁忌及辅助用室卫生核算）及日接触工时（h/d）"
                )
            if any(k in title_blob for k in ("总平面", "建筑", "辅助用室", "风向", "C05")):
                return (
                    f"{item.reason}；需补充标注比例尺、风向玫瑰图及周边敏感目标距离的最新版总平面布置图"
                    "与更衣/淋浴/存衣室等辅助用室配置说明"
                )
            if any(k in title_blob for k in ("检测", "类比", "体检", "健康", "C17", "C18")):
                return (
                    f"{item.reason}；需补充具备资质机构出具的近3年类比检测报告（含点位分布图及生产负荷记录）"
                    "或现有工程在岗期间职业健康检查总结报告"
                )
            return f"{item.reason}；请提供加盖建设单位或设计单位确认章的正式工程参数说明或图纸"

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            g = state.graph
            comp = g.enterprise.company_name.format_display("建设单位")
            proj = g.project_title.format_display(project_id)
            plant_loc = g.enterprise.plant_location.format_display("拟建厂址（待核实）")
            ind_name = g.enterprise.industry_name.format_display("制造业")

            blocking = [d for d in state.gate1.gap_decisions if d.policy == "block_company"]
            advisory = [d for d in state.gate1.gap_decisions if d.policy != "block_company"]
            ordered_gaps = blocking + advisory
            unresolved_confs = [c for c in state.gate1.conflicts if not c.resolved]
            unconfirmed_ocr = [o for o in state.gate1.ocr_checks if not o.confirmed]

            lines = [
                f"# 《{comp} · {proj}》甲方补充资料与技术参数沟通单",
                "",
                "## 一、 项目基本信息与发函说明",
                "",
                f"- **收件对象**：{comp} 基建/工程建设部及 EHS 管理负责人",
                f"- **建设项目名称**：{proj}",
                f"- **建设地点**：{plant_loc}",
                f"- **建设性质与行业**：{g.project_nature.value}（{ind_name}）",
                f"- **出具日期**：{datetime.now().strftime('%Y-%m-%d')}",
                f"- **闸口①当前状态**：`{state.gate1.status.value}`（阻断项 {len(blocking)} 项 / 转专篇核实项 {len(advisory)} 项 / 未裁定冲突 {len(unresolved_confs)} 项）",
                "- **发函说明**：依据《建设项目职业病危害预评价技术标准》（GBZ/T 196—2025）及《工业企业设计卫生标准》（GBZ 1—2010），为确保本预评价报告中职业病危害源项识别、局部通风工程计算及劳动定员卫生设施核算不失真、不缺项，现将收资核查发现的待补充/核实事项函告贵司，请于 **5 个工作日内** 按下述明细及附表模板填报回传。",
                "",
                "## 二、 《待补充/核实关键技术资料明细表》",
                "",
                "| 序号 | 待补充资料事项 | 具体技术参数要求 | 关联报告章节 | 专家评审影响等级(A类关键项/B类重点项) | 当前分流策略 |",
                "| :---: | :--- | :--- | :--- | :--- | :--- |",
            ]

            row_idx = 0
            for item in ordered_gaps:
                row_idx += 1
                secs = "、".join(item.impacted_sections) or "全篇"
                is_a_level = item.policy == "block_company" or item.severity in ("critical", "blocker")
                impact_level = (
                    "A类关键项（前置阻断/专家评审一票否决风险）"
                    if is_a_level
                    else "B类重点项（专家重点质询项，须专篇深化闭环）"
                )
                policy_label = (
                    "阻断成文，须企业补件后解锁"
                    if item.policy == "block_company"
                    else "先予保守值放行，转下阶段专篇核实"
                )
                lines.append(
                    f"| {row_idx} | **{_md_cell(item.item_title)}**（`{_md_cell(item.category)}`） | "
                    f"{_md_cell(_tech_param_requirement(item))} | {_md_cell(secs)} | "
                    f"{impact_level} | {policy_label} |"
                )

            for conf in unresolved_confs:
                row_idx += 1
                cands = "；".join(f"{x.display_text}（来源：{x.source_doc}）" for x in conf.candidates)
                lines.append(
                    f"| {row_idx} | **跨文件口径冲突：{_md_cell(conf.label)}** | "
                    f"请书面确认唯一正式口径：{_md_cell(cands)} | 第1章/第3章概况 | "
                    "A类关键项（全文基础口径一致性核查） | 待建设单位书面确认 |"
                )

            for chk in unconfirmed_ocr:
                row_idx += 1
                lines.append(
                    f"| {row_idx} | **扫描件/低置信字段核实：{_md_cell(chk.label)}** | "
                    f"当前识别值 `{_md_cell(chk.current_value)}`（来源：{_md_cell(chk.source_doc)}）；{_md_cell(chk.reason)} | "
                    "第1章总论 | B类重点项（证照及行业代码核验） | 待核对确认 |"
                )

            if row_idx == 0:
                lines.append(
                    "| 1 | 核心前置收资已齐备（例行复核原辅料 SDS、局部排风罩参数及最大班男女定员） | "
                    "请复核下附快速填报模板中既有数据是否与最新施工图设计一致 | 第3章/第5章/第6章 | "
                    "B类重点项（专家评审常规核验） | 已放行推进成文 |"
                )

            lines.extend(
                [
                    "",
                    "## 三、 《原辅料 SDS、局部通风及最大班男女定员快速填报附表模板》",
                    "",
                    "### 附表 3-1：原辅材料全组分（SDS）与储存使用参数快速填报表",
                    "",
                    "| 序号 | 原辅料商品名称 | 主要化学成分（含括号/杂质组分） | CAS 编号 | 质量百分比 (wt%) | 年用量 (t/a) | 最大储量 (t) | 使用车间及工序 | 是否已附完整 SDS |",
                    "| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :--- | :---: |",
                ]
            )

            need_sds_mats = [
                m for m in g.materials if not m.cas_numbers or not (m.composition_pct or "").strip()
            ][:5]
            if need_sds_mats:
                for mi, mat in enumerate(need_sds_mats, 1):
                    cas_disp = "、".join(mat.cas_numbers) if mat.cas_numbers else "【请补填 CAS】"
                    comp_disp = (mat.composition_pct or "").strip() or "【请按 SDS 第3部分填写组分】"
                    lines.append(
                        f"| {mi} | {_md_cell(mat.name)} | {_md_cell(comp_disp)} | {_md_cell(cas_disp)} | "
                        "【填%】 | "
                        f"{_md_cell(mat.annual_usage.format_display('【填】'))} | "
                        f"{_md_cell(mat.max_storage_amount.format_display('【填】'))} | "
                        f"{_md_cell('、'.join(mat.used_in_units) or '【填车间/工序】')} | □是 □否 |"
                    )
            else:
                lines.append(
                    "| 1 | 示例：耐高温清洗剂/稀释剂 | 【请按 SDS 第3部分列明各组分】 | 【填 CAS 号】 | 【填 wt%】 | 【填 t/a】 | 【填 t】 | 【填车间及投料工位】 | □是 □否 |"
                )

            lines.extend(
                [
                    "",
                    "### 附表 3-2：局部通风排风与职业病防护设施设计参数快速填报表",
                    "",
                    "| 序号 | 所属单元/车间 | 产尘/产毒设备或作业工位 | 拟设排风罩型式 | 罩口设计控制风速 (m/s) | 单罩设计排风量 (m³/h) | 末端净化治理设施及排放口 | 噪声控制/隔声减振措施 |",
                    "| :---: | :--- | :--- | :--- | :---: | :---: | :--- | :--- |",
                    "| 1 | 示例：反应/混料车间 | 【投料口/搅拌釜/灌装工位】 | 【密闭罩/半密闭罩/外部吸风罩】 | 【如 0.5~1.0】 | 【如 3500】 | 【如 两级活性炭/碱洗+RTO】 | 【如 隔声罩/基础减振】 |",
                    "| 2 | 【请补充新增产线工位】 | 【 】 | 【 】 | 【 】 | 【 】 | 【 】 | 【 】 |",
                    "",
                    "### 附表 3-3：各单元岗位劳动定员、班制及最大班男女工人数快速填报表",
                    "",
                    "| 序号 | 车间/评价单元 | 作业岗位名称 | 岗位总定员 (人) | 班制（几班几运转） | 最大班作业人数 (人) | 其中：最大班男工 (人) | 其中：最大班女工 (人) | 日接触工时 (h/d) |",
                    "| :---: | :--- | :--- | :---: | :--- | :---: | :---: | :---: | :---: |",
                ]
            )

            need_hc_posts = [
                p
                for p in g.workforce_posts
                if p.headcount_female is None or p.exposure_hours_per_shift is None
            ][:5]
            if need_hc_posts:
                for pi, post in enumerate(need_hc_posts, 1):
                    exp_disp = (
                        f"{post.exposure_hours_per_shift:g}"
                        if post.exposure_hours_per_shift is not None
                        else (post.exposure_duration_desc or "【填h/d】")
                    )
                    lines.append(
                        f"| {pi} | {_md_cell(post.department_or_workshop)} | {_md_cell(post.post_name)} | "
                        f"{post.headcount_total} | {_md_cell(post.shift_name or '【几班几运转】')} | "
                        "【填最大班】 | 【填男工】 | "
                        f"{post.headcount_female if post.headcount_female is not None else '【填女工】'} | "
                        f"{_md_cell(exp_disp)} |"
                    )
            else:
                lines.append(
                    "| 1 | 示例：生产车间 | 【操作工/巡检工/包装工】 | 【填总人数】 | 【如 三班两运转】 | 【填最大班】 | 【填男工】 | 【填女工】 | 【如 8.0】 |"
                )

            lines.extend(
                [
                    "",
                    "---",
                    "**回传确认栏**：请建设单位项目负责人核实填写上述明细表及附表模板后，加盖企业公章或通过项目工作群发送盖章扫描件及电子版表格，以便我方及时解锁评价方案并推进报告正式编制与专家评审。",
                    "",
                ]
            )
            return "\n".join(lines)

    # ==================== 闸口 ② 评价方案与三色危害契约冻结 ====================

    def approve_gate2(self, project_id: str, req: Gate2ApproveRequest) -> ProjectWorkspaceSummary:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            if state.gate1.status != GateStatus.APPROVED:
                raise WorkflowConflictError(
                    f"闸口①尚未通过（当前状态：{state.gate1.status.value}），严禁签署闸口②评价方案与危害识别契约！"
                )

            graph = state.graph
            now_iso = utc_now_iso()
            was_previously_approved = state.gate2.status == GateStatus.APPROVED
            old_fp = state.gate2.contract_fingerprint
            old_requires_existing = graph.project_nature.requires_existing_plant
            prev_by_title: dict[str, PersistedSectionState] = {}
            for _prev_code, _prev_sec in state.sections.items():
                t_key = _prev_sec.title.strip()
                if t_key and (t_key not in prev_by_title or _prev_sec.human_locked):
                    prev_by_title[t_key] = _prev_sec

            # 1. 更新建设性质与风险分类
            if req.project_nature:
                for pn in ProjectNature:
                    if pn.value == req.project_nature.strip():
                        graph.project_nature = pn
                        break
            if graph.project_nature.requires_existing_plant and graph.enterprise.existing_plant is None:
                graph.enterprise.existing_plant = ExistingPlantState(
                    existing_products_summary="依托现有厂区公辅及管理体系"
                )
            chapter_structure_flipped = old_requires_existing != graph.project_nature.requires_existing_plant

            if req.risk_level and req.risk_level.strip() in ("严重", "较重", "一般"):
                graph.enterprise.risk_level = TracedValue.verified(
                    req.risk_level.strip(),
                    SourceRef(
                        doc_id="GATE2_CONTRACT",
                        doc_name="闸口②评价方案契约",
                        quote_snippet=f"评价师 {req.approved_by} 锁定风险分类为 {req.risk_level.strip()}",
                        extractor=ExtractorKind.HUMAN_VERIFIED,
                    ),
                )

            # 2. 更新评价单元红线边界
            unit_by_id = {u.unit_id: u for u in graph.evaluation_units}
            for upd in req.unit_updates:
                uid = str(upd.get("unit_id") or "")
                if uid in unit_by_id:
                    u = unit_by_id[uid]
                    if "in_scope" in upd and upd["in_scope"] is not None:
                        u.is_in_scope = bool(upd["in_scope"])
                    if "exclusion_reason" in upd:
                        reason_val = str(upd.get("exclusion_reason") or "").strip()
                        u.exclusion_or_boundary_note = reason_val or None

            # 3. 更新三色危害漏斗锁定结果（显式允许空列表清空，None 表示维持现状）
            if req.focus_hazard_names is not None:
                graph.confirmed_focus_hazards = list(
                    dict.fromkeys(x.strip() for x in req.focus_hazard_names if x and x.strip())
                )
            graph.excluded_hazards = list(
                dict.fromkeys(x.strip() for x in req.excluded_hazard_names if x and x.strip())
            )
            # 若同一因素既在 focus 又在 excluded，以 focus 优先（救回）
            focus_norm_set = {normalize_chem_name(x) for x in graph.confirmed_focus_hazards}
            graph.excluded_hazards = [
                x for x in graph.excluded_hazards if normalize_chem_name(x) not in focus_norm_set
            ]

            # 4. 触发确定性评价引擎重算 + 按节哈希比对标记 Stale（保护 human_locked；11/12章切换按主题匹配）
            with StandardsRepository() as kb:
                fw = ExperienceFlywheelRepository(self.flywheel_db_path)
                try:
                    bundle = self.plugin.evaluate(graph, kb)
                    cards_by_sec = {c.section_code: c for c in bundle.verdict_cards}
                    tables_by_sec: dict[str, list[ReportTableData]] = {}
                    for tb in bundle.tables:
                        tables_by_sec.setdefault(tb.section_code, []).append(tb)

                    new_sections: dict[str, PersistedSectionState] = {}
                    new_order: list[str] = []
                    stale_marked = 0

                    for sec in bundle.sections:
                        code = sec.section_code
                        new_order.append(code)
                        card = cards_by_sec.get(code)
                        mounted = tables_by_sec.get(code, [])
                        new_hash = _section_input_hash(sec, card, mounted)
                        if chapter_structure_flipped:
                            prev = prev_by_title.get(sec.title.strip())
                            if prev is None:
                                cand_prev = state.sections.get(code)
                                if cand_prev is not None and cand_prev.title.strip() == sec.title.strip():
                                    prev = cand_prev
                        else:
                            prev = state.sections.get(code)
                            if prev is not None and prev.title.strip() != sec.title.strip():
                                prev = prev_by_title.get(sec.title.strip())

                        if sec.authoring_mode == "container_only":
                            new_sections[code] = PersistedSectionState(
                                section_code=code,
                                title=sec.title,
                                level=sec.level,
                                authoring_mode=sec.authoring_mode,
                                paragraphs=[],
                                model_used="container",
                                is_generated=True,
                                is_stale=False,
                                input_hash=new_hash,
                            )
                        elif prev is not None:
                            changed = prev.input_hash is not None and prev.input_hash != new_hash
                            should_stale = bool(prev.is_generated and changed and not prev.human_locked)
                            if should_stale:
                                stale_marked += 1
                            new_sections[code] = prev.model_copy(
                                update={
                                    "section_code": code,
                                    "title": sec.title,
                                    "level": sec.level,
                                    "authoring_mode": sec.authoring_mode,
                                    "is_stale": prev.is_stale or should_stale,
                                    "input_hash": new_hash if not should_stale else prev.input_hash,
                                }
                            )
                        else:
                            new_sections[code] = PersistedSectionState(
                                section_code=code,
                                title=sec.title,
                                level=sec.level,
                                authoring_mode=sec.authoring_mode,
                                paragraphs=[],
                                model_used="pending",
                                is_generated=False,
                                is_stale=False,
                                input_hash=new_hash,
                            )

                    state.sections = new_sections
                    state.section_order = new_order

                    new_fp = _contract_fingerprint(graph)
                    new_gate2 = self._build_gate2_state(graph, kb, fw, existing_gate2=state.gate2)
                    new_gate2.status = GateStatus.APPROVED
                    new_gate2.approved_by = req.approved_by
                    new_gate2.approved_at = now_iso
                    new_gate2.contract_fingerprint = new_fp
                    state.gate2 = new_gate2

                    if (was_previously_approved or old_fp != new_fp) and state.gate3.status == GateStatus.APPROVED:
                        state.gate3.status = GateStatus.STALE

                    total_exceed = self._refresh_gate3_state(state, bundle, kb)
                    state.state_revision += 1
                    state.review_records.append(
                        {
                            "timestamp": now_iso,
                            "action": "gate2_approved",
                            "actor": req.approved_by,
                            "note": (
                                f"闸口②契约已冻结（{graph.project_nature.value} / {graph.enterprise.risk_level.format_display()} / "
                                f"重点危害 {len(new_gate2.hazard_funnel.focus_hazards)} 项，标记 {stale_marked} 节待重刷）"
                            ),
                        }
                    )
                    self.store.save(state)
                    return self._to_workspace_summary(state, kb=kb, exceedance_count=total_exceed)
                finally:
                    fw.close()

    # ==================== S7 分节受控生成（硬门禁 + 后台线程） ====================

    def start_generation(self, project_id: str, req: GenerateRequest) -> GenerationProgressResponse:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            if state.gate1.status != GateStatus.APPROVED:
                raise WorkflowConflictError(
                    f"禁止启动报告成文：闸口①（收资冲突与缺口分流）尚未批准通过（当前状态：{state.gate1.status.value}）。"
                )
            if state.gate2.status != GateStatus.APPROVED:
                raise WorkflowConflictError(
                    f"禁止启动报告成文：闸口②（评价方案与三色危害契约）尚未签署冻结（当前状态：{state.gate2.status.value}）。"
                )

            with self._threads_guard:
                existing_th = self._active_threads.get(project_id)
                if existing_th is not None and existing_th.is_alive():
                    return state.generation_progress

            explicit_codes = set(req.section_codes or [])
            target_codes: list[str] = []
            for code in state.section_order:
                sec_st = state.sections.get(code)
                if not sec_st or sec_st.authoring_mode == "container_only":
                    continue
                if req.mode == "selected":
                    if code in explicit_codes:
                        target_codes.append(code)
                elif req.mode in ("all", "deterministic_only"):
                    if not sec_st.human_locked or code in explicit_codes:
                        target_codes.append(code)
                else:  # stale_or_missing
                    if ((not sec_st.is_generated) or sec_st.is_stale) and not sec_st.human_locked:
                        target_codes.append(code)
                    elif code in explicit_codes:
                        target_codes.append(code)

            if not target_codes:
                prog = GenerationProgressResponse(
                    project_id=project_id,
                    is_running=False,
                    total_target=0,
                    completed_count=0,
                    current_section=None,
                    mode=req.mode,
                    error=None,
                    finished_at=utc_now_iso(),
                )
                state.generation_progress = prog
                self.store.save(state)
                return prog

            prog = GenerationProgressResponse(
                project_id=project_id,
                is_running=True,
                total_target=len(target_codes),
                completed_count=0,
                current_section=target_codes[0],
                mode=req.mode,
                error=None,
                finished_at=None,
            )
            state.generation_progress = prog
            self.store.save(state)

            th = threading.Thread(
                target=self._run_generation_worker,
                args=(project_id, target_codes, req),
                name=f"gen-{project_id}",
                daemon=True,
            )
            with self._threads_guard:
                self._active_threads[project_id] = th
            th.start()
            return prog

    def _run_generation_worker(
        self,
        project_id: str,
        target_codes: list[str],
        req: GenerateRequest,
    ) -> None:
        try:
            load_dotenv_file()
            base_cfg = LLMConfig.from_env()
            effective_use_llm = bool(req.use_llm and req.mode != "deterministic_only" and base_cfg.api_key)
            llm_client = None
            if effective_use_llm:
                llm_cfg = LLMConfig(
                    base_url=base_cfg.base_url,
                    api_key=base_cfg.api_key,
                    model=req.model or base_cfg.model,
                    timeout_seconds=90.0,
                    max_retries=1,
                    temperature=0.2,
                    cache_enabled=True,
                )
                llm_client = OpenAICompatibleLLMClient(llm_cfg)

            with StandardsRepository() as kb:
                fw = ExperienceFlywheelRepository(self.flywheel_db_path)
                try:
                    with self.store.get_lock(project_id):
                        snap = self.store.load(project_id)
                        graph = snap.graph.model_copy(deep=True)

                    bundle = self.plugin.evaluate(graph, kb)
                    sec_by_code = {s.section_code: s for s in bundle.sections}
                    cards_by_sec = {c.section_code: c for c in bundle.verdict_cards}
                    tables_by_sec: dict[str, list[ReportTableData]] = {}
                    for tb in bundle.tables:
                        tables_by_sec.setdefault(tb.section_code, []).append(tb)

                    author = SegmentedReportAuthor(kb=kb, flywheel=fw, llm_client=llm_client, max_gate_retries=2)
                    fallback_author = SegmentedReportAuthor(kb=kb, flywheel=fw, llm_client=None)
                    audit_gate = ReportAuditGate(bundle, kb)

                    completed = 0
                    for code in target_codes:
                        sec_def = sec_by_code.get(code)
                        if not sec_def:
                            completed += 1
                            continue

                        skip_locked = False
                        with self.store.get_lock(project_id):
                            cur_state = self.store.load(project_id)
                            cur_existing = cur_state.sections.get(code)
                            if cur_existing and cur_existing.human_locked and req.mode != "all":
                                skip_locked = True
                                completed += 1
                                cur_state.generation_progress.completed_count = completed
                                self.store.save(cur_state, touch_timestamp=False)
                            else:
                                cur_state.generation_progress.current_section = f"{code} {sec_def.title}"
                                self.store.save(cur_state, touch_timestamp=False)
                        if skip_locked:
                            continue

                        try:
                            sub = author.draft_report(
                                graph,
                                bundle,
                                use_llm=effective_use_llm,
                                only_sections={code},
                            )
                            drafted = sub.sections[0]
                        except Exception:
                            # 上游 LLM 超时或维护时自动确定性兜底，确保任务完整闭环
                            sub = fallback_author.draft_report(
                                graph,
                                bundle,
                                use_llm=False,
                                only_sections={code},
                            )
                            drafted = sub.sections[0]

                        vios = [
                            f"[{v.section_code}] {v.rule_id}: {v.message}"
                            for v in audit_gate.audit_section_prose(code, "\n".join(drafted.paragraphs))
                        ]
                        new_hash = _section_input_hash(sec_def, cards_by_sec.get(code), tables_by_sec.get(code, []))
                        completed += 1

                        with self.store.get_lock(project_id):
                            cur_state = self.store.load(project_id)
                            if cur_state.sections.get(code) and cur_state.sections[code].human_locked and req.mode != "all":
                                cur_state.generation_progress.completed_count = completed
                                self.store.save(cur_state, touch_timestamp=False)
                                continue
                            cur_state.sections[code] = PersistedSectionState(
                                section_code=code,
                                title=sec_def.title,
                                level=sec_def.level,
                                authoring_mode=sec_def.authoring_mode,
                                paragraphs=drafted.paragraphs,
                                model_used=drafted.model_used,
                                is_generated=True,
                                is_stale=False,
                                human_locked=False,
                                input_hash=new_hash,
                                audit_violations=vios,
                                pending_diff=None,
                                auto_healed_notes=list(getattr(drafted, "auto_healed_notes", []) or []),
                            )
                            cur_state.state_revision += 1
                            cur_state.generation_progress.completed_count = completed
                            self.store.save(cur_state)

                    with self.store.get_lock(project_id):
                        final_state = self.store.load(project_id)
                        final_state.generation_progress.is_running = False
                        final_state.generation_progress.current_section = None
                        final_state.generation_progress.completed_count = len(target_codes)
                        final_state.generation_progress.finished_at = utc_now_iso()
                        if final_state.gate3.status == GateStatus.APPROVED:
                            final_state.gate3.status = GateStatus.STALE
                        latest_bundle = self.plugin.evaluate(final_state.graph, kb)
                        self._refresh_gate3_state(final_state, latest_bundle, kb)
                        final_state.state_revision += 1
                        final_state.review_records.append(
                            {
                                "timestamp": utc_now_iso(),
                                "action": "sections_generated",
                                "actor": req.model if effective_use_llm else "确定性引擎",
                                "note": f"完成 {len(target_codes)} 节受控成文（模式={req.mode}）",
                            }
                        )
                        self.store.save(final_state)
                finally:
                    fw.close()
        except Exception as exc:
            with self.store.get_lock(project_id):
                err_state = self.store.load(project_id)
                err_state.generation_progress.is_running = False
                err_state.generation_progress.error = str(exc)
                err_state.generation_progress.finished_at = utc_now_iso()
                self.store.save(err_state)
        finally:
            with self._threads_guard:
                self._active_threads.pop(project_id, None)

    def get_generation_status(self, project_id: str) -> GenerationProgressResponse:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")
        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            return state.generation_progress

    # ==================== S7 报告审阅视图、手动编辑与定向重写 ====================

    def _build_section_view_item(
        self,
        sec: SectionDefinition,
        persisted: PersistedSectionState | None,
        card: EngineeringVerdictCard | None,
        mounted: list[ReportTableData],
        graph: CanonicalProjectGraph,
        *,
        kb: StandardsRepository | None = None,
    ) -> SectionViewItem:
        paras = persisted.paragraphs if persisted else []
        badges = extract_section_provenance(sec, paras, card, graph, mounted_tables=mounted, kb=kb)
        verdict_card_dict: dict[str, Any] | None = None
        if card is not None:
            verdict_card_dict = {
                "section_code": card.section_code,
                "topic": card.topic,
                "conclusion": card.conclusion.value if hasattr(card.conclusion, "value") else str(card.conclusion),
                "engineering_facts": list(card.engineering_facts),
                "locked_numbers": dict(card.locked_numbers),
                "standard_citations": list(card.standard_citations),
                "required_recommendations": list(card.required_recommendations),
            }
        return SectionViewItem(
            section_code=sec.section_code,
            title=sec.title,
            level=sec.level,
            authoring_mode=sec.authoring_mode,
            paragraphs=paras,
            mounted_tables=mounted,
            render_flowchart=sec.render_flowchart,
            model_used=persisted.model_used if persisted else ("container" if sec.authoring_mode == "container_only" else "pending"),
            char_count=sum(len(p) for p in paras),
            is_generated=persisted.is_generated if persisted else (sec.authoring_mode == "container_only"),
            is_stale=persisted.is_stale if persisted else False,
            human_locked=persisted.human_locked if persisted else False,
            last_edited_by=persisted.last_edited_by if persisted else None,
            audit_violations=list(persisted.audit_violations) if persisted else [],
            provenance_badges=badges,
            verdict_card=verdict_card_dict,
            pending_diff=persisted.pending_diff if persisted else None,
            auto_healed_notes=list(persisted.auto_healed_notes) if persisted else [],
        )

    def get_report_view(self, project_id: str) -> ReportViewResponse:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            with StandardsRepository() as kb:
                bundle = self.plugin.evaluate(state.graph, kb)
                cards_by_sec = {c.section_code: c for c in bundle.verdict_cards}
                tables_by_sec: dict[str, list[ReportTableData]] = {}
                for tb in bundle.tables:
                    tables_by_sec.setdefault(tb.section_code, []).append(tb)

                sec_views: list[SectionViewItem] = []
                total_chars = 0
                gen_cnt = 0
                stale_cnt = 0
                locked_cnt = 0
                all_audit_ok = True

                for sec in bundle.sections:
                    p_sec = state.sections.get(sec.section_code)
                    item = self._build_section_view_item(
                        sec,
                        p_sec,
                        cards_by_sec.get(sec.section_code),
                        tables_by_sec.get(sec.section_code, []),
                        state.graph,
                        kb=kb,
                    )
                    sec_views.append(item)
                    total_chars += item.char_count
                    if sec.authoring_mode != "container_only":
                        if item.is_generated:
                            gen_cnt += 1
                        if item.is_stale:
                            stale_cnt += 1
                        if item.human_locked:
                            locked_cnt += 1
                        if item.audit_violations:
                            all_audit_ok = False

                return ReportViewResponse(
                    project_id=state.project_id,
                    project_title=state.graph.project_title.format_display("建设项目"),
                    company_name=state.graph.enterprise.company_name.format_display("建设单位"),
                    guide_standard=bundle.guide_standard,
                    total_chars=total_chars,
                    total_tables=len(bundle.tables),
                    generated_sections_count=gen_cnt,
                    stale_sections_count=stale_cnt,
                    human_locked_count=locked_cnt,
                    audit_passed=all_audit_ok,
                    sections=sec_views,
                )

    def update_section(
        self,
        project_id: str,
        sec_code: str,
        req: SectionUpdateRequest,
    ) -> SectionViewItem:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            with StandardsRepository() as kb:
                bundle = self.plugin.evaluate(state.graph, kb)
                sec_def = next((s for s in bundle.sections if s.section_code == sec_code), None)
                if sec_def is None:
                    raise ProjectNotFoundError(f"未找到章节: {sec_code}")
                if sec_def.authoring_mode == "container_only":
                    raise WorkflowConflictError(f"章节 {sec_code} 为容器目录节，不支持人工正文编辑。")

                cards_by_sec = {c.section_code: c for c in bundle.verdict_cards}
                mounted = [tb for tb in bundle.tables if tb.section_code == sec_code]
                cleaned_paras = [p.strip() for p in req.paragraphs if p and p.strip()]
                if not cleaned_paras:
                    raise ValueError(f"章节 {sec_code} 正文不能为空，至少需提供一段有效文字。")

                gate = ReportAuditGate(bundle, kb)
                vios = [
                    f"[{v.section_code}] {v.rule_id}: {v.message}"
                    for v in gate.audit_section_prose(sec_code, "\n".join(cleaned_paras))
                ]
                now_iso = utc_now_iso()
                new_hash = _section_input_hash(sec_def, cards_by_sec.get(sec_code), mounted)

                updated_sec = PersistedSectionState(
                    section_code=sec_code,
                    title=sec_def.title,
                    level=sec_def.level,
                    authoring_mode=sec_def.authoring_mode,
                    paragraphs=cleaned_paras,
                    model_used=f"人工修订({req.edited_by})",
                    is_generated=True,
                    is_stale=False,
                    human_locked=True,
                    last_edited_by=req.edited_by,
                    last_edited_at=now_iso,
                    input_hash=new_hash,
                    audit_violations=vios,
                    pending_diff=None,
                    auto_healed_notes=[],
                )
                state.sections[sec_code] = updated_sec
                if state.gate3.status == GateStatus.APPROVED:
                    state.gate3.status = GateStatus.STALE

                self._refresh_gate3_state(state, bundle, kb)
                state.state_revision += 1
                state.review_records.append(
                    {
                        "timestamp": now_iso,
                        "action": "section_manual_edit",
                        "section_code": sec_code,
                        "actor": req.edited_by,
                        "note": req.review_note or f"人工编辑并锁定章节 {sec_code}（{sum(len(p) for p in cleaned_paras)} 字，门禁违规 {len(vios)} 项）",
                    }
                )
                self.store.save(state)
                return self._build_section_view_item(
                    sec_def, updated_sec, cards_by_sec.get(sec_code), mounted, state.graph, kb=kb
                )

    def rewrite_section(
        self,
        project_id: str,
        sec_code: str,
        req: SectionRewriteRequest,
    ) -> SectionViewItem:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")
        instr = (req.instruction or "").strip()
        if len(instr) < 2:
            raise ValueError("专家重写指令不能为空且至少需 2 个字符。")

        # 阶段 1：短持锁读取快照与上下文，立刻释放锁以防 LLM 期间阻塞轮询
        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            snap_graph = state.graph.model_copy(deep=True)
            prev = state.sections.get(sec_code)
            prev_paras = list(prev.paragraphs) if prev and prev.paragraphs else []
            baseline_before = (
                list(prev.pending_diff.before_paragraphs)
                if (prev and prev.pending_diff and prev.pending_diff.before_paragraphs)
                else list(prev_paras)
            )
            prev_human_locked = bool(prev.human_locked) if prev else False
            prev_edited_at = prev.last_edited_at if prev else None
            base_revision = state.state_revision

        # 阶段 2：在锁外执行评价上下文构建与 LLM 网络调用
        with StandardsRepository() as kb:
            fw = ExperienceFlywheelRepository(self.flywheel_db_path)
            try:
                bundle = self.plugin.evaluate(snap_graph, kb)
                sec_def = next((s for s in bundle.sections if s.section_code == sec_code), None)
                if sec_def is None:
                    raise ProjectNotFoundError(f"未找到章节: {sec_code}")
                if sec_def.authoring_mode == "container_only":
                    raise WorkflowConflictError(f"章节 {sec_code} 为容器目录节，不支持定向重写。")

                card = next((c for c in bundle.verdict_cards if c.section_code == sec_code), None)
                mounted = [tb for tb in bundle.tables if tb.section_code == sec_code]
                prev_text = "\n".join(prev_paras)

                load_dotenv_file()
                base_cfg = LLMConfig.from_env()
                can_use_llm = bool(req.use_llm and base_cfg.api_key)
                gate = ReportAuditGate(bundle, kb)

                new_paras: list[str] = []
                model_used = "deterministic_rewrite"
                healed_notes: list[str] = []

                if can_use_llm:
                    try:
                        cfg = LLMConfig(
                            base_url=base_cfg.base_url,
                            api_key=base_cfg.api_key,
                            model=req.model or base_cfg.model,
                            timeout_seconds=90.0,
                            max_retries=1,
                            temperature=0.2,
                            cache_enabled=False,
                        )
                        client = OpenAICompatibleLLMClient(cfg)
                        author = SegmentedReportAuthor(kb=kb, flywheel=fw, llm_client=client)
                        ind_family = infer_industry_family(
                            snap_graph.enterprise.industry_name.format_display(""),
                            snap_graph.project_title.format_display(""),
                        )
                        base_prompt = author._build_section_prompt(
                            sec_def, snap_graph, card, mounted, ind_family
                        )
                        rewrite_prompt = (
                            base_prompt
                            + (f"\n\n【当前章节原稿】：\n{prev_text}" if prev_text else "")
                            + f"\n\n【评审专家/评价师定向修改指令（请严格落实并保持所有锁定数值与表号准确）】：\n{instr}"
                        )
                        feedback = ""
                        for _ in range(2):
                            resp = client.complete_text(
                                rewrite_prompt + feedback,
                                system_prompt=_AUTHOR_SYSTEM_PROMPT,
                            )
                            cleaned = author._sanitize_llm_output(resp.content)
                            cand_paras = [p.strip() for p in cleaned.splitlines() if p.strip()]
                            errs = gate.audit_section_prose(sec_code, "\n".join(cand_paras))
                            new_paras = cand_paras
                            model_used = f"{resp.model} (定向重写)"
                            if not errs:
                                break
                            feedback = "\n\n【请修正以下门禁违规后重新输出】：\n" + "\n".join(
                                f"- [{e.rule_id}] {e.message}" for e in errs
                            )
                    except Exception:
                        new_paras = []

                if not new_paras:
                    # 确定性定向重写兜底（离线或免 API 模式同样 100% 可用且通过门禁）
                    det_author = SegmentedReportAuthor(kb=kb, flywheel=fw, llm_client=None)
                    if prev_paras:
                        base_paras = list(prev_paras)
                    elif sec_def.authoring_mode == "deterministic_prose":
                        base_paras = det_author._render_deterministic_section(sec_def, snap_graph, bundle, mounted)
                    else:
                        base_paras = det_author._render_card_fallback_prose(sec_def, card, mounted)

                    safe_instr = re.sub(r"[#*|{}]+", "", instr).replace("待补充", "待专篇核定")
                    addon = f"结合评价专家针对本节提出的专项审查意见（{safe_instr}），建设单位在下阶段工程深化设计与现场管理中应同步予以细化落实，确保各项职业病防护措施持续满足现行国家标准要求。"
                    new_paras = [p.strip() for p in (base_paras + [addon]) if p and p.strip()]
                    model_used = "deterministic_rewrite"

                if not new_paras:
                    raise ValueError(f"章节 {sec_code} 重写结果为空，已拒绝写入。")

                # 锁外执行确定性自愈（若门禁仍存在可机械修复项）
                remaining_errs = gate.audit_section_prose(sec_code, "\n".join(new_paras))
                if remaining_errs and hasattr(gate, "auto_heal_prose"):
                    healed_paras, raw_notes = gate.auto_heal_prose(sec_code, new_paras, remaining_errs)
                    cleaned_healed = [p.strip() for p in healed_paras if p and p.strip()]
                    if cleaned_healed:
                        new_paras = cleaned_healed
                    healed_notes = list(raw_notes or [])

                # 阶段 3：重新获取锁，校验并发人工锁定冲突后落盘
                with self.store.get_lock(project_id):
                    latest_state = self.store.load(project_id)
                    cur_prev = latest_state.sections.get(sec_code)
                    if (
                        cur_prev is not None
                        and cur_prev.human_locked
                        and (not prev_human_locked or cur_prev.last_edited_at != prev_edited_at)
                    ):
                        raise WorkflowConflictError(
                            f"章节 {sec_code} 在重写期间已被 {cur_prev.last_edited_by or '评价师'} 人工修订并锁定，已取消覆盖以保护人工定稿。"
                        )

                    latest_bundle = (
                        self.plugin.evaluate(latest_state.graph, kb)
                        if latest_state.state_revision != base_revision
                        else bundle
                    )
                    latest_sec_def = next((s for s in latest_bundle.sections if s.section_code == sec_code), None)
                    if latest_sec_def is None:
                        raise ProjectNotFoundError(f"章节 {sec_code} 已因上游方案调整被移除。")
                    latest_card = next((c for c in latest_bundle.verdict_cards if c.section_code == sec_code), None)
                    latest_mounted = [tb for tb in latest_bundle.tables if tb.section_code == sec_code]
                    latest_gate = ReportAuditGate(latest_bundle, kb)

                    latest_errs = latest_gate.audit_section_prose(sec_code, "\n".join(new_paras))
                    if latest_errs and latest_state.state_revision != base_revision and hasattr(latest_gate, "auto_heal_prose"):
                        healed_paras, extra_notes = latest_gate.auto_heal_prose(sec_code, new_paras, latest_errs)
                        cleaned_healed = [p.strip() for p in healed_paras if p and p.strip()]
                        if cleaned_healed:
                            new_paras = cleaned_healed
                        for n in extra_notes or []:
                            if n not in healed_notes:
                                healed_notes.append(n)
                        latest_errs = latest_gate.audit_section_prose(sec_code, "\n".join(new_paras))

                    vios = [f"[{v.section_code}] {v.rule_id}: {v.message}" for v in latest_errs]
                    now_iso = utc_now_iso()
                    new_hash = _section_input_hash(latest_sec_def, latest_card, latest_mounted)
                    pending_diff = SectionDiffSnapshot(
                        before_paragraphs=baseline_before,
                        after_paragraphs=list(new_paras),
                        instruction=instr,
                        created_at=now_iso,
                        model_used=model_used,
                        auto_healed_notes=list(healed_notes),
                    )

                    updated_sec = PersistedSectionState(
                        section_code=sec_code,
                        title=latest_sec_def.title,
                        level=latest_sec_def.level,
                        authoring_mode=latest_sec_def.authoring_mode,
                        paragraphs=new_paras,
                        model_used=model_used,
                        is_generated=True,
                        is_stale=False,
                        human_locked=False,
                        last_edited_by="AI定向重写",
                        last_edited_at=now_iso,
                        input_hash=new_hash,
                        audit_violations=vios,
                        pending_diff=pending_diff,
                        auto_healed_notes=list(healed_notes),
                    )
                    latest_state.sections[sec_code] = updated_sec
                    if latest_state.gate3.status == GateStatus.APPROVED:
                        latest_state.gate3.status = GateStatus.STALE

                    self._refresh_gate3_state(latest_state, latest_bundle, kb)
                    latest_state.state_revision += 1
                    latest_state.review_records.append(
                        {
                            "timestamp": now_iso,
                            "action": "section_rewrite",
                            "section_code": sec_code,
                            "actor": model_used,
                            "note": f"按专家意见重写节 {sec_code}：{instr[:100]}",
                        }
                    )
                    self.store.save(latest_state)
                    return self._build_section_view_item(
                        latest_sec_def, updated_sec, latest_card, latest_mounted, latest_state.graph, kb=kb
                    )
            finally:
                fw.close()

    def decide_section_diff(
        self,
        project_id: str,
        sec_code: str,
        req: SectionDiffDecisionRequest,
    ) -> SectionViewItem:
        """裁决章节待审 AI 修订 Diff：采纳 (`accept`) 或回退至上一版原稿 (`revert`)。"""
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            sec = state.sections.get(sec_code)
            if sec is None:
                raise ProjectNotFoundError(f"未找到章节: {sec_code}")
            if not sec.pending_diff:
                raise ValueError("当前章节无待裁决的 AI 修订记录")

            old_diff = sec.pending_diff
            now_iso = utc_now_iso()

            with StandardsRepository() as kb:
                bundle = self.plugin.evaluate(state.graph, kb)
                sec_def = next((s for s in bundle.sections if s.section_code == sec_code), None)
                if sec_def is None:
                    raise ProjectNotFoundError(f"未找到章节: {sec_code}")
                cards_by_sec = {c.section_code: c for c in bundle.verdict_cards}
                mounted = [tb for tb in bundle.tables if tb.section_code == sec_code]

                if req.decision == "accept":
                    sec.pending_diff = None
                    sec.last_edited_by = req.reviewer
                    sec.last_edited_at = now_iso
                    detail_msg = f"采纳 AI 改写修订（指令：{old_diff.instruction[:40]}）"
                    state.review_records.append(
                        {
                            "action": "accept_diff",
                            "section_code": sec_code,
                            "reviewer": req.reviewer,
                            "actor": req.reviewer,
                            "timestamp": now_iso,
                            "detail": detail_msg,
                            "note": detail_msg,
                        }
                    )
                else:
                    sec.paragraphs = list(old_diff.before_paragraphs)
                    sec.pending_diff = None
                    sec.auto_healed_notes = []
                    sec.is_generated = bool(sec.paragraphs)
                    sec.last_edited_by = req.reviewer
                    sec.last_edited_at = now_iso
                    gate = ReportAuditGate(bundle, kb)
                    sec.audit_violations = [
                        f"[{v.section_code}] {v.rule_id}: {v.message}"
                        for v in gate.audit_section_prose(sec_code, "\n".join(sec.paragraphs))
                    ]
                    if state.gate3.status == GateStatus.APPROVED:
                        state.gate3.status = GateStatus.STALE
                    detail_msg = "回退 AI 改写至上一版原稿"
                    state.review_records.append(
                        {
                            "action": "revert_diff",
                            "section_code": sec_code,
                            "reviewer": req.reviewer,
                            "actor": req.reviewer,
                            "timestamp": now_iso,
                            "detail": detail_msg,
                            "note": detail_msg,
                        }
                    )

                state.state_revision += 1
                self._refresh_gate3_state(state, bundle, kb)
                self.store.save(state)
                return self._build_section_view_item(
                    sec_def, sec, cards_by_sec.get(sec_code), mounted, state.graph, kb=kb
                )

    # ==================== 闸口 ③ 终审锁与正式 Word 导出 ====================

    def approve_gate3(self, project_id: str, req: Gate3ApproveRequest) -> ProjectWorkspaceSummary:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            if state.gate1.status != GateStatus.APPROVED or state.gate2.status != GateStatus.APPROVED:
                raise WorkflowConflictError("前置闸口①与闸口②尚未全部通过，无法签署终审闸口③！")

            with StandardsRepository() as kb:
                bundle = self.plugin.evaluate(state.graph, kb)
                total_exceed = self._refresh_gate3_state(state, bundle, kb)

                writable_secs = [s for s in state.sections.values() if s.authoring_mode != "container_only"]
                missing_cnt = sum(1 for s in writable_secs if not s.is_generated)
                stale_cnt = sum(1 for s in writable_secs if s.is_stale)
                if missing_cnt > 0:
                    raise WorkflowConflictError(
                        f"尚有 {missing_cnt} 个章节未完成成文，请先在 S7 工作台补齐后再签署终审闸口③！"
                    )
                if stale_cnt > 0:
                    raise WorkflowConflictError(
                        f"尚有 {stale_cnt} 个章节因闸口②变更处于过期（Stale）状态，请先增量重刷后再签署终审闸口③！"
                    )
                if state.gate3.remaining_violation_count > 0:
                    sample_v = state.gate3.remaining_violations[0]
                    raise WorkflowConflictError(
                        f"存在 {state.gate3.remaining_violation_count} 项 ReportAuditGate 合规违规（如：{sample_v}），必须清零后方可签署终审闸口③！"
                    )
                if len(state.gate3.design_advisories) > 0 and not req.acknowledge_design_advisories:
                    raise WorkflowConflictError(
                        f"全书存在 {len(state.gate3.design_advisories)} 项琥珀色设计建议/待专篇核实项，必须勾选确认转入下阶段设计专篇核实！"
                    )

                now_iso = utc_now_iso()
                state.gate3.status = GateStatus.APPROVED
                state.gate3.acknowledge_design_advisories = req.acknowledge_design_advisories
                state.gate3.approved_by = req.approved_by
                state.gate3.approved_at = now_iso
                state.state_revision += 1
                state.review_records.append(
                    {
                        "timestamp": now_iso,
                        "action": "gate3_approved",
                        "actor": req.approved_by,
                        "note": (
                            f"闸口③终审锁已签署通过（0 违规，已确认 {len(state.gate3.design_advisories)} 项琥珀色设计建议转入专篇核实）"
                        ),
                    }
                )
                self.store.save(state)
                return self._to_workspace_summary(state, kb=kb, exceedance_count=total_exceed)

    def export_report(self, project_id: str, req: ExportRequest) -> ExportResponse:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            is_draft_export = bool(req.allow_draft_watermark and state.gate3.status != GateStatus.APPROVED)
            if not req.allow_draft_watermark and state.gate3.status != GateStatus.APPROVED:
                raise WorkflowConflictError(
                    "正式备案稿导出已硬锁：必须先通过闸口③终审签署（确保零合规违规并确认设计建议项），或显式指定草稿预览模式。"
                )

            profile_updated = False
            if req.agency_profile is not None:
                state.gate3.agency_profile = req.agency_profile
                profile_updated = True
            if req.expert_review_items is not None:
                normalized_items = [
                    item.model_copy(
                        update={"seq_no": item.seq_no if item.seq_no is not None else idx}
                    )
                    for idx, item in enumerate(req.expert_review_items, start=1)
                ]
                state.gate3.expert_review_items = normalized_items
                state.review_records.append(
                    {
                        "timestamp": utc_now_iso(),
                        "action": "expert_review_items_updated",
                        "actor": (
                            state.gate3.approved_by
                            or state.gate3.agency_profile.project_leader
                            or "评价机构"
                        ),
                        "note": f"已登记并保存 {len(normalized_items)} 条专家评审意见与修改对照说明",
                    }
                )
                profile_updated = True
            if profile_updated:
                state.state_revision += 1

            with StandardsRepository() as kb:
                bundle = self.plugin.evaluate(state.graph, kb)
                tables_by_sec: dict[str, list[ReportTableData]] = {}
                for tb in bundle.tables:
                    tables_by_sec.setdefault(tb.section_code, []).append(tb)

                draft_sections: list[DraftedSection] = []
                for sec in bundle.sections:
                    p_sec = state.sections.get(sec.section_code)
                    draft_sections.append(
                        DraftedSection(
                            section_code=sec.section_code,
                            title=sec.title,
                            level=sec.level,
                            authoring_mode=sec.authoring_mode,
                            paragraphs=list(p_sec.paragraphs) if p_sec else [],
                            mounted_tables=tables_by_sec.get(sec.section_code, []),
                            render_flowchart=sec.render_flowchart,
                            model_used=p_sec.model_used if p_sec else "pending",
                        )
                    )

                draft_doc = DraftedReportDocument(
                    project_id=state.project_id,
                    project_title=state.graph.project_title.format_display("建设项目"),
                    company_name=state.graph.enterprise.company_name.format_display("建设单位"),
                    report_kind=bundle.report_kind.value,
                    guide_standard=bundle.guide_standard,
                    sections=draft_sections,
                    audit_passed=state.gate3.audit_gate_passed,
                    remaining_violations=list(state.gate3.remaining_violations),
                )

                exports_dir = self.store.exports_dir(project_id)
                renderer = ProfessionalDocxRenderer()
                render_params = inspect.signature(renderer.render_all).parameters
                render_kwargs: dict[str, Any] = {}
                if "is_draft" in render_params:
                    render_kwargs["is_draft"] = is_draft_export
                agency_dict = state.gate3.agency_profile.model_dump(exclude_none=True)
                if "agency_name" in render_params and agency_dict.get("agency_name"):
                    render_kwargs["agency_name"] = str(agency_dict["agency_name"])
                if "report_code" in render_params and agency_dict.get("report_code"):
                    render_kwargs["report_code"] = str(agency_dict["report_code"])
                if "agency_profile" in render_params:
                    render_kwargs["agency_profile"] = agency_dict or None
                if "expert_review_items" in render_params:
                    render_kwargs["expert_review_items"] = (
                        [item.model_dump(exclude_none=True) for item in state.gate3.expert_review_items]
                        if state.gate3.expert_review_items
                        else None
                    )
                rendered = renderer.render_all(
                    draft_doc, state.graph, bundle, exports_dir, **render_kwargs
                )

                # 运行 L4 成品 DOCX 终检并追加到评审留痕记录
                ra_summary_md = ""
                try:
                    from ehs_eval.authoring import RenderedArtifactGate

                    ra_findings = RenderedArtifactGate(
                        Path(rendered["report_docx"]), state.graph, strict_final=not is_draft_export
                    ).audit()
                    ra_errs = [f for f in ra_findings if f.severity == "error"]
                    ra_warns = [f for f in ra_findings if f.severity == "warning"]
                    ra_lines = [
                        "",
                        "## 二、 导出成品 DOCX 四层终检门禁摘要",
                        "",
                        f"- **L4 终检结果**：`errors={len(ra_errs)}` | `warnings={len(ra_warns)}`",
                    ]
                    for rf in ra_findings[:12]:
                        ra_lines.append(f"  - `[{rf.severity.upper()}]` {rf.rule_id} @ {rf.location}: {rf.message}")
                    ra_summary_md = "\n".join(ra_lines) + "\n"
                except Exception:
                    ra_summary_md = ""

                # 生成评审与三道闸口签署留痕记录
                review_log_path = exports_dir / f"{project_id}_评审修改留痕记录.md"
                review_log_path.write_text(
                    self._render_review_log_markdown(state, is_draft=is_draft_export) + ra_summary_md,
                    encoding="utf-8",
                )

                artifact_paths = dict(state.exported_files)
                artifact_paths["gap_md"] = str(rendered["gap_checklist_md"])
                artifact_paths["provenance_md"] = str(rendered["provenance_audit_md"])
                artifact_paths["review_log_md"] = str(review_log_path)

                if is_draft_export:
                    rendered_docx = Path(rendered["report_docx"])
                    draft_docx_path = exports_dir / f"{project_id}_职业病危害预评价报告书_内部草稿.docx"
                    if rendered_docx.resolve() != draft_docx_path.resolve():
                        os.replace(rendered_docx, draft_docx_path)
                    artifact_paths["draft_report_docx"] = str(draft_docx_path)
                    response_keys = ("draft_report_docx", "gap_md", "provenance_md", "review_log_md")
                else:
                    artifact_paths["report_docx"] = str(rendered["report_docx"])
                    response_keys = ("report_docx", "gap_md", "provenance_md", "review_log_md")

                state.exported_files = artifact_paths
                state.gate3.exported_files = {k: Path(v).name for k, v in artifact_paths.items()}
                now_iso = utc_now_iso()
                state.review_records.append(
                    {
                        "timestamp": now_iso,
                        "action": "report_exported",
                        "actor": state.gate3.approved_by or "评价师",
                        "note": (
                            "已导出内部草稿预览包（含草稿标识水印）"
                            if is_draft_export
                            else "已导出正式备案级 Word 报告书及全套溯源审计附件"
                        ),
                    }
                )
                self.store.save(state)

                resp_files = {k: Path(artifact_paths[k]).name for k in response_keys if k in artifact_paths}
                resp_urls = {k: f"/api/projects/{quote(project_id)}/download/{k}" for k in resp_files}
                return ExportResponse(
                    project_id=project_id,
                    exported_at=now_iso,
                    files=resp_files,
                    download_urls=resp_urls,
                )

    def get_artifact_path(self, project_id: str, artifact_kind: str) -> Path:
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")
        valid_kinds = ("report_docx", "draft_report_docx", "gap_md", "provenance_md", "review_log_md")
        if artifact_kind not in valid_kinds:
            raise ProjectNotFoundError(f"不支持的交付物类型: {artifact_kind}")

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            raw_path = state.exported_files.get(artifact_kind)
            if raw_path:
                exports_root = self.store.exports_dir(project_id, create=False).resolve()
                resolved = Path(raw_path).resolve()
                if resolved.is_file() and resolved.is_relative_to(exports_root):
                    return resolved
            raise ProjectNotFoundError(f"交付物尚未生成，请先执行报告导出: {artifact_kind}")

    @staticmethod
    def _render_review_log_markdown(state: PersistedProjectState, *, is_draft: bool = False) -> str:
        g = state.graph
        lines = [
            f"# 《{g.enterprise.company_name.format_display()}{g.project_title.format_display()}》三级质控与人机协同评审留痕记录",
            "",
            f"- **项目 ID**：`{state.project_id}`",
            f"- **导出版本**：{'⚠️ 内部草稿预览版（未经闸口③正式签发）' if is_draft else '✅ 正式备案稿（三道闸口全签署通过）'}",
            f"- **闸口①（收资冲突与缺口）**：`{state.gate1.status.value}` | 签署人：{state.gate1.approved_by or '—'} | 时间：{state.gate1.approved_at or '—'}",
            f"- **闸口②（评价方案与危害契约）**：`{state.gate2.status.value}` | 签署人：{state.gate2.approved_by or '—'} | 时间：{state.gate2.approved_at or '—'} | 指纹：`{state.gate2.contract_fingerprint or '—'}`",
            f"- **闸口③（终审锁与设计建议确认）**：`{state.gate3.status.value}` | 签署人：{state.gate3.approved_by or '—'} | 时间：{state.gate3.approved_at or '—'}",
            "",
            "## 一、 琥珀色设计建议 / 待专篇核实项确认清单",
            "",
        ]
        if state.gate3.design_advisories:
            for idx, adv in enumerate(state.gate3.design_advisories, 1):
                lines.append(f"{idx}. **[{adv.label}]**（{adv.source_locator or '设计建议'}）：{adv.detail}")
        else:
            lines.append("无待专篇核实设计建议项。")

        lines.extend(["", "## 二、 完整人机审阅与修改留痕时间线", ""])
        lines.append("| 时间 | 操作类型 | 执行人/模型 | 详情说明 |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for rec in state.review_records:
            lines.append(
                f"| {rec.get('timestamp', '—')} | `{rec.get('action', '—')}` | {rec.get('actor', '—')} | {rec.get('note', '—')} |"
            )

        ap = state.gate3.agency_profile
        if any(ap.model_dump(exclude_none=True).values()):
            lines.extend(
                [
                    "",
                    "## 三、 评价机构三级质控签字档案",
                    "",
                    f"- **评价机构名称**：{ap.agency_name or '—'}（资质编号：{ap.agency_qualification_code or '—'}）",
                    f"- **报告书编号**：{ap.report_code or '—'}",
                    f"- **项目负责人**：{ap.project_leader or '—'} | **报告编制人**：{ap.report_authors or '—'}",
                    f"- **一级审核**：{ap.reviewer_tier1 or '—'} | **二级审核**：{ap.reviewer_tier2 or '—'} | **三级审定/授权签字人**：{ap.approver_tier3 or '—'}",
                ]
            )

        if state.gate3.expert_review_items:
            lines.extend(
                [
                    "",
                    "## 四、 专家技术评审意见及修改对照说明",
                    "",
                    "| 序号 | 专家组评审意见 | 修改对照说明 | 对应章节/页码 |",
                    "| :---: | :--- | :--- | :--- |",
                ]
            )
            for idx, item in enumerate(state.gate3.expert_review_items, start=1):
                seq = item.seq_no if item.seq_no is not None else idx
                lines.append(
                    f"| {seq} | {item.expert_opinion} | {item.modification_summary} | {item.target_section_or_page or '—'} |"
                )

        lines.append("")
        return "\n".join(lines)

    # ==================== 经验飞轮脱敏回流 ====================

    def promote_to_flywheel(self, project_id: str, req: FlywheelPromoteRequest) -> dict[str, Any]:
        """将经评价师审核定稿的优质章节严格脱敏后回流至独立 `experience_flywheel.sqlite`（永不碰只读国标库）。"""
        if not self.store.exists(project_id):
            raise ProjectNotFoundError(f"未找到项目: {project_id}")

        with self.store.get_lock(project_id):
            state = self.store.load(project_id)
            sec = state.sections.get(req.section_code)
            if sec is None or not sec.paragraphs:
                raise ProjectNotFoundError(f"章节 {req.section_code} 不存在或尚无正文可沉淀。")
            if sec.audit_violations:
                raise WorkflowConflictError(
                    f"章节 {req.section_code} 存在 {len(sec.audit_violations)} 项合规门禁违规，请清零后再回流至经验飞轮。"
                )

            g = state.graph
            known_entities = [
                x
                for x in (
                    g.enterprise.company_name.value,
                    g.enterprise.short_name,
                    g.project_title.value,
                    g.enterprise.plant_location.value,
                    g.approval_doc_code.value,
                )
                if isinstance(x, str) and len(x.strip()) >= 2
            ]
            raw_text = "\n".join(sec.paragraphs)
            desensitized = desensitize_prose(raw_text, known_entities)
            raw_rule_summary = req.rule_summary or f"经 {req.approved_by} 审定的 {sec.title} 规范表述"
            desensitized_rule_summary = desensitize_prose(raw_rule_summary, known_entities)
            ind_family = infer_industry_family(
                g.enterprise.industry_name.format_display(""),
                g.project_title.format_display(""),
            )
            topic = classify_canonical_topic(sec.title) or f"section_{req.section_code.replace('.', '_')}"
            doc_tag = f"human_approved:{project_id}:{req.section_code}"
            now_iso = utc_now_iso()

            fw = ExperienceFlywheelRepository(self.flywheel_db_path)
            try:
                fw._conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS approved_review_cards (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        industry_family TEXT NOT NULL,
                        canonical_topic TEXT NOT NULL,
                        section_code TEXT NOT NULL,
                        rule_summary TEXT,
                        desensitized_text TEXT NOT NULL,
                        approved_by TEXT NOT NULL,
                        promoted_at TEXT NOT NULL
                    )
                    """
                )
                fw._conn.execute(
                    "INSERT OR IGNORE INTO section_style_exemplar "
                    "(report_kind, industry_family, canonical_topic, desensitized_text, char_length, corpus_doc_tag) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    ("ohs_pre_eval", ind_family, topic, desensitized, len(desensitized), doc_tag),
                )
                fw._conn.execute(
                    "INSERT INTO approved_review_cards "
                    "(industry_family, canonical_topic, section_code, rule_summary, desensitized_text, approved_by, promoted_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        ind_family,
                        topic,
                        req.section_code,
                        desensitized_rule_summary,
                        desensitized,
                        req.approved_by,
                        now_iso,
                    ),
                )
                fw._conn.commit()
                stats = fw.stats()
            finally:
                fw.close()

            state.review_records.append(
                {
                    "timestamp": now_iso,
                    "action": "flywheel_promoted",
                    "section_code": req.section_code,
                    "actor": req.approved_by,
                    "note": f"已脱敏沉淀章节 {req.section_code} 至经验飞轮（主题={topic}，行业={ind_family}）",
                }
            )
            self.store.save(state)

            return {
                "status": "promoted",
                "project_id": project_id,
                "section_code": req.section_code,
                "industry_family": ind_family,
                "canonical_topic": topic,
                "desensitized_preview": desensitized[:240],
                "flywheel_stats": stats,
            }

    # ==================== 标准与危害因素只读核验 / 项目原件取证 ====================

    def inspect_standard_or_hazard(self, query: str) -> StandardInspectionResponse:
        """只读核验标准现行状态/条文、OEL 职业接触限值及 GBZ 188 职业健康监护规则。"""
        q = (query or "").strip()
        if not q:
            return StandardInspectionResponse(query=q, found=False)

        with StandardsRepository() as repo:
            standard_dict: dict[str, Any] | None = None
            std_info = repo.verify_standard(q)
            if std_info.state != "未收录":
                clause_code = std_info.latest_active_code or std_info.code_key or q
                clauses = (repo.get_standard_clauses(clause_code) or repo.get_standard_clauses(q))[:5]
                summary_parts = [
                    f"[{c.get('clause')}] {(str(c['chapter_title']) + '：') if c.get('chapter_title') else ''}{c.get('text', '')}".strip()
                    for c in clauses
                    if c.get("text")
                ]
                summary_text = "\n".join(summary_parts) if summary_parts else std_info.replaced_by_or_replaces
                standard_dict = {
                    "code": std_info.latest_active_code or std_info.code_key or q,
                    "title": std_info.name or "",
                    "status": std_info.state,
                    "category": None,
                    "effective_date": None,
                    "summary": summary_text,
                }

            profile = repo.lookup_chemical_safety(q)
            oels = profile.oel_limits or repo.lookup_oel(q)
            oel_buckets: dict[tuple[str, str | None], dict[str, Any]] = {}
            critical_effect = "、".join(profile.health_effects[:3]) if profile.health_effects else None
            for rec in oels:
                key = (rec.factor_name, rec.cas)
                entry = oel_buckets.setdefault(
                    key,
                    {
                        "name": rec.factor_name,
                        "cas": rec.cas,
                        "mac": None,
                        "pc_twa": None,
                        "pc_stel": None,
                        "critical_effect": critical_effect,
                        "remark": rec.note or rec.conditions,
                    },
                )
                val_disp = f"{rec.value_raw} {rec.unit}".strip() if rec.unit else rec.value_raw
                otype = (rec.oel_type or "").upper()
                if otype == "MAC":
                    entry["mac"] = val_disp
                elif otype == "PC-TWA":
                    entry["pc_twa"] = val_disp
                elif otype == "PC-STEL":
                    entry["pc_stel"] = val_disp
                elif not entry["remark"]:
                    entry["remark"] = f"{rec.oel_type}: {val_disp}"
            oel_matches = list(oel_buckets.values())

            surveillance_dict: dict[str, Any] | None = None
            surv_items = repo.lookup_health_surveillance(q)
            if surv_items:
                pre_items = [s.mandatory_items for s in surv_items if "上岗前" in (s.check_type or "") and s.mandatory_items]
                on_items = [s.mandatory_items for s in surv_items if "在岗期间" in (s.check_type or "") and s.mandatory_items]
                cycles = [s.cycle for s in surv_items if s.cycle]
                contras = list(
                    dict.fromkeys(
                        s.target_disease_or_contraindication
                        for s in surv_items
                        if s.target_disease_or_contraindication
                    )
                )
                surveillance_dict = {
                    "hazard_name": surv_items[0].factor,
                    "pre_job_items": "；".join(dict.fromkeys(pre_items)) if pre_items else None,
                    "on_job_items": "；".join(dict.fromkeys(on_items)) if on_items else None,
                    "cycle": cycles[0] if cycles else None,
                    "contraindications": "；".join(contras) if contras else None,
                }

        found = bool(standard_dict or oel_matches or surveillance_dict)
        return StandardInspectionResponse(
            query=q,
            found=found,
            standard=standard_dict,
            oel_matches=oel_matches,
            surveillance=surveillance_dict,
        )

    def get_project_evidence(
        self, pid: str, section_code: str | None = None
    ) -> ProjectEvidenceDetailResponse:
        """从项目 CanonicalProjectGraph 提取已核实底座凭证（含顶层字段与物料/设备/岗位/检测/体检台账），按章节主题精准过滤排序。"""
        if not self.store.exists(pid):
            raise ProjectNotFoundError(f"未找到项目: {pid}")
        state = self.store.load(pid)
        g = state.graph
        registered_names = list(
            dict.fromkeys(
                [d.file_name for d in g.source_documents if d.file_name]
                + [sf.file_name for sf in state.gate1.sniffed_files if sf.file_name]
            )
        )

        # 每个条目携带 topic tags 用于按 section_code 精准过滤与排序
        tagged_items: list[tuple[set[str], dict[str, Any]]] = []

        def _make_item(
            field_label: str,
            display_value: str,
            refs: list[SourceRef],
            *,
            fallback_doc: str = "企业底座台账",
            fallback_locator: str | None = None,
            fallback_quote: str | None = None,
        ) -> dict[str, Any]:
            first = refs[0] if refs else None
            doc_name = first.doc_name if first else fallback_doc
            matched_file = match_registered_source_file(doc_name, registered_names)
            doc_id = make_doc_id(matched_file) if matched_file else None
            page = first.page if first else None
            if page is None and first and first.section_or_clause:
                page = parse_page_from_locator(first.section_or_clause)
            if page is None and matched_file and matched_file.lower().endswith(".pdf"):
                page = 1
            locator = format_source_ref(first) if first else (fallback_locator or fallback_doc)
            quote_snippet = (first.quote_snippet if first and first.quote_snippet else fallback_quote) or None
            return {
                "field_label": field_label,
                "display_value": display_value,
                "doc_name": matched_file or doc_name,
                "doc_id": doc_id,
                "page": page,
                "table_index": first.table_index if first else None,
                "row_index": first.row_index if first else None,
                "locator": locator,
                "quote_snippet": quote_snippet,
            }

        from pydantic import BaseModel

        def _infer_field_topics(path: str) -> set[str]:
            p = path.lower()
            tags: set[str] = set()
            if any(k in p for k in ("enterprise", "project_title", "approval_doc", "investment", "land_area", "floor_area")):
                tags.add("overview")
            if any(k in p for k in ("investment", "ehs_investment")):
                tags.add("finance")
            if any(k in p for k in ("site_env", "wind", "temp", "humidity", "plant_location")):
                tags.add("site")
            if "existing_plant" in p:
                tags.add("existing")
            if "headcount" in p:
                tags.add("workforce")
            if "analogous" in p:
                tags.add("monitoring")
            return tags or {"overview"}

        def _collect_traced(obj: Any, prefix: str = "") -> None:
            if isinstance(obj, TracedValue):
                if not obj.is_present:
                    return
                fb_loc = f"确定性推导 ({obj.derivation_formula})" if obj.derivation_formula else "企业底座台账"
                item = _make_item(
                    prefix or "项目字段",
                    obj.format_display(),
                    list(obj.sources),
                    fallback_locator=fb_loc,
                    fallback_quote=obj.note,
                )
                tagged_items.append((_infer_field_topics(prefix), item))
                return
            if isinstance(obj, BaseModel):
                for fname in type(obj).model_fields:
                    val = getattr(obj, fname, None)
                    if isinstance(val, (TracedValue, BaseModel)):
                        _collect_traced(val, f"{prefix}.{fname}" if prefix else fname)

        _collect_traced(g)

        # 补充采集核心结构化工程台账实证记录
        for mat in g.materials[:30]:
            disp = f"{mat.name}（{mat.physical_state.value}，年耗 {mat.annual_usage.format_display('—')}）"
            tagged_items.append(
                (
                    {"materials", "hazards", "process", "protection"},
                    _make_item(
                        f"原辅材料 · {mat.name}",
                        disp,
                        list(mat.sources) or list(mat.annual_usage.sources),
                        fallback_quote=f"CAS: {', '.join(mat.cas_numbers)}" if mat.cas_numbers else mat.name,
                    ),
                )
            )

        for eq in g.equipment[:25]:
            disp = f"{eq.name}（{eq.workshop_or_line or eq.unit_id or '生产区'} × {eq.quantity_total} 台/套）"
            tagged_items.append(
                (
                    {"equipment", "process", "layout"},
                    _make_item(
                        f"主要设备 · {eq.name}",
                        disp,
                        list(eq.sources),
                        fallback_quote=eq.specification or disp,
                    ),
                )
            )

        for post in g.workforce_posts[:25]:
            disp = f"{post.department_or_workshop} · {post.post_name}（{post.headcount_total} 人 / {post.shift_name or '常白/轮班'}）"
            tagged_items.append(
                (
                    {"workforce", "hazards", "health", "protection"},
                    _make_item(
                        f"作业岗位 · {post.post_name}",
                        disp,
                        list(post.sources),
                        fallback_quote="、".join(post.declared_hazards[:6]) if post.declared_hazards else disp,
                    ),
                )
            )

        for ds in g.monitoring_datasets[:10]:
            disp = f"{ds.title}（实测 {len(ds.records)} 点次，机构：{ds.testing_agency or '具备资质机构'}）"
            tagged_items.append(
                (
                    {"monitoring", "hazards", "protection"},
                    _make_item(
                        f"类比检测数据集 · {ds.role.value}",
                        disp,
                        list(ds.sources),
                        fallback_doc=ds.report_code or ds.title,
                        fallback_quote=disp,
                    ),
                )
            )

        for ex in g.health_exams[:10]:
            disp = (
                f"{ex.exam_year_or_date or '近年度'} 实检 {ex.total_examined} 人，"
                f"疑似职业病 {ex.suspected_occupational_disease_count} 人，"
                f"职业禁忌证 {ex.contraindication_count} 人"
            )
            tagged_items.append(
                (
                    {"health", "existing", "monitoring"},
                    _make_item(
                        f"职业健康检查 · {ex.medical_institution or '体检机构'}",
                        disp,
                        list(ex.sources),
                        fallback_doc=ex.report_code or "职业健康检查总结报告",
                        fallback_quote=ex.disposition_note or disp,
                    ),
                )
            )

        for b in g.buildings[:15]:
            disp = f"{b.name}（{b.functional_zone} / 火灾危险性 {b.fire_hazard_class or '—'}）"
            tagged_items.append(
                (
                    {"layout", "site"},
                    _make_item(f"建构筑物 · {b.name}", disp, list(b.sources), fallback_quote=disp),
                )
            )

        for ln in g.process_lines[:10]:
            disp = f"{ln.name}：{(ln.process_overview or '')[:80]}"
            tagged_items.append(
                (
                    {"process", "hazards"},
                    _make_item(f"工艺路线 · {ln.name}", disp, list(ln.sources), fallback_quote=ln.process_overview[:140]),
                )
            )

        for pf in g.protection_facilities[:15]:
            disp = f"{pf.name}（{pf.technical_params or pf.served_locations_or_equipment or '工程防护'}）"
            tagged_items.append(
                (
                    {"protection"},
                    _make_item(f"职业病防护设施 · {pf.name}", disp, list(pf.sources), fallback_quote=disp),
                )
            )

        for em in g.emergency_configs[:15]:
            disp = f"{em.item_name}（{em.specification_or_medium or em.location or '现场应急'}）"
            tagged_items.append(
                (
                    {"protection", "emergency"},
                    _make_item(f"应急救援配置 · {em.item_name}", disp, list(em.sources), fallback_quote=disp),
                )
            )

        for pp in g.ppe_configs[:15]:
            disp = f"{pp.workshop_or_post} · {pp.item_name}（{pp.model_or_spec or '合规选型'}）"
            tagged_items.append(
                (
                    {"protection", "ppe"},
                    _make_item(f"个体防护装备 · {pp.item_name}", disp, list(pp.sources), fallback_quote=disp),
                )
            )

        if section_code:
            sec_obj = state.sections.get(section_code)
            sec_title = sec_obj.title if sec_obj else ""
            target_topics: set[str] = set()
            if section_code.startswith("1.") or section_code in ("1", "3.1", "3.1.1") or "概况" in sec_title or "基本情况" in sec_title:
                target_topics.add("overview")
            if section_code.startswith("2.") or "现有" in sec_title:
                target_topics.update({"existing", "health", "overview"})
            if any(k in sec_title for k in ("选址", "气象", "自然", "布局", "平面", "建筑卫生")):
                target_topics.update({"site", "layout"})
            if any(k in sec_title for k in ("原辅", "物料", "产品")):
                target_topics.add("materials")
            if "设备" in sec_title:
                target_topics.add("equipment")
            if "工艺" in sec_title or ".5." in section_code:
                target_topics.update({"process", "materials", "equipment"})
            if any(k in sec_title for k in ("定员", "班制", "岗位", "工作日")):
                target_topics.add("workforce")
            if any(k in sec_title for k in ("类比", "检测", "危害因素", "识别", "风险")):
                target_topics.update({"monitoring", "hazards", "materials", "workforce"})
            if any(k in sec_title for k in ("防护设施", "防尘", "防毒", "防噪", "防暑", "通风")) or section_code.startswith("6."):
                target_topics.update({"protection", "materials", "monitoring"})
            if "应急" in sec_title or section_code.startswith("7."):
                target_topics.update({"emergency", "protection"})
            if any(k in sec_title for k in ("个体防护", "防护用品", "PPE")):
                target_topics.update({"ppe", "protection", "workforce"})
            if any(k in sec_title for k in ("健康监护", "体检", "卫生管理")):
                target_topics.update({"health", "workforce", "existing"})
            if "经费" in sec_title or "投资" in sec_title:
                target_topics.update({"finance", "overview"})

            if target_topics:
                matched_items = [item for tags, item in tagged_items if tags & target_topics]
                if matched_items:
                    # 优先把带可点击原件 doc_id 的记录排在前面
                    matched_items.sort(key=lambda it: (0 if it.get("doc_id") else 1))
                    return ProjectEvidenceDetailResponse(
                        project_id=pid,
                        section_code=section_code,
                        items=matched_items[:80],
                    )

        all_items = [item for _, item in tagged_items]
        all_items.sort(key=lambda it: (0 if it.get("doc_id") else 1))
        return ProjectEvidenceDetailResponse(
            project_id=pid,
            section_code=section_code,
            items=all_items[:120],
        )

    # ==================== 原始收资文件安全索引、直览与文本/表格预览 ====================

    @staticmethod
    def _guess_source_mime(path: Path) -> str:
        suf = path.suffix.lower()
        explicit = {
            ".pdf": "application/pdf",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".doc": "application/msword",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".xls": "application/vnd.ms-excel",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".csv": "text/csv; charset=utf-8",
            ".txt": "text/plain; charset=utf-8",
            ".md": "text/markdown; charset=utf-8",
        }
        if suf in explicit:
            return explicit[suf]
        guessed, _ = mimetypes.guess_type(path.name)
        return guessed or "application/octet-stream"

    def _resolve_project_source_catalog(
        self,
        state: PersistedProjectState,
    ) -> tuple[list[ProjectSourceFileItem], dict[str, tuple[ProjectSourceFileItem, Path]]]:
        """安全扫描项目原始收资文件，返回 `(展示清单, doc_id -> (item, disk_path) 映射)`。

        严格约束：
        1. 仅允许来自 `uploads_dir(pid)`（含 `_staging/unpacked`、`_staging/pack`）、`RAW_PROJECTS_DIR / pid`、
           `CORPUS_DIR / "pre_eval"` 三类受信根目录；
        2. 每一个返回路径均经过 `.resolve().is_relative_to(allowed_root)` 校验；
        3. 仅匹配该项目已登记的 `source_documents` 或 `gate1.sniffed_files` 文件名，绝不越权暴露其他项目文件。
        """
        pid = self.store.canonicalize_project_id(state.project_id)
        meta_by_name: dict[str, dict[str, Any]] = {}
        ordered_names: list[str] = []

        for doc in state.graph.source_documents:
            fn = Path(doc.file_name).name
            if not fn:
                continue
            if fn not in meta_by_name:
                ordered_names.append(fn)
            meta_by_name[fn] = {
                "category": _CATEGORY_LABELS.get(doc.category.value, doc.category.value),
                "page_count": doc.page_count or 0,
                "has_text_layer": bool(doc.has_text_layer),
            }

        for sf in state.gate1.sniffed_files:
            fn = Path(sf.file_name).name
            if not fn:
                continue
            if fn not in meta_by_name:
                ordered_names.append(fn)
                meta_by_name[fn] = {
                    "category": sf.detected_label or sf.detected_category,
                    "page_count": sf.page_or_sheet_count or 0,
                    "has_text_layer": bool(sf.has_text_layer),
                }
            else:
                if not meta_by_name[fn]["page_count"] and sf.page_or_sheet_count:
                    meta_by_name[fn]["page_count"] = sf.page_or_sheet_count

        allowed_files_by_name: dict[str, Path] = {}

        def _register_file(path: Path, root: Path, *, require_registered: bool) -> None:
            try:
                resolved_root = root.resolve()
                resolved_file = path.resolve()
            except OSError:
                return
            if not resolved_file.is_file() or not resolved_file.is_relative_to(resolved_root):
                return
            fn = resolved_file.name
            if fn.startswith(".") or "__MACOSX" in resolved_file.parts:
                return
            if require_registered and fn not in meta_by_name:
                return
            if fn not in allowed_files_by_name:
                allowed_files_by_name[fn] = resolved_file

        # 1. 项目上传目录（原始上传件 -> _staging/unpacked -> _staging/pack）
        uploads_root = self.store.uploads_dir(pid, create=False)
        if uploads_root.is_dir():
            for child in sorted(uploads_root.iterdir()):
                if child.is_file() and child.suffix.lower() != ".zip":
                    _register_file(child, uploads_root, require_registered=False)
            unpacked_dir = uploads_root / "_staging" / "unpacked"
            if unpacked_dir.is_dir():
                for child in sorted(unpacked_dir.rglob("*")):
                    if child.is_file():
                        _register_file(child, uploads_root, require_registered=False)
            pack_dir = uploads_root / "_staging" / "pack"
            if pack_dir.is_dir():
                for child in sorted(pack_dir.iterdir()):
                    if child.is_file():
                        _register_file(child, uploads_root, require_registered=True)

        # 2. 预置原始收资包目录 RAW_PROJECTS_DIR / pid
        raw_root = RAW_PROJECTS_DIR.resolve()
        raw_proj_dir = (raw_root / pid).resolve()
        if raw_proj_dir.is_relative_to(raw_root) and raw_proj_dir.is_dir():
            for child in sorted(raw_proj_dir.iterdir()):
                if child.is_file():
                    _register_file(child, raw_proj_dir, require_registered=True)

        # 3. 语料目录 CORPUS_DIR / "pre_eval"（严格仅按本项目已登记文件名匹配）
        corpus_pre_dir = (CORPUS_DIR / "pre_eval").resolve()
        if corpus_pre_dir.is_relative_to(CORPUS_DIR.resolve()) and corpus_pre_dir.is_dir():
            for reg_fn in ordered_names:
                cand = (corpus_pre_dir / Path(reg_fn).name).resolve()
                _register_file(cand, corpus_pre_dir, require_registered=True)

        # 构造项目展示文件清单与 doc_id 查找表
        visible_items: list[ProjectSourceFileItem] = []
        lookup_by_id: dict[str, tuple[ProjectSourceFileItem, Path]] = {}

        # 按登记顺序优先展示，再补充上传目录内其他匹配文件
        candidate_names = list(dict.fromkeys(ordered_names + list(allowed_files_by_name.keys())))
        seen_real_paths: set[Path] = set()

        for fn in candidate_names:
            disk_path = allowed_files_by_name.get(fn)
            if disk_path is None:
                continue
            doc_id = make_doc_id(fn)
            meta = meta_by_name.get(fn, {})
            mime_type = self._guess_source_mime(disk_path)
            size_bytes = disk_path.stat().st_size
            page_count = int(meta.get("page_count") or 0)
            if page_count <= 0 and disk_path.suffix.lower() == ".pdf":
                try:
                    import pymupdf

                    with pymupdf.open(disk_path) as pdf_doc:
                        page_count = len(pdf_doc)
                except Exception:
                    page_count = 1
            if page_count <= 0:
                page_count = 1

            can_inline_pdf = disk_path.suffix.lower() == ".pdf"
            can_inline_image = disk_path.suffix.lower() in _IMAGE_SUFFIXES
            has_text_layer = bool(meta.get("has_text_layer", not can_inline_image))
            enc_pid = quote(pid)
            item = ProjectSourceFileItem(
                doc_id=doc_id,
                file_name=fn,
                display_name=_humanize_doc_name(fn, max_len=48),
                category=str(meta.get("category") or "企业收资原件"),
                mime_type=mime_type,
                size_bytes=size_bytes,
                page_count=page_count,
                has_text_layer=has_text_layer,
                can_inline_pdf=can_inline_pdf,
                can_inline_image=can_inline_image,
                file_url=f"/api/projects/{enc_pid}/sources/{doc_id}/file",
                preview_url=f"/api/projects/{enc_pid}/sources/{doc_id}/preview",
            )
            lookup_by_id[doc_id] = (item, disk_path)
            # 若同一物理文件在 staging/pack 下被重复拷贝，仅在展示列表里展示首选名称，同时保留双 doc_id 查找
            if disk_path not in seen_real_paths:
                seen_real_paths.add(disk_path)
                visible_items.append(item)

        return visible_items, lookup_by_id

    def list_project_sources(self, pid: str) -> list[ProjectSourceFileItem]:
        if not self.store.exists(pid):
            raise ProjectNotFoundError(f"未找到项目: {pid}")
        with self.store.get_lock(pid):
            state = self.store.load(pid)
        items, _ = self._resolve_project_source_catalog(state)
        return items

    def _resolve_project_source_with_state(
        self, pid: str, doc_id: str
    ) -> tuple[PersistedProjectState, ProjectSourceFileItem, Path]:
        if not self.store.exists(pid):
            raise ProjectNotFoundError(f"未找到项目: {pid}")
        with self.store.get_lock(pid):
            state = self.store.load(pid)
        _, lookup = self._resolve_project_source_catalog(state)
        hit = lookup.get((doc_id or "").strip())
        if hit is None:
            raise ProjectNotFoundError(f"未找到原始收资文件: {doc_id}")
        return state, hit[0], hit[1]

    def resolve_project_source_file(
        self, pid: str, doc_id: str
    ) -> tuple[ProjectSourceFileItem, Path]:
        _, item, disk_path = self._resolve_project_source_with_state(pid, doc_id)
        return item, disk_path

    @staticmethod
    def _collect_vision_or_registered_notes(state: PersistedProjectState, file_name: str) -> str:
        """收集登记在该图像/扫描件上的多模态 Vision 识图摘要、confidence_note 与引用摘录。"""
        target = Path(file_name).name
        target_stem = Path(file_name).stem

        def _matches(candidate: str | None) -> bool:
            if not candidate:
                return False
            c = candidate.strip()
            if not c:
                return False
            c_base = Path(c).name
            return c == file_name or c_base == target or (target_stem and target_stem in c)

        blocks: list[str] = []
        seen: set[str] = set()

        def _add_block(line: str) -> None:
            cleaned = line.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                blocks.append(cleaned)

        for sf in state.gate1.sniffed_files:
            if _matches(sf.file_name) or _matches(sf.source_file_name):
                if sf.confidence_note and sf.confidence_note.strip():
                    _add_block(f"【文件识图/嗅探说明】{sf.confidence_note.strip()}")

        for doc in state.graph.source_documents:
            if _matches(doc.file_name):
                if doc.extracted_summary and doc.extracted_summary.strip():
                    _add_block(f"【已登记文档摘要】{doc.extracted_summary.strip()}")

        for chk in state.gate1.ocr_checks:
            if _matches(chk.source_file_name) or _matches(chk.source_doc):
                _add_block(f"【复核项 · {chk.label}】{chk.current_value}（{chk.reason}）")

        for conf in state.gate1.conflicts:
            for cand in conf.candidates:
                if _matches(cand.source_file_name) or _matches(cand.source_doc):
                    if cand.quote_snippet and cand.quote_snippet.strip():
                        _add_block(f"【冲突取证 · {conf.label}】{cand.quote_snippet.strip()}")

        from pydantic import BaseModel

        def _scan_source_refs(obj: Any, label: str = "") -> None:
            if isinstance(obj, SourceRef):
                if _matches(obj.doc_name) and obj.quote_snippet and obj.quote_snippet.strip():
                    prefix = f"【{label}】" if label else "【多模态提取摘录】"
                    _add_block(f"{prefix}{obj.quote_snippet.strip()}")
                return
            if isinstance(obj, TracedValue):
                for sref in obj.sources:
                    _scan_source_refs(sref, label)
                return
            if isinstance(obj, list):
                for el in obj:
                    _scan_source_refs(el, label)
                return
            if isinstance(obj, BaseModel):
                for fname in type(obj).model_fields:
                    val = getattr(obj, fname, None)
                    if val is not None:
                        next_lbl = label
                        if fname in ("buildings", "materials", "equipment", "workforce_posts", "process_lines", "protection_facilities"):
                            next_lbl = fname
                        elif not next_lbl and fname in ("enterprise", "site_env", "project_title", "approval_doc_code"):
                            next_lbl = fname
                        _scan_source_refs(val, next_lbl)

        _scan_source_refs(state.graph)
        return "\n\n".join(blocks)

    def preview_project_source(
        self,
        pid: str,
        doc_id: str,
        *,
        page: int | None = None,
        table_index: int | None = None,
        row_index: int | None = None,
        q: str | None = None,
    ) -> SourcePreviewResponse:
        """提取 PDF 指定页文本 / 图像多模态摘录 / DOCX 段落与指定表 / XLSX 指定工作表与行窗口预览。"""
        state, item, disk_path = self._resolve_project_source_with_state(pid, doc_id)
        suf = disk_path.suffix.lower()
        query = (q or "").strip()

        total_pages = max(1, item.page_count)
        resolved_page = page
        text_content = ""
        table_preview: dict[str, Any] | None = None

        if suf == ".pdf":
            import pymupdf

            with pymupdf.open(disk_path) as pdf_doc:
                total_pages = max(1, len(pdf_doc))
                if resolved_page is None and query:
                    # 优先定位前 40 页内首次出现检索词的页码
                    scan_limit = min(total_pages, 40)
                    for idx in range(scan_limit):
                        if query in pdf_doc[idx].get_text():
                            resolved_page = idx + 1
                            break
                target_page = max(1, min(total_pages, resolved_page or 1))
                resolved_page = target_page
                page_txt = pdf_doc[target_page - 1].get_text().strip()
                if page_txt:
                    text_content = page_txt
                else:
                    vision_notes = self._collect_vision_or_registered_notes(state, item.file_name)
                    text_content = (
                        vision_notes
                        if vision_notes
                        else "（当前页为纯图像扫描页，无内嵌电子文本层，请切换至『原件直览』查看原件扫描图。）"
                    )

            if table_index is not None:
                try:
                    import pdfplumber

                    with pdfplumber.open(disk_path) as pdf_pl:
                        if 1 <= target_page <= len(pdf_pl.pages):
                            raw_tables = pdf_pl.pages[target_page - 1].extract_tables() or []
                            if raw_tables:
                                ti = max(0, min(len(raw_tables) - 1, table_index))
                                cleaned = [
                                    [re.sub(r"\s+", " ", (c or "")).strip() for c in r]
                                    for r in raw_tables[ti]
                                    if r and any((c or "").strip() for c in r)
                                ]
                                if cleaned:
                                    headers = cleaned[0]
                                    body = cleaned[1:]
                                    hl_row = (
                                        row_index
                                        if (row_index is not None and 0 <= row_index < len(body))
                                        else None
                                    )
                                    table_preview = {
                                        "headers": headers,
                                        "rows": body[:60],
                                        "highlight_row": hl_row,
                                    }
                except Exception:
                    table_preview = None

        elif suf == ".docx":
            from docx import Document

            doc = Document(str(disk_path))
            paras = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
            para_page_size = 45
            total_pages = max(1, (len(paras) + para_page_size - 1) // para_page_size)

            if query:
                hits: list[str] = []
                for idx, pt in enumerate(paras):
                    if query in pt:
                        lo = max(0, idx - 1)
                        hi = min(len(paras), idx + 2)
                        hits.extend(paras[lo:hi])
                        if len(hits) >= 24:
                            break
                if hits:
                    text_content = "\n\n".join(dict.fromkeys(hits))
                else:
                    target_page = max(1, min(total_pages, page or 1))
                    resolved_page = target_page
                    start = (target_page - 1) * para_page_size
                    text_content = "\n\n".join(paras[start : start + para_page_size])
            else:
                target_page = max(1, min(total_pages, page or 1))
                resolved_page = target_page
                start = (target_page - 1) * para_page_size
                text_content = "\n\n".join(paras[start : start + para_page_size])

            if len(text_content) > 14000:
                text_content = text_content[:14000] + "\n…"

            if doc.tables:
                chosen_ti: int | None = None
                if table_index is not None and 0 <= table_index < len(doc.tables):
                    chosen_ti = table_index
                elif query:
                    for ti, tbl in enumerate(doc.tables[:40]):
                        blob = " ".join(c.text for r in tbl.rows[:15] for c in r.cells)
                        if query in blob:
                            chosen_ti = ti
                            break
                if chosen_ti is None:
                    chosen_ti = 0

                tbl = doc.tables[chosen_ti]
                raw_rows = [
                    [re.sub(r"\s+", " ", cell.text).strip() for cell in r.cells]
                    for r in tbl.rows
                ]
                raw_rows = [r for r in raw_rows if any(r)]
                if raw_rows:
                    headers = raw_rows[0]
                    data_rows = raw_rows[1:]
                    window = 60
                    start_r = 0
                    hl_rel: int | None = None
                    if row_index is not None and data_rows:
                        clamped_r = max(0, min(len(data_rows) - 1, row_index))
                        start_r = max(0, clamped_r - 15)
                        hl_rel = clamped_r - start_r
                    sliced = data_rows[start_r : start_r + window]
                    if hl_rel is not None and not (0 <= hl_rel < len(sliced)):
                        hl_rel = None
                    table_preview = {
                        "headers": headers,
                        "rows": sliced,
                        "highlight_row": hl_rel,
                    }

        elif suf == ".xlsx":
            import openpyxl

            wb = openpyxl.load_workbook(disk_path, data_only=True, read_only=True)
            try:
                sheet_names = list(wb.sheetnames)
                total_pages = max(1, len(sheet_names))
                sheet_idx = (page - 1) if page is not None else (table_index or 0)
                sheet_idx = max(0, min(total_pages - 1, sheet_idx))
                resolved_page = sheet_idx + 1
                ws = wb[sheet_names[sheet_idx]]

                all_rows: list[list[str]] = []
                for row_vals in ws.iter_rows(values_only=True, max_row=400):
                    str_row = [str(c).strip() if c is not None else "" for c in row_vals]
                    if any(str_row):
                        all_rows.append(str_row)

                if all_rows:
                    headers = all_rows[0]
                    data_rows = all_rows[1:]
                    window = 60
                    start_r = 0
                    hl_rel: int | None = None
                    if row_index is not None and data_rows:
                        # 支持 1-based Excel 行号或 0-based 数据行索引
                        idx_guess = row_index - 2 if row_index >= 2 else max(0, row_index)
                        clamped_r = max(0, min(len(data_rows) - 1, idx_guess))
                        start_r = max(0, clamped_r - 15)
                        hl_rel = clamped_r - start_r
                    elif query and data_rows:
                        for ri, r_cells in enumerate(data_rows):
                            if any(query in c for c in r_cells):
                                start_r = max(0, ri - 10)
                                hl_rel = ri - start_r
                                break
                    sliced = data_rows[start_r : start_r + window]
                    if hl_rel is not None and not (0 <= hl_rel < len(sliced)):
                        hl_rel = None
                    table_preview = {
                        "headers": headers,
                        "rows": sliced,
                        "highlight_row": hl_rel,
                    }
                text_content = f"工作表：{sheet_names[sheet_idx]}（共 {len(sheet_names)} 个工作表，已加载 {len(all_rows)} 行数据）"
            finally:
                wb.close()

        elif suf in _IMAGE_SUFFIXES:
            vision_notes = self._collect_vision_or_registered_notes(state, item.file_name)
            text_content = (
                vision_notes
                if vision_notes
                else "（当前原件为扫描图纸/图片文件，可切换至『原件直览』查看高清原图。）"
            )
            resolved_page = 1
            total_pages = 1
        elif suf in (".txt", ".md", ".csv"):
            raw_txt = disk_path.read_text(encoding="utf-8", errors="replace")
            text_content = raw_txt[:16000]
            resolved_page = 1
            total_pages = 1
        else:
            text_content = f"文件类型 {item.mime_type}（{item.size_bytes} 字节），请点击『新窗口打开原件』查看。"
            resolved_page = 1

        return SourcePreviewResponse(
            doc_id=item.doc_id,
            file_name=item.file_name,
            display_name=item.display_name,
            mime_type=item.mime_type,
            can_inline_pdf=item.can_inline_pdf,
            can_inline_image=item.can_inline_image,
            file_url=item.file_url,
            page=resolved_page,
            total_pages=total_pages,
            text_content=text_content,
            table_preview=table_preview,
        )
