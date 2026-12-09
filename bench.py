#!/usr/bin/env python
"""bench.py — bookflow 端到端成书基线基准测试（layout + fix + qa + epub3）。

用法：
  python bench.py --fixture --json
  python bench.py --work runs/lacan --json
  python bench.py --fixture --json --compare baseline.json
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import bookflow   # noqa: E402
import epub3      # noqa: E402
import fix        # noqa: E402
import jsonio     # noqa: E402
import layout     # noqa: E402
import paths      # noqa: E402
import qa         # noqa: E402
import runs       # noqa: E402
import stdio      # noqa: E402

SCHEMA = "bookflow.bench"
SCHEMA_VERSION = 1
FIXTURE_DIR = os.path.join(HERE, "tests", "fixtures", "sample_book")


def _resolve_work(work_arg):
    """解析 --work 参数为存在的绝对路径；找不到返回 None。"""
    if not work_arg:
        return None
    if os.path.isdir(work_arg):
        return os.path.abspath(work_arg)
    resolved = runs.resolve(work_arg, repo=HERE)
    if resolved and os.path.isdir(resolved):
        return resolved
    return None


def _pick_ocr_dir(work_root):
    """从工作目录挑出最高优先级（含覆盖率检查）的 OCR JSON 目录。"""
    try:
        direct = [f for f in os.listdir(work_root) if f.endswith(".png.json")]
    except OSError:
        direct = []
    if direct:
        return work_root
    ns = argparse.Namespace(work=work_root, ocr_src="", text_layer="verify")
    with contextlib.redirect_stdout(io.StringIO()):
        return bookflow.ocr_dir(ns)


def _load_book_meta(work_root):
    """尽最大努力读取书名/作者/出版社（按 report.json -> meta.json -> input/meta.json）。"""
    candidates = [
        os.path.join(paths.report_dir(work_root), "report.json"),
        os.path.join(work_root, "meta.json"),
        os.path.join(paths.input_dir(os.path.basename(work_root)), "meta.json"),
    ]
    meta = {"title": "", "author": "", "publisher": ""}
    for p in candidates:
        if not os.path.isfile(p):
            continue
        try:
            data = jsonio.read(p) or {}
        except (OSError, ValueError):
            continue
        src = data.get("book") if isinstance(data.get("book"), dict) else data
        if not isinstance(src, dict):
            continue
        for k in ("title", "author", "publisher"):
            if not meta[k] and isinstance(src.get(k), str) and src[k].strip():
                meta[k] = src[k].strip()
    if not meta["title"]:
        meta["title"] = os.path.basename(os.path.abspath(work_root)) or "book"
    return meta


def _rel_path(p):
    try:
        if os.path.commonpath([p, HERE]) == HERE:
            return os.path.relpath(p, HERE).replace("\\", "/")
    except ValueError:
        pass
    return p


def _sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_json(obj):
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def run_benchmark(work_root, mode="work"):
    """在临时目录运行 layout.build + fix.apply + qa.run + epub3.build，返回指标字典。"""
    work_root = os.path.abspath(work_root)
    ocr_src = _pick_ocr_dir(work_root)
    pages_dir = paths.pages_dir(work_root)
    book_meta = _load_book_meta(work_root)

    with tempfile.TemporaryDirectory(prefix="bookflow-bench-") as tmp_dir:
        build_meta = {
            "title": book_meta["title"],
            "author": book_meta["author"],
            "publisher": book_meta["publisher"],
            "out_dir": tmp_dir,
        }
        if os.path.isdir(pages_dir):
            build_meta["pages_dir"] = pages_dir

        t0 = time.perf_counter()
        with contextlib.redirect_stdout(io.StringIO()):
            t_lay0 = time.perf_counter()
            md, rep, cleaned, pages = layout.build(ocr_src, build_meta)
            t_lay1 = time.perf_counter()

            t_fix0 = time.perf_counter()
            md, _fixed, _fix_detail = fix.apply(md, verbose=False)
            t_fix1 = time.perf_counter()

            t_qa0 = time.perf_counter()
            q = qa.run(md, pages, cleaned, rep["bw"], rep["bh"])
            full_para_issues = qa.check_paragraphs(md)
            t_qa1 = time.perf_counter()

            t_ep0 = time.perf_counter()
            epub_path = os.path.join(tmp_dir, "bench.epub")
            css = os.path.join(HERE, "assets", "style.css")
            ep_stats = epub3.build(
                md,
                epub_path,
                title=book_meta["title"],
                author=book_meta["author"],
                publisher=book_meta["publisher"],
                css_path=css if os.path.exists(css) else None,
                base_dir=tmp_dir,
            )
            ep_errs = epub3.validate(epub_path)
            t_ep1 = time.perf_counter()
        t1 = time.perf_counter()

    notes_rep = rep.get("notes") or {}
    reg_rep = rep.get("regions") or {}
    img_rep = reg_rep.get("images") or {}
    qa_counts = {
        "para_issues": len(full_para_issues),
        "cross_page_breaks": int(q.get("cross_page_breaks") or 0),
        "note_issues": len(((q.get("notes") or {}).get("issues") or [])),
    }
    for k, v in sorted((q.get("issue_counts") or {}).items()):
        qa_counts[k] = int(v)

    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "source": {
            "mode": mode,
            "work": _rel_path(work_root),
            "ocr_dir": _rel_path(ocr_src),
        },
        "elapsed_ms": round((t1 - t0) * 1000.0, 2),
        "stage_ms": {
            "layout": round((t_lay1 - t_lay0) * 1000.0, 2),
            "fix": round((t_fix1 - t_fix0) * 1000.0, 2),
            "qa": round((t_qa1 - t_qa0) * 1000.0, 2),
            "epub": round((t_ep1 - t_ep0) * 1000.0, 2),
        },
        "pages": int(rep.get("pages") or 0),
        "cjk_chars": int(q.get("cjk_chars") or 0),
        "toc_entries": int(rep.get("toc_entries") or 0),
        "matched": int(rep.get("matched") or 0),
        "notes": {
            "total": int(notes_rep.get("total") or 0),
            "linked": int(notes_rep.get("linked") or 0),
            "orphan": int(notes_rep.get("orphan") or 0),
        },
        "regions": {
            "figures": int(reg_rep.get("figures") or 0),
            "tables": int(reg_rep.get("tables") or 0),
            "garbled_tables": int(reg_rep.get("garbled_tables") or 0),
            "plates": int(reg_rep.get("plates") or 0),
            "images_made": int(img_rep.get("made") or 0),
            "images_failed": int(img_rep.get("failed") or 0),
        },
        "qa_counts": qa_counts,
        "epub": {
            "chapters": int(ep_stats.get("chapters") or 0),
            "notes": int(ep_stats.get("notes") or 0),
            "nav": int(ep_stats.get("nav") or 0),
            "files": int(ep_stats.get("files") or 0),
            "validate_errors": int(ep_errs or 0),
        },
        "book_md_sha256": _sha256_text(md),
        "page_map_sha256": _sha256_json(rep.get("page_map") or []),
    }


def compare_metrics(current, baseline, baseline_path=""):
    """计算 current 相对于 baseline 的指标差值与哈希一致性。"""
    def _dict_delta(cur_d, base_d):
        keys = sorted(set(cur_d.keys()) | set(base_d.keys()))
        return {k: int(cur_d.get(k) or 0) - int(base_d.get(k) or 0) for k in keys}

    cur_notes = current.get("notes") or {}
    base_notes = baseline.get("notes") or {}
    cur_reg = current.get("regions") or {}
    base_reg = baseline.get("regions") or {}
    cur_qa = current.get("qa_counts") or {}
    base_qa = baseline.get("qa_counts") or {}

    return {
        "baseline": baseline_path,
        "hashes_match": {
            "book_md": current.get("book_md_sha256") == baseline.get("book_md_sha256"),
            "page_map": current.get("page_map_sha256") == baseline.get("page_map_sha256"),
        },
        "delta": {
            "elapsed_ms": round(float(current.get("elapsed_ms") or 0.0) - float(baseline.get("elapsed_ms") or 0.0), 2),
            "pages": int(current.get("pages") or 0) - int(baseline.get("pages") or 0),
            "cjk_chars": int(current.get("cjk_chars") or 0) - int(baseline.get("cjk_chars") or 0),
            "toc_entries": int(current.get("toc_entries") or 0) - int(baseline.get("toc_entries") or 0),
            "matched": int(current.get("matched") or 0) - int(baseline.get("matched") or 0),
            "notes": _dict_delta(cur_notes, base_notes),
            "regions": {
                k: int(cur_reg.get(k) or 0) - int(base_reg.get(k) or 0)
                for k in ("figures", "tables", "garbled_tables")
            },
            "qa_counts": _dict_delta(cur_qa, base_qa),
        },
    }


def format_text(res):
    """生成人类可读的基准报告文本。"""
    lines = [
        "数据源: %s (%s)" % (res["source"]["work"], res["source"]["mode"]),
        "耗时: %.2f ms (layout %.2f | fix %.2f | qa %.2f | epub %.2f)" % (
            res["elapsed_ms"],
            res["stage_ms"]["layout"],
            res["stage_ms"]["fix"],
            res["stage_ms"]["qa"],
            res["stage_ms"]["epub"],
        ),
        "规模: %d 页 | %d 汉字 | 目录 %d 条 | 命中 %d 条" % (
            res["pages"], res["cjk_chars"], res["toc_entries"], res["matched"]
        ),
        "脚注: 总 %d | 弹窗 %d | 孤立 %d" % (
            res["notes"]["total"], res["notes"]["linked"], res["notes"]["orphan"]
        ),
        "图表: 插图 %d | 文本表 %d | 截图表 %d | 裁图成功 %d / 失败 %d" % (
            res["regions"]["figures"], res["regions"]["tables"],
            res["regions"]["garbled_tables"],
            res["regions"]["images_made"], res["regions"]["images_failed"],
        ),
        "质检: %s" % ", ".join("%s=%d" % kv for kv in sorted(res["qa_counts"].items())),
        "EPUB: %d 章 | %d 弹窗注 | 校验错误 %d" % (
            res["epub"]["chapters"], res["epub"]["notes"], res["epub"]["validate_errors"]
        ),
        "book_md_sha256:  %s" % res["book_md_sha256"],
        "page_map_sha256: %s" % res["page_map_sha256"],
    ]
    cmp = res.get("compare")
    if cmp:
        d = cmp["delta"]
        lines.append("对比基准: %s (book_md=%s, page_map=%s)" % (
            cmp["baseline"],
            "一致" if cmp["hashes_match"]["book_md"] else "变化",
            "一致" if cmp["hashes_match"]["page_map"] else "变化",
        ))
        lines.append("差值: 耗时 %+.2f ms | 汉字 %+d | 插图 %+d | 文本表 %+d | 截图表 %+d" % (
            d["elapsed_ms"], d["cjk_chars"],
            d["regions"]["figures"], d["regions"]["tables"], d["regions"]["garbled_tables"],
        ))
    return "\n".join(lines)


def main(argv=None):
    stdio.utf8_stdio()
    ap = argparse.ArgumentParser(
        prog="bench.py",
        description="bookflow 端到端基准测试（layout + fix + qa + epub3）",
    )
    src_grp = ap.add_mutually_exclusive_group()
    src_grp.add_argument("--work", default="", help="工作目录或 run id（如 runs/lacan）")
    src_grp.add_argument("--fixture", action="store_true", help="使用内置脱敏合成测试集")
    ap.add_argument("--json", action="store_true", help="stdout 只输出 JSON")
    ap.add_argument("--compare", default="", help="对比基准 JSON 文件路径")
    a = ap.parse_args(argv)

    if a.work:
        work_root = _resolve_work(a.work)
        if not work_root:
            sys.stderr.write("找不到工作目录：%s\n" % a.work)
            return 2
        mode = "work"
    else:
        work_root = FIXTURE_DIR
        if not os.path.isdir(work_root):
            sys.stderr.write("找不到内置测试集：%s\n" % work_root)
            return 2
        mode = "fixture"

    baseline = None
    if a.compare:
        try:
            baseline = jsonio.read(a.compare)
        except (OSError, ValueError) as exc:
            sys.stderr.write("读不出对比基准 %s：%s\n" % (a.compare, exc))
            return 1
        if not isinstance(baseline, dict):
            sys.stderr.write("对比基准格式错误（顶层需为 JSON 对象）：%s\n" % a.compare)
            return 1

    try:
        res = run_benchmark(work_root, mode=mode)
    except SystemExit as exc:
        sys.stderr.write("%s\n" % exc)
        return 2

    if baseline is not None:
        res["compare"] = compare_metrics(res, baseline, baseline_path=a.compare)

    if a.json:
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=1))
        sys.stdout.write("\n")
    else:
        print(format_text(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
