<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { ArrowRight, FlaskConical, Plus, RotateCcw, Search } from 'lucide-vue-next'
import { request } from './api'
import { billingPurpose, costsLabel, numberLabel } from './billing'
import type { UsageTotals } from './billing'
import EvaluationAnchorPicker from './EvaluationAnchorPicker.vue'
import type { Category, EvaluationDraft, Evidence, Source, SourceDetails, Version } from './types'

type Mode = 'keyword' | 'hybrid' | 'vector'
type Target = { source_id: string; version_id: string | null; location?: string | null; chunk_id?: string | null }
type Definition = { query: string; category_id: string | null; source_ids?: string[]; historical: boolean; expectation: 'matches' | 'empty'; targets: Target[]; expected_facts?: string[] }
type Case = Definition & { id: string; enabled: boolean }
type Ticket = Pick<Evidence, 'chunk_id' | 'source_id' | 'version_id' | 'title' | 'version' | 'location'>
type Trial = { requested: Mode; mode?: Mode; evidence?: Evidence[]; warnings?: string[]; error?: string; elapsed: number }
type CaseResult = { case_id: string; status: 'passed' | 'failed' | 'error'; match_rank: number | null; matches: (Target & { rank: number | null })[]; evidence: Ticket[]; elapsed_ms: number; error?: string; answer_state?: string; facts?: { text: string; matched: boolean }[] }
type Run = { id: string; created_at: string; corpus_revision: number; case_fingerprint: string; limit: number; mode: Mode | 'online'; replay_id: string | null; total: number; passed: number; errors: number; duration_ms: number; configuration_revision?: number | null; model_usage?: UsageTotals }
type RunInput = { limit: number; replay_id?: string; allow_online: boolean; case_ids: string[]; preview_fingerprint?: string }
type Preview = {
  fingerprint: string; limit: number; chat_ready: boolean; estimate: UsageTotals
  scopes: { question: string; category: string; sources: string[] }[]
  models: { model: string; provider: string; purpose: string; priced: boolean; fallback: boolean }[]
}
type Report = Run & { cases: (Definition & { id: string })[]; results: CaseResult[] }

const props = defineProps<{ categories: Category[]; sources: Source[]; embeddingEnabled: boolean; initialReportId?: string; draft?: EvaluationDraft | null }>()
const emit = defineEmits<{ 'open-evidence': [sourceId: string, versionId: string, chunkId: string]; 'draft-opened': [] }>()
const labels = { keyword: '关键词', hybrid: '混合检索', vector: '向量检索' }
const statusLabels = { passed: '通过', failed: '未通过', error: '需检查' }
const answerStates: Record<string, string> = { verified: '引用已核验', no_evidence: '证据不足已拒答', verification_failed: '引用核验未通过', local_sensitive: '该题只允许本地查证', unconfigured: '问答模型未配置', model_error: '模型服务异常' }
const reportTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', fractionalSecondDigits: 3, hour12: false,
})
const tab = ref<'test' | 'cases'>('test')
const query = ref('')
const category = ref('')
const historical = ref(false)
const limit = ref(8)
const modes = ref<Mode[]>(['keyword'])
const activeModes = computed(() => modes.value.filter(mode => mode === 'keyword' || props.embeddingEnabled))
const trials = ref<Trial[]>([])
const tested = ref<{ query: string; category_id: string | null; historical: boolean } | null>(null)
const testing = ref(false)
const working = ref(false)
const databaseError = ref('')
const message = ref('')
const cases = ref<Case[]>([])
const runs = ref<Run[]>([])
const report = ref<Report | null>(null)
const baseline = ref<Report | null>(null)
const caseLimit = ref(8)
const onlineIds = ref<string[]>([])
const onlinePreview = ref<{ data: Preview; input: RunInput; previous: Report | null } | null>(null)
const previewRegion = ref<HTMLElement | null>(null)
const factDraft = ref('')
const feedbackNote = ref('')
const baselineId = ref('')
const editingId = ref('')
const form = ref<(Definition & { enabled: boolean }) | null>(null)
const formQuestion = ref<HTMLTextAreaElement | null>(null)
const targetPicker = ref('')
const anchorTarget = ref<Target | null>(null)
const activeCount = computed(() => cases.value.filter(item => item.enabled).length)
const sourceName = (id: string) => props.sources.find(source => source.id === id)?.title ?? '资料已删除'
const categoryName = (id: string | null) => id ? props.categories.find(item => item.id === id)?.name ?? '分类已删除' : '全部分类'
const versionsBySource = ref<Record<string, Version[]>>({})
const versionOptions = (id: string) => versionsBySource.value[id] ?? []
async function loadVersions(id: string) {
  try {
    const data = await request<SourceDetails>(`/sources/${id}/details`)
    versionsBySource.value[id] = data.versions.filter(version => version.status === 'ready')
  } catch (error) { databaseError.value = errorText(error) }
}
function reportLabel(run: Run) {
  const timestamp = /Z$|[+-]\d\d:\d\d$/.test(run.created_at) ? run.created_at : `${run.created_at}Z`
  return `${reportTime.format(new Date(timestamp))} · ${run.mode === 'online' ? '联机' : '本地'} · ${run.passed}/${run.total} · 资料库 v${run.corpus_revision}`
}
const targets = computed(() => props.sources.filter(source =>
  (!form.value?.category_id || source.category_id === form.value.category_id)
  && (!form.value?.source_ids?.length || form.value.source_ids.includes(source.id)),
))
const comparison = computed(() => {
  if (!report.value || !baseline.value) return null
  const sameScope = report.value.corpus_revision === baseline.value.corpus_revision
  const sameParameters = report.value.limit === baseline.value.limit && report.value.mode === baseline.value.mode
    && report.value.configuration_revision === baseline.value.configuration_revision
  const sameCases = report.value.case_fingerprint === baseline.value.case_fingerprint
  const before = new Map(baseline.value.results.map(item => [item.case_id, item]))
  return { comparable: sameScope && sameParameters && sameCases, before,
    changes: [!sameScope && '资料库版本', !sameParameters && '检索参数', !sameCases && '题库定义'].filter(Boolean).join('、') }
})

function open(item: Ticket) {
  emit('open-evidence', item.source_id, item.version_id, item.chunk_id)
}

function errorText(error: unknown) {
  return error instanceof Error ? error.message : '操作未完成，请重试。'
}

async function testRetrieval() {
  if (!query.value.trim() || !activeModes.value.length || testing.value) return
  const input = { query: query.value.trim(), category_id: category.value || null, historical: historical.value }
  const requested = [...activeModes.value]
  const requestedLimit = limit.value
  testing.value = true
  trials.value = []
  tested.value = input
  try {
    trials.value = await Promise.all(requested.map(async mode => {
      const start = performance.now()
      try {
        const result = await request<{ mode: Mode; evidence: Evidence[]; warnings: string[] }>('/search', 'POST', {
          ...input, mode, limit: requestedLimit,
        })
        return { requested: mode, ...result, elapsed: Math.round(performance.now() - start) }
      } catch (error) {
        return { requested: mode, elapsed: Math.round(performance.now() - start), error: errorText(error) }
      }
    }))
  } finally {
    testing.value = false
  }
}

async function refresh() {
  const [items, history] = await Promise.all([
    request<Case[]>('/evaluation/cases'), request<Run[]>('/evaluation/runs'),
  ])
  cases.value = items
  onlineIds.value = onlineIds.value.filter(id => items.some(item => item.id === id && item.enabled && !item.historical))
  runs.value = history
}

async function manage(action: () => Promise<void>) {
  if (working.value) return
  working.value = true
  databaseError.value = ''
  message.value = ''
  try { await action() } catch (error) { databaseError.value = errorText(error) }
  finally { working.value = false }
}

async function editCase(item?: Case, fromTest = false, hit?: Evidence, draft?: EvaluationDraft) {
  tab.value = 'cases'
  editingId.value = item?.id || ''
  targetPicker.value = ''
  anchorTarget.value = null
  databaseError.value = ''
  const seed = fromTest ? tested.value : null
  feedbackNote.value = draft?.feedback_note || ''
  factDraft.value = (item?.expected_facts || []).join('\n')
  form.value = {
    query: item?.query ?? seed?.query ?? draft?.query ?? '', category_id: item?.category_id ?? seed?.category_id ?? draft?.category_id ?? null,
    source_ids: [...(item?.source_ids ?? draft?.source_ids ?? [])],
    historical: item?.historical ?? seed?.historical ?? false, expectation: item?.expectation || 'matches',
    enabled: item?.enabled ?? true, targets: item?.targets.map(target => ({ ...target })) || [],
  }
  if (hit) form.value.targets.push({
    source_id: hit.source_id, version_id: hit.version_id, location: hit.location, chunk_id: hit.chunk_id,
  })
  for (const target of form.value.targets) void loadVersions(target.source_id)
  await nextTick()
  formQuestion.value?.focus()
}

function addTarget() {
  if (!form.value || !targetPicker.value || form.value.targets.length >= 8) return
  form.value.targets.push({ source_id: targetPicker.value, version_id: null })
  void loadVersions(targetPicker.value)
  targetPicker.value = ''
}

function setAnchor(target: Target, location: string | null, chunkId: string | null) {
  target.location = location
  target.chunk_id = chunkId
  anchorTarget.value = null
}

function chooseAnchor(location: string, chunkId: string | null) {
  if (anchorTarget.value) setAnchor(anchorTarget.value, location, chunkId)
}

function anchorLabel(target: Target) {
  return target.chunk_id ? `${target.location || '原文'} · 指定片段` : target.location || '任一位置'
}

function saveCase() {
  if (!form.value) return
  const expectsMatches = form.value.expectation === 'matches'
  const body = { ...form.value, targets: expectsMatches ? form.value.targets : [],
    expected_facts: expectsMatches ? factDraft.value.split('\n').map(item => item.trim()).filter(Boolean) : [] }
  const id = editingId.value
  void manage(async () => {
    await request<Case>(id ? `/evaluation/cases/${id}` : '/evaluation/cases', id ? 'PUT' : 'POST', body)
    form.value = null
    await refresh()
    message.value = '题目已保存。'
  })
}

function chooseReport(id: string) {
  void manage(async () => {
    const selected = await request<Report>(`/evaluation/runs/${id}`)
    report.value = selected
    baseline.value = null
    baselineId.value = ''
  })
}

function chooseBaseline() {
  const id = baselineId.value
  if (!id) { baseline.value = null; return }
  void manage(async () => { baseline.value = await request<Report>(`/evaluation/runs/${id}`) })
}

function runCases(replay = false, online = false) {
  const previous = replay ? report.value : null
  const useOnline = online || previous?.mode === 'online'
  const input: RunInput = {
    limit: caseLimit.value, replay_id: previous?.id, allow_online: useOnline,
    case_ids: online && !replay ? [...onlineIds.value] : [],
  }
  onlinePreview.value = null
  if (useOnline) {
    void manage(async () => {
      const data = await request<Preview>('/evaluation/preview', 'POST', input)
      onlinePreview.value = { data, input, previous }
      await nextTick()
      previewRegion.value?.focus()
    })
  } else executeRun(input, previous)
}

function confirmPreview() {
  const preview = onlinePreview.value
  if (!preview || !preview.data.chat_ready) return
  onlinePreview.value = null
  executeRun({ ...preview.input, preview_fingerprint: preview.data.fingerprint }, preview.previous)
}

function executeRun(input: RunInput, previous: Report | null) {
  void manage(async () => {
    const result = await request<Report>('/evaluation/runs', 'POST', input)
    report.value = result
    baseline.value = previous
    baselineId.value = previous?.id || ''
    await refresh()
    message.value = '评估报告已保存。'
  })
}

onMounted(() => {
  if (props.draft) {
    void editCase(undefined, false, undefined, props.draft)
    emit('draft-opened')
  }
  if (props.initialReportId) tab.value = 'cases'
  void manage(async () => {
    await refresh()
    if (props.initialReportId) report.value = await request<Report>(`/evaluation/runs/${props.initialReportId}`)
  })
})
</script>

<template>
  <div class="retrieval-lab">
    <nav class="source-tabs" aria-label="检索与评估功能">
      <button type="button" :class="['source-tab', { active: tab === 'test' }]" :aria-current="tab === 'test' ? 'page' : undefined" @click="tab = 'test'">检索测试</button>
      <button type="button" :class="['source-tab', { active: tab === 'cases' }]" :aria-current="tab === 'cases' ? 'page' : undefined" @click="tab = 'cases'">评估题库</button>
    </nav>

    <template v-if="tab === 'test'">
      <form class="panel lab-form" @submit.prevent="testRetrieval">
        <h3>检查检索结果</h3>
        <label>测试问题<textarea v-model="query" rows="3" maxlength="2000" required placeholder="输入一个应当能找到原文的问题" /></label>
        <div class="lab-fields">
          <label>分类<select v-model="category"><option value="">全部分类</option><option v-for="item in categories" :key="item.id" :value="item.id">{{ item.name }}</option></select></label>
          <label>每种模式返回条数<input v-model.number="limit" type="number" min="1" max="30" required /></label>
          <label class="inline-check"><input v-model="historical" type="checkbox" />包含历史版本</label>
        </div>
        <fieldset class="lab-modes"><legend>检索方式</legend>
          <label v-for="mode in (['keyword', 'hybrid', 'vector'] as const)" :key="mode" class="inline-check">
            <input v-model="modes" type="checkbox" :value="mode" :disabled="mode !== 'keyword' && !embeddingEnabled" />{{ labels[mode] }}
          </label>
        </fieldset>
        <p v-if="!embeddingEnabled" class="subtle-note">配置并建立向量索引后可以测试混合和向量检索。</p>
        <p v-else-if="activeModes.some(mode => mode !== 'keyword')" class="inline-warning">混合和向量检索可能把问题或候选片段发送给已配置的模型平台。</p>
        <div class="lab-actions"><button class="button primary" type="submit" :disabled="testing || !query.trim() || !activeModes.length"><Search :size="16" />{{ testing ? '正在检索…' : '运行测试' }}</button></div>
      </form>
      <p v-if="testing" role="status" class="subtle-note">正在获取所选模式的检索结果。</p>
      <section v-if="trials.length && tested" aria-label="检索结果" class="lab-results">
        <div class="lab-result-header"><div><h3>检索结果</h3><p>{{ tested.query }} · {{ categoryName(tested.category_id) }}{{ tested.historical ? ' · 含历史版本' : '' }}</p></div><button type="button" class="button secondary" @click="editCase(undefined, true)"><Plus :size="16" />把问题加入题库</button></div>
        <div class="lab-result-grid">
          <article v-for="trial in trials" :key="trial.requested" class="panel lab-result">
            <div class="panel-heading"><h4>{{ labels[trial.requested] }}</h4><span class="badge neutral">{{ trial.elapsed }} ms</span></div>
            <p v-if="trial.error" class="inline-warning" role="alert">{{ trial.error }}</p>
            <template v-else>
              <p class="subtle-note">{{ trial.evidence?.length || 0 }} 个片段<span v-if="trial.mode && trial.mode !== trial.requested"> · 实际使用{{ labels[trial.mode] }}</span></p>
              <p v-for="warning in trial.warnings" :key="warning" class="inline-warning">{{ warning }}</p>
              <ol v-if="trial.evidence?.length" class="lab-ranks">
                <li v-for="item in trial.evidence" :key="item.chunk_id">
                  <div><strong>{{ item.title }}</strong><small>{{ item.location }} · v{{ item.version }}{{ item.historical ? ' · 历史' : '' }}</small></div>
                  <p>{{ item.text }}</p>
                  <div class="ask-actions"><button type="button" class="text-button" @click="open(item)">定位原文 <ArrowRight :size="14" /></button><button type="button" class="text-button" @click="editCase(undefined, true, item)">以此片段出题</button></div>
                </li>
              </ol>
              <p v-else class="empty-state compact">当前范围没有命中。可尝试更短的关键词或调整分类。</p>
            </template>
          </article>
        </div>
      </section>
    </template>

    <template v-else>
      <p v-if="databaseError" class="inline-warning" role="alert">{{ databaseError }} <button type="button" class="text-button" @click="manage(refresh)">刷新题库和报告</button></p>
      <p v-if="message || working" class="subtle-note" role="status">{{ working ? '正在处理…' : message }}</p>
      <form v-if="form" class="panel lab-form" aria-label="评估用例" @submit.prevent="saveCase">
        <h3>{{ editingId ? '编辑用例' : '新建用例' }}</h3>
        <p v-if="feedbackNote" class="subtle-note">原反馈 · {{ feedbackNote }}</p>
        <label>问题<textarea ref="formQuestion" v-model="form.query" rows="2" maxlength="2000" required /></label>
        <div class="lab-fields">
          <label>分类<select v-model="form.category_id" @change="form.targets = []; form.source_ids = []; targetPicker = ''; anchorTarget = null"><option :value="null">全部分类</option><option v-for="item in categories" :key="item.id" :value="item.id">{{ item.name }}</option></select></label>
          <label>预期结果<select v-model="form.expectation"><option value="matches">命中预期证据</option><option value="empty">没有检索结果</option></select></label>
          <label class="inline-check"><input v-model="form.historical" type="checkbox" />包含历史版本</label>
        </div>
        <p v-if="form.source_ids?.length" class="subtle-note">复用原问答范围 · {{ form.source_ids.map(sourceName).join('、') }} <button type="button" class="text-button" @click="form.source_ids = []">使用整个分类</button></p>
        <div v-if="form.expectation === 'matches'" class="lab-targets">
          <div class="lab-actions"><label>预期资料<select v-model="targetPicker"><option value="">请选择</option><option v-for="source in targets" :key="source.id" :value="source.id">{{ source.title }}</option></select></label><button class="button secondary" type="button" :disabled="!targetPicker || form.targets.length >= 8" @click="addTarget">添加</button></div>
          <div v-for="(target, index) in form.targets" :key="index" class="lab-target">
            <strong>{{ sourceName(target.source_id) }}</strong>
            <label>预期版本<select v-model="target.version_id" @change="setAnchor(target, null, null)"><option :value="null">任一命中版本</option><option v-for="version in versionOptions(target.source_id)" :key="version.id" :value="version.id">v{{ version.number }}</option></select></label>
            <div v-if="target.version_id" class="ask-actions"><small>{{ anchorLabel(target) }}</small><button type="button" class="text-button" @click="anchorTarget = target">指定页码或片段</button><button v-if="target.location || target.chunk_id" type="button" class="text-button" @click="setAnchor(target, null, null)">清除位置</button></div>
            <button class="text-button" type="button" @click="form.targets.splice(index, 1); anchorTarget = null">移除</button>
          </div>
          <EvaluationAnchorPicker v-if="anchorTarget?.version_id" :key="`${anchorTarget.source_id}-${anchorTarget.version_id}`"
            :source-id="anchorTarget.source_id" :version-id="anchorTarget.version_id"
            @choose="chooseAnchor" @original="(sourceId, versionId, chunkId) => emit('open-evidence', sourceId, versionId, chunkId)" @close="anchorTarget = null" />
          <label>预期事实短语（联机评估选填）<textarea v-model="factDraft" rows="2" placeholder="每行一条，例如 每14天" /></label>
        </div>
        <label class="inline-check"><input v-model="form.enabled" type="checkbox" />在题库运行时启用</label>
        <div class="lab-actions"><button class="button primary" type="submit" :disabled="working || !form.query.trim() || (form.expectation === 'matches' && !form.targets.length)">保存用例</button><button class="button secondary" type="button" @click="form = null">取消</button></div>
      </form>
      <section class="panel lab-form" aria-label="题库列表">
        <div class="panel-heading"><h3>题库 · {{ activeCount }} 题启用</h3><button type="button" class="button secondary" :disabled="cases.length >= 30" @click="editCase()"><Plus :size="16" />新建用例</button></div>
        <p v-if="!cases.length && !working" class="subtle-note">还没有用例。可用你自己的资料建立命中题和无结果题。</p>
        <ul v-if="cases.length" class="lab-list"><li v-for="item in cases" :key="item.id"><div><strong>{{ item.query }}</strong><small>{{ categoryName(item.category_id) }} · {{ item.expectation === 'empty' ? '预期无结果' : `预期命中 ${item.targets.length} 个条件` }}{{ item.enabled ? '' : ' · 已停用' }}</small></div><label class="inline-check"><input v-model="onlineIds" type="checkbox" :value="item.id" :aria-label="`选择联机题目 ${item.query}`" :disabled="!item.enabled || item.historical || (onlineIds.length >= 5 && !onlineIds.includes(item.id))" />联机</label><button class="text-button" type="button" @click="editCase(item)">编辑</button></li></ul>
        <form class="lab-actions" @submit.prevent="runCases()"><label>检查前 K 条<input v-model.number="caseLimit" type="number" min="1" max="30" required /></label><button class="button primary" type="submit" :disabled="working || !activeCount"><FlaskConical :size="16" />运行本地评估</button><button v-if="onlineIds.length" class="button secondary" type="button" :disabled="working" @click="runCases(false, true)">预览联机评估（{{ onlineIds.length }} 题）</button></form>
        <p v-if="onlineIds.length" class="subtle-note">联机评估会检查模型回答是否有有效引用，是否覆盖预期事实，以及无证据时是否拒答。</p>
      </section>

      <section v-if="onlinePreview" ref="previewRegion" class="panel lab-form" aria-label="联机评估预览" tabindex="-1">
        <h3>联机评估预览</h3>
        <p>本轮 {{ onlinePreview.data.scopes.length }} 题，每题检索前 {{ onlinePreview.data.limit }} 条。确认后会把问题和检索到的原文发送到适用的平台。</p>
        <ul class="lab-list">
          <li v-for="(scope, index) in onlinePreview.data.scopes" :key="index"><div><strong>{{ scope.question }}</strong><small>{{ scope.category }}{{ scope.sources.length ? ' · ' + scope.sources.join('、') : '' }}</small></div></li>
        </ul>
        <div v-if="onlinePreview.data.models.length"><strong>可能调用的模型</strong><ul class="lab-list">
          <li v-for="(model, index) in onlinePreview.data.models" :key="index">
            {{ billingPurpose[model.purpose] }} · {{ model.provider }} · {{ model.model }}{{ model.fallback ? '（备用）' : '' }}{{ model.priced ? '' : ' · 未设置单价' }}
          </li>
        </ul></div>
        <p><strong>预计费用 {{ costsLabel(onlinePreview.data.estimate.amounts) }}</strong><br />普通输入约 {{ numberLabel(onlinePreview.data.estimate.tokens.input) }} Token，输出约 {{ numberLabel(onlinePreview.data.estimate.tokens.output) }} Token。</p>
        <p class="subtle-note">按每题一次生成和一次核验估算。重试、备用模型、缓存折扣及未知单价会影响实际费用。</p>
        <p v-if="!onlinePreview.data.chat_ready" class="inline-warning">请先配置可用的问答模型。</p>
        <div class="lab-actions"><button type="button" class="button primary" :disabled="working || !onlinePreview.data.chat_ready" @click="confirmPreview">确认运行联机评估</button><button type="button" class="button secondary" @click="onlinePreview = null">取消</button></div>
      </section>

      <section v-if="runs.length" class="panel lab-form" aria-label="评估报告">
        <h3>评估报告</h3>
        <div class="lab-fields">
          <label>报告<select :value="report?.id || ''" :disabled="working" @change="chooseReport(($event.target as HTMLSelectElement).value)"><option value="" disabled>选择报告</option><option v-for="run in runs" :key="run.id" :value="run.id">{{ reportLabel(run) }}</option></select></label>
          <label v-if="report">比较基线<select v-model="baselineId" :disabled="working" @change="chooseBaseline"><option value="">请选择另一份报告</option><option v-for="run in runs.filter(item => item.id !== report?.id)" :key="run.id" :value="run.id">{{ reportLabel(run) }}</option></select></label>
        </div>
        <template v-if="report">
          <div class="lab-result-header"><div><strong>{{ report.passed }}/{{ report.total }} 题通过</strong><p>资料库 v{{ report.corpus_revision }} · {{ report.mode === 'online' ? '联机问答' : '关键词' }}前 {{ report.limit }} 条 · {{ report.duration_ms }} ms<span v-if="report.errors"> · {{ report.errors }} 题需检查</span></p><p v-if="report.model_usage">{{ report.model_usage.calls }} 次模型调用 · {{ costsLabel(report.model_usage.amounts) }}<span v-if="report.model_usage.unpriced"> · {{ report.model_usage.unpriced }} 次尚无法完整估价</span></p></div><button class="button secondary" type="button" :disabled="working" @click="runCases(true)"><RotateCcw :size="16" />用此题库重跑</button></div>
          <p v-if="comparison && !comparison.comparable" class="inline-warning">{{ comparison.changes }} 有变化，两次成绩需分别解读。</p>
          <p v-if="comparison?.comparable && baseline" class="subtle-note">同条件对照，基线 {{ baseline.passed }}/{{ baseline.total }}，本次 {{ report.passed }}/{{ report.total }}。</p>
          <details v-for="(result, index) in report.results" :key="result.case_id" class="lab-case-detail">
            <summary><span>{{ report.cases[index].query }}</span><span :class="['badge', result.status === 'passed' ? 'ready' : 'stale']">{{ statusLabels[result.status] }}</span></summary>
            <p class="subtle-note">{{ categoryName(report.cases[index].category_id) }} · {{ result.elapsed_ms }} ms · {{ result.evidence.length }} 个片段<span v-if="result.match_rank"> · 首次命中第 {{ result.match_rank }} 条</span></p>
            <p v-if="result.error" class="inline-warning">{{ result.error }}</p>
            <p v-if="result.answer_state" class="subtle-note">{{ answerStates[result.answer_state] || result.answer_state }}</p>
            <ul v-if="result.facts?.length" class="lab-list"><li v-for="fact in result.facts" :key="fact.text">{{ fact.text }} · {{ fact.matched ? '命中' : '未命中' }}</li></ul>
            <p v-if="comparison?.comparable && comparison.before.get(result.case_id)" class="subtle-note">基线{{ statusLabels[comparison.before.get(result.case_id)!.status] }}<span v-if="comparison.before.get(result.case_id)?.match_rank"> · 首次命中第 {{ comparison.before.get(result.case_id)?.match_rank }} 条</span></p>
            <ul v-if="result.matches.length" class="lab-list"><li v-for="(target, index) in result.matches" :key="index">{{ sourceName(target.source_id) }} · {{ anchorLabel(target) }} · {{ target.rank ? `第 ${target.rank} 条` : '未命中' }}<button v-if="target.version_id && target.chunk_id" type="button" class="text-button" @click="emit('open-evidence', target.source_id, target.version_id, target.chunk_id)">查看预期片段</button></li></ul>
            <ol v-if="result.evidence.length" class="lab-rank-links"><li v-for="item in result.evidence" :key="item.chunk_id"><button class="text-button" type="button" @click="open(item)">{{ item.title }} · {{ item.location }} · v{{ item.version }}</button></li></ol>
          </details>
        </template>
      </section>
    </template>
  </div>
</template>

<style scoped>
.retrieval-lab, .lab-form, .lab-results, .lab-targets { display: grid; gap: 14px; }
.lab-form { padding: 20px; }
.lab-form h3, .lab-result-header h3, .lab-result h4 { margin: 0; }
.lab-fields, .lab-actions, .lab-target, .lab-result-header { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 12px; }
.lab-fields > label { flex: 1 1 155px; min-width: 0; }
.lab-fields select { width: 100%; }
.lab-actions input[type='number'] { width: 120px; }
.lab-modes { display: flex; flex-wrap: wrap; gap: 16px; border: 1px solid var(--line); border-radius: 8px; padding: 8px 12px 12px; }
.lab-modes legend { padding: 0 5px; }
.lab-form .inline-check { align-self: center; }
.lab-result-header { justify-content: space-between; align-items: center; }
.lab-result-header p { margin: 4px 0 0; overflow-wrap: anywhere; }
.lab-result-grid { display: grid; gap: 14px; grid-template-columns: repeat(auto-fit, minmax(min(300px, 100%), 1fr)); }
.lab-result { padding: 15px; min-width: 0; }
.lab-ranks, .lab-rank-links { margin: 10px 0; padding-inline-start: 24px; }
.lab-ranks li { border-top: 1px solid var(--line); padding: 10px 0; overflow-wrap: anywhere; }
.lab-ranks li p { max-height: 8rem; overflow: auto; white-space: pre-wrap; margin: 6px 0; }
.lab-ranks small, .lab-list small { display: block; margin-top: 3px; }
.lab-list { list-style: none; margin: 0; padding: 0; }
.lab-list li, .lab-case-detail { border-top: 1px solid var(--line); padding: 10px 0; }
.lab-list li { display: flex; justify-content: space-between; gap: 12px; overflow-wrap: anywhere; }
.lab-case-detail summary { display: flex; justify-content: space-between; align-items: center; gap: 8px; cursor: pointer; overflow-wrap: anywhere; }
.lab-case-detail summary::before { content: '▸'; }
.lab-case-detail[open] summary::before { content: '▾'; }
.lab-case-detail summary > span:first-child { flex: 1; }
</style>
