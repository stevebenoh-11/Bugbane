/** Column per node = longest call-chain depth from an entry point (gateway → orders → payments → db). */
export function layoutDepths(
  ids: readonly string[],
  edges: readonly { source: string; target: string }[],
): Map<string, number> {
  const depth = new Map<string, number>(ids.map((id) => [id, 0]))
  // Bellman-Ford style relaxation, bounded so a cycle cannot loop forever.
  for (let i = 0; i < ids.length; i++) {
    let changed = false
    for (const e of edges) {
      const d = (depth.get(e.source) ?? 0) + 1
      if (depth.has(e.target) && d > (depth.get(e.target) ?? 0) && d < ids.length) {
        depth.set(e.target, d)
        changed = true
      }
    }
    if (!changed) break
  }
  return depth
}
