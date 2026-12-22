"""bookflow.qa — 成书前的质量闸门（对应 pdf-set 的"OCR 查漏补缺"环节）。"""
import re
import json
from collections import Counter
import pagedoc
from layout.toc import file_page_no

CJK = re.compile(r"[\u4e00-\u9fff]")
END = "。！？；：…”』」）)】》"


def _page_index(p):
    """页的对外页号：真实文件页号 - 1（0 基文件页号，保持原 0 基口径）。

    输出里的页号过去直接存 p["idx"]；一旦 dedupe_pages 删过重复页，idx 就整体
    错位（去重后 idx=2 的文件页可能是 p-005）。这里改为按文件名取真实文件页号
    再减 1：原有消费方（webui.views._qa_page_no / decisions.from_qa）都按
    「0 基 + 1」换算，口径不变而指向真实页。页名取不到页号时返回 None 并留痕，
    不能退回 p["idx"] 把错位请回来。
    """
    no = file_page_no(p)
    if no is None:
        return None
    return no - 1


def check_pages(pages, cleaned, bw, bh):
    issues = []
    unknown = []
    for pi, p in enumerate(pages):
        ls = cleaned[p["idx"]]
        nxt_ls = cleaned[pages[pi + 1]["idx"]] if pi + 1 < len(pages) else []
        n = len(ls)
        chars = sum(len(L["t"]) for L in ls)
        pg = _page_index(p)
        if pg is None:
            unknown.append(p.get("name") or ("idx%d" % p["idx"]))
            # 页名取不到文件页号：仍报问题（内容为空/稀疏/短行/低置信不因页码未知消失），
            # 但 page 字段是 None，并记一条 page_no_unknown 让报告显式可见。
            pg_out = None
        else:
            pg_out = pg
        if n == 0:
            issues.append(("EMPTY_PAGE", pg_out, "整页无文字"))
        elif n < 4 and chars < 40:
            issues.append(("SPARSE_PAGE", pg_out, "仅 %d 行 / %d 字" % (n, chars)))
        for i, L in enumerate(ls):
            t = L["t"].strip()
            is_cross_page_head = (
                i > 0 and i == n - 1 and bool(t) and t[-1] not in END and bool(nxt_ls)
            )
            if (not is_cross_page_head) and len(t) <= 2 and CJK.search(t) and L["h"] < 3 * bh:
                issues.append(("SHORT_LINE", pg_out, t))
            if L.get("s", 1) < 0.86:
                issues.append(("LOW_SCORE", pg_out, "%.2f %s" % (L["s"], t[:28])))
    return issues


def page_no_unknown_pages(pages):
    """把 page 名不是 p-NNN.png 的页列出来（供 report 留痕）。"""
    out = []
    for p in pages or []:
        if file_page_no(p) is None:
            out.append({"idx": p.get("idx"), "name": p.get("name") or "",
                        "reason": "页名取不到文件页号（只认 p-NNN.png），页码字段置空并计入 page_no_unknown"})
    return out


def check_paragraphs(md):
    """段落级检查。

    注意 book.md 的格式是「一段一行 + 空行分隔」，所以不能用「相邻两行是否相同」
    判重复——空行会把 prev 清掉，那样永远报不出来。这里维护全书的段落计数。
    """
    lines = [l.strip() for l in md.split("\n")]
    issues = []
    seen = {}
    last = None
    for i, l in enumerate(lines):
        if not l or l.startswith("#"):
            continue
        if len(l) < 8:
            issues.append(("SHORT_PARA", i, l))
        # 重复段落：同一段落在全书出现 ≥2 次（长段落才有意义，短句可能真是复述）
        if len(l) >= 20:
            if l in seen:
                issues.append(("DUP_PARA", i, l[:30]))
            else:
                seen[l] = i
        # 相邻重复（没有被空行分开的重复行）
        if last == l:
            issues.append(("DUP_PARA", i, l[:30]))
        if l[-1] not in END and len(l) < 40 and not re.search(r"[0-9A-Za-z]$", l):
            issues.append(("NO_END_PUNCT", i, l[:36]))
        last = l
    return issues


def check_coverage(pages, cleaned, bw=None):
    """跨页断裂检查。

    旧判据「上页末行不收句」在中文书里命中率 88%（分段跨页本来就如此），
    是个没有区分度的哨兵值。真正可疑的是两种**信号互相矛盾**的情况：

      A. 上页末行没说完（不收句） + 新页首行却缩进  → 段落在页尾被硬切断
      B. 上页末行已收句        + 新页首行顶格      → 可能是同一段被错误断开

    两种情况都要结合新页首行是否缩进来判断，所以这里先估每页的版心左边界。
    """
    left = {}
    for p in pages:
        ls = [L for L in cleaned[p["idx"]] if L["w"] > 0.3 * p["w"]]
        if ls:
            from collections import Counter
            left[p["idx"]] = Counter(round(L["x0"] / 5) * 5 for L in ls).most_common(1)[0][0]
        else:
            left[p["idx"]] = 0

    out = []
    for a, b in zip(pages, pages[1:]):
        la, lb = cleaned[a["idx"]], cleaned[b["idx"]]
        if not la or not lb or len(lb[0]["t"]) <= 3:
            continue
        ends_sentence = la[-1]["t"][-1] in END
        ind = lb[0]["x0"] - left.get(b["idx"], lb[0]["x0"])
        indented = bw is not None and ind > 1.2 * bw
        if not ends_sentence and indented:
            kind = "断句被切开"       # A
        elif ends_sentence and bw is not None and not indented and ind < 0.5 * bw:
            kind = "疑似连读"          # B
        else:
            continue
        out.append((_page_index(a), kind, la[-1]["t"][-24:], lb[0]["t"][:24]))
    return out


FN_REF = re.compile(r"\[\^([^\]]+)\]")
FN_DEF = re.compile(r"^\[\^([^\]]+)\]:", re.M)


def _note_refs_and_defs(md):
    """按行区分脚注定义与正文引用，与 epub3.parse_md 保持一致。

    正文里脚注引用后面可能紧跟半角冒号（如 `[^fn52]:卷入骚乱`），
    只有行首 `[^id]:` 才是脚注定义，行内不应被 `(?!:)` 误杀。
    """
    refs, defs = [], []
    for line in (md or "").splitlines():
        m = FN_DEF.match(line)
        if m:
            defs.append(m.group(1))
        else:
            refs.extend(FN_REF.findall(line))
    return refs, defs


def check_notes(md):
    """脚注完整性：每个引用都要有定义，每个定义都要被引用。

    这条检查是必要的手术前核对：布局阶段算错一个下标，就会让正文里出现
    指向不存在注文的链接，阅读器弹出空白框——比不弹窗更糟。
    """
    refs, defs = _note_refs_and_defs(md)
    issues = []
    for r in sorted(set(refs) - set(defs)):
        issues.append(("FN_NO_DEF", 0, r))
    for d in sorted(set(defs) - set(refs)):
        issues.append(("FN_NO_REF", 0, d))
    cnt = Counter(refs)
    for k in sorted(k for k, n in cnt.items() if n > 1):
        issues.append(("FN_DUP_REF", cnt[k], k))
    return issues


# 破折号体检：中文书里「——」是常见的句内插入语标记，而「一一」在多数语境下
# 是"逐一"的副词。如果成书里「一一」的数量反超「——」一个量级，几乎必然是
# **破折号被编码/识别成了两个「一」**——这是《拉康式主体》实测踩到的坑：
# 它的 PDF 文字层把 U+2014 映射成 U+4E00，成书里「一一」332 处、「——」只剩 5 处；
# 而同一本的 OCR 结果有 219 个正确破折号、只有 5 个「一一」。
#
# 这里只做**比例体检 + 告警**，不判对错、不改正文：
# 「一一」的合法用法（一一对应/一一列出）与错误形态在文本层面无法可靠区分，
# 判据交给 fix.dash_candidates() 出候选、人来看。
DASH_RATIO_WARN = 5.0      # 「一一」超过「——」的这么多倍就告警
DASH_MIN_COUNT = 20        # 数量太少时比例没有意义，不报警


def check_dashes(md):
    """成书的破折号体检。返回 (一一总数, ——数, 是否可疑)。

    分子用**扣除合法用法后**的数量：`一一对应`/`一一列出` 这类是正常中文，
    一本正常书里出现几十上百处都不奇怪（实测《僧官制度史》28 处里绝大多数是
    「卷十一」「逐一」）。不扣掉它们的话，一本纯粹写得细的书也会被告警。

    **每个「一一」位置至多扣一次**。`DASH_KEEP_NEXT` 里同时有「数」和「数出」，
    按词逐个 count 的话，一处「一一数出」会被「一一数」和「一一数出」各扣一次：
    实测 10 处「一一数出」+ 20 处真破折号误识别 → 返回 (30, 0, False)，
    少了 10 处可疑、把整本书的告警吞掉（正是「静默漏报」最坏的那种）。
    这里改成扫一遍「一一」的出现位置，看该位置后面**最长**匹配哪个合法前缀，
    命中即停止、只扣一次。按长度降序试，保证「数出」先于「数」。
    """
    n_yi = md.count("一一")
    n_dash = md.count("——")
    import fix as _fix
    keep = tuple(sorted(_fix.DASH_KEEP_NEXT, key=len, reverse=True))
    legit = 0
    start = md.find("一一")
    while start >= 0:
        tail = md[start + 2:]
        if any(tail.startswith(w) for w in keep):
            legit += 1
        start = md.find("一一", start + 2)
    n_suspect = max(0, n_yi - legit)
    warn = (n_suspect >= DASH_MIN_COUNT
            and n_suspect > DASH_RATIO_WARN * max(n_dash, 1))
    return n_yi, n_dash, warn


def run(md, pages, cleaned, bw, bh):
    pg = check_pages(pages, cleaned, bw, bh)
    par = check_paragraphs(md)
    cov = check_coverage(pages, cleaned, bw)
    fn = check_notes(md)
    n_yi, n_dash, dash_warn = check_dashes(md)
    cnt = Counter(k for k, _, _ in pg)
    if dash_warn:
        cnt["DASH_SUSPECT"] = 1
    text = CJK.findall(md)
    # 逐行置信度**不是每个引擎都给**（MinerU 的页 JSON 标 has_confidence=false）。
    # 报「零低置信行」和报「本引擎不提供置信度」是两件事，混起来会让人以为质量很好。
    # 混合来源的书（部分页文字层、部分页 MinerU）必须说「部分页不提供」，不能一刀切。
    conf_pages = sum(1 for p in pages if pagedoc.page_has_confidence(p))
    has_conf = conf_pages > 0
    low_score = [x for x in pg if x[0] == "LOW_SCORE"][:40] if has_conf else []
    if not has_conf:
        cnt.pop("LOW_SCORE", None)
    fn_refs, fn_defs = _note_refs_and_defs(md)
    report = {
        "pages": len(pages),
        "cjk_chars": len(text),
        "total_chars": len(md),
        "issue_counts": dict(cnt),
        "page_no_unknown": page_no_unknown_pages(pages),
        "low_score_applicable": has_conf,
        # 有多少页**真的**提供了逐行置信度。等于总页数才是「全本适用」；
        # 小于总页数说明有一部分页的 LOW_SCORE 根本无从判断（不是「零问题」）。
        "low_score_pages": conf_pages,
        "low_score": low_score,
        "short_lines": [x for x in pg if x[0] == "SHORT_LINE"][:40],
        "sparse_pages": [x for x in pg if x[0] in ("SPARSE_PAGE", "EMPTY_PAGE")],
        "para_issues": par[:60],
        "cross_page_breaks": len(cov),
        "cross_page_sample": cov[:40],
        "notes": {"refs": len(fn_refs),
                  "defs": len(fn_defs),
                  "issues": fn},
        "dashes": {"yi": n_yi, "dash": n_dash, "suspect": dash_warn},
    }
    return report


def to_text(rep):
    L = []
    L.append("页数 %d ｜ 汉字 %d ｜ 总字符 %d" % (rep["pages"], rep["cjk_chars"], rep["total_chars"]))
    L.append("问题计数: " + ", ".join("%s=%d" % kv for kv in sorted(rep["issue_counts"].items())))
    L.append("空缺页: %s" % (rep["sparse_pages"] or "无"))
    L.append("跨页可疑处: %d（A=段落被页尾切开 / B=疑似两段连读）" % rep["cross_page_breaks"])
    dash = rep.get("dashes") or {}
    if dash:
        L.append("破折号: 「一一」%d ｜ 「——」%d%s"
                 % (dash["yi"], dash["dash"],
                    "  ← 可疑：疑为破折号被认成两个「一」" if dash.get("suspect") else ""))
    nt = rep.get("notes") or {}
    if nt:
        L.append("脚注: 引用 %d ｜ 定义 %d ｜ 完整性问题 %d"
                 % (nt["refs"], nt["defs"], len(nt["issues"])))
        for k, n, t in nt["issues"][:20]:
            L.append("   [%s] %s%s" % (k, t, "" if k != "FN_DUP_REF" else " ×%d" % n))
    for item in rep["cross_page_sample"]:
        pi, kind, t1, t2 = item
        L.append("   [%s] p%s→p%s  %r || %r" % (
            kind,
            ("%03d" % (pi + 1)) if isinstance(pi, int) else "?",
            ("%03d" % (pi + 2)) if isinstance(pi, int) else "?",
            t1, t2))
    if rep["short_lines"]:
        L.append("可疑短行（前 40）:")
        for k, p, t in rep["short_lines"]:
            L.append("   p%s %r" % (("%03d" % (p + 1)) if isinstance(p, int) else "?", t))
    if rep.get("low_score"):
        L.append("低置信行（前 40）:")
        for k, p, t in rep["low_score"]:
            L.append("   p%s %s" % (("%03d" % (p + 1)) if isinstance(p, int) else "?", t))
        npg = rep.get("low_score_pages")
        if npg is not None and rep.get("pages") and npg < rep["pages"]:
            L.append("   （以上仅来自 %d/%d 页：其余页的引擎不提供逐行置信度）"
                     % (npg, rep["pages"]))
    elif rep.get("low_score_applicable") is False:
        L.append("低置信行检测：不适用（当前 OCR 引擎未提供逐行置信度）")
    else:
        # applicable=true 但清单为空，才是真的「没有低置信行」。
        # 这里必须**显式**说一句，否则「没检出」与「没检测」在文本上无法区分。
        npg = rep.get("low_score_pages")
        if npg is not None and rep.get("pages") and npg < rep["pages"]:
            L.append("低置信行：0 条（仅 %d/%d 页提供了逐行置信度，其余页无从判断）"
                     % (npg, rep["pages"]))
    if rep["para_issues"]:
        L.append("段落异常（前 60）:")
        for k, i, t in rep["para_issues"]:
            L.append("   [%s] L%d %r" % (k, i, t))
    if rep.get("page_no_unknown"):
        L.append("页码未知（页名取不到文件页号，不猜）：%d 页  %s"
                 % (len(rep["page_no_unknown"]),
                    ", ".join(str(x.get("name") or "?") for x in rep["page_no_unknown"][:10])))
    return "\n".join(L)
