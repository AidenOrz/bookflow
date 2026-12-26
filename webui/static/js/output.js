// 成品（#/task/:id/output）协调器：聚合 report / markdown / manifest / epub 子面板。
// 契约见 webui/API.md §5；设计见 docs/UI-DESIGN.md §4.5。
import { el, clear, errorBar, emptyState, skeleton, toast } from "./ui.js";
import { t } from "./i18n.js";
import { getReport, getManifest, getRunFigures, epubUrl, describeError,
         rerunStage, openJobStream } from "./api.js";
import { renderMarkdownPanel } from "./output/markdown.js";
import { renderFiguresPanel, openPageCompareModal } from "./output/gallery.js";
import { renderTocPanel, renderTocTasks, renderNotesPanel } from "./output/toc_notes.js";
import { QA_KIND_LABELS, renderStatsPanel, renderQaPanel, renderManifestPanel } from "./output/report.js";

// 任务 id 可能含斜杠，逐段编码
export function taskHash(id, view) {
  const parts = String(id || "").split("/").map(encodeURIComponent).join("/");
  return "#/task/" + parts + (view ? "/" + view : "");
}

export function mount(ctx) {
  const taskId = ctx.params.id;
  const task = ctx.findRun(taskId);
  const title = (task && task.title) || taskId;
  const backHash = taskHash(taskId);

  const root = el("div", { class: "view view-output" });
  let alive = () => ctx.alive();

  const fileName = (task && task.epub_name) || "";
  const headSub = el("div", { class: "page-sub", text: t("成品是这本书的交付物。") });
  const downloadBtn = el("a", {
    class: "btn btn-primary btn-lg", href: epubUrl(taskId), download: fileName || "book.epub"
  }, t("下载 EPUB"));
  const headTitle = el("h1", { class: "page-title", text: title });

  const head = el("div", { class: "page-head op-head" },
    el("div", { class: "op-head-main" },
      el("div", { class: "op-head-title" }, headTitle,
        el("span", { class: "chip", text: taskId })),
      headSub
    ),
    el("div", { class: "page-head-actions op-head-actions" },
      el("a", { class: "btn", href: backHash }, t("回到处理进度")),
      downloadBtn
    )
  );
  root.appendChild(head);

  const body = el("div", { class: "op-body" });
  root.appendChild(body);

  if (!task || !task.has_epub) {
    downloadBtn.setAttribute("hidden", "");
    headSub.textContent = task ? t("这本书还没有成品。") : t("找不到这个任务。");
    clear(body).appendChild(el("section", { class: "card" },
      el("div", { class: "card-body op-empty" },
        task
          ? emptyState(t("这本书还没有成品，请先完成审核与成品阶段"),
              t("成品阶段（EPUB）跑完后，这里会出现下载入口、目录树、质检问题与执行记录。"),
              el("div", { class: "op-empty-actions" },
                el("a", { class: "btn btn-primary", href: backHash }, t("回到处理进度"))))
          : emptyState(t("找不到这个任务"),
              t("任务 {id} 不在当前工作目录下。可能是目录被移动，或者状态还没刷新。", { id: taskId }),
              el("div", { class: "op-empty-actions" },
                el("a", { class: "btn btn-primary", href: "#/tasks" }, t("回到任务列表"))))
      )));
    return root;
  }

  const rebuild = el("button", { type: "button", class: "btn", onclick: rebuildOutput }, t("重新生成成品"));
  const epubBar = el("section", { class: "card op-epub" },
    el("div", { class: "op-epub-main" },
      el("span", { class: "op-epub-icon", text: "EPUB" }),
      el("div", { class: "op-epub-text" },
        el("div", { class: "op-epub-name mono", text: fileName || t("（未命名成品）") }),
        el("div", { class: "op-epub-sub faint", text: t("点击右侧按钮下载到本地") })
      )
    ),
    el("div", { class: "op-epub-actions" },
      rebuild,
      el("a", { class: "btn btn-primary", href: epubUrl(taskId), download: fileName || "book.epub" },
        t("下载 EPUB"))
    )
  );
  body.appendChild(epubBar);

  const statsHost = el("div", { class: "op-stats" });
  const tocHost = el("section", { class: "card op-card" });
  const tocTasks = el("div");
  const notesHost = el("section", { class: "card op-card", hidden: true });
  const figuresHost = el("section", { class: "card op-card" });
  const qaHost = el("section", { class: "card op-card" });
  const manifestHost = el("section", { class: "card op-card" });
  const mdHost = el("section", { class: "card op-card" });
  body.append(statsHost, tocHost, notesHost, figuresHost, qaHost, manifestHost, mdHost);

  async function rebuildOutput() {
    rebuild.disabled = true;
    try {
      for (const stage of ["md", "epub"]) {
        rebuild.textContent = stage === "md" ? t("正在生成正文…") : t("正在生成 EPUB…");
        const { job_id } = await rerunStage(taskId, stage);
        await new Promise((resolve, reject) => {
          const stream = openJobStream(job_id, {
            job(result) {
              stream.close();
              if (result && result.status === "done" && result.rc === 0) resolve();
              else reject(new Error(t("{stage} 生成失败", { stage })));
            },
            error() {
              stream.close();
              reject(new Error(t("作业连接中断，请在处理进度中查看结果")));
            }
          });
        });
      }
      if (alive()) {
        toast(t("成品已重新生成"), "success");
        loadReport();
        renderMarkdownPanel(mdHost, taskId, alive);
        loadManifest();
      }
    } catch (err) {
      toast(describeError(err), "error");
    } finally {
      rebuild.textContent = t("重新生成成品");
      rebuild.disabled = false;
    }
  }

  clear(statsHost).appendChild(el("div", { class: "op-loading" }, skeleton(3)));
  clear(figuresHost).appendChild(el("div", { class: "card-body" }, skeleton(3)));
  renderMarkdownPanel(mdHost, taskId, alive);

  getRunFigures(taskId).then((res) => {
    if (!alive()) return;
    renderFiguresPanel(figuresHost, taskId, alive, res || {});
  }).catch(() => {
    if (!alive()) return;
    renderFiguresPanel(figuresHost, taskId, alive, { items: [] });
  });

  let focus = ctx.query?.focus;
  loadReport();
  loadManifest();

  async function loadReport() {
    try {
      const r = await getReport(taskId);
      if (!alive()) return;
      renderStatsPanel(statsHost, r);
      renderTocPanel(tocHost, r);
      tocHost.appendChild(tocTasks);
      renderTocTasks(tocTasks, taskId, r.toc || {});
      renderNotesPanel(notesHost, taskId, r, QA_KIND_LABELS);
      renderQaPanel(qaHost, taskId, r, (opts) => openPageCompareModal(taskId, alive, opts));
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
          errorBar(t("读取报告失败：{msg}", { msg: describeError(err) })),
          el("div", { class: "row-gap", style: { marginTop: "12px" } },
            el("button", { class: "btn btn-primary", type: "button", onclick: loadReport }, t("重试"))))));
      renderTocPanel(tocHost, {});
      renderNotesPanel(notesHost, taskId, {}, QA_KIND_LABELS);
      renderQaPanel(qaHost, taskId, {}, (opts) => openPageCompareModal(taskId, alive, opts));
    }
  }

  async function loadManifest() {
    try {
      const doc = await getManifest(taskId);
      if (alive()) renderManifestPanel(manifestHost, doc || {});
    } catch (err) {
      if (!alive()) return;
      clear(manifestHost).appendChild(el("div", { class: "card-head" },
        el("h2", { class: "card-title", text: t("执行记录") })));
      manifestHost.appendChild(el("div", { class: "card-body" },
        errorBar(t("读取执行记录失败：{msg}", { msg: describeError(err) }))));
    }
  }

  root.__cleanup = () => { alive = () => false; };
  return root;
}
