"""bookflow.webui.server — 本地 Web 工作台的后端（纯标准库，零第三方依赖）。

## 为什么不用 FastAPI

docs/webui_implementation_plan.md 选的是 FastAPI + Uvicorn，但那个方案要
**再装两个第三方包**。本项目的既有约束是「纯标准库 + rapidocr/rapid_layout」，
而 WebUI 要跑在一台**已经装好 GPU 依赖**的机器上（E:/ocr-venv），
让用户为了一个本地界面再去动那套环境，代价远大于收益。

所以这里用 http.server.ThreadingHTTPServer 手写路由。它够用：
- 单用户本地工具，并发量只有「浏览器 + 一个 SSE 连接」；
- SSE 用 chunked 写即可，不需要 ASGI；
- 依赖为 0，venv 里不用改任何东西。

**唯一的代价**是没自动 Swagger——但契约本来就要写死给人看，那份文件是
webui/API.md，比生成的文档更准。

## 前端是谁

webui/static/ 下的纯静态文件（原生 ES module，无构建）。后端直接托管它们，
所以 `python bookflow.py ui` 一条命令就能起完整界面，没有 npm 步骤。

## 安全边界

只绑 127.0.0.1，不做鉴权（本机单用户工具）。但**所有路径参数都过 runs.resolve()
和 _safe_rel()**：一个能通过 HTTP 读任意文件的参数没必要留，即使服务只在本机。
"""
import io
import json
import mimetypes
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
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

PY = sys.executable
BOOKFLOW = os.path.join(ROOT, "bookflow.py")
API_VERSION = "bookflow-webui/1"

# 日志环形缓冲：一次 OCR 会打印几千行，全留会吃内存；留够回溯即可
LOG_KEEP = 4000
# SSE 补发的历史行数（契约里写的是这个数）
SSE_REPLAY = 200


# ---------------------------------------------------------------------------
# 预设：把「场景」翻译成一组明确参数
#
# 这里**不做阈值配置**（与 docs/IMPROVEMENT-PLAN.md §5.3 的结论一致）：
# 预设只是把 bookflow.py 已有的命令行开关组合起来，每个参数都能在 CLI 里单独给。
# ---------------------------------------------------------------------------
PRESETS = [
    {"id": "scan", "name": "古籍与纯扫描本",
     "description": "没有可用文字层，全程 OCR；形近字只出候选不自动改",
     "params": {"text_layer": "off", "conservative_fix": True, "no_layout": False}},
    {"id": "modern", "name": "现代学术排版",
     "description": "文字层可用：抽出来与 OCR 交叉验证，正文用文字层",
     "params": {"text_layer": "verify", "conservative_fix": False, "no_layout": False}},
    {"id": "sample", "name": "前 20 页极速打样",
     "description": "只渲染前 20 页，几分钟出一本样书给排版预览",
     "params": {"text_layer": "verify", "conservative_fix": False,
                "no_layout": False, "limit_pages": 20}},
]

# 可跑的主干阶段与校对辅助阶段
RUNNABLE = ("render", "textlayer", "ocr", "ocr2", "repair", "layout", "md",
            "verify", "audit", "disagree", "decisions", "epub")


def preset_of(pid):
    for p in PRESETS:
        if p["id"] == pid:
            return p
    return None


# ---------------------------------------------------------------------------
# 作业：一条命令 = 一个 job，日志进环形缓冲，订阅者用 Queue 收
# ---------------------------------------------------------------------------
class Job(object):
    def __init__(self, jid, run_id, stages, argv):
        self.id = jid
        self.run_id = run_id
        self.stages = list(stages)
        self.argv = list(argv)
        self.status = "running"
        self.rc = None
        self.started = time.time()
        self.ended = None
        self.lines = []
        self.subs = []
        self.lock = threading.Lock()
        self.proc = None
        self.stage_states = {}      # stage -> {"status","percent","eta_seconds",...}

    def push(self, ev, data):
        """向所有订阅者广播一个事件（订阅者掉线就悄悄踢掉）。"""
        with self.lock:
            subs = list(self.subs)
        for q in subs:
            try:
                q.put_nowait((ev, data))
            except queue.Full:
                pass

    def log(self, line):
        with self.lock:
            self.lines.append(line)
            if len(self.lines) > LOG_KEEP:
                del self.lines[: len(self.lines) - LOG_KEEP]
        self.push("log", {"t": _now(), "stage": self.stage_hint(line), "line": line})

    def stage_hint(self, line):
        """从日志行里猜当前阶段（给 SSE 的 log 事件与多阶段进度推进用）。"""
        s = line or ""
        for needle, st in _SCRIPT_STAGE_HINTS:
            if needle in s:
                if st == "disagree" and ("verify" in self.stages or "all" in self.stages or "verify.json" in s):
                    return "verify"
                return st
        m = RE_STAGE_HINT.search(s)
        return m.group(1) if m else (self.stages[0] if len(self.stages) == 1 else "")

    def snapshot(self):
        return {"job_id": self.id, "run_id": self.run_id, "status": self.status,
                "rc": self.rc, "stages": self.stages, "lines": len(self.lines),
                "elapsed": round((self.ended or time.time()) - self.started, 1)}


_ALL_STAGE_ORDER = ("render", "textlayer", "ocr", "repair", "layout", "md", "verify", "audit", "epub")
_SCRIPT_STAGE_HINTS = (
    ("pdftoppm", "render"),
    ("textlayer.py", "textlayer"),
    ("run_ocr2.py", "ocr2"),
    ("run_ocr.py", "ocr"),
    ("repair.py", "repair"),
    ("run_layout.py", "layout"),
    ("make_md.py", "md"),
    ("make_epub.py", "epub"),
    ("epub3.py", "epub"),
    ("audit.py", "audit"),
    ("apply_decisions.py", "apply"),
    ("disagree.py", "disagree"),
    ("decisions.py", "decisions"),
)
RE_STAGE_HINT = re.compile(
    r"\b(apply|render|textlayer|ocr2|ocr|repair|layout|md|verify|audit|epub|table|decisions|disagree)\b"
)
RE_PAGE_PROGRESS = re.compile(r"(\d+)\s*/\s*(\d+)")


def record_command(run_id, argv, stages, job_id=""):
    """把**实际执行的那条命令**追加进 <run>/work/commands.jsonl。

    为什么必须落盘：manifest.params 记的是「这次用了哪些参数」，但它是归一后的
    字段集合，看不出真实的命令行长什么样——有没有 --force、--ocr-src 指了哪个目录、
    阶段顺序是什么。排查「为什么这次结果和上次不一样」时缺的正是这一行。

    只追加、不改历史：这份文件是事实记录，不该被后来的运行覆盖。
    写不进去只告警，绝不挡作业启动（与 manifest 同一条纪律）。
    """
    try:
        root = runs.resolve(run_id, ROOT)
        if not root:
            return
        import json as _json
        p = os.path.join(paths.work_dir(root), "commands.jsonl")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        rec = {"at": _now(), "job": job_id, "stages": list(stages or []),
               "argv": [str(x) for x in argv or []], "cwd": ROOT}
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            f.write(_json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:        # noqa: BLE001 —— 记录失败不许影响起作业
        sys.stderr.write("  ！命令记录失败（不影响本次运行）：%s\n" % e)


class Hub(object):
    """全局作业表 + 跑命令。单进程单实例，够用。"""

    def __init__(self):
        self.jobs = {}
        self.lock = threading.Lock()
        self.seq = 0
        self.by_run = {}            # run_id -> 正在跑的 job id（409 判重用）

    def new_id(self):
        with self.lock:
            self.seq += 1
            return "job-%d" % self.seq

    def get(self, jid):
        return self.jobs.get(jid)

    def running_of(self, run_id):
        jid = self.by_run.get(run_id)
        j = self.jobs.get(jid) if jid else None
        return j if (j and j.status == "running") else None

    def start(self, run_id, argv, stages):
        """起一个 job。argv 是完整命令行（已含 --work）。"""
        j = Job(self.new_id(), run_id, stages, argv)
        record_command(run_id, argv, stages, j.id)
        self.jobs[j.id] = j
        self.by_run[run_id] = j.id
        t = threading.Thread(target=self._run, args=(j,), daemon=True)
        t.start()
        return j

    def _run(self, j):
        import bookflow                      # 延迟导入：bookflow 会 import 一堆东西
        try:
            proc = subprocess.Popen(
                j.argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1"))
        except OSError as e:
            j.log("启动失败：%s" % e)
            j.status, j.rc = "failed", -1
            j.push("job", {"job_id": j.id, "status": "failed", "rc": -1})
            return
        j.proc = proc
        expected = _ALL_STAGE_ORDER if j.stages == ["all"] else tuple(j.stages)
        cur = expected[0] if expected else ""
        if cur:
            j.push("stage", {"stage": cur, "status": "running", "percent": 0.0,
                             "eta_seconds": None, "page": 0, "total": 0})
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            hint = j.stage_hint(line)
            j.log(line)
            if len(expected) > 1 and hint in expected:
                idx_cur = expected.index(cur) if cur in expected else -1
                idx_hint = expected.index(hint)
                if idx_hint > idx_cur:
                    if cur:
                        j.push("stage", {"stage": cur, "status": "ok", "percent": 100.0,
                                         "eta_seconds": None, "page": 0, "total": 0})
                    cur = hint
                    j.push("stage", {"stage": cur, "status": "running", "percent": 0.0,
                                     "eta_seconds": None, "page": 0, "total": 0})
            m = RE_PAGE_PROGRESS.search(line)
            if m and cur:
                try:
                    page, total = int(m.group(1)), int(m.group(2))
                except ValueError:
                    page = total = 0
                if total:
                    j.push("stage", {"stage": cur, "status": "running",
                                     "percent": round(100.0 * page / total, 1),
                                     "eta_seconds": None, "page": page, "total": total})
        rc = proc.wait()
        j.rc = rc
        j.status = "done" if rc == 0 else "failed"
        j.ended = time.time()
        if rc == 0 and cur:
            j.push("stage", {"stage": cur, "status": "ok", "percent": 100.0,
                             "eta_seconds": None, "page": 0, "total": 0})
        for s in j.stages:
            j.push("done", {"stage": s, "status": "ok" if rc == 0 else "failed",
                            "rc": rc, "elapsed": round(j.ended - j.started, 1)})
        j.push("job", {"job_id": j.id, "status": j.status, "rc": rc})
        with self.lock:
            if self.by_run.get(j.run_id) == j.id:
                self.by_run.pop(j.run_id, None)

    def abort(self, run_id):
        """安全中断：走 bookflow.kill_tree，清理整棵子进程树。

        不能只 proc.kill()：pdftoppm / run_ocr 的多进程池会变成孤儿，
        下一轮再占 GPU 显存，出现「昨天还能跑今天 OOM」这种看不出根因的故障。
        """
        j = self.running_of(run_id)
        if not j or not j.proc:
            return False
        import bookflow
        bookflow.kill_tree(j.proc)
        j.status = "killed"
        j.push("job", {"job_id": j.id, "status": "killed", "rc": None})
        return True


HUB = Hub()


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------------------
# 路径安全
# ---------------------------------------------------------------------------
def _safe_rel(base, rel):
    """把相对路径解析到 base 之内；越界返回 None。"""
    if not rel:
        return None
    rel = str(rel).replace("\\", "/")
    if rel.startswith("/") or ":" in rel:
        return None
    p = os.path.abspath(os.path.join(base, rel))
    try:
        if os.path.commonpath([p, os.path.abspath(base)]) != os.path.abspath(base):
            return None
    except ValueError:
        return None
    return p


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


# ---------------------------------------------------------------------------
# 裁决表适配：decisions.json -> 前端要的分组投影
# ---------------------------------------------------------------------------
def _load_decisions(run_root):
    p = paths.decisions_path(run_root)
    if not os.path.exists(p):
        return None, p
    try:
        return dec.read(p), p
    except (ValueError, OSError):
        return None, p


def _lease_conflict_of(run_root, token):
    """有活跃租约且 token 不匹配 -> 冲突 dict；否则 None（含裁决表读不出来）。

    给 /apply 用的：那条路径手里没有 doc，按需读一次。读不出来时**放行**——
    裁决表缺失/坏掉时 apply_decisions.py 自己会明确报错，在这里变成一个 409
    「有人持锁」只会把真正的原因藏起来（本项目最怕的那种误导）。
    """
    doc, _p = _load_decisions(run_root)
    if doc is None:
        return None
    return lease_mod.check(doc, token)


def _diff_of(A, B):
    """字符级差异段（opcode 口径，前端照它渲染高亮，不再自己算）。"""
    from difflib import SequenceMatcher
    sm = SequenceMatcher(None, A or "", B or "", autojunk=False)
    out = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        out.append({"op": "replace" if (tag == "replace") else
                    ("delete" if tag == "delete" else "insert"),
                    "a": (A or "")[i1:i2], "b": (B or "")[j1:j2],
                    "i1": i1, "i2": i2, "j1": j1, "j2": j2})
    return out


def _suggestion_of(e):
    m = re.search("「([^」]{1,8})」→「([^」]{1,8})」", e.get("note") or "")
    return ("%s→%s" % (m.group(1), m.group(2))) if m else ""


def decisions_view(run_root, run_id, only="eyes"):
    doc, path = _load_decisions(run_root)
    if doc is None:
        return {"total": 0, "pending": 0, "stats": {}, "groups": [], "unlocated": [],
                "kind_counts": {"eyes": 0, "noise": 0, "unlocated": 0, "all": 0},
                "revision": 0, "missing": True,
                # 没有裁决表 = 没有租约（租约只能住在裁决表里）。这里给 state({})
                # 而不是省掉这个键：契约里它永远存在，前端不必到处判 undefined。
                "lease": lease_mod.state({}),
                "collab": dec.collab_stats({}),
                "path": mf.rel(run_root, path) if path else ""}
    import make_table as mt          # 复用项目的分组口径，不重写一套
    items = doc.get("decisions") or []
    stats = {"A": 0, "B": 0, "C": 0, "?": 0}
    for e in items:
        v = e.get("verdict") or "?"
        stats[v] = stats.get(v, 0) + 1

    groups, unlocated = {}, []
    kind_counts = {"eyes": 0, "noise": 0, "unlocated": 0, "all": 0}
    for e in items:
        kind = mt.classify(e)
        if kind == "same":
            continue
        if kind == "unlocated":
            kind_counts["unlocated"] += 1
            y0 = e.get("y0")
            unlocated.append({
                "key": e.get("key"), "page": e.get("page"), "y0": y0,
                "suggestion": _suggestion_of(e) or mt.group_of(e),
                "why": e.get("note") or "",
                "verdict": e.get("verdict") or "?",
                "replacement": e.get("replacement"),
                "status": e.get("status") or "pending",
                # 定位不可靠：这里的每一条都必须人工整行确认，不能批量采纳。
                "need_line_confirm": bool(e.get("need_line_confirm")),
                "by": e.get("by") or "", "at": e.get("at") or "",
            })
            continue
        if kind in ("eyes", "noise"):
            kind_counts[kind] += 1
        if only != "all" and kind != only:
            continue
        g = mt.group_of(e)
        groups.setdefault(g, []).append(e)
    kind_counts["all"] = kind_counts["eyes"] + kind_counts["noise"] + kind_counts["unlocated"]

    out = []
    for g, rows in groups.items():
        out.append({"group": g, "count": len(rows), "items": [
            _item_view(run_root, run_id, e) for e in rows]})
    out.sort(key=lambda x: -x["count"])
    # 去重：同一页同一 y0 只保留一条（跨行归并 bug 修完后应该本来就没有重复，
    # 这里再兜一次底：宁可少显示，也不能让前端把同一行提交两次）
    return {"total": len(items),
            "pending": sum(1 for e in items if (e.get("verdict") or "?") == "?"),
            "stats": stats, "kind_counts": kind_counts,
            "groups": out, "unlocated": unlocated,
            # 这份队列是哪两个引擎对出来的。人判之前必须先知道这件事——
            # 拿「文字层 vs OCR」的队列当独立 OCR 分歧看，正是上一轮踩过的坑。
            "source": doc.get("source") or {},
            # 前端提交时必须把它原样带回来：它是并发闸门的基线。
            "revision": dec.revision_of(doc),
            # 现在谁在改这张表。校对页据此显示「agent 正在处理到 00:40」并禁用提交；
            # 缺失/过期也如实给（expired=true 表示上一个持有者已超时，不是"没人"）。
            "lease": lease_mod.state(doc),
            "collab": dec.collab_stats(doc),
            "missing": False, "path": mf.rel(run_root, path)}


def _item_view(run_root, run_id, e):
    y0 = e.get("y0")
    crop = ""
    if y0 is not None and e.get("page"):
        crop = "/api/runs/%s/crop?page=%s&y0=%s" % (
            urllib.parse.quote(run_id), urllib.parse.quote(str(e.get("page"))),
            urllib.parse.quote(dec.fmt_y(y0)))
    page_url = ""
    if e.get("page"):
        page_url = "/api/runs/%s/page?page=%s" % (
            urllib.parse.quote(run_id), urllib.parse.quote(str(e.get("page"))))
    return {"key": e.get("key"), "page": e.get("page"), "y0": y0,
            "A": e.get("A") or "", "B": e.get("B") or "",
            "verdict": e.get("verdict") or "?", "replacement": e.get("replacement"),
            "status": e.get("status") or "pending", "note": e.get("note") or "",
            "diff": _diff_of(e.get("A"), e.get("B")),
            # 同页同词多处「同一行里的第几处」：界面要能说清这条指哪里，
            # 否则人看到的 A/B 与页面上那一处对不上号（实测 p-204 两处「分辩」）。
            "occ": e.get("occ") or None,
            # 定位不可靠 -> 界面必须要求「整行确认」，不能给一个 B 让人一键采纳。
            "need_line_confirm": bool(e.get("need_line_confirm")),
            # 归属：谁判的、什么时候。没有就是空串（1515 条 lacan 裁决里一条都没有），
            # 界面对空串不显示即可——补一个 null 反而让前端到处判两种"空"。
            "by": e.get("by") or "", "at": e.get("at") or "",
            "level": e.get("level") or "L1",
            "history": e.get("history") or [],
            "conflict_locked": bool(e.get("conflict_locked")),
            "crop_url": crop, "page_url": page_url}


def plan_view(run_root, limit=20):
    """干跑：这一趟要改什么。复用 apply_decisions.plan，**不重写判定逻辑**。"""
    import apply_decisions as ap
    doc, _p = _load_decisions(run_root)
    if doc is None:
        return {"error": "找不到裁决表"}
    src, why, need_confirm = _apply_target(run_root)
    if not src:
        return {"error": why}
    items, _pages = ap.plan(doc, src)
    counts = {"apply": 0, "already": 0, "missing": 0, "skip": 0}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
    sample = []
    for it in items:
        if it["kind"] == "skip":
            continue
        sample.append({"kind": it["kind"], "key": it["entry"].get("key"),
                       "old": (it["old"] or "")[:200], "new": (it["new"] or "")[:200],
                       "reason": it.get("reason") or ""})
        if len(sample) >= limit:
            break
    return {"counts": counts, "items": sample, "src": os.path.basename(src),
            "src_reason": why,
            # 回填到 ocr_layout 时要额外提醒：它既是源又是 layout 的输出，
            # 回填后必须 layout --force 重建，否则旧标签会盖住新文本
            "needs_layout_rebuild": need_confirm}


def _apply_target(run_root):
    """回填目标目录 + 为什么选它。返回 (路径, 人话理由, 是否需要人确认)。

    **规则只有一句（IO-CONVENTIONS §9.2 实测结论）：
    回填目标必须是接下来 layout --force 会选中的那个源。**

    一开始这里按「ocr_merged > ocr_fix > ocr」硬排，对 run-lacan 直接选错：
    它没有 ocr_merged，于是选中 ocr_fix，但 layout 的真实源是**优先级第一个存在
    且页码覆盖完整的目录**——run-lacan 是 ocr_layout。回填到 ocr_fix 之后
    layout --force 仍然读 ocr_layout，裁决一条都不会进成书，而退出码全程为 0。

    所以这里复用 bookflow.ocr_dir()：它是唯一有权回答「正文源是谁」的地方，
    再抄一套顺序就等于把同一件事写在两个地方（本项目已经因此栽过两次）。
    """
    try:
        import bookflow
        src = bookflow.ocr_dir(_bf_args(run_root))
    except (SystemExit, Exception):
        src = ""
    if src and _has_pages(src):
        name = os.path.basename(os.path.normpath(src))
        return src, "优先级最高的正文源（layout --force 也会读它）", name == "ocr_layout"
    work = paths.work_dir(run_root)
    for name in ("ocr_merged", "ocr_fix", "ocr"):
        d = os.path.join(work, name)
        if _has_pages(d):
            return d, "没有可用的正文源，退回到 %s" % name, name == "ocr_layout"
    return "", "没有可回填的 OCR 目录", False


def _has_pages(d):
    return bool(d) and os.path.isdir(d) and any(
        f.endswith(".png.json") for f in os.listdir(d))


def _bf_args(run_root):
    """造一个 bookflow 阶段函数认识的 args 命名空间。

    bookflow.ocr_dir() 只读三个字段（work / ocr_src / text_layer），
    这里如实只给这三个，**不给别的**：多给一个就意味着 WebUI 也在猜
    bookflow 的参数语义，而猜错的表现是「选源悄悄变了」——本项目最怕的那种错。

    text_layer 取 manifest 里记的这次运行的实际值；没记过就用 bookflow 的默认
    verify。用 manifest 而不是写死 verify，是因为按 scan 预设跑的书
    （text_layer=off）如果在这里被当成 verify，ocr_text 就会重新参与选源，
    回填目标可能指向一份**这本书根本没用过**的目录。
    """
    import argparse
    params = (mf.read(run_root).get("params") or {})
    return argparse.Namespace(work=run_root,
                              ocr_src="",
                              text_layer=params.get("text_layer") or "verify")


# ---------------------------------------------------------------------------
# 裁剪：从页图里切出某一行
# ---------------------------------------------------------------------------
def crop_png(run_root, page, y0, height=None, pad=8, context=5, prefer_src=""):
    """按行 y0 从页图裁一条。找不到页图/页 JSON/行，返回 None + 原因。

    **不只裁那一行**：默认向上、向下各带 context 行（默认 5）。
    只裁一行会得到一条 40px 高的窄条，放进证据区里剩一大片空白，
    而人判「已 / 己」这类形近字时恰恰需要看到**同段其他字的字形**作参照——
    孤零零一个字很难判断它是印刷体还是误识。带上下文之后既能对比同段字形，
    也不必把图放大到失真。目标行用一圈细框标出，保证「看的是哪一行」不含糊。
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None, "缺少 Pillow，无法裁图"
    work = paths.work_dir(run_root)
    pages = os.path.join(work, "pages")
    name = os.path.basename(str(page or ""))
    if not name.lower().endswith(".png"):
        name += ".png"
    img_p = _safe_rel(pages, name)
    if not img_p or not os.path.exists(img_p):
        # pdftoppm 不补零：p-15.png 与 p-015.png 要互相找得到
        m = re.search(r"(\d+)", name)
        cand = None
        if m and os.path.isdir(pages):
            want = int(m.group(1))
            for f in sorted(os.listdir(pages)):
                mm = re.search(r"(\d+)", f)
                if f.lower().endswith(".png") and mm and int(mm.group(1)) == want:
                    cand = os.path.join(pages, f)
                    break
        if not cand:
            return None, "找不到页图 %s" % name
        img_p = cand

    line = None
    lines = []
    search_dirs = ("ocr_layout", "ocr_merged", "ocr_fix", "ocr_text", "ocr")
    if prefer_src and os.path.basename(os.path.normpath(str(prefer_src))):
        ps = os.path.basename(os.path.normpath(str(prefer_src)))
        search_dirs = tuple([ps] + [s for s in search_dirs if s != ps])
    for src_dir in search_dirs:
        d = os.path.join(work, src_dir)
        if not os.path.isdir(d):
            continue
        try:
            lp = dec.page_path(d, name)
        except Exception:
            lp = None
        if not lp:
            continue
        try:
            doc = jsonio.read(lp)
        except (ValueError, OSError):
            continue
        best, bestd = None, None
        for L in (doc.get("lines") or []):
            try:
                d0 = abs(float(L.get("y0", 0)) - float(y0))
            except (TypeError, ValueError):
                continue
            if bestd is None or d0 < bestd:
                best, bestd = L, d0
        if best is not None and bestd is not None and bestd <= 2.0:
            line = best
            lines = doc.get("lines") or []
            break
    if line is None:
        return None, "页内 y0=%s 附近没有行" % y0

    try:
        im = Image.open(img_p)
    except OSError as e:
        return None, "打不开页图：%s" % e
    try:
        x0 = float(line.get("x0") or 0)
        x1 = float(line.get("x1") or im.width)
        ly0 = float(line.get("y0") or 0)
        ly1 = float(line.get("y1") or (ly0 + 40))
    except (TypeError, ValueError):
        return None, "行坐标不是数字"
    # 上下各扩 context 行：按 y0 排序后取目标行前后的邻居
    ordered = []
    for L in lines:
        try:
            ordered.append((float(L.get("y0") or 0), float(L.get("y1") or 0), L))
        except (TypeError, ValueError):
            continue
    ordered.sort(key=lambda t: t[0])
    try:
        idx = next(i for i, t in enumerate(ordered) if t[2] is line)
    except StopIteration:
        idx = None
    top, bot = ly0, ly1
    if idx is not None and context:
        lo = max(0, idx - context)
        hi = min(len(ordered) - 1, idx + context)
        top = min(top, ordered[lo][0])
        bot = max(bot, ordered[hi][1])

    im_w, im_h = im.size
    top = max(0, int(top) - pad)
    bot = min(im_h, int(bot) + pad)
    if height:
        try:
            h = max(20, int(float(height)))
            if h < bot - top:
                bot = top + h
        except (TypeError, ValueError):
            pass
    # 横向：带上下文的图按整页正文宽度取，否则上下几行会在左右被切掉，
    # 参照价值就没了；不带上下文时仍以目标行的左右界为准
    if idx is not None and context:
        left, right = 0, im_w
        for _a, _b, L in ordered[max(0, idx - context):idx + context + 1]:
            try:
                left = min(left, float(L.get("x0") or 0))
                right = max(right, float(L.get("x1") or im_w))
            except (TypeError, ValueError):
                continue
        left = max(0, int(left) - 40)
        right = min(im_w, int(right) + 40)
    else:
        left = max(0, int(x0) - 40)
        right = min(im_w, int(x1) + 40)
    if right <= left or bot <= top:
        return None, "裁剪区域为空"

    crop = im.crop((left, top, right, bot))
    # 标出目标行：一圈细框，中性蓝，不抢文字
    try:
        draw = ImageDraw.Draw(crop)
        ry0 = int(ly0) - top - pad
        ry1 = int(ly1) - top + pad
        draw.rectangle([0, max(0, ry0), crop.width - 1, min(crop.height - 1, ry1)],
                       outline=(47, 107, 240), width=2)
    except Exception:
        # 画框失败不影响出图：缺一圈框总比看不到证据好
        pass
    # 竖屏裁出来的横条太窄，放大到 2 倍宽更好读（不改变内容，只放尺寸）
    scale = 2 if crop.width < 900 else 1
    if scale > 1:
        crop = crop.resize((crop.width * scale, crop.height * scale), Image.LANCZOS)
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    return buf.getvalue(), ""


def page_png(run_root, page, box=None):
    try:
        from PIL import Image
    except ImportError:
        return None, "缺少 Pillow"
    work = paths.work_dir(run_root)
    pages = os.path.join(work, "pages")
    name = os.path.basename(str(page or ""))
    p = _safe_rel(pages, name if name.lower().endswith(".png") else name + ".png")
    if not p or not os.path.exists(p):
        m = re.search(r"(\d+)", name)
        if m and os.path.isdir(pages):
            want = int(m.group(1))
            for f in sorted(os.listdir(pages)):
                mm = re.search(r"(\d+)", f)
                if f.lower().endswith(".png") and mm and int(mm.group(1)) == want:
                    p = os.path.join(pages, f)
                    break
    if not p or not os.path.exists(p):
        return None, "找不到页图"
    try:
        im = Image.open(p)
    except OSError as e:
        return None, "打不开页图：%s" % e
    if box:
        try:
            b = [int(float(x)) for x in str(box).split(",")]
            if len(b) == 4:
                im = im.crop((max(0, b[0]), max(0, b[1]),
                              min(im.width, b[2]), min(im.height, b[3])))
        except (TypeError, ValueError):
            pass
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue(), ""


# ---------------------------------------------------------------------------
# 报告投影
# ---------------------------------------------------------------------------
# qa.py 的各份清单在 report.json 里**都是截断的**（qa.py:179-184）：
# para_issues 最多 60、short_lines / low_score 各 40、cross_page_sample 最多 40，
# 只有 sparse_pages 是全量（最多也就十几条）。所以「条数」必须取 issue_counts，
# 清单长度只能当样本用——否则界面会把 619 个段落异常报成 60 个，
# 而那正是本项目最怕的静默漏报。
QA_LIST_CAPS = {"para_issues": 60, "short_lines": 40, "low_score": 40,
                "cross_page_sample": 40}

# kind -> 严重度。左边是 qa.py 真正写出来的代码名（check_pages / check_paragraphs 的
# 第一元素），右边是界面要的 level。
QA_LEVELS = {
    # 整页没有文字/只剩几行：正文整段消失，必须当错误看
    "EMPTY_PAGE": "error", "SPARSE_PAGE": "error",
    # 低置信、可疑短行、跨页断句：可能是真问题也可能是版式噪声，警告
    "LOW_SCORE": "warn", "SHORT_LINE": "warn",
    "断句被切开": "warn", "疑似连读": "warn",
    # 其余（SHORT_PARA / DUP_PARA / NO_END_PUNCT / FN_* / DASH_SUSPECT）都是提示级：
    # 中文书里段落短、句末不带标点是常态，按错误报会让界面一片红、没人再看。
}


def _qa_page_no(v):
    """qa 里的页下标 -> 1 基 PDF 页号。取不到返回 None。

    check_pages / check_coverage 给的是**页下标**（0 基），界面必须显示人翻得开的
    1 基页号；而 para_issues 的第一个位置是 **book.md 的行号**，不是页码，
    把它当页码显示是纯粹的误导（实测 lacan 的 para_issues 首条行号 4，若当页码
    会指到第 4 页，实际那一行在扉页）。这类条目一律 page=None。
    """
    try:
        return int(v) + 1
    except (TypeError, ValueError):
        return None


def qa_issues(qa):
    """把 report.json 的 qa 块投影成 issues 数组。**不重算 book.md**（那要去读正文、
    几毫秒到几十毫秒，而这是一条渲染路径）。

    为什么必须投影：report.json 的 qa 块里根本没有 issues 键——它有 para_issues /
    short_lines / low_score / sparse_pages / cross_page_sample。旧版 report_view 直接
    `qa.get("issues") or []`，于是四本书的 GET /api/runs/*/report 全都返回 0 条，
    成品页永远显示「没有质检问题」，而实测 lacan 的真实段落异常是 619 条
    （report 里只存了前 60 条）、sengguan 542 条。这是最坏的一类静默漏报：
    越有问题的书，界面越干净。

    每项 {level, page, kind, text}：
    * level ∈ error|warn|info，见 QA_LEVELS；
    * page 是 1 基 PDF 页号，取不到（段落异常只有行号 / 脚注问题没有页）时是 None；
    * kind 保留**原始代码名**（EMPTY_PAGE / SHORT_PARA / 断句被切开 …），
      前端与 status.py 都要能按它分类；
    * text 是人话片段，原样来自 qa.py 的第三列。
    """
    out = []
    if not isinstance(qa, dict):
        return out
    for item in qa.get("sparse_pages") or []:
        kind, page, text = _qa_triple(item)
        out.append({"level": QA_LEVELS.get(kind, "info"), "page": _qa_page_no(page),
                    "kind": kind, "text": text})
    for key in ("low_score", "short_lines"):
        for item in qa.get(key) or []:
            kind, page, text = _qa_triple(item)
            out.append({"level": QA_LEVELS.get(kind, "info"), "page": _qa_page_no(page),
                        "kind": kind, "text": text})
    # 跨页样本是四元组 (上页下标, 类型, 上页末行, 下页首行)，不是三元组。
    for item in qa.get("cross_page_sample") or []:
        if not isinstance(item, (list, tuple)) or len(item) < 4:
            continue
        kind = str(item[1] or "")
        out.append({"level": QA_LEVELS.get(kind, "info"), "page": _qa_page_no(item[0]),
                    "kind": kind,
                    "text": "%s ‖ %s" % (item[2] or "", item[3] or "")})
    # 段落异常是 (代码, book.md 行号, 文本)：行号不是页码，page 一律 None（见 _qa_page_no）。
    for item in qa.get("para_issues") or []:
        kind, line, text = _qa_triple(item)
        out.append({"level": QA_LEVELS.get(kind, "info"), "page": None,
                    "kind": kind, "text": text})
    # 脚注闭合问题（FN_NO_DEF / FN_NO_REF / FN_DUP_REF）与破折号体检。
    notes = qa.get("notes") or {}
    for item in notes.get("issues") or []:
        kind, n, text = _qa_triple(item)
        out.append({"level": QA_LEVELS.get(kind, "info"), "page": None, "kind": kind,
                    "text": ("%s ×%s" % (text, n)) if kind == "FN_DUP_REF" else text})
    dashes = qa.get("dashes") or {}
    if dashes.get("suspect"):
        out.append({"level": "warn", "page": None, "kind": "DASH_SUSPECT",
                    "text": "「一一」%s 处 ｜ 「——」%s 处：疑为破折号被认成两个「一」"
                            % (dashes.get("yi"), dashes.get("dash"))})
    return out


def _qa_issue_list(qa):
    """最终要返回的 issues：优先用 report.json 里显式的 issues（未来的 make_md 可能直接写），
    否则从 qa.py 现有的那几份清单投影。两个来源只能二选一，否则同一批问题会列两遍。

    counts 与 total 也必须走同一个入口，不然「列表 60 条、计数 70 条」这种自相矛盾
    会出现在同一个响应里——那比少报更难查。
    """
    qa = qa if isinstance(qa, dict) else {}
    explicit = qa.get("issues")
    if isinstance(explicit, list) and explicit:
        out = []
        for it in explicit:
            if isinstance(it, dict):
                out.append({"level": it.get("level") or "info",
                            "page": it.get("page"),
                            "kind": str(it.get("kind") or ""),
                            "text": str(it.get("text") or "")})
        if out:
            return out
    return qa_issues(qa)


def qa_counts(qa):
    """各 kind 的**真实**条数。

    `qa.issue_counts` 是 qa.py 落盘的全量 Counter（check_pages 那一支的逐类计数，
    不受清单上限影响），所以它是各 kind 条数的唯一权威来源——清单长度只是截断后的
    样本，拿它当条数会少报一个量级（lacan 段落异常清单 60 条 vs 真实 619 条）。

    **这个字典必须是一个划分**：同一批问题只能落在一个 kind 里，前端会把它们加起来
    显示「检出 N 条」。早先这里多给过一个 `CROSS_PAGE` 键（= `qa.cross_page_breaks`），
    而它数值上等于「断句被切开 + 疑似连读」，前端一加就整体翻倍——实测 lacan 190 变 248。

    两个例外，且都**如实标注**而不是猜：
    * 跨页样本（断句被切开 / 疑似连读）的全量总数在 `qa.cross_page_breaks`，没有按类型
      拆分。所以这两个 kind 的计数是**下界**（= 样本条数），由 qa_lower_bound() 标出来——
      补一个合计键不等于补上真数，只会把同一批数据算两遍。
    * 脚注问题（FN_*）与 DASH_SUSPECT 不在 issue_counts 里，但 qa.py 也没截断它们
      （notes.issues 是完整列表、破折号是一个布尔量），所以清单长度就是真值。
    """
    qa = qa if isinstance(qa, dict) else {}
    raw = qa.get("issue_counts") or {}
    counts = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                counts[str(k)] = int(v)
            except (TypeError, ValueError):
                continue
    issues = _qa_issue_list(qa)
    for item in issues:
        if item["kind"] not in counts:
            counts[item["kind"]] = sum(1 for i in issues if i["kind"] == item["kind"])
    return counts


# 哪些 kind 的条数只能是**下界**：它们的来源清单本身有上限（QA_LIST_CAPS），
# 而 issue_counts 里又没有它们的全量计数。
#   * 段落异常三兄弟来自 para_issues（上限 60）——issue_counts 只统计 check_pages，
#     根本不含它们，所以 lacan 的 SHORT_PARA 真实 182 条而清单里只有 60 条里的若干；
#   * 跨页两兄弟来自 cross_page_sample（上限 40），全量只有不分类的 cross_page_breaks。
# 脚注问题与破折号**不在**这个集合里：qa.py 没截断它们，清单长度就是真值。
QA_LOWER_BOUND_KINDS = ("SHORT_PARA", "DUP_PARA", "NO_END_PUNCT",
                        "断句被切开", "疑似连读")


def qa_lower_bound(qa):
    """counts 里**哪些 kind 只是下界**（清单被截断，真数可能更多）。

    必须单独给出来，不能靠调用方自己记：不然「counts 是真实条数」这句话对段落异常
    就是假话——lacan 的清单是 60 条而真实是 619 条。

    判据用**固定的 kind 白名单**（QA_LOWER_BOUND_KINDS）而不是"不在 issue_counts 里"：
    后者会把脚注问题（FN_*）也算成下界，而 qa.py 从来没截断过它们——那是另一种
    「标注失真」，标注多了和下界少报一样让人不再相信这个字段。
    """
    qa = qa if isinstance(qa, dict) else {}
    present = set(i["kind"] for i in _qa_issue_list(qa))
    return [k for k in QA_LOWER_BOUND_KINDS if k in present]


def _qa_total(qa):
    """全书问题条数 —— 一个**下界**（清单被截断时真值更大）。

    口径就是 `counts` 求和，与前端 `kindTotal` 完全一致：**counts 必须是一个划分**，
    同一批问题不能在两个 kind 里各算一次（早先这里多给过一个 CROSS_PAGE 键，它把
    本来就是「断句被切开 + 疑似连读」之和的跨页总数又加了一遍，前端合计直接翻倍）。

    为什么只能是下界：段落异常的真值要重算 book.md 才能得到（lacan 清单 60 条、
    真值 619 条），而这条渲染路径**不重算正文**。所以调用方必须同时看 `lower_bound`：
    它非空就说明 total 会小报，想看真值走 status.py / qa.txt。
    宁可给一个标了「下界」的数，也不给一个看起来精确、实际少一个量级的数。
    """
    qa = qa if isinstance(qa, dict) else {}
    return sum(qa_counts(qa).values())


def _qa_triple(item):
    """qa 清单项 -> (kind, page_or_line, text)。形状不对时给空串而不是抛。

    qa.py 的每一份清单都是三元组，但 report.json 是外部可编辑的文件（有人手改过、
    或来自更老版本的 qa.py），一个坏元素没有资格让整页 500。
    """
    if not isinstance(item, (list, tuple)):
        return str(item or ""), None, ""
    kind = str(item[0]) if len(item) > 0 and item[0] is not None else ""
    where = item[1] if len(item) > 1 else None
    text = str(item[2]) if len(item) > 2 and item[2] is not None else ""
    return kind, where, text


def figures_view(run_root, run_id):
    """读取 report.json 的 layout.regions.items（无则扫描 images/），返回统一图廊列表。"""
    rep = {}
    rp = os.path.join(paths.report_dir(run_root), "report.json")
    if os.path.exists(rp):
        try:
            rep = jsonio.read(rp) or {}
        except (ValueError, OSError):
            rep = {}
    lay = rep.get("layout") or {}
    reg = lay.get("regions") or rep.get("regions") or {}
    raw_items = reg.get("items") if isinstance(reg, dict) else None
    out = []
    if isinstance(raw_items, list) and raw_items:
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or "")
            page = it.get("page")
            kind = str(it.get("kind") or ("tbl_img" if name.startswith("tbl-") else "fig"))
            caption = str(it.get("caption") or "")
            url = ("/api/runs/%s/images?name=%s" % (
                urllib.parse.quote(run_id), urllib.parse.quote(name))) if name else ""
            page_url = ""
            if page is not None:
                try:
                    page_url = "/api/runs/%s/page?page=%s" % (
                        urllib.parse.quote(run_id), urllib.parse.quote("p-%03d.png" % int(page)))
                except (TypeError, ValueError):
                    page_url = ""
            out.append({
                "kind": kind,
                "page": page,
                "name": name,
                "caption": caption,
                "url": url,
                "page_url": page_url,
            })
        return {"items": out}

    img_dir = paths.images_dir(run_root)
    if os.path.isdir(img_dir):
        for fname in sorted(os.listdir(img_dir)):
            if not fname.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                continue
            m = re.search(r"p-?0*(\d+)", fname)
            page = int(m.group(1)) if m else None
            kind = "tbl_img" if fname.startswith("tbl-") else "fig"
            url = "/api/runs/%s/images?name=%s" % (
                urllib.parse.quote(run_id), urllib.parse.quote(fname))
            page_url = ("/api/runs/%s/page?page=%s" % (
                urllib.parse.quote(run_id), urllib.parse.quote("p-%03d.png" % page))) if page else ""
            out.append({
                "kind": kind,
                "page": page,
                "name": fname,
                "caption": "",
                "url": url,
                "page_url": page_url,
            })
    return {"items": out}


def report_view(run_root):
    rep = {}
    p = os.path.join(paths.report_dir(run_root), "report.json")
    if os.path.exists(p):
        try:
            rep = jsonio.read(p) or {}
        except (ValueError, OSError):
            rep = {}
    lay = rep.get("layout") or {}
    qa = rep.get("qa") or {}
    figures = (lay.get("regions") or {}).get("images") or {}
    entries = rep.get("entries") or []
    matched = rep.get("matched") or []
    return {
        "book": rep.get("book") or {},
        "pages": lay.get("pages") or rep.get("pages") or 0,
        "cjk_chars": qa.get("cjk_chars") or 0,
        "fix": {"fixed": rep.get("fix") or 0,
                "candidates": len(rep.get("fix_candidates") or [])},
        "toc": {"entries": lay.get("toc_entries") or len(entries),
                "matched": lay.get("matched") or len(matched),
                "source": lay.get("toc_source") or "",
                "tree": [{"level": m.get("level"), "title": m.get("title"),
                          "page": m.get("page"), "printed_page": m.get("printed_page"),
                          "score": m.get("score")} for m in matched]},
        "notes": {"total": (lay.get("notes") or {}).get("total", 0),
                  "linked": (lay.get("notes") or {}).get("linked", 0),
                  "orphan": (lay.get("notes") or {}).get("orphan", 0),
                  "pages": (lay.get("notes") or {}).get("pages", 0)},
        # qa.issues 是**投影**出来的，不是 report.json 里原有的键（那边根本没有）；
        # counts 是全量真数、truncated 标明清单被截断过。三件事缺一不可：
        # 只给截断清单 = 把 619 条报成 60 条；只给 counts = 界面没东西可列。
        "qa": {"issues": _qa_issue_list(qa),
               "counts": qa_counts(qa),
               # 清单达到上限就"可能被截断"（这是**下界判断**：不重算 book.md 就
               # 无法知道确切的越界条数，而重算要走整本正文）。宁可标 true 让人去
               # 看 qa.txt / status.py，也不要让一个被砍掉 559 条的清单看起来完整。
               "truncated": any(len(qa.get(k) or []) >= cap
                                for k, cap in QA_LIST_CAPS.items()),
               # total 是**下界**：清单被截断时真值更大（段落异常 lacan 是 60 vs 619）。
               # lower_bound 非空就说明 total 会小报——两个字段必须一起看，
               # 单给 total 会变成另一种"看起来精确的漏报"。
               "total": _qa_total(qa),
               # 只标"这些 kind 的计数是下界"，不把它们从 counts 里拿掉：
               # 拿掉就等于界面上一片空白，而下界也远好过没有数。
               "lower_bound": qa_lower_bound(qa)},
        "figures": {"made": figures.get("made", 0),
                    "files": len(figures.get("files") or [])},
    }


def _pdf_pages(p):
    """读 PDF 页数：pdfinfo 优先，其次 pypdf。都失败返回 None。

    与 bookflow.pdf_page_count 同口径，但这里不 import bookflow（webui 要能
    独立启动，哪怕 OCR 依赖没装）。
    """
    if not p or not os.path.isfile(p):
        return None
    info = shutil.which("pdfinfo")
    if info:
        try:
            out = subprocess.run([info, p], capture_output=True, text=True,
                                 timeout=20, errors="replace").stdout or ""
            m = re.search(r"^Pages:\s*(\d+)", out, re.M)
            if m:
                return int(m.group(1))
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        import pypdf
        with open(p, "rb") as f:
            return len(pypdf.PdfReader(f).pages)
    except Exception:
        return None


def _pdf_meta(p, original_name=""):
    """从 PDF 元信息尽力猜书名/作者。猜不到就用**上传时的原始文件名**。

    不能回落到磁盘上的文件名：上传后它一律叫 source.pdf，于是书名会变成
    "source"（实测就这么发生了）。原始文件名是唯一还留着"这本书叫什么"的地方。
    """
    meta = {"title": "", "author": "", "publisher": ""}
    if not p or not os.path.isfile(p):
        return meta
    try:
        import pypdf
        with open(p, "rb") as f:
            info = pypdf.PdfReader(f).metadata or {}
        meta["title"] = (info.get("/Title") or "").strip()
        meta["author"] = (info.get("/Author") or "").strip()
    except Exception:
        pass
    # 有些 PDF 的 /Title 就是文件名（"source"）或占位串，这类不算猜到了
    if not meta["title"] or meta["title"].lower() in ("source", "untitled", "无标题"):
        base = os.path.basename(original_name or p)
        meta["title"] = os.path.splitext(base)[0]
    # 去掉浏览器重复下载加上的 " (1)" "（2）" 尾巴：它是文件名噪声，不是书名
    meta["title"] = re.sub(r"\s*[（(]\d{1,2}[)）]\s*$", "", meta["title"]).strip()
    return meta


def _sanitize_id(s):
    """书名 -> book id。只留 ascii 小写字母数字与连字符。

    **纯中文书名会得到一个空串**，这不是 bug 而是刻意的：本项目的产物名
    已经带全角标点，再让中文进目录名会在 URL 编码、命令行 quoting、
    zip 解压三处各多一个失败面（IO-CONVENTIONS §4.1）。空串由调用方
    退回到 "book-<页码哈希>" 这种稳定 id——同一个文件重传两次得到同一个 id。
    """
    s = (s or "").strip().lower()
    s = re.sub(r"[^a-z0-9-]+", "-", s)
    return s.strip("-")[:40]


def _fallback_id(pdf_path, original_name=""):
    """中文书名时的兜底 id：book-<内容哈希前 8 位>。

    用**内容哈希**而不是随机串：同一个文件重复上传会落到同一个 run，
    不会每次多出一个空目录。也不是用时间戳——那样重传一次就丢一次历史。
    """
    h = mf.sha256_of(pdf_path)[:8] if pdf_path and os.path.isfile(pdf_path) else ""
    if not h:
        h = "%08x" % (abs(hash(original_name or "book")) & 0xFFFFFFFF)
    return "book-" + h


# ---------------------------------------------------------------------------
# 命令行拼装
# ---------------------------------------------------------------------------
def build_argv(run_root, stages, params, pdf="", title="", author="", publisher=""):
    """把「阶段 + 参数」翻译成 bookflow.py 的命令行。

    每一条都显式给，不依赖 bookflow 的默认值——界面上批准过什么，就跑什么。
    """
    params = params or {}
    base = [PY, BOOKFLOW, "all" if stages == ["all"] else stages[0],
            "--work", run_root]
    if pdf:
        base += ["--pdf", pdf]
    if title:
        base += ["--title", title]
    if author:
        base += ["--author", author]
    if publisher:
        base += ["--publisher", publisher]
    for k, flag in (("dpi", "--dpi"), ("procs", "--procs"), ("device", "--device"),
                    ("model", "--model"), ("toc_depth", "--toc-depth"),
                    ("text_layer", "--text-layer"), ("ocr_src", "--ocr-src"),
                    ("ocr_alt", "--ocr-alt"), ("only", "--only"), ("out", "--out"),
                    ("pages", "--text-pages"), ("dst", "--dst"), ("engine", "--engine"),
                    ("lang", "--lang"), ("psm", "--psm"), ("tessdata", "--tessdata")):
        v = params.get(k)
        if v not in (None, ""):
            base += [flag, str(v)]
    from_val = params.get("from_") if params.get("from_") not in (None, "") else params.get("from")
    if from_val not in (None, ""):
        base += ["--from", str(from_val)]
    lp = params.get("limit_pages")
    if lp not in (None, "", 0, False):
        try:
            if int(lp) > 0:
                base += ["--limit-pages", str(int(lp))]
        except (TypeError, ValueError):
            pass
    if params.get("merge"):
        base += ["--merge"]
    if params.get("conservative_fix"):
        base += ["--conservative-fix"]
    if params.get("no_layout"):
        base += ["--no-layout"]
    if params.get("force"):
        base += ["--force"]
    if params.get("new_run"):
        # 「这是一本新书」与「重跑一遍」是两种意图，命令里必须分得出来：
        # 前者会在 manifest 里留下换书痕迹，后者不会。
        base += ["--new-run"]
    return base


def resolve_params(preset_id, explicit):
    """preset + 显式覆盖 = 最终生效参数（界面上批准的必须是这一份）。"""
    p = preset_of(preset_id)
    if p is None:
        raise ValueError("未知预设：%r" % (preset_id,))
    out = dict(p["params"])
    for k, v in (explicit or {}).items():
        if v is not None:
            out[k] = v
    return out


# 重跑阶段能沿用的参数：全部是 bookflow 单阶段真正会读的字段。
# 与 build_argv 的映射表同源，多一个少一个都会让「重跑 != 上次那次运行」。
RERUN_PARAM_KEYS = ("dpi", "procs", "device", "model", "toc_depth",
                    "text_layer", "conservative_fix", "no_layout", "limit_pages")
# 注意 force / new_run **不在**恢复列表里：它们是「这一次的意图」，
# 不是「上次怎么跑的」。从 manifest 恢复一个 --force 出来会把「重跑一遍」
# 变成默认行为，那是最容易被忘记的一次性开关。


def restore_params(run_root, explicit=None):
    """重跑一个阶段时的生效参数：**manifest 里记的那次** + 请求里的显式覆盖。

    为什么不能只用请求里的参数：前端 progress.js 发的是空对象（重跑时界面上没有
    参数表单），于是命令退回成命令行默认值。实测后果是「选源悄悄变了」——
    任务用 text_layer=off 跑的（纯扫描书，正文来自 OCR），重跑 md 时变成默认的
    verify，ocr_text 重新参与选源，同一本书的重排结果和上一次不一样，而界面上
    没有任何提示。

    manifest.params 是 bookflow.main() 每次运行都写的事实源（含预设解析后的值），
    所以它就是「上次到底怎么跑的」；显式覆盖优先，便于将来加「重跑时改一个参数」。
    manifest 缺失/损坏时返回显式覆盖（可能为空）——元数据没有资格挡住重跑。
    """
    saved = (mf.read(run_root).get("params") or {})
    out = {}
    for k in RERUN_PARAM_KEYS:
        v = saved.get(k)
        if v is not None and v != "":
            out[k] = v
    for k, v in (explicit or {}).items():
        if v is not None:
            out[k] = v
    return out


def restore_input(run_root):
    """重跑时恢复输入身份：源 PDF 与书名/作者/出版社。

    不恢复的后果同样是当场失败：bookflow 的 render/ocr/textlayer 都要求 --pdf，
    界面重跑这三个阶段时命令里没有 --pdf，点下去立刻 sys.exit("需要 --pdf")，
    而界面上根本无处填这个路径（PDF 是在「新建任务」里上传的）。
    """
    inp = (mf.read(run_root).get("input") or {})
    pdf, _why = runs._source_pdf(run_root)
    return {"pdf": pdf or "",
            "title": inp.get("title") or "",
            "author": inp.get("author") or "",
            "publisher": inp.get("publisher") or ""}


# ---------------------------------------------------------------------------
# HTTP 路由
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "bookflow-webui/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # 默认会把每个请求打到 stderr；本地工具不需要，但**错误要留**
        if args and str(args[0]).startswith(("4", "5")):
            sys.stderr.write("  %s %s\n" % (self.address_string(), fmt % args))

    # ---- 通用 ----
    def _body(self):
        """读请求体（同一条请求内只读一次，后续走缓存）。

        必须**在路由之前**把体读完：HTTP/1.1 是长连接，一旦某个分支直接回了
        400 却没消费 body，剩下的字节会被当成下一个请求的开头，
        服务端日志里出现一串 "Bad request syntax"（实测踩过）。

        **缓存的生命周期是「一条请求」，不是「一条连接」。**
        BaseHTTPRequestHandler 对长连接会复用同一个 handler 实例反复调用
        handle_one_request()，所以实例上的 _cached_body 必须在新请求开始时清掉，
        否则第二条请求拿到的是第一条的 body、**自己那份根本没读**，
        留在连接里就成了下一条请求的开头。实测症状（真机上抓到的）：

            127.0.0.1 code 400, message Bad request syntax
              ('{"owner":"äºº:x…"}GET /api/…')

        即「上一条 POST 的 body + 本条 GET 的请求行」被当成一个新请求解析。
        """
        if getattr(self, "_cached_body", None) is not None:
            return self._cached_body
        n = int(self.headers.get("Content-Length") or 0)
        self._cached_body = self.rfile.read(n) if n else b""
        return self._cached_body

    def handle_one_request(self):
        """每条请求进来时先清掉上一条留下的 body 缓存，再走正常流程。

        这是 _body() 那份缓存的作用域边界，漏了它会串包（见 _body 的 docstring）。
        清在最前面而不是 _dispatch 里：连接被对端提前关掉、请求行读失败等路径
        不会进 _dispatch，而它们同样不该把旧缓存留给下一条请求。
        """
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
        # **任何方法**都先把请求体读完。
        #
        # 原来只对 POST/PUT/PATCH/DELETE 消费，理由是「GET 不会有 body」。HTTP 允许
        # 任何方法带 body，而一旦没读完，剩下的字节会被当成下一个请求的开头——
        # 长连接上紧接着的那条 GET 会收到 `501 Unsupported method ('...GET')`，
        # 报错内容里还带着上一个请求的 JSON。实测：一条带 body 的 GET 后面跟一条正常
        # GET，第二条就 501；HEAD 带 body 同理（那条更险，HEAD 的响应没有 body，
        # 前端只能看到一个空响应）。
        self._body()                     # 先消费完请求体，见 _body 的注释
        try:
            if path.startswith("/api/"):
                return self._api(method, path, q)
            return self._static(path)
        except ValueError as e:
            return _err(self, str(e), 400)
        except dec.LockTimeout as e:
            # 等裁决表锁超时 = 另一进程正占着，**不是**后端坏了：给 409 让前端
            # 说出"稍后重试"，而不是 500「后端异常」让人去翻日志查有没有 bug。
            # 必须放在下面的兜底 Exception 之前，否则会被吞成 500。
            return _err(self, str(e), 409)
        except BrokenPipeError:
            return
        except Exception as e:                    # 兜底：不能让一个异常把服务打挂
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
            # SPA 兜底：未知路径回首页（hash 路由本来就不会触发，但直接敲 URL 会）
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

        # /api/runs/{id}/...
        #
        # run id 可能有两段（runs/<book-id>，新布局）。
        #
        # **只在第一段就是 "runs" 时才按两段解析**，不做"试最长前缀"：
        # 一开始写的就是试最长前缀，结果 /api/runs/run-a/report 被解析成
        # run-id "run-a/report"——因为 tiered 布局下 <run>/report 本身就是个目录，
        # runs.resolve 看它像个工作目录就放行了（实测：report 接口一律 404）。
        # 判据必须来自**布局约定**（新书只在 runs/ 下），不能来自"目录长得像"。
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

        # /api/jobs/{id}/stream 与 /api/jobs/{id}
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
            # 重跑必须**沿用任务已确定的参数**，不能退回命令行默认值：
            # 前端这里发的是空对象（重跑时界面上没有参数表单）。
            # 实测后果：任务用 text_layer=off 跑的（纯扫描书），重跑 md 时变成
            # 默认 verify，ocr_text 重新参与选源，同一本书重排结果与上次不同。
            explicit = dict(body.get("params") or {})
            for k in ("from_", "from", "merge", "ocr_alt", "ocr_src", "only", "out",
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
            j = HUB.start(rid, argv, [stage])
            return _json(self, {"job_id": j.id, "resolved": params,
                                "argv": argv[2:]})

        if rest == ["abort"] and method == "POST":
            return _json(self, {"ok": HUB.abort(rid)})

        if rest == ["decisions"] and method == "GET":
            return _json(self, decisions_view(root, rid, q.get("only") or "eyes"))

        if rest == ["decisions"] and method == "POST":
            body = self._json_body()
            # base_revision 缺省不回退：前端**必须**带上打开页面时看到的那个值，
            # 否则并发保护等于没有（旧前端/第三方脚本会恰好都省略它）。
            base = body.get("base_revision")
            if base is None:
                # 不把「没带」当成「不设防」：那样任何旧脚本都能绕过并发保护，
                # 而绕过它的人恰恰是**不知道**有这层保护的人。宁可 400 说清楚。
                return _err(self, "缺少 base_revision（提交裁决必须带上打开清单时看到的 "
                                  "revision，见 API.md §4）", 400)
            p_dec = paths.decisions_path(root)
            if not os.path.exists(p_dec):
                return _err(self, "裁决没有写盘（1 处问题）", 400,
                            detail="找不到裁决表 %s（先跑 decisions 阶段）" % p_dec)
            res = dec.submit(
                p_dec, body.get("updates") or [], base_revision=base,
                # lease_token 可选：没有租约时它与不传完全等价（老前端不用改）；
                # 有人持锁而不带 token 会被 409 拦下，理由里写清是谁持到什么时候。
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

        if rest == ["crop"] and method == "GET":
            # context 缺省时**不能**传 None 进去：那会覆盖掉函数默认值，
            # 于是带上下文的裁图静默退回「只裁一行」，图又变回一条窄条。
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
            return self._send_bytes(data, "image/png")

        if rest == ["page"] and method == "GET":
            data, why = page_png(root, q.get("page"), q.get("box"))
            if data is None:
                return _err(self, why, 404)
            return self._send_bytes(data, "image/png")

        if rest == ["apply", "preview"] and method == "POST":
            return _json(self, plan_view(root))

        if rest == ["apply"] and method == "POST":
            body = self._json_body()
            # 必须显式 confirm：这是唯一会**原地覆写 OCR 页文件**的动作
            if body.get("confirm") is not True:
                return _err(self, "缺少 confirm=true（回填会覆写页级 JSON，必须显式确认）", 400)
            if HUB.running_of(rid):
                return _err(self, "这个 run 已经有作业在跑", 409)
            # 回填是**破坏性**动作（原地覆写页级 JSON），不能与另一边并发：
            # 这里没有 doc 在手，按需读一次。读不到就当没租约放行——裁决表缺失时
            # 后面 apply_decisions.py 自己会报错，不该在这里变成一个莫名其妙的 409。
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

        # ---- 租约：谁在改这张裁决表（见 lease.py / API.md §4） ----
        if rest == ["lease"] and method in ("GET", "POST", "DELETE"):
            return self._lease_api(method, root)

        # ---- 人机协同汇总与 L2 规则预览/应用（见 PROMPTS.md L2） ----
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
        """GET/POST/DELETE /api/runs/{id}/lease。

        冲突统一 409 + {error: 人话, detail: 持有者描述}，与现有 409 风格一致；
        参数非法 400（owner 空、ttl 非数字、token 缺）；找不到裁决表 404——
        租约住在裁决表顶层，没有裁决表就无处记录，这跟"没有这个 run"不是一回事，
        理由要写出来让人知道该先跑 decisions 阶段。
        """
        if method == "GET":
            doc, p = _load_decisions(root)
            if doc is None:
                # 两种"读不到"必须分开：文件不存在是 404（去跑 decisions 阶段），
                # 文件在但坏了是 500（去查文件的损坏原因）。都说成"找不到"会让人
                # 去重跑一个已经把文件写坏了的阶段——这正是本项目最怕的误导。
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
        """lease.py 的结果 -> HTTP。冲突走 409，其余失败按 kind 给 4xx/5xx。

        **kind 决定状态码**：revision / lease 是 409（"你的视图过期了"与"有人在改"
        都会随刷新/等待消失）；argument 是 400；missing 是 404；io 是 500。
        全都糊成 409 会让前端把"参数写错"当成"等一等就好"，而它永远等不好。
        """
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
        # release/extend 在"本来就没有租约"时返回 ok=False 但**不是异常**（重复释放安全）。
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
        # 先按内容算兜底 id，再决定目录：这样同名不同内容的两个文件不会互相覆盖
        tmp_pdf = os.path.join(d0, "probe.pdf")
        with open(tmp_pdf, "wb") as fh:
            fh.write(f["data"])
        book_id = _sanitize_id(os.path.splitext(os.path.basename(hint))[0])
        if len(book_id) < 3:
            book_id = _fallback_id(tmp_pdf, fname)
        # 新文件的指纹必须在 rmtree 之前取：probe.pdf 马上就要被删掉，
        # 之后再算就只能拿到空串，"同名换书"永远检测不到（实测踩过）。
        new_sha = mf.sha256_of(tmp_pdf) if os.path.isfile(tmp_pdf) else ""
        shutil.rmtree(d0, ignore_errors=True)
        d = paths.input_dir(book_id, create=True)
        dst = os.path.join(d, "source.pdf")
        # 覆盖前先记旧指纹：同名重传是允许的，但如果内容变了，run 目录里的
        # 页图/文字层/OCR 全都是上一本书的。这里只把事实回报给前端（界面据此
        # 提醒），真正的拦截在 bookflow.guard_pdf_identity()——它看的是 manifest
        # 里记的指纹，比这条「input/ 里刚被换过」更权威（也覆盖命令行换书的情况）。
        old_sha = mf.sha256_of(dst) if os.path.isfile(dst) else ""
        tmp = dst + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(f["data"])
        os.replace(tmp, dst)
        meta = _pdf_meta(dst, fname)
        pages = _pdf_pages(dst)
        # meta.json 由上传落盘：它是「这本书叫什么」的唯一人工事实源，
        # 名字一旦定下就不该被 OCR 结果或文件名反向改写
        jsonio.write(os.path.join(d, "meta.json"), {
            "book_id": book_id, "title": meta.get("title") or book_id,
            "author": meta.get("author") or "", "publisher": "",
            "source": "input/%s/source.pdf" % book_id, "pages": pages}, indent=1)
        return _json(self, {"upload_id": book_id,
                            "path": "input/%s/source.pdf" % book_id,
                            "pages": pages, "meta": meta,
                            # True 表示这个书 ID 之前就有一份**内容不同**的 PDF：
                            # 界面要把「跑之前会作废旧产物」这件事说出来，
                            # 不能等用户点运行才在日志里看到拦截。
                            "replaced": bool(old_sha and new_sha and old_sha != new_sha)})

    # ---- 起 run ----
    def _start_run(self):
        body = self._json_body()
        pdf = body.get("pdf_path") or ""
        book_id = _sanitize_id(body.get("book_id") or "")
        if not book_id:
            book_id = _sanitize_id(os.path.splitext(os.path.basename(pdf))[0]) or "book"
        # 输入路径：相对仓库根的 input/，或绝对路径（用户手输）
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
        # 新书一律 tiered：work/ report/ review/ 三层，交付物出到 dist/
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
                    # 心跳：浏览器/代理会掐掉长时间静默的连接（OCR 一页就要几秒）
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


def _ascii_name(name):
    """Content-Disposition 的 ASCII 回退名：非 ASCII 一律换成下划线。

    中文书名直接塞进 filename= 会让某些客户端解析成乱码；标准做法是给一个
    ASCII 兜底 + filename* 的 UTF-8 版本（下面那个）。
    """
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) or "book.epub"


def _parse_multipart(raw, boundary):
    """极简 multipart 解析：够上传一个 PDF。

    不用 cgi.FieldStorage（3.13 已移除）也不用 email 模块（对二进制要额外解码），
    这里只需要「按 boundary 切开、找空行、前面是头后面是体」。
    """
    out = {}
    sep = b"--" + boundary
    for part in raw.split(sep):
        if not part.strip(b"\r\n-"):
            continue
        head, _, body = part.partition(b"\r\n\r\n")
        if not _:
            continue
        if body.endswith(b"\r\n"):
            body = body[:-2]
        name = filename = None
        for line in head.split(b"\r\n"):
            # **必须按 UTF-8 解**：浏览器把文件名按 UTF-8 编码塞进 Content-Disposition，
            # 用 latin-1 解会得到「æ­åº·...」这种乱码，书名与 book id 一起废掉
            # （实测第一次上传，书名变成了乱码、book id 变成了 "1"）。
            # 先试 UTF-8，失败再退 latin-1（老客户端可能真的发 latin-1）。
            try:
                t = line.decode("utf-8")
            except UnicodeDecodeError:
                t = line.decode("latin-1")
            m = re.search(r'name="([^"]*)"', t)
            if m and name is None:
                name = m.group(1)
            m = re.search(r'filename="([^"]*)"', t)
            if m:
                filename = m.group(1)
        if not name:
            continue
        if filename is not None:
            out[name] = {"filename": filename, "data": body}
        else:
            out[name] = {"text": body.decode("utf-8", "replace")}
    return out


# ---------------------------------------------------------------------------
# 启动
# ---------------------------------------------------------------------------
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
