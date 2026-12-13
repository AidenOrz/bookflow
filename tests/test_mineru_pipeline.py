"""MinerU 离线转换、引擎路由与跨粒度互证。"""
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
        self.assertTrue(all(l["para_start"] for l in lines[:3]))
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
        with patch.object(sys, "argv", ["run_mineru.py", "--from-middle-json", src, "--dst", dst]):
            mineru.main()
        self.assertEqual(pagedoc.read(Path(dst) / "p-002.png.json")["lines"][0]["t"], "第二页")

    def test_probe_and_dependencies(self):
        with patch.dict(os.environ, BOOKFLOW_MINERU_KIT=sys.executable), \
                patch.object(env.subprocess, "run") as smi, patch.object(env, "_importable", side_effect=env.BASE_PKGS.__contains__):
            smi.return_value.stdout = "2048\n6000\n"
            self.assertEqual(env.detect_mineru()["kit"], sys.executable)
            env.check_env("all", ocr_engine="mineru")
            smi.side_effect = OSError
            self.assertFalse(env.detect_mineru()["gpu_ok"])
            with self.assertRaisesRegex(SystemExit, "6000"):
                env.check_env("ocr", ocr_engine="mineru")

    def test_auto_and_priority(self):
        a = self.a
        info = {"available": True, "gpu_ok": True}
        with patch.dict(os.environ, BOOKFLOW_OCR_ENGINE=""), patch.object(bf, "detect_mineru", return_value=info):
            self.assertEqual(bf.resolve_ocr_engine(a), "mineru")
            info["gpu_ok"] = False
            self.assertEqual(bf.resolve_ocr_engine(a), "rapidocr")
            info["gpu_ok"] = True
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
                                      paths.ocr_dir(self.work, "ocr_mineru"), "--limit-pages", "3", "--force"])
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
        text = "读者进入书房，翻开《高惜传》。①"
        src = self.page("ocr_merged", "mineru", [text])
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
        self.assertEqual([c["B"] for c in cands], [text.replace("入", "人"), text.replace("惜", "僧")])
        self.assertEqual(jsonio.read(out.with_suffix(".han.json"))["candidates"], cands)
        for c in cands:
            self.assertEqual((c["page"], c["y0"], c["A"]), ("p-001.png", 200, text))
        items, _ = apply_decisions.plan(decisions.from_disagree(cands), src)
        self.assertEqual([i["kind"] for i in items], ["skip", "apply"])
        self.assertEqual(items[1]["new"], text.replace("惜", "僧"))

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
