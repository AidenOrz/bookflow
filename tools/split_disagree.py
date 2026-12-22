#!/usr/bin/env python
"""把裁决表按「能不能判、该谁判」拆成三类，**只留该进人工队列的那份**。

    python tools/split_disagree.py --work runs/lacan                  # 预演：只打印分布
    python tools/split_disagree.py --work runs/lacan --apply          # 真写三份
    python tools/split_disagree.py --work runs/lacan --apply --prune  # 顺带摘掉噪音

## 为什么需要它（实测数字，不是推测）

同一张 decisions.json，两本书的「待校对」数量差了 14 倍（2825 vs 20）。
逐条追下去，2826 条候选**不是同一种东西**，混在一起就既没法比、也没法做：

| 类别 | 是什么 | lacan | hegel |
|---|---|---|---|
| han    | 差异段两侧都是汉字——真正的错字候选 | 663 | 106 |
| symbol | 差异段里没有汉字（符号/拉丁/数字） | 1051 | 12 |
| align  | 两版**断行不同**导致的错位，不存在"哪个字对" | 1112 | 78 |

三类混装的后果，全都是实测过的：

1. **align 是纯噪音，占 lacan 的 39%**。lacan 的 A 侧是 PDF 文字层
   （按 y 坐标聚类分行）、B 侧是 OCR（按检测框出行），两套切分口径不同，
   同一行文字被切成不同段落，SequenceMatcher 配对后整段错位。
   这类条目里"差异"根本不在同一个位置，人看图也判不了——**它不该进队列**。
   disagree.judge() 对它的说法是「无法定位差异」，占 lacan 全部 ? 的 46.7%。

2. **symbol 是词表结构上管不了的一类，占了 lacan 的 37%**。
   audit.load_dict() 只收汉字词（all(CJK.match(ch)) 那条），
   于是任何含拉丁字母/数字/符号的差异段两侧词频恒为 0，
   judge() 必然返回 ?。这不是"判不出"，是词表定义了不归它管。
   lacan 是译本，正文 14.8% 是拉丁字母、13.7% 是符号
   （père-version / Trieb / •与·），hegel 只有 0.8% / 10.2%，
   所以这一类在 lacan 里堆了 1051 条，hegel 只有 12 条。
   它们**确实要看**，但不该和汉字错字共用同一个计数和同一张表。

3. 只有 han 是和 hegel 那 106 条**同口径可比**的。按汉字数归一：
   lacan 663/151532 汉字 = 43.8 处/万字，hegel 106/237018 = 4.5 处/万字。
   剩下的差距来自 OCR 本身（lacan 低置信行占比 4.12% vs hegel 1.85%）。

## 判据只有一条，且复用项目既有口径

    segs   = make_table.segs(A, B)                       # 差异段
    usable = [s for s in segs if s[0] and s[1]                  # 两侧都非空 = replace
                               and len(s[0]) <= 3 and len(s[1]) <= 3]

* 没有 usable -> align：SequenceMatcher 只能给出纯 insert/delete
  或超长 replace，说明两版在这一行**结构都对不上**，谈不上"哪个字对"。
  阈值 3 与 disagree.judge() 的 (i2-i1)>3 or (j2-j1)>3: continue 同一口径——
  两边不一致会让"工具说有救、judge 说判不出"，正是本项目最怕的口径分裂。
* usable 里有汉字 -> han：至少存在一个汉字差异段，词表能查。
* 否则 -> symbol：差异全在非汉字字符上。

**判据是纯函数**（classify(A, B)），不碰文件系统、不依赖 y0/note/verdict，
所以能被 tests/test_split_disagree.py 直接喂构造数据核对边界。

## 输出三份，都是 report/ 下的机器报告

    report/disagree.han.json      <- 只这份该进人工校对队列
    report/disagree.symbol.json   <- 符号/拉丁/数字差异，需另一种检查器
    report/disagree.align.json    <- 断行错位，重对齐或直接丢弃

**为什么不直接写回 decisions.json**：那份是人工件（review/decisions.json），
全项目唯一不可重建的产物，工具不许擅自改写人的判断。--prune 是**显式开关**，
且只摘 status == "pending" 且 verdict == "?" 的条目——
已经有人判过的（applied/missing 或 verdict 非 ?）一个都不动，
并先把原文件备份到 work/.backup/decisions/。
备份遵守 IO-CONVENTIONS 9.5：**挪出被备份的目录**，否则 prune 会连备份一起删。

## 输入可以是 decisions.json，也可以是 disagree.json

两者字段一致（page/y0/A/B/verdict/note），只有 decisions 多了 key/status/level。
--from 留空时按 paths.decisions_path() 存在与否自动挑：
有裁决表就用裁决表（那是真正的待办），没有才退回 report/disagree.json。
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import decisions as dec   # noqa: E402
import jsonio             # noqa: E402
import make_table as mt   # noqa: E402
import paths              # noqa: E402
import stdio              # noqa: E402

# 三个类别的名字。顺序即输出顺序，也是打印顺序（han 在前：那是给人看的）。
KINDS = ("han", "symbol", "align")

# replace 段的最大长度。与 disagree.judge() 的 > 3: continue **必须同口径**。
MAX_SEG = 3

KIND_DESC = {
    "han": "汉字差异——真正的错字候选，进人工队列",
    "symbol": "符号/拉丁/数字差异——词表结构上判不出，另需检查器",
    "align": "断行错位——两版切分不同，不存在「哪个字对」",
}


def usable_segs(A, B, max_seg=MAX_SEG):
    """可从 A->B 安全替换的差异段。只收**两侧都非空**且长度都不超限的。

    为什么必须排除一侧为空：insert/delete 表示一侧多了字或少了字，
    而 verdict=B 是**整行覆盖**，用 B 覆盖 A 会连"多出来的那截"
    一起吞掉或补上，那不是校对，是改写。
    mt.segs() 把 insert/delete 表示成 ('', 'XYZ') / ('XYZ', '')，
    一侧是空串——**只看长度不判空串，这两类会被当成"可安全替换"**
    （实测：不加这个判空，lacan 的 align 从 1112 塌成 189，
    56% 的噪音被误判成"能判"，工具会把该扔的东西留下）。
    """
    return [(a, b) for a, b in mt.segs(A, B)
            if a and b and len(a) <= max_seg and len(b) <= max_seg]


def has_structural_mismatch(A, B, max_seg=MAX_SEG):
    """两版在这一行是否存在**结构对不上**的迹象：任一差异段超过 max_seg。

    必须在挑"可用段"**之前**先查这个。只看"有没有可用段"会漏掉一类：
    一行里同时有一个超长的差异段（说明整行错位）和一个短小的合格段时，
    短段合格，于是整行被判成 han/symbol——而它其实是错位。
    实测（lacan）："5 主体与大他者的欲望/68" vs "8 没有性关系这回事 /138"
    差异段含 ("主体与大他者的欲望", "没有性关系这回事 ")，明显是目录页两条
    不同条目被配到一起，旧判据却因为剩下 ("5","8") 这种短段把它归成 symbol，
    然后让它进了"该人看"的桶。先查超长，这类才落得进 align。
    """
    return any(len(a) > max_seg or len(b) > max_seg
               for a, b in mt.segs(A, B))


def classify(A, B):
    """条目分类：han / symbol / align / same。**纯函数**，不碰文件系统。

    与 make_table.classify() 的关系：那个分 eyes/noise/unlocated/same，
    是给**排版成表格**用的；这里分的是"该由谁判"，多出 align 这一类，
    且刻意不判 unlocated——没有 A/B 的条目在 disagree 通道里不存在，
    它们来自 audit 通道的未定位 hit，应由调用方另行处理。
    """
    ss = mt.segs(A, B)
    if not ss:
        return "same"
    if has_structural_mismatch(A, B):
        return "align"
    usable = usable_segs(A, B)
    if not usable:
        return "align"
    if any(mt.CJK.search(a) or mt.CJK.search(b) for a, b in usable):
        return "han"
    return "symbol"


def split(items):
    """把条目按类别分桶。返回 (buckets, same_count)。"""
    buckets = {k: [] for k in KINDS}
    same = 0
    for e in items or []:
        k = classify(e.get("A") or "", e.get("B") or "")
        if k == "same":
            same += 1
            continue
        buckets[k].append(e)
    return buckets, same


def load_source(work, from_path=""):
    """定位并读入输入文件。返回 (条目列表, 路径, 是不是裁决表)。"""
    if from_path:
        p = from_path
        is_dec = os.path.basename(p) == "decisions.json"
    else:
        d = paths.decisions_path(work)
        if os.path.exists(d):
            p, is_dec = d, True
        else:
            # 候选有两份，schema 相同、只差「A 侧是谁」：disagree.json 是双引擎互证，
            # verify.json 是文字层×OCR 对账（stage_verify 的产物）。没有裁决表时
            # 先找双引擎那份——它是真正的识别错误证据。
            rep = paths.report_dir(work)
            p = next((c for c in (os.path.join(rep, "disagree.json"),
                                  os.path.join(rep, "verify.json"))
                      if os.path.exists(c)),
                     os.path.join(rep, "disagree.json"))
            is_dec = False
    if not os.path.exists(p):
        sys.exit("找不到输入：%s\n  先跑 disagree 或 decisions 阶段。" % p)
    data = jsonio.read(p)
    if isinstance(data, dict):
        # disagree.py 的输出是 {"source":…, "candidates":[…]}；
        # 裁决表是 {"decisions":[…]}. 两种都要认，否则「换个文件名就分不了桶」。
        items = data.get("decisions")
        if items is None:
            items = data.get("candidates") or []
    elif isinstance(data, list):
        items = data
    else:
        sys.exit("输入格式不认识：%s（顶层应为对象或列表）" % p)
    return items, p, is_dec


def backup(path, work):
    """把文件备份到 work/.backup/decisions/<ts>/。返回备份路径。

    备份必须**挪出被备份的目录**（IO-CONVENTIONS 9.5 实测过：
    放在源目录内部的 .bak/ 会被 prune 连同整个目录一起删掉）。
    """
    ts = time.strftime("%Y%m%dT%H%M%S")
    dst_dir = os.path.join(paths.backup_dir(work, create=True), "decisions", ts)
    os.makedirs(dst_dir, exist_ok=True)
    dst = os.path.join(dst_dir, os.path.basename(path))
    jsonio.write(dst, jsonio.read(path), indent=1)
    return dst


def prune_pending(path, keep_keys):
    """从裁决表里摘掉 pending + 未判 且不在 keep_keys 里的条目。返回摘掉的条数。

    只动**没人碰过**的条目：status 是 applied/missing、或 verdict 不是 ? 的，
    一律保留——那是人的判断，工具无权丢。
    """
    with dec.locked(path):
        doc = dec.read(path)
        kept, dropped = [], 0
        for e in doc.get("decisions") or []:
            untouched = (e.get("status") == "pending") and (e.get("verdict") or "?") == "?"
            if untouched and e.get("key") not in keep_keys:
                dropped += 1
                continue
            kept.append(e)
        if dropped:
            doc["decisions"] = kept
            probs = dec.validate(doc)
            if probs:
                sys.exit("裁剪后裁决表校验失败，一个字都没写：\n  " + "\n  ".join(probs))
            dec.write(path, doc)
    return dropped


def main():
    ap = argparse.ArgumentParser(description="把裁决表拆成 han/symbol/align 三类")
    ap.add_argument("--work", required=True, help="run 根，如 runs/lacan")
    ap.add_argument("--from", dest="from_", default="",
                    help="输入文件；留空自动挑 decisions.json 优先，退 disagree.json")
    ap.add_argument("--out-dir", default="", help="输出目录；默认 <work>/report")
    ap.add_argument("--apply", action="store_true", help="真写文件（默认只打印分布）")
    ap.add_argument("--prune", action="store_true",
                    help="同时从裁决表摘掉 symbol/align 里没人碰过的 pending 条目（先备份）")
    a = ap.parse_args()

    work = a.work
    if not os.path.isdir(work):
        sys.exit("工作目录不存在：%s" % work)
    out_dir = a.out_dir or paths.report_dir(work, create=a.apply)

    items, src, is_dec = load_source(work, a.from_)
    buckets, same = split(items)

    print("输入：%s（%d 条%s）" % (
        src, len(items), "，裁决表" if is_dec else "，disagree 候选"))
    if same:
        print("  另有 %d 条 A/B 完全一致，不计入任何一类" % same)
    print("")
    total = sum(len(buckets[k]) for k in KINDS)
    for k in KINDS:
        n = len(buckets[k])
        pct = (100.0 * n / total) if total else 0.0
        print("  %-7s %5d  (%4.1f%%)  %s" % (k, n, pct, KIND_DESC[k]))
    print("")
    if not a.apply:
        print("预演模式：一个字节都没动。加 --apply 才会写 %s" % out_dir)
        return

    # keep_keys 只能收 **han**：那是唯一该留在人工队列里的类别。
    # 早先这里收了三类的并集，结果是 prune 一个条目都摘不掉——
    # align/symbol 的 key 也在 seen 里，工具把该扔的东西又原样留了下来
    # （实测：--prune 打印"摘掉 0 条"，而人看不出这是 bug，只会以为"没什么可摘"）。
    keep_keys = set()
    for k in KINDS:
        dst = os.path.join(out_dir, "disagree.%s.json" % k)
        jsonio.write(dst, buckets[k], indent=1)
        if k == "han":
            for e in buckets[k]:
                if e.get("key"):
                    keep_keys.add(e["key"])
        print("  -> %s（%d 条）" % (dst, len(buckets[k])))

    if a.prune:
        if not is_dec:
            print("")
            print("输入不是裁决表，--prune 无从下手（跳过）。")
            return
        bak = backup(src, work)
        print("")
        print("  已备份原裁决表 -> %s" % bak)
        dropped = prune_pending(src, keep_keys)
        print("  从 %s 摘掉 %d 条无人处理的噪音；剩 %d 条" % (
            os.path.basename(src), dropped, len(items) - dropped))
        print("  提醒：摘掉的条目仍在 disagree.symbol.json / .align.json 里，没丢证据。")


if __name__ == "__main__":
    stdio.utf8_stdio()
    main()