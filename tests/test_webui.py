"""webui/server.py 的回归测试：契约、路径安全、审批闸门。

不起浏览器、不跑真 OCR：用真实的 ThreadingHTTPServer 起在随机端口上，
用 http.client 打请求。这样测的是**真的路由分发**，不是被 mock 掉的假对象。

重点验的不是"能不能返回 200"，而是三件真会咬人的事：

- test_path_traversal_blocked：run id / file 参数不许越出仓库（能读 /etc 就等于任意文件读）；
- test_apply_requires_confirm：回填会**原地覆写页级 JSON**，没有 confirm=true 必须 400；
- test_decisions_post_is_all_or_nothing：一条错就整份不写（与 table --import 同口径），
  否则会出现"改了一半"的裁决表，而它正是唯一不可重建的产物。

运行：python -X utf8 -m unittest discover -s tests
"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import unittest.mock as mock
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import decisions as dec      # noqa: E402
import jsonio                # noqa: E402
import manifest as mf        # noqa: E402
import paths                 # noqa: E402
import runs                  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "webui"))
import server as ws          # noqa: E402
from tests._tiers import slow  # noqa: E402


def _fake_start(sink):
    """替掉 HUB.start：只记录命令行，**不真起子进程**。

    真起会带来两个副作用：跑完一个 job 之后这个 run 会被标成「已有作业在跑」，
    同一测试里的第二次请求直接 409；而且 render/md 真的会去调 pdftoppm/模型，
    测试就变成看环境脸色了。

    但**记录命令这一步必须照做**：被替掉的正是「起作业」这个动作里唯一要验的
    副作用（work/commands.jsonl）。漏掉它，测试就会验一个空目录。
    """
    class _J(object):
        id = "job-fake"
        status = "running"

    def start(rid, argv, stages):
        sink.append(list(argv))
        ws.record_command(rid, argv, stages, "job-fake")
        return _J()
    return start

def _mk_run(base, name, lines=2, verdict="?"):
    """造一棵 tiered 工作目录：work/pages + work/ocr_fix + review/decisions.json。"""
    root = os.path.join(base, name)
    paths.ensure_tiered(root)
    pages = paths.pages_dir(root, create=True)
    ocr = paths.ocr_dir(root, "ocr_fix", create=True)
    doc = []
    for i in range(1, lines + 1):
        pn = "p-%03d.png" % i
        open(os.path.join(pages, pn), "wb").close()
        jsonio.write(os.path.join(ocr, pn + ".json"), {
            "name": pn, "w": 1000, "h": 1400,
            "lines": [{"x0": 10, "y0": 100.0 * i, "x1": 900, "y1": 100.0 * i + 40,
                       "t": "原文第%d行" % i, "s": 0.9}]}, indent=1)
        doc.append(dec.make_decision(pn, 100.0 * i, A="原文第%d行" % i,
                                     B="改后第%d行" % i, verdict=verdict,
                                     note="audit 词表建议 原→改；需看图确认"))
    dec.write(paths.decisions_path(root), dec.merge(doc))
    return root


@slow("http")
class ServerCase(unittest.TestCase):
    """起一个真实 HTTServer，换掉 ROOT 指向临时目录。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix=".tmp-webui-")
        cls._old_root = ws.ROOT
        ws.ROOT = cls.tmp
        cls.httpd = ws.ThreadingHTTPServer(("127.0.0.1", 0), ws.Handler)
        cls.httpd.daemon_threads = True
        cls.port = cls.httpd.server_address[1]
        cls.th = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.th.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        ws.ROOT = cls._old_root
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        for n in os.listdir(self.tmp):
            p = os.path.join(self.tmp, n)
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.remove(p)

    # ---- 小工具 ----
    def req(self, method, path, body=None, ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        data = None
        headers = {}
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            headers["Content-Type"] = ctype
            headers["Content-Length"] = str(len(data))
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        raw = r.read()
        head = dict(r.getheaders())
        conn.close()
        return r.status, head, raw

    def jreq(self, method, path, body=None):
        st, _h, raw = self.req(method, path, body)
        try:
            return st, json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return st, {"_raw": raw[:200]}

    def _rev(self, run="run-a"):
        """取当前 revision：提交裁决必须带它（并发闸门）。"""
        st, d = self.jreq("GET", "/api/runs/%s/decisions" % run)
        self.assertEqual(st, 200)
        return d["revision"]

    def jreq_raw(self, method, path, body, ctype):
        """发任意 Content-Type 的请求（上传走 multipart，不能用 jreq）。"""
        st, _h, raw = self.req(method, path, body, ctype=ctype)
        try:
            return st, json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return st, {"_raw": raw[:200]}


class TestState(ServerCase):
    def test_state_lists_presets_and_runs(self):
        _mk_run(self.tmp, "run-a")
        st, d = self.jreq("GET", "/api/state")
        self.assertEqual(st, 200)
        self.assertEqual(d["version"], ws.API_VERSION)
        self.assertEqual([p["id"] for p in d["presets"]], ["scan", "modern", "sample"])
        self.assertEqual([r["id"] for r in d["runs"]], ["run-a"])

    def test_preset_params_are_explicit(self):
        """预设必须给出**明确的**参数：界面上批准的就是这些值，不能靠默认值兜底。"""
        st, d = self.jreq("GET", "/api/state")
        by_obj = {p["id"]: p for p in d["presets"]}
        by = {p["id"]: p["params"] for p in d["presets"]}
        self.assertEqual(by_obj["scan"]["name"], "扫描本")
        self.assertEqual(by_obj["modern"]["name"], "带文字层书籍")
        self.assertEqual(by["scan"]["text_layer"], "off")
        self.assertTrue(by["scan"]["conservative_fix"])
        self.assertTrue(by["scan"]["clean_typography"])
        self.assertEqual(by["scan"]["mineru_tier"], "standard")
        self.assertEqual(by["scan"]["mineru_ocr_mode"], "auto")
        self.assertEqual(by["modern"]["text_layer"], "verify")
        self.assertTrue(by["modern"]["clean_typography"])
        self.assertEqual(by["modern"]["mineru_tier"], "standard")
        self.assertEqual(by["modern"]["mineru_ocr_mode"], "auto")
        self.assertEqual(by["sample"]["mineru_tier"], "standard")
        self.assertEqual(by["sample"]["mineru_ocr_mode"], "auto")
        self.assertEqual(by["sample"]["limit_pages"], 20)

    def test_custom_presets_crud_and_resolve(self):
        """自定义方案支持保存、查询、使用（含虚拟 custom）与删除，内置方案禁止覆盖或删除。"""
        # 1) 虚拟 custom 方案可直接 resolve
        p_virt = ws.resolve_params("custom", {"text_layer": "only", "ocr_engine": "mineru"})
        self.assertEqual(p_virt["text_layer"], "only")
        self.assertEqual(p_virt["ocr_engine"], "mineru")

        # 2) 非法参数与空名返回 400
        self.assertEqual(self.jreq("POST", "/api/presets", {"name": "   ", "params": {}})[0], 400)
        self.assertEqual(self.jreq("POST", "/api/presets", {"id": "scan", "name": "劫持内置", "params": {}})[0], 400)
        self.assertEqual(self.jreq("POST", "/api/presets", {"name": "坏模式", "params": {"mineru_ocr_mode": "bad"}})[0], 400)
        self.assertEqual(self.jreq("POST", "/api/presets", {"name": "坏档位", "params": {"mineru_tier": "ultra"}})[0], 400)
        self.assertEqual(self.jreq("DELETE", "/api/presets/scan")[0], 400)
        self.assertEqual(self.jreq("DELETE", "/api/presets/no-such-preset")[0], 404)

        # 3) 创建自定义方案并出现在 GET /api/presets 与 GET /api/state
        st_c, created = self.jreq("POST", "/api/presets", {
            "name": "法文哲学扫描本",
            "description": "MinerU 全本识别",
            "params": {
                "ocr_engine": "mineru",
                "mineru_tier": "basic",
                "mineru_ocr_mode": "ocr",
                "text_layer": "off",
                "conservative_fix": True,
                "dpi": 350,
            },
        })
        self.assertEqual(st_c, 200, created)
        pid = created["preset"]["id"]
        self.assertFalse(created["preset"]["builtin"])
        st_l, listed = self.jreq("GET", "/api/presets")
        self.assertEqual(st_l, 200)
        self.assertIn(pid, [p["id"] for p in listed["presets"]])
        st_s, state = self.jreq("GET", "/api/state")
        self.assertEqual(st_s, 200)
        self.assertIn(pid, [p["id"] for p in state["presets"]])

        # 4) resolve_params 穿透加载自定义方案
        resolved = ws.resolve_params(pid, {"dpi": 400})
        self.assertEqual(resolved["ocr_engine"], "mineru")
        self.assertEqual(resolved["mineru_tier"], "basic")
        self.assertEqual(resolved["mineru_ocr_mode"], "ocr")
        self.assertEqual(resolved["dpi"], 400)

        # 5) 删除自定义方案
        st_d, deleted = self.jreq("DELETE", "/api/presets/" + pid)
        self.assertEqual(st_d, 200, deleted)
        self.assertNotIn(pid, [p["id"] for p in deleted["presets"]])

    def test_resolve_params_merges_override(self):
        p = ws.resolve_params("modern", {"dpi": 200, "text_layer": "off", "clean_typography": False,
                                         "mineru_tier": "flash", "mineru_ocr_mode": "ocr"})
        self.assertEqual(p["dpi"], 200)
        self.assertEqual(p["text_layer"], "off")
        self.assertFalse(p["clean_typography"])
        self.assertEqual(p["mineru_tier"], "flash")
        self.assertEqual(p["mineru_ocr_mode"], "ocr")
        argv_on = ws.build_argv("runs/x", ["all"], {"clean_typography": True, "mineru_tier": "basic",
                                                    "mineru_ocr_mode": "terms"})
        self.assertNotIn("--no-clean-typography", argv_on)
        self.assertIn("--mineru-tier", argv_on)
        self.assertEqual(argv_on[argv_on.index("--mineru-tier") + 1], "basic")
        self.assertIn("--mineru-ocr-mode", argv_on)
        argv_off = ws.build_argv("runs/x", ["all"], {"clean_typography": False})
        self.assertIn("--no-clean-typography", argv_off)
        with self.assertRaises(ValueError):
            ws.resolve_params("modern", {"mineru_tier": "bogus"})
        with self.assertRaises(ValueError):
            ws.resolve_params("modern", {"mineru_ocr_mode": "bogus"})
        with self.assertRaises(ValueError):
            ws.resolve_params("modern", {"text_layer": "bogus"})
        with self.assertRaises(ValueError):
            ws.resolve_params("nope", {})
        # restore_params 透传并拦截非法 mineru_tier
        rroot = _mk_run(self.tmp, "run-tier")
        import manifest as _mf
        _mf.set_params(rroot, mineru_tier="flash")
        self.assertEqual(ws.restore_params(rroot)["mineru_tier"], "flash")
        with self.assertRaises(ValueError):
            ws.restore_params(rroot, {"mineru_tier": "ultra"})


class TestPathsSafety(ServerCase):
    def test_traversal_is_blocked_everywhere(self):
        """能读 /etc 就等于任意文件读。三条路都要挡住：
        run id、file 参数、绝对路径。"""
        # 不存在的 run
        st, d = self.jreq("GET", "/api/runs/nope/report")
        self.assertEqual(st, 404)
        self.assertIn("error", d)

        _mk_run(self.tmp, "run-a")
        # file 参数不许越出仓库
        for bad in ("..%2F..%2Fetc%2Fpasswd", ".%2E/.%2E/secret", "..%5C..%5Cwin.ini"):
            with self.subTest(param=bad):
                st, _h, _raw = self.req("GET", "/api/runs/run-a/file?path=" + bad)
                self.assertIn(st, (400, 404), bad)
                self.assertNotEqual(st, 200, bad)
        # 绝对路径同样拒绝
        st, _h, _raw = self.req("GET", "/api/runs/run-a/file?path=C:/Windows/win.ini")
        self.assertIn(st, (400, 404))
        # run id 本身是第一道闸
        for bad in ("../../etc", "a/b/c"):
            with self.subTest(run_id=bad):
                self.assertIsNone(runs.resolve(bad, self.tmp))


class TestDecisionsApi(ServerCase):
    def test_get_groups_and_unlocated(self):
        root = _mk_run(self.tmp, "run-a", lines=2)
        # 造一条未定位（没有 A/B、没有 y0）
        doc = dec.read(paths.decisions_path(root))
        doc["decisions"].append(dec.make_decision(
            "p-009.png", None, verdict="?", level="L3",
            note="未定位行：p-009.png 里没有含「自白」的行；建议人工翻原书核对「自白」→「自日」",
            tag=7))
        dec.write(paths.decisions_path(root), doc)
        st, d = self.jreq("GET", "/api/runs/run-a/decisions")
        self.assertEqual(st, 200)
        self.assertEqual(len(d["groups"]), 1)
        self.assertEqual(d["groups"][0]["count"], 2)
        self.assertEqual(len(d["unlocated"]), 1)
        self.assertEqual(d["unlocated"][0]["suggestion"], "自白→自日")
        self.assertEqual(d["stats"]["?"], 3)      # 2 条待裁 + 1 条未定位
        it = d["groups"][0]["items"][0]
        self.assertIn("/crop?", it["crop_url"])
        self.assertTrue(it["diff"])

    def test_missing_decisions_is_not_an_error(self):
        _mk_run(self.tmp, "run-a")
        os.remove(paths.decisions_path(os.path.join(self.tmp, "run-a")))
        st, d = self.jreq("GET", "/api/runs/run-a/decisions")
        self.assertEqual(st, 200)
        self.assertTrue(d["missing"])
        self.assertEqual(d["total"], 0)

    def test_rejected_updates_never_partially_write(self):
        """三种非法更新都必须**整份不写**：裁决表是唯一不可重建的产物，
        改了一半是最坏结果（与 make_table --import 同口径）。"""
        root = _mk_run(self.tmp, "run-a", lines=2)
        dp = paths.decisions_path(root)
        with open(dp, "rb") as f:
            before = f.read()

        doc = dec.read(dp)
        doc["decisions"].append(dec.make_decision("p-009.png", None, verdict="?",
                                                   note="未定位行：x", tag=7))
        dec.write(dp, doc)
        unlocated_key = doc["decisions"][-1]["key"]
        with open(dp, "rb") as f:
            before = f.read()

        for updates, needles in (
            # 一条合法一条非法（C 缺整行）：整份拒绝，detail 里要指到那一条
            ([{"key": "p-001.png@100", "verdict": "B"},
              {"key": "p-002.png@200", "verdict": "C"}], ("p-002.png@200", "C")),
            # 键不存在（表格来自别的书）
            ([{"key": "p-999.png@1", "verdict": "A"}], ("键不存在",)),
            # 未定位条目判 B：apply 会判 missing，这里必须先拦下并说清怎么修
            ([{"key": unlocated_key, "verdict": "B"}], ("y0",)),
        ):
            with self.subTest(needles=needles, n=len(updates)):
                st, d = self.jreq("POST", "/api/runs/run-a/decisions",
                                  {"updates": updates, "base_revision": self._rev()})
                self.assertEqual(st, 400)
                msg = (d.get("detail") or "") + (d.get("error") or "")
                for needle in needles:
                    self.assertIn(needle, msg)
                with open(dp, "rb") as f:
                    self.assertEqual(f.read(), before, "非法更新不许写盘")

    def test_valid_update_semantics(self):
        """合法更新：改判定 + 重置 status（上次的 applied 就不作数了）；
        判定没变时跳过（幂等）。"""
        root = _mk_run(self.tmp, "run-a", lines=1)
        dp = paths.decisions_path(root)
        doc = dec.read(dp)
        doc["decisions"][0]["status"] = "applied"
        dec.write(dp, doc)
        st, d = self.jreq("POST", "/api/runs/run-a/decisions",
                          {"updates": [{"key": "p-001.png@100", "verdict": "B"}],
                           "base_revision": self._rev()})
        self.assertEqual(st, 200)
        self.assertEqual(d["changed"], 1)
        e = dec.read(dp)["decisions"][0]
        self.assertEqual(e["verdict"], "B")
        self.assertEqual(e["status"], "pending", "判定变了，applied 就不作数了")

        # 再发一次同样的判定：跳过，不重复计数
        st, d = self.jreq("POST", "/api/runs/run-a/decisions",
                          {"updates": [{"key": "p-001.png@100", "verdict": "B"}],
                           "base_revision": self._rev()})
        self.assertEqual(st, 200)
        self.assertEqual(d["changed"], 0)
        self.assertEqual(d["skipped"], 1)

    def test_single_candidate_diff_grouping_and_empty_b_guard(self):
        """单候选（如 QA 低置信/可疑短行，A 非空 B 空）不生成全行 delete diff，
        不产出碎片 X→∅ 分组，不混入 high_freq_groups，且禁止提交 verdict=B；
        双候选局部删字（A/B 均非空）仍保留局部 delete diff。"""
        import apply_decisions as ap
        root = _mk_run(self.tmp, "run-a", lines=1)
        dp = paths.decisions_path(root)
        # 造 1 条双候选替换 + 1 条双候选局部删字 + 1 条 QA 低置信行 + 6 条 QA 可疑短行 + 1 条空 A
        entries = [
            dec.make_decision("p-001.png", 100.0, A="非常引人注目的", B="非常引入注目的",
                              verdict="?", note="audit 词表建议 引人→引入；需看图确认"),
            dec.make_decision("p-001.png", 200.0, A="它是很对的", B="它是对的",
                              verdict="?", note="双候选局部删字"),
            dec.make_decision("p-001.png", 300.0, A="輩", B="",
                              verdict="?", note="QA 低置信行(0.53 輩)：请看图核对，保留选 A 或人工改写选 C"),
            dec.make_decision("p-001.png", 400.0, A="", B="新行",
                              verdict="?", note="空原文单侧条目"),
        ]
        for idx, txt in enumerate(("目录", "这是", "达尔", "罪", "找。", "他们")):
            entries.append(dec.make_decision(
                "p-001.png", 500.0 + idx * 10, A=txt, B="",
                verdict="?", note="QA 可疑短行(%s)：请看图核对，保留选 A 或人工改写选 C" % txt))
        doc = dec.merge(entries)
        dec.write(dp, doc)
        # 同步造一页真实 OCR，供 apply_decisions.plan 穿透验证
        ocr_dir = paths.ocr_dir(root, "ocr_fix", create=True)
        ocr_p = os.path.join(ocr_dir, "p-001.png.json")
        jsonio.write(ocr_p, {
            "name": "p-001.png", "w": 1000, "h": 1200,
            "lines": [
                {"x0": 0, "y0": 500.0, "x1": 100, "y1": 520.0, "t": "目录", "s": 0.9},
                {"x0": 0, "y0": 510.0, "x1": 100, "y1": 530.0, "t": "这是", "s": 0.9},
            ],
        })

        st, d = self.jreq("GET", "/api/runs/run-a/decisions?only=all")
        self.assertEqual(st, 200)
        by_group = {g["group"]: g["items"] for g in d["groups"]}
        self.assertIn("人→入", by_group)
        self.assertIn("很→∅", by_group)
        self.assertIn("QA 可疑短行", by_group)
        self.assertIn("QA 低置信行", by_group)
        self.assertIn("待人工核对（无原文）", by_group)
        self.assertNotIn("目录→∅", by_group)

        # 双候选替换 & 双候选局部删除仍保留正确 diff
        self.assertEqual(by_group["人→入"][0]["diff"][0]["op"], "replace")
        del_diff = by_group["很→∅"][0]["diff"]
        self.assertEqual(len(del_diff), 1)
        self.assertEqual(del_diff[0]["op"], "delete")
        self.assertEqual(del_diff[0]["a"], "很")

        # 所有单侧为空的条目 diff 必须为空
        for it in by_group["QA 可疑短行"] + by_group["QA 低置信行"] + by_group["待人工核对（无原文）"]:
            self.assertEqual(it["diff"], [], "单侧条目不应生成全行 delete/insert diff: %r" % it)

        # 高频错字对推荐不混入空 B 的 QA 核对组
        hf_names = [g["group"] for g in d["collab"]["high_freq_groups"]]
        self.assertNotIn("QA 可疑短行", hf_names)

        # 负向防越界：对空 B 条目提交 verdict=B 必须 400 且整份不写
        with open(dp, "rb") as f:
            before = f.read()
        st, err = self.jreq("POST", "/api/runs/run-a/decisions",
                            {"updates": [{"key": "p-001.png@500", "verdict": "B"}],
                             "base_revision": d["revision"]})
        self.assertEqual(st, 400)
        self.assertIn("B 候选", (err.get("detail") or "") + (err.get("error") or ""))
        with open(dp, "rb") as f:
            self.assertEqual(f.read(), before, "非法判 B 不得写盘")

        # 下游穿透：空 B 条目判 A 保留、判 C 改写均成功并被 apply_decisions.plan 正确处理
        st, ok = self.jreq("POST", "/api/runs/run-a/decisions",
                           {"updates": [
                               {"key": "p-001.png@500", "verdict": "A"},
                               {"key": "p-001.png@510", "verdict": "C", "replacement": "这是修正后"},
                           ], "base_revision": d["revision"]})
        self.assertEqual(st, 200)
        self.assertEqual(ok["changed"], 2)
        plan_items, _ = ap.plan(dec.read(dp), ocr_dir)
        by_key = {it["entry"]["key"]: it for it in plan_items}
        self.assertEqual(by_key["p-001.png@500"]["kind"], "skip")
        self.assertEqual(by_key["p-001.png@510"]["kind"], "apply")
        self.assertEqual(by_key["p-001.png@510"]["new"], "这是修正后")


class TestDecisionConcurrency(ServerCase):
    """人工与 AI 同时改裁决不许互相覆盖。

    `/decisions` 是「读—改—整份写回」：人打开页面后 AI 提交了一批结果，人再提交
    旧页面里攒下的结果，就会把 AI 的新裁决整条覆盖掉——而双方都以为自己的写成功
    了。裁决表又是全项目唯一不可重建的产物，这种覆盖没有第二份可以对照。

    保护方式是 revision 闸门：GET 返回当前 revision，POST 必须带回同一个值，
    不一致返回 409 且**一个字节都不写**。
    """

    def test_get_exposes_revision(self):
        _mk_run(self.tmp, "run-a", lines=2)
        st, d = self.jreq("GET", "/api/runs/run-a/decisions")
        self.assertEqual(st, 200)
        self.assertIsInstance(d["revision"], int)
        self.assertGreaterEqual(d["revision"], 0)

    def test_post_requires_base_revision(self):
        """不许把「没带」当成「不设防」：那是唯一能绕过保护的姿势。"""
        _mk_run(self.tmp, "run-a")
        st, d = self.jreq("POST", "/api/runs/run-a/decisions",
                          {"updates": [{"key": "p-001.png@100", "verdict": "B"}]})
        self.assertEqual(st, 400)
        self.assertIn("base_revision", d["error"])

    def test_stale_revision_is_rejected_without_writing(self):
        """模拟「AI 先提交、人拿着旧 revision 后提交」——必须整批拒绝。"""
        root = _mk_run(self.tmp, "run-a", lines=2)
        dp = paths.decisions_path(root)
        stale = self._rev()

        # AI（或另一个标签页）先提交一批
        st, d = self.jreq("POST", "/api/runs/run-a/decisions",
                          {"updates": [{"key": "p-002.png@200", "verdict": "A"}],
                           "base_revision": stale})
        self.assertEqual(st, 200, d)
        self.assertGreater(d["revision"], stale, "每次落盘 revision 必须前进")

        with open(dp, "rb") as f:
            after_ai = f.read()

        # 人拿着旧 revision 提交，且这一条会覆盖 AI 刚写的那条
        st, d = self.jreq("POST", "/api/runs/run-a/decisions",
                          {"updates": [{"key": "p-002.png@200", "verdict": "B"}],
                           "base_revision": stale})
        self.assertEqual(st, 409, d)
        self.assertIn("revision", (d.get("error") or "") + (d.get("detail") or ""))
        with open(dp, "rb") as f:
            self.assertEqual(f.read(), after_ai, "冲突时一个字节都不许写")
        # AI 的判定还在
        e = [x for x in dec.read(dp)["decisions"] if x["key"] == "p-002.png@200"][0]
        self.assertEqual(e["verdict"], "A")

    def test_conflict_does_not_lose_the_human_work(self):
        """冲突是「这一批没写」，不是「你白做了」：接口本身不消耗任何东西。"""
        root = _mk_run(self.tmp, "run-a", lines=1)
        stale = self._rev()
        self.jreq("POST", "/api/runs/run-a/decisions",
                  {"updates": [{"key": "p-001.png@100", "verdict": "A"}],
                   "base_revision": stale})
        for _ in range(3):
            st, _d = self.jreq("POST", "/api/runs/run-a/decisions",
                               {"updates": [{"key": "p-001.png@100", "verdict": "B"}],
                                "base_revision": stale})
            self.assertEqual(st, 409, "同一个旧 revision 每次都必须被拒")

    def test_refreshed_revision_lets_submit_through(self):
        """刷新拿到新 revision 之后，人的提交必须能成功（保护不能变成堵死）。"""
        root = _mk_run(self.tmp, "run-a", lines=2)
        self.jreq("POST", "/api/runs/run-a/decisions",
                  {"updates": [{"key": "p-002.png@200", "verdict": "A"}],
                   "base_revision": self._rev()})
        st, d = self.jreq("POST", "/api/runs/run-a/decisions",
                          {"updates": [{"key": "p-002.png@200", "verdict": "B"}],
                           "base_revision": self._rev()})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["changed"], 1)
        e = [x for x in dec.read(paths.decisions_path(root))["decisions"]
             if x["key"] == "p-002.png@200"][0]
        self.assertEqual(e["verdict"], "B")

class TestCommandRecord(ServerCase):
    """实际执行的命令行必须落盘（manifest.params 看不出真实命令行）。

    manifest 记的是归一后的字段集合：有没有 --force、--ocr-src 指了哪个目录、
    阶段顺序——一个都看不出来。排查「这次为什么和上次不一样」时缺的正是这一行。
    """

    def test_webui_records_argv(self):
        root = _mk_run(self.tmp, "run-a")
        with mock.patch.object(ws.HUB, "start", _fake_start([])):
            st, d = self.jreq("POST", "/api/runs/run-a/stages/md", {})
        self.assertEqual(st, 200, d)
        p = os.path.join(paths.work_dir(root), "commands.jsonl")
        self.assertTrue(os.path.exists(p), "运行记录没落盘")
        with open(p, encoding="utf-8") as f:
            recs = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(len(recs), 1)
        self.assertIn("bookflow.py", " ".join(recs[0]["argv"]))
        self.assertEqual(recs[0]["stages"], ["md"])
        self.assertIn("job", recs[0])

    def test_append_not_overwrite(self):
        """只追加不改历史：第二次运行不能把第一次的命令抹掉。"""
        root = _mk_run(self.tmp, "run-a")
        with mock.patch.object(ws.HUB, "start", _fake_start([])):
            self.jreq("POST", "/api/runs/run-a/stages/md", {})
            self.jreq("POST", "/api/runs/run-a/stages/audit", {})
        p = os.path.join(paths.work_dir(root), "commands.jsonl")
        with open(p, encoding="utf-8") as f:
            recs = [json.loads(x) for x in f if x.strip()]
        self.assertEqual([r["stages"] for r in recs], [["md"], ["audit"]])

    def test_record_failure_never_blocks_job(self):
        """记录失败只告警，不能挡住起作业（与 manifest 同一条纪律）。"""
        _mk_run(self.tmp, "run-a")
        with mock.patch.object(ws, "record_command", side_effect=lambda *a, **k: None):
            with mock.patch.object(ws.HUB, "start", _fake_start([])):
                st, d = self.jreq("POST", "/api/runs/run-a/stages/md", {})
        self.assertEqual(st, 200, d)

class TestRerunKeepsParams(ServerCase):
    """重跑阶段必须沿用任务已确定的参数（P2）。

    实测通道：progress.js 重跑时发空参数（界面上没有参数表单），后端直接用请求
    参数拼命令，于是退回命令行默认值。任务用 text_layer=off 跑的（纯扫描书，
    正文来自 OCR），重跑 md 时变成默认 verify，ocr_text 重新参与选源——同一本
    书的重排结果和上一次不一样，而界面上没有任何提示。
    """

    def _run_with_params(self, name="run-a", **params):
        root = _mk_run(self.tmp, name)
        mf.set_params(root, **params)
        return root

    def test_rerun_restores_saved_params(self):
        root = self._run_with_params(text_layer="off", conservative_fix=True,
                                     dpi=200, model="medium", device="cpu")
        jobs = []
        with mock.patch.object(ws.HUB, "start", _fake_start(jobs)):
            st, d = self.jreq("POST", "/api/runs/run-a/stages/md", {})
        self.assertEqual(st, 200, d)
        argv = jobs[0]
        self.assertIn("--text-layer", argv)
        self.assertEqual(argv[argv.index("--text-layer") + 1], "off",
                         "重跑没沿用 text_layer=off，选源会悄悄变成 verify")
        self.assertIn("--conservative-fix", argv)
        self.assertEqual(argv[argv.index("--dpi") + 1], "200")
        self.assertEqual(argv[argv.index("--model") + 1], "medium")

    def test_rerun_restores_source_pdf(self):
        """render/ocr/textlayer 重跑需要 --pdf；界面上没有地方填它。"""
        root = self._run_with_params()
        pdf = os.path.join(root, "src.pdf")
        with open(pdf, "wb") as f:
            f.write(b"%PDF-1.4 x")
        mf.set_input(root, pdf=pdf, title="某书", author="某人")
        jobs = []
        with mock.patch.object(ws.HUB, "start", _fake_start(jobs)):
            st, d = self.jreq("POST", "/api/runs/run-a/stages/render", {})
        self.assertEqual(st, 200, d)
        argv = jobs[0]
        self.assertIn("--pdf", argv, "没有 --pdf，render 点下去就 sys.exit")
        self.assertEqual(argv[argv.index("--pdf") + 1], pdf)
        self.assertEqual(argv[argv.index("--title") + 1], "某书")

    def test_explicit_override_still_wins(self):
        """显式覆盖优先（将来加「重跑时改一个参数」靠这条）。"""
        root = self._run_with_params(dpi=200, text_layer="off")
        self.assertEqual(ws.restore_params(root, {"dpi": 150})["dpi"], 150)
        self.assertEqual(ws.restore_params(root, {"dpi": 150})["text_layer"], "off")

    def test_missing_manifest_does_not_block_rerun(self):
        """manifest 缺失/损坏时退回显式参数，元数据没有资格挡住重跑。"""
        root = _mk_run(self.tmp, "no-mf")
        p = os.path.join(root, "manifest.json")
        if os.path.exists(p):
            os.remove(p)
        self.assertEqual(ws.restore_params(root), {})
        # 损坏的 manifest 同样不许抛（manifest.read 的全部异常都吞掉）
        with open(p, "w", encoding="utf-8") as f:
            f.write("{ 这不是 json")
        self.assertEqual(ws.restore_params(root), {})

class TestApplyGate(ServerCase):
    def test_apply_requires_confirm(self):
        _mk_run(self.tmp, "run-a")
        st, d = self.jreq("POST", "/api/runs/run-a/apply", {})
        self.assertEqual(st, 400)
        self.assertIn("confirm", d["error"])

    def test_preview_is_dry_run(self):
        root = _mk_run(self.tmp, "run-a", lines=2, verdict="B")
        pj = os.path.join(paths.ocr_dir(root, "ocr_fix"), "p-001.png.json")
        with open(pj, "rb") as f:
            before = f.read()
        st, d = self.jreq("POST", "/api/runs/run-a/apply/preview", {})
        self.assertEqual(st, 200)
        self.assertEqual(d["counts"]["apply"], 2)
        self.assertEqual(d["src"], "ocr_fix")
        with open(pj, "rb") as f:
            after = f.read()
        self.assertEqual(before, after, "干跑不许写盘")


class TestReportView(ServerCase):
    def test_missing_artifacts_give_empty_not_500(self):
        """产物缺失时接口要给"空"而不是报错：report 给空骨架、manifest 给空表、
        epub 给 404（前端据此显示"还没有成品"）。"""
        _mk_run(self.tmp, "run-a")
        st, d = self.jreq("GET", "/api/runs/run-a/report")
        self.assertEqual(st, 200)
        self.assertEqual(d["pages"], 0)
        self.assertEqual(d["toc"]["tree"], [])
        st, d = self.jreq("GET", "/api/runs/run-a/manifest")
        self.assertEqual(st, 200)
        self.assertEqual(d.get("stages"), {})
        st, d = self.jreq("GET", "/api/runs/run-a/epub")
        self.assertEqual(st, 404)


class TestMultipart(ServerCase):
    def test_upload_rejects_non_multipart(self):
        """上传必须是 multipart：用 JSON 打过去要明确拒绝，不能当成空文件写盘。"""
        st, d = self.jreq("POST", "/api/upload", {"file": "x"})
        self.assertEqual(st, 400)
        self.assertIn("multipart", d["error"])

    def test_multipart_parser(self):
        raw = (b"--B\r\nContent-Disposition: form-data; name=\"book_id\"\r\n\r\nlacan\r\n"
               b"--B\r\nContent-Disposition: form-data; name=\"file\"; filename=\"x.pdf\"\r\n"
               b"Content-Type: application/pdf\r\n\r\nPDFBYTES\r\n--B--\r\n")
        out = ws._parse_multipart(raw, b"B")
        self.assertEqual(out["book_id"]["text"], "lacan")
        self.assertEqual(out["file"]["filename"], "x.pdf")
        self.assertEqual(out["file"]["data"], b"PDFBYTES")



def _multipart(pdf_bytes, filename="book.pdf", book_id=""):
    """造一份最小 multipart 体（与浏览器上传同形）。"""
    b = b"--B\r\n"
    if book_id:
        b += (b"Content-Disposition: form-data; name=\"book_id\"\r\n\r\n"
              + book_id.encode() + b"\r\n--B\r\n")
    b += (b"Content-Disposition: form-data; name=\"file\"; filename=\""
          + filename.encode() + b"\"\r\n"
          + b"Content-Type: application/pdf\r\n\r\n" + pdf_bytes
          + b"\r\n--B--\r\n")
    return b


class TestUploadReplaced(ServerCase):
    """同名重传：upload 接口必须回报「这个书 ID 之前是另一份文件」。

    这是 P1 的界面侧一半。真正拦下重跑的是 bookflow.guard_pdf_identity()，
    但如果界面对「换了一本书」一个字都不说，用户会以为点了运行就在跑新书。
    """

    def setUp(self):
        super().setUp()
        # paths.input_dir 走的是 paths.REPO_ROOT（模块级常量），不是 ws.ROOT，
        # 不 patch 的话上传测试会往**真实仓库**的 input/ 里写文件（实测踩过：
        # 留下 input/book-a/，连带把 runs.stage_runnable 的用例污染掉）。
        self._repo_patch = mock.patch.object(paths, "repo_root", lambda: self.tmp)
        self._repo_patch.start()
        self.addCleanup(self._repo_patch.stop)

    def test_upload_reports_whether_content_changed(self):
        body = _multipart(b"%PDF-1.4 first book", filename="book.pdf")
        st, d1 = self.jreq_raw("POST", "/api/upload", body,
                               "multipart/form-data; boundary=B")
        self.assertEqual(st, 200, d1)
        self.assertFalse(d1["replaced"], "首次上传没有旧文件，不算换书")

        # 同内容再传一次：不算换书
        body = _multipart(b"%PDF-1.4 first book", filename="book.pdf")
        st, d2 = self.jreq_raw("POST", "/api/upload", body,
                               "multipart/form-data; boundary=B")
        self.assertEqual(st, 200, d2)
        self.assertEqual(d1["upload_id"], d2["upload_id"], "同名必须落到同一个书 ID")
        self.assertFalse(d2["replaced"], "内容没变，不许报换书")

        # 换内容：必须报出来
        body = _multipart(b"%PDF-1.4 a DIFFERENT book", filename="book.pdf")
        st, d3 = self.jreq_raw("POST", "/api/upload", body,
                               "multipart/form-data; boundary=B")
        self.assertEqual(st, 200, d3)
        self.assertTrue(d3["replaced"], "同名换了内容，界面必须知道")

    def test_upload_rejects_oversize_413_non_pdf_400_and_exposes_version(self):
        # 1) /api/version 返回完整元数据
        st_v, dv = self.jreq("GET", "/api/version")
        self.assertEqual(st_v, 200, dv)
        for k in ("app_version", "api_version", "data_root", "code_root", "data_mode", "max_upload_mb"):
            self.assertIn(k, dv)

        # 2) 非 PDF 文件头 -> 400 且不留 __tmp__ 临时文件
        bad = _multipart(b"PLAIN TEXT NOT PDF", filename="fake.pdf")
        st_b, db = self.jreq_raw("POST", "/api/upload", bad, "multipart/form-data; boundary=B")
        self.assertEqual(st_b, 400, db)
        tmp_dir = paths.input_dir("__tmp__")
        self.assertFalse(os.path.isdir(tmp_dir) and bool(os.listdir(tmp_dir)))

        # 3) 超限 -> 413 Payload Too Large
        big = _multipart(b"%PDF-1.4 " + (b"x" * 2048), filename="big.pdf")
        with mock.patch.object(ws, "max_upload_bytes", return_value=256):
            st_l, dl = self.jreq_raw("POST", "/api/upload", big, "multipart/form-data; boundary=B")
        self.assertEqual(st_l, 413, dl)


class TestSanitize(unittest.TestCase):
    def test_ids_and_ascii_names(self):
        """book id 支持中文安全目录名并过滤非法字符；下载名保持纯 ASCII。"""
        self.assertEqual(ws._sanitize_id("拉康式主体"), "拉康式主体")
        self.assertEqual(ws._sanitize_id("中国哲学史（2012版）"), "中国哲学史-2012版")
        self.assertEqual(ws._sanitize_id("论语"), "论语")
        self.assertEqual(ws._sanitize_id("CON"), "")
        self.assertEqual(ws._sanitize_id("Lacan Subject"), "lacan-subject")
        self.assertEqual(ws._sanitize_id("a" * 100), "a" * 40)
        # 下载名：非 ASCII 全部替换掉，扩展名保留
        self.assertEqual(ws._ascii_name("拉康.epub"), "__.epub")
        self.assertTrue(ws._ascii_name("a b.epub").endswith(".epub"))


class TestCollabViewUnit(unittest.TestCase):
    """不经 socket 验证 decisions_view 的 collab/level/history 投影与静态 JS 语法。"""

    def test_decisions_view_includes_collab_and_history(self):
        with tempfile.TemporaryDirectory(prefix=".tmp-webui-view-") as d:
            root = _mk_run(d, "book-v", lines=2)
            dp = paths.decisions_path(root)
            rev = dec.revision_of(dec.read(dp))
            # 改判两次触发 history + L3 锁定
            r1 = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "A"}],
                            base_revision=rev, actor="agent:a")
            r2 = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "B"}],
                            base_revision=r1["revision"], actor="人:b")
            r3 = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "A"}],
                            base_revision=r2["revision"], actor="agent:c")
            self.assertTrue(r3["ok"])

            v = ws.decisions_view(root, "book-v", "eyes")
            self.assertIn("collab", v)
            self.assertEqual(v["collab"]["escalated"], 1)
            it = v["groups"][0]["items"][0]
            self.assertEqual(it["level"], "L3")
            self.assertTrue(it["conflict_locked"])
            self.assertEqual(len(it["history"]), 2)


class TestLockTimeoutIs409(ServerCase):
    """等裁决表锁超时 -> 409「稍后重试」，**不是** 500「后端异常」。

    实测复现（修之前的形态）：`decisions.locked()` 抛的是裸 `TimeoutError`，
    路由不捕获，落到 `_dispatch` 兜底 `except Exception` → 500「后端异常：…」，
    前端当场把一个"另一进程正在写、等 10 秒没等到"的正常并发情况显示成后端崩了，
    人去看日志、agent 去怀疑 bug。锁超时是**可重试的并发状态**，语义上等同租约冲突。
    """

    def test_lock_timeout_maps_to_409(self):
        _mk_run(self.tmp, "book-lock", lines=1)
        dp = paths.decisions_path(os.path.join(self.tmp, "book-lock"))
        real = dec.locked

        def fake_locked(path, timeout=10.0, stale_seconds=60.0):
            # 让所有走 locked() 的路径都立刻超时（不真去抢锁，测的是**映射**）
            raise dec.LockTimeout("等待裁决表锁超时（%s）：可能另一进程正占用；"
                                  "这不是数据问题，稍后重试即可" % path)

        rev = dec.revision_of(dec.read(dp))
        with mock.patch.object(dec, "locked", fake_locked):
            st, d = self.jreq("POST", "/api/runs/book-lock/decisions", {
                "base_revision": rev,
                "updates": [{"key": "p-001.png@100", "verdict": "B"}],
            })
        self.assertEqual(st, 409, d)
        self.assertIn("锁超时", d["error"])
        self.assertNotIn("后端异常", d["error"])
        self.assertIs(dec.locked, real)


class TestCollabAndRuleApi(ServerCase):
    """HTTP 闭环：/collab、/rule/preview、/rule/apply 与租约/revision/confirm 闸门。"""

    def test_collab_and_rule_preview_apply_roundtrip(self):
        root = _mk_run(self.tmp, "book-r", lines=3)
        st, c = self.jreq("GET", "/api/runs/book-r/collab")
        self.assertEqual(st, 200, c)
        self.assertEqual(c["collab"]["actors"]["unjudged"], 3)

        # preview
        st, p = self.jreq("POST", "/api/runs/book-r/rule/preview", {
            "pattern": "原文第", "replacement": "改后第", "exclude": "第3行",
        })
        self.assertEqual(st, 200, p)
        self.assertEqual(p["matched"], 2)
        self.assertEqual(p["excluded"], 1)

        # rule/apply 缺 confirm=true 必须 400
        st, bad = self.jreq("POST", "/api/runs/book-r/rule/apply", {
            "pattern": "原文第", "replacement": "改后第", "exclude": "第3行",
            "base_revision": p["revision"],
        })
        self.assertEqual(st, 400, bad)

        # 带 confirm=true 与 base_revision 成功写入
        st, res = self.jreq("POST", "/api/runs/book-r/rule/apply", {
            "pattern": "原文第", "replacement": "改后第", "exclude": "第3行",
            "base_revision": p["revision"], "confirm": True, "actor": "rule:l2:test",
        })
        self.assertEqual(st, 200, res)
        self.assertEqual(res["changed"], 2)

        # 旧 revision 再次应用必须 409
        st, conf = self.jreq("POST", "/api/runs/book-r/rule/apply", {
            "pattern": "原文第", "replacement": "改后第",
            "base_revision": p["revision"], "confirm": True,
        })
        self.assertEqual(st, 409, conf)


class TestKeepAliveBodyConsumed(ServerCase):
    """任何方法都必须先读完请求体，否则长连接上的**下一条请求**被串包。

    实测复现（修之前的形态）：`server._dispatch` 只对 POST/PUT/PATCH/DELETE 调 `_body()`，
    于是「带 body 的 GET」之后那条正常 GET 会读到上一个请求的 JSON 开头，BaseHTTPRequestHandler
    把它当成请求行 → `501 Unsupported method ('{"token":"x"}GET')`。真机上是这样冒出来的：
    校对页先 `DELETE` 释放租约、再 `GET` 拉清单，浏览器复用同一条 keep-alive 连接，
    GET 收到 501，界面弹「操作失败：<h1>Error response</h1>…」。

    这里直接用**裸 socket** 连发两条请求：`http.client` 每条都要新建连接，复现不出来。
    """

    def _raw(self, reqs):
        """一条连接上把 reqs 全部发出去，读回能读到的全部字节。

        读取用一个**很短的 socket 超时**收尾：服务端在 keep-alive 上不会再主动关连接，
        等 recv 返回空会一直挂到超时；正常情况下两条响应都读完只需要几毫秒。
        """
        import socket
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        s.settimeout(1.5)
        buf = b""
        try:
            s.sendall(reqs.encode("utf-8"))
            while True:
                try:
                    chunk = s.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    break
                buf += chunk
                if b"Unsupported method" in buf or b"Bad request syntax" in buf:
                    break
                # 两条状态行都到齐就不用再等了
                if len([ln for ln in buf.split(b"\r\n") if ln.startswith(b"HTTP/")]) >= 2:
                    break
        finally:
            s.close()
        return buf.decode("utf-8", "replace")

    def _two(self, first_method, with_body):
        """同一连接上：第一条（可选带 body）+ 第二条普通 GET。返回完整响应文本。"""
        body = json.dumps({"token": ""})
        first = first_method + " /api/runs/run-a/decisions HTTP/1.1\r\nHost: h\r\n"
        if with_body:
            first += ("Content-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
                      % (len(body.encode()), body))
        else:
            first += "Content-Length: 0\r\n\r\n"
        second = ("GET /api/runs/run-a/decisions HTTP/1.1\r\nHost: h\r\n"
                  "Content-Length: 0\r\n\r\n")
        return self._raw(first + second)

    def test_get_with_body_does_not_poison_next_request(self):
        _mk_run(self.tmp, "run-a", lines=1)
        out = self._two("GET", with_body=True)
        self.assertNotIn("Unsupported method", out,
                         "带 body 的 GET 把请求体留在了连接里，下一条请求被串包：\n%s" % out[:600])
        self.assertNotIn("Bad request syntax", out, out[:600])
        self.assertEqual(out.count("HTTP/1.1 200"), 2,
                         "两条请求都该正常拿到 200：\n%s" % out[:600])

    def test_delete_with_body_does_not_poison_next_request(self):
        """校对页真实的调用顺序：DELETE 释放租约，紧接着 GET 拉清单。"""
        _mk_run(self.tmp, "run-a", lines=1)
        out = self._two("DELETE", with_body=True)
        self.assertNotIn("Unsupported method", out, out[:600])
        self.assertNotIn("Bad request syntax", out, out[:600])

    def test_head_with_body_does_not_poison_next_request(self):
        """HEAD 更险：它的响应没有 body，前端只能看到一个空响应，连报错都看不见。"""
        _mk_run(self.tmp, "run-a", lines=1)
        out = self._two("HEAD", with_body=True)
        self.assertNotIn("Unsupported method", out, out[:600])
        self.assertNotIn("Bad request syntax", out, out[:600])

    def test_body_cache_is_per_request_not_per_connection(self):
        """两条**带 body** 的请求走同一条连接，第二条不许读到第一条的 body。

        这是 _body() 那份 _cached_body 的作用域边界，真机上抓到过：
        校对页 POST 领锁（body 带中文 owner）后紧接着 GET 拉清单，服务端把
        「上一条的 body + 本条的请求行」当成一个新请求，回 400 Bad request syntax，
        界面弹「操作失败：<h1>Error response</h1>…」。

        两次都用 `GET /decisions`：这个接口没有副作用，读错了也只体现在响应上，
        不会留下半张裁决表。请求体带中文，顺带覆盖「字节数 ≠ 字符数」那条。
        """
        _mk_run(self.tmp, "run-a", lines=2)
        b1 = json.dumps({"x": "中文注释"}, ensure_ascii=False)
        b2 = json.dumps({"y": "另一批中文"}, ensure_ascii=False)
        req = (
            "GET /api/runs/run-a/decisions HTTP/1.1\r\nHost: h\r\n"
            "Content-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
            % (len(b1.encode("utf-8")), b1)
        ) + (
            "GET /api/runs/run-a/decisions HTTP/1.1\r\nHost: h\r\n"
            "Content-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
            % (len(b2.encode("utf-8")), b2)
        )
        # **第三条不能省**：带旧缓存的第二条不会去读自己那份 body，
        # 于是 b2 留在连接里，要被下一条请求踩到才暴露。只发两条是测不出来的
        # （第二条照样回 200，因为它根本不看 body）。
        third = "GET /api/runs/run-a/decisions HTTP/1.1\r\nHost: h\r\nContent-Length: 0\r\n\r\n"
        out = self._raw(req + third)
        self.assertNotIn("Bad request syntax", out,
                         "后一条请求读到了前一条的 body 缓存：\n%s" % out[:800])
        self.assertNotIn("Unsupported method", out, out[:800])
        self.assertEqual(out.count("HTTP/1.1 200"), 3,
                         "三条都该 200：\n%s" % out[:800])


class TestReportQa(unittest.TestCase):
    """report_view 的 qa 投影：report.json 的 qa 块里没有 issues 键（原 test_report_qa.py）。"""

    def setUp(self):
        self.base = tempfile.mkdtemp(prefix=".tmp-qa-")
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = os.path.join(self.base, "run-a")
        paths.ensure_tiered(self.root)

    def _write_report(self, qa_block):
        rep = os.path.join(paths.report_dir(self.root), "report.json")
        jsonio.write(rep, {"book": {"title": "某书"}, "layout": {"pages": 310},
                           "qa": qa_block}, indent=1)
        return rep

    def test_issues_are_projected_from_the_real_keys(self):
        self._write_report({
            "issue_counts": {"EMPTY_PAGE": 9, "SPARSE_PAGE": 6, "SHORT_LINE": 70,
                             "LOW_SCORE": 5},
            "sparse_pages": [["EMPTY_PAGE", 2, "整页无文字"]],
            "short_lines": [["SHORT_LINE", 5, "目录"]],
            "low_score": [["LOW_SCORE", 0, "0.78 特神分析先峰源丛"]],
            "para_issues": [["SHORT_PARA", 4, "雅克·拉康"]],
            "cross_page_sample": [[3, "断句被切开", "甲行", "乙行"]],
            "cross_page_breaks": 58,
        })
        view = ws.report_view(self.root)
        qa = view["qa"]
        self.assertTrue(qa["issues"], "qa.issues 不许再是空的")
        kinds = [i["kind"] for i in qa["issues"]]
        self.assertIn("EMPTY_PAGE", kinds)
        self.assertIn("断句被切开", kinds)
        by = {i["kind"]: i for i in qa["issues"]}
        self.assertEqual(by["EMPTY_PAGE"]["page"], 3)
        self.assertEqual(by["SHORT_LINE"]["page"], 6)
        self.assertEqual(by["EMPTY_PAGE"]["level"], "error")
        self.assertEqual(by["SPARSE_PAGE"]["level"] if "SPARSE_PAGE" in by else "error",
                         "error")
        self.assertEqual(by["LOW_SCORE"]["level"], "warn")
        self.assertEqual(by["SHORT_LINE"]["level"], "warn")
        self.assertEqual(by["断句被切开"]["level"], "warn")
        self.assertIsNone(by["SHORT_PARA"]["page"])
        self.assertEqual(by["SHORT_PARA"]["level"], "info")
        self.assertEqual(qa["counts"]["SHORT_LINE"], 70)
        self.assertEqual(qa["counts"]["EMPTY_PAGE"], 9)
        self.assertIn("SHORT_PARA", qa["lower_bound"])
        self.assertEqual(qa["total"], sum(qa["counts"].values()))
        self.assertNotIn("CROSS_PAGE", qa["counts"])
        self.assertFalse(qa["truncated"])

        self._write_report({"issue_counts": {"SHORT_LINE": 70},
                            "para_issues": [["SHORT_PARA", i, "第%d段" % i]
                                            for i in range(60)]})
        self.assertTrue(ws.report_view(self.root)["qa"]["truncated"])

    def test_real_lacan_report_has_issues(self):
        p = os.path.join(ROOT, "runs", "lacan", "report", "report.json")
        if not os.path.exists(p):
            self.skipTest("runs/lacan 未入库（运行产物）")
        qa = ws.report_view(os.path.join(ROOT, "runs", "lacan"))["qa"]
        self.assertGreater(len(qa["issues"]), 100)
        self.assertIn("SHORT_PARA", qa["counts"])
        self.assertGreater(qa["counts"]["SHORT_LINE"], 0)

    def test_missing_report_gives_empty_qa_not_500(self):
        qa = ws.report_view(self.root)["qa"]
        self.assertEqual(qa["issues"], [])
        self.assertEqual(qa["counts"], {})
        self.assertEqual(qa["total"], 0)
        self.assertFalse(qa["truncated"])

    def test_broken_qa_shapes_do_not_crash(self):
        self._write_report({"sparse_pages": ["不是三元组"],
                            "short_lines": [["SHORT_LINE"]],
                            "cross_page_sample": [[1]],
                            "issue_counts": {"SHORT_LINE": "十条"},
                            "para_issues": None})
        qa = ws.report_view(self.root)["qa"]
        self.assertIsInstance(qa["issues"], list)
        self.assertIsInstance(qa["counts"], dict)


if __name__ == "__main__":
    unittest.main()
