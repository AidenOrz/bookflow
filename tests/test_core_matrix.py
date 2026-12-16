"""核心决策核的参数化组合矩阵测试（纯标准库 unittest + subTest）。

集中覆盖 4 个多维高分叉决策核（均归 fast 层，不依赖 OCR/浏览器）：
1. `apply_decisions.plan()`：状态/verdict/多段开关 + 坐标漂移/同页A与B共存冲突/bound_text 矩阵
2. `decisions_core.collab`：submit 租约×revision并发矩阵、条目保护矩阵、快采/整组过滤穿透矩阵
3. `bookflow_lib.stages._merge_keep_status()`：旧态/判定/文本变动/冲突锁/rebound_from 合并与快采防误判穿透
4. `layout.toc.resolve_page_binding()` & `layout.notes.apply_note_bindings()`：去重页码冲突区与别名防重绑矩阵
"""
import datetime
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import apply_decisions as ad        # noqa: E402
import decisions as dec             # noqa: E402
import jsonio                       # noqa: E402
import lease as lease_mod           # noqa: E402
import pagedoc                      # noqa: E402
from bookflow_lib import stages     # noqa: E402
from layout import notes as lnotes  # noqa: E402
from layout import toc as ltoc      # noqa: E402


def _write_ocr_page(src_dir: str, page: str, lines: list[dict]) -> str:
    path = os.path.join(src_dir, page + ".json")
    doc = pagedoc.stamp(
        {"name": page, "w": 1000, "h": 1400, "lines": lines},
        pagedoc.producer("rapidocr", "3.10.0"),
    )
    jsonio.write(path, doc, indent=1)
    return path


class TestApplyDecisionsPlanMatrix(unittest.TestCase):
    """apply_decisions.plan() 的 verdict/status/多段开关与文本回退冲突矩阵。"""

    def test_verdict_status_and_segment_matrix(self):
        cases = [
            # (status, verdict, multi_seg, require_single, repl, want_kind)
            ("pending", "A", False, False, None, "skip"),
            ("pending", "?", False, False, None, "skip"),
            ("invalid", "B", False, False, None, "skip"),
            ("invalid", "C", False, False, "强制覆盖", "skip"),
            ("applied", "B", False, False, None, "apply"),  # plan 仅按页面当前行决定 apply/already
            ("pending", "B", False, False, None, "apply"),
            ("pending", "B", True, False, None, "apply"),
            ("pending", "B", True, True, None, "skip"),
            ("pending", "B", False, True, None, "apply"),
            ("pending", "C", True, True, "自定义整行", "apply"),
            ("pending", "C", False, False, "", "skip"),
        ]
        with tempfile.TemporaryDirectory(prefix=".tmp-matrix-ad-") as tmp:
            src = os.path.join(tmp, "ocr")
            os.makedirs(src, exist_ok=True)
            for idx, (st, verdict, multi_seg, req_single, repl, want_kind) in enumerate(cases):
                with self.subTest(idx=idx, status=st, verdict=verdict, multi=multi_seg, req_single=req_single):
                    pg = "p-%03d.png" % (idx + 1)
                    a_txt = "甲乙丙丁戊己"
                    b_txt = "甲乙丙_庚己" if not multi_seg else "甲X丙丁戊Y"
                    _write_ocr_page(src, pg, [{"x0": 10, "y0": 100.0, "x1": 500, "y1": 130.0, "t": a_txt, "s": 0.9}])
                    entry = dec.make_decision(pg, 100.0, A=a_txt, B=b_txt, verdict=verdict, replacement=repl, status=st)
                    doc = dec._doc([entry])
                    if req_single:
                        doc["match"]["require_single_segment"] = True
                    items, _ = ad.plan(doc, src)
                    self.assertEqual(len(items), 1)
                    self.assertEqual(items[0]["kind"], want_kind)

    def test_position_drift_and_ab_conflict_matrix(self):
        a_txt = "这是原始出错文本行"
        b_txt = "这是修正正确文本行"
        o_txt = "这是页面其他无关行"

        page_builders = {
            "only_A_unique": lambda y: [(y, a_txt)],
            "only_B_unique": lambda y: [(y, b_txt)],
            "both_closer_A": lambda _y: [(140.0, a_txt), (300.0, b_txt)],
            "both_closer_B": lambda _y: [(50.0, a_txt), (160.0, b_txt)],
            "both_equidistant": lambda _y: [(100.0, a_txt), (200.0, b_txt)],
            "dup_A": lambda _y: [(120.0, a_txt), (220.0, a_txt)],
            "other_only": lambda _y: [(100.0, o_txt)],
        }

        expected_by_y0 = {
            # exact=100.0, within_tol=100.8 (only single-line builders align at y=100.0)
            "exact": {
                "only_A_unique": ("apply", None),
                "only_B_unique": ("already", None),
                "both_closer_A": ("apply", None),
                "both_closer_B": ("already", None),
                "both_equidistant": ("apply", None),
                "dup_A": ("missing", "y0_miss"),
                "other_only": ("missing", "text_mismatch"),
            },
            "within_tol": {
                "only_A_unique": ("apply", None),
                "only_B_unique": ("already", None),
            },
            "drifted": {
                "only_A_unique": ("apply", None),
                "only_B_unique": ("already", None),
                "both_closer_A": ("apply", None),
                "both_closer_B": ("already", None),
                "both_equidistant": ("missing", "y0_miss"),
                "dup_A": ("missing", "y0_miss"),
                "other_only": ("missing", "y0_miss"),
            },
            "none": {k: ("missing", "no_y0") for k in page_builders},
        }
        decision_y0_for = {
            "exact": 100.0,
            "within_tol": 100.8,
            "drifted": 150.0,
            "none": None,
        }

        with tempfile.TemporaryDirectory(prefix=".tmp-matrix-drift-") as tmp:
            src = os.path.join(tmp, "ocr")
            os.makedirs(src, exist_ok=True)
            seq = 0
            for y0_mode, mapping in expected_by_y0.items():
                for page_case, (want_kind, want_code) in mapping.items():
                    for has_bound in (False, True):
                        if has_bound and y0_mode != "drifted":
                            continue
                        seq += 1
                        with self.subTest(y0_mode=y0_mode, page_case=page_case, bound=has_bound):
                            pg = "p-%03d.png" % seq
                            raw_lines = page_builders[page_case](100.0)
                            lines = [{"x0": 10, "y0": float(y), "x1": 500, "y1": float(y) + 25.0, "t": t, "s": 0.9}
                                     for y, t in raw_lines]
                            _write_ocr_page(src, pg, lines)
                            dec_y0 = 150.0 if (y0_mode == "exact" and page_case.startswith("both_closer")) else decision_y0_for[y0_mode]
                            if y0_mode == "exact" and page_case == "both_closer_A":
                                dec_y0 = 140.0
                            elif y0_mode == "exact" and page_case == "both_closer_B":
                                dec_y0 = 160.0
                            entry = dec.make_decision(pg, dec_y0, A=a_txt, B=b_txt, verdict="B")
                            if has_bound:
                                entry["bound_text"] = a_txt
                            items, pages = ad.plan(dec._doc([entry]), src)
                            it = items[0]
                            # 人工重绑 bound_text 存在时：仅禁止文本回退误 apply 到漂移原文；
                            # 仍允许 already（目标行本来就在）以外不走 apply。
                            eff_want = want_kind
                            if has_bound and page_case in ("only_A_unique", "both_closer_A"):
                                eff_want = "missing"
                            self.assertEqual(it["kind"], eff_want)
                            if eff_want == "missing" and want_code:
                                self.assertEqual(it["diag"]["code"], want_code)
                            if eff_want == "apply":
                                self.assertIsNotNone(it["line"])
                                it["line"]["t"] = it["new"]
                                jsonio.write(pages[pg][0], pages[pg][1], indent=1)
                                items2, _ = ad.plan(dec._doc([entry]), src)
                                # 若页面原先本就另有 1 行目标文本 B 且坐标超容差，写入后页面出现 2 行 B，
                                # 复核文本回退会因 targets 不唯一转为 missing；其余情况必定幂等命中 already。
                                want_after = "missing" if (y0_mode == "drifted" and page_case == "both_closer_A") else "already"
                                self.assertEqual(items2[0]["kind"], want_after)


class TestDecisionsCollabMatrix(unittest.TestCase):
    """decisions_core/collab 的并发租约矩阵、条目保护与快采/整组过滤矩阵。"""

    def _mk_collab_doc(self, tmp_dir: str, with_lease: str = "none") -> tuple[str, int, str]:
        path = os.path.join(tmp_dir, "decisions.json")
        ents = [
            dec.make_decision(
                "p-001.png", 100.0,
                A="已经第1行", B="己经第1行", verdict="?",
                note="词表判 B 对：A「已」最强词频 1 / B「己」最强词频 80",
            ),
            dec.make_decision(
                "p-001.png", 200.0,
                A="已经第2行", B="己经第2行", verdict="?",
                note="词表判 A 对：A「已」最强词频 90 / B「己」最强词频 2",
            ),
            dec.make_decision(
                "p-001.png", 300.0,
                A="已经第3行合并", B="己经第3行合并", verdict="?",
                note="多段差异合并（共2处，已转整行覆盖）；词表判 B 对：A「已」最强词频 1 / B「己」最强词频 80",
            ),
            dec.make_decision(
                "p-001.png", 400.0,
                A="已经第4行低比", B="己经第4行低比", verdict="?",
                note="词表判 B 对：A「已」最强词频 5 / B「己」最强词频 10",
            ),
            dec.make_decision(
                "p-002.png", 100.0,
                A="已经第5行人工锁", B="己经第5行人工锁", verdict="A",
                level="L3", note="锁定",
            ),
            dec.make_decision(
                "p-002.png", 200.0,
                A="已经第6行需整行", B="己经第6行需整行", verdict="?",
                need_line_confirm=True,
                note="词表判 B 对：A「已」最强词频 1 / B「己」最强词频 90",
            ),
            dec.make_decision(
                "p-002.png", 300.0,
                A="已经第7行失效", B="己经第7行失效", verdict="B",
                status="invalid",
                note="词表判 B 对：A「已」最强词频 1 / B「己」最强词频 90",
            ),
            dec.make_decision(
                "p-002.png", 400.0,
                A="已经，第8行标点", B="已经, 第8行标点", verdict="?",
                note="词表判 B 对：A「，」最强词频 1 / B「,」最强词频 50",
            ),
            dec.make_decision(
                "p-003.png", None,
                A="未定位第9行", B="未定位改9行", verdict="?", tag="u9",
                note="词表判 B 对：A「第」最强词频 1 / B「改」最强词频 80",
            ),
        ]
        ents[4]["conflict_locked"] = True
        doc = dec.merge(ents)
        if with_lease == "active_human":
            now = datetime.datetime.now().replace(microsecond=0)
            doc["lease"] = {
                "owner": "人:甲", "role": "human", "token": "tok-human",
                "since": now.isoformat(),
                "expires": (now + datetime.timedelta(minutes=30)).isoformat(),
                "ttl_minutes": 30,
            }
        elif with_lease == "expired_agent":
            doc["lease"] = {
                "owner": "agent:old", "role": "agent", "token": "tok-old",
                "since": "2020-01-01T00:00:00", "expires": "2020-01-01T01:00:00",
                "ttl_minutes": 60,
            }
        written = dec.write(path, doc)
        return path, dec.revision_of(written), jsonio.read_text(path)

    def test_submit_lease_and_revision_matrix(self):
        lease_modes = ("none", "own_token", "wrong_token", "missing_token", "expired")
        rev_modes = ("match", "stale")
        for lmode in lease_modes:
            for rmode in rev_modes:
                with self.subTest(lease_mode=lmode, rev_mode=rmode):
                    with tempfile.TemporaryDirectory(prefix=".tmp-matrix-sub-") as tmp:
                        lease_kind = "expired_agent" if lmode == "expired" else (
                            "none" if lmode == "none" else "active_human"
                        )
                        path, rev, before_raw = self._mk_collab_doc(tmp, with_lease=lease_kind)
                        tok = {
                            "none": None,
                            "own_token": "tok-human",
                            "wrong_token": "tok-bad",
                            "missing_token": None,
                            "expired": None,
                        }[lmode]
                        base_rev = rev if rmode == "match" else (rev - 1)
                        res = dec.submit(path, [{"key": "p-001.png@100", "verdict": "B"}],
                                         base_revision=base_rev, lease_token=tok, actor="人:乙")
                        if rmode == "stale":
                            self.assertFalse(res["ok"])
                            self.assertEqual(res["conflict"]["kind"], "revision")
                            self.assertEqual(jsonio.read_text(path), before_raw)
                        elif lmode in ("wrong_token", "missing_token"):
                            self.assertFalse(res["ok"])
                            self.assertEqual(res["conflict"]["kind"], "lease")
                            self.assertEqual(jsonio.read_text(path), before_raw)
                        else:
                            self.assertTrue(res["ok"], res)
                            self.assertEqual(res["changed"], 1)
                            self.assertEqual(res["revision"], rev + 1)

    def test_submit_entry_protection_and_force_l3_matrix(self):
        unloc_key = dec.key_of("p-003.png", None, "u9")
        cases = [
            # (key, verdict, repl, actor, force_l3, want_ok)
            ("p-001.png@100", "B", None, "agent:a1", False, True),
            ("p-002.png@300", "A", None, "人:校对", False, False),       # invalid 禁止直接改判
            ("p-002.png@100", "B", None, "agent:a1", False, False),     # conflict_locked 拦 agent
            ("p-002.png@100", "B", None, "agent:a1", True, True),       # force_l3 放行
            ("p-002.png@100", "B", None, "人:校对", False, True),       # human_prefix 直接放行
            (unloc_key, "B", None, "人:校对", False, False),            # y0 is None 拦 B
            (unloc_key, "C", "整行", "人:校对", False, False),          # y0 is None 拦 C
            (unloc_key, "A", None, "人:校对", False, True),             # y0 is None 允许 A
        ]
        for key, verdict, repl, actor, force_l3, want_ok in cases:
            with self.subTest(key=key, verdict=verdict, actor=actor, force_l3=force_l3):
                with tempfile.TemporaryDirectory(prefix=".tmp-matrix-prot-") as tmp:
                    path, rev, before_raw = self._mk_collab_doc(tmp)
                    upd = {"key": key, "verdict": verdict}
                    if repl is not None:
                        upd["replacement"] = repl
                    res = dec.submit(path, [upd], base_revision=rev, actor=actor, force_l3=force_l3)
                    self.assertEqual(res["ok"], want_ok, res)
                    if not want_ok:
                        self.assertEqual(jsonio.read_text(path), before_raw)

    def test_accept_confident_and_group_verdict_filter_matrix(self):
        for only in ("eyes", "noise", "all"):
            for dry_run in (True, False):
                with self.subTest(only=only, dry_run=dry_run):
                    with tempfile.TemporaryDirectory(prefix=".tmp-matrix-fast-") as tmp:
                        path, rev, before_raw = self._mk_collab_doc(tmp)
                        res = dec.accept_confident(path, base_revision=rev, min_ratio=10.0, only=only, dry_run=dry_run)
                        self.assertTrue(res["ok"], res)
                        # eyes 有 2 条（100->B, 200->A）；noise 有 1 条（p-002@400）；all=3
                        want_matched = {"eyes": 2, "noise": 1, "all": 3}[only]
                        self.assertEqual(res["matched"], want_matched, res)
                        sk = res["skipped_reasons"]
                        self.assertGreaterEqual(sk.get("unlocated", 0), 1)
                        self.assertGreaterEqual(sk.get("conflict_locked", 0), 1)
                        self.assertGreaterEqual(sk.get("need_line_confirm", 0), 1)
                        if only in ("eyes", "all"):
                            self.assertGreaterEqual(sk.get("merged_segments", 0), 1)
                            self.assertGreaterEqual(sk.get("below_min_ratio", 0), 1)
                        if dry_run:
                            self.assertEqual(res["changed"], 0)
                            self.assertEqual(jsonio.read_text(path), before_raw)
                        else:
                            self.assertEqual(res["changed"], want_matched)
                            after = dec.read(path)
                            by_k = {e["key"]: e for e in after["decisions"]}
                            # 确认合并段、invalid、conflict_locked、need_line_confirm 原样未改
                            self.assertEqual(by_k["p-001.png@300"]["verdict"], "?")
                            self.assertEqual(by_k["p-002.png@300"]["status"], "invalid")
                            self.assertEqual(by_k["p-002.png@100"]["verdict"], "A")
                            self.assertEqual(by_k["p-002.png@200"]["verdict"], "?")

        # apply_group_verdict 同样拦截所有受保护条目
        with tempfile.TemporaryDirectory(prefix=".tmp-matrix-grp-") as tmp:
            path, rev, _ = self._mk_collab_doc(tmp)
            gres = dec.apply_group_verdict(path, "已→己", "B", base_revision=rev, only="eyes", actor="人:甲")
            self.assertTrue(gres["ok"], gres)
            self.assertEqual(gres["changed"], 4)  # 100, 200, 300, 400 四条普通 eyes
            self.assertEqual(gres["skipped_reasons"].get("conflict_locked"), 1)
            self.assertEqual(gres["skipped_reasons"].get("need_line_confirm"), 1)
            self.assertEqual(gres["skipped_reasons"].get("unlocated"), 1)


class TestMergeKeepStatusMatrix(unittest.TestCase):
    """bookflow_lib.stages._merge_keep_status 组合矩阵与下游快采穿透检验。"""

    def test_merge_status_preservation_and_reset_matrix(self):
        for old_status in ("pending", "applied", "invalid"):
            for old_verdict in ("?", "A", "B", "C"):
                for text_changed in (False, True):
                    for locked in (False, True):
                        if old_status == "applied" and old_verdict == "?":
                            continue
                        with self.subTest(status=old_status, verdict=old_verdict, changed=text_changed, locked=locked):
                            old_e = dec.make_decision(
                                "p-001.png", 100.0,
                                A="旧原文已行", B="旧二版己行",
                                verdict=old_verdict,
                                replacement=("手写C整行" if old_verdict == "C" else None),
                                status=old_status,
                                level=("L3" if locked else "L1"),
                                note="词表判 A 对：A「已」最强词频 99 / B「己」最强词频 1",
                                occ={"line": 1, "col": 2, "ordinal": 1, "total": 1},
                                need_line_confirm=(old_status == "invalid"),
                            )
                            old_e["bound_text"] = "人工重绑文本"
                            if locked:
                                old_e["conflict_locked"] = True
                            old_e["by"] = "人:甲"

                            new_a = "新原文已行" if text_changed else "旧原文已行"
                            new_b = "新二版己行" if text_changed else "旧二版己行"
                            new_e = dec.make_decision(
                                "p-001.png", 100.0,
                                A=new_a, B=new_b, verdict="?",
                                note="词表判 B 对：A「已」最强词频 1 / B「己」最强词频 100",
                            )
                            merged = stages._merge_keep_status(dec._doc([old_e]), dec._doc([new_e]))
                            got = merged["decisions"][0]

                            if old_status == "invalid":
                                self.assertEqual(got["status"], "invalid")
                                self.assertEqual(got["A"], "旧原文已行")
                                self.assertEqual(got["verdict"], old_verdict)
                                self.assertEqual(got.get("bound_text"), "人工重绑文本")
                            elif text_changed:
                                if old_verdict in ("A", "B"):
                                    self.assertEqual(got["verdict"], "?")
                                    self.assertEqual(got["status"], "pending")
                                    # 必须保留新条目词频 note，不能被旧词频污染
                                    self.assertIn("B「己」最强词频 100", got["note"])
                                    # 下游穿透：喂给 accept_confident，结果应采纳新 note 的 B 而非旧 note 的 A
                                    with tempfile.TemporaryDirectory(prefix=".tmp-matrix-mpen-") as tmp:
                                        p = os.path.join(tmp, "decisions.json")
                                        d = dec.write(p, merged)
                                        if not locked:
                                            fc = dec.accept_confident(p, dec.revision_of(d), min_ratio=10.0, dry_run=True)
                                            self.assertEqual(fc["matched"], 1)
                                            self.assertEqual(fc["items"][0]["verdict"], "B")
                                else:
                                    # verdict == "C" 或 "?"
                                    self.assertEqual(got["verdict"], old_verdict)
                                    self.assertEqual(got["status"], "pending")
                            else:
                                self.assertEqual(got["verdict"], old_verdict)
                                want_st = old_status if old_status in ("applied",) else "pending"
                                self.assertEqual(got["status"], want_st)

                            if locked and old_status != "invalid":
                                self.assertTrue(got.get("conflict_locked"))
                                self.assertEqual(got.get("level"), "L3")

    def test_retired_rebound_key_not_resurrected(self):
        rebound = dec.make_decision("p-001.png", 120.0, A="A1", B="B1", verdict="B")
        rebound["rebound_from"] = ["p-001.png@100"]
        stale_new = dec.make_decision("p-001.png", 100.0, A="A0", B="B0", verdict="?")
        merged = stages._merge_keep_status(dec._doc([rebound]), dec._doc([rebound, stale_new]))
        self.assertEqual([e["key"] for e in merged["decisions"]], ["p-001.png@120"])


class TestPageBindingAndNotesMatrix(unittest.TestCase):
    """layout.toc.resolve_page_binding() 与 layout.notes.apply_note_bindings() 矩阵。"""

    def test_resolve_page_binding_conflict_matrix(self):
        def mk_pages(file_nos):
            return [
                {"idx": i, "name": (n if isinstance(n, str) else "p-%03d.png" % n)}
                for i, n in enumerate(file_nos)
            ]

        layouts = {
            "no_dedupe": mk_pages([1, 2, 3, 4, 5]),
            "mid_dedupe": mk_pages([1, 3, 4, 5]),      # 删掉 p2
            "front_dedupe": mk_pages([2, 3, 4, 5]),    # 删掉 p1
            "with_unknown": mk_pages([1, "scan_x.png", 4]),
            "dup_file": mk_pages([1, 2, 2, 3]),
        }
        # (layout, page_no, page_basis, want_idx)
        cases = [
            ("no_dedupe", 3, None, 2),
            ("no_dedupe", 3, "file", 2),
            ("no_dedupe", 9, "file", None),
            # mid_dedupe 重叠冲突区：file_no=3 在 idx=1，但 legacy_idx=3-1=2
            ("mid_dedupe", 3, None, None),
            ("mid_dedupe", 3, "file", 1),
            ("mid_dedupe", 2, None, None),      # 被删掉的 p2，禁止退回 legacy idx=1
            ("mid_dedupe", 2, "file", None),
            ("mid_dedupe", 5, None, 3),         # 超过 len(pages)=4，仅文件页号命中允许
            ("mid_dedupe", 5, "file", 3),
            ("front_dedupe", 3, None, None),
            ("front_dedupe", 3, "file", 1),
            ("front_dedupe", 1, "file", None),
            # 含非标准页名：file_no=2 找不到时禁止退回 legacy idx=1
            ("with_unknown", 2, None, None),
            ("with_unknown", 4, None, 2),
            ("with_unknown", 4, "file", 2),
            # 同页号重复两页 -> 拒猜
            ("dup_file", 2, None, None),
            ("dup_file", 2, "file", None),
            # 非法页码类型/边界
            ("no_dedupe", 0, "file", None),
            ("no_dedupe", -1, "file", None),
            ("no_dedupe", "3", "file", None),
            ("no_dedupe", True, "file", None),
        ]
        for lname, pno, basis, want_idx in cases:
            with self.subTest(layout=lname, page_no=pno, page_basis=basis):
                idx, err = ltoc.resolve_page_binding(layouts[lname], pno, page_basis=basis)
                self.assertEqual(idx, want_idx, msg=err)
                if want_idx is None:
                    self.assertIsInstance(err, str)
                    self.assertTrue(err)
                else:
                    self.assertIsNone(err)

    def test_apply_note_bindings_dedupe_alias_and_rebind_guard(self):
        # 构造中间去重书：pages=[p-001.png(idx0), p-003.png(idx1), p-004.png(idx2)]
        pages = [
            {"idx": 0, "name": "p-001.png"},
            {"idx": 1, "name": "p-003.png"},
            {"idx": 2, "name": "p-004.png"},
        ]
        base_cleaned = {
            0: [{"y0": 100.0, "t": "首页正文句子。"}],
            1: [{"y0": 100.0, "t": "第三页正文有锚点词，继续讨论。"}],
            2: [],
        }
        note_text = "这条是孤立脚注正文内容"
        k_file = lnotes.note_key(3, "*", note_text)
        k_legacy = lnotes.note_key(2, "*", note_text)  # pi=1 -> idx+1=2

        scenarios = [
            (
                "file_basis_and_dup_legacy_blocked",
                [
                    {"key": k_file, "body_page": 3, "page_basis": "file", "body_y0": 100.0, "after_text": "锚点词"},
                    {"key": k_legacy, "body_page": 3, "page_basis": "file", "body_y0": 100.0, "after_text": "锚点词"},
                ],
                1,
                ["同一注的新旧 key 别名"],
            ),
            (
                "no_basis_conflict_blocked",
                [
                    {"key": k_file, "body_page": 3, "body_y0": 100.0, "after_text": "锚点词"},
                ],
                0,
                ["两种解释"],
            ),
            (
                "empty_body_page_rows_unapplied",
                [
                    {"key": k_file, "body_page": 4, "page_basis": "file", "body_y0": 100.0},
                ],
                0,
                ["没有可用行"],
            ),
        ]
        for name, bind_items, want_applied, want_reason_substrings in scenarios:
            with self.subTest(scenario=name):
                orphan = {1: [{"id": "fn1", "n": 1, "mark": "*", "text": note_text}]}
                cleaned = {k: [dict(r) for r in v] for k, v in base_cleaned.items()}
                subs = {}
                unapplied = []
                got = lnotes.apply_note_bindings(pages, {}, subs, orphan, cleaned, bind_items, unapplied=unapplied)
                self.assertEqual(got, want_applied)
                self.assertEqual(len(unapplied), len(want_reason_substrings))
                for u, sub in zip(unapplied, want_reason_substrings):
                    self.assertIn(sub, u["reason"])
                if want_applied == 1:
                    self.assertEqual(len(subs.get((1, 0), [])), 1)


if __name__ == "__main__":
    unittest.main()
