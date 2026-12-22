// 校对页右栏：候选对比、历史记录与裁决操作面板。
import { el, clear, fmt, toast, kbd } from "../ui.js";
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
    onclick: () => showPage(page - 1) }, "上一页");
  const next = el("button", { class: "btn btn-sm", type: "button",
    onclick: () => showPage(page + 1) }, "下一页");
  const jump = el("input", { class: "input input-sm", type: "number", min: 1, max: totalPages || null,
    "aria-label": "原页页码", onkeydown: ev => {
      if (ev.key === "Enter") showPage(jump.value ? Math.trunc(jump.valueAsNumber) : page);
    }, onblur: () => { jump.value = page; } });
  const search = el("input", { class: "input input-sm", type: "search",
    placeholder: "搜索本页文字…", "aria-label": "搜索本页文字", oninput: renderLines });
  const list = el("div", { class: "pr-lines" });
  const panel = el("fieldset", { class: "pr-relocate" },
    el("div", { class: "pr-cand-head" }, "人工补齐真实坐标",
      el("span", { class: "spacer" }), item.page,
      el("span", { class: "badge badge-warn" }, "未定位")),
    el("div", { class: "pr-relocate-hint" },
      el("strong", null, suggestion || "（无建议）"),
      el("div", { class: "muted" }, why || "原页里找不到含该文字的行。")),
    el("div", { class: "pr-page-nav" }, prev, "第", jump, totalPages ? ` / ${totalPages} 页` : "页", next),
    search, list,
    el("div", { class: "pr-foot" },
      el("button", { class: "btn btn-sm btn-ghost", type: "button",
        onclick: () => save("invalidate") }, "标记为失效（无需修改）"),
      el("span", { class: "spacer" }),
      el("button", { class: "btn btn-sm", type: "button", onclick: () => ctx.move(-1) }, "上一条"),
      el("button", { class: "btn btn-sm", type: "button", onclick: () => ctx.move(1) }, "下一条")));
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
    list.textContent = "正在读取原文行…";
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
    if (!visible.length) list.textContent = lines.length ? "没有匹配的行" : "本页没有可绑定的行";
    for (const line of visible) {
      const row = el("div", { class: "pr-line" },
        el("div", { class: "pr-line-meta" }, `y0: ${line.y0 ?? "—"} · ${line.region || "—"}`,
          line === best ? el("span", { class: "badge badge-accent" }, "推荐") : null,
          el("span", { class: "spacer" }),
          el("button", { class: "btn btn-sm", type: "button", disabled: line.y0 == null,
            onclick: () => save("rebind", line) }, "绑定此行")),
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
      toast(line ? "已补齐坐标并归入校对清单" : "已标记为失效", "success");
    } catch (err) {
      if (!ctx.alive()) return;
      if (err.status !== 409) {
        panel.disabled = false;
        toast(describeError(err), "error");
        return;
      }
      toast("清单或编辑锁已变更，本次操作未保存。请在刷新后重新核对。", "warn");
    }
    ctx.loadDecisions().catch(err => {
      toast("刷新清单失败：" + describeError(err), "error");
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
      el("div", { class: "empty-title", text: "没有待校对的条目" }),
      el("div", { class: "empty-desc", text: "这个分组下已经没有条目了。" })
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

  const hasB = hasCandidateB(item);
  const showDiff = shouldHighlightDiff(item);

  // A 候选 / 原文
  const aBody = el("div", { class: "pr-cand-body" });
  if (showDiff) aBody.appendChild(renderDiffSide(item.diff, "a", item.A));
  else aBody.appendChild(plainSide(item.A));
  const aBox = el("div", { class: "pr-cand" + (v === "A" ? " is-chosen" : "") },
    el("div", { class: "pr-cand-head" }, hasB ? "A 候选" : "A 原文",
      !hasB ? el("span", { class: "badge badge-neutral", text: "无自动替换建议" }) : null,
      el("span", { class: "spacer" }),
      v === "A" ? el("span", { class: "badge badge-accent", text: "已选" }) : null),
    aBody,
    !hasB && item.note ? el("div", { class: "pr-cand-note", text: item.note }) : null,
    !hasB ? el("div", { class: "pr-cand-note", text: "本条仅待对照原图核对原文：识别正确点「采用 A」，有误点「自行输入」修改。" }) : null
  );
  decideHost.appendChild(aBox);

  // B 候选（单候选无 B 时隐藏空框，避免诱导误判）
  if (hasB) {
    const bBody = el("div", { class: "pr-cand-body" });
    if (showDiff) bBody.appendChild(renderDiffSide(item.diff, "b", item.B));
    else bBody.appendChild(plainSide(item.B));
    const bBox = el("div", { class: "pr-cand" + (v === "B" ? " is-chosen" : "") },
      el("div", { class: "pr-cand-head" }, "B 候选",
        el("span", { class: "spacer" }),
        v === "B" ? el("span", { class: "badge badge-accent", text: "已选" }) : null),
      bBody,
      item.note ? el("div", { class: "pr-cand-note", text: item.note }) : null
    );
    decideHost.appendChild(bBox);
  }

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
    onclick: () => ctx.judge("A") },
    el("span", { class: "pr-btn-label", text: hasB ? "采用 A" : "采用 A（保留原文）" }), kbd(keyLabel(keys().useA)));
  const btnB = el("button", { class: "pr-btn pr-btn-b", type: "button",
    disabled: lockAB || !hasB,
    title: lockAB ? "定位不可靠，必须整行确认" : (!hasB ? "本条没有 B 候选，请采用 A 保留原文或点「自行输入」" : ""),
    onclick: () => ctx.judge("B") },
    el("span", { class: "pr-btn-label", text: "采用 B" }), kbd(keyLabel(keys().useB)));
  const btnC = el("button", { class: "pr-btn pr-btn-c", type: "button",
    onclick: () => { customWrap.hidden = false; customInput.focus(); } },
    el("span", { class: "pr-btn-label", text: "自行输入" }), kbd(keyLabel(keys().useC)));
  const btnS = el("button", { class: "pr-btn pr-btn-s", type: "button", onclick: () => ctx.judge("?") },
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
      ctx.judge("C", text);
    }
  });

  // 底部状态行
  // 「全部」这一组的条数要用全书总数，不是当前加载的子集：
  // 默认只拉 eyes 的 999 条，标成「本组 999 条」会让人以为全书只有 999 条
  const groupTotal = currentGroup === "全部"
    ? Number((data && data.total) || ctx.groupItems().length)
    : ctx.groupItems().length;
  decideHost.appendChild(el("div", { class: "pr-foot" },
    el("span", null, "本组 ", el("b", { text: fmt.num(groupTotal) }), " 条，已处理 ",
      el("b", { text: fmt.num(ctx.groupDoneCount()) }), " 条"),
    el("span", { class: "spacer" }),
    el("button", { class: "btn btn-sm", type: "button", onclick: () => ctx.move(-1) }, "上一条"),
    el("button", { class: "btn btn-sm", type: "button", onclick: () => ctx.move(1) }, "下一条")
  ));

  // 整组采纳：只在分组视图且有 >1 条时出现
  if (currentGroup !== "全部") {
    const n = ctx.groupItems().length;
    const groupHasB = ctx.groupItems().some((it) =>
      hasCandidateB(it) && !it.need_line_confirm && !it.unlocated && !it.conflict_locked);
    if (n > 1) {
      decideHost.appendChild(el("div", { class: "pr-foot pr-group-actions" },
        el("button", {
          class: "btn btn-sm", type: "button",
          onclick: () => ctx.adoptWholeGroup("A")
        }, "整组采用 A（保留原文，" + fmt.num(n) + " 条）"),
        groupHasB ? el("button", {
          class: "btn btn-sm", type: "button",
          onclick: () => ctx.adoptWholeGroup("B")
        }, "整组采用 B（" + fmt.num(n) + " 条）") : null
      ));
    }
  }
}
