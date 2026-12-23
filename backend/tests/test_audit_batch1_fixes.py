"""2026-12-22 全面审计第 1 批的修复：演示账号、跨项目图谱、监检账号审核、免登录开关。"""

from __future__ import annotations

import copy
import os
import time

import pytest
from fastapi.testclient import TestClient

from apps.api.main import app
from libs.db.repository import repo
from libs.security import auth, data_service_test_mode
from libs.security.auth import hash_password, issue_token
from scripts.create_roles import apply_role_bootstrap_to_state

client = TestClient(app)
NEW_PASSWORD = "k7mw2xqd-new"
SHARED_PASSWORD = auth.SHARED_TEST_PASSWORD


@pytest.fixture
def stored_admin():
    """库里真有的 admin 账号，密码已经换掉。"""
    before = repo.state.get("users", [])
    user = copy.deepcopy(auth.USERS["admin"])
    user.pop("password", None)
    user.update(passwordHash=hash_password(NEW_PASSWORD), status="启用")
    repo.state["users"] = [user, *[item for item in before if item.get("username") != "admin"]]
    yield user
    repo.state["users"] = before


def _authenticates(password: str) -> bool:
    return auth.authenticate("admin", password) is not None


def test_停用的账号不会退回同名演示账号(stored_admin, monkeypatch):
    monkeypatch.setenv("AICHECK_ENABLE_DEMO_USERS", "true")
    assert _authenticates(NEW_PASSWORD) and not _authenticates(SHARED_PASSWORD)
    stored_admin["status"] = "停用"
    assert not _authenticates(NEW_PASSWORD)
    assert not _authenticates(SHARED_PASSWORD), "停用账号不能靠演示账号的密码登录"


def test_关掉演示账号后_库里的账号照常用原密码登录(stored_admin, monkeypatch):
    """正式环境关掉内置演示账号，不能把库里真有的账号一起挡在外面。"""
    stored_admin["passwordHash"] = hash_password(SHARED_PASSWORD)
    monkeypatch.setenv("AICHECK_ENABLE_DEMO_USERS", "false")
    assert _authenticates(SHARED_PASSWORD)
    repo.state["users"] = [item for item in repo.state["users"] if item.get("username") != "admin"]
    assert not _authenticates(SHARED_PASSWORD), "库里没有的，不能退回演示账号"


def test_重启时不会把停用的内置账号又启用(stored_admin):
    keys = ("admin_config", "users", "roles", "project_members", "audit_logs")
    before = {key: copy.deepcopy(repo.state.get(key)) for key in keys}
    stored_admin["status"] = "停用"
    try:
        apply_role_bootstrap_to_state(["admin"], "P-2026-HDCP-001", passwords={"admin": "whatever-1"})
        admin = next(item for item in repo.state["users"] if item.get("username") == "admin")
        assert admin["status"] == "停用"
        assert auth.verify_password(NEW_PASSWORD, admin["passwordHash"])
    finally:
        repo.state.update(before)


@pytest.mark.parametrize("role", ["inspection", "contractor", "ndt", "owner", "fde"])
def test_知识网络只给管理员(role):
    headers = {"Authorization": f"Bearer {issue_token(auth.USERS[role])}"}
    assert client.get("/api/knowledge/network", headers=headers).json()["code"] != 0


def test_管理员仍能看知识网络():
    headers = {"Authorization": f"Bearer {issue_token(auth.USERS['admin'])}"}
    assert client.get("/api/knowledge/network", headers=headers).json()["code"] == 0


def test_免登录开关一天后自动失效(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    switch = tmp_path / data_service_test_mode.SWITCH
    switch.parent.mkdir()
    switch.write_text("enabled")
    assert data_service_test_mode.allows("POST", "/api/internal/ocr/mineru/tasks/upload")
    old = time.time() - data_service_test_mode.MAX_AGE_SECONDS - 60
    os.utime(switch, (old, old))
    assert not data_service_test_mode.allows("POST", "/api/internal/ocr/mineru/tasks/upload")
