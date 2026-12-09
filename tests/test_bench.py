"""bench.py 与 tests/fixtures/sample_book 的回归测试。"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import bench                    # noqa: E402
from tests._tiers import slow   # noqa: E402


class TestBenchFixtureAndMetrics(unittest.TestCase):
    """合成脱敏测试集、确定性哈希、--compare 与 stdio 合规检查。"""

    def _run_main_json(self, argv):
        buf = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = bench.main(argv)
        self.assertEqual(rc, 0, msg=err.getvalue())
        raw = buf.getvalue().strip()
        return json.loads(raw)

    def test_fixture_layout_and_size(self):
        """fixture 含 6-8 页、总体积 < 150 KB，且运行后不被污染。"""
        fix_dir = bench.FIXTURE_DIR
        self.assertTrue(os.path.isdir(fix_dir))
        ocr_dir = os.path.join(fix_dir, "work", "ocr_layout")
        pages_dir = os.path.join(fix_dir, "work", "pages")
        jsons = [f for f in os.listdir(ocr_dir) if f.endswith(".png.json")]
        pngs = [f for f in os.listdir(pages_dir) if f.endswith(".png")]
        self.assertGreaterEqual(len(jsons), 6)
        self.assertLessEqual(len(jsons), 8)
        self.assertEqual(len(jsons), len(pngs))

        total_bytes = 0
        for dp, _, fns in os.walk(fix_dir):
            for fn in fns:
                total_bytes += os.path.getsize(os.path.join(dp, fn))
        self.assertLess(total_bytes, 150 * 1024)

    def test_fixture_json_schema_and_deterministic_hashes(self):
        """两次跑 --fixture --json 必须返回完整字段且哈希完全一致。"""
        r1 = self._run_main_json(["--fixture", "--json"])
        r2 = self._run_main_json(["--fixture", "--json"])

        for key in (
            "elapsed_ms", "pages", "cjk_chars", "toc_entries", "matched",
            "notes", "regions", "qa_counts", "book_md_sha256", "page_map_sha256",
        ):
            self.assertIn(key, r1)

        self.assertIsInstance(r1["elapsed_ms"], (int, float))
        self.assertGreaterEqual(r1["elapsed_ms"], 0.0)
        self.assertEqual(r1["pages"], 7)
        self.assertGreater(r1["cjk_chars"], 200)
        self.assertEqual(r1["toc_entries"], 3)
        self.assertEqual(r1["matched"], 3)

        for nk in ("total", "linked", "orphan"):
            self.assertIn(nk, r1["notes"])
        self.assertGreaterEqual(r1["notes"]["linked"], 3)

        for rk in ("figures", "tables", "garbled_tables"):
            self.assertIn(rk, r1["regions"])
        self.assertGreaterEqual(r1["regions"]["tables"], 1)
        self.assertGreaterEqual(r1["regions"]["garbled_tables"], 1)
        self.assertEqual(r1["epub"]["validate_errors"], 0)

        self.assertEqual(len(r1["book_md_sha256"]), 64)
        self.assertEqual(len(r1["page_map_sha256"]), 64)
        self.assertEqual(r1["book_md_sha256"], r2["book_md_sha256"])
        self.assertEqual(r1["page_map_sha256"], r2["page_map_sha256"])

        # 确保 fixture 目录未残留输出物
        for dirty in ("report", "review", "out"):
            self.assertFalse(os.path.exists(os.path.join(bench.FIXTURE_DIR, dirty)))

    def test_compare_delta_and_hash_check(self):
        """--compare 能正确对比相同基线与变化后的基线。"""
        base = self._run_main_json(["--fixture", "--json"])
        with tempfile.TemporaryDirectory(prefix=".tmp-bench-cmp-") as d:
            bp = os.path.join(d, "baseline.json")
            with open(bp, "w", encoding="utf-8") as f:
                json.dump(base, f, ensure_ascii=False)

            same = self._run_main_json(["--fixture", "--json", "--compare", bp])
            self.assertIn("compare", same)
            self.assertEqual(same["compare"]["hashes_match"], {"book_md": True, "page_map": True})
            self.assertEqual(same["compare"]["delta"]["cjk_chars"], 0)
            self.assertEqual(same["compare"]["delta"]["pages"], 0)
            self.assertEqual(same["compare"]["delta"]["regions"], {
                "figures": 0, "tables": 0, "garbled_tables": 0,
            })

            mutated = dict(base)
            mutated["cjk_chars"] = base["cjk_chars"] - 10
            mutated["book_md_sha256"] = "0" * 64
            mp = os.path.join(d, "mutated.json")
            with open(mp, "w", encoding="utf-8") as f:
                json.dump(mutated, f, ensure_ascii=False)

            diff = self._run_main_json(["--fixture", "--json", "--compare", mp])
            self.assertFalse(diff["compare"]["hashes_match"]["book_md"])
            self.assertTrue(diff["compare"]["hashes_match"]["page_map"])
            self.assertEqual(diff["compare"]["delta"]["cjk_chars"], 10)

    def test_calls_utf8_stdio_and_error_codes(self):
        """main() 必须调用 stdio.utf8_stdio()，非法参数返回非零退出码。"""
        with mock.patch.object(bench.stdio, "utf8_stdio") as m_utf8:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bench.main(["--fixture", "--json"])
            self.assertEqual(rc, 0)
            m_utf8.assert_called_once()

        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bench.main(["--work", "does_not_exist_xyz"]), 2)
            self.assertEqual(bench.main(["--fixture", "--compare", "missing_baseline.json"]), 1)


@slow("CLI 子进程与 GBK 编码兼容性")
class TestBenchCliSubprocess(unittest.TestCase):
    def test_cli_fixture_json_and_text_under_gbk(self):
        """子进程在 GBK 默认编码下跑 --fixture 与 --fixture --json 不得炸 UnicodeEncodeError。"""
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "gbk"
        p_json = subprocess.run(
            [sys.executable, os.path.join(ROOT, "bench.py"), "--fixture", "--json"],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(p_json.returncode, 0, msg=p_json.stderr)
        data = json.loads(p_json.stdout)
        self.assertEqual(data["pages"], 7)

        p_txt = subprocess.run(
            [sys.executable, os.path.join(ROOT, "bench.py"), "--fixture"],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(p_txt.returncode, 0, msg=p_txt.stderr)
        self.assertIn("book_md_sha256", p_txt.stdout)


if __name__ == "__main__":
    unittest.main()
