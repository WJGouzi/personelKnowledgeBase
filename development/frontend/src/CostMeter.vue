<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { RefreshCw } from 'lucide-vue-next'
import { request } from './api'
import { billingPurpose, bucketLabels, costsLabel, money, numberLabel } from './billing'
import type { Currency, TokenBucket, UsageTotals } from './billing'
import type { Connection, Model } from './types'

type RateField = Exclude<TokenBucket, 'unclassified'> | 'per_request'
type Rate = { currency: Currency } & Record<RateField, string | null>
type Settings = {
  revision: number; rates: Record<string, Rate>; currency: Currency
  daily_limit: string | null; monthly_limit: string | null; warning_percent: number
}
type Budget = { period: 'day' | 'month'; currency: Currency; status: 'disabled' | 'reached' | 'warning' | 'normal'
  amount: string; limit: string | null; percent: number | null }
type Ledger = {
  today: UsageTotals; month: UsageTotals; budgets: Budget[]; days: (UsageTotals & { date: string })[]
  models: (UsageTotals & { id: string; label: string })[]; purposes: (UsageTotals & { label: string })[]
  recent: { id: string; created_at: string; model_name: string; purpose: string; status_code: number
    cost: { currency: Currency; amount: string | null; missing: string[] } | null }[]
}
const props = defineProps<{ models: Model[]; connections: Connection[] }>()
const form = ref<Settings | null>(null)
const ledger = ref<Ledger | null>(null)
const modelId = ref('')
const rate = computed(() => form.value?.rates[modelId.value])
const busy = ref(false)
const error = ref('')
const saved = ref('')
const timeFormat = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })
const rateLabels: Record<RateField, string> = { input: '普通输入', cache_read: '缓存读取', cache_write: '缓存写入', output: '输出', per_request: '每次调用费用' }
const statuses = { disabled: '未设置', reached: '已达预算', warning: '接近预算', normal: '在预算内' }
const selectedCurrency = computed(() => form.value?.currency || 'CNY')
const dailyChart = computed(() => {
  const rows = ledger.value?.days || []
  const largest = Math.max(0, ...rows.map(row => Number(row.amounts[selectedCurrency.value] || 0)))
  return rows.map(row => ({ date: row.date, amount: row.amounts[selectedCurrency.value] || '0',
    percent: largest ? Number(row.amounts[selectedCurrency.value] || 0) / largest * 100 : 0 }))
})

function modelLabel(model: Model) {
  return `${model.name} · ${props.connections.find(item => item.id === model.connection_id)?.name || '平台'}`
}

async function busyAction(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  saved.value = ''
  try { await action() } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '费用数据暂不可用。'
  } finally { busy.value = false }
}

function load() {
  void busyAction(async () => {
    const [settings, totals] = await Promise.all([request<Settings>('/costs/settings'), request<Ledger>('/costs')])
    form.value = settings
    ledger.value = totals
  })
}

function addRate() {
  if (!form.value || !modelId.value) return
  form.value.rates[modelId.value] = { currency: form.value.currency, input: null, cache_read: null, cache_write: null, output: null, per_request: null }
}

function save() {
  if (!form.value) return
  const rates = Object.fromEntries(Object.entries(form.value.rates).map(([id, row]) => [id, {
    currency: row.currency, ...Object.fromEntries(Object.keys(rateLabels).map(key => [key, row[key as RateField] || null])),
  }]))
  const payload = { ...form.value, rates, daily_limit: form.value.daily_limit || null, monthly_limit: form.value.monthly_limit || null }
  void busyAction(async () => {
    form.value = await request<Settings>('/costs/settings', 'PUT', payload)
    ledger.value = await request<Ledger>('/costs')
    saved.value = '计费设置已保存。'
  })
}
onMounted(load)
</script>

<template>
  <div class="cost-center">
    <p v-if="error" class="inline-warning" role="alert">{{ error }} <button class="text-button" @click="load">重新读取</button></p>
    <p v-if="saved || (busy && !ledger)" class="subtle-note" role="status">{{ saved || '正在读取模型账目…' }}</p>
    <template v-if="ledger && form">
      <section class="panel">
        <div class="panel-heading"><h2>费用概览</h2><button type="button" class="button secondary small" :disabled="busy" @click="load"><RefreshCw :size="15" />刷新账目</button></div>
        <p class="subtle-note">按北京时间统计平台上报的用量与调用时配置的单价。费用为估算，以平台账单为准。</p>
        <div class="cost-stats">
          <article v-for="(block, index) in [ledger.today, ledger.month]" :key="index"><small>{{ index ? '本月已估算' : '今日已估算' }}</small>
            <strong>{{ costsLabel(block.amounts) }}</strong><span>{{ block.calls }} 次调用 · {{ block.unpriced }} 次尚无法完整估价</span>
          </article>
        </div>
        <div class="budget-grid">
          <article v-for="budget in ledger.budgets" :key="budget.period">
            <div><strong>{{ budget.period === 'day' ? '日预算' : '月预算' }}</strong> <span>{{ statuses[budget.status] }}</span></div>
            <progress v-if="budget.limit !== null" :value="Math.min(budget.percent ?? 100, 100)" max="100" :aria-label="budget.period === 'day' ? '日预算进度' : '月预算进度'" />
            <small v-if="budget.limit !== null">{{ money(budget.amount, budget.currency) }} / {{ money(budget.limit, budget.currency) }}</small>
          </article>
        </div>
      </section>

      <section class="panel">
        <h2>预算与模型单价</h2>
        <form class="pricing-form" @submit.prevent="save">
          <div class="pricing-grid">
            <label>预算币种<select v-model="form.currency"><option>CNY</option><option>USD</option></select></label>
            <label>日预算（选填）<input v-model="form.daily_limit" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,6})?" placeholder="例如 10" /></label>
            <label>月预算（选填）<input v-model="form.monthly_limit" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,6})?" placeholder="例如 100" /></label>
            <label>提醒阈值（%）<input v-model.number="form.warning_percent" type="number" min="1" max="100" required /></label>
          </div>
          <p class="subtle-note">预算用于提醒。不同币种分别汇总。</p>
          <div class="ask-actions">
            <label>模型<select v-model="modelId"><option value="">选择模型</option><option v-for="model in models" :key="model.id" :value="model.id">{{ modelLabel(model) }}{{ form.rates[model.id] ? ' · 已配置' : '' }}</option></select></label>
            <button v-if="modelId && !rate" type="button" class="button secondary small" :disabled="busy" @click="addRate">添加单价</button>
          </div>
          <template v-if="rate">
            <div class="pricing-grid">
              <label>单价币种<select v-model="rate.currency"><option>CNY</option><option>USD</option></select></label>
              <label v-for="(label, key) in rateLabels" :key="key">{{ label }}{{ key === 'per_request' ? '' : ' / 百万 Token' }}<input v-model="rate[key]" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,6})?" placeholder="留空表示未知" /></label>
            </div>
            <button type="button" class="text-button" @click="delete form.rates[modelId]">清除该模型单价</button>
          </template>
          <div class="ask-actions"><button class="button primary small" :disabled="busy" type="submit">保存计费设置</button></div>
        </form>
      </section>

      <section v-if="ledger.month.calls" class="panel">
        <h2>本月用量</h2>
        <dl class="cost-stats token-stats"><div v-for="(label, key) in bucketLabels" :key="key"><dt>{{ label }}</dt><dd>{{ numberLabel(ledger.month.tokens[key]) }}</dd></div></dl>
        <p v-if="ledger.month.unreported" class="subtle-note">{{ ledger.month.unreported }} 次调用的平台响应没有可用的 Token 统计。</p>
        <details v-if="dailyChart.some(row => row.percent)" class="cost-details"><summary>查看 {{ selectedCurrency }} 每日费用</summary>
          <ol class="cost-chart"><li v-for="row in dailyChart" :key="row.date"><span>{{ row.date.slice(5) }}</span>
            <span class="cost-bar" aria-hidden="true"><i :style="{ width: row.percent + '%' }"></i></span>
            <span>{{ money(row.amount, selectedCurrency) }}</span></li></ol>
        </details>
        <div class="usage-groups">
          <details class="cost-details"><summary>按模型查看</summary><ul><li v-for="row in ledger.models" :key="row.id"><strong>{{ row.label }}</strong><span>{{ row.calls }} 次 · {{ costsLabel(row.amounts) }}</span></li></ul></details>
          <details class="cost-details"><summary>按用途查看</summary><ul><li v-for="row in ledger.purposes" :key="row.label"><strong>{{ billingPurpose[row.label] || row.label }}</strong><span>{{ row.calls }} 次 · {{ costsLabel(row.amounts) }}</span></li></ul></details>
        </div>
        <details class="cost-details"><summary>本月最近调用</summary>
          <div class="cost-table"><table><thead><tr><th>北京时间</th><th>模型和用途</th><th>状态</th><th>已估算费用</th></tr></thead>
            <tbody><tr v-for="row in ledger.recent" :key="row.id"><td>{{ timeFormat.format(new Date(row.created_at)) }}</td><td>{{ row.model_name }} · {{ billingPurpose[row.purpose] || row.purpose }}</td><td>{{ row.status_code || '未取得响应' }}</td><td>{{ row.cost?.amount != null ? money(row.cost.amount, row.cost.currency) + (row.cost.missing.length ? '（部分）' : '') : '未知' }}</td></tr></tbody></table></div>
        </details>
      </section>
    </template>
  </div>
</template>

<style scoped>
.cost-center, .pricing-form { display: grid; gap: 14px; }
.cost-center h2 { font-size: 1rem; margin: 0 0 8px; }
.cost-stats, .budget-grid, .pricing-grid, .usage-groups { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(100%,11rem),1fr)); gap: 10px; }
.cost-stats article, .budget-grid article, .token-stats div { display: grid; gap: 5px; padding: .75rem; border: 1px solid var(--line); border-radius: .5rem; min-width: 0; }
.cost-stats article strong { font-size: 1.25rem; overflow-wrap: anywhere; }
.cost-stats span, .cost-stats small, .budget-grid span { color: var(--workspace-muted); }
.budget-grid { margin-top: 10px; }
.budget-grid progress { width: 100%; accent-color: var(--workspace-accent); }
.pricing-form label { display: grid; gap: 5px; min-width: 0; }
.pricing-form input, .pricing-form select { min-width: 0; max-width: 100%; }
.token-stats dd { margin: 0; font-weight: 600; }
.cost-details { margin-top: 10px; }
.cost-details summary { cursor: pointer; }
.cost-details ul { padding-inline-start: 17px; }
.cost-details li span { margin-inline-start: 8px; }
.cost-chart { display: grid; gap: 4px; list-style: none; padding: 0; }
.cost-chart li { display: grid; grid-template-columns: 3rem minmax(3rem, 1fr) auto; align-items: center; min-width: 0; }
.cost-bar { height: .5rem; background: var(--workspace-hover); border-radius: 4px; overflow: hidden; }
.cost-bar i { display: block; height: 100%; background: var(--workspace-accent); }
.cost-table { overflow-x: auto; }
</style>
