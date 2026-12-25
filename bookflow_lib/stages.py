"""bookflow_lib.stages — 各流水线阶段执行器与 build_args 构造。"""
import argparse
import contextlib
import datetime
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time

import jsonio
import manifest
import paths
import stage_manifest
from decisions_core.schema import HUMAN_PROTECTED_STATUSES, is_human_protected, is_invalid

from ._facade import facade
from .env import (
    HERE,
    PY,
    _importable,
    check_dict,
    check_pdftotext,
    detect_mineru,
    pdf_page_count,
    sh,
    sh_capture,
)
from .sources import (
    _describe_dirs,
    _pdf_sha,
    guard_disagree_source,
    ocr_dir,
)
from .textlayer_ops import (
    TEXTLAYER_DIR,
    TEXTLAYER_META,
    TEXTLAYER_MIN_AVG_CJK,
    TEXTLAYER_MIN_CJK_PER_PAGE,
    TEXTLAYER_MIN_PAGE_RATIO,
    TEXTLAYER_RAW_DIR,
    _page_jsons,
    _page_no,
    active_dirs,
    copy_usable_pages,
    ensure_textlayer_coverage,
    page_image_index,
    parse_summary,
    textlayer_meta,
    textlayer_stats,
    textlayer_usable,
    uses_mineru,
)

# 旧 status 里代表"这条已经被人处理过"的取值（apply_decisions 回写 / 人工标记失效），同源自 schema
_HUMAN_STATUSES = HUMAN_PROTECTED_STATUSES
# "原文变了、需要重新核对"的告警里最多列几个 key（再多终端就没法看了）
_MERGE_WARN_MAX = 10
MINERU_LAYOUT_DETAIL = "MinerU standard 已内置版面与高精度识别"


_CLI_DEFAULTS = None


def _cli_defaults():
    """从真实 CLI argparse 解析器提取默认值，消除测试/WebUI 与 CLI 的默认值漂移。"""
    global _CLI_DEFAULTS
    if _CLI_DEFAULTS is None:
        import bookflow as _bf
        ap = _bf.build_parser()
        d = {}
        for act in ap._actions:
            if act.dest and act.dest != "help":
                d[act.dest] = act.default
        # CLI 入口 parse_args 后规整/派生的运行期字段默认值
        d["pdf"] = ""
        d["from_"] = "disagree"
        d["review_from"] = ""
        d["_explicit_textlayer"] = False
        d["stage"] = ""
        _CLI_DEFAULTS = d
    return dict(_CLI_DEFAULTS)


def build_args(**kw):
    """造一个与真实 CLI argparse 默认值同源的 args 命名空间（测试与 WebUI 共用）。"""
    defaults = _cli_defaults()
    defaults.update(kw)
    return argparse.Namespace(**defaults)


def _rendered_pages(pages):
    """pages/ 里已经渲染出来的页号集合（只认 PNG，按文件名里的数字取页号）。"""
    try:
        names = os.listdir(pages)
    except OSError:
        return set()
    return {_page_no(f) for f in names if f.lower().endswith(".png")} - {None}


def _render_skippable(a, pages):
    """pages/ 里的产物是不是**完整**的，完整才允许跳过。"""
    if not os.listdir(pages):
        return False
    n_pdf = facade("pdf_page_count", pdf_page_count)(getattr(a, "pdf", "") or "")
    if n_pdf is None:
        print("  无法读取 PDF 页数，按非空判断")
        return True
    limit = int(getattr(a, "limit_pages", 0) or 0)
    want = set(range(1, (min(int(n_pdf), limit) if limit > 0 else int(n_pdf)) + 1))
    missing = sorted(want - _rendered_pages(pages))
    if not missing:
        return True
    more = " 等 %d 页" % len(missing) if len(missing) > 10 else ""
    print("  pages 不完整：缺 %d/%d 页（%s%s），照常渲染补齐"
          % (len(missing), len(want),
             "、".join("%d" % n for n in missing[:10]), more))
    return False


def _clear_page_images(pages):
    """删掉 pages/ 里的旧页图（只删 PNG，不碰别的文件）。返回删掉的个数。"""
    n = 0
    try:
        names = os.listdir(pages)
    except OSError:
        return 0
    for f in names:
        if f.lower().endswith(".png"):
            try:
                os.remove(os.path.join(pages, f))
                n += 1
            except OSError:
                pass
    if n:
        print("  清掉 %d 张旧页图后重渲（页数可能变了）" % n)
    return n


def stage_render(a):
    pages = paths.pages_dir(a.work)
    os.makedirs(pages, exist_ok=True)
    if not a.force and _render_skippable(a, pages):
        print("  pages 已存在，跳过（--force 可重做）")
        return
    _clear_page_images(pages)
    cmd = ["pdftoppm", "-r", str(a.dpi), "-gray", "-png", a.pdf, os.path.join(pages, "p")]
    limit = int(getattr(a, "limit_pages", 0) or 0)
    if limit > 0:
        cmd += ["-f", "1", "-l", str(limit)]
        print("  ！打样模式：只渲染前 %d 页，产出的是残书，不要拿去交付。" % limit)
    facade("sh", sh)(cmd)
    print("  页数 %d" % len(os.listdir(pages)))


def stage_textlayer(a):
    """抽取 PDF 自带文字层 -> <work>/ocr_text/（不跑 OCR）。"""
    check_pdftotext()
    if not getattr(a, "pdf", ""):
        sys.exit("textlayer 阶段需要 --pdf")
    pdf = os.path.realpath(a.pdf)
    if not os.path.isfile(pdf):
        sys.exit("找不到 PDF：%s" % a.pdf)
    raw = paths.ocr_dir(a.work, TEXTLAYER_RAW_DIR)
    dst = paths.ocr_dir(a.work, TEXTLAYER_DIR)
    meta = textlayer_meta(a.work)
    same_pdf = bool(meta.get("pdf")) and os.path.realpath(meta["pdf"]) == pdf
    old_sha = str(meta.get("sha256") or "")
    new_sha = _pdf_sha(pdf)
    if same_pdf and old_sha and new_sha and old_sha != new_sha:
        print("  检测到 PDF 内容已变（%s -> %s），旧文字层作废"
              % (old_sha[:12], new_sha[:12]))
        same_pdf = False
    have = os.path.isdir(raw) and bool(_page_jsons(raw))

    if have and same_pdf and not a.force:
        st = meta.get("summary") or textlayer_stats(raw)
        print("  文字层已存在（%d 页），跳过（--force 可重做）" % (st.get("pages") or 0))
    else:
        if have and not same_pdf:
            print("  检测到 PDF 已更换（%s），清空旧文字层重抽" % meta.get("pdf"))
            shutil.rmtree(raw, ignore_errors=True)
        os.makedirs(raw, exist_ok=True)
        cmd = [PY, os.path.join(HERE, "textlayer.py"), "--pdf", a.pdf,
               "--out", raw, "--dpi", str(a.dpi)]
        pgs = getattr(a, "pages", "") or ""
        if pgs:
            cmd += ["--pages", pgs]
        rc, out = facade("sh_capture", sh_capture)(cmd)
        st = parse_summary(out)
        if st is None:
            print("  警告：textlayer.py 没有打印 SUMMARY 行，改为直接扫描产物统计")
            st = textlayer_stats(raw)

        if rc not in (0, 2):
            code = (st or {}).get("error_code") or ""
            hint = {
                "NO_PDFTOTEXT": "PATH 上找不到 pdftotext（装 poppler 并加进 PATH）",
                "PDF_MISSING": "PDF 文件不存在（检查 --pdf 路径）",
                "BAD_ARGS": "参数不合法（检查 --text-pages 的页码范围/顺序）",
                "PDFTOTEXT_FAILED": "pdftotext 读不了这本 PDF（加密或文件损坏）",
                "TIMEOUT": "pdftotext 超时",
                "EMPTY_OUTPUT": "pdftotext 没有任何输出",
                "SPAWN_FAILED": "pdftotext 进程起不来",
            }.get(code)
            msg = ("文字层抽取失败（退出码 %d%s）%s"
                   % (rc, ("：" + code) if code else "",
                      ("；原因：" + hint) if hint else ""))
            explicit = getattr(a, "_explicit_textlayer", False)
            if a.text_layer in ("verify", "off") and not explicit:
                print("  " + "!" * 68)
                print("  " + msg)
                print("  已自动退化：本轮直接跑 OCR（等价于 --text-layer off）。")
                print("  " + "!" * 68)
                return False, {"pages": 0}, msg
            sys.exit(msg + "\n  若这本是纯扫描件、只想跑 OCR，加 --text-layer off 跳过文字层。")
        if rc == 2 and not _page_jsons(raw):
            print("  警告：textlayer.py 返回 2（整本无字），但 %s 里没有页文件" % raw)
            st = dict(st or {})
            st.update({"pages": 0, "with_text": 0, "empty": 0, "cjk_per_page": 0.0})

    ok, why = textlayer_usable(st)
    if ok and (st.get("empty") or 0) > 0:
        why += "；另有 %d 页没有文字" % (st.get("empty") or 0)

    n_keep = copy_usable_pages(raw, dst, overwrite=a.force,
                               include_empty=(a.text_layer == "only"),
                               index=page_image_index(a.work))
    if n_keep:
        print("  按页筛出 %d/%d 页（有正文的页优先用文字层，其余页仍走 OCR）"
              % (n_keep, st.get("pages") or len(_page_jsons(raw))))

    jsonio.write(os.path.join(dst, TEXTLAYER_META), {
        "pdf": os.path.realpath(a.pdf),
        "sha256": new_sha,
        "dpi": a.dpi,
        "summary": st,
        "usable": ok,
        "reason": why,
        "kept_pages": n_keep,
        "thresholds": {"min_avg_cjk": TEXTLAYER_MIN_AVG_CJK,
                       "min_page_ratio": TEXTLAYER_MIN_PAGE_RATIO,
                       "min_cjk_per_page": TEXTLAYER_MIN_CJK_PER_PAGE},
    })
    print("  文字层：%d 页 / 有文字 %s 页 / 空页 %s / 汉字 %s / 每页 %.1f"
          % (st.get("pages", 0), st.get("with_text", 0), st.get("empty", 0),
             st.get("cjk_total", 0), float(st.get("cjk_per_page") or 0.0)))
    if ok:
        print("  文字层可用（%s）" % why)
    else:
        print("  " + "!" * 68)
        print("  文字层不可用：%s" % why)
        if a.text_layer == "only":
            print("  当前是 --text-layer only：没有任何 OCR 结果可退回，请改跑默认的")
            print("  --text-layer verify（或 off）让 OCR 当正文来源。")
        else:
            print("  已自动退化：本轮正文仍用 OCR 结果（与 --text-layer off 等价）。")
        print("  " + "!" * 68)
    if a.text_layer == "only" and not ok:
        sys.exit("文字层不可用，only 模式无法继续（见上方告警）")
    return ok, st, why


def _merge_keep_status(old_doc, new_doc):
    """合并两份裁决表时**保留旧条目上人工做过的判断**，并让 status 与时态一致。"""
    import decisions as dec
    old_items = (old_doc or {}).get("decisions") or []
    before = {e.get("key"): e for e in old_items}
    retired = {rk for e in old_items for rk in (e.get("rebound_from") or [])}
    merged = dec.merge(old_doc, new_doc)
    if retired:
        merged["decisions"] = [
            e for e in merged["decisions"]
            if not (e.get("key") in retired and e.get("key") not in before)
        ]
    stale = []
    for e in merged["decisions"]:
        old = before.get(e["key"])
        if not old:
            continue
        old_v = old.get("verdict") or "?"
        for meta_k in ("by", "at"):
            if old.get(meta_k):
                e[meta_k] = old[meta_k]
        if old.get("history"):
            e["history"] = list(old["history"])
        if old.get("rebound_from"):
            e["rebound_from"] = list(old["rebound_from"])
        if old.get("level") == "L3" or old.get("conflict_locked"):
            e["level"] = "L3"
        if old.get("conflict_locked"):
            e["conflict_locked"] = True
        if is_invalid(old):
            for fld in ("page", "y0", "A", "B", "verdict", "replacement", "note",
                        "occ", "need_line_confirm", "bound_text"):
                if fld in old:
                    e[fld] = old[fld]
            e["status"] = "invalid"
            continue
        text_changed = ((old.get("A") or "") != (e.get("A") or "")
                        or (old.get("B") or "") != (e.get("B") or ""))
        if old_v != "?" or is_human_protected(old) or old.get("conflict_locked"):
            # A/B 一侧换了文本，旧判定的依据就没了。这条判据必须**只看 A/B 是否变**，
            # 不能挂在 `old.status in _HUMAN_STATUSES` 下面（submit() 写完盘到 apply 之前
            # 人工判定的 status 还是 "pending"）；且重置时**保留新条目的 note**，不能把
            # 旧词频/旧备注覆盖进来，否则下次快采会按旧词频把反转后的 A/B 再次判错。
            # verdict=C 是人工手写的整行替换，不依赖 A/B，按既有测试的约定保留。
            if text_changed and old_v in ("A", "B"):
                e["verdict"], e["replacement"] = "?", None
            else:
                e["verdict"] = old_v
                e["replacement"] = old.get("replacement")
                e["note"] = old.get("note") or ""
        if e.get("verdict") == "C" and not e.get("replacement"):
            e["verdict"], e["replacement"] = "?", None
        if is_human_protected(old):
            if not text_changed:
                e["status"] = old["status"]
            else:
                e["status"] = "pending"
        if text_changed and old_v != "?":
            stale.append(e["key"])
    if stale:
        more = (" 等 %d 条" % (len(stale) - _MERGE_WARN_MAX)
                if len(stale) > _MERGE_WARN_MAX else "")
        print("  注意：%d 条裁决的原文 A/B 已变，status 已重置为 pending、需要重新核对："
              "%s%s" % (len(stale), "、".join(stale[:_MERGE_WARN_MAX]), more))
    return merged


def stage_verify_guarded(a):
    """all 流程里的交叉验证：**失败也不能挡住出书**。"""
    try:
        stage_verify(a)
    except SystemExit as e:
        msg = e.code if isinstance(e.code, str) else str(e.code)
        print("  " + "!" * 68)
        print("  交叉验证跳过：%s" % msg)
        print("  成书不受影响（正文已用文字层出完）。补齐后可单独重跑：")
        print("    python bookflow.py verify --work %s" % a.work)
        print("  " + "!" * 68)
    except (subprocess.CalledProcessError, OSError) as e:
        print("  " + "!" * 68)
        print("  交叉验证失败（%s），本轮跳过；成书不受影响。" % e)
        print("  " + "!" * 68)


def stage_verify(a):
    """文字层 × OCR 交叉验证。"""
    facade("check_dict", check_dict)()
    text_dir = paths.ocr_dir(a.work, TEXTLAYER_DIR)
    if not (os.path.isdir(text_dir) and _page_jsons(text_dir)):
        sys.exit("verify 需要先跑 textlayer 阶段：找不到文字层结果 %s" % text_dir)
    mineru = uses_mineru(a)
    ocr_side = paths.ocr_dir(a.work, "ocr_mineru" if mineru else "ocr_fix")
    if not (os.path.isdir(ocr_side) and _page_jsons(ocr_side)):
        sys.exit("verify 需要 OCR 结果做对照：找不到 %s\n"
                 "  纯文字层不想跑 OCR 的话用 --text-layer only。" % ocr_side)
    out = paths.report_dir(a.work, create=True)
    cand = os.path.join(out, "verify.json")
    # 裁决坐标必须指向正文侧，MinerU 书的文字层只作对照。
    primary, other = (ocr_side, text_dir) if mineru else (text_dir, ocr_side)
    facade("sh", sh)([
        PY, os.path.join(HERE, "disagree.py"),
        "--a", primary, "--b", other,
        "--out", cand,
        "--txt", os.path.join(out, "verify.txt"),
    ] + (["--align", "page"] if mineru else []))

    import decisions as dec
    dst = a.out or paths.decisions_path(a.work)
    picked = dec.load_any(cand, kind="disagree",
                          report=os.path.join(out, "report.json"),
                          ocr=primary)
    with dec.locked(dst):
        if os.path.exists(dst):
            doc = _merge_keep_status(dec.read(dst), picked)
        else:
            doc = picked
        dec.write(dst, doc)
    n = len(doc["decisions"])
    print("  交叉验证候选 -> %s（共 %d 条：%s）"
          % (dst, n, ", ".join("%s=%d" % kv for kv in sorted(dec.counts(doc).items()))))
    print("  口径：A 侧 = %s；B 侧 = %s。verdict=A 保留原文、verdict=B 采用对照、? 要人看图"
          % (os.path.basename(primary), os.path.basename(other)))
    if mineru:
        import run_mineru as _rm
        term_pages = _rm.find_term_pages(text_dir, limit_pages=getattr(a, "limit_pages", 0))
        if term_pages:
            from bookflow_lib.textlayer_ops import page_image_index
            imgs = page_image_index(pages_dir=paths.pages_dir(a.work))
            missing_ocr = [no for no in term_pages
                           if not _rm.page_has_ocr_mode(
                               os.path.join(ocr_side, imgs.get(no, "p-%03d.png" % no) + ".json"), "ocr")]
            if missing_ocr:
                print("  提示：检测到 %d 页含外文/学术术语尚未跑 MinerU 视觉 OCR（--ocr-mode ocr），"
                      "当前部分页可能仍是文字层自比。\n"
                      "  可补跑：python bookflow.py ocr --work %s --pdf <pdf> --ocr-engine mineru --mineru-ocr-mode terms"
                      % (len(missing_ocr), a.work))
    print("  分歧明细 -> report/verify.json；裁决后回填："
          "python apply_decisions.py --work %s --apply" % a.work)


def resolve_ocr_engine(a):
    """显式选择优先；auto 沿用原书引擎，只为新书全本探测 MinerU。"""
    engine = getattr(a, "ocr_engine", "") or "rapidocr"
    if engine != "auto":
        return engine
    override = os.getenv("BOOKFLOW_OCR_ENGINE")
    if override in ("mineru", "rapidocr"):
        return override
    saved = manifest.read(a.work)["params"].get("ocr_engine")
    if saved in ("mineru", "rapidocr"):
        return saved
    old = paths.ocr_dir(a.work, "ocr")
    if os.path.isdir(old) and os.listdir(old):
        return "rapidocr"
    if getattr(a, "pdf", "") and not int(getattr(a, "limit_pages", 0) or 0):
        info = facade("detect_mineru", detect_mineru)()
        tier = getattr(a, "mineru_tier", "") or manifest.read(a.work)["params"].get("mineru_tier") or "standard"
        need_vram = tier not in ("flash", "basic")
        if info["available"] and (info["gpu_ok"] or not need_vram):
            return "mineru"
    return "rapidocr"


def stage_ocr(a):
    engine = resolve_ocr_engine(a)
    pages = paths.pages_dir(a.work)
    if engine == "mineru":
        if not getattr(a, "pdf", ""):
            sys.exit("MinerU OCR 阶段需要 --pdf")
        ocr = paths.ocr_dir(a.work, "ocr_mineru", create=True)
        mode = getattr(a, "mineru_ocr_mode", "") or manifest.read_params(a.work).get("mineru_ocr_mode") or "terms"
        tier = getattr(a, "mineru_tier", "") or manifest.read_params(a.work).get("mineru_tier") or "standard"
        cmd = [PY, os.path.join(HERE, "run_mineru.py"),
               "--pdf", a.pdf, "--pages", pages, "--dst", ocr, "--tier", tier]
        if getattr(a, "limit_pages", 0):
            cmd += ["--limit-pages", str(a.limit_pages)]
        if mode == "ocr":
            cmd += ["--ocr-mode", "ocr"]
        if a.force:
            cmd.append("--force")
        facade("sh", sh)(cmd)
        if mode == "terms" and getattr(a, "text_layer", "verify") == "verify":
            text_dir = paths.ocr_dir(a.work, TEXTLAYER_DIR)
            if os.path.isdir(text_dir) and _page_jsons(text_dir):
                import run_mineru as _rm
                from bookflow_lib.textlayer_ops import page_image_index
                term_pages = _rm.find_term_pages(text_dir, limit_pages=getattr(a, "limit_pages", 0))
                imgs = page_image_index(pages_dir=pages)
                todo = term_pages if a.force else [
                    no for no in term_pages
                    if not _rm.page_has_ocr_mode(
                        os.path.join(ocr, imgs.get(no, "p-%03d.png" % no) + ".json"), "ocr")
                ]
                if todo:
                    spec = _rm.compress_page_ranges(todo)
                    print("  MinerU 术语页定向视觉 OCR：%d 页（%s）" % (len(todo), spec))
                    facade("sh", sh)([
                        PY, os.path.join(HERE, "run_mineru.py"),
                        "--pdf", a.pdf, "--pages", pages, "--dst", ocr,
                        "--tier", tier,
                        "--pages-spec", spec, "--ocr-mode", "ocr", "--force",
                    ])
        stage_manifest.params(a.work, ocr_engine=engine, mineru_tier=tier,
                              mineru_ocr_mode=mode, md_src_explicit=False)
        return ocr
    else:
        ocr = paths.ocr_dir(a.work, "ocr", create=True)
        cmd = [PY, os.path.join(HERE, "run_ocr.py"), "--src", pages, "--dst", ocr,
               "--procs", str(a.procs), "--device", a.device, "--model", a.model]
    if a.force:
        cmd.append("--force")
    facade("sh", sh)(cmd)
    stage_manifest.params(a.work, ocr_engine=engine, md_src_explicit=False)
    return ocr


def stage_repair(a):
    """OCR 查漏补缺：整页识别会让异常长的行退化成几个乱字，这里逐行补识别。"""
    src = paths.ocr_dir(a.work, "ocr")
    if not os.path.isdir(src):
        sys.exit("repair 需要先跑 ocr 阶段：找不到 %s" % src)
    dst = paths.ocr_dir(a.work, "ocr_fix")
    cmd = [PY, os.path.join(HERE, "repair.py"),
           "--src", src, "--pages", paths.pages_dir(a.work),
           "--dst", dst, "--device", a.device]
    if a.force:
        cmd.append("--force")
    facade("sh", sh)(cmd)


def stage_layout_guarded(a):
    """all 流程里的版面分析：页图对不上就**不要让整轮白跑**。"""
    pages = paths.pages_dir(a.work)
    src = facade("ocr_dir", ocr_dir)(a)
    have = set(os.listdir(pages)) if os.path.isdir(pages) else set()
    js = _page_jsons(src)
    want_nos = {_page_no(f) for f in js} - {None}
    have_nos = {_page_no(f) for f in have if f.lower().endswith(".png")} - {None}
    if have_nos and want_nos and not (want_nos & have_nos):
        print("  " + "!" * 68)
        print("  版面分析跳过：%s 里的页级 JSON 与 pages/ 里的页图**页号对不上**"
              % os.path.basename(src))
        print("    JSON 页号例：%s" % min(want_nos))
        print("    页图页号例：%s" % min(have_nos))
        print("  版面分析只是可选增强（脚注/页眉/页码分流），本轮继续出书，只是没有 region。")
        print("  " + "!" * 68)
        return
    try:
        facade("stage_layout", stage_layout)(a)
    except subprocess.CalledProcessError as e:
        print("  " + "!" * 68)
        print("  版面分析失败（退出码 %s），本轮继续出书，只是没有 region 标签。" % e.returncode)
        print("  " + "!" * 68)


def stage_layout(a):
    """版面分析：给 OCR 结果补 region 标签（脚注/页眉/页码），让正文更干净。"""
    facade("ensure_textlayer_coverage", ensure_textlayer_coverage)(a)
    src = facade("ocr_dir", ocr_dir)(a)
    if not getattr(a, "ocr_src", "") and os.path.basename(os.path.normpath(src)) == "ocr_layout":
        dirs = tuple(d for d in active_dirs(a) if d != "ocr_layout")
        for name in dirs:
            cand = os.path.join(paths.work_dir(a.work), name)
            if os.path.isdir(cand) and [f for f in os.listdir(cand) if f.endswith(".json")]:
                print("  布局源改用 %s（避免读自己上一次的输出）" % cand)
                src = cand
                break
    elif getattr(a, "ocr_src", "") and os.path.basename(os.path.normpath(src)) == "ocr_layout":
        print("  布局源按 --ocr-src 使用 %s（原地重跑，不自动换源）" % src)
    dst = paths.ocr_dir(a.work, "ocr_layout")
    if os.path.abspath(src) == os.path.abspath(dst) and not a.force:
        print("  提示：源与输出同为 ocr_layout，run_layout 会跳过已存在的页；"
              "要真正重跑请加 --force")
    cmd = [PY, os.path.join(HERE, "run_layout.py"),
           "--src", src, "--pages", paths.pages_dir(a.work),
           "--dst", dst, "--device", a.device]
    if a.force:
        cmd.append("--force")
    facade("sh", sh)(cmd)
    stage_manifest.params(a.work, md_src_explicit=False)


def stage_md(a):
    facade("ensure_textlayer_coverage", ensure_textlayer_coverage)(a)
    src = facade("ocr_dir", ocr_dir)(a)
    cmd = [PY, os.path.join(HERE, "make_md.py"),
           "--src", src, "--out", paths.report_dir(a.work, create=True),
           "--review-dir", paths.review_dir(a.work),
           "--title", a.title, "--author", a.author, "--publisher", a.publisher]
    clean_typo = getattr(a, "clean_typography", True)
    if getattr(a, "conservative_fix", False):
        cmd.append("--conservative-fix")
    if clean_typo is False:
        cmd.append("--no-clean-typography")
    facade("sh", sh)(cmd)
    picked = os.path.basename(os.path.normpath(src))
    explicit = bool(getattr(a, "ocr_src", ""))
    prev = (manifest.read(a.work).get("params") or {})
    # 关键的粘性：本次没给 --ocr-src，但选中的正是上次显式指定的那份源，
    # 说明这一趟是「沿用」而不是「重新选」。此时若把 md_src_explicit 写成 False，
    # 一次裸 `bookflow.py md` 就会把粘性弄丢——上一版修复正是这么把好源记录冲掉的。
    if not explicit and bool(prev.get("md_src_explicit")) \
            and (prev.get("md_src") or "").strip() == picked:
        explicit = True
    stage_manifest.params(a.work, md_src=picked, md_src_explicit=explicit,
                          clean_typography=bool(clean_typo))


def stage_audit(a):
    """审核：列出"字数正常但字认错"的可疑处，并生成可批量核对的对照图。"""
    out = paths.report_dir(a.work)
    if not os.path.exists(os.path.join(out, "book.md")):
        sys.exit("audit 需要先跑 md 阶段：找不到 %s" % os.path.join(out, "book.md"))
    facade("sh", sh)([
        PY, os.path.join(HERE, "audit.py"),
        "--md", os.path.join(out, "book.md"),
        "--out", os.path.join(out, "audit.txt"),
        "--json", os.path.join(out, "audit.json"),
        "--report", os.path.join(out, "report.json"),
    ])
    js = os.path.join(out, "audit.json")
    if os.path.exists(js) and os.path.getsize(js) > 2:
        facade("sh", sh)([
            PY, os.path.join(HERE, "make_review.py"),
            "--audit", js, "--ocr", facade("ocr_dir", ocr_dir)(a),
            "--pages", paths.pages_dir(a.work),
            "--out", os.path.join(out, "review.png"), "--n", "40",
        ])
    print("  审核清单 -> out/audit.txt，对照图 -> out/review.png（不自动改，需人工/VLM 裁决）")


def _deliverable_name(title, ext=".epub"):
    """交付物文件名：<slug>__<YYYYMMDD><ext>。"""
    safe = re.sub(r'[\\/:*?"<>|\r\n\t]', "-", (title or "book").strip()) or "book"
    safe = re.sub(r"\s+", " ", safe).strip(" .-") or "book"
    return "%s__%s%s" % (safe[:60], datetime.date.today().strftime("%Y%m%d"), ext)


def stage_epub(a):
    """Markdown → EPUB3。用项目自带的 epub3.py，不用外部脚本。"""
    md = os.path.join(paths.report_dir(a.work), "book.md")
    if not os.path.exists(md) or os.path.getsize(md) == 0:
        sys.exit("epub 需要非空的 book.md：%s" % md)
    book = {}
    rep_p = os.path.join(paths.report_dir(a.work), "report.json")
    if os.path.exists(rep_p):
        try:
            with open(rep_p, encoding="utf-8") as f:
                book = (json.load(f) or {}).get("book") or {}
        except (ValueError, OSError):
            book = {}
    title = a.title or book.get("title") or "未命名"
    author = a.author or book.get("author") or ""
    publisher = a.publisher or book.get("publisher") or ""
    if paths.layout_of(a.work) == paths.LAYOUT_TIERED:
        book_id = os.path.basename(os.path.abspath(a.work))
        out = os.path.join(paths.dist_dir(book_id, create=True), _deliverable_name(title))
    else:
        out = os.path.join(paths.report_dir(a.work), title + ".epub")

    cover_jpg = os.path.join(paths.report_dir(a.work), "cover.jpg")
    if a.cover and os.path.exists(a.cover):
        cover_jpg = a.cover
    elif not os.path.exists(cover_jpg):
        first = os.path.join(paths.pages_dir(a.work), "p-001.png")
        if os.path.exists(first):
            subprocess.run([PY, os.path.join(HERE, "cover.py"), "--page", first,
                            "--jpg", cover_jpg], check=False,
                           stdout=(sys.stderr if sys.stdout is sys.stderr else None))

    cmd = [PY, os.path.join(HERE, "make_epub.py"),
           "--md", md, "--out", out,
           "--title", title,
           "--toc-depth", str(a.toc_depth)]
    if author:
        cmd += ["--author", author]
    if publisher:
        cmd += ["--publisher", publisher]
    if os.path.exists(cover_jpg):
        cmd += ["--cover", cover_jpg]
    facade("sh", sh)(cmd)
    print("  成品 %s (%.1f KB)" % (out, os.path.getsize(out) / 1024))


def _mineru_source(src):
    if os.path.basename(os.path.normpath(src)) == "ocr_mineru":
        return True
    from status import _producers
    producers = _producers(src)
    main = max(producers, key=producers.get, default="")
    return main.partition(" ")[0] == "mineru"


def stage_disagree(a):
    """双模型交叉比对：找出两版 OCR 不一致的地方（分歧点 ≈ 候选错误点）。"""
    facade("check_dict", check_dict)()
    out = paths.report_dir(a.work, create=True)
    src = facade("ocr_dir", ocr_dir)(a)
    guard_disagree_source(a, src)
    alt_name = getattr(a, "ocr_alt", "") or ""
    if not alt_name:
        for cand in ("ocr_win", "ocr_tess", "ocr_alt"):
            cd = paths.ocr_dir(a.work, cand)
            if os.path.isdir(cd) and _page_jsons(cd):
                alt_name = cand
                break
    alt = os.path.join(paths.work_dir(a.work), alt_name) if alt_name else ""
    if not alt or not os.path.isdir(alt):
        sys.exit("disagree 需要第二版 OCR 目录：先跑 ocr2，或用 --ocr-alt 指定子目录（相对 --work）。\n"
                 "  现状：%s" % _describe_dirs(a.work))
    align = getattr(a, "align", "")
    if not align and (_mineru_source(src) or _mineru_source(alt)):
        align = "page"
    facade("sh", sh)([
        PY, os.path.join(HERE, "disagree.py"),
        "--a", src, "--b", alt,
        "--out", os.path.join(out, "disagree.json"),
        "--txt", os.path.join(out, "disagree.txt"),
    ] + (["--align", align] if align else []))
    print("  分歧明细 -> out/disagree.json；用 bookflow.py decisions --from disagree 转成裁决表")


def _load_source_for_decisions(out, from_, rep_p, ocr):
    """按来源名称构造一份 decisions dict；缺失返回 (None, 提示)。"""
    import decisions as dec
    if from_ == "fix":
        if not os.path.exists(rep_p):
            return None, "找不到 %s（先跑 md 阶段）" % rep_p
        return dec.from_fix_candidates(rep_p, ocr), ""
    if from_ == "qa":
        if not os.path.exists(rep_p):
            return None, "找不到 %s（先跑 md 阶段）" % rep_p
        return dec.from_qa(rep_p, ocr), ""
    src_map = {
        "disagree": (os.path.join(out, "disagree.json"),
                     os.path.join(out, "disagree.dual.json"),
                     os.path.join(out, "verify.json")),
        "audit": (os.path.join(out, "audit.json"),),
        "queue": (os.path.join(out, "review_queue.json"),),
    }
    cands = src_map[from_]
    p = next((c for c in cands if os.path.exists(c)), cands[0])
    if not os.path.exists(p):
        return None, ("找不到候选来源 %s（先跑 %s 阶段；也找过 %s）"
                      % (p, from_, "、".join(os.path.basename(c) for c in cands[1:]) or "无备选"))
    return dec.load_any(p, kind=from_, report=rep_p, ocr=ocr), ""


_RE_INTERRUPT_RC = re.compile(r"退出码\s*(130|143|-\d+|3221225786)")


def _is_interrupt_exit(exc):
    """区分用户中断信号（Ctrl-C / SIGTERM）与普通业务降级退出。"""
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code in (130, 143, 3221225786, -1073741510) or code < 0
    if isinstance(code, str):
        return bool(_RE_INTERRUPT_RC.search(code))
    return False


def stage_decisions(a):
    """把各路候选（disagree / audit / queue / fix / qa / all）统一成 decisions.json。"""
    import decisions as dec
    if getattr(a, "with_dual", False):
        print("  步骤 1：补跑第二引擎 OCR（已识别页自动跳过）…", flush=True)
        dual_ok = False
        t0 = time.time()
        try:
            dst_dir = facade("stage_ocr2", stage_ocr2)(a)
            stage_manifest.note(
                a.work, "ocr2", "ok",
                count=len(_page_jsons(dst_dir)) if dst_dir else 0,
                detail=os.path.basename(os.path.normpath(dst_dir)) if dst_dir else "",
                elapsed=time.time() - t0,
            )
            if dst_dir and not getattr(a, "ocr_alt", ""):
                a.ocr_alt = os.path.basename(os.path.normpath(dst_dir))
            dual_ok = True
        except SystemExit as e:
            if _is_interrupt_exit(e):
                stage_manifest.note(
                    a.work, "ocr2", "failed",
                    detail="已中断（退出码 %s）" % (e.code,),
                    elapsed=time.time() - t0,
                )
                raise
            msg = e.code if isinstance(e.code, str) else str(e.code)
            stage_manifest.note(
                a.work, "ocr2", "skipped",
                detail=msg[:300],
                elapsed=time.time() - t0,
            )
            print("  告警：第二引擎 OCR 跳过（%s），将仅汇总现有候选。" % msg, flush=True)
        if dual_ok:
            print("  步骤 2：执行双引擎交叉比对…", flush=True)
            try:
                facade("stage_disagree", stage_disagree)(a)
            except SystemExit as e:
                if _is_interrupt_exit(e):
                    raise
                msg = e.code if isinstance(e.code, str) else str(e.code)
                print("  告警：双引擎交叉比对跳过（%s），继续汇总其他候选。" % msg, flush=True)
        print("  步骤 3：汇总并合并校对清单…", flush=True)

    out = paths.report_dir(a.work, create=True)
    dst = getattr(a, "out", "") or paths.decisions_path(a.work)
    rep_p = os.path.join(out, "report.json")
    from_ = getattr(a, "from_", "disagree") or "disagree"
    ocr = facade("ocr_dir", ocr_dir)(a)

    if from_ == "all":
        parts = []
        disagree_src = None
        for sub in ("disagree", "audit", "fix", "qa"):
            doc_sub, _why = _load_source_for_decisions(out, sub, rep_p, ocr)
            if doc_sub is not None:
                if sub == "disagree":
                    disagree_src = dict(doc_sub.get("source") or {})
                parts.append(doc_sub)
        if not parts:
            sys.exit("找不到任何候选来源（disagree / verify / audit / report.json 都不存在）")
        picked = parts[0]
        for nxt in parts[1:]:
            picked = _merge_keep_status(picked, nxt)
        if disagree_src:
            for k in ("a", "b", "a_engine", "b_engine", "bucket", "buckets"):
                if k in disagree_src and disagree_src[k]:
                    picked["source"][k] = disagree_src[k]
        picked["source"]["queue_from"] = "all"
    else:
        picked, why = _load_source_for_decisions(out, from_, rep_p, ocr)
        if picked is None:
            sys.exit(why)

    with dec.locked(dst):
        if getattr(a, "merge", False) and os.path.exists(dst):
            old_doc = dec.read(dst)
            old_src = dict(old_doc.get("source") or {})
            picked = _merge_keep_status(old_doc, picked)
            if (old_src.get("a_engine") or old_src.get("b_engine")) and not (
                    picked.get("source", {}).get("a_engine") or picked.get("source", {}).get("b_engine")):
                for k in ("a", "b", "a_engine", "b_engine", "bucket", "buckets"):
                    if k in old_src and old_src[k]:
                        picked["source"][k] = old_src[k]
        dec.write(dst, picked)
    n = len(picked["decisions"])
    print("  裁决表 -> %s（%d 条，来源 %s）" % (dst, n, from_))
    print("  下一步：python bookflow.py apply --work %s --decisions %s [--apply]" % (a.work, dst))


def stage_decisions_guarded(a):
    """all 流程中 audit 后自动收敛候选到 review/decisions.json（失败仅告警，绝不阻塞 epub）。"""
    try:
        da = build_args(
            work=a.work,
            ocr_src=getattr(a, "ocr_src", ""),
            text_layer=getattr(a, "text_layer", "verify"),
            from_="all",
            merge=True,
        )
        facade("stage_decisions", stage_decisions)(da)
    except SystemExit as e:
        if _is_interrupt_exit(e):
            raise
        msg = e.code if isinstance(e.code, str) else str(e.code)
        print("  警告：自动汇总校对清单跳过（%s），不影响出书。" % msg)
    except Exception as e:        # noqa: BLE001
        print("  警告：自动汇总校对清单失败（%s），不影响出书。" % e)


def stage_ocr2(a):
    """第二版 OCR（Windows 原生 WinRT OCR 优先 / Tesseract 5 兜底）：包装 run_ocr2.py。"""
    import run_ocr2
    pages = paths.pages_dir(a.work)
    if not (os.path.isdir(pages) and _rendered_pages(pages)):
        sys.exit("ocr2 需要先跑 render 阶段：找不到页图 %s" % pages)
    engine = getattr(a, "engine", "auto") or "auto"
    lang = str(getattr(a, "lang", "chi_sim") or "chi_sim")
    tessdata = getattr(a, "tessdata", "") or ""
    chosen = run_ocr2.select_engine(engine, lang, "", tessdata)
    dst_name = getattr(a, "dst", "") or ("ocr_win" if chosen == "winocr" else "ocr_tess")
    dst = dst_name if os.path.isabs(dst_name) else paths.ocr_dir(a.work, dst_name, create=True)
    os.makedirs(dst, exist_ok=True)
    cmd = [
        PY, os.path.join(HERE, "run_ocr2.py"),
        "--src", pages,
        "--dst", dst,
        "--engine", engine,
        "--procs", str(a.procs),
        "--lang", lang,
        "--psm", str(getattr(a, "psm", 3)),
    ]
    if tessdata:
        cmd += ["--tessdata", tessdata]
    if getattr(a, "force", False):
        cmd.append("--force")
    limit = int(getattr(a, "limit_pages", 0) or 0)
    if limit > 0:
        cmd += ["--limit-pages", str(limit)]
    facade("sh", sh)(cmd)
    return dst


def _restore_apply_args(work, base_args):
    """从 manifest.params / manifest.input / report.json 恢复参数供 apply --then 使用。"""
    doc = manifest.read(work)
    mp = doc.get("params") or {}
    mi = doc.get("input") or {}
    rep_book = {}
    rep_p = os.path.join(paths.report_dir(work), "report.json")
    if os.path.isfile(rep_p):
        try:
            rep_book = (jsonio.read(rep_p) or {}).get("book") or {}
        except (ValueError, OSError):
            rep_book = {}
    return {
        "work": work,
        "title": getattr(base_args, "title", "") or mi.get("title") or rep_book.get("title") or "",
        "author": getattr(base_args, "author", "") or mi.get("author") or rep_book.get("author") or "",
        "publisher": getattr(base_args, "publisher", "") or mi.get("publisher") or rep_book.get("publisher") or "",
        "dpi": mp.get("dpi") or getattr(base_args, "dpi", 300),
        "procs": mp.get("procs") or getattr(base_args, "procs", 5),
        "device": mp.get("device") or getattr(base_args, "device", "auto"),
        "model": mp.get("model") or getattr(base_args, "model", "small"),
        "ocr_engine": mp.get("ocr_engine") or getattr(base_args, "ocr_engine", "rapidocr"),
        "text_layer": mp.get("text_layer") or getattr(base_args, "text_layer", "verify"),
        "no_layout": bool(mp.get("no_layout")) or bool(getattr(base_args, "no_layout", False)),
        "conservative_fix": bool(mp.get("conservative_fix")) if "conservative_fix" in mp else bool(getattr(base_args, "conservative_fix", False)),
        "clean_typography": (
            False if getattr(base_args, "clean_typography", True) is False
            else (bool(mp.get("clean_typography")) if "clean_typography" in mp
                  else bool(getattr(base_args, "clean_typography", True)))
        ),
        "toc_depth": mp.get("toc_depth") or getattr(base_args, "toc_depth", 3),
    }


def _resolve_apply_src(a):
    """解析 apply 的目标 OCR 目录名（优先显式 --src/--ocr-src，否则取 ocr_dir）。"""
    explicit = getattr(a, "src", "") or getattr(a, "ocr_src", "") or ""
    if explicit:
        return explicit
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            d = facade("ocr_dir", ocr_dir)(a)
        if d:
            return os.path.basename(os.path.normpath(d))
    except SystemExit:
        pass
    for name in active_dirs(a):
        d = paths.ocr_dir(a.work, name)
        if os.path.isdir(d) and _page_jsons(d):
            return name
    return "ocr_merged"


def stage_apply(a):
    """回填裁决表并可选串联后续阶段（layout/md/epub）。默认 dry-run。"""
    work = a.work
    src_arg = _resolve_apply_src(a)
    src_base = os.path.basename(os.path.normpath(src_arg)) if src_arg else ""
    dec_path = getattr(a, "decisions", "") or getattr(a, "out", "") or ""
    do_apply = bool(getattr(a, "do_apply", False))
    as_json = bool(getattr(a, "as_json", False))

    cmd = [PY, os.path.join(HERE, "apply_decisions.py"), "--work", work]
    if src_arg:
        cmd += ["--src", src_arg]
    if dec_path:
        cmd += ["--decisions", dec_path]
    if do_apply:
        cmd.append("--apply")

    if as_json:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", stdin=subprocess.DEVNULL)
        rc, out = p.returncode, p.stdout or ""
        if p.stderr:
            sys.stderr.write(p.stderr)
    else:
        rc, out = facade("sh_capture", sh_capture)(cmd)

    summary = parse_summary(out)
    if rc != 0:
        if as_json:
            print(json.dumps({
                "schema": "bookflow.apply", "schema_version": 1, "ok": False,
                "rc": rc, "work": work, "src": src_arg,
                "decisions": dec_path or paths.decisions_path(work),
                "dry_run": not do_apply, "summary": summary,
                "error": "apply_decisions 失败（退出码 %d）" % rc,
            }, ensure_ascii=False, indent=1))
            return rc
        sys.exit("apply_decisions.py 失败（退出码 %d）" % rc)

    then_raw = (getattr(a, "then", "") or "").strip()
    then_stages = [s.strip() for s in then_raw.split(",") if s.strip()] if (do_apply and then_raw) else []
    then_results = []
    if then_stages:
        restored = _restore_apply_args(work, a)
        mineru = (restored["ocr_engine"] == "mineru"
                  or _mineru_source(paths.ocr_dir(work, src_arg)))
        if mineru:
            restored["ocr_src"] = src_arg
        layout_rebuilt = False
        build_args_fn = build_args

        def _run_then():
            nonlocal layout_rebuilt
            for st_name in then_stages:
                if st_name == "layout":
                    if mineru or restored["no_layout"] or not _importable("rapid_layout"):
                        why = (MINERU_LAYOUT_DETAIL if mineru else
                               "--no-layout" if restored["no_layout"] else "缺少 rapid_layout 依赖")
                        print("  跳过 layout（%s），继续执行后续阶段" % why, flush=True)
                        stage_manifest.note(work, "layout", "skipped", detail=why)
                        then_results.append({"stage": "layout", "status": "skipped", "detail": why})
                        continue
                    print("  -> 后继阶段：layout", flush=True)
                    la = build_args_fn(**restored)
                    la.force = True
                    if src_base:
                        la.ocr_src = src_base
                    stage_manifest.stage(
                        work, "layout", lambda: facade("stage_layout", stage_layout)(la),
                        count_of=lambda _r: len(_page_jsons(paths.ocr_dir(work, "ocr_layout"))))
                    layout_rebuilt = True
                    then_results.append({"stage": "layout", "status": "ok"})
                elif st_name == "md":
                    print("  -> 后继阶段：md", flush=True)
                    ma = build_args_fn(**restored)
                    if (not layout_rebuilt and src_base and src_base != "ocr_layout"
                            and os.path.isdir(paths.ocr_dir(work, "ocr_layout"))
                            and _page_jsons(paths.ocr_dir(work, "ocr_layout"))):
                        ma.ocr_src = src_arg
                    stage_manifest.stage(work, "md", lambda: facade("stage_md", stage_md)(ma))
                    then_results.append({"stage": "md", "status": "ok"})
                elif st_name == "epub":
                    print("  -> 后继阶段：epub", flush=True)
                    ea = build_args_fn(**restored)
                    stage_manifest.stage(work, "epub", lambda: facade("stage_epub", stage_epub)(ea))
                    then_results.append({"stage": "epub", "status": "ok"})
                elif st_name == "audit":
                    print("  -> 后继阶段：audit", flush=True)
                    aa = build_args_fn(**restored)
                    stage_manifest.stage(work, "audit", lambda: stage_audit(aa))
                    then_results.append({"stage": "audit", "status": "ok"})
                else:
                    sys.exit("apply --then 不支持的阶段：%s（支持 layout/md/epub/audit）" % st_name)

        if as_json:
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    _run_then()
            except SystemExit as e:
                msg = e.code if isinstance(e.code, str) else str(e.code)
                print(json.dumps({
                    "schema": "bookflow.apply", "schema_version": 1, "ok": False,
                    "work": work, "src": src_arg,
                    "decisions": dec_path or paths.decisions_path(work),
                    "dry_run": not do_apply, "summary": summary,
                    "then": then_results, "error": msg,
                }, ensure_ascii=False, indent=1))
                return 1
        else:
            _run_then()

    if as_json:
        print(json.dumps({
            "schema": "bookflow.apply",
            "schema_version": 1,
            "ok": True,
            "work": work,
            "src": src_arg,
            "decisions": dec_path or paths.decisions_path(work),
            "dry_run": not do_apply,
            "summary": summary,
            "then": then_results,
        }, ensure_ascii=False, indent=1))
    return 0


def stage_table(a):
    """裁决表 <-> 人填的 Markdown 表格。"""
    out = paths.report_dir(a.work, create=True)
    dec_path = a.out or paths.decisions_path(a.work)
    cmd = [PY, os.path.join(HERE, "make_table.py"),
           "--decisions", dec_path,
           "--out", os.path.join(out, "decisions.md"),
           "--title", a.title,
           "--only", a.only]
    if a.do_import:
        md = a.do_import
        if md is True or md == "":
            md = os.path.join(out, "decisions.md")
        cmd += ["--import", md]
    facade("sh", sh)(cmd)
    if a.do_import:
        print("  下一步：python apply_decisions.py --work %s --src ocr_merged --apply" % a.work)
        print("  然后必须重跑 layout（ocr_layout 存在时 md 不会读 ocr_merged）：")
        print("    python bookflow.py layout --work %s --force" % a.work)


def stage_prune(a):
    """删掉体积大、可重生成的中间产物（pages/ 占绝大部分）。"""
    targets = {
        "pages": 450,
        "ocr": 2, "ocr_mineru": 2, "ocr_fix": 2, "ocr_alt": 2,
        "ocr_medium": 2, "ocr_merged": 2, "ocr_text": 2, "ocr_text_raw": 2,
    }
    want = a.keep.split(",") if a.keep else []
    freed = 0.0
    for name, _mb in targets.items():
        if name in want:
            continue
        d = os.path.join(paths.work_dir(a.work), name)
        if not os.path.isdir(d):
            continue
        size = sum(os.path.getsize(os.path.join(d, f))
                   for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
        shutil.rmtree(d)
        freed += size / 1024 / 1024
        print("  删除 %-12s %.1f MB" % (name, size / 1024 / 1024))
    print("  共释放 %.1f MB（保留：%s）" % (freed, ", ".join(want) or "无"))
