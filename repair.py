"""bookflow.repair — 补识别失败的行（OCR 查漏补缺）。

问题现象：一行的检测框完全正确（横跨整行、高度正常），但识别结果只吐出
1~3 个乱字（如「和垒」「器采器使」），导致整行正文丢失。

根因：RapidOCR 整页识别时，识别阶段会把同一批次的多个行裁片按最长者补齐
宽度再送模型。异常长的行会被压扁，模型退化成输出几个无意义字符。
同样的裁片单独送识别则完全正确（实测 6/6 复原）。

对策：按"认出字数 / 应有字数"找出可疑行，把该行单独裁出、单独识别，拼回。

用法：
  python repair.py --src ./ocr --pages ./pages --dst ./ocr_fix
非可疑行原样复制，可反复运行。
"""
import json, glob, argparse, statistics, re
import os
import numpy as np
from PIL import Image
try:
    from rapidocr import RapidOCR
except ImportError:
    RapidOCR = None
import jsonio
import pagedoc
import stdio

SUSPECT = 0.62        # 认出比例低于此值视为失败行
ACCEPT = 0.70         # 重识别结果需达到应有字数的此比例才采纳
LOW_CONF_SCORE = 0.85   # 置信度低于此值且非单字行尝试带留白重识别
LOW_CONF_PAD = 12       # 低置信行重识别的四周留白（px）
LOW_CONF_GAIN = 0.08    # 重识别置信度必须显著高于原置信度才采纳
LOW_CONF_MIN_ELEN = 2   # 低置信重识别要求的最小视觉长度

# 页级 JSON 的来由标记。repair 是"在 OCR 结果上做单行重识别"，产出仍属 OCR 家族，
# 所以 producer.name 用 rapidocr-repair 而不是 rapidocr——下游据此知道这一版
# 经过补识别，排查"某页为什么和 ocr/ 不一样"时不必再猜。
PRODUCER_NAME = "rapidocr-repair"


def rapidocr_version():
    """RapidOCR 版本；取不到返回 None（producer.version 允许为 null）。"""
    try:
        import importlib.metadata as md
        return md.version("rapidocr")
    except Exception:
        return None


# 视觉长度必须与 layout.py 同口径：repair 的 SUSPECT 阈值比较的是
# "认出的字 / 应有的字"，而"应有字数"来自 layout 那套长度口径。
# 旧版本地实现把全角标点也算 1.0 字宽（layout 算 0.55），
# 一条「《高僧传》卷五」在两处能差 20%，同一行会在不同阶段被判成不同长度。
from layout import elen  # noqa: E402


def _page_image(pages_dir, name):
    """页名 -> pages/ 里真实存在的页图（容忍补零位数不同）。没有就抛 OSError。

    与 run_layout / make_review 同一口径：pdftoppm 不补零（9 页的书出 p-1.png），
    而页级 JSON 一律叫 p-001.png。三个模块各自拼名字就会各自在小书上崩。
    """
    p = os.path.join(pages_dir, name)
    if os.path.exists(p):
        return p
    m = re.search(r"(\d+)", os.path.basename(name or ""))
    if m and os.path.isdir(pages_dir):
        want = int(m.group(1))
        for f in sorted(os.listdir(pages_dir)):
            mm = re.search(r"(\d+)", f)
            if f.lower().endswith(".png") and mm and int(mm.group(1)) == want:
                return os.path.join(pages_dir, f)
    return p          # 交给 Image.open 抛原生的 FileNotFoundError，别吞


def median_char_width(files):
    """长行的中位字宽（px）。**没有样本时返回 None，不抛**。

    空样本不是"不可能事件"：目录页、整页插图、纯扫描件的行高/行宽全都不满足
    条件，一本书前几十页全中招时会一个样本都收不到。旧版直接 statistics.median([])
    → StatisticsError: no median for empty data，函数自己的返回值约定都还没机会生效。
    这里改成返回 None，由调用方决定是报错退出还是降级。
    """
    ws = []
    for f in files:
        d = jsonio.read(f)
        W = d["w"]
        for L in d["lines"]:
            n = elen(L["t"])
            if n >= 10 and L["x1"] - L["x0"] > 0.55 * W:
                ws.append((L["x1"] - L["x0"]) / n)
    if not ws:
        return None
    return statistics.median(ws)


def _ocr_crop(ocr, img, x0, y0, x1, y1, W, H):
    """裁出指定区域并调用 ocr，返回 (识别文本, 平均置信度或None)。"""
    crop = img.crop((max(0, int(x0)), max(0, int(y0)),
                     min(W, int(x1)), min(H, int(y1))))
    r = ocr(np.array(crop))
    if r is None:
        return "", None
    txts = getattr(r, "txts", None) or []
    new = "".join(txts)
    scores = list(getattr(r, "scores", None) or [])
    new_score = (sum(float(s) for s in scores) / len(scores)) if scores else None
    return new, new_score


def repair_page(d, open_image, ocr, cw, page=""):
    """对单页 JSON 执行补识别（长行低字数比 + 低置信度带留白重识别）。返回改动行数。"""
    W, H = d["w"], d["h"]
    img = None
    changed = 0
    for L in d.get("lines") or []:
        w, h = L["x1"] - L["x0"], L["y1"] - L["y0"]
        n = elen(L["t"])
        if n == 0 or h <= 0 or w <= 0:
            continue
        if w > 0.5 * W:
            expect = w / cw
            if n < SUSPECT * expect:
                if img is None:
                    img = open_image()
                new, new_score = _ocr_crop(ocr, img, L["x0"], L["y0"], L["x1"], L["y1"], W, H)
                if elen(new) >= ACCEPT * expect and elen(new) > n * 1.2:
                    print("  %-16s y=%5d  认出%2.0f/应有%2.0f | %-12s -> %s"
                          % (page, L["y0"], n, expect, L["t"][:12], new[:44]))
                    L["t"] = new
                    if new_score is not None:
                        L["s"] = round(new_score, 4)
                    changed += 1
                    continue
        old_score = float(L.get("s", 1.0))
        if old_score < LOW_CONF_SCORE and n >= LOW_CONF_MIN_ELEN:
            if img is None:
                img = open_image()
            new, new_score = _ocr_crop(
                ocr, img,
                L["x0"] - LOW_CONF_PAD, L["y0"] - LOW_CONF_PAD,
                L["x1"] + LOW_CONF_PAD, L["y1"] + LOW_CONF_PAD,
                W, H,
            )
            new_n = elen(new)
            if (new and new != L["t"] and new_score is not None
                    and new_score > old_score + LOW_CONF_GAIN
                    and max(1.0, 0.6 * n) <= new_n <= max(n + 2.0, 1.5 * n)):
                print("  %-16s y=%5d  低置信 %.2f->%.2f | %-12s -> %s"
                      % (page, L["y0"], old_score, new_score, L["t"][:12], new[:44]))
                L["t"] = new
                L["s"] = round(new_score, 4)
                changed += 1
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="ocr")
    ap.add_argument("--pages", default="pages")
    ap.add_argument("--dst", default="ocr_fix")
    ap.add_argument("--device", default="auto", choices=["auto", "cpu", "dml", "cuda"])
    ap.add_argument("--dry", action="store_true", help="只报告不写文件")
    ap.add_argument("--force", action="store_true",
                    help="兼容 bookflow 的 --force 透传（本脚本总是全量重算，无需额外处理）")
    a = ap.parse_args()

    files = sorted(glob.glob(os.path.join(a.src, "*.json")))
    if not files:
        raise SystemExit("源目录没有页级 JSON：%s（先跑 ocr 阶段）" % a.src)
    cw = median_char_width(files)
    if not cw:
        raise SystemExit("找不到足够的长行来估计字宽（%s），无法判断可疑行。\n"
                         "  多半是源目录里没有正文页（只有目录/插图/空白页），或 --src 指错了。"
                         % a.src)
    print("正文字符宽度 %.1f px ｜ 扫描 %d 页 ｜ 可疑阈值 %.2f" % (cw, len(files), SUSPECT))

    if RapidOCR is None:
        raise SystemExit("repair 需要 rapidocr：pip install rapidocr")

    params = {}
    if a.device in ("dml", "auto"):
        import onnxruntime as ort
        if "DmlExecutionProvider" in ort.get_available_providers():
            params = {"EngineConfig.onnxruntime.use_dml": True}
    ocr = RapidOCR(params=params)

    os.makedirs(a.dst, exist_ok=True)
    n_fix = n_page = 0
    for f in files:
        d = jsonio.read(f)
        page = os.path.basename(f).replace(".json", "")
        changed = repair_page(
            d,
            lambda p=page: Image.open(_page_image(a.pages, p)).convert("RGB"),
            ocr,
            cw,
            page=page,
        )
        if changed:
            n_fix += changed
            n_page += 1
        if not a.dry:
            # 只**新增**字段，其余（name/w/h/lines/region/regions）原样带过去。
            # producer 在这里必须改写：这份数据的内容已经被 repair 改过，
            # 再标 rapidocr 就是谎报来由。上一手的来源记到 upstream_producer，
            # 否则「这页原文是哪个模型认的」这条线索就永久丢了。
            # 已存在 upstream_producer 时以它为准（重复跑 repair 不冲掉源头）。
            prev = d.get("upstream_producer") or d.get("producer")
            extra = {"upstream_producer": prev} if prev else {}
            pagedoc.stamp(d, pagedoc.producer(PRODUCER_NAME, rapidocr_version()),
                          **extra)
            pagedoc.write(os.path.join(a.dst, os.path.basename(f)), d)
    print("修复 %d 行，涉及 %d 页%s" % (n_fix, n_page, "（dry run，未写文件）" if a.dry else ""))


if __name__ == "__main__":
    stdio.utf8_stdio()
    main()
