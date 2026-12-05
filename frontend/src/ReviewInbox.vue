<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ArrowLeft, ChevronRight, RefreshCw } from 'lucide-vue-next'
import { request } from './api'
import type { InboxAction, InboxEntry, InboxView } from './reviewInbox'
import type { Answer, Evidence, Wiki } from './types'

const props = defineProps<{
  initialView?: InboxView
  entries: InboxEntry[]
  pendingCount: number
  loading: boolean
  loadError: boolean
  busy: boolean
  morePending: boolean
  moreHistory: boolean
  render: (content: string) => string
  sourceName: (id: string) => string
  perform: (item: InboxEntry, action: InboxAction, reason: string) => Promise<boolean>
}>()
const emit = defineEmits<{
  refresh: []; scan: []; more: [view: 'pending' | 'history']; wiki: [wiki: Wiki]; source: [id: string, version?: string, chunk?: string]; jobs: []
}>()

const views: { id: InboxView; label: string }[] = [
  { id: 'pending', label: '待处理' }, { id: 'history', label: '已处理' }, { id: 'tasks', label: '处理进度' },
]
const view = ref<InboxView>(props.initialView ?? 'pending')
const selectedKey = ref('')
const mobileOpen = ref(false)
const detail = ref<HTMLElement | null>(null)
const list = ref<HTMLElement | null>(null)
const reason = ref('')
const reasonInput = ref<HTMLInputElement | null>(null)
const formError = ref('')
const feedbackAnswer = ref<Answer | null>(null)
const answerLoading = ref(false)
const answerError = ref('')
const items = computed(() => props.entries.filter(item => item.view === view.value))
const selected = computed(() => items.value.find(item => item.key === selectedKey.value) || items.value[0])
const taskCount = computed(() => props.entries.filter(item => item.view === 'tasks').length)
const visibleLimit = ref(25)
const shown = computed(() => items.value.slice(0, visibleLimit.value))
const extraRelations = computed(() => view.value === 'pending' ? props.morePending : view.value === 'history' && props.moreHistory)
const evidenceGroups = computed(() => {
  const item = selected.value
  if (item?.kind === 'relation') {
    return [{ title: '章节原文', evidence: item.relation.source_evidence }, { title: '目标资料原文', evidence: item.relation.target_evidence }]
  }
  if (item?.kind === 'comparison') {
    return item.review.source_ids.map(id => ({ title: props.sourceName(id), evidence: item.review.evidence.filter(e => e.source_id === id) }))
      .filter(group => group.evidence.length)
  }
  const evidence = item?.kind === 'suggestion' ? item.suggestion.evidence : feedbackAnswer.value?.evidence
  return evidence?.length ? [{ title: '来源证据', evidence }] : []
})

const versions = computed(() => {
  const item = selected.value
  if (item?.kind === 'file' && item.view === 'pending') {
    return [{ label: '应用当前正文', text: item.wiki?.content || '' }, { label: 'NAS 修改正文', text: item.file.content }]
  }
  if (item?.kind === 'imported' && item.revision.nas_import) {
    return [{ label: '导入前正文', text: item.revision.content }, { label: '导入正文', text: item.revision.nas_import.content }]
  }
  if (item?.kind === 'suggestion' && item.view !== 'history') {
    return [{ label: 'Wiki 当前正文', text: item.wiki.content }, { label: '建议正文', text: item.suggestion.content }]
  }
  return []
})

const changedVersions = computed(() => {
  const [before, after] = versions.value
  if (!before || !after) return []
  const left = before.text.split('\n')
  const right = after.text.split('\n')
  let start = 0
  let end = 0
  const shortest = Math.min(left.length, right.length)
  while (start < shortest && left[start] === right[start]) start++
  while (end < shortest - start && left[left.length - 1 - end] === right[right.length - 1 - end]) end++
  const contextStart = Math.max(0, start - 1)
  const contextEnd = Math.max(0, end - 1)
  return [
    { ...before, text: left.slice(contextStart, left.length - contextEnd).join('\n') },
    { ...after, text: right.slice(contextStart, right.length - contextEnd).join('\n') },
  ]
})

const actions = computed<{ id: InboxAction; label: string; primary?: boolean }[]>(() => {
  const item = selected.value
  if (!item || item.view === 'history') return []
  if (item.kind === 'relation') return [{ id: 'accept', label: '确认关系', primary: true }, { id: 'reject', label: '驳回关系' }]
  if (item.kind === 'comparison') {
    if (item.view === 'pending') return [
      { id: 'accept', label: '记录结论', primary: true }, { id: 'reject', label: '驳回结论' }, { id: 'compare', label: '深入比较' },
    ]
    if (['running', 'queued'].includes(item.review.job?.status || '')) return []
    return [{ id: item.review.job ? 'retry' : 'compare', label: '重试比较', primary: true }, { id: 'reject', label: '关闭事项' }]
  }
  if (item.kind === 'file') {
    if (!item.wiki || item.wiki.revision !== item.file.revision) return []
    return item.view === 'pending' ? [{ id: 'accept', label: '导入为草稿', primary: true }, { id: 'reject', label: '忽略本次修改' }]
      : [{ id: 'reject', label: '忽略本次修改' }]
  }
  if (item.kind === 'suggestion') {
    return item.view === 'pending' ? [{ id: 'accept', label: '应用为草稿', primary: true }, { id: 'reject', label: '忽略建议' }]
      : [{ id: 'reject', label: '忽略建议' }]
  }
  if (item.kind === 'feedback') return [{ id: 'resolve', label: '标记已处理', primary: true }]
  return []
})

const requiresReason = computed(() => selected.value?.view === 'pending' && ['relation', 'comparison'].includes(selected.value.kind))

watch(() => selected.value?.key, async (_, __, onCleanup) => {
  reason.value = ''
  formError.value = ''
  feedbackAnswer.value = null
  answerError.value = ''
  answerLoading.value = false
  if (!selected.value) mobileOpen.value = false
  if (selected.value?.kind !== 'feedback') return
  let current = true
  onCleanup(() => { current = false })
  answerLoading.value = true
  try {
    const answer = await request<Answer>(`/answers/${selected.value.feedback.answer_id}`)
    if (current) feedbackAnswer.value = answer
  } catch {
    if (current) answerError.value = '暂时无法载入原回答'
  } finally {
    if (current) answerLoading.value = false
  }
}, { immediate: true })

function changeView(next: InboxView) {
  if (view.value === next) return
  view.value = next
  selectedKey.value = ''
  visibleLimit.value = 25
  mobileOpen.value = false
}

async function select(item: InboxEntry) {
  selectedKey.value = item.key
  mobileOpen.value = true
  if (!window.matchMedia('(max-width: 900px)').matches) return
  await nextTick()
  detail.value?.focus()
}

async function backToList() {
  mobileOpen.value = false
  await nextTick()
  list.value?.querySelector<HTMLElement>('[aria-current="true"]')?.focus()
}

function showMore() {
  if (shown.value.length < items.value.length) visibleLimit.value += 25
  else if (view.value !== 'tasks') { visibleLimit.value += 25; emit('more', view.value) }
}

function openEvidence(evidence: Evidence) {
  emit('source', evidence.source_id, evidence.version_id, evidence.chunk_id)
}

async function act(action: InboxAction) {
  const item = selected.value
  if (!item || props.busy) return
  const needsReason = requiresReason.value && ['accept', 'reject'].includes(action)
  if (needsReason && !reason.value.trim()) {
    formError.value = '请填写审核依据'
    reasonInput.value?.focus()
    return
  }
  formError.value = ''
  const index = items.value.findIndex(entry => entry.key === item.key)
  const nextKey = (items.value[index + 1] || items.value[index - 1])?.key
  if (!await props.perform(item, action, reason.value.trim())) return
  if (selectedKey.value && selectedKey.value !== item.key) return
  if (!items.value.some(entry => entry.key === item.key)) {
    selectedKey.value = nextKey || ''
    await nextTick()
    if (selected.value) detail.value?.focus()
    else list.value?.querySelector<HTMLElement>('button')?.focus()
  }
}
</script>

<template>
  <section class="review-inbox" :class="{ 'detail-open': mobileOpen && selected }" aria-label="审核收件箱">
    <header class="inbox-toolbar">
      <div class="inbox-tabs" aria-label="审核状态">
        <button v-for="tab in views" :key="tab.id" type="button" :aria-pressed="view === tab.id" @click="changeView(tab.id)">
          {{ tab.label }}<span v-if="tab.id !== 'history'" class="inbox-count">{{ tab.id === 'pending' ? pendingCount : taskCount }}</span>
        </button>
      </div>
      <button class="button secondary small inbox-scan" :disabled="busy || loading" @click="emit('scan')"><RefreshCw :size="14" /> 扫描 NAS Wiki 修改</button>
    </header>
    <p v-if="loadError" class="inbox-error" role="status">部分事项加载失败。<button class="text-button" :disabled="loading" @click="emit('refresh')">重新加载</button></p>
    <div class="inbox-body">
      <nav ref="list" class="inbox-list" aria-label="事项列表">
        <p v-if="!items.length" class="inbox-empty" role="status">{{ loading ? '正在加载事项…' : view === 'pending' ? '暂无待处理事项' : view === 'history' ? '暂无处理记录' : '暂无处理中的事项' }}</p>
        <ul v-else>
          <li v-for="item in shown" :key="item.key">
            <button type="button" class="inbox-item" :aria-current="item.key === selected?.key" @click="select(item)">
              <span class="inbox-item-meta">{{ item.label }}<span v-if="item.status"> · {{ item.status }}</span></span>
              <strong>{{ item.title }}</strong><ChevronRight class="inbox-arrow" :size="15" aria-hidden="true" />
            </button>
          </li>
        </ul>
        <button v-if="shown.length < items.length || extraRelations" class="button secondary small inbox-more" :disabled="loading" @click="showMore">加载更多事项</button>
      </nav>

      <article v-if="selected" ref="detail" class="inbox-detail" tabindex="-1" aria-labelledby="inbox-detail-title">
        <button class="text-button inbox-back" type="button" @click="backToList"><ArrowLeft :size="16" /> 返回列表</button>
        <header class="inbox-detail-header">
          <span class="badge">{{ selected.label }}</span><span v-if="selected.status" class="inbox-item-meta">{{ selected.status }}</span>
          <h2 id="inbox-detail-title">{{ selected.title }}</h2>
        </header>

        <template v-if="selected.kind === 'comparison'">
          <p v-if="selected.review.job?.error" class="inline-warning">{{ selected.review.job.error }}</p>
          <p v-else-if="selected.view === 'tasks'" class="subtle-note">{{ selected.review.job?.stage || '等待可审核的比较结果' }}</p>
          <div v-else class="markdown-content inbox-markdown" v-html="render(selected.review.content)" />
          <details v-if="selected.review.coverage" class="inbox-coverage">
            <summary>比较覆盖范围</summary>
            <p>{{ selected.review.coverage.processed_chunks }}/{{ selected.review.coverage.total_chunks }} 个原文片段 · {{ selected.review.coverage.processed_pairs }}/{{ selected.review.coverage.total_pairs }} 组对照</p>
            <p class="subtle-note">{{ selected.review.coverage.note }}</p>
          </details>
          <div v-if="selected.review.kind === 'duplicate' && !evidenceGroups.length" class="inbox-actions">
            <button v-for="id in selected.review.source_ids" :key="id" class="text-button" @click="emit('source', id)">{{ sourceName(id) }}</button>
          </div>
          <p v-if="selected.review.decision" class="subtle-note">审核意见 · {{ selected.review.decision }}</p>
          <p v-if="selected.view === 'pending'" class="subtle-note">记录结论只保存审核意见。资料取舍在「资料管理」处理。</p>
        </template>

        <p v-if="selected.kind === 'relation' && selected.relation.decision" class="subtle-note">审核意见 · {{ selected.relation.decision }}</p>
        <p v-if="selected.kind === 'file' && selected.file.error" class="inline-warning">{{ selected.file.error }}</p>
        <p v-if="selected.kind === 'suggestion' && selected.view === 'tasks'" class="inline-warning">请在 Wiki 更新来源并重新生成建议。</p>
        <template v-if="selected.kind === 'feedback'">
          <p>{{ selected.feedback.comment || '这条回答有帮助' }}</p>
          <p v-if="answerLoading || answerError" class="subtle-note">{{ answerLoading ? '正在加载原回答…' : answerError }}</p>
          <details v-if="feedbackAnswer" class="inbox-coverage" open>
            <summary>原回答</summary><div class="markdown-content inbox-markdown" v-html="render(feedbackAnswer.content)" />
          </details>
        </template>

        <div v-if="changedVersions.length" class="inbox-evidence">
          <section v-for="(version, index) in changedVersions" :key="version.label" class="inbox-excerpt">
            <h3>{{ version.label }}</h3><pre class="file-import-preview">{{ version.text || '正文为空' }}</pre>
            <details v-if="version.text !== versions[index].text"><summary>查看完整正文</summary><pre class="file-import-preview">{{ versions[index].text }}</pre></details>
          </section>
        </div>
        <div v-if="evidenceGroups.length" class="inbox-evidence">
          <section v-for="group in evidenceGroups" :key="group.title" class="inbox-excerpt">
            <h3>{{ group.title }}</h3>
            <div v-for="evidence in group.evidence.slice(0, 2)" :key="evidence.chunk_id" class="inbox-passage">
              <button class="evidence-reference" @click="openEvidence(evidence)">{{ evidence.title }} · {{ evidence.location }}</button>
              <p>{{ evidence.text }}</p>
            </div>
            <details v-if="group.evidence.length > 2">
              <summary>展开其余 {{ group.evidence.length - 2 }} 个片段</summary>
              <div v-for="evidence in group.evidence.slice(2)" :key="evidence.chunk_id" class="inbox-passage">
                <button class="evidence-reference" @click="openEvidence(evidence)">{{ evidence.title }} · {{ evidence.location }}</button>
                <p>{{ evidence.text }}</p>
              </div>
            </details>
          </section>
        </div>

        <div v-if="requiresReason" class="inbox-reason">
          <label for="inbox-reason">审核依据</label>
          <input id="inbox-reason" ref="reasonInput" v-model="reason" :disabled="busy" :aria-invalid="Boolean(formError)" :aria-describedby="formError ? 'inbox-form-error' : undefined" placeholder="简要写下判断依据" @input="formError = ''" />
          <p v-if="formError" id="inbox-form-error" class="warning-text" role="alert">{{ formError }}</p>
        </div>
        <div class="inbox-actions">
          <button v-for="action in actions" :key="action.id" class="button" :class="action.primary ? 'primary' : 'secondary'" :disabled="busy || (selected.kind === 'feedback' && answerLoading)" @click="act(action.id)">{{ action.label }}</button>
          <button v-if="'wiki' in selected && selected.wiki" class="text-button" @click="emit('wiki', selected.wiki)">打开 Wiki</button>
          <button v-if="selected.kind === 'comparison' && selected.view === 'tasks' && selected.review.job" class="text-button" @click="emit('jobs')">查看任务中心</button>
        </div>
      </article>
      <p v-else class="inbox-placeholder">{{ loading ? '正在读取审核记录' : '有事项时，可在此查看原文与处理进度。' }}</p>
    </div>
  </section>
</template>

<style scoped>
.review-inbox { min-width: 0; background: var(--workspace-surface); border: 1px solid var(--workspace-line); border-radius: 12px; }
.inbox-toolbar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; padding: 12px 16px; border-bottom: 1px solid var(--workspace-line); }
.inbox-tabs { display: flex; flex-wrap: wrap; gap: 4px; }
.inbox-tabs button { display: inline-flex; align-items: center; gap: 5px; min-height: 36px; padding: 6px 10px; border: 0; border-radius: 7px; color: var(--workspace-muted); background: transparent; }
.inbox-tabs button[aria-pressed="true"] { color: var(--workspace-accent); background: var(--workspace-accent-soft); font-weight: 650; }
.inbox-count { min-width: 17px; text-align: center; font-variant-numeric: tabular-nums; }
.inbox-body { display: grid; min-height: 340px; grid-template-columns: minmax(180px, min(30%, 300px)) minmax(0, 1fr); }
.inbox-list { min-width: 0; padding: 10px; border-right: 1px solid var(--workspace-line); }
.inbox-list ul { display: grid; gap: 4px; list-style: none; margin: 0; padding: 0; }
.inbox-item { position: relative; display: grid; gap: 3px; width: 100%; min-height: 56px; text-align: left; padding: 10px 30px 10px 10px; background: transparent; border: 0; border-radius: 7px; color: var(--workspace-ink); overflow-wrap: anywhere; }
.inbox-item:hover { background: var(--workspace-hover); }
.inbox-item[aria-current="true"] { background: var(--workspace-accent-soft); }
.inbox-item strong { font-size: 13px; line-height: 1.5; }
.inbox-item-meta { color: var(--workspace-muted); font-size: 12px; }
.inbox-arrow { position: absolute; right: 9px; top: calc(50% - 7px); color: var(--workspace-muted); }
.inbox-detail { min-width: 0; padding: 18px clamp(14px, 2vw, 26px) 24px; overflow-wrap: anywhere; scroll-margin-top: 60px; }
.inbox-detail > p, .inbox-detail > details, .inbox-detail > .inbox-markdown { margin: 11px 0; }
.inbox-detail-header { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 13px; }
.inbox-detail-header h2 { flex-basis: 100%; margin: 0; font-size: 20px; }
.inbox-evidence { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin: 14px 0; }
.inbox-excerpt { min-width: 0; padding: 11px; border: 1px solid var(--workspace-line); border-radius: 8px; }
.inbox-excerpt:only-child { grid-column: 1 / -1; }
.inbox-excerpt h3 { margin: 0 0 8px; font-size: 14px; }
.file-import-preview { max-height: 230px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; padding: 12px; border: 1px solid var(--workspace-line); border-radius: 8px; background: var(--workspace-bg); color: var(--workspace-ink); font: inherit; }
.inbox-passage { padding: 8px 0; border-top: 1px solid var(--workspace-line); }
.inbox-passage p { white-space: pre-wrap; margin: 4px 0 0; }
.inbox-passage .evidence-reference { overflow-wrap: anywhere; text-align: left; color: var(--workspace-accent); border-color: var(--workspace-line); }
.inbox-markdown { overflow-x: auto; }
.inbox-coverage summary, .inbox-excerpt summary { color: var(--workspace-accent); cursor: pointer; }
.inbox-reason { margin-top: 14px; }
.inbox-reason input { width: 100%; }
.inbox-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 13px; }
.inbox-actions:empty { display: none; }
.inbox-empty, .inbox-placeholder { margin: 0; padding: 15px; color: var(--workspace-muted); }
.inbox-error { padding: 0 16px; }
.inbox-more { margin: 10px; }
.inbox-back { display: none; }
@media (max-width: 900px) {
  .inbox-body { display: block; min-height: 0; }
  .inbox-list { border-right: 0; }
  .inbox-detail, .inbox-placeholder, .detail-open .inbox-list, .detail-open .inbox-toolbar { display: none; }
  .detail-open .inbox-detail { display: block; }
  .inbox-back { display: inline-flex; min-height: 44px; align-items: center; margin: -8px 0 8px; }
  .inbox-evidence { grid-template-columns: 1fr; }
  .inbox-tabs button, .inbox-actions button, .inbox-scan, .inbox-more { min-height: 44px; }
  .inbox-reason input { font-size: 16px; }
}
</style>
