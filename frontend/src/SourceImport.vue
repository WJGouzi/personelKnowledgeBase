<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { FileText, FolderOpen, Link, Upload } from 'lucide-vue-next'
import { request } from './api'
import { canUploadToCategory, isUnclassified } from './categories'
import type { Category } from './types'

type ImportMethod = 'files' | 'link' | 'storage'
type StorageEntry = { name: string; path: string; directory: boolean }

const props = defineProps<{
  categories: Category[]
  categoryStatus: 'loading' | 'ready' | 'error'
  preferredCategory: string
}>()
const emit = defineEmits<{
  busy: [value: boolean]; added: [count: number]; close: []; retryCategories: []; manageCategories: []
}>()
const methods = [
  { id: 'files', label: '上传文件', icon: Upload },
  { id: 'link', label: '添加网页', icon: Link },
  { id: 'storage', label: '导入存储中的文件', icon: FolderOpen },
] as const
const method = ref<ImportMethod>('files')
const category = ref('')
const categoryName = ref('')
const newCategory = ref(false)
const createdCategory = ref<{ id: string; name: string; enabled: boolean } | null>(null)
const files = ref<File[]>([])
const url = ref('')
const directory = ref('')
const entries = ref<StorageEntry[]>([])
const selectedPath = ref('')
const browsing = ref(false)
const submitting = ref(false)
const errors = ref<string[]>([])
const addedCount = ref(0)
const fileInput = ref<HTMLInputElement | null>(null)

const categoryOptions = computed(() => {
  const created = createdCategory.value
  return created && !props.categories.some(item => item.id === created.id)
    ? [...props.categories, created] : props.categories
})
const selectableCategories = computed(() => categoryOptions.value.filter(canUploadToCategory))
const hasStoppedCategories = computed(() => props.categories.some(item => !item.enabled && !isUnclassified(item)))
const hasCategory = computed(() => props.categoryStatus === 'ready' && (newCategory.value
  ? !!categoryName.value.trim()
  : selectableCategories.value.some(item => item.id === category.value)))

let categoriesInitialized = false
watch([selectableCategories, () => props.categoryStatus], ([items, status]) => {
  if (status !== 'ready') return
  if (!categoriesInitialized) {
    newCategory.value = categoryOptions.value.every(isUnclassified)
    categoriesInitialized = true
  }
  if (!items.some(item => item.id === category.value)) {
    category.value = items.find(item => item.id === props.preferredCategory)?.id
      || (items.length === 1 ? items[0].id : '')
  }
}, { immediate: true })

watch(() => props.categories, items => {
  if (items.some(item => item.id === createdCategory.value?.id)) createdCategory.value = null
})
const hasMaterial = computed(() => method.value === 'files' ? files.value.length > 0
  : method.value === 'link' ? !!url.value.trim() : !!selectedPath.value)
const browseError = ref('')
const messageOf = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试'

async function browse(path = 'raw') {
  browsing.value = true
  browseError.value = ''
  try {
    const result = await request<{ entries: StorageEntry[] }>(`/nas?path=${encodeURIComponent(path)}`)
    entries.value = result.entries
    directory.value = path
    selectedPath.value = ''
  } catch (error) {
    browseError.value = messageOf(error)
  } finally {
    browsing.value = false
  }
}

function pickMethod(value: ImportMethod) {
  method.value = value
  errors.value = []
  if (value === 'storage' && !directory.value && !browsing.value) void browse()
}

function chooseFiles(event: Event) {
  const input = event.target as HTMLInputElement
  files.value = Array.from(input.files || [])
  errors.value = []
}

async function submit() {
  if (submitting.value || !hasCategory.value || !hasMaterial.value) return
  submitting.value = true
  emit('busy', true)
  errors.value = []
  const countBefore = addedCount.value
  try {
    if (newCategory.value) {
      const name = categoryName.value.trim()
      const result = await request<{ category_id: string }>('/categories', 'POST', { name })
      createdCategory.value = { id: result.category_id, name, enabled: true }
      category.value = result.category_id
      newCategory.value = false
    }
    if (method.value === 'files') {
      const failed: File[] = []
      for (const file of files.value) {
        const body = new FormData()
        body.append('file', file)
        body.append('category_id', category.value)
        try {
          await request('/sources/upload', 'POST', body)
          addedCount.value++
        } catch (error) {
          failed.push(file)
          errors.value.push(`${file.name}：${messageOf(error)}`)
        }
      }
      files.value = failed
      if (fileInput.value) fileInput.value.value = ''
    } else if (method.value === 'link') {
      await request('/sources/url', 'POST', { url: url.value.trim(), category_id: category.value })
      addedCount.value++
    } else {
      await request('/sources/register', 'POST', { path: selectedPath.value, category_id: category.value })
      addedCount.value++
    }
  } catch (error) {
    errors.value = [messageOf(error)]
  } finally {
    submitting.value = false
    emit('busy', false)
    if (addedCount.value > countBefore) emit('added', addedCount.value)
    if (!errors.value.length) emit('close')
  }
}
</script>

<template>
  <h2 id="import-heading">添加资料</h2>
  <div class="import-methods" aria-label="添加方式">
    <button v-for="item in methods" :key="item.id" type="button" :disabled="submitting"
      :aria-pressed="method === item.id" :class="['button', method === item.id ? 'primary' : 'secondary']"
      @click="pickMethod(item.id)">
      <component :is="item.icon" :size="16" />{{ item.label }}
    </button>
  </div>

  <form @submit.prevent="submit">
    <fieldset :disabled="submitting">
      <template v-if="method === 'files'">
        <label for="import-files">选择本机文件（可多选）</label>
        <input id="import-files" ref="fileInput" type="file" multiple
          accept=".txt,.md,.pdf,.docx,.xlsx,.csv,.pptx,.html,.htm,.png,.jpg,.jpeg" @change="chooseFiles" />
        <small>支持文本、PDF、Word、Excel、CSV、PPT、HTML、PNG 和 JPEG。扫描 PDF 和图片可用本机 OCR 提取文字。</small>
        <ul v-if="files.length" class="import-file-list" aria-label="待上传文件"><li v-for="(file, index) in files" :key="index">{{ file.name }}</li></ul>
      </template>
      <label v-else-if="method === 'link'">网页地址
        <input v-model="url" type="url" placeholder="https://…" required />
        <small>填写无需登录、可以直接浏览的公开网页。</small>
      </label>
      <div v-else class="import-storage">
        <p>从网络存储（NAS）的原始资料目录选一份文件。导入时会保留原件。</p>
        <div class="nas-toolbar">
          <button class="button secondary small" type="button" :disabled="browsing || !directory || directory === 'raw'"
            @click="browse(directory.split('/').slice(0, -1).join('/'))">上一级</button>
          <code>{{ directory || 'raw' }}/</code>
        </div>
        <p v-if="browsing" role="status">正在读取文件夹…</p>
        <div v-else-if="browseError" role="alert">
          <p class="warning-text">{{ browseError }}</p>
          <button class="text-button" type="button" @click="browse(directory || 'raw')">重新读取</button>
        </div>
        <div v-else class="nas-files">
          <template v-for="item in entries" :key="item.path">
            <button v-if="item.directory" type="button" @click="browse(item.path)"><FolderOpen :size="16" /><span>{{ item.name }}</span><small>打开文件夹</small></button>
            <label v-else class="import-storage-file"><input v-model="selectedPath" type="radio" name="storage-file" :value="item.path" /><FileText :size="16" /><span>{{ item.name }}</span></label>
          </template>
          <p v-if="!entries.length" class="empty-state compact">此文件夹没有可显示的文件。</p>
        </div>
      </div>

      <div class="import-category">
        <p v-if="categoryStatus === 'loading'" role="status">正在读取分类…</p>
        <div v-else-if="categoryStatus === 'error'" role="alert">
          <p class="warning-text">暂时无法读取分类。</p>
          <button class="text-button" type="button" @click="emit('retryCategories')">重新读取分类</button>
        </div>
        <template v-else>
          <label v-if="newCategory">新分类名称
            <input v-model="categoryName" required maxlength="100" placeholder="例如：工作资料" />
            <small>先给资料起一个分类名，以后可以用它缩小搜索范围。</small>
          </label>
          <label v-else>保存到分类
            <select v-model="category" required>
              <option value="" disabled>选择分类</option>
              <option v-for="item in categoryOptions" :key="item.id" :value="item.id" :disabled="!canUploadToCategory(item)">
                {{ item.name }}{{ isUnclassified(item) ? '（历史资料）' : !item.enabled ? '（已停用）' : '' }}
              </option>
            </select>
          </label>
          <div v-if="categoryOptions.length" class="row-actions">
            <button type="button" @click="newCategory = !newCategory">{{ newCategory ? '查看已有分类' : '新建分类' }}</button>
            <button v-if="hasStoppedCategories && !newCategory" type="button" @click="emit('manageCategories')">去分类管理启用</button>
          </div>
        </template>
      </div>
    </fieldset>
    <p v-if="addedCount && errors.length" class="subtle-note" role="status">已添加 {{ addedCount }} 份资料。可重试下方列出的失败项。</p>
    <div v-if="errors.length" class="inline-warning" role="alert"><p v-for="(error, index) in errors" :key="index">{{ error }}</p></div>
    <button class="button primary full-width" type="submit" :disabled="submitting || !hasCategory || !hasMaterial || (method === 'storage' && browsing)">
      {{ submitting ? '正在添加…' : method === 'files' && files.length > 1 ? `添加 ${files.length} 份资料` : '添加到资料库' }}
    </button>
  </form>
</template>
