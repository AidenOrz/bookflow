// 处理进度（#/task/:id?job=<执行 id>）。
// 左栏：9 个阶段的纵向时间线；右栏：日志面板（SSE 实时）。
// 契约见 webui/API.md §2/§3，设计见 docs/UI-DESIGN.md §4.3。
import { el, clear, fmt, toast, confirmDialog, emptyState, progressBar,
         STAGES, STAGE_LABELS, STAGE_HINTS, STATUS_LABELS, statusClass,
         stageOf } from "./ui.js";
import { t, bi, translatedMap } from "./i18n.js";
import { openJobStream, abortRun, rerunStage, jobStatus, getRunStatus, describeError } from "./api.js";

const EXTRA_STAGE_LABELS = translatedMap({
  apply: "写回裁决",
  ocr2: "第二引擎 OCR",
  disagree: "双引擎交叉比对",
  decisions: "校对清单",
  proofread: "校对"
});

const TIMELINE_STEPS = [
  "render", "textlayer", "ocr", "repair", "layout", "md", "verify", "audit", "proofread", "epub"
];

// 纯函数：按动画帧合并高频日志，避免 SSE 风暴下逐行触发布局抖动（无 DOM 依赖，便于 Node 单测）。
export function createLogBatcher(opts) {
  const o = opts || {};
  const maxLines = Math.max(1, Number(o.maxLines) || 1500);
  const onFlush = typeof o.onFlush === "function" ? o.onFlush : () => {};
  const schedule = typeof o.schedule === "function"
    ? o.schedule
    : (fn) => (typeof requestAnimationFrame === "function" ? requestAnimationFrame(fn) : setTimeout(fn, 16));
  const cancel = typeof o.cancel === "function"
    ? o.cancel
    : (id) => (typeof cancelAnimationFrame === "function" ? cancelAnimationFrame(id) : clearTimeout(id));
  let queue = [];
  let totalCount = 0;
  let timer = null;

  function flush() {
    if (timer !== null) {
      cancel(timer);
      timer = null;
    }
    if (!queue.length) return;
    const batch = queue;
    queue = [];
    onFlush(batch, totalCount);
  }

  function push(item) {
    totalCount += 1;
    queue.push(item);
    if (queue.length > maxLines) {
      queue = queue.slice(queue.length - maxLines);
    }
    if (timer === null) {
      timer = schedule(() => {
        timer = null;
        if (!queue.length) return;
        const batch = queue;
        queue = [];
        onFlush(batch, totalCount);
      });
    }
  }

  function reset() {
    if (timer !== null) {
      cancel(timer);
      timer = null;
    }
    queue = [];
    totalCount = 0;
  }

  return {
    push,
    flush,
    reset,
    pendingCount: () => queue.length
  };
}

// 纯函数：计算「校对」时间线步骤的状态、元数据与入口按钮（不含 DOM 依赖，便于 Node 单测）。
export function proofreadTimelineInfo(task, statusData, liveStages) {
  const tk = task || {};
  const dec = (statusData && statusData.decisions) || null;
  const lv = liveStages || {};
  const liveApply = lv.apply || {};
  const liveDec = lv.decisions || {};

  const hasTaskTotal = tk.total_decisions !== undefined && tk.total_decisions !== null;
  const hasTaskPending = tk.pending_decisions !== undefined && tk.pending_decisions !== null;
  const present = dec
    ? !!dec.present
    : ((Number(tk.total_decisions) || 0) > 0 || (Number(tk.pending_decisions) || 0) > 0);
  const total = dec ? (Number(dec.total) || 0) : (hasTaskTotal ? (Number(tk.total_decisions) || 0) : 0);
  const invalid = dec ? (Number(dec.invalid) || 0) : 0;
  const pending = dec ? (Number(dec.pending) || 0) : (hasTaskPending ? (Number(tk.pending_decisions) || 0) : 0);
  const applied = dec && dec.status ? (Number(dec.status.applied) || 0) : 0;
  const effectiveTotal = Math.max(0, total - invalid);
  const decided = Math.max(0, effectiveTotal - pending);

  if (liveApply.status === "running" || liveDec.status === "running") {
    const isApply = liveApply.status === "running";
    return {
      status: "running",
      statusLabel: isApply ? t("写回中") : t("生成中"),
      metaParts: stageMetaParts({}, isApply ? liveApply : liveDec, "running"),
      actionLabel: present ? t("再次查看") : t("进入"),
      primary: false,
      canEnter: true
    };
  }
  if (present && pending > 0) {
    return {
      status: "degraded",
      statusLabel: t("待校对"),
      metaParts: [
        t("待校对 {n} 条", { n: fmt.num(pending) }),
        decided > 0
          ? t("已处理 {done}/{total}", { done: fmt.num(decided), total: fmt.num(effectiveTotal) })
          : t("共 {n} 条", { n: fmt.num(effectiveTotal) })
      ],
      actionLabel: t("去校对"),
      primary: true,
      canEnter: true
    };
  }
  if (present && pending === 0 && effectiveTotal > 0) {
    return {
      status: "ok",
      statusLabel: applied > 0 ? t("已写回") : t("已校对"),
      metaParts: [
        applied > 0
          ? t("已写回 {n} 条", { n: fmt.num(applied) })
          : t("已校对 {n} 条", { n: fmt.num(decided) }),
        t("共 {n} 条", { n: fmt.num(effectiveTotal) })
      ],
      actionLabel: t("再次查看"),
      primary: false,
      canEnter: true
    };
  }
  if (present && effectiveTotal === 0) {
    return {
      status: "ok",
      statusLabel: t("无需校对"),
      metaParts: [t("共 0 条差异")],
      actionLabel: t("再次查看"),
      primary: false,
      canEnter: true
    };
  }
  return {
    status: "missing",
    statusLabel: t("未生成"),
    metaParts: [],
    actionLabel: t("进入"),
    primary: false,
    canEnter: true
  };
}

function stageLabel(s) {
  return STAGE_LABELS[s] || EXTRA_STAGE_LABELS[s] || s;
}

const MAX_LOG_LINES = 3000;

// 任务 id 可能含斜杠（如 runs/lacan），逐段编码，不要整体 encodeURIComponent
export function taskHash(id, view) {
  const parts = String(id || "").split("/").map(encodeURIComponent).join("/");
  return "#/task/" + parts + (view ? "/" + view : "");
}

function _hasVal(v) {
  return v !== null && v !== undefined && v !== "";
}

// 纯函数：计算单个阶段行右侧/下方的元信息碎片（不含 DOM 依赖，便于 Node 单测）。
export function stageMetaParts(rec, live, status) {
  const r = rec || {};
  const lv = live || {};
  const st = status || r.status || "missing";
  const parts = [];

  if (st === "running") {
    const lvTotal = Number(lv.total) || 0;
    const lvPage = Number(lv.page) || 0;
    const lvPct = _hasVal(lv.percent) && !isNaN(Number(lv.percent)) ? Number(lv.percent) : null;
    if (lvTotal > 0) {
      if (lvPct !== null) parts.push(fmt.percent(lvPct));
      parts.push(t("页 {page}/{total}", { page: lvPage, total: lvTotal }));
    } else if (lvPage > 0) {
      parts.push(t("已产出 {n} 页", { n: fmt.num(lvPage) }));
    } else if (lvPct !== null && lvPct > 0) {
      parts.push(fmt.percent(lvPct));
    }
    if (Number(lv.eta_seconds) > 0) {
      parts.push(t("剩余约 {dur}", { dur: fmt.dur(lv.eta_seconds) }));
    }
    return parts;
  }

  if (_hasVal(r.elapsed) && !isNaN(Number(r.elapsed))) {
    parts.push(t("耗时 {dur}", { dur: fmt.dur(r.elapsed) }));
  }
  const hasRecCount = _hasVal(r.count) && !isNaN(Number(r.count));
  if (st !== "missing" && st !== "skipped" && hasRecCount
      && (Number(r.count) > 0 || st === "degraded")) {
    parts.push(t("数量 {n}", { n: fmt.num(r.count) }));
  } else if (st === "ok" && ((Number(lv.page) || 0) > 0 || (Number(lv.total) || 0) > 0)) {
    parts.push(t("数量 {n}", { n: fmt.num(Number(lv.page) || Number(lv.total)) }));
  }
  if (r.at) parts.push(fmt.datetime(r.at));
  return parts;
}

// 纯函数：计算顶部进度条（执行中合并 liveStages 与当前阶段百分比，空闲态沿用 task.progress）。
export function computeHeadProgress(task, liveStages, execActive) {
  const tk = task || {};
  const p = tk.progress || {};
  const list = tk.stages || [];
  const total = typeof p.total === "number" && p.total ? p.total : STAGES.length;
  const doneSet = { ok: true, degraded: true, skipped: true };

  let done = typeof p.done === "number" ? p.done
    : list.filter((s) => s && doneSet[s.status]).length;
  let percent = typeof p.percent === "number" ? p.percent : (total ? (100 * done) / total : 0);

  if (execActive && liveStages && typeof liveStages === "object") {
    let liveDone = 0;
    let runningFrac = 0;
    for (let i = 0; i < STAGES.length; i++) {
      const name = STAGES[i];
      const rec = stageOf(tk, name);
      const lv = liveStages[name] || {};
      const st = lv.status || rec.status || "missing";
      if (doneSet[st]) {
        liveDone++;
      } else if (st === "running") {
        const pct = _hasVal(lv.percent) && !isNaN(Number(lv.percent)) ? Number(lv.percent) : 0;
        runningFrac += Math.max(0, Math.min(1, pct / 100));
      }
    }
    done = liveDone;
    percent = total ? Math.min(100, Math.round(1000 * (liveDone + runningFrac) / total) / 10) : 0;
  }

  // 「当前阶段」只对能跑的阶段有意义（与 status.py 的 cur_ok 口径一致）。
  const cur = p.current || "";
  const curRec = cur ? stageOf(tk, cur) : null;
  const curOk = !!curRec && curRec.can_run !== false;
  return {
    done: done,
    total: total,
    percent: percent,
    current: curOk ? cur : "",
    currentBlocked: cur && !curOk ? cur : ""
  };
}

function setBar(bar, percent, cls) {
  const fill = bar.querySelector(".progress-fill");
  if (!fill) return;
  const p = Math.max(0, Math.min(100, Number(percent) || 0));
  fill.style.width = p + "%";
  fill.className = "progress-fill" + (cls ? " " + cls : "");
}

export function mount(ctx) {
  const taskId = ctx.params.id;
  let task = ctx.findRun(taskId);

  const root = el("div", { class: "view view-progress" });

  // ---------- 找不到任务 ----------
  if (!task) {
    root.appendChild(el("section", { class: "card" },
      el("div", { class: "card-body" },
        emptyState(t("找不到这个任务"),
          t("任务 {id} 不在当前工作目录下。可能是目录被移动，或者状态还没刷新。", { id: taskId }),
          el("button", {
            class: "btn btn-primary", type: "button",
            onclick: (ev) => {
              const btn = ev.currentTarget;
              btn.disabled = true;
              btn.textContent = t("拉取中…");
              ctx.loadState(true).then(() => {
                ctx.navigate(location.hash, true);
              }).catch((err) => {
                btn.disabled = false;
                btn.textContent = t("重新拉取状态");
                toast(t("刷新状态失败：{msg}", { msg: describeError(err) }), "error", 8000);
              });
            }
          }, t("重新拉取状态"))),
        el("div", { class: "pg-back" },
          el("a", { class: "btn btn-ghost", href: "#/tasks" }, t("回到任务列表")))
      )));
    return root;
  }

  // ---------- 执行期状态 ----------
  const initAct = (task.active_job && task.active_job.status === "running") ? task.active_job : null;
  const initLast = task.last_job || null;
  let lastJobInfo = initAct || initLast || null;
  let jobId = ctx.query.job || (initAct && initAct.job_id) || (initLast && initLast.job_id) || "";
  let es = null;
  let closedByUs = false;
  let sawTerminal = false;
  let execActive = !!(initAct || (ctx.query.job && (!initLast || initLast.job_id !== ctx.query.job || initLast.status === "running")));
  let tickTimer = null;
  let statePollTimer = null;
  let refreshDebounceTimer = null;
  let refreshInFlight = false;
  let liveFrom = 0;                // 当前阶段在本页开始计时的时刻
  let lastLogText = (lastJobInfo && lastJobInfo.last_line) ? String(lastJobInfo.last_line) : "";
  const liveStages = {};           // stage -> {status, percent, page, total, eta_seconds}
  if (initAct && initAct.cur_stage) {
    liveStages[initAct.cur_stage] = {
      status: "running",
      percent: initAct.percent,
      page: initAct.page,
      total: initAct.total,
      eta_seconds: initAct.eta_seconds
    };
  }
  let statusData = null;           // 来自 GET /api/runs/{id}/status 的汇总建议

  function settleRunningStages(finalStatus) {
    const target = (finalStatus === "done" || finalStatus === "ok") ? "ok" : "failed";
    Object.keys(liveStages).forEach((k) => {
      if (liveStages[k] && liveStages[k].status === "running") {
        liveStages[k] = Object.assign({}, liveStages[k], { status: target });
      }
    });
  }

  function hasActiveJob() {
    return execActive || !!(task.active_job && task.active_job.status === "running");
  }

  function canRunAll() {
    const r = stageOf(task, "render");
    return r.can_run !== false;
  }

  // ---------- 顶部 ----------
  const titleNode = el("h1", { class: "page-title", text: task.title || taskId });
  const idChip = el("span", { class: "chip", text: taskId });
  const metaNode = el("div", { class: "page-sub pg-head-meta" });
  const headBar = progressBar(0);
  const outLink = el("a", { class: "btn", href: taskHash(taskId, "output") }, t("查看成品"));
  const resumeAllBtn = el("button", {
    class: "btn btn-primary", type: "button",
    title: t("从断点继续运行剩余全部阶段（自动跳过已完成的页与阶段）"),
    onclick: (ev) => doRunAll(false, ev.currentTarget)
  }, t("继续跑完剩余阶段"));
  const restartAllBtn = el("button", {
    class: "btn", type: "button",
    title: t("带 --force 从头重新运行全部阶段（会覆盖已有中间产物）"),
    onclick: (ev) => doRunAll(true, ev.currentTarget)
  }, t("从头重跑全部"));
  const abortBtn = el("button", {
    class: "btn btn-danger", type: "button", title: t("中断这个任务正在执行的阶段"),
    onclick: () => doAbort()
  }, t("中断执行"));

  root.appendChild(el("div", { class: "page-head pg-head" },
    el("div", { class: "pg-head-main" },
      el("div", { class: "pg-head-title" }, titleNode, idChip),
      metaNode,
      el("div", { class: "pg-head-bar" }, headBar)
    ),
    el("div", { class: "page-head-actions pg-head-actions" },
      resumeAllBtn,
      restartAllBtn,
      outLink,
      abortBtn
    )
  ));

  // ---------- 当前活动状态栏（让用户一眼知道软件在干嘛） ----------
  const activityBar = el("section", { class: "card pg-activity" });

  function renderActivityBar() {
    clear(activityBar);
    const act = hasActiveJob();
    const e = elapsedOf();
    const p = progressOf();
    const curStage = e.running || (lastJobInfo && lastJobInfo.cur_stage) || "";
    const curLabel = curStage ? stageLabel(curStage) : t("准备中");

    if (act) {
      activityBar.className = "card pg-activity is-running";
      const liveCur = curStage ? (liveStages[curStage] || {}) : {};
      const detailBits = [];
      const lvPct = _hasVal(liveCur.percent) && !isNaN(Number(liveCur.percent)) ? Number(liveCur.percent) : 0;
      if (lvPct > 0) detailBits.push(fmt.percent(lvPct));
      if (Number(liveCur.total) > 0) {
        detailBits.push(t("页 {page}/{total}", { page: Number(liveCur.page) || 0, total: Number(liveCur.total) }));
      } else if (Number(liveCur.page) > 0) {
        detailBits.push(t("已产出 {n} 页", { n: fmt.num(liveCur.page) }));
      }
      if (Number(liveCur.eta_seconds) > 0) detailBits.push(t("剩余约 {dur}", { dur: fmt.dur(liveCur.eta_seconds) }));
      if (e.total > 0) detailBits.push(t("已用 {dur}", { dur: fmt.dur(e.total) }));
      activityBar.appendChild(el("div", { class: "pg-activity-row" },
        el("span", { class: "pg-activity-dot", "aria-hidden": "true" }),
        el("span", { class: "pg-activity-title", text: t("正在执行：{stage}", { stage: curLabel }) + (detailBits.length ? bi("（", " (") + detailBits.join(" · ") + bi("）", ")") : "") }),
        el("span", { class: "spacer" }),
        el("span", { class: "xs faint mono", text: jobId ? t("作业 {id}", { id: jobId }) : "" })
      ));
      if (lastLogText) {
        activityBar.appendChild(el("div", { class: "pg-activity-log mono xs", text: t("最新日志：{line}", { line: lastLogText }) }));
      }
      return;
    }

    if (lastJobInfo && (lastJobInfo.status === "failed" || lastJobInfo.status === "killed" || lastJobInfo.status === "aborted")) {
      activityBar.className = "card pg-activity is-warn";
      const label = lastJobInfo.status === "killed" ? t("已中断")
        : (lastJobInfo.status === "aborted" ? t("已中止") : t("上次执行失败"));
      const rcTxt = (lastJobInfo.rc !== null && lastJobInfo.rc !== undefined) ? t("（退出码 {rc}）", { rc: lastJobInfo.rc }) : "";
      activityBar.appendChild(el("div", { class: "pg-activity-row" },
        el("span", { class: "badge badge-danger", text: label }),
        el("span", { class: "pg-activity-title", text: (curStage ? curLabel + " · " : "") + label + rcTxt + t("，请查看右侧日志") })
      ));
      if (lastLogText) {
        activityBar.appendChild(el("div", { class: "pg-activity-log mono xs", text: t("最后输出：{line}", { line: lastLogText }) }));
      }
      return;
    }

    if (p.total && p.done >= p.total && task.has_epub) {
      activityBar.className = "card pg-activity is-ok";
      activityBar.appendChild(el("div", { class: "pg-activity-row" },
        el("span", { class: "badge badge-ok", text: t("已完成") }),
        el("span", { class: "pg-activity-title", text: t("全部阶段已完成，可点击「查看成品」下载或检查 EPUB。") })
      ));
      return;
    }

    activityBar.className = "card pg-activity";
    activityBar.appendChild(el("div", { class: "pg-activity-row" },
      el("span", { class: "badge badge-neutral", text: t("当前空闲") }),
      el("span", { class: "pg-activity-title", text: t("已完成 {done}/{total} 阶段；点击「继续跑完剩余阶段」即可断点续跑。", { done: p.done, total: p.total }) })
    ));
  }

  // ---------- 下一步建议卡（由 GET /api/runs/{id}/status 驱动） ----------
  const nextCard = el("section", { class: "card pg-next", hidden: true });

  function renderNextCard() {
    clear(nextCard);
    if (!statusData || !statusData.next) {
      nextCard.hidden = true;
      return;
    }
    const nxt = statusData.next || {};
    const decInfo = statusData.decisions || {};
    const probs = Array.isArray(statusData.problems) ? statusData.problems : [];
    const alerts = probs.filter(p => p && p.level === "error")
      .concat(probs.filter(p => p && p.level === "warn")).slice(0, 6);
    const unlocated = Number(decInfo.unlocatable);
    const blocked = !!statusData.blocked;

    nextCard.hidden = false;
    nextCard.className = "card pg-next" + (blocked ? " is-blocked" : (nxt.stage === "" ? " is-done" : ""));

    let actionNode = null;
    if (nxt.stage === "decisions") {
      if (decInfo.present === false) {
        actionNode = el("button", {
          class: "btn btn-primary", type: "button",
          onclick: (ev) => runToolStage("decisions", t("生成校对清单"), { from_: "all", merge: true }, ev.currentTarget)
        }, t("一键生成校对清单"));
      } else {
        actionNode = el("a", { class: "btn btn-primary", href: taskHash(taskId, "proofread") }, t("前往校对"));
      }
    } else if (nxt.stage && nxt.can_run) {
      const rec = stageOf(task, nxt.stage);
      const isMiss = (rec.status || "missing") === "missing";
      actionNode = el("button", {
        class: "btn btn-primary", type: "button",
        onclick: (ev) => doRerun(nxt.stage, ev.currentTarget, isMiss ? "run" : "rerun")
      }, t("一键运行「{stage}」", { stage: stageLabel(nxt.stage) }));
    } else if (nxt.stage && !nxt.can_run) {
      actionNode = el("button", {
        class: "btn", type: "button", disabled: true,
        title: nxt.why_not || t("当前阶段前置条件未满足")
      }, t("暂不可运行"));
    } else if (!nxt.stage && task.has_epub) {
      actionNode = el("a", { class: "btn btn-primary", href: taskHash(taskId, "output") }, t("查看成品"));
    }

    const headRow = el("div", { class: "pg-next-row" },
      el("div", { class: "pg-next-main" },
        el("div", { class: "pg-next-title" },
          el("span", { class: "badge " + (blocked ? "badge-danger" : (nxt.stage ? "badge-accent" : "badge-ok")),
            text: t("下一步建议") }),
          nxt.stage ? el("span", { class: "mono xs faint", text: stageLabel(nxt.stage) }) : null
        ),
        el("div", { class: "pg-next-say", text: nxt.say || t("请查看各阶段状态。") })
      ),
      actionNode ? el("div", { class: "pg-next-action" }, actionNode) : null
    );
    nextCard.appendChild(headRow);

    if (alerts.length || unlocated > 0) {
      const list = el("ul", { class: "pg-next-problems" });
      const link = (href, label) => el("a", { class: "btn btn-sm", href }, label);
      alerts.forEach((p) => {
        let action = null;
        if (task.has_epub && (p.kind === "note_broken" || p.kind === "note_anchor")) {
          action = link(taskHash(taskId, "output") + "?focus=notes", t("去定位脚注"));
        } else if (p.kind === "stale_source") {
          action = el("button", { class: "btn btn-sm", type: "button",
            onclick: ev => doRerun("layout", ev.currentTarget, "rerun") }, t("重跑版面"));
        } else if (task.has_epub && (p.kind === "dash" || p.kind === "qa_truncated")) {
          action = link(taskHash(taskId, "output") + "?focus=qa", t("查看质检"));
        }
        list.appendChild(el("li", { class: "is-" + p.level },
          el("span", null, (p.level === "error" ? t("[阻断] ") : t("[提示] ")) + p.say), action));
      });
      if (unlocated > 0) {
        list.appendChild(el("li", { class: "is-warn" },
          el("span", null, t("[提示] {n} 条校对建议在原页找不到对应行（未定位）", { n: unlocated })),
          link(taskHash(taskId, "proofread") + "?group=" + encodeURIComponent("未定位"), t("去补齐坐标"))));
      }
      nextCard.appendChild(list);
    }
  }

  function loadStatusCard() {
    return getRunStatus(taskId).then((st) => {
      if (!ctx.alive()) return;
      statusData = st || null;
      if (st && st.active_job && st.active_job.status === "running") {
        task.active_job = st.active_job;
        lastJobInfo = st.active_job;
        if (st.active_job.last_line) lastLogText = String(st.active_job.last_line);
        if (!es && !closedByUs && st.active_job.job_id) {
          connect(st.active_job.job_id);
        }
      } else if (st && st.last_job) {
        task.active_job = null;
        task.last_job = st.last_job;
        if (!execActive) {
          lastJobInfo = st.last_job;
          if (!lastLogText && st.last_job.last_line) lastLogText = String(st.last_job.last_line);
        }
      }
      renderActivityBar();
      renderHead();
      renderTimeline();
      renderNextCard();
      renderToolsCard();
    }).catch(() => {
      /* 状态接口失败时不打断时间线 */
    });
  }

  // ---------- 待校对提示卡 ----------
  const notice = el("section", { class: "pg-notice", hidden: true });
  const noticeText = el("div", { class: "pg-notice-text" });
  const noticeBtn = el("a", { class: "btn btn-primary", href: taskHash(taskId, "proofread") }, t("去校对"));
  notice.appendChild(el("span", { class: "pg-notice-icon", text: "!" }));
  notice.appendChild(noticeText);
  notice.appendChild(noticeBtn);

  function renderNotice() {
    const n = Number(task.pending_decisions) || 0;
    notice.hidden = n <= 0;
    clear(noticeText);
    if (n > 0) {
      noticeText.appendChild(el("div", { class: "pg-notice-title" },
        t("这本书还有 {n} 条待校对内容，校对后再生成成品效果更好", { n: fmt.num(n) })));
      noticeText.appendChild(el("div", { class: "pg-notice-sub" },
        t("校对结果会在写回后重建版面与成品，早校对早受益。")));
    }
  }

  // ---------- 左栏：阶段时间线 + 校对与质检工具 ----------
  const timeline = el("div", { class: "pg-timeline" });
  const timelineCard = el("section", { class: "card pg-timeline-card" },
    el("div", { class: "card-head" },
      el("h2", { class: "card-title", text: t("阶段时间线") }),
      el("span", { class: "card-sub", text: t("共 10 个步骤") })
    ),
    timeline
  );

  function findOcrAltInfo() {
    const dirs = (statusData && statusData.ocr && Array.isArray(statusData.ocr.dirs))
      ? statusData.ocr.dirs
      : [];
    const byName = new Map();
    dirs.forEach((d) => {
      if (d && d.name && Number(d.pages || 0) > 0) byName.set(d.name, d);
    });
    for (const cand of ["ocr_win", "ocr_tess", "ocr_alt"]) {
      if (byName.has(cand)) {
        const hit = byName.get(cand);
        return { name: cand, pages: Number(hit.pages || 0) };
      }
    }
    return null;
  }

  async function runToolStage(stage, title, params, btn) {
    const p = params || {};
    const alt = findOcrAltInfo();
    let msg = t("确定运行「{title}」吗？", { title });
    if (stage === "ocr2") {
      msg = t("仅运行第二引擎 OCR（Windows 原生优先，无则自动退回 Tesseract），输出到 ocr_win/ 或 ocr_tess/；已识别页会自动跳过，不会执行比对或改动校对清单。确定开始吗？");
    } else if (stage === "disagree") {
      msg = t("仅将主 OCR 与第二引擎 OCR（{src}）做交叉比对并生成分歧明细，不会直接改动校对清单。确定开始吗？", {
        src: p.ocr_alt || (alt ? alt.name : "ocr_win")
      });
    } else if (stage === "decisions" && p.with_dual) {
      const dualHint = alt
        ? t("检测到已有 {name} 共 {n} 页，已识别页自动跳过", { name: alt.name, n: fmt.num(alt.pages) })
        : t("Windows 原生优先，自动跳过已识别页");
      msg = t("将依次执行：① 补跑第二引擎 OCR（{hint}）→ ② 双引擎交叉比对 → ③ 汇总分歧/审核/修复/质检生成或合并校对清单（保留已有人工裁决与 L3 锁定）。确定开始吗？", { hint: dualHint });
    } else if (stage === "decisions") {
      msg = t("跳过第二引擎 OCR 与交叉比对，仅汇总当前磁盘上已有的分歧、审核（audit）、修复候选（fix）与质检结果到校对清单（保留已有人工裁决与 L3 锁定）。确定继续吗？");
    }
    const ok = await confirmDialog({
      title: title,
      message: msg,
      confirmText: t("开始运行"),
      cancelText: t("取消")
    });
    if (!ok || !ctx.alive()) return;
    const origText = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = t("启动中…"); }
    try {
      const res = await rerunStage(taskId, stage, { params: p });
      const jid = res && res.job_id ? String(res.job_id) : "";
      if (!jid) {
        if (btn) { btn.disabled = false; btn.textContent = origText; }
        toast(t("未获取到任务执行编号，暂时无法跟踪实时日志"), "error", 8000);
        return;
      }
      toast(t("已启动「{title}」，正在进入日志面板", { title }), "success");
      ctx.navigate(taskHash(taskId) + "?job=" + encodeURIComponent(jid));
    } catch (err) {
      if (btn && ctx.alive()) { btn.disabled = false; btn.textContent = origText; }
      if (ctx.alive()) toast(t("启动失败：{msg}", { msg: describeError(err) }), "error", 9000);
    }
  }

  const toolsBody = el("div", { class: "card-body pg-tools-list" });
  const toolsCard = el("section", { class: "card pg-tools-card" },
    el("div", { class: "card-head" },
      el("h2", { class: "card-title", text: t("校对与质检工具") }),
      el("span", { class: "card-sub", text: t("一键串联或单步运行") })
    ),
    toolsBody
  );

  function renderToolsCard() {
    clear(toolsBody);
    const alt = findOcrAltInfo();
    const decInfo = (statusData && statusData.decisions) || null;

    if (statusData) {
      const statusBar = el("div", { class: "pg-tools-status" },
        el("span", {
          class: "badge " + (alt ? "badge-ok" : "badge-neutral"),
          text: alt ? t("副 OCR：{name}（{n} 页）", { name: alt.name, n: fmt.num(alt.pages) }) : t("副 OCR：未生成")
        }),
        decInfo && decInfo.present
          ? el("span", {
              class: "badge badge-neutral",
              text: t("清单：待校 {pending} / 共 {total}", { pending: fmt.num(decInfo.pending || 0), total: fmt.num(decInfo.total || 0) })
            })
          : el("span", { class: "badge badge-neutral", text: t("清单：未生成") })
      );
      toolsBody.appendChild(statusBar);
    }

    toolsBody.appendChild(el("div", { class: "pg-tool-main" },
      el("button", {
        class: "btn btn-primary pg-tool-btn", type: "button",
        title: t("依次执行：第二引擎 OCR → 交叉比对 → 汇总并合并校对清单"),
        onclick: (ev) => runToolStage(
          "decisions", t("生成/合并校对清单"),
          { from_: "all", merge: true, with_dual: true },
          ev.currentTarget
        )
      }, t("生成/合并校对清单")),
      el("div", {
        class: "pg-tool-desc xs faint",
        text: t("依次执行：第二引擎 OCR → 交叉比对 → 汇总清单（已识别页自动跳过，保留人工裁决）")
      })
    ));

    const noAlt = !!statusData && !alt;
    toolsBody.appendChild(el("div", { class: "pg-tools-sep xs faint", text: t("或仅执行单步") }));
    toolsBody.appendChild(el("div", { class: "pg-tools-steps" },
      el("button", {
        class: "btn btn-sm pg-tool-btn", type: "button",
        title: t("只生成第二份 OCR（ocr_win/ 或 ocr_tess/），不比对、不改动校对清单"),
        onclick: (ev) => runToolStage("ocr2", t("仅运行第二引擎 OCR"), {}, ev.currentTarget)
      }, t("仅运行第二引擎 OCR")),
      el("button", {
        class: "btn btn-sm pg-tool-btn" + (noAlt ? " is-disabled" : ""),
        type: "button",
        "aria-disabled": noAlt ? "true" : null,
        title: noAlt
          ? t("尚未生成第二引擎 OCR（ocr_win/ 或 ocr_tess/），请先运行「仅运行第二引擎 OCR」或直接点上方「生成/合并校对清单」")
          : t("只对比主 OCR 与第二引擎 OCR（{src}）产出分歧，不改动校对清单", { src: alt ? alt.name : "ocr_win" }),
        onclick: (ev) => {
          if (noAlt) {
            toast(t("尚未生成第二引擎 OCR，请先运行「仅运行第二引擎 OCR」或直接点击「生成/合并校对清单」"), "warn", 6000);
            return;
          }
          runToolStage("disagree", t("仅双引擎交叉比对"), { ocr_alt: alt ? alt.name : "ocr_win" }, ev.currentTarget);
        }
      }, noAlt ? t("仅双引擎交叉比对（需先跑副 OCR）") : t("仅双引擎交叉比对")),
      el("button", {
        class: "btn btn-sm btn-ghost pg-tool-btn", type: "button",
        title: t("跳过第二引擎 OCR 与比对，仅将当前已有的审核/修复/质检/分歧结果合并进校对清单"),
        onclick: (ev) => runToolStage("decisions", t("仅汇总已有结果到清单"), { from_: "all", merge: true }, ev.currentTarget)
      }, t("仅汇总已有结果到清单"))
    ));
  }
  renderToolsCard();

  function stageHint(name, rec) {
    const bits = [STAGE_LABELS[name] + " · " + (STATUS_LABELS[rec.status] || rec.status || "")];
    if (STAGE_HINTS[name]) bits.push(STAGE_HINTS[name]);
    const st = rec.status || "missing";
    if (st !== "missing" && st !== "skipped" && _hasVal(rec.count)
        && (Number(rec.count) > 0 || st === "degraded")) {
      bits.push(t("数量 {n}", { n: rec.count }));
    }
    if (rec.elapsed) bits.push(t("耗时 {dur}", { dur: fmt.dur(rec.elapsed) }));
    if (rec.detail) bits.push(rec.detail);
    if (!rec.can_run && rec.why_not) bits.push(t("无法运行：{why}", { why: rec.why_not }));
    return bits.join("\n");
  }

  function stageRow(name, idx) {
    const rec = stageOf(task, name);
    const live = liveStages[name] || {};
    const status = live.status || rec.status || "missing";
    const running = status === "running";
    const hint = stageHint(name, rec);

    const metaParts = stageMetaParts(rec, live, status);

    const metaNodeRow = el("div", { class: "pg-stage-meta" });
    metaParts.forEach((text, i) => {
      if (i > 0) metaNodeRow.appendChild(el("span", { class: "dot-sep", text: "·" }));
      metaNodeRow.appendChild(el("span", { text: text }));
    });

    // 按钮分三种，区别在「这一阶段现在点下去会不会当场失败」：
    //   已跑过 -> 「重跑」（产物会被覆盖，确认文案要说清）；
    //   未跑 + 能跑 -> 「运行」（本来一个按钮都没有，所有未跑阶段都是死行）；
    //   未跑 + 跑不了 -> 禁用的「运行」+ 行内理由。
    // 最后一种最要紧：理由只挂在 title 上等于没写——鼠标不悬停就永远看不见，
    // 而这条理由（例如「文字层每页只有 10 个汉字」）恰恰是这个阶段永远跑不了的原因。
    const isMissing = status === "missing";
    const label = STAGE_LABELS[name] || name;
    const whyNot = String(rec.why_not || "");
    // 老后端没有 can_run 字段时按「能跑」处理：宁可让人点一下看到真实报错，
    // 也不要因为字段缺失把所有阶段一次性做成死按钮。
    const canRun = rec.can_run !== false;

    // 判据只有一条：**现在点下去会不会当场失败**。
    // 不能按「跑过没有」来分——跑过的阶段同样可能已经跑不动了：
    // 四本书的 render 都跑过，但源 PDF 已不在本机（input/<id>/source.pdf 没有），
    // 重跑必然 sys.exit；hegel 的 verify 状态是 ok，可 ocr_text 里一页 JSON 都没有，
    // 重跑同样必然失败。给一个点了就报错的按钮，比不给按钮更浪费时间。
    const runLabel = isMissing ? t("运行") : t("重跑");
    let actionBtn = null;
    if (canRun) {
      actionBtn = el("button", {
        class: "btn btn-sm btn-ghost pg-rerun pg-run", type: "button",
        title: isMissing ? t("只跑「{label}」这一阶段", { label }) : t("只重跑「{label}」这一阶段", { label }),
        onclick: (ev) => doRerun(name, ev.currentTarget, isMissing ? "run" : "rerun")
      }, runLabel);
    } else {
      actionBtn = el("button", {
        class: "btn btn-sm btn-ghost pg-rerun", type: "button", disabled: true,
        title: whyNot || t("这一阶段暂不可运行")
      }, runLabel);
    }

    const whyNode = (!canRun && whyNot)
      ? el("div", {
          class: "pg-stage-why" + (isMissing ? "" : " is-done"),
          text: (isMissing ? t("无法运行：") : t("暂不可重跑：")) + whyNot
        })
      : null;

    return el("div", { class: "pg-stage" + (running ? " is-running" : "") },
      el("div", { class: "pg-rail" },
        el("span", {
          class: "stage-dot " + statusClass(status),
          title: hint,
          text: String(idx + 1)
        })
      ),
      el("div", { class: "pg-stage-body" },
        el("div", { class: "pg-stage-top" },
          el("span", { class: "pg-stage-name", title: STAGE_HINTS[name] || "", text: label }),
          running ? el("span", { class: "pg-spin", title: t("正在执行") }) : null,
          el("span", { class: "spacer" }),
          el("span", { class: "pg-stage-status is-" + status, text: STATUS_LABELS[status] || status }),
          actionBtn
        ),
        metaNodeRow,
        rec.detail ? el("div", { class: "pg-stage-detail", text: rec.detail }) : null,
        whyNode
      )
    );
  }

  function proofreadRow(idx) {
    const info = proofreadTimelineInfo(task, statusData, liveStages);
    const running = info.status === "running";
    const tip = t("校对与复查（即便校对完毕，也可随时进入查看与修改）");
    const metaNodeRow = el("div", { class: "pg-stage-meta" });
    info.metaParts.forEach((text, i) => {
      if (i > 0) metaNodeRow.appendChild(el("span", { class: "dot-sep", text: "·" }));
      metaNodeRow.appendChild(el("span", { text: text }));
    });
    const entryLink = el("a", {
      class: "btn btn-sm " + (info.primary ? "btn-primary" : "btn-ghost") + " pg-rerun pg-run",
      href: taskHash(taskId, "proofread"),
      title: tip
    }, info.actionLabel);

    return el("div", { class: "pg-stage" + (running ? " is-running" : "") },
      el("div", { class: "pg-rail" },
        el("span", {
          class: "stage-dot " + statusClass(info.status),
          title: tip,
          text: String(idx + 1)
        })
      ),
      el("div", { class: "pg-stage-body" },
        el("div", { class: "pg-stage-top" },
          el("span", { class: "pg-stage-name", title: tip, text: t("校对") }),
          running ? el("span", { class: "pg-spin", title: t("正在执行") }) : null,
          el("span", { class: "spacer" }),
          el("span", { class: "pg-stage-status is-" + info.status, text: info.statusLabel }),
          entryLink
        ),
        metaNodeRow
      )
    );
  }

  function renderTimeline() {
    clear(timeline);
    TIMELINE_STEPS.forEach((name, idx) => {
      if (name === "proofread") timeline.appendChild(proofreadRow(idx));
      else timeline.appendChild(stageRow(name, idx));
    });
  }

  // ---------- 顶部信息 ----------
  function progressOf() {
    return computeHeadProgress(task, liveStages, hasActiveJob());
  }

  function elapsedOf() {
    let sum = 0;
    (task.stages || []).forEach((rec) => {
      if (rec && typeof rec.elapsed === "number" && !isNaN(rec.elapsed)) sum += rec.elapsed;
    });
    let running = "";
    STAGES.forEach((name) => {
      const st = (liveStages[name] || {}).status;
      const rec = stageOf(task, name);
      if (!running && (st === "running" || rec.status === "running")) running = name;
    });
    if (running && liveFrom) {
      sum += Math.max(0, (Date.now() - liveFrom) / 1000);
    }
    return { total: sum, running: running };
  }

  function renderHead() {
    titleNode.textContent = task.title || taskId;
    idChip.textContent = taskId;
    const p = progressOf();
    const e = elapsedOf();
    const current = e.running || p.current;
    setBar(headBar, p.percent, p.done >= p.total && p.total ? "is-ok" : "");

    clear(metaNode);
    metaNode.appendChild(el("span", { text: t("已完成 {done}/{total} 阶段", { done: p.done, total: p.total }) }));
    metaNode.appendChild(el("span", { class: "dot-sep", text: "·" }));
    metaNode.appendChild(el("span", {
      text: t("已用时间 {dur}", { dur: e.total > 0 ? fmt.dur(e.total) : "—" })
    }));
    if (current) {
      metaNode.appendChild(el("span", { class: "dot-sep", text: "·" }));
      metaNode.appendChild(el("span", {
        class: "pg-head-current",
        text: (e.running ? t("正在执行 ") : t("当前阶段 ")) + (STAGE_LABELS[current] || current)
      }));
    }
    metaNode.appendChild(el("span", { class: "dot-sep", text: "·" }));
    metaNode.appendChild(el("span", { text: fmt.percent(p.percent) }));

    if (task.has_epub) outLink.removeAttribute("hidden");
    else outLink.setAttribute("hidden", "");
    const active = hasActiveJob();
    const okAll = canRunAll();
    resumeAllBtn.disabled = active || !okAll;
    resumeAllBtn.title = active
      ? t("当前已有作业正在运行，请等待结束或先中断")
      : (okAll ? t("从断点继续运行剩余全部阶段（自动跳过已完成页与阶段）") : t("缺少源 PDF，无法续跑全流程"));
    restartAllBtn.disabled = active || !okAll;
    restartAllBtn.title = active
      ? t("当前已有作业正在运行，请等待结束或先中断")
      : (okAll ? t("带 --force 从头重新运行全部阶段（会覆盖已有产物）") : t("缺少源 PDF，无法重跑全流程"));
    abortBtn.disabled = !active;
    abortBtn.title = active
      ? t("中断这个任务正在执行的阶段")
      : t("当前没有正在执行的阶段");
  }

  // ---------- 右栏：日志 ----------
  const logBody = el("div", { class: "pg-log-body" });
  const logScroll = el("div", { class: "pg-log-scroll" });
  const logCount = el("span", { class: "pg-log-count faint", text: t("{n} 行", { n: 0 }) });
  const jumpBtn = el("button", {
    class: "btn btn-ghost btn-sm", type: "button", hidden: true,
    onclick: () => scrollToEnd(true)
  }, t("↓ 回到底部"));
  const streamState = el("span", { class: "pg-stream-state", text: "" });

  let stick = true;
  let activityDirty = false;

  function nearBottom() {
    return logScroll.scrollHeight - logScroll.scrollTop - logScroll.clientHeight < 48;
  }
  logScroll.addEventListener("scroll", () => {
    stick = nearBottom();
    jumpBtn.hidden = stick;
  });
  function scrollToEnd(force) {
    if (force) stick = true;
    logScroll.scrollTop = logScroll.scrollHeight;
    jumpBtn.hidden = stick;
  }

  logScroll.appendChild(logBody);

  const logCard = el("section", { class: "card pg-log-card" },
    el("div", { class: "card-head" },
      el("h2", { class: "card-title", text: t("日志") }),
      streamState,
      el("span", { class: "spacer" }),
      logCount,
      jumpBtn
    ),
    logScroll
  );

  const logBatcher = createLogBatcher({
    maxLines: MAX_LOG_LINES,
    onFlush: (batch, total) => {
      if (!ctx.alive()) return;
      const frag = document.createDocumentFragment();
      for (let i = 0; i < batch.length; i++) frag.appendChild(batch[i]);
      logBody.appendChild(frag);
      while (logBody.childNodes.length > MAX_LOG_LINES) logBody.removeChild(logBody.firstChild);
      logCount.textContent = t("{n} 行", { n: total });
      if (activityDirty) {
        activityDirty = false;
        renderActivityBar();
      }
      if (stick) scrollToEnd(false);
      else jumpBtn.hidden = false;
    }
  });

  function appendRow(node) {
    logBatcher.push(node);
  }

  function appendLog(data) {
    if (!data) return;
    const text = data.line === undefined || data.line === null ? "" : String(data.line);
    if (text.trim()) {
      lastLogText = text.trim().slice(0, 180);
      activityDirty = true;
    }
    const lbl = data.stage ? stageLabel(data.stage) : "";
    appendRow(el("div", { class: "pg-log-line" },
      el("span", { class: "pg-log-t", text: data.t ? fmt.time(data.t) : "" }),
      el("span", {
        class: "pg-log-tag" + (data.stage ? "" : " is-empty"),
        text: lbl || "—"
      }),
      el("span", { class: "pg-log-text", text: text })
    ));
  }

  // 本地时间 HH:MM:SS。不能拿 toISOString 交给 fmt.time：它是 UTC，
  // 东八区会差 8 小时（实测页面上出现 16:04 而真实时间是 00:04）。
  function nowClock() {
    const d = new Date();
    const p = (n) => (n < 10 ? "0" + n : String(n));
    return p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
  }

  function appendSys(text, kind) {
    appendRow(el("div", { class: "pg-log-line is-sys" + (kind ? " is-" + kind : "") },
      el("span", { class: "pg-log-t", text: nowClock() }),
      el("span", { class: "pg-log-tag is-empty", text: t("系统") }),
      el("span", { class: "pg-log-text", text: text })
    ));
  }

  function showNoJob() {
    logBatcher.reset();
    activityDirty = false;
    clear(logBody);
    logCount.textContent = t("{n} 行", { n: 0 });
    streamState.textContent = "";
    streamState.className = "pg-stream-state";
    logBody.appendChild(el("div", { class: "pg-log-note" },
      el("div", { class: "pg-log-note-title", text: t("这个任务当前没有正在执行的阶段") }),
      el("div", { class: "pg-log-note-sub",
        text: t("从任务列表或校对页发起处理后会自动跳转到这里；你也可以点击下方按钮刷新最新进度。") }),
      el("button", {
        class: "btn btn-primary", type: "button",
        onclick: (ev) => reloadState(ev.target)
      }, t("重新拉取状态"))
    ));
  }

  // ---------- 动作 ----------
  async function reloadState(btn) {
    if (btn) { btn.disabled = true; btn.textContent = t("拉取中…"); }
    try {
      await ctx.loadState(true);
      if (!ctx.alive()) return;
      const found = ctx.findRun(taskId);
      if (found) task = found;
      renderAll();
      loadStatusCard();
      toast(t("状态已更新"), "success");
    } catch (err) {
      if (ctx.alive()) toast(t("刷新状态失败：{msg}", { msg: describeError(err) }), "error", 8000);
    } finally {
      if (btn && ctx.alive()) { btn.disabled = false; btn.textContent = t("重新拉取状态"); }
    }
  }

  function clearLiveTimers() {
    if (tickTimer) { clearInterval(tickTimer); tickTimer = null; }
    if (statePollTimer) { clearInterval(statePollTimer); statePollTimer = null; }
    if (refreshDebounceTimer) { clearTimeout(refreshDebounceTimer); refreshDebounceTimer = null; }
  }

  function scheduleRefreshState(delayMs) {
    if (refreshDebounceTimer) clearTimeout(refreshDebounceTimer);
    refreshDebounceTimer = setTimeout(() => {
      refreshDebounceTimer = null;
      if (ctx.alive()) refreshState({ silent: true });
    }, delayMs || 400);
  }

  function refreshState(opts) {
    const silent = !!(opts && opts.silent);
    if (silent && refreshInFlight) return Promise.resolve();
    refreshInFlight = true;
    return ctx.loadState(true).then(() => {
      if (!ctx.alive()) return;
      const found = ctx.findRun(taskId);
      if (found) {
        task = found;
        // 已经落盘进入终态的阶段交回持久化数据（count / elapsed / at / skipped）接管
        const terminal = { ok: true, degraded: true, skipped: true, failed: true };
        Object.keys(liveStages).forEach((name) => {
          const lv = liveStages[name];
          const rec = stageOf(task, name);
          if (lv && lv.status !== "running" && terminal[rec.status]) {
            delete liveStages[name];
          }
        });
      }
      renderAll();
      loadStatusCard();
    }).catch((err) => {
      if (!silent && ctx.alive()) toast(t("刷新状态失败：{msg}", { msg: describeError(err) }), "error", 8000);
    }).finally(() => {
      refreshInFlight = false;
    });
  }

  async function doAbort() {
    if (!hasActiveJob() && !jobId) {
      toast(t("当前没有正在执行的阶段"), "warn");
      return;
    }
    const ok = await confirmDialog({
      title: t("中断执行"),
      message: t("中断会杀掉这一阶段的后台进程树，未写完的产物保持现状。确定要中断「{title}」当前正在执行的阶段吗？", {
        title: task.title || taskId
      }),
      confirmText: t("中断执行"),
      cancelText: t("继续运行"),
      danger: true
    });
    if (!ok) return;
    if (!ctx.alive()) return;
    abortBtn.disabled = true;
    abortBtn.textContent = t("中断中…");
    try {
      await abortRun(taskId);
      if (!ctx.alive()) return;
      closedByUs = true;
      settleRunningStages("killed");
      task.active_job = null;
      lastJobInfo = Object.assign({}, lastJobInfo || {}, { status: "killed", rc: null });
      closeStream(true);
      setStreamState(t("已中断"), "warn");
      appendSys(t("已发送中断请求，后台进程已停止"), "warn");
      logBatcher.flush();
      toast(t("已中断执行"), "success");
      renderAll();
      await refreshState();
    } catch (err) {
      if (ctx.alive()) toast(t("中断失败：{msg}", { msg: describeError(err) }), "error", 8000);
    } finally {
      if (ctx.alive()) {
        abortBtn.disabled = !hasActiveJob();
        abortBtn.textContent = t("中断执行");
      }
    }
  }

  async function doRunAll(force, btn) {
    const title = force ? t("从头重跑全部阶段") : t("继续跑完剩余阶段");
    const msg = force
      ? t("将带 --force 从头重新运行全部阶段（会覆盖已有页图/OCR/报告），确定继续吗？")
      : t("将沿用当前任务参数从断点继续执行剩余全部阶段（自动跳过已完成的页与阶段），确定开始吗？");
    const ok = await confirmDialog({
      title: title,
      message: msg,
      confirmText: force ? t("从头重跑") : t("继续运行"),
      cancelText: t("取消"),
      danger: !!force
    });
    if (!ok || !ctx.alive()) return;
    const origText = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = t("启动中…"); }
    try {
      const res = await rerunStage(taskId, "all", { params: { force: !!force } });
      const jid = res && res.job_id ? String(res.job_id) : "";
      if (!jid) {
        if (btn) { btn.disabled = false; btn.textContent = origText; }
        toast(t("未获取到任务执行编号，暂时无法跟踪实时日志"), "error", 8000);
        return;
      }
      toast(t("已启动「{title}」，正在连接日志", { title }), "success");
      ctx.navigate(taskHash(taskId) + "?job=" + encodeURIComponent(jid));
    } catch (err) {
      if (btn && ctx.alive()) { btn.disabled = false; btn.textContent = origText; }
      if (ctx.alive()) toast(t("启动失败：{msg}", { msg: describeError(err) }), "error", 9000);
    }
  }

  async function doRerun(stage, btn, mode) {
    const label = STAGE_LABELS[stage] || stage;
    const isRerun = mode !== "run";
    const ok = await confirmDialog({
      title: isRerun ? t("重跑阶段") : t("运行阶段"),
      message: isRerun
        ? t("将重新运行「{label}」阶段，沿用当前任务的已有参数，并覆盖该阶段此前生成的文件。确定继续吗？", { label })
        : t("将单独运行「{label}」阶段，沿用当前任务的已有参数；该阶段尚未生成过文件，不会覆盖已有结果。确定继续吗？", { label }),
      confirmText: isRerun ? t("重新运行") : t("运行此阶段"),
      cancelText: t("取消"),
      danger: isRerun
    });
    if (!ok || !ctx.alive()) return;
    const restLabel = isRerun ? t("重跑") : t("运行");
    if (btn) { btn.disabled = true; btn.textContent = t("启动中…"); }
    try {
      const res = await rerunStage(taskId, stage, {});
      const jid = res && res.job_id ? String(res.job_id) : "";
      if (!jid) {
        if (btn) { btn.disabled = false; btn.textContent = restLabel; }
        toast(t("未获取到任务执行编号，暂时无法跟踪实时日志"), "error", 8000);
        return;
      }
      toast(t("已启动「{title}」，正在进入日志面板", { title: label }), "success");
      ctx.navigate(taskHash(taskId) + "?job=" + encodeURIComponent(jid));
    } catch (err) {
      if (btn) { btn.disabled = false; btn.textContent = restLabel; }
      if (ctx.alive()) toast(t("启动失败：{msg}", { msg: describeError(err) }), "error", 9000);
    }
  }

  // ---------- 执行流 ----------
  function setStreamState(text, cls) {
    streamState.textContent = text || "";
    streamState.className = "pg-stream-state" + (cls ? " is-" + cls : "");
  }

  function closeStream(keepState) {
    sawTerminal = true;
    execActive = false;
    if (es) { try { es.close(); } catch (e) { /* 忽略 */ } }
    es = null;
    if (!keepState) setStreamState("", "");
    clearLiveTimers();
  }

  function connect(id) {
    jobId = id;
    closedByUs = false;
    sawTerminal = false;
    const knownFinished = lastJobInfo && lastJobInfo.job_id === id && lastJobInfo.status !== "running";
    execActive = !knownFinished;
    setStreamState(knownFinished ? t("回放上次执行日志") : t("正在接收日志"), knownFinished ? "ok" : "live");
    liveFrom = Date.now();
    if (execActive && !tickTimer) {
      tickTimer = setInterval(() => { if (ctx.alive()) { renderHead(); renderActivityBar(); } }, 1000);
    }
    if (execActive && !statePollTimer) {
      statePollTimer = setInterval(() => {
        if (ctx.alive() && execActive) refreshState({ silent: true });
      }, 5000);
    }
    appendSys(knownFinished ? t("加载上次执行日志 {id}", { id }) : t("连接执行流 {id}", { id }), "");

    es = openJobStream(id, {
      open: () => { if (!knownFinished) setStreamState(t("正在接收日志"), "live"); },
      log: (data) => appendLog(data),
      stage: (data) => {
        if (!data || !ctx.alive()) return;
        const prev = liveStages[data.stage] || {};
        liveStages[data.stage] = {
          status: data.status || "running",
          percent: data.percent,
          page: data.page,
          total: data.total,
          eta_seconds: data.eta_seconds
        };
        if (data.status === "running") {
          lastJobInfo = Object.assign({}, lastJobInfo || {}, {
            job_id: id, status: "running", cur_stage: data.stage
          });
        }
        if (prev.status !== "running" && data.status === "running") {
          liveFrom = Date.now();
          appendSys(t("开始「{stage}」", { stage: stageLabel(data.stage) }), "");
        }
        if (prev.status !== data.status) {
          scheduleRefreshState(400);
        }
        renderActivityBar();
        renderHead();
        renderTimeline();
      },
      done: (data) => {
        const status = data && data.status ? data.status : "";
        const label = data && data.stage ? stageLabel(data.stage) : t("阶段");
        if (data && data.stage) liveStages[data.stage] = { status: status || "ok" };
        settleRunningStages(status);
        task.active_job = null;
        appendSys(t("{label} 结束：{status}", { label, status: STATUS_LABELS[status] || status || t("未知") }) +
          (data && data.elapsed !== undefined && data.elapsed !== null ? t("，用时 {dur}", { dur: fmt.dur(data.elapsed) }) : "") +
          (data && data.rc !== undefined ? t("（退出码 {rc}）", { rc: data.rc }) : ""),
          status === "ok" ? "ok" : "warn");
        logBatcher.flush();
        setStreamState(t("本阶段已结束"), status === "ok" ? "ok" : "warn");
        closeStream(true);
        renderAll();
        refreshState();
      },
      job: (data) => {
        const status = data && data.status ? data.status : "unknown";
        const jobLabelMap = { done: "已完成", failed: "失败", killed: "已中断", aborted: "已中止", running: "进行中" };
        const jobLabel = jobLabelMap[status] ? t(jobLabelMap[status]) : (STATUS_LABELS[status] || status);
        settleRunningStages(status);
        task.active_job = null;
        lastJobInfo = Object.assign({}, lastJobInfo || {}, {
          job_id: id, status: status, rc: data ? data.rc : null
        });
        appendSys(t("执行结束：{status}", { status: jobLabel }) + (data && data.rc !== undefined && data.rc !== null ? t("（退出码 {rc}）", { rc: data.rc }) : ""),
          status === "done" ? "ok" : "warn");
        logBatcher.flush();
        setStreamState(t("执行已结束：{status}", { status: jobLabel }), status === "done" ? "ok" : "warn");
        closeStream(true);
        renderAll();
        refreshState();
      },
      error: () => {
        if (closedByUs || sawTerminal) {
          if (es) { try { es.close(); } catch (e) { /* 忽略 */ } }
          es = null;
          return;
        }
        setStreamState(t("日志流断开，正在确认执行状态"), "warn");
        appendSys(t("日志流断开，正在确认执行状态…"), "warn");
        jobStatus(jobId).then((info) => {
          if (!ctx.alive()) return;
          if (!info || info.status === "running") {
            setStreamState(t("正在接收日志"), "live");
            return;
          }
          const jobLabelMap = { done: "已完成", failed: "失败", killed: "已中断", running: "进行中" };
          const jobLabel = jobLabelMap[info.status] ? t(jobLabelMap[info.status]) : (STATUS_LABELS[info.status] || info.status);
          appendSys(t("当前执行状态：{status}，连接已关闭", { status: jobLabel }), "");
          setStreamState(t("执行已结束"), info.status === "done" ? "ok" : "warn");
          closeStreamSafely();
          refreshState();
        }).catch(() => {
          if (!ctx.alive()) return;
          // 连执行记录都查不到（404）：这条执行已经不在后端了，别再假装还在收日志
          execActive = false;
          sawTerminal = true;
          closeStreamSafely();
          setStreamState(t("这条执行已不存在"), "warn");
          appendSys(t("找不到这条执行记录，可能服务重启过；页面显示的是当前阶段状态"), "warn");
          logBatcher.flush();
          renderHead();
        });
      }
    });
  }

  function closeStreamSafely() {
    if (es) { try { es.close(); } catch (e) { /* 忽略 */ } }
    es = null;
    clearLiveTimers();
  }

  // ---------- 组装 ----------
  const leftCol = el("div", { class: "pg-left" }, timelineCard, toolsCard);
  const layout = el("div", { class: "pg-layout" }, leftCol, logCard);

  function renderAll() {
    renderHead();
    renderActivityBar();
    renderTimeline();
    renderNotice();
    renderNextCard();
  }

  root.appendChild(activityBar);
  root.appendChild(nextCard);
  root.appendChild(notice);
  root.appendChild(layout);
  renderAll();
  loadStatusCard();

  if (jobId) {
    connect(jobId);
  } else {
    showNoJob();
  }

  // ---------- cleanup：切走页面必须关掉 EventSource ----------
  if (typeof ctx.setDirtyCheck === "function") {
    ctx.setDirtyCheck(() => execActive ? t("当前任务正在运行并输出实时日志，刷新将中断日志流。") : "");
  }

  root.__cleanup = function () {
    closedByUs = true;
    logBatcher.reset();
    if (es) { try { es.close(); } catch (e) { /* 忽略 */ } }
    es = null;
    clearLiveTimers();
    if (typeof ctx.setDirtyCheck === "function") ctx.setDirtyCheck(null);
  };
  return root;
}
