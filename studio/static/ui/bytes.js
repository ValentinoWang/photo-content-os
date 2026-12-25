/** Format byte counts using decimal SI units (1000-based), matching Finder and server _safe_bytes_text. */
export function formatBytes(value) {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return '';
  const n = Number(value);
  if (!Number.isFinite(n) || n < 0) return '';
  if (n >= 1_000_000_000) return `${(n / 1_000_000_000).toFixed(1)} GB`;
  if (n >= 1_000_000) return `${Math.round(n / 1_000_000)} MB`;
  if (n >= 1_000) return `${Math.round(n / 1_000)} KB`;
  return `${Math.trunc(n)} B`;
}
