"""EHS 8步人机协同工作台端到端集成测试 (`tests/test_web_workbench_e2e.py`)。

覆盖：
1. 静态资源与前后端 REST 契约对齐审计（`/`、CSS、JS、`api.js` 所有 `/api/...` 路径存在性）；
2. 乱序/任意命名 PDF + DOCX + 生成 `.xlsx` 物料表上传与 Gate 1 嗅探、冲突、缺口分流（无伪造百分比）；
3. 三道硬闸口 HTTP 409 拦截与 `block_company` 催收单导出 / `pass_with_advice` 解锁；
4. Gate 2 三色危害漏斗、单元排除、受控成文、人工锁定保真与重审 Stale 传播（含 Gate 3 状态回退）；
5. 双色溯源徽标、AuditGate 违规拦截、正式 `.docx` 导出校验与脱敏经验飞轮回流（只读 `standards_kb.sqlite` 零污染）。
"""
from __future__ import annotations

import hashlib
import io
import re
import tempfile
import time
import unittest
from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook

from ehs_eval.web.app import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
STANDARDS_KB_PATH = REPO_ROOT / "data" / "kb" / "standards_kb.sqlite"
API_TS_PATH = REPO_ROOT / "frontend" / "src" / "lib" / "api.ts"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _build_minimal_pdf_bytes(lines: list[str]) -> bytes:
    """构造带标准文本层的最小合法 PDF 字节流，供 PyMuPDF/pdfplumber 嗅探提取。"""
    escaped = []
    for i, line in enumerate(lines):
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if i == 0:
            escaped.append(f"({safe}) Tj")
        else:
            escaped.append(f"0 -16 Td ({safe}) Tj")
    stream_body = "BT /F1 10 Tf 40 760 Td " + " ".join(escaped) + " ET"
    stream_bytes = stream_body.encode("latin-1", errors="replace")

    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
        + stream_bytes
        + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    header = b"%PDF-1.4\n"
    offsets: list[int] = []
    body = bytearray(header)
    for obj in objs:
        offsets.append(len(body))
        body.extend(obj)
    xref_pos = len(body)
    body.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        body.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    body.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(body)


def _build_docx_bytes(paragraphs: list[str]) -> bytes:
    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _build_material_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "原辅料清单"
    ws.append(["序号", "物料名称", "CAS号", "年用量(t/a)", "状态", "主要成分", "使用单元"])
    ws.append([1, "甲苯", "108-88-3", 120.5, "液态", "甲苯 99%", "反应车间"])
    ws.append([2, "聚醚多元醇", "9003-11-6", 85.0, "液态", "聚醚多元醇", "反应车间"])
    ws.append([3, "氮气", "7727-37-9", 30.0, "气态", "氮气 99.9%", "公用工程"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class TestWebWorkbenchE2E(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.workbench_dir = Path(self._tmp_dir.name) / "workbench"
        self.app = create_app(workbench_dir=self.workbench_dir, auto_seed=True)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self._tmp_dir.cleanup()

    def _wait_generation_done(self, pid: str, timeout_s: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout_s
        last_status = {}
        while time.monotonic() < deadline:
            res = self.client.get(f"/api/projects/{pid}/generation-status")
            self.assertEqual(res.status_code, 200)
            last_status = res.json()
            if not last_status.get("is_running", False):
                return last_status
            time.sleep(0.1)
        self.fail(f"后台成文超时未完成: {last_status}")

    def test_1_static_ui_and_api_contract_alignment(self) -> None:
        """1. 静态资源 200 OK（含 Vite 编译产物）且 frontend/src/lib/api.ts 所有 /api/... 路由对齐 FastAPI。"""
        idx_res = self.client.get("/")
        self.assertEqual(idx_res.status_code, 200, "工作台首页请求失败: /")
        html_text = idx_res.text
        asset_urls = re.findall(r'["\'](/static/assets/[^"\']+)["\']', html_text)
        self.assertGreaterEqual(len(asset_urls), 2, "index.html 未挂载 Vite 构建的 /static/assets/ 资源")
        for asset_url in asset_urls:
            ares = self.client.get(asset_url)
            self.assertEqual(ares.status_code, 200, f"Vite 静态构建产物加载失败: {asset_url}")

        api_ts_text = API_TS_PATH.read_text(encoding="utf-8")
        raw_urls = re.findall(r"['\"`](/api/[^'\"`?]+)", api_ts_text)
        self.assertGreaterEqual(len(raw_urls), 16, "api.ts 中提取到的 /api/ 路由数量异常偏少")

        normalized_js_routes = set()
        for u in raw_urls:
            norm = re.sub(r"\$\{[^}]+\}", "{param}", u)
            normalized_js_routes.add(norm)

        fastapi_routes = set()
        for route in self.app.routes:
            route_path = getattr(route, "path", "")
            if route_path.startswith("/api/"):
                norm = re.sub(r"\{[^}]+\}", "{param}", route_path)
                fastapi_routes.add(norm)

        missing = normalized_js_routes - fastapi_routes
        self.assertEqual(missing, set(), f"api.ts 调用了后端不存在的路由: {missing}")

    def test_2_to_5_full_workbench_e2e_flow(self) -> None:
        """2~5. 完整端到端闭环：上传嗅探 -> Gate1 阻断/放行 -> Gate2 漏斗/Stale -> AuditGate -> 导出与飞轮。"""
        kb_hash_before = _sha256_file(STANDARDS_KB_PATH) if STANDARDS_KB_PATH.exists() else None

        # ---------- 2. Arbitrary File Upload ----------
        company_name = "昆山星辰精密材料有限公司"
        pdf_bytes = _build_minimal_pdf_bytes(
            [
                "Project Feasibility Study Report",
                f"Company: {company_name}",
                "Total Investment: 4100 USD",
                "Headcount: 120",
            ]
        )
        docx_bytes = _build_docx_bytes(
            [
                f"项目名称：{company_name}新建项目",
                f"建设单位：{company_name}",
                f"企业名称：{company_name}",
                "建设地点：江苏省昆山市开发区",
                "项目性质：新建项目",
                "总投资：2300万美元",
                "劳动定员：120人",
                "生产单元：反应车间、公用工程。",
            ]
        )
        xlsx_bytes = _build_material_xlsx_bytes()

        upload_res = self.client.post(
            "/api/projects/upload",
            data={"project_title": "星辰精密材料新建项目职业病危害预评价"},
            files=[
                ("files", ("random_alpha_99.pdf", pdf_bytes, "application/pdf")),
                (
                    "files",
                    (
                        "status_beta.docx",
                        docx_bytes,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    ),
                ),
                (
                    "files",
                    (
                        "materials_gamma.xlsx",
                        xlsx_bytes,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ),
                ),
            ],
        )
        self.assertEqual(upload_res.status_code, 200, upload_res.text)
        ws = upload_res.json()
        pid = ws["project_id"]

        gate1 = ws["gate1"]
        self.assertGreaterEqual(len(gate1["sniffed_files"]), 3)
        self.assertIsInstance(gate1["conflicts"], list)
        self.assertIsInstance(gate1["gap_decisions"], list)

        # S1..S8 绝不允许出现伪造的百分比完成度
        steps = ws["steps"]
        self.assertEqual(len(steps), 8)
        for st in steps:
            self.assertNotRegex(st["status_label"], r"\d+%")
            self.assertNotRegex(st["detail"], r"\d+%")

        # ---------- 3. Mandatory Hard Locks (HTTP 409) ----------
        gen_locked = self.client.post(
            f"/api/projects/{pid}/generate",
            json={"mode": "deterministic_only", "use_llm": False},
        )
        self.assertEqual(gen_locked.status_code, 409)

        # 若存在 gap_decisions，测试 block_company 阻断
        gap_policies_block = {g["gap_id"]: "block_company" for g in gate1["gap_decisions"]}
        if not gap_policies_block:
            # 即使自动嗅探未产生 gap，也验证空 gap_policies 下 approve_gate1 正常；若有 gap 则测 block_company
            pass
        else:
            block_res = self.client.post(
                f"/api/projects/{pid}/gates/gate1/approve",
                json={"gap_policies": gap_policies_block, "approved_by": "测试评价师"},
            )
            self.assertEqual(block_res.status_code, 200, block_res.text)
            self.assertEqual(block_res.json()["gate1"]["status"], "blocked")

            gap_letter_res = self.client.get(f"/api/projects/{pid}/gap-letter")
            self.assertEqual(gap_letter_res.status_code, 200)
            self.assertIn("补充资料", gap_letter_res.text)

            g2_blocked = self.client.post(
                f"/api/projects/{pid}/gates/gate2/approve",
                json={"approved_by": "测试评价师"},
            )
            self.assertEqual(g2_blocked.status_code, 409)

            gen_blocked = self.client.post(
                f"/api/projects/{pid}/generate",
                json={"mode": "deterministic_only", "use_llm": False},
            )
            self.assertEqual(gen_blocked.status_code, 409)

        # 重新以 pass_with_advice + 冲突选择放行 Gate 1
        conflict_sel = {c["conflict_id"]: 0 for c in gate1["conflicts"]}
        gap_policies_pass = {g["gap_id"]: "pass_with_advice" for g in gate1["gap_decisions"]}
        pass_res = self.client.post(
            f"/api/projects/{pid}/gates/gate1/approve",
            json={
                "conflict_selections": conflict_sel,
                "gap_policies": gap_policies_pass,
                "approved_by": "测试评价师",
            },
        )
        self.assertEqual(pass_res.status_code, 200, pass_res.text)
        ws = pass_res.json()
        self.assertEqual(ws["gate1"]["status"], "approved")

        # ---------- 4. Gate 2 Hazard Triage Funnel & Stale Propagation ----------
        gate2 = ws["gate2"]
        funnel = gate2["hazard_funnel"]
        self.assertIn("focus_hazards", funnel)
        self.assertIn("filtered_items", funnel)
        self.assertIn("suggested_items", funnel)

        focus_names = [h["name"] for h in funnel["focus_hazards"]]
        if funnel["suggested_items"]:
            focus_names.append(funnel["suggested_items"][0]["name"])
        elif funnel["filtered_items"]:
            focus_names.append(funnel["filtered_items"][0]["name"])
        if not focus_names:
            focus_names = ["甲苯"]

        unit_updates = []
        if len(gate2["unit_contracts"]) >= 2:
            unit_updates.append(
                {
                    "unit_id": gate2["unit_contracts"][-1]["unit_id"],
                    "in_scope": False,
                    "exclusion_reason": "仅作辅助仓储，不涉及职业病危害作业",
                }
            )

        g2_res = self.client.post(
            f"/api/projects/{pid}/gates/gate2/approve",
            json={
                "unit_updates": unit_updates,
                "focus_hazard_names": focus_names,
                "approved_by": "测试评价师",
            },
        )
        self.assertEqual(g2_res.status_code, 200, g2_res.text)
        self.assertEqual(g2_res.json()["gate2"]["status"], "approved")

        # 确定性成文
        gen_res = self.client.post(
            f"/api/projects/{pid}/generate",
            json={"mode": "deterministic_only", "use_llm": False},
        )
        self.assertEqual(gen_res.status_code, 200, gen_res.text)
        self._wait_generation_done(pid)

        rv_res = self.client.get(f"/api/projects/{pid}/report-view")
        self.assertEqual(rv_res.status_code, 200, rv_res.text)
        rv = rv_res.json()
        sections = rv["sections"]
        self.assertGreater(len(sections), 0)

        # 挑选一个已生成的正文非容器章节进行人工修订锁定
        target_sec = next(
            (s for s in sections if s["is_generated"] and s["authoring_mode"] != "container_only"),
            sections[1],
        )
        sec_code = target_sec["section_code"]
        human_text = f"人工修订锁定段落：{company_name}已按要求落实工程防护措施。"

        upd_res = self.client.put(
            f"/api/projects/{pid}/sections/{sec_code}",
            json={"paragraphs": [human_text], "edited_by": "高级评价师"},
        )
        self.assertEqual(upd_res.status_code, 200, upd_res.text)
        self.assertTrue(upd_res.json()["human_locked"])

        # 先通过 Gate 3，再修改 Gate 2 重点危害因素以验证 Gate 3 回退 + Stale 传播
        g3_pre = self.client.post(
            f"/api/projects/{pid}/gates/gate3/approve",
            json={"acknowledge_design_advisories": True, "approved_by": "技术负责人"},
        )
        self.assertEqual(g3_pre.status_code, 200, g3_pre.text)
        self.assertEqual(g3_pre.json()["gate3"]["status"], "approved")

        # 修改 focus_hazard_names 重新审批 Gate 2
        modified_focus = focus_names + ["化学毒物新增项_测试"]
        g2_re = self.client.post(
            f"/api/projects/{pid}/gates/gate2/approve",
            json={
                "unit_updates": unit_updates,
                "focus_hazard_names": modified_focus,
                "approved_by": "测试评价师",
            },
        )
        self.assertEqual(g2_re.status_code, 200, g2_re.text)
        self.assertNotEqual(g2_re.json()["gate3"]["status"], "approved")

        rv_after = self.client.get(f"/api/projects/{pid}/report-view").json()
        self.assertGreater(rv_after["stale_sections_count"], 0)
        locked_sec_after = next(s for s in rv_after["sections"] if s["section_code"] == sec_code)
        self.assertTrue(locked_sec_after["human_locked"])
        self.assertIn(human_text, locked_sec_after["paragraphs"])

        # 增量重刷过期 (stale) 章节，验证人工锁定章节仍不被覆盖
        regen_res = self.client.post(
            f"/api/projects/{pid}/generate",
            json={"mode": "stale_or_missing", "use_llm": False},
        )
        self.assertEqual(regen_res.status_code, 200, regen_res.text)
        self._wait_generation_done(pid)
        rv_refreshed = self.client.get(f"/api/projects/{pid}/report-view").json()
        self.assertEqual(rv_refreshed["stale_sections_count"], 0)
        locked_after_regen = next(s for s in rv_refreshed["sections"] if s["section_code"] == sec_code)
        self.assertIn(human_text, locked_after_regen["paragraphs"])

        # ---------- 5. Dual-Color Provenance, AuditGate, .docx Export & Flywheel ----------
        all_badge_types = {
            b["basis_type"]
            for s in rv_after["sections"]
            for b in s.get("provenance_badges", [])
        }
        self.assertIn("standard_or_source", all_badge_types)
        self.assertIn("design_advice", all_badge_types)

        # Gate 3 未签字前，正式导出必须返回 409
        exp_locked = self.client.post(
            f"/api/projects/{pid}/export",
            json={"allow_draft_watermark": False},
        )
        self.assertEqual(exp_locked.status_code, 409)

        # 注入 AuditGate 违规词（如 "待补充" / "详见表99.9-9"），Gate 3 必须拒绝签字
        bad_upd = self.client.put(
            f"/api/projects/{pid}/sections/{sec_code}",
            json={"paragraphs": ["本节内容待补充，详见表99.9-9。"], "edited_by": "测试员"},
        )
        self.assertEqual(bad_upd.status_code, 200)
        g3_bad = self.client.post(
            f"/api/projects/{pid}/gates/gate3/approve",
            json={"acknowledge_design_advisories": True, "approved_by": "技术负责人"},
        )
        self.assertEqual(g3_bad.status_code, 409)

        # 修复违规词后 Gate 3 签字通过
        fix_upd = self.client.put(
            f"/api/projects/{pid}/sections/{sec_code}",
            json={"paragraphs": [human_text], "edited_by": "高级评价师"},
        )
        self.assertEqual(fix_upd.status_code, 200)
        g3_ok = self.client.post(
            f"/api/projects/{pid}/gates/gate3/approve",
            json={"acknowledge_design_advisories": True, "approved_by": "技术负责人"},
        )
        self.assertEqual(g3_ok.status_code, 200, g3_ok.text)
        self.assertEqual(g3_ok.json()["gate3"]["status"], "approved")

        # 正式导出与 .docx 二进制校验
        exp_ok = self.client.post(
            f"/api/projects/{pid}/export",
            json={"allow_draft_watermark": False},
        )
        self.assertEqual(exp_ok.status_code, 200, exp_ok.text)

        dl_res = self.client.get(f"/api/projects/{pid}/download/report_docx")
        self.assertEqual(dl_res.status_code, 200)
        self.assertTrue(dl_res.content.startswith(b"PK\x03\x04"), "导出的 Word 文件不是合法 ZIP/DOCX 头")
        parsed_doc = Document(io.BytesIO(dl_res.content))
        self.assertGreater(len(parsed_doc.paragraphs), 0)

        # 经验飞轮脱敏沉淀，且 standards_kb.sqlite 哈希完全不变
        fly_res = self.client.post(
            f"/api/projects/{pid}/flywheel/promote",
            json={"section_code": sec_code, "approved_by": "技术负责人"},
        )
        self.assertEqual(fly_res.status_code, 200, fly_res.text)
        fly_data = fly_res.json()
        self.assertNotIn(company_name, str(fly_data))

        if kb_hash_before is not None:
            self.assertEqual(_sha256_file(STANDARDS_KB_PATH), kb_hash_before)

    def test_6_standard_and_evidence_inspection_endpoints(self) -> None:
        """6. 验证只读国标/危害因素权威卡片检索与项目底座原始凭证摘录 API。"""
        std_res = self.client.get("/api/standards/inspect", params={"q": "GBZ 1—2010"})
        self.assertEqual(std_res.status_code, 200, std_res.text)
        std_json = std_res.json()
        self.assertTrue(std_json.get("found"))
        self.assertIsNotNone(std_json.get("standard"))

        title_std_res = self.client.get("/api/standards/inspect", params={"q": "《工业企业设计卫生标准》"})
        self.assertEqual(title_std_res.status_code, 200, title_std_res.text)
        title_std = title_std_res.json().get("standard") or {}
        self.assertIn(title_std.get("status"), ("现行", "实施中"))
        self.assertIn("GBZ", title_std.get("code", ""))
        self.assertTrue(len(title_std.get("summary") or "") > 20, "按标准中文名称检索也应回显完整条文摘要")

        haz_res = self.client.get("/api/standards/inspect", params={"q": "苯乙烯"})
        self.assertEqual(haz_res.status_code, 200, haz_res.text)
        haz_json = haz_res.json()
        self.assertTrue(haz_json.get("found"))
        self.assertGreaterEqual(len(haz_json.get("oel_matches") or []), 1)
        self.assertIsNotNone(haz_json.get("surveillance"))

        ev_res = self.client.get("/api/projects/changxing_resin/evidence", params={"section_code": "6.1.1"})
        self.assertEqual(ev_res.status_code, 200, ev_res.text)
        ev_json = ev_res.json()
        self.assertEqual(ev_json.get("project_id"), "changxing_resin")
        self.assertGreater(len(ev_json.get("items") or []), 0)

    def test_7_source_files_inline_preview_and_verdict_card_transparency(self) -> None:
        """7. 验证项目原件列表、PDF 内联流、页码/表格切片预览及判定卡/表级溯源完整透出。"""
        srcs_res = self.client.get("/api/projects/changxing_resin/sources")
        self.assertEqual(srcs_res.status_code, 200, srcs_res.text)
        srcs = srcs_res.json()
        self.assertGreaterEqual(len(srcs), 4)
        pdf_src = next((s for s in srcs if s.get("can_inline_pdf")), None)
        self.assertIsNotNone(pdf_src, "示例化工A项目应包含可内联预览的 PDF 原件")

        doc_id = pdf_src["doc_id"]
        file_res = self.client.get(f"/api/projects/changxing_resin/sources/{doc_id}/file")
        self.assertEqual(file_res.status_code, 200)
        self.assertTrue(file_res.content.startswith(b"%PDF"), "内联文件流应返回真实 PDF 字节")
        self.assertIn("inline", file_res.headers.get("content-disposition", "").lower())

        prev_res = self.client.get(
            f"/api/projects/changxing_resin/sources/{doc_id}/preview",
            params={"page": 1},
        )
        self.assertEqual(prev_res.status_code, 200, prev_res.text)
        prev_json = prev_res.json()
        self.assertEqual(prev_json.get("doc_id"), doc_id)
        self.assertGreaterEqual(prev_json.get("total_pages", 0), 1)

        rv_res = self.client.get("/api/projects/changxing_resin/report-view")
        self.assertEqual(rv_res.status_code, 200)
        rv = rv_res.json()
        sec_611 = next((s for s in rv["sections"] if s["section_code"] == "6.1.1"), None)
        self.assertIsNotNone(sec_611)
        self.assertIsNotNone(sec_611.get("verdict_card"), "6.1.1 应透出完整确定性判定卡")
        self.assertGreater(len(sec_611.get("mounted_tables") or []), 0)
        tbl = sec_611["mounted_tables"][0]
        self.assertTrue(tbl.get("table_number"), "挂载表应包含真实表号 table_number")
        self.assertTrue(tbl.get("origin_label"), "挂载表应包含来源分类标签 origin_label")

        ws_res = self.client.get("/api/projects/changxing_resin")
        self.assertEqual(ws_res.status_code, 200)
        g2 = ws_res.json()["gate2"]
        self.assertGreater(len(g2.get("applicable_laws") or []), 0, "Gate2 应透出完整法规清单")
        self.assertGreater(len(g2.get("applicable_standards") or []), 0, "Gate2 应透出完整标准清单")

    def test_8_persistent_diff_decision_and_image_upload(self) -> None:
        """8. 验证 AI 改写修订 Diff 跨刷新持久化、采纳/回退闭环及 PNG 总平面图上传内联预览。"""
        import os

        os.environ["EHS_DISABLE_LIVE_VISION"] = "1"
        try:
            # 1x1 合法 PNG 字节流模拟总平面布置扫描图上传
            png_1x1 = (
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
                b"\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
            )
            docx_bytes = _build_docx_bytes(
                [
                    "项目名称：海岳新材料总图识图测试项目",
                    "建设单位：海岳新材料有限公司",
                    "建设地点：浙江省宁波市石化开发区",
                    "项目性质：新建项目",
                    "总投资：5000万元",
                    "劳动定员：60人",
                ]
            )
            up_res = self.client.post(
                "/api/projects/upload",
                data={"project_title": "海岳总平面图识图与持久化Diff验证"},
                files=[
                    ("files", ("总平面布置图_风向玫瑰.png", png_1x1, "image/png")),
                    (
                        "files",
                        (
                            "项目概况.docx",
                            docx_bytes,
                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        ),
                    ),
                ],
            )
            self.assertEqual(up_res.status_code, 200, up_res.text)
            pid = up_res.json()["project_id"]

            # 验证 PNG 图纸已登记到 /sources 且支持 inline image 预览
            srcs = self.client.get(f"/api/projects/{pid}/sources").json()
            img_src = next((s for s in srcs if s.get("can_inline_image")), None)
            self.assertIsNotNone(img_src, "上传的 PNG 总平面图应标记 can_inline_image=True")
            img_file_res = self.client.get(f"/api/projects/{pid}/sources/{img_src['doc_id']}/file")
            self.assertEqual(img_file_res.status_code, 200)
            self.assertEqual(img_file_res.headers.get("content-type"), "image/png")

            # 解锁 Gate 1 & Gate 2 并离线确定性生成报告
            g1_ws = up_res.json()["gate1"]
            gap_policies = {g["gap_id"]: "pass_with_advice" for g in g1_ws.get("gap_decisions", [])}
            self.assertEqual(
                self.client.post(
                    f"/api/projects/{pid}/gates/gate1/approve",
                    json={"gap_policies": gap_policies, "approved_by": "评价师A"},
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/projects/{pid}/gates/gate2/approve",
                    json={"approved_by": "评价师A"},
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/projects/{pid}/generate",
                    json={"mode": "all", "use_llm": False},
                ).status_code,
                200,
            )
            self._wait_generation_done(pid)

            rv_before = self.client.get(f"/api/projects/{pid}/report-view").json()
            target_sec = next(s for s in rv_before["sections"] if s["paragraphs"] and s["authoring_mode"] != "container_only")
            sec_code = target_sec["section_code"]
            orig_paras = list(target_sec["paragraphs"])

            # 触发离线改写 -> 生成持久化 pending_diff
            rw_res = self.client.post(
                f"/api/projects/{pid}/sections/{sec_code}/rewrite",
                json={"instruction": "强化局部排风罩控制风速与联锁巡检要求", "use_llm": False},
            )
            self.assertEqual(rw_res.status_code, 200, rw_res.text)
            self.assertIsNotNone(rw_res.json().get("pending_diff"))

            # 模拟重新实例化 App（等同于服务重启/浏览器刷新）后仍能读出 pending_diff
            reloaded_app = create_app(workbench_dir=self.workbench_dir, auto_seed=False)
            with TestClient(reloaded_app) as c2:
                rv_reloaded = c2.get(f"/api/projects/{pid}/report-view").json()
                sec_reloaded = next(s for s in rv_reloaded["sections"] if s["section_code"] == sec_code)
                self.assertIsNotNone(sec_reloaded.get("pending_diff"), "刷新后 pending_diff 必须持久化保留")

                # 执行回退原稿 (revert)
                rev_res = c2.post(
                    f"/api/projects/{pid}/sections/{sec_code}/diff-decision",
                    json={"decision": "revert", "reviewer": "评价师A"},
                )
                self.assertEqual(rev_res.status_code, 200, rev_res.text)
                self.assertIsNone(rev_res.json().get("pending_diff"))
                self.assertEqual(rev_res.json()["paragraphs"], orig_paras)
        finally:
            os.environ.pop("EHS_DISABLE_LIVE_VISION", None)

    def test_9_hidden_hazard_radar_gap_letter_and_expert_review_export(self) -> None:
        """9. 验证隐蔽产害雷达、结构化甲方追资沟通单、机构三级签字与专家评审修改对照表持久化导出。"""
        # 1) 验证预置项目 changxing_resin（及 dingpei_automation 若存在）返回非空 hidden_hazard_radar 与 ledger_preview.counts
        ws_cx = self.client.get("/api/projects/changxing_resin")
        self.assertEqual(ws_cx.status_code, 200, ws_cx.text)
        cx_json = ws_cx.json()
        cx_radar = cx_json["gate2"].get("hidden_hazard_radar") or []
        self.assertGreater(len(cx_radar), 0, "changxing_resin 应返回非空 gate2.hidden_hazard_radar")
        for item in cx_radar:
            self.assertTrue(item.get("name"))
            self.assertTrue(item.get("category"))
            self.assertTrue(item.get("radar_group"))
            self.assertTrue(item.get("trigger_evidence"))
            self.assertIn("auto_included", item)

        lp_counts = (cx_json.get("ledger_preview") or {}).get("counts") or {}
        self.assertIn("materials_total", lp_counts)
        self.assertGreaterEqual(lp_counts["materials_total"], len(cx_json["ledger_preview"]["materials"]))

        proj_ids = {p["project_id"] for p in self.client.get("/api/projects").json()}
        if "dingpei_automation" in proj_ids:
            ws_dp = self.client.get("/api/projects/dingpei_automation")
            self.assertEqual(ws_dp.status_code, 200, ws_dp.text)
            dp_radar = ws_dp.json()["gate2"].get("hidden_hazard_radar") or []
            self.assertGreater(len(dp_radar), 0, "dingpei_automation 应返回非空 gate2.hidden_hazard_radar")

        # 2) 验证结构化甲方追资沟通单 Markdown
        gap_res = self.client.get("/api/projects/changxing_resin/gap-letter")
        self.assertEqual(gap_res.status_code, 200, gap_res.text)
        gap_md = gap_res.text
        self.assertIn("待补充/核实关键技术资料明细表", gap_md)
        self.assertIn("专家评审影响等级", gap_md)
        self.assertIn("原辅料 SDS、局部通风及最大班男女定员快速填报附表模板", gap_md)
        self.assertIn("附表 3-1", gap_md)
        self.assertIn("附表 3-2", gap_md)
        self.assertIn("附表 3-3", gap_md)

        # 3) 构建一个闭环项目并验证携带 agency_profile + expert_review_items 正式导出与持久化回显
        docx_bytes = _build_docx_bytes(
            [
                "项目名称：华东新材料扩建项目",
                "建设单位：华东新材料科技有限公司",
                "建设地点：江苏省苏州市高新区",
                "项目性质：新建项目",
                "总投资：3200万元",
                "劳动定员：48人",
            ]
        )
        xlsx_bytes = _build_material_xlsx_bytes()
        up_res = self.client.post(
            "/api/projects/upload",
            data={"project_title": "华东新材料机构签字与专家评审导出验证"},
            files=[
                (
                    "files",
                    (
                        "概况.docx",
                        docx_bytes,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    ),
                ),
                (
                    "files",
                    (
                        "物料表.xlsx",
                        xlsx_bytes,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ),
                ),
            ],
        )
        self.assertEqual(up_res.status_code, 200, up_res.text)
        pid = up_res.json()["project_id"]
        g1 = up_res.json()["gate1"]
        self.assertEqual(
            self.client.post(
                f"/api/projects/{pid}/gates/gate1/approve",
                json={
                    "conflict_selections": {c["conflict_id"]: 0 for c in g1["conflicts"]},
                    "gap_policies": {g["gap_id"]: "pass_with_advice" for g in g1["gap_decisions"]},
                    "approved_by": "测试评价师",
                },
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                f"/api/projects/{pid}/gates/gate2/approve",
                json={"approved_by": "测试评价师"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                f"/api/projects/{pid}/generate",
                json={"mode": "deterministic_only", "use_llm": False},
            ).status_code,
            200,
        )
        self._wait_generation_done(pid)
        self.assertEqual(
            self.client.post(
                f"/api/projects/{pid}/gates/gate3/approve",
                json={"acknowledge_design_advisories": True, "approved_by": "陈总工"},
            ).status_code,
            200,
        )

        agency_payload = {
            "agency_name": "苏州安康职业卫生技术服务有限公司",
            "agency_qualification_code": "苏卫职技字（2024）第018号",
            "report_code": "AKYP-2026-088",
            "project_leader": "张工",
            "report_authors": "张工、李工",
            "reviewer_tier1": "王工",
            "reviewer_tier2": "赵高工",
            "approver_tier3": "陈总工",
        }
        expert_items_payload = [
            {
                "expert_opinion": "补充投料口局部排风罩罩口控制风速核算依据",
                "modification_summary": "已在第6.1.1节补充罩口风速0.6m/s及总风量核算说明",
                "target_section_or_page": "6.1.1",
            },
            {
                "seq_no": 2,
                "expert_opinion": "核实女工职业禁忌证与辅助用室淋浴配置",
                "modification_summary": "已在第8章及第6.4节补充最大班女工防护与卫生用室核定",
                "target_section_or_page": "6.4 / 8.2",
            },
        ]
        exp_res = self.client.post(
            f"/api/projects/{pid}/export",
            json={
                "allow_draft_watermark": False,
                "agency_profile": agency_payload,
                "expert_review_items": expert_items_payload,
            },
        )
        self.assertEqual(exp_res.status_code, 200, exp_res.text)

        # 验证持久化回显在 gate3 中（含重启后从磁盘重载）
        ws_after = self.client.get(f"/api/projects/{pid}").json()
        self.assertEqual(ws_after["gate3"]["agency_profile"], agency_payload)
        saved_items = ws_after["gate3"]["expert_review_items"]
        self.assertEqual(len(saved_items), 2)
        self.assertEqual(saved_items[0]["seq_no"], 1)
        self.assertEqual(saved_items[1]["seq_no"], 2)
        self.assertEqual(saved_items[0]["expert_opinion"], expert_items_payload[0]["expert_opinion"])
        self.assertTrue(
            any(r.get("action") == "expert_review_items_updated" for r in ws_after["review_records"]),
            "应记录一条 expert_review_items_updated 审计日志",
        )

        reloaded_app = create_app(workbench_dir=self.workbench_dir, auto_seed=False)
        with TestClient(reloaded_app) as c2:
            ws_reloaded = c2.get(f"/api/projects/{pid}").json()
            self.assertEqual(ws_reloaded["gate3"]["agency_profile"], agency_payload)
            self.assertEqual(len(ws_reloaded["gate3"]["expert_review_items"]), 2)
            dl_docx = c2.get(f"/api/projects/{pid}/download/report_docx")
            self.assertEqual(dl_docx.status_code, 200)
            self.assertTrue(dl_docx.content.startswith(b"PK\x03\x04"))
            dl_log = c2.get(f"/api/projects/{pid}/download/review_log_md")
            self.assertEqual(dl_log.status_code, 200)
            self.assertIn("苏州安康职业卫生技术服务有限公司", dl_log.text)
            self.assertIn("补充投料口局部排风罩罩口控制风速核算依据", dl_log.text)


if __name__ == "__main__":
    unittest.main()
