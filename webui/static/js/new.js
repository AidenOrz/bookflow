// 新建任务页（#/new）—— 三步向导：来源 / 书目与方案 / 确认。
// 契约见 webui/API.md（POST /api/upload、POST /api/runs）；设计见 docs/UI-DESIGN.md §4.2。
// 第三步是确认闸门：把方案与高级参数合并后的**最终生效参数**逐项摊开给人核对。
import { el, clear, fmt, toast, errorBar, openModal, confirmDialog } from "./ui.js";
import { t, bi, translatePreset } from "./i18n.js";
import { uploadPdf, probeLocalPdf, createRun, getDoctor, savePreset, deletePreset, describeError } from "./api.js";
import { PARAM_ORDER, paramLabel, formatParamValue } from "./params.js";

const STEP_TITLES = ["来源", "书目与方案", "确认"];

const STAGE_ALL_TEXT = "全部 9 个阶段：渲染 → 文字层 → OCR → 修复 → 版面 → Markdown → 核对 → 审核 → 成品";


const PARAM_DESC = {
  ocr_engine: "选择主 OCR 引擎：auto（默认，MinerU 就绪时优先，无则自动回退 RapidOCR）、mineru（高精识别+自带版面）、rapidocr（内置引擎）。",
  mineru_tier: "MinerU 解析档位：standard（推荐默认，1.2B VLM 帕累托最优，需 ≥6 GB 显存）；flash/basic（纯 ONNX 省显存）；advanced（两阶段 VLM，慢且丢原生目录块）。",
  mineru_ocr_mode: "控制 MinerU 对 PDF 页面的识别策略，默认使用 MinerU 自动模式。",
  dpi: "页面渲染分辨率。常规扫描书设为 300 即可，低清晰度扫描件可降到 200 以提升速度。",
  device: "OCR 推理使用的计算设备；默认 auto，由系统自动选择可用设备。",
  model: "OCR 识别模型档位；中文印刷书默认推荐 small（兼顾速度与准确率），medium / server 仅作备选。",
  limit_pages: "只处理前若干页，适合快速打样；留空表示处理全书。",
  text_layer: "off = 完全不用 PDF 文字层，全程 OCR 识别；verify = 优先抽取文字层并与 OCR 核对；only = 仅用文字层不跑 OCR。",
  clean_typography: "默认开启：清理正文汉字间多余单空格、中文半角冒号/逗号/分号及混用括号。",
  conservative_fix: "开启时形近字只列为待校对候选，不自动改写正文。",
  no_layout: "开启后将跳过标题、段落、插图的版面还原，仅产出纯文本流。",
  procs: "并行处理的进程数，影响 CPU 占用与总用时。",
  toc_depth: "生成目录时保留到第几级标题。",
  force: "忽略已有的中间文件，全部重新处理。"
};

// 纯函数：提取 MinerU 可用状态（无 DOM 依赖，便于 Node 单测）。
export function mineruAvailabilityState(doctorData, tier = "standard") {
  const items = (doctorData && Array.isArray(doctorData.items)) ? doctorData.items : [];
  const mu = items.filter((x) => x && x.name === "mineru")[0] || null;
  if (!mu) return { status: "unknown", ok: false, path: "", hint: "" };
  if (mu.ok) return { status: "ready", ok: true, path: mu.path || "", hint: "" };
  const onnxOnly = tier === "flash" || tier === "basic";
  if (onnxOnly && mu.path) {
    return {
      status: "ready",
      ok: true,
      path: mu.path,
      hint: t("纯 ONNX 档位（{tier}）无需 6 GB 显存即可运行。", { tier })
    };
  }
  return {
    status: "missing",
    ok: false,
    path: mu.path || "",
    hint: mu.fix ? (translateDoctorItemFix(mu.fix)) : t("未检测到可用的 MinerU；如需启用请在根目录 bookflow.env 配置 BOOKFLOW_MINERU_KIT。")
  };
}

function translateDoctorItemFix(fix) {
  const s = String(fix || "");
  if (s.indexOf("未安装可选引擎 MinerU") >= 0) {
    return t("未安装可选引擎 MinerU（不影响默认 RapidOCR 正常出书）。如需启用：在独立 Python 3.12 环境安装 mineru-kit 后，在根目录 bookflow.env 配置 BOOKFLOW_MINERU_KIT，然后点击「刷新」。");
  }
  return s;
}

// 纯函数：校验并归一化自定义方案保存请求体（无 DOM 依赖，便于 Node 单测）。
export function normalizeCustomPresetPayload(name, description, params) {
  const cleanName = String(name || "").trim();
  if (!cleanName) return { ok: false, error: t("请输入方案名称") };
  if (cleanName.length > 40) return { ok: false, error: t("方案名称不能超过 40 个字符") };
  const cleanDesc = String(description || "").trim().slice(0, 200);
  const src = (params && typeof params === "object") ? params : {};
  const allow = [
    "ocr_engine", "mineru_tier", "mineru_ocr_mode", "text_layer", "conservative_fix",
    "clean_typography", "no_layout", "dpi", "device", "model",
    "limit_pages", "procs", "toc_depth"
  ];
  const outParams = {};
  for (let i = 0; i < allow.length; i++) {
    const k = allow[i];
    if (src[k] !== undefined && src[k] !== null && src[k] !== "") outParams[k] = src[k];
  }
  return { ok: true, payload: { name: cleanName, description: cleanDesc, params: outParams } };
}


// book_id：支持中文/Unicode 字母数字、下划线与连字符；与后端 runs.is_valid_id() / _sanitize_id() 同口径。
const WIN_RESERVED = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i;

export function slugifyBookId(title) {
  const s = String(title || "")
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{N}_-]+/gu, "-")
    .replace(/-{2,}/g, "-")
    .replace(/^[-._]+|[-._]+$/g, "")
    .slice(0, 40)
    .replace(/[-._]+$/g, "");
  if (!s || WIN_RESERVED.test(s.split(".")[0])) return "";
  return s;
}

function randomBookId() {
  let rand = "";
  const abc = "abcdefghijklmnopqrstuvwxyz0123456789";
  for (let i = 0; i < 6; i++) rand += abc.charAt(Math.floor(Math.random() * abc.length));
  return "book-" + rand;
}

function field(labelText, control, hintText) {
  return el("label", { class: "field" },
    el("span", { class: "field-label", text: labelText }),
    control,
    hintText ? el("span", { class: "field-hint", text: hintText }) : null
  );
}

export function mount(ctx) {
  const state0 = ctx.store.state || {};
  let presets = Array.isArray(state0.presets) ? state0.presets.slice() : [];
  const root = el("div", { class: "view view-new" });

  const CUSTOM_PRESET_CARD = {
    id: "custom",
    name: "自定义",
    description: "自由组合文字层、保守修改、版面还原与高级参数",
    builtin: false,
    isVirtualCustom: true,
    params: {}
  };

  const draft = {
    step: 1,
    maxStep: 1,
    source: null,          // { upload_id, path, pages, meta, file_name }
    uploading: false,
    title: "",
    bookId: "",
    bookIdTouched: false,
    author: "",
    publisher: "",
    presetId: presets.length ? presets[0].id : "custom",
    custom: {
      textLayer: "off",
      conservativeFix: false,
      noLayout: false
    },
    adv: {
      ocrEngine: "auto", mineruTier: "standard", mineruOcrMode: "auto", cleanTypography: true,
      dpi: "300", device: "auto", model: "small", limitPages: ""
    },
    // 书名与上传编号都没有可用字符时的兜底标识。
    // 必须在本视图内保持不变，否则每敲一个字标识就变一次，确认页没法核对。
    fallbackBookId: randomBookId()
  };

  // 方案里如果写死了 limit_pages，就把它摆进高级参数，免得「留空=全部」变成暗改。
  // 但用户一旦手改过这一项，就不再拿方案的值覆盖回去。
  let limitTouched = false;
  function syncLimitFromPreset() {
    if (limitTouched) return;
    const p = presets.filter((x) => x.id === draft.presetId)[0];
    const lp = p && p.params ? p.params.limit_pages : undefined;
    draft.adv.limitPages = lp === undefined || lp === null ? "" : String(lp);
  }
  syncLimitFromPreset();

  function currentPreset() {
    if (draft.presetId === "custom") return CUSTOM_PRESET_CARD;
    for (let i = 0; i < presets.length; i++) if (presets[i].id === draft.presetId) return presets[i];
    return null;
  }

  // preset.params 与高级参数合并 —— 这就是确认表里展示、也是发给后端的 params
  let dpiAdjusted = false;

  function effectiveParams() {
    const out = {};
    const p = currentPreset();
    const base = (p && p.params) || {};
    const ok = Object.keys(base);
    for (let i = 0; i < ok.length; i++) out[ok[i]] = base[ok[i]];

    if (draft.presetId === "custom") {
      out.text_layer = draft.custom.textLayer || "off";
      out.conservative_fix = !!draft.custom.conservativeFix;
      out.no_layout = !!draft.custom.noLayout;
    }

    const dpiRaw = String(draft.adv.dpi === undefined || draft.adv.dpi === null ? "" : draft.adv.dpi).trim();
    const dpiOk = /^[0-9]+$/.test(dpiRaw) && Number(dpiRaw) >= 72 && Number(dpiRaw) <= 600;
    dpiAdjusted = dpiRaw !== "" && !dpiOk;
    out.ocr_engine = draft.adv.ocrEngine || "auto";
    out.mineru_tier = draft.adv.mineruTier || (base.mineru_tier || "standard");
    out.mineru_ocr_mode = draft.adv.mineruOcrMode || (base.mineru_ocr_mode || "auto");
    out.clean_typography = draft.adv.cleanTypography !== false;
    out.dpi = dpiOk ? Number(dpiRaw) : 300;
    out.device = draft.adv.device || "auto";
    out.model = draft.adv.model || "small";

    const limRaw = String(draft.adv.limitPages === undefined || draft.adv.limitPages === null ? "" : draft.adv.limitPages).trim();
    if (limRaw === "") delete out.limit_pages;
    else if (/^[0-9]+$/.test(limRaw) && Number(limRaw) > 0) out.limit_pages = Number(limRaw);

    return out;
  }

  function orderedKeys(params) {
    const keys = Object.keys(params);
    const head = PARAM_ORDER.filter((k) => keys.indexOf(k) >= 0);
    const rest = keys.filter((k) => PARAM_ORDER.indexOf(k) < 0).sort();
    return head.concat(rest);
  }

  // ================= 页头 =================
  root.appendChild(el("div", { class: "page-head" },
    el("div", null,
      el("h1", { class: "page-title", text: t("新建任务") }),
      el("p", { class: "page-sub", text: t("上传 PDF → 填书目、选方案 → 核对最终参数后开始处理。") })
    ),
    el("div", { class: "page-head-actions" },
      el("a", { class: "btn", href: "#/tasks" }, t("返回任务列表"))
    )
  ));

  // ================= 步骤指示器 =================
  const stepperItems = [];
  const stepper = el("ol", { class: "nw-steps" });
  STEP_TITLES.forEach((label, i) => {
    const no = i + 1;
    const item = el("li", { class: "nw-step", dataset: { step: String(no) } },
      el("span", { class: "nw-step-no", text: String(no) }),
      el("span", { class: "nw-step-label", text: t(label) })
    );
    item.addEventListener("click", () => {
      if (no <= draft.maxStep && no !== draft.step) goStep(no);
    });
    stepperItems.push(item);
    stepper.appendChild(item);
    if (i < STEP_TITLES.length - 1) stepper.appendChild(el("li", { class: "nw-step-sep", "aria-hidden": "true" }, "›"));
  });
  root.appendChild(stepper);

  // ================= 步骤 1：来源 =================
  // tabindex=-1 让每一步的面板本身可被聚焦：切换步骤后把焦点放在面板顶部，
  // 而不是聚焦页面底部的「开始处理」——那会把页面滚到底，刚进这一步就看不到标题
  const panel1 = el("section", { class: "card nw-panel", tabindex: "-1", dataset: { step: "1" } });
  const panel2 = el("section", { class: "card nw-panel", tabindex: "-1", dataset: { step: "2" }, hidden: true });
  const panel3 = el("section", { class: "card nw-panel", tabindex: "-1", dataset: { step: "3" }, hidden: true });

  // --- 1.1 上传区与本机路径切换 ---
  let sourceTab = "upload";   // "upload" | "local"
  const sourceSeg = el("div", { class: "segmented nw-source-tabs" });

  const fileInput = el("input", {
    type: "file", accept: ".pdf,application/pdf", class: "nw-file-input", hidden: true,
    onchange: (ev) => {
      const f = ev.target.files && ev.target.files[0];
      if (f) doUpload(f);
      ev.target.value = "";
    }
  });

  const dropTitle = el("div", { class: "nw-drop-title", text: t("把 PDF 拖到这里") });
  const dropDesc = el("div", { class: "nw-drop-desc", text: t("或者点击选择文件。仅支持 .pdf 格式，上传后会自动保存到工作目录中。") });

  const progressBox = el("div", { class: "nw-progress", hidden: true },
    el("div", { class: "progress" },
      el("div", { class: "progress-fill", style: { width: "0%" } })
    ),
    el("div", { class: "nw-progress-text", text: t("上传中… 0%") })
  );

  const dropZone = el("div", { class: "nw-drop", tabindex: "0", role: "button", "aria-label": t("选择或拖入 PDF 文件") },
    el("div", { class: "nw-drop-icon", text: "⇪" }),
    dropTitle,
    dropDesc,
    el("button", { class: "btn btn-primary", type: "button", onclick: () => fileInput.click() }, t("选择 PDF 文件")),
    fileInput,
    progressBox
  );
  dropZone.addEventListener("click", (ev) => {
    if (ev.target && ev.target.closest && ev.target.closest("button")) return;
    fileInput.click();
  });
  dropZone.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); fileInput.click(); }
  });
  dropZone.addEventListener("dragover", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    dropZone.classList.add("is-drag");
  });
  dropZone.addEventListener("dragleave", () => dropZone.classList.remove("is-drag"));
  dropZone.addEventListener("drop", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    dropZone.classList.remove("is-drag");
    const f = ev.dataTransfer && ev.dataTransfer.files ? ev.dataTransfer.files[0] : null;
    if (!f) return;
    if (!/\.pdf$/i.test(f.name) && f.type !== "application/pdf") {
      toast(t("只接受 .pdf 文件"), "error");
      return;
    }
    doUpload(f);
  });

  // --- 1.1b 本机路径探测区 ---
  const localPathInput = el("input", {
    class: "input mono", type: "text",
    placeholder: t("例如：E:\\books\\sample.pdf 或 input/lacan/source.pdf"),
    onkeydown: (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); doProbeLocal(); }
    }
  });
  const probeBtn = el("button", {
    class: "btn btn-primary", type: "button",
    onclick: () => doProbeLocal()
  }, t("读取文件信息"));
  const localBox = el("div", { class: "nw-local", hidden: true },
    el("label", { class: "field" },
      el("span", { class: "field-label", text: t("本机 PDF 路径（不上传复制，直接读取页数与元信息）") }),
      el("div", { class: "nw-local-row" }, localPathInput, probeBtn),
      el("span", { class: "field-hint", text: t("支持完整本机路径（如 E:\\books\\xxx.pdf）或相对仓库根目录的路径。适合几百 MB 的大扫描 PDF。") })
    )
  );

  function syncSourceTabs() {
    clear(sourceSeg);
    [["upload", "上传 PDF"], ["local", "选择本机路径"]].forEach(([id, lbl]) => {
      sourceSeg.appendChild(el("button", {
        type: "button",
        class: sourceTab === id ? "active" : "",
        onclick: () => {
          if (sourceTab === id) return;
          sourceTab = id;
          step1Error.hidden = true;
          syncSourceTabs();
          if (id === "local") setTimeout(() => localPathInput.focus(), 0);
        }
      }, t(lbl)));
    });
    dropZone.hidden = sourceTab !== "upload";
    localBox.hidden = sourceTab !== "local";
  }
  syncSourceTabs();

  // --- 1.2 已上传/已选择结果 ---
  const sourceCard = el("div", { class: "nw-source", hidden: true });

  const step1Error = el("div", { class: "nw-inline-error", hidden: true });

  const next1 = el("button", { class: "btn btn-primary", type: "button", onclick: () => { if (validateStep1()) goStep(2); } }, t("下一步"));

  panel1.appendChild(el("div", { class: "card-head" },
    el("h2", { class: "card-title", text: t("1 · 来源") }),
    el("span", { class: "card-sub", text: t("上传 PDF 或直接指定本机路径") })
  ));
  panel1.appendChild(el("div", { class: "card-body" }, sourceSeg, dropZone, localBox, sourceCard, step1Error));
  panel1.appendChild(el("div", { class: "nw-foot" },
    el("span", { class: "spacer" }),
    next1
  ));

  async function doProbeLocal() {
    const p = String(localPathInput.value || "").trim();
    if (!p) {
      toast(t("请先输入本机 PDF 文件路径"), "warn");
      localPathInput.focus();
      return;
    }
    if (draft.uploading) return;
    draft.uploading = true;
    step1Error.hidden = true;
    probeBtn.disabled = true;
    probeBtn.textContent = t("读取中…");
    try {
      const res = await probeLocalPdf(p);
      if (!ctx.alive()) return;
      const resolvedPath = res.path || p;
      const baseName = String(resolvedPath).split(/[\\/]/).pop() || "source.pdf";
      draft.source = {
        upload_id: "",
        path: resolvedPath,
        pages: res.pages === undefined ? null : res.pages,
        meta: res.meta || {},
        file_name: baseName,
        is_local: true,
        replaced: false
      };
      const meta = draft.source.meta || {};
      if (meta.title && !draft.title.trim()) {
        draft.title = String(meta.title);
        titleInput.value = draft.title;
        refreshBookIdHint();
      }
      if (meta.author && !draft.author.trim()) {
        draft.author = String(meta.author);
        authorInput.value = draft.author;
      }
      toast(t("已读取本机 PDF：{name}", { name: baseName }), "success");
      renderSource();
      renderStep2Gates();
    } catch (err) {
      if (!ctx.alive()) return;
      const msg = describeError(err);
      toast(msg, "error", 8000);
      clear(step1Error).appendChild(errorBar(msg));
      step1Error.hidden = false;
    } finally {
      draft.uploading = false;
      probeBtn.disabled = false;
      probeBtn.textContent = t("读取文件信息");
      if (ctx.alive()) { renderSource(); renderStep2Gates(); }
    }
  }

  const pctText = progressBox.querySelector(".nw-progress-text");
  const pctFill = progressBox.querySelector(".progress-fill");

  async function doUpload(file) {
    if (draft.uploading) return;
    draft.uploading = true;
    step1Error.hidden = true;
    progressBox.hidden = false;
    pctFill.style.width = "0%";
    pctText.textContent = t("上传中… 0%");
    dropZone.classList.add("is-busy");
    dropTitle.textContent = t("正在上传 {name}", { name: file.name });
    dropDesc.textContent = t("文件正在写入工作目录，请不要关闭页面。");
    try {
      const res = await uploadPdf(file, (ratio) => {
        const pct = Math.max(0, Math.min(100, Math.round(ratio * 100)));
        pctFill.style.width = pct + "%";
        pctText.textContent = t("上传中… {pct}%", { pct });
      });
      if (!ctx.alive()) return;
      draft.source = {
        upload_id: res.upload_id || "",
        path: res.path || "",
        pages: res.pages === undefined ? null : res.pages,
        meta: res.meta || {},
        file_name: file.name,
        // 这个书 ID 之前是另一份文件：run 目录里的页图/文字层/OCR 全是上一本的。
        // 必须在「新建任务」这一步就说清楚，否则用户以为点了运行就在跑新书。
        replaced: res.replaced === true
      };
      const metaTitle = draft.source.meta && draft.source.meta.title ? String(draft.source.meta.title) : "";
      if (metaTitle && !draft.title.trim()) {
        draft.title = metaTitle;
        titleInput.value = metaTitle;
      }
      if (!draft.bookIdTouched) {
        const autoId = slugifyBookId(draft.title) || res.upload_id || "";
        if (autoId) {
          draft.bookId = autoId;
          bookIdInput.value = autoId;
        }
        refreshBookIdHint();
      }
      if (res.replaced) {
        toast(t("该书籍编号此前对应过另一份 PDF，开始处理前会清理旧书页图与识别结果（校对清单会自动备份，不会丢失）"),
          "warn", 12000);
      } else {
        toast(t("上传完成：{path}", { path: res.path || file.name }), "success");
      }
      renderSource();
      renderStep2Gates();
    } catch (err) {
      if (!ctx.alive()) return;
      const msg = describeError(err);
      toast(msg, "error", 8000);
      clear(step1Error).appendChild(errorBar(msg));
      step1Error.hidden = false;
    } finally {
      draft.uploading = false;
      progressBox.hidden = true;
      dropZone.classList.remove("is-busy");
      dropTitle.textContent = t("把 PDF 拖到这里");
      dropDesc.textContent = t("或者点击选择文件。仅支持 .pdf 格式，上传后会自动保存到工作目录中。");
      if (ctx.alive()) { renderSource(); renderStep2Gates(); }
    }
  }

  function renderSource() {
    const s = draft.source;
    if (!s) { sourceCard.hidden = true; return; }
    sourceCard.hidden = false;
    clear(sourceCard);
    const meta = s.meta || {};
    sourceCard.appendChild(el("div", { class: "nw-source-head" },
      el("span", { class: "badge " + (s.is_local ? "badge-accent" : "badge-ok"),
        text: s.is_local ? t("本机路径") : t("已上传") }),
      el("span", { class: "nw-source-name", text: s.file_name || "source.pdf", title: s.file_name || "" }),
      el("span", { class: "spacer" }),
      el("button", {
        class: "btn btn-sm btn-ghost", type: "button",
        onclick: () => {
          const wasLocal = !!s.is_local;
          draft.source = null;
          renderSource();
          renderStep2Gates();
          if (wasLocal) {
            sourceTab = "local";
            syncSourceTabs();
            setTimeout(() => localPathInput.focus(), 0);
          } else {
            fileInput.click();
          }
        }
      }, t("换一个文件"))
    ));
    const rows = [
      [s.is_local ? t("本机路径") : t("保存位置"), s.path || t("（空）")],
      [t("页数"), s.pages === null || s.pages === undefined ? t("无法读取（pdfinfo 未返回页数）") : t("{n} 页", { n: fmt.num(s.pages) })]
    ];
    if (!s.is_local) rows.push([t("书籍编号"), s.upload_id || t("（空）")]);
    rows.push([t("PDF 内书名"), meta.title || t("（空）")]);
    rows.push([t("PDF 内作者"), meta.author || t("（空）")]);
    if (s.replaced) rows.push([t("覆盖提示"), t("该书籍编号曾用于另一份文件，开始处理前会清理旧文件")]);
    const dl = el("dl", { class: "nw-kv" });
    rows.forEach((row) => {
      dl.appendChild(el("dt", { text: row[0] }));
      dl.appendChild(el("dd", { class: "mono", text: row[1] }));
    });
    sourceCard.appendChild(dl);
  }

  function validateStep1() {
    if (draft.uploading) { toast(t("文件还在上传，请稍候"), "warn"); return false; }
    if (!draft.source) {
      clear(step1Error).appendChild(errorBar(t("还没有可用的 PDF。请先上传一个文件再进入下一步。")));
      step1Error.hidden = false;
      return false;
    }
    step1Error.hidden = true;
    return true;
  }

  // ================= 步骤 2：书目与方案 =================
  const titleInput = el("input", {
    class: "input", type: "text", placeholder: t("例如：拉康式主体：在语言与享乐之间"),
    oninput: (ev) => {
      draft.title = ev.target.value;
      if (!draft.bookIdTouched) {
        const nextId = slugifyBookId(draft.title) || (draft.source && draft.source.upload_id) || draft.fallbackBookId;
        draft.bookId = nextId;
        bookIdInput.value = nextId;
      }
      refreshBookIdHint();
    }
  });
  const bookIdInput = el("input", {
    class: "input mono", type: "text", placeholder: t("默认随书名自动生成（支持中文）"),
    oninput: (ev) => {
      draft.bookIdTouched = true;
      draft.bookId = ev.target.value;
      refreshBookIdHint();
    }
  });
  const authorInput = el("input", {
    class: "input", type: "text", placeholder: t("可留空"),
    oninput: (ev) => { draft.author = ev.target.value; }
  });
  const publisherInput = el("input", {
    class: "input", type: "text", placeholder: t("可留空"),
    oninput: (ev) => { draft.publisher = ev.target.value; }
  });
  const bookIdHint = el("span", { class: "field-hint" });

  function bookIdOf(title) {
    if (draft.bookIdTouched) {
      return slugifyBookId(draft.bookId);
    }
    return slugifyBookId(title) || (draft.source && draft.source.upload_id) || draft.fallbackBookId;
  }

  function refreshBookIdHint() {
    clear(bookIdHint);
    const id = bookIdOf(draft.title);
    if (!id) {
      bookIdHint.appendChild(el("span", { class: "err", text: t("目录名不能为空，且不能使用 Windows 保留设备名或纯标点符号。") }));
      return;
    }
    bookIdHint.appendChild(el("span", { text: t("任务将保存到：") }));
    bookIdHint.appendChild(el("span", { class: "mono tk-id", text: "runs/" + id }));
  }
  refreshBookIdHint();

  const presetGrid = el("div", { class: "nw-presets" });
  const presetError = el("div", { class: "nw-inline-error", hidden: true });

  // --- 自定义策略面板（仅选中「自定义」卡片时展开） ---
  const customTextLayerSelect = el("select", {
    class: "select",
    onchange: (ev) => { draft.custom.textLayer = ev.target.value; }
  }, [
    ["off", "完全不用文字层（全程 OCR）"],
    ["verify", "优先用文字层核对"],
    ["only", "仅用文字层（不跑 OCR）"]
  ].map(([v, lbl]) => el("option", { value: v, selected: draft.custom.textLayer === v }, t(lbl))));
  const customConservativeInput = el("input", {
    type: "checkbox",
    checked: !!draft.custom.conservativeFix,
    onchange: (ev) => { draft.custom.conservativeFix = !!ev.target.checked; }
  });
  const customNoLayoutInput = el("input", {
    type: "checkbox",
    checked: !!draft.custom.noLayout,
    onchange: (ev) => { draft.custom.noLayout = !!ev.target.checked; }
  });
  const customBox = el("div", { class: "nw-custom-box", hidden: true },
    el("div", { class: "nw-adv-grid" },
      field(t("文字层策略"), customTextLayerSelect, t("决定是否抽取并核对 PDF 自带文字层")),
      el("label", { class: "field" },
        el("span", { class: "field-label", text: t("保守修改") }),
        el("label", { class: "nw-check-row" },
          customConservativeInput,
          el("span", { text: t("形近字仅出候选，不自动改写正文") })
        )
      ),
      el("label", { class: "field" },
        el("span", { class: "field-label", text: t("跳过版面还原") }),
        el("label", { class: "nw-check-row" },
          customNoLayoutInput,
          el("span", { text: t("跳过标题/段落/插图版面分析") })
        )
      )
    )
  );

  function syncPresetsIntoStore(nextList) {
    presets = Array.isArray(nextList) ? nextList.slice() : [];
    if (ctx.store.state) ctx.store.state.presets = presets.slice();
  }

  function applyControlsFromDraft() {
    ocrEngineSelect.value = draft.adv.ocrEngine || "auto";
    mineruTierSelect.value = draft.adv.mineruTier || "standard";
    mineruModeSelect.value = draft.adv.mineruOcrMode || "auto";
    cleanTypoInput.checked = draft.adv.cleanTypography !== false;
    dpiInput.value = draft.adv.dpi;
    deviceSelect.value = draft.adv.device || "auto";
    modelSelect.value = draft.adv.model || "small";
    limitInput.value = draft.adv.limitPages;
    customTextLayerSelect.value = draft.custom.textLayer || "off";
    customConservativeInput.checked = !!draft.custom.conservativeFix;
    customNoLayoutInput.checked = !!draft.custom.noLayout;
    renderMineruTierHint();
  }

  async function doDeletePreset(p) {
    const ok = await confirmDialog({
      title: t("删除自定义方案"),
      message: t("确定删除方案「{name}」吗？删除后无法恢复。", { name: p.name || p.id }),
      confirmText: t("删除"),
      cancelText: t("取消"),
      danger: true
    });
    if (!ok || !ctx.alive()) return;
    try {
      const res = await deletePreset(p.id);
      if (!ctx.alive()) return;
      syncPresetsIntoStore(res.presets);
      if (draft.presetId === p.id) {
        draft.presetId = presets.length ? presets[0].id : "custom";
      }
      renderPresets();
      toast(t("已删除方案：{name}", { name: p.name || p.id }), "success");
    } catch (err) {
      if (ctx.alive()) toast(t("删除失败：{msg}", { msg: describeError(err) }), "error", 8000);
    }
  }

  function openSavePresetModal() {
    const nameInput = el("input", {
      class: "input", type: "text", maxlength: "40",
      placeholder: t("例如：法文哲学扫描本")
    });
    const descInput = el("input", {
      class: "input", type: "text", maxlength: "200",
      placeholder: t("可选：说明适用场景")
    });
    const errBox = el("div", { class: "nw-inline-error", hidden: true });
    const modalBody = el("div", { style: { display: "flex", flexDirection: "column", gap: "12px" } },
      field(t("方案名称（必填）"), nameInput, t("保存当前已选方案、OCR 引擎与高级参数")),
      field(t("说明"), descInput, t("可留空")),
      errBox
    );
    const modal = openModal({
      title: t("保存为自定义方案"),
      body: modalBody,
      width: 480,
      actions: [
        { label: t("取消"), kind: "ghost" },
        {
          label: t("保存方案"),
          kind: "primary",
          onClick: async () => {
            const norm = normalizeCustomPresetPayload(nameInput.value, descInput.value, effectiveParams());
            if (!norm.ok) {
              clear(errBox).appendChild(errorBar(norm.error));
              errBox.hidden = false;
              nameInput.focus();
              return false;
            }
            errBox.hidden = true;
            try {
              const res = await savePreset(norm.payload);
              if (!ctx.alive()) return true;
              syncPresetsIntoStore(res.presets);
              if (res.preset && res.preset.id) draft.presetId = res.preset.id;
              renderPresets();
              toast(t("已保存方案：{name}", { name: norm.payload.name }), "success");
              return true;
            } catch (err) {
              if (!ctx.alive()) return true;
              clear(errBox).appendChild(errorBar(describeError(err)));
              errBox.hidden = false;
              return false;
            }
          }
        }
      ]
    });
    return modal;
  }

  function renderPresets() {
    clear(presetGrid);
    const cards = presets.concat([CUSTOM_PRESET_CARD]);
    presetError.hidden = true;
    cards.forEach((rawP) => {
      const p = translatePreset(rawP);
      const active = p.id === draft.presetId;
      const isSavedCustom = !p.builtin && !p.isVirtualCustom;
      const params = p.params || {};
      const keys = Object.keys(params);
      const paramBox = el("div", { class: "nw-preset-params" });
      if (p.isVirtualCustom) {
        paramBox.appendChild(el("span", { class: "faint xs", text: t("选中后可自由设置文字层、保守修改与版面还原") }));
      } else if (!keys.length) {
        paramBox.appendChild(el("span", { class: "faint xs", text: t("（使用默认参数）") }));
      } else {
        keys.forEach((k) => {
          paramBox.appendChild(el("span", { class: "nw-preset-param" },
            el("span", { class: "nw-preset-key", text: paramLabel(k) }),
            el("span", { class: "nw-preset-val", text: formatParamValue(k, params[k]) })
          ));
        });
      }
      const delBtn = isSavedCustom
        ? el("button", {
            class: "btn btn-sm btn-ghost nw-preset-del", type: "button",
            title: t("删除自定义方案"),
            onclick: (ev) => {
              ev.stopPropagation();
              doDeletePreset(rawP);
            }
          }, t("删除"))
        : null;
      const card = el("div", {
        class: "nw-preset" + (active ? " is-active" : ""),
        role: "radio", tabindex: "0",
        "aria-checked": active ? "true" : "false",
        onclick: () => { choosePreset(p.id); },
        onkeydown: (ev) => {
          if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); choosePreset(p.id); }
        }
      },
        el("div", { class: "nw-preset-head" },
          el("span", { class: "nw-radio" + (active ? " is-on" : "") }),
          el("span", { class: "nw-preset-name", text: p.name || p.id }),
          isSavedCustom ? el("span", { class: "badge badge-neutral", text: t("自定义") }) : null,
          delBtn || el("span", { class: "nw-preset-id mono", text: p.id })
        ),
        el("div", { class: "nw-preset-desc", text: p.description || t("（无说明）") }),
        paramBox
      );
      presetGrid.appendChild(card);
    });
    customBox.hidden = draft.presetId !== "custom";
  }

  function choosePreset(id) {
    draft.presetId = id;
    const p = currentPreset();
    if (p && p.params && !p.isVirtualCustom) {
      const pp = p.params;
      if (pp.ocr_engine) draft.adv.ocrEngine = pp.ocr_engine;
      if (pp.mineru_tier) draft.adv.mineruTier = pp.mineru_tier;
      if (pp.mineru_ocr_mode) draft.adv.mineruOcrMode = pp.mineru_ocr_mode;
      if (pp.clean_typography !== undefined) draft.adv.cleanTypography = pp.clean_typography !== false;
      if (pp.dpi !== undefined) draft.adv.dpi = String(pp.dpi);
      if (pp.device) draft.adv.device = pp.device;
      if (pp.model) draft.adv.model = pp.model;
      if (pp.text_layer) draft.custom.textLayer = pp.text_layer;
      if (pp.conservative_fix !== undefined) draft.custom.conservativeFix = !!pp.conservative_fix;
      if (pp.no_layout !== undefined) draft.custom.noLayout = !!pp.no_layout;
    }
    syncLimitFromPreset();
    applyControlsFromDraft();
    renderPresets();
    renderMineruHint();
    renderMineruTierHint();
  }

  // --- OCR 引擎与 MinerU 档位选择（默认自动选择：MinerU 就绪时优先使用，未安装自动回退 RapidOCR） ---
  const ocrEngineSelect = el("select", {
    class: "select",
    onchange: (ev) => {
      draft.adv.ocrEngine = ev.target.value;
      renderMineruHint();
      renderMineruTierHint();
    }
  }, [
    ["auto", "自动选择（默认 · MinerU 就绪时优先，无则回退 RapidOCR）"],
    ["mineru", "MinerU（高精识别 + 自带版面分析）"],
    ["rapidocr", "RapidOCR（内置引擎）"]
  ].map(([v, lbl]) => el("option", { value: v, selected: draft.adv.ocrEngine === v }, t(lbl))));
  const mineruHint = el("span", { class: "field-hint" });

  const mineruTierSelect = el("select", {
    class: "select",
    onchange: (ev) => {
      draft.adv.mineruTier = ev.target.value;
      renderMineruHint();
      renderMineruTierHint();
    }
  }, [
    ["standard", "standard（推荐 · 1.2B VLM，帕累托最优）"],
    ["flash", "flash（纯 ONNX 极速，省显存）"],
    ["basic", "basic（纯 ONNX + 公式/表格）"],
    ["advanced", "advanced（两阶段 VLM，慢且丢目录块）"]
  ].map(([v, lbl]) => el("option", { value: v, selected: (draft.adv.mineruTier || "standard") === v }, t(lbl))));
  const mineruTierHint = el("span", { class: "field-hint" });

  function renderMineruTierHint() {
    clear(mineruTierHint);
    const eng = draft.adv.ocrEngine || "auto";
    const tier = draft.adv.mineruTier || "standard";
    const disabled = eng === "rapidocr";
    mineruTierSelect.disabled = disabled;
    if (disabled) {
      mineruTierHint.appendChild(el("span", { text: t("当前选择 RapidOCR，MinerU 档位不生效。") }));
      return;
    }
    if (tier === "standard") {
      mineruTierHint.appendChild(el("span", {
        text: t("推荐默认：ONNX 版面 + 1.2B VLM，字准与目录保留帕累托最优（需 ≥6 GB 显存，350 页约 20.7 分钟）。")
      }));
    } else if (tier === "flash") {
      mineruTierHint.appendChild(el("span", {
        text: t("纯 ONNX 极速档（<6 GB 可跑，350 页约 3.7 分钟），字准略输 RapidOCR、复杂表易丢字。")
      }));
    } else if (tier === "basic") {
      mineruTierHint.appendChild(el("span", {
        text: t("纯 ONNX + 公式/表格模型（<6 GB 可跑，350 页约 6.5 分钟），纯正文与 flash 一致。")
      }));
    } else {
      mineruTierHint.appendChild(el("span", {
        style: { color: "var(--warn, #b45309)" },
        text: t("⚠ 两阶段 VLM 慢 29%、多耗电 24%，净字准仅多 3 处且会丢失原生目录块（index），一般不推荐。")
      }));
    }
  }

  function renderMineruHint() {
    clear(mineruHint);
    const ms = mineruAvailabilityState(ctx.store.doctor, draft.adv.mineruTier || "standard");
    if (ms.status === "ready") {
      const extra = ms.hint ? bi("（", " (") + ms.hint + bi("）", ")") : bi("。", ".");
      mineruHint.appendChild(el("span", { text: t("MinerU 已就绪") + (ms.path ? bi("：", ": ") + ms.path : "") + extra }));
      return;
    }
    if (ms.status === "missing") {
      if (draft.adv.ocrEngine === "mineru") {
        mineruHint.appendChild(el("div", { class: "nw-warn", style: { width: "100%", marginTop: "6px" } },
          el("span", { class: "nw-warn-mark", text: "!" }),
          el("div", { class: "nw-inline-actions" },
            el("span", { text: ms.hint }),
            el("div", { class: "row-gap", style: { marginTop: "6px" } },
              el("button", {
                class: "btn btn-sm", type: "button",
                onclick: () => {
                  draft.adv.ocrEngine = "rapidocr";
                  ocrEngineSelect.value = "rapidocr";
                  renderMineruHint();
                  renderMineruTierHint();
                }
              }, t("切回 RapidOCR")),
              el("button", {
                class: "btn btn-sm btn-ghost", type: "button",
                onclick: () => {
                  draft.adv.ocrEngine = "auto";
                  ocrEngineSelect.value = "auto";
                  renderMineruHint();
                  renderMineruTierHint();
                }
              }, t("改为自动选择"))
            )
          )
        ));
      } else if (draft.adv.ocrEngine === "rapidocr") {
        mineruHint.appendChild(el("span", { text: t("当前使用内置 RapidOCR 引擎，无需配置 MinerU。") }));
      } else {
        mineruHint.appendChild(el("span", {
          text: t("未检测到可用 MinerU，将自动回退内置 RapidOCR 正常出书。") + (ms.hint ? bi("（", " (") + ms.hint + bi("）", ")") : "")
        }));
      }
      return;
    }
    mineruHint.appendChild(el("span", { text: t("默认自动选择：MinerU 就绪时优先使用，未配置 BOOKFLOW_MINERU_KIT 时自动回退内置 RapidOCR。") }));
  }
  renderMineruHint();
  renderMineruTierHint();
  if (!ctx.store.doctor) {
    getDoctor().then((doc) => {
      if (!ctx.alive()) return;
      ctx.store.doctor = doc;
      renderMineruHint();
      renderMineruTierHint();
    }).catch(() => { /* 忽略自检失败，保留中性提示 */ });
  }

  // --- 高级参数（可折叠） ---
  const dpiInput = el("input", {
    class: "input", type: "number", min: "72", max: "600", step: "1", value: draft.adv.dpi,
    oninput: (ev) => {
      draft.adv.dpi = ev.target.value;
      dpiInput.classList.toggle("input-invalid", !/^[0-9]+$/.test(String(ev.target.value).trim()));
    }
  });
  const deviceSelect = el("select", { class: "select", onchange: (ev) => { draft.adv.device = ev.target.value; } },
    ["auto", "cpu", "dml", "cuda"].map((v) => el("option", { value: v, selected: draft.adv.device === v }, v))
  );
  const modelSelect = el("select", { class: "select", onchange: (ev) => { draft.adv.model = ev.target.value; } },
    ["small", "medium", "server"].map((v) => el("option", { value: v, selected: draft.adv.model === v }, v))
  );
  const mineruModeSelect = el("select", {
    class: "select",
    onchange: (ev) => { draft.adv.mineruOcrMode = ev.target.value; }
  }, [
    ["auto", "自动（MinerU 默认）"],
    ["ocr", "全本视觉 OCR"],
    ["terms", "术语页视觉 OCR"]
  ].map(([v, lbl]) => el("option", { value: v, selected: (draft.adv.mineruOcrMode || "auto") === v }, t(lbl))));
  const cleanTypoInput = el("input", {
    type: "checkbox",
    checked: draft.adv.cleanTypography !== false,
    onchange: (ev) => { draft.adv.cleanTypography = !!ev.target.checked; }
  });
  const limitInput = el("input", {
    class: "input", type: "number", min: "1", step: "1", placeholder: t("留空 = 整本"),
    value: draft.adv.limitPages,
    oninput: (ev) => { limitTouched = true; draft.adv.limitPages = ev.target.value; }
  });

  const advBody = el("div", { class: "nw-adv-body", hidden: true },
    el("div", { class: "nw-adv-grid" },
      field("DPI", dpiInput, t("渲染分辨率，默认 300")),
      field(t("OCR 设备"), deviceSelect, t("选 auto 时由系统自动选择")),
      field(t("OCR 模型"), modelSelect, t("中文印刷书建议保持 small（更快且准确率更佳）")),
      field(t("MinerU 识别模式"), mineruModeSelect, t("控制 MinerU 对 PDF 页面的识别策略，默认使用 MinerU 自动模式")),
      el("label", { class: "field" },
        el("span", { class: "field-label", text: t("无损排版清洗") }),
        el("label", { style: { display: "inline-flex", alignItems: "center", gap: "8px", minHeight: "34px", cursor: "pointer" } },
          cleanTypoInput,
          el("span", { text: t("默认开启（清正文汉字间多余空格、中文半角冒号/逗号/分号及混用括号）") })
        )
      ),
      field(t("只渲染前 N 页"), limitInput, t("留空表示全书，打样时可填 20~50 页"))
    )
  );
  const advToggle = el("button", { class: "nw-adv-toggle", type: "button", "aria-expanded": "false",
    onclick: () => {
      const open = advBody.hidden;
      advBody.hidden = !open;
      advToggle.setAttribute("aria-expanded", open ? "true" : "false");
      advToggle.classList.toggle("is-open", open);
    }
  }, t("高级参数"));

  const step2Error = el("div", { class: "nw-inline-error", hidden: true });
  const back2 = el("button", { class: "btn", type: "button", onclick: () => goStep(1) }, t("上一步"));
  const next2 = el("button", { class: "btn btn-primary", type: "button", onclick: () => { if (validateStep2()) goStep(3); } }, t("下一步"));

  panel2.appendChild(el("div", { class: "card-head" },
    el("h2", { class: "card-title", text: t("2 · 书目与方案") }),
    el("span", { class: "card-sub", text: t("书名会写进成品；方案决定处理策略") })
  ));
  panel2.appendChild(el("div", { class: "card-body" },
    el("div", { class: "nw-form" },
      field(t("书名（必填）"), titleInput, t("将作为成书标题")),
      el("label", { class: "field" },
        el("span", { class: "field-label", text: t("目录名（书籍编号）") }),
        bookIdInput,
        bookIdHint
      ),
      field(t("作者"), authorInput, t("可留空")),
      field(t("出版社"), publisherInput, t("可留空"))
    ),
    el("div", { class: "nw-section-head" },
      el("div", { class: "nw-section-title", text: t("方案") }),
      el("button", {
        class: "btn btn-sm btn-ghost", type: "button",
        title: t("把当前参数保存为可复用的命名方案"),
        onclick: () => openSavePresetModal()
      }, t("保存为方案"))
    ),
    presetGrid,
    customBox,
    presetError,
    el("div", { class: "nw-form", style: { marginTop: "12px" } },
      el("label", { class: "field" },
        el("span", { class: "field-label", text: t("OCR 引擎") }),
        ocrEngineSelect,
        mineruHint
      ),
      el("label", { class: "field" },
        el("span", { class: "field-label", text: t("MinerU 档位") }),
        mineruTierSelect,
        mineruTierHint
      )
    ),
    el("div", { class: "nw-adv" }, advToggle, advBody),
    step2Error
  ));
  panel2.appendChild(el("div", { class: "nw-foot" }, back2, el("span", { class: "spacer" }), next2));

  let step2Touched = false;

  // 上传完成后把 PDF 元信息里的书名填进输入框（用户已手填就不覆盖）
  function renderStep2Gates() {
    if (draft.source) {
      const meta = draft.source.meta || {};
      if (!String(draft.title || "").trim() && meta.title) {
        draft.title = String(meta.title);
        titleInput.value = draft.title;
      }
      if (!draft.bookIdTouched) {
        const autoId = slugifyBookId(draft.title) || draft.source.upload_id || draft.fallbackBookId;
        draft.bookId = autoId;
        bookIdInput.value = autoId;
        refreshBookIdHint();
      }
    }
    titleInput.classList.toggle("input-invalid", step2Touched && !String(draft.title || "").trim());
    bookIdInput.classList.toggle("input-invalid", step2Touched && !bookIdOf(draft.title));
    renderMineruHint();
  }

  function validateStep2() {
    step2Touched = true;
    if (!currentPreset()) {
      clear(step2Error).appendChild(errorBar(t("没有任何可用方案，无法开始处理。")));
      step2Error.hidden = false;
      return false;
    }
    if (!String(draft.title).trim()) {
      clear(step2Error).appendChild(errorBar(t("请填写书名，它将用于成书标题及书籍编号。")));
      step2Error.hidden = false;
      titleInput.classList.add("input-invalid");
      titleInput.focus();
      return false;
    }
    if (!bookIdOf(draft.title)) {
      clear(step2Error).appendChild(errorBar(t("目录名（书籍编号）无效：请填写中文、字母、数字或连字符，勿用 Windows 保留设备名。")));
      step2Error.hidden = false;
      bookIdInput.classList.add("input-invalid");
      bookIdInput.focus();
      return false;
    }
    step2Error.hidden = true;
    titleInput.classList.remove("input-invalid");
    bookIdInput.classList.remove("input-invalid");
    return true;
  }

  // ================= 步骤 3：确认 =================
  const back3 = el("button", { class: "btn", type: "button", onclick: () => goStep(2) }, t("上一步"));
  const startBtn = el("button", { class: "btn btn-primary btn-lg", type: "button", onclick: () => submit() }, t("开始处理"));
  const step3Body = el("div", { class: "card-body" });
  const step3Error = el("div", { class: "nw-inline-error", hidden: true });

  panel3.appendChild(el("div", { class: "card-head" },
    el("h2", { class: "card-title", text: t("3 · 确认") }),
    el("span", { class: "card-sub", text: t("核对最终生效参数") })
  ));
  panel3.appendChild(step3Body);
  panel3.appendChild(el("div", { class: "nw-foot" }, back3, el("span", { class: "spacer" }), startBtn));

  function renderStep3() {
    clear(step3Body);
    const rawPreset = currentPreset();
    const preset = translatePreset(rawPreset);
    const eff = effectiveParams();
    const src = draft.source;
    const rid = bookIdOf(draft.title);

    step3Body.appendChild(el("div", { class: "nw-gate" },
      el("div", { class: "nw-gate-icon", text: "▣" }),
      el("div", null,
        el("div", { class: "nw-gate-title", text: t("这些是本次执行的最终参数，请核对后开始") }),
        el("div", { class: "nw-gate-sub", text: t("点击「开始处理」后，系统将严格按以下参数执行完整流程。参数有误需要重新处理，请先逐项核对。") })
      )
    ));

    const info = el("dl", { class: "nw-kv nw-kv-info" });
    const infoRows = [
      [t("书名"), draft.title || t("（空）")],
      [t("作者"), draft.author || t("（空）")],
      [t("出版社"), draft.publisher || t("（空）")],
      [t("方案"), preset ? (preset.name || preset.id) + " (" + preset.id + ")" : t("（未选择）")],
      [t("来源 PDF"), src ? (src.path || t("（空）")) : t("（未上传）")],
      [t("页数"), src && src.pages !== null && src.pages !== undefined ? t("{n} 页", { n: fmt.num(src.pages) }) : t("未知")],
      [t("书籍编号"), rid],
      [t("将跑阶段"), t(STAGE_ALL_TEXT)]
    ];
    infoRows.forEach((row) => {
      info.appendChild(el("dt", { text: row[0] }));
      info.appendChild(el("dd", { text: row[1] }));
    });
    step3Body.appendChild(info);

    step3Body.appendChild(el("div", { class: "nw-section-title", text: t("最终生效参数") }));
    const table = el("table", { class: "table nw-param-table" });
    table.appendChild(el("thead", null,
      el("tr", null,
        el("th", { text: t("参数名") }),
        el("th", { text: t("值") }),
        el("th", { text: t("说明") })
      )
    ));
    const tbody = el("tbody");
    orderedKeys(eff).forEach((k) => {
      tbody.appendChild(el("tr", null,
        el("td", null,
          el("span", { class: "nw-param-label", text: paramLabel(k) }),
          el("span", { class: "nw-param-key mono", text: k })
        ),
        el("td", { class: "nw-param-value", text: formatParamValue(k, eff[k]) }),
        el("td", { class: "nw-param-desc", text: PARAM_DESC[k] ? t(PARAM_DESC[k]) : t("由所选方案提供，界面不单独调整。") })
      ));
    });
    table.appendChild(tbody);
    step3Body.appendChild(table);

    if (dpiAdjusted) {
      step3Body.appendChild(el("div", { class: "nw-warn" },
        el("span", { class: "nw-warn-mark", text: "!" }),
        el("span", { text: t("DPI 只接受 72-600 的整数，你填的值不在范围内，将按默认 300 执行。要改请回上一步。") })
      ));
    }

    step3Body.appendChild(el("div", { class: "nw-note" },
      el("span", { class: "nw-note-dot" }),
      el("span", { text: t("调整方案或高级参数后，上表会实时更新；这里显示的就是最终生效的配置。") })
    ));
    step3Body.appendChild(step3Error);
  }

  let launching = false;
  async function submit() {
    if (launching) return;
    if (!draft.source) {
      toast(t("还没有上传 PDF"), "error");
      goStep(1);
      return;
    }
    if (!validateStep2()) {
      toast(t("书名是必填项"), "error");
      goStep(2);
      return;
    }
    const preset = currentPreset();
    if (!preset) { toast(t("没有可用的方案"), "error"); return; }

    const params = effectiveParams();
    const ms = mineruAvailabilityState(ctx.store.doctor, params.mineru_tier);
    if (params.ocr_engine === "mineru" && ms.status === "missing") {
      const fallbackOk = await confirmDialog({
        title: t("未检测到 MinerU"),
        message: (ms.hint || t("本机未安装或未配置 MinerU。")) + " " + t("是否自动回退为「自动选择」（使用内置 RapidOCR）并立即开始处理？"),
        confirmText: t("自动回退并开始"),
        cancelText: t("返回修改")
      });
      if (!fallbackOk || !ctx.alive()) return;
      draft.adv.ocrEngine = "auto";
      ocrEngineSelect.value = "auto";
      params.ocr_engine = "auto";
      renderMineruHint();
    }
    const payload = {
      pdf_path: draft.source.path,
      book_id: bookIdOf(draft.title),
      preset: preset.id,
      title: String(draft.title).trim(),
      author: String(draft.author || "").trim(),
      publisher: String(draft.publisher || "").trim(),
      stages: ["all"],
      params: params
    };

    launching = true;
    startBtn.disabled = true;
    startBtn.textContent = t("正在创建任务…");
    step3Error.hidden = true;

    try {
      const res = await createRun(payload);
      if (!ctx.alive()) return;
      const runId = res.run_id || payload.book_id;
      const jid = res && res.job_id ? String(res.job_id) : "";
      try { await ctx.loadState(true); } catch (e) { /* 刷新失败仍跳转，由进度页兜底 */ }
      if (!ctx.alive()) return;
      toast(t("任务已创建，开始处理"), "success");
      const href = "#/task/" + String(runId).split("/").map(encodeURIComponent).join("/")
        + (jid ? "?job=" + encodeURIComponent(jid) : "");
      ctx.navigate(href);
    } catch (err) {
      if (!ctx.alive()) return;
      let msg = describeError(err);
      if (err && err.status === 409) {
        msg += t("（该书籍编号对应的任务正在运行中，请更换书名，或前往任务列表打开原任务）");
      }
      toast(msg, "error", 8000);
      clear(step3Error).appendChild(errorBar(msg));
      step3Error.hidden = false;
      launching = false;
      startBtn.disabled = false;
      startBtn.textContent = t("开始处理");
    }
  }

  // ================= 步骤切换 =================
  function goStep(n) {
    if (n < 1 || n > 3) return;
    if (n > draft.maxStep) draft.maxStep = n;
    draft.step = n;
    panel1.hidden = n !== 1;
    panel2.hidden = n !== 2;
    panel3.hidden = n !== 3;
    if (n === 2) { renderPresets(); renderMineruHint(); renderMineruTierHint(); }
    if (n === 3) { renderStep3(); }
    renderStepper();
    const panel = n === 1 ? panel1 : n === 2 ? panel2 : panel3;
    if (typeof panel.focus === "function") {
      try { panel.focus({ preventScroll: true }); } catch (e) { panel.focus(); }
    }
    window.scrollTo(0, 0);
  }

  function renderStepper() {
    for (let i = 0; i < stepperItems.length; i++) {
      const no = i + 1;
      const item = stepperItems[i];
      item.classList.toggle("is-current", no === draft.step);
      item.classList.toggle("is-done", no < draft.step);
      item.classList.toggle("is-reachable", no <= draft.maxStep);
      if (no === draft.step) item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
    }
  }

  root.appendChild(panel1);
  root.appendChild(panel2);
  root.appendChild(panel3);

  if (typeof ctx.setDirtyCheck === "function") {
    ctx.setDirtyCheck(() => {
      if (draft.uploading) return t("文件正在上传中，请稍后再刷新。");
      if (draft.source || String(draft.title || "").trim() || String(draft.author || "").trim()) {
        return t("当前新建任务已有未提交草稿，刷新将丢失已填内容。");
      }
      return "";
    });
  }

  root.__cleanup = () => {
    if (typeof ctx.setDirtyCheck === "function") ctx.setDirtyCheck(null);
  };

  renderPresets();
  renderSource();
  renderStepper();

  return root;
}