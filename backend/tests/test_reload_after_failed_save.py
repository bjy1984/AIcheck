"""一次保存失败之后，下一个请求必须重新读回整库，不能停在演示数据上。

保存失败时 `restore_failed_request_state` 会丢掉内存、换成初始状态（生产开着演示数据，
也就是演示工程），等下一个请求整库重载。2026-12-23 查明有两条路会漏掉这次重载：

1. 重载只写在登录分支里，不要求登录的请求走不到（CI 里
   test_review_handoff_http_postgres 时好时坏就是这条）；
2. 登录之前的增量刷新只补几个变过的集合，却把整个院记成「已加载」，后面的整库重载
   于是被跳过——真实工程和账号都不见了，而且一直不会自己恢复。
"""

from __future__ import annotations

import copy
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from apps.api.main import app, refresh_state_if_stale
from libs.db.repository import STATE_COLLECTIONS, repo
from libs.security.auth import issue_token

TENANT = "TENANT-DEFAULT"
STARTED_AT = datetime(2026, 12, 23, 8, tzinfo=UTC)
REAL_USER = {
    "id": "U-REAL", "username": "real-user", "displayName": "真实账号", "role": "admin",
    "status": "启用", "authVersion": 0, "mustChangePassword": False, "tenantId": TENANT,
}


class _Rows(list):
    rowcount = 0

    def fetchall(self):
        return list(self)

    def fetchone(self):
        return self[0] if self else None


class StoredRows:
    """只认加载与刷新用到的查询；行放在字典里，按集合真的过滤。"""

    closed = broken = False

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[dict, datetime]] = {}
        self.full_loads = 0

    def put(self, state_key: str, payload: dict, at: datetime) -> None:
        self.rows[(STATE_COLLECTIONS[state_key], payload["id"])] = (payload, at)

    def execute(self, sql, params=()):
        query = " ".join(str(sql).split())
        if query.startswith(("SELECT max(updated_at) FROM aicheck_state", "SELECT LEAST(")):
            return _Rows([(max(at for _, at in self.rows.values()),)])
        if "GROUP BY collection" in query and "max(updated_at)" in query:
            newest: dict[str, datetime] = {}
            for (collection, _), (_, at) in self.rows.items():
                newest[collection] = max(at, newest.get(collection, at))
            return _Rows(newest.items())
        if query.startswith("SELECT collection, object_id, payload, updated_at FROM aicheck_state"):
            wanted = params[0] if "= ANY(" in query else None
            self.full_loads += wanted is None
            return _Rows(
                (collection, object_id, copy.deepcopy(payload), at)
                for (collection, object_id), (payload, at) in sorted(self.rows.items())
                if wanted is None or collection in wanted
            )
        return _Rows()

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...

    def transaction(self):
        return nullcontext()


@pytest.fixture
def stored(monkeypatch):
    monkeypatch.setenv("AICHECK_ENABLE_DEMO_DATA", "true")
    database = StoredRows()
    database.put("projects", {"id": "P-REAL", "name": "真实工程", "tenantId": TENANT}, STARTED_AT)
    database.put("users", REAL_USER, STARTED_AT)
    database.put("audit_logs", {"id": "AUD-001", "action": "库里的内容和演示数据不同", "tenantId": TENANT}, STARTED_AT)
    monkeypatch.setattr(repo, "configure_sync_postgres", lambda dsn=None: None)
    monkeypatch.setattr(repo, "ensure_postgres_schema", lambda: None)
    monkeypatch.setattr(repo, "flush_to_sync_postgres", lambda *args, **kwargs: None)
    repo.reset()
    repo._state_probe.reset()
    repo.sync_postgres, repo.postgres_dsn, repo.postgres_enabled = database, "postgresql://fake", True
    repo.load_from_sync_postgres(tenant_id=TENANT)
    assert project_ids() == ["P-REAL"]
    yield database
    repo.sync_postgres, repo.postgres_dsn, repo.postgres_enabled = None, None, False
    repo._state_probe.reset()
    repo.reset()


def project_ids() -> list[str]:
    return [item["id"] for item in repo.state["projects"]]


def fail_a_save(database: StoredRows, *, another_process_wrote: bool) -> None:
    snapshot = repo.snapshot_current_tenant_runtime(include_state=False)
    if another_process_wrote:
        database.put("ocr_jobs", {"id": "JOB-1", "tenantId": TENANT}, STARTED_AT + timedelta(seconds=5))
    repo.restore_tenant_runtime(snapshot, invalidate=True)
    assert "P-REAL" not in project_ids()
    repo._state_probe._last_probe_at = 0.0  # 离上次探测已超过 1 秒


@pytest.mark.parametrize("another_process_wrote", [False, True])
@pytest.mark.parametrize("login_required", [False, True])
def test_next_request_reads_the_whole_database_back(stored, monkeypatch, login_required, another_process_wrote) -> None:
    monkeypatch.setenv("AICHECK_REQUIRE_AUTH", str(login_required).lower())
    headers = {"Authorization": f"Bearer {issue_token(REAL_USER)}"} if login_required else {"X-Role": "admin"}
    fail_a_save(stored, another_process_wrote=another_process_wrote)
    loads_before = stored.full_loads

    response = TestClient(app).get("/api/projects", headers=headers)

    assert response.status_code == 200, response.text
    assert project_ids() == ["P-REAL"], "还停在演示数据上"
    assert ("audit_logs", "AUD-001") in repo._persistence_baseline, "没有基线，下一次保存又会报 40906"
    assert stored.full_loads == loads_before + 1, "整库只该读一次"


def test_requests_arriving_during_the_reload_wait_for_it(stored, monkeypatch) -> None:
    fail_a_save(stored, another_process_wrote=True)
    loads_before = stored.full_loads
    apply_scope = repo.apply_tenant_scope

    def slow_apply_scope(*args, **kwargs):
        time.sleep(0.2)  # 数据已换上、标记已设好，但还没收尾
        result = apply_scope(*args, **kwargs)
        finished.append(time.monotonic())
        return result

    finished: list[float] = []
    monkeypatch.setattr(repo, "apply_tenant_scope", slow_apply_scope)

    def request(delay: float) -> tuple[float, list[str]]:
        time.sleep(delay)
        refresh_state_if_stale(TENANT)
        return time.monotonic(), project_ids()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(request, (0, 0.05, 0.1, 0.15)))

    assert stored.full_loads == loads_before + 1, "同时到的请求只该有一个去读整库"
    assert all(at >= finished[0] and ids == ["P-REAL"] for at, ids in results), "有请求没等载入完成就往下走了"


def test_partial_load_does_not_count_as_loaded_after_a_failed_save(stored) -> None:
    """保存失败的同时，别的请求可能正在按需补几个集合：那不能算整个院加载完了。"""
    fail_a_save(stored, another_process_wrote=True)

    repo.load_from_sync_postgres({"ocr_jobs"}, tenant_id=TENANT)
    assert repo.tenant_is_loaded(TENANT) is False

    repo.load_from_sync_postgres(tenant_id=TENANT)
    assert repo.tenant_is_loaded(TENANT) is True
    assert project_ids() == ["P-REAL"]
