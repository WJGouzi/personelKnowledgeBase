import type { Category } from './types'

export function isUnclassified(category: Pick<Category, 'id' | 'name'>) {
  return category.id === 'unclassified' && category.name === '未分类'
}

export function canUploadToCategory(category: Pick<Category, 'id' | 'name' | 'enabled'>) {
  return category.enabled && !isUnclassified(category)
}
