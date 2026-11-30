import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// Tout est empaqueté localement (aucun CDN). En développement, /api est relayé vers le serveur.
export default defineConfig({
  plugins: [vue()],
  build: { outDir: 'dist', assetsDir: 'assets', sourcemap: false, chunkSizeWarningLimit: 800 },
  server: { proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false } } },
})
