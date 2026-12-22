// 校对页字符差异高亮与引擎来源文案辅助函数。
import { el } from "../ui.js";

// 本地未提交状态标签：key -> {verdict, replacement}
// verdict: "" 未判定 / "A" / "B" / "C" / "?"
export const VERDICT_LABEL = { A: "采用 A", B: "采用 B", C: "自行输入", "?": "跳过" };

export function opClass(op) {
  if (op === "replace") return "d-replace";
  if (op === "insert") return "d-insert";
  if (op === "delete") return "d-delete";
  return "d-equal";
}

export function hasCandidateB(item) {
  return !!(item && typeof item.B === "string" && item.B.length > 0);
}

export function shouldHighlightDiff(item) {
  return !!(item && typeof item.A === "string" && item.A.length > 0
    && hasCandidateB(item)
    && Array.isArray(item.diff) && item.diff.length > 0);
}

// 渲染一侧**完整文本**，并把差异区间高亮。
// 注意：后端 diff[] 只带差异片段（i1/i2 是它在 A 里的下标，j1/j2 是 B 里的），
// 不含中间的相同文字。所以不能「只渲染 diff」——那样一行只显示被换掉的那个字
// （实测就是这么渲染成 A="已" / B="己" 的）。必须用它当**区间标注**，套在全文上。
export function renderDiffSide(diff, side, fullText) {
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

export function plainSide(text) {
  return document.createTextNode(text === null || text === undefined ? "" : String(text));
}

export function engineName(ident) {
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
  const pkeys = Object.keys(prods);
  if (!pkeys.length) return "";
  pkeys.sort((x, y) => (prods[y] || 0) - (prods[x] || 0));
  // producer 的 key 是「名字 版本」，界面只留名字（版本太细，放不下也没用）
  return String(pkeys[0]).split(" ")[0];
}

// 两侧引擎的简短说明（来自 decisions.source，由 disagree.py 落盘）。
// 拿不到就返回空串——老裁决表没有这个字段，不能因此让整栏显示成「未知」。
export function engineCaption(data) {
  const src = (data && data.source) || {};
  const a = src.a || "";
  const b = src.b || "";
  if (!a && !b) return "";
  const ea = engineName(src.a_engine);
  const eb = engineName(src.b_engine);
  const left = ea || a;
  const right = eb || b;
  if (left && !right) return "来源 " + left;
  return "A 侧 " + (left || "?") + " ｜ B 侧 " + (right || "?");
}
