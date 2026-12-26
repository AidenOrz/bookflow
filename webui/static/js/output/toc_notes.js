// 成品页 · 目录树、目录未命中任务与脚注个别绑定子模块（纯 DOM 构建）。
import { el, clear, fmt, errorBar, emptyState, skeleton, openModal, toast } from "../ui.js";
import { t, translatedMap } from "../i18n.js";
import { pageUrl, describeError, saveTocOverride, saveNoteBinding, fetchPageLines } from "../api.js";
import { padPageName } from "./gallery.js";

export const NOTE_REASONS = translatedMap({
  no_body_mark: "正文无注号", ambiguous_body_mark: "正文注号歧义",
  missing_note_mark: "注文缺注号", star_page_mismatch: "星号页块数不符"
});

function smallButton(label, onclick) {
  return el("button", { type: "button", class: "btn btn-sm", onclick }, label);
}

export function renderTocPanel(tocHost, rep) {
  clear(tocHost);
  const toc = rep.toc || {};
  const tree = Array.isArray(toc.tree) ? toc.tree : [];
  const head = el("div", { class: "card-head" },
    el("h2", { class: "card-title", text: t("目录") }),
    el("span", { class: "card-sub",
      text: t("共 {total} 条 · 已匹配 {matched}", {
        total: fmt.num(toc.entries || tree.length),
        matched: fmt.num(toc.matched || 0)
      }) + (toc.source ? t(" · 来源 {src}", { src: toc.source }) : "") })
  );
  tocHost.appendChild(head);

  if (!tree.length) {
    if (!toc.unmatched?.length) {
      tocHost.appendChild(el("div", { class: "card-body" },
        emptyState(t("这本书没有目录树"), t("未生成目录结构，可能是版面分析阶段没有识别出目录页。"))));
    }
    return;
  }

  const toggleBtn = el("button", { class: "btn btn-sm btn-ghost", type: "button" }, t("全部折叠"));
  head.appendChild(el("span", { class: "spacer" }));
  head.appendChild(toggleBtn);

  const list = el("div", { class: "op-toc" });
  let collapsed = false;

  function lineFor(entry, idx) {
    const level = Math.max(1, Math.min(6, Number(entry.level) || 1));
    const score = entry.score === null || entry.score === undefined ? null : Number(entry.score);
    const low = score !== null && !isNaN(score) && score < 1;
    const pageText = entry.page === null || entry.page === undefined ? "—" : t("第 {p} 页", { p: entry.page + 1 });
    const printedText = entry.printed_page === null || entry.printed_page === undefined
      ? "" : t("（书内页 {p}）", { p: entry.printed_page });

    const row = el("div", {
      class: "op-toc-row" + (collapsed && level > 1 ? " is-hidden" : ""),
      dataset: { level: String(level) },
      style: { paddingLeft: "calc(" + (level - 1) + " * 18px)" }
    },
      el("span", { class: "op-toc-title", text: entry.title || t("（无标题）"), title: entry.title || "" }),
      el("span", { class: "op-toc-dots" }),
      el("span", { class: "op-toc-page mono", text: pageText + printedText }),
      el("span", {
        class: "op-toc-score" + (low ? " is-low" : ""),
        title: low ? t("目录标题与正文的匹配度偏低，建议人工核对") : t("目录标题与正文的匹配度"),
        text: score === null || isNaN(score) ? "—" : score.toFixed(2)
      })
    );
    row.dataset.idx = String(idx);
    return row;
  }

  function paint() {
    clear(list);
    tree.forEach((entry, idx) => list.appendChild(lineFor(entry, idx)));
  }
  paint();

  toggleBtn.addEventListener("click", () => {
    collapsed = !collapsed;
    toggleBtn.textContent = collapsed ? t("全部展开") : t("全部折叠");
    paint();
  });

  tocHost.appendChild(list);
  tocHost.appendChild(el("div", { class: "card-foot" },
    el("span", { class: "faint xs",
      text: t("匹配度低于 1 的条目会高亮提示，表示目录标题与正文位置不完全一致。") })));
}

export function renderTocTasks(tocTasks, taskId, toc) {
  const tasks = new Map((toc.unmatched || []).map(e => [e.ei, e]));
  const overrides = new Map((toc.overrides || []).map(o => [o.ei, o]));
  for (const [ei, o] of overrides) {
    if (!tasks.has(ei)) {
      const hit = (toc.tree || []).find(m => m.title === (o.title || o.orig_title));
      tasks.set(ei, { ei, title: o.orig_title, level: o.level, ...hit });
    }
  }
  const scroll = tocTasks.lastElementChild?.scrollTop || 0;
  clear(tocTasks);
  if (!tasks.size) return;
  const list = el("div", { class: "op-tasks" });
  tocTasks.append(el("h3", { class: "op-task-heading" }, t("未命中条目（可处理任务）")), list);
  for (const [ei, entry] of tasks) {
    const o = overrides.get(ei);
    const orig = o?.orig_title || entry.title || "";
    const status = !o ? t("未命中") : o.action === "bind" ? t("已绑定到第 {p} 页", { p: o.page })
      : o.action === "rename" ? t("已改名：{title}", { title: o.title }) : t("已保留未命中");
    async function save(action, fields) {
      try {
        const body = { ei, orig_title: orig, action, ...fields };
        if (entry.level >= 1) body.level = entry.level;
        const result = await saveTocOverride(taskId, body);
        toc.overrides = result.items;
        renderTocTasks(tocTasks, taskId, toc);
        toast(t("已保存，点击重新生成成品生效"), "success");
        return true;
      } catch (err) { toast(describeError(err), "error"); }
    }
    function rename() {
      const input = el("input", { class: "input", value: o?.title || orig, "aria-label": t("新标题") });
      openModal({ title: t("改标题"), body: input, actions: [
        { label: t("取消") }, { label: t("保存"), kind: "primary", onClick(modal) {
          const title = input.value.trim();
          const request = o?.action === "bind" ? save("bind", { page: o.page, y0: o.y0, title })
            : save("rename", { title });
          request.then(ok => { if (ok) modal.close(); });
          return false;
        } }
      ] });
    }
    list.appendChild(el("div", { class: "op-task" },
      el("div", { class: "op-task-line" },
        el("span", { class: "muted" }, t("L{lv} · 印刷页 {p}", { lv: entry.level || 1, p: entry.printed_page ?? "—" })),
        el("strong", { class: "op-task-text" }, (o?.action === "bind" && o.title) || orig || t("目录项 {n}", { n: ei + 1 })),
        el("span", { class: "badge " + (o ? "badge-neutral" : "badge-warn") }, status),
        smallButton(t("改标题"), rename),
        smallButton(t("保留未命中"), () => save("keep_unmatched")),
        o && smallButton(t("撤销"), () => save("clear"))),
      (entry.candidates || []).slice(0, 3).map(c => el("div", { class: "op-task-line" },
        el("span", { class: "muted xs" }, c.why), el("span", { class: "op-task-text" }, c.text),
        smallButton(t("绑定第 {p} 页", { p: c.page }), () => save("bind", { page: c.page, y0: c.y0, ...(o?.title ? { title: o.title } : {}) }))))));
  }
  list.scrollTop = scroll;
}

export function bindNoteModal(taskId, it, pages, save) {
  let curPage = it.page;
  let selected = null;
  const image = el("img", { alt: t("原页图") });
  const lines = el("div", { class: "op-bind-lines" });
  const label = el("strong");
  const prev = smallButton(t("上一页"), () => showPage(curPage - 1));
  const home = smallButton(t("本页"), () => showPage(it.page));
  const next = smallButton(t("下一页"), () => showPage(curPage + 1));
  const anchor = el("input", { class: "input", placeholder: t("行内原文片段，留空默认插在行尾") });
  const submit = el("button", { type: "button", class: "btn btn-primary", disabled: true,
    onclick: async () => {
      submit.disabled = true;
      const ok = await save({ action: "bind", key: it.key, page: it.page, mark: it.mark,
        text_prefix: it.text.replace(/\s/g, "").slice(0, 24), body_page: curPage,
        body_y0: selected.y0, after_text: anchor.value.trim() });
      if (ok) modal.close();
      else submit.disabled = !selected;
    } }, t("保存绑定"));
  const modal = openModal({ title: t("绑定为弹窗"), width: 1100, hideFoot: true,
    body: el("div", { class: "op-bind" },
      el("div", { class: "op-bind-page" },
        el("div", { class: "op-task-line" }, prev, home, next, label),
        el("div", { class: "op-bind-image" }, image)),
      el("div", { class: "op-bind-target" },
        el("div", { class: "op-bind-note" }, t("第 {p} 页", { p: it.page }) + ` ${it.mark} ${it.text}`),
        el("strong", {}, t("选择正文行")), lines,
        el("label", {}, t("插入位置锚点"), anchor),
        el("div", { class: "op-task-line" }, smallButton(t("取消"), () => modal.close()), submit))) });

  async function showPage(page) {
    curPage = page;
    selected = null;
    submit.disabled = true;
    anchor.value = "";
    prev.disabled = page <= 1;
    next.disabled = !!pages && page >= pages;
    label.textContent = t("PDF 第 {p} 页", { p: page });
    const name = padPageName(page);
    image.src = pageUrl(taskId, name);
    clear(lines).appendChild(skeleton(4));
    try {
      const data = await fetchPageLines(taskId, name);
      if (curPage !== page) return;
      clear(lines);
      for (const line of data.lines) {
        if (!line.text || line.y0 == null || ["footnote", "vision_footnote", "footer", "page_footer",
            "header", "page_header", "number", "page_number"].includes(line.region)) continue;
        const btn = el("button", { type: "button", class: "op-bind-line", "aria-pressed": "false",
          onclick: () => {
            lines.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
            btn.setAttribute("aria-pressed", "true");
            selected = line;
            submit.disabled = false;
          } }, line.text);
        lines.appendChild(btn);
      }
      if (!lines.firstChild) lines.textContent = t("本页没有可选正文行");
    } catch (err) {
      if (curPage === page) clear(lines).appendChild(errorBar(describeError(err)));
    }
  }
  showPage(it.page);
}

export function renderNotesPanel(notesHost, taskId, rep, qaKindLabels) {
  const notes = rep.notes || {};
  const bindings = new Map((notes.bindings || []).map(b => [b.key, b]));
  const detail = notes.orphan_detail || [];
  const broken = notes.broken || [];
  const scroll = notesHost.querySelector(".op-tasks")?.scrollTop || 0;
  clear(notesHost);
  notesHost.hidden = !notes.total && !bindings.size && !detail.length && !broken.length;
  if (notesHost.hidden) return;
  const list = el("div", { class: "op-tasks" });
  if (broken.length) {
    list.appendChild(el("div", { class: "op-notes-broken" },
      el("strong", null, t("引用/定义不闭合")),
      broken.map(b => el("div", { class: "op-task-line" },
        el("span", { class: "badge badge-danger" }, qaKindLabels[b.kind] || b.kind),
        el("span", { class: "mono" }, t("注号 {id}", { id: b.id })),
        el("span", { class: "op-task-text" }, b.snippet)))));
  }
  const counts = notes.orphan_by_reason || {};
  notesHost.append(el("div", { class: "card-head" },
    el("h2", { class: "card-title" }, t("脚注关联与个别绑定")),
    el("span", { class: "card-sub" }, t("已关联 {linked} · 未关联 {orphan}", { linked: notes.linked || 0, orphan: notes.orphan || 0 }))),
    el("div", { class: "op-reasons" }, Object.entries(NOTE_REASONS).map(([key, name]) =>
      el("span", { class: "badge " + (counts[key] ? "badge-warn" : "badge-neutral") },
        name + " " + (counts[key] ?? "—"))),
      notes.orphan && !detail.length ? el("span", { class: "muted" }, t("重新生成成品后可查看明细")) : null), list);

  async function save(data) {
    try {
      const result = await saveNoteBinding(taskId, data);
      notes.bindings = result.items;
      renderNotesPanel(notesHost, taskId, rep, qaKindLabels);
      toast(t("已保存，点击重新生成成品生效"), "success");
      return true;
    } catch (err) { toast(describeError(err), "error"); }
  }

  function row(it, binding) {
    const text = it.text || it.text_prefix || it.key;
    return el("div", { class: "op-task op-task-line" },
      el("span", { class: "muted" }, t("PDF 第 {p} 页 · {mark}", { p: it.page ?? "—", mark: it.mark || t("无注号") })),
      el("span", { class: "op-task-text", title: text }, text.length > 90 ? text.slice(0, 90) + "…" : text),
      it.reason && el("span", { class: "badge badge-warn" }, NOTE_REASONS[it.reason]),
      binding && el("span", { class: "badge badge-accent" }, t("已绑定至第 {p} 页", { p: binding.body_page })),
      binding ? smallButton(t("解除绑定"), () => save({ action: "unbind", key: it.key }))
        : smallButton(t("绑定为弹窗"), () => bindNoteModal(taskId, it, rep.pages, save)));
  }
  for (const it of detail) {
    list.appendChild(row(it, bindings.get(it.key)));
    bindings.delete(it.key);
  }
  for (const b of bindings.values()) list.appendChild(row(b, b));
  list.scrollTop = scroll;
}
