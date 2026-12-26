// 设置面板（720px 四分区双栏工作台弹窗；窄屏自动切顶部横向页签）。
// 统一收拢浏览器级全局偏好（界面语言、分组快捷键、校对署名与网格布局、版本与环境信息）。
import { el, clear, toast, openModal, confirmDialog } from "./ui.js";
import { t, getLang, setLang, resetLang, dataModeLabel, translateDoctorItem } from "./i18n.js";
import {
  keys, setKey, resetKey, resetKeys, isDefault, isKeyDefault,
  customizedKeyCount, keyLabel, normalizeKey, actionLabel, groupedActions
} from "./keys.js";
import {
  loadActorStore, saveActorStore, getActiveProfile,
  cleanActorName, genActorId, normalizeActorKind, actorKindLabel
} from "./proofread/actors.js";
import {
  GRID_SIZE_PRESETS, GRID_PAGE_SIZE_OPTIONS, DEFAULT_GRID_PREFS,
  loadGridPrefs, saveGridPrefs, activeGridPresetId
} from "./proofread/evidence.js";
import { getVersion, getDoctor } from "./api.js";

export const SETTINGS_TABS = ["general", "shortcuts", "proofread", "about"];
export { groupedActions };

const TAB_DEFS = [
  { id: "general",   label: "通用与语言" },
  { id: "shortcuts", label: "校对快捷键" },
  { id: "proofread", label: "校对偏好" },
  { id: "about",     label: "关于与环境" }
];

const SVG_NS = "http://www.w3.org/2000/svg";

const ICON_PATHS = {
  general: [
    "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Z",
    "M2 12h20",
    "M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10Z"
  ],
  shortcuts: [
    "M3 7a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z",
    "M7 9h.01M11 9h.01M15 9h.01M18 9h.01M7 13h.01M11 13h.01M15 13h.01M18 13h.01M8 16h8"
  ],
  proofread: [
    "M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7",
    "M18.375 2.625a2.121 2.121 0 1 1 3 3L12 15l-4 1 1-4Z"
  ],
  about: [
    "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Z",
    "M12 16v-4",
    "M12 8h.01"
  ],
  reset: [
    "M3 12a9 9 0 1 0 3-6.7L3 8",
    "M3 3v5h5"
  ],
  copy: [
    "M9 9h10v10H9Z",
    "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"
  ]
};

function svgIcon(name, size, cls) {
  const s = size || 15;
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("width", String(s));
  svg.setAttribute("height", String(s));
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.75");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  if (cls) svg.setAttribute("class", cls);
  const paths = ICON_PATHS[name] || [];
  paths.forEach((d) => {
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", d);
    svg.appendChild(p);
  });
  return svg;
}

function isGridPrefsDefault(prefs) {
  const p = prefs || DEFAULT_GRID_PREFS;
  return p.cols === DEFAULT_GRID_PREFS.cols
    && p.cardWidth === DEFAULT_GRID_PREFS.cardWidth
    && p.imgHeight === DEFAULT_GRID_PREFS.imgHeight
    && p.pageSize === DEFAULT_GRID_PREFS.pageSize;
}

function copyText(text) {
  const val = String(text || "");
  if (!val) return Promise.resolve(false);
  if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    return navigator.clipboard.writeText(val).then(() => true).catch(() => fallbackCopy(val));
  }
  return Promise.resolve(fallbackCopy(val));
}

function fallbackCopy(val) {
  try {
    const ta = document.createElement("textarea");
    ta.value = val;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return !!ok;
  } catch (e) {
    return false;
  }
}

function emitEvent(name, detail) {
  if (typeof window !== "undefined" && typeof CustomEvent === "function") {
    window.dispatchEvent(new CustomEvent(name, { detail: detail || {} }));
  }
}

// 捕获阶段键帽按钮：阻止校对页 document 级 keydown 抢走按键
function keyCapButton(action, onChanged, registerCapture) {
  const cur = keys()[action.id] || "";
  const btn = el("button", {
    class: "keycap", type: "button",
    title: t("点击后按一个新键"),
    onclick: () => capture()
  }, keyLabel(cur));

  function capture() {
    if (typeof registerCapture === "function") registerCapture(null);
    btn.classList.add("is-capturing");
    btn.textContent = t("请按键…");
    let done = false;

    function finish() {
      if (done) return;
      done = true;
      document.removeEventListener("keydown", onKey, true);
      if (typeof registerCapture === "function") registerCapture(null, finish);
      btn.classList.remove("is-capturing");
      btn.textContent = keyLabel(keys()[action.id] || "");
      btn.blur();
    }

    function onKey(ev) {
      ev.preventDefault();
      ev.stopPropagation();
      if (ev.key === "Escape") { finish(); return; }
      const raw = normalizeKey(ev.key);
      if (raw === "Shift" || raw === "Control" || raw === "Alt" || raw === "Meta") return;
      const res = setKey(action.id, raw);
      if (!res.ok) {
        toast(res.reason, "warn", 5200);
        return;
      }
      if (res.persisted === false) {
        toast(t("快捷键本次有效，但没能存到本地（浏览器禁用了存储）"), "warn", 6000);
      }
      finish();
      if (typeof onChanged === "function") onChanged();
    }

    document.addEventListener("keydown", onKey, true);
    if (typeof registerCapture === "function") registerCapture(finish);
  }

  return btn;
}

export function openSettings(opts) {
  const o = opts || {};
  let activeTab = SETTINGS_TABS.indexOf(o.initialTab) >= 0 ? o.initialTab : "general";
  let cancelCapture = null;
  let closed = false;
  let dirtyNotice = false;

  let versionData = null;
  let versionLoading = false;
  let versionError = "";
  let doctorData = null;
  let doctorLoading = false;

  function registerCapture(fn, onlyIfMatches) {
    if (fn === null && onlyIfMatches) {
      if (cancelCapture === onlyIfMatches) cancelCapture = null;
      return;
    }
    if (cancelCapture && cancelCapture !== fn) {
      const prev = cancelCapture;
      cancelCapture = null;
      prev();
    }
    cancelCapture = fn || null;
  }

  function ensureAboutData() {
    if (!versionData && !versionLoading) {
      versionLoading = true;
      versionError = "";
      const loader = typeof o.loadVersion === "function" ? o.loadVersion : getVersion;
      Promise.resolve().then(loader).then((d) => {
        versionData = d || {};
        versionLoading = false;
        if (!closed && activeTab === "about") renderPane();
      }).catch((e) => {
        versionLoading = false;
        versionError = (e && e.message) ? String(e.message) : t("未知错误");
        if (!closed && activeTab === "about") renderPane();
      });
    }
    if (!doctorData && !doctorLoading) {
      doctorLoading = true;
      const loader = typeof o.getDoctor === "function" ? o.getDoctor : getDoctor;
      Promise.resolve().then(loader).then((d) => {
        doctorData = d || {};
        doctorLoading = false;
        if (!closed && activeTab === "about") renderPane();
      }).catch(() => {
        doctorLoading = false;
      });
    }
  }

  const navHost = el("nav", { class: "st-nav", role: "tablist", "aria-label": t("设置") });
  const paneHost = el("div", { class: "st-pane", role: "tabpanel" });
  const layout = el("div", { class: "st-layout" }, navHost, paneHost);
  const foot = el("div", { class: "st-foot" });

  function notifyKeysChanged() {
    if (typeof o.onChange === "function") o.onChange();
  }

  function renderNav() {
    clear(navHost);
    navHost.setAttribute("aria-label", t("设置"));
    TAB_DEFS.forEach((tab) => {
      const active = tab.id === activeTab;
      const btn = el("button", {
        class: "st-nav-item" + (active ? " active" : ""),
        type: "button",
        role: "tab",
        "aria-selected": active ? "true" : "false",
        onclick: () => {
          if (activeTab === tab.id) return;
          registerCapture(null);
          activeTab = tab.id;
          renderAll();
        }
      }, svgIcon(tab.id, 15, "st-nav-icon"), el("span", { text: t(tab.label) }));
      navHost.appendChild(btn);
    });
  }

  function buildGeneralPane() {
    const lang = getLang();
    const keyCount = customizedKeyCount();
    const gridPrefs = loadGridPrefs();
    const gridCustom = !isGridPrefsDefault(gridPrefs);
    const profile = getActiveProfile(loadActorStore());

    const langSection = el("section", { class: "st-section" },
      el("h3", { class: "st-section-title", text: t("界面语言") }),
      el("p", { class: "st-section-desc", text: t("选择工作台显示语言，立即生效并保存在当前浏览器。") }),
      el("div", { class: "st-lang-grid", role: "radiogroup", "aria-label": t("界面语言") },
        langCard("zh-CN", "简体中文", "完整中文界面（默认）", lang === "zh-CN"),
        langCard("en", "English", "Full English interface", lang === "en")
      ),
      dirtyNotice
        ? el("div", { class: "banner banner-warn" },
            el("span", { text: t("当前背景页有未提交的修改或进行中的任务，仅顶栏与设置已切换；提交或刷新后整页文案将完全更新。") }))
        : null
    );

    const summaryParts = [];
    if (keyCount > 0) summaryParts.push(t("已自定义快捷键 {n} 项", { n: keyCount }));
    if (gridCustom) summaryParts.push(t("已自定义网格布局"));
    summaryParts.push(t("当前署名：{name}", { name: profile.name }));

    const prefsSection = el("section", { class: "st-section" },
      el("h3", { class: "st-section-title", text: t("本地偏好") }),
      el("div", { class: "st-row" },
        el("div", { class: "st-row-text" },
          el("span", { class: "st-row-label", text: t("重置全部界面偏好") }),
          el("span", { class: "st-row-hint", text: summaryParts.join(" · ") }),
          el("span", { class: "st-row-hint", text: t("仅重置语言、快捷键与网格默认布局，不会影响任何书籍数据。") })
        ),
        el("button", {
          class: "btn btn-danger", type: "button",
          onclick: async () => {
            const ok = await confirmDialog({
              title: t("重置全部界面偏好"),
              message: t("将恢复默认简体中文、默认校对快捷键与默认网格布局。书籍数据与已保存的自定义方案不受影响。"),
              confirmText: t("确认重置"),
              cancelText: t("取消"),
              danger: true
            });
            if (!ok || closed) return;
            resetKeys();
            saveGridPrefs(DEFAULT_GRID_PREFS);
            dirtyNotice = false;
            const prevLang = getLang();
            resetLang({ silent: false });
            emitEvent("bookflow:grid-prefs-changed");
            notifyKeysChanged();
            toast(t("已重置全部界面偏好"), "success");
            if (prevLang === "zh-CN") renderAll();
          }
        }, t("重置全部"))
      )
    );

    paneHost.append(langSection, prefsSection);
  }

  function langCard(code, title, subtitle, selected) {
    return el("button", {
      class: "st-lang-card" + (selected ? " active" : ""),
      type: "button",
      role: "radio",
      "aria-checked": selected ? "true" : "false",
      onclick: () => {
        if (getLang() === code) return;
        dirtyNotice = !!(typeof o.isDirty === "function" && o.isDirty());
        const res = setLang(code);
        if (res.persisted === false) {
          toast(t("语言本次有效，但没能存到本地（浏览器禁用了存储）"), "warn", 5000);
        }
      }
    },
      el("span", { class: "st-lang-radio", "aria-hidden": "true" }),
      el("span", { class: "st-lang-meta" },
        el("span", { class: "st-lang-name", text: title }),
        el("span", { class: "st-lang-sub", text: subtitle })
      )
    );
  }

  function buildShortcutsPane() {
    paneHost.appendChild(el("p", {
      class: "st-section-desc",
      text: t("点击右侧键帽后直接按下目标按键，修改立即生效并保存在当前浏览器中。")
    }));

    const groupsWrap = el("div", { class: "st-key-groups" });
    groupedActions().forEach((group) => {
      const box = el("div", { class: "st-key-group" },
        el("div", { class: "st-group-title", text: group.label })
      );
      group.items.forEach((action) => {
        const customized = !isKeyDefault(action.id);
        const resetOne = customized
          ? el("button", {
              class: "st-key-reset",
              type: "button",
              title: t("恢复默认 ({key})", { key: keyLabel(action.def) }),
              "aria-label": t("恢复默认 ({key})", { key: keyLabel(action.def) }),
              onclick: () => {
                registerCapture(null);
                const res = resetKey(action.id);
                if (!res.ok) {
                  toast(res.reason, "warn", 5200);
                  return;
                }
                toast(t("已恢复「{label}」的默认快捷键", { label: actionLabel(action) }), "success", 3200);
                renderAll();
                notifyKeysChanged();
              }
            }, svgIcon("reset", 14))
          : null;

        box.appendChild(el("div", { class: "st-key-row" },
          el("span", { class: "st-key-name" },
            el("span", { text: actionLabel(action) }),
            customized ? el("span", { class: "st-key-dot", title: t("已自定义") }) : null
          ),
          el("div", { class: "st-key-actions" },
            resetOne,
            keyCapButton(action, () => {
              renderAll();
              notifyKeysChanged();
            }, registerCapture)
          )
        ));
      });
      groupsWrap.appendChild(box);
    });

    paneHost.appendChild(groupsWrap);
    paneHost.appendChild(el("div", {
      class: "st-legend",
      text: t("保留键：Esc / Tab / Enter / Ctrl·Alt·Cmd（组合键保留给浏览器与系统）；每个按键只能绑定一个操作。")
    }));
  }

  function buildProofreadPane() {
    let actorStore = loadActorStore();
    let active = getActiveProfile(actorStore);

    const profileSelect = el("select", {
      class: "select",
      "aria-label": t("当前默认署名"),
      onchange: (ev) => {
        actorStore = saveActorStore({ activeId: ev.target.value, items: actorStore.items });
        active = getActiveProfile(actorStore);
        nameInput.value = active.name;
        kindSelect.value = active.kind;
        emitEvent("bookflow:actors-changed");
        toast(t("已切换默认校对署名：{name}", { name: active.name }), "success", 3000);
      }
    }, actorStore.items.map((it) =>
      el("option", { value: it.id, selected: it.id === active.id },
        it.name + " · " + actorKindLabel(it.kind))
    ));

    const nameInput = el("input", {
      class: "input",
      type: "text",
      maxlength: "32",
      value: active.name,
      placeholder: t("输入署名（如：小王）"),
      onkeydown: (ev) => {
        if (ev.key === "Enter") { ev.preventDefault(); saveCurrentActor(); }
      }
    });

    const kindSelect = el("select", {
      class: "select",
      "aria-label": t("署名身份")
    },
      el("option", { value: "human", selected: active.kind === "human" }, t("人工")),
      el("option", { value: "agent", selected: active.kind === "agent" }, t("AI 助手"))
    );

    function saveCurrentActor() {
      const cleaned = cleanActorName(nameInput.value);
      if (!cleaned) {
        toast(t("署名不能为空"), "warn");
        nameInput.focus();
        return;
      }
      const nextKind = normalizeActorKind(kindSelect.value);
      const items = actorStore.items.map((it) =>
        it.id === active.id ? { id: it.id, name: cleaned, kind: nextKind } : it
      );
      actorStore = saveActorStore({ activeId: active.id, items: items });
      emitEvent("bookflow:actors-changed");
      toast(t("已保存校对署名：{name}", { name: cleaned }), "success", 3000);
      renderPane();
    }

    function addNewActor() {
      const cleaned = cleanActorName(nameInput.value);
      if (!cleaned) {
        toast(t("请先输入新署名名称"), "warn");
        nameInput.focus();
        return;
      }
      const nextKind = normalizeActorKind(kindSelect.value);
      const newItem = { id: genActorId(), name: cleaned, kind: nextKind };
      actorStore = saveActorStore({ activeId: newItem.id, items: actorStore.items.concat([newItem]) });
      emitEvent("bookflow:actors-changed");
      toast(t("已新增并切换署名：{name}", { name: cleaned }), "success", 3000);
      renderPane();
    }

    const actorSection = el("section", { class: "st-section" },
      el("h3", { class: "st-section-title", text: t("默认校对署名") }),
      el("p", { class: "st-section-desc", text: t("决定校对页写入判定记录（by 字段）的默认身份；修改后立即同步到已打开的校对页。") }),
      el("label", { class: "field", style: { marginBottom: "0" } },
        el("span", { class: "field-label", text: t("切换已有署名") }),
        profileSelect
      ),
      el("div", { class: "st-form-grid" }, nameInput, kindSelect),
      el("div", { class: "st-inline-actions" },
        el("button", { class: "btn btn-primary btn-sm", type: "button", onclick: saveCurrentActor }, t("保存修改")),
        el("button", { class: "btn btn-sm", type: "button", onclick: addNewActor }, t("存为新署名"))
      )
    );

    const gridPrefs = loadGridPrefs();
    const activePreset = activeGridPresetId(gridPrefs);

    const densitySeg = el("div", { class: "segmented", role: "group", "aria-label": t("网格默认密度") },
      GRID_SIZE_PRESETS.map((pr) =>
        el("button", {
          type: "button",
          class: activePreset === pr.id ? "active" : "",
          onclick: () => {
            saveGridPrefs(Object.assign({}, gridPrefs, {
              cols: "auto",
              cardWidth: pr.cardWidth,
              imgHeight: pr.imgHeight
            }));
            emitEvent("bookflow:grid-prefs-changed");
            renderAll();
          }
        }, t(pr.label))
      )
    );

    const pageSizeSel = el("select", {
      class: "select st-page-size",
      "aria-label": t("每页条数"),
      onchange: (ev) => {
        saveGridPrefs(Object.assign({}, gridPrefs, { pageSize: Number(ev.target.value) }));
        emitEvent("bookflow:grid-prefs-changed");
        renderAll();
      }
    }, GRID_PAGE_SIZE_OPTIONS.map((n) =>
      el("option", { value: String(n), selected: gridPrefs.pageSize === n }, t("{n} 条 / 页", { n }))
    ));

    const gridSection = el("section", { class: "st-section" },
      el("h3", { class: "st-section-title", text: t("网格快扫默认布局") }),
      el("div", { class: "st-row" },
        el("div", { class: "st-row-text" },
          el("span", { class: "st-row-label", text: t("卡片密度") }),
          el("span", { class: "st-row-hint", text: t("控制校对网格中每张证据卡片的默认宽度与高度。") })
        ),
        densitySeg
      ),
      el("div", { class: "st-row" },
        el("div", { class: "st-row-text" },
          el("span", { class: "st-row-label", text: t("每页条数") }),
          el("span", { class: "st-row-hint", text: t("快扫模式下每页展示的待校对条目上限。") })
        ),
        pageSizeSel
      )
    );

    paneHost.append(actorSection, gridSection);
  }

  function kvRow(label, valueNode) {
    return [
      el("div", { class: "st-kv-k", text: label }),
      el("div", { class: "st-kv-v" }, valueNode)
    ];
  }

  function pathWithCopy(pathText) {
    const val = String(pathText || "");
    if (!val) return el("span", { class: "faint", text: "—" });
    return [
      el("code", { class: "st-path", text: val }),
      el("button", {
        class: "btn btn-ghost btn-sm st-copy-btn",
        type: "button",
        title: t("复制路径"),
        onclick: () => {
          copyText(val).then((ok) => {
            toast(ok ? t("已复制路径") : t("复制失败，请手动选中复制"), ok ? "success" : "warn", 2600);
          });
        }
      }, svgIcon("copy", 13), el("span", { text: t("复制") }))
    ];
  }

  function buildAboutPane() {
    ensureAboutData();

    const verSection = el("section", { class: "st-section" },
      el("h3", { class: "st-section-title", text: t("应用与目录") })
    );

    if (versionLoading && !versionData) {
      verSection.appendChild(el("p", { class: "st-section-desc", text: t("正在读取版本信息…") }));
    } else if (versionError && !versionData) {
      verSection.appendChild(el("p", { class: "st-section-desc", text: t("读取版本信息失败：{msg}", { msg: versionError }) }));
    } else {
      const v = versionData || {};
      const kv = el("div", { class: "st-kv" });
      kv.append(
        ...kvRow(t("应用版本"), [
          el("span", { class: "mono strong", text: v.app_version ? "v" + v.app_version : "—" }),
          v.api_version ? el("span", { class: "badge badge-neutral mono", text: v.api_version }) : null
        ]),
        ...kvRow(t("数据目录"), [
          ...pathWithCopy(v.data_root),
          v.data_mode ? el("span", { class: "badge badge-accent", text: dataModeLabel(v.data_mode) }) : null
        ]),
        ...kvRow(t("代码目录"), pathWithCopy(v.code_root)),
        ...kvRow(t("上传上限"), el("span", { class: "mono", text: v.max_upload_mb ? (v.max_upload_mb + " MiB") : "—" }))
      );
      verSection.appendChild(kv);
    }

    const envSection = el("section", { class: "st-section" },
      el("h3", { class: "st-section-title", text: t("本地运行环境") })
    );

    const doc = doctorData;
    let statusBadge;
    let statusText;
    if (!doc) {
      statusBadge = el("span", { class: "badge badge-neutral", text: t("检测中…") });
      statusText = t("正在读取 Python 与外部依赖状态。");
    } else if (doc.ok) {
      const optMiss = Array.isArray(doc.missing) ? doc.missing.length : 0;
      statusBadge = el("span", { class: "badge badge-ok", text: t("必需依赖齐全") });
      statusText = optMiss
        ? t("Python {ver} · 可选依赖缺 {n} 项", { ver: doc.python_version || "", n: optMiss })
        : t("Python {ver} · 全部依赖已就绪", { ver: doc.python_version || "" });
    } else {
      const reqN = Array.isArray(doc.missing_required) ? doc.missing_required.length : 0;
      statusBadge = el("span", { class: "badge badge-danger", text: t("缺少 {n} 项必需依赖", { n: reqN }) });
      const firstMiss = doc.missing_required && doc.missing_required[0]
        ? translateDoctorItem({ name: doc.missing_required[0] }).name
        : "";
      statusText = firstMiss
        ? t("缺少：{name} 等，请打开完整环境自检查看修复命令。", { name: firstMiss })
        : t("请打开完整环境自检查看修复命令。");
    }

    envSection.appendChild(el("div", { class: "st-row" },
      el("div", { class: "st-row-text" },
        el("div", { class: "st-inline-actions" }, statusBadge),
        el("span", { class: "st-row-hint", text: statusText })
      ),
      typeof o.onOpenDoctor === "function"
        ? el("button", {
            class: "btn btn-sm", type: "button",
            onclick: () => {
              modal.close();
              o.onOpenDoctor();
            }
          }, t("打开完整环境自检"))
        : null
    ));

    paneHost.append(verSection, envSection);
  }

  function renderPane() {
    clear(paneHost);
    if (activeTab === "general") buildGeneralPane();
    else if (activeTab === "shortcuts") buildShortcutsPane();
    else if (activeTab === "proofread") buildProofreadPane();
    else buildAboutPane();
  }

  function renderFoot() {
    clear(foot);
    if (activeTab === "shortcuts") {
      foot.appendChild(el("button", {
        class: "btn btn-ghost btn-sm",
        type: "button",
        disabled: isDefault(),
        onclick: () => {
          registerCapture(null);
          const saved = resetKeys();
          toast(saved ? t("快捷键已恢复默认") : t("已恢复默认（本次有效，没能存到本地）"),
                saved ? "success" : "warn", 5000);
          renderAll();
          notifyKeysChanged();
        }
      }, t("恢复默认快捷键")));
    } else if (activeTab === "proofread") {
      foot.appendChild(el("button", {
        class: "btn btn-ghost btn-sm",
        type: "button",
        disabled: isGridPrefsDefault(loadGridPrefs()),
        onclick: () => {
          saveGridPrefs(DEFAULT_GRID_PREFS);
          emitEvent("bookflow:grid-prefs-changed");
          toast(t("网格默认布局已恢复"), "success", 3200);
          renderAll();
        }
      }, t("恢复默认网格")));
    } else {
      foot.appendChild(el("span", { class: "st-foot-hint", text: t("更改自动保存在当前浏览器") }));
    }
    foot.appendChild(el("span", { class: "spacer" }));
    foot.appendChild(el("button", {
      class: "btn btn-primary",
      type: "button",
      onclick: () => modal.close()
    }, t("关闭")));
  }

  function renderAll() {
    const titleEl = modal && modal.panel ? modal.panel.querySelector(".modal-title") : null;
    if (titleEl) titleEl.textContent = t("设置");
    renderNav();
    renderPane();
    renderFoot();
  }

  const onLangChanged = () => {
    if (closed) return;
    registerCapture(null);
    renderAll();
  };

  const modal = openModal({
    title: t("设置"),
    body: layout,
    width: 720,
    hideFoot: true,
    onClose: () => {
      closed = true;
      registerCapture(null);
      if (typeof window !== "undefined") {
        window.removeEventListener("bookflow:lang-changed", onLangChanged);
      }
    }
  });

  modal.panel.classList.add("st-modal");
  modal.body.classList.add("st-body");
  modal.panel.appendChild(foot);
  renderAll();

  if (typeof window !== "undefined") {
    window.addEventListener("bookflow:lang-changed", onLangChanged);
  }

  return modal;
}
