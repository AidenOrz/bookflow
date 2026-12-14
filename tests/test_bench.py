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
    """合成脱敏测试集、结构指标、--compare 与 stdio 合规检查。"""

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

    def test_fixture_json_schema_and_metrics(self):
        """跑 --fixture --json 必须返回完整结构指标，且不污染 fixture 目录。"""
        r1 = self._run_main_json(["--fixture", "--json"])

        for key in (
            "elapsed_ms", "pages", "cjk_chars", "toc_entries", "matched",
            "notes", "regions", "qa_counts", "epub",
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
        # 只保留这一个哈希字段（`853cf4f` 当初把两个都删了，副作用见 M20）。
        # 留它是因为结构指标对「同长度换一个字」完全无感——那正是最该被闸门拦住的一类改动。
        self.assertIn("book_md_sha256", r1)
        self.assertNotIn("page_map_sha256", r1, "page_map 不是产物契约的一部分，不设哈希")

        # 确保 fixture 目录未残留输出物
        for dirty in ("report", "review", "out"):
            self.assertFalse(os.path.exists(os.path.join(bench.FIXTURE_DIR, dirty)))

    def test_compare_delta(self):
        """--compare 能正确对比相同基线与变化后的基线指标差值。"""
        base = self._run_main_json(["--fixture", "--json"])
        with tempfile.TemporaryDirectory(prefix=".tmp-bench-cmp-") as d:
            bp = os.path.join(d, "baseline.json")
            with open(bp, "w", encoding="utf-8") as f:
                json.dump(base, f, ensure_ascii=False)

            same = self._run_main_json(["--fixture", "--json", "--compare", bp])
            self.assertIn("compare", same)
            self.assertEqual(same["compare"]["book_md_unchanged"], True,
                             "同一份输入两次运行，正文必须逐字节相同")
            self.assertEqual(same["compare"]["delta"]["cjk_chars"], 0)
            self.assertEqual(same["compare"]["delta"]["pages"], 0)
            self.assertEqual(same["compare"]["delta"]["regions"], {
                "figures": 0, "tables": 0, "garbled_tables": 0,
            })

            mutated = dict(base)
            mutated["cjk_chars"] = base["cjk_chars"] - 10
            mp = os.path.join(d, "mutated.json")
            with open(mp, "w", encoding="utf-8") as f:
                json.dump(mutated, f, ensure_ascii=False)

            diff = self._run_main_json(["--fixture", "--json", "--compare", mp])
            self.assertEqual(diff["compare"]["delta"]["cjk_chars"], 10)

    def test_fixture_deterministic_metrics(self):
        """连续跑两次 --fixture --json，除耗时外全部结构指标必须完全一致。"""
        r1 = self._run_main_json(["--fixture", "--json"])
        r2 = self._run_main_json(["--fixture", "--json"])
        for k in ("pages", "cjk_chars", "toc_entries", "matched",
                  "notes", "regions", "qa_counts", "epub"):
            self.assertEqual(r1[k], r2[k], msg=k)

    def test_detects_same_length_character_change(self):
        """M20 的核心：字数不变、只换一个汉字，bench 必须能发现。

        这正是 `853cf4f` 删掉哈希之后丢掉的能力：结构指标在这种改动下全是 0，
        「改版面必跑 bench」的闸门等于虚设。
        """
        base = self._run_main_json(["--fixture", "--json"])
        self.assertTrue(base.get("book_md_sha256"), "bench 必须产出正文指纹")

        # 换一个字：字数、页数、目录条目数、注释数全都不变。
        orig_build = bench.layout.build
        def tampered(src=None, meta=None):
            md, rep, cleaned, pages = orig_build(src, meta)
            self.assertIn("符号", md, "fixture 里应有这个词，否则本用例测不到东西")
            # 同长度换字：「符号」->「符呺」，字数、页数、段落数全不变
            return md.replace("符号", "符呺", 1), rep, cleaned, pages
        with mock.patch.object(bench.layout, "build", side_effect=tampered):
            with tempfile.TemporaryDirectory(prefix=".tmp-bench-h-") as d:
                bp = os.path.join(d, "baseline.json")
                with open(bp, "w", encoding="utf-8") as f:
                    json.dump(base, f, ensure_ascii=False)
                changed = self._run_main_json(["--fixture", "--json", "--compare", bp])

        # 结构指标察觉不到
        self.assertEqual(changed["compare"]["delta"]["cjk_chars"], 0)
        self.assertEqual(changed["compare"]["delta"]["pages"], 0)
        # 但正文指纹必须不同
        self.assertNotEqual(changed["book_md_sha256"], base["book_md_sha256"])
        self.assertIs(changed["compare"]["book_md_unchanged"], False,
                      "同长度换字必须被判为正文已变")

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
        self.assertIn("校验错误 0", p_txt.stdout)


if __name__ == "__main__":
    unittest.main()
