/** Content-address the complete native CSS/ESM graph without bundling legacy globals.
 * Run after Tailwind and Vite. Existing snapshots are never removed by a build.
 *
 * Schema 2 hashes every output independently instead of hanging the whole graph
 * off one shared revision directory. Editing one module therefore invalidates
 * that module and its direct importers, not all ~600 published URLs.
 *
 * The printer/recipe hash is folded into every per-file hash on purpose: a build
 * tool change rewrites output bytes, so it must rotate every URL even when no
 * source file moved.
 */
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, writeFileSync } from 'node:fs';
import { dirname, join, posix, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';
import { brotliCompressSync, constants as zlibConstants, gzipSync } from 'node:zlib';
import zopfli from '@gfx/zopfli';
import { init, parse } from 'es-module-lexer';
import { isNativeLqModule, nativeLqCompiler, printNativeLqModule } from './ui/native_lq_print.mjs';

const RECIPE = 'lanshare-static-graph-v2';
const GRAPH_SCHEMA = 2;
const require = createRequire(import.meta.url);
const lqEncoder = `@gfx/zopfli@${require('@gfx/zopfli/package.json').version}`;
const TEXT_EXT = /\.(?:css|js|mjs|svg|json)$/;
const GENERATED_OR_SOURCE = /(?:\.src\.css|\.test\.js|\.d\.ts|\.map|\.gz|\.br)$/;
// Whole runtime-owned URL, so each file can resolve to its own content hash.
const OWNED_REFERENCE = /\/static\/((?:js|css|vendor|fonts)\/[^\s"'`?#)]+|google_css\.css)/g;
const CSS_URL = /url\(\s*(["']?)([^"'()\s]+)\1\s*\)/g;
const CSS_IMPORT = /@import\s+(["'])([^"']+)\1/g;

function atomicWrite(path, bytes) {
  mkdirSync(dirname(path), { recursive: true });
  const temporary = `${path}.${process.pid}.tmp`;
  writeFileSync(temporary, bytes);
  renameSync(temporary, path);
}

/** Decode without a leading BOM: es-module-lexer silently drops the first
 * import of a BOM-prefixed source, which used to leave that specifier
 * unrewritten and pointing into the wrong per-file hash directory. */
function textOf(bytes) {
  const value = bytes.toString('utf8');
  return value.charCodeAt(0) === 0xfeff ? value.slice(1) : value;
}

function immutableWrite(path, bytes) {
  if (existsSync(path)) {
    if (!readFileSync(path).equals(bytes)) throw new Error(`Immutable asset collision: ${path}`);
    return;
  }
  atomicWrite(path, bytes);
}

function localReference(specifier, owner) {
  if (!specifier || /^(?:[a-z][a-z0-9+.-]*:|\/\/|#)/i.test(specifier)) return null;
  const [path] = specifier.split(/[?#]/);
  if (path.startsWith('/static/')) return posix.normalize(path.slice(8));
  if (path.startsWith('/')) return null;
  return posix.normalize(posix.join(posix.dirname(owner), path));
}

function specifierSuffix(specifier) {
  const cut = specifier.search(/[?#]/);
  return cut < 0 ? '' : specifier.slice(cut);
}

function withoutManualVersion(specifier) {
  const hashAt = specifier.indexOf('#');
  const fragment = hashAt < 0 ? '' : specifier.slice(hashAt);
  const bare = hashAt < 0 ? specifier : specifier.slice(0, hashAt);
  const queryAt = bare.indexOf('?');
  if (queryAt < 0) return specifier;
  const query = new URLSearchParams(bare.slice(queryAt + 1));
  query.delete('v');
  return bare.slice(0, queryAt) + (query.size ? `?${query}` : '') + fragment;
}

export function staticAssetRecipeHash() {
  return createHash('sha256').update(RECIPE + '\0')
    .update(readFileSync(fileURLToPath(import.meta.url))).update('\0')
    .update(readFileSync(new URL('./ui/native_lq_print.mjs', import.meta.url))).update('\0')
    .update(nativeLqCompiler).update('\0').update(lqEncoder).digest('hex');
}

/** Tarjan SCC. Emits components dependencies-first, which is also the safe
 * ordering for computing a content hash that folds in dependency hashes. */
function stronglyConnectedComponents(nodes, edges) {
  let counter = 0;
  const order = new Map();
  const low = new Map();
  const cursor = new Map(nodes.map(node => [node, 0]));
  const stack = [];
  const onStack = new Set();
  const components = [];
  for (const root of nodes) {
    if (order.has(root)) continue;
    const frames = [{ node: root, parent: null }];
    while (frames.length) {
      const frame = frames[frames.length - 1];
      const node = frame.node;
      if (!order.has(node)) {
        order.set(node, counter);
        low.set(node, counter);
        counter += 1;
        stack.push(node);
        onStack.add(node);
      }
      const outgoing = edges.get(node) || [];
      if (cursor.get(node) < outgoing.length) {
        const next = outgoing[cursor.get(node)];
        cursor.set(node, cursor.get(node) + 1);
        if (!order.has(next)) frames.push({ node: next, parent: node });
        else if (onStack.has(next)) low.set(node, Math.min(low.get(node), order.get(next)));
        continue;
      }
      frames.pop();
      if (frame.parent !== null) low.set(frame.parent, Math.min(low.get(frame.parent), low.get(node)));
      if (low.get(node) === order.get(node)) {
        const component = [];
        let member;
        do {
          member = stack.pop();
          onStack.delete(member);
          component.push(member);
        } while (member !== node);
        components.push(component);
      }
    }
  }
  return components;
}

/** Inspect the same complete inputs used by a build, without writing an artifact. */
export async function inspectStaticInputs(staticRoot) {
  await init;
  const root = resolve(staticRoot);
  const sources = new Map();
  const add = relative => {
    if (relative.startsWith('../') || posix.isAbsolute(relative)) throw new Error(`Asset escapes static root: ${relative}`);
    if (sources.has(relative)) return;
    const absolute = join(root, relative);
    if (!existsSync(absolute)) throw new Error(`Missing static graph dependency: ${relative}`);
    sources.set(relative, readFileSync(absolute));
  };
  const walk = relative => {
    if (!existsSync(join(root, relative))) return;
    for (const entry of readdirSync(join(root, relative), { withFileTypes: true })) {
      const path = posix.join(relative, entry.name);
      if (entry.isSymbolicLink()) throw new Error(`Symlink is not a static build input: ${path}`);
      if (entry.isDirectory()) walk(path);
      else if (!GENERATED_OR_SOURCE.test(path) && path !== 'vendor/manifest.json') add(path);
    }
  };
  // Only application code and its fixed vendor/font dependencies are snapshotted.
  // Live login backgrounds, lesson uploads and other media are not copied.
  for (const directory of ['css', 'js', 'vendor', 'fonts']) walk(directory);
  if (existsSync(join(root, 'google_css.css'))) add('google_css.css');

  const moduleImports = new Map();
  const dependencies = new Map();
  // Directories whose code loads siblings through a non-literal dynamic import
  // (``import(`./${name}.js`)``). Their members must share one hash directory,
  // otherwise the relative specifier resolves inside the wrong directory.
  const templateDirectories = new Set();
  // Pairs `[owner, literalFallback]` from `import(runtimeValue || './x.js')`.
  const dynamicSiblings = [];
  const link = (owner, specifier) => {
    const dependency = localReference(specifier, owner);
    if (!dependency) return;
    if (!dependencies.has(owner)) dependencies.set(owner, new Set());
    dependencies.get(owner).add(dependency);
    add(dependency);
  };
  for (const [relative, bytes] of sources) {
    if (/\.(?:js|mjs)$/.test(relative)) {
      const text = textOf(bytes);
      const [imports] = parse(text, relative);
      moduleImports.set(relative, imports);
      for (const item of imports) {
        if (item.n == null) {
          if (item.d >= 0) {
            // `item.d` is the index of the opening paren; read the argument
            // directly because ss/se are statement bounds, not the specifier.
            const close = text.indexOf(')', item.d);
            const argument = text.slice(item.d + 1, close < 0 ? undefined : close).trim();
            if (argument.includes('${')) {
              // A template can name any sibling, so the whole directory has to
              // be published as one unit for `./name.js` to keep resolving.
              const literal = argument.replace(/^[\s`'"]+/, '').replace(/[\s`'"]+$/, '');
              if (!literal.startsWith('./')) {
                throw new Error(
                  `Non-literal dynamic import must load its own directory so relative resolution stays valid: ${relative}`,
                );
              }
              templateDirectories.add(posix.dirname(relative));
            } else {
              // `import(runtimeValue || './fallback.js')`: the runtime value is
              // already absolute, but the literal fallback must stay resolvable,
              // so bind that one sibling into the same hash directory.
              for (const match of argument.matchAll(/['"`](\.\/[^'"`]+)['"`]/g)) {
                const sibling = localReference(match[1], relative);
                if (sibling && sibling !== relative) dynamicSiblings.push([relative, sibling]);
              }
            }
          }
          continue;
        }
        if (!item.n.startsWith('.') && !item.n.startsWith('/static/')) continue;
        link(relative, item.n);
      }
    } else if (relative.endsWith('.css')) {
      for (const match of bytes.toString('utf8').matchAll(/(?:url\(\s*|@import\s+)(?:["']?)([^\s"')]+)["']?\s*\)?/g)) {
        link(relative, match[1]);
      }
    }
  }

  // Runtime-owned absolute paths ("/static/js/x.js" inside a data module) are
  // rewritten to the target's content hash, so they are real graph edges: an
  // edit to the target changes this file's bytes and must rotate its hash.
  for (const [relative, bytes] of sources) {
    if (!TEXT_EXT.test(relative)) continue;
    for (const match of textOf(bytes).matchAll(OWNED_REFERENCE)) {
      const owned = match[1];
      if (!sources.has(owned) || owned === relative) continue;
      if (!dependencies.has(relative)) dependencies.set(relative, new Set());
      dependencies.get(relative).add(owned);
    }
  }

  const recipeHash = staticAssetRecipeHash();
  const sourceHashes = {};
  for (const [relative, bytes] of sources) {
    sourceHashes[relative] = createHash('sha256').update(bytes).digest('hex');
  }

  const nodes = [...sources.keys()].sort((a, b) => a.localeCompare(b, 'en'));
  const edges = new Map(nodes.map(node => [node, [...(dependencies.get(node) || [])].sort()]));
  // A directory that lazy-loads siblings by template string must be published
  // as one unit: its members share a single hash directory so `./name.js`
  // still resolves. This intentionally trades per-file caching inside that
  // directory for correctness.
  for (const directory of [...templateDirectories].sort()) {
    const members = nodes.filter(node => posix.dirname(node) === directory);
    if (members.length < 2) continue;
    for (const member of members) {
      const linked = new Set(edges.get(member));
      for (const other of members) if (other !== member) linked.add(other);
      edges.set(member, [...linked].sort());
    }
  }
  // `import(runtimeValue || './fallback.js')` only needs the fallback to stay
  // resolvable, so bind that one pair instead of collapsing the directory.
  for (const [owner, sibling] of dynamicSiblings) {
    if (!edges.has(owner) || !edges.has(sibling)) continue;
    edges.set(owner, [...new Set([...edges.get(owner), sibling])].sort());
    edges.set(sibling, [...new Set([...edges.get(sibling), owner])].sort());
  }
  // Native LQ runtime modules (`js/lq/*.js` plus shared overlay/popover helpers)
  // already ship and compress as one eager shell unit. Publishing them in one
  // hash directory keeps intra-shell relative imports short (within the 18 KiB
  // LQ entry budget) while external consumers still resolve the same URL.
  const nativeLqMembers = nodes.filter(node => isNativeLqModule(node));
  if (nativeLqMembers.length >= 2) {
    for (const member of nativeLqMembers) {
      const linked = new Set(edges.get(member));
      for (const other of nativeLqMembers) if (other !== member) linked.add(other);
      edges.set(member, [...linked].sort());
    }
  }
  const components = stronglyConnectedComponents(nodes, edges);
  const fileHashes = new Map();
  for (const component of components) {
    const members = [...component].sort();
    const own = members.map(member => `${member}\0${sourceHashes[member]}`).sort();
    const external = new Set();
    for (const member of members) {
      for (const dependency of edges.get(member) || []) {
        if (!members.includes(dependency)) external.add(dependency);
      }
    }
    const inherited = [...external].sort().map(dep => `${dep}\0${fileHashes.get(dep)}`);
    // The recipe hash is folded in so a printer change rotates every URL even
    // when no source byte moved; a normal edit only rotates its own SCC.
    const digest = createHash('sha256')
      .update(recipeHash).update('\0')
      .update(own.join('\0')).update('\0')
      .update(inherited.join('\0'))
      .digest('hex');
    for (const member of members) fileHashes.set(member, digest);
  }

  const revisionHash = createHash('sha256').update(recipeHash).update('\0');
  // Bind the Vite entry graph to this native graph revision without rotating
  // individual native file hashes when only Vite assets change.
  const viteManifest = join(root, 'dist', 'manifest.json');
  if (existsSync(viteManifest)) revisionHash.update(readFileSync(viteManifest)).update('\0');
  const revision = revisionHash
    .update(nodes.map(node => `${node}\0${fileHashes.get(node)}`).join('\0'))
    .digest('hex');

  return { root, sources, moduleImports, dependencies, fileHashes, revision, recipeHash, sourceHashes };
}

function hashedUrl(relative, hash, suffix = '') {
  return `/static/assets/${hash}/${relative}${suffix}`;
}

export async function buildStaticAssets(staticRoot) {
  const { root, sources, moduleImports, fileHashes, revision, recipeHash, sourceHashes } =
    await inspectStaticInputs(staticRoot);
  const resolveHashed = (specifier, owner) => {
    const dependency = localReference(specifier, owner);
    if (!dependency || !fileHashes.has(dependency)) return null;
    return hashedUrl(dependency, fileHashes.get(dependency), specifierSuffix(specifier));
  };
  // Runtime-owned absolute paths are already static-root relative.
  const resolveOwned = owned => (fileHashes.has(owned)
    ? hashedUrl(owned, fileHashes.get(owned), specifierSuffix(owned))
    : null);

  const entries = {};
  let totalBytes = 0;
  for (const [relative, original] of sources) {
    let bytes = original;
    if (TEXT_EXT.test(relative)) {
      let text = textOf(original);
      for (const item of [...(moduleImports.get(relative) || [])].reverse()) {
        if (item.n == null || (!item.n.startsWith('.') && !item.n.startsWith('/static/'))) continue;
        const normalized = withoutManualVersion(item.n);
        const dependency = localReference(normalized, relative);
        const sameHashDir = normalized.startsWith('.') && dependency && fileHashes.get(dependency) === fileHashes.get(relative);
        const specifier = sameHashDir ? normalized : (resolveHashed(normalized, relative) || normalized);
        // Dynamic import spans include string quotes; static import spans do not.
        const replacement = item.d >= 0 ? JSON.stringify(specifier) : specifier;
        text = text.slice(0, item.s) + replacement + text.slice(item.e);
      }
      if (relative.endsWith('.css')) {
        text = text.replace(CSS_URL, (whole, _quote, reference) => {
          const resolved = resolveHashed(reference, relative);
          return resolved ? `url(${resolved})` : whole;
        });
        text = text.replace(CSS_IMPORT, (whole, quote, reference) => {
          const resolved = resolveHashed(reference, relative);
          return resolved ? `@import ${quote}${resolved}${quote}` : whole;
        });
      }
      // Runtime-owned absolute paths ("/static/js/x.js" inside a data module)
      // must follow the same per-file hash as the import graph.
      text = text.replace(OWNED_REFERENCE, (whole, owned) => resolveOwned(owned) || whole);
      // Print only after every import/runtime-owned URL has its final spelling.
      text = printNativeLqModule(relative, text);
      bytes = Buffer.from(text);
    }
    const output = `assets/${fileHashes.get(relative)}/${relative}`;
    immutableWrite(join(root, output), bytes);
    if (TEXT_EXT.test(relative) && (bytes.length >= 256 || isNativeLqModule(relative))) {
      const compressed = isNativeLqModule(relative)
        ? Buffer.from(await zopfli.gzipAsync(bytes, { numiterations: 15 }))
        : gzipSync(bytes, { level: 9 });
      immutableWrite(join(root, `${output}.gz`), compressed);
      const brotliBytes = brotliCompressSync(bytes, {
        params: {
          [zlibConstants.BROTLI_PARAM_QUALITY]: 11,
          [zlibConstants.BROTLI_PARAM_MODE]: zlibConstants.BROTLI_MODE_TEXT,
          [zlibConstants.BROTLI_PARAM_SIZE_HINT]: bytes.length,
        },
      });
      immutableWrite(join(root, `${output}.br`), brotliBytes);
    }
    entries[relative] = output;
    totalBytes += bytes.length;
  }
  // Vite's generated immutable files use the same precompression contract.
  const viteAssets = join(root, 'dist', 'assets');
  if (existsSync(viteAssets)) {
    for (const entry of readdirSync(viteAssets, { withFileTypes: true })) {
      if (!entry.isFile() || !TEXT_EXT.test(entry.name)) continue;
      const bytes = readFileSync(join(viteAssets, entry.name));
      atomicWrite(join(viteAssets, `${entry.name}.gz`), gzipSync(bytes, { level: 9 }));
      atomicWrite(
        join(viteAssets, `${entry.name}.br`),
        brotliCompressSync(bytes, {
          params: {
            [zlibConstants.BROTLI_PARAM_QUALITY]: 11,
            [zlibConstants.BROTLI_PARAM_MODE]: zlibConstants.BROTLI_MODE_TEXT,
            [zlibConstants.BROTLI_PARAM_SIZE_HINT]: bytes.length,
          },
        }),
      );
    }
  }
  const manifest = {
    schema: GRAPH_SCHEMA,
    revision,
    entries,
    fileHashes: Object.fromEntries([...fileHashes].sort(([a], [b]) => a.localeCompare(b, 'en'))),
    recipeHash,
    sourceHashes,
  };
  atomicWrite(join(root, 'assets', 'manifest.json'), Buffer.from(JSON.stringify(manifest, null, 2) + '\n'));
  return { revision, files: sources.size, bytes: totalBytes };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const result = await buildStaticAssets(process.argv[2] || 'static');
  console.log(`Static graph ${result.revision}: ${result.files} files, ${result.bytes} bytes (gzip + brotli-11 prepared)`);
}
