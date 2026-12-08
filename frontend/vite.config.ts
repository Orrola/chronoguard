import { fileURLToPath } from 'node:url'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'
import { loadWorkspaceArtifacts } from './tooling/artifacts.mjs'

const artifactModule = 'virtual:chronoguard-artifacts'
const diagnosticsModule = 'virtual:chronoguard-diagnostics'
const frontendRoot = fileURLToPath(new URL('./', import.meta.url))
const proxy = { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false } }
const projectRoot = fileURLToPath(new URL('..', import.meta.url))

export default defineConfig({
  // Keep the root backend dotenv files outside Vite's environment loading scope.
  envDir: false,
  plugins: [
    react(),
    tailwindcss(),
    {
      name: 'chronoguard-artifacts',
      resolveId(id) {
        return id === artifactModule || id === diagnosticsModule ? '\0' + id : null
      },
      load(id) {
        if (id !== '\0' + artifactModule && id !== '\0' + diagnosticsModule) return null
        const data = loadWorkspaceArtifacts(projectRoot, (path: string) => this.addWatchFile(path))
        const { diagnostics, ...experiment } = data.experiment
        return `export default ${JSON.stringify(id === '\0' + diagnosticsModule ? diagnostics : { ...data, experiment })}`
      },
    },
  ],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('/node_modules/zrender/')) return 'chart-renderer'
          if (id.includes('/node_modules/echarts/')) return 'chart-engine'
        },
      },
    },
  },
  server: { port: 5173, strictPort: true, proxy, fs: { allow: [frontendRoot] } },
  preview: { port: 4173, strictPort: true, proxy },
})
