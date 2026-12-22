"""按裁决表（decisions.json）回填 OCR 结果。

## 这一版改了什么、为什么（全部有实测依据）

旧版有三个硬伤，都是实测复现过的：

1. **不幂等**。旧版只认「当前行文本 == 裁决里的 A」，对已经回填过的目录再跑一次
   就是「将应用 0 处」+ 6 条「未定位到（原文已变？）」——后者是误导告警：原文
   不是"变了"，是上一次已经改对了。这里改成三态判定 A（原文）/B（目标）/
   其它（真异常），已等于目标的行记为「此前已应用」。
2. **静默丢失**。旧版 build_patches 只处理"单一差异段"，多差异段的条目直接 skip
   且只打一行提示——实测 20 条硬编码裁决里 #3（半角逗号+空格两处差异）、
   #18（三个差异段）因此**从未生效**。这里默认整行覆盖（verdict=B 直接用 B 整行，
   verdict=C 用 replacement 整行覆盖），只有显式 match.require_single_segment=true
   时才退回旧行为。
3. **下标寻址**。旧版 `queue[idx - 1]` 取条目，队列顺序一变裁决整体错位。这里用
   `key = page@y0` 稳定主键（见 decisions.py）。

另外：路径不再相对 cwd 硬编码（--work），JSON 统一走 jsonio，**默认 dry-run**
（旧版默认原地覆写），备份改为「一次运行一个时间戳目录、只放本次真要改的页」
（旧版的 .bak 只在第一次创建，第二次运行不刷新，回滚时拿到的是最老的那份）。

## 用法

    python apply_decisions.py --work .                       # 只看不改（默认）
    python apply_decisions.py --work . --apply               # 真改 + 备份 + 回写 status
    python apply_decisions.py --work . --src ocr_fix --apply # 换回填目标目录
    python apply_decisions.py --work . --queue out/review_queue.json   # 旧格式（弃用）

裁决表的生成见 decisions.py（from_disagree / from_audit / from_queue / merge）。
"""
import argparse
import os
import shutil
import sys
import time
from difflib import SequenceMatcher

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import jsonio                     # noqa: E402
import decisions as dec           # noqa: E402
import pagedoc
import paths                    # noqa: E402
import stdio                      # noqa: E402

# 回填目标目录：相对 --work
DEFAULT_SRC = "ocr_merged"

# ---------------------------------------------------------------------------
# 旧版硬编码裁决表 —— 只给 --export-legacy 用，日常回填完全不读它
#
# 这 20 条来自 review_ai.png 的人工裁决，序号对应 out/review_queue.json 的下标。
# 它们已经迁到 <work>/out/decisions.json（逐条与这张表核对过 verdict/A/B 等价），
# 日常回填只认 decisions.json；这里保留常量只是为了 --export-legacy 在任何工作目录
# 里都能自救（旧工作目录往往没有单独的迁移数据文件），以及后人做等价核验。
#
# 迁移背景（这条要留在代码里）：review_queue.json **不是任何脚本生成的**，它是
# out/disagree.json 的人工筛选子集（20/196 条，字段完全一致：page,y0,y1,x0,x1,
# A,B,verdict,why,sA,sB，page 带 .png），所以既没有生成脚本可查、也不能靠下标稳定
# 寻址——旧版正是栽在 queue[idx-1] 上。
#
# 格式：(verdict, replacement, 说明)
#   "A" = 保留原样（仅登记）；"B" = 采用第二版整行；"?" = 待裁决；
#   replacement 只在 verdict=C 时有值（整行覆盖）。
# ---------------------------------------------------------------------------
LEGACY_DECISIONS = {
    1: ("B", None, "申→由：它是由柏拉图提出来的"),
    2: ("B", None, "一→——：意思——这两个词"),
    3: ("B", None, "半角逗号 → 全角（两个差异段，旧版静默跳过）"),
    4: ("A", None, "「裴颂」：原书即印作颂，通行写法是裴頠 → L3，不改，仅登记"),
    5: ("B", None, "一—→——"),
    6: ("A", None, "规律为己任"),
    7: ("?", None, "行尾破折号归属不明"),
    8: ("?", None, "上标脚注数字，另处理"),
    9: ("A", None, "概念入手"),
    10: ("B", None, "它已跳到你手上来"),
    11: ("?", None, "仅空格差异"),
    12: ("B", None, "已实现出来"),
    13: ("A", None, "决一步步得到提高"),
    14: ("B", None, "我——必然是客观存在的"),
    15: ("A", None, "堕入了另外一种不自由"),
    16: ("?", None, "仅空格差异"),
    17: ("A", None, "Horstmann."),
    18: ("B", None, "〈精神现象学〉（三个差异段，旧版静默跳过）"),
    19: ("A", None, "「萧董父」：原书字形与通行写法 萧萣父 不符 → L3，不改，仅登记"),
    20: ("A", None, "「萧董父」同上"),
}

# 留给人的条目：不该自动改，但要留痕（旧版只是 print 到终端，输出完就丢了）
# 格式：{序号: (level, 说明)}
LEGACY_NEEDS_HUMAN = {
    4: ("L3", "裴颂/裴頠：崇有论作者，通行写法为「裴頠」，但原书印的是「颂」"),
    19: ("L3", "萧董父/萧萣父：《中国哲学史》主编，通行写法待核，原书字形介于两者之间"),
    20: ("L3", "萧董父/萧萣父：同上"),
    8: ("L3", "已3→已：行末上标是脚注序号，应转成脚注而非正文数字"),
}

# 可选的旧表数据文件（--legacy-table）：给了就用文件覆盖上面的常量。
# 留这个口子是为了让"换一本书"的迁移不改代码——但新书该走 decisions.json，
# 这里只是一次性迁移通道。
LEGACY_TABLE = "out/legacy_decisions.json"


# ---------------------------------------------------------------------------
# 裁决 -> 期望文本
# ---------------------------------------------------------------------------

def diff_ops(a, b):
    """a/b 的非 equal opcode 列表（差异段）。"""
    sm = SequenceMatcher(None, a or "", b or "", autojunk=False)
    return [o for o in sm.get_opcodes() if o[0] != "equal"]


def desired_text(entry, require_single_segment=False):
    """把一条裁决翻译成「这一行最终该是什么」，或给出跳过原因。

    返回 (期望整行文本, None) 或 (None, 跳过原因)。

    verdict=A 不改（原样保留，只是一条登记）；verdict=? 还没裁决。
    verdict=B 是"采用第二版整行"，verdict=C 是"两者都不对，用 replacement 整行覆盖"。
    两者都走整行覆盖——这正是解决旧版"多差异段被静默跳过"的地方。
    require_single_segment=True 时才退回旧行为：只替换 A/B 之间的那一个差异段，
    多段的条目报"跳过"而不是悄悄丢掉。
    """
    if dec.is_invalid(entry):
        return None, "已标记为失效"
    v = entry.get("verdict")
    A = entry.get("A") or ""
    B = entry.get("B") or ""
    if v == "A":
        return None, "verdict=A 保留原样（仅登记）"
    if v == "?":
        return None, "verdict=? 未裁决"
    if v == "C":
        rep = entry.get("replacement")
        if not rep:
            return None, "verdict=C 但缺 replacement"
        return rep, None
    if v != "B":
        return None, "verdict 非法：%r" % (v,)
    if not B:
        return None, "verdict=B 但 B 为空"
    if require_single_segment:
        ops = diff_ops(A, B)
        if len(ops) != 1:
            return None, ("差异段 %d 个，非单点（match.require_single_segment=true "
                          "时退回旧行为，跳过）" % len(ops))
        _, i1, i2, j1, j2 = ops[0]
        return A[:i1] + B[j1:j2] + A[i2:], None
    return B, None


# ---------------------------------------------------------------------------
# 计划：算出这一趟要改什么（不写盘）
# ---------------------------------------------------------------------------

def _missing_diag(code, source, src, A, y0, available, duplicate=False):
    causes = [{
        "no_page": "当前正文源缺少对应页，或裁决未记录页码",
        "no_y0": "裁决未记录原行坐标",
        "y0_miss": "原坐标附近没有可用行，页面可能已重新布局或该行已被其他裁决占用",
        "text_mismatch": "原行可能已被合段、修改或删除",
    }[code]]
    if duplicate:
        causes.append("同页有多行文本完全相同，请对照整页指定行")
    current = os.path.basename(os.path.normpath(src))
    if source and os.path.basename(os.path.normpath(source)) != current:
        causes.append("当前正文源与产生裁决的 OCR 源不同（%s → %s）" % (source, current))
    candidates = []
    for _, line in available:
        text, top = line.get("t") or "", line.get("y0")
        if top is None:
            continue
        candidates.append({"y0": top, "text": text,
                           "sim": round(SequenceMatcher(None, A, text, autojunk=False).ratio(), 4),
                           "dist": abs(float(top) - float(y0)) if y0 is not None else None})
    candidates.sort(key=lambda c: (-c["sim"], c["dist"] or 0))
    return {"code": code, "causes": causes, "candidates": candidates[:3]}


def plan(doc, src, y_tol=None, require_single_segment=None):
    """返回 (items, pages)。

    items 每条：{kind, entry, page, path, old, new, reason, line}，命中带 matched_by，未命中带 diag。
      kind = "apply"   本次要改
             "already" 当前行已经等于目标（此前已应用）
             "missing" 定位不到目标行 / 原文与裁决记录的 A 不符
             "skip"    裁决本身不需要动作（A / ? / 配置要求跳过）
    pages：{页名: (路径, 页 JSON)}，只含裁决涉及、且确实存在的页。
    """
    m = doc.get("match") or {}
    if y_tol is None:
        y_tol = float(m.get("y_tol", 1.0))
    if require_single_segment is None:
        require_single_segment = bool(m.get("require_single_segment", False))

    entries = list(doc.get("decisions") or [])
    # 同一页的多条裁决按 y0 升序处理：匹配结果与裁决表里的排列顺序无关
    # （旧版按列表下标 queue[idx-1] 取条目，队列顺序一变裁决整体错位）。
    entries.sort(key=lambda x: (x.get("page") or "", x.get("y0") is None,
                                x.get("y0") or 0))

    pages, items, claimed = {}, [], {}
    source = (doc.get("source") or {}).get("a")
    pending = []
    # 先保留全页坐标和文本都吻合的行，避免漂移条目抢占另一条裁决的精确命中。
    for e in entries:
        page, y0 = e.get("page"), e.get("y0")
        path = dec.page_path(src, page) if page else None
        want, why = desired_text(e, require_single_segment)
        item = dict(kind="skip", entry=e, page=page, path=path, old="", new=want or "",
                    reason=why or "", line=None)
        items.append(item)
        if want is None:
            continue
        A = e.get("A") or ""
        if not path:
            reason = "找不到页文件 %s.json" % page if page else "裁决缺 page 字段"
            item.update(kind="missing", reason=reason,
                        diag=_missing_diag("no_page", source, src, A, y0, []))
            continue
        if page not in pages:
            pages[page] = (path, pagedoc.read(path))
        lines = pages[page][1].get("lines") or []
        used = claimed.setdefault(page, set())
        if y0 is None:
            item["reason"] = "裁决没有 y0（%s）" % (e.get("note") or "未定位")
            pending.append((item, "no_y0", None))
            continue
        # 人工重绑只认可点选时的整行，不把相似度当作命中依据。
        expected = e.get("bound_text", A)
        idx, line, dist = _nearest_line(lines, float(y0), y_tol, used,
                                        expect_a=expected, expect_want=want)
        if line is None:
            item["reason"] = "页内 y0±%g 范围内没有可用行（最近差 %.1f）" % (y_tol, dist)
            pending.append((item, "y0_miss", None))
            continue
        cur = line.get("t") or ""
        item.update(line=line, old=cur)
        if cur == want:
            item.update(kind="already", reason="当前行已是目标文本")
        elif cur == expected:
            item.update(kind="apply", reason="人工重新指定行" if expected != A else "")
        else:
            item["reason"] = "原文与裁决记录的 A 不一致，且不等于目标"
            pending.append((item, "text_mismatch", idx))
            continue
        used.add(idx)
        item["matched_by"] = "y0"

    for item, code, original_idx in pending:
        e, page, want = item["entry"], item["page"], item["new"]
        A, y0 = e.get("A") or "", e.get("y0")
        used = claimed[page]
        available = [(i, line) for i, line in enumerate(pages[page][1].get("lines") or [])
                     if i not in used]
        targets = [(i, line) for i, line in available if line.get("t") == want]
        originals = [(i, line) for i, line in available if A and line.get("t") == A]
        if code == "no_y0":
            item.update(kind="missing", diag=_missing_diag(
                code, source, src, A, y0, available, len(originals) > 1))
            continue
        # 文本回退的判据（这段的顺序就是语义，改之前先读完）：
        #   A 侧（原文唯一）与 B 侧（目标唯一）**同时**命中时不能无条件偏向任何一边：
        #     · 上一版先判 already，于是「页面上别处恰好已有目标文本」时，真正该改的行
        #       一个字节不动、writeback 还记 applied —— 报告 M1 的原 bug；
        #     · 只把顺序倒过来又造出反向错：原行**已应用过**、页上还留着另一处 A 原文、
        #       裁决坐标又漂移超容差时，会 apply 到那处残留原文行上（实测页
        #       [(50,"原文"),(200,"目标")] + 裁决 y0=202 会去改第 50 行）。
        #   裁决里记的 y0 是「当初那一行在页上的位置」，它正好能分辨这两种情形：
        #   离 y0 更近的那一侧，就是当初真正命中的那一行。
        def _gap(pair):
            try:
                return abs(float(pair[1].get("y0")) - float(y0))
            except (TypeError, ValueError):
                return float("inf")

        if len(originals) == 1 and len(targets) == 1 and want != A:
            do_, dt_ = _gap(originals[0]), _gap(targets[0])
            if do_ == dt_:                 # 等距：分不清是哪一行，宁可判 missing 交给人
                pick_already = None
            else:
                pick_already = dt_ < do_
        elif len(targets) == 1 and not originals:
            pick_already = True            # 只有目标文本：这一条此前已应用过
        elif len(originals) == 1:
            pick_already = False           # 只有原文文本：按原文定位
        else:
            pick_already = None            # 两侧都没有或都不唯一

        if pick_already:
            idx, line = targets[0]
            item.update(kind="already", reason="同页唯一目标行已是目标文本")
        elif pick_already is False and "bound_text" not in e:
            idx, line = originals[0]
            note_extra = "（同页另有目标文本，按唯一原文定位）" if targets else ""
            item.update(kind="apply", reason="坐标偏移，按同页唯一原文自动定位（y0 %.1f→%.1f）%s"
                        % (float(y0), line["y0"], note_extra))
        elif (not targets and not A and e["verdict"] == "C" and "bound_text" not in e
              and original_idx is not None and original_idx not in used):
            # 表格导入的人工整行覆盖只有 y0 和 replacement，没有原文。
            used.add(original_idx)
            item.update(kind="apply", matched_by="y0", reason="verdict=C 且无 A（人工整行覆盖）")
            continue
        else:
            item.update(kind="missing", diag=_missing_diag(
                code, source, src, A, y0, available, len(targets) > 1 or len(originals) > 1))
            continue
        used.add(idx)
        item.update(matched_by="text", line=line, old=line["t"])
    return items, pages


def _nearest_line(lines, y0, tol, claimed, expect_a="", expect_want=""):
    """在页内按 y0 找最近的一行（未被占用）。同 y0 多框时优先文本匹配。返回 (下标, 行, 距离)。"""
    best = (None, None, None)
    best_rank = None
    has_expect = bool(expect_a or expect_want)
    for i, L in enumerate(lines):
        if i in claimed:
            continue
        try:
            d = abs(float(L.get("y0", 0)) - y0)
        except (TypeError, ValueError):
            continue
        if d > tol:
            continue
        if has_expect:
            t = L.get("t") or ""
            txt_miss = 0 if (t == expect_a or t == expect_want) else 1
            rank = (txt_miss, round(d, 4))
        else:
            rank = (0, d)
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best = (i, L, d)
    if best[1] is None:
        # 一个都没命中时也要给出"最近差多少"，方便人判断是页对错了还是 y0 漂了
        near = None
        for L in lines:
            try:
                d = abs(float(L.get("y0", 0)) - y0)
            except (TypeError, ValueError):
                continue
            near = d if near is None else min(near, d)
        return None, None, (near if near is not None else 0.0)
    return best


# ---------------------------------------------------------------------------
# 落盘
# ---------------------------------------------------------------------------

def backup_dir_for(src, decisions_path, backup_dir=None):
    """一次运行一个时间戳目录：<src>/.bak/<timestamp>-<decisions 文件名>/。

    旧版是 p-xxx.json.bak、且只在第一次创建——第二次运行不刷新，回滚拿到的是
    最老的一份，等于没有备份。时间戳目录保证每次运行的"改动前快照"都在。
    """
    if backup_dir:
        root = backup_dir
    else:
        # 备份不能落在被备份的目录内部（IO-CONVENTIONS §2 O10 / §9.5）：
        # 旧路径 <src>/.bak/ 是数据目录的子目录，只看顶层的统计看不见它，
        # 而 prune 删掉整个 ocr_merged 时会连备份一起删（实测过）。
        # 统一落到 <work>/.backup/<src名>/：数据目录里只剩页文件，备份活过一次 prune。
        s = os.path.abspath(src.rstrip("/\\"))
        root = os.path.join(os.path.dirname(s), ".backup", os.path.basename(s))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = os.path.basename(decisions_path) or "decisions.json"
    return os.path.join(root, "%s-%s" % (stamp, name))


def apply_items(items, pages, src, backup_dir=None, no_backup=False,
                decisions_path=""):
    """把 plan 出来的 apply 项真正写进页文件，返回 (改动页数, 备份目录)。"""
    by_page = {}
    for it in items:
        if it["kind"] == "apply":
            by_page.setdefault(it["page"], []).append(it)
    if not by_page:
        return 0, None

    bak = None
    if not no_backup:
        bak = backup_dir_for(src, decisions_path, backup_dir)
        os.makedirs(bak, exist_ok=True)

    for page, its in by_page.items():
        path, pd = pages[page]
        for it in its:
            it["line"]["t"] = it["new"]
        if bak:
            # 只备份「本次真正要改的页」（旧版给所有改动页各留一个 .bak，且只留第一次的）
            shutil.copy2(path, os.path.join(bak, os.path.basename(path)))
        jsonio.write(path, pd)          # 走 jsonio：先 .tmp 再 replace，不留半个文件
    return len(by_page), bak


def writeback(doc, items, decisions_path):
    """把本次结果回写到 decisions.json 的 status（pending/applied/missing）。

    这是"可观测"的一半：光凭文本比对已经能幂等，status 只是让人一眼看出
    "这条到底落没落地"。dry-run 不写，避免干跑也改文件。

    ## 以**磁盘**为准，不用内存里那份 `doc`

    回填是长动作（改页 JSON → 备份 → 落盘），期间 agent/人可能已经提交了新裁决。
    `doc` 是回填**开始时**读进内存的快照，拿它整份写回等于把这段时间里别人的改动
    静默丢掉——而丢掉的恰是最不可重建的产物。
    所以锁内**重新读一次磁盘**，只把本次的 `status` 更新叠加上去；
    读不出来（文件被删/坏掉）才退回调用方传进来的 `doc`（总比什么都不写强，
    且下一轮 `status` 会如实报"裁决表读不出来"）。
    `doc` 参数保留是为了这个退路与向后兼容，**不是**写入的基准。
    """
    updated = {}
    for it in items:
        e0 = it["entry"]
        has_snap = "verdict" in e0
        if it["kind"] in ("apply", "already"):
            updated[e0["key"]] = ("applied", has_snap, e0.get("verdict"), e0.get("replacement"))
        elif it["kind"] == "missing":
            updated[e0["key"]] = ("missing", has_snap, e0.get("verdict"), e0.get("replacement"))
    with dec.locked(decisions_path):
        disk = None
        if os.path.exists(decisions_path):
            try:
                disk = dec.read(decisions_path)
            except (ValueError, OSError):
                disk = None
        target = disk if isinstance(disk, dict) else doc
        for e in target.get("decisions") or []:
            if dec.is_invalid(e):
                continue
            k = e.get("key")
            if k in updated:
                new_st, has_snap, snap_v, snap_r = updated[k]
                if not has_snap or (e.get("verdict") == snap_v and e.get("replacement") == snap_r):
                    e["status"] = new_st
            elif e.get("verdict") in ("A", "?"):
                e["status"] = e.get("status") or "pending"
        dec.write(decisions_path, target)


# ---------------------------------------------------------------------------
# 迁移：旧硬编码表 -> decisions.json
# ---------------------------------------------------------------------------

def load_legacy_table(path):
    """读旧裁决表数据文件，返回 (legacy, needs_human) 两个字典（键为 int 序号）。

    文件格式（JSON）：
        {"decisions": {"1": ["B", null, "说明"], ...},
         "needs_human": {"4": ["L3", "说明"], ...}}

    这个文件是给"--legacy-table"用的可选输入：换一本书要迁旧表时，把旧表丢成数据文件
    再跑 --export-legacy，就不用为了迁移去改源码（改源码也没法 diff 出"这次改了哪条裁决"）。
    默认不读它——没有这个文件时走模块里的 LEGACY_DECISIONS / LEGACY_NEEDS_HUMAN。
    """
    raw = jsonio.read(path)
    decisions = {}
    for k, v in (raw.get("decisions") or {}).items():
        repl = v[1] if len(v) > 1 else None
        decisions[int(k)] = (v[0], repl, v[2] if len(v) > 2 else "")
    needs_human = {}
    for k, v in (raw.get("needs_human") or {}).items():
        needs_human[int(k)] = (v[0], v[1] if len(v) > 1 else "")
    return decisions, needs_human


def legacy_table(work, table_path=""):
    """取旧裁决表：显式给了 --legacy-table 就只认文件，否则用模块常量。

    默认走常量是有意的：旧工作目录里往往没有单独的迁移数据文件，而 --export-legacy
    是一次性自救通道，不能因为缺一个文件就跑不起来（部署时那个文件根本不存在）。
    给了文件却读不到则明确报错，不静默退回常量——否则"我明明改了这个文件"会白改。
    """
    if table_path:
        p = table_path if os.path.isabs(table_path) else os.path.join(work, table_path)
        if not os.path.exists(p):
            raise SystemExit("找不到旧裁决表数据文件 %s（--legacy-table 指定路径不存在）" % p)
        return load_legacy_table(p)
    return dict(LEGACY_DECISIONS), dict(LEGACY_NEEDS_HUMAN)


def legacy_to_decisions(queue, legacy, needs_human=None):
    """旧 DECISIONS + NEEDS_HUMAN + review_queue -> decisions 文档。

    `legacy` 是 {序号: (verdict, replacement, 说明)}，序号从 1 开始、对应 review_queue 的
    下标（这正是旧版的寻址方式，也是它一旦队列重排就整体错位的原因，所以导出后一律
    换成 page@y0 主键）。`needs_human` 是 {序号: (level, 说明)}，给 L3 条目。

    `legacy` 由 legacy_table() 提供：默认取模块内置的 LEGACY_DECISIONS（就那 20 条），
    也可以用 --legacy-table 换成数据文件。日常回填完全不经过这里——只有 --export-legacy
    会调它，历史上那 20 条正是这样迁进 out/decisions.json 的（逐条核对过 verdict/A/B 等价）。
    """
    out = []
    for idx in sorted(legacy):
        verdict, repl, comment = legacy[idx]
        if idx - 1 >= len(queue):
            raise SystemExit("review_queue.json 只有 %d 条，裁决 #%d 越界" % (len(queue), idx))
        c = queue[idx - 1]
        note = comment
        level = "L1"
        if idx in needs_human:
            level, extra = needs_human[idx]
            note = (note + "；" if note else "") + extra
        out.append(dec.make_decision(
            c.get("page"), c.get("y0"), A=c.get("A") or "", B=c.get("B") or "",
            verdict=verdict, replacement=repl, level=level, note=note))
    doc = dec.merge(out)
    doc["source"]["queue_from"] = "queue"
    doc["match"]["require_single_segment"] = False
    return doc


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(
        description="按 decisions.json 回填 OCR 行文本（默认 dry-run，不动文件）")
    ap.add_argument("--work", default=".", help="工作目录（默认当前目录）")
    ap.add_argument("--decisions", default="",
                    help="裁决表路径（默认 <work>/out/decisions.json）")
    ap.add_argument("--src", default=DEFAULT_SRC,
                    help="回填目标 OCR 目录，相对 --work（默认 %s）" % DEFAULT_SRC)
    ap.add_argument("--apply", action="store_true",
                    help="真正写盘；不加此参数一律 dry-run（只打印将要做出的修改）")
    ap.add_argument("--dry-run", action="store_true",
                    help="兼容旧参数：等同于不加 --apply（默认已是 dry-run）")
    ap.add_argument("--backup-dir", default="",
                    help="备份根目录（默认 <src>/.bak）")
    ap.add_argument("--no-backup", action="store_true", help="不生成备份（危险）")
    ap.add_argument("--queue", default="",
                    help="[弃用] 旧 review_queue.json 路径；给定时按 from_queue 转换后使用")
    ap.add_argument("--require-single-segment", action="store_true",
                    help="退回旧行为：只替换单一差异段，多差异段条目跳过")
    ap.add_argument("--y-tol", type=float, default=None,
                    help="按 y0 匹配行的容差（默认取裁决表 match.y_tol，缺省 1.0）")
    ap.add_argument("--export-legacy", nargs="?", const="", default=None,
                    metavar="PATH",
                    help="迁移：把旧裁决表导出成 decisions.json（PATH 省略时写 "
                         "<work>/out/decisions.json）")
    ap.add_argument("--legacy-table", default="",
                    help="[仅 --export-legacy] 旧裁决表数据文件；不给就用脚本内置的旧表")
    a = ap.parse_args(argv)

    work = os.path.abspath(a.work)
    # --src 是"OCR 子目录名"，实际位置由布局决定（tiered 在 work/ 下，flat 在根下）。
    # 直接 os.path.join(work, a.src) 对分层布局是错的：会拼成 <run>/ocr_layout，
    # 而它在 <run>/work/ocr_layout —— 表现为"找不到 OCR 目录"、退出码 1，
    # 而 WebUI 那边只看到"作业失败"（实测踩了这一下）。
    src = a.src if os.path.isabs(a.src) else os.path.join(paths.work_dir(work), a.src)
    # 裁决表位置也由布局决定：tiered 在 review/decisions.json，flat 在 out/decisions.json。
    # 写死 out/ 会让分层布局的书"找不到裁决表"——而这正是全项目唯一不可重建的产物。
    decisions_path = a.decisions or paths.decisions_path(work)

    # ---- 迁移分支 ----
    if a.export_legacy is not None:
        dst = a.export_legacy or decisions_path
        qpath = a.queue or os.path.join(work, "out", "review_queue.json")
        if not os.path.exists(qpath):
            raise SystemExit("找不到旧队列 %s（它本是 out/disagree.json 的人工筛选子集，"
                             "见 decisions.py 的 from_queue/from_disagree）" % qpath)
        legacy, needs_human = legacy_table(work, a.legacy_table)
        queue = jsonio.read(qpath)
        doc = legacy_to_decisions(queue, legacy, needs_human)
        dec.write(dst, doc)
        n = dec.counts(doc)
        print("已导出旧裁决 -> %s（%d 条：%s）" % (dst, len(doc["decisions"]), n))
        print("核对无误后，裁决只以 decisions.json 为准（内置旧表仅供本迁移通道使用）。")
        return 0

    if not os.path.isdir(src):
        raise SystemExit("找不到 OCR 目录: %s（--src 相对 --work=%s）" % (src, work))

    # ---- 读裁决表 ----
    if a.queue:
        print("警告：--queue 已弃用（旧队列没有稳定主键，顺序一变裁决整体错位）。",
              "建议：bookflow.py decisions --work <work> --from queue 先生成 decisions.json，",
              "再对本脚本用 --decisions。本次按 from_queue 临时转换。", file=sys.stderr)
        doc = dec.from_queue(jsonio.read(a.queue))
    elif os.path.exists(decisions_path):
        doc = dec.read(decisions_path)
    else:
        raise SystemExit("找不到裁决表 %s。" % decisions_path
                         + "生成方式：bookflow.py decisions --work <work> --from disagree|audit|queue")
    probs = dec.validate(doc)
    if probs:
        raise SystemExit("裁决表不合法（宁可报错也不误改）：\n  " + "\n  ".join(probs[:20]))

    dry_run = not a.apply or a.dry_run
    items, pages = plan(doc, src, y_tol=a.y_tol,
                        require_single_segment=True if a.require_single_segment else None)

    # ---- 打印计划 ----
    for it in items:
        if it["kind"] == "apply":
            print("  %-12s %-28s -> %s" % (it["page"], (it["old"] or "")[:26],
                                           (it["new"] or "")[:34]))
    n_apply = sum(1 for it in items if it["kind"] == "apply")
    n_already = sum(1 for it in items if it["kind"] == "already")
    n_missing = sum(1 for it in items if it["kind"] == "missing")
    n_skip = sum(1 for it in items if it["kind"] == "skip")

    applied = 0
    bak = None
    if not dry_run:
        _, bak = apply_items(items, pages, src,
                             backup_dir=a.backup_dir or None,
                             no_backup=a.no_backup,
                             decisions_path=decisions_path)
        applied = n_apply
        writeback(doc, items, decisions_path)

    if bak:
        print("备份 -> %s（只含本次改动的页）" % bak)
    elif dry_run and n_apply:
        print("（dry-run，未写盘；加 --apply 才会改文件并备份）")

    for it in items:
        if it["kind"] == "missing":
            e = it["entry"]
            print("未定位 %-28s %s" % (e.get("key", "?"), it["reason"]))
            if dry_run and it["diag"]["candidates"]:
                first = it["diag"]["candidates"][0]
                print("  候选行 y0=%s：%s" % (first["y0"], first["text"]))
    skipped = [(it["entry"], it["reason"]) for it in items if it["kind"] == "skip"]
    if skipped:
        print("跳过 %d 条：" % len(skipped))
        for e, why in skipped[:20]:
            print("  %-28s %s" % (e.get("key", "?"), why))

    print("%s %d 处；本次落盘 %d 处；此前已应用 %d 处；未定位 %d 处；跳过 %d 处"
          % ("将应用" if dry_run else "已应用", n_apply, applied, n_already,
             n_missing, n_skip))
    # 机器可读：CI / 测试按这行取数，别去解析上面那句中文
    print('SUMMARY {"will_apply": %d, "applied": %d, "already_applied": %d, '
          '"missing": %d, "skipped": %d, "dry_run": %s}'
          % (n_apply, applied, n_already, n_missing, n_skip,
             "true" if dry_run else "false"))
    return 0


if __name__ == "__main__":
    stdio.utf8_stdio()
    sys.exit(main())
