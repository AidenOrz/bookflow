// 校对页右栏：候选对比、历史记录与裁决操作面板。
import { el, clear, fmt, toast, kbd } from "../ui.js";
import { t, bi } from "../i18n.js";
import { fetchPageLines, relocateDecision, describeError } from "../api.js";
import { keyLabel, keys } from "../keys.js";
import { VERDICT_LABEL, renderDiffSide, plainSide, hasCandidateB, shouldHighlightDiff } from "./diff.js";

function renderRelocate(ctx, item) {
  const { decideHost, totalPages } = ctx;
  const original = Number(item.page?.match(/\d+/)?.[0]) || 1;
  const suggestion = item.suggestion || "";
  const why = item.why || "";
  const quoted = why.match(/「[^」]+」|“[^”]+”/g);
  const context = quoted ? quoted.join(" ") : why.replace(/p-\d+\.png(?:\.json)?/g, "");
  const keywords = new Set(`${suggestion} ${context}`.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []);
  let page, pageName, lines, seq = 0;

  const prev = el("button", { class: "btn btn-sm", type: "button",
    onclick: () => showPage(page - 1) }, t("上一页"));
  const next = el("button", { class: "btn btn-sm", type: "button",
    onclick: () => showPage(page + 1) }, t("下一页"));
  const jump = el("input", { class: "input input-sm", type: "number", min: 1, max: totalPages || null,
    "aria-label": t("原页页码"), onkeydown: ev => {
      if (ev.key === "Enter") showPage(jump.value ? Math.trunc(jump.valueAsNumber) : page);
    }, onblur: () => { jump.value = page; } });
  const search = el("input", { class: "input input-sm", type: "search",
    placeholder: t("搜索本页文字…"), "aria-label": t("搜索本页文字"), oninput: renderLines });
  const list = el("div", { class: "pr-lines" });
  const panel = el("fieldset", { class: "pr-relocate" },
    el("div", { class: "pr-cand-head" }, t("人工补齐真实坐标"),
      el("span", { class: "spacer" }), item.page,
      el("span", { class: "badge badge-warn" }, t("未定位"))),
    el("div", { class: "pr-relocate-hint" },
      el("strong", null, suggestion || t("（无建议）")),
      el("div", { class: "muted" }, why || t("原页里找不到含该文字的行。"))),
    el("div", { class: "pr-page-nav" }, prev, bi("第", "Page"), jump, totalPages ? bi(` / ${totalPages} 页`, ` / ${totalPages}`) : bi("页", ""), next),
    search, list,
    el("div", { class: "pr-foot" },
      el("button", { class: "btn btn-sm btn-ghost", type: "button",
        onclick: () => save("invalidate") }, t("标记为失效（无需修改）")),
      el("span", { class: "spacer" }),
      el("button", { class: "btn btn-sm", type: "button", onclick: () => ctx.move(-1) }, t("上一条")),
      el("button", { class: "btn btn-sm", type: "button", onclick: () => ctx.move(1) }, t("下一条"))));
  decideHost.appendChild(panel);
  showPage(original);

  async function showPage(n) {
    const request = ++seq;
    const num = Number.isFinite(n) ? Math.trunc(n) : (page || 1);
    page = Math.max(1, totalPages ? Math.min(num, totalPages) : num);
    pageName = `p-${String(page).padStart(3, "0")}.png`;
    jump.value = page;
    prev.disabled = page === 1;
    next.disabled = !!totalPages && page >= totalPages;
    lines = null;
    list.textContent = t("正在读取原文行…");
    ctx.previewPage(pageName);
    try {
      const result = await fetchPageLines(ctx.taskId, pageName);
      if (request !== seq || !panel.isConnected) return;
      lines = result.lines || [];
      renderLines();
    } catch (err) {
      if (request === seq && panel.isConnected) list.textContent = describeError(err);
    }
  }

  function renderLines() {
    if (!lines) return;
    const query = search.value.trim().toLowerCase();
    const visible = lines.filter(line => (line.text || "").toLowerCase().includes(query));
    let best = null, bestMatch = 0;
    for (const line of visible) {
      const text = (line.text || "").toLowerCase();
      let matched = 0;
      for (const word of keywords) {
        if (text.includes(word)) matched += word.length;
      }
      if (matched > bestMatch) { best = line; bestMatch = matched; }
    }
    clear(list);
    list.scrollTop = 0;
    if (!visible.length) list.textContent = lines.length ? t("没有匹配的行") : t("本页没有可绑定的行");
    for (const line of visible) {
      const row = el("div", { class: "pr-line" },
        el("div", { class: "pr-line-meta" }, `y0: ${line.y0 ?? "—"} · ${line.region || "—"}`,
          line === best ? el("span", { class: "badge badge-accent" }, t("推荐")) : null,
          el("span", { class: "spacer" }),
          el("button", { class: "btn btn-sm", type: "button", disabled: line.y0 == null,
            onclick: () => save("rebind", line) }, t("绑定此行"))),
        el("div", { text: line.text || "" }));
      if (line === best) list.prepend(row);
      else list.appendChild(row);
    }
  }

  async function save(action, line) {
    panel.disabled = true;
    try {
      const result = await relocateDecision(ctx.taskId, {
        key: item.key, action, base_revision: ctx.getBaseRevision(),
        actor: ctx.getActor(), lease_token: ctx.getLeaseToken() || undefined,
        ...(line && { page: pageName, y0: line.y0, text: line.text })
      });
      if (!ctx.alive()) return;
      ctx.setBaseRevision(result.revision);
      toast(line ? t("已补齐坐标并归入校对清单") : t("已标记为失效"), "success");
    } catch (err) {
      if (!ctx.alive()) return;
      if (err.status !== 409) {
        panel.disabled = false;
        toast(describeError(err), "error");
        return;
      }
      toast(t("清单或编辑锁已变更，本次操作未保存。请在刷新后重新核对。"), "warn");
    }
    ctx.loadDecisions().catch(err => {
      toast(t("刷新清单失败：{msg}", { msg: describeError(err) }), "error");
    });
  }
}

export function renderDecide(ctx) {
  const { decideHost, local } = ctx;
  clear(decideHost);
  const item = ctx.current();
  const data = ctx.getData();
  const currentGroup = ctx.getCurrentGroup();

  if (!item) {
    decideHost.appendChild(el("div", { class: "pr-noitem" },
      el("div", { class: "empty-title", text: t("没有待校对的条目") }),
      el("div", { class: "empty-desc", text: t("这个分组下已经没有条目了。") })
    ));
    return;
  }

  if (item.unlocated) {
    renderRelocate(ctx, item);
    return;
  }

  const v = ctx.verdictOf(item);

  decideHost.appendChild(el("div", { class: "pr-loc" },
    el("span", { text: item.page || "?" }),
    item.y0 !== undefined && item.y0 !== null ? el("span", { text: "@" + item.y0 }) : null,
    item.occ && item.occ.total > 1
      ? el("span", { class: "badge badge-neutral",
          text: t("本行第 {ord} 处 / 共 {total} 处", { ord: item.occ.ordinal || 1, total: item.occ.total }) })
      : null,
    item.level === "L3"
      ? el("span", { class: "badge badge-warn", text: t("人工复核") })
      : (item.level === "L2" ? el("span", { class: "badge badge-accent", text: t("规则批改") }) : null),
    item.conflict_locked
      ? el("span", { class: "badge badge-err", text: t("多次改动已锁定") })
      : null,
    el("span", { class: "spacer" }),
    v ? el("span", { class: "badge badge-ok", text: VERDICT_LABEL[v] || v }) : null
  ));

  if (item.by || item.at || (Array.isArray(item.history) && item.history.length)) {
    const meta = el("div", { class: "pr-meta-row" });
    if (item.by) {
      meta.appendChild(el("span", { class: "badge badge-neutral", text: t("处理人：{by}", { by: item.by }) }));
    }
    if (item.at) {
      meta.appendChild(el("span", { class: "faint", text: String(item.at).replace("T", " ") }));
    }
    if (Array.isArray(item.history) && item.history.length) {
      meta.appendChild(el("span", { class: "badge badge-warn",
        text: t("修改记录 {n} 次", { n: item.history.length }) }));
    }
    decideHost.appendChild(meta);
  }

  if (Array.isArray(item.history) && item.history.length) {
    const histBox = el("div", { class: "pr-history" },
      el("div", { class: "faint", text: t("历史修改记录：") })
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

  if (item.need_line_confirm) {
    decideHost.appendChild(el("div", { class: "pr-unloc-note" },
      el("span", { text: "⚠" }),
      el("span", { text: t("这一条定位不可靠（同页有多处相同文字，机器认不出是哪一处）。请对照原页图确认整行内容后用「自行输入」提交。") })
    ));
  }

  const hasB = hasCandidateB(item);
  const showDiff = shouldHighlightDiff(item);

  const aBody = el("div", { class: "pr-cand-body" });
  if (showDiff) aBody.appendChild(renderDiffSide(item.diff, "a", item.A));
  else aBody.appendChild(plainSide(item.A));
  const aBox = el("div", { class: "pr-cand" + (v === "A" ? " is-chosen" : "") },
    el("div", { class: "pr-cand-head" }, hasB ? t("A 候选") : t("A 原文"),
      !hasB ? el("span", { class: "badge badge-neutral", text: t("无自动替换建议") }) : null,
      el("span", { class: "spacer" }),
      v === "A" ? el("span", { class: "badge badge-accent", text: t("已选") }) : null),
    aBody,
    !hasB && item.note ? el("div", { class: "pr-cand-note", text: item.note }) : null,
    !hasB ? el("div", { class: "pr-cand-note", text: t("本条仅待对照原图核对原文：识别正确点「采用 A」，有误点「自行输入」修改。") }) : null
  );
  decideHost.appendChild(aBox);

  if (hasB) {
    const bBody = el("div", { class: "pr-cand-body" });
    if (showDiff) bBody.appendChild(renderDiffSide(item.diff, "b", item.B));
    else bBody.appendChild(plainSide(item.B));
    const bBox = el("div", { class: "pr-cand" + (v === "B" ? " is-chosen" : "") },
      el("div", { class: "pr-cand-head" }, t("B 候选"),
        el("span", { class: "spacer" }),
        v === "B" ? el("span", { class: "badge badge-accent", text: t("已选") }) : null),
      bBody,
      item.note ? el("div", { class: "pr-cand-note", text: item.note }) : null
    );
    decideHost.appendChild(bBox);
  }

  const customWrap = el("div", { class: "pr-custom", hidden: true });
  const customInput = el("textarea", {
    class: "textarea", rows: "3",
    placeholder: t("输入这一行的正确文字，将整行覆盖")
  });
  customInput.value = v === "C" && local.has(item.key) ? (local.get(item.key).replacement || "")
                  : (item.B || item.A || "");
  customWrap.appendChild(customInput);
  customWrap.appendChild(el("div", { class: "field-hint", text: t("整行覆盖：把这一行的完整内容写对，不只是改那个字。") }));

  const actions = el("div", { class: "pr-actions" });
  const lockAB = !!item.need_line_confirm;
  const btnA = el("button", { class: "pr-btn pr-btn-a", type: "button",
    disabled: lockAB,
    title: lockAB ? t("定位不可靠，必须整行确认") : "",
    onclick: () => ctx.judge("A") },
    el("span", { class: "pr-btn-label", text: hasB ? t("采用 A") : t("采用 A（保留原文）") }), kbd(keyLabel(keys().useA)));
  const btnB = el("button", { class: "pr-btn pr-btn-b", type: "button",
    disabled: lockAB || !hasB,
    title: lockAB ? t("定位不可靠，必须整行确认") : (!hasB ? t("本条没有 B 候选，请采用 A 保留原文或点「自行输入」") : ""),
    onclick: () => ctx.judge("B") },
    el("span", { class: "pr-btn-label", text: t("采用 B") }), kbd(keyLabel(keys().useB)));
  const btnC = el("button", { class: "pr-btn pr-btn-c", type: "button",
    onclick: () => { customWrap.hidden = false; customInput.focus(); } },
    el("span", { class: "pr-btn-label", text: t("自行输入") }), kbd(keyLabel(keys().useC)));
  const btnS = el("button", { class: "pr-btn pr-btn-s", type: "button", onclick: () => ctx.judge("?") },
    el("span", { class: "pr-btn-label", text: t("跳过这一条") }), kbd(keyLabel(keys().skip)));

  actions.appendChild(btnA);
  actions.appendChild(btnB);
  actions.appendChild(btnC);
  actions.appendChild(btnS);
  decideHost.appendChild(actions);
  decideHost.appendChild(customWrap);
  decideHost.appendChild(el("div", { class: "field-hint", text: t("自行输入后按 Ctrl+Enter 确认") }));

  customInput.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
      ev.preventDefault();
      const text = customInput.value;
      if (!text) { toast(t("请先输入内容"), "warn"); return; }
      ctx.judge("C", text);
    }
  });

  const groupTotal = currentGroup === "全部"
    ? Number((data && data.total) || ctx.groupItems().length)
    : ctx.groupItems().length;
  decideHost.appendChild(el("div", { class: "pr-foot" },
    el("span", null, bi("本组 ", "Group: "), el("b", { text: fmt.num(groupTotal) }), bi(" 条，已处理 ", " items, done "),
      el("b", { text: fmt.num(ctx.groupDoneCount()) }), bi(" 条", "")),
    el("span", { class: "spacer" }),
    el("button", { class: "btn btn-sm", type: "button", onclick: () => ctx.move(-1) }, t("上一条")),
    el("button", { class: "btn btn-sm", type: "button", onclick: () => ctx.move(1) }, t("下一条"))
  ));

  if (currentGroup !== "全部") {
    const n = ctx.groupItems().length;
    const groupHasB = ctx.groupItems().some((it) =>
      hasCandidateB(it) && !it.need_line_confirm && !it.unlocated && !it.conflict_locked);
    if (n > 1) {
      decideHost.appendChild(el("div", { class: "pr-foot pr-group-actions" },
        el("button", {
          class: "btn btn-sm", type: "button",
          onclick: () => ctx.adoptWholeGroup("A")
        }, t("整组采用 A（保留原文，{n} 条）", { n: fmt.num(n) })),
        groupHasB ? el("button", {
          class: "btn btn-sm", type: "button",
          onclick: () => ctx.adoptWholeGroup("B")
        }, t("整组采用 B（{n} 条）", { n: fmt.num(n) })) : null
      ));
    }
  }
}
