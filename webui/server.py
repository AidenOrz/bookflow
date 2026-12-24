"""bookflow.webui.server — 本地 Web 工作台的后端（纯标准库 HTTP 路由与 SSE 服务）。

职责拆分为四个同包模块：
- `webui.jobs`  ：作业队列、日志环形缓冲、预设与命令历史记录
- `webui.crops` ：路径安全解析与页图/行切片图裁剪
- `webui.views` ：裁决/QA/报告/图示投影、PDF 探测与参数/命令行组装
- `webui.server`：HTTP 路由、`Handler`、SSE 推送与服务启动
"""
import atexit
import json
import mimetypes
import os
import queue
import re
import shutil
import signal
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CODE_ROOT = os.path.dirname(HERE)
STATIC = os.path.join(HERE, "static")
if CODE_ROOT not in sys.path:
    sys.path.insert(0, CODE_ROOT)

import decisions as dec        # noqa: E402
import jsonio                  # noqa: E402
import lease as lease_mod      # noqa: E402
import manifest as mf          # noqa: E402
import paths                   # noqa: E402
import runs                    # noqa: E402
import status as status_mod    # noqa: E402

paths.load_local_env()
ROOT = paths.data_root()

mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("image/x-icon", ".ico")
mimetypes.add_type("image/svg+xml", ".svg")

from webui.crops import _safe_rel, crop_png, page_png  # noqa: E402
from webui.jobs import (                               # noqa: E402
    BOOKFLOW,
    HUB,
    LOG_KEEP,
    PRESETS,
    PY,
    RE_PAGE_PROGRESS,
    RE_STAGE_HINT,
    RUNNABLE,
    SSE_REPLAY,
    Hub,
    Job,
    _ALL_STAGE_ORDER,
    _SCRIPT_STAGE_HINTS,
    _now,
    all_presets,
    delete_custom_preset,
    preset_of,
    record_command,
    save_custom_preset,
)
from webui.views import (                              # noqa: E402
    MAX_JSON_BYTES,
    QA_LEVELS,
    QA_LIST_CAPS,
    QA_LOWER_BOUND_KINDS,
    RERUN_PARAM_KEYS,
    PayloadTooLarge,
    _apply_target,
    _ascii_name,
    _bf_args,
    _diff_of,
    _fallback_id,
    _has_pages,
    _item_view,
    _lease_conflict_of,
    _load_decisions,
    _parse_multipart,
    _pdf_meta,
    _pdf_pages,
    _qa_issue_list,
    _qa_page_no,
    _qa_total,
    _qa_triple,
    _sanitize_id,
    _suggestion_of,
    build_argv,
    decisions_view,
    epub_asset_bytes,
    epub_context_view,
    figures_view,
    max_upload_bytes,
    page_lines_view,
    plan_view,
    qa_counts,
    qa_issues,
    qa_lower_bound,
    report_view,
    resolve_params,
    restore_input,
    restore_params,
    save_note_binding,
    save_toc_override,
    stream_multipart_upload,
)

API_VERSION = "bookflow-webui/1"


def _json(handler, obj, code=200):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    if getattr(handler, "close_connection", False):
        handler.send_header("Connection", "close")
    handler.end_headers()
    if getattr(handler, "command", "GET") != "HEAD":
        handler.wfile.write(body)
    try:
        handler.wfile.flush()
    except OSError:
        pass


def _err(handler, msg, code=400, detail=""):
    _json(handler, {"error": msg, "detail": detail}, code)


class Handler(BaseHTTPRequestHandler):
    server_version = "bookflow-webui/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _body(self):
        """读完整条请求体（一条连接上的多条请求不串包；非上传请求受 MAX_JSON_BYTES 限制）。"""
        if getattr(self, "_cached_body", None) is not None:
            return self._cached_body
        raw_cl = (self.headers.get("Content-Length") or "").strip()
        if raw_cl:
            try:
                n = int(raw_cl)
            except ValueError:
                self.close_connection = True
                raise ValueError("非法的 Content-Length：%r" % (raw_cl,))
        else:
            n = 0
        if n < 0:
            self.close_connection = True
            raise ValueError("Content-Length 不能为负数")
        if n > MAX_JSON_BYTES:
            self.close_connection = True
            raise PayloadTooLarge(
                "请求体超过上限（最大 %d MiB）" % (MAX_JSON_BYTES // (1024 * 1024))
            )
        self._cached_body = self.rfile.read(n) if n else b""
        return self._cached_body

    def handle_one_request(self):
        """每条请求进来时先清掉上一条留下的 body 缓存，再走正常流程。"""
        self._cached_body = None
        return BaseHTTPRequestHandler.handle_one_request(self)

    def _json_body(self):
        raw = self._body()
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise ValueError("请求体不是合法 JSON：%s" % e)

    def _send_bytes(self, data, ctype, code=200, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        extra_headers = dict(extra or {})
        if self.close_connection and not any(k.lower() == "connection" for k in extra_headers):
            extra_headers["Connection"] = "close"
        for k, v in extra_headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        try:
            self.wfile.flush()
        except OSError:
            pass

    def _drain_and_close_after_error(self, max_seconds=1.0):
        """提前返回 413/400 后先半关闭写端（FIN）再限时排空未读请求体，防止 Windows 发 TCP RST。"""
        self.close_connection = True
        sock = getattr(self, "connection", None)
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            return
        try:
            prev_timeout = sock.gettimeout()
        except OSError:
            return
        deadline = time.monotonic() + max_seconds
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                sock.settimeout(min(0.2, left))
                chunk = sock.recv(65536)
                if not chunk:
                    break
        except OSError:
            pass
        finally:
            try:
                sock.settimeout(prev_timeout)
            except OSError:
                pass

    # ---- 分发 ----
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def _dispatch(self, method):
        u = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(u.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            # /api/upload 走流式分块落盘，禁止提前把整份大 PDF 读入内存
            if not (method == "POST" and path == "/api/upload"):
                self._body()
            if path.startswith("/api/"):
                return self._api(method, path, q)
            return self._static(path)
        except PayloadTooLarge as e:
            self.close_connection = True
            _err(self, str(e), 413)
            self._drain_and_close_after_error()
            return
        except ValueError as e:
            early_close = bool(self.close_connection)
            _err(self, str(e), 400)
            if early_close:
                self._drain_and_close_after_error()
            return
        except dec.LockTimeout as e:
            return _err(self, str(e), 409)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                return _err(self, "后端异常：%s" % e, 500)
            except Exception:
                return

    # ---- 静态 ----
    def _static(self, path):
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        if rel.startswith("static/"):
            rel = rel[len("static/"):]
        p = _safe_rel(STATIC, rel)
        if not p or not os.path.isfile(p):
            p = os.path.join(STATIC, "index.html")
            if not os.path.isfile(p):
                return _err(self, "前端还没构建：缺少 %s" % p, 404)
        ctype = mimetypes.guess_type(p)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        with open(p, "rb") as f:
            data = f.read()
        self._send_bytes(data, ctype)

    # ---- API ----
    def _api(self, method, path, q):
        parts = [p for p in path.split("/") if p]

        if parts == ["api", "state"] and method == "GET":
            items = [self._attach_jobs(r["id"], dict(r)) for r in runs.all_summaries(ROOT)]
            return _json(self, {
                "version": API_VERSION,
                "cwd": ROOT,
                "presets": all_presets(ROOT),
                "runnable": list(RUNNABLE),
                "runs": items,
            })

        if parts == ["api", "presets"] and method == "GET":
            return _json(self, {"presets": all_presets(ROOT)})

        if parts == ["api", "presets"] and method == "POST":
            body = self._json_body()
            saved = save_custom_preset(ROOT, body)
            return _json(self, {"preset": saved, "presets": all_presets(ROOT)})

        if len(parts) == 3 and parts[0] == "api" and parts[1] == "presets" and method == "DELETE":
            pid = urllib.parse.unquote(parts[2])
            ok = delete_custom_preset(ROOT, pid)
            if not ok:
                return _err(self, "找不到自定义方案：%s" % pid, 404)
            return _json(self, {"deleted": pid, "presets": all_presets(ROOT)})

        if parts == ["api", "version"] and method == "GET":
            return _json(self, {
                "app_version": paths.APP_VERSION,
                "api_version": API_VERSION,
                "data_root": ROOT,
                "code_root": paths.code_root(),
                "data_mode": paths.data_root_mode()[1],
                "max_upload_mb": max_upload_bytes() // (1024 * 1024),
            })

        if parts == ["api", "doctor"] and method == "GET":
            return _json(self, status_mod.doctor())

        if parts == ["api", "probe-local"] and method == "POST":
            body = self._json_body()
            if not isinstance(body, dict):
                return _err(self, "请求体必须是 JSON 对象", 400)
            raw = str(body.get("pdf_path") or "").strip().strip('"').strip("'")
            if not raw:
                return _err(self, "缺少 pdf_path", 400)
            pdf_abs = raw if os.path.isabs(raw) else os.path.join(ROOT, raw.replace("/", os.sep))
            pdf_abs = os.path.abspath(pdf_abs)
            if not os.path.isfile(pdf_abs):
                return _err(self, "找不到 PDF 文件：%s" % raw, 404)
            if not pdf_abs.lower().endswith(".pdf"):
                return _err(self, "仅支持 .pdf 文件：%s" % raw, 400)
            return _json(self, {
                "path": pdf_abs,
                "pages": _pdf_pages(pdf_abs),
                "meta": _pdf_meta(pdf_abs),
            })

        if parts == ["api", "upload"] and method == "POST":
            return self._upload()

        if parts == ["api", "runs"] and method == "POST":
            return self._start_run()

        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "runs":
            rid, root, rest = None, None, None
            if parts[2] == "runs" and len(parts) >= 4:
                cand = "runs/" + parts[3]
                d = runs.resolve(cand, ROOT)
                if d and os.path.isdir(d):
                    rid, root, rest = cand, d, parts[4:]
            if root is None:
                cand = parts[2]
                d = runs.resolve(cand, ROOT)
                if d and os.path.isdir(d):
                    rid, root, rest = cand, d, parts[3:]
            if root is None:
                return _err(self, "run 不存在：%s" % parts[2], 404)
            return self._run_api(method, rid, root, rest, q)

        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "jobs":
            j = HUB.get(parts[2])
            if not j:
                return _err(self, "job 不存在：%s" % parts[2], 404)
            if len(parts) == 4 and parts[3] == "stream" and method == "GET":
                return self._stream(j)
            return _json(self, j.snapshot())

        return _err(self, "没有这个接口：%s %s" % (method, path), 404)

    def _conflict_response(self, conflict):
        if conflict.get("kind") == "lease":
            holder = conflict.get("holder") or {}
            return _err(self, conflict["reason"], 409,
                        detail="持有者：%s" % (holder.get("owner") or "?"))
        return _err(self, conflict["reason"], 409,
                    detail="revision %s -> %s" % (conflict["expected"],
                                                 conflict["actual"]))

    def _resolve_rule_scope_and_ocr(self, root, action_label):
        body = self._json_body()
        if not isinstance(body, dict):
            _err(self, "请求体必须是 JSON 对象", 400)
            return None
        scope = body.get("scope") or "decisions"
        if scope not in ("decisions", "book"):
            _err(self, "scope 必须是 decisions 或 book：%r" % (scope,), 400)
            return None
        ocr_dir = ""
        if scope == "book":
            from bookflow_lib.sources import resolve_for_run
            res_src = resolve_for_run(root)
            ocr_dir = res_src.chosen_dir if res_src.ok else ""
            if not ocr_dir or not os.path.isdir(ocr_dir):
                _err(self, "找不到可用的 OCR 目录，无法按全书范围%s规则" % action_label, 400)
                return None
        return body, scope, ocr_dir

    def _run_api(self, method, rid, root, rest, q):
        if len(rest) == 2 and rest[0] == "stages" and method == "POST":
            return self._api_run_stage(rid, root, rest[1])
        if rest == ["lease"] and method in ("GET", "POST", "DELETE"):
            return self._lease_api(method, root)
        routes = {
            ("POST", ("stages",)): lambda: _err(self, "缺少阶段名", 400),
            ("POST", ("abort",)): lambda: _json(self, {"ok": HUB.abort(rid)}),
            ("GET", ("decisions",)): lambda: _json(self, decisions_view(root, rid, q.get("only") or "eyes")),
            ("POST", ("decisions",)): lambda: self._api_decisions_post(root),
            ("POST", ("decisions", "relocate")): lambda: self._api_decisions_relocate(root),
            ("POST", ("decisions", "batch")): lambda: self._api_decisions_batch(root),
            ("GET", ("crop",)): lambda: self._api_media_crop(root, q),
            ("GET", ("page",)): lambda: self._api_media_page(root, q),
            ("GET", ("page-lines",)): lambda: self._api_media_page_lines(root, q),
            ("GET", ("images",)): lambda: self._api_media_images(root, q),
            ("POST", ("apply", "preview")): lambda: _json(self, plan_view(root)),
            ("POST", ("apply",)): lambda: self._api_apply_exec(rid, root),
            ("GET", ("status",)): lambda: self._api_status(rid, root),
            ("GET", ("figures",)): lambda: _json(self, figures_view(root, rid)),
            ("GET", ("report",)): lambda: _json(self, report_view(root)),
            ("POST", ("toc", "override")): lambda: _json(self, save_toc_override(root, self._json_body())),
            ("POST", ("notes", "bind")): lambda: _json(self, save_note_binding(root, self._json_body())),
            ("GET", ("collab",)): lambda: self._api_collab_get(root),
            ("POST", ("rule", "preview")): lambda: self._api_rule_preview(root),
            ("POST", ("rule", "apply")): lambda: self._api_rule_apply(root),
            ("GET", ("manifest",)): lambda: _json(self, mf.read(root)),
            ("GET", ("markdown",)): lambda: self._api_markdown(root, q),
            ("GET", ("file",)): lambda: self._api_file(root, q),
            ("GET", ("epub",)): lambda: self._api_epub(root),
            ("GET", ("epub", "context")): lambda: self._api_epub_context(rid, root, q),
            ("GET", ("epub", "asset")): lambda: self._api_epub_asset(root, q),
        }
        handler = routes.get((method, tuple(rest)))
        if handler is not None:
            return handler()
        return _err(self, "没有这个接口：%s /api/runs/%s/%s" % (
            method, rid, "/".join(rest)), 404)

    def _attach_jobs(self, rid, obj):
        act = HUB.running_of(rid)
        last = HUB.last_of(rid)
        obj["active_job"] = act.snapshot() if act else None
        obj["last_job"] = last.snapshot() if last else None
        return obj

    def _api_run_stage(self, rid, root, stage):
        if stage not in RUNNABLE:
            return _err(self, "未知阶段：%s（可选 %s）" % (stage, "/".join(RUNNABLE)), 400)
        if HUB.running_of(rid):
            return _err(self, "这个 run 已经有作业在跑", 409)
        body = self._json_body()
        if not isinstance(body, dict):
            return _err(self, "请求体必须是 JSON 对象", 400)
        explicit = dict(body.get("params") or {})
        for k in ("ocr_engine", "from_", "from", "merge", "with_dual", "ocr_alt", "ocr_src", "only", "out",
                  "pages", "dst", "lang", "psm", "tessdata", "limit_pages", "force"):
            if k in body and k not in explicit and body[k] is not None:
                explicit[k] = body[k]
        if "from" in explicit and "from_" not in explicit:
            explicit["from_"] = explicit.pop("from")
        params = restore_params(root, explicit)
        eng = params.get("ocr_engine")
        if eng not in (None, "") and eng not in ("auto", "mineru", "rapidocr"):
            return _err(self, "不支持的 ocr_engine：%r（仅支持 auto / mineru / rapidocr）" % (eng,), 400)
        inp = restore_input(root)
        pdf = body.get("pdf") or inp["pdf"]
        if stage == "all" and not (pdf and os.path.isfile(pdf)):
            return _err(self, "找不到源 PDF，无法续跑/重跑全流程：%s" % (pdf or "（空）"), 400)
        argv = build_argv(root, [stage], params, pdf=pdf,
                          title=body.get("title") or inp["title"],
                          author=body.get("author") or inp["author"],
                          publisher=body.get("publisher") or inp["publisher"])
        if stage == "all":
            job_stages = ["all"]
        elif stage == "decisions" and params.get("with_dual"):
            job_stages = ["ocr2", "disagree", "decisions"]
        else:
            job_stages = [stage]
        j = HUB.start_if_idle(rid, argv, job_stages)
        if j is None:
            return _err(self, "这个 run 已经有作业在跑", 409)
        return _json(self, {"job_id": j.id, "resolved": params,
                            "argv": argv[2:]})

    def _api_decisions_post(self, root):
        body = self._json_body()
        base = body.get("base_revision")
        if base is None:
            return _err(self, "缺少 base_revision（提交裁决必须带上打开清单时看到的 "
                              "revision，见 API.md §4）", 400)
        p_dec = paths.decisions_path(root)
        if not os.path.exists(p_dec):
            return _err(self, "裁决没有写盘（1 处问题）", 400,
                        detail="找不到裁决表 %s（先跑 decisions 阶段）" % p_dec)
        res = dec.submit(
            p_dec, body.get("updates") or [], base_revision=base,
            lease_token=body.get("lease_token"),
            actor=body.get("actor") or "",
            default_actor="webui", now=_now(),
            force_l3=bool(body.get("force_l3")))
        if res.get("conflict"):
            return self._conflict_response(res["conflict"])
        errors = res.get("errors") or []
        if errors:
            return _err(self, "裁决没有写盘（%d 处问题）" % len(errors), 400,
                        detail=" | ".join(errors[:20]))
        return _json(self, {
            "changed": res["changed"], "skipped": res["skipped"], "errors": [],
            "revision": res["revision"],
            "escalated_l3": res["escalated_l3"],
            "confirm_rate": res["confirm_rate"],
            "remaining_pending": res["remaining_pending"],
            "stop_hints": res["stop_hints"],
        })

    def _api_decisions_relocate(self, root):
        body = self._json_body()
        if not isinstance(body, dict):
            return _err(self, "请求体必须是 JSON 对象", 400)
        res = dec.relocate(paths.decisions_path(root), body.get("key"), body.get("action"),
                           body.get("base_revision"), y0=body.get("y0"), text=body.get("text"),
                           page=body.get("page"),
                           lease_token=body.get("lease_token"), actor=body.get("actor") or "webui")
        if res["conflict"]:
            return _err(self, res["conflict"]["reason"], 409)
        if not res["ok"]:
            return _err(self, res["error"] or "操作失败", 400)
        return _json(self, res)

    def _api_decisions_batch(self, root):
        body = self._json_body()
        if not isinstance(body, dict):
            return _err(self, "请求体必须是 JSON 对象", 400)
        action = str(body.get("action") or "").strip()
        p_dec = paths.decisions_path(root)
        if not os.path.exists(p_dec):
            return _err(self, "找不到裁决表 %s（先跑 decisions 阶段）" % p_dec, 404)
        if action == "accept_confident":
            dry_run = bool(body.get("dry_run"))
            if not dry_run:
                if body.get("confirm") is not True:
                    return _err(self, "缺少 confirm=true（批量采纳必须显式确认）", 400)
                if body.get("base_revision") is None:
                    return _err(self, "缺少 base_revision（批量采纳必须带打开清单时的 revision）", 400)
            min_ratio = body.get("min_ratio") if body.get("min_ratio") is not None else 10.0
            res = dec.accept_confident(
                p_dec,
                body.get("base_revision"),
                min_ratio=min_ratio,
                only=body.get("only") or "eyes",
                dry_run=dry_run,
                lease_token=body.get("lease_token"),
                actor=body.get("actor") or "rule:confident",
                now=_now(),
            )
        elif action == "group_verdict":
            if body.get("confirm") is not True:
                return _err(self, "缺少 confirm=true（整组裁决必须显式确认）", 400)
            if body.get("base_revision") is None:
                return _err(self, "缺少 base_revision（整组裁决必须带打开清单时的 revision）", 400)
            res = dec.apply_group_verdict(
                p_dec,
                body.get("group") or "",
                body.get("verdict") or "",
                body.get("base_revision"),
                only=body.get("only") or "eyes",
                lease_token=body.get("lease_token"),
                actor=body.get("actor") or "webui",
                now=_now(),
            )
        else:
            return _err(self, "未知批量操作：%s（支持 accept_confident / group_verdict）" % action, 400)

        if res.get("conflict"):
            return self._conflict_response(res["conflict"])
        errors = res.get("errors") or []
        if errors or not res.get("ok"):
            return _err(self, "批量裁决没有写盘（%d 处问题）" % max(1, len(errors)), 400,
                        detail=" | ".join(errors[:20]))
        return _json(self, res)

    def _api_media_crop(self, root, q):
        ctx_n = q.get("context")
        kw = {}
        if ctx_n not in (None, ""):
            try:
                kw["context"] = max(0, int(ctx_n))
            except (TypeError, ValueError):
                kw["context"] = 5
        data, why = crop_png(root, q.get("page"), q.get("y0"), q.get("height"), **kw)
        if data is None:
            return _err(self, why, 404)
        extra = {"X-Crop-Warning": urllib.parse.quote(why)} if why else None
        return self._send_bytes(data, "image/png", extra=extra)

    def _api_media_page(self, root, q):
        data, why = page_png(root, q.get("page"), q.get("box"))
        if data is None:
            return _err(self, why, 404)
        return self._send_bytes(data, "image/png")

    def _api_media_page_lines(self, root, q):
        data = page_lines_view(root, q.get("page"), q.get("src"))
        if data is None:
            return _err(self, "当前正文源没有该页的 OCR 行", 404)
        return _json(self, data)

    def _api_media_images(self, root, q):
        p = _safe_rel(paths.images_dir(root), q.get("name") or "")
        if not p or not os.path.isfile(p):
            return _err(self, "找不到插图", 404)
        with open(p, "rb") as f:
            return self._send_bytes(f.read(), "image/png")

    def _api_apply_exec(self, rid, root):
        body = self._json_body()
        if body.get("confirm") is not True:
            return _err(self, "缺少 confirm=true（回填会覆写页级 JSON，必须显式确认）", 400)
        if HUB.running_of(rid):
            return _err(self, "这个 run 已经有作业在跑", 409)
        lc = _lease_conflict_of(root, body.get("lease_token"))
        if lc:
            return _err(self, lc["reason"], 409,
                        detail="持有者：%s" % (((lc.get("holder") or {}).get("owner")) or "?"))
        src, why, _nc = _apply_target(root)
        if not src:
            return _err(self, why, 400)
        raw_then = body.get("then")
        if raw_then is None:
            then_stages = ["layout", "md", "epub"]
        elif isinstance(raw_then, list):
            then_stages = [str(s).strip() for s in raw_then if str(s).strip()]
        else:
            then_stages = [s.strip() for s in str(raw_then).split(",") if s.strip()]
        argv = [PY, BOOKFLOW, "apply", "--work", root,
                "--src", os.path.basename(src), "--apply"]
        if then_stages:
            argv += ["--then", ",".join(then_stages)]
        j = HUB.start_if_idle(rid, argv, ["apply"] + then_stages)
        if j is None:
            return _err(self, "这个 run 已经有作业在跑", 409)
        return _json(self, {"job_id": j.id})

    def _api_status(self, rid, root):
        st = status_mod.book_status(root, repo=ROOT)
        if st is None:
            return _err(self, "找不到 run：%s" % rid, 404)
        return _json(self, self._attach_jobs(rid, dict(st)))

    def _api_collab_get(self, root):
        doc, p_dec = _load_decisions(root)
        if doc is None:
            if not os.path.exists(p_dec):
                return _json(self, {"missing": True, "revision": 0,
                                    "lease": lease_mod.state({}),
                                    "collab": dec.collab_stats({})})
            return _err(self, "裁决表读不出来：%s" % p_dec, 500)
        return _json(self, {
            "missing": False,
            "revision": dec.revision_of(doc),
            "lease": lease_mod.state(doc),
            "collab": dec.collab_stats(doc),
        })

    def _api_rule_preview(self, root):
        resolved = self._resolve_rule_scope_and_ocr(root, "预览")
        if resolved is None:
            return
        body, scope, ocr_dir = resolved
        doc, p_dec = _load_decisions(root)
        if doc is None:
            if scope == "decisions":
                return _err(self, "找不到裁决表 %s（先跑 decisions 阶段）" % p_dec, 404)
            doc = {"version": 1, "revision": 0, "decisions": []}
        prev = dec.preview_rule(
            doc,
            body.get("pattern") or "",
            body.get("replacement") if body.get("replacement") is not None else "",
            exclude=body.get("exclude") or "",
            group=body.get("group") or "",
            only=body.get("only") or "eyes",
            include_judged=bool(body.get("include_judged")),
            scope=scope,
            ocr_dir=ocr_dir,
        )
        if not prev.get("ok"):
            return _err(self, prev.get("error") or "规则无效", 400)
        out = dict(prev)
        out.pop("updates", None)
        return _json(self, out)

    def _api_rule_apply(self, root):
        resolved = self._resolve_rule_scope_and_ocr(root, "应用")
        if resolved is None:
            return
        body, scope, ocr_dir = resolved
        base = body.get("base_revision")
        if base is None:
            return _err(self, "缺少 base_revision（批量应用规则必须带打开清单时的 revision）", 400)
        if body.get("confirm") is not True:
            return _err(self, "缺少 confirm=true（批量按规则改写裁决表必须显式确认）", 400)
        p_dec = paths.decisions_path(root)
        if scope == "decisions" and not os.path.exists(p_dec):
            return _err(self, "找不到裁决表 %s（先跑 decisions 阶段）" % p_dec, 404)
        res = dec.apply_rule(
            p_dec,
            body.get("pattern") or "",
            body.get("replacement") if body.get("replacement") is not None else "",
            base,
            exclude=body.get("exclude") or "",
            group=body.get("group") or "",
            only=body.get("only") or "eyes",
            include_judged=bool(body.get("include_judged")),
            lease_token=body.get("lease_token"),
            actor=body.get("actor") or "rule:l2",
            now=_now(),
            scope=scope,
            ocr_dir=ocr_dir,
        )
        if res.get("conflict"):
            return self._conflict_response(res["conflict"])
        errors = res.get("errors") or []
        if errors:
            return _err(self, "L2 规则没有写盘（%d 处问题）" % len(errors), 400,
                        detail=" | ".join(errors[:20]))
        return _json(self, res)

    def _api_markdown(self, root, q):
        p = _safe_rel(paths.report_dir(root), q.get("path") or "book.md")
        if not p or not os.path.isfile(p):
            return _err(self, "找不到 %s" % (q.get("path") or "book.md"), 404)
        with open(p, "rb") as f:
            return self._send_bytes(f.read(), "text/plain; charset=utf-8")

    def _api_file(self, root, q):
        p = _safe_rel(paths.report_dir(root), q.get("path") or "")
        if not p or not os.path.isfile(p):
            return _err(self, "找不到该文件", 404)
        ctype = mimetypes.guess_type(p)[0] or "text/plain"
        if ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        with open(p, "rb") as f:
            return self._send_bytes(f.read(), ctype)

    def _api_epub(self, root):
        has, p = runs._epub_of(root)
        if not has:
            return _err(self, "这本还没有 EPUB", 404)
        with open(p, "rb") as f:
            data = f.read()
        name = os.path.basename(p)
        return self._send_bytes(
            data, "application/epub+zip", 200,
            {"Content-Disposition": 'attachment; filename="%s"; filename*=UTF-8\'\'%s'
                                    % (_ascii_name(name), urllib.parse.quote(name))})

    def _api_epub_context(self, rid, root, q):
        def _int_q(k, default):
            v = q.get(k)
            if v in (None, ""):
                return default
            try:
                return int(v)
            except (TypeError, ValueError):
                raise ValueError("参数 %s 必须是整数：%r" % (k, v))
        return _json(self, epub_context_view(
            root, rid, q.get("name"),
            before=_int_q("before", 3),
            after=_int_q("after", 3),
            match=_int_q("match", 0),
        ))

    def _api_epub_asset(self, root, q):
        data, ctype, why = epub_asset_bytes(root, q.get("path"))
        if data is None:
            return _err(self, why, 404)
        return self._send_bytes(data, ctype)

    # ---- 租约 ----
    def _lease_api(self, method, root):
        if method == "GET":
            doc, p = _load_decisions(root)
            if doc is None:
                if not os.path.exists(p):
                    return _err(self, "找不到裁决表 %s（先跑 decisions 阶段，租约住在它顶层）"
                                % p, 404)
                return _err(self, "裁决表读不出来：%s（文件在，但 JSON 坏了或没有读权限）"
                            % p, 500)
            return _json(self, {"lease": lease_mod.state(doc),
                                "revision": dec.revision_of(doc)})
        body = self._json_body()
        if not isinstance(body, dict):
            return _err(self, "请求体必须是 JSON 对象", 400)
        p = paths.decisions_path(root)
        if method == "POST":
            res = lease_mod.acquire(
                p, body.get("owner"), role=body.get("role") or "human",
                ttl_minutes=body.get("ttl_minutes"), keys=body.get("keys"),
                base_revision=body.get("base_revision"),
                force=bool(body.get("force")))
            return self._lease_out(res)
        res = lease_mod.release(p, body.get("token"))
        return self._lease_out(res)

    def _lease_out(self, res):
        if res.get("ok"):
            return _json(self, {"token": res.get("token") or "",
                                "lease": res.get("lease") or lease_mod.state({}),
                                "revision": res.get("revision")})
        if res.get("conflict"):
            conf = res["conflict"]
            kind = conf.get("kind") or "io"
            code = {"revision": 409, "lease": 409, "argument": 400,
                    "missing": 404}.get(kind, 500)
            holder = conf.get("holder") or {}
            return _err(self, conf.get("reason") or "租约操作失败", code,
                        detail="持有者：%s（%s）" % (holder.get("owner") or "—",
                                                  lease_mod.describe(holder))
                        if holder.get("present") else "")
        return _json(self, {"ok": False, "reason": res.get("reason") or "",
                            "lease": lease_mod.state({}), "revision": None})

    # ---- 上传（流式分块落盘） ----
    def _upload(self):
        ctype = self.headers.get("Content-Type") or ""
        m = re.search(r'boundary=(?:"([^;]+)"|([^;]+))', ctype)
        if "multipart/form-data" not in ctype or not m:
            self.close_connection = True
            _err(self, "需要 multipart/form-data", 400)
            self._drain_and_close_after_error()
            return
        boundary = (m.group(1) or m.group(2)).strip().strip('"').encode("latin-1")
        raw_cl = (self.headers.get("Content-Length") or "").strip()
        try:
            content_length = int(raw_cl)
        except ValueError:
            self.close_connection = True
            _err(self, "缺少合法的 Content-Length", 400)
            self._drain_and_close_after_error()
            return

        d0 = paths.input_dir("__tmp__", create=True)
        tmp_pdf = os.path.join(d0, "upload-%d-%d.pdf.tmp" % (os.getpid(), threading.get_ident()))
        try:
            try:
                info = stream_multipart_upload(
                    self.rfile, content_length, boundary, tmp_pdf, max_bytes=max_upload_bytes()
                )
            except ValueError:
                self.close_connection = True
                raise
            self._cached_body = b""
            fname = info["filename"] or "book.pdf"
            hint = info["book_id"] or fname
            book_id = _sanitize_id(os.path.splitext(os.path.basename(hint))[0])
            if not book_id or (book_id.isascii() and len(book_id) < 2):
                book_id = _fallback_id(tmp_pdf, fname)
            new_sha = info["sha256"]
            d = paths.input_dir(book_id, create=True)
            dst = os.path.join(d, "source.pdf")
            old_sha = mf.sha256_of(dst) if os.path.isfile(dst) else ""
            os.replace(tmp_pdf, dst)
        finally:
            if os.path.exists(tmp_pdf):
                try:
                    os.remove(tmp_pdf)
                except OSError:
                    pass
            try:
                if os.path.isdir(d0) and not os.listdir(d0):
                    os.rmdir(d0)
            except OSError:
                pass
        meta = _pdf_meta(dst, fname)
        pages = _pdf_pages(dst)
        jsonio.write(os.path.join(d, "meta.json"), {
            "book_id": book_id, "title": meta.get("title") or book_id,
            "author": meta.get("author") or "", "publisher": "",
            "source": "input/%s/source.pdf" % book_id, "pages": pages}, indent=1)
        return _json(self, {"upload_id": book_id,
                            "path": "input/%s/source.pdf" % book_id,
                            "pages": pages, "meta": meta,
                            "replaced": bool(old_sha and new_sha and old_sha != new_sha)})

    # ---- 起 run ----
    def _start_run(self):
        body = self._json_body()
        pdf = body.get("pdf_path") or ""
        book_id = _sanitize_id(body.get("book_id") or "")
        if not book_id:
            book_id = _sanitize_id(os.path.splitext(os.path.basename(pdf))[0]) or "book"
        if pdf and not os.path.isabs(pdf):
            pdf_abs = os.path.join(ROOT, pdf.replace("/", os.sep))
        else:
            pdf_abs = pdf
        if pdf and not os.path.isfile(pdf_abs):
            return _err(self, "找不到 PDF：%s" % pdf, 400)
        stages = body.get("stages") or ["all"]
        if not isinstance(stages, list) or not stages:
            return _err(self, "stages 必须是数组", 400)
        try:
            params = resolve_params(body.get("preset") or "modern", body.get("params"))
        except ValueError as e:
            return _err(self, str(e), 400)
        root = os.path.join(paths.runs_root(create=True), book_id)
        os.makedirs(root, exist_ok=True)
        rid = "runs/" + book_id
        if HUB.running_of(rid):
            return _err(self, "这个 run 已经有作业在跑", 409)
        paths.ensure_tiered(root)
        mf.update(root, book_id=book_id)
        if pdf_abs:
            mf.set_input(root, pdf=pdf_abs, title=body.get("title") or "",
                         author=body.get("author") or "",
                         publisher=body.get("publisher") or "",
                         pages=_pdf_pages(pdf_abs))
        mf.set_params(root, **{k: v for k, v in params.items() if isinstance(v, (int, float, str, bool, type(None)))})
        argv = build_argv(root, stages, params, pdf=pdf_abs,
                          title=body.get("title") or "", author=body.get("author") or "",
                          publisher=body.get("publisher") or "")
        j = HUB.start_if_idle(rid, argv, stages)
        if j is None:
            return _err(self, "这个 run 已经有作业在跑", 409)
        return _json(self, {"run_id": rid, "book_id": book_id, "job_id": j.id,
                            "resolved": params, "argv": argv[2:]})

    # ---- SSE ----
    def _stream(self, job):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        q = queue.Queue(maxsize=2000)
        with job.lock:
            replay = list(job.lines[-SSE_REPLAY:])
            cur_state = {
                "stage": job.cur_stage,
                "status": "running",
                "percent": job.cur_percent,
                "eta_seconds": job.cur_eta,
                "page": job.cur_page,
                "total": job.cur_total,
            } if (job.status == "running" and job.cur_stage) else None
            job.subs.append(q)
        try:
            for line in replay:
                self._sse("log", {"t": _now(), "stage": job.stage_hint(line), "line": line})
            if cur_state is not None:
                self._sse("stage", cur_state)
            if job.status != "running":
                self._sse("job", {"job_id": job.id, "status": job.status, "rc": job.rc})
                return
            idle = 0.0
            while True:
                try:
                    ev, data = q.get(timeout=1.0)
                    idle = 0.0
                except queue.Empty:
                    idle += 1.0
                    try:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        return
                    if idle > 3600:
                        return
                    continue
                if not self._sse(ev, data):
                    return
                if ev == "job":
                    return
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        finally:
            with job.lock:
                try:
                    job.subs.remove(q)
                except ValueError:
                    pass
            try:
                self.close_connection = True
            except Exception:
                pass

    def _sse(self, ev, data):
        payload = "event: %s\ndata: %s\n\n" % (ev, json.dumps(data, ensure_ascii=False))
        try:
            self.wfile.write(payload.encode("utf-8"))
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return False


def find_port(host, start=8765, tries=40):
    """从 start 起找一个能绑的端口（占用就 +1）。"""
    for i in range(tries):
        p = start + i
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, p))
                return p
            except OSError:
                continue
    raise OSError("从 %d 起找不到可用端口" % start)


def _find_app_browser():
    """在常见安装位置与 PATH 中寻找支持 `--app=` 独立窗口的 Chromium 内核浏览器。"""
    candidates = []
    if os.name == "nt":
        for base in (
            os.environ.get("ProgramFiles(x86)"),
            os.environ.get("ProgramFiles"),
            os.environ.get("LOCALAPPDATA"),
        ):
            if not base:
                continue
            candidates.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
            candidates.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    for name in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chrome"):
        hit = shutil.which(name)
        if hit:
            candidates.append(hit)
    for exe in candidates:
        if exe and os.path.isfile(exe):
            return exe
    return ""


def _open_app_window(url):
    """尝试以无地址栏独立窗口打开 WebUI；失败时自动退回系统默认浏览器。"""
    import subprocess
    import webbrowser

    exe = _find_app_browser()
    if exe:
        try:
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0)
            subprocess.Popen([exe, "--app=%s" % url], close_fds=True, **kwargs)
            return True
        except OSError:
            pass
    webbrowser.open(url)
    return False


def serve(host="127.0.0.1", port=0, open_browser=True, app_window=False):
    """起服务。port=0 时自动挑 8765 起第一个可用端口。"""
    if not os.path.isdir(STATIC):
        sys.exit("前端目录不存在：%s\nWebUI 需要 webui/static/ 下的静态文件。" % STATIC)
    port = port or find_port(host)
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    url = "http://%s:%d" % (host, port)
    atexit.register(HUB.shutdown_all)

    def _on_term(_signum, _frame):
        HUB.shutdown_all()
        raise KeyboardInterrupt

    for sig_name in ("SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_term)
            except (ValueError, OSError):
                pass

    print("bookflow WebUI: %s" % url)
    print("  数据目录：%s（模式：%s）" % (ROOT, paths.data_root_mode()[1]))
    print("  发现的 run：%s" % (", ".join(runs.list_ids(ROOT)) or "（无）"))
    print("  Ctrl+C 结束。作业与日志随服务退出而中断（中间产物都落盘，可续跑）。")
    if open_browser:
        if app_window:
            threading.Timer(0.6, lambda: _open_app_window(url)).start()
        else:
            import webbrowser
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n  收到中断，正在结束作业…")
    finally:
        HUB.shutdown_all()
        httpd.server_close()
    return 0


# 兼容 `from webui import server` 与 `sys.path.insert(..., "webui"); import server`：
# 两种导入路径必须共享同一个模块对象，避免出现两份独立 ROOT/HUB 状态导致跨模块分叉。
_this_mod = sys.modules.get(__name__)
if _this_mod is not None:
    if __name__ == "webui.server":
        sys.modules.setdefault("server", _this_mod)
    elif __name__ == "server":
        sys.modules.setdefault("webui.server", _this_mod)
        _pkg = sys.modules.get("webui")
        if _pkg is not None and not hasattr(_pkg, "server"):
            setattr(_pkg, "server", _this_mod)


if __name__ == "__main__":
    serve()
