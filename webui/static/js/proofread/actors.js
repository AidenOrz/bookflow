// 校对者身份、租约校验与筛选标签纯函数模块。
// 纯函数在顶层不访问 DOM / localStorage，供 proofread.js 与 tests/test_webui_js.py 共用。

import { t, translatedMap } from "../i18n.js";

const ACTOR_STORE_KEY = "bookflow.actors.v1";
const LEGACY_ACTOR_KEY = "bookflow.actor";
export const DEFAULT_ACTOR_PROFILE = { id: "default-human", name: "校对", kind: "human" };

export function normalizeActorKind(kind) {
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

export function actorKindLabel(kind) {
  return kind === "agent" ? t("AI 助手") : t("人工");
}

export function formatActorBtnLabel(profile) {
  const p = profile || DEFAULT_ACTOR_PROFILE;
  const suffix = p.kind === "agent" ? t("（AI）") : "";
  return t("校对者：{name}", { name: p.name + suffix });
}

export function genActorId() {
  return "p-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 6);
}

export function normalizeActorStore(raw) {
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

export function getActiveProfile(store) {
  const s = store && Array.isArray(store.items) && store.items.length
    ? store
    : { activeId: DEFAULT_ACTOR_PROFILE.id, items: [DEFAULT_ACTOR_PROFILE] };
  return s.items.find((p) => p.id === s.activeId) || s.items[0];
}

export function loadActorStore() {
  try {
    const raw = localStorage.getItem(ACTOR_STORE_KEY);
    if (raw) return normalizeActorStore(JSON.parse(raw));
  } catch (e) { /* 隐私模式或损坏数据忽略 */ }
  return normalizeActorStore(null);
}

export function saveActorStore(store) {
  const norm = normalizeActorStore(store);
  try {
    localStorage.setItem(ACTOR_STORE_KEY, JSON.stringify(norm));
    localStorage.setItem(LEGACY_ACTOR_KEY, actorStringOf(getActiveProfile(norm)));
  } catch (e) { /* 忽略 */ }
  return norm;
}

export function loadLeaseToken(runId) {
  try { return sessionStorage.getItem("bookflow.lease." + runId) || ""; }
  catch (e) { return ""; }
}

export function saveLeaseToken(runId, tok) {
  try {
    if (tok) sessionStorage.setItem("bookflow.lease." + runId, tok);
    else sessionStorage.removeItem("bookflow.lease." + runId);
  } catch (e) { /* 忽略 */ }
}

// 分类过滤标签：导出供测试和空态提示统一使用
const ONLY_LABELS = translatedMap({ eyes: "字形差异", noise: "标点空白", all: "全部" });
export function onlyLabel(only) {
  return ONLY_LABELS[only] || String(only || t("全部"));
}

// 任务 id 可能含斜杠，逐段编码
export function taskHash(id, view) {
  const parts = String(id || "").split("/").map(encodeURIComponent).join("/");
  return "#/task/" + parts + (view ? "/" + view : "");
}
