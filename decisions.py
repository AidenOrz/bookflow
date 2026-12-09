"""decisions — 裁决表（out/decisions.json）的统一 schema 与适配层。

## 为什么需要这一层（实测依据，不是推测）

`out/review_queue.json` **不是任何脚本生成的**：实测它是 `out/disagree.json` 的
人工筛选子集（20/196 条，字段完全一致：page,y0,y1,x0,x1,A,B,verdict,why,sA,sB，
page 带 .png 后缀）。旧版 apply_decisions.py 把 20 条裁决硬编码在源码里、用
`queue[idx-1]` 寻址——重跑一次 disagree.py 队列顺序一变，整张裁决表就整体错位。

这里把三路来源统一成同一份 decisions.json：

    {"version": 1,
     "source": {"a": "ocr_fix", "b": "ocr_alt", "queue_from": "disagree"},
     "match": {"y_tol": 1.0, "require_single_segment": false},
     "lease": {"owner": "agent:claude", "role": "agent", "token": "…",
               "since": "2026-11-28T23:10:00", "expires": "2026-11-29T00:40:00",
               "ttl_minutes": 90, "keys": ["p-021.png@1436.3"],
               "took_over_from": "人:小王"},
     "decisions": [
       {"key": "p-015.png@2109.6", "page": "p-015.png", "y0": 2109.6,
        "A": "整行原文", "B": "整行新版",
        "verdict": "A|B|C|?", "replacement": null,
        "level": "L1|L3", "note": "说明",
        "status": "pending|applied|missing",
        "by": "人:小王", "at": "2026-11-28T22:41:07"}]}

  * `key = page + "@" + y0` 是**稳定主键**，取代列表下标；
  * `verdict=C` 时用 `replacement` **整行覆盖**；
  * `status` 由 apply_decisions.py 回写（applied/missing），让"跑过一遍"可观测、可幂等；
  * `match.require_single_segment` 只是兼容开关：true 退回旧版"只替换单一差异段"的行为，
    默认 false（整行覆盖）——旧版正是在这里静默丢掉了多差异段的那几条裁决。

## 两个可选块（没有 = 本文件存在之前的全部行为，一字不变）

  * 顶层 `lease`：人机协同的交接锁，见 lease.py。**缺这个键就是旧文档**，所有
    读写路径都不许因此报错——仓库里三本旧书的裁决表都还没有它。
    它**不参与 revision 的计算**（revision 的语义是"裁决内容被改过几次"）。
  * 每条裁决可选 `by` / `at`：谁判的、什么时候判的。实测 `runs/lacan/review/
    decisions.json` 的 1515 条原本只有 A/B/key/level/note/page/replacement/status/
    verdict/y0 十个字段，事后根本分不清"这条是人判的还是模型判的"，于是审计、复盘，
    以及 PROMPTS.md「同一处被改了两次要停下来转人工」这条停止条件全都无从执行。
    只有**真正改变了 verdict/replacement** 的条目才写这两个字段；没变的条目保留原值
    （那是历史，抹掉就等于伪造审计记录）。

本模块是**纯函数 + 读写**，不做任何裁决、不碰 OCR 目录里的文本，只做格式归一。
bookflow.py 的 decisions 阶段直接 import 它。
"""
import argparse
import contextlib
import difflib
import glob
import json
import os
import re
import sys
import threading
import time

import jsonio
import pagedoc
import stdio

SCHEMA_VERSION = 1
VERDICTS = ("A", "B", "C", "?")
LEVELS = ("L0", "L1", "L2", "L3")
STATUSES = ("pending", "applied", "missing")

# 默认来源标记：a/b 是两版 OCR 的目录名（disagree.py 的 --a/--b 默认值），
# queue_from 说明这份裁决表最初从哪路候选转来的（disagree / audit / queue）。
DEFAULT_SOURCE = {"a": "ocr_fix", "b": "ocr_alt", "queue_from": "disagree"}

# y_tol：disagree 记下的 y0 来自 A 侧目录（默认 ocr_fix），回填的目录（默认 ocr_merged）
# 里同一行的 y0 可能有亚像素级尾差，1.0 足够宽又不会跨到相邻行（正文字号的行距 ~80）。
DEFAULT_MATCH = {"y_tol": 1.0, "require_single_segment": False}

# 同页同词多处候选的去歧义阈值（见 _pick_instance）。
# 实测：ctx 与真实那一处的相似度通常在 0.9 以上，与相邻实例的差距也很大；
# 0.55 是「这一段上下文确实对得上」的下限，0.15 是「必须明显领先第二名」。
# 两个都偏保守——宁可降级成 ? 让人翻原书，也不许整行覆盖改错位置。
INSTANCE_MIN_SCORE = 0.55
INSTANCE_MARGIN = 0.15


# ---------------------------------------------------------------------------
# 主键
# ---------------------------------------------------------------------------

def fmt_y(y0):
    """把 y0 归一成 key 里用的字符串：2109.6 -> "2109.6"，2109.0 -> "2109"。

    必须归一，否则 2109.6 与 2109.6000000000004（JSON 往返一次就可能产生这种
    尾差）会生成两个不同的 key，status 回写和合并去重都会失效。
    """
    if y0 is None:
        return "?"
    s = "%.3f" % float(y0)
    s = s.rstrip("0").rstrip(".")
    return s or "0"


def key_of(page, y0, tag=""):
    """稳定主键：page@y0（可选 #tag，用于 y0 未知的未定位条目）。

    tag 存在的理由：audit 的 hit 可能因为页面里找不到那一行而没有 y0，
    这类条目仍要保留（不能丢证据），但同一页可能有多条，必须有区分。
    """
    base = "%s@%s" % (page or "-", fmt_y(y0))
    return base + ("#" + str(tag) if tag != "" else "")


# ---------------------------------------------------------------------------
# 条目构造
# ---------------------------------------------------------------------------

def make_decision(page, y0, A="", B="", verdict="?", replacement=None,
                  level="L1", note="", status="pending", tag="",
                  occ=None, need_line_confirm=False):
    """造一条裁决。字段顺序与 schema 一致，缺省值都补齐（apply 端不必再判 None）。

    `occ` 记录「这条候选来自这一行里的第几个实例」，例如
    `{"line": 2, "col": 17, "ordinal": 2, "total": 3}`——行号是在**本页**行序里的位置，
    col 是行内字符偏移。回填端（apply_decisions）用不到它：那边是整行覆盖，
    只要 y0 对就行。它服务于**人**和**审计**：同一页同一行出现多份相同文本时，
    只有它能把「这一条到底指哪一处」说清楚，也是将来改成「只替换第 N 处」的唯一依据。

    `need_line_confirm` 为真时表示**定位不可靠**，必须人工整行确认（见 from_audit 里
    认不出实例的那条路径）。这个标记让界面能显式区分「机器给了建议」和
    「机器只知道这里有问题，改哪一处得人定」。
    """
    page = page_name(page)
    d = {
        "key": key_of(page, y0, tag),
        "page": page,
        "y0": y0,
        "A": A,
        "B": B,
        "verdict": verdict,
        "replacement": replacement,
        "level": level,
        "note": note,
        "status": status,
    }
    if occ:
        d["occ"] = dict(occ)
    if need_line_confirm:
        d["need_line_confirm"] = True
    return d


def _norm_entry(e):
    """把一条外部来的裁决补齐成 schema 形状。"""
    d = dict(e or {})
    d["page"] = page_name(d.get("page"))     # 页码统一成页名，key 才跨来源一致
    d["key"] = d.get("key") or key_of(d["page"], d.get("y0"))
    d["y0"] = d.get("y0")
    d["A"] = d.get("A") or ""
    d["B"] = d.get("B") or ""
    d["verdict"] = d.get("verdict") if d.get("verdict") in VERDICTS else "?"
    d["replacement"] = d.get("replacement")
    d["level"] = d.get("level") if d.get("level") in LEVELS else "L1"
    d["note"] = d.get("note") or ""
    d["status"] = d.get("status") if d.get("status") in STATUSES else "pending"
    # occ / need_line_confirm 是可选附加信息，没有就**不补空值**：
    # 补了会让老裁决表的 JSON 多出两个 null 字段，逐字节比对与幂等断言全部失效。
    occ = d.get("occ")
    if isinstance(occ, dict) and occ:
        d["occ"] = {k: occ.get(k) for k in ("line", "col", "ordinal", "total")
                    if occ.get(k) is not None}
    else:
        d.pop("occ", None)
    if d.get("need_line_confirm"):
        d["need_line_confirm"] = True
    else:
        d.pop("need_line_confirm", None)
    # by/at 同 occ 的理由：没有就**不补空值**。补一个 null 会让老裁决表的 JSON
    # 多出两个键，逐字节比对与 write() 的幂等断言全部失效——而 write() 的幂等
    # 正是靠"内容没变就不 +revision"判的。
    for k in ("by", "at"):
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            d[k] = v.strip()
        else:
            d.pop(k, None)
    # history / conflict_locked（改判历史与 L3 升级锁）：同样没有就不补空值。
    hist = d.get("history")
    if isinstance(hist, list) and hist:
        clean_hist = []
        for h in hist:
            if not isinstance(h, dict):
                continue
            item = {
                "verdict": h.get("verdict") if h.get("verdict") in VERDICTS else "?",
                "replacement": h.get("replacement"),
            }
            if h.get("by"):
                item["by"] = str(h["by"])
            if h.get("at"):
                item["at"] = str(h["at"])
            clean_hist.append(item)
        if clean_hist:
            d["history"] = clean_hist
        else:
            d.pop("history", None)
    else:
        d.pop("history", None)
    if d.get("conflict_locked"):
        d["conflict_locked"] = True
    else:
        d.pop("conflict_locked", None)
    # lease 是顶层协作状态，条目上不该有它；误带进来会跟着条目一起被 merge/写盘。
    d.pop("lease", None)
    return d


def _doc(entries, queue_from="disagree", match=None, source=None):
    """组一份 decisions.json 文档。"""
    src = dict(DEFAULT_SOURCE)
    if source:
        src.update(source)
    src["queue_from"] = queue_from
    m = dict(DEFAULT_MATCH)
    if match:
        m.update(match)
    ents = [_norm_entry(e) for e in entries]
    return {
        "version": SCHEMA_VERSION,
        "source": src,
        "match": m,
        # revision 每次写盘递增（见 bump()）。它是「这份文件被人改过几次」的唯一口径，
        # 前端提交裁决时带着自己看到的那个值，不一致就整批拒绝——没有它，
        # 「人打开页面后 AI 提交了一批结果、人再提交旧页面里的结果」会静默覆盖。
        "revision": 0,
        "decisions": _dedupe_keys(ents),
    }


def _dedupe_keys(entries):
    """同页同一行有多条候选时给后几条补 `#n`，保证 key 唯一。

    为什么会有两条同 key：表格页一行里并列多列，两列的行框 y0 相同
    （实测 lacan p-060「情况 A / 情况 B」、p-262「2 / 3」）。key 是 page@y0，
    于是撞车——而 validate() 会拒绝整份文件，连带把几千条**没问题的**裁决一起挡住。

    加 tag 而不是合并：这两条是不同的字（各自有独立的 A/B），合并等于丢掉一半证据。
    tag 只参与 key，不参与回填（apply 按 page+y0 找行），所以不影响落盘行为。
    """
    seen = {}
    for e in entries:
        k = e.get("key") or ""
        n = seen.get(k, 0) + 1
        seen[k] = n
        if n > 1:
            e["key"] = "%s#%d" % (k, n)
    return entries


# ---------------------------------------------------------------------------
# 三路来源 -> decisions
# ---------------------------------------------------------------------------

def from_disagree(disagree_list, source=None):
    """disagree.json（两版分歧）-> decisions。

    verdict A/B 是词表已经判出胜负的，直接可用（A = 原样保留，B = 采用第二版）；
    `?` = 词表判不出、要看图，转成 verdict=? 待裁决。

    `source` 是 disagree.py 写在文件头里的来源元信息（两侧目录与引擎）。
    必须原样带进裁决表：上一轮 lacan 的 2826 条队列就是因为来源只存在于报告首行，
    事后连「A 侧其实是文字层」这件事实都查不出来。
    """
    out = []
    for c in disagree_list or []:
        v = c.get("verdict") if c.get("verdict") in VERDICTS else "?"
        why = c.get("why") or ""
        if v == "A":
            note = "词表判 A 对（原样保留，仅登记）：" + why
        elif v == "B":
            note = "词表判 B 对（采用第二版）：" + why
        else:
            note = "待看图裁决：" + why
        out.append(make_decision(c.get("page"), c.get("y0"),
                                 A=c.get("A") or "", B=c.get("B") or "",
                                 verdict=v, replacement=None,
                                 level="L1", note=note))
    return _doc(out, queue_from="disagree", source=source)


def from_queue(queue_list):
    """旧 review_queue.json -> decisions（字段与 disagree 完全一致，只是来源标记不同）。

    这份队列是人手工从 disagree.json 里筛出来的子集，没有任何脚本生成它，
    所以既不能靠下标寻址，也不能指望它可复现——转成 page@y0 主键才稳。
    """
    d = from_disagree(queue_list)
    d["source"]["queue_from"] = "queue"
    return d


def page_name(page):
    """把页码归一成页名：53 -> "p-053.png"。

    统一成页名有两个理由：① decisions.json 的 key 是 page@y0，disagree 那一路的 page
    本来就带 .png 后缀，audit 那一路是纯数字，不归一则同一行在两份裁决表里 key 不同、
    merge 去重失效；② apply_decisions 遍历 OCR 目录时拿到的是文件名，比对不必再转换。
    已经是页名（或非数字）的原样返回。
    """
    if page is None:
        return None
    if isinstance(page, int) or (isinstance(page, str) and page.isdigit()):
        return "p-%03d.png" % int(page)
    return page


def page_path(ocr_dir, page):
    """页名/页码 -> OCR 行级 JSON 路径。兼容 p-015.png.json / p-15.png.json / p-00015.png.json。

    公开函数：`apply_decisions.py` 回填时必须用同一套补零容错——它原先直接拼
    `page + ".json"`，遇到 4 位补零或没补零的页文件一律判 missing，而裁决表本身
    是靠这里的兼容逻辑生成的，两边口径不一致就会「能生成、不能回填」。
    """
    if page is None or not ocr_dir:
        return None
    pn = page_name(page)
    m = re.search(r"(\d+)", os.path.basename(pn or ""))
    nums = []
    if m:
        nums = ["%03d" % int(m.group(1)), "%d" % int(m.group(1))]
    for n in nums:
        p = os.path.join(ocr_dir, "p-%s.png.json" % n)
        if os.path.exists(p):
            return p
    if nums:
        for p in sorted(glob.glob(os.path.join(ocr_dir, "p-*.png.json"))):
            mm = re.search(r"p-0*(\d+)\.png\.json$", os.path.basename(p))
            if mm and int(mm.group(1)) == int(nums[0]):
                return p
    return None


# 旧名兼容：外部脚本/旧笔记里可能仍写 _page_path
_page_path = page_path


def _page_lines(ocr_dir, page):
    """某一页的全部行（按阅读顺序），连同页文件路径。

    同页去歧义（_pick_instance）需要**整页**的行与偏移，只拿「含错词的行」
    无法算出实例在页内的位置，所以这里与 _lines_with 分开。
    """
    path = page_path(ocr_dir, page)
    if not path:
        return path, []
    return path, (pagedoc.read(path).get("lines") or [])


def _lines_with(ocr_dir, page, wrong):
    """在某一页里找所有含 wrong 的行。返回 (页文件路径, [行])。"""
    path, lines = _page_lines(ocr_dir, page)
    return path, [L for L in lines if wrong in (L.get("t") or "")]


def _page_text(lines):
    """把一页的行按阅读顺序拼成整页文本，并给出每行的起始偏移。

    行间用换行符连接：行内偏移与整页偏移的换算就是一次加法，而 audit 的
    `ctx` 本来就把换行换成了空格，比对时两边同样归一化即可。
    """
    starts, parts, pos = [], [], 0
    for L in lines or []:
        starts.append(pos)
        t = L.get("t") or ""
        parts.append(t)
        pos += len(t) + 1
    return "\n".join(parts), starts


def _occurrences(lines, wrong):
    """按阅读顺序列出 wrong 在页内的每一处：(行下标, 行内偏移)。"""
    out = []
    for li, L in enumerate(lines or []):
        t = L.get("t") or ""
        i = t.find(wrong)
        while i >= 0:
            out.append((li, i))
            i = t.find(wrong, i + len(wrong))    # 不重叠，与 audit 的滑窗口径一致
    return out


def _instance_ordinal(lines, wrong, li, off):
    """这一处实例在本页里排第几（1 基）。给 note 说明用。"""
    occ = _occurrences(lines, wrong)
    try:
        return occ.index((li, off)) + 1
    except ValueError:
        return 1


def _pick_instance(lines, wrong, ctx):
    """同一页出现多处同一个错词时，挑出**候选真正来自的那一处**。

    为什么要这一步：旧代码取 `hits[0]`（该页第一个含 wrong 的行）再对该行
    `replace(wrong, right, 1)`（行内第一次出现），于是同页重复出现同一词对时，
    后一条候选会被定位到**前一个实例**上。实测 lacan p-204 就有两处
    「分辩→分辨」、两处「归人→归入」：裁决表里生成一条 B，显式回填时改掉的是
    前一处本该保留的正文，真正错的那一处反而没改（整行覆盖，改错一处就毁一行）。

    判据用 audit 自带 `ctx`（命中点前后各取二十来字）：把每处实例的本地窗口
    取出来与 ctx 比相似度，最高分**明显领先**才采信。不能改用「第几处」的计数
    口径——audit 会按词频/边界把某些位置整体否决，某页第二处有候选不代表
    第一处也有，序号会整体错位。

    返回 (行下标, 行内偏移, 失败原因)。成功时原因为空串；定不下来时前两项为
    None 且原因写清为什么——调用方据此降级成 verdict="?"，**绝不猜一个位置**：
    整行覆盖猜错就是改坏正文。
    """
    occ = _occurrences(lines, wrong)
    if not occ:
        return None, None, ""
    if len(occ) == 1:
        return occ[0][0], occ[0][1], ""      # 全页只此一处，本来就没有歧义
    if not ctx:
        return None, None, ("本页有 %d 处「%s」，候选没带上下文（老数据），"
                            "无法确定是哪一处" % (len(occ), wrong))
    # 对齐方式很关键：ctx 的构造是「命中点前 20 字 + 错词 + 后 18 字」（audit.py），
    # 所以**命中点固定在 ctx 的第 20 个字符**，不是 ctx.find(wrong)——ctx 里完全
    # 可能出现第二个同词，用 find 会锁到前一个上，正是本条要修的那个错。
    # 只有在文本开头那几处（前面不足 20 字）才退回 find。
    text, starts = _page_text(lines)
    n = len(wrong)
    cw = 20 if ctx[20:20 + n] == wrong else ctx.find(wrong)
    if cw < 0:
        cw = 0
    ctxn = ctx.replace("\n", " ")
    scored = []
    for li, off in occ:
        g = starts[li] + off
        a = g - cw
        win = text[max(0, a):a + len(ctxn)].replace("\n", " ")
        scored.append((difflib.SequenceMatcher(None, ctxn, win,
                       autojunk=False).ratio(), li, off))
    scored.sort(key=lambda x: -x[0])
    best, second = scored[0], scored[1]
    if best[0] < INSTANCE_MIN_SCORE or (best[0] - second[0]) < INSTANCE_MARGIN:
        return None, None, ("本页有 %d 处「%s」，上下文区分不出来（最高相似度 %.2f、"
                            "次高 %.2f），为避免改错位置交人工"
                            % (len(occ), wrong, best[0], second[0]))
    return best[1], best[2], ""


def find_cross_line(ocr_dir, page, wrong, right):
    """词被行长切断时的定位：wrong 的后半截在下一行行首。

    实测（run-guixun）audit 的 20 条命中里有 2 条是这种：
    p-272「…人们的言语介」+「人可怕的沉默…」、p-287「…刚刚人」+「狱还是即将出狱…」。
    它们在页里**找不到行内子串**，于是整条落成 verdict=? + y0=None，
    人工补的时候连改哪一行都不知道——这是"定位不到"里最贵的一类。

    返回 (行, 下一行, 该行改好后的整行文本) 或 None。
    只在**唯一命中**时返回：跨行是推断，多个候选时交给人，
    宁可不给建议，也不能给出一个看起来像建议的错误位置。
    """
    path = page_path(ocr_dir, page)
    if not path or not wrong:
        return None
    lines = pagedoc.read(path).get("lines") or []
    hits = []
    for i in range(len(lines) - 1):
        t = lines[i].get("t") or ""
        nxt = lines[i + 1].get("t") or ""
        # wrong 的每一种切分都试：只有切成 (head, tail) 且行尾/行首同时命中才算
        for k in range(1, len(wrong)):
            head, tail = wrong[:k], wrong[k:]
            if t.endswith(head) and nxt.startswith(tail):
                hits.append((lines[i], lines[i + 1]))
                break
    if len(hits) != 1:
        return None
    L, nxt_line = hits[0]                # hits 存的是 (行对象, 下一行对象)
    t = L.get("t") or ""
    nxt = nxt_line.get("t") or ""
    # 错字到底落在哪一行，要看切分后的两半各自对不对：
    #   p-287「…刚刚人」+「狱还是…」：前半截「人」错（应「入」）→ 改**第一行**
    #   p-272「…言语介」+「人可怕…」：前半截「介」本来就对，「人」在下一行开头 → 改**第二行**
    # 只改真的那一行：行级裁决是整行覆盖，改错了行等于把两行内容互换。
    for k in range(1, len(wrong)):
        head, tail = wrong[:k], wrong[k:]
        if not (t.endswith(head) and nxt.startswith(tail)):
            continue
        if head != right[:k]:                       # 错在前半截 -> 本行
            return L, t[: -len(head)] + right[:k]
        if tail != right[k:]:                       # 错在后半截 -> 下一行
            return nxt_line, right[k:] + nxt[len(tail):]
        return None                                 # 两半都对：词没坏，只是被切开了
    return None


def _overlay_line(target, cross_new, wrong, right):
    """把"跨行替换算出来的整行"叠加到"行内替换算出来的整行"上。

    返回 (叠加后的整行, None) 或 (None, 不能叠加的原因)。

    为什么不能直接拼：两条建议给出的都是**这一行**的样子，各自以原文 A 为底稿。
    跨行条目改的是这一行末尾的那半截词（前半截错）或行首那半截（后半截错）——
    find_cross_line 已经把"改哪一行"定死了，所以这里只在行内结果里找那半截、
    换成跨行结果里的对应半截。

    必须唯一命中：同一个字在行里出现两次时（实测「…刚刚人」里有两个人），
    猜错一个就是改坏正文，宁可返回"不能叠加"让人看。
    """
    wrong, right = wrong or "", right or ""
    if not target or not wrong:
        return None, "行内替换后的整行为空"
    for k in range(len(wrong) - 1, 0, -1):
        head = wrong[:k]
        if cross_new.endswith(right[:k]) and len(cross_new) >= k:
            # 跨行条目落的是**前半截**（在行尾）：把行内结果末尾的 head 换成 right[:k]
            if not target.endswith(head) or target.count(head) != 1:
                continue
            return target[: len(target) - k] + right[:k], None
        if cross_new.startswith(right[k:]) and target.startswith(head) \
                and target.count(head) == 1:
            # 跨行条目落的是**后半截**（在行首）：把行内结果开头的 head 换成 right[:k]
            return right[:k] + target[k:], None
    return None, "行内替换后的「%s」里找不到跨行那段「%s」" % (target, wrong)


def from_audit(audit_list, report_json_path=None, ocr_dir=""):
    """audit.json（词表可疑字）-> decisions。audit 只出清单、不自动改，这里补上回路。

    反查链：hit.page（可由 report.json 的 layout.page_map 用 pos 换算）→
    p-<page>.png.json → 在 lines 里找含 wrong 的行 → 该行 y0 + 整行 t = A，
    t.replace(wrong, right, 1) = B。

    定位不到的 hit **不能丢**：它们同样是"这里可疑"的证据，只是暂时没法机械回填，
    于是保留成 verdict=? + level=L3，note 写明为什么定位不到（缺页码映射 / 缺页文件 /
    页里没这行），交人去翻原书。

    注意 verdict 定成 B 只表示"采用把 wrong 换成 right 的那一整行"，`note` 里写明
    这是词表的建议、需看图确认——audit 的实测精度并不高（根目录那份 audit.txt 的
    2 条命中都是误报），所以 apply_decisions 默认干跑、必须显式 --apply 才会落盘。
    """
    try:
        import audit as _audit
        page_map = _audit.load_page_map(report_json_path) if report_json_path else None
    except Exception:      # audit.py 不在 / jieba 缺失：页码链路降级，不整体失败
        _audit, page_map = None, None

    out = []
    # 多条 hit 可能落到同一行：audit 按"字窗口"出候选，同一行里的同一处会被 2/3-gram
    # 命中多次（实测 run-guixun 的 p-185 有 3 条 hit 全指着同一行）。按 key 归并、
    # 逐个替换叠加，才能既保证 key 唯一、又不丢任何一处替换建议。
    grouped = {}          # key -> {"page","y0","A","B","note":[...],"freq":[...]}
    for i, h in enumerate(audit_list or []):
        wrong = h.get("wrong") or ""
        right = h.get("right") or ""
        pos = h.get("pos")
        page = h.get("page")
        # page 可选：老版 audit 没有 page_map 时只有 pos，靠二分换算成页码
        if page is None and pos is not None and page_map and _audit is not None:
            page = _audit.page_of(page_map, int(pos))
        path, plain = _page_lines(ocr_dir, page) if page is not None else (None, [])
        hits = [L for L in plain if wrong in (L.get("t") or "")]

        if not hits:
            # 先试"词被行长切断"：这是 audit 定位不到的最常见原因（实测 20 条里 2 条）。
            # 能定位就把裁决挂到**前半截所在的那一行**，并直接给出改好后的整行——
            # 否则人要自己翻页、自己找到行、自己手写整行，而这正是最容易出错的地方。
            cross = find_cross_line(ocr_dir, page, wrong, right) if page is not None else None
            if cross:
                L, new = cross
                page = page_name(page)
                k = key_of(page, L.get("y0"))
                g = grouped.get(k)
                if g is None:
                    g = grouped[k] = {"page": page, "y0": L.get("y0"),
                                      "A": L.get("t") or "", "B": L.get("t") or "",
                                      "pairs": [], "freq": [], "cross": []}
                # 跨行候选**必须走同一套按行归并**：同一行完全可能既有行内错词、
                # 又有行尾被切断的跨行错词。旧版这里直接 out.append，于是同一 key
                # 出现两条，validate() 报「key 重复」拒绝整份（实测复现：
                # 「错误介人和刚刚人」+「狱开始」，audit 两项 介人→介入 / 人狱→入狱）。
                #
                # note 里必须带「X」→「Y」这个词对：make_table 用它分组，
                # 否则跨行条目会按"差异段"分到别的组里去（实测把「人狱→入狱」
                # 混进了「介人→介入」的组，组头一填就一起改了）。
                # 也要说清到底改哪一行：错字可能在前半截（本行）也可能在后半截（下一行）。
                g["cross"].append({
                    "wrong": wrong, "right": right, "new": new,
                    "note": "跨行定位：「%s」→「%s」（词被行长切断，%s）；"
                            "整行覆盖只作用在错误那一行，另一半留在原来的行"
                            % (wrong, right,
                               "错字是前半截，就在本行"
                               if L is not None and (L.get("t") or "").endswith(wrong[:1])
                               else "错字是后半截，落在下一行"),
                })
                continue
            if page is None:
                why = "缺页码映射（report.json 的 layout.page_map），无法定位到页"
            elif not path:
                why = "找不到页文件 p-%s.png.json" % (("%03d" % page) if page is not None else "?")
            else:
                why = "%s 里没有含「%s」的行" % (os.path.basename(path), wrong)
            out.append(make_decision(
                page, None, A="", B="", verdict="?", replacement=None,
                level="L3",
                note="未定位行：" + why + "；建议人工翻原书核对「%s」→「%s」" % (wrong, right),
                tag=pos if pos is not None else i))
            continue

        # 同页可能有多处同一个错词。旧代码取 hits[0]（本页第一个含 wrong 的行）
        # 再对该行 replace(..., 1)（行内第一次出现），于是同页重复出现的词对里，
        # 后一条候选会被定位到**前一个实例**上：整行覆盖回填时改掉的是本该保留的
        # 那一处，真正错的那一处反而没改（实测 lacan p-204：两处「分辩→分辨」、
        # 两处「归人→归入」）。这里用候选自带的 ctx 去认**是哪一处**，认不出来就
        # 落成 verdict=? 交人工——猜错位置比不给建议糟得多。
        li, off, why = _pick_instance(plain, wrong, h.get("ctx"))
        if li is None:
            # 定位不可靠 = **必须人工整行确认**。这里刻意不给 verdict=B：
            # 整行覆盖是「按 y0 找到那一行、整行换成 B」，猜错行就改坏正文；
            # 而同页有多处同词时，猜出「是哪一处」这件事本身就不可靠。
            out.append(make_decision(
                page_name(page), None, A="", B="", verdict="?", replacement=None,
                level="L3", need_line_confirm=True,
                note="未定位到具体实例：%s；必须人工整行确认后再改「%s」→「%s」"
                     % (why or "本页有多处同词，上下文对不上", wrong, right),
                tag=pos if pos is not None else i))
            continue
        L = plain[li]
        t = L.get("t") or ""
        page = page_name(page)
        k = key_of(page, L.get("y0"))
        g = grouped.get(k)
        if g is None:
            # "cross" 也要在这里初始化：跨行命中可能先建组、行内命中后合进来，
            # 反过来也可能（同一行既有行内错词又有行尾跨行错词）。
            g = grouped[k] = {"page": page, "y0": L.get("y0"), "A": t, "B": t,
                              "pairs": [], "freq": [], "cross": []}
        # 只替换**这一处**实例：行内偏移 off 之前的部分原样保留，避免把同一行里
        # 前面那个正确的同形词也一起改掉（replace(..., 1) 永远只动第一处）。
        g["B"] = g["B"][:off] + right + g["B"][off + len(wrong):]
        g["pairs"].append("%s→%s" % (wrong, right))
        g["freq"].append(h.get("freq"))
        occ = _occurrences(plain, wrong)
        g.setdefault("occ", []).append({
            "line": li, "col": off,
            "ordinal": _instance_ordinal(plain, wrong, li, off),
            "total": len(occ),
        })
        if len(occ) > 1:
            g.setdefault("multi", len(occ))
            g.setdefault("where", []).append(_instance_ordinal(plain, wrong, li, off))


    for k, g in grouped.items():
        pairs = "、".join(g["pairs"])
        note = "audit 词表建议 %s；需看图确认" % pairs if pairs else "需看图确认"
        if g.get("multi"):
            note += "；本页有 %d 处该词，按上下文定位到第 %s 处" % (
                g["multi"], "、".join(str(x) for x in (g.get("where") or [1])))
        cross = g.get("cross") or []
        if not cross:
            out.append(make_decision(
                g["page"], g["y0"], A=g["A"], B=g["B"],
                verdict="B", replacement=None, level="L1", note=note,
                occ=(g.get("occ") or [None])[0]))
            continue
        # 同一行既有行内替换、又有跨行替换：先算出"行内替换后的整行"，
        # 再在这个结果上叠加跨行替换。两者都以这一行的 A 为底稿，
        # 直接相加等于互相覆盖一半（实测的错法）。
        base = g["B"] if g["pairs"] else g["A"]
        target, ok, extra = base, True, []
        for c in cross:
            cand, why = _overlay_line(target, c["new"], c["wrong"], c["right"])
            if cand is not None:
                target = cand
            else:
                ok = False
                extra.append(why)
        if ok:
            out.append(make_decision(
                g["page"], g["y0"], A=g["A"], B=target,
                verdict="B", replacement=None, level="L1",
                note="；".join([note] + [c["note"] for c in cross])))
        elif not g["pairs"]:
            # 这一行**只有**跨行建议（叠加失败只可能是页里找不到它的上下文）：
            # 仍然按 B 给出定位好的那一行，别把人能直接用的建议降级成 "?"。
            out.append(make_decision(
                g["page"], g["y0"], A=g["A"], B=cross[0]["new"],
                verdict="B", replacement=None, level="L1",
                note="；".join([note] + [cross[0]["note"]])))
        else:
            # 行内替换与跨行替换无法安全叠加：合成**一条** verdict="?"（同 key 两条会被
            # validate 拒绝），A/B 都留空，写清两种改法各自是什么，让人裁决。
            out.append(make_decision(
                g["page"], g["y0"], A="", B="", verdict="?", replacement=None,
                level="L3",
                note="同一行有两种改法，须人工裁决：①行内 %s → 「%s」；②跨行 %s"
                     "（按行内替换先算，叠加后仍不等于期望：%s）"
                     % (pairs or "（无）", base,
                        "；".join(c["note"] for c in cross),
                        "、".join(extra) or "结果不一致")))
    return _doc(out, queue_from="audit")


def _load_page_map_helper(report_json_path):
    """读取 report.json 中的 layout.page_map；缺失返回 (None, {}, '')。"""
    if not report_json_path or not os.path.exists(report_json_path):
        return None, {}, ""
    try:
        rep = jsonio.read(report_json_path) or {}
    except (ValueError, OSError):
        return None, {}, ""
    pm = ((rep.get("layout") or {}).get("page_map") or None)
    if pm:
        pm = [(int(o), int(p)) for o, p in pm]
    md_flat = ""
    md_p = os.path.join(os.path.dirname(os.path.abspath(report_json_path)), "book.md")
    if os.path.isfile(md_p):
        try:
            md_flat = jsonio.read_text(md_p).replace("\n", " ")
        except (OSError, UnicodeDecodeError):
            md_flat = ""
    return pm, rep, md_flat


def _page_of_offset(page_map, offset):
    if not page_map or offset is None:
        return None
    try:
        import audit as _audit
        return _audit.page_of(page_map, int(offset))
    except Exception:
        lo, hi, best = 0, len(page_map) - 1, None
        off = int(offset)
        while lo <= hi:
            mid = (lo + hi) // 2
            if page_map[mid][0] <= off:
                best = page_map[mid][1]
                lo = mid + 1
            else:
                hi = mid - 1
        return best


def _scan_ocr_page_for_ctx(ocr_dir, wrong, ctx):
    """缺 page_map 时兜底在 ocr_dir 里按上下文唯一定位页名；不唯一则返回 None。"""
    if not ocr_dir or not os.path.isdir(ocr_dir) or not wrong or not ctx:
        return None
    hits = []
    for fp in sorted(glob.glob(os.path.join(ocr_dir, "*.png.json"))):
        try:
            pd = pagedoc.read(fp)
        except (ValueError, OSError):
            continue
        lines = pd.get("lines") or []
        if not any(wrong in (L.get("t") or "") for L in lines):
            continue
        li, _off, _why = _pick_instance(lines, wrong, ctx)
        if li is not None:
            hits.append(page_name(pd.get("name") or os.path.basename(fp).replace(".json", "")))
            if len(hits) > 1:
                return None
    return hits[0] if len(hits) == 1 else None


def from_fix_candidates(report_json_path, ocr_dir=""):
    """report.json 的 fix_candidates + dash_candidates -> decisions。

    利用 layout.page_map + book.md 上下文偏移 + _pick_instance 精确定位 page@y0。
    默认 verdict="?"（待裁决，尤其是破折号候选绝不盲改），B 侧填入建议替换后的整行。
    """
    page_map, rep, md_flat = _load_page_map_helper(report_json_path)
    raw = list(rep.get("fix_candidates") or []) + list(rep.get("dash_candidates") or [])
    seen_raw = set()
    cands = []
    for c in raw:
        if not isinstance(c, dict):
            continue
        sig = (c.get("suggest") or "", c.get("ctx") or "", c.get("page"))
        if sig in seen_raw:
            continue
        seen_raw.add(sig)
        cands.append(c)

    out = []
    grouped = {}
    ctx_cursors = {}

    for i, c in enumerate(cands):
        suggest = str(c.get("suggest") or "")
        if "→" not in suggest:
            continue
        wrong, right = suggest.split("→", 1)
        if not wrong:
            continue
        rule = str(c.get("rule") or suggest)
        ctx = str(c.get("ctx") or "")
        page = c.get("page")
        pos = c.get("pos")

        if page is None:
            if pos is not None and page_map:
                page = _page_of_offset(page_map, pos)
            elif md_flat and ctx and page_map:
                start = ctx_cursors.get(ctx, 0)
                idx = md_flat.find(ctx, start)
                if idx < 0 and start > 0:
                    idx = md_flat.find(ctx)
                if idx >= 0:
                    ctx_cursors[ctx] = idx + 1
                    w_off = ctx.find(wrong)
                    page = _page_of_offset(page_map, idx + (w_off if w_off >= 0 else 0))
            if page is None:
                page = _scan_ocr_page_for_ctx(ocr_dir, wrong, ctx)

        if page is None:
            out.append(make_decision(
                None, None, A="", B="", verdict="?", replacement=None, level="L3",
                note="未定位 fix 候选（缺页码映射或上下文未命中）：%s" % suggest,
                tag="fix%d" % i))
            continue

        pn = page_name(page)
        path, plain = _page_lines(ocr_dir, pn)
        hits = [L for L in plain if wrong in (L.get("t") or "")]
        if not hits:
            why = ("找不到页文件 %s" % pn) if not path else ("%s 里没有含「%s」的行" % (os.path.basename(path), wrong))
            out.append(make_decision(
                pn, None, A="", B="", verdict="?", replacement=None, level="L3",
                note="未定位行：%s；fix 候选「%s」→「%s」" % (why, wrong, right),
                tag="fix%d" % i))
            continue

        li, off, why = _pick_instance(plain, wrong, ctx)
        if li is None:
            out.append(make_decision(
                pn, None, A="", B="", verdict="?", replacement=None,
                level="L3", need_line_confirm=True,
                note="未定位到具体实例：%s；fix 候选「%s」→「%s」" % (why, wrong, right),
                tag="fix%d" % i))
            continue

        L = plain[li]
        t = L.get("t") or ""
        k = key_of(pn, L.get("y0"))
        g = grouped.get(k)
        if g is None:
            occ_all = _occurrences(plain, wrong)
            g = grouped[k] = {
                "page": pn, "y0": L.get("y0"), "A": t,
                "edits": [], "rules": [],
                "occ": {
                    "line": li, "col": off,
                    "ordinal": _instance_ordinal(plain, wrong, li, off),
                    "total": len(occ_all),
                },
            }
        g["edits"].append((off, len(wrong), right))
        g["rules"].append("%s（%s）" % (suggest, rule) if rule != suggest else suggest)

    for _k, g in grouped.items():
        b_text = g["A"]
        seen_off = set()
        for off, wlen, right in sorted(g["edits"], key=lambda x: -x[0]):
            if off in seen_off:
                continue
            seen_off.add(off)
            b_text = b_text[:off] + right + b_text[off + wlen:]
        note = "fix 候选 %s；需看图裁决" % "、".join(dict.fromkeys(g["rules"]))
        out.append(make_decision(
            g["page"], g["y0"], A=g["A"], B=b_text,
            verdict="?", replacement=None, level="L1",
            note=note, occ=g["occ"]))

    return _doc(out, queue_from="fix")


def from_qa(report_json_path, ocr_dir=""):
    """report.json 的 qa.low_score + qa.short_lines -> decisions。

    qa 中的页号通常是 0 基 idx；反查对应页 JSON 精确定位到 page@y0，
    A 填原行文本、B 留空、verdict="?" 待看图核对（选 A 保留或 C 改写）。
    """
    page_map, rep, _md = _load_page_map_helper(report_json_path)
    qa_blk = rep.get("qa") or {}
    raw_items = []
    for item in (qa_blk.get("low_score") or []):
        raw_items.append(("LOW_SCORE", item))
    for item in (qa_blk.get("short_lines") or []):
        raw_items.append(("SHORT_LINE", item))

    out = []
    grouped = {}
    for idx, (fallback_kind, item) in enumerate(raw_items):
        if isinstance(item, dict):
            kind = item.get("kind") or fallback_kind
            page = item.get("page")
            if page is None and item.get("page_idx") is not None:
                page = int(item["page_idx"]) + 1
            if page is None and item.get("pos") is not None and page_map:
                page = _page_of_offset(page_map, item["pos"])
            detail = str(item.get("text") or item.get("detail") or "")
        elif isinstance(item, (list, tuple)) and len(item) >= 3:
            kind = str(item[0] or fallback_kind)
            page = int(item[1]) + 1 if item[1] is not None else None
            detail = str(item[2] or "")
        else:
            continue

        if page is None:
            out.append(make_decision(
                None, None, A="", B="", verdict="?", replacement=None, level="L3",
                note="未定位 QA %s（缺页码）：%s" % (kind, detail), tag="qa%d" % idx))
            continue

        pn = page_name(page)
        path, plain = _page_lines(ocr_dir, pn)
        if not plain:
            why = ("找不到页文件 %s" % pn) if not path else ("%s 为空" % os.path.basename(path))
            out.append(make_decision(
                pn, None, A="", B="", verdict="?", replacement=None, level="L3",
                note="未定位 QA %s（%s）：%s" % (kind, why, detail), tag="qa%d" % idx))
            continue

        matched_lines = []
        note_desc = ""
        if kind == "LOW_SCORE":
            parts = detail.split(" ", 1)
            score_val = None
            snippet = detail.strip()
            if len(parts) == 2:
                try:
                    score_val = float(parts[0])
                    snippet = parts[1].strip()
                except ValueError:
                    pass
            cands_l = [L for L in plain if snippet and (
                (L.get("t") or "").strip().startswith(snippet) or snippet in (L.get("t") or ""))]
            if len(cands_l) > 1 and score_val is not None:
                scored = sorted(cands_l, key=lambda L: abs(float(L.get("s", 1.0)) - score_val))
                if len(scored) == 1 or abs(float(scored[0].get("s", 1.0)) - score_val) + 0.02 < abs(float(scored[1].get("s", 1.0)) - score_val):
                    cands_l = [scored[0]]
            matched_lines = cands_l
            note_desc = "QA 低置信行(%s)：请看图核对，保留选 A 或人工改写选 C" % detail
        else:
            snippet = detail.strip()
            matched_lines = [L for L in plain if (L.get("t") or "").strip() == snippet]
            note_desc = "QA 可疑短行(%s)：请看图核对，保留选 A 或人工改写选 C" % snippet

        if len(matched_lines) == 1:
            L = matched_lines[0]
            k = key_of(pn, L.get("y0"))
            g = grouped.get(k)
            if g is None:
                g = grouped[k] = {"page": pn, "y0": L.get("y0"), "A": L.get("t") or "", "notes": []}
            g["notes"].append(note_desc)
        elif len(matched_lines) > 1 and snippet:
            li, _off, why = _pick_instance(plain, snippet, snippet)
            if li is not None:
                L = plain[li]
                k = key_of(pn, L.get("y0"))
                g = grouped.get(k)
                if g is None:
                    g = grouped[k] = {"page": pn, "y0": L.get("y0"), "A": L.get("t") or "", "notes": []}
                g["notes"].append(note_desc)
            else:
                out.append(make_decision(
                    pn, None, A="", B="", verdict="?", replacement=None,
                    level="L3", need_line_confirm=True,
                    note="QA %s（同页多处，须整行确认）：%s" % (kind, detail),
                    tag="qa%d" % idx))
        else:
            out.append(make_decision(
                pn, None, A="", B="", verdict="?", replacement=None, level="L3",
                note="未定位 QA %s（%s 内无匹配）：%s" % (kind, os.path.basename(path), detail),
                tag="qa%d" % idx))

    for _k, g in grouped.items():
        out.append(make_decision(
            g["page"], g["y0"], A=g["A"], B="", verdict="?", replacement=None,
            level="L1", note="；".join(dict.fromkeys(g["notes"]))))

    return _doc(out, queue_from="qa")


def _homo_key(s):
    """同形字归一键：一一<->——、O<->0、l<->1（不将单字「一」视同「—」）。"""
    return (s or "").replace("一一", "\u2014\u2014").replace("O", "0").replace("l", "1")


def homoglyph_candidates(ocr_text_dir, ocr_dir):
    """检测文字层(ocr_text)与 OCR(ocr_dir)之间的同形字差异，优先采用 OCR 视觉字形。

    覆盖三类：一一<->——（破折号映射错）、0<->O、1<->l。
    """
    src_meta = {
        "a": os.path.basename(os.path.normpath(ocr_text_dir or "")),
        "b": os.path.basename(os.path.normpath(ocr_dir or "")),
    }
    if not ocr_text_dir or not ocr_dir or not os.path.isdir(ocr_text_dir) or not os.path.isdir(ocr_dir):
        return _doc([], queue_from="homoglyph", source=src_meta)

    import disagree as _dis

    def _by_no(d):
        m = {}
        for fp in sorted(glob.glob(os.path.join(d, "*.png.json"))):
            bn = os.path.basename(fp)
            mm = re.search(r"(\d+)", bn)
            if mm:
                m[int(mm.group(1))] = (bn[:-5], fp)
        return m

    ma = _by_no(ocr_text_dir)
    mb = _by_no(ocr_dir)
    out = []
    for no in sorted(set(ma) & set(mb)):
        pn, fa = ma[no]
        _bn, fb = mb[no]
        try:
            la = pagedoc.read(fa).get("lines") or []
            lb = pagedoc.read(fb).get("lines") or []
        except (ValueError, OSError):
            continue
        for A, B in _dis._align_lines_by_y(la, lb):
            ta = A.get("t") or ""
            tb = B.get("t") or ""
            if not ta or not tb or ta == tb:
                continue
            sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
            homo_ops = []
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag != "replace":
                    continue
                sa, sb = ta[i1:i2], tb[j1:j2]
                if sa != sb and _homo_key(sa) == _homo_key(sb):
                    homo_ops.append((i1, i2, sa, sb))
            if not homo_ops:
                continue
            new_b = ta
            pairs = []
            for i1, i2, sa, sb in sorted(homo_ops, key=lambda x: -x[0]):
                new_b = new_b[:i1] + sb + new_b[i2:]
                pairs.append("%s→%s" % (sa, sb))
            pairs.reverse()
            if new_b == ta:
                continue
            out.append(make_decision(
                page_name(pn), A.get("y0"), A=ta, B=new_b,
                verdict="B", replacement=None, level="L1",
                note="同形字核对（文字层 vs OCR 视觉字形，采用 OCR）：%s" % "、".join(pairs)))
    return _doc(out, queue_from="homoglyph", source=src_meta)


# ---------------------------------------------------------------------------
# 合并 / 读写
# ---------------------------------------------------------------------------

def guess_kind(items):
    """猜一份候选列表是哪一路来源：audit 的 hit 有 wrong/right，disagree 有 A/B + why。"""
    for it in items or []:
        if isinstance(it, dict) and "wrong" in it and "right" in it:
            return "audit"
    for it in items or []:
        if isinstance(it, dict) and ("why" in it or "sA" in it or ("A" in it and "B" in it)):
            return "disagree"
    return "queue"


def load_any(path, kind=None, report=None, ocr_dir="", ocr=""):
    """按文件内容自动分派到 from_disagree / from_audit / from_queue。

    `ocr` 是 `ocr_dir` 的别名——bookflow.py 的 decisions 阶段用 dec.load_any(p, kind=…,
    report=…, ocr=…) 调用，参数名对齐调用方。
    """
    data = jsonio.read(path)
    if isinstance(data, dict) and "decisions" in data:
        return normalize(data)
    # disagree.py 现在的输出是 {"source": {...}, "candidates": [...]}：
    # 来源元信息与候选放在同一个文件里，随数据一起走。
    if isinstance(data, dict) and "candidates" in data:
        return from_disagree(data.get("candidates") or [],
                             source=data.get("source"))
    kind = kind or guess_kind(data)
    if kind == "audit":
        rp = report or os.path.join(os.path.dirname(os.path.abspath(path)), "report.json")
        return from_audit(data, rp, ocr or ocr_dir)
    if kind == "disagree":
        return from_disagree(data)
    return from_queue(data)


def merge(*objs):
    """按 key 合并多份裁决表，**后者覆盖前者**（同一条被重新裁决时以新为准）。

    每个参数可以是 decisions.json 的整份 dict，也可以直接是 decisions 列表——
    bookflow 的 decisions 阶段就是 `dec.merge(dec.read(dst), picked)` 这种形态。
    """
    merged = {}          # dict 保序：键首次出现的位置不变，值被后者整条替换
    source = dict(DEFAULT_SOURCE)
    match = dict(DEFAULT_MATCH)
    lease = {}
    for o in objs:
        if o is None:
            continue
        if isinstance(o, dict):
            entries = o.get("decisions") or []
            source.update(o.get("source") or {})
            match.update(o.get("match") or {})
            # 租约跟着**旧**文档走：decisions 阶段重跑是在"备料"，不是"交接"。
            # 不带上它的话，agent 正持有的锁会在一次 `bookflow.py decisions` 之后
            # 凭空消失，而对方只会在下一次写盘时发现锁没了——本项目最怕的静默变更。
            if isinstance(o.get("lease"), dict) and o["lease"] and not lease:
                lease = dict(o["lease"])
        else:
            entries = o
        for e in entries:
            e = _norm_entry(e)
            merged[e["key"]] = e
    out = {
        "version": SCHEMA_VERSION,
        "source": source,
        "match": match,
        "decisions": list(merged.values()),
    }
    if lease:
        out["lease"] = lease
    return out


def normalize(data):
    """补齐 schema 缺省字段。列表输入按 from_queue 处理（兼容直接喂队列文件）。"""
    if isinstance(data, list):
        return from_queue(data)
    out = dict(data or {})
    try:
        out["version"] = int(out.get("version") or SCHEMA_VERSION)
    except (TypeError, ValueError):
        out["version"] = SCHEMA_VERSION
    src = dict(DEFAULT_SOURCE)
    src.update(out.get("source") or {})
    out["source"] = src
    m = dict(DEFAULT_MATCH)
    m.update(out.get("match") or {})
    out["match"] = m
    out["revision"] = revision_of(out)
    # lease 原样保留（只做形状检查，不补空值）：它是"现在谁在改"的协作状态，
    # normalize 的职责是补齐**裁决内容**的缺省字段，不是替租约编一个持有者。
    # 坏形状（不是 dict）直接丢掉——但绝不因此让整份裁决表读不出来。
    lease = out.get("lease")
    if isinstance(lease, dict) and lease:
        out["lease"] = dict(lease)
    else:
        out.pop("lease", None)
    out["decisions"] = [_norm_entry(e) for e in (out.get("decisions") or [])]
    return out


def revision_of(doc):
    """读一份裁决表的 revision；缺失/非法一律当 0（老文件兼容，绝不因此报错）。

    这个值只回答「这份文件被人改过几次」，**不参与裁决语义**，所以坏了宁可当 0，
    也不能让一份没有 revision 的旧裁决表变得读不出来。
    """
    try:
        return max(0, int((doc or {}).get("revision") or 0))
    except (TypeError, ValueError):
        return 0


def bump(doc):
    """把文档的 revision 加一并返回新值。**每次落盘前调用**。"""
    n = revision_of(doc) + 1
    doc["revision"] = n
    return n


def validate(data):
    """检查 schema 基本约束，返回问题列表（空列表 = 通过）。

    apply_decisions 拿它当"宁可报错也不误改"的闸门：裁决表写错一个字段，
    与其静默跳过一条裁决（旧版正是静默丢了 #3/#18），不如直接停下让人看。
    """
    probs = []
    if not isinstance(data, dict):
        return ["顶层必须是对象"]
    if not isinstance(data.get("decisions"), list):
        return ["缺少 decisions 列表"]
    if not isinstance(data.get("match"), dict):
        probs.append("缺少 match 块")
    seen = set()
    for i, e in enumerate(data["decisions"]):
        where = "decisions[%d]" % i
        if not isinstance(e, dict):
            probs.append(where + " 不是对象")
            continue
        k = e.get("key")
        if not k:
            probs.append(where + " 缺 key")
        elif k in seen:
            probs.append(where + " key 重复：%s" % k)
        else:
            seen.add(k)
        if e.get("verdict") not in VERDICTS:
            probs.append(where + " verdict 非法：%r" % (e.get("verdict"),))
        if e.get("status") not in STATUSES:
            probs.append(where + " status 非法：%r" % (e.get("status"),))
        if e.get("level") not in LEVELS:
            probs.append(where + " level 非法：%r" % (e.get("level"),))
        if e.get("verdict") == "C" and not e.get("replacement"):
            probs.append(where + " verdict=C 但缺 replacement")
        if e.get("verdict") in ("A", "B", "?") and e.get("replacement") is not None:
            probs.append(where + " verdict=%s 时 replacement 必须为 null" % e.get("verdict"))
        # by/at 是可选归属字段（见文件头 schema）。只查类型：给了就必须是字符串，
        # 因为它们在界面上要原样显示、在 status.py 里要按值计数，混进 dict/list
        # 会让"%s×%d"那种统计悄悄变成一串 Python repr。没有这两个键是合法的——
        # 1515 条 lacan 裁决里一条都没有，不能因此判整份不合法。
        # 变量名不能用 k：上面那个 k 是条目的 key，复用会让报错信息悄悄串台。
        for field in ("by", "at"):
            if e.get(field) is not None and not isinstance(e.get(field), str):
                probs.append(where + " %s 必须是字符串：%r" % (field, e.get(field)))
        if e.get("history") is not None:
            if not isinstance(e.get("history"), list):
                probs.append(where + " history 必须是数组")
            else:
                for hi, h in enumerate(e["history"]):
                    if not isinstance(h, dict):
                        probs.append(where + " history[%d] 必须是对象" % hi)
                    elif h.get("verdict") not in VERDICTS:
                        probs.append(where + " history[%d] verdict 非法：%r" % (hi, h.get("verdict")))
    # 顶层 lease 同理：只查"给了就必须是个对象"，不查内部字段的合法性。
    # 租约是**协作状态**，它坏了只该让人重新领一次，没资格把整份裁决表判成非法
    # 而挡住 apply（那等于一个过期租约把全书回填锁死）。
    lease = data.get("lease")
    if lease is not None and not isinstance(lease, dict):
        probs.append("lease 必须是对象")
    return probs


def read(path):
    """读 decisions.json（统一走 jsonio）。文件里直接是队列列表时按旧队列格式转换。"""
    data = jsonio.read(path)
    if isinstance(data, list):
        return load_any_list_as_queue(data)
    return normalize(data)


def load_any_list_as_queue(items):
    """给 read() 兜底用：列表文件按内容猜来源（旧文件可能直接是 disagree/queue）。"""
    kind = guess_kind(items)
    if kind == "disagree":
        return from_disagree(items)
    if kind == "audit":
        return from_audit(items, None, "")
    return from_queue(items)


def _decision_signature(doc):
    """只比较「人能看到的内容」：每条 key/verdict/replacement/status。

    用来判断这次写盘是不是**真的有变化**。不能整份比 JSON——note/level 这类字段
    由生成端刷新时本来就会变，那不算「有人改过」。
    """
    return [(e.get("key"), e.get("verdict"), e.get("replacement"), e.get("status"))
            for e in (doc.get("decisions") or [])]


def write(path, data, keep_lease=True):
    """写 decisions.json（统一走 jsonio：先落 .tmp 再 rename，中途崩溃不留半个文件）。

    revision 的语义是「**内容**被人改过几次」，所以：

    * 磁盘上已有同一份内容 -> 保留旧 revision，文件逐字节不变（幂等）；
    * 内容真的变了 -> revision +1。

    不能写成「每次落盘都 +1」：`table --import` 的第二次导入什么都不改，
    却会把 revision 推一格，于是「导入是幂等的」这条既有约定当场失效
    （实测就是这么炸的：断言文件逐字节不变，结果只差 revision 一个数字）。
    也不能「永远不 +1」：那样并发闸门形同虚设——两个人各持 revision=3，
    都写成功后文件里还是 3，第三个人拿旧 3 照样能覆盖。
    """
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    doc = normalize(data)
    # 关掉 normalize 给的那个值，改由「与磁盘上的内容是否相同」决定
    doc["revision"] = 0
    old = None
    try:
        old = normalize(jsonio.read(path))
    except (ValueError, OSError):
        old = None                      # 文件不存在/坏了：当成新文件（revision 从 1 起）
    if old is not None and _decision_signature(old) == _decision_signature(doc):
        doc["revision"] = revision_of(old)
    else:
        doc["revision"] = revision_of(old) + 1
    # 磁盘上已有租约、这次写盘却没带 lease 时，**沿用磁盘上的那份**。
    # 理由：回填（apply_decisions.writeback）、decisions 重跑、table --import
    # 三条路径都是「读出来—整份写回」，任何一条忘了原样带 lease，都会把别人正
    # 持有的锁静默删掉。租约不是裁决内容，一次无关的写盘没有资格顺手清掉它；
    # 真正清它只有一条路：lease.release()（它显式传 keep_lease=False）。
    # 反过来说，**想删租约就必须显式说**：光"没带 lease 键"不能表达"我要删掉它"，
    # 否则任何一条老路径漏带 lease 都会变成静默解锁，那比漏带更难查。
    if keep_lease and "lease" not in doc and old is not None \
            and isinstance(old.get("lease"), dict) and old["lease"]:
        doc["lease"] = dict(old["lease"])
    jsonio.write(path, doc, indent=1)
    return doc


def counts(doc):
    """按 verdict 统计条目数（给命令行回显/测试用）。"""
    out = {}
    for e in doc.get("decisions") or []:
        out[e["verdict"]] = out.get(e["verdict"], 0) + 1
    return out


# ---------------------------------------------------------------------------
# 跨进程 + 进程内读写锁（CLI 与 WebUI 共用同一份串行保护）
# ---------------------------------------------------------------------------

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS = {}


def _thread_lock_for(path):
    key = os.path.abspath(path)
    with _THREAD_LOCKS_GUARD:
        lk = _THREAD_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _THREAD_LOCKS[key] = lk
        return lk


class LockTimeout(TimeoutError):
    """等裁决表锁超时。

    **单独一个类型**而不是裸 `TimeoutError`：调用方（WebUI 路由 / CLI）要能一眼
    把"另一进程正占着锁、等 10 秒没等到"和"代码里某个 `timeout=` 超时"分开，
    并把它翻成 409/2（可以等一等再试）而不是 500（后端异常）。
    继承 `TimeoutError` 是为了不破坏已有的 `except TimeoutError` 写法。
    """


@contextlib.contextmanager
def locked(path, timeout=10.0, stale_seconds=60.0):
    """对裁决表路径加「线程互斥 + 原子锁文件」跨进程锁。

    为什么必须同时有线程锁与锁文件：
    WebUI 是 ThreadingHTTPServer（多请求线程共享同一进程），而 CLI（lease.py /
    bookflow.py judge / apply_decisions.py）是独立进程。单靠线程锁挡不住 CLI 与
    WebUI 同时读—改—写；单靠锁文件在 Windows 上也应该先过同进程线程锁再抢文件，
    避免同进程多句柄竞态。

    超时后不静默放行（那会让两方同时写盘），而是抛 `LockTimeout`（`TimeoutError`
    的子类）让调用方报错退出；陈旧锁文件（超过 stale_seconds 未删，通常是进程被
    强杀留下）会自动清理回收。
    """
    ap = os.path.abspath(path)
    os.makedirs(os.path.dirname(ap), exist_ok=True)
    lock_path = ap + ".lock"
    tlk = _thread_lock_for(ap)
    with tlk:
        deadline = time.monotonic() + float(timeout)
        fd = None
        while True:
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, ("%d\n%d\n" % (os.getpid(), int(time.time()))).encode("ascii"))
                except OSError:
                    pass
                break
            except FileExistsError:
                try:
                    age = time.time() - os.path.getmtime(lock_path)
                    if age > float(stale_seconds):
                        os.remove(lock_path)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise LockTimeout("等待裁决表锁超时（%s）：可能另一进程正占用；"
                                      "这不是数据问题，稍后重试即可" % lock_path)
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                if fd is not None:
                    os.close(fd)
            except OSError:
                pass
            try:
                os.remove(lock_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# 裁决提交（WebUI POST /decisions 与 CLI judge 共用同一套校验、历史升级与停机检测）
# ---------------------------------------------------------------------------

_HUMAN_PREFIXES = ("人:", "human:", "human/")


def _is_agent_actor(who, lease_state):
    """这次写入的归属方，**是否算 agent**（agent 不许覆盖 conflict_locked 条目）。

    默认认成 **agent**：认不出是"人"的，一律按 agent 处理——要覆盖必须由人显式
    `force_l3=True`（CLI `--force-l3`）。方向反过来（默认当人）等于给所有匿名
    写入者发人的权限，而 conflict_locked 存在的前提恰恰是"除了人，谁都不能再改"。

    实测踩过的坑：上一版只认 `agent:` / `agent/` 前缀，于是 CLI 默认 actor
    `"cli"`、WebUI 默认 `"webui"`、L2 规则的 `"rule:l2:<actor>"` 全被判成"人"，
    同一份 conflict_locked 条目下 `agent:claude` 被拦住、`cli` 与 `webui`
    却 `ok=True` 写进去了——防线存在的意义被默认值抵消。

    白名单只有三种人：`人:` / `human:` 前缀，或持有 `role="human"` 的活跃租约。
    """
    w = str(who or "").strip().lower()
    if not w:
        return True                      # 没署名 = 不知道是谁 = 按 agent 处理
    if w.startswith(_HUMAN_PREFIXES):
        return False
    if lease_state and lease_state.get("active") and lease_state.get("role") == "human":
        return False
    return True


def _apply_updates_in_memory(doc, updates, lease_state, actor="", default_actor="cli",
                             now=None, force_l3=False):
    """在内存 doc 上执行更新校验、改判历史与 L3 锁定（不写盘）。返回 (result_dict, changed_doc_flag)。"""
    who = (lease_state.get("owner") if lease_state.get("active") else "") or \
          (str(actor).strip() if actor else "") or default_actor
    at = now or time.strftime("%Y-%m-%dT%H:%M:%S")
    is_agent = _is_agent_actor(who, lease_state)
    cur = revision_of(doc)

    by_key = {e.get("key"): e for e in (doc.get("decisions") or [])}
    errors, changed, skipped = [], 0, 0
    escalated_l3 = []
    judged_non_q, judged_total = 0, 0

    for u in updates or []:
        if not isinstance(u, dict):
            errors.append("更新项必须是对象：%r" % (u,))
            continue
        k = u.get("key")
        e = by_key.get(k)
        if e is None:
            errors.append("键不存在：%s" % k)
            continue
        v = u.get("verdict")
        repl = u.get("replacement")
        if v not in VERDICTS and v != "":
            errors.append("%s：判定取值非法 %r" % (k, v))
            continue
        if v == "C" and not (repl or "").strip():
            errors.append("%s：判定 C 但没给「替换整行」" % k)
            continue
        if v in ("A", "B", "?") and (repl or "").strip():
            errors.append("%s：判定 %s 时不能同时给替换整行" % (k, v))
            continue
        if v in ("B", "C") and e.get("y0") is None:
            errors.append("%s：这一条没有行坐标 y0，回填会被跳过；请在表格里补上行 y0" % k)
            continue
        if not v:
            skipped += 1
            continue
        if e.get("conflict_locked") and is_agent and not force_l3:
            errors.append("%s：该条目因多次改判已锁定为 L3，请交人工裁决（或加 --force-l3）" % k)
            continue
        judged_total += 1
        if v in ("A", "B", "C"):
            judged_non_q += 1
        want_level = u.get("level") if u.get("level") in LEVELS else None
        if (e.get("verdict") == v
                and e.get("replacement") == (repl if v == "C" else None)
                and (not want_level or want_level == (e.get("level") or "L1"))):
            skipped += 1
            continue

        old_by = (e.get("by") or "").strip()
        old_v = e.get("verdict") or "?"
        old_repl = e.get("replacement")
        was_locked = bool(e.get("conflict_locked"))
        if old_by or e.get("status") in ("applied", "missing"):
            hist = list(e.get("history") or [])
            hist_rec = {"verdict": old_v, "replacement": old_repl}
            if old_by:
                hist_rec["by"] = old_by
            if e.get("at"):
                hist_rec["at"] = e["at"]
            hist.append(hist_rec)
            e["history"] = hist
            if len(hist) >= 2 and not was_locked:
                e["level"] = "L3"
                e["conflict_locked"] = True
                tag = "多次改判（已转 L3 人工确认）"
                if tag not in (e.get("note") or ""):
                    e["note"] = ((e.get("note") or "") + "；" + tag).lstrip("；")
                escalated_l3.append(k)

        e["verdict"] = v
        e["replacement"] = repl if v == "C" else None
        e["status"] = "pending"
        if u.get("level") in LEVELS and not e.get("conflict_locked"):
            e["level"] = u["level"]
        if isinstance(u.get("note"), str) and u["note"].strip():
            note_add = u["note"].strip()
            if note_add not in (e.get("note") or ""):
                e["note"] = ((e.get("note") or "") + "；" + note_add).lstrip("；")
        e["by"] = who
        e["at"] = at
        changed += 1

    if errors:
        return {"ok": False, "changed": 0, "skipped": skipped,
                "errors": errors, "conflict": None, "revision": cur,
                "escalated_l3": [], "confirm_rate": None,
                "remaining_pending": None, "stop_hints": []}, False

    if changed:
        probs = validate(doc)
        if probs:
            return {"ok": False, "changed": 0, "skipped": skipped,
                    "errors": ["合入后裁决表不合法，未写盘：" + p for p in probs[:20]],
                    "conflict": None, "revision": cur,
                    "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}, False

    rem = sum(1 for item in (doc.get("decisions") or [])
              if (item.get("verdict") or "?") == "?")
    rate = round(float(judged_non_q) / judged_total, 4) if judged_total else None
    hints = []
    if 0 < rem < 5:
        hints.append("剩余待裁决仅 %d 条（<5），建议停批转人工收尾（PROMPTS.md 停止条件）" % rem)
    if judged_total >= 5 and rate is not None and rate < 0.30:
        hints.append("本批有效确认率 %.1f%% 低于 30%%，建议停止继续跑批并检查候选质量（PROMPTS.md 停止条件）"
                     % (rate * 100))
    if escalated_l3:
        hints.append("%d 条因多次改判已自动升级 L3 转人工：%s"
                     % (len(escalated_l3), "、".join(escalated_l3[:5])))

    return {"ok": True, "changed": changed, "skipped": skipped, "errors": [],
            "conflict": None, "revision": cur,
            "escalated_l3": escalated_l3, "confirm_rate": rate,
            "remaining_pending": rem, "stop_hints": hints}, bool(changed)


def submit(path, updates, base_revision=None, lease_token=None, actor="",
           default_actor="cli", now=None, force_l3=False):
    """把一批判定安全写入 decisions.json。**全有或全无校验，并发由锁 + revision + lease 保护**。

    返回 dict:
      ok, changed, skipped, errors, conflict, revision,
      escalated_l3, confirm_rate, remaining_pending, stop_hints
    """
    import lease as lease_mod

    if base_revision is not None:
        try:
            want_rev = int(base_revision)
        except (TypeError, ValueError):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["base_revision 必须是整数：%r" % (base_revision,)],
                    "conflict": None, "revision": None,
                    "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}
    else:
        want_rev = None

    with locked(path):
        if not os.path.exists(path):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["找不到裁决表 %s（先跑 decisions 阶段）" % path],
                    "conflict": None, "revision": None,
                    "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}
        try:
            doc = read(path)
        except (ValueError, OSError) as e:
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["裁决表读不出来：%s（%s）" % (path, e)],
                    "conflict": None, "revision": None,
                    "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}

        cur = revision_of(doc)
        if want_rev is not None and want_rev != cur:
            return {"ok": False, "changed": 0, "skipped": 0, "errors": [],
                    "conflict": {
                        "kind": "revision",
                        "expected": want_rev,
                        "actual": cur,
                        "reason": "裁决表在你打开页面之后被别人改过（revision %s → %s）。"
                                  "为避免覆盖别人的结果，这一批没有写盘：请刷新后重新确认。"
                                  % (want_rev, cur),
                    },
                    "revision": cur, "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}

        lease_conflict = lease_mod.check(doc, lease_token)
        if lease_conflict:
            holder = lease_conflict.get("holder") or {}
            return {"ok": False, "changed": 0, "skipped": 0, "errors": [],
                    "conflict": {
                        "kind": "lease",
                        "reason": "裁决表正被 %s 改（%s）：这一批没有写盘。同一时间只允许一方改，"
                                  "请等它释放/超时（或由人在校对页接管）。"
                                  % (holder.get("owner") or "?",
                                     lease_mod.describe(holder)),
                        "holder": holder,
                    },
                    "revision": cur, "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}

        lease_state = lease_mod.state(doc)
        res, should_write = _apply_updates_in_memory(
            doc, updates, lease_state, actor=actor,
            default_actor=default_actor, now=now, force_l3=force_l3)
        if should_write and res.get("ok"):
            doc = write(path, doc)
            res["revision"] = revision_of(doc)
        return res


# ---------------------------------------------------------------------------
# CLI（无头提交裁决：decisions.py submit / bookflow.py judge）
# ---------------------------------------------------------------------------

def _resolve_decisions_path(work, dpath=""):
    if dpath:
        return os.path.abspath(dpath)
    import paths
    import runs
    w = (work or "").strip()
    if not w:
        return ""
    if os.path.isdir(w):
        return paths.decisions_path(os.path.abspath(w))
    root = runs.resolve(w, paths.repo_root())
    if (not root or not os.path.isdir(root)) and "/" not in w and "\\" not in w:
        root = runs.resolve("runs/" + w, paths.repo_root())
    if root and os.path.isdir(root):
        return paths.decisions_path(root)
    return ""


def _load_updates_payload(input_path):
    """读提交输入：支持 {"base_revision":..,"updates":[...]} 或直接 [...] 列表。"""
    if input_path == "-":
        raw = sys.stdin.read()
        data = json.loads(raw)
    else:
        data = jsonio.read(input_path)
    if isinstance(data, list):
        return data, {}
    if isinstance(data, dict) and isinstance(data.get("updates"), list):
        return data["updates"], data
    raise ValueError("提交输入必须是 JSON 数组，或含 updates 数组的 JSON 对象")


def submit_cli(argv=None):
    """CLI 提交裁决。退出码：0 成功 / 1 参数或校验错 / 2 revision 或租约冲突。"""
    stdio.utf8_stdio()
    ap = argparse.ArgumentParser(
        prog="decisions.py submit",
        description="无头提交裁决到 decisions.json（带 revision 与 lease 保护）")
    ap.add_argument("--work", default="", help="run id（如 lacan）或工作目录")
    ap.add_argument("--decisions", default="", help="裁决表路径（默认按布局解析）")
    ap.add_argument("--input", required=True, help="判定 JSON 文件（或 - 从 stdin 读）")
    ap.add_argument("--base-revision", dest="base_revision", default=None,
                    help="打开清单时看到的 revision（也可放在输入 JSON 的 base_revision 字段）")
    ap.add_argument("--lease-token", dest="lease_token", default="",
                    help="活跃租约 token（有租约时必传，也可放输入 JSON 的 lease_token）")
    ap.add_argument("--actor", default="", help="归属标记，如 agent:claude / 人:小王")
    ap.add_argument("--force-l3", dest="force_l3", action="store_true",
                    help="允许覆盖已因多次改判锁定的 L3 条目（仅人工核定后使用）")
    ap.add_argument("--json", dest="as_json", action="store_true",
                    help="stdout 只输出 JSON")
    try:
        a = ap.parse_args(argv)
    except SystemExit as ex:
        return 0 if ex.code in (0, None) else 1

    path = _resolve_decisions_path(a.work, a.decisions)
    if not path:
        sys.stderr.write("参数错：需要有效的 --work 或 --decisions\n")
        return 1

    try:
        updates, meta = _load_updates_payload(a.input)
    except (OSError, ValueError, json.JSONDecodeError) as e:
        sys.stderr.write("读不出提交输入 %s：%s\n" % (a.input, e))
        return 1

    base = a.base_revision if a.base_revision is not None else meta.get("base_revision")
    if base is None:
        sys.stderr.write("参数错：缺少 --base-revision（并发保护不允许省略）\n")
        return 1
    token = a.lease_token or meta.get("lease_token") or ""
    actor = a.actor or meta.get("actor") or ""

    res = submit(path, updates, base_revision=base, lease_token=token,
                 actor=actor, default_actor="cli", force_l3=a.force_l3)
    if res.get("conflict"):
        if a.as_json:
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
        sys.stderr.write("  ！冲突：%s\n" % res["conflict"].get("reason"))
        return 2
    if not res.get("ok"):
        if a.as_json:
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
        for err in res.get("errors") or []:
            sys.stderr.write("  ！%s\n" % err)
        return 1

    if a.as_json:
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
    else:
        print("已写入 %d 条（跳过 %d 条），revision %d，剩余待裁决 %s 条"
              % (res["changed"], res["skipped"], res["revision"], res["remaining_pending"]))
        for h in res.get("stop_hints") or []:
            print("  提示：%s" % h)
    return 0


# ---------------------------------------------------------------------------
# 协同分布统计与 L2 规则预览 / 批量应用（对应 PROMPTS.md L2）
# ---------------------------------------------------------------------------

def _actor_kind(entry):
    by = (entry.get("by") or "").strip()
    if not by:
        return "unjudged" if (entry.get("verdict") or "?") == "?" else "machine"
    low = by.lower()
    if low.startswith("agent:") or low.startswith("agent/"):
        return "agent"
    if low.startswith("rule:") or low.startswith("rule/"):
        return "rule"
    # 只有明确署名的人才算 human，其余（`cli` / `webui` 这类默认值）算 agent：
    # 与 `_is_agent_actor` 同一口径，否则会出现「提交时按 agent 拦下来、统计时
    # 又算成人判」的两套说法，而界面上的"人机占比"正是拿它算的。
    if low.startswith(_HUMAN_PREFIXES):
        return "human"
    return "agent"


def collab_stats(doc, freq_threshold=5):
    """汇总裁决表的人/AI/规则协同分布、分级分布、升级锁定数与高频可归纳规则组。"""
    import make_table as mt

    items = (doc or {}).get("decisions") or []
    actors = {"unjudged": 0, "machine": 0, "agent": 0, "rule": 0, "human": 0}
    levels = {"L0": 0, "L1": 0, "L2": 0, "L3": 0}
    l3_pending = 0
    escalated = 0
    need_line_confirm = 0
    by_groups = {}

    for e in items:
        ak = _actor_kind(e)
        actors[ak] = actors.get(ak, 0) + 1
        lv = e.get("level") or "L1"
        if lv not in levels:
            lv = "L1"
        levels[lv] += 1
        v = e.get("verdict") or "?"
        if lv == "L3" and v == "?":
            l3_pending += 1
        if e.get("conflict_locked"):
            escalated += 1
        if e.get("need_line_confirm"):
            need_line_confirm += 1

        if mt.classify(e) == "eyes":
            g = mt.group_of(e)
            bucket = by_groups.setdefault(g, {"total": 0, "pending": 0, "samples": []})
            bucket["total"] += 1
            if v == "?" and (e.get("status") or "pending") == "pending":
                bucket["pending"] += 1
                if len(bucket["samples"]) < 5:
                    bucket["samples"].append({
                        "key": e.get("key"),
                        "page": e.get("page"),
                        "A": e.get("A") or "",
                        "B": e.get("B") or "",
                    })

    high_freq = []
    for g, info in by_groups.items():
        if info["total"] >= freq_threshold and info["pending"] > 0:
            high_freq.append({
                "group": g,
                "total": info["total"],
                "pending": info["pending"],
                "samples": info["samples"],
            })
    high_freq.sort(key=lambda x: (-x["pending"], -x["total"], x["group"]))

    return {
        "total": len(items),
        "actors": actors,
        "levels": levels,
        "l3_pending": l3_pending,
        "escalated": escalated,
        "need_line_confirm": need_line_confirm,
        "high_freq_groups": high_freq[:20],
    }


_FREQ_NOTE_RE = re.compile(r"A「[^」]*」最强词频\s*(\d+)\s*/\s*B「[^」]*」最强词频\s*(\d+)")


def _confident_verdict_of(entry, min_ratio):
    """从条目的 note 词频信息中判断高置信倾向。返回 (verdict, ratio) 或 (None, None)。"""
    m = _FREQ_NOTE_RE.search(entry.get("note") or "")
    if not m:
        return None, None
    ha, hb = int(m.group(1)), int(m.group(2))
    if ha <= 0 and hb <= 0:
        return None, None
    ra = float(ha) / max(hb, 1)
    rb = float(hb) / max(ha, 1)
    if ha > 0 and ra >= min_ratio:
        return "A", round(ra, 2)
    if hb > 0 and rb >= min_ratio:
        return "B", round(rb, 2)
    return None, None


def accept_confident(path, base_revision, min_ratio=10.0, only="eyes", dry_run=False,
                     lease_token=None, actor="rule:confident", now=None):
    """高置信快采：对待定条目中词频比 >= min_ratio 的单边高置信项自动采用 A/B。

    跳过 conflict_locked / need_line_confirm / L3 / 未定位条目；受 submit() + 文件锁保护。
    """
    import make_table as mt

    try:
        ratio_th = float(min_ratio)
    except (TypeError, ValueError):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["min_ratio 必须是数字：%r" % (min_ratio,)],
                "conflict": None, "revision": None, "matched": 0}
    if not dry_run and base_revision is None:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["accept_confident 缺少 base_revision（必须有并发基线）"],
                "conflict": None, "revision": None, "matched": 0}
    if not os.path.exists(path):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["找不到裁决表 %s（先跑 decisions 阶段）" % path],
                "conflict": None, "revision": None, "matched": 0}
    try:
        doc = read(path)
    except (OSError, ValueError) as e:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["裁决表读不出来：%s" % e],
                "conflict": None, "revision": None, "matched": 0}

    cur_rev = revision_of(doc)
    if dry_run and base_revision is not None:
        try:
            want_rev = int(base_revision)
        except (TypeError, ValueError):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["base_revision 必须是整数：%r" % (base_revision,)],
                    "conflict": None, "revision": cur_rev, "matched": 0}
        if want_rev != cur_rev:
            return {"ok": False, "changed": 0, "skipped": 0, "errors": [],
                    "conflict": {"kind": "revision", "expected": want_rev, "actual": cur_rev,
                                 "reason": "裁决表已被修改（revision %s → %s）" % (want_rev, cur_rev)},
                    "revision": cur_rev, "matched": 0}

    updates = []
    items_preview = []
    skipped_reasons = {}

    def _bump(reason):
        skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1

    for e in doc.get("decisions") or []:
        if e.get("y0") is None or not e.get("page"):
            _bump("unlocated")
            continue
        if e.get("conflict_locked"):
            _bump("conflict_locked")
            continue
        if e.get("need_line_confirm"):
            _bump("need_line_confirm")
            continue
        if (e.get("level") or "L1") == "L3":
            _bump("L3")
            continue
        kind = mt.classify(e)
        if kind in ("same", "unlocated"):
            _bump(kind)
            continue
        if only != "all" and kind != only:
            _bump("other_kind")
            continue
        v = e.get("verdict") or "?"
        st = e.get("status") or "pending"
        if not (v == "?" and st == "pending"):
            _bump("already_judged")
            continue
        pick, got_ratio = _confident_verdict_of(e, ratio_th)
        if not pick:
            _bump("below_min_ratio")
            continue
        if pick == "B" and not (e.get("B") or ""):
            _bump("empty_b")
            continue
        updates.append({
            "key": e["key"],
            "verdict": pick,
            "level": "L2",
            "note": "高置信快采(ratio=%.1f>=%.1f)" % (got_ratio, ratio_th),
        })
        items_preview.append({
            "key": e["key"],
            "page": e.get("page"),
            "y0": e.get("y0"),
            "A": e.get("A") or "",
            "B": e.get("B") or "",
            "verdict": pick,
            "ratio": got_ratio,
        })

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "changed": 0,
            "skipped": sum(skipped_reasons.values()),
            "matched": len(updates),
            "min_ratio": ratio_th,
            "only": only,
            "revision": cur_rev,
            "items": items_preview[:50],
            "items_total": len(items_preview),
            "skipped_reasons": skipped_reasons,
            "errors": [],
            "conflict": None,
        }

    res = submit(path, updates, base_revision=base_revision, lease_token=lease_token,
                 actor=actor or "rule:confident", default_actor="rule:confident", now=now)
    res["dry_run"] = False
    res["matched"] = len(updates)
    res["min_ratio"] = ratio_th
    res["only"] = only
    res["items"] = items_preview[:50]
    res["items_total"] = len(items_preview)
    res["skipped_reasons"] = skipped_reasons
    return res


def apply_group_verdict(path, group, verdict, base_revision, only="eyes",
                        lease_token=None, actor="", now=None):
    """整组批量裁决：将指定错字对分组下待裁决条目统一设为 A 或 B。

    跳过 conflict_locked / need_line_confirm / L3 / 未定位条目；受 submit() + 文件锁保护。
    """
    import make_table as mt

    want_group = (group or "").strip()
    if not want_group:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["group 不能为空"],
                "conflict": None, "revision": None, "matched": 0}
    if verdict not in ("A", "B"):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["verdict 必须是 A 或 B：%r" % (verdict,)],
                "conflict": None, "revision": None, "matched": 0}
    if base_revision is None:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["apply_group_verdict 缺少 base_revision（必须有并发基线）"],
                "conflict": None, "revision": None, "matched": 0}
    if not os.path.exists(path):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["找不到裁决表 %s（先跑 decisions 阶段）" % path],
                "conflict": None, "revision": None, "matched": 0}
    try:
        doc = read(path)
    except (OSError, ValueError) as e:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["裁决表读不出来：%s" % e],
                "conflict": None, "revision": None, "matched": 0}

    updates = []
    skipped_reasons = {}

    def _bump(reason):
        skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1

    for e in doc.get("decisions") or []:
        if e.get("y0") is None or not e.get("page"):
            _bump("unlocated")
            continue
        if e.get("conflict_locked"):
            _bump("conflict_locked")
            continue
        if e.get("need_line_confirm"):
            _bump("need_line_confirm")
            continue
        if (e.get("level") or "L1") == "L3":
            _bump("L3")
            continue
        kind = mt.classify(e)
        if kind in ("same", "unlocated"):
            _bump(kind)
            continue
        if only != "all" and kind != only:
            _bump("other_kind")
            continue
        if mt.group_of(e) != want_group:
            continue
        v = e.get("verdict") or "?"
        st = e.get("status") or "pending"
        if not (v == "?" and st == "pending"):
            _bump("already_judged")
            continue
        if verdict == "B" and not (e.get("B") or ""):
            _bump("empty_b")
            continue
        updates.append({
            "key": e["key"],
            "verdict": verdict,
            "note": "整组判定(%s): %s" % (want_group, verdict),
        })

    res = submit(path, updates, base_revision=base_revision, lease_token=lease_token,
                 actor=actor, default_actor="cli", now=now)
    res["group"] = want_group
    res["verdict"] = verdict
    res["only"] = only
    res["matched"] = len(updates)
    res["skipped_reasons"] = skipped_reasons
    return res


def _resolve_ocr_dir_for_decisions(decisions_path, explicit_ocr_dir=""):
    """未显式给 ocr_dir 时，从裁决表所属 run 自动找最高优 OCR 目录。"""
    if explicit_ocr_dir and os.path.isdir(explicit_ocr_dir):
        return explicit_ocr_dir
    import paths
    import runs
    ap = os.path.abspath(decisions_path)
    run_root = os.path.dirname(os.path.dirname(ap))
    for name in runs.OCR_PRIORITY:
        d = paths.ocr_dir(run_root, name)
        if os.path.isdir(d) and any(f.endswith(".png.json") for f in os.listdir(d)):
            return d
    return ""


def _append_book_rule(decisions_path, rec):
    """将全书 L2 规则追加到 <review_dir>/book_rules.json（原子写）。"""
    review_dir = os.path.dirname(os.path.abspath(decisions_path))
    rp = os.path.join(review_dir, "book_rules.json")
    existing = []
    if os.path.exists(rp):
        try:
            data = jsonio.read(rp)
            if isinstance(data, list):
                existing = data
            elif isinstance(data, dict) and isinstance(data.get("rules"), list):
                existing = data["rules"]
        except (OSError, ValueError):
            existing = []
    existing.append(rec)
    os.makedirs(review_dir, exist_ok=True)
    jsonio.write(rp, existing, indent=1)
    return rp


def preview_rule(doc, pattern, replacement, exclude="", group="", only="eyes",
                 include_judged=False, max_preview=50, scope="decisions", ocr_dir=""):
    """L2 正则规则干跑预览：受 conflict_locked / need_line_confirm / exclude 保护。

    scope="decisions"（默认）：只扫描 decisions.json 中待裁决条目；
    scope="book"：扫描 ocr_dir 全部页级 OCR 行（尊重 exclude），已有条目受保护、未入表的新行也会纳入预览。
    """
    import make_table as mt

    if scope not in ("decisions", "book"):
        return {"ok": False, "error": "scope 必须是 decisions 或 book：%r" % (scope,)}
    if not pattern:
        return {"ok": False, "error": "pattern 不能为空"}
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return {"ok": False, "error": "pattern 正则非法：%s" % e}
    ex_rx = None
    if exclude:
        try:
            ex_rx = re.compile(exclude)
        except re.error as e:
            return {"ok": False, "error": "exclude 正则非法：%s" % e}

    want_group = (group or "").strip()
    matches = []
    excluded_sample = []
    excluded_count = 0
    skipped_reasons = {}

    def _bump(reason):
        skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1

    if scope == "decisions":
        for e in (doc or {}).get("decisions") or []:
            if e.get("y0") is None or not e.get("page"):
                _bump("unlocated")
                continue
            if e.get("conflict_locked"):
                _bump("conflict_locked")
                continue
            if e.get("need_line_confirm"):
                _bump("need_line_confirm")
                continue
            kind = mt.classify(e)
            if kind in ("same", "unlocated"):
                _bump(kind)
                continue
            if only != "all" and kind != only:
                _bump("other_kind")
                continue
            g = mt.group_of(e)
            if want_group and g != want_group:
                _bump("other_group")
                continue
            v = e.get("verdict") or "?"
            st = e.get("status") or "pending"
            if not include_judged and not (v == "?" and st == "pending"):
                _bump("already_judged")
                continue

            src_text = e.get("A") or ""
            if not rx.search(src_text):
                continue
            if ex_rx and ex_rx.search(src_text):
                excluded_count += 1
                if len(excluded_sample) < 10:
                    excluded_sample.append({"key": e.get("key"), "page": e.get("page"), "A": src_text})
                continue
            try:
                new_text = rx.sub(replacement, src_text)
            except re.error as e:
                return {"ok": False, "error": "replacement 模板非法：%s" % e}
            if new_text == src_text:
                continue

            b_text = e.get("B") or ""
            if new_text == b_text:
                verdict = "B"
                repl = None
            else:
                verdict = "C"
                repl = new_text
            matches.append({
                "key": e.get("key"),
                "page": e.get("page"),
                "y0": e.get("y0"),
                "group": g,
                "A": src_text,
                "B": b_text,
                "new": new_text,
                "verdict": verdict,
                "replacement": repl,
            })
    else:
        if not ocr_dir or not os.path.isdir(ocr_dir):
            return {"ok": False, "error": "scope='book' 需要有效的 ocr_dir：%r" % (ocr_dir,)}
        page_files = sorted(glob.glob(os.path.join(ocr_dir, "*.png.json")))
        if not page_files:
            page_files = sorted(
                fp for fp in glob.glob(os.path.join(ocr_dir, "*.json"))
                if not os.path.basename(fp).startswith("_")
            )
        by_key = {e.get("key"): e for e in (doc or {}).get("decisions") or []}
        for fp in page_files:
            try:
                pd = pagedoc.read(fp)
            except (ValueError, OSError):
                continue
            pn = page_name(pd.get("name") or os.path.basename(fp).replace(".json", ""))
            for L in pd.get("lines") or []:
                y0 = L.get("y0")
                src_text = L.get("t") or ""
                if y0 is None or not src_text:
                    continue
                if not rx.search(src_text):
                    continue
                k = key_of(pn, y0)
                existing = by_key.get(k)
                if existing is not None:
                    if existing.get("conflict_locked"):
                        _bump("conflict_locked")
                        continue
                    if existing.get("need_line_confirm"):
                        _bump("need_line_confirm")
                        continue
                    v = existing.get("verdict") or "?"
                    st = existing.get("status") or "pending"
                    if not include_judged and not (v == "?" and st == "pending"):
                        _bump("already_judged")
                        continue
                if ex_rx and ex_rx.search(src_text):
                    excluded_count += 1
                    if len(excluded_sample) < 10:
                        excluded_sample.append({"key": k, "page": pn, "A": src_text})
                    continue
                try:
                    new_text = rx.sub(replacement, src_text)
                except re.error as e:
                    return {"ok": False, "error": "replacement 模板非法：%s" % e}
                if new_text == src_text:
                    continue
                if existing is not None:
                    b_text = existing.get("B") or ""
                    g = mt.group_of(existing)
                    if new_text == b_text:
                        verdict, repl = "B", None
                    else:
                        verdict, repl = "C", new_text
                    is_new = False
                else:
                    b_text = new_text
                    g = want_group or ("%s→%s" % (pattern, replacement))
                    verdict, repl = "C", new_text
                    is_new = True
                matches.append({
                    "key": k,
                    "page": pn,
                    "y0": y0,
                    "group": g,
                    "A": src_text,
                    "B": b_text,
                    "new": new_text,
                    "verdict": verdict,
                    "replacement": repl,
                    "is_new": is_new,
                })

    updates = []
    rule_note = "L2规则: %s -> %s%s" % (pattern, replacement,
                                        ("（排除 %s）" % exclude) if exclude else "")
    for m in matches:
        upd = {"key": m["key"], "verdict": m["verdict"], "level": "L2", "note": rule_note}
        if m["replacement"] is not None:
            upd["replacement"] = m["replacement"]
        if m.get("is_new"):
            upd["_is_new"] = True
            upd["page"] = m["page"]
            upd["y0"] = m["y0"]
            upd["A"] = m["A"]
            upd["B"] = m["B"]
        updates.append(upd)

    return {
        "ok": True,
        "scope": scope,
        "revision": revision_of(doc),
        "pattern": pattern,
        "replacement": replacement,
        "exclude": exclude or "",
        "group": want_group,
        "only": only,
        "matched": len(matches),
        "excluded": excluded_count,
        "excluded_sample": excluded_sample,
        "skipped_reasons": skipped_reasons,
        "items": matches[:max_preview],
        "items_total": len(matches),
        "items_truncated": len(matches) > len(matches[:max_preview]),
        "updates": updates,
    }


def apply_rule(path, pattern, replacement, base_revision, exclude="", group="",
               only="eyes", include_judged=False, lease_token=None,
               actor="rule:l2", now=None, scope="decisions", ocr_dir=""):
    """把 L2 规则匹配结果按事务写入裁决表（受 revision/lease/L3 锁保护）。

    scope="decisions"（默认）：仅修改 decisions.json 中已有待裁决条目；
    scope="book"：扫描 ocr_dir 全部 OCR 行，新增/更新 L2 条目并追加记录到 <review_dir>/book_rules.json。
    """
    import lease as lease_mod

    if scope not in ("decisions", "book"):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["scope 必须是 decisions 或 book：%r" % (scope,)],
                "conflict": None, "revision": None, "matched": 0, "excluded": 0}
    if base_revision is None:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["apply_rule 缺少 base_revision（批量规则必须有并发基线）"],
                "conflict": None, "revision": None, "matched": 0, "excluded": 0}

    try:
        want_rev = int(base_revision)
    except (TypeError, ValueError):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["base_revision 必须是整数：%r" % (base_revision,)],
                "conflict": None, "revision": None, "matched": 0, "excluded": 0}

    if scope == "decisions":
        if not os.path.exists(path):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["找不到裁决表 %s（先跑 decisions 阶段）" % path],
                    "conflict": None, "revision": None, "matched": 0, "excluded": 0}
        try:
            doc = read(path)
        except (OSError, ValueError) as e:
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["裁决表读不出来：%s" % e],
                    "conflict": None, "revision": None, "matched": 0, "excluded": 0}

        prev = preview_rule(doc, pattern, replacement, exclude=exclude, group=group,
                            only=only, include_judged=include_judged, scope="decisions")
        if not prev.get("ok"):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": [prev.get("error") or "规则无效"],
                    "conflict": None, "revision": revision_of(doc),
                    "matched": 0, "excluded": 0}

        res = submit(path, prev["updates"], base_revision=base_revision,
                     lease_token=lease_token, actor=actor or "rule:l2",
                     default_actor="rule:l2", now=now)
        res["scope"] = "decisions"
        res["matched"] = prev["matched"]
        res["excluded"] = prev["excluded"]
        res["excluded_sample"] = prev["excluded_sample"]
        res["skipped_reasons"] = prev["skipped_reasons"]
        return res

    # scope == "book"：在同一文件锁内完成扫描、新增条目、应用更新与写 book_rules.json
    resolved_ocr = _resolve_ocr_dir_for_decisions(path, ocr_dir)
    if not resolved_ocr:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["scope='book' 找不到可用的 OCR 目录（请传 ocr_dir）"],
                "conflict": None, "revision": None, "matched": 0, "excluded": 0}

    with locked(path):
        if os.path.exists(path):
            try:
                doc = read(path)
            except (OSError, ValueError) as e:
                return {"ok": False, "changed": 0, "skipped": 0,
                        "errors": ["裁决表读不出来：%s" % e],
                        "conflict": None, "revision": None, "matched": 0, "excluded": 0}
        elif want_rev == 0:
            doc = _doc([], queue_from="book_rule")
        else:
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["找不到裁决表 %s（先跑 decisions 阶段）" % path],
                    "conflict": None, "revision": None, "matched": 0, "excluded": 0}

        cur = revision_of(doc)
        if want_rev != cur:
            return {"ok": False, "changed": 0, "skipped": 0, "errors": [],
                    "conflict": {
                        "kind": "revision", "expected": want_rev, "actual": cur,
                        "reason": "裁决表在你打开页面之后被别人改过（revision %s → %s）。" % (want_rev, cur),
                    },
                    "revision": cur, "matched": 0, "excluded": 0}

        lease_conflict = lease_mod.check(doc, lease_token)
        if lease_conflict:
            holder = lease_conflict.get("holder") or {}
            return {"ok": False, "changed": 0, "skipped": 0, "errors": [],
                    "conflict": {
                        "kind": "lease",
                        "reason": "裁决表正被 %s 改（%s）：这一批没有写盘。"
                                  % (holder.get("owner") or "?", lease_mod.describe(holder)),
                        "holder": holder,
                    },
                    "revision": cur, "matched": 0, "excluded": 0}

        prev = preview_rule(doc, pattern, replacement, exclude=exclude, group=group,
                            only=only, include_judged=include_judged,
                            scope="book", ocr_dir=resolved_ocr)
        if not prev.get("ok"):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": [prev.get("error") or "规则无效"],
                    "conflict": None, "revision": cur,
                    "matched": 0, "excluded": 0}

        by_key = {e.get("key"): e for e in doc.get("decisions") or []}
        clean_updates = []
        added_new = 0
        for u in prev["updates"]:
            if u.get("_is_new") and u["key"] not in by_key:
                skel = make_decision(u["page"], u["y0"], A=u["A"], B=u["B"],
                                     verdict="?", replacement=None, level="L2", note="")
                doc["decisions"].append(skel)
                by_key[u["key"]] = skel
                added_new += 1
            cu = {"key": u["key"], "verdict": u["verdict"], "level": "L2", "note": u["note"]}
            if "replacement" in u:
                cu["replacement"] = u["replacement"]
            clean_updates.append(cu)

        lease_state = lease_mod.state(doc)
        res, should_write = _apply_updates_in_memory(
            doc, clean_updates, lease_state, actor=actor or "rule:l2",
            default_actor="rule:l2", now=now)
        if should_write and res.get("ok"):
            doc = write(path, doc)
            res["revision"] = revision_of(doc)
        if res.get("ok") and res.get("changed", 0) > 0:
            book_rules_path = _append_book_rule(path, {
                "at": now or time.strftime("%Y-%m-%dT%H:%M:%S"),
                "pattern": pattern,
                "replacement": replacement,
                "exclude": exclude or "",
                "group": group or "",
                "only": only,
                "actor": actor or "rule:l2",
                "matched": prev["matched"],
                "changed": res["changed"],
                "added": added_new,
                "excluded": prev["excluded"],
            })
            res["book_rules_path"] = book_rules_path

        res["scope"] = "book"
        res["added"] = added_new
        res["matched"] = prev["matched"]
        res["excluded"] = prev["excluded"]
        res["excluded_sample"] = prev["excluded_sample"]
        res["skipped_reasons"] = prev["skipped_reasons"]
        return res


def rule_cli(argv=None):
    """CLI 入口：预览或批量应用 L2 规则。退出码：0 成功 / 1 参数错 / 2 并发冲突。"""
    stdio.utf8_stdio()
    ap = argparse.ArgumentParser(
        prog="decisions.py rule",
        description="L2 正则规则预览/批量应用到裁决表（默认干跑）")
    ap.add_argument("--work", default="", help="run id（如 lacan）或工作目录")
    ap.add_argument("--decisions", default="", help="裁决表路径")
    ap.add_argument("--pattern", required=True, help="匹配 A 侧原行的正则表达式")
    ap.add_argument("--replacement", required=True, help="替换字符串（支持正则分组）")
    ap.add_argument("--exclude", default="", help="排除正则表达式（命中则跳过）")
    ap.add_argument("--group", default="", help="限定错字对分组（如 已→己）")
    ap.add_argument("--only", default="eyes", choices=["eyes", "noise", "all"])
    ap.add_argument("--scope", default="decisions", choices=["decisions", "book"],
                    help="应用范围：decisions=仅裁决表（默认）/ book=全书 OCR 行")
    ap.add_argument("--ocr-dir", dest="ocr_dir", default="",
                    help="scope=book 时扫描的 OCR 目录（默认自动探测最高优 OCR 目录）")
    ap.add_argument("--include-judged", action="store_true", help="也包含已非待定的条目")
    ap.add_argument("--apply", action="store_true", help="真正写入裁决表（默认仅干跑预览）")
    ap.add_argument("--base-revision", dest="base_revision", default=None,
                    help="应用时的并发基线 revision")
    ap.add_argument("--lease-token", dest="lease_token", default="")
    ap.add_argument("--actor", default="rule:l2")
    ap.add_argument("--json", dest="as_json", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit as ex:
        return 0 if ex.code in (0, None) else 1

    path = _resolve_decisions_path(a.work, a.decisions)
    if not path or (a.scope == "decisions" and not os.path.exists(path)):
        sys.stderr.write("参数错：找不到裁决表\n")
        return 1

    ocr_dir = _resolve_ocr_dir_for_decisions(path, a.ocr_dir) if a.scope == "book" else ""

    if not a.apply:
        doc = read(path) if os.path.exists(path) else _doc([], queue_from="book_rule")
        prev = preview_rule(doc, a.pattern, a.replacement, exclude=a.exclude,
                            group=a.group, only=a.only, include_judged=a.include_judged,
                            scope=a.scope, ocr_dir=ocr_dir)
        if not prev.get("ok"):
            sys.stderr.write("规则错：%s\n" % prev.get("error"))
            return 1
        out = dict(prev)
        out.pop("updates", None)
        if a.as_json:
            print(json.dumps(out, ensure_ascii=False, indent=1))
        else:
            print("L2 规则预览（%s）：命中 %d 条（排除 %d 条），revision=%d"
                  % (a.scope, out["matched"], out["excluded"], out["revision"]))
            for it in out["items"][:10]:
                print("  [%s] %s: %s -> %s" % (it["verdict"], it["key"], it["A"], it["new"]))
        return 0

    if a.base_revision is None:
        sys.stderr.write("参数错：--apply 必须带 --base-revision\n")
        return 1
    res = apply_rule(path, a.pattern, a.replacement, a.base_revision,
                     exclude=a.exclude, group=a.group, only=a.only,
                     include_judged=a.include_judged,
                     lease_token=a.lease_token or None, actor=a.actor,
                     scope=a.scope, ocr_dir=ocr_dir)
    if res.get("conflict"):
        if a.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        sys.stderr.write("  ！冲突：%s\n" % res["conflict"].get("reason"))
        return 2
    if not res.get("ok"):
        if a.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        for err in res.get("errors") or []:
            sys.stderr.write("  ！%s\n" % err)
        return 1
    if a.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        print("已按规则写入 %d 条（命中 %d / 排除 %d），revision=%d"
              % (res["changed"], res["matched"], res["excluded"], res["revision"]))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "submit":
        return submit_cli(argv[1:])
    if argv and argv[0] == "rule":
        return rule_cli(argv[1:])
    return submit_cli(argv)


if __name__ == "__main__":
    sys.exit(main())
