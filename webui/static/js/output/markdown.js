// 成品页 · Markdown 预览子模块（纯 DOM 构建）。
import { el, clear, fmt, errorBar, emptyState, skeleton } from "../ui.js";
import { t } from "../i18n.js";
import { getMarkdown, describeError } from "../api.js";

export const MD_HEAD_LINES = 200;

export function appendInlineMd(parent, text) {
  const s = String(text || "");
  const rx = /(\[\^[^\]]+\]|`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*)/g;
  let last = 0;
  let m;
  while ((m = rx.exec(s)) !== null) {
    if (m.index > last) parent.appendChild(document.createTextNode(s.slice(last, m.index)));
    const tok = m[0];
    if (tok.slice(0, 2) === "[^") {
      parent.appendChild(el("sup", { class: "op-md-fnref", text: "[" + tok.slice(2, -1) + "]" }));
    } else if (tok.charAt(0) === "`") {
      parent.appendChild(el("code", { class: "op-md-inline-code", text: tok.slice(1, -1) }));
    } else if (tok.slice(0, 2) === "**") {
      parent.appendChild(el("strong", { text: tok.slice(2, -2) }));
    } else if (tok.charAt(0) === "*") {
      parent.appendChild(el("em", { text: tok.slice(1, -1) }));
    }
    last = rx.lastIndex;
  }
  if (last < s.length) parent.appendChild(document.createTextNode(s.slice(last)));
}

export function renderSafeMarkdown(mdText, taskId) {
  const frag = document.createDocumentFragment();
  const lines = String(mdText || "").split("\n");
  let i = 0;

  function isTableRow(ln) {
    const t = ln.trim();
    return t.length >= 3 && t.charAt(0) === "|" && t.indexOf("|", 1) > 0;
  }
  function isSepRow(ln) {
    return /^\|(?:\s*:?-+:?\s*\|)+\s*$/.test(ln.trim());
  }
  function splitCells(ln) {
    let t = ln.trim();
    if (t.charAt(0) === "|") t = t.slice(1);
    if (t.charAt(t.length - 1) === "|") t = t.slice(0, -1);
    return t.split("|").map((c) => c.trim());
  }

  while (i < lines.length) {
    const raw = lines[i];
    const trimmed = raw.trim();
    if (!trimmed) { i++; continue; }

    // 代码块
    if (trimmed.slice(0, 3) === "```") {
      const codeLines = [];
      i++;
      while (i < lines.length && lines[i].trim().slice(0, 3) !== "```") {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      frag.appendChild(el("pre", { class: "op-md-code", text: codeLines.join("\n") }));
      continue;
    }

    // 标题
    const hm = /^(#{1,6})\s+(.+)$/.exec(trimmed);
    if (hm) {
      const h = el("h" + hm[1].length, { class: "op-md-h" });
      appendInlineMd(h, hm[2]);
      frag.appendChild(h);
      i++;
      continue;
    }

    // 分割线
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      frag.appendChild(el("hr", { class: "op-md-hr" }));
      i++;
      continue;
    }

    // 图片 ![caption](images/name.png)
    const im = /^!\[([^\]]*)\]\(([^)\s]+)\)\s*$/.exec(trimmed);
    if (im) {
      const cap = im[1] || "";
      const ref = im[2] || "";
      const name = ref.split("/").pop() || ref;
      const src = "/api/runs/" + encodeURIComponent(taskId) + "/images?name=" + encodeURIComponent(name);
      const fig = el("figure", { class: "op-md-fig" },
        el("img", { src: src, alt: cap || name, loading: "lazy" }),
        cap ? el("figcaption", { text: cap }) : null
      );
      frag.appendChild(fig);
      i++;
      continue;
    }

    // 脚注定义 [^id]: ...
    const fnm = /^\[\^([^\]]+)\]:\s*(.*)$/.exec(trimmed);
    if (fnm) {
      const parts = [fnm[2]];
      i++;
      while (i < lines.length && (/^(?:\s{2,}|\t)/.test(lines[i]) || (!lines[i].trim() && i + 1 < lines.length && /^(?:\s{2,}|\t)/.test(lines[i + 1])))) {
        if (lines[i].trim()) parts.push(lines[i].trim());
        i++;
      }
      const aside = el("aside", { class: "op-md-fndef" },
        el("span", { class: "badge badge-neutral mono", text: t("注 {id}", { id: fnm[1] }) }),
        " "
      );
      appendInlineMd(aside, parts.join(" "));
      frag.appendChild(aside);
      continue;
    }

    // Markdown 表格
    if (isTableRow(raw)) {
      const rows = [];
      while (i < lines.length && isTableRow(lines[i])) {
        rows.push(lines[i]);
        i++;
      }
      const tbl = el("table", { class: "table op-md-table" });
      let bodyStart = 0;
      if (rows.length >= 2 && isSepRow(rows[1])) {
        const thead = el("thead");
        const tr = el("tr");
        splitCells(rows[0]).forEach((c) => {
          const th = el("th");
          appendInlineMd(th, c);
          tr.appendChild(th);
        });
        thead.appendChild(tr);
        tbl.appendChild(thead);
        bodyStart = 2;
      }
      const tbody = el("tbody");
      for (let r = bodyStart; r < rows.length; r++) {
        if (isSepRow(rows[r])) continue;
        const tr = el("tr");
        splitCells(rows[r]).forEach((c) => {
          const td = el("td");
          appendInlineMd(td, c);
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      }
      tbl.appendChild(tbody);
      frag.appendChild(el("div", { class: "op-md-table-wrap" }, tbl));
      continue;
    }

    // 引用
    if (trimmed.charAt(0) === ">") {
      const qLines = [];
      while (i < lines.length && lines[i].trim().charAt(0) === ">") {
        qLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i++;
      }
      const bq = el("blockquote", { class: "op-md-quote" });
      appendInlineMd(bq, qLines.join(" "));
      frag.appendChild(bq);
      continue;
    }

    // 普通段落
    const pLines = [];
    while (i < lines.length) {
      const t = lines[i].trim();
      if (!t || t.slice(0, 3) === "```" || /^#{1,6}\s+/.test(t) || /^!\[([^\]]*)\]\(([^)\s]+)\)\s*$/.test(t)
          || /^\[\^([^\]]+)\]:/.test(t) || isTableRow(lines[i]) || t.charAt(0) === ">"
          || /^(?:-{3,}|\*{3,}|_{3,})$/.test(t)) {
        break;
      }
      pLines.push(t);
      i++;
    }
    const p = el("p", { class: "op-md-p" });
    appendInlineMd(p, pLines.join(""));
    frag.appendChild(p);
  }

  return frag;
}

export function renderMarkdownPanel(mdHost, taskId, alive) {
  clear(mdHost);
  let showAll = false;
  let viewMode = "preview";   // "preview" | "source"
  let text = "";
  const pre = el("pre", { class: "op-md" });
  const rendered = el("article", { class: "op-md-rendered" });
  const info = el("span", { class: "card-sub", text: "" });
  const modeSeg = el("div", { class: "segmented" });
  const toggle = el("button", { class: "btn btn-sm", type: "button", hidden: true }, t("全部"));

  function wireModeSeg() {
    clear(modeSeg);
    [["preview", "排版预览"], ["source", "源码"]].forEach(([m, lbl]) => {
      modeSeg.appendChild(el("button", {
        type: "button", class: viewMode === m ? "active" : "",
        onclick: () => {
          if (viewMode === m) return;
          viewMode = m;
          wireModeSeg();
          if (text) paint();
        }
      }, t(lbl)));
    });
  }
  wireModeSeg();

  mdHost.appendChild(el("div", { class: "card-head" },
    el("h2", { class: "card-title", text: t("Markdown 预览") }),
    info,
    el("span", { class: "spacer" }),
    modeSeg,
    toggle
  ));
  const scroll = el("div", { class: "op-md-scroll" });
  mdHost.appendChild(scroll);

  function paint() {
    const lines = text.split("\n");
    const shown = showAll ? lines : lines.slice(0, MD_HEAD_LINES);
    const snippet = shown.join("\n");
    info.textContent = t("book.md · 共 {total} 行，当前显示前 {shown} 行", {
      total: fmt.num(lines.length),
      shown: fmt.num(shown.length)
    });
    toggle.hidden = lines.length <= MD_HEAD_LINES;
    toggle.textContent = showAll ? t("只看前 200 行") : t("全部（可能很慢）");
    clear(scroll);
    if (viewMode === "source") {
      pre.textContent = snippet;
      scroll.appendChild(pre);
    } else {
      clear(rendered);
      rendered.appendChild(renderSafeMarkdown(snippet, taskId));
      scroll.appendChild(rendered);
    }
  }

  toggle.addEventListener("click", () => { showAll = !showAll; paint(); });

  clear(scroll);
  scroll.appendChild(skeleton(6));
  getMarkdown(taskId, "book.md").then((raw) => {
    if (!alive()) return;
    text = raw === null || raw === undefined ? "" : String(raw);
    if (!text) {
      clear(scroll).appendChild(el("div", { class: "card-body" },
        emptyState(t("没有 Markdown 正文"), t("book.md 是空的，或者还没有生成。"))));
      return;
    }
    paint();
  }).catch((err) => {
    if (!alive()) return;
    clear(scroll);
    scroll.appendChild(el("div", { class: "card-body" },
      errorBar(t("Markdown 读取失败：{msg}", { msg: describeError(err) })),
      el("div", { class: "row-gap", style: { marginTop: "12px" } },
        el("button", { class: "btn", type: "button", onclick: () => renderMarkdownPanel(mdHost, taskId, alive) }, t("重试")))));
  });
}
