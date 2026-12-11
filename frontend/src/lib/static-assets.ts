/** Resolve every legacy island controller against the document's pinned graph. */
export function legacyModuleUrl(path: string): string {
  const hash = window.__LS_LEGACY_MODULE_HASHES?.[path];
  if (hash && /^[a-f0-9]{64}$/.test(hash)) {
    return `/static/assets/${hash}/js/${path}`;
  }
  const revision = window.__LS_ASSET_REV || 'dev';
  return /^[a-f0-9]{64}$/.test(revision) && !window.__LS_LEGACY_MODULE_HASHES
    ? `/static/assets/${revision}/js/${path}`
    : `/static/js/${path}?v=${encodeURIComponent(revision)}`;
}
