import { readFileSync } from 'node:fs'
import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

const pkg = JSON.parse(
  readFileSync(fileURLToPath(new URL('./package.json', import.meta.url)), 'utf-8'),
) as { version: string }

export default defineConfig({
  // tailwindcss():把 `src/styles/tailwind.css` 里的 `@theme inline` 编译成语义工具类。
  // 它只处理 @import/@theme/@utility 这些指令,不做别的 —— preflight 也没引(见该文件头)。
  plugins: [vue(), tailwindcss()],
  define: { __APP_VERSION__: JSON.stringify(pkg.version) },
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  server: {
    port: 5173,
    proxy: {
      // 开发期同域:前端 /api/v1 → 本机 Django,避免跨域
      '/api/v1': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/media': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      // IM 两条通道也必须同域:网页端在 `stores/chat.ts::doConnect` 里**只用 `location.host`**
      // 拼 ws/http 地址(生产靠 nginx 反代 `/im/ws` 与 `/im/api`),所以本地不代理这两条路径时
      // 客户端会去连 5173/im/ws 拿到 SPA 的 index.html —— `client.login()` 等不到 auth_ok,
      // `connect()` 永远不 settle,聊天页的标题/会话/消息全都停在那儿。
      '/im/ws': { target: 'ws://127.0.0.1:9100', ws: true },
      '/im/api': { target: 'http://127.0.0.1:9101', changeOrigin: true },
    },
  },
  // 注意:vite preview 不会继承 server.proxy,端到端测试要用自己的那份(Task 9.2 会补)
  preview: {
    port: 4173,
    proxy: {
      '/api/v1': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/media': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      // 与 server.proxy 同一份理由:端到端要跑「发消息 / 收消息」就必须把 IM 两条通道也代理出去
      '/im/ws': { target: 'ws://127.0.0.1:9100', ws: true },
      '/im/api': { target: 'http://127.0.0.1:9101', changeOrigin: true },
    },
  },
})
