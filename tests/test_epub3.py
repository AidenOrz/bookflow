"""epub3.py 的独立回归测试：属性转义 + validate() 漏检项 + 产物结构约定。

为什么单独一个文件：tests/test_layout.py 里的 TestEpubNotes 只覆盖了
「弹窗标记存在」这一条 happy path，以及一句「validate 返回 0」的宽松断言。
下面每条断言都对应一次实测确认过的缺陷——用最小 EPUB 手工构造验证过，
旧的 validate() 对其中 4 类（重复引用、引用无定义、定义在别章、图片缺失）
全部返回 0，等于没查。

断言一律按修好后的正确行为写，不迁就现状。

**用例组织方式**：按「包结构 / 脚注 / 属性转义 / 封面与空章 / 图片与表格」
五个主题归类。原来 12 个类各 1 个方法，看的人得挨个点开才知道这一层保证什么。

运行：python -m unittest discover -s tests
"""
import contextlib
import io
import os
import re
import sys
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import cover  # noqa: E402
import epub3  # noqa: E402

# epub:type 在 ElementTree 里是「命名空间 + 本地名」形式
OPS = "{http://www.idpf.org/2007/ops}type"


def build_epub(d, md, **kw):
    """在临时目录里构建一本 EPUB，返回 (路径, build 统计)。"""
    out = os.path.join(d, "t.epub")
    return out, epub3.build(md, out, **kw)


def aside_text(el):
    """aside 里的注文（跳过回链编号那个 <a role=doc-backlink>）。

    必须跳过：注文为空时，aside 里只剩 <a class="fnback">1</a>，不跳过就会
    把编号当成注文，"注文为空"永远查不出来。
    """
    buf = [el.text or ""]

    def walk(e):
        for c in e:
            if c.get("role") == "doc-backlink":
                if c.tail:
                    buf.append(c.tail)
                continue
            buf.append(c.text or "")
            walk(c)
            if c.tail:
                buf.append(c.tail)

    walk(el)
    return "".join(buf).strip()


def elements(root, pred):
    return [el for el in root.iter() if pred(el)]


def make_cover(d, name="cover.jpg"):
    p = os.path.join(d, name)
    with open(p, "wb") as f:
        f.write(b"\\xff\\xd8\\xff\\xe0fake-jpeg-bytes")
    return p


class TestPackageStructure(unittest.TestCase):
    """包结构：mimetype 条目、OPF/nav/ncx 可达性、toc_depth 过滤。"""

    MD = "\n".join([
        "# 第一章", "",
        "## 第一节", "",
        "正文一。", "",
        "### 第一小节", "",
        "正文二。", "",
    ])

    def test_mimetype_is_first_and_stored(self):
        """mimetype 必须是第 0 条目、STORED 不压缩、内容精确等于 application/epub+zip。

        旧 validate() 只查了「首个条目」和「压缩方式」，没查内容——写错成
        application/epub 或带换行都能过检，而阅读器会直接拒绝打开。
        """
        with tempfile.TemporaryDirectory() as d:
            out, _ = build_epub(d, "# 第一章\n\n正文。\n", title="t")
            with zipfile.ZipFile(out) as z:
                self.assertEqual(z.namelist()[0], "mimetype")
                self.assertEqual(z.getinfo("mimetype").compress_type,
                                 zipfile.ZIP_STORED, "mimetype 必须 STORED（spec 要求不压缩）")
                self.assertEqual(z.read("mimetype"), b"application/epub+zip")

    def test_all_package_refs_are_reachable(self):
        """OPF manifest/spine、nav.xhtml、toc.ncx 里的每个目标都必须真实可达。

        带 #anchor 的要连锚点一起查：锚点写的是 h{章号}_{序号}，一旦切章或
        toc_depth 改动就会错位，只查文件会在目录里留下死链。
        """
        with tempfile.TemporaryDirectory() as d:
            out, _ = build_epub(d, self.MD, title="t", toc_depth=3)
            with zipfile.ZipFile(out) as z:
                names = set(z.namelist())
                opf = ET.fromstring(z.read("content.opf"))
                nav = ET.fromstring(z.read("nav.xhtml"))
                ncx = ET.fromstring(z.read("toc.ncx"))
                docs = {n: ET.fromstring(z.read(n)) for n in names if n.endswith(".xhtml")}

            items = {el.get("id"): el.get("href")
                     for el in opf.iter() if el.tag.endswith("item")}
            self.assertTrue(items, "manifest 不能为空")
            for iid, href in items.items():
                self.assertIn(href.split("#")[0], names, "manifest 指向包外文件 %s" % iid)
            for el in elements(opf, lambda e: e.tag.endswith("itemref")):
                self.assertIn(el.get("idref"), items, "spine 引用了不存在的 item")

            for tree, tag in ((nav, "a"), (ncx, "content")):
                attr = "href" if tag == "a" else "src"
                for el in elements(tree, lambda e, t=tag: e.tag.endswith(t)):
                    h = el.get(attr)
                    if not h:
                        continue
                    f, _, frag = h.partition("#")
                    self.assertIn(f, docs, "目录指向包外文件 %s" % h)
                    if frag:
                        self.assertIn(frag, {e.get("id") for e in docs[f].iter()},
                                      "目录锚点不存在 %s" % h)
            self.assertEqual(epub3.validate(out), 0)

    def test_toc_depth_filters_nav(self):
        """toc_depth=1/2/3 时目录条目数为 1/2/3，ncx 同步。

        层级是印刷目录给的，书里标题有多深由书决定；目录显示到多深由 --toc-depth
        决定，两者不能混。
        """
        def nav_anchors(out):
            with zipfile.ZipFile(out) as z:
                nav = z.read("nav.xhtml").decode("utf-8")
            toc = nav.split('epub:type="toc"', 1)[1].split('epub:type="landmarks"', 1)[0]
            return re.findall(r'<a href="([^"]+)"', toc)

        for depth in (1, 2, 3):
            with self.subTest(toc_depth=depth):
                with tempfile.TemporaryDirectory() as d:
                    out, st = build_epub(d, self.MD, title="t", toc_depth=depth)
                    self.assertEqual(len(nav_anchors(out)), depth)
                    self.assertEqual(st["nav"], depth, "ncx 的 navPoint 数要同步")
                    self.assertEqual(epub3.validate(out), 0)


class TestNotes(unittest.TestCase):
    """脚注：弹窗注一一对应、重复引用/缺定义必须被检出、章末注的另一条分支。"""

    MD = "\n".join([
        "# 第一章", "",
        "正文开头[^fn1]有一个注。", "",
        "第二段[^fn2]。", "",
        "[^fn1]: 《晋书》卷九五。", "",
        "[^fn2]: 第二条注释。", "",
    ])

    def test_noteref_aside_one_to_one(self):
        """noteref 与 aside 必须严格一一对应，且 aside 注文非空。

        只查 "refs - asides" 这个单向差集是不够的：同一注号引用两次时两个集合
        都只有一个元素，差集为空，旧 validate 就这样放过了产出重复 id 的坏书。
        """
        with tempfile.TemporaryDirectory() as d:
            out, st = build_epub(d, self.MD, title="t")
            self.assertEqual(st["notes"], 2)
            with zipfile.ZipFile(out) as z:
                root = ET.fromstring(z.read("c001.xhtml"))
            refs = elements(root, lambda e: e.get(OPS) == "noteref")
            asides = elements(root, lambda e: e.get(OPS) == "footnote")
            self.assertEqual(len(refs), 2)
            self.assertEqual(len(asides), 2)
            self.assertEqual({el.get("href") for el in refs},
                             {"#" + el.get("id") for el in asides},
                             "引用与注文必须双向对齐")
            for a in asides:
                self.assertTrue(aside_text(a), "每条注文的正文不能为空")
            self.assertEqual(epub3.validate(out), 0)

    def test_broken_notes_are_caught(self):
        """两种真实的坏形态都必须被 validate 检出（旧版两个都返回 0）。

        重复引用：aside 只渲染 1 条，id=fnref-x 出现两次，阅读器回跳行为未定义。
        缺定义：注号还在、注文被 OCR 丢了，读者点开弹窗看到空白。
        """
        with tempfile.TemporaryDirectory() as d:
            out, _ = build_epub(d, "# 第一章\n\n前文[^x]，后文又见[^x]。\n\n[^x]: 注文。\n",
                                title="t")
            with zipfile.ZipFile(out) as z:
                x = z.read("c001.xhtml").decode("utf-8")
            self.assertEqual(x.count('id="fnref-x"'), 2, "产物里确实出现了重复 id")
            self.assertEqual(x.count('id="fn-x"'), 1, "注文只渲染了一条")
            self.assertGreater(epub3.validate(out), 0, "重复引用必须被 validate 检出")

        with tempfile.TemporaryDirectory() as d:
            out, _ = build_epub(d, "# 第一章\n\n正文[^nope]。\n", title="t")
            with zipfile.ZipFile(out) as z:
                root = ET.fromstring(z.read("c001.xhtml"))
            asides = elements(root, lambda e: e.get(OPS) == "footnote")
            self.assertEqual(len(asides), 1)
            self.assertEqual(aside_text(asides[0]), "", "缺定义时注文是空的")
            self.assertGreater(epub3.validate(out), 0, "注文为空必须被 validate 检出")

    def test_endnote_branch(self):
        """以 > 开头的行成为章末 endnote，条数相等且带 role=doc-endnote。

        扫描件的上标注号常被 OCR 漏掉，注文锚不上正文，只能整条留在章末。
        用 endnote 而不是 footnote：footnote 在阅读器里要弹窗，但没有对应的
        正文位置可弹，会被误当作坏脚注。
        """
        md = "\n".join([
            "# 第一章", "",
            "正文一段。", "",
            "> 第一条锚不上正文的注。",
            "> 第二条锚不上正文的注。",
            "> 第三条锚不上正文的注。",
            "",
        ])
        with tempfile.TemporaryDirectory() as d:
            out, _ = build_epub(d, md, title="t")
            with zipfile.ZipFile(out) as z:
                root = ET.fromstring(z.read("c001.xhtml"))
            ends = elements(root, lambda e: e.get(OPS) == "endnote")
            self.assertEqual(len(ends), 3, "每条引用块都要保留成章末注")
            for e in ends:
                self.assertEqual(e.get("role"), "doc-endnote")
                self.assertTrue(aside_text(e))
            self.assertEqual(epub3.validate(out), 0)


class TestAttributeEscaping(unittest.TestCase):
    def test_escape_in_attributes(self):
        """书名带双引号或注号带双引号时，产出的 XML 仍然必须可解析。

        旧代码用 esc()（quote=False）往 alt= / href= / id= 里塞值，一个双引号就
        提前闭合属性，整本 EPUB 解析失败。这条用例修 esc 之前是红的。
        """
        title = '书名"带引号'
        md = "\n".join([
            "# 第一章", "",
            '正文[^a"b]里有注。', "",
            '[^a"b]: 注文。', "",
        ])
        with tempfile.TemporaryDirectory() as d:
            jpg = make_cover(d)
            out, _ = build_epub(d, md, title=title, cover_jpg=jpg)
            with zipfile.ZipFile(out) as z:
                for n in z.namelist():
                    if n.endswith((".xhtml", ".opf", ".ncx", ".xml")):
                        ET.fromstring(z.read(n))     # 不抛异常才算过
                cover = z.read("cover.xhtml").decode("utf-8")
                c1 = z.read("c001.xhtml").decode("utf-8")
            # 属性里的双引号必须被转义；正文文本里的不需要（保持 quote=False）
            self.assertIn("&quot;", cover, "alt 里的双引号必须转义")
            self.assertNotIn('alt="%s"' % title, cover)
            self.assertIn("&quot;", c1, "注号出现在 id/href 里时必须转义")
            # validate 必须在 TemporaryDirectory 里跑：出了 with 块临时文件已经删了
            self.assertEqual(epub3.validate(out), 0)


class TestCoverAndEmptyChapter(unittest.TestCase):
    def test_cover_injection(self):
        """有封面时：cover.jpg / cover.xhtml 进包、OPF 带 cover-image、
        spine 第一位是 coverpage、nav landmarks 里有封面入口。

        这四条是 Apple Books / Kobo 认封面的全部依据，少一条就变成一个
        灰底占位方框。
        """
        with tempfile.TemporaryDirectory() as d:
            jpg = make_cover(d)
            out, _ = build_epub(d, "# 第一章\n\n正文。\n", title="t", cover_jpg=jpg)
            with zipfile.ZipFile(out) as z:
                names = set(z.namelist())
                opf = z.read("content.opf").decode("utf-8")
                nav = z.read("nav.xhtml").decode("utf-8")
            self.assertIn("cover.jpg", names)
            self.assertIn("cover.xhtml", names)
            self.assertIn('properties="cover-image"', opf)
            self.assertIn('idref="coverpage"', opf)
            self.assertLess(opf.index('idref="coverpage"'), opf.index('idref="c001"'),
                            "封面必须是 spine 第一项")
            landmarks = nav.split('epub:type="landmarks"', 1)[1]
            self.assertIn('epub:type="cover"', landmarks)
            self.assertIn('href="cover.xhtml"', landmarks)
            self.assertEqual(epub3.validate(out), 0)

    def test_empty_chapter_kept(self):
        """只有标题、没有正文的章也必须保留。

        真实场景：章首页单独一页，标题后直接翻页进正文；或者某章正文全在
        图版上。丢掉它会让目录少一项，全书页码跟着错位。
        """
        md = "# 第一章 空章\n\n# 第二章 有正文\n\n这里是正文。\n"
        with tempfile.TemporaryDirectory() as d:
            out, st = build_epub(d, md, title="t")
            self.assertEqual(st["chapters"], 2)
            with zipfile.ZipFile(out) as z:
                names = set(z.namelist())
                x1 = z.read("c001.xhtml").decode("utf-8")
            self.assertIn("c001.xhtml", names, "空章不能从产物里消失")
            self.assertIn('class="chapter-title"', x1)
            self.assertIn("第一章 空章", x1)
            self.assertEqual(epub3.validate(out), 0)


class TestImagesAndTables(unittest.TestCase):
    """md 里引用的图片必须真的进包，表格围栏必须渲染成一块。

    修之前 build() 的 files 只有 xhtml/css/cover.jpg：parse_md 认了 ![](x.png)，
    但文件从没进 zip、OPF manifest 也没有条目，成品里是一串碎图占位符。
    """

    def test_images_packed_and_missing_ones_detectable(self):
        """图进 zip + manifest；图不在磁盘上时不硬塞，但 validate 必须报出来。"""
        from PIL import Image
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "images"))
            Image.new("RGB", (40, 30), "white").save(
                os.path.join(d, "images", "fig-p001-1.png"))
            md = "# 第一章\n\n上文。\n\n![](images/fig-p001-1.png)\n\n下文。\n"
            out = os.path.join(d, "t.epub")
            epub3.build(md, out, title="t", base_dir=d)
            with zipfile.ZipFile(out) as z:
                names = set(z.namelist())
                opf = z.read("content.opf").decode("utf-8")
                x = z.read("c001.xhtml").decode("utf-8")
            self.assertIn("images/fig-p001-1.png", names)
            self.assertIn('href="images/fig-p001-1.png"', opf)
            self.assertIn('media-type="image/png"', opf)
            self.assertIn('<figure><img src="images/fig-p001-1.png"', x)
            self.assertEqual(epub3.validate(out), 0)

        # 图不在磁盘上：不硬塞进包，但 validate 报「图片不存在」
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "t.epub")
            epub3.build("# 第一章\n\n![](images/nope.png)\n", out, title="t", base_dir=d)
            with zipfile.ZipFile(out) as z:
                self.assertNotIn("images/nope.png", set(z.namelist()))
            self.assertGreater(epub3.validate(out), 0)

    def test_table_fence_renders_as_pre(self):
        """三反引号 table 围栏渲染成 <pre class="table-block">，围栏内空行不当分段。

        表格的行距会留下空行；若按普通 md 处理，空行会把一块表切成 N 个段落，
        那正是 layout 花力气聚合掉的东西，不能在渲染端又拆回去。
        """
        B3 = "```"
        md = "\n".join([
            "# 第一章", "",
            "上表说明如下。", "",
            B3 + "table",
            "唐初　鸿胪寺（崇玄署）",
            "武则天延载元年（694）　祠部",
            "",
            "玄宗开元二十四年（736）　鸿胪寺（崇玄署）",
            B3, "",
            "表后正文。", "",
        ])
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "t.epub")
            st = epub3.build(md, out, title="t")
            with zipfile.ZipFile(out) as z:
                x = z.read("c001.xhtml").decode("utf-8")
            self.assertEqual(x.count('<pre class="table-block">'), 1,
                             "空行不能把一块表拆成两个 pre")
            block = x.split('<pre class="table-block">', 1)[1].split("</pre>", 1)[0]
            self.assertIn("唐初", block)
            self.assertIn("玄宗开元二十四年", block, "空行之后的单元格必须还在块里")
            self.assertEqual(epub3.validate(out), 0)
            self.assertEqual(st["chapters"], 1)

    def test_unclosed_fence_and_plain_book(self):
        """围栏没闭合（md 被截断）时内容仍要落成表格块；
        无图无表的书产物里不能出现 img / table-block。"""
        B3 = "```"
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "t.epub")
            epub3.build("# 第一章\n\n" + B3 + "table\n共公僧　承玄署\n池方僧官　州郡僧正\n",
                        out, title="t")
            with zipfile.ZipFile(out) as z:
                x = z.read("c001.xhtml").decode("utf-8")
            self.assertIn("共公僧", x, "被截断的围栏不能把内容吞掉")
            self.assertIn("州郡僧正", x)

        # 无图无表的书（规训/黑格尔两本都是这种）是硬回归的落点
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "t.epub")
            st = epub3.build("# 第一章\n\n正文一段。\n\n正文二段。\n", out,
                             title="t", base_dir=d)
            with zipfile.ZipFile(out) as z:
                x = z.read("c001.xhtml").decode("utf-8")
                names = set(z.namelist())
            self.assertNotIn("<img", x)
            self.assertNotIn("table-block", x)
            self.assertFalse([n for n in names if n.startswith("images/")])
            self.assertEqual(epub3.validate(out), 0)
            self.assertEqual(st["files"], 6,
                             "无图时文件数不变（xhtml/css/nav/ncx/opf/container）")


_MIN_OPF = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
    'unique-identifier="uid">\n'
    '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
    '<dc:title>T</dc:title></metadata>\n'
    '<manifest><item id="c1" href="c1.xhtml" '
    'media-type="application/xhtml+xml"/></manifest>\n'
    '<spine toc="ncx"><itemref idref="c1"/></spine>\n'
    '</package>\n')


def _write_min_epub(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip",
                   compress_type=zipfile.ZIP_STORED)
        z.writestr("content.opf", _MIN_OPF.encode("utf-8"))
        z.writestr("c1.xhtml",
                   b'<?xml version="1.0" encoding="utf-8"?>'
                   b'<html xmlns="http://www.w3.org/1999/xhtml"><body><p>x</p>'
                   b'</body></html>')


class TestCoverTitleEscaping(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix=".tmp-bfcover-")
        self.epub = os.path.join(self.tmp, "t.epub")
        self.jpg = os.path.join(self.tmp, "cover.jpg")
        _write_min_epub(self.epub)
        with open(self.jpg, "wb") as f:
            f.write(b"\xff\xd8fakejpeg\xff\xd9")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cover_xhtml(self):
        with zipfile.ZipFile(self.epub) as z:
            return z.read("cover.xhtml").decode("utf-8")

    def img_alt(self, title):
        # 每次注入前重建一份**干净**的 epub：cover.inject 对已存在 cover.xhtml
        # 的包是跳过而不是覆盖，重复注入会安静地什么都不做。
        _write_min_epub(self.epub)
        with contextlib.redirect_stdout(io.StringIO()):
            cover.inject(self.epub, title, self.jpg)
        xml = self.cover_xhtml()
        root = ET.fromstring(xml)                 # 坏 XML 会在这里抛
        img = root.iter("{http://www.w3.org/1999/xhtml}img")
        el = next(img)
        return el.get("alt")

    def test_hostile_titles_keep_xml_valid(self):
        """书名进 alt="" 属性必须转义，否则整本 EPUB 是坏 XML。"""
        for title in (
            "中国僧官制度史",            # 普通书名：不得被改写
            "制度 & 信仰",               # & -> &amp;
            '《读书"札记"》',            # " -> &quot;
            "a<b>c",                      # < > 转义后应原样还原
        ):
            with self.subTest(title=title):
                self.assertEqual(self.img_alt(title), title)

        _write_min_epub(self.epub)
        with contextlib.redirect_stdout(io.StringIO()):
            cover.inject(self.epub, '<x> & 引"号\'', self.jpg)
        ET.fromstring(self.cover_xhtml())


if __name__ == "__main__":
    unittest.main()
