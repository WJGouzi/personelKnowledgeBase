import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

// The local access token remains in the dev server, never in the browser bundle.
function accessToken() {
  const path = fileURLToPath(new URL('../.env', import.meta.url))
  const match = readFileSync(path, 'utf8').match(/^KB_ACCESS_TOKEN=(.+)$/m)
  if (!match) throw new Error('缺少本地访问凭据，请先运行数据库初始化脚本')
  return match[1].trim()
}

export default defineConfig({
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
      '/api': {
        target: 'http://127.0.0.1:8765',
        configure(proxy) {
          proxy.on('proxyReq', (request) => request.setHeader('X-KB-Token', accessToken()))
        },
      },
    },
  },
})
