#!/usr/bin/env python
"""lease — decisions.json 的人机协同状态块 + 交接锁（租约）。

## 为什么需要它（实测依据，不是推测）

第二版的并发保护只解决了「同时写」的原子性：POST /decisions 必须带 base_revision，
不一致就 409 且一个字节不写（见 webui/API.md §4）。但它回答不了**现在谁在改**：

* 人打开校对页、agent 同时在跑批，双方都会拿到 409，然后各自刷新重试——形成拉锯。
  双方都不知道对面是谁、还要多久、改哪一批。实测 lacan 的人工队列有 1515 条
  （问号 716 / A 505 / B 294，revision 2），一个人不可能一口气过完，这个拉锯是
  必然发生的，不是边缘情况。
* 裁决表里**没有任何归属信息**：实测 `runs/lacan/review/decisions.json` 的 1515 条
  条目字段集合恰好是 A/B/key/level/note/page/replacement/status/verdict/y0 十个键，
  事后无法区分「这条是人判的还是模型判的」。审计、复盘都因此无从执行，而
  PROMPTS.md「同一处被改了两次 → 停，转 L3」这条停止条件更是完全没法落地：
  同一处到底被谁改过两次，文件里查不到。

所以这里在 decisions.json 顶层加一个**可选** lease 块：

    lease: {owner, role, token, since, expires, ttl_minutes, keys, took_over_from}

**没有 lease 块 = 本模块出现之前的行为，一字不变**（这是硬约束：仓库里三本旧书的
裁决表都还没有这个块，它们必须照旧可读可写）。

## 为什么租约不能推动 revision

revision 的语义是「**裁决内容**被人改过几次」（见 decisions.write 的 docstring）：
它是并发闸门，不是版本号。租约只是协作状态，领一次锁就等于「内容改了一版」的话，
所有拿着旧 revision 的页面会立刻失效——那正是本模块要消除的拉锯。

技术上不需要额外做任何事：`decisions.write()` 按 `_decision_signature`
（key/verdict/replacement/status）判断是否 +1，而租约只动顶层 lease 键，
所以天然不 +1。但这条是**接口约定**而不是实现巧合，所以 tests/test_lease.py 里
用「acquire 之后 revision 不变 + 裁决数组序列化逐字节不变」把它钉住。

## 过期租约的语义

`expires` 早于 now 的租约视为**无人持有**（不拦任何人），但 `state()` 必须如实报
`expired: true` 与原持有者——前端/CLI 才能说出「上一个持有者已超时」。
不能因为过期就把它从文件里删掉：那会让「谁曾经锁住这本书、锁到几点」这件事
从证据变成空白，而这正是事后复盘要的东西。它会在下一次 acquire/release 时才被覆盖。

时间一律是**本地 ISO 秒级**（`%Y-%m-%dT%H:%M:%S`），与 server._now() / manifest
同一口径。混入时区或微秒会让 since 与 expires 不可比，也会让「还有多少秒」这种
展示值在 JSON 里长得像另一套时间格式。

## 并发保护：本进程线程锁 + 跨进程锁文件

acquire/release/extend 都是「读—改—写」，所以三条都串行化在**两层**锁上：

* `_LOCK`（`threading.Lock`）：WebUI 是 ThreadingHTTPServer，两个标签页同时点
  「接管」必须一个赢一个输；
* `decisions.locked(path)`（`O_CREAT|O_EXCL` 锁文件 + 陈旧锁回收）：CLI 与 WebUI
  是两个进程，只靠线程锁挡不住「两边同时读到同一份 lease、各自算出赢家、后写者覆盖」。

（早期版本只有 `_LOCK`，跨进程窗口靠「最后一次写盘的人赢」兜着；2026-11-30 已补上
锁文件，本节记录的就是改完之后的行为。）租约是**协作提示**而不是鉴权：真正的裁决
写入互斥仍由 `revision` 闸门 + `decisions.submit()` 内的同一把锁负责。
"""
import argparse
import datetime
import json
import os
import sys
import threading
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import decisions as dec        # noqa: E402
import paths                   # noqa: E402
import runs                    # noqa: E402
import stdio                   # noqa: E402

# 默认租约时长（分钟）。90 分钟是按真实节奏定的：lacan 的 1515 条一人一天过不完，
# 但「一屏 20~40 条 + 中间去查原书」的一轮批次大致半小时到一小时，90 分钟留一轮
# 余量；再长就等于占着毛坑不拉屎，卡住 agent 的批量作业。
TTL_DEFAULT_MIN = 90

# role 只有两种。人不鉴权，所以这里**不是权限模型**：它只是让界面能说
# 「agent:claude 正在处理到 00:40」而不是「某人」。
ROLES = ("human", "agent")

TIME_FMT = "%Y-%m-%dT%H:%M:%S"

# 进程内的读—改—写互斥，见模块 docstring 的「已知局限」。
_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# 时间
# ---------------------------------------------------------------------------

def _parse_time(v):
    """ISO 时间串 -> datetime（naive 本地时间）；解析不出来返回 None。

    同时接受带微秒/带时区的写法：外部脚本（尤其是别的语言写的）很容易带上，
    为一个格式细节把整份租约判成「过期」是本项目最怕的静默出错。
    """
    if isinstance(v, datetime.datetime):
        return v.replace(tzinfo=None) if v.tzinfo else v
    s = str(v or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1]
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        for fmt in (TIME_FMT, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.datetime.strptime(s, fmt)
            except ValueError:
                continue
        return None
    # 带时区的时间先换成 naive 本地时间，才与 since/expires 的其余部分可比
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def fmt_time(dt):
    return dt.strftime(TIME_FMT)


def _now_dt(now=None):
    """now 参数归一：None -> 现在；datetime -> 原样；ISO 串 -> 解析。

    state(doc, now=...) 的可注入 now 是**测试入口**：过期这件事不能靠 sleep
    来验（一次 90 分钟），只能把「现在」挪到未来。
    """
    if now is None:
        return datetime.datetime.now().replace(microsecond=0)
    if isinstance(now, datetime.datetime):
        return now
    if isinstance(now, (int, float)):
        return datetime.datetime.fromtimestamp(now)
    dt = _parse_time(now)
    if dt is None:
        raise ValueError("now 既不是时间也不是可解析的 ISO 时间串：%r" % (now,))
    return dt


def _ttl_of(ttl_minutes, default=TTL_DEFAULT_MIN):
    """ttl_minutes 归一：None/空 -> 默认值；非数字或 <=0 -> ValueError。"""
    if ttl_minutes in (None, ""):
        return default
    try:
        ttl = float(ttl_minutes)
    except (TypeError, ValueError):
        raise ValueError("ttl_minutes 不是数字：%r" % (ttl_minutes,))
    if ttl <= 0:
        raise ValueError("ttl_minutes 必须大于 0：%r" % (ttl_minutes,))
    return int(ttl) if ttl == int(ttl) else round(ttl, 3)


# ---------------------------------------------------------------------------
# 状态
# ---------------------------------------------------------------------------

def state(doc, now=None):
    """一份裁决表文档里的租约状态。**纯函数**，不读盘、不写盘。

    返回 `{present, active, expired, owner, role, token, since, expires,
    ttl_minutes, keys, remaining_seconds}`，另在确实发生过抢占时追加
    `took_over_from`（没有就不补空键：老文档的 state 必须与契约逐键一致）。

    * `present`：文件里有 lease 块（哪怕已经过期）；
    * `active`：present 且 expires 还没到 —— 这才是「有人持有」；
    * `expired`：present 且 expires 已到（**或 expires 坏掉**）。
      expires 坏掉按过期处理：不能因为一个坏字段把整张裁决表永久锁死，
      而「当作永久有效」比锁死更糟——没人能接管，也没有任何提示。

    `active` 不在最初的字段清单里，但 status.py（人读模式）已经在读它，
    而且「过期租约不拦人」这条语义只有靠它才说得清，所以一并给。
    """
    try:
        now_dt = _now_dt(now)
    except ValueError:
        now_dt = datetime.datetime.now().replace(microsecond=0)   # 传坏 now 不许抛
    out = {"present": False, "active": False, "expired": False,
           "owner": "", "role": "", "token": "", "since": "", "expires": "",
           "ttl_minutes": TTL_DEFAULT_MIN, "keys": [], "remaining_seconds": 0}
    lease = doc.get("lease") if isinstance(doc, dict) else None
    if not isinstance(lease, dict) or not lease:
        return out
    out["present"] = True
    out["owner"] = str(lease.get("owner") or "")
    out["role"] = str(lease.get("role") or "")
    out["token"] = str(lease.get("token") or "")
    out["since"] = str(lease.get("since") or "")
    out["expires"] = str(lease.get("expires") or "")
    ttl = lease.get("ttl_minutes")
    out["ttl_minutes"] = ttl if isinstance(ttl, (int, float)) and ttl > 0 else TTL_DEFAULT_MIN
    ks = lease.get("keys")
    out["keys"] = [str(k) for k in ks] if isinstance(ks, list) else []
    exp = _parse_time(lease.get("expires"))
    if exp is None:
        out["expired"] = True
        out["remaining_seconds"] = 0
    else:
        left = int((exp - now_dt).total_seconds())
        out["remaining_seconds"] = max(0, left)
        out["active"] = left > 0
        out["expired"] = left <= 0
    tko = lease.get("took_over_from")
    if tko:
        out["took_over_from"] = str(tko)
    return out


def describe(st):
    """租约状态 -> 一句人话（冲突原因、CLI 回显、HTTP detail 共用同一句）。"""
    st = st or {}
    if not st.get("present"):
        return "现在没有租约"
    who = "%s（%s）" % (st.get("owner") or "?", st.get("role") or "?")
    if st.get("active"):
        return ("%s 持有到 %s，还剩 %d 秒"
                % (who, st.get("expires") or "?", int(st.get("remaining_seconds") or 0)))
    return "%s 的租约已于 %s 过期" % (who, st.get("expires") or "?")


def _conflict(kind, reason, holder=None):
    return {"ok": False, "conflict": {"kind": kind, "reason": reason, "holder": holder}}


def _load(path):
    """读裁决表。返回 (doc, 失败原因)。**读不出来一律明确返回原因，不猜。**"""
    p = str(path or "")
    if not p:
        return None, "没有给裁决表路径"
    try:
        return dec.read(p), ""
    except FileNotFoundError:
        return None, ("找不到裁决表 %s（先跑 decisions 阶段；租约是裁决表顶层的一个块，"
                      "没有裁决表就无处可写）" % p)
    except (ValueError, OSError) as e:
        return None, "裁决表读不出来：%s（%s）" % (p, e)


def _write(path, doc, keep_lease=True):
    """写回裁决表。返回 (写后的 doc, 失败原因)。失败**不抛**：调用方要给人话。

    `keep_lease=False` 只在 release() 用：decisions.write 默认会「磁盘上有租约就沿用」，
    那是为了防无关写盘误删别人正持有的锁；而要**删**租约，必须显式说不保留。
    """
    try:
        return dec.write(path, doc, keep_lease=keep_lease), ""
    except OSError as e:
        return None, "租约写不进磁盘：%s（%s）" % (path, e)
    except (ValueError, TypeError) as e:
        return None, "租约写盘前序列化失败：%s（%s）" % (path, e)


# ---------------------------------------------------------------------------
# 取 / 续 / 放 / 查
# ---------------------------------------------------------------------------

def check(doc, token):
    """写盘前的闸门：有**活跃**租约且 token 不匹配 -> 冲突 dict；否则 None。

    过期租约一律放行：否则一个 agent 崩掉就把校对页永久锁死，而人除了手改
    decisions.json 没有任何出路。租约轮换由 acquire 完成（过期即可被他人领取），
    不需要在写盘路径上偷偷清理别人的标记。
    """
    st = state(doc)
    if not st["active"]:
        return None
    if token not in (None, "") and str(token) == st["token"]:
        return None
    return {"kind": "lease",
            "reason": "裁决表被 %s 持有（%s）：请等它释放/超时，"
                      "或由人执行 takeover（acquire --force）"
                      % (st.get("owner") or "?", describe(st)),
            "holder": st}


def acquire(path, owner, role="human", ttl_minutes=TTL_DEFAULT_MIN, keys=None,
            base_revision=None, force=False):
    """领取/接管租约。

    成功 `{ok: True, token, lease: state(...), revision: int}`；
    失败 `{ok: False, conflict: {kind, reason, holder}}`，kind 取值：

    | kind | 含义 | 调用方怎么处理 |
    |---|---|---|
    | `revision` | base_revision 与磁盘不一致 | 刷新后重试（你的视图过期了） |
    | `lease` | 活跃租约被**别人**持有 | 等/超时，或由人 `force` 接管 |
    | `argument` | owner/role/ttl/keys 不合法 | 改参数 |
    | `missing` | 没有裁决表 | 先跑 decisions 阶段 |
    | `io` | 读/写盘失败 | 查权限/磁盘 |

    **两种冲突必须分开报**：处置动作不同（刷新 vs 等/接管），糊成一句「冲突」等于
    让人去猜。revision 先于租约判断——你的视图整个过期时，先说「刷新」才对，
    这时候去抢锁也是基于过期视图抢的。这与 decisions.submit() 里的顺序一致
    （revision 闸门在前、租约在后），同一套语义不写两遍。

    force=True 时允许抢占活跃租约，并把原持有者记进 `lease.took_over_from`。
    它**不**绕过 base_revision：抢占是针对「agent 卡住了」的人为动作，不是对
    「你的视图过期了」的免责。给人接管卡死 agent 用的是这条路径。
    """
    owner = (owner or "").strip() if isinstance(owner, str) else str(owner or "").strip()
    if not owner:
        return _conflict("argument", "owner 不能为空（例如 \"人:小王\" / \"agent:claude\"）")
    role = (role or "human").strip() if isinstance(role, str) else str(role or "")
    if role not in ROLES:
        return _conflict("argument", "role 只能是 %s：%r" % (" / ".join(ROLES), role))
    try:
        ttl = _ttl_of(ttl_minutes)
    except ValueError as e:
        return _conflict("argument", str(e))
    if keys is not None:
        if isinstance(keys, str):
            keys = [k.strip() for k in keys.split(",") if k.strip()]
        if not isinstance(keys, (list, tuple)):
            return _conflict("argument", "keys 必须是字符串数组：%r" % (keys,))
        keys = [str(k) for k in keys if str(k).strip()]
    if base_revision is not None:
        try:
            want = int(base_revision)
        except (TypeError, ValueError):
            return _conflict("argument", "base_revision 不是整数：%r" % (base_revision,))

    with _LOCK, dec.locked(path):
        doc, why = _load(path)
        if doc is None:
            kind = "missing" if "找不到裁决表" in why else "io"
            return _conflict(kind, why)
        rev = dec.revision_of(doc)
        if base_revision is not None and want != rev:
            return _conflict("revision",
                             "裁决表在你看到它之后被改过（revision %d -> %d）："
                             "先刷新再领租约，否则你领到的是过期视图上的锁"
                             % (want, rev))
        st = state(doc)
        now_dt = datetime.datetime.now().replace(microsecond=0)
        took = ""
        if st["active"] and st["owner"] == owner:
            # 同一持有者再领一次 = 续期，token 保持不变。换 token 会让正在跑的
            # agent 手里那个 token 立刻失效，于是它自己把自己锁在门外（实测最容易
            # 踩的姿势：agent 每批活开始前 acquire 一次）。
            lease = dict(doc.get("lease") or {})
            lease["expires"] = fmt_time(now_dt + datetime.timedelta(minutes=ttl))
            lease["ttl_minutes"] = ttl
            # **不改 role**：role 是"这次是谁领的"，只有真正的新领取（含接管）才该定它。
            # 续期时人/机同源，而 acquire 的 role 缺省值是 "human"——照抄会给每个
            # 静默续期的 agent 把角色降级成人，界面上就变成「人:claude 正在处理」。
            # 要换角色就先 release 再 acquire，那是一次语义明确的动作。
            if keys is not None:
                lease["keys"] = list(keys) if keys else []
            doc["lease"] = lease
            after, why = _write(path, doc)
            if after is None:
                return _conflict("io", why)
            return {"ok": True, "token": str(lease.get("token") or ""),
                    "lease": state(after), "revision": dec.revision_of(after)}
        if st["active"]:
            if not force:
                return _conflict("lease",
                                 "裁决表被 %s 持有：同一时间只允许一方改，"
                                 "请等它释放/超时，或由人用 --force 接管"
                                 % describe(st), st)
            took = st["owner"]
        token = uuid.uuid4().hex
        lease = {"owner": owner, "role": role, "token": token,
                 "since": fmt_time(now_dt),
                 "expires": fmt_time(now_dt + datetime.timedelta(minutes=ttl)),
                 "ttl_minutes": ttl}
        if keys:
            lease["keys"] = list(keys)
        if took:
            # 记下原持有者：人接管卡住的 agent 之后，事后必须能查出「谁把它抢了」，
            # 否则「为什么这批活改到一半换人了」又是一个查不出来的问题。
            lease["took_over_from"] = took
        doc["lease"] = lease
        after, why = _write(path, doc)
        if after is None:
            return _conflict("io", why)
        return {"ok": True, "token": token, "lease": state(after),
                "revision": dec.revision_of(after)}


def release(path, token):
    """释放租约（token 必须匹配）。

    * 成功 `{ok: True, lease: state(...), revision}`；
    * token 不匹配 `{ok: False, conflict: {kind: "lease", ...}}`；
    * **没有租约** `{ok: False, reason: ...}`——没有 conflict 键，这不是异常
      （重复 release 是安全的，脚本不必为此特判）。

    过期租约同样可以按 token 释放（持有者自己收尾），但**别人**不能顺手删：
    过期标记是「谁曾经锁住这本书」的证据，只在 acquire/release 时才会被覆盖。
    """
    token = str(token or "").strip()
    if not token:
        return _conflict("argument", "缺少 token（release 必须带 acquire 拿到的那个 token）")
    with _LOCK, dec.locked(path):
        doc, why = _load(path)
        if doc is None:
            kind = "missing" if "找不到裁决表" in why else "io"
            return _conflict(kind, why)
        st = state(doc)
        if not st["present"]:
            return {"ok": False, "reason": "现在没有租约，无需释放（%s）" % str(path)}
        if st["token"] != token:
            return _conflict("lease",
                             "token 不匹配：当前租约属于 %s，不是这个 token"
                             % describe(st), st)
        doc.pop("lease", None)
        after, why = _write(path, doc, keep_lease=False)
        if after is None:
            return _conflict("io", why)
        return {"ok": True, "lease": state(after), "revision": dec.revision_of(after)}


def extend(path, token, ttl_minutes=None):
    """续期：把 expires 推到「现在 + ttl」并把 ttl_minutes 更新。

    从**现在**起算，而不是在旧 expires 上加：持有者每次都说「我还要 N 分钟」，
    而不是「原定时间再往后挪 N 分钟」。旧写法会让一个过期很久的租约被续成
    「过期时间 + 90 分钟」——它这一刻其实已经没在持有了，凭空续出一个过去的时间点
    比直接拒绝更糟（双方都以为锁还在）。since 不变：它是「这批活从什么时候开始」。

    ttl 缺省沿用租约自己的 ttl_minutes（不是常量默认值）：人领的是 60 分钟，
    续期不该悄悄涨成 90。
    """
    token = str(token or "").strip()
    if not token:
        return _conflict("argument", "缺少 token（extend 必须带 acquire 拿到的那个 token）")
    with _LOCK, dec.locked(path):
        doc, why = _load(path)
        if doc is None:
            kind = "missing" if "找不到裁决表" in why else "io"
            return _conflict(kind, why)
        st = state(doc)
        if not st["present"]:
            return {"ok": False, "reason": "现在没有租约，先 acquire 再 extend（%s）"
                    % str(path)}
        if st["token"] != token:
            return _conflict("lease",
                             "token 不匹配：当前租约属于 %s，不是这个 token"
                             % describe(st), st)
        try:
            ttl = _ttl_of(ttl_minutes, st.get("ttl_minutes") or TTL_DEFAULT_MIN)
        except ValueError as e:
            return _conflict("argument", str(e))
        now_dt = datetime.datetime.now().replace(microsecond=0)
        lease = dict(doc.get("lease") or {})
        lease["expires"] = fmt_time(now_dt + datetime.timedelta(minutes=ttl))
        lease["ttl_minutes"] = ttl
        doc["lease"] = lease
        after, why = _write(path, doc)
        if after is None:
            return _conflict("io", why)
        return {"ok": True, "token": token, "lease": state(after),
                "revision": dec.revision_of(after)}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

_EXIT_OK, _EXIT_BAD, _EXIT_CONFLICT = 0, 1, 2
_CONFLICT_EXIT = {"lease": _EXIT_CONFLICT, "revision": _EXIT_CONFLICT}


class _UsageError(Exception):
    """参数错。argparse 默认抛 SystemExit(2)，但本 CLI 约定 2 = 冲突、1 = 参数错。"""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _UsageError(message)


def _common_parent():
    """--work / --decisions / --json 在主命令与子命令两处都能写。

    argparse 的全局选项默认只能放在子命令**之前**，而 agent 拼命令行时习惯写成
    `lease.py --work X status --json`。两种位置都收，省掉一次「为什么报参数错」。

    **默认值必须用 SUPPRESS**：父子解析器共用同一个 action 时，子解析器会把自己那份
    默认值写回 namespace，于是 `--work X status` 里的 X 被空串冲掉——实测第一次跑
    就是这个结果：参数明明给了 "--work <临时目录>"，程序报「缺少 --work」。
    用 SUPPRESS 让「没给」真的等于「没这个属性」，再由 _opt() 统一补默认值。
    """
    p = _Parser(add_help=False)
    p.add_argument("--work", default=argparse.SUPPRESS,
                   help="run id（如 lacan）或工作目录")
    p.add_argument("--decisions", default=argparse.SUPPRESS,
                   help="裁决表路径（默认按布局解析）")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                   help="stdout 只输出 JSON（给 agent 读）")
    return p


def _opt(a, name, default=None):
    """取可选参数：没给过就是 default（配合 _common_parent 的 SUPPRESS）。"""
    return getattr(a, name, default)


def _decisions_path(a):
    """--decisions 优先；否则把 --work 解析成 run 根再走 paths.decisions_path。

    --work 既接受 run id（走 runs.resolve，与 WebUI/CLI 其它命令同口径），
    也接受一个现成的目录（测试与临时目录用这种）。
    """
    dpath = _opt(a, "decisions", "") or ""
    if dpath:
        return os.path.abspath(dpath)
    work = (_opt(a, "work", "") or "").strip()
    if not work:
        raise _UsageError("缺少 --work（run id 或工作目录）")
    if os.path.isdir(work):
        return paths.decisions_path(os.path.abspath(work))
    root = runs.resolve(work, paths.repo_root())
    if (not root or not os.path.isdir(root)) and "/" not in work and "\\" not in work:
        # 裸书名（`--work lacan`）也认：新书都在 runs/<book-id> 下，而人（和 agent）
        # 拼命令时习惯只写书名。先按 run id 解析、失败再补 runs/ 前缀，顺序不能反——
        # 反过来会让仓库根那本旧的平铺书（run id 就是目录名）被 runs/ 抢走。
        root = runs.resolve("runs/" + work, paths.repo_root())
    if not root or not os.path.isdir(root):
        raise _UsageError("找不到 run 或目录：%s（runs/ 下有：%s）"
                          % (work, ", ".join(runs.list_ids(paths.repo_root())) or "（无）"))
    return paths.decisions_path(root)


def _emit(a, obj, lines=()):
    """--json 时 stdout 只有 JSON（进度/人话一律 stderr 或干脆不输出）。"""
    if _opt(a, "json", False):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")
        return
    for line in lines:
        sys.stdout.write(line + "\n")
    if not lines:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def _fail(a, res):
    """冲突/失败：非 --json 时人话进 stderr（stdout 留给机器）；退出码按 kind 定。"""
    conf = (res or {}).get("conflict") or {}
    kind = conf.get("kind") or "io"
    why = conf.get("reason") or (res or {}).get("reason") or "失败"
    if _opt(a, "json", False):
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
    sys.stderr.write("  ！%s%s\n" % (
        {"lease": "租约冲突：", "revision": "revision 冲突："}.get(kind, ""), why))
    return _CONFLICT_EXIT.get(kind, _EXIT_BAD)


def main(argv=None):
    """CLI 入口。退出码：0 成功 / 2 冲突 / 1 参数或环境错（含裁决表读不出来）。"""
    stdio.utf8_stdio()
    parent = _common_parent()
    ap = _Parser(prog="lease.py", parents=[parent],
                 description="decisions.json 的交接锁：谁在改这本书的裁决表")
    sub = ap.add_subparsers(dest="cmd")

    p_ac = sub.add_parser("acquire", parents=[parent], add_help=True,
                          help="领取/接管租约")
    p_ac.add_argument("--owner", required=True, help="持有者标签，如 人:小王 / agent:claude")
    p_ac.add_argument("--role", default="human", choices=list(ROLES), help="human|agent")
    p_ac.add_argument("--ttl", dest="ttl", default=None,
                      help="租约时长（分钟，默认 %d）" % TTL_DEFAULT_MIN)
    p_ac.add_argument("--keys", default=None, help="本批要动的 key，逗号分隔")
    p_ac.add_argument("--base-revision", dest="base_revision", default=None,
                      help="你看到的 revision；给了就必须与磁盘一致")
    p_ac.add_argument("--force", action="store_true",
                      help="抢占活跃租约（记 took_over_from）；不绕过 --base-revision")

    p_rel = sub.add_parser("release", parents=[parent], help="释放租约")
    p_rel.add_argument("--token", required=True, help="acquire 返回的 token")

    p_ext = sub.add_parser("extend", parents=[parent], help="续期")
    p_ext.add_argument("--token", required=True, help="acquire 返回的 token")
    p_ext.add_argument("--ttl", dest="ttl", default=None, help="新的时长（分钟）")

    sub.add_parser("status", parents=[parent], help="看现在谁持有")

    try:
        a = ap.parse_args(argv)
        path = _decisions_path(a)
    except _UsageError as e:
        sys.stderr.write("参数错：%s\n" % e)
        return _EXIT_BAD
    except SystemExit as e:            # --help
        return int(e.code or 0)

    cmd = a.cmd or "status"

    if cmd == "status":
        try:
            doc = dec.read(path)
        except FileNotFoundError:
            res = {"ok": False, "path": path, "missing": True,
                   "lease": state({}), "revision": 0,
                   "reason": "找不到裁决表 %s" % path}
            _emit(a, res, ["没有裁决表：%s（先跑 decisions 阶段）" % path])
            return _EXIT_BAD
        except (ValueError, OSError) as e:
            _emit(a, {"ok": False, "path": path, "error": str(e)})
            sys.stderr.write("  ！裁决表读不出来：%s（%s）\n" % (path, e))
            return _EXIT_BAD
        st = state(doc)
        res = {"ok": True, "path": path, "revision": dec.revision_of(doc), "lease": st}
        _emit(a, res, [
            "裁决表 %s ｜ revision %d" % (path, dec.revision_of(doc)),
            "租约：%s" % describe(st),
            "keys：%s" % (", ".join(st["keys"]) if st["keys"] else "（未限定）"),
        ])
        return _EXIT_OK

    if cmd == "acquire":
        res = acquire(path, a.owner, role=a.role, ttl_minutes=a.ttl, keys=a.keys,
                      base_revision=a.base_revision, force=a.force)
        if not res.get("ok"):
            return _fail(a, res)
        _emit(a, res, [
            "已领取：%s" % describe(res["lease"]),
            "token：%s" % res["token"],
            "revision：%d（租约不推高 revision）" % res["revision"],
        ])
        return _EXIT_OK

    if cmd == "release":
        res = release(path, a.token)
        if res.get("conflict"):
            return _fail(a, res)
        if res.get("ok"):
            _emit(a, res, ["已释放，现在没有租约（revision %d）" % res["revision"]])
        else:
            _emit(a, res, ["%s" % res.get("reason")])
        return _EXIT_OK

    if cmd == "extend":
        res = extend(path, a.token, a.ttl)
        if res.get("conflict"):
            return _fail(a, res)
        if res.get("ok"):
            _emit(a, res, ["已续期：%s" % describe(res["lease"])])
        else:
            _emit(a, res, ["%s" % res.get("reason")])
        return _EXIT_OK

    sys.stderr.write("参数错：未知子命令 %r（可用 acquire/release/extend/status）\n" % (cmd,))
    return _EXIT_BAD


if __name__ == "__main__":
    sys.exit(main())
