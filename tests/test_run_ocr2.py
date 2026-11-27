r"""run_ocr2.py（Tesseract 第二版 OCR）的回归测试。

**为什么不跑真 tesseract**：单页实测约 1 秒，几十个用例串起来就是几分钟；而且
依赖本机装了 tesseract、chi_sim.traineddata 放在 E:\ocr-venv\tessdata——换台机器
就全红。所以把「执行 tesseract」这一步单独拆成 _run_tesseract()，测试用
mock 换掉它、返回**手写 TSV**，逐条断言聚合与批处理逻辑。

每个用例的 docstring 都写明它防的是哪个真实问题（不是「测了什么」）。
"""

import io
import os
import struct
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import pagedoc      # noqa: E402
import run_ocr2     # noqa: E402

VERSION = "5.4.0.20240606"

# ---------------------------------------------------------------------------
# 造数据的小工具
# ---------------------------------------------------------------------------

HDR = "\t".join(["level", "page_num", "block_num", "par_num", "line_num",
                 "word_num", "left", "top", "width", "height", "conf", "text"])


def tsv(*rows):
    """拼一份 TSV：首行是表头，与 tesseract 的 tsv 配置真实输出一致。"""
    return "\n".join([HDR] + list(rows)) + "\n"


def word(block, line, idx, left, top, w, h, conf, text):
    """一个 level=5（词级）的 TSV 行。par_num 固定 1：分组键里它是变量之一。"""
    return "\t".join(["5", "1", str(block), "1", str(line), str(idx),
                      str(left), str(top), str(w), str(h), str(conf), text])


def aggregate(block, line):
    """汇总行的样子（level=4）：必须被跳过，否则会把整行重复算一遍。"""
    return "\t".join(["4", "1", str(block), "1", str(line), "0",
                      "0", "0", "10", "10", "-1", ""])


def write_png(path, w=40, h=30):
    """写一张真实可解析的灰度 PNG（只为让 image_size 读到宽高）。"""
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\x00" * w for _ in range(h))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class Base(unittest.TestCase):
    """临时工作目录 + 假 tessdata + 全套 mock 的公共脚手架。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ocr2-test-")
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.src = os.path.join(self.tmp, "pages")
        self.dst = os.path.join(self.tmp, "ocr_tess")
        self.tessdata = os.path.join(self.tmp, "tessdata")
        os.makedirs(self.src)
        os.makedirs(self.tessdata)
        # 真实代码路径（find_tessdata）要看到语言包才放行
        open(os.path.join(self.tessdata, "chi_sim.traineddata"), "wb").close()

    def pages(self, *nos, padding=3):
        """造页图：p-001.png 这样的名字（与 render 阶段的 pdftoppm 命名一致）。"""
        out = []
        for n in nos:
            p = os.path.join(self.src, ("p-%0" + str(padding) + "d.png") % n)
            write_png(p)
            out.append(p)
        return out

    def args(self, *extra):
        argv = ["--src", self.src, "--dst", self.dst, "--procs", "1",
                "--tessdata", self.tessdata, "--lang", "chi_sim", "--psm", "3"]
        return run_ocr2.parse_args(argv + list(extra))

    def run_cli(self, *extra, tsv_of=None):
        """跑 run()，返回 (rc, stdout)；tesseract 由 mock 顶替。"""
        side = tsv_of or (lambda png: tsv(word(1, 1, 1, 10, 20, 5, 5, 90.0, "正文")))
        buf = io.StringIO()
        with mock.patch.object(run_ocr2, "find_exe", lambda e="": r"C:\fake\tesseract.exe"), \
                mock.patch.object(run_ocr2, "tesseract_version", lambda exe: VERSION), \
                mock.patch.object(run_ocr2, "_run_tesseract",
                                  side_effect=lambda *a: side(a[4])), \
                redirect_stdout(buf):
            rc = run_ocr2.run(self.args(*extra))
        return rc, buf.getvalue()

    def read(self, name):
        return pagedoc.read(os.path.join(self.dst, name))


# ---------------------------------------------------------------------------
# TSV → 行
# ---------------------------------------------------------------------------

class TestParseTsv(Base):
    def test_han_no_space_latin_space_mixed_space(self):
        """词间空格按两侧字符定：中文被切成碎词时补空格会把正文撕成「感觉 ， 但」。

        tesseract 实测一页 542 个词级框、平均 1.7 字/词——「感觉」「，」「但」都是
        独立词。若一律补空格，正文变成「感觉 ， 但 同时 又 提供 了 一」；
        若一律不补，英文变成「thecat」。所以必须看边界字符。
        混排那条走的是「边界不是汉字」的分支：「（一）」结尾是右括号、下一个词是
        拉丁，才补空格；而「拉康」+「(Lacan)」边界是汉字，仍不补。
        """
        lines = run_ocr2.parse_tsv_to_lines(tsv(
            word(1, 1, 1, 10, 20, 40, 20, 92.0, "感觉"),
            word(1, 1, 2, 55, 20, 10, 20, 90.0, "，"),
            word(1, 1, 3, 70, 20, 40, 20, 95.0, "但"),
            word(1, 2, 1, 10, 60, 50, 20, 88.0, "the"),
            word(1, 2, 2, 70, 60, 50, 20, 91.0, "cat"),
            word(1, 3, 1, 10, 100, 60, 20, 85.0, "（一）"),
            word(1, 3, 2, 80, 100, 60, 20, 87.0, "A"),
            word(1, 4, 1, 10, 140, 60, 20, 85.0, "拉康"),
            word(1, 4, 2, 80, 140, 90, 20, 89.0, "(Lacan)"),
        ))
        self.assertEqual([L["t"] for L in lines],
                         ["感觉，但", "the cat", "（一） A", "拉康(Lacan)"])

    def test_conf_minus_one_and_blank_and_multi_block(self):
        """conf=-1 / 空文本的词必须跳过，多个 block 的行不能串。

        真实场景：tesseract 对识别不出内容的小框给 conf=-1、text 为空；把它当 0 分
        算进均值会把整行置信度拉低（disagree 那边的阈值判断跟着失真），而空词
        拼进去会多出空格。多 block 是双栏页的常态：两个 block 的 par/line 编号
        都从 1 重来，若分组键漏了 block_num，左右两栏会被拼成同一行。
        """
        lines = run_ocr2.parse_tsv_to_lines(tsv(
            aggregate(1, 1),                             # 汇总行：必须跳过
            word(1, 1, 1, 10, 20, 40, 20, 80.0, "左栏"),
            word(1, 1, 2, 60, 20, 10, 20, -1, "噪声"),   # 无置信度：整词跳过
            word(1, 1, 3, 80, 20, 10, 20, 90.0, "   "),  # 纯空白：跳过
            word(1, 1, 4, 100, 20, 40, 20, 100.0, "甲"),
            word(2, 1, 1, 400, 20, 40, 20, 80.0, "右栏"),
            word(2, 1, 2, 450, 20, 40, 20, 90.0, "乙"),
        ))
        self.assertEqual([L["t"] for L in lines], ["左栏甲", "右栏乙"])
        # 置信度只算留下来的两个词：(80 + 100) / 2 / 100
        self.assertAlmostEqual(lines[0]["s"], 0.9, places=4)
        self.assertAlmostEqual(lines[1]["s"], 0.85, places=4)

    def test_line_bbox_is_group_extent(self):
        """行 bbox 必须是组内最小/最大，不是首词坐标。

        真实问题：行首常是缩进或上标，行末常有标点，首词/末词都不在极值上；
        取首词坐标会让行框缩水，layout 判分栏、居中、缩进全跟着偏。
        这里第二个词最左，第三个词最高且最右，第一个词最低。
        """
        lines = run_ocr2.parse_tsv_to_lines(tsv(
            word(1, 1, 1, 100, 50, 20, 10, 90.0, "甲"),
            word(1, 1, 2, 90, 60, 30, 12, 90.0, "乙"),
            word(1, 1, 3, 300, 45, 10, 10, 90.0, "丙"),
        ))
        self.assertEqual(len(lines), 1)
        L = lines[0]
        self.assertEqual((L["x0"], L["y0"], L["x1"], L["y1"]), (90, 45, 310, 72))

    def test_header_and_short_rows_dropped(self):
        """表头、字段不足的坏行不能当成词——否则第一行正文会变成 level 表头。

        字段不足还可能是 tesseract 把制表符带进了识别文本；这种行整行丢弃，
        比按列错位取字段（把 conf 当文本）安全。
        """
        junk = "\n".join([
            HDR,
            "5\t1\t0",                                        # 字段不足
            "5\t1\t1\t1\t1\t1\t1\t2\t3\t4\tnotanumber\t字",     # conf 不是数
            word(1, 1, 1, 10, 20, 20, 20, 90.0, "正文"),
        ])
        self.assertEqual([L["t"] for L in run_ocr2.parse_tsv_to_lines(junk)], ["正文"])


# ---------------------------------------------------------------------------
# 页级产物
# ---------------------------------------------------------------------------

class TestWritePage(Base):
    def test_output_name_and_stamp(self):
        """文件名必须是源 PNG 的 basename + .json（p-012.png.json），与 run_ocr.py 一致。

        下游（layout / disagree / audit）按「页图名 + .json」对齐两份产物；
        名字差一个字符就整体错位，而且错得很安静（少一页、行数对不上）。
        同时验 producer/engine：没有 engine 参数就分不清这份数据用的是哪个语言包、
        哪种切页模式，交叉比对的可复现性就没了。
        """
        self.pages(12)
        rc, out = self.run_cli()
        self.assertEqual(rc, 0, out)
        out_path = os.path.join(self.dst, "p-012.png.json")
        self.assertTrue(os.path.exists(out_path), os.listdir(self.dst))

        doc = self.read("p-012.png.json")
        self.assertEqual(pagedoc.check(doc), [])
        self.assertEqual(doc["name"], "p-012.png")
        self.assertEqual((doc["w"], doc["h"]), (40, 30))     # 来自 PNG IHDR
        self.assertEqual(doc["schema"], pagedoc.SCHEMA)
        self.assertEqual(doc["producer"]["name"], "tesseract")
        self.assertEqual(doc["producer"]["version"], VERSION)
        self.assertEqual(doc["engine"]["name"], "tesseract")
        self.assertEqual(doc["engine"]["lang"], "chi_sim")
        self.assertEqual(doc["engine"]["psm"], 3)
        self.assertEqual(doc["engine"]["tessdata"], self.tessdata)
        self.assertEqual(doc["lines"][0]["t"], "正文")


# ---------------------------------------------------------------------------
# 批处理语义
# ---------------------------------------------------------------------------

class TestBatch(Base):
    def test_force_reruns_existing_pages(self):
        """不加 --force 跳过已存在的页（续跑不该重跑整本），加了就重做。

        真实问题：换 --lang/--psm 重跑时若被静默跳过，旧产物里记的 engine 参数
        与实际不符，交叉比对就基于错误的参数假设。所以要能跳过，也必须能强重做。
        """
        self.pages(1, 2)
        calls = []

        def fake(exe, tessdata, lang, psm, png, out_base, timeout=0):
            calls.append(os.path.basename(png))
            return tsv(word(1, 1, 1, 10, 20, 5, 5, 90.0, "正文"))

        with mock.patch.object(run_ocr2, "find_exe", lambda e="": "fake"), \
                mock.patch.object(run_ocr2, "tesseract_version", lambda exe: VERSION), \
                mock.patch.object(run_ocr2, "_run_tesseract", side_effect=fake):
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(run_ocr2.run(self.args()), 0)
            self.assertEqual(len(calls), 2, "首轮应处理两页")
            self.assertEqual(buf.getvalue().count("SUMMARY"), 1)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = run_ocr2.run(self.args())
            self.assertEqual(rc, 0)
            self.assertIn("已存在结果，无需处理", buf.getvalue())
            self.assertEqual(len(calls), 2, "无 --force 时不该重跑")

            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(run_ocr2.run(self.args("--force")), 0)
            self.assertEqual(len(calls), 4, "--force 必须重做")
        self.assertEqual(sorted(os.listdir(self.dst)),
                         ["p-001.png.json", "p-002.png.json"])

    def test_single_page_failure_does_not_abort_batch(self):
        """单页失败不许拖垮整批：其余页照样产出，rc 仍为 0（失败比例低时）。

        真实问题：300 页的书里某一页 tesseract 崩了，旧写法一次异常就让整批归零，
        前面 299 页白干。坏页只需要人工补跑一页。
        """
        self.pages(1, 2, 3, 4, 5)

        def fake(exe, tessdata, lang, psm, png, out_base, timeout=0):
            if png.endswith("p-002.png"):
                raise run_ocr2.TesseractError("tesseract 失败（退出码 1）：boom")
            return tsv(word(1, 1, 1, 10, 20, 5, 5, 90.0, "正文"))

        buf = io.StringIO()
        with mock.patch.object(run_ocr2, "find_exe", lambda e="": "fake"), \
                mock.patch.object(run_ocr2, "tesseract_version", lambda exe: VERSION), \
                mock.patch.object(run_ocr2, "_run_tesseract", side_effect=fake), \
                redirect_stdout(buf):
            rc = run_ocr2.run(self.args())
        out = buf.getvalue()
        self.assertEqual(rc, 0, out)
        self.assertEqual(sorted(os.listdir(self.dst)),
                         ["p-001.png.json", "p-003.png.json",
                          "p-004.png.json", "p-005.png.json"])
        self.assertIn("告警", out)
        self.assertIn("p-002.png", out)
        self.assertIn('"ok": 4', out)
        self.assertIn('"failed": 1', out)

    def test_too_many_failures_exits_nonzero(self):
        """>20% 失败或全失败必须非 0 退出——「全失败」绝不能静默变成「成功但没产物」。

        真实问题：上层看退出码决定是否继续。rc=0 + 空目录会让流水线一路跑到出书，
        最后得到一本缺页的书，而日志里只有几百行「跳过」。
        """
        self.pages(1, 2, 3, 4, 5)

        def fail_first_two(exe, tessdata, lang, psm, png, out_base, timeout=0):
            if png.endswith(("p-001.png", "p-002.png")):
                raise run_ocr2.TesseractError("tesseract 失败（退出码 1）：disk full")
            return tsv(word(1, 1, 1, 10, 20, 5, 5, 90.0, "正文"))

        buf = io.StringIO()
        with mock.patch.object(run_ocr2, "find_exe", lambda e="": "fake"), \
                mock.patch.object(run_ocr2, "tesseract_version", lambda exe: VERSION), \
                mock.patch.object(run_ocr2, "_run_tesseract", side_effect=fail_first_two), \
                redirect_stdout(buf):
            with self.assertRaises(SystemExit) as cm:
                run_ocr2.run(self.args())
        self.assertNotEqual(cm.exception.code, 0)
        self.assertIn("页识别失败", str(cm.exception.code))

    def test_all_pages_failed_exits_nonzero(self):
        """一页都没成功 → 退出码非 0（空目录绝不能当成果交给下游）。"""
        self.pages(1, 2)

        def always_fail(*a, **kw):
            raise run_ocr2.TesseractError("tesseract 超时（120 秒）")

        buf = io.StringIO()
        with mock.patch.object(run_ocr2, "find_exe", lambda e="": "fake"), \
                mock.patch.object(run_ocr2, "tesseract_version", lambda exe: VERSION), \
                mock.patch.object(run_ocr2, "_run_tesseract", side_effect=always_fail), \
                redirect_stdout(buf):
            with self.assertRaises(SystemExit) as cm:
                run_ocr2.run(self.args())
        self.assertNotEqual(cm.exception.code, 0)
        self.assertIn("一页都没成功", str(cm.exception.code))
        self.assertEqual(os.listdir(self.dst), [])

    def test_blank_page_keeps_page_parity(self):
        """真正的空白页（只有表头、没有词）要写出空 lines 的 JSON，不能当失败跳过。

        与「写不出 TSV」是两件事：前者是这页真的没字（书名页背面、章节分隔页），
        后者是 tesseract 没跑成。空页若被当成失败跳过，ocr_tess/ 就会比 pages/ 少
        文件——disagree 按文件名对齐两份产物，缺文件的那几页永远得不到交叉验证，
        而日志里只有几行「跳过」看着很正常。页数守恒是硬要求。
        """
        self.pages(1, 2)
        rc, out = self.run_cli(tsv_of=lambda png: tsv())     # 只有表头
        self.assertEqual(rc, 0, out)
        doc = self.read("p-002.png.json")
        self.assertEqual(doc["lines"], [])
        self.assertEqual(doc["producer"]["name"], "tesseract")
        self.assertIn('"ok": 2', out)

    def test_limit_pages_only_processes_prefix(self):
        """--limit-pages N 只处理前 N 页（打样时不该顺手跑完 300 页）。"""
        self.pages(1, 2, 3, 4)
        rc, out = self.run_cli("--limit-pages", "2")
        self.assertEqual(rc, 0, out)
        self.assertEqual(sorted(os.listdir(self.dst)),
                         ["p-001.png.json", "p-002.png.json"])


# ---------------------------------------------------------------------------
# 环境错误必须在启动时就说清（不能逐页失败）
# ---------------------------------------------------------------------------

class TestEnvironmentErrors(Base):
    def test_empty_src_dir_exits(self):
        """源目录没有 PNG → 明确退出并提示先跑 render，而不是「处理 0 页，成功」。"""
        with mock.patch.object(run_ocr2, "find_exe", lambda e="": "fake"), \
                mock.patch.object(run_ocr2, "tesseract_version", lambda exe: VERSION):
            with self.assertRaises(SystemExit) as cm:
                run_ocr2.run(self.args())
        msg = str(cm.exception.code)
        self.assertIn("源目录没有 PNG", msg)
        self.assertIn("render", msg)

    def test_missing_tesseract_exits_with_install_hint(self):
        """找不到 tesseract → 退出并给出安装方式，别让人去看每页的 FileNotFoundError。"""
        with mock.patch.object(run_ocr2, "find_exe", lambda e="": None):
            with self.assertRaises(SystemExit) as cm:
                run_ocr2.run(self.args())
        msg = str(cm.exception.code)
        self.assertIn("tesseract", msg)
        self.assertIn("winget install UB-Mannheim.TesseractOCR", msg)

    def test_missing_language_pack_exits_before_pages(self):
        """找不到 chi_sim 语言包 → 启动就退出，并说清放哪、怎么指 --tessdata。

        真实问题：不预检的话 tesseract 每页都报 Failed loading language 却照样
        退出 0，产出一堆空 JSON——最坏的那种静默出错。
        """
        empty = os.path.join(self.tmp, "empty-tessdata")
        os.makedirs(empty)
        self.pages(1)
        with mock.patch.object(run_ocr2, "find_exe", lambda e="": "fake"), \
                mock.patch.object(run_ocr2, "tesseract_version", lambda exe: VERSION):
            buf = io.StringIO()
            with redirect_stdout(buf):
                with self.assertRaises(SystemExit) as cm:
                    run_ocr2.run(self.args("--tessdata", empty))
        msg = str(cm.exception.code)
        self.assertIn("chi_sim.traineddata", msg)
        self.assertIn("--tessdata", msg)
        self.assertIn(run_ocr2.TESSDATA_WORK, msg)


if __name__ == "__main__":
    unittest.main()
