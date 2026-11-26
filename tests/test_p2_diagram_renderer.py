"""P2 公文级 300-DPI 工程附图与产害工艺流程图确定性渲染引擎单元测试。"""
from __future__ import annotations

from io import BytesIO
import tempfile
import unittest
import zipfile

from docx import Document
from docx.shared import Cm
from PIL import Image, ImageDraw

from ehs_eval.domain import (
    BuildingFacility,
    CanonicalProjectGraph,
    CollectionCategory,
    EmergencyConfig,
    EnclosureLevel,
    EnterpriseProfile,
    EvaluationUnit,
    ProcessLine,
    ProcessStep,
    ProjectNature,
    PublicUtilityItem,
    SiteEnvironment,
    SourceRef,
    TracedValue,
)
from ehs_eval.export.diagram_renderer import (
    _load_cjk_font,
    _measure_text,
    _parse_wind_direction,
    _wrap_cjk_text,
    render_eval_procedure_png,
    render_plant_zonation_map_png,
    render_process_hazard_flowchart_png,
    render_qc_procedure_png,
    render_wind_rose_png,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _src(page: int = 1) -> SourceRef:
    return SourceRef(
        doc_id="doc_test",
        doc_name="可研报告.pdf",
        category=CollectionCategory.C02_FEASIBILITY_OVERVIEW,
        page=page,
        quote_snippet="测试工程引用",
    )


def _assert_valid_official_png(tc: unittest.TestCase, png_bytes: bytes, label: str) -> Image.Image:
    tc.assertTrue(png_bytes.startswith(PNG_MAGIC), f"{label} 缺少标准 PNG 文件头魔数")
    img = Image.open(BytesIO(png_bytes))
    img.load()
    tc.assertGreaterEqual(img.width, 1200, f"{label} 宽度 {img.width}px 不得小于 1200px")
    tc.assertGreaterEqual(img.height, 800, f"{label} 高度 {img.height}px 过小")
    dpi = img.info.get("dpi")
    tc.assertIsNotNone(dpi, f"{label} 缺少 DPI 元数据")
    tc.assertEqual(round(dpi[0]), 300, f"{label} X-DPI 应为 300，实际 {dpi}")
    tc.assertEqual(round(dpi[1]), 300, f"{label} Y-DPI 应为 300，实际 {dpi}")

    # 验证非全白且非全黑（既有纯白背景也有深色墨线内容）
    gray = img.convert("L")
    extrema = gray.getextrema()
    tc.assertLess(extrema[0], 80, f"{label} 图像缺少深色墨线像素: extrema={extrema}")
    tc.assertGreater(extrema[1], 240, f"{label} 图像缺少白色背景像素: extrema={extrema}")

    hist = gray.histogram()
    dark_pixels = sum(hist[:100])
    white_pixels = sum(hist[245:])
    total = img.width * img.height
    tc.assertGreater(dark_pixels / total, 0.005, f"{label} 深色内容占比过低（疑似空白图）")
    tc.assertGreater(white_pixels / total, 0.50, f"{label} 纯白背景占比过低（不符合公文白底标准）")
    return img


class TestP2DiagramRenderer(unittest.TestCase):
    def test_cjk_font_and_wrap_no_overflow(self) -> None:
        """验证中文字体加载器支持全量工程符号，且自动折行绝不超出最大像素宽度。"""
        font_reg = _load_cjk_font(32, bold=False)
        font_bold = _load_cjk_font(32, bold=True)
        for ch in "职业病危害评价αβμ℃m³/h≤≥→↑【】":
            self.assertIsNotNone(font_reg.getmask(ch).getbbox(), f"常规字体缺少字符 {ch!r}")
            self.assertIsNotNone(font_bold.getmask(ch).getbbox(), f"粗体字体缺少字符 {ch!r}")

        probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        long_text = (
            "年产12000t/a高固含低VOCs改性不饱和聚酯树脂及水性丙烯酸乳液连续化自动生产装置"
            "（GBZ/T 196—2025 & GBZ 2.1—2019，190~240℃、25000 m³/h 局部排风，苯乙烯≤50 mg/m³ → RTO）"
        )
        max_w = 420
        lines = _wrap_cjk_text(probe, long_text, font_reg, max_w)
        self.assertGreaterEqual(len(lines), 4)
        for line in lines:
            w, _ = _measure_text(probe, line, font_reg)
            self.assertLessEqual(w, max_w, f"折行后超宽: {line!r} ({w} > {max_w})")

    def test_eval_and_qc_procedure_diagrams(self) -> None:
        """测试 GBZ/T 196—2025 附录 B 预评价工作程序图与三级质控流程图。"""
        eval_png = render_eval_procedure_png()
        _assert_valid_official_png(self, eval_png, "eval_procedure")

        qc_png = render_qc_procedure_png()
        _assert_valid_official_png(self, qc_png, "qc_procedure")

    def test_wind_rose_parsing_and_rendering(self) -> None:
        """测试 16 方位风向解析（中文/英文/混合/缺省）及玫瑰图渲染。"""
        self.assertEqual(_parse_wind_direction("东南风"), "SE")
        self.assertEqual(_parse_wind_direction("主导风向ESE"), "ESE")
        self.assertEqual(_parse_wind_direction("东南偏东风"), "ESE")
        self.assertEqual(_parse_wind_direction("NE"), "NE")
        self.assertEqual(_parse_wind_direction("西南偏西风（WSW）"), "WSW")
        self.assertIsNone(_parse_wind_direction(None))

        png_cn = render_wind_rose_png("东南偏东风", "西南偏西风", "江苏省常熟市新材料产业园")
        _assert_valid_official_png(self, png_cn, "wind_rose_cn")

        png_en = render_wind_rose_png("主导风向ESE", "NE", "苏州工业园区")
        _assert_valid_official_png(self, png_en, "wind_rose_en")

        png_default = render_wind_rose_png(None, None, "")
        _assert_valid_official_png(self, png_default, "wind_rose_default")

    def test_process_hazard_flowchart_explicit_and_overview_synthesis(self) -> None:
        """测试工艺产害流程图：显式 steps（含 >8 步压缩）与空 steps 智能拆解。"""
        steps = [
            ProcessStep(
                step_id=f"S{i}",
                seq_no=i,
                name=name,
                description=desc,
                operating_conditions=cond,
                equipment_names=[eq],
                explicit_hazards_from_source=haz,
                enclosure_level=enc,
            )
            for i, (name, desc, cond, eq, haz, enc) in enumerate(
                [
                    ("备料拆袋", "人工拆袋投入顺丁烯二酸酐及固体助剂", "常温常压", "投料站", ["其他粉尘", "顺丁烯二酸酐"], EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST),
                    ("酯化升温", "密闭搅拌加热脱水缩聚反应", "190~220℃", "反应釜R-101", ["高温", "甲醇"], EnclosureLevel.FULL_CLOSED_DCS),
                    ("真空脱水", "真空系统抽出反应生成水及轻组分", "负压 -0.09MPa", "真空泵V-102", ["噪声"], EnclosureLevel.FULL_CLOSED_DCS),
                    ("冷却降温", "夹套循环水冷却至兑稀温度", "80~95℃", "列管冷却器", [], EnclosureLevel.FULL_CLOSED_DCS),
                    ("苯乙烯兑稀", "密闭泵送苯乙烯单体进行兑稀混合", "65℃ 常压", "兑稀釜M-103", ["苯乙烯"], EnclosureLevel.FULL_CLOSED_DCS),
                    ("精密过滤", "密闭袋式过滤器滤除机械杂质", "0.2MPa", "袋式过滤器", ["苯乙烯"], EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST),
                    ("助剂调配", "加入阻聚剂并搅拌均质", "45℃", "调配槽", ["噪声", "苯乙烯"], EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST),
                    ("成品检验", "中控取样测定酸值及黏度", "常温", "密闭取样阀", ["苯乙烯"], EnclosureLevel.MANUAL_INTERMITTENT),
                    ("自动灌装", "200kg 铁桶自动定量灌装封口", "常温", "防爆灌装机", ["苯乙烯", "噪声"], EnclosureLevel.SEMI_CLOSED_LOCAL_EXHAUST),
                ],
                start=1,
            )
        ]
        line_explicit = ProcessLine(
            line_id="L01",
            unit_id="U01",
            name="不饱和聚酯树脂连续生产线",
            process_overview="备料→反应→兑稀→过滤→灌装",
            steps=steps,
        )
        png_explicit = render_process_hazard_flowchart_png(line_explicit, fallback_hazards=["苯乙烯", "噪声", "高温"])
        _assert_valid_official_png(self, png_explicit, "process_flowchart_explicit")

        line_overview_only = ProcessLine(
            line_id="L02",
            unit_id="U02",
            name="高性能工程塑料共混挤出生产线",
            process_overview=(
                "聚酰胺切片与玻璃纤维、阻燃剂经自动称量配料与高速混合投料；"
                "在双螺杆挤出机 260~290℃ 条件下熔融混炼挤出；"
                "经水槽冷却拉条及风干脱水后进入切粒机分切；"
                "振动筛分选后自动称重包装入库。"
            ),
            steps=[],
        )
        png_synth = render_process_hazard_flowchart_png(
            line_overview_only,
            fallback_hazards=["玻璃纤维粉尘", "其他粉尘", "非甲烷总烃", "噪声", "高温"],
        )
        _assert_valid_official_png(self, png_synth, "process_flowchart_synthesized")

    def test_plant_zonation_map_and_docx_embedding(self) -> None:
        """测试厂区总平面分区图生成，并实测 5 张工程图嵌入 python-docx 文档后 word/media/ 图片数准确。"""
        s = _src(12)
        graph = CanonicalProjectGraph(
            project_id="proj_p2_test",
            project_title=TracedValue.verified("年产12000吨不饱和聚酯树脂扩建项目", s),
            project_nature=ProjectNature.EXPANSION,
            enterprise=EnterpriseProfile(
                company_name=TracedValue.verified("示例化工A合成材料（常熟）有限公司", s),
            ),
            site_env=SiteEnvironment(
                dominant_wind_direction=TracedValue.verified("东南偏东风（ESE）", s),
                min_freq_wind_direction=TracedValue.verified("西南偏西风（WSW）", s),
            ),
            evaluation_units=[
                EvaluationUnit(unit_id="U01", seq_no=1, name="树脂合成车间"),
                EvaluationUnit(unit_id="U02", seq_no=2, name="甲类储罐与仓库区"),
            ],
            buildings=[
                BuildingFacility(
                    building_id="B01",
                    name="1# 主体树脂生产车间",
                    functional_zone="生产区",
                    fire_hazard_class="甲类",
                ),
                BuildingFacility(
                    building_id="B02",
                    name="2# 稀释与灌装车间",
                    functional_zone="生产区",
                    fire_hazard_class="甲类",
                ),
                BuildingFacility(
                    building_id="B03",
                    name="甲类液体储罐区及原料库",
                    functional_zone="仓储罐区",
                    fire_hazard_class="甲类",
                ),
                BuildingFacility(
                    building_id="B04",
                    name="RTO废气焚烧及污水处理站",
                    functional_zone="公辅区",
                    fire_hazard_class="丁类",
                ),
                BuildingFacility(
                    building_id="B05",
                    name="厂前行政办公综合楼",
                    functional_zone="行政办公区",
                    fire_hazard_class="民用",
                ),
            ],
            utilities=[
                PublicUtilityItem(utility_id="UT01", system_type="导热油锅炉房与配电室", description="供热供配电"),
            ],
            emergency_configs=[
                EmergencyConfig(
                    category="有毒可燃气体报警",
                    item_name="苯乙烯及可燃气体固定式报警仪",
                    location="生产车间及甲类罐区",
                    specification_or_medium="苯乙烯/LEL，R≤1~2m 联锁事故排风",
                    quantity=16,
                ),
            ],
        )

        zonation_png = render_plant_zonation_map_png(
            graph,
            ccp_titles=["反应釜投料口", "苯乙烯兑稀与灌装工位", "甲类罐区装卸泵房"],
        )
        _assert_valid_official_png(self, zonation_png, "plant_zonation_map")

        # 实测全部 5 类图件插入 python-docx Document
        images = [
            render_eval_procedure_png(),
            render_qc_procedure_png(),
            render_wind_rose_png("东南偏东风", "西南偏西风", "常熟滨江化工园"),
            render_process_hazard_flowchart_png(
                ProcessLine(
                    line_id="L1",
                    name="聚酯树脂生产线",
                    process_overview="投料混合；升温缩聚反应；冷却过滤；苯乙烯兑稀灌装包装",
                ),
                fallback_hazards=["苯乙烯", "其他粉尘", "噪声", "高温"],
            ),
            zonation_png,
        ]

        doc = Document()
        doc.add_heading("P2 工程附图嵌入测试", level=1)
        for idx, img_bytes in enumerate(images, start=1):
            doc.add_paragraph(f"附图 {idx}")
            doc.add_picture(BytesIO(img_bytes), width=Cm(15.0))

        with tempfile.NamedTemporaryFile(suffix=".docx") as tmp:
            doc.save(tmp.name)
            with zipfile.ZipFile(tmp.name, "r") as zf:
                media_files = sorted(n for n in zf.namelist() if n.startswith("word/media/"))
                self.assertEqual(len(media_files), 5, f"word/media/ 图片数量应为 5，实际 {media_files}")
                for mf in media_files:
                    self.assertTrue(mf.endswith(".png"))
                    self.assertTrue(zf.read(mf).startswith(PNG_MAGIC))


if __name__ == "__main__":
    unittest.main()
