"""WebUI 真实无头浏览器端到端冒烟测试（Playwright + 本地 ThreadingHTTPServer）。

覆盖 5 个核心页面路由与交互路径：
- `#/tasks` 任务列表与顶栏环境胶囊
- `#/task/runs/sample_book` 处理进度页
- `#/task/runs/sample_book/proofread` 校对页分类切换与空态恢复三栏
- `#/task/runs/sample_book/output` 成品页拆分后的 4 个子模块（统计/目录/画廊三栏弹窗/Markdown 切换）
- `#/new` 新建任务页

强制断言：全程 0 `console.error`、0 `pageerror`、0 HTTP >= 500 响应。
"""
import importlib.util
import os
import shutil
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import decisions as dec          # noqa: E402
import epub3                     # noqa: E402
import fix                       # noqa: E402
import jsonio                    # noqa: E402
import layout                    # noqa: E402
import manifest as mf            # noqa: E402
import pagedoc                   # noqa: E402
import paths                     # noqa: E402
import qa                        # noqa: E402
from tests._tiers import slow    # noqa: E402
from webui import server as ws   # noqa: E402

_HAS_PLAYWRIGHT = bool(importlib.util.find_spec("playwright"))


@unittest.skipUnless(_HAS_PLAYWRIGHT, "未安装 playwright，跳过浏览器 E2E 冒烟测试")
@slow("e2e")
class TestWebuiE2E(unittest.TestCase):
    """基于内置 sample_book 夹具的真实浏览器冒烟测试。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix=".tmp-e2e-")
        cls._orig_root = ws.ROOT
        cls._pw_cm = None
        cls._pw = None
        cls._browser = None
        cls._srv = None
        cls._thread = None

        try:
            repo_root = cls._tmp.name
            run_root = os.path.join(repo_root, "runs", "sample_book")
            fixture = os.path.join(ROOT, "tests", "fixtures", "sample_book")
            shutil.copytree(fixture, run_root)
            paths.ensure_tiered(run_root)

            # 构建真实的 book.md / report.json / images / epub 供前端成品页渲染
            ocr_dir = os.path.join(paths.work_dir(run_root), "ocr_layout")
            rep_dir = paths.report_dir(run_root, create=True)
            meta = {
                "title": "示例哲学导论",
                "author": "测试作者",
                "publisher": "测试出版社",
                "out_dir": rep_dir,
                "review_dir": paths.review_dir(run_root, create=True),
                "pages_dir": paths.pages_dir(run_root),
            }
            md_raw, lay_rep, cleaned, pages = layout.build(ocr_dir, meta)
            md, fixed, fix_detail = fix.apply(md_raw, conservative=True)
            qa_rep = qa.run(md, pages, cleaned, lay_rep["bw"], lay_rep["bh"])
            rep = pagedoc.stamp_report({
                "book": meta,
                "fix": fixed,
                "fix_detail": fix.auto_detail(fix_detail),
                "fix_candidates": fix.candidates(fix_detail),
                "layout": {k: v for k, v in lay_rep.items() if k not in ("entries", "matched_detail")},
                "entries": lay_rep["entries"],
                "matched": lay_rep["matched_detail"],
                "qa": qa_rep,
            }, pagedoc.producer("bookflow-e2e"), params={"conservative_fix": True, "src": "ocr_layout"})
            jsonio.write_text(os.path.join(rep_dir, "book.md"), md)
            jsonio.write_text(os.path.join(rep_dir, "qa.txt"), qa.to_text(qa_rep))
            jsonio.write(os.path.join(rep_dir, "report.json"), rep, indent=1)

            epub_path = os.path.join(rep_dir, "sample_book.epub")
            epub3.build(
                md,
                epub_path,
                title="示例哲学导论",
                author="测试作者",
                publisher="测试出版社",
                base_dir=rep_dir,
            )

            mf.set_input(run_root, title="示例哲学导论", author="测试作者", pages=len(pages))
            mf.set_params(run_root, text_layer="off", ocr_engine="rapidocr")
            for st_name in ("render", "ocr", "layout", "md", "audit", "epub"):
                mf.set_stage(run_root, st_name, "ok", count=len(pages))

            # 写入可切图的 eyes 条目（不混入未定位项，使「标点空白」分类能触发真实空态再恢复三栏）
            # 从真实 p-003.png.json 取 3 条存在坐标的行，避免 /crop 返回 404
            p3_doc = jsonio.read(os.path.join(ocr_dir, "p-003.png.json"))
            p3_y0s = [float(ln["y0"]) for ln in (p3_doc.get("lines") or []) if ln.get("y0") is not None][:3]
            if len(p3_y0s) < 3:
                p3_y0s = [380.0, 380.0, 380.0]
            cls._e2e_y0s = p3_y0s
            dec_items = [
                dec.make_decision(
                    "p-003.png", p3_y0s[0],
                    A="上述两条线索共同构成了本章讨论在自已经验中的理论起点。",
                    B="上述两条线索共同构成了本章讨论在自己经验中的理论起点。",
                    verdict="?",
                    note="「自已」→「自己」",
                ),
                dec.make_decision(
                    "p-003.png", p3_y0s[1],
                    A="这一表述在第二处也写作自已经验，供连续按键回归使用。",
                    B="这一表述在第二处也写作自己经验，供连续按键回归使用。",
                    verdict="?",
                    note="「自已」→「自己」",
                ),
                dec.make_decision(
                    "p-003.png", p3_y0s[2],
                    A="第三处自已经验用于检验连按后是否正确跳转到本条。",
                    B="第三处自己经验用于检验连按后是否正确跳转到本条。",
                    verdict="?",
                    note="「自已」→「自己」",
                ),
            ]
            # 确保 3 条 key 唯一（当样本行不足 3 行退回同 y0 时）
            for idx_it, it in enumerate(dec_items):
                if idx_it > 0 and it["key"] in {d["key"] for d in dec_items[:idx_it]}:
                    it["key"] = f"{it['key']}#{idx_it + 1}"
            dec.write(paths.decisions_path(run_root), dec._doc(dec_items, queue_from="audit"))

            ws.ROOT = repo_root
            cls._srv = ws.ThreadingHTTPServer(("127.0.0.1", 0), ws.Handler)
            cls.port = cls._srv.server_address[1]
            cls._thread = threading.Thread(target=cls._srv.serve_forever, daemon=True)
            cls._thread.start()
        except Exception:
            cls.tearDownClass()
            raise

        try:
            from playwright.sync_api import sync_playwright
            cls._pw_cm = sync_playwright()
            cls._pw = cls._pw_cm.start()
            try:
                cls._browser = cls._pw.chromium.launch(channel="msedge", headless=True)
            except Exception:
                cls._browser = cls._pw.chromium.launch(headless=True)
        except Exception as exc:
            cls.tearDownClass()
            raise unittest.SkipTest("无头浏览器或 E2E 环境不可用：%s" % exc)

    @classmethod
    def tearDownClass(cls):
        if cls._browser is not None:
            try:
                cls._browser.close()
            except Exception:
                pass
        if cls._pw_cm is not None:
            try:
                cls._pw_cm.__exit__(None, None, None)
            except Exception:
                pass
        if cls._srv is not None:
            try:
                cls._srv.shutdown()
                cls._srv.server_close()
            except Exception:
                pass
        ws.ROOT = cls._orig_root
        cls._tmp.cleanup()

    def _visit(self, hash_route, run_fn):
        context = self._browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page_errors = []
        console_errors = []
        server_500 = []

        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("response", lambda resp: server_500.append((resp.status, resp.url)) if resp.status >= 500 else None)

        try:
            url = f"http://127.0.0.1:{self.port}/{hash_route}"
            page.goto(url, wait_until="domcontentloaded", timeout=15000)
            run_fn(page)
            self.assertEqual(page_errors, [], "页面出现未捕获 JS 异常：%r" % (page_errors,))
            self.assertEqual(console_errors, [], "控制台出现 error 日志：%r" % (console_errors,))
            self.assertEqual(server_500, [], "出现 HTTP 5xx 响应：%r" % (server_500,))
        finally:
            context.close()

    def test_tasks_page_renders_sample_book(self):
        def check(page):
            page.wait_for_selector(".tk-card", timeout=10000)
            self.assertIn("示例哲学导论", page.locator(".tk-card").first.inner_text())
            self.assertTrue(page.locator("header").inner_text().strip())
        self._visit("#/tasks", check)

    def test_progress_page_renders_stages(self):
        def check(page):
            page.wait_for_selector(".view-progress", timeout=10000)
            page.wait_for_timeout(300)
            txt = page.locator(".view-progress").inner_text()
            self.assertIn("示例哲学导论", txt)
            self.assertIn("校对", txt)
        self._visit("#/task/runs/sample_book", check)

    def test_proofread_page_filter_and_empty_recovery(self):
        def check(page):
            page.wait_for_selector(".view-proofread .pr-group", timeout=10000)
            # 切到 0 条的「标点空白」空态
            page.get_by_role("button", name="标点空白").click()
            page.wait_for_selector(".pr-emptywrap", timeout=5000)
            self.assertIn("切回字形差异", page.locator(".pr-emptywrap").inner_text())
            # 点回「切回字形差异」，三栏必须恢复可见
            page.locator(".pr-emptywrap").get_by_role("button", name="切回字形差异").click()
            page.wait_for_selector(".pr-body .pr-group", timeout=5000)
            self.assertTrue(page.locator(".pr-body").is_visible())
        self._visit("#/task/runs/sample_book/proofread", check)

    def test_output_page_submodules_gallery_and_markdown(self):
        def check(page):
            page.wait_for_selector(".view-output .op-stat", timeout=10000)
            page.wait_for_selector(".op-toc-row", timeout=10000)
            page.wait_for_selector(".op-fig-card", timeout=10000)
            self.assertGreaterEqual(page.locator(".op-stat").count(), 4)
            self.assertGreaterEqual(page.locator(".op-fig-card").count(), 1)

            # 点击画廊卡片打开三栏对照与 EPUB 上下文弹窗
            page.locator(".op-fig-card").first.click()
            page.wait_for_selector(".modal .op-compare-grid.has-epub", timeout=10000)
            self.assertIn("EPUB 上下文", page.locator(".modal").inner_text())
            page.locator(".modal").get_by_role("button", name="关闭").click()
            page.wait_for_timeout(150)

            # Markdown 预览在源码与排版预览间切换
            page.get_by_role("button", name="源码", exact=True).click()
            page.wait_for_selector("pre.op-md", timeout=5000)
            page.get_by_role("button", name="排版预览", exact=True).click()
            page.wait_for_selector("article.op-md-rendered", timeout=5000)
        self._visit("#/task/runs/sample_book/output", check)

    def test_new_task_page_renders(self):
        def check(page):
            page.wait_for_selector(".view-new", timeout=10000)
            self.assertIn("新建任务", page.locator(".view-new").inner_text())
            self.assertGreaterEqual(page.locator(".nw-step").count(), 3)
        self._visit("#/new", check)

    def test_proofread_fast_ab_and_settings_preserve_state(self):
        """回归：快速连按 a->b 不丢判定；设置捕获直接关窗不泄漏；改键不关窗不清 local。"""
        def check(page):
            page.wait_for_selector(".pr-loc", timeout=10000)
            page.keyboard.press("a")
            page.wait_for_timeout(80)
            page.keyboard.press("b")
            page.wait_for_timeout(350)
            self.assertEqual(page.locator(".pr-bar-actions .badge").inner_text().strip(), "2 条待提交")
            loc_txt = page.locator(".pr-loc").inner_text()
            self.assertIn(str(int(self._e2e_y0s[2])) if float(self._e2e_y0s[2]).is_integer() else str(self._e2e_y0s[2]), loc_txt)

            # 捕获按键后直接点 × 关闭，不应吞掉筛选框按键
            page.locator("header").get_by_role("button", name="设置").click()
            page.locator(".modal .st-nav-item", has_text="校对快捷键").click()
            page.wait_for_selector(".modal .keycap", timeout=5000)
            page.locator(".modal .keycap").first.click()
            page.locator(".modal .modal-x").click()
            filt = page.locator(".pr-filter input")
            filt.click()
            filt.fill("")
            page.keyboard.type("ok")
            self.assertEqual(filt.input_value(), "ok")

            # 改键不自动关闭弹窗且不清空未提交判定
            page.locator("header").get_by_role("button", name="设置").click()
            page.locator(".modal .st-nav-item", has_text="校对快捷键").click()
            page.wait_for_selector(".modal .keycap", timeout=5000)
            page.locator(".modal .st-key-row", has_text="跳过这一条").locator(".keycap").click()
            page.keyboard.press("x")
            page.wait_for_timeout(200)
            self.assertEqual(page.locator(".modal").count(), 1, "改键不应自动关闭设置弹窗")
            page.locator(".modal").get_by_role("button", name="恢复默认快捷键").click()
            page.locator(".modal").get_by_role("button", name="关闭").click()
            self.assertEqual(page.locator(".pr-bar-actions .badge").inner_text().strip(), "2 条待提交")
        self._visit("#/task/runs/sample_book/proofread", check)

    def test_progress_cta_contrast_and_toc_indent(self):
        """回归：进度页「去校对」主按钮前景/背景对比可见；成品页多级目录有缩进。"""
        def check_progress(page):
            page.wait_for_selector(".view-progress .pg-timeline", timeout=10000)
            btn = page.locator("a.btn-primary.pg-rerun.pg-run")
            btn.wait_for(state="visible", timeout=10000)
            st = btn.evaluate("el => { const cs = getComputedStyle(el); return [cs.color, cs.backgroundColor]; }")
            self.assertNotEqual(st[0], st[1], "去校对按钮不应蓝底蓝字：%r" % (st,))
        self._visit("#/task/runs/sample_book", check_progress)

        def check_toc(page):
            page.wait_for_selector(".op-toc-row", timeout=10000)
            indents = page.evaluate("""() => {
                const l1 = document.querySelector('.op-toc-row[data-level="1"]');
                const l2 = document.querySelector('.op-toc-row[data-level="2"]');
                return {
                    l1: l1 ? parseFloat(getComputedStyle(l1).paddingLeft) : null,
                    l2: l2 ? parseFloat(getComputedStyle(l2).paddingLeft) : null,
                };
            }""")
            if indents["l1"] is not None and indents["l2"] is not None:
                self.assertGreater(indents["l2"], indents["l1"], indents)
        self._visit("#/task/runs/sample_book/output", check_toc)


if __name__ == "__main__":
    unittest.main()
