import type { BgpSession, Catalog, DeviceRouting, DocsToc, Example, ExampleSummary, MatrixResult, SimStatus, TopologySpec, TraceResult } from './types'
import { transport } from './transport'

async function call<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await transport().request(method, url, body !== undefined ? JSON.stringify(body) : undefined)
  const text = await res.text()
  let data: unknown = undefined
  try {
    data = text ? JSON.parse(text) : undefined
  } catch {
    data = text
  }
  if (!res.ok) {
    const detail = (data as { detail?: unknown })?.detail
    throw new Error(typeof detail === 'string' ? detail : `${res.status} ${res.statusText}`)
  }
  return data as T
}

export const api = {
  catalog: () => call<Catalog>('GET', '/sim/catalog'),
  spec: () => call<TopologySpec>('GET', '/sim/topology/spec'),
  status: () => call<SimStatus>('GET', '/sim/status'),
  validate: (spec: TopologySpec) =>
    call<{ valid: boolean; error?: string; devices?: number; links?: number }>('POST', '/sim/topology/validate', spec),
  apply: (spec: TopologySpec, preserve: boolean) =>
    call<{ generation: number }>('PUT', `/sim/topology/spec?preserve_state=${preserve}`, spec),
  version: () => call<{ version: string; unreleased: boolean }>('GET', '/sim/version'),
  docsToc: () => call<DocsToc>('GET', '/sim/docs'),
  docsPage: (slug: string) => call<{ slug: string; title: string; markdown: string }>('GET', `/sim/docs/${encodeURIComponent(slug)}`),
  examples: () => call<ExampleSummary[]>('GET', '/sim/examples'),
  example: (id: string) => call<Example>('GET', `/sim/examples/${encodeURIComponent(id)}`),
  generate: (params: Record<string, unknown>) => call<TopologySpec>('POST', '/sim/generate', params),
  setLink: (id: string, up: boolean) => call('POST', `/sim/links/${encodeURIComponent(id)}/${up ? 'up' : 'down'}`),
  power: (name: string, action: 'on' | 'off' | 'cycle') =>
    call('POST', `/sim/devices/${encodeURIComponent(name)}/power`, { action }),
  deviceConfig: (name: string) => call<Record<string, unknown>>('GET', `/sim/devices/${encodeURIComponent(name)}/config`),
  reset: () => call('POST', '/sim/reset'),
  routing: () => call<{ enabled: boolean; sessions: BgpSession[] }>('GET', '/sim/routing'),
  deviceRouting: (name: string) => call<DeviceRouting>('GET', `/sim/devices/${encodeURIComponent(name)}/routing`),
  roceQos: (name: string) => call<{ ports: string[] }>('POST', `/sim/devices/${encodeURIComponent(name)}/roce-qos`, {}),
  matrix: (protocol: string, port?: number) =>
    call<MatrixResult>('GET', `/sim/reachability/matrix?protocol=${protocol}${port ? `&port=${port}` : ''}`),
  trace: (source: string, destination: string, protocol: string, port?: number) =>
    call<TraceResult>('POST', '/sim/reachability', { source, destination, protocol, port }),
}
