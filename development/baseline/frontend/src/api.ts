export async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const multipart = body instanceof FormData
  const response = await fetch(`/api${path}`, {
    method,
    headers: body && !multipart ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? multipart ? body : JSON.stringify(body) : undefined,
  })
  const data = await response.json()
  if (!response.ok) {
    const message = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
    throw new Error(message || `请求失败：${response.status}`)
  }
  return data as T
}
