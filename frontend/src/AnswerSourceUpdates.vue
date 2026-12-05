<script setup lang="ts">
import { ref, watch } from 'vue'
import { request } from './api'
import type { Answer, CitationChange } from './types'

type Excerpt = { chunk_id: string; location: string; text: string }
type Comparison = Omit<CitationChange, 'citations'> & { old: Excerpt; current: Excerpt | null }
const props = defineProps<{ answer: Answer }>()
const emit = defineEmits<{ original: [sourceId: string, versionId: string, chunkId?: string]; reask: [] }>()
const comparison = ref<Comparison | null>(null)
const loading = ref<number | null>(null)
const error = ref('')
const reasonText = {
  new_version: '已有新版本', unavailable: '当前不可检索',
  category_changed: '已移到其他分类', needs_review: '检索范围或规则已变化',
}
let attempt = 0
watch(() => [props.answer.id, props.answer.source_changes], () => {
  attempt++
  comparison.value = null
  loading.value = null
  error.value = ''
})

function openOld(number: number) {
  const item = props.answer.evidence[number - 1]
  if (item) emit('original', item.source_id, item.version_id, item.chunk_id)
}

async function compare(number: number) {
  const id = ++attempt
  comparison.value = null
  loading.value = number
  error.value = ''
  try {
    const result = await request<Comparison>(`/answers/${props.answer.id}/citations/${number}/compare`)
    if (id === attempt) comparison.value = result
  } catch (failure) {
    if (id === attempt) error.value = failure instanceof Error ? failure.message : '无法读取版本对比。'
  } finally {
    if (id === attempt) loading.value = null
  }
}
</script>

<template>
  <div v-if="answer.source_changes?.length" class="source-updates">
    <details>
      <summary>{{ ['verified', 'local_sensitive'].includes(answer.answer_state || '') ? '引用来源已变化' : '检索证据来源已变化' }}（{{ answer.source_changes.length }}）</summary>
      <ul>
        <li v-for="item in answer.source_changes" :key="`${item.source_id}-${item.old_version_id}`">
          <strong>{{ item.title }}</strong> · {{ reasonText[item.reason] }}
          <span> · v{{ item.old_version }}<template v-if="item.reason === 'new_version'"> → v{{ item.current_version }}</template></span>
          <div class="ask-actions">
            <template v-for="number in item.citations" :key="number">
              <button type="button" class="text-button" @click="openOld(number)">查看旧版 [{{ number }}]</button>
              <button v-if="item.reason === 'new_version'" type="button" class="text-button" :disabled="loading !== null" @click="compare(number)">对比版本 [{{ number }}]</button>
            </template>
          </div>
        </li>
      </ul>
      <p v-if="loading !== null" role="status">正在定位新版本片段…</p>
      <p v-if="error" role="alert">{{ error }}</p>
      <div v-if="comparison" class="source-version-grid" aria-live="polite">
        <article>
          <strong>原引用 · v{{ comparison.old_version }} · {{ comparison.old.location }}</strong>
          <p>{{ comparison.old.text }}</p>
        </article>
        <article>
          <strong>当前版本 · v{{ comparison.current_version }}<template v-if="comparison.current"> · {{ comparison.current.location }}</template></strong>
          <p v-if="comparison.current">{{ comparison.current.text }}</p>
          <p v-else>未能可靠定位对应片段，请查看新版原文。</p>
          <button v-if="comparison.current_version_id" type="button" class="text-button" @click="emit('original', comparison.source_id, comparison.current_version_id, comparison.current?.chunk_id)">打开当前版本</button>
        </article>
      </div>
    </details>
    <button type="button" class="text-button" @click="emit('reask')">带回原问题</button>
  </div>
</template>

<style scoped>
.source-updates { padding: .65rem .8rem; margin: .5rem 0 .8rem; border: 1px solid var(--line); border-radius: .65rem; }
.source-updates summary { cursor: pointer; font-weight: 600; }
.source-updates ul { padding-inline-start: 1.35rem; margin: .5rem 0; }
.source-updates li { margin-block: .35rem; overflow-wrap: anywhere; }
.source-version-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr)); gap: .75rem; }
.source-version-grid article { padding: .7rem; border: 1px solid var(--line); border-radius: .5rem; min-width: 0; }
.source-version-grid p { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 19rem; overflow: auto; }
</style>
