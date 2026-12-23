"""fix.py 无损中文排版清洗与半角句点候选的回归测试。"""
import unittest

import fix
import layout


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


if __name__ == "__main__":
    unittest.main()
