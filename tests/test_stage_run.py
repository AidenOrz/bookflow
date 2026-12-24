"""runs.stage_runnable 的回归测试：未跑阶段「点了会不会当场失败」。

这些用例针对两个**实测**的界面缺陷：

1. progress.js 原来只给已跑过的阶段画按钮，所有未跑阶段在界面上是死行；
2. 补上按钮还不够——runs/sengguan（《中国僧官制度史》）的 verify 是真的跑不了：
   它的文字层 usable=false（每页平均 10.0 个汉字），ocr_text 里一页 JSON 都没有，
   点下去只会 sys.exit("verify 需要先跑 textlayer 阶段")。那行报错说明缺什么文件，
   不说明这本书**永远**跑不出来。所以理由必须先算出来、先显示出来。

所以这里除了验 (bool, reason) 的取值，还验两件容易被顺手破坏的事：

- test_unrunnable_does_not_dirty_status：算「能不能跑」是**只读**的，不能顺手
  把 status 从 missing 改成别的，也不能写 manifest.json；
- test_never_raises：这条路径挂在 /api/state 的渲染链上，遇到坏 JSON、
  权限问题、run 不存在，都必须退化成「不可运行 + 一句理由」，不许抛。

运行：python -X utf8 -m unittest discover -s tests
"""
import argparse
import contextlib
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import bookflow              # noqa: E402
import decisions as dec      # noqa: E402
import jsonio                # noqa: E402
import manifest as mf        # noqa: E402
import paths                 # noqa: E402
import runs                  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "webui"))
import server as ws          # noqa: E402
from tests._tiers import slow  # noqa: E402

# 与 runs/sengguan/work/ocr_text/_textlayer.meta 里的原文同形：判「理由有没有原文」
# 要靠一个**只可能来自 meta** 的片段，不能只匹配我们自己拼的那半句。
TL_REASON = ("每页平均只有 10.0 个汉字（阈值 50）：文字层要么是纯扫描件（实测 0），"
             "要么只剩页眉/页码（实测 10 汉字/页）")


def _pages_json(d, names):
    """在目录 d 里造若干页级 JSON（只造文件名，内容与本判定无关）。"""
    os.makedirs(d, exist_ok=True)
    for n in names:
        jsonio.write(os.path.join(d, n), {"name": n, "lines": []}, indent=1)


def _mk_tiered(base, name):
    root = os.path.join(base, name)
    paths.ensure_tiered(root)
    return root


def _textlayer_meta(root, usable, reason):
    p = paths.ocr_dir(root, "ocr_text", create=True)
    jsonio.write(os.path.join(p, "_textlayer.meta"),
                 {"usable": usable, "reason": reason, "kept_pages": 0}, indent=1)
    return p


def _stage(root, name):
    for st in runs.stage_list(root):
        if st["stage"] == name:
            return st
    raise AssertionError("阶段不存在：%s" % name)


class _TmpCase(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix=".tmp-stagerun-")
        self.addCleanup(shutil.rmtree, self.d, True)

    def run_root(self, name="book-a"):
        return _mk_tiered(self.d, name)


class TestVerify(unittest.TestCase):
    """verify 需要 A 侧（文字层）与 B 侧（ocr_fix）都有页 JSON。"""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix=".tmp-stagerun-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.root = _mk_tiered(self.d, "sengguan")
        _pages_json(paths.ocr_dir(self.root, "ocr_fix", create=True),
                    ["p-001.png.json", "p-002.png.json"])

    def test_textlayer_side_blocks_with_reason(self):
        """A 侧（文字层）缺失的三种形态，理由要各不相同。

        最要紧的是「跑过了但不可用」：只说「先跑文字层」会让人去重跑，
        而重跑只会再得到一次 usable=false。所以必须把 meta 里的原文理由
        和「为什么这一侧是必需品」一起写出来。
        """
        # 1) 压根没跑过：理由指向「先跑文字层」，不复制 meta 文案
        ok, why = runs.stage_runnable(self.root, "verify")
        self.assertFalse(ok)
        self.assertIn("文字层", why)
        self.assertNotIn("汉字", why)

        # 2) 跑过了，结论是不可用：带 meta 原文 + 说明 A 侧为什么必需
        _textlayer_meta(self.root, False, TL_REASON)
        ok, why = runs.stage_runnable(self.root, "verify")
        self.assertFalse(ok)
        self.assertIn("汉字", why)
        self.assertIn(TL_REASON.split("：")[0], why)
        self.assertIn("文字层", why)
        self.assertIn("A 侧", why)

    def test_both_sides_ready_and_b_side_missing(self):
        """两侧齐了才能跑；A 侧齐了但缺 ocr_fix 时理由要指向 B 侧。"""
        tl = _textlayer_meta(self.root, True, "350/350 页有文字，每页平均 620.0 个汉字")
        _pages_json(tl, ["p-001.png.json", "p-002.png.json"])
        ok, why = runs.stage_runnable(self.root, "verify")
        self.assertTrue(ok, why)
        self.assertEqual(why, "")

        # B 侧缺失：理由要指向 ocr_fix，不能笼统说「跑不了」
        shutil.rmtree(paths.ocr_dir(self.root, "ocr_fix"), ignore_errors=True)
        ok, why = runs.stage_runnable(self.root, "verify")
        self.assertFalse(ok)
        self.assertIn("ocr_fix", why)

    def test_stage_list_carries_flags(self):
        _textlayer_meta(self.root, False, TL_REASON)
        st = _stage(self.root, "verify")
        self.assertFalse(st["can_run"])
        self.assertIn("汉字", st["why_not"])
        # 只加字段：原有用例靠的 status 仍是 missing
        self.assertEqual(st["status"], "missing")
        self.assertTrue(st["inferred"])


class TestRenderAndTextlayer(_TmpCase):
    def test_render_needs_a_pdf_from_any_source(self):
        """render 的判据只有一个：找得到源 PDF。三种来源都要认。

        manifest.input.pdf 是**相对 run 根**的路径（manifest.py:rel），不是仓库相对；
        它指向的文件消失后不能算能跑（I1 那个悬空 PDF）；WebUI 上传落点
        input/<book-id>/source.pdf 也算有源（此时 manifest 还是空的）。
        """
        root = self.run_root()
        ok, why = runs.stage_runnable(root, "render")
        self.assertFalse(ok)
        self.assertIn("没有源 PDF", why)

        # manifest 记着的相对路径
        pdf = os.path.join(root, "src", "book.pdf")
        os.makedirs(os.path.dirname(pdf))
        open(pdf, "wb").close()
        mf.set_input(root, pdf=pdf)
        self.assertEqual(mf.read(root)["input"]["pdf"], "src/book.pdf")
        self.assertTrue(runs.stage_runnable(root, "render")[0])

        # WebUI 上传落点同样算有源（此时 manifest 里还没有 input.pdf）
        up = self.run_root("uploaded")
        with mock.patch.object(paths, "repo_root", lambda: self.d):
            dst = os.path.join(paths.input_dir("uploaded", create=True), "source.pdf")
            open(dst, "wb").close()
            ok, why = runs.stage_runnable(up, "render")
        self.assertTrue(ok, why)

    def test_manifest_pdf_that_no_longer_exists_is_not_runnable(self):
        """I1 的悬空 PDF：manifest 记着、盘上没了，不能算能跑。"""
        root = self.run_root()
        mf.set_input(root, pdf=os.path.join(self.d, "gone.pdf"))
        ok, why = runs.stage_runnable(root, "render")
        self.assertFalse(ok)
        self.assertIn("没有源 PDF", why)

    def test_textlayer_needs_pdf_and_poppler_in_that_order(self):
        """文字层的两条前置要按顺序判：没 PDF 时说 PDF，有 PDF 时才说 poppler。

        顺序反了会误导人——先去装 poppler，装完发现还是跑不了。
        """
        root = self.run_root()
        ok, why = runs.stage_runnable(root, "textlayer")
        self.assertFalse(ok)
        self.assertIn("没有源 PDF", why)

        pdf = os.path.join(root, "b.pdf")
        open(pdf, "wb").close()
        mf.set_input(root, pdf=pdf)
        with mock.patch.object(runs.shutil, "which", lambda _n: None):
            ok, why = runs.stage_runnable(root, "textlayer")
        self.assertFalse(ok)
        self.assertIn("pdftotext", why)

        with mock.patch.object(runs.shutil, "which", lambda _n: "C:/poppler/pdftotext.exe"):
            ok, why = runs.stage_runnable(root, "textlayer")
        self.assertTrue(ok, why)


class TestChain(_TmpCase):
    """上游产物决定下游能不能跑：这条链上任何一环都不能假定「目录在 = 产物在」。"""

    def test_each_stage_needs_its_upstream_artifact(self):
        """上游产物决定下游能不能跑：这条链上任何一环都不能假定「目录在 = 产物在」。

        逐段验：OCR 要页图、修复要 ocr、版面要 ocr_fix（没有就退回 ocr）、
        Markdown 要任一 OCR 目录有页 JSON（空目录不算）。
        """
        root = self.run_root()
        # 空目录：每一环都不可跑，且理由指向它的**直接上游**（不能笼统说「跑不了」）
        for stage, upstream in (("ocr", "渲染"), ("repair", "OCR"),
                                ("layout", "修复"), ("md", "OCR")):
            with self.subTest(stage=stage):
                ok, why = runs.stage_runnable(root, stage)
                self.assertFalse(ok)
                self.assertIn(upstream, why)

        # 补页图 -> OCR 可跑
        open(os.path.join(paths.pages_dir(root, create=True), "p-001.png"), "wb").close()
        self.assertTrue(runs.stage_runnable(root, "ocr")[0])

        # 补 ocr 页 JSON -> 修复可跑；版面分析退回 ocr 读，也算可跑（不是死按钮）
        _pages_json(paths.ocr_dir(root, "ocr", create=True), ["p-001.png.json"])
        self.assertTrue(runs.stage_runnable(root, "repair")[0])
        self.assertTrue(runs.stage_runnable(root, "layout")[0])
        # 有了 ocr_fix 之后仍然可跑（两种情况都要认）
        _pages_json(paths.ocr_dir(root, "ocr_fix", create=True), ["p-001.png.json"])
        self.assertTrue(runs.stage_runnable(root, "layout")[0])

        # md 认任一 OCR 目录：只有 ocr_text 有页也该认
        self.assertTrue(runs.stage_runnable(root, "md")[0])
        _pages_json(paths.ocr_dir(root, "ocr_text", create=True), ["p-001.png.json"])
        self.assertTrue(runs.stage_runnable(root, "md")[0])

    def test_empty_dirs_and_flat_layout_are_handled(self):
        """两个容易判错的形状：目录在但一页没有（O5 那种状态）不能当有产物；
        旧书是 flat 布局（pages/ 直接躺在 run 根），不能因为写死 work/ 就判成没页图。"""
        root = self.run_root()
        for name in ("ocr_layout", "ocr_fix", "ocr", "ocr_text"):
            os.makedirs(paths.ocr_dir(root, name, create=True), exist_ok=True)
        self.assertFalse(runs.stage_runnable(root, "md")[0], "空目录不算有产物")
        _pages_json(paths.ocr_dir(root, "ocr_layout"), ["p-001.png.json"])
        self.assertTrue(runs.stage_runnable(root, "md")[0])

        flat = os.path.join(self.d, "flatbook")
        os.makedirs(os.path.join(flat, "pages"))
        open(os.path.join(flat, "pages", "p-001.png"), "wb").close()
        _pages_json(os.path.join(flat, "ocr"), ["p-001.png.json"])
        self.assertEqual(paths.layout_of(flat), paths.LAYOUT_FLAT)
        self.assertTrue(runs.stage_runnable(flat, "ocr")[0])
        self.assertTrue(runs.stage_runnable(flat, "repair")[0])
        self.assertTrue(runs.stage_runnable(flat, "md")[0])


class TestReportStages(_TmpCase):
    def test_audit_and_epub_need_book_md(self):
        root = self.run_root()
        for name in ("audit", "epub"):
            ok, why = runs.stage_runnable(root, name)
            self.assertFalse(ok, name)
            self.assertIn("book.md", why)
        rep = paths.report_dir(root, create=True)
        with open(os.path.join(rep, "book.md"), "w", encoding="utf-8") as f:
            f.write("# 第一章\n")
        self.assertTrue(runs.stage_runnable(root, "audit")[0])
        self.assertTrue(runs.stage_runnable(root, "epub")[0])

    def test_epub_rejects_empty_book_md(self):
        """stage_epub 对 0 字节的 book.md 直接 sys.exit，界面必须同口径。"""
        root = self.run_root()
        rep = paths.report_dir(root, create=True)
        open(os.path.join(rep, "book.md"), "wb").close()
        self.assertTrue(runs.stage_runnable(root, "audit")[0])
        ok, why = runs.stage_runnable(root, "epub")
        self.assertFalse(ok)
        self.assertIn("非空", why)


class TestNeverRaises(_TmpCase):
    def test_degenerate_inputs_never_raise(self):
        """它站在 /api/state 的渲染链上：未知阶段、run 不存在、OSError
        都必须退化成「不可运行 + 一句理由」，绝不抛。"""
        root = self.run_root()
        ok, why = runs.stage_runnable(root, "prune")
        self.assertFalse(ok)
        self.assertIn("prune", why)

        ok, why = runs.stage_runnable(os.path.join(self.d, "no-such-run"), "verify")
        self.assertFalse(ok)
        self.assertTrue(why)

        with mock.patch.object(runs.paths, "work_dir", side_effect=OSError("盘掉了")):
            ok, why = runs.stage_runnable(root, "ocr")
        self.assertFalse(ok)
        self.assertIn("盘掉了", why)

    def test_corrupt_manifest_and_meta(self):
        """manifest 与 _textlayer.meta 都是元数据：坏了只能退化成「不可运行」，不能抛。"""
        root = self.run_root()
        with open(paths.manifest_path(root), "w", encoding="utf-8") as f:
            f.write("{ 这不是 JSON")
        p = paths.ocr_dir(root, "ocr_text", create=True)
        with open(os.path.join(p, "_textlayer.meta"), "w", encoding="utf-8") as f:
            f.write("{ 也不是")
        for name in runs.mf.STAGES:
            ok, why = runs.stage_runnable(root, name)
            self.assertIsInstance(ok, bool, name)
            self.assertIsInstance(why, str, name)
        self.assertFalse(runs.stage_runnable(root, "verify")[0])


class TestReadOnly(_TmpCase):
    def test_unrunnable_does_not_dirty_status(self):
        """算「能不能跑」是只读操作：status 必须还是 missing，manifest 不能被写。"""
        root = self.run_root()
        before = json.dumps(mf.read(root), sort_keys=True, ensure_ascii=False)
        st = _stage(root, "verify")
        self.assertFalse(st["can_run"])
        self.assertEqual(st["status"], "missing")
        after = json.dumps(mf.read(root), sort_keys=True, ensure_ascii=False)
        self.assertEqual(before, after)
        self.assertFalse(os.path.exists(paths.manifest_path(root)))

    def test_summary_keeps_existing_fields(self):
        """只加字段：既有键一个都不能少（webui/API.md 已冻结）。"""
        root = self.run_root()
        _pages_json(paths.ocr_dir(root, "ocr", create=True), ["p-001.png.json"])
        s = runs.summary("book-a", repo=self.d)
        self.assertEqual([x["stage"] for x in s["stages"]], list(mf.STAGES))
        for st in s["stages"]:
            for k in ("stage", "status", "at", "count", "detail", "inferred"):
                self.assertIn(k, st)
            self.assertIsInstance(st["can_run"], bool)
            self.assertIsInstance(st["why_not"], str)
            if st["can_run"]:
                self.assertEqual(st["why_not"], "")
        # 进度口径没被这次改动带偏
        self.assertEqual(s["progress"]["total"], len(mf.STAGES))

    def test_summary_tolerant_of_garbage_input(self):
        self.assertIsNone(runs.summary("../../etc", repo=self.d))
        self.assertIsNone(runs.summary("no-such-book", repo=self.d))


@slow("http")
class TestStateApi(unittest.TestCase):
    """起真实 ThreadingHTTPServer，验 /api/state 的 **JSON 里**带 can_run/why_not。

    不 mock 路由：前端读的就是这一份响应，字段没进 JSON 等于界面还是没有。
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix=".tmp-stagerun-api-")
        cls._old_root = ws.ROOT
        ws.ROOT = cls.tmp
        cls.httpd = ws.ThreadingHTTPServer(("127.0.0.1", 0), ws.Handler)
        cls.httpd.daemon_threads = True
        cls.port = cls.httpd.server_address[1]
        cls.th = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.th.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        ws.ROOT = cls._old_root
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        for n in os.listdir(self.tmp):
            p = os.path.join(self.tmp, n)
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.remove(p)

    def _state(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request("GET", "/api/state")
            r = conn.getresponse()
            raw = r.read()
            self.assertEqual(r.status, 200)
            return json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    def test_state_stages_carry_can_run_and_why_not(self):
        root = _mk_tiered(self.tmp, "run-a")
        _pages_json(paths.ocr_dir(root, "ocr_fix", create=True), ["p-001.png.json"])
        _textlayer_meta(root, False, TL_REASON)

        d = self._state()
        self.assertEqual([r["id"] for r in d["runs"]], ["run-a"])
        stages = {s["stage"]: s for s in d["runs"][0]["stages"]}
        self.assertEqual(list(stages), list(mf.STAGES))
        for name, st in stages.items():
            self.assertIsInstance(st["can_run"], bool, name)
            self.assertIsInstance(st["why_not"], str, name)
        # 未跑 + 跑不了：状态仍是 missing，但理由已经在 JSON 里，前端画得出来
        self.assertEqual(stages["verify"]["status"], "missing")
        self.assertFalse(stages["verify"]["can_run"])
        self.assertIn("汉字", stages["verify"]["why_not"])
        # 没有源 PDF：render 也不该给活按钮，理由要能直接显示在行内
        self.assertFalse(stages["render"]["can_run"])
        self.assertIn("没有源 PDF", stages["render"]["why_not"])

    def test_state_reports_runnable_after_upload(self):
        """上传过 PDF 的书：render/textlayer 立刻变成能跑（manifest 还没写）。"""
        root = _mk_tiered(self.tmp, "book-b")
        with mock.patch.object(paths, "repo_root", lambda: self.tmp):
            dst = os.path.join(paths.input_dir("book-b", create=True), "source.pdf")
            open(dst, "wb").close()
            d = self._state()
        stages = {s["stage"]: s for s in d["runs"][0]["stages"]}
        self.assertTrue(stages["render"]["can_run"], stages["render"]["why_not"])
        self.assertEqual(stages["render"]["why_not"], "")
        self.assertFalse(stages["ocr"]["can_run"])



@slow("cli")
class TestPdfIdentityGuard(unittest.TestCase):
    """换书名不同内容的 PDF 后，不许复用旧产物（P1）。

    实测通道：WebUI 上传会覆盖 input/<book-id>/source.pdf，而 run 目录按 book-id
    复用。旧代码里 stage_render 只比页号集合完不完整（页数相同就跳过），
    stage_textlayer 只比 realpath（路径一模一样就认为没换书）——于是拿旧书的
    页图 + 旧书的文字层排出别人的书，而每行日志、每个退出码都正常。
    """

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix=".tmp-pdfid-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.root = _mk_tiered(self.d, "book-a")

    def _pdf(self, content):
        p = os.path.join(self.d, "src.pdf")
        with open(p, "wb") as f:
            f.write(content)
        return p

    def _seed_old_book(self):
        for name in ("pages", "ocr", "ocr_fix", "ocr_layout", "ocr_text"):
            d = paths.ocr_dir(self.root, name, create=True)
            open(os.path.join(d, "p-001.png"), "wb").close()
        jsonio.write(os.path.join(paths.ocr_dir(self.root, "ocr_fix"),
                                  "p-001.png.json"), {"lines": []})
        jsonio.write(os.path.join(paths.report_dir(self.root, True), "book.md"),
                     "旧书正文")
        dec.write(paths.decisions_path(self.root),
                  dec.from_disagree([{"page": "p-001.png", "y0": 1.0,
                                     "A": "甲", "B": "乙", "verdict": "?"}]))
        mf.set_stage(self.root, "render", "ok", count=1)

    def _args(self, pdf, **kw):
        opts = dict(work=self.root, pdf=pdf)
        opts.update(kw)
        return bookflow.build_args(**opts)

    def test_same_content_passes_silently(self):
        pdf = self._pdf(b"%PDF-1.4 same")
        mf.set_input(self.root, pdf=pdf)
        self.assertTrue(bookflow.guard_pdf_identity(self._args(pdf)))

    def test_first_run_records_without_blocking(self):
        """没有旧指纹（老 run / 首次跑）时放行，不能因为记不到就把流水线挡住。"""
        pdf = self._pdf(b"%PDF-1.4 first")
        self.assertTrue(bookflow.guard_pdf_identity(self._args(pdf)))

    def test_changed_content_with_artifacts_is_blocked(self):
        """同名不同内容 + 已有派生产物 -> 必须停下，并给出三条出路。"""
        old = self._pdf(b"%PDF-1.4 old book")
        mf.set_input(self.root, pdf=old)
        self._seed_old_book()
        new = self._pdf(b"%PDF-1.4 ANOTHER book, same name")
        with self.assertRaises(SystemExit) as cm:
            bookflow.guard_pdf_identity(self._args(new))
        msg = str(cm.exception.code)
        for needle in ("--force", "书 ID", "decisions.json"):
            self.assertIn(needle, msg)

    def test_blocked_guard_does_not_touch_disk(self):
        """被拦下时一个字节都不许动：人可能只是想先看一眼再决定。"""
        old = self._pdf(b"%PDF-1.4 old")
        mf.set_input(self.root, pdf=old)
        self._seed_old_book()
        pages = paths.ocr_dir(self.root, "pages")
        before = sorted(os.listdir(pages))
        new = self._pdf(b"%PDF-1.4 new")
        with self.assertRaises(SystemExit):
            bookflow.guard_pdf_identity(self._args(new))
        self.assertEqual(before, sorted(os.listdir(pages)))
        self.assertTrue(os.path.exists(paths.decisions_path(self.root)))

    def test_force_invalidates_derived_products(self):
        """--force：页图、各 OCR 目录、报告、阶段状态全部作废。"""
        old = self._pdf(b"%PDF-1.4 old")
        mf.set_input(self.root, pdf=old)
        self._seed_old_book()
        new = self._pdf(b"%PDF-1.4 new")
        self.assertTrue(bookflow.guard_pdf_identity(self._args(new, force=True)))
        for name in ("pages", "ocr", "ocr_fix", "ocr_layout", "ocr_text"):
            self.assertFalse(os.path.isdir(paths.ocr_dir(self.root, name)), name)
        self.assertFalse(os.path.exists(
            os.path.join(paths.report_dir(self.root), "book.md")))
        self.assertEqual(mf.read(self.root)["stages"], {}, "阶段状态说的是旧书")

    def test_force_keeps_human_decisions_but_backs_them_up(self):
        """裁决表是唯一不可重建的产物：不删，挪进 work/.backup/decisions/<ts>/。"""
        old = self._pdf(b"%PDF-1.4 old")
        mf.set_input(self.root, pdf=old)
        self._seed_old_book()
        dec_path = paths.decisions_path(self.root)
        with open(dec_path, "rb") as f:
            before = f.read()
        new = self._pdf(b"%PDF-1.4 new")
        bookflow.guard_pdf_identity(self._args(new, force=True))
        self.assertFalse(os.path.exists(dec_path))
        bakroot = os.path.join(paths.work_dir(self.root), ".backup", "decisions")
        subs = os.listdir(bakroot)
        self.assertEqual(len(subs), 1)
        with open(os.path.join(bakroot, subs[0], "decisions.json"), "rb") as f:
            self.assertEqual(f.read(), before, "备份必须逐字节相同")
        self.assertFalse(os.path.exists(
            os.path.join(paths.review_dir(self.root), ".backup")),
            "备份不能落在被备份的目录内部（IO-CONVENTIONS 9.5）")

    def test_no_artifacts_means_not_a_new_book(self):
        """只有指纹不同、还没有任何派生产物：放行（刚建好的 run，不算换书）。"""
        old = self._pdf(b"%PDF-1.4 old")
        mf.set_input(self.root, pdf=old)
        new = self._pdf(b"%PDF-1.4 new")
        self.assertTrue(bookflow.guard_pdf_identity(self._args(new)))

    def test_textlayer_meta_sha_detects_replaced_pdf(self):
        """文字层 meta 现在记 sha256：路径相同但内容变了必须重抽，不能再跳过。"""
        pdf = self._pdf(b"%PDF-1.4 v1")
        raw = paths.ocr_dir(self.root, "ocr_text_raw", create=True)
        dst = paths.ocr_dir(self.root, "ocr_text", create=True)
        jsonio.write(os.path.join(raw, "p-001.png.json"), {"lines": []})
        jsonio.write(os.path.join(dst, "_textlayer.meta"),
                     {"pdf": os.path.realpath(pdf), "sha256": mf.sha256_of(pdf),
                      "usable": True, "summary": {"pages": 1}, "kept_pages": 1})
        calls = []
        orig = bookflow.sh_capture
        bookflow.sh_capture = lambda cmd: (calls.append(cmd), (2, ""))[1]
        try:
            # 同内容 -> 跳过（不调用 pdftotext）
            bookflow.stage_textlayer(self._args(pdf))
            self.assertEqual(calls, [], "同内容不该重抽")
            # 换内容 -> 必须重抽
            with open(pdf, "wb") as f:
                f.write(b"%PDF-1.4 v2 a totally different book")
            bookflow.stage_textlayer(self._args(pdf))
            self.assertEqual(len(calls), 1, "路径相同但内容变了，必须重抽")
        finally:
            bookflow.sh_capture = orig

    def test_render_clears_stale_page_images(self):
        """旧书比新书长时，多出来的尾页 PNG 必须清掉，否则成书多出别人的正文。"""
        pages = paths.ocr_dir(self.root, "pages", create=True)
        for i in range(1, 6):
            open(os.path.join(pages, "p-%03d.png" % i), "wb").close()
        n = bookflow._clear_page_images(pages)
        self.assertEqual(n, 5)
        self.assertEqual([f for f in os.listdir(pages) if f.endswith(".png")], [])

class TestDisagreeSourceGuard(unittest.TestCase):
    """stage_disagree 的源守卫：拒绝「正文其实来自文字层」的目录。

    背景（实测，见 docs/MEMORY.md 第 80 条）：ocr_dir() 的优先级让
    ocr_layout > ocr_text，而 lacan 的 ocr_layout 是文字层加 region 标签
    派生出来的（正文 100% 相同）。于是 disagree 实际比的是「文字层 vs OCR」，
    产出 2826 条候选，其中 45% 是断行错位噪音。hegel 没有文字层，
    比的是「OCR vs OCR」，只有 196 条——两本书的数字从来就不可比。

    这里锁四件事：

    1. 判据看**正文内容**，不看目录名/producer 字段——实测 ocr_layout 的
       producer 写着 pp_doc_layoutv3、upstream 写着 rapidocr，元数据完全看不出来。
    2. 三态：拦下 / --force 放行 / 判不了放行，各一个用例。
    3. 判不了（没有文字层、文字层为空）必须**静默放行**——hegel/guixun/sengguan
       三本都靠这条，守卫不许对它们絮絮叨叨。
    4. 判据是只读的：算一遍不能改任何文件。
    """

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix=".tmp-guard-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.root = _mk_tiered(self.d, "book-a")

    def _pages(self, name, texts):
        """在 work/<name>/ 造若干页级 JSON，每页一行文本。"""
        d = paths.ocr_dir(self.root, name, create=True)
        for i, t in enumerate(texts, 1):
            fn = "p-%03d.png.json" % i
            jsonio.write(os.path.join(d, fn),
                         {"name": fn, "lines": [{"t": t, "x0": 0, "y0": 0,
                                                 "x1": 1, "y1": 1}]}, indent=1)
        return d

    def _args(self, **kw):
        d = {"work": self.root, "ocr_src": "", "force": False,
             "ocr_alt": "", "text_layer": "verify"}
        d.update(kw)
        return argparse.Namespace(**d)

    def _guard(self, src_name, **kw):
        """跑守卫，返回是否放行（拦下时捕获 SystemExit）。"""
        a = self._args(**kw)
        src = paths.ocr_dir(self.root, src_name)
        try:
            bookflow.guard_disagree_source(a, src)
            return True
        except SystemExit as e:
            self._last_exit = str(e)
            return False

    # ---- 判据本身 ----

    def test_overlap_detects_textlayer_derived(self):
        """正文与文字层完全相同的目录，重合率必须是 1.0。"""
        self._pages("ocr_text", ["语言一一弗洛伊德", "第二个句子"])
        self._pages("ocr_layout", ["语言一一弗洛伊德", "第二个句子"])
        ov = bookflow.textlayer_overlap(self.root, "ocr_layout")
        self.assertIsNotNone(ov)
        self.assertAlmostEqual(ov, 1.0)

    def test_overlap_low_for_independent_ocr(self):
        """真正独立的 OCR 重合率必须低（实测 53~63%）。"""
        self._pages("ocr_text", ["甲", "乙", "丙", "丁"])
        self._pages("ocr_fix", ["甲", "X", "Y", "丁"])
        ov = bookflow.textlayer_overlap(self.root, "ocr_fix")
        self.assertIsNotNone(ov)
        self.assertLess(ov, bookflow.TEXTLAYER_OVERLAP_MAX)

    def test_overlap_none_without_textlayer(self):
        """没有 ocr_text 目录 -> None（守卫不适用）。"""
        self._pages("ocr_fix", ["随便"])
        self.assertIsNone(bookflow.textlayer_overlap(self.root, "ocr_fix"))

    def test_overlap_none_when_textlayer_empty(self):
        """文字层是空目录（sengguan 的形态）-> None，不能当成 0% 误判。"""
        paths.ocr_dir(self.root, "ocr_text", create=True)
        self._pages("ocr_fix", ["随便"])
        self.assertIsNone(bookflow.textlayer_overlap(self.root, "ocr_fix"))

    def test_threshold_is_reasonable(self):
        """阈值必须落在「派生(100%)」与「独立 OCR(53~63%)」之间。"""
        self.assertGreater(bookflow.TEXTLAYER_OVERLAP_MAX, 0.63)
        self.assertLessEqual(bookflow.TEXTLAYER_OVERLAP_MAX, 1.0)

    # ---- 三态 ----

    def test_blocks_textlayer_derived_source(self):
        """核心用例：选中文字层派生的目录时必须 sys.exit，且给出三条出路。"""
        self._pages("ocr_text", ["语言一一弗洛伊德", "第二个句子"])
        self._pages("ocr_layout", ["语言一一弗洛伊德", "第二个句子"])
        self.assertFalse(self._guard("ocr_layout"), "应当拦下")
        msg = self._last_exit
        self.assertIn("独立", msg)
        self.assertIn("ocr_text", msg)
        # 三条出路都要能看见，否则人不知道怎么改
        self.assertIn("--ocr-src", msg)
        self.assertIn("--ocr-alt", msg)
        self.assertIn("--force", msg)

    def test_force_allows_with_warning(self):
        """--force 放行：本项目既有惯例，不挡最后一关。"""
        self._pages("ocr_text", ["语言一一弗洛伊德"])
        self._pages("ocr_layout", ["语言一一弗洛伊德"])
        self.assertTrue(self._guard("ocr_layout", force=True), "--force 应放行")

    def test_explicit_ocr_src_skips_guard(self):
        """--ocr-src 是用户的明确意图，守卫不许拦。"""
        self._pages("ocr_text", ["语言一一弗洛伊德"])
        self._pages("ocr_layout", ["语言一一弗洛伊德"])
        self.assertTrue(self._guard("ocr_layout", ocr_src="ocr_fix"),
                        "--ocr-src 指定时不该拦")

    def test_independent_source_passes(self):
        """独立 OCR 当源：放行，且不打印任何告警。"""
        self._pages("ocr_text", ["甲", "乙", "丙", "丁"])
        self._pages("ocr_fix", ["甲", "X", "Y", "丁"])
        self.assertTrue(self._guard("ocr_fix"))

    def test_no_textlayer_passes_silently(self):
        """hegel/guixun 的形态：没有文字层，守卫必须静默放行。"""
        self._pages("ocr_fix", ["甲", "乙"])
        self.assertTrue(self._guard("ocr_fix"))

    def test_empty_textlayer_passes(self):
        """sengguan 的形态：ocr_text 是空目录，守卫必须静默放行。"""
        paths.ocr_dir(self.root, "ocr_text", create=True)
        self._pages("ocr_fix", ["甲", "乙"])
        self.assertTrue(self._guard("ocr_fix"))

    # ---- 只读性 ----

    def test_guard_is_read_only(self):
        """算一遍不许改任何文件（守卫挂在 stage_disagree 的入口上）。"""
        self._pages("ocr_text", ["语言一一弗洛伊德"])
        self._pages("ocr_layout", ["语言一一弗洛伊德"])
        before = {}
        for dirpath, _dirs, files in os.walk(self.root):
            for f in files:
                p = os.path.join(dirpath, f)
                before[p] = os.path.getmtime(p), os.path.getsize(p)
        self._guard("ocr_layout")
        after = {}
        for dirpath, _dirs, files in os.walk(self.root):
            for f in files:
                p = os.path.join(dirpath, f)
                after[p] = os.path.getmtime(p), os.path.getsize(p)
        self.assertEqual(before, after, "守卫改动了文件")

class TestVerifyArtifactName(unittest.TestCase):
    """verify 的产物叫 verify.json，不许再跟 disagree 共用 disagree.json。

    实测事故：两个阶段都调 disagree.py，默认输出名一模一样，于是「文件在」
    被 runs._infer_stages 当成「verify 跑过」——runs/hegel 的 verify 就这么
    显示成 ok，而它连 ocr_text 目录都没有，跑的是双引擎 disagree。
    文件名是事后唯一能区分这两件事的线索，所以产物名要跟着阶段走。
    """

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix=".tmp-verifyname-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.root = _mk_tiered(self.d, "book-a")

    def test_only_disagree_json_is_not_verify_ok(self):
        """只有 disagree.json（双引擎跑的）时，verify 的状态必须是 missing。"""
        rep = paths.report_dir(self.root, create=True)
        jsonio.write(os.path.join(rep, "disagree.json"),
                     {"source": {}, "candidates": []}, indent=1)
        st = _stage(self.root, "verify")
        self.assertEqual(st["status"], "missing",
                         "disagree.json 是双引擎的产物，不能冒充 verify 跑过")

    def test_verify_json_marks_verify_ok(self):
        """有 verify.json 才说明 verify 真跑过。"""
        rep = paths.report_dir(self.root, create=True)
        jsonio.write(os.path.join(rep, "verify.json"),
                     {"source": {}, "candidates": []}, indent=1)
        st = _stage(self.root, "verify")
        self.assertEqual(st["status"], "ok")

    def test_stage_verify_writes_verify_json_not_disagree(self):
        """跑一遍 stage_verify：产物必须是 verify.json，且不碰 disagree.json。

        用假 sh 截住 disagree.py 的命令行——真跑要 jieba 和整本 OCR，
        而这里要验的是**产物路径契约**，不是比对算法（那由 disagree 的用例管）。
        """
        tl = _textlayer_meta(self.root, True, "350/350 页有文字，每页平均 620.0 个汉字")
        for n in ("p-001.png.json", "p-002.png.json"):
            jsonio.write(os.path.join(tl, n), {"name": n, "lines": []}, indent=1)
        _pages_json(paths.ocr_dir(self.root, "ocr_fix", create=True),
                    ["p-001.png.json", "p-002.png.json"])
        calls = []

        def fake_sh(cmd, **kw):
            calls.append(list(cmd))
            # 冒充 disagree.py：把候选写到命令行指定的 --out 上
            out = cmd[cmd.index("--out") + 1]
            txt = cmd[cmd.index("--txt") + 1]
            jsonio.write(out, {"source": {"a": "ocr_text", "b": "ocr_fix"},
                               "candidates": []}, indent=1)
            jsonio.write_text(txt, "")

        a = argparse.Namespace(work=self.root, out="", text_layer="verify",
                               force=False, pages="", dpi=300, pdf="")
        with mock.patch.object(bookflow, "sh", fake_sh), \
                mock.patch.object(bookflow, "check_dict", lambda: None):
            bookflow.stage_verify(a)
        self.assertTrue(calls, "应当调用一次 disagree.py")
        out = calls[0][calls[0].index("--out") + 1]
        self.assertTrue(out.endswith("verify.json"), "产物必须是 verify.json：%s" % out)
        rep = paths.report_dir(self.root)
        self.assertTrue(os.path.exists(os.path.join(rep, "verify.json")))
        self.assertFalse(os.path.exists(os.path.join(rep, "disagree.json")),
                         "verify 不该再往 disagree.json 写")


class TestDecisionsFromDisagreeFallsBackToVerify(unittest.TestCase):
    """`decisions --from disagree` 要认两份候选；`review_sheet --from disagree` 也是。

    起因：verify 的产物改名后，只找 disagree.json 的路径会在纯文字层那本书上
    「找不到候选来源」，而那本恰恰只有 verify.json。两份 schema 相同、语义相同，
    区别只在 A 侧是谁，所以由 decisions 阶段统一接受。
    """

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix=".tmp-fromverify-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.root = _mk_tiered(self.d, "book-a")

    def _mk_cand(self, name, a_side):
        # stage_decisions 归一候选时要拿 ocr_dir(a) 当坐标参考（y0 换算），
        # 没有 OCR 结果它会当场 sys.exit——这里先造一页。
        _pages_json(paths.ocr_dir(self.root, "ocr_fix", create=True),
                    ["p-001.png.json"])
        rep = paths.report_dir(self.root, create=True)
        jsonio.write(os.path.join(rep, name), {
            "source": {"a": a_side, "b": "ocr_fix"},
            "candidates": [{"page": "p-001.png", "y0": 100.0, "A": "甲", "B": "乙",
                            "verdict": "?", "why": "词频接近"}]}, indent=1)

    def test_decisions_accepts_verify_json_when_disagree_absent(self):
        self._mk_cand("verify.json", "ocr_text")
        a = argparse.Namespace(work=self.root, out="", merge=False, from_="disagree")
        with contextlib.redirect_stdout(io.StringIO()):
            bookflow.stage_decisions(a)
        doc = dec.read(paths.decisions_path(self.root))
        self.assertEqual(len(doc["decisions"]), 1)

    def test_decisions_prefers_disagree_json_when_both_exist(self):
        """两份都在时优先双引擎那份：两版独立 OCR 的分歧才是识别错误证据。"""
        self._mk_cand("disagree.json", "ocr_tess")
        self._mk_cand("verify.json", "ocr_text")
        a = argparse.Namespace(work=self.root, out="", merge=False, from_="disagree")
        with contextlib.redirect_stdout(io.StringIO()):
            bookflow.stage_decisions(a)
        doc = dec.read(paths.decisions_path(self.root))
        self.assertEqual(doc["source"]["a"], "ocr_tess", "应当优先用 disagree.json")


@slow("cli")
class TestSubprocessHandling(unittest.TestCase):
    """子进程管理（失败可读 + 不留孤儿，从 test_textlayer_cli.py 归位）。"""

    def test_sh_failure_gives_human_message_not_traceback(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit) as cm:
                bookflow.sh([sys.executable, "-c", "import sys; sys.exit(3)"])
        msg = str(cm.exception.code)
        self.assertIn("退出码 3", msg)
        self.assertIn("sys.exit(3)", msg)
        self.assertNotIn("Traceback", msg)

    def test_sh_start_failure_is_reported(self):
        with self.assertRaises(SystemExit) as cm:
            bookflow.sh(["definitely-not-a-real-command-xyz"])
        self.assertIn("启动失败", str(cm.exception.code))

    def spawn_idle(self):
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)

    def test_kill_tree_stops_child(self):
        p = self.spawn_idle()
        try:
            time.sleep(0.5)
            self.assertIsNone(p.poll(), "靶子进程没起来，后面验不了 kill")
            bookflow.kill_tree(p)
            time.sleep(0.8)
            self.assertIsNotNone(p.poll(), "kill_tree 没杀掉子进程")
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()

    @unittest.skipUnless(os.name == "nt", "只在 Windows 上走 taskkill 分支")
    def test_taskkill_is_called_with_timeout(self):
        p = self.spawn_idle()
        try:
            with mock.patch("bookflow.subprocess.run") as run:
                run.return_value = mock.Mock(returncode=1)
                bookflow.kill_tree(p)
            kw = run.call_args.kwargs
            self.assertIn("timeout", kw, "taskkill 没有超时上限")
            self.assertGreater(kw["timeout"], 0)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()

    @unittest.skipUnless(os.name == "nt", "只在 Windows 上走 taskkill 分支")
    def test_taskkill_failure_still_kills_direct_child(self):
        p = self.spawn_idle()
        try:
            with mock.patch("bookflow.subprocess.run") as run:
                run.return_value = mock.Mock(returncode=1)
                bookflow.kill_tree(p)
            p.wait(timeout=5)
            self.assertIsNotNone(p.poll(), "taskkill 失败后子进程逃逸了")
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()

    @unittest.skipUnless(os.name == "nt", "taskkill /T 才有的行为；POSIX 上只杀直接子进程")
    def test_kill_tree_also_kills_grandchild(self):
        child = ("import subprocess, sys, time; "
                 "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                 "print(p.pid, flush=True); time.sleep(60)")
        p = subprocess.Popen([sys.executable, "-c", child],
                             stdout=subprocess.PIPE, text=True)
        gpid = None
        try:
            gpid = int(p.stdout.readline().strip())
            self.assertIsNone(p.poll(), "父进程没能起来")
            bookflow.kill_tree(p)
            time.sleep(0.8)
            self.assertIsNotNone(p.poll(), "直接子进程没杀掉")
            self.assertFalse(self.pid_alive(gpid), "孙进程逃逸了（taskkill /T 没生效）")
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            if gpid and self.pid_alive(gpid):
                subprocess.run(["taskkill", "/PID", str(gpid), "/T", "/F"],
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, check=False)

    @staticmethod
    def pid_alive(pid):
        import ctypes
        k32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED = 0x1000
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED, False, pid)
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == 259          # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)

    @unittest.skipUnless(os.name == "nt", "只在 Windows 上走 taskkill 分支")
    def test_taskkill_hang_does_not_hang_kill_tree(self):
        p = self.spawn_idle()
        try:
            with mock.patch("bookflow.subprocess.run") as run:
                run.side_effect = subprocess.TimeoutExpired(["taskkill"], 10)
                bookflow.kill_tree(p)
            p.wait(timeout=5)
            self.assertIsNotNone(p.poll(), "taskkill 超时后子进程逃逸了")
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()

    def test_kill_tree_on_finished_process_is_noop(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        bookflow.kill_tree(p)
        bookflow.kill_tree(None)


class TestRestoreApplyArgsCleanTypography(_TmpCase):
    """P0 #3: _restore_apply_args 必须恢复 clean_typography 并在 apply --then md 中透传。"""

    def test_clean_typography_matrix(self):
        from bookflow_lib import stages

        cases = [
            # (manifest 值是否存在, manifest 值, base_args 值, 期望结果)
            (True, False, True, False),
            (True, True, False, False),
            (True, True, True, True),
            (False, None, True, True),
            (False, None, False, False),
        ]
        for idx, (has_mp, mp_val, base_val, want) in enumerate(cases):
            with self.subTest(has_mp=has_mp, mp_val=mp_val, base_val=base_val):
                root = self.run_root("ct-%d" % idx)
                if has_mp:
                    mf.set_params(root, clean_typography=mp_val)
                base_a = bookflow.build_args(work=root, clean_typography=base_val)
                got = stages._restore_apply_args(root, base_a)
                self.assertEqual(got["clean_typography"], want)

    def test_stage_apply_then_md_preserves_no_clean_typography(self):
        from bookflow_lib import stages

        root = self.run_root("ct-then")
        ocr_d = paths.ocr_dir(root, "ocr_fix", create=True)
        jsonio.write(os.path.join(ocr_d, "p-001.png.json"), {
            "name": "p-001.png", "w": 800, "h": 1200,
            "lines": [{"x0": 80, "y0": 100.0, "x1": 700, "y1": 140.0, "t": "你好 世界", "s": 0.99}],
        })
        mf.set_params(root, clean_typography=False, text_layer="off")
        dp = paths.decisions_path(root)
        dec.write(dp, dec.merge([]))
        seen_cmds = []

        def fake_sh(cmd):
            seen_cmds.append(list(cmd))

        a = bookflow.build_args(work=root, do_apply=True, then="md", src="ocr_fix")
        with mock.patch.object(stages, "sh", side_effect=fake_sh), \
                mock.patch.object(bookflow, "sh", side_effect=fake_sh), \
                mock.patch.object(stages, "sh_capture", return_value=(0, "将应用 0 / 已应用 0 / 找不到 0")), \
                mock.patch.object(bookflow, "sh_capture", return_value=(0, "将应用 0 / 已应用 0 / 找不到 0")), \
                contextlib.redirect_stdout(io.StringIO()):
            stages.stage_apply(a)
        md_cmds = [c for c in seen_cmds if any("make_md.py" in str(x) for x in c)]
        self.assertEqual(len(md_cmds), 1)
        self.assertIn("--no-clean-typography", md_cmds[0])
        self.assertIs(mf.read(root)["params"]["clean_typography"], False)


class TestRunsSummaryCacheAndLayoutRunnable(_TmpCase):
    """P2 #15: runs.summary() mtime 缓存；P2 #16.6: layout 可运行性覆盖 OCR_PRIORITY。"""

    def tearDown(self):
        runs.clear_summary_cache()
        super().tearDown()

    def test_summary_cache_hits_invalidates_and_isolates(self):
        runs.clear_summary_cache()
        root = self.run_root("cache-book")
        dp = paths.decisions_path(root)
        dec.write(dp, dec.merge([
            dec.make_decision("p-001.png", 100.0, A="甲", B="乙", verdict="?"),
        ]))
        calls = {"n": 0}
        real_pending = runs.pending_decisions

        def spy_pending(r):
            calls["n"] += 1
            return real_pending(r)

        with mock.patch.object(runs, "pending_decisions", side_effect=spy_pending):
            s1 = runs.summary("cache-book", repo=self.d)
            self.assertEqual(calls["n"], 1)
            self.assertEqual(s1["pending_decisions"], 1)
            # 深拷贝隔离：修改返回值不污染缓存
            s1["pending_decisions"] = 999
            s1["progress"]["percent"] = 99.9
            s2 = runs.summary("cache-book", repo=self.d)
            self.assertEqual(calls["n"], 1, "文件未变更时应命中 mtime 缓存")
            self.assertEqual(s2["pending_decisions"], 1)
            self.assertEqual(s2["progress"]["percent"], 0.0)

            # 修改 decisions.json 后缓存自动失效
            d_obj = dec.read(dp)
            d_obj["decisions"][0]["verdict"] = "B"
            dec.write(dp, d_obj)
            s3 = runs.summary("cache-book", repo=self.d)
            self.assertEqual(calls["n"], 2, "decisions.json 变更后缓存必须失效")
            self.assertEqual(s3["pending_decisions"], 0)

    def test_layout_runnable_accepts_ocr_text_and_ocr_merged(self):
        for src_name in ("ocr_text", "ocr_merged"):
            with self.subTest(src=src_name):
                root = self.run_root("lay-" + src_name)
                _pages_json(paths.ocr_dir(root, src_name, create=True), ["p-001.png.json"])
                ok, why = runs.stage_runnable(root, "layout")
                self.assertTrue(ok, why)
        empty = self.run_root("lay-empty")
        ok_e, why_e = runs.stage_runnable(empty, "layout")
        self.assertFalse(ok_e)
        self.assertIn("修复", why_e)

    def test_text_layer_off_shows_9_of_9_not_8_of_9(self):
        """历史与新跑的 --text-layer off 全流程完成后必须显示 9/9，未跑下游时仍为 missing。"""
        runs.clear_summary_cache()
        done_root = self.run_root("tl-off-done")
        mf.set_params(done_root, text_layer="off", ocr_engine="mineru")
        for s, st in (
            ("render", "ok"), ("ocr", "ok"), ("repair", "skipped"),
            ("layout", "skipped"), ("md", "ok"), ("verify", "skipped"),
            ("audit", "ok"), ("epub", "ok"),
        ):
            mf.set_stage(done_root, s, st)
        sm = runs.summary("tl-off-done", repo=self.d)
        self.assertEqual(sm["progress"]["done"], 9)
        self.assertEqual(sm["progress"]["total"], 9)
        self.assertEqual(sm["progress"]["percent"], 100.0)
        tl = [x for x in sm["stages"] if x["stage"] == "textlayer"][0]
        self.assertEqual(tl["status"], "skipped")
        self.assertIn("--text-layer off", tl["detail"])

        # 负向反例：仅有 params.text_layer="off" 但尚未跑到 ocr/下游时，textlayer 仍为 missing
        early_root = self.run_root("tl-off-early")
        mf.set_params(early_root, text_layer="off")
        mf.set_stage(early_root, "render", "ok")
        sm_early = runs.summary("tl-off-early", repo=self.d)
        tl_early = [x for x in sm_early["stages"] if x["stage"] == "textlayer"][0]
        self.assertEqual(tl_early["status"], "missing")
        self.assertEqual(sm_early["progress"]["done"], 1)

        # 确认 bookflow.py 源代码中 all 阶段 text_layer == "off" 已补写 skipped
        with open(os.path.join(ROOT, "bookflow.py"), encoding="utf-8") as f:
            bf_src = f.read()
        self.assertIn('stage_manifest.note(a.work, "textlayer", "skipped", detail="--text-layer off")', bf_src)


if __name__ == "__main__":
    unittest.main()
