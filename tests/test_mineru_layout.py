"""MinerU standard 块级伪行的段落、脚注和目录。"""
import unittest

import layout
import pagedoc


def line(t, y, x=100, **fields):
    return {"t": t, "x0": x, "x1": 900, "y0": y, "y1": y + 40,
            "w": 900 - x, "h": 40, "s": 1.0, **fields}


def page(lines, idx=0):
    return {"idx": idx, "name": "p-%03d.png" % (idx + 1),
            "w": 1000, "h": 1400, "lines": lines}


class TestMineruLayout(unittest.TestCase):
    def test_pagedoc(self):
        self.assertIn("mineru", pagedoc.KNOWN_PRODUCERS)
        doc = page([line("段首。", 300, para_start=True)])
        pagedoc.stamp(doc, pagedoc.producer("mineru"), has_confidence=False)
        self.assertEqual(pagedoc.check(doc), [])

    def _assemble(self, *groups):
        pages = [page(lines, i) for i, lines in enumerate(groups)]
        cleaned = dict(enumerate(groups))
        stream = [(i, j) for i, lines in cleaned.items() for j in range(len(lines))]
        return layout.assemble(pages, cleaned, stream, [], set(), 40, 40)

    def test_same_page_start_without_indent(self):
        blocks = self._assemble([line("前段。", 300), line("后段。", 360, para_start=True)])
        self.assertEqual([b[1] for b in blocks], ["前段。", "后段。"])

    def test_page_break_only_uses_punctuation(self):
        blocks = self._assemble([line("上页", 1100)], [line("续文。", 300, para_start=True)],
                                [line("另起一段。", 300, para_start=True)])
        self.assertEqual(blocks, [("p", "上页续文。", [(0, 0), (2, 1)]),
                                  ("p", "另起一段。", [(0, 2)])])

    def test_legacy_indent(self):
        blocks = self._assemble([line("首行", 300), line("续文。", 360),
                                 line("缩进起段。", 420, x=180)])
        self.assertEqual([b[1] for b in blocks], ["首行续文。", "缩进起段。"])

    def _stars(self, rows):
        body = [line("甲*乙**。", 300)]
        notes = [dict(L, region="footnote") for L in rows]
        return layout.extract_star_notes([page(body + notes)], {0: body}, 40, 40)

    def test_star_notes_without_indent(self):
        for stars, starts in [(True, False), (False, True), (True, True)]:
            with self.subTest(stars=stars, starts=starts):
                fields = {"para_start": True} if starts else {}
                notes, subs = self._stars([
                    line("  *  甲注" if stars else "甲注", 1100, **fields),
                    line("续文。", 1150),
                    line("**乙注。" if stars else "乙注。", 1200, **fields),
                ])
                self.assertEqual([(it["mark"], it["text"]) for it in notes[0]],
                                 [("*", "甲注续文。"), ("**", "乙注。")])
                self.assertEqual(subs, {(0, 0): [(1, 2, "fn1"), (3, 5, "fn2")]})

    def test_star_notes_reject_whole_page(self):
        self.assertEqual(self._stars([line("*仅一条注。", 1100)]), ({}, {}))
        self.assertEqual(self._stars([line("*甲注未完", 1100), line("**乙注。", 1150)]),
                         ({}, {}))

    def test_missing_mark_starts_separate_note(self):
        p = page([line("①甲注。", 1100, region="footnote", para_start=True),
                  line("乙注", 1150, region="footnote", para_start=True),
                  line("续文。", 1200, region="footnote")])
        notes = layout.extract_notes([p])[0]
        self.assertEqual([(it["n"], it["mark"], it["text"]) for it in notes],
                         [(1, "①", "甲注。"), (None, "", "乙注续文。")])

    def test_close_toc_entries(self):
        lines = [line("序言 /1", 300, para_start=True),
                 line("第一章 /5", 320, para_start=True)]
        entries = layout.parse_toc([page(lines)], {0: lines}, 40, 40, [0])
        self.assertEqual([(e["title"], e["page"]) for e in entries],
                         [("序言", 1), ("第一章", 5)])
