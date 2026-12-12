/** A trial's equity line in a few pixels (Laboratorio page and TV): one point per day, no axes. Green when the last
 * value is at or above the first, red under it; nothing with fewer than two points. */
export function Linea({ points, label, width = 120, height = 28 }: { points: { equity_eur: string }[]; label: string; width?: number; height?: number }) {
  const values = points.map((p) => Number(p.equity_eur)).filter((v) => Number.isFinite(v));
  if (values.length < 2) return null;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const step = width / (values.length - 1);
  const path = values.map((v, i) => `${(i * step).toFixed(1)},${(height - 2 - ((v - min) / span) * (height - 4)).toFixed(1)}`).join(" ");
  const up = values[values.length - 1] >= values[0];
  return (
    <svg role="img" aria-label={label} width={width} height={height} viewBox={`0 0 ${width} ${height}`} className="shrink-0">
      <polyline points={path} fill="none" stroke={up ? "#22c55e" : "#ef4444"} strokeWidth={1.5} />
    </svg>
  );
}
