/** Placeholder rows with fixed height, so content does not jump when data arrives. */
export function Skeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div aria-hidden="true">
      {Array.from({ length: rows }, (_, i) => (
        <span key={i} className="skeleton" style={{ width: `${90 - (i % 3) * 15}%` }} />
      ))}
    </div>
  )
}

export function PageSkeleton() {
  return (
    <div className="page" aria-busy="true">
      <span className="skeleton" style={{ width: 220, height: 22 }} />
      <div className="card">
        <div className="card-body">
          <Skeleton rows={6} />
        </div>
      </div>
    </div>
  )
}
