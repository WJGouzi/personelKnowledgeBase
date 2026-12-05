export type Currency = 'CNY' | 'USD'
export type TokenBucket = 'input' | 'cache_read' | 'cache_write' | 'output' | 'unclassified'
export type Amounts = Partial<Record<Currency, string>>

export interface UsageTotals {
  calls: number
  unpriced: number
  unreported: number
  amounts: Amounts
  tokens: Record<TokenBucket, number>
}

export const billingPurpose: Record<string, string> = {
  chat: '问答', wiki: '知识整理', compare: '资料比较', embedding: '向量化', rerank: '重排序', unknown: '未标记',
}

export const bucketLabels: Record<TokenBucket, string> = {
  input: '普通输入', cache_read: '缓存读取', cache_write: '缓存写入', output: '输出', unclassified: '未分类',
}

export const numberLabel = (value: number) => new Intl.NumberFormat('zh-CN').format(value)

export function money(value: string | number, currency: Currency) {
  return new Intl.NumberFormat('zh-CN', {
    style: 'currency', currency, minimumFractionDigits: 2, maximumFractionDigits: 10,
  }).format(Number(value))
}

export function costsLabel(amounts: Amounts) {
  return Object.entries(amounts).map(([currency, val]) => money(val, currency as Currency)).join(' / ') || '暂无可估算费用'
}
