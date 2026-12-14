"""bookflow.webui.server — 本地 Web 工作台的后端（纯标准库 HTTP 路由与 SSE 服务）。

职责拆分为四个同包模块：
- `webui.jobs`  ：作业队列、日志环形缓冲、预设与命令历史记录
- `webui.crops` ：路径安全解析与页图/行切片图裁剪
- `webui.views` ：裁决/QA/报告/图示投影、PDF 探测与参数/命令行组装
- `webui.server`：HTTP 路由、`Handler`、SSE 推送与服务启动
"""
import json
import mimetypes
import os
import queue
import re
import shutil
import socket
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATIC = os.path.join(HERE, "static")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import decisions as dec        # noqa: E402
import jsonio                  # noqa: E402
import lease as lease_mod      # noqa: E402
import manifest as mf          # noqa: E402
import paths                   # noqa: E402
import runs                    # noqa: E402
import status as status_mod    # noqa: E402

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
    preset_of,
    record_command,
)
from webui.views import (                              # noqa: E402
    QA_LEVELS,
    QA_LIST_CAPS,
    QA_LOWER_BOUND_KINDS,
    RERUN_PARAM_KEYS,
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
)

API_VERSION = "bookflow-webui/1"


def _json(handler, obj, code=200):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def _err(handler, msg, code=400, detail=""):
    _json(handler, {"error": msg, "detail": detail}, code)


class Handler(BaseHTTPRequestHandler):
    server_version = "bookflow-webui/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _body(self):
        """读完整条请求体（一条连接上的多条请求不串包）。"""
        if getattr(self, "_cached_body", None) is not None:
            return self._cached_body
        n = int(self.headers.get("Content-Length") or 0)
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
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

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
        self._body()
        try:
            if path.startswith("/api/"):
                return self._api(method, path, q)
            return self._static(path)
        except ValueError as e:
            return _err(self, str(e), 400)
        except dec.LockTimeout as e:
            return _err(self, str(e), 409)
        except BrokenPipeError:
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
            return _json(self, {
                "version": API_VERSION,
                "cwd": ROOT,
                "presets": PRESETS,
                "runnable": list(RUNNABLE),
                "runs": runs.all_summaries(ROOT),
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

    def _run_api(self, method, rid, root, rest, q):
        if rest == ["stages"] and method == "POST":
            return _err(self, "缺少阶段名", 400)
        if len(rest) == 2 and rest[0] == "stages" and method == "POST":
            stage = rest[1]
            if stage not in RUNNABLE:
                return _err(self, "未知阶段：%s（可选 %s）" % (stage, "/".join(RUNNABLE)), 400)
            if HUB.running_of(rid):
                return _err(self, "这个 run 已经有作业在跑", 409)
            body = self._json_body()
            if not isinstance(body, dict):
                return _err(self, "请求体必须是 JSON 对象", 400)
            explicit = dict(body.get("params") or {})
            for k in ("from_", "from", "merge", "with_dual", "ocr_alt", "ocr_src", "only", "out",
                      "pages", "dst", "lang", "psm", "tessdata", "limit_pages", "force"):
                if k in body and k not in explicit and body[k] is not None:
                    explicit[k] = body[k]
            if "from" in explicit and "from_" not in explicit:
                explicit["from_"] = explicit.pop("from")
            params = restore_params(root, explicit)
            inp = restore_input(root)
            pdf = body.get("pdf") or inp["pdf"]
            argv = build_argv(root, [stage], params, pdf=pdf,
                              title=body.get("title") or inp["title"],
                              author=body.get("author") or inp["author"],
                              publisher=body.get("publisher") or inp["publisher"])
            job_stages = ["ocr2", "disagree", "decisions"] if (stage == "decisions" and params.get("with_dual")) else [stage]
            j = HUB.start(rid, argv, job_stages)
            return _json(self, {"job_id": j.id, "resolved": params,
                                "argv": argv[2:]})

        if rest == ["abort"] and method == "POST":
            return _json(self, {"ok": HUB.abort(rid)})

        if rest == ["decisions"] and method == "GET":
            return _json(self, decisions_view(root, rid, q.get("only") or "eyes"))

        if rest == ["decisions"] and method == "POST":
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
            conflict = res.get("conflict")
            if conflict:
                if conflict.get("kind") == "lease":
                    holder = conflict.get("holder") or {}
                    return _err(self, conflict["reason"], 409, detail="持有者：%s"
                                % (holder.get("owner") or "?"))
                return _err(self, conflict["reason"], 409,
                            detail="revision %s -> %s" % (conflict["expected"],
                                                         conflict["actual"]))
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

        if rest == ["decisions", "relocate"] and method == "POST":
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

        if rest == ["crop"] and method == "GET":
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
            # why 非空 = 选源失败后靠兜底顺序出的图。图还是要给（不然证据栏整个空掉），
            # 但必须让调用方看得见这件事：走 `X-Crop-Warning` 头透出去，
            # 否则「唯一事实源失效」又变回静默——那正是这次要消灭的形态。
            extra = {"X-Crop-Warning": urllib.parse.quote(why)} if why else None
            return self._send_bytes(data, "image/png", extra=extra)

        if rest == ["page"] and method == "GET":
            data, why = page_png(root, q.get("page"), q.get("box"))
            if data is None:
                return _err(self, why, 404)
            return self._send_bytes(data, "image/png")

        if rest == ["page-lines"] and method == "GET":
            data = page_lines_view(root, q.get("page"), q.get("src"))
            if data is None:
                return _err(self, "当前正文源没有该页的 OCR 行", 404)
            return _json(self, data)

        if rest == ["apply", "preview"] and method == "POST":
            return _json(self, plan_view(root))

        if rest == ["apply"] and method == "POST":
            body = self._json_body()
            if body.get("confirm") is not True:
                return _err(self, "缺少 confirm=true（回填会覆写页级 JSON，必须显式确认）", 400)
            if HUB.running_of(rid):
                return _err(self, "这个 run 已经有作业在跑", 409)
            lc = _lease_conflict_of(root, body.get("lease_token"))
            if lc:
                return _err(self, lc["reason"], 409,
                            detail="持有者：%s" % (((lc.get("holder") or {}).get("owner"))
                                                  or "?"))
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
            j = HUB.start(rid, argv, ["apply"] + then_stages)
            return _json(self, {"job_id": j.id})

        if rest == ["status"] and method == "GET":
            st = status_mod.book_status(root, repo=ROOT)
            if st is None:
                return _err(self, "找不到 run：%s" % rid, 404)
            return _json(self, st)

        if rest == ["figures"] and method == "GET":
            return _json(self, figures_view(root, rid))

        if rest == ["report"] and method == "GET":
            return _json(self, report_view(root))

        if rest == ["toc", "override"] and method == "POST":
            return _json(self, save_toc_override(root, self._json_body()))

        if rest == ["notes", "bind"] and method == "POST":
            return _json(self, save_note_binding(root, self._json_body()))

        if rest == ["lease"] and method in ("GET", "POST", "DELETE"):
            return self._lease_api(method, root)

        if rest == ["collab"] and method == "GET":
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

        if rest == ["decisions", "batch"] and method == "POST":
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

            conflict = res.get("conflict")
            if conflict:
                if conflict.get("kind") == "lease":
                    holder = conflict.get("holder") or {}
                    return _err(self, conflict["reason"], 409,
                                detail="持有者：%s" % (holder.get("owner") or "?"))
                return _err(self, conflict["reason"], 409,
                            detail="revision %s -> %s" % (conflict["expected"], conflict["actual"]))
            errors = res.get("errors") or []
            if errors or not res.get("ok"):
                return _err(self, "批量裁决没有写盘（%d 处问题）" % max(1, len(errors)), 400,
                            detail=" | ".join(errors[:20]))
            return _json(self, res)

        if rest == ["rule", "preview"] and method == "POST":
            body = self._json_body()
            if not isinstance(body, dict):
                return _err(self, "请求体必须是 JSON 对象", 400)
            scope = body.get("scope") or "decisions"
            if scope not in ("decisions", "book"):
                return _err(self, "scope 必须是 decisions 或 book：%r" % (scope,), 400)
            ocr_dir = ""
            if scope == "book":
                try:
                    import bookflow
                    ocr_dir = bookflow.ocr_dir(_bf_args(root))
                except (SystemExit, Exception):
                    ocr_dir = ""
                if not ocr_dir or not os.path.isdir(ocr_dir):
                    return _err(self, "找不到可用的 OCR 目录，无法按全书范围预览规则", 400)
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

        if rest == ["rule", "apply"] and method == "POST":
            body = self._json_body()
            if not isinstance(body, dict):
                return _err(self, "请求体必须是 JSON 对象", 400)
            scope = body.get("scope") or "decisions"
            if scope not in ("decisions", "book"):
                return _err(self, "scope 必须是 decisions 或 book：%r" % (scope,), 400)
            base = body.get("base_revision")
            if base is None:
                return _err(self, "缺少 base_revision（批量应用规则必须带打开清单时的 revision）", 400)
            if body.get("confirm") is not True:
                return _err(self, "缺少 confirm=true（批量按规则改写裁决表必须显式确认）", 400)
            ocr_dir = ""
            if scope == "book":
                try:
                    import bookflow
                    ocr_dir = bookflow.ocr_dir(_bf_args(root))
                except (SystemExit, Exception):
                    ocr_dir = ""
                if not ocr_dir or not os.path.isdir(ocr_dir):
                    return _err(self, "找不到可用的 OCR 目录，无法按全书范围应用规则", 400)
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
            conflict = res.get("conflict")
            if conflict:
                if conflict.get("kind") == "lease":
                    holder = conflict.get("holder") or {}
                    return _err(self, conflict["reason"], 409,
                                detail="持有者：%s" % (holder.get("owner") or "?"))
                return _err(self, conflict["reason"], 409,
                            detail="revision %s -> %s" % (conflict["expected"], conflict["actual"]))
            errors = res.get("errors") or []
            if errors:
                return _err(self, "L2 规则没有写盘（%d 处问题）" % len(errors), 400,
                            detail=" | ".join(errors[:20]))
            return _json(self, res)

        if rest == ["manifest"] and method == "GET":
            return _json(self, mf.read(root))

        if rest == ["markdown"] and method == "GET":
            p = _safe_rel(paths.report_dir(root), q.get("path") or "book.md")
            if not p or not os.path.isfile(p):
                return _err(self, "找不到 %s" % (q.get("path") or "book.md"), 404)
            with open(p, "rb") as f:
                return self._send_bytes(f.read(), "text/plain; charset=utf-8")

        if rest == ["file"] and method == "GET":
            p = _safe_rel(paths.report_dir(root), q.get("path") or "")
            if not p or not os.path.isfile(p):
                return _err(self, "找不到该文件", 404)
            ctype = mimetypes.guess_type(p)[0] or "text/plain"
            if ctype.startswith("text/"):
                ctype += "; charset=utf-8"
            with open(p, "rb") as f:
                return self._send_bytes(f.read(), ctype)

        if rest == ["epub"] and method == "GET":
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

        if rest == ["epub", "context"] and method == "GET":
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

        if rest == ["epub", "asset"] and method == "GET":
            data, ctype, why = epub_asset_bytes(root, q.get("path"))
            if data is None:
                return _err(self, why, 404)
            return self._send_bytes(data, ctype)

        if rest == ["images"] and method == "GET":
            p = _safe_rel(paths.images_dir(root), q.get("name") or "")
            if not p or not os.path.isfile(p):
                return _err(self, "找不到插图", 404)
            with open(p, "rb") as f:
                return self._send_bytes(f.read(), "image/png")

        return _err(self, "没有这个接口：%s /api/runs/%s/%s" % (
            method, rid, "/".join(rest)), 404)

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

    # ---- 上传 ----
    def _upload(self):
        ctype = self.headers.get("Content-Type") or ""
        m = re.search(r'boundary=(?:"([^;]+)"|([^;]+))', ctype)
        if "multipart/form-data" not in ctype or not m:
            return _err(self, "需要 multipart/form-data", 400)
        boundary = (m.group(1) or m.group(2)).strip().strip('"')
        raw = self._body()
        fields = _parse_multipart(raw, boundary.encode())
        f = fields.get("file")
        if not f or not f.get("data"):
            return _err(self, "缺少 file 字段", 400)
        fname = f.get("filename") or "book.pdf"
        hint = (fields.get("book_id") or {}).get("text") or fname
        d0 = paths.input_dir("__tmp__", create=True)
        tmp_pdf = os.path.join(d0, "probe.pdf")
        with open(tmp_pdf, "wb") as fh:
            fh.write(f["data"])
        book_id = _sanitize_id(os.path.splitext(os.path.basename(hint))[0])
        if len(book_id) < 3:
            book_id = _fallback_id(tmp_pdf, fname)
        new_sha = mf.sha256_of(tmp_pdf) if os.path.isfile(tmp_pdf) else ""
        shutil.rmtree(d0, ignore_errors=True)
        d = paths.input_dir(book_id, create=True)
        dst = os.path.join(d, "source.pdf")
        old_sha = mf.sha256_of(dst) if os.path.isfile(dst) else ""
        tmp = dst + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(f["data"])
        os.replace(tmp, dst)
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
        j = HUB.start(rid, argv, stages)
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
            job.subs.append(q)
        try:
            for line in replay:
                self._sse("log", {"t": _now(), "stage": job.stage_hint(line), "line": line})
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
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    if idle > 3600:
                        return
                    continue
                if not self._sse(ev, data):
                    return
                if ev == "job":
                    return
        except (BrokenPipeError, ConnectionResetError):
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
        except (BrokenPipeError, ConnectionResetError):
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


def serve(host="127.0.0.1", port=0, open_browser=True):
    """起服务。port=0 时自动挑 8765 起第一个可用端口。"""
    if not os.path.isdir(STATIC):
        sys.exit("前端目录不存在：%s\nWebUI 需要 webui/static/ 下的静态文件。" % STATIC)
    port = port or find_port(host)
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    url = "http://%s:%d" % (host, port)
    print("bookflow WebUI: %s" % url)
    print("  工作目录：%s" % ROOT)
    print("  发现的 run：%s" % (", ".join(runs.list_ids(ROOT)) or "（无）"))
    print("  Ctrl+C 结束。作业与日志随服务退出而中断（中间产物都落盘，可续跑）。")
    if open_browser:
        import webbrowser
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n  收到中断，正在结束作业…")
        for j in list(HUB.jobs.values()):
            if j.status == "running" and j.proc:
                try:
                    import bookflow
                    bookflow.kill_tree(j.proc)
                except Exception:
                    pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    serve()
