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
