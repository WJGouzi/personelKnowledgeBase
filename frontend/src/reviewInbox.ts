import type { Feedback, RelationReview, Review, Source, Wiki, WikiFileImport, WikiRevision } from './types'

export type InboxView = 'pending' | 'history' | 'tasks'
export type InboxAction = 'accept' | 'reject' | 'retry' | 'compare' | 'resolve'

type Entry = { key: string; title: string; label: string; view: InboxView; status?: string }
export type InboxEntry = Entry & (
  | { kind: 'relation'; relation: RelationReview }
  | { kind: 'comparison'; review: Review }
  | { kind: 'file'; file: WikiFileImport; wiki?: Wiki }
  | { kind: 'imported'; wiki: Wiki; revision: WikiRevision }
  | { kind: 'suggestion'; wiki: Wiki; suggestion: WikiRevision; position: number }
  | { kind: 'feedback'; feedback: Feedback }
)

export function buildReviewInbox(
  relations: RelationReview[], reviews: Review[], files: WikiFileImport[],
  wikis: Wiki[], feedback: Feedback[], sources: Source[],
): InboxEntry[] {
  const sourcesById = new Map(sources.map(source => [source.id, source]))
  const wikisById = new Map(wikis.map(wiki => [wiki.id, wiki]))
  const entries: InboxEntry[] = []

  for (const relation of relations) {
    if (relation.review_status === 'pending' && !relation.target_evidence.length) continue
    entries.push({
      kind: 'relation', relation, key: `relation:${relation.card_id}:${relation.to}`,
      title: `${relation.card_title} ↔ ${relation.source_title}`, label: '章节关系',
      view: relation.review_status === 'pending' ? 'pending' : 'history',
      status: relation.review_status === 'accepted' ? '已确认' : relation.review_status === 'rejected' ? '已驳回' : undefined,
    })
  }

  const taskStates: Record<string, string> = { queued: '等待比较', running: '比较中', failed: '比较失败', cancelled: '已取消' }
  for (const review of reviews) {
    if (review.kind === 'related' && !review.job) continue
    const reviewed = review.status !== 'pending'
    const taskState = taskStates[review.job?.status || '']
    const actionable = review.can_confirm ?? (!taskState && (review.kind === 'duplicate' || review.evidence.length > 0))
    entries.push({
      kind: 'comparison', review, key: `comparison:${review.id}`,
      title: review.source_ids.map(id => sourcesById.get(id)?.title || `资料 ${id.slice(0, 8)}`).join(' / '),
      label: review.kind === 'duplicate' ? '重复资料' : '资料比较',
      view: reviewed ? 'history' : actionable ? 'pending' : 'tasks',
      status: reviewed ? (review.status === 'accepted' ? '已记录' : '已驳回')
        : actionable ? undefined : taskState || '缺少有效证据',
    })
  }

  for (const file of files) {
    const wiki = wikisById.get(file.wiki_id)
    if (file.status === 'pending' && wiki?.content === file.content) continue
    const needsWiki = file.status === 'pending' && !wiki
    entries.push({
      kind: 'file', file, wiki, key: `file:${file.wiki_id}:${file.disk_sha256}`, title: file.title,
      label: 'NAS Wiki 修改', view: file.status === 'rejected' ? 'history' : file.status === 'blocked' || needsWiki ? 'tasks' : 'pending',
      status: needsWiki ? '等待载入 Wiki 正文' : file.status === 'blocked' ? '无法导入' : file.status === 'rejected' ? '已忽略' : undefined,
    })
  }

  for (const wiki of wikis) {
    wiki.history.forEach((revision, position) => {
      const key = `wiki:${wiki.id}:${position}`
      if (revision.nas_import) {
        entries.push({ kind: 'imported', wiki, revision, key, title: wiki.title, label: 'NAS Wiki 修改', view: 'history', status: '已导入' })
      }
      if (revision.kind !== 'suggestion') return
      const sameContent = [wiki, ...wiki.history.slice(position + 1).filter(item => item.kind === 'revision')]
        .some(item => item.content === revision.content && item.evidence.map(e => e.chunk_id).join() === revision.evidence.map(e => e.chunk_id).join())
      const reviewed = revision.review_status || (sameContent ? 'accepted' : undefined)
      const evidenceReady = revision.evidence.length > 0 && revision.evidence.every(evidence => {
        const source = sourcesById.get(evidence.source_id)
        return source?.active && source.current_version_id === evidence.version_id
          && (evidence.category_id === undefined || evidence.category_id === source.category_id)
          && (evidence.scope_revision === undefined || evidence.scope_revision === source.scope_revision)
          && (evidence.category_revision === undefined || evidence.category_revision === source.category_revision)
      })
      entries.push({
        kind: 'suggestion', wiki, suggestion: revision, position, key, title: wiki.title, label: 'Wiki 更新建议',
        view: reviewed ? 'history' : evidenceReady ? 'pending' : 'tasks',
        status: reviewed === 'accepted' ? '已应用' : reviewed === 'rejected' ? '已忽略' : evidenceReady ? undefined : '来源需更新',
      })
    })
  }

  const names: Record<string, string> = { helpful: '有帮助', incorrect: '答案错误', missing: '缺少资料', outdated: '来源过期' }
  for (const item of feedback) {
    entries.push({
      kind: 'feedback', feedback: item, key: `feedback:${item.id}`,
      title: item.question || item.comment || names[item.kind] || '问答反馈', label: names[item.kind] || '问答反馈',
      view: item.status === 'pending' && item.kind !== 'helpful' ? 'pending' : 'history',
      status: item.status === 'resolved' ? '已处理' : undefined,
    })
  }
  return entries
}
