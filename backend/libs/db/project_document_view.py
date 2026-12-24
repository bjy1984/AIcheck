"""项目文件视图的读库与重用（2026-12-23 审计第 4 批 P1-2）。

## 问题

首屏每个主要接口都要这份视图，每次拿着全站唯一的同步锁重查一遍：生产上读
6,435 行、丢掉 6,119 行，再逐行转换两遍，约 0.53 秒。监检首屏最后一批同时发
9 个请求，只能一个接一个等。

## 做法

先问一句「这些集合变了没有」（约 6 毫秒），没变就用上次读到的原文。

- **存原文不存对象**：每次重新解开，调用方改自己那份不会影响别人；
- **指纹在读数据之前取**：中间有别人写入，下次指纹对不上，自然重读；
- 指纹是「行数 + 行版本号之和」。行版本号（xmin）只要这一行被写过就会变大，
  所以行数不变时，任何写入都会让总和变大——包括没更新 updated_at 的手工修数，
  也包括「开始得早、提交得晚」的事务（那种写入用 max(updated_at) 会漏掉）。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

import orjson

# 一份视图几 MB；到上限就丢最久没用的
MAX_CACHED_VIEWS = 32
MAX_CACHED_BYTES = 128 * 1024 * 1024

PROJECT_STATE_KEYS = ("documents", "bindings", "knowledge_files")
RELATED_STATE_KEYS = (
    "versions",
    "bindings",
    "knowledge_files",
    "knowledge_tasks",
    "ocr_jobs",
    "ocr_parse_results",
    "ocr_pipeline_runs",
    "extracted_fields",
    "evidence_links",
    "node_evidence_links",
)
STAGE_STATE_KEY = "ocr_stage_runs"
VIEW_STATE_KEYS = frozenset({*PROJECT_STATE_KEYS, *RELATED_STATE_KEYS, STAGE_STATE_KEY})


@dataclass(frozen=True)
class ProjectDocumentRows:
    """一个项目的文件相关记录：集合名与 JSON 原文，顺序一致。"""

    collections: tuple[str, ...]
    payloads: bytes

    def decode(self) -> list[tuple[str, dict[str, Any]]]:
        """每次都解出全新的对象，不和别的请求共用。"""
        return list(zip(self.collections, orjson.loads(self.payloads), strict=True))


class ProjectDocumentViewCache:
    """按（院、项目）记住上次读到的记录。调用方持有仓库同步锁，这里不另外加锁。"""

    def __init__(self, *, max_views: int = MAX_CACHED_VIEWS, max_bytes: int = MAX_CACHED_BYTES) -> None:
        self._max_views = max_views
        self._max_bytes = max_bytes
        self._entries: OrderedDict[tuple[str, str], tuple[Any, ProjectDocumentRows]] = OrderedDict()

    def get(self, tenant_id: str, project_id: str, fingerprint: Any) -> ProjectDocumentRows | None:
        entry = self._entries.get((tenant_id, project_id))
        if entry is None or entry[0] != fingerprint:
            return None
        self._entries.move_to_end((tenant_id, project_id))
        return entry[1]

    def put(self, tenant_id: str, project_id: str, fingerprint: Any, rows: ProjectDocumentRows) -> None:
        self._entries[(tenant_id, project_id)] = (fingerprint, rows)
        self._entries.move_to_end((tenant_id, project_id))
        while self._entries and (len(self._entries) > self._max_views or self.total_bytes() > self._max_bytes):
            self._entries.popitem(last=False)

    def total_bytes(self) -> int:
        return sum(len(rows.payloads) for _, rows in self._entries.values())


def read_fingerprint(connection: Any, tenant_id: str, collections: dict[str, str]) -> tuple[int, int]:
    """视图用到的集合此刻的指纹；任何一行新增、修改、删除都会让它改变。"""
    row = connection.execute(
        """
        SELECT count(*), COALESCE(sum(xmin::text::bigint), 0)
        FROM aicheck_state
        WHERE tenant_id = %s AND collection = ANY(%s)
        """,
        (tenant_id, sorted(collections[key] for key in VIEW_STATE_KEYS)),
    ).fetchone()
    return int(row[0]), int(row[1])


def read_project_document_rows(
    connection: Any, tenant_id: str, project_id: str, collections: dict[str, str]
) -> ProjectDocumentRows:
    """读一个项目的文件、绑定、版本、OCR 与证据记录。collections 是 state 键名 → 表里的集合名。"""
    texts: dict[tuple[str, str], str] = {}
    documents = collections["documents"]
    document_ids: set[str] = set()
    version_ids: set[str] = set()
    for collection, object_id, record_id, current_version_id, text in connection.execute(
        """
        SELECT collection, object_id, payload ->> 'id', payload ->> 'currentVersionId', payload::text
        FROM aicheck_state
        WHERE tenant_id = %s
          AND collection = ANY(%s)
          AND payload ->> 'projectId' = %s
        ORDER BY collection, updated_at DESC, object_id DESC
        """,
        (tenant_id, sorted(collections[key] for key in PROJECT_STATE_KEYS), project_id),
    ).fetchall():
        texts[(str(collection), str(object_id))] = text
        if collection == documents:
            document_ids.add(str(record_id or object_id))
            if current_version_id:
                version_ids.add(str(current_version_id))

    pipeline_ids: set[str] = set()
    if document_ids or version_ids:
        # jsonb_to_record 把每行只解开一次；写成三个 payload ->> 会各解一次，
        # 生产上同样 883 行：276 毫秒对 98 毫秒。
        # 不要改成 payload @> 去走 GIN 索引：实测规划器不走，反而要 5.8 秒。
        for collection, object_id, text in connection.execute(
            """
            SELECT s.collection, s.object_id, s.payload::text
            FROM aicheck_state s
            CROSS JOIN LATERAL jsonb_to_record(s.payload)
                AS k("projectId" text, "documentId" text, "documentVersionId" text)
            WHERE s.tenant_id = %s
              AND s.collection = ANY(%s)
              AND (
                   k."projectId" = %s
                   OR k."documentId" = ANY(%s)
                   OR k."documentVersionId" = ANY(%s)
                   OR s.object_id = ANY(%s)
              )
            ORDER BY s.collection, s.object_id
            """,
            (
                tenant_id,
                sorted(collections[key] for key in RELATED_STATE_KEYS),
                project_id,
                sorted(document_ids),
                sorted(version_ids),
                sorted(document_ids | version_ids),
            ),
        ).fetchall():
            texts[(str(collection), str(object_id))] = text
        pipeline_ids = {
            str(orjson.loads(text).get("id") or object_id)
            for (collection, object_id), text in texts.items()
            if collection == collections["ocr_pipeline_runs"]
        }
    if pipeline_ids:
        for collection, object_id, text in connection.execute(
            """
            SELECT collection, object_id, payload::text
            FROM aicheck_state
            WHERE tenant_id = %s
              AND collection = %s
              AND payload ->> 'pipelineRunId' = ANY(%s)
            ORDER BY object_id
            """,
            (tenant_id, collections[STAGE_STATE_KEY], sorted(pipeline_ids)),
        ).fetchall():
            texts[(str(collection), str(object_id))] = text
    return ProjectDocumentRows(
        collections=tuple(collection for collection, _ in texts),
        payloads=("[" + ",".join(texts.values()) + "]").encode("utf-8"),
    )
