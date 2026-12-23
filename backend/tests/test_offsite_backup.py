"""异地备份：全部送到、只传变动的、失败要算失败、取得回来（2026-12-22 审计）。"""

from __future__ import annotations

import io
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import offsite_backup
from scripts.offsite_backup import Pusher, offsite_client, restore


class FakeStore:
    """只实现备份用到的那几个调用。"""

    def __init__(self) -> None:
        self.buckets: dict[str, dict[str, tuple[bytes, datetime]]] = {}
        self.broken: set[str] = set()

    def put(self, bucket: str, name: str, data: bytes) -> None:
        self.buckets.setdefault(bucket, {})[name] = (data, datetime.now(UTC))

    def list_buckets(self):
        return [SimpleNamespace(name=name) for name in self.buckets]

    def list_objects(self, bucket, prefix="", recursive=False):
        return [SimpleNamespace(object_name=name, size=len(data), last_modified=at)
                for name, (data, at) in sorted(self.buckets.get(bucket, {}).items()) if name.startswith(prefix)]

    def get_object(self, bucket, name):
        return io.BytesIO(self.buckets[bucket][name][0])

    def put_object(self, bucket, name, stream, size, part_size=0):
        data = stream.read()
        self.put(bucket, name, data[:-1] if name in self.broken else data)

    def stat_object(self, bucket, name):
        return SimpleNamespace(size=len(self.buckets[bucket][name][0]))

    def remove_object(self, bucket, name):
        del self.buckets[bucket][name]

    def fget_object(self, bucket, name, path):
        with open(path, "wb") as handle:
            handle.write(self.buckets[bucket][name][0])


@pytest.fixture
def site(tmp_path):
    files = tmp_path / "files"
    (files / "output/mcp").mkdir(parents=True)
    (files / "output/原件.pdf").write_bytes(b"pdf-1")
    (files / "output/mcp/upload-signing.key").write_bytes(b"secret")
    dump = tmp_path / "pg-20261222-0330.sql.gz"
    dump.write_bytes(b"dump")
    source = FakeStore()
    source.put("documents", "P-1/合格证.pdf", b"object-1")
    source.put("ocr-artifacts", "job/1.json", b"{}")
    return SimpleNamespace(files=files, dump=dump, source=source, target=FakeStore())


def run(site) -> Pusher:
    pusher = Pusher(site.target, "bak", "aicheck")
    pusher.push_database(site.dump)
    pusher.push_directory(site.files)
    pusher.push_object_storage(site.source)
    return pusher


def test_数据库文件和对象存储全部送到_密钥不送(site):
    pusher = run(site)
    assert sorted(site.target.buckets["bak"]) == [
        "aicheck/database/pg-20261222-0330.sql.gz",
        "aicheck/files/output/原件.pdf",
        "aicheck/minio/documents/P-1/合格证.pdf",
        "aicheck/minio/ocr-artifacts/job/1.json",
    ]
    assert (pusher.uploaded, pusher.failed) == (4, [])


def test_第二次只传变动的_生产删掉的异地还在(site):
    run(site)
    (site.files / "output/原件.pdf").write_bytes(b"pdf-2-changed")
    site.source.remove_object("documents", "P-1/合格证.pdf")
    second = run(site)
    assert second.uploaded == 1 and second.failed == []
    kept = site.target.buckets["bak"]
    assert kept["aicheck/files/output/原件.pdf"][0] == b"pdf-2-changed"
    assert kept["aicheck/minio/documents/P-1/合格证.pdf"][0] == b"object-1"


def test_传坏了算失败_其余照传(site):
    site.target.broken.add("aicheck/files/output/原件.pdf")
    pusher = run(site)
    assert pusher.failed == ["aicheck/files/output/原件.pdf"] and pusher.uploaded == 3


def test_数据库备份只留最近三十份_新的没传成就不删旧的(site):
    for day in range(1, 32):
        site.target.put("bak", f"aicheck/database/pg-202611{day:02d}-0330.sql.gz", b"old")
    new = f"aicheck/database/{site.dump.name}"
    site.target.broken.add(new)
    Pusher(site.target, "bak", "aicheck").push_database(site.dump)
    assert len(site.target.buckets["bak"]) == 32, "没传成：旧的一份都不能少"
    site.target.broken.clear()
    site.target.remove_object("bak", new)
    Pusher(site.target, "bak", "aicheck").push_database(site.dump)
    names = sorted(site.target.buckets["bak"])
    assert len(names) == offsite_backup.KEEP_DATABASE_COPIES and names[-1] == new


def test_取得回来_且不能写到目录外面(site, tmp_path):
    run(site)
    assert restore(site.target, "bak", "aicheck", "", tmp_path / "back") == 4
    assert (tmp_path / "back/minio/documents/P-1/合格证.pdf").read_bytes() == b"object-1"
    site.target.put("bak", "aicheck/files/../../../evil", b"x")
    with pytest.raises(RuntimeError, match="越界"):
        restore(site.target, "bak", "aicheck", "files/", tmp_path / "other")


def test_没填齐设置就停下并说缺什么():
    with pytest.raises(SystemExit, match="AICHECK_OFFSITE_BUCKET"):
        offsite_client({"AICHECK_OFFSITE_ENDPOINT": "oss.example.com"})


@pytest.mark.parametrize("dump_ok, offsite, expected, code", [
    (True, None, {"ok": True, "offsite": "unset"}, 0),
    (True, "ok", {"ok": True, "offsite": "ok"}, 0),
    (True, "fail", {"ok": True, "offsite": "failed"}, 1),
    (False, "ok", {"ok": False, "offsite": "unset"}, 1),
])
def test_备份脚本把结果写给巡检看(tmp_path, dump_ok, offsite, expected, code):
    """用假的 docker 走一遍真脚本：成功、未设异地、异地失败、数据库导出失败。"""
    fake = tmp_path / "bin/docker"
    fake.parent.mkdir()
    fake.write_text(
        "#!/bin/bash\n"
        f'case "$1 $3" in "exec pg_dump") echo "-- dump"; exit {0 if dump_ok else 1};; esac\n'
        f'[ "$1" = run ] && exit {1 if offsite == "fail" else 0}\n'
        "exit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    backups, offsite_env = tmp_path / "backups", tmp_path / "offsite.env"
    if offsite:
        offsite_env.write_text("AICHECK_OFFSITE_BUCKET=b\n", encoding="utf-8")
    script = Path(offsite_backup.__file__).parent / "backup_production.sh"
    env = {**os.environ, "PATH": f"{fake.parent}:{os.environ['PATH']}", "AICHECK_BACKUP_DIR": str(backups),
           "AICHECK_OFFSITE_ENV": str(offsite_env)}
    result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, check=False)
    assert result.returncode == code, result.stdout + result.stderr
    status = json.loads((backups / "last-backup.json").read_text(encoding="utf-8"))
    assert {key: status[key] for key in expected} == expected
    dumps = list(backups.glob("pg-*"))
    assert len(dumps) == (1 if dump_ok else 0), "失败时不能留下半个文件"
    assert all(path.stat().st_mode & 0o077 == 0 for path in dumps), "备份只有本人能读"
