"""bookflow.audit — 找出"字数正常、置信度也不低，只有语义才知道错"的字。

输出里带**PDF 页码**：人工校对必须能直接翻到原书那一页。只给 book.md 的字符
位置没有意义——成书近两千个段落，逐段找等于重读一遍。页码来自 layout.py 的
`page_map`（块级「md 偏移 → PDF 页」映射，写在 report.json 里）。

前置环节能抓"漏字"，抓不了「进人/进入」「自已/自己」「异已/异己」这类替换型错误。
这里用一条很硬的判据：**词表归属**。

  窗口「进人」不在词表里，把它的人换成形近的入得到「进入」，在词表里且是常用词
  → 可疑。

反过来，「自己」本身就在词表里，因此不会被误报；「深入的」因为「深入」是词，
也不会被误报。这比按字频打分稳得多（字频会被"的/有"这类高频字带偏）。

只输出清单，不自动改。形近字对是双向的，误报集中在"两个词都成立"的情况
（如「反映/反应」），需人工或模型裁决。
"""
import re, os, math, argparse
from collections import Counter, defaultdict
import jsonio
import stdio

def _find_dict():
    """找 jieba 词典：先用项目自带 dict.txt，再从 jieba 的安装位置推。

    不写死绝对路径——换机器/换 venv 就失效。`jieba.__file__` 直接给出
    当前解释器里 jieba 的真实位置，跨平台也成立。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [os.path.join(here, "dict.txt")]
    try:
        import jieba
        cands.append(os.path.join(os.path.dirname(jieba.__file__), "dict.txt"))
    except Exception:
        pass
    for c in cands:
        if os.path.exists(c):
            return c
    return None


DICT_PATH = _find_dict()

# OCR 常见形近字对（双向，去重）。刻意剔除"的/得""在/再""做/作"这类语法用字：
# 它们既不是主要 OCR 混淆源，两个词又都成立，放进来只会制造噪声。
_RAW_CONFUSE = [
    ("人", "入"), ("己", "已"), ("己", "巳"), ("未", "末"), ("日", "曰"),
    ("土", "士"), ("干", "千"), ("白", "自"), ("木", "本"),
    ("力", "刀"), ("田", "由"), ("乌", "鸟"), ("侯", "候"), ("折", "析"),
    ("辨", "辩"), ("免", "兔"), ("止", "正"), ("令", "今"), ("天", "夭"),
    ("申", "由"), ("归", "日"), ("贝", "见"), ("且", "旦"),
    ("儿", "几"), ("迥", "回"), ("充", "冲"), ("微", "徽"), ("哀", "衰"),
    ("竭", "揭"), ("漫", "慢"), ("籍", "藉"), ("治", "冶"), ("形", "刑"),
    ("即", "既"), ("拔", "拨"), ("史", "吏"),
    ("斩", "渐"), ("概", "慨"), ("戊", "戌"), ("戌", "戍"),
    ("巳", "已"), ("祟", "崇"), ("茶", "荼"), ("奈", "捺"),
    ("搏", "博"), ("粟", "栗"), ("盲", "育"), ("肓", "盲"),
    # 常见高频 OCR 混淆字对
    ("买", "卖"), ("画", "昼"), ("徒", "徙"), ("竟", "竞"),
    ("拆", "折"), ("胄", "胃"), ("菅", "管"),
    # 六本真书实测补充的双向形近字对
    ("自", "目"), ("弓", "引"), ("市", "币"), ("晴", "睛"), ("迁", "迂"),
    ("悸", "悖"), ("裹", "衷"), ("煊", "渲"), ("嗨", "晦"), ("享", "亨"),
    ("殷", "骰"), ("靓", "觑"), ("鑫", "蠢"), ("郐", "刽"), ("县", "昙"),
    ("札", "礼"), ("予", "子"), ("白", "日"), ("休", "体"), ("埋", "理"),
    ("设", "没"), ("洽", "治"), ("侧", "恻"), ("暖", "暧"), ("轻", "轾"),
    ("酬", "酗"), ("俄", "饿"), ("估", "怙"), ("通", "邋"), ("情", "惰"),
    ("子", "孑"), ("倡", "侣"), ("僧", "憎"), ("师", "帅"), ("问", "间"),
    ("迫", "追"), ("各", "吝"), ("风", "凤"), ("考", "孝"), ("宜", "宣"),
    ("纲", "纳"), ("刺", "剌"), ("元", "兀"), ("无", "尢"), ("闭", "团"),
    ("晋", "普"), ("进", "迸"),
]
CONFUSE = []
_seen_pairs = set()
for _a, _b in _RAW_CONFUSE:
    _k = (_a, _b) if _a <= _b else (_b, _a)
    if _k not in _seen_pairs:
        _seen_pairs.add(_k)
        CONFUSE.append((_a, _b))

# 单向混淆字对（wrong -> right），避免反向产生大量高频误报（如 僧官中->僧宫中、数学化->数字化）
ONE_WAY_CONFUSE = [
    ("宫", "官"), ("学", "字"), ("日", "目"), ("山", "由"), ("导", "寺"),
    ("救", "敕"), ("成", "戒"), ("诺", "诸"), ("偿", "僧"), ("丁", "于"),
    ("卜", "十"), ("眼", "艰"), ("瘾", "癔"), ("瘠", "癔"), ("瘴", "癔"),
    ("痣", "癔"), ("癒", "癔"), ("釆", "采"), ("甶", "由"), ("昇", "异"),
    ("強", "强"), ("扺", "抵"),
]

# 低阈值高确信单向集：目标字罕见专指，允许 cur_f == 0 且 dic[cand] >= 5 召回，且不受 veto 吞噬
RARE_ONE_WAY = frozenset({
    ("瘾", "癔"), ("瘠", "癔"), ("瘴", "癔"), ("痣", "癔"), ("癒", "癔"),
    ("嗨", "晦"), ("郐", "刽"), ("殷", "骰"), ("靓", "觑"), ("鑫", "蠢"),
    ("煊", "渲"), ("悸", "悖"), ("裹", "衷"), ("晴", "睛"), ("迁", "迂"),
    ("侧", "恻"), ("暖", "暧"), ("轻", "轾"), ("酬", "酗"), ("俄", "饿"),
    ("估", "怙"), ("通", "邋"), ("情", "惰"), ("子", "孑"), ("县", "昙"),
    ("市", "币"), ("弓", "引"), ("釆", "采"), ("甶", "由"), ("昇", "异"),
    ("各", "吝"), ("扺", "抵"), ("強", "强"),
})

# 虚词与文言助词：排除出 book_vocab 自举与 rare 低阈值首尾字，防止高频句法搭配噪声
_BOOK_FUNC_CHARS = frozenset(
    "的了是在有和与这那它他她我你您们也都就不没被把对为之其以于所而从向到由将可会能要说等"
    "中上下来去个一二三四五六七八九十百千万亿两每各无非则却又还更最很太只才既即并及或且但因若如虽仍让给着过得地曰云"
)

CJK = re.compile(r"[\u4e00-\u9fff]")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")


def _build_alt_map():
    alt_of = defaultdict(set)
    for x, y in CONFUSE:
        if x != y:
            alt_of[x].add(y)
            alt_of[y].add(x)
    for x, y in ONE_WAY_CONFUSE:
        if x != y:
            alt_of[x].add(y)
    return alt_of


def build_dp_boundaries(text, dic):
    """用已加载词典对连续汉字做轻量 Viterbi 最大概率切分，返回长度 >= 2 的词区间集合。"""
    total = float(sum(dic.values()) or 1)
    log_total = math.log(total)
    unk_log = math.log(0.5) - log_total
    multi_spans = set()
    for m in _CJK_RUN_RE.finditer(text or ""):
        s0 = m.start()
        run = m.group(0)
        L = len(run)
        dp = [(-1e30, i + 1) for i in range(L + 1)]
        dp[L] = (0.0, L)
        for i in range(L - 1, -1, -1):
            f1 = dic.get(run[i], 0)
            p1 = (math.log(f1) - log_total) if f1 > 0 else unk_log
            best_p, best_j = p1 + dp[i + 1][0], i + 1
            for k in (2, 3, 4):
                if i + k <= L:
                    fk = dic.get(run[i:i + k], 0)
                    if fk > 0:
                        pk = (math.log(fk) - log_total) + dp[i + k][0]
                        if pk > best_p:
                            best_p, best_j = pk, i + k
            dp[i] = (best_p, best_j)
        idx = 0
        while idx < L:
            nxt = dp[idx][1]
            if nxt - idx >= 2:
                multi_spans.add((s0 + idx, s0 + nxt))
            idx = nxt
    return multi_spans


def load_dict(path, max_len=4):
    """词表：只保留长度 ≤ max_len 的词及其词频。"""
    d = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            p = line.split()
            if len(p) < 2:
                continue
            w = p[0]
            if len(w) > max_len or not all(CJK.match(ch) for ch in w):
                continue
            try:
                d[w] = int(p[1])
            except ValueError:
                continue
    return d


def load_page_map(report_path):
    """从 report.json 读出 [(md_offset, pdf_page)]；缺失时返回 None。

    这份映射由 layout.to_markdown_with_pages() 产出，随 make_md.py 写进
    report.json 的 layout.page_map。读不到就退化成旧行为（只给上下文），
    不能让 audit 因为没有页码而整体失败。
    """
    if not report_path or not os.path.exists(report_path):
        return None
    try:
        rep = jsonio.read(report_path)
    except Exception:
        return None
    pm = ((rep or {}).get("layout") or {}).get("page_map")
    if not pm:
        return None
    return [(int(o), int(p)) for o, p in pm]


def page_of(page_map, offset):
    """md 字符偏移 -> PDF 页码（1 基）。找不到返回 None。

    page_map 按偏移升序，取最后一个起始偏移 <= offset 的块所在页。
    """
    if not page_map:
        return None
    lo, hi, best = 0, len(page_map) - 1, None
    while lo <= hi:
        mid = (lo + hi) // 2
        if page_map[mid][0] <= offset:
            best = page_map[mid][1]
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def scan_text(text, dic, *, page_map=None, min_alt=200, ratio=3.0, veto=5):
    """扫描文本中的形近字可疑处，返回按 (page, pos) 排序的候选列表。"""
    text = text or ""
    alt_of = _build_alt_map()
    multi_spans = build_dp_boundaries(text, dic)
    char_token = {}
    for a, b in multi_spans:
        for p in range(a, b):
            char_token[p] = (a, b)

    bookfreq = Counter()
    text_len = len(text)
    for n in (2, 3, 4):
        for i in range(text_len - n + 1):
            w = text[i:i + n]
            if all(CJK.match(c) for c in w):
                bookfreq[w] += 1

    w_prev = defaultdict(Counter)
    w_next = defaultdict(Counter)
    for i in range(text_len - 1):
        w2 = text[i:i + 2]
        if CJK.match(w2[0]) and CJK.match(w2[1]):
            w_prev[w2][text[i - 1] if i > 0 else ""] += 1
            w_next[w2][text[i + 2] if i + 2 < text_len else ""] += 1

    hits = []
    covered = set()
    for n in (4, 3, 2):                     # 长串优先：四字成语 -> 三字词 -> 二字词
        eff_min = min(min_alt, 30) if n == 4 else min_alt
        for i in range(text_len - n + 1):
            if any(p in covered for p in range(i, i + n)):
                continue
            w = text[i:i + n]
            if not all(CJK.match(c) for c in w):
                continue
            cur_f = dic.get(w, 0)
            if cur_f >= eff_min:            # 本身就是常用词 → 放过
                continue
            # DP 边界判据：若窗口内有字符落在跨出窗口的多字词中，说明切跨了词边界
            crosses = False
            for p in range(i, i + n):
                sp = char_token.get(p)
                if sp is not None and (sp[0] < i or sp[1] > i + n):
                    crosses = True
                    break
            if crosses:
                continue
            # 若窗口本身被更长的 3..4 字词典词覆盖，也放过
            in_long = False
            for L in range(n + 1, 5):
                for s in range(max(0, i - (L - n)), min(i + 1, text_len - L + 1)):
                    if text[s:s + L] in dic:
                        in_long = True
                        break
                if in_long:
                    break
            if in_long:
                continue

            bf_w = bookfreq.get(w, 0)
            best = None
            for j, ch in enumerate(w):
                # 3/4 字窗口不改写落在强子词（dic >= 200）内部的字（防 数学化→数字化）
                if n >= 3:
                    sp = char_token.get(i + j)
                    if sp is not None and sp != (i, i + n) and dic.get(text[sp[0]:sp[1]], 0) >= 200:
                        continue
                for alt in alt_of.get(ch, ()):
                    cand = w[:j] + alt + w[j + 1:]
                    f = dic.get(cand, 0)
                    bf_c = bookfreq.get(cand, 0)
                    via_dict = (f >= eff_min and f >= ratio * max(cur_f, 1))
                    via_rare = (
                        (ch, alt) in RARE_ONE_WAY
                        and cur_f == 0
                        and f >= 5
                        and w[0] not in _BOOK_FUNC_CHARS
                        and w[-1] not in _BOOK_FUNC_CHARS
                    )
                    via_book = (
                        n in (2, 3)
                        and cur_f == 0
                        and w[0] not in _BOOK_FUNC_CHARS
                        and w[-1] not in _BOOK_FUNC_CHARS
                        and cand[0] not in _BOOK_FUNC_CHARS
                        and cand[-1] not in _BOOK_FUNC_CHARS
                        and (
                            (bf_c >= 8 and bf_c >= 2 * bf_w)
                            or (f >= 20 and bf_c >= 2 and bf_c >= bf_w)
                        )
                    )
                    if not (via_dict or via_rare or via_book):
                        continue
                    # 日期特例守卫：「4月1日的」不是「目的」
                    if w == "日的" and cand == "目的":
                        continue
                    # 智能 veto：保留「书内已出现正确词」的系统性高频错字（插人/卷人/介人/僧宫）
                    # 与稀有专指错字（瘾症->癔症），仍拦住低频真词与固定上下文专名（鉴传今/《僧官史》）
                    if bf_w >= veto and not via_rare:
                        if cur_f > 0:
                            continue
                        if bf_c == 0:
                            if bf_w >= veto * 2:
                                continue
                            if n == 2 and (
                                (w_prev[w] and w_prev[w].most_common(1)[0][1] >= bf_w * 0.8)
                                or (w_next[w] and w_next[w].most_common(1)[0][1] >= bf_w * 0.8)
                            ):
                                continue
                    score = f + bf_c * 50 + (500 if via_rare else 0)
                    if best is None or score > best[0]:
                        best = (score, cand, f)
            if best is not None:
                _, cand, f = best
                hits.append({
                    "pos": i, "len": n, "wrong": w, "right": cand, "freq": f,
                    "page": page_of(page_map, i),
                    "ctx": text[max(0, i - 20):i + n + 18].replace("\n", " "),
                })
                for p in range(i, i + n):
                    covered.add(p)

    # 按页码排序：校对的人是**顺着 PDF 翻**的，按词频排等于来回跳页。
    # 没有页码的排最后（映射缺失时退化成旧行为）。
    hits.sort(key=lambda h: (h["page"] is None, h["page"] or 0, h["pos"]))
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--md", default="out/book.md")
    ap.add_argument("--out", default="out/audit.txt")
    ap.add_argument("--json", default="out/audit.json")
    ap.add_argument("--report", default="",
                    help="report.json 路径（提供 PDF 页码）；留空则同目录找 report.json")
    ap.add_argument("--min-alt", type=int, default=200, help="替换后词的词频下限")
    ap.add_argument("--top", type=int, default=200)
    ap.add_argument("--ratio", type=float, default=3.0,
                    help="候选词频须为原写法词频的几倍")
    ap.add_argument("--veto", type=int, default=5,
                    help="错误写法在全书出现 >= 此次数且无书内正词/稀有字佐证时丢弃")
    a = ap.parse_args()

    dic = load_dict(DICT_PATH)
    print("词表 %s：%d 个词" % (DICT_PATH, len(dic)))
    text = jsonio.read_text(a.md)
    # 页码映射：没给 --report 就到 book.md 同目录找 report.json
    rp = a.report or os.path.join(os.path.dirname(os.path.abspath(a.md)), "report.json")
    page_map = load_page_map(rp)
    if page_map:
        print("页码映射 %s：%d 个块" % (rp, len(page_map)))
    else:
        print("页码映射缺失（%s），清单里将没有 PDF 页码" % rp)

    hits = scan_text(
        text, dic, page_map=page_map,
        min_alt=a.min_alt, ratio=a.ratio, veto=a.veto,
    )

    has_pg = any(h["page"] for h in hits)
    lines = ["可疑字级错误 %d 处（判据：原词不在词表，形近字替换后成为词频≥%d 的常用词）"
             % (len(hits), a.min_alt)]
    if has_pg:
        lines.append("按 PDF 页码排序，可直接翻原书核对。")
    lines.append("")
    for h in hits[:a.top]:
        pg = ("PDF p%-4d" % h["page"]) if h["page"] else "PDF ??? "
        lines.append("  %s  %-46s  %s → %s   (词频 %d)" %
                     (pg, h["ctx"], h["wrong"], h["right"], h["freq"]))
    txt = "\n".join(lines)
    print(txt[:4000])
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    # 走 jsonio：这里的 open() 都不带 with，句柄靠 GC 收，Windows 上紧跟的
    # 读取/删除会偶发 PermissionError；json 也没有原子写，中途崩就是半个文件。
    jsonio.write_text(a.out, txt)
    jsonio.write(a.json, hits, indent=1)
    print("\n共 %d 处；明细 -> %s" % (len(hits), a.json))


if __name__ == "__main__":
    stdio.utf8_stdio()
    main()
