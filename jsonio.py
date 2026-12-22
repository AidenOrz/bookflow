"""jsonio — 统一的 JSON 读写小工具。

直接写 json.load(open(...)) 在 Windows 上会长期占用文件句柄（测试里表现为
ResourceWarning，生产里表现为想删除/覆盖文件时报 PermissionError）。
这里统一用 with 包一层，顺便把缩进/非 ASCII 的设置收敛到一处。
"""
import json
import os
import threading
import time


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _tmp_path(path):
    return "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())


def _replace_retry(tmp, path, retries=10):
    """Windows 下并发 os.replace 同一目标文件会瞬时触发 PermissionError，短退避重试。"""
    for attempt in range(retries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if os.name != "nt" or attempt >= retries - 1:
                raise
            time.sleep(0.005 * (attempt + 1))


def write(path, obj, indent=None):
    """写 JSON。先落唯一临时文件再 rename，避免并发冲突或中途崩溃留下半个文件。"""
    tmp = _tmp_path(path)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=indent)
        _replace_retry(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def write_text(path, text):
    tmp = _tmp_path(path)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        _replace_retry(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
