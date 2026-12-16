import { useCallback, useEffect, useMemo } from 'react'
import {
  ConnectionMode,
  Controls,
  MiniMap,
  ReactFlow,
  useNodesState,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeChange,
  type NodeChange,
} from '@xyflow/react'
import { DeviceNode, type DeviceNodeType, type PortView } from './DeviceNode'
import type { Catalog, Selection, SimStatus, TopologySpec } from '../types'
import { interfacesFor, linkEnds, nicRoles, pickPort, removeDevices, splitEnd, usedPorts, type LinkRole } from '../topology'

const nodeTypes = { device: DeviceNode }

interface Props {
  draft: TopologySpec
  status: SimStatus | null
  liveMatches: boolean
  catalog: Catalog | null
  selection: Selection
  showPortLabels: boolean
  showRoles: boolean
  invalid: Set<number>
  onSelect: (s: Selection) => void
  onChange: (spec: TopologySpec) => void
  onError: (msg: string) => void
  fitKey: number
  onOpenTerminal: (device: string) => void
  dark: boolean
}

const pairKey = (a: string, b: string) => [a, b].sort().join('|')

export function TopologyCanvas(p: Props) {
  const { draft, status, liveMatches, catalog, selection, showPortLabels, showRoles, invalid, onSelect, onChange, onError } = p
  const [nodes, setNodes, onNodesChangeBase] = useNodesState<DeviceNodeType>([])
  const { fitView } = useReactFlow()
  useEffect(() => {
    if (p.fitKey === 0) return
    const t = setTimeout(() => fitView({ padding: 0.12, duration: 300 }), 60)
    return () => clearTimeout(t)
  }, [p.fitKey, fitView])

  const statusByName = useMemo(() => new Map((status?.devices ?? []).map((d) => [d.name, d])), [status])
  const linkState = useMemo(() => {
    const m = new Map<string, { up: boolean; id: string }>()
    for (const l of status?.links ?? []) m.set(pairKey(l.a, l.b), { up: l.up, id: l.id })
    return m
  }, [status])

  const linkCount = useMemo(() => {
    const c = new Map<string, number>()
    for (const l of draft.links) for (const e of linkEnds(l)) c.set(splitEnd(e)[0], (c.get(splitEnd(e)[0]) ?? 0) + 1)
    return c
  }, [draft.links])

  // What each cable carries: the role of the GPU NIC at either end, else "fabric".
  const linkRoles = useMemo(() => {
    const roles = new Map(draft.devices.map((d) => [d.name, nicRoles(d, catalog)]))
    return draft.links.map((l): LinkRole => {
      for (const e of linkEnds(l)) {
        const [dev, port] = splitEnd(e)
        const r = roles.get(dev)?.get(port)
        if (r) return r
      }
      return 'fabric'
    })
  }, [draft.devices, draft.links, catalog])

  // Faceplate of every device: its interfaces, the cable on each, and live state.
  const portsByDevice = useMemo(() => {
    const cableAt = new Map<string, { peer: string; link: number }>()
    draft.links.forEach((l, i) => {
      const [a, b] = linkEnds(l)
      cableAt.set(a, { peer: b, link: i })
      cableAt.set(b, { peer: a, link: i })
    })
    const out = new Map<string, PortView[]>()
    for (const d of draft.devices) {
      const roles = nicRoles(d, catalog)
      const live = liveMatches ? statusByName.get(d.name) : undefined
      out.set(d.name, interfacesFor(d, catalog).map((name) => {
        const c = cableAt.get(`${d.name}:${name}`)
        const v: PortView = { name, nicRole: roles.get(name) }
        if (c) {
          v.peer = c.peer
          v.link = c.link
          v.role = linkRoles[c.link]
          if (live) {
            const ls = linkState.get(pairKey(`${d.name}:${name}`, c.peer))
            const ifs = live.interfaces.find((x) => x.name === name)
            v.state = ls && !ls.up ? 'down' : ifs && !ifs.oper_up ? 'oper-down' : 'up'
          }
        }
        return v
      }))
    }
    return out
  }, [draft.devices, draft.links, catalog, liveMatches, statusByName, linkState, linkRoles])

  // Sync spec -> react-flow nodes, keeping measured sizes.
  useEffect(() => {
    setNodes((prev) => {
      const prevById = new Map(prev.map((n) => [n.id, n]))
      return draft.devices.map((d) => {
        const old = prevById.get(d.name)
        return {
          ...(old ?? {}),
          id: d.name,
          type: 'device' as const,
          position: old?.dragging ? old.position : d.ui ?? { x: 0, y: 0 },
          selected: selection?.kind === 'device' && selection.name === d.name,
          data: {
            spec: d,
            status: liveMatches ? statusByName.get(d.name) : undefined,
            dirty: !liveMatches,
            linkCount: linkCount.get(d.name) ?? 0,
            ports: portsByDevice.get(d.name) ?? [],
            showRoles,
            onPort: (link: number) => onSelect({ kind: 'link', index: link }),
          },
        }
      })
    })
  }, [draft.devices, selection, statusByName, liveMatches, linkCount, portsByDevice, showRoles, onSelect, setNodes])

  const posOf = useMemo(() => new Map(draft.devices.map((d) => [d.name, d.ui ?? { x: 0, y: 0 }])), [draft.devices])
  // a cable leaves from its port's handle when the device draws a faceplate (not hosts, not unknown ports)
  const onFaceplate = useCallback((dev: string, port: string) =>
    !!portsByDevice.get(dev)?.some((x) => x.name === port) && draft.devices.find((d) => d.name === dev)?.type !== 'host',
  [portsByDevice, draft.devices])

  const edges: Edge[] = useMemo(
    () =>
      draft.links.map((l, i) => {
        const [a, b] = linkEnds(l)
        const [da, pa] = splitEnd(a)
        const [db, pb] = splitEnd(b)
        const pA = posOf.get(da) ?? { x: 0, y: 0 }
        const pB = posOf.get(db) ?? { x: 0, y: 0 }
        const sameTier = Math.abs(pA.y - pB.y) < 80
        const aAbove = pA.y <= pB.y
        const aLeft = pA.x <= pB.x
        const [sideA, sideB] = sameTier ? (aLeft ? ['r', 'l'] : ['l', 'r']) : aAbove ? ['b', 't'] : ['t', 'b']
        const handle = (dev: string, port: string, side: string) =>
          !sameTier && onFaceplate(dev, port) ? `p:${port}:${side}` : side
        const sh = handle(da, pa, sideA)
        const th = handle(db, pb, sideB)
        const live = liveMatches ? linkState.get(pairKey(a, b)) : undefined
        const sa = live && statusByName.get(da)?.interfaces.find((x) => x.name === pa)
        const sb = live && statusByName.get(db)?.interfaces.find((x) => x.name === pb)
        const lagSt = (sa && sa.lag?.state) || (sb && sb.lag?.state)
        const lagOther = sa && sb && sa.lag && sb.lag ? [sa.lag.state, sb.lag.state] : [lagSt]
        let cls = showRoles ? `cable r-${linkRoles[i]}` : 'cable'
        if (!live) cls += ' draft'
        if (invalid.has(i)) cls += ' invalid'
        else if (live && !live.up) cls += ' down'
        else if (sa && !sa.oper_up) cls += ' oper-down'
        else if (lagOther.includes('suspended')) cls += ' oper-down'
        else if (lagOther.some((x) => x === 'standby' || x === 'backup')) cls += ' up lag-standby'
        else if (lagSt === 'bundled' || lagSt === 'active') cls += ' up lag'
        else if (live) cls += ' up'
        const selected = selection?.kind === 'link' && selection.index === i
        return {
          id: `l${i}`,
          source: da,
          target: db,
          sourceHandle: sh,
          targetHandle: th,
          className: cls,
          selected,
          label: showPortLabels || selected
            ? `${pa} ↔ ${pb}${lagSt ? ` · ${[sa && sa.lag?.group, sb && sb.lag?.group].filter(Boolean).join('/')} ${lagSt}` : ''}`
            : undefined,
          labelBgPadding: [4, 2] as [number, number],
          labelBgBorderRadius: 3,
          data: { index: i },
        }
      }),
    [draft.links, posOf, liveMatches, linkState, statusByName, invalid, selection, showPortLabels, showRoles, linkRoles, onFaceplate],
  )

  const onNodesChange = useCallback(
    (changes: NodeChange<DeviceNodeType>[]) => {
      onNodesChangeBase(changes.filter((c) => c.type !== 'remove'))
      const removed = new Set(changes.filter((c) => c.type === 'remove').map((c) => (c as { id: string }).id))
      const moved = changes.filter((c) => c.type === 'position' && c.dragging === false && c.position)
      if (removed.size || moved.length) {
        let next = draft
        if (moved.length) {
          const pos = new Map(moved.map((c) => [(c as { id: string }).id, (c as { position: { x: number; y: number } }).position]))
          next = { ...next, devices: next.devices.map((d) => (pos.has(d.name) ? { ...d, ui: pos.get(d.name)! } : d)) }
        }
        if (removed.size) {
          next = removeDevices(next, removed)
          onSelect(null)
        }
        onChange(next)
      }
    },
    [draft, onChange, onNodesChangeBase, onSelect],
  )

  const onEdgesChange = useCallback(
    (changes: EdgeChange[]) => {
      const removed = new Set(
        changes.filter((c) => c.type === 'remove').map((c) => Number((c as { id: string }).id.slice(1))),
      )
      if (removed.size) {
        onChange({ ...draft, links: draft.links.filter((_, i) => !removed.has(i)) })
        onSelect(null)
      }
    },
    [draft, onChange, onSelect],
  )

  const onConnect = useCallback(
    (c: Connection) => {
      if (!c.source || !c.target || c.source === c.target) return
      const a = draft.devices.find((d) => d.name === c.source)
      const b = draft.devices.find((d) => d.name === c.target)
      if (!a || !b) return
      // dragged from a port square: use that port if it is free, else the next free one
      const fromHandle = (dev: typeof a, h: string | null | undefined) => {
        const port = h?.startsWith('p:') ? h.slice(2, h.lastIndexOf(':')) : null
        return port && !usedPorts(draft, dev.name).has(port) && interfacesFor(dev, catalog).includes(port) ? port : null
      }
      const pa = fromHandle(a, c.sourceHandle) ?? pickPort(draft, a, b, catalog)
      const pb = fromHandle(b, c.targetHandle) ?? pickPort(draft, b, a, catalog)
      if (!pa || !pb) {
        onError(`No free interface on ${!pa ? a.name : b.name}`)
        return
      }
      const links = [...draft.links, [`${a.name}:${pa}`, `${b.name}:${pb}`] as [string, string]]
      onChange({ ...draft, links })
      onSelect({ kind: 'link', index: links.length - 1 })
    },
    [draft, catalog, onChange, onSelect, onError],
  )

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      onConnect={onConnect}
      connectionMode={ConnectionMode.Loose}
      onNodeClick={(_, n) => onSelect({ kind: 'device', name: n.id })}
      onNodeDoubleClick={(_, n) => p.onOpenTerminal(n.id)}
      zoomOnDoubleClick={false}
      onEdgeClick={(_, e) => onSelect({ kind: 'link', index: (e.data as { index: number }).index })}
      onPaneClick={() => onSelect(null)}
      deleteKeyCode={['Delete', 'Backspace']}
      fitView
      minZoom={0.1}
      proOptions={{ hideAttribution: true }}
      colorMode={p.dark ? 'dark' : 'light'}
    >
      <MiniMap pannable zoomable
               nodeColor={() => (p.dark ? '#3B82F6' : '#2563EB')}
               maskColor={p.dark ? 'rgba(0, 0, 0, 0.5)' : 'rgba(248, 250, 252, 0.7)'} />
      <Controls showInteractive={false} />
    </ReactFlow>
  )
}
