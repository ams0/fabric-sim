// Runs the simulator's Python package in this web worker with Pyodide (CPython compiled to WebAssembly).
import type { FromWorker, ToWorker } from './protocol'

const PYODIDE = 'https://cdn.jsdelivr.net/pyodide/v314.0.8/full/'
const EXAMPLE = 'evpn-irb-vrf' // configured from day 0, so there is something to explore at once

interface PyChannel { send: (text: string) => void; close: () => void; destroy: () => void }
interface PyReply { toJs: () => [number, string]; destroy: () => void }
interface PySim {
  request: (method: string, url: string, body?: string) => Promise<PyReply>
  connect: (url: string, onMessage: (text: string) => void, onClose: () => void) => PyChannel
}
interface Pyodide {
  loadPackage: (names: string[]) => Promise<unknown>
  unpackArchive: (data: ArrayBuffer, format: string) => void
  runPython: (code: string) => unknown
}

const post = (m: FromWorker) => self.postMessage(m)

async function start(archive: string): Promise<PySim> {
  post({ type: 'progress', text: 'Downloading Python…' })
  const [{ loadPyodide }, source] = await Promise.all([
    import(/* @vite-ignore */ `${PYODIDE}pyodide.mjs`) as Promise<{ loadPyodide: (o: object) => Promise<Pyodide> }>,
    fetch(archive).then((r) => {
      if (!r.ok) throw new Error(`cannot download the simulator (${r.status})`)
      return r.arrayBuffer()
    }),
  ])
  const py = await loadPyodide({ indexURL: PYODIDE })
  post({ type: 'progress', text: 'Loading the simulator…' })
  await py.loadPackage(['fastapi', 'pyyaml'])
  py.unpackArchive(source, 'gztar')
  post({ type: 'progress', text: 'Building the fabric…' })
  return py.runPython(`from fabricsim.browser import BrowserSim\nBrowserSim('${EXAMPLE}')`) as PySim
}

let sim: Promise<PySim> | undefined
const channels = new Map<number, PyChannel>()

async function handle(m: ToWorker) {
  if (m.type === 'start') {
    sim = start(m.archive)
    await sim
    post({ type: 'ready' })
    return
  }
  const s = await sim!
  if (m.type === 'request') {
    const reply = await s.request(m.method, m.url, m.body)
    const [status, body] = reply.toJs()
    reply.destroy()
    post({ type: 'response', id: m.id, status, body })
  } else if (m.type === 'connect') {
    channels.set(m.id, s.connect(m.url, (data) => post({ type: 'message', id: m.id, data }), () => {
      channels.delete(m.id)
      post({ type: 'closed', id: m.id })
    }))
    post({ type: 'opened', id: m.id })
  } else if (m.type === 'send') channels.get(m.id)?.send(m.data)
  else channels.get(m.id)?.close()
}

self.onmessage = (ev: MessageEvent<ToWorker>) => {
  handle(ev.data).catch((e: unknown) => {
    const text = e instanceof Error ? e.message : String(e)
    if (ev.data.type === 'request') post({ type: 'response', id: ev.data.id, status: 500, body: JSON.stringify({ detail: text }) })
    else if (ev.data.type === 'start') post({ type: 'failed', text })
    else console.error(e)
  })
}
