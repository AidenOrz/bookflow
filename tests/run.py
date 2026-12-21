#!/usr/bin/env python
"""tests/run.py — bookflow 统一测试入口（统一输出 + 快慢分级）。

用法示例：
  python -X utf8 tests/run.py                 # 默认跑全部用例（缓冲噪音，失败才吐日志）
  python -X utf8 tests/run.py --fast          # 只跑快速单元测试（跳过 HTTP/CLI/PIL 慢测）
  python -X utf8 tests/run.py --slow          # 只跑慢速集成与边界用例
  python -X utf8 tests/run.py --fast --json   # 机器可读 JSON 输出（stdout 只有一份 JSON）
  python -X utf8 tests/run.py tests.test_lease -v
"""
import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
import warnings

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import stdio                            # noqa: E402
from tests._tiers import FAST, SLOW, iter_tests, tier_of  # noqa: E402


def _normalize_target(target):
    """把文件路径或短模块名规整为 unittest 可加载的点分路径。"""
    s = str(target or "").strip()
    if not s:
        return s
    norm = s.replace("\\", "/")
    if norm.endswith(".py") and ("/" in norm or os.path.exists(os.path.join(HERE, norm))):
        norm = norm[:-3]
        if "/" in norm:
            return norm.strip("/").replace("/", ".")
        return "tests." + norm
    if "." not in s and os.path.exists(os.path.join(HERE, s + ".py")):
        return "tests." + s
    return s


def _load_suite(targets):
    """加载待筛选的测试套，返回 (suite, loader_errors)。"""
    loader = unittest.TestLoader()
    if not targets:
        suite = loader.discover(start_dir=HERE, top_level_dir=ROOT)
        return suite, list(loader.errors)
    suite = unittest.TestSuite()
    errors = []
    for raw in targets:
        name = _normalize_target(raw)
        try:
            suite.addTests(loader.loadTestsFromName(name))
        except Exception as exc:
            errors.append("%s: %s" % (raw, exc))
        errors.extend(loader.errors)
        loader.errors.clear()
    return suite, errors


def _matches_patterns(test_id, patterns):
    """按 -k 子串过滤（大小写不敏感，命中任一即保留）。"""
    if not patterns:
        return True
    low = test_id.lower()
    return any(p in low for p in patterns)


def _select_tests(suite, mode, patterns):
    """按模式（fast/slow/all）与 -k 过滤出待运行用例。"""
    tier_counts = {FAST: 0, SLOW: 0}
    selected = []
    for test in iter_tests(suite):
        if not _matches_patterns(test.id(), patterns):
            continue
        tier = tier_of(test)
        tier_counts[tier] = tier_counts.get(tier, 0) + 1
        if mode == "all" or tier == mode:
            selected.append(test)
    return selected, tier_counts


def _module_of(test):
    mod = getattr(test.__class__, "__module__", "") or "unknown"
    return mod[6:] if mod.startswith("tests.") else mod


class UnifiedResult(unittest.TestResult):
    """统一缓冲输出 + 逐模块/逐用例耗时统计的 TestResult。"""

    def __init__(self, stream=None, verbose=False, buffer=True):
        super().__init__(stream=stream, descriptions=False, verbosity=0)
        self.buffer = bool(buffer)
        self._out = stream
        self._verbose = bool(verbose)
        self._t0 = 0.0
        self._col = 0
        self.modules = {}
        self.failure_records = []
        self.skipped_records = []

    def _mod_rec(self, test):
        name = _module_of(test)
        rec = self.modules.get(name)
        if rec is None:
            rec = {"module": name, "ran": 0, "passed": 0,
                   "failed": 0, "errors": 0, "skipped": 0, "elapsed_s": 0.0}
            self.modules[name] = rec
        return rec

    def _captured(self):
        out = self._stdout_buffer.getvalue() if self._stdout_buffer else ""
        err = self._stderr_buffer.getvalue() if self._stderr_buffer else ""
        return out, err

    def _restoreStdout(self):
        # 接管失败时的缓冲回放：统一汇总阶段展示，避免测试执行途中错乱插队。
        self._mirrorOutput = False
        super()._restoreStdout()

    def startTest(self, test):
        super().startTest(test)
        self._t0 = time.perf_counter()

    def stopTest(self, test):
        dt = time.perf_counter() - self._t0
        rec = self._mod_rec(test)
        rec["ran"] += 1
        rec["elapsed_s"] += dt
        super().stopTest(test)

    def _dot(self, ch):
        if self._out is None or self._verbose:
            return
        self._out.write(ch)
        self._col += 1
        if self._col >= 72:
            self._out.write("\n")
            self._col = 0
        self._out.flush()

    def _emit_line(self, label, test, note=""):
        if self._out is None or not self._verbose:
            return
        dt = time.perf_counter() - self._t0
        tail = (" — " + note) if note else ""
        self._out.write("  [%s] %s (%.3fs)%s\n" % (label, test.id(), dt, tail))
        self._out.flush()

    def addSuccess(self, test):
        super().addSuccess(test)
        self._mod_rec(test)["passed"] += 1
        self._dot(".")
        self._emit_line("PASS", test)

    def addFailure(self, test, err):
        out, err_txt = self._captured()
        super().addFailure(test, err)
        self._mod_rec(test)["failed"] += 1
        self.failure_records.append({
            "kind": "FAIL",
            "id": test.id(),
            "traceback": self.failures[-1][1],
            "stdout": out,
            "stderr": err_txt,
        })
        self._dot("F")
        self._emit_line("FAIL", test)

    def addError(self, test, err):
        out, err_txt = self._captured()
        super().addError(test, err)
        self._mod_rec(test)["errors"] += 1
        self.failure_records.append({
            "kind": "ERROR",
            "id": test.id(),
            "traceback": self.errors[-1][1],
            "stdout": out,
            "stderr": err_txt,
        })
        self._dot("E")
        self._emit_line("ERR ", test)

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is None:
            return
        out, err_txt = self._captured()
        is_fail = issubclass(err[0], test.failureException)
        rec = self._mod_rec(test)
        if is_fail:
            rec["failed"] += 1
            tb = self.failures[-1][1]
            kind = "FAIL"
            self._dot("F")
        else:
            rec["errors"] += 1
            tb = self.errors[-1][1]
            kind = "ERROR"
            self._dot("E")
        self.failure_records.append({
            "kind": kind,
            "id": subtest.id(),
            "traceback": tb,
            "stdout": out,
            "stderr": err_txt,
        })
        self._emit_line(kind, subtest)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._mod_rec(test)["skipped"] += 1
        self.skipped_records.append({"id": test.id(), "reason": str(reason or "")})
        self._dot("s")
        self._emit_line("SKIP", test, str(reason or ""))

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self._mod_rec(test)["passed"] += 1
        self._dot("x")
        self._emit_line("XFAIL", test)

    def addUnexpectedSuccess(self, test):
        out, err_txt = self._captured()
        super().addUnexpectedSuccess(test)
        self._mod_rec(test)["failed"] += 1
        self.failure_records.append({
            "kind": "UNEXPECTED_SUCCESS",
            "id": test.id(),
            "traceback": "测试标记为 expectedFailure 但实际通过",
            "stdout": out,
            "stderr": err_txt,
        })
        self._dot("u")
        self._emit_line("XPASS", test)


def _plan_modules(selected):
    counts = {}
    for test in selected:
        m = _module_of(test)
        counts[m] = counts.get(m, 0) + 1
    return [{"module": m, "count": counts[m]} for m in sorted(counts)]


def _build_report(mode, selected, tier_counts, result, elapsed_s, top_n):
    mods = []
    for rec in result.modules.values():
        item = dict(rec)
        item["elapsed_s"] = round(item["elapsed_s"], 3)
        mods.append(item)
    slowest = sorted(mods, key=lambda x: -x["elapsed_s"])[:max(0, int(top_n))]
    passed = sum(m["passed"] for m in mods)
    failed = len(result.failures) + len(result.unexpectedSuccesses)
    errors = len(result.errors)
    skipped = len(result.skipped)
    return {
        "schema": "bookflow.test_run",
        "mode": mode,
        "ok": bool(result.wasSuccessful() and len(selected) > 0),
        "total": len(selected),
        "ran": result.testsRun,
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
        "tier_counts": tier_counts,
        "elapsed_s": round(elapsed_s, 3),
        "modules": mods,
        "slowest": slowest,
        "failures": result.failure_records,
    }


def _print_human(report, out, top_n):
    for f in report["failures"]:
        out.write("\n" + "=" * 72 + "\n")
        out.write("%s: %s\n" % (f["kind"], f["id"]))
        out.write("-" * 72 + "\n")
        out.write(f["traceback"])
        if f["stdout"].strip():
            out.write("--- captured stdout ---\n" + f["stdout"].rstrip() + "\n")
        if f["stderr"].strip():
            out.write("--- captured stderr ---\n" + f["stderr"].rstrip() + "\n")

    status = "OK" if report["ok"] else "FAILED"
    out.write("\n" + "-" * 72 + "\n")
    out.write("[%s] %s: %d passed, %d failed, %d errors, %d skipped  (共 %d 条, %.2fs)\n"
              % (report["mode"], status, report["passed"], report["failed"],
                 report["errors"], report["skipped"], report["ran"], report["elapsed_s"]))
    tc = report["tier_counts"]
    out.write("分层统计: fast=%d | slow=%d\n" % (tc.get(FAST, 0), tc.get(SLOW, 0)))
    if top_n > 0 and report["slowest"]:
        top_str = " | ".join("%s %.2fs (%d)" % (m["module"], m["elapsed_s"], m["ran"])
                             for m in report["slowest"])
        out.write("最慢模块: %s\n" % top_str)


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="python tests/run.py",
        description="bookflow 统一测试入口（统一输出 + 快慢分级）",
    )
    tier = p.add_mutually_exclusive_group()
    tier.add_argument("--fast", action="store_true",
                      help="只跑快速单元测试（跳过 @slow 的 HTTP / CLI / 重型图像用例）")
    tier.add_argument("--slow", action="store_true",
                      help="只跑 @slow 慢速集成用例")
    tier.add_argument("--all", action="store_true",
                      help="跑全部用例（默认）")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="逐条打印测试状态与单条耗时")
    p.add_argument("--raw", action="store_true",
                   help="不缓冲被测用例的 stdout/stderr（排障查看实时日志）")
    p.add_argument("--json", action="store_true",
                   help="stdout 只输出一份结构化 JSON 报告")
    p.add_argument("--top", type=int, default=5,
                   help="汇总显示最慢的前 N 个模块（默认 5，0 表示关闭）")
    p.add_argument("--list", action="store_true",
                   help="只列出匹配到的模块与分层统计，不实际运行")
    p.add_argument("--gate", action="store_true",
                   help="运行本地四项质量门禁（mypy + node --check + bench + --fast）")
    p.add_argument("--no-strict", action="store_true",
                   help="关闭测试期 BOOKFLOW_STRICT=1 与 ResourceWarning 转错")
    p.add_argument("-k", "--keyword", action="append", default=[],
                   help="按测试 ID 关键字过滤（可重复传入）")
    p.add_argument("targets", nargs="*",
                   help="可选：指定模块或用例名（如 test_lease / tests.test_webui）")
    return p.parse_args(argv)


_GATE_MYPY_FILES = (
    "contracts.py",
    "page_id.py",
    "pagedoc.py",
    "manifest.py",
    "imaging.py",
    "runtime_guard.py",
    "decisions_core/schema.py",
    "decisions_core/store.py",
    "bookflow_lib/sources.py",
    "bookflow_lib/textlayer_ops.py",
)


def _run_gate_mypy():
    t0 = time.perf_counter()
    if not importlib.util.find_spec("mypy"):
        return {"name": "mypy", "ok": True, "skipped": True, "elapsed_s": 0.0, "detail": "未安装 mypy，跳过"}
    cmd = [sys.executable, "-m", "mypy", "--config-file", os.path.join(ROOT, "mypy.ini"),
           *[os.path.join(ROOT, f) for f in _GATE_MYPY_FILES]]
    cp = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    dt = round(time.perf_counter() - t0, 3)
    out = (cp.stdout + "\n" + cp.stderr).strip()
    return {"name": "mypy", "ok": cp.returncode == 0, "skipped": False, "elapsed_s": dt,
            "detail": out.splitlines()[-1] if out else ("ok" if cp.returncode == 0 else "failed")}


def _run_gate_node_check():
    t0 = time.perf_counter()
    node = shutil.which("node")
    if not node:
        return {"name": "node_check", "ok": True, "skipped": True, "elapsed_s": 0.0, "detail": "未安装 node，跳过"}
    js_root = os.path.join(ROOT, "webui", "static", "js")
    js_files = []
    for dp, _dn, fn in os.walk(js_root):
        for f in sorted(fn):
            if f.endswith(".js"):
                js_files.append(os.path.join(dp, f))
    for fp in js_files:
        cp = subprocess.run([node, "--check", fp], cwd=ROOT, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=30)
        if cp.returncode != 0:
            dt = round(time.perf_counter() - t0, 3)
            return {"name": "node_check", "ok": False, "skipped": False, "elapsed_s": dt,
                    "detail": "%s: %s" % (os.path.relpath(fp, ROOT), (cp.stderr or cp.stdout).strip())}
    dt = round(time.perf_counter() - t0, 3)
    return {"name": "node_check", "ok": True, "skipped": False, "elapsed_s": dt,
            "detail": "%d JS files OK" % len(js_files)}


def _run_gate_bench():
    t0 = time.perf_counter()
    cp = subprocess.run([sys.executable, os.path.join(ROOT, "bench.py"), "--fixture", "--json"],
                        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    dt = round(time.perf_counter() - t0, 3)
    if cp.returncode != 0:
        return {"name": "bench", "ok": False, "skipped": False, "elapsed_s": dt,
                "detail": (cp.stderr or cp.stdout).strip()[:300]}
    try:
        doc = json.loads(cp.stdout)
        errs = int((doc.get("epub") or {}).get("validate_errors", -1))
        ok = errs == 0
        detail = "validate_errors=%d sha256=%s" % (errs, str(doc.get("book_md_sha256") or "")[:12])
    except Exception as exc:
        ok = False
        detail = "JSON 解析失败：%s" % exc
    return {"name": "bench", "ok": ok, "skipped": False, "elapsed_s": dt, "detail": detail}


def _run_gate(args, patterns):
    t_all = time.perf_counter()
    checks = [_run_gate_mypy(), _run_gate_node_check(), _run_gate_bench()]

    suite, load_errors = _load_suite(args.targets)
    if load_errors:
        checks.append({"name": "tests_fast", "ok": False, "skipped": False, "elapsed_s": 0.0,
                       "detail": "; ".join(load_errors)})
    else:
        selected, tier_counts = _select_tests(suite, FAST, patterns)
        human_out = None if args.json else sys.stdout
        buffer = True if args.json else (not args.raw)
        result = UnifiedResult(stream=human_out, verbose=args.verbose, buffer=buffer)
        t0 = time.perf_counter()
        _run_with_strict_env(unittest.TestSuite(selected), result, strict=not args.no_strict)
        elapsed_s = time.perf_counter() - t0
        rep = _build_report(FAST, selected, tier_counts, result, elapsed_s, args.top)
        if not args.json:
            _print_human(rep, sys.stdout, args.top)
        checks.append({
            "name": "tests_fast",
            "ok": rep["ok"],
            "skipped": False,
            "elapsed_s": rep["elapsed_s"],
            "detail": "%d passed, %d failed, %d errors, %d skipped"
                      % (rep["passed"], rep["failed"], rep["errors"], rep["skipped"]),
        })

    all_ok = all(c["ok"] for c in checks)
    gate_doc = {
        "schema": "bookflow.gate",
        "ok": all_ok,
        "elapsed_s": round(time.perf_counter() - t_all, 3),
        "checks": checks,
    }
    if args.json:
        sys.stdout.write(json.dumps(gate_doc, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write("\n=== 质量门禁汇总 (%s, %.2fs) ===\n"
                         % ("PASS" if all_ok else "FAIL", gate_doc["elapsed_s"]))
        for c in checks:
            tag = "SKIP" if c["skipped"] else ("OK  " if c["ok"] else "FAIL")
            sys.stdout.write("  [%s] %-12s (%.2fs) %s\n" % (tag, c["name"], c["elapsed_s"], c["detail"]))
    return 0 if all_ok else 1


def _run_with_strict_env(run_suite, result, strict=True):
    if not strict:
        return run_suite.run(result)
    prev_strict = os.environ.get("BOOKFLOW_STRICT")
    prev_filters = list(warnings.filters)
    os.environ.setdefault("BOOKFLOW_STRICT", "1")
    warnings.simplefilter("error", ResourceWarning)
    try:
        return run_suite.run(result)
    finally:
        warnings.filters[:] = prev_filters
        if prev_strict is None:
            os.environ.pop("BOOKFLOW_STRICT", None)
        else:
            os.environ["BOOKFLOW_STRICT"] = prev_strict


def main(argv=None):
    stdio.utf8_stdio()
    args = parse_args(argv)
    mode = FAST if args.fast else (SLOW if args.slow else "all")
    patterns = []
    for kw in args.keyword:
        for part in str(kw).split(","):
            part = part.strip().lower()
            if part:
                patterns.append(part)

    if args.gate:
        return _run_gate(args, patterns)

    suite, load_errors = _load_suite(args.targets)
    if load_errors:
        if args.json:
            sys.stdout.write(json.dumps({
                "schema": "bookflow.test_run", "mode": mode, "ok": False,
                "error": "; ".join(load_errors), "total": 0, "ran": 0,
                "passed": 0, "failed": 0, "errors": len(load_errors),
                "skipped": 0, "tier_counts": {FAST: 0, SLOW: 0},
                "elapsed_s": 0.0, "modules": [], "slowest": [], "failures": [],
            }, ensure_ascii=False, indent=2) + "\n")
        else:
            for e in load_errors:
                sys.stderr.write("加载测试失败：%s\n" % e)
        return 2

    selected, tier_counts = _select_tests(suite, mode, patterns)
    if args.list:
        plan = {
            "schema": "bookflow.test_plan",
            "mode": mode,
            "total": len(selected),
            "tier_counts": tier_counts,
            "modules": _plan_modules(selected),
        }
        if args.json:
            sys.stdout.write(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
        else:
            sys.stdout.write("[%s] 计划执行 %d 条（总匹配：fast=%d, slow=%d）\n"
                             % (mode, len(selected), tier_counts[FAST], tier_counts[SLOW]))
            for m in plan["modules"]:
                sys.stdout.write("  %-26s %3d\n" % (m["module"], m["count"]))
        return 0 if selected else 2

    if not selected:
        msg = "没有匹配到任何测试用例（mode=%s）" % mode
        if args.json:
            sys.stdout.write(json.dumps({
                "schema": "bookflow.test_run", "mode": mode, "ok": False,
                "error": msg, "total": 0, "ran": 0, "passed": 0,
                "failed": 0, "errors": 0, "skipped": 0,
                "tier_counts": tier_counts, "elapsed_s": 0.0,
                "modules": [], "slowest": [], "failures": [],
            }, ensure_ascii=False, indent=2) + "\n")
        else:
            sys.stderr.write(msg + "\n")
        return 2

    human_out = None if args.json else sys.stdout
    run_suite = unittest.TestSuite(selected)
    # --json 时强制缓冲被测输出，保证 stdout 只有最终那一份 JSON
    buffer = True if args.json else (not args.raw)
    result = UnifiedResult(stream=human_out, verbose=args.verbose, buffer=buffer)

    t0 = time.perf_counter()
    _run_with_strict_env(run_suite, result, strict=not args.no_strict)
    elapsed_s = time.perf_counter() - t0

    report = _build_report(mode, selected, tier_counts, result, elapsed_s, args.top)
    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        _print_human(report, sys.stdout, args.top)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
