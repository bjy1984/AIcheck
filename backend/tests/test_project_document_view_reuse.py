"""项目文件视图：数据没变就重用，变了一定重读（2026-12-23 审计第 4 批 P1-2）。

首屏每个主要接口都要这份视图，原来每次都拿着全站的同步锁重查一遍（约 0.53 秒），
监检首屏同时发 9 个请求，只能排队。重用能省时间，但前提是**绝不能给旧数据**：
OCR 与索引由 worker 进程写库，用户盯着的正是它们的进度。
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest

from libs.db.project_document_view import ProjectDocumentRows, ProjectDocumentViewCache
from libs.db.repository import InMemoryRepository
from libs.security.tenant import current_tenant_id, reset_request_tenant_id, set_request_tenant_id
from scripts.migrate_backend import apply_migrations

PROJECT_ID = "P-VIEW-REUSE"


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _FakeConnection:
    """只认视图用到的四种查询；fingerprint 由测试控制。"""

    def __init__(self) -> None:
        self.fingerprint = (1, 100)
        self.file_name = "a.pdf"
        self.reads = 0

    def execute(self, sql: str, params: tuple[Any, ...]) -> _Result:
        if "xmin" in sql:
            return _Result([self.fingerprint])
        if "currentVersionId" in sql:
            self.reads += 1
            payload = {"id": "DOC-1", "projectId": params[2], "currentVersionId": "V-1", "fileName": self.file_name}
            return _Result([("documents", "DOC-1", "DOC-1", "V-1", json.dumps(payload))])
        if "jsonb_to_record" in sql:
            run = {"id": "RUN-1", "documentVersionId": "V-1", "pages": [{"n": 1}]}
            return _Result([("ocr_pipeline_runs", "RUN-1", json.dumps(run))])
        assert "pipelineRunId" in sql
        assert params[2] == ["RUN-1"]
        return _Result([("ocr_stage_runs", "ST-1", json.dumps({"id": "ST-1", "pipelineRunId": "RUN-1"}))])

    def commit(self) -> None:
        return


@pytest.fixture
def fake(monkeypatch) -> tuple[InMemoryRepository, _FakeConnection]:
    repository = InMemoryRepository(seed=False)
    connection = _FakeConnection()
    repository.sync_postgres = connection
    monkeypatch.setattr(repository, "configure_sync_postgres", lambda *_a, **_k: None)
    monkeypatch.setattr(repository, "ensure_postgres_schema", lambda: None)
    return repository, connection


def test_unchanged_data_is_read_only_once(fake) -> None:
    repository, connection = fake
    views = [repository.project_document_read_view(PROJECT_ID) for _ in range(9)]
    assert connection.reads == 1, f"数据没变却读了 {connection.reads} 次库"
    assert [view.state["documents"][0]["fileName"] for view in views] == ["a.pdf"] * 9
    assert views[0].state["ocr_pipeline_runs"][0]["id"] == "RUN-1"
    assert views[0].state["ocr_stage_runs"][0]["id"] == "ST-1"


def test_any_change_forces_a_fresh_read(fake) -> None:
    repository, connection = fake
    repository.project_document_read_view(PROJECT_ID)
    connection.file_name, connection.fingerprint = "b.pdf", (1, 101)
    assert repository.project_document_read_view(PROJECT_ID).state["documents"][0]["fileName"] == "b.pdf"
    connection.file_name, connection.fingerprint = "c.pdf", (2, 101)
    assert repository.project_document_read_view(PROJECT_ID).state["documents"][0]["fileName"] == "c.pdf"


def test_changing_one_view_does_not_leak_into_the_next(fake) -> None:
    """接口会往记录上挂显示用的字段；重用不能让这些改动跑到别人的回应里。"""
    repository, _ = fake
    first = repository.project_document_read_view(PROJECT_ID)
    first.state["documents"][0]["fileName"] = "被改过"
    first.state["ocr_pipeline_runs"][0]["pages"].append({"n": 99})
    second = repository.project_document_read_view(PROJECT_ID)
    assert second.state["documents"][0]["fileName"] == "a.pdf"
    assert second.state["ocr_pipeline_runs"][0]["pages"] == [{"n": 1}]


def test_projects_and_tenants_do_not_share_a_view(fake) -> None:
    repository, connection = fake
    repository.project_document_read_view(PROJECT_ID)
    other = repository.project_document_read_view("P-OTHER")
    assert other.state["documents"][0]["projectId"] == "P-OTHER"
    token = set_request_tenant_id("TENANT-OTHER-INSTITUTE")
    try:
        repository.project_document_read_view(PROJECT_ID)
    finally:
        reset_request_tenant_id(token)
    assert connection.reads == 3, "别的项目、别的院必须各读各的"


def test_cache_stays_within_its_limits() -> None:
    cache = ProjectDocumentViewCache(max_views=3, max_bytes=100)
    rows = ProjectDocumentRows(collections=(), payloads=b"x" * 30)
    for index in range(5):
        cache.put("T", f"P-{index}", 1, rows)
    assert cache.get("T", "P-1", 1) is None
    assert cache.get("T", "P-4", 1) is rows
    cache.put("T", "P-BIG", 1, ProjectDocumentRows(collections=(), payloads=b"x" * 500))
    assert cache.total_bytes() <= 100, "单份就超过上限的不留"


@pytest.mark.skipif(
    not os.getenv("AICHECK_TEST_POSTGRES_URL"),
    reason="AICHECK_TEST_POSTGRES_URL is required for PostgreSQL read-view tests",
)
def test_real_database_changes_are_always_seen(isolated_postgres_url: str) -> None:
    import psycopg
    from psycopg.types.json import Jsonb

    apply_migrations(isolated_postgres_url)
    tenant_id = current_tenant_id()
    insert = "INSERT INTO aicheck_state (tenant_id, collection, object_id, payload) VALUES (%s, %s, %s, %s)"

    def document(number: int) -> dict[str, Any]:
        return {"id": f"DOC-{number}", "projectId": PROJECT_ID, "currentVersionId": f"V-{number}", "fileName": "a.pdf"}

    rename = """
        UPDATE aicheck_state SET payload = jsonb_set(payload, '{fileName}', to_jsonb(%s::text))
        WHERE tenant_id = %s AND object_id = %s
    """
    repository = InMemoryRepository(seed=False)
    repository.configure_sync_postgres(isolated_postgres_url)

    def names() -> dict[str, str]:
        state = repository.project_document_read_view(PROJECT_ID).state
        return {item["id"]: item["fileName"] for item in state["documents"]}

    with (
        psycopg.connect(isolated_postgres_url, autocommit=True) as writer,
        psycopg.connect(isolated_postgres_url) as slow_writer,
    ):
        for number in (1, 2):
            writer.execute(insert, (tenant_id, "documents", f"DOC-{number}", Jsonb(document(number))))
        # 三种关联方式各一条：项目编号、文件编号、版本编号；再加一条不相干的
        writer.execute(insert, (tenant_id, "ocr_jobs", "JOB-1", Jsonb({"id": "JOB-1", "documentId": "DOC-1"})))
        writer.execute(
            insert, (tenant_id, "ocr_parse_results", "PR-1", Jsonb({"id": "PR-1", "documentVersionId": "V-1"}))
        )
        writer.execute(insert, (tenant_id, "ocr_jobs", "JOB-X", Jsonb({"id": "JOB-X", "documentId": "DOC-X"})))
        assert names() == {"DOC-1": "a.pdf", "DOC-2": "a.pdf"}
        state = repository.project_document_read_view(PROJECT_ID).state
        assert [item["id"] for item in state["ocr_jobs"]] == ["JOB-1"]
        assert [item["id"] for item in state["ocr_parse_results"]] == ["PR-1"]

        # 开始得早、提交得晚的写入：updated_at 比别人旧，按「最新更新时间」判断会漏掉
        slow_writer.execute(rename, ("晚提交.pdf", tenant_id, "DOC-1"))
        writer.execute(rename, ("手工改.pdf", tenant_id, "DOC-2"))  # 没更新 updated_at 的手工修数
        assert names() == {"DOC-1": "a.pdf", "DOC-2": "手工改.pdf"}
        slow_writer.commit()
        assert names() == {"DOC-1": "晚提交.pdf", "DOC-2": "手工改.pdf"}

        writer.execute("DELETE FROM aicheck_state WHERE tenant_id = %s AND object_id = 'DOC-2'", (tenant_id,))
        assert names() == {"DOC-1": "晚提交.pdf"}
