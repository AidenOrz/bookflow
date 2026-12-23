"""bookflow_lib.sources — OCR 目录选源、覆盖率/新鲜度检查、分歧源守卫与换书 PDF 身份守卫。"""
from __future__ import annotations

import datetime
import difflib
import os
import shutil
import sys
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Callable, Iterable

import jsonio
import manifest
import page_id
import paths

from .textlayer_ops import (
    OCR_DIRS,
    TEXTLAYER_DIR,
    _page_jsons,
    _page_no,
    active_dirs,
    textlayer_state,
    uses_mineru,
)

# 正文有多少比例与文字层相同时，判定「这个目录的正文其实来自文字层」。
TEXTLAYER_OVERLAP_MAX = 0.95

# 换书时需要作废的派生产物：全部可从新 PDF 重建，删掉是安全的。
_PDF_DERIVED_DIRS = ("pages", "ocr", "ocr_mineru", "ocr_fix", "ocr_alt", "ocr_medium",
                     "ocr_merged", "ocr_layout", "ocr_text", "ocr_text_raw")
_PDF_DERIVED_REPORTS = ("book.md", "report.json", "qa.txt", "review.png",
                        "audit.json", "audit.txt", "disagree.json", "disagree.txt",
                        "verify.json", "verify.txt",
                        "disagree.han.json", "disagree.symbol.json", "disagree.align.json")


def _dir_freshness(d):
    """目录里最新一个 json 的 mtime；空目录返回 None。"""
    try:
        ts = [os.path.getmtime(os.path.join(d, f))
              for f in os.listdir(d) if f.endswith(".json")]
    except OSError:
        return None
    return max(ts) if ts else None


def _describe_dirs(work, dirs=None):
    """把每个候选目录的状态列出来，失败时让人一眼看出缺哪一环。"""
    rows = []
    for name in (dirs or OCR_DIRS):
        d = os.path.join(work, name)
        if not os.path.isdir(d):
            rows.append("[缺失] %s" % name)
        else:
            n = len([f for f in os.listdir(d) if f.endswith(".json")])
            rows.append("[空]" if not n else "[%d json]" % n)
            rows[-1] = "%s %s" % (rows[-1], name)
    return "  ".join(rows)


def _same_text(d1, d2, sample=3):
    """两个页级目录的正文文本是否一致（抽样比 name 对应的行文本）。"""
    if not (os.path.isdir(d1) and os.path.isdir(d2)):
        return False
    f1, f2 = _page_jsons(d1), _page_jsons(d2)
    if not f1 or not f2:
        return False
    by_no1 = {}
    for f in f1:
        n = _page_no(f)
        if n is not None:
            by_no1.setdefault(n, f)
    by_no2 = {}
    for f in f2:
        n = _page_no(f)
        if n is not None:
            by_no2.setdefault(n, f)
    common = sorted(set(by_no1) & set(by_no2))[:sample]
    if not common:
        return False
    for n in common:
        try:
            t1 = [L.get("t") for L in (jsonio.read(os.path.join(d1, by_no1[n])).get("lines") or [])]
            t2 = [L.get("t") for L in (jsonio.read(os.path.join(d2, by_no2[n])).get("lines") or [])]
        except (ValueError, OSError):
            return False
        if t1 != t2:
            return False
    return True


def _dir_coverage(d, want):
    """目录 d 对所需页集合 want 的覆盖率：返回 (比例, 命中的页数)。"""
    if not want:
        return 1.0, 0
    try:
        have = {_page_no(f) for f in os.listdir(d) if f.endswith(".png.json")} - {None}
    except OSError:
        return 0.0, 0
    n = len(want & have)
    return float(n) / len(want), n


@dataclass(frozen=True)
class SourceResolution:
    """纯选源结构化结果（无 print / 无 sys.exit 副作用）。"""

    ok: bool
    chosen_dir: str
    chosen_name: str
    candidates: tuple[str, ...]
    messages: tuple[str, ...]
    warnings: tuple[str, ...]
    error: str
    text_layer_mode: str
    uses_mineru: bool
    used_saved_src: bool
    is_explicit_src: bool
    is_error_fallback: bool = False


def resolve_ocr_source(
    work: str,
    *,
    ocr_src: str = "",
    text_layer: str | None = None,
    ocr_engine: str | None = None,
    active_dirs_fn: Callable[[SimpleNamespace], Iterable[str]] | None = None,
) -> SourceResolution:
    """纯函数选源器：返回结构化 SourceResolution，绝不 print、绝不 sys.exit。

    `text_layer` 为 None 时自动继承 `manifest.params.text_layer`（缺省 "verify"）；
    `ocr_engine` 为 None 时按 "auto"（再由 `uses_mineru` 读 `manifest.params.ocr_engine`）。
    """
    mp = manifest.read_params(work)
    tl_mode = (mp.get("text_layer") or "verify") if text_layer is None else (text_layer or "verify")
    eng = "auto" if ocr_engine is None else ocr_engine
    ns = SimpleNamespace(work=work, ocr_src=ocr_src or "", text_layer=tl_mode, ocr_engine=eng)
    is_mineru = uses_mineru(ns)

    if ocr_src:
        d = os.path.join(paths.work_dir(work), ocr_src)
        if not os.path.isdir(d):
            return SourceResolution(
                ok=False, chosen_dir="", chosen_name="", candidates=(),
                messages=(), warnings=(),
                error="--ocr-src 指定的目录不存在: %s" % d,
                text_layer_mode=tl_mode, uses_mineru=is_mineru,
                used_saved_src=False, is_explicit_src=True,
            )
        name = os.path.basename(os.path.normpath(d))
        return SourceResolution(
            ok=True, chosen_dir=d, chosen_name=name, candidates=(ocr_src,),
            messages=("  OCR 源: %s（--ocr-src 指定）" % d,), warnings=(),
            error="", text_layer_mode=tl_mode, uses_mineru=is_mineru,
            used_saved_src=False, is_explicit_src=True,
        )

    pages_dir = paths.pages_dir(work)
    want = ({page_id.page_no(f) for f in os.listdir(pages_dir) if f.lower().endswith(".png")} - {None}
            if os.path.isdir(pages_dir) else set())
    dirs = tuple((active_dirs_fn or active_dirs)(ns))

    msgs: list[str] = []
    warns: list[str] = []

    if tl_mode not in ("only",) and not ocr_src and eng in ("", "auto", None):
        saved_src = (mp.get("md_src") or "").strip()
        if tl_mode == "off" and saved_src == TEXTLAYER_DIR:
            saved_src = ""
        if mp.get("md_src_explicit") and saved_src:
            sd = os.path.join(paths.work_dir(work), saved_src)
            if os.path.isdir(sd) and [f for f in os.listdir(sd) if f.endswith(".json")]:
                if not want:
                    msgs.append("  OCR 源: %s（沿用上次 --ocr-src 指定；pages/ 已清理，无法校验覆盖率）" % sd)
                    return SourceResolution(
                        ok=True, chosen_dir=sd, chosen_name=saved_src, candidates=dirs,
                        messages=tuple(msgs), warnings=tuple(warns), error="",
                        text_layer_mode=tl_mode, uses_mineru=is_mineru,
                        used_saved_src=True, is_explicit_src=False,
                    )
                cov, have = _dir_coverage(sd, want)
                if cov >= 1.0:
                    msgs.append("  OCR 源: %s（沿用上次 --ocr-src 指定）" % sd)
                    return SourceResolution(
                        ok=True, chosen_dir=sd, chosen_name=saved_src, candidates=dirs,
                        messages=tuple(msgs), warnings=tuple(warns), error="",
                        text_layer_mode=tl_mode, uses_mineru=is_mineru,
                        used_saved_src=True, is_explicit_src=False,
                    )
                w = "  警告：上次 --ocr-src 指定的 %s 只覆盖 %d/%d 页，回退按优先级选源" % (saved_src, have, len(want))
                msgs.append(w)
                warns.append(w.strip())

    picked = None
    for name in dirs:
        d = os.path.join(paths.work_dir(work), name)
        if not os.path.isdir(d):
            continue
        jsons = [f for f in os.listdir(d) if f.endswith(".json")]
        if not jsons:
            w = "  警告：%s 是空目录，跳过" % d
            msgs.append(w)
            warns.append(w.strip())
            continue
        picked = (name, d)
        break
    if picked is None:
        err = ("work 目录下没有可用的 OCR 结果（需要 %s 之一）：%s\n  现状：%s"
               % ("/".join(dirs), work, _describe_dirs(work, dirs)))
        return SourceResolution(
            ok=False, chosen_dir="", chosen_name="", candidates=dirs,
            messages=tuple(msgs), warnings=tuple(warns), error=err,
            text_layer_mode=tl_mode, uses_mineru=is_mineru,
            used_saved_src=False, is_explicit_src=False,
        )

    name, d = picked

    if want:
        if name == TEXTLAYER_DIR:
            cov, _n = _dir_coverage(d, want)
            if cov < 1.0:
                msgs.append(
                    "  提示：%s 覆盖 %d/%d 页（文字层只放有正文的页，缺的页由 "
                    "ensure_textlayer_coverage 用 OCR 补齐，按设计不换源）"
                    % (TEXTLAYER_DIR, _n, len(want))
                )
        else:
            cov, have = _dir_coverage(d, want)
            if cov < 1.0:
                best = None
                for other in dirs[dirs.index(name) + 1:]:
                    od = os.path.join(paths.work_dir(work), other)
                    if not os.path.isdir(od):
                        continue
                    oc, oh = _dir_coverage(od, want)
                    if oc > cov:
                        best = (other, od, oc, oh)
                        break
                if best:
                    msgs.append(
                        "  换源：%s 只覆盖 %d/%d 页，顺位更低的 %s 覆盖 %d/%d 页，改用后者"
                        % (name, have, len(want), best[0], best[3], len(want))
                    )
                    name, d, cov, have = best[0], best[1], best[2], best[3]
                if cov < 1.0:
                    ranked = [(name, d, cov, have)]
                    for other in dirs[dirs.index(name) + 1:]:
                        od = os.path.join(paths.work_dir(work), other)
                        if not os.path.isdir(od):
                            continue
                        oc, oh = _dir_coverage(od, want)
                        ranked.append((other, od, oc, oh))
                    ranked.sort(key=lambda x: -x[2])
                    if ranked[0][0] != name and ranked[0][2] > cov:
                        name, d, cov, have = ranked[0][0], ranked[0][1], ranked[0][2], ranked[0][3]
                        if cov >= 1.0:
                            msgs.append(
                                "  换源：改用覆盖完整的 %s（%d/%d 页）"
                                % (name, have, len(want))
                            )
                        else:
                            msgs.append(
                                "  换源：所有候选都不完整，改用覆盖最高的 %s（%d/%d 页）"
                                % (name, have, len(want))
                            )
                    if cov < 1.0:
                        msgs.append("  " + "!" * 68)
                        inc = ("没有任何 OCR 结果覆盖整本书：%s 只有 %d/%d 页，%d 页正文会从成书里消失"
                               % (name, have, len(want), len(want) - have))
                        msgs.append("  " + inc)
                        warns.append(inc)
                        msgs.append("  现状：%s" % "  ".join("%s=%d/%d" % (n, h, len(want))
                                                              for n, _d, _c, h in ranked))
                        msgs.append("  先补跑 ocr / repair / layout，或加 --ocr-src 指定完整的那份。")
                        msgs.append("  " + "!" * 68)

    mine = _dir_freshness(d)
    for other in dirs[dirs.index(name) + 1:]:
        if is_mineru and name == "ocr_mineru" and other == TEXTLAYER_DIR:
            continue
        od = os.path.join(paths.work_dir(work), other)
        if not os.path.isdir(od):
            continue
        theirs = _dir_freshness(od)
        if mine and theirs and theirs > mine:
            fmt = lambda t: datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")
            w = ("  警告：%s 比 %s 旧（%s < %s），仍按优先级选中 %s。\n"
                 "        若刚回填过裁决，请先重跑 layout，或用 --ocr-src %s"
                 % (name, other, fmt(mine), fmt(theirs), name, other))
            msgs.append(w)
            warns.append(w.strip())
            break
    if name == TEXTLAYER_DIR:
        why = []
        for lower in ("ocr_merged", "ocr_fix", "ocr"):
            od = os.path.join(paths.work_dir(work), lower)
            why.append("%s %s" % (lower, "存在" if os.path.isdir(od) else "未生成"))
        msgs.append("  正文源: %s（PDF 自带文字层；优先级高于 %s，且没有人工裁决过的 ocr_merged）"
                    % (TEXTLAYER_DIR, "、".join(why)))
    elif tl_mode == "verify" and os.path.isdir(paths.ocr_dir(work, TEXTLAYER_DIR)) and textlayer_state(work)[0]:
        same = _same_text(d, paths.ocr_dir(work, TEXTLAYER_DIR))
        if same:
            msgs.append("  正文源: %s（由文字层 %s 加 region 标签派生，正文文本仍是文字层的）"
                        % (name, TEXTLAYER_DIR))
        else:
            msgs.append("  提示：正文源是 %s，不是文字层 %s（文字层在优先级里低于人工裁决过的 "
                        "ocr_merged；要强制用文字层加 --ocr-src %s）"
                        % (name, TEXTLAYER_DIR, TEXTLAYER_DIR))
    msgs.append("  OCR 源: %s（按优先级）" % d)
    return SourceResolution(
        ok=True, chosen_dir=d, chosen_name=name, candidates=dirs,
        messages=tuple(msgs), warnings=tuple(warns), error="",
        text_layer_mode=tl_mode, uses_mineru=is_mineru,
        used_saved_src=False, is_explicit_src=False,
    )


def resolve_for_run(run_root: str, *, prefer_src: str = "", allow_fallback_on_error: bool = False) -> SourceResolution:
    """面向 status / WebUI / 裁图 / review_sheet 的统一选源入口。

    自动从 `manifest.params` 继承 `text_layer` 与 `ocr_engine`，与 CLI 实际运行口径一致；
    若测试通过 `mock.patch(bookflow, "ocr_dir", ...)` 替换了 `bookflow.ocr_dir`，会透传调用
    并在异常时返回 `SourceResolution(ok=False, error=...)`。
    """
    mp = manifest.read_params(run_root)
    tl_mode = mp.get("text_layer") or "verify"
    eng = "auto"
    ns = SimpleNamespace(work=run_root, ocr_src="", text_layer=tl_mode, ocr_engine=eng)
    is_mineru = uses_mineru(ns)
    dirs = tuple(active_dirs(ns))

    bf_mod = sys.modules.get("bookflow")
    patched = getattr(bf_mod, "ocr_dir", None) if bf_mod is not None else None
    if patched is not None and patched is not ocr_dir:
        import contextlib
        import io
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                chosen = patched(ns)
        except (SystemExit, Exception) as e:
            err = str(e).splitlines()[0] if str(e) else type(e).__name__
            return SourceResolution(
                ok=False, chosen_dir="", chosen_name="", candidates=dirs,
                messages=(), warnings=(err,), error=err,
                text_layer_mode=tl_mode, uses_mineru=is_mineru,
                used_saved_src=False, is_explicit_src=False,
                is_error_fallback=True,
            )
        chosen_str = chosen or ""
        cname = os.path.basename(os.path.normpath(chosen_str)) if chosen_str else ""
        msgs = tuple(ln for ln in buf.getvalue().splitlines() if ln.strip())
        return SourceResolution(
            ok=bool(chosen_str), chosen_dir=chosen_str, chosen_name=cname, candidates=dirs,
            messages=msgs, warnings=(), error="" if chosen_str else "没有可用的 OCR 结果",
            text_layer_mode=tl_mode, uses_mineru=is_mineru,
            used_saved_src=False, is_explicit_src=False,
        )

    res = resolve_ocr_source(run_root, text_layer=tl_mode, ocr_engine=eng)
    if prefer_src:
        ps = os.path.basename(os.path.normpath(str(prefer_src)))
        if ps:
            blocked = (tl_mode == "only" and ps != TEXTLAYER_DIR) or (tl_mode == "off" and ps == TEXTLAYER_DIR)
            if not blocked:
                new_cands = (ps,) + tuple(c for c in res.candidates if c != ps)
                pd = os.path.join(paths.work_dir(run_root), ps)
                if os.path.isdir(pd) and _page_jsons(pd):
                    return SourceResolution(
                        ok=True, chosen_dir=pd, chosen_name=ps, candidates=new_cands,
                        messages=res.messages, warnings=res.warnings, error="",
                        text_layer_mode=res.text_layer_mode, uses_mineru=res.uses_mineru,
                        used_saved_src=res.used_saved_src, is_explicit_src=False,
                    )
                return SourceResolution(
                    ok=res.ok, chosen_dir=res.chosen_dir, chosen_name=res.chosen_name,
                    candidates=new_cands, messages=res.messages, warnings=res.warnings,
                    error=res.error, text_layer_mode=res.text_layer_mode,
                    uses_mineru=res.uses_mineru, used_saved_src=res.used_saved_src,
                    is_explicit_src=res.is_explicit_src,
                )
    if not res.ok and allow_fallback_on_error:
        from .textlayer_ops import MINERU_DIRS
        fb = MINERU_DIRS if is_mineru else OCR_DIRS
        return SourceResolution(
            ok=False, chosen_dir="", chosen_name="", candidates=fb,
            messages=res.messages, warnings=res.warnings + ((res.error,) if res.error else ()),
            error=res.error, text_layer_mode=tl_mode, uses_mineru=is_mineru,
            used_saved_src=False, is_explicit_src=False,
        )
    return res


def ocr_dir(a):
    """按优先级挑 OCR 结果目录（resolve_ocr_source 的 CLI 薄包装）。"""
    res = resolve_ocr_source(
        a.work,
        ocr_src=getattr(a, "ocr_src", "") or "",
        text_layer=getattr(a, "text_layer", "verify"),
        ocr_engine=getattr(a, "ocr_engine", "auto"),
    )
    for line in res.messages:
        print(line)
    if not res.ok:
        sys.exit(res.error)
    return res.chosen_dir


def _sample_lines(d, max_files=80):
    """抽若干页取行文本（只读 lines[].t）。目录不可读/为空时返回 []。"""
    out = []
    try:
        names = [f for f in os.listdir(d) if f.endswith(".png.json")]
    except OSError:
        return out
    for f in sorted(names)[:max_files]:
        try:
            doc = jsonio.read(os.path.join(d, f))
        except (ValueError, OSError):
            continue
        out.extend((L.get("t") or "") for L in (doc.get("lines") or []))
    return out


def textlayer_overlap(work, name, max_files=80):
    """目录 name 的正文有多少来自 ocr_text（PDF 文字层）。返回 0..1 或 None。"""
    te = paths.ocr_dir(work, TEXTLAYER_DIR)
    dd = paths.ocr_dir(work, name)
    if not os.path.isdir(te) or not os.path.isdir(dd):
        return None
    et = _sample_lines(te, max_files)
    o = _sample_lines(dd, max_files)
    if not et or not o:
        return None
    sm = difflib.SequenceMatcher(None, et, o, autojunk=False)
    same = sum(b.size for b in sm.get_matching_blocks())
    return float(same) / len(o)


def guard_disagree_source(a, src):
    """disagree 阶段的源守卫：拒绝「正文其实来自文字层」的目录。"""
    if getattr(a, "ocr_src", ""):
        return True
    name = os.path.basename(os.path.normpath(src))
    ov = textlayer_overlap(a.work, name)
    if ov is None or ov < TEXTLAYER_OVERLAP_MAX:
        return True
    if getattr(a, "force", False):
        print("  " + "!" * 68)
        print("  警告：%s 有 %.0f%% 的正文来自文字层 %s，--force 已放行。"
              % (name, 100 * ov, TEXTLAYER_DIR))
        print("        这样得到的分歧里会有大量断行/编码差异，不是识别错误。")
        print("  " + "!" * 68)
        return True
    sys.exit(
        "disagree 需要两个**独立**的 OCR 来源，但选中的 %s 有 %.0f%% 的正文\n"
        "来自 PDF 文字层 %s（它不是独立 OCR，是文字层加了 region 标签）。\n"
        "\n"
        "文字层与 OCR 之间的差异大部分是**断行和编码**差异，不是识别错误：\n"
        "实测这本书会产出 2826 条候选，其中 45%% 是断行错位、33%% 是非汉字差异，\n"
        "真正该人看的汉字错字只占 22%%。\n"
        "\n"
        "三条出路：\n"
        "  1) 用真正的 OCR 当 A 侧：  --ocr-src ocr_fix\n"
        "  2) 指定第二版 OCR：        --ocr-alt <目录>（当前是 %s）\n"
        "  3) 确认要硬跑（会产出大量噪音）：--force\n"
        % (name, 100 * ov, TEXTLAYER_DIR, getattr(a, "ocr_alt", "") or "未指定")
    )


def _pdf_sha(path):
    """PDF 内容指纹；读不到返回空串（不能因为算不出哈希就挡住流水线）。"""
    return manifest.sha256_of(path) if path and os.path.isfile(path) else ""


def invalidate_for_new_pdf(work):
    """把换书后不再成立的所有派生产物作废，返回人话清单。"""
    done = []
    workdir = paths.work_dir(work)
    for name in _PDF_DERIVED_DIRS:
        d = os.path.join(workdir, name)
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
            done.append(name + "/")
    rep = paths.report_dir(work)
    for name in _PDF_DERIVED_REPORTS:
        p = os.path.join(rep, name)
        if os.path.isfile(p):
            os.remove(p)
            done.append(name)
    images = paths.images_dir(work)
    if os.path.isdir(images):
        shutil.rmtree(images, ignore_errors=True)
        done.append("images/")
    dec_p = paths.decisions_path(work)
    if os.path.isfile(dec_p):
        ts = time.strftime("%Y%m%d-%H%M%S")
        bak = os.path.join(paths.backup_dir(work, create=True), "decisions", ts)
        os.makedirs(bak, exist_ok=True)
        shutil.move(dec_p, os.path.join(bak, os.path.basename(dec_p)))
        done.append("review/decisions.json → %s（旧书的裁决，未删除）"
                    % os.path.relpath(bak, work))
    doc = manifest.read(work)
    if doc.get("stages"):
        doc["stages"] = {}
        manifest.write(work, doc)
    return done


def guard_pdf_identity(a):
    """换了 PDF 内容就不许复用旧产物。返回 True 表示可以继续。"""
    pdf = getattr(a, "pdf", "") or ""
    if not pdf or not os.path.isfile(pdf):
        return True
    new_sha = _pdf_sha(pdf)
    if not new_sha:
        print("  提示：算不出 %s 的内容指纹（读不了？），跳过换书检查" % os.path.basename(pdf))
        return True
    old_sha = str((manifest.read(a.work).get("input") or {}).get("sha256") or "")
    if not old_sha or old_sha == new_sha:
        return True
    derived = [n for n in _PDF_DERIVED_DIRS
               if os.path.isdir(os.path.join(paths.work_dir(a.work), n))]
    if not derived:
        print("  提示：PDF 内容与 manifest 记录的不同（%s -> %s），但还没有派生产物，继续"
              % (old_sha[:12], new_sha[:12]))
        return True
    new_run = bool(getattr(a, "new_run", False))
    if getattr(a, "force", False) or new_run:
        why = "--new-run（当作新的一本书）" if new_run else "--force"
        print("  " + "!" * 68)
        print("  PDF 内容已更换（%s -> %s），按 %s 作废旧派生产物"
              % (old_sha[:12], new_sha[:12], why))
        for line in invalidate_for_new_pdf(a.work):
            print("    作废 %s" % line)
        if new_run:
            doc = manifest.read(a.work)
            hist = list(doc.get("input_history") or [])
            hist.append({"sha256": old_sha, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                         "reason": "new-run"})
            doc["input_history"] = hist
            manifest.write(a.work, doc)
        print("  " + "!" * 68)
        return True
    sys.exit(
        "PDF 内容与上次记录的不同（%s -> %s），但这本的工作目录里已有旧书的派生产物：\n"
        "  %s\n"
        "继续复用会拿旧书的页图/文字层排出别人的书，而每行日志、每个退出码都正常。\n"
        "\n"
        "三条出路：\n"
        "  1) 作废旧产物后重跑（推荐）：加 --force，pages/ 与各 OCR 目录会被清空重建\n"
        "  2) 换一个新书 ID：让两本书各自有工作目录，旧书产物一点不动\n"
        "  3) 确认就是同一本书（只是 PDF 被重导出过）：加 --force 即可\n"
        "\n"
        "注意：review/decisions.json 是唯一不可重建的产物，作废时会挪进 %s 而不会删除。\n"
        % (old_sha[:12], new_sha[:12], "、".join(derived),
           os.path.join(paths.work_dir(a.work), ".backup", "decisions")))
