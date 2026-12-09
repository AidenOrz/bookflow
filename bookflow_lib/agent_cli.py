"""bookflow_lib.agent_cli — 面向 agent/无头脚本的 status / doctor / judge / review 阶段调度。"""
import json
import os
import sys

import paths


def _agent_stage(a):
    """status / doctor / review / judge 几个不产出成书的机器/协作入口。"""
    import status as _status

    if a.stage == "doctor":
        d = _status.doctor()
        if a.as_json:
            print(json.dumps(d, ensure_ascii=False, indent=1))
        else:
            print("Python %s ｜ %s" % (d["python_version"], d["python"]))
            for it in d["items"]:
                tag = "OK  " if it["ok"] else ("--  " if it.get("optional") else "MISS")
                tail = it.get("path") or it.get("fix") or ""
                print("   %s %-12s %-34s %s" % (tag, it["name"], it["why"], tail))
            if d["missing_required"]:
                print("\n缺必需项：%s" % ", ".join(d["missing_required"]))
                for s, names in sorted(d["blocked_stages"].items()):
                    print("   %-10s 跑不了（缺 %s）" % (s, ", ".join(names)))
            else:
                print("\n必需依赖齐全。")
        return 0 if d["ok"] else 3

    if a.stage == "status":
        argv = []
        if a.work:
            argv += ["--work", a.work]
        if a.all_runs or not a.work:
            argv += ["--all"]
        if a.as_json:
            argv += ["--json"]
        if a.check:
            argv += ["--check"]
        if getattr(a, "compare", ""):
            argv += ["--compare", a.compare]
        return _status.main(argv)

    if a.stage == "judge":
        import decisions as _dec
        dec_arg = a.out or getattr(a, "decisions", "") or ""
        if getattr(a, "accept_confident", False) or getattr(a, "group_verdict", ""):
            path = _dec._resolve_decisions_path(a.work, dec_arg)
            if not path or not os.path.exists(path):
                sys.stderr.write("参数错：找不到裁决表（需要有效的 --work 或 --decisions）\n")
                return 1
            dry_run = bool(getattr(a, "dry_run", False))
            base_rev = getattr(a, "base_revision", None)
            if not dry_run and base_rev is None and not getattr(a, "group_verdict", ""):
                sys.stderr.write("参数错：缺少 --base-revision（并发保护不允许省略）\n")
                return 1
            if getattr(a, "group_verdict", "") and base_rev is None:
                sys.stderr.write("参数错：缺少 --base-revision（并发保护不允许省略）\n")
                return 1
            try:
                if getattr(a, "accept_confident", False):
                    res = _dec.accept_confident(
                        path, base_rev,
                        min_ratio=getattr(a, "min_ratio", 10.0),
                        only=getattr(a, "only", "eyes") or "eyes",
                        dry_run=dry_run,
                        lease_token=getattr(a, "lease_token", "") or None,
                        actor=getattr(a, "actor", "") or "rule:confident",
                    )
                else:
                    res = _dec.apply_group_verdict(
                        path,
                        getattr(a, "group", ""),
                        getattr(a, "group_verdict", ""),
                        base_rev,
                        only=getattr(a, "only", "eyes") or "eyes",
                        lease_token=getattr(a, "lease_token", "") or None,
                        actor=getattr(a, "actor", "") or "",
                    )
            except _dec.LockTimeout as e:
                sys.stderr.write("  ！锁超时：%s\n" % e)
                return 2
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
                if dry_run:
                    print("高置信快采预览：命中 %d 条（ratio>=%s），revision=%s"
                          % (res.get("matched", 0), res.get("min_ratio"), res.get("revision")))
                else:
                    print("已写入 %d 条（跳过 %d 条），revision=%s，剩余待裁决 %s 条"
                          % (res.get("changed", 0), res.get("skipped", 0),
                             res.get("revision"), res.get("remaining_pending")))
            return 0

        argv = []
        if a.work:
            argv += ["--work", a.work]
        if dec_arg:
            argv += ["--decisions", dec_arg]
        if getattr(a, "input_file", ""):
            argv += ["--input", a.input_file]
        if getattr(a, "base_revision", None) is not None:
            argv += ["--base-revision", str(a.base_revision)]
        if getattr(a, "lease_token", ""):
            argv += ["--lease-token", a.lease_token]
        if getattr(a, "actor", ""):
            argv += ["--actor", a.actor]
        if getattr(a, "force_l3", False):
            argv += ["--force-l3"]
        if a.as_json:
            argv += ["--json"]
        return _dec.submit_cli(argv)

    import review_sheet
    if getattr(a, "parse", False):
        sheet = getattr(a, "sheet", "") or ""
        if not sheet:
            sys.exit("review --parse 需要 --sheet <review-XXXX.json>")
        argv = ["parse", "--sheet", sheet]
        if getattr(a, "input_file", ""):
            argv += ["--input", a.input_file]
        if a.out:
            argv += ["--out", a.out]
        if a.as_json:
            argv += ["--json"]
        return review_sheet.main(argv)

    if not a.work:
        sys.exit("review 阶段需要 --work（run id 或工作目录）")
    work = _status._resolve_any(a.work, paths.repo_root()) or a.work
    argv = ["--work", work, "--start", str(a.start), "--n", str(a.n),
            "--only", a.only]
    rfrom = getattr(a, "review_from", "") or ""
    if rfrom:
        argv += ["--from", rfrom]
    if getattr(a, "pending", False):
        argv += ["--pending"]
    if getattr(a, "group", ""):
        argv += ["--group", a.group]
    if getattr(a, "by", ""):
        argv += ["--by", a.by]
    if getattr(a, "tiles", False):
        argv += ["--tiles"]
    if a.as_json:
        argv += ["--json"]
    if a.list_only:
        argv += ["--list"]
    if a.out_dir:
        argv += ["--out-dir", a.out_dir]
    return review_sheet.main(argv)
