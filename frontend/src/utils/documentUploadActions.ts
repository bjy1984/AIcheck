import type { DocumentUploadStatus } from './documentPipelineStatus'

export const canSubmitDocumentUpload = (
  workflowEligible: boolean,
  uploadStatus: DocumentUploadStatus
): boolean => workflowEligible && uploadStatus === '上传成功'

export const canRetryDocumentUpload = (uploadStatus: DocumentUploadStatus): boolean =>
  uploadStatus === '失败重新上传'

/** 识别失败时说清楚原因和下一步。原因分类来自后端 ocrFailureReason；
 * 重新识别救不了的（页数、密码、空文件、格式、原件没了）不给重试按钮，免得让人白点。 */
const RECOGNITION_FAILURES: Record<string, { message: string; canRetry: boolean }> = {
  page_limit: { message: '超过 200 页，请拆成几份再上传', canRetry: false },
  encrypted: { message: '文件有打开密码，请去掉密码再上传', canRetry: false },
  empty: { message: '文件是空的，请重新上传', canRetry: false },
  format: { message: '这种格式读不了，请转成 PDF 再上传', canRetry: false },
  source_missing: { message: '原文件找不到了，请重新上传', canRetry: false },
  unreadable: {
    message: '文件可能已损坏；可重新识别一次，仍不行请重新导出 PDF 上传',
    canRetry: true
  }
}
const DEFAULT_RECOGNITION_FAILURE = {
  message: '没有识别成功，请点「重新识别」再试一次',
  canRetry: true
}

export const recognitionFailure = (
  uploadStatus: DocumentUploadStatus,
  reason?: string | null
): { message: string; canRetry: boolean } | null =>
  uploadStatus === '识别失败'
    ? RECOGNITION_FAILURES[String(reason || '')] || DEFAULT_RECOGNITION_FAILURE
    : null

/** 行上那颗红色按钮写什么；空串表示不显示。识别失败用的是服务器上的原件，不用重新选文件。 */
export const documentRetryLabel = (
  uploadStatus: DocumentUploadStatus,
  reason?: string | null
): '重新上传' | '重新识别' | '' => {
  if (canRetryDocumentUpload(uploadStatus)) return '重新上传'
  return recognitionFailure(uploadStatus, reason)?.canRetry ? '重新识别' : ''
}

/** 从完整资料列表中选出单条提交按钮可点击的项目。调用方传入的判断函数必须与
 * 行内提交按钮共用，避免批量与单条出现两套业务口径。 */
export const collectBatchSubmittableItems = <T>(
  items: readonly T[],
  canSubmit: (item: T) => boolean
): T[] => items.filter(canSubmit)

export type BatchSubmissionResult<T> = {
  confirmed: boolean
  succeeded: T[]
  failed: T[]
}

/** 一次确认后顺序提交，避免同一项目的多个写请求互相覆盖；单项失败不阻断其余资料。 */
export const runConfirmedBatchSubmission = async <T>(options: {
  items: readonly T[]
  confirm: (count: number) => Promise<boolean>
  submit: (item: T) => Promise<boolean>
}): Promise<BatchSubmissionResult<T>> => {
  const confirmed = await options.confirm(options.items.length)
  if (!confirmed) return { confirmed: false, succeeded: [], failed: [] }

  const succeeded: T[] = []
  const failed: T[] = []
  for (const item of options.items) {
    try {
      if (await options.submit(item)) succeeded.push(item)
      else failed.push(item)
    } catch {
      failed.push(item)
    }
  }
  return { confirmed: true, succeeded, failed }
}

/** 服务端提交结果已经确定后先反馈给用户；后续列表刷新失败不能吞掉这份结果。 */
export const reportBatchResultThenRefresh = async <T>(options: {
  result: BatchSubmissionResult<T>
  report: (result: BatchSubmissionResult<T>) => void
  refresh: () => Promise<void>
}): Promise<boolean> => {
  options.report(options.result)
  try {
    await options.refresh()
    return true
  } catch {
    return false
  }
}

export const canSubmitNdtDocumentUpload = (
  approvalStatus: string,
  uploadStatus: DocumentUploadStatus,
  writable = true
): boolean =>
  writable && canSubmitDocumentUpload(['草稿', '需补正'].includes(approvalStatus), uploadStatus)

/** 为什么这个「提交审批」点不了。返回空串表示可以点。
 *
 * 线上实测（2026-08-16，NDT 工作台）：三行文件状态各不相同——
 * 「上传中·草稿」「识别失败·草稿」「上传成功·待审查」——
 * 按钮却一律灰着，**一个字的理由都没有**。
 *
 * 三种情况该做的事完全不同：等一等 / 重新上传 / 已经提交过了。
 * 而用户看到的是同一个灰按钮，只能挨个猜，或者以为系统坏了。
 * **禁用一个按钮而不说原因，等于让用户和界面互相沉默。**
 */
export const ndtSubmitBlockedReason = (
  approvalStatus: string,
  uploadStatus: DocumentUploadStatus,
  failureReason?: string | null
): string => {
  if (canSubmitNdtDocumentUpload(approvalStatus, uploadStatus)) return ''
  if (uploadStatus === '上传中') return '文件还在上传，完成后即可提交。'
  const failure = recognitionFailure(uploadStatus, failureReason)
  if (failure) return `文件识别失败：${failure.message}。`
  if (uploadStatus === '失败重新上传') return '上传失败，请点「重新上传」后再提交。'
  if (uploadStatus !== '上传成功') return `当前上传状态为「${uploadStatus}」，暂不能提交。`
  if (approvalStatus === '待审查') return '这份文件已提交审批，正在等待监检处理。'
  if (approvalStatus === '已通过') return '这份文件已通过审查，无需再次提交。'
  return `当前审批状态为「${approvalStatus}」，只有草稿或需补正的文件可以提交。`
}

/** 为什么「调整业务规则」点不了。空串表示可以点。 */
export const ndtEditBlockedReason = (approvalStatus: string): string => {
  if (['草稿', '需补正'].includes(approvalStatus)) return ''
  if (approvalStatus === '待审查') return '已提交审批的文件不能再改绑定，需先撤回或等监检退回。'
  if (approvalStatus === '已通过') return '已通过审查的文件不能再改绑定。'
  return `当前审批状态为「${approvalStatus}」，只有草稿或需补正的文件可以调整。`
}
