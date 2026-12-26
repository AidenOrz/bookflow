"""前端纯函数的回归测试：身份串与锁归属。

## 为什么前端也要有用例

校对页有两处判断错一次就静默出错，而且都在纯函数里，跑一遍就等于验完了：

1. **署名 -> 身份**。判「谁是人」是白名单（decisions._is_agent_actor：署名以
   「人:」/「human:」开头才算人，其余一律按 agent）。所以「姓名」里一旦能藏前缀，
   补完前缀方向就会反转，L3 的 conflict_locked 防线等于开了后门。
2. **锁是不是我上的**。判据必须是 token，不能是署名——署名是「谁写这条判定」，
   锁是「这批活谁领的」，同一个人可以在持锁期间改名而锁不动。

这两条都在 webui/static/js/proofread.js 里，是**不需要 DOM** 的导出函数，
所以直接用 node 跑，不引前端构建（本项目零 npm 依赖，这条不能破）。

node 不在时整类 skip：另有环境只装 Python，不能因为缺 node 就让整仓测试变红。
"""
import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import sys  # noqa: E402
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from tests._tiers import slow  # noqa: E402
PROOFREAD_JS = os.path.join(ROOT, "webui", "static", "js", "proofread.js")
DIFF_JS = os.path.join(ROOT, "webui", "static", "js", "proofread", "diff.js")
GALLERY_JS = os.path.join(ROOT, "webui", "static", "js", "output", "gallery.js")
OUTPUT_JS = os.path.join(ROOT, "webui", "static", "js", "output.js")
PROGRESS_JS = os.path.join(ROOT, "webui", "static", "js", "progress.js")

NODE = shutil.which("node")

# 一段 node 脚本：导入前端模块，对每个入参调一次函数，把「返回布尔值」的
# 那组按函数名裁出来——lease 那组是布尔，混进一个 dict 会让断言报错难读。
# 断言写在 Python 这边：错误信息用 unittest 的格式，比 node 的 assert 好读。
PROBE = r"""
import { stripRolePrefixes, cleanActorName, parseLegacyActor,
         actorStringOf, holdsLease, onlyLabel,
         resolveEvidenceView,
         normalizeGridPrefs, gridStyleOf, activeGridPresetId,
         remapGridPage } from %(mod)s;
import { engineCaption, hasCandidateB, shouldHighlightDiff, diffSegments } from %(diffMod)s;
import { padPageName } from %(galleryMod)s;
import { taskHash } from %(outputMod)s;
import { stageMetaParts, computeHeadProgress, proofreadTimelineInfo, createLogBatcher } from %(progressMod)s;
import { cssPropName } from %(uiMod)s;
import { mineruAvailabilityState, normalizeCustomPresetPayload } from %(newMod)s;
import { paramLabel, formatParamValue } from %(paramsMod)s;
import { normalizeLang, setLang, getLang, t, translatePreset, translateDoctorItem, dataModeLabel } from %(i18nMod)s;
import { STAGE_LABELS, fmt as uiFmt } from %(uiMod)s;
import { ACTIONS, groupedActions, setKey, resetKey, resetKeys, customizedKeyCount, keys as getKeys } from %(keysMod)s;
import { SETTINGS_TABS } from %(settingsMod)s;
import { pruneSubmittedLocal } from %(mod)s;

// 往返：姓名 + 类别 -> 署名串 -> 再按前缀解析回身份
function roundTrip(name, kind) {
  const prefixed = actorStringOf({ name: name, kind: kind });
  const parsed = parseLegacyActor(prefixed);
  const stored = cleanActorName(name);
  return { name: stored, kind: parsed.kind, prefixed: prefixed,
           nameClean: stripRolePrefixes(stored) === stored };
}

const out = {
  strip: %(stripJs)s.map((s) => stripRolePrefixes(s)),
  legacy: %(legacyJs)s.map((s) => parseLegacyActor(s)),
  roundtrip: %(roundTripJs)s.map((pair) => roundTrip(pair[0], pair[1])),
  lease: %(leaseJs)s.map((t) => holdsLease(t[0], t[1], t[2])),
  onlyLabels: ["eyes", "noise", "all"].map((k) => onlyLabel(k)),
  gridNorm: %(gridNormJs)s.map((x) => normalizeGridPrefs(x)),
  gridStyle: %(gridStyleJs)s.map((x) => gridStyleOf(x)),
  gridPreset: %(gridPresetJs)s.map((x) => activeGridPresetId(x)),
  gridRemap: %(gridRemapJs)s.map((t) => remapGridPage(t[0], t[1], t[2], t[3])),
  evFallback: %(evFallbackJs)s.map((t) => resolveEvidenceView(t[0], t[1])),
  engineCaps: %(engineCapJs)s.map((d) => engineCaption(d)),
  singleCand: %(singleCandJs)s.map((it) => ({ hasB: hasCandidateB(it), showDiff: shouldHighlightDiff(it) })),
  diffSegs: %(diffSegsJs)s.map((c) => ({ a: diffSegments(c.diff, "a", c.A), b: diffSegments(c.diff, "b", c.B) })),
  padPages: %(padPagesJs)s.map((p) => padPageName(p)),
  taskHashes: %(taskHashesJs)s.map((t) => taskHash(t[0], t[1])),
  stageMeta: %(stageMetaJs)s.map((c) => stageMetaParts(c.rec, c.live, c.status)),
  headProg: %(headProgJs)s.map((c) => computeHeadProgress(c.task, c.live, c.active)),
  prTimeline: %(prTimelineJs)s.map((c) => proofreadTimelineInfo(c.task, c.statusData, c.live)),
  cssProps: %(cssPropsJs)s.map((k) => cssPropName(k)),
  pruneRes: (() => {
    const m = new Map([
      ["k1", { verdict: "A", replacement: null }],
      ["k2", { verdict: "B", replacement: null }],
      ["k3", { verdict: "C", replacement: "new-text" }],
      ["k4", { verdict: "B", replacement: null }],
    ]);
    const removed = pruneSubmittedLocal(m, [
      { key: "k1", verdict: "A" },
      { key: "k2", verdict: "A" },
      { key: "k3", verdict: "C", replacement: "old-text" },
    ]);
    return { removed: removed, kept: Array.from(m.entries()) };
  })(),
  logBatch: (() => {
    const flushes = [];
    let scheduledFn = null;
    let cancelCount = 0;
    const batcher = createLogBatcher({
      maxLines: 5,
      schedule: (fn) => { scheduledFn = fn; return 42; },
      cancel: () => { cancelCount += 1; scheduledFn = null; },
      onFlush: (items, total) => flushes.push({ items: items.slice(), total: total }),
    });
    for (let i = 1; i <= 1500; i++) batcher.push("L" + i);
    const pendingBeforeFlush = batcher.pendingCount();
    const hadSchedule = typeof scheduledFn === "function";
    if (scheduledFn) scheduledFn();
    batcher.push("after-1");
    batcher.flush();
    batcher.push("drop-me");
    batcher.reset();
    return {
      flushes: flushes,
      pendingBeforeFlush: pendingBeforeFlush,
      hadSchedule: hadSchedule,
      cancelCount: cancelCount,
      pendingAfterReset: batcher.pendingCount(),
    };
  })(),
  newPresetCheck: {
    muUnknown: mineruAvailabilityState(null),
    muReady: mineruAvailabilityState({ items: [{ name: "mineru", ok: true, path: "D:/mineru.exe" }] }),
    muMissing: mineruAvailabilityState({ items: [{ name: "mineru", ok: false, fix: "请配置 MinerU" }] }),
    muLowVramStd: mineruAvailabilityState({ items: [{ name: "mineru", ok: false, path: "D:/mineru.exe", fix: "显存不足" }] }, "standard"),
    muLowVramFlash: mineruAvailabilityState({ items: [{ name: "mineru", ok: false, path: "D:/mineru.exe", fix: "显存不足" }] }, "flash"),
    muLowVramBasic: mineruAvailabilityState({ items: [{ name: "mineru", ok: false, path: "D:/mineru.exe", fix: "显存不足" }] }, "basic"),
    muLowVramAdv: mineruAvailabilityState({ items: [{ name: "mineru", ok: false, path: "D:/mineru.exe", fix: "显存不足" }] }, "advanced"),
    tierLabel: paramLabel("mineru_tier"),
    tierValues: {
      flash: formatParamValue("mineru_tier", "flash"),
      basic: formatParamValue("mineru_tier", "basic"),
      standard: formatParamValue("mineru_tier", "standard"),
      advanced: formatParamValue("mineru_tier", "advanced"),
    },
    normEmpty: normalizeCustomPresetPayload("   ", "", {}),
    normOk: normalizeCustomPresetPayload(" 我的方案 ", " 说明 ", {
      ocr_engine: "mineru", mineru_tier: "basic", mineru_ocr_mode: "auto", text_layer: "off", bad_key: 123, dpi: 300
    }),
  },
  i18nCheck: (() => {
    const norm = ["en", "en-US", "EN_GB", "", null, "fr", "zh-CN"].map((x) => normalizeLang(x));
    const zhStage = STAGE_LABELS.render;
    const zhDur = uiFmt.dur(125);
    setLang("en", { silent: true });
    const enCheck = {
      lang: getLang(),
      stageRender: STAGE_LABELS.render,
      dur: uiFmt.dur(125),
      paramLabel: paramLabel("text_layer"),
      paramVal: formatParamValue("text_layer", "verify"),
      paramPages: formatParamValue("limit_pages", 20),
      onlyAll: onlyLabel("all"),
      onlyEyes: onlyLabel("eyes"),
      tInterp: t("共 {n} 位校对者", { n: 3 }),
      tFallback: t("不存在的占位键_xyz"),
      builtinPreset: translatePreset({ id: "scan", name: "扫描本", description: "原说明" }),
      customPreset: translatePreset({ id: "custom-abc", name: "我的法文书", description: "个人配置" }),
      doctorPil: translateDoctorItem({ name: "PIL", why: "裁图 / 封面 / 对照图", fix: "pip install PIL" }),
      doctorMineru: translateDoctorItem({ name: "mineru", why: "MinerU standard 识别与版面（6144 MiB）", fix: "未安装可选引擎 MinerU..." }),
      modePortable: dataModeLabel("portable"),
      actorHuman: actorStringOf({ name: "Alex", kind: "human" }),
      actorAgent: actorStringOf({ name: "Claude", kind: "agent" }),
    };
    setLang("zh-CN", { silent: true });
    const restoredLang = getLang();
    return {
      norm: norm,
      zhStage: zhStage,
      zhDur: zhDur,
      enCheck: enCheck,
      restoredLang: restoredLang,
      tabs: SETTINGS_TABS,
    };
  })(),
  keysCheck: (() => {
    resetKeys();
    const groups = groupedActions();
    const gIds = groups.reduce((acc, g) => acc.concat(g.items.map((x) => x.id)), []);
    const allIds = ACTIONS.map((x) => x.id);
    setKey("useA", "q");
    setKey("skip", "w");
    const c2 = customizedKeyCount();
    resetKey("useA");
    const c1 = customizedKeyCount();
    const curAfter = getKeys();
    resetKeys();
    return {
      groupCount: groups.length,
      gIds: gIds,
      allIds: allIds,
      c2: c2,
      c1: c1,
      useA: curAfter.useA,
      skip: curAfter.skip,
      c0: customizedKeyCount(),
    };
  })()
};
process.stdout.write(JSON.stringify(out));
"""


def _js_url(path):
    r"""模块 URL：Windows 上 E:\... 直接进 import 会被当成协议，要转 file:///。"""
    p = path.replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    return '"file://' + p + '"'


def _mod_url():
    return _js_url(PROOFREAD_JS)


def _node_probe(spec):
    """跑一段探测脚本，返回它 JSON 化的结果。"""
    js = PROBE % spec
    r = subprocess.run([NODE, "--input-type=module", "-e", js],
                       capture_output=True, text=True, encoding="utf-8",
                       cwd=ROOT, timeout=120)
    if r.returncode != 0:
        raise AssertionError("node 跑失败：\nstdout=%s\nstderr=%s"
                             % (r.stdout, r.stderr))
    return json.loads(r.stdout)


# 三个用例类共用一次探测：node 启动要几百毫秒，没必要跑三遍。
_PROBE_CACHE = {}


def _probe():
    if "r" not in _PROBE_CACHE:
        _PROBE_CACHE["r"] = _node_probe({
            "mod": _mod_url(),
            "diffMod": _js_url(DIFF_JS),
            "galleryMod": _js_url(GALLERY_JS),
            "outputMod": _js_url(OUTPUT_JS),
            "progressMod": _js_url(PROGRESS_JS),
            "uiMod": _js_url(os.path.join(ROOT, "webui", "static", "js", "ui.js")),
            "newMod": _js_url(os.path.join(ROOT, "webui", "static", "js", "new.js")),
            "paramsMod": _js_url(os.path.join(ROOT, "webui", "static", "js", "params.js")),
            "i18nMod": _js_url(os.path.join(ROOT, "webui", "static", "js", "i18n.js")),
            "keysMod": _js_url(os.path.join(ROOT, "webui", "static", "js", "keys.js")),
            "settingsMod": _js_url(os.path.join(ROOT, "webui", "static", "js", "settings.js")),
            "cssPropsJs": json.dumps(["paddingLeft", "marginTop", "--pr-grid-img-h", "minHeight"], ensure_ascii=False),
            "stripJs": json.dumps([
                "小王", "agent:claude", "人:小王", "human:x", "人:agent:claude",
                "agent：claude", "AGENT/y", "  agent:  小王  ", "", "人:", "agent:",
            ], ensure_ascii=False),
            "legacyJs": json.dumps([
                "人:小王", "human:小王", "agent:claude", "claude", "webui", "cli", "",
            ], ensure_ascii=False),
            "roundTripJs": json.dumps([
                ["小王", "human"], ["claude", "agent"],
                ["agent:claude", "human"],
                ["人:小王", "agent"],
                ["human:x", "human"], ["校对", "human"],
            ], ensure_ascii=False),
            "leaseJs": json.dumps([
                [{"active": True, "token": "T", "owner": "人:小王"}, "T", "人:小王"],
                [{"active": True, "token": "T", "owner": "人:小王"}, "T", "人:老王"],
                [{"active": True, "token": "T", "owner": "人:小王"}, "OTHER", "人:小王"],
                [{"active": True, "token": "T", "owner": "人:小王"}, "", "人:小王"],
                [{"active": False, "token": "T", "owner": "人:小王"}, "T", "人:小王"],
                [{"active": True, "owner": "人:小王"}, "T", "人:小王"],
                [{"active": True, "owner": "人:小王"}, "T", "人:老王"],
            ], ensure_ascii=False),
            "gridNormJs": json.dumps([
                None,
                {"cols": "auto", "cardWidth": 999, "imgHeight": 10, "pageSize": 999},
                {"cols": 99, "cardWidth": 50, "imgHeight": 200, "pageSize": 60},
                {"cols": "4", "cardWidth": 300, "imgHeight": 150, "pageSize": 12},
            ], ensure_ascii=False),
            "gridStyleJs": json.dumps([
                {"cols": "auto", "cardWidth": 210, "imgHeight": 88, "pageSize": 36},
                {"cols": "auto", "cardWidth": 400, "imgHeight": 176, "pageSize": 36},
                {"cols": 4, "cardWidth": 280, "imgHeight": 168, "pageSize": 24},
            ], ensure_ascii=False),
            "gridPresetJs": json.dumps([
                {"cols": "auto", "cardWidth": 210, "imgHeight": 88, "pageSize": 36},
                {"cols": "auto", "cardWidth": 310, "imgHeight": 120, "pageSize": 36},
                {"cols": 3, "cardWidth": 280, "imgHeight": 120, "pageSize": 36},
            ], ensure_ascii=False),
            "gridRemapJs": json.dumps([
                [1, 36, 12, 100],
                [5, 24, 100, 100],
                [0, 36, 60, 0],
            ], ensure_ascii=False),
            "evFallbackJs": json.dumps([
                [{"page": "p-088.png", "y0": None}, "crop"],
                [{"page": "p-088.png", "y0": 100}, "crop"],
                [{"page": "p-001.png", "y0": 0}, "crop"],
                [{"page": "", "y0": None}, "crop"],
                [{"page": "p-088.png", "y0": None}, "page"],
            ], ensure_ascii=False),
            "engineCapJs": json.dumps([
                {"source": {"a": "ocr_mineru", "b": ""}},
                {"source": {"a": "ocr_fix", "b": "ocr_tess"}},
                {"source": {}},
            ], ensure_ascii=False),
            "singleCandJs": json.dumps([
                {"A": "目录", "B": "", "diff": [{"op": "delete", "i1": 0, "i2": 2}]},
                {"A": "它是很对的", "B": "它是对的", "diff": [{"op": "delete", "i1": 2, "i2": 3}]},
                {"A": "", "B": "新行", "diff": [{"op": "insert", "j1": 0, "j2": 2}]},
                {"A": "原文", "B": "建议", "diff": []},
            ], ensure_ascii=False),
            "diffSegsJs": json.dumps([
                {"A": "Criminal", "B": "Crimal",
                 "diff": [{"op": "delete", "a": "in", "b": "", "i1": 4, "i2": 6, "j1": 4, "j2": 4}]},
                {"A": "Crimal", "B": "Criminal",
                 "diff": [{"op": "insert", "a": "", "b": "in", "i1": 4, "i2": 4, "j1": 4, "j2": 6}]},
                {"A": "引入", "B": "引人",
                 "diff": [{"op": "replace", "a": "入", "b": "人", "i1": 1, "i2": 2, "j1": 1, "j2": 2}]},
                {"A": "甲 乙", "B": "甲乙",
                 "diff": [{"op": "delete", "a": " ", "b": "", "i1": 1, "i2": 2, "j1": 1, "j2": 1}]},
            ], ensure_ascii=False),
            "padPagesJs": json.dumps([1, 15, 120, 0, None, "abc"]),
            "taskHashesJs": json.dumps([
                ["runs/lacan", "output"],
                ["runs/book 1", ""],
            ]),
            "stageMetaJs": json.dumps([
                # 0: missing + 旧 count=0 -> 不显示 数量 0 或 0.0%
                {"rec": {"status": "missing", "count": 0}, "live": {}, "status": "missing"},
                # 1: running 无确定总数 (percent=0, total=0) + 旧 count=0 -> 不显示 数量 0 或 0.0%
                {"rec": {"status": "missing", "count": 0, "elapsed": 10},
                 "live": {"status": "running", "percent": 0, "page": 0, "total": 0}, "status": "running"},
                # 2: running 仅磁盘已产出页数无总数 -> 已产出 12 页，无 0.0%
                {"rec": {"status": "missing", "count": None},
                 "live": {"status": "running", "percent": 0, "page": 12, "total": 0}, "status": "running"},
                # 3: running 有确定进度 + ETA -> 隐藏旧 count/elapsed
                {"rec": {"status": "ok", "count": 99, "elapsed": 50},
                 "live": {"status": "running", "percent": 25.0, "page": 64, "total": 256, "eta_seconds": 90},
                 "status": "running"},
                # 4: ok 已落盘，残留 live.percent=100 -> 只展示持久化耗时与数量
                {"rec": {"status": "ok", "count": 266, "elapsed": 120.5},
                 "live": {"status": "ok", "percent": 100.0, "page": 266, "total": 266}, "status": "ok"},
                # 5: ok 过渡态（manifest 未刷新，rec.count=null）-> 用 live.page 衔接
                {"rec": {"status": "missing", "count": None},
                 "live": {"status": "ok", "percent": 100.0, "page": 266, "total": 266}, "status": "ok"},
            ], ensure_ascii=False),
            "headProgJs": json.dumps([
                # 0: 空闲态保持 task.progress
                {"task": {"stages": [{"stage": "render", "status": "ok", "can_run": True}],
                          "progress": {"done": 1, "total": 9, "percent": 11.1, "current": "textlayer"}},
                 "live": {}, "active": False},
                # 1: 执行中：render=ok, textlayer=ok, ocr=running 50% -> (2 + 0.5) / 9 = 27.8%
                {"task": {"stages": [{"stage": "render", "status": "ok", "can_run": True}],
                          "progress": {"done": 1, "total": 9, "percent": 11.1, "current": "textlayer"}},
                 "live": {"textlayer": {"status": "ok"},
                          "ocr": {"status": "running", "percent": 50.0}},
                 "active": True},
            ], ensure_ascii=False),
            "prTimelineJs": json.dumps([
                # 0: 未生成
                {"task": {"total_decisions": 0, "pending_decisions": 0},
                 "statusData": {"decisions": {"present": False}}, "live": {}},
                # 1: 待校对
                {"task": {"total_decisions": 120, "pending_decisions": 30},
                 "statusData": {"decisions": {"present": True, "total": 120, "pending": 30, "invalid": 10, "status": {}}},
                 "live": {}},
                # 2: 已校对未写回
                {"task": {},
                 "statusData": {"decisions": {"present": True, "total": 50, "pending": 0, "invalid": 2, "status": {"decided": 48}}},
                 "live": {}},
                # 3: 已写回
                {"task": {},
                 "statusData": {"decisions": {"present": True, "total": 40, "pending": 0, "invalid": 0, "status": {"applied": 40}}},
                 "live": {}},
                # 4: 无需校对（0 条差异）
                {"task": {},
                 "statusData": {"decisions": {"present": True, "total": 0, "pending": 0, "invalid": 0, "status": {}}},
                 "live": {}},
                # 5: 写回中
                {"task": {},
                 "statusData": {"decisions": {"present": True, "total": 40, "pending": 0, "invalid": 0, "status": {}}},
                 "live": {"apply": {"status": "running", "page": 10, "total": 40, "percent": 25.0}}},
            ], ensure_ascii=False),
        })
    return _PROBE_CACHE["r"]


@unittest.skipUnless(NODE, "node 不在 PATH（前端用例需要它，后端不需要）")
@unittest.skipUnless(os.path.exists(PROOFREAD_JS), "前端源码不在（只装后端的环境）")
@slow("node")
class TestActorIdentity(unittest.TestCase):
    """署名与身份：姓名不许藏前缀，迁移不许把 agent 升格成人。"""

    def test_strip_removes_every_role_prefix(self):
        """姓名里的身份前缀必须剥干净——它是权限开关，不是装饰。"""
        got = _probe()["strip"]
        self.assertEqual(got[0], "小王", "普通姓名不该被动")
        self.assertEqual(got[1], "claude", "agent: 前缀要剥掉")
        self.assertEqual(got[2], "小王", "人: 前缀要剥掉")
        self.assertEqual(got[7], "小王", "前后空白与前缀都要处理")

    def test_stacked_prefix_is_fully_stripped(self):
        """「人:agent:claude」这类叠起来的前缀要反复剥到底。"""
        got = _probe()["strip"]
        self.assertEqual(got[3], "x", "human:x 应剥成 x")
        self.assertEqual(got[4], "claude", "人:agent:claude 应剥成 claude")

    def test_prefix_variants_are_all_recognized(self):
        """冒号、斜杠、全角冒号、大小写都算前缀——后端也是这么认的。"""
        got = _probe()["strip"]
        self.assertEqual(got[5], "claude", "全角冒号 agent：claude 要剥")
        self.assertEqual(got[6], "y", "大写 + 斜杠 AGENT/y 要剥")

    def test_prefix_only_name_is_empty(self):
        """只剩一个前缀时剥完是空串——调用方据此提示「姓名不能只有前缀」。"""
        got = _probe()["strip"]
        self.assertEqual(got[9], "", "「人:」剥完必须为空")
        self.assertEqual(got[10], "", "「agent:」剥完必须为空")

    def test_legacy_bare_name_migrates_to_agent(self):
        """旧版裸名（claude/webui/cli）必须迁移成 **agent**，不能升格成人。

        后端的默认 actor 正是 cli / webui，decisions._is_agent_actor 把它们判成
        agent。迁移时判成人的话，升级后一批原本按 agent 拦下的条目会突然能改
        L3，方向与「除人以外谁都不能改 conflict_locked」正好相反。
        """
        legacy = _probe()["legacy"]
        names = ["人:小王", "human:小王", "agent:claude", "claude", "webui", "cli"]
        by_kind = {raw: p["kind"] for raw, p in zip(names, legacy[:6])}
        self.assertEqual(by_kind["人:小王"], "human")
        self.assertEqual(by_kind["human:小王"], "human")
        self.assertEqual(by_kind["agent:claude"], "agent")
        self.assertEqual(by_kind["claude"], "agent", "裸名不能升格成人")
        self.assertEqual(by_kind["webui"], "agent", "webui 是后端默认 actor，按 agent 处理")
        self.assertEqual(by_kind["cli"], "agent", "cli 是后端默认 actor，按 agent 处理")
        self.assertEqual(legacy[1]["name"], "小王", "前缀要剥掉，姓名只留人名")

    def test_empty_legacy_falls_back_to_default_profile(self):
        """从没设过身份时给一个默认人工档案，不能是空名。"""
        profile = _probe()["legacy"][6]
        self.assertTrue(profile["name"], "默认档案必须有姓名")
        self.assertIn(profile["kind"], ("human", "agent"))

    def test_identity_survives_roundtrip(self):
        """姓名 -> 署名 -> 再解析回来，**类别不能变**。

        这是本类最要紧的一条：姓名里藏 agent: 时，补前缀会把身份翻过来。
        """
        r = _probe()["roundtrip"]
        cases = [("小王", "human"), ("claude", "agent"),
                 ("agent:claude", "human"), ("人:小王", "agent"),
                 ("human:x", "human"), ("校对", "human")]
        for (name, kind), got in zip(cases, r):
            self.assertEqual(got["kind"], kind,
                             "姓名 %r / 类别 %r 往返后成了 %r"
                             % (name, kind, got["kind"]))
            self.assertEqual(got["prefixed"],
                             ("agent:" if kind == "agent" else "人:") + got["name"],
                             "署名格式必须仍是 <前缀><姓名>")
            # 存下来的姓名本身**不许再带前缀**。带上的话署名里会出现两个前缀
            # （「人:agent:claude」），读 by 字段的人分不清责任方，二次迁移时
            # 也会把内层前缀当成名字的一部分。
            self.assertTrue(got["nameClean"],
                            "存下来的姓名 %r 里还藏着身份前缀" % (got["name"],))

    def test_frontend_identity_agrees_with_backend(self):
        """前端拼出的署名，后端的判据必须得到同一个身份。

        两侧分属 JS 与 Python，不共用数据源，只能靠断言钉住。
        """
        import decisions as dec
        r = _probe()["roundtrip"]
        for got in r:
            who = got["prefixed"]
            is_agent = dec._is_agent_actor(who, None)
            self.assertEqual(is_agent, got["kind"] == "agent",
                             "署名 %r 前端认为 kind=%s，后端判 is_agent=%s"
                             % (who, got["kind"], is_agent))


@unittest.skipUnless(NODE, "node 不在 PATH（前端用例需要它，后端不需要）")
@unittest.skipUnless(os.path.exists(PROOFREAD_JS), "前端源码不在（只装后端的环境）")
@slow("node")
class TestLeaseOwnership(unittest.TestCase):
    """锁归属：判据是 token，不是署名。"""

    def test_token_match_means_mine(self):
        self.assertTrue(_probe()["lease"][0], "token 对得上就该是我持锁")

    def test_rename_while_holding_keeps_the_lock(self):
        """持锁期间改名，锁必须仍在手上。

        真机复现过的回归：旧判据拿 owner 与当前署名比，改名后立刻判成
        「别人锁着」，只能 force 抢回来，lease.took_over_from 留下自己抢自己。
        """
        self.assertTrue(_probe()["lease"][1],
                        "改了名但 token 没变，锁仍属于自己——判成别人的话，"
                        "用户会看到「接管编辑」并被迫做一次自我抢占")

    def test_other_token_is_not_mine(self):
        self.assertFalse(_probe()["lease"][2], "别人的 token 不是我的锁")

    def test_no_token_is_not_mine(self):
        self.assertFalse(_probe()["lease"][3], "本页没有 token 时不能声称持锁")

    def test_expired_lease_is_not_active(self):
        self.assertFalse(_probe()["lease"][4], "过期租约不算持有")

    def test_missing_token_field_falls_back_to_owner(self):
        """老数据没有 lease.token 字段时按署名兜底，别把人锁在外面。"""
        self.assertTrue(_probe()["lease"][5], "没有 token 字段时，署名一致算自己")
        self.assertFalse(_probe()["lease"][6], "没有 token 字段时，署名不一致算别人")


@unittest.skipUnless(NODE, "node 不在 PATH（前端用例需要它，后端不需要）")
@unittest.skipUnless(os.path.exists(PROOFREAD_JS), "前端源码不在（只装后端的环境）")
@slow("node")
class TestOnlyFilterAndEmptyRecovery(unittest.TestCase):
    """分类过滤标签与空态切换恢复三栏的防回归断言。"""

    def test_only_label_translates_noise(self):
        self.assertEqual(_probe()["onlyLabels"], ["字形差异", "标点空白", "全部"])

    def test_load_decisions_restores_panes_and_guards_race(self):
        with open(PROOFREAD_JS, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("showBodyPanes()", src)
        self.assertIn("showBodyEmpty(", src)
        self.assertIn("seq !== loadSeq", src)
        self.assertIn("const reqOnly = only", src)


@unittest.skipUnless(NODE, "node 不在 PATH（前端用例需要它，后端不需要）")
@unittest.skipUnless(os.path.exists(PROOFREAD_JS), "前端源码不在（只装后端的环境）")
@slow("node")
class TestGridSizePrefs(unittest.TestCase):
    """网格快扫大小调节：边界钳制、样式映射、预设匹配与分页保持。"""

    def test_normalize_clamps_bounds(self):
        norm = _probe()["gridNorm"]
        self.assertEqual(norm[0], {"cols": "auto", "cardWidth": 280, "imgHeight": 120, "pageSize": 36})
        self.assertEqual(norm[1], {"cols": "auto", "cardWidth": 560, "imgHeight": 72, "pageSize": 36})
        self.assertEqual(norm[2], {"cols": 6, "cardWidth": 180, "imgHeight": 200, "pageSize": 60})
        self.assertEqual(norm[3], {"cols": 4, "cardWidth": 300, "imgHeight": 150, "pageSize": 12})

    def test_grid_style_and_presets(self):
        st = _probe()["gridStyle"]
        self.assertEqual(st[0]["gridTemplateColumns"], "repeat(auto-fill, minmax(210px, 1fr))")
        self.assertEqual(st[0]["density"], "compact")
        self.assertEqual(st[1]["gridTemplateColumns"], "repeat(auto-fill, minmax(400px, 1fr))")
        self.assertEqual(st[1]["density"], "large")
        self.assertEqual(st[2]["gridTemplateColumns"], "repeat(4, minmax(0, 1fr))")
        self.assertEqual(st[2]["imgMaxHeight"], "168px")
        self.assertEqual(_probe()["gridPreset"], ["compact", "", ""])

    def test_remap_page_preserves_item_position(self):
        # 原第 1 页（第 36 条起）切到每页 12 条 -> 第 3 页
        # 原第 5 页（第 120 条起）总 100 条切到每页 100 条 -> 钳制到末页 0
        self.assertEqual(_probe()["gridRemap"], [3, 0, 0])

    def test_output_and_evidence_safety_guards(self):
        output_js = os.path.join(ROOT, "webui", "static", "js", "output.js")
        output_dir = os.path.join(ROOT, "webui", "static", "js", "output")
        evidence_js = os.path.join(ROOT, "webui", "static", "js", "proofread", "evidence.js")
        base_css = os.path.join(ROOT, "webui", "static", "css", "base.css")
        out_files = [output_js] + [
            os.path.join(output_dir, f) for f in sorted(os.listdir(output_dir)) if f.endswith(".js")
        ]
        out_sources = []
        for fp in out_files:
            with open(fp, encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("innerHTML", src, "%s 不允许使用 innerHTML" % fp)
            self.assertNotIn("Math.min(20,", src, "%s 不应写死 20 上限，应使用后端 max_window" % fp)
            out_sources.append(src)
        joined_out = "\n".join(out_sources)
        self.assertIn("getEpubContext", joined_out)
        self.assertIn("remaining_before", joined_out)
        with open(evidence_js, encoding="utf-8") as f:
            ev_src = f.read()
        self.assertIn("applyGridStyle(", ev_src)
        self.assertIn("resolveEvidenceView(", ev_src)
        self.assertIn("aria-disabled", ev_src, "禁用态需用 aria-disabled 以保障跨浏览器 title 提示显示")
        with open(base_css, encoding="utf-8") as f:
            css_src = f.read()
        import re as _re
        css_rules = _re.sub(r"/\*.*?\*/", "", css_src, flags=_re.S)
        self.assertNotIn("pointer-events: none", css_rules, "pointer-events: none 会吞掉禁用按钮的 title 与 not-allowed 光标")
        progress_js = os.path.join(ROOT, "webui", "static", "js", "progress.js")
        with open(progress_js, encoding="utf-8") as f:
            pg_src = f.read()
        self.assertIn("with_dual: true", pg_src)
        self.assertIn("仅运行第二引擎 OCR", pg_src)
        self.assertIn("仅双引擎交叉比对", pg_src)
        self.assertIn("仅汇总已有结果到清单", pg_src)

    def test_unlocated_item_falls_back_to_page_mode(self):
        got = _probe()["evFallback"]
        self.assertEqual(got[0], {"mode": "page", "fallback": True, "hasY0": False, "canCrop": False})
        self.assertEqual(got[1], {"mode": "crop", "fallback": False, "hasY0": True, "canCrop": True})
        self.assertEqual(got[2], {"mode": "crop", "fallback": False, "hasY0": True, "canCrop": True})
        self.assertEqual(got[3], {"mode": "crop", "fallback": False, "hasY0": False, "canCrop": False})
        self.assertEqual(got[4], {"mode": "page", "fallback": False, "hasY0": False, "canCrop": False})

    def test_engine_caption_single_and_dual_source(self):
        self.assertEqual(_probe()["engineCaps"], [
            "来源 ocr_mineru",
            "A 侧 ocr_fix ｜ B 侧 ocr_tess",
            "",
        ])

    def test_single_candidate_diff_guard_matrix(self):
        """单候选（空 B 或空 A）即使残留 diff 也不得高亮划线；双候选局部删字正常高亮。"""
        self.assertEqual(_probe()["singleCand"], [
            {"hasB": False, "showDiff": False},
            {"hasB": True, "showDiff": True},
            {"hasB": True, "showDiff": False},
            {"hasB": True, "showDiff": False},
        ])

    def test_diff_segments_extra_and_missing_semantics(self):
        """多出字符侧标为 extra（加粗下划线，无删除线），缺字侧内联显示淡色删除线 missing。"""
        got = _probe()["diffSegs"]
        # Criminal vs Crimal (delete 'in')
        self.assertEqual(got[0]["a"], [
            {"kind": "plain", "text": "Crim"},
            {"kind": "mark", "op": "extra", "text": "in"},
            {"kind": "plain", "text": "al"},
        ])
        self.assertEqual(got[0]["b"], [
            {"kind": "plain", "text": "Crim"},
            {"kind": "missing", "op": "delete", "text": "in"},
            {"kind": "plain", "text": "al"},
        ])
        # Crimal vs Criminal (insert 'in')
        self.assertEqual(got[1]["a"], [
            {"kind": "plain", "text": "Crim"},
            {"kind": "missing", "op": "insert", "text": "in"},
            {"kind": "plain", "text": "al"},
        ])
        self.assertEqual(got[1]["b"], [
            {"kind": "plain", "text": "Crim"},
            {"kind": "mark", "op": "extra", "text": "in"},
            {"kind": "plain", "text": "al"},
        ])
        # 引入 vs 引人 (replace)
        self.assertEqual(got[2]["a"], [
            {"kind": "plain", "text": "引"},
            {"kind": "mark", "op": "replace", "text": "入"},
        ])
        self.assertEqual(got[2]["b"], [
            {"kind": "plain", "text": "引"},
            {"kind": "mark", "op": "replace", "text": "人"},
        ])
        # 甲 乙 vs 甲乙 (纯空格 delete 不生成空白 missing 占位)
        self.assertEqual(got[3]["b"], [
            {"kind": "plain", "text": "甲"},
            {"kind": "plain", "text": "乙"},
        ])
        css_path = os.path.join(ROOT, "webui", "static", "css", "view-proofread.css")
        with open(css_path, encoding="utf-8") as f:
            css = f.read()
        self.assertNotIn("mark.d-delete", css)
        self.assertIn(".d-missing", css)
        self.assertIn("user-select: none", css)

    def test_output_submodule_pure_helpers(self):
        """校验 output/ 子模块导出的纯函数（padPageName 与 taskHash）。"""
        self.assertEqual(_probe()["padPages"], [
            "p-001.png", "p-015.png", "p-120.png", "", "", "",
        ])
        self.assertEqual(_probe()["taskHashes"], [
            "#/task/runs/lacan/output",
            "#/task/runs/book%201",
        ])

    def test_progress_stage_meta_and_head_progress(self):
        """阶段时间线不显示误导性的「数量 0 / 0.0%」，且顶部总进度随实时阶段平滑推进。"""
        probe = _probe()
        meta = probe["stageMeta"]
        self.assertEqual(meta[0], [])
        self.assertEqual(meta[1], [])
        self.assertEqual(meta[2], ["已产出 12 页"])
        self.assertEqual(meta[3], ["25.0%", "页 64/256", "剩余约 1 分 30 秒"])
        self.assertEqual(meta[4], ["耗时 2 分 01 秒", "数量 266"])
        self.assertEqual(meta[5], ["数量 266"])

        hp = probe["headProg"]
        self.assertEqual(hp[0]["done"], 1)
        self.assertEqual(hp[0]["percent"], 11.1)
        self.assertEqual(hp[1]["done"], 2)
        self.assertEqual(hp[1]["percent"], 27.8)

    def test_proofread_timeline_info_all_states_always_enterable(self):
        """校对步骤纳入时间线：覆盖 6 种状态，且校对完毕/写回后仍可「再次查看」。"""
        rows = _probe()["prTimeline"]
        self.assertEqual(rows[0]["status"], "missing")
        self.assertEqual(rows[0]["statusLabel"], "未生成")
        self.assertEqual(rows[0]["actionLabel"], "进入")
        self.assertTrue(rows[0]["canEnter"])

        self.assertEqual(rows[1]["status"], "degraded")
        self.assertEqual(rows[1]["statusLabel"], "待校对")
        self.assertEqual(rows[1]["metaParts"], ["待校对 30 条", "已处理 80/110"])
        self.assertEqual(rows[1]["actionLabel"], "去校对")
        self.assertTrue(rows[1]["primary"])
        self.assertTrue(rows[1]["canEnter"])

        self.assertEqual(rows[2]["status"], "ok")
        self.assertEqual(rows[2]["statusLabel"], "已校对")
        self.assertEqual(rows[2]["metaParts"], ["已校对 48 条", "共 48 条"])
        self.assertEqual(rows[2]["actionLabel"], "再次查看")
        self.assertTrue(rows[2]["canEnter"])

        self.assertEqual(rows[3]["status"], "ok")
        self.assertEqual(rows[3]["statusLabel"], "已写回")
        self.assertEqual(rows[3]["metaParts"], ["已写回 40 条", "共 40 条"])
        self.assertEqual(rows[3]["actionLabel"], "再次查看")
        self.assertTrue(rows[3]["canEnter"])

        self.assertEqual(rows[4]["status"], "ok")
        self.assertEqual(rows[4]["statusLabel"], "无需校对")
        self.assertEqual(rows[4]["actionLabel"], "再次查看")
        self.assertTrue(rows[4]["canEnter"])

        self.assertEqual(rows[5]["status"], "running")
        self.assertEqual(rows[5]["statusLabel"], "写回中")
        self.assertEqual(rows[5]["metaParts"], ["25.0%", "页 10/40"])
        self.assertEqual(rows[5]["actionLabel"], "再次查看")
        self.assertTrue(rows[5]["canEnter"])

    def test_apply_modal_closes_and_route_clears_modals(self):
        """确认写回弹窗不再 return false 阻止关闭，且路由切换统一清理残留弹窗。"""
        with open(os.path.join(ROOT, "webui", "static", "js", "proofread", "modals.js"), encoding="utf-8") as f:
            modals_src = f.read()
        with open(os.path.join(ROOT, "webui", "static", "js", "ui.js"), encoding="utf-8") as f:
            ui_src = f.read()
        with open(os.path.join(ROOT, "webui", "static", "js", "main.js"), encoding="utf-8") as f:
            main_src = f.read()
        idx = modals_src.index("export function showPreviewModal")
        preview_block = modals_src[idx:]
        self.assertNotIn("return false", preview_block)
        self.assertIn("export function closeAllModals()", ui_src)
        self.assertIn("closeAllModals();", main_src)

    def test_css_prop_name_converts_camel_case(self):
        """ui.js style.setProperty 必须把 camelCase 转成 kebab-case，自定义属性原样保留。"""
        self.assertEqual(_probe()["cssProps"], ["padding-left", "margin-top", "--pr-grid-img-h", "min-height"])

    def test_prune_submitted_local_preserves_inflight_edits(self):
        """2×2 矩阵：仅删除与本次提交完全一致的条目，保留改判/文本变更/在途新选。"""
        got = _probe()["pruneRes"]
        self.assertEqual(got["removed"], 1)
        kept = dict(got["kept"])
        self.assertNotIn("k1", kept, "已提交且值未变的 k1 应清除")
        self.assertEqual(kept["k2"]["verdict"], "B", "提交期间反悔改判的 k2 必须保留")
        self.assertEqual(kept["k3"]["replacement"], "new-text", "提交期间 C 替换文本变更的 k3 必须保留")
        self.assertEqual(kept["k4"]["verdict"], "B", "提交期间新选的 k4 必须保留")

    def test_log_batcher_coalesces_storm_and_404_closes_stream(self):
        """P2 #14: 1500 行高频日志合并为单次 flush，保留尾部并累计总行数；404 分支必调 closeStreamSafely。"""
        got = _probe()["logBatch"]
        self.assertTrue(got["hadSchedule"])
        self.assertEqual(got["pendingBeforeFlush"], 5)
        self.assertEqual(got["flushes"][0], {
            "items": ["L1496", "L1497", "L1498", "L1499", "L1500"],
            "total": 1500,
        })
        self.assertEqual(got["flushes"][1], {"items": ["after-1"], "total": 1501})
        self.assertEqual(got["cancelCount"], 2)
        self.assertEqual(got["pendingAfterReset"], 0)
        with open(PROGRESS_JS, encoding="utf-8") as f:
            pg_src = f.read()
        catch_idx = pg_src.index("连执行记录都查不到（404）")
        self.assertIn("closeStreamSafely();", pg_src[catch_idx:catch_idx + 260])

    def test_new_task_mineru_default_and_custom_preset_helpers(self):
        """验证 MinerU 状态判定、自定义方案归一化及去掉「术语页视觉 OCR（推荐）」文案。"""
        got = _probe()["newPresetCheck"]
        self.assertEqual(got["muUnknown"]["status"], "unknown")
        self.assertEqual(got["muReady"], {"status": "ready", "ok": True, "path": "D:/mineru.exe", "hint": ""})
        self.assertEqual(got["muMissing"]["status"], "missing")
        self.assertFalse(got["muMissing"]["ok"])
        self.assertEqual(got["muLowVramStd"]["status"], "missing")
        self.assertEqual(got["muLowVramAdv"]["status"], "missing")
        self.assertEqual(got["muLowVramFlash"]["status"], "ready")
        self.assertEqual(got["muLowVramBasic"]["status"], "ready")
        self.assertEqual(got["tierLabel"], "MinerU 档位")
        self.assertIn("推荐", got["tierValues"]["standard"])
        self.assertIn("ONNX", got["tierValues"]["flash"])
        self.assertIn("ONNX", got["tierValues"]["basic"])
        self.assertIn("丢目录块", got["tierValues"]["advanced"])
        self.assertFalse(got["normEmpty"]["ok"])
        self.assertTrue(got["normOk"]["ok"])
        self.assertEqual(got["normOk"]["payload"]["name"], "我的方案")
        self.assertNotIn("bad_key", got["normOk"]["payload"]["params"])
        self.assertEqual(got["normOk"]["payload"]["params"]["ocr_engine"], "mineru")
        self.assertEqual(got["normOk"]["payload"]["params"]["mineru_tier"], "basic")
        self.assertEqual(got["normOk"]["payload"]["params"]["mineru_ocr_mode"], "auto")

        for rel in ("new.js", "params.js"):
            with open(os.path.join(ROOT, "webui", "static", "js", rel), encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("术语页视觉 OCR（推荐）", src, f"{rel} 不应再将术语页视觉 OCR 标为推荐")
        with open(os.path.join(ROOT, "webui", "static", "js", "new.js"), encoding="utf-8") as f:
            new_src = f.read()
        self.assertIn('ocrEngine: "auto"', new_src)
        self.assertIn('out.ocr_engine = draft.adv.ocrEngine || "auto"', new_src)
        self.assertLess(new_src.index('["auto",'), new_src.index('["mineru",'))
        self.assertIn('mineruTier: "standard"', new_src)
        self.assertIn('mineruOcrMode: "auto"', new_src)

    def test_i18n_runtime_and_protocol_invariants(self):
        """校验双语切换、缺失键回退、内置/自定义方案区分、以及英文模式下署名底层前缀不变量。"""
        got = _probe()["i18nCheck"]
        self.assertEqual(got["norm"], ["en", "en", "en", "zh-CN", "zh-CN", "zh-CN", "zh-CN"])
        self.assertEqual(got["zhStage"], "渲染")
        self.assertEqual(got["zhDur"], "2 分 05 秒")
        self.assertEqual(got["restoredLang"], "zh-CN")
        self.assertEqual(got["tabs"], ["general", "shortcuts", "proofread", "about"])

        en = got["enCheck"]
        self.assertEqual(en["lang"], "en")
        self.assertEqual(en["stageRender"], "Render")
        self.assertEqual(en["dur"], "2m 05s")
        self.assertEqual(en["paramLabel"], "Text Layer Mode")
        self.assertEqual(en["paramVal"], "Verify with text layer")
        self.assertEqual(en["paramPages"], "20 pages")
        self.assertEqual(en["onlyAll"], "All")
        self.assertEqual(en["onlyEyes"], "Glyph Diffs")
        self.assertEqual(en["tInterp"], "3 reviewers")
        self.assertEqual(en["tFallback"], "不存在的占位键_xyz")
        self.assertEqual(en["builtinPreset"]["name"], "Scanned Book")
        self.assertEqual(en["customPreset"]["name"], "我的法文书")
        self.assertEqual(en["customPreset"]["description"], "个人配置")
        self.assertEqual(en["doctorPil"]["why"], "Crops / covers / comparison images")
        self.assertIn("6144 MiB", en["doctorMineru"]["why"])
        self.assertEqual(en["modePortable"], "Portable")
        # 协议不变量：英文模式下落盘署名必须保留 人: / agent: 前缀
        self.assertEqual(en["actorHuman"], "人:Alex")
        self.assertEqual(en["actorAgent"], "agent:Claude")

    def test_settings_key_groups_and_single_reset(self):
        """校验快捷键分组完整无遗漏，且单键恢复不影响其余自定义绑定。"""
        got = _probe()["keysCheck"]
        self.assertEqual(got["groupCount"], 3)
        self.assertEqual(sorted(got["gIds"]), sorted(got["allIds"]))
        self.assertEqual(len(got["gIds"]), len(set(got["gIds"])))
        self.assertEqual(got["c2"], 2)
        self.assertEqual(got["c1"], 1)
        self.assertEqual(got["useA"], "a")
        self.assertEqual(got["skip"], "w")
        self.assertEqual(got["c0"], 0)

    def test_i18n_en_dict_completeness(self):
        """静态扫描 webui/static/js 全部 t() 与字典源键，断言零缺失、零死键、零空译文、占位符一致。"""
        import re
        js_root = os.path.join(ROOT, "webui", "static", "js")
        raw = subprocess.check_output(
            [NODE, "--input-type=module", "-e",
             "import { EN_DICT } from './webui/static/js/i18n/en.js'; console.log(JSON.stringify(EN_DICT));"],
            cwd=ROOT, text=True, encoding="utf-8", timeout=30
        )
        en_dict = json.loads(raw)

        t_call_re = re.compile(r'\bt\(\s*"((?:\\.|[^"\\])*)"|\bt\(\s*\'((?:\\.|[^\'\\])*)\'')
        cjk_lit_re = re.compile(r'"((?:\\.|[^"\\])*[\u4e00-\u9fff](?:\\.|[^"\\])*)"')
        ph_re = re.compile(r'\{([a-zA-Z0-9_]+)\}')

        def unesc(s):
            return s.replace('\\"', '"').replace("\\'", "'").replace('\\\\', '\\').replace('\\n', '\n')

        used = set()

        def collect_obj(src, marker):
            idx = src.find(marker)
            if idx < 0:
                return
            brace = src.find('{', idx)
            if brace < 0:
                return
            depth = 0
            end = brace
            for i in range(brace, len(src)):
                if src[i] == '{':
                    depth += 1
                elif src[i] == '}':
                    depth -= 1
                    if depth == 0:
                        end = i + 1
                        break
            for m in cjk_lit_re.finditer(src[brace:end]):
                used.add(unesc(m.group(1)))

        for dp, _dn, fn in os.walk(js_root):
            for name in sorted(fn):
                if not name.endswith(".js"):
                    continue
                fp = os.path.join(dp, name)
                rel = os.path.relpath(fp, js_root).replace("\\", "/")
                if rel in ("i18n.js", "i18n/en.js"):
                    continue
                with open(fp, encoding="utf-8") as f:
                    src = f.read()
                for m in t_call_re.finditer(src):
                    used.add(unesc(m.group(1) if m.group(1) is not None else m.group(2)))
                for marker in (
                    "const STATUS_HINT =", "const RESERVED =", "const VALUE_LABELS =",
                    "const PARAM_DESC =", "const TAB_DEFS =", "const NAV =", "const VIEWS =",
                    "const KEY_GROUPS =", "const ACTIONS =", "const GRID_SIZE_PRESETS =",
                    "const QA_LEVEL =", "const EXTRA_STAGE_LABELS =", "const ONLY_LABELS =",
                    "const VERDICT_LABEL =", "const STAGE_LABELS =", "const STAGE_HINTS =",
                    "const STATUS_LABELS =", "const PARAM_LABELS =", "const QA_KIND_LABELS =",
                    "const FIG_KIND_LABELS =", "const NOTE_REASONS =",
                ):
                    collect_obj(src, marker)
                for arr_marker in ("const STEP_TITLES =", "const STAGE_ALL_TEXT =", "const jobLabelMap ="):
                    idx = src.find(arr_marker)
                    if idx >= 0:
                        line = src[idx:src.find(";", idx) + 1]
                        for m in cjk_lit_re.finditer(line):
                            used.add(unesc(m.group(1)))
                for m in re.finditer(r'\[\s*"[a-z0-9_]+"\s*,\s*"([^"]*[\u4e00-\u9fff][^"]*)"\s*\]', src):
                    used.add(unesc(m.group(1)))
                for arr_marker in ("export const KEY_GROUPS =", "export const ACTIONS =",
                                   "export const GRID_SIZE_PRESETS =", "const TAB_DEFS =", "const NAV ="):
                    idx = src.find(arr_marker)
                    if idx >= 0:
                        end_br = src.find("];", idx)
                        if end_br > idx:
                            for m in cjk_lit_re.finditer(src[idx:end_br]):
                                used.add(unesc(m.group(1)))

        missing = sorted(k for k in used if k not in en_dict)
        unused = sorted(k for k in en_dict if k not in used)
        empty_en = sorted(k for k, v in en_dict.items() if not isinstance(v, str) or not v.strip())
        ph_mismatch = [
            (k, sorted(ph_re.findall(k)), sorted(ph_re.findall(v)))
            for k, v in en_dict.items()
            if set(ph_re.findall(k)) != set(ph_re.findall(v))
        ]
        self.assertEqual(missing, [], f"en.js 缺少翻译键：{missing}")
        self.assertEqual(unused, [], f"en.js 存在未使用死键：{unused}")
        self.assertEqual(empty_en, [], f"en.js 存在空译文：{empty_en}")
        self.assertEqual(ph_mismatch, [], f"en.js 占位符不一致：{ph_mismatch}")


if __name__ == "__main__":
    unittest.main()
