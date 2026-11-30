"""把候选错误行从页面图裁出来，拼成一张对照图，便于人工/VLM 批量裁决。"""
import json, glob, os, re, sys, argparse
import numpy as np
from PIL import Image, ImageDraw
import jsonio
import stdio

stdio.utf8_stdio()      # 后面会把 OCR 原文打给人看，GBK 下会炸（见 stdio 模块头）

ap = argparse.ArgumentParser()
ap.add_argument("--audit", default="out/audit.json")
ap.add_argument("--ocr", default="ocr_fix")
ap.add_argument("--pages", default="pages")
ap.add_argument("--out", default="out/review.png")
ap.add_argument("--n", type=int, default=10)
ap.add_argument("--from", dest="start", type=int, default=0)
ap.add_argument("--verdict", default="", help="disagree 模式：只取该判定的条目（A/B/?）")
a = ap.parse_args()


def page_image(name, pages_dir):
    """页名 -> pages/ 里真实存在的页图路径。

    **必须容忍补零差异**：pdftoppm 按页数决定补零位数（9 页的书出 p-1.png，
    310 页的书出 p-001.png），而页级 JSON 一律叫 p-001.png。
    直接拼 os.path.join(pages, name) 在小书上必然 FileNotFoundError——
    实测 9 页的 PDF：make_review 崩在 p-002.png，整本 all 流程最后一步失败。
    """
    p = os.path.join(pages_dir, name)
    if os.path.exists(p):
        return p
    m = re.search(r"(\d+)", os.path.basename(name or ""))
    if not m or not os.path.isdir(pages_dir):
        return None
    want = int(m.group(1))
    for f in sorted(os.listdir(pages_dir)):
        mm = re.search(r"(\d+)", f)
        if f.lower().endswith(".png") and mm and int(mm.group(1)) == want:
            return os.path.join(pages_dir, f)
    return None


def _line_box(idx, page, y0, tol=2.0):
    """按 (页名, y0) 在本页行索引里找那一行，返回 (x0, x1, y1)；找不到返回三个 None。

    为什么需要它：decisions.json 的条目只有 page/y0/A/B，**没有 x0/x1**（回填是按 y0
    整行覆盖，用不到左右边界）。而拼图要按左右边界裁，所以必须回 OCR 行索引里补。
    容差 2.0 与 webui/server.py 的 crop_png 认行用的阈值一致——两处口径不同会让
    「图里画的是这一行、回填改的是另一行」，而两边退出码都是 0。
    """
    if y0 is None:
        return None, None, None
    try:
        want = float(y0)
    except (TypeError, ValueError):
        return None, None, None
    best, bestd = None, None
    for name, L in idx:
        if page and os.path.basename(str(page)) != os.path.basename(str(name)):
            continue
        try:
            d0 = abs(float(L.get("y0", 0)) - want)
        except (TypeError, ValueError):
            continue
        if bestd is None or d0 < bestd:
            best, bestd = L, d0
    if best is None or bestd is None or bestd > tol:
        return None, None, None
    return best.get("x0"), best.get("x1"), best.get("y1")


def _rows_from_doc(path, idx):
    """dict 输入（decisions.json / disagree.json）-> 本脚本消费的行（page/y0/x0/x1/A/B）。

    **原来为什么崩**：旧代码 hits = jsonio.read(...) 之后直接 hits[a.start:]。
    audit.json 顶层是 list，切片正常；而 decisions.json 顶层是
    {"version":..,"source":..,"revision":..,"decisions":[...]}，hits 变成 dict 之后
    dict 不接受 slice 键，当场抛：
        KeyError: slice(0, None, None)
    实测复现于 --audit runs/lacan/review/decisions.json（1515 条真实待裁决队列），
    于是那 1515 条一条批量对照图都没有——这正是本次要修的东西。

    归一**复用 decisions.load_any**：三路候选（decisions/audit/disagree）转成同一
    schema 的逻辑在 decisions.py 里只有那一份实现，这里自己拼字段等于再抄一遍，
    抄出来的下一次就会分叉（本项目已有多次同类教训）。
    """
    import decisions as dec
    doc = dec.load_any(path)
    rows, lost = [], []
    for e in doc.get("decisions") or []:
        page, y0 = e.get("page"), e.get("y0")
        r = {"key": e.get("key") or "", "page": page, "y0": y0,
             "A": e.get("A") or "", "B": e.get("B") or "",
             "verdict": e.get("verdict") or "?"}
        x0, x1, y1 = _line_box(idx, page, y0)
        if x0 is None:
            # 定位不到的条目**不能静默丢**（那是丢证据）：喊一声，让它进 stderr 给人看。
            lost.append("%s（page=%s, y0=%s）" % (e.get("key") or "?", page, y0))
            continue
        r["x0"], r["x1"], r["y1"] = x0, x1, y1
        rows.append(r)
    if lost:
        sys.stderr.write("  ！%d 条在 %s 里定位不到行，未进拼图（不静默丢）：\n"
                         % (len(lost), path))
        for s in lost[:10]:
            sys.stderr.write("      " + s + "\n")
    return rows


hits = jsonio.read(a.audit)
# 建索引：每页每行的文本
idx = []
for f in sorted(glob.glob(os.path.join(a.ocr, "*.json"))):
    d = jsonio.read(f)
    for L in d["lines"]:
        idx.append((os.path.basename(f).replace(".json", ""), L))

# dict 输入（decisions.json / disagree.json 那种 {"source",...} 形态）先归一成行。
# 这一步必须放在切片之前：旧版没有它，hits[a.start:] 对 dict 抛 KeyError 当场崩。
from_doc = isinstance(hits, dict)
if from_doc:
    hits = _rows_from_doc(a.audit, idx)

if a.verdict:
    hits = [h for h in hits if h.get("verdict") == a.verdict]

picked = hits[a.start:]
tiles, used = [], set()
for h in picked:
    if len(tiles) >= a.n:
        break
    if "A" in h and "page" in h:
        # 优先按 key 去重（同一页同一行多列用 #2 区分，不能靠 int(y0) 合并丢列）
        key = h.get("key") or (h["page"], round(float(h["y0"]), 1))
        if key in used:
            continue
        used.add(key)
        p = page_image(h["page"], a.pages)
        if not p:
            # 页图缺失也是「定位失败」的一种，同样用 skipped 的待遇：报到 stderr。
            # **只在 dict 输入时喊**：audit 老用法的 stdout/出图必须逐字节不变（有回归用例），
            # 而它本来就走这条 continue——那是既有行为，不在本次修复范围内。
            if from_doc:
                sys.stderr.write("  ！缺页图 %s，跳过 %s\n"
                                 % (h["page"], h.get("key") or h["page"]))
            continue
        img = Image.open(p).convert("RGB")
        crop = img.crop((max(0, int(h["x0"]) - 8), max(0, int(h["y0"]) - 6),
                         min(img.width, int(h["x1"]) + 8), min(img.height, int(h["y1"]) + 6)))
        tiles.append(({"tag": "%s | %s" % (h["A"][:34], h["B"][:34]),
                       "verdict": h.get("verdict", "?")}, h["page"], crop))
        continue
    target = h["wrong"]
    found = None
    for name, L in idx:
        if target in L["t"] and (name, int(L["y0"])) not in used:
            found = (name, L)
            break
    if not found:
        continue
    name, L = found
    p = page_image(name, a.pages)
    if not p:
        continue
    used.add((name, int(L["y0"])))
    img = Image.open(p).convert("RGB")
    crop = img.crop((max(0, int(L["x0"]) - 8), max(0, int(L["y0"]) - 6),
                     min(img.width, int(L["x1"]) + 8), min(img.height, int(L["y1"]) + 6)))
    tiles.append((h, name, crop))

W = max((t[2].width for t in tiles if t[2]), default=1200)
rowh = [t[2].height if t[2] else 40 for t in tiles]
pad = 8
has_tag = any("tag" in t[0] for t in tiles)
labelh = 52 if has_tag else 26
H = sum(r + labelh + pad for r in rowh) + pad * 2
canvas = Image.new("RGB", (W + 120, H), "white")
dr = ImageDraw.Draw(canvas)
y = pad
for i, (h, name, crop) in enumerate(tiles):
    if "tag" in h:
        dr.text((10, y + 4), "%d) [%s]" % (i + 1, h["verdict"]), fill="red")
        dr.text((120, y + 4), h["tag"], fill="#333")
        dr.text((10, y + 26), "↓ 原图此行", fill="#999")
    else:
        dr.text((10, y + 4), "%d) %s→%s" % (i + 1, h["wrong"], h["right"]), fill="red")
    if crop:
        canvas.paste(crop, (110, y + (labelh - 20 if has_tag else labelh)))
    else:
        dr.text((110, y + labelh), "[未定位到原图]", fill="blue")
    y += labelh + rowh[i] + pad
canvas.save(a.out)
print("写出 %s（%d 条，%dx%d）" % (a.out, len(tiles), canvas.width, canvas.height))
for i, (h, name, crop) in enumerate(tiles):
    if "tag" in h:
        print("  %2d) [%s] %s" % (i + 1, h["verdict"], h["tag"]))
    else:
        print("  %2d) %-6s→%-6s  %s" % (i + 1, h["wrong"], h["right"], name or "?"))
