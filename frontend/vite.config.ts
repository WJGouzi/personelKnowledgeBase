import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

// The local access token remains in the dev server, never in the browser bundle.
function accessToken() {
  const path = fileURLToPath(new URL('../.env', import.meta.url))
  return readFileSync(path, 'utf8').match(/^KB_ACCESS_TOKEN=(.+)$/m)?.[1].trim()
}

export default defineConfig({
  // 知识图谱的 2D 引擎按需加载，提前预构建避免切换模式时触发整页重载
  optimizeDeps: {
    include: ['@antv/g6'],
  },
  plugins: [
    vue(),
    {
      name: 'local-api-boundary',
      configureServer(server) {
        server.middlewares.use((request, response, next) => {
          if (request.url?.startsWith('/api')) {
            const origin = request.headers.origin
            if (
              request.headers['sec-fetch-site'] === 'cross-site'
              || (origin && !['http://127.0.0.1:5173', 'http://localhost:5173'].includes(origin))
            ) {
              response.statusCode = 403
              response.end('Cross-origin API requests are forbidden')
              return
            }
            let token: string | undefined
            try { token = accessToken() } catch { /* The local configuration may still be unavailable. */ }
            if (!token) {
              response.statusCode = 503
              response.setHeader('Content-Type', 'application/json; charset=utf-8')
              response.end(JSON.stringify({ detail: '缺少本地访问凭据，请先运行数据库初始化脚本。' }))
              return
            }
            request.headers['x-kb-token'] = token
          }
          next()
        })
      },
    },
  ],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    cors: { origin: ['http://127.0.0.1:5173', 'http://localhost:5173'] },
    proxy: {
      '/api': 'http://127.0.0.1:8766',
    },
  },
})
