<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Search } from 'lucide-vue-next'
import { request } from './api'
import type { GlobalSearchHit, GlobalSearchKind } from './types'

const emit = defineEmits<{ select: [kind: GlobalSearchKind, hit: GlobalSearchHit] }>()
const groups = { files: '资料', chunks: '原文', notes: '笔记', answers: '历史问题' }
const query = ref('')
const kind = ref<GlobalSearchKind | 'all'>('all')
const results = ref<Partial<Record<GlobalSearchKind, GlobalSearchHit[]>>>({})
const loading = ref(false)
const error = ref('')
const retry = ref(0)
const root = ref<HTMLElement | null>(null)
const hasHits = computed(() => Object.values(results.value).some(items => items.length))

watch([query, kind, retry], ([input, filter], _, onCleanup) => {
  const text = input.trim()
  error.value = ''
  results.value = {}
  loading.value = Boolean(text)
  if (!text) return
  const controller = new AbortController()
  const timer = setTimeout(async () => {
    try {
      const search = new URLSearchParams({ q: text, kind: filter })
      const matches = await request<typeof results.value>(`/global-search?${search}`, 'GET', undefined, controller.signal)
      if (!controller.signal.aborted) results.value = matches
    } catch (failure) {
      if (!controller.signal.aborted) error.value = failure instanceof Error ? failure.message : '搜索未完成。'
    } finally {
      if (!controller.signal.aborted) loading.value = false
    }
  }, 180)
  onCleanup(() => { clearTimeout(timer); controller.abort() })
})

function moveSelection(event: KeyboardEvent) {
  if (event.isComposing || !['ArrowDown', 'ArrowUp', 'Enter'].includes(event.key)) return
  const items = Array.from(root.value?.querySelectorAll<HTMLButtonElement>('button[data-search-result]') || [])
  if (!items.length) return
  const index = items.findIndex(item => item === document.activeElement)
  if (event.key === 'Enter') {
    if (event.target instanceof HTMLInputElement) {
      event.preventDefault()
      items[0].click()
    }
    return
  }
  if (!(event.target instanceof HTMLInputElement) && index < 0) return
  event.preventDefault()
  if (event.key === 'ArrowUp' && index <= 0) root.value?.querySelector('input')?.focus()
  else items[Math.min(items.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1))]?.focus()
}

function highlight(text: string) {
  const term = query.value.trim()
  if (!term) return [text]
  return text.split(new RegExp(`(${term.replace(/[.*+?^$()|[\]{}\\]/g, '\\$&')})`, 'ig'))
}
</script>

<template>
  <section ref="root" class="global-search" @keydown="moveSelection">
    <h2>全局搜索</h2>
    <label class="search-field"><Search :size="18" /><input v-model="query" type="search" data-global-search
      aria-label="搜索整个知识库" maxlength="120" placeholder="输入资料名、原文词句或历史问题" /></label>
    <div class="search-filters" role="group" aria-label="结果类型">
      <button type="button" class="button secondary small" :aria-pressed="kind === 'all'" @click="kind = 'all'">全部</button>
      <button v-for="(label, key) in groups" :key="key" type="button" class="button secondary small"
        :aria-pressed="kind === key" @click="kind = key">{{ label }}</button>
    </div>
    <p v-if="loading" class="subtle-note" role="status">正在搜索…</p>
    <p v-else-if="error" class="inline-warning" role="alert">{{ error }} <button class="text-button" @click="retry++">重试</button></p>
    <p v-else-if="query.trim() && !hasHits" class="subtle-note" role="status">没有找到匹配项，试试更短的词句。</p>
    <div v-if="hasHits" class="search-results" aria-label="搜索结果">
      <template v-for="(label, key) in groups" :key="key">
        <section v-if="results[key]?.length" :aria-label="label">
          <div class="panel-heading"><h3>{{ label }}</h3><button v-if="kind === 'all' && results[key]?.length === 8" class="text-button" @click="kind = key">筛选{{ label }}</button></div>
          <ul>
            <li v-for="hit in results[key]" :key="hit.id">
              <button type="button" class="global-hit" data-search-result @click="emit('select', key, hit)">
                <strong><template v-for="(part, i) in highlight(hit.title)" :key="i"><mark v-if="i % 2">{{ part }}</mark><template v-else>{{ part }}</template></template></strong>
                <small v-if="hit.detail || hit.unavailable">{{ hit.detail }}{{ hit.unavailable ? ' · 当前不可检索' : '' }}</small>
                <span v-if="hit.snippet"><template v-for="(part, i) in highlight(hit.snippet)" :key="i"><mark v-if="i % 2">{{ part }}</mark><template v-else>{{ part }}</template></template></span>
              </button>
            </li>
          </ul>
        </section>
      </template>
    </div>
  </section>
</template>

<style scoped>
.global-search { display: grid; gap: 12px; }
.global-search .search-field { align-items: center; display: flex; border: 1px solid var(--workspace-line); }
.global-search input { width: 100%; border: 0; }
.search-filters { display: flex; flex-wrap: wrap; gap: 6px; }
.search-filters [aria-pressed="true"] { background: var(--workspace-accent-soft); color: var(--workspace-accent); }
.search-results { max-height: 52dvh; overflow: auto; overscroll-behavior: contain; padding-inline: 2px 8px; }
.search-results ul { display: grid; gap: 4px; list-style: none; margin: 4px 0 14px; padding: 0; }
.global-hit { display: grid; gap: 3px; width: 100%; padding: 9px 10px; text-align: start; overflow-wrap: anywhere; background: var(--workspace-surface); border: 1px solid var(--workspace-line); border-radius: 6px; }
.global-hit:hover, .global-hit:focus-visible { background: var(--workspace-hover); }
.global-hit small, .global-hit span { color: var(--workspace-muted); }
.global-hit mark { background: #ffe784; color: #302705; }
</style>
