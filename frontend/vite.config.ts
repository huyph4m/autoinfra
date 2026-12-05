import { fileURLToPath } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vitest/config'
import { licenseInventoryPlugin } from './scripts/licensePlugin.ts'

const frontendRoot = fileURLToPath(new URL('.', import.meta.url))
const licensesPath = fileURLToPath(new URL('./LICENSES.json', import.meta.url))

// The unified SPA is served by the FastAPI API at `/` while preserving `/designer` route
// compatibility (amendment A3, task T49). `src/cyberrange/web/static/` is git-ignored build output.
export default defineConfig({
  base: '/',
  plugins: [vue(), licenseInventoryPlugin(licensesPath, frontendRoot)],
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
    include: ['tests/unit/**/*.test.ts', 'src/features/**/*.test.ts'],
    environment: 'node',
  },
})
