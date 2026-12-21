#!/usr/bin/env python
"""tools/diff_cov.py — 增量与核心模块行/分支动态覆盖率工具。

支持双引擎：
- `coverage`（`coverage.py`，`--branch` 统计精确行 + 分支覆盖率；CI 默认可用）
- `trace`（零第三方依赖标准库 `sys.settrace` 兜底，仅统计行覆盖率）

用法：
  python tools/diff_cov.py --base main
  python tools/diff_cov.py --base main --core --markdown -- --fast
  python tools/diff_cov.py --base HEAD~1 --engine trace --json
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import dis
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

CORE_MODULES = (
    "bookflow_lib/sources.py",
    "apply_decisions.py",
    "decisions_core/schema.py",
    "decisions_core/store.py",
    "decisions_core/collab.py",
    "bookflow_lib/stages.py",
    "layout/toc.py",
    "layout/notes.py",
    "page_id.py",
    "manifest.py",
)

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


def resolve_engine(requested: str) -> str:
    """将 auto/coverage/trace 解析为实际使用的引擎名。"""
    has_cov = bool(importlib.util.find_spec("coverage"))
    if requested == "auto":
        return "coverage" if has_cov else "trace"
    if requested == "coverage" and not has_cov:
        raise RuntimeError("已显式指定 --engine coverage，但当前环境未安装 coverage 包")
    return requested


def run_with_trace(target_files: set[str], runner_argv: list[str]) -> tuple[int, dict[str, set[int]]]:
    """零依赖兜底：仅对 `target_files` 启用 line trace 运行测试入口，返回 `(rc, hits)`。"""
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


def run_with_coverage(target_files: set[str], runner_argv: list[str]) -> tuple[int, dict[str, Any]]:
    """使用 coverage.py (--branch) 运行测试并导出 JSON 覆盖报告。"""
    import coverage
    from tests import run as test_run

    targets = sorted(target_files)
    cov = coverage.Coverage(data_file=None, branch=True, include=targets)
    buf_out = io.StringIO()
    buf_err = io.StringIO()
    cov.start()
    try:
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            rc = test_run.main(runner_argv)
    finally:
        cov.stop()
        cov.save()

    fd, tmp_json = tempfile.mkstemp(prefix=".tmp-cov-", suffix=".json")
    os.close(fd)
    try:
        existing = [p for p in targets if os.path.isfile(p)]
        if existing:
            cov.json_report(morfs=existing, outfile=tmp_json)
            with open(tmp_json, encoding="utf-8") as f:
                data = json.load(f)
        else:
            data = {"files": {}}
    finally:
        if os.path.exists(tmp_json):
            os.remove(tmp_json)
    return rc, data


def _pct(hit: int, total: int) -> float:
    return round(100.0 * hit / total, 1) if total else 100.0


def _arc_list(items: Any) -> list[list[int]]:
    out: list[list[int]] = []
    for x in items or []:
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            out.append([int(x[0]), int(x[1])])
    return out


def compute_diff_from_coverage_json(
    cov_data: dict[str, Any],
    raw_changed: dict[str, set[int]],
    core_files: tuple[str, ...] | list[str] = (),
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """纯函数：基于 coverage JSON 数据计算增量行/分支覆盖与核心模块全文件汇总。"""
    by_norm: dict[str, dict[str, Any]] = {}
    for raw_path, fdata in (cov_data.get("files") or {}).items():
        full = raw_path if os.path.isabs(raw_path) else os.path.join(ROOT, raw_path)
        by_norm[_norm(full)] = fdata

    diff_rows: list[dict[str, Any]] = []
    for nf in sorted(raw_changed):
        fdata = by_norm.get(nf) or {}
        exec_set = {int(x) for x in (fdata.get("executed_lines") or ())}
        miss_set = {int(x) for x in (fdata.get("missing_lines") or ())}
        all_exec = exec_set | miss_set
        if not all_exec and os.path.isfile(nf):
            all_exec = executable_lines(nf)
        want = raw_changed[nf] & all_exec
        if not want:
            continue
        got = want & exec_set
        missed = sorted(want - got)

        ex_arcs = [a for a in _arc_list(fdata.get("executed_branches")) if a[0] in raw_changed[nf]]
        ms_arcs = [a for a in _arc_list(fdata.get("missing_branches")) if a[0] in raw_changed[nf]]
        tot_br = len(ex_arcs) + len(ms_arcs)
        diff_rows.append({
            "file": os.path.relpath(nf, ROOT).replace("\\", "/"),
            "changed_exec": len(want),
            "covered": len(got),
            "percent": _pct(len(got), len(want)),
            "missed_lines": missed,
            "changed_branches": tot_br,
            "covered_branches": len(ex_arcs),
            "branch_percent": _pct(len(ex_arcs), tot_br) if tot_br else 100.0,
            "missed_branches": sorted(ms_arcs),
        })

    core_summary = None
    if core_files:
        c_rows = []
        tot_l = hit_l = tot_b = hit_b = 0
        for rel_or_abs in core_files:
            full = rel_or_abs if os.path.isabs(rel_or_abs) else os.path.join(ROOT, rel_or_abs)
            nf = _norm(full)
            fdata = by_norm.get(nf) or {}
            summary = fdata.get("summary") or {}
            if summary:
                l_all = int(summary.get("num_statements", 0))
                l_hit = int(summary.get("covered_lines", 0))
                b_all = int(summary.get("num_branches", 0))
                b_hit = int(summary.get("covered_branches", 0))
            else:
                exec_set = {int(x) for x in (fdata.get("executed_lines") or ())}
                miss_set = {int(x) for x in (fdata.get("missing_lines") or ())}
                ex_arcs = _arc_list(fdata.get("executed_branches"))
                ms_arcs = _arc_list(fdata.get("missing_branches"))
                l_all = len(exec_set | miss_set)
                l_hit = len(exec_set)
                b_all = len(ex_arcs) + len(ms_arcs)
                b_hit = len(ex_arcs)
            tot_l += l_all
            hit_l += l_hit
            tot_b += b_all
            hit_b += b_hit
            c_rows.append({
                "file": os.path.relpath(nf, ROOT).replace("\\", "/"),
                "lines": l_all,
                "covered_lines": l_hit,
                "line_percent": _pct(l_hit, l_all),
                "branches": b_all,
                "covered_branches": b_hit,
                "branch_percent": _pct(b_hit, b_all) if b_all else 100.0,
            })
        core_summary = {
            "total_lines": tot_l,
            "covered_lines": hit_l,
            "line_percent": _pct(hit_l, tot_l),
            "total_branches": tot_b,
            "covered_branches": hit_b,
            "branch_percent": _pct(hit_b, tot_b) if tot_b else 100.0,
            "files": c_rows,
        }
    return diff_rows, core_summary


def _compute_diff_from_trace(
    hits: dict[str, set[int]],
    exec_changed: dict[str, set[int]],
    core_exec: dict[str, set[int]],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    rows = []
    for nf in sorted(exec_changed):
        want = exec_changed[nf]
        got = want & hits.get(nf, set())
        rows.append({
            "file": os.path.relpath(nf, ROOT).replace("\\", "/"),
            "changed_exec": len(want),
            "covered": len(got),
            "percent": _pct(len(got), len(want)),
            "missed_lines": sorted(want - got),
            "changed_branches": 0,
            "covered_branches": 0,
            "branch_percent": None,
            "missed_branches": [],
        })

    core_summary = None
    if core_exec:
        c_rows = []
        tot_l = hit_l = 0
        for nf in sorted(core_exec):
            want = core_exec[nf]
            got = want & hits.get(nf, set())
            tot_l += len(want)
            hit_l += len(got)
            c_rows.append({
                "file": os.path.relpath(nf, ROOT).replace("\\", "/"),
                "lines": len(want),
                "covered_lines": len(got),
                "line_percent": _pct(len(got), len(want)),
                "branches": 0,
                "covered_branches": 0,
                "branch_percent": None,
            })
        core_summary = {
            "total_lines": tot_l,
            "covered_lines": hit_l,
            "line_percent": _pct(hit_l, tot_l),
            "total_branches": 0,
            "covered_branches": 0,
            "branch_percent": None,
            "files": c_rows,
        }
    return rows, core_summary


def _format_markdown(report: dict[str, Any]) -> str:
    lines = ["## Bookflow 增量与核心动态覆盖率报告", ""]
    br_str = (
        "%d/%d (%.1f%%)" % (report["covered_branches"], report["total_branches"], report["branch_percent"])
        if report["branch_supported"] and report["total_branches"] > 0
        else ("N/A（0 分支或 trace 引擎）" if report["branch_supported"] else "N/A（trace 引擎不支持分支）")
    )
    lines.append(
        "- 基准：`%s` ｜ 引擎：`%s` ｜ 测试退出码：`%d`"
        % (report["base"], report["engine"], report["test_rc"])
    )
    lines.append(
        "- **增量行覆盖率**：`%d/%d (%.1f%%)` ｜ **增量分支覆盖率**：`%s`"
        % (report["covered_lines"], report["total_lines"], report["percent"], br_str)
    )
    if report["files"]:
        lines += [
            "",
            "| 变更文件 | 行覆盖 | 行率 | 分支覆盖 | 分支率 | 未命中行 / 分支 |",
            "|---|---:|---:|---:|---:|---|",
        ]
        for r in report["files"]:
            b_cell = (
                "%d/%d" % (r["covered_branches"], r["changed_branches"])
                if report["branch_supported"] and r["changed_branches"]
                else "-"
            )
            bp_cell = (
                "%.1f%%" % r["branch_percent"]
                if report["branch_supported"] and r["changed_branches"]
                else "-"
            )
            miss_parts = []
            if r["missed_lines"]:
                ml = ",".join(str(x) for x in r["missed_lines"][:10])
                miss_parts.append("L:" + ml + ("..." if len(r["missed_lines"]) > 10 else ""))
            if r["missed_branches"]:
                mb = ",".join("%d→%d" % (a[0], a[1]) for a in r["missed_branches"][:8])
                miss_parts.append("B:" + mb + ("..." if len(r["missed_branches"]) > 8 else ""))
            lines.append(
                "| `%s` | %d/%d | %.1f%% | %s | %s | %s |"
                % (r["file"], r["covered"], r["changed_exec"], r["percent"],
                   b_cell, bp_cell, "；".join(miss_parts) or "—")
            )
    else:
        lines += ["", "_相对基准没有非测试 Python 改动行。_"]

    cs = report.get("core_summary")
    if cs:
        c_br = (
            "%d/%d (%.1f%%)" % (cs["covered_branches"], cs["total_branches"], cs["branch_percent"])
            if report["branch_supported"] and cs["total_branches"] > 0
            else "N/A"
        )
        lines += [
            "",
            "### 核心决策模块覆盖率（全文件）",
            "",
            "- 合计：行 `%d/%d (%.1f%%)` ｜ 分支 `%s`"
            % (cs["covered_lines"], cs["total_lines"], cs["line_percent"], c_br),
            "",
            "| 核心模块 | 行覆盖 | 行率 | 分支覆盖 | 分支率 |",
            "|---|---:|---:|---:|---:|",
        ]
        for cr in cs["files"]:
            cb = "%d/%d" % (cr["covered_branches"], cr["branches"]) if report["branch_supported"] else "-"
            cbp = "%.1f%%" % cr["branch_percent"] if (report["branch_supported"] and cr["branches"]) else "-"
            lines.append(
                "| `%s` | %d/%d | %.1f%% | %s | %s |"
                % (cr["file"], cr["covered_lines"], cr["lines"], cr["line_percent"], cb, cbp)
            )
    return "\n".join(lines) + "\n"


def _check_thresholds(report: dict[str, Any], min_line: float | None, min_branch: float | None) -> list[str]:
    errs = []
    if min_line is not None and report["total_lines"] > 0 and report["percent"] < min_line:
        errs.append("增量行覆盖率 %.1f%% 低于阈值 %.1f%%" % (report["percent"], min_line))
    if (
        min_branch is not None
        and report["branch_supported"]
        and report["total_branches"] > 0
        and report["branch_percent"] is not None
        and report["branch_percent"] < min_branch
    ):
        errs.append("增量分支覆盖率 %.1f%% 低于阈值 %.1f%%" % (report["branch_percent"], min_branch))
    return errs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="增量与核心模块行/分支动态覆盖率统计")
    ap.add_argument("--base", default="main", help="git diff 基准引用（默认 main）")
    ap.add_argument("--engine", choices=("auto", "coverage", "trace"), default="auto",
                    help="覆盖率后端（auto 优先 coverage 分支覆盖，无依赖退回 trace 行覆盖）")
    ap.add_argument("--core", action="store_true", help="同时汇总核心决策模块全文件行/分支覆盖率")
    ap.add_argument("--min-line", type=float, default=None, help="最低增量行覆盖率阈值（百分比，默认不卡控）")
    ap.add_argument("--min-branch", type=float, default=None, help="最低增量分支覆盖率阈值（百分比，默认不卡控）")
    fmt = ap.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="输出 JSON 报告")
    fmt.add_argument("--markdown", action="store_true", help="输出 Markdown 表格摘要（适配 CI Step Summary）")
    ap.add_argument("runner_args", nargs="*", help="传给 tests/run.py 的参数（默认 --fast）")
    args = ap.parse_args(argv)

    engine = resolve_engine(args.engine)
    raw_changed = parse_git_diff_lines(args.base)
    exec_changed: dict[str, set[int]] = {}
    for nf, lines in raw_changed.items():
        ex = executable_lines(nf)
        kept = lines & ex
        if kept:
            exec_changed[nf] = kept

    core_norm = [_norm(os.path.join(ROOT, rel)) for rel in CORE_MODULES if os.path.isfile(os.path.join(ROOT, rel))]
    if not exec_changed and not args.core:
        empty_rep = {
            "schema": "bookflow.diff_cov", "base": args.base, "engine": engine,
            "branch_supported": engine == "coverage", "test_rc": 0,
            "total_lines": 0, "covered_lines": 0, "percent": 100.0,
            "total_branches": 0, "covered_branches": 0, "branch_percent": 100.0 if engine == "coverage" else None,
            "files": [], "core_summary": None, "threshold_errors": [],
        }
        if args.json:
            print(json.dumps(empty_rep, ensure_ascii=False, indent=2))
        elif args.markdown:
            sys.stdout.write(_format_markdown(empty_rep))
        else:
            print("相对 %s 没有可统计的非测试 Python 改动行。" % args.base)
        return 0

    runner_argv = list(args.runner_args) if args.runner_args else ["--fast"]
    if runner_argv and runner_argv[0].endswith("tests/run.py"):
        runner_argv = runner_argv[1:]

    target_files = set(exec_changed) | (set(core_norm) if args.core else set())
    if engine == "coverage":
        rc, cov_data = run_with_coverage(target_files, runner_argv)
        rows, core_summary = compute_diff_from_coverage_json(
            cov_data, exec_changed, core_files=(CORE_MODULES if args.core else ())
        )
    else:
        rc, hits = run_with_trace(target_files, runner_argv)
        core_exec = {nf: executable_lines(nf) for nf in core_norm} if args.core else {}
        rows, core_summary = _compute_diff_from_trace(hits, exec_changed, core_exec)

    tot_all = sum(r["changed_exec"] for r in rows)
    tot_hit = sum(r["covered"] for r in rows)
    tot_br = sum(r["changed_branches"] for r in rows)
    hit_br = sum(r["covered_branches"] for r in rows)

    report: dict[str, Any] = {
        "schema": "bookflow.diff_cov",
        "base": args.base,
        "engine": engine,
        "branch_supported": engine == "coverage",
        "test_rc": rc,
        "total_lines": tot_all,
        "covered_lines": tot_hit,
        "percent": _pct(tot_hit, tot_all),
        "total_branches": tot_br,
        "covered_branches": hit_br,
        "branch_percent": _pct(hit_br, tot_br) if (engine == "coverage") else None,
        "files": rows,
        "core_summary": core_summary,
    }
    thresh_errs = _check_thresholds(report, args.min_line, args.min_branch)
    report["threshold_errors"] = thresh_errs

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.markdown:
        sys.stdout.write(_format_markdown(report))
    else:
        br_txt = (
            " | 分支 %d/%d (%.1f%%)" % (hit_br, tot_br, report["branch_percent"])
            if engine == "coverage" and tot_br
            else ""
        )
        print("增量动态覆盖率（base=%s，engine=%s，test_rc=%d）：%d/%d (%.1f%%)%s"
              % (args.base, engine, rc, tot_hit, tot_all, report["percent"], br_txt))
        for r in rows:
            miss = (" | 未覆盖行: " + ",".join(str(x) for x in r["missed_lines"][:15])
                    + ("..." if len(r["missed_lines"]) > 15 else "")) if r["missed_lines"] else ""
            binfo = (" | 分支 %d/%d" % (r["covered_branches"], r["changed_branches"])) if r["changed_branches"] else ""
            print("  %-34s %3d/%-3d (%5.1f%%)%s%s"
                  % (r["file"], r["covered"], r["changed_exec"], r["percent"], binfo, miss))
        if core_summary:
            print("核心模块汇总：%d/%d 行 (%.1f%%)" % (
                core_summary["covered_lines"], core_summary["total_lines"], core_summary["line_percent"]
            ))
        for err in thresh_errs:
            sys.stderr.write("覆盖率阈值未达标：%s\n" % err)

    if rc != 0:
        return rc
    return 1 if thresh_errs else 0


if __name__ == "__main__":
    sys.exit(main())
