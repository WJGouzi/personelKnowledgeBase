<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { request } from './api'

type Table = { sheet: string; sheets: string[]; page: number; has_more: boolean; headers: string[]; rows: string[][] }
type Stats = { scanned: number; truncated: boolean; numeric: number; blank: number; non_numeric: number
  sum: string | null; mean: string | null; min: string | null; max: string | null }
const props = defineProps<{ versionId: string }>()
const table = ref<Table | null>(null)
const sheet = ref('')
const column = ref<number | null>(null)
const stats = ref<Stats | null>(null)
const busy = ref(false)
const error = ref('')
const base = `/versions/${encodeURIComponent(props.versionId)}/table`

async function load(page = 1) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const data = await request<Table>(`${base}?${new URLSearchParams({ sheet: sheet.value, page: String(page) })}`)
    table.value = data
    sheet.value = data.sheet
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '无法读取工作表。'
  } finally { busy.value = false }
}

async function calculate() {
  if (busy.value || !column.value) return
  busy.value = true
  stats.value = null
  error.value = ''
  try {
    stats.value = await request<Stats>(`${base}?${new URLSearchParams({ sheet: sheet.value, column: String(column.value) })}`)
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '无法完成统计。'
  } finally { busy.value = false }
}
onMounted(() => load())
</script>

<template>
  <section class="table-inspector" aria-label="表格预览" :aria-busy="busy">
    <p v-if="busy" class="subtle-note" role="status">正在读取表格…</p>
    <p v-if="error" class="inline-warning" role="alert">{{ error }} <button class="text-button" @click="load(table?.page)">重新读取</button></p>
    <template v-if="table">
      <div class="ask-actions">
        <label v-if="table.sheets.length > 1">工作表<select v-model="sheet" :disabled="busy" @change="column = null; stats = null; load()"><option v-for="name in table.sheets" :key="name">{{ name }}</option></select></label>
        <label v-if="table.headers.length">统计列<select v-model="column" :disabled="busy" @change="stats = null"><option :value="null">请选择列</option><option v-for="(header, index) in table.headers" :key="index" :value="index + 1">{{ index + 1 }} · {{ header }}</option></select></label>
        <button v-if="table.headers.length" class="button secondary small" type="button" :disabled="!column || busy" @click="calculate">计算统计</button>
      </div>
      <p class="subtle-note">首行用作表头，预览前 40 列。列统计只计算数值，排除空白、文本和公式。</p>
      <div v-if="stats" class="stats-summary" role="status">
        <strong>{{ stats.truncated ? '前 ' : '' }}{{ stats.scanned }} 行 · {{ stats.numeric }} 个数值 · {{ stats.blank }} 个空白 · {{ stats.non_numeric }} 个文本或公式</strong>
        <dl v-if="stats.numeric"><div><dt>合计</dt><dd>{{ stats.sum }}</dd></div><div><dt>平均</dt><dd>{{ stats.mean }}</dd></div><div><dt>最小</dt><dd>{{ stats.min }}</dd></div><div><dt>最大</dt><dd>{{ stats.max }}</dd></div></dl>
      </div>
      <div v-if="table.headers.length" class="table-scroll">
        <table><thead><tr><th scope="col">行</th><th v-for="(header, index) in table.headers" :key="index" scope="col">{{ header }}</th></tr></thead>
          <tbody><tr v-for="(row, index) in table.rows" :key="index"><th scope="row">{{ (table.page - 1) * 30 + index + 2 }}</th><td v-for="(value, col) in row" :key="col">{{ value }}</td></tr></tbody>
        </table>
      </div>
      <p v-else class="subtle-note">当前工作表没有可显示的内容。</p>
      <div v-if="table.page > 1 || table.has_more" class="ask-actions">
        <button type="button" class="button secondary small" :disabled="busy || table.page <= 1" @click="load(table.page - 1)">上一页</button>
        <span>第 {{ table.page }} 页</span><button type="button" class="button secondary small" :disabled="busy || !table.has_more" @click="load(table.page + 1)">下一页</button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.table-inspector { display: grid; gap: 10px; padding: 12px 0; }
.table-inspector label { display: grid; gap: 5px; }
.table-inspector select { max-width: min(55vw, 24rem); }
.table-scroll { overflow-x: auto; }
.table-scroll td { min-width: 4rem; max-width: 20rem; white-space: normal; overflow-wrap: anywhere; }
.stats-summary { padding: .7rem; border: 1px solid var(--line); border-radius: .5rem; }
.stats-summary dl { display: flex; flex-wrap: wrap; gap: .6rem 1.2rem; }
.stats-summary dd { margin: 0; overflow-wrap: anywhere; }
</style>
