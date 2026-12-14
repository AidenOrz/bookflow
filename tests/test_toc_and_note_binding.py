"""目录人工覆盖与脚注绑定：从页级 OCR 到成品及 WebUI。"""
import contextlib
import io
import os
import tempfile
import unittest

import epub3
import jsonio
import layout
import pagedoc
import paths
from tests.test_webui import ServerCase, _mk_run


def line(text, y=250, region="text"):
    w = 25 * len(text)
    return dict(t=text, region=region, x0=150, x1=150 + w, y0=y, y1=y + 30, w=w, s=0.99)


class TestLayout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        paths.ensure_tiered(self.root)
        self.src = paths.ocr_dir(self.root, "ocr_fix", create=True)
        self.out = paths.report_dir(self.root)

    def page(self, number, *lines):
        name = "p-%03d.png" % number
        doc = dict(name=name, w=1000, h=1400, lines=lines)
        pagedoc.write(os.path.join(self.src, name + ".json"), pagedoc.stamp(doc, pagedoc.producer("test")))

    def build(self, **meta):
        with contextlib.redirect_stdout(io.StringIO()):
            md, report, _, _ = layout.build(self.src, dict(out_dir=self.out, **meta))
        return md, report

    def test_heading_regions(self):
        row = line("长江源流")
        base = layout.heading_score(row, 25, 30)
        for region in ("doc_title", "paragraph_title"):
            title = dict(row, region=region)
            self.assertAlmostEqual(layout.heading_score(title, 25, 30), base + 0.25)
            self.assertEqual(layout.heading_score(title, 10, 30), 1.0)

    def test_candidates_skip_toc_join_and_rank(self):
        pages = [{"idx": i} for i in range(3)]
        rows = {0: [line("长江水系")], 1: [line("长江", 200, "doc_title"), line("水系")],
                2: [line(t) for t in ("长江下游", "长江沿岸", "长江水道", "完全无关")]}
        entries = [{"title": "序言"}, {"title": "长江水系", "page": 1}]
        tasks = layout.unmatched_entries(pages, rows, entries, [{"ei": 0}], {0}, 25, 30, offset=0)
        self.assertEqual([t["ei"] for t in tasks], [1])
        cs = tasks[0]["candidates"]
        self.assertEqual(len(cs), 3)
        self.assertEqual((cs[0]["page"], cs[0]["line"], cs[0]["y0"], cs[0]["why"]), (2, 0, 200, "同名标题"))
        self.assertTrue(all(c["page"] > 1 for c in cs))
        self.assertEqual(cs, sorted(cs, key=lambda c: -c["score"]))

    def test_toc_overrides_in_build(self):
        self.page(1, line("目录"), line("开卷 /1", 320), line("长江水系 /2", 400),
                  line("旧时篇名 /3", 480), line("附表缺失 /4", 560))
        self.page(2, line("开卷"), line("这是书的开头。", 350))
        self.page(3, line("前文在此结束。"), line("长河水道", 420, "paragraph_title"))
        self.page(4, line("山川纪行"), line("本节正文完。", 400))
        md, rep = self.build()
        self.assertEqual([u["ei"] for u in rep["toc_unmatched"]], [1, 2, 3])
        candidate = rep["toc_unmatched"][0]["candidates"][0]
        self.assertEqual((candidate["page"], candidate["y0"]), (3, 420))
        items = [dict(ei=0, orig_title="开卷", action="rename", title="全新序题"),
                 dict(ei=1, orig_title="长江水系", action="bind", page=3, y0=417.5, title="长江流域"),
                 dict(ei=2, orig_title="旧时篇名", action="rename", title="山川纪行"),
                 dict(ei=3, orig_title="附表缺失", action="keep_unmatched")]
        jsonio.write(paths.toc_overrides_path(self.root), dict(version=1, items=items))
        updated, rep = self.build()
        hits = rep["matched_detail"]
        self.assertEqual([m["title"] for m in hits], ["全新序题", "长江流域", "山川纪行"])
        self.assertTrue(all(m["authoritative"] and m["title"] in updated for m in hits))
        self.assertEqual((hits[1]["page"], hits[1]["line"], hits[1]["score"], hits[1]["manual"]), (2, 1, 1.0, True))
        self.assertEqual([(u["ei"], u["status"]) for u in rep["toc_unmatched"]], [(3, "keep_unmatched")])
        self.assertEqual(self.build(review_dir=self.out)[0], md)

    def test_bind_realigned_title_and_empty_page(self):
        rows = {0: [line("正文"), line("开卷")], 1: [], 2: [line("后记")]}
        entries = [dict(title="开卷"), dict(title="后记")]
        items = [dict(ei=1, orig_title="开卷", action="bind", page=1),
                 dict(ei=2, orig_title="后记", action="bind", page=2)]
        hits = layout.apply_toc_overrides([], rows, entries, [(0, 0), (0, 1), (2, 0)], [], items)
        self.assertEqual([(m["ei"], m["pos"]) for m in hits], [(0, 1), (1, 2)])

    def test_orphan_reasons_and_star_takeover(self):
        self.page(1, line("①列表项。正文②多次②。"), line("①找不到正文。", 900, "footnote"),
                  line("②编号重复。", 980, "footnote"))
        self.page(2, line("普通正文。"), line("这里没有注号。", 950, "footnote"))
        self.page(3, line("引文*还有**。"), line("*只有一条。", 950, "footnote"))
        self.page(4, line("成功配对*。"), line("*星号注文只出现一次。", 950, "footnote"))
        md, rep = self.build()
        notes = rep["notes"]
        self.assertEqual((notes["total"], notes["linked"], notes["orphan"]), (5, 1, 4))
        reasons = ["no_body_mark", "ambiguous_body_mark", "missing_note_mark", "star_page_mismatch"]
        self.assertEqual(notes["orphan_by_reason"], dict.fromkeys(reasons, 1))
        self.assertEqual([d["reason"] for d in notes["orphan_detail"]], reasons)
        self.assertEqual(md.count("星号注文只出现一次"), 1)
        self.assertEqual(md.count("找不到正文"), 1)

    def test_unfinished_star_block_and_duplicate_note_numbers(self):
        self.page(1, line("这里*那里**。"), line("*第一块未完", 900, "footnote"),
                  line("**第二块。", 990, "footnote"))
        self.page(2, line("正文只有①。"), line("①甲注。", 900, "footnote"), line("①乙注。", 990, "footnote"))
        notes = self.build()[1]["notes"]
        self.assertEqual(notes["orphan_by_reason"]["star_page_mismatch"], 1)
        self.assertEqual(notes["orphan_by_reason"]["ambiguous_body_mark"], 2)

    def test_manual_inline_and_tail_in_epub(self):
        self.page(1, line("甲段引文尚未结束。"), line("乙段到此为止。", 420))
        self.page(2, line("下页正文。"), line("①第一条注文。", 900, "footnote"), line("②第二条注文。", 980, "footnote"))
        _, rep = self.build()
        a, b = rep["notes"]["orphan_detail"]
        self.assertEqual(a["key"], layout.note_key(2, " ① ", "第一条 注文。"))
        items = [dict(key=a["key"], body_page=1, body_y0=249, after_text="引文"),
                 dict(key=b["key"], body_page=1, body_y0=422),
                 dict(key="失效的绑定", body_page=2, body_y0=300)]
        jsonio.write(paths.note_bindings_path(self.root), dict(version=1, items=items))
        md, rep = self.build()
        self.assertIn("甲段引文[^fn1]尚未结束。", md)
        self.assertIn("乙段到此为止。[^fn2]", md)
        self.assertEqual(rep["notes"]["linked"], 2)
        self.assertEqual(rep["notes"]["orphan_detail"], [])
        self.assertEqual(sum(rep["notes"]["orphan_by_reason"].values()), 0)
        out = os.path.join(self.out, "book.epub")
        epub3.build(md, out, title="绑定测试")
        self.assertEqual(epub3.validate(out), 0)

    def test_binding_survives_renumbering_and_missing_anchor(self):
        self.page(1, line("前页正文。"))
        self.page(2, line("目标行。"), line("②目标注文。", 900, "footnote"))
        item = self.build()[1]["notes"]["orphan_detail"][0]
        self.assertEqual(item["id"], "fn1")
        binding = dict(key=item["key"], body_page=2, body_y0=250, after_text="已不存在的片段")
        jsonio.write(paths.note_bindings_path(self.root), dict(version=1, items=[binding]))
        self.page(1, line("前页正文①。"), line("①前页新增注文。", 900, "footnote"))
        md, rep = self.build()
        self.assertIn("目标行。[^fn2]", md)
        self.assertEqual(rep["notes"]["linked"], 2)
        self.page(2, line("②目标注文。", 900, "footnote"))
        self.assertEqual(self.build()[1]["notes"]["orphan_detail"][0]["key"], item["key"])

    def test_toc_override_keeps_same_pos_entries_and_split_page_no(self):
        # M13 + M18: 同位置多条标题共存不被覆盖；para_start 独立页码并回上一条目录
        self.page(1, line("目录"),
                  dict(line("第一部分 刑罚 ……", 320), para_start=True),
                  dict(line("… (1)", 360), para_start=True),
                  dict(line("第一章 肉体 ……", 400), para_start=True),
                  dict(line("… (2)", 440), para_start=True))
        self.page(2, line("第一部分 刑罚"), line("正文第一段。", 420))
        self.page(3, line("只有普通正文，标题未命中。", 250))
        md0, rep0 = self.build()
        self.assertEqual([e["page"] for e in rep0["entries"]], [1, 2])
        jsonio.write(paths.toc_overrides_path(self.root), dict(version=1, items=[
            dict(ei=1, orig_title="第一章 肉体", action="bind", page=2, y0=250)
        ]))
        md1, rep1 = self.build()
        self.assertEqual([m["ei"] for m in rep1["matched_detail"]], [0, 1])
        self.assertEqual([m["pos"] for m in rep1["matched_detail"]], [0, 0])
        self.assertIn("刑罚", md1)
        self.assertIn("第一章 肉体", md1)

    def test_review_isolation_corruption_unapplied_and_dedupe_page_numbers(self):
        # M15 + M16 + M17 + M22: out_dir 为临时目录不读父目录 review；损坏与未生效留痕；去重后按文件名页码回绑
        import qa
        parent_out = os.path.join(self.root, "out")
        os.makedirs(parent_out, exist_ok=True)
        jsonio.write(os.path.join(parent_out, "toc_overrides.json"),
                     dict(version=1, items=[dict(ei=0, orig_title="开卷", action="rename", title="被外部篡改")]))
        tmp_out = tempfile.mkdtemp(prefix="bookflow-bench-")
        self.addCleanup(lambda: os.path.isdir(tmp_out) and __import__("shutil").rmtree(tmp_out, ignore_errors=True))
        self.page(1, line("目录"), line("开卷 /1", 320))
        self.page(2, line("开卷"), line("正文。", 350))
        md_iso, rep_iso = layout.build(self.src, {"out_dir": tmp_out})[0:2]
        self.assertIn("开卷", md_iso)
        self.assertNotIn("被外部篡改", md_iso)

        # M16/M17: 损坏 JSON 与未生效条目记入 review_warnings
        with open(paths.toc_overrides_path(self.root), "w", encoding="utf-8") as f:
            f.write("{broken")
        jsonio.write(paths.note_bindings_path(self.root),
                     dict(version=1, items=[dict(key="不存在的注", body_page=2, body_y0=250)]))
        _md_w, rep_w = self.build()
        kinds = {w["kind"] for w in rep_w["review_warnings"]}
        self.assertIn("parse_error", kinds)
        self.assertIn("note", kinds)
        os.remove(paths.toc_overrides_path(self.root))
        os.remove(paths.note_bindings_path(self.root))

        # M22 + M19: 3 页重复触发去重后，p-006 被清洗成 idx=3，但孤立脚注页码与绑定必须保持 PDF 页 6
        for n in (3, 4, 5):
            self.page(n, line("重复的空白或广告页，触发去重。", 250))
        self.page(6, line("目标正文在这里。", 250), line("①跨去重页孤立注。", 900, "footnote"))
        _, rep_d = self.build()
        orph = rep_d["notes"]["orphan_detail"][0]
        self.assertEqual(orph["page"], 6)
        jsonio.write(paths.note_bindings_path(self.root),
                     dict(version=1, items=[dict(key=orph["key"], body_page=6, body_y0=250)]))
        md_d, rep_d2 = self.build()
        self.assertIn("目标正文在这里。[^fn1]", md_d)
        self.assertEqual(rep_d2["notes"]["linked"], 1)

        # M19: has_confidence=False 时 qa.run 标记 low_score_applicable=False 且不报低置信误导
        doc6 = pagedoc.read(os.path.join(self.src, "p-006.png.json"))
        doc6["has_confidence"] = False
        pagedoc.write(os.path.join(self.src, "p-006.png.json"), doc6)
        q_res = qa.run(md_d, [dict(idx=0, has_confidence=False)], {0: []}, 25.0, 30.0)
        self.assertFalse(q_res["low_score_applicable"])
        self.assertIn("不适用", qa.to_text(q_res))


class TestBindingsApi(ServerCase):
    def setUp(self):
        super().setUp()
        self.root = _mk_run(self.tmp, "run-a")
        self.url = "/api/runs/run-a/"

    def test_report_and_saved_items(self):
        st, old = self.jreq("GET", self.url + "report")
        self.assertEqual(st, 200)
        self.assertEqual(old["toc"]["unmatched"], [])
        self.assertEqual(old["notes"]["orphan_by_reason"], {})
        unmatched = [dict(ei=2, title="后记")]
        detail = [dict(key="p2|①|注文", reason="no_body_mark")]
        notes = dict(orphan_detail=detail, orphan_by_reason={"no_body_mark": 1})
        jsonio.write(os.path.join(paths.report_dir(self.root), "report.json"),
                     dict(layout=dict(toc_unmatched=unmatched, notes=notes)))
        toc = dict(ei=2, orig_title="后记")
        note = dict(key=detail[0]["key"])
        for route, payload, field, name, path, remove in [
                ("toc/override", toc, "toc", "overrides", paths.toc_overrides_path, "clear"),
                ("notes/bind", note, "notes", "bindings", paths.note_bindings_path, "unbind")]:
            url = self.url + route
            for page in (1, 2):
                args = dict(page=page, y0=125.5) if field == "toc" else dict(body_page=page, body_y0=120, after_text="原文")
                st, result = self.jreq("POST", url, dict(payload, action="bind", **args))
                self.assertEqual(st, 200)
                self.assertEqual(len(result["items"]), 1)
                self.assertEqual(result["items"][0].get("body_page", result["items"][0].get("page")), page)
            self.assertEqual(jsonio.read(path(self.root)), dict(version=1, items=result["items"]))
            st, rep = self.jreq("GET", self.url + "report")
            self.assertEqual(rep[field][name], result["items"])
            self.assertEqual(rep["toc"]["unmatched"], unmatched)
            self.assertEqual(rep["notes"]["orphan_detail"], detail)
            self.assertEqual(rep["notes"]["orphan_by_reason"], notes["orphan_by_reason"])
            self.assertEqual(self.jreq("POST", url, dict(payload, action=remove)), (200, dict(ok=True, items=[])))
            self.assertEqual(self.jreq("GET", self.url + "report")[1][field][name], [])

    def test_invalid_requests(self):
        for route, cases in {
            "toc/override": [dict(action="bind", ei=1, page=0), dict(action="rename", ei=1, title=" "),
                             dict(action="keep_unmatched", ei=-1), dict(action="clear", ei=True), dict(action="bad", ei=0)],
            "notes/bind": [dict(action="bind", key="k", body_page=0, body_y0=1),
                           dict(action="bind", key="k", body_page=1, body_y0="10"),
                           dict(action="unbind", key=" "), dict(action="bad", key="k")],
        }.items():
            for body in cases:
                with self.subTest(body=body):
                    self.assertEqual(self.jreq("POST", self.url + route, body)[0], 400)

    def test_qa_check_notes_colon_after_ref_and_broken_report(self):
        import qa
        md_ok = "吉尔·布拉斯（Gil Blas）[^fn52]:卷入骚乱。\n\n[^fn52]: * 吉尔·布拉斯是主人公。\n"
        self.assertEqual(qa.check_notes(md_ok), [])
        md_bad = "正文没有引用。\n\n[^fn99]: * 孤立定义文本。\n"
        self.assertEqual(qa.check_notes(md_bad), [("FN_NO_REF", 0, "fn99")])
        md_path = os.path.join(paths.report_dir(self.root), "book.md")
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(md_bad)
        st, rep = self.jreq("GET", self.url + "report")
        self.assertEqual(st, 200)
        self.assertEqual(len(rep["notes"]["broken"]), 1)
        self.assertEqual(rep["notes"]["broken"][0]["id"], "fn99")
        self.assertIn("孤立定义文本", rep["notes"]["broken"][0]["snippet"])

    def test_star_note_continuation_leading_star_only_non_para_start(self):
        import layout.notes as notes_mod
        # M14: 非段首且上一行未收句时行首 * 才算星号注；上一行已收句的列表项 * 不被误连
        p_cont = {"idx": 0, "w": 1000, "h": 1400, "lines": [
            dict(line("约瑟夫·德·迈斯特（Joseph de Maistre）", y=100), para_start=True),
            line("* 认为这种联系包含着专制权力的机制。", y=140),
            dict(line("* 德·迈斯特，法国思想家。", y=900, region="footnote"), para_start=True),
        ]}
        p_list_para = {"idx": 1, "w": 1000, "h": 1400, "lines": [
            dict(line("本页引言。", y=100), para_start=True),
            dict(line("* 第一条项目符号列表。", y=140), para_start=True),
            dict(line("* 真正的脚注但正文漏了星号。", y=900, region="footnote"), para_start=True),
        ]}
        p_list_after_end = {"idx": 2, "w": 1000, "h": 1400, "lines": [
            dict(line("第一段正文，句末已有星号*。", y=100), para_start=True),
            line("* 这是一条项目符号列表项，不是注释。", y=140),
            dict(line("* 注文一。", y=900, region="footnote"), para_start=True),
            dict(line("** 注文二。", y=940, region="footnote"), para_start=True),
        ]}
        cleaned = {0: p_cont["lines"][:2], 1: p_list_para["lines"][:2], 2: p_list_after_end["lines"][:2]}
        star_notes, subs = notes_mod.extract_star_notes(
            [p_cont, p_list_para, p_list_after_end], cleaned, 25.0, 30.0)
        self.assertIn(0, star_notes)
        self.assertEqual(len(star_notes[0]), 1)
        self.assertIn((0, 1), subs)
        self.assertNotIn(1, star_notes)
        self.assertNotIn(2, star_notes)

    def test_concurrent_toc_and_note_saves_use_file_lock(self):
        import concurrent.futures
        # M21: 并发保存不同 ei / 不同 key，走文件锁后不得丢失更新
        def save_toc(ei):
            return self.jreq("POST", self.url + "toc/override",
                             dict(ei=ei, orig_title="T%d" % ei, action="rename", title="N%d" % ei))
        def save_note(i):
            return self.jreq("POST", self.url + "notes/bind",
                             dict(action="bind", key="p1|-|n%d" % i, body_page=1, body_y0=100 + i))
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            res_toc = list(pool.map(save_toc, range(6)))
            res_note = list(pool.map(save_note, range(6)))
        self.assertTrue(all(st == 200 for st, _ in res_toc + res_note))
        rep = self.jreq("GET", self.url + "report")[1]
        self.assertEqual(len(rep["toc"]["overrides"]), 6)
        self.assertEqual(len(rep["notes"]["bindings"]), 6)
