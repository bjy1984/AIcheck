import type { AiReviewRun, InspectionAuditItem, NodePackagePayload } from '@/types/aicheck'

import {
  friendlyCheckCode,
  friendlyCheckReason,
  friendlyEnumValue,
  friendlyEvidenceIssue,
  friendlyModelAlias
} from './components/auditLabels'

export const workbenchReviewSectionOrder = ['ai_review', 'human_review'] as const

export const inspectionReviewDirectoryItems = (items: InspectionAuditItem[]) => {
  const byKey = new Map(items.map((item) => [item.key, item]))
  return workbenchReviewSectionOrder
    .map((key) => byKey.get(key))
    .filter((item): item is InspectionAuditItem => Boolean(item))
}

type ProjectAnalysisView = NonNullable<NodePackagePayload['projectAnalysis']>

/** 一条被引用的标准条款：标准名 / 章节 / 条款号 / 原文 / 页码。 */
export type WorkbenchAiClauseRef = {
  clauseId: string
  standard: string
  /** 标准号，例如 TSG Z6002—2010。 */
  standardCode: string
  /**
   * 这条引用是什么：登记过版本的标准条款、本工程上传的资料原文，还是版本没登记的标准。
   * 检索包里三样都有，一律印成「标准条款」会让监检把施工方案当规范要求
   * （2026-09-13 线上审计：296 条引用里 127 条没有标准号）。
   */
  sourceKind: 'standard' | 'document' | 'unregistered_standard'
  section: string
  clauseNo: string
  text: string
  pageNo: number | null
  /** 该版本已被取代时的提示：新版号、施行日、差异摘要。 */
  superseded: { supersededBy: string; effectiveFrom: string; note: string } | null
}

export type WorkbenchAiFinding = {
  id: string
  typeLabel: string
  severity: string
  severityLabel: string
  title: string
  description: string
  confidence?: number
  evidenceCount: number
  ruleCount: number
  /** 模型引用的标准条款（后端按 kbRefs.clauseIds 解析出的原文）。 */
  clauseRefs: WorkbenchAiClauseRef[]
  evidenceRefs: Array<Record<string, unknown>>
  ruleRefs: Array<Record<string, unknown>>
  /** 以下为 P9 R1 契约字段；旧路径（自由文本解析）没有，按"通过守卫、无待核对项"处理。 */
  findingType?: string
  groundingStatus?: string
  /** 已翻译成监检能读的"待核对句"，原始 {claim, reason} 在 rawUnsupportedClaims。 */
  unsupportedClaims?: string[]
  rawUnsupportedClaims?: Array<{ claim: string; reason: string }>
  suggestedAction?: string
  actionLabel?: string
  modelTitle?: string
  modelDescription?: string
  unverified?: boolean
  policyPending?: boolean
  policyName?: string
}

export type WorkbenchEvidenceGroup = {
  fileId: string
  fileName: string
  pages: number[]
  quotes: string[]
}

/** 同一文件的多条引用合成一组：文件名只出现一次，引用原文列在下面，页码去重。 */
export const workbenchEvidenceGroups = (
  refs: Array<Record<string, unknown>>
): WorkbenchEvidenceGroup[] => {
  const groups = new Map<string, WorkbenchEvidenceGroup>()
  refs.forEach((ref) => {
    const fileId = String(ref.fileId || ref.documentId || '')
    const fileName = String(ref.fileName || fileId || '证据文件')
    const key = fileId || fileName
    const group = groups.get(key) || { fileId, fileName, pages: [], quotes: [] }
    const pageNo = Number(ref.pageNo)
    if (Number.isFinite(pageNo) && pageNo > 0 && !group.pages.includes(pageNo))
      group.pages.push(pageNo)
    const quote = String(ref.quotedText || '')
      .replace(/\s+/g, ' ')
      .trim()
    if (quote && !group.quotes.includes(quote)) group.quotes.push(quote)
    groups.set(key, group)
  })
  return [...groups.values()].map((group) => ({
    ...group,
    pages: [...group.pages].sort((a, b) => a - b)
  }))
}

const SEVERITY_TONES: Record<string, 'gray' | 'blue' | 'orange' | 'red'> = {
  low: 'gray',
  medium: 'blue',
  high: 'orange',
  critical: 'red'
}
const SEVERITY_TAGS: Record<string, string> = {
  low: '提示',
  medium: '一般',
  high: '重要',
  critical: '严重'
}

const CERT_RESULT_WORDS: Record<string, string> = {
  passed: '核验通过',
  failed: '核验未通过',
  evidence_insufficient: '证据不足',
  human_review_required: '需人工确认',
  not_applicable: '不适用'
}

/**
 * 旧 run 里模型把字段名和枚举值原样写进了发现文案（"certificateVerification.result为passed"），
 * 提示词已改，但已落库的文案不会重跑；展示层按业务语言改写，监检人员不必认字段名。
 */
export const humanizeFindingText = (text: string) =>
  String(text || '')
    .replace(
      /certificateVerification(?:\.result)?\s*(?:为|=|:|：|是)\s*[「"']?([a-z_]+)[」"']?/gi,
      (_match, value: string) =>
        `服务端证照核验结论为「${CERT_RESULT_WORDS[value.toLowerCase()] || value}」`
    )
    .replace(/certificateVerification\.result/g, '证照核验结论')
    .replace(/certificateVerification/g, '证照核验')
    .replace(/\bevidence_insufficient\b/g, '证据不足')

export const workbenchFindingDisplay = (finding: WorkbenchAiFinding) => ({
  id: finding.id,
  title: humanizeFindingText(finding.title),
  description: humanizeFindingText(finding.description),
  evidenceCount: finding.evidenceCount,
  ruleCount: finding.ruleCount,
  clauseRefs: finding.clauseRefs,
  evidenceRefs: finding.evidenceRefs,
  ruleRefs: finding.ruleRefs,
  severityTag: SEVERITY_TAGS[finding.severity] || finding.severityLabel || '',
  severityTone: SEVERITY_TONES[finding.severity] || 'gray',
  confidencePercent:
    typeof finding.confidence === 'number' ? Math.round(finding.confidence * 100) : undefined,
  evidenceGroups: workbenchEvidenceGroups(finding.evidenceRefs)
})

export type WorkbenchCertificateVerification = {
  result: string
  certificateType: string
  period: { start?: string | null; end?: string | null; referenceDate?: string | null }
  certificates: Array<{
    label: string
    holder: string
    certificateNo: string
    validFrom: string
    validUntil: string
    scopes: string[]
    result: string
    /** 公示平台（CNSE）查询结果：查到并一致 / 查不到 / 没查成（平台故障、限流、超时）。 */
    platform: {
      outcome: string
      label: string
      tone: 'green' | 'orange' | 'gray' | 'red'
      detail: string
      queriedAt: string
    } | null
  }>
  warnings: string[]
}

/** 平台查询结果 → 人话。outcome 取值见 certificate_platform_verify。 */
const PLATFORM_OUTCOMES: Record<
  string,
  { label: string; tone: 'green' | 'orange' | 'gray' | 'red' }
> = {
  verified_match: { label: '平台已核验一致', tone: 'green' },
  verified_mismatch: { label: '与平台登记不一致', tone: 'red' },
  not_found: { label: '平台查无此证', tone: 'orange' },
  unable_to_verify: { label: '平台未能核验', tone: 'gray' }
}

/** 平台故障码 → 人话；这些是链路问题，不是证书问题，别让人以为证有问题。 */
const PLATFORM_ERRORS: Record<string, string> = {
  CnseRequestError: '平台请求失败（验证码接口超时或限流）',
  CnseProtocolError: '平台返回格式异常',
  CnseCaptchaError: '平台滑块校验未通过',
  license_list_failed: '平台没返回完整证书清单',
  license_list_not_attempted: '未向平台取证书清单'
}

const platformView = (raw: unknown) => {
  if (!raw || typeof raw !== 'object') return null
  const block = raw as Record<string, unknown>
  const outcome = String(block.outcome || '')
  if (!outcome) return null
  const meta = PLATFORM_OUTCOMES[outcome] || { label: outcome, tone: 'gray' as const }
  const error = String(block.platformError || '')
  const detail =
    (error && (PLATFORM_ERRORS[error] || error)) ||
    String(block.comment || '') ||
    (outcome === 'verified_match' ? '有效期与合格项目以平台登记为准' : '')
  return {
    outcome,
    label: meta.label,
    tone: meta.tone,
    detail,
    queriedAt: String(block.queriedAt || '')
  }
}

/** 服务端 certificateVerification 块 → 展示模型；不是对象或没有证书条目时返回 undefined。 */
export const workbenchCertificateVerification = (
  raw: unknown
): WorkbenchCertificateVerification | undefined => {
  if (!raw || typeof raw !== 'object') return undefined
  const block = raw as Record<string, unknown>
  const period = (block.period && typeof block.period === 'object' ? block.period : {}) as Record<
    string,
    unknown
  >
  const certificates = Array.isArray(block.certificates) ? block.certificates : []
  const text = (value: unknown) => (value === null || value === undefined ? '' : String(value))
  return {
    result: text(block.result),
    certificateType: text(block.certificateType),
    period: {
      start: text(period.start) || null,
      end: text(period.end) || null,
      referenceDate: text(period.referenceDate) || null
    },
    certificates: certificates
      .filter((item): item is Record<string, unknown> => !!item && typeof item === 'object')
      .map((item) => ({
        label: text(item.label),
        holder: text(item.holder),
        certificateNo: text(item.certificateNo),
        validFrom: text(item.validFrom),
        validUntil: text(item.validUntil),
        scopes: Array.isArray(item.scopes) ? item.scopes.map(text) : [],
        result: text(item.result),
        platform: platformView(item.platformVerification)
      })),
    warnings: Array.isArray(block.warnings) ? block.warnings.map(text) : []
  }
}

export type WorkbenchAiUnscoredField = {
  fieldName: string
  documentVersionId: string
  documentId: string
  quotedText: string
  humanCorrected: boolean
}

export type WorkbenchAiUnscoredFact = {
  factId: string
  label: string
  value: string
  documentVersionId: string
  /** 没有抽取字段时的确认路径（如 designDocument.designSealOrganization）。 */
  factPath: string
  fields: WorkbenchAiUnscoredField[]
}

/** 业务工具留下的一条检查：通过否、期望、实际。 */
export type WorkbenchAiCheckItem = {
  tool: string
  code: string
  label: string
  passed: boolean
  expected: string
  actual: string
  missing: boolean
  /** 这一条查不出来、要人定（如标准在官方平台查不到状态），不是不符合。 */
  humanReview?: boolean
  reason?: string
}

/** 一条事实引用的证据原文。 */
export type WorkbenchAiFactEvidence = {
  evidenceRefId: string
  documentVersionId: string
  /** 有它才能点开原文件定位到这一页。 */
  documentId: string
  fileName: string
  pageNo: number | null
  quotedText: string
  /** cnse_platform：公示平台登记原文；其余为 OCR 抽取。 */
  source: string
  confidence: number | null
  confidenceUnavailable: boolean
  humanCorrected: boolean
}

/** 锚定门核过的一条事实，通过项也带。 */
export type WorkbenchAiGroundedFact = {
  factId: string
  label: string
  value: string
  scored: boolean
  /** 公示平台核到并一致：这条事实是登记原文，不是 OCR 读出来的。 */
  platformVerified: boolean
  evidence: WorkbenchAiFactEvidence[]
}

export type WorkbenchJevPersonChoice = { person: string; choice: string; confidence: number }

const jevPersonChoices = (rows: unknown): WorkbenchJevPersonChoice[] | undefined =>
  Array.isArray(rows)
    ? rows
        .filter((item): item is Record<string, unknown> =>
          Boolean(item && typeof item === 'object' && !Array.isArray(item))
        )
        .map((item) => ({
          person: String(item.person || ''),
          choice: String(item.choice || ''),
          confidence: Number(item.confidence || 0)
        }))
    : undefined

const jevHintOf = (raw: unknown): WorkbenchAiCheckOutcome['jevHint'] => {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined
  const hint = raw as Record<string, unknown>
  if (!hint.choice || typeof hint.confidence !== 'number') return undefined
  const perPerson = jevPersonChoices(hint.perPerson)
  return {
    choice: String(hint.choice),
    confidence: hint.confidence,
    agreesWithRuleEngine: hint.agreesWithRuleEngine === true,
    ...(perPerson?.length ? { perPerson } : {})
  }
}

export type WorkbenchAiCheckOutcome = {
  atomicCheckId: string
  name: string
  /** passed / failed / evidence_insufficient / not_applicable / human_review_required / execution_error */
  result: string
  ruleCode?: string
  /** 新运行一律是 rule_engine；jev / jev_unavailable 只出现在调整方向前的历史运行。 */
  decisionSource?: 'jev' | 'jev_unavailable' | 'rule_engine'
  deterministicResult?: string
  jevConfidence?: number
  perPerson?: WorkbenchJevPersonChoice[]
  /** Jev 只给选项和把握值、不给理由；不改结论，分歧只用来排人工核对的先后。 */
  jevHint?: {
    choice: string
    confidence: number
    agreesWithRuleEngine: boolean
    perPerson?: WorkbenchJevPersonChoice[]
  }
  /** Jev 对规则所用证书事实的原文核对：答「否」且把握值≥0.70 的列为可疑，不改结论。 */
  jevFactCheck?: { status: string; suspects: string[] }
  /** 引擎没给分、等人核的事实，及其引用的抽取字段；核完落成 fact_corrections 下次就有分。 */
  unscoredFacts: WorkbenchAiUnscoredFact[]
  /** 判定依据：业务工具的逐条检查（通过项也有）。 */
  checks: WorkbenchAiCheckItem[]
  /** 为什么不是通过（已翻译）；通过项为空。 */
  reason: string
  /** 事实与证据原文，按事实分组。 */
  facts: WorkbenchAiGroundedFact[]
  /** 已完成监检校准后才由后端下发；只供排人工优先级，不覆盖规则结论。 */
  secondOpinion?: {
    choice: string
    confidence: number
    model: string
    agreesWithRuleEngine: boolean
    needsHumanReview: boolean
    priority: 'disagreement' | 'low_confidence' | 'normal'
  }
}

export const workbenchCheckOutcomes = (source: unknown): WorkbenchAiCheckOutcome[] => {
  const rows = (source as Record<string, unknown> | undefined)?.atomicCheckOutcomes
  if (!Array.isArray(rows)) return []
  return rows
    .map((row) => (row || {}) as Record<string, unknown>)
    .map((row) => ({
      atomicCheckId: String(row.atomicCheckId || ''),
      name: String(row.name || row.atomicCheckId || ''),
      result: String(row.result || ''),
      ruleCode: String(row.ruleCode || '') || undefined,
      ...(['jev', 'jev_unavailable', 'rule_engine'].includes(String(row.decisionSource))
        ? {
            decisionSource: String(row.decisionSource) as WorkbenchAiCheckOutcome['decisionSource']
          }
        : {}),
      ...(row.deterministicResult ? { deterministicResult: String(row.deterministicResult) } : {}),
      ...(typeof row.jevConfidence === 'number' ? { jevConfidence: row.jevConfidence } : {}),
      ...(Array.isArray(row.perPerson) ? { perPerson: jevPersonChoices(row.perPerson) } : {}),
      ...(jevHintOf(row.jevHint) ? { jevHint: jevHintOf(row.jevHint) } : {}),
      ...(row.jevFactCheck &&
      typeof row.jevFactCheck === 'object' &&
      !Array.isArray(row.jevFactCheck)
        ? {
            jevFactCheck: {
              status: String((row.jevFactCheck as Record<string, unknown>).status || ''),
              suspects: (Array.isArray((row.jevFactCheck as Record<string, unknown>).suspects)
                ? ((row.jevFactCheck as Record<string, unknown>).suspects as unknown[])
                : []
              ).map(String)
            }
          }
        : {}),
      ...(row.secondOpinion && typeof row.secondOpinion === 'object'
        ? {
            secondOpinion: {
              choice: String((row.secondOpinion as Record<string, unknown>).choice || ''),
              confidence: Number((row.secondOpinion as Record<string, unknown>).confidence || 0),
              model: String((row.secondOpinion as Record<string, unknown>).model || ''),
              agreesWithRuleEngine:
                (row.secondOpinion as Record<string, unknown>).agreesWithRuleEngine === true,
              needsHumanReview:
                (row.secondOpinion as Record<string, unknown>).needsHumanReview === true,
              priority: (['disagreement', 'low_confidence', 'normal'].includes(
                String((row.secondOpinion as Record<string, unknown>).priority)
              )
                ? String((row.secondOpinion as Record<string, unknown>).priority)
                : 'normal') as 'disagreement' | 'low_confidence' | 'normal'
            }
          }
        : {}),
      unscoredFacts: (Array.isArray(row.unscoredFacts) ? row.unscoredFacts : [])
        .map((fact) => (fact || {}) as Record<string, unknown>)
        .map((fact) => ({
          factId: String(fact.factId || ''),
          label: String(fact.label || fact.factId || ''),
          value: String(fact.value ?? ''),
          documentVersionId: String(fact.documentVersionId || ''),
          factPath: String(fact.factPath || ''),
          fields: (Array.isArray(fact.fields) ? fact.fields : [])
            .map((field) => (field || {}) as Record<string, unknown>)
            .map((field) => ({
              fieldName: String(field.fieldName || ''),
              documentVersionId: String(field.documentVersionId || ''),
              documentId: String(field.documentId || ''),
              quotedText: String(field.quotedText || ''),
              humanCorrected: field.humanCorrected === true
            }))
            .filter((field) => Boolean(field.fieldName))
        }))
        .filter((fact) => Boolean(fact.factId)),
      checks: (Array.isArray(row.checks) ? row.checks : [])
        .map((item) => (item || {}) as Record<string, unknown>)
        .filter((item) => Boolean(item.code))
        .map((item) => ({
          tool: String(item.tool || ''),
          code: String(item.code),
          label: friendlyCheckCode(String(item.code)),
          passed: item.passed === true,
          expected: checkValueText(item.expected),
          actual: checkValueText(item.actual),
          missing: item.missing === true,
          ...(item.humanReview === true
            ? { humanReview: true, reason: friendlyCheckReason(String(item.reason || '')) }
            : {})
        })),
      reason: friendlyCheckReason(String(row.reason || '')),
      facts: withoutDocumentLevelIdentity(
        (Array.isArray(row.facts) ? row.facts : [])
          .map((fact) => (fact || {}) as Record<string, unknown>)
          .filter((fact) => Boolean(fact.factId))
          .map((fact) => ({
            factId: String(fact.factId),
            label: String(fact.label || fact.factId),
            value: String(fact.value ?? ''),
            scored: fact.scored !== false,
            platformVerified: fact.platformVerified === true,
            evidence: (Array.isArray(fact.evidence) ? fact.evidence : [])
              .map((item) => (item || {}) as Record<string, unknown>)
              .map((item) => ({
                evidenceRefId: String(item.evidenceRefId || ''),
                documentVersionId: String(item.documentVersionId || ''),
                documentId: String(item.documentId || ''),
                fileName: String(item.fileName || ''),
                pageNo: typeof item.pageNo === 'number' ? item.pageNo : null,
                quotedText: readableRowQuote(String(item.quotedText || '')),
                source: String(item.source || ''),
                confidence: typeof item.confidence === 'number' ? item.confidence : null,
                confidenceUnavailable: item.confidenceUnavailable === true,
                humanCorrected: item.humanCorrected === true
              }))
              .filter((item) => item.quotedText || item.fileName)
          }))
      )
    }))
    .filter((row) => Boolean(row.atomicCheckId))
}

/**
 * 老留痕的表格引文清洗（后端 2026-09-13 已在源头修好，但**已经落库的运行不会自己变**，
 * 而生产上绝大多数节点没有重跑过，界面读到的还是旧的那一份）。
 *
 * 用户实测（节点 25，9.1金辉焊接工艺评定20.pdf 第 3 页）：
 * 「■拉伸试验 试验报告编号:BA2310077：试样编号 · ■拉伸试验 试验报告编号:BA2310077_2：试样宽度(mm) · …」
 * ——OCR 把表格标题格并进了每一个表头，表格抽取器再给重名列自动编号，
 * 于是七个键说的是同一件事，键还比值长。这种情况只留值。
 */
const AUTO_NUMBERED_SUFFIX = /_\d+$/

export const readableRowQuote = (text: string): string => {
  const raw = String(text || '')
  if (!raw.includes('：') || !raw.includes(' · ')) return raw
  const parts = raw.split(' · ')
  if (parts.length < 2) return raw
  const pairs = parts.map((part) => {
    const at = part.indexOf('：')
    return at > 0 ? { key: part.slice(0, at), value: part.slice(at + 1) } : null
  })
  if (pairs.some((pair) => pair === null)) return raw
  const bases = new Set(pairs.map((pair) => pair!.key.replace(AUTO_NUMBERED_SUFFIX, '')))
  if (bases.size !== 1) return raw
  return pairs.map((pair) => pair!.value).join(' · ')
}

/**
 * 同样是老留痕：`_extract_records` 把文档级字段并进了每一行，行自己没抽到业务字段时
 * 文档标题就顶上来当身份，于是一张表的 19 行全叫「焊接工艺规程 WPS 焊接工艺评定任务书」，
 * 界面显示成「1 条 · 另有 18 条同样内容」。
 *
 * 判据和后端同源：同一类事实里取值处处相同，它就区分不了行——清掉取值，
 * 让这些行归到「未能识别出可核字段」那句汇总里，并把标签上的那截后缀也去掉。
 *
 * 门槛比后端高（5 条 vs 3 条），因为两边能看到的东西不一样：后端手上有整条记录，
 * 发现某个字段是常量时还能换一个能区分行的字段来当取值；前端只拿得到拍平后的那一个
 * 字符串，一旦判错就只能整条藏进汇总。三根同为 Q345R 的管子是正常的，
 * 十九行同为「焊接工艺评定任务书」不是——把门槛抬到 5，只治后面这种。
 */
const withoutDocumentLevelIdentity = (
  facts: WorkbenchAiGroundedFact[]
): WorkbenchAiGroundedFact[] => {
  const groups = new Map<string, WorkbenchAiGroundedFact[]>()
  facts.forEach((fact) => {
    const key = fact.factId.replace(/-\d+$/, '')
    groups.set(key, [...(groups.get(key) || []), fact])
  })
  const shared = new Set<WorkbenchAiGroundedFact>()
  groups.forEach((group) => {
    if (group.length < 5) return
    const values = new Set(group.map((fact) => fact.value))
    if (values.size === 1 && group[0].value) group.forEach((fact) => shared.add(fact))
  })
  if (!shared.size) return facts
  return facts.map((fact) =>
    shared.has(fact)
      ? {
          ...fact,
          value: '',
          label: fact.label.endsWith(` ${fact.value}`)
            ? fact.label.slice(0, -(fact.value.length + 1))
            : fact.label
        }
      : fact
  )
}

/** 期望/实际值成人话：数组去空、逗号连；对象不展开（界面上没意义）。 */
const checkValueText = (value: unknown): string => {
  if (value === null || value === undefined) return ''
  if (Array.isArray(value)) return value.map(checkValueText).filter(Boolean).join('、')
  if (typeof value === 'object') return ''
  if (typeof value === 'boolean') return value ? '是' : '否'
  // 期望值/实际值里也有 snake_case 枚举，一并翻
  return friendlyEnumValue(String(value))
}

export const CHECK_OUTCOME_LABELS: Record<string, string> = {
  passed: '通过',
  failed: '不符合',
  not_applicable: '不适用',
  evidence_insufficient: '证据不足',
  human_review_required: '需人工判断',
  execution_error: '执行故障'
}

export type WorkbenchAiPresentation = {
  runId: string
  activityAt: string
  sourceLabel: string
  statusLabel: string
  statusTone: 'blue' | 'green' | 'orange' | 'red' | 'gray'
  resultLabel: string
  summary: string
  meta: string
  findings: WorkbenchAiFinding[]
  certificateVerification?: WorkbenchCertificateVerification
  /** 后端 suggestion.deterministicResult（passed/failed/evidence_insufficient/not_applicable）。 */
  deterministicResult?: string
  primaryResult?: string
  decisionSource?: 'jev' | 'jev_unavailable' | 'rule_engine'
  /** 本次执行逐项核查的结果，含通过项。只列问题时「没报问题」和「压根没查」看起来一样。 */
  checkOutcomes: WorkbenchAiCheckOutcome[]
  /** P8 H4：部分证据分片修复与升级后仍失败时的提示，例如"部分分片未完成 1/9"。 */
  partialCoverageLabel?: string
  errorMessage: string
  canRetry: boolean
  running: boolean
}

export const canShowWorkbenchAiConclusion = (presentation: WorkbenchAiPresentation): boolean =>
  Boolean(presentation.runId.trim()) && !presentation.running && !presentation.errorMessage

export const inspectionReviewDirectoryItemsWithAiStatus = (
  items: InspectionAuditItem[],
  presentation: WorkbenchAiPresentation
) =>
  inspectionReviewDirectoryItems(items).map((item) => {
    if (item.key !== 'ai_review' || presentation.sourceLabel !== '全工程一键分析') {
      return item
    }
    const statusByTone: Record<
      WorkbenchAiPresentation['statusTone'],
      InspectionAuditItem['status']
    > = {
      blue: 'in_progress',
      green: 'completed',
      orange: 'needs_attention',
      red: 'failed',
      gray: 'not_started'
    }
    // 一键分析不是节点复核：它不跑确定性核查。目录里照搬「AI 已完成」会和审计项自己的
    // not_started 打架，看着像状态坏了。状态跟着一键分析走（那确实是本节点最新的 AI 结果），
    // 但把来源写进标签，让人知道逐项核查还没跑过。
    return {
      ...item,
      status: statusByTone[presentation.statusTone],
      statusLabel: `${presentation.statusLabel}（来自一键分析）`,
      metric: presentation.resultLabel,
      summary: presentation.errorMessage || presentation.summary,
      issueCount: presentation.statusTone === 'red' ? 1 : item.issueCount
    }
  })

export const buildWorkbenchHumanAiContext = (presentation: WorkbenchAiPresentation) => ({
  overall: presentation.summary,
  ruleConclusion: presentation.resultLabel,
  ruleDescription: presentation.summary,
  manualConfirmItems: presentation.findings
    .map((finding) => finding.title || finding.description)
    .filter(Boolean)
})

const RESULT_LABELS: Record<string, string> = {
  supported: '证据支持',
  partially_supported: '部分证据支持',
  insufficient_evidence: '证据不足',
  conflict: '证据冲突',
  mismatch: '不一致'
}

const SEVERITY_LABELS: Record<string, string> = {
  low: '低',
  medium: '中',
  high: '高',
  critical: '严重'
}

const runningPhases = new Set([
  'preparing_snapshot',
  'building_prompt',
  'queued',
  'model_running',
  'validating_output',
  'persisting_results'
])

export const PROJECT_ANALYSIS_PHASES = [
  'preparing_snapshot',
  'building_prompt',
  'queued',
  'model_running',
  'validating_output',
  'persisting_results',
  'waiting_human_review'
] as const

export const projectAnalysisExecutionStepStatus = (
  phase: string,
  targetIndex: number,
  failedFromPhase?: string
) => {
  if (phase === 'failed') {
    const failedIndex = PROJECT_ANALYSIS_PHASES.indexOf(
      failedFromPhase as (typeof PROJECT_ANALYSIS_PHASES)[number]
    )
    if (failedIndex < 0) return '异常'
    if (targetIndex < failedIndex) return '完成'
    if (targetIndex === failedIndex) return '异常'
    return '待执行'
  }
  const currentIndex = PROJECT_ANALYSIS_PHASES.indexOf(
    phase as (typeof PROJECT_ANALYSIS_PHASES)[number]
  )
  if (currentIndex > targetIndex) return '完成'
  if (currentIndex === targetIndex) return phase === 'waiting_human_review' ? '完成' : '执行中'
  return '待执行'
}

const findingView = (raw: Record<string, unknown>, index: number): WorkbenchAiFinding => {
  const severity = String(raw.severity || '')
  const evidenceRefs = Array.isArray(raw.evidenceRefs)
    ? (raw.evidenceRefs as Array<Record<string, unknown>>)
    : []
  const ruleRefs = Array.isArray(raw.ruleRefs)
    ? (raw.ruleRefs as Array<Record<string, unknown>>)
    : []
  const rawClaims = rawUnsupportedClaims(raw.unsupportedClaims)
  const suggestedAction = String(raw.suggestedAction || '')
  const findingType = String(raw.findingType || '')
  return {
    id: String(raw.id || `finding-${index + 1}`),
    typeLabel: findingTypeLabel(findingType),
    severity,
    severityLabel: SEVERITY_LABELS[severity] || severity,
    title: String(raw.title || ''),
    description: withoutFieldNames(String(raw.description || '')),
    confidence: typeof raw.confidence === 'number' ? raw.confidence : undefined,
    evidenceCount: evidenceRefs.length,
    ruleCount: ruleRefs.length,
    clauseRefs: (Array.isArray(raw.clauseRefs) ? raw.clauseRefs : [])
      .map((item) => (item || {}) as Record<string, unknown>)
      .filter((item) => item.clauseId && item.text)
      .map((item) => ({
        clauseId: String(item.clauseId),
        standard: String(item.standard || ''),
        standardCode: String(item.standardCode || ''),
        sourceKind:
          item.sourceKind === 'document' || item.sourceKind === 'unregistered_standard'
            ? item.sourceKind
            : item.standardCode
              ? 'standard'
              : 'unregistered_standard',
        section: String(item.section || ''),
        clauseNo: String(item.clauseNo || ''),
        text: String(item.text || ''),
        pageNo: typeof item.pageNo === 'number' ? item.pageNo : null,
        superseded:
          item.supersededEdition && typeof item.supersededEdition === 'object'
            ? {
                supersededBy: String(
                  (item.supersededEdition as Record<string, unknown>).supersededBy || ''
                ),
                effectiveFrom: String(
                  (item.supersededEdition as Record<string, unknown>).effectiveFrom || ''
                ),
                note: String((item.supersededEdition as Record<string, unknown>).note || '')
              }
            : null
      })),
    evidenceRefs,
    ruleRefs,
    findingType,
    groundingStatus: String(raw.groundingStatus || ''),
    unsupportedClaims: rawClaims.map(describeUnsupportedClaim),
    rawUnsupportedClaims: rawClaims,
    suggestedAction,
    actionLabel: SUGGESTED_ACTION_LABELS[suggestedAction] || '',
    modelTitle: String(raw.modelTitle || ''),
    modelDescription: String(raw.modelDescription || ''),
    unverified: raw.unverified === true,
    policyPending: raw.policyPending === true,
    policyName: String(raw.policyName || raw.policyKey || '')
  }
}

/**
 * 节点级 AiRun 的发现视图：直接读后端落库的 findings 数组。
 * 只有数组为空时，调用方才退回到解析 llmResultText 的旧路径。
 */
/**
 * 节点复核的结构化发现。
 *
 * 后端落库的键是 `findingDrafts`（review_run 上），这里原来只读 `findings`——永远是空，
 * 于是一路退回「解析自由文本」，证据引用、规则依据、标准条款、降级原因全丢了
 * （2026-09-13 实测：节点 24 的发现明明带 clauseRefs，界面上一条条款都没有）。
 * 两个键都读：`findings` 留给已经按这个形状返回的旧接口。
 */
export const nodeRunFindingViews = (
  run?: (Pick<AiReviewRun, 'findings'> & { findingDrafts?: unknown }) | null
): WorkbenchAiFinding[] => {
  const source =
    Array.isArray(run?.findings) && run.findings.length ? run.findings : run?.findingDrafts
  return (Array.isArray(source) ? source : [])
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map(findingView)
}

export const buildWorkbenchAiPresentation = (
  projectAnalysis?: ProjectAnalysisView | null
): WorkbenchAiPresentation => {
  if (!projectAnalysis) {
    return {
      runId: '',
      activityAt: '',
      sourceLabel: 'AI 审查',
      statusLabel: '尚未运行',
      statusTone: 'gray',
      resultLabel: '等待分析',
      summary: '当前节点尚未形成可展示的 AI 审查结果。',
      checkOutcomes: [],
      meta: '',
      findings: [],
      errorMessage: '',
      canRetry: false,
      running: false
    }
  }
  const { run, nodeReview } = projectAnalysis
  const phase = String(run.phase || run.status || '')
  const failed = phase === 'failed' || String(run.status || '') === 'failed'
  const running = !failed && runningPhases.has(phase)
  const findings = (nodeReview?.findingDrafts || []).map(findingView)
  const result = String(nodeReview?.reviewResult || '')
  const statusLabel = failed
    ? run.errorCode === 'PROJECT_ANALYSIS_RUN_STALLED'
      ? 'AI 执行已中断'
      : 'AI 结果生成失败'
    : running
      ? phase === 'validating_output'
        ? '正在校验 AI 结果'
        : 'AI 正在分析'
      : nodeReview
        ? 'AI 已完成，等待人工确认'
        : 'AI 已完成，当前节点暂无有效结果'
  const statusTone = failed ? 'red' : running ? 'blue' : nodeReview ? 'green' : 'orange'
  const summary = failed
    ? '本次 AI 分析未形成可供人工审查的结构化结果。'
    : running
      ? phase === 'validating_output'
        ? '模型调用已经完成，正在校验结果结构、节点覆盖和证据引用。'
        : 'AI 正在处理工程资料，完成后将在这里展示当前节点结果。'
      : nodeReview
        ? `当前节点形成 ${findings.length} 条审查发现，所有结果均需人工确认。`
        : '工程分析已结束，但当前节点没有通过校验的审查结果。'
  return {
    runId: String(run.projectAnalysisRunId || ''),
    activityAt: String(run.finishedAt || run.updatedAt || run.createdAt || ''),
    sourceLabel: '全工程一键分析',
    statusLabel,
    statusTone,
    resultLabel:
      RESULT_LABELS[result] || result || (failed ? '未产出结论' : running ? '分析中' : '等待结果'),
    summary,
    meta: [run.projectAnalysisRunId, run.finishedAt || run.updatedAt || run.createdAt]
      .filter(Boolean)
      .join(' · '),
    findings,
    certificateVerification: workbenchCertificateVerification(
      (nodeReview as Record<string, unknown> | undefined)?.certificateVerification
    ),
    deterministicResult:
      String((nodeReview as Record<string, unknown> | undefined)?.deterministicResult || '') ||
      undefined,
    checkOutcomes: workbenchCheckOutcomes(nodeReview),
    errorMessage: failed
      ? String(run.errorMessage || run.errorCode || '模型结果未通过校验，请重新发起分析。')
      : '',
    canRetry: failed,
    running
  }
}

// ── P9 R1：结论卡与三组发现（契约见《优化计划-焊接节点》12.3，词表全文唯一） ──────────

/**
 * findingType 是模型自由填的字符串，不是枚举。2026-09-11 生产统计出 50 多种写法，
 * 同一个意思有 missing_evidence / evidence_missing / MissingEvidence / 证据缺失 四副面孔。
 * 所以：先归一化（驼峰转下划线、小写）再查表；中文原样放行；
 * 查不到的英文 token 退回「审查发现」——界面上印 material_coverage 对监检人员没有任何意义。
 */
const FINDING_TYPE_LABELS: Record<string, string> = {
  ai_review_suggestion: 'AI 复核建议',
  certificate_validity: '证书有效期',
  data_conflict: '数据冲突',
  data_quality_issue: '数据质量问题',
  design_reference: '设计依据',
  design_requirement: '设计要求',
  design_requirement_reference: '设计要求依据',
  document_completeness: '资料完整性',
  document_exist: '资料已提供',
  evidence_conflict: '证据冲突',
  evidence_gap: '证据缺口',
  evidence_inconsistency: '证据前后不一致',
  evidence_insufficient: '证据不足',
  evidence_missing: '缺少证据',
  evidence_quality: '证据质量',
  evidence_quality_issue: '证据质量问题',
  expired_certificate: '证书过期',
  field_low_confidence: '字段识别置信度低',
  informational: '提示',
  information_note: '提示',
  inconsistency: '前后不一致',
  insufficient_evidence: '证据不足',
  license_scope: '许可范围',
  low_confidence_ocr: 'OCR 置信度低',
  material_coverage: '母材覆盖范围',
  merged_findings: '归并的发现',
  missing_certificate: '缺少证书',
  missing_document: '缺少资料',
  missing_evidence: '缺少证据',
  missing_required_document: '缺少必需资料',
  missing_required_evidence: '缺少必需证据',
  missing_required_material: '缺少必需材料',
  missing_required_record: '缺少必需记录',
  name_mismatch: '名称不一致',
  not_applicable: '不适用',
  observation: '观察项',
  partial_evidence: '证据不完整',
  qualification_mismatch: '资质不匹配',
  rule_passed: '核查通过',
  scope_mismatch: '范围不覆盖',
  seal_text_needs_review: '印章文字需复核',
  seal_verification_issue: '印章核验存疑',
  standard_version: '标准版本',
  standard_version_mismatch: '标准版本不一致',
  unverified_seal: '印章未核验',
  validity_concern: '有效性存疑'
}

const HAS_CJK = /[\u4e00-\u9fff]/

/** MissingEvidence → missing_evidence；EVIDENCE_REFS_MISSING → evidence_refs_missing。 */
const normalizeFindingType = (value: string) =>
  value
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[\s-]+/g, '_')
    .toLowerCase()

/**
 * 降级说明里的字段名。后端已改口径（review_grounding._UNSUPPORTED_CLAIM_DESCRIPTION），
 * 但文案是随发现一起落库的执行留痕：2026-09-11 实测生产里还有 72 条历史记录带着
 * 「见本条的 unsupportedClaims」。留痕不追溯改写，所以在展示侧兜一层。
 */
const LEGACY_FIELD_PHRASES: Array<[RegExp, string]> = [
  [/见本条的\s*unsupportedClaims/g, '见本条下方列出的待核对项']
]

export const withoutFieldNames = (text: string) =>
  LEGACY_FIELD_PHRASES.reduce(
    (value, [pattern, replacement]) => value.replace(pattern, replacement),
    text
  )

export const findingTypeLabel = (value?: string | null) => {
  const raw = String(value || '').trim()
  if (!raw) return '审查发现'
  if (HAS_CJK.test(raw)) return raw
  return FINDING_TYPE_LABELS[normalizeFindingType(raw)] || '审查发现'
}

const SUGGESTED_ACTION_LABELS: Record<string, string> = {
  human_confirm: '人工确认',
  request_correction: '要求补资料'
}

const CLAIM_REASON_TEXT: Record<string, (claim: string) => string> = {
  not_present_in_supplied_evidence: (claim) => `「${claim}」在已提交资料中未找到`,
  positive_claim_without_specific_evidence_token: () => '肯定结论没有指向任何具体证据'
}

export const rawUnsupportedClaims = (value: unknown): Array<{ claim: string; reason: string }> =>
  (Array.isArray(value) ? value : [])
    .map((item) =>
      item && typeof item === 'object'
        ? {
            claim: String((item as Record<string, unknown>).claim || '').trim(),
            reason: String((item as Record<string, unknown>).reason || '').trim()
          }
        : { claim: String(item || '').trim(), reason: '' }
    )
    .filter((item) => item.claim)

/** unsupportedClaims 里的 {claim, reason} → 监检能读的一句"待核对"。 */
export const describeUnsupportedClaim = (item: { claim: string; reason: string }) => {
  // claim 多数时候是资料里的一句话（「持证项目」「TS3832083-2026」），但校验层
  // 也会把失败码塞进来：生产里 EVIDENCE_REFS_MISSING 出现 230 次、
  // EVIDENCE_FILE_OUTSIDE_NODE 53 次，界面上就直接印英文大写。
  const coded = friendlyEvidenceIssue(item.claim)
  if (coded) return coded
  const render = CLAIM_REASON_TEXT[item.reason]
  if (render) return render(item.claim)
  return item.claim === 'positive_business_conclusion'
    ? '肯定结论没有指向任何具体证据'
    : `「${item.claim}」待核对`
}

export type WorkbenchAiVerdict = '需处理' | '待确认' | '证据不足' | '未见问题'
export type WorkbenchAiAction = '发联络单' | '要求补资料' | '现场核对原件' | '平台核验' | '人工确认'
export type WorkbenchAiFindingGroupKey = 'needAction' | 'confirm' | 'insufficient' | 'passed'

export type WorkbenchAiConclusion = {
  verdict: WorkbenchAiVerdict
  tone: 'red' | 'orange' | 'gray' | 'green' | 'blue'
  headline: string
  counts: Record<WorkbenchAiFindingGroupKey, number>
  keyFacts: Array<{ text: string; location: string }>
  action: WorkbenchAiAction
  groups: Record<WorkbenchAiFindingGroupKey, WorkbenchAiFinding[]>
  /** 证据不足组展开后的去重待核对项；每项指回第一条带它的发现。 */
  insufficientClaims: Array<{ text: string; claim: string; findingId: string }>
  deterministicLabel: string
}

const DETERMINISTIC_LABELS: Record<string, string> = {
  passed: '确定性核验通过',
  failed: '确定性核验未通过',
  evidence_insufficient: '确定性核验证据不足',
  not_applicable: '规则不适用'
}

/** 只压缩空白，不截断：结论卡与汇总行都要能看到完整句子。 */
const compact = (text: string) =>
  String(text || '')
    .replace(/\s+/g, ' ')
    .trim()

const isInsufficient = (finding: WorkbenchAiFinding) =>
  finding.groundingStatus === 'insufficient_evidence' ||
  (finding.unsupportedClaims?.length ?? 0) > 0 ||
  finding.title.startsWith('证据不足，需人工确认')

/**
 * 模型写的「符合项」类型。2026-09-12 生产统计：document_exist 17、requirement_exist 3、
 * rule_passed / compliant 若干——它们是「查到了、符合」，原来按严重度落进「待确认」，
 * 监检看不见任何通过项（用户 2026-09-12 反馈）。类型是模型自由填的，所以既认英文也认中文。
 */
const PASSED_FINDING_TYPES = new Set([
  'document_exist',
  'documents_exist',
  'requirement_exist',
  'requirement_met',
  'requirement_satisfied',
  'rule_passed',
  'check_passed',
  'passed',
  'compliant',
  'compliance',
  'supported',
  'evidence_supported',
  'verified',
  '符合',
  '符合要求',
  '满足要求',
  '已提供',
  '资料已提供',
  '核查通过',
  '通过'
])

export const isPassedFinding = (finding: WorkbenchAiFinding) => {
  const raw = String(finding.findingType || '').trim()
  if (!raw) return false
  return PASSED_FINDING_TYPES.has(HAS_CJK.test(raw) ? raw : normalizeFindingType(raw))
}

/** 状态映射表 12.3：通过守卫且 critical/high → 需处理；其余通过守卫 → 待确认；降级 → 证据不足；符合项 → 通过。 */
export const workbenchFindingGroup = (finding: WorkbenchAiFinding): WorkbenchAiFindingGroupKey => {
  if (isInsufficient(finding)) return 'insufficient'
  if (isPassedFinding(finding)) return 'passed'
  if (finding.severity === 'critical' || finding.severity === 'high') return 'needAction'
  return 'confirm'
}

const findingLocation = (finding: WorkbenchAiFinding) => {
  const group = workbenchEvidenceGroups(finding.evidenceRefs)[0]
  if (!group) return ''
  return group.pages.length ? `${group.fileName} 第 ${group.pages[0]} 页` : group.fileName
}

const SITE_CHECK_RE = /印章|盖章|签字|签名|原件|涂改/
const PLATFORM_CHECK_RE = /平台|公示|注册|持证|证书号|许可证/

const recommendedAction = (
  verdict: WorkbenchAiVerdict,
  groups: WorkbenchAiConclusion['groups'],
  deterministic: string
): WorkbenchAiAction => {
  if (verdict === '需处理') {
    const heads = groups.needAction
    if (heads.some((item) => item.suggestedAction === 'request_correction')) return '要求补资料'
    const text = heads.map((item) => `${item.typeLabel} ${item.title}`).join(' ')
    if (SITE_CHECK_RE.test(text)) return '现场核对原件'
    if (PLATFORM_CHECK_RE.test(text)) return '平台核验'
    return '发联络单'
  }
  if (verdict === '证据不足') {
    return deterministic === 'evidence_insufficient' || groups.insufficient.length
      ? '要求补资料'
      : '人工确认'
  }
  return '人工确认'
}

/**
 * 结论只由 12.3 的决策表推导，不由模型自由发挥；卡片上必须标"AI 建议，未经人工确认"。
 * 决策表按行第一条命中：需处理 → 待确认 → 证据不足 → 未见问题。
 */
export const buildWorkbenchAiConclusion = ({
  findings,
  deterministicResult,
  decisionSource
}: {
  findings: WorkbenchAiFinding[]
  deterministicResult?: string | null
  decisionSource?: 'jev' | 'jev_unavailable' | 'rule_engine'
}): WorkbenchAiConclusion => {
  const deterministic = String(deterministicResult || '').toLowerCase()
  const jev = decisionSource === 'jev'
  const jevUnavailable = decisionSource === 'jev_unavailable'
  const groups: WorkbenchAiConclusion['groups'] = {
    needAction: [],
    confirm: [],
    insufficient: [],
    passed: []
  }
  findings.forEach((finding) => groups[workbenchFindingGroup(finding)].push(finding))
  const seen = new Map<string, { text: string; claim: string; findingId: string }>()
  groups.insufficient.forEach((finding) => {
    ;(finding.rawUnsupportedClaims || []).forEach((raw) => {
      const key = raw.claim.replace(/\s+/g, '').toLowerCase()
      if (!seen.has(key)) {
        seen.set(key, {
          text: describeUnsupportedClaim(raw),
          claim: raw.claim,
          findingId: finding.id
        })
      }
    })
  })
  const insufficientClaims = [...seen.values()]
  const counts = {
    needAction: groups.needAction.length,
    confirm: groups.confirm.length,
    insufficient: groups.insufficient.length,
    passed: groups.passed.length
  }
  let verdict: WorkbenchAiVerdict
  if (deterministic === 'failed' || counts.needAction) verdict = '需处理'
  else if (counts.confirm || jevUnavailable) verdict = '待确认'
  else if (counts.insufficient || deterministic === 'evidence_insufficient') verdict = '证据不足'
  else if (deterministic === 'passed' || deterministic === 'not_applicable') verdict = '未见问题'
  else if (counts.passed) verdict = '未见问题'
  else verdict = '证据不足'

  const first = groups.needAction[0] || groups.confirm[0]
  let headline: string
  if (verdict === '需处理') {
    headline = first
      ? compact(first.title)
      : compact(`${jev ? 'Jev 建议不符合' : DETERMINISTIC_LABELS.failed}，请核对依据后处理`)
  } else if (verdict === '待确认') {
    headline = jevUnavailable
      ? '自动判定未完成，请人工核对原文后重试'
      : compact(`${counts.confirm} 项待人工确认：${first?.title || ''}`)
  } else if (verdict === '证据不足') {
    headline = counts.insufficient
      ? compact(`${counts.insufficient} 条发现证据不足，待核对 ${insufficientClaims.length} 项`)
      : deterministic === 'evidence_insufficient'
        ? jev
          ? 'Jev 认为证据不足，请核对原文后复核'
          : '确定性核验证据不足，请补充资料后复核'
        : 'AI 未形成任何发现，也无确定性核验结果'
  } else if (counts.passed && deterministic !== 'passed' && deterministic !== 'not_applicable') {
    headline = compact(`${counts.passed} 项核查通过：${groups.passed[0]?.title || ''}`)
  } else {
    headline =
      deterministic === 'not_applicable'
        ? '规则不适用，AI 未见问题'
        : jev
          ? 'Jev 建议满足要求，待人工确认'
          : '确定性核验通过，AI 未见问题'
  }
  // 关键事实：问题优先；只有通过项时列通过项，卡片才不至于一片空白。
  const keySource =
    groups.needAction.length || groups.confirm.length
      ? [...groups.needAction, ...groups.confirm]
      : groups.passed
  const keyFacts = keySource.slice(0, 3).map((finding) => ({
    text: compact(finding.title || finding.description),
    location: findingLocation(finding)
  }))
  return {
    verdict,
    // 颜色口径（2026-09-13 用户定）：通过=绿、证据不足=黄、错误=红；
    // 「待确认」是证据齐了等人拍板，用蓝，不和「证据不足」抢黄色。
    tone:
      verdict === '需处理'
        ? 'red'
        : verdict === '待确认'
          ? 'blue'
          : verdict === '未见问题'
            ? 'green'
            : 'orange',
    headline,
    counts,
    keyFacts,
    action: recommendedAction(verdict, groups, deterministic),
    groups,
    insufficientClaims,
    deterministicLabel: DETERMINISTIC_LABELS[deterministic] || ''
  }
}

export const partialCoverageLabel = (
  run?: Pick<AiReviewRun, 'failedEvidenceShardIds' | 'evidenceCoverage'> | null
): string | undefined => {
  const failed = Array.isArray(run?.failedEvidenceShardIds) ? run.failedEvidenceShardIds.length : 0
  if (!failed) return undefined
  const expected = Number(run?.evidenceCoverage?.expectedShardCount || 0)
  return expected > 0 ? `部分分片未完成 ${failed}/${expected}` : `部分分片未完成 ${failed} 片`
}

export const selectWorkbenchAiPresentation = ({
  projectAnalysis,
  projectAnalysisFinishedAt,
  nodeRun,
  nodeFindings,
  nodeOutputText
}: {
  projectAnalysis: WorkbenchAiPresentation
  projectAnalysisFinishedAt?: string
  nodeRun?: AiReviewRun
  nodeFindings: WorkbenchAiFinding[]
  nodeOutputText: string
}): WorkbenchAiPresentation => {
  const nodeActivityAt = String(
    nodeRun?.finishedAt || nodeRun?.updatedAt || nodeRun?.createdAt || ''
  )
  const projectFinishedAt = String(projectAnalysisFinishedAt || '')
  const hasProjectAnalysis = projectAnalysis.sourceLabel === '全工程一键分析'
  if (
    !nodeRun ||
    (hasProjectAnalysis &&
      Boolean(projectFinishedAt) &&
      (!nodeActivityAt || projectFinishedAt >= nodeActivityAt))
  ) {
    return projectAnalysis
  }
  const failed = nodeRun.status === '失败'
  const running = nodeRun.status === '推理中'
  const failureText = String(
    nodeRun.failure?.reason || nodeRun.failure?.detail || 'AI 复核执行失败。'
  )
  return {
    runId: String(nodeRun.id || ''),
    activityAt: nodeActivityAt,
    sourceLabel:
      nodeRun.suggestion?.decisionSource === 'jev'
        ? 'Jev 节点复核'
        : nodeRun.suggestion?.decisionSource === 'jev_unavailable'
          ? '节点判定未完成'
          : '节点 AI 复核',
    // 跑完了但结论是「证据不足 / 需人工」：不能用绿色的「已完成」暗示一切顺利，同一张卡里还写着证据不足。
    statusLabel: failed
      ? 'AI 结果生成失败'
      : running
        ? 'AI 正在分析'
        : /证据不足|需人工/.test(String(nodeRun.suggestion?.result || ''))
          ? 'AI 已完成，证据不足，需人工判断'
          : 'AI 已完成，等待人工确认',
    statusTone: failed
      ? 'red'
      : running
        ? 'blue'
        : /证据不足|需人工/.test(String(nodeRun.suggestion?.result || ''))
          ? 'orange'
          : 'green',
    resultLabel: failed ? '未产出结论' : String(nodeRun.suggestion?.result || '等待结果'),
    // 摘要同样来自模型落库的文本，历史留痕里带着字段名，展示侧一起兜住。
    summary: withoutFieldNames(
      failed
        ? failureText
        : (nodeFindings.length ? String(nodeRun.suggestion?.opinionDraft || '') : nodeOutputText) ||
            String(nodeRun.suggestion?.opinionDraft || '') ||
            '当前节点暂无结果说明。'
    ),
    meta: [
      nodeRun.suggestion?.decisionSource === 'jev'
        ? 'Qwen 出题 · Jev 选择 · Qwen 说明'
        : nodeRun.suggestion?.decisionSource === 'jev_unavailable'
          ? 'Qwen/Jev 流程未完成 · 待人工确认'
          : friendlyModelAlias(nodeRun.model),
      nodeRun.suggestion?.jevHint?.disagreementCount
        ? `Jev 提示 ${nodeRun.suggestion.jevHint.disagreementCount} 项与规则不一致`
        : '',
      nodeRun.suggestion?.jevHint?.factSuspects?.length
        ? `Jev 核对：${nodeRun.suggestion.jevHint.factSuspects.length} 个抽取值可疑`
        : '',
      nodeRun.finishedAt || nodeRun.id
    ]
      .filter(Boolean)
      .join(' · '),
    findings: nodeFindings,
    certificateVerification: workbenchCertificateVerification(
      (nodeRun as unknown as Record<string, unknown>).certificateVerification
    ),
    deterministicResult: String(nodeRun.suggestion?.deterministicResult || '') || undefined,
    primaryResult: String(nodeRun.suggestion?.primaryResult || '') || undefined,
    decisionSource: nodeRun.suggestion?.decisionSource,
    checkOutcomes: workbenchCheckOutcomes(nodeRun),
    partialCoverageLabel: partialCoverageLabel(nodeRun),
    errorMessage: failed ? failureText : '',
    canRetry: failed ? nodeRun.failure?.retryable !== false : false,
    running
  }
}

export const buildWorkbenchAiHistory = ({
  current,
  projectAnalysis,
  nodeRuns
}: {
  current: WorkbenchAiPresentation
  projectAnalysis: WorkbenchAiPresentation
  nodeRuns: AiReviewRun[]
}) => {
  const candidates = [
    ...(projectAnalysis.runId ? [projectAnalysis] : []),
    ...nodeRuns.map((nodeRun) =>
      selectWorkbenchAiPresentation({
        projectAnalysis: buildWorkbenchAiPresentation(null),
        nodeRun,
        nodeFindings: [],
        nodeOutputText: String(
          nodeRun.llmResultText || nodeRun.suggestion?.opinionDraft || '暂无结果说明。'
        )
      })
    )
  ]
  const unique = new Map<string, WorkbenchAiPresentation>()
  for (const item of candidates) {
    if (!item.runId || item.runId === current.runId) continue
    unique.set(item.runId, item)
  }
  return [...unique.values()].sort((left, right) =>
    String(right.activityAt).localeCompare(String(left.activityAt))
  )
}
