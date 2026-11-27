import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath } from 'node:url'

// The built app is served by the API under /designer and written next to the Python
// package that serves it. src/cyberrange/web/static/ is build output and git-ignored.
export default defineConfig({
  base: '/designer/',
  plugins: [vue()],
  build: {
    outDir: fileURLToPath(new URL('../src/cyberrange/web/static', import.meta.url)),
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    port: 5173,
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
  test: {
    include: ['tests/unit/**/*.test.ts'],
    environment: 'node',
  },
})
