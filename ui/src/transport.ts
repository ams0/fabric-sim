// How the UI reaches the simulator: over the network, or in the online demo a simulator running in
// this browser tab (demo/Demo.tsx swaps the transport).

export const IS_DEMO = import.meta.env.MODE === 'demo'

export interface Channel {
  send: (text: string) => void // dropped unless the channel is open
  close: () => void
}

export interface ChannelHandlers {
  onOpen: () => void
  onMessage: (data: string | Uint8Array) => void
  onClose: () => void
}

export interface Reply {
  ok: boolean
  status: number
  statusText: string
  text: () => Promise<string>
}

export interface Transport {
  request: (method: string, url: string, body?: string) => Promise<Reply>
  connect: (url: string, handlers: ChannelHandlers) => Channel
}

const network: Transport = {
  request: (method, url, body) =>
    fetch(url, { method, body, headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined }),
  connect: (url, { onOpen, onMessage, onClose }) => {
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
    const ws = new WebSocket(`${proto}://${window.location.host}${url}`)
    ws.binaryType = 'arraybuffer'
    ws.onopen = onOpen
    ws.onmessage = (ev) => onMessage(typeof ev.data === 'string' ? ev.data : new Uint8Array(ev.data as ArrayBuffer))
    ws.onclose = onClose
    return {
      send: (text) => { if (ws.readyState === WebSocket.OPEN) ws.send(text) },
      close: () => ws.close(),
    }
  },
}

let current = network
export const setTransport = (t: Transport) => { current = t }
export const transport = (): Transport => current
