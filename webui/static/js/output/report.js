// 成品页 · 统计卡、质检明细与执行记录子模块（纯 DOM 构建）。
import { el, clear, fmt, emptyState, STAGES, STAGE_LABELS, STATUS_LABELS, statusClass } from "../ui.js";
import { pageUrl } from "../api.js";
import { paramLabel, formatParamValue } from "../params.js";
import { padPageName } from "./gallery.js";

export const QA_LEVEL = {
  error: { label: "错误", cls: "badge-danger" },
  warn: { label: "警告", cls: "badge-warn" },
  info: { label: "提示", cls: "badge-neutral" }
};

// 质检问题的类型名 -> 人话（与后端 qa.py 及 docs/AGENT_CONTRACT.md 对齐）。
export const QA_KIND_LABELS = {
  EMPTY_PAGE: "整页无文字", SPARSE_PAGE: "页面过空", SHORT_LINE: "可疑短行",
  LOW_SCORE: "低可信度行", SHORT_PARA: "过短段落", NO_END_PUNCT: "段末无标点",
  DUP_PARA: "重复段落", 断句被切开: "段落被页尾切开", 疑似连读: "疑似两段连读",
  FN_NO_DEF: "脚注缺定义", FN_NO_REF: "脚注缺引用", FN_DUP_REF: "脚注重复引用",
  DASH_SUSPECT: "疑似破折号误识"
};

export function qaBadge(level) {
  const cfg = QA_LEVEL[level] || QA_LEVEL.info;
  return el("span", { class: "badge " + cfg.cls, text: cfg.label });
}

export function statCard(label, value, sub) {
  return el("div", { class: "card op-stat" },
    el("div", { class: "op-stat-value", text: value }),
    el("div", { class: "op-stat-label", text: label }),
    sub ? el("div", { class: "op-stat-sub", text: sub }) : null
  );
}

export function renderStatsPanel(statsHost, rep) {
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

export function renderQaPanel(qaHost, taskId, rep, openCompare) {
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
      const openQaPage = hasPage ? () => openCompare({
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

export function renderManifestPanel(manifestHost, doc) {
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
