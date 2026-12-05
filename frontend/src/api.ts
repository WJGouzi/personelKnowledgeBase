export async function request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const multipart = body instanceof FormData
  const response = await fetch(`/api${path}`, {
    method,
    signal,
    headers: body && !multipart ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? multipart ? body : JSON.stringify(body) : undefined,
  })
  const text = await response.text()
  let data: any
  try {
    data = response.status === 204 ? undefined : JSON.parse(text)
  } catch {
    if (response.ok) throw new Error('知识库服务返回了无效的数据，请重试。')
    // 后端返回了非 JSON（例如 500 HTML 错误页），提取可读信息
    const snippet = text.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 200)
    throw new Error(snippet || `请求失败：${response.status}`)
  }
  if (!response.ok) {
    const detail = data?.detail
    const message = typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : ''
    throw new Error(message || `请求失败：${response.status}`)
  }
  return data as T
}

export type AskProgressEvent = { stage: string; label: string; detail: string }

export async function streamAsk<T>(body: unknown, onProgress: (event: AskProgressEvent) => void): Promise<T> {
  const response = await fetch('/api/ask/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!response.ok || !response.body) {
    const raw = await response.text()
    let message = `请求失败：${response.status}`
    try { message = JSON.parse(raw)?.detail || message } catch { /* non-JSON error */ }
    throw new Error(message)
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let result: T | undefined
  const receive = (line: string) => {
    if (!line.trim()) return
    const event = JSON.parse(line)
    if (event.type === 'progress') onProgress(event as AskProgressEvent)
    else if (event.type === 'result') result = event.data as T
    else if (event.type === 'error') throw new Error(event.message || '问答未完成')
  }
  try {
    while (true) {
      const { done, value } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })
      let newline = buffer.indexOf('\n')
      while (newline >= 0) {
        receive(buffer.slice(0, newline))
        buffer = buffer.slice(newline + 1)
        newline = buffer.indexOf('\n')
      }
      if (done) break
    }
    receive(buffer)
  } finally {
    reader.releaseLock()
  }
  if (!result) throw new Error('连接已结束，但未收到问答结果')
  return result
}
