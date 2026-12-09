// 校对页右栏：候选对比、历史记录与裁决操作面板。
import { el, clear, fmt, toast, kbd } from "../ui.js";
import { keyLabel, keys } from "../keys.js";
import { VERDICT_LABEL, renderDiffSide, plainSide } from "./diff.js";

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

  // 未定位条目：后端不认没有 y0 的 B/C（decisions.submit 会整份拒绝），
  // 所以这里不给判定按钮，只让人看清它为什么定位失败、该去补什么。
  if (item.unlocated) {
    decideHost.appendChild(el("div", { class: "pr-loc" },
      el("span", { text: item.page || "?" }),
      el("span", { class: "spacer" }),
      el("span", { class: "badge badge-warn", text: "未定位" })
    ));
    decideHost.appendChild(el("div", { class: "pr-cand" },
      el("div", { class: "pr-cand-head" }, "机器建议"),
      el("div", { class: "pr-cand-body", text: item.suggestion || "（无建议）" })
    ));
    decideHost.appendChild(el("div", { class: "pr-cand" },
      el("div", { class: "pr-cand-head" }, "为什么没定位"),
      el("div", { class: "pr-cand-body", text: item.why || "原页里找不到含该文字的行。" })
    ));
    decideHost.appendChild(el("div", { class: "pr-unloc-note" },
      el("span", { text: "⚠" }),
      el("span", { text: "这一条缺少行位置坐标，写回文本时会被跳过。如需修改，请先在校对清单中补齐位置坐标后再处理。" })
    ));
    decideHost.appendChild(el("div", { class: "pr-foot" },
      el("span", { class: "spacer" }),
      el("button", { class: "btn btn-sm", type: "button", onclick: () => ctx.move(-1) }, "上一条"),
      el("button", { class: "btn btn-sm", type: "button", onclick: () => ctx.move(1) }, "下一条")
    ));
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

  // A 候选
  const aBody = el("div", { class: "pr-cand-body" });
  if (Array.isArray(item.diff) && item.diff.length) aBody.appendChild(renderDiffSide(item.diff, "a", item.A));
  else aBody.appendChild(plainSide(item.A));
  const aBox = el("div", { class: "pr-cand" + (v === "A" ? " is-chosen" : "") },
    el("div", { class: "pr-cand-head" }, "A 候选",
      el("span", { class: "spacer" }),
      v === "A" ? el("span", { class: "badge badge-accent", text: "已选" }) : null),
    aBody
  );
  decideHost.appendChild(aBox);

  // B 候选
  const bBody = el("div", { class: "pr-cand-body" });
  if (Array.isArray(item.diff) && item.diff.length) bBody.appendChild(renderDiffSide(item.diff, "b", item.B));
  else bBody.appendChild(plainSide(item.B));
  const bBox = el("div", { class: "pr-cand" + (v === "B" ? " is-chosen" : "") },
    el("div", { class: "pr-cand-head" }, "B 候选",
      el("span", { class: "spacer" }),
      v === "B" ? el("span", { class: "badge badge-accent", text: "已选" }) : null),
    bBody,
    item.note ? el("div", { class: "pr-cand-note", text: item.note }) : null
  );
  decideHost.appendChild(bBox);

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
    el("span", { class: "pr-btn-label", text: "采用 A" }), kbd(keyLabel(keys().useA)));
  const btnB = el("button", { class: "pr-btn pr-btn-b", type: "button",
    disabled: lockAB,
    title: lockAB ? "定位不可靠，必须整行确认" : "",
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
    if (n > 1) {
      decideHost.appendChild(el("div", { class: "pr-foot pr-group-actions" },
        el("button", {
          class: "btn btn-sm", type: "button",
          onclick: () => ctx.adoptWholeGroup("A")
        }, "整组采用 A（保留原文，" + fmt.num(n) + " 条）"),
        el("button", {
          class: "btn btn-sm", type: "button",
          onclick: () => ctx.adoptWholeGroup("B")
        }, "整组采用 B（" + fmt.num(n) + " 条）")
      ));
    }
  }
}
