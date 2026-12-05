"""lease.py + /api/runs/{id}/lease 的回归测试：人机协同的交接锁。

每个用例对应一个**实测**的合作失败姿势，不是构造出来的假场景：

- 人打开校对页、agent 同时在跑批，双方各拿一次 409、各自刷新重试 → 拉锯。所以要有
  「现在谁在改」这一层，且**领锁不能推动 revision**（否则所有开着的页面立刻失效）。
- `runs/lacan/review/decisions.json` 的 1515 条原本只有 A/B/key/level/note/page/
  replacement/status/verdict/y0 十个字段，事后分不清哪条是人判的 → 加 by/at，
  且**只盖在真正变了的条目上**（没变的抹掉等于伪造审计记录）。
- 租约不能变成绊线：过期租约必须自动可被他人领取（否则 agent 崩一次就把校对页永久锁死），
  但 `state()` 要如实报 `expired: true` 与原持有者。

服务端用例照 tests/test_webui.py 的写法：真起 ThreadingHTTPServer + 换 ws.ROOT，
不 mock 路由——要验的正是路由分发本身。

运行：python -X utf8 -m unittest discover -s tests
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import unittest.mock as mock
from http.client import HTTPConnection

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import decisions as dec      # noqa: E402
import jsonio                # noqa: E402
import lease                 # noqa: E402
import paths                 # noqa: E402
import runs                  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "webui"))
import server as ws          # noqa: E402
from tests._tiers import slow  # noqa: E402


# ---------------------------------------------------------------------------
# 造数据
# ---------------------------------------------------------------------------

def _mk_run(base, name="run-a", lines=3, verdict="?"):
    """造一棵 tiered 工作目录 + 一份裁决表（与 test_webui._mk_run 同形）。"""
    root = os.path.join(base, name)
    paths.ensure_tiered(root)
    ents = [dec.make_decision("p-%03d.png" % i, 100.0 * i,
                              A="原文第%d行" % i, B="改后第%d行" % i,
                              verdict=verdict, note="audit 词表建议 原→改；需看图确认")
            for i in range(1, lines + 1)]
    dec.write(paths.decisions_path(root), dec.merge(ents))
    return root


def _doc(root):
    return dec.read(paths.decisions_path(root))


def _raw(root):
    with open(paths.decisions_path(root), "rb") as f:
        return f.read()


def _decisions_json(root):
    """裁决数组的**逐字节**表示：验「租约一个字都没动到裁决内容」用这个。"""
    return json.dumps(_doc(root).get("decisions"), ensure_ascii=False)


def _expired_lease(owner="agent:old", role="agent"):
    """一枚已经过期的租约（时间手工写死，不 sleep 90 分钟）。"""
    return {"owner": owner, "role": role, "token": "deadbeef" * 4,
            "since": "2020-01-01T00:00:00", "expires": "2020-01-01T01:30:00",
            "ttl_minutes": 90}


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix=".tmp-lease-")
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = _mk_run(self.base)
        self.dp = paths.decisions_path(self.root)


# ---------------------------------------------------------------------------
# 纯函数层：state / acquire / release / extend / check
# ---------------------------------------------------------------------------

class TestStatePure(_Tmp):
    def test_missing_lease_is_the_old_behaviour(self):
        """没有 lease 块 = 本模块出现之前的全部行为，一字不变。

        仓库里三本旧书的裁决表都还没有这个块：它们必须照旧可读、可写、validate 通过。
        这是硬约束，所以先钉住它，再谈别的。
        """
        doc = _doc(self.root)
        self.assertNotIn("lease", doc)
        st = lease.state(doc)
        self.assertFalse(st["present"])
        self.assertFalse(st["active"])
        self.assertFalse(st["expired"])
        self.assertEqual(st["owner"], "")
        self.assertEqual(st["keys"], [])
        self.assertIsNone(lease.check(doc, None))
        self.assertIsNone(lease.check(doc, "任意 token"))
        self.assertEqual(dec.validate(doc), [])

    def test_expired_lease_is_visible_but_not_blocking(self):
        """过期租约视为无人持有，但 state() 必须如实报 expired + 原持有者。

        否则人只会看到「没有租约」，永远看不出「上一个 agent 卡住了」——
        而「谁曾经锁住这本书」正是事后复盘要的证据，不能因为过期就抹掉。
        """
        doc = _doc(self.root)
        doc["lease"] = _expired_lease()
        st = lease.state(doc)
        self.assertTrue(st["present"])
        self.assertFalse(st["active"])
        self.assertTrue(st["expired"])
        self.assertEqual(st["owner"], "agent:old")
        self.assertEqual(st["remaining_seconds"], 0)
        # 过期 = 不拦人：写盘闸门必须放行
        self.assertIsNone(lease.check(doc, None))
        self.assertIsNone(lease.check(doc, "别人的 token"))

    def test_active_lease_is_reported_with_remaining(self):
        doc = _doc(self.root)
        doc["lease"] = dict(_expired_lease(), owner="agent:claude",
                            expires="2099-01-01T00:00:00")
        st = lease.state(doc)
        self.assertTrue(st["active"])
        self.assertFalse(st["expired"])
        self.assertGreater(st["remaining_seconds"], 0)
        self.assertEqual(st["role"], "agent")

    def test_check_blocks_wrong_token_only(self):
        """有活跃租约且 token 不匹配 -> 冲突；匹配则放行。"""
        doc = _doc(self.root)
        doc["lease"] = dict(_expired_lease(owner="agent:claude"),
                            expires="2099-01-01T00:00:00")
        conf = lease.check(doc, None)
        self.assertIsNotNone(conf, "有人持锁时不带 token 必须被拦下")
        self.assertEqual(conf["kind"], "lease")
        self.assertEqual(conf["holder"]["owner"], "agent:claude")
        self.assertIn("agent:claude", conf["reason"])
        self.assertIsNotNone(lease.check(doc, "错的 token"))
        self.assertIsNone(lease.check(doc, doc["lease"]["token"]))


class TestAcquire(_Tmp):
    def test_acquire_keeps_revision_and_decisions_bytes(self):
        """领锁**不能**推动 revision，也不能改动任何一条裁决的字节。

        revision 的语义是「裁决内容被人改过几次」，是并发闸门。领一次锁就推一格的话，
        所有开着的校对页立刻失效——那正是租约要消除的拉锯。这条在这里用
        「revision 不变 + 裁决数组序列化逐字节相同」钉死，不靠实现巧合。
        """
        before_rev = dec.revision_of(_doc(self.root))
        before_raw = _raw(self.root)
        before_items = _decisions_json(self.root)

        res = lease.acquire(self.dp, "agent:claude", role="agent", ttl_minutes=60,
                            keys=["p-001.png@100", "p-002.png@200"])
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["token"])
        self.assertEqual(res["revision"], before_rev)
        self.assertEqual(res["lease"]["owner"], "agent:claude")
        self.assertEqual(res["lease"]["ttl_minutes"], 60)
        self.assertEqual(res["lease"]["keys"], ["p-001.png@100", "p-002.png@200"])
        self.assertEqual(dec.revision_of(_doc(self.root)), before_rev)
        self.assertEqual(_decisions_json(self.root), before_items,
                         "租约不许动裁决内容")
        self.assertNotEqual(_raw(self.root), before_raw, "租约本身必须落盘")

    def test_other_owner_conflicts_and_carries_holder(self):
        """活跃租约存在时，别人 acquire -> 冲突，且**带上持有者信息**。

        没有 holder 的冲突只能让人去猜「对面是谁」——而这个接口存在的全部理由
        就是回答那个问题。
        """
        first = lease.acquire(self.dp, "agent:claude", role="agent", ttl_minutes=60)
        self.assertTrue(first["ok"])
        res = lease.acquire(self.dp, "人:小王", role="human")
        self.assertFalse(res["ok"])
        conf = res["conflict"]
        self.assertEqual(conf["kind"], "lease")
        self.assertEqual(conf["holder"]["owner"], "agent:claude")
        self.assertEqual(conf["holder"]["active"], True)
        self.assertIn("agent:claude", conf["reason"])
        # 冲突时磁盘上的租约原样不动
        self.assertEqual(_doc(self.root)["lease"]["token"], first["token"])

    def test_expired_lease_can_be_taken_by_someone_else(self):
        """过期租约可被他人直接领取（不必 force）：否则 agent 崩一次就锁死校对页。"""
        doc = _doc(self.root)
        doc["lease"] = _expired_lease()
        dec.write(self.dp, doc)
        res = lease.acquire(self.dp, "人:小王", role="human")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["lease"]["owner"], "人:小王")
        self.assertTrue(res["lease"]["active"])
        self.assertNotIn("took_over_from", res["lease"],
                         "过期不算抢占，不该留 took_over_from")
        self.assertEqual(_doc(self.root)["lease"]["token"], res["token"])

    def test_force_takes_over_and_records_original_owner(self):
        """人接管卡住的 agent：force 成功，并在 took_over_from 留下原 owner。

        不留痕的话，「为什么这批活改到一半换人了」又是一个查不出来的问题。
        """
        first = lease.acquire(self.dp, "agent:claude", role="agent")
        self.assertTrue(first["ok"])
        res = lease.acquire(self.dp, "人:小王", role="human", force=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["lease"]["owner"], "人:小王")
        self.assertEqual(res["lease"]["took_over_from"], "agent:claude")
        self.assertNotEqual(res["token"], first["token"], "接管必须换 token")
        # 老 token 立刻失效（不能让被抢的人继续写）
        self.assertIsNotNone(lease.check(_doc(self.root), first["token"]))

    def test_same_owner_reacquire_is_renewal(self):
        """同一持有者再领一次 = 续期，token 不变、role 不被降级。

        换 token 会让正在跑的 agent 手里那枚立刻失效——它每批活开始前都 acquire 一次，
        于是自己把自己锁在门外。这是最容易踩的姿势，所以钉住。
        role 同样不能被"续期时缺省 human"改写：那会让界面上出现「人:claude 正在处理」，
        而它其实是个 agent。
        """
        a = lease.acquire(self.dp, "agent:claude", role="agent", ttl_minutes=10)
        b = lease.acquire(self.dp, "agent:claude", ttl_minutes=30)
        self.assertTrue(b["ok"], b)
        self.assertEqual(a["token"], b["token"])
        self.assertEqual(b["lease"]["ttl_minutes"], 30)
        self.assertEqual(b["lease"]["role"], "agent", "续期不许把 agent 降级成 human")

    def test_base_revision_conflict_is_distinct_from_lease_conflict(self):
        """revision 冲突与租约冲突必须是两种 kind：处置动作完全不同。

        revision 冲突 = 你的视图过期了 -> 刷新重提；
        租约冲突 = 有人在改 -> 等/超时/人接管。
        糊成一句「冲突」会让人选错方向，而选错方向的代价是拿新 revision 把旧判定
        再提交一遍（正是 409 要防的那件事）。
        """
        rev = dec.revision_of(_doc(self.root))
        res = lease.acquire(self.dp, "agent:claude", base_revision=rev + 99)
        self.assertFalse(res["ok"])
        self.assertEqual(res["conflict"]["kind"], "revision")
        self.assertIn("revision", res["conflict"]["reason"])
        self.assertIsNone(res["conflict"]["holder"])

        lease.acquire(self.dp, "agent:claude", base_revision=rev)
        res2 = lease.acquire(self.dp, "人:小王", base_revision=rev)
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["conflict"]["kind"], "lease",
                         "正确 revision + 别人持锁 -> 必须是 lease 冲突，不是 revision")
        # force 不绕过 base_revision：抢占是「接管卡住的人」，不是「我的视图过期」的免责
        res3 = lease.acquire(self.dp, "人:小王", base_revision=rev + 5, force=True)
        self.assertFalse(res3["ok"])
        self.assertEqual(res3["conflict"]["kind"], "revision")

    def test_acquire_missing_decisions_does_not_raise(self):
        """没有裁决表 -> 明确失败 + 原因（租约住在裁决表顶层，无处可写）。"""
        os.remove(self.dp)
        res = lease.acquire(self.dp, "agent:claude")
        self.assertFalse(res["ok"])
        self.assertEqual(res["conflict"]["kind"], "missing")
        self.assertIn("找不到裁决表", res["conflict"]["reason"])

    def test_corrupt_json_is_reported_not_raised(self):
        """坏 JSON / 权限问题只许返回「原因」，不许抛。

        本项目头号风险是静默出错，所以读不出来时必须明确说"读不出来"；但反过来，
        一个损坏的文件也不该让调用方拿到一个 traceback 而不是一句人话——那会让
        agent 把"文件坏了"当成"程序有 bug"去重试。
        """
        with open(self.dp, "w", encoding="utf-8") as f:
            f.write("{ 这不是 json")
        for fn, args in ((lease.acquire, ("agent:claude",)),
                         (lease.release, ("t",)), (lease.extend, ("t",))):
            with self.subTest(fn=fn.__name__):
                res = fn(self.dp, *args)
                self.assertFalse(res["ok"])
                self.assertEqual(res["conflict"]["kind"], "io")
                self.assertIn("读不出来", res["conflict"]["reason"])
        st = lease.state({})
        self.assertFalse(st["present"])

    def test_bad_arguments_are_named_as_argument_conflicts(self):
        for kwargs, needle in (
            ({"owner": ""}, "owner"),
            ({"owner": "x", "role": "robot"}, "role"),
            ({"owner": "x", "ttl_minutes": "abc"}, "ttl"),
            ({"owner": "x", "ttl_minutes": 0}, "ttl"),
        ):
            with self.subTest(kwargs=kwargs):
                res = lease.acquire(self.dp, **kwargs)
                self.assertFalse(res["ok"])
                self.assertEqual(res["conflict"]["kind"], "argument")
                self.assertIn(needle, res["conflict"]["reason"])
        self.assertNotIn("lease", _doc(self.root), "参数错不该写盘")


class TestReleaseExtend(_Tmp):
    def test_release_with_wrong_token_conflicts(self):
        got = lease.acquire(self.dp, "agent:claude")
        res = lease.release(self.dp, "not-the-token")
        self.assertFalse(res["ok"])
        self.assertEqual(res["conflict"]["kind"], "lease")
        self.assertIn("token", res["conflict"]["reason"])
        self.assertEqual(_doc(self.root)["lease"]["token"], got["token"], "冲突时不许改盘")

    def test_release_without_lease_is_not_an_exception(self):
        """没有租约时 release 返回 ok=False + 原因，但**不是冲突**：重复释放是安全的。"""
        res = lease.release(self.dp, "whatever")
        self.assertFalse(res["ok"])
        self.assertNotIn("conflict", res)
        self.assertIn("没有租约", res["reason"])

    def test_release_removes_block_and_keeps_revision(self):
        rev = dec.revision_of(_doc(self.root))
        got = lease.acquire(self.dp, "agent:claude")
        out = lease.release(self.dp, got["token"])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["revision"], rev)
        self.assertNotIn("lease", _doc(self.root))

    def test_extend_pushes_expires_forward(self):
        got = lease.acquire(self.dp, "agent:claude", ttl_minutes=10)
        before = lease.state(_doc(self.root))["expires"]
        out = lease.extend(self.dp, got["token"], ttl_minutes=120)
        self.assertTrue(out["ok"], out)
        after = lease.state(_doc(self.root))
        self.assertEqual(after["expires"], out["lease"]["expires"])
        self.assertGreater(after["expires"], before)
        self.assertEqual(after["ttl_minutes"], 120)
        self.assertEqual(after["token"], got["token"], "续期不换 token")
        # 不传 ttl 时沿用租约自己的值，不悄悄涨成常量默认值
        out2 = lease.extend(self.dp, got["token"])
        self.assertEqual(out2["lease"]["ttl_minutes"], 120)

    def test_extend_with_wrong_token_conflicts(self):
        lease.acquire(self.dp, "agent:claude")
        res = lease.extend(self.dp, "bogus", ttl_minutes=30)
        self.assertFalse(res["ok"])
        self.assertEqual(res["conflict"]["kind"], "lease")


class TestDecisionsLayer(_Tmp):
    def test_validate_accepts_document_with_lease(self):
        """带 lease 的文档必须照旧 validate 通过——否则租约一出现，apply 就整本停摆。"""
        doc = _doc(self.root)
        doc["lease"] = _expired_lease()
        doc["decisions"][0]["by"] = "人:小王"
        doc["decisions"][0]["at"] = "2026-11-28T22:41:07"
        self.assertEqual(dec.validate(doc), [])

    def test_validate_rejects_only_wrong_types(self):
        doc = _doc(self.root)
        doc["lease"] = "不是对象"
        self.assertTrue(any("lease" in p for p in dec.validate(doc)))
        doc["lease"] = _expired_lease()
        doc["decisions"][0]["by"] = {"谁": "unknown"}
        self.assertTrue(any("by 必须是字符串" in p for p in dec.validate(doc)),
                        dec.validate(doc))

    def test_write_is_idempotent_with_lease(self):
        """同一内容重复写不 +revision——即使带着 lease。

        这条是 write() 幂等语义的回归：租约一旦混进 _decision_signature，第二次写盘
        就会把 revision 推一格，于是「导入是幂等的」这条既有约定当场失效。
        """
        got = lease.acquire(self.dp, "agent:claude")
        self.assertTrue(got["ok"])
        doc = _doc(self.root)
        rev = dec.revision_of(doc)
        again = dec.write(self.dp, doc)
        self.assertEqual(again["revision"], rev, "同内容重复写不许 +revision")
        self.assertIn("lease", again)

    def test_write_keeps_disk_lease_when_doc_omits_it(self):
        """写回时没带 lease 的路径（apply_decisions.writeback / decisions 重跑）不许把
        别人正持有的锁静默删掉：租约只有一个出口——lease.release()。"""
        got = lease.acquire(self.dp, "agent:claude")
        doc = _doc(self.root)
        doc.pop("lease", None)        # 模拟一条"不知道有租约"的整份写回路径
        dec.write(self.dp, doc)
        self.assertIn("lease", _doc(self.root), "无关的写盘不能清掉租约")
        self.assertEqual(_doc(self.root)["lease"]["token"], got["token"])

    def test_by_at_survive_merge_and_normalize(self):
        """by/at 是条目级可选字段：normalize 不许补空值（补了老表逐字节就变了）。"""
        doc = _doc(self.root)
        doc["decisions"][0]["by"] = "人:小王"
        doc["decisions"][0]["at"] = "2026-11-28T22:41:07"
        out = dec.normalize(doc)
        self.assertEqual(out["decisions"][0]["by"], "人:小王")
        self.assertEqual(out["decisions"][0]["at"], "2026-11-28T22:41:07")
        plain = dec.normalize(dec.merge([dec.make_decision("p-009.png", 9.0)]))
        self.assertNotIn("by", plain["decisions"][0], "没有就不补空键")
        self.assertNotIn("at", plain["decisions"][0])


# ---------------------------------------------------------------------------
# 服务端：真起 ThreadingHTTPServer
# ---------------------------------------------------------------------------

def _fake_start(sink):
    """替掉 HUB.start：只记录命令行，不真起子进程（与 test_webui._fake_start 同理由）。"""
    class _J(object):
        id = "job-fake"
        status = "running"

    def start(rid, argv, stages):
        sink.append(list(argv))
        return _J()
    return start


@slow("http")
class _Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix=".tmp-lease-ws-")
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

    def req(self, method, path, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        try:
            return r.status, json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return r.status, {"_raw": raw[:300]}

    def _rev(self, run="run-a"):
        st, d = self.req("GET", "/api/runs/%s/decisions" % run)
        self.assertEqual(st, 200, d)
        return d["revision"]


class TestLeaseApi(_Server):
    def test_get_without_lease_is_present_false(self):
        """没有 lease 块时 GET /lease 也给完整字段（present=false），不 404：
        前端不必为「这本书还没人领」单独走一条分支。"""
        _mk_run(self.tmp)
        st, d = self.req("GET", "/api/runs/run-a/lease")
        self.assertEqual(st, 200, d)
        self.assertFalse(d["lease"]["present"])
        self.assertIsInstance(d["revision"], int)
        self.assertEqual(sorted(d["lease"]),
                         sorted(["present", "active", "expired", "owner", "role",
                                 "token", "since", "expires", "ttl_minutes", "keys",
                                 "remaining_seconds"]))

    def test_post_acquire_returns_token_and_does_not_bump_revision(self):
        root = _mk_run(self.tmp)
        rev = self._rev()
        items = json.dumps(_doc(root)["decisions"], ensure_ascii=False)
        st, d = self.req("POST", "/api/runs/run-a/lease",
                         {"owner": "agent:claude", "role": "agent",
                          "ttl_minutes": 60, "keys": ["p-001.png@100"],
                          "base_revision": rev})
        self.assertEqual(st, 200, d)
        self.assertTrue(d["token"])
        self.assertEqual(d["revision"], rev, "领锁不许推高 revision")
        self.assertEqual(d["lease"]["owner"], "agent:claude")
        self.assertEqual(d["lease"]["keys"], ["p-001.png@100"])
        self.assertEqual(json.dumps(_doc(root)["decisions"], ensure_ascii=False), items)

    def test_post_acquire_conflict_is_409_with_holder(self):
        _mk_run(self.tmp)
        self.req("POST", "/api/runs/run-a/lease", {"owner": "agent:claude"})
        st, d = self.req("POST", "/api/runs/run-a/lease", {"owner": "人:小王"})
        self.assertEqual(st, 409, d)
        self.assertIn("agent:claude", d.get("detail") or "")
        self.assertTrue(d.get("error"))
        # 403/400 都不对：这是"等一等就好"的冲突，不是"你没权限"也不是"你参数写错"
        self.assertNotIn(st, (400, 403))

    def test_post_acquire_bad_owner_is_400(self):
        _mk_run(self.tmp)
        st, d = self.req("POST", "/api/runs/run-a/lease", {"owner": ""})
        self.assertEqual(st, 400, d)
        self.assertIn("owner", d.get("error") or "")

    def test_delete_release_requires_matching_token(self):
        _mk_run(self.tmp)
        _st, d = self.req("POST", "/api/runs/run-a/lease", {"owner": "agent:claude"})
        token = d["token"]
        st, d2 = self.req("DELETE", "/api/runs/run-a/lease", {"token": "bogus"})
        self.assertEqual(st, 409, d2)
        self.assertIn("token", d2.get("error") or "")
        st, d3 = self.req("DELETE", "/api/runs/run-a/lease", {"token": token})
        self.assertEqual(st, 200, d3)
        _st, d4 = self.req("GET", "/api/runs/run-a/lease")
        self.assertFalse(d4["lease"]["present"])

    def test_lease_missing_decisions_is_404_with_reason(self):
        """没有裁决表 -> 404 且说清该先跑 decisions：租约住在裁决表顶层，无处可写。"""
        _mk_run(self.tmp)
        os.remove(paths.decisions_path(os.path.join(self.tmp, "run-a")))
        st, d = self.req("GET", "/api/runs/run-a/lease")
        self.assertEqual(st, 404, d)
        self.assertIn("decisions", d.get("error") or "")

    def test_lease_corrupt_decisions_is_500_not_404(self):
        """文件在但 JSON 坏了 -> 500（去查损坏原因），不是 404（去重跑阶段）。

        都说成"找不到"会让人去重跑一个已经把文件写坏了的阶段，而重跑会覆盖它——
        于是真正的损坏证据也没了。
        """
        _mk_run(self.tmp)
        with open(paths.decisions_path(os.path.join(self.tmp, "run-a")), "w",
                  encoding="utf-8") as f:
            f.write("{ 这不是 json")
        st, d = self.req("GET", "/api/runs/run-a/lease")
        self.assertEqual(st, 500, d)
        self.assertIn("读不出来", d.get("error") or "")

    def test_item_view_exposes_by_at(self):
        """条目级归属要能透到界面：没有判过就是空串（不是 null），判过就带人和时间。

        PROMPTS.md 的「同一处被改了两次 → 停，转 L3」只有靠这两个字段才可执行；
        界面上也得看得见，否则审计只能去翻 JSON。
        """
        root = _mk_run(self.tmp, lines=1)
        st, d = self.req("GET", "/api/runs/run-a/decisions")
        self.assertEqual(st, 200)
        it = d["groups"][0]["items"][0]
        self.assertEqual(it["by"], "")
        self.assertEqual(it["at"], "")
        self.req("POST", "/api/runs/run-a/decisions",
                 {"base_revision": self._rev(), "actor": "agent:claude",
                  "updates": [{"key": "p-001.png@100", "verdict": "B"}]})
        st, d = self.req("GET", "/api/runs/run-a/decisions")
        it = d["groups"][0]["items"][0]
        self.assertEqual(it["by"], "agent:claude")
        self.assertRegex(it["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")

    def test_decisions_view_exposes_lease(self):
        """GET /decisions 必须带 lease，校对页才能显示「agent 正在处理到 00:40」。"""
        _mk_run(self.tmp)
        st, d = self.req("GET", "/api/runs/run-a/decisions")
        self.assertEqual(st, 200)
        self.assertIn("lease", d)
        self.assertFalse(d["lease"]["present"])
        self.req("POST", "/api/runs/run-a/lease", {"owner": "agent:claude",
                                                  "role": "agent"})
        st, d = self.req("GET", "/api/runs/run-a/decisions")
        self.assertTrue(d["lease"]["active"])
        self.assertEqual(d["lease"]["owner"], "agent:claude")


class TestDecisionsPostWithLease(_Server):
    def test_correct_token_passes_and_stamps_by_at(self):
        """带对 token 可通过，并且**只**给真正变了的条目盖 by/at。"""
        root = _mk_run(self.tmp, lines=3)
        doc = _doc(root)
        doc["decisions"][1]["verdict"] = "A"
        doc["decisions"][1]["by"] = "人:历史"
        doc["decisions"][1]["at"] = "2020-01-01T00:00:00"
        dec.write(self.dp_of(root), doc)
        token = self.req("POST", "/api/runs/run-a/lease",
                         {"owner": "agent:claude", "role": "agent"})[1]["token"]
        st, d = self.req("POST", "/api/runs/run-a/decisions",
                         {"base_revision": self._rev(),
                          "lease_token": token,
                          "updates": [{"key": "p-001.png@100", "verdict": "B"}]})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["changed"], 1)
        ents = {e["key"]: e for e in _doc(root)["decisions"]}
        changed = ents["p-001.png@100"]
        self.assertEqual(changed["by"], "agent:claude", "有租约时归属取租约 owner")
        self.assertRegex(changed["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")
        kept = ents["p-002.png@200"]
        self.assertEqual(kept["by"], "人:历史", "没变的条目不许覆盖 by")
        self.assertEqual(kept["at"], "2020-01-01T00:00:00")

    @staticmethod
    def dp_of(root):
        return paths.decisions_path(root)

    def test_actor_used_when_no_lease(self):
        """没有租约时用请求体的 actor；都没有时缺省 "webui"。"""
        root = _mk_run(self.tmp, lines=1)
        st, d = self.req("POST", "/api/runs/run-a/decisions",
                         {"base_revision": self._rev(), "actor": "人:小王",
                          "updates": [{"key": "p-001.png@100", "verdict": "B"}]})
        self.assertEqual(st, 200, d)
        self.assertEqual(_doc(root)["decisions"][0]["by"], "人:小王")
        st, d = self.req("POST", "/api/runs/run-a/decisions",
                         {"base_revision": self._rev(),
                          "updates": [{"key": "p-001.png@100", "verdict": "A"}]})
        self.assertEqual(st, 200, d)
        self.assertEqual(_doc(root)["decisions"][0]["by"], "webui")

    def test_wrong_token_is_409_without_writing(self):
        root = _mk_run(self.tmp)
        self.req("POST", "/api/runs/run-a/lease", {"owner": "agent:claude"})
        before = _raw(root)
        st, d = self.req("POST", "/api/runs/run-a/decisions",
                         {"base_revision": self._rev(), "lease_token": "bogus",
                          "updates": [{"key": "p-001.png@100", "verdict": "B"}]})
        self.assertEqual(st, 409, d)
        self.assertIn("agent:claude", (d.get("error") or "") + (d.get("detail") or ""))
        self.assertEqual(_raw(root), before, "冲突时一个字节都不许写")

    def test_no_token_while_held_is_409(self):
        """不带 token 且有人持锁 -> 409。这条是租约存在的意义：两边都别白改。"""
        root = _mk_run(self.tmp)
        self.req("POST", "/api/runs/run-a/lease", {"owner": "agent:claude"})
        before = _raw(root)
        st, d = self.req("POST", "/api/runs/run-a/decisions",
                         {"base_revision": self._rev(),
                          "updates": [{"key": "p-001.png@100", "verdict": "B"}]})
        self.assertEqual(st, 409, d)
        self.assertEqual(_raw(root), before)

    def test_no_lease_means_old_behaviour_exactly(self):
        """没有租约、也不带 token -> 与租约出现之前完全一致（老前端不用改）。"""
        root = _mk_run(self.tmp)
        st, d = self.req("POST", "/api/runs/run-a/decisions",
                         {"base_revision": self._rev(),
                          "updates": [{"key": "p-001.png@100", "verdict": "B"}]})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["changed"], 1)
        self.assertEqual(d["skipped"], 0)
        self.assertGreater(d["revision"], 0)
        self.assertEqual(_doc(root)["decisions"][0]["verdict"], "B")

    def test_revision_conflict_and_lease_conflict_have_different_reasons(self):
        """两种 409 的 detail 必须能看出是哪一种——处置动作不同。

        实际契约：revision 冲突 detail 是 "revision A -> B"，租约冲突 detail 是
        "持有者：X"。前端据此决定"刷新重提"还是"等/接管"。
        """
        _mk_run(self.tmp, lines=1)
        # 拿旧 revision 提交 -> revision 冲突（detail 是 revision A -> B）
        st1, d1 = self.req("POST", "/api/runs/run-a/decisions",
                           {"base_revision": 999,
                            "updates": [{"key": "p-001.png@100", "verdict": "B"}]})
        self.assertEqual(st1, 409)
        self.assertIn("revision", d1.get("detail") or "")
        self.assertNotIn("持有者", d1.get("detail") or "")
        # 有租约、revision 正确、不带 token -> 租约冲突（detail 是 持有者：X）
        self.req("POST", "/api/runs/run-a/lease", {"owner": "agent:claude"})
        st2, d2 = self.req("POST", "/api/runs/run-a/decisions",
                           {"base_revision": self._rev(),
                            "updates": [{"key": "p-001.png@100", "verdict": "B"}]})
        self.assertEqual(st2, 409)
        self.assertIn("持有者", d2.get("detail") or "")
        self.assertNotIn("revision", d2.get("detail") or "")

    def test_apply_is_gated_by_lease(self):
        """回填是破坏性动作（原地覆写页级 JSON），不能与另一边并发。"""
        root = _mk_run(self.tmp, verdict="B")
        # 回填需要一份可回填的 OCR 目录：没有它会在租约闸门之后报 400，
        # 那样就验不到闸门本身了（测试会"通过"但什么都没验）。
        ocr = paths.ocr_dir(root, "ocr_fix", create=True)
        jsonio.write(os.path.join(ocr, "p-001.png.json"),
                     {"name": "p-001.png", "w": 1000, "h": 1400,
                      "lines": [{"x0": 10, "y0": 100.0, "x1": 900, "y1": 140,
                                 "t": "原文第1行", "s": 0.9}]}, indent=1)
        self.req("POST", "/api/runs/run-a/lease", {"owner": "agent:claude"})
        st, d = self.req("POST", "/api/runs/run-a/apply", {"confirm": True})
        self.assertEqual(st, 409, d)
        self.assertIn("agent:claude", (d.get("error") or "") + (d.get("detail") or ""))
        # 带对 token 之后才能过闸（HUB.start 被替掉，不真起进程）
        token = self.req("GET", "/api/runs/run-a/lease")[1]["lease"]["token"]
        with mock.patch.object(ws.HUB, "start", _fake_start([])):
            st, d = self.req("POST", "/api/runs/run-a/apply",
                             {"confirm": True, "lease_token": token})
        self.assertEqual(st, 200, d)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

class TestCli(_Tmp):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = lease.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_status_json_is_pure_json(self):
        """--json 时 stdout 只有一份 JSON（给 agent 直接 json.loads）。"""
        rc, out, _err = self.run_cli("--work", self.root, "status", "--json")
        self.assertEqual(rc, 0)
        d = json.loads(out)
        self.assertFalse(d["lease"]["present"])
        self.assertEqual(d["lease"]["keys"], [])

    def test_acquire_then_conflict_exit_code_2(self):
        rc, out, _err = self.run_cli("--work", self.root, "acquire",
                                     "--owner", "agent:claude", "--role", "agent",
                                     "--ttl", "60", "--keys", "p-001.png@100",
                                     "--json")
        self.assertEqual(rc, 0, out)
        d = json.loads(out)
        token = d["token"]
        self.assertEqual(d["lease"]["ttl_minutes"], 60)
        self.assertEqual(d["lease"]["keys"], ["p-001.png@100"])

        rc, out, err = self.run_cli("--work", self.root, "acquire",
                                    "--owner", "人:小王", "--json")
        self.assertEqual(rc, 2, "冲突的退出码是 2")
        self.assertIn("agent:claude", err)
        self.assertFalse(json.loads(out)["ok"])

        rc, _o, _e = self.run_cli("--work", self.root, "release", "--token", token)
        self.assertEqual(rc, 0)
        rc, _o, _e = self.run_cli("--work", self.root, "status")
        self.assertEqual(rc, 0)

    def test_usage_error_exit_code_1(self):
        """参数错是 1，不是 2：把「你参数写错了」报成「冲突」会让脚本无限重试。"""
        rc, _o, err = self.run_cli("status")           # 缺 --work
        self.assertEqual(rc, 1)
        self.assertIn("--work", err)
        rc, _o, err = self.run_cli("--work", "不存在的书", "status")
        self.assertEqual(rc, 1)
        self.assertIn("找不到", err)

    def test_bare_book_id_is_accepted(self):
        """`--work lacan` 也要能用：新书都在 runs/<book-id> 下，而人/agent 拼命令时
        习惯只写书名。先按 run id 解析、失败再补 runs/ 前缀——反过来会让仓库根那本
        平铺旧书（run id 就是目录名）被 runs/ 抢走。"""
        old = paths.repo_root
        paths.repo_root = lambda: self.base        # --work 解析走 repo_root
        try:
            rc, out, err = self.run_cli("--work", "run-a", "status", "--json")
        finally:
            paths.repo_root = old
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["revision"], 1)

    def test_force_takeover_through_cli(self):
        self.run_cli("--work", self.root, "acquire", "--owner", "agent:claude", "--json")
        rc, out, _err = self.run_cli("--work", self.root, "acquire",
                                     "--owner", "人:小王", "--force", "--json")
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(out)["lease"]["took_over_from"], "agent:claude")


if __name__ == "__main__":
    unittest.main()
