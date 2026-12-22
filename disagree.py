"""bookflow.disagree — 两版 OCR 交叉比对，产出"两模型不一致"的候选点。

两个独立模型很少在同一位置犯同一个错，所以**分歧点 ≈ 候选错误点**。
这是目前召回率最高的通道。

产出三态：
  A    词表倾向 A 对
  B    词表倾向 B 对
  ?    词表无法判定 → 交多模态模型看图裁决

用法：
  python disagree.py --a ocr_fix --b ocr_alt --out out/disagree.json
"""
import os, glob, sys, argparse, re
from difflib import SequenceMatcher
import stdio

# 标点/符号差异不是错字，直接剔除（第二版模型偏好半角标点，这类分歧有 150+ 处）
PUNCT = re.compile(r"[，。、；：！？“”‘’（）《》〈〉—…·,.!?;:()\"']")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit import load_dict, DICT_PATH
import jsonio
import pagedoc
from bookflow_lib.textlayer_ops import _CJK

WORD_MIN = 200          # 判定"是常用词"的词频门槛
RATIO = 3.0             # 两侧词频差多少倍才算分出胜负
CTX = 2                 # 差异点左右各取几字做窗口

# 一行里有多处差异被聚合成**一条整行覆盖**时，往 note 里打的标记。
# 用处是让下游快采（decisions_core.accept_confident）认得出来并拒绝自动采用：
# 整行覆盖会把该行每一段都改掉，而各段结论可能不一致，自动采用等于写进错字。
# 这个字面量被 decisions_core.collab 引用（它可以 import disagree，反之不行）
# 会在两侧各写一份；改这里必须同步 decisions_core/collab.py 的同名常量。
MERGED_SEGMENT_TAG = "多段差异合并"


# 与 layout.py 同口径（全角标点算 0.55 而非 1.0）。分歧过滤用 elen 的
# max_diff 闸门，口径不一会让「……」「①②③」这类标点密集行被误判为长度差超限。
from layout import elen  # noqa: E402


def best_word(s, lo, hi, dic):
    """s 中跨过 [lo,hi) 这段差异的所有 2/3-gram 里，最像个真词的那个的词频。

    注意不能数"有几个词"——词表收录了常见错写（「自已」263、「异已」3），
    所以要比**词频强弱**：自己 90933 对 自已 263，胜负一目了然。
    """
    best = 0
    for n in (2, 3):
        for k in range(lo - n + 1, hi):
            if k < 0 or k + n > len(s):
                continue
            if k + n <= lo or k >= hi:      # 不与差异段相交的窗口不算
                continue
            f = dic.get(s[k:k + n], 0)
            if f > best:
                best = f
    return best


def is_punct_only(ta, tb):
    """两行的差异是否只发生在标点/符号上。"""
    sm = SequenceMatcher(None, ta, tb, autojunk=False)
    diffs = [(ta[i1:i2], tb[j1:j2]) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]
    if not diffs:
        return True
    for x, y in diffs:
        if x and not all(PUNCT.match(c) for c in x):
            return False
        if y and not all(PUNCT.match(c) for c in y):
            return False
    return True


def _judge_segment(ta, tb, i1, i2, j1, j2, dic):
    ha = best_word(ta, i1, i2, dic)
    hb = best_word(tb, j1, j2, dic)
    if ha >= RATIO * max(hb, 1) and ha >= WORD_MIN:
        verdict = "A"
    elif hb >= RATIO * max(ha, 1) and hb >= WORD_MIN:
        verdict = "B"
    else:
        verdict = "?"
    info = ("A「%s」最强词频 %d / B「%s」最强词频 %d"
            % (ta[i1:i2], ha, tb[j1:j2], hb))
    return verdict, info


def judge(ta, tb, dic):
    sm = SequenceMatcher(None, ta, tb, autojunk=False)
    best = None
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        if (i2 - i1) > 3 or (j2 - j1) > 3:
            continue
        verdict, info = _judge_segment(ta, tb, i1, i2, j1, j2, dic)
        if best is None or verdict != "?":
            best = (verdict, info)
        if verdict != "?":
            break
    return best or ("?", "无法定位差异")


def source_identity(files, names):
    """从页级 JSON 的 producer/engine 里读出这一侧的「是谁读的」。

    ## 为什么必须逐页统计，不能只抽样前几页

    上一版只读 `names[:8]`，理由是「同一目录里的页来自同一次运行，producer 一致」。
    这个前提是**错的**，而且错得很难发现：`ocr_text` 正是个混血目录——正文来自
    PDF 文字层（pdftotext），没有文字层的那几页由 `ensure_textlayer_coverage`
    拿 OCR 结果补齐（rapidocr-repair）。实测 `runs/lacan` 的 `ocr_text` 是
    286 页 pdftotext + 24 页 rapidocr-repair，而排序后的前 8 页里恰好有 5 页是补齐页，
    于是日志把 A 侧印成「rapidocr-repair 3.10.0（抽样 8 页）」——**A 侧的身份被说反了**，
    而这正是本函数 docstring 下游那段说的「拿 PDF 文字层冒充独立 OCR」事故的镜像版本。

    成本不是理由：310 页全量读一遍 0.05 秒，六个目录热缓存下合计 0.29 秒。
    用抽样换这几十毫秒，换来一个只在特定前几页构成下才暴露的假身份，不划算。

    返回的 `producers` 是**全书真实构成**（描述 -> 页数），不再是抽样计数。
    """
    prods, engines = {}, {}
    for name in names:
        try:
            doc = pagedoc.read(files[name])
        except (ValueError, OSError):
            continue
        p = doc.get("producer") or {}
        key = "%s %s" % (p.get("name") or "未知", p.get("version") or "")
        prods[key.strip()] = prods.get(key.strip(), 0) + 1
        e = doc.get("engine") or {}
        if e:
            ek = __import__("json").dumps(
                {k: e.get(k) for k in ("name", "version", "lang", "psm")
                 if e.get(k) is not None}, sort_keys=True)
            engines[ek] = engines.get(ek, 0) + 1
    return {"producers": prods, "engines": engines, "sampled": len(names)}


def describe_identity(ident):
    """一行话描述一侧的来源。

    `producers` 多于一种时**必须全报**，不能只印最多的那个：混血目录只报多数派，
    等于把少数派那部分页的来源藏起来，而「哪几页不是文字层」恰恰是判读者要的信息。
    """
    if not ident["producers"]:
        return "读不到 producer（老格式页级 JSON）"
    ordered = sorted(ident["producers"].items(), key=lambda kv: -kv[1])
    total = sum(ident["producers"].values())
    if len(ordered) == 1:
        main = ordered[0][0]
    else:
        main = " + ".join("%s（%d 页）" % (k, v) for k, v in ordered)
    extra = ""
    if ident["engines"]:
        extra = "，参数 %s" % sorted(ident["engines"], key=lambda k: -ident["engines"][k])[0]
    return "%s%s（共 %d 页）" % (main, extra, total)


def warn_if_not_two_engines(eng_a, eng_b):
    """两侧来自**同一个引擎**时告警（不拦，因为参数不同的同引擎重跑有时也想要）。

    为什么不拦：`disagree.judge` 的词表判据在「同引擎两次运行」上仍能发现不稳定输出；
    但这类分歧的召回上限远低于跨引擎比对，人需要知道自己看的是哪一种。
    """
    na = {k.split(" ")[0] for k in eng_a["producers"]}
    nb = {k.split(" ")[0] for k in eng_b["producers"]}
    if not na or not nb:
        return
    if na == nb:
        print("  " + "!" * 68)
        print("  两侧是**同一个引擎**（%s）：分歧只反映参数/随机性差异，" % "、".join(na))
        print("  不是「两个独立实现犯不同的错」。交叉比对的召回会明显偏低。")
        print("  真要做双引擎比对，第二侧应该换一个实现（如 tesseract：run_ocr2.py）。")
        print("  " + "!" * 68)

def _align_lines_by_y(la, lb):
    """按几何 y 坐标对齐两版行列表，返回配对列表 [(A, B), ...]。

    第一阶段：垂直 IoU >= 0.45 或中心 y 距离 <= 0.45 * line_height（并过滤双栏左右错配）
    按最优得分一对一配对；
    第二阶段：未配对的余量行退回 SequenceMatcher 文本序列对齐。
    """
    if not la or not lb:
        return []
    cands = []
    for i, A in enumerate(la):
        ay0, ay1 = A.get("y0"), A.get("y1")
        if ay0 is None or ay1 is None or float(ay1) <= float(ay0):
            continue
        ha = float(ay1) - float(ay0)
        ca = 0.5 * (float(ay0) + float(ay1))
        ax0, ax1 = A.get("x0"), A.get("x1")
        has_ax = ax0 is not None and ax1 is not None and float(ax1) > float(ax0)
        for j, B in enumerate(lb):
            by0, by1 = B.get("y0"), B.get("y1")
            if by0 is None or by1 is None or float(by1) <= float(by0):
                continue
            hb = float(by1) - float(by0)
            cb = 0.5 * (float(by0) + float(by1))
            lh = 0.5 * (ha + hb)
            inter = max(0.0, min(float(ay1), float(by1)) - max(float(ay0), float(by0)))
            union = max(float(ay1), float(by1)) - min(float(ay0), float(by0))
            v_iou = (inter / union) if union > 0 else 0.0
            cdist = abs(ca - cb)
            if v_iou < 0.45 and cdist > 0.45 * lh:
                continue
            x_iou = 0.0
            bx0, bx1 = B.get("x0"), B.get("x1")
            if has_ax and bx0 is not None and bx1 is not None and float(bx1) > float(bx0):
                x_inter = max(0.0, min(float(ax1), float(bx1)) - max(float(ax0), float(bx0)))
                x_union = max(float(ax1), float(bx1)) - min(float(ax0), float(bx0))
                x_iou = (x_inter / x_union) if x_union > 0 else 0.0
                x_gap = max(0.0, max(float(ax0), float(bx0)) - min(float(ax1), float(bx1)))
                if x_inter <= 0.0 and x_gap > 2.0 * lh:
                    continue
            score = v_iou + 0.5 * x_iou - (cdist / max(lh, 1.0))
            cands.append((score, v_iou, -cdist, -i, -j, i, j))

    cands.sort(reverse=True)
    used_a, used_b = set(), set()
    pairs = []
    for _sc, _viou, _ncd, _ni, _nj, i, j in cands:
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        pairs.append((i, la[i], lb[j]))

    rem_ai = [i for i in range(len(la)) if i not in used_a]
    rem_bi = [j for j in range(len(lb)) if j not in used_b]
    if rem_ai and rem_bi:
        ta = [la[i]["t"] for i in rem_ai]
        tb = [lb[j]["t"] for j in rem_bi]
        sm = SequenceMatcher(None, ta, tb, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag in ("equal", "replace"):
                for k in range(min(i2 - i1, j2 - j1)):
                    ai = rem_ai[i1 + k]
                    bi = rem_bi[j1 + k]
                    pairs.append((ai, la[ai], lb[bi]))

    pairs.sort(key=lambda x: x[0])
    return [(A, B) for _idx, A, B in pairs]


TERM_RE = re.compile(
    r"[A-Za-z\u00C0-\u024F\u0370-\u03FF\u1F00-\u1FFF]"
    r"[A-Za-z0-9\u00C0-\u024F\u0370-\u03FF\u1F00-\u1FFF'’\-]*"
)


def _han_page(lines):
    chars, positions = [], []
    for idx, line in enumerate(lines):
        for m in _CJK.finditer(line["t"]):
            chars.append(m.group())
            positions.append((idx, m.start()))
    return "".join(chars), positions


def _term_page(lines):
    """提取整页长度 >= 2 的非中文学术词元及其 (行号, 起始偏移, 结束偏移)。"""
    words, positions = [], []
    for idx, line in enumerate(lines):
        for m in TERM_RE.finditer(line.get("t") or ""):
            w = m.group()
            if len(w) < 2:
                continue
            words.append(w)
            positions.append((idx, m.start(), m.end()))
    return words, positions


def _apply_span_replacements(text, spans):
    """按非重叠 span 字典 {(start, end): repl} 重建整行（兼容单字汉字与多字符外文词）。"""
    if not spans:
        return text
    ordered = sorted(spans.items(), key=lambda kv: (kv[0][0], kv[0][1]))
    out = []
    pos = 0
    for (s, e), repl in ordered:
        if s < pos:
            continue
        out.append(text[pos:s])
        out.append(repl)
        pos = e
    out.append(text[pos:])
    return "".join(out)


def _page_candidates(la, lb, dic, stats=None):
    """按整页汉字 + 外文学术术语对齐，同一 A 行多个替换聚合成单条整行覆盖。"""
    ha, pos_a = _han_page(la)
    hb, pos_b = _han_page(lb)
    by_row = {}
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, ha, hb, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert":
            if stats is not None:
                stats["skipped_insert"] = stats.get("skipped_insert", 0) + 1
            continue
        if tag == "delete":
            if stats is not None:
                stats["skipped_delete"] = stats.get("skipped_delete", 0) + 1
            continue
        if not (1 <= i2 - i1 <= 3 and 1 <= j2 - j1 <= 3):
            if stats is not None:
                stats["skipped_long_replace"] = stats.get("skipped_long_replace", 0) + 1
            continue
        verdict, why = _judge_segment(ha, hb, i1, i2, j1, j2, dic)
        # 同一差异跨 A 行时按行落点，同一行多处差异再按 A 行 idx 聚合。
        s_b = lb[pos_b[j1][0]].get("s")
        for k, (idx, offset) in enumerate(pos_a[i1:i2]):
            end = j2 if i1 + k + 1 == i2 else j1 + k + 1
            row = by_row.setdefault(idx, {"spans": {}, "verdicts": [], "whys": [], "sB": s_b})
            row["spans"][(offset, offset + 1)] = hb[j1 + k:min(end, j2)]
            row["verdicts"].append(verdict)
            if why and why not in row["whys"]:
                row["whys"].append(why)

    # 非中文学术术语对齐通道：检出拉丁/变音符/希腊词拼写与断词差异（不跨越中间汉字）
    wa, wpos_a = _term_page(la)
    wb, wpos_b = _term_page(lb)
    if wa and wb and wa != wb:
        for tag, i1, i2, j1, j2 in SequenceMatcher(None, wa, wb, autojunk=False).get_opcodes():
            if tag != "replace":
                continue
            if i2 - i1 > 4 or j2 - j1 > 4:
                continue
            ai, bj = i1, j1
            pairs_t = []
            while ai < i2 and bj < j2:
                # 优先检查 2 词合并（A 拆分、B 粘连）
                if ai + 1 < i2 and wpos_a[ai][0] == wpos_a[ai + 1][0]:
                    between_a = (la[wpos_a[ai][0]].get("t") or "")[wpos_a[ai][2]:wpos_a[ai + 1][1]]
                    if re.fullmatch(r"[\s\-‐‑–—]*", between_a):
                        joined_a = wa[ai] + wa[ai + 1]
                        sim_21 = SequenceMatcher(None, joined_a, wb[bj], autojunk=False).ratio()
                        sim_11 = SequenceMatcher(None, wa[ai], wb[bj], autojunk=False).ratio()
                        if sim_21 >= 0.85 and sim_21 > sim_11 + 0.1:
                            pairs_t.append((ai, ai + 2, bj, bj + 1))
                            ai += 2
                            bj += 1
                            continue
                # 优先检查 2 词拆分（A 粘连、B 拆分）
                if bj + 1 < j2 and wpos_b[bj][0] == wpos_b[bj + 1][0]:
                    between_b = (lb[wpos_b[bj][0]].get("t") or "")[wpos_b[bj][2]:wpos_b[bj + 1][1]]
                    if re.fullmatch(r"[\s\-‐‑–—]*", between_b):
                        joined_b = wb[bj] + wb[bj + 1]
                        sim_12 = SequenceMatcher(None, wa[ai], joined_b, autojunk=False).ratio()
                        sim_11 = SequenceMatcher(None, wa[ai], wb[bj], autojunk=False).ratio()
                        if sim_12 >= 0.85 and sim_12 > sim_11 + 0.1:
                            pairs_t.append((ai, ai + 1, bj, bj + 2))
                            ai += 1
                            bj += 2
                            continue
                # 一对一词级替换
                pairs_t.append((ai, ai + 1, bj, bj + 1))
                ai += 1
                bj += 1

            for pa1, pa2, pb1, pb2 in pairs_t:
                sa = " ".join(wa[pa1:pa2])
                sb = " ".join(wb[pb1:pb2])
                if sa == sb:
                    continue
                s_b = lb[wpos_b[pb1][0]].get("s")
                first_idx, first_s, first_e = wpos_a[pa1]
                last_idx, _last_s, last_e = wpos_a[pa2 - 1]
                end_pos = last_e if first_idx == last_idx else first_e
                why = "外文/学术术语分歧：A「%s」 / B「%s」" % (sa, sb)
                row = by_row.setdefault(first_idx, {"spans": {}, "verdicts": [], "whys": [], "sB": s_b})
                if not any(not (end_pos <= os_ or first_s >= oe_) for (os_, oe_) in row["spans"]):
                    row["spans"][(first_s, end_pos)] = sb
                    row["verdicts"].append("?")
                    if why not in row["whys"]:
                        row["whys"].append(why)

    for idx in sorted(by_row):
        row = by_row[idx]
        line = la[idx]
        text = _apply_span_replacements(line["t"], row["spans"])
        if text == line["t"]:
            continue
        uniq_v = set(row["verdicts"])
        verdict = next(iter(uniq_v)) if len(uniq_v) == 1 and uniq_v <= {"A", "B"} else "?"
        why = "；".join(row["whys"])
        # 一行里有多处差异时，聚合出来的整行覆盖把**每一段**都改掉了。
        # 若各段结论一致（全判 A 或全判 B），整行覆盖是安全的，无需额外标记。
        # 若结论不一致或某段本身判不出，整行覆盖必然把其中一段改错——上面已降 "?"，
        # 但光降 "?" 不够：decisions_core 的快采只从 note 里取**第一对**词频，会把
        # 这种混合行重新判成 A 或 B 然后整行覆盖，等于绕过这里的降级。
        # 所以必须把「本行是合并出来的且结论不可靠」写进 note，让快采看得见并拒绝。
        if len(row["verdicts"]) > 1 and verdict == "?":
            why += "；%s【多段差异已合并为整行覆盖，各段结论不一致，禁止快采自动采用】" \
                   % MERGED_SEGMENT_TAG
        yield line, {"t": text, "s": row["sB"]}, verdict, why


def _line_candidates(la, lb, dic, max_diff):
    for A, B in _align_lines_by_y(la, lb):
        if A["t"] == B["t"]:
            continue
        if abs(elen(A["t"]) - elen(B["t"])) > max_diff:
            continue
        if is_punct_only(A["t"], B["t"]):
            continue
        verdict, why = judge(A["t"], B["t"], dic)
        yield A, B, verdict, why


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", default="ocr_fix", help="主用版本（通常是小模型）")
    ap.add_argument("--b", default="ocr_alt", help="第二意见版本")
    ap.add_argument("--out", default="out/disagree.json")
    ap.add_argument("--txt", default="out/disagree.txt")
    ap.add_argument("--max-diff", type=int, default=3, help="允许的字数差")
    ap.add_argument("--align", choices=["line", "page"], default="line",
                    help="line 按行对齐；page 按整页汉字对齐，适用于块级与行级 OCR 互证")
    ap.add_argument("--apply", default="", help="把词表已判定为 B 对的条目回填到该目录")
    a = ap.parse_args()

    dic = load_dict(DICT_PATH)
    fa = {os.path.basename(f): f for f in glob.glob(os.path.join(a.a, "*.json"))}
    fb = {os.path.basename(f): f for f in glob.glob(os.path.join(a.b, "*.json"))}
    common = sorted(set(fa) & set(fb))
    print("比对 %d 页（%s vs %s）" % (len(common), a.a, a.b))

    # 两侧的引擎身份：**每一个候选都要能说清「A 是谁读的、B 是谁读的」**。
    # 这正是上一轮 lacan 栽的地方——那份 2826 条的队列拿 PDF 文字层冒充了 A 侧，
    # 事后连产物里都查不出（report 首行与 decisions 元数据各说各的）。
    # 现在把两侧的 producer + engine 参数一起落盘，并做一次同名告警。
    eng_a = source_identity(fa, common)
    eng_b = source_identity(fb, common)
    print("  A 侧引擎：%s" % describe_identity(eng_a))
    print("  B 侧引擎：%s" % describe_identity(eng_b))
    warn_if_not_two_engines(eng_a, eng_b)

    cands = []
    align_stats = {"skipped_insert": 0, "skipped_delete": 0, "skipped_long_replace": 0}
    for name in common:
        da = pagedoc.read(fa[name])
        db = pagedoc.read(fb[name])
        la, lb = da["lines"], db["lines"]
        if [L["t"] for L in la] == [L["t"] for L in lb]:
            continue
        pairs = (_page_candidates(la, lb, dic, stats=align_stats) if a.align == "page"
                 else _line_candidates(la, lb, dic, a.max_diff))
        for A, B, verdict, why in pairs:
            cands.append({
                "page": name.replace(".json", ""),
                "y0": A["y0"], "y1": A["y1"], "x0": A["x0"], "x1": A["x1"],
                "A": A["t"], "B": B["t"], "verdict": verdict, "why": why,
                "sA": A.get("s"), "sB": B.get("s"),
            })

    n = len(cands)
    va = sum(1 for c in cands if c["verdict"] == "A")
    vb = sum(1 for c in cands if c["verdict"] == "B")
    vq = n - va - vb
    print("不一致 %d 处：词表判 A 对 %d，判 B 对 %d，需裁决 %d" % (n, va, vb, vq))
    if a.align == "page" and any(align_stats.values()):
        print("  页级对齐跳过：插字 %d / 漏字 %d / 长替换 %d（仅统计不自动改）"
              % (align_stats["skipped_insert"], align_stats["skipped_delete"],
                 align_stats["skipped_long_replace"]))

    # 来源元信息与候选**写在同一个文件里**（而不是只写报告首行）：
    # decisions.py 的 load_any 认这个形状后会把 source 原样带进裁决表，
    # 于是「这份队列是哪两个引擎对出来的」永远跟着数据走，不会只剩一句终端输出。
    source_meta = {
        "a": os.path.basename(os.path.normpath(a.a)),
        "b": os.path.basename(os.path.normpath(a.b)),
        "a_path": os.path.abspath(a.a),
        "b_path": os.path.abspath(a.b),
        "a_engine": eng_a,
        "b_engine": eng_b,
        "pages_compared": len(common),
        "command": sys.argv,
    }
    if a.align == "page":
        source_meta["align"] = "page"
        source_meta["align_stats"] = align_stats
    doc = {
        "version": 1,
        "source": source_meta,
        "candidates": cands,
    }
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    # 一律走 jsonio：先落 .tmp 再 os.replace。直接把 json 写进 open() 的产物文件会
    # ① 句柄不给 with 收（Windows 上紧跟的删除/改名会 PermissionError）；
    # ② 中途崩就留下半个 JSON，下游 audit/decisions 读到的是截断文件。
    jsonio.write(a.out, doc, indent=1)

    # 分桶：**实质文字候选**进人工队列，其余只作诊断。
    # 判据不在本文件里重写——复用 tools/split_disagree.classify()（纯函数，有测试）。
    # 为什么必须分开：align 是断行错位（不存在「哪个字对」），symbol 是词表结构上
    # 判不出的一类（拉丁/数字/符号），两者都不是「这个人该逐条看」的东西；
    # 混在同一个计数里会让人花时间处理排版差异，还会让两本书的数字没法比。
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
        import split_disagree as _sd
        buckets, _same = _sd.split(cands)
    except Exception as e:          # noqa: BLE001 —— 分桶失败不该让主流程归零
        buckets = None
        print("  注意：分桶失败（%s），全部候选混在一份里" % e)

    lines = ["两版 OCR 分歧 %d 处（A=%s，B=%s）" % (n, a.a, a.b),
             "A 侧引擎：%s" % describe_identity(eng_a),
             "B 侧引擎：%s" % describe_identity(eng_b)]
    if buckets is not None:
        lines.append("分桶：实质文字 %d ｜ 符号/数字 %d ｜ 断行对齐 %d"
                     % (len(buckets["han"]), len(buckets["symbol"]),
                        len(buckets["align"])))
    if a.align == "page" and any(align_stats.values()):
        lines.append("页级对齐跳过：插字 %d / 漏字 %d / 长替换 %d（仅统计不自动改）"
                     % (align_stats["skipped_insert"], align_stats["skipped_delete"],
                        align_stats["skipped_long_replace"]))
    lines.append("")
    for c in cands[:400]:
        lines.append("  [%s] %-12s %s\n        A: %s\n        B: %s" %
                     (c["verdict"], c["page"], c["why"], c["A"][:60], c["B"][:60]))
    jsonio.write_text(a.txt, "\n".join(lines))
    print("明细 -> %s" % a.out)

    if buckets is not None:
        # 三份分桶文件用主文件名派生：报告目录里能与主文件一眼对上，
        # 也不会覆盖旧队列（旧的是 disagree.json / disagree.han.json …同名同格式，
        # 所以主文件名里带引擎后缀，例如 disagree.ocr-tess.json）。
        base = os.path.splitext(a.out)[0]
        for kind in ("han", "symbol", "align"):
            p = "%s.%s.json" % (base, kind)
            jsonio.write(p, {"version": 1, "source": doc["source"],
                             "kind": kind, "candidates": buckets[kind]}, indent=1)
        print("  %s.%s.json / .symbol.json / .align.json" % (base, "han"))
        print("  只有 .han.json 该进人工队列；其余两类是诊断信息")

    if a.apply:
        os.makedirs(a.apply, exist_ok=True)
        fixed = {(c["page"], c["y0"], c["A"]): c["B"]
                 for c in cands if c["verdict"] == "B"}
        n_apply = 0
        for name in common:
            d = jsonio.read(fa[name])
            page = name.replace(".json", "")
            for L in d["lines"]:
                k = (page, L["y0"], L["t"])
                if k in fixed:
                    L["t"] = fixed[k]
                    n_apply += 1
            pagedoc.write(os.path.join(a.apply, name), d)   # 页级 JSON 一律走契约层
        print("回填 %d 处（词表判定 B 对）-> %s" % (n_apply, a.apply))


if __name__ == "__main__":
    stdio.utf8_stdio()
    main()
