import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'

const ROOT = fileURLToPath(new URL('..', import.meta.url))
const DEMO_DIR = `${ROOT}site/demo`

// The Python package, docs and example topologies that the demo runs in the browser.
const simulatorArchive = (): Plugin => ({
  name: 'simulator-archive',
  closeBundle() {
    execFileSync('tar', ['-czf', `${DEMO_DIR}/fabric-sim.tar.gz`, '--exclude', '__pycache__', '--exclude', 'ui_dist',
      '--exclude', 'gnmi', 'fabricsim', 'docs', 'topologies'], { cwd: ROOT, env: { ...process.env, COPYFILE_DISABLE: '1' } })
  },
})

// `npm run dev` proxies the API to a simulator running on :8080.
// `npm run build` emits into the Python package so `fabric-sim serve` serves it at /ui/.
// `npm run demo` emits the online demo into site/demo: the same UI, with the simulator inside the page.
export default defineConfig(({ mode }) => {
  const demo = mode === 'demo'
  const commit = () => execFileSync('git', ['rev-parse', '--short', 'HEAD'], { cwd: ROOT, encoding: 'utf8' }).trim()
  return {
    plugins: [react(), ...(demo ? [simulatorArchive()] : [])],
    base: demo ? './' : '/ui/',
    define: demo ? { __DEMO_BUILD__: JSON.stringify(`commit ${commit()}`) } : {},
    build: { outDir: demo ? DEMO_DIR : '../fabricsim/ui_dist', emptyOutDir: true },
    worker: { format: 'es' },
    server: {
      proxy: {
        '/sim': { target: 'http://127.0.0.1:8080', ws: true },
        '/devices': 'http://127.0.0.1:8080',
      },
    },
  }
})
