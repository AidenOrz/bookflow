"""audit.py 审核引擎（DP 边界、单向/稀有字混淆、书内自举、智能 veto、4 字去重）的回归测试。"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import audit                          # noqa: E402
from decisions_core import sources    # noqa: E402
import jsonio                         # noqa: E402
import pagedoc                        # noqa: E402


class TestAuditEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dic = audit.load_dict(audit.DICT_PATH)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix=".tmp-audit-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _pairs(self, text, **kw):
        hits = audit.scan_text(text, self.dic, **kw)
        return [(h["wrong"], h["right"], h["len"]) for h in hits]

    def test_confuse_tables_disjoint_and_deduped(self):
        """CONFUSE 无重复，且 ONE_WAY_CONFUSE 不与 CONFUSE 重复定义同对。"""
        sym_keys = set()
        for a, b in audit.CONFUSE:
            self.assertNotEqual(a, b)
            k = (a, b) if a <= b else (b, a)
            self.assertNotIn(k, sym_keys, "CONFUSE 重复字对: %r" % (k,))
            sym_keys.add(k)
        for a, b in audit.ONE_WAY_CONFUSE:
            self.assertNotEqual(a, b)
            k = (a, b) if a <= b else (b, a)
            self.assertNotIn(k, sym_keys, "ONE_WAY_CONFUSE 与 CONFUSE 重叠: %r" % (k,))

    def test_one_way_and_func_word_isolation(self):
        """单向混淆正向召回、反向不泄漏；虚词不触发 book_vocab 自举。"""
        # 正向应召回（含四字成语优先不拆子项）
        pos_cases = [
            ("他研究僧宫。" + "僧官。" * 10, ("僧宫", "僧官", 2)),
            ("这串学母代表序列。", ("学母", "字母", 2)),
            ("耳日一新的变化。", ("耳日一新", "耳目一新", 4)),
            ("山此可见其理。", ("山此可见", "由此可见", 4)),
        ]
        for text, expected in pos_cases:
            with self.subTest(expected=expected):
                got = self._pairs(text)
                self.assertIn(expected, got, "未召回 %r，实际 %r" % (expected, got))

        # 负向反例：反向与日期绝不误报
        neg_text = (
            "僧官中的权力结构。"
            "机械的数学化模型。"
            "1757年4月1日的报道。"
            "中央僧官由三种僧职组成。"
        )
        got_neg = self._pairs(neg_text)
        self.assertNotIn(("官中", "宫中", 2), got_neg)
        self.assertNotIn(("数学化", "数字化", 3), got_neg)
        self.assertNotIn(("日的", "目的", 2), got_neg)
        self.assertNotIn(("官由", "官山", 2), got_neg)

        # 虚词保护：文言“曰僧”高频出现 20 次时，“日僧”不应借 book_vocab 被误报为“曰僧”
        func_text = "日僧圆仁游学唐土。" + "佛经曰僧众当守戒。" * 20
        got_func = self._pairs(func_text)
        self.assertNotIn(("日僧", "曰僧", 2), got_func)

    def test_dp_boundary_matrix(self):
        """2x2 边界竞争矩阵：真错字不被弱邻词误拦，真成语/跨词边界被正确拦截。"""
        # 4 个经典弱邻词（个人/制出/在编/未在）在旧版 audit 中会被误拦，新版 DP 边界应成功放行；
        # 另注：「却文儿乎」因 dic['文儿']=24 在六本真书上放宽 DP 阈值会引入 6 处古籍误报，
        # 该错词由 fix.AUTO_RULES ("儿乎", "几乎") 确定性兜底。
        should_hit = [
            ("我们可以把这个人侵者看作威胁。", ("人侵", "入侵")),
            ("简单设计限制出人的高墙大门。", ("出人", "出入")),
            ("把实在编人关于语言的讨论中。", ("编人", "编入")),
            ("那未在他直接领导下的寺院。", ("那未", "那末")),
            ("它涌现出来，但儿乎瞬间消失。", ("儿乎", "几乎")),
        ]
        for text, pair in should_hit:
            with self.subTest(hit=pair):
                got = [(w, r) for w, r, _ in self._pairs(text)]
                self.assertIn(pair, got, "边界误拦 %r，文本=%s，实际=%r" % (pair, text, got))

        should_block = [
            "这是非常引人注目的事件。",
            "城市恐慌的特点是先入为主。",
            "他把权力据为己有。",
            "这一自相矛盾特别清晰。",
            "君权不体现在他身上。",
            "只要工会中白人工人的战斗性。",
        ]
        for text in should_block:
            with self.subTest(block=text):
                got = self._pairs(text)
                self.assertEqual(got, [], "跨边界误报: %s -> %r" % (text, got))

    def test_smart_veto_rare_and_four_char_dedup(self):
        """混合中间态：书内有正词的高频错字保留、稀有专指字保留、专名/低频真词仍 veto、4 字不拆子项。"""
        # 1) 「插人」7 次 >= veto(5)，但同文出现「插入」 -> 全部 7 处保留
        t_insert = ("通过插人注脚来实现。\n" * 7) + "需要正确插入标记。"
        h_insert = [h for h in audit.scan_text(t_insert, self.dic) if h["wrong"] == "插人"]
        self.assertEqual(len(h_insert), 7)

        # 2) 「瘾症」8 次且同文「癔症」0 次 -> RARE_ONE_WAY 低阈值且不受 veto 吞噬
        t_hysteria = "她呈现瘾症话语的结构。\n" * 8
        h_hys = [h for h in audit.scan_text(t_hysteria, self.dic) if h["wrong"] == "瘾症"]
        self.assertEqual(len(h_hys), 8)
        self.assertTrue(all(h["right"] == "癔症" for h in h_hys))

        # 3) 低频真词「官史」出现 5 次且无「官吏」 -> 仍被 veto 拦截
        t_hist = "《僧官史》作者经过考索。\n" * 5
        h_hist = [h for h in audit.scan_text(t_hist, self.dic) if h["wrong"] == "官史"]
        self.assertEqual(h_hist, [])

        # 4) 纯 OOV 固定上下文专名「鉴传今」出现 5 次且无「传令」 -> 被邻字固定占比 veto 拦截
        t_name = "尹树广鉴传今译。\n" * 5
        h_name = [h for h in audit.scan_text(t_name, self.dic) if h["wrong"] == "传今"]
        self.assertEqual(h_name, [])

        # 5) 四字成语错字只报 1 条 4 字命中，不重复拆出 2 字子命中
        for text, wrong, right in [
            ("他非常引人注自。", "引人注自", "引人注目"),
            ("教徒声名狼籍。", "声名狼籍", "声名狼藉"),
            ("他言不由裹地说。", "言不由裹", "言不由衷"),
            ("这只是县花一现。", "县花一现", "昙花一现"),
        ]:
            with self.subTest(idiom=wrong):
                hits = audit.scan_text(text, self.dic)
                self.assertEqual(
                    [(h["wrong"], h["right"], h["len"]) for h in hits],
                    [(wrong, right, 4)],
                )

    def test_cli_defaults_and_downstream_from_audit(self):
        """真实入口默认值 + 下游 from_audit() 穿透验证。"""
        md_p = os.path.join(self.tmp, "book.md")
        rep_p = os.path.join(self.tmp, "report.json")
        out_txt = os.path.join(self.tmp, "audit.txt")
        out_js = os.path.join(self.tmp, "audit.json")
        ocr_d = os.path.join(self.tmp, "ocr")
        os.makedirs(ocr_d, exist_ok=True)

        p1 = "我们可以把这个人侵者看作威胁，并经常插人注脚与插入备注。"
        p2 = "她表现出瘾症倾向，教徒声名狼籍，而非常引人注目的是另一件事。"
        content = p1 + "\n" + p2 + "\n"
        # 制造 6 次「插人」触发老版 veto 边界
        extra = "再一次插人示例文字。\n" * 5
        full_md = content + extra
        jsonio.write_text(md_p, full_md)
        jsonio.write(rep_p, {"layout": {"page_map": [[0, 1], [len(p1) + 1, 2]]}})

        # 构造对应 OCR 页 JSON 供 from_audit 定位
        pagedoc.write(os.path.join(ocr_d, "p-001.png.json"), {
            "name": "p-001.png",
            "w": 1000, "h": 1400,
            "lines": [{"x0": 100, "y0": 200, "x1": 900, "y1": 240, "t": p1, "s": 0.99}],
        })
        pagedoc.write(os.path.join(ocr_d, "p-002.png.json"), {
            "name": "p-002.png",
            "w": 1000, "h": 1400,
            "lines": [{"x0": 100, "y0": 260, "x1": 900, "y1": 300, "t": p2, "s": 0.99}],
        })

        argv = ["audit.py", "--md", md_p, "--out", out_txt, "--json", out_js, "--report", rep_p]
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
            audit.main()

        hits = jsonio.read(out_js)
        pairs = {(h["wrong"], h["right"]) for h in hits}
        self.assertIn(("人侵", "入侵"), pairs)
        self.assertIn(("插人", "插入"), pairs)
        self.assertIn(("瘾症", "癔症"), pairs)
        self.assertIn(("声名狼籍", "声名狼藉"), pairs)
        self.assertNotIn(("引人", "引入"), pairs)
        self.assertTrue(os.path.isfile(out_txt))
        self.assertTrue(all(isinstance(h["freq"], int) for h in hits))

        # 下游穿透：喂给 decisions_core.sources.from_audit()
        doc = sources.from_audit(hits, rep_p, ocr_d)
        by_key = {e["key"]: e for e in doc["decisions"]}
        self.assertIn("p-001.png@200", by_key)
        e1 = by_key["p-001.png@200"]
        self.assertEqual(e1["verdict"], "B")
        self.assertIn("入侵者", e1["B"])
        self.assertIn("插入注脚", e1["B"])
        self.assertIn("p-002.png@260", by_key)
        e2 = by_key["p-002.png@260"]
        self.assertIn("癔症倾向", e2["B"])
        self.assertIn("声名狼藉", e2["B"])


if __name__ == "__main__":
    unittest.main()
