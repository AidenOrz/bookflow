"""decisions_core.schema — 裁决表常量、主键、条目构造与页文件名映射。"""
import glob
import os
import re

SCHEMA_VERSION = 1
VERDICTS = ("A", "B", "C", "?")
LEVELS = ("L0", "L1", "L2", "L3")
STATUSES = ("pending", "applied", "missing", "invalid")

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
