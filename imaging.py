"""imaging — 与界面无关的页图/行切片图裁剪与安全路径解析。"""
from __future__ import annotations

import io
import os
import sys
from typing import Any, Sequence

import jsonio
import page_id
import pagedoc
import paths
import runtime_guard
from bookflow_lib.sources import resolve_for_run
from bookflow_lib.textlayer_ops import MINERU_DIRS, OCR_DIRS, TEXTLAYER_DIR
from decisions_core.schema import page_path


def safe_rel(base: str, rel: str) -> str | None:
    """把相对路径解析到 base 之内；越界或含绝对前缀/盘符时返回 None。"""
    if not rel:
        return None
    rel_s = str(rel).replace("\\", "/")
    if rel_s.startswith("/") or ":" in rel_s:
        return None
    p = os.path.abspath(os.path.join(base, rel_s))
    try:
        if os.path.commonpath([p, os.path.abspath(base)]) != os.path.abspath(base):
            return None
    except ValueError:
        return None
    return p


def resolve_crop_dirs(run_root: str, *, prefer_src: str = "") -> tuple[tuple[str, ...], str]:
    """按选源口径解析裁图候选 OCR 目录序列，返回 `(search_dirs, warn_msg)`。

    正常路径遵循 `resolve_for_run` 的 `text_layer=only/off/verify` 隔离与历史 MinerU
    补充规则；仅在选源流程抛出未预期异常时启用常量顺序兜底并返回非空告警文本。
    """
    search_dirs: list[str] = []
    warn = ""
    tl_mode = "verify"
    try:
        res = resolve_for_run(run_root)
        tl_mode = res.text_layer_mode
        if res.ok:
            if res.chosen_name:
                search_dirs.append(res.chosen_name)
            search_dirs.extend(res.candidates)
            if tl_mode != "only" and "ocr_mineru" not in search_dirs:
                search_dirs.append("ocr_mineru")
        elif res.is_error_fallback:
            warn = "选源失败，已退回 textlayer_ops 常量顺序：%s" % (
                res.error.splitlines()[0] if res.error else "选源失败"
            )
            runtime_guard.warn_fallback("imaging.resolve_crop_dirs", warn)
            sys.stderr.write("警告：" + warn + "\n")
            fallback = MINERU_DIRS if res.uses_mineru else OCR_DIRS
            for dname in fallback:
                if dname not in search_dirs:
                    search_dirs.append(dname)
        else:
            search_dirs.extend(res.candidates)
            if tl_mode != "only" and "ocr_mineru" not in search_dirs:
                search_dirs.append("ocr_mineru")
    except (SystemExit, Exception) as e:
        warn = "选源失败，已退回 textlayer_ops 常量顺序：%s" % (
            str(e).splitlines()[0] if str(e) else type(e).__name__
        )
        runtime_guard.warn_fallback("imaging.resolve_crop_dirs", warn)
        sys.stderr.write("警告：" + warn + "\n")
        for dname in ("ocr_layout", "ocr_merged", "ocr_mineru", "ocr_text", "ocr_fix", "ocr"):
            if dname not in search_dirs:
                search_dirs.append(dname)

    if prefer_src and os.path.basename(os.path.normpath(str(prefer_src))):
        ps = os.path.basename(os.path.normpath(str(prefer_src)))
        blocked = (not warn) and (
            (tl_mode == "only" and ps != TEXTLAYER_DIR)
            or (tl_mode == "off" and ps == TEXTLAYER_DIR)
        )
        if not blocked:
            search_dirs = [ps] + [s for s in search_dirs if s != ps]
    return tuple(dict.fromkeys(search_dirs)), warn


def find_line_for_crop(
    work_dir: str,
    page_name: str,
    y0: Any,
    search_dirs: Sequence[str],
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]] | None:
    """在有序候选目录中定位 y0 最接近的目标行，返回 `(line, lines, doc)` 或 None。"""
    try:
        target_y = float(y0)
    except (TypeError, ValueError):
        return None

    best_match: tuple[float, dict[str, Any], list[dict[str, Any]], dict[str, Any]] | None = None
    for src_dir in search_dirs:
        d = os.path.join(work_dir, src_dir)
        if not os.path.isdir(d):
            continue
        try:
            lp = page_path(d, page_name)
        except Exception:
            lp = None
        if not lp:
            continue
        try:
            cand_doc = jsonio.read(lp)
        except (ValueError, OSError):
            continue
        best = None
        bestd = None
        for ln in (cand_doc.get("lines") or []):
            try:
                d0 = abs(float(ln.get("y0", 0)) - target_y)
            except (TypeError, ValueError):
                continue
            if bestd is None or d0 < bestd:
                best, bestd = ln, d0
        if best is not None and bestd is not None and bestd <= 2.0:
            if best_match is None or bestd < best_match[0]:
                best_match = (bestd, best, cand_doc.get("lines") or [], cand_doc)
            if bestd <= 0.05:
                break
    if best_match is None:
        return None
    return best_match[1], best_match[2], best_match[3]


def render_line_crop(
    img_path: str,
    line: dict[str, Any],
    lines: list[dict[str, Any]],
    doc: dict[str, Any],
    *,
    height: Any = None,
    pad: int = 8,
    context: int = 5,
) -> tuple[bytes | None, str]:
    """根据已定位的 OCR 行与上下文行裁出带高亮框的 PNG 字节流。"""
    from PIL import Image, ImageDraw

    try:
        im = Image.open(img_path)
    except OSError as e:
        return None, "打不开页图：%s" % e
    try:
        x0 = float(line.get("x0") or 0)
        x1 = float(line.get("x1") or im.width)
        ly0 = float(line.get("y0") or 0)
        ly1 = float(line.get("y1") or (ly0 + 40))
    except (TypeError, ValueError):
        return None, "行坐标不是数字"

    ordered: list[tuple[float, float, dict[str, Any]]] = []
    for ln in lines:
        try:
            ordered.append((float(ln.get("y0") or 0), float(ln.get("y1") or 0), ln))
        except (TypeError, ValueError):
            continue
    ordered.sort(key=lambda t: t[0])
    try:
        idx = next(i for i, t in enumerate(ordered) if t[2] is line)
    except StopIteration:
        idx = None

    top, bot = ly0, ly1
    if idx is not None and context:
        lo = max(0, idx - context)
        hi = min(len(ordered) - 1, idx + context)
        top = min(top, ordered[lo][0])
        bot = max(bot, ordered[hi][1])

    im_w, im_h = im.size
    if pagedoc.producer_name(doc) == "mineru":
        # 伪行是按块高等分的，目标字可能实际落在块内另一行。
        cx, cy = (x0 + x1) / 2, (ly0 + ly1) / 2
        boxes = (
            r for r in (doc.get("regions") or [])
            if r["x0"] <= cx <= r["x1"] and r["y0"] <= cy <= r["y1"]
            and r["y1"] - r["y0"] <= 0.45 * im_h
        )
        box = min(boxes, key=lambda r: (r["x1"] - r["x0"]) * (r["y1"] - r["y0"]), default=None)
        if box:
            top, bot = min(top, box["y0"]), max(bot, box["y1"])

    top = max(0, int(top) - pad)
    bot = min(im_h, int(bot) + pad)
    if height:
        try:
            h = max(20, int(float(height)))
            if h < bot - top:
                bot = top + h
        except (TypeError, ValueError):
            pass

    if idx is not None and context:
        left: float = 0.0
        right: float = float(im_w)
        for _a, _b, ln in ordered[max(0, idx - context):idx + context + 1]:
            try:
                left = min(left, float(ln.get("x0") or 0))
                right = max(right, float(ln.get("x1") or im_w))
            except (TypeError, ValueError):
                continue
        left_i = max(0, int(left) - 40)
        right_i = min(im_w, int(right) + 40)
    else:
        left_i = max(0, int(x0) - 40)
        right_i = min(im_w, int(x1) + 40)

    if right_i <= left_i or bot <= top:
        return None, "裁剪区域为空"

    crop = im.crop((left_i, top, right_i, bot))
    try:
        draw = ImageDraw.Draw(crop)
        ry0 = int(ly0) - top - pad
        ry1 = int(ly1) - top + pad
        draw.rectangle(
            [0, max(0, ry0), crop.width - 1, min(crop.height - 1, ry1)],
            outline=(47, 107, 240), width=2,
        )
    except Exception:
        pass
    scale = 2 if crop.width < 900 else 1
    if scale > 1:
        resampling = getattr(Image, "Resampling", Image).LANCZOS
        crop = crop.resize((crop.width * scale, crop.height * scale), resampling)
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    return buf.getvalue(), ""


def crop_png(
    run_root: str,
    page: Any,
    y0: Any,
    height: Any = None,
    pad: int = 8,
    context: int = 5,
    prefer_src: str = "",
) -> tuple[bytes | None, str]:
    """按行 y0 从页图裁一条。找不到页图/页 JSON/行，返回 None + 原因。"""
    try:
        from PIL import Image, ImageDraw  # noqa: F401
    except ImportError:
        return None, "缺少 Pillow，无法裁图"

    work = paths.work_dir(run_root)
    pages = os.path.join(work, "pages")
    raw_page = str(page or "").replace("\\", "/")
    if "/" in raw_page or ":" in raw_page:
        return None, "找不到页图 %s" % raw_page
    name = os.path.basename(raw_page)
    if not name.lower().endswith(".png"):
        name += ".png"
    if not safe_rel(pages, name):
        return None, "找不到页图 %s" % name
    img_p = page_id.page_image_path(pages, name)
    if not img_p:
        return None, "找不到页图 %s" % name

    search_dirs, warn = resolve_crop_dirs(run_root, prefer_src=prefer_src)
    hit = find_line_for_crop(work, name, y0, search_dirs)
    if hit is None:
        return None, "页内 y0=%s 附近没有行" % y0
    line, lines, doc = hit
    data, err = render_line_crop(
        img_p, line, lines, doc, height=height, pad=pad, context=context
    )
    if data is None:
        return None, err
    return data, warn


def page_png(run_root: str, page: Any, box: Any = None) -> tuple[bytes | None, str]:
    """返回整页或指定矩形区域的页图 PNG 字节流。"""
    try:
        from PIL import Image
    except ImportError:
        return None, "缺少 Pillow"

    work = paths.work_dir(run_root)
    pages = os.path.join(work, "pages")
    raw_page = str(page or "").replace("\\", "/")
    if "/" in raw_page or ":" in raw_page:
        return None, "找不到页图"
    name = os.path.basename(raw_page)
    rel_name = name if name.lower().endswith(".png") else (name + ".png")
    if not safe_rel(pages, rel_name):
        return None, "找不到页图"
    p = page_id.page_image_path(pages, rel_name)
    if not p or not os.path.exists(p):
        return None, "找不到页图"
    try:
        im_out: Image.Image = Image.open(p)
    except OSError as e:
        return None, "打不开页图：%s" % e
    if box:
        try:
            b = [int(float(x)) for x in str(box).split(",")]
            if len(b) == 4:
                im_out = im_out.crop((
                    max(0, b[0]), max(0, b[1]),
                    min(im_out.width, b[2]), min(im_out.height, b[3]),
                ))
        except (TypeError, ValueError):
            pass
    buf = io.BytesIO()
    im_out.save(buf, format="PNG")
    return buf.getvalue(), ""
