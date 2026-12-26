// 任务参数（dpi / device / text_layer …）的**显示名**与**取值翻译**。
//
// 为什么单独一个模块：同一份参数会在三个地方显示——新建任务的第二步（方案卡片）、
// 第三步（确认表）、成品页的执行记录（manifest）。原来 new.js 与 output.js 各写了
// 一份键名表，而且两份都只翻键不翻值，于是界面上一直同时躺着中文键和英文值：
//
//     文字层策略：off        跳过版面还原：关闭        OCR 设备：auto
//
// 键翻了、值没翻，读的人反而更糊涂（「文字层策略 off」到底是不用还是用了？）。
// 现在键与值都在这里，两处引用同一份，不会再分叉。
//
// **不认识的值原样显示**，不要兜成空白：后端加了新参数而前端没跟上时，
// 看见 `foo` 比看见「（未知）」更容易定位。

import { t, bi, translatedMap } from "./i18n.js";

export const PARAM_LABELS = translatedMap({
  ocr_engine: "OCR 引擎",
  mineru_tier: "MinerU 档位",
  mineru_ocr_mode: "MinerU 识别模式",
  md_src: "正文来源",
  dpi: "渲染 DPI",
  device: "OCR 设备",
  model: "OCR 模型",
  limit_pages: "只渲染前 N 页",
  text_layer: "文字层策略",
  conservative_fix: "保守修改",
  clean_typography: "无损排版清洗",
  no_layout: "跳过版面还原",
  procs: "并行进程数",
  toc_depth: "目录层级",
  force: "强制重跑"
});

// 只翻**枚举型**取值。数字与自由文本走下面的 formatParamValue。
const VALUE_LABELS = {
  ocr_engine: {
    auto: "自动选择",
    mineru: "MinerU（高精识别+版面）",
    rapidocr: "RapidOCR（内置引擎）"
  },
  mineru_tier: {
    standard: "standard（推荐 · 1.2B VLM，帕累托最优）",
    flash: "flash（纯 ONNX 极速，省显存）",
    basic: "basic（纯 ONNX + 公式/表格）",
    advanced: "advanced（两阶段 VLM，慢且丢目录块）"
  },
  mineru_ocr_mode: {
    auto: "自动（MinerU 默认）",
    ocr: "全本视觉 OCR",
    terms: "术语页视觉 OCR"
  },
  text_layer: {
    off: "完全不用文字层",
    verify: "优先用文字层核对",
    only: "仅用文字层（不跑 OCR）"
  },
  device: {
    auto: "自动选择",
    cpu: "CPU",
    dml: "DirectML（显卡）",
    cuda: "CUDA"
  },
  model: {
    small: "快速（推荐）",
    medium: "更准一档",
    server: "最准但最慢"
  },
  // 正文来源不是「开启/关闭」开关，而是选用了哪条产物路径；
  // 若不翻成中文，与旁边已翻译的布尔项并排时「正文来源：ocr_layout」会显得突兀。
  md_src: {
    ocr_layout: "版面还原后的 OCR",
    ocr_fix: "修复后的 OCR",
    ocr_merged: "合并后的 OCR",
    ocr_mineru: "MinerU 识别结果",
    ocr_text: "PDF 自带文字层"
  }
};

// 参数在确认表格里的固定顺序：先界面可改的，再方案自带的。
export const PARAM_ORDER = ["ocr_engine", "mineru_tier", "mineru_ocr_mode", "dpi", "device", "model", "limit_pages",
                            "text_layer", "clean_typography", "conservative_fix", "no_layout",
                            "procs", "toc_depth", "force"];

export function paramLabel(key) {
  return PARAM_LABELS[key] || key;
}

// 一个参数值 -> 给人看的一句话。
export function formatParamValue(key, value) {
  if (value === null || value === undefined || value === "") return t("（未设置）");
  if (typeof value === "boolean") return value ? bi("开启", "On") : bi("关闭", "Off");
  if (key === "limit_pages") return t("{n} 页", { n: value });
  const map = VALUE_LABELS[key];
  if (map) {
    const hit = map[String(value)];
    if (hit) return t(hit);
  }
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}