"""回填行定位、人工重新指定行与 WebUI 预览。"""
import os
from pathlib import Path
import tempfile
import unittest

import apply_decisions as ap
import decisions as dec
import jsonio
import lease
import paths
import run_mineru
from tests.test_webui import ServerCase, _mk_run


PAGE = "p-001.png"


def page_at(src, rows, page=1):
    name = "p-%03d.png" % page
    os.makedirs(src, exist_ok=True)
    jsonio.write(os.path.join(src, name + ".json"), {
        "name": name, "w": 1000, "h": 1400,
        "lines": [{"y0": y, "t": text, "region": "text"} for y, text in rows],
    })


class LocateTests(unittest.TestCase):
    def setUp(self):
        self.src = self.enterContext(tempfile.TemporaryDirectory())

    def plan(self, *entries):
        return ap.plan({"decisions": entries, "source": {"a": "ocr_fix"}}, self.src)[0]

    def test_block_idx_survives_sort_and_empty_block(self):
        page = run_mineru.convert({
            "extensions": {"docvortex_layout": {"pages": [{"width_pt": 300, "height_pt": 600}]}},
            "pages": [{"blocks": [
                {"type": "text", "bbox": [0, .5, 1, .6], "content": "正文"},
                {"type": "image", "bbox": [0, .7, 1, .8]},
                {"type": "index", "bbox": [0, .1, 1, .3], "content": [
                    {"type": "text", "content": "第一章"}, {"type": "text", "content": "第二章"}]},
            ]}],
        })[1]
        self.assertEqual([line["block_idx"] for line in page["lines"]], [2, 2, 0])
        for line in page["lines"]:
            region = page["regions"][line["block_idx"]]
            self.assertEqual(line["region"], region["cls"])

    def test_exact_and_unique_fallback(self):
        page_at(self.src, [(20, "不相关"), (30, "原文"), (40, "坐标正确"), (50, "新行")])
        items = self.plan(dec.make_decision(1, 20, "原文", "改后", "B"),
                          dec.make_decision(1, 40, "坐标正确", "修正", "B"),
                          dec.make_decision(1, 60, "旧行", "新行", "B"))
        self.assertEqual([(i["kind"], i["matched_by"], i["line"]["y0"]) for i in items],
                         [("apply", "text", 30), ("apply", "y0", 40), ("already", "text", 50)])
        self.assertIn("20.0→30.0", items[0]["reason"])

    def test_manual_c_already_present(self):
        page_at(self.src, [(10, "不同的行"), (80, "已校正")])
        item, = self.plan(dec.make_decision(1, 10, verdict="C", replacement="已校正"))
        self.assertEqual((item["kind"], item["matched_by"]), ("already", "text"))

    def test_rebind_not_counted_as_verdict_change(self):
        path = os.path.join(self.src, "decisions.json")
        e = dec.make_decision(1, 20, "原文", "目标", "B")
        rev = dec.write(path, dec.merge([e]))["revision"]
        res = dec.relocate(path, e["key"], "rebind", rev, y0=80)
        key = res["entry"]["key"]
        for verdict, locked in [("A", []), ("B", [key])]:
            res = dec.submit(path, [{"key": key, "verdict": verdict}], base_revision=res["revision"])
            self.assertTrue(res["ok"])
            self.assertEqual(res["escalated_l3"], locked)

    def test_coordinate_wins_over_shifted_entry(self):
        page_at(self.src, [(80, "同一句")])
        items = self.plan(dec.make_decision(1, 10, "同一句", "偏移", "B"),
                          dec.make_decision(1, 80, "同一句", "精确", "B"))
        self.assertEqual([it["kind"] for it in items], ["missing", "apply"])
        self.assertEqual(items[0]["diag"]["candidates"], [])

    def test_repeated_and_similar_are_only_suggestions(self):
        page_at(self.src, [(10, "相同原文"), (20, "其他"), (50, "相同原文"), (90, "相同原句")])
        for y, text, code, order in [(60, "相同原文", "y0_miss", [50, 10, 90]),
                                     (20, "相同原句。", "text_mismatch", [90, 10, 50])]:
            with self.subTest(code=code):
                it, = self.plan(dec.make_decision(1, y, text, "目标", "B"))
                self.assertEqual(it["kind"], "missing")
                diag = it["diag"]
                self.assertEqual(diag["code"], code)
                self.assertIn("OCR 源不同", "".join(diag["causes"]))
                self.assertEqual([c["y0"] for c in diag["candidates"]], order)
                self.assertEqual(set(diag["candidates"][0]), {"y0", "text", "sim", "dist"})

    def test_absent_coordinates_and_page(self):
        page_at(self.src, [(100, "新内容"), (140, "原文"), (180, "目标")])
        missing, missing_target, absent, invalid = self.plan(
            dec.make_decision(1, None, "原文", "目标未命中", "B", tag="m1"),
            dec.make_decision(1, None, "不存在原文", "目标", "B", tag="m2"),
            dec.make_decision(2, 10, "原文", "目标", "B"),
            dec.make_decision(3, 10, "原文", "目标", "B", status="invalid"),
        )
        self.assertEqual((missing["kind"], missing["diag"]["code"]), ("missing", "no_y0"))
        self.assertEqual((missing_target["kind"], missing_target["diag"]["code"]), ("missing", "no_y0"))
        self.assertIsNone(missing["diag"]["candidates"][0]["dist"])
        self.assertEqual(absent["diag"]["code"], "no_page")
        self.assertEqual((invalid["kind"], invalid["reason"]), ("skip", "已标记为失效"))

    def test_originals_win_when_unrelated_target_exists_on_page(self):
        # M1: 页面上别处恰有目标文本，但真正要改的原文行坐标漂移时，必须走 apply 而非 already
        page_at(self.src, [(10, "他进了屋子。"), (50, "他进了房间。")])
        item, = self.plan(dec.make_decision(1, 200, "他进了房间。", "他进了屋子。", "B"))
        self.assertEqual((item["kind"], item["matched_by"], item["line"]["y0"]), ("apply", "text", 50))

    def test_fallback_matrix_prefers_side_nearest_to_y0(self):
        """M1 四组合完整矩阵：A 侧与 B 侧同时命中时，按「谁离裁决 y0 更近」判。

        这里是本项目最容易出一半修复的地方——上一版把「already 优先」倒成「originals
        优先」，修掉了「该改的不改」，却造出「不该改的改了」（原行已应用、页上另有 A
        残留、坐标漂移超容差时会去改残留那行）。两个方向都必须有断言挡着。
        """
        T, S = "他进了屋子。", "他进了房间。"
        cases = [
            # (页上的行, 裁决 y0, 期望 kind, 期望命中 y0, 说明)
            ([(10, T), (50, S)], 200, "apply", 50, "两侧都在：原文更近 → 按原文定位"),
            ([(10, "别的行"), (50, T)], 200, "already", 50, "只有目标文本：此前已应用"),
            ([(10, "别的行"), (50, S)], 200, "apply", 50, "只有原文文本：按原文定位"),
            ([(10, "别的行"), (50, "另一些行")], 200, "missing", None, "两侧都没有"),
            ([(50, S), (200, T)], 202, "already", 200,
             "原行已应用 + 别处有 A 残留 + 漂移：必须 already 而非改残留行"),
            ([(10, S), (50, S)], 200, "missing", None, "页内两行文本相同：歧义不猜"),
            ([(50, S), (150, T)], 100, "missing", None, "A/B 等距：分不清就不动"),
        ]
        for rows, y0, kind, line_y0, why in cases:
            with self.subTest(why=why):
                page_at(self.src, rows)
                item, = self.plan(dec.make_decision(1, y0, S, T, "B"))
                self.assertEqual(item["kind"], kind, why)
                if line_y0 is None:
                    self.assertIsNone(item["line"], why)
                else:
                    self.assertEqual(item["line"]["y0"], line_y0, why)

    def test_relocate_collision_conflicts_and_invalid_round_trip(self):
        path = os.path.join(self.src, "decisions.json")
        e = dec.make_decision(1, 20, "原文", "目标", "B", need_line_confirm=True)
        rev = dec.write(path, dec.merge([e, dec.make_decision(1, 80)]))["revision"]
        token = lease.acquire(path, "人:小王")["token"]
        before = Path(path).read_bytes()
        for base, kind in [(rev - 1, "revision"), (rev, "lease")]:
            res = dec.relocate(path, e["key"], "rebind", base, y0=80)
            self.assertEqual(res["conflict"]["kind"], kind)
            self.assertEqual(Path(path).read_bytes(), before)
        res = dec.relocate(path, e["key"], "rebind", rev, y0=80, lease_token=token)
        self.assertEqual(res["revision"], rev + 1)
        entry = dec.read(path)["decisions"][0]
        self.assertEqual((entry["key"], entry["y0"], entry["by"]), (PAGE + "@80#2", 80, "人:小王"))
        self.assertFalse(entry.get("need_line_confirm"))
        res = dec.relocate(path, entry["key"], "invalidate", rev + 1, lease_token=token)
        self.assertEqual(res["revision"], rev + 2)
        doc = dec.read(path)
        self.assertEqual(dec.validate(doc), [])
        self.assertEqual(len(doc["decisions"][0]["history"]), 2)
        items, _ = ap.plan(doc, self.src)
        ap.writeback(doc, items, path)
        self.assertEqual(dec.read(path)["decisions"][0]["status"], "invalid")


class LocateRoutes(ServerCase):
    def test_preview_rebind_and_invalidate(self):
        root = _mk_run(self.tmp, "run-a", lines=1)
        src = paths.ocr_dir(root, "ocr_fix")
        page_at(src, [(y, "第%d行" % y) for y in range(1, 22)] + [(90, "原句。")])
        entries = [dec.make_decision(1, y, "第%d行" % y, "改%d行" % y, "B") for y in range(1, 21)]
        entries += [dec.make_decision(1, 40, "第21行", "新行", "B"),
                    dec.make_decision(1, 90, "原句", "目标", "B")]
        dec.write(paths.decisions_path(root), dec.merge(entries))
        base = "/api/runs/run-a/"
        preview, relocate = base + "apply/preview", base + "decisions/relocate"
        st, plan = self.jreq("POST", preview, {})
        self.assertEqual(st, 200)
        self.assertEqual(plan["counts"]["text_fallback"], 1)
        self.assertEqual(plan["items"][0]["matched_by"], "y0")
        miss = plan["items"][-1]
        self.assertEqual((miss["kind"], miss["page"], miss["want"]), ("missing", PAGE, "目标"))
        self.assertTrue(miss["diag"]["causes"])
        candidate = miss["diag"]["candidates"][0]
        for query in ("", "&src=ocr_fix"):
            st, data = self.jreq("GET", base + "page-lines?page=" + PAGE + query)
            self.assertEqual(st, 200, data)
            self.assertEqual((data["src"], len(data["lines"])), ("ocr_fix", 22))
            self.assertEqual(data["lines"][-1], {"y0": 90, "text": "原句。", "region": "text"})
        body = {"key": miss["key"], "action": "rebind", "base_revision": plan["revision"]}
        self.assertEqual(self.jreq("POST", relocate, body)[0], 400)
        body.update(y0=candidate["y0"], text=candidate["text"])
        st, res = self.jreq("POST", relocate, body)
        self.assertEqual((st, res["revision"]), (200, plan["revision"] + 1))
        self.assertEqual(self.jreq("POST", relocate, body)[0], 409)
        counts = self.jreq("POST", preview, {})[1]["counts"]
        self.assertEqual((counts["apply"], counts["missing"]), (22, 0))
        body.update(action="invalidate", base_revision=res["revision"])
        self.assertEqual(self.jreq("POST", relocate, body)[0], 200)
        self.assertEqual(self.jreq("POST", preview, {})[1]["counts"]["skip"], 1)

    def test_cross_page_rebind_and_invalid_clears_unlocated(self):
        import status as status_mod
        root = _mk_run(self.tmp, "run-b", lines=1)
        src = paths.ocr_dir(root, "ocr_fix")
        page_at(src, [(120, "自白闻名。")], page=1)
        page_at(src, [(120, "完全不同的正文")], page=2)
        u1 = dec.make_decision(2, None, "", "", "?", level="L3", note="未定位行：建议「自白」→「白白」", tag="u1")
        u2 = dec.make_decision(2, None, "", "", "?", level="L3", note="未定位行：误报项", tag="u2")
        rev = dec.write(paths.decisions_path(root), dec.merge([u1, u2]))["revision"]
        base = "/api/runs/run-b/"
        st, d0 = self.jreq("GET", base + "decisions")
        self.assertEqual((st, len(d0["unlocated"])), (200, 2))
        st, r1 = self.jreq("POST", base + "decisions/relocate", {
            "key": u1["key"], "action": "rebind", "page": "p-001.png",
            "y0": 120, "text": "自白闻名。", "base_revision": rev
        })
        self.assertEqual((st, r1["entry"]["page"], r1["entry"]["A"]), (200, "p-001.png", "自白闻名。"))
        st, r2 = self.jreq("POST", base + "decisions/relocate", {
            "key": u2["key"], "action": "invalidate", "base_revision": r1["revision"]
        })
        self.assertEqual(st, 200)
        st, d1 = self.jreq("GET", base + "decisions")
        self.assertEqual((st, len(d1["unlocated"]), d1["pending"]), (200, 0, 1))
        bst = status_mod.book_status(root)["decisions"]
        self.assertEqual((bst["unlocatable"], bst["pending"]), (0, 1))

    def test_audit_nearby_page_fallback_and_ambiguous_guard(self):
        import decisions_core.sources as src_mod
        work = os.path.join(self.tmp, "audit-near")
        page_at(work, [(200, "以《一个英国鸦片服用者的"), (260, "自白》闻名。")], page=1)
        page_at(work, [(200, "第八页正文没有这个词。")], page=8)
        audit_items = [{"pos": 100, "wrong": "自白", "right": "白白", "page": 8,
                        "ctx": "以《一个英国鸦片服用者的自白》闻名。"}]
        doc = src_mod.from_audit(audit_items, None, work)
        self.assertEqual(len(doc["decisions"]), 1)
        self.assertEqual((doc["decisions"][0]["page"], doc["decisions"][0]["y0"]), ("p-001.png", 260))

        # 多页完全相同的上下文时必须拒绝猜测，保持未定位
        page_at(work, [(200, "以《一个英国鸦片服用者的"), (260, "自白》闻名。")], page=2)
        doc2 = src_mod.from_audit(audit_items, None, work)
        self.assertIsNone(doc2["decisions"][0]["y0"])

    def test_invalid_and_rebound_survive_merge_and_submit_guard(self):
        import runs as runs_mod
        from bookflow_lib import stages as stages_mod
        path = os.path.join(self.tmp, "merge-invalid", "review", "decisions.json")
        u_inv = dec.make_decision(1, None, "原一", "改一", "?", level="L3", tag="inv")
        u_reb = dec.make_decision(1, None, "", "", "?", level="L3", tag="reb")
        p_norm = dec.make_decision(1, 10, "原正常", "改正常", "?")
        rev = dec.write(path, dec.merge([u_inv, u_reb, p_norm]))["revision"]
        r1 = dec.relocate(path, u_inv["key"], "invalidate", rev, actor="人:小王")
        r2 = dec.relocate(path, u_reb["key"], "rebind", r1["revision"], y0=80, text="自白闻名。", actor="人:小王")
        self.assertEqual(r2["entry"]["rebound_from"], [u_reb["key"]])

        # submit 禁止直接覆盖 invalid 条目，pending_decisions 排除 invalid
        sub = dec.submit(path, [{"key": u_inv["key"], "verdict": "B"}], base_revision=r2["revision"])
        self.assertFalse(sub["ok"])
        run_root = os.path.dirname(os.path.dirname(path))
        self.assertEqual(runs_mod.pending_decisions(run_root), (2, 3))

        # 重新生成同名旧候选再 merge，invalid 不复活，已重绑旧 tag 不重复生成
        fresh = dec.merge([
            dec.make_decision(1, None, "原一", "改一", "?", level="L3", tag="inv"),
            dec.make_decision(1, None, "", "", "?", level="L3", tag="reb"),
            dec.make_decision(1, 10, "原正常", "改正常", "?"),
        ])
        merged = stages_mod._merge_keep_status(dec.read(path), fresh)
        by_k = {e["key"]: e for e in merged["decisions"]}
        self.assertNotIn(u_reb["key"], by_k)
        self.assertIn(r2["entry"]["key"], by_k)
        self.assertEqual(by_k[u_inv["key"]]["status"], "invalid")
        self.assertEqual(by_k[u_inv["key"]]["by"], "人:小王")
