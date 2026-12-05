<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import {
  ArrowRight, BookOpen, Check, ChevronRight, Database, Eye, FileText,
  FolderOpen, GitCompareArrows, LayoutDashboard, Link, LoaderCircle, MessageSquare,
  Moon, PanelRightClose, PanelRightOpen, Plus, RefreshCw, Search, Server, Settings2,
  ShieldCheck, Star, Sun, Trash2, Workflow, X,
} from 'lucide-vue-next'
const KnowledgeNetwork = defineAsyncComponent(() => import('./KnowledgeNetwork.vue'))
const SourcePreview = defineAsyncComponent(() => import('./SourcePreview.vue'))
const RetrievalLab = defineAsyncComponent(() => import('./RetrievalLab.vue'))
const CostMeter = defineAsyncComponent(() => import('./CostMeter.vue'))
const OfflineArchive = defineAsyncComponent(() => import('./OfflineArchive.vue'))
const ResearchWorkspace = defineAsyncComponent(() => import('./ResearchWorkspace.vue'))
const ExternalSources = defineAsyncComponent(() => import('./ExternalSources.vue'))
import GlobalSearch from './GlobalSearch.vue'
import ReviewInbox from './ReviewInbox.vue'
import SourceImport from './SourceImport.vue'
import ChatHistory from './ChatHistory.vue'
import AnswerSourceUpdates from './AnswerSourceUpdates.vue'
import SearchRecovery from './SearchRecovery.vue'
import type { InboxView } from './reviewInbox'
import { request, streamAsk } from './api'
import { canUploadToCategory, isUnclassified } from './categories'
import { costsLabel } from './billing'
import type { AskProgressEvent } from './api'
import { buildReviewInbox } from './reviewInbox'
import type { InboxAction, InboxEntry } from './reviewInbox'
import type {
  Answer, Category, CategoryForm, Connection, Evidence, Feedback, Job, Model, ModelCall, NASStatus, Overview,
  Review, Route, ScanEntry, Source, Wiki, Setup, KnowledgeGraph, SectionCards, ProcessingReceipt, RelationReview, WikiFileImport,
  EvaluationDraft, GlobalSearchHit, GlobalSearchKind, ParseReport, SearchDiagnosis, SearchMode, SourceDetails, SourcePage, Version, WikiActivity, WikiCompilation,
} from './types'

let _markdown: any = null
const markdownReady = ref(0)
async function getMarkdown() {
  if (!_markdown) {
    const { default: MarkdownIt } = await import('markdown-it')
    _markdown = new MarkdownIt({ html: false, linkify: false })
    _markdown.renderer.rules.image = () => '<span>[图片引用未加载]</span>'
    _markdown.inline.ruler.before('emphasis', 'kb_citation', (state: any, silent: boolean) => {
      const match = /^\[(\d+)\]/.exec(state.src.slice(state.pos))
      if (!match) return false
      if (!silent) {
        const token = state.push('kb_citation', '', 0)
        token.content = match[1]
      }
      state.pos += match[0].length
      return true
    })
    _markdown.renderer.rules.kb_citation = (tokens: any, index: number) => {
      const number = tokens[index].content
      return `<button type="button" class="citation-link" data-citation="${number}" aria-label="查看证据 ${number}">[${number}]</button>`
    }
    _markdown.inline.ruler.before('emphasis', 'kb_wikilink', (state: any, silent: boolean) => {
      const match = /^\[\[([^\]\n]{1,255})\]\]/.exec(state.src.slice(state.pos))
      if (!match) return false
      if (!silent) {
        const token = state.push('kb_wikilink', '', 0)
        token.content = match[1]
      }
      state.pos += match[0].length
      return true
    })
    _markdown.renderer.rules.kb_wikilink = (tokens: any, index: number) => {
      const [title, alias] = tokens[index].content.split('|', 2)
      const safeTitle = _markdown.utils.escapeHtml(title.trim())
      const safeLabel = _markdown.utils.escapeHtml((alias || title).trim())
      return `<button type="button" class="wiki-link" data-wiki-link="${safeTitle}">[[${safeLabel}]]</button>`
    }
    markdownReady.value += 1
  }
  return _markdown
}
const render = (content: string) => {
  void markdownReady.value
  if (_markdown) return _markdown.render(content || '')
  void getMarkdown()
  return ''
}
const page = ref('chat')
const theme = ref<'light' | 'dark'>(localStorage.getItem('kb-theme') === 'dark' ? 'dark' : 'light')
const contextOpen = ref(true)
const selectedEvidenceId = ref('')
const navigation = [
  { id: 'chat', title: '知识问答', icon: MessageSquare, pages: ['chat'] },
  { id: 'sources', title: '资料管理', icon: FolderOpen, pages: ['sources', 'jobs'] },
  { id: 'wiki', title: '知识整理', icon: BookOpen, pages: ['wiki', 'research', 'archive', 'graph', 'reviews'] },
  { id: 'models', title: '设置', icon: Settings2, pages: ['models', 'costs', 'overview', 'evaluation'] },
]
const pages: Record<string, { title: string; description: string }> = {
  chat: { title: '知识问答', description: '' },
  sources: { title: '资料管理', description: '添加资料、查看原件和管理分类。' },
  jobs: { title: '处理进度', description: '查看后台处理状态，遇到失败可重试。' },
  wiki: { title: '主题笔记', description: '按主题阅读整理后的资料，也可以写自己的笔记。' },
  research: { title: '跨资料研究', description: '拆分问题、查找原文，再把判断和证据一起保存。' },
  archive: { title: '离线归档', description: '把选中的笔记和引用整理成可以离线打开的目录。' },
  graph: { title: '知识关系', description: '查看哪些资料、章节和主题相互关联。' },
  reviews: { title: '待核查事项', description: '核对原文，处理更新建议、资料比较和问题反馈。' },
  models: { title: 'AI 设置', description: '启用后，可以根据资料生成回答、整理笔记和比较资料。' },
  overview: { title: '运行概览', description: '查看存储连接和知识库状态。' },
  costs: { title: '模型费用', description: '查看 Token 用量、按模型估价与预算进度。' },
  evaluation: { title: '检索与评估', description: '检查原文召回，并用题库重复验证检索质量。' },
}
const sourceTabs = [
  { id: 'files', title: '资料列表' }, { id: 'jobs', title: '处理进度' },
  { id: 'categories', title: '分类' }, { id: 'nas', title: '网络存储（NAS）' }, { id: 'external', title: '外部同步' },
]
const sourceTab = ref('files')
const archiveSeed = ref<Wiki | null>(null)
const researchSeed = ref<{ title: string; category_id: string | null; source_ids: string[]; questions: string[] } | null>(null)
const jobFilter = ref('all')
const jobSourceId = ref('')
const inboxStart = ref<InboxView>('pending')
const setup = ref<Setup | null>(null)
const graph = ref<KnowledgeGraph>({ nodes: [], edges: [], note: '' })
const relationReviews = ref<RelationReview[]>([])
const relationReviewTotal = ref(0)
const relationPendingTotal = ref(0)
const wikiFileImports = ref<WikiFileImport[]>([])
const inboxLoading = ref(false)
const inboxLoadError = ref(false)
const graphLoading = ref(false)
let graphRequest = 0
const trash = ref<Wiki[]>([])
const showTrash = ref(false)
const advancedModels = ref(false)
const addingPlatform = ref(false)
const showExistingModels = ref(false)
const simpleChat = ref('')
const simpleEmbedding = ref('')
const automatic = ref(false)
const presetForm = reactive({ provider: '', api_key: '', name: '' })
const wikiGenerate = ref(false)
const wikiEditing = ref(false)
const wikiFromGraph = ref(false)
const wikiQuery = ref('')
const wikiTag = ref('')
const wikiSource = ref('')
const wikiView = ref<'all' | 'favorite' | 'recent'>('all')
const wikiActivities = ref<Record<string, WikiActivity>>({})
const wikiDraftTags = ref('')
const wikiNewTags = ref('')
const compilationEntries = ref<WikiCompilation[]>([])
const compilationError = ref('')
const compilationLoading = ref(false)
const evaluationDeepLink = ref('')
const wikiCreateText = ref('')
const wikiCreateCategory = ref('')
const wikiSourceIds = ref<string[]>([])
const wikiEditTitle = ref('')
const sectionCards = ref<SectionCards>({ total: 0, cards: [] })
const cardContext = ref<{ kind: 'sources' | 'wiki'; id: string; version?: string; offset: number; title: string } | null>(null)
const cardFocus = ref('')
const processingReceipt = ref<ProcessingReceipt | null>(null)
const graphSource = ref('')
const graphQuery = ref('')
const graphVersions = ref(false)

const graphSourcesByCategory = computed(() => {
  return readySources.value.filter(source => graphCategory.value === 'all' || source.category_id === graphCategory.value)
})

const graphScopedNodes = computed(() => {
  let nodes = graph.value.nodes.filter(n => graphCategory.value === 'all' || n.category_id === graphCategory.value)
  const sourceId = graphSource.value
  if (sourceId) {
    const owned = new Set([sourceId, ...nodes.filter(node => node.source_id === sourceId).map(node => node.id)])
    const scope = new Set(owned)
    for (const edge of graph.value.edges) {
      if (owned.has(edge.from)) scope.add(edge.to)
      if (owned.has(edge.to)) scope.add(edge.from)
    }
    nodes = nodes.filter(node => scope.has(node.id))
  }
  const query = graphQuery.value.trim().toLowerCase()
  if (!query) return nodes

  const matches = new Set(nodes.filter(n => n.title.toLowerCase().includes(query)).map(n => n.id))
  const visible = new Set(matches)
  for (const edge of graph.value.edges) {
    if (matches.has(edge.from)) visible.add(edge.to)
    if (matches.has(edge.to)) visible.add(edge.from)
  }
  // Preserve the source of a matching or directly connected chapter.
  for (const node of nodes) {
    if (visible.has(node.id) && node.source_id) visible.add(node.source_id)
  }
  return nodes.filter(n => visible.has(n.id))
})
const graphScopedEdges = computed(() => {
  const ids = new Set(graphScopedNodes.value.map(n => n.id))
  return graph.value.edges.filter(e => ids.has(e.from) && ids.has(e.to))
})
const currentPage = computed(() => pages[page.value])
const currentSection = computed(() => navigation.find(item => item.pages.includes(page.value)))
const overview = ref<Overview | null>(null)
const nasStatus = ref<NASStatus | null>(null)
const scanEntries = ref<ScanEntry[]>([])
const scanSelection = ref<string[]>([])
const wikiMatches = ref<{ id: string; title: string }[]>([])
const sources = ref<Source[]>([])
const pendingCleanup = ref<{ source_id: string; attempts: number; errors: string[]; updated_at?: string }[]>([])
const connections = ref<Connection[]>([])
const models = ref<Model[]>([])
const modelCatalogLoaded = ref(false)
const connectionCards = computed(() => connections.value.map(connection => ({
  connection,
  linkedModels: models.value.filter(model => model.connection_id === connection.id),
})))
const routes = ref<Route[]>([])
const jobs = ref<Job[]>([])
const wikis = ref<Wiki[]>([])
const reviews = ref<Review[]>([])
const feedbacks = ref<Feedback[]>([])
const feedbackKind = ref<Exclude<Feedback['kind'], 'helpful'> | null>(null)
const feedbackComment = ref('')
const answers = ref<Answer[]>([])
const answerHistoryState = ref<'loading' | 'ready' | 'error'>('loading')
const activeHistoryAnswerId = ref('')
const historySelectionError = ref('')
const savedConversationId = sessionStorage.getItem('kb-conversation-id')
const conversationId = ref(savedConversationId || crypto.randomUUID())
sessionStorage.setItem('kb-conversation-id', conversationId.value)
const conversationAnswers = ref<Answer[]>([])
const explicitFollowup = ref<Answer | null>(null)
const skipFollowup = ref(false)
const calls = ref<ModelCall[]>([])
const busy = ref(false)
const refreshing = ref(false)
const notification = ref('')
const notificationError = ref(false)
const asking = ref(false)
const askError = ref('')
const askSteps = ref<AskProgressEvent[]>([])
const submittedQuery = ref('')
const submittedCategory = ref('')
type SubmittedScope = { category_id: string | null; source_ids: string[]; mode: SearchMode; historical: boolean }
const submittedScope = ref<SubmittedScope | null>(null)
const diagnosis = ref<SearchDiagnosis | null>(null)
const evaluationDraft = ref<EvaluationDraft | null>(null)
const searchedOriginals = ref(false)
const loadFinished = ref(false)
const sourceLoadError = ref(false)
const coreAvailability = ref<'available' | 'partial' | 'unavailable'>('available')
const initialLoadError = ref(false)
const serviceIssue = computed(() => coreAvailability.value === 'unavailable' ? '知识库服务暂不可用'
  : coreAvailability.value === 'partial' || initialLoadError.value ? '部分数据暂不可用' : '')
const chatAdvanced = ref(false)
const modal = ref('')
const modalError = ref('')
const modalDialog = ref<HTMLElement | null>(null)
let modalOpener: HTMLElement | null = null

watch(modal, async (current, previous) => {
  modalError.value = ''
  if (current && !previous) modalOpener = document.activeElement instanceof HTMLElement ? document.activeElement : null
  await nextTick()
  if (current === 'global-search') modalDialog.value?.querySelector<HTMLInputElement>('[data-global-search]')?.focus()
  else if (current) modalDialog.value?.focus()
  else if (modalOpener?.isConnected) modalOpener.focus()
})
const sourceQuery = ref('')
const categoryQuery = ref('')
const addingSources = ref(false)
const importPreferredCategory = ref('')
const sourceState = ref('all')
const library = ref<SourcePage | null>(null)
const libraryLoading = ref(false)
const libraryError = ref('')
const expandedSource = ref('')
const expandedDetails = ref<SourceDetails | null>(null)
const expandedError = ref('')
const libraryPage = ref(1)
const libraryPageSize = ref(20)
const sourceStates = [
  { id: 'all', title: '全部资料' }, { id: 'ready', title: '可搜索' },
  { id: 'processing', title: '处理中' }, { id: 'attention', title: '需处理' }, { id: 'offline', title: '已停用' },
] as const
let libraryRequest = 0
let filterTimer: ReturnType<typeof setTimeout> | undefined
const sourceCategory = ref('all')
const selectedSources = ref<string[]>([])
const categories = ref<Category[]>([])
const categoryStatus = ref<'loading' | 'ready' | 'error'>('loading')
let categoryRequest: Promise<void> | undefined
const chatCategory = ref('all')
const chatSourceIds = ref<string[]>([])
const draftSourceIds = ref<string[]>([])
const scopeQuery = ref('')
const scopeNotice = ref('')
const emptyNarrowedScope = ref(false)
const maxChatSources = 20
const wikiCategory = ref('all')
const graphCategory = ref('all')
const uploadCategory = ref('')
const moveCategoryTarget = ref('')
const editingCategory = ref<Category | null>(null)
const categoryForm = reactive<CategoryForm>({
  name: '', description: '', color: '#4f6ef7', enabled: true, rules: '', directories: [],
})
const categoryDirectoriesText = ref('')
const categoryColorOptions = [
  '#4f6ef7', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6',
  '#ec4899', '#06b6d4', '#84cc16', '#f97316', '#6366f1',
]
const uploadInput = ref<HTMLInputElement | null>(null)
const updatingSource = ref<string | null>(null)
const preview = ref<{
  source_id: string; title: string; filename: string; version_id: string; focus_id?: string
  quote?: string
  chunks: { id: string; text: string; location: string }[]
  parse_report?: ParseReport
} | null>(null)
const drawerEvidence = ref<Evidence[]>([])
const selectedEvidence = computed(() => drawerEvidence.value.find(item => item.chunk_id === selectedEvidenceId.value) || drawerEvidence.value[0] || null)
const query = ref('')
const queryMode = ref<SearchMode>('hybrid')
const historical = ref(false)
const chatModel = ref('')
const defaultChatModel = computed(() => models.value.find(model => model.id === setup.value?.routes.chat))
const defaultChatConnection = computed(() => connections.value.find(connection => connection.id === defaultChatModel.value?.connection_id))
const defaultChatEnabled = computed(() => !!setup.value?.routes.chat && defaultChatConnection.value?.enabled !== false)
const chatConfigured = computed(() => !!chatModel.value || defaultChatEnabled.value)
const primarySearchOnly = computed(() => historical.value || !chatConfigured.value)
const activeFollowup = computed(() => {
  if (primarySearchOnly.value || skipFollowup.value) return null
  const latest = explicitFollowup.value || conversationAnswers.value.at(-1)
  if (latest?.answer_state !== 'verified') return null
  const scope = answerScope(latest)
  const sameScope = (scope.category_id || 'all') === chatCategory.value && scope.source_ids.length === chatSourceIds.value.length
    && scope.source_ids.every(id => chatSourceIds.value.includes(id))
  return sameScope && (explicitFollowup.value || looksLikeFollowup(query.value)) ? latest : null
})
const answer = ref<Answer | null>(null)
const previousConversationAnswers = computed(() => conversationAnswers.value.filter(item => item.id !== answer.value?.id))
const isAnswerReadable = (item: Answer) => item.answer_state === 'verified'
  || item.answer_state === 'local_sensitive'
const isLegacyAnswer = (item: Answer) => !item.answer_state && !!item.model_id
const answerVerified = computed(() => answer.value?.answer_state === 'verified')
const answerReadable = computed(() => answerVerified.value || answer.value?.answer_state === 'local_sensitive')
const answerStateLabel = computed(() => {
  switch (answer.value?.answer_state) {
    case 'verification_failed': return '证据核验未通过'
    case 'model_error': return '模型暂不可用'
    case 'unconfigured': return 'AI 问答未启用'
    case 'no_evidence': return '未找到相关证据'
    case 'local_sensitive': return '凭据仅本地检索'
    case undefined: return answer.value && isLegacyAnswer(answer.value) ? '历史答案未复核' : '仅显示检索证据'
    default: return '仅显示检索证据'
  }
})
const askErrorHint = computed(() => {
  if (/向量|Embedding|embedding|索引/.test(askError.value)) return '暂时无法按意思搜索，可以用关键词查原文。'
  if (/更新|下线|409/.test(askError.value)) return '提问期间资料发生变化，请重新提问以使用最新原文。'
  return searchedOriginals.value ? '关键词已保留，可以重新搜索。' : '问题已保留，可以重新提问或直接查原文。'
})
const evidenceResults = ref<Evidence[]>([])
const recoveryNarrowed = computed(() => Boolean(submittedScope.value?.category_id || submittedScope.value?.source_ids.length))
const recoveryKeywords = computed(() => (diagnosis.value?.mode ?? submittedScope.value?.mode) !== 'keyword')
const searchWarnings = ref<string[]>([])
const wikiTitle = ref('')
const editingWiki = ref<Wiki | null>(null)
const emptyWikiLinks = () => ({ outgoing: [] as { id: string; title: string }[], backlinks: [] as { id: string; title: string }[],
  links: [] as { target: string; reason: string }[], invalid_evidence: [] as string[] })
const wikiLinks = ref(emptyWikiLinks())
const wikiText = ref('')
const reviewComment = ref('')
const rotatingConnection = ref<Connection | null>(null)
const editingConnection = ref<Connection | null>(null)
const replacementKey = ref('')
const connectionForm = reactive({
  name: '', protocol: 'openai', base_url: '', api_key: '', allow_fallback: false,
})
const modelForm = reactive({ connection_id: '', name: '', capabilities: ['chat'], parameters: '{}' })
const remoteModels = ref<string[] | null>([])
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

function resetRouteDrafts(preserveEdits = false) {
  for (const purpose of purposes) {
    const draft = routeChoices[purpose.id]
    if (preserveEdits && draft !== undefined
      && routeSignature(draft, fallbackChoices[purpose.id] || []) !== routeBaselines[purpose.id]) continue
    const configured = routes.value.find(item => item.purpose === purpose.id)
    routeChoices[purpose.id] = configured?.model_id || ''
    fallbackChoices[purpose.id] = [...(configured?.fallback_ids || [])]
    routeBaselines[purpose.id] = routeSignature(routeChoices[purpose.id], fallbackChoices[purpose.id])
    routeDraftVersions[purpose.id] = configured?.configuration_revision
      ?? setup.value?.configuration_revision ?? overview.value?.model_configuration_revision ?? 0
  }
}
const statusNames: Record<string, string> = {
  move_pending: '等待确认移动', move_conflict: '移动位置待核查',
  ready: '可以搜索', queued: '等待处理', processing: '正在读取', running: '执行中',
  done: '已完成', failed: '失败', draft: '待审核草稿', published: '已发布',
  stale: '待重新核验', pending: '待处理', accepted: '已确认', rejected: '已驳回',
  cancelled: '已取消', resolved: '已处理', empty: '无版本',
  imported: '已登记', ignored: '已忽略', missing: '原文件未发现', blocked: '暂不能导入',
  compiled: '自动整理', archived: '已移入回收站', unconfigured: '待配置模型', waiting: '等待解析',
}
const kindNames: Record<string, string> = {
  external_sync: '外部资料同步',
  ingest: '文件入库', wiki: 'Wiki 整理', compare: '资料比较', duplicate: '内容重复',
  related: '主题关联', comparison: '模型比较', helpful: '有帮助', incorrect: '答案错误',
  missing: '缺少资料', outdated: '来源过期',
  embedding: '补建向量', source_wiki: '来源整理',
}
const sourceName = (id: string) => sources.value.find(item => item.id === id)?.title || id.slice(0, 8)
const modelName = (id: string) => models.value.find(item => item.id === id)?.name || id.slice(0, 8)
function modelOptionLabel(model: Model) {
  const connection = connections.value.find(item => item.id === model.connection_id)
  return connection ? `${connection.name} / ${model.name}` : model.name
}
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false })
const readySources = computed(() => sources.value.filter(source => source.active && !source.nas_missing && !source.remote_missing && source.status === 'ready'))
const historicalSources = computed(() => sources.value.filter(source => source.has_history))
const scopeSources = computed(() => (historical.value ? historicalSources.value : readySources.value)
  .filter(source => chatCategory.value === 'all' || source.category_id === chatCategory.value))
const visibleScopeSources = computed(() => scopeSources.value.filter(source =>
  source.title.toLocaleLowerCase().includes(scopeQuery.value.trim().toLocaleLowerCase()),
))
const scopeBlocked = computed(() => emptyNarrowedScope.value || chatSourceIds.value.some(
  id => !scopeSources.value.some(source => source.id === id),
))
watch(chatCategory, () => {
  if (!chatSourceIds.value.length) return
  const remaining = chatSourceIds.value.filter(id => scopeSources.value.some(source => source.id === id))
  if (remaining.length === chatSourceIds.value.length) return
  chatSourceIds.value = remaining
  emptyNarrowedScope.value = !remaining.length
  scopeNotice.value = remaining.length ? '已移除新分类范围之外的资料。' : ''
})
const hasProcessingSources = computed(() => sources.value.some(source => source.catalog_state === 'processing'))
const comparisonHint = computed(() => {
  if (selectedSources.value.length > 4) return '每次可以比较 2 至 4 份资料。'
  const selected = readySources.value.filter(source => selectedSources.value.includes(source.id))
  if (selected.length !== selectedSources.value.length) return '仅可比较已就绪且参与搜索的资料。'
  if (new Set(selected.map(source => source.category_id)).size > 1) return '请选择同一个分类中的资料。'
  return ''
})
const visibleJobs = computed(() => {
  return jobs.value.filter(job => (!jobSourceId.value || job.source_id === jobSourceId.value)
    && (jobFilter.value === 'all' || (jobFilter.value === 'in-progress'
      ? ['queued', 'running'].includes(job.status) : job.status === jobFilter.value)))
})
const wikiTags = computed(() => [...new Set(wikis.value.flatMap(item => item.tags || []))].sort())
const uncategorizedWikiValue = computed(() =>
  categories.value.some(item => item.id === 'unclassified' && !isUnclassified(item)) ? '' : 'unclassified')
const filteredWikis = computed(() => {
  const query = wikiQuery.value.trim().toLocaleLowerCase()
  const selected = wikis.value.filter(item =>
    (wikiCategory.value === 'all' || item.category_id === wikiCategory.value
      || (!item.category_id && wikiCategory.value === uncategorizedWikiValue.value))
    && (!query || [item.title, item.content, ...(item.tags || [])].some(text => text.toLocaleLowerCase().includes(query)))
    && (!wikiTag.value || item.tags?.includes(wikiTag.value))
    && (!wikiSource.value || item.evidence.some(evidence => evidence.source_id === wikiSource.value))
    && (wikiView.value !== 'favorite' || wikiActivities.value[item.id]?.favorite)
    && (wikiView.value !== 'recent' || wikiActivities.value[item.id]?.last_opened),
  )
  if (wikiView.value === 'recent') selected.sort((left, right) =>
    (wikiActivities.value[right.id]?.last_opened || '').localeCompare(wikiActivities.value[left.id]?.last_opened || ''))
  return selected
})

function wikiSnippet(wiki: Wiki) {
  const text = wiki.content
  const needle = wikiQuery.value.trim().toLocaleLowerCase()
  const index = needle ? text.toLocaleLowerCase().indexOf(needle) : -1
  const start = Math.max(0, index - 35)
  return `${start ? '…' : ''}${text.slice(start, start + 130)}${text.length > start + 130 ? '…' : ''}`
}
const categoryName = (id: string | null | undefined) => {
  return categories.value.find(c => c.id === id)?.name || '未分类'
}
const categoryColorOf = (id: string | null | undefined) => {
  const category = categories.value.find(c => c.id === id)
  return category && !isUnclassified(category) ? category.color : '#9ca3af'
}
const enabledCategories = computed(() => categories.value.filter(canUploadToCategory))
const chosenPreset = computed(() => setup.value?.presets.find(preset => preset.id === presetForm.provider))
const wikiCreateSources = computed(() => readySources.value.filter(source => !wikiCreateCategory.value || source.category_id === wikiCreateCategory.value))
const inboxEntries = computed(() => buildReviewInbox(
  relationReviews.value, reviews.value, wikiFileImports.value, wikis.value, feedbacks.value, sources.value,
))
const loadedPendingRelations = computed(() => relationReviews.value.filter(item => item.review_status === 'pending').length)
const morePendingRelations = computed(() => loadedPendingRelations.value < relationPendingTotal.value)
const moreReviewedRelations = computed(() =>
  relationReviews.value.length - loadedPendingRelations.value < relationReviewTotal.value - relationPendingTotal.value,
)
const pendingReviewCount = computed(() => inboxEntries.value.filter(item => item.view === 'pending').length
  + Math.max(0, relationPendingTotal.value - loadedPendingRelations.value))
const stats = computed(() => [
  { title: '归档资料', value: overview.value?.sources ?? 0, icon: FolderOpen, note: '原始文件保存在 NAS' },
  { title: '有效资料', value: overview.value?.active_sources ?? 0, icon: ShieldCheck, note: '默认检索范围' },
  { title: '知识片段', value: overview.value?.chunks ?? 0, icon: Database, note: '保留原文位置与版本' },
  { title: '待审事项', value: pendingReviewCount.value, icon: GitCompareArrows, note: '需要人工判断的事项' },
])

function notify(message: string, error = false) {
  notification.value = message
  notificationError.value = error
}

type ReadData = <T>(path: string) => Promise<T>
async function readList<T>(read: ReadData, path: string) {
  const data = await read<T[]>(path)
  if (!Array.isArray(data)) throw new Error('知识库服务返回了无效的数据，请重试。')
  return data
}

const initialReads = new Set<(read: ReadData) => Promise<unknown>>([
  async read => { connections.value = await readList<Connection>(read, '/connections') },
  async read => {
    models.value = await readList<Model>(read, '/models')
    modelCatalogLoaded.value = true
  },
  async read => { routes.value = await readList<Route>(read, '/routes') },
  async read => { feedbacks.value = await readList<Feedback>(read, '/feedback') },
  async read => {
    if (!await loadAnswerHistory(read)) throw new Error('暂时无法读取历史问答')
  },
  async read => { calls.value = await readList<ModelCall>(read, '/calls') },
  async read => {
    const data = await read<Setup>('/setup')
    if (!data?.routes || !Array.isArray(data.presets)) throw new Error('无法读取 AI 配置')
    const initial = !setup.value
    setup.value = data
    if (initial) {
      automatic.value = Object.keys(data.routes).length > 0 && data.automatic
    }
  },
  async read => { trash.value = await readList<Wiki>(read, '/wiki/trash') },
  async read => {
    const id = conversationId.value
    const turns = await readList<Answer>(read, `/conversations/${id}/answers`)
    const latest = turns[turns.length - 1]
    if (latest && conversationId.value === id && !submittedQuery.value && !query.value.trim() && !asking.value) {
      displayHistoryConversation(turns, latest)
    }
  },
])

async function loadInitialData(read: ReadData) {
  const pending = [...initialReads]
  const results = await Promise.allSettled(pending.map(loadData => loadData(read)))
  results.forEach((result, index) => {
    if (result.status === 'fulfilled') initialReads.delete(pending[index])
  })
  initialLoadError.value = initialReads.size > 0
}

let inboxInitialized = false
let lastInboxRefresh = 0
let reviewChanges = 0
async function load() {
  if (refreshing.value || asking.value) return
  refreshing.value = true
  const controller = new AbortController()
  const deadline = setTimeout(() => controller.abort(), 12000)
  try {
    const reviewVersion = reviewChanges
    const read: ReadData = path => request(path, 'GET', undefined, controller.signal)
    // 核心数据：参与轮询（每 5 秒）
    const core = Promise.allSettled([
      read<Overview>('/overview').then(data => {
        if (typeof data?.nas?.mounted !== 'boolean') throw new Error('无法读取运行概览')
        return data
      }),
      readList<Source>(read, '/source-catalog'),
      readList<Job>(read, page.value === 'jobs' && jobSourceId.value ? `/jobs?source_id=${encodeURIComponent(jobSourceId.value)}` : '/jobs'),
      readList<Review>(read, '/reviews'),
      read<NASStatus>('/nas/status'),
      read<{ entries: ScanEntry[] }>('/nas/scan'),
      loadCategories(read),
      readList<(typeof pendingCleanup.value)[number]>(read, '/cleanup'),
    ] as const)
    const [results] = await Promise.all([core, loadInitialData(read)])
    const [status, catalog, jobList, reviewList, nas, scan, , cleanup] = results
    sourceLoadError.value = catalog.status === 'rejected'
    coreAvailability.value = status.status === 'rejected' && sourceLoadError.value ? 'unavailable'
      : results.some(result => result.status === 'rejected') ? 'partial' : 'available'
    if (status.status === 'fulfilled') {
      const revisionChanged = overview.value && overview.value.revision !== status.value.revision
      overview.value = status.value
      if (revisionChanged) await loadAnswerHistory(read, true)
    }
    if (catalog.status === 'fulfilled') sources.value = catalog.value
    if (jobList.status === 'fulfilled') jobs.value = jobList.value
    if (reviewVersion === reviewChanges && reviewList.status === 'fulfilled') reviews.value = reviewList.value
    if (nas.status === 'fulfilled') nasStatus.value = nas.value
    if (scan.status === 'fulfilled') scanEntries.value = scan.value.entries
    if (cleanup.status === 'fulfilled') pendingCleanup.value = cleanup.value
    loadFinished.value = true
    if (page.value === 'sources' && sourceTab.value === 'files') {
      void refreshSourcePage()
      if (expandedSource.value) void loadSourceDetails(expandedSource.value)
    }

    // Wiki 列表：只在首次或进入相关页面时加载（数据量大）
    if (page.value === 'wiki' && !editingWiki.value) await refreshWikis(read)

    if (coreAvailability.value !== 'unavailable' && (!inboxInitialized
      || (page.value === 'reviews' && !busy.value && Date.now() - lastInboxRefresh > 30000))) {
      inboxInitialized = true
      void refreshInbox()
    }

    // 知识图谱：只在图谱页加载（10-20秒，不参与轮询）
    if (page.value === 'graph' && !graph.value.nodes.length && !graphLoading.value) {
      loadGraph()
    }

    if (processingReceipt.value?.tasks.length) {
      const ids = processingReceipt.value.tasks.slice(0, 100).map(t => t.id).join(',')
      const live = await read<ProcessingReceipt['tasks']>(`/processing/status?task_ids=${ids}`)
      processingReceipt.value.tasks = processingReceipt.value.tasks.map(task => live.find(t => t.id === task.id) || task)
    }
    resetRouteDrafts(true)
  } catch (error) {
    if (!loadFinished.value) coreAvailability.value = 'unavailable'
    notify(error instanceof Error ? error.message : '服务连接失败', true)
  } finally {
    clearTimeout(deadline)
    loadFinished.value = true
    refreshing.value = false
  }
}

function onGraphCategoryChange() {
  // 切换分类后，如果当前选中的关联资料不在新分类里，清空选择
  if (graphSource.value && graphCategory.value !== 'all') {
    const source = sources.value.find(s => s.id === graphSource.value)
    if (!source || source.category_id !== graphCategory.value) {
      graphSource.value = ''
    }
  }
  loadGraph()
}

async function loadGraph() {
  const requestId = ++graphRequest
  graphLoading.value = true
  const params = new URLSearchParams({ include_versions: String(graphVersions.value) })
  if (graphCategory.value !== 'all') params.set('category_id', graphCategory.value)
  const url = `/knowledge/graph?${params}`
  try {
    const result = await request<KnowledgeGraph>(url)
    if (requestId === graphRequest) graph.value = result
  } catch (e) {
    if (requestId === graphRequest) notify(e instanceof Error ? e.message : '图谱加载失败', true)
  } finally {
    if (requestId === graphRequest) graphLoading.value = false
  }
}

function switchPage(destination: string) {
  if (destination !== page.value) window.scrollTo(0, 0)
  if (page.value === 'archive' && destination !== 'archive') archiveSeed.value = null
  if (page.value === 'research' && destination !== 'research') researchSeed.value = null
  page.value = destination
  if (destination === 'graph') void loadGraph()
  if (destination === 'reviews') {
    inboxInitialized = true
    void refreshInbox()
  }
  if (destination === 'wiki') void refreshWikis()
  if (destination === 'sources' && sourceTab.value === 'files') void refreshSourcePage()
}

function openSources(tab = 'files') {
  sourceTab.value = tab
  if (tab === 'jobs') {
    jobSourceId.value = ''
    jobFilter.value = 'all'
  }
  switchPage(tab === 'jobs' ? 'jobs' : 'sources')
}

async function refreshSourcePage() {
  const attempt = ++libraryRequest
  libraryLoading.value = true
  const params = new URLSearchParams({ q: sourceQuery.value, state: sourceState.value,
    page: String(libraryPage.value), page_size: String(libraryPageSize.value) })
  if (sourceCategory.value !== 'all') params.set('category_id', sourceCategory.value)
  try {
    const data = await request<SourcePage>(`/sources/page?${params}`)
    if (attempt !== libraryRequest) return
    if (!Array.isArray(data?.items) || !data.counts || typeof data.page !== 'number') {
      throw new Error('资料列表返回了无效的数据，请重试。')
    }
    library.value = data
    libraryPage.value = data.page
    libraryError.value = ''
  } catch (error) {
    if (attempt === libraryRequest) libraryError.value = error instanceof Error ? error.message : '资料列表读取失败'
  } finally {
    if (attempt === libraryRequest) libraryLoading.value = false
  }
}

watch([sourceQuery, sourceCategory, sourceState, libraryPageSize], () => {
  libraryPage.value = 1
  expandedSource.value = ''
  libraryRequest++
  clearTimeout(filterTimer)
  filterTimer = setTimeout(refreshSourcePage, 160)
})

function turnLibraryPage(number: number) {
  libraryPage.value = number
  expandedSource.value = ''
  void refreshSourcePage()
}

async function loadSourceDetails(id: string) {
  try {
    const details = await request<SourceDetails>(`/sources/${id}/details`)
    if (expandedSource.value === id) { expandedDetails.value = details; expandedError.value = '' }
  } catch (error) {
    if (expandedSource.value === id) expandedError.value = error instanceof Error ? error.message : '详情读取失败'
  }
}

function toggleLibraryDetails(event: Event, id: string) {
  if (!(event.currentTarget instanceof HTMLDetailsElement)) return
  if (!event.currentTarget.open) {
    if (expandedSource.value === id) expandedSource.value = ''
    return
  }
  if (expandedSource.value === id) return
  expandedSource.value = id
  expandedDetails.value = null
  expandedError.value = ''
  void loadSourceDetails(id)
}

function openJobs(sourceId = '', filter = 'all') {
  openSources('jobs')
  jobSourceId.value = sourceId
  jobFilter.value = filter
  void load()
}

function openReviews(view: InboxView = 'pending') {
  inboxStart.value = view
  switchPage('reviews')
}

async function refreshWikis(read: ReadData = request) {
  const result = await Promise.allSettled([read<Wiki[]>('/wiki'), read<WikiActivity[]>('/wiki/activity')])
  if (result[0].status === 'fulfilled') wikis.value = result[0].value
  if (result[1].status === 'fulfilled') wikiActivities.value = Object.fromEntries(result[1].value.map(row => [row.wiki_id, row]))
}

function openImport() {
  importPreferredCategory.value = sourceCategory.value
  modal.value = 'import'
  refreshImportCategories()
}

function loadCategories(read: ReadData) {
  categoryRequest ??= readList<Category>(read, '/categories')
    .then(items => {
      categories.value = items
      categoryStatus.value = 'ready'
    })
    .catch(error => {
      categoryStatus.value = 'error'
      throw error
    })
    .finally(() => { categoryRequest = undefined })
  return categoryRequest
}

function refreshImportCategories() {
  if (categoryStatus.value === 'error') categoryStatus.value = 'loading'
  const read: ReadData = path => request(path, 'GET', undefined, AbortSignal.timeout(12000))
  void loadCategories(read).catch(() => {})
}

function openImportCategories() {
  closeModal()
  openSources('categories')
}

function closeModal() {
  if (addingSources.value || busy.value) return
  if (modal.value === 'connection') connectionForm.api_key = ''
  if (modal.value === 'rotate') replacementKey.value = ''
  modal.value = ''
}

function openGlobalSearch() {
  if (!modal.value && !busy.value) modal.value = 'global-search'
}

function onSearchShortcut(event: KeyboardEvent) {
  if (event.isComposing || !(event.metaKey || event.ctrlKey) || event.altKey || event.key.toLowerCase() !== 'k') return
  if (modal.value && modal.value !== 'global-search') return
  event.preventDefault()
  if (modal.value === 'global-search') closeModal()
  else openGlobalSearch()
}

async function openGlobalHit(kind: GlobalSearchKind, hit: GlobalSearchHit) {
  if (busy.value) return
  if (kind === 'answers' && wikiEditing.value && !leaveWikiEditor()) return
  closeModal()
  if (kind === 'files') await viewSource(hit.id, hit.version_id || undefined)
  else if (kind === 'chunks' && hit.source_id && hit.version_id) await viewSource(hit.source_id, hit.version_id, hit.id)
  else if (kind === 'notes') await openWikiById(hit.id)
  else if (kind === 'answers') {
    try {
      const item = await request<Answer>(`/answers/${hit.id}`)
      switchPage('chat')
      await openHistoryAnswer(item)
    } catch (error) {
      notify(error instanceof Error ? error.message : '这条历史问答已不可用。', true)
    }
  }
}

function onModalKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    closeModal()
    return
  }
  if (event.key !== 'Tab') return
  const items = Array.from(modalDialog.value?.querySelectorAll<HTMLElement>(
    'button:not(:disabled), a[href], input:not(:disabled):not([type=hidden]), select:not(:disabled), textarea:not(:disabled), summary, [tabindex="0"]',
  ) || []).filter(item => item.getClientRects().length > 0)
  const first = items[0]
  const last = items[items.length - 1]
  if (!first || !last) {
    event.preventDefault()
  } else if (event.shiftKey && (document.activeElement === first || document.activeElement === modalDialog.value)) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

function finishImport(count: number) {
  sourceQuery.value = ''
  sourceCategory.value = 'all'
  sourceState.value = 'all'
  openSources()
  notify(`已添加 ${count} 份资料。处理进度会自动更新，资料显示「可以搜索」后就能查原文。`)
  void load()
}

async function compareSelected() {
  if (selectedSources.value.length < 2 || comparisonHint.value) return
  const result = await execute(() => request('/compare', 'POST', selectedSources.value), '比较任务已排队，完成后可在待核查事项查看原文和结论。')
  if (result) {
    selectedSources.value = []
    openReviews('tasks')
  }
}

type RelationReviewPage = { total: number; pending: number; reviewed: number; items: RelationReview[] }

async function refreshInbox(more?: 'pending' | 'history') {
  if (inboxLoading.value) return
  inboxLoading.value = true
  inboxLoadError.value = false
  lastInboxRefresh = Date.now()
  try {
    const offset = more === 'pending' ? loadedPendingRelations.value
      : more === 'history' ? relationReviews.value.length - loadedPendingRelations.value : 0
    const limit = more ? 25 : Math.min(100, Math.max(25, relationReviews.value.length))
    const loadRelations = async () => {
      const data = await request<RelationReviewPage>(`/knowledge/relations?offset=${offset}&limit=${limit}${more ? `&scope=${more}` : ''}`)
      relationReviews.value = more ? [...relationReviews.value, ...data.items] : data.items
      relationPendingTotal.value = data.pending ?? data.items.filter(item => item.review_status === 'pending').length
      relationReviewTotal.value = data.reviewed === undefined ? data.total : data.pending + data.reviewed
    }
    const tasks = [loadRelations()]
    if (!more) tasks.push(
      request<WikiFileImport[]>('/wiki/file-imports').then(rows => { wikiFileImports.value = rows }),
      request<Wiki[]>('/wiki').then(rows => { wikis.value = rows }),
      request<Feedback[]>('/feedback').then(rows => { feedbacks.value = rows }),
    )
    inboxLoadError.value = (await Promise.allSettled(tasks)).some(result => result.status === 'rejected')
  } finally {
    inboxLoading.value = false
  }
}

async function scanWikiFileImports() {
  const result = await execute(() => request<WikiFileImport[]>('/wiki/file-imports/scan', 'POST'))
  if (result) {
    wikiFileImports.value = result
    notify(result.some(item => item.status === 'pending') ? '已发现可审核的 Wiki 正文修改' : '扫描完成，暂无正文修改待审核')
  }
}

function refreshPage() {
  void load()
  if (page.value === 'reviews') void refreshInbox()
  if (page.value === 'graph') void loadGraph()
  if (page.value === 'models') void refreshModelConfiguration().catch(error => notify(error.message, true))
  if (page.value === 'wiki') void request<Wiki[]>('/wiki/trash').then(items => { trash.value = items }).catch(() => {})
}

async function performInboxAction(item: InboxEntry, action: InboxAction, decision: string) {
  const status = action === 'accept' ? 'accepted' : 'rejected'
  const result = await execute(async () => {
    if (item.kind === 'relation') {
      const relation = item.relation
      const result = await request<{ reviewed_at: string }>('/knowledge/relations', 'PATCH', {
        card_id: relation.card_id, source_id: relation.to, card_version_id: relation.card_version_id,
        source_version_id: relation.source_version_id, status, decision,
      })
      relationReviews.value = relationReviews.value.map(row => row.card_id === relation.card_id && row.to === relation.to
        ? { ...row, review_status: status, reviewed_at: result.reviewed_at, decision } : row)
      if (relation.review_status === 'pending') relationPendingTotal.value = Math.max(0, relationPendingTotal.value - 1)
      graph.value = { nodes: [], edges: [], note: '' }
      return status === 'accepted' ? '关系已确认' : '关系已驳回'
    }
    if (item.kind === 'comparison') {
      const review = item.review
      if (action === 'compare') {
        await request('/compare', 'POST', review.source_ids)
        return '比较任务已排队'
      }
      if (action === 'retry' && review.job) {
        const job = await request<Job>(`/jobs/${review.job.id}/retry`, 'POST')
        reviewChanges += 1
        reviews.value = reviews.value.map(row => row.id === review.id ? { ...row, job, can_confirm: false } : row)
        return '比较任务已重新排队'
      }
      const saved = await request<Review>(`/reviews/${review.id}`, 'PATCH', {
        status, decision: decision || '人工关闭比较事项',
      })
      reviewChanges += 1
      reviews.value = reviews.value.map(row => row.id === review.id ? { ...row, ...saved } : row)
      return status === 'accepted' ? '比较结论已记录' : '比较事项已关闭'
    }
    if (item.kind === 'file') {
      const file = item.file
      const saved = await request<{ revision?: number }>(`/wiki/file-imports/${file.wiki_id}/decide`, 'POST', {
        sha256: file.disk_sha256, revision: file.revision, status,
      })
      if (status === 'rejected') {
        wikiFileImports.value = wikiFileImports.value.map(row => row.wiki_id === file.wiki_id ? { ...row, status } : row)
        return '本次 NAS 修改已忽略'
      }
      wikiFileImports.value = wikiFileImports.value.filter(row => row.wiki_id !== file.wiki_id)
      wikis.value = wikis.value.map(wiki => wiki.id === file.wiki_id ? {
        ...wiki, status: 'draft', content: file.content, revision: saved.revision ?? wiki.revision + 1,
        history: [...wiki.history, { kind: 'revision', revision: wiki.revision, content: wiki.content,
          evidence: wiki.evidence, nas_import: { path: file.path, content: file.content } }],
      } : wiki)
      return 'NAS 正文已导入为草稿，可在 Wiki 审核发布'
    }
    if (item.kind === 'suggestion') {
      const operation = status === 'accepted' ? 'apply' : 'dismiss'
      const wiki = await request<Wiki>(`/wiki/${item.wiki.id}/suggestions/${item.position}/${operation}`, 'POST', { revision: item.wiki.revision })
      wikis.value = wikis.value.map(row => row.id === wiki.id ? wiki : row)
      return status === 'accepted' ? '更新建议已应用为草稿' : '更新建议已忽略'
    }
    if (item.kind === 'feedback') {
      await request(`/feedback/${item.feedback.id}/resolve`, 'POST')
      feedbacks.value = feedbacks.value.map(row => row.id === item.feedback.id ? { ...row, status: 'resolved' } : row)
      return '反馈已标记为已处理'
    }
    return ''
  })
  if (!result) return false
  notify(result)
  return true
}

async function execute<T>(action: () => Promise<T>, success = ''): Promise<T | undefined> {
  if (busy.value) return
  busy.value = true
  modalError.value = ''
  try {
    const result = await action()
    if (success) notify(success)
    await load()
    return result
  } catch (error) {
    const message = error instanceof Error ? error.message : '操作失败'
    if (modal.value) modalError.value = message
    else notify(message, true)
  } finally {
    busy.value = false
  }
}

async function fillMissing(sourceId?: string) {
  const result = await execute(() => request<ProcessingReceipt>('/processing', 'POST', {
    source_ids: sourceId ? [sourceId] : [],
  }))
  if (result) {
    processingReceipt.value = {
      ...result, tasks: result.tasks || [], blocked: result.blocked || [],
      message: result.message || (result.scheduled ? `已新增 ${result.scheduled} 个补齐任务` : '没有新增任务，现有处理进度见资料管理'),
    }
    notify(processingReceipt.value.message, !!processingReceipt.value.blocked.length)
    await nextTick()
    document.querySelector('.repair-receipt')?.scrollIntoView({ block: 'start', behavior: 'smooth' })
  }
}

function chooseUploadVersion(sourceId: string) {
  updatingSource.value = sourceId
  uploadInput.value?.click()
}

async function uploadVersion(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  const sourceId = updatingSource.value
  input.value = ''
  if (!file || !sourceId) return
  const body = new FormData()
  body.append('file', file)
  body.append('source_id', sourceId)
  await execute(() => request('/sources/upload', 'POST', body), '新版本已添加，处理完成后会用于搜索。')
}

async function scanNAS() {
  await execute(() => request('/nas/scan', 'POST'), '扫描完成；历史资料需确认后入库')
}

async function confirmScan(ignore = false) {
  if (!ignore && !enabledCategories.value.some(item => item.id === uploadCategory.value)) {
    notify('请先选择入库分类', true)
    return
  }
  const entries = scanEntries.value.filter(item => scanSelection.value.includes(item.path))
    .map(item => ({ path: item.path, sha256: item.sha256 }))
  const body: Record<string, unknown> = { entries, ignore }
  if (!ignore) body.category_id = uploadCategory.value
  const result = await execute(() => request('/nas/confirm', 'POST', body),
    ignore ? '已忽略所选版本' : '已创建入库任务；有模型路由时将按配置调用 API')
  if (result) scanSelection.value = []
}

async function viewSource(sourceId: string, versionId?: string, chunkId?: string, quote?: string) {
  const result = await execute(() => request<{
    source: Source; version: Version | null; chunks: { id: string; text: string; location: string }[]
  }>(`/sources/${sourceId}/content${versionId ? `?version_id=${encodeURIComponent(versionId)}` : ''}`))
  if (result) {
    preview.value = {
      source_id: sourceId, title: result.source.title, filename: result.version?.path.split('/').pop() || result.source.title,
      version_id: result.version?.id || '', focus_id: chunkId, quote, chunks: result.chunks, parse_report: result.version?.parse_report,
    }
    modal.value = 'preview'
  }
}

function chooseEvidence(index: number) {
  const item = evidenceResults.value[index]
  if (!item) return
  drawerEvidence.value = evidenceResults.value
  selectedEvidenceId.value = item.chunk_id
  contextOpen.value = true
}

function showTurnEvidence(turn: Answer, index = 0) {
  const item = turn.evidence[index]
  if (!item) return
  drawerEvidence.value = turn.evidence
  selectedEvidenceId.value = item.chunk_id
  contextOpen.value = true
}

function onTurnCitationClick(event: MouseEvent, turn: Answer) {
  const target = event.target instanceof Element ? event.target.closest<HTMLButtonElement>('[data-citation]') : null
  const number = Number(target?.dataset.citation)
  const item = turn.evidence[number - 1]
  if (!item) return
  if (/\.pdf$/i.test(item.title)) {
    const quotes = new Set(turn.support_checks?.flatMap(check => check.quotes)
      .filter(quote => quote.number === number).map(quote => quote.text))
    const quote = quotes.size === 1 ? [...quotes][0] : undefined
    void viewSource(item.source_id, item.version_id, item.chunk_id, quote)
  } else {
    showTurnEvidence(turn, number - 1)
  }
}

function scrollToEvidence() {
  const section = document.querySelector<HTMLDetailsElement>('.evidence-section')
  if (section) {
    section.open = true
    section.scrollIntoView({ block: 'start', behavior: 'smooth' })
  }
}

function describeScope(category: string, selected: { title: string }[] = []) {
  if (!selected.length) return category
  const titles = selected.slice(0, 3).map(source => source.title).join('、')
  return `${category} · ${titles}${selected.length > 3 ? `等 ${selected.length} 份资料` : ''}`
}

function openSourceScope() {
  draftSourceIds.value = chatSourceIds.value.filter(id => scopeSources.value.some(source => source.id === id))
  scopeQuery.value = ''
  modal.value = 'chat-scope'
}

function clearSourceScope() {
  chatSourceIds.value = []
  emptyNarrowedScope.value = false
  scopeNotice.value = ''
}

function answerScope(item: Answer): SubmittedScope {
  return {
    category_id: item.category_id || null, source_ids: (item.selected_sources ?? []).map(source => source.id),
    mode: item.mode || 'hybrid', historical: false,
  }
}

async function restoreChatScope(scope: SubmittedScope) {
  clearSourceScope()
  const categoryMissing = scope.category_id && !categories.value.some(category => category.id === scope.category_id && category.enabled)
  chatCategory.value = categoryMissing ? 'all' : scope.category_id || 'all'
  historical.value = scope.historical
  queryMode.value = scope.mode === 'vector' && !setup.value?.routes.embedding ? 'keyword' : scope.mode
  await nextTick()
  chatSourceIds.value = [...scope.source_ids]
  if (categoryMissing) emptyNarrowedScope.value = true
}

async function restoreQuestion(question: string, scope: SubmittedScope) {
  query.value = question
  await restoreChatScope(scope)
  focusQuestion()
}

function reaskAnswer(item: Answer) {
  if (busy.value) return
  resetFollowup()
  skipFollowup.value = true
  void restoreQuestion(item.question, answerScope(item))
}

function looksLikeFollowup(text: string) {
  return /^(?:那(?:么|[，,、\s]|它|这个|多久|怎么|要|还|能|可以|.{1,28}[呢吗？?]$)|它|上述|前面|刚才|这(?:个|条|份|些|项|种|一步)|该(?:设备|流程|条款|步骤|资料)|what about\b|how about\b|can it\b|how (?:often|long|frequently)[?？]?$)/i.test(text.trim())
}

function resetFollowup() {
  explicitFollowup.value = null
  skipFollowup.value = false
}

async function beginFollowup(item: Answer) {
  if (busy.value) return
  skipFollowup.value = false
  explicitFollowup.value = item
  await restoreQuestion(query.value, answerScope(item))
}

function skipContext() {
  explicitFollowup.value = null
  skipFollowup.value = true
}

async function recoverSearch(action: 'edit' | 'keywords' | 'broaden') {
  if (!submittedScope.value || busy.value) return
  const scope = submittedScope.value
  await restoreQuestion(submittedQuery.value, action === 'broaden' ? { ...scope, category_id: null, source_ids: [] } : scope)
  if (action !== 'edit' && !scopeBlocked.value) await ask(true, 'keyword')
}

function applySourceScope() {
  chatSourceIds.value = [...draftSourceIds.value]
  emptyNarrowedScope.value = false
  scopeNotice.value = ''
  closeModal()
}

function onCitationClick(event: MouseEvent) {
  if (answer.value) onTurnCitationClick(event, answer.value)
}

async function loadAnswerHistory(read: ReadData = request, background = false) {
  if (!background) answerHistoryState.value = 'loading'
  try {
    answers.value = await readList<Answer>(read, '/answers')
    const byId = new Map(answers.value.map(item => [item.id, item]))
    function updateStatus(item: Answer): Answer {
      const updated = byId.get(item.id)
      if (!updated) return item
      return { ...item, source_changes: updated.source_changes, updated_sources: updated.updated_sources, evidence_valid: updated.evidence_valid }
    }
    conversationAnswers.value = conversationAnswers.value.map(updateStatus)
    if (answer.value) answer.value = updateStatus(answer.value)
    answerHistoryState.value = 'ready'
    return true
  } catch {
    if (!background) answerHistoryState.value = 'error'
    return false
  }
}

async function retryAnswerHistory() {
  if (busy.value) return
  busy.value = true
  try {
    await loadAnswerHistory()
  } finally {
    busy.value = false
  }
}

function startConversation() {
  if (busy.value) return
  conversationId.value = crypto.randomUUID()
  sessionStorage.setItem('kb-conversation-id', conversationId.value)
  conversationAnswers.value = []
  resetFollowup()
  activeHistoryAnswerId.value = ''
  historySelectionError.value = ''
  submittedQuery.value = ''
  submittedCategory.value = ''
  submittedScope.value = null
  diagnosis.value = null
  searchedOriginals.value = false
  query.value = ''
  answer.value = null
  evidenceResults.value = []
  drawerEvidence.value = []
  askSteps.value = []
  askError.value = ''
  searchWarnings.value = []
  wikiMatches.value = []
  contextOpen.value = false
  window.scrollTo(0, 0)
  focusQuestion()
}

function displayHistoryConversation(turns: Answer[], selected: Answer) {
  const latest = turns[turns.length - 1]
  conversationAnswers.value = turns
  resetFollowup()
  activeHistoryAnswerId.value = selected.id
  searchedOriginals.value = false
  wikiMatches.value = latest.wiki || []
  answer.value = latest
  submittedQuery.value = latest.question
  submittedCategory.value = describeScope(latest.category_name || '历史记录', latest.selected_sources)
  submittedScope.value = answerScope(latest)
  diagnosis.value = null
  query.value = ''
  evidenceResults.value = latest.evidence
  drawerEvidence.value = selected.evidence
  selectedEvidenceId.value = selected.evidence[0]?.chunk_id || ''
  askSteps.value = []
  askError.value = ''
  searchWarnings.value = []
  contextOpen.value = false
}

async function openHistoryAnswer(item: Answer) {
  if (busy.value) return
  busy.value = true
  historySelectionError.value = ''
  try {
    const turns = item.conversation_id
      ? await request<Answer[]>(`/conversations/${item.conversation_id}/answers`)
      : [item]
    const selected = turns.find(turn => turn.id === item.id)
    if (!selected) {
      answers.value = answers.value.filter(turn => turn.id !== item.id)
      historySelectionError.value = '这条历史问答已不可用。'
      return
    }
    conversationId.value = item.conversation_id || crypto.randomUUID()
    sessionStorage.setItem('kb-conversation-id', conversationId.value)
    displayHistoryConversation(turns, selected)
    await restoreChatScope(answerScope(turns[turns.length - 1]))
    await nextTick()
    const target = document.getElementById(`turn-${item.id}`)
    target?.scrollIntoView({ block: 'start' })
  } catch {
    historySelectionError.value = '暂时无法打开这条问答，请重试。'
  } finally {
    busy.value = false
  }
}

function toggleTheme() {
  theme.value = theme.value === 'light' ? 'dark' : 'light'
  document.documentElement.dataset.theme = theme.value
  localStorage.setItem('kb-theme', theme.value)
}

async function deleteSource(source: Source) {
  if (!window.confirm(`从知识库永久删除「${source.title}」及其索引、自动关系和关联问答？应用创建的原件副本与版本快照也会删除；手动放入 NAS 的原件保留。`)) return
  const result = await execute(() => request<{ cleanup_errors: string[]; pending: boolean }>(`/sources/${source.id}`, 'DELETE'))
  if (result) {
    selectedSources.value = selectedSources.value.filter(id => id !== source.id)
    graph.value = { nodes: [], edges: [], note: '' }
    evidenceResults.value = evidenceResults.value.filter(item => item.source_id !== source.id)
    drawerEvidence.value = drawerEvidence.value.filter(item => item.source_id !== source.id)
    selectedEvidenceId.value = evidenceResults.value[0]?.chunk_id || ''
    if (answer.value?.evidence.some(item => item.source_id === source.id)) {
      answer.value = null
      submittedQuery.value = ''
    }
    if (preview.value?.source_id === source.id) preview.value = null
    const [newWikis, newAnswers] = await Promise.all([
      request<Wiki[]>('/wiki'), request<Answer[]>('/answers'),
    ])
    wikis.value = newWikis
    answers.value = newAnswers
    conversationAnswers.value = await request<Answer[]>(`/conversations/${conversationId.value}/answers`)
    notify(result.pending ? `知识记录已删除，文件或向量清理将自动重试：${result.cleanup_errors.join('；')}` : '资料及关联知识已清理', result.pending)
  }
}

async function retryCleanup() {
  const result = await execute(() => request<{ pending: boolean }[]>('/cleanup/retry', 'POST'))
  if (result) notify(result.some(item => item.pending) ? '仍有清理任务待自动重试，请检查 NAS 和向量服务' : '待清理数据已处理', result.some(item => item.pending))
}

async function viewCards(kind: 'sources' | 'wiki', id: string, title: string, version?: string, offset = 0, focusId = '') {
  const result = await execute(() => request<SectionCards>(
    `/${kind}/${id}/cards?offset=${offset}&limit=20${version ? `&version_id=${version}` : ''}`,
  ))
  if (result) {
    sectionCards.value = result
    cardFocus.value = focusId
    cardContext.value = { kind, id, title, version, offset }
    modal.value = 'cards'
  }
}

async function toggleSource(source: Source) {
  const reason = source.active ? window.prompt('请填写下线原因。原始文件不会删除：') : '人工恢复'
  if (reason === null) return
  await execute(() => request(`/sources/${source.id}/state`, 'PATCH', {
    active: !source.active, reason,
  }), source.active ? '资料已下线，关联 Wiki 需要重新核验' : '资料已恢复，关联 Wiki 仍需核验')
}

async function ask(searchOnly = primarySearchOnly.value, mode = queryMode.value) {
  if (busy.value || scopeBlocked.value || !query.value.trim()) return
  const questionText = query.value.trim()
  const anchor = searchOnly ? null : activeFollowup.value
  const body = {
    query: questionText, mode: mode === 'hybrid' && !setup.value?.routes.embedding ? 'keyword' : mode,
    historical: searchOnly && historical.value,
    category_id: chatCategory.value === 'all' ? null : chatCategory.value,
    source_ids: [...chatSourceIds.value],
    ...(searchOnly ? {} : { model_id: chatModel.value || null, conversation_id: conversationId.value, follow_up_to: anchor?.id }),
  }
  busy.value = true
  asking.value = true
  searchedOriginals.value = searchOnly
  submittedQuery.value = body.query
  submittedScope.value = body
  diagnosis.value = null
  submittedCategory.value = describeScope(chatCategory.value === 'all' ? '全部分类' : categoryName(chatCategory.value),
    body.source_ids.map(id => ({ title: sourceName(id) })))
  query.value = ''
  askError.value = ''
  askSteps.value = searchOnly
    ? [{ stage: 'search', label: '正在检索有效原文', detail: '按所选分类和检索方式查找来源' }]
    : [{ stage: 'start', label: '正在连接本地知识库', detail: '问题已提交，等待检索开始' }]
  notification.value = ''
  activeHistoryAnswerId.value = ''
  historySelectionError.value = ''
  answer.value = null
  evidenceResults.value = []
  drawerEvidence.value = []
  contextOpen.value = false
  searchWarnings.value = []
  wikiMatches.value = []
  try {
    if (searchOnly) {
      const result = await request<{ evidence: Evidence[]; warnings: string[]; wiki: { id: string; title: string }[]; diagnosis?: SearchDiagnosis }>('/search', 'POST', body)
      evidenceResults.value = result.evidence
      diagnosis.value = result.diagnosis || null
      searchWarnings.value = result.warnings
      wikiMatches.value = result.wiki
      askSteps.value.push({ stage: 'evidence', label: '原文检索完成', detail: `找到 ${result.evidence.length} 个片段` })
    } else {
      const result = await streamAsk<Answer>(body, event => askSteps.value.push(event))
      answer.value = result
      diagnosis.value = result.diagnosis || null
      activeHistoryAnswerId.value = result.id
      conversationAnswers.value = [...conversationAnswers.value.filter(item => item.id !== result.id), result]
      evidenceResults.value = result.evidence
      searchWarnings.value = (result.warnings || []).filter(warning =>
        result.answer_state !== 'verification_failed' || !warning.includes('结果未发布'))
      wikiMatches.value = result.wiki || []
      answers.value = [result, ...answers.value.filter(item => item.id !== result.id)].slice(0, 50)
    }
    resetFollowup()
    selectedEvidenceId.value = evidenceResults.value[0]?.chunk_id || ''
    drawerEvidence.value = evidenceResults.value
    contextOpen.value = window.innerWidth > 1150 && answer.value?.answer_state !== 'local_sensitive'
    await nextTick()
    const result = document.querySelector(searchOnly ? '.evidence-section, .search-empty' : '.chat-response > .answer-panel')
    result?.scrollIntoView({ block: 'start', behavior: 'smooth' })
  } catch (error) {
    askError.value = error instanceof Error ? error.message : '请求未完成，请稍后重试'
    if (!query.value.trim()) query.value = questionText
  } finally {
    asking.value = false
    busy.value = false
  }
}

function focusQuestion() {
  void nextTick(() => document.getElementById('chat-question')?.focus())
}

function onQuestionKeydown(event: KeyboardEvent) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    void ask()
  }
}

function cancelFeedback() {
  feedbackKind.value = null
  feedbackComment.value = ''
}

watch(() => answer.value?.id, cancelFeedback)

function beginFeedback(kind: Feedback['kind']) {
  if (kind === 'helpful') {
    void submitFeedback(kind)
    return
  }
  feedbackKind.value = kind
  void nextTick(() => document.getElementById('feedback-comment')?.focus())
}

async function submitFeedback(kind: Feedback['kind']) {
  const item = answer.value
  if (!item || busy.value) return
  const comment = kind === 'helpful' ? '' : feedbackComment.value.trim()
  const saved = await execute(() => request<Feedback>('/feedback', 'POST', { answer_id: item.id, kind, comment }), '反馈已记录')
  if (saved) {
    feedbacks.value = [{ ...saved, question: item.question }, ...feedbacks.value.filter(row => row.id !== saved.id)]
    if (kind !== 'helpful') cancelFeedback()
  }
}

function openEvaluationDraft(item: Answer) {
  const { category_id, source_ids } = answerScope(item)
  const feedback = feedbacks.value.find(row => row.answer_id === item.id && row.kind === 'incorrect')
  evaluationDraft.value = { query: item.question, category_id, source_ids, feedback_note: feedback?.comment }
  switchPage('evaluation')
}

function beginResearch(item: Answer) {
  const { category_id, source_ids } = answerScope(item)
  researchSeed.value = { title: item.question.slice(0, 180), category_id, source_ids, questions: [item.question] }
  switchPage('research')
}

function archiveNote(note: Wiki) {
  archiveSeed.value = note
  switchPage('archive')
}

function editWiki(wiki: Wiki) {
  if (wikiEditing.value && !leaveWikiEditor()) return
  wikiFromGraph.value = page.value === 'graph' || (page.value === 'wiki' && wikiFromGraph.value)
  wikiEditing.value = false
  editingWiki.value = wiki
  wikiText.value = wiki.content
  wikiEditTitle.value = wiki.title
  wikiDraftTags.value = (wiki.tags || []).join('、')
  wikiLinks.value = emptyWikiLinks()
  compilationEntries.value = []
  compilationError.value = ''
  modal.value = ''
  page.value = 'wiki'
  window.scrollTo(0, 0)
  void loadWikiLinks(wiki.id)
  void markWikiOpened(wiki.id)
}

function splitTags(value: string) {
  return value.split(/[,，、]/).map(tag => tag.trim()).filter(Boolean)
}

async function markWikiOpened(id: string) {
  try { wikiActivities.value[id] = await request<WikiActivity>(`/wiki/${id}/activity?opened=true`, 'PUT') }
  catch { /* Reading can continue if the history update fails. */ }
}

async function toggleWikiFavorite(id: string) {
  const favorite = !wikiActivities.value[id]?.favorite
  const activity = await execute(() => request<WikiActivity>(`/wiki/${id}/activity?favorite=${favorite}`, 'PUT'),
    favorite ? '已收藏笔记' : '已取消收藏')
  if (activity) wikiActivities.value[id] = activity
}

async function loadCompilations(event: Event, id: string) {
  if (!(event.currentTarget instanceof HTMLDetailsElement) || !event.currentTarget.open) return
  compilationLoading.value = true
  compilationError.value = ''
  try {
    const result = await request<WikiCompilation[]>(`/wiki/${id}/compilations`)
    if (editingWiki.value?.id === id) compilationEntries.value = result
  } catch (error) {
    if (editingWiki.value?.id === id) compilationError.value = error instanceof Error ? error.message : '无法读取编译记录'
  } finally { compilationLoading.value = false }
}

async function copyKnowledgeLink(parameters: Record<string, string>) {
  const link = new URL('/', window.location.origin)
  for (const [key, value] of Object.entries(parameters)) if (value) link.searchParams.set(key, value)
  try {
    await navigator.clipboard.writeText(link.href)
    notify('直达链接已复制')
  } catch {
    window.history.replaceState(null, '', link)
    notify('剪贴板暂不可用。可从地址栏复制直达链接。', true)
  }
}

function followKnowledgeLink() {
  const params = new URLSearchParams(window.location.search)
  const wiki = params.get('wiki')
  const source = params.get('source')
  const evaluation = params.get('evaluation')
  if (wiki && /^[\w-]+$/.test(wiki)) void openWikiById(wiki)
  else if (source && /^[\w-]+$/.test(source)) {
    void viewSource(source, params.get('version') || undefined, params.get('chunk') || undefined)
  } else if (evaluation && /^[\w-]+$/.test(evaluation)) {
    evaluationDeepLink.value = evaluation
    switchPage('evaluation')
  } else if (params.has('costs')) switchPage('costs')
  else if (params.has('research')) switchPage('research')
  else if (params.has('archive')) switchPage('archive')
}

function leaveWikiEditor() {
  if (editingWiki.value && (wikiEditTitle.value !== editingWiki.value.title || wikiText.value !== editingWiki.value.content
    || wikiDraftTags.value !== (editingWiki.value.tags || []).join('、'))
    && !window.confirm('放弃本次未保存的修改？')) return false
  wikiEditing.value = false
  wikiEditTitle.value = editingWiki.value?.title || ''
  wikiText.value = editingWiki.value?.content || ''
  wikiDraftTags.value = (editingWiki.value?.tags || []).join('、')
  return true
}

function closeWiki() {
  if (!leaveWikiEditor()) return
  editingWiki.value = null
  if (wikiFromGraph.value) {
    wikiFromGraph.value = false
    switchPage('graph')
    return
  }
  void refreshWikis()
}

function openWikiCreate() {
  wikiTitle.value = ''
  wikiNewTags.value = ''
  wikiCreateText.value = ''
  const category = enabledCategories.value.find(item => item.id === wikiCategory.value)
  wikiCreateCategory.value = category?.id || ''
  wikiSourceIds.value = []
  wikiGenerate.value = false
  modal.value = 'wiki-create'
}

async function createWiki() {
  const result = await execute(() => request<{ wiki_id: string; job_id: string | null }>('/wiki', 'POST', {
    title: wikiTitle.value.trim(), content: wikiCreateText.value, generate: wikiGenerate.value,
    source_ids: wikiSourceIds.value, category_id: wikiCreateCategory.value || null,
    tags: splitTags(wikiNewTags.value),
  }), wikiGenerate.value ? '整理任务已排队，可在处理进度查看。' : '主题已创建')
  if (!result) return
  modal.value = ''
  wikiCategory.value = wikiCreateCategory.value || 'all'
  wikiQuery.value = ''
  await refreshWikis()
}

async function restoreWiki(wiki: Wiki) {
  const result = await execute(() => request(`/wiki/${wiki.id}/restore`, 'POST', { revision: wiki.revision }), '已恢复为草稿')
  if (result) {
    trash.value = trash.value.filter(item => item.id !== wiki.id)
    await refreshWikis()
  }
}

async function loadWikiLinks(id: string) {
  try {
    const links = await request<typeof wikiLinks.value>(`/wiki/${id}/links`)
    if (editingWiki.value?.id === id) wikiLinks.value = links
  } catch {
    if (editingWiki.value?.id === id) wikiLinks.value = emptyWikiLinks()
  }
}

async function openWikiById(id: string) {
  const wiki = wikis.value.find(item => item.id === id)
  if (wiki) editWiki(wiki)
  else {
    const result = await execute(() => request<Wiki>(`/wiki/${id}`))
    if (result) editWiki(result)
  }
}

function onWikiCitationClick(event: MouseEvent) {
  const target = event.target instanceof Element ? event.target.closest<HTMLButtonElement>('[data-citation]') : null
  const item = editingWiki.value?.evidence[Number(target?.dataset.citation) - 1]
  if (item) void viewSource(item.source_id, item.version_id, item.chunk_id)
  const link = event.target instanceof Element ? event.target.closest<HTMLButtonElement>('[data-wiki-link]') : null
  if (link?.dataset.wikiLink) {
    const title = link.dataset.wikiLink.toLocaleLowerCase()
    const targetWiki = wikis.value.find(page => page.category_id === editingWiki.value?.category_id && page.title.toLocaleLowerCase() === title)
    if (targetWiki) editWiki(targetWiki)
    else notify('该笔记链接尚未找到目标；可在右侧链接列表检查或创建同名主题', true)
  }
}

async function saveWiki(publish = false) {
  if (!editingWiki.value) return
  const result = await execute(() => request<Wiki>(`/wiki/${editingWiki.value!.id}`, 'PATCH', {
    content: wikiText.value, title: wikiEditTitle.value, revision: editingWiki.value!.revision, publish,
    tags: splitTags(wikiDraftTags.value),
  }), publish ? '已核验来源并发布' : '人工修订已保存')
  if (result) {
    editingWiki.value = result
    wikiText.value = result.content
    wikiEditTitle.value = result.title
    wikiDraftTags.value = (result.tags || []).join('、')
    wikiEditing.value = false
    wikis.value = wikis.value.map(item => item.id === result.id ? result : item)
    void loadWikiLinks(result.id)
  }
}

async function applySuggestion(position: number) {
  if (!editingWiki.value || !leaveWikiEditor()) return
  const result = await execute(() => request<Wiki>(
    `/wiki/${editingWiki.value!.id}/suggestions/${position}/apply`, 'POST',
    { revision: editingWiki.value!.revision },
  ), '已应用为新草稿，请审核后发布')
  if (result) {
    editingWiki.value = result
    wikiText.value = result.content
    wikis.value = wikis.value.map(item => item.id === result.id ? result : item)
  }
}

function openConnection(connection?: Connection) {
  editingConnection.value = connection || null
  Object.assign(connectionForm, {
    name: connection?.name || '',
    protocol: connection?.protocol || 'openai',
    base_url: connection?.base_url || '',
    api_key: '',
    allow_fallback: connection?.allow_fallback ?? false,
  })
  modal.value = 'connection'
}

async function saveConnection() {
  const connection = editingConnection.value
  const name = connectionForm.name.trim()
  const baseUrl = connectionForm.base_url.trim()
  const apiKey = connectionForm.api_key.trim()
  const { protocol, allow_fallback } = connectionForm
  if (connection) {
    const changes: ConnectionChanges = {}
    if (name !== connection.name) changes.name = name
    if (baseUrl !== connection.base_url) changes.base_url = baseUrl
    if (protocol !== connection.protocol) changes.protocol = protocol
    if (allow_fallback !== connection.allow_fallback) changes.allow_fallback = allow_fallback
    if (apiKey) changes.api_key = apiKey
    if (!Object.keys(changes).length || await updateConnection(connection, changes)) closeModal()
    return
  }
  const result = await execute(async () => {
    const created = await request<Connection>('/connections', 'POST', {
      name, protocol, allow_fallback, base_url: baseUrl, api_key: apiKey,
    })
    connections.value = [...connections.value, created]
    return created
  }, '平台连接已保存')
  if (result) {
    closeModal()
    await refreshModelConfiguration().catch(() => {})
  }
}

async function createModel() {
  try {
    const parameters = JSON.parse(modelForm.parameters)
    const result = await execute(async () => {
      const model = await request<Model>('/models', 'POST', {
        ...modelForm, name: modelForm.name.trim(), parameters,
      })
      models.value = [...models.value, model]
      return model
    }, '模型已添加，请测试实际能力')
    if (result) modal.value = ''
  } catch { notify('模型参数必须是合法 JSON 对象', true) }
}

async function saveRoute(purpose: string) {
  const result = await execute(() => request<Route>(`/routes/${purpose}`, 'PUT', {
    model_id: routeChoices[purpose], fallback_ids: fallbackChoices[purpose] || [],
    expected_revision: routeDraftVersions[purpose],
  }), '任务模型已保存；新请求生效，已开始的任务保持原配置')
  if (result) {
    routes.value = [...routes.value.filter(item => item.purpose !== purpose), result]
    if (setup.value) setup.value = {
      ...setup.value, routes: { ...setup.value.routes, [purpose]: result.model_id },
      configuration_revision: result.configuration_revision ?? setup.value.configuration_revision,
    }
    routeDraftVersions[purpose] = result.configuration_revision ?? 0
    routeBaselines[purpose] = routeSignature(result.model_id, result.fallback_ids)
  }
}

type ConnectionChanges = Partial<Pick<Connection, 'name' | 'base_url' | 'protocol' | 'allow_fallback' | 'enabled'>>
  & { api_key?: string }

async function updateConnection(connection: Connection, changes: ConnectionChanges) {
  const result = await execute(() => request<Connection>(`/connections/${connection.id}`, 'PATCH', changes), '平台设置已更新')
  if (result) {
    connections.value = connections.value.map(item => item.id === connection.id ? result : item)
    await refreshModelConfiguration().catch(() => {})
  }
  return result
}

async function testModel(modelId: string) {
  const result = await execute(() => request<{ result?: string; dimensions?: number }>(
    `/models/${modelId}/test`, 'POST',
  ))
  if (result) {
    notify(result.result || `测试通过${result.dimensions ? `，维度 ${result.dimensions}` : ''}`)
  }
}

function openModelForm(connectionId: string) {
  Object.assign(modelForm, { connection_id: connectionId, name: '', capabilities: ['chat'], parameters: '{}' })
  remoteModels.value = []
  modal.value = 'model'
}

async function remoteModelList(connection: Connection) {
  openModelForm(connection.id)
  remoteModels.value = null
  const result = await execute(() => readList<string>(request, `/connections/${connection.id}/remote-models`))
  remoteModels.value = result || []
}

function togglePresetForm() {
  addingPlatform.value = !addingPlatform.value
  if (!addingPlatform.value) presetForm.api_key = ''
}

async function refreshModelConfiguration() {
  const [latestSetup, latestConnections, latestModels, latestRoutes] = await Promise.all([
    request<Setup>('/setup'), request<Connection[]>('/connections'), request<Model[]>('/models'), request<Route[]>('/routes'),
  ])
  setup.value = latestSetup
  connections.value = latestConnections
  models.value = latestModels
  modelCatalogLoaded.value = true
  routes.value = latestRoutes
  if (!showExistingModels.value) automatic.value = Object.keys(latestSetup.routes).length > 0 && latestSetup.automatic
  resetRouteDrafts(true)
}

async function reloadModelConfiguration() {
  try {
    await refreshModelConfiguration()
    resetRouteDrafts()
    notify('已载入当前 AI 配置')
  } catch (error) {
    notify(error instanceof Error ? error.message : '暂时无法读取 AI 配置', true)
  }
}

async function saveSimple() {
  const result = await execute(() => request<{ scheduled: number }>('/setup/simple', 'POST', {
    chat_model_id: simpleChat.value || null, embedding_model_id: simpleEmbedding.value || null,
    automatic: automatic.value, expected_revision: setup.value?.configuration_revision,
  }))
  await refreshModelConfiguration().catch(() => {})
  if (result) {
    notify(result.scheduled ? `已保存 AI 设置，并排队处理 ${result.scheduled} 项任务。` : '已保存 AI 设置。')
    simpleChat.value = ''
    simpleEmbedding.value = ''
    showExistingModels.value = false
  }
}

async function savePreset() {
  const preset = chosenPreset.value
  if (!preset || !presetForm.name.trim() || !presetForm.api_key.trim()) return
  const result = await execute(() => request<{ scheduled: number }>('/setup/preset', 'POST', {
    provider: preset.id,
    chat_model: preset.chat_model,
    api_key: presetForm.api_key.trim(),
    name: presetForm.name.trim(),
    quick: true, automatic: false, verify: true,
    expected_revision: setup.value?.configuration_revision,
  }))
  await refreshModelConfiguration().catch(() => {})
  if (result) {
    Object.assign(presetForm, { provider: '', api_key: '', name: '' })
    simpleChat.value = ''
    simpleEmbedding.value = ''
    automatic.value = setup.value?.automatic ?? false
    addingPlatform.value = false
    notify('模型已验证并设为默认问答模型')
  }
}

async function deleteWiki(wiki: Wiki) {
  if (!window.confirm('移入回收站？不会删除原始资料，可恢复。')) return
  const result = await execute(() => request<Wiki>(`/wiki/${wiki.id}?revision=${wiki.revision}`, 'DELETE'), '主题已移入回收站')
  if (result) {
    modal.value = ''
    editingWiki.value = null
    wikis.value = wikis.value.filter(item => item.id !== wiki.id)
    trash.value = [result, ...trash.value.filter(item => item.id !== wiki.id)]
  }
}

function openCategoryModal(category?: Category) {
  if (category) {
    editingCategory.value = category
    Object.assign(categoryForm, {
      name: category.name,
      description: category.description,
      color: category.color,
      enabled: category.enabled,
      rules: category.rules,
      directories: [...category.directories],
      revision: category.revision,
    })
    categoryDirectoriesText.value = category.directories.join('\n')
  } else {
    editingCategory.value = null
    Object.assign(categoryForm, {
      name: '', description: '', color: '#4f6ef7', enabled: true, rules: '', directories: [],
    })
    categoryDirectoriesText.value = ''
  }
  modal.value = 'category'
}

async function createCategory() {
  if (!categoryForm.name.trim()) { notify('请填写分类名称', true); return }
  const payload = {
    ...categoryForm,
    directories: categoryDirectoriesText.value.split('\n').map(s => s.trim()).filter(Boolean),
  }
  const result = await execute(() => request<Category>('/categories', 'POST', payload), '分类已创建')
  if (result) { modal.value = '' }
}

async function updateCategory() {
  if (!editingCategory.value || !categoryForm.name.trim()) { notify('请填写分类名称', true); return }
  const payload = {
    ...categoryForm,
    directories: categoryDirectoriesText.value.split('\n').map(s => s.trim()).filter(Boolean),
  }
  const result = await execute(() => request(`/categories/${editingCategory.value!.id}`, 'PUT', payload), '分类已更新')
  if (result) modal.value = ''
}

async function deleteCategory(category: Category) {
  if (category.sources > 0 || category.wiki > 0) {
    notify('该分类下还有资料或 Wiki，无法删除', true)
    return
  }
  if (!window.confirm(`确定删除分类"${category.name}"？`)) return
  await execute(() => request(`/categories/${category.id}`, 'DELETE'), '分类已删除')
}

async function toggleCategory(category: Category) {
  await execute(() => request<Category>(`/categories/${category.id}`, 'PUT', {
    ...category, enabled: !category.enabled,
  }), category.enabled ? '分类已停用' : '分类已启用')
}

function openMoveModal() {
  if (!selectedSources.value.length) { notify('请先选择要迁移的资料', true); return }
  moveCategoryTarget.value = ''
  modal.value = 'move-category'
}

async function moveSources() {
  if (!enabledCategories.value.some(item => item.id === moveCategoryTarget.value)) {
    notify('请选择已启用的目标分类', true)
    return
  }
  const result = await execute(() => request('/categories/move', 'POST', {
    category_id: moveCategoryTarget.value,
    source_ids: selectedSources.value,
  }), `已将 ${selectedSources.value.length} 份资料迁移到目标分类`)
  if (result) {
    modal.value = ''
    selectedSources.value = []
  }
}

async function openGraphNode(id: string, kind: string) {
  if (kind === 'source') await viewSource(id)
  else if (kind === 'section') {
    const node = graph.value.nodes.find(n => n.id === id)
    if (node?.source_id) await viewCards('sources', node.source_id, sourceName(node.source_id), node.version_id, Math.floor((node.position || 0) / 20) * 20, id)
  }
  else if (kind === 'wiki') await openWikiById(id)
  else if (kind === 'version') {
    const node = graph.value.nodes.find(item => item.id === id)
    if (node?.source_id) await viewSource(node.source_id, node.version_id)
  }
}

let timer: ReturnType<typeof setInterval>
// 模块加载完立即发起第一次数据请求，不等 DOM 挂载
load()
onMounted(() => {
  document.documentElement.dataset.theme = theme.value
  timer = setInterval(load, 5000)
  window.addEventListener('keydown', onSearchShortcut)
  followKnowledgeLink()
})
onUnmounted(() => { clearInterval(timer); clearTimeout(filterTimer); window.removeEventListener('keydown', onSearchShortcut) })
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <a class="brand" href="#" @click.prevent="switchPage('chat')">
        <span class="brand-mark"><BookOpen :size="22" /></span>
        <span>知序</span>
      </a>
      <nav aria-label="主导航">
        <button v-for="item in navigation" :key="item.id" :aria-label="item.title" :aria-current="currentSection?.id === item.id ? 'page' : undefined"
          :class="['nav-item', { active: currentSection?.id === item.id }]"
          @click="item.id === 'sources' ? openSources() : switchPage(item.id)">
          <component :is="item.icon" :size="19" /><span>{{ item.title }}</span>
          <span v-if="item.id === 'wiki' && pendingReviewCount" class="nav-count inbox-nav-count" :aria-label="`${pendingReviewCount} 项待核查`">{{ pendingReviewCount }}</span>
        </button>
      </nav>
      <div class="sidebar-bottom">
        <button class="storage-status" @click="openSources('nas')">
          <span :class="['status-dot', { offline: coreAvailability === 'unavailable' || overview?.nas.mounted === false }]" />
          {{ overview && coreAvailability !== 'unavailable' ? (overview.nas.mounted ? 'NAS 已连接' : 'NAS 未连接') : '查看网络存储' }}
          <Server :size="15" />
        </button>
      </div>
    </aside>

    <main :class="{ 'workspace-with-context': page === 'chat' && contextOpen && drawerEvidence.length }">
      <header class="topbar">
        <div class="breadcrumb">知序 <ChevronRight :size="13" /> {{ currentPage.title }}</div>
        <div class="topbar-actions"><button type="button" class="button secondary small global-search-trigger" aria-label="全局搜索" aria-keyshortcuts="Meta+K Control+K" :disabled="busy" @click="openGlobalSearch"><Search :size="16" /><span>全局搜索</span></button><span class="local-badge"><span :class="['status-dot', { offline: coreAvailability === 'unavailable' }]" /> {{ coreAvailability === 'unavailable' ? '服务暂不可用' : '本地运行' }}</span><button class="icon-button" :title="theme === 'light' ? '切换深色主题' : '切换浅色主题'" :aria-label="theme === 'light' ? '切换深色主题' : '切换浅色主题'" @click="toggleTheme"><Moon v-if="theme === 'light'" :size="17" /><Sun v-else :size="17" /></button><button class="icon-button" title="刷新数据" aria-label="刷新数据" :disabled="busy" @click="refreshPage"><RefreshCw :size="17" :class="{ spinning: refreshing || (page === 'reviews' && inboxLoading) }" /></button></div>
      </header>
      <div :class="['page-content', { 'graph-page': page === 'graph', 'chat-page': page === 'chat' }]">
        <div v-if="page !== 'chat'" class="page-heading">
          <div><h1>{{ currentPage.title }}</h1><p>{{ currentPage.description }}</p></div>
          <div class="heading-actions">
            <button v-if="currentSection?.id === 'sources'" class="button primary" :disabled="busy" @click="openImport"><Plus :size="17" /> 添加资料</button>
            <button v-if="page === 'wiki' && !editingWiki" class="button primary" @click="openWikiCreate"><Plus :size="16" /> 创建主题</button>
            <button v-if="page === 'models'" class="button secondary" @click="advancedModels = !advancedModels">{{ advancedModels ? '收起高级设置' : '高级设置' }}</button>
          </div>
        </div>
        <nav v-if="currentSection?.id === 'sources'" class="source-tabs" aria-label="资料管理入口">
          <button v-for="tab in sourceTabs" :key="tab.id" :class="['source-tab', { active: sourceTab === tab.id }]"
            :aria-current="sourceTab === tab.id ? 'page' : undefined" @click="openSources(tab.id)">{{ tab.title }}</button>
        </nav>
        <nav v-if="currentSection?.id === 'wiki'" class="source-tabs" aria-label="知识整理入口">
          <button v-for="destination in currentSection.pages" :key="destination" :class="['source-tab', { active: page === destination }]"
            :aria-current="page === destination ? 'page' : undefined" :aria-label="pages[destination].title" @click="destination === 'reviews' ? openReviews() : switchPage(destination)">
            {{ pages[destination].title }}<span v-if="destination === 'reviews' && pendingReviewCount" class="tab-count">{{ pendingReviewCount }}</span>
          </button>
        </nav>
        <nav v-if="currentSection?.id === 'models'" class="source-tabs" aria-label="设置入口">
          <button v-for="destination in currentSection.pages" :key="destination" :class="['source-tab', { active: page === destination }]"
            :aria-current="page === destination ? 'page' : undefined" @click="switchPage(destination)">{{ pages[destination].title }}</button>
        </nav>
        <section v-if="loadFinished && serviceIssue" class="notification error service-status">
          <div role="status">
            <strong>{{ serviceIssue }}</strong>
            <p v-if="coreAvailability === 'unavailable'">请检查本地知识库服务，然后重试。</p>
            <p v-else-if="sourceLoadError">暂时无法刷新资料目录，请重试加载。</p>
            <p v-else>部分内容加载失败，可以继续查看已加载的内容。</p>
          </div>
          <button class="button secondary small" type="button" :disabled="refreshing || busy" @click="load">
            <RefreshCw :size="14" :class="{ spinning: refreshing }" /> 重试加载
          </button>
        </section>
        <div v-if="notification" :class="['notification', { error: notificationError }]" role="status"><span>{{ notification }}</span><button class="icon-button" aria-label="关闭通知" @click="notification = ''"><X :size="16" /></button></div>
        <div v-if="busy && page !== 'chat'" class="operation-indicator"><LoaderCircle class="spinning" :size="15" /> 正在处理，请稍候</div>
        <section v-if="processingReceipt && ['sources', 'graph'].includes(page)" class="panel repair-receipt" aria-label="补齐处理结果">
          <div class="panel-heading"><h3>补齐处理结果</h3><button class="text-button" @click="processingReceipt = null">收起结果</button></div>
          <p role="status">{{ processingReceipt.message }}</p>
          <p v-for="item in processingReceipt.blocked" :key="item.title + item.reason" class="warning-text">{{ item.title }}：{{ item.reason }} <button class="text-button" @click="switchPage('models')">模型设置</button></p>
          <div v-for="task in processingReceipt.tasks.slice(0, 20)" :key="task.id" class="system-row"><strong>{{ task.title }}</strong><span>{{ kindNames[task.kind] }} · {{ statusNames[task.status] || task.status }}</span><small>{{ task.stage }}</small><p v-if="task.error" class="warning-text">{{ task.error }}</p></div>
          <p v-if="processingReceipt.tasks.length > 20" class="subtle-note">共 {{ processingReceipt.tasks.length }} 个关联任务，显示前 20 个。<button class="text-button" @click="openJobs()">查看全部任务</button></p>
          <p class="subtle-note">进度每 5 秒刷新。已在执行的任务和已上传的原件会继续使用。</p>
        </section>
        <template v-if="page === 'overview'">
          <section class="stats-grid"><article v-for="stat in stats" :key="stat.title" class="stat-card"><div><span>{{ stat.title }}</span><component :is="stat.icon" :size="19" /></div><strong>{{ stat.value.toLocaleString() }}</strong><small>{{ stat.note }}</small></article></section>
          <div class="dashboard-grid">
            <section class="panel"><div class="panel-heading"><h3>最近归档</h3><button class="text-button" @click="openSources()">全部资料 <ArrowRight :size="14" /></button></div><div v-if="!sources.length" class="empty-state"><FolderOpen :size="34" /><h4>开始建立你的知识库</h4><p>上传资料、放入 NAS 的 raw 目录，或添加公开网页链接。</p><button class="button secondary" @click="openImport">添加第一份资料</button></div><button v-for="source in sources.slice(0, 5)" :key="source.id" class="source-list-item" @click="viewSource(source.id)"><span class="file-icon"><FileText :size="19" /></span><div><strong>{{ source.title }}</strong><small>{{ source.kind === 'url' ? '网页快照' : 'NAS 文件' }} · {{ date(source.created_at) }}</small></div><span :class="['badge', source.active ? source.status : 'stale']">{{ source.active ? statusNames[source.status] : '已下线' }}</span></button></section>
            <section class="panel"><div class="panel-heading"><h3>系统状态</h3><ShieldCheck :size="17" /></div><div class="system-row"><span>NAS 存储</span><span :class="['badge', overview?.nas.mounted ? 'ready' : 'failed']">{{ overview?.nas.mounted ? '已连接' : '未连接' }}</span></div><div class="system-row"><span>问答模型</span><span>{{ routes.find(item => item.purpose === 'chat') ? '已配置' : '待配置' }}</span></div><div class="system-row"><span>按意思搜索</span><span>{{ routes.find(item => item.purpose === 'embedding') ? '已配置' : '关键词模式' }}</span></div><div class="system-row"><span>资料更新版本</span><span>{{ overview?.revision ?? 0 }}</span></div><div class="nas-address"><small>当前 NAS 资料位置</small><code>{{ overview?.nas.root || nasStatus?.root }}</code></div><button class="button secondary full-width" @click="switchPage('models')">打开 AI 设置 <ArrowRight :size="15" /></button></section>
          </div>
        </template>

        <template v-if="page === 'sources' && sourceTab === 'nas'">
          <section class="panel">
            <div class="panel-heading"><h3>网络存储（NAS）</h3><span :class="['badge', nasStatus?.mounted ? 'ready' : 'failed']">{{ nasStatus?.mounted ? '已连接' : '未挂载' }}</span></div>
            <div class="nas-address"><small>固定路径，不需要选择文件夹</small><code>{{ nasStatus?.root }}</code></div>
            <div class="toolbar">
              <button class="button secondary" :disabled="busy" @click="execute(() => request('/nas/check', 'POST'), 'NAS 读写与读回校验通过')">检查读写</button>
              <button class="button secondary" :disabled="busy" @click="execute(() => request('/nas/reconnect', 'POST'), '已请求系统重连；如需认证请在系统窗口完成')">重新连接 NAS</button>
              <button class="button secondary" :disabled="busy || !nasStatus?.mounted" @click="execute(() => request('/nas/initialize', 'POST'), '目录已初始化，现有内容保留')">初始化 / 检查目录</button>
              <button class="button secondary" :disabled="busy || !nasStatus?.initialized || !nasStatus?.mounted" @click="scanNAS">扫描文件变化</button>
            </div>
            <label class="inline-check"><input type="checkbox" :checked="nasStatus?.automatic" :disabled="busy || !nasStatus?.initialized" @change="execute(() => request('/nas/automatic', 'PATCH', { enabled: !nasStatus?.automatic }), '自动发现设置已更新')" /> 自动发现新增和已确认来源的修改（每 30 秒扫描）</label>
            <p class="subtle-note">首次扫描的历史资料只列清单。之后新增文件连续两次扫描内容一致才入库；配置了模型任务后会向所选平台发送内容。关闭自动发现不取消已创建任务。</p>
            <p class="subtle-note">最后扫描为 {{ nasStatus?.last_scan ? date(nasStatus.last_scan) : '尚未扫描' }}。登记的文件连续三次缺失会暂停默认检索，历史记录和快照仍可查证。</p>
            <p v-if="nasStatus?.error || nasStatus?.scan_error || nasStatus?.wiki_error" class="inline-warning">{{ nasStatus.error || nasStatus.scan_error || nasStatus.wiki_error }}</p>
            <div class="nas-directory-grid"><div v-for="item in nasStatus?.directories" :key="item.path" class="nas-address"><code>{{ item.path }}/</code><small>{{ item.purpose }}</small></div></div>
          </section>
          <section class="panel history-panel">
            <div class="panel-heading"><h3>待确认的存储文件</h3></div>
            <div class="toolbar">
              <select v-model="uploadCategory" aria-label="入库分类" style="max-width: 200px;"><option value="">选择入库分类...</option><option v-for="cat in enabledCategories" :key="cat.id" :value="cat.id">{{ cat.name }}</option></select>
              <button class="button primary" :disabled="!scanSelection.length || busy || !uploadCategory" @click="confirmScan()">确认所选资料入库</button><button class="button secondary" :disabled="!scanSelection.length || busy" @click="confirmScan(true)">忽略所选版本</button>
            </div>
            <div class="scan-list"><label v-for="item in scanEntries" :key="item.path" class="scan-item"><input v-model="scanSelection" type="checkbox" :value="item.path" :disabled="!['pending', 'ignored'].includes(item.status)" :aria-label="`选择发现资料 ${item.path}`" /><div><code>{{ item.path }}</code><small>{{ item.historical ? '历史资料，需人工确认' : '新增 / 修改资料' }} · {{ item.bytes }} 字节<span v-if="item.error"> · {{ item.error }}</span></small></div><span :class="['badge', item.status]">{{ statusNames[item.status] }}</span></label></div>
            <p v-if="!scanEntries.length" class="empty-state compact">尚无待确认的文件。可以先点击「查找新文件」。</p>
          </section>
        </template>

        <ExternalSources v-if="page === 'sources' && sourceTab === 'external'" :categories="categories"
          @open-source="viewSource" @open-jobs="openJobs()" />

        <template v-if="page === 'sources' && sourceTab === 'categories'">
          <p class="section-intro">用分类把工作、学习等资料分开。停用分类后，已有资料仍可从「全部分类」搜索。</p>
          <div class="toolbar">
            <div class="search-field"><Search :size="16" /><input v-model="categoryQuery" aria-label="搜索分类名称" placeholder="搜索分类名称..." /></div>
            <button class="button primary" @click="openCategoryModal()"><Plus :size="16" /> 新建分类</button>
          </div>
          <section class="panel">
            <div class="category-grid">
              <article v-for="cat in categories.filter(c => c.name.toLowerCase().includes(categoryQuery.trim().toLowerCase()))" :key="cat.id" class="category-card">
                <div class="category-card-header">
                  <span class="category-color-dot" :style="{ backgroundColor: cat.color }" />
                  <div class="category-card-title">
                    <h4>{{ cat.name }}</h4>
                    <span :class="['badge', cat.enabled ? 'ready' : 'stale']">{{ cat.enabled ? '已启用' : '已停用' }}</span>
                  </div>
                </div>
                <p v-if="cat.description" class="category-desc">{{ cat.description }}</p>
                <div class="category-stats">
                  <span>{{ cat.sources }} 份资料</span>
                  <span>{{ cat.wiki }} 篇主题笔记</span>
                </div>
                <div v-if="!isUnclassified(cat)" class="row-actions">
                  <button @click="openCategoryModal(cat)">编辑</button>
                  <button @click="toggleCategory(cat)">{{ cat.enabled ? '停用' : '启用' }}</button>
                  <button v-if="cat.id !== 'unclassified'" :disabled="cat.sources > 0 || cat.wiki > 0" @click="deleteCategory(cat)">删除</button>
                </div>
              </article>
            </div>
            <div v-if="!categories.length" class="empty-state"><BookOpen :size="32" /><h4>暂无分类</h4><p>创建分类后，可按主题组织资料和 Wiki。</p><button class="button secondary" @click="openCategoryModal()">创建第一个分类</button></div>
          </section>
        </template>

        <template v-if="page === 'sources' && sourceTab === 'files'">
          <div class="library-status-filters" aria-label="按处理状态筛选">
            <button v-for="state in sourceStates" :key="state.id" class="button secondary" :aria-pressed="sourceState === state.id"
              @click="sourceState = state.id"><span>{{ state.title }}</span><strong>{{ library?.counts[state.id] ?? '–' }}</strong></button>
          </div>
          <section v-if="pendingCleanup.length" class="panel inline-warning"><div class="system-row"><strong>{{ pendingCleanup.length }} 项删除后的清理正在重试</strong><button class="button secondary small" :disabled="busy" @click="retryCleanup">立即重试</button></div><p v-for="item in pendingCleanup" :key="item.source_id">来源 {{ item.source_id.slice(0, 8) }} · 已尝试 {{ item.attempts }} 次 · {{ item.errors.join('；') || '等待后台处理' }}</p></section>
          <div class="toolbar source-filters">
            <div class="search-field"><Search :size="16" /><input v-model="sourceQuery" aria-label="搜索资料名称" placeholder="搜索资料名称" /></div>
            <select v-model="sourceCategory" aria-label="筛选分类"><option value="all">全部分类</option><option v-for="cat in categories" :key="cat.id" :value="cat.id">{{ cat.name }}</option></select>
            
            <details v-if="sources.length" class="source-tools">
              <summary>资料工具</summary>
              <button class="button secondary small" :disabled="busy" @click="fillMissing()">补齐缺失处理</button>
            </details>
          </div>
          <div v-if="selectedSources.length" class="selection-bar">
            <strong>已选 {{ selectedSources.length }} 份资料</strong>
            <button class="button secondary small" :disabled="busy" @click="openMoveModal">移动分类</button>
            <button v-if="selectedSources.length >= 2 && setup?.routes.compare" class="button secondary small"
              :disabled="busy || !!comparisonHint" @click="compareSelected">比较资料</button>
            <small v-if="selectedSources.length >= 2 && !setup?.routes.compare">比较资料需要先<button class="text-button" @click="switchPage('models')">启用 AI</button>。</small>
            <small v-else-if="selectedSources.length >= 2 && comparisonHint">{{ comparisonHint }}</small>
            <button class="text-button" @click="selectedSources = []">取消选择</button>
          </div>
          <p v-if="libraryError && library?.items.length" class="inline-warning" role="status">
            暂时无法刷新资料列表。<button class="text-button" :disabled="libraryLoading" @click="refreshSourcePage">重新加载</button>
          </p>
          <section v-if="library?.items.length" class="panel source-library" aria-label="资料列表" :aria-busy="libraryLoading">
            <article v-for="source in library.items" :key="source.id" class="library-row">
              <div class="library-item">
                <input v-model="selectedSources" type="checkbox" :value="source.id" :aria-label="`选择 ${source.title}`" />
                <span class="file-icon"><component :is="source.kind === 'url' ? Link : FileText" :size="19" /></span>
                <div class="library-item-info">
                  <button class="document-title" @click="viewSource(source.id)">{{ source.title }}</button>
                  <small><span class="category-color-dot small" :style="{ backgroundColor: categoryColorOf(source.category_id) }" />{{ categoryName(source.category_id) }} · {{ source.kind === 'url' ? '网页' : '文件' }} · 更新于 {{ date(source.updated_at) }}</small>
                  <small v-if="source.remote_missing" class="warning-text">已暂停默认检索，历史快照仍可查看。<button class="text-button" @click="openSources('external')">查看同步记录</button></small>
                  <small v-if="source.nas_missing" class="warning-text">已暂停默认检索，仍可查看原文快照。<button class="text-button" @click="openSources('nas')">查看 NAS 状态</button></small>
                  <small v-if="source.latest_status === 'failed'" class="warning-text">最新版本处理失败，可查看详情或在处理进度重试。</small>
                </div>
                <div class="library-state">
                  <span :class="['badge', source.active && !source.nas_missing && !source.remote_missing ? source.status : 'stale']">{{ !source.active ? '已停用' : source.remote_missing ? '外部源缺失' : source.nas_missing ? '原件缺失' : statusNames[source.status] || source.status }}</span>
                  <button class="text-button library-preview" :aria-label="`预览 ${source.title}`" @click="viewSource(source.id)"><Eye :size="14" /> 预览</button>
                  <button v-if="['attention', 'processing'].includes(source.catalog_state)" class="text-button" @click="openJobs(source.id)">看进度</button>
                </div>
              </div>
              <details class="library-details" :open="expandedSource === source.id" @toggle="toggleLibraryDetails($event, source.id)">
                <summary>详情与操作</summary>
                <div class="library-detail-content">
                  <p v-if="expandedError && expandedSource === source.id" role="alert">{{ expandedError }} <button class="text-button" @click="loadSourceDetails(source.id)">重试</button></p>
                  <template v-else-if="expandedDetails && expandedSource === source.id">
                    <p>共 {{ expandedDetails.versions.length }} 个版本 · 当前版本 {{ expandedDetails.chunks }} 段原文</p>
                    <p v-if="expandedDetails.processing">
                      按意思搜索 {{ statusNames[expandedDetails.processing.embedding] || '待处理' }}
                      · 章节笔记 {{ statusNames[expandedDetails.processing.wiki] || '待处理' }}
                      <span v-if="expandedDetails.processing.sections">（{{ expandedDetails.processing.sections.cards }} 张，覆盖 {{ expandedDetails.processing.sections.processed_chunks }}/{{ expandedDetails.processing.sections.total_chunks }} 段）</span>
                    </p>
                    <p v-for="error in expandedDetails.processing?.errors" :key="error.purpose" class="warning-text">{{ error.message }}</p>
                    <div v-for="version in expandedDetails.versions" :key="version.id" class="system-row">
                      <button class="text-button" @click="viewSource(source.id, version.id)">查看 v{{ version.number }}</button>
                      <span>{{ statusNames[version.status] || version.status }}{{ version.id === source.current_version_id ? ' · 当前版本' : '' }}</span>
                      <small>{{ date(version.created_at) }}</small><small v-if="version.error">{{ version.error }}</small>
                    </div>
                  </template>
                  <p v-else-if="expandedSource === source.id" role="status">正在加载版本与处理记录…</p>
                  <div class="row-actions">
                    <button :disabled="busy || !source.current_version_id" @click="viewCards('sources', source.id, source.title)">章节知识</button>
                    <button :disabled="busy" @click="openJobs(source.id)">查看处理进度</button>
                    <button :disabled="busy || !source.active" @click="fillMissing(source.id)">补齐处理</button>
                    <button :disabled="busy" @click="chooseUploadVersion(source.id)">上传新版</button>
                    <button :disabled="busy" @click="toggleSource(source)">{{ source.active ? '暂停用于搜索' : '恢复用于搜索' }}</button>
                    <button class="danger-action" :disabled="busy" :aria-label="`删除 ${source.title}`" @click="deleteSource(source)"><Trash2 :size="14" /> 删除</button>
                  </div>
                </div>
              </details>
            </article>
          </section>
          <div v-if="library?.total" class="library-pager">
            <span role="status">共 {{ library.total }} 份 · 第 {{ library.page }} / {{ Math.ceil(library.total / library.page_size) }} 页</span>
            <label>每页<select v-model.number="libraryPageSize" aria-label="每页资料条数"><option :value="10">10</option><option :value="20">20</option><option :value="50">50</option></select></label>
            <button class="button secondary small" :disabled="libraryLoading || library.page <= 1" @click="turnLibraryPage(library.page - 1)">上一页</button>
            <button class="button secondary small" :disabled="libraryLoading || library.page * library.page_size >= library.total" @click="turnLibraryPage(library.page + 1)">下一页</button>
          </div>
          <section v-if="!library?.items.length" class="panel empty-state">
            <FileText :size="32" />
            <h3>{{ libraryLoading ? '正在读取资料' : libraryError ? '暂时无法读取资料' : sources.length ? '没有符合条件的资料' : '还没有资料' }}</h3>
            <p v-if="loadFinished && !sourceLoadError && !sources.length">上传一份常用文档或添加公开网页，处理完成后即可搜索。</p>
            <button v-if="libraryError" class="button secondary" @click="refreshSourcePage">重新加载</button>
            <button v-else-if="sources.length" class="button secondary" @click="sourceQuery = ''; sourceCategory = 'all'; sourceState = 'all'">清除筛选</button>
          </section>
        </template>

        <template v-if="page === 'chat'">
          <div class="chat-layout">
          <header class="chat-header">
            <h1>知识问答</h1>
            <div class="chat-header-actions">
              <button v-if="drawerEvidence.length && !contextOpen" class="button secondary small chat-header-evidence" @click="contextOpen = true"><PanelRightOpen :size="14" /> 查看证据</button>
              <button v-if="submittedQuery || previousConversationAnswers.length" class="button secondary small" :disabled="busy" @click="startConversation"><Plus :size="14" /> 新对话</button>
            </div>
          </header>
          <ChatHistory class="chat-page-history" :items="answers" :state="answerHistoryState"
            :active-id="activeHistoryAnswerId" :selection-error="historySelectionError" :disabled="busy"
            @select="openHistoryAnswer" @retry="retryAnswerHistory" />
          <div class="chat-workspace">
          <div v-if="!submittedQuery && !asking && !previousConversationAnswers.length && (!sourceLoadError || sources.length)" class="chat-welcome">
            <span class="chat-welcome-icon"><MessageSquare :size="25" /></span>
            <template v-if="!loadFinished">
              <h2>正在打开知识库</h2>
            </template>
            <template v-else-if="!readySources.length">
              <h2>{{ hasProcessingSources ? '资料正在准备中' : sources.length ? '目前没有可搜索的资料' : '先添加一份资料' }}</h2>
              <p>{{ hasProcessingSources ? '资料显示「可以搜索」后，就能在这里查找原文。' : sources.length ? '可以在资料管理查看状态，或添加一份新资料。' : '上传文档或添加网页，知序会保存原文。处理完成后，就能从这里搜索资料。' }}</p>
              <div class="chat-suggestions">
                <button v-if="hasProcessingSources" class="button secondary" @click="openJobs()">查看处理进度 <ArrowRight :size="15" /></button>
                <button v-else class="button primary" @click="openImport"><Plus :size="16" /> 添加资料</button>
                <button v-if="sources.length" class="button secondary" @click="openSources()">查看资料列表</button>
                <button v-if="historicalSources.length" class="button secondary" @click="historical = true; focusQuestion()">查历史原文</button>
              </div>
            </template>
            <template v-else>
              <h2>{{ chatConfigured ? '想从资料里了解什么？' : '想查找哪段原文？' }}</h2>
              <p>{{ chatConfigured ? '用平常说话的方式提问。点击回答里的编号，就能核对原文。' : '输入资料里的关键词，比如设备名、条款或日期，即可查看匹配的原文。' }}</p>
              <div v-if="chatConfigured" class="chat-suggestions">
                <button @click="query = `请总结《${readySources[0].title}》的主要内容。`; focusQuestion()">试试总结一份资料 <ArrowRight :size="14" /></button>
              </div>
              <button v-else-if="setup" class="text-button" @click="switchPage('models')">想让 AI 总结资料？去启用 AI <ArrowRight :size="14" /></button>
            </template>
          </div>
          <div v-for="turn in previousConversationAnswers" :id="`turn-${turn.id}`" :key="turn.id" class="chat-previous-turn" tabindex="-1"><div class="chat-user-turn"><div class="chat-user-bubble">{{ turn.question }}</div><small>检索范围 · {{ describeScope(turn.category_name || '全部分类', turn.selected_sources) }}</small></div><section class="panel answer-panel"><div class="panel-heading"><h3>{{ turn.answer_state === 'local_sensitive' ? '本地原文查证' : isAnswerReadable(turn) ? '回答' : '原文证据已保留' }}</h3><span :class="['badge', isAnswerReadable(turn) ? 'ready' : 'stale']">{{ turn.answer_state === 'local_sensitive' ? '仅本地检索' : isAnswerReadable(turn) ? '已核验' : '仅显示原文' }}</span></div><AnswerSourceUpdates :answer="turn" @original="viewSource" @reask="reaskAnswer(turn)" /><div v-if="isAnswerReadable(turn)" class="markdown-content" @click="onTurnCitationClick($event, turn)" v-html="render(turn.content)" /><p v-else class="answer-fallback">{{ isLegacyAnswer(turn) ? '这条历史模型回答没有当前版本的证据核验记录，请查看本轮原文证据后重新提问。' : turn.content }}</p><button v-if="turn.answer_state === 'verified' && chatConfigured" class="text-button chat-turn-evidence" @click="beginFollowup(turn)">追问此回答</button><button v-if="turn.evidence.length" class="text-button chat-turn-evidence" @click="showTurnEvidence(turn)">查看本轮 {{ turn.evidence.length }} 条原文证据 <ArrowRight :size="14" /></button></section></div>
          <div v-if="submittedQuery" :id="answer ? `turn-${answer.id}` : undefined" class="chat-user-turn" tabindex="-1"><div class="chat-user-bubble">{{ submittedQuery }}</div><small>检索范围 · {{ submittedCategory }}<template v-if="answer?.follow_up_to"> · 追问</template></small></div>
          <div class="chat-response">
          <details v-if="askSteps.length && !searchedOriginals" class="ask-trace" :open="asking"><summary><span class="chat-assistant-icon"><MessageSquare :size="16" /></span><span class="ask-trace-title">{{ asking ? askSteps[askSteps.length - 1].label : '查看检索与核验过程' }}<small>{{ asking ? '正在处理 · 可收起' : `${askSteps.length} 个步骤 · 可展开` }}</small></span><LoaderCircle v-if="asking" :size="16" class="spinning" /><ChevronRight v-else :size="16" /></summary><ol aria-live="polite"><li v-for="(step, index) in askSteps" :key="`${step.stage}-${index}`"><span :class="['ask-trace-marker', { current: asking && index === askSteps.length - 1 }]">{{ index + 1 }}</span><div><strong>{{ step.label }}</strong><p>{{ step.detail }}</p></div></li></ol><p class="ask-trace-note">这里展示真实的检索、生成与证据核验步骤，不展示模型内部推理文本。</p></details>
          <section v-if="askError" class="ask-error" role="alert"><span class="chat-assistant-icon"><MessageSquare :size="16" /></span><div><h3>{{ searchedOriginals ? '这次没有完成搜索' : '这次没有完成回答' }}</h3><p>{{ askErrorHint }}</p><div class="ask-actions"><button class="button primary small" :disabled="busy" @click="ask(searchedOriginals)">{{ searchedOriginals ? '重新搜索' : '重新提问' }}</button><button v-if="!searchedOriginals || queryMode !== 'keyword'" class="button secondary small" :disabled="busy" @click="ask(true, 'keyword')">用关键词查原文</button></div><details><summary>查看错误详情</summary><p>{{ askError }}</p></details></div></section>
          <p v-if="asking && searchedOriginals" class="subtle-note" role="status">正在查找原文…</p>
          <section v-if="submittedQuery && searchedOriginals && !asking && !askError && !evidenceResults.length" class="panel empty-state search-empty">
            <Search :size="28" /><h3>没有找到匹配的原文</h3>
            <SearchRecovery :diagnosis="diagnosis" :narrowed="recoveryNarrowed" :can-use-keywords="recoveryKeywords" :evidence-count="0"
              @edit="recoverSearch('edit')" @keywords="recoverSearch('keywords')" @broaden="recoverSearch('broaden')"
              @sources="openSources()" @jobs="openJobs($event)" />
          </section>
          <div v-for="warning in searchWarnings" :key="warning" class="inline-warning">{{ warning }}</div>
          <section v-if="answer" class="panel answer-panel" :class="{ 'answer-unverified': !answerReadable }"><div class="panel-heading"><h3>{{ answerVerified ? '回答' : answer.answer_state === 'local_sensitive' ? '本地原文查证' : '原文证据已保留' }}</h3><span :class="['badge', answerReadable ? 'ready' : 'stale']">{{ answerVerified ? (answer.model_name || (answer.model_id ? modelName(answer.model_id) : '已核验')) : answerStateLabel }}</span></div><AnswerSourceUpdates :answer="answer" @original="viewSource" @reask="reaskAnswer(answer)" /><details v-if="answerVerified && answer.configuration_revision !== undefined" class="subtle-note"><summary>回答所用的 AI 配置</summary>版本 {{ answer.configuration_revision }}</details><p v-if="answer.model_usage?.calls" class="subtle-note"><button class="text-button" type="button" @click="switchPage('costs')">本轮 {{ answer.model_usage.calls }} 次模型调用 · {{ costsLabel(answer.model_usage.amounts) }}</button></p><div v-if="answerReadable" class="markdown-content" @click="onCitationClick" v-html="render(answer.content)" /><div v-else class="answer-fallback"><p>{{ isLegacyAnswer(answer) ? '这条历史模型回答没有当前版本的证据核验记录，请查看原文后重新提问。' : answer.content }}</p><p v-if="answer.evidence.length && answer.answer_state !== 'verification_failed'">检索到 {{ answer.evidence.length }} 个原文片段，可在下方查看并定位来源。未核验的模型内容不会显示。</p><div class="ask-actions"><button v-if="answer.answer_state === 'unconfigured'" class="button secondary" @click="switchPage('models')">配置问答模型</button><button v-if="answer.evidence.length && answer.answer_state !== 'verification_failed'" class="button secondary" @click="scrollToEvidence">查看原文证据</button></div>
            <SearchRecovery v-if="answer.answer_state === 'no_evidence' || answer.answer_state === 'verification_failed'"
              :diagnosis="diagnosis" :narrowed="recoveryNarrowed" :can-use-keywords="recoveryKeywords" :evidence-count="answer.evidence.length"
              @edit="recoverSearch('edit')" @keywords="recoverSearch('keywords')" @broaden="recoverSearch('broaden')"
              @sources="openSources()" @jobs="openJobs($event)" @evidence="scrollToEvidence" />
          </div>
            <div v-if="answerVerified" class="feedback-actions">
              <button v-if="chatConfigured" :disabled="busy" @click="beginFollowup(answer)">追问此回答</button>
              <button :disabled="busy" @click="beginResearch(answer)">带入研究</button><span>这次回答是否有帮助？</span>
              <button :disabled="busy" @click="beginFeedback('helpful')"><Check :size="14" /> 有帮助</button>
              <button :disabled="busy" @click="beginFeedback('incorrect')">答案有误</button>
              <button :disabled="busy" @click="beginFeedback('missing')">缺少资料</button>
              <button :disabled="busy" @click="beginFeedback('outdated')">来源过期</button>
              <button v-if="feedbacks.some(item => item.answer_id === answer?.id && item.kind === 'incorrect')" :disabled="busy" @click="openEvaluationDraft(answer)">加入评估题库</button>
            </div>
            <form v-if="answerVerified && feedbackKind" class="feedback-form" @submit.prevent="feedbackKind && submitFeedback(feedbackKind)">
              <label for="feedback-comment">{{ { incorrect: '哪里有误', missing: '缺少哪份资料', outdated: '哪条来源已过期' }[feedbackKind] }}（选填）</label>
              <textarea id="feedback-comment" v-model="feedbackComment" rows="2" maxlength="2000" />
              <div class="ask-actions"><button type="submit" class="button primary small" :disabled="busy">记录反馈</button><button type="button" class="button secondary small" @click="cancelFeedback">取消</button></div>
            </form>
          </section>
          <section v-if="answer?.sections?.length" class="panel history-panel"><h3>本次使用的章节知识</h3><button v-for="card in answer.sections" :key="card.id" class="text-button" @click="viewCards('sources', card.source_id, sourceName(card.source_id), card.version_id)">{{ card.title }}</button><p class="subtle-note">章节卡片辅助组织答案，事实依据仍是下方原文证据。</p></section>
          <section v-if="wikiMatches.length" class="panel history-panel"><h3>相关主题 Wiki</h3><button v-for="item in wikiMatches" :key="item.id" class="text-button" @click="openWikiById(item.id)">{{ item.title }}</button><p class="subtle-note">包含自动整理与人工已审核主题；Wiki 辅助定位，答案仍需引用当前有效原文。</p></section>
          <details v-if="answer?.support_checks?.length" class="panel history-panel">
            <summary>逐条证据核验记录（{{ answer.support_checks.length }} 条）</summary>
            <article v-for="(check, index) in answer.support_checks" :key="index" class="original-chunk">
              <strong>{{ check.claim }}</strong>
              <div v-for="(quote, quoteIndex) in check.quotes" :key="quoteIndex">
                <button v-if="answer.evidence[quote.number - 1]" class="evidence-reference" @click="viewSource(answer.evidence[quote.number - 1].source_id, answer.evidence[quote.number - 1].version_id, answer.evidence[quote.number - 1].chunk_id, quote.text)">[{{ quote.number }}] {{ answer.evidence[quote.number - 1].title }} · 定位原文</button>
                <p>{{ quote.text }}</p>
              </div>
            </article>
            <p class="subtle-note">短引文来自当时的原文版本；模型核验仍可能误判，请结合完整上下文判断。</p>
          </details>
          <details v-if="evidenceResults.length" class="evidence-section" :open="!answerReadable"><summary class="section-heading"><h3>来源证据</h3><span>{{ new Set(evidenceResults.map(item => item.source_id)).size }} 份资料 · {{ evidenceResults.length }} 个片段 · 点击{{ answerReadable ? '展开' : '收起' }}</span></summary><div class="evidence-grid"><article v-for="(item, index) in evidenceResults" :key="item.chunk_id" class="panel evidence-card"><div class="evidence-label"><span>[{{ index + 1 }}]</span><small>{{ item.location }} · v{{ item.version }}</small><span v-if="item.historical" class="badge stale">历史</span></div><h4>{{ item.title }}</h4><p>{{ item.text }}</p><button class="text-button" @click="viewSource(item.source_id, item.version_id, item.chunk_id)">定位原文 <ArrowRight :size="14" /></button></article></div></details>
          </div>
          <section v-if="readySources.length || (historical && historicalSources.length) || submittedQuery || previousConversationAnswers.length" class="chat-composer" aria-label="搜索与提问">
            <label class="chat-composer-label" for="chat-question">提问</label>
            <p v-if="activeFollowup" class="followup-context" role="status"><span>接续 · {{ activeFollowup.question }}</span><button type="button" class="text-button" @click="skipContext">改为独立提问</button></p>
            <textarea id="chat-question" v-model="query" aria-label="问题"  :placeholder="primarySearchOnly ? '输入关键词，查找原文…' : '例如：巡检需要检查哪些项目？'" rows="2" @keydown="onQuestionKeydown" />
            <div class="chat-composer-toolbar"><label class="chat-category-control"><FolderOpen :size="15" /><span>范围</span><select v-model="chatCategory" aria-label="选择分类范围"><option value="all">全部分类</option><option v-for="cat in categories.filter(c => c.enabled)" :key="cat.id" :value="cat.id">{{ cat.name }}</option></select></label><button class="button secondary small scope-trigger" type="button" @click="openSourceScope">选择资料<span v-if="chatSourceIds.length"> · {{ chatSourceIds.length }}</span></button><button class="chat-advanced-toggle" type="button" :aria-expanded="chatAdvanced" @click="chatAdvanced = !chatAdvanced">搜索选项 <ChevronRight :size="14" :class="{ 'rotated-down': chatAdvanced }" /></button><div class="chat-composer-actions"><button v-if="!primarySearchOnly" class="button secondary small" :disabled="!query.trim() || busy || scopeBlocked" @click="ask(true)"><Search :size="15" /> 查原文</button><button class="button primary chat-send" :disabled="!query.trim() || busy || scopeBlocked" @click="ask()"><Search v-if="primarySearchOnly" :size="16" /><ArrowRight v-else :size="17" /> {{ primarySearchOnly ? '查原文' : '发送问题' }}</button></div></div>
            <div v-if="chatSourceIds.length || scopeBlocked" class="scope-chips" aria-label="所选资料">
              <span v-for="id in chatSourceIds" :key="id" class="scope-chip">{{ sourceName(id) }}<button type="button" class="icon-button" :aria-label="'移除 ' + sourceName(id)" @click="chatSourceIds = chatSourceIds.filter(value => value !== id)"><X :size="14" /></button></span>
              <button type="button" class="text-button" @click="clearSourceScope">清除资料限制</button>
            </div>
            <p v-if="scopeBlocked" role="status" class="inline-warning">原选资料在当前范围内不可用。请选择资料，或清除资料限制后继续。</p>
            <p v-else-if="scopeNotice" role="status" class="subtle-note">{{ scopeNotice }}</p>
            <div v-if="chatAdvanced" class="chat-advanced-options"><label>匹配方式<select v-model="queryMode" aria-label="检索模式"><option value="hybrid">自动选择</option><option value="keyword">按关键词</option><option value="vector" :disabled="!setup?.routes.embedding">按意思</option></select></label><label v-if="models.some(item => item.capabilities.includes('chat'))">回答模型<select v-model="chatModel" aria-label="问答模型"><option value="">默认问答模型</option><option v-for="model in models.filter(item => item.capabilities.includes('chat'))" :key="model.id" :value="model.id">{{ modelOptionLabel(model) }}</option></select></label><label class="inline-check"><input v-model="historical" type="checkbox" /> 包含历史版本（仅查原文）</label></div>
          </section>
          <p v-if="chatConfigured && readySources.length" class="chat-footnote">可以连续追问，也可在回答中选择「追问此回答」。</p>
          </div>
          </div>
        </template>

        <template v-if="page === 'wiki'">
          <div v-if="editingWiki" class="wiki-workspace">
            <div class="wiki-workspace-header"><button class="text-button" @click="closeWiki"><ArrowRight class="back-arrow" :size="15" /> {{ wikiFromGraph ? '返回知识关系' : '全部主题' }}</button><span :class="['badge', editingWiki.status]">{{ statusNames[editingWiki.status] }}</span><small>修订 {{ editingWiki.revision }}</small></div>
            <div class="wiki-workspace-grid">
              <section class="panel wiki-editor-main">
                <div v-if="!wikiEditing" class="panel-heading read-wiki-heading">
                  <h2>{{ editingWiki.title }}</h2>
                  <div class="row-actions">
                    <button type="button" :aria-pressed="Boolean(wikiActivities[editingWiki.id]?.favorite)" :disabled="busy" @click="toggleWikiFavorite(editingWiki.id)"><Star :size="14" /> {{ wikiActivities[editingWiki.id]?.favorite ? '已收藏' : '收藏' }}</button>
                    <button type="button" @click="copyKnowledgeLink({ wiki: editingWiki.id })">复制直达链接</button>
                    <button type="button" :disabled="busy" @click="archiveNote(editingWiki)">离线归档</button>
                    <button class="button secondary small" @click="wikiEditing = true">编辑笔记</button>
                  </div>
                </div>
                <label v-else class="wiki-title-label">主题名称<input v-model="wikiEditTitle" aria-label="Wiki 标题" /></label>
                <label v-if="wikiEditing">标签<input v-model="wikiDraftTags" aria-label="笔记标签" placeholder="用逗号分隔" /></label>
                <div v-if="!wikiEditing && editingWiki.tags?.length" class="scope-chips"><button v-for="tag in editingWiki.tags" :key="tag" type="button" class="scope-chip" @click="closeWiki(); wikiTag = tag">{{ tag }}</button></div>
                <p v-if="editingWiki.status === 'stale'" class="inline-warning">部分来源已更新或删除。请核对下方证据，重新审核后再发布。</p>
                <div v-if="!wikiEditing && editingWiki.content" class="markdown-content wiki-reading" @click="onWikiCitationClick" v-html="render(editingWiki.content)" />
                <p v-else-if="!wikiEditing" class="subtle-note">这篇笔记还没有正文。可以手动编辑，或在处理进度查看自动整理任务。</p>
                <div v-else class="wiki-writing-grid">
                  <div class="wiki-writing-column"><div class="wiki-column-heading">正文</div><textarea v-model="wikiText" class="wiki-editor" aria-label="Wiki 内容" rows="22" /></div>
                  <div class="wiki-writing-column"><div class="wiki-column-heading">实时预览</div><div class="wiki-preview markdown-content" @click="onWikiCitationClick" v-html="render(wikiText)" /></div>
                </div>
                <div v-if="wikiEditing" class="modal-actions wiki-edit-actions"><button class="text-button" @click="leaveWikiEditor">取消编辑</button><button class="button secondary" :disabled="busy" @click="saveWiki(false)">保存人工修订</button><button class="button primary" :disabled="busy || !wikiText.trim()" @click="saveWiki(true)">审核并发布</button></div>
              </section>
              <aside class="panel wiki-context" aria-label="主题来源与更新建议">
                <h3>来源证据</h3><p class="subtle-note">点击引用核对对应的原文版本与位置。</p>
                <button v-for="(item, index) in editingWiki.evidence" :key="item.chunk_id" class="wiki-evidence-item" @click="viewSource(item.source_id, item.version_id, item.chunk_id)"><strong>[{{ index + 1 }}] {{ item.title }}</strong><small>{{ item.location }} · v{{ item.version }}</small></button>
                <p v-if="wikiLinks.invalid_evidence.length" class="inline-warning">{{ wikiLinks.invalid_evidence.length }} 条原文引用已过期，可打开快照核对。</p>
                <p v-if="!editingWiki.evidence.length" class="subtle-note">当前没有有效来源，不能作为已核验知识使用。</p>
                <div class="wiki-link-section"><h4>链接到</h4><button v-for="item in wikiLinks.outgoing" :key="item.id" class="wiki-evidence-item" @click="openWikiById(item.id)">{{ item.title }}</button><p v-if="!wikiLinks.outgoing.length" class="subtle-note">在正文输入 [[主题名称]] 建立链接。</p></div>
                <div class="wiki-link-section"><h4>反向链接</h4><button v-for="item in wikiLinks.backlinks" :key="item.id" class="wiki-evidence-item" @click="openWikiById(item.id)">{{ item.title }}</button><p v-if="!wikiLinks.backlinks.length" class="subtle-note">暂无其他主题链接到这里。</p></div>
                <div v-if="wikiLinks.links.length" class="wiki-link-section"><h4>链接检查</h4>
                  <p v-for="issue in wikiLinks.links" :key="issue.target + issue.reason" class="subtle-note">{{ issue.target || '空链接' }} · {{ { self: '指向当前笔记', ambiguous: '同名笔记不唯一', outside_category: '超出当前分类', missing: '目标不存在' }[issue.reason] || issue.reason }}</p>
                </div>
                <details :key="editingWiki.id" class="wiki-link-section" @toggle="loadCompilations($event, editingWiki.id)">
                  <summary>编译记录</summary>
                  <p v-if="compilationError" role="alert">{{ compilationError }}</p><p v-else-if="compilationLoading" role="status">正在读取编译记录…</p>
                  <p v-else-if="!compilationEntries.length" class="subtle-note">暂无编译记录。</p>
                  <article v-for="entry in compilationEntries" :key="entry.id" class="wiki-compilation-entry">
                    <p>{{ date(entry.created_at) }} · {{ { compiled: '已整理', draft: '草稿', suggestion: '更新建议', failed: '失败' }[entry.manifest.result] || entry.manifest.result }}</p>
                    <small v-if="entry.manifest.evidence_count !== undefined">{{ entry.manifest.evidence_count }} 段证据 · 配置 v{{ entry.manifest.configuration_revision }}</small>
                    <p v-if="entry.manifest.error" class="inline-warning">{{ entry.manifest.error }}</p>
                    <p v-if="entry.manifest.rules_sha256" class="subtle-note">规则摘要 {{ entry.manifest.rules_sha256.slice(0, 12) }}</p>
                    <p v-if="entry.manifest.model_ids?.length" class="subtle-note">{{ entry.manifest.model_ids.map(modelName).join('、') }}</p>
                    <button v-for="input in entry.manifest.inputs" :key="input.version_id" class="text-button" @click="viewSource(input.source_id, input.version_id)">{{ sourceName(input.source_id) }} · v{{ input.version }}</button>
                  </article>
                </details>
                <div class="wiki-context-actions"><button v-if="setup?.routes.wiki" class="text-button" :disabled="busy" @click="execute(() => request(`/wiki/${editingWiki!.id}/refresh`, 'POST'), '更新任务已创建；不会直接覆盖人工内容')"><RefreshCw :size="14" /> 生成更新建议</button><button class="text-button" :disabled="busy" @click="viewCards('wiki', editingWiki!.id, editingWiki!.title)">浏览章节知识</button><a :href="`/api/wiki/${editingWiki.id}/export`" class="text-button">导出 Markdown</a></div>
                <div v-for="(item, index) in editingWiki.history" :key="index"><details v-if="item.kind === 'suggestion'" class="suggestion"><summary>更新建议 {{ index + 1 }}{{ item.review_status ? ' · 已处理' : '' }}</summary><div class="markdown-content" v-html="render(item.content)" /><button v-if="!item.review_status" class="button secondary small" @click="applySuggestion(index)">应用为草稿</button></details></div>
                <button class="text-button danger-action" :disabled="busy" @click="deleteWiki(editingWiki!)"><Trash2 :size="14" /> 移入回收站</button>
              </aside>
            </div>
          </div>
          <template v-else>
          <div class="toolbar wiki-filters">
              <div class="search-field"><Search :size="16" /><input v-model="wikiQuery" aria-label="搜索笔记标题、正文和标签" placeholder="搜索标题、正文和标签" /></div>
              <select v-model="wikiCategory" aria-label="主题分类筛选">
                <option value="all">全部分类</option>
                <option :value="uncategorizedWikiValue">未分类</option>
                <option v-for="cat in categories.filter(item => !isUnclassified(item))" :key="cat.id" :value="cat.id">{{ cat.name }}</option>
              </select>
              <select v-model="wikiView" aria-label="阅读范围"><option value="all">全部笔记</option><option value="favorite">收藏</option><option value="recent">最近阅读</option></select>
              <select v-model="wikiTag" aria-label="按标签筛选"><option value="">全部标签</option><option v-for="tag in wikiTags" :key="tag">{{ tag }}</option></select>
              <select v-model="wikiSource" aria-label="按来源筛选"><option value="">全部来源</option><option v-for="source in sources" :key="source.id" :value="source.id">{{ source.title }}</option></select>
              <button class="text-button" @click="showTrash = !showTrash">{{ showTrash ? '收起回收站' : `回收站（${trash.length}）` }}</button>
          </div>
          <section v-if="showTrash" class="panel"><div v-for="wiki in trash" :key="wiki.id" class="system-row"><span>{{ wiki.title }}</span><button class="text-button" @click="restoreWiki(wiki)">恢复主题</button></div><p v-if="!trash.length">回收站为空</p></section>
          <div class="wiki-grid"><article v-for="wiki in filteredWikis" :key="wiki.id" class="panel wiki-card"><div class="wiki-card-top"><BookOpen :size="23" /><span :class="['badge', wiki.status]">{{ statusNames[wiki.status] }}</span></div><h3>{{ wiki.title }}</h3><p>{{ wiki.content ? wikiSnippet(wiki) : '等待模型整理。请先配置 Wiki 任务模型。' }}</p><div class="wiki-meta"><span>{{ new Set(wiki.evidence.map(item => item.source_id)).size }} 个来源</span><span>修订 {{ wiki.revision }}</span><span v-if="wikiActivities[wiki.id]?.favorite">已收藏</span><span v-for="tag in wiki.tags" :key="tag" class="badge neutral">{{ tag }}</span><span class="category-tag"><span class="category-color-dot small" :style="{ backgroundColor: categoryColorOf(wiki.category_id) }" />{{ categoryName(wiki.category_id) }}</span></div><button class="button secondary full-width" @click="editWiki(wiki)">阅读笔记 <ArrowRight :size="15" /></button></article></div>
          <section v-if="!filteredWikis.length" class="panel empty-state"><BookOpen :size="36" /><h3>{{ wikiQuery.trim() || wikiCategory !== 'all' || wikiSource || wikiTag || wikiView !== 'all' ? '没有找到符合条件的笔记' : '还没有主题笔记' }}</h3><p v-if="!wikiQuery.trim() && wikiCategory === 'all' && !wikiSource && !wikiTag && wikiView === 'all'">可以创建自己的笔记，也可以启用 AI 来整理资料。</p><button v-else class="button secondary" @click="wikiQuery = ''; wikiCategory = 'all'; wikiSource = ''; wikiTag = ''; wikiView = 'all'">清除筛选</button></section>
          </template>
        </template>

        <template v-if="page === 'graph'">
          <div class="toolbar graph-filters">
            <label>分类范围<select v-model="graphCategory" @change="onGraphCategoryChange()" aria-label="图谱分类筛选"><option value="all">全部分类</option><option v-for="cat in categories.filter(c => c.enabled)" :key="cat.id" :value="cat.id">{{ cat.name }}</option></select></label>
            <label>关联资料<select v-model="graphSource" aria-label="关系图关联资料"><option value="">全部有效资料</option><option v-for="source in graphSourcesByCategory" :key="source.id" :value="source.id">{{ source.title }}</option></select></label>
            <label>搜索关系节点<input v-model="graphQuery" placeholder="章节、概念或主题" /></label>
            <label class="inline-check"><input v-model="graphVersions" type="checkbox" @change="loadGraph()" />显示版本替代</label>
            <button class="button secondary" :disabled="busy" @click="fillMissing()">补齐关系相关处理</button>
          </div>
        </template>
        <KeepAlive>
          <KnowledgeNetwork v-if="page === 'graph'" :nodes="graphScopedNodes" :edges="graphScopedEdges" :loading="graphLoading"
            :theme="theme" @open="openGraphNode" @evidence="viewSource" />
        </KeepAlive>

        <ReviewInbox v-if="page === 'reviews'"
          :initial-view="inboxStart" :entries="inboxEntries" :pending-count="pendingReviewCount" :loading="inboxLoading" :load-error="inboxLoadError"
          :busy="busy || inboxLoading" :more-pending="morePendingRelations" :more-history="moreReviewedRelations"
          :render="render" :source-name="sourceName" :perform="performInboxAction"
          @refresh="refreshInbox()" @more="refreshInbox" @scan="scanWikiFileImports"
          @source="viewSource" @wiki="editWiki" @jobs="openJobs()" />

        <ResearchWorkspace v-if="page === 'research'" :categories="categories" :sources="sources" :seed="researchSeed" @open-evidence="viewSource" />
        <OfflineArchive v-if="page === 'archive'" :categories="categories" :initial-note="archiveSeed" />
        <CostMeter v-if="page === 'costs'" :models="models" :connections="connections" />
        <RetrievalLab v-if="page === 'evaluation'" :sources="sources" :categories="categories"
          :embedding-enabled="Boolean(setup?.routes.embedding)" :initial-report-id="evaluationDeepLink" :draft="evaluationDraft"
          @draft-opened="evaluationDraft = null" @open-evidence="viewSource" />

        <template v-if="page === 'models'">
          <section class="panel simple-setup ai-status">
            <div class="panel-heading">
              <div><h3>{{ !setup ? '暂时无法读取 AI 设置' : defaultChatEnabled ? 'AI 问答已启用' : '按需启用 AI 问答' }}</h3>
                <p v-if="defaultChatEnabled && defaultChatConnection">{{ defaultChatConnection.name }}<span v-if="defaultChatModel"> · {{ defaultChatModel.name }}</span></p>
                <p v-else-if="setup">导入资料和查找原文可以直接使用。想根据资料生成回答时，再连接一个 AI 平台。</p>
              </div>
              <button v-if="defaultChatEnabled" class="button secondary small" @click="switchPage('chat')">去提问 <ArrowRight :size="14" /></button>
              <button v-else-if="!setup" class="button secondary small" @click="reloadModelConfiguration">重试</button>
            </div>
            <div v-if="setup && defaultChatEnabled && setup.presets.length" class="toolbar">
              <button class="button secondary" :aria-expanded="addingPlatform" @click="togglePresetForm">{{ addingPlatform ? '收起添加表单' : '添加问答模型' }}</button>
            </div>
          </section>
          <section v-if="setup?.presets.length && (!defaultChatEnabled || addingPlatform)" class="panel simple-setup">
            <h3>添加问答模型</h3>
            <form @submit.prevent="savePreset">
              <div class="quick-model-fields">
                <label>模型
                  <select v-model="presetForm.provider" aria-label="模型" required :disabled="busy" @change="presetForm.api_key = ''">
                    <option value="" disabled>选择模型</option>
                    <option v-for="preset in setup.presets" :key="preset.id" :value="preset.id">
                      {{ preset.chat_model }} · {{ preset.name }}
                    </option>
                  </select>
                </label>
                <label>访问密钥（API Key）<input v-model="presetForm.api_key" type="password" required maxlength="4096" :disabled="busy" autocomplete="new-password" placeholder="粘贴模型平台提供的 Key" /></label>
                <label>名称<input v-model="presetForm.name" required maxlength="100" :disabled="busy" placeholder="例如：日常问答" /></label>
              </div>
              <p class="subtle-note">启用后，AI 问答会把问题和相关原文发给所选平台，平台可能收费。</p>
              <div class="quick-model-actions">
                <button class="button primary" :disabled="busy || !chosenPreset || !presetForm.api_key.trim() || !presetForm.name.trim()" type="submit">验证连接并启用</button>
                <a v-if="chosenPreset?.docs" :href="chosenPreset.docs" class="text-button" target="_blank" rel="noopener">获取 API Key <ArrowRight :size="14" /></a>
              </div>
            </form>
          </section>
          <section class="panel">
            <div class="panel-heading"><h3>平台连接</h3><button class="button secondary small" :disabled="busy" @click="openConnection()"><Plus :size="14" /> 添加平台</button></div>
            <div v-if="!connections.length" class="empty-state compact">可手动连接 OpenAI 兼容接口或 Anthropic 原生接口。</div>
            <div v-else class="connection-grid">
              <article v-for="{ connection, linkedModels } in connectionCards" :key="connection.id" class="connection-card">
                <div><span class="file-icon"><Server :size="19" /></span><span :class="['badge', connection.enabled ? 'ready' : 'stale']">{{ connection.enabled ? '已启用' : '已停用' }}</span></div>
                <h4>{{ connection.name }}</h4>
                <code class="connection-endpoint">{{ connection.base_url }}</code>
                <small>{{ connection.protocol === 'openai' ? 'OpenAI 兼容' : 'Anthropic 原生' }} · {{ connection.key_configured ? '密钥已配置' : '未配置密钥' }}</small>
                <div v-if="modelCatalogLoaded" class="connection-models">
                  <h5>已配置模型</h5>
                  <ul v-if="linkedModels.length">
                    <li v-for="model in linkedModels" :key="model.id">
                      <code>{{ model.name }}</code>
                      <small v-if="model.id === setup?.routes.chat">默认问答</small>
                      <small v-if="model.id === setup?.routes.embedding">向量化</small>
                    </li>
                  </ul>
                  <small v-else>尚未添加模型</small>
                </div>
                <label class="inline-check"><input type="checkbox" :checked="connection.allow_fallback" :disabled="busy" @change="updateConnection(connection, { allow_fallback: !connection.allow_fallback })" /> 允许作为备用接收资料</label>
                <div class="row-actions">
                  <button :disabled="busy" @click="openConnection(connection)">编辑</button>
                  <button :disabled="busy" @click="remoteModelList(connection)">获取模型</button>
                  <button :disabled="busy" @click="openModelForm(connection.id)">手动添加模型</button>
                  <button :disabled="busy" @click="rotatingConnection = connection; replacementKey = ''; modal = 'rotate'">替换密钥</button>
                  <button :disabled="busy" @click="updateConnection(connection, { enabled: !connection.enabled })">{{ connection.enabled ? '停用' : '启用' }}</button>
                </div>
              </article>
            </div>
          </section>
          <div v-if="advancedModels" class="model-panel">
          <details v-if="models.length" class="panel simple-setup" :open="showExistingModels"
            @toggle="showExistingModels = ($event.currentTarget as HTMLDetailsElement).open">
            <summary>使用已有模型与自动整理</summary>
            <label>用于回答、整理和比较<select v-model="simpleChat"><option value="">保持原配置</option><option v-for="model in models.filter(m => m.capabilities.includes('chat'))" :key="model.id" :value="model.id">{{ modelOptionLabel(model) }}</option></select></label>
            <label>用于按意思搜索<select v-model="simpleEmbedding"><option value="">保持原配置</option><option v-for="model in models.filter(m => m.capabilities.includes('embedding'))" :key="model.id" :value="model.id">{{ modelOptionLabel(model) }}</option></select></label>
            <label class="inline-check"><input v-model="automatic" type="checkbox" /> 自动整理有效资料（内容会发送至所选平台）</label>
            <button class="button primary" :disabled="busy || (!simpleChat && !simpleEmbedding
              && (!setup || !Object.keys(setup.routes).length || automatic === setup.automatic))" @click="saveSimple">保存 AI 设置</button>
          </details>
          <section class="panel"><div class="panel-heading"><h3>模型配置版本：{{ overview?.model_configuration_revision ?? 0 }}</h3><button class="button secondary small" @click="reloadModelConfiguration">重新载入路由</button></div><p class="subtle-note">新请求使用新配置，任务在领取时固定模型与密钥。重试取得最新配置；禁用连接或撤回备用授权会阻止后续调用。重新载入将丢弃未保存的路由选择。</p></section>
          <section class="panel model-panel"><div class="panel-heading"><h3>模型目录</h3><button class="button secondary small" :disabled="!connections.length" @click="openModelForm(connections[0]?.id || '')"><Plus :size="14" /> 添加模型</button></div><table><thead><tr><th>模型</th><th>平台</th><th>声明能力</th><th>验证</th></tr></thead><tbody><tr v-for="model in models" :key="model.id"><td>{{ model.name }}</td><td>{{ connections.find(item => item.id === model.connection_id)?.name }}</td><td><span v-for="capability in model.capabilities" :key="capability" class="badge capability">{{ capability }}</span></td><td><button class="text-button" :disabled="busy" @click="testModel(model.id)">测试实际能力</button></td></tr></tbody></table><p v-if="!models.length" class="empty-state compact">平台添加后，可手动填写模型名称或获取列表。</p></section>
          <section class="panel model-panel"><div class="panel-heading"><h3>任务路由</h3><small>不同任务可使用不同平台</small></div><div v-for="purpose in purposes" :key="purpose.id" class="route-row"><div><strong>{{ purpose.title }}</strong><small>{{ purpose.id === 'embedding' ? '与索引绑定，不允许随意切换' : '按任务独立配置' }}</small></div><select v-model="routeChoices[purpose.id]" :aria-label="`${purpose.title}主用模型`"><option value="">未配置</option><option v-for="model in models.filter(item => item.capabilities.includes(purpose.capability))" :key="model.id" :value="model.id">{{ connections.find(item => item.id === model.connection_id)?.name }} / {{ model.name }}</option></select><select v-if="purpose.id !== 'embedding'" v-model="fallbackChoices[purpose.id]" multiple :aria-label="`${purpose.title}备用模型`" class="fallback-select"><option v-for="model in models.filter(item => item.capabilities.includes(purpose.capability) && connections.find(connection => connection.id === item.connection_id)?.allow_fallback)" :key="model.id" :value="model.id">{{ model.name }}</option></select><span v-else class="subtle-note">无跨模型备用</span><button class="button secondary small" :disabled="!routeChoices[purpose.id] || busy" @click="saveRoute(purpose.id)">保存</button></div><p class="subtle-note route-note">多选框配置备用模型，需先授权对应平台。接口地址请包含版本路径，例如平台要求的 /v1。备用切换不会绕过数据发送授权。</p></section>
          <section class="panel model-panel"><div class="panel-heading"><h3>最近调用</h3><small>记录实际模型与配置版本，不保存密钥与完整提示词</small></div><table><thead><tr><th>模型</th><th>接口</th><th>状态</th><th>耗时</th><th>报告用量</th></tr></thead><tbody><tr v-for="call in calls.slice(0, 15)" :key="call.id"><td>{{ call.model_name || modelName(call.model_id) }}<small v-if="call.configuration_revision !== undefined" class="block">配置 v{{ call.configuration_revision }} · {{ call.purpose }}</small></td><td>{{ call.endpoint }}</td><td>{{ call.status_code || '网络失败' }}</td><td>{{ call.latency_ms }} ms</td><td>{{ Object.keys(call.usage).length ? JSON.stringify(call.usage) : '平台未报告' }}</td></tr></tbody></table><p v-if="!calls.length" class="empty-state compact">尚无模型调用记录。</p></section>
          </div>
        </template>

        <template v-if="page === 'jobs'">
          <div class="toolbar">
            <label class="job-filter">任务状态
              <select v-model="jobFilter"><option value="all">全部</option><option value="in-progress">进行中</option><option value="failed">处理失败</option><option value="done">已完成</option><option value="cancelled">已取消</option></select>
            </label>
            <span v-if="jobSourceId">仅看：{{ sourceName(jobSourceId) }} <button class="text-button" @click="jobSourceId = ''">查看全部资料</button></span>
          </div>
          <section v-if="visibleJobs.length" class="panel jobs-list" aria-label="处理任务">
            <article v-for="job in visibleJobs" :key="job.id" class="job-row">
              <div>
                <h3>{{ job.title || kindNames[job.kind] || '后台任务' }}</h3>
                <p>{{ kindNames[job.kind] }} · {{ job.stage }} · {{ date(job.created_at) }}</p>
                <p v-if="job.error" class="warning-text">{{ job.error }}</p>
                <small v-if="job.configuration_revision !== undefined">AI 配置版本 {{ job.configuration_revision }}</small>
              </div>
              <div class="row-actions">
                <span :class="['badge', job.status]">{{ statusNames[job.status] || job.status }}</span>
                <button v-if="['failed', 'cancelled'].includes(job.status)" :disabled="busy"
                  @click="execute(() => request(`/jobs/${job.id}/retry`, 'POST'), '任务已重新排队')">重试</button>
                <button v-if="job.status === 'queued'" :disabled="busy"
                  @click="execute(() => request(`/jobs/${job.id}/cancel`, 'POST'), '任务已取消，原件保留')">取消任务</button>
                <button v-if="job.kind === 'compare' && job.status === 'done'" @click="openReviews()">查看比较结论</button>
              </div>
            </article>
          </section>
          <section v-else class="panel empty-state">
            <Workflow :size="32" /><h3>{{ jobs.length ? '没有符合条件的任务' : '暂无后台任务' }}</h3>
            <p>{{ jobs.length ? '可以切换状态，或查看全部资料的任务。' : '添加资料后，后台处理进度会显示在这里。' }}</p>
          </section>
        </template>
      </div>
      <aside v-if="page === 'chat' && contextOpen && drawerEvidence.length" class="context-pane" aria-label="原文证据侧栏">
        <div class="context-header"><div><small>本次回答的依据</small><h3>原文证据</h3></div><button class="icon-button" aria-label="关闭证据侧栏" @click="contextOpen = false"><PanelRightClose :size="18" /></button></div>
        <div class="context-list"><button v-for="(item, index) in drawerEvidence" :key="item.chunk_id" :class="['context-item', { active: selectedEvidence?.chunk_id === item.chunk_id }]" @click="selectedEvidenceId = item.chunk_id"><span>[{{ index + 1 }}] {{ item.title }}</span><small>{{ item.location }} · v{{ item.version }}</small></button></div>
        <article v-if="selectedEvidence" class="context-detail"><div class="context-detail-meta">{{ selectedEvidence.location }} · {{ categoryName(selectedEvidence.category_id) }}</div><p>{{ selectedEvidence.text }}</p><button class="button secondary small" @click="viewSource(selectedEvidence.source_id, selectedEvidence.version_id, selectedEvidence.chunk_id)">定位原文 <ArrowRight :size="14" /></button></article>
      </aside>
      <button v-else-if="page === 'chat' && drawerEvidence.length" class="context-reopen" @click="contextOpen = true"><PanelRightOpen :size="16" /> 查看证据</button>
      <footer><span>知序 · 个人知识工作空间</span><span><ShieldCheck :size="13" /> 来源可查 · 更新可审</span></footer>
    </main>
    <input ref="uploadInput" class="hidden" type="file" accept=".txt,.md,.pdf,.docx,.xlsx,.csv,.pptx,.html,.htm,.png,.jpg,.jpeg" @change="uploadVersion" />

    <div v-if="modal" class="modal-overlay" @click.self="closeModal">
      <section ref="modalDialog" :class="['modal', { wide: ['preview', 'cards', 'import', 'chat-scope', 'global-search'].includes(modal) }]" role="dialog" aria-modal="true" tabindex="-1" @keydown="onModalKeydown" :aria-label="modal === 'import' ? '添加资料' : modal === 'preview' ? '原文预览' : modal === 'cards' ? '章节知识' : modal === 'chat-scope' ? '选择资料' : modal === 'global-search' ? '全局搜索' : modal === 'model' ? '添加模型' : modal === 'connection' ? undefined : '配置与操作'" :aria-labelledby="modal === 'connection' ? 'connection-heading' : undefined">
        <button class="modal-close icon-button" aria-label="关闭窗口" :disabled="addingSources || busy" @click="closeModal"><X :size="20" /></button>
        <p v-if="modalError" class="inline-warning" role="alert">{{ modalError }}</p>
        <GlobalSearch v-if="modal === 'global-search'" @select="openGlobalHit" />
        <SourceImport v-if="modal === 'import'" :categories="categories" :category-status="categoryStatus" :preferred-category="importPreferredCategory"
          @busy="addingSources = $event" @added="finishImport" @close="closeModal" @retry-categories="refreshImportCategories" @manage-categories="openImportCategories" />
        <template v-if="modal === 'chat-scope'">
          <h2>选择资料</h2>
          <p class="modal-description">{{ chatCategory === 'all' ? '全部分类' : categoryName(chatCategory) }} · 已选 {{ draftSourceIds.length }} 份，最多 {{ maxChatSources }} 份。留空时按分类查询。</p>
          <label>按名称查找<input v-model="scopeQuery" type="search" placeholder="输入资料名称" /></label>
          <div class="scope-picker-list" aria-label="可选资料">
            <label v-for="source in visibleScopeSources" :key="source.id" class="inline-check scope-picker-item">
              <input v-model="draftSourceIds" type="checkbox" :value="source.id"
                :disabled="draftSourceIds.length >= maxChatSources && !draftSourceIds.includes(source.id)" />
              <span>{{ source.title }}<small>{{ source.category_name }}{{ source.nas_missing || source.remote_missing ? ' · 原件缺失，可查看历史' : !source.active ? ' · 已停用，可查看历史' : '' }}</small></span>
            </label>
            <p v-if="!visibleScopeSources.length" class="subtle-note">当前没有匹配的可选资料。</p>
          </div>
          <div class="modal-actions">
            <button class="button secondary" type="button" @click="closeModal">取消</button>
            <button class="button primary" type="button" @click="applySourceScope">应用范围</button>
          </div>
        </template>
        <SourcePreview v-if="modal === 'preview' && preview" :key="`${preview.source_id}:${preview.version_id}:${preview.focus_id || ''}`"
          :title="preview.title" :filename="preview.filename" :version-id="preview.version_id" :focus-id="preview.focus_id" :quote="preview.quote"
          :chunks="preview.chunks" :parse-report="preview.parse_report"
          @copy-link="copyKnowledgeLink({ source: preview.source_id, version: preview.version_id, chunk: preview.focus_id || '' })" @show-jobs="closeModal(); openJobs(preview.source_id)" />
        <template v-if="modal === 'cards' && cardContext">
          <h2>章节知识 · {{ cardContext.title }}</h2>
          <p class="modal-description">共 {{ sectionCards.total }} 张卡片。每张卡片保留独立知识与原文依据，总概览不替代这些内容。</p>
          <p v-if="sectionCards.coverage" class="subtle-note">已处理 {{ sectionCards.coverage.processed_chunks }}/{{ sectionCards.coverage.total_chunks }} 原文片段。{{ sectionCards.coverage.note }}</p>
          <p v-if="sectionCards.historical" class="warning-text">历史版本或已下线资料，仅供追溯，不参与默认问答。</p>
          <div class="toolbar"><button class="button secondary" :disabled="busy || cardContext.offset === 0" @click="viewCards(cardContext.kind, cardContext.id, cardContext.title, cardContext.version, Math.max(0, cardContext.offset - 20))">上一页卡片</button><span>{{ cardContext.offset + (sectionCards.total ? 1 : 0) }}–{{ Math.min(cardContext.offset + 20, sectionCards.total) }} / {{ sectionCards.total }}</span><button class="button secondary" :disabled="busy || cardContext.offset + 20 >= sectionCards.total" @click="viewCards(cardContext.kind, cardContext.id, cardContext.title, cardContext.version, cardContext.offset + 20)">下一页卡片</button><button class="text-button" :disabled="busy" @click="viewCards(cardContext.kind, cardContext.id, cardContext.title, cardContext.version, cardContext.offset)">刷新章节</button></div>
          <details v-for="card in sectionCards.cards" :key="card.id" class="section-card" :open="card.id === cardFocus">
            <summary>{{ card.title }} · {{ card.boundary === 'heading' ? '章节' : '有界分段' }} · {{ card.covered_ids.length }} 原文片段 {{ card.reused ? '· 未变内容已复用' : '' }}</summary>
            <p class="subtle-note">{{ card.label }} · 主题：{{ card.topics.join('、') }}</p>
            <div class="markdown-content" v-html="render(card.content)" />
            <details><summary>核对原文证据</summary><article v-for="(item, index) in card.evidence" :key="item.chunk_id" class="original-chunk"><button class="evidence-reference" @click="viewSource(item.source_id, item.version_id)">[{{ index + 1 }}] {{ item.title }} · {{ item.location }}</button><pre>{{ item.text }}</pre></article></details>
          </details>
          <p v-if="!sectionCards.total" class="empty-state compact">章节知识尚未生成。自动处理已启用时会后台补建，进度与失败原因见资料管理。</p>
        </template>
        <template v-if="modal === 'wiki-create'">
          <h2>创建主题笔记</h2>
          <form @submit.prevent="createWiki">
            <label>主题名称<input v-model="wikiTitle" required maxlength="255" placeholder="例如：设备维护要求" /></label>
            <label>标签<input v-model="wikiNewTags" placeholder="用逗号分隔，例如 设备、维护" /></label>
            <label>所属分类<select v-model="wikiCreateCategory" @change="wikiSourceIds = []; if (!wikiCreateSources.length) wikiGenerate = false"><option value="">未分类</option><option v-for="cat in enabledCategories" :key="cat.id" :value="cat.id">{{ cat.name }}</option></select></label>
            <label v-if="setup?.routes.wiki && wikiCreateSources.length" class="inline-check"><input v-model="wikiGenerate" type="checkbox" /> 使用 AI 根据资料写草稿</label>
            <label v-if="!wikiGenerate">内容<textarea v-model="wikiCreateText" rows="6" placeholder="写下你想记录的内容" /></label>
            <details v-if="wikiCreateSources.length" :open="wikiGenerate">
              <summary>关联资料{{ wikiSourceIds.length ? `（已选 ${wikiSourceIds.length} 份）` : '' }}</summary>
              <div class="wiki-source-checklist"><label v-for="source in wikiCreateSources" :key="source.id" class="inline-check"><input v-model="wikiSourceIds" type="checkbox" :value="source.id" :disabled="wikiSourceIds.length >= 20 && !wikiSourceIds.includes(source.id)" />{{ source.title }}</label></div>
              <small v-if="wikiGenerate">未选择资料时，将在{{ wikiCreateCategory ? '所选分类' : '全部分类' }}中搜索相关原文。</small>
              <small v-else>在正文中可用 [1] 等编号引用关联原文。</small>
            </details>
            <button class="button primary full-width" :disabled="busy || !wikiTitle.trim()" type="submit">{{ wikiGenerate ? '生成草稿' : '创建主题' }}</button>
          </form>
        </template>
        <template v-if="modal === 'connection'">
          <h2 id="connection-heading">{{ editingConnection ? '编辑平台连接' : '添加模型平台' }}</h2>
          <form @submit.prevent="saveConnection">
            <label>连接名称<input v-model="connectionForm.name" :disabled="busy" required maxlength="100" placeholder="例如：主用问答平台" /></label>
            <label>接口协议<select v-model="connectionForm.protocol" :disabled="busy"><option value="openai">OpenAI 兼容</option><option value="anthropic">Anthropic 原生</option></select></label>
            <label>API Base URL<input v-model="connectionForm.base_url" :disabled="busy" type="url" required placeholder="https://平台地址/v1" /></label>
            <label>API Key<input v-model="connectionForm.api_key" :disabled="busy" type="password" autocomplete="new-password" :required="!editingConnection"
              :placeholder="editingConnection ? '留空保留当前 Key' : '粘贴平台提供的 Key'" /></label>
            <label class="inline-check"><input v-model="connectionForm.allow_fallback" :disabled="busy" type="checkbox" /> 允许此连接作为备用接收资料</label>
            <div class="modal-actions">
              <button class="button secondary" :disabled="busy" type="button" @click="closeModal">取消</button>
              <button class="button primary" :disabled="busy || !connectionForm.name.trim() || (!editingConnection && !connectionForm.api_key.trim())" type="submit">保存{{ editingConnection ? '修改' : '连接' }}</button>
            </div>
          </form>
        </template>
        <template v-if="modal === 'model'">
          <h2>添加模型</h2>
          <p class="modal-description">填写平台提供的模型 ID，并选择它支持的能力。</p>
          <p v-if="remoteModels === null" class="subtle-note" role="status">正在获取模型列表…</p>
          <form @submit.prevent="createModel">
            <fieldset :disabled="busy">
              <label>平台连接
                <select v-model="modelForm.connection_id" aria-label="平台连接" required @change="remoteModels = []">
                  <option v-for="connection in connections" :key="connection.id" :value="connection.id">{{ connection.name }}</option>
                </select>
              </label>
              <label>模型 ID
                <input v-model="modelForm.name" :list="remoteModels?.length ? 'remote-models' : undefined" required maxlength="150"
                  :placeholder="remoteModels?.length ? '搜索或填写模型 ID' : '填写平台提供的模型 ID'" />
              </label>
              <datalist id="remote-models"><option v-for="name in remoteModels" :key="name" :value="name" /></datalist>
              <div class="capability-options">
                <label class="inline-check"><input v-model="modelForm.capabilities" type="checkbox" value="chat" /> 文本生成</label>
                <label class="inline-check"><input v-model="modelForm.capabilities" type="checkbox" value="embedding" /> 向量化</label>
                <label class="inline-check"><input v-model="modelForm.capabilities" type="checkbox" value="rerank" /> 重排序</label>
              </div>
              <details>
                <summary>模型参数</summary>
                <label>模型参数 JSON<textarea v-model="modelForm.parameters" rows="3" spellcheck="false" /></label>
                <small>填写模型支持的参数，例如 temperature、max_tokens 或 dimensions。</small>
              </details>
            </fieldset>
            <button class="button primary full-width" :disabled="busy || !modelForm.name.trim() || !modelForm.capabilities.length" type="submit">添加模型</button>
          </form>
        </template>
        <template v-if="modal === 'rotate' && rotatingConnection"><h2>替换平台密钥</h2><p class="modal-description">{{ rotatingConnection.name }} 的已有密钥不会显示。</p><form @submit.prevent="updateConnection(rotatingConnection, { api_key: replacementKey }).then(result => { if (result) { modal = ''; replacementKey = '' } })"><label>新 API Key<input v-model="replacementKey" type="password" autocomplete="new-password" required /></label><button class="button primary full-width" type="submit" :disabled="busy">安全替换</button></form></template>
        <template v-if="modal === 'category'"><h2>{{ editingCategory ? '编辑分类' : '新建分类' }}</h2><p class="modal-description">分类用于组织资料和 Wiki，可独立配置颜色和规则。</p><form @submit.prevent="editingCategory ? updateCategory() : createCategory()"><label>分类名称<input v-model="categoryForm.name" required placeholder="例如：产品文档" /></label><label>分类描述<textarea v-model="categoryForm.description" rows="2" placeholder="简要描述该分类的内容范围..." /></label><label v-if="editingCategory" class="inline-check"><input v-model="categoryForm.enabled" type="checkbox" /> 允许添加新资料，并将此分类显示在搜索范围中</label><div class="form-group"><label>分类颜色</label><div class="color-picker"><button v-for="color in categoryColorOptions" :key="color" :class="['color-swatch', { active: categoryForm.color === color }]" :style="{ backgroundColor: color }" @click.prevent="categoryForm.color = color" :aria-label="`选择颜色 ${color}`" /></div></div><details><summary>高级分类设置</summary><label>整理规则<textarea v-model="categoryForm.rules" rows="4" placeholder="例如：整理时保留适用条件和日期" /></label><label>自动识别的存储目录<textarea v-model="categoryDirectoriesText" rows="3" placeholder="每行填写一个目录，例如 raw/工作资料" /></label></details><div class="modal-actions"><button type="button" class="button secondary" :disabled="busy" @click="modal = ''">取消</button><button type="submit" class="button primary" :disabled="busy || !categoryForm.name.trim()"><LoaderCircle v-if="busy" class="spinning" :size="15" />{{ busy ? '保存中...' : (editingCategory ? '保存修改' : '创建分类') }}</button></div></form></template>
        <template v-if="modal === 'move-category'"><h2>批量迁移分类</h2><p class="modal-description">将选中的 {{ selectedSources.length }} 份资料迁移到目标分类。</p><form @submit.prevent="moveSources"><label>目标分类<select v-model="moveCategoryTarget" aria-label="目标分类" required><option value="">请选择目标分类...</option><option v-for="cat in enabledCategories" :key="cat.id" :value="cat.id">{{ cat.name }}</option></select></label><p class="subtle-note">注意：不能迁移到"未分类"。迁移后资料的分类归属立即更新。</p><div class="modal-actions"><button type="button" class="button secondary" :disabled="busy" @click="modal = ''">取消</button><button type="submit" class="button primary" :disabled="busy || !moveCategoryTarget"><LoaderCircle v-if="busy" class="spinning" :size="15" />{{ busy ? '迁移中...' : '确认迁移' }}</button></div></form></template>
      </section>
    </div>
  </div>
</template>
