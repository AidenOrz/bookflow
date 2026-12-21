"""基于 Hypothesis 的属性测试与协同状态机模糊测试（fast 层）。

专治手工样例容易遗漏的组合死角：
1. apply_decisions.plan()：多行共存 / 坐标漂移 / invalid / no_y0 组合幂等与零误伤；
2. decisions 协同状态机：人/Agent 并发提交、L3 锁定、rebind/invalidate、合并与幂等写盘；
3. layout.toc.resolve_page_binding()：去重书 1..len(pages) 重叠冲突区的双向防错绑。
"""
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import apply_decisions as ap         # noqa: E402
import decisions as dec              # noqa: E402
import pagedoc                       # noqa: E402
from bookflow_lib import stages      # noqa: E402
from decisions_core import schema    # noqa: E402
from layout.toc import resolve_page_binding  # noqa: E402

_HAS_HYPOTHESIS = bool(importlib.util.find_spec("hypothesis"))
if _HAS_HYPOTHESIS:
    from hypothesis import given, settings, strategies as st
    from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
else:  # pragma: no cover - 无 hypothesis 环境优雅 skip
    class RuleBasedStateMachine:  # type: ignore[no-redef]
        pass

    def given(*_a, **_kw):
        return lambda f: f

    def settings(*_a, **_kw):
        return lambda f: f

    def invariant(*_a, **_kw):
        return lambda f: f

    def rule(*_a, **_kw):
        return lambda f: f

    class _DummySt:
        def __getattr__(self, _name):
            return lambda *a, **kw: None

    st = _DummySt()  # type: ignore[assignment]


_TEXT_POOL = ["甲原文", "乙目标", "丙文本", "丁替换", "戊内容"]


@unittest.skipUnless(_HAS_HYPOTHESIS, "未安装 hypothesis")
class TestApplyPlanProperties(unittest.TestCase):
    """攻击 apply_decisions.plan() 的多行、坐标漂移与失效组合。"""

    @settings(max_examples=60, deadline=None, derandomize=True)
    @given(
        line_texts=st.lists(st.sampled_from(_TEXT_POOL), min_size=1, max_size=6),
        verdict=st.sampled_from(["A", "B", "C", "?"]),
        status=st.sampled_from(["pending", "invalid"]),
        a_text=st.sampled_from(_TEXT_POOL),
        b_text=st.sampled_from(_TEXT_POOL),
        c_text=st.sampled_from(["丁替换", "新整行"]),
        y_mode=st.sampled_from(["none", "exact0", "drift_near", "drift_far"]),
    )
    def test_plan_invariants_and_idempotency(
        self, line_texts, verdict, status, a_text, b_text, c_text, y_mode
    ):
        with tempfile.TemporaryDirectory() as td:
            lines = [
                {"x0": 40, "y0": float(100 + i * 80), "x1": 500, "y1": float(140 + i * 80), "t": txt, "s": 0.98}
                for i, txt in enumerate(line_texts)
            ]
            doc_page = {"name": "p-001.png", "w": 600, "h": 1000, "lines": lines}
            pagedoc.stamp(doc_page, pagedoc.producer("rapidocr-repair"))
            pagedoc.write(os.path.join(td, "p-001.png.json"), doc_page)

            if y_mode == "none":
                y0 = None
            elif y_mode == "exact0":
                y0 = 100.0
            elif y_mode == "drift_near":
                y0 = 100.5
            else:
                y0 = 999.0

            entry = dec.make_decision(
                "p-001.png",
                y0,
                A=a_text,
                B=b_text,
                verdict=verdict,
                replacement=(c_text if verdict == "C" else None),
                status=status,
                tag=("u1" if y0 is None else ""),
            )
            dec_doc = dec._doc([entry])
            items, pages = ap.plan(dec_doc, td)
            self.assertEqual(len(items), 1)
            it = items[0]

            # 不变量 1：invalid 永远 skip
            if status == "invalid":
                self.assertEqual(it["kind"], "skip")
                return

            # 不变量 2：y0 is None 绝不允许自动 apply
            if y0 is None:
                self.assertNotEqual(it["kind"], "apply")

            # 不变量 3：missing 必带完整结构化 diag
            if it["kind"] == "missing":
                diag = it.get("diag") or {}
                self.assertTrue(diag.get("code"))
                self.assertTrue(isinstance(diag.get("causes"), list) and diag["causes"])
                self.assertLessEqual(len(diag.get("candidates") or []), 3)

            # 不变量 4：apply 后写盘必须只改命中行，且二次 plan 幂等为 already
            if it["kind"] == "apply":
                target_line = it["line"]
                target_idx = next(i for i, ln in enumerate(pages["p-001.png"][1]["lines"]) if ln is target_line)
                before_others = [
                    ln["t"] for i, ln in enumerate(pages["p-001.png"][1]["lines"]) if i != target_idx
                ]
                changed_pages, _ = ap.apply_items(items, pages, td, no_backup=True)
                self.assertEqual(changed_pages, 1)
                after_doc = pagedoc.read(os.path.join(td, "p-001.png.json"))
                after_others = [
                    ln["t"] for i, ln in enumerate(after_doc["lines"]) if i != target_idx
                ]
                self.assertEqual(before_others, after_others, "apply 不得误改同页其他行")

                items2, _ = ap.plan(dec_doc, td)
                self.assertEqual(items2[0]["kind"], "already", "应用后二次 plan 必须幂等收敛为 already")


if _HAS_HYPOTHESIS:
    class DecisionsMachine(RuleBasedStateMachine):
        """协同裁决表状态机：人/Agent 并发提交、L3 锁定、失效与合并。"""

        def __init__(self):
            super().__init__()
            self.tmp = tempfile.mkdtemp(prefix=".tmp-sm-prop-")
            self.path = os.path.join(self.tmp, "decisions.json")
            self.entries_spec = [
                ("p-001.png", 100.0, "原文一", "候选一", ""),
                ("p-001.png", 200.0, "原文二", "候选二", ""),
                ("p-002.png", None, "未定位A", "未定位B", "u1"),
            ]
            init = dec._doc([
                dec.make_decision(p, y, A=a, B=b, verdict="?", tag=tag)
                for p, y, a, b, tag in self.entries_spec
            ])
            dec.write(self.path, init)
            self.prev_rev = dec.revision_of(dec.read(self.path))
            self.invalid_keys: set[str] = set()
            self.locked_keys: set[str] = set()

        def teardown(self):
            shutil.rmtree(self.tmp, ignore_errors=True)

        def _cur_keys(self):
            return [e["key"] for e in dec.read(self.path)["decisions"]]

        @rule(idx=st.integers(min_value=0, max_value=2),
              verdict=st.sampled_from(["A", "B", "C", "?"]),
              is_human=st.booleans(),
              force_l3=st.booleans())
        def submit_verdict(self, idx, verdict, is_human, force_l3):
            doc = dec.read(self.path)
            items = doc["decisions"]
            if idx >= len(items):
                return
            e = items[idx]
            key = e["key"]
            rev = dec.revision_of(doc)
            actor = "人:测试员" if is_human else "agent:bot"
            repl = "手工整行" if verdict == "C" else None
            was_locked = bool(e.get("conflict_locked"))
            was_invalid = schema.is_invalid(e)

            res = dec.submit(
                self.path,
                [{"key": key, "verdict": verdict, "replacement": repl}],
                base_revision=rev,
                actor=actor,
                force_l3=force_l3,
            )
            if was_invalid:
                self.assertFalse(res["ok"])
                self.assertTrue(res["errors"])
            elif was_locked and (not is_human) and (not force_l3) and verdict != e.get("verdict"):
                self.assertTrue(res["errors"], "agent 未传 force_l3 时不得覆盖 conflict_locked")

            after = dec.read(self.path)
            for ae in after["decisions"]:
                if ae.get("conflict_locked"):
                    self.locked_keys.add(ae["key"])
                if schema.is_invalid(ae):
                    self.invalid_keys.add(ae["key"])

        @rule(idx=st.integers(min_value=0, max_value=2))
        def invalidate_entry(self, idx):
            doc = dec.read(self.path)
            items = doc["decisions"]
            if idx >= len(items):
                return
            e = items[idx]
            rev = dec.revision_of(doc)
            res = dec.relocate(self.path, e["key"], "invalidate", rev, actor="人:测试员")
            if res["ok"]:
                self.invalid_keys.add(e["key"])

        @rule(idx=st.integers(min_value=0, max_value=2),
              new_y0=st.sampled_from([150.0, 250.0, 350.0]))
        def rebind_entry(self, idx, new_y0):
            doc = dec.read(self.path)
            items = doc["decisions"]
            if idx >= len(items):
                return
            e = items[idx]
            if any(x["key"] == schema.key_of("p-001.png", new_y0) for x in items):
                return
            rev = dec.revision_of(doc)
            res = dec.relocate(
                self.path, e["key"], "rebind", rev,
                page="p-001.png", y0=new_y0, text=e.get("A") or "重绑正文", actor="人:测试员",
            )
            if res["ok"]:
                # 若曾失效后重绑，重绑成功会离开失效集合并迁到新主键
                self.invalid_keys.discard(e["key"])

        @rule(change_ab=st.booleans())
        def merge_new_candidates(self, change_ab):
            old_doc = dec.read(self.path)
            new_entries = [
                dec.make_decision(
                    p, y,
                    A=(a + "改" if change_ab else a),
                    B=b,
                    verdict="?",
                    tag=tag,
                )
                for p, y, a, b, tag in self.entries_spec
            ]
            merged = stages._merge_keep_status(old_doc, dec._doc(new_entries))
            dec.write(self.path, merged)

        @rule()
        def idempotent_write(self):
            doc = dec.read(self.path)
            r0 = dec.revision_of(doc)
            out = dec.write(self.path, doc)
            self.assertEqual(dec.revision_of(out), r0, "零改动写盘不得推高 revision")

        @invariant()
        def invariant_decisions_integrity(self):
            doc = dec.read(self.path)
            self.assertEqual(dec.validate(doc), [])
            rev = dec.revision_of(doc)
            self.assertGreaterEqual(rev, self.prev_rev)
            self.prev_rev = rev

            items = doc["decisions"]
            loc = sum(1 for e in items if schema.is_locatable(e))
            inv = sum(1 for e in items if schema.is_invalid(e))
            unloc = sum(1 for e in items if not schema.is_invalid(e) and not schema.is_locatable(e))
            self.assertEqual(len(items), loc + unloc + inv)

            cur_invalid = {e["key"] for e in items if schema.is_invalid(e)}
            self.assertTrue(
                self.invalid_keys.issubset(cur_invalid),
                "已失效条目不得复活或丢失: expected %r in %r" % (self.invalid_keys, cur_invalid),
            )

        def assertEqual(self, a, b, msg=None):
            if a != b:
                raise AssertionError(msg or f"{a!r} != {b!r}")

        def assertTrue(self, expr, msg=None):
            if not expr:
                raise AssertionError(msg or "expected True")

        def assertFalse(self, expr, msg=None):
            if expr:
                raise AssertionError(msg or "expected False")

        def assertGreaterEqual(self, a, b, msg=None):
            if not (a >= b):
                raise AssertionError(msg or f"{a!r} < {b!r}")


@unittest.skipUnless(_HAS_HYPOTHESIS, "未安装 hypothesis")
class TestDecisionsStateMachine(unittest.TestCase):
    def test_stateful_decisions_lifecycle(self):
        from hypothesis.stateful import run_state_machine_as_test
        run_state_machine_as_test(
            DecisionsMachine,
            settings=settings(max_examples=25, stateful_step_count=15, deadline=None, derandomize=True),
        )


@unittest.skipUnless(_HAS_HYPOTHESIS, "未安装 hypothesis")
class TestPageBindingProperties(unittest.TestCase):
    """攻击 resolve_page_binding 在去重跳号与重叠冲突区上的防错绑不变量。"""

    @settings(max_examples=80, deadline=None, derandomize=True)
    @given(
        file_nos=st.lists(st.integers(min_value=1, max_value=20), min_size=2, max_size=10, unique=True).map(sorted),
        query_page=st.integers(min_value=1, max_value=22),
    )
    def test_file_basis_and_legacy_conflict_guards(self, file_nos, query_page):
        pages = [{"idx": i, "name": "p-%03d.png" % no} for i, no in enumerate(file_nos)]
        expected_file_idx = file_nos.index(query_page) if query_page in file_nos else None
        legacy_idx = query_page - 1 if 0 <= query_page - 1 < len(pages) else None

        # 显式 page_basis="file"：绝不退回 legacy idx+1
        got_idx, why = resolve_page_binding(pages, query_page, page_basis="file")
        if expected_file_idx is not None:
            self.assertEqual((got_idx, why), (expected_file_idx, None))
        else:
            self.assertIsNone(got_idx)
            self.assertTrue(why)

        # 无 page_basis 的旧人工件：若落在重叠冲突区且 file_idx != legacy_idx，绝不静默绑错
        got_old, why_old = resolve_page_binding(pages, query_page, page_basis=None)
        if expected_file_idx is not None and legacy_idx is not None and expected_file_idx != legacy_idx:
            self.assertIsNone(got_old)
            self.assertIn("两种解释", why_old)
        elif expected_file_idx is None:
            self.assertIsNone(got_old)
            self.assertTrue(why_old)
        else:
            self.assertEqual((got_old, why_old), (expected_file_idx, None))


if __name__ == "__main__":
    unittest.main()
