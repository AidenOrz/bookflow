#!/usr/bin/env python
"""tools/diff_cov.py — 零第三方依赖的增量行动态覆盖率工具（git diff + sys.settrace）。

统计相对 `--base`（默认 `main`）改动过的非测试 `.py` 文件中，可执行新增/修改行的命中率。

用法：
  python tools/diff_cov.py --base main
  python tools/diff_cov.py --base HEAD~1 --json
  python tools/diff_cov.py --base main -- tests/run.py --fast
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import dis
import io
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _collect_code_linenos(code_obj, out: set[int]) -> None:
    for _, ln in dis.findlinestarts(code_obj):
        if ln is not None and ln > 0:
            out.add(int(ln))
    for const in code_obj.co_consts:
        if hasattr(const, "co_code"):
            _collect_code_linenos(const, out)


def executable_lines(path: str) -> set[int]:
    """用标准库 dis/compile 提取文件中所有真实可执行字节码行号。"""
    with open(path, encoding="utf-8") as f:
        src = f.read()
    code = compile(src, path, "exec")
    out: set[int] = set()
    _collect_code_linenos(code, out)
    return out


def parse_git_diff_lines(base: str) -> dict[str, set[int]]:
    """解析 `git diff -U0 <base> -- *.py`，返回 `{abs_norm_path: {1基行号, ...}}`。"""
    cp = subprocess.run(
        ["git", "diff", "-U0", base, "--", "*.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if cp.returncode != 0:
        raise RuntimeError("git diff 失败：%s" % (cp.stderr.strip() or cp.returncode))

    changed: dict[str, set[int]] = collections.defaultdict(set)
    cur_file = ""
    for line in cp.stdout.splitlines():
        if line.startswith("+++ "):
            raw = line[4:].strip()
            if raw == "/dev/null":
                cur_file = ""
                continue
            if raw.startswith("b/"):
                raw = raw[2:]
            rel = raw.replace("\\", "/")
            if rel.startswith("tests/") or rel == "tools/diff_cov.py":
                cur_file = ""
                continue
            full = os.path.join(ROOT, rel)
            cur_file = _norm(full) if os.path.isfile(full) else ""
        elif cur_file and line.startswith("@@ "):
            m = _HUNK_RE.match(line)
            if not m:
                continue
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) is not None else 1
            if count <= 0:
                continue
            for ln in range(start, start + count):
                changed[cur_file].add(ln)
    return dict(changed)


def run_with_trace(target_files: set[str], runner_argv: list[str]) -> tuple[int, dict[str, set[int]]]:
    """只对 `target_files` 启用 line trace 运行测试入口，返回 `(rc, hits)`。"""
    from tests import run as test_run

    hits: dict[str, set[int]] = collections.defaultdict(set)

    def _local_trace(frame, event, _arg):
        if event == "line":
            fn = _norm(frame.f_code.co_filename)
            if fn in target_files:
                hits[fn].add(frame.f_lineno)
        return _local_trace

    def _tracer(frame, event, _arg):
        if event == "call":
            fn = _norm(frame.f_code.co_filename)
            if fn in target_files:
                hits[fn].add(frame.f_lineno)
                return _local_trace
            return None
        return None

    buf_out = io.StringIO()
    buf_err = io.StringIO()
    sys.settrace(_tracer)
    try:
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            rc = test_run.main(runner_argv)
    finally:
        sys.settrace(None)
    return rc, hits


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="增量动态行覆盖率统计（git diff + sys.settrace）")
    ap.add_argument("--base", default="main", help="git diff 基准引用（默认 main）")
    ap.add_argument("--json", action="store_true", help="输出 JSON 报告")
    ap.add_argument("runner_args", nargs="*", help="传给 tests/run.py 的参数（默认 --fast）")
    args = ap.parse_args(argv)

    raw_changed = parse_git_diff_lines(args.base)
    exec_changed: dict[str, set[int]] = {}
    for nf, lines in raw_changed.items():
        ex = executable_lines(nf)
        kept = lines & ex
        if kept:
            exec_changed[nf] = kept

    if not exec_changed:
        out = {"schema": "bookflow.diff_cov", "base": args.base, "files": [],
               "total_lines": 0, "covered_lines": 0, "percent": 100.0}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print("相对 %s 没有可统计的非测试 Python 改动行。" % args.base)
        return 0

    runner_argv = list(args.runner_args) if args.runner_args else ["--fast"]
    if runner_argv and runner_argv[0].endswith("tests/run.py"):
        runner_argv = runner_argv[1:]
    rc, hits = run_with_trace(set(exec_changed), runner_argv)

    rows = []
    tot_all = 0
    tot_hit = 0
    for nf in sorted(exec_changed):
        rel = os.path.relpath(nf, ROOT).replace("\\", "/")
        want = exec_changed[nf]
        got = want & hits.get(nf, set())
        missed = sorted(want - got)
        tot_all += len(want)
        tot_hit += len(got)
        pct = round(100.0 * len(got) / len(want), 1) if want else 100.0
        rows.append({
            "file": rel,
            "changed_exec": len(want),
            "covered": len(got),
            "percent": pct,
            "missed_lines": missed,
        })

    total_pct = round(100.0 * tot_hit / tot_all, 1) if tot_all else 100.0
    report = {
        "schema": "bookflow.diff_cov",
        "base": args.base,
        "test_rc": rc,
        "total_lines": tot_all,
        "covered_lines": tot_hit,
        "percent": total_pct,
        "files": rows,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("增量动态覆盖率（base=%s，test_rc=%d）：%d/%d (%.1f%%)"
              % (args.base, rc, tot_hit, tot_all, total_pct))
        for r in rows:
            miss = (" | 未覆盖行: " + ",".join(str(x) for x in r["missed_lines"][:15])
                    + ("..." if len(r["missed_lines"]) > 15 else "")) if r["missed_lines"] else ""
            print("  %-34s %3d/%-3d (%5.1f%%)%s"
                  % (r["file"], r["covered"], r["changed_exec"], r["percent"], miss))
    return 0


if __name__ == "__main__":
    sys.exit(main())
