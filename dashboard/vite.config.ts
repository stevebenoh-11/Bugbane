import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// The brain (FastAPI) serves /api and /ws; dev and preview proxy both so the browser stays same-origin
// (the JWT goes in the Authorization header and the WebSocket query string, docs/API.md).
const BRAIN = process.env.SENTINEL_BRAIN_URL ?? 'http://127.0.0.1:8000'
const proxy = {
  '/api': { target: BRAIN, changeOrigin: true },
  '/ws': { target: BRAIN, ws: true, changeOrigin: true },
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: { proxy },
  preview: { proxy },
  build: { sourcemap: false },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.{ts,tsx}'],
    setupFiles: ['src/test/setup.ts'],
    restoreMocks: true,
  },
})
