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
        # unmatched_entries 候选输出真实文件页号；用规范 p-NNN.png 页名造页，
        # 不依赖「页名缺失时猜 pi+1」这条已被移除的静默回退。
        pages = [{"idx": i, "name": "p-%03d.png" % (i + 1)} for i in range(3)]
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

    def test_legacy_page_numbers_conflict_never_silently_bind(self):
        """旧 idx+1 人工件在去重书上与文件页号冲突时必须落 unapplied，不能静默绑错页。"""
        pages = [dict(idx=i, name="p-%03d.png" % n, w=1000, h=1400, lines=[])
                 for i, n in enumerate((1, 4, 5, 6, 9, 10))]
        cleaned = {i: [line("正文行。", 250)] for i in range(len(pages))}
        note = dict(id="fn1", n=1, mark="①", text="目标孤立注。")
        # 文件页 10 -> idx 5，旧口径 idx+1=6；而文件页 6 正好是 idx 3。
        orphan = {5: [note]}

        # 旧格式 body_page=6：两种解释指向不同页 -> 拒绝并说明两种解释
        unapplied, subs = [], {}
        got = layout.apply_note_bindings(
            pages, {5: [note]}, subs, orphan, cleaned,
            dict(version=1, items=[dict(key="p10|①|目标孤立注。", body_page=6, body_y0=250)]),
            unapplied=unapplied)
        self.assertEqual((got, subs), (0, {}))
        self.assertEqual(unapplied[0]["kind"], "note")
        self.assertIn("文件页 6", unapplied[0]["reason"])
        self.assertIn("文件页 10", unapplied[0]["reason"])
        self.assertIn("已跳过", unapplied[0]["reason"])

        # 新格式（带 page_basis="file"）绑定中间去重后的页（如文件页 6 落 idx 3，
        # 而旧口径 idx+1=6 指向文件页 10）：必须直通到文件页 6，不能误拦截。
        unapplied_mid, subs_mid = [], {}
        orphan_mid = {5: [note]}
        got_mid = layout.apply_note_bindings(
            pages, {5: [note]}, subs_mid, orphan_mid, cleaned,
            dict(version=1, items=[dict(key="p10|①|目标孤立注。", body_page=6, body_y0=250,
                                        page_basis="file")]),
            unapplied=unapplied_mid)
        self.assertEqual((got_mid, unapplied_mid), (1, []))
        self.assertEqual(list(subs_mid), [(3, 0)])

        # 新格式绑定已被去重删掉的页（文件页 2）：清晰拒绝，不猜 idx 1
        unapplied_del, subs_del = [], {}
        got_del = layout.apply_note_bindings(
            pages, {5: [note]}, subs_del, {5: [note]}, cleaned,
            dict(version=1, items=[dict(key="p10|①|目标孤立注。", body_page=2, body_y0=250,
                                        page_basis="file")]),
            unapplied=unapplied_del)
        self.assertEqual((got_del, subs_del), (0, {}))
        self.assertIn("无法定位", unapplied_del[0]["reason"])

        # 新格式 body_page=10（即使无 page_basis，超过 len(pages) 也仅文件页号命中）
        unapplied2, subs2 = [], {}
        orphan2 = {5: [note]}
        got2 = layout.apply_note_bindings(
            pages, {5: [note]}, subs2, orphan2, cleaned,
            dict(version=1, items=[dict(key="p10|①|目标孤立注。", body_page=10, body_y0=250)]),
            unapplied=unapplied2)
        self.assertEqual((got2, unapplied2), (1, []))
        self.assertEqual(list(subs2), [(5, 0)])

        # toc_overrides 同场景：旧口径 page=6 冲突拦截；新口径 page_basis="file" 绑定 page=6 直通到 idx 3
        entries = [dict(title="开卷", page=4, level=1)]
        stream = [(i, 0) for i in range(len(pages))]
        bad = []
        res = layout.apply_toc_overrides(
            pages, cleaned, [dict(e) for e in entries], stream, [],
            dict(version=1, items=[dict(ei=0, orig_title="开卷", action="bind", page=6)]),
            unapplied=bad)
        self.assertEqual((res, bad[0]["kind"]), ([], "toc"))
        self.assertIn("无法确定", bad[0]["reason"])
        good_mid = []
        res_mid = layout.apply_toc_overrides(
            pages, cleaned, [dict(e) for e in entries], stream, [],
            dict(version=1, items=[dict(ei=0, orig_title="开卷", action="bind", page=6,
                                        page_basis="file")]),
            unapplied=good_mid)
        self.assertEqual((good_mid, res_mid[0]["page"]), ([], 3))
        good = []
        res2 = layout.apply_toc_overrides(
            pages, cleaned, [dict(e) for e in entries], stream, [],
            dict(version=1, items=[dict(ei=0, orig_title="开卷", action="bind", page=10)]),
            unapplied=good)
        self.assertEqual((good, res2[0]["page"]), ([], 5))

        # 端到端：WebUI 写接口必须自动落 page_basis="file"
        import tempfile, server as ws
        with tempfile.TemporaryDirectory(prefix=".tmp-basis-") as tmp_root:
            paths.ensure_tiered(tmp_root)
            r_toc = ws.save_toc_override(tmp_root, dict(ei=0, orig_title="开卷", action="bind", page=6))
            self.assertEqual(r_toc["items"][0]["page_basis"], "file")
            r_note = ws.save_note_binding(tmp_root, dict(action="bind", key="p10|①|注", body_page=6, body_y0=250))
            self.assertEqual(r_note["items"][0]["page_basis"], "file")

    def test_unknown_page_name_is_traced_and_file_page_projection_after_dedupe(self):
        """页名不是 p-NNN.png 必须留痕；去重后 tree/qa 页码按真实文件页号。"""
        import qa
        import shutil
        import tempfile
        from decisions_core import sources as dec_sources
        with tempfile.TemporaryDirectory(prefix=".tmp-m22-") as root:
            paths.ensure_tiered(root)
            src = paths.ocr_dir(root, "ocr_fix", create=True)
            out = paths.report_dir(root)

            def put(name, *lines):
                jsonio.write(os.path.join(src, name + ".json"),
                             dict(name=name, w=1000, h=1400, lines=lines))

            # 去重书：文件页 2、3、4 连续重复 -> 保留 2，删 3、4；文件页 7 落到 idx 4。
            put("p-001.png", line("目录"), line("第一章 目标 /7", 320))
            for n in (2, 3, 4):
                put("p-%03d.png" % n, line("重复页内容用于触发去重。", 250))
            put("p-005.png")
            put("p-006.png", line("普通页正文，足够长不会稀疏。", 250))
            put("p-007.png", line("第一章 目标", 250, "paragraph_title"),
                line("正文目标在这里。", 350), line("短", 400))

            with contextlib.redirect_stdout(io.StringIO()):
                md, rep, cleaned, pages = layout.build(
                    src, dict(out_dir=out, review_dir="", title="t"))
            self.assertEqual([p["name"] for p in pages],
                             ["p-001.png", "p-002.png", "p-005.png",
                              "p-006.png", "p-007.png"])
            hit = [m for m in rep["matched_detail"] if m["title"] == "第一章 目标"][0]
            self.assertEqual((hit["page"], hit["page_idx"]), (6, 4))
            q = qa.run(md, pages, cleaned, rep["bw"], rep["bh"])
            self.assertIn(("EMPTY_PAGE", 4), [(k, p) for k, p, _t in q["sparse_pages"]])

            # report_view 投影 tree 为 0 基文件页号，qa issue 为 1 基文件页号
            report = dict(rep, matched=rep["matched_detail"], qa=q,
                          book={"title": "t"})
            report["layout"] = {k: v for k, v in rep.items()
                                if k not in ("entries", "matched_detail")}
            jsonio.write(os.path.join(out, "report.json"), report)
            import server as ws
            view = ws.report_view(root)
            self.assertEqual(view["toc"]["tree"][0]["page"], 6)
            empty = [i for i in view["qa"]["issues"] if i["kind"] == "EMPTY_PAGE"]
            self.assertEqual(empty[0]["page"], 5)
            # 人工件留痕投影（report_view + status.collect 均须可见）
            self.assertIn("review_warnings", view)
            report["layout"]["review_warnings"] = [
                {"kind": "note", "key": "p7|①|注", "reason": "测试"}]
            jsonio.write(os.path.join(out, "report.json"), report)
            self.assertEqual(ws.report_view(root)["review_warnings"][0]["kind"], "note")
            import status as status_mod
            st_doc = status_mod.collect(root)
            self.assertTrue(any(p.get("kind") == "review_warning" for p in st_doc["problems"]))

            # qa.to_text：cross_page_sample 必须按 1 基打印（不能 p000→p001）；
            # 混合来源有 low_score 时必须打印部分页提示（避免死分支）。
            sample_rep = {
                "pages": 2, "cjk_chars": 100, "total_chars": 100,
                "issue_counts": {"LOW_SCORE": 1}, "sparse_pages": [],
                "cross_page_breaks": 1,
                "cross_page_sample": [(0, "断句被切开", "上页末", "下页首")],
                "short_lines": [], "low_score": [("LOW_SCORE", 0, "0.70 测试")],
                "low_score_applicable": True, "low_score_pages": 1,
                "para_issues": [], "notes": {"refs": 0, "defs": 0, "issues": []},
                "dashes": {"yi": 0, "dash": 0, "suspect": False},
            }
            txt_qa = qa.to_text(sample_rep)
            self.assertIn("p001→p002", txt_qa)
            self.assertNotIn("p000→", txt_qa)
            self.assertIn("仅来自 1/2 页", txt_qa)

            # from_qa 的 0 基+1 链路仍指向真实文件：probe 用文件页 7 的短行
            self.assertTrue(q["short_lines"])
            # 短行拍页：短行可能落在前页（p-001 目录文字也是短行），
            # 这里只验所有 short_lines 的页号都落在真实文件页号集合里，
            # 并且目标页 p-007（文件页 7 -> 0 基 6）承载的短行能被 from_qa 反查到。
            self.assertTrue(all(p in (0, 1, 4, 5, 6) for _k, p, _t in q["short_lines"]))
            self.assertTrue(os.path.exists(os.path.join(src, "p-007.png.json")))
            dqa = dec_sources.from_qa(os.path.join(out, "report.json"), src)
            keys = [e.get("page") for e in dqa.get("decisions") or []]
            self.assertIn("p-007.png", keys)

            # 页名非 p-NNN.png：警告可见、页码字段为空而不是猜 pi+1
            bad_src = os.path.join(root, "bad_ocr")
            os.makedirs(bad_src)
            jsonio.write(os.path.join(bad_src, "page-021.png.json"),
                         dict(name="page-021.png", w=1000, h=1400,
                              lines=[line("正文内容。", 250)]))
            with contextlib.redirect_stdout(io.StringIO()):
                _md, rep_u, _cl, pages_u = layout.build(
                    bad_src, dict(out_dir=out, review_dir="", title="t"))
            self.assertTrue(any(w["kind"] == "page_no_unknown"
                                for w in rep_u["review_warnings"]))
            self.assertEqual(rep_u["page_no_unknown"][0]["file"], "page-021.png")
            qu = qa.run(_md, pages_u, _cl, rep_u["bw"], rep_u["bh"])
            self.assertEqual(qu["page_no_unknown"][0]["name"], "page-021.png")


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


class TestQaShortLineCrossPage(unittest.TestCase):
    """页尾未完结跨页句首短字不误报 SHORT_LINE；其余 2×2 边界照常报告并穿透到 from_qa。"""

    def _ln(self, text, y=100, h=40):
        return {"t": text, "x0": 100, "x1": 900, "y0": y, "y1": y + h, "h": h, "w": 800, "s": 0.99}

    def test_short_line_cross_page_head_matrix_and_from_qa(self):
        import shutil
        import qa
        from decisions_core import sources as dec_sources

        pages = [
            {"idx": 0, "name": "p-001.png", "w": 1000, "h": 1400, "lines": []},
            {"idx": 1, "name": "p-002.png", "w": 1000, "h": 1400, "lines": []},
            {"idx": 2, "name": "p-003.png", "w": 1000, "h": 1400, "lines": []},
            {"idx": 3, "name": "p-004.png", "w": 1000, "h": 1400, "lines": []},
        ]
        cleaned = {
            # p-001: 多行正文页尾未完结「就像」+ 下一页有正文 -> 忽略；页中「因」-> 仍报
            0: [
                self._ln("这是一行正常的中文正文。", 100),
                self._ln("因", 160),
                self._ln("就像", 220),
            ],
            # p-002: 单行页短字「他」（即使下一页有正文）-> 仍报
            1: [self._ln("他", 100)],
            # p-003: 页尾带句末标点「找。」+ 下一页有正文 -> 仍报
            2: [
                self._ln("前面还有一行正常的正文。", 100),
                self._ln("找。", 160),
            ],
            # p-004: 全书最后一页页尾未完结「但」-> 仍报
            3: [
                self._ln("末页第一行正常正文。", 100),
                self._ln("但", 160),
            ],
        }
        got = [(pg, txt) for kind, pg, txt in qa.check_pages(pages, cleaned, 25.0, 40.0) if kind == "SHORT_LINE"]
        self.assertEqual(got, [(0, "因"), (1, "他"), (2, "找。"), (3, "但")])

        # 下一页为空页时，页尾未完结短字仍报
        cleaned_empty_next = {**cleaned, 1: []}
        got_empty = [(pg, txt) for kind, pg, txt in qa.check_pages(pages, cleaned_empty_next, 25.0, 40.0) if kind == "SHORT_LINE"]
        self.assertIn((0, "就像"), got_empty)

        # 下游穿透：from_qa 只收录页中真实短行，不包含被豁免的页尾句首「就像」
        tmp = tempfile.mkdtemp(prefix=".tmp-qa-short-")
        try:
            src = os.path.join(tmp, "ocr")
            os.makedirs(src, exist_ok=True)
            for p in pages:
                jsonio.write(os.path.join(src, p["name"] + ".json"),
                             dict(name=p["name"], w=1000, h=1400, lines=cleaned[p["idx"]]))
            q_rep = qa.run("测试正文", pages, cleaned, 25.0, 40.0)
            rep_path = os.path.join(tmp, "report.json")
            jsonio.write(rep_path, {"qa": q_rep})
            dec_doc = dec_sources.from_qa(rep_path, src)
            texts = [e.get("A") for e in dec_doc.get("decisions") or []]
            self.assertIn("因", texts)
            self.assertNotIn("就像", texts)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestStarNotesCrossPageCleanup(unittest.TestCase):
    """P1 #8b: 星号注接管页时，相邻页跨页引用被删除圈号 ID 的 subs 必须同步清理。"""

    def test_star_note_takeover_cleans_adjacent_cross_page_circle_ref(self):
        import shutil
        import layout
        import qa

        tmp = tempfile.mkdtemp(prefix=".tmp-star-cross-")
        try:
            src = os.path.join(tmp, "ocr")
            out = os.path.join(tmp, "out")
            os.makedirs(src, exist_ok=True)
            os.makedirs(out, exist_ok=True)
            # p-001: 正文末尾有圈号 ①，本页无注区（将跨页配对到 p-002 的注区）
            jsonio.write(os.path.join(src, "p-001.png.json"), {
                "name": "p-001.png", "w": 1000, "h": 1400,
                "lines": [
                    {"t": "这是一段足够长的正文内容用于建立字号基准①。", "x0": 100, "x1": 900, "y0": 200, "y1": 240, "h": 40, "w": 800, "s": 0.99},
                    {"t": "继续补充一段足够长的正文内容确保段落结构完整。", "x0": 100, "x1": 900, "y0": 260, "y1": 300, "h": 40, "w": 800, "s": 0.99},
                ],
            })
            # p-002: 正文含 * 标记 + 底部星号注区（接管该页，导致 p-002 的圈号注条目被移出）
            jsonio.write(os.path.join(src, "p-002.png.json"), {
                "name": "p-002.png", "w": 1000, "h": 1400,
                "lines": [
                    {"t": "第二页正文包含一个星号标记*并且足够长。", "x0": 100, "x1": 900, "y0": 200, "y1": 240, "h": 40, "w": 800, "s": 0.99},
                    {"t": "第二页第二行正常正文继续展开论述内容。", "x0": 100, "x1": 900, "y0": 260, "y1": 300, "h": 40, "w": 800, "s": 0.99},
                    {"t": "*这是星号脚注说明文字。", "x0": 100, "x1": 700, "y0": 1180, "y1": 1208, "h": 28, "w": 600, "s": 0.99},
                ],
            })
            # mock plan_notes 返回跨页圈号引用：p-001(pi=0) 引用了 p-002(pi=1) 的 fn1
            orig_extract = layout.extract_notes
            orig_plan = layout.plan_notes
            orig_star = layout.extract_star_notes
            try:
                layout.extract_notes = lambda _pages: {
                    1: [{"id": "fn1", "mark": "①", "text": "旧圈号注", "pi": 1}],
                }
                layout.plan_notes = lambda _notes, _cleaned: (
                    {(0, 0): [(20, 21, "fn1")]},
                    {},
                )
                layout.extract_star_notes = lambda _pages, _cleaned, _bw, _bh: (
                    {1: [{"id": "fn1", "mark": "*", "text": "星号注说明", "pi": 1}]},
                    {(1, 0): [(12, 13, "fn1")]},
                )
                with contextlib.redirect_stdout(io.StringIO()):
                    md, rep, cleaned, pages = layout.build(
                        src, dict(out_dir=out, review_dir="", title="t"))
            finally:
                layout.extract_notes = orig_extract
                layout.plan_notes = orig_plan
                layout.extract_star_notes = orig_star

            q = qa.run(md, pages, cleaned, rep["bw"], rep["bh"])
            fn_no_def = [x for x in (q.get("notes") or {}).get("issues") or [] if "FN_NO_DEF" in str(x)]
            self.assertEqual(fn_no_def, [], "星号注接管后不应残留跨页悬空 [^fnX]")
            # 正文中只应保留 1 个 [^fn1]（p-002 星号注），p-001 的旧跨页引用已被清掉
            self.assertEqual(md.count("[^fn1]"), 2)  # 1 个正文引用 + 1 个底部定义
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_apply_note_bindings_guards_invalid_body_y0(self):
        """P2 #16.4: 缺失/非数值/NaN body_y0 不崩 md 阶段，记入 unapplied，有效条目照常绑定。"""
        from layout import notes as ln_mod

        pages = [{"idx": 0, "name": "p-001.png"}]
        note_ok = {"id": "fn1", "mark": "①", "text": "有效注"}
        note_bad = {"id": "fn2", "mark": "②", "text": "坏坐标注"}
        notes = {0: [note_ok, note_bad]}
        orphan = {0: [note_ok, note_bad]}
        cleaned = {0: [{"y0": 200.0, "t": "正文锚点句。"}]}
        subs = {}
        unapplied = []
        k_bad = ln_mod.note_key(1, "②", "坏坐标注")
        k_ok = ln_mod.note_key(1, "①", "有效注")
        items = [
            {"key": k_bad, "body_page": 1, "page_basis": "file"},
            {"key": k_bad, "body_page": 1, "page_basis": "file", "body_y0": None},
            {"key": k_bad, "body_page": 1, "page_basis": "file", "body_y0": "not-a-num"},
            {"key": k_bad, "body_page": 1, "page_basis": "file", "body_y0": float("nan")},
            {"key": k_ok, "body_page": 1, "page_basis": "file", "body_y0": 200.0, "after_text": "锚点句"},
        ]
        applied = ln_mod.apply_note_bindings(pages, notes, subs, orphan, cleaned, items, unapplied=unapplied)
        self.assertEqual(applied, 1)
        self.assertEqual(len(unapplied), 4)
        self.assertTrue(all("body_y0" in u["reason"] for u in unapplied))
        self.assertEqual(subs[(0, 0)], [(5, 5, "fn1")])
