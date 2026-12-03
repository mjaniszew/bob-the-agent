/// <reference types="vitest/config" />
import path from 'node:path'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { themeHeadPlugin } from './src/lib/themeHeadPlugin.ts'

// Build output goes straight into the gateway package; the folder is
// gitignored and is (re)built by scripts/web.sh build or the Dockerfile.
export default defineConfig({
  plugins: [themeHeadPlugin(), react(), tailwindcss()],
  base: '/',
  publicDir: false,
  resolve: {
    alias: {
      '@': path.resolve(import.meta.dirname, './src'),
    },
  },
  build: {
    outDir: '../bob_harness/gateway/static/app',
    emptyOutDir: true,
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    globals: true,
  },
})
