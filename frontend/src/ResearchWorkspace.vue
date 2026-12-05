<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { ArrowRight, Plus, Search } from 'lucide-vue-next'
import { request } from './api'
import type { Category, Source } from './types'

type Plan = { title: string; category_id: string | null; source_ids: string[]; questions: string[]; limit: number }
type Project = Plan & { id: string; revision: number; updated_at: string }
type RunSummary = { id: string; project_id: string; title: string; corpus_revision: number; created_at: string
  questions: number; evidence_count: number; finding_count: number }
type Ticket = { chunk_id: string; source_id: string; version_id: string; number: number; status: 'current' | 'historical' | 'missing'
  title?: string; version?: number; location?: string; text?: string }
type Finding = { text: string; citations: number[]; current: boolean }
type Report = RunSummary & { plan: Plan; project_revision: number; revision: number; evidence: Ticket[]; findings: Finding[]
  steps: { query: string; citations: number[]; warnings: string[] }[] }

const props = defineProps<{ categories: Category[]; sources: Source[]; seed?: Partial<Plan> | null }>()
const emit = defineEmits<{ 'open-evidence': [sourceId: string, versionId: string, chunkId: string] }>()
const emptyPlan = (): Plan => ({ title: '', category_id: null, source_ids: [], questions: [''], limit: 6 })
const projects = ref<Project[]>([])
const project = ref<Project | null>(null)
const form = ref<Plan>({ ...emptyPlan(), ...props.seed })
const formRegion = ref<HTMLElement | null>(null)
const runs = ref<RunSummary[]>([])
const report = ref<Report | null>(null)
const error = ref('')
const notice = ref('')
const busy = ref(false)
const sourceQuery = ref('')
const findingDraft = ref('')
const findingCitations = ref<number[]>([])
const editingFinding = ref<number | null>(null)
const findingText = ref<HTMLTextAreaElement | null>(null)
const lastProjectKey = 'kb-last-research-project'
const sourceName = (id: string) => props.sources.find(source => source.id === id)?.title || '资料已删除'
const categoryName = (id: string | null) => id ? props.categories.find(cat => cat.id === id)?.name || '分类已删除' : '全部分类'
const reportTime = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })

function copyPlan(plan: Plan): Plan {
  return { title: plan.title, category_id: plan.category_id, source_ids: [...plan.source_ids], questions: [...plan.questions], limit: plan.limit }
}
const dirty = computed(() => JSON.stringify(form.value) !== JSON.stringify(project.value ? copyPlan(project.value) : emptyPlan()))
const scopedSources = computed(() => props.sources.filter(source => !form.value.category_id || source.category_id === form.value.category_id))
const matchingSources = computed(() => scopedSources.value.filter(source => source.title.toLowerCase().includes(sourceQuery.value.trim().toLowerCase())))
const scopeInvalid = computed(() => form.value.source_ids.some(id => !scopedSources.value.some(source => source.id === id)))
const ready = computed(() => Boolean(form.value.title.trim() && form.value.questions.some(item => item.trim()) && !scopeInvalid.value))

function resetFinding() {
  editingFinding.value = null
  findingDraft.value = ''
  findingCitations.value = []
}

function confirmSwitch() {
  return !dirty.value || window.confirm('研究计划有尚未保存的编辑。继续切换？')
}

async function task(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try { await action() }
  catch (failure) { error.value = failure instanceof Error ? failure.message : '操作未完成，请重试。' }
  finally { busy.value = false }
}

async function loadProjects() {
  projects.value = await request<Project[]>('/research')
}

async function loadReport(id: string) {
  if (!project.value) return
  report.value = await request<Report>(`/research/${project.value.id}/runs/${id}`)
  resetFinding()
}

async function loadRuns() {
  if (!project.value) return
  runs.value = await request<RunSummary[]>(`/research/${project.value.id}/runs`)
}

function choose(item: Project) {
  if (busy.value || project.value?.id === item.id || !confirmSwitch()) return
  void task(() => openProject(item))
}

async function openProject(item: Project) {
  project.value = item
  form.value = copyPlan(item)
  sessionStorage.setItem(lastProjectKey, item.id)
  runs.value = []
  report.value = null
  resetFinding()
  await loadRuns()
  if (runs.value[0]) await loadReport(runs.value[0].id)
}

function newPlan() {
  if (busy.value || !confirmSwitch()) return
  project.value = null
  sessionStorage.removeItem(lastProjectKey)
  report.value = null
  runs.value = []
  form.value = emptyPlan()
  sourceQuery.value = ''
  resetFinding()
  notice.value = ''
  error.value = ''
  void nextTick(() => formRegion.value?.querySelector('input')?.focus())
}

async function savePlan() {
  const current = project.value
  if (current && !dirty.value) return current
  const data = { ...form.value, title: form.value.title.trim(), questions: form.value.questions.map(q => q.trim()).filter(Boolean) }
  const saved = current
    ? await request<Project>(`/research/${current.id}`, 'PUT', { ...data, revision: current.revision })
    : await request<Project>('/research', 'POST', data)
  project.value = saved
  sessionStorage.setItem(lastProjectKey, saved.id)
  form.value = copyPlan(saved)
  projects.value = [saved, ...projects.value.filter(item => item.id !== saved.id)]
  return saved
}

function save() {
  if (ready.value) void task(async () => { await savePlan(); notice.value = '研究计划已保存。' })
}

function run() {
  if (!ready.value) return
  void task(async () => {
    const saved = await savePlan()
    report.value = await request<Report>(`/research/${saved.id}/runs`, 'POST', { revision: saved.revision })
    resetFinding()
    await loadRuns()
    notice.value = '本轮检索已保存。'
    await nextTick()
    document.getElementById('research-report')?.scrollIntoView({ block: 'start' })
  })
}

async function appendQuestion() {
  if (form.value.questions.length >= 10 || form.value.questions.at(-1) === '') return
  form.value.questions.push('')
  await nextTick()
  formRegion.value?.querySelector<HTMLTextAreaElement>(`#research-question-${form.value.questions.length - 1}`)?.focus()
}

function continueRun() {
  if (!report.value || !confirmSwitch()) return
  form.value = copyPlan(report.value.plan)
  void appendQuestion()
  formRegion.value?.scrollIntoView({ block: 'start' })
}

function openTicket(number: number) {
  const ticket = report.value?.evidence[number - 1]
  if (ticket && ticket.status !== 'missing') emit('open-evidence', ticket.source_id, ticket.version_id, ticket.chunk_id)
}

function useTicket(number: number) {
  if (findingCitations.value.length >= 8) return
  if (!findingCitations.value.includes(number)) findingCitations.value.push(number)
  findingText.value?.focus()
}

function editFinding(finding: Finding, index: number) {
  editingFinding.value = index
  findingDraft.value = finding.text
  findingCitations.value = [...finding.citations]
  findingText.value?.focus()
}

function saveFinding() {
  const current = report.value
  if (!current || !findingDraft.value.trim() || !findingCitations.value.length) return
  const list = current.findings.map(found => ({ text: found.text, citations: found.citations }))
  const data = { text: findingDraft.value.trim(), citations: [...findingCitations.value] }
  if (editingFinding.value === null) list.push(data)
  else list.splice(editingFinding.value, 1, data)
  writeFindings(current, list)
}

function removeFinding(index: number) {
  const current = report.value
  if (current && window.confirm('移除这条研究结论？')) {
    writeFindings(current, current.findings.filter((_, i) => i !== index))
  }
}

function writeFindings(current: Report, findings: Pick<Finding, 'text' | 'citations'>[]) {
  void task(async () => {
    report.value = await request<Report>(`/research/${current.project_id}/runs/${current.id}/findings`, 'PUT', {
      revision: current.revision, findings,
    })
    runs.value = runs.value.map(row => row.id === current.id ? { ...row, finding_count: findings.length } : row)
    resetFinding()
    notice.value = '研究结论已保存。'
  })
}

onMounted(() => task(async () => {
  await loadProjects()
  const previous = projects.value.find(item => item.id === sessionStorage.getItem(lastProjectKey))
  if (!props.seed && previous) await openProject(previous)
}))
</script>

<template>
  <div class="research">
    <aside class="panel research-sidebar" aria-label="研究项目">
      <div class="panel-heading"><h2>研究项目</h2><button type="button" class="button secondary small" :disabled="busy" @click="newPlan"><Plus :size="15" />新建</button></div>
      <p v-if="!projects.length && !busy" class="subtle-note">保存第一份计划后可回到这里继续研究。</p>
      <ul v-else class="flat-list">
        <li v-for="item in projects" :key="item.id"><button type="button" class="project-entry"
          :aria-current="project?.id === item.id ? 'true' : undefined" :disabled="busy" @click="choose(item)">
          <strong>{{ item.title }}</strong><small>{{ item.questions.length }} 个问题 · {{ categoryName(item.category_id) }}</small>
        </button></li>
      </ul>
    </aside>

    <div class="research-main">
      <p v-if="error" class="inline-warning" role="alert">{{ error }} <button class="text-button" :disabled="busy" @click="task(loadProjects)">刷新列表</button></p>
      <p v-if="notice || busy" class="subtle-note" role="status">{{ busy ? '正在处理…' : notice }}</p>
      <section ref="formRegion" class="panel plan-panel" aria-label="研究计划">
        <h2>{{ project ? '研究计划' : '新建研究' }}</h2>
        <form class="research-form" @submit.prevent="run">
          <label>研究主题<input v-model="form.title" maxlength="180" required placeholder="例如：比较两份巡检手册的周期要求" /></label>
          <div class="research-controls">
            <label>研究分类<select v-model="form.category_id"><option :value="null">全部分类</option><option v-for="category in categories" :key="category.id" :value="category.id">{{ category.name }}</option></select></label>
            <label>每个问题的片段数<input v-model.number="form.limit" type="number" min="1" max="12" required /></label>
          </div>
          <details>
            <summary>限定资料<span v-if="form.source_ids.length">（{{ form.source_ids.length }} 份）</span></summary>
            <label>筛选资料名称<input v-model="sourceQuery" placeholder="输入资料名" /></label>
            <div class="research-sources">
              <label v-for="item in matchingSources" :key="item.id"><input v-model="form.source_ids" type="checkbox" :value="item.id"
                :disabled="form.source_ids.length >= 20 && !form.source_ids.includes(item.id)" /> {{ item.title }}</label>
              <p v-if="!matchingSources.length" class="subtle-note">此范围没有匹配的资料。</p>
            </div>
          </details>
          <div v-if="form.source_ids.length" class="research-controls">
            <button v-for="id in form.source_ids" :key="id" type="button" class="scope-chip" :aria-label="`移除 ${sourceName(id)}`"
              @click="form.source_ids = form.source_ids.filter(value => value !== id)">{{ sourceName(id) }} ×</button>
          </div>
          <p v-if="scopeInvalid" class="inline-warning">已选资料不在当前分类或已删除，请重新选择范围。</p>
          <div v-for="(_, index) in form.questions" :key="index" class="question-row">
            <label :for="`research-question-${index}`">问题 {{ index + 1 }}<textarea :id="`research-question-${index}`" v-model="form.questions[index]" rows="2" maxlength="2000" /></label>
            <button v-if="form.questions.length > 1" type="button" class="text-button" :aria-label="`移除问题 ${index + 1}`" @click="form.questions.splice(index, 1)">移除</button>
          </div>
          <div class="research-controls">
            <button type="button" class="button secondary small" :disabled="busy || form.questions.length >= 10 || form.questions.at(-1) === ''" @click="appendQuestion"><Plus :size="14" />添加问题</button>
            <button type="button" class="button secondary small" :disabled="busy || !ready || !dirty" @click="save">保存计划</button>
            <button type="submit" class="button primary small" :disabled="busy || !ready"><Search :size="15" />{{ dirty ? '保存并检索' : '运行本地检索' }}</button>
          </div>
        </form>
      </section>

      <section v-if="runs.length" id="research-report" class="panel" aria-label="研究报告">
        <div class="panel-heading"><h2>研究报告</h2><button v-if="report" type="button" class="button secondary small" :disabled="busy" @click="continueRun">以此轮继续研究</button></div>
        <label class="run-select">历史轮次<select :value="report?.id || ''" :disabled="busy" @change="task(() => loadReport(($event.target as HTMLSelectElement).value))">
          <option v-for="entry in runs" :key="entry.id" :value="entry.id">{{ reportTime.format(new Date(entry.created_at)) }} · v{{ entry.corpus_revision }} · {{ entry.evidence_count }} 条证据</option>
        </select></label>
        <template v-if="report">
          <p class="subtle-note">语料 v{{ report.corpus_revision }} · {{ categoryName(report.plan.category_id) }}
            <template v-if="report.plan.source_ids.length"> · {{ report.plan.source_ids.map(sourceName).join('、') }}</template></p>
          <div class="research-steps">
            <details v-for="(step, index) in report.steps" :key="index" :open="report.steps.length === 1">
              <summary>{{ step.query }} <small>{{ step.citations.length }} 条原文</small></summary>
              <p v-for="warning in step.warnings" :key="warning" class="subtle-note">{{ warning }}</p>
              <p v-if="!step.citations.length" class="subtle-note">本轮这个问题没有命中原文。</p>
              <article v-for="number in step.citations" :key="number" class="research-ticket">
                <template v-if="report.evidence[number - 1]?.status !== 'missing'">
                  <strong>[{{ number }}] {{ report.evidence[number - 1]?.title }}</strong>
                  <small>v{{ report.evidence[number - 1]?.version }} · {{ report.evidence[number - 1]?.location }}<template v-if="report.evidence[number - 1]?.status === 'historical'"> · 历史引用</template></small>
                  <p>{{ report.evidence[number - 1]?.text }}</p>
                  <div class="research-controls"><button type="button" class="text-button" @click="openTicket(number)">定位原文 <ArrowRight :size="14" /></button><button type="button" class="text-button" @click="useTicket(number)">关联到结论</button></div>
                </template>
                <p v-else>[{{ number }}] 原文已不可用。</p>
              </article>
            </details>
          </div>
          <div class="research-findings">
            <h3>研究结论</h3>
            <article v-for="(finding, index) in report.findings" :key="index" class="research-ticket">
              <span :class="['badge', finding.current ? 'ready' : 'stale']">{{ finding.current ? '引用仍有效' : '需核对引用' }}</span>
              <p>{{ finding.text }}</p>
              <div class="research-controls">
                <button v-for="number in finding.citations" :key="number" type="button" class="text-button"
                  :disabled="report.evidence[number - 1]?.status === 'missing'" :aria-label="`查看引用 ${number}`" @click="openTicket(number)">[{{ number }}]</button>
                <button type="button" class="text-button" :disabled="busy" @click="editFinding(finding, index)">编辑</button>
                <button type="button" class="text-button" :disabled="busy" @click="removeFinding(index)">移除结论</button>
              </div>
            </article>
            <form v-if="report.evidence.length" class="research-form" @submit.prevent="saveFinding">
              <label>{{ editingFinding === null ? '新增结论' : '编辑结论' }}<textarea ref="findingText" v-model="findingDraft" rows="2" maxlength="1600" /></label>
              <details :open="findingCitations.length > 0">
                <summary>关联原文（{{ findingCitations.length }}）</summary>
                <div class="research-sources">
                  <label v-for="ticket in report.evidence" :key="ticket.number"><input v-model="findingCitations" type="checkbox" :value="ticket.number"
                    :disabled="!findingCitations.includes(ticket.number) && (ticket.status === 'missing' || findingCitations.length >= 8)" />
                    [{{ ticket.number }}] {{ ticket.title || '原文已不可用' }}<template v-if="ticket.location"> · {{ ticket.location }}</template>
                  </label>
                </div>
              </details>
              <div class="research-controls"><button type="submit" class="button primary small"
                :disabled="busy || !findingDraft.trim() || !findingCitations.length || (editingFinding === null && report.findings.length >= 30)">保存结论</button>
                <button v-if="findingDraft || findingCitations.length" type="button" class="button secondary small" @click="resetFinding">取消编辑</button>
              </div>
            </form>
          </div>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.research { display: grid; grid-template-columns: minmax(12rem, 16rem) minmax(0, 1fr); gap: 14px; align-items: start; }
.research-main, .research-form, .research-steps { display: grid; gap: 11px; min-width: 0; }
.research h2 { font-size: 1.1rem; margin: 0 0 8px; }
.research-controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: end; }
.research-form label, .run-select, .research-ticket { display: grid; gap: 5px; overflow-wrap: anywhere; }
.research-form textarea { width: 100%; }
.question-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: end; gap: 7px; }
.research-sources { display: grid; gap: 6px; overflow: auto; max-height: 12rem; padding: .45rem 0; }
.research-sources label { display: flex; align-items: center; gap: .4rem; text-align: start; }
.research-sources input { flex: none; }
.flat-list { display: grid; gap: 5px; list-style: none; padding: 0; }
.project-entry { display: grid; gap: 4px; text-align: start; width: 100%; border: 1px solid var(--line); border-radius: .45rem; padding: 8px; overflow-wrap: anywhere; }
.project-entry[aria-current="true"] { background: var(--workspace-accent-soft); color: var(--workspace-accent); }
.run-select { margin-bottom: .6rem; }
.research-steps details, .research-ticket { border: 1px solid var(--line); border-radius: .45rem; padding: .65rem; }
.research-steps summary, .research-form summary { cursor: pointer; font-weight: 600; }
.research-ticket { margin-block: .55rem; }
.research-ticket p { white-space: pre-wrap; margin: 0; }
.research-ticket small, .project-entry small, .research-steps small { color: var(--workspace-muted); }
.research-findings { border-top: 1px solid var(--line); margin: 1rem 0 0; }
.research-ticket .badge { justify-self: start; }
@media(max-width: 760px){.research{grid-template-columns:minmax(0,1fr)}}
</style>
