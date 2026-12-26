// 校对页（#/task/:id/proofread）—— 本工具最核心的界面。
// 契约见 webui/API.md 第 4 节：groups[] / unlocated[] / diff[] 全部按后端给的渲染，
// 前端不自己重算差异。设计规范见 docs/UI-DESIGN.md 第 5 节。
import { el, clear, fmt, toast, errorBar, emptyState, confirmDialog,
         progressBar, skeleton } from "./ui.js";
import { t, bi } from "./i18n.js";
import { getDecisions, postDecisions, applyPreview, applyRun,
         acquireLease, releaseLease, rerunStage, describeError } from "./api.js";
import { matchKey } from "./keys.js";
import {
  stripRolePrefixes, cleanActorName, parseLegacyActor, actorStringOf,
  holdsLease, formatActorBtnLabel, getActiveProfile, loadActorStore,
  saveActorStore, loadLeaseToken, saveLeaseToken, onlyLabel, taskHash
} from "./proofread/actors.js";
import {
  renderEvidence as renderEvidenceView,
  resolveEvidenceView,
  normalizeGridPrefs, gridStyleOf, activeGridPresetId,
  remapGridPage, loadGridPrefs, saveGridPrefs
} from "./proofread/evidence.js";
import { renderDecide as renderDecideView } from "./proofread/decide.js";
import { hasCandidateB } from "./proofread/diff.js";
import {
  openActorModal, openFastAcceptModal, openRuleModal, showPreviewModal
} from "./proofread/modals.js";

// 导出纯函数，供 tests/test_webui_js.py 与 main.js / progress.js / output.js 直接复用
export function pruneSubmittedLocal(localMap, sentList) {
  if (!localMap || typeof localMap.get !== "function" || !Array.isArray(sentList)) return 0;
  let removed = 0;
  for (let i = 0; i < sentList.length; i++) {
    const sent = sentList[i];
    if (!sent || !sent.key) continue;
    const cur = localMap.get(sent.key);
    if (!cur) continue;
    const sentRepl = sent.replacement === undefined ? null : sent.replacement;
    const curRepl = cur.replacement === undefined ? null : cur.replacement;
    if (cur.verdict === sent.verdict && curRepl === sentRepl) {
      localMap.delete(sent.key);
      removed++;
    }
  }
  return removed;
}

export {
  stripRolePrefixes,
  cleanActorName,
  parseLegacyActor,
  actorStringOf,
  holdsLease,
  onlyLabel,
  taskHash,
  resolveEvidenceView,
  normalizeGridPrefs,
  gridStyleOf,
  activeGridPresetId,
  remapGridPage,
  loadGridPrefs,
  saveGridPrefs
};

export function mount(ctx) {
  const taskId = ctx.params.id;
  const task = ctx.findRun(taskId);
  const title = (task && task.title) || taskId;

  let data = null;
  let allFlat = [];           // 全部加载的条目（按 only）
  let flat = [];              // 当前视图筛选后可见的条目
  let index = 0;              // 当前条目下标
  let currentGroup = "全部";   // 当前分组
  let initialGroup = ctx.query?.group;
  let preview = "";
  let only = "eyes";          // eyes | noise | all
  let viewFilter = "all";     // all | pending | agent | l3
  let zoom = 1;               // 1 / 1.5 / 2 / 3
  let mode = "crop";          // crop | page
  let viewMode = "single";    // single | grid
  let gridPage = 0;
  let gridPrefs = loadGridPrefs();
  let filterText = "";
  let actorStore = loadActorStore();
  let activeProfile = getActiveProfile(actorStore);
  let actor = actorStringOf(activeProfile);
  let leaseToken = loadLeaseToken(taskId);
  const alive = () => ctx.alive();
  let es = null;
  let loadSeq = 0;            // 递增请求序号：防止慢返回覆盖较新的分类切换
  let advanceTimer = null;    // judge() 200ms 自动跳条定时器，需在手动导航/连按/切换时取消

  const local = new Map();    // key -> {verdict, replacement}
  const byKey = new Map();    // 当前 allFlat 的 key -> item 索引（避免 O(N*M) 查找）
  const knownWasPending = new Map(); // 跨分类记住已见条目的后端待判态，防切分类时进度倒退
  const groupDone = new Set(); // 整组已采纳的组名
  // 拉取这份清单时磁盘上的 revision。提交时原样带回，后端据此判断
  // 「我看到的清单是不是已经过期」。换 only/刷新都会重设它。
  let baseRevision = 0;

  function cancelAdvance() {
    if (advanceTimer !== null) {
      clearTimeout(advanceTimer);
      advanceTimer = null;
    }
  }

  // ---------- 骨架 ----------
  const root = el("div", { class: "view view-proofread" });

  const barName = el("div", { class: "pr-bar-name", text: title, title: title });
  const barSub = el("div", { class: "pr-bar-sub", text: taskId });
  const progDone = el("b", { text: "0" });
  const progTotal = el("span", { text: "0" });
  const progFill = progressBar(0);
  const progSub = el("span", { class: "faint", text: "" });
  const progMeta = el("div", { class: "pr-progress-meta" },
    el("span", null, bi("已校对 ", "Reviewed "), progDone, el("span", { class: "faint", text: " / " }), progTotal, bi(" 条", "")),
    progSub
  );
  const pendingBadge = el("span", { class: "badge badge-neutral", text: t("{n} 条待提交", { n: 0 }) });
  const actorBtn = el("button", {
    class: "btn btn-sm", type: "button", title: t("选择、新建或修改当前校对者"),
    onclick: () => openActorModal(subCtx)
  }, formatActorBtnLabel(activeProfile));
  const leaseBtn = el("button", {
    class: "btn btn-sm", type: "button", onclick: () => toggleLease()
  }, t("锁定编辑"));
  const ruleBtn = el("button", {
    class: "btn btn-sm", type: "button", onclick: () => openRuleModal(subCtx)
  }, t("批量规则"));
  const fastBtn = el("button", {
    class: "btn btn-sm", type: "button", title: t("按词频高置信度批量预填"),
    onclick: () => openFastAcceptModal(subCtx)
  }, t("高置信快采"));
  const submitBtn = el("button", {
    class: "btn btn-primary", type: "button", onclick: () => doSubmit()
  }, t("提交校对"));

  const onlySeg = el("div", { class: "segmented" });
  function wireOnlySeg() {
    clear(onlySeg);
    const counts = (data && data.kind_counts) || null;
    [["eyes", "字形差异"], ["noise", "标点空白"], ["all", "全部"]].forEach(([v, label]) => {
      const text = counts ? (t(label) + " (" + fmt.num(Number(counts[v] || 0)) + ")") : t(label);
      onlySeg.appendChild(el("button", {
        type: "button", class: only === v ? "active" : "",
        onclick: () => {
          if (only === v) return;
          cancelAdvance();
          only = v;
          index = 0;
          currentGroup = "全部";
          wireOnlySeg();
          clear(stage);
          stage.appendChild(skeleton(5));
          loadDecisions().catch((err) => toast(describeError(err), "error", 9000));
        }
      }, text));
    });
  }
  wireOnlySeg();

  const outputNotesLink = task && task.has_epub ? el("a", { class: "btn btn-sm btn-ghost",
    href: taskHash(taskId, "output") + "?focus=notes" }, t("成品/脚注")) : null;
  const backProgLink = el("a", { class: "btn", href: taskHash(taskId) }, t("返回进度"));

  const topBar = el("div", { class: "pr-bar" },
    el("div", { class: "pr-bar-title" }, barName, barSub),
    el("div", { class: "pr-progress" }, progMeta, progFill),
    onlySeg,
    el("div", { class: "pr-bar-actions" },
      actorBtn,
      leaseBtn,
      fastBtn,
      ruleBtn,
      pendingBadge,
      submitBtn,
      outputNotesLink,
      backProgLink
    )
  );

  const banner = el("div", { class: "pr-banner", hidden: true });

  // ---------- 三栏容器 ----------
  const groupsPane = el("div", { class: "pr-pane" });
  const evidencePane = el("div", { class: "pr-pane pr-pane-evidence" });
  const decidePane = el("div", { class: "pr-pane pr-pane-decide" });
  const emptyWrap = el("div", { class: "pr-emptywrap" });
  const body = el("div", { class: "pr-body" }, groupsPane, evidencePane, decidePane);

  // 空态与三栏切换必须可逆：过去 clear(body) 把三栏卸载后从不重新挂回，
  // 切到 0 条的「标点空白」再切回「字形差异」时所有条目会永远不可见。
  function showBodyPanes() {
    if (groupsPane.parentNode !== body || emptyWrap.parentNode === body) {
      clear(body);
      body.appendChild(groupsPane);
      body.appendChild(evidencePane);
      body.appendChild(decidePane);
    }
  }
  function showBodyEmpty(card) {
    clear(emptyWrap);
    emptyWrap.appendChild(card);
    clear(body);
    body.appendChild(emptyWrap);
  }

  root.appendChild(topBar);
  root.appendChild(banner);
  root.appendChild(body);

  // ---------- 左栏：分组 ----------
  const stagePills = el("div", { class: "pr-stage-pills" });
  const filterInput = el("input", {
    class: "input input-sm", type: "search", placeholder: t("过滤分组…"),
    oninput: (ev) => { filterText = ev.target.value; renderGroups(); }
  });
  const groupsList = el("div", { class: "pr-groups" });
  groupsPane.appendChild(stagePills);
  groupsPane.appendChild(el("div", { class: "pr-filter" }, filterInput));
  groupsPane.appendChild(groupsList);

  // ---------- 中栏：证据 ----------
  const evMeta = el("span", { class: "pr-evidence-meta", text: "—" });
  const viewModeSeg = el("div", { class: "segmented" });
  const modeSeg = el("div", { class: "segmented" });
  const zoomSeg = el("div", { class: "segmented" });
  const gridSizeCtrl = el("div", { class: "pr-grid-ctrl", hidden: true });
  const evidenceBar = el("div", { class: "pr-evidence-bar" },
    evMeta,
    el("span", { class: "spacer" }),
    viewModeSeg,
    modeSeg,
    zoomSeg,
    gridSizeCtrl
  );
  const stage = el("div", { class: "pr-stage mode-crop" });
  evidencePane.appendChild(evidenceBar);
  evidencePane.appendChild(stage);

  // ---------- 右栏：判定 ----------
  const decideHost = el("div", { class: "pr-decide" });
  decidePane.appendChild(decideHost);

  // ================= 状态查询与分组渲染 =================

  function current() {
    return flat[index] || null;
  }

  // 这一条在后端到底判过没有（"?" + status=pending 表示没判过）
  function itemWasJudged(item) {
    if (!item) return false;
    const v = item.verdict || "?";
    if (v !== "?") return true;
    return !!(item.status && item.status !== "pending");
  }

  function verdictOf(item) {
    if (!item) return "";
    // "?" 是「明确跳过」，算已处理；但后端把没判过的也写成 "?"（pending），
    // 两者靠 status 区分：status 仍是 pending 且 verdict 是 "?" 就是**没判过**。
    const raw = local.has(item.key) ? (local.get(item.key).verdict || "")
                                    : (item.verdict || "");
    if (raw !== "?") return raw;
    if (local.has(item.key)) return "?";
    return (item.status && item.status !== "pending") ? "?" : "";
  }

  function localCount() {
    let n = 0;
    local.forEach((v) => { if (v && v.verdict) n++; });
    return n;
  }

  function matchesViewFilter(it) {
    if (!it) return false;
    if (viewFilter === "pending") return !itemWasJudged(it);
    if (viewFilter === "agent") {
      const b = String(it.by || "").toLowerCase();
      return b.startsWith("agent:") || b.startsWith("agent/");
    }
    if (viewFilter === "l3") return it.level === "L3" || !!it.conflict_locked;
    return true;
  }

  function rebuildFilteredFlat() {
    const prevKey = (flat[index] && flat[index].key) || "";
    flat = allFlat.filter(matchesViewFilter);
    if (prevKey) {
      const kIdx = flat.findIndex((x) => x.key === prevKey);
      index = kIdx >= 0 ? kIdx : 0;
    } else if (index >= flat.length) {
      index = 0;
    }
  }

  function wireStagePills() {
    clear(stagePills);
    const counts = {
      all: allFlat.length,
      pending: allFlat.filter((x) => !itemWasJudged(x)).length,
      agent: allFlat.filter((x) => {
        const b = String(x.by || "").toLowerCase();
        return b.startsWith("agent:") || b.startsWith("agent/");
      }).length,
      l3: allFlat.filter((x) => x.level === "L3" || !!x.conflict_locked).length,
    };
    [["all", "全部"], ["pending", "待定"], ["agent", "AI 已核"], ["l3", "需人工复核"]].forEach(([v, lbl]) => {
      stagePills.appendChild(el("button", {
        type: "button",
        class: "pr-pill" + (viewFilter === v ? " active" : ""),
        onclick: () => {
          if (viewFilter === v) return;
          cancelAdvance();
          viewFilter = v;
          currentGroup = "全部";
          rebuildFilteredFlat();
          wireStagePills();
          renderAll();
        }
      }, t(lbl) + " " + fmt.num(counts[v] || 0)));
    });
  }

  // 锁归属判定的纯函数在模块级（holdsLease），这里只补上「当前页面」的上下文。
  function iHoldLease() {
    return holdsLease((data && data.lease) || {}, leaseToken, actor);
  }

  function isLockedByOther() {
    const ls = (data && data.lease) || {};
    if (!ls.active) return false;
    // 没有 token 的页面（换浏览器、清了 sessionStorage）一律算「别人在锁」：
    // 它确实改不了，硬说能提交只会在提交时吃一次 409。
    if (!leaseToken) return true;
    return !iHoldLease();
  }

  function totalDoneWithLocal() {
    const total = Number((data && data.total) || allFlat.length || 0);
    const pendingAll = Number((data && data.pending) || 0);
    let done = Math.max(0, total - pendingAll);
    // 本地未提交的判定要即时反映到进度上，否则每判一条都要等提交才动；
    // 跨分类切换（如 eyes -> noise）时从 knownWasPending 读取原后端状态，防顶部已校对数倒退。
    local.forEach((v, key) => {
      const it = byKey.get(key);
      let wasPending;
      if (it) wasPending = !itemWasJudged(it);
      else if (knownWasPending.has(key)) wasPending = knownWasPending.get(key);
      else return;
      const nowJudged = !!(v && v.verdict);
      if (wasPending && nowJudged) done++;
      else if (!wasPending && !nowJudged) done--;
    });
    return { total: total, done: Math.max(0, Math.min(total, done)) };
  }

  // ---- 顶栏进度 ----
  // 进度必须按**全书**算（后端给 total / pending），不能按当前加载的子集算：
  // 默认只拉 eyes 分类的 999 条，可全书有 2380 条待校对，
  // 按子集算就会显示「已校对 999 / 999 条」——看着全做完了，其实一件没做。
  function refreshProgress() {
    const prog = totalDoneWithLocal();
    const total = prog.total;
    const done = prog.done;
    progDone.textContent = fmt.num(done);
    progTotal.textContent = fmt.num(total);
    const pct = total ? (100 * done / total) : 0;
    const fill = progFill.querySelector(".progress-fill");
    if (fill) fill.style.width = pct + "%";
    const n = localCount();
    pendingBadge.textContent = n > 0 ? t("{n} 条待提交", { n: fmt.num(n) }) : t("无待提交");
    pendingBadge.className = "badge " + (n > 0 ? "badge-warn" : "badge-neutral");
    const lockedOther = isLockedByOther();
    submitBtn.disabled = lockedOther || !data || data.missing;
    submitBtn.textContent = n ? t("提交校对") : t("写回预览");
    submitBtn.title = lockedOther ? t("校对清单当前正由他人或 AI 锁定，请等待对方结束或点击「接管编辑」") : "";
    const ls = (data && data.lease) || {};
    if (ls.active && iHoldLease()) {
      leaseBtn.textContent = t("解除锁定");
      leaseBtn.className = "btn btn-sm btn-warn";
    } else if (ls.active) {
      leaseBtn.textContent = t("接管编辑");
      leaseBtn.className = "btn btn-sm";
    } else {
      leaseBtn.textContent = t("锁定编辑");
      leaseBtn.className = "btn btn-sm";
    }
    const pend = Math.max(0, total - done);
    if (!total) progSub.textContent = t("还没有校对清单");
    else if (pend > 0) progSub.textContent = t("待校对 {n} 条", { n: fmt.num(pend) });
    else progSub.textContent = t("全书已校对完");
  }

  // ---- 左栏分组 ----
  function groupNames() {
    const counts = new Map();
    let unlocCount = 0;
    for (let i = 0; i < flat.length; i++) {
      const it = flat[i];
      if (!it) continue;
      if (it.unlocated || it.group === "未定位") {
        unlocCount++;
        continue;
      }
      const g = it.group || "";
      if (!g) continue;
      counts.set(g, (counts.get(g) || 0) + 1);
    }
    const names = [];
    counts.forEach((cnt, g) => names.push({ name: g, count: cnt, unlocated: false }));
    names.sort((a, b) => b.count - a.count);
    if (unlocCount > 0) names.unshift({ name: "未定位", count: unlocCount, unlocated: true });
    return names;
  }

  function renderGroups() {
    clear(groupsList);
    wireStagePills();
    const names = groupNames();
    const totalAll = flat.length;
    const needle = filterText.trim().toLowerCase();

    groupsList.appendChild(el("div", { class: "pr-group-head", text: t("分组") }));

    const mkItem = (name, count, unlocated) => {
      const displayName = name === "全部" ? t("全部") : (name === "未定位" ? t("未定位") : name);
      if (needle && name.toLowerCase().indexOf(needle) < 0 && displayName.toLowerCase().indexOf(needle) < 0) return;
      const isActive = currentGroup === name;
      const btn = el("button", {
        type: "button",
        class: "pr-group" + (isActive ? " active" : "") + (unlocated ? " is-unlocated" : ""),
        onclick: () => selectGroup(name)
      },
        el("span", { class: "pr-group-label", text: displayName, title: displayName }),
        el("span", { class: "pr-group-count", text: fmt.num(count) })
      );
      groupsList.appendChild(btn);
    };

    const topTotal = viewFilter === "all" ? Number((data && data.total) || totalAll) : totalAll;
    mkItem("全部", topTotal, false);
    names.forEach((g) => mkItem(g.name, g.count, g.unlocated));

    if (currentGroup === "未定位") {
      groupsList.appendChild(el("div", { class: "pr-unloc-note" },
        el("span", { text: "⚠" }),
        el("span", { text: t("这些建议在原页找不到对应行，必须人工核对并补真实坐标，不能直接采纳。") })
      ));
    }
  }

  function groupItems() {
    if (currentGroup === "全部") return flat;
    return flat.filter((it) => (it.group || "") === currentGroup);
  }

  function groupDoneCount() {
    if (currentGroup === "全部") {
      return totalDoneWithLocal().done;
    }
    return groupItems().filter((it) => verdictOf(it)).length;
  }

  // 共享给子模块（evidence.js / decide.js / modals.js）的显式上下文
  const subCtx = {
    taskId: taskId,
    totalPages: Number(task && task.pages) || 0,
    selectGroup,
    previewPage,
    stage: stage,
    evMeta: evMeta,
    viewModeSeg: viewModeSeg,
    modeSeg: modeSeg,
    zoomSeg: zoomSeg,
    gridSizeCtrl: gridSizeCtrl,
    decideHost: decideHost,
    local: local,
    getGridPrefs: () => gridPrefs,
    setGridPrefsLocal: (next) => { gridPrefs = normalizeGridPrefs(next); },
    setGridPrefs: (next) => { gridPrefs = saveGridPrefs(next); },
    alive: alive,
    getData: () => data,
    getFlat: () => flat,
    setIndex: (v) => { index = v; },
    getCurrentGroup: () => currentGroup,
    getOnly: () => only,
    getViewMode: () => viewMode,
    setViewMode: (v) => { viewMode = v; },
    getMode: () => mode,
    setMode: (v) => { mode = v; },
    getZoom: () => zoom,
    setZoom: (v) => { zoom = v; },
    getGridPage: () => gridPage,
    setGridPage: (v) => { gridPage = v; },
    getBaseRevision: () => baseRevision,
    setBaseRevision: (v) => { baseRevision = v; },
    getLeaseToken: () => leaseToken,
    getActor: () => actor,
    getActorStore: () => actorStore,
    syncActiveActor: syncActiveActor,
    current: current,
    verdictOf: verdictOf,
    groupItems: groupItems,
    groupDoneCount: groupDoneCount,
    refreshProgress: refreshProgress,
    refreshDecide: () => renderDecideView(subCtx),
    renderAll: renderAll,
    move: move,
    judge: judge,
    adoptWholeGroup: adoptWholeGroup,
    loadDecisions: loadDecisions,
    refreshThenPreview: refreshThenPreview,
    doApply: doApply,
  };

  function previewPage(pageName) {
    preview = pageName;
    viewMode = "single";
    renderEvidence();
  }

  function renderEvidence() {
    // 预览页只供证据栏使用，保留建议的原始页码。
    renderEvidenceView(preview ? { ...subCtx,
      current: () => ({ ...current(), page: preview, y0: null })
    } : subCtx);
  }

  function selectGroup(name) {
    cancelAdvance();
    if (name === "未定位" && !flat.some(it => it.unlocated)) {
      viewFilter = "all";
      rebuildFilteredFlat();
    }
    if (!name.toLowerCase().includes(filterText.trim().toLowerCase())) {
      filterInput.value = filterText = "";
    }
    currentGroup = name;
    gridPage = 0;
    index = name === "全部" ? 0 : flat.findIndex(it => it.group === name);
    renderAll();
  }

  function renderAll() {
    renderGroups();
    preview = "";
    if (!current()?.unlocated) renderEvidence();
    renderDecideView(subCtx);
    refreshProgress();
  }

  // ================= 交互 =================

  function move(delta) {
    cancelAdvance();
    if (!flat.length) return;
    // buildFlat 将未定位项连续放在清单开头。
    const length = currentGroup === "未定位" ? groupItems().length : flat.length;
    index = (index + delta + length) % length;
    // 跟随分组：切到哪条就把分组同步过去，否则会出现
    // 「分组显示已→己，实际编辑的却是别的组的条目」
    const it = flat[index];
    if (it && it.group && currentGroup !== "全部" && currentGroup !== "未定位") {
      currentGroup = it.group;
    }
    renderAll();
  }

  function judge(verdict, replacement) {
    // 若上一条仍处于 200ms 闪绿待跳转窗口，先兑现跳转再判当前新条，避免连按覆盖前一条并丢掉本条。
    if (advanceTimer !== null) {
      cancelAdvance();
      move(1);
    }
    // 定位不可靠的条目只允许「自行输入」：键盘快捷键和按钮走同一个闸门，
    // 否则先禁按钮、再用快捷键 A 仍然能把它标成「采用 A」。
    const it = current();
    if (it && it.need_line_confirm && (verdict === "A" || verdict === "B")) {
      toast(t("这一条定位不可靠，请用「自行输入」提交整行"), "warn");
      return;
    }
    const item = current();
    if (!item) return;
    if (item.unlocated) {
      toast(t("请先在右侧选择原文行并绑定坐标"), "warn");
      return;
    }
    if (verdict === "B" && !hasCandidateB(item)) {
      toast(t("这一条没有 B 候选，请采用 A 保留原文或用「自行输入」修改"), "warn");
      return;
    }
    local.set(item.key, {
      verdict: verdict,
      replacement: verdict === "C" ? String(replacement || "") : null
    });
    refreshProgress();
    // 200ms 反馈后跳下一条
    const target = decideHost.querySelector(
      verdict === "A" ? ".pr-btn-a" : verdict === "B" ? ".pr-btn-b"
      : verdict === "?" ? ".pr-btn-s" : ".pr-btn-c");
    if (target) {
      target.classList.add("flash");
      advanceTimer = setTimeout(() => {
        advanceTimer = null;
        if (!alive()) return;
        target.classList.remove("flash");
        move(1);
      }, 200);
    } else {
      move(1);
    }
  }

  function adoptWholeGroup(verdict) {
    const v = verdict === "A" ? "A" : "B";
    const items = groupItems().filter((it) =>
      !it.need_line_confirm && !it.unlocated && !it.conflict_locked
      && (v !== "B" || hasCandidateB(it)));
    if (!items.length) {
      toast(t("本组没有可批量标记的条目（需整行确认、未定位、已锁定或无 B 候选条目已跳过）"), "warn");
      return;
    }
    const label = v === "A" ? t("采用 A（保留原文）") : t("采用 B");
    const grpLabel = currentGroup === "全部" ? t("全部") : currentGroup;
    confirmDialog({
      title: v === "A" ? t("整组采用 A（保留原文）") : t("整组采用 B"),
      message: t("把「{group}」中可批量处理的 {n} 条标为{label}。这是批量操作，之后仍可在提交前逐条改判。", {
        group: grpLabel, n: fmt.num(items.length), label
      }),
      confirmText: v === "A" ? t("整组采用 A") : t("整组采用 B")
    }).then((ok) => {
      if (!ok || !alive()) return;
      let n = 0;
      items.forEach((it) => {
        const cur = local.get(it.key);
        if (!cur || cur.verdict !== v || cur.replacement !== null) {
          local.set(it.key, { verdict: v, replacement: null });
          n++;
        }
      });
      groupDone.add(currentGroup);
      toast(t("已标记 {n} 条为{label}", { n, label }), "success");
      renderAll();
    });
  }

  // ================= 身份、租约与提交 =================

  function syncActiveActor(nextStore) {
    actorStore = saveActorStore(nextStore);
    activeProfile = getActiveProfile(actorStore);
    actor = actorStringOf(activeProfile);
    actorBtn.textContent = formatActorBtnLabel(activeProfile);
    showBanner();
    refreshProgress();
  }

  function toggleLease(forceTakeover) {
    const ls = (data && data.lease) || {};
    // 释放只在「这条锁确实是我上的」时走：判据是 token，不是署名（见 holdsLease）。
    if (ls.active && iHoldLease() && !forceTakeover) {
      releaseLease(taskId, leaseToken).then(() => {
        leaseToken = "";
        saveLeaseToken(taskId, "");
        toast(t("已解除编辑锁定"), "success");
        return loadDecisions();
      }).catch((err) => {
        leaseToken = "";
        saveLeaseToken(taskId, "");
        toast(describeError(err), "error", 9000);
        return loadDecisions();
      });
      return;
    }
    const doAcquire = (force) => {
      acquireLease(taskId, {
        owner: actor, role: activeProfile.kind === "agent" ? "agent" : "human", ttl_minutes: 60,
        base_revision: baseRevision, force: !!force
      }).then((res) => {
        if (res && res.token) {
          leaseToken = res.token;
          saveLeaseToken(taskId, leaseToken);
        }
        toast(force ? t("已接管编辑权") : t("已锁定编辑权（有效期 60 分钟）"), "success");
        return loadDecisions();
      }).catch((err) => {
        toast(describeError(err), "error", 9000);
        return loadDecisions();
      });
    };
    if (ls.active && !forceTakeover) {
      const expStr = ls.expires ? String(ls.expires).replace("T", " ").slice(0, 16) : "—";
      confirmDialog({
        title: t("接管编辑权"),
        message: t("当前编辑权由「{owner}」锁定至 {exp}。接管后，对方未提交的修改将被拦截，无法覆盖你的进度。", {
          owner: ls.owner || "—", exp: expStr
        }),
        confirmText: t("接管编辑")
      }).then((ok) => { if (ok && alive()) doAcquire(true); });
      return;
    }
    doAcquire(!!forceTakeover);
  }

  function doSubmit() {
    cancelAdvance();
    if (isLockedByOther()) {
      toast(t("校对清单当前正由他人或 AI 锁定，请等待对方结束或点击「接管编辑」"), "warn", 7000);
      return;
    }
    const updates = [];
    local.forEach((v, key) => {
      if (v && v.verdict) {
        const u = { key: key, verdict: v.verdict };
        if (v.verdict === "C") u.replacement = v.replacement;
        updates.push(u);
      }
    });
    if (!updates.length) {
      return refreshThenPreview().catch((err) => toast(describeError(err), "error", 9000));
    }

    const btn = submitBtn;
    btn.disabled = true;
    btn.textContent = t("提交中…");
    postDecisions(taskId, updates, baseRevision, { leaseToken: leaseToken, actor: actor }).then((res) => {
      const changed = (res && res.changed) || 0;
      const skipped = (res && res.skipped) || 0;
      const errs = (res && res.errors) || [];
      if (errs.length) {
        toast(t("有 {n} 条未能保存：{msg}", { n: errs.length, msg: String(errs[0]) }), "error", 9000);
      }
      if (res && res.revision !== undefined) baseRevision = Number(res.revision) || 0;
      let msg = t("已提交 {changed} 条（跳过 {skipped} 条）", { changed, skipped });
      if (res && Array.isArray(res.escalated_l3) && res.escalated_l3.length) {
        msg += t(" · {n} 条因多次修改已转交人工复核", { n: res.escalated_l3.length });
      }
      toast(msg, "success");
      if (res && Array.isArray(res.stop_hints) && res.stop_hints.length) {
        toast(res.stop_hints[0], "warn", 9000);
      }
      pruneSubmittedLocal(local, updates);
      if (localCount() > 0) {
        refreshProgress();
        return loadDecisions().then(() => {
          if (alive()) toast(t("提交期间新增了 {n} 条判定，已保留在待提交队列中", { n: localCount() }), "info", 6000);
        });
      }
      return refreshThenPreview();
    }).catch((err) => {
      const st = err && err.status;
      if (st === 409) {
        const msg = String((err && err.message) || "");
        const isLease = msg.indexOf("锁") >= 0 || msg.indexOf("租约") >= 0 || msg.indexOf("持有") >= 0;
        if (isLease) {
          leaseToken = "";
          saveLeaseToken(taskId, "");
          toast(t("提交失败：{msg}（你刚才选好的内容还保留着，等对方释放或点击「接管编辑」后可重试）", { msg }), "error", 14000);
        } else {
          toast(t("校对清单刚被其他人或 AI 更新过，这一批尚未提交。你刚才选好的内容还保留在页面上，已刷新为最新清单，核对后可重新提交。"), "error", 14000);
        }
        return loadDecisions().then(() => { showBanner(); });
      }
      toast(describeError(err), "error", 9000);
    }).then(() => {
      if (!alive()) return;
      btn.disabled = false;
      btn.textContent = t("提交校对");
      refreshProgress();
    });
  }

  // 提交后：重新拉校对清单 + 干跑预览，让人看到「这次真的会改多少」
  function refreshThenPreview() {
    return loadDecisions().then(() => {
      if (!alive()) return;
      return applyPreview(taskId);
    }).then((plan) => {
      if (!alive() || !plan) return;
      showPreviewModal(subCtx, plan);
    });
  }

  let applying = false;
  function doApply() {
    if (applying) return;
    applying = true;
    applyRun(taskId, undefined, { leaseToken: leaseToken }).then((res) => {
      const jobId = (res && res.job_id) || "";
      toast(t("已开始写回并重建成品，正在跳转到处理进度查看日志"), "success");
      ctx.navigate(taskHash(taskId) + (jobId ? "?job=" + encodeURIComponent(jobId) : ""));
    }).catch((err) => {
      toast(describeError(err), "error", 9000);
    }).finally(() => {
      applying = false;
    });
  }

  // ================= 数据 =================

  function buildFlat(doc) {
    const out = [];
    // 未定位条目也进 flat[]，否则「下一条」走到组尾就断开了；
    // 标记 unlocated=true，由 renderDecide 特殊处理（不给判定按钮）
    const unloc = (doc && doc.unlocated) || [];
    for (let i = 0; i < unloc.length; i++) {
      const it = unloc[i];
      if (!it) continue;
      it.group = "未定位";
      it.unlocated = true;
      out.push(it);
    }
    const groups = (doc && doc.groups) || [];
    for (let i = 0; i < groups.length; i++) {
      const g = groups[i] || {};
      const items = g.items || [];
      for (let j = 0; j < items.length; j++) {
        const it = items[j];
        if (!it) continue;
        it.group = g.group || "";
        out.push(it);
      }
    }
    return out;
  }

  function showBanner() {
    clear(banner);
    const rows = [];
    const ls = (data && data.lease) || {};
    if (ls.active) {
      const expStr = ls.expires ? String(ls.expires).replace("T", " ").slice(0, 16) : "—";
      const roleLabel = ls.role === "agent" ? t("AI 助手") : (ls.role === "human" ? t("人工") : (ls.role || t("其他")));
      if (isLockedByOther()) {
        const takeBtn = el("button", { class: "btn btn-sm", type: "button",
          onclick: () => toggleLease(false) }, t("接管编辑"));
        rows.push(el("div", { class: "pr-banner-row pr-banner-warn" },
          el("span", { text: "🔒" }),
          el("span", null, t("当前正由 {owner}（{role}）锁定处理（有效期至 {exp}），暂不能提交。", {
            owner: ls.owner || "—", role: roleLabel, exp: expStr
          })),
          takeBtn
        ));
      } else {
        const relBtn = el("button", { class: "btn btn-sm", type: "button",
          onclick: () => toggleLease(false) }, t("解除锁定"));
        const renamed = ls.owner && ls.owner !== actor;
        rows.push(el("div", { class: "pr-banner-row pr-banner-info" },
          el("span", { text: "🔓" }),
          el("span", null, t("你已锁定编辑权（{owner}），有效期至 {exp}。", {
            owner: ls.owner || actor, exp: expStr
          }) + (renamed ? t("锁登记在旧署名下，提交会记到它名下；要改归属请先解除锁定再重新锁定。") : "")),
          relBtn
        ));
      }
    } else if (ls.expired) {
      const expStr = ls.expires ? String(ls.expires).replace("T", " ").slice(0, 16) : "—";
      rows.push(el("div", { class: "pr-banner-row pr-banner-info" },
        el("span", { text: "⏱" }),
        el("span", null, t("上一位编辑者 {owner} 的锁定已于 {exp} 过期，现在可以正常提交。", {
          owner: ls.owner || "—", exp: expStr
        }))
      ));
    }
    const unloc = (data && data.unlocated) || [];
    if (unloc.length) {
      rows.push(el("div", { class: "pr-banner-row pr-banner-warn" },
        el("span", { text: "⚠" }),
        el("span", null, t("{n} 条建议在原页找不到对应行（未定位），必须人工补真实坐标才能采纳。", { n: fmt.num(unloc.length) })),
        el("button", { class: "btn btn-sm", type: "button",
          onclick: () => selectGroup("未定位") }, t("立即去定位"))));
    }
    if (!rows.length) { banner.hidden = true; return; }
    banner.hidden = false;
    rows.forEach((r) => banner.appendChild(r));
  }

  function loadDecisions() {
    cancelAdvance();
    const reqOnly = only;
    const seq = ++loadSeq;
    return getDecisions(taskId, reqOnly).then((doc) => {
      if (!alive() || seq !== loadSeq) return;
      data = doc || {};
      baseRevision = Number((data && data.revision) || 0);
      allFlat = buildFlat(data);
      byKey.clear();
      for (let i = 0; i < allFlat.length; i++) {
        const it = allFlat[i];
        if (!it || !it.key) continue;
        byKey.set(it.key, it);
        knownWasPending.set(it.key, !itemWasJudged(it));
      }
      rebuildFilteredFlat();
      const requestedGroup = initialGroup;
      initialGroup = null;
      if (currentGroup === "未定位") {
        const unlocCount = flat.filter((it) => it.unlocated).length;
        if (unlocCount > 0) index = Math.max(0, Math.min(index, unlocCount - 1));
        else { currentGroup = "全部"; index = 0; }
      } else {
        currentGroup = "全部";
        if (index < 0 || index >= flat.length) index = 0;
      }
      wireOnlySeg();
      if (!allFlat.length) {
        showBanner();
        refreshProgress();
        const isMissing = !!(data && (data.missing || !data.total));
        const counts = (data && data.kind_counts) || {};
        const lbl = onlyLabel(reqOnly);
        const genBtn = el("button", {
          class: "btn btn-primary", type: "button",
          onclick: async (ev) => {
            const b = ev.currentTarget;
            b.disabled = true;
            b.textContent = t("生成中…");
            try {
              const res = await rerunStage(taskId, "decisions", { params: { from_: "all", merge: true } });
              const jid = res && res.job_id ? String(res.job_id) : "";
              toast(t("已开始生成校对清单，正在跳转到进度日志"), "success");
              ctx.navigate(taskHash(taskId) + (jid ? "?job=" + encodeURIComponent(jid) : ""));
            } catch (err) {
              b.disabled = false;
              b.textContent = t("生成校对清单 (audit/fix)");
              toast(t("生成失败：{msg}", { msg: describeError(err) }), "error", 9000);
            }
          }
        }, t("生成校对清单 (audit/fix)"));
        const switchTo = (targetOnly) => {
          only = targetOnly;
          index = 0;
          currentGroup = "全部";
          wireOnlySeg();
          loadDecisions().catch((err) => toast(describeError(err), "error", 9000));
        };
        showBodyEmpty(
          emptyState(
            isMissing ? t("这本书还没有校对清单") : t("「{label}」分类下没有条目", { label: lbl }),
            isMissing
              ? t("纯扫描书没有 PDF 文字层，无需跑「核对」；点击下方按钮即可汇总形近字审核（audit）、修复候选（fix）与质检异常生成校对清单。")
              : t("当前「{label}」分类下没有条目（共 {n} 条其他校对项），可切换回有数据的分类查看或重新汇总校对清单。", {
                  label: lbl, n: fmt.num(Number(data.total || 0))
                }),
            el("div", { class: "pr-empty-actions" },
              !isMissing && reqOnly !== "eyes" && Number(counts.eyes || 0) > 0
                ? el("button", {
                    class: "btn btn-primary", type: "button",
                    onclick: () => switchTo("eyes")
                  }, t("切回字形差异 ({n})", { n: fmt.num(Number(counts.eyes || 0)) }))
                : null,
              !isMissing && reqOnly !== "all"
                ? el("button", {
                    class: "btn", type: "button",
                    onclick: () => switchTo("all")
                  }, t("查看全部 ({n})", { n: fmt.num(Number(counts.all || data.total || 0)) }))
                : null,
              genBtn,
              el("a", { class: "btn btn-ghost", href: taskHash(taskId) }, t("回到处理进度"))
            )
          )
        );
        return;
      }
      showBodyPanes();
      if (requestedGroup && groupNames().some(g => g.name === requestedGroup)) {
        selectGroup(requestedGroup);
      } else {
        renderAll();
      }
      showBanner();
    });
  }

  // ================= 键盘 =================

  // 键盘绑定不写死在这里：哪颗键干什么由 keys.js 决定（用户可在「设置」里改），
  // 这里只把「动作 id」翻译成具体行为。
  function onKey(ev) {
    if (!alive()) return;
    const t = ev.target;
    const tag = t && t.tagName ? t.tagName.toLowerCase() : "";
    if (tag === "input" || tag === "textarea" || tag === "select") return;
    // 内容可编辑的元素（将来若有）也要放过，否则在里面打字会被当成判定
    if (t && t.isContentEditable) return;
    // 弹窗开着时一律不接管：设置面板正在捕获按键，判定跳条会打断改键
    if (document.querySelector(".modal-backdrop")) return;

    const action = matchKey(ev);
    if (!action) return;

    if (action === "useA" || action === "useB" || action === "useC" || action === "skip") {
      if (viewMode === "grid") return;
    }
    if (action === "useA") { ev.preventDefault(); judge("A"); }
    else if (action === "useB") { ev.preventDefault(); judge("B"); }
    else if (action === "skip") { ev.preventDefault(); judge("?"); }
    else if (action === "useC") {
      ev.preventDefault();
      const wrap = decideHost.querySelector(".pr-custom");
      const ta = decideHost.querySelector(".pr-custom textarea");
      if (wrap) wrap.hidden = false;
      if (ta) ta.focus();
    }
    else if (action === "next") { ev.preventDefault(); move(1); }
    else if (action === "prev") { ev.preventDefault(); move(-1); }
    else if (action === "toggle") {
      ev.preventDefault();
      mode = mode === "crop" ? "page" : "crop";
      renderEvidence();
    }
    else if (action === "zoom100") { ev.preventDefault(); zoom = 1; renderEvidence(); }
    else if (action === "zoom150") { ev.preventDefault(); zoom = 1.5; renderEvidence(); }
    else if (action === "zoom200") { ev.preventDefault(); zoom = 2; renderEvidence(); }
    else if (action === "zoom300") { ev.preventDefault(); zoom = 3; renderEvidence(); }
    else if (action === "filter") { ev.preventDefault(); filterInput.focus(); }
  }

  function onKeysChanged() {
    if (!alive()) return;
    renderDecideView(subCtx);
  }
  function onActorsChanged() {
    if (!alive()) return;
    actorStore = loadActorStore();
    activeProfile = getActiveProfile(actorStore);
    actor = actorStringOf(activeProfile);
    actorBtn.textContent = formatActorBtnLabel(activeProfile);
    showBanner();
    refreshProgress();
  }
  function onGridPrefsChanged() {
    if (!alive()) return;
    gridPrefs = loadGridPrefs();
    if (viewMode === "grid") renderEvidence();
  }
  function onLangSoftRefresh() {
    if (!alive()) return;
    actorBtn.textContent = formatActorBtnLabel(activeProfile);
    actorBtn.title = t("选择、新建或修改当前校对者");
    ruleBtn.textContent = t("批量规则");
    fastBtn.textContent = t("高置信快采");
    fastBtn.title = t("按词频高置信度批量预填");
    filterInput.placeholder = t("过滤分组…");
    if (outputNotesLink) outputNotesLink.textContent = t("成品/脚注");
    backProgLink.textContent = t("返回进度");
    clear(progMeta).appendChild(el("span", null, bi("已校对 ", "Reviewed "), progDone, el("span", { class: "faint", text: " / " }), progTotal, bi(" 条", "")));
    progMeta.appendChild(progSub);
    wireOnlySeg();
    renderAll();
    showBanner();
  }
  function onBeforeUnload(ev) {
    if (localCount() > 0) {
      ev.preventDefault();
      ev.returnValue = "";
    }
  }
  if (typeof ctx.setDirtyCheck === "function") {
    ctx.setDirtyCheck(() => {
      const n = localCount();
      return n > 0 ? t("当前有 {n} 条未提交的校对判定，刷新将丢失这些修改。", { n: fmt.num(n) }) : "";
    });
  }

  document.addEventListener("keydown", onKey);
  window.addEventListener("bookflow:keys-changed", onKeysChanged);
  window.addEventListener("bookflow:actors-changed", onActorsChanged);
  window.addEventListener("bookflow:grid-prefs-changed", onGridPrefsChanged);
  window.addEventListener("bookflow:lang-soft-refresh", onLangSoftRefresh);
  window.addEventListener("beforeunload", onBeforeUnload);

  clear(stage);
  stage.appendChild(skeleton(5));
  loadDecisions().catch((err) => {
    if (!alive()) return;
    clear(body);
    body.appendChild(el("div", { style: { padding: "48px" } },
      errorBar(describeError(err)),
      el("div", { class: "row-gap" },
        el("button", { class: "btn btn-primary", type: "button",
          onclick: () => { location.reload(); } }, t("重试")))
    ));
  });

  root.__cleanup = function () {
    cancelAdvance();
    document.removeEventListener("keydown", onKey);
    window.removeEventListener("bookflow:keys-changed", onKeysChanged);
    window.removeEventListener("bookflow:actors-changed", onActorsChanged);
    window.removeEventListener("bookflow:grid-prefs-changed", onGridPrefsChanged);
    window.removeEventListener("bookflow:lang-soft-refresh", onLangSoftRefresh);
    window.removeEventListener("beforeunload", onBeforeUnload);
    if (typeof ctx.setDirtyCheck === "function") ctx.setDirtyCheck(null);
    if (es) { try { es.close(); } catch (e) { /* 忽略 */ } es = null; }
  };
  return root;
}
