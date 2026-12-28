import { useEffect, useState, type ReactNode } from 'react'
import { Waypoints } from 'lucide-react'
import { setTransport, type ChannelHandlers, type Reply, type Transport } from '../transport'
import type { FromWorker, ToWorker } from './protocol'

declare const __DEMO_BUILD__: string // set in vite.config.ts

type Stage = { at: 'loading' | 'failed'; text: string } | { at: 'ready' }

function workerTransport(onStage: (s: Stage) => void): Transport {
  const worker = new Worker(new URL('./worker.ts', import.meta.url), { type: 'module' })
  const post = (m: ToWorker) => worker.postMessage(m)
  const pending = new Map<number, (r: Reply) => void>()
  const open = new Map<number, ChannelHandlers>()
  let lastId = 0

  worker.onmessage = ({ data: m }: MessageEvent<FromWorker>) => {
    if (m.type === 'progress') onStage({ at: 'loading', text: m.text })
    else if (m.type === 'failed') onStage({ at: 'failed', text: m.text })
    else if (m.type === 'ready') onStage({ at: 'ready' })
    else if (m.type === 'response') {
      pending.get(m.id)?.({ ok: m.status < 400, status: m.status, statusText: '', text: async () => m.body })
      pending.delete(m.id)
    } else if (m.type === 'opened') open.get(m.id)?.onOpen()
    else if (m.type === 'message') open.get(m.id)?.onMessage(m.data)
    else {
      open.get(m.id)?.onClose()
      open.delete(m.id)
    }
  }
  worker.onerror = (e) => onStage({ at: 'failed', text: e.message || 'the web worker did not start' })
  post({ type: 'start', archive: new URL('fabric-sim.tar.gz', document.baseURI).href })

  return {
    request: (method, url, body) => new Promise((resolve) => {
      const id = ++lastId
      pending.set(id, resolve)
      post({ type: 'request', id, method, url, body })
    }),
    connect: (url, handlers) => {
      const id = ++lastId
      open.set(id, handlers)
      post({ type: 'connect', id, url })
      return { send: (data) => post({ type: 'send', id, data }), close: () => post({ type: 'close', id }) }
    },
  }
}

let started = false

/** Starts the simulator in this tab, then shows the normal UI on top of it. */
export default function Demo({ children }: { children: ReactNode }) {
  const [stage, setStage] = useState<Stage>({ at: 'loading', text: 'Starting…' })
  useEffect(() => {
    if (started) return // StrictMode runs effects twice in development
    started = true
    setTransport(workerTransport(setStage))
  }, [])

  if (stage.at !== 'ready') {
    return (
      <div className="loading" role="status">
        <span className="logo-mark big" aria-hidden><Waypoints size={28} /></span>
        <h1>fabric-sim demo</h1>
        {stage.at === 'loading'
          ? <p>{stage.text}<br />The simulator runs in your browser. The first visit downloads about 10 MB.</p>
          : <p>The demo could not start: {stage.text}.<br />It needs a recent browser and access to cdn.jsdelivr.net.</p>}
      </div>
    )
  }
  return (
    <div className="demo">
      <div className="demo-bar">
        <span><b>Demo</b> running in your browser ({__DEMO_BUILD__}). Reload to start over.</span>
        <a href="../getting-started.html">Install it to use the vendor APIs</a>
      </div>
      {children}
    </div>
  )
}
