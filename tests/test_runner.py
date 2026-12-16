"""tests/run.py 与 tests/_tiers.py 的自测试（统一输出 + 快慢分级）。"""
import contextlib
import io
import json
import os
import sys
import unittest
import warnings
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests import run as test_run  # noqa: E402
from tests._tiers import FAST, SLOW, slow, slow_reason, tier_of  # noqa: E402


class TestTierMarkers(unittest.TestCase):
    def test_default_is_fast(self):
        class C(unittest.TestCase):
            def test_x(self):
                pass
        self.assertEqual(tier_of(C("test_x")), FAST)
        self.assertEqual(slow_reason(C("test_x")), "")

    def test_class_and_method_overrides(self):
        @slow("http")
        class Base(unittest.TestCase):
            def test_a(self):
                pass

        class Child(Base):
            @slow("cli")
            def test_b(self):
                pass

        self.assertEqual(tier_of(Child("test_a")), SLOW)
        self.assertEqual(slow_reason(Child("test_a")), "http")
        self.assertEqual(tier_of(Child("test_b")), SLOW)
        self.assertEqual(slow_reason(Child("test_b")), "cli")


class TestRunnerSelectionAndOutput(unittest.TestCase):
    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = test_run.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_fast_slow_partition_matches_all(self):
        rc_a, out_a, _ = self._run_cli(["--all", "--list", "--json"])
        rc_f, out_f, _ = self._run_cli(["--fast", "--list", "--json"])
        rc_s, out_s, _ = self._run_cli(["--slow", "--list", "--json"])
        self.assertEqual((rc_a, rc_f, rc_s), (0, 0, 0))
        a = json.loads(out_a)
        f = json.loads(out_f)
        s = json.loads(out_s)
        self.assertEqual(a["schema"], "bookflow.test_plan")
        self.assertGreater(f["total"], 0)
        self.assertGreater(s["total"], 0)
        self.assertEqual(f["total"] + s["total"], a["total"])

    def test_server_case_is_slow_and_pure_unit_is_fast(self):
        rc, out, _ = self._run_cli(["--fast", "--list", "--json", "tests.test_webui"])
        self.assertEqual(rc, 0)
        plan = json.loads(out)
        # test_webui 不起 HTTP 服务的纯单元/文件测试：
        # TestSanitize (1) + TestCollabViewUnit (1) + TestReportQa (4) = 6
        self.assertEqual(plan["total"], 6)
        self.assertGreater(plan["tier_counts"][SLOW], 20)

    def test_normalize_target_accepts_paths_and_bare_names(self):
        self.assertEqual(test_run._normalize_target("tests/test_runner.py"), "tests.test_runner")
        self.assertEqual(test_run._normalize_target("test_runner.py"), "tests.test_runner")
        self.assertEqual(test_run._normalize_target("test_runner"), "tests.test_runner")

    def test_unmatched_keyword_exits_2(self):
        rc, out, _ = self._run_cli(["--json", "-k", "definitely_no_such_test_xyz"])
        self.assertEqual(rc, 2)
        doc = json.loads(out)
        self.assertFalse(doc["ok"])
        self.assertEqual(doc["total"], 0)

    def test_json_output_is_pure_and_captures_failure_logs(self):
        class Synthetic(unittest.TestCase):
            def test_noisy_pass(self):
                print("noisy-stdout-should-be-buffered")
                sys.stderr.write("noisy-stderr-should-be-buffered\n")

            def test_fail_with_logs(self):
                print("diag-stdout-on-fail")
                sys.stderr.write("diag-stderr-on-fail\n")
                self.fail("boom")

        suite = unittest.TestSuite([Synthetic("test_noisy_pass"), Synthetic("test_fail_with_logs")])
        res = test_run.UnifiedResult(stream=None, verbose=False, buffer=True)
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            suite.run(res)
        self.assertEqual(buf_out.getvalue(), "", "缓冲模式下通过测试不应污染 stdout")
        self.assertEqual(buf_err.getvalue(), "", "缓冲模式下不应直接写 stderr")
        report = test_run._build_report("fast", ["a", "b"], {FAST: 2, SLOW: 0}, res, 0.01, 5)
        self.assertFalse(report["ok"])
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["failed"], 1)
        self.assertEqual(len(report["failures"]), 1)
        f = report["failures"][0]
        self.assertIn("diag-stdout-on-fail", f["stdout"])
        self.assertIn("diag-stderr-on-fail", f["stderr"])
        self.assertIn("boom", f["traceback"])


class TestRuntimeGuardAndGate(unittest.TestCase):
    def test_runtime_guard_strict_vs_non_strict(self):
        import runtime_guard

        with mock.patch.dict(os.environ, {"BOOKFLOW_STRICT": "1"}):
            self.assertTrue(runtime_guard.is_strict())
            with self.assertRaises(runtime_guard.BookflowInvariantError):
                runtime_guard.invariant(False, "bad state", context="unit")

        with mock.patch.dict(os.environ, {"BOOKFLOW_STRICT": "0"}):
            self.assertFalse(runtime_guard.is_strict())
            with warnings.catch_warnings(record=True) as rec:
                warnings.simplefilter("always")
                ok = runtime_guard.invariant(False, "bad state", context="unit")
            self.assertFalse(ok)
            self.assertTrue(any(issubclass(w.category, runtime_guard.BookflowInvariantWarning) for w in rec))

    def test_runtime_guard_manifest_and_review_checks(self):
        import runtime_guard

        with mock.patch.dict(os.environ, {"BOOKFLOW_STRICT": "1"}):
            runtime_guard.check_manifest_doc({"schema_version": 1, "stages": {"ocr": {"status": "ok"}}})
            with self.assertRaises(runtime_guard.BookflowInvariantError):
                runtime_guard.check_manifest_doc({"schema_version": 1, "stages": {"ocr": {"status": "bogus"}}})

            runtime_guard.check_review_item("toc_overrides", {"action": "bind", "page": 2, "page_basis": "file"})
            with self.assertRaises(runtime_guard.BookflowInvariantError):
                runtime_guard.check_review_item("toc_overrides", {"action": "bind", "page": 2})

            with self.assertRaises(runtime_guard.BookflowInvariantError):
                runtime_guard.check_review_item("note_bindings", {"action": "bind", "body_page": 2})

    def test_gate_and_no_strict_cli_flags(self):
        args = test_run.parse_args(["--gate", "--json", "--no-strict", "-k", "lease"])
        self.assertTrue(args.gate)
        self.assertTrue(args.json)
        self.assertTrue(args.no_strict)
        self.assertEqual(args.keyword, ["lease"])


if __name__ == "__main__":
    unittest.main()
