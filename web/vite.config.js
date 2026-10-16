import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'

// kb-proto web UI. Copied from dbx-review/catalog/Vite on 2026-10-16 and emptied.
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
    // Backend (prototype/server.py) runs separately on :8765. Proxying keeps the
    // frontend on relative /api and /ws paths, so no CORS and no hardcoded host.
    proxy: {
      '/api':    { target: 'http://127.0.0.1:8765', changeOrigin: true },
      '/health': { target: 'http://127.0.0.1:8765', changeOrigin: true },
      // live request traces (prototype/server.py /ws)
      '/ws':     { target: 'ws://127.0.0.1:8765', ws: true },
    },
  },
})
