<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import {
  ArrowDownToLine, ArrowRight, BookOpen, Check, ChevronRight, Database, FileText,
  FolderOpen, GitCompareArrows, LayoutDashboard, Link, LoaderCircle, MessageSquare,
  Plus, RefreshCw, Search, Server, Settings2, ShieldCheck, Upload, Workflow, X,
} from 'lucide-vue-next'
import MarkdownIt from 'markdown-it'
import { request } from './api'
import type {
  Answer, Connection, Evidence, Feedback, Job, Model, ModelCall, NASStatus, Overview,
  Review, Route, ScanEntry, Source, Wiki,
} from './types'

const markdown = new MarkdownIt({ html: false, linkify: false })
markdown.renderer.rules.image = () => '<span>[图片引用未加载]</span>'
const render = (content: string) => markdown.render(content || '')
const page = ref('overview')
const navigation = [
  { id: 'overview', title: '工作台', icon: LayoutDashboard, description: '知识资产与运行状态' },
  { id: 'sources', title: '资料库', icon: FolderOpen, description: '原始资料、网页与版本' },
  { id: 'nas-storage', title: 'NAS 存储', icon: Server, description: '固定目录、连接状态与自动发现' },
  { id: 'chat', title: '检索与问答', icon: MessageSquare, description: '用证据回答每一个问题' },
  { id: 'wiki', title: '知识 Wiki', icon: BookOpen, description: '整理知识，保留来源' },
  { id: 'reviews', title: '比较与审核', icon: GitCompareArrows, description: '处理关联、分歧与反馈' },
  { id: 'models', title: '模型与平台', icon: Settings2, description: '按任务配置不同平台' },
  { id: 'jobs', title: '任务中心', icon: Workflow, description: '入库进度与失败恢复' },
]
const currentPage = computed(() => navigation.find(item => item.id === page.value)!)
const overview = ref<Overview | null>(null)
const nasStatus = ref<NASStatus | null>(null)
const scanEntries = ref<ScanEntry[]>([])
const scanSelection = ref<string[]>([])
const wikiMatches = ref<{ id: string; title: string }[]>([])
const sources = ref<Source[]>([])
const connections = ref<Connection[]>([])
const models = ref<Model[]>([])
const routes = ref<Route[]>([])
const jobs = ref<Job[]>([])
const wikis = ref<Wiki[]>([])
const reviews = ref<Review[]>([])
const feedbacks = ref<Feedback[]>([])
const answers = ref<Answer[]>([])
const calls = ref<ModelCall[]>([])
const busy = ref(false)
const refreshing = ref(false)
const notification = ref('')
const notificationError = ref(false)
const modal = ref('')
const sourceQuery = ref('')
const sourceState = ref('all')
const selectedSources = ref<string[]>([])
const uploadInput = ref<HTMLInputElement | null>(null)
const updatingSource = ref<string | null>(null)
const linkAddress = ref('')
const nasPath = ref('')
const nasEntries = ref<{ name: string; path: string; directory: boolean; bytes: number | null }[]>([])
const preview = ref<{ title: string; version_id: string; chunks: { id: string; text: string; location: string }[] } | null>(null)
const query = ref('')
const queryMode = ref('hybrid')
const historical = ref(false)
const chatModel = ref('')
const answer = ref<Answer | null>(null)
const evidenceResults = ref<Evidence[]>([])
const searchWarnings = ref<string[]>([])
const wikiTitle = ref('')
const editingWiki = ref<Wiki | null>(null)
const wikiText = ref('')
const reviewComment = ref('')
const rotatingConnection = ref<Connection | null>(null)
const replacementKey = ref('')
const connectionForm = reactive({
  name: '', protocol: 'openai', base_url: '', api_key: '', allow_fallback: false,
})
const modelForm = reactive({ connection_id: '', name: '', capabilities: ['chat'], parameters: '{}' })
const remoteModels = ref<string[]>([])
const purposes = [
  { id: 'chat', title: '对话问答', capability: 'chat' },
  { id: 'wiki', title: 'Wiki 整理', capability: 'chat' },
  { id: 'compare', title: '资料比较', capability: 'chat' },
  { id: 'embedding', title: '向量化', capability: 'embedding' },
  { id: 'rerank', title: '重排序', capability: 'rerank' },
]
const routeChoices = reactive<Record<string, string>>({})
const fallbackChoices = reactive<Record<string, string[]>>({})
const routeDraftVersions = reactive<Record<string, number>>({})
const routeBaselines = reactive<Record<string, string>>({})
const routeSignature = (model: string, backups: string[]) => JSON.stringify([model, [...backups].sort()])

function resetRouteDrafts() {
  for (const purpose of purposes) {
    const configured = routes.value.find(item => item.purpose === purpose.id)
    routeChoices[purpose.id] = configured?.model_id || ''
    fallbackChoices[purpose.id] = [...(configured?.fallback_ids || [])]
    routeBaselines[purpose.id] = routeSignature(routeChoices[purpose.id], fallbackChoices[purpose.id])
    routeDraftVersions[purpose.id] = configured?.configuration_revision ?? overview.value?.model_configuration_revision ?? 0
  }
}
const statusNames: Record<string, string> = {
  ready: '可检索', queued: '等待处理', processing: '解析中', running: '执行中',
  done: '已完成', failed: '失败', draft: '待审核草稿', published: '已发布',
  stale: '待重新核验', pending: '待处理', accepted: '已确认', rejected: '已驳回',
  cancelled: '已取消', resolved: '已处理', empty: '无版本',
  imported: '已登记', ignored: '已忽略', missing: '原文件未发现', blocked: '暂不能导入',
}
const kindNames: Record<string, string> = {
  ingest: '文件入库', wiki: 'Wiki 整理', compare: '资料比较', duplicate: '内容重复',
  related: '主题关联', comparison: '模型比较', helpful: '有帮助', incorrect: '答案错误',
  missing: '缺少资料', outdated: '来源过期',
}
const sourceName = (id: string) => sources.value.find(item => item.id === id)?.title || id.slice(0, 8)
const modelName = (id: string) => models.value.find(item => item.id === id)?.name || id.slice(0, 8)
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false })
const filteredSources = computed(() => sources.value.filter(item =>
  item.title.toLowerCase().includes(sourceQuery.value.toLowerCase())
  && (sourceState.value === 'all' || (sourceState.value === 'active' ? item.active : !item.active)),
))
const pendingReviews = computed(() => reviews.value.filter(item => item.status === 'pending'))
const stats = computed(() => [
  { title: '归档资料', value: overview.value?.sources ?? 0, icon: FolderOpen, note: '原始文件保存在 NAS' },
  { title: '有效资料', value: overview.value?.active_sources ?? 0, icon: ShieldCheck, note: '默认检索范围' },
  { title: '知识片段', value: overview.value?.chunks ?? 0, icon: Database, note: '保留原文位置与版本' },
  { title: '待审事项', value: overview.value?.pending_reviews ?? 0, icon: GitCompareArrows, note: '由你确认，不自动覆盖' },
])

function notify(message: string, error = false) {
  notification.value = message
  notificationError.value = error
}

async function load() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    const data = await Promise.all([
      request<Overview>('/overview'), request<Source[]>('/sources'),
      request<Connection[]>('/connections'), request<Model[]>('/models'),
      request<Route[]>('/routes'), request<Job[]>('/jobs'), request<Wiki[]>('/wiki'),
      request<Review[]>('/reviews'), request<Feedback[]>('/feedback'),
      request<Answer[]>('/answers'), request<ModelCall[]>('/calls'),
      request<NASStatus>('/nas/status'), request<{ entries: ScanEntry[] }>('/nas/scan'),
    ])
    ;[overview.value, sources.value, connections.value, models.value, routes.value,
      jobs.value, wikis.value, reviews.value, feedbacks.value, answers.value, calls.value,
      nasStatus.value] = data.slice(0, 12) as [
        Overview, Source[], Connection[], Model[], Route[], Job[], Wiki[], Review[],
        Feedback[], Answer[], ModelCall[], NASStatus,
      ]
    scanEntries.value = data[12].entries
    for (const purpose of purposes) {
      const configured = routes.value.find(item => item.purpose === purpose.id)
      const untouched = routeChoices[purpose.id] === undefined
        || routeSignature(routeChoices[purpose.id], fallbackChoices[purpose.id] || []) === routeBaselines[purpose.id]
      if (untouched) {
        routeChoices[purpose.id] = configured?.model_id || ''
        fallbackChoices[purpose.id] = [...(configured?.fallback_ids || [])]
        routeBaselines[purpose.id] = routeSignature(routeChoices[purpose.id], fallbackChoices[purpose.id])
        routeDraftVersions[purpose.id] = configured?.configuration_revision ?? overview.value?.model_configuration_revision ?? 0
      }
    }
  } catch (error) {
    notify(error instanceof Error ? error.message : '服务连接失败', true)
  } finally {
    refreshing.value = false
  }
}

async function execute<T>(action: () => Promise<T>, success = ''): Promise<T | undefined> {
  if (busy.value) return
  busy.value = true
  try {
    const result = await action()
    if (success) notify(success)
    await load()
    return result
  } catch (error) {
    notify(error instanceof Error ? error.message : '操作失败', true)
  } finally {
    busy.value = false
  }
}

function chooseUpload(sourceId: string | null = null) {
  updatingSource.value = sourceId
  uploadInput.value?.click()
}

async function uploadFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  const body = new FormData()
  body.append('file', file)
  if (updatingSource.value) body.append('source_id', updatingSource.value)
  await execute(() => request('/sources/upload', 'POST', body), '已保存到 NAS，入库任务已创建')
  input.value = ''
}

async function browseNAS(path = 'raw') {
  const result = await execute(() => request<{ entries: typeof nasEntries.value }>(`/nas?path=${encodeURIComponent(path)}`))
  if (result) {
    nasPath.value = path
    nasEntries.value = result.entries
    modal.value = 'nas'
  }
}

async function registerNAS(path: string) {
  const result = await execute(() => request('/sources/register', 'POST', { path }), '已创建受保护的源快照与入库任务')
  if (result) modal.value = ''
}

async function scanNAS() {
  await execute(() => request('/nas/scan', 'POST'), '扫描完成；历史资料需确认后入库')
}

async function confirmScan(ignore = false) {
  const entries = scanEntries.value.filter(item => scanSelection.value.includes(item.path))
    .map(item => ({ path: item.path, sha256: item.sha256 }))
  const result = await execute(() => request('/nas/confirm', 'POST', { entries, ignore }),
    ignore ? '已忽略所选版本' : '已创建入库任务；有模型路由时将按配置调用 API')
  if (result) scanSelection.value = []
}

async function addLink() {
  const result = await execute(() => request('/sources/url', 'POST', { url: linkAddress.value }), '网页快照已保存，等待解析')
  if (result) { modal.value = ''; linkAddress.value = '' }
}

async function viewSource(sourceId: string, versionId?: string) {
  const result = await execute(() => request<{
    source: Source; chunks: { id: string; text: string; location: string }[]
  }>(`/sources/${sourceId}/content${versionId ? `?version_id=${versionId}` : ''}`))
  if (result) {
    preview.value = { title: result.source.title, version_id: versionId || result.source.current_version_id || '', chunks: result.chunks }
    modal.value = 'preview'
  }
}

async function toggleSource(source: Source) {
  const reason = source.active ? window.prompt('请填写下线原因。原始文件不会删除：') : '人工恢复'
  if (reason === null) return
  await execute(() => request(`/sources/${source.id}/state`, 'PATCH', {
    active: !source.active, reason,
  }), source.active ? '资料已下线，关联 Wiki 需要重新核验' : '资料已恢复，关联 Wiki 仍需核验')
}

async function decideReview(reviewId: string, status: 'accepted' | 'rejected') {
  const decision = window.prompt(status === 'accepted'
    ? '请输入确认意见；确认不会自动下线任何资料'
    : '请输入驳回理由')
  if (!decision?.trim()) return
  await execute(() => request(`/reviews/${reviewId}`, 'PATCH', { status, decision }), '审核意见已记录')
}

async function ask(searchOnly = false) {
  const body = {
    query: query.value, mode: queryMode.value, historical: historical.value,
    ...(searchOnly ? {} : { model_id: chatModel.value || null }),
  }
  if (searchOnly) {
    const result = await execute(() => request<{ evidence: Evidence[]; warnings: string[]; wiki: { id: string; title: string }[] }>('/search', 'POST', body))
    if (result) { evidenceResults.value = result.evidence; searchWarnings.value = result.warnings; wikiMatches.value = result.wiki; answer.value = null }
  } else {
    const result = await execute(() => request<Answer>('/ask', 'POST', body))
    if (result) { answer.value = result; evidenceResults.value = result.evidence; searchWarnings.value = result.warnings || []; wikiMatches.value = result.wiki || [] }
  }
}

async function submitFeedback(kind: string) {
  if (!answer.value) return
  const comment = kind === 'helpful' ? '' : window.prompt('请补充你的反馈；不会自动修改事实：')
  if (comment === null) return
  await execute(() => request('/feedback', 'POST', { answer_id: answer.value!.id, kind, comment }), '反馈已记录，等待核查')
}

function editWiki(wiki: Wiki) {
  editingWiki.value = wiki
  wikiText.value = wiki.content
  modal.value = 'wiki'
}

async function saveWiki(publish = false) {
  if (!editingWiki.value) return
  const result = await execute(() => request<Wiki>(`/wiki/${editingWiki.value!.id}`, 'PATCH', {
    content: wikiText.value, revision: editingWiki.value!.revision, publish,
  }), publish ? '已核验来源并发布' : '人工修订已保存')
  if (result) editingWiki.value = result
}

async function applySuggestion(position: number) {
  if (!editingWiki.value) return
  const result = await execute(() => request<Wiki>(
    `/wiki/${editingWiki.value!.id}/suggestions/${position}/apply`, 'POST',
    { revision: editingWiki.value!.revision },
  ), '已应用为新草稿，请审核后发布')
  if (result) { editingWiki.value = result; wikiText.value = result.content }
}

async function createConnection() {
  const result = await execute(() => request('/connections', 'POST', connectionForm), '平台连接已保存，密钥不会回显')
  if (result) { connectionForm.api_key = ''; modal.value = '' }
}

async function createModel() {
  try {
    const parameters = JSON.parse(modelForm.parameters)
    const result = await execute(() => request('/models', 'POST', { ...modelForm, parameters }), '模型已添加，请测试实际能力')
    if (result) modal.value = ''
  } catch { notify('模型参数必须是合法 JSON 对象', true) }
}

async function saveRoute(purpose: string) {
  const result = await execute(() => request<Route>(`/routes/${purpose}`, 'PUT', {
    model_id: routeChoices[purpose], fallback_ids: fallbackChoices[purpose] || [],
    expected_revision: routeDraftVersions[purpose],
  }), '任务模型已保存；新请求生效，已开始的任务保持原配置')
  if (result) {
    routeDraftVersions[purpose] = result.configuration_revision ?? 0
    routeBaselines[purpose] = routeSignature(result.model_id, result.fallback_ids)
  }
}

async function testModel(modelId: string) {
  const result = await execute(() => request<{ result?: string; dimensions?: number }>(
    `/models/${modelId}/test`, 'POST',
  ))
  if (result) {
    notify(result.result || `测试通过${result.dimensions ? `，维度 ${result.dimensions}` : ''}`)
  }
}

async function remoteModelList(connection: Connection) {
  const result = await execute(() => request<string[]>(`/connections/${connection.id}/remote-models`))
  if (result) {
    remoteModels.value = result
    modelForm.connection_id = connection.id
    modal.value = 'model'
    notify(`获取到 ${result.length} 个模型；能力仍需测试确认`)
  }
}

let timer: ReturnType<typeof setInterval>
onMounted(() => { load(); timer = setInterval(load, 5000) })
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <a class="brand" href="#" @click.prevent="page = 'overview'">
        <span class="brand-mark"><BookOpen :size="22" /></span>
        <span>知序 <small>PERSONAL KNOWLEDGE</small></span>
      </a>
      <div class="workspace-label">个人工作空间 <span>LOCAL</span></div>
      <nav aria-label="主导航">
        <button v-for="item in navigation" :key="item.id" :aria-label="item.title" :class="['nav-item', { active: page === item.id }]" @click="page = item.id">
          <component :is="item.icon" :size="18" /><span>{{ item.title }}</span>
          <span v-if="item.id === 'reviews' && pendingReviews.length" class="nav-count">{{ pendingReviews.length }}</span>
        </button>
      </nav>
      <div class="sidebar-bottom">
        <div class="storage-status"><span :class="['status-dot', { offline: !overview?.nas.mounted }]" />{{ overview?.nas.mounted ? 'NAS 已连接' : 'NAS 未连接' }}<Server :size="15" /></div>
        <p>原始资料留在你的 NAS<br />模型能力由 API 提供</p>
        <div class="profile"><span>W</span><div>个人知识库<small>仅本机访问</small></div><ShieldCheck :size="17" /></div>
      </div>
    </aside>

    <main>
      <header class="topbar">
        <div class="breadcrumb">个人空间 <ChevronRight :size="13" /> {{ currentPage.title }}</div>
        <div class="topbar-actions"><span class="local-badge"><span class="status-dot" /> 本地运行</span><button class="icon-button" title="刷新数据" aria-label="刷新数据" @click="load"><RefreshCw :size="17" :class="{ spinning: refreshing }" /></button></div>
      </header>
      <div class="page-content">
        <div class="page-heading">
          <div><div class="eyebrow">YOUR KNOWLEDGE, CONNECTED</div><h1>{{ currentPage.title }}</h1><p>{{ currentPage.description }}</p></div>
          <div class="heading-actions">
            <template v-if="page === 'overview' || page === 'sources'">
              <button class="button secondary" @click="page = 'nas-storage'"><Server :size="16" /> NAS 状态</button>
              <button class="button primary" :disabled="busy" @click="chooseUpload()"><Plus :size="17" /> 添加资料</button>
            </template>
            <button v-if="page === 'wiki'" class="button primary" @click="modal = 'wiki-create'"><Plus :size="16" /> 创建主题</button>
            <button v-if="page === 'models'" class="button primary" @click="modal = 'connection'"><Plus :size="16" /> 添加平台</button>
          </div>
        </div>
        <div v-if="notification" :class="['notification', { error: notificationError }]" role="status"><span>{{ notification }}</span><button class="icon-button" aria-label="关闭通知" @click="notification = ''"><X :size="16" /></button></div>
        <div v-if="busy" class="operation-indicator"><LoaderCircle class="spinning" :size="15" /> 正在处理，请稍候</div>

        <template v-if="page === 'overview'">
          <section class="hero">
            <div><span class="pill">从资料到可追溯的知识</span><h2>让知识有序，让答案有据。</h2><p>归档、检索、归纳与更新，在一个工作空间中完成。<br />每个结论，都能回到最初的资料。</p><button class="hero-link" @click="page = 'chat'">开始检索与问答 <ArrowRight :size="17" /></button></div>
            <div class="knowledge-illustration" aria-hidden="true"><div class="orbit orbit-one" /><div class="orbit orbit-two" /><div class="graph-node center"><BookOpen :size="35" /></div><div class="graph-node node-one"><FileText :size="22" /></div><div class="graph-node node-two"><Link :size="21" /></div><div class="graph-node node-three"><Database :size="23" /></div><div class="graph-node node-four"><ShieldCheck :size="21" /></div></div>
          </section>
          <section class="stats-grid"><article v-for="stat in stats" :key="stat.title" class="stat-card"><div><span>{{ stat.title }}</span><component :is="stat.icon" :size="19" /></div><strong>{{ stat.value.toLocaleString() }}</strong><small>{{ stat.note }}</small></article></section>
          <div class="dashboard-grid">
            <section class="panel"><div class="panel-heading"><h3>最近归档</h3><button class="text-button" @click="page = 'sources'">全部资料 <ArrowRight :size="14" /></button></div><div v-if="!sources.length" class="empty-state"><FolderOpen :size="34" /><h4>开始建立你的知识库</h4><p>上传资料、放入 NAS 的 raw 目录，或添加公开网页链接。</p><button class="button secondary" @click="chooseUpload()">添加第一份资料</button></div><button v-for="source in sources.slice(0, 5)" :key="source.id" class="source-list-item" @click="viewSource(source.id)"><span class="file-icon"><FileText :size="19" /></span><div><strong>{{ source.title }}</strong><small>{{ source.kind === 'url' ? '网页快照' : 'NAS 文件' }} · {{ date(source.created_at) }}</small></div><span :class="['badge', source.active ? source.status : 'stale']">{{ source.active ? statusNames[source.status] : '已下线' }}</span></button></section>
            <section class="panel"><div class="panel-heading"><h3>系统状态</h3><ShieldCheck :size="17" /></div><div class="system-row"><span>NAS 存储</span><span :class="['badge', overview?.nas.mounted ? 'ready' : 'failed']">{{ overview?.nas.mounted ? '已连接' : '未连接' }}</span></div><div class="system-row"><span>问答模型</span><span>{{ routes.find(item => item.purpose === 'chat') ? '已配置' : '待配置' }}</span></div><div class="system-row"><span>Embedding 模型</span><span>{{ routes.find(item => item.purpose === 'embedding') ? '已配置' : '关键词模式' }}</span></div><div class="system-row"><span>资料更新版本</span><span>{{ overview?.revision ?? 0 }}</span></div><div class="nas-address"><small>固定原始资料位置</small><code>/Volumes/wangjun_dataHouse/knowledgeBase</code></div><button class="button secondary full-width" @click="page = 'models'">配置模型平台 <ArrowRight :size="15" /></button></section>
          </div>
        </template>

        <template v-if="page === 'nas-storage'">
          <section class="panel">
            <div class="panel-heading"><h3>固定 NAS 存储</h3><span :class="['badge', nasStatus?.mounted ? 'ready' : 'failed']">{{ nasStatus?.mounted ? '已连接' : '未挂载' }}</span></div>
            <div class="nas-address"><small>固定路径，不需要选择文件夹</small><code>{{ nasStatus?.root }}</code></div>
            <div class="toolbar">
              <button class="button secondary" :disabled="busy" @click="execute(() => request('/nas/check', 'POST'), 'NAS 读写与读回校验通过')">检查读写</button>
              <button class="button secondary" :disabled="busy" @click="execute(() => request('/nas/reconnect', 'POST'), '已请求系统重连；如需认证请在系统窗口完成')">重新连接 NAS</button>
              <button class="button secondary" :disabled="busy || !nasStatus?.mounted" @click="execute(() => request('/nas/initialize', 'POST'), '目录已初始化，现有内容保留')">初始化 / 检查目录</button>
              <button class="button secondary" :disabled="busy || !nasStatus?.initialized || !nasStatus?.mounted" @click="scanNAS">扫描 raw</button>
            </div>
            <label class="inline-check"><input type="checkbox" :checked="nasStatus?.automatic" :disabled="busy || !nasStatus?.initialized" @change="execute(() => request('/nas/automatic', 'PATCH', { enabled: !nasStatus?.automatic }), '自动发现设置已更新')" /> 自动发现新增和已确认来源的修改（每 30 秒扫描）</label>
            <p class="subtle-note">首次扫描的历史资料只列清单。之后新增文件连续两次扫描内容一致才入库；配置了模型任务后会向所选平台发送内容。关闭自动发现不取消已创建任务。</p>
            <p class="subtle-note">最后扫描：{{ nasStatus?.last_scan ? date(nasStatus.last_scan) : '尚未扫描' }}。断线、文件消失均不自动下线知识。</p>
            <p v-if="nasStatus?.error || nasStatus?.scan_error || nasStatus?.wiki_error" class="inline-warning">{{ nasStatus.error || nasStatus.scan_error || nasStatus.wiki_error }}</p>
            <div class="nas-directory-grid"><div v-for="item in nasStatus?.directories" :key="item.path" class="nas-address"><code>{{ item.path }}/</code><small>{{ item.purpose }}</small></div></div>
          </section>
          <section class="panel history-panel">
            <div class="panel-heading"><h3>资料发现清单</h3><button class="text-button" :disabled="busy" @click="browseNAS()">手动导入已有文件</button></div>
            <div class="toolbar"><button class="button primary" :disabled="!scanSelection.length || busy" @click="confirmScan()">确认所选资料入库</button><button class="button secondary" :disabled="!scanSelection.length || busy" @click="confirmScan(true)">忽略所选版本</button></div>
            <div class="scan-list"><label v-for="item in scanEntries" :key="item.path" class="scan-item"><input v-model="scanSelection" type="checkbox" :value="item.path" :disabled="!['pending', 'ignored'].includes(item.status)" :aria-label="`选择发现资料 ${item.path}`" /><div><code>{{ item.path }}</code><small>{{ item.historical ? '历史资料，需人工确认' : '新增 / 修改资料' }} · {{ item.bytes }} 字节<span v-if="item.error"> · {{ item.error }}</span></small></div><span :class="['badge', item.status]">{{ statusNames[item.status] }}</span></label></div>
            <p v-if="!scanEntries.length" class="empty-state compact">raw 中尚无待发现资料。wiki、site 和内部快照不会被扫描入库。</p>
          </section>
        </template>

        <template v-if="page === 'sources'">
          <div class="toolbar"><div class="search-field"><Search :size="16" /><input v-model="sourceQuery" aria-label="搜索资料名称" placeholder="搜索资料名称..." /></div><select v-model="sourceState" aria-label="筛选资料状态"><option value="all">全部资料</option><option value="active">有效资料</option><option value="offline">已下线</option></select><button class="button secondary" @click="modal = 'link'"><Link :size="15" /> 添加链接</button><button class="button secondary" :disabled="selectedSources.length < 2 || busy" @click="execute(() => request('/compare', 'POST', selectedSources), '比较任务已创建')"><GitCompareArrows :size="15" /> 比较选中资料</button></div>
          <section class="panel table-panel"><table><thead><tr><th class="checkbox-cell"></th><th>资料名称</th><th>状态</th><th>版本 / 片段</th><th>归档时间</th><th>操作</th></tr></thead><tbody><tr v-for="source in filteredSources" :key="source.id"><td><input v-model="selectedSources" type="checkbox" :value="source.id" :aria-label="`选择 ${source.title}`" /></td><td><div class="document-cell"><span class="file-icon"><component :is="source.kind === 'url' ? Link : FileText" :size="18" /></span><div><button class="document-title" @click="viewSource(source.id)">{{ source.title }}</button><small>{{ source.kind === 'url' ? '网页快照' : 'NAS 原始资料' }}</small><small v-if="source.versions[0]?.error" class="warning-text">{{ source.versions[0].error }}</small></div></div></td><td><span :class="['badge', source.active ? source.status : 'stale']">{{ source.active ? statusNames[source.status] : '已下线' }}</span></td><td>v{{ source.versions.length }} <small>· {{ source.chunks }} 片段</small></td><td class="date-cell">{{ date(source.created_at) }}</td><td><div class="row-actions"><button @click="viewSource(source.id)">查看</button><button @click="chooseUpload(source.id)">新版本</button><button @click="toggleSource(source)">{{ source.active ? '下线' : '恢复' }}</button></div></td></tr></tbody></table><div v-if="!filteredSources.length" class="empty-state"><FileText :size="32" /><h4>暂无资料</h4><p>资料接入后会显示解析状态、版本和来源。</p></div></section>
          <p class="subtle-note">下线不会删除原件。新版本处理完成前，旧的有效版本仍可检索；已有文件不会被覆盖。</p>
        </template>

        <template v-if="page === 'chat'">
          <section class="panel query-panel"><div class="query-title"><span class="file-icon"><MessageSquare :size="21" /></span><div><h3>向你的知识库提问</h3><p>按需组合关键词、语义与来源证据。</p></div></div><textarea v-model="query" aria-label="问题" placeholder="例如：这几份资料对同一主题有哪些补充与差异？" rows="3" /><div class="query-options"><select v-model="queryMode" aria-label="检索模式"><option value="hybrid">混合检索</option><option value="keyword">关键词检索</option><option value="vector">语义向量检索</option></select><select v-model="chatModel" aria-label="问答模型"><option value="">默认问答模型</option><option v-for="model in models.filter(item => item.capabilities.includes('chat'))" :key="model.id" :value="model.id">{{ model.name }}</option></select><label class="inline-check"><input v-model="historical" type="checkbox" /> 历史检索</label><div class="query-buttons"><button class="button secondary" :disabled="!query.trim() || busy" @click="ask(true)"><Search :size="16" /> 查找证据</button><button class="button primary" :disabled="!query.trim() || busy || historical" @click="ask(false)"><ArrowRight :size="16" /> 提问</button></div></div></section>
          <div v-for="warning in searchWarnings" :key="warning" class="inline-warning">{{ warning }}</div>
          <section v-if="wikiMatches.length" class="panel history-panel"><h3>相关已审核 Wiki</h3><button v-for="item in wikiMatches" :key="item.id" class="text-button" @click="wikis.find(wiki => wiki.id === item.id) && editWiki(wikis.find(wiki => wiki.id === item.id)!)">{{ item.title }}</button><p class="subtle-note">Wiki 辅助定位，答案仍需引用当前有效原文。</p></section>
          <section v-if="answer" class="panel answer-panel"><div class="panel-heading"><h3>回答</h3><span class="badge ready">{{ answer.model_id ? (answer.model_name || modelName(answer.model_id)) : '检索证据模式' }}</span></div><p v-if="answer.configuration_revision !== undefined" class="subtle-note">本次模型配置版本：{{ answer.configuration_revision }}</p><div class="markdown-content" v-html="render(answer.content)" /><div class="feedback-actions"><span>这次回答是否有帮助？</span><button @click="submitFeedback('helpful')"><Check :size="14" /> 有帮助</button><button @click="submitFeedback('incorrect')">答案有误</button><button @click="submitFeedback('missing')">缺少资料</button><button @click="submitFeedback('outdated')">来源过期</button></div></section>
          <section v-if="evidenceResults.length" class="evidence-section"><div class="section-heading"><h3>来源证据</h3><span>{{ new Set(evidenceResults.map(item => item.source_id)).size }} 份资料 · {{ evidenceResults.length }} 个片段</span></div><div class="evidence-grid"><article v-for="(item, index) in evidenceResults" :key="item.chunk_id" class="panel evidence-card"><div class="evidence-label"><span>[{{ index + 1 }}]</span><small>{{ item.location }} · v{{ item.version }}</small><span v-if="item.historical" class="badge stale">历史</span></div><h4>{{ item.title }}</h4><p>{{ item.text }}</p><button class="text-button" @click="viewSource(item.source_id, item.version_id)">查看原文 <ArrowRight :size="14" /></button></article></div></section>
          <section v-if="answers.length" class="panel history-panel"><div class="panel-heading"><h3>最近问答</h3><small>历史答案保留当时的来源版本</small></div><button v-for="item in answers.slice(0, 8)" :key="item.id" class="history-item" @click="query = item.question; answer = item; evidenceResults = item.evidence; searchWarnings = []"><span>{{ item.question }}</span><span v-if="item.updated_sources" class="badge stale">资料有更新，建议重新提问</span><span v-else class="badge">查看记录</span></button></section>
        </template>

        <template v-if="page === 'wiki'">
          <div class="inline-warning">Wiki 同步保存到 NAS 的 wiki/sources、wiki/topics 和 wiki/reviews；草稿需审核，来源变更后待核验。直接修改 NAS 文件不会被覆盖，但暂不自动导回数据库。</div>
          <div class="wiki-grid"><article v-for="wiki in wikis" :key="wiki.id" class="panel wiki-card"><div class="wiki-card-top"><BookOpen :size="23" /><span :class="['badge', wiki.status]">{{ statusNames[wiki.status] }}</span></div><h3>{{ wiki.title }}</h3><p>{{ wiki.content ? wiki.content.slice(0, 130) : '等待模型整理。请先配置 Wiki 任务模型。' }}</p><div class="wiki-meta"><span>{{ new Set(wiki.evidence.map(item => item.source_id)).size }} 个来源</span><span>修订 {{ wiki.revision }}</span></div><button class="button secondary full-width" @click="editWiki(wiki)">查看与编辑 <ArrowRight :size="15" /></button></article></div>
          <section v-if="!wikis.length" class="panel empty-state"><BookOpen :size="36" /><h4>将资料整理成主题知识</h4><p>创建一个主题，系统会查找相关证据并生成可审核的草稿。</p><button class="button secondary" @click="modal = 'wiki-create'">创建主题</button></section>
        </template>

        <template v-if="page === 'reviews'">
          <section class="panel"><div class="panel-heading"><h3>资料关联与比较</h3><span>{{ pendingReviews.length }} 项待处理</span></div><div v-if="!reviews.length" class="empty-state"><GitCompareArrows :size="32" /><h4>暂无比较记录</h4><p>新资料入库时会检测关联，也可在资料库选中多份文件发起比较。</p></div><article v-for="review in reviews" :key="review.id" class="review-item"><div class="review-header"><span class="badge">{{ kindNames[review.kind] }}</span><span :class="['badge', review.status]">{{ statusNames[review.status] }}</span></div><h4>{{ review.source_ids.map(sourceName).join(' / ') }}</h4><div class="markdown-content" v-html="render(review.content)" /><details v-if="review.evidence.length"><summary>查看比较证据</summary><button v-for="(item, index) in review.evidence" :key="item.chunk_id" class="evidence-reference" @click="viewSource(item.source_id, item.version_id)">[{{ index + 1 }}] {{ item.title }} · {{ item.location }}</button></details><p v-if="review.decision" class="subtle-note">审核意见：{{ review.decision }}</p><div v-if="review.status === 'pending'" class="review-actions"><button class="button secondary" @click="execute(() => request('/compare', 'POST', review.source_ids), '已创建模型比较任务')">重新 / 深入比较</button><button class="button secondary" @click="decideReview(review.id, 'rejected')">驳回</button><button class="button primary" @click="decideReview(review.id, 'accepted')">确认并记录</button></div></article></section>
          <section class="panel feedback-panel"><div class="panel-heading"><h3>问答反馈</h3><small>反馈不是新事实，需要人工核查</small></div><div v-if="!feedbacks.length" class="empty-state compact"><p>暂无反馈</p></div><div v-for="item in feedbacks" :key="item.id" class="feedback-row"><span class="badge">{{ kindNames[item.kind] }}</span><p>{{ item.comment || '用户认为回答有帮助' }}</p><span>{{ statusNames[item.status] }}</span><button v-if="item.status === 'pending'" class="text-button" @click="execute(() => request(`/feedback/${item.id}/resolve`, 'POST'), '已标记处理；没有自动修改知识')">标记已处理</button></div></section>
        </template>

        <template v-if="page === 'models'">
          <section class="panel"><div class="panel-heading"><h3>模型配置版本：{{ overview?.model_configuration_revision ?? 0 }}</h3><button class="button secondary small" @click="resetRouteDrafts">重新载入路由</button></div><p class="subtle-note">新请求使用新配置，任务在领取时固定模型与密钥。重试取得最新配置；禁用连接或撤回备用授权会阻止后续调用。重新载入将丢弃未保存的路由选择。</p></section>
          <section class="panel"><div class="panel-heading"><h3>平台连接</h3><small>密钥仅在后端加密保存，不回显</small></div><div v-if="!connections.length" class="empty-state"><Server :size="32" /><h4>连接你选择的模型平台</h4><p>支持 OpenAI 兼容接口与 Anthropic 原生接口。</p><button class="button secondary" @click="modal = 'connection'">添加平台</button></div><div class="connection-grid"><article v-for="connection in connections" :key="connection.id" class="connection-card"><div><span class="file-icon"><Server :size="19" /></span><span :class="['badge', connection.enabled ? 'ready' : 'stale']">{{ connection.enabled ? '已启用' : '已停用' }}</span></div><h4>{{ connection.name }}</h4><code>{{ connection.base_url }}</code><small>{{ connection.protocol === 'openai' ? 'OpenAI 兼容' : 'Anthropic 原生' }} · 密钥已配置</small><label class="inline-check"><input type="checkbox" :checked="connection.allow_fallback" @change="execute(() => request(`/connections/${connection.id}`, 'PATCH', { allow_fallback: !connection.allow_fallback }), '备用授权已更新')" /> 允许作为备用接收资料</label><div class="row-actions"><button @click="remoteModelList(connection)">获取模型</button><button @click="rotatingConnection = connection; replacementKey = ''; modal = 'rotate'">替换密钥</button><button @click="execute(() => request(`/connections/${connection.id}`, 'PATCH', { enabled: !connection.enabled }), '平台状态已更新')">{{ connection.enabled ? '停用' : '启用' }}</button></div></article></div></section>
          <section class="panel model-panel"><div class="panel-heading"><h3>模型目录</h3><button class="button secondary small" :disabled="!connections.length" @click="modelForm.connection_id = connections[0]?.id || ''; modal = 'model'"><Plus :size="14" /> 添加模型</button></div><table><thead><tr><th>模型</th><th>平台</th><th>声明能力</th><th>验证</th></tr></thead><tbody><tr v-for="model in models" :key="model.id"><td>{{ model.name }}</td><td>{{ connections.find(item => item.id === model.connection_id)?.name }}</td><td><span v-for="capability in model.capabilities" :key="capability" class="badge capability">{{ capability }}</span></td><td><button class="text-button" :disabled="busy" @click="testModel(model.id)">测试实际能力</button></td></tr></tbody></table><p v-if="!models.length" class="empty-state compact">平台添加后，可手动填写模型名称或获取列表。</p></section>
          <section class="panel model-panel"><div class="panel-heading"><h3>任务路由</h3><small>不同任务可使用不同平台</small></div><div v-for="purpose in purposes" :key="purpose.id" class="route-row"><div><strong>{{ purpose.title }}</strong><small>{{ purpose.id === 'embedding' ? '与索引绑定，不允许随意切换' : '按任务独立配置' }}</small></div><select v-model="routeChoices[purpose.id]" :aria-label="`${purpose.title}主用模型`"><option value="">未配置</option><option v-for="model in models.filter(item => item.capabilities.includes(purpose.capability))" :key="model.id" :value="model.id">{{ connections.find(item => item.id === model.connection_id)?.name }} / {{ model.name }}</option></select><select v-if="purpose.id !== 'embedding'" v-model="fallbackChoices[purpose.id]" multiple :aria-label="`${purpose.title}备用模型`" class="fallback-select"><option v-for="model in models.filter(item => item.capabilities.includes(purpose.capability) && connections.find(connection => connection.id === item.connection_id)?.allow_fallback)" :key="model.id" :value="model.id">{{ model.name }}</option></select><span v-else class="subtle-note">无跨模型备用</span><button class="button secondary small" :disabled="!routeChoices[purpose.id] || busy" @click="saveRoute(purpose.id)">保存</button></div><p class="subtle-note route-note">多选框配置备用模型，需先授权对应平台。接口地址请包含版本路径，例如平台要求的 /v1。备用切换不会绕过数据发送授权。</p></section>
          <section class="panel model-panel"><div class="panel-heading"><h3>最近调用</h3><small>记录实际模型与配置版本，不保存密钥与完整提示词</small></div><table><thead><tr><th>模型</th><th>接口</th><th>状态</th><th>耗时</th><th>报告用量</th></tr></thead><tbody><tr v-for="call in calls.slice(0, 15)" :key="call.id"><td>{{ call.model_name || modelName(call.model_id) }}<small v-if="call.configuration_revision !== undefined" class="block">配置 v{{ call.configuration_revision }} · {{ call.purpose }}</small></td><td>{{ call.endpoint }}</td><td>{{ call.status_code || '网络失败' }}</td><td>{{ call.latency_ms }} ms</td><td>{{ Object.keys(call.usage).length ? JSON.stringify(call.usage) : '平台未报告' }}</td></tr></tbody></table><p v-if="!calls.length" class="empty-state compact">尚无模型调用记录。</p></section>
        </template>

        <template v-if="page === 'jobs'">
          <section v-if="jobs.some(job => job.configuration_revision !== undefined)" class="panel"><h3>任务执行配置</h3><p v-for="job in jobs.filter(item => item.configuration_revision !== undefined).slice(0, 8)" :key="job.id" class="subtle-note">{{ kindNames[job.kind] }} · {{ job.id.slice(0, 8) }} · 配置版本 {{ job.configuration_revision }} · {{ statusNames[job.status] }}</p></section>
          <section class="panel table-panel"><table><thead><tr><th>任务</th><th>状态</th><th>当前阶段</th><th>创建时间</th><th>操作</th></tr></thead><tbody><tr v-for="job in jobs" :key="job.id"><td><strong>{{ kindNames[job.kind] }}</strong><small class="block">{{ job.id.slice(0, 8) }}</small></td><td><span :class="['badge', job.status]">{{ statusNames[job.status] }}</span></td><td>{{ job.stage }}<small v-if="job.error" class="warning-text block">{{ job.error }}</small></td><td class="date-cell">{{ date(job.created_at) }}</td><td><div class="row-actions"><button :disabled="job.status === 'running' || busy" @click="execute(() => request(`/jobs/${job.id}/retry`, 'POST'), '任务已重新排队')">{{ job.status === 'done' ? '重新处理' : '重试' }}</button><button v-if="['queued', 'failed'].includes(job.status)" @click="execute(() => request(`/jobs/${job.id}/cancel`, 'POST'), '任务已取消，原件保留')">取消</button></div></td></tr></tbody></table><div v-if="!jobs.length" class="empty-state"><Workflow :size="33" /><h4>暂无后台任务</h4><p>接入资料或生成 Wiki 后，任务会显示在这里。</p></div></section><p class="subtle-note">配置 Embedding 后，可重新处理已有入库任务建立向量索引。执行中的任务不支持强制取消。</p>
        </template>
      </div>
      <footer><span>知序 · 个人知识工作空间</span><span><ShieldCheck :size="13" /> 原件保留 · 来源可查 · 更新可审</span></footer>
    </main>
    <input ref="uploadInput" class="hidden" type="file" accept=".txt,.md,.pdf,.docx,.xlsx,.csv,.pptx,.html,.htm" @change="uploadFile" />

    <div v-if="modal" class="modal-overlay" @click.self="modal = ''">
      <section :class="['modal', { wide: ['preview', 'wiki', 'nas'].includes(modal) }]" role="dialog" aria-modal="true" :aria-label="modal === 'preview' ? '原文预览' : '配置与操作'">
        <button class="modal-close icon-button" aria-label="关闭窗口" @click="modal = ''"><X :size="20" /></button>
        <template v-if="modal === 'link'"><h2>添加网页链接</h2><p class="modal-description">抓取公开正文并保存到 NAS。需要登录或指向附件的链接会明确提示。</p><form @submit.prevent="addLink"><label>链接地址<input v-model="linkAddress" type="url" required placeholder="https://..." /></label><button class="button primary full-width" :disabled="busy" type="submit">获取并归档</button></form></template>
        <template v-if="modal === 'nas'"><h2>手动导入已有文件</h2><p class="modal-description">这是辅助导入，不是 NAS 连接操作；保留原件并建立版本快照。自动发现仅扫描 raw。</p><div class="nas-toolbar"><button class="button secondary small" @click="browseNAS(nasPath.split('/').slice(0, -1).join('/'))">上一级</button><code>/knowledgeBase/{{ nasPath }}</code></div><div class="nas-files"><button v-for="item in nasEntries" :key="item.path" @click="item.directory ? browseNAS(item.path) : registerNAS(item.path)"><component :is="item.directory ? FolderOpen : FileText" :size="18" /><span>{{ item.name }}</span><small>{{ item.directory ? '打开目录' : '导入资料' }}</small></button><p v-if="!nasEntries.length" class="empty-state compact">目录为空或没有可显示文件。</p></div></template>
        <template v-if="modal === 'preview' && preview"><h2>{{ preview.title }}</h2><p class="modal-description">解析内容保留原文位置；如有疑问，请核对原始版本。</p><a v-if="preview.version_id" class="button secondary" :href="`/api/versions/${preview.version_id}/file`" target="_blank" rel="noopener"><ArrowDownToLine :size="16" /> 打开原始文件</a><article v-for="chunk in preview.chunks.slice(0, 150)" :key="chunk.id" class="original-chunk"><span class="badge">{{ chunk.location }}</span><pre>{{ chunk.text }}</pre></article><p v-if="preview.chunks.length > 150" class="subtle-note">预览展示前 150 个片段，完整内容请打开原文件。</p><p v-if="!preview.chunks.length" class="empty-state compact">尚无解析结果，请查看任务状态。</p></template>
        <template v-if="modal === 'wiki-create'"><h2>创建 Wiki 主题</h2><p class="modal-description">先检索当前有效资料，再调用 Wiki 任务模型生成带引用的草稿。</p><form @submit.prevent="execute(() => request('/wiki', 'POST', { title: wikiTitle }), 'Wiki 整理任务已创建').then(result => { if (result) modal = '' })"><label>主题名称<input v-model="wikiTitle" required placeholder="例如：设备维护要求" /></label><button class="button primary full-width" :disabled="busy" type="submit">生成草稿</button></form></template>
        <template v-if="modal === 'wiki' && editingWiki"><h2>{{ editingWiki.title }}</h2><div class="wiki-editor-header"><span :class="['badge', editingWiki.status]">{{ statusNames[editingWiki.status] }}</span><button class="text-button" @click="execute(() => request(`/wiki/${editingWiki!.id}/refresh`, 'POST'), '更新任务已创建；不会直接覆盖人工内容')"><RefreshCw :size="14" /> 生成更新建议</button><a :href="`/api/wiki/${editingWiki.id}/export`" class="text-button">导出 Markdown</a></div><textarea v-model="wikiText" class="wiki-editor" aria-label="Wiki 内容" rows="12" /><div class="modal-actions"><button class="button secondary" :disabled="busy" @click="saveWiki(false)">保存人工修订</button><button class="button primary" :disabled="busy || !wikiText.trim()" @click="saveWiki(true)">审核并发布</button></div><details><summary>查看来源证据</summary><button v-for="(item, index) in editingWiki.evidence" :key="item.chunk_id" class="evidence-reference" @click="viewSource(item.source_id, item.version_id)">[{{ index + 1 }}] {{ item.title }} · {{ item.location }}</button></details><div v-for="(item, index) in editingWiki.history" :key="index"><details v-if="item.kind === 'suggestion'" class="suggestion"><summary>模型更新建议 {{ index + 1 }}</summary><div class="markdown-content" v-html="render(item.content)" /><button class="button secondary" @click="applySuggestion(index)">应用为新草稿</button></details></div></template>
        <template v-if="modal === 'connection'"><h2>添加模型平台</h2><p class="modal-description">一个平台可建立多个连接。地址按平台文档填写，密钥只发送给本机后端。</p><form @submit.prevent="createConnection"><label>连接名称<input v-model="connectionForm.name" required placeholder="例如：主用问答平台" /></label><label>接口协议<select v-model="connectionForm.protocol"><option value="openai">OpenAI 兼容</option><option value="anthropic">Anthropic 原生</option></select></label><label>API Base URL<input v-model="connectionForm.base_url" type="url" required placeholder="https://平台地址/v1" /></label><label>API Key<input v-model="connectionForm.api_key" type="password" autocomplete="new-password" required /></label><label class="inline-check"><input v-model="connectionForm.allow_fallback" type="checkbox" /> 允许此连接作为备用接收资料</label><button class="button primary full-width" :disabled="busy" type="submit">安全保存</button></form></template>
        <template v-if="modal === 'model'"><h2>添加模型</h2><p class="modal-description">能力为配置声明，添加后需执行测试。并非所有聊天模型都支持向量化。</p><form @submit.prevent="createModel"><label>平台连接<select v-model="modelForm.connection_id" required><option v-for="connection in connections" :key="connection.id" :value="connection.id">{{ connection.name }}</option></select></label><label>实际模型标识<input v-model="modelForm.name" list="remote-models" required placeholder="填写平台提供的模型 ID" /><datalist id="remote-models"><option v-for="name in remoteModels" :key="name" :value="name" /></datalist></label><div class="capability-options"><label class="inline-check"><input v-model="modelForm.capabilities" type="checkbox" value="chat" /> 文本生成</label><label class="inline-check"><input v-model="modelForm.capabilities" type="checkbox" value="embedding" /> 向量化</label><label class="inline-check"><input v-model="modelForm.capabilities" type="checkbox" value="rerank" /> 重排序</label></div><label>模型参数 JSON<textarea v-model="modelForm.parameters" rows="3" spellcheck="false" /></label><small>支持 temperature、top_p、max_tokens、dimensions；仅填写模型支持的参数。</small><button class="button primary full-width" :disabled="busy || !modelForm.capabilities.length" type="submit">添加模型</button></form></template>
        <template v-if="modal === 'rotate' && rotatingConnection"><h2>替换平台密钥</h2><p class="modal-description">{{ rotatingConnection.name }} 的已有密钥不会显示。</p><form @submit.prevent="execute(() => request(`/connections/${rotatingConnection!.id}`, 'PATCH', { api_key: replacementKey }), '密钥已更新').then(result => { if (result) { modal = ''; replacementKey = '' } })"><label>新 API Key<input v-model="replacementKey" type="password" autocomplete="new-password" required /></label><button class="button primary full-width" type="submit" :disabled="busy">安全替换</button></form></template>
      </section>
    </div>
  </div>
</template>
