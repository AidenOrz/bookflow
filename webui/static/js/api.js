// 后端 API 封装：所有 fetch 统一走这里。
// 契约见 webui/API.md（已冻结）：字段名一律照抄，不自己发明。
// 注意：JSON 字段名保持英文原样（pending_decisions / verdict / preset），
// 只有界面上显示的文字才换成新术语（任务 / 处理进度 / 校对 / 成品 / 方案）。

import { t, bi } from "./i18n.js";

export class ApiError extends Error {
  constructor(message, status, detail, payload) {
    super(message);
    this.name = "ApiError";
    this.status = status || 0;
    this.detail = detail || "";
    this.payload = payload || null;
  }
}

const STATUS_HINT = {
  400: "参数不被接受",
  404: "对象不存在",
  // 409 现在有两个用途：作业已在跑、裁决表被并发修改。文案必须中性，
  // 具体原因由后端 payload.error 给出（humanize 优先用它）。
  409: "当前状态不允许这个操作",
  500: "后端内部异常"
};

function humanize(status, payload) {
  const err = payload && typeof payload === "object" ? payload.error : "";
  const hint = STATUS_HINT[status] ? t(STATUS_HINT[status]) : t("请求失败（HTTP {status}）", { status });
  const base = err ? String(err) : hint;
  const detail = payload && typeof payload === "object" && payload.detail ? String(payload.detail) : "";
  return detail ? base + bi("：", ": ") + detail : base;
}

async function readPayload(res) {
  const ct = res.headers.get("content-type") || "";
  if (ct.indexOf("application/json") >= 0) {
    try { return await res.json(); } catch (e) { return null; }
  }
  const txt = await res.text();
  return txt ? { error: txt.slice(0, 300) } : null;
}

export async function request(path, opts) {
  const o = opts || {};
  const init = { method: o.method || "GET", headers: {} };
  if (o.body !== undefined && o.body !== null) {
    init.headers["Content-Type"] = "application/json; charset=utf-8";
    init.body = JSON.stringify(o.body);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (e) {
    throw new ApiError(t("无法连接本地服务，请确认后端仍在运行（python bookflow.py ui）"), 0,
      String(e && e.message ? e.message : e));
  }
  if (!res.ok) {
    const payload = await readPayload(res);
    throw new ApiError(humanize(res.status, payload), res.status,
      payload && payload.detail ? String(payload.detail) : "", payload);
  }
  if (o.raw) return res;
  const payload = await readPayload(res);
  return payload === null ? {} : payload;
}

// ---- 任务与方案 ----
export function getState() {
  return request("/api/state");
}

export function getDoctor() {
  return request("/api/doctor");
}

export function getVersion() {
  return request("/api/version");
}

export function probeLocalPdf(pdfPath) {
  return request("/api/probe-local", { method: "POST", body: { pdf_path: pdfPath } });
}

export function getRunStatus(runId) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/status");
}

export function getRunFigures(runId) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/figures");
}

export function getEpubContext(runId, name, opts) {
  const o = opts || {};
  let url = "/api/runs/" + encodeURIComponent(runId) + "/epub/context?name=" + encodeURIComponent(name || "");
  if (o.before !== undefined && o.before !== null) url += "&before=" + encodeURIComponent(o.before);
  if (o.after !== undefined && o.after !== null) url += "&after=" + encodeURIComponent(o.after);
  if (o.match !== undefined && o.match !== null) url += "&match=" + encodeURIComponent(o.match);
  return request(url);
}

// 上传 PDF：用 XHR 才能拿到进度，仍是原生 API
export function uploadPdf(file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload");
    xhr.responseType = "text";
    xhr.upload.onprogress = (ev) => {
      if (onProgress && ev.lengthComputable) onProgress(ev.loaded / ev.total);
    };
    xhr.onload = () => {
      let payload = null;
      try { payload = xhr.responseText ? JSON.parse(xhr.responseText) : null; } catch (e) { payload = null; }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(payload || {});
      } else {
        reject(new ApiError(humanize(xhr.status, payload), xhr.status,
          payload && payload.detail ? payload.detail : "", payload));
      }
    };
    xhr.onerror = () => reject(new ApiError(t("上传失败：连接中断"), 0, ""));
    xhr.onabort = () => reject(new ApiError(t("上传已取消"), 0, ""));
    const fd = new FormData();
    fd.append("file", file);
    xhr.send(fd);
  });
}

export function createRun(payload) {
  return request("/api/runs", { method: "POST", body: payload });
}

export function savePreset(payload) {
  return request("/api/presets", { method: "POST", body: payload });
}

export function deletePreset(id) {
  return request("/api/presets/" + encodeURIComponent(id), { method: "DELETE" });
}

export function rerunStage(runId, stage, params) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/stages/" + encodeURIComponent(stage),
    { method: "POST", body: params || {} });
}

export function abortRun(runId) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/abort", { method: "POST" });
}

// ---- 执行流（SSE）----
export function jobStatus(jobId) {
  return request("/api/jobs/" + encodeURIComponent(jobId));
}

// 返回 EventSource 句柄；handlers: {log, stage, done, job, error, open}
export function openJobStream(jobId, handlers) {
  const h = handlers || {};
  const es = new EventSource("/api/jobs/" + encodeURIComponent(jobId) + "/stream");
  const wrap = (name) => (ev) => {
    let data = null;
    try { data = ev.data ? JSON.parse(ev.data) : null; } catch (e) { data = { line: ev.data }; }
    if (typeof h[name] === "function") h[name](data, ev);
  };
  es.addEventListener("log", wrap("log"));
  es.addEventListener("stage", wrap("stage"));
  es.addEventListener("done", wrap("done"));
  es.addEventListener("job", wrap("job"));
  es.addEventListener("open", () => { if (typeof h.open === "function") h.open(es); });
  es.onerror = () => { if (typeof h.error === "function") h.error(es); };
  return es;
}

// ---- 校对 ----
export function getDecisions(runId, only) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/decisions?only="
    + encodeURIComponent(only || "eyes"));
}

// baseRevision 是并发闸门：必须是**拉取这份清单时**拿到的 revision。
// 后端发现盘上的 revision 已经变了就返回 409 并且一个字节都不写——
// 「人打开页面后 AI 提交了一批结果、人再提交旧页面里的结果」正是它要挡的场景。
export function postDecisions(runId, updates, baseRevision, opts) {
  const o = opts || {};
  const body = { updates: updates };
  if (baseRevision !== undefined && baseRevision !== null) body.base_revision = baseRevision;
  const tok = o.leaseToken || o.lease_token;
  if (tok) body.lease_token = tok;
  if (o.actor) body.actor = o.actor;
  if (o.forceL3 || o.force_l3) body.force_l3 = true;
  return request("/api/runs/" + encodeURIComponent(runId) + "/decisions",
    { method: "POST", body: body });
}

export function relocateDecision(id, body) {
  return request("/api/runs/" + encodeURIComponent(id) + "/decisions/relocate",
    { method: "POST", body });
}

export function fetchPageLines(id, page, src) {
  const query = new URLSearchParams({ page });
  if (src) query.set("src", src);
  return request("/api/runs/" + encodeURIComponent(id) + "/page-lines?" + query);
}

export function applyPreview(runId) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/apply/preview", { method: "POST", body: {} });
}

// 真正回填：confirm 必须为 true（确认闸门，见 API.md §4）
export function applyRun(runId, thenStages, opts) {
  const o = opts || {};
  const body = { confirm: true, then: thenStages || ["layout", "md", "epub"] };
  const tok = o.leaseToken || o.lease_token;
  if (tok) body.lease_token = tok;
  return request("/api/runs/" + encodeURIComponent(runId) + "/apply",
    { method: "POST", body: body });
}

// ---- 租约与 L2 协同 ----
export function getLease(runId) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/lease");
}

export function acquireLease(runId, opts) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/lease",
    { method: "POST", body: opts || {} });
}

export function releaseLease(runId, token) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/lease",
    { method: "DELETE", body: { token: token || "" } });
}

export function getCollab(runId) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/collab");
}

export function previewRule(runId, body) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/rule/preview",
    { method: "POST", body: body || {} });
}

export function applyRule(runId, body) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/rule/apply",
    { method: "POST", body: body || {} });
}

export function batchDecisions(runId, body) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/decisions/batch",
    { method: "POST", body: body || {} });
}

// ---- 成品 ----
export function getReport(runId) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/report");
}

export function saveTocOverride(runId, body) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/toc/override", { method: "POST", body });
}

export function saveNoteBinding(runId, body) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/notes/bind", { method: "POST", body });
}

export async function getMarkdown(runId, path) {
  const p = path || "book.md";
  return request("/api/runs/" + encodeURIComponent(runId) + "/markdown?path=" + encodeURIComponent(p),
    { raw: true }).then((res) => res.text());
}

export function getManifest(runId) {
  return request("/api/runs/" + encodeURIComponent(runId) + "/manifest");
}

export function epubUrl(runId) {
  return "/api/runs/" + encodeURIComponent(runId) + "/epub";
}

export function pageUrl(runId, page, hz) {
  let url = "/api/runs/" + encodeURIComponent(runId) + "/page?page=" + encodeURIComponent(page);
  if (hz !== undefined && hz !== null) url += "&hz=" + encodeURIComponent(hz);
  return url;
}

// context = 上下各带几行（默认由后端决定，5 行）。
// 只裁一行会得到一条窄条，判形近字时反而没有参照。
export function cropUrl(runId, page, y0, height, context) {
  let url = "/api/runs/" + encodeURIComponent(runId) + "/crop?page=" + encodeURIComponent(page);
  if (y0 !== undefined && y0 !== null && y0 !== "") url += "&y0=" + encodeURIComponent(y0);
  if (height) url += "&height=" + encodeURIComponent(height);
  if (context !== undefined && context !== null && context !== "") url += "&context=" + encodeURIComponent(context);
  return url;
}

export function fileUrl(runId, path) {
  return "/api/runs/" + encodeURIComponent(runId) + "/file?path=" + encodeURIComponent(path);
}

// 把任意异常转成一句人话
export function describeError(err) {
  if (!err) return t("未知错误");
  if (err instanceof ApiError) return err.message;
  if (err.message) return String(err.message);
  return String(err);
}
