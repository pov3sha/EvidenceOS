import React, { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { Canvas, useThree } from "@react-three/fiber";
import { OrbitControls, Line, Html } from "@react-three/drei";

export interface ConstellationNode {
  id: string;
  kind: "claim" | "passage" | "document";
  label: string;
  excerpt?: string;
  verdict?: string;
  chunk_id?: string;
  document_id?: string;
  version_id?: string;
  final_rank?: number;
  rerank_score?: number | null;
  depth: number;
}

export interface ConstellationEdge {
  source: string;
  target: string;
  relation: "cites" | "supports" | "contradicts" | "supersedes" | "from_document";
}

interface PositionedNode extends ConstellationNode {
  pos: [number, number, number];
  color: string;
}

function layoutNodes(nodes: ConstellationNode[]): PositionedNode[] {
  const claims = nodes.filter((n) => n.kind === "claim");
  const passages = nodes.filter((n) => n.kind === "passage");
  const docs = nodes.filter((n) => n.kind === "document");

  const out: PositionedNode[] = [];

  claims.forEach((n, i) => {
    const x = (i - (claims.length - 1) / 2) * 1.9;
    const color =
      n.verdict === "supported" ? "#2b6447" : n.verdict === "contradicted" ? "#8c2626" : "#9c6615";
    out.push({ ...n, pos: [x, 2.2, 0], color });
  });

  passages.forEach((n, i) => {
    const angle = (i / Math.max(1, passages.length)) * Math.PI * 2;
    const radius = 2.6;
    // Depth encodes rerank position cleanly
    const z = -((n.final_rank || i + 1) * 0.45);
    out.push({
      ...n,
      pos: [Math.cos(angle) * radius, Math.sin(angle) * 1.1, z],
      color: "#9c6615",
    });
  });

  docs.forEach((n, i) => {
    const x = (i - (docs.length - 1) / 2) * 2.8;
    out.push({ ...n, pos: [x, -2.2, -3.0], color: "#5f6670" });
  });

  return out;
}

function InstancedConstellationScene({
  positioned,
  edges,
  selectedId,
  onSelect,
}: {
  positioned: PositionedNode[];
  edges: ConstellationEdge[];
  selectedId: string | null;
  onSelect: (node: PositionedNode) => void;
}) {
  const meshRef = useRef<THREE.InstancedMesh | null>(null);
  const { invalidate } = useThree();

  const geometry = useMemo(() => new THREE.SphereGeometry(0.24, 20, 20), []);
  const material = useMemo(() => new THREE.MeshStandardMaterial({ roughness: 0.45, metalness: 0.1 }), []);

  useEffect(() => {
    return () => {
      geometry.dispose();
      material.dispose();
    };
  }, [geometry, material]);

  useEffect(() => {
    const mesh = meshRef.current;
    if (!mesh) return;
    const dummy = new THREE.Object3D();
    const color = new THREE.Color();
    positioned.forEach((node, idx) => {
      dummy.position.set(node.pos[0], node.pos[1], node.pos[2]);
      const scale = node.id === selectedId ? 1.45 : node.kind === "document" ? 1.2 : 1.0;
      dummy.scale.setScalar(scale);
      dummy.updateMatrix();
      mesh.setMatrixAt(idx, dummy.matrix);
      color.set(node.color);
      mesh.setColorAt(idx, color);
    });
    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    invalidate();
  }, [positioned, selectedId, invalidate]);

  const posById = useMemo(() => {
    const m = new Map<string, [number, number, number]>();
    positioned.forEach((n) => m.set(n.id, n.pos));
    return m;
  }, [positioned]);

  return (
    <>
      <ambientLight intensity={0.8} />
      <directionalLight position={[5, 8, 6]} intensity={0.9} />

      <instancedMesh
        ref={meshRef}
        args={[geometry, material, Math.max(1, positioned.length)]}
        onClick={(e) => {
          e.stopPropagation();
          if (typeof e.instanceId === "number" && positioned[e.instanceId]) {
            onSelect(positioned[e.instanceId]);
          }
        }}
      />

      {edges.map((edge, idx) => {
        const a = posById.get(edge.source);
        const b = posById.get(edge.target);
        if (!a || !b) return null;
        const color =
          edge.relation === "contradicts"
            ? "#8c2626"
            : edge.relation === "supports"
              ? "#2b6447"
              : edge.relation === "supersedes"
                ? "#9c6615"
                : "#8c857b";
        return <Line key={idx} points={[a, b]} color={color} lineWidth={1.25} transparent opacity={0.65} />;
      })}

      {positioned.map(
        (node) =>
          node.id === selectedId && (
            <Html key={node.id} position={[node.pos[0], node.pos[1] + 0.45, node.pos[2]]} center>
              <div className="px-2.5 py-1 rounded text-[11px] bg-[#141413] text-[#f6f3ee] border border-[#9c6615] max-w-[220px] shadow">
                <div className="uppercase text-[9px] text-[#dfa042]">{node.kind}</div>
                <div className="truncate">{node.label}</div>
              </div>
            </Html>
          )
      )}

      <OrbitControls enableDamping dampingFactor={0.08} onChange={() => invalidate()} />
    </>
  );
}

export default function EvidenceConstellation3D({
  nodes,
  edges,
  onSelectNode,
}: {
  nodes: ConstellationNode[];
  edges: ConstellationEdge[];
  onSelectNode: (node: ConstellationNode) => void;
}) {
  const positioned = useMemo(() => layoutNodes(nodes), [nodes]);
  const [selectedId, setSelectedId] = useState<string | null>(positioned[0]?.id ?? null);
  const [hidden, setHidden] = useState(false);

  useEffect(() => {
    const onVis = () => setHidden(document.visibilityState === "hidden");
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, []);

  if (hidden) {
    return <div className="h-[420px] flex items-center justify-center text-xs text-[var(--ink-muted)]">Paused while hidden.</div>;
  }

  return (
    <div className="h-[420px] w-full rounded border border-[var(--border)] bg-[var(--paper-sunken)] overflow-hidden">
      <Canvas
        frameloop="demand"
        dpr={[1, 1.5]}
        camera={{ position: [0, 0.5, 8], fov: 45 }}
      >
        <InstancedConstellationScene
          positioned={positioned}
          edges={edges}
          selectedId={selectedId}
          onSelect={(n) => {
            setSelectedId(n.id);
            onSelectNode(n);
          }}
        />
      </Canvas>
    </div>
  );
}

