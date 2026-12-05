<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { Plus, RefreshCw } from 'lucide-vue-next'
import { request } from './api'
import { canUploadToCategory } from './categories'
import type { Category } from './types'

type Subscription = { id: string; url: string; source_id: string | null; provider: 'web' | 'feishu'; category_id: string;
  enabled: boolean; interval_minutes: number; status: string; last_attempt: string | null }
type EventRow = { id: string; status: string; detail: string; created_at: string; version_id: string | null }
const props = defineProps<{ categories: Category[] }>()
const emit = defineEmits<{ 'open-source': [sourceId: string, versionId?: string]; 'open-jobs': [] }>()
const options = computed(() => props.categories.filter(canUploadToCategory))
const available = ref(false)
const subscriptions = ref<Subscription[]>([])
const events = ref<EventRow[]>([])
const selected = ref('')
const editingInterval = ref<number | null>(null)
const adding = ref(false)
const url = ref('')
const category = ref('')
const interval = ref(60)
const enabled = ref(false)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const loading = ref(true)
const labels: Record<string, string> = { waiting: '待同步', added: '已新增', updated: '有新版本', unchanged: '正文无变化', missing: '源文档缺失', error: '同步失败' }
let timer: ReturnType<typeof setInterval>

function errorText(issue: unknown) { return issue instanceof Error ? issue.message : '操作失败，请重试。' }
function format(value: string) { return new Date(value).toLocaleString('zh-CN', { hour12: false }) }

async function refresh() {
  const current = selected.value
  const rows = await request<{ feishu_configured: boolean; items: Subscription[] }>('/external-sources')
  available.value = rows.feishu_configured
  subscriptions.value = rows.items
  if (current) {
    const result = await request<EventRow[]>(`/external-sources/${current}/events`)
    if (selected.value === current) events.value = result
  }
}

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try { await action(); await refresh() }
  catch (issue) { error.value = errorText(issue) }
  finally { busy.value = false; loading.value = false }
}

function register() {
  void run(async () => {
    const source = await request<Subscription>('/external-sources', 'POST', {
      url: url.value, category_id: category.value, interval_minutes: interval.value, enabled: enabled.value,
    })
    selected.value = source.id
    url.value = ''
    adding.value = false
    notice.value = source.enabled ? '已保存来源，后台将安排同步。' : '已保存来源，可手动同步或启用定时同步。'
  })
}

function select(row: Subscription) {
  selected.value = row.id === selected.value ? '' : row.id
  editingInterval.value = row.interval_minutes
  events.value = []
  void run(async () => {})
}

function configure(row: Subscription, changes: { enabled: boolean; interval_minutes: number }) {
  void run(async () => {
    await request(`/external-sources/${row.id}`, 'PATCH', changes)
    notice.value = changes.enabled ? '定时同步已启用。' : '定时同步已暂停，历史版本可查。'
  })
}

function synchronize(row: Subscription) {
  void run(async () => {
    selected.value = row.id
    editingInterval.value = row.interval_minutes
    events.value = []
    await request(`/external-sources/${row.id}/sync`, 'POST')
    notice.value = '同步任务已排队。处理完成后会刷新记录。'
  })
}

onMounted(() => {
  void run(async () => {})
  timer = setInterval(() => { if (!busy.value) void refresh().catch(issue => { error.value = errorText(issue) }) }, 4000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="panel external-panel" aria-label="外部资料同步">
    <div class="panel-heading"><h3>外部资料同步</h3><button class="button secondary" type="button" :disabled="busy" @click="adding = !adding"><Plus :size="16" />{{ adding ? '收起添加表单' : '添加来源' }}</button></div>
    <p class="subtle-note">支持公开网页和飞书 Docx 文档。正文变化时生成新版本。定时关闭后仍可手动同步。</p>
    <p v-if="!available && !loading" class="subtle-note">飞书应用凭据待配置。公开网页可直接使用。</p>
    <p v-if="error" class="inline-warning" role="alert">{{ error }}</p>
    <p v-if="notice" role="status" class="subtle-note">{{ notice }} <button class="text-button" @click="emit('open-jobs')">查看任务</button></p>
    <form v-if="adding" class="external-form" @submit.prevent="register">
      <label>来源地址<input v-model="url" type="url" required maxlength="2000" placeholder="粘贴公开网页或飞书文档链接" /></label>
      <div class="external-fields">
        <label>归档分类<select v-model="category" required><option value="">请选择分类</option><option v-for="item in options" :key="item.id" :value="item.id">{{ item.name }}</option></select></label>
        <label>同步间隔（分钟）<input v-model.number="interval" type="number" min="15" max="10080" required /></label>
        <label class="inline-check"><input v-model="enabled" type="checkbox" />启用定时同步</label>
      </div>
      <p class="subtle-note">导入后将按当前 AI 设置处理资料，相关内容可能发送给已配置的模型平台。</p>
      <div class="external-fields"><button class="button primary" type="submit" :disabled="busy || !url || !category">保存来源</button></div>
    </form>
    <p v-if="loading" role="status">正在读取同步来源…</p>
    <p v-else-if="!subscriptions.length" class="empty-state compact">还没有同步来源。</p>
    <article v-for="row in subscriptions" :key="row.id" class="external-row">
      <div class="external-heading"><div><strong>{{ row.url }}</strong><small>{{ row.provider === 'feishu' ? '飞书文档' : '公开网页' }} · {{ row.enabled ? `每 ${row.interval_minutes} 分钟` : '定时暂停' }}<span v-if="row.last_attempt"> · {{ format(row.last_attempt) }}</span></small></div><span :class="['badge', ['missing', 'error'].includes(row.status) ? 'stale' : 'neutral']">{{ labels[row.status] || row.status }}</span></div>
      <div class="row-actions"><button type="button" :disabled="busy" @click="synchronize(row)"><RefreshCw :size="14" />立即同步</button>
        <button type="button" :disabled="busy" @click="configure(row, { enabled: !row.enabled, interval_minutes: row.interval_minutes })">{{ row.enabled ? '暂停定时' : '启用定时' }}</button>
        <button v-if="row.source_id" type="button" @click="emit('open-source', row.source_id)">查看当前原文</button>
        <button type="button" :aria-expanded="selected === row.id" @click="select(row)">{{ selected === row.id ? '收起记录' : '同步记录与设置' }}</button></div>
      <template v-if="selected === row.id">
        <form class="external-fields" @submit.prevent="configure(row, { enabled: row.enabled, interval_minutes: editingInterval || row.interval_minutes })">
          <label>调整间隔（分钟）<input v-model.number="editingInterval" type="number" min="15" max="10080" required /></label>
          <button class="button secondary small" type="submit" :disabled="busy">保存间隔</button>
        </form>
        <p v-if="!events.length" class="subtle-note">暂无已完成的同步记录。</p>
        <div v-for="item in events" :key="item.id" class="system-row"><strong>{{ labels[item.status] || item.status }}</strong><span>{{ item.detail }}</span><small>{{ format(item.created_at) }}</small><button v-if="item.version_id && row.source_id" class="text-button" type="button" @click="emit('open-source', row.source_id, item.version_id)">打开当时版本</button></div>
      </template>
    </article>
  </section>
</template>

<style scoped>
.external-panel { padding: 20px; }
.external-form, .external-row { display: grid; gap: 10px; padding: 14px 0; border-top: 1px solid var(--workspace-line); }
.external-form { margin-top: 14px; }
.external-fields, .external-heading { display: flex; flex-wrap: wrap; gap: 10px; align-items: end; }
.external-heading { justify-content: space-between; align-items: center; }
.external-heading strong { overflow-wrap: anywhere; }
.external-heading small { display: block; }
.external-form > label input { width: 100%; }
.external-fields input[type='number'] { width: 138px; }
</style>
