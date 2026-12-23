"""落库基线只存内容指纹（2026-12-22）：省下约 2 GB，判断「改没改过」的结果必须和存全文时一样。"""

from __future__ import annotations

import sys

import pytest

from libs.db.repository import (
    ConcurrentPersistenceError,
    InMemoryRepository,
    PayloadBaseline,
    PayloadDigest,
)

KEY = ("todos", "TODO-1")
canonical = InMemoryRepository.canonical_persistence_payload


def test_指纹和全文比_相同即相同_差一个字就不同():
    payload = canonical({"id": "TODO-1", "title": "焊接工艺评定", "n": 1})
    stored = PayloadDigest(payload)
    assert stored == payload and payload == stored
    assert stored != payload + " " and stored != canonical({"id": "TODO-1", "title": "焊接工艺评定", "n": 2})
    absent = None  # 库里没有这行时就是和 None 比
    assert stored != absent


def test_每个写入口存下来的都是指纹():
    baseline = PayloadBaseline({KEY: "甲"})
    baseline[("todos", "B")] = "乙"
    baseline.update({("todos", "C"): "丙"})
    baseline.update((key, value) for key, value in [(("todos", "D"), "丁")])
    copied = PayloadBaseline(dict(baseline))
    for kept in (baseline, copied):
        assert len(kept) == 4
        assert all(isinstance(value, PayloadDigest) for value in kept.values())
    assert copied == baseline and copied[KEY] == "甲"


def test_替换整份基线时也转成指纹_不留全文():
    repository = InMemoryRepository(seed=False)
    text = canonical({"id": "TODO-1", "body": "资料正文" * 5000})
    repository._persistence_baseline = {KEY: text}
    kept = repository._persistence_baseline[KEY]
    assert isinstance(kept, PayloadDigest)
    assert sys.getsizeof(kept) + sys.getsizeof(kept.digest) < 120 < sys.getsizeof(text)


def test_乐观锁照旧_没改过放行_被别人改过就拦():
    repository = InMemoryRepository(seed=False)
    document = {"id": "TODO-1", "status": "待处理"}
    repository._persistence_baseline = {KEY: canonical(document)}
    assert repository.unchanged_since_baseline(KEY, canonical(document))
    repository.assert_persistence_baseline(KEY, document)
    with pytest.raises(ConcurrentPersistenceError):
        repository.assert_persistence_baseline(KEY, {**document, "status": "已完成"})
    with pytest.raises(ConcurrentPersistenceError):
        repository.assert_persistence_baseline(KEY, None)
    with pytest.raises(ConcurrentPersistenceError):
        repository.assert_persistence_baseline(("todos", "NEW"), document)
    repository.assert_persistence_baseline(("todos", "NEW"), None)


def test_请求失败时的快照能原样恢复():
    repository = InMemoryRepository(seed=False)
    repository._persistence_baseline = {KEY: "旧"}
    snapshot = repository.snapshot_current_tenant_runtime()
    repository._persistence_baseline[KEY] = "新"
    repository.restore_tenant_runtime(snapshot)
    assert repository._persistence_baseline[KEY] == "旧"
