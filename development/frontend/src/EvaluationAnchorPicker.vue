<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { request } from './api'

type Fragment = { chunk_id: string; location: string; text: string }
type Page = { items: Fragment[]; has_more: boolean }
const props = defineProps<{ sourceId: string; versionId: string }>()
const emit = defineEmits<{
  choose: [location: string, chunkId: string | null]; original: [sourceId: string, versionId: string, chunkId: string]; close: []
}>()
const query = ref('')
const term = ref('')
const page = ref<Page | null>(null)
const offset = ref(0)
const loading = ref(false)
const error = ref('')

async function load(start = 0) {
  if (loading.value) return
  loading.value = true
  error.value = ''
  const parameters = new URLSearchParams({ q: term.value, offset: String(start) })
  try {
    page.value = await request<Page>(`/evaluation/targets/${props.sourceId}/${props.versionId}?${parameters}`)
    offset.value = start
  } catch (failure) { error.value = failure instanceof Error ? failure.message : '无法加载原文片段。' }
  finally { loading.value = false }
}
onMounted(() => load())
</script>

<template>
  <section class="anchor-picker" aria-label="选择预期位置">
    <div class="panel-heading"><h4>选择预期位置</h4><button type="button" class="text-button" @click="emit('close')">关闭选取</button></div>
    <div class="ask-actions">
      <label>页码或原文关键词<input v-model="query" maxlength="120" @keydown.enter.prevent="term = query; load()" /></label>
      <button type="button" class="button secondary small" :disabled="loading" @click="term = query; load()">查找位置</button>
    </div>
    <p v-if="loading" role="status">正在读取原文片段…</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="page && !page.items.length && !loading">这个版本没有符合条件的位置。</p>
    <ul v-if="page?.items.length">
      <li v-for="item in page.items" :key="item.chunk_id">
        <strong>{{ item.location }}</strong>
        <p>{{ item.text }}</p>
        <div class="ask-actions">
          <button type="button" class="text-button" @click="emit('original', sourceId, versionId, item.chunk_id)">定位原文</button>
          <button type="button" class="text-button" @click="emit('choose', item.location, null)">选整个位置</button>
          <button type="button" class="text-button" @click="emit('choose', item.location, item.chunk_id)">选此片段</button>
        </div>
      </li>
    </ul>
    <div v-if="offset || page?.has_more" class="ask-actions">
      <button type="button" class="text-button" :disabled="loading || !offset" @click="load(offset - 12)">上一页</button>
      <button type="button" class="text-button" :disabled="loading || !page?.has_more" @click="load(offset + 12)">下一页</button>
    </div>
  </section>
</template>

<style scoped>
.anchor-picker { padding: .75rem; border: 1px solid var(--line); border-radius: .6rem; }
.anchor-picker ul { list-style: none; padding: 0; }
.anchor-picker li { padding: .55rem 0; border-bottom: 1px solid var(--line); }
.anchor-picker p { white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
