"""单元测试：任意文件名企业收资嗅探、XLSX 台账解析与 ZIP 安全解包。"""
from __future__ import annotations

import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

import openpyxl

from ehs_eval.ingestion.upload_sniffer import FlexibleUploadIngestor
from ehs_eval.knowledge import StandardsRepository

_RAW_PACK = Path("/Users/abab/Desktop/ohs-report/data/raw_projects/changxing_resin")


class TestUploadSniffer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def test_scrambled_filenames_and_conflict_detection(self) -> None:
        """(a) 去掉 01_..06_ 前缀并改为任意中文名，验证内容嗅探、图谱构建及 4100万美元 vs 2300万美元 冲突检测。"""
        rename_map = {
            "01_备案证.pdf": "立项备案表.pdf",
            "02_营业执照_副本.pdf": "工商执照副本.pdf",
            "02_营业执照_正本.pdf": "工商执照正本.pdf",
            "03_项目申请报告_可研.pdf": "项目申请报告终稿.pdf",
            "04_原有项目_现状评价报告.docx": "现状评价.docx",
            "05_类比检测_职业卫生检测2025.pdf": "检测报告扫描.pdf",
            "06_类比体检_职业健康检查2025.pdf": "在岗体检总结.pdf",
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_dir = tmp_path / "uploads"
            src_dir.mkdir()
            staging_dir = tmp_path / "staging"

            source_files: list[Path] = []
            for orig_name, scrambled_name in rename_map.items():
                dst = src_dir / scrambled_name
                shutil.copy2(_RAW_PACK / orig_name, dst)
                source_files.append(dst)

            ingestor = FlexibleUploadIngestor(self.kb)
            res = ingestor.ingest_uploaded_files(
                source_files=source_files,
                staging_dir=staging_dir,
                project_id="test_scrambled",
                project_title_hint="测试项目",
            )

            self.assertEqual(len(res.sniffed_files), 7)
            self.assertTrue(res.graph.project_title.is_present)
            self.assertGreater(len(res.graph.materials), 0)

            reg_conflicts = [c for c in res.conflicts if c.conflict_id == "CONFLICT_REGISTERED_CAPITAL"]
            self.assertEqual(len(reg_conflicts), 1)
            vals = {str(c.value) for c in reg_conflicts[0].candidates}
            self.assertTrue(any("4100" in v for v in vals), f"Expected 4100 in {vals}")
            self.assertTrue(any("2300" in v for v in vals), f"Expected 2300 in {vals}")

            self.assertGreater(len(res.ocr_checks), 0)

    def test_standalone_xlsx_parsing(self) -> None:
        """(b) 独立 .xlsx 物料、设备与岗位台账解析并合并至 CanonicalProjectGraph。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            xlsx_path = tmp_path / "物料与设备清单.xlsx"
            wb = openpyxl.Workbook()

            ws_mat = wb.active
            ws_mat.title = "原辅料清单"
            ws_mat.append(["物料名称", "年用量(t/a)", "最大储量(t)", "物态", "CAS号"])
            ws_mat.append(["苯乙烯", 1200.5, 45.0, "液体", "100-42-5"])
            ws_mat.append(["邻苯二甲酸酐", 600, 20, "固态粉体", "85-44-9"])

            ws_eq = wb.create_sheet("主要设备")
            ws_eq.append(["设备名称", "规格型号", "数量", "位号"])
            ws_eq.append(["反应釜", "5000L", 4, "R-101~104"])

            ws_post = wb.create_sheet("岗位定员")
            ws_post.append(["岗位名称", "定员人数", "班制"])
            ws_post.append(["反应操作工", 12, "四班三倒"])

            wb.save(xlsx_path)

            ingestor = FlexibleUploadIngestor(self.kb)
            res = ingestor.ingest_uploaded_files(
                source_files=[xlsx_path],
                staging_dir=tmp_path / "staging",
                project_id="test_xlsx",
                project_title_hint="XLSX独立台账测试项目",
            )

            self.assertEqual(res.graph.project_title.value, "XLSX独立台账测试项目")
            mat_names = {m.name for m in res.graph.materials}
            self.assertIn("苯乙烯", mat_names)
            self.assertIn("邻苯二甲酸酐", mat_names)
            self.assertEqual(len(res.graph.equipment), 1)
            self.assertEqual(res.graph.equipment[0].name, "反应釜")
            self.assertEqual(res.graph.equipment[0].specification, "5000L")
            self.assertEqual(res.graph.equipment[0].quantity_total, 4)
            self.assertEqual(len(res.graph.workforce_posts), 1)
            self.assertEqual(res.graph.workforce_posts[0].headcount_total, 12)
            self.assertTrue(
                any(m.file_name == "物料与设备清单.xlsx" for m in res.graph.source_documents),
                "XLSX 台账应登记至 graph.source_documents",
            )
            audit = res.graph.audit_integrity()
            self.assertTrue(audit.is_clean, f"独立 XLSX 图谱审计不应出现 ORPHAN 错误: {audit.issues}")

    def test_xlsx_unit_conversion_summary_rows_and_csv_manifest(self) -> None:
        """(d) 验证 kg/a、千克、万吨 单位换算至 t/a，自动跳过合计/总计/小计/汇总行，且支持 CSV 登记。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            xlsx_path = tmp_path / "公斤与合计台账.xlsx"
            wb = openpyxl.Workbook()

            ws_mat = wb.active
            ws_mat.title = "物料台账"
            ws_mat.append(["物料名称", "年用量(kg/a)", "最大储量(千克)", "物态", "CAS号"])
            ws_mat.append(["甲醇", 2500, 500, "液体", "67-56-1"])
            ws_mat.append(["石灰石", "0.5万吨", "200t", "固态粉体", "1317-65-3"])
            ws_mat.append(["合计", 5002500, 200500, "", ""])
            ws_mat.append(["总计", 5002500, 200500, "", ""])
            ws_mat.append(["小计", 2500, 500, "", ""])

            ws_post = wb.create_sheet("车间定员")
            ws_post.append(["岗位名称", "定员人数", "班制"])
            ws_post.append(["投料工", 6, "两班倒"])
            ws_post.append(["汇总", 6, ""])
            wb.save(xlsx_path)

            csv_path = tmp_path / "补充物料.csv"
            csv_path.write_text(
                "物料名称,年用量(万t/a),物态\n乙醇,0.02,液体\n合计,0.02,\n",
                encoding="utf-8-sig",
            )

            ingestor = FlexibleUploadIngestor(self.kb)
            res = ingestor.ingest_uploaded_files(
                source_files=[xlsx_path, csv_path],
                staging_dir=tmp_path / "staging",
                project_id="test_units_summary",
            )

            by_name = {m.name: m for m in res.graph.materials}
            self.assertEqual(set(by_name.keys()), {"甲醇", "石灰石", "乙醇"})
            self.assertAlmostEqual(by_name["甲醇"].annual_usage.value, 2.5, places=4)
            self.assertAlmostEqual(by_name["甲醇"].max_storage_amount.value, 0.5, places=4)
            self.assertAlmostEqual(by_name["石灰石"].annual_usage.value, 5000.0, places=4)
            self.assertAlmostEqual(by_name["石灰石"].max_storage_amount.value, 200.0, places=4)
            self.assertAlmostEqual(by_name["乙醇"].annual_usage.value, 200.0, places=4)

            self.assertEqual(len(res.graph.workforce_posts), 1)
            self.assertEqual(res.graph.workforce_posts[0].post_name, "投料工")

            manifest_names = {m.file_name for m in res.graph.source_documents}
            self.assertIn("公斤与合计台账.xlsx", manifest_names)
            self.assertIn("补充物料.csv", manifest_names)
            self.assertTrue(res.graph.audit_integrity().is_clean)

    def test_zip_gb18030_filenames_and_size_cap(self) -> None:
        """(e) 兼容 Windows GB18030 编码 ZIP 文件名，并强制拒绝超 150MB 炸弹解压。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            gb_zip = tmp_path / "windows_gbk.zip"
            csv_bytes = "物料名称,年用量(kg/a)\n甲苯,1000\n".encode("utf-8-sig")

            # 手工构造真实 Windows GB18030 ZIP（flag_bits & 0x800 == 0，头字节为 GB18030 编码）
            gb_name = "企业原辅料台账.csv"
            gb_bytes = gb_name.encode("gb18030")
            placeholder = ("A" * (len(gb_bytes) - 4) + ".csv").encode("ascii")
            with zipfile.ZipFile(gb_zip, "w") as zf:
                zf.writestr(placeholder.decode("ascii"), csv_bytes)
            gb_zip.write_bytes(gb_zip.read_bytes().replace(placeholder, gb_bytes))

            ingestor = FlexibleUploadIngestor(self.kb)
            res = ingestor.ingest_uploaded_files(
                source_files=[gb_zip],
                staging_dir=tmp_path / "staging_gbk",
                project_id="test_gbk_zip",
            )
            self.assertEqual(res.sniffed_files[0].file_name, gb_name)
            self.assertEqual(len(res.graph.materials), 1)
            self.assertAlmostEqual(res.graph.materials[0].annual_usage.value, 1.0, places=4)

            # 构造高压缩比全零文件测试 150MB 解压总字节上限
            bomb_zip = tmp_path / "bomb.zip"
            with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("huge.csv", b"0" * (151 * 1024 * 1024))

            with self.assertRaises(ValueError):
                ingestor.ingest_uploaded_files(
                    source_files=[bomb_zip],
                    staging_dir=tmp_path / "staging_bomb",
                    project_id="test_bomb_zip",
                )

    def test_zip_unpack_and_zip_slip_rejection(self) -> None:
        """(c) 安全 .zip 解包（忽略 __MACOSX 与隐藏文件）并拒绝 Zip-Slip 路径穿越。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            safe_zip = tmp_path / "safe.zip"
            xlsx_inner = tmp_path / "inner.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["物料名称", "年用量"])
            ws.append(["丙酮", 50])
            wb.save(xlsx_inner)

            with zipfile.ZipFile(safe_zip, "w") as zf:
                zf.write(xlsx_inner, arcname="物料台账.xlsx")
                zf.writestr("__MACOSX/._物料台账.xlsx", b"junk")
                zf.writestr(".DS_Store", b"junk")

            ingestor = FlexibleUploadIngestor(self.kb)
            res = ingestor.ingest_uploaded_files(
                source_files=[safe_zip],
                staging_dir=tmp_path / "staging_safe",
                project_id="test_zip_safe",
            )
            self.assertEqual(len(res.sniffed_files), 1)
            self.assertEqual(res.graph.materials[0].name, "丙酮")

            evil_zip = tmp_path / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../../evil.txt", b"pwned")

            with self.assertRaises(ValueError):
                ingestor.ingest_uploaded_files(
                    source_files=[evil_zip],
                    staging_dir=tmp_path / "staging_evil",
                    project_id="test_zip_evil",
                )


if __name__ == "__main__":
    unittest.main()
