"""fix.py 无损中文排版清洗、半角句点候选与纠错规则表的回归测试。"""
import os
import tempfile
import unittest

from decisions_core import sources
import fix
import jsonio
import layout
import pagedoc


class TestCleanTypography(unittest.TestCase):
    def test_cjk_single_spaces_and_protections(self):
        cleaned, stat = fix.clean_typography(
            "其意义并非 显而易见，从 根 本 上毫无反抗地。", is_heading=False
        )
        self.assertEqual(cleaned, "其意义并非显而易见，从根本上毫无反抗地。")
        self.assertEqual(stat.get("中文间多余空格"), 4)

        # 标题保护：章节号后空格与标题内空格不动
        head, _ = fix.clean_typography("第一章 符号与结构", is_heading=True)
        self.assertEqual(head, "第一章 符号与结构")

        # 署名、章节号、中英空格、多空格缩进必须保留
        for kept in (
            "测试作者 著",
            "第一章 导言",
            "polis 和 oikos",
            "左右  对齐",
        ):
            with self.subTest(kept=kept):
                got, _ = fix.clean_typography(kept, is_heading=False)
                self.assertEqual(got, kept)

    def test_halfwidth_punct_and_negative_guards(self):
        cleaned, stat = fix.clean_typography(
            "一、政治之外生命:polis 和 oikos", is_heading=True
        )
        self.assertEqual(cleaned, "一、政治之外生命：polis 和 oikos")
        self.assertEqual(stat.get("中文半角冒号→："), 1)

        body, _ = fix.clean_typography(
            "误解:似乎成立,领域,建立;此;如（de facto)。", is_heading=False
        )
        self.assertEqual(body, "误解：似乎成立，领域，建立；此；如（de facto）。")

        # 负向保护：URL、时间、英文出版信息、千分位数字绝不误改
        for untouched in (
            "https://example.com/a:b",
            "12:30 开会",
            "Paris: Masson, 1943",
            "受访者 7,808 人",
            "a;b",
        ):
            with self.subTest(untouched=untouched):
                got, _ = fix.clean_typography(untouched, is_heading=False)
                self.assertEqual(got, untouched)

    def test_halfwidth_dot_only_emits_candidate(self):
        src = "将暴力区分为合法的与不合法的.其意义并非显而易见。"
        md, stat, detail = fix.apply(src, verbose=False)
        self.assertEqual(md, src, "汉字间半角句点绝不自动改正文")
        cands = [d for d in detail if "半角句点" in d.get("rule", "")]
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["action"], "candidate")
        self.assertEqual(cands[0]["suggest"], "的.其→的，其")

    def test_to_markdown_with_pages_switch_and_page_map_alignment(self):
        # 第一行有 1 个多余空格，第二行从跨页位置开始
        p1 = "其意义并非 显而易见。"
        p2 = "必须坚决反对自然法的这种误解:似乎。"
        blocks = [("p", p1 + p2, [(0, 0), (len(p1), 1)])]

        md_clean, pm_clean = layout.to_markdown_with_pages(
            blocks, {"clean_typography": True, "_page_nos": {0: 52, 1: 53}}
        )
        self.assertIn("其意义并非显而易见。", md_clean)
        self.assertIn("误解：似乎。", md_clean)
        # 第二页偏移必须精确指向“必须”开头
        off_p2 = [off for off, pg in pm_clean if pg == 53][0]
        self.assertTrue(md_clean[off_p2:].startswith("必须坚决反对"))

        md_raw, _ = layout.to_markdown_with_pages(
            blocks, {"clean_typography": False, "_page_nos": {0: 52, 1: 53}}
        )
        self.assertIn("其意义并非 显而易见。", md_raw)
        self.assertIn("误解:似乎。", md_raw)

    def test_cross_line_clean_and_hash_escape_offsets(self):
        """P2 #16.2: 跨行混用括号整段清洗生效，且行首 # 转义后第二行偏移精准 +1。"""
        # 1) 跨行不对称括号 （foo) 被整段清洗为 （foo）
        p1 = "说明（de "
        p2 = "facto)继续正文。"
        md_p, pm_p = layout.to_markdown_with_pages(
            [("p", p1 + p2, [(0, 0), (len(p1), 1)])],
            {"clean_typography": True, "_page_nos": {0: 10, 1: 11}},
        )
        self.assertIn("（de facto）继续正文。", md_p)
        off_p2 = [off for off, pg in pm_p if pg == 11][0]
        self.assertTrue(md_p[off_p2:].startswith("facto）"))

        # 2) 行首 # 转义为 \# 后，第 2 行偏移精确指向「第二」
        h1 = "# 注释 "
        h2 = "第二行内容。"
        md_h, pm_h = layout.to_markdown_with_pages(
            [("p", h1 + h2, [(0, 0), (len(h1), 1)])],
            {"clean_typography": True, "_page_nos": {0: 20, 1: 21}},
        )
        self.assertTrue(md_h.startswith(r"\# 注释"))
        off_h1 = [off for off, pg in pm_h if pg == 20][0]
        off_h2 = [off for off, pg in pm_h if pg == 21][0]
        self.assertEqual(off_h1, 0)
        self.assertTrue(md_h[off_h2:].startswith("第二行内容。"), repr(md_h[off_h2:]))


class TestAutoAndCandRules(unittest.TestCase):
    """新增 AUTO_RULES / CAND_RULES 双向正反矩阵、conservative 降级与下游穿透。"""

    def test_auto_rules_positive_and_long_first(self):
        cases = [
            ("他儿乎没注意到。", "他几乎没注意到。"),
            ("蓝眼晴看着前方。", "蓝眼睛看着前方。"),
            ("词汇索弓在书末。", "词汇索引在书末。"),
            ("由郐子手执行。", "由刽子手执行。"),
            ("尼僧僧宫制度。", "尼僧僧官制度。"),
            ("具休操作如下。", "具体操作如下。"),
            ("非常引人注自。", "非常引人注目。"),
            ("处理学符串数据。", "处理字符串数据。"),
            ("迫不得己离开。", "迫不得已离开。"),
            ("教徒声名狼籍。", "教徒声名狼藉。"),
            ("他言不由裹地说。", "他言不由衷地说。"),
            ("这只是县花一现。", "这只是昙花一现。"),
            ("显得嗨涩难懂。", "显得晦涩难懂。"),
            ("呈献不容小靓的力量。", "呈献不容小觑的力量。"),
            ("掷殷子游戏。", "掷骰子游戏。"),
            ("侧隐之心人皆有之。", "恻隐之心人皆有之。"),
            ("暖昧的态度。", "暧昧的态度。"),
            ("两者不分轩轻。", "两者不分轩轾。"),
            ("茕茕子立的背影。", "茕茕孑立的背影。"),
            ("估恶不悛之人。", "怙恶不悛之人。"),
            ("衣着通遢。", "衣着邋遢。"),
            ("懒情与饥俄。", "懒惰与饥饿。"),
            ("政洽千扰与釆取措施。", "政治干扰与采取措施。"),
            ("追求自甶。", "追求自由。"),
            ("风毛麟角。", "凤毛麟角。"),
            ("瘠症与痣症。", "癔症与癔症。"),
            ("嵌人公式于未尾。", "嵌入公式于末尾。"),
        ]
        for src, want in cases:
            with self.subTest(src=src):
                got, stat, _ = fix.apply(src, verbose=False, conservative=True)
                self.assertEqual(got, want, "AUTO_RULES 应即使在 conservative=True 下也命中: %s" % src)
                self.assertTrue(stat)

    def test_cand_rules_positive_negative_matrix(self):
        positives = [
            ("通过插人注脚来实现。", "通过插入注脚来实现。"),
            ("没有主体性的卷人。", "没有主体性的卷入。"),
            ("这种介人才成为可能。", "这种介入才成为可能。"),
            ("罪犯是否落人法律之手。", "罪犯是否落入法律之手。"),
            ("把这个人侵者看作威胁。", "把这个入侵者看作威胁。"),
            ("逼迫另一门语言闯人的母语。", "逼迫另一门语言闯入的母语。"),
            ("不把自己当作条目列人的目录。", "不把自己当作条目列入的目录。"),
            ("把它归人同一个类别。", "把它归入同一个类别。"),
            ("吸人象征符。", "吸入象征符。"),
            ("把实在编人讨论。", "把实在编入讨论。"),
            ("投人复杂的任务。", "投入复杂的任务。"),
            ("注人新的活力。", "注入新的活力。"),
            ("渗人文化肌理。", "渗入文化肌理。"),
            ("随后被判人狱。", "随后被判入狱。"),
            ("抵达其自的地。", "抵达其目的地。"),
            ("意指链的自动展并。", "意指链的自动展开。"),
            ("抛掷硬市的结果。", "抛掷硬币的结果。"),
            ("男女僧倡戒律。", "男女僧侣戒律。"),
            ("受到司伴压力。", "受到同伴压力。"),
            ("不得己而为之。", "不得已而为之。"),
            ("对社会的辨证认识。", "对社会的辩证认识。"),
        ]
        for src, want in positives:
            with self.subTest(pos=src):
                got, _stat, _ = fix.apply(src, verbose=False, conservative=False)
                self.assertEqual(got, want)

        negatives = [
            "各自的地位不同。",
            "向各方向扩展并且汇合。",
            "这是个人侵犯行为。",
            "不能容忍个人侵占公产。",
            "高僧倡导护生。",
            "所谓硬市场需求。",
            "公司伴手礼清单。",
            "中介人员与中介人才。",
            "不要落人口实和话柄。",
            "前列人物名单。",
            "回归人家生活。",
            "中医讲究辨证论治与辨证施治。",
            "临床辨证分型与辨证用药。",
        ]
        for src in negatives:
            with self.subTest(neg=src):
                got, stat, detail = fix.apply(src, verbose=False, conservative=False)
                self.assertEqual(got, src, "CAND_RULES 误伤正确文本: %s -> %s (%r)" % (src, got, stat))
                self.assertEqual(fix.candidates(detail), [])

    def test_conservative_mode_and_downstream_from_fix_candidates(self):
        src = "罪犯落人法律之手，随后抛掷硬市并遭到司伴压力。"
        got, stat, detail = fix.apply(src, verbose=False, conservative=True)
        self.assertEqual(got, src, "conservative=True 下候选规则绝不改正文")
        self.assertEqual(stat, {})
        cands = fix.candidates(detail)
        suggests = {c["suggest"] for c in cands}
        self.assertEqual(suggests, {"落人→落入", "硬市→硬币", "司伴→同伴"})

        with tempfile.TemporaryDirectory(prefix=".tmp-fix-down-") as d:
            md_p = os.path.join(d, "book.md")
            rep_p = os.path.join(d, "report.json")
            ocr_d = os.path.join(d, "ocr")
            os.makedirs(ocr_d, exist_ok=True)
            jsonio.write_text(md_p, src)
            jsonio.write(rep_p, {
                "layout": {"page_map": [[0, 1]]},
                "fix_candidates": cands,
            })
            pagedoc.write(os.path.join(ocr_d, "p-001.png.json"), {
                "name": "p-001.png",
                "w": 1000, "h": 1400,
                "lines": [{"x0": 100, "y0": 180, "x1": 900, "y1": 220, "t": src, "s": 0.99}],
            })
            doc = sources.from_fix_candidates(rep_p, ocr_d)
            self.assertEqual(len(doc["decisions"]), 1)
            e = doc["decisions"][0]
            self.assertEqual(e["key"], "p-001.png@180")
            self.assertEqual(e["verdict"], "?")
            self.assertEqual(e["B"], "罪犯落入法律之手，随后抛掷硬币并遭到同伴压力。")


if __name__ == "__main__":
    unittest.main()
