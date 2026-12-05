// Live Service Health Map (React Flow): node colour = health, edge thickness = rps, blast radius of the
// highest-priority open incident drawn as animated red edges.
import { useMemo } from 'react'
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { useNavigate } from 'react-router'
import type { Graph, GraphEdge, Service } from '../api/types'
import { fmtNum, fmtPct } from '../lib/format'
import { layoutDepths } from '../lib/graphLayout'

type SvcData = {
  name: string
  kind: string
  status: string
  version: string | null
  rps: number | null | undefined
  p95: number | null | undefined
  err: number | null | undefined
  inBlast: boolean
  isRoot: boolean
  incidentId: string | null
}
type SvcNode = Node<SvcData, 'svc'>

function SvcNodeView({ data }: NodeProps<SvcNode>) {
  const cls = ['svc-node', data.status, data.inBlast ? 'blast' : ''].join(' ')
  return (
    <div className={cls} title={data.incidentId ? `Open incident ${data.incidentId}` : undefined}>
      <Handle type="target" position={Position.Left} isConnectable={false} />
      <div className="svc-node-title">
        <span>{data.name}</span>
        <span className="muted small">{data.kind === 'service' ? (data.version ?? '') : data.kind}</span>
      </div>
      <div className="svc-node-meta">
        {data.kind === 'service'
          ? `${fmtNum(data.rps)} rps · p95 ${fmtNum(data.p95, 0)}ms · err ${fmtPct(data.err, 1)}`
          : data.status}
      </div>
      {data.isRoot && <div className="svc-node-meta bad">root cause · {data.incidentId}</div>}
      <Handle type="source" position={Position.Right} isConnectable={false} />
    </div>
  )
}

const NODE_TYPES = { svc: SvcNodeView }
const COL_W = 250
const ROW_H = 96

type Props = {
  graph: Graph
  services: readonly Service[] | undefined
  edges?: readonly GraphEdge[]
}

export function ServiceMap({ graph, services, edges: liveEdges }: Props) {
  const navigate = useNavigate()
  const edgesIn = liveEdges ?? graph.edges

  const { nodes, edges } = useMemo(() => {
    const byName = new Map((services ?? []).map((s) => [s.name, s]))
    const blast = graph.blast_radius
    const blastSet = new Set(blast ? [blast.root, ...blast.affected] : [])
    const ids = graph.nodes.map((n) => n.id)
    const depth = layoutDepths(ids, edgesIn)
    const columns = new Map<number, string[]>()
    const kindOrder = { service: 0, cache: 1, database: 2 } as const
    const sorted = [...graph.nodes].sort(
      (a, b) => kindOrder[a.kind] - kindOrder[b.kind] || a.id.localeCompare(b.id),
    )
    for (const n of sorted) {
      const d = depth.get(n.id) ?? 0
      columns.set(d, [...(columns.get(d) ?? []), n.id])
    }
    const nodes: SvcNode[] = graph.nodes.map((n) => {
      const d = depth.get(n.id) ?? 0
      const col = columns.get(d) ?? [n.id]
      const idx = col.indexOf(n.id)
      const svc = byName.get(n.id)
      return {
        id: n.id,
        type: 'svc',
        position: { x: d * COL_W, y: (idx - (col.length - 1) / 2) * ROW_H },
        draggable: false,
        data: {
          name: n.id,
          kind: n.kind,
          status: svc?.status ?? n.status,
          version: svc?.version ?? n.version,
          rps: svc?.metrics.rps,
          p95: svc?.metrics.p95_ms,
          err: svc?.metrics.error_rate,
          inBlast: blastSet.has(n.id),
          isRoot: blast?.root === n.id,
          incidentId: svc?.open_incident_id ?? (blastSet.has(n.id) ? (blast?.incident_id ?? null) : null),
        },
      }
    })
    const edges: Edge[] = edgesIn.map((e) => {
      const hot = blastSet.has(e.source) && blastSet.has(e.target)
      const erroring = (e.error_rate ?? 0) > 0.05
      const color = hot ? 'var(--bad)' : erroring ? 'var(--warn)' : e.discovered ? '#4a5d85' : '#33405c'
      return {
        id: `${e.source}->${e.target}`,
        source: e.source,
        target: e.target,
        animated: hot,
        label: e.rps !== null && e.rps !== undefined ? `${fmtNum(e.rps)} rps` : undefined,
        style: {
          stroke: color,
          strokeWidth: 1.5 + Math.min(e.rps ?? 0, 30) / 5,
          strokeDasharray: e.discovered ? undefined : '5 5',
        },
        markerEnd: { type: MarkerType.ArrowClosed, color },
      }
    })
    return { nodes, edges }
  }, [graph, services, edgesIn])

  return (
    <div className="flow" data-testid="service-map">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        fitView
        fitViewOptions={{ padding: 0.15 }}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        zoomOnScroll={false}
        minZoom={0.3}
        proOptions={{ hideAttribution: true }}
        onNodeClick={(_, node) => {
          const id = (node.data as SvcData).incidentId
          if (id) void navigate(`/incidents/${id}`)
        }}
      >
        <Background color="#1c2538" gap={20} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  )
}
