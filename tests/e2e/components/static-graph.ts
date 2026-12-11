import fs from 'node:fs';

export interface StaticGraphManifest {
  schema?: number;
  revision: string;
  entries: Record<string, string>;
  fileHashes?: Record<string, string>;
  recipeHash?: string;
  sourceHashes?: Record<string, string>;
}

const graphPathCache = new WeakMap<StaticGraphManifest, Set<string>>();

export function readStaticGraph(manifestPath = 'static/assets/manifest.json'): StaticGraphManifest {
  return JSON.parse(fs.readFileSync(manifestPath, 'utf8')) as StaticGraphManifest;
}

export function graphAssetPaths(graph: StaticGraphManifest): Set<string> {
  let paths = graphPathCache.get(graph);
  if (!paths) {
    paths = new Set(Object.values(graph.entries || {}).map(entry => `/static/${entry}`));
    graphPathCache.set(graph, paths);
  }
  return paths;
}

export function isGraphAssetPath(graph: StaticGraphManifest | null | undefined, pathname: string): boolean {
  if (!graph) return false;
  if (graph.schema === 2) {
    return graphAssetPaths(graph).has(pathname);
  }
  return pathname.startsWith(`/static/assets/${graph.revision}/`);
}

export function pinnedGraph(revision?: string): StaticGraphManifest {
  const graph = readStaticGraph();
  // Historical fixtures can explicitly pin a schema-1 snapshot.
  return revision && revision !== graph.revision ? { schema: 1, revision, entries: {} } : graph;
}

export function graphAssetUrl(graph: StaticGraphManifest, source: string): string {
  if (graph.entries[source]) return `/static/${graph.entries[source]}`;
  if (graph.schema !== 2) return `/static/assets/${graph.revision}/${source}`;
  throw new Error(`Missing immutable asset: ${source}`);
}
