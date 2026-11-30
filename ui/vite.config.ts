import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// `npm run dev` proxies the API to a simulator running on :8080.
// `npm run build` emits into the Python package so `fabric-sim serve` serves it at /ui/.
export default defineConfig({
  plugins: [react()],
  base: '/ui/',
  build: { outDir: '../fabricsim/ui_dist', emptyOutDir: true },
  server: {
    proxy: {
      '/sim': { target: 'http://127.0.0.1:8080', ws: true },
      '/devices': 'http://127.0.0.1:8080',
    },
  },
})
