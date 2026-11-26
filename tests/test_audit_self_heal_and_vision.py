"""单元测试：AuditGate G-07/G-08 硬规则、分段撰写自愈闭环、LLM 安全缓存与多模态识图接入。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import pymupdf as fitz

from ehs_eval.authoring.audit_gate import ReportAuditGate
from ehs_eval.authoring.segmented_writer import SegmentedReportAuthor
from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import CanonicalProjectGraph, ExtractorKind
from ehs_eval.ingestion.upload_sniffer import FlexibleUploadIngestor, sniff_and_ingest_uploads
from ehs_eval.ingestion.vision_extractor import (
    VisionDiagramResult,
    extract_diagram_with_vision,
    image_file_to_data_url,
    render_pdf_pages_to_data_urls,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.llm.client import (
    LLMConfig,
    LLMResponse,
    LLMResponseError,
    MockLLMClient,
    OpenAICompatibleLLMClient,
)
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin


def _make_sample_png(path: Path) -> Path:
    """使用 PyMuPDF 生成一张真实有效的 PNG 工程图纸样本。"""
    doc = fitz.open()
    try:
        page = doc.new_page(width=400, height=260)
        page.draw_rect(fitz.Rect(20, 20, 180, 140), color=(0, 0, 0), fill=(0.92, 0.96, 1.0))
        page.draw_rect(fitz.Rect(220, 20, 380, 140), color=(0, 0, 0), fill=(0.96, 0.96, 0.92))
        pix = page.get_pixmap(dpi=96)
        pix.save(str(path))
    finally:
        doc.close()
    return path


def _make_scanned_image_only_pdf(pdf_path: Path, png_path: Path) -> Path:
    """构造无电子文本层的纯图像扫描 PDF（用于验证多模态 PDF 渲染与识图）。"""
    doc = fitz.open()
    try:
        page = doc.new_page(width=400, height=260)
        page.insert_image(fitz.Rect(0, 0, 400, 260), filename=str(png_path))
        doc.save(str(pdf_path))
    finally:
        doc.close()
    return pdf_path


class TestAuditSelfHealAndVision(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.plugin = OHSPreEvalPlugin()
        cx_path = WORKSPACE_DIR / "projects" / "changxing_resin.graph.json"
        cls.cx_graph = CanonicalProjectGraph.model_validate_json(cx_path.read_text(encoding="utf-8"))
        cls.cx_bundle = cls.plugin.evaluate(cls.cx_graph, cls.kb)
        cls.gate = ReportAuditGate(cls.cx_bundle, cls.kb)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def test_g07_locked_value_drift_and_g08_missing_mounted_table_ref(self) -> None:
        """G-07 必须精准拦截被篡改的投资额/防护设施项数；G-08 必须精准拦截遗漏的本节挂载表号。"""
        # 1) 3.1.1 锁定总投资（示例化工A为 5000.0 万元，挂载表3.1-1）
        card_311 = self.gate.cards_by_sec["3.1.1"]
        locked_inv = card_311.locked_numbers["总投资"]
        self.assertIn("5000", locked_inv.replace(",", ""))

        bad_inv_prose = "本项目位于规划工业园区内，工程总投资9999万元，建设周期紧凑。详见表3.1-1。"
        vios = self.gate.audit_section_prose("3.1.1", bad_inv_prose)
        rule_ids = {v.rule_id for v in vios}
        self.assertIn("G-07_LOCKED_VALUE_DRIFT", rule_ids)
        self.assertNotIn("G-08_MISSING_MOUNTED_TABLE_REF", rule_ids)

        # 精确一致（含千分位逗号 5,000万元）不应误报
        ok_inv_prose = "本项目工程总投资5,000万元，主要技术经济指标详见表3.1-1。"
        self.assertEqual(self.gate.audit_section_prose("3.1.1", ok_inv_prose), [])

        # 2) 6.1.1 锁定登记防护设施条数 & 挂载表6.1-1
        card_611 = self.gate.cards_by_sec["6.1.1"]
        locked_prot = card_611.locked_numbers["登记防护设施条数"]
        self.assertTrue(any(tb.table_number == "表6.1-1" for tb in self.gate.tables_by_sec["6.1.1"]))

        tampered_611 = (
            "本节对防尘与防毒通风设施进行评价，共登记防护设施999项，"
            "液体原料采用管道密闭输送，工艺尾气接入吸收塔达标排放。"
        )
        vios_611 = self.gate.audit_section_prose("6.1.1", tampered_611)
        rids_611 = {v.rule_id for v in vios_611}
        self.assertIn("G-07_LOCKED_VALUE_DRIFT", rids_611, f"期望触发 G-07（锁定={locked_prot}）: {vios_611}")
        self.assertIn("G-08_MISSING_MOUNTED_TABLE_REF", rids_611, f"期望触发 G-08（遗漏表6.1-1）: {vios_611}")

    def test_segmented_author_self_healing_retry_loop(self) -> None:
        """第 1 次模型响应违反 G-07 & G-08 -> 重试提示词必须携带对应规则码 -> 第 2 次修正后零违规通过。"""
        card_611 = self.gate.cards_by_sec["6.1.1"]
        locked_prot_num = card_611.locked_numbers["登记防护设施条数"].split()[0]

        bad_first = (
            "项目防尘防毒设施采用密闭输送与局部负压排风，共登记防护设施999项，"
            "配套脉冲除尘及废气水洗碱洗系统稳定运行。"
        )
        mounted_refs_611 = "、".join(tb.table_number for tb in self.gate.tables_by_sec["6.1.1"])
        good_second = (
            f"项目防尘防毒设施采用密闭输送与局部负压排风，共登记防护设施{locked_prot_num}项，"
            f"配套脉冲除尘及废气水洗碱洗系统稳定运行，具体设施清单与定量校核详见{mounted_refs_611}。"
        )
        mock_llm = MockLLMClient([bad_first, good_second])
        author = SegmentedReportAuthor(kb=self.kb, llm_client=mock_llm, max_gate_retries=2)

        draft = author.draft_report(self.cx_graph, self.cx_bundle, use_llm=True, only_sections={"6.1.1"})
        self.assertTrue(draft.audit_passed, f"期望第2次重试修正后通过: {draft.remaining_violations}")
        self.assertEqual(len(mock_llm.calls), 2)
        self.assertFalse(mock_llm.calls[0]["write_cache"])
        self.assertTrue(mock_llm.calls[1]["bypass_cache"])
        retry_prompt = mock_llm.calls[1]["prompt"]
        self.assertIn("[G-07_LOCKED_VALUE_DRIFT]", retry_prompt)
        self.assertIn("[G-08_MISSING_MOUNTED_TABLE_REF]", retry_prompt)

        sec_611 = draft.sections[0]
        self.assertEqual(sec_611.retry_count, 1)
        self.assertEqual(sec_611.auto_healed_notes, [])

    def test_auto_heal_prose_fallback_when_retries_exhaust(self) -> None:
        """当所有 LLM 重试耗尽仍存在可确定性修复的违规时，auto_heal_prose 机械兜底自愈并记录笔记。"""
        stubborn_bad = (
            "## 6.1.1 防护设施评价\n"
            "**核心结论**：本项目共登记防护设施999项，设计依据 GB 5083-1999 执行，"
            "相关参数参见 03_可研报告.pdf。"
        )
        mock_llm = MockLLMClient([stubborn_bad, stubborn_bad])
        author = SegmentedReportAuthor(kb=self.kb, llm_client=mock_llm, max_gate_retries=1)

        draft = author.draft_report(self.cx_graph, self.cx_bundle, use_llm=True, only_sections={"6.1.1"})
        self.assertTrue(draft.audit_passed, f"期望 auto_heal_prose 自愈后零违规: {draft.remaining_violations}")

        sec = draft.sections[0]
        joined = "\n".join(sec.paragraphs)
        self.assertIn("表6.1-1", joined)
        self.assertNotIn("999项", joined)
        self.assertNotIn(".pdf", joined.lower())
        self.assertNotIn("GB 5083-1999", joined)
        self.assertNotIn("**", joined)
        self.assertGreaterEqual(len(sec.auto_healed_notes), 3)

    def test_llm_client_safe_cache_base_url_key_and_no_retry_on_400(self) -> None:
        """验证 cache key 包含 base_url、原子缓存写入、以及 HTTP 400/401/403 不触发重试。"""
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            c1 = OpenAICompatibleLLMClient(
                LLMConfig(base_url="https://api-a.example/v1", api_key="k1", model="m1", cache_dir=cache_dir)
            )
            c2 = OpenAICompatibleLLMClient(
                LLMConfig(base_url="https://api-b.example/v1", api_key="k1", model="m1", cache_dir=cache_dir)
            )
            payload = {"model": "m1", "messages": [{"role": "user", "content": "hi"}], "temperature": 0.2}
            self.assertNotEqual(c1._cache_file(payload), c2._cache_file(payload))

            # 原子缓存写入并命中读取
            c1.cache_text_response("hello", LLMResponse(content="ok", model="m1", finish_reason="stop"))
            cached = c1.complete_text("hello")
            self.assertTrue(cached.from_cache)
            self.assertEqual(cached.content, "ok")

            # HTTP 401 不可重试错误只请求一次即失败
            calls = {"n": 0}

            def _fake_post(self_httpx, url, json=None, headers=None):
                calls["n"] += 1
                req = httpx.Request("POST", url)
                return httpx.Response(401, request=req, json={"error": "unauthorized"})

            with patch.object(httpx.Client, "post", _fake_post):
                with self.assertRaises(LLMResponseError):
                    c1.complete_text("no-cache-trigger", bypass_cache=True, write_cache=False)
            self.assertEqual(calls["n"], 1)

    def test_upload_sniffer_ingests_png_and_scanned_pdf_with_mock_vision(self) -> None:
        """验证 upload_sniffer 接入 .png 总平面布置图 + 纯图像扫描 .pdf，并结构化补齐底座图谱。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            png_path = _make_sample_png(tmp_path / "厂区总平面布置图.png")
            scan_pdf = _make_scanned_image_only_pdf(tmp_path / "企业营业执照扫描件.pdf", png_path)

            # 校验底层渲染工具
            img_url = image_file_to_data_url(png_path)
            self.assertTrue(img_url.startswith("data:image/png;base64,"))
            pdf_urls = render_pdf_pages_to_data_urls(scan_pdf, max_pages=2)
            self.assertEqual(len(pdf_urls), 1)
            self.assertTrue(pdf_urls[0].startswith("data:image/png;base64,"))

            vision_layout_json = json.dumps(
                {
                    "diagram_kind": "site_layout",
                    "title": "厂区总平面布置图",
                    "dominant_wind": "东南风",
                    "spatial_zones": ["甲类树脂生产车间", "原料储罐区", "综合办公楼"],
                    "measured_spacings": ["生产车间距综合办公楼 38m", "北侧紧邻园区主干道"],
                    "enterprise_fields": {},
                    "summary_prose": "厂区功能分区清晰，办公楼位于主导风向上风侧，生产区与办公区卫生间距 38m。",
                    "confidence": 0.92,
                },
                ensure_ascii=False,
            )
            vision_license_json = json.dumps(
                {
                    "diagram_kind": "business_license",
                    "title": "企业法人营业执照",
                    "dominant_wind": None,
                    "spatial_zones": [],
                    "measured_spacings": [],
                    "enterprise_fields": {
                        "company_name": "江苏清风新材料科技有限公司",
                        "unified_social_credit_code": "91320581MA20TEST88",
                        "registered_capital": "5000万元人民币",
                    },
                    "summary_prose": "已识别企业营业执照工商登记关键信息。",
                    "confidence": 0.95,
                },
                ensure_ascii=False,
            )

            mock_vlm = MockLLMClient([vision_layout_json, vision_license_json])
            res = sniff_and_ingest_uploads(
                source_files=[png_path, scan_pdf],
                staging_dir=tmp_path / "staging",
                project_id="test_vision_intake",
                kb=self.kb,
                project_title_hint="年产1万吨特种树脂技改项目",
                vision_client=mock_vlm,
            )

            # 1) MockLLMClient 应精确录制 2 次多模态识图调用
            vision_calls = [c for c in mock_vlm.calls if c.get("kind") == "vision_structured"]
            self.assertEqual(len(vision_calls), 2)
            self.assertEqual(vision_calls[0]["image_count"], 1)
            self.assertEqual(vision_calls[1]["image_count"], 1)

            # 2) 主导风向、总图分区建筑、四至与企业工商字段应带 VISION_OCR 凭证落入底座
            self.assertTrue(res.graph.site_env.dominant_wind_direction.is_present)
            self.assertEqual(res.graph.site_env.dominant_wind_direction.value, "东南风")
            self.assertEqual(
                res.graph.site_env.dominant_wind_direction.sources[0].extractor,
                ExtractorKind.VISION_OCR,
            )
            self.assertIn("38m", res.graph.site_env.sensitive_targets_500m or "")
            self.assertEqual(res.graph.site_env.north_adjacent, "北侧紧邻园区主干道")
            bld_names = {b.name for b in res.graph.buildings}
            self.assertTrue({"甲类树脂生产车间", "原料储罐区", "综合办公楼"}.issubset(bld_names))
            self.assertEqual(res.graph.enterprise.company_name.value, "江苏清风新材料科技有限公司")
            self.assertEqual(res.graph.enterprise.unified_social_credit_code.value, "91320581MA20TEST88")

            # 3) source_documents、SniffedFileSummary.confidence_note 与 Gate1 ocr_checks 同步就绪
            doc_names = {d.file_name for d in res.graph.source_documents}
            self.assertIn("厂区总平面布置图.png", doc_names)
            self.assertIn("企业营业执照扫描件.pdf", doc_names)

            by_sf = {sf.file_name: sf for sf in res.sniffed_files}
            self.assertIn("主导风向东南风", by_sf["厂区总平面布置图.png"].confidence_note or "")
            self.assertIn("识别分区 3 处", by_sf["厂区总平面布置图.png"].confidence_note or "")
            self.assertIn("间距标注 2 项", by_sf["厂区总平面布置图.png"].confidence_note or "")
            self.assertIn("工商字段 3 项", by_sf["企业营业执照扫描件.pdf"].confidence_note or "")
            self.assertGreaterEqual(len(res.ocr_checks), 2)
            self.assertTrue(any("多模态识图" in c.label for c in res.ocr_checks))

            # 4) 无密钥/离线降级时 extract_diagram_with_vision 永不崩溃且返回 confidence=0.45 兜底结果
            fallback_res = extract_diagram_with_vision(png_path, llm_client=None)
            self.assertIsNotNone(fallback_res)
            assert fallback_res is not None
            self.assertEqual(fallback_res.diagram_kind, "site_layout")
            self.assertAlmostEqual(fallback_res.confidence, 0.45, places=2)


if __name__ == "__main__":
    unittest.main()
