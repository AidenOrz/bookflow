// 成品页 · 图示与表格画廊及原页/EPUB 上下文三栏对照弹窗（纯 DOM 构建）。
import { el, clear, fmt, errorBar, emptyState, skeleton, openModal } from "../ui.js";
import { t, translatedMap } from "../i18n.js";
import { getEpubContext, pageUrl, describeError } from "../api.js";

export const FIG_KIND_LABELS = translatedMap({
  fig: "插图",
  tbl_img: "表格图片",
  tbl_text: "文本表格"
});

export function padPageName(page) {
  const n = Number(page);
  if (!n || isNaN(n)) return "";
  const s = String(Math.floor(n));
  return "p-" + (s.length >= 3 ? s : ("000" + s).slice(-3)) + ".png";
}

export function renderEpubInlines(parent, inlines, onFnClick) {
  const list = Array.isArray(inlines) ? inlines : [];
  list.forEach((tok) => {
    if (!tok) return;
    const kind = tok.t || "text";
    const txt = tok.text === undefined || tok.text === null ? "" : String(tok.text);
    if (kind === "fnref") {
      parent.appendChild(el("button", {
        type: "button",
        class: "op-epub-fnref",
        title: t("查看脚注"),
        text: "[" + (txt || t("注")) + "]",
        onclick: () => { if (typeof onFnClick === "function") onFnClick(tok.id || ""); }
      }));
    } else if (kind === "strong") {
      parent.appendChild(el("strong", { text: txt }));
    } else if (kind === "em") {
      parent.appendChild(el("em", { text: txt }));
    } else if (kind === "code") {
      parent.appendChild(el("code", { class: "op-md-inline-code", text: txt }));
    } else if (kind === "sup") {
      parent.appendChild(el("sup", { text: txt }));
    } else if (kind === "sub") {
      parent.appendChild(el("sub", { text: txt }));
    } else {
      parent.appendChild(document.createTextNode(txt));
    }
  });
}

export function openPageCompareModal(taskId, alive, opts) {
  const o = opts || {};
  const pUrl = o.pageUrl || (o.page ? pageUrl(taskId, padPageName(o.page)) : "");
  const hasEpubCtx = !!o.imageName;
  const modalBody = [];

  if (!hasEpubCtx) {
    if (o.info) {
      modalBody.push(el("div", { class: "op-compare-info", text: o.info }));
    }
    if (o.imgUrl && pUrl) {
      modalBody.push(el("div", { class: "op-compare-grid" },
        el("div", { class: "op-compare-col" },
          el("div", { class: "op-compare-head", text: t("提取区域") + (o.caption ? " · " + o.caption : "") }),
          el("div", { class: "op-compare-imgbox" },
            el("img", { src: o.imgUrl, alt: o.caption || t("提取图像") })
          )
        ),
        el("div", { class: "op-compare-col" },
          el("div", { class: "op-compare-head" },
            el("span", { text: o.page ? t("第 {p} 页原图", { p: o.page }) : t("原页") }),
            el("span", { class: "spacer" }),
            el("a", { class: "xs", href: pUrl, target: "_blank", rel: "noopener" }, t("新窗口打开"))
          ),
          el("div", { class: "op-compare-imgbox" },
            el("img", { src: pUrl, alt: t("原页图") })
          )
        )
      ));
    } else if (pUrl) {
      modalBody.push(el("div", { class: "op-compare-col" },
        el("div", { class: "op-compare-head" },
          el("span", { text: o.page ? t("第 {p} 页原图", { p: o.page }) : t("原页") }),
          el("span", { class: "spacer" }),
          el("a", { class: "xs", href: pUrl, target: "_blank", rel: "noopener" }, t("新窗口打开"))
        ),
        el("div", { class: "op-compare-imgbox" },
          el("img", { src: pUrl, alt: t("原页图") })
        )
      ));
    } else {
      modalBody.push(el("p", { class: "modal-text", text: t("该条目没有对应的原页图像。") }));
    }

    openModal({
      title: o.title || (o.page ? t("第 {p} 页对照", { p: o.page }) : t("原页查看")),
      width: o.imgUrl ? 1040 : 760,
      body: modalBody,
      actions: [{ label: t("关闭"), kind: "primary" }]
    });
    return;
  }

  let closed = false;
  let reqSeq = 0;
  let before = 3;
  let after = 3;
  let match = 0;
  let viewMode = "all"; // all | epub | compare

  const modeSeg = el("div", { class: "segmented" });
  const grid = el("div", { class: "op-compare-grid has-epub" });

  function applyModalMode() {
    clear(modeSeg);
    [["all", "三栏对照"], ["epub", "EPUB 上下文"], ["compare", "原页对照"]].forEach(([m, lbl]) => {
      modeSeg.appendChild(el("button", {
        type: "button", class: viewMode === m ? "active" : "",
        onclick: () => {
          if (viewMode === m) return;
          viewMode = m;
          applyModalMode();
        }
      }, t(lbl)));
    });
    grid.className = "op-compare-grid has-epub"
      + (viewMode === "epub" ? " mode-epub" : viewMode === "compare" ? " mode-compare" : "");
  }
  applyModalMode();

  modalBody.push(el("div", { class: "op-compare-bar" },
    el("div", { class: "op-compare-info", text: o.info || t("图片：{name}", { name: o.imageName }) }),
    modeSeg
  ));

  if (o.imgUrl) {
    grid.appendChild(el("div", { class: "op-compare-col is-crop" },
      el("div", { class: "op-compare-head", text: t("提取区域") + (o.caption ? " · " + o.caption : "") }),
      el("div", { class: "op-compare-imgbox" },
        el("img", { src: o.imgUrl, alt: o.caption || t("提取图像") })
      )
    ));
  }
  if (pUrl) {
    grid.appendChild(el("div", { class: "op-compare-col is-page" },
      el("div", { class: "op-compare-head" },
        el("span", { text: o.page ? t("第 {p} 页原图", { p: o.page }) : t("原页") }),
        el("span", { class: "spacer" }),
        el("a", { class: "xs", href: pUrl, target: "_blank", rel: "noopener" }, t("新窗口打开"))
      ),
      el("div", { class: "op-compare-imgbox" },
        el("img", { src: pUrl, alt: t("原页图") })
      )
    ));
  }

  const chapterChip = el("span", { class: "chip", hidden: true });
  const matchNav = el("span", { class: "op-epub-matchnav", hidden: true });
  const epubBox = el("div", { class: "op-epub-box" });
  grid.appendChild(el("div", { class: "op-compare-col is-epub" },
    el("div", { class: "op-compare-head" },
      el("span", { text: t("EPUB 上下文") }),
      chapterChip,
      el("span", { class: "spacer" }),
      matchNav
    ),
    epubBox
  ));
  modalBody.push(grid);

  function renderEpubContext(res, navOpts) {
    const nOpts = navOpts || {};
    const autoScroll = !!nOpts.autoScroll;
    const keepPos = nOpts.keepPos || "";
    const prevTop = epubBox.scrollTop;
    const prevHeight = epubBox.scrollHeight;
    clear(epubBox);
    if (res && (res.chapter_title || res.chapter_file)) {
      const parts = [];
      if (res.chapter_title) parts.push(res.chapter_title);
      if (res.chapter_file) parts.push(res.chapter_file);
      chapterChip.textContent = parts.join(" · ");
      chapterChip.hidden = false;
    } else {
      chapterChip.hidden = true;
    }

    clear(matchNav);
    if (res && res.found && Number(res.total_matches) > 1) {
      const totalM = Number(res.total_matches);
      const curM = Number(res.match_index || 0);
      matchNav.hidden = false;
      matchNav.appendChild(el("button", {
        type: "button", class: "btn btn-sm btn-ghost", disabled: curM <= 0,
        onclick: () => { match = Math.max(0, curM - 1); fetchContext({ autoScroll: true }); }
      }, t("上一处")));
      matchNav.appendChild(el("span", { class: "mono xs faint", text: (curM + 1) + "/" + totalM }));
      matchNav.appendChild(el("button", {
        type: "button", class: "btn btn-sm btn-ghost", disabled: curM >= totalM - 1,
        onclick: () => { match = Math.min(totalM - 1, curM + 1); fetchContext({ autoScroll: true }); }
      }, t("下一处")));
    } else {
      matchNav.hidden = true;
    }

    if (!res || !res.found) {
      epubBox.appendChild(emptyState(t("未能定位 EPUB 上下文"),
        (res && res.reason) || t("当前 EPUB 正文中未引用该图片。")));
      return;
    }

    const maxWin = Math.max(1, Number(res.max_window) || 60);
    const reader = el("article", { class: "op-epub-reader" });
    if (res.has_more_before) {
      reader.appendChild(el("button", {
        type: "button", class: "btn btn-sm btn-ghost op-epub-more",
        onclick: (ev) => {
          before = Math.min(maxWin, before + 6);
          fetchContext({ autoScroll: false, keepPos: "before", triggerBtn: ev.currentTarget });
        }
      }, t("↑ 展开前文")));
    } else if (Number(res.remaining_before) > 0) {
      reader.appendChild(el("div", {
        class: "op-epub-limit xs faint",
        text: t("前文仍有 {n} 段（已达单次预览上限，完整阅读请下载 EPUB）", { n: fmt.num(res.remaining_before) })
      }));
    }

    const fnNodes = new Map();
    const onFnClick = (fid) => {
      const node = fnNodes.get(fid);
      if (!node) return;
      try { node.scrollIntoView({ behavior: "smooth", block: "nearest" }); } catch (e) {}
      node.classList.add("is-flash");
      setTimeout(() => { if (!closed) node.classList.remove("is-flash"); }, 1400);
    };

    let targetEl = null;
    const blocks = Array.isArray(res.blocks) ? res.blocks : [];
    blocks.forEach((b) => {
      if (!b) return;
      const kind = b.kind || "p";
      if (kind === "heading") {
        const lv = Math.max(1, Math.min(6, Number(b.level) || 2));
        const h = el("h" + lv, { class: "op-epub-h" });
        renderEpubInlines(h, b.inlines, onFnClick);
        reader.appendChild(h);
      } else if (kind === "figure") {
        const fig = el("figure", { class: "op-epub-fig" + (b.is_target ? " is-target" : "") },
          b.is_target ? el("div", { class: "op-epub-fig-tag" },
            el("span", { class: "badge badge-accent", text: t("当前图片") })) : null,
          b.url
            ? el("img", { src: b.url, alt: b.alt || b.caption || b.name || t("插图") })
            : el("div", { class: "xs faint", text: t("（EPUB 图片资源缺失：{src}）", { src: b.src || b.name || "" }) }),
          b.caption ? el("figcaption", { text: b.caption }) : null
        );
        if (b.is_target && !targetEl) targetEl = fig;
        reader.appendChild(fig);
      } else if (kind === "table") {
        const tbl = el("table", { class: "table op-md-table" });
        const hdrs = Array.isArray(b.headers) ? b.headers : [];
        if (hdrs.length) {
          const tr = el("tr");
          hdrs.forEach((c) => tr.appendChild(el("th", { text: String(c || "") })));
          tbl.appendChild(el("thead", null, tr));
        }
        const tbody = el("tbody");
        (Array.isArray(b.rows) ? b.rows : []).forEach((r) => {
          const tr = el("tr");
          (Array.isArray(r) ? r : []).forEach((c) => tr.appendChild(el("td", { text: String(c || "") })));
          tbody.appendChild(tr);
        });
        tbl.appendChild(tbody);
        reader.appendChild(el("div", { class: "op-md-table-wrap" }, tbl));
      } else if (kind === "pre") {
        reader.appendChild(el("pre", { class: "op-epub-pre", text: b.text || "" }));
      } else if (kind === "endnote") {
        const aside = el("aside", { class: "op-epub-endnote" });
        renderEpubInlines(aside, b.inlines, onFnClick);
        reader.appendChild(aside);
      } else if (kind === "blockquote") {
        const bq = el("blockquote", { class: "op-md-quote" });
        renderEpubInlines(bq, b.inlines, onFnClick);
        reader.appendChild(bq);
      } else {
        const p = el("p", { class: "op-epub-p" });
        renderEpubInlines(p, b.inlines, onFnClick);
        reader.appendChild(p);
      }
    });

    if (res.has_more_after) {
      reader.appendChild(el("button", {
        type: "button", class: "btn btn-sm btn-ghost op-epub-more",
        onclick: (ev) => {
          after = Math.min(maxWin, after + 6);
          fetchContext({ autoScroll: false, keepPos: "after", triggerBtn: ev.currentTarget });
        }
      }, t("↓ 展开后文")));
    } else if (Number(res.remaining_after) > 0) {
      reader.appendChild(el("div", {
        class: "op-epub-limit xs faint",
        text: t("后文仍有 {n} 段（已达单次预览上限，完整阅读请下载 EPUB）", { n: fmt.num(res.remaining_after) })
      }));
    }

    const fns = Array.isArray(res.footnotes) ? res.footnotes : [];
    if (fns.length) {
      const fnSec = el("section", { class: "op-epub-footnotes" },
        el("div", { class: "op-epub-fn-head xs faint", text: t("本段脚注") })
      );
      fns.forEach((fn) => {
        if (!fn) return;
        const row = el("div", { class: "op-epub-fn" },
          el("span", { class: "badge badge-neutral mono", text: fn.num || fn.id || t("注") }),
          el("span", { text: fn.text || "" })
        );
        if (fn.id) fnNodes.set(fn.id, row);
        fnSec.appendChild(row);
      });
      reader.appendChild(fnSec);
    }

    epubBox.appendChild(reader);
    if (autoScroll && targetEl) {
      requestAnimationFrame(() => {
        if (!closed) {
          try { targetEl.scrollIntoView({ block: "center" }); } catch (e) {}
        }
      });
    } else if (keepPos === "before") {
      epubBox.scrollTop = Math.max(0, prevTop + (epubBox.scrollHeight - prevHeight));
    } else if (keepPos === "after") {
      epubBox.scrollTop = prevTop;
    }
  }

  function fetchContext(navOpts) {
    const nOpts = (typeof navOpts === "boolean") ? { autoScroll: navOpts } : (navOpts || {});
    const seq = ++reqSeq;
    if (nOpts.triggerBtn) {
      nOpts.triggerBtn.disabled = true;
      nOpts.triggerBtn.textContent = t("加载中…");
    } else {
      clear(epubBox).appendChild(skeleton(4));
    }
    getEpubContext(taskId, o.imageName, { before: before, after: after, match: match }).then((res) => {
      if (!alive() || closed || seq !== reqSeq) return;
      renderEpubContext(res, nOpts);
    }).catch((err) => {
      if (!alive() || closed || seq !== reqSeq) return;
      clear(epubBox);
      epubBox.appendChild(errorBar(describeError(err)));
      epubBox.appendChild(el("div", { class: "op-empty-actions" },
        el("button", {
          type: "button", class: "btn btn-sm",
          onclick: () => fetchContext({ autoScroll: !!nOpts.autoScroll })
        }, t("重试"))
      ));
    });
  }

  openModal({
    title: o.title || (o.page ? t("第 {p} 页对照", { p: o.page }) : t("原页与 EPUB 上下文")),
    width: 1280,
    body: modalBody,
    actions: [{ label: t("关闭"), kind: "primary" }],
    onClose: () => { closed = true; }
  });
  fetchContext({ autoScroll: true });
}

export function renderFiguresPanel(figuresHost, taskId, alive, res) {
  clear(figuresHost);
  const items = Array.isArray(res && res.items) ? res.items : [];
  const counts = { fig: 0, tbl_img: 0, tbl_text: 0 };
  items.forEach((it) => {
    const k = (it && it.kind) || "fig";
    counts[k] = (counts[k] || 0) + 1;
  });

  const head = el("div", { class: "card-head" },
    el("h2", { class: "card-title", text: t("图示与表格画廊") }),
    el("span", { class: "card-sub",
      text: items.length
        ? t("共 {total} 项（插图 {fig} · 表格图片 {tblImg} · 文本表格 {tblText}）", {
            total: fmt.num(items.length),
            fig: fmt.num(counts.fig),
            tblImg: fmt.num(counts.tbl_img),
            tblText: fmt.num(counts.tbl_text)
          })
        : t("暂无插图或表格") })
  );
  figuresHost.appendChild(head);

  if (!items.length) {
    figuresHost.appendChild(el("div", { class: "card-body" },
      emptyState(t("本书暂无插图或表格"), t("版面阶段未识别出插图或表格区域，或尚未生成 images/ 裁图。"))));
    return;
  }

  let kindFilter = "all";
  const filterSeg = el("div", { class: "segmented" });
  const grid = el("div", { class: "op-fig-grid" });

  function paintGrid() {
    clear(filterSeg);
    [["all", "全部"], ["fig", "插图"], ["tbl_img", "表格图"], ["tbl_text", "文本表"]].forEach(([k, lbl]) => {
      if (k !== "all" && !counts[k]) return;
      filterSeg.appendChild(el("button", {
        type: "button", class: kindFilter === k ? "active" : "",
        onclick: () => { kindFilter = k; paintGrid(); }
      }, t(lbl) + (k === "all" ? "" : " " + counts[k])));
    });

    clear(grid);
    const shown = kindFilter === "all" ? items : items.filter((it) => (it && (it.kind || "fig")) === kindFilter);
    shown.forEach((it) => {
      const k = (it && it.kind) || "fig";
      const kindLabel = FIG_KIND_LABELS[k] || k;
      const pageLbl = it && it.page ? t("第 {p} 页", { p: it.page }) : t("页码未知");
      const cap = (it && it.caption) || (it && it.name) || t("（无图注）");
      const open = () => openPageCompareModal(taskId, alive, {
        title: kindLabel + " · " + pageLbl,
        page: it && it.page,
        imageName: (it && it.name) || "",
        imgUrl: (it && it.url) || "",
        pageUrl: (it && it.page_url) || "",
        caption: (it && it.caption) || (it && it.name) || "",
        info: it && it.caption ? t("图注：{cap}", { cap: it.caption }) : ""
      });
      const thumb = (it && it.url)
        ? el("div", { class: "op-fig-thumb" },
            el("img", { src: it.url, alt: cap, loading: "lazy" }))
        : el("div", { class: "op-fig-thumb is-text" },
            el("span", { class: "badge badge-accent", text: t("文本表格") }),
            el("span", { class: "xs faint", text: t("已在正文渲染为结构化表格") }));
      const card = el("article", {
        class: "op-fig-card", tabindex: "0", role: "button",
        title: (it && it.name) ? t("点击对照原页与 EPUB 上下文") : t("点击对照原页图"),
        onclick: open,
        onkeydown: (ev) => {
          if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(); }
        }
      },
        thumb,
        el("div", { class: "op-fig-meta" },
          el("span", { class: "badge " + (k === "fig" ? "badge-neutral" : "badge-accent"), text: kindLabel }),
          el("span", { class: "mono xs faint", text: pageLbl })
        ),
        el("div", { class: "op-fig-cap", text: cap, title: cap })
      );
      grid.appendChild(card);
    });
  }

  head.appendChild(el("span", { class: "spacer" }));
  head.appendChild(filterSeg);
  paintGrid();
  figuresHost.appendChild(grid);
}
