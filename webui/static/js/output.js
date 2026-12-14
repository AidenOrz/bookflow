// 成品（#/task/:id/output）。
// 契约见 webui/API.md §5：report / markdown / manifest / epub。
// 设计见 docs/UI-DESIGN.md §4.5。术语：成品、任务、校对、执行。
import { el, clear, fmt, errorBar, emptyState, skeleton, openModal, toast,
         STAGES, STAGE_LABELS, STATUS_LABELS, statusClass } from "./ui.js";
import { getReport, getMarkdown, getManifest, getRunFigures, getEpubContext, epubUrl, pageUrl, describeError,
         saveTocOverride, saveNoteBinding, fetchPageLines, rerunStage, openJobStream } from "./api.js";
import { paramLabel, formatParamValue } from "./params.js";

// 任务 id 可能含斜杠，逐段编码
export function taskHash(id, view) {
  const parts = String(id || "").split("/").map(encodeURIComponent).join("/");
  return "#/task/" + parts + (view ? "/" + view : "");
}

const MD_HEAD_LINES = 200;
const NOTE_REASONS = {
  no_body_mark: "正文无注号", ambiguous_body_mark: "正文注号歧义",
  missing_note_mark: "注文缺注号", star_page_mismatch: "星号页块数不符"
};

function smallButton(label, onclick) {
  return el("button", { type: "button", class: "btn btn-sm", onclick }, label);
}

const QA_LEVEL = {
  error: { label: "错误", cls: "badge-danger" },
  warn: { label: "警告", cls: "badge-warn" },
  info: { label: "提示", cls: "badge-neutral" }
};

// 质检问题的类型名 -> 人话。键是**稳定枚举**（后端 qa.py 的代码名），
// 值与 docs/AGENT_CONTRACT.md 的 problems.kind 用词对齐，两边不各起一套名字。
// 缺项时直接显示原代码名，不隐藏——一个没人认得的类型也比一行空白好。
const QA_KIND_LABELS = {
  EMPTY_PAGE: "整页无文字", SPARSE_PAGE: "页面过空", SHORT_LINE: "可疑短行",
  LOW_SCORE: "低可信度行", SHORT_PARA: "过短段落", NO_END_PUNCT: "段末无标点",
  DUP_PARA: "重复段落", 断句被切开: "段落被页尾切开", 疑似连读: "疑似两段连读",
  FN_NO_DEF: "脚注缺定义", FN_NO_REF: "脚注缺引用", FN_DUP_REF: "脚注重复引用",
  DASH_SUSPECT: "疑似破折号误识"
};



function qaBadge(level) {
  const cfg = QA_LEVEL[level] || QA_LEVEL.info;
  return el("span", { class: "badge " + cfg.cls, text: cfg.label });
}

function statCard(label, value, sub) {
  return el("div", { class: "card op-stat" },
    el("div", { class: "op-stat-value", text: value }),
    el("div", { class: "op-stat-label", text: label }),
    sub ? el("div", { class: "op-stat-sub", text: sub }) : null
  );
}

const FIG_KIND_LABELS = {
  fig: "插图",
  tbl_img: "表格图片",
  tbl_text: "文本表格"
};

function padPageName(page) {
  const n = Number(page);
  if (!n || isNaN(n)) return "";
  const s = String(Math.floor(n));
  return "p-" + (s.length >= 3 ? s : ("000" + s).slice(-3)) + ".png";
}

function appendInlineMd(parent, text) {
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

function renderSafeMarkdown(mdText, taskId) {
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
        el("span", { class: "badge badge-neutral mono", text: "注 " + fnm[1] }),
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

export function mount(ctx) {
  const taskId = ctx.params.id;
  const task = ctx.findRun(taskId);
  const title = (task && task.title) || taskId;
  const backHash = taskHash(taskId);

  const root = el("div", { class: "view view-output" });
  let alive = () => ctx.alive();

  // ---------- 顶部 ----------
  const fileName = (task && task.epub_name) || "";
  const headSub = el("div", { class: "page-sub", text: "成品是这本书的交付物。" });
  const downloadBtn = el("a", {
    class: "btn btn-primary btn-lg", href: epubUrl(taskId), download: fileName || "book.epub"
  }, "下载 EPUB");
  const headTitle = el("h1", { class: "page-title", text: title });

  const head = el("div", { class: "page-head op-head" },
    el("div", { class: "op-head-main" },
      el("div", { class: "op-head-title" }, headTitle,
        el("span", { class: "chip", text: taskId })),
      headSub
    ),
    el("div", { class: "page-head-actions op-head-actions" },
      el("a", { class: "btn", href: backHash }, "回到处理进度"),
      downloadBtn
    )
  );
  root.appendChild(head);

  const body = el("div", { class: "op-body" });
  root.appendChild(body);

  // ---------- 没有成品 ----------
  if (!task || !task.has_epub) {
    downloadBtn.setAttribute("hidden", "");
    headSub.textContent = task ? "这本书还没有成品。" : "找不到这个任务。";
    clear(body).appendChild(el("section", { class: "card" },
      el("div", { class: "card-body op-empty" },
        task
          ? emptyState("这本书还没有成品，请先完成审核与成品阶段",
              "成品阶段（EPUB）跑完后，这里会出现下载入口、目录树、质检问题与执行记录。",
              el("div", { class: "op-empty-actions" },
                el("a", { class: "btn btn-primary", href: backHash }, "回到处理进度")))
          : emptyState("找不到这个任务",
              "任务 " + taskId + " 不在当前工作目录下。可能是目录被移动，或者状态还没刷新。",
              el("div", { class: "op-empty-actions" },
                el("a", { class: "btn btn-primary", href: "#/tasks" }, "回到任务列表")))
      )));
    return root;
  }

  // ---------- EPUB 条 ----------
  const rebuild = el("button", { type: "button", class: "btn", onclick: rebuildOutput }, "重新生成成品");
  const epubBar = el("section", { class: "card op-epub" },
    el("div", { class: "op-epub-main" },
      el("span", { class: "op-epub-icon", text: "EPUB" }),
      el("div", { class: "op-epub-text" },
        el("div", { class: "op-epub-name mono", text: fileName || "（未命名成品）" }),
        el("div", { class: "op-epub-sub faint", text: "点击右侧按钮下载到本地" })
      )
    ),
    el("div", { class: "op-epub-actions" },
      rebuild,
      el("a", { class: "btn btn-primary", href: epubUrl(taskId), download: fileName || "book.epub" },
        "下载 EPUB")
    )
  );
  body.appendChild(epubBar);

  // ---------- 统计卡 ----------
  const statsHost = el("div", { class: "op-stats" });
  body.appendChild(statsHost);

  // ---------- 目录树 ----------
  const tocHost = el("section", { class: "card op-card" });
  body.appendChild(tocHost);
  const tocTasks = el("div");
  const notesHost = el("section", { class: "card op-card", hidden: true });
  body.appendChild(notesHost);

  // ---------- 图示与表格画廊 ----------
  const figuresHost = el("section", { class: "card op-card" });
  body.appendChild(figuresHost);

  // ---------- 质检问题 ----------
  const qaHost = el("section", { class: "card op-card" });
  body.appendChild(qaHost);

  // ---------- 执行记录 ----------
  const manifestHost = el("section", { class: "card op-card" });
  body.appendChild(manifestHost);

  // ---------- Markdown 预览 ----------
  const mdHost = el("section", { class: "card op-card" });
  body.appendChild(mdHost);

  // ============ 渲染：统计卡 ============
  function renderStats(rep) {
    clear(statsHost);
    const notes = rep.notes || {};
    const figures = rep.figures || {};
    statsHost.appendChild(statCard("页数", fmt.num(rep.pages), "整本书的页数"));
    statsHost.appendChild(statCard("汉字数", fmt.num(rep.cjk_chars), "正文汉字总量"));
    statsHost.appendChild(statCard("脚注",
      fmt.num(notes.total),
      "已关联 " + fmt.num(notes.linked || 0) + " · 孤立 " + fmt.num(notes.orphan || 0)));
    statsHost.appendChild(statCard("插图", fmt.num(figures.made),
      figures.files ? "图片文件 " + fmt.num(figures.files) + " 个" : "已生成的插图数量"));
  }

  // ============ 渲染：目录树 ============
  function renderToc(rep) {
    clear(tocHost);
    const toc = rep.toc || {};
    const tree = Array.isArray(toc.tree) ? toc.tree : [];
    const head = el("div", { class: "card-head" },
      el("h2", { class: "card-title", text: "目录" }),
      el("span", { class: "card-sub",
        text: "共 " + fmt.num(toc.entries || tree.length) + " 条 · 已匹配 " + fmt.num(toc.matched || 0)
          + (toc.source ? " · 来源 " + toc.source : "") })
    );
    tocHost.appendChild(head);

    if (!tree.length) {
      if (!toc.unmatched?.length) {
        tocHost.appendChild(el("div", { class: "card-body" },
          emptyState("这本书没有目录树", "未生成目录结构，可能是版面分析阶段没有识别出目录页。")));
      }
      return;
    }

    const toggleBtn = el("button", { class: "btn btn-sm btn-ghost", type: "button" }, "全部折叠");
    head.appendChild(el("span", { class: "spacer" }));
    head.appendChild(toggleBtn);

    const list = el("div", { class: "op-toc" });
    let collapsed = false;

    function lineFor(entry, idx) {
      const level = Math.max(1, Math.min(6, Number(entry.level) || 1));
      const score = entry.score === null || entry.score === undefined ? null : Number(entry.score);
      const low = score !== null && !isNaN(score) && score < 1;
      const pageText = entry.page === null || entry.page === undefined ? "—" : "第 " + (entry.page + 1) + " 页";
      const printedText = entry.printed_page === null || entry.printed_page === undefined
        ? "" : "（书内页 " + entry.printed_page + "）";

      const row = el("div", {
        class: "op-toc-row" + (collapsed && level > 1 ? " is-hidden" : ""),
        dataset: { level: String(level) },
        style: { paddingLeft: "calc(" + (level - 1) + " * 18px)" }
      },
        el("span", { class: "op-toc-title", text: entry.title || "（无标题）", title: entry.title || "" }),
        el("span", { class: "op-toc-dots" }),
        el("span", { class: "op-toc-page mono", text: pageText + printedText }),
        el("span", {
          class: "op-toc-score" + (low ? " is-low" : ""),
          title: low ? "目录标题与正文的匹配度偏低，建议人工核对" : "目录标题与正文的匹配度",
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
      toggleBtn.textContent = collapsed ? "全部展开" : "全部折叠";
      paint();
    });

    tocHost.appendChild(list);
    tocHost.appendChild(el("div", { class: "card-foot" },
      el("span", { class: "faint xs",
        text: "匹配度低于 1 的条目会高亮提示，表示目录标题与正文位置不完全一致。" })));
  }

  async function rebuildOutput() {
    rebuild.disabled = true;
    try {
      for (const stage of ["md", "epub"]) {
        rebuild.textContent = stage === "md" ? "正在生成正文…" : "正在生成 EPUB…";
        const { job_id } = await rerunStage(taskId, stage);
        await new Promise((resolve, reject) => {
          const stream = openJobStream(job_id, {
            job(result) {
              stream.close();
              if (result && result.status === "done" && result.rc === 0) resolve();
              else reject(new Error(stage + " 生成失败"));
            },
            error() {
              stream.close();
              reject(new Error("作业连接中断，请在处理进度中查看结果"));
            }
          });
        });
      }
      if (alive()) {
        toast("成品已重新生成", "success");
        loadReport();
        renderMarkdown();
        loadManifest();
      }
    } catch (err) {
      toast(describeError(err), "error");
    } finally {
      rebuild.textContent = "重新生成成品";
      rebuild.disabled = false;
    }
  }

  function renderTocTasks(toc) {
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
    tocTasks.append(el("h3", { class: "op-task-heading" }, "未命中条目（可处理任务）"), list);
    for (const [ei, entry] of tasks) {
      const o = overrides.get(ei);
      const orig = o?.orig_title || entry.title || "";
      const status = !o ? "未命中" : o.action === "bind" ? `已绑定到第 ${o.page} 页`
        : o.action === "rename" ? "已改名：" + o.title : "已保留未命中";
      async function save(action, fields) {
        try {
          const body = { ei, orig_title: orig, action, ...fields };
          if (entry.level >= 1) body.level = entry.level;
          const result = await saveTocOverride(taskId, body);
          toc.overrides = result.items;
          renderTocTasks(toc);
          toast("已保存，点击重新生成成品生效", "success");
          return true;
        } catch (err) { toast(describeError(err), "error"); }
      }
      function rename() {
        const input = el("input", { class: "input", value: o?.title || orig, "aria-label": "新标题" });
        openModal({ title: "改标题", body: input, actions: [
          { label: "取消" }, { label: "保存", kind: "primary", onClick(modal) {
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
          el("span", { class: "muted" }, `L${entry.level || 1} · 印刷页 ${entry.printed_page ?? "—"}`),
          el("strong", { class: "op-task-text" }, (o?.action === "bind" && o.title) || orig || `目录项 ${ei + 1}`),
          el("span", { class: "badge " + (o ? "badge-neutral" : "badge-warn") }, status),
          smallButton("改标题", rename),
          smallButton("保留未命中", () => save("keep_unmatched")),
          o && smallButton("撤销", () => save("clear"))),
        (entry.candidates || []).slice(0, 3).map(c => el("div", { class: "op-task-line" },
          el("span", { class: "muted xs" }, c.why), el("span", { class: "op-task-text" }, c.text),
          smallButton(`绑定第 ${c.page} 页`, () => save("bind", { page: c.page, y0: c.y0, ...(o?.title ? { title: o.title } : {}) }))))));
    }
    list.scrollTop = scroll;
  }

  function renderNotes(rep) {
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
        el("strong", null, "引用/定义不闭合"),
        broken.map(b => el("div", { class: "op-task-line" },
          el("span", { class: "badge badge-danger" }, QA_KIND_LABELS[b.kind] || b.kind),
          el("span", { class: "mono" }, `注号 ${b.id}`),
          el("span", { class: "op-task-text" }, b.snippet)))));
    }
    const counts = notes.orphan_by_reason || {};
    notesHost.append(el("div", { class: "card-head" },
      el("h2", { class: "card-title" }, "脚注关联与个别绑定"),
      el("span", { class: "card-sub" }, `已关联 ${notes.linked || 0} · 未关联 ${notes.orphan || 0}`)),
      el("div", { class: "op-reasons" }, Object.entries(NOTE_REASONS).map(([key, name]) =>
        el("span", { class: "badge " + (counts[key] ? "badge-warn" : "badge-neutral") },
          name + " " + (counts[key] ?? "—"))),
        notes.orphan && !detail.length ? el("span", { class: "muted" }, "重新生成成品后可查看明细") : null), list);

    async function save(data) {
      try {
        const result = await saveNoteBinding(taskId, data);
        notes.bindings = result.items;
        renderNotes(rep);
        toast("已保存，点击重新生成成品生效", "success");
        return true;
      } catch (err) { toast(describeError(err), "error"); }
    }

    function row(it, binding) {
      const text = it.text || it.text_prefix || it.key;
      return el("div", { class: "op-task op-task-line" },
        el("span", { class: "muted" }, `PDF 第 ${it.page ?? "—"} 页 · ${it.mark || "无注号"}`),
        el("span", { class: "op-task-text", title: text }, text.length > 90 ? text.slice(0, 90) + "…" : text),
        it.reason && el("span", { class: "badge badge-warn" }, NOTE_REASONS[it.reason]),
        binding && el("span", { class: "badge badge-accent" }, `已绑定至第 ${binding.body_page} 页`),
        binding ? smallButton("解除绑定", () => save({ action: "unbind", key: it.key }))
          : smallButton("绑定为弹窗", () => bindNote(it, rep.pages, save)));
    }
    for (const it of detail) {
      list.appendChild(row(it, bindings.get(it.key)));
      bindings.delete(it.key);
    }
    for (const b of bindings.values()) list.appendChild(row(b, b));
    list.scrollTop = scroll;
  }

  function bindNote(it, pages, save) {
    let curPage = it.page;
    let selected = null;
    const image = el("img", { alt: "原页图" });
    const lines = el("div", { class: "op-bind-lines" });
    const label = el("strong");
    const prev = smallButton("上一页", () => showPage(curPage - 1));
    const home = smallButton("本页", () => showPage(it.page));
    const next = smallButton("下一页", () => showPage(curPage + 1));
    const anchor = el("input", { class: "input", placeholder: "行内原文片段，留空默认插在行尾" });
    const submit = el("button", { type: "button", class: "btn btn-primary", disabled: true,
      onclick: async () => {
        submit.disabled = true;
        const ok = await save({ action: "bind", key: it.key, page: it.page, mark: it.mark,
          text_prefix: it.text.replace(/\s/g, "").slice(0, 24), body_page: curPage,
          body_y0: selected.y0, after_text: anchor.value.trim() });
        if (ok) modal.close();
        else submit.disabled = !selected;
      } }, "保存绑定");
    const modal = openModal({ title: "绑定为弹窗", width: 1100, hideFoot: true,
      body: el("div", { class: "op-bind" },
        el("div", { class: "op-bind-page" },
          el("div", { class: "op-task-line" }, prev, home, next, label),
          el("div", { class: "op-bind-image" }, image)),
        el("div", { class: "op-bind-target" },
          el("div", { class: "op-bind-note" }, `第 ${it.page} 页 ${it.mark} ${it.text}`),
          el("strong", {}, "选择正文行"), lines,
          el("label", {}, "插入位置锚点", anchor),
          el("div", { class: "op-task-line" }, smallButton("取消", () => modal.close()), submit))) });

    async function showPage(page) {
      curPage = page;
      selected = null;
      submit.disabled = true;
      anchor.value = "";
      prev.disabled = page <= 1;
      next.disabled = !!pages && page >= pages;
      label.textContent = `PDF 第 ${page} 页`;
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
        if (!lines.firstChild) lines.textContent = "本页没有可选正文行";
      } catch (err) {
        if (curPage === page) clear(lines).appendChild(errorBar(describeError(err)));
      }
    }
    showPage(it.page);
  }

  // ============ 渲染 EPUB 上下文辅助 ============
  function renderEpubInlines(parent, inlines, onFnClick) {
    const list = Array.isArray(inlines) ? inlines : [];
    list.forEach((tok) => {
      if (!tok) return;
      const t = tok.t || "text";
      const txt = tok.text === undefined || tok.text === null ? "" : String(tok.text);
      if (t === "fnref") {
        parent.appendChild(el("button", {
          type: "button",
          class: "op-epub-fnref",
          title: "查看脚注",
          text: "[" + (txt || "注") + "]",
          onclick: () => { if (typeof onFnClick === "function") onFnClick(tok.id || ""); }
        }));
      } else if (t === "strong") {
        parent.appendChild(el("strong", { text: txt }));
      } else if (t === "em") {
        parent.appendChild(el("em", { text: txt }));
      } else if (t === "code") {
        parent.appendChild(el("code", { class: "op-md-inline-code", text: txt }));
      } else if (t === "sup") {
        parent.appendChild(el("sup", { text: txt }));
      } else if (t === "sub") {
        parent.appendChild(el("sub", { text: txt }));
      } else {
        parent.appendChild(document.createTextNode(txt));
      }
    });
  }

  // ============ 弹窗：对照原页图（有 imageName 时附带 EPUB 上下文预览） ============
  function openPageCompareModal(opts) {
    const o = opts || {};
    const pUrl = o.pageUrl || (o.page ? pageUrl(taskId, padPageName(o.page)) : "");
    const hasEpubCtx = !!o.imageName;
    const modalBody = [];

    if (!hasEpubCtx) {
      if (o.info) {
        modalBody.push(el("div", { class: "op-compare-info", text: o.info }));
      }
      if (o.imgUrl && pUrl) {
        modalBody.push(el("div", { class: "op-compare-grid" },
          el("div", { class: "op-compare-col" },
            el("div", { class: "op-compare-head", text: "提取区域" + (o.caption ? " · " + o.caption : "") }),
            el("div", { class: "op-compare-imgbox" },
              el("img", { src: o.imgUrl, alt: o.caption || "提取图像" })
            )
          ),
          el("div", { class: "op-compare-col" },
            el("div", { class: "op-compare-head" },
              el("span", { text: o.page ? ("第 " + o.page + " 页原图") : "原页" }),
              el("span", { class: "spacer" }),
              el("a", { class: "xs", href: pUrl, target: "_blank", rel: "noopener" }, "新窗口打开")
            ),
            el("div", { class: "op-compare-imgbox" },
              el("img", { src: pUrl, alt: "原页图" })
            )
          )
        ));
      } else if (pUrl) {
        modalBody.push(el("div", { class: "op-compare-col" },
          el("div", { class: "op-compare-head" },
            el("span", { text: o.page ? ("第 " + o.page + " 页原图") : "原页" }),
            el("span", { class: "spacer" }),
            el("a", { class: "xs", href: pUrl, target: "_blank", rel: "noopener" }, "新窗口打开")
          ),
          el("div", { class: "op-compare-imgbox" },
            el("img", { src: pUrl, alt: "原页图" })
          )
        ));
      } else {
        modalBody.push(el("p", { class: "modal-text", text: "该条目没有对应的原页图像。" }));
      }

      openModal({
        title: o.title || (o.page ? ("第 " + o.page + " 页对照") : "原页查看"),
        width: o.imgUrl ? 1040 : 760,
        body: modalBody,
        actions: [{ label: "关闭", kind: "primary" }]
      });
      return;
    }

    let closed = false;
    let reqSeq = 0;
    let before = 3;
    let after = 3;
    let match = 0;
    let viewMode = "all"; // all | epub | compare

    const modeSeg = el("div", { class: "segmented" });
    const grid = el("div", { class: "op-compare-grid has-epub" });

    function applyModalMode() {
      clear(modeSeg);
      [["all", "三栏对照"], ["epub", "EPUB 上下文"], ["compare", "原页对照"]].forEach(([m, lbl]) => {
        modeSeg.appendChild(el("button", {
          type: "button", class: viewMode === m ? "active" : "",
          onclick: () => {
            if (viewMode === m) return;
            viewMode = m;
            applyModalMode();
          }
        }, lbl));
      });
      grid.className = "op-compare-grid has-epub"
        + (viewMode === "epub" ? " mode-epub" : viewMode === "compare" ? " mode-compare" : "");
    }
    applyModalMode();

    modalBody.push(el("div", { class: "op-compare-bar" },
      el("div", { class: "op-compare-info", text: o.info || ("图片：" + o.imageName) }),
      modeSeg
    ));

    if (o.imgUrl) {
      grid.appendChild(el("div", { class: "op-compare-col is-crop" },
        el("div", { class: "op-compare-head", text: "提取区域" + (o.caption ? " · " + o.caption : "") }),
        el("div", { class: "op-compare-imgbox" },
          el("img", { src: o.imgUrl, alt: o.caption || "提取图像" })
        )
      ));
    }
    if (pUrl) {
      grid.appendChild(el("div", { class: "op-compare-col is-page" },
        el("div", { class: "op-compare-head" },
          el("span", { text: o.page ? ("第 " + o.page + " 页原图") : "原页" }),
          el("span", { class: "spacer" }),
          el("a", { class: "xs", href: pUrl, target: "_blank", rel: "noopener" }, "新窗口打开")
        ),
        el("div", { class: "op-compare-imgbox" },
          el("img", { src: pUrl, alt: "原页图" })
        )
      ));
    }

    const chapterChip = el("span", { class: "chip", hidden: true });
    const matchNav = el("span", { class: "op-epub-matchnav", hidden: true });
    const epubBox = el("div", { class: "op-epub-box" });
    grid.appendChild(el("div", { class: "op-compare-col is-epub" },
      el("div", { class: "op-compare-head" },
        el("span", { text: "EPUB 上下文" }),
        chapterChip,
        el("span", { class: "spacer" }),
        matchNav
      ),
      epubBox
    ));
    modalBody.push(grid);

    function renderEpubContext(res, navOpts) {
      const nOpts = navOpts || {};
      const autoScroll = !!nOpts.autoScroll;
      const keepPos = nOpts.keepPos || "";
      const prevTop = epubBox.scrollTop;
      const prevHeight = epubBox.scrollHeight;
      clear(epubBox);
      if (res && (res.chapter_title || res.chapter_file)) {
        const parts = [];
        if (res.chapter_title) parts.push(res.chapter_title);
        if (res.chapter_file) parts.push(res.chapter_file);
        chapterChip.textContent = parts.join(" · ");
        chapterChip.hidden = false;
      } else {
        chapterChip.hidden = true;
      }

      clear(matchNav);
      if (res && res.found && Number(res.total_matches) > 1) {
        const totalM = Number(res.total_matches);
        const curM = Number(res.match_index || 0);
        matchNav.hidden = false;
        matchNav.appendChild(el("button", {
          type: "button", class: "btn btn-sm btn-ghost", disabled: curM <= 0,
          onclick: () => { match = Math.max(0, curM - 1); fetchContext({ autoScroll: true }); }
        }, "上一处"));
        matchNav.appendChild(el("span", { class: "mono xs faint", text: (curM + 1) + "/" + totalM }));
        matchNav.appendChild(el("button", {
          type: "button", class: "btn btn-sm btn-ghost", disabled: curM >= totalM - 1,
          onclick: () => { match = Math.min(totalM - 1, curM + 1); fetchContext({ autoScroll: true }); }
        }, "下一处"));
      } else {
        matchNav.hidden = true;
      }

      if (!res || !res.found) {
        epubBox.appendChild(emptyState("未能定位 EPUB 上下文",
          (res && res.reason) || "当前 EPUB 正文中未引用该图片。"));
        return;
      }

      const maxWin = Math.max(1, Number(res.max_window) || 60);
      const reader = el("article", { class: "op-epub-reader" });
      if (res.has_more_before) {
        reader.appendChild(el("button", {
          type: "button", class: "btn btn-sm btn-ghost op-epub-more",
          onclick: (ev) => {
            before = Math.min(maxWin, before + 6);
            fetchContext({ autoScroll: false, keepPos: "before", triggerBtn: ev.currentTarget });
          }
        }, "↑ 展开前文"));
      } else if (Number(res.remaining_before) > 0) {
        reader.appendChild(el("div", {
          class: "op-epub-limit xs faint",
          text: "前文仍有 " + fmt.num(res.remaining_before) + " 段（已达单次预览上限，完整阅读请下载 EPUB）"
        }));
      }

      const fnNodes = new Map();
      const onFnClick = (fid) => {
        const node = fnNodes.get(fid);
        if (!node) return;
        try { node.scrollIntoView({ behavior: "smooth", block: "nearest" }); } catch (e) {}
        node.classList.add("is-flash");
        setTimeout(() => { if (!closed) node.classList.remove("is-flash"); }, 1400);
      };

      let targetEl = null;
      const blocks = Array.isArray(res.blocks) ? res.blocks : [];
      blocks.forEach((b) => {
        if (!b) return;
        const kind = b.kind || "p";
        if (kind === "heading") {
          const lv = Math.max(1, Math.min(6, Number(b.level) || 2));
          const h = el("h" + lv, { class: "op-epub-h" });
          renderEpubInlines(h, b.inlines, onFnClick);
          reader.appendChild(h);
        } else if (kind === "figure") {
          const fig = el("figure", { class: "op-epub-fig" + (b.is_target ? " is-target" : "") },
            b.is_target ? el("div", { class: "op-epub-fig-tag" },
              el("span", { class: "badge badge-accent", text: "当前图片" })) : null,
            b.url
              ? el("img", { src: b.url, alt: b.alt || b.caption || b.name || "插图" })
              : el("div", { class: "xs faint", text: "（EPUB 图片资源缺失：" + (b.src || b.name || "") + "）" }),
            b.caption ? el("figcaption", { text: b.caption }) : null
          );
          if (b.is_target && !targetEl) targetEl = fig;
          reader.appendChild(fig);
        } else if (kind === "table") {
          const tbl = el("table", { class: "table op-md-table" });
          const hdrs = Array.isArray(b.headers) ? b.headers : [];
          if (hdrs.length) {
            const tr = el("tr");
            hdrs.forEach((c) => tr.appendChild(el("th", { text: String(c || "") })));
            tbl.appendChild(el("thead", null, tr));
          }
          const tbody = el("tbody");
          (Array.isArray(b.rows) ? b.rows : []).forEach((r) => {
            const tr = el("tr");
            (Array.isArray(r) ? r : []).forEach((c) => tr.appendChild(el("td", { text: String(c || "") })));
            tbody.appendChild(tr);
          });
          tbl.appendChild(tbody);
          reader.appendChild(el("div", { class: "op-md-table-wrap" }, tbl));
        } else if (kind === "pre") {
          reader.appendChild(el("pre", { class: "op-epub-pre", text: b.text || "" }));
        } else if (kind === "endnote") {
          const aside = el("aside", { class: "op-epub-endnote" });
          renderEpubInlines(aside, b.inlines, onFnClick);
          reader.appendChild(aside);
        } else if (kind === "blockquote") {
          const bq = el("blockquote", { class: "op-md-quote" });
          renderEpubInlines(bq, b.inlines, onFnClick);
          reader.appendChild(bq);
        } else {
          const p = el("p", { class: "op-epub-p" });
          renderEpubInlines(p, b.inlines, onFnClick);
          reader.appendChild(p);
        }
      });

      if (res.has_more_after) {
        reader.appendChild(el("button", {
          type: "button", class: "btn btn-sm btn-ghost op-epub-more",
          onclick: (ev) => {
            after = Math.min(maxWin, after + 6);
            fetchContext({ autoScroll: false, keepPos: "after", triggerBtn: ev.currentTarget });
          }
        }, "↓ 展开后文"));
      } else if (Number(res.remaining_after) > 0) {
        reader.appendChild(el("div", {
          class: "op-epub-limit xs faint",
          text: "后文仍有 " + fmt.num(res.remaining_after) + " 段（已达单次预览上限，完整阅读请下载 EPUB）"
        }));
      }

      const fns = Array.isArray(res.footnotes) ? res.footnotes : [];
      if (fns.length) {
        const fnSec = el("section", { class: "op-epub-footnotes" },
          el("div", { class: "op-epub-fn-head xs faint", text: "本段脚注" })
        );
        fns.forEach((fn) => {
          if (!fn) return;
          const row = el("div", { class: "op-epub-fn" },
            el("span", { class: "badge badge-neutral mono", text: fn.num || fn.id || "注" }),
            el("span", { text: fn.text || "" })
          );
          if (fn.id) fnNodes.set(fn.id, row);
          fnSec.appendChild(row);
        });
        reader.appendChild(fnSec);
      }

      epubBox.appendChild(reader);
      if (autoScroll && targetEl) {
        requestAnimationFrame(() => {
          if (!closed) {
            try { targetEl.scrollIntoView({ block: "center" }); } catch (e) {}
          }
        });
      } else if (keepPos === "before") {
        epubBox.scrollTop = Math.max(0, prevTop + (epubBox.scrollHeight - prevHeight));
      } else if (keepPos === "after") {
        epubBox.scrollTop = prevTop;
      }
    }

    function fetchContext(navOpts) {
      const nOpts = (typeof navOpts === "boolean") ? { autoScroll: navOpts } : (navOpts || {});
      const seq = ++reqSeq;
      if (nOpts.triggerBtn) {
        nOpts.triggerBtn.disabled = true;
        nOpts.triggerBtn.textContent = "加载中…";
      } else {
        clear(epubBox).appendChild(skeleton(4));
      }
      getEpubContext(taskId, o.imageName, { before: before, after: after, match: match }).then((res) => {
        if (!alive() || closed || seq !== reqSeq) return;
        renderEpubContext(res, nOpts);
      }).catch((err) => {
        if (!alive() || closed || seq !== reqSeq) return;
        clear(epubBox);
        epubBox.appendChild(errorBar(describeError(err)));
        epubBox.appendChild(el("div", { class: "op-empty-actions" },
          el("button", {
            type: "button", class: "btn btn-sm",
            onclick: () => fetchContext({ autoScroll: !!nOpts.autoScroll })
          }, "重试")
        ));
      });
    }

    openModal({
      title: o.title || (o.page ? ("第 " + o.page + " 页对照") : "原页与 EPUB 上下文"),
      width: 1280,
      body: modalBody,
      actions: [{ label: "关闭", kind: "primary" }],
      onClose: () => { closed = true; }
    });
    fetchContext({ autoScroll: true });
  }

  // ============ 渲染：图示与表格画廊 ============
  function renderFigures(res) {
    clear(figuresHost);
    const items = Array.isArray(res && res.items) ? res.items : [];
    const counts = { fig: 0, tbl_img: 0, tbl_text: 0 };
    items.forEach((it) => {
      const k = (it && it.kind) || "fig";
      counts[k] = (counts[k] || 0) + 1;
    });

    const head = el("div", { class: "card-head" },
      el("h2", { class: "card-title", text: "图示与表格画廊" }),
      el("span", { class: "card-sub",
        text: items.length
          ? "共 " + fmt.num(items.length) + " 项（插图 " + fmt.num(counts.fig)
            + " · 表格图片 " + fmt.num(counts.tbl_img) + " · 文本表格 " + fmt.num(counts.tbl_text) + "）"
          : "暂无插图或表格" })
    );
    figuresHost.appendChild(head);

    if (!items.length) {
      figuresHost.appendChild(el("div", { class: "card-body" },
        emptyState("本书暂无插图或表格", "版面阶段未识别出插图或表格区域，或尚未生成 images/ 裁图。")));
      return;
    }

    let kindFilter = "all";
    const filterSeg = el("div", { class: "segmented" });
    const grid = el("div", { class: "op-fig-grid" });

    function paintGrid() {
      clear(filterSeg);
      [["all", "全部"], ["fig", "插图"], ["tbl_img", "表格图"], ["tbl_text", "文本表"]].forEach(([k, lbl]) => {
        if (k !== "all" && !counts[k]) return;
        filterSeg.appendChild(el("button", {
          type: "button", class: kindFilter === k ? "active" : "",
          onclick: () => { kindFilter = k; paintGrid(); }
        }, lbl + (k === "all" ? "" : " " + counts[k])));
      });

      clear(grid);
      const shown = kindFilter === "all" ? items : items.filter((it) => (it && (it.kind || "fig")) === kindFilter);
      shown.forEach((it) => {
        const k = (it && it.kind) || "fig";
        const kindLabel = FIG_KIND_LABELS[k] || k;
        const pageLbl = it && it.page ? ("第 " + it.page + " 页") : "页码未知";
        const cap = (it && it.caption) || (it && it.name) || "（无图注）";
        const open = () => openPageCompareModal({
          title: kindLabel + " · " + pageLbl,
          page: it && it.page,
          imageName: (it && it.name) || "",
          imgUrl: (it && it.url) || "",
          pageUrl: (it && it.page_url) || "",
          caption: (it && it.caption) || (it && it.name) || "",
          info: it && it.caption ? ("图注：" + it.caption) : ""
        });
        const thumb = (it && it.url)
          ? el("div", { class: "op-fig-thumb" },
              el("img", { src: it.url, alt: cap, loading: "lazy" }))
          : el("div", { class: "op-fig-thumb is-text" },
              el("span", { class: "badge badge-accent", text: "文本表格" }),
              el("span", { class: "xs faint", text: "已在正文渲染为结构化表格" }));
        const card = el("article", {
          class: "op-fig-card", tabindex: "0", role: "button",
          title: (it && it.name) ? "点击对照原页与 EPUB 上下文" : "点击对照原页图",
          onclick: open,
          onkeydown: (ev) => {
            if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(); }
          }
        },
          thumb,
          el("div", { class: "op-fig-meta" },
            el("span", { class: "badge " + (k === "fig" ? "badge-neutral" : "badge-accent"), text: kindLabel }),
            el("span", { class: "mono xs faint", text: pageLbl })
          ),
          el("div", { class: "op-fig-cap", text: cap, title: cap })
        );
        grid.appendChild(card);
      });
    }

    head.appendChild(el("span", { class: "spacer" }));
    head.appendChild(filterSeg);
    paintGrid();
    figuresHost.appendChild(grid);
  }

  // ============ 渲染：质检问题 ============
  //
  // 两个数字必须都在场：`issues` 是**后端投影出来的样本清单**（其中段落异常来自
  // report.json 里上限 60 条的 `para_issues`、短行/低置信各 40 条），
  // `counts` 是**全量计数**（来自 qa.issue_counts，没有上限）。
  //
  // 实测教训：后端一度只返回 `issues: []`（因为 report.json 的 qa 块根本没有 `issues` 键），
  // 于是这一页永远显示「没有质检问题」，而 lacan 真实段落异常 619 条。
  // 只显示样本条数会重演同一个谎：60 条不是 619 条。所以两处分开写，
  // 并在 `truncated` 为真时把话说破。
  function renderQa(rep) {
    clear(qaHost);
    const qa = (rep && rep.qa) || {};
    const issues = Array.isArray(qa.issues) ? qa.issues : [];
    const allCounts = (qa.counts && typeof qa.counts === "object") ? qa.counts : {};
    const truncated = qa.truncated === true;
    const lowerBound = Array.isArray(qa.lower_bound) ? qa.lower_bound : [];
    const hasLower = lowerBound.length > 0;
    const byLevel = { error: 0, warn: 0, info: 0 };
    issues.forEach((it) => {
      const lv = it && it.level ? it.level : "info";
      byLevel[lv] = (byLevel[lv] || 0) + 1;
    });
    const kindTotal = Object.keys(allCounts).reduce(
      (n, k) => n + (Number(allCounts[k]) || 0), 0);

    qaHost.appendChild(el("div", { class: "card-head" },
      el("h2", { class: "card-title", text: "质检问题" }),
      el("span", { class: "card-sub",
        text: kindTotal
          ? (hasLower ? "至少 " : "检出 ") + fmt.num(kindTotal) + " 条"
            + (hasLower ? "（含下界）" : "") + "；下表是其中 " + fmt.num(issues.length) + " 条明细"
          : "明细 " + fmt.num(issues.length) + " 条" }),
      el("span", { class: "spacer" }),
      (byLevel.error || byLevel.warn)
        ? el("span", { class: "card-sub",
            text: "本页 错误 " + byLevel.error + " · 警告 " + byLevel.warn })
        : null
    ));

    const revWarnings = Array.isArray(rep && rep.review_warnings) ? rep.review_warnings : [];
    if (revWarnings.length) {
      const box = el("div", { class: "banner banner-warn", style: { margin: "10px 14px 0" } },
        el("div", { class: "strong", text: "人工覆写 / 页码解析留痕（" + revWarnings.length + " 条未生效）" })
      );
      revWarnings.slice(0, 10).forEach((w) => {
        const kind = (w && w.kind) ? "[" + w.kind + "] " : "";
        const reason = (w && w.reason) || (w && w.file) || JSON.stringify(w || {});
        box.appendChild(el("div", { class: "xs", text: kind + reason }));
      });
      if (revWarnings.length > 10) {
        box.appendChild(el("div", { class: "xs faint", text: "其余 " + (revWarnings.length - 10) + " 条见 report.json 的 review_warnings。" }));
      }
      qaHost.appendChild(box);
    }

    // 全量计数按类型铺一排：人一眼就知道"这 60 条明细之外还有什么"。
    const kindKeys = Object.keys(allCounts).filter((k) => Number(allCounts[k]) > 0);
    if (kindKeys.length) {
      qaHost.appendChild(el("div", { class: "op-manifest-meta" },
        kindKeys.map((k) => {
          const isLb = lowerBound.indexOf(k) >= 0;
          const lbl = QA_KIND_LABELS[k] || k;
          return el("span", {
            class: "chip",
            title: isLb ? "该类别明细已达展示上限，这里只能给出保底数量" : "",
            text: lbl + " " + (isLb ? "≥ " : "") + fmt.num(allCounts[k])
          });
        })));
    }

    if (!issues.length) {
      qaHost.appendChild(el("div", { class: "card-body" },
        kindTotal
          ? emptyState("已统计到 " + fmt.num(kindTotal) + " 条问题，但暂无明细列表",
              "当前仅记录了各类别的问题总数，未能生成逐条明细；重新运行 Markdown 阶段即可补全。")
          : emptyState("没有质检问题", "本书未检出明显的文本或排版异常。")));
      return;
    }

    const table = el("table", { class: "table op-qa-table" },
      el("thead", null, el("tr", null,
        el("th", { style: { width: "80px" }, text: "等级" }),
        el("th", { style: { width: "90px" }, text: "页码" }),
        el("th", { style: { width: "150px" }, text: "类型" }),
        el("th", { text: "说明" })
      )),
      el("tbody", null, issues.map((it) => {
        const hasPage = it && it.page !== undefined && it.page !== null;
        const openQaPage = hasPage ? () => openPageCompareModal({
          title: "质检明细 · 第 " + it.page + " 页",
          page: it.page,
          pageUrl: pageUrl(taskId, padPageName(it.page)),
          info: ((QA_KIND_LABELS[it.kind]) || it.kind || "") + (it.text ? (" — " + it.text) : "")
        }) : null;
        return el("tr", {
          class: hasPage ? "op-qa-row is-clickable" : "op-qa-row",
          title: hasPage ? ("点击查看第 " + it.page + " 页原图") : "",
          onclick: openQaPage || undefined
        },
          el("td", null, qaBadge(it && it.level)),
          el("td", { class: "mono faint" },
            hasPage
              ? el("button", {
                  class: "op-qa-page-btn mono", type: "button",
                  onclick: (ev) => { ev.stopPropagation(); openQaPage(); }
                }, "第 " + it.page + " 页")
              : "—"),
          el("td", { class: "muted", text: (it && QA_KIND_LABELS[it.kind]) || (it && it.kind) || "—" }),
          el("td", { text: it && it.text ? String(it.text) : "" })
        );
      }))
    );
    qaHost.appendChild(el("div", { class: "op-table-wrap" }, table));
    if (truncated || hasLower) {
      const lbLabel = hasLower
        ? "以下类别因展示数量达上限，仅列出部分明细与保底总数（实际更多）：" + lowerBound.map((k) => QA_KIND_LABELS[k] || k).join("、") + "。"
        : "受明细展示上限（段落异常 60 条、短行/低可信度各 40 条）限制，上表为抽样结果，并非全量。";
      qaHost.appendChild(el("div", { class: "card-foot" },
        el("span", { class: "faint xs",
          text: lbLabel + " 如需重算全部问题数量，请在命令行运行 status 命令。" })));
    }
  }

  // ============ 渲染：执行记录 ============
  function renderManifest(doc) {
    clear(manifestHost);
    const stages = (doc && doc.stages) || {};
    const keys = Object.keys(stages);
    manifestHost.appendChild(el("div", { class: "card-head" },
      el("h2", { class: "card-title", text: "执行记录" }),
      el("span", { class: "card-sub", text: "这本书是怎么跑出来的" })
    ));

    const input = (doc && doc.input) || {};
    const params = (doc && doc.params) || {};
    const metaBits = [];
    if (input.pdf) metaBits.push("来源 PDF " + input.pdf);
    if (input.sha256) metaBits.push("指纹 " + String(input.sha256).slice(0, 12));
    Object.keys(params).forEach((k) => {
      const v = params[k];
      if (v === null || v === undefined || v === "") return;
      // 键与值都走 params.js：执行记录里的参数必须与「新建任务」确认表同一个说法。
      metaBits.push(paramLabel(k) + "：" + formatParamValue(k, v));
    });

    if (!keys.length) {
      manifestHost.appendChild(el("div", { class: "card-body" },
        emptyState("这本书为旧版布局，暂无执行记录",
          "旧版布局不保存分阶段执行记录，目前只能从已有产物反推各阶段状态。")));
      return;
    }

    if (metaBits.length) {
      manifestHost.appendChild(el("div", { class: "op-manifest-meta" },
        metaBits.map((t) => el("span", { class: "chip", text: t }))));
    }

    const order = STAGES.filter((s) => keys.indexOf(s) >= 0)
      .concat(keys.filter((s) => STAGES.indexOf(s) < 0));
    const table = el("table", { class: "table op-manifest-table" },
      el("thead", null, el("tr", null,
        el("th", { text: "阶段" }),
        el("th", { style: { width: "110px" }, text: "状态" }),
        el("th", { style: { width: "180px" }, text: "结束时间" }),
        el("th", { style: { width: "110px" }, text: "耗时" }),
        el("th", { style: { width: "90px" }, text: "数量" }),
        el("th", { text: "说明" })
      )),
      el("tbody", null, order.map((name, idx) => {
        const rec = stages[name] || {};
        const status = rec.status || "missing";
        return el("tr", null,
          el("td", null,
            el("span", { class: "stage-dot " + statusClass(status), title: STATUS_LABELS[status] || status,
              style: { marginRight: "8px" }, text: String(idx + 1) }),
            el("span", { text: STAGE_LABELS[name] || name })),
          el("td", null, el("span", {
            class: "badge " + (status === "ok" ? "badge-ok" : status === "failed" ? "badge-danger"
              : status === "degraded" ? "badge-warn" : "badge-neutral"),
            text: STATUS_LABELS[status] || status
          })),
          el("td", { class: "mono faint", text: rec.at ? fmt.datetime(rec.at) : "—" }),
          el("td", { class: "mono", text: rec.elapsed !== undefined && rec.elapsed !== null ? fmt.dur(rec.elapsed) : "—" }),
          el("td", { class: "mono", text: rec.count !== undefined && rec.count !== null ? fmt.num(rec.count) : "—" }),
          el("td", { class: "muted", text: rec.reason ? String(rec.reason) : "" })
        );
      }))
    );
    manifestHost.appendChild(el("div", { class: "op-table-wrap" }, table));
  }

  // ============ 渲染：Markdown 预览 ============
  function renderMarkdown() {
    clear(mdHost);
    let showAll = false;
    let viewMode = "preview";   // "preview" | "source"
    let text = "";
    const pre = el("pre", { class: "op-md" });
    const rendered = el("article", { class: "op-md-rendered" });
    const info = el("span", { class: "card-sub", text: "" });
    const modeSeg = el("div", { class: "segmented" });
    const toggle = el("button", { class: "btn btn-sm", type: "button", hidden: true }, "全部");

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
        }, lbl));
      });
    }
    wireModeSeg();

    mdHost.appendChild(el("div", { class: "card-head" },
      el("h2", { class: "card-title", text: "Markdown 预览" }),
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
      info.textContent = "book.md · 共 " + fmt.num(lines.length) + " 行，当前显示前 "
        + fmt.num(shown.length) + " 行";
      toggle.hidden = lines.length <= MD_HEAD_LINES;
      toggle.textContent = showAll ? "只看前 200 行" : "全部（可能很慢）";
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
    getMarkdown(taskId, "book.md").then((t) => {
      if (!alive()) return;
      text = t === null || t === undefined ? "" : String(t);
      if (!text) {
        clear(scroll).appendChild(el("div", { class: "card-body" },
          emptyState("没有 Markdown 正文", "book.md 是空的，或者还没有生成。")));
        return;
      }
      paint();
    }).catch((err) => {
      if (!alive()) return;
      clear(scroll);
      scroll.appendChild(el("div", { class: "card-body" },
        errorBar("Markdown 读取失败：" + describeError(err)),
        el("div", { class: "row-gap", style: { marginTop: "12px" } },
          el("button", { class: "btn", type: "button", onclick: () => renderMarkdown() }, "重试"))));
    });
  }

  // ============ 拉数据 ============
  clear(statsHost).appendChild(el("div", { class: "op-loading" }, skeleton(3)));
  clear(figuresHost).appendChild(el("div", { class: "card-body" }, skeleton(3)));
  renderMarkdown();

  getRunFigures(taskId).then((res) => {
    if (!alive()) return;
    renderFigures(res || {});
  }).catch(() => {
    if (!alive()) return;
    renderFigures({ items: [] });
  });

  let focus = ctx.query?.focus;
  loadReport();
  loadManifest();

  async function loadReport() {
    try {
      const r = await getReport(taskId);
      if (!alive()) return;
      renderStats(r);
      renderToc(r);
      tocHost.appendChild(tocTasks);
      renderTocTasks(r.toc || {});
      renderNotes(r);
      renderQa(r);
      const target = focus === "notes" ? notesHost : focus === "qa" ? qaHost : focus === "toc" ? tocHost : null;
      focus = null;
      if (target && !target.hidden) {
        target.scrollIntoView({ behavior: "smooth", block: "start" });
        target.classList.add("is-focused");
        setTimeout(() => target.classList.remove("is-focused"), 2000);
      }
    } catch (err) {
      if (!alive()) return;
      clear(statsHost).appendChild(el("section", { class: "card" },
        el("div", { class: "card-body" },
          errorBar("读取报告失败：" + describeError(err)),
          el("div", { class: "row-gap", style: { marginTop: "12px" } },
            el("button", { class: "btn btn-primary", type: "button", onclick: loadReport }, "重试")))));
      renderToc({});
      renderNotes({});
      renderQa({});
    }
  }

  async function loadManifest() {
    try {
      const doc = await getManifest(taskId);
      if (alive()) renderManifest(doc || {});
    } catch (err) {
      if (!alive()) return;
      clear(manifestHost).appendChild(el("div", { class: "card-head" },
        el("h2", { class: "card-title", text: "执行记录" })));
      manifestHost.appendChild(el("div", { class: "card-body" },
        errorBar("读取执行记录失败：" + describeError(err))));
    }
  }

  root.__cleanup = () => { alive = () => false; };
  return root;
}
