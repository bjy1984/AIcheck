/**
 * 归档包、证据包、报告生成之后怎么交到人手里。
 *
 * 原来先弹一个「导出任务详情」（任务号、清单哈希这些），要在里面再点一次才真的下载。
 * 建设方点的就是「下载」，看到的却是一张技术单子（2026-12-23 审计第 3 批）。
 * 现在文件好了就直接下载；还没好、失败、过期才打开详情说明原因。
 */
import type { ExportTask } from '@/types/aicheck'

export type ExportPackage = {
  exportId: string
  label: string
  /** 报告没有「几项」的说法，不传就不检查。 */
  itemCount?: number
  /** 空包时补一句为什么会空。 */
  emptyHint?: string
}

export type ExportDeliveryDeps = {
  loadTask: (exportId: string) => Promise<ExportTask | undefined>
  download: (task: ExportTask) => Promise<void>
  openDetails: (exportId: string) => Promise<void>
  warn: (message: string) => void
}

/**
 * 导出 0 项不是成功：线上实测（2026-08-16，建设方 P-2026-8FC0B5），69 个节点一个都没通过，
 * 点「归档包」照样弹绿色的「已创建（0 项 · sha256:…）」，对方会以为交工资料已经齐了。
 * 空包只提醒，不下载。
 */
export const deliverExport = async (
  pack: ExportPackage,
  deps: ExportDeliveryDeps
): Promise<'empty' | 'downloaded' | 'details'> => {
  const task = await deps.loadTask(pack.exportId)
  if (pack.itemCount !== undefined && !pack.itemCount) {
    deps.warn(
      `${pack.label}里没有任何内容（0 项），没有下载。${pack.emptyHint || ''}这个包不能作为交付依据。`
    )
    return 'empty'
  }
  if (task?.status === '可下载') {
    await deps.download(task)
    return 'downloaded'
  }
  await deps.openDetails(pack.exportId)
  return 'details'
}
