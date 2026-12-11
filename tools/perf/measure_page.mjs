/** Measure what a page actually costs a student's browser, in wire bytes.
 *
 * Uses CDP `Network.loadingFinished.encodedDataLength`, which includes the
 * response headers and the transfer encoding — unlike `PerformanceResourceTiming`
 * alone, and unlike counting only response bodies. Getting this wrong is how the
 * first LSC round reported a 7.70 Mbps "burst" that was really an unaccounted
 * 220 B of headers per response.
 *
 * Usage:
 *   node tools/perf/measure_page.mjs --url http://127.0.0.1:8000/classrooms/1
 *   node tools/perf/measure_page.mjs --url ... --out runs/page.json --warm
 */
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { chromium } from 'playwright';

function parseArgs(argv) {
  const options = { url: null, out: null, warm: false, timeout: 45_000, headers: {} };
  for (let index = 0; index < argv.length; index += 1) {
    const flag = argv[index];
    const next = () => {
      index += 1;
      if (index >= argv.length) throw new Error(`Missing value for ${flag}`);
      return argv[index];
    };
    if (flag === '--url') options.url = next();
    else if (flag === '--out') options.out = next();
    else if (flag === '--warm') options.warm = true;
    else if (flag === '--timeout') options.timeout = Number(next());
    else if (flag === '--header') {
      const pair = next();
      const separator = pair.indexOf(':');
      if (separator < 1) throw new Error(`--header expects "Name: value", got ${pair}`);
      options.headers[pair.slice(0, separator).trim()] = pair.slice(separator + 1).trim();
    } else if (flag === '--help' || flag === '-h') {
      console.log('usage: node tools/perf/measure_page.mjs --url <url> [--out file.json] [--warm] [--header "Cookie: ..."]');
      process.exit(0);
    } else {
      throw new Error(`Unknown argument: ${flag}`);
    }
  }
  if (!options.url) throw new Error('--url is required');
  if (!Number.isFinite(options.timeout) || options.timeout <= 0) throw new Error('--timeout must be positive');
  return options;
}

async function measureOnce(context, options) {
  const page = await context.newPage();
  const client = await context.newCDPSession(page);
  await client.send('Network.enable');

  const requestById = new Map();
  const measured = [];
  const failed = [];

  client.on('Network.requestWillBeSent', event => {
    if (event.redirectResponse) {
      measured.push({ url: event.redirectResponse.url, type: event.type, bytes: event.redirectResponse.encodedDataLength });
    }
    requestById.set(event.requestId, { url: event.request.url, type: event.type });
  });
  client.on('Network.loadingFinished', event => {
    const request = requestById.get(event.requestId);
    if (!request) return;
    measured.push({ ...request, bytes: event.encodedDataLength });
    requestById.delete(event.requestId);
  });
  client.on('Network.loadingFailed', event => {
    const request = requestById.get(event.requestId);
    if (request) failed.push({ ...request, reason: event.errorText });
    requestById.delete(event.requestId);
  });

  const started = Date.now();
  await page.goto(options.url, { waitUntil: 'domcontentloaded', timeout: options.timeout });
  let settled = true;
  try {
    await page.waitForLoadState('networkidle', { timeout: Math.max(1, started + options.timeout - Date.now()) });
  } catch (error) {
    if (error.name !== 'TimeoutError') throw error;
    settled = false;
  }
  const elapsed = Date.now() - started;
  const pending = [...requestById.values()];

  const resources = measured.sort((left, right) => right.bytes - left.bytes);
  const byType = {};
  let total = 0;
  for (const resource of resources) {
    total += resource.bytes;
    byType[resource.type] = (byType[resource.type] || 0) + resource.bytes;
  }

  await page.close();
  return {
    elapsed_ms: elapsed,
    settled,
    pending,
    failed,
    totals: { requests: resources.length, bytes: total },
    by_type: byType,
    resources,
  };
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext({ extraHTTPHeaders: options.headers });
    const cold = await measureOnce(context, options);
    const report = {
      url: options.url,
      generated_at: new Date().toISOString(),
      cold,
    };
    if (options.warm) {
      report.warm = await measureOnce(context, options);
    }
    const text = JSON.stringify(report, null, 2);
    if (options.out) {
      const target = resolve(options.out);
      mkdirSync(dirname(target), { recursive: true });
      writeFileSync(target, `${text}\n`, 'utf8');
      const mode = report.warm
        ? `cold ${cold.totals.bytes} B / warm ${report.warm.totals.bytes} B`
        : `cold ${cold.totals.bytes} B`;
      console.log(`${options.url}: ${mode}, ${cold.totals.requests} requests -> ${target}`);
      if (!cold.settled || report.warm?.settled === false) console.warn('Measurement window ended before network idle. Totals include completed requests only.');
    } else {
      console.log(text);
    }
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error instanceof Error ? error.message : error);
  process.exit(1);
});
