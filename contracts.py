"""contracts — 全仓跨层核心数据结构的标准库类型契约（零第三方依赖）。

只使用 Python 标准库 `typing.TypedDict` / `Literal`，为页级 JSON、裁决表、
`manifest.json` 及人工覆盖件提供单一静态结构说明，防止字段隐式漂移。
"""
from __future__ import annotations

from typing import Any, Literal, TypedDict

Verdict = Literal["A", "B", "C", "?"]
DecisionLevel = Literal["L0", "L1", "L2", "L3"]
DecisionStatus = Literal["pending", "applied", "missing", "invalid"]
StageStatus = Literal["ok", "degraded", "failed", "skipped", "running", "missing"]
TextLayerMode = Literal["verify", "only", "off"]
OcrEngineChoice = Literal["auto", "mineru", "rapidocr"]
PageBasis = Literal["file"]


class ProducerInfo(TypedDict, total=False):
    name: str
    version: str | None


class PageLine(TypedDict, total=False):
    x0: float
    y0: float
    x1: float
    y1: float
    t: str
    s: float
    region: str
    r: float
    para_start: bool
    block_idx: int


class PageRegion(TypedDict, total=False):
    x0: float
    y0: float
    x1: float
    y1: float
    cls: str
    s: float


class PageDoc(TypedDict, total=False):
    schema: str
    schema_version: int
    producer: ProducerInfo
    upstream_producer: ProducerInfo
    name: str
    w: int | float
    h: int | float
    lines: list[PageLine]
    regions: list[PageRegion]
    has_confidence: bool
    source_pdf: str


class DecisionOcc(TypedDict, total=False):
    line: int
    col: int
    ordinal: int
    total: int


class DecisionHistoryItem(TypedDict, total=False):
    verdict: Verdict
    replacement: str | None
    by: str
    at: str


class DecisionEntry(TypedDict, total=False):
    key: str
    page: str | None
    y0: float | None
    A: str
    B: str
    verdict: Verdict
    replacement: str | None
    level: DecisionLevel
    note: str
    status: DecisionStatus
    occ: DecisionOcc
    need_line_confirm: bool
    by: str
    at: str
    history: list[DecisionHistoryItem]
    conflict_locked: bool
    rebound_from: list[str]
    bound_text: str


class DecisionSource(TypedDict, total=False):
    a: str
    b: str
    queue_from: str
    a_engine: dict[str, Any]
    b_engine: dict[str, Any]
    bucket: str
    buckets: dict[str, int]
    align: str
    align_stats: dict[str, int]


class DecisionDocument(TypedDict, total=False):
    version: int
    source: DecisionSource
    match: dict[str, Any]
    revision: int
    lease: dict[str, Any]
    decisions: list[DecisionEntry]


class ManifestInput(TypedDict, total=False):
    pdf: str
    sha256: str
    title: str
    author: str
    publisher: str
    pages: int


class ManifestStageRecord(TypedDict, total=False):
    status: StageStatus
    at: str
    count: int
    out: str
    elapsed: float
    reason: str


class ManifestDoc(TypedDict, total=False):
    schema: str
    schema_version: int
    book_id: str
    input: ManifestInput
    input_history: list[dict[str, Any]]
    params: dict[str, Any]
    stages: dict[str, ManifestStageRecord]


class TocOverrideItem(TypedDict, total=False):
    ei: int
    action: Literal["bind", "rename", "keep_unmatched"]
    page: int
    y0: float
    title: str
    page_basis: PageBasis


class NoteBindingItem(TypedDict, total=False):
    key: str
    body_page: int
    body_y0: float
    after_text: str
    page_basis: PageBasis
