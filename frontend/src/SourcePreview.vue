<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowDownToLine } from 'lucide-vue-next'
import MarkdownIt from 'markdown-it'
import type { ParseReport } from './types'

type View = 'document' | 'source' | 'chunks'

const props = defineProps<{
  title: string
  filename: string
  versionId: string
  focusId?: string
  chunks: { id: string; text: string; location: string }[]
  parseReport?: ParseReport
}>()
defineEmits<{ 'show-jobs': []; 'copy-link': [] }>()

const fileUrl = computed(() => props.versionId ? `/api/versions/${encodeURIComponent(props.versionId)}/file` : '')
const extension = computed(() => props.filename.split('.').pop()?.toLowerCase())
const isMarkdown = computed(() => extension.value === 'md')
const isPdf = computed(() => extension.value === 'pdf')
const documentMode = computed(() => !!fileUrl.value && (isMarkdown.value || isPdf.value || extension.value === 'txt'))
const view = ref<View>(props.focusId || !documentMode.value ? 'chunks' : 'document')
const region = ref<HTMLElement | null>(null)
const originalText = ref<string | null>(null)
const pdfUrl = ref('')
const loading = ref(false)
const loadError = ref('')
let controller: AbortController | undefined

const focusedIndex = computed(() => props.chunks.findIndex(chunk => chunk.id === props.focusId))
const pdfPage = ref(Number(props.chunks[focusedIndex.value]?.location.match(/第 (\d+) 页/)?.[1] || 1))
const pageLabels = { native: '原生文本', ocr: 'OCR 识别', blank: '空白', no_text: '未识别到文字', unreadable: '识别未完成' }
const specialPages = computed(() => props.parseReport?.pdf_pages?.filter(page => page.status !== 'native') || [])
const visibleChunks = computed(() => {
  const index = focusedIndex.value
  return index < 0 ? props.chunks.slice(0, 150) : props.chunks.slice(Math.max(0, index - 3), index + 4)
})

function webUrl(value: string | null) {
  if (!value) return null
  try {
    const url = new URL(value)
    if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password && url.origin !== window.location.origin) return url
  } catch { /* Relative links and attachments have no web address in a standalone file. */ }
  return null
}

const markdown = new MarkdownIt({ html: false, linkify: false })
markdown.renderer.rules.link_open = (tokens, index, options, _env, renderer) => {
  const token = tokens[index]
  const href = token.attrGet('href')
  if (webUrl(href)) {
    token.attrSet('target', '_blank')
    token.attrSet('rel', 'noopener noreferrer')
  } else if (!href?.startsWith('#')) {
    token.attrs = token.attrs?.filter(([name]) => name !== 'href') || null
  }
  return renderer.renderToken(tokens, index, options)
}
markdown.renderer.rules.image = (tokens, index, options, env, renderer) => {
  const image = tokens[index]
  const url = webUrl(image.attrGet('src'))
  const escape = markdown.utils.escapeHtml
  const alt = escape(renderer.renderInlineAsText(image.children || [], options, env))
  if (!url) return `<span class="source-preview-image-ref">${alt || '图片引用'}</span>`

  const href = escape(url.href)
  const linkLabel = `查看原图${alt ? ` · ${alt}` : ''}`
  const body = url.protocol === 'https:'
    ? `<img src="${href}" alt="${alt}" loading="lazy" decoding="async" referrerpolicy="no-referrer">`
      + `<span class="preview-image-fallback">图片加载失败，${linkLabel}</span>`
    : linkLabel
  return `<a class="source-preview-image-ref" href="${href}" target="_blank" rel="noopener noreferrer">${body}</a>`
}
const rendered = computed(() => markdown.render(originalText.value ?? ''))

function handleImageError(event: Event) {
  if (event.target instanceof HTMLImageElement) event.target.hidden = true
}

function decodeText(bytes: ArrayBuffer) {
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  } catch {
    return new TextDecoder('gb18030', { fatal: true }).decode(bytes)
  }
}

async function loadOriginal() {
  if (loading.value || originalText.value !== null || pdfUrl.value || !fileUrl.value) return
  controller = new AbortController()
  const { signal } = controller
  loading.value = true
  loadError.value = ''
  try {
    const response = await fetch(fileUrl.value, { signal })
    if (!response.ok) throw new Error(`原文件读取失败（HTTP ${response.status}）。`)
    if (isPdf.value) {
      const file = await response.blob()
      if (file.type !== 'application/pdf') throw new Error('无法识别这份 PDF 文件。')
      if (!signal.aborted) pdfUrl.value = URL.createObjectURL(file)
    } else {
      const bytes = await response.arrayBuffer()
      if (!signal.aborted) originalText.value = decodeText(bytes)
    }
  } catch (error) {
    if (!signal.aborted) loadError.value = error instanceof Error ? error.message : '原文件读取失败。'
  } finally {
    if (!signal.aborted) loading.value = false
  }
}

watch(view, mode => {
  if (region.value) region.value.scrollTop = 0
  if (mode === 'chunks') {
    region.value?.querySelector('.focused-chunk')?.scrollIntoView({ block: 'nearest' })
  } else {
    void loadOriginal()
  }
}, { immediate: true, flush: 'post' })

onBeforeUnmount(() => {
  controller?.abort()
  if (pdfUrl.value) URL.revokeObjectURL(pdfUrl.value)
})
</script>

<template>
  <h2>{{ title }}</h2>
  <div class="preview-toolbar">
    <div v-if="documentMode" class="preview-views" role="group" aria-label="查看方式">
      <button class="button secondary small" :aria-pressed="view === 'document'" @click="view = 'document'">
        {{ isMarkdown ? 'Markdown 预览' : isPdf ? 'PDF 预览' : '文本预览' }}
      </button>
      <button v-if="isMarkdown" class="button secondary small" :aria-pressed="view === 'source'" @click="view = 'source'">查看源码</button>
      <button class="button secondary small" :aria-pressed="view === 'chunks'" @click="view = 'chunks'">原文片段</button>
    </div>
    <button v-if="fileUrl" class="button secondary small" @click="$emit('copy-link')">复制直达链接</button>
    <a v-if="fileUrl" class="button secondary small preview-open-file" :href="fileUrl" target="_blank" rel="noopener">
      <ArrowDownToLine :size="15" /> 打开原始文件
    </a>
  </div>
  <details v-if="specialPages.length && isPdf" class="pdf-recognition">
    <summary>PDF 页面识别状态 · {{ specialPages.length }} 页</summary>
    <p v-if="parseReport?.ocr_notice" class="inline-warning">{{ parseReport.ocr_notice }}</p>
    <div class="preview-views"><button v-for="row in specialPages" :key="row.page" class="button secondary small"
      @click="pdfPage = row.page; view = 'document'">第 {{ row.page }} 页 · {{ pageLabels[row.status] }}</button></div>
  </details>

  <div ref="region" class="preview-region" role="region" aria-label="资料内容" tabindex="0">
    <template v-if="view === 'chunks'">
      <p v-if="focusedIndex >= 0" class="preview-note">已定位到引用片段，并显示相邻原文。</p>
      <article v-for="chunk in visibleChunks" :key="chunk.id" :class="['original-chunk', { 'focused-chunk': chunk.id === focusId }]">
        <span class="badge">{{ chunk.location }}</span>
        <pre>{{ chunk.text }}</pre>
      </article>
      <p v-if="chunks.length > 150 && focusedIndex < 0" class="preview-note">展示前 150 个原文片段，完整内容可打开原始文件。</p>
      <p v-if="!chunks.length" class="preview-note">还没有可预览的原文片段。<button class="text-button" @click="$emit('show-jobs')">查看处理进度</button></p>
    </template>
    <p v-else-if="loading" class="preview-note" role="status">正在读取原始文件…</p>
    <div v-else-if="loadError" class="preview-note" role="alert">
      {{ loadError }} <button class="text-button" @click="loadOriginal">重新加载</button>
    </div>
    <iframe v-else-if="pdfUrl" :key="pdfPage" class="preview-pdf" :src="`${pdfUrl}#page=${pdfPage}`" :title="`PDF 预览 · ${title}`" tabindex="0" />
    <div v-else-if="view === 'document' && isMarkdown" class="markdown-content preview-markdown"
      @error.capture="handleImageError" v-html="rendered" />
    <pre v-else class="preview-raw" :aria-label="view === 'source' ? 'Markdown 源码' : '原始文本'">{{ originalText }}</pre>
  </div>
</template>

<style scoped>
.preview-toolbar, .preview-views { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }
.preview-toolbar { margin: 14px 0 10px; }
.preview-toolbar .button[aria-pressed="true"] {
  background: var(--workspace-accent-soft);
  color: var(--workspace-accent);
  border-color: var(--workspace-accent);
}
.preview-open-file { margin-left: auto; }
.preview-region {
  max-height: 67dvh;
  min-height: 112px;
  padding: 0 16px;
  overflow: auto;
  overscroll-behavior: contain;
  border: 1px solid var(--workspace-line);
  border-radius: 7px;
}
.preview-region:focus-visible { outline: 2px solid var(--workspace-accent); outline-offset: 2px; }
.preview-region .original-chunk:last-child { border-bottom: 0; }
.preview-note { margin: 12px 0; color: var(--workspace-muted); font-size: 13px; line-height: 1.65; }
.preview-raw {
  margin: 0;
  padding: 16px 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font: 13px/1.7 ui-monospace, SFMono-Regular, Consolas, monospace;
}
.preview-pdf { display: block; width: calc(100% + 32px); height: 66dvh; margin: 0 -16px; border: 0; }
.preview-markdown { padding: 14px 0; }
.preview-markdown :deep(h1:first-child) { margin-top: 0; }
.preview-markdown :deep(h2) { padding-right: 0; }
.preview-markdown :deep(pre) { background: var(--workspace-bg); }
.preview-markdown :deep(ul), .preview-markdown :deep(ol) { padding-left: 24px; margin-bottom: 12px; }
.preview-markdown :deep(.source-preview-image-ref) { overflow-wrap: anywhere; }
.preview-markdown :deep(img) { display: block; max-width: 100%; max-height: 58dvh; object-fit: contain; }
.preview-markdown :deep(img[hidden]), .preview-markdown :deep(.preview-image-fallback) { display: none; }
.preview-markdown :deep(img[hidden] + .preview-image-fallback) { display: inline; }
@media (max-width: 520px) {
  .preview-open-file { margin-left: 0; }
  .preview-region { padding: 0 10px; }
  .preview-pdf { width: calc(100% + 20px); margin: 0 -10px; }
}
</style>
