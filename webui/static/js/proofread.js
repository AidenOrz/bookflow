// 校对页（#/task/:id/proofread）—— 本工具最核心的界面。
// 契约见 webui/API.md 第 4 节：groups[] / unlocated[] / diff[] 全部按后端给的渲染，
// 前端不自己重算差异。设计规范见 docs/UI-DESIGN.md 第 5 节。
import { el, clear, fmt, toast, errorBar, emptyState, openModal, confirmDialog,
         progressBar, kbd, skeleton } from "./ui.js";
import { getDecisions, postDecisions, applyPreview, applyRun, pageUrl, cropUrl,
         acquireLease, releaseLease, previewRule, applyRule, rerunStage, batchDecisions,
         describeError } from "./api.js";
import { matchKey, keyLabel, keys } from "./keys.js";

const ACTOR_STORE_KEY = "bookflow.actors.v1";
const LEGACY_ACTOR_KEY = "bookflow.actor";
const DEFAULT_ACTOR_PROFILE = { id: "default-human", name: "校对", kind: "human" };

function normalizeActorKind(kind) {
  return kind === "agent" ? "agent" : "human";
}

// 姓名里**不许藏着身份前缀**。
//
// 判「谁是人」是白名单（decisions._is_agent_actor）：署名以「人:」/「human:」开头
// 才算人，其余一律按 agent。所以姓名本身一旦带前缀，补完前缀后方向会反转：
// 类别选「人工」、姓名填「agent:claude」→ 署名「人:agent:claude」→ 被判成人，
// 而一条 conflict_locked 的 L3 条目**只许人和 --force-l3 改**，等于开了个后门。
// 别指望「用户不会这么填」——旧版把整串署名当姓名存过，升级时就会这么出现。
const ROLE_PREFIX_RE = /^(?:agent|human|人)\s*[:/：]\s*/i;

// 导出是为了能被 tests/test_webui_js.py 直接断言（前端没有构建，测的就是这几个纯函数）。
export function stripRolePrefixes(rawName) {
  let s = String(rawName || "").trim();
  // 反复剥：单个「agent:」只是最常见的形态，叠成「人:agent:x」也得剥干净。
  for (let i = 0; i < 8; i++) {
    const next = s.replace(ROLE_PREFIX_RE, "").trim();
    if (next === s) break;
    s = next;
  }
  return s;
}

export function cleanActorName(rawName) {
  return stripRolePrefixes(rawName);
}

// 旧版只存了一整串署名（bookflow.actor）。迁移时**前缀就是全部证据**：
//   「人:」/「human:」→ 人工；其余（含 claude / webui / cli 这类裸名）→ AI 助手。
// 裸名不能当人：后端的默认 actor 正是 cli / webui，`_is_agent_actor` 把它们判成
// agent；这里判成人的话，升级后一批原本按 agent 处理的署名会集体升格，方向反了。
export function parseLegacyActor(raw) {
  const s = String(raw || "").trim();
  if (!s) return Object.assign({}, DEFAULT_ACTOR_PROFILE);
  if (/^(?:人|human)\s*[:/：]/i.test(s)) {
    return { id: "legacy-human", name: cleanActorName(s) || "校对", kind: "human" };
  }
  return { id: "legacy-agent", name: cleanActorName(s) || "AI助手", kind: "agent" };
}

export function actorStringOf(profile) {
  const p = profile || DEFAULT_ACTOR_PROFILE;
  const kind = normalizeActorKind(p.kind);
  const name = cleanActorName(p.name) || (kind === "agent" ? "AI助手" : "校对");
  return (kind === "agent" ? "agent:" : "人:") + name;
}

// 这把锁「是不是我上的」——**只看 token，不看署名**。
//
// 署名的意思是「谁在写这条判定」（写进 by 字段），token 的意思是「这批活是我领的」。
// 拿署名当锁的身份，持锁期间只要改一次名（或新建一位校对者顶替自己）就判成
// 「被别人锁住」，而其实 token 就在自己手里——实测表现为：锁着的时候改名，
// 顶栏立刻从「解除锁定」变成「接管编辑」，只能靠 force 抢回自己的锁，
// 于是 lease.took_over_from 里留下一条自己抢自己的记录。
export function holdsLease(lease, token, actor) {
  const ls = lease || {};
  if (!ls.active || !token) return false;
  // 老数据可能没有 token 字段（或后端没回），那时按署名兜底，别把人锁在外面。
  if (!ls.token) return !!(ls.owner && ls.owner === actor);
  return token === ls.token;
}

function actorKindLabel(kind) {
  return kind === "agent" ? "AI 助手" : "人工";
}

function formatActorBtnLabel(profile) {
  const p = profile || DEFAULT_ACTOR_PROFILE;
  const suffix = p.kind === "agent" ? "（AI）" : "";
  return "校对者：" + p.name + suffix;
}

function genActorId() {
  return "p-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 6);
}

function normalizeActorStore(raw) {
  const rawItems = raw && Array.isArray(raw.items) ? raw.items : [];
  const items = [];
  const seenIds = new Set();
  rawItems.forEach((it, idx) => {
    if (!it || typeof it !== "object") return;
    const kind = normalizeActorKind(it.kind);
    const name = cleanActorName(it.name);
    if (!name) return;
    let id = String(it.id || "").trim() || ("p-" + idx);
    while (seenIds.has(id)) id += "_" + idx;
    seenIds.add(id);
    items.push({ id: id, name: name, kind: kind });
  });
  if (!items.length) {
    let legacy = "";
    try { legacy = localStorage.getItem(LEGACY_ACTOR_KEY) || ""; } catch (e) { /* 忽略 */ }
    items.push(parseLegacyActor(legacy));
  }
  const activeId = items.some((p) => p.id === (raw && raw.activeId))
    ? raw.activeId
    : items[0].id;
  return { activeId: activeId, items: items };
}

function getActiveProfile(store) {
  const s = store && Array.isArray(store.items) && store.items.length
    ? store
    : { activeId: DEFAULT_ACTOR_PROFILE.id, items: [DEFAULT_ACTOR_PROFILE] };
  return s.items.find((p) => p.id === s.activeId) || s.items[0];
}

function loadActorStore() {
  try {
    const raw = localStorage.getItem(ACTOR_STORE_KEY);
    if (raw) return normalizeActorStore(JSON.parse(raw));
  } catch (e) { /* 隐私模式或损坏数据忽略 */ }
  return normalizeActorStore(null);
}

function saveActorStore(store) {
  const norm = normalizeActorStore(store);
  try {
    localStorage.setItem(ACTOR_STORE_KEY, JSON.stringify(norm));
    localStorage.setItem(LEGACY_ACTOR_KEY, actorStringOf(getActiveProfile(norm)));
  } catch (e) { /* 忽略 */ }
  return norm;
}
function loadLeaseToken(runId) {
  try { return sessionStorage.getItem("bookflow.lease." + runId) || ""; }
  catch (e) { return ""; }
}
function saveLeaseToken(runId, tok) {
  try {
    if (tok) sessionStorage.setItem("bookflow.lease." + runId, tok);
    else sessionStorage.removeItem("bookflow.lease." + runId);
  } catch (e) { /* 忽略 */ }
}

// 本地未提交状态：key -> {verdict, replacement}
// verdict: "" 未判定 / "A" / "B" / "C" / "?"
const VERDICT_LABEL = { A: "采用 A", B: "采用 B", C: "自行输入", "?": "跳过" };

function opClass(op) {
  if (op === "replace") return "d-replace";
  if (op === "insert") return "d-insert";
  if (op === "delete") return "d-delete";
  return "d-equal";
}

// 渲染一侧**完整文本**，并把差异区间高亮。
// 注意：后端 diff[] 只带差异片段（i1/i2 是它在 A 里的下标，j1/j2 是 B 里的），
// 不含中间的相同文字。所以不能「只渲染 diff」——那样一行只显示被换掉的那个字
// （实测就是这么渲染成 A="已" / B="己" 的）。必须用它当**区间标注**，套在全文上。
function renderDiffSide(diff, side, fullText) {
  const frag = document.createDocumentFragment();
  const list = Array.isArray(diff) ? diff : [];
  const text = String(fullText === null || fullText === undefined ? "" : fullText);
  if (!list.length) {
    frag.appendChild(document.createTextNode(text));
    return frag;
  }
  const key1 = side === "a" ? "i1" : "j1";
  const key2 = side === "a" ? "i2" : "j2";
  // 该侧没有对应内容的操作：A 侧没有 insert，B 侧没有 delete
  const skipOp = side === "a" ? "insert" : "delete";
  let pos = 0;
  let emitted = false;
  for (let i = 0; i < list.length; i++) {
    const d = list[i] || {};
    const op = d.op || "equal";
    if (op === skipOp) continue;
    let a = Number(d[key1]);
    let b = Number(d[key2]);
    if (!isFinite(a) || !isFinite(b)) continue;
    if (a < pos) a = pos;
    if (b < a) b = a;
    if (a > pos) frag.appendChild(document.createTextNode(text.slice(pos, a)));
    if (b > a) frag.appendChild(el("mark", { class: opClass(op), title: op }, text.slice(a, b)));
    pos = b;
    emitted = true;
  }
  if (pos < text.length) frag.appendChild(document.createTextNode(text.slice(pos)));
  if (!emitted && !frag.firstChild) frag.appendChild(document.createTextNode(text));
  return frag;
}

function plainSide(text) {
  return document.createTextNode(text === null || text === undefined ? "" : String(text));
}

// 分类过滤标签：导出供测试和空态提示统一使用
const ONLY_LABELS = { eyes: "字形差异", noise: "标点空白", all: "全部" };
export function onlyLabel(only) {
  return ONLY_LABELS[only] || String(only || "全部");
}

// 任务 id 可能含斜杠，逐段编码
export function taskHash(id, view) {
  const parts = String(id || "").split("/").map(encodeURIComponent).join("/");
  return "#/task/" + parts + (view ? "/" + view : "");
}

export function mount(ctx) {
  const taskId = ctx.params.id;
  const task = ctx.findRun(taskId);
  const title = (task && task.title) || taskId;

  let data = null;
  let allFlat = [];           // 全部加载的条目（按 only）
  let flat = [];              // 当前视图筛选后可见的条目
  let index = 0;              // 当前条目下标
  let currentGroup = "全部";   // 当前分组
  let only = "eyes";          // eyes | noise | all
  let viewFilter = "all";     // all | pending | agent | l3
  let zoom = 1;               // 1 / 1.5 / 2 / 3
  let mode = "crop";          // crop | page
  let viewMode = "single";    // single | grid
  let gridPage = 0;
  const GRID_PAGE_SIZE = 36;
  let filterText = "";
  let actorStore = loadActorStore();
  let activeProfile = getActiveProfile(actorStore);
  let actor = actorStringOf(activeProfile);
  let leaseToken = loadLeaseToken(taskId);
  let alive = () => ctx.alive();
  let es = null;
  let loadSeq = 0;            // 递增请求序号：防止慢返回覆盖较新的分类切换

  const local = new Map();    // key -> {verdict, replacement}
  const groupDone = new Set(); // 整组已采纳的组名
  // 拉取这份清单时磁盘上的 revision。提交时原样带回，后端据此判断
  // 「我看到的清单是不是已经过期」。换 only/刷新都会重设它。
  let baseRevision = 0;

  // ---------- 骨架 ----------
  const root = el("div", { class: "view view-proofread" });

  const barName = el("div", { class: "pr-bar-name", text: title, title: title });
  const barSub = el("div", { class: "pr-bar-sub", text: taskId });
  const progDone = el("b", { text: "0" });
  const progTotal = el("span", { text: "0" });
  const progFill = progressBar(0);
  const progSub = el("span", { class: "faint", text: "" });
  const progMeta = el("div", { class: "pr-progress-meta" },
    el("span", null, "已校对 ", progDone, el("span", { class: "faint", text: " / " }), progTotal, " 条"),
    progSub
  );
  const pendingBadge = el("span", { class: "badge badge-neutral", text: "0 条待提交" });
  const actorBtn = el("button", {
    class: "btn btn-sm", type: "button", title: "选择、新建或修改当前校对者",
    onclick: () => promptActor()
  }, formatActorBtnLabel(activeProfile));
  const leaseBtn = el("button", {
    class: "btn btn-sm", type: "button", onclick: () => toggleLease()
  }, "锁定编辑");
  const ruleBtn = el("button", {
    class: "btn btn-sm", type: "button", onclick: () => openRuleModal()
  }, "批量规则");
  const fastBtn = el("button", {
    class: "btn btn-sm", type: "button", title: "按词频高置信度批量预填",
    onclick: () => openFastAcceptModal()
  }, "高置信快采");
  const submitBtn = el("button", {
    class: "btn btn-primary", type: "button", onclick: () => doSubmit()
  }, "提交校对");

  // 分类过滤：默认只显示「含汉字」的差异（eyes），纯标点空白差异（noise）
  // 数量往往是眼睛类的两倍，默认不显示以免淹没真问题；但**必须能切过去**，
  // 否则界面上不存在的东西等于不存在。
  const onlySeg = el("div", { class: "segmented" });
  function wireOnlySeg() {
    clear(onlySeg);
    const counts = (data && data.kind_counts) || null;
    [["eyes", "字形差异"], ["noise", "标点空白"], ["all", "全部"]].forEach(([v, label]) => {
      const text = counts ? (label + " (" + fmt.num(Number(counts[v] || 0)) + ")") : label;
      onlySeg.appendChild(el("button", {
        type: "button", class: only === v ? "active" : "",
        onclick: () => {
          if (only === v) return;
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
      el("a", { class: "btn", href: taskHash(taskId) }, "返回进度")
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
    class: "input input-sm", type: "search", placeholder: "过滤分组…",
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
  const evidenceBar = el("div", { class: "pr-evidence-bar" },
    evMeta,
    el("span", { class: "spacer" }),
    viewModeSeg,
    modeSeg,
    zoomSeg
  );
  const stage = el("div", { class: "pr-stage mode-crop" });
  evidencePane.appendChild(evidenceBar);
  evidencePane.appendChild(stage);

  function wireSegs() {
    clear(viewModeSeg);
    [["single", "单条精校"], ["grid", "网格快扫"]].forEach(([vm, label]) => {
      viewModeSeg.appendChild(el("button", {
        type: "button", class: viewMode === vm ? "active" : "",
        onclick: () => {
          if (viewMode === vm) return;
          viewMode = vm;
          gridPage = 0;
          renderEvidence();
        }
      }, label));
    });
    modeSeg.hidden = viewMode === "grid";
    zoomSeg.hidden = viewMode === "grid";
    clear(modeSeg);
    [["crop", "单行切片"], ["page", "整页"]].forEach(([m, label]) => {
      modeSeg.appendChild(el("button", {
        type: "button", class: mode === m ? "active" : "",
        onclick: () => { mode = m; renderEvidence(); }
      }, label));
    });
    clear(zoomSeg);
    [[1, "100%"], [1.5, "150%"], [2, "200%"], [3, "300%"]].forEach(([z, label]) => {
      zoomSeg.appendChild(el("button", {
        type: "button", class: zoom === z ? "active" : "",
        onclick: () => { zoom = z; renderEvidence(); }
      }, label));
    });
  }

  // ---------- 右栏：判定 ----------
  const decideHost = el("div", { class: "pr-decide" });
  decidePane.appendChild(decideHost);

  // ================= 渲染 =================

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
          viewFilter = v;
          currentGroup = "全部";
          rebuildFilteredFlat();
          wireStagePills();
          renderAll();
        }
      }, lbl + " " + fmt.num(counts[v] || 0)));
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

  // ---- 顶栏进度 ----
  // 进度必须按**全书**算（后端给 total / pending），不能按当前加载的子集算：
  // 默认只拉 eyes 分类的 999 条，可全书有 2380 条待校对，
  // 按子集算就会显示「已校对 999 / 999 条」——看着全做完了，其实一件没做。
  function refreshProgress() {
    const total = Number((data && data.total) || allFlat.length || 0);
    const pendingAll = Number((data && data.pending) || 0);
    let done = Math.max(0, total - pendingAll);
    // 本地未提交的判定要即时反映到进度上，否则每判一条都要等提交才动
    local.forEach((v, key) => {
      const it = allFlat.find((x) => x.key === key);
      if (!it) return;
      const wasPending = !itemWasJudged(it);
      const nowJudged = !!(v && v.verdict);
      if (wasPending && nowJudged) done++;
      else if (!wasPending && !nowJudged) done--;
    });
    done = Math.max(0, Math.min(total, done));
    progDone.textContent = fmt.num(done);
    progTotal.textContent = fmt.num(total);
    const pct = total ? (100 * done / total) : 0;
    const fill = progFill.querySelector(".progress-fill");
    if (fill) fill.style.width = pct + "%";
    const n = localCount();
    pendingBadge.textContent = n > 0 ? fmt.num(n) + " 条待提交" : "无待提交";
    pendingBadge.className = "badge " + (n > 0 ? "badge-warn" : "badge-neutral");
    const lockedOther = isLockedByOther();
    submitBtn.disabled = n === 0 || lockedOther;
    submitBtn.title = lockedOther ? "校对清单当前正由他人或 AI 锁定，请等待对方结束或点击「接管编辑」" : "";
    const ls = (data && data.lease) || {};
    if (ls.active && iHoldLease()) {
      leaseBtn.textContent = "解除锁定";
      leaseBtn.className = "btn btn-sm btn-warn";
    } else if (ls.active) {
      leaseBtn.textContent = "接管编辑";
      leaseBtn.className = "btn btn-sm";
    } else {
      leaseBtn.textContent = "锁定编辑";
      leaseBtn.className = "btn btn-sm";
    }
    // 0 / 0 不能说「全书已校对完」：那是「还没有清单」，两件事不能混。
    // 实测《中国僧官制度史》没有核对阶段产物时，顶栏显示「已校对 0 / 0 条 ·
    // 全书已校对完」——看着像干完了，其实是根本还没开始。
    const pend = Math.max(0, total - done);
    if (!total) progSub.textContent = "还没有校对清单";
    else if (pend > 0) progSub.textContent = "待校对 " + fmt.num(pend) + " 条";
    else progSub.textContent = "全书已校对完";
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

    groupsList.appendChild(el("div", { class: "pr-group-head", text: "分组" }));

    const mkItem = (name, count, unlocated) => {
      if (needle && name.toLowerCase().indexOf(needle) < 0) return;
      const isActive = currentGroup === name;
      const btn = el("button", {
        type: "button",
        class: "pr-group" + (isActive ? " active" : "") + (unlocated ? " is-unlocated" : ""),
        onclick: () => { currentGroup = name; index = 0; gridPage = 0; renderGroups(); selectFirstInGroup(); }
      },
        el("span", { class: "pr-group-label", text: name, title: name }),
        el("span", { class: "pr-group-count", text: fmt.num(count) })
      );
      groupsList.appendChild(btn);
    };

    // 「全部」在 viewFilter === "all" 时显示全书总数，筛选视图下显示筛选命中数
    const topTotal = viewFilter === "all" ? Number((data && data.total) || totalAll) : totalAll;
    mkItem("全部", topTotal, false);
    names.forEach((g) => mkItem(g.name, g.count, g.unlocated));

    // 未定位说明
    if (currentGroup === "未定位") {
      groupsList.appendChild(el("div", { class: "pr-unloc-note" },
        el("span", { text: "⚠" }),
        el("span", { text: "这些建议在原页找不到对应行，必须人工核对并补真实坐标，不能直接采纳。" })
      ));
    }
  }

  // 两侧引擎的简短说明（来自 decisions.source，由 disagree.py 落盘）。
  // 拿不到就返回空串——老裁决表没有这个字段，不能因此让整栏显示成「未知」。
  function engineCaption() {
    const src = (data && data.source) || {};
    const a = src.a || "";
    const b = src.b || "";
    if (!a && !b) return "";
    const ea = engineName(src.a_engine);
    const eb = engineName(src.b_engine);
    return "A 侧 " + (ea || a || "?") + " ｜ B 侧 " + (eb || b || "?");
  }

  function engineName(ident) {
    if (!ident || typeof ident !== "object") return "";
    // engines 是 {"{name,version,lang,psm}": 次数}：能取到真正的引擎名
    const engines = ident.engines || {};
    const ekeys = Object.keys(engines);
    if (ekeys.length) {
      ekeys.sort((x, y) => (engines[y] || 0) - (engines[x] || 0));
      try {
        const o = JSON.parse(ekeys[0]);
        if (o && o.name) return String(o.name);
      } catch (e) { /* 落到 producer 那条路 */ }
    }
    const prods = ident.producers || {};
    const keys = Object.keys(prods);
    if (!keys.length) return "";
    keys.sort((x, y) => (prods[y] || 0) - (prods[x] || 0));
    // producer 的 key 是「名字 版本」，界面只留名字（版本太细，放不下也没用）
    return String(keys[0]).split(" ")[0];
  }

  // ---- 中栏证据图 ----
  function renderGridEvidence() {
    stage.className = "pr-stage mode-grid";
    const items = groupItems();
    if (!items.length) {
      evMeta.textContent = currentGroup + " · 0 条";
      stage.appendChild(el("div", { class: "pr-noitem" },
        el("div", { class: "empty-title", text: "没有可快扫的条目" }),
        el("div", { class: "empty-desc", text: "左侧切换分组或调整筛选条件。" })
      ));
      return;
    }

    const totalPages = Math.max(1, Math.ceil(items.length / GRID_PAGE_SIZE));
    if (gridPage >= totalPages) gridPage = totalPages - 1;
    if (gridPage < 0) gridPage = 0;
    const start = gridPage * GRID_PAGE_SIZE;
    const slice = items.slice(start, start + GRID_PAGE_SIZE);
    evMeta.textContent = currentGroup + " · 第 " + (start + 1) + "-" + (start + slice.length)
      + " 条 / 共 " + fmt.num(items.length) + " 条";

    const gridWrap = el("div", { class: "pr-grid-wrap" });
    if (totalPages > 1) {
      gridWrap.appendChild(el("div", { class: "pr-grid-pager" },
        el("button", {
          class: "btn btn-sm", type: "button", disabled: gridPage <= 0,
          onclick: () => { gridPage--; renderEvidence(); }
        }, "上一页"),
        el("span", { class: "mono xs muted", text: "第 " + (gridPage + 1) + " / " + totalPages + " 页" }),
        el("button", {
          class: "btn btn-sm", type: "button", disabled: gridPage >= totalPages - 1,
          onclick: () => { gridPage++; renderEvidence(); }
        }, "下一页")
      ));
    }

    const grid = el("div", { class: "pr-grid" });
    slice.forEach((it) => {
      const card = el("article", { class: "pr-grid-card" });
      const badgeHost = el("span");

      function paintBadge() {
        clear(badgeHost);
        const vv = verdictOf(it);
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
          if (idx >= 0) index = idx;
          viewMode = "single";
          renderAll();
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
        refreshProgress();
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
            if (idx >= 0) index = idx;
            viewMode = "single";
            renderAll();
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

  function renderEvidence() {
    wireSegs();
    clear(stage);
    if (viewMode === "grid") {
      renderGridEvidence();
      return;
    }
    const item = current();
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
      if (!alive()) return;
      clear(holder);
      holder.appendChild(el("div", { class: "pr-shot-fail" },
        el("div", { class: "empty-title", text: "证据图不可用" }),
        el("div", { class: "empty-desc", text: "这一页的图片可能还没渲染，或该条目缺少页码。" }),
        el("button", {
          class: "btn btn-sm", type: "button",
          onclick: () => { renderEvidence(); }
        }, "重试")
      ));
    });
    holder.appendChild(img);
    wrap.appendChild(holder);
    // 图注必须点明这是**原页图**：裁决的唯一依据是原书页面，不是 A/B 文本。
    // 同时把两侧引擎名带上——人判之前要知道「这两个候选是谁读出来的」，
    // 拿「文字层 vs OCR」当独立 OCR 分歧看，正是上一轮栽过的坑。
    const engines = engineCaption();
    wrap.appendChild(el("div", { class: "pr-shot-hint" },
      el("span", { text: mode === "crop"
        ? "原页局部截图 · 请以原图字形为准"
        : "原页整页（可拖动查看）· 请以原图字形为准" }),
      engines ? el("span", { class: "faint", text: " ｜ " + engines }) : null
    ));
    stage.appendChild(wrap);
  }

  // ---- 右栏判定 ----
  function renderDecide() {
    clear(decideHost);
    const item = current();

    if (!item) {
      decideHost.appendChild(el("div", { class: "pr-noitem" },
        el("div", { class: "empty-title", text: "没有待校对的条目" }),
        el("div", { class: "empty-desc", text: "这个分组下已经没有条目了。" })
      ));
      return;
    }

    // 未定位条目：后端不认没有 y0 的 B/C（decisions.submit 会整份拒绝），
    // 所以这里不给判定按钮，只让人看清它为什么定位失败、该去补什么。
    if (item.unlocated) {
      decideHost.appendChild(el("div", { class: "pr-loc" },
        el("span", { text: item.page || "?" }),
        el("span", { class: "spacer" }),
        el("span", { class: "badge badge-warn", text: "未定位" })
      ));
      decideHost.appendChild(el("div", { class: "pr-cand" },
        el("div", { class: "pr-cand-head" }, "机器建议"),
        el("div", { class: "pr-cand-body", text: item.suggestion || "（无建议）" })
      ));
      decideHost.appendChild(el("div", { class: "pr-cand" },
        el("div", { class: "pr-cand-head" }, "为什么没定位"),
        el("div", { class: "pr-cand-body", text: item.why || "原页里找不到含该文字的行。" })
      ));
      decideHost.appendChild(el("div", { class: "pr-unloc-note" },
        el("span", { text: "⚠" }),
        el("span", { text: "这一条缺少行位置坐标，写回文本时会被跳过。如需修改，请先在校对清单中补齐位置坐标后再处理。" })
      ));
      decideHost.appendChild(el("div", { class: "pr-foot" },
        el("span", { class: "spacer" }),
        el("button", { class: "btn btn-sm", type: "button", onclick: () => move(-1) }, "上一条"),
        el("button", { class: "btn btn-sm", type: "button", onclick: () => move(1) }, "下一条")
      ));
      return;
    }

    const v = verdictOf(item);

    decideHost.appendChild(el("div", { class: "pr-loc" },
      el("span", { text: item.page || "?" }),
      item.y0 !== undefined && item.y0 !== null ? el("span", { text: "@" + item.y0 }) : null,
      // 同页同词多处：必须说清这一条指第几处，否则 A/B 与页面上那一处对不上号。
      item.occ && item.occ.total > 1
        ? el("span", { class: "badge badge-neutral",
            text: "本行第 " + (item.occ.ordinal || 1) + " 处 / 共 " + item.occ.total + " 处" })
        : null,
      item.level === "L3"
        ? el("span", { class: "badge badge-warn", text: "人工复核" })
        : (item.level === "L2" ? el("span", { class: "badge badge-accent", text: "规则批改" }) : null),
      item.conflict_locked
        ? el("span", { class: "badge badge-err", text: "多次改动已锁定" })
        : null,
      el("span", { class: "spacer" }),
      v ? el("span", { class: "badge badge-ok", text: VERDICT_LABEL[v] || v }) : null
    ));

    if (item.by || item.at || (Array.isArray(item.history) && item.history.length)) {
      const meta = el("div", { class: "pr-meta-row" });
      if (item.by) {
        meta.appendChild(el("span", { class: "badge badge-neutral", text: "处理人：" + item.by }));
      }
      if (item.at) {
        meta.appendChild(el("span", { class: "faint", text: String(item.at).replace("T", " ") }));
      }
      if (Array.isArray(item.history) && item.history.length) {
        meta.appendChild(el("span", { class: "badge badge-warn",
          text: "修改记录 " + item.history.length + " 次" }));
      }
      decideHost.appendChild(meta);
    }

    if (Array.isArray(item.history) && item.history.length) {
      const histBox = el("div", { class: "pr-history" },
        el("div", { class: "faint", text: "历史修改记录：" })
      );
      item.history.forEach((h, hi) => {
        const who = h.by ? (" · " + h.by) : "";
        const when = h.at ? (" @ " + String(h.at).replace("T", " ")) : "";
        const repl = h.verdict === "C" && h.replacement ? (" 「" + fmt.truncate(h.replacement, 24) + "」") : "";
        histBox.appendChild(el("div", { class: "pr-history-item",
          text: (hi + 1) + ") " + (h.verdict || "?") + repl + who + when }));
      });
      decideHost.appendChild(histBox);
    }

    // 定位不可靠 = 必须人工整行确认。这里**明确禁用**一键 A/B：
    // 后端已经把它标成 need_line_confirm，说明「改哪一处」是猜的；
    // 给个按钮让人一键采纳，等于把猜测包装成机器的确定结论。
    if (item.need_line_confirm) {
      decideHost.appendChild(el("div", { class: "pr-unloc-note" },
        el("span", { text: "⚠" }),
        el("span", { text: "这一条定位不可靠（同页有多处相同文字，机器认不出是哪一处）。"
          + "请对照原页图确认整行内容后用「自行输入」提交。" })
      ));
    }

    // A 候选
    const aBody = el("div", { class: "pr-cand-body" });
    if (Array.isArray(item.diff) && item.diff.length) aBody.appendChild(renderDiffSide(item.diff, "a", item.A));
    else aBody.appendChild(plainSide(item.A));
    const aBox = el("div", { class: "pr-cand" + (v === "A" ? " is-chosen" : "") },
      el("div", { class: "pr-cand-head" }, "A 候选",
        el("span", { class: "spacer" }),
        v === "A" ? el("span", { class: "badge badge-accent", text: "已选" }) : null),
      aBody
    );
    decideHost.appendChild(aBox);

    // B 候选
    const bBody = el("div", { class: "pr-cand-body" });
    if (Array.isArray(item.diff) && item.diff.length) bBody.appendChild(renderDiffSide(item.diff, "b", item.B));
    else bBody.appendChild(plainSide(item.B));
    const bBox = el("div", { class: "pr-cand" + (v === "B" ? " is-chosen" : "") },
      el("div", { class: "pr-cand-head" }, "B 候选",
        el("span", { class: "spacer" }),
        v === "B" ? el("span", { class: "badge badge-accent", text: "已选" }) : null),
      bBody,
      item.note ? el("div", { class: "pr-cand-note", text: item.note }) : null
    );
    decideHost.appendChild(bBox);

    // 自行输入
    const customWrap = el("div", { class: "pr-custom", hidden: true });
    const customInput = el("textarea", {
      class: "textarea", rows: "3",
      placeholder: "输入这一行的正确文字，将整行覆盖"
    });
    customInput.value = v === "C" && local.has(item.key) ? (local.get(item.key).replacement || "")
                    : (item.B || item.A || "");
    customWrap.appendChild(customInput);
    customWrap.appendChild(el("div", { class: "field-hint", text: "整行覆盖：把这一行的完整内容写对，不只是改那个字。" }));

    // 判定按钮。键帽显示的是**当前生效**的绑定，所以在设置里改过键之后
    // 这里会跟着变——常量 "A"/"B"/"C"/"S" 会让改完键的界面直接说谎。
    const actions = el("div", { class: "pr-actions" });
    const lockAB = !!item.need_line_confirm;
    const btnA = el("button", { class: "pr-btn pr-btn-a", type: "button",
      disabled: lockAB,
      title: lockAB ? "定位不可靠，必须整行确认" : "",
      onclick: () => judge("A") },
      el("span", { class: "pr-btn-label", text: "采用 A" }), kbd(keyLabel(keys().useA)));
    const btnB = el("button", { class: "pr-btn pr-btn-b", type: "button",
      disabled: lockAB,
      title: lockAB ? "定位不可靠，必须整行确认" : "",
      onclick: () => judge("B") },
      el("span", { class: "pr-btn-label", text: "采用 B" }), kbd(keyLabel(keys().useB)));
    const btnC = el("button", { class: "pr-btn pr-btn-c", type: "button",
      onclick: () => { customWrap.hidden = false; customInput.focus(); } },
      el("span", { class: "pr-btn-label", text: "自行输入" }), kbd(keyLabel(keys().useC)));
    const btnS = el("button", { class: "pr-btn pr-btn-s", type: "button", onclick: () => judge("?") },
      el("span", { class: "pr-btn-label", text: "跳过这一条" }), kbd(keyLabel(keys().skip)));

    actions.appendChild(btnA);
    actions.appendChild(btnB);
    actions.appendChild(btnC);
    actions.appendChild(btnS);
    decideHost.appendChild(actions);
    decideHost.appendChild(customWrap);
    decideHost.appendChild(el("div", { class: "field-hint", text: "自行输入后按 Ctrl+Enter 确认" }));

    customInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
        ev.preventDefault();
        const text = customInput.value;
        if (!text) { toast("请先输入内容", "warn"); return; }
        judge("C", text);
      }
    });

    // 底部状态行
    // 「全部」这一组的条数要用全书总数，不是当前加载的子集：
    // 默认只拉 eyes 的 999 条，标成「本组 999 条」会让人以为全书只有 999 条
    const groupTotal = currentGroup === "全部"
      ? Number((data && data.total) || groupItems().length)
      : groupItems().length;
    decideHost.appendChild(el("div", { class: "pr-foot" },
      el("span", null, "本组 ", el("b", { text: fmt.num(groupTotal) }), " 条，已处理 ",
        el("b", { text: fmt.num(groupDoneCount()) }), " 条"),
      el("span", { class: "spacer" }),
      el("button", { class: "btn btn-sm", type: "button", onclick: () => move(-1) }, "上一条"),
      el("button", { class: "btn btn-sm", type: "button", onclick: () => move(1) }, "下一条")
    ));

    // 整组采纳：只在分组视图且有 >1 条时出现
    if (currentGroup !== "全部") {
      const n = groupItems().length;
      if (n > 1) {
        decideHost.appendChild(el("div", { class: "pr-foot pr-group-actions" },
          el("button", {
            class: "btn btn-sm", type: "button",
            onclick: () => adoptWholeGroup("A")
          }, "整组采用 A（保留原文，" + fmt.num(n) + " 条）"),
          el("button", {
            class: "btn btn-sm", type: "button",
            onclick: () => adoptWholeGroup("B")
          }, "整组采用 B（" + fmt.num(n) + " 条）")
        ));
      }
    }
  }

  function groupItems() {
    if (currentGroup === "全部") return flat;
    if (currentGroup === "未定位") return (data && data.unlocated) || [];
    return flat.filter((it) => (it.group || "") === currentGroup);
  }

  function groupDoneCount() {
    if (currentGroup === "全部") {
      const total = Number((data && data.total) || 0);
      const pend = Number((data && data.pending) || 0);
      return Math.max(0, total - pend);
    }
    return groupItems().filter((it) => verdictOf(it)).length;
  }

  function selectFirstInGroup() {
    const items = groupItems();
    if (!items.length) { renderDecide(); renderEvidence(); return; }
    const key = items[0].key;
    const idx = flat.findIndex((it) => it.key === key);
    index = idx >= 0 ? idx : 0;
    renderAll();
  }

  function renderAll() {
    renderGroups();
    renderEvidence();
    renderDecide();
    refreshProgress();
  }

  // ================= 交互 =================

  function move(delta) {
    if (!flat.length) return;
    index = (index + delta + flat.length) % flat.length;
    // 跟随分组：切到哪条就把分组同步过去，否则会出现
    // 「分组显示已→己，实际编辑的却是别的组的条目」
    const it = flat[index];
    if (it && it.group && currentGroup !== "全部" && currentGroup !== "未定位") {
      currentGroup = it.group;
    }
    renderAll();
  }

  function judge(verdict, replacement) {
    // 定位不可靠的条目只允许「自行输入」：键盘快捷键和按钮走同一个闸门，
    // 否则先禁按钮、再用快捷键 A 仍然能把它标成「采用 A」。
    const it = current();
    if (it && it.need_line_confirm && (verdict === "A" || verdict === "B")) {
      toast("这一条定位不可靠，请用「自行输入」提交整行", "warn");
      return;
    }
    const item = current();
    if (!item) return;
    // 未定位条目没有 y0，后端 decisions.submit 会整份拒绝（不是跳过这一条），
    // 所以键盘也不能判它 —— 否则一次按键就能让整次提交失败。
    if (item.unlocated) {
      toast("这一条缺少行位置坐标，不能在这里直接确认，请先在清单中补齐位置", "warn", 6000);
      return;
    }
    const prev = local.get(item.key);
    local.set(item.key, {
      verdict: verdict,
      replacement: verdict === "C" ? String(replacement || "") : null
    });
    if (prev && prev.verdict) {
      // 不改动，只是改判，不需要再算一次
    }
    refreshProgress();
    // 200ms 反馈后跳下一条
    const target = decideHost.querySelector(
      verdict === "A" ? ".pr-btn-a" : verdict === "B" ? ".pr-btn-b"
      : verdict === "?" ? ".pr-btn-s" : ".pr-btn-c");
    if (target) {
      target.classList.add("flash");
      setTimeout(() => {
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
    const items = groupItems().filter((it) => !it.need_line_confirm && !it.unlocated && !it.conflict_locked);
    if (!items.length) {
      toast("本组没有可批量标记的条目（需整行确认、未定位或已锁定条目已跳过）", "warn");
      return;
    }
    const label = v === "A" ? "采用 A（保留原文）" : "采用 B";
    confirmDialog({
      title: "整组" + label,
      message: "把「" + currentGroup + "」中可批量处理的 " + fmt.num(items.length)
        + " 条标为" + label + "。这是批量操作，之后仍可在提交前逐条改判。",
      confirmText: "整组" + (v === "A" ? "采用 A" : "采用 B")
    }).then((ok) => {
      if (!ok || !alive()) return;
      let n = 0;
      items.forEach((it) => {
        if (!local.has(it.key) || !local.get(it.key).verdict) {
          local.set(it.key, { verdict: v, replacement: null });
          n++;
        }
      });
      groupDone.add(currentGroup);
      toast("已标记 " + n + " 条为" + label, "success");
      renderAll();
    });
  }

  // ================= 提交 =================

  function syncActiveActor(nextStore) {
    actorStore = saveActorStore(nextStore);
    activeProfile = getActiveProfile(actorStore);
    actor = actorStringOf(activeProfile);
    actorBtn.textContent = formatActorBtnLabel(activeProfile);
    showBanner();
    refreshProgress();
  }

  function promptActor() {
    const bodyHost = el("div");
    let editingId = null;   // null | "__new__" | profile.id
    let draftName = "";
    let draftKind = "human";

    function renderModalBody() {
      clear(bodyHost);
      bodyHost.appendChild(el("p", {
        class: "modal-text",
        text: "选择当前校对者，或新建、修改校对者姓名与类别。提交校对与锁定编辑权时会自动记录该身份。"
      }));

      const toolbar = el("div", { class: "pr-actor-toolbar" },
        el("span", { class: "faint", text: "共 " + actorStore.items.length + " 位校对者" }),
        el("button", {
          class: "btn btn-sm btn-primary", type: "button",
          onclick: () => {
            editingId = "__new__";
            draftName = "";
            draftKind = "human";
            renderModalBody();
          }
        }, "+ 新建校对者")
      );
      bodyHost.appendChild(toolbar);

      let focusInp = null;
      if (editingId !== null) {
        const isCreate = editingId === "__new__";
        // maxlength：姓名会出现在顶栏按钮与清单的 by 字段里，几行字就够。
        // 不设的话，一个 30 字的姓名能把顶栏按钮撑到 450px（实测 1100px 视口勉强不溢出）。
        const nameInp = el("input", {
          class: "input", type: "text", value: draftName, maxlength: "20",
          placeholder: "输入校对者姓名，例如：小王"
        });
        const kindSel = el("select", { class: "input" },
          el("option", { value: "human" }, "人工"),
          el("option", { value: "agent" }, "AI 助手")
        );
        kindSel.value = normalizeActorKind(draftKind);

        const saveForm = () => {
          const kind = normalizeActorKind(kindSel.value);
          const raw = String(nameInp.value || "").trim();
          const name = cleanActorName(raw);
          if (!name) {
            toast(String(raw) ? "姓名不能只有「人:」/「agent:」这类前缀" : "请输入校对者姓名", "warn");
            nameInp.focus();
            return;
          }
          const dup = actorStore.items.some((p) =>
            p.id !== editingId && p.kind === kind && p.name === name
          );
          if (dup) {
            toast("列表中已存在同名同类别的校对者", "warn");
            nameInp.focus();
            return;
          }
          // 剥掉了前缀就说一声：不提示的话，人以为自己叫「agent:claude」，
          // 顶栏却显示「claude」，会当成没保存成功；并合进保存提示，避免连弹两条。
          const stripped = name !== raw;
          if (isCreate) {
            const created = { id: genActorId(), name: name, kind: kind };
            syncActiveActor({
              activeId: created.id,
              items: actorStore.items.concat([created])
            });
            editingId = null;
            toast(
              "已新建并切换为「" + name + "」（" + actorKindLabel(kind) + "）"
                + (stripped ? "；姓名中的身份前缀已去掉，身份由右侧下拉框决定" : ""),
              stripped ? "warn" : "success",
              stripped ? 6000 : undefined
            );
          } else {
            const items = actorStore.items.map((p) =>
              p.id === editingId ? { id: p.id, name: name, kind: kind } : p
            );
            syncActiveActor({ activeId: actorStore.activeId, items: items });
            editingId = null;
            toast(
              "已更新校对者为「" + name + "」（" + actorKindLabel(kind) + "）"
                + (stripped ? "；姓名中的身份前缀已去掉，身份由右侧下拉框决定" : ""),
              stripped ? "warn" : "success",
              stripped ? 6000 : undefined
            );
          }
          renderModalBody();
        };

        nameInp.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter") {
            ev.preventDefault();
            saveForm();
          }
        });

        bodyHost.appendChild(el("div", { class: "pr-actor-form" },
          el("div", { class: "field-hint", text: isCreate ? "新建校对者" : "修改校对者" }),
          el("div", { class: "pr-actor-form-grid" }, nameInp, kindSel),
          el("div", { class: "pr-actor-form-actions" },
            el("button", {
              class: "btn btn-sm btn-ghost", type: "button",
              onclick: () => { editingId = null; renderModalBody(); }
            }, "取消"),
            el("button", {
              class: "btn btn-sm btn-primary", type: "button",
              onclick: saveForm
            }, isCreate ? "添加并选用" : "保存修改")
          )
        ));
        focusInp = nameInp;
      }

      const listEl = el("div", { class: "pr-actor-list" });
      actorStore.items.forEach((item) => {
        const isActive = item.id === actorStore.activeId;
        const canDelete = actorStore.items.length > 1;
        const row = el("div", { class: "pr-actor-row" + (isActive ? " is-active" : "") },
          el("button", {
            class: "pr-actor-main", type: "button", title: "点击选用此校对者",
            onclick: () => {
              if (!isActive) {
                syncActiveActor({ activeId: item.id, items: actorStore.items });
                toast("已切换校对者为「" + item.name + "」（" + actorKindLabel(item.kind) + "）", "success");
                renderModalBody();
              }
            }
          },
            el("span", { text: isActive ? "●" : "○" }),
            el("span", { class: "pr-actor-name", text: item.name }),
            el("span", {
              class: "pr-actor-kind" + (item.kind === "agent" ? " is-agent" : ""),
              text: actorKindLabel(item.kind)
            }),
            isActive ? el("span", { class: "badge badge-neutral", text: "当前" }) : null
          ),
          el("div", { class: "pr-actor-actions" },
            el("button", {
              class: "btn btn-sm btn-ghost", type: "button",
              onclick: () => {
                editingId = item.id;
                draftName = item.name;
                draftKind = item.kind;
                renderModalBody();
              }
            }, "修改"),
            el("button", {
              class: "btn btn-sm btn-ghost", type: "button",
              disabled: !canDelete,
              title: canDelete ? "删除此校对者" : "至少保留一位校对者",
              onclick: () => {
                if (!canDelete) return;
                const rest = actorStore.items.filter((p) => p.id !== item.id);
                const nextActiveId = actorStore.activeId === item.id ? rest[0].id : actorStore.activeId;
                if (editingId === item.id) editingId = null;
                syncActiveActor({ activeId: nextActiveId, items: rest });
                toast("已删除校对者「" + item.name + "」", "success");
                renderModalBody();
              }
            }, "删除")
          )
        );
        listEl.appendChild(row);
      });
      bodyHost.appendChild(listEl);

      if (focusInp) setTimeout(() => focusInp.focus(), 0);
    }

    renderModalBody();
    openModal({
      title: "选择与管理校对者",
      width: 520,
      body: [bodyHost],
      actions: [
        { label: "完成", kind: "primary" }
      ]
    });
  }

  function toggleLease(forceTakeover) {
    const ls = (data && data.lease) || {};
    // 释放只在「这条锁确实是我上的」时走：判据是 token，不是署名（见 holdsLease）。
    if (ls.active && iHoldLease() && !forceTakeover) {
      releaseLease(taskId, leaseToken).then(() => {
        leaseToken = "";
        saveLeaseToken(taskId, "");
        toast("已解除编辑锁定", "success");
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
        toast(force ? "已接管编辑权" : "已锁定编辑权（有效期 60 分钟）", "success");
        return loadDecisions();
      }).catch((err) => {
        toast(describeError(err), "error", 9000);
        return loadDecisions();
      });
    };
    if (ls.active && !forceTakeover) {
      const expStr = ls.expires ? String(ls.expires).replace("T", " ").slice(0, 16) : "—";
      confirmDialog({
        title: "接管编辑权",
        message: "当前编辑权由「" + (ls.owner || "—") + "」锁定至 " + expStr
          + "。接管后，对方未提交的修改将被拦截，无法覆盖你的进度。",
        confirmText: "接管编辑"
      }).then((ok) => { if (ok && alive()) doAcquire(true); });
      return;
    }
    doAcquire(!!forceTakeover);
  }

  function openFastAcceptModal() {
    const ratioInp = el("input", {
      class: "input input-sm", type: "number", min: "2", max: "1000", step: "1", value: "10",
      style: { width: "90px" }
    });
    const statusBox = el("div", { class: "modal-text", text: "正在试算高置信词频条目…" });
    const sampleBox = el("div", { class: "pr-preview-table", hidden: true });
    let lastDry = null;

    function runDry() {
      const ratio = Math.max(2, Number(ratioInp.value) || 10);
      statusBox.textContent = "正在试算（词频比值 ≥ " + ratio + "）…";
      clear(sampleBox);
      sampleBox.hidden = true;
      batchDecisions(taskId, {
        action: "accept_confident",
        dry_run: true,
        min_ratio: ratio,
        only: only
      }).then((res) => {
        if (!alive()) return;
        lastDry = res || {};
        const matched = Number(lastDry.matched !== undefined ? lastDry.matched : (lastDry.changed || 0));
        const skipCnt = Number(lastDry.skipped || 0);
        const items = Array.isArray(lastDry.items) ? lastDry.items : (Array.isArray(lastDry.sample) ? lastDry.sample : []);
        statusBox.textContent = matched
          ? ("试算命中 " + fmt.num(matched) + " 条（已跳过 " + fmt.num(skipCnt) + " 条）。"
            + (matched > items.length ? " 下表仅展示前 " + items.length + " 条。" : ""))
          : ("当前比值 ≥ " + ratio + " 下没有可高置信快采的待定条目（已跳过 " + fmt.num(skipCnt) + " 条）。");
        if (items.length) {
          sampleBox.hidden = false;
          sampleBox.appendChild(el("table", { class: "table" },
            el("thead", null, el("tr", null,
              el("th", { text: "位置" }), el("th", { text: "裁决" }),
              el("th", { text: "A 侧" }), el("th", { text: "B 侧" }))),
            el("tbody", null, items.slice(0, 20).map((it) => el("tr", null,
              el("td", { class: "mono", text: it.key || "" }),
              el("td", null, el("span", { class: "badge badge-accent", text: it.verdict || "" })),
              el("td", null, fmt.truncate(it.A || "", 26)),
              el("td", null, fmt.truncate(it.B || "", 26))
            )))
          ));
        }
      }).catch((err) => {
        if (!alive()) return;
        statusBox.textContent = "试算失败：" + describeError(err);
      });
    }

    const body = [
      el("p", { class: "modal-text",
        text: "自动筛选词频差异悬殊且未锁定/未要求整行确认的待定条目，预先批量落盘裁决。" }),
      el("div", { class: "pr-fast-bar" },
        el("span", { class: "field-label", text: "最小词频比值" }),
        ratioInp,
        el("button", { class: "btn btn-sm", type: "button", onclick: () => runDry() }, "重新试算")
      ),
      statusBox,
      sampleBox
    ];

    runDry();
    openModal({
      title: "高置信快采（词频差异预判）",
      width: 760,
      body: body,
      actions: [
        { label: "取消", kind: "ghost" },
        { label: "确认写入清单", kind: "primary", onClick: () => {
            const ratio = Math.max(2, Number(ratioInp.value) || 10);
            const matched = lastDry ? Number(lastDry.matched !== undefined ? lastDry.matched : (lastDry.changed || 0)) : 0;
            if (!lastDry || !matched) {
              toast("当前没有可快采的命中条目", "warn");
              return false;
            }
            batchDecisions(taskId, {
              action: "accept_confident",
              dry_run: false,
              confirm: true,
              min_ratio: ratio,
              only: only,
              base_revision: baseRevision,
              lease_token: leaseToken || undefined,
              actor: actor
            }).then((res) => {
              if (!alive()) return;
              if (res && res.revision !== undefined) baseRevision = Number(res.revision) || baseRevision;
              toast("高置信快采已写入 " + fmt.num((res && res.changed) || matched) + " 条", "success");
              return loadDecisions();
            }).catch((err) => {
              if (!alive()) return;
              toast(describeError(err), "error", 9000);
              return loadDecisions();
            });
          } }
      ]
    });
  }

  function openRuleModal() {
    const hfg = ((data && data.collab) || {}).high_freq_groups || [];
    const scopeSel = el("select", { class: "select" },
      el("option", { value: "decisions" }, "仅待校对项（写入当前清单中匹配的未判条目）"),
      el("option", { value: "book" }, "全书 OCR 行并保存规则（扫描整书生成/更新 L2 条目并保存 book_rules.json）")
    );
    const patInp = el("input", { class: "input", type: "text", placeholder: "查找内容（支持正则，匹配 A 侧原文），例如：已经" });
    const repInp = el("input", { class: "input", type: "text", placeholder: "替换为，例如：己经" });
    const excInp = el("input", { class: "input", type: "text", placeholder: "排除情形（遇到时不改，建议填写），例如：自己" });
    const grpInp = el("input", { class: "input", type: "text", placeholder: "限定分组（可选），例如：已→己" });
    const previewBox = el("div", { class: "pr-preview-table", hidden: true });
    const summaryEl = el("div", { class: "field-hint", text: "说明：批量规则会自动跳过「需整行核对」「已锁定人工复核」和已确认的条目；请先预览结果再写入。" });
    let lastPreview = null;

    scopeSel.addEventListener("change", () => { lastPreview = null; });

    const chips = el("div", { class: "pr-rule-chips" });
    hfg.slice(0, 8).forEach((g) => {
      const parts = String(g.group || "").split("→");
      chips.appendChild(el("button", {
        type: "button", class: "pr-pill",
        onclick: () => {
          grpInp.value = g.group || "";
          if (parts.length === 2) {
            patInp.value = parts[0] === "∅" ? "" : parts[0];
            repInp.value = parts[1] === "∅" ? "" : parts[1];
          }
          lastPreview = null;
        }
      }, g.group + "（待处理 " + fmt.num(g.pending) + " / 共 " + fmt.num(g.total) + "）"));
    });

    const body = [];
    if (hfg.length) {
      body.push(el("div", { class: "field-hint", text: "高频错字对（出现 5 次及以上，点击自动填入）：" }));
      body.push(chips);
    }
    body.push(el("label", { class: "field" },
      el("span", { class: "field-label", text: "作用范围" }),
      scopeSel
    ));
    body.push(el("div", { class: "pr-rule-form" },
      patInp, repInp,
      excInp, grpInp
    ));
    body.push(summaryEl);
    body.push(previewBox);

    function runPreview() {
      if (!patInp.value.trim()) { toast("请填写要查找的文字或表达式", "warn"); return; }
      previewRule(taskId, {
        pattern: patInp.value, replacement: repInp.value,
        exclude: excInp.value, group: grpInp.value, only: only,
        scope: scopeSel.value
      }).then((res) => {
        if (!alive()) return;
        lastPreview = res;
        // matched = **真正会写入**的条数；表格只展示前 20 行。两者不一致时必须说出来，
        // 否则"表里只有 20 行"会被当成"这次只改 20 条"，而实际可能写进去一百多条。
        const shown = Math.min((res.items || []).length, 20);
        summaryEl.textContent = "预览命中 " + fmt.num(res.matched || 0) + " 条，已排除 "
          + fmt.num(res.excluded || 0) + " 条（清单版本 " + (res.revision ?? baseRevision) + "）"
          + (res.matched > shown ? "；下表只预览前 " + shown + " 条，确认后将写入全部 " + fmt.num(res.matched) + " 条。" : "。");
        clear(previewBox);
        const items = res.items || [];
        if (!items.length) {
          previewBox.hidden = true;
          return;
        }
        previewBox.hidden = false;
        previewBox.appendChild(el("table", { class: "table" },
          el("thead", null, el("tr", null,
            el("th", { text: "位置" }), el("th", { text: "结果" }),
            el("th", { text: "原 A" }), el("th", { text: "修改后" }))),
          el("tbody", null, items.slice(0, 20).map((it) => el("tr", null,
            el("td", { class: "mono", text: it.key || "" }),
            el("td", null, it.verdict || ""),
            el("td", null, fmt.truncate(it.A || "", 28)),
            el("td", null, fmt.truncate(it.new || "", 28))
          )))
        ));
      }).catch((err) => {
        toast(describeError(err), "error", 9000);
      });
    }

    openModal({
      title: "批量按规则校对（只写入校对清单，不直接改原书）",
      width: 780,
      body: body,
      actions: [
        { label: "取消", kind: "ghost" },
        { label: "预览匹配结果", kind: "secondary", onClick: () => { runPreview(); return false; } },
        { label: "确认写入清单", kind: "primary", onClick: () => {
            if (!lastPreview) { toast("请先点击「预览匹配结果」确认命中与排除条目", "warn"); return false; }
            if (!lastPreview.matched) { toast("没有可写入的命中条目", "warn"); return false; }
            applyRule(taskId, {
              pattern: patInp.value, replacement: repInp.value,
              exclude: excInp.value, group: grpInp.value, only: only,
              scope: scopeSel.value,
              base_revision: baseRevision, confirm: true,
              lease_token: leaseToken || undefined,
              actor: "rule:l2:" + actor,
            }).then((res) => {
              if (res && res.revision !== undefined) baseRevision = Number(res.revision) || baseRevision;
              toast("已按规则写入 " + fmt.num(res.changed || 0) + " 条到校对清单", "success");
              return loadDecisions();
            }).catch((err) => {
              toast(describeError(err), "error", 9000);
              return loadDecisions();
            });
          } }
      ]
    });
  }

  function doSubmit() {
    if (isLockedByOther()) {
      toast("校对清单当前正由他人或 AI 锁定，请等待对方结束或点击「接管编辑」", "warn", 7000);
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
    if (!updates.length) { toast("还没有可提交的校对内容", "warn"); return; }

    // 先把本地校对结果写进 decisions.json，再干跑预览——
    // 顺序不能反：预览读的是盘上的校对清单，先预览只会看到旧状态。
    const btn = submitBtn;
    btn.disabled = true;
    btn.textContent = "提交中…";
    postDecisions(taskId, updates, baseRevision, { leaseToken: leaseToken, actor: actor }).then((res) => {
      const changed = (res && res.changed) || 0;
      const skipped = (res && res.skipped) || 0;
      const errs = (res && res.errors) || [];
      if (errs.length) {
        toast("有 " + errs.length + " 条未能保存：" + String(errs[0]), "error", 9000);
      }
      if (res && res.revision !== undefined) baseRevision = Number(res.revision) || 0;
      let msg = "已提交 " + changed + " 条（跳过 " + skipped + " 条）";
      if (res && Array.isArray(res.escalated_l3) && res.escalated_l3.length) {
        msg += " · " + res.escalated_l3.length + " 条因多次修改已转交人工复核";
      }
      toast(msg, "success");
      if (res && Array.isArray(res.stop_hints) && res.stop_hints.length) {
        toast(res.stop_hints[0], "warn", 9000);
      }
      local.clear();
      return refreshThenPreview();
    }).catch((err) => {
      // 409 = 租约冲突或 revision 冲突。
      // **不清空 local**：人刚敲的几十条判定不能因为一次冲突就消失。
      const st = err && err.status;
      if (st === 409) {
        const msg = String((err && err.message) || "");
        const isLease = msg.indexOf("锁") >= 0 || msg.indexOf("租约") >= 0 || msg.indexOf("持有") >= 0;
        if (isLease) {
          leaseToken = "";
          saveLeaseToken(taskId, "");
          toast("提交失败：" + msg + "（你刚才选好的内容还保留着，等对方释放或点击「接管编辑」后可重试）", "error", 14000);
        } else {
          toast("校对清单刚被其他人或 AI 更新过，这一批尚未提交。你刚才选好的内容还保留在页面上，"
            + "已刷新为最新清单，核对后可重新提交。", "error", 14000);
        }
        return loadDecisions().then(() => { showBanner(); });
      }
      toast(describeError(err), "error", 9000);
    }).then(() => {
      if (!alive()) return;
      btn.disabled = false;
      btn.textContent = "提交校对";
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
      showPreviewModal(plan);
    });
  }

  function showPreviewModal(plan) {
    const counts = (plan && plan.counts) || {};
    const items = (plan && plan.items) || [];
    const body = [];

    body.push(el("div", { class: "pr-preview-grid" },
      el("div", { class: "pr-preview-cell is-apply" },
        el("div", { class: "pr-preview-num", text: fmt.num(counts.apply || 0) }),
        el("div", { class: "pr-preview-lbl", text: "将改动" })),
      el("div", { class: "pr-preview-cell is-already" },
        el("div", { class: "pr-preview-num", text: fmt.num(counts.already || 0) }),
        el("div", { class: "pr-preview-lbl", text: "已是目标值" })),
      el("div", { class: "pr-preview-cell is-missing" },
        el("div", { class: "pr-preview-num", text: fmt.num(counts.missing || 0) }),
        el("div", { class: "pr-preview-lbl", text: "找不到对应行" })),
      el("div", { class: "pr-preview-cell" },
        el("div", { class: "pr-preview-num", text: fmt.num(counts.skip || 0) }),
        el("div", { class: "pr-preview-lbl", text: "忽略" }))
    ));

    body.push(el("p", { class: "modal-text",
      text: "确认后会将这些修改写回识别文本，并重新生成版面、Markdown 与 EPUB 成品。写入前会自动备份原文件。" }));

    if (items.length) {
      const shown = items.slice(0, 20);
      const tbl = el("table", { class: "table" },
        el("thead", null, el("tr", null,
          el("th", { text: "位置" }), el("th", { text: "原内容" }), el("th", { text: "改后内容" }), el("th", { text: "说明" }))),
        el("tbody", null, shown.map((it) => el("tr", null,
          el("td", { class: "mono", text: it.key || "" }),
          el("td", { text: fmt.truncate(it.old || "", 34) }),
          el("td", { text: fmt.truncate(it.new || "", 34) }),
          el("td", { class: "faint", text: it.reason || "" })
        )))
      );
      body.push(el("div", { class: "pr-preview-table" }, tbl));
      if (items.length > shown.length) {
        body.push(el("p", { class: "field-hint",
          text: "仅预览前 20 条，共 " + fmt.num(items.length) + " 条。" }));
      }
    }

    openModal({
      title: "确认写回并重建成品",
      width: 780,
      body: body,
      actions: [
        { label: "取消", kind: "ghost" },
        { label: "确认写回并重建成品", kind: "primary", onClick: () => {
            doApply();
            return false;   // 保持弹窗，进度在页面顶部看
          } }
      ]
    });
  }

  function doApply() {
    applyRun(taskId, undefined, { leaseToken: leaseToken }).then((res) => {
      const jobId = (res && res.job_id) || "";
      toast("已开始写回并重建成品，正在跳转到处理进度查看日志", "success");
      ctx.navigate(taskHash(taskId) + (jobId ? "?job=" + encodeURIComponent(jobId) : ""));
    }).catch((err) => {
      toast(describeError(err), "error", 9000);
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
      const roleLabel = ls.role === "agent" ? "AI 助手" : (ls.role === "human" ? "人工" : (ls.role || "其他"));
      if (isLockedByOther()) {
        const takeBtn = el("button", { class: "btn btn-sm", type: "button",
          onclick: () => toggleLease(false) }, "接管编辑");
        rows.push(el("div", { class: "pr-banner-row pr-banner-warn" },
          el("span", { text: "🔒" }),
          el("span", null, "当前正由 ", el("b", { text: ls.owner || "—" }),
            "（" + roleLabel + "）锁定处理（有效期至 " + expStr + "），暂不能提交。"),
          takeBtn
        ));
      } else {
        const relBtn = el("button", { class: "btn btn-sm", type: "button",
          onclick: () => toggleLease(false) }, "解除锁定");
        // 持锁期间改过名时要说清楚：后端写 by 时优先用**领锁那个署名**（API.md §4），
        // 所以现在这批活还是记在旧名下。不说的话，改完名提交会发现归属没变。
        const renamed = ls.owner && ls.owner !== actor;
        rows.push(el("div", { class: "pr-banner-row pr-banner-info" },
          el("span", { text: "🔓" }),
          el("span", null, "你已锁定编辑权（" + (ls.owner || actor) + "），有效期至 " + expStr + "。"
            + (renamed ? "锁登记在旧署名下，提交会记到它名下；要改归属请先解除锁定再重新锁定。" : "")),
          relBtn
        ));
      }
    } else if (ls.expired) {
      const expStr = ls.expires ? String(ls.expires).replace("T", " ").slice(0, 16) : "—";
      rows.push(el("div", { class: "pr-banner-row pr-banner-info" },
        el("span", { text: "⏱" }),
        el("span", null, "上一位编辑者 " + (ls.owner || "—") + " 的锁定已于 " + expStr + " 过期，现在可以正常提交。")
      ));
    }
    const unloc = (data && data.unlocated) || [];
    if (unloc.length) {
      rows.push(el("div", { class: "pr-banner-row pr-banner-warn" },
        el("span", { text: "⚠" }),
        el("span", null,
          el("b", { text: fmt.num(unloc.length) }),
          " 条建议在原页找不到对应行（未定位），必须人工补真实坐标才能采纳。点左侧「未定位」查看。")));
    }
    if (!rows.length) { banner.hidden = true; return; }
    banner.hidden = false;
    rows.forEach((r) => banner.appendChild(r));
  }

  function loadDecisions() {
    const reqOnly = only;
    const seq = ++loadSeq;
    return getDecisions(taskId, reqOnly).then((doc) => {
      if (!alive() || seq !== loadSeq) return;
      data = doc || {};
      baseRevision = Number((data && data.revision) || 0);
      allFlat = buildFlat(data);
      rebuildFilteredFlat();
      if (index >= flat.length) index = 0;
      currentGroup = "全部";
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
            b.textContent = "生成中…";
            try {
              const res = await rerunStage(taskId, "decisions", { params: { from_: "all", merge: true } });
              const jid = res && res.job_id ? String(res.job_id) : "";
              toast("已开始生成校对清单，正在跳转到进度日志", "success");
              ctx.navigate(taskHash(taskId) + (jid ? "?job=" + encodeURIComponent(jid) : ""));
            } catch (err) {
              b.disabled = false;
              b.textContent = "生成校对清单 (audit/fix)";
              toast("生成失败：" + describeError(err), "error", 9000);
            }
          }
        }, "生成校对清单 (audit/fix)");
        const switchTo = (targetOnly) => {
          only = targetOnly;
          index = 0;
          currentGroup = "全部";
          wireOnlySeg();
          loadDecisions().catch((err) => toast(describeError(err), "error", 9000));
        };
        showBodyEmpty(
          emptyState(
            isMissing ? "这本书还没有校对清单" : ("「" + lbl + "」分类下没有条目"),
            isMissing
              ? "纯扫描书没有 PDF 文字层，无需跑「核对」；点击下方按钮即可汇总形近字审核（audit）、修复候选（fix）与质检异常生成校对清单。"
              : "当前「" + lbl + "」分类下没有条目（共 " + fmt.num(Number(data.total || 0))
                + " 条其他校对项），可切换回有数据的分类查看或重新汇总校对清单。",
            el("div", { class: "pr-empty-actions" },
              !isMissing && reqOnly !== "eyes" && Number(counts.eyes || 0) > 0
                ? el("button", {
                    class: "btn btn-primary", type: "button",
                    onclick: () => switchTo("eyes")
                  }, "切回字形差异 (" + fmt.num(Number(counts.eyes || 0)) + ")")
                : null,
              !isMissing && reqOnly !== "all"
                ? el("button", {
                    class: "btn", type: "button",
                    onclick: () => switchTo("all")
                  }, "查看全部 (" + fmt.num(Number(counts.all || data.total || 0)) + ")")
                : null,
              genBtn,
              el("a", { class: "btn btn-ghost", href: taskHash(taskId) }, "回到处理进度")
            )
          )
        );
        return;
      }
      showBodyPanes();
      renderAll();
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

  document.addEventListener("keydown", onKey);

  // 首屏
  clear(stage);
  stage.appendChild(skeleton(5));
  loadDecisions().catch((err) => {
    if (!alive()) return;
    clear(body);
    body.appendChild(el("div", { style: { padding: "48px" } },
      errorBar(describeError(err)),
      el("div", { class: "row-gap" },
        el("button", { class: "btn btn-primary", type: "button",
          onclick: () => { location.reload(); } }, "重试"))
    ));
  });

  // cleanup：切走页面时必须解绑键盘，否则旧页面的快捷键会继续吃掉按键
  root.__cleanup = function () {
    document.removeEventListener("keydown", onKey);
    if (es) { try { es.close(); } catch (e) { /* 忽略 */ } es = null; }
  };
  return root;
}