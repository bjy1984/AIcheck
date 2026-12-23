export type RoleCode = 'inspection' | 'contractor' | 'ndt' | 'owner' | 'admin' | 'fde'

export type ProjectStatus =
  | '草稿/立项中'
  | '资料提交中'
  | 'AI 预审中'
  | '监检审查中'
  | '退回补正中'
  | '报告生成/复核中'
  | '已归档'

export type NodeStatus =
  | '待提交'
  | '部分提交'
  | '已提交'
  | 'AI 预审中'
  | '待审查'
  | '待人工确认'
  | '需补正'
  | '补正中'
  | '复审中'
  | '已通过'
  | '报告生成/复核中'
  | '已归档'

export type ActionCode =
  | 'project:view'
  | 'file:view'
  | 'file:upload'
  | 'file:bind'
  | 'file:preview'
  | 'file:download'
  | 'file:withdraw'
  | 'submission:draft'
  | 'submission:submit'
  | 'rectification:submit'
  | 'todo:update'
  | 'message:update'
  | 'review:save'
  | 'review:return-correction'
  | 'ai:recheck'
  | 'ai:adopt'
  | 'ai:reject'
  | 'report:generate'
  | 'report:review'
  | 'report:export'
  | 'report:archive'
  | 'report:view'
  | 'archive:view'
  | 'archive:download'
  | 'project:authorize-member'
  | 'ndt:film-create'
  | 'ndt:record-import'
  | 'ndt:submit'
  | 'ndt:report-upload'
  | 'knowledge:view'
  | 'knowledge:manage'
  | 'knowledge:task-retry'
  | 'knowledge:reindex'
  | 'admin:config'
  | 'admin:export'
  | 'audit:view'
  | 'fde:dashboard:view'
  | 'fde:ai-run:view-masked'
  | 'fde:ai-run:replay'
  | 'fde:feedback:view'
  | 'fde:feedback:triage'
  | 'fde:evaluation:view'
  | 'fde:evaluation:manage'
  | 'fde:evaluation:run'
  | 'fde:business-pack:view'
  | 'fde:business-pack:validate'
  | 'fde:capability-bundle:manage'
  | 'fde:release:view'
  | 'fde:release:submit'
  | 'fde:release:shadow'
  | 'fde:release:canary'
  | 'fde:release:rollback'
  | 'fde:ocr-quality:view'
  | 'fde:incident:manage'
  | 'fde:config:draft'

export type Project = {
  id: string
  code: string
  name: string
  type: string
  region: string
  ownerOrgName: string
  contractorOrgName: string
  ndtOrgName: string
  inspectionOrgName: string
  /** 施工起止（ISO 日期）。证书有效期是否覆盖施工期全靠它；2026-09-11 前没有录入口。 */
  constructionStart?: string | null
  plannedConstructionEnd?: string | null
  /** 审查插件（Jev 等）按工程选用；只影响之后新建的审查。没写表示沿用部署的旧白名单。 */
  reviewPlugins?: { jev?: { enabled: boolean } }
  businessPackId?: string
  businessPackVersion?: string
  domainType?: string
  businessPackSnapshotHash?: string
  status: ProjectStatus
  todoCount: number
  messageCount: number
  /** 待审核的加入申请数（项目列表才有） */
  pendingRegistrationCount?: number
  currentNodeId: number
  riskLevel?: '低' | '中' | '高'
  updatedAt: string
  revision?: number
  etag?: string
  actions: ActionCode[]
}

export type ProjectTreeNode = {
  handoffRevalidation?: 'current' | 'not_used' | 'requires_revalidation' | 'unavailable'
  id: string
  projectId: string
  nodeId: number
  code: string
  name: string
  groupName: string
  inspectionType: 'A' | 'B' | 'C' | 'C/B' | '需确认'
  status: NodeStatus
  fileCount: number
  requiredProgress: { done: number; total: number }
  requirementsSummary?: NodeRequirementsSummary
  actions: ActionCode[]
}

export type NodeDocumentRequirement = {
  id: string
  nodeId: number
  name: string
  requiredType: '必传' | '条件必传' | '可选'
  materialTypeCode?: string
  responsibleParty?: string
  applicability?: string
  note?: string
}

export type NodeRequirementMatch = NodeDocumentRequirement & {
  /** 映射表里写的资料内容（如「设计说明及管道特性表」），比 name 更具体 */
  fileContent?: string
  materialTypeName?: string
  /** 已挂到这一项的文件（总览里点文件名在线预览用） */
  matchedFiles?: { documentId: string; fileName: string; documentVersionId?: string | null }[]
  matchedLinkCount?: number
  matchedBindingCount: number
  matchedFileNames: string[]
  supportStatus?: string
  evidenceReviewStatus?: string
  confirmedLinkCount?: number
  pendingLinkCount?: number
  rejectedLinkCount?: number
  fulfilled: boolean
  bestConfidence?: number
  evidenceLinkIds?: string[]
  confirmedEvidenceLinkIds?: string[]
}

export type BusinessBlockingReason = {
  code?: string
  message?: string
  severity?: 'blocker' | 'warning' | string
  requirementId?: string
  requirementName?: string
  reportId?: string
  fieldName?: string
  actionKey?: string
  targetId?: string
  [key: string]: unknown
}

export type NodeRequirementsSummary = {
  requiredCount: number
  satisfiedCount: number
  missingCount: number
  progressPercent: number
  hasRequirementDetails: boolean
  requirements: NodeRequirementMatch[]
  missingRequirements: NodeRequirementMatch[]
}

export type DocumentAsset = {
  id: string
  projectId: string
  fileName: string
  fileType: string
  materialTypeCode?: string | null
  materialTypeName?: string | null
  materialCategory?: string | null
  /* 类别是**谁定的**（0817 第 2 条）。
     后端自动识别时给 autoClassification（带 reason，说明凭什么这么分）；
     人工改过之后 materialCategorySource 变成 'manual'。
     两者分不开的话，下次批量重跑自动分类会把人工改过的一把冲掉。 */
  materialCategorySource?: 'auto' | 'manual' | null
  autoClassification?: {
    materialCategory: string
    materialTypeCode: string
    materialTypeName: string
    matchedBy: 'fileName' | 'ocrText'
    reason: string
  } | null
  sourceOrgName: string
  uploaderName: string
  currentVersionId: string
  fileStatus: '草稿' | '已上传' | '已提交审批' | '已撤回' | '已替换' | '已作废'
  poolSubmissionStatus?: '未提交' | '已提交' | '已撤回' | null
  poolSubmittedAt?: string | null
  currentOcrStatus:
    | '待识别'
    | '未识别'
    | '排队中'
    | '识别中'
    | '已识别'
    | '抽取不完整'
    | '识别失败'
    | '人工修正'
  /** 识别失败的原因分类（后端 recognition_failure_category），只在识别失败时有 */
  ocrFailureReason?: string | null
  sliceStatus?: '未切片' | '待切片' | '已切片' | '切片失败'
  vectorStatus?: '未向量化' | '待向量化' | '已向量化' | '向量化失败'
  /** 文件本体是否已上传成功。false 表示只建了记录、内容未落盘，处理状态应显示「上传失败」。 */
  bodyUploaded?: boolean
  chunkCount?: number
  vectorCount?: number
  embeddingModel?: string
  ocrReadiness?: {
    schemaVersion: string
    status:
      | 'not_started'
      | 'queued'
      | 'processing'
      | 'ready'
      | 'incomplete'
      | 'inconsistent'
      | 'failed'
    artifactIntegrity: boolean
    sourceStatus?: string | null
    documentVersionId?: string | null
    parseResultId?: string | null
    fieldCount: number
    fragmentCount: number
    tableCount: number
    sealCount: number
    positionedEvidenceCount: number
    bboxCoverage: number
    blockingReasons: BusinessBlockingReason[]
    retryable: boolean
    finishedAt?: string | null
    providerReady?: boolean
    globalCapacityReady?: boolean
    cloudGrounded?: boolean
    outputTruncated?: boolean
    formalReadinessProfileAllowed?: boolean
    formalEvidenceReady?: boolean
    formalReadinessBlockingReasons?: BusinessBlockingReason[]
    providerMode?: string | null
    provider?: string | null
    model?: string | null
    costCny?: number
    providerWaitReason?: string | null
    lastHeartbeatAt?: string | null
  }
  bindings?: NodeFileBinding[]
  primaryBinding?: NodeFileBinding | null
  updatedAt: string
  actions: ActionCode[]
}

export type DocumentVersion = {
  id: string
  documentId: string
  versionNo: string
  /** 这一版实际上传的文件名。文档名保持不变（标识要稳），
      但替换之后要能看出这一版换进去的是哪个文件。 */
  fileName?: string
  hash: string
  fileSize: number
  uploaderName: string
  uploadTime: string
  isCurrent: boolean
}

export type NodeFileBinding = {
  id: string
  projectId: string
  nodeId: number
  requirementId?: string
  requirementName?: string
  documentId: string
  documentVersionId: string
  fileName: string
  versionNo: string
  usage: '原始提交' | '补正附件' | '整改说明' | '证明材料' | '监检资料' | '检测报告'
  sourceOrgName: string
  bindingStatus: '草稿挂载' | '已提交' | '需补正' | '已通过'
  boundAt: string
  /** 文件本体是否已上传成功。false 表示只建了记录、内容未落盘，不能提交。 */
  bodyUploaded?: boolean
  actions: ActionCode[]
}

export type EvidenceLink = {
  id: string
  revision?: number
  projectId?: string
  objectType?:
    | 'documentVersion'
    | 'extractedField'
    | 'knowledgeClause'
    | 'aiRun'
    | 'reviewOpinion'
    | 'nodeEvidenceLink'
  objectId?: string
  documentId?: string
  documentVersionId?: string
  fileName?: string
  pageNo?: number
  bbox?: number[]
  fieldName?: string
  quotedText?: string
  confidence?: number
  previewAvailable?: boolean
  previewUrl?: string
  sourceLocatorId?: string
  sourceRelativePath?: string
  standardRef?: string
  clauseNo?: string
  blockType?: string
  latex?: string
  caption?: string
  tableColumns?: string[]
  tableRows?: Array<Record<string, string>>
  tableHeaderReliable?: boolean
  nodeId?: number
  reviewPointId?: string
  supportStatus?: string
  matchedEvidenceItems?: string[]
  manualStatus?: 'pending' | 'confirmed' | 'rejected' | string
  manualStatusLabel?: string
  manualComment?: string
  scoreReasons?: string[]
  evidenceCoverage?: number
  formalEvidenceEligible?: boolean
  formalEvidenceFactCount?: number
  evidenceTier?: 'formal' | 'advisory' | string
  evidenceFacts?: Array<{
    targetCode?: string
    targetName?: string
    sourceEvidenceItem?: string
    quotedText?: string
    pageNo?: number
    bbox?: number[]
    confidence?: number
    fieldName?: string
    fieldId?: string
    formalEvidenceEligible?: boolean
  }>
}

export type EvidenceSelectionValidation = {
  schemaVersion?: string
  passed?: boolean
  acceptedEvidenceLinkIds?: string[]
  invalidEvidenceLinkIds?: string[]
  requiresEvidenceSelection?: boolean
  availableEvidenceLinkIds?: string[]
  confirmedNodeEvidenceCount?: number
  message?: string
  [key: string]: unknown
}

export type ReportEvidenceScope = {
  schemaVersion?: string
  source?: string
  nodeId?: number
  nodeIds?: number[]
  evidenceLinkIds?: string[]
  evidenceLinks?: EvidenceLink[]
  allowedEvidenceIds?: string[]
  confirmedCount?: number
  [key: string]: unknown
}

export type ReportEvidenceValidation = {
  schemaVersion?: string
  passed?: boolean
  evidenceCount?: number
  sourceValidation?: EvidenceSelectionValidation
  invalidEvidenceLinkIds?: string[]
  requiresEvidenceSelection?: boolean
  message?: string
  [key: string]: unknown
}

export type DispatchStatus = {
  ready?: boolean
  taskId?: string
  workflowId?: string
  reviewRunId?: string
  result?: unknown
  statusReason?: string
  [key: string]: unknown
}

export type ExtractedField = {
  id: string
  documentVersionId: string
  fieldName: string
  fieldValue: string
  pageNo?: number
  confidence: number
  reviewStatus: '未复核' | '已确认' | '已修正' | '低置信度' | '置信度未知'
  evidenceLinkId: string
}

export type AiReviewRun = {
  id: string
  projectId: string
  nodeId: number
  subject: string
  model: string
  promptVersion: string
  ruleVersion: string
  llmConversationId?: string
  promptAudit?: Record<string, unknown>
  llmMetadata?: Record<string, unknown>
  reasoningProcess?: string
  llmResultText?: string
  status: '推理中' | '待人工核验' | '完成' | '失败' | '已人工确认' | '已驳回' | '已取消'
  reviewMode?: 'formal' | 'gap_precheck'
  advisoryOnly?: boolean
  confidenceScale?: 'ratio'
  operationId?: string
  taskId?: string
  reviewRunId?: string
  previousNodeStatus?: string
  stateTransition?: {
    from?: string
    to?: string
    reason?: string
  }
  /** 证据被裁减过时出现。裁了什么必须让人看见，否则又是一次静默。 */
  evidenceBudget?: {
    truncated: boolean
    droppedNames: string[]
    keptVersionCount: number
    originalTokens?: number
    evidenceTokens?: number
    budgetTokens?: number
  }
  /** 仅失败时出现。后端把原始报错翻成人话，并回答「重跑有没有用」。 */
  failure?: {
    kind: 'orchestration' | 'model' | 'timeout' | 'material' | 'budget' | 'unknown'
    reason: string
    nextStep: string
    retryable: boolean
    detail: string
    /** false = 这次失败连原因都没落库，本身就是要修的问题 */
    detailRecorded: boolean
  }
  suggestion: {
    id: string
    result: '满足要求' | '需补正' | '不适用' | '需人工确认' | '证据不足'
    opinionDraft: string
    /** P9 R2：opinionDraft 取自哪里（grounded_finding / deterministic_result / downgraded_summary / empty）。 */
    opinionSource?: string
    deterministicResult?: string | null
    primaryResult?: string | null
    decisionSource?: 'jev' | 'jev_unavailable' | 'rule_engine'
    /** Jev 只作提示：未问 Jev 时不下发；disagreementCount 是与规则结论不一致的原子项数。 */
    jevHint?: {
      status?: string
      disagreementCount?: number
      opinionResult?: string | null
      /** 证书事实原文核对的可疑项，如「安装（施工）单位许可证·有效期截止日=2024-09-07」。 */
      factCheckStatus?: string
      factSuspects?: string[]
    }
    confidence: number
    manualConfirmItems: string[]
  }
  /**
   * 已落库的审查发现（守卫处理后的最终稿）。监检面板必须直接读它：
   * 2026-09-06 登录实测，面板曾只从 llmResultText 解析发现，67 次完成运行里
   * 47 次文本为空或不是 findings JSON，监检人员看到的是"零发现 + 一句模板"。
   */
  findings?: Array<Record<string, unknown>>
  /** P8 H4：修复与升级都失败的分片；非空时结果只覆盖部分证据。 */
  failedEvidenceShardIds?: string[]
  evidenceCoverage?: {
    expectedShardCount?: number
    completedShardCount?: number
    failedShardCount?: number
    coveragePassed?: boolean
  }
  evidenceLinks: EvidenceLink[]
  createdAt?: string
  updatedAt?: string
  finishedAt?: string
}

export type AiReviewDisplay = {
  conclusion: string
  outputText: string
  failed: boolean
}

/**
 * The suggestion is created when a run is queued, so it is not evidence of a completed model
 * response. Failed runs must always prefer their normalized failure reason over that placeholder.
 */
export const selectAiReviewDisplay = (
  run?: Pick<AiReviewRun, 'status' | 'failure' | 'llmResultText' | 'llmMetadata' | 'suggestion'>,
  waiting = false
): AiReviewDisplay => {
  const failureReason = String(run?.failure?.reason || '').trim()
  if (run?.status === '失败') {
    const text = failureReason || 'AI 复核失败，未产出模型输出。'
    return { conclusion: text, outputText: text, failed: true }
  }

  const metadata = run?.llmMetadata
  const metadataOutput = ['resultText', 'answer', 'content']
    .map((key) => metadata?.[key])
    .find(
      (value) => (typeof value === 'string' && value.trim()) || (value && typeof value === 'object')
    )
  const metadataText =
    typeof metadataOutput === 'string'
      ? metadataOutput.trim()
      : metadataOutput && typeof metadataOutput === 'object'
        ? JSON.stringify(metadataOutput, null, 2)
        : ''
  const outputText =
    String(run?.llmResultText || '').trim() ||
    metadataText ||
    String(run?.suggestion?.opinionDraft || '').trim() ||
    (waiting ? '正在等待模型输出。' : '暂无模型输出。')
  return {
    conclusion: String(run?.suggestion?.result || '待判定'),
    outputText,
    failed: false
  }
}

export type ProjectRegistrationDrawerState<T> = {
  visible: boolean
  target?: T
}

/** The drawer is only meaningful while the current backend context grants this capability. */
export const projectRegistrationDrawerStateFor = <T>(
  canManageRegistration: boolean,
  target?: T
): ProjectRegistrationDrawerState<T> =>
  canManageRegistration && target
    ? { visible: true, target }
    : { visible: false, target: undefined }

export type UploadProcessingStatus = '排队中' | '等待派发' | '需重试'

export type UploadCompletionDispatch = {
  documentId?: string
  documentVersionId?: string
  taskId?: string
  status?: 'dispatched' | 'dispatch_deferred' | 'dispatch_failed' | string
  retryable?: boolean
  errorCode?: string
  statusReason?: string
  statePersistence?: 'pending' | string
}

export type UploadCompletionWarning = {
  stage?: string
  status?: string
  errorCode?: string
}

export type UploadCompletionPresentation = {
  tone: 'success' | 'warning'
  message: string
  resetSelection: boolean
}

/**
 * Upload completion makes file records durable before it dispatches OCR/indexing. A dispatch
 * warning must not be presented as an all-clear queue success; selected files must still clear
 * because re-uploading a durable file would create a duplicate.
 */
export const uploadCompletionPresentationFor = (payload: {
  fileCount?: number
  processingStatus?: UploadProcessingStatus | string
  completionWarnings?: UploadCompletionWarning[]
  queuedTasks?: UploadCompletionDispatch[]
}): UploadCompletionPresentation => {
  const fileCount = Number(payload.fileCount || 0)
  const fileLabel = `${fileCount} 个文件`
  const dispatchFailed = (payload.queuedTasks || []).some(
    (task) => task.status === 'dispatch_failed'
  )
  const hasWarnings = Boolean(payload.completionWarnings?.length)
  const processingStatus = String(payload.processingStatus || '')

  if (processingStatus === '需重试' || dispatchFailed) {
    return {
      tone: 'warning',
      message: '文件已保存，不用重新上传；但文字识别没有启动，请联系项目管理员处理。',
      resetSelection: true
    }
  }
  if (hasWarnings) {
    return {
      tone: 'warning',
      message: '文件已保存，不用重新上传；但文字识别没有启动，请联系项目管理员处理。',
      resetSelection: true
    }
  }
  if (processingStatus === '等待派发') {
    return {
      tone: 'warning',
      message: `${fileLabel}已保存，不用重新上传；文字识别还没有开始，如果长时间没有进展，请联系项目管理员。`,
      resetSelection: true
    }
  }
  return {
    tone: 'success',
    message: `已上传 ${fileLabel}，正在排队识别文字`,
    resetSelection: true
  }
}

export type NodeBusinessBasis = {
  ruleId: string
  ruleName: string
  ruleKey?: string
  ruleVersion?: string
  sourceDocument?: string
  sourceSequence?: number | string
  businessModule?: string
  inspectionCategory?: string
  inspectionItem?: string
  inspectionClass?: string
  reviewClass?: string
  criteria?: string
  checkMethod?: string
  witnessText?: string
  materialTypeCodes?: string[]
  toolIds?: string[]
  /** 业务包的工具目录：把 T01/T07 这类编号翻译成业务语言（X-4） */
  toolCatalog?: Array<{ id: string; name: string; capability: string }>
  referencedStandards?: Array<{
    reference: string
    file?: string
    fileName?: string
    knowledgeFileId?: string
    sourceRelativePath?: string
    previewAvailable?: boolean
    previewUrl?: string
  }>
  aiExecution?: {
    schemaVersion?: string
    sourceFields?: Record<string, unknown>
    requiredEvidence?: string[]
    extractionTargets?: string[]
    verificationSteps?: string[]
    acceptanceCriteria?: string[]
    humanConfirmation?: string[]
    promptContext?: string
  }
}

export type ReviewOpinion = {
  id: string
  projectId: string
  nodeId: number
  result: '满足要求' | '需补正' | '不适用' | '证据不足'
  opinion: string
  evidenceLinkIds: string[]
  readinessSnapshot?: NodeEvidenceReadiness
  evidenceValidation?: EvidenceSelectionValidation
  businessRuleVersion?: string
  requiresEvidenceSelection?: boolean
  reviewerName: string
  aiRunId?: string | null
  aiSuggestedResult?: string | null
  overriddenFromAi?: boolean
  createdAt: string
}

export type RectificationItem = {
  id: string
  projectId: string
  nodeId: number
  status: '待反馈' | '已反馈' | '已关闭' | string
  comment: string
  createdAt: string
  bindingIds?: string[]
  feedbackAt?: string
  feedbackByName?: string
  /** P12 F1：由哪条 AI 发现触发的退回。 */
  sourceFindingIds?: string[]
  suggestedAction?: string | null
  aiRunId?: string | null
}

export type ReportVersion = {
  id: string
  projectId: string
  reportNo: string
  versionNo: string
  title: string
  status: '草稿' | '复核中' | '复核完成' | '待签发' | '已签发' | '已归档'
  scope: 'currentNode' | 'project'
  nodeIds: number[]
  generatedAt: string
  revision?: number
  etag?: string
  updatedAt?: string
  reviewerName?: string
  previewUrl?: string
  exportUrl?: string
  sourceReviewOpinionId?: string
  evidenceScope?: ReportEvidenceScope
  evidenceValidation?: ReportEvidenceValidation
  actions: ActionCode[]
}

export type NdtReportReadiness = {
  reportId?: string
  documentId?: string
  documentVersionId?: string
  ocrStatus?: DocumentAsset['currentOcrStatus'] | string | null
  fieldCount?: number
  bboxFieldCount?: number
  method?: NdtFilm['method'] | string | null
  passed?: boolean
  blockingReasons?: BusinessBlockingReason[]
  warnings?: BusinessBlockingReason[]
  [key: string]: unknown
}

export type NdtSubmissionReadiness = {
  schemaVersion?: string
  passed?: boolean
  reports?: NdtReportReadiness[]
  blockingReasons?: BusinessBlockingReason[]
  [key: string]: unknown
}

export type ArchiveItem = {
  id: string
  projectId?: string
  name: string
  type: 'document' | 'report' | 'evidence'
  nodeId?: number
  sourceOrgName?: string
  status?: string
  updatedAt: string
  downloadUrl?: string
}

export type ExportTask = {
  id: string
  projectId?: string
  reportId?: string
  reportRevision?: number
  nodeId?: number
  exportType: 'report' | 'archive-package' | 'evidence-package' | 'document' | 'config-package'
  status: '排队中' | '生成中' | '可下载' | '失败' | '已过期'
  progress: number
  fileName: string
  fileSize?: number
  downloadUrl?: string
  createdAt: string
  finishedAt?: string
  expiresAt?: string
  errorMessage?: string
  manifest?: Record<string, unknown>
  manifestHash?: string
}

export type NdtFilm = {
  id: string
  projectId: string
  nodeId?: number
  filmNo: string
  weldNo: string
  pipelineNo?: string
  reportNo?: string
  entrustNo?: string
  filmPackageNo?: string
  imageFileName?: string
  method: 'RT' | 'UT' | 'MT' | 'PT'
  testDate?: string
  detectionRatio?: string
  standardCode?: string
  imageQualityIndicator?: string
  sensitivity?: string
  density?: string
  geometricUnsharpness?: string
  evaluationLevel?: string
  defectCode?: string
  defectLocation?: string
  evaluatorName?: string
  reviewerName?: string
  status: '草稿' | '待提交' | '待审查' | '需补正' | '已通过'
  actions: ActionCode[]
}

export type NdtRecord = {
  id: string
  projectId: string
  nodeId: number
  recordNo: string
  filmId?: string
  reportId?: string
  weldNo: string
  pipelineNo?: string
  entrustNo?: string
  reportNo?: string
  techniqueNo?: string
  equipmentNo?: string
  personnelCertificateNo?: string
  detectionRatio?: string
  standardCode?: string
  method: NdtFilm['method']
  testDate: string
  evaluatorName: string
  reviewerName?: string
  result: '合格' | '不合格' | '待复核'
  evaluationLevel?: string
  signatureStatus?: string
  stampStatus?: string
  sampleStatus: '未抽查' | '已抽查' | '需复核'
  conclusion?: string
  importedAt: string
  actions: ActionCode[]
}

export type NdtReport = {
  id: string
  projectId: string
  reportNo: string
  method: NdtFilm['method']
  fileId: string
  relatedFilmIds: string[]
  entrustNo?: string
  detectionRatio?: string
  standardCode?: string
  evaluatorName?: string
  reviewerName?: string
  status: NdtFilm['status']
  conclusion?: string
  uploadedAt: string
  actions: ActionCode[]
}

export type NdtFeedback = {
  id: string
  projectId: string
  nodeId: number
  title: string
  description: string
  status: '待反馈' | '已反馈' | '已关闭'
  relatedReportIds: string[]
  relatedFilmIds: string[]
  createdAt: string
  deadline?: string
}

export type TodoItem = {
  id: string
  title: string
  projectId: string
  nodeId?: number
  targetType:
    | 'node'
    | 'document'
    | 'submission'
    | 'rectification'
    | 'report'
    | 'knowledgeTask'
    | 'ndt_feedback'
    | 'project'
  targetId: string
  /** 2026-11-04 起：待办是哪类事、投递给哪个角色（libs/notifications）。 */
  kind?: string
  assigneeRole?: RoleCode
  closeReason?: string
  status: '待处理' | '处理中' | '已完成' | '已延期' | '已关闭'
  priority: '低' | '中' | '高'
  deadline?: string
  assigneeName?: string
  completedAt?: string
  deferredUntil?: string
  updatedAt?: string
  revision?: number
  etag?: string
  actions: ActionCode[]
}

export type MessageItem = {
  id: string
  title: string
  content: string
  projectId?: string
  targetType?: TodoItem['targetType']
  targetId?: string
  nodeId?: number
  kind?: string
  /** 当前用户自己的已读状态：已读按人记，不再是全项目一个标记。 */
  read: boolean
  createdAt: string
  readAt?: string
  updatedAt?: string
  revision?: number
  etag?: string
}

export type SearchResult = {
  type:
    | 'project'
    | 'node'
    | 'document'
    | 'report'
    | 'standard'
    | 'rule'
    | 'user'
    | 'organization'
    | 'audit_event'
    | 'knowledge_file'
    | 'knowledge_task'
    | 'review_run'
    | 'ocr_run'
    | 'incident'
  id: string
  title: string
  description: string
  route: string
  highlights: string[]
  status?: string
  updatedAt?: string
  breadcrumb?: string
}

export type OperationArea = 'admin' | 'knowledge' | 'fde' | 'workbench'

export type RuntimeUiContext = {
  environment: string
  strictProduction: boolean
  demoDataAllowed: boolean
  buildVersion: string
  release: {
    releaseId: string
    gitSha: string
    backendDigest?: string | null
    frontendAssetHash?: string | null
    rulesHash?: string | null
    businessPackHash?: string | null
    materialMappingHash?: string | null
    manifestHash?: string | null
  }
  serverTime: string
  support: {
    label: string
    email?: string | null
    phone?: string | null
    url?: string | null
  }
}

export type OperationsOverview = {
  area: OperationArea
  scope: {
    role: RoleCode
    projectId?: string | null
  }
  totals: Record<string, number>
  metrics: Array<{
    key: string
    label: string
    value: number
    route?: string
  }>
  attentionItems: Array<{
    id: string
    type: string
    severity: 'info' | 'warning' | 'danger' | string
    title: string
    summary: string
    route?: string
    updatedAt?: string
  }>
  dataAsOf: string
  generatedAt: string
}

export type OperationTask = {
  id: string
  area: OperationArea
  projectId?: string | null
  taskType: string
  status: string
  statusCode?:
    | 'queued'
    | 'running'
    | 'retrying'
    | 'waiting_human'
    | 'cancel_requested'
    | 'cancelled'
    | 'succeeded'
    | 'failed'
    | 'partial'
    | 'blocked'
    | 'unknown'
  displayStatus?: string
  progress: number
  operationId?: string | null
  targetId?: string | null
  targetLabel: string
  errorSummary?: string | null
  createdAt?: string | null
  updatedAt?: string | null
  actions: Array<'retry' | 'cancel' | 'replay' | 'rerun' | string>
  route?: string | null
  parentTaskId?: string | null
  pipelineRunId?: string | null
  stage?: string | null
  stageLabel?: string | null
  queuePosition?: number | null
  attempt?: number
  elapsedSeconds?: number | null
  engineStatus?: Record<string, unknown>
  blockingReasons?: Array<{ code?: string; message?: string; [key: string]: unknown }>
  recommendedAction?: string | null
  providerMode?: string | null
  provider?: string | null
  model?: string | null
  providerWaitReason?: string | null
  providerCallCount?: number
  callCount?: number
  costCny?: number
  budgetUsed?: number
  pageProgress?: {
    completed?: number
    total?: number
    currentPage?: number | null
    status?: string
  }
  lastHeartbeatAt?: string | null
  retryFromPage?: number | null
}

export type ImpactPreview<TImpact extends Record<string, unknown> = Record<string, unknown>> = {
  previewId: string
  kind: string
  generatedAt: string
  expiresAt: string
  impact: TImpact
}

export type WorkbenchContextPayload = {
  project: Project
  role: RoleCode
  currentNodeId: number
  /** 由服务端按项目负责人授权计算，不能从 inspection 角色推断。 */
  canManageRegistration: boolean
  topbar: {
    todoCount: number
    messageCount: number
    statusText: string
    projectSwitcherEnabled: boolean
  }
  actions: ActionCode[]
}

export type WorkbenchSummaryPayload = {
  metrics: Array<{
    key: string
    label: string
    value: string | number
    tone?: 'blue' | 'green' | 'orange' | 'red' | 'gray'
  }>
  todos: TodoItem[]
  messages: MessageItem[]
  /** 当前用户的未读消息总数（messages 只带前 5 条，不能拿它数）。 */
  messageUnreadCount?: number
  updatedAt: string
}

export type NodePackagePayload = {
  node: ProjectTreeNode
  businessBasis?: NodeBusinessBasis
  requirements: NodeDocumentRequirement[]
  evidenceReadiness?: NodeEvidenceReadiness
  nodeEvidenceLinks?: EvidenceLink[]
  bindings: NodeFileBinding[]
  projectFiles: DocumentAsset[]
  availableVersions: DocumentVersion[]
  extractedFields: ExtractedField[]
  reviewOpinions: ReviewOpinion[]
  rectifications: RectificationItem[]
  aiRuns: AiReviewRun[]
  projectAnalysis?: {
    run: {
      projectAnalysisRunId: string
      projectId?: string
      status?: string
      phase: string
      includedNodeCount?: number
      uniqueFileCount?: number
      fileReferenceCount?: number
      estimatedInputTokens?: number
      preparedNodeCount?: number
      loadedFileCount?: number
      totalFindingCount?: number
      validatedFindingCount?: number
      persistedNodeCount?: number
      progressMode?: 'determinate' | 'indeterminate'
      percent?: number
      queueTaskId?: string | null
      lastHeartbeatAt?: string | null
      errorCode?: string | null
      errorMessage?: string | null
      failedFromPhase?: string | null
      statusReconciledFrom?: string | null
      createdAt?: string
      updatedAt?: string
      finishedAt?: string | null
    }
    nodeReview?: {
      id?: string
      reviewRunId?: string
      projectAnalysisRunId?: string
      triggerType?: string
      reviewResult?: string
      status?: string
      currentStep?: string
      findingDrafts?: Array<Record<string, unknown>>
      createdAt?: string
      updatedAt?: string
      finishedAt?: string
    } | null
  } | null
  /* 自动审核状态（0817 第 3 条）。每个状态都带 reason——
     说不出理由的状态标签，和没有标签一样没用。 */
  autoReviewStatus?: {
    status: string
    reason: string
    source: 'none' | 'auto' | 'human'
    overriddenAutoConclusion: string
  }
  /* AI 回复和人工回复排在同一条线上。分在两个列表里的话，
     监检要自己按时间对一遍，而人一旦要自己对时间就一定会对错。 */
  reviewTimeline?: Array<{
    type: 'aiRun' | 'humanOpinion' | 'rectification'
    actor: 'ai' | 'human'
    at: string
    title: string
    summary: string
    conclusion?: string
    operator?: string
    overrides?: string
    refId?: string
  }>
  actions: ActionCode[]
}

export type InspectionAuditItemKey =
  | 'submission'
  | 'ocr'
  | 'evidence'
  | 'ai_review'
  | 'human_review'
  | 'report'
  | 'archive'

export type InspectionAuditItemStatus =
  | 'not_started'
  | 'in_progress'
  | 'needs_attention'
  | 'failed'
  | 'completed'

export type InspectionAuditSourceRef = {
  type: string
  id: string
  status?: string | null
}

export type InspectionAuditIssue = {
  code: string
  message: string
}

export type InspectionAuditItem = {
  key: InspectionAuditItemKey
  label: string
  status: InspectionAuditItemStatus
  statusLabel: string
  metric: string
  summary: string
  issueCount: number
  issues: InspectionAuditIssue[]
  updatedAt?: string | null
  relationStatus?: 'linked' | 'unlinked_legacy'
  sourceRefs: InspectionAuditSourceRef[]
  availableActions: ActionCode[]
}

/** 节点级结论（后端 libs/inspection_node_conclusion.py）：按工位分组的总览用。 */
export type InspectionNodeConclusionGroup =
  | 'failed'
  | 'needs_materials'
  | 'needs_human'
  | 'passed'
  | 'not_started'

export type InspectionNodeConclusion = {
  group: InspectionNodeConclusionGroup
  /** 人工已给结论（满足要求 / 需补正）；false 表示只是 AI 判定，待监检确认 */
  confirmed: boolean
  notApplicable?: boolean
  runState?: 'running' | 'failed' | null
  reviewRunId?: string | null
  humanResult?: string | null
  atomicCounts?: Record<string, number>
  reason?: {
    atomicCheckId?: string
    result?: string
    reasonCode?: string | null
    checkCodes?: string[]
    humanOpinion?: string | null
  } | null
}

export type InspectionStation = {
  stationId: string
  stationName: string
  nodeIds: number[]
}

export type InspectionAuditOverviewNode = {
  node: ProjectTreeNode
  items: InspectionAuditItem[]
  conclusion?: InspectionNodeConclusion | null
  latestActivityAt?: string | null
}

export type InspectionAuditOverviewPayload = {
  schemaVersion: 'InspectionAuditOverview@1.0.0' | string
  project: Project
  summary: Record<InspectionAuditItemStatus, number> & {
    nodeCount: number
  }
  stations?: InspectionStation[]
  items: InspectionAuditOverviewNode[]
  page: number
  pageSize: number
  total: number
  dataAsOf: string
}

export type InspectionSubmittedDocument = {
  documentId: string
  submissionId: string
  submissionType: 'project' | 'document' | 'ndt-material' | string
  fileName: string
  fileType: string
  materialTypeCode?: string | null
  materialTypeName?: string | null
  materialCategory?: string | null
  sourceOrgName: string
  submitterName: string
  reviewStatus: '待审查' | '需补正' | '已重新提交' | '已通过' | '部分待审' | string
  submittedAt: string
  submittedBindings: NodeFileBinding[]
  currentOcrStatus: DocumentAsset['currentOcrStatus']
  ocrReadiness?: DocumentAsset['ocrReadiness']
}

export type InspectionSubmittedDocumentsPayload = {
  schemaVersion: 'InspectionSubmittedDocuments@1.0.0' | string
  items: InspectionSubmittedDocument[]
  page: number
  pageSize: number
  total: number
  dataAsOf: string
}

export type InspectionAuditWorkspacePayload = {
  schemaVersion: 'InspectionAuditWorkspace@1.0.0' | string
  project: Project
  node: ProjectTreeNode
  items: InspectionAuditItem[]
  conclusion?: InspectionNodeConclusion | null
  content: {
    submission: Record<string, unknown>
    ocr: Record<string, unknown>
    evidence: Record<string, unknown>
    aiReview: Record<string, unknown>
    humanReview: Record<string, unknown>
    report: Record<string, unknown>
    archive: Record<string, unknown>
  }
  dataAsOf: string
}

export type NodeEvidenceReadiness = {
  schemaVersion: string
  hasReviewPoints: boolean
  requiredCount: number
  satisfiedCount: number
  missingCount: number
  pendingCount?: number
  rejectedCount?: number
  progressPercent: number
  readyForAi: boolean
  readyForAiFormal?: boolean
  readyForGapPrecheck?: boolean
  availableReviewModes?: Array<'formal' | 'gap_precheck'>
  recommendedAction?: 'run_formal_review' | 'run_gap_precheck' | 'configure_review_points' | string
  blockingReasons?: BusinessBlockingReason[]
  evidenceReviewComplete?: boolean
  requirements: NodeRequirementMatch[]
  missingRequirements: NodeRequirementMatch[]
  nodeEvidenceLinks: EvidenceLink[]
  advisoryEvidenceLinks?: EvidenceLink[]
  advisoryEvidenceCount?: number
  inputDocumentVersionIds: string[]
  supportingDocumentCount: number
}

export type MockMutationResult = {
  id: string
  objectType: string
  objectId: string
  nextStatus?: string
  changed: Array<{ field: string; before?: unknown; after: unknown }>
  todoDelta?: number
  messageDelta?: number
  auditLogId: string
  affectedIds?: string[]
}
