#!/usr/bin/env bash
# 生产数据每日备份：Postgres 全库（本机留 7 天）＋ 数据库与全部文件送异地。
#
# ## 为什么必须有
#
# 2026-08-19 我用错管线清掉了标准条款库 31 份文件的分块，能救回来**纯粹是因为
# 迁移前顺手做了一次手工备份**。当时库里没有任何定时备份——真实用户进来之后，
# 同样的失误就是不可逆的。
#
# ## 保留策略
#
# 本机每天一份，保留 7 天：防误操作。
# 异地（对象存储）：数据库留 30 份，文件只增不删，防整台机器坏掉。
# 原来这里写「几十 GB 的 PDF 每天拷一份不现实」，2026-12-22 实测合计约 4.3 GB，
# 而且只传新增和变动的。
#
# ## 异地备份怎么开
#
# 建 /home/dev-bjy/aicheck-offsite.env（600 权限），填法见 docs/备份与告警.md。
# 没有这个文件就只做本机备份，并在结果里写明「未设置」。
#
# 结果写进 last-backup.json，host_watch.py 每 5 分钟看一次，失败或过期就发告警。
#
# ## 用法（crontab）
#
#   30 3 * * * /home/dev-bjy/AIcheck/backend/scripts/backup_production.sh >> /home/dev-bjy/backup.log 2>&1
set -euo pipefail
# 备份里有全部业务资料和口令哈希；这台服务器还有别的项目，不能让其他用户读
umask 077

BACKUP_DIR="${AICHECK_BACKUP_DIR:-/home/dev-bjy/backups}"
KEEP_DAYS="${AICHECK_BACKUP_KEEP_DAYS:-7}"
FILES_DIR="${AICHECK_BACKUP_FILES_DIR:-/home/dev-bjy/aicheck-data/files}"
RUNTIME_ENV="${AICHECK_RUNTIME_ENV:-/home/dev-bjy/aicheck-runtime.env}"
OFFSITE_ENV="${AICHECK_OFFSITE_ENV:-/home/dev-bjy/aicheck-offsite.env}"
STATUS="$BACKUP_DIR/last-backup.json"
STAMP="$(date +%Y%m%d-%H%M)"
DUMP="$BACKUP_DIR/pg-$STAMP.sql.gz"
mkdir -p "$BACKUP_DIR"

log() { echo "[$(date '+%F %T')] $*"; }

# 参数：是否成功 错误说明 异地结果(ok/failed/unset)
write_status() {
  printf '{"epoch": %s, "at": "%s", "ok": %s, "error": "%s", "offsite": "%s"}\n' \
    "$(date +%s)" "$(date '+%F %T')" "$1" "$2" "$3" > "$STATUS.partial"
  mv "$STATUS.partial" "$STATUS"
}

fail() {
  rm -f "$DUMP.partial"
  log "✗ $1"
  write_status false "$1" unset
  exit 1
}

log "开始备份"

# 全库而不是只备 aicheck_state：审计链、幂等记录、向量索引都在别的表里，
# 只备状态表的话恢复出来是个不自洽的库。
docker exec aicheck-postgres pg_dump -U aicheck -d aicheck --clean --if-exists \
  | gzip > "$DUMP.partial" || fail "pg_dump 失败"
gzip -t "$DUMP.partial" || fail "备份文件损坏"
# 先写 .partial 再改名：中途失败的半个文件不会被当成可用备份，
# 而「以为有备份、其实是半个」比没有备份更危险。
mv "$DUMP.partial" "$DUMP"
SIZE="$(du -h "$DUMP" | cut -f1)"

# 对象清单能回答「哪些文件当时应该存在」——空壳资料就是这么发现的。
docker exec aicheck-minio mc ls --recursive local/documents 2>/dev/null \
  | gzip > "$BACKUP_DIR/minio-manifest-$STAMP.txt.gz" || \
  log "⚠ MinIO 清单跳过（mc 不可用）"

find "$BACKUP_DIR" -name 'pg-*.sql.gz' -mtime "+$KEEP_DAYS" -delete
find "$BACKUP_DIR" -name 'minio-manifest-*.txt.gz' -mtime "+$KEEP_DAYS" -delete

COUNT="$(find "$BACKUP_DIR" -name 'pg-*.sql.gz' | wc -l | tr -d ' ')"
log "✓ 本机备份完成 ${SIZE}，现存 ${COUNT} 份"

if [ ! -f "$OFFSITE_ENV" ]; then
  log "⚠ 异地备份未设置（缺 ${OFFSITE_ENV}）"
  write_status true "" unset
  exit 0
fi

# 一次性容器：目录只读挂载，异地密钥只给它、不进 API 的环境
if docker run --rm --user 0:0 --memory 1g --network aicheck-net \
    --env-file "$RUNTIME_ENV" --env-file "$OFFSITE_ENV" -e PYTHONPATH=/app \
    -v "$FILES_DIR:/data/files:ro" -v "$BACKUP_DIR:/data/backups:ro" \
    aicheck-api:local python scripts/offsite_backup.py push \
      --files /data/files --database "/data/backups/$(basename "$DUMP")"; then
  log "✓ 异地备份完成"
  write_status true "" ok
else
  log "✗ 异地备份失败"
  write_status true "" failed
  exit 1
fi
