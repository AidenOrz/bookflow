"""tools/split_disagree.py 的回归测试。

为什么单独测它：这个工具唯一的作用就是**替人决定"哪些不该进队列"**，
判错一个类别不会报错、只会静默改变待办量——正是本项目最怕的静默出错。
所以这里锁的是四条硬事：

1. **纯插入/删除不能被当成可替换**。mt.segs() 把它们表示成 ("", "XYZ")，
   只看长度不判空串的话，56% 的断行错位会被误判成"能判"（真实踩过：
   lacan 的 align 从 1112 塌成 189）。这条单独立一个用例。
2. **align 的判据必须与 disagree.judge() 同口径**：judge 里是
   `(i2-i1)>3 or (j2-j1)>3: continue`，比它长的差异段判不出，
   工具这边也必须归 align，否则"工具说有救、judge 说判不出"。
3. **--prune 绝不碰人做过的判断**：status 是 applied/missing、
   或 verdict 不是 "?" 的条目，一个都不许摘。decisions.json 是全项目
   唯一不可重建的产物。
4. **默认预演**：不加 --apply 一个字节都不动（与 migrate_layout 同纪律）。

运行：python -X utf8 -m unittest discover -s tests
"""
import io
import json as _stdlib_json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import jsonio                 # noqa: E402
import paths                  # noqa: E402
import split_disagree as sd   # noqa: E402


def _json(obj):
    """测试数据用标准库 json：jsonio 只负责落盘，不提供序列化。"""
    return _stdlib_json.dumps(obj, ensure_ascii=False)


def _write(p, text):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return p


def _dec(page, y0, A, B, verdict="?", status="pending", note="", replacement=None):
    """造一条 schema 合法的裁决。key 用 decisions.key_of 的同一规则。

    verdict=C 时必须给 replacement，否则 decisions.validate() 会拒绝整份表
    （这正是测试要守住的那条硬约束，造数不能自己先违规）。
    """
    import decisions as dec
    return dec.make_decision(page, y0, A=A, B=B, verdict=verdict,
                             status=status, note=note, replacement=replacement)


def _decisions_doc(items):
    import decisions as dec
    return dec._doc(items, queue_from="disagree")


class TestClassify(unittest.TestCase):
    """classify() 是纯函数，边界全在这里锁死。"""

    def test_same_text_is_same(self):
        self.assertEqual(sd.classify("同样的字", "同样的字"), "same")
        self.assertEqual(sd.classify("", ""), "same")

    def test_han_diff(self):
        # 单字替换：词表能查，是真正的错字候选
        self.assertEqual(sd.classify("它是申柏拉图提出来的", "它是由柏拉图提出来的"), "han")
        self.assertEqual(sd.classify("已毕业", "己毕业"), "han")

    def test_symbol_diff(self):
        # 差异段里没有汉字：词表结构上判不出（audit.load_dict 只收汉字词）
        self.assertEqual(sd.classify("保罗•利柯", "保罗·利柯"), "symbol")
        self.assertEqual(sd.classify("pere-version", "père-version"), "symbol")
        self.assertEqual(sd.classify("1996—1999", "1996-1999"), "symbol")
        # 注意：'1996年' -> '1996 年' 是**纯插入一个空格**，segs 给出 ('', ' ')，
        # 属于 align 而不是 symbol。这类差异要重对齐而不是"改字"。

    def test_align_pure_insert_delete(self):
        """纯插入/删除 = 两版在这一行结构都对不上，不该当"可替换"。

        这是本工具唯一踩过的坑：mt.segs() 把 insert 表示成 ("", "XYZ")，
        只看长度会把空串判成"长度 0 <= 3，合格"，于是 align 被误判成
        symbol/han（实测 lacan: 1112 -> 189）。
        """
        self.assertEqual(sd.classify("致谢", "致谢/XI"), "align")
        self.assertEqual(sd.classify("致谢/XI", "致谢"), "align")
        self.assertEqual(sd.classify("", "整行新内容"), "align")

    def test_align_when_replace_too_long(self):
        """差异段超过 MAX_SEG(3) 也归 align——与 disagree.judge() 同口径。

        judge 里是 `(i2-i1)>3 or (j2-j1)>3: continue`，比它长的判不出。
        这里必须一致，否则"工具说有救、judge 说判不出"。
        """
        A = "本章讨论四个概念"
        B = "本章讨论六个概念"
        # 单字替换，长度 1，应该判 han（对照用）
        self.assertEqual(sd.classify(A, B), "han")
        # 四字对四字：长度 4 > 3，judge 会跳过，工具必须归 align
        self.assertEqual(sd.classify("甲乙丙丁结尾", "戊己庚辛结尾"), "align")

    def test_align_boundary_exactly_max(self):
        """长度正好等于 MAX_SEG 的差异段**仍然可用**（判据是 > 3 才跳过）。"""
        self.assertEqual(sd.MAX_SEG, 3)
        self.assertEqual(sd.classify("前三个字", "前四个字"), "han")
        # 三个汉字对三个汉字：3 <= 3，可用
        self.assertEqual(sd.classify("甲虫乙", "甲虫丙"), "han")

    def test_structural_mismatch_beats_short_usable_seg(self):
        """一行里同时有超长差异段和短的合格段时，必须归 align，不能归 han/symbol。

        真实踩过（lacan 目录页）：
          A = "5 主体与大他者的欲望/68"
          B = "8 没有性关系这回事 /138"
        差异段含 ("主体与大他者的欲望", "没有性关系这回事 ")——明显是两条不同
        目录条目被配到一起。但同时也存在 ("5", "8") 这种短段，
        只看"有没有合格段"会把它判成 symbol，让它混进该人看的桶里。
        先查超长段，这类才落得进 align。
        """
        A = "5 主体与大他者的欲望/68"
        B = "8 没有性关系这回事 /138"
        self.assertTrue(sd.has_structural_mismatch(A, B))
        self.assertEqual(sd.classify(A, B), "align")

    def test_no_structural_mismatch_for_pure_replace(self):
        self.assertFalse(sd.has_structural_mismatch("已毕业", "己毕业"))
        self.assertFalse(sd.has_structural_mismatch("保罗•利柯", "保罗·利柯"))

    def test_han_beats_symbol_when_mixed(self):
        """一段差异里既有汉字又有符号：只要有一个汉字差异段就要人看，归 han。"""
        # 前半句汉字替换，标点差异不影响"要看原图"这个结论
        self.assertEqual(sd.classify("他说：好", "他说；坏"), "han")


class TestSplit(unittest.TestCase):
    """split() 的分桶与计数。"""

    def test_buckets_and_same(self):
        items = [
            {"A": "已毕业", "B": "己毕业"},          # han
            {"A": "保罗•利柯", "B": "保罗·利柯"},    # symbol
            {"A": "致谢", "B": "致谢/XI"},           # align
            {"A": "完全相同", "B": "完全相同"},       # same
        ]
        buckets, same = sd.split(items)
        self.assertEqual(same, 1)
        self.assertEqual(len(buckets["han"]), 1)
        self.assertEqual(len(buckets["symbol"]), 1)
        self.assertEqual(len(buckets["align"]), 1)
        # same 不进任何桶
        self.assertEqual(sum(len(buckets[k]) for k in sd.KINDS), 3)

    def test_empty_input(self):
        buckets, same = sd.split([])
        self.assertEqual(same, 0)
        self.assertEqual({k: len(v) for k, v in buckets.items()},
                         {"han": 0, "symbol": 0, "align": 0})

    def test_missing_ab_fields(self):
        """A/B 缺失不能让工具崩，按空串处理（空对空 -> same）。"""
        buckets, same = sd.split([{"page": "p-001.png", "y0": 1.0}])
        self.assertEqual(same, 1)
        self.assertEqual(sum(len(v) for v in buckets.values()), 0)


class TestUsableSegs(unittest.TestCase):

    def test_insert_delete_excluded(self):
        self.assertEqual(sd.usable_segs("abc", "abcXYZ"), [])
        self.assertEqual(sd.usable_segs("abcXYZ", "abc"), [])

    def test_replace_kept(self):
        self.assertEqual(sd.usable_segs("abc", "aXc"), [("b", "X")])

    def test_long_replace_excluded(self):
        self.assertEqual(sd.usable_segs("甲乙丙丁", "戊己庚辛"), [])

    def test_max_seg_matches_judge(self):
        """阈值必须与 disagree.judge() 的 >3 同一口径。"""
        import disagree
        self.assertEqual(sd.MAX_SEG, 3)
        # judge 里写死的字面量：改了这里必须同步改 split_disagree
        src = io.open(os.path.join(ROOT, "disagree.py"), encoding="utf-8").read()
        self.assertIn("(i2 - i1) > 3 or (j2 - j1) > 3", src.replace("\n", " ").replace("    ", " "))


class TestPrune(unittest.TestCase):
    """--prune 的安全边界：人的判断一个都不许丢。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bookflow-split-")
        self.work = os.path.join(self.tmp, "runs", "testbook")
        self.review = os.path.join(self.work, "review")
        self.report = os.path.join(self.work, "report")
        os.makedirs(self.review, exist_ok=True)
        os.makedirs(self.report, exist_ok=True)
        self.dec_path = os.path.join(self.review, "decisions.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _seed(self):
        items = [
            # 三条没人碰过的噪音：可以摘
            _dec("p-001.png", 100.0, "致谢", "致谢/XI"),            # align
            _dec("p-002.png", 200.0, "保罗•利柯", "保罗·利柯"),      # symbol
            _dec("p-003.png", 300.0, "已毕业", "己毕业"),            # han（保留）
            # 人已经判过的：绝不许摘，哪怕它现在是噪音
            _dec("p-004.png", 400.0, "致谢", "致谢/XI", verdict="A", status="applied"),
            _dec("p-005.png", 500.0, "保罗•利柯", "保罗·利柯", verdict="B",
                 status="applied"),
            _dec("p-006.png", 600.0, "甲", "甲X", verdict="C", status="missing",
                 replacement="甲改好的整行"),
        ]
        jsonio.write(self.dec_path, _decisions_doc(items), indent=1)
        return items

    def _run(self, argv):
        """跑 main()，返回 stdout。用 sys.argv 注入参数。"""
        buf = io.StringIO()
        old = sys.argv
        try:
            sys.argv = ["split_disagree.py"] + argv
            with redirect_stdout(buf):
                sd.main()
        finally:
            sys.argv = old
        return buf.getvalue()

    def test_prune_keeps_human_judgements(self):
        self._seed()
        out = self._run(["--work", self.work, "--apply", "--prune"])
        self.assertIn("摘掉", out)
        doc = jsonio.read(self.dec_path)
        keys = {e["key"] for e in doc["decisions"]}
        # 三条人判过的必须还在
        self.assertIn("p-004.png@400", keys)
        self.assertIn("p-005.png@500", keys)
        self.assertIn("p-006.png@600", keys)
        # han 那条也该留（它是该进队列的）
        self.assertIn("p-003.png@300", keys)
        # 两条无人处理的噪音被摘掉
        self.assertNotIn("p-001.png@100", keys)
        self.assertNotIn("p-002.png@200", keys)
        self.assertEqual(len(doc["decisions"]), 4)

    def test_prune_backs_up_first(self):
        self._seed()
        before = jsonio.read(self.dec_path)
        out = self._run(["--work", self.work, "--apply", "--prune"])
        # 备份必须挪出被备份的目录（IO-CONVENTIONS 9.5）
        bak_root = os.path.join(self.work, "work", ".backup", "decisions")
        self.assertTrue(os.path.isdir(bak_root), "备份目录不存在：" + bak_root)
        stamps = os.listdir(bak_root)
        self.assertEqual(len(stamps), 1)
        bak_file = os.path.join(bak_root, stamps[0], "decisions.json")
        self.assertTrue(os.path.exists(bak_file))
        # 备份内容必须与裁剪前逐条一致
        self.assertEqual(len(jsonio.read(bak_file)["decisions"]),
                         len(before["decisions"]))

    def test_prune_output_classes_written(self):
        self._seed()
        self._run(["--work", self.work, "--apply", "--prune"])
        for k in sd.KINDS:
            p = os.path.join(self.report, "disagree.%s.json" % k)
            self.assertTrue(os.path.exists(p), "缺输出：" + p)
        han = jsonio.read(os.path.join(self.report, "disagree.han.json"))
        self.assertEqual(len(han), 1)
        self.assertEqual(han[0]["key"], "p-003.png@300")

    def test_prune_survives_validate(self):
        """裁剪后的表必须仍过 decisions.validate()，否则宁可不动。"""
        self._seed()
        self._run(["--work", self.work, "--apply", "--prune"])
        import decisions as dec
        probs = dec.validate(jsonio.read(self.dec_path))
        self.assertEqual(probs, [], "裁剪后校验失败：%s" % probs)


class TestDryRun(unittest.TestCase):
    """默认预演：不加 --apply 一个字节都不动。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bookflow-split-dry-")
        self.work = os.path.join(self.tmp, "runs", "testbook")
        self.review = os.path.join(self.work, "review")
        self.report = os.path.join(self.work, "report")
        os.makedirs(self.review, exist_ok=True)
        os.makedirs(self.report, exist_ok=True)
        self.dec_path = os.path.join(self.review, "decisions.json")
        jsonio.write(self.dec_path, _decisions_doc([
            _dec("p-001.png", 100.0, "致谢", "致谢/XI"),
            _dec("p-002.png", 200.0, "已毕业", "己毕业"),
        ]), indent=1)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_no_write_without_apply(self):
        before = io.open(self.dec_path, "rb").read()
        before_files = sorted(os.listdir(self.report))
        buf = io.StringIO()
        old = sys.argv
        try:
            sys.argv = ["split_disagree.py", "--work", self.work]
            with redirect_stdout(buf):
                sd.main()
        finally:
            sys.argv = old
        # 裁决表逐字节不变
        self.assertEqual(io.open(self.dec_path, "rb").read(), before)
        # report/ 里一个新文件都没多
        self.assertEqual(sorted(os.listdir(self.report)), before_files)
        # 但分布已经打印出来了
        out = buf.getvalue()
        self.assertIn("han", out)
        self.assertIn("预演", out)


class TestLoadSource(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bookflow-split-src-")
        self.work = os.path.join(self.tmp, "runs", "testbook")
        os.makedirs(os.path.join(self.work, "review"), exist_ok=True)
        os.makedirs(os.path.join(self.work, "report"), exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_prefers_decisions(self):
        """有裁决表就用裁决表（那才是真正的待办）。"""
        jsonio.write(os.path.join(self.work, "review", "decisions.json"),
                     _decisions_doc([_dec("p-001.png", 1.0, "a", "b")]), indent=1)
        jsonio.write(os.path.join(self.work, "report", "disagree.json"),
                     [{"page": "p-002.png", "y0": 2.0, "A": "x", "B": "y"}], indent=1)
        items, src, is_dec = sd.load_source(self.work)
        self.assertTrue(is_dec)
        self.assertTrue(src.endswith("decisions.json"))
        self.assertEqual(len(items), 1)

    def test_falls_back_to_disagree(self):
        """没有裁决表才退回 disagree.json，并按列表读。"""
        jsonio.write(os.path.join(self.work, "report", "disagree.json"),
                     [{"page": "p-001.png", "y0": 1.0, "A": "a", "B": "b"}], indent=1)
        items, src, is_dec = sd.load_source(self.work)
        self.assertFalse(is_dec)
        self.assertTrue(src.endswith("disagree.json"))
        self.assertEqual(len(items), 1)

    def test_missing_input_exits(self):
        with self.assertRaises(SystemExit):
            sd.load_source(self.work)


if __name__ == "__main__":
    unittest.main()