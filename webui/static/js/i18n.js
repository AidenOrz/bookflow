// 轻量中英双语（i18n）模块：零依赖、纯 JS，顶层不访问 DOM / localStorage（兼容 Node 单测）。
// 约定：界面源键统一使用中文原文（Gettext 风格），缺译时安全回退中文，绝不显示裸 key 或空白。
import { EN_DICT } from "./i18n/en.js";

export const LANG_KEY = "bookflow.lang.v1";
export const SUPPORTED_LANGS = ["zh-CN", "en"];

const DEFAULT_LANG = "zh-CN";

export function normalizeLang(raw) {
  const s = String(raw === undefined || raw === null ? "" : raw).trim().toLowerCase();
  if (s === "en" || s.startsWith("en-") || s.startsWith("en_")) return "en";
  return DEFAULT_LANG;
}

function safeStorage() {
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch (e) {
    return null;
  }
}

let curLang = null;

export function getLang() {
  if (curLang) return curLang;
  const s = safeStorage();
  if (s) {
    try {
      const saved = s.getItem(LANG_KEY);
      if (saved) {
        curLang = normalizeLang(saved);
        return curLang;
      }
    } catch (e) { /* 隐私模式或存储损坏时回退默认中文 */ }
  }
  curLang = DEFAULT_LANG;
  return curLang;
}

export function isEn() {
  return getLang() === "en";
}

function interpolate(tmpl, vars) {
  if (!vars || typeof vars !== "object") return tmpl;
  return String(tmpl).replace(/\{([a-zA-Z0-9_]+)\}/g, (m, k) => {
    if (!Object.prototype.hasOwnProperty.call(vars, k)) return m;
    const v = vars[k];
    return v === undefined || v === null ? "" : String(v);
  });
}

export function t(zh, vars) {
  const src = String(zh === undefined || zh === null ? "" : zh);
  const tmpl = isEn() && Object.prototype.hasOwnProperty.call(EN_DICT, src)
    ? EN_DICT[src]
    : src;
  return interpolate(tmpl, vars);
}

export function bi(zh, en) {
  return isEn() ? en : zh;
}

export function syncDocumentLang(lang) {
  const next = normalizeLang(lang || getLang());
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.lang = next;
    document.title = next === "en" ? "bookflow Workbench" : "bookflow 工作台";
  }
}

export function setLang(lang, opts) {
  const o = opts || {};
  const prev = getLang();
  const next = normalizeLang(lang);
  curLang = next;
  let persisted = false;
  const s = safeStorage();
  if (s) {
    try {
      s.setItem(LANG_KEY, next);
      persisted = true;
    } catch (e) { /* 隐私模式仅当前会话生效 */ }
  }
  syncDocumentLang(next);
  const changed = prev !== next;
  if (!o.silent && typeof window !== "undefined" && typeof CustomEvent === "function") {
    window.dispatchEvent(new CustomEvent("bookflow:lang-changed", {
      detail: { lang: next, prev: prev, changed: changed }
    }));
  }
  return { lang: next, persisted: persisted, changed: changed };
}

export function resetLang(opts) {
  return setLang(DEFAULT_LANG, opts);
}

// 用 Proxy 包装静态中文映射表，使既有导出的 STAGE_LABELS[k] / STATUS_LABELS[k] 等
// 在切换语言后动态返回当前语言，同时保持源码字面量兼容静态检查。
export function translatedMap(zhObj) {
  return new Proxy(zhObj, {
    get(target, prop, receiver) {
      if (typeof prop === "string" && Object.prototype.hasOwnProperty.call(target, prop)) {
        const val = target[prop];
        return typeof val === "string" ? t(val) : val;
      }
      return Reflect.get(target, prop, receiver);
    }
  });
}

// 仅翻译内置方案的名称与说明；用户自定义命名方案原样保留。
const BUILTIN_PRESET_EN = {
  scan: {
    name: "Scanned Book",
    description: "No usable text layer; run full OCR and list look-alike characters as candidates only"
  },
  modern: {
    name: "Digital PDF (with Text Layer)",
    description: "Cross-check extracted text layer against OCR and keep text layer as body text"
  },
  sample: {
    name: "Quick 20-Page Sample",
    description: "Render only the first 20 pages to preview layout in a few minutes"
  },
  custom: {
    name: "Custom",
    description: "Freely combine text layer, conservative fixes, layout reconstruction, and advanced options"
  }
};

export function translatePreset(preset) {
  if (!preset || !isEn()) return preset;
  const hit = BUILTIN_PRESET_EN[preset.id];
  if (!hit) return preset;
  return Object.assign({}, preset, {
    name: hit.name,
    description: hit.description
  });
}

const DOCTOR_WHY_EN = {
  PIL: "Crops / covers / comparison images",
  numpy: "Layout analysis and comparison images",
  rapidocr: "Primary OCR engine",
  rapid_layout: "Page layout region labels",
  jieba: "Chinese dictionary (or root dict.txt)",
  pypdf: "Read PDF bookmarks & metadata (falls back to TOC pages)",
  pdftoppm: "PDF → page images",
  pdftotext: "Extract embedded PDF text layer",
  pdfinfo: "Read page count / metadata",
  tesseract: "Secondary OCR engine (cross-checking)",
  winocr: "Native Windows secondary OCR engine (cross-checking)"
};

export function translateDoctorItem(item) {
  if (!item || !isEn()) return item;
  const name = item.name || "";
  let why = item.why || "";
  let fix = item.fix || "";

  if (name === "rapidocr" && String(why).indexOf("MinerU") >= 0) {
    why = "Primary OCR engine (optional while MinerU is ready)";
  } else if (name === "rapid_layout" && String(why).indexOf("MinerU") >= 0) {
    why = "Page layout region labels (optional with MinerU layout)";
  } else if (name === "mineru") {
    const m = /(\d+\s*MiB)/.exec(String(why));
    why = "MinerU standard OCR & layout (" + (m ? m[1] : "no VRAM detected") + ")";
  } else if (Object.prototype.hasOwnProperty.call(DOCTOR_WHY_EN, name)) {
    why = DOCTOR_WHY_EN[name];
  }

  if (fix) {
    if (name === "mineru" && String(fix).indexOf("未安装") >= 0) {
      fix = "Optional MinerU is not installed (RapidOCR works normally). To enable, install mineru-kit in a separate Python 3.12 venv, copy bookflow.env.example to bookflow.env, set BOOKFLOW_MINERU_KIT=<path>\\mineru-kit.exe, then click Refresh.";
    } else if (name === "mineru" && String(fix).indexOf("6000 MiB") >= 0) {
      const m = /(\d+)\s*MiB/.exec(String(fix));
      fix = m
        ? "MinerU standard requires ≥ 6000 MiB VRAM (detected " + m[1] + " MiB)"
        : "MinerU standard requires ≥ 6000 MiB VRAM (no NVIDIA GPU / nvidia-smi detected)";
    } else if (name === "winocr" && String(fix).indexOf("Windows") >= 0) {
      fix = "Install Simplified Chinese (with OCR) in Windows Settings → Language & region";
    } else if (String(fix).indexOf("装 poppler") >= 0) {
      fix = "Install poppler and add it to PATH";
    } else if (String(fix).indexOf("装 tesseract") >= 0) {
      fix = "Install tesseract and add it to PATH";
    } else if (String(fix).indexOf("pip install ") === 0) {
      fix = "pip install " + name + " (or set BOOKFLOW_PYTHON in bookflow.env)";
    }
  }

  return Object.assign({}, item, { why: why, fix: fix });
}

const DATA_MODE_ZH = {
  dev: "开发目录",
  portable: "便携目录",
  env: "环境变量",
  user: "用户目录",
  user_fallback: "用户目录（回退）"
};

const DATA_MODE_EN = {
  dev: "Dev workspace",
  portable: "Portable",
  env: "Env override",
  user: "User data",
  user_fallback: "User data (fallback)"
};

export function dataModeLabel(mode) {
  const k = String(mode || "");
  if (isEn()) return DATA_MODE_EN[k] || k || "Unknown";
  return DATA_MODE_ZH[k] || k || "未知";
}
