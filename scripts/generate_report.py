#!/usr/bin/env python3
"""EHS V2 报告生成与多模型分段横向评测命令行工具。

用法示例：
1. 评测多个候选模型在核心工程章节上的表现：
   .venv/bin/python scripts/generate_report.py --benchmark --project changxing_resin

2. 使用选定强模型分章节生成完整标杆报告并导出 Word + 溯源档案 + 补充清单：
   .venv/bin/python scripts/generate_report.py --project changxing_resin --model glm-5.4
"""
from __future__ import annotations

import argparse
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ehs_eval.authoring import (
    ClaimGroundingGate,
    DraftedSection,
    QualityFinding,
    RenderedArtifactGate,
    ReportAuditGate,
    SegmentedReportAuthor,
    TableAuditGate,
    WholeBookConsistencyGate,
    build_book_fact_state,
    diversify_whole_book_repetitions,
)
from ehs_eval.config import WORKSPACE_DIR, load_dotenv_file
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.export import ProfessionalDocxRenderer
from ehs_eval.flywheel import FLYWHEEL_DB_PATH, ExperienceFlywheelRepository
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.llm import LLMConfig, OpenAICompatibleLLMClient
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin

CANDIDATE_MODELS = [
    "glm-5.4",
    "kimi-k3.1-pro",
    "qwen3.8-max",
    "Doubao-Seed-2.1-Pro-max",
    "qwen3.8-flash",
]


def load_graph(project_id: str) -> CanonicalProjectGraph:
    path = WORKSPACE_DIR / "projects" / f"{project_id}.graph.json"
    if not path.exists():
        raise FileNotFoundError(f"未找到项目底座文件 {path}，请先运行 scripts/run_m2_ingestion.py")
    return CanonicalProjectGraph.model_validate_json(path.read_text(encoding="utf-8"))


def run_model_benchmark(project_id: str, test_section: str = "6.1.1") -> tuple[Path, str]:
    load_dotenv_file()
    base_cfg = LLMConfig.from_env()
    graph = load_graph(project_id)
    passed_models: list[tuple[str, float, int]] = []

    with StandardsRepository() as kb:
        fw = ExperienceFlywheelRepository(FLYWHEEL_DB_PATH)
        try:
            plugin = OHSPreEvalPlugin()
            bundle = plugin.evaluate(graph, kb)
            valid_llm_codes = {s.section_code for s in bundle.sections if s.authoring_mode == "llm_guided"}
            if test_section not in valid_llm_codes:
                test_section = next(iter(sorted(valid_llm_codes)))
            gate = ReportAuditGate(bundle, kb)

            md_lines = [
                f"# 候选大模型核心工程章节横向实测报告（项目：`{project_id}`，测试节：`{test_section}`）",
                "",
                "| 模型 ID | 状态 | 耗时(s) | 总字数 | 段落数 | 剩余门禁违规 | 重写次数 |",
                "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
            ]
            detail_blocks: list[str] = []

            for m_id in CANDIDATE_MODELS:
                cfg = LLMConfig(
                    base_url=base_cfg.base_url,
                    api_key=base_cfg.api_key,
                    model=m_id,
                    timeout_seconds=75.0,
                    max_retries=2,
                    temperature=0.2,
                    cache_enabled=True,
                )
                client = OpenAICompatibleLLMClient(cfg)
                author = SegmentedReportAuthor(kb=kb, flywheel=fw, llm_client=client, max_gate_retries=1)
                t0 = time.perf_counter()
                try:
                    draft = author.draft_report(graph, bundle, use_llm=True, only_sections={test_section})
                    elapsed = time.perf_counter() - t0
                    sec = draft.sections[0]
                    joined = "\n\n".join(sec.paragraphs)
                    vios = gate.audit_section_prose(test_section, joined)
                    status = "✅ 通过" if not vios else f"⚠️ 剩{len(vios)}项"
                    if not vios and 150 <= len(joined) <= 1300:
                        passed_models.append((m_id, elapsed, sec.retry_count))
                    md_lines.append(
                        f"| `{m_id}` | {status} | {elapsed:.2f} | {len(joined)} | {len(sec.paragraphs)} | {len(vios)} | {sec.retry_count} |"
                    )
                    detail_blocks.append(f"## 模型：`{m_id}`（{elapsed:.2f}s，{len(joined)}字）\n\n{joined}\n")
                    print(f"  [BENCH] {m_id:<24} -> {status} ({elapsed:.2f}s, {len(joined)} chars)")
                except Exception as exc:
                    elapsed = time.perf_counter() - t0
                    md_lines.append(f"| `{m_id}` | ❌ 失败 | {elapsed:.2f} | — | — | — | — |")
                    detail_blocks.append(f"## 模型：`{m_id}`（调用异常）\n\n`{exc}`\n")
                    print(f"  [BENCH] {m_id:<24} -> ERROR ({elapsed:.2f}s): {exc}")

            winner = passed_models[0][0] if passed_models else "glm-5.4"
            # 优先选择零重试通过且响应稳健的主力强模型（排除纯 flash 保深度，若强模型均不可用再回退 flash）
            strong_passed = [m for m, _, r in passed_models if "flash" not in m.lower() and r == 0]
            if strong_passed:
                winner = strong_passed[0]
            md_lines.insert(2, f"> **自动推荐主力成文模型**：`{winner}`\n")

            out_md = WORKSPACE_DIR / "model_benchmark_report.md"
            out_md.write_text("\n".join(md_lines) + "\n\n---\n\n" + "\n".join(detail_blocks), encoding="utf-8")
            return out_md, winner
        finally:
            fw.close()


def build_fallback_model_chain(model_id: str) -> list[str]:
    """构建单节受控撰写候选模型兜底链（主力模型优先，依次回退高可用与深度模型）。"""
    return [model_id] + [
        m
        for m in ("deepseek-v4.1-flash", "deepseek-v4.1-flash-1017", "kimi-k3.1-pro")
        if m != model_id
    ]


def orchestrate_parallel_llm_sections(
    *,
    project_id: str,
    llm_secs: list,
    draft_sec_fn,
    workers: int = 4,
) -> dict[str, DraftedSection]:
    """执行两轮分章节并发受控成文调度：首轮高并发成文 + 二次低并发定向清零补写。

    第一轮并发跑完后，若存在因网关瞬时拥塞落入 `deterministic_card_fallback` 的章节，
    立即以 `workers=2`、`timeout_seconds=90.0`、`bypass_cache=True` 执行第二轮定向补写，
    确保网络正常时 `fallback_secs == 0`。
    """
    llm_results: dict[str, DraftedSection] = {}
    if not llm_secs:
        return llm_results

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        fut_map = {
            pool.submit(draft_sec_fn, s.section_code, timeout_seconds=65.0, bypass_cache=False): s.section_code
            for s in llm_secs
        }
        for fut in as_completed(fut_map):
            scode = fut_map[fut]
            dsec = fut.result()
            llm_results[scode] = dsec
            chars = sum(len(p) for p in dsec.paragraphs)
            print(
                f"  ✓ 完成节 {scode:<5} 《{dsec.title}》 ({chars} 字, model={dsec.model_used}, retries={dsec.retry_count})",
                flush=True,
            )

    fallback_codes = [
        scode
        for scode, dsec in llm_results.items()
        if dsec.model_used == "deterministic_card_fallback"
    ]
    if fallback_codes:
        print(
            f"[{project_id}] 检测到 {len(fallback_codes)} 节因瞬时拥塞落入卡片兜底 ({fallback_codes})，"
            "启动第二轮定向补写清零 (workers=2, timeout=90.0s, bypass_cache=True)...",
            flush=True,
        )
        with ThreadPoolExecutor(max_workers=2) as retry_pool:
            retry_map = {
                retry_pool.submit(
                    draft_sec_fn,
                    scode,
                    timeout_seconds=90.0,
                    bypass_cache=True,
                ): scode
                for scode in fallback_codes
            }
            for fut in as_completed(retry_map):
                scode = retry_map[fut]
                recovered = fut.result()
                llm_results[scode] = recovered
                chars = sum(len(p) for p in recovered.paragraphs)
                print(
                    f"  ↻ 补写完成节 {scode:<5} 《{recovered.title}》 "
                    f"({chars} 字, model={recovered.model_used}, retries={recovered.retry_count})",
                    flush=True,
                )

    return llm_results


def generate_full_segmented_report(
    project_id: str,
    model_id: str,
    workers: int = 4,
    *,
    enable_fact_critic: bool = False,
) -> dict[str, Path]:
    """按章节并行/分段受控生成完整报告并导出 Word 与审计附件。"""
    load_dotenv_file()
    base_cfg = LLMConfig.from_env()
    auditor_cfg = LLMConfig.auditor_from_env() if enable_fact_critic else None
    graph = load_graph(project_id)

    with StandardsRepository() as kb:
        plugin = OHSPreEvalPlugin()
        bundle = plugin.evaluate(graph, kb)

        # 先运行离线骨架与定式节组装，再使用多线程按独立章节并发执行 LLM 受控撰写（每节独立配只读 KB/Flywheel 连接保证线程安全）
        llm_secs = [s for s in bundle.sections if s.authoring_mode == "llm_guided"]
        auditor_note = (
            f"，独立审查模型={auditor_cfg.model if auditor_cfg else model_id}"
            if enable_fact_critic
            else ""
        )
        print(f"[{project_id}] 启动分章节受控生成：共 {len(bundle.sections)} 节（其中强模型撰写节 {len(llm_secs)} 个，模型={model_id}{auditor_note}）...")

        fallback_chain = build_fallback_model_chain(model_id)

        def _draft_single_sec(
            sec_code: str,
            *,
            timeout_seconds: float = 65.0,
            bypass_cache: bool = False,
        ) -> DraftedSection:
            for cand_m in fallback_chain:
                sec_cfg = LLMConfig(
                    base_url=base_cfg.base_url,
                    api_key=base_cfg.api_key,
                    model=cand_m,
                    timeout_seconds=timeout_seconds,
                    max_retries=2,
                    temperature=0.2,
                    cache_enabled=True,
                )
                try:
                    with StandardsRepository() as th_kb:
                        th_fw = ExperienceFlywheelRepository(FLYWHEEL_DB_PATH)
                        try:
                            th_client = OpenAICompatibleLLMClient(sec_cfg)
                            th_auditor = None
                            if enable_fact_critic:
                                eff_aud_cfg = auditor_cfg or LLMConfig(
                                    base_url=base_cfg.base_url,
                                    api_key=base_cfg.api_key,
                                    model=cand_m,
                                    timeout_seconds=timeout_seconds,
                                    max_retries=2,
                                    temperature=0.1,
                                    cache_enabled=True,
                                )
                                th_auditor = OpenAICompatibleLLMClient(eff_aud_cfg)
                            th_author = SegmentedReportAuthor(
                                kb=th_kb,
                                flywheel=th_fw,
                                llm_client=th_client,
                                max_gate_retries=2,
                                auditor_client=th_auditor,
                                enable_fact_critic=enable_fact_critic,
                            )
                            sub_draft = th_author.draft_report(
                                graph,
                                bundle,
                                use_llm=True,
                                only_sections={sec_code},
                                bypass_cache=bypass_cache,
                            )
                            return sub_draft.sections[0]
                        finally:
                            th_fw.close()
                except Exception as exc:
                    print(f"  [WARN] 节 {sec_code} 通道 {cand_m} 异常 ({exc})，尝试下一候选通道...", flush=True)
            # 若上游聚合网关全站短暂 503 维护，启用工程判定卡确定性兜底成文（零幻觉保交付，并在溯源档案如实标注）
            with StandardsRepository() as th_kb:
                th_fw = ExperienceFlywheelRepository(FLYWHEEL_DB_PATH)
                try:
                    th_author = SegmentedReportAuthor(kb=th_kb, flywheel=th_fw, llm_client=None)
                    sub_draft = th_author.draft_report(graph, bundle, use_llm=False, only_sections={sec_code})
                    return sub_draft.sections[0]
                finally:
                    th_fw.close()

        t_start = time.perf_counter()
        llm_results = orchestrate_parallel_llm_sections(
            project_id=project_id,
            llm_secs=llm_secs,
            draft_sec_fn=_draft_single_sec,
            workers=workers,
        )
        fallback_secs = sum(
            1 for dsec in llm_results.values() if dsec.model_used == "deterministic_card_fallback"
        )

        # 合并容器节、定式节与并发完成的强模型节，统一过全篇审计门禁并导出 Word
        fw_main = ExperienceFlywheelRepository(FLYWHEEL_DB_PATH)
        try:
            det_author = SegmentedReportAuthor(kb=kb, flywheel=fw_main, llm_client=None)
            full_doc = det_author.draft_report(graph, bundle, use_llm=False)
            gate = ReportAuditGate(bundle, kb, fact_state=build_book_fact_state(graph, bundle))

            merged_secs: list[DraftedSection] = [
                llm_results.get(s.section_code, s) for s in full_doc.sections
            ]
            diversify_whole_book_repetitions(merged_secs)
            remaining_errs: list[str] = []
            for final_s in merged_secs:
                if final_s.paragraphs:
                    vios = gate.audit_section_prose(final_s.section_code, "\n".join(final_s.paragraphs))
                    for v in vios:
                        remaining_errs.append(f"[{v.section_code}] {v.rule_id}: {v.message}")

            final_draft = full_doc.model_copy(
                update={
                    "sections": merged_secs,
                    "audit_passed": len(remaining_errs) == 0,
                    "remaining_violations": remaining_errs,
                }
            )
            renderer = ProfessionalDocxRenderer()
            out_dir = WORKSPACE_DIR / "outputs" / project_id
            files = renderer.render_all(final_draft, graph, bundle, out_dir)
            total_t = time.perf_counter() - t_start
            total_prose_chars = sum(len(p) for s in final_draft.sections for p in s.paragraphs)
            health_findings: list[QualityFinding] = [
                *TableAuditGate(bundle, graph).audit(),
                *WholeBookConsistencyGate(final_draft, bundle, graph).audit(),
                *ClaimGroundingGate(final_draft, graph).audit(),
                *RenderedArtifactGate(Path(files["report_docx"]), graph).audit(),
            ]
            h_errs = [f for f in health_findings if f.severity == "error"]
            h_warns = [f for f in health_findings if f.severity == "warning"]
            print(
                f"\n[{project_id}] 全篇导出完成！耗时 {total_t:.1f}s | 正文 {total_prose_chars} 字 "
                f"| 规范表格 {len(bundle.tables)} 张 | 降级兜底节={fallback_secs} | 门禁通过={final_draft.audit_passed}"
            )
            print(
                f"[{project_id}] [HEALTH AUDIT] L1-L4 确定性内审：errors={len(h_errs)}, warnings={len(h_warns)}",
                flush=True,
            )
            for item in health_findings[:8]:
                print(
                    f"    - [{item.gate_layer}/{item.severity.upper()}] {item.rule_id} @ {item.location}: {item.message}",
                    flush=True,
                )
            for k, p in files.items():
                print(f"  -> {k}: {p}")
            return files
        finally:
            fw_main.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="EHS V2 分章节报告生成与多模型评测工具")
    parser.add_argument("--project", default="changxing_resin", help="项目 ID（支持逗号分隔）")
    parser.add_argument("--model", default="glm-5.4", help="撰写使用的强模型名称")
    parser.add_argument("--benchmark", action="store_true", help="运行候选大模型横向评测")
    parser.add_argument("--auto-flagships", action="store_true", help="先测候选模型，再自动生成示例化工A与示例材料B两套标杆报告")
    parser.add_argument("--workers", type=int, default=6, help="并发章节生成线程数")
    parser.add_argument("--enable-fact-critic", action="store_true", help="启用独立跨模型 FactAuditCritic 事实验证")
    args = parser.parse_args()

    if args.auto_flagships:
        out_md, winner = run_model_benchmark("changxing_resin")
        print(f"Benchmark saved to {out_md} | Selected model: {winner}")
        for pid in ("changxing_resin", "xintai_fluoride"):
            generate_full_segmented_report(pid, winner, workers=args.workers, enable_fact_critic=args.enable_fact_critic)
    elif args.benchmark:
        out_md, winner = run_model_benchmark(args.project)
        print(f"Benchmark saved to {out_md} | Recommended model: {winner}")
    else:
        for pid in [p.strip() for p in args.project.split(",") if p.strip()]:
            generate_full_segmented_report(pid, args.model, workers=args.workers, enable_fact_critic=args.enable_fact_critic)


if __name__ == "__main__":
    main()
