import { Background, Controls, MarkerType, Position, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useMemo } from "react";
import { useTheme } from "../lib/theme";

export interface GraphNode {
  id: string;
  label: string;
  kind?: string;
  layer?: string | null;
  status?: string | null;
  /** Tooltip text; defaults to the label. */
  title?: string;
}

export interface GraphEdge {
  source: string;
  target: string;
  label?: string | null;
}

/** Longest-path layering: each node sits one column right of its deepest predecessor. */
export function layoutRanks(nodes: GraphNode[], edges: GraphEdge[]): Map<string, number> {
  const ids = new Set(nodes.map((n) => n.id));
  const rank = new Map<string, number>(nodes.map((n) => [n.id, 0]));
  const valid = edges.filter((e) => ids.has(e.source) && ids.has(e.target) && e.source !== e.target);
  // Bellman-Ford style relaxation, bounded so cycles cannot loop forever.
  for (let i = 0; i < nodes.length; i++) {
    let changed = false;
    for (const e of valid) {
      const next = (rank.get(e.source) ?? 0) + 1;
      if (next > (rank.get(e.target) ?? 0) && next < nodes.length) {
        rank.set(e.target, next);
        changed = true;
      }
    }
    if (!changed) break;
  }
  return rank;
}

const COL_W = 290;
const ROW_H = 76;

export function FlowGraph({
  nodes,
  edges,
  highlight,
  onNodeClick,
  height = 360,
  testId = "flow-graph",
}: {
  nodes: GraphNode[];
  edges: GraphEdge[];
  highlight?: string;
  onNodeClick?: (node: GraphNode) => void;
  height?: number;
  testId?: string;
}) {
  const { theme } = useTheme();
  const { rfNodes, rfEdges } = useMemo(() => {
    const ranks = layoutRanks(nodes, edges);
    const perRank = new Map<number, number>();
    const rfNodes: Node[] = nodes.map((n) => {
      const r = ranks.get(n.id) ?? 0;
      const row = perRank.get(r) ?? 0;
      perRank.set(r, row + 1);
      const classes = ["fg-node", `fg-kind-${(n.kind ?? "table").toLowerCase()}`];
      if (n.layer) classes.push(`fg-layer-${n.layer.toLowerCase()}`);
      if (n.status) classes.push(`fg-status-${n.status.toLowerCase()}`);
      if (highlight === n.id) classes.push("fg-highlight");
      return {
        id: n.id,
        position: { x: r * COL_W, y: row * ROW_H },
        data: {
          label: (
            <div className="fg-label" title={n.title ?? n.label}>
              <span className="fg-kind">{n.kind === "step" ? "step" : n.layer ?? n.kind ?? ""}</span>
              <span className="fg-text">{n.label}</span>
              {n.status && <span className={`fg-st fg-st-${n.status.toLowerCase()}`}>{n.status}</span>}
            </div>
          ),
        },
        className: classes.join(" "),
        sourcePosition: Position.Right,
        targetPosition: Position.Left,
        draggable: true,
        connectable: false,
      };
    });
    const seen = new Set<string>();
    const rfEdges: Edge[] = [];
    for (const e of edges) {
      const id = `${e.source}->${e.target}`;
      if (seen.has(id)) continue;
      seen.add(id);
      rfEdges.push({
        id,
        source: e.source,
        target: e.target,
        label: e.label ?? undefined,
        markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16 },
        className: "fg-edge",
      });
    }
    return { rfNodes, rfEdges };
  }, [nodes, edges, highlight]);

  return (
    <div className="flow" style={{ height }} data-testid={testId}>
      <ReactFlow
        nodes={rfNodes}
        edges={rfEdges}
        fitView
        fitViewOptions={{ padding: 0.2, maxZoom: 1.2 }}
        minZoom={0.2}
        nodesConnectable={false}
        colorMode={theme}
        proOptions={{ hideAttribution: false }}
        onNodeClick={(_, n) => {
          const g = nodes.find((x) => x.id === n.id);
          if (g && onNodeClick) onNodeClick(g);
        }}
      >
        <Background gap={18} size={1} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}

/** Builds a step graph from pipeline steps: an edge wherever one step's output feeds another's input. */
export function stepGraph(
  steps: { name: string; inputs: string[]; outputs: string[] }[],
  statusByStep?: Record<string, string>,
): { nodes: GraphNode[]; edges: GraphEdge[] } {
  const nodes: GraphNode[] = steps.map((s) => ({
    id: s.name,
    label: s.name,
    kind: "step",
    status: statusByStep?.[s.name] ?? null,
    title: `${s.name}\nin: ${s.inputs.join(", ") || "—"}\nout: ${s.outputs.join(", ") || "—"}`,
  }));
  const edges: GraphEdge[] = [];
  for (const a of steps) {
    for (const b of steps) {
      if (a === b) continue;
      const shared = a.outputs.filter((o) => b.inputs.includes(o));
      // Step graphs are small; table names are shown in the step tooltip instead of as edge labels.
      if (shared.length) edges.push({ source: a.name, target: b.name });
    }
  }
  if (edges.length === 0) {
    for (let i = 1; i < steps.length; i++) edges.push({ source: steps[i - 1]!.name, target: steps[i]!.name });
  }
  return { nodes, edges };
}
