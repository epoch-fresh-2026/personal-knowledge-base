import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// 开发期同源反代：应用代码默认请求 /api/v1 与 /uploads，不再硬编码后端地址。
// 生产部署由 Nginx/网关按相同规则转发，或通过 VITE_API_BASE_URL / VITE_STATIC_BASE_URL 指定外部基址。
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': 'http://localhost:8000',
      '/uploads': 'http://localhost:8000',
    },
  },
})
