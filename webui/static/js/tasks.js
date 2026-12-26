// 任务列表页（#/tasks）—— 每本书一张卡片。
// 数据来自 GET /api/state 的 runs[]（契约见 webui/API.md §2）。
// 设计规范见 docs/UI-DESIGN.md §4.1；本文件只做显示，不发明接口。
import { el, fmt, emptyState, stageStrip, STAGES, STAGE_LABELS } from "./ui.js";
import { t, bi } from "./i18n.js";

// 任务标识可能含斜杠（新布局是 runs/<book-id>），逐段编码后拼哈希路由
function taskHref(runId, suffix) {
  const base = "#/task/" + String(runId || "").split("/").map(encodeURIComponent).join("/");
  return suffix ? base + "/" + suffix : base;
}

function layoutLabel(layout) {
  // 说的是**磁盘上的目录怎么分层**（work/report/review 还是平铺的 pages/out），
  // 不是书的目录（TOC）。写成「新版目录」会紧挨着「页数」被读成书籍结构。
  if (layout === "tiered") return t("新版布局");
  if (layout === "flat") return t("旧版布局");
  return layout ? String(layout) : t("布局未知");
}

function failedStages(run) {
  const list = Array.isArray(run && run.stages) ? run.stages : [];
  return list.filter((s) => s && s.status === "failed");
}

// 状态徽标：已出成品 = 绿；有失败阶段 = 红；否则灰
function statusBadge(run) {
  const act = run && run.active_job;
  if (act && act.status === "running") {
    const st = act.cur_stage ? (STAGE_LABELS[act.cur_stage] || act.cur_stage) : t("准备中");
    return el("span", {
      class: "badge badge-accent",
      title: t("正在执行：{stage}", { stage: st }) + (act.last_line ? " — " + act.last_line : "")
    }, t("运行中 · {stage}", { stage: st }));
  }
  if (run && run.has_epub) {
    return el("span", {
      class: "badge badge-ok",
      title: run.epub_name ? t("成品文件：{name}", { name: run.epub_name }) : t("已出成品")
    }, t("已出成品"));
  }
  const bad = failedStages(run);
  if (bad.length) {
    const names = bad.map((s) => STAGE_LABELS[s.stage] || s.stage).join(bi("、", ", "));
    return el("span", { class: "badge badge-danger", title: t("失败的阶段：{names}", { names }) }, t("有阶段失败"));
  }
  const p = (run && run.progress) || {};
  const done = Number(p.done || 0);
  return el("span", { class: "badge badge-neutral", title: t("还没跑完全部阶段") }, done > 0 ? t("处理中") : t("未开始"));
}

function pendingBadge(run) {
  const pending = Number((run && run.pending_decisions) || 0);
  if (pending > 0) {
    return el("span", {
      class: "badge badge-warn",
      title: t("校对清单中尚未确认的条目数")
    }, t("待校对 {n} 条", { n: fmt.num(pending) }));
  }
  return el("span", { class: "badge badge-neutral", title: t("没有待校对的条目") }, t("无待校对"));
}

function taskCard(run, navigate) {
  const title = run.title || run.id || t("(未命名)");
  const pages = run.pages === null || run.pages === undefined ? t("页数未知") : t("{n} 页", { n: fmt.num(run.pages) });
  const p = run.progress || {};
  const done = Number(p.done || 0);
  const total = Number(p.total || STAGES.length);
  const act = run && run.active_job;
  const href = taskHref(run.id) + (act && act.job_id ? "?job=" + encodeURIComponent(act.job_id) : "");

  const card = el("article", {
    class: "card tk-card",
    tabindex: "0",
    role: "link",
    "aria-label": t("打开任务：{title}", { title }),
    title: t("打开处理进度：{title}", { title }),
    dataset: { id: run.id || "" }
  },
    el("div", { class: "tk-head" },
      el("h3", { class: "tk-title", text: title, title: title }),
      statusBadge(run)
    ),
    el("div", { class: "tk-meta" },
      el("span", { text: pages }),
      el("span", { class: "dot-sep", text: "·" }),
      el("span", { text: layoutLabel(run.layout) }),
      el("span", { class: "tk-rid mono", text: run.id || "-", title: t("任务编号") })
    ),
    el("div", { class: "tk-stages" },
      stageStrip(run),
      el("span", { class: "tk-stage-count", text: t("{done}/{total} 阶段", { done, total }) })
    ),
    el("div", { class: "tk-badges" }, pendingBadge(run)),
    el("div", { class: "tk-actions" },
      el("a", { class: "btn btn-sm", href: href }, t("打开")),
      el("a", { class: "btn btn-sm", href: taskHref(run.id, "proofread") }, t("校对")),
      run.has_epub
        ? el("a", { class: "btn btn-sm", href: taskHref(run.id, "output") }, t("成品"))
        : el("button", {
            class: "btn btn-sm", type: "button", disabled: true,
            title: t("这本书还没有成品，先跑完审核与打包阶段")
          }, t("成品"))
    )
  );

  const go = (ev) => {
    const t = ev.target;
    if (t && t.closest && t.closest("a,button")) return;
    navigate(href);
  };
  card.addEventListener("click", go);
  card.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") {
      const t = ev.target;
      if (t && t.closest && t.closest("a,button")) return;
      ev.preventDefault();
      navigate(href);
    }
  });
  return card;
}

export function mount(ctx) {
  const state = ctx.store.state || {};
  const runs = Array.isArray(state.runs) ? state.runs : [];
  const navigate = (h) => ctx.navigate(h);

  const root = el("div", { class: "view view-tasks" });

  root.appendChild(el("div", { class: "page-head" },
    el("div", null,
      el("h1", { class: "page-title", text: t("任务列表") }),
      el("p", { class: "page-sub", text: t("工作目录下的全部书籍任务。点卡片进入处理进度。") })
    ),
    el("div", { class: "page-head-actions" },
      el("a", { class: "btn btn-primary", href: "#/new" }, t("新建任务"))
    )
  ));

  if (!runs.length) {
    root.appendChild(el("div", { class: "card" },
      el("div", { class: "empty" },
        el("div", { class: "empty-icon", text: "▤" }),
        el("div", { class: "empty-title", text: t("还没有任何任务") }),
        el("div", { class: "empty-desc", text: t("工作目录下没有找到书籍任务。上传一本 PDF，选好方案，就能开始处理。") }),
        el("a", { class: "btn btn-primary", href: "#/new" }, t("新建任务"))
      )
    ));
    return root;
  }

  const totalPending = runs.reduce((acc, r) => acc + Number((r && r.pending_decisions) || 0), 0);
  const epubCount = runs.filter((r) => r && r.has_epub).length;

  const search = el("input", {
    class: "input input-sm tk-search",
    type: "search",
    placeholder: t("按书名或编号搜索…"),
    "aria-label": t("按书名或编号搜索任务"),
    oninput: (ev) => filter(ev.target.value)
  });

  root.appendChild(el("div", { class: "tk-toolbar" },
    el("div", { class: "tk-summary" },
      el("span", null, bi("共 ", "Total: "), el("b", { text: fmt.num(runs.length) }), bi(" 个任务", " tasks")),
      el("span", { class: "dot-sep", text: "·" }),
      el("span", null, bi("待校对合计 ", "Pending: "), el("b", { text: fmt.num(totalPending) }), bi(" 条", " items")),
      el("span", { class: "dot-sep", text: "·" }),
      el("span", null, bi("已出成品 ", "Built EPUBs: "), el("b", { text: fmt.num(epubCount) }), bi(" 本", ""))
    ),
    search
  ));

  const grid = el("div", { class: "tk-grid" });
  const cards = [];
  runs.forEach((run) => {
    const card = taskCard(run, navigate);
    cards.push({
      node: card,
      hay: ((run.title || "") + " " + (run.id || "")).toLowerCase()
    });
    grid.appendChild(card);
  });

  const noResult = el("div", { class: "card tk-noresult", hidden: true },
    emptyState(
      t("没有匹配的任务"),
      t("没有找到匹配该书名或编号的任务。请换个关键词，或清空搜索框查看全部。"),
      el("button", {
        class: "btn", type: "button",
        onclick: () => { search.value = ""; filter(""); search.focus(); }
      }, t("清空搜索"))
    )
  );

  root.appendChild(grid);
  root.appendChild(noResult);

  function filter(q) {
    const needle = String(q || "").trim().toLowerCase();
    let shown = 0;
    for (let i = 0; i < cards.length; i++) {
      const hit = !needle || cards[i].hay.indexOf(needle) >= 0;
      cards[i].node.hidden = !hit;
      if (hit) shown++;
    }
    grid.hidden = shown === 0;
    noResult.hidden = shown !== 0;
  }

  return root;
}