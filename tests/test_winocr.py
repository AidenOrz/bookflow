"""Windows 原生 WinRT OCR（run_ocr2 --engine winocr）单测与真机冒烟测试。"""
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import pagedoc      # noqa: E402
import run_ocr2     # noqa: E402
from tests._tiers import slow  # noqa: E402


def _write_png(path, w=60, h=40):
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xff" * w for _ in range(h))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class TestWinOcrUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix=".tmp-winocr-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_winocr_lang_mapping(self):
        self.assertEqual(run_ocr2.winocr_lang(""), "zh-Hans-CN")
        self.assertEqual(run_ocr2.winocr_lang("chi_sim"), "zh-Hans-CN")
        self.assertEqual(run_ocr2.winocr_lang("chi_sim+eng"), "zh-Hans-CN")
        self.assertEqual(run_ocr2.winocr_lang("chi_tra"), "zh-Hant-TW")
        self.assertEqual(run_ocr2.winocr_lang("eng"), "en-US")
        self.assertEqual(run_ocr2.winocr_lang("fr-FR"), "fr-FR")

    def test_parse_winocr_lines_joins_han_and_keeps_latin_spaces(self):
        raw = [
            {"words": [
                {"t": "第", "x0": 400, "y0": 200, "x1": 420, "y1": 230},
                {"t": "二", "x0": 425, "y0": 200, "x1": 445, "y1": 230},
                {"t": "栏", "x0": 450, "y0": 200, "x1": 470, "y1": 230},
            ]},
            {"words": [
                {"t": "拉", "x0": 50, "y0": 202, "x1": 70, "y1": 232},
                {"t": "康", "x0": 72, "y0": 202, "x1": 92, "y1": 232},
                {"t": "：", "x0": 94, "y0": 202, "x1": 102, "y1": 232},
                {"t": "（一）", "x0": 105, "y0": 202, "x1": 140, "y1": 232},
                {"t": "Lacan", "x0": 150, "y0": 202, "x1": 220, "y1": 232},
                {"t": "theory", "x0": 230, "y0": 202, "x1": 310, "y1": 232},
                {"t": "。", "x0": 312, "y0": 202, "x1": 320, "y1": 232},
                {"t": "”", "x0": 321, "y0": 202, "x1": 330, "y1": 232},
            ]},
        ]
        lines = run_ocr2.parse_winocr_lines(raw)
        self.assertEqual(len(lines), 2)
        # 同一 10px y 带内按 x0 升序：左栏先于右栏
        self.assertEqual(lines[0]["t"], "拉康：（一） Lacan theory。”")
        self.assertEqual(lines[0]["s"], run_ocr2.WINOCR_DEFAULT_CONF)
        self.assertEqual((lines[0]["x0"], lines[0]["y0"], lines[0]["x1"], lines[0]["y1"]),
                         (50.0, 202.0, 330.0, 232.0))
        self.assertEqual(lines[1]["t"], "第二栏")

    def test_select_engine_routing(self):
        self.assertEqual(run_ocr2.select_engine("winocr", "chi_sim"), "winocr")
        self.assertEqual(run_ocr2.select_engine("tesseract", "chi_sim"), "tesseract")
        # 显式传入 tessdata / exe 时，auto 优先走 tesseract 兼容老用法
        self.assertEqual(run_ocr2.select_engine("auto", "chi_sim", "", "/td"), "tesseract")
        self.assertEqual(run_ocr2.select_engine("auto", "chi_sim", "/exe", ""), "tesseract")
        with mock.patch.object(os, "name", "nt"), \
                mock.patch.object(run_ocr2, "winocr_available_languages", return_value=["zh-Hans-CN"]):
            self.assertEqual(run_ocr2.select_engine("auto", "chi_sim"), "winocr")
        with mock.patch.object(os, "name", "nt"), \
                mock.patch.object(run_ocr2, "winocr_available_languages", return_value=["en-US"]):
            self.assertEqual(run_ocr2.select_engine("auto", "chi_sim"), "tesseract")

    def test_run_winocr_batch_stamps_pagedoc_and_summary(self):
        src = os.path.join(self.tmp, "pages")
        dst = os.path.join(self.tmp, "ocr_win")
        _write_png(os.path.join(src, "p-001.png"), 800, 1200)
        _write_png(os.path.join(src, "p-002.png"), 800, 1200)

        def fake_winocr(lang_tag, png_path, timeout=0):
            if png_path.endswith("p-002.png"):
                return {"w": 800, "h": 1200, "lines": []}
            return {
                "w": 800, "h": 1200,
                "lines": [{"words": [
                    {"t": "测", "x0": 10, "y0": 20, "x1": 30, "y1": 40},
                    {"t": "试", "x0": 32, "y0": 20, "x1": 52, "y1": 40},
                ]}],
            }

        args = run_ocr2.parse_args(["--src", src, "--dst", dst, "--engine", "winocr", "--procs", "1"])
        buf = io.StringIO()
        with mock.patch.object(os, "name", "nt"), \
                mock.patch.object(run_ocr2, "winocr_available_languages", return_value=["zh-Hans-CN"]), \
                mock.patch.object(run_ocr2, "winocr_version", return_value="10.0.26100"), \
                mock.patch.object(run_ocr2, "_run_winocr", side_effect=fake_winocr), \
                redirect_stdout(buf):
            rc = run_ocr2.run(args)
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn('"engine": "winocr"', out)
        self.assertIn('"ok": 2', out)

        d1 = pagedoc.read(os.path.join(dst, "p-001.png.json"))
        self.assertEqual(pagedoc.check(d1), [])
        self.assertEqual(d1["producer"]["name"], "winocr")
        self.assertEqual(d1["engine"]["lang"], "zh-Hans-CN")
        self.assertEqual(d1["lines"][0]["t"], "测试")

        d2 = pagedoc.read(os.path.join(dst, "p-002.png.json"))
        self.assertEqual(d2["lines"], [], "空白页也必须写出空 JSON 保持页数守恒")


@slow("winocr")
class TestWinOcrRealWindows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix=".tmp-winocr-real-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_real_winrt_ocr_smoke(self):
        if os.name != "nt":
            self.skipTest("仅支持 Windows")
        langs = run_ocr2.winocr_available_languages()
        if not any(x.lower().startswith("zh-hans") for x in langs):
            self.skipTest("本机未安装简体中文 WinRT OCR 语言包")

        src = os.path.join(self.tmp, "pages")
        dst = os.path.join(self.tmp, "ocr_win")
        os.makedirs(src, exist_ok=True)
        lacan_p33 = os.path.join(ROOT, "runs", "lacan", "work", "pages", "p-033.png")
        if os.path.isfile(lacan_p33):
            shutil.copy2(lacan_p33, os.path.join(src, "p-001.png"))
        else:
            from PIL import Image, ImageDraw, ImageFont
            im = Image.new("L", (900, 300), 255)
            draw = ImageDraw.Draw(im)
            font_path = r"C:\Windows\Fonts\msyh.ttc"
            font = ImageFont.truetype(font_path, 42) if os.path.isfile(font_path) else ImageFont.load_default()
            draw.text((60, 100), "拉康式主体与语言结构", fill=0, font=font)
            im.save(os.path.join(src, "p-001.png"))

        args = run_ocr2.parse_args(["--src", src, "--dst", dst, "--engine", "winocr", "--procs", "1"])
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = run_ocr2.run(args)
        self.assertEqual(rc, 0, buf.getvalue())
        doc = pagedoc.read(os.path.join(dst, "p-001.png.json"))
        self.assertEqual(doc["producer"]["name"], "winocr")
        self.assertGreater(len(doc["lines"]), 0)
        joined = "".join(L["t"] for L in doc["lines"])
        self.assertIn("拉康", joined)


if __name__ == "__main__":
    unittest.main()
