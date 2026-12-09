import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 开发：Vite 起 3000，/api 代理到本地 FastAPI（8000）。
// 生产：后端用 StaticFiles 托管 frontend/dist，前端所有请求都用相对路径 /api（不写死 host）。
export default defineConfig({
  plugins: [react()],
  base: '/',
  server: {
    port: 3000,
    strictPort: true,
    host: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  preview: {
    port: 3000,
    strictPort: true,
    host: true,
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    target: 'es2019',
  },
});
