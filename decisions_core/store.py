"""decisions_core.store — 裁决表的合并、校验、读写与跨进程文件锁。"""
from __future__ import annotations

import contextlib
import os
import threading
import time
from typing import Any

import jsonio

from .schema import (
    DEFAULT_MATCH,
    DEFAULT_SOURCE,
    LEVELS,
    SCHEMA_VERSION,
    STATUSES,
    VERDICTS,
    _norm_entry,
)


def revision_of(doc: dict[str, Any] | None) -> int:
    """读一份裁决表的 revision；缺失/非法一律当 0（老文件兼容，绝不因此报错）。

    这个值只回答「这份文件被人改过几次」，**不参与裁决语义**，所以坏了宁可当 0，
    也不能让一份没有 revision 的旧裁决表变得读不出来。
    """
    try:
        return max(0, int((doc or {}).get("revision") or 0))
    except (TypeError, ValueError):
        return 0


def bump(doc):
    """把文档的 revision 加一并返回新值。**每次落盘前调用**。"""
    n = revision_of(doc) + 1
    doc["revision"] = n
    return n


def merge(*objs):
    """按 key 合并多份裁决表，**后者覆盖前者**（同一条被重新裁决时以新为准）。

    每个参数可以是 decisions.json 的整份 dict，也可以直接是 decisions 列表——
    bookflow 的 decisions 阶段就是 `dec.merge(dec.read(dst), picked)` 这种形态。
    """
    merged = {}          # dict 保序：键首次出现的位置不变，值被后者整条替换
    source = dict(DEFAULT_SOURCE)
    match = dict(DEFAULT_MATCH)
    lease = {}
    for o in objs:
        if o is None:
            continue
        if isinstance(o, dict):
            entries = o.get("decisions") or []
            source.update(o.get("source") or {})
            match.update(o.get("match") or {})
            # 租约跟着**旧**文档走：decisions 阶段重跑是在"备料"，不是"交接"。
            # 不带上它的话，agent 正持有的锁会在一次 `bookflow.py decisions` 之后
            # 凭空消失，而对方只会在下一次写盘时发现锁没了——本项目最怕的静默变更。
            if isinstance(o.get("lease"), dict) and o["lease"] and not lease:
                lease = dict(o["lease"])
        else:
            entries = o
        for e in entries:
            e = _norm_entry(e)
            merged[e["key"]] = e
    out = {
        "version": SCHEMA_VERSION,
        "source": source,
        "match": match,
        "decisions": list(merged.values()),
    }
    if lease:
        out["lease"] = lease
    return out


def normalize(data):
    """补齐 schema 缺省字段。列表输入按 from_queue 处理（兼容直接喂队列文件）。"""
    if isinstance(data, list):
        from .sources import from_queue
        return from_queue(data)
    out = dict(data or {})
    try:
        out["version"] = int(out.get("version") or SCHEMA_VERSION)
    except (TypeError, ValueError):
        out["version"] = SCHEMA_VERSION
    src = dict(DEFAULT_SOURCE)
    src.update(out.get("source") or {})
    out["source"] = src
    m = dict(DEFAULT_MATCH)
    m.update(out.get("match") or {})
    out["match"] = m
    out["revision"] = revision_of(out)
    # lease 原样保留（只做形状检查，不补空值）：它是"现在谁在改"的协作状态，
    # normalize 的职责是补齐**裁决内容**的缺省字段，不是替租约编一个持有者。
    # 坏形状（不是 dict）直接丢掉——但绝不因此让整份裁决表读不出来。
    lease = out.get("lease")
    if isinstance(lease, dict) and lease:
        out["lease"] = dict(lease)
    else:
        out.pop("lease", None)
    out["decisions"] = [_norm_entry(e) for e in (out.get("decisions") or [])]
    return out


def validate(data):
    """检查 schema 基本约束，返回问题列表（空列表 = 通过）。

    apply_decisions 拿它当"宁可报错也不误改"的闸门：裁决表写错一个字段，
    与其静默跳过一条裁决（旧版正是静默丢了 #3/#18），不如直接停下让人看。
    """
    probs = []
    if not isinstance(data, dict):
        return ["顶层必须是对象"]
    if not isinstance(data.get("decisions"), list):
        return ["缺少 decisions 列表"]
    if not isinstance(data.get("match"), dict):
        probs.append("缺少 match 块")
    seen = set()
    for i, e in enumerate(data["decisions"]):
        where = "decisions[%d]" % i
        if not isinstance(e, dict):
            probs.append(where + " 不是对象")
            continue
        k = e.get("key")
        if not k:
            probs.append(where + " 缺 key")
        elif k in seen:
            probs.append(where + " key 重复：%s" % k)
        else:
            seen.add(k)
        if e.get("verdict") not in VERDICTS:
            probs.append(where + " verdict 非法：%r" % (e.get("verdict"),))
        if e.get("status") not in STATUSES:
            probs.append(where + " status 非法：%r" % (e.get("status"),))
        if e.get("level") not in LEVELS:
            probs.append(where + " level 非法：%r" % (e.get("level"),))
        if e.get("verdict") == "C" and not e.get("replacement"):
            probs.append(where + " verdict=C 但缺 replacement")
        if e.get("verdict") in ("A", "B", "?") and e.get("replacement") is not None:
            probs.append(where + " verdict=%s 时 replacement 必须为 null" % e.get("verdict"))
        for field in ("by", "at"):
            if e.get(field) is not None and not isinstance(e.get(field), str):
                probs.append(where + " %s 必须是字符串：%r" % (field, e.get(field)))
        if e.get("history") is not None:
            if not isinstance(e.get("history"), list):
                probs.append(where + " history 必须是数组")
            else:
                for hi, h in enumerate(e["history"]):
                    if not isinstance(h, dict):
                        probs.append(where + " history[%d] 必须是对象" % hi)
                    elif h.get("verdict") not in VERDICTS:
                        probs.append(where + " history[%d] verdict 非法：%r" % (hi, h.get("verdict")))
    lease = data.get("lease")
    if lease is not None and not isinstance(lease, dict):
        probs.append("lease 必须是对象")
    return probs


def load_any_list_as_queue(items):
    """给 read() 兜底用：列表文件按内容猜来源（旧文件可能直接是 disagree/queue）。"""
    from .sources import from_audit, from_disagree, from_queue, guess_kind

    kind = guess_kind(items)
    if kind == "disagree":
        return from_disagree(items)
    if kind == "audit":
        return from_audit(items, None, "")
    return from_queue(items)


def read(path: str) -> dict[str, Any]:
    """读 decisions.json（统一走 jsonio）。文件里直接是队列列表时按旧队列格式转换。"""
    data = jsonio.read(path)
    if isinstance(data, list):
        return load_any_list_as_queue(data)
    return normalize(data)


def _decision_signature(doc):
    """只比较「人能看到的内容」：每条 key/A/B/verdict/replacement/status。

    用来判断这次写盘是不是**真的有变化**。不能整份比 JSON——note/level 这类字段
    由生成端刷新时本来就会变，那不算「有人改过」。
    """
    return [(e.get("key"), e.get("A"), e.get("B"),
             e.get("verdict"), e.get("replacement"), e.get("status"))
            for e in (doc.get("decisions") or [])]


def write(path: str, data: dict[str, Any] | list[Any], keep_lease: bool = True) -> dict[str, Any]:
    """写 decisions.json（统一走 jsonio：先落 .tmp 再 rename，中途崩溃不留半个文件）。

    revision 的语义是「**内容**被人改过几次」，所以：

    * 磁盘上已有同一份内容 -> 保留旧 revision，文件逐字节不变（幂等）；
    * 内容真的变了 -> revision +1。
    """
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    doc = normalize(data)
    # 关掉 normalize 给的那个值，改由「与磁盘上的内容是否相同」决定
    doc["revision"] = 0
    old = None
    try:
        old = normalize(jsonio.read(path))
    except (ValueError, OSError):
        old = None                      # 文件不存在/坏了：当成新文件（revision 从 1 起）
    if old is not None and _decision_signature(old) == _decision_signature(doc):
        doc["revision"] = revision_of(old)
    else:
        doc["revision"] = revision_of(old) + 1
    if keep_lease and "lease" not in doc and old is not None \
            and isinstance(old.get("lease"), dict) and old["lease"]:
        doc["lease"] = dict(old["lease"])
    jsonio.write(path, doc, indent=1)
    return doc


def counts(doc):
    """按 verdict 统计条目数（给命令行回显/测试用）。"""
    out = {}
    for e in doc.get("decisions") or []:
        out[e["verdict"]] = out.get(e["verdict"], 0) + 1
    return out


# ---------------------------------------------------------------------------
# 跨进程 + 进程内读写锁（CLI 与 WebUI 共用同一份串行保护）
# ---------------------------------------------------------------------------

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


def _thread_lock_for(path):
    key = os.path.abspath(path)
    with _THREAD_LOCKS_GUARD:
        lk = _THREAD_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _THREAD_LOCKS[key] = lk
        return lk


class LockTimeout(TimeoutError):
    """等裁决表锁超时。

    **单独一个类型**而不是裸 `TimeoutError`：调用方（WebUI 路由 / CLI）要能一眼
    把"另一进程正占着锁、等 10 秒没等到"和"代码里某个 `timeout=` 超时"分开，
    并把它翻成 409/2（可以等一等再试）而不是 500（后端异常）。
    继承 `TimeoutError` 是为了不破坏已有的 `except TimeoutError` 写法。
    """


@contextlib.contextmanager
def locked(path, timeout=10.0, stale_seconds=60.0):
    """对裁决表路径加「线程互斥 + 原子锁文件」跨进程锁。"""
    ap = os.path.abspath(path)
    os.makedirs(os.path.dirname(ap), exist_ok=True)
    lock_path = ap + ".lock"
    tlk = _thread_lock_for(ap)
    with tlk:
        deadline = time.monotonic() + float(timeout)
        fd = None
        while True:
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, ("%d\n%d\n" % (os.getpid(), int(time.time()))).encode("ascii"))
                except OSError:
                    pass
                break
            except FileExistsError:
                try:
                    age = time.time() - os.path.getmtime(lock_path)
                    if age > float(stale_seconds):
                        os.remove(lock_path)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise LockTimeout("等待裁决表锁超时（%s）：可能另一进程正占用；"
                                      "这不是数据问题，稍后重试即可" % lock_path)
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                if fd is not None:
                    os.close(fd)
            except OSError:
                pass
            try:
                os.remove(lock_path)
            except OSError:
                pass
