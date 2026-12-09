// 校对页中栏：原页证据图（单条精校与网格快扫）渲染。
import { el, clear, fmt, toast } from "../ui.js";
import { pageUrl, cropUrl } from "../api.js";
import { VERDICT_LABEL, renderDiffSide, plainSide, engineCaption } from "./diff.js";

function wireSegs(ctx) {
  const { viewModeSeg, modeSeg, zoomSeg } = ctx;
  const viewMode = ctx.getViewMode();
  const mode = ctx.getMode();
  const zoom = ctx.getZoom();

  clear(viewModeSeg);
  [["single", "单条精校"], ["grid", "网格快扫"]].forEach(([vm, label]) => {
    viewModeSeg.appendChild(el("button", {
      type: "button", class: viewMode === vm ? "active" : "",
      onclick: () => {
        if (ctx.getViewMode() === vm) return;
        ctx.setViewMode(vm);
        ctx.setGridPage(0);
        renderEvidence(ctx);
      }
    }, label));
  });
  modeSeg.hidden = viewMode === "grid";
  zoomSeg.hidden = viewMode === "grid";
  clear(modeSeg);
  [["crop", "单行切片"], ["page", "整页"]].forEach(([m, label]) => {
    modeSeg.appendChild(el("button", {
      type: "button", class: mode === m ? "active" : "",
      onclick: () => { ctx.setMode(m); renderEvidence(ctx); }
    }, label));
  });
  clear(zoomSeg);
  [[1, "100%"], [1.5, "150%"], [2, "200%"], [3, "300%"]].forEach(([z, label]) => {
    zoomSeg.appendChild(el("button", {
      type: "button", class: zoom === z ? "active" : "",
      onclick: () => { ctx.setZoom(z); renderEvidence(ctx); }
    }, label));
  });
}

export function renderGridEvidence(ctx) {
  const { taskId, stage, evMeta, local } = ctx;
  const currentGroup = ctx.getCurrentGroup();
  const flat = ctx.getFlat();
  const pageSize = ctx.gridPageSize || 36;

  stage.className = "pr-stage mode-grid";
  const items = ctx.groupItems();
  if (!items.length) {
    evMeta.textContent = currentGroup + " · 0 条";
    stage.appendChild(el("div", { class: "pr-noitem" },
      el("div", { class: "empty-title", text: "没有可快扫的条目" }),
      el("div", { class: "empty-desc", text: "左侧切换分组或调整筛选条件。" })
    ));
    return;
  }

  const totalPages = Math.max(1, Math.ceil(items.length / pageSize));
  let gridPage = ctx.getGridPage();
  if (gridPage >= totalPages) gridPage = totalPages - 1;
  if (gridPage < 0) gridPage = 0;
  ctx.setGridPage(gridPage);

  const start = gridPage * pageSize;
  const slice = items.slice(start, start + pageSize);
  evMeta.textContent = currentGroup + " · 第 " + (start + 1) + "-" + (start + slice.length)
    + " 条 / 共 " + fmt.num(items.length) + " 条";

  const gridWrap = el("div", { class: "pr-grid-wrap" });
  if (totalPages > 1) {
    gridWrap.appendChild(el("div", { class: "pr-grid-pager" },
      el("button", {
        class: "btn btn-sm", type: "button", disabled: gridPage <= 0,
        onclick: () => { ctx.setGridPage(gridPage - 1); renderEvidence(ctx); }
      }, "上一页"),
      el("span", { class: "mono xs muted", text: "第 " + (gridPage + 1) + " / " + totalPages + " 页" }),
      el("button", {
        class: "btn btn-sm", type: "button", disabled: gridPage >= totalPages - 1,
        onclick: () => { ctx.setGridPage(gridPage + 1); renderEvidence(ctx); }
      }, "下一页")
    ));
  }

  const grid = el("div", { class: "pr-grid" });
  slice.forEach((it) => {
    const card = el("article", { class: "pr-grid-card" });
    const badgeHost = el("span");

    function paintBadge() {
      clear(badgeHost);
      const vv = ctx.verdictOf(it);
      if (vv) {
        badgeHost.appendChild(el("span", {
          class: "badge " + (vv === "?" ? "badge-neutral" : "badge-ok"),
          text: VERDICT_LABEL[vv] || vv
        }));
      } else {
        badgeHost.appendChild(el("span", { class: "badge badge-warn", text: "待定" }));
      }
      card.className = "pr-grid-card" + (vv ? " is-judged" : "");
    }
    paintBadge();

    const locBtn = el("button", {
      class: "pr-grid-loc mono", type: "button",
      title: "切换到单条精校查看此条目",
      onclick: () => {
        const idx = flat.findIndex((x) => x.key === it.key);
        if (idx >= 0) ctx.setIndex(idx);
        ctx.setViewMode("single");
        ctx.renderAll();
      }
    }, (it.page || "?") + (it.y0 !== undefined && it.y0 !== null ? "@" + it.y0 : ""));

    const head = el("div", { class: "pr-grid-head" },
      locBtn,
      it.need_line_confirm ? el("span", { class: "badge badge-warn", text: "整行" }) : null,
      el("span", { class: "spacer" }),
      badgeHost
    );

    let imgBox = null;
    if (!it.unlocated && it.page && it.y0 !== undefined && it.y0 !== null) {
      imgBox = el("div", { class: "pr-grid-img" },
        el("img", {
          src: cropUrl(taskId, it.page, it.y0, null, 1),
          alt: it.page + " 切片", loading: "lazy"
        })
      );
    }

    const aLine = el("div", { class: "pr-grid-line" },
      el("span", { class: "pr-grid-side", text: "A" }),
      el("span", { class: "pr-grid-text" },
        Array.isArray(it.diff) && it.diff.length ? renderDiffSide(it.diff, "a", it.A) : plainSide(it.A))
    );
    const bLine = el("div", { class: "pr-grid-line" },
      el("span", { class: "pr-grid-side", text: "B" }),
      el("span", { class: "pr-grid-text" },
        Array.isArray(it.diff) && it.diff.length ? renderDiffSide(it.diff, "b", it.B) : plainSide(it.B))
    );

    const lockAB = !!it.need_line_confirm || !!it.unlocated;
    const quickSet = (v) => {
      if (lockAB) {
        toast("该条目需在单条精校中整行确认", "warn");
        return;
      }
      local.set(it.key, { verdict: v, replacement: null });
      paintBadge();
      ctx.refreshProgress();
    };

    const actRow = el("div", { class: "pr-grid-actions" },
      el("button", { class: "btn btn-sm", type: "button", disabled: lockAB, onclick: () => quickSet("A") }, "A"),
      el("button", { class: "btn btn-sm", type: "button", disabled: lockAB, onclick: () => quickSet("B") }, "B"),
      el("button", { class: "btn btn-sm btn-ghost", type: "button", disabled: !!it.unlocated, onclick: () => quickSet("?") }, "跳过"),
      el("span", { class: "spacer" }),
      el("button", {
        class: "btn btn-sm btn-ghost", type: "button",
        onclick: () => {
          const idx = flat.findIndex((x) => x.key === it.key);
          if (idx >= 0) ctx.setIndex(idx);
          ctx.setViewMode("single");
          ctx.renderAll();
        }
      }, "精校")
    );

    card.appendChild(head);
    if (imgBox) card.appendChild(imgBox);
    card.appendChild(aLine);
    card.appendChild(bLine);
    card.appendChild(actRow);
    grid.appendChild(card);
  });
  gridWrap.appendChild(grid);
  stage.appendChild(gridWrap);
}

export function renderEvidence(ctx) {
  wireSegs(ctx);
  const { taskId, stage, evMeta } = ctx;
  clear(stage);
  if (ctx.getViewMode() === "grid") {
    renderGridEvidence(ctx);
    return;
  }
  const item = ctx.current();
  const mode = ctx.getMode();
  const zoom = ctx.getZoom();
  stage.className = "pr-stage " + (mode === "page" ? "mode-page" : "mode-crop");

  if (!item) {
    evMeta.textContent = "—";
    stage.appendChild(el("div", { class: "pr-noitem" },
      el("div", { class: "empty-title", text: "没有选中的条目" }),
      el("div", { class: "empty-desc", text: "左侧选一个分组，或点「全部」从头开始。" })
    ));
    return;
  }

  const page = item.page || "";
  const y0 = item.y0;
  evMeta.textContent = page + (y0 !== undefined && y0 !== null ? " · y=" + y0 : "");

  const url = mode === "crop" ? cropUrl(taskId, page, y0) : pageUrl(taskId, page);

  const wrap = el("div", { class: "pr-shot-wrap" });
  const holder = el("div", { class: "pr-shot-holder" });

  // 缩放：100% 就是「铺满证据区」。切片图本来就窄，再按自然尺寸显示会看不清，
  // 所以 crop 模式 100% = 容器宽度；page 模式 100% = 原始像素宽度（放大后才滚动）。
  const img = el("img", {
    class: "pr-shot",
    src: url,
    alt: page + " 证据图",
    style: mode === "crop"
      ? { width: Math.round(zoom * 100) + "%" }
      : { width: Math.round(zoom * 100) + "%" }
  });
  img.addEventListener("error", () => {
    if (!ctx.alive()) return;
    clear(holder);
    holder.appendChild(el("div", { class: "pr-shot-fail" },
      el("div", { class: "empty-title", text: "证据图不可用" }),
      el("div", { class: "empty-desc", text: "这一页的图片可能还没渲染，或该条目缺少页码。" }),
      el("button", {
        class: "btn btn-sm", type: "button",
        onclick: () => { renderEvidence(ctx); }
      }, "重试")
    ));
  });
  holder.appendChild(img);
  wrap.appendChild(holder);
  // 图注必须点明这是**原页图**：裁决的唯一依据是原书页面，不是 A/B 文本。
  // 同时把两侧引擎名带上——人判之前要知道「这两个候选是谁读出来的」，
  // 拿「文字层 vs OCR」当独立 OCR 分歧看，正是上一轮栽过的坑。
  const engines = engineCaption(ctx.getData());
  wrap.appendChild(el("div", { class: "pr-shot-hint" },
    el("span", { text: mode === "crop"
      ? "原页局部截图 · 请以原图字形为准"
      : "原页整页（可拖动查看）· 请以原图字形为准" }),
    engines ? el("span", { class: "faint", text: " ｜ " + engines }) : null
  ));
  stage.appendChild(wrap);
}
