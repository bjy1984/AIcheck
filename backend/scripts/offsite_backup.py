"""把数据库备份和全部文件送到异地对象存储（阿里云 OSS 或任何 S3 兼容服务）。

本机备份防误操作，防不了整台机器坏掉；原件和识别结果（约 4.3 GB）也要有第二份。

由 backup_production.sh 每天在一次性容器里跑，宿主机目录只读挂载：

    python scripts/offsite_backup.py push --files /data/files --database /data/backups/pg-….sql.gz
    python scripts/offsite_backup.py restore --prefix files/ --to /某个空目录

- **只增不删**：生产误删的文件异地还在；同名文件变了才重传。只有数据库备份按天数清理旧的。
- 异地的密钥只给这个容器，不进 API 的环境：API 被攻破也碰不到备份。
- 每个文件传完都核对大小；有一个没传成就算失败、退出码 1，告警会发出来。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

KEEP_DATABASE_COPIES = 30
PART_SIZE = 16 * 1024 * 1024
# 签名密钥不出这台机器：丢了重新生成即可，外泄则能伪造上传地址
SKIPPED_NAMES = {"upload-signing.key"}


def offsite_client(env: dict[str, str] | None = None) -> tuple[Any, str, str]:
    from minio import Minio

    values = os.environ if env is None else env
    missing = [
        name
        for name in ("AICHECK_OFFSITE_ENDPOINT", "AICHECK_OFFSITE_BUCKET", "AICHECK_OFFSITE_ACCESS_KEY",
                     "AICHECK_OFFSITE_SECRET_KEY")
        if not str(values.get(name) or "").strip()
    ]
    if missing:
        raise SystemExit("异地备份缺少设置：" + "、".join(missing))
    client = Minio(
        values["AICHECK_OFFSITE_ENDPOINT"].strip(),
        access_key=values["AICHECK_OFFSITE_ACCESS_KEY"].strip(),
        secret_key=values["AICHECK_OFFSITE_SECRET_KEY"].strip(),
        region=str(values.get("AICHECK_OFFSITE_REGION") or "").strip() or None,
        secure=True,
    )
    prefix = str(values.get("AICHECK_OFFSITE_PREFIX") or "aicheck").strip("/")
    return client, values["AICHECK_OFFSITE_BUCKET"].strip(), prefix


def source_client() -> Any:
    from libs.integrations.storage import object_storage

    client = object_storage.client()
    if client is None:
        raise RuntimeError("连不上本机的 MinIO")
    return client


def local_files(root: Path) -> Iterator[tuple[str, int, float, Path]]:
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.name in SKIPPED_NAMES:
            continue
        stat = path.stat()
        yield path.relative_to(root).as_posix(), stat.st_size, stat.st_mtime, path


class Pusher:
    def __init__(self, target: Any, bucket: str, prefix: str) -> None:
        self.target, self.bucket, self.prefix = target, bucket, prefix
        self.uploaded = self.unchanged = self.uploaded_bytes = 0
        self.failed: list[str] = []

    def existing(self, area: str) -> dict[str, tuple[int, float]]:
        return {
            item.object_name: (int(item.size or 0), item.last_modified.timestamp() if item.last_modified else 0.0)
            for item in self.target.list_objects(self.bucket, prefix=f"{self.prefix}/{area}/", recursive=True)
        }

    def push(self, name: str, size: int, modified: float, known: dict[str, tuple[int, float]],
             open_stream: Callable[[], Any]) -> None:
        kept = known.get(name)
        if kept and kept[0] == size and kept[1] >= modified:
            self.unchanged += 1
            return
        try:
            stream = open_stream()
            try:
                self.target.put_object(self.bucket, name, stream, size, part_size=PART_SIZE)
            finally:
                stream.close()
                if hasattr(stream, "release_conn"):
                    stream.release_conn()
            stored = int(self.target.stat_object(self.bucket, name).size or 0)
            if stored != size:
                raise RuntimeError(f"大小不符：{stored} ≠ {size}")
        except Exception as exc:  # noqa: BLE001 -- 一个文件传不了不该中断其余几千个；汇总后整体算失败
            self.failed.append(name)
            print(f"  ✗ {name}：{exc.__class__.__name__}: {str(exc)[:200]}", file=sys.stderr)
            return
        self.uploaded += 1
        self.uploaded_bytes += size

    def push_directory(self, root: Path) -> None:
        known = self.existing("files")
        for relative, size, modified, path in local_files(root):
            self.push(f"{self.prefix}/files/{relative}", size, modified, known, lambda path=path: path.open("rb"))

    def push_object_storage(self, source: Any) -> None:
        known = self.existing("minio")
        for bucket in source.list_buckets():
            for item in source.list_objects(bucket.name, recursive=True):
                modified = item.last_modified.timestamp() if item.last_modified else 0.0
                self.push(
                    f"{self.prefix}/minio/{bucket.name}/{item.object_name}", int(item.size or 0), modified, known,
                    lambda bucket=bucket.name, name=item.object_name: source.get_object(bucket, name),
                )

    def push_database(self, dump: Path) -> None:
        known = self.existing("database")
        stat = dump.stat()
        name = f"{self.prefix}/database/{dump.name}"
        self.push(name, stat.st_size, stat.st_mtime, known, lambda: dump.open("rb"))
        if name in self.failed:
            return  # 新的没传成，旧的一份都不删
        for old in sorted({*known, name})[:-KEEP_DATABASE_COPIES]:
            self.target.remove_object(self.bucket, old)


def restore(target: Any, bucket: str, prefix: str, area: str, destination: Path) -> int:
    base = f"{prefix}/"
    count = 0
    for item in target.list_objects(bucket, prefix=f"{base}{area}", recursive=True):
        path = (destination / item.object_name[len(base):]).resolve()
        if destination.resolve() not in path.parents:
            raise RuntimeError(f"路径越界：{item.object_name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        target.fget_object(bucket, item.object_name, str(path))
        if path.stat().st_size != int(item.size or 0):
            raise RuntimeError(f"取回的大小不符：{item.object_name}")
        count += 1
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description="异地备份")
    commands = parser.add_subparsers(dest="command", required=True)
    push = commands.add_parser("push", help="送出数据库备份和全部文件")
    push.add_argument("--files", type=Path, required=True)
    push.add_argument("--database", type=Path, required=True)
    back = commands.add_parser("restore", help="取回到一个空目录")
    back.add_argument("--prefix", default="", help="只取某一部分：database/、files/ 或 minio/")
    back.add_argument("--to", type=Path, required=True)
    args = parser.parse_args()

    target, bucket, prefix = offsite_client()
    if args.command == "restore":
        if args.to.exists() and any(args.to.iterdir()):
            raise SystemExit("目标目录不是空的，换一个，免得覆盖现有文件。")
        print(f"已取回 {restore(target, bucket, prefix, args.prefix, args.to)} 个文件到 {args.to}")
        return 0
    pusher = Pusher(target, bucket, prefix)
    pusher.push_database(args.database)
    pusher.push_directory(args.files)
    pusher.push_object_storage(source_client())
    print(json.dumps({"uploaded": pusher.uploaded, "unchanged": pusher.unchanged,
                      "uploadedBytes": pusher.uploaded_bytes, "failed": len(pusher.failed)}, ensure_ascii=False))
    return 1 if pusher.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
