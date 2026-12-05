<script setup lang="ts">
import type { Answer } from './types'

defineProps<{
  items: Answer[]
  state: 'loading' | 'ready' | 'error'
  activeId: string
  selectionError: string
  disabled: boolean
}>()

const emit = defineEmits<{
  select: [item: Answer]
  retry: []
}>()
</script>

<template>
  <aside class="chat-history" aria-label="历史记录">
    <h2>历史记录</h2>
    <p v-if="selectionError" class="chat-history-note" role="alert">{{ selectionError }}</p>
    <p v-if="state === 'loading'" class="chat-history-note" role="status">正在读取历史问答…</p>
    <div v-else-if="state === 'error'" class="chat-history-note">
      <p role="alert">暂时无法读取历史问答。</p>
      <button type="button" class="text-button" :disabled="disabled" @click="emit('retry')">重新加载</button>
    </div>
    <p v-else-if="!items.length" class="chat-history-note">暂无历史问答</p>
    <ul v-if="items.length" class="chat-history-list" aria-label="历史问题">
      <li v-for="item in items" :key="item.id">
        <button type="button" class="chat-history-item" :disabled="disabled"
          :aria-current="item.id === activeId ? 'true' : undefined" :title="item.question" @click="emit('select', item)">
          <span>{{ item.question }}</span>
          <small v-if="item.updated_sources">来源已变化</small>
        </button>
      </li>
    </ul>
  </aside>
</template>

<style scoped>
.chat-history { display: flex; flex-direction: column; min-height: 0; padding: 12px; border: 1px solid var(--workspace-line); border-radius: 10px; background: var(--workspace-surface); }
.chat-history h2 { margin: 1px 6px 8px; color: var(--workspace-ink); font-size: 14px; font-weight: 650; }
.chat-history-note { margin: 4px 8px 8px; color: var(--workspace-muted); font-size: 12px; line-height: 1.6; }
.chat-history-list { flex: 1; min-height: 0; margin: 0; padding: 3px 4px; overflow-y: auto; overscroll-behavior: contain; list-style: none; }
.chat-history-list li + li { margin-top: 2px; }
.chat-history-item { display: block; width: 100%; min-height: 38px; padding: 8px 9px; border: 0; border-radius: 7px; background: transparent; color: var(--workspace-ink); text-align: left; font-size: 13px; line-height: 1.45; }
.chat-history-item:hover:not(:disabled) { background: var(--workspace-hover); }
.chat-history-item[aria-current="true"] { background: var(--workspace-accent-soft); color: var(--workspace-accent); font-weight: 650; }
.chat-history-item span { display: -webkit-box; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow-wrap: anywhere; }
.chat-history-item small { display: block; margin-top: 3px; color: var(--workspace-muted); font-size: 10px; }
.chat-history-item:focus-visible { outline: 2px solid var(--workspace-accent); outline-offset: -2px; }
</style>
