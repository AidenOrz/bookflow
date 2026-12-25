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

import jsonio  # noqa: E402
import paths  # noqa: E402
import runs   # noqa: E402
from bookflow_lib.env import inject_bundled_runtime_path  # noqa: E402

PY = sys.executable
BOOKFLOW = os.path.join(paths.code_root(), "bookflow.py")

LOG_KEEP = 4000
SSE_REPLAY = 200

PRESETS = [
    {"id": "scan", "name": "扫描本",
     "description": "没有可用文字层，全程 OCR；形近字只出候选不自动改",
     "params": {"text_layer": "off", "conservative_fix": True, "clean_typography": True,
                "mineru_tier": "standard", "mineru_ocr_mode": "auto", "no_layout": False}},
    {"id": "modern", "name": "带文字层书籍",
     "description": "文字层可用：抽出来与 OCR 交叉验证，正文用文字层",
     "params": {"text_layer": "verify", "conservative_fix": False, "clean_typography": True,
                "mineru_tier": "standard", "mineru_ocr_mode": "auto", "no_layout": False}},
    {"id": "sample", "name": "前 20 页极速打样",
     "description": "只渲染前 20 页，几分钟出一本样书给排版预览",
     "params": {"text_layer": "verify", "conservative_fix": False, "clean_typography": True,
                "mineru_tier": "standard", "mineru_ocr_mode": "auto", "no_layout": False, "limit_pages": 20}},
]

BUILTIN_PRESET_IDS = frozenset({"scan", "modern", "sample", "custom"})
_CUSTOM_PRESET_BASE = {
    "id": "custom",
    "name": "自定义",
    "description": "自由组合文字层、保守修改、版面还原与高级参数",
    "builtin": False,
    "params": {
        "text_layer": "off",
        "conservative_fix": False,
        "clean_typography": True,
        "mineru_tier": "standard",
        "mineru_ocr_mode": "auto",
        "no_layout": False,
    },
}
_PRESETS_LOCK = threading.Lock()
_RE_PRESET_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_ALLOWED_PRESET_PARAM_KEYS = (
    "ocr_engine", "mineru_tier", "mineru_ocr_mode", "text_layer", "conservative_fix",
    "clean_typography", "no_layout", "dpi", "device", "model",
    "limit_pages", "procs", "toc_depth",
)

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
RE_ETA = re.compile(r"预计剩余\s+([\d.]+)\s*(s|秒|m|分|分钟)")
RE_MINERU_RUN = re.compile(r"page_count\s*=\s*(\d+)")
RE_MINERU_WINDOW = re.compile(
    r"Hybrid\s+processing\s+window\s+(\d+)\s*/\s*(\d+)\s*:\s*pages\s+(\d+)\s*-\s*(\d+)\s*/\s*(\d+)"
)
RE_TQDM_PHASE = re.compile(
    r"(Layout Predict|MFD Predict|MFR Predict|Table Predict|VLM Predict|OCR-det|OCR-rec|\w+\s+Predict)"
    r":\s*(\d+)%\|[^|\r\n]*\|\s*(\d+)\s*/\s*(\d+)"
)
_MINERU_PHASE_RANGES = {
    "Layout Predict": (0.00, 0.20),
    "MFD Predict": (0.20, 0.30),
    "MFR Predict": (0.20, 0.30),
    "Table Predict": (0.20, 0.30),
    "VLM Predict": (0.20, 0.70),
    "OCR-det": (0.70, 0.85),
    "OCR-rec": (0.85, 0.98),
}
_DISK_POLL_DIRS = {
    "render": (("pages", ".png"),),
    "textlayer": (("ocr_text", ".png.json"),),
    "ocr": (("ocr_mineru", ".png.json"), ("ocr", ".png.json")),
    "repair": (("ocr_fix", ".png.json"),),
    "layout": (("ocr_layout", ".png.json"),),
}


def _parse_eta_seconds(line):
    m = RE_ETA.search(line or "")
    if not m:
        return None
    try:
        val = float(m.group(1))
    except ValueError:
        return None
    unit = m.group(2)
    if unit in ("m", "分", "分钟"):
        val *= 60.0
    if val < 0:
        return None
    return round(val, 1)


class StageProgressParser(object):
    """纯进度解析器：支持常规页进度/ETA 以及 MinerU 多窗口 + tqdm 子阶段。"""

    def __init__(self, stage=""):
        self.reset(stage)

    def reset(self, stage=""):
        self.stage = stage or ""
        self.percent = 0.0
        self.page = 0
        self.total = 0
        self.eta_seconds = None
        self.total_pages = 0
        self.win_start = 0
        self.win_end = 0
        self.win_idx = 0
        self.win_total = 0
        self.last_kind = ""

    def feed(self, line):
        """解析一行日志。有进度更新时返回 (percent, page, total, eta_seconds)，否则 None。"""
        s = line or ""
        if not self.stage:
            return None

        m = RE_PAGE_PROGRESS.search(s)
        if m:
            try:
                page, total = int(m.group(1)), int(m.group(2))
            except ValueError:
                return None
            if total <= 0:
                return None
            eta = _parse_eta_seconds(s)
            pct = round(min(100.0, 100.0 * page / total), 1)
            self.page = page
            self.total = total
            self.percent = pct
            self.eta_seconds = eta
            self.last_kind = "page"
            return (self.percent, self.page, self.total, self.eta_seconds)

        if self.stage != "ocr":
            return None

        mw = RE_MINERU_WINDOW.search(s)
        if mw:
            try:
                w_idx, w_tot, w_start, w_end, tot = (int(mw.group(i)) for i in range(1, 6))
            except ValueError:
                return None
            if tot <= 0 or w_start <= 0 or w_end < w_start:
                return None
            self.win_idx = w_idx
            self.win_total = w_tot
            self.win_start = w_start
            self.win_end = w_end
            self.total_pages = tot
            self.total = tot
            done_before = max(0, w_start - 1)
            pct = min(99.5, round(100.0 * done_before / tot, 1))
            if pct >= self.percent:
                self.percent = pct
            if done_before > self.page:
                self.page = done_before
            self.last_kind = "mineru_window"
            return (self.percent, self.page, self.total, self.eta_seconds)

        mr = RE_MINERU_RUN.search(s)
        if mr:
            try:
                tot = int(mr.group(1))
            except ValueError:
                return None
            if tot > 0:
                self.total_pages = tot
                if not self.total:
                    self.total = tot
            return None

        mt = RE_TQDM_PHASE.search(s)
        if mt and self.total_pages > 0:
            phase = mt.group(1)
            try:
                cur_n, tot_n = int(mt.group(3)), int(mt.group(4))
            except ValueError:
                return None
            if tot_n <= 0:
                return None
            ratio = max(0.0, min(1.0, cur_n / float(tot_n)))
            lo, hi = _MINERU_PHASE_RANGES.get(phase, (0.00, 0.95))
            w_frac = lo + (hi - lo) * ratio
            if self.win_start > 0 and self.win_end >= self.win_start:
                w_start, w_end = self.win_start, self.win_end
            else:
                w_start, w_end = 1, self.total_pages
            est_pages = (w_start - 1) + (w_end - w_start + 1) * w_frac
            pct = min(99.5, round(100.0 * est_pages / self.total_pages, 1))
            est_int = min(self.total_pages, int(est_pages))
            self.total = self.total_pages
            if pct > self.percent:
                self.percent = pct
            if est_int > self.page:
                self.page = est_int
            self.last_kind = "tqdm"
            return (self.percent, self.page, self.total, self.eta_seconds)

        return None


def _argv_int_opt(argv, flag):
    items = [str(x) for x in (argv or ())]
    for i, tok in enumerate(items):
        if tok == flag and i + 1 < len(items):
            try:
                return int(items[i + 1])
            except ValueError:
                return 0
        if tok.startswith(flag + "="):
            try:
                return int(tok.split("=", 1)[1])
            except ValueError:
                return 0
    return 0


def _count_files(directory, suffix, min_mtime=None):
    if not os.path.isdir(directory):
        return 0
    suf = suffix.lower()
    n = 0
    try:
        with os.scandir(directory) as it:
            for entry in it:
                if not entry.name.lower().endswith(suf):
                    continue
                if min_mtime is not None:
                    try:
                        if entry.stat().st_mtime < min_mtime:
                            continue
                    except OSError:
                        continue
                n += 1
    except OSError:
        return 0
    return n


def _poll_stage_disk_progress(run_root, stage, argv, stage_started):
    """读取当前阶段磁盘产物计数与目标总页数，返回 (count, expected_total)。"""
    specs = _DISK_POLL_DIRS.get(stage)
    if not specs or not run_root or not os.path.isdir(run_root):
        return (0, 0)
    import manifest as mf

    work = paths.work_dir(run_root)
    doc = mf.read(run_root) or {}
    inp_pages = int((doc.get("input") or {}).get("pages") or 0)
    limit = _argv_int_opt(argv, "--limit-pages")
    if limit <= 0:
        limit = int((doc.get("params") or {}).get("limit_pages") or 0)

    expected = inp_pages
    if limit > 0:
        expected = min(expected, limit) if expected > 0 else limit
    if stage != "render":
        rendered = _count_files(os.path.join(work, "pages"), ".png")
        if rendered > 0:
            expected = rendered

    is_force = "--force" in [str(x) for x in (argv or ())]
    min_mtime = (float(stage_started) - 1.0) if (is_force and stage_started) else None

    count = 0
    for subdir, suffix in specs:
        c = _count_files(os.path.join(work, subdir), suffix, min_mtime=min_mtime)
        if c > count:
            count = c
    return (count, expected)


def _server_attr(name, default):
    for mod_name in ("webui.server", "server"):
        mod = sys.modules.get(mod_name)
        if mod is not None and hasattr(mod, name):
            return getattr(mod, name)
    return default


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _presets_path(data_root=None):
    base = data_root or _server_attr("ROOT", ROOT)
    return os.path.join(base, "presets.json")


def _normalize_preset_params(raw_params):
    if raw_params is None:
        raw_params = {}
    if not isinstance(raw_params, dict):
        raise ValueError("params 必须是对象")
    out = {}
    for k in _ALLOWED_PRESET_PARAM_KEYS:
        if k not in raw_params or raw_params[k] is None or raw_params[k] == "":
            continue
        v = raw_params[k]
        if k in ("conservative_fix", "clean_typography", "no_layout"):
            out[k] = bool(v)
        elif k == "ocr_engine":
            sv = str(v).strip()
            if sv not in ("auto", "mineru", "rapidocr"):
                raise ValueError("不支持的 ocr_engine：%r" % (sv,))
            out[k] = sv
        elif k == "mineru_tier":
            sv = str(v).strip()
            if sv not in ("flash", "basic", "standard", "advanced"):
                raise ValueError("不支持的 mineru_tier：%r" % (sv,))
            out[k] = sv
        elif k == "mineru_ocr_mode":
            sv = str(v).strip()
            if sv not in ("auto", "terms", "ocr"):
                raise ValueError("不支持的 mineru_ocr_mode：%r" % (sv,))
            out[k] = sv
        elif k == "text_layer":
            sv = str(v).strip()
            if sv not in ("off", "verify", "only"):
                raise ValueError("不支持的 text_layer：%r" % (sv,))
            out[k] = sv
        elif k == "device":
            sv = str(v).strip()
            if sv not in ("auto", "cpu", "dml", "cuda"):
                raise ValueError("不支持的 device：%r" % (sv,))
            out[k] = sv
        elif k == "model":
            sv = str(v).strip()
            if sv not in ("small", "medium", "server"):
                raise ValueError("不支持的 model：%r" % (sv,))
            out[k] = sv
        elif k == "dpi":
            try:
                iv = int(v)
            except (TypeError, ValueError):
                raise ValueError("dpi 必须是 72-600 的整数")
            if iv < 72 or iv > 600:
                raise ValueError("dpi 必须是 72-600 的整数")
            out[k] = iv
        elif k == "limit_pages":
            try:
                iv = int(v)
            except (TypeError, ValueError):
                raise ValueError("limit_pages 必须是正整数")
            if iv <= 0:
                continue
            out[k] = iv
        elif k == "procs":
            try:
                iv = int(v)
            except (TypeError, ValueError):
                raise ValueError("procs 必须是 1-64 的整数")
            if iv < 1 or iv > 64:
                raise ValueError("procs 必须是 1-64 的整数")
            out[k] = iv
        elif k == "toc_depth":
            try:
                iv = int(v)
            except (TypeError, ValueError):
                raise ValueError("toc_depth 必须是 1-6 的整数")
            if iv < 1 or iv > 6:
                raise ValueError("toc_depth 必须是 1-6 的整数")
            out[k] = iv
    return out


def _read_custom_presets(data_root=None):
    fp = _presets_path(data_root)
    if not os.path.isfile(fp):
        return []
    try:
        raw = jsonio.read(fp)
    except (ValueError, OSError):
        return []
    if not isinstance(raw, list):
        return []
    items = []
    seen = set(BUILTIN_PRESET_IDS)
    for it in raw:
        if not isinstance(it, dict):
            continue
        pid = str(it.get("id") or "").strip()
        name = str(it.get("name") or "").strip()
        if not pid or not name or pid in seen or not _RE_PRESET_ID.match(pid):
            continue
        try:
            params = _normalize_preset_params(it.get("params") or {})
        except ValueError:
            continue
        seen.add(pid)
        items.append({
            "id": pid,
            "name": name[:40],
            "description": str(it.get("description") or "").strip()[:200],
            "builtin": False,
            "params": params,
        })
    return items


def all_presets(data_root=None):
    """返回内置预设（builtin=True）+ <data_root>/presets.json 中的自定义预设（builtin=False）。"""
    out = [
        {"id": p["id"], "name": p["name"], "description": p["description"],
         "builtin": True, "params": dict(p["params"])}
        for p in PRESETS
    ]
    out.extend(_read_custom_presets(data_root))
    return out


def preset_of(pid, data_root=None):
    for p in PRESETS:
        if p["id"] == pid:
            return p
    if pid == "custom":
        return {"id": _CUSTOM_PRESET_BASE["id"],
                "name": _CUSTOM_PRESET_BASE["name"],
                "description": _CUSTOM_PRESET_BASE["description"],
                "builtin": False,
                "params": dict(_CUSTOM_PRESET_BASE["params"])}
    for p in _read_custom_presets(data_root):
        if p["id"] == pid:
            return p
    return None


def save_custom_preset(data_root, body):
    """校验并原子保存一个自定义命名方案至 <data_root>/presets.json。"""
    import uuid

    if not isinstance(body, dict):
        raise ValueError("请求体必须是 JSON 对象")
    name = str(body.get("name") or "").strip()
    if not name:
        raise ValueError("方案名称不能为空")
    if len(name) > 40:
        raise ValueError("方案名称不能超过 40 个字符")
    desc = str(body.get("description") or "").strip()
    if len(desc) > 200:
        raise ValueError("方案说明不能超过 200 个字符")
    pid = str(body.get("id") or "").strip().lower()
    if not pid:
        pid = "custom-" + uuid.uuid4().hex[:6]
    if pid in BUILTIN_PRESET_IDS:
        raise ValueError("不能覆盖内置方案 ID：%s" % pid)
    if not _RE_PRESET_ID.match(pid):
        raise ValueError("方案 ID 仅支持小写字母、数字、连字符和下划线：%r" % (pid,))
    params = _normalize_preset_params(body.get("params") or {})
    entry = {
        "id": pid,
        "name": name,
        "description": desc,
        "builtin": False,
        "params": params,
    }
    with _PRESETS_LOCK:
        items = _read_custom_presets(data_root)
        replaced = False
        for i, it in enumerate(items):
            if it["id"] == pid:
                items[i] = entry
                replaced = True
                break
        if not replaced:
            items.append(entry)
        base = data_root or _server_attr("ROOT", ROOT)
        os.makedirs(base, exist_ok=True)
        jsonio.write(_presets_path(base), items, indent=1)
    return entry


def delete_custom_preset(data_root, preset_id):
    """删除自定义方案。尝试删除内置方案抛 ValueError；不存在返回 False。"""
    pid = str(preset_id or "").strip().lower()
    if pid in BUILTIN_PRESET_IDS:
        raise ValueError("不能删除内置方案：%s" % pid)
    with _PRESETS_LOCK:
        items = _read_custom_presets(data_root)
        kept = [it for it in items if it["id"] != pid]
        if len(kept) == len(items):
            return False
        base = data_root or _server_attr("ROOT", ROOT)
        os.makedirs(base, exist_ok=True)
        jsonio.write(_presets_path(base), kept, indent=1)
    return True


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
        self.cur_eta = None
        self.stage_started = self.started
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
            "eta_seconds": self.cur_eta,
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

    def start_if_idle(self, run_id, argv, stages):
        """原子检查并启动 job：同一 run 已有 running 作业时返回 None（消除 TOCTOU）。"""
        # 兼容单测对 HUB.start 的 patch（instance 属性覆盖或 mock.patch.object）
        if getattr(self.start, "__func__", None) is not Hub.start:
            if self.running_of(run_id):
                return None
            return self.start(run_id, argv, stages)
        with self.lock:
            cur_id = self.by_run.get(run_id)
            cur = self.jobs.get(cur_id) if cur_id else None
            if cur is not None and cur.status == "running":
                return None
            self.seq += 1
            j = Job("job-%d" % self.seq, run_id, stages, argv)
            self.jobs[j.id] = j
            self.by_run[run_id] = j.id
            self.last_by_run[run_id] = j.id
        srv = sys.modules.get("webui.server") or sys.modules.get("server")
        rec_fn = getattr(srv, "record_command", record_command) if srv else record_command
        rec_fn(run_id, argv, stages, j.id)
        t = threading.Thread(target=self._run, args=(j,), daemon=True)
        t.start()
        return j

    def _run(self, j):
        repo_root = _server_attr("ROOT", ROOT)
        inject_bundled_runtime_path()
        expected = _ALL_STAGE_ORDER if j.stages == ["all"] else tuple(j.stages)
        cur = expected[0] if expected else ""
        parser = StageProgressParser(cur)
        last_push_at = 0.0
        last_push_pct = -1.0
        last_push_page = -1
        with j.lock:
            j.cur_stage = cur
            j.cur_percent = 0.0
            j.cur_page = 0
            j.cur_total = 0
            j.cur_eta = None
            j.stage_started = time.time()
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
                                 "eta_seconds": j.cur_eta, "page": j.cur_page, "total": j.cur_total})
            j.push("job", {"job_id": j.id, "status": j.status, "rc": j.rc})
            return
        with self.lock:
            j.proc = proc
            killed_early = (j.status == "killed")
        if killed_early:
            from bookflow_lib.env import kill_tree
            kill_tree(proc)
            return
        if cur:
            j.push("stage", {"stage": cur, "status": "running", "percent": 0.0,
                             "eta_seconds": None, "page": 0, "total": 0})
        run_root = runs.resolve(j.run_id, repo_root)
        stop_poll = threading.Event()
        poller = None

        def _disk_poller():
            while not stop_poll.wait(1.0):
                if j.status != "running":
                    return
                with j.lock:
                    st_name = j.cur_stage
                    st_started = j.stage_started
                if st_name not in _DISK_POLL_DIRS:
                    continue
                cnt, exp_tot = _poll_stage_disk_progress(run_root, st_name, j.argv, st_started)
                if cnt <= 0:
                    continue
                emit = None
                with j.lock:
                    if j.status != "running" or j.cur_stage != st_name:
                        continue
                    if exp_tot > 0:
                        pct = min(99.9, round(100.0 * cnt / exp_tot, 1))
                        if cnt > j.cur_page or pct > j.cur_percent or (j.cur_total == 0 and exp_tot > 0):
                            j.cur_page = max(j.cur_page, min(cnt, exp_tot))
                            j.cur_total = exp_tot
                            j.cur_percent = max(j.cur_percent, pct)
                            emit = {"stage": st_name, "status": "running",
                                    "percent": j.cur_percent, "eta_seconds": j.cur_eta,
                                    "page": j.cur_page, "total": j.cur_total}
                    elif cnt > j.cur_page and j.cur_total == 0:
                        j.cur_page = cnt
                        emit = {"stage": st_name, "status": "running",
                                "percent": j.cur_percent, "eta_seconds": j.cur_eta,
                                "page": j.cur_page, "total": 0}
                if emit is not None:
                    j.push("stage", emit)

        if run_root and os.path.isdir(run_root):
            poller = threading.Thread(target=_disk_poller, daemon=True)
            poller.start()

        try:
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
                            with j.lock:
                                done_page = j.cur_total or j.cur_page
                                done_total = j.cur_total
                            j.push("stage", {"stage": cur, "status": "ok", "percent": 100.0,
                                             "eta_seconds": None, "page": done_page, "total": done_total})
                        cur = hint
                        parser.reset(cur)
                        last_push_at = 0.0
                        last_push_pct = -1.0
                        last_push_page = -1
                        with j.lock:
                            j.cur_stage = cur
                            j.cur_percent = 0.0
                            j.cur_page = 0
                            j.cur_total = 0
                            j.cur_eta = None
                            j.stage_started = time.time()
                        j.push("stage", {"stage": cur, "status": "running", "percent": 0.0,
                                         "eta_seconds": None, "page": 0, "total": 0})
                parsed = parser.feed(line)
                if parsed and cur:
                    pct, page, total, eta = parsed
                    now_ts = time.time()
                    should_push = (
                        parser.last_kind != "tqdm"
                        or page != last_push_page
                        or (pct - last_push_pct) >= 0.5
                        or (now_ts - last_push_at) >= 1.0
                    )
                    with j.lock:
                        if parser.last_kind == "tqdm":
                            if total > 0 and j.cur_total == 0:
                                j.cur_total = total
                            if page > j.cur_page:
                                j.cur_page = page
                            if pct > j.cur_percent:
                                j.cur_percent = pct
                            eff_pct, eff_page, eff_tot, eff_eta = (
                                j.cur_percent, j.cur_page, j.cur_total or total, j.cur_eta
                            )
                        else:
                            j.cur_page = page
                            j.cur_total = total
                            j.cur_percent = max(j.cur_percent, pct) if parser.last_kind == "mineru_window" else pct
                            j.cur_eta = eta
                            eff_pct, eff_page, eff_tot, eff_eta = (
                                j.cur_percent, j.cur_page, j.cur_total, j.cur_eta
                            )
                    if should_push:
                        last_push_at = now_ts
                        last_push_pct = eff_pct
                        last_push_page = eff_page
                        j.push("stage", {"stage": cur, "status": "running",
                                         "percent": eff_pct,
                                         "eta_seconds": eff_eta,
                                         "page": eff_page, "total": eff_tot})
            rc = proc.wait()
        finally:
            stop_poll.set()
            if poller is not None:
                poller.join(timeout=2.0)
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
        with self.lock:
            jid = self.by_run.get(run_id)
            j = self.jobs.get(jid) if jid else None
            if not j or j.status != "running":
                return False
            proc = j.proc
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
