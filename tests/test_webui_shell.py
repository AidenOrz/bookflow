"""webui/server.py 薄外壳增强的回归测试（fast 内存路由 + slow HTTP 端到端）。

覆盖：
1. build_argv --limit-pages（sample 预设打样）与多阶段参数转发（ocr2 / disagree / decisions）；
2. POST /api/runs/{id}/apply 统一走 bookflow.py apply --then ...，以及 Hub._run 动态推进多阶段 SSE；
3. /api/doctor、/api/probe-local、/api/runs/{id}/status、/api/runs/{id}/figures（regions.items 与 images/ 兜底）；
4. /api/runs/{id}/decisions/batch（accept_confident 干跑/应用、group_verdict、confirm/revision 闸门）；
5. /api/runs/{id}/rule/preview 与 /rule/apply 的 scope="book" 与 ocr_dir 解析。
"""
import email.parser
import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "webui"))

import decisions as dec        # noqa: E402
import epub3                   # noqa: E402
import jsonio                  # noqa: E402
import manifest as mf          # noqa: E402
import paths                   # noqa: E402
import server as ws            # noqa: E402
from tests._tiers import slow  # noqa: E402


def _fake_start(sink):
    class _J(object):
        id = "job-fake"
        status = "running"

    def start(rid, argv, stages):
        sink.append((list(argv), list(stages)))
        ws.record_command(rid, argv, stages, "job-fake")
        return _J()
    return start


def _mk_run(base, name, lines=2, verdict="?", note="词表判 B 对：A「已」最强词频 1 / B「己」最强词频 50"):
    root = os.path.join(base, name)
    paths.ensure_tiered(root)
    pages = paths.pages_dir(root, create=True)
    ocr = paths.ocr_dir(root, "ocr_fix", create=True)
    doc = []
    for i in range(1, lines + 1):
        pn = "p-%03d.png" % i
        with open(os.path.join(pages, pn), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")
        jsonio.write(os.path.join(ocr, pn + ".json"), {
            "name": pn, "w": 1000, "h": 1400,
            "lines": [{"x0": 10, "y0": 100.0 * i, "x1": 900, "y1": 100.0 * i + 40,
                       "t": "这是已经第%d行" % i, "s": 0.9}]
        }, indent=1)
        doc.append(dec.make_decision(
            pn, 100.0 * i,
            A="这是已经第%d行" % i,
            B="这是己经第%d行" % i,
            verdict=verdict,
            note=note,
        ))
    dec.write(paths.decisions_path(root), dec.merge(doc))
    return root


def _in_mem_req(method, path, body=None):
    """不经 TCP socket 直接调用 ws.Handler._dispatch，适配沙箱环境 --fast 运行。"""
    data = b"" if body is None else json.dumps(body).encode("utf-8")
    h = ws.Handler.__new__(ws.Handler)
    h.request_version = "HTTP/1.1"
    h.command = method
    h.requestline = "%s %s HTTP/1.1" % (method, path)
    h.path = path
    h.client_address = ("127.0.0.1", 0)
    h.close_connection = True
    h._headers_buffer = []
    h._cached_body = None
    h.rfile = io.BytesIO(data)
    h.wfile = io.BytesIO()
    hdrs = email.parser.Parser().parsestr(
        "Host: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(data)
    )
    h.headers = hdrs
    h._dispatch(method)
    raw = h.wfile.getvalue()
    head_bytes, _, body_bytes = raw.partition(b"\r\n\r\n")
    status_line = head_bytes.split(b"\r\n", 1)[0].decode("latin-1")
    code = int(status_line.split()[1])
    try:
        return code, json.loads(body_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return code, {"_raw": body_bytes[:200]}


def _in_mem_raw(method, path, body=None):
    """不经 TCP socket 直接调用 ws.Handler._dispatch，返回 (code, headers_dict, raw_bytes)。"""
    data = b"" if body is None else json.dumps(body).encode("utf-8")
    h = ws.Handler.__new__(ws.Handler)
    h.request_version = "HTTP/1.1"
    h.command = method
    h.requestline = "%s %s HTTP/1.1" % (method, path)
    h.path = path
    h.client_address = ("127.0.0.1", 0)
    h.close_connection = True
    h._headers_buffer = []
    h._cached_body = None
    h.rfile = io.BytesIO(data)
    h.wfile = io.BytesIO()
    h.headers = email.parser.Parser().parsestr(
        "Host: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(data)
    )
    h._dispatch(method)
    raw = h.wfile.getvalue()
    head_bytes, _, body_bytes = raw.partition(b"\r\n\r\n")
    lines = head_bytes.decode("latin-1").split("\r\n")
    code = int(lines[0].split()[1])
    hdrs = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, _, v = ln.partition(":")
            hdrs[k.strip().lower()] = v.strip()
    return code, hdrs, body_bytes


class TestBuildArgvAndHub(unittest.TestCase):
    def test_build_argv_forwards_limit_pages_and_stage_flags(self):
        params = ws.resolve_params("sample", {})
        argv = ws.build_argv("runs/demo", ["all"], params, pdf="a.pdf", title="样书")
        self.assertIn("--limit-pages", argv)
        self.assertEqual(argv[argv.index("--limit-pages") + 1], "20")

        # limit_pages=0 / None 不应传递
        argv0 = ws.build_argv("runs/demo", ["all"], {"limit_pages": 0}, pdf="a.pdf")
        self.assertNotIn("--limit-pages", argv0)

        # decisions / disagree 参数转发
        argv_dec = ws.build_argv("runs/demo", ["decisions"], {"from_": "all", "merge": True})
        self.assertEqual(argv_dec[2], "decisions")
        self.assertIn("--from", argv_dec)
        self.assertEqual(argv_dec[argv_dec.index("--from") + 1], "all")
        self.assertIn("--merge", argv_dec)

        argv_dis = ws.build_argv("runs/demo", ["disagree"], {"ocr_alt": "ocr_tess"})
        self.assertIn("--ocr-alt", argv_dis)
        self.assertEqual(argv_dis[argv_dis.index("--ocr-alt") + 1], "ocr_tess")

        # ocr_engine 透传、校验与 MinerU 进度提示
        p_mu = ws.resolve_params("scan", {"ocr_engine": "mineru"})
        self.assertEqual(p_mu["ocr_engine"], "mineru")
        argv_mu = ws.build_argv("runs/demo", ["all"], p_mu, pdf="a.pdf")
        self.assertIn("--ocr-engine", argv_mu)
        self.assertEqual(argv_mu[argv_mu.index("--ocr-engine") + 1], "mineru")
        with self.assertRaises(ValueError):
            ws.resolve_params("scan", {"ocr_engine": "invalid"})
        with tempfile.TemporaryDirectory(prefix=".tmp-ws-mu-") as d:
            mf.set_params(d, ocr_engine="mineru")
            self.assertEqual(ws.restore_params(d)["ocr_engine"], "mineru")

    def test_hub_run_advances_cur_across_multistage_logs(self):
        """Hub._run 应随多阶段日志输出推进 stage SSE 事件，而不是永远停在第一阶段。"""
        j = ws.Job("job-test", "run-a", ["apply", "layout", "md", "epub"], ["python"])
        self.assertEqual(j.stage_hint("  $ python run_layout.py --src ocr_fix"), "layout")
        self.assertEqual(j.stage_hint("  $ python run_mineru.py --pdf a.pdf"), "ocr")
        self.assertEqual(j.stage_hint("  $ python make_md.py --src ocr_layout"), "md")
        self.assertEqual(j.stage_hint("  $ python make_epub.py --md book.md"), "epub")

        # 第三方库日志词（如 MinerU 的 kind=layout）绝不得触发多阶段跳变
        j_all = ws.Job("job-all", "run-a", ["all"], ["python"])
        j_all.cur_stage = "ocr"
        self.assertEqual(
            j_all.stage_transition_hint("ONNX session ready: kind=layout, providers=['DmlExecutionProvider']"),
            "",
        )
        self.assertEqual(
            j_all.stage_hint("ONNX session ready: kind=layout, providers=['DmlExecutionProvider']"),
            "ocr",
        )
        self.assertEqual(j_all.stage_transition_hint("  $ python make_md.py --src ocr_mineru"), "md")
        self.assertEqual(j_all.stage_transition_hint("  -> 后继阶段：epub"), "epub")

        events = []
        fake_proc = mock.MagicMock()
        fake_proc.stdout = iter([
            "  $ python apply_decisions.py --work runs/a --apply\n",
            "  $ python run_layout.py --src ocr_fix\n",
            "  页 1/2\n",
            "  $ python make_md.py --src ocr_layout\n",
            "  $ python make_epub.py --md book.md\n",
        ])
        fake_proc.wait.return_value = 0

        with mock.patch.object(j, "push", side_effect=lambda ev, data: events.append((ev, data))):
            with mock.patch("subprocess.Popen", return_value=fake_proc):
                ws.HUB._run(j)

        stage_events = [d for ev, d in events if ev == "stage"]
        running_seq = [d["stage"] for d in stage_events if d.get("status") == "running"]
        self.assertEqual(running_seq, ["apply", "layout", "layout", "md", "epub"])
        ok_seq = [d["stage"] for d in stage_events if d.get("status") == "ok"]
        self.assertEqual(ok_seq, ["apply", "layout", "md", "epub"])
        done_stages = [d["stage"] for ev, d in events if ev == "done"]
        self.assertEqual(done_stages, ["apply", "layout", "md", "epub"])

    def test_page_progress_regex_ignores_step_labels_and_prose(self):
        """RE_PAGE_PROGRESS 只匹配行首真实页进度，不误吃 [1/3]、日期或提示文案里的分数。"""
        for good, want in (
            ("  12/310  3.4s  预计剩余 80.2s", ("12", "310")),
            ("  12/310", ("12", "310")),
            ("  页 1/2", ("1", "2")),
            ("页 12/310", ("12", "310")),
        ):
            m = ws.RE_PAGE_PROGRESS.search(good)
            self.assertIsNotNone(m, good)
            self.assertEqual(m.groups(), want, good)

        for noise in (
            "  [1/3] 补跑第二引擎 OCR…",
            "  步骤 1：补跑第二引擎 OCR…",
            "  提示：ocr_text 覆盖 286/310 页",
            "  2026/12/10 启动任务",
            "  $ python run_ocr2.py --dst ocr_win",
        ):
            self.assertIsNone(ws.RE_PAGE_PROGRESS.search(noise), noise)

    def test_stage_progress_parser_mineru_and_eta(self):
        """StageProgressParser 应解析常规 ETA、MinerU 多窗口+tqdm 单调推进，并忽略噪声。"""
        from webui.jobs import StageProgressParser

        p_ocr = StageProgressParser("ocr")
        self.assertEqual(p_ocr.feed("  12/310  3.4s  预计剩余 80.2s"), (3.9, 12, 310, 80.2))
        self.assertEqual(p_ocr.feed("  60/120  预计剩余 1.5 分"), (50.0, 60, 120, 90.0))
        self.assertIsNone(p_ocr.feed("  [1/3] 提示信息"))
        self.assertIsNone(p_ocr.feed("  2026/12/22 启动任务"))

        p_mu = StageProgressParser("ocr")
        self.assertIsNone(p_mu.feed("Hybrid processing-window run. page_count=266, window_size=64, total_windows=5"))
        w1 = p_mu.feed("Hybrid processing window 1/5: pages 1-64/266 (64 pages)")
        self.assertEqual(w1, (0.0, 0, 266, None))
        seq = [
            p_mu.feed("Layout Predict:  50%|█████     | 32/64 [00:10<00:10, 3.20it/s]"),
            p_mu.feed("Layout Predict: 100%|██████████| 64/64 [00:20<00:00, 3.20it/s]"),
            p_mu.feed("VLM Predict:  55%|█████▌    | 131/238 [01:00<00:49, 2.18it/s]"),
            p_mu.feed("OCR-det:  49%|████▉     | 24/49 [00:05<00:05, 4.80it/s]"),
            p_mu.feed("OCR-rec: 100%|██████████| 100/100 [00:08<00:00, 12.5it/s]"),
        ]
        self.assertTrue(all(x is not None for x in seq))
        pcts = [x[0] for x in seq]
        pages = [x[1] for x in seq]
        self.assertEqual(pcts, sorted(pcts), pcts)
        self.assertGreater(pcts[-1], 20.0)
        self.assertLessEqual(pages[-1], 64)
        # 切换第二窗口并断言不会回退
        w2 = p_mu.feed("Hybrid processing window 2/5: pages 65-128/266 (64 pages)")
        self.assertEqual(w2[1], 64)
        self.assertEqual(w2[2], 266)
        self.assertGreaterEqual(w2[0], pcts[-1])
        # 低百分比早期阶段不回退已推进百分比
        back = p_mu.feed("Layout Predict:  10%|█         | 6/64 [00:01<00:09, 6.0it/s]")
        self.assertGreaterEqual(back[0], w2[0])

    def test_hub_run_preserves_page_total_on_stage_transition(self):
        """多阶段切换发送 ok 时保留上一阶段 page/total，不重置为 0。"""
        j = ws.Job("job-keep", "nonexistent-run-keep", ["all"], ["python", "bookflow.py", "all"])
        events = []
        fake_proc = mock.MagicMock()
        fake_proc.stdout = iter([
            "  $ python run_ocr.py --src pages --dst ocr\n",
            "  120/240  1.2s  预计剩余 12.0s\n",
            "  $ python make_md.py --src ocr\n",
        ])
        fake_proc.wait.return_value = 0

        with mock.patch.object(j, "push", side_effect=lambda ev, data: events.append((ev, data))):
            with mock.patch("subprocess.Popen", return_value=fake_proc):
                ws.HUB._run(j)

        ocr_ok = [d for ev, d in events if ev == "stage" and d.get("stage") == "ocr" and d.get("status") == "ok"]
        self.assertEqual(len(ocr_ok), 1)
        self.assertEqual(ocr_ok[0]["page"], 240)
        self.assertEqual(ocr_ok[0]["total"], 240)
        self.assertEqual(ocr_ok[0]["percent"], 100.0)

    def test_disk_poll_progress_limit_and_force_isolation(self):
        """_poll_stage_disk_progress 按 limit_pages 封顶，并在 --force 下忽略旧 mtime 文件。"""
        import time as _time
        from webui.jobs import _poll_stage_disk_progress

        tmp = tempfile.mkdtemp(prefix=".tmp-disk-poll-")
        try:
            pages = os.path.join(tmp, "work", "pages")
            os.makedirs(pages, exist_ok=True)
            with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump({"input": {"pages": 300}, "params": {"limit_pages": 20}}, f)
            now = _time.time()
            for i in range(1, 6):
                p = os.path.join(pages, "p-%03d.png" % i)
                with open(p, "wb") as f:
                    f.write(b"\x89PNG")
                os.utime(p, (now - 120, now - 120))
            # 非 --force：计入已有 5 页，目标取 min(300, 20) = 20
            self.assertEqual(
                _poll_stage_disk_progress(tmp, "render", ["bookflow.py", "render"], now),
                (5, 20),
            )
            # --force：负向反例——旧文件不得计入
            self.assertEqual(
                _poll_stage_disk_progress(tmp, "render", ["bookflow.py", "render", "--force"], now),
                (0, 20),
            )
            # --force 下写入 2 个新文件，只统计新文件
            for i in range(6, 8):
                p = os.path.join(pages, "p-%03d.png" % i)
                with open(p, "wb") as f:
                    f.write(b"\x89PNG")
                os.utime(p, (now + 1, now + 1))
            self.assertEqual(
                _poll_stage_disk_progress(tmp, "render", ["bookflow.py", "render", "--force"], now),
                (2, 20),
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_runs_stage_list_count_none_and_fallback(self):
        """未运行阶段 count 为 None；manifest 标 ok 但缺 count 时回退磁盘实际页数。"""
        import runs

        tmp = tempfile.mkdtemp(prefix=".tmp-stage-cnt-")
        try:
            pages = os.path.join(tmp, "work", "pages")
            os.makedirs(pages, exist_ok=True)
            for i in range(1, 4):
                with open(os.path.join(pages, "p-%03d.png" % i), "wb") as f:
                    f.write(b"\x89PNG")
            # 无 manifest（纯推断）：render=3，未跑阶段 count=None 而非 0
            st_inf = {s["stage"]: s for s in runs.stage_list(tmp)}
            self.assertEqual(st_inf["render"]["count"], 3)
            self.assertEqual(st_inf["ocr"]["status"], "missing")
            self.assertIsNone(st_inf["ocr"]["count"])
            self.assertIsNone(st_inf["repair"]["count"])
            self.assertIsNone(st_inf["layout"]["count"])
            # 有 manifest 且 render ok 但 count=None：回退到磁盘 3
            with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump({"stages": {
                    "render": {"status": "ok", "count": None},
                    "ocr": {"status": "missing", "count": None},
                }}, f)
            st_mf = {s["stage"]: s for s in runs.stage_list(tmp)}
            self.assertEqual(st_mf["render"]["count"], 3)
            self.assertIsNone(st_mf["ocr"]["count"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_webui_server_import_aliases_share_single_module(self):
        """`from webui import server` 与 `import server` 必须共享同一个模块对象。"""
        from webui import jobs as wj
        from webui import server as mod_pkg
        import server as mod_flat

        self.assertIs(mod_pkg, mod_flat)
        old_root = mod_flat.ROOT
        try:
            sentinel = os.path.join(ROOT, ".tmp-alias-sentinel")
            mod_flat.ROOT = sentinel
            self.assertEqual(wj._server_attr("ROOT", None), sentinel)
        finally:
            mod_flat.ROOT = old_root


class TestWebuiShellFast(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix=".tmp-webui-shell-")
        self._old_root = ws.ROOT
        ws.ROOT = self.tmp
        self._repo_patch = mock.patch.object(paths, "repo_root", lambda: self.tmp)
        self._repo_patch.start()

    def tearDown(self):
        self._repo_patch.stop()
        ws.ROOT = self._old_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_doctor_and_probe_local(self):
        st, d = _in_mem_req("GET", "/api/doctor")
        self.assertEqual(st, 200, d)
        self.assertIn("ok", d)
        self.assertIn("items", d)
        self.assertIn("python", d)

        # 不存在与非 PDF 应报错
        st_miss, _ = _in_mem_req("POST", "/api/probe-local", {"pdf_path": "nope.pdf"})
        self.assertEqual(st_miss, 404)

        txt = os.path.join(self.tmp, "note.txt")
        with open(txt, "w", encoding="utf-8") as f:
            f.write("hi")
        st_bad, _ = _in_mem_req("POST", "/api/probe-local", {"pdf_path": txt})
        self.assertEqual(st_bad, 400)

        pdf = os.path.join(self.tmp, "My Book (1).pdf")
        with open(pdf, "wb") as f:
            f.write(b"%PDF-1.4\n")
        with mock.patch.object(ws, "_pdf_pages", return_value=42):
            st_ok, info = _in_mem_req("POST", "/api/probe-local", {"pdf_path": pdf})
        self.assertEqual(st_ok, 200, info)
        self.assertEqual(info["path"], os.path.abspath(pdf))
        self.assertEqual(info["pages"], 42)
        self.assertEqual(info["meta"]["title"], "My Book")

    def test_chinese_upload_start_run_mineru_and_status_route(self):
        import urllib.parse

        pdf_bytes = b"%PDF-1.4\nhello"
        boundary = "----CnTestBound"
        mp = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="规训与惩罚.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode("utf-8") + pdf_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
        h = ws.Handler.__new__(ws.Handler)
        h.request_version = "HTTP/1.1"
        h.command = "POST"
        h.requestline = "POST /api/upload HTTP/1.1"
        h.path = "/api/upload"
        h.client_address = ("127.0.0.1", 0)
        h.close_connection = True
        h._headers_buffer = []
        h._cached_body = None
        h.rfile = io.BytesIO(mp)
        h.wfile = io.BytesIO()
        h.headers = email.parser.Parser().parsestr(
            f"Host: 127.0.0.1\r\nContent-Type: multipart/form-data; boundary={boundary}\r\nContent-Length: {len(mp)}\r\n\r\n"
        )
        with mock.patch.object(ws, "_pdf_pages", return_value=10):
            h._dispatch("POST")
        raw = h.wfile.getvalue()
        head_b, _, body_b = raw.partition(b"\r\n\r\n")
        self.assertIn(b"200", head_b.split(b"\r\n", 1)[0])
        up = json.loads(body_b.decode("utf-8"))
        self.assertEqual(up["upload_id"], "规训与惩罚")
        self.assertEqual(up["path"], "input/规训与惩罚/source.pdf")

        # 2) 创建任务并指定 ocr_engine=mineru
        calls = []
        with mock.patch.object(ws.HUB, "start", side_effect=_fake_start(calls)):
            st_run, d_run = _in_mem_req("POST", "/api/runs", {
                "pdf_path": up["path"],
                "book_id": up["upload_id"],
                "preset": "scan",
                "title": "规训与惩罚",
                "stages": ["all"],
                "params": {"ocr_engine": "mineru"},
            })
        self.assertEqual(st_run, 200, d_run)
        self.assertEqual(d_run["book_id"], "规训与惩罚")
        self.assertEqual(d_run["run_id"], "runs/规训与惩罚")
        self.assertTrue(calls)
        argv = calls[0][0]
        self.assertIn("--ocr-engine", argv)
        self.assertEqual(argv[argv.index("--ocr-engine") + 1], "mineru")

        # 3) URL 编码中文 run_id 查询状态返回 200
        enc_rid = urllib.parse.quote(d_run["run_id"], safe="")
        st_s, d_s = _in_mem_req("GET", f"/api/runs/{enc_rid}/status")
        self.assertEqual(st_s, 200, d_s)
        self.assertEqual(d_s["run"]["id"], "runs/规训与惩罚")

        # 4) 非法 ocr_engine 返回 400
        st_bad, _ = _in_mem_req("POST", "/api/runs", {
            "pdf_path": up["path"],
            "book_id": "bad-eng",
            "preset": "scan",
            "params": {"ocr_engine": "unknown_engine"},
        })
        self.assertEqual(st_bad, 400)

    def test_stages_all_resume_restart_and_missing_pdf(self):
        """POST /api/runs/{id}/stages/all 支持续跑、强制重跑，缺源 PDF 返回 400。"""
        root = _mk_run(self.tmp, "resume-book", lines=1)
        pdf = os.path.join(self.tmp, "src.pdf")
        with open(pdf, "wb") as f:
            f.write(b"%PDF-1.4\n")
        mf.set_input(root, pdf=pdf, title="续跑测试")

        calls = []
        with mock.patch.object(ws.HUB, "start", side_effect=_fake_start(calls)):
            st1, d1 = _in_mem_req("POST", "/api/runs/resume-book/stages/all", {"params": {"force": False}})
            self.assertEqual(st1, 200, d1)
            self.assertEqual(calls[0][1], ["all"])
            self.assertEqual(calls[0][0][2], "all")
            self.assertNotIn("--force", calls[0][0])

            st2, d2 = _in_mem_req("POST", "/api/runs/resume-book/stages/all", {"params": {"force": True}})
            self.assertEqual(st2, 200, d2)
            self.assertIn("--force", calls[1][0])

        # 缺源 PDF 时返回 400，不起空作业
        os.remove(pdf)
        st3, _d3 = _in_mem_req("POST", "/api/runs/resume-book/stages/all", {})
        self.assertEqual(st3, 400)

    def test_hub_abort_preserves_killed_and_exposes_last_job(self):
        """abort() 清理活跃作业后保留 killed 状态与 last_of，并随 /state 与 /status 透出。"""
        root = _mk_run(self.tmp, "abort-book", lines=1)
        hub = ws.Hub()
        j = ws.Job("job-x", "abort-book", ["all"], ["python", "bookflow.py"])
        j.cur_stage = "ocr"
        j.proc = mock.MagicMock()
        j.log("OCR 第 1/10 页")
        q_sub = __import__("queue").Queue()
        j.subs.append(q_sub)
        hub.jobs[j.id] = j
        hub.by_run["abort-book"] = j.id
        hub.last_by_run["abort-book"] = j.id

        with mock.patch("bookflow_lib.env.kill_tree") as mock_kill:
            self.assertTrue(hub.abort("abort-book"))
        mock_kill.assert_called_once_with(j.proc)
        self.assertEqual(j.status, "killed")
        self.assertIsNone(hub.running_of("abort-book"))
        self.assertIs(hub.last_of("abort-book"), j)

        events = []
        while not q_sub.empty():
            events.append(q_sub.get_nowait())
        self.assertTrue(any(ev == "job" and data.get("status") == "killed" for ev, data in events))

        with mock.patch.object(ws, "HUB", hub):
            st_state, d_state = _in_mem_req("GET", "/api/state")
            self.assertEqual(st_state, 200, d_state)
            hit = [r for r in d_state["runs"] if r["id"] == "abort-book"][0]
            self.assertIsNone(hit["active_job"])
            self.assertEqual(hit["last_job"]["status"], "killed")
            self.assertEqual(hit["last_job"]["cur_stage"], "ocr")
            self.assertIn("中断", hit["last_job"]["last_line"])

            st_stat, d_stat = _in_mem_req("GET", "/api/runs/abort-book/status")
            self.assertEqual(st_stat, 200, d_stat)
            self.assertIsNone(d_stat["active_job"])
            self.assertEqual(d_stat["last_job"]["job_id"], "job-x")

    def test_static_brand_icons_and_manifest_served(self):
        for route, want_sub in (
            ("/favicon.ico", "icon"),
            ("/favicon.svg", "svg"),
            ("/icon-192.png", "png"),
            ("/manifest.webmanifest", "manifest"),
        ):
            with self.subTest(route=route):
                code, hdrs, raw = _in_mem_raw("GET", route)
                self.assertEqual(code, 200)
                self.assertGreater(len(raw), 50)
                self.assertIn(want_sub, hdrs.get("content-type", "").lower())

    def test_apply_uses_bookflow_apply_with_then(self):
        root = _mk_run(self.tmp, "run-a", lines=1, verdict="B")
        jobs = []
        with mock.patch.object(ws.HUB, "start", _fake_start(jobs)):
            st, d = _in_mem_req("POST", "/api/runs/run-a/apply", {"confirm": True})
        self.assertEqual(st, 200, d)
        self.assertEqual(len(jobs), 1)
        argv, stages = jobs[0]
        self.assertEqual(argv[1], ws.BOOKFLOW)
        self.assertEqual(argv[2], "apply")
        self.assertIn("--apply", argv)
        self.assertIn("--then", argv)
        self.assertEqual(argv[argv.index("--then") + 1], "layout,md,epub")
        self.assertEqual(stages, ["apply", "layout", "md", "epub"])

    def test_runnable_stages_and_param_forwarding(self):
        _mk_run(self.tmp, "run-a", lines=1)
        for st_name in ("ocr2", "disagree", "decisions"):
            self.assertIn(st_name, ws.RUNNABLE)
        jobs = []
        with mock.patch.object(ws.HUB, "start", _fake_start(jobs)):
            st1, _ = _in_mem_req("POST", "/api/runs/run-a/stages/decisions",
                                 {"params": {"from_": "all", "merge": True}})
            st2, _ = _in_mem_req("POST", "/api/runs/run-a/stages/disagree",
                                 {"params": {"ocr_alt": "ocr_tess"}})
            st3, _ = _in_mem_req("POST", "/api/runs/run-a/stages/ocr2", {})
            st4, _ = _in_mem_req("POST", "/api/runs/run-a/stages/decisions",
                                 {"params": {"from_": "all", "merge": True, "with_dual": True}})
        self.assertEqual((st1, st2, st3, st4), (200, 200, 200, 200))
        self.assertIn("--from", jobs[0][0])
        self.assertEqual(jobs[0][0][jobs[0][0].index("--from") + 1], "all")
        self.assertIn("--merge", jobs[0][0])
        self.assertNotIn("--with-dual", jobs[0][0])
        self.assertEqual(jobs[0][1], ["decisions"])
        self.assertIn("--ocr-alt", jobs[1][0])
        self.assertEqual(jobs[1][0][jobs[1][0].index("--ocr-alt") + 1], "ocr_tess")
        self.assertEqual(jobs[2][0][2], "ocr2")
        self.assertIn("--with-dual", jobs[3][0])
        self.assertEqual(jobs[3][1], ["ocr2", "disagree", "decisions"])

    def test_status_and_figures_endpoints(self):
        root = _mk_run(self.tmp, "run-a", lines=1)
        st, d = _in_mem_req("GET", "/api/runs/run-a/status")
        self.assertEqual(st, 200, d)
        self.assertEqual(d["schema"], "bookflow.status")
        self.assertIn("next", d)

        # 1) fallback scanning images/ when report.json has no layout.regions.items
        img_dir = paths.images_dir(root, create=True)
        with open(os.path.join(img_dir, "fig-p002-1.png"), "wb") as f:
            f.write(b"PNG")
        with open(os.path.join(img_dir, "tbl-p005-1.png"), "wb") as f:
            f.write(b"PNG")
        st_f1, f1 = _in_mem_req("GET", "/api/runs/run-a/figures")
        self.assertEqual(st_f1, 200, f1)
        self.assertEqual(len(f1["items"]), 2)
        self.assertEqual(f1["items"][0]["kind"], "fig")
        self.assertEqual(f1["items"][0]["page"], 2)
        self.assertEqual(f1["items"][1]["kind"], "tbl_img")
        self.assertEqual(f1["items"][1]["page"], 5)

        # 2) prefer report.json layout.regions.items when present
        rep_p = os.path.join(paths.report_dir(root, create=True), "report.json")
        jsonio.write(rep_p, {
            "layout": {
                "regions": {
                    "items": [
                        {"kind": "fig", "page": 33, "name": "fig-p033-1.png", "caption": "图1.1 L架构"},
                        {"kind": "tbl_text", "page": 31, "name": "", "caption": "表1.1 对照表"},
                    ]
                }
            }
        }, indent=1)
        st_f2, f2 = _in_mem_req("GET", "/api/runs/run-a/figures")
        self.assertEqual(st_f2, 200, f2)
        self.assertEqual(len(f2["items"]), 2)
        self.assertEqual(f2["items"][0]["caption"], "图1.1 L架构")
        self.assertIn("images?name=fig-p033-1.png", f2["items"][0]["url"])
        self.assertIn("page?page=p-033.png", f2["items"][0]["page_url"])
        self.assertEqual(f2["items"][1]["kind"], "tbl_text")
        self.assertEqual(f2["items"][1]["url"], "")

    def test_decisions_view_kind_counts_and_empty_noise(self):
        _mk_run(self.tmp, "run-a", lines=2)
        st_eyes, d_eyes = _in_mem_req("GET", "/api/runs/run-a/decisions?only=eyes")
        self.assertEqual(st_eyes, 200, d_eyes)
        self.assertEqual(d_eyes["kind_counts"], {"eyes": 2, "noise": 0, "unlocated": 0, "all": 2})
        self.assertEqual(len(d_eyes["groups"]), 1)

        st_noise, d_noise = _in_mem_req("GET", "/api/runs/run-a/decisions?only=noise")
        self.assertEqual(st_noise, 200, d_noise)
        self.assertEqual(d_noise["kind_counts"], {"eyes": 2, "noise": 0, "unlocated": 0, "all": 2})
        self.assertEqual(d_noise["groups"], [])

    def test_decisions_batch_and_rule_scope_book(self):
        root = _mk_run(self.tmp, "run-a", lines=2)
        _, got = _in_mem_req("GET", "/api/runs/run-a/decisions")
        rev = got["revision"]

        # accept_confident dry-run
        st_dry, dry = _in_mem_req("POST", "/api/runs/run-a/decisions/batch", {
            "action": "accept_confident", "dry_run": True, "min_ratio": 10
        })
        self.assertEqual(st_dry, 200, dry)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["matched"], 2)

        # missing confirm -> 400
        st_nc, _ = _in_mem_req("POST", "/api/runs/run-a/decisions/batch", {
            "action": "accept_confident", "base_revision": rev
        })
        self.assertEqual(st_nc, 400)

        # apply accept_confident
        st_app, app = _in_mem_req("POST", "/api/runs/run-a/decisions/batch", {
            "action": "accept_confident", "confirm": True, "base_revision": rev,
            "min_ratio": 10, "actor": "agent:tester"
        })
        self.assertEqual(st_app, 200, app)
        self.assertEqual(app["changed"], 2)

        # rule/preview & rule/apply with scope="book"（包含未入表的新行 / 改判）
        ocr_p3 = os.path.join(paths.ocr_dir(root, "ocr_fix"), "p-003.png.json")
        jsonio.write(ocr_p3, {
            "name": "p-003.png", "w": 1000, "h": 1400,
            "lines": [{"x0": 10, "y0": 100.0, "x1": 900, "y1": 140.0,
                       "t": "这是已经第3行", "s": 0.9}]
        }, indent=1)
        st_rp, rp = _in_mem_req("POST", "/api/runs/run-a/rule/preview", {
            "pattern": "已经", "replacement": "己经", "scope": "book"
        })
        self.assertEqual(st_rp, 200, rp)
        self.assertEqual(rp["scope"], "book")
        self.assertEqual(rp["matched"], 1)

        st_ra, ra = _in_mem_req("POST", "/api/runs/run-a/rule/apply", {
            "pattern": "已经", "replacement": "己经", "scope": "book",
            "base_revision": rp["revision"], "confirm": True
        })
        self.assertEqual(st_ra, 200, ra)
        self.assertEqual(ra["scope"], "book")
        self.assertEqual(ra["changed"], 1)
        self.assertTrue(os.path.exists(os.path.join(paths.review_dir(root), "book_rules.json")))

    def test_group_verdict_batch(self):
        _mk_run(self.tmp, "run-a", lines=2, note="audit 词表建议 已经→己经；需看图确认")
        _, got = _in_mem_req("GET", "/api/runs/run-a/decisions")
        rev = got["revision"]
        grp = got["groups"][0]["group"]
        st, res = _in_mem_req("POST", "/api/runs/run-a/decisions/batch", {
            "action": "group_verdict",
            "group": grp,
            "verdict": "A",
            "base_revision": rev,
            "confirm": True,
            "actor": "人:测试",
        })
        self.assertEqual(st, 200, res)
        self.assertEqual(res["changed"], 2)
        self.assertEqual(res["verdict"], "A")

    def test_epub_context_and_asset_endpoints(self):
        root = _mk_run(self.tmp, "run-a", lines=1)

        # 0) 尚未生成 EPUB 时返回 200 + found=False + 人话提示
        st_no, no_ep = _in_mem_req("GET", "/api/runs/run-a/epub/context?name=fig-p002-1.png")
        self.assertEqual(st_no, 200, no_ep)
        self.assertFalse(no_ep["found"])
        self.assertIn("EPUB", no_ep["reason"])

        # 构造含章节标题、前后段落、目标图片、脚注与表格的真实 EPUB3
        rep_dir = paths.report_dir(root, create=True)
        img_dir = paths.images_dir(root, create=True)
        png_bytes = b"\x89PNG\r\n\x1a\nfake-fig-bytes"
        fig_path = os.path.join(img_dir, "fig-p002-1.png")
        with open(fig_path, "wb") as f:
            f.write(png_bytes)

        md_text = "\n".join([
            "# 第一章 拓扑模型",
            "",
            "前文第一段，讨论基础结构。",
            "",
            "前文第二段，引入主图[^1]。",
            "",
            "![图1.1 拓扑示意](images/fig-p002-1.png)",
            "",
            "后文第一段，对图1.1展开说明。",
            "",
            "```table",
            "甲　乙",
            "1　2",
            "```",
            "",
            "后文第二段，收束本章。",
            "",
            "[^1]: 这是测试脚注正文。",
        ])
        epub_path = os.path.join(rep_dir, "demo.epub")
        epub3.build(md_text, epub_path, title="测试书", base_dir=rep_dir)

        # 1) before=1, after=1 精确切片 + 脚注 + 本地 images/ 优先 URL
        st, d = _in_mem_req(
            "GET", "/api/runs/run-a/epub/context?name=fig-p002-1.png&before=1&after=1"
        )
        self.assertEqual(st, 200, d)
        self.assertTrue(d["found"])
        self.assertEqual(d["chapter_file"], "c001.xhtml")
        self.assertEqual(d["chapter_title"], "第一章 拓扑模型")
        self.assertEqual(d["total_matches"], 1)
        self.assertTrue(d["has_more_before"])
        self.assertTrue(d["has_more_after"])
        self.assertEqual(len(d["blocks"]), 3)
        self.assertEqual([b["kind"] for b in d["blocks"]], ["p", "figure", "p"])
        self.assertTrue(d["blocks"][1]["is_target"])
        self.assertEqual(d["blocks"][1]["caption"], "图1.1 拓扑示意")
        self.assertIn("/images?name=fig-p002-1.png", d["blocks"][1]["url"])
        self.assertEqual(len(d["footnotes"]), 1)
        self.assertEqual(d["footnotes"][0]["text"], "这是测试脚注正文。")

        # 2) 展开前后文覆盖全章（含 heading 与 table）
        st_exp, d_exp = _in_mem_req(
            "GET", "/api/runs/run-a/epub/context?name=fig-p002-1.png&before=10&after=10"
        )
        self.assertEqual(st_exp, 200, d_exp)
        self.assertFalse(d_exp["has_more_before"])
        self.assertFalse(d_exp["has_more_after"])
        kinds = [b["kind"] for b in d_exp["blocks"]]
        self.assertIn("heading", kinds)
        self.assertIn("table", kinds)

        # 3) 删除本地 images/ 后，上下文图片 URL 自动回退到 /epub/asset 且可正确读取
        os.remove(fig_path)
        st_fb, d_fb = _in_mem_req(
            "GET", "/api/runs/run-a/epub/context?name=fig-p002-1.png&before=0&after=0"
        )
        self.assertEqual(st_fb, 200, d_fb)
        asset_url = d_fb["blocks"][0]["url"]
        self.assertIn("/epub/asset?path=", asset_url)
        st_raw, hdrs, raw_bytes = _in_mem_raw("GET", asset_url)
        self.assertEqual(st_raw, 200)
        self.assertEqual(hdrs.get("content-type"), "image/png")
        self.assertEqual(raw_bytes, png_bytes)

        # 4) 未引用的图片返回 found=False
        st_miss, d_miss = _in_mem_req("GET", "/api/runs/run-a/epub/context?name=fig-p999-1.png")
        self.assertEqual(st_miss, 200, d_miss)
        self.assertFalse(d_miss["found"])

        # 5) 路径穿越与非法参数一律 400
        for bad_ctx in (
            "/api/runs/run-a/epub/context",
            "/api/runs/run-a/epub/context?name=../secret.png",
            "/api/runs/run-a/epub/context?name=a/b.png",
        ):
            st_b, _ = _in_mem_req("GET", bad_ctx)
            self.assertEqual(st_b, 400, bad_ctx)
        for bad_asset in (
            "/api/runs/run-a/epub/asset?path=content.opf",
            "/api/runs/run-a/epub/asset?path=../secret.png",
            "/api/runs/run-a/epub/asset?path=C:/secret.png",
        ):
            st_a, _ = _in_mem_req("GET", bad_asset)
            self.assertEqual(st_a, 400, bad_asset)

    def test_epub_context_window_limit_stops_has_more(self):
        """触达 max_window 上限时 has_more_before/after 必须为 False，避免死按钮。"""
        root = _mk_run(self.tmp, "run-long", lines=1)
        rep_dir = paths.report_dir(root, create=True)
        img_dir = paths.images_dir(root, create=True)
        with open(os.path.join(img_dir, "fig-p010-1.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nlong-ch")

        lines = ["# 长章节"]
        for i in range(65):
            lines += ["", "前文第 %d 段内容。" % (i + 1)]
        lines += ["", "![图10.1](images/fig-p010-1.png)"]
        for i in range(65):
            lines += ["", "后文第 %d 段内容。" % (i + 1)]
        epub3.build("\n".join(lines), os.path.join(rep_dir, "long.epub"), title="长书", base_dir=rep_dir)

        st1, d1 = _in_mem_req("GET", "/api/runs/run-long/epub/context?name=fig-p010-1.png&before=3&after=3")
        self.assertEqual(st1, 200, d1)
        max_win = d1["max_window"]
        self.assertEqual(max_win, 60)
        self.assertTrue(d1["has_more_before"])
        self.assertTrue(d1["has_more_after"])
        self.assertEqual(d1["remaining_before"], 63)

        st2, d2 = _in_mem_req(
            "GET", "/api/runs/run-long/epub/context?name=fig-p010-1.png&before=999&after=999"
        )
        self.assertEqual(st2, 200, d2)
        self.assertFalse(d2["has_more_before"], "触达上限后不应再提示可展开前文")
        self.assertFalse(d2["has_more_after"], "触达上限后不应再提示可展开后文")
        self.assertEqual(d2["remaining_before"], 6)
        self.assertEqual(d2["remaining_after"], 5)


@slow("http")
class TestWebuiShellHttp(unittest.TestCase):
    """真实 ThreadingHTTPServer 端到端冒烟，验证新路由 over HTTP。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix=".tmp-webui-shell-http-")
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

    def _req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json", "Content-Length": str(len(data))} if data is not None else {}
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        return r.status, json.loads(raw.decode("utf-8"))

    def test_http_endpoints_smoke(self):
        with mock.patch.object(paths, "repo_root", lambda: self.tmp):
            _mk_run(self.tmp, "run-http", lines=1)
            st1, doc = self._req("GET", "/api/doctor")
            self.assertEqual(st1, 200)
            self.assertIn("ok", doc)
            st2, st_res = self._req("GET", "/api/runs/run-http/status")
            self.assertEqual(st2, 200)
            self.assertEqual(st_res["schema"], "bookflow.status")
            st3, fig = self._req("GET", "/api/runs/run-http/figures")
            self.assertEqual(st3, 200)
            self.assertEqual(fig["items"], [])

    def test_head_no_body_and_keepalive_clean(self):
        """HTTP/1.1 Keep-Alive 上 HEAD /index.html 不写响应体，且后续 GET 帧同步正常。"""
        import socket
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(
                b"HEAD /index.html HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: keep-alive\r\n\r\n"
            )
            sock.settimeout(0.25)
            first = sock.recv(4096)
            sep = first.find(b"\r\n\r\n")
            self.assertGreater(sep, 0)
            self.assertIn(b"200 OK", first[:sep])
            self.assertEqual(first[sep + 4:], b"", "HEAD 响应不得携带响应体")
            sock.settimeout(5)
            sock.sendall(
                b"GET /api/version HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
            )
            rest = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                rest += chunk
            self.assertTrue(rest.startswith(b"HTTP/1.1 200 OK"))

    def test_negative_content_length_returns_400(self):
        """负 Content-Length 必须明确返回 400（走真实 HTTP 入口）。"""
        import socket
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(
                b"POST /api/probe-local HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Length: -1\r\n"
                b"Connection: close\r\n\r\n"
            )
            resp = sock.recv(4096)
            self.assertTrue(resp.startswith(b"HTTP/1.1 400"), resp[:120])

    def test_concurrent_stage_start_is_atomic(self):
        """6 并发 POST /stages/md 必须严格只有 1 个 200，其余 5 个 409。"""
        from concurrent.futures import ThreadPoolExecutor
        import time
        with mock.patch.object(paths, "repo_root", lambda: self.tmp):
            _mk_run(self.tmp, "run-race", lines=1)
            orig_build = ws.build_argv
            ws.build_argv = lambda *a, **kw: [sys.executable, "-c", "import time; time.sleep(0.5); print('ok')"]
            try:
                def fire(_):
                    return self._req("POST", "/api/runs/run-race/stages/md", body={})[0]
                with ThreadPoolExecutor(max_workers=6) as ex:
                    codes = list(ex.map(fire, range(6)))
            finally:
                ws.build_argv = orig_build
            time.sleep(0.7)
            self.assertEqual(sorted(codes), [200, 409, 409, 409, 409, 409], codes)

    def test_upload_oversize_413_no_tcp_rst(self):
        """10 轮 4 MiB 超限 multipart 上传（上限 1 MiB）必须稳定返回 413 且无 WinError 10053/10054。"""
        import http.client

        boundary = b"----Bookflow413Test"
        payload = b"%PDF-1.7\n" + (b"X" * (4 * 1024 * 1024))
        body = (
            b"--" + boundary + b"\r\n"
            b'Content-Disposition: form-data; name="file"; filename="big.pdf"\r\n'
            b"Content-Type: application/pdf\r\n\r\n"
            + payload
            + b"\r\n--" + boundary + b"--\r\n"
        )
        headers = {
            "Content-Type": "multipart/form-data; boundary=" + boundary.decode("ascii"),
            "Content-Length": str(len(body)),
            "Connection": "close",
        }
        with mock.patch.dict(os.environ, {"BOOKFLOW_MAX_UPLOAD_MB": "1"}, clear=False):
            for i in range(10):
                with self.subTest(round=i):
                    conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                    try:
                        conn.request("POST", "/api/upload", body=body, headers=headers)
                        resp = conn.getresponse()
                        raw = resp.read()
                    finally:
                        conn.close()
                    self.assertEqual(resp.status, 413, raw[:200])
                    self.assertEqual((resp.getheader("Connection") or "").lower(), "close")
                    doc = json.loads(raw.decode("utf-8"))
                    self.assertIn("超过上限", doc.get("error") or "")

            # 非 multipart 大请求体提前返回 400 同样不出现 TCP RST
            raw_big = b"Z" * (2 * 1024 * 1024)
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            try:
                conn.request(
                    "POST", "/api/upload", body=raw_big,
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Length": str(len(raw_big)),
                        "Connection": "close",
                    },
                )
                resp = conn.getresponse()
                raw = resp.read()
            finally:
                conn.close()
            self.assertEqual(resp.status, 400, raw[:200])
            self.assertEqual((resp.getheader("Connection") or "").lower(), "close")


if __name__ == "__main__":
    unittest.main()
