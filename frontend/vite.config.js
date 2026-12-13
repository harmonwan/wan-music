import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import path from 'path'
import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)
const pkgVersion = require('./package.json').version
const buildTime = new Date().toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })

// 端口硬编码（无需配置文件）
const DEV_PORT = 5175
const PROD_PORT = 6175
const BACKEND_PORT = 5005

export default defineConfig(({ mode }) => {
  const isProd = mode === 'prod' || mode === 'production'
  const vitePort = isProd ? PROD_PORT : DEV_PORT
  const proxyTarget = `http://localhost:${BACKEND_PORT}`

  const ssePaths = ['/download/batch/progress']
  const normalPaths = ['/search', '/song', '/lyric', '/download', '/image', '/api', '/health', '/platforms', '/config']

  const buildProxy = () => {
    const buildOpts = (isSSE) => ({
      target: proxyTarget,
      changeOrigin: true,
      retry: 0,
      timeout: isSSE ? 0 : 30000,
      proxyTimeout: isSSE ? 0 : 30000,
      configure: (proxy) => {
        proxy.on('error', (err, req, res) => {
          if (['ECONNREFUSED', 'ECONNRESET', 'ETIMEDOUT'].includes(err.code)) {
            if (res && !res.headersSent) {
              res.statusCode = 503
              res.setHeader('Content-Type', 'application/json')
              res.end(JSON.stringify({ code: 503, message: `后端服务未就绪 (${proxyTarget})，请稍后重试`, retry_after: 2 }))
            }
          } else {
            console.error(`[vite proxy] ${err.code} ${req.url} →`, err.message)
          }
        })
      },
    })

    const proxies = {}
    for (const p of normalPaths) proxies[p] = buildOpts(false)
    for (const p of ssePaths) proxies[p] = buildOpts(true)
    return proxies
  }

  const installConsoleErrorFilter = () => {
    const originalError = console.error
    console.error = function (...args) {
      const msg = args.map(a => (typeof a === 'string' ? a : (a && a.message) || String(a))).join(' ')
      if (msg.includes('http proxy error') && /ECONNREFUSED|ECONNRESET|ETIMEDOUT/.test(msg)) return
      return originalError.apply(console, args)
    }
  }

  return {
    plugins: [vue()],
    // 注入版本号（package.json）与构建时间，footer 动态展示
    define: {
      __APP_VERSION__: JSON.stringify(pkgVersion),
      __BUILD_TIME__: JSON.stringify(buildTime),
    },
    resolve: { alias: { '@': path.resolve(__dirname, './src') } },
    server: {
      host: '0.0.0.0',
      port: vitePort,
      proxy: buildProxy(),
      configureServer(server) { installConsoleErrorFilter() }
    },
    preview: {
      host: '0.0.0.0',
      port: vitePort,
      proxy: buildProxy(),
      configurePreviewServer(server) { installConsoleErrorFilter() }
    },
    build: { envPrefix: ['VITE_', 'BACKEND_'] }
  }
})
