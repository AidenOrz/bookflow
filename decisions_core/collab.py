"""decisions_core.collab — 裁决提交、并发检查、历史升级 L3、协同分布统计与快采/整组裁决。"""
import argparse
import json
import math
import os
import re
import sys
import time

import jsonio
import stdio

from . import facade_attr, store
from .schema import LEVELS, VERDICTS, is_active_pending, is_invalid, key_of
from .store import locked, read, revision_of, validate, write

_HUMAN_PREFIXES = ("人:", "human:", "human/")
_FREQ_NOTE_RE = re.compile(r"A「[^」]*」最强词频\s*(\d+)\s*/\s*B「[^」]*」最强词频\s*(\d+)")
# disagree 把同一行的多处差异聚合成一条**整行覆盖**时，会往 note 里打这个标记
# （字面量在 disagree.MERGED_SEGMENT_TAG 也有一份，两边必须同步改）。
# 命中它的条目**禁止**快采自动采用：整行覆盖会把该行每一段都改掉，而各段结论
# 可能不一致，按 note 里第一对词频去判 A/B 等于把另一段写错。
_MERGED_SEGMENT_TAG = "多段差异合并"


def _is_agent_actor(who, lease_state):
    """这次写入的归属方，**是否算 agent**（agent 不许覆盖 conflict_locked 条目）。

    默认认成 **agent**：认不出是"人"的，一律按 agent 处理——要覆盖必须由人显式
    `force_l3=True`（CLI `--force-l3`）。方向反过来（默认当人）等于给所有匿名
    写入者发人的权限，而 conflict_locked 存在的前提恰恰是"除了人，谁都不能再改"。

    白名单只有三种人：`人:` / `human:` 前缀，或持有 `role="human"` 的活跃租约。
    """
    w = str(who or "").strip().lower()
    if not w:
        return True                      # 没署名 = 不知道是谁 = 按 agent 处理
    if w.startswith(_HUMAN_PREFIXES):
        return False
    if lease_state and lease_state.get("active") and lease_state.get("role") == "human":
        return False
    return True


def _apply_updates_in_memory(doc, updates, lease_state, actor="", default_actor="cli",
                             now=None, force_l3=False):
    """在内存 doc 上执行更新校验、改判历史与 L3 锁定（不写盘）。返回 (result_dict, changed_doc_flag)。"""
    who = (lease_state.get("owner") if lease_state.get("active") else "") or \
          (str(actor).strip() if actor else "") or default_actor
    at = now or time.strftime("%Y-%m-%dT%H:%M:%S")
    is_agent = _is_agent_actor(who, lease_state)
    cur = revision_of(doc)

    by_key = {e.get("key"): e for e in (doc.get("decisions") or [])}
    errors, changed, skipped = [], 0, 0
    escalated_l3 = []
    judged_non_q, judged_total = 0, 0

    for u in updates or []:
        if not isinstance(u, dict):
            errors.append("更新项必须是对象：%r" % (u,))
            continue
        k = u.get("key")
        e = by_key.get(k)
        if e is None:
            errors.append("键不存在：%s" % k)
            continue
        if is_invalid(e):
            errors.append("键 %s 已标记为失效，不能直接裁决（请先重新指定行）" % k)
            continue
        v = u.get("verdict")
        repl = u.get("replacement")
        if v not in VERDICTS and v != "":
            errors.append("%s：判定取值非法 %r" % (k, v))
            continue
        if v == "C" and not (repl or "").strip():
            errors.append("%s：判定 C 但没给「替换整行」" % k)
            continue
        if v in ("A", "B", "?") and (repl or "").strip():
            errors.append("%s：判定 %s 时不能同时给替换整行" % (k, v))
            continue
        if v in ("B", "C") and e.get("y0") is None:
            errors.append("%s：这一条没有行坐标 y0，回填会被跳过；请在表格里补上行 y0" % k)
            continue
        if v == "B" and not (e.get("B") or ""):
            errors.append("%s：该条目没有 B 候选，不能采用 B（请采用 A 保留原文或用 C 自行输入）" % k)
            continue
        if not v:
            skipped += 1
            continue
        if e.get("conflict_locked") and is_agent and not force_l3:
            errors.append("%s：该条目因多次改判已锁定为 L3，请交人工裁决（或加 --force-l3）" % k)
            continue
        judged_total += 1
        if v in ("A", "B", "C"):
            judged_non_q += 1
        want_level = u.get("level") if u.get("level") in LEVELS else None
        if (e.get("verdict") == v
                and e.get("replacement") == (repl if v == "C" else None)
                and (not want_level or want_level == (e.get("level") or "L1"))):
            skipped += 1
            continue

        old_by = (e.get("by") or "").strip()
        old_v = e.get("verdict") or "?"
        old_repl = e.get("replacement")
        was_locked = bool(e.get("conflict_locked"))
        if old_by or e.get("status") in ("applied", "missing"):
            hist = list(e.get("history") or [])
            hist_rec = {"verdict": old_v, "replacement": old_repl}
            if old_by:
                hist_rec["by"] = old_by
            if e.get("at"):
                hist_rec["at"] = e["at"]
            hist.append(hist_rec)
            e["history"] = hist
            # 重绑或失效也留历史；相邻记录的判定未变时不计为改判。
            choices = [(h["verdict"], h.get("replacement")) for h in hist] + [(v, repl)]
            if not was_locked and sum(a != b for a, b in zip(choices, choices[1:])) >= 2:
                e["level"] = "L3"
                e["conflict_locked"] = True
                tag = "多次改判（已转 L3 人工确认）"
                if tag not in (e.get("note") or ""):
                    e["note"] = ((e.get("note") or "") + "；" + tag).lstrip("；")
                escalated_l3.append(k)

        e["verdict"] = v
        e["replacement"] = repl if v == "C" else None
        e["status"] = "pending"
        if u.get("level") in LEVELS and not e.get("conflict_locked"):
            e["level"] = u["level"]
        if isinstance(u.get("note"), str) and u["note"].strip():
            note_add = u["note"].strip()
            if note_add not in (e.get("note") or ""):
                e["note"] = ((e.get("note") or "") + "；" + note_add).lstrip("；")
        e["by"] = who
        e["at"] = at
        changed += 1

    if errors:
        return {"ok": False, "changed": 0, "skipped": skipped,
                "errors": errors, "conflict": None, "revision": cur,
                "escalated_l3": [], "confirm_rate": None,
                "remaining_pending": None, "stop_hints": []}, False

    if changed:
        probs = validate(doc)
        if probs:
            return {"ok": False, "changed": 0, "skipped": skipped,
                    "errors": ["合入后裁决表不合法，未写盘：" + p for p in probs[:20]],
                    "conflict": None, "revision": cur,
                    "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}, False

    rem = sum(1 for item in (doc.get("decisions") or []) if is_active_pending(item))
    rate = round(float(judged_non_q) / judged_total, 4) if judged_total else None
    hints = []
    if 0 < rem < 5:
        hints.append("剩余待裁决仅 %d 条（<5），建议停批转人工收尾（PROMPTS.md 停止条件）" % rem)
    if judged_total >= 5 and rate is not None and rate < 0.30:
        hints.append("本批有效确认率 %.1f%% 低于 30%%，建议停止继续跑批并检查候选质量（PROMPTS.md 停止条件）"
                     % (rate * 100))
    if escalated_l3:
        hints.append("%d 条因多次改判已自动升级 L3 转人工：%s"
                     % (len(escalated_l3), "、".join(escalated_l3[:5])))

    return {"ok": True, "changed": changed, "skipped": skipped, "errors": [],
            "conflict": None, "revision": cur,
            "escalated_l3": escalated_l3, "confirm_rate": rate,
            "remaining_pending": rem, "stop_hints": hints}, bool(changed)


def submit(path, updates, base_revision=None, lease_token=None, actor="",
           default_actor="cli", now=None, force_l3=False):
    """把一批判定安全写入 decisions.json。**全有或全无校验，并发由锁 + revision + lease 保护**。

    返回 dict:
      ok, changed, skipped, errors, conflict, revision,
      escalated_l3, confirm_rate, remaining_pending, stop_hints
    """
    import lease as lease_mod

    if base_revision is not None:
        try:
            want_rev = int(base_revision)
        except (TypeError, ValueError):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["base_revision 必须是整数：%r" % (base_revision,)],
                    "conflict": None, "revision": None,
                    "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}
    else:
        want_rev = None

    lock_fn = facade_attr("decisions", "locked", locked)
    with lock_fn(path):
        if not os.path.exists(path):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["找不到裁决表 %s（先跑 decisions 阶段）" % path],
                    "conflict": None, "revision": None,
                    "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}
        try:
            doc = read(path)
        except (ValueError, OSError) as e:
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["裁决表读不出来：%s（%s）" % (path, e)],
                    "conflict": None, "revision": None,
                    "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}

        cur = revision_of(doc)
        if want_rev is not None and want_rev != cur:
            return {"ok": False, "changed": 0, "skipped": 0, "errors": [],
                    "conflict": {
                        "kind": "revision",
                        "expected": want_rev,
                        "actual": cur,
                        "reason": "裁决表在你打开页面之后被别人改过（revision %s → %s）。"
                                  "为避免覆盖别人的结果，这一批没有写盘：请刷新后重新确认。"
                                  % (want_rev, cur),
                    },
                    "revision": cur, "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}

        lease_conflict = lease_mod.check(doc, lease_token)
        if lease_conflict:
            holder = lease_conflict.get("holder") or {}
            return {"ok": False, "changed": 0, "skipped": 0, "errors": [],
                    "conflict": {
                        "kind": "lease",
                        "reason": "裁决表正被 %s 改（%s）：这一批没有写盘。同一时间只允许一方改，"
                                  "请等它释放/超时（或由人在校对页接管）。"
                                  % (holder.get("owner") or "?",
                                     lease_mod.describe(holder)),
                        "holder": holder,
                    },
                    "revision": cur, "escalated_l3": [], "confirm_rate": None,
                    "remaining_pending": None, "stop_hints": []}

        lease_state = lease_mod.state(doc)
        res, should_write = _apply_updates_in_memory(
            doc, updates, lease_state, actor=actor,
            default_actor=default_actor, now=now, force_l3=force_l3)
        if should_write and res.get("ok"):
            doc = write(path, doc)
            res["revision"] = revision_of(doc)
        return res


def relocate(path, key, action, base_revision, y0=None, lease_token=None,
             actor="webui", now=None, *, text=None, page=None):
    """人工重绑或失效。text 是点选时看到的整行，保留原 A 供对照；page 允许跨页重绑。"""
    import lease

    result = dict(ok=False, revision=None, conflict=None, entry=None, error=None)
    if type(base_revision) is not int:
        return dict(result, error="base_revision 必须是整数")
    if not key or action not in ("rebind", "invalidate"):
        return dict(result, error="请提供 key 和 rebind 或 invalidate 操作")
    if action == "rebind":
        if type(y0) not in (int, float) or not math.isfinite(y0):
            return dict(result, error="重新指定行需要数值 y0")
        if text is not None and not isinstance(text, str):
            return dict(result, error="行文本必须是字符串")
        if page is not None and (not isinstance(page, str) or not re.fullmatch(r"p-\d+\.png", page)):
            return dict(result, error="page 必须是 p-NNN.png")

    with locked(path):
        try:
            doc = read(path)
        except (OSError, ValueError) as exc:
            return dict(result, error="裁决表读不出来：%s" % exc)
        cur = result["revision"] = revision_of(doc)
        if cur != base_revision:
            return dict(result, conflict={"kind": "revision", "expected": base_revision,
                                         "actual": cur, "reason": "裁决表已更新，请刷新后重新确认"})
        conflict = lease.check(doc, lease_token)
        if conflict:
            return dict(result, conflict=conflict)
        entries = doc["decisions"]
        e = next((row for row in entries if row["key"] == key), None)
        if not e:
            return dict(result, error="键不存在：%s" % key)
        state = lease.state(doc)
        who = state["owner"] if state["active"] else str(actor or "webui").strip()
        if e.get("conflict_locked") and _is_agent_actor(who, state):
            return dict(result, error="该条目已锁定为 L3，请交人工确认")
        previous = {k: e[k] for k in ("verdict", "replacement", "by", "at") if k in e}
        e.setdefault("history", []).append(previous)
        e.update(by=who, at=now or time.strftime("%Y-%m-%dT%H:%M:%S"))
        if action == "invalidate":
            e["status"] = "invalid"
        else:
            target_page = page or e.get("page")
            if not target_page:
                return dict(result, error="该条目缺少页码，无法重新指定行")
            used = {row["key"] for row in entries if row is not e}
            new_key = base = key_of(target_page, y0)
            n = 2
            while new_key in used:
                new_key = "%s#%d" % (base, n)
                n += 1
            e.update(key=new_key, page=target_page, y0=float(y0),
                     need_line_confirm=False, status="pending")
            if new_key != key:
                rebound_from = list(e.get("rebound_from") or [])
                if key not in rebound_from:
                    rebound_from.append(key)
                e["rebound_from"] = rebound_from
            if text is not None:
                if not (e.get("A") or ""):
                    e["A"] = text
                    e.pop("bound_text", None)
                elif text != e.get("A"):
                    e["bound_text"] = text
                else:
                    e.pop("bound_text", None)
            else:
                e.pop("bound_text", None)
        # 同坐标重新确认也改变了绑定；仅比较 key/verdict/status 看不到这类变更。
        revision = store.bump(doc)
        jsonio.write(path, doc, indent=1)
        return dict(result, ok=True, revision=revision, entry=e)


def _resolve_decisions_path(work, dpath=""):
    if dpath:
        return os.path.abspath(dpath)
    import paths
    import runs
    w = (work or "").strip()
    if not w:
        return ""
    if os.path.isdir(w):
        return paths.decisions_path(os.path.abspath(w))
    root = runs.resolve(w, paths.repo_root())
    if (not root or not os.path.isdir(root)) and "/" not in w and "\\" not in w:
        root = runs.resolve("runs/" + w, paths.repo_root())
    if root and os.path.isdir(root):
        return paths.decisions_path(root)
    return ""


def _load_updates_payload(input_path):
    """读提交输入：支持 {"base_revision":..,"updates":[...]} 或直接 [...] 列表。"""
    if input_path == "-":
        raw = sys.stdin.read()
        data = json.loads(raw)
    else:
        data = jsonio.read(input_path)
    if isinstance(data, list):
        return data, {}
    if isinstance(data, dict) and isinstance(data.get("updates"), list):
        return data["updates"], data
    raise ValueError("提交输入必须是 JSON 数组，或含 updates 数组的 JSON 对象")


def submit_cli(argv=None):
    """CLI 提交裁决。退出码：0 成功 / 1 参数或校验错 / 2 revision 或租约冲突。"""
    stdio.utf8_stdio()
    ap = argparse.ArgumentParser(
        prog="decisions.py submit",
        description="无头提交裁决到 decisions.json（带 revision 与 lease 保护）")
    ap.add_argument("--work", default="", help="run id（如 lacan）或工作目录")
    ap.add_argument("--decisions", default="", help="裁决表路径（默认按布局解析）")
    ap.add_argument("--input", required=True, help="判定 JSON 文件（或 - 从 stdin 读）")
    ap.add_argument("--base-revision", dest="base_revision", default=None,
                    help="打开清单时看到的 revision（也可放在输入 JSON 的 base_revision 字段）")
    ap.add_argument("--lease-token", dest="lease_token", default="",
                    help="活跃租约 token（有租约时必传，也可放输入 JSON 的 lease_token）")
    ap.add_argument("--actor", default="", help="归属标记，如 agent:claude / 人:小王")
    ap.add_argument("--force-l3", dest="force_l3", action="store_true",
                    help="允许覆盖已因多次改判锁定的 L3 条目（仅人工核定后使用）")
    ap.add_argument("--json", dest="as_json", action="store_true",
                    help="stdout 只输出 JSON")
    try:
        a = ap.parse_args(argv)
    except SystemExit as ex:
        return 0 if ex.code in (0, None) else 1

    path = _resolve_decisions_path(a.work, a.decisions)
    if not path:
        sys.stderr.write("参数错：需要有效的 --work 或 --decisions\n")
        return 1

    try:
        updates, meta = _load_updates_payload(a.input)
    except (OSError, ValueError, json.JSONDecodeError) as e:
        sys.stderr.write("读不出提交输入 %s：%s\n" % (a.input, e))
        return 1

    base = a.base_revision if a.base_revision is not None else meta.get("base_revision")
    if base is None:
        sys.stderr.write("参数错：缺少 --base-revision（并发保护不允许省略）\n")
        return 1
    token = a.lease_token or meta.get("lease_token") or ""
    actor = a.actor or meta.get("actor") or ""

    submit_fn = facade_attr("decisions", "submit", submit)
    res = submit_fn(path, updates, base_revision=base, lease_token=token,
                    actor=actor, default_actor="cli", force_l3=a.force_l3)
    if res.get("conflict"):
        if a.as_json:
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
        sys.stderr.write("  ！冲突：%s\n" % res["conflict"].get("reason"))
        return 2
    if not res.get("ok"):
        if a.as_json:
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
        for err in res.get("errors") or []:
            sys.stderr.write("  ！%s\n" % err)
        return 1

    if a.as_json:
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
    else:
        print("已写入 %d 条（跳过 %d 条），revision %d，剩余待裁决 %s 条"
              % (res["changed"], res["skipped"], res["revision"], res["remaining_pending"]))
        for h in res.get("stop_hints") or []:
            print("  提示：%s" % h)
    return 0


def _actor_kind(entry):
    by = (entry.get("by") or "").strip()
    if not by:
        return "unjudged" if (entry.get("verdict") or "?") == "?" else "machine"
    low = by.lower()
    if low.startswith("agent:") or low.startswith("agent/"):
        return "agent"
    if low.startswith("rule:") or low.startswith("rule/"):
        return "rule"
    if low.startswith(_HUMAN_PREFIXES):
        return "human"
    return "agent"


def collab_stats(doc, freq_threshold=5):
    """汇总裁决表的人/AI/规则协同分布、分级分布、升级锁定数与高频可归纳规则组。"""
    import make_table as mt

    items = (doc or {}).get("decisions") or []
    actors = {"unjudged": 0, "machine": 0, "agent": 0, "rule": 0, "human": 0}
    levels = {"L0": 0, "L1": 0, "L2": 0, "L3": 0}
    l3_pending = 0
    escalated = 0
    need_line_confirm = 0
    by_groups = {}

    for e in items:
        if is_invalid(e):
            continue
        ak = _actor_kind(e)
        actors[ak] = actors.get(ak, 0) + 1
        lv = e.get("level") or "L1"
        if lv not in levels:
            lv = "L1"
        levels[lv] += 1
        v = e.get("verdict") or "?"
        if lv == "L3" and v == "?":
            l3_pending += 1
        if e.get("conflict_locked"):
            escalated += 1
        if e.get("need_line_confirm"):
            need_line_confirm += 1

        if mt.classify(e) == "eyes" and (e.get("A") or "") and (e.get("B") or ""):
            g = mt.group_of(e)
            bucket = by_groups.setdefault(g, {"total": 0, "pending": 0, "samples": []})
            bucket["total"] += 1
            if v == "?" and (e.get("status") or "pending") == "pending":
                bucket["pending"] += 1
                if len(bucket["samples"]) < 5:
                    bucket["samples"].append({
                        "key": e.get("key"),
                        "page": e.get("page"),
                        "A": e.get("A") or "",
                        "B": e.get("B") or "",
                    })

    high_freq = []
    for g, info in by_groups.items():
        if info["total"] >= freq_threshold and info["pending"] > 0:
            high_freq.append({
                "group": g,
                "total": info["total"],
                "pending": info["pending"],
                "samples": info["samples"],
            })
    high_freq.sort(key=lambda x: (-x["pending"], -x["total"], x["group"]))

    return {
        "total": len(items),
        "actors": actors,
        "levels": levels,
        "l3_pending": l3_pending,
        "escalated": escalated,
        "need_line_confirm": need_line_confirm,
        "high_freq_groups": high_freq[:20],
    }


def _confident_verdict_of(entry, min_ratio):
    """从条目的 note 词频信息中判断高置信倾向。返回 (verdict, ratio) 或 (None, None)。

    多段差异合并出来的整行覆盖**一律返回 (None, None)**：note 里按 `；` 拼了多段
    词频，正则只会取到第一对，照它判 A/B 再整行覆盖，就把其余段的正确写法一起
    冲掉了（实测能写出携带新错字的整行）。这类条目本来就该人工看图。
    """
    note = entry.get("note") or ""
    if _MERGED_SEGMENT_TAG in note:
        return None, None
    m = _FREQ_NOTE_RE.search(note)
    if not m:
        return None, None
    ha, hb = int(m.group(1)), int(m.group(2))
    if ha <= 0 and hb <= 0:
        return None, None
    ra = float(ha) / max(hb, 1)
    rb = float(hb) / max(ha, 1)
    if ha > 0 and ra >= min_ratio:
        return "A", round(ra, 2)
    if hb > 0 and rb >= min_ratio:
        return "B", round(rb, 2)
    return None, None


def accept_confident(path, base_revision, min_ratio=10.0, only="eyes", dry_run=False,
                     lease_token=None, actor="rule:confident", now=None):
    """高置信快采：对待定条目中词频比 >= min_ratio 的单边高置信项自动采用 A/B。

    跳过 conflict_locked / need_line_confirm / L3 / 未定位条目；受 submit() + 文件锁保护。
    """
    import make_table as mt

    try:
        ratio_th = float(min_ratio)
    except (TypeError, ValueError):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["min_ratio 必须是数字：%r" % (min_ratio,)],
                "conflict": None, "revision": None, "matched": 0}
    if not dry_run and base_revision is None:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["accept_confident 缺少 base_revision（必须有并发基线）"],
                "conflict": None, "revision": None, "matched": 0}
    if not os.path.exists(path):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["找不到裁决表 %s（先跑 decisions 阶段）" % path],
                "conflict": None, "revision": None, "matched": 0}
    try:
        doc = read(path)
    except (OSError, ValueError) as e:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["裁决表读不出来：%s" % e],
                "conflict": None, "revision": None, "matched": 0}

    cur_rev = revision_of(doc)
    if dry_run and base_revision is not None:
        try:
            want_rev = int(base_revision)
        except (TypeError, ValueError):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["base_revision 必须是整数：%r" % (base_revision,)],
                    "conflict": None, "revision": cur_rev, "matched": 0}
        if want_rev != cur_rev:
            return {"ok": False, "changed": 0, "skipped": 0, "errors": [],
                    "conflict": {"kind": "revision", "expected": want_rev, "actual": cur_rev,
                                 "reason": "裁决表已被修改（revision %s → %s）" % (want_rev, cur_rev)},
                    "revision": cur_rev, "matched": 0}

    updates = []
    items_preview = []
    skipped_reasons = {}

    def _bump(reason):
        skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1

    for e in doc.get("decisions") or []:
        if e.get("y0") is None or not e.get("page"):
            _bump("unlocated")
            continue
        if e.get("conflict_locked"):
            _bump("conflict_locked")
            continue
        if e.get("need_line_confirm"):
            _bump("need_line_confirm")
            continue
        if (e.get("level") or "L1") == "L3":
            _bump("L3")
            continue
        kind = mt.classify(e)
        if kind in ("same", "unlocated"):
            _bump(kind)
            continue
        if only != "all" and kind != only:
            _bump("other_kind")
            continue
        v = e.get("verdict") or "?"
        st = e.get("status") or "pending"
        if not (v == "?" and st == "pending"):
            _bump("already_judged")
            continue
        pick, got_ratio = _confident_verdict_of(e, ratio_th)
        if not pick:
            # 分开计数：多段合并的整行覆盖是**结构上禁止快采**，与「词频不够」
            # 不是一回事，报同一个原因会让统计看不出真正被拦的是什么。
            _bump("merged_segments" if _MERGED_SEGMENT_TAG in (e.get("note") or "")
                  else "below_min_ratio")
            continue
        if pick == "B" and not (e.get("B") or ""):
            _bump("empty_b")
            continue
        updates.append({
            "key": e["key"],
            "verdict": pick,
            "level": "L2",
            "note": "高置信快采(ratio=%.1f>=%.1f)" % (got_ratio, ratio_th),
        })
        items_preview.append({
            "key": e["key"],
            "page": e.get("page"),
            "y0": e.get("y0"),
            "A": e.get("A") or "",
            "B": e.get("B") or "",
            "verdict": pick,
            "ratio": got_ratio,
        })

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "changed": 0,
            "skipped": sum(skipped_reasons.values()),
            "matched": len(updates),
            "min_ratio": ratio_th,
            "only": only,
            "revision": cur_rev,
            "items": items_preview[:50],
            "items_total": len(items_preview),
            "skipped_reasons": skipped_reasons,
            "errors": [],
            "conflict": None,
        }

    submit_fn = facade_attr("decisions", "submit", submit)
    res = submit_fn(path, updates, base_revision=base_revision, lease_token=lease_token,
                    actor=actor or "rule:confident", default_actor="rule:confident", now=now)
    res["dry_run"] = False
    res["matched"] = len(updates)
    res["min_ratio"] = ratio_th
    res["only"] = only
    res["items"] = items_preview[:50]
    res["items_total"] = len(items_preview)
    res["skipped_reasons"] = skipped_reasons
    return res


def apply_group_verdict(path, group, verdict, base_revision, only="eyes",
                        lease_token=None, actor="", now=None):
    """整组批量裁决：将指定错字对分组下待裁决条目统一设为 A 或 B。

    跳过 conflict_locked / need_line_confirm / L3 / 未定位条目；受 submit() + 文件锁保护。
    """
    import make_table as mt

    want_group = (group or "").strip()
    if not want_group:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["group 不能为空"],
                "conflict": None, "revision": None, "matched": 0}
    if verdict not in ("A", "B"):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["verdict 必须是 A 或 B：%r" % (verdict,)],
                "conflict": None, "revision": None, "matched": 0}
    if base_revision is None:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["apply_group_verdict 缺少 base_revision（必须有并发基线）"],
                "conflict": None, "revision": None, "matched": 0}
    if not os.path.exists(path):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["找不到裁决表 %s（先跑 decisions 阶段）" % path],
                "conflict": None, "revision": None, "matched": 0}
    try:
        doc = read(path)
    except (OSError, ValueError) as e:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["裁决表读不出来：%s" % e],
                "conflict": None, "revision": None, "matched": 0}

    updates = []
    skipped_reasons = {}

    def _bump(reason):
        skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1

    for e in doc.get("decisions") or []:
        if e.get("y0") is None or not e.get("page"):
            _bump("unlocated")
            continue
        if e.get("conflict_locked"):
            _bump("conflict_locked")
            continue
        if e.get("need_line_confirm"):
            _bump("need_line_confirm")
            continue
        if (e.get("level") or "L1") == "L3":
            _bump("L3")
            continue
        kind = mt.classify(e)
        if kind in ("same", "unlocated"):
            _bump(kind)
            continue
        if only != "all" and kind != only:
            _bump("other_kind")
            continue
        if mt.group_of(e) != want_group:
            continue
        v = e.get("verdict") or "?"
        st = e.get("status") or "pending"
        if not (v == "?" and st == "pending"):
            _bump("already_judged")
            continue
        if verdict == "B" and not (e.get("B") or ""):
            _bump("empty_b")
            continue
        updates.append({
            "key": e["key"],
            "verdict": verdict,
            "note": "整组判定(%s): %s" % (want_group, verdict),
        })

    submit_fn = facade_attr("decisions", "submit", submit)
    res = submit_fn(path, updates, base_revision=base_revision, lease_token=lease_token,
                    actor=actor, default_actor="cli", now=now)
    res["group"] = want_group
    res["verdict"] = verdict
    res["only"] = only
    res["matched"] = len(updates)
    res["skipped_reasons"] = skipped_reasons
    return res
