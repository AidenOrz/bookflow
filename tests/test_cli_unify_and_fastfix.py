"""CLI 统一化（apply / ocr2 / decisions --from fix,qa,all / judge 快采与整组 / L2 全书规则）
与底层预过滤/对齐（repair / audit / disagree / run_ocr2 / status / runs）的回归测试。
"""
import contextlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import audit               # noqa: E402
import bookflow            # noqa: E402
import decisions as dec    # noqa: E402
import disagree            # noqa: E402
import jsonio              # noqa: E402
import manifest as mf      # noqa: E402
import pagedoc             # noqa: E402
import paths               # noqa: E402
import repair              # noqa: E402
import run_ocr2            # noqa: E402
import runs                # noqa: E402
import status              # noqa: E402
from tests._tiers import slow  # noqa: E402


def _write_png(path, w=200, h=300):
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xff" * w for _ in range(h))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _write_page_json(ocr_dir, page_name, lines, w=1000, h=1400):
    os.makedirs(ocr_dir, exist_ok=True)
    doc = pagedoc.stamp({
        "name": page_name,
        "w": w,
        "h": h,
        "lines": lines,
    }, pagedoc.producer("rapidocr-repair", "3.10.0"))
    pagedoc.write(os.path.join(ocr_dir, page_name + ".json"), doc)


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix=".tmp-clifix-")
        self.addCleanup(shutil.rmtree, self.d, True)


class TestLowLevelFiltersAndAlignment(_Tmp):
    def test_audit_confuse_dedup_and_new_pairs(self):
        seen = set()
        for a, b in audit.CONFUSE:
            k = (a, b) if a <= b else (b, a)
            self.assertNotIn(k, seen, "CONFUSE 存在重复字对：%s/%s" % (a, b))
            seen.add(k)
        for a, b in [("买", "卖"), ("画", "昼"), ("徒", "徙"),
                     ("竟", "竞"), ("拆", "折"), ("胄", "胃"), ("菅", "管")]:
            k = (a, b) if a <= b else (b, a)
            self.assertIn(k, seen, "缺少常见高频字对 %s/%s" % (a, b))

    def test_run_ocr2_tessdata_priority(self):
        with mock.patch.dict(os.environ, {"TESSDATA_PREFIX": "/env/tessdata"}, clear=False):
            cands = run_ocr2.tessdata_candidates()
        self.assertEqual(cands[0], "/env/tessdata")
        self.assertEqual(cands[1], os.path.join(sys.prefix, "tessdata"))
        self.assertEqual(cands[2], os.path.join(ROOT, "assets", "tessdata"))
        self.assertIn(run_ocr2.TESSDATA_WORK, cands)
        self.assertIn(run_ocr2.TESSDATA_PROGRAM_FILES, cands)
        self.assertLess(cands.index(run_ocr2.TESSDATA_WORK),
                        cands.index(run_ocr2.TESSDATA_PROGRAM_FILES))
        self.assertEqual(run_ocr2.tessdata_candidates("/explicit/td"), ["/explicit/td"])

    def test_disagree_align_lines_by_y(self):
        # A 侧漏了一行页眉导致后续错位：几何 y 对齐必须精确配对同行而不串行，
        # 且双栏左右不交叉配对。
        la = [
            {"x0": 100, "y0": 200, "x1": 900, "y1": 250, "t": "第一行正文内容"},
            {"x0": 100, "y0": 280, "x1": 900, "y1": 330, "t": "第二行正文已对"},
            {"x0": 100, "y0": 400, "x1": 450, "y1": 450, "t": "左栏文字"},
            {"x0": 550, "y0": 400, "x1": 900, "y1": 450, "t": "右栏文字"},
        ]
        lb = [
            {"x0": 100, "y0": 80, "x1": 900, "y1": 120, "t": "页眉文字"},
            {"x0": 100, "y0": 202, "x1": 900, "y1": 252, "t": "第一行正文内容"},
            {"x0": 100, "y0": 282, "x1": 900, "y1": 332, "t": "第二行正文己对"},
            {"x0": 550, "y0": 402, "x1": 900, "y1": 452, "t": "右栏文字B"},
        ]
        pairs = disagree._align_lines_by_y(la, lb)
        mapped = {A["t"]: B["t"] for A, B in pairs}
        self.assertEqual(mapped.get("第一行正文内容"), "第一行正文内容")
        self.assertEqual(mapped.get("第二行正文已对"), "第二行正文己对")
        self.assertEqual(mapped.get("右栏文字"), "右栏文字B")
        # 左栏不应误配右栏
        self.assertNotEqual(mapped.get("左栏文字"), "右栏文字B")

    def test_repair_low_confidence_with_padding(self):
        from PIL import Image

        class _Res:
            def __init__(self, txts, scores):
                self.txts = txts
                self.scores = scores

        doc = {
            "name": "p-001.png", "w": 400, "h": 400,
            "lines": [
                {"x0": 50, "y0": 50, "x1": 180, "y1": 90, "t": "己经完成", "s": 0.72},
                {"x0": 50, "y0": 120, "x1": 180, "y1": 160, "t": "增益不够", "s": 0.80},
                {"x0": 50, "y0": 190, "x1": 180, "y1": 230, "t": "长度离谱", "s": 0.70},
                {"x0": 50, "y0": 260, "x1": 80, "y1": 300, "t": "单", "s": 0.50},
            ],
        }
        seen_crops = []

        def fake_ocr(arr):
            h, w = arr.shape[:2]
            seen_crops.append((w, h))
            idx = len(seen_crops)
            if idx == 1:
                return _Res(["已经完成"], [0.95])          # +0.23, 同长 -> 采纳
            if idx == 2:
                return _Res(["增益微弱"], [0.85])          # +0.05 <= 0.08 -> 拒绝
            if idx == 3:
                return _Res(["长度完全离谱的一整段超长文本" * 2], [0.99])  # 长度不合理 -> 拒绝
            return _Res(["x"], [0.99])

        img = Image.new("RGB", (400, 400), (255, 255, 255))
        with contextlib.redirect_stdout(io.StringIO()):
            changed = repair.repair_page(doc, lambda: img, fake_ocr, cw=30.0, page="p-001")
        self.assertEqual(changed, 1)
        self.assertEqual(doc["lines"][0]["t"], "已经完成")
        self.assertAlmostEqual(doc["lines"][0]["s"], 0.95, places=3)
        self.assertEqual(doc["lines"][1]["t"], "增益不够")
        self.assertEqual(doc["lines"][2]["t"], "长度离谱")
        self.assertEqual(doc["lines"][3]["t"], "单")
        # 12px 四周留白：宽 130+24=154，高 40+24=64
        self.assertEqual(seen_crops[0], (154, 64))
        self.assertEqual(len(seen_crops), 3, "elen < 2 的单字行不应触发低置信重识别")


class TestDecisionsExtensions(_Tmp):
    def _mk_run(self, name="book"):
        root = os.path.join(self.d, name)
        paths.ensure_tiered(root)
        ocr_d = paths.ocr_dir(root, "ocr_fix", create=True)
        _write_png(os.path.join(paths.pages_dir(root, create=True), "p-001.png"))
        _write_png(os.path.join(paths.pages_dir(root), "p-002.png"))
        _write_page_json(ocr_d, "p-001.png", [
            {"x0": 50, "y0": 100.0, "x1": 900, "y1": 140.0,
             "t": "第一页正文说已经发生了一一这件事。", "s": 0.96},
            {"x0": 50, "y0": 200.0, "x1": 900, "y1": 240.0,
             "t": "这是一行低置信度测试文本。", "s": 0.71},
            {"x0": 50, "y0": 300.0, "x1": 120, "y1": 340.0,
             "t": "残字", "s": 0.92},
        ])
        _write_page_json(ocr_d, "p-002.png", [
            {"x0": 50, "y0": 100.0, "x1": 900, "y1": 140.0,
             "t": "第二页正文里还有进人的描写。", "s": 0.97},
        ])
        rep_dir = paths.report_dir(root, create=True)
        md = "第一页正文说已经发生了一一这件事。\n\n这是一行低置信度测试文本。\n\n第二页正文里还有进人的描写。"
        jsonio.write_text(os.path.join(rep_dir, "book.md"), md)
        off2 = md.index("第二页")
        rep = {
            "book": {"title": "测试书", "author": "作者甲", "publisher": "出版社乙"},
            "layout": {"pages": 2, "page_map": [[0, 1], [off2, 2]]},
            "fix_candidates": [
                {"action": "candidate", "rule": "一一→——", "suggest": "一一→——",
                 "ctx": "第一页正文说已经发生了一一这件事。"},
                {"action": "candidate", "rule": "进人→进入", "suggest": "进人→进入",
                 "ctx": "第二页正文里还有进人的描写。"},
            ],
            "qa": {
                "low_score": [["LOW_SCORE", 0, "0.71 这是一行低置信度测试文本。"]],
                "short_lines": [["SHORT_LINE", 0, "残字"]],
            },
        }
        rep_p = os.path.join(rep_dir, "report.json")
        jsonio.write(rep_p, rep, indent=1)
        return root, ocr_d, rep_p

    def test_from_fix_candidates_and_from_qa(self):
        root, ocr_d, rep_p = self._mk_run()
        dfix = dec.from_fix_candidates(rep_p, ocr_d)
        self.assertEqual(dfix["source"]["queue_from"], "fix")
        by_key = {e["key"]: e for e in dfix["decisions"]}
        self.assertIn("p-001.png@100", by_key)
        self.assertEqual(by_key["p-001.png@100"]["B"], "第一页正文说已经发生了——这件事。")
        self.assertEqual(by_key["p-001.png@100"]["verdict"], "?")
        self.assertIn("p-002.png@100", by_key)
        self.assertEqual(by_key["p-002.png@100"]["B"], "第二页正文里还有进入的描写。")

        dqa = dec.from_qa(rep_p, ocr_d)
        self.assertEqual(dqa["source"]["queue_from"], "qa")
        q_by_key = {e["key"]: e for e in dqa["decisions"]}
        self.assertIn("p-001.png@200", q_by_key)
        self.assertEqual(q_by_key["p-001.png@200"]["A"], "这是一行低置信度测试文本。")
        self.assertEqual(q_by_key["p-001.png@200"]["B"], "")
        self.assertIn("p-001.png@300", q_by_key)
        self.assertEqual(q_by_key["p-001.png@300"]["A"], "残字")

    def test_single_source_preserves_real_ocr_dir_to_apply_diag(self):
        """单源 audit/fix/qa 写入真实 ocr_dir 到 decisions.source，并穿透到 apply missing 诊断。"""
        import argparse
        import apply_decisions as ap
        import bookflow
        root = os.path.join(self.d, "mineru-src")
        ocr_m = os.path.join(root, "work", "ocr_mineru")
        ocr_lo = os.path.join(root, "work", "ocr_layout")
        rep_d = os.path.join(root, "report")
        os.makedirs(ocr_m, exist_ok=True)
        os.makedirs(ocr_lo, exist_ok=True)
        os.makedirs(rep_d, exist_ok=True)
        _write_page_json(ocr_m, "p-001.png", [
            {"x0": 10, "y0": 100.0, "x1": 800, "y1": 140.0, "t": "既使如此也要继续。", "s": 0.9},
            {"x0": 10, "y0": 200.0, "x1": 800, "y1": 240.0, "t": "低置信测试行。", "s": 0.5},
        ])
        _write_page_json(ocr_lo, "p-001.png", [
            {"x0": 10, "y0": 500.0, "x1": 800, "y1": 540.0, "t": "无关邻页行", "s": 0.99},
        ])
        rep_p = os.path.join(rep_d, "report.json")
        jsonio.write_text(os.path.join(rep_d, "book.md"), "既使如此也要继续。\n\n低置信测试行。")
        jsonio.write(rep_p, {
            "fix_candidates": [{"rule": "既使→即使", "suggest": "既使→即使", "ctx": "既使如此", "page": 1}],
            "qa": {"low_score": [["LOW_SCORE", 0, "0.50 低置信测试行。"]]},
            "layout": {"pages": 1, "page_map": [[0, 1]]},
        }, indent=1)
        audit_p = os.path.join(rep_d, "audit.json")
        jsonio.write(audit_p, [{"wrong": "既使", "right": "即使", "page": 1, "ctx": "既使如此也要继续。"}])

        da = dec.from_audit(jsonio.read(audit_p), rep_p, ocr_m)
        df = dec.from_fix_candidates(rep_p, ocr_m)
        dq = dec.from_qa(rep_p, ocr_m)
        for sub_doc in (da, df, dq):
            self.assertEqual(sub_doc["source"]["a"], "ocr_mineru")
            self.assertEqual(sub_doc["source"]["b"], "")
        # 未传 ocr_dir 时保留历史默认兼容
        self.assertEqual(dec.from_qa(rep_p, "")["source"]["a"], "ocr_fix")

        # 穿透验证：无 disagree.json 走 stage_decisions(from_="all", ocr_src="ocr_mineru")
        # 落盘后喂给 apply_decisions.plan(doc, ocr_layout)，missing 诊断必须指明 ocr_mineru -> ocr_layout
        a = argparse.Namespace(
            work=root, ocr_src="ocr_mineru", ocr_alt="", text_layer="off",
            from_="all", merge=False, with_dual=False, out="",
        )
        bookflow.stage_decisions(a)
        saved = dec.read(os.path.join(root, "review", "decisions.json"))
        self.assertEqual(saved["source"]["a"], "ocr_mineru")
        self.assertEqual(saved["source"]["b"], "")
        items, _ = ap.plan(saved, ocr_lo)
        missing_items = [it for it in items if it["kind"] == "missing"]
        self.assertTrue(missing_items, "ocr_layout 无匹配行时应产生 missing 项")
        causes_text = " ".join(" ".join(it["diag"]["causes"]) for it in missing_items)
        self.assertIn("ocr_mineru → ocr_layout", causes_text)
        self.assertNotIn("ocr_fix → ocr_layout", causes_text)

        # 同时有 disagree.json 时，disagree 的 a/b/a_engine/b_engine 仍原样保留
        jsonio.write(os.path.join(rep_d, "disagree.json"), {
            "source": {"a": "ocr_layout", "b": "ocr_win",
                       "a_engine": {"producers": {"pp_doc_layoutv3 1.2": 1}, "engines": {}},
                       "b_engine": {"producers": {"winocr 10": 1}, "engines": {}}},
            "candidates": [{"page": "p-001.png", "y0": 100.0, "A": "既使如此也要继续。", "B": "即使如此也要继续。",
                            "verdict": "?", "why": "测试"}],
        })
        bookflow.stage_decisions(a)
        saved_dual = dec.read(os.path.join(root, "review", "decisions.json"))
        self.assertEqual(saved_dual["source"]["a"], "ocr_layout")
        self.assertEqual(saved_dual["source"]["b"], "ocr_win")
        self.assertIn("a_engine", saved_dual["source"])

    def test_from_qa_merged_visual_line_and_apply_same_y0_disambiguation(self):
        import apply_decisions as ap
        root = os.path.join(self.d, "qa-merged")
        ocr_d = os.path.join(root, "work", "ocr_layout")
        rep_d = os.path.join(root, "report")
        os.makedirs(ocr_d, exist_ok=True)
        os.makedirs(rep_d, exist_ok=True)
        # 模拟《规训与惩罚》真实形态：故意把右侧正文框放在同 y0=2775.0 的第 0 位、注号框 [2] 放在第 1 位，
        # 确保旧版只按 y0 顺序取首行的 _nearest_line 会失败，从而真正验出文本消歧能力；
        # 同时覆盖 y0 差 3.4px + 全角空格拼接的同行拆框。
        _write_page_json(ocr_d, "p-001.png", [
            {"x0": 280, "y0": 2775.0, "x1": 1600, "y1": 2832.0, "t": "在此，我无须再详述本书从吉尔斯·德吕兹", "s": 0.999},
            {"x0": 200, "y0": 2775.0, "x1": 270, "y1": 2835.0, "t": "[2]", "s": 0.7957},
            {"x0": 285, "y0": 2482.4, "x1": 1580, "y1": 2538.0, "t": "Masson，139。反对刑罚劳役的理由是", "s": 0.9996},
            {"x0": 200, "y0": 2479.0, "x1": 265, "y1": 2541.0, "t": "(2〕", "s": 0.795},
        ])
        rep_p = os.path.join(rep_d, "report.json")
        jsonio.write(rep_p, {
            "qa": {
                "low_score": [
                    ["LOW_SCORE", 0, "0.80 [2]在此，我无须再详述本书从吉尔斯·德吕兹"],
                    ["LOW_SCORE", 0, "0.80 (2〕\u3000Masson，139。反对刑罚劳役的理由是"],
                ]
            }
        }, indent=1)

        dqa = dec.from_qa(rep_p, ocr_d)
        unloc = [e for e in dqa["decisions"] if e.get("y0") is None]
        self.assertEqual(unloc, [], "同行拆框的 QA LOW_SCORE 不应再落入未定位")
        by_key = {e["key"]: e for e in dqa["decisions"]}
        self.assertEqual(by_key["p-001.png@2775"]["A"], "[2]")
        self.assertEqual(by_key["p-001.png@2479"]["A"], "(2〕")
        self.assertIn("同行分段定位", by_key["p-001.png@2775"]["note"])

        # 同 y0=2775.0 上正文框排在第 0 位、注号框 [2] 排在第 1 位；
        # 回填修改 [2] 必须按 A 消歧命中第 1 位，不能命中第 0 位正文而报 missing
        by_key["p-001.png@2775"]["verdict"] = "C"
        by_key["p-001.png@2775"]["replacement"] = "〔2〕"
        items, _pages = ap.plan({"decisions": [by_key["p-001.png@2775"]]}, ocr_d)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "apply", items[0])
        self.assertEqual(items[0]["old"], "[2]")
        self.assertEqual(items[0]["new"], "〔2〕")

        # 反向验证：若裁决针对第 0 位正文框，同样精确命中正文而非注号框
        body_dec = dec.make_decision(
            "p-001.png", 2775.0,
            A="在此，我无须再详述本书从吉尔斯·德吕兹",
            B="在此，我无须再详述本书从吉尔·德勒兹",
            verdict="B",
        )
        items_b, _pages_b = ap.plan({"decisions": [body_dec]}, ocr_d)
        self.assertEqual(items_b[0]["kind"], "apply", items_b[0])
        self.assertEqual(items_b[0]["old"], "在此，我无须再详述本书从吉尔斯·德吕兹")

    def test_stage_decisions_with_dual_chains_and_degrades_gracefully(self):
        import argparse
        import bookflow
        import manifest as mf
        root, _ocr_d, _rep_p = self._mk_run()
        calls = []

        def fake_ocr2(a):
            calls.append("ocr2")
            dst = os.path.join(root, "work", "ocr_win")
            os.makedirs(dst, exist_ok=True)
            _write_page_json(dst, "p-001.png", [
                {"x0": 10, "y0": 100.0, "x1": 800, "y1": 140.0, "t": "测试行", "s": 0.95}
            ])
            return dst

        def fake_disagree(a):
            calls.append("disagree:" + str(getattr(a, "ocr_alt", "")))

        a = argparse.Namespace(
            work=root, ocr_src="", ocr_alt="", text_layer="off",
            from_="all", merge=True, with_dual=True, out="",
            procs=1, engine="auto", lang="chi_sim", psm=3, tessdata="", dst="", force=False, limit_pages=0,
        )
        with mock.patch.object(bookflow, "stage_ocr2", fake_ocr2), \
             mock.patch.object(bookflow, "stage_disagree", fake_disagree):
            bookflow.stage_decisions(a)
        self.assertEqual(calls, ["ocr2", "disagree:ocr_win"])
        self.assertTrue(os.path.exists(os.path.join(root, "review", "decisions.json")))
        # 必须真的通过 stage_manifest.note() 记入 manifest.stages.ocr2
        m_ok = mf.read(root).get("stages", {}).get("ocr2") or {}
        self.assertEqual(m_ok.get("status"), "ok", m_ok)
        self.assertEqual(m_ok.get("count"), 1, m_ok)

        # Ctrl-C（sys.exit(130)）必须原样向上抛出，不许被当成引擎不可用吞掉继续写 decisions.json
        dec_p = os.path.join(root, "review", "decisions.json")
        os.remove(dec_p)
        calls_int = []

        def interrupt_ocr2(_a):
            calls_int.append("ocr2_sigint")
            raise SystemExit(130)

        a_int = argparse.Namespace(
            work=root, ocr_src="", ocr_alt="", text_layer="off",
            from_="all", merge=True, with_dual=True, out="",
            procs=1, engine="auto", lang="chi_sim", psm=3, tessdata="", dst="", force=False, limit_pages=0,
        )
        with mock.patch.object(bookflow, "stage_ocr2", interrupt_ocr2), \
             mock.patch.object(bookflow, "stage_disagree", lambda _a: calls_int.append("disagree_should_not_run")):
            with self.assertRaises(SystemExit) as cm:
                bookflow.stage_decisions(a_int)
        self.assertEqual(cm.exception.code, 130)
        self.assertEqual(calls_int, ["ocr2_sigint"])
        self.assertFalse(os.path.exists(dec_p), "Ctrl-C 中断后不得继续写出 decisions.json")
        m_fail = mf.read(root).get("stages", {}).get("ocr2") or {}
        self.assertEqual(m_fail.get("status"), "failed", m_fail)

        # 若第二引擎因环境缺失不可用（字符串提示），应记 skipped 并降级继续汇总现有来源
        calls2 = []

        def fail_ocr2(a2):
            calls2.append("ocr2_fail")
            raise SystemExit("无可用第二 OCR 引擎")

        a2 = argparse.Namespace(
            work=root, ocr_src="", ocr_alt="", text_layer="off",
            from_="all", merge=True, with_dual=True, out="",
            procs=1, engine="auto", lang="chi_sim", psm=3, tessdata="", dst="", force=False, limit_pages=0,
        )
        with mock.patch.object(bookflow, "stage_ocr2", fail_ocr2), \
             mock.patch.object(bookflow, "stage_disagree", lambda _a: calls2.append("disagree_should_not_run")):
            bookflow.stage_decisions(a2)
        self.assertEqual(calls2, ["ocr2_fail"])
        self.assertTrue(os.path.exists(dec_p))
        m_skip = mf.read(root).get("stages", {}).get("ocr2") or {}
        self.assertEqual(m_skip.get("status"), "skipped", m_skip)

    def test_homoglyph_candidates_prefers_ocr(self):
        tl_dir = os.path.join(self.d, "ocr_text")
        ocr_dir = os.path.join(self.d, "ocr_fix")
        _write_page_json(tl_dir, "p-001.png", [
            {"x0": 50, "y0": 100.0, "x1": 900, "y1": 140.0, "t": "拉康一一关于0与l的笔记", "s": 1.0},
            {"x0": 50, "y0": 200.0, "x1": 900, "y1": 240.0, "t": "这是一个好人", "s": 1.0},
        ])
        _write_page_json(ocr_dir, "p-001.png", [
            {"x0": 50, "y0": 102.0, "x1": 900, "y1": 142.0, "t": "拉康——关于O与1的笔记", "s": 0.98},
            {"x0": 50, "y0": 202.0, "x1": 900, "y1": 242.0, "t": "这是—个好人", "s": 0.95},
        ])
        doc = dec.homoglyph_candidates(tl_dir, ocr_dir)
        self.assertEqual(len(doc["decisions"]), 1, "单字「一」不应误报为破折号同形字")
        e = doc["decisions"][0]
        self.assertEqual(e["verdict"], "B")
        self.assertEqual(e["B"], "拉康——关于O与1的笔记")

    def test_accept_confident_and_group_verdict(self):
        dp = os.path.join(self.d, "decisions.json")
        ents = [
            dec.make_decision("p-001.png", 100.0, A="在语言与享乐之间", B="在语言与孚乐之间",
                              verdict="?", note="待看图裁决：A「享」最强词频 155 / B「孚」最强词频 0"),
            dec.make_decision("p-001.png", 200.0, A="已经发生", B="己经发生",
                              verdict="?", note="待看图裁决：A「已」最强词频 5 / B「己」最强词频 2"),
            dec.make_decision("p-001.png", 300.0, A="已经结束", B="己经结束",
                              verdict="?", note="待看图裁决：A「已」最强词频 0 / B「己」最强词频 50"),
            dec.make_decision("p-001.png", 400.0, A="锁定条目享", B="锁定条目孚",
                              verdict="?", note="待看图裁决：A「享」最强词频 200 / B「孚」最强词频 0"),
            dec.make_decision("p-001.png", 500.0, A="需确认享", B="需确认孚",
                              verdict="?", need_line_confirm=True,
                              note="待看图裁决：A「享」最强词频 200 / B「孚」最强词频 0"),
        ]
        ents[3]["conflict_locked"] = True
        ents[3]["level"] = "L3"
        dec.write(dp, dec.merge(ents))
        rev = dec.revision_of(dec.read(dp))

        dry = dec.accept_confident(dp, rev, min_ratio=10.0, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertEqual(dry["matched"], 2)
        self.assertEqual(dec.revision_of(dec.read(dp)), rev, "dry-run 不得写盘")

        res = dec.accept_confident(dp, rev, min_ratio=10.0, dry_run=False)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["changed"], 2)
        after = {e["key"]: e for e in dec.read(dp)["decisions"]}
        self.assertEqual(after["p-001.png@100"]["verdict"], "A")
        self.assertEqual(after["p-001.png@300"]["verdict"], "B")
        self.assertEqual(after["p-001.png@200"]["verdict"], "?")
        self.assertEqual(after["p-001.png@400"]["verdict"], "?", "conflict_locked 必须跳过")
        self.assertEqual(after["p-001.png@500"]["verdict"], "?", "need_line_confirm 必须跳过")

        # 整组判定：把剩下的「已→己」（p-001.png@200）设为 A
        gres = dec.apply_group_verdict(dp, "已→己", "A", res["revision"], actor="人:测试")
        self.assertTrue(gres["ok"], gres)
        self.assertEqual(gres["changed"], 1)
        after2 = {e["key"]: e for e in dec.read(dp)["decisions"]}
        self.assertEqual(after2["p-001.png@200"]["verdict"], "A")
        self.assertEqual(after2["p-001.png@200"]["by"], "人:测试")

    def test_preview_and_apply_rule_book_scope_and_book_rules_json(self):
        root, ocr_d, _rep_p = self._mk_run("bookscope")
        dp = paths.decisions_path(root)
        # 已有 1 条裁决表条目（锁定态），以及一条书内未入表的行（含「已经」）
        e_lock = dec.make_decision("p-002.png", 100.0, A="第二页正文里还有进人的描写。",
                                   B="第二页正文里还有进入的描写。", verdict="?")
        e_lock["conflict_locked"] = True
        e_lock["level"] = "L3"
        dec.write(dp, dec.merge([e_lock]))
        rev = dec.revision_of(dec.read(dp))

        prev = dec.preview_rule(dec.read(dp), r"已经", "己经", scope="book", ocr_dir=ocr_d)
        self.assertTrue(prev["ok"], prev)
        self.assertEqual(prev["scope"], "book")
        self.assertEqual(prev["matched"], 1)
        self.assertTrue(prev["items"][0]["is_new"])

        res = dec.apply_rule(dp, r"已经", "己经", rev, scope="book", ocr_dir=ocr_d, actor="rule:l2")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["added"], 1)
        self.assertEqual(res["changed"], 1)
        rules_path = os.path.join(os.path.dirname(dp), "book_rules.json")
        self.assertTrue(os.path.isfile(rules_path))
        rules_doc = jsonio.read(rules_path)
        self.assertEqual(len(rules_doc), 1)
        self.assertEqual(rules_doc[0]["pattern"], "已经")

    def test_status_suggests_decisions_when_candidates_exist(self):
        root, _ocr_d, _rep_p = self._mk_run("statnext")
        for s in mf.STAGES:
            if s in status.ESSENTIAL:
                mf.set_stage(root, s, "ok")
        st = status.book_status(root, repo=self.d)
        self.assertEqual(st["next"]["stage"], "decisions")
        self.assertIn("decisions", st["next"]["say"])
        self.assertTrue(runs.stage_runnable(root, "decisions")[0])
        self.assertTrue(runs.stage_runnable(root, "ocr2")[0])
        self.assertFalse(runs.stage_runnable(root, "disagree")[0])

    def test_decisions_from_all_preserves_human_verdicts_and_l3_locks(self):
        root, _ocr_d, _rep_p = self._mk_run("mergeall")
        dp = paths.decisions_path(root)
        # 预先写入一条人工已裁决并锁定的条目，位于 p-001.png@100（与 fix_candidates 撞 key）
        e_human = dec.make_decision("p-001.png", 100.0,
                                    A="第一页正文说已经发生了一一这件事。",
                                    B="第一页正文说已经发生了——这件事。",
                                    verdict="A", level="L3", note="人工保留原文")
        e_human["by"] = "人:校对员"
        e_human["conflict_locked"] = True
        dec.write(dp, dec.merge([e_human]))

        a = bookflow.build_args(work=root, from_="all", merge=True)
        with contextlib.redirect_stdout(io.StringIO()):
            bookflow.stage_decisions(a)
        merged = {e["key"]: e for e in dec.read(dp)["decisions"]}
        self.assertEqual(merged["p-001.png@100"]["verdict"], "A")
        self.assertEqual(merged["p-001.png@100"]["level"], "L3")
        self.assertTrue(merged["p-001.png@100"].get("conflict_locked"))
        self.assertEqual(merged["p-001.png@100"]["by"], "人:校对员")
        self.assertIn("p-002.png@100", merged)
        self.assertIn("p-001.png@200", merged)


@slow("cli")
class TestBookflowCliSubcommands(_Tmp):
    def _mk_cli_run(self):
        root = os.path.join(self.d, "cli-book")
        self.addCleanup(shutil.rmtree, paths.dist_dir("cli-book"), True)
        paths.ensure_tiered(root)
        _write_png(os.path.join(paths.pages_dir(root, create=True), "p-001.png"), w=800, h=1200)
        ocr_d = paths.ocr_dir(root, "ocr_fix", create=True)
        _write_page_json(ocr_d, "p-001.png", [
            {"x0": 80, "y0": 150.0, "x1": 700, "y1": 200.0, "t": "第一章 导论", "s": 0.99},
            {"x0": 80, "y0": 260.0, "x1": 700, "y1": 310.0, "t": "这里写着错字原文句。", "s": 0.99},
        ], w=800, h=1200)
        mf.set_input(root, title="测试成书", author="测试作者", publisher="测试社")
        mf.set_params(root, text_layer="off", no_layout=False)
        dp = paths.decisions_path(root)
        dec.write(dp, dec.merge([
            dec.make_decision("p-001.png", 260.0,
                              A="这里写着错字原文句。",
                              B="这里写着正确新文句。",
                              verdict="B", level="L1"),
        ]))
        return root, ocr_d, dp

    def test_bookflow_judge_accept_confident_and_group_verdict_cli(self):
        root, _ocr_d, dp = self._mk_cli_run()
        dec.write(dp, dec.merge([
            dec.make_decision("p-001.png", 100.0, A="在语言与享乐之间", B="在语言与孚乐之间",
                              verdict="?", note="待看图裁决：A「享」最强词频 155 / B「孚」最强词频 0"),
            dec.make_decision("p-001.png", 200.0, A="已经发生", B="己经发生",
                              verdict="?", note="待看图裁决：A「已」最强词频 5 / B「己」最强词频 2"),
        ]))
        rev = dec.revision_of(dec.read(dp))
        r1 = subprocess.run(
            [sys.executable, "-X", "utf8", os.path.join(ROOT, "bookflow.py"),
             "judge", "--work", root, "--accept-confident", "--min-ratio", "10",
             "--base-revision", str(rev), "--json"],
            capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        j1 = json.loads(r1.stdout)
        self.assertEqual(j1["changed"], 1)

        r2 = subprocess.run(
            [sys.executable, "-X", "utf8", os.path.join(ROOT, "bookflow.py"),
             "judge", "--work", root, "--group-verdict", "A", "--group", "已→己",
             "--base-revision", str(j1["revision"]), "--actor", "人:测试", "--json"],
            capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        j2 = json.loads(r2.stdout)
        self.assertEqual(j2["changed"], 1)
        self.assertEqual(j2["remaining_pending"], 0)

    def test_stage_decisions_guarded_never_blocks_on_failure(self):
        root, _ocr_d, _dp = self._mk_cli_run()
        a = bookflow.build_args(work=root)
        buf = io.StringIO()
        with mock.patch.object(bookflow, "stage_decisions", side_effect=SystemExit("boom")), \
                contextlib.redirect_stdout(buf):
            bookflow.stage_decisions_guarded(a)  # 不得抛出异常
        out = buf.getvalue()
        self.assertTrue("boom" in out or "跳过" in out, "必须显式告警不能静默吞错")

    def test_disagree_cli_preserves_output_schema(self):
        da = os.path.join(self.d, "a")
        db = os.path.join(self.d, "b")
        out_json = os.path.join(self.d, "disagree.json")
        out_txt = os.path.join(self.d, "disagree.txt")
        dict_p = os.path.join(self.d, "dict.txt")
        jsonio.write_text(dict_p, "自己 90000 n\n来了 5000 v\n")
        _write_page_json(da, "p-001.png", [
            {"x0": 50, "y0": 100.0, "x1": 500, "y1": 140.0, "t": "他自己来了", "s": 0.99},
        ])
        _write_page_json(db, "p-001.png", [
            {"x0": 50, "y0": 50.0, "x1": 500, "y1": 80.0, "t": "页眉", "s": 0.99},
            {"x0": 50, "y0": 101.0, "x1": 500, "y1": 141.0, "t": "他自已来了", "s": 0.99},
        ])
        with mock.patch.object(disagree, "DICT_PATH", dict_p), \
                mock.patch.object(sys, "argv", [
                    "disagree.py", "--a", da, "--b", db, "--out", out_json, "--txt", out_txt]), \
                contextlib.redirect_stdout(io.StringIO()):
            disagree.main()
        doc = jsonio.read(out_json)
        self.assertEqual(doc["version"], 1)
        self.assertIn("source", doc)
        self.assertIn("candidates", doc)
        self.assertEqual(len(doc["candidates"]), 1)
        self.assertEqual(doc["candidates"][0]["A"], "他自己来了")
        self.assertEqual(doc["candidates"][0]["B"], "他自已来了")
        self.assertEqual(doc["candidates"][0]["verdict"], "A")

    def test_bookflow_apply_dry_run_and_apply_then_md_epub_json(self):
        root, _ocr_d, _dp = self._mk_cli_run()
        # 1) 默认 dry-run 不修改文件
        r0 = subprocess.run(
            [sys.executable, "-X", "utf8", os.path.join(ROOT, "bookflow.py"),
             "apply", "--work", root, "--json"],
            capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
        self.assertEqual(r0.returncode, 0, r0.stderr)
        j0 = json.loads(r0.stdout)
        self.assertTrue(j0["dry_run"])
        self.assertEqual(j0["summary"]["will_apply"], 1)
        self.assertEqual(j0["summary"]["applied"], 0)
        self.assertFalse(os.path.exists(os.path.join(paths.report_dir(root), "book.md")))

        # 2) --apply --then layout,md,epub（默认 python 缺 rapid_layout 时跳过 layout 并继续 md/epub）
        r1 = subprocess.run(
            [sys.executable, "-X", "utf8", os.path.join(ROOT, "bookflow.py"),
             "apply", "--work", root, "--apply", "--then", "layout,md,epub", "--json"],
            capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        j1 = json.loads(r1.stdout)
        self.assertTrue(j1["ok"])
        self.assertFalse(j1["dry_run"])
        self.assertEqual(j1["summary"]["applied"], 1)
        md_text = jsonio.read_text(os.path.join(paths.report_dir(root), "book.md"))
        self.assertIn("正确新文句", md_text)
        has_epub, epub_p = runs._epub_of(root)
        self.assertTrue(has_epub, "应产出 EPUB")
        self.assertTrue(os.path.isfile(epub_p))
        # 验证 commands.jsonl 有记录
        cmd_log = jsonio.read_text(os.path.join(paths.work_dir(root), "commands.jsonl"))
        self.assertIn('"stage": "apply"', cmd_log)

    def test_bookflow_ocr2_records_manifest_and_commands(self):
        root, _ocr_d, _dp = self._mk_cli_run()
        # 不真正调 tesseract（测试机可能未装 chi_sim）：传不存在的 tessdata 会失败并记 manifest failed + commands.jsonl
        empty_td = os.path.join(self.d, "empty-td")
        os.makedirs(empty_td, exist_ok=True)
        r = subprocess.run(
            [sys.executable, "-X", "utf8", os.path.join(ROOT, "bookflow.py"),
             "ocr2", "--work", root, "--dst", "ocr_tess", "--tessdata", empty_td, "--procs", "1"],
            capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
        self.assertNotEqual(r.returncode, 0)
        cmd_log = jsonio.read_text(os.path.join(paths.work_dir(root), "commands.jsonl"))
        self.assertIn('"stage": "ocr2"', cmd_log)
        mdoc = mf.read(root)
        self.assertIn("ocr2", mdoc.get("stages") or {})


class TestDisagreeTermGapAndSameY0Collisions(_Tmp):
    """P1 #8a: 外文 2 词合并间隙守卫；P1 #9a: 同页同 y0 多框不碰撞并穿透回填。"""

    def test_disagree_foreign_term_merge_guards_intervening_cjk(self):
        import disagree

        # 负向：两词中间夹中文括号解释，不得 2 合 1 删掉「（自我）」
        la_cjk = [{"t": "关于 self（自我）image 的讨论", "x0": 0, "y0": 100.0, "x1": 500, "y1": 130.0, "s": 0.99}]
        lb_cjk = [{"t": "关于 selfimage 的讨论", "x0": 0, "y0": 100.0, "x1": 500, "y1": 130.0, "s": 0.99}]
        cands_cjk = list(disagree._page_candidates(la_cjk, lb_cjk, {}))
        for _a_line, b_line, _v, _why in cands_cjk:
            self.assertIn("（自我）", b_line["t"], "外文 2 词合并不许静默删除夹注汉字")

        # 正向：两词之间仅空格或连字符时，仍正常检出 2 合 1 分歧
        for sep in (" ", "-"):
            with self.subTest(sep=sep):
                la_ok = [{"t": "关于 self%simage 的讨论" % sep, "x0": 0, "y0": 100.0, "x1": 500, "y1": 130.0, "s": 0.99}]
                lb_ok = [{"t": "关于 selfimage 的讨论", "x0": 0, "y0": 100.0, "x1": 500, "y1": 130.0, "s": 0.99}]
                cands_ok = list(disagree._page_candidates(la_ok, lb_ok, {}))
                self.assertEqual(len(cands_ok), 1)
                self.assertEqual(cands_ok[0][1]["t"], "关于 selfimage 的讨论")

    def test_same_y0_multi_box_no_collision_and_apply_penetration(self):
        import apply_decisions as ad

        root = os.path.join(self.d, "samey0")
        paths.ensure_tiered(root)
        ocr_d = paths.ocr_dir(root, "ocr_fix", create=True)
        # 同一页相同 y0=200.0 并排两个文本框（表格两列）
        _write_page_json(ocr_d, "p-001.png", [
            {"x0": 60, "y0": 200.0, "x1": 360, "y1": 240.0, "t": "左列已经完成", "s": 0.99},
            {"x0": 420, "y0": 200.0, "x1": 740, "y1": 240.0, "t": "右列已经结束", "s": 0.99},
        ], w=800, h=1200)

        # 1) from_audit: 两条独立决策（@200 与 @200#2），不会把右列偏移拼到左列
        audit_hits = [
            {"wrong": "已经", "right": "己经", "page": 1, "ctx": "左列已经完成"},
            {"wrong": "已经", "right": "己经", "page": 1, "ctx": "右列已经结束"},
        ]
        da = dec.from_audit(audit_hits, None, ocr_d)
        self.assertEqual(len(da["decisions"]), 2)
        self.assertEqual([e["key"] for e in da["decisions"]], ["p-001.png@200", "p-001.png@200#2"])
        self.assertEqual([e["B"] for e in da["decisions"]], ["左列己经完成", "右列己经结束"])

        # 2) from_fix_candidates: 同理产出两条独立条目
        rep_p = os.path.join(paths.report_dir(root, create=True), "report.json")
        jsonio.write(rep_p, {
            "fix_candidates": [
                {"rule": "r1", "suggest": "已经→己经", "page": 1, "ctx": "左列已经完成"},
                {"rule": "r1", "suggest": "已经→己经", "page": 1, "ctx": "右列已经结束"},
            ],
        })
        df = dec.from_fix_candidates(rep_p, ocr_d)
        self.assertEqual(len(df["decisions"]), 2)
        self.assertEqual([e["key"] for e in df["decisions"]], ["p-001.png@200", "p-001.png@200#2"])
        self.assertEqual([e["B"] for e in df["decisions"]], ["左列己经完成", "右列己经结束"])

        # 3) preview_rule + apply_rule (scope="book"): 同 y0 两框均能独立新增并穿透回填
        dp = paths.decisions_path(root)
        dec.write(dp, dec.merge([]))
        rev = dec.revision_of(dec.read(dp))
        prev = dec.preview_rule(dec.read(dp), r"已经", "己经", scope="book", ocr_dir=ocr_d)
        self.assertTrue(prev["ok"], prev)
        self.assertEqual(prev["matched"], 2)
        self.assertEqual([it["key"] for it in prev["items"]], ["p-001.png@200", "p-001.png@200#2"])
        res = dec.apply_rule(dp, r"已经", "己经", rev, scope="book", ocr_dir=ocr_d, actor="rule:l2")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["added"], 2)
        self.assertEqual(res["changed"], 2)

        # 下游穿透：喂给 apply_decisions.plan + apply_items，两列都准确替换
        doc_final = dec.read(dp)
        items, pages = ad.plan(doc_final, ocr_d)
        self.assertEqual([it["kind"] for it in items], ["apply", "apply"])
        ad.apply_items(items, pages, ocr_d, no_backup=True)
        after_lines = [L["t"] for L in jsonio.read(os.path.join(ocr_d, "p-001.png.json"))["lines"]]
        self.assertEqual(after_lines, ["左列己经完成", "右列己经结束"])


if __name__ == "__main__":
    unittest.main()
