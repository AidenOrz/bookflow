// 校对页弹窗集合：校对者管理、高置信快采、L2 批量规则与写回确认预览。
import { el, clear, fmt, toast, openModal } from "../ui.js";
import { t, bi } from "../i18n.js";
import { previewRule, applyRule, batchDecisions, describeError,
         relocateDecision, fetchPageLines, pageUrl } from "../api.js";
import { normalizeActorKind, cleanActorName, actorKindLabel, genActorId } from "./actors.js";

export function openActorModal(ctx) {
  const bodyHost = el("div");
  let editingId = null;   // null | "__new__" | profile.id
  let draftName = "";
  let draftKind = "human";

  function renderModalBody() {
    const actorStore = ctx.getActorStore();
    clear(bodyHost);
    bodyHost.appendChild(el("p", {
      class: "modal-text",
      text: t("选择当前校对者，或新建、修改校对者姓名与类别。提交校对与锁定编辑权时会自动记录该身份。")
    }));

    const toolbar = el("div", { class: "pr-actor-toolbar" },
      el("span", { class: "faint", text: t("共 {n} 位校对者", { n: actorStore.items.length }) }),
      el("button", {
        class: "btn btn-sm btn-primary", type: "button",
        onclick: () => {
          editingId = "__new__";
          draftName = "";
          draftKind = "human";
          renderModalBody();
        }
      }, t("+ 新建校对者"))
    );
    bodyHost.appendChild(toolbar);

    let focusInp = null;
    if (editingId !== null) {
      const isCreate = editingId === "__new__";
      const nameInp = el("input", {
        class: "input", type: "text", value: draftName, maxlength: "20",
        placeholder: t("输入校对者姓名，例如：小王")
      });
      const kindSel = el("select", { class: "input" },
        el("option", { value: "human" }, t("人工")),
        el("option", { value: "agent" }, t("AI 助手"))
      );
      kindSel.value = normalizeActorKind(draftKind);

      const saveForm = () => {
        const curStore = ctx.getActorStore();
        const kind = normalizeActorKind(kindSel.value);
        const raw = String(nameInp.value || "").trim();
        const name = cleanActorName(raw);
        if (!name) {
          toast(String(raw) ? t("姓名不能只有「人:」/「agent:」这类前缀") : t("请输入校对者姓名"), "warn");
          nameInp.focus();
          return;
        }
        const dup = curStore.items.some((p) =>
          p.id !== editingId && p.kind === kind && p.name === name
        );
        if (dup) {
          toast(t("列表中已存在同名同类别的校对者"), "warn");
          nameInp.focus();
          return;
        }
        const stripped = name !== raw;
        const strippedNote = stripped ? t("；姓名中的身份前缀已去掉，身份由右侧下拉框决定") : "";
        if (isCreate) {
          const created = { id: genActorId(), name: name, kind: kind };
          ctx.syncActiveActor({
            activeId: created.id,
            items: curStore.items.concat([created])
          });
          editingId = null;
          toast(
            t("已新建并切换为「{name}」（{kind}）", { name, kind: actorKindLabel(kind) }) + strippedNote,
            stripped ? "warn" : "success",
            stripped ? 6000 : undefined
          );
        } else {
          const items = curStore.items.map((p) =>
            p.id === editingId ? { id: p.id, name: name, kind: kind } : p
          );
          ctx.syncActiveActor({ activeId: curStore.activeId, items: items });
          editingId = null;
          toast(
            t("已更新校对者为「{name}」（{kind}）", { name, kind: actorKindLabel(kind) }) + strippedNote,
            stripped ? "warn" : "success",
            stripped ? 6000 : undefined
          );
        }
        renderModalBody();
      };

      nameInp.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          saveForm();
        }
      });

      bodyHost.appendChild(el("div", { class: "pr-actor-form" },
        el("div", { class: "field-hint", text: isCreate ? t("新建校对者") : t("修改校对者") }),
        el("div", { class: "pr-actor-form-grid" }, nameInp, kindSel),
        el("div", { class: "pr-actor-form-actions" },
          el("button", {
            class: "btn btn-sm btn-ghost", type: "button",
            onclick: () => { editingId = null; renderModalBody(); }
          }, t("取消")),
          el("button", {
            class: "btn btn-sm btn-primary", type: "button",
            onclick: saveForm
          }, isCreate ? t("添加并选用") : t("保存修改"))
        )
      ));
      focusInp = nameInp;
    }

    const listEl = el("div", { class: "pr-actor-list" });
    actorStore.items.forEach((item) => {
      const isActive = item.id === actorStore.activeId;
      const canDelete = actorStore.items.length > 1;
      const row = el("div", { class: "pr-actor-row" + (isActive ? " is-active" : "") },
        el("button", {
          class: "pr-actor-main", type: "button", title: t("点击选用此校对者"),
          onclick: () => {
            if (!isActive) {
              const cur = ctx.getActorStore();
              ctx.syncActiveActor({ activeId: item.id, items: cur.items });
              toast(t("已切换校对者为「{name}」（{kind}）", { name: item.name, kind: actorKindLabel(item.kind) }), "success");
              renderModalBody();
            }
          }
        },
          el("span", { text: isActive ? "●" : "○" }),
          el("span", { class: "pr-actor-name", text: item.name }),
          el("span", {
            class: "pr-actor-kind" + (item.kind === "agent" ? " is-agent" : ""),
            text: actorKindLabel(item.kind)
          }),
          isActive ? el("span", { class: "badge badge-neutral", text: t("当前") }) : null
        ),
        el("div", { class: "pr-actor-actions" },
          el("button", {
            class: "btn btn-sm btn-ghost", type: "button",
            onclick: () => {
              editingId = item.id;
              draftName = item.name;
              draftKind = item.kind;
              renderModalBody();
            }
          }, t("修改")),
          el("button", {
            class: "btn btn-sm btn-ghost", type: "button",
            disabled: !canDelete,
            title: canDelete ? t("删除此校对者") : t("至少保留一位校对者"),
            onclick: () => {
              if (!canDelete) return;
              const cur = ctx.getActorStore();
              const rest = cur.items.filter((p) => p.id !== item.id);
              const nextActiveId = cur.activeId === item.id ? rest[0].id : cur.activeId;
              if (editingId === item.id) editingId = null;
              ctx.syncActiveActor({ activeId: nextActiveId, items: rest });
              toast(t("已删除校对者「{name}」", { name: item.name }), "success");
              renderModalBody();
            }
          }, t("删除"))
        )
      );
      listEl.appendChild(row);
    });
    bodyHost.appendChild(listEl);

    if (focusInp) setTimeout(() => focusInp.focus(), 0);
  }

  renderModalBody();
  openModal({
    title: t("选择与管理校对者"),
    width: 520,
    body: [bodyHost],
    actions: [
      { label: t("完成"), kind: "primary" }
    ]
  });
}

export function openFastAcceptModal(ctx) {
  const { taskId } = ctx;
  const ratioInp = el("input", {
    class: "input input-sm", type: "number", min: "2", max: "1000", step: "1", value: "10",
    style: { width: "90px" }
  });
  const statusBox = el("div", { class: "modal-text", text: t("正在试算高置信词频条目…") });
  const sampleBox = el("div", { class: "pr-preview-table", hidden: true });
  let lastDry = null;

  function runDry() {
    const ratio = Math.max(2, Number(ratioInp.value) || 10);
    statusBox.textContent = t("正在试算（词频比值 ≥ {ratio}）…", { ratio });
    clear(sampleBox);
    sampleBox.hidden = true;
    batchDecisions(taskId, {
      action: "accept_confident",
      dry_run: true,
      min_ratio: ratio,
      only: ctx.getOnly()
    }).then((res) => {
      if (!ctx.alive()) return;
      lastDry = res || {};
      const matched = Number(lastDry.matched !== undefined ? lastDry.matched : (lastDry.changed || 0));
      const skipCnt = Number(lastDry.skipped || 0);
      const items = Array.isArray(lastDry.items) ? lastDry.items : (Array.isArray(lastDry.sample) ? lastDry.sample : []);
      statusBox.textContent = matched
        ? (t("试算命中 {matched} 条（已跳过 {skipped} 条）。", { matched: fmt.num(matched), skipped: fmt.num(skipCnt) })
          + (matched > items.length ? " " + t("下表仅展示前 {n} 条。", { n: items.length }) : ""))
        : t("当前比值 ≥ {ratio} 下没有可高置信快采的待定条目（已跳过 {skipped} 条）。", { ratio, skipped: fmt.num(skipCnt) });
      if (items.length) {
        sampleBox.hidden = false;
        sampleBox.appendChild(el("table", { class: "table" },
          el("thead", null, el("tr", null,
            el("th", { text: t("位置") }), el("th", { text: t("裁决") }),
            el("th", { text: t("A 侧") }), el("th", { text: t("B 侧") }))),
          el("tbody", null, items.slice(0, 20).map((it) => el("tr", null,
            el("td", { class: "mono", text: it.key || "" }),
            el("td", null, el("span", { class: "badge badge-accent", text: it.verdict || "" })),
            el("td", null, fmt.truncate(it.A || "", 26)),
            el("td", null, fmt.truncate(it.B || "", 26))
          )))
        ));
      }
    }).catch((err) => {
      if (!ctx.alive()) return;
      statusBox.textContent = t("试算失败：{msg}", { msg: describeError(err) });
    });
  }

  const body = [
    el("p", { class: "modal-text",
      text: t("自动筛选词频差异悬殊且未锁定/未要求整行确认的待定条目，预先批量落盘裁决。") }),
    el("div", { class: "pr-fast-bar" },
      el("span", { class: "field-label", text: t("最小词频比值") }),
      ratioInp,
      el("button", { class: "btn btn-sm", type: "button", onclick: () => runDry() }, t("重新试算"))
    ),
    statusBox,
    sampleBox
  ];

  runDry();
  openModal({
    title: t("高置信快采（词频差异预判）"),
    width: 760,
    body: body,
    actions: [
      { label: t("取消"), kind: "ghost" },
      { label: t("确认写入清单"), kind: "primary", onClick: () => {
          const ratio = Math.max(2, Number(ratioInp.value) || 10);
          const matched = lastDry ? Number(lastDry.matched !== undefined ? lastDry.matched : (lastDry.changed || 0)) : 0;
          if (!lastDry || !matched) {
            toast(t("当前没有可快采的命中条目"), "warn");
            return false;
          }
          batchDecisions(taskId, {
            action: "accept_confident",
            dry_run: false,
            confirm: true,
            min_ratio: ratio,
            only: ctx.getOnly(),
            base_revision: ctx.getBaseRevision(),
            lease_token: ctx.getLeaseToken() || undefined,
            actor: ctx.getActor()
          }).then((res) => {
            if (!ctx.alive()) return;
            if (res && res.revision !== undefined) {
              ctx.setBaseRevision(Number(res.revision) || ctx.getBaseRevision());
            }
            toast(t("高置信快采已写入 {n} 条", { n: fmt.num((res && res.changed) || matched) }), "success");
            return ctx.loadDecisions();
          }).catch((err) => {
            if (!ctx.alive()) return;
            toast(describeError(err), "error", 9000);
            return ctx.loadDecisions();
          });
        } }
    ]
  });
}

export function openRuleModal(ctx) {
  const { taskId } = ctx;
  const data = ctx.getData();
  const hfg = ((data && data.collab) || {}).high_freq_groups || [];
  const scopeSel = el("select", { class: "select" },
    el("option", { value: "decisions" }, t("仅待校对项（写入当前清单中匹配的未判条目）")),
    el("option", { value: "book" }, t("全书 OCR 行并保存规则（扫描整书生成/更新 L2 条目并保存 book_rules.json）"))
  );
  const patInp = el("input", { class: "input", type: "text", placeholder: t("查找内容（支持正则，匹配 A 侧原文），例如：已经") });
  const repInp = el("input", { class: "input", type: "text", placeholder: t("替换为，例如：己经") });
  const excInp = el("input", { class: "input", type: "text", placeholder: t("排除情形（遇到时不改，建议填写），例如：自己") });
  const grpInp = el("input", { class: "input", type: "text", placeholder: t("限定分组（可选），例如：已→己") });
  const previewBox = el("div", { class: "pr-preview-table", hidden: true });
  const summaryEl = el("div", { class: "field-hint", text: t("说明：批量规则会自动跳过「需整行核对」「已锁定人工复核」和已确认的条目；请先预览结果再写入。") });
  let lastPreview = null;

  scopeSel.addEventListener("change", () => { lastPreview = null; });

  const chips = el("div", { class: "pr-rule-chips" });
  hfg.slice(0, 8).forEach((g) => {
    const parts = String(g.group || "").split("→");
    chips.appendChild(el("button", {
      type: "button", class: "pr-pill",
      onclick: () => {
        grpInp.value = g.group || "";
        if (parts.length === 2) {
          patInp.value = parts[0] === "∅" ? "" : parts[0];
          repInp.value = parts[1] === "∅" ? "" : parts[1];
        }
        lastPreview = null;
      }
    }, t("{group}（待处理 {pending} / 共 {total}）", { group: g.group, pending: fmt.num(g.pending), total: fmt.num(g.total) })));
  });

  const body = [];
  if (hfg.length) {
    body.push(el("div", { class: "field-hint", text: t("高频错字对（出现 5 次及以上，点击自动填入）：") }));
    body.push(chips);
  }
  body.push(el("label", { class: "field" },
    el("span", { class: "field-label", text: t("作用范围") }),
    scopeSel
  ));
  body.push(el("div", { class: "pr-rule-form" },
    patInp, repInp,
    excInp, grpInp
  ));
  body.push(summaryEl);
  body.push(previewBox);

  function runPreview() {
    if (!patInp.value.trim()) { toast(t("请填写要查找的文字或表达式"), "warn"); return; }
    previewRule(taskId, {
      pattern: patInp.value, replacement: repInp.value,
      exclude: excInp.value, group: grpInp.value, only: ctx.getOnly(),
      scope: scopeSel.value
    }).then((res) => {
      if (!ctx.alive()) return;
      lastPreview = res;
      const shown = Math.min((res.items || []).length, 20);
      const baseSummary = t("预览命中 {matched} 条，已排除 {excluded} 条（清单版本 {rev}）", {
        matched: fmt.num(res.matched || 0),
        excluded: fmt.num(res.excluded || 0),
        rev: res.revision ?? ctx.getBaseRevision()
      });
      summaryEl.textContent = baseSummary + (res.matched > shown
        ? t("；下表只预览前 {shown} 条，确认后将写入全部 {matched} 条。", { shown, matched: fmt.num(res.matched) })
        : bi("。", "."));
      clear(previewBox);
      const items = res.items || [];
      if (!items.length) {
        previewBox.hidden = true;
        return;
      }
      previewBox.hidden = false;
      previewBox.appendChild(el("table", { class: "table" },
        el("thead", null, el("tr", null,
          el("th", { text: t("位置") }), el("th", { text: t("结果") }),
          el("th", { text: t("原 A") }), el("th", { text: t("修改后") }))),
        el("tbody", null, items.slice(0, 20).map((it) => el("tr", null,
          el("td", { class: "mono", text: it.key || "" }),
          el("td", null, it.verdict || ""),
          el("td", null, fmt.truncate(it.A || "", 28)),
          el("td", null, fmt.truncate(it.new || "", 28))
        )))
      ));
    }).catch((err) => {
      toast(describeError(err), "error", 9000);
    });
  }

  openModal({
    title: t("批量按规则校对（只写入校对清单，不直接改原书）"),
    width: 780,
    body: body,
    actions: [
      { label: t("取消"), kind: "ghost" },
      { label: t("预览匹配结果"), kind: "secondary", onClick: () => { runPreview(); return false; } },
      { label: t("确认写入清单"), kind: "primary", onClick: () => {
          if (!lastPreview) { toast(t("请先点击「预览匹配结果」确认命中与排除条目"), "warn"); return false; }
          if (!lastPreview.matched) { toast(t("没有可写入的命中条目"), "warn"); return false; }
          applyRule(taskId, {
            pattern: patInp.value, replacement: repInp.value,
            exclude: excInp.value, group: grpInp.value, only: ctx.getOnly(),
            scope: scopeSel.value,
            base_revision: ctx.getBaseRevision(), confirm: true,
            lease_token: ctx.getLeaseToken() || undefined,
            actor: "rule:l2:" + ctx.getActor(),
          }).then((res) => {
            if (res && res.revision !== undefined) {
              ctx.setBaseRevision(Number(res.revision) || ctx.getBaseRevision());
            }
            toast(t("已按规则写入 {n} 条到校对清单", { n: fmt.num(res.changed || 0) }), "success");
            return ctx.loadDecisions();
          }).catch((err) => {
            toast(describeError(err), "error", 9000);
            return ctx.loadDecisions();
          });
        } }
    ]
  });
}

function missingCard(ctx, plan, item, relocate) {
  const { page, y0, diag } = item;
  const actions = el("div", { class: "card-foot", style: { "flex-wrap": "wrap" } });
  const rows = el("div");
  function lineRow(line) {
    const label = line.sim == null ? line.region : t("相似度 {pct}%", { pct: Math.round(line.sim * 100) });
    return el("div", { style: { display: "flex", gap: "12px", "align-items": "center",
      padding: "8px 0", "border-top": "1px solid var(--border)" } },
      el("div", { style: { flex: "1", "min-width": "0" } },
        el("div", { class: "field-hint", text: "y0 " + line.y0 + (label ? " · " + label : "") }),
        el("div", { text: line.text })),
      el("button", { class: "btn btn-sm", type: "button", disabled: line.y0 == null,
        onclick: () => relocate(item, "rebind", line) }, t("绑定此行")));
  }
  rows.append(...diag.candidates.map(lineRow));
  if (page) {
    actions.appendChild(el("a", { class: "btn btn-sm", href: pageUrl(ctx.taskId, page),
      target: "_blank", rel: "noopener" }, t("查看整页")));
    if (diag.code !== "no_page") {
      const all = el("button", { class: "btn btn-sm", type: "button", onclick: async () => {
        all.disabled = true;
        try {
          const data = await fetchPageLines(ctx.taskId, page, plan.src);
          rows.replaceChildren(...data.lines.map(lineRow));
          if (!data.lines.length) rows.textContent = t("该页没有可绑定的行");
          all.remove();
        } catch (err) {
          toast(describeError(err), "error");
          all.disabled = false;
        }
      } }, t("查看全页行"));
      actions.appendChild(all);
    }
  }
  actions.appendChild(el("button", { class: "btn btn-sm btn-ghost", type: "button",
    style: { "margin-left": "auto" }, onclick: () => relocate(item, "invalidate") }, t("标记失效")));
  return el("section", { class: "card", style: { "margin-bottom": "12px", "overflow-wrap": "anywhere" } },
    el("div", { class: "card-head", style: { "flex-wrap": "wrap" } },
      el("strong", { text: (page || t("缺页码")) + t(" · 原 y0 {y0}", { y0: y0 ?? t("未知") }) }),
      el("span", { class: "faint", text: item.reason })),
    el("div", { class: "card-body" },
      el("div", { text: t("原文：{text}", { text: item.A || t("未记录") }) }),
      el("div", { text: t("目标：{text}", { text: item.want }) }),
      el("p", { class: "modal-text", text: t("可能原因：{causes}", { causes: diag.causes.join(bi("；", "; ")) }) }), rows), actions);
}

export function showPreviewModal(ctx, plan) {
  if (plan.error) { toast(plan.error, "error"); return; }
  const { counts, items } = plan;
  const body = [];
  let busy = false;

  async function relocate(item, action, line) {
    if (busy) return;
    busy = true;
    try {
      const res = await relocateDecision(ctx.taskId, {
        key: item.key, action, y0: line?.y0, text: line?.text,
        base_revision: plan.revision, actor: ctx.getActor(), lease_token: ctx.getLeaseToken() || undefined
      });
      ctx.setBaseRevision(res.revision);
    } catch (err) {
      busy = false;
      toast(describeError(err), "error", 9000);
      if (err.status !== 409) return;
    }
    if (!ctx.alive()) return;
    const visible = modal.root.isConnected;
    modal.close();
    const refresh = visible ? ctx.refreshThenPreview() : ctx.loadDecisions();
    refresh.catch((err) => toast(describeError(err), "error", 9000));
  }

  body.push(el("div", { class: "pr-preview-grid" },
    el("div", { class: "pr-preview-cell is-apply" },
      el("div", { class: "pr-preview-num", text: fmt.num(counts.apply || 0) }),
      el("div", { class: "pr-preview-lbl", text: t("将改动") })),
    el("div", { class: "pr-preview-cell is-already" },
      el("div", { class: "pr-preview-num", text: fmt.num(counts.already || 0) }),
      el("div", { class: "pr-preview-lbl", text: t("已是目标值") })),
    el("div", { class: "pr-preview-cell is-missing" },
      el("div", { class: "pr-preview-num", text: fmt.num(counts.missing || 0) }),
      el("div", { class: "pr-preview-lbl", text: t("找不到对应行") })),
    el("div", { class: "pr-preview-cell" },
      el("div", { class: "pr-preview-num", text: fmt.num(counts.skip || 0) }),
      el("div", { class: "pr-preview-lbl", text: t("忽略") }))
  ));

  body.push(el("p", { class: "modal-text",
    text: t("确认后会将这些修改写回识别文本，并重新生成版面、Markdown 与 EPUB 成品。写入前会自动备份原文件。") }));

  if (counts.text_fallback) {
    body.push(el("p", { class: "modal-text", text: t("按同页唯一文本定位 {n} 条", { n: counts.text_fallback }) }));
  }
  for (const item of items) {
    if (item.kind === "missing") body.push(missingCard(ctx, plan, item, relocate));
  }
  const shown = items.filter((it) => it.kind !== "missing");
  if (shown.length) {
    const tbl = el("table", { class: "table" },
      el("thead", null, el("tr", null,
        el("th", { text: t("位置") }), el("th", { text: t("原内容") }), el("th", { text: t("改后内容") }), el("th", { text: t("说明") }))),
      el("tbody", null, shown.map((it) => el("tr", null,
        el("td", { class: "mono", text: it.key || "" }),
        el("td", { text: fmt.truncate(it.old || "", 34) }),
        el("td", { text: fmt.truncate(it.new || "", 34) }),
        el("td", { class: "faint", text: it.reason || "" })
      )))
    );
    body.push(el("div", { class: "pr-preview-table" }, tbl));
    const total = counts.apply + counts.already;
    if (total > shown.length) {
      body.push(el("p", { class: "field-hint",
        text: t("已定位 {total} 条，仅预览前 {shown} 条。", { total: fmt.num(total), shown: shown.length }) }));
    }
  }

  const modal = openModal({
    title: t("确认写回并重建成品"),
    width: 780,
    body: body,
    actions: [
      { label: t("取消"), kind: "ghost" },
      { label: counts.missing ? t("请先处理未定位项") : t("确认写回并重建成品"),
        disabled: counts.missing > 0, kind: "primary", onClick: () => {
          ctx.doApply();
        } }
    ]
  });
}
