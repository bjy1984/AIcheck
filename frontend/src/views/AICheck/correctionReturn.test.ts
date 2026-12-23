import assert from 'node:assert/strict'

import { asyncNoop, handler, noop, ref } from './workflowTestHarness'

type Call = [projectId: string, nodeId: number, payload: Record<string, unknown>]

const setup = (options: { response?: unknown; bindings?: string[]; confirm?: boolean } = {}) => {
  const calls: Call[] = []
  const messages: string[] = []
  const say = (kind: string) => (text: string) => messages.push(`${kind}：${text}`)
  const actions = handler('./useWorkbenchReviewActions.ts', 'useWorkbenchReviewActions', {
    ElMessage: { warning: say('提醒'), success: say('成功'), info: say('说明') },
    returnCorrectionApi: async (...args: Call) => {
      calls.push(args)
      return 'response' in options ? options.response : { data: {} }
    }
  })({
    activeProjectId: ref('P1'),
    activeNodeId: ref(24),
    correctionReason: ref('证书过期，请更换。'),
    selectedReviewEvidenceIds: ref(['勾上的']),
    pendingCorrectionFinding: ref(undefined),
    actionLoading: ref(false),
    etag: () => 'W/"1"',
    submittedBindingIds: () => options.bindings ?? ['B1', 'B2'],
    ensureWritableNode: () => true,
    confirmIrreversibleAction: async () => options.confirm ?? true,
    showActionError: say('失败'),
    loadProjectBundle: asyncNoop,
    rememberActionBlocker: noop
  })
  return { calls, messages, actions }
}

// 「保存并退回补正」：结论和退回在同一个请求里，证据只带勾上的
const both = setup()
assert.equal(await both.actions.handleReturnCorrection('证书过期，请更换。'), true)
assert.equal(both.calls.length, 1)
assert.deepEqual(both.calls[0][2], {
  reason: '证书过期，请更换。',
  mode: 'return_correction',
  opinion: '证书过期，请更换。',
  bindingIds: ['B1', 'B2'],
  evidenceLinkIds: ['勾上的'],
  sourceFindingIds: undefined,
  suggestedAction: undefined
})

// 只退回：不带结论
const onlyReturn = setup()
assert.equal(await onlyReturn.actions.handleReturnCorrection(), true)
assert.equal('opinion' in onlyReturn.calls[0][2], false)
assert.deepEqual(onlyReturn.calls[0][2].evidenceLinkIds, ['勾上的'])

// 没有可退回的资料、用户取消：一个请求都不发，并说清楚结论还没保存
const nothing = setup({ bindings: [] })
assert.equal(await nothing.actions.handleReturnCorrection('要求'), false)
assert.equal(nothing.calls.length, 0)
assert.match(nothing.messages.join(), /结论还没有保存/)
const cancelled = setup({ confirm: false })
assert.equal(await cancelled.actions.handleReturnCorrection('要求'), false)
assert.equal(cancelled.calls.length, 0)

// 后端拒绝：不能报成功
const failed = setup({ response: undefined })
assert.equal(await failed.actions.handleReturnCorrection('要求'), false)
assert.match(failed.messages.join(), /失败：.*结论也没有保存/)
assert.doesNotMatch(failed.messages.join(), /成功/)

// 处理流程：地址栏里的七个步骤都要认得，原来除了人工结论都被改回 AI 复核，要点两次
const keys = ['submission', 'ocr', 'evidence', 'ai_review', 'human_review', 'report', 'archive']
const keyOf = handler('./Workbench.vue', 'inspectionAuditItemKeyOf', {
  inspectionAuditItemKeys: keys
})
for (const key of keys) assert.equal(keyOf(key), key)
assert.equal(keyOf('不认识的'), 'ai_review')
assert.equal(keyOf(undefined), 'ai_review')

console.log('correctionReturn 通过')
