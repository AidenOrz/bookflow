"""page_id — 全仓统一的页号、页名、页图与页级 JSON 路径解析。

设计目标（单一事实源）：
1. 显式区分「1 基真实文件页号」（`file_page_no`，严格认 `p-NNN.png`）与通用数字提取
   （`page_no`，用于 `pdftoppm` 等产出命名对齐），彻底隔离于去重后的 0 基数组下标 `idx`。
2. 统一兼容 `pdftoppm` 在不同页数书上的补零差异（`p-1.png` / `p-001.png` / `p-0001.png`）。
"""
from __future__ import annotations

import glob
import os
import re

_STRICT_PAGE_RE = re.compile(r"p-0*(\d+)\.png")
_STRICT_JSON_RE = re.compile(r"p-0*(\d+)\.png\.json$")
_ANY_DIGITS_RE = re.compile(r"(\d+)")


def page_no(name: str | int | None) -> int | None:
    """从页名/页级 JSON 名/整数提取 1 基页号（如 `p-004.png.json` -> 4）；取不到返回 None。"""
    if name is None or isinstance(name, bool):
        return None
    if isinstance(name, int):
        return name if name >= 0 else None
    m = _ANY_DIGITS_RE.search(str(name))
    return int(m.group(1)) if m else None


def file_page_no(name: str | None) -> int | None:
    """严格从生产端标准文件名 `p-NNN.png` 提取 1 基真实文件页号；非标准页名返回 None。"""
    if not isinstance(name, str) or not name:
        return None
    m = _STRICT_PAGE_RE.search(name)
    return int(m.group(1)) if m else None


def page_name(page: int | str | None) -> str | None:
    """把页码归一成标准页名（`53` -> `"p-053.png"`）；已是页名或非数字串原样返回。"""
    if page is None or isinstance(page, bool):
        return None
    if isinstance(page, int) or (isinstance(page, str) and page.isdigit()):
        return "p-%03d.png" % int(page)
    return str(page)


def norm_page_name(name: str | None) -> str | None:
    """把 `p-15.png` / `p-00015.png.json` 归一到 `p-015.png`；非 `p-NNN.png` 原样返回。"""
    if not name:
        return name
    m = _STRICT_PAGE_RE.search(name)
    return ("p-%03d.png" % int(m.group(1))) if m else name


def page_sort_key(name: str) -> tuple[int, int, str]:
    """页级文件名自然数值排序键（p-9 < p-10 < p-1000；无页号排在末尾按字典序）。"""
    base = os.path.basename(name or "")
    no = page_no(base)
    return (0, no, base) if no is not None else (1, 0, base)


def page_jsons(directory: str) -> list[str]:
    """返回目录下按自然数值页序排列的页级 JSON 文件名（仅 `*.png.json`），目录不存在或不可读返回 []。"""
    if not directory or not os.path.isdir(directory):
        return []
    try:
        return sorted(
            (f for f in os.listdir(directory) if f.lower().endswith(".png.json")),
            key=page_sort_key,
        )
    except OSError:
        return []


def page_json_path(ocr_dir: str, page: int | str | None) -> str | None:
    """页名/页码 -> OCR 页级 JSON 路径。兼容 `p-015.png.json` / `p-15.png.json` / `p-00015.png.json`。"""
    if page is None or not ocr_dir:
        return None
    pn = page_name(page)
    base = os.path.basename(pn or "")
    m = _ANY_DIGITS_RE.search(base)
    nums: list[str] = []
    if m:
        val = int(m.group(1))
        nums = ["%03d" % val, "%d" % val]
    for n in nums:
        p = os.path.join(ocr_dir, "p-%s.png.json" % n)
        if os.path.exists(p):
            return p
    if nums:
        want = int(nums[0])
        for p in sorted(glob.glob(os.path.join(ocr_dir, "p-*.png.json"))):
            mm = _STRICT_JSON_RE.search(os.path.basename(p))
            if mm and int(mm.group(1)) == want:
                return p
    return None


def page_image_path(pages_dir: str, page: int | str | None) -> str | None:
    """页名/页码 -> `pages/` 下真实存在的页图 PNG 路径（容忍补零位数不同）。找不到返回 None。"""
    if page is None or not pages_dir:
        return None
    if isinstance(page, int) or (isinstance(page, str) and page.isdigit()):
        name = page_name(page) or ""
    else:
        name = os.path.basename(str(page or ""))
        if name and not name.lower().endswith(".png"):
            name += ".png"
    if not name:
        return None
    direct = os.path.join(pages_dir, name)
    if os.path.exists(direct):
        return direct
    want = page_no(name)
    if want is None or not os.path.isdir(pages_dir):
        return None
    try:
        entries = sorted(os.listdir(pages_dir))
    except OSError:
        return None
    for f in entries:
        if f.lower().endswith(".png") and page_no(f) == want:
            return os.path.join(pages_dir, f)
    return None


def page_image_index(work: str | None = None, *, pages_dir: str | None = None) -> dict[int, str]:
    """`<work>/pages/`（分层布局为 `<work>/work/pages/`）下页图的 `{文件页号: 文件名}` 索引。"""
    idx: dict[int, str] = {}
    if pages_dir is not None:
        d = pages_dir
    elif work:
        import paths
        d = paths.pages_dir(work)
    else:
        d = ""
    if not d or not os.path.isdir(d):
        return idx
    try:
        entries = sorted(os.listdir(d))
    except OSError:
        return idx
    for f in entries:
        if not f.lower().endswith(".png"):
            continue
        no = page_no(f)
        if no is not None:
            idx.setdefault(no, f)
    return idx
