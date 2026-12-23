#!/usr/bin/env python
"""status — 一条命令回答「这本书现在到哪一步、卡在哪、下一步该做什么」。

## 为什么需要它（实测依据）

在这条命令存在之前，一个 agent（或一个半年后接手的人）想弄清一本书的状态，必须做四件苦工：

1. **自己 ls 翻目录**，判断 `ocr/` 和 `ocr_layout/` 到底哪个是当前正文源。
   而目录存在 ≠ 阶段跑完（IO-CONVENTIONS §2 O5：`runs/sengguan/work/ocr_text` 只剩一个
   `_textlayer.meta`，与「还没跑」在文件系统上一模一样），也 ≠ 覆盖全书
   （实测 `ocr_layout` 可能只有 1 页却按优先级压住有全书的 `ocr_fix`）。
2. **自己写 Python 解析 `report.json`**，把段落异常按类拆开。
3. **自己数 `decisions.json`** 还剩多少条、哪个引擎对出来的、能不能切片看图。
4. **自己猜下一步**，猜错的代价是重跑半小时 OCR。

而 report.json 这一层还埋着一个**静默截断**：`qa.para_issues` 最多只存 60 条、
`short_lines` / `low_score` 各 40 条（`qa.py:182-184` 的上限），可
`issue_counts.para_issues` 那种"全量计数"根本不存在——实测 lacan 的 report.json 里
段落异常 60 条，而重算 book.md 得到 **619 条**（SHORT_PARA 182 / NO_END_PUNCT 406 /
DUP_PARA 31）。**任何人只看 report.json 都会把 619 个问题读成 60 个。**

所以这里做三件 report.json 做不到的事：

* **如实报「清单条数」与「全量条数」两个数**，并把差异标成 truncated；
* **重算**（`qa.check_paragraphs` 在真书上只要 1~2 ms，实测四本：2/1/1/1 ms），
  所以全量数字是现算的，不是猜的；
* 把段落异常**映射回 PDF 页码**（用 `report.json` 的 `layout.page_map` 二分查，
  与 `audit.py` 同一个口径）——段落异常本来只有 book.md 的行号，行号对不上原书页，
  拿到手也没法翻。

## 输出契约

`--json` 时 **stdout 只有一份 JSON**（进度行/告警一律走 stderr），供 agent 直接 `json.loads`。
字段见 `collect()` 的 docstring。人读模式是同一份数据的文字版，两个模式不会说两套话。

## 退出码

| 码 | 含义 |
|---|---|
| 0 | 没有阻塞项（有可能还有待裁决条目，那不是错误） |
| 2 | run 不存在 |
| 3 | 有阻塞项：某阶段 failed，或下一步要做的事现在做不了（`can_run=false`） |
| 1 | 参数错 |

## 与 WebUI 的关系

`GET /api/state` 已经在做同一件事，但它**只存在于本机 HTTP 服务里**：
agent 想知道状态就得先起一个 `ui` 进程。这个模块把同一份事实搬到 CLI，
数据来源逐项对齐（都走 `runs.stage_list()` / `paths` / `decisions`），
不重写一套判据——本项目已经因为"同一件事写在两个地方"栽过两次。
"""
import argparse
import collections
import io
import json
import os
import shutil
import sys
import time
import unicodedata
import contextlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import jsonio                  # noqa: E402
import manifest as mf          # noqa: E402
import page_id                 # noqa: E402
import paths                   # noqa: E402
import runs                    # noqa: E402
import stdio                   # noqa: E402
from decisions_core.schema import is_active_pending, is_invalid, is_locatable  # noqa: E402

# 正文源的候选目录。**这是 runs.OCR_PRIORITY 的超集**：runs 那份只用于「md 能读到
# 哪一份」的判断，是运行期契约；这里还要报告已经存在但不参与选源的目录
# （ocr_alt / ocr_tess / ocr_medium / ocr_text_raw），否则人看不到"我明明跑过第二引擎"。
ALL_OCR_DIRS = runs.OCR_PRIORITY + ("ocr_win", "ocr_alt", "ocr_tess", "ocr_medium", "ocr_text_raw")

# 看 producer 时**逐页读**，不设抽样上限：`ocr_text` 是混血目录（文字层 +
# OCR 补齐页），抽样会把身份答反，见 _producers() 的 docstring。
# 成本实测：lacan 一个目录 310 页 ≈ 0.05 秒（热缓存）。

# 阶段名 -> 人话。与 webui/static/js/ui.js 的 STAGE_LABELS 同一套词，
# 但**不共用一个数据源**：前端是 JS，这里不能 import。两边一旦分叉，
# 界面与命令行就会对同一个阶段叫两个名字，那不是能靠注释约束住的事——
# 测试里用同一个断言钉住（tests/test_status.py::test_stage_labels_match_webui）。
STAGE_CN = {
    "render": "渲染（PDF→页图）",
    "textlayer": "文字层（抽 PDF 自带文字）",
    "ocr": "OCR（识别每页文字）",
    "repair": "修复（逐行补识别）",
    "layout": "版面（标题/段落/脚注）",
    "md": "Markdown（正文与目录）",
    "verify": "核对（文字层×OCR 对账）",
    "audit": "审核（形近字清单）",
    "epub": "成品（打包 EPUB）",
}

STATUS_CN = {"ok": "完成", "degraded": "降级", "failed": "失败",
             "skipped": "跳过", "missing": "未跑", "running": "正在跑"}
LEVEL_CN = {"error": "阻断", "warn": "警告", "info": "提示"}

# report.json 里各清单的存储上限（qa.py:179-184）。超过上限的部分只留在 book.md 里，
# 所以必须重算才能拿到全量——这正是本模块存在的核心理由。
TRUNCATED_LISTS = {"para_issues": 60, "short_lines": 40, "low_score": 40,
                   "cross_page_sample": 40}


def _rel(root, p):
    """相对路径；**越出 root 时退回绝对路径**。

    `dist/<book-id>/x.epub` 本来就在仓库根里，与 run 目录却是兄弟关系——
    对 `runs/lacan` 而言它算出来是 `../../dist/lacan/x.epub`。那种一串
    `../` 的路径贴给人看等于没给，直接给绝对路径更好用。
    """
    r = mf.rel(root, p)
    if not r or r.startswith(".."):
        return os.path.abspath(p).replace("\\", "/")
    return r


def _page_no(name):
    """文件名里的页号（`p-004.png.json` -> 4）。取不到返回 None（委托 page_id.page_no）。"""
    return page_id.page_no(name)


# ---------------------------------------------------------------------------
# 环境自检（doctor）
# ---------------------------------------------------------------------------
def doctor():
    """环境与依赖自检。**绝不 sys.exit**，只如实说哪一项缺、缺了会让哪个阶段跑不了。

    为什么不用 `bookflow.check_env()`：那个函数的设计目的是"拦住这次运行"，
    所以它 sys.exit。而自检命令的用途恰恰相反——它要在**跑不了的情况下也能跑完**，
    把全部缺项一次列清楚。实测踩过：`check_env` 只报第一个缺失阶段，
    用户补装一个再重跑、又冒出一个，来回三轮。
    """
    from bookflow_lib.env import detect_onnx_backend, inject_bundled_runtime_path
    inject_bundled_runtime_path()

    def mod(name):
        try:
            __import__(name)
            return True
        except Exception:        # noqa: BLE001  ImportError 之外还有 .pyd 加载失败
            return False

    def exe(name):
        return shutil.which(name) or ""

    from bookflow_lib.env import detect_mineru
    mineru = detect_mineru()
    mineru_ok = bool(mineru.get("available") and mineru.get("gpu_ok"))

    items = []
    # optional=True 的项：缺了只是功能降级，**不是跑不了**。
    # pypdf 只影响"PDF 书签优先"与元信息猜测（textlayer 会退回目录页识别）；
    # tesseract 只被 disagree 用，而 disagree 本来就不在出书主干里。
    # MinerU 已就绪时，rapidocr/rapid_layout 同样降级为可选。
    for name, why, stages, optional in (
        ("PIL", "裁图 / 封面 / 对照图", ["render", "layout", "audit", "epub"], False),
        ("numpy", "版面分析与对照图", ["layout", "audit"], False),
        ("rapidocr", "主 OCR 引擎", ["ocr", "repair"], False),
        ("rapid_layout", "版面区域标签", ["layout"], False),
        ("jieba", "中文词表（也可用仓库根的 dict.txt）", ["audit", "disagree"], False),
        ("pypdf", "读 PDF 书签与元信息（缺了退回目录页识别）", ["textlayer", "epub"], True),
    ):
        if mineru_ok and name == "rapidocr":
            optional = True
            why = "主 OCR 引擎（MinerU 已就绪，可选）"
        elif mineru_ok and name == "rapid_layout":
            optional = True
            why = "版面区域标签（MinerU 自带版面，可选）"
        ok = mod(name)
        if name == "jieba" and not ok:
            ok = os.path.exists(os.path.join(HERE, "dict.txt"))
        fix_msg = "" if ok else ("pip install %s（或在 bookflow.env 设置 BOOKFLOW_PYTHON）" % name)
        items.append({"kind": "python", "name": name, "ok": ok, "optional": optional,
                      "why": why, "stages": stages,
                      "fix": fix_msg})

    for name, why, stages, optional in (
        ("pdftoppm", "PDF → 页图", ["render"], False),
        ("pdftotext", "抽 PDF 自带文字层", ["textlayer"], False),
        ("pdfinfo", "读页数 / 元信息", ["upload", "render"], True),
        ("tesseract", "第二 OCR 引擎（交叉比对用）", ["disagree"], True),
    ):
        p = exe(name)
        items.append({"kind": "external", "name": name, "ok": bool(p), "path": p,
                      "optional": optional, "why": why, "stages": stages,
                      "fix": "" if p else "装 poppler 并加进 PATH" if name.startswith("pdf")
                      else "装 tesseract 并加进 PATH"})

    vram_mib = mineru.get("vram_mib")
    vram_label = ("%d MiB" % vram_mib) if isinstance(vram_mib, (int, float)) else "未检测到显存"
    items.append({"kind": "external", "name": "mineru", "optional": True,
                  "ok": mineru_ok,
                  "path": mineru.get("kit") or "",
                  "why": "MinerU standard 识别与版面（%s）" % vram_label,
                  "stages": ["ocr"], "fix": mineru.get("reason") or ""})

    # Windows 原生 WinRT OCR（零安装第二 OCR 引擎，可选）
    if os.name == "nt":
        try:
            import run_ocr2
            wlangs = run_ocr2.winocr_available_languages()
        except Exception:
            wlangs = []
        w_ok = any(str(x).lower().startswith("zh-hans") for x in wlangs)
        items.append({
            "kind": "external",
            "name": "winocr",
            "ok": w_ok,
            "path": ("WinRT (%s)" % ", ".join(wlangs)) if wlangs else "",
            "optional": True,
            "why": "Windows 原生第二 OCR 引擎（交叉比对用）",
            "stages": ["ocr2", "disagree"],
            "fix": "" if w_ok else "在 Windows 设置 → 语言和区域 安装简体中文（含 OCR）",
        })

    missing = [x["name"] for x in items if not x["ok"]]
    missing_required = [x["name"] for x in items if not x["ok"] and not x["optional"]]
    # 逐阶段汇总：哪一个阶段现在**一定**跑不了。这比"缺了哪些包"更好用，
    # 因为人问的是"我还能不能往下走"。只在**必需项**缺失时才算跑不了。
    blocked = {}
    for x in items:
        if x["ok"] or x["optional"]:
            continue
        for s in x["stages"]:
            blocked.setdefault(s, []).append(x["name"])
    data_root, data_mode = paths.data_root_mode()
    return {"ok": not missing_required, "missing": missing,
            "missing_required": missing_required, "items": items,
            "blocked_stages": blocked,
            "python": sys.executable,
            "python_version": "%d.%d.%d" % sys.version_info[:3],
            "app_version": paths.APP_VERSION,
            "data_root": data_root,
            "data_mode": data_mode,
            "onnx_backend": detect_onnx_backend()}


# ---------------------------------------------------------------------------
# OCR 目录状态
# ---------------------------------------------------------------------------
def _producers(d):
    """逐页看这个目录的页 JSON 是哪个 producer 写的。返回 {描述: 命中页数}。

    ## 为什么不再抽样

    上一版只读前 8 页（常量化成 `PRODUCER_SAMPLE`，现已删除），理由是
    「同一目录的页来自同一次运行」。
    `ocr_text` 让这个前提露馅了：它是混血目录——正文来自 PDF 文字层
    （`pdftotext`），没有文字层的那几页由 `ensure_textlayer_coverage` 拿 OCR
    结果补齐（`rapidocr-repair`）。实测 `runs/lacan` 的真实构成是
    286 页 pdftotext + 24 页 rapidocr-repair，而排序后前 8 页里恰好 5 页是补齐页，
    抽样于是报成「以 rapidocr-repair 为主」——**刚好把身份说反**。

    成本不是理由：310 页全量读一遍 0.05 秒（热缓存）。这个字段存在的全部意义
    就是回答「这份正文是谁产的」，为了省几十毫秒把它答错，等于没有这个字段。
    """
    got = collections.Counter()
    try:
        names = sorted(f for f in os.listdir(d) if f.endswith(".png.json"))
    except OSError:
        return {}
    for f in names:
        try:
            doc = jsonio.read(os.path.join(d, f))
        except (ValueError, OSError):
            continue
        p = (doc or {}).get("producer") or {}
        name = str(p.get("name") or "未知来源")
        ver = str(p.get("version") or "").strip()
        got[("%s %s" % (name, ver)).strip()] += 1
    return dict(got)


def _ocr_dirs(root):
    """每个 OCR 目录：有多少页、覆盖全书多少页、多新、谁产的。"""
    work = paths.work_dir(root)
    try:
        want = {_page_no(f) for f in os.listdir(paths.pages_dir(root))
                if f.lower().endswith(".png")} - {None}
    except OSError:
        want = set()
    out = []
    for name in ALL_OCR_DIRS:
        d = os.path.join(work, name)
        if not os.path.isdir(d):
            continue
        try:
            names = [f for f in os.listdir(d) if f.endswith(".png.json")]
        except OSError:
            names = []
        have = {_page_no(f) for f in names} - {None}
        newest = 0.0
        try:
            for f in names[:1]:
                newest = os.path.getmtime(os.path.join(d, f))
            # mtime 只看首页会骗人（回填只改命中页），这里取整个目录的最新一件
            newest = max([os.path.getmtime(os.path.join(d, f)) for f in names] or [0.0])
        except OSError:
            pass
        cov = (float(len(have & want)) / len(want)) if want else 1.0
        out.append({
            "name": name,
            "exists": True,
            "pages": len(names),
            "covered": len(have & want),
            "want": len(want),
            "coverage": round(cov, 4),
            "updated": (time.strftime("%Y-%m-%dT%H:%M:%S",
                                      time.localtime(newest)) if newest else ""),
            "producers": _producers(d),
            # 是否参与 md 选源：与 runs.OCR_PRIORITY 同一清单
            "in_priority": name in runs.OCR_PRIORITY,
        })
    # 覆盖不全的排在后面也要能一眼看出：按覆盖率降序
    out.sort(key=lambda x: (-x["coverage"], ALL_OCR_DIRS.index(x["name"])))
    return out


def _chosen_source(root):
    """md 现在会读哪个 OCR 目录，以及它自己给出的理由。返回 (名字, 说明)。

    统一走 `bookflow_lib.sources.resolve_for_run(root)`（自动继承 manifest.params
    的 text_layer 与 ocr_engine），不再另写一套选源逻辑或硬编码默认值。
    """
    try:
        from bookflow_lib.sources import resolve_for_run
        res = resolve_for_run(root)
    except Exception as e:       # noqa: BLE001
        return "", "选源时出错：%s" % e
    if not res.ok:
        return "", res.error.splitlines()[0] if res.error else "没有可用的 OCR 结果"
    notes = [ln.strip() for ln in res.messages if ln.strip()]
    return res.chosen_name, " ｜ ".join(notes)


# ---------------------------------------------------------------------------
# 裁决表状态
# ---------------------------------------------------------------------------
def _decisions(root):
    """待裁决队列：多少条、怎么分布、谁产的、能不能看图、租约在谁手上。"""
    import decisions as dec
    p = paths.decisions_path(root)
    if not os.path.exists(p):
        return {"present": False, "path": mf.rel(root, p),
                "hint": "还没有裁决表：先跑 decisions 阶段（候选来自 disagree 或 audit）"}
    try:
        doc = dec.read(p)
    except (ValueError, OSError) as e:
        return {"present": False, "path": mf.rel(root, p),
                "error": "裁决表读不出来：%s" % e}
    items = doc.get("decisions") or []
    stats = {"A": 0, "B": 0, "C": 0, "?": 0}
    status = collections.Counter()
    locatable = 0
    unlocatable = 0
    pending_active = 0
    by = collections.Counter()
    for e in items:
        v = e.get("verdict") or "?"
        st = e.get("status") or "pending"
        stats[v] = stats.get(v, 0) + 1
        status[st] += 1
        if not is_invalid(e):
            if is_locatable(e):
                locatable += 1
            else:
                unlocatable += 1
            if is_active_pending(e):
                pending_active += 1
        if e.get("by"):
            by[str(e["by"])] += 1
    src = doc.get("source") or {}
    collab = dec.collab_stats(doc)
    out = {
        "present": True,
        "path": mf.rel(root, p),
        "revision": dec.revision_of(doc),
        "total": len(items),
        "pending": pending_active,
        "stats": stats,
        "status": dict(status),
        # 能切片的条数 = 非失效且有 page + y0 的条数；total == locatable + unlocatable + invalid。
        "locatable": locatable,
        "unlocatable": unlocatable,
        "invalid": int(status.get("invalid", 0)),
        "source": {"a": src.get("a") or "", "b": src.get("b") or "",
                   "queue_from": src.get("queue_from") or "",
                   "a_engine": src.get("a_engine") or {},
                   "b_engine": src.get("b_engine") or {},
                   "bucket": src.get("bucket") or ""},
        # 归属：有人判过的才出现。人机协同必须能事后区分"谁判的"。
        "by": dict(by),
        # 协同口径：分级、AI/规则/人工分布、多次改判升级数、高频可归纳组
        "levels": collab["levels"],
        "l3_pending": collab["l3_pending"],
        "escalated": collab["escalated"],
        "need_line_confirm": collab["need_line_confirm"],
        "collab": collab["actors"],
        "high_freq_groups": collab["high_freq_groups"],
    }
    try:
        import lease
        out["lease"] = lease.state(doc)
    except Exception as e:       # noqa: BLE001  租约是可选能力，缺了不影响状态汇总
        out["lease"] = {"present": False, "unavailable": str(e)}
    return out


# ---------------------------------------------------------------------------
# 质检 / 报告状态
# ---------------------------------------------------------------------------
def _md_line_offsets(md):
    """book.md 每一行起始的字符偏移（0 基）。用来把行号换成 page_map 的偏移。"""
    offs, pos = [], 0
    for ln in md.split("\n"):
        offs.append(pos)
        pos += len(ln) + 1
    return offs


def _qa(root):
    """质检状态：report.json 里存了什么、book.md 重算得到什么、差在哪里。

    **两支都要报，且必须能看出不一致**。report.json 是上一个 md 阶段写死的快照，
    book.md 是当前正文；二者不同步时（有人手改过 book.md，或 md 之后又动过），
    只看 report.json 就会对着过期清单做判断——这类"静默过期"是本项目的头号风险。
    """
    import qa as _qa
    rep_path = os.path.join(paths.report_dir(root), "report.json")
    md_path = paths.book_md(root)
    out = {"report_json": mf.rel(root, rep_path), "book_md": mf.rel(root, md_path)}

    rep = {}
    if os.path.exists(rep_path):
        try:
            rep = jsonio.read(rep_path) or {}
        except (ValueError, OSError) as e:
            out["error"] = "report.json 读不出来：%s" % e
            rep = {}
    q = (rep.get("qa") or {})
    lay = (rep.get("layout") or {})
    page_map = lay.get("page_map") or []
    rep_params = rep.get("params") or {}

    stored = {}
    for k, cap in TRUNCATED_LISTS.items():
        stored[k] = {"kept": len(q.get(k) or []), "cap": cap}
    out["stored"] = {
        "issue_counts": q.get("issue_counts") or {},
        "lists": stored,
        "pages": q.get("pages"),
        "cjk_chars": q.get("cjk_chars"),
        "cross_page_breaks": q.get("cross_page_breaks"),
        "notes": q.get("notes") or {},
        "dashes": q.get("dashes") or {},
        "low_score_applicable": q.get("low_score_applicable", True),
        "src": (rep_params.get("src") or "").strip(),
        "review_warnings": rep.get("review_warnings") or lay.get("review_warnings") or [],
    }
    # 脚注锚定率：layout.notes 是"连上/孤立"，qa.notes 是"引用/定义是否闭合"。
    # 两个都报，因为它们的失败方式不同：前者是漏连（可接受），后者是断链（不可接受）。
    lnotes = lay.get("notes") or {}
    if lnotes.get("total"):
        linked = int(lnotes.get("linked") or 0)
        out["stored"]["note_anchor"] = {
            "total": lnotes.get("total"), "linked": linked,
            "orphan": lnotes.get("orphan"),
            "rate": round(float(linked) / max(1, int(lnotes.get("total"))), 4),
        }

    if not os.path.exists(md_path):
        out["recount"] = {"available": False,
                          "why": "没有 book.md（先跑 md 阶段）"}
        return out
    try:
        md = jsonio.read_text(md_path)
    except (OSError, UnicodeDecodeError) as e:
        out["recount"] = {"available": False, "why": "book.md 读不出来：%s" % e}
        return out

    t0 = time.time()
    paras = _qa.check_paragraphs(md)
    notes = _qa.check_notes(md)
    n_yi, n_dash, dash_warn = _qa.check_dashes(md)
    ms = (time.time() - t0) * 1000.0

    offs = _md_line_offsets(md)

    def page_of_line(line_no):
        """book.md 行号 -> PDF 页码（1 基）。与 audit.page_of 同一个二分口径。"""
        if not page_map or line_no is None:
            return None
        try:
            offset = offs[int(line_no)]
        except (IndexError, TypeError, ValueError):
            return None
        try:
            import audit
            return audit.page_of([(int(a), int(b)) for a, b in page_map], offset)
        except Exception:        # noqa: BLE001
            return None

    kinds = collections.Counter(k for k, _i, _t in paras)
    sample = []
    for k, i, t in paras[:40]:
        sample.append({"kind": k, "line": i, "page": page_of_line(i),
                       "text": str(t)[:60]})
    fn_refs, fn_defs = _qa._note_refs_and_defs(md)
    out["recount"] = {
        "available": True,
        "elapsed_ms": round(ms, 1),
        "chars": len(md),
        "para_total": len(paras),
        "para_kinds": dict(kinds),
        "para_sample": sample,
        "notes": {"refs": len(fn_refs), "defs": len(fn_defs),
                  "broken": len(notes),
                  "issues": [list(x) for x in notes[:20]],
                  "truncated": len(notes) > 20},
        "dashes": {"yi": n_yi, "dash": n_dash, "suspect": bool(dash_warn)},
    }
    # 与 report.json 的差：这是"清单被截断"与"快照过期"两种原因叠加后的结果，
    # 所以只报数不解释，让人/agent 自己看两个数。
    stored_para = stored["para_issues"]["kept"]
    out["delta"] = {
        "para_report": stored_para,
        "para_recount": len(paras),
        "truncated": len(paras) > stored_para,
    }
    return out


def _note_broken_count(qa_state):
    """统一读取脚注引用/定义不闭合总数，避免 recount 20 条上限与 stored 口径打架。"""
    rc = (qa_state or {}).get("recount") or {}
    if rc.get("available"):
        n = rc.get("notes") or {}
        if "broken" in n and n["broken"] is not None:
            return int(n["broken"])
        return len(n.get("issues") or [])
    st_n = ((qa_state or {}).get("stored") or {}).get("notes") or {}
    return len(st_n.get("issues") or [])


# ---------------------------------------------------------------------------
# 产物
# ---------------------------------------------------------------------------
def _artifacts(root):
    rep = paths.report_dir(root)
    out = {"report": [], "epub": None}
    for n in ("book.md", "report.json", "qa.txt", "audit.txt", "audit.json",
              "review.png", "cover.jpg", "disagree.txt", "verify.json",
              "verify.txt", "decisions.md"):
        p = os.path.join(rep, n)
        if os.path.isfile(p):
            out["report"].append({"name": n, "bytes": os.path.getsize(p),
                                  "path": _rel(root, p)})
    has, p = runs._epub_of(root)
    if has:
        out["epub"] = {"name": os.path.basename(p), "bytes": os.path.getsize(p),
                       "path": _rel(root, p)}
    # 批量切片图（review_sheet.py 的产物）：成对的 png + json。
    # 有它才说明"待裁决队列已经有能喂给多模态模型的图"，这是人机协同的硬前提。
    sheets = []
    try:
        for f in sorted(os.listdir(rep)):
            if f.startswith("review-") and f.endswith(".json"):
                jp = os.path.join(rep, f)
                try:
                    idx = jsonio.read(jp)
                except (ValueError, OSError):
                    sheets.append({"name": f, "error": "索引读不出来"})
                    continue
                sheets.append({"name": f, "count": idx.get("count"),
                               "start": idx.get("start"),
                               "keys": [t.get("key") for t in (idx.get("tiles") or [])][:3],
                               "skipped": len(idx.get("skipped") or [])})
    except OSError:
        pass
    out["sheets"] = sheets
    return out


# ---------------------------------------------------------------------------
# 下一步
# ---------------------------------------------------------------------------
# 「能出书」所必需的阶段。故意不含 textlayer / layout / verify：
#   * textlayer 只服务 verify 模式，纯扫描书根本没有文字层（--text-layer off 是合法配置），
#     实测四本里 guixun/hegel/sengguan 的文字层都不可用或没跑；
#   * layout 是可选增强（--no-layout 能跳过，脚注会混进正文但书照样出）；
#   * verify 只给人备料，md 已经能出成品（bookflow.py:2045 的注释写死了这条）。
# 把它们算进「必经」，会让一本已经出完的书永远显示「下一步：跑 textlayer」——
# 实测四本里三本都是这种假待办，那这命令第二天就没人信了。
ESSENTIAL = ("render", "ocr", "md", "audit", "epub")


def _has_pending_candidates(root):
    """decisions.json 缺失或为空时，检查是否已有 audit.json 或 report.json 的 fix_candidates。"""
    rep = paths.report_dir(root)
    audit_p = os.path.join(rep, "audit.json")
    if os.path.isfile(audit_p) and os.path.getsize(audit_p) > 2:
        try:
            data = jsonio.read(audit_p)
            if isinstance(data, list) and len(data) > 0:
                return True
        except (ValueError, OSError):
            pass
    rep_p = os.path.join(rep, "report.json")
    if os.path.isfile(rep_p):
        try:
            doc = jsonio.read(rep_p) or {}
            if (doc.get("fix_candidates") or doc.get("dash_candidates")):
                return True
        except (ValueError, OSError):
            pass
    return False


def _next_action(stages, decisions, has_candidates=False):
    """给出**唯一**的下一步。返回 {"stage","can_run","why_not","say"}。

    只给一个，不给一堆：状态命令的用途是让人/agent 立刻知道该按哪个按钮。
    一堆待办等于没待办。优先序：
      1. **必经阶段**有 failed -> 先修它（这是唯一真正的「走不动」）；
      2. 必经阶段都完成 + 有待裁决 -> 去裁决；
      3. 必经阶段都完成 + 裁决表空/缺失但已有 audit/fix 候选 -> 提示跑 decisions；
      4. 必经阶段都完成 + 没待裁决 -> 已完成；
      5. 否则第一个没完成的必经阶段（能跑就说怎么跑，不能跑就给理由）。

    「必经阶段」= ESSENTIAL。可选阶段（textlayer/layout/verify）的 failed
    **不进**这个判断，见下面那段注释：它们是加了保险，不是出书的前置。
    """
    by = {st["stage"]: st for st in stages}

    # 只认**必经阶段**的失败。verify（文字层对账）的契约是「失败也不能挡住出书」
    # ——bookflow.stage_verify_guarded 的 docstring 与 ESSENTIAL 上面的注释都写死了
    # 这一条。上一版这里遍历全部 stages，于是它失败一次就把整本书判成走不动：
    # 实测 runs/lacan 的 EPUB 3.1 MB 早就出了、716 条待裁决等着人，却因为缺 jieba
    # 让 verify 记了一条 failed，命令报「先修 verify」、退出码 3、next 指向 verify。
    # 可选阶段的失败要报，但要报成「少了一道保险」（collect 里的 4b），
    # 不能报成「书出不来」。
    for name in ESSENTIAL:
        st = by.get(name) or {}
        if (st.get("status") or "") == "failed":
            return {"stage": name, "status": "failed",
                    "can_run": bool(st.get("can_run")),
                    "why_not": st.get("why_not") or "",
                    "say": "卡在「%s」这一步了，先把它修好：上一次失败的原因是「%s」"
                           % (STAGE_CN.get(name, name),
                              st.get("detail") or "没有记录原因")}

    def done(name):
        return (by.get(name) or {}).get("status") in ("ok", "degraded", "skipped")

    if all(done(n) for n in ESSENTIAL):
        pend = decisions.get("pending") or 0
        if pend:
            return {"stage": "decisions", "can_run": True, "why_not": "",
                    "say": "成书已经出好了，现在只差人的判断：还有 %d 条拿不准的地方"
                           "（该表共 %d 条）没定。去校对页一条条看，"
                           "或者用 review_sheet.py 切几批图交给能看图的模型先过一遍"
                           % (pend, decisions.get("total") or 0)}
        if (not decisions.get("present") or (decisions.get("total") or 0) == 0) and has_candidates:
            return {"stage": "decisions", "can_run": True, "why_not": "",
                    "say": "成书已经出好了，但检出待裁决候选（audit / fix_candidates），"
                           "还没有生成裁决表：可先跑 decisions --from all 生成校对清单"}
        return {"stage": "", "can_run": True, "why_not": "",
                "say": "出书该做的都做完了，也没有待裁决的条目：可以直接交付"}

    for name in ESSENTIAL:
        st = by.get(name) or {"stage": name, "status": "missing"}
        if st.get("status") in ("ok", "degraded", "skipped"):
            continue
        can = bool(st.get("can_run"))
        why = st.get("why_not") or ""
        cn = STAGE_CN.get(name, name)
        say = ("接下来该跑「%s」，前置条件都齐了" % cn if can
               else "要跑「%s」得先解决一件事：%s" % (cn, why))
        return {"stage": name, "status": st.get("status") or "missing",
                "can_run": can, "why_not": why, "say": say}

    return {"stage": "", "can_run": True, "why_not": "",
            "say": "状态自相矛盾：没有 failed 也没定位到待办阶段，请人工看一眼"}


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------
def _resolve_any(run_id, repo=None):
    """把「lacan」「runs/lacan」「.」都解析成绝对路径；解析不出来返回 None。

    为什么要多试一次 `runs/<id>`：`runs.list_ids()` 返回的 id 是**带 runs/ 前缀**的
    （`runs/lacan`），而人手敲的一定是 `lacan`——实测第一版只认前者，
    于是 `status.py --work lacan` 直接报「找不到 run」，而它明明就在那儿。
    两个都接受比让人去记前缀好；非法 id 仍然由 `runs.resolve` 拒绝（越界、绝对路径）。
    """
    # 绝对路径直接放行：这一条只在 CLI 里用，而 CLI 的调用者是本机的人/agent。
    # runs.resolve() 拒绝绝对路径是为了 HTTP 参数（能读 C:/ 就等于任意文件读），
    # 那条边界在 webui/server.py 里，不该让一个本地诊断命令也跟着受累——
    # 实测第一版没放行，于是 status.py --work D:\work\lacan 报「找不到 run」。
    if isinstance(run_id, str) and os.path.isabs(run_id) and os.path.isdir(run_id):
        return os.path.abspath(run_id)
    d = runs.resolve(run_id, repo)
    if d and os.path.isdir(d):
        return d
    if isinstance(run_id, str) and not run_id.startswith("runs/"):
        d2 = runs.resolve("runs/" + run_id.strip("/"), repo)
        if d2 and os.path.isdir(d2):
            return d2
    return None


def collect(run_id, repo=None, with_doctor=False):
    """收集一个 run 的完整状态。返回 dict（`--json` 直接输出它）。

    顶层字段：
      run        书名/布局/页数/源 PDF/指纹
      stages     9 个阶段，每项含 status/at/count/detail/can_run/why_not
      ocr        每个 OCR 目录的页数/覆盖率/更新时间/生产者 + 当前选中的那一份
      decisions  待裁决队列（条数、分布、可切片条数、来源引擎、租约）
      qa         report.json 存了什么 / book.md 重算得到什么 / 差多少
      artifacts  报告目录里的文件、成品 EPUB、批量切片图
      next       唯一的下一步；blocked 为真表示现在走不动
      problems   人类可读的问题清单（每条都带证据，不是泛泛的"有异常"）
      doctor     可选，环境自检
    """
    root = _resolve_any(run_id, repo)
    if not root:
        return None
    root = os.path.abspath(root)
    # 用**解析后的相对路径**去调 runs.summary：它内部还要再 resolve 一次，
    # 而 summary 只认 runs.list_ids() 那套 id 形状（"runs/lacan" / "."）。
    #
    # 跨盘符要兜住：测试把 run 建在 C:\Users\...\Temp 下，而仓库在 E:——
    # os.path.relpath 跨盘符直接抛 ValueError（实测把这 3 个用例全打成了 ERROR）。
    # 兜法不是"给它一个假相对路径"，而是把 repo 换成这个 run 的父目录：
    # 那样 rid 就是目录名，summary() 从父目录里找得到它，语义也仍然是对的。
    base = os.path.abspath(repo or paths.repo_root())
    try:
        rid = os.path.relpath(root, base).replace("\\", "/")
    except ValueError:
        rid = ""
    if not rid or rid.startswith(".."):
        base = os.path.dirname(root)
        rid = os.path.basename(root)
    sm = runs.summary(rid, base) or {}
    doc = mf.read(root)
    inp = doc.get("input") or {}
    stages = sm.get("stages") or []
    decisions = _decisions(root)
    qa_state = _qa(root)
    ocr = _ocr_dirs(root)
    chosen, chosen_why = _chosen_source(root)
    has_cand = _has_pending_candidates(root)
    nxt = _next_action(stages, decisions, has_candidates=has_cand)

    problems = []

    # 1) 选源与覆盖率：这是"成书会缺段落"的唯一前兆，必须最先报。
    # 文字层目录只有「可用时才参与选源」（bookflow.active_dirs）。所以在纯扫描书上，
    # ocr_text 是**合理地**空着的——那时报「只覆盖 0/350 页、会缺 350 页正文」是假警报，
    # 实测 runs/sengguan 就是这样，而它的正文其实来自 ocr_layout、一页不缺。
    # 判据用 _textlayer.meta 的 usable（跑过并判定不可用），不是「目录空」。
    tl_usable = runs._textlayer_meta(root).get("usable")
    for d in ocr:
        if not d["in_priority"] or d["coverage"] >= 1.0:
            continue
        if d["name"] == runs.TEXTLAYER_DIR and tl_usable is False:
            continue
        problems.append({
            "level": "warn", "kind": "ocr_coverage",
            "say": "%s 只覆盖 %d/%d 页（%.1f%%），用它出书会缺 %d 页正文"
                   % (d["name"], d["covered"], d["want"],
                      d["coverage"] * 100, d["want"] - d["covered"])})
    if chosen and chosen not in [d["name"] for d in ocr]:
        problems.append({"level": "warn", "kind": "ocr_source",
                         "say": "当前选源 %s 不在已存在的目录里" % chosen})
    report_src = (qa_state.get("stored") or {}).get("src") or ""
    if chosen and report_src and report_src != chosen:
        problems.append({
            "level": "warn", "kind": "ocr_source_mismatch",
            "say": "当前成书（report.json）由 %s 生成，但默认选源会读取 %s；直接重跑 md 将换源"
                   % (report_src, chosen),
        })

    # 2) 新鲜度：选中的源比顺位更低的目录还旧 —— 说明回填过却没重跑 layout。
    #    实测后果：裁决一条都没进成书，而退出码全程为 0。
    if chosen:
        cur = next((d for d in ocr if d["name"] == chosen), None)
        if cur and cur["updated"]:
            newer = [d for d in ocr if d["in_priority"] and d["name"] != chosen
                     and not (chosen == "ocr_mineru" and d["name"] == runs.TEXTLAYER_DIR)
                     and d["updated"] and d["updated"] > cur["updated"]]
            if newer:
                problems.append({
                    "level": "warn", "kind": "stale_source",
                    "say": "选中的 %s（%s）比 %s（%s）旧：若刚回填过裁决，"
                           "必须重跑 layout，否则裁决不会进成书"
                           % (chosen, cur["updated"], newer[0]["name"],
                              newer[0]["updated"])})

    # 3) 质检清单截断 / 快照过期
    delta = qa_state.get("delta") or {}
    if delta.get("truncated"):
        problems.append({
            "level": "info", "kind": "qa_truncated",
            "say": "report.json 只存了 %d 条段落异常，重算 book.md 是 %d 条"
                   "（清单有上限，别把 %d 当成真实数量）"
                   % (delta["para_report"], delta["para_recount"],
                      delta["para_report"])})
    n_broken = _note_broken_count(qa_state)
    if n_broken:
        # 脚注断链比"漏连"严重得多：阅读器会弹出空白框。
        problems.append({"level": "error", "kind": "note_broken",
                         "say": "脚注引用/定义不闭合 %d 处（阅读器会弹出空白框）"
                                % n_broken})
    anchor = (qa_state.get("stored") or {}).get("note_anchor")
    if anchor and anchor["rate"] < 0.8:
        problems.append({"level": "warn", "kind": "note_anchor",
                         "say": "脚注弹窗率 %.1f%%（%d/%d）：注号没被 OCR 认出，"
                                "只能降级成页尾注" % (anchor["rate"] * 100,
                                                     anchor["linked"], anchor["total"])})
    dashes = (qa_state.get("recount") or {}).get("dashes") or {}
    if dashes.get("suspect"):
        problems.append({"level": "warn", "kind": "dash",
                         "say": "「一一」%d 处 / 「——」%d 处，疑为破折号被认成两个「一」"
                                % (dashes["yi"], dashes["dash"])})
    rev_warns = (qa_state.get("stored") or {}).get("review_warnings") or []
    if rev_warns:
        sample_reason = (rev_warns[0].get("reason") or rev_warns[0].get("kind") or "") if isinstance(rev_warns[0], dict) else str(rev_warns[0])
        problems.append({
            "level": "warn", "kind": "review_warning",
            "say": "人工覆写或页码解析存在 %d 条未生效告警（首条：%s）"
                   % (len(rev_warns), _one_line(sample_reason, 72)),
        })

    # 4) 阻塞：**必经阶段** failed，或下一步必经阶段现在跑不了（can_run=false）。
    #    两者都必须把 level 标成 error，blocked 才为真、退出码才给 3（契约见文件头与 docs/AGENT_CONTRACT.md §2.1）。
    if nxt.get("status") == "failed":
        problems.append({"level": "error", "kind": "stage_failed",
                         "say": nxt["say"]})
    elif nxt.get("stage") and not nxt.get("can_run"):
        problems.append({"level": "error", "kind": "blocked",
                         "say": nxt["say"]})

    # 4b) 可选阶段（textlayer/layout/verify）失败：报 warn，**不置 blocked**。
    #     它们是加保险，不是出书的前置（ESSENTIAL 上面那段注释；stage_verify_guarded
    #     的 docstring 也写死了「失败也不能挡住出书」）。上一版不给它们单独出口，
    #     于是它们要么被静默吞掉，要么（经过 next 的 failed 分支）把整本书判成走不动——
    #     实测 runs/lacan 就是这个后果：EPUB 已经 3.1 MB，命令却说「先修 verify」。
    for st in stages:
        name = st.get("stage") or ""
        if name in ESSENTIAL or (st.get("status") or "") != "failed":
            continue
        problems.append({
            "level": "warn", "kind": "optional_stage_failed",
            "say": "「%s」这一步上次没跑成（%s）：它只给人工裁决备料，"
                   "成书不受影响；想补就单独重跑它" % (name, st.get("detail") or "无说明")})

    # 4c) 纯扫描书：verify 结构上就跑不了（A 侧文字层不存在），要明说这不是故障，
    #     并指出候选其实来自另外两条路。判据用 _textlayer.meta 的 usable=false ——
    #     那是「跑过、并判定不可用」，与「还没跑」是两件事（runs._textlayer_status
    #     同一个口径）。只说「先跑文字层」会让人反复重跑一个永远跑不出东西的阶段。
    meta = runs._textlayer_meta(root)
    if meta.get("usable") is False:
        why = str(meta.get("reason") or "文字层不可用").split("：")[0]
        problems.append({
            "level": "info", "kind": "verify_not_applicable",
            "say": "这本书没有可用的 PDF 文字层，所以「核对」跑不了——这不是故障，"
                   "纯扫描件本来就没有文字层。原因：%s。校对候选改走另外两条："
                   "「双引擎比对」（disagree，需要第二套 OCR）与「形近字审核」（audit）"
                   % why})

    # 5) 源 PDF 不在本机：状态 ok 但所有重跑都跑不了（实测四本书的 render 都是这种）
    if not inp.get("pdf") or not os.path.isfile(
            inp["pdf"] if os.path.isabs(inp["pdf"])
            else os.path.join(root, str(inp["pdf"]).replace("/", os.sep))):
        if any(st.get("status") == "ok" for st in stages):
            problems.append({"level": "info", "kind": "no_source_pdf",
                             "say": "源 PDF 不在本机：产物齐全，但 render/textlayer/ocr "
                                    "全部重跑不了"})

    blocked = bool(problems and any(p["level"] == "error" for p in problems))
    res = {
        "schema": "bookflow.status", "schema_version": 1,
        "run": {
            "id": rid,
            "path": mf.rel(repo or paths.repo_root(), root) or ".",
            "layout": sm.get("layout") or paths.layout_of(root),
            "title": sm.get("title") or "",
            "pages": sm.get("pages") or 0,
            "progress": sm.get("progress") or {},
            "source_pdf": inp.get("pdf") or "",
            "input_sha256": (inp.get("sha256") or "")[:12],
        },
        "stages": [{k: st.get(k) for k in
                    ("stage", "status", "at", "count", "detail",
                     "can_run", "why_not", "inferred", "elapsed")}
                   for st in stages],
        "ocr": {"dirs": ocr, "chosen": chosen, "chosen_reason": chosen_why},
        "decisions": decisions,
        "qa": qa_state,
        "artifacts": _artifacts(root),
        "next": nxt,
        "blocked": blocked,
        "problems": problems,
    }
    if with_doctor:
        res["doctor"] = doctor()
    return res


def book_status(run_id, repo=None, with_doctor=False):
    """collect() 的公开别名（供 WebUI 等薄外壳直接调用一本书的完整状态）。"""
    return collect(run_id, repo=repo, with_doctor=with_doctor)


def _one_line(s, limit=78):
    """把多行说明压成一行（manifest 里的 detail 常带换行，人读版里会撑破对齐）。"""
    t = " ".join(str(s or "").split())
    return t if len(t) <= limit else t[:limit - 1] + "…"


def _width(s):
    """显示宽度：中日韩字符算 2 格。status 的输出要对齐，len() 在中文上会短一半。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def _pad(s, width):
    """按显示宽度左对齐补空格（不支持宽字符时退回 len，绝不抛）。"""
    s = str(s or "")
    try:
        gap = width - _width(s)
    except (TypeError, ValueError):
        gap = width - len(s)
    return s + " " * max(0, gap)


def to_text(st):
    """人读版。与 collect() 同一份数据，不另算一套。"""
    L = []
    r = st["run"]
    L.append("== %s（%s）" % (r["title"] or r["id"], r["id"]))
    pr = r.get("progress") or {}
    cur = pr.get("current") or ""
    # 「当前阶段」只对**能跑的**阶段有意义。manifest.progress 的 current 是
    # 「第一个没做完且有记录/推断的阶段」，而它可能是这本永远跑不了的阶段
    # （纯扫描书的核对、没源 PDF 的文字层）。照抄会给出一句假的「当前在做」——
    # 实测 runs/sengguan 会显示「当前在做：核对」，而那个阶段它根本跑不了。
    by_st = {s.get("stage"): s for s in st["stages"]}
    cur_ok = bool((by_st.get(cur) or {}).get("can_run"))
    L.append("   %d 页 ｜ 九步里做完 %s 步（%s%%）%s"
             % (r["pages"], pr.get("done"), pr.get("percent"),
                ("｜当前在做：" + STAGE_CN.get(cur, cur)) if cur and cur_ok else ""))
    if r.get("source_pdf"):
        L.append("   源 PDF：%s（指纹 %s）" % (r["source_pdf"], r["input_sha256"]))
    else:
        L.append("   源 PDF：没有记录（只能看现成产物，重跑不了）")

    L.append("")
    L.append("-- 九个阶段（标 ※ 的只是多一道保险，缺了不影响出书）--")
    for s in st["stages"]:
        name = s.get("stage") or ""
        mark = {"ok": "✓", "degraded": "~", "failed": "✗",
                "skipped": "·", "missing": "—"}.get(s.get("status"), s.get("status"))
        tag = STATUS_CN.get(s.get("status") or "", s.get("status") or "")
        cnt = s.get("count")
        opt = "※" if name not in ESSENTIAL else " "
        flag = "" if s.get("can_run") else "  [这本跑不了]"
        L.append("   %s%s %s %-2s %s%s"
                 % (mark, opt, _pad(STAGE_CN.get(name, name), 24), tag,
                    ("%s 页/条" % cnt) if cnt is not None else "", flag))
        if s.get("detail"):
            L.append("        说明：%s" % _one_line(s.get("detail"), 78))
        if not s.get("can_run") and s.get("why_not"):
            L.append("        为什么跑不了：%s" % _one_line(s.get("why_not"), 78))

    L.append("")
    L.append("-- OCR 产物目录（正文会读哪个）--")
    for d in st["ocr"]["dirs"]:
        prod = ", ".join("%s×%d" % (k, v) for k, v in (d["producers"] or {}).items())
        L.append("   %-13s %4d 页 ｜ 覆盖 %d/%d ｜ %s ｜ %s%s"
                 % (d["name"], d["pages"], d["covered"], d["want"], d["updated"],
                    prod or "（看不出是谁产的）",
                    "" if d["in_priority"] else "  [不参与选源]"))
    ch = st["ocr"]
    L.append("   正文实际读：%s" % (ch["chosen"] or "（没有可读目录）"))
    if ch["chosen_reason"]:
        L.append("       %s" % ch["chosen_reason"])

    L.append("")
    L.append("-- 待裁决（要人来判断的地方）--")
    d = st["decisions"]
    if not d.get("present"):
        L.append("   %s" % (d.get("hint") or d.get("error") or "还没有裁决表"))
    else:
        stt = d.get("stats") or {}
        L.append("   共 %d 条，其中 %d 条还没人定；已定的是 A 对 %d 条 / B 对 %d 条 / 人工改写 %d 条"
                 % (d["total"], d["pending"], stt.get("A", 0), stt.get("B", 0),
                    stt.get("C", 0)))
        L.append("   能切片看图的 %d 条；这张表的 revision 是 %d（别人改过之后，"
                 "提交时必须带这个数）" % (d["locatable"], d["revision"]))
        s = d.get("source") or {}
        L.append("   两侧来源：A=%s ｜ B=%s ｜ 只把「%s」这一桶交给人看"
                 % (s.get("a") or "?", s.get("b") or "?",
                    {"han": "汉字差异", "symbol": "符号数字", "align": "断行错位"}
                    .get(s.get("bucket") or "", s.get("bucket") or "未分桶")))
        if d.get("by"):
            L.append("   归属：%s" % ", ".join("%s×%d" % (k, v) for k, v in d["by"].items()))
        col = d.get("collab") or {}
        if any(col.get(k) for k in ("agent", "rule", "human")):
            L.append("   协同：AI %d / 规则 %d / 人工 %d / 未判 %d（L3 待定 %d，改判锁定 %d）"
                     % (col.get("agent", 0), col.get("rule", 0), col.get("human", 0),
                        col.get("unjudged", 0), d.get("l3_pending", 0), d.get("escalated", 0)))
        hfg = d.get("high_freq_groups") or []
        if hfg:
            L.append("   高频组（≥5次，适合 L2 规则）：%s"
                     % "、".join("%s(%d待/%d)" % (g["group"], g["pending"], g["total"])
                                 for g in hfg[:5]))
        ls = d.get("lease") or {}
        if ls.get("active"):
            L.append("   租约：%s（%s）到 %s" % (ls.get("owner"), ls.get("role"),
                                              ls.get("expires")))
        elif ls.get("expired"):
            L.append("   租约：已过期（原持有者 %s，%s）" % (ls.get("owner"), ls.get("expires")))

    L.append("")
    L.append("-- 质检（自动查出来的毛病）--")
    q = st["qa"]
    stored = q.get("stored") or {}
    if stored.get("issue_counts"):
        L.append("   计数 %s" % ", ".join("%s=%d" % kv
                                        for kv in sorted(stored["issue_counts"].items())))
    for k, v in (stored.get("lists") or {}).items():
        # 「报告里 5 条（上限 60）」的潜台词是「可能还有更多，报告装不下」。
        # 只有真正顶到上限时那才重要，所以顶到才说，没顶到就直说是全量。
        L.append("   %-18s 报告里 %d 条%s"
                 % (k, v["kept"],
                    "（已顶到上限 %d，实际可能更多，见下面重算）" % v["cap"]
                    if v["kept"] >= v["cap"] else ""))
    rc = q.get("recount") or {}
    if rc.get("available"):
        L.append("   重算 book.md：段落异常 %d 条 %s（%.1f ms）"
                 % (rc["para_total"],
                    dict(rc["para_kinds"]) if rc.get("para_kinds") else "",
                    rc.get("elapsed_ms") or 0))
        for it in (rc.get("para_sample") or [])[:8]:
            L.append("      p%-4s L%-6s %-12s %s"
                     % (it.get("page") if it.get("page") is not None else "-",
                        it.get("line"), it.get("kind"), it.get("text")))
        nd = rc.get("notes") or {}
        # 必须报**不截断**的总数：recount.notes.issues 有 20 条上限，拿 len() 当条数
        # 会让同一条命令同时打出两个数字（实测「20 处」与「[阻断] 25 处」并存），
        # 正是 docs/AGENT_CONTRACT.md §1 那条铁律（清单一有上限，别把截断值当真实数量）。
        n_broken = nd.get("broken")
        if n_broken is None:
            n_broken = len(nd.get("issues") or [])
        if n_broken:
            more = "（清单只列前 %d 条）" % len(nd["issues"]) if nd.get("truncated") else ""
            L.append("   脚注闭合问题 %d 处%s" % (n_broken, more))
    else:
        L.append("   %s" % (rc.get("why") or "没有重算"))

    L.append("")
    L.append("-- 产物 --")
    for f in st["artifacts"]["report"]:
        L.append("   %-20s %8.1f KB  %s" % (f["name"], f["bytes"] / 1024.0, f["path"]))
    ep = st["artifacts"].get("epub")
    if ep:
        L.append("   成品 %s（%.1f KB）%s" % (ep["name"], ep["bytes"] / 1024.0, ep["path"]))
    for sh in st["artifacts"].get("sheets") or []:
        L.append("   切片图 %s：%s 条（start %s，跳过 %s）"
                 % (sh.get("name"), sh.get("count"), sh.get("start"), sh.get("skipped")))

    L.append("")
    L.append("-- 要注意的事 --")
    if not st["problems"]:
        L.append("   （没有发现问题）")
    for p in st["problems"]:
        L.append("   [%s] %s" % (LEVEL_CN.get(p["level"], p["level"]), p["say"]))

    L.append("")
    L.append("-- 下一步做什么 --")
    L.append("   %s" % st["next"]["say"])
    if st.get("compare"):
        cmp = st["compare"]
        L.append("")
        L.append("-- 变更验收对比 --")
        for k in ("pending", "missing", "applied", "cjk_chars", "para_total", "note_broken"):
            if k in cmp.get("metrics", {}):
                m = cmp["metrics"][k]
                L.append("   %-12s %s -> %s（%+d）"
                         % (k, m["before"], m["after"], m["delta"]))
    if st.get("doctor"):
        dr = st["doctor"]
        L.append("")
        L.append("-- 环境 --")
        L.append("   Python %s ｜ %s" % (dr["python_version"], dr["python"]))
        if dr["missing"]:
            L.append("   缺：%s" % ", ".join(dr["missing"]))
            for s, names in sorted(dr["blocked_stages"].items()):
                L.append("     %-10s 跑不了（缺 %s）" % (s, ", ".join(names)))
        else:
            L.append("   依赖齐全")
    return "\n".join(L)


def qa_snapshot(st):
    """提取 status 结果里的关键验收指标，供回填前后对比。"""
    dec_st = (st or {}).get("decisions") or {}
    st_map = dec_st.get("status") or {}
    qa = (st or {}).get("qa") or {}
    stored = qa.get("stored") or {}
    rc = qa.get("recount") or {}
    notes_st = stored.get("notes") or {}
    anchor = stored.get("note_anchor") or {}
    stored_para = ((stored.get("lists") or {}).get("para_issues") or {}).get("kept")
    if stored_para is None:
        stored_para = (stored.get("para_issues") or {}).get("kept") or 0
    para_total = rc.get("para_total") if rc.get("available") else stored_para
    return {
        "pending": int(dec_st.get("pending") or 0),
        "applied": int(st_map.get("applied") or 0),
        "missing": int(st_map.get("missing") or 0),
        "cjk_chars": int(stored.get("cjk_chars") or 0),
        "para_total": int(para_total or 0),
        "note_broken": _note_broken_count(qa),
        "note_anchor_rate": anchor.get("rate"),
    }


def diff_summary(before_st, after_st):
    """计算回填/重编前后的质量指标变化（验收用）。"""
    b = qa_snapshot(before_st)
    a = qa_snapshot(after_st)
    metrics = {}
    for k in ("pending", "applied", "missing", "cjk_chars", "para_total", "note_broken"):
        metrics[k] = {"before": b[k], "after": a[k], "delta": a[k] - b[k]}
    return {
        "before_revision": ((before_st or {}).get("decisions") or {}).get("revision"),
        "after_revision": ((after_st or {}).get("decisions") or {}).get("revision"),
        "note_anchor_before": b["note_anchor_rate"],
        "note_anchor_after": a["note_anchor_rate"],
        "metrics": metrics,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv=None):
    stdio.utf8_stdio()
    ap = argparse.ArgumentParser(
        prog="status.py",
        description="一本书的机器可读状态汇总：阶段、OCR 目录、待裁决、质检、下一步")
    ap.add_argument("--work", default="", help="run id（如 lacan）或工作目录")
    ap.add_argument("--all", action="store_true", help="汇总 runs/ 下全部 run")
    ap.add_argument("--json", action="store_true", help="stdout 只输出 JSON")
    ap.add_argument("--check", action="store_true", help="附带环境自检（依赖与外部命令）")
    ap.add_argument("--compare", default="",
                    help="可选：提供变更前的 status --json 文件路径，输出前后指标对比")
    ap.add_argument("--repo", default="", help="仓库根（默认本文件所在目录）")
    a = ap.parse_args(argv)
    repo = a.repo or paths.repo_root()

    if a.all:
        ids = runs.list_ids(repo)
        if not ids:
            sys.stderr.write("runs/ 下没有发现任何 run：%s\n" % paths.runs_root())
            return 2
        got = [x for x in (collect(i, repo, a.check) for i in ids) if x]
        if a.json:
            sys.stdout.write(json.dumps({"schema": "bookflow.status.all",
                                         "schema_version": 1,
                                         "runs": got}, ensure_ascii=False, indent=1))
            sys.stdout.write("\n")
            return 0
        for st in got:
            print(to_text(st))
            print("")
        return 0

    if not a.work:
        ap.error("需要 --work（run id 或目录），或用 --all 汇总全部")
        return 1
    st = collect(a.work, repo, a.check)
    if st is None:
        sys.stderr.write("找不到 run：%s（runs/ 下有：%s）\n"
                         % (a.work, ", ".join(runs.list_ids(repo)) or "（无）"))
        return 2
    if a.compare:
        try:
            before_st = jsonio.read(a.compare)
        except (OSError, ValueError) as e:
            sys.stderr.write("读不出对比基准 %s：%s\n" % (a.compare, e))
            return 1
        st["compare"] = diff_summary(before_st, st)
    if a.json:
        sys.stdout.write(json.dumps(st, ensure_ascii=False, indent=1))
        sys.stdout.write("\n")
    else:
        print(to_text(st))
    if st["blocked"]:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
