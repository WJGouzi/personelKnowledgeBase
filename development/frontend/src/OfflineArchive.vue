<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ArrowDownToLine, Search } from 'lucide-vue-next'
import { request } from './api'
import type { Category, Wiki } from './types'

type Note = Pick<Wiki, 'id' | 'title' | 'status' | 'revision' | 'category_id'>
type Catalog = { items: Note[]; page: number; pages: number; total: number }
const props = defineProps<{ categories: Category[]; initialNote?: Note | null }>()
const category = ref('')
const query = ref('')
const catalog = ref<Catalog | null>(null)
const selected = ref<Record<string, Note>>({})
const error = ref('')
const loading = ref(false)
const downloading = ref(false)
const notice = ref('')
const selections = computed(() => Object.values(selected.value))
const shown = computed(() => catalog.value?.items || [])
const allShownSelected = computed(() => shown.value.length > 0 && shown.value.every(row => Boolean(selected.value[row.id])))
const labels: Record<string, string> = { published: '已审核', compiled: '自动整理', draft: '草稿', stale: '待核验' }
let loadId = 0
const categoryName = (id: string | null) => props.categories.find(item => item.id === id)?.name || '未分类'

async function load(page = 1) {
  const task = ++loadId
  loading.value = true
  error.value = ''
  const parameters = new URLSearchParams({ q: query.value.trim(), page: String(page) })
  if (category.value) parameters.set('category_id', category.value)
  try {
    const rows = await request<Catalog>(`/wiki/offline/catalog?${parameters}`)
    if (task === loadId) catalog.value = rows
  } catch (failure) {
    if (task === loadId) error.value = failure instanceof Error ? failure.message : '无法读取笔记目录。'
  } finally {
    if (task === loadId) loading.value = false
  }
}

watch(category, () => load())

function select(note: Note, checked: boolean) {
  if (checked) selected.value[note.id] = note
  else delete selected.value[note.id]
  notice.value = ''
}

function togglePage() {
  const checked = !allShownSelected.value
  for (const note of shown.value) select(note, checked)
}

async function download() {
  if (downloading.value || !selections.value.length) return
  downloading.value = true
  error.value = ''
  notice.value = ''
  try {
    const notes = selections.value.map(({ id, revision }) => ({ id, revision }))
    const response = await fetch('/api/wiki/offline/export', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ notes }),
    })
    if (!response.ok) {
      const detail = await response.json().catch(() => null)
      throw new Error(typeof detail?.detail === 'string' ? detail.detail : '无法生成离线归档。')
    }
    const url = URL.createObjectURL(await response.blob())
    const anchor = document.createElement('a')
    const filename = response.headers.get('Content-Disposition')?.match(/filename="([\w.-]+\.zip)"/i)
    anchor.download = filename?.[1] || 'knowledge-wiki.zip'
    anchor.href = url
    anchor.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 10000)
    notice.value = `已生成包含 ${notes.length} 篇笔记的归档。解压后打开 index.html。`
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '下载未完成。'
  } finally {
    downloading.value = false
  }
}
onMounted(() => {
  if (props.initialNote) {
    selected.value[props.initialNote.id] = props.initialNote
    query.value = props.initialNote.title
  }
  void load()
})
</script>

<template>
  <div class="offline-archive">
    <section class="panel export-box">
      <div class="panel-heading"><div><h2>选择要归档的笔记</h2><p>压缩包包含网页版笔记、已选笔记之间的链接和引用的原文片段。</p></div>
        <button type="button" class="button primary" :disabled="downloading || !selections.length" @click="download"><ArrowDownToLine :size="17" />{{ downloading ? '正在生成…' : '生成离线 ZIP' }}</button>
      </div>
      <form class="archive-tools" @submit.prevent="load()">
        <label>分类<select v-model="category"><option value="">全部分类</option><option v-for="item in categories" :key="item.id" :value="item.id">{{ item.name }}</option></select></label>
        <label>按标题查找<input v-model="query" type="search" maxlength="180" placeholder="输入标题关键词" /></label>
        <button type="submit" class="button secondary"><Search :size="16" />查找</button>
      </form>
      <div class="archive-selection">
        <strong>已选 {{ selections.length }} 篇</strong>
        <button v-if="shown.length" type="button" class="text-button" :disabled="loading" @click="togglePage">{{ allShownSelected ? '取消本页全选' : '全选本页' }}</button>
        <button v-if="selections.length" type="button" class="text-button" @click="selected = {}">清空选择</button>
        <span v-if="selections.some(row => row.status !== 'published')" class="subtle-note">选择中含自动整理、草稿或待核验笔记。</span>
      </div>
      <p v-if="notice" role="status" class="subtle-note">{{ notice }}</p>
      <p v-if="error" role="alert" class="inline-warning">{{ error }} <button type="button" class="text-button" @click="load(catalog?.page)">刷新笔记</button></p>
      <p v-if="loading" role="status" class="subtle-note">正在读取笔记…</p>
      <ul v-else-if="shown.length" class="archive-list">
        <li v-for="note in shown" :key="note.id"><label><input type="checkbox" :checked="Boolean(selected[note.id])"
          @change="select(note, ($event.target as HTMLInputElement).checked)" />
          <span><strong>{{ note.title }}</strong><small>{{ categoryName(note.category_id) }} · {{ labels[note.status] || '待核验' }} · 修订 {{ note.revision }}</small></span>
        </label></li>
      </ul>
      <p v-else-if="!error" class="subtle-note">当前范围没有匹配的笔记。</p>
      <div v-if="catalog && catalog.pages > 1" class="archive-selection">
        <span>第 {{ catalog.page }} / {{ catalog.pages }} 页 · 共 {{ catalog.total }} 篇</span>
        <button type="button" class="button secondary small" :disabled="loading || catalog.page <= 1" @click="load(catalog.page - 1)">上一页</button>
        <button type="button" class="button secondary small" :disabled="loading || catalog.page >= catalog.pages" @click="load(catalog.page + 1)">下一页</button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.export-box { display: grid; gap: 14px; }
.export-box h2 { margin: 0 0 4px; font-size: 1.15rem; }
.export-box p { margin: 0; }
.archive-tools, .archive-selection { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; }
.archive-tools label { display: grid; gap: .25rem; }
.archive-list { list-style: none; padding: 0; margin: 0; display: grid; gap: 5px; }
.archive-list label { display: flex; align-items: flex-start; gap: 10px; border: 1px solid var(--line); border-radius: .45rem; padding: .55rem; }
.archive-list label span { display: grid; gap: 2px; overflow-wrap: anywhere; }
.archive-list small { color: var(--workspace-muted); }
</style>
