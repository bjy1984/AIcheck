<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useWindowSize } from '@vueuse/core'
import {
  ElAlert,
  ElButton,
  ElCheckbox,
  ElCheckboxGroup,
  ElDescriptions,
  ElDescriptionsItem,
  ElDrawer,
  ElEmpty,
  ElForm,
  ElFormItem,
  ElInput,
  ElMessageBox,
  ElSkeleton,
  ElTabPane,
  ElTabs,
  ElTable,
  ElTableColumn,
  ElTag
} from 'element-plus'
import type { ReportDetailPayload, ReportSection } from '@/api/aicheck'
import type { EvidenceLink } from '@/types/aicheck'
import { evidenceTypeText } from '../evidenceProvenance'
import { getStatusTagType } from './status'

type EditableReportSection = ReportSection & {
  evidenceLinkIds: string[]
}

const props = defineProps<{
  modelValue: boolean
  detail?: ReportDetailPayload
  loading: boolean
  saving?: boolean
  issue?: string
  saveIssue?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  locateEvidence: [evidence: EvidenceLink]
  retry: []
  save: [payload: { sections: ReportSection[]; remark?: string }]
  transition: [status: '复核完成' | '已签发']
  /** 签发、归档后的正式文件：导出任务编号和文件名。 */
  download: [exportId: string, fileName: string]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (value) => emit('update:modelValue', value)
})

// 手机上两组并排会把字段名挤成竖排、右半边看不到（2026-12-23 审计第 3 批）
const { width: windowWidth } = useWindowSize()
const compact = computed(() => windowWidth.value <= 768)

const report = computed(() => props.detail?.report)
const evidenceMap = computed(
  () => new Map((props.detail?.evidenceLinks || []).map((evidence) => [evidence.id, evidence]))
)
const isEditing = ref(false)
const editableSections = ref<EditableReportSection[]>([])
const saveRemark = ref('')
const evidenceIdOptions = computed(() => (props.detail?.evidenceLinks || []).map((item) => item.id))
const canEdit = computed(
  () =>
    Boolean(report.value?.actions?.includes('report:review')) &&
    !['已签发', '已归档'].includes(report.value?.status || '')
)

const getEvidenceItems = (ids: string[]) =>
  ids.map((id) => evidenceMap.value.get(id)).filter(Boolean) as EvidenceLink[]

const toEditableSection = (section: ReportSection): EditableReportSection => ({
  ...section,
  evidenceLinkIds: [...section.evidenceLinkIds]
})

const resetEditor = () => {
  editableSections.value = (props.detail?.sections || []).map(toEditableSection)
  saveRemark.value = ''
}

watch(
  () => [props.detail?.report?.id, props.detail?.report?.etag],
  () => {
    isEditing.value = false
    resetEditor()
  },
  { immediate: true }
)

const startEdit = () => {
  resetEditor()
  isEditing.value = true
}

const hasUnsavedChanges = computed(
  () =>
    isEditing.value &&
    (Boolean(saveRemark.value.trim()) ||
      JSON.stringify(editableSections.value) !==
        JSON.stringify((props.detail?.sections || []).map(toEditableSection)))
)
const confirmDiscard = async () => {
  if (props.saving) return false
  if (!hasUnsavedChanges.value) return true
  try {
    await ElMessageBox.confirm('报告内容尚未保存。离开将放弃本次修改，是否继续？', '保留报告草稿', {
      confirmButtonText: '放弃修改',
      cancelButtonText: '继续编辑',
      type: 'warning'
    })
    return true
  } catch {
    return false
  }
}
const beforeClose = async (done: () => void) => {
  if (await confirmDiscard()) done()
}
const cancelEdit = async () => {
  if (!(await confirmDiscard())) return
  resetEditor()
  isEditing.value = false
}

const addSection = () => {
  editableSections.value.push({
    key: `section-${editableSections.value.length + 1}`,
    title: '',
    content: '',
    evidenceLinkIds: []
  })
}

const removeSection = (index: number) => {
  if (editableSections.value.length <= 1) return
  editableSections.value.splice(index, 1)
}

const saveEdit = () => {
  emit('save', {
    sections: editableSections.value.map((section, index) => ({
      key: section.key || `section-${index + 1}`,
      title: section.title,
      content: section.content,
      evidenceLinkIds: section.evidenceLinkIds
    })),
    remark: saveRemark.value || '编辑报告章节'
  })
}
const validationIssue = computed(() => {
  const validation = props.detail?.evidenceValidation
  if (!validation || validation.passed) return ''
  return (
    validation.message ||
    validation.sourceValidation?.message ||
    '报告证据校验未通过，请修正章节引用后再导出或归档。'
  )
})
const invalidEvidenceIds = computed(() => {
  const validation = props.detail?.evidenceValidation
  return (
    validation?.invalidEvidenceLinkIds || validation?.sourceValidation?.invalidEvidenceLinkIds || []
  )
})
const canCompleteReview = computed(
  () =>
    canEdit.value &&
    report.value?.status === '复核中' &&
    props.detail?.evidenceValidation?.passed === true &&
    !validationIssue.value
)
const canSign = computed(
  () =>
    Boolean(report.value?.actions?.includes('report:review')) &&
    ['复核完成', '待签发'].includes(report.value?.status || '') &&
    props.detail?.evidenceValidation?.passed === true
)
const evidenceOptionLabel = (evidence: EvidenceLink) =>
  [evidence.fieldName, evidence.fileName, evidence.pageNo ? `第 ${evidence.pageNo} 页` : '']
    .filter(Boolean)
    .join(' · ') || evidence.id
</script>

<template>
  <ElDrawer
    v-model="visible"
    title="报告复核详情"
    size="680px"
    class="report-detail-drawer"
    :before-close="beforeClose"
  >
    <ElSkeleton v-if="loading" :rows="8" animated />

    <ElAlert
      v-else-if="issue"
      class="report-detail-error"
      type="error"
      title="报告详情加载失败"
      :closable="false"
      show-icon
    >
      <div class="drawer-error-content">
        <span>{{ issue }}</span>
        <ElButton link type="primary" @click="emit('retry')">重新加载报告详情</ElButton>
      </div>
    </ElAlert>

    <template v-else-if="detail && report">
      <ElAlert v-if="saveIssue" :title="saveIssue" type="error" show-icon :closable="false" />
      <div class="report-head">
        <div>
          <span>报告编号</span>
          <strong>{{ report.reportNo }} · {{ report.versionNo }}</strong>
        </div>
        <div class="report-head-actions">
          <ElTag :type="getStatusTagType(report.status)" effect="plain">
            {{ report.status }}
          </ElTag>
          <ElButton
            v-if="detail.downloadExportId"
            type="primary"
            plain
            :loading="saving"
            @click="emit('download', detail.downloadExportId, `${report.title}.pdf`)"
          >
            下载报告
          </ElButton>
          <ElButton v-if="canEdit && !isEditing" type="primary" plain @click="startEdit">
            编辑报告
          </ElButton>
          <ElButton
            v-if="canCompleteReview && !isEditing"
            type="primary"
            @click="emit('transition', '复核完成')"
          >
            完成复核
          </ElButton>
          <ElButton
            v-if="canSign && !isEditing"
            type="success"
            @click="emit('transition', '已签发')"
          >
            签发报告
          </ElButton>
          <template v-else-if="isEditing">
            <ElButton :disabled="saving" @click="cancelEdit">取消</ElButton>
            <ElButton type="primary" :loading="saving" @click="saveEdit">保存</ElButton>
          </template>
        </div>
      </div>

      <ElDescriptions :column="compact ? 1 : 2" border class="report-descriptions">
        <ElDescriptionsItem label="报告名称">{{ report.title }}</ElDescriptionsItem>
        <ElDescriptionsItem label="生成范围">
          {{ report.scope === 'project' ? '项目范围' : '当前节点' }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="覆盖节点">{{ report.nodeIds.join('、') }}</ElDescriptionsItem>
        <ElDescriptionsItem label="复核人">{{ report.reviewerName || '-' }}</ElDescriptionsItem>
        <ElDescriptionsItem label="生成时间">{{ report.generatedAt }}</ElDescriptionsItem>
        <ElDescriptionsItem label="证据数量">{{ detail.evidenceLinks.length }}</ElDescriptionsItem>
        <ElDescriptionsItem label="证据范围">
          {{ detail.evidenceScope ? '监检已确认的节点资料' : '没有记录' }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="证据校验">
          {{ detail.evidenceValidation?.passed ? '通过' : '未通过/待校验' }}
        </ElDescriptionsItem>
      </ElDescriptions>
      <ElAlert
        v-if="validationIssue"
        class="report-validation-alert"
        type="warning"
        :closable="false"
        show-icon
        :title="validationIssue"
      >
        <div v-if="invalidEvidenceIds.length" class="invalid-evidence-list">
          无效证据：{{ invalidEvidenceIds.join('、') }}
        </div>
      </ElAlert>

      <!-- 分页有 name 就必须指定默认页，否则打开是一片空白 -->
      <ElTabs default-value="sections" class="detail-tabs">
        <ElTabPane label="报告章节" name="sections">
          <div v-if="isEditing" class="section-editor">
            <ElAlert
              type="info"
              :closable="false"
              show-icon
              title="编辑章节正文和证据引用，证据只能从本报告已确认的证据中选择。"
            />
            <div v-if="evidenceIdOptions.length" class="evidence-id-strip">
              <span>可用证据</span>
              <code v-for="id in evidenceIdOptions" :key="id">{{ id }}</code>
            </div>
            <ElForm label-position="top" class="report-section-form">
              <section
                v-for="(section, index) in editableSections"
                :key="section.key || index"
                class="section-edit-block"
              >
                <div class="section-edit-head">
                  <strong>章节 {{ index + 1 }}</strong>
                  <ElButton
                    v-if="editableSections.length > 1"
                    type="danger"
                    link
                    @click="removeSection(index)"
                  >
                    删除
                  </ElButton>
                </div>
                <ElFormItem label="标题">
                  <ElInput v-model="section.title" placeholder="例如：检验结论" />
                </ElFormItem>
                <ElFormItem label="正文">
                  <ElInput
                    v-model="section.content"
                    type="textarea"
                    :rows="5"
                    placeholder="填写报告正文"
                  />
                </ElFormItem>
                <ElFormItem label="证据引用">
                  <ElCheckboxGroup
                    v-model="section.evidenceLinkIds"
                    class="section-evidence-picker"
                  >
                    <ElCheckbox
                      v-for="evidence in detail.evidenceLinks"
                      :key="`${section.key}-${evidence.id}`"
                      :label="evidence.id"
                      border
                    >
                      <span>{{ evidenceOptionLabel(evidence) }}</span>
                      <small>{{ evidence.quotedText || evidence.id }}</small>
                    </ElCheckbox>
                  </ElCheckboxGroup>
                </ElFormItem>
              </section>
              <div class="section-editor-actions">
                <ElButton plain @click="addSection">新增章节</ElButton>
              </div>
              <ElFormItem label="保存说明">
                <ElInput v-model="saveRemark" placeholder="例如：补充检验结论和证据引用" />
              </ElFormItem>
            </ElForm>
          </div>

          <div v-else class="section-list">
            <div v-for="section in detail.sections" :key="section.key" class="section-block">
              <div class="section-title">{{ section.title }}</div>
              <p>{{ section.content }}</p>
              <div v-if="section.evidenceLinkIds.length" class="evidence-chips">
                <ElButton
                  v-for="evidence in getEvidenceItems(section.evidenceLinkIds)"
                  :key="evidence.id"
                  size="small"
                  @click="emit('locateEvidence', evidence)"
                >
                  {{ evidence.fieldName || evidence.fileName || evidence.id }}
                </ElButton>
              </div>
            </div>
          </div>
        </ElTabPane>

        <ElTabPane label="证据引用" name="evidence">
          <ElTable :data="detail.evidenceLinks" border height="320">
            <ElTableColumn label="类型" width="100">
              <template #default="{ row }">{{ evidenceTypeText(row) }}</template>
            </ElTableColumn>
            <ElTableColumn prop="fileName" label="文件" min-width="180" show-overflow-tooltip />
            <ElTableColumn prop="pageNo" label="页码" width="72" />
            <ElTableColumn prop="quotedText" label="摘录" min-width="220" show-overflow-tooltip />
            <ElTableColumn label="操作" width="82" fixed="right">
              <template #default="{ row }">
                <ElButton link type="primary" @click="emit('locateEvidence', row)">定位</ElButton>
              </template>
            </ElTableColumn>
          </ElTable>
        </ElTabPane>

        <ElTabPane label="复核轨迹" name="trail">
          <ElTable :data="detail.reviewTrail" border height="300">
            <ElTableColumn prop="title" label="节点" min-width="150" show-overflow-tooltip />
            <ElTableColumn prop="actorName" label="处理人" width="90" />
            <ElTableColumn prop="result" label="结果" width="92">
              <template #default="{ row }">
                <ElTag :type="getStatusTagType(row.result)" size="small" effect="plain">
                  {{ row.result }}
                </ElTag>
              </template>
            </ElTableColumn>
            <ElTableColumn prop="createdAt" label="时间" width="150" />
            <ElTableColumn prop="comment" label="说明" min-width="220" show-overflow-tooltip />
          </ElTable>
        </ElTabPane>

        <ElTabPane label="版本历史" name="versions">
          <ElTable :data="detail.versionHistory" border height="260">
            <ElTableColumn prop="versionNo" label="版本" width="80" />
            <ElTableColumn prop="status" label="状态" width="96">
              <template #default="{ row }">
                <ElTag :type="getStatusTagType(row.status)" size="small" effect="plain">
                  {{ row.status }}
                </ElTag>
              </template>
            </ElTableColumn>
            <ElTableColumn prop="generatedAt" label="生成时间" width="150" />
            <ElTableColumn prop="summary" label="摘要" min-width="220" show-overflow-tooltip />
          </ElTable>
        </ElTabPane>
      </ElTabs>
    </template>

    <ElEmpty v-else description="暂无报告详情" />
  </ElDrawer>
</template>

<style scoped>
.report-head {
  display: flex;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.report-head-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: flex-end;
}

.report-head-actions :deep(.el-button) {
  margin-left: 0;
}

.report-head > div:first-child > span {
  display: block;
  margin-bottom: 4px;
  font-size: 12px;
  color: #667085;
}

.report-head strong {
  color: #1f2937;
}

.report-descriptions {
  margin-bottom: 12px;
}

.report-validation-alert {
  margin-bottom: 12px;
}

.invalid-evidence-list {
  margin-top: 4px;
  overflow-wrap: anywhere;
}

.detail-tabs {
  margin-top: 4px;
}

.section-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.section-editor {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.evidence-id-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  padding: 10px 12px;
  color: #667085;
  background: #f8fafc;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
}

.evidence-id-strip span {
  margin-right: 4px;
  font-size: 12px;
}

.evidence-id-strip code {
  padding: 2px 6px;
  font-size: 12px;
  color: #1f2937;
  background: #fff;
  border: 1px solid #d0d5dd;
  border-radius: 4px;
}

.report-section-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.section-edit-block {
  padding: 12px;
  background: #fff;
  border: 1px solid #dbeafe;
  border-radius: 8px;
}

.section-edit-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.section-edit-head strong {
  color: #1f2937;
}

.section-editor-actions {
  display: flex;
  justify-content: flex-start;
}

.section-evidence-picker {
  display: grid;
  gap: 8px;
}

.section-evidence-picker :deep(.el-checkbox) {
  align-items: flex-start;
  width: 100%;
  height: auto;
  min-height: 44px;
  padding: 8px 10px;
  margin-right: 0;
  white-space: normal;
}

.section-evidence-picker span,
.section-evidence-picker small {
  display: block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.section-evidence-picker small {
  font-size: 12px;
  color: #667085;
}

.section-block {
  padding: 12px;
  background: #fff;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
}

.section-title {
  margin-bottom: 6px;
  font-weight: 600;
  color: #1f2937;
}

.section-block p {
  margin: 0;
  line-height: 1.7;
  color: #344054;
}

.evidence-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}

.evidence-chips :deep(.el-button) {
  margin-left: 0;
}

.drawer-error-content {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  justify-content: space-between;
  line-height: 1.6;
}

.drawer-error-content span {
  overflow-wrap: anywhere;
}

@media (width <= 768px) {
  :global(.report-detail-drawer.el-drawer) {
    width: 100vw !important;
    max-width: 100vw;
  }

  .drawer-error-content {
    align-items: stretch;
    flex-direction: column;
  }
}
</style>
