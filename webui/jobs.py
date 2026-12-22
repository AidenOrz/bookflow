"""webui.jobs — WebUI 作业调度、环形日志缓冲、预设与命令历史记录。"""
import os
import queue
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import paths  # noqa: E402
import runs   # noqa: E402
from bookflow_lib.env import inject_bundled_runtime_path  # noqa: E402

PY = sys.executable
BOOKFLOW = os.path.join(paths.code_root(), "bookflow.py")

LOG_KEEP = 4000
SSE_REPLAY = 200

PRESETS = [
    {"id": "scan", "name": "古籍与纯扫描本",
     "description": "没有可用文字层，全程 OCR；形近字只出候选不自动改",
     "params": {"text_layer": "off", "conservative_fix": True, "clean_typography": True,
                "mineru_ocr_mode": "auto", "no_layout": False}},
    {"id": "modern", "name": "现代学术排版",
     "description": "文字层可用：抽出来与 OCR 交叉验证，正文用文字层",
     "params": {"text_layer": "verify", "conservative_fix": False, "clean_typography": True,
                "mineru_ocr_mode": "terms", "no_layout": False}},
    {"id": "sample", "name": "前 20 页极速打样",
     "description": "只渲染前 20 页，几分钟出一本样书给排版预览",
     "params": {"text_layer": "verify", "conservative_fix": False, "clean_typography": True,
                "mineru_ocr_mode": "terms", "no_layout": False, "limit_pages": 20}},
]

RUNNABLE = ("all", "render", "textlayer", "ocr", "ocr2", "repair", "layout", "md",
            "verify", "audit", "disagree", "decisions", "epub")

_ALL_STAGE_ORDER = ("render", "textlayer", "ocr", "repair", "layout", "md", "verify", "audit", "epub")
_SCRIPT_STAGE_HINTS = (
    ("pdftoppm", "render"),
    ("textlayer.py", "textlayer"),
    ("run_ocr2.py", "ocr2"),
    ("run_mineru.py", "ocr"),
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
RE_EXPLICIT_THEN = re.compile(r"->\s*后继阶段[：:]\s*(\w+)")
# 只匹配行首的页进度行（如 "  12/310  3.4s"、"  12/310"、"  页 1/2"），
# 避免把 "[1/3]"、日期 "2026/12/10" 或正文里的 "覆盖 10/300 页" 误报为进度条页码。
RE_PAGE_PROGRESS = re.compile(r"^\s*(?:页\s*)?(\d+)\s*/\s*(\d+)(?:\s|$)")


def _server_attr(name, default):
    for mod_name in ("webui.server", "server"):
        mod = sys.modules.get(mod_name)
        if mod is not None and hasattr(mod, name):
            return getattr(mod, name)
    return default


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def preset_of(pid):
    for p in PRESETS:
        if p["id"] == pid:
            return p
    return None


def record_command(run_id, argv, stages, job_id=""):
    """把**实际执行的那条命令**追加进 <run>/work/commands.jsonl。"""
    try:
        repo_root = _server_attr("ROOT", ROOT)
        root = runs.resolve(run_id, repo_root)
        if not root:
            return
        import json as _json
        p = os.path.join(paths.work_dir(root), "commands.jsonl")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        rec = {"at": _now(), "job": job_id, "stages": list(stages or []),
               "argv": [str(x) for x in argv or []], "cwd": repo_root}
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            f.write(_json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:        # noqa: BLE001 —— 记录失败不许影响起作业
        sys.stderr.write("  ！命令记录失败（不影响本次运行）：%s\n" % e)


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
        self.stage_states = {}
        self.cur_stage = ""
        self.cur_percent = 0.0
        self.cur_page = 0
        self.cur_total = 0
        self.last_line = ""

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
            self.last_line = line
            self.lines.append(line)
            if len(self.lines) > LOG_KEEP:
                del self.lines[: len(self.lines) - LOG_KEEP]
        self.push("log", {"t": _now(), "stage": self.stage_hint(line), "line": line})

    def stage_transition_hint(self, line):
        """仅从明确的脚本调用或后继阶段标记识别阶段切换，避免第三方库日志词误跳变。"""
        s = line or ""
        for needle, st in _SCRIPT_STAGE_HINTS:
            if needle in s:
                if st == "disagree" and ("verify" in self.stages or "all" in self.stages or "verify.json" in s):
                    return "verify"
                return st
        m = RE_EXPLICIT_THEN.search(s)
        return m.group(1) if m else ""

    def stage_hint(self, line):
        """从日志行里猜当前阶段（优先脚本名/显式后继标记，其次 cur_stage）。"""
        hit = self.stage_transition_hint(line)
        if hit:
            return hit
        if self.cur_stage:
            return self.cur_stage
        return self.stages[0] if len(self.stages) == 1 else ""

    def snapshot(self):
        return {
            "job_id": self.id,
            "run_id": self.run_id,
            "status": self.status,
            "rc": self.rc,
            "stages": self.stages,
            "cur_stage": self.cur_stage,
            "percent": self.cur_percent,
            "page": self.cur_page,
            "total": self.cur_total,
            "lines": len(self.lines),
            "last_line": self.last_line,
            "elapsed": round((self.ended or time.time()) - self.started, 1),
        }


class Hub(object):
    """全局作业表 + 跑命令。单进程单实例，够用。"""

    def __init__(self):
        self.jobs = {}
        self.lock = threading.Lock()
        self.seq = 0
        self.by_run = {}
        self.last_by_run = {}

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

    def last_of(self, run_id):
        jid = self.last_by_run.get(run_id)
        return self.jobs.get(jid) if jid else None

    def start(self, run_id, argv, stages):
        """起一个 job。argv 是完整命令行（已含 --work）。"""
        j = Job(self.new_id(), run_id, stages, argv)
        srv = sys.modules.get("webui.server") or sys.modules.get("server")
        rec_fn = getattr(srv, "record_command", record_command) if srv else record_command
        rec_fn(run_id, argv, stages, j.id)
        with self.lock:
            self.jobs[j.id] = j
            self.by_run[run_id] = j.id
            self.last_by_run[run_id] = j.id
        t = threading.Thread(target=self._run, args=(j,), daemon=True)
        t.start()
        return j

    def _run(self, j):
        repo_root = _server_attr("ROOT", ROOT)
        inject_bundled_runtime_path()
        expected = _ALL_STAGE_ORDER if j.stages == ["all"] else tuple(j.stages)
        cur = expected[0] if expected else ""
        j.cur_stage = cur
        j.log("$ " + " ".join(str(x) for x in j.argv[1:]))
        try:
            proc = subprocess.Popen(
                j.argv, cwd=repo_root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1"))
        except OSError as e:
            j.log("启动失败：%s" % e)
            with self.lock:
                if j.status != "killed":
                    j.status, j.rc = "failed", -1
                j.ended = time.time()
                if self.by_run.get(j.run_id) == j.id:
                    self.by_run.pop(j.run_id, None)
            if cur:
                j.push("stage", {"stage": cur, "status": "failed", "percent": j.cur_percent,
                                 "eta_seconds": None, "page": j.cur_page, "total": j.cur_total})
            j.push("job", {"job_id": j.id, "status": j.status, "rc": j.rc})
            return
        j.proc = proc
        if j.status == "killed":
            from bookflow_lib.env import kill_tree
            kill_tree(proc)
            return
        if cur:
            j.push("stage", {"stage": cur, "status": "running", "percent": 0.0,
                             "eta_seconds": None, "page": 0, "total": 0})
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            hint = j.stage_transition_hint(line)
            j.log(line)
            if j.status == "killed":
                continue
            if len(expected) > 1 and hint in expected:
                idx_cur = expected.index(cur) if cur in expected else -1
                idx_hint = expected.index(hint)
                if idx_hint > idx_cur:
                    if cur:
                        j.push("stage", {"stage": cur, "status": "ok", "percent": 100.0,
                                         "eta_seconds": None, "page": 0, "total": 0})
                    cur = hint
                    j.cur_stage = cur
                    j.cur_percent = 0.0
                    j.cur_page = 0
                    j.cur_total = 0
                    j.push("stage", {"stage": cur, "status": "running", "percent": 0.0,
                                     "eta_seconds": None, "page": 0, "total": 0})
            m = RE_PAGE_PROGRESS.search(line)
            if m and cur:
                try:
                    page, total = int(m.group(1)), int(m.group(2))
                except ValueError:
                    page = total = 0
                if total:
                    j.cur_page = page
                    j.cur_total = total
                    j.cur_percent = round(100.0 * page / total, 1)
                    j.push("stage", {"stage": cur, "status": "running",
                                     "percent": j.cur_percent,
                                     "eta_seconds": None, "page": page, "total": total})
        rc = proc.wait()
        with self.lock:
            was_killed = (j.status == "killed")
            j.rc = rc if not was_killed else None
            if not was_killed:
                j.status = "done" if rc == 0 else "failed"
            j.ended = j.ended or time.time()
            if self.by_run.get(j.run_id) == j.id:
                self.by_run.pop(j.run_id, None)
        if was_killed:
            return
        if cur:
            j.push("stage", {"stage": cur, "status": "ok" if rc == 0 else "failed",
                             "percent": 100.0 if rc == 0 else j.cur_percent,
                             "eta_seconds": None, "page": j.cur_page, "total": j.cur_total})
        for s in j.stages:
            j.push("done", {"stage": s, "status": "ok" if rc == 0 else "failed",
                            "rc": rc, "elapsed": round(j.ended - j.started, 1)})
        j.push("job", {"job_id": j.id, "status": j.status, "rc": rc})

    def abort(self, run_id):
        """安全中断：走 bookflow_lib.env.kill_tree，清理整棵子进程树并保留 killed 态。"""
        j = self.running_of(run_id)
        if not j:
            return False
        proc = j.proc
        with self.lock:
            j.status = "killed"
            j.ended = time.time()
            if self.by_run.get(run_id) == j.id:
                self.by_run.pop(run_id, None)
        if proc is not None:
            from bookflow_lib.env import kill_tree
            kill_tree(proc)
        j.log("[系统] 作业已被用户中断。")
        if j.cur_stage:
            j.push("stage", {"stage": j.cur_stage, "status": "failed", "percent": j.cur_percent,
                             "eta_seconds": None, "page": j.cur_page, "total": j.cur_total})
        j.push("job", {"job_id": j.id, "status": "killed", "rc": None})
        return True

    def shutdown_all(self):
        """服务退出收尸：清理所有仍在运行的子进程树（幂等、绝不抛）。"""
        with self.lock:
            active = [j for j in self.jobs.values() if j.status == "running" and j.proc is not None]
        if not active:
            return 0
        from bookflow_lib.env import kill_tree
        killed = 0
        for j in active:
            try:
                kill_tree(j.proc)
                j.status = "aborted"
                j.ended = time.time()
                j.push("job", {"job_id": j.id, "status": "aborted", "rc": None})
                killed += 1
            except Exception:        # noqa: BLE001
                pass
        with self.lock:
            self.by_run.clear()
        return killed


HUB = Hub()
