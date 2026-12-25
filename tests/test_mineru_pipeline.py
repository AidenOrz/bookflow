"""MinerU 离线转换、引擎路由与跨粒度互证。"""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import DEFAULT, patch
import zipfile

from PIL import Image

import apply_decisions
import bookflow as bf
from bookflow_lib import env
import decisions
import disagree
import jsonio
import manifest
import pagedoc
import paths
import run_mineru as mineru
import runs
from webui.crops import crop_png


def block(kind, content, top, bottom):
    return {"type": kind, "content": content, "bbox": [0.1, top, 0.9, bottom]}


def middle(blocks):
    return {"pages": [{"page_idx": 0, "blocks": blocks}],
            "extensions": {"docvortex_layout": {"pages": [{"width_pt": 144, "height_pt": 240}]}}}


class TestMinerU(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = tmp.name
        self.pages = Path(paths.pages_dir(self.work, create=True))
        self.a = bf.build_args(work=self.work, pdf="book.pdf", ocr_engine="auto")

    def page(self, src, producer, texts, regions=None):
        lines = [dict(t=t, x0=50, x1=950, y0=200 + 40*i, y1=240 + 40*i)
                 for i, t in enumerate(texts)]
        d = dict(name="p-001.png", w=1000, h=1000, lines=lines, regions=regions or [])
        dst = paths.ocr_dir(self.work, src, create=True)
        pagedoc.write(os.path.join(dst, "p-001.png.json"), pagedoc.stamp(d, pagedoc.producer(producer)))
        return dst

    def test_convert_blocks(self):
        Image.new("L", (800, 1200)).save(self.pages / "p-01.png")
        entries = [{"type": "text", "content": [{"type": "text", "content": t}]}
                   for t in ("第一章", "…（12）", "第二章 34")]
        foot = "①这是一段长脚注。" * 6
        doc = middle([block("index", entries, .01, .09),
                      block("ref_text", "正文中有好几个句子。" * 4, .1, .4),
                      block("equation", "x=1", .41, .45),
                      block("image_caption", [{"type": "image_body", "content": "忽略"},
                                              {"type": "text", "content": r"<b>图一\*</b>"}], .46, .5),
                      block("page_footnote", foot, .6, .9)])
        d = mineru.convert(doc, self.pages)[1]
        self.assertEqual((d["name"], d["w"], d["h"]), ("p-01.png", 800, 1200))
        self.assertEqual(d["producer"], pagedoc.producer("mineru", "4.4.4"))
        self.assertIs(d["has_confidence"], False)
        self.assertEqual([r["cls"] for r in d["regions"]],
                         ["toc", "text", "display_formula", "figure_title", "footnote"])
        lines = d["lines"]
        self.assertEqual([l["t"] for l in lines[:2]], ["第一章 …（12）", "第二章 34"])
        # M18: para_start 只属于目录条目首行，续行不再打（否则独立页码被拆出行）
        self.assertTrue(lines[0]["para_start"])
        self.assertFalse(lines[1].get("para_start"))
        self.assertEqual(lines[3]["region"], "text")
        self.assertFalse(lines[3].get("para_start"))
        self.assertEqual(lines[-2]["t"], "图一*")
        self.assertEqual([l["t"] for l in lines if l["region"] == "footnote"], [foot])
        self.assertTrue(lines[-1]["para_start"])

    def test_note_marks_stay_with_sentence(self):
        for mark in ("*", "①", "㉟", "²", "】"):
            text = "这里是原文的一句话。" + mark + "这是后面另一个句子。还有末句。"
            parts = mineru.split_lines(text, 4)
            self.assertGreater(len(parts), 1)
            self.assertEqual("".join(parts), text)
            self.assertFalse(any(p.startswith(mark) for p in parts))

    def test_split_lines_keeps_short_unfinished_tail(self):
        """页尾新起句子的前 1~4 个未完结字不得被切成独立短伪行；完结末句照常切分。"""
        for tail in ("就像", "因", "然而", "这是", "达尔"):
            text = "结果在左翼和右翼中，旧秩序的反资本主义要素已经消失。因此他们的话语没有提供什么可以选择的东西。" + tail
            parts = mineru.split_lines(text, 3)
            self.assertEqual("".join(parts), text)
            self.assertNotIn(tail, parts)
            self.assertTrue(parts[-1].endswith(tail))
        # 以句末标点完结的短句照常切出
        text_done = "这是前面比较长的一句完整正文。这是第二句同样完整的正文。好了。"
        parts_done = mineru.split_lines(text_done, 3)
        self.assertEqual("".join(parts_done), text_done)
        self.assertEqual(parts_done[-1], "好了。")
        # 超过 4 字的未完结尾巴照常切出
        text_long = "这是前面比较长的一句完整正文。这是第二句同样完整的正文。然而今天我们"
        parts_long = mineru.split_lines(text_long, 3)
        self.assertEqual("".join(parts_long), text_long)
        self.assertEqual(parts_long[-1], "然而今天我们")

    def test_cli_and_offline(self):
        doc = middle([block("text", "正文", .1, .2)])
        dst = paths.ocr_dir(self.work, "ocr_mineru")
        argv = ["run_mineru.py", "--dst", dst]

        def parse(cmd, check):
            self.assertEqual(cmd[:9], ["kit", "parse", "-p", "1-1", "-f", "middle_json",
                                      "--tier", "standard", "-o"])
            jsonio.write(os.path.join(cmd[9], "book.json"), doc)

        with patch.object(sys, "argv", argv + ["--pdf", "book.pdf", "--limit-pages", "1", "--mineru-kit", "kit"]), \
                patch.object(mineru.subprocess, "run", side_effect=parse) as run, \
                patch.object(mineru, "pdf_page_count", return_value=1):
            mineru.main()
            mineru.main()
            run.assert_called_once()
        out = Path(dst) / "p-001.png.json"
        self.assertEqual((pagedoc.read(out)["w"], pagedoc.read(out)["h"]), (600, 1000))
        src = os.path.join(self.work, "middle_json.json")
        jsonio.write(src, middle([]))
        with patch.object(sys, "argv", argv + ["--from-middle-json", src, "--force"]):
            mineru.main()
        self.assertEqual(pagedoc.read(out)["lines"], [])

    def test_zip_partial_coverage(self):
        doc = middle([])
        doc["pages"].append({"page_idx": 1, "blocks": [block("text", "第二页", .1, .2)]})
        doc["extensions"]["docvortex_layout"]["pages"].append({"width_pt": 144, "height_pt": 240})
        src = os.path.join(self.work, "book.zip")
        with zipfile.ZipFile(src, "w") as z:
            z.writestr("middle_json.json", json.dumps(doc))
        dst = self.page("ocr_mineru", "mineru", [])
        # pages/ 有 2 张图而 zip 只有 1 页有效输出（p-001 为空 blocks 但有 page_idx=0，如果删除第 0 页则缺页）
        doc_half = {"pages": [{"page_idx": 1, "blocks": [block("text", "第二页", .1, .2)]}],
                    "extensions": {"docvortex_layout": {"pages": [{}, {"width_pt": 144, "height_pt": 240}]}}}
        half_zip = os.path.join(self.work, "half.zip")
        with zipfile.ZipFile(half_zip, "w") as z:
            z.writestr("middle_json.json", json.dumps(doc_half))
        Image.new("L", (100, 100)).save(self.pages / "p-001.png")
        Image.new("L", (100, 100)).save(self.pages / "p-002.png")
        with patch.object(sys, "argv", ["run_mineru.py", "--from-middle-json", half_zip,
                                        "--pages", str(self.pages), "--dst", dst, "--force"]):
            with self.assertRaisesRegex(SystemExit, "缺页"):
                mineru.main()
        # 页数齐全时正常落地（即使不传 --pages）
        with patch.object(sys, "argv", ["run_mineru.py", "--from-middle-json", src, "--dst", dst, "--force"]):
            mineru.main()
        self.assertEqual(pagedoc.read(Path(dst) / "p-002.png.json")["lines"][0]["t"], "第二页")

    def test_offline_page_count_rejects_truncated_and_warns_when_unknown(self):
        """M9：want 必须有「真实全书页数」来源；拿不到时必须明确告警而不是静默当全本。"""
        dst = paths.ocr_dir(self.work, "ocr_mineru")
        doc = {"metadata": {"producer": {"name": "mineru", "version": "4.4.4"},
                            "document": {"page_count": 4, "page_count_kind": "physical"}},
               "extensions": {"docvortex_layout": {"pages": [
                   {"page_idx": i, "width_pt": 144, "height_pt": 240} for i in range(4)]}},
               "pages": [{"page_idx": i, "blocks": [block("text", "第%d页" % (i + 1), .1, .2)]}
                         for i in range(2)]}
        src = os.path.join(self.work, "full4.json")
        jsonio.write(src, doc)
        # 不传 --pages：靠 metadata.document.page_count=4 发现只产出 2 页
        with patch.object(sys, "argv", ["run_mineru.py", "--from-middle-json", src,
                                        "--dst", dst, "--force"]):
            with self.assertRaisesRegex(SystemExit, "缺页"):
                mineru.main()

        # --limit-pages 只转前 N 页：按全本页数截断 want，不能误判缺页
        with patch.object(sys, "argv", ["run_mineru.py", "--from-middle-json", src,
                                        "--dst", dst, "--force", "--limit-pages", "2"]):
            mineru.main()

        # 全本页数与页图 4 对 4 -> 正常
        doc["pages"].extend({"page_idx": i, "blocks": [block("text", "第%d页" % (i + 1), .1, .2)]}
                            for i in (2, 3))
        jsonio.write(src, doc)
        for i in range(1, 5):
            Image.new("L", (100, 100)).save(self.pages / ("p-%03d.png" % i))
        with patch.object(sys, "argv", ["run_mineru.py", "--from-middle-json", src,
                                        "--pages", str(self.pages), "--dst", dst, "--force"]):
            mineru.main()

        # 退化边界：metadata 没有 page_count、也没有 pages/，必须打印「无法校验是否全本」
        bare = {"is_full_document": False,
                "pages": [{"page_idx": i, "blocks": [block("text", "第%d页" % (i + 1), .1, .2)]}
                          for i in range(2)],
                "extensions": {"docvortex_layout": {"pages": [
                    {"page_idx": i, "width_pt": 144, "height_pt": 240} for i in range(2)]}}}
        bare_src = os.path.join(self.work, "bare.json")
        jsonio.write(bare_src, bare)
        import contextlib
        buf = io.StringIO()
        with patch.object(sys, "argv", ["run_mineru.py", "--from-middle-json", bare_src,
                                        "--dst", dst, "--force"]), contextlib.redirect_stdout(buf):
            mineru.main()
        self.assertIn("无法校验是否全本", buf.getvalue())

    def test_toc_para_start_only_first_row(self):
        """M18：toc 块只有首条伪行带 para_start，不篡改坐标，且紧凑目录仍逐条保留印刷页码。"""
        import layout
        entries = [{"type": "text", "content": [{"type": "text", "content": t}]}
                   for t in ("第一章 起源 …… 1", "第二章 发展 …… 12", "第三章 结论 …… 25")]
        doc = middle([block("index", entries, .01, .09)])
        d = mineru.convert(doc)[1]
        toc = [L for L in d["lines"] if L["region"] == "toc"]
        self.assertEqual(len(toc), 3)
        self.assertTrue(toc[0]["para_start"])
        self.assertFalse(any(L.get("para_start") for L in toc[1:]))
        # 坐标保持在原始区块高度内，单调递增且不越底
        self.assertTrue(all(toc[i]["y0"] < toc[i + 1]["y0"] for i in range(len(toc) - 1)))
        self.assertLessEqual(toc[-1]["y1"], d["h"])
        # 即使行距远小于 0.6*bh（模拟 hegel 紧凑目录），parse_toc 仍按同块逐条切出页码
        p = dict(d, idx=0)
        parsed = layout.parse_toc([p], {0: toc}, 40.0, 200.0, {0})
        self.assertEqual([(e["title"], e["page"]) for e in parsed],
                         [("第一章 起源", 1), ("第二章 发展", 12), ("第三章 结论", 25)])

    def test_crop_source_order_and_failure_trace(self):
        """M7：兜底顺序来自 textlayer_ops；ocr_dir 抛异常必须留痕。"""
        from bookflow_lib import textlayer_ops as tlo
        Image.new("RGB", (1000, 1000), "white").save(self.pages / "p-001.png")
        d = paths.ocr_dir(self.work, "ocr_mineru", create=True)
        pagedoc.write(os.path.join(d, "p-001.png.json"),
                      pagedoc.stamp(dict(name="p-001.png", w=1000, h=1000,
                                         lines=[dict(t="正文", x0=50, x1=950, y0=200, y1=240)],
                                         regions=[]), pagedoc.producer("mineru")))
        manifest.set_params(self.work, ocr_engine="mineru")
        png, why = crop_png(self.work, "p-001.png", 200, context=0)
        self.assertEqual(why, "")
        self.assertIsNotNone(png)

        # 注入选源异常：不能静默成功，why 必须带原因
        import webui.crops as crops_mod
        with patch.object(bf, "ocr_dir", side_effect=RuntimeError("boom")):
            buf = io.StringIO()
            import contextlib
            with contextlib.redirect_stderr(buf):
                png2, why2 = crop_png(self.work, "p-001.png", 200, context=0)
        self.assertIn("选源失败", why2)
        self.assertIn("boom", why2)
        self.assertIn("警告", buf.getvalue())

    def test_crop_reads_manifest_text_layer(self):
        """M7：manifest.params.text_layer=only/off 时 crop 严格与 active_dirs 隔离，不越界兜底。"""
        from bookflow_lib.textlayer_ops import active_dirs
        Image.new("RGB", (1000, 1000), "white").save(self.pages / "p-001.png")
        Image.new("RGB", (1000, 1000), "white").save(self.pages / "p-002.png")
        self.page("ocr_text", "textlayer", ["文字层文本"])
        self.page("ocr_layout", "rapidocr", ["布局版"])
        # ocr_layout 额外有 p-002，ocr_text 没有 p-002
        pagedoc.write(os.path.join(paths.ocr_dir(self.work, "ocr_layout"), "p-002.png.json"),
                      pagedoc.stamp(dict(name="p-002.png", w=1000, h=1000,
                                         lines=[dict(t="仅布局版", x0=50, x1=950, y0=200, y1=240)]),
                                    pagedoc.producer("rapidocr")))
        manifest.set_params(self.work, text_layer="only")
        png, why = crop_png(self.work, "p-001.png", 200, context=0)
        self.assertEqual(why, "")
        self.assertIsNotNone(png)
        with Image.open(io.BytesIO(png)):
            pass
        # only 模式下 ocr_text 缺 p-002：绝不能静默越界去切 ocr_layout 的 p-002
        png_miss, _why_miss = crop_png(self.work, "p-002.png", 200, context=0)
        self.assertIsNone(png_miss)
        # off 模式下只有 ocr_text 有 p-003：绝不能越界去切 ocr_text
        Image.new("RGB", (1000, 1000), "white").save(self.pages / "p-003.png")
        pagedoc.write(os.path.join(paths.ocr_dir(self.work, "ocr_text"), "p-003.png.json"),
                      pagedoc.stamp(dict(name="p-003.png", w=1000, h=1000,
                                         lines=[dict(t="仅文字层", x0=50, x1=950, y0=200, y1=240)]),
                                    pagedoc.producer("textlayer")))
        manifest.set_params(self.work, text_layer="off")
        png_off, _why_off = crop_png(self.work, "p-003.png", 200, context=0)
        self.assertIsNone(png_off)
        manifest.set_params(self.work, text_layer="only")
        from webui.views import _bf_args
        self.assertEqual(active_dirs(_bf_args(self.work)), ("ocr_text",))

    def test_crop_historical_mineru_precision_and_isolation(self):
        """历史 MinerU run 裁图：跨源精确优先 + 防仅靠邻行误截胡 + 不击穿 only/off 隔离。"""
        Image.new("RGB", (1000, 1000), "white").save(self.pages / "p-001.png")
        Image.new("RGB", (1000, 1000), "white").save(self.pages / "p-002.png")
        Image.new("RGB", (1000, 1000), "white").save(self.pages / "p-003.png")
        Image.new("RGB", (1000, 1000), "white").save(self.pages / "p-004.png")

        regions = [dict(x0=50, x1=950, y0=100, y1=340)]
        # p-001：正例 A（guixun 形态）—— manifest 仅记 md_src=ocr_layout、无 ocr_engine，
        # ocr_layout 有邻行 y0=201.3（<=2px），ocr_mineru 有精确行 y0=200.0 + regions。
        # 必须命中 ocr_mineru 并触发 MinerU 块高扩展（256px），不能被 ocr_layout 邻行截胡。
        pagedoc.write(os.path.join(paths.ocr_dir(self.work, "ocr_layout", create=True), "p-001.png.json"),
                      pagedoc.stamp(dict(name="p-001.png", w=1000, h=1000,
                                         lines=[dict(t="邻行", x0=50, x1=950, y0=201.3, y1=241.3)],
                                         regions=[]), pagedoc.producer("pp_doc_layoutv3")))
        self.page("ocr_mineru", "mineru", ["正文"], regions)
        manifest.set_params(self.work, md_src="ocr_layout", text_layer="verify")

        png, why = crop_png(self.work, "p-001.png", 200.0, context=0)
        self.assertEqual(why, "")
        self.assertIsNotNone(png)
        with Image.open(io.BytesIO(png)) as crop:
            self.assertEqual(crop.height, 256, "应命中 ocr_mineru 并触发 MinerU 区域扩展，不应被 ocr_layout 邻行截胡")

        # 陈旧 prefer_src（如旧 decisions.source.a="ocr_fix"）仅有邻行 201.3 时，同样不得截胡 ocr_mineru 的 200.0
        pagedoc.write(os.path.join(paths.ocr_dir(self.work, "ocr_fix", create=True), "p-001.png.json"),
                      pagedoc.stamp(dict(name="p-001.png", w=1000, h=1000,
                                         lines=[dict(t="旧源邻行", x0=50, x1=950, y0=201.3, y1=241.3)],
                                         regions=[]), pagedoc.producer("rapidocr-repair")))
        png_ps, why_ps = crop_png(self.work, "p-001.png", 200.0, context=0, prefer_src="ocr_fix")
        self.assertEqual(why_ps, "")
        with Image.open(io.BytesIO(png_ps)) as crop:
            self.assertEqual(crop.height, 256)

        # ocr_layout 纯 miss（仅有 500.0）时同样应跨源命中 ocr_mineru
        png_miss_lo, why_miss_lo = crop_png(self.work, "p-001.png", 200.0, context=0)
        self.assertEqual(why_miss_lo, "")
        self.assertIsNotNone(png_miss_lo)

        # 正例 B（反向不误伤）：ocr_layout 精确 200.0、ocr_mineru 邻行 201.3 -> 选 ocr_layout（高 56px）
        pagedoc.write(os.path.join(paths.ocr_dir(self.work, "ocr_layout"), "p-002.png.json"),
                      pagedoc.stamp(dict(name="p-002.png", w=1000, h=1000,
                                         lines=[dict(t="布局精确", x0=50, x1=950, y0=200.0, y1=240.0)],
                                         regions=regions), pagedoc.producer("pp_doc_layoutv3")))
        pagedoc.write(os.path.join(paths.ocr_dir(self.work, "ocr_mineru"), "p-002.png.json"),
                      pagedoc.stamp(dict(name="p-002.png", w=1000, h=1000,
                                         lines=[dict(t="MinerU邻行", x0=50, x1=950, y0=201.3, y1=241.3)],
                                         regions=regions), pagedoc.producer("mineru")))
        png_b, why_b = crop_png(self.work, "p-002.png", 200.0, context=0)
        self.assertEqual(why_b, "")
        with Image.open(io.BytesIO(png_b)) as crop:
            self.assertEqual(crop.height, 56, "ocr_layout 精确命中时不得被 ocr_mineru 邻行抢走")

        # 重叠平局：两者均精确 200.0 时，无 prefer_src 按优先级选 ocr_layout，有 prefer_src 选指定源
        pagedoc.write(os.path.join(paths.ocr_dir(self.work, "ocr_mineru"), "p-002.png.json"),
                      pagedoc.stamp(dict(name="p-002.png", w=1000, h=1000,
                                         lines=[dict(t="MinerU精确", x0=50, x1=950, y0=200.0, y1=240.0)],
                                         regions=regions), pagedoc.producer("mineru")))
        png_tie1, _ = crop_png(self.work, "p-002.png", 200.0, context=0)
        png_tie2, _ = crop_png(self.work, "p-002.png", 200.0, context=0, prefer_src="ocr_mineru")
        with Image.open(io.BytesIO(png_tie1)) as c1, Image.open(io.BytesIO(png_tie2)) as c2:
            self.assertEqual(c1.height, 56)
            self.assertEqual(c2.height, 256)

        # 负向防泄漏：text_layer=only 下 ocr_text 缺 p-002.png、ocr_mineru 有精确 200.0，
        # 无论是否传 prefer_src="ocr_mineru" 都必须返回 None
        self.page("ocr_text", "textlayer", ["仅文字层"])
        manifest.set_params(self.work, text_layer="only")
        for ps in ("", "ocr_mineru"):
            png_only, _why_only = crop_png(self.work, "p-002.png", 200.0, context=0, prefer_src=ps)
            self.assertIsNone(png_only, "text_layer=only 下不得越界读取 ocr_mineru (prefer_src=%r)" % ps)

        # 负向防泄漏：text_layer=off 下只有 ocr_text 有 p-003.png，无论是否传 prefer_src="ocr_text" 都返回 None；
        # 同时 p-004.png 仅在 ocr_mineru 存在时，text_layer=off 仍可正常切出（ocr_mineru 不是文字层）
        pagedoc.write(os.path.join(paths.ocr_dir(self.work, "ocr_text"), "p-003.png.json"),
                      pagedoc.stamp(dict(name="p-003.png", w=1000, h=1000,
                                         lines=[dict(t="仅文字层", x0=50, x1=950, y0=200.0, y1=240.0)]),
                                    pagedoc.producer("textlayer")))
        pagedoc.write(os.path.join(paths.ocr_dir(self.work, "ocr_mineru"), "p-004.png.json"),
                      pagedoc.stamp(dict(name="p-004.png", w=1000, h=1000,
                                         lines=[dict(t="仅MinerU", x0=50, x1=950, y0=200.0, y1=240.0)],
                                         regions=regions), pagedoc.producer("mineru")))
        manifest.set_params(self.work, text_layer="off")
        for ps in ("", "ocr_text"):
            png_off, _ = crop_png(self.work, "p-003.png", 200.0, context=0, prefer_src=ps)
            self.assertIsNone(png_off, "text_layer=off 下不得越界读取 ocr_text (prefer_src=%r)" % ps)
        png_m4, why_m4 = crop_png(self.work, "p-004.png", 200.0, context=0)
        self.assertEqual(why_m4, "")
        self.assertIsNotNone(png_m4)

    def test_probe_and_dependencies(self):
        with patch.dict(os.environ, BOOKFLOW_MINERU_KIT=sys.executable), \
                patch.object(env.subprocess, "run") as smi, patch.object(env, "_importable", side_effect=env.BASE_PKGS.__contains__):
            smi.return_value.stdout = "2048\n6000\n"
            self.assertEqual(env.detect_mineru()["kit"], sys.executable)
            env.check_env("all", ocr_engine="mineru")
            smi.side_effect = OSError
            self.assertFalse(env.detect_mineru()["gpu_ok"])
            # 2x2 显存矩阵：available=True, gpu_ok=False 下 VLM 档拦截，纯 ONNX 档放行
            for vlm_tier in ("standard", "advanced"):
                with self.assertRaisesRegex(SystemExit, "6000"):
                    env.check_env("ocr", ocr_engine="mineru", mineru_tier=vlm_tier)
            for onnx_tier in ("flash", "basic"):
                env.check_env("ocr", ocr_engine="mineru", mineru_tier=onnx_tier)
        # available=False 时四档全部拦截
        with patch.object(env, "detect_mineru", return_value={
            "available": False, "kit": None, "gpu_ok": False, "vram_mib": None, "reason": "missing mineru-kit"
        }):
            for tier in ("flash", "basic", "standard", "advanced"):
                with self.assertRaisesRegex(SystemExit, "missing mineru-kit"):
                    env.check_env("ocr", ocr_engine="mineru", mineru_tier=tier)

    def test_auto_and_priority(self):
        a = self.a
        info = {"available": True, "gpu_ok": True}
        with patch.dict(os.environ, BOOKFLOW_OCR_ENGINE=""), patch.object(bf, "detect_mineru", return_value=info):
            self.assertEqual(bf.resolve_ocr_engine(a), "mineru")
            info["gpu_ok"] = False
            self.assertEqual(bf.resolve_ocr_engine(a), "rapidocr")
            for tier in ("standard", "advanced"):
                a.mineru_tier = tier
                self.assertEqual(bf.resolve_ocr_engine(a), "rapidocr")
            for tier in ("flash", "basic"):
                a.mineru_tier = tier
                self.assertEqual(bf.resolve_ocr_engine(a), "mineru")
            info["available"] = False
            a.mineru_tier = "flash"
            self.assertEqual(bf.resolve_ocr_engine(a), "rapidocr")
            info["available"] = True
            info["gpu_ok"] = True
            a.mineru_tier = "standard"
            a.limit_pages = 2
            self.assertEqual(bf.resolve_ocr_engine(a), "rapidocr")
            a.limit_pages = 0
            self.page("ocr", "rapidocr", [])
            self.assertEqual(bf.resolve_ocr_engine(a), "rapidocr")
            layout = self.page("ocr_layout", "pp_doc_layoutv3", [])
            mu = self.page("ocr_mineru", "mineru", [])
            self.assertEqual(bf.ocr_dir(a), layout)
            manifest.set_params(self.work, ocr_engine="mineru")
            self.assertEqual(bf.resolve_ocr_engine(a), "mineru")
            self.assertEqual(bf.ocr_dir(bf.build_args(work=self.work)), mu)
            merged = self.page("ocr_merged", "mineru", [])
            self.assertEqual(bf.ocr_dir(a), merged)
            a.ocr_src = "ocr_layout"
            self.assertEqual(bf.ocr_dir(a), layout)
            self.assertEqual(bf.ocr_dir(bf.build_args(work=self.work, ocr_engine="rapidocr")), layout)
            os.environ["BOOKFLOW_OCR_ENGINE"] = "rapidocr"
            self.assertEqual(bf.resolve_ocr_engine(a), "rapidocr")
            a.ocr_engine = "mineru"
            self.assertEqual(bf.resolve_ocr_engine(a), "mineru")

    def test_all_and_apply(self):
        argv = ["bookflow.py", "all", "--work", self.work, "--pdf", "book.pdf",
                "--ocr-engine", "mineru", "--text-layer", "off", "--force", "--limit-pages", "3"]
        with patch.object(sys, "argv", argv), patch.multiple(bf, **{k: DEFAULT for k in (
                "check_env", "stage_render", "sh", "stage_repair", "stage_layout_guarded", "stage_md",
                "stage_audit", "stage_decisions_guarded", "stage_epub")}) as fns:
            bf.main()
            cmd = fns["sh"].call_args.args[0]
            self.assertEqual(os.path.basename(cmd[1]), "run_mineru.py")
            self.assertEqual(cmd[2:], ["--pdf", "book.pdf", "--pages", str(self.pages), "--dst",
                                      paths.ocr_dir(self.work, "ocr_mineru"), "--tier", "standard",
                                      "--limit-pages", "3", "--force"])
            fns["stage_repair"].assert_not_called()
            fns["stage_layout_guarded"].assert_not_called()
            for fn in ("stage_md", "stage_audit", "stage_decisions_guarded", "stage_epub"):
                fns[fn].assert_called_once()
        doc = manifest.read(self.work)
        self.assertEqual(doc["params"]["ocr_engine"], "mineru")
        for stage in ("repair", "layout"):
            self.assertEqual(doc["stages"][stage]["status"], "skipped")
        self.page("ocr_mineru", "mineru", ["正文"])
        self.assertTrue(runs.stage_runnable(self.work, "md")[0])
        a = bf.build_args(work=self.work, then="layout,md,epub", do_apply=True)
        with patch.object(bf, "sh_capture", return_value=(0, "SUMMARY {}")), \
                patch.object(bf, "stage_layout") as layout, patch.object(bf, "stage_md") as md, \
                patch.object(bf, "stage_epub") as epub:
            bf.stage_apply(a)
            layout.assert_not_called()
            self.assertEqual(md.call_args.args[0].ocr_src, "ocr_mineru")
            epub.assert_called_once()
        self.assertEqual(manifest.read(self.work)["stages"]["layout"]["status"], "skipped")

    def test_page_alignment_and_apply_plan(self):
        l1, l2 = "读者进入书房，", "翻开《高惜传》。①"
        src = self.page("ocr_merged", "mineru", [l1, l2])
        self.page("ocr_alt", "rapidocr", ["读者进", "人书房翻开高", "僧传"])
        with patch.object(bf, "check_dict"), patch.object(bf, "sh") as sh:
            bf.stage_disagree(self.a)
            cmd = sh.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--align") + 1], "page")
        with patch.object(sys, "argv", cmd[1:]), patch.object(disagree, "load_dict", return_value={"进入": 800, "高僧传": 500}):
            disagree.main()
        out = Path(paths.report_dir(self.work)) / "disagree.json"
        cands = jsonio.read(out)["candidates"]
        self.assertEqual([c["verdict"] for c in cands], ["A", "B"])
        self.assertEqual([c["B"] for c in cands], [l1.replace("入", "人"), l2.replace("惜", "僧")])
        self.assertEqual(jsonio.read(out.with_suffix(".han.json"))["candidates"], cands)
        self.assertEqual((cands[0]["page"], cands[0]["y0"], cands[0]["A"]), ("p-001.png", 200, l1))
        self.assertEqual((cands[1]["page"], cands[1]["y0"], cands[1]["A"]), ("p-001.png", 240, l2))
        items, _ = apply_decisions.plan(decisions.from_disagree(cands), src)
        self.assertEqual([i["kind"] for i in items], ["skip", "apply"])
        self.assertEqual(items[1]["new"], l2.replace("惜", "僧"))

    def test_page_alignment_aggregates_row_and_tracks_skips(self):
        # M10 + M11: 同行多处替换聚合成 1 条整行覆盖（混合 verdict 降 ?），漏字/衍字记入 align_stats
        line_mix = "他进入书房，很自巳。"
        line_both = "这里白白，那里白白。"
        src = self.page("ocr_merged", "mineru", [line_mix, line_both, "多了一个字"])
        self.page("ocr_alt", "rapidocr", ["他进人书房，很自己。", "这里自白，那里自白。", "多了个字"])
        out = Path(paths.report_dir(self.work)) / "disagree.json"
        txt = Path(paths.report_dir(self.work)) / "disagree.txt"
        cmd = ["disagree.py", "--a", paths.ocr_dir(self.work, "ocr_merged"),
               "--b", paths.ocr_dir(self.work, "ocr_alt"),
               "--out", str(out), "--txt", str(txt), "--align", "page"]
        with patch.object(sys, "argv", cmd), patch.object(disagree, "load_dict",
                return_value={"进入": 800, "自己": 800, "自白": 800}):
            disagree.main()
        doc = jsonio.read(out)
        cands = doc["candidates"]
        self.assertEqual(len(cands), 2)
        self.assertEqual((cands[0]["y0"], cands[0]["verdict"], cands[0]["B"]),
                         (200, "?", "他进人书房，很自己。"))
        self.assertEqual((cands[1]["y0"], cands[1]["verdict"], cands[1]["B"]),
                         (240, "B", "这里自白，那里自白。"))
        self.assertEqual(doc["source"]["align_stats"]["skipped_delete"], 1)

    def test_build_args_matches_real_cli_defaults(self):
        """build_args() 默认值必须与真实 CLI argparse 同源，杜绝入口分叉。"""
        ap = bf.build_parser()
        parsed = ap.parse_args(["status"])
        built = bf.build_args()
        for k, v in vars(parsed).items():
            if k in ("stage", "pdf", "from_"):
                continue
            self.assertEqual(getattr(built, k), v, "字段 %s 默认值与 CLI argparse 漂移" % k)
        self.assertEqual(built.ocr_engine, "auto")

    def test_merged_segments_are_never_auto_accepted(self):
        """M11 穿透测试：disagree 真实产出的多段混合整行覆盖，在快采链路中必须被拦截。

        不只是测私有函数，直接把 disagree.main() 产出的真实 candidate 喂给
        decisions.from_disagree() -> decisions_core.accept_confident()，防止两端标记脱节。
        """
        from decisions_core.collab import _confident_verdict_of, accept_confident
        line_mix = "他进入书房，很自巳。"
        line_both = "这里白白，那里白白。"
        self.page("ocr_merged", "mineru", [line_mix, line_both])
        self.page("ocr_alt", "rapidocr", ["他进人书房，很自己。", "这里自白，那里自白。"])
        out = Path(paths.report_dir(self.work)) / "disagree.json"
        txt = Path(paths.report_dir(self.work)) / "disagree.txt"
        cmd = ["disagree.py", "--a", paths.ocr_dir(self.work, "ocr_merged"),
               "--b", paths.ocr_dir(self.work, "ocr_alt"),
               "--out", str(out), "--txt", str(txt), "--align", "page"]
        with patch.object(sys, "argv", cmd), patch.object(disagree, "load_dict",
                return_value={"进入": 90000, "自己": 90000, "自白": 90000}):
            disagree.main()
        cands = jsonio.read(out)["candidates"]
        dp = paths.decisions_path(self.work)
        decisions.write(dp, decisions.merge(decisions.from_disagree(cands)))
        res = accept_confident(dp, base_revision=0, min_ratio=10.0, only="eyes")
        self.assertEqual(res["skipped_reasons"].get("merged_segments"), 1)
        by_y0 = {e["y0"]: e for e in decisions.read(dp)["decisions"]}
        self.assertEqual(by_y0[200]["verdict"], "?", "多段混合结论的整行覆盖不得被快采改判")
        self.assertEqual(by_y0[240]["verdict"], "B", "多段结论一致的条目仍应保留")
        # 边界补测：直接传带标记/不带标记的 note
        mixed = "disagree 页级；A「人」最强词频 0 / B「入」最强词频 90000；" + disagree.MERGED_SEGMENT_TAG
        self.assertEqual(_confident_verdict_of({"note": mixed}, 10.0), (None, None))
        ok = "disagree 页级；A「人」最强词频 10 / B「入」最强词频 90000"
        self.assertEqual(_confident_verdict_of({"note": ok}, 10.0), ("B", 9000.0))

    def test_work_dirs_md_src_persistence_and_crop_consistency(self):
        import status as status_mod
        from bookflow_lib import sources as bf_sources
        self.assertTrue(set(bf_sources._PDF_DERIVED_DIRS) <= set(paths.WORK_DIRS))
        self.assertIn("ocr_mineru", paths.WORK_DIRS)

        # M7: MinerU 书同时有 ocr_text 与 ocr_mineru 时，crop 必须优先读取 ocr_mineru
        Image.new("RGB", (1000, 1000), "white").save(self.pages / "p-001.png")
        regions = [dict(x0=50, x1=950, y0=100, y1=340)]
        self.page("ocr_text", "textlayer", ["文字层文本"])
        self.page("ocr_mineru", "mineru", ["正文"], regions)
        manifest.set_params(self.work, ocr_engine="mineru")
        png, reason = crop_png(self.work, "p-001.png", 200, context=0)
        self.assertEqual(reason, "")
        with Image.open(io.BytesIO(png)) as crop:
            self.assertEqual(crop.height, 256)

        # M6: stage_md 持久化 md_src + md_src_explicit，ocr_dir 沿用，mismatch 显式告警
        Image.new("RGB", (100, 100), "white").save(self.pages / "p-001.png")
        self.page("ocr_layout", "pp_doc_layoutv3", ["布局版"])
        manifest.set_params(self.work, ocr_engine="")
        a_md = bf.build_args(work=self.work, ocr_src="ocr_mineru")
        with patch.object(bf, "sh"):
            bf.stage_md(a_md)
        mp = manifest.read(self.work)["params"]
        self.assertEqual((mp["md_src"], mp["md_src_explicit"]), ("ocr_mineru", True))
        self.assertEqual(os.path.basename(bf.ocr_dir(bf.build_args(work=self.work))), "ocr_mineru")

        # M6 的关键回归：**必须用真实 CLI 的默认值**（argparse 给 --ocr-engine 的默认
        # 是 "auto"）来断言，不能只用 build_args() 的 ""。上一版修复的门禁写成
        # `if not a.ocr_engine`，于是 status/WebUI（""）沿用生效、真实 bookflow.py md
        # （"auto"）完全不生效——状态报的源与成书实际读的源反而分叉，而这个用例因为
        # 用了 "" 恰好通过，给了「已修」的假保证。
        explicit_args = bf.build_args(work=self.work, ocr_engine="auto")
        self.assertEqual(os.path.basename(bf.ocr_dir(explicit_args)), "ocr_mineru",
                         "真实 CLI 默认 --ocr-engine auto 下也必须沿用显式源")

        # 粘性：不带 --ocr-src 再跑一次 stage_md，选中的仍是那份显式源时，
        # md_src_explicit 必须保持 True。上一版把它写成 False，一次裸 md 就把
        # 「上次显式指定的源」这条记录冲掉了，而且顺手把 md_src 改成新选的目录。
        a_again = bf.build_args(work=self.work, ocr_engine="auto")
        with patch.object(bf, "sh"):
            bf.stage_md(a_again)
        mp2 = manifest.read(self.work)["params"]
        self.assertEqual((mp2["md_src"], mp2["md_src_explicit"]), ("ocr_mineru", True),
                         "裸 md 沿用了同一份源时，粘性不能被冲掉")

        # --text-layer off 时 ocr_text 必须彻底不参与选源（哪怕它被显式记过）
        manifest.set_params(self.work, md_src="ocr_text", md_src_explicit=True)
        off_args = bf.build_args(work=self.work, ocr_engine="auto", text_layer="off")
        self.assertNotEqual(os.path.basename(bf.ocr_dir(off_args)), "ocr_text",
                            "--text-layer off 时不得沿用文字层目录")
        manifest.set_params(self.work, md_src="ocr_mineru", md_src_explicit=True)

        # 若未走显式持久化（如旧书 report.params.src != chosen），status 显式告警 ocr_source_mismatch
        manifest.set_params(self.work, md_src_explicit=False)
        rep_dir = paths.report_dir(self.work, create=True)
        os.makedirs(rep_dir, exist_ok=True)
        jsonio.write(os.path.join(rep_dir, "report.json"),
                     {"params": {"src": "ocr_mineru"}, "qa": {"issue_counts": {}}, "layout": {}})
        st = status_mod.book_status(self.work)
        self.assertIn("ocr_source_mismatch", [p["kind"] for p in st["problems"]])

    def test_crop_smallest_region(self):
        Image.new("RGB", (1000, 1000), "white").save(self.pages / "p-001.png")
        regions = [dict(x0=490, x1=510, y0=10, y1=990), dict(x0=0, x1=980, y0=70, y1=420),
                   dict(x0=50, x1=950, y0=100, y1=340)]
        self.page("ocr_mineru", "mineru", ["正文"], regions)
        self.page("ocr_layout", "rapidocr", ["正文"], regions)
        for src, height in (("ocr_mineru", 256), ("ocr_layout", 56)):
            png, reason = crop_png(self.work, "p-001.png", 200, context=0, prefer_src=src)
            self.assertEqual(reason, "")
            with Image.open(io.BytesIO(png)) as crop:
                self.assertEqual(crop.height, height)


def _ml_line(t, y, x=100, **fields):
    return {"t": t, "x0": x, "x1": 900, "y0": y, "y1": y + 40,
            "w": 900 - x, "h": 40, "s": 1.0, **fields}


def _ml_page(lines, idx=0):
    return {"idx": idx, "name": "p-%03d.png" % (idx + 1),
            "w": 1000, "h": 1400, "lines": lines}


class TestMineruLayout(unittest.TestCase):
    """MinerU standard 块级伪行的段落、脚注和目录（合并自 test_mineru_layout.py）。"""

    def test_pagedoc(self):
        self.assertIn("mineru", pagedoc.KNOWN_PRODUCERS)
        doc = _ml_page([_ml_line("段首。", 300, para_start=True)])
        pagedoc.stamp(doc, pagedoc.producer("mineru"), has_confidence=False)
        self.assertEqual(pagedoc.check(doc), [])

    def _assemble(self, *groups):
        import layout
        pages = [_ml_page(lines, i) for i, lines in enumerate(groups)]
        cleaned = dict(enumerate(groups))
        stream = [(i, j) for i, lines in cleaned.items() for j in range(len(lines))]
        return layout.assemble(pages, cleaned, stream, [], set(), 40, 40)

    def test_same_page_start_without_indent(self):
        blocks = self._assemble([_ml_line("前段。", 300), _ml_line("后段。", 360, para_start=True)])
        self.assertEqual([b[1] for b in blocks], ["前段。", "后段。"])

    def test_page_break_only_uses_punctuation(self):
        blocks = self._assemble([_ml_line("上页", 1100)], [_ml_line("续文。", 300, para_start=True)],
                                [_ml_line("另起一段。", 300, para_start=True)])
        self.assertEqual(blocks, [("p", "上页续文。", [(0, 0), (2, 1)]),
                                  ("p", "另起一段。", [(0, 2)])])

    def test_legacy_indent(self):
        blocks = self._assemble([_ml_line("首行", 300), _ml_line("续文。", 360),
                                 _ml_line("缩进起段。", 420, x=180)])
        self.assertEqual([b[1] for b in blocks], ["首行续文。", "缩进起段。"])

    def _stars(self, rows):
        import layout
        body = [_ml_line("甲*乙**。", 300)]
        notes = [dict(L, region="footnote") for L in rows]
        return layout.extract_star_notes([_ml_page(body + notes)], {0: body}, 40, 40)

    def test_star_notes_without_indent(self):
        for stars, starts in [(True, False), (False, True), (True, True)]:
            with self.subTest(stars=stars, starts=starts):
                fields = {"para_start": True} if starts else {}
                notes, subs = self._stars([
                    _ml_line("  *  甲注" if stars else "甲注", 1100, **fields),
                    _ml_line("续文。", 1150),
                    _ml_line("**乙注。" if stars else "乙注。", 1200, **fields),
                ])
                self.assertEqual([(it["mark"], it["text"]) for it in notes[0]],
                                 [("*", "甲注续文。"), ("**", "乙注。")])
                self.assertEqual(subs, {(0, 0): [(1, 2, "fn1"), (3, 5, "fn2")]})

    def test_star_notes_reject_whole_page(self):
        self.assertEqual(self._stars([_ml_line("*仅一条注。", 1100)]), ({}, {}))
        self.assertEqual(self._stars([_ml_line("*甲注未完", 1100), _ml_line("**乙注。", 1150)]),
                         ({}, {}))

    def test_missing_mark_starts_separate_note(self):
        import layout
        p = _ml_page([_ml_line("①甲注。", 1100, region="footnote", para_start=True),
                      _ml_line("乙注", 1150, region="footnote", para_start=True),
                      _ml_line("续文。", 1200, region="footnote")])
        notes = layout.extract_notes([p])[0]
        self.assertEqual([(it["n"], it["mark"], it["text"]) for it in notes],
                         [(1, "①", "甲注。"), (None, "", "乙注续文。")])

    def test_close_toc_entries(self):
        import layout
        lines = [_ml_line("序言 /1", 300, para_start=True),
                 _ml_line("第一章 /5", 320, para_start=True)]
        entries = layout.parse_toc([_ml_page(lines)], {0: lines}, 40, 40, [0])
        self.assertEqual([(e["title"], e["page"]) for e in entries],
                         [("序言", 1), ("第一章", 5)])

    def test_convert_handles_blank_pages_without_blocks_key_and_missing_bbox(self):
        """模拟 docvortex exclude_defaults=True：空白页省略 blocks 键及残缺块缺 bbox。"""
        doc = {
            "metadata": {"producer": {"version": "4.4.4"}},
            "extensions": {
                "docvortex_layout": {
                    "pages": [
                        {"page_idx": 0, "width_pt": 240, "height_pt": 360},
                        {"page_idx": 1, "width_pt": 240, "height_pt": 360},
                        {"page_idx": 2, "width_pt": 240, "height_pt": 360},
                    ]
                }
            },
            "pages": [
                {"page_idx": 0, "blocks": [block("text", "正文。", 0.1, 0.2), {"type": "text", "content": "无框"}]},
                {"page_idx": 1},  # 空白页：无 blocks 键
                {"page_idx": 2, "blocks": []},
            ],
        }
        got = mineru.convert(doc)
        self.assertEqual(sorted(got.keys()), [1, 2, 3])
        self.assertEqual([ln["t"] for ln in got[1]["lines"]], ["正文。"])
        for blank_no in (2, 3):
            self.assertEqual(got[blank_no]["lines"], [])
            self.assertEqual(got[blank_no]["regions"], [])
            self.assertEqual(got[blank_no]["producer"]["name"], "mineru")
            self.assertEqual(pagedoc.check(got[blank_no]), [])

    def test_flatten_text_keeps_cjk_angle_brackets(self):
        """只剥离合法 HTML/XML 标签，不误删正文中如 <国家化> 这类尖括号中文内容。"""
        self.assertEqual(mineru.flatten_text("明显官僚化、集体化和<国家化>的医学。"), "明显官僚化、集体化和<国家化>的医学。")
        self.assertEqual(mineru.flatten_text(r"<b>图一\*</b>"), " 图一* ")
        self.assertEqual(mineru.flatten_text('<span class="x">注</span><国家化>'), " 注 <国家化>")

    def test_term_page_helpers_and_targeted_ocr_mode(self):
        """find_term_pages / compress_page_ranges / parse_pages_spec 及定向 --pages-spec --ocr-mode ocr。"""
        with tempfile.TemporaryDirectory() as tmp:
            tdir = paths.ocr_dir(tmp, "ocr_text", create=True)
            for no, txt in (
                (1, "纯中文正文没有外文。"),
                (2, "城邦（polis）和家（oikos）。"),
                (3, "pdfFactory 试用版本"),
                (4, "d'hygiène publique"),
                (5, "律法（ομαλός）"),
            ):
                pagedoc.write(os.path.join(tdir, "p-%03d.png.json" % no), pagedoc.stamp(
                    {"name": "p-%03d.png" % no, "w": 600, "h": 900,
                     "lines": [{"x0": 0, "x1": 100, "y0": 10, "y1": 30, "t": txt, "s": 1.0}]},
                    pagedoc.producer("pdftotext"),
                ))
            self.assertEqual(mineru.find_term_pages(tdir), [2, 4, 5])
            self.assertEqual(mineru.find_term_pages(tdir, limit_pages=4), [2, 4])
            spec = mineru.compress_page_ranges([2, 3, 4, 7, 9, 10])
            self.assertEqual(spec, "2-4,7,9-10")
            self.assertEqual(mineru.parse_pages_spec(spec), {2, 3, 4, 7, 9, 10})
            self.assertEqual(mineru.compress_page_ranges([]), "")

            # 定向重跑 p-002：写 engine.ocr_mode='ocr'，不触碰 p-001，且再次调用幂等跳过
            dst = paths.ocr_dir(tmp, "ocr_mineru", create=True)
            pagedoc.write(os.path.join(dst, "p-001.png.json"), pagedoc.stamp(
                {"name": "p-001.png", "w": 600, "h": 900, "lines": [{"x0": 0, "x1": 100, "y0": 10, "y1": 30, "t": "保留", "s": 1.0}]},
                pagedoc.producer("mineru"),
            ))
            doc2 = {
                "metadata": {"producer": {"version": "4.4.4"}},
                "extensions": {"docvortex_layout": {"pages": [{"page_idx": 1, "width_pt": 144, "height_pt": 240}]}},
                "pages": [{"page_idx": 1, "blocks": [block("text", "polis 和 oikos", 0.1, 0.2)]}],
            }
            calls = []

            def fake_run(cmd, check=False):
                calls.append(list(cmd))
                out_dir = cmd[cmd.index("-o") + 1]
                jsonio.write(os.path.join(out_dir, "out.json"), doc2)

            argv = ["run_mineru.py", "--pdf", "b.pdf", "--dst", dst, "--mineru-kit", "kit",
                    "--pages-spec", "2", "--ocr-mode", "ocr"]
            with patch.object(sys, "argv", argv), \
                    patch.object(mineru.subprocess, "run", side_effect=fake_run), \
                    patch.object(mineru, "pdf_page_count", return_value=5):
                mineru.main()
                mineru.main()  # 已有 engine.ocr_mode == 'ocr'，应幂等跳过

            self.assertEqual(len(calls), 1)
            self.assertIn("--ocr-mode", calls[0])
            self.assertEqual(calls[0][calls[0].index("--ocr-mode") + 1], "ocr")
            self.assertEqual(calls[0][calls[0].index("-p") + 1], "2")
            self.assertEqual(pagedoc.read(os.path.join(dst, "p-001.png.json"))["lines"][0]["t"], "保留")
            self.assertTrue(mineru.page_has_ocr_mode(os.path.join(dst, "p-002.png.json"), "ocr"))

    def test_stage_ocr_terms_mode_refreshes_only_term_pages(self):
        """stage_ocr 在 mineru_ocr_mode='terms' 且 text_layer='verify' 时，仅对术语页补跑 --ocr-mode ocr。"""
        with tempfile.TemporaryDirectory() as tmp:
            tdir = paths.ocr_dir(tmp, "ocr_text", create=True)
            for no, txt in ((1, "纯中文"), (2, "城邦 polis")):
                pagedoc.write(os.path.join(tdir, "p-%03d.png.json" % no), pagedoc.stamp(
                    {"name": "p-%03d.png" % no, "w": 600, "h": 900,
                     "lines": [{"x0": 0, "x1": 100, "y0": 10, "y1": 30, "t": txt, "s": 1.0}]},
                    pagedoc.producer("pdftotext"),
                ))
            cmds = []
            args = bf.build_args(work=tmp, pdf="book.pdf", ocr_engine="mineru",
                                 text_layer="verify", mineru_ocr_mode="terms", mineru_tier="basic")
            with patch.object(bf, "sh", side_effect=lambda c: cmds.append(list(c))):
                bf.stage_ocr(args)
            self.assertEqual(len(cmds), 2)
            self.assertEqual(cmds[0][cmds[0].index("--tier") + 1], "basic")
            self.assertNotIn("--ocr-mode", cmds[0])
            self.assertIn("--pages-spec", cmds[1])
            self.assertEqual(cmds[1][cmds[1].index("--tier") + 1], "basic")
            self.assertEqual(cmds[1][cmds[1].index("--pages-spec") + 1], "2")
            self.assertEqual(cmds[1][cmds[1].index("--ocr-mode") + 1], "ocr")
            self.assertEqual(manifest.read_params(tmp)["mineru_tier"], "basic")

    def test_mineru_tier_cli_defaults_and_passthrough(self):
        """真实 CLI argparse 默认值为 standard，非法值拒绝，run_mineru --tier 透传且记录 engine.tier。"""
        ap = bf.build_parser()
        self.assertEqual(ap.parse_args(["all"]).mineru_tier, "standard")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ap.parse_args(["all", "--mineru-tier", "ultra"])

        doc = middle([block("text", "正文", .1, .2)])
        with tempfile.TemporaryDirectory() as tmp:
            dst = paths.ocr_dir(tmp, "ocr_mineru")
            for tier in ("flash", "basic", "standard", "advanced"):
                seen_cmds = []

                def _parse(cmd, check):
                    seen_cmds.append(list(cmd))
                    jsonio.write(os.path.join(cmd[cmd.index("-o") + 1], "book.json"), doc)

                with patch.object(sys, "argv", [
                    "run_mineru.py", "--pdf", "book.pdf", "--limit-pages", "1",
                    "--mineru-kit", "kit", "--dst", dst, "--tier", tier, "--force"
                ]), patch.object(mineru.subprocess, "run", side_effect=_parse), \
                        patch.object(mineru, "pdf_page_count", return_value=1), \
                        contextlib.redirect_stdout(io.StringIO()):
                    mineru.main()
                self.assertEqual(seen_cmds[0][seen_cmds[0].index("--tier") + 1], tier)
                pd = pagedoc.read(Path(dst) / "p-001.png.json")
                if tier != "standard":
                    self.assertEqual(pd["engine"]["tier"], tier)
                else:
                    self.assertNotIn("engine", pd)

    def test_page_candidates_detects_foreign_term_and_mixed_diffs(self):
        """disagree._page_candidates() 同时检出外文/希腊/变音符学术术语差异与中文差异。"""
        la = [
            {"t": "参见 d'hygiène publique 与城邦 polis。", "y0": 10, "y1": 30, "x0": 0, "x1": 100, "s": 1.0},
            {"t": "它是最粗鲁的介入，涉及 oikos。", "y0": 40, "y1": 60, "x0": 0, "x1": 100, "s": 1.0},
        ]
        lb = [
            {"t": "参见 d'hygiènepublique 与城邦 po1is。", "y0": 10, "y1": 30, "x0": 0, "x1": 100, "s": 1.0},
            {"t": "它是最粗鲁的介人，涉及 oikos。", "y0": 40, "y1": 60, "x0": 0, "x1": 100, "s": 1.0},
        ]
        got = list(disagree._page_candidates(la, lb, {"介入": 5000, "介人": 0}))
        self.assertEqual(len(got), 2)
        self.assertIn("外文/学术术语分歧", got[0][3])
        self.assertEqual(got[0][2], "?")
        self.assertIn("d'hygiènepublique", got[0][1]["t"])
        self.assertEqual(got[1][1]["t"], "它是最粗鲁的介人，涉及 oikos。")
