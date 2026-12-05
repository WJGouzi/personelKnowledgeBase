<script setup lang="ts">
import type { SearchDiagnosis } from './types'

defineProps<{
  diagnosis?: SearchDiagnosis | null
  narrowed: boolean
  canUseKeywords: boolean
  evidenceCount: number
}>()
const emit = defineEmits<{ edit: []; keywords: []; broaden: []; evidence: []; jobs: [sourceId: string]; sources: [] }>()
const issueLabels = { processing: '正在处理', failed: '处理失败', unavailable: '当前不可检索' }
</script>

<template>
  <div class="search-recovery">
    <p v-if="evidenceCount">找到了 {{ evidenceCount }} 个相关原文片段，可以先核对原文或把问题改得更具体。</p>
    <p v-else-if="diagnosis && !diagnosis.searchable_sources">这次范围内没有可检索的原文。</p>
    <p v-else-if="diagnosis && !diagnosis.has_keywords">可试试资料里出现的设备名、条款或日期。</p>
    <p v-else-if="diagnosis">已在 {{ diagnosis.searchable_sources }} 份可检索资料中查找。可试试更短的关键词或资料里的原词。</p>
    <p v-else>可换一个关键词，或检查资料是否已导入。</p>
    <p v-if="diagnosis?.named_scope">问题里包含资料名称。若想查找其他资料，可先去掉名称。</p>
    <ul v-if="diagnosis?.issues.length">
      <li v-for="item in diagnosis.issues" :key="item.id">
        <span>{{ item.title }} · {{ issueLabels[item.state] }}</span>
        <button v-if="item.state !== 'unavailable'" type="button" class="text-button" @click="emit('jobs', item.id)">查看处理进度</button>
      </li>
    </ul>
    <p v-if="diagnosis && diagnosis.issue_count > diagnosis.issues.length">另有 {{ diagnosis.issue_count - diagnosis.issues.length }} 份资料待检查。</p>
    <div class="ask-actions">
      <button v-if="evidenceCount" type="button" class="button secondary small" @click="emit('evidence')">核对相关原文</button>
      <button type="button" class="button secondary small" @click="emit('edit')">修改关键词</button>
      <button v-if="canUseKeywords" type="button" class="button secondary small" @click="emit('keywords')">用关键词查原文</button>
      <button v-if="narrowed" type="button" class="button secondary small" @click="emit('broaden')">在全部分类查原文</button>
      <button v-if="!evidenceCount" type="button" class="button secondary small" @click="emit('sources')">查看资料管理</button>
    </div>
  </div>
</template>

<style scoped>
.search-recovery { width: 100%; text-align: start; overflow-wrap: anywhere; }
.search-recovery ul { padding-inline-start: 1.3rem; }
.search-recovery li button { margin-inline-start: .5rem; }
</style>
