"""回归测试：复合插图聚合、图/表注去重绑定、表格完整裁切与 EPUB3 图表渲染。"""
import json
import os
import sys
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import epub3       # noqa: E402
import layout      # noqa: E402
import run_layout  # noqa: E402


def synth_page(idx, lines, regions=None, w=2080, h=3310):
    p = {
        "name": "p-%03d.png" % (idx + 1),
        "w": w,
        "h": h,
        "idx": idx,
        "lines": [
            {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "t": t, "s": s, "region": reg}
            for (x0, y0, x1, y1, t, s, reg) in lines
        ],
    }
    if regions is not None:
        p["regions"] = regions
    return p


def _run_layout_build(pages, pages_dir=None):
    d = tempfile.mkdtemp()
    src = os.path.join(d, "ocr_layout")
    os.makedirs(src)
    for p in pages:
        q = dict(p)
        q.pop("idx", None)
        with open(os.path.join(src, q["name"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(q, f, ensure_ascii=False)
    meta = {"title": "测试书", "out_dir": os.path.join(d, "out")}
    if pages_dir:
        meta["pages_dir"] = pages_dir
    md, rep, cleaned, ps = layout.build(src, meta)
    return d, md, rep, os.path.join(d, "out")


class TestTagLinesIoA(unittest.TestCase):
    def test_ioa_prefers_overlapping_region_and_falls_back_to_center(self):
        regions = [
            {"x0": 400, "y0": 1000, "x1": 1600, "y1": 1500, "cls": "image", "s": 0.92},
            {"x0": 410, "y0": 1010, "x1": 550, "y1": 1060, "cls": "text", "s": 0.80},
            {"x0": 950, "y0": 1540, "x1": 1120, "y1": 1600, "cls": "figure_title", "s": 0.88},
        ]
        # 宽行跨过小 text 框（IoA<0.5），但大部分落在 image 内（IoA>=0.5）
        L_wide = {"x0": 420, "y0": 1010, "x1": 1550, "y1": 1060, "t": "槽位数 1 2 3 4"}
        # 完全在小框内时选最小面积子框（text）
        L_small = {"x0": 420, "y0": 1015, "x1": 540, "y1": 1055, "t": "小字"}
        # 高度超出 figure_title 一点（IoA<0.5），兜底靠中心点 + pad=8 命中 figure_title
        L_pad = {"x0": 960, "y0": 1532, "x1": 1110, "y1": 1660, "t": "图1.1"}
        run_layout.tag_lines([L_wide, L_small, L_pad], regions, pad=8)
        self.assertEqual(L_wide["region"], "image")
        self.assertEqual(L_small["region"], "text")
        self.assertEqual(L_pad["region"], "figure_title")


class TestRegionBoxesFrontFilter(unittest.TestCase):
    def test_large_box_dropped_only_on_front_pages(self):
        big_reg = [{"x0": 10, "y0": 10, "x1": 2070, "y1": 3300, "cls": "image", "s": 0.95}]
        front = synth_page(0, [], regions=big_reg)
        front2 = synth_page(1, [], regions=big_reg)
        body = synth_page(2, [], regions=big_reg)
        self.assertEqual(layout.find_figures(front), [])
        self.assertEqual(layout.find_figures(front2), [])
        boxes = layout.find_figures(body)
        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0], layout.plate_bbox(body))


class TestMergeFigureBoxes(unittest.TestCase):
    def test_composite_figure_merges_and_absorbs_vision_footnote(self):
        # 模拟 p-199 图8.11（7 块子图 + 3 个 vision_footnote + 未归属子标签行）以及图8.12
        from PIL import Image
        import shutil
        imgs = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, imgs, True)
        Image.new("RGB", (2090, 3311), "white").save(os.path.join(imgs, "p-003.png"))

        regs = [
            {"x0": 328, "y0": 620, "x1": 631, "y1": 780, "cls": "image", "s": 0.86},
            {"x0": 693, "y0": 620, "x1": 1001, "y1": 778, "cls": "image", "s": 0.84},
            {"x0": 1059, "y0": 619, "x1": 1366, "y1": 783, "cls": "image", "s": 0.90},
            {"x0": 1425, "y0": 617, "x1": 1735, "y1": 784, "cls": "image", "s": 0.88},
            {"x0": 414, "y0": 802, "x1": 547, "y1": 857, "cls": "vision_footnote", "s": 0.75},
            {"x0": 742, "y0": 803, "x1": 953, "y1": 860, "cls": "vision_footnote", "s": 0.76},
            {"x0": 1508, "y0": 807, "x1": 1643, "y1": 861, "cls": "vision_footnote", "s": 0.63},
            {"x0": 369, "y0": 936, "x1": 587, "y1": 1048, "cls": "image", "s": 0.82},
            {"x0": 714, "y0": 925, "x1": 1001, "y1": 1073, "cls": "image", "s": 0.86},
            {"x0": 1126, "y0": 946, "x1": 1342, "y1": 1059, "cls": "image", "s": 0.82},
            {"x0": 969, "y0": 1134, "x1": 1127, "y1": 1194, "cls": "figure_title", "s": 0.87},
            {"x0": 269, "y0": 1278, "x1": 1829, "y1": 1924, "cls": "text", "s": 0.96},
            {"x0": 771, "y0": 1982, "x1": 1285, "y1": 2210, "cls": "image", "s": 0.90},
            {"x0": 968, "y0": 2235, "x1": 1131, "y1": 2295, "cls": "figure_title", "s": 0.81},
        ]
        lines = [
            (281, 509, 1386, 574, "考虑下图8.11所示的表面，以及它们的象征表象：", 0.96, "text"),
            (742, 804, 947, 871, "莫比斯带", 0.75, "vision_footnote"),
            (422, 812, 1631, 851, "简易带 莫比乌斯带 圆环面 交叉帽", 0.85, "unassigned"),
            (979, 1139, 1118, 1201, "图8.11", 0.85, "figure_title"),
            (982, 1139, 1115, 1190, "图 8.11", 0.82, "figure_title"),
            (386, 1282, 1812, 1347, "所有这些表面，除了交叉帽之外，都可以用精确的视觉表象来表示。", 0.96, "text"),
            (976, 2237, 1123, 2303, "图8.12", 0.84, "figure_title"),
            (281, 2380, 1780, 2445, "从这个意义上说，交叉帽是不可能的。", 0.96, "text"),
        ]
        p = synth_page(0, lines, regions=regs, w=2090, h=3311)
        merged = layout._merge_figure_boxes(p, layout.find_figures(p), bh=65.0)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0], (328.0, 617.0, 1735.0, 1073.0))
        self.assertEqual(merged[1], (771.0, 1982.0, 1285.0, 2210.0))

        # extract_figures 与 _merge_figure_boxes 一致
        ef = layout.extract_figures([p], bh=65.0)
        self.assertEqual(len(ef), 2)
        self.assertEqual(ef[0]["bbox"], merged[0])

        # 被吸收的 vision_footnote 不得进入 extract_notes
        self.assertEqual(layout.extract_notes([p], bh=65.0), {})

        # 完整 build：图8.11 合并为 1 张图，莫比斯带与子标签不进正文，图8.11 不重复不粘连
        Image.new("RGB", (2090, 3311), "white").save(os.path.join(imgs, "p-001.png"))
        d, md, rep, _out = _run_layout_build([p], pages_dir=imgs)
        self.addCleanup(shutil.rmtree, d, True)
        self.assertEqual(rep["regions"]["figures"], 2)
        self.assertEqual(rep["notes"]["total"], 0)
        self.assertNotIn("莫比斯带", md)
        self.assertNotIn("简易带 莫比乌斯带", md)
        self.assertIn("![图8.11](images/fig-p001-1.png)", md)
        self.assertIn("![图8.12](images/fig-p001-2.png)", md)
        self.assertEqual(md.count("![图8.11]"), 1)
        self.assertNotIn("\n图8.11\n", md)
        self.assertNotIn("图 8.11", md)

    def test_intervening_text_or_title_prevents_merge_and_real_vf_kept(self):
        # 1) 间隔 figure_title 时，上下两排子图不能合并（模拟 p-059 图2.2 vs 图2.3）
        # 2) 下面真实脚注（在 figure_title 之下或含脚注编号）不被吸收
        regs = [
            {"x0": 627, "y0": 2000, "x1": 962, "y1": 2170, "cls": "image", "s": 0.9},
            {"x0": 1063, "y0": 2000, "x1": 1393, "y1": 2170, "cls": "image", "s": 0.9},
            {"x0": 952, "y0": 2200, "x1": 1076, "y1": 2250, "cls": "figure_title", "s": 0.85},
            {"x0": 618, "y0": 2280, "x1": 943, "y1": 2450, "cls": "image", "s": 0.9},
            {"x0": 1062, "y0": 2280, "x1": 1389, "y1": 2450, "cls": "image", "s": 0.9},
            {"x0": 952, "y0": 2470, "x1": 1074, "y1": 2520, "cls": "figure_title", "s": 0.85},
            {"x0": 260, "y0": 2900, "x1": 1800, "y1": 3000, "cls": "vision_footnote", "s": 0.88},
        ]
        lines = [
            (956, 2202, 1068, 2250, "图2.2", 0.85, "figure_title"),
            (956, 2472, 1068, 2520, "图2.3", 0.85, "figure_title"),
            (270, 2910, 1780, 2980, "①这是一条位于页面底部的真实脚注，必须保留。", 0.9, "vision_footnote"),
        ]
        p = synth_page(2, lines, regions=regs)
        merged = layout._merge_figure_boxes(p, layout.find_figures(p), bh=65.0)
        self.assertEqual(len(merged), 2)
        notes = layout.extract_notes([p], bh=65.0)
        self.assertEqual(len(notes.get(2, [])), 1)
        self.assertIn("真实脚注", notes[2][0]["text"])

    def test_immediately_below_vision_footnote_absorbed_above_title(self):
        regs = [
            {"x0": 500, "y0": 800, "x1": 1500, "y1": 1100, "cls": "image", "s": 0.9},
            {"x0": 600, "y0": 1120, "x1": 1400, "y1": 1170, "cls": "vision_footnote", "s": 0.8},
            {"x0": 950, "y0": 1220, "x1": 1100, "y1": 1275, "cls": "figure_title", "s": 0.85},
        ]
        lines = [
            (605, 1122, 1390, 1168, "左图 右图", 0.8, "vision_footnote"),
            (955, 1222, 1095, 1272, "图3.1", 0.85, "figure_title"),
        ]
        p = synth_page(2, lines, regions=regs)
        merged = layout._merge_figure_boxes(p, layout.find_figures(p), bh=65.0)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0], (500.0, 800.0, 1500.0, 1170.0))
        self.assertEqual(layout.extract_notes([p], bh=65.0), {})


class TestCaptionsAndTables(unittest.TestCase):
    def test_table_union_bbox_naming_isolation_and_caption_dedup(self):
        from PIL import Image
        import shutil
        imgs = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, imgs, True)
        Image.new("RGB", (2082, 3309), "white").save(os.path.join(imgs, "p-003.png"))

        # 同页有一张图 + 一张错位表格（带完整外框 REG table）+ 重复图注/表注
        regs = [
            {"x0": 800, "y0": 500, "x1": 1200, "y1": 800, "cls": "image", "s": 0.92},
            {"x0": 950, "y0": 830, "x1": 1100, "y1": 890, "cls": "figure_title", "s": 0.85},
            {"x0": 970, "y0": 1900, "x1": 1110, "y1": 1960, "cls": "figure_title", "s": 0.85},
            {"x0": 425, "y0": 2000, "x1": 1633, "y1": 2350, "cls": "table", "s": 0.94},
        ]
        lines = [
            (280, 380, 1800, 440, "正文第一段讨论图1.1之前的内容，长度足够。", 0.96, "text"),
            (955, 832, 1095, 888, "图 1.1", 0.84, "figure_title"),
            (952, 830, 1092, 886, "图1.1", 0.86, "figure_title"),
            (280, 1000, 1800, 1060, "图4.6）。在某种意义上，这是一段以图号开头的长正文句子。", 0.96, "text"),
            (972, 1900, 1108, 1958, "表1,2", 0.82, "figure_title"),
            (970, 1900, 1106, 1958, "表1.2", 0.86, "figure_title"),
            (567, 2040, 1517, 2090, "自我话语 大他者话语", 0.92, "table"),
            (585, 2130, 1347, 2180, "意识的 无意识的", 0.92, "table"),
            (585, 2220, 1323, 2270, "有意的 无意的", 0.92, "table"),
            (280, 2450, 1800, 2510, "表格后面的正文内容，不许和表注粘在一起。", 0.96, "text"),
        ]
        p0 = synth_page(0, [(280, 380, 1800, 440, "前页正文内容一，确保后续页为正文页。", 0.96, "text")], w=2082, h=3309)
        p1 = synth_page(1, [(280, 380, 1800, 440, "前页正文内容二，确保后续页为正文页。", 0.96, "text")], w=2082, h=3309)
        p = synth_page(2, lines, regions=regs, w=2082, h=3309)
        d, md, rep, out = _run_layout_build([p0, p1, p], pages_dir=imgs)
        self.addCleanup(shutil.rmtree, d, True)

        self.assertTrue(os.path.exists(os.path.join(out, "images", "fig-p003-1.png")))
        self.assertTrue(os.path.exists(os.path.join(out, "images", "tbl-p003-1.png")))
        # 表格裁剪尺寸必须覆盖完整 REG table bbox (425..1633 x 2000..2350) + CROP_PAD
        with Image.open(os.path.join(out, "images", "tbl-p003-1.png")) as tim:
            self.assertEqual(tim.size[0], (1633 - 425) + 2 * layout.CROP_PAD_X)
            self.assertEqual(tim.size[1], (2350 - 2000) + 2 * layout.CROP_PAD_Y)

        self.assertIn("![图1.1](images/fig-p003-1.png)", md)
        self.assertIn("![表1.2](images/tbl-p003-1.png)", md)
        self.assertNotIn("表1,2", md)
        self.assertNotIn("图 1.1", md)
        self.assertIn("图4.6）。在某种意义上", md, "正文里以图号开头的长句不得被误当图注吞掉")

        items = rep["regions"]["items"]
        self.assertEqual([it["kind"] for it in items], ["fig", "tbl_img"])
        self.assertEqual(items[0]["name"], "fig-p003-1.png")
        self.assertEqual(items[0]["caption"], "图1.1")
        self.assertEqual(items[0]["page"], 3)
        self.assertEqual(items[1]["name"], "tbl-p003-1.png")
        self.assertEqual(items[1]["caption"], "表1.2")
        self.assertEqual(items[1]["bbox"], [425.0, 2000.0, 1633.0, 2350.0])

    def test_clean_table_stays_tbl_text_in_items(self):
        import shutil
        regs = [{"x0": 250, "y0": 1850, "x1": 2200, "y1": 2260, "cls": "table", "s": 0.9}]
        lines = [(300, 400, 2100, 480, "上表说明如下，这是一段足够长的正文。", 0.98, "text")]
        for i, t in enumerate(["朝代", "武则天延载元年", "玄宗开元二十四年"]):
            lines.append((300, 1900 + i * 80, 800, 1960 + i * 80, t, 0.95, "table"))
        for i, t in enumerate(["官署", "祠部", "鸿胪寺"]):
            lines.append((1100, 1900 + i * 80, 1500, 1960 + i * 80, t, 0.95, "table"))
        p0 = synth_page(0, [(300, 400, 2100, 480, "前页正文一，避免首页规则影响。", 0.98, "text")], w=2480, h=3508)
        p1 = synth_page(1, [(300, 400, 2100, 480, "前页正文二，避免首页规则影响。", 0.98, "text")], w=2480, h=3508)
        p = synth_page(2, lines, regions=regs, w=2480, h=3508)
        d, md, rep, _out = _run_layout_build([p0, p1, p])
        self.addCleanup(shutil.rmtree, d, True)
        self.assertEqual(rep["regions"]["tables"], 1)
        self.assertIn("```table", md)
        self.assertEqual(len(rep["regions"]["items"]), 1)
        self.assertEqual(rep["regions"]["items"][0]["kind"], "tbl_text")
        self.assertEqual(rep["regions"]["items"][0]["page"], 3)

    def test_sublabel_in_caption_gap_and_unbound_title_no_crosspage_glue(self):
        import shutil
        from PIL import Image
        imgs = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, imgs, True)
        Image.new("RGB", (2080, 3310), "white").save(os.path.join(imgs, "p-003.png"))
        p0 = synth_page(0, [(280, 400, 1800, 465, "前页一正文内容，用于形成合理行高基准。", 0.96, "text")])
        p1 = synth_page(1, [(280, 400, 1800, 465, "前页二正文内容，用于形成合理行高基准。", 0.96, "text")])
        # p2: 模拟 p-088 图4.4 与图框间夹着短子标签「思考」，且下页接着「45 这个图式...」
        p2 = synth_page(2, [
            (280, 400, 1800, 465, "前面是正文说明内容，长度足够正常。", 0.96, "text"),
            (1291, 2925, 1370, 2965, "思考", 0.85, "unassigned"),
            (981, 2974, 1122, 3035, "图4.4", 0.85, "figure_title"),
        ], regions=[
            {"x0": 337, "y0": 2238, "x1": 1605, "y1": 2882, "cls": "image", "s": 0.92},
            {"x0": 981, "y0": 2974, "x1": 1122, "y1": 3035, "cls": "figure_title", "s": 0.85},
        ])
        # p3: 无图框的 figure_title「图10.1」在页末，不得与 p4 正文跨页粘连
        p3 = synth_page(3, [
            (280, 400, 1800, 465, "45 这个图式将在下一章继续展开讨论。", 0.96, "text"),
            (940, 2985, 1087, 3045, "图10.1", 0.85, "figure_title"),
        ], regions=[
            {"x0": 934, "y0": 2985, "x1": 1092, "y1": 3041, "cls": "figure_title", "s": 0.85},
        ])
        p4 = synth_page(4, [
            (280, 400, 1800, 465, "1973.11.13）。这是下一页顶格续行。", 0.96, "text"),
        ])
        d, md, rep, _out = _run_layout_build([p0, p1, p2, p3, p4], pages_dir=imgs)
        self.addCleanup(shutil.rmtree, d, True)
        self.assertIn("![图4.4](images/fig-p003-1.png)", md)
        self.assertNotIn("图4.445", md)
        self.assertNotIn("思考45", md)
        self.assertNotIn("图10.11973", md)
        self.assertIn("图10.1\n\n1973.11.13）。", md)


class TestEpubDiagramsAndTables(unittest.TestCase):
    def test_captioned_and_uncaptioned_figures_and_html_tables(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "images"))
            Image.new("RGB", (40, 30), "white").save(os.path.join(d, "images", "fig-p001-1.png"))
            Image.new("RGB", (40, 30), "white").save(os.path.join(d, "images", "fig-p001-2.png"))
            B3 = "```"
            md = "\n".join([
                "# 第一章", "",
                '![图1.1 "双引号"测试](images/fig-p001-1.png)', "",
                "![](images/fig-p001-2.png)", "",
                B3 + "table",
                "表头一　表头二",
                "内容甲　内容乙",
                "内容丙　内容丁",
                B3, "",
                B3 + "table",
                "单列或空行表",
                "第一行　第二列",
                "",
                "第三行　第四列",
                B3, "",
            ])
            out = os.path.join(d, "t.epub")
            epub3.build(md, out, title="t", base_dir=d)
            self.assertEqual(epub3.validate(out), 0)
            with zipfile.ZipFile(out) as z:
                x = z.read("c001.xhtml").decode("utf-8")
                css = z.read("style.css").decode("utf-8")
            ET.fromstring(x.encode("utf-8"))
            self.assertIn('<figure class="book-figure"><img src="images/fig-p001-1.png" '
                          'alt="图1.1 &quot;双引号&quot;测试"/><figcaption>图1.1 "双引号"测试</figcaption></figure>', x)
            self.assertIn('<figure><img src="images/fig-p001-2.png" alt="插图"/></figure>', x)
            self.assertIn('<div class="table-wrap"><table class="book-table">', x)
            self.assertIn("<thead><tr><th>表头一</th><th>表头二</th></tr></thead>", x)
            self.assertIn("<tbody><tr><td>内容甲</td><td>内容乙</td></tr>"
                          "<tr><td>内容丙</td><td>内容丁</td></tr></tbody>", x)
            self.assertIn('<pre class="table-block">', x)
            for cls_name in (".book-figure", "figcaption", ".table-wrap", ".book-table"):
                self.assertIn(cls_name, css)
                self.assertIn(cls_name, epub3.DEFAULT_CSS)

        css_path = os.path.join(ROOT, "assets", "style.css")
        with open(css_path, encoding="utf-8") as f:
            asset_css = f.read()
        for cls_name in (".book-figure", "figcaption", ".table-wrap", ".book-table"):
            self.assertIn(cls_name, asset_css)


if __name__ == "__main__":
    unittest.main(verbosity=2)
