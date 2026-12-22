"""decisions_core.rules — L2 正则规则预览、全书扫描应用与持久化。"""
import argparse
import glob
import json
import os
import re
import sys
import time

import jsonio
import pagedoc
import stdio

from . import facade_attr
from .collab import _apply_updates_in_memory, _resolve_decisions_path, submit
from .schema import _doc, fmt_y, is_invalid, key_of, make_decision, page_name
from .store import locked, read, revision_of, write


def _resolve_ocr_dir_for_decisions(decisions_path, explicit_ocr_dir=""):
    """未显式给 ocr_dir 时，从裁决表所属 run 自动找最高优 OCR 目录。"""
    if explicit_ocr_dir and os.path.isdir(explicit_ocr_dir):
        return explicit_ocr_dir
    import paths
    import runs
    ap = os.path.abspath(decisions_path)
    run_root = os.path.dirname(os.path.dirname(ap))
    for name in runs.OCR_PRIORITY:
        d = paths.ocr_dir(run_root, name)
        if os.path.isdir(d) and any(f.endswith(".png.json") for f in os.listdir(d)):
            return d
    return ""


def _append_book_rule(decisions_path, rec):
    """将全书 L2 规则追加到 <review_dir>/book_rules.json（原子写）。"""
    review_dir = os.path.dirname(os.path.abspath(decisions_path))
    rp = os.path.join(review_dir, "book_rules.json")
    existing = []
    if os.path.exists(rp):
        try:
            data = jsonio.read(rp)
            if isinstance(data, list):
                existing = data
            elif isinstance(data, dict) and isinstance(data.get("rules"), list):
                existing = data["rules"]
        except (OSError, ValueError):
            existing = []
    existing.append(rec)
    os.makedirs(review_dir, exist_ok=True)
    jsonio.write(rp, existing, indent=1)
    return rp


def preview_rule(doc, pattern, replacement, exclude="", group="", only="eyes",
                 include_judged=False, max_preview=50, scope="decisions", ocr_dir=""):
    """L2 正则规则干跑预览：受 conflict_locked / need_line_confirm / exclude 保护。

    scope="decisions"（默认）：只扫描 decisions.json 中待裁决条目；
    scope="book"：扫描 ocr_dir 全部页级 OCR 行（尊重 exclude），已有条目受保护、未入表的新行也会纳入预览。
    """
    import make_table as mt

    if scope not in ("decisions", "book"):
        return {"ok": False, "error": "scope 必须是 decisions 或 book：%r" % (scope,)}
    if not pattern:
        return {"ok": False, "error": "pattern 不能为空"}
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return {"ok": False, "error": "pattern 正则非法：%s" % e}
    ex_rx = None
    if exclude:
        try:
            ex_rx = re.compile(exclude)
        except re.error as e:
            return {"ok": False, "error": "exclude 正则非法：%s" % e}

    want_group = (group or "").strip()
    matches = []
    excluded_sample = []
    excluded_count = 0
    skipped_reasons = {}

    def _bump(reason):
        skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1

    if scope == "decisions":
        for e in (doc or {}).get("decisions") or []:
            if e.get("y0") is None or not e.get("page"):
                _bump("unlocated")
                continue
            if is_invalid(e):
                _bump("invalid")
                continue
            if e.get("conflict_locked"):
                _bump("conflict_locked")
                continue
            if e.get("need_line_confirm"):
                _bump("need_line_confirm")
                continue
            kind = mt.classify(e)
            if kind in ("same", "unlocated"):
                _bump(kind)
                continue
            if only != "all" and kind != only:
                _bump("other_kind")
                continue
            g = mt.group_of(e)
            if want_group and g != want_group:
                _bump("other_group")
                continue
            v = e.get("verdict") or "?"
            st = e.get("status") or "pending"
            if not include_judged and not (v == "?" and st == "pending"):
                _bump("already_judged")
                continue

            src_text = e.get("A") or ""
            if not rx.search(src_text):
                continue
            if ex_rx and ex_rx.search(src_text):
                excluded_count += 1
                if len(excluded_sample) < 10:
                    excluded_sample.append({"key": e.get("key"), "page": e.get("page"), "A": src_text})
                continue
            try:
                new_text = rx.sub(replacement, src_text)
            except re.error as e:
                return {"ok": False, "error": "replacement 模板非法：%s" % e}
            if new_text == src_text:
                continue

            b_text = e.get("B") or ""
            if new_text == b_text:
                verdict = "B"
                repl = None
            else:
                verdict = "C"
                repl = new_text
            matches.append({
                "key": e.get("key"),
                "page": e.get("page"),
                "y0": e.get("y0"),
                "group": g,
                "A": src_text,
                "B": b_text,
                "new": new_text,
                "verdict": verdict,
                "replacement": repl,
            })
    else:
        if not ocr_dir or not os.path.isdir(ocr_dir):
            return {"ok": False, "error": "scope='book' 需要有效的 ocr_dir：%r" % (ocr_dir,)}
        page_files = sorted(glob.glob(os.path.join(ocr_dir, "*.png.json")))
        if not page_files:
            page_files = sorted(
                fp for fp in glob.glob(os.path.join(ocr_dir, "*.json"))
                if not os.path.basename(fp).startswith("_")
            )
        by_key = {e.get("key"): e for e in (doc or {}).get("decisions") or []}
        by_py = {}
        for e in (doc or {}).get("decisions") or []:
            if e.get("page") and e.get("y0") is not None:
                by_py.setdefault((e.get("page"), fmt_y(e.get("y0"))), []).append(e)
        used_keys = set(by_key.keys())
        claimed_existing = set()
        for fp in page_files:
            try:
                pd = pagedoc.read(fp)
            except (ValueError, OSError):
                continue
            pn = page_name(pd.get("name") or os.path.basename(fp).replace(".json", ""))
            lines = pd.get("lines") or []
            y0_counts = {}
            for _L in lines:
                _y0 = _L.get("y0")
                if _y0 is not None:
                    _fy = fmt_y(_y0)
                    y0_counts[_fy] = y0_counts.get(_fy, 0) + 1
            for L in lines:
                y0 = L.get("y0")
                src_text = L.get("t") or ""
                if y0 is None or not src_text:
                    continue
                if not rx.search(src_text):
                    continue
                fy = fmt_y(y0)
                cands = [e for e in by_py.get((pn, fy), ()) if e.get("key") not in claimed_existing]
                existing = next((e for e in cands if (e.get("A") or "") == src_text), None)
                if existing is None and cands and y0_counts.get(fy, 0) == 1:
                    existing = cands[0]
                if existing is not None:
                    k = existing.get("key")
                    claimed_existing.add(k)
                    if is_invalid(existing):
                        _bump("invalid")
                        continue
                    if existing.get("conflict_locked"):
                        _bump("conflict_locked")
                        continue
                    if existing.get("need_line_confirm"):
                        _bump("need_line_confirm")
                        continue
                    v = existing.get("verdict") or "?"
                    st = existing.get("status") or "pending"
                    if not include_judged and not (v == "?" and st == "pending"):
                        _bump("already_judged")
                        continue
                else:
                    base = key_of(pn, y0)
                    k = base
                    if k in used_keys:
                        n = 2
                        while "%s#%d" % (base, n) in used_keys:
                            n += 1
                        k = "%s#%d" % (base, n)
                    used_keys.add(k)
                if ex_rx and ex_rx.search(src_text):
                    excluded_count += 1
                    if len(excluded_sample) < 10:
                        excluded_sample.append({"key": k, "page": pn, "A": src_text})
                    continue
                try:
                    new_text = rx.sub(replacement, src_text)
                except re.error as e:
                    return {"ok": False, "error": "replacement 模板非法：%s" % e}
                if new_text == src_text:
                    continue
                if existing is not None:
                    b_text = existing.get("B") or ""
                    g = mt.group_of(existing)
                    if new_text == b_text:
                        verdict, repl = "B", None
                    else:
                        verdict, repl = "C", new_text
                    is_new = False
                else:
                    b_text = new_text
                    g = want_group or ("%s→%s" % (pattern, replacement))
                    verdict, repl = "C", new_text
                    is_new = True
                matches.append({
                    "key": k,
                    "page": pn,
                    "y0": y0,
                    "group": g,
                    "A": src_text,
                    "B": b_text,
                    "new": new_text,
                    "verdict": verdict,
                    "replacement": repl,
                    "is_new": is_new,
                })

    updates = []
    rule_note = "L2规则: %s -> %s%s" % (pattern, replacement,
                                        ("（排除 %s）" % exclude) if exclude else "")
    for m in matches:
        upd = {"key": m["key"], "verdict": m["verdict"], "level": "L2", "note": rule_note}
        if m["replacement"] is not None:
            upd["replacement"] = m["replacement"]
        if m.get("is_new"):
            upd["_is_new"] = True
            upd["page"] = m["page"]
            upd["y0"] = m["y0"]
            upd["A"] = m["A"]
            upd["B"] = m["B"]
        updates.append(upd)

    return {
        "ok": True,
        "scope": scope,
        "revision": revision_of(doc),
        "pattern": pattern,
        "replacement": replacement,
        "exclude": exclude or "",
        "group": want_group,
        "only": only,
        "matched": len(matches),
        "excluded": excluded_count,
        "excluded_sample": excluded_sample,
        "skipped_reasons": skipped_reasons,
        "items": matches[:max_preview],
        "items_total": len(matches),
        "items_truncated": len(matches) > len(matches[:max_preview]),
        "updates": updates,
    }


def apply_rule(path, pattern, replacement, base_revision, exclude="", group="",
               only="eyes", include_judged=False, lease_token=None,
               actor="rule:l2", now=None, scope="decisions", ocr_dir=""):
    """把 L2 规则匹配结果按事务写入裁决表（受 revision/lease/L3 锁保护）。"""
    import lease as lease_mod

    if scope not in ("decisions", "book"):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["scope 必须是 decisions 或 book：%r" % (scope,)],
                "conflict": None, "revision": None, "matched": 0, "excluded": 0}
    if base_revision is None:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["apply_rule 缺少 base_revision（批量规则必须有并发基线）"],
                "conflict": None, "revision": None, "matched": 0, "excluded": 0}

    try:
        want_rev = int(base_revision)
    except (TypeError, ValueError):
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["base_revision 必须是整数：%r" % (base_revision,)],
                "conflict": None, "revision": None, "matched": 0, "excluded": 0}

    if scope == "decisions":
        if not os.path.exists(path):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["找不到裁决表 %s（先跑 decisions 阶段）" % path],
                    "conflict": None, "revision": None, "matched": 0, "excluded": 0}
        try:
            doc = read(path)
        except (OSError, ValueError) as e:
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["裁决表读不出来：%s" % e],
                    "conflict": None, "revision": None, "matched": 0, "excluded": 0}

        prev = preview_rule(doc, pattern, replacement, exclude=exclude, group=group,
                            only=only, include_judged=include_judged, scope="decisions")
        if not prev.get("ok"):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": [prev.get("error") or "规则无效"],
                    "conflict": None, "revision": revision_of(doc),
                    "matched": 0, "excluded": 0}

        submit_fn = facade_attr("decisions", "submit", submit)
        res = submit_fn(path, prev["updates"], base_revision=base_revision,
                        lease_token=lease_token, actor=actor or "rule:l2",
                        default_actor="rule:l2", now=now)
        res["scope"] = "decisions"
        res["matched"] = prev["matched"]
        res["excluded"] = prev["excluded"]
        res["excluded_sample"] = prev["excluded_sample"]
        res["skipped_reasons"] = prev["skipped_reasons"]
        return res

    resolved_ocr = _resolve_ocr_dir_for_decisions(path, ocr_dir)
    if not resolved_ocr:
        return {"ok": False, "changed": 0, "skipped": 0,
                "errors": ["scope='book' 找不到可用的 OCR 目录（请传 ocr_dir）"],
                "conflict": None, "revision": None, "matched": 0, "excluded": 0}

    lock_fn = facade_attr("decisions", "locked", locked)
    with lock_fn(path):
        if os.path.exists(path):
            try:
                doc = read(path)
            except (OSError, ValueError) as e:
                return {"ok": False, "changed": 0, "skipped": 0,
                        "errors": ["裁决表读不出来：%s" % e],
                        "conflict": None, "revision": None, "matched": 0, "excluded": 0}
        elif want_rev == 0:
            doc = _doc([], queue_from="book_rule")
        else:
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": ["找不到裁决表 %s（先跑 decisions 阶段）" % path],
                    "conflict": None, "revision": None, "matched": 0, "excluded": 0}

        cur = revision_of(doc)
        if want_rev != cur:
            return {"ok": False, "changed": 0, "skipped": 0, "errors": [],
                    "conflict": {
                        "kind": "revision", "expected": want_rev, "actual": cur,
                        "reason": "裁决表在你打开页面之后被别人改过（revision %s → %s）。" % (want_rev, cur),
                    },
                    "revision": cur, "matched": 0, "excluded": 0}

        lease_conflict = lease_mod.check(doc, lease_token)
        if lease_conflict:
            holder = lease_conflict.get("holder") or {}
            return {"ok": False, "changed": 0, "skipped": 0, "errors": [],
                    "conflict": {
                        "kind": "lease",
                        "reason": "裁决表正被 %s 改（%s）：这一批没有写盘。"
                                  % (holder.get("owner") or "?", lease_mod.describe(holder)),
                        "holder": holder,
                    },
                    "revision": cur, "matched": 0, "excluded": 0}

        prev = preview_rule(doc, pattern, replacement, exclude=exclude, group=group,
                            only=only, include_judged=include_judged,
                            scope="book", ocr_dir=resolved_ocr)
        if not prev.get("ok"):
            return {"ok": False, "changed": 0, "skipped": 0,
                    "errors": [prev.get("error") or "规则无效"],
                    "conflict": None, "revision": cur,
                    "matched": 0, "excluded": 0}

        by_key = {e.get("key"): e for e in doc.get("decisions") or []}
        clean_updates = []
        added_new = 0
        for u in prev["updates"]:
            if u.get("_is_new") and u["key"] not in by_key:
                skel = make_decision(u["page"], u["y0"], A=u["A"], B=u["B"],
                                     verdict="?", replacement=None, level="L2", note="")
                skel["key"] = u["key"]
                doc["decisions"].append(skel)
                by_key[u["key"]] = skel
                added_new += 1
            cu = {"key": u["key"], "verdict": u["verdict"], "level": "L2", "note": u["note"]}
            if "replacement" in u:
                cu["replacement"] = u["replacement"]
            clean_updates.append(cu)

        lease_state = lease_mod.state(doc)
        res, should_write = _apply_updates_in_memory(
            doc, clean_updates, lease_state, actor=actor or "rule:l2",
            default_actor="rule:l2", now=now)
        if should_write and res.get("ok"):
            doc = write(path, doc)
            res["revision"] = revision_of(doc)
        if res.get("ok") and res.get("changed", 0) > 0:
            book_rules_path = _append_book_rule(path, {
                "at": now or time.strftime("%Y-%m-%dT%H:%M:%S"),
                "pattern": pattern,
                "replacement": replacement,
                "exclude": exclude or "",
                "group": group or "",
                "only": only,
                "actor": actor or "rule:l2",
                "matched": prev["matched"],
                "changed": res["changed"],
                "added": added_new,
                "excluded": prev["excluded"],
            })
            res["book_rules_path"] = book_rules_path

        res["scope"] = "book"
        res["added"] = added_new
        res["matched"] = prev["matched"]
        res["excluded"] = prev["excluded"]
        res["excluded_sample"] = prev["excluded_sample"]
        res["skipped_reasons"] = prev["skipped_reasons"]
        return res


def rule_cli(argv=None):
    """CLI 入口：预览或批量应用 L2 规则。退出码：0 成功 / 1 参数错 / 2 并发冲突。"""
    stdio.utf8_stdio()
    ap = argparse.ArgumentParser(
        prog="decisions.py rule",
        description="L2 正则规则预览/批量应用到裁决表（默认干跑）")
    ap.add_argument("--work", default="", help="run id（如 lacan）或工作目录")
    ap.add_argument("--decisions", default="", help="裁决表路径")
    ap.add_argument("--pattern", required=True, help="匹配 A 侧原行的正则表达式")
    ap.add_argument("--replacement", required=True, help="替换字符串（支持正则分组）")
    ap.add_argument("--exclude", default="", help="排除正则表达式（命中则跳过）")
    ap.add_argument("--group", default="", help="限定错字对分组（如 已→己）")
    ap.add_argument("--only", default="eyes", choices=["eyes", "noise", "all"])
    ap.add_argument("--scope", default="decisions", choices=["decisions", "book"],
                    help="应用范围：decisions=仅裁决表（默认）/ book=全书 OCR 行")
    ap.add_argument("--ocr-dir", dest="ocr_dir", default="",
                    help="scope=book 时扫描的 OCR 目录（默认自动探测最高优 OCR 目录）")
    ap.add_argument("--include-judged", action="store_true", help="也包含已非待定的条目")
    ap.add_argument("--apply", action="store_true", help="真正写入裁决表（默认仅干跑预览）")
    ap.add_argument("--base-revision", dest="base_revision", default=None,
                    help="应用时的并发基线 revision")
    ap.add_argument("--lease-token", dest="lease_token", default="")
    ap.add_argument("--actor", default="rule:l2")
    ap.add_argument("--json", dest="as_json", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit as ex:
        return 0 if ex.code in (0, None) else 1

    path = _resolve_decisions_path(a.work, a.decisions)
    if not path or (a.scope == "decisions" and not os.path.exists(path)):
        sys.stderr.write("参数错：找不到裁决表\n")
        return 1

    ocr_dir = _resolve_ocr_dir_for_decisions(path, a.ocr_dir) if a.scope == "book" else ""

    if not a.apply:
        doc = read(path) if os.path.exists(path) else _doc([], queue_from="book_rule")
        prev = preview_rule(doc, a.pattern, a.replacement, exclude=a.exclude,
                            group=a.group, only=a.only, include_judged=a.include_judged,
                            scope=a.scope, ocr_dir=ocr_dir)
        if not prev.get("ok"):
            sys.stderr.write("规则错：%s\n" % prev.get("error"))
            return 1
        out = dict(prev)
        out.pop("updates", None)
        if a.as_json:
            print(json.dumps(out, ensure_ascii=False, indent=1))
        else:
            print("L2 规则预览（%s）：命中 %d 条（排除 %d 条），revision=%d"
                  % (a.scope, out["matched"], out["excluded"], out["revision"]))
            for it in out["items"][:10]:
                print("  [%s] %s: %s -> %s" % (it["verdict"], it["key"], it["A"], it["new"]))
        return 0

    if a.base_revision is None:
        sys.stderr.write("参数错：--apply 必须带 --base-revision\n")
        return 1
    res = apply_rule(path, a.pattern, a.replacement, a.base_revision,
                     exclude=a.exclude, group=a.group, only=a.only,
                     include_judged=a.include_judged,
                     lease_token=a.lease_token or None, actor=a.actor,
                     scope=a.scope, ocr_dir=ocr_dir)
    if res.get("conflict"):
        if a.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        sys.stderr.write("  ！冲突：%s\n" % res["conflict"].get("reason"))
        return 2
    if not res.get("ok"):
        if a.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        for err in res.get("errors") or []:
            sys.stderr.write("  ！%s\n" % err)
        return 1
    if a.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        print("已按规则写入 %d 条（命中 %d / 排除 %d），revision=%d"
              % (res["changed"], res["matched"], res["excluded"], res["revision"]))
    return 0
