// 应用入口：全局 store、哈希路由、首屏 GET /api/state。
// 路由与术语见 docs/UI-DESIGN.md §1：
//   #/tasks  任务列表 | #/new  新建任务 | #/task/:id  处理进度
//   #/task/:id/proofread  校对 | #/task/:id/output  成品
import { el, clear, toast, errorBar, skeleton, openModal, closeAllModals, confirmDialog } from "./ui.js";
import { getState, getDoctor, getVersion, describeError } from "./api.js";
import { t, bi, getLang, setLang, syncDocumentLang, isEn, translateDoctorItem } from "./i18n.js";
import * as tasksView from "./tasks.js";
import * as newView from "./new.js";
import * as progressView from "./progress.js";
import * as proofreadView from "./proofread.js";
import * as outputView from "./output.js";
import { openSettings } from "./settings.js";

// ---- 全局 store ----
export const store = {
  state: null,
  doctor: null,
  version: null,
  loading: false,
  error: null,
  lastLoadedAt: 0
};

let doctorPromise = null;
let versionPromise = null;

export function loadVersion(force) {
  if (versionPromise && !force) return versionPromise;
  if (!force && store.version) return Promise.resolve(store.version);
  versionPromise = getVersion().then((v) => {
    store.version = v || {};
    versionPromise = null;
    return store.version;
  }).catch((err) => {
    versionPromise = null;
    throw err;
  });
  return versionPromise;
}

export function loadDoctor(force) {
  if (doctorPromise && !force) return doctorPromise;
  if (!force && store.doctor) return Promise.resolve(store.doctor);
  doctorPromise = getDoctor().then((doc) => {
    store.doctor = doc || {};
    doctorPromise = null;
    renderHeader();
    return store.doctor;
  }).catch(() => {
    doctorPromise = null;
    return null;
  });
  return doctorPromise;
}

function openDoctorModal() {
  const host = el("div", { class: "doc-modal" });

  function paint(doc) {
    clear(host);
    if (!doc) {
      host.appendChild(el("p", { class: "modal-text", text: t("正在检测本地环境…") }));
      return;
    }
    const items = Array.isArray(doc.items) ? doc.items : [];
    const reqMiss = Array.isArray(doc.missing_required) ? doc.missing_required : [];
    const blocked = doc.blocked_stages || {};
    const blockedKeys = Object.keys(blocked);

    host.appendChild(el("div", { class: "doc-summary " + (doc.ok ? "is-ok" : "is-bad") },
      el("span", { class: "badge " + (doc.ok ? "badge-ok" : "badge-danger"),
        text: doc.ok ? t("必需依赖齐全") : t("缺少 {n} 项必需依赖", { n: reqMiss.length }) }),
      el("span", { class: "mono xs faint",
        text: "Python " + (doc.python_version || "") + (doc.python ? " · " + doc.python : "") })
    ));

    if (blockedKeys.length) {
      const sep = bi("、", ", ");
      const semi = bi("；", "; ");
      const blockedText = blockedKeys
        .map((s) => s + bi("（缺 ", " (missing ") + (blocked[s] || []).join(sep) + bi("）", ")"))
        .join(semi);
      host.appendChild(el("p", { class: "modal-text",
        text: t("受阻阶段：{detail}", { detail: blockedText }) }));
    }

    const tbody = el("tbody");
    items.forEach((rawIt) => {
      const it = translateDoctorItem(rawIt);
      const stBadge = it.ok
        ? el("span", { class: "badge badge-ok", text: t("已就绪") })
        : el("span", { class: "badge " + (it.optional ? "badge-warn" : "badge-danger"),
            text: it.optional ? t("可选缺失") : t("必需缺失") });
      const fixNode = it.ok
        ? el("span", { class: "mono xs faint", text: it.path || "—" })
        : el("code", { class: "doc-fix mono xs", text: it.fix || t("请检查安装") });
      tbody.appendChild(el("tr", null,
        el("td", { class: "mono", text: it.name || "" }),
        el("td", null, stBadge),
        el("td", { class: "muted", text: it.why || "" }),
        el("td", { class: "mono xs faint", text: Array.isArray(it.stages) ? it.stages.join(", ") : "" }),
        el("td", null, fixNode)
      ));
    });
    host.appendChild(el("div", { class: "doc-table-wrap" },
      el("table", { class: "table doc-table" },
        el("thead", null, el("tr", null,
          el("th", { text: t("依赖") }),
          el("th", { style: { width: "112px" }, text: t("状态") }),
          el("th", { text: t("用途") }),
          el("th", { text: t("影响阶段") }),
          el("th", { text: t("安装 / 路径") })
        )),
        tbody
      )
    ));
  }

  paint(store.doctor);
  if (!store.doctor) {
    loadDoctor(true).then((doc) => paint(doc || {}));
  }

  openModal({
    title: t("本地环境自检（doctor）"),
    width: 780,
    body: [host],
    actions: [
      { label: t("重新检测"), kind: "ghost", onClick: () => {
          paint(null);
          loadDoctor(true).then((doc) => paint(doc || {}));
          return false;
        } },
      { label: t("关闭"), kind: "primary" }
    ]
  });
}

let loadPromise = null;

export function loadState(force) {
  if (store.loading && loadPromise) return loadPromise;
  if (!force && store.state && Date.now() - store.lastLoadedAt < 2000) {
    return Promise.resolve(store.state);
  }
  store.loading = true;
  loadPromise = getState().then((data) => {
    store.state = data || {};
    store.error = null;
    store.lastLoadedAt = Date.now();
    store.loading = false;
    loadPromise = null;
    renderHeader();
    return store.state;
  }).catch((err) => {
    store.loading = false;
    loadPromise = null;
    store.error = describeError(err);
    renderHeader();
    throw err;
  });
  return loadPromise;
}

export function findRun(taskId) {
  const list = (store.state && store.state.runs) || [];
  for (let i = 0; i < list.length; i++) {
    if (list[i] && list[i].id === taskId) return list[i];
  }
  return null;
}

export function findPreset(presetId) {
  const list = (store.state && store.state.presets) || [];
  for (let i = 0; i < list.length; i++) {
    if (list[i] && list[i].id === presetId) return list[i];
  }
  return null;
}

// ---- 顶栏 ----
const NAV = [
  { href: "#/tasks", label: "任务列表", match: ["/tasks", "/", ""] },
  { href: "#/new", label: "新建任务", match: ["/new"] }
];

function renderHeader() {
  const bar = document.getElementById("topbar");
  if (!bar) return;
  clear(bar);
  const st = store.state || {};
  const path = currentPath();
  const en = isEn();

  bar.appendChild(el("div", { class: "brand" },
    el("span", { class: "brand-mark", text: en ? "B" : "书" }),
    el("span", { class: "brand-text", text: t("bookflow 工作台") })
  ));

  const nav = el("nav", { class: "nav" });
  NAV.forEach((item) => {
    const active = item.match.indexOf(path) >= 0;
    nav.appendChild(el("a", { class: "nav-link" + (active ? " active" : ""), href: item.href }, t(item.label)));
  });
  bar.appendChild(nav);

  const doc = store.doctor;
  let envClass = "env-pill";
  let envText = t("环境自检");
  let envTitle = t("查看 Python 与外部依赖状态");
  if (doc) {
    if (doc.ok) {
      const optMiss = Array.isArray(doc.missing) ? doc.missing.length : 0;
      envClass += " is-ok";
      envText = optMiss ? t("环境就绪（可选缺 {n}）", { n: optMiss }) : t("环境就绪");
      envTitle = optMiss
        ? t("必需依赖齐全；可选依赖缺失：{list}", { list: doc.missing.join(", ") })
        : t("所有必需与可选依赖已就绪");
    } else {
      const reqN = Array.isArray(doc.missing_required) ? doc.missing_required.length : 0;
      envClass += " is-bad";
      envText = t("缺依赖 {n} 项", { n: reqN });
      envTitle = t("缺少必需依赖：{list}（点击查看安装命令）", { list: (doc.missing_required || []).join(", ") });
    }
  }

  bar.appendChild(el("div", { class: "topbar-right" },
    st.cwd ? el("span", { class: "chip", title: t("当前工作目录"), text: st.cwd }) : null,
    el("button", {
      class: envClass, type: "button", title: envTitle,
      onclick: () => openDoctorModal()
    },
      el("span", { class: "env-pill-dot" }),
      el("span", { text: envText })
    ),
    el("button", {
      class: "btn btn-ghost btn-sm", type: "button", title: t("刷新全部任务状态"),
      onclick: async () => {
        if (typeof currentDirtyCheck === "function") {
          const warnMsg = currentDirtyCheck();
          if (warnMsg) {
            const ok = await confirmDialog({
              title: t("有未提交的修改"),
              message: warnMsg,
              confirmText: t("放弃并刷新"),
              cancelText: t("留在此页"),
              danger: true
            });
            if (!ok) return;
          }
        }
        loadDoctor(true);
        loadState(true).then(() => { navigate(location.hash, true); })
          .catch((e) => toast(describeError(e), "error"));
      }
    }, t("刷新")),
    el("button", {
      class: "btn btn-ghost btn-sm lang-toggle",
      type: "button",
      title: t("切换中 / 英文界面"),
      "aria-label": t("切换中 / 英文界面"),
      onclick: () => {
        setLang(isEn() ? "zh-CN" : "en");
      }
    },
      el("span", { class: "lang-opt" + (!en ? " is-active" : ""), text: "中" }),
      el("span", { class: "lang-sep", text: "/" }),
      el("span", { class: "lang-opt" + (en ? " is-active" : ""), text: "EN" })
    ),
    el("button", {
      class: "btn btn-ghost btn-sm", type: "button", title: t("设置（语言、快捷键等）"),
      onclick: () => openSettings({
        onChange: () => {
          window.dispatchEvent(new CustomEvent("bookflow:keys-changed"));
        },
        onOpenDoctor: () => openDoctorModal(),
        loadVersion: () => loadVersion(false),
        getDoctor: () => store.doctor ? Promise.resolve(store.doctor) : loadDoctor(false),
        isDirty: () => !!(typeof currentDirtyCheck === "function" && currentDirtyCheck())
      })
    }, t("设置"))
  ));
}

// ---- 路由 ----
let currentCleanup = null;
let currentDirtyCheck = null;
let renderToken = 0;

function safeDecode(s) {
  try { return decodeURIComponent(s); } catch (e) { return s; }
}

function currentPath() {
  const raw = (location.hash || "").replace(/^#/, "");
  const q = raw.indexOf("?");
  return q >= 0 ? raw.slice(0, q) : raw;
}

function parseRoute() {
  const raw = (location.hash || "#/tasks").replace(/^#/, "");
  const qIdx = raw.indexOf("?");
  const path = (qIdx >= 0 ? raw.slice(0, qIdx) : raw) || "/tasks";
  const query = {};
  if (qIdx >= 0) {
    const parts = raw.slice(qIdx + 1).split("&");
    for (let i = 0; i < parts.length; i++) {
      const p = parts[i];
      if (!p) continue;
      const eq = p.indexOf("=");
      const k = safeDecode(eq >= 0 ? p.slice(0, eq) : p);
      const v = eq >= 0 ? safeDecode(p.slice(eq + 1)) : "";
      query[k] = v;
    }
  }

  const seg = path.split("/").filter((s) => s !== "");
  if (seg.length === 0) return { name: "tasks", params: {}, query: query };
  if (seg[0] === "tasks") return { name: "tasks", params: {}, query: query };
  if (seg[0] === "new") return { name: "new", params: {}, query: query };

  if (seg[0] === "task" && seg.length >= 2) {
    // 任务 id 可以多段（新布局是 "runs/<book-id>"）。
    // 规矩只有一条：末段是视图名就吃掉它，剩下全部是 id。
    // 猜错的后果是把人送去一个 404 页面，所以宁可把不认识的字当 id。
    const rest = seg.slice(1);
    let view = "progress";
    const last = rest[rest.length - 1];
    if (last === "proofread" || last === "output") {
      view = last;
      rest.pop();
    }
    if (rest.length) {
      const id = rest.map((s) => safeDecode(s)).join("/");
      return { name: view, params: { id: id }, query: query };
    }
  }

  // 旧路由兜底：#/runs、#/setup、#/run/:id、.../triage、.../inspect
  if (seg[0] === "runs") return { name: "tasks", params: {}, query: query, legacy: true };
  if (seg[0] === "setup") return { name: "new", params: {}, query: query, legacy: true };
  if (seg[0] === "run" && seg.length >= 2) {
    const rest = seg.slice(1);
    let view = "progress";
    const last = rest[rest.length - 1];
    if (last === "triage") view = "proofread";
    else if (last === "inspect") view = "output";
    if (view !== "progress") rest.pop();
    if (rest.length) {
      return { name: view, params: { id: rest.map((s) => safeDecode(s)).join("/") },
               query: query, legacy: true };
    }
  }

  return { name: "notfound", params: { path: path }, query: query };
}

export function navigate(hash, replace) {
  if (replace) {
    const url = location.pathname + location.search + hash;
    history.replaceState(null, "", url);
    route();
  } else if (location.hash === hash) {
    route();
  } else {
    location.hash = hash;
  }
}

function setCrumbs(label) {
  const crumb = document.getElementById("crumbs");
  if (crumb) clear(crumb).appendChild(el("span", { text: label }));
}

function renderError(err, retry) {
  const main = document.getElementById("main");
  if (!main) return;
  clear(main).appendChild(el("div", { class: "view" },
    el("h1", { class: "page-title", text: t("出错了") }),
    errorBar(err),
    el("div", { class: "row-gap", style: { marginTop: "16px" } },
      el("button", { class: "btn btn-primary", type: "button", onclick: retry }, t("重试")))
  ));
}

const VIEWS = {
  tasks: { mod: tasksView, crumb: "任务列表" },
  new: { mod: newView, crumb: "新建任务" },
  progress: { mod: progressView, crumb: "处理进度" },
  proofread: { mod: proofreadView, crumb: "校对" },
  output: { mod: outputView, crumb: "成品" }
};

function updateCrumbsForRoute(r) {
  const view = VIEWS[r.name];
  if (!view) {
    setCrumbs(t("页面不存在"));
    return;
  }
  setCrumbs(t(view.crumb) + (r.params.id ? " · " + r.params.id : ""));
}

function route(opts) {
  const o = opts || {};
  const main = document.getElementById("main");
  if (!main) return;
  if (!o.keepModals) closeAllModals();
  if (typeof currentCleanup === "function") {
    try { currentCleanup(); } catch (e) { /* 清理失败不阻塞导航 */ }
  }
  currentCleanup = null;
  currentDirtyCheck = null;

  const token = ++renderToken;
  const r = parseRoute();
  renderHeader();

  // 旧路由自动改写成新路由，#/run/x/triage -> #/task/x/proofread
  if (r.legacy) {
    const parts = [r.name === "progress" ? "" : r.name].filter(Boolean);
    let target = r.name === "tasks" ? "#/tasks" : r.name === "new" ? "#/new"
      : "#/task/" + String(r.params.id || "").split("/").map(encodeURIComponent).join("/")
        + (parts.length ? "/" + parts[0] : "");
    if (location.hash !== target) {
      history.replaceState(null, "", location.pathname + location.search + target);
    }
    return route(o);
  }

  const ctx = {
    params: r.params,
    query: r.query,
    store: store,
    loadState: loadState,
    findRun: findRun,
    findPreset: findPreset,
    navigate: navigate,
    alive: () => token === renderToken,
    setCrumbs: setCrumbs,
    setDirtyCheck: (fn) => { currentDirtyCheck = fn; }
  };

  const view = VIEWS[r.name];
  if (!view) {
    setCrumbs(t("页面不存在"));
    clear(main).appendChild(el("div", { class: "view" },
      el("h1", { class: "page-title", text: t("页面不存在") }),
      el("p", { class: "muted", text: t("地址 {path} 没有对应的页面。", { path: r.params.path || "" }) }),
      el("a", { class: "btn btn-primary", href: "#/tasks" }, t("回到任务列表"))
    ));
    return;
  }

  updateCrumbsForRoute(r);
  clear(main).appendChild(skeleton(4));
  loadState(false).then(() => {
    if (token !== renderToken) return;
    clear(main);
    let node;
    try {
      node = view.mod.mount(ctx);
    } catch (e) {
      renderError(t("页面加载失败：{msg}", { msg: describeError(e) }), () => route());
      return;
    }
    if (typeof node === "function") {
      currentCleanup = node;
    } else if (node) {
      main.appendChild(node);
      if (typeof node.__cleanup === "function") currentCleanup = node.__cleanup;
    }
  }).catch((err) => {
    if (token !== renderToken) return;
    renderError(describeError(err), () => { loadState(true).catch(() => {}); route(); });
  });

  if (!o.keepScroll) window.scrollTo(0, 0);
}

function onLangChanged() {
  renderHeader();
  updateCrumbsForRoute(parseRoute());
  const dirty = typeof currentDirtyCheck === "function" ? currentDirtyCheck() : "";
  if (dirty) {
    window.dispatchEvent(new CustomEvent("bookflow:lang-soft-refresh"));
    toast(t("语言已切换；当前页有未提交内容或运行中日志，已保留现场"), "info", 4200);
    return;
  }
  route({ keepModals: true, keepScroll: true });
}

// ---- 启动 ----
function boot() {
  syncDocumentLang(getLang());
  if (!location.hash) {
    location.replace(location.pathname + location.search + "#/tasks");
  }
  renderHeader();
  loadState(true).catch(() => { /* 首屏失败交给页面自己显示 */ });
  loadDoctor(false);
  window.addEventListener("hashchange", () => route());
  window.addEventListener("bookflow:lang-changed", onLangChanged);
  window.addEventListener("error", (ev) => {
    if (ev && ev.message) toast(t("脚本错误：{msg}", { msg: ev.message }), "error", 7000);
  });
  window.addEventListener("unhandledrejection", (ev) => {
    const reason = ev && ev.reason ? (ev.reason.message || ev.reason) : t("未知");
    toast(t("操作失败：{msg}", { msg: String(reason) }), "error", 7000);
  });
  route();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}
