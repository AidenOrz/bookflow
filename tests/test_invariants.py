"""全仓工程不变式守卫：原子写（jsonio）与子进程/终端 UTF-8 编码。

合并原 `test_smallfixes.py::TestWritesGoThroughJsonio` 与分散在
`test_pdf_robust.py` / `test_textlayer.py` 中的重复 `TestStdioEncoding`。
"""
import ast
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import typing
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import stdio       # noqa: E402
import textlayer   # noqa: E402
from tests._tiers import slow  # noqa: E402

PY = sys.executable


def _src_of(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


class TestWritesGoThroughJsonio(unittest.TestCase):
    def test_no_writer_uses_bare_open_or_double_constant(self):
        """产物写入一律走 jsonio（原子写 + 句柄即收），常量只定义一次。

        disagree.py 旧版三处 json.dump(obj, open(...))：句柄不收（Windows 上紧跟的
        改名/删除会 PermissionError），且没有原子写（中途崩就是半个 JSON）。
        audit / cmp_ocr 是同一个病根，一起钉住。
        """
        src = _src_of("disagree.py")
        self.assertNotIn("json.dump(", src)
        self.assertNotIn('open(a.out, "w"', src)
        self.assertNotIn('open(a.txt, "w"', src)
        self.assertIn("jsonio.write(", src)
        self.assertIn("jsonio.write_text(", src)

        for name in ("audit.py", "cmp_ocr.py"):
            with self.subTest(module=name):
                s = _src_of(name)
                self.assertNotIn("json.dump(", s)
                self.assertNotRegex(s, r'=\s*open\([^)]*"w"')
                self.assertNotRegex(s, r'^\s*open\([^)]*"w"[^)]*\)\.write\(')
                self.assertIn("jsonio.write(", s)

        # 同一个常量赋值两遍，早晚会有一次只改了其中一处
        hits = re.findall(r"^LEGACY_TABLE\s*=", _src_of("apply_decisions.py"), re.M)
        self.assertEqual(len(hits), 1, "LEGACY_TABLE 重复赋值 %d 次" % len(hits))


class TestStdioEncoding(unittest.TestCase):
    """Windows 默认 GBK 编码下打印非 GBK 字符与子进程 UTF-8 输出守卫。"""

    # 真书里出现的、GBK 编不进去的字符（逐个实测过）
    NON_GBK = "ÜÉç∅∀∃₁₂äï"

    @slow("cli")
    def test_non_gbk_chars_and_stdio_survive(self):
        """先证明这些字符确实不在 GBK 里，再证明装了 utf8_stdio 之后打得出来。"""
        for ch in self.NON_GBK:
            with self.subTest(ch=ch):
                with self.assertRaises(UnicodeEncodeError):
                    ch.encode("gbk")

        code = ("import sys; sys.path.insert(0, %r); import stdio; "
                "stdio.utf8_stdio(); "
                "print(%r)" % (ROOT, self.NON_GBK))
        cp = subprocess.run([PY, "-c", code], stdout=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace")
        self.assertEqual(cp.returncode, 0, "打印非 GBK 字符不许让进程失败")
        self.assertEqual(cp.stdout.strip(), self.NON_GBK)

    def test_entry_points_and_fallback(self):
        """每个打印用户文本的脚本都要在入口调一次；实在拿不走 UTF-8 时退化成 ?。"""
        need = ["repair.py", "audit.py", "disagree.py", "apply_decisions.py",
                "make_review.py", "cmp_ocr.py", "check_epub.py", "cover.py",
                "make_md.py", "make_epub.py", "run_layout.py", "run_ocr.py",
                "run_ocr2.py", "status.py", "review_sheet.py", "lease.py",
                "decisions.py"]
        for name in need:
            with self.subTest(script=name):
                src = _src_of(name)
                self.assertIn("stdio.utf8_stdio()", src,
                              "%s 必须在入口调 stdio.utf8_stdio()" % name)

        # textlayer._utf8_stdio 这个名字有调用方在用，不能删
        self.assertTrue(callable(textlayer._utf8_stdio))

        # errors="replace" 兜底：老终端拿不走 UTF-8 也只是显示成 ?，不许抛
        buf = io.BytesIO()
        stream = io.TextIOWrapper(buf, encoding="gbk", errors="replace")
        stream.write("Ü")
        stream.flush()
        self.assertEqual(buf.getvalue(), b"?")

    @slow("cli")
    def test_stdout_is_utf8_when_captured(self):
        """bookflow 用 encoding="utf-8" 捕获子进程 stdout，验证中文可读。"""
        script = os.path.join(ROOT, "textlayer.py")
        code = ("import sys; sys.path.insert(0, %r); import textlayer; "
                "textlayer._utf8_stdio(); print('\\u6587\\u5b57\\u5c42\\uff1a12 \\u9875')"
                % ROOT)
        cp = subprocess.run([PY, "-c", code], stdout=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace")
        self.assertTrue(cp.stdout.startswith("文字层：12 页"),
                        "子进程 stdout 必须能被 UTF-8 正确解码，实际=%r" % cp.stdout)
        self.assertTrue(os.path.exists(script))

    def test_reconfigure_tolerates_redirected_streams(self):
        """测试里 stdout 被 redirect 成 StringIO（没有 reconfigure）时不能炸。"""
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            textlayer._utf8_stdio()      # 不该抛异常
            print("ok")
        self.assertEqual(buf.getvalue().strip(), "ok")


def _iter_prod_py():
    for dp, dn, fn in os.walk(ROOT):
        dn[:] = [d for d in dn if d not in (".git", "runs", "__pycache__", ".venv", "venv", "node_modules", "tests")]
        for f in sorted(fn):
            if f.endswith(".py") and not f.startswith(".tmp-"):
                rel = os.path.relpath(os.path.join(dp, f), ROOT).replace("\\", "/")
                yield rel, os.path.join(dp, f)


class TestArchitectureInvariants(unittest.TestCase):
    """架构级单一事实源与无副作用守卫（防止规则回流成多头散落）。"""

    def test_status_predicates_not_duplicated(self):
        """裁决 status 枚举判定必须经由 decisions_core.schema，禁止在外部散写。"""
        allow_list = {"decisions_core/schema.py", "contracts.py"}
        allow_cmp = {"decisions_core/schema.py"}
        for rel, full in _iter_prod_py():
            with open(full, encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src, filename=rel)
            for node in ast.walk(tree):
                if rel not in allow_list and isinstance(node, (ast.Tuple, ast.List, ast.Set)):
                    vals = {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
                    if "invalid" in vals and "applied" in vals:
                        self.fail("%s:%s 重新定义了含 invalid+applied 的状态集合" % (rel, getattr(node, "lineno", 0)))
                if rel not in allow_cmp and isinstance(node, ast.Compare):
                    has_invalid = any(isinstance(c, ast.Constant) and c.value == "invalid"
                                      for c in [node.left, *node.comparators])
                    if has_invalid:
                        self.fail("%s:%s 手写与 'invalid' 的比较，请改用 decisions_core.schema 谓词"
                                  % (rel, getattr(node, "lineno", 0)))

    def test_ocr_dir_priority_not_hardcoded_elsewhere(self):
        """OCR 候选目录优先级清单只允许集中在少数基础设施模块中定义。"""
        allowed = {
            "bookflow_lib/textlayer_ops.py",
            "bookflow_lib/sources.py",
            "paths.py",
            "runs.py",
            "tools/migrate_layout.py",
            "webui/crops.py",
            "imaging.py",
        }
        ocr_names = {"ocr_layout", "ocr_merged", "ocr_mineru", "ocr_text", "ocr_fix"}
        for rel, full in _iter_prod_py():
            if rel in allowed:
                continue
            with open(full, encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
                    vals = {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
                    if len(vals & ocr_names) >= 3:
                        self.fail("%s:%s 硬编码了 OCR 目录列表 %r，请改走 textlayer_ops/sources"
                                  % (rel, getattr(node, "lineno", 0), sorted(vals & ocr_names)))

    def test_resolve_ocr_source_has_no_print_or_exit(self):
        """纯函数选源器 resolve_ocr_source 不得包含 print() 或 sys.exit() 副作用。"""
        src = _src_of("bookflow_lib/sources.py")
        tree = ast.parse(src, filename="bookflow_lib/sources.py")
        fn = next((n for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef) and n.name == "resolve_ocr_source"), None)
        self.assertIsNotNone(fn)
        for sub in ast.walk(fn):
            if isinstance(sub, ast.Call):
                if isinstance(sub.func, ast.Name) and sub.func.id == "print":
                    self.fail("resolve_ocr_source:%s 不允许调用 print()" % sub.lineno)
                if (isinstance(sub.func, ast.Attribute) and sub.func.attr == "exit"
                        and isinstance(sub.func.value, ast.Name) and sub.func.value.id == "sys"):
                    self.fail("resolve_ocr_source:%s 不允许调用 sys.exit()" % sub.lineno)

    def test_review_sheet_does_not_import_webui(self):
        """单向分层守卫：CLI 工具 review_sheet.py 不得反向导入 webui 或 server。"""
        src = _src_of("review_sheet.py")
        tree = ast.parse(src, filename="review_sheet.py")
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in ("webui", "server"):
                        self.fail("review_sheet.py:%s 不允许导入 %s" % (node.lineno, alias.name))
            elif isinstance(node, ast.ImportFrom):
                mod = (node.module or "").split(".")[0]
                if mod in ("webui", "server"):
                    self.fail("review_sheet.py:%s 不允许导入 %s" % (node.lineno, node.module))

    def test_contracts_stage_status_covers_manifest_and_missing(self):
        """contracts.StageStatus 必须覆盖 manifest.STATUSES 及无记录时的 'missing'。"""
        import contracts
        import manifest

        allowed = set(typing.get_args(contracts.StageStatus))
        self.assertTrue(set(manifest.STATUSES).issubset(allowed))
        with tempfile.TemporaryDirectory() as td:
            self.assertIn(manifest.stage_status(td, "ocr"), allowed)
            self.assertIn("missing", allowed)


if __name__ == "__main__":
    unittest.main()
