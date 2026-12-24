"""整库加载后把常驻数据移出垃圾回收的扫描范围（2026-12-23 审计第 4 批 P1-4）。

生产上连续使用时约每 15 秒整个进程停住约 1.9 秒：同一个接口快慢两次的函数调用次数
几乎一样，多出来的时间是 Python 在扫常驻的约 270 万个对象。
"""

from __future__ import annotations

import gc

import pytest

import libs.db.repository as repository_module


@pytest.fixture(autouse=True)
def _restore_collector():
    yield
    gc.unfreeze()


def test_settling_moves_live_objects_out_of_collection() -> None:
    alive = [{"id": index, "nested": {"value": [index]}} for index in range(5000)]
    gc.unfreeze()
    repository_module.settle_loaded_state()
    assert gc.get_freeze_count() >= 15000
    assert not any(item is alive for item in gc.get_objects()), "常驻数据不该再被每次扫到"
    assert alive[-1]["nested"]["value"] == [4999]


def test_dead_cycles_are_collected_before_freezing() -> None:
    """先回收再冻结：否则已经没用的循环引用会被永久留下。"""

    class Node:
        alive = 0

        def __init__(self) -> None:
            Node.alive += 1
            self.me = self

        def __del__(self) -> None:
            Node.alive -= 1

    gc.disable()
    try:
        for _ in range(10):
            Node()
        assert Node.alive == 10
        repository_module.settle_loaded_state()
    finally:
        gc.enable()
    assert Node.alive == 0


@pytest.mark.parametrize(("selected", "expected"), [(None, 1), ({"documents"}, 0)])
def test_only_a_full_load_settles(monkeypatch, selected, expected) -> None:
    """只重载几个集合时不做：完整回收本身要一两秒，不能每次增量都付。"""
    calls: list[int] = []
    monkeypatch.setattr(repository_module, "postgres_persistence_configured", lambda: True)
    monkeypatch.setattr(repository_module.repo, "load_from_sync_postgres", lambda *_a, **_k: None)
    monkeypatch.setattr(repository_module, "settle_loaded_state", lambda: calls.append(1))
    repository_module.load_state(selected)
    assert len(calls) == expected
