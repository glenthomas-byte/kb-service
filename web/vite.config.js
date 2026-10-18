import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'

// The web app (Phase 11). `kb web build` builds it into dist/, which `kb serve` serves at /.
export default defineConfig({
  base: '/',
  plugins: [
    react(),
    tailwindcss(),
  ],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    // IPv4 loopback: 'localhost' bound only ::1, so http://127.0.0.1:5190 refused connections
    host: '127.0.0.1',
    port: 5190,
    // Fail loudly instead of drifting onto another port.
    strictPort: true,
    open: false,
    // Development only: the server (`kb serve`) runs on :8765. Proxying keeps the
    // app on relative /api and /ws paths, as when the server serves it.
    proxy: {
      '/api':    { target: 'http://127.0.0.1:8765', changeOrigin: true },
      '/health': { target: 'http://127.0.0.1:8765', changeOrigin: true },
      // live request traces
      '/ws':     { target: 'ws://127.0.0.1:8765', ws: true },
    },
  },
})
