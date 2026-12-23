import assert from 'node:assert/strict'

import type { ExportTask } from '@/types/aicheck'
import { deliverExport } from './exportDelivery'

const task = (status: ExportTask['status']): ExportTask => ({
  id: 'EXP-1',
  exportType: 'archive-package',
  status,
  progress: 100,
  fileName: '归档包.zip',
  createdAt: '2026-12-23 10:00:00'
})

const run = async (loaded: ExportTask | undefined, itemCount?: number) => {
  const calls: string[] = []
  const outcome = await deliverExport(
    { exportId: 'EXP-1', label: '归档包', itemCount, emptyHint: '还没有节点通过审查。' },
    {
      loadTask: async () => loaded,
      download: async (item) => void calls.push(`download ${item.fileName}`),
      openDetails: async (id) => void calls.push(`details ${id}`),
      warn: (message) => void calls.push(message)
    }
  )
  return { outcome, calls }
}

// 文件好了：一次点击直接下载，不再弹任务详情
assert.deepEqual(await run(task('可下载'), 12), {
  outcome: 'downloaded',
  calls: ['download 归档包.zip']
})
// 报告没有项数
assert.equal((await run(task('可下载'))).outcome, 'downloaded')

// 空包只提醒，不能让人以为资料齐了
const empty = await run(task('可下载'), 0)
assert.equal(empty.outcome, 'empty')
assert.equal(empty.calls.length, 1)
assert.match(empty.calls[0], /0 项.*没有下载.*还没有节点通过审查/)

// 还没好、失败、过期、查不到：打开详情说明原因
for (const status of ['排队中', '生成中', '失败', '已过期'] as const) {
  assert.deepEqual(await run(task(status), 3), { outcome: 'details', calls: ['details EXP-1'] })
}
assert.equal((await run(undefined, 3)).outcome, 'details')
