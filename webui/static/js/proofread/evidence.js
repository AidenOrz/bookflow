// 校对页中栏：原页证据图（单条精校与网格快扫）渲染。
import { el, clear, fmt, toast } from "../ui.js";
import { t, bi } from "../i18n.js";
import { pageUrl, cropUrl } from "../api.js";
import { VERDICT_LABEL, renderDiffSide, plainSide, engineCaption, hasCandidateB, shouldHighlightDiff } from "./diff.js";

export const GRID_PREFS_KEY = "bookflow.proofread.gridPrefs.v1";

export const GRID_SIZE_PRESETS = [
  { id: "compact", label: "紧凑", cardWidth: 210, imgHeight: 88 },
  { id: "normal", label: "标准", cardWidth: 280, imgHeight: 120 },
  { id: "large", label: "大图", cardWidth: 400, imgHeight: 176 }
];

export const GRID_PAGE_SIZE_OPTIONS = [12, 24, 36, 60, 100];

export const DEFAULT_GRID_PREFS = {
  cols: "auto",
  cardWidth: 280,
  imgHeight: 120,
  pageSize: 36
};

function clampInt(val, min, max, fallback) {
  const n = Number(val);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, Math.round(n)));
}

export function normalizeGridPrefs(raw) {
  const src = (raw && typeof raw === "object") ? raw : {};
  let cols = "auto";
  if (src.cols !== undefined && src.cols !== null && src.cols !== "auto" && src.cols !== "") {
    const n = Number(src.cols);
    if (Number.isFinite(n) && n >= 1) {
      cols = clampInt(n, 1, 6, 3);
    }
  }
  const cardWidth = clampInt(src.cardWidth, 180, 560, DEFAULT_GRID_PREFS.cardWidth);
  const imgHeight = clampInt(src.imgHeight, 72, 280, DEFAULT_GRID_PREFS.imgHeight);
  const rawPs = Number(src.pageSize);
  const pageSize = GRID_PAGE_SIZE_OPTIONS.indexOf(rawPs) >= 0 ? rawPs : DEFAULT_GRID_PREFS.pageSize;
  return { cols: cols, cardWidth: cardWidth, imgHeight: imgHeight, pageSize: pageSize };
}

export function gridStyleOf(prefs) {
  const p = normalizeGridPrefs(prefs);
  if (p.cols === "auto") {
    const imgH = clampInt(Math.round(p.cardWidth * 0.42), 72, 260, p.imgHeight);
    const density = p.cardWidth <= 230 ? "compact" : (p.cardWidth >= 360 ? "large" : "normal");
    return {
      gridTemplateColumns: "repeat(auto-fill, minmax(" + p.cardWidth + "px, 1fr))",
      imgMaxHeight: imgH + "px",
      density: density
    };
  }
  const density = (p.cols >= 5 || p.imgHeight <= 92)
    ? "compact"
    : ((p.cols <= 2 || p.imgHeight >= 165) ? "large" : "normal");
  return {
    gridTemplateColumns: "repeat(" + p.cols + ", minmax(0, 1fr))",
    imgMaxHeight: p.imgHeight + "px",
    density: density
  };
}

export function activeGridPresetId(prefs) {
  const p = normalizeGridPrefs(prefs);
  if (p.cols !== "auto") return "";
  for (let i = 0; i < GRID_SIZE_PRESETS.length; i++) {
    if (GRID_SIZE_PRESETS[i].cardWidth === p.cardWidth) return GRID_SIZE_PRESETS[i].id;
  }
  return "";
}

export function remapGridPage(oldPage, oldPageSize, newPageSize, totalItems) {
  const oldSz = Math.max(1, Number(oldPageSize) || DEFAULT_GRID_PREFS.pageSize);
  const newSz = Math.max(1, Number(newPageSize) || DEFAULT_GRID_PREFS.pageSize);
  const total = Math.max(0, Number(totalItems) || 0);
  const firstIdx = Math.max(0, Math.floor(Number(oldPage) || 0)) * oldSz;
  const maxPage = Math.max(0, Math.ceil(total / newSz) - 1);
  return Math.min(maxPage, Math.floor(firstIdx / newSz));
}

export function loadGridPrefs() {
  if (typeof localStorage === "undefined") return normalizeGridPrefs(null);
  try {
    const raw = localStorage.getItem(GRID_PREFS_KEY);
    if (!raw) return normalizeGridPrefs(null);
    return normalizeGridPrefs(JSON.parse(raw));
  } catch (e) {
    return normalizeGridPrefs(null);
  }
}

export function saveGridPrefs(prefs) {
  const clean = normalizeGridPrefs(prefs);
  if (typeof localStorage !== "undefined") {
    try {
      localStorage.setItem(GRID_PREFS_KEY, JSON.stringify(clean));
    } catch (e) { /* 忽略配额或隐私模式异常 */ }
  }
  return clean;
}

export function applyGridStyle(gridEl, prefs) {
  if (!gridEl) return;
  const st = gridStyleOf(prefs);
  gridEl.style.gridTemplateColumns = st.gridTemplateColumns;
  gridEl.style.setProperty("--pr-grid-img-h", st.imgMaxHeight);
  gridEl.dataset.density = st.density;
}

export function resolveEvidenceView(item, mode) {
  const page = (item && item.page) || "";
  const y0 = item ? item.y0 : undefined;
  const hasY0 = y0 !== undefined && y0 !== null && y0 !== "";
  const wantPage = mode === "page";
  if (!wantPage && !hasY0 && page) {
    return { mode: "page", fallback: true, hasY0: false, canCrop: false };
  }
  return {
    mode: wantPage ? "page" : "crop",
    fallback: false,
    hasY0: !!hasY0,
    canCrop: !!(hasY0 && page)
  };
}

function wireSegs(ctx) {
  const { viewModeSeg, modeSeg, zoomSeg, gridSizeCtrl } = ctx;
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
    }, t(label)));
  });
  const isGrid = viewMode === "grid";
  modeSeg.hidden = isGrid;
  zoomSeg.hidden = isGrid;
  if (gridSizeCtrl) {
    gridSizeCtrl.hidden = !isGrid;
    clear(gridSizeCtrl);
    if (isGrid) {
      const prefs = normalizeGridPrefs(ctx.getGridPrefs ? ctx.getGridPrefs() : null);
      const activePreset = activeGridPresetId(prefs);
      const presetSeg = el("div", { class: "segmented" });
      const presetBtns = new Map();

      const updatePresetActive = (p) => {
        const aid = activeGridPresetId(p);
        presetBtns.forEach((btn, id) => {
          btn.className = aid === id ? "active" : "";
        });
      };

      GRID_SIZE_PRESETS.forEach((pr) => {
        const btn = el("button", {
          type: "button",
          class: activePreset === pr.id ? "active" : "",
          title: t("卡片最小宽 {w}px（自动分列）", { w: pr.cardWidth }),
          onclick: () => {
            const next = normalizeGridPrefs({
              cols: "auto",
              cardWidth: pr.cardWidth,
              imgHeight: pr.imgHeight,
              pageSize: prefs.pageSize
            });
            if (ctx.setGridPrefs) ctx.setGridPrefs(next);
            const gridEl = ctx.stage ? ctx.stage.querySelector(".pr-grid") : null;
            applyGridStyle(gridEl, next);
            wireSegs(ctx);
          }
        }, t(pr.label));
        presetBtns.set(pr.id, btn);
        presetSeg.appendChild(btn);
      });

      const colSelect = el("select", {
        class: "select input-sm pr-grid-cols",
        title: t("网格列数"),
        "aria-label": t("网格列数"),
        onchange: (ev) => {
          const v = ev.target.value;
          const next = normalizeGridPrefs({
            cols: v === "auto" ? "auto" : Number(v),
            cardWidth: prefs.cardWidth,
            imgHeight: prefs.imgHeight,
            pageSize: prefs.pageSize
          });
          if (ctx.setGridPrefs) ctx.setGridPrefs(next);
          const gridEl = ctx.stage ? ctx.stage.querySelector(".pr-grid") : null;
          applyGridStyle(gridEl, next);
          wireSegs(ctx);
        }
      },
        el("option", { value: "auto", selected: prefs.cols === "auto" }, t("自动列")),
        [1, 2, 3, 4, 5, 6].map((n) =>
          el("option", { value: String(n), selected: prefs.cols === n }, t("{n} 列", { n }))
        )
      );

      const isAuto = prefs.cols === "auto";
      const valSpan = el("span", {
        class: "mono xs faint pr-grid-val",
        text: (isAuto ? prefs.cardWidth : prefs.imgHeight) + "px"
      });
      const rangeInput = el("input", {
        type: "range",
        class: "pr-grid-range",
        min: isAuto ? "180" : "72",
        max: isAuto ? "560" : "280",
        step: isAuto ? "10" : "8",
        value: String(isAuto ? prefs.cardWidth : prefs.imgHeight),
        title: isAuto ? t("调节卡片最小宽度") : t("调节卡片截图高度"),
        "aria-label": isAuto ? t("卡片宽度") : t("截图高度"),
        oninput: (ev) => {
          const cur = normalizeGridPrefs(ctx.getGridPrefs ? ctx.getGridPrefs() : prefs);
          const num = Number(ev.target.value);
          const next = normalizeGridPrefs(
            isAuto
              ? { cols: cur.cols, cardWidth: num, imgHeight: cur.imgHeight, pageSize: cur.pageSize }
              : { cols: cur.cols, cardWidth: cur.cardWidth, imgHeight: num, pageSize: cur.pageSize }
          );
          if (ctx.setGridPrefsLocal) ctx.setGridPrefsLocal(next);
          else if (ctx.setGridPrefs) ctx.setGridPrefs(next);
          valSpan.textContent = (isAuto ? next.cardWidth : next.imgHeight) + "px";
          updatePresetActive(next);
          const gridEl = ctx.stage ? ctx.stage.querySelector(".pr-grid") : null;
          applyGridStyle(gridEl, next);
        },
        onchange: (ev) => {
          const cur = normalizeGridPrefs(ctx.getGridPrefs ? ctx.getGridPrefs() : prefs);
          const num = Number(ev.target.value);
          const next = normalizeGridPrefs(
            isAuto
              ? { cols: cur.cols, cardWidth: num, imgHeight: cur.imgHeight, pageSize: cur.pageSize }
              : { cols: cur.cols, cardWidth: cur.cardWidth, imgHeight: num, pageSize: cur.pageSize }
          );
          if (ctx.setGridPrefs) ctx.setGridPrefs(next);
        }
      });

      gridSizeCtrl.appendChild(presetSeg);
      gridSizeCtrl.appendChild(colSelect);
      gridSizeCtrl.appendChild(el("label", { class: "pr-grid-slider-wrap" },
        el("span", { class: "xs faint", text: isAuto ? t("宽") : t("高") }),
        rangeInput,
        valSpan
      ));
    }
  }
  clear(modeSeg);
  const curItem = (!isGrid && typeof ctx.current === "function") ? ctx.current() : null;
  const ev = curItem
    ? resolveEvidenceView(curItem, mode)
    : { mode: mode, fallback: false, hasY0: true, canCrop: true };
  [["crop", "单行切片"], ["page", "整页"]].forEach(([m, label]) => {
    const dis = !!curItem && m === "crop" && !ev.canCrop;
    modeSeg.appendChild(el("button", {
      type: "button",
      class: (ev.mode === m ? "active" : "") + (dis ? " is-disabled" : ""),
      "aria-disabled": dis ? "true" : null,
      title: dis ? t("当前条目未定位到具体行坐标，已自动显示整页") : "",
      onclick: () => { if (dis) return; ctx.setMode(m); renderEvidence(ctx); }
    }, t(label)));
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
  const prefs = normalizeGridPrefs(ctx.getGridPrefs ? ctx.getGridPrefs() : { pageSize: ctx.gridPageSize });
  const pageSize = prefs.pageSize;

  stage.className = "pr-stage mode-grid";
  const items = ctx.groupItems();
  const groupLabel = currentGroup === "全部" ? t("全部") : (currentGroup === "未定位" ? t("未定位") : currentGroup);
  if (!items.length) {
    evMeta.textContent = groupLabel + " · " + t("{n} 条", { n: 0 });
    stage.appendChild(el("div", { class: "pr-noitem" },
      el("div", { class: "empty-title", text: t("没有可快扫的条目") }),
      el("div", { class: "empty-desc", text: t("左侧切换分组或调整筛选条件。") })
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
  evMeta.textContent = groupLabel + " · " + t("第 {a}-{b} 条 / 共 {total} 条", {
    a: start + 1, b: start + slice.length, total: fmt.num(items.length)
  });

  const gridWrap = el("div", { class: "pr-grid-wrap" });
  const psSelect = el("select", {
    class: "select input-sm pr-grid-pagesize",
    title: t("每页显示条数"),
    "aria-label": t("每页显示条数"),
    onchange: (ev) => {
      const nextPs = Number(ev.target.value);
      const nextPrefs = normalizeGridPrefs({
        cols: prefs.cols,
        cardWidth: prefs.cardWidth,
        imgHeight: prefs.imgHeight,
        pageSize: nextPs
      });
      const nextPage = remapGridPage(gridPage, pageSize, nextPrefs.pageSize, items.length);
      if (ctx.setGridPrefs) ctx.setGridPrefs(nextPrefs);
      ctx.setGridPage(nextPage);
      renderEvidence(ctx);
    }
  }, GRID_PAGE_SIZE_OPTIONS.map((sz) =>
    el("option", { value: String(sz), selected: sz === pageSize }, String(sz))
  ));

  gridWrap.appendChild(el("div", { class: "pr-grid-pager" },
    el("label", { class: "pr-grid-pagesize-wrap xs muted" },
      bi("每页 ", "Per page "), psSelect, bi(" 条", "")
    ),
    el("div", { class: "pr-grid-pager-nav" },
      el("button", {
        class: "btn btn-sm", type: "button", disabled: gridPage <= 0,
        onclick: () => { ctx.setGridPage(gridPage - 1); renderEvidence(ctx); }
      }, t("上一页")),
      el("span", { class: "mono xs muted", text: t("第 {p} / {total} 页", { p: gridPage + 1, total: totalPages }) }),
      el("button", {
        class: "btn btn-sm", type: "button", disabled: gridPage >= totalPages - 1,
        onclick: () => { ctx.setGridPage(gridPage + 1); renderEvidence(ctx); }
      }, t("下一页"))
    )
  ));

  const grid = el("div", { class: "pr-grid" });
  applyGridStyle(grid, prefs);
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
        badgeHost.appendChild(el("span", { class: "badge badge-warn", text: t("待定") }));
      }
      card.className = "pr-grid-card" + (vv ? " is-judged" : "");
    }
    paintBadge();

    const locBtn = el("button", {
      class: "pr-grid-loc mono", type: "button",
      title: t("切换到单条精校查看此条目"),
      onclick: () => {
        const idx = flat.findIndex((x) => x.key === it.key);
        if (idx >= 0) ctx.setIndex(idx);
        ctx.setViewMode("single");
        ctx.renderAll();
      }
    }, (it.page || "?") + (it.y0 !== undefined && it.y0 !== null ? "@" + it.y0 : ""));

    const head = el("div", { class: "pr-grid-head" },
      locBtn,
      it.need_line_confirm ? el("span", { class: "badge badge-warn", text: t("整行") }) : null,
      it.conflict_locked ? el("span", { class: "badge badge-danger", text: t("L3锁定") }) : null,
      el("span", { class: "spacer" }),
      badgeHost
    );

    let imgBox = null;
    if (!it.unlocated && it.page && it.y0 !== undefined && it.y0 !== null) {
      imgBox = el("div", { class: "pr-grid-img" },
        el("img", {
          src: cropUrl(taskId, it.page, it.y0, null, 1),
          alt: t("{page} 切片", { page: it.page }), loading: "lazy"
        })
      );
    }

    const hasB = hasCandidateB(it);
    const showDiff = shouldHighlightDiff(it);
    let bodyLines = [];
    if (it.unlocated) {
      bodyLines = [
        el("div", { class: "pr-grid-line" },
          el("span", { class: "pr-grid-side", text: t("建议") }),
          el("span", { class: "pr-grid-text", text: it.suggestion || t("（未定位）") })
        ),
        it.why
          ? el("div", { class: "pr-grid-line" },
              el("span", { class: "pr-grid-side", text: t("说明") }),
              el("span", { class: "pr-grid-text muted", text: it.why })
            )
          : null
      ].filter(Boolean);
    } else if (hasB) {
      bodyLines = [
        el("div", { class: "pr-grid-line" },
          el("span", { class: "pr-grid-side", text: "A" }),
          el("span", { class: "pr-grid-text" },
            showDiff ? renderDiffSide(it.diff, "a", it.A) : plainSide(it.A))
        ),
        el("div", { class: "pr-grid-line" },
          el("span", { class: "pr-grid-side", text: "B" }),
          el("span", { class: "pr-grid-text" },
            showDiff ? renderDiffSide(it.diff, "b", it.B) : plainSide(it.B))
        )
      ];
    } else {
      bodyLines = [
        el("div", { class: "pr-grid-line" },
          el("span", { class: "pr-grid-side", text: "A" }),
          el("span", { class: "pr-grid-text" }, plainSide(it.A))
        ),
        el("div", { class: "pr-grid-line" },
          el("span", { class: "pr-grid-side", text: t("注") }),
          el("span", { class: "pr-grid-text muted", text: it.note || t("无 B 候选，请核对 A 或点「精校」改写") })
        )
      ];
    }

    const lockAB = !!it.need_line_confirm || !!it.unlocated;
    const quickSet = (v) => {
      if (it.unlocated) {
        toast(t("未定位条目缺少行坐标，请点「精校」对照整页处理"), "warn");
        return;
      }
      if (it.need_line_confirm && (v === "A" || v === "B")) {
        toast(t("该条目需在单条精校中整行确认"), "warn");
        return;
      }
      if (v === "B" && !hasB) {
        toast(t("这一条没有 B 候选，请选 A 保留原文或点「精校」改写"), "warn");
        return;
      }
      local.set(it.key, { verdict: v, replacement: null });
      paintBadge();
      ctx.refreshProgress();
      if (typeof ctx.current === "function" && ctx.current() && ctx.current().key === it.key
          && typeof ctx.refreshDecide === "function") {
        ctx.refreshDecide();
      }
    };

    const actRow = el("div", { class: "pr-grid-actions" },
      el("button", { class: "btn btn-sm", type: "button", disabled: lockAB, onclick: () => quickSet("A") }, "A"),
      el("button", { class: "btn btn-sm", type: "button", disabled: lockAB || !hasB, title: !hasB ? t("本条无 B 候选") : "", onclick: () => quickSet("B") }, "B"),
      el("button", { class: "btn btn-sm btn-ghost", type: "button", disabled: !!it.unlocated, onclick: () => quickSet("?") }, t("跳过")),
      el("span", { class: "spacer" }),
      el("button", {
        class: "btn btn-sm btn-ghost", type: "button",
        onclick: () => {
          const idx = flat.findIndex((x) => x.key === it.key);
          if (idx >= 0) ctx.setIndex(idx);
          ctx.setViewMode("single");
          ctx.renderAll();
        }
      }, it.unlocated ? t("看整页") : t("精校"))
    );

    card.appendChild(head);
    if (imgBox) card.appendChild(imgBox);
    bodyLines.forEach((ln) => card.appendChild(ln));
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
  const ev = resolveEvidenceView(item, mode);
  const effectiveMode = ev.mode;
  stage.className = "pr-stage " + (effectiveMode === "page" ? "mode-page" : "mode-crop");

  if (!item) {
    evMeta.textContent = "—";
    stage.appendChild(el("div", { class: "pr-noitem" },
      el("div", { class: "empty-title", text: t("没有选中的条目") }),
      el("div", { class: "empty-desc", text: t("左侧选一个分组，或点「全部」从头开始。") })
    ));
    return;
  }

  const page = item.page || "";
  const y0 = item.y0;
  evMeta.textContent = page
    ? (page + (ev.hasY0 ? " · y=" + y0 : t(" · 未定位行（自动整页）")))
    : t("缺少页码");

  const wrap = el("div", { class: "pr-shot-wrap" });
  const holder = el("div", { class: "pr-shot-holder" });

  if (!page) {
    holder.appendChild(el("div", { class: "pr-shot-fail" },
      el("div", { class: "empty-title", text: t("证据图不可用") }),
      el("div", { class: "empty-desc", text: t("该条目缺少页码，无法加载原页图。") })
    ));
    wrap.appendChild(holder);
    stage.appendChild(wrap);
    return;
  }

  const url = effectiveMode === "crop" ? cropUrl(taskId, page, y0) : pageUrl(taskId, page);

  const img = el("img", {
    class: "pr-shot" + (zoom > 1 ? " is-zoomed" : ""),
    src: url,
    alt: t("{page} 证据图", { page }),
    style: { width: Math.round(zoom * 100) + "%" }
  });
  img.addEventListener("error", () => {
    if (!ctx.alive()) return;
    clear(holder);
    const acts = el("div", { class: "pr-empty-actions" });
    if (effectiveMode === "crop") {
      acts.appendChild(el("button", {
        class: "btn btn-sm btn-primary", type: "button",
        onclick: () => { ctx.setMode("page"); renderEvidence(ctx); }
      }, t("查看整页原图")));
    }
    acts.appendChild(el("button", {
      class: "btn btn-sm", type: "button",
      onclick: () => { renderEvidence(ctx); }
    }, t("重试")));
    holder.appendChild(el("div", { class: "pr-shot-fail" },
      el("div", { class: "empty-title", text: t("证据图不可用") }),
      el("div", {
        class: "empty-desc",
        text: effectiveMode === "crop"
          ? t("无法裁出该行切片（页图可能未渲染，或该行坐标与当前 OCR 不一致）。")
          : t("这一页的原图可能尚未渲染，或页码文件不存在。")
      }),
      acts
    ));
  });
  holder.appendChild(img);
  wrap.appendChild(holder);
  const engines = engineCaption(ctx.getData());
  wrap.appendChild(el("div", { class: "pr-shot-hint" },
    el("span", { text: ev.fallback
      ? t("未定位到具体行坐标，已自动显示整页原图 · 请以原图字形为准")
      : (effectiveMode === "crop"
        ? t("原页局部截图 · 请以原图字形为准")
        : t("原页整页（可拖动查看）· 请以原图字形为准")) }),
    engines ? el("span", { class: "faint", text: " ｜ " + engines }) : null
  ));
  stage.appendChild(wrap);
}
