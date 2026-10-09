#!/usr/bin/env node
// Time the MapLibre preview in headless Chrome: page/style cold load, time to
// a fully drawn viewport per area and zoom, and frame times while panning/zooming.
//
// Usage: node scripts/bench_maplibre_client.js [options]
//   --out FILE.json     write raw results (default render/benchmarks/client-<ts>.json)
//   --areas a,b         werbellinstr,hermannplatz,bridges (default all)
//   --zooms 14,16,17,18 MapLibre zooms for the viewport sweep (default 14,15,16,17,18)
//   --runs N            repeats per measurement (default 3)
//   --dpr N             deviceScaleFactor, 1 or 2 (default 1; 2 also loads the 16 MB @2x sprite)
//   --gpu               use the Metal/ANGLE GPU path instead of SwiftShader software GL
//   --variant a|b|c|d   effects variant (index.html?variant=..., default a)
//   --width/--height    viewport in CSS px (default 1280x800)
//   --base URL          web server (default http://127.0.0.1:8080)
//
// Needs web/ served on :8080 and Martin on :3000 (same as capture_maplibre_block.js).
// Software GL (default) is CPU-bound: frame times are pessimistic compared to a real GPU.
const path = require('path');
const fs = require('fs');
const { execSync } = require('child_process');

const globalRoot = execSync('npm root -g').toString().trim();
const puppeteer = [
  'puppeteer-core',
  path.join(globalRoot, 'puppeteer-core'),
  path.join(globalRoot, '@modelcontextprotocol/server-puppeteer/node_modules/puppeteer-core'),
].reduce((found, id) => found || (() => { try { return require(id); } catch { return null; } })(), null);
if (!puppeteer) { console.error('puppeteer-core not found'); process.exit(2); }

const args = process.argv.slice(2);
const flag = (name, dflt) => { const i = args.indexOf(name); if (i < 0) return dflt; const v = args[i + 1]; args.splice(i, 2); return v; };
const boolFlag = name => { const i = args.indexOf(name); if (i < 0) return false; args.splice(i, 1); return true; };
const gpu = boolFlag('--gpu');
const variant = flag('--variant', 'a');
const base = flag('--base', 'http://127.0.0.1:8080');
const runs = Number(flag('--runs', 3));
const dpr = Number(flag('--dpr', 1));
const W = Number(flag('--width', 1280)), H = Number(flag('--height', 800));
const zooms = flag('--zooms', '14,15,16,17,18').split(',').map(Number);
const AREAS = { werbellinstr: [17, 70425, 43010], hermannplatz: [17, 70422, 43004], bridges: [17, 70441, 43017] };
const areaNames = flag('--areas', Object.keys(AREAS).join(',')).split(',');
const outFile = flag('--out', path.join(__dirname, '..', 'render', 'benchmarks', `client-${new Date().toISOString().replace(/[:.]/g, '-')}.json`));

const centre = ([z, x0, y0]) => {
  const n = 2 ** z, cx = x0 + 1.5, cy = y0 + 1.5;
  return [(cx / n) * 360 - 180, (Math.atan(Math.sinh(Math.PI * (1 - (2 * cy) / n))) * 180) / Math.PI];
};

const chromeDir = path.join(process.env.HOME, '.cache/puppeteer/chrome');
const chrome = fs.readdirSync(chromeDir).sort().pop();
const executablePath = path.join(chromeDir, chrome, 'chrome-mac-arm64',
  'Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing');

const median = a => { const s = [...a].sort((x, y) => x - y); return s.length ? s[Math.floor(s.length / 2)] : NaN; };
const pct = (a, p) => { const s = [...a].sort((x, y) => x - y); return s[Math.min(s.length - 1, Math.floor(s.length * p))]; };
const r1 = v => Math.round(v * 10) / 10;

// Network accounting through CDP: wire bytes and request counts by category.
// MapLibre fetches vector tiles from web workers, which the page session does not see,
// so every worker target gets its own Network session feeding the same counters.
async function trackNetwork(browser, page) {
  const reqs = new Map();
  let by = {};
  const cat = url => url.includes('/style.json') ? 'style' : /sprite/.test(url) ? 'sprite'
    : /127\.0\.0\.1:3000/.test(url) ? 'tiles' : /\/fonts?\//.test(url) || /\.pbf$/.test(url) ? 'fonts'
    : /unpkg|maplibre/.test(url) ? 'lib' : 'other';
  const wire = async session => {
    await session.send('Network.enable');
    session.on('Network.requestWillBeSent', e => reqs.set(session.id() + e.requestId, e.request.url));
    session.on('Network.loadingFinished', e => {
      const url = reqs.get(session.id() + e.requestId); if (!url) return;
      const c = cat(url); by[c] ??= { reqs: 0, bytes: 0 }; by[c].reqs++; by[c].bytes += e.encodedDataLength;
    });
  };
  await wire(await page.createCDPSession());
  const attach = async t => { if (t.type() === 'worker' || t.url().startsWith('blob:')) { try { await wire(await t.createCDPSession()); } catch {} } };
  browser.on('targetcreated', attach);
  for (const t of browser.targets()) await attach(t);
  return { reset: () => { by = {}; }, snapshot: () => JSON.parse(JSON.stringify(by)) };
}

async function newPage(browser, cacheEnabled, context) {
  const page = await (context || browser).newPage();
  await page.setViewport({ width: W, height: H, deviceScaleFactor: dpr });
  await page.setCacheEnabled(cacheEnabled);
  const net = await trackNetwork(browser, page);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  return { page, net, errors };
}

// index.html stacks several MapLibre maps (one per opacity group); "drawn" means all of them have
// loaded their tiles. MapLibre only fires `idle` on a not-loaded -> loaded transition, so a
// camera move that needs no new tiles would never fire it; poll the state per frame instead.
// Returns ms from performing `action` until every map is loaded and stayed so for 2 frames.
const settleTime = (page, action, timeoutMs) => page.evaluate((action, timeoutMs) => new Promise((resolve, reject) => {
  const maps = window.__maps || [map];
  const t0 = performance.now();
  const [kind, lon, lat, zoom] = action;
  if (kind === 'jump') map.jumpTo({ center: [lon, lat], zoom, bearing: 0, pitch: 0 });
  let stable = 0;
  const tick = () => {
    if (performance.now() - t0 > timeoutMs) return reject(new Error('settle timeout'));
    const ok = maps.every(m => m.loaded() && m.areTilesLoaded() && !m.isMoving());
    stable = ok ? stable + 1 : 0;
    if (stable >= 2) return resolve(performance.now() - t0);
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}), action, timeoutMs);

async function coldLoad(browser) {
  // First-time visitor: fresh incognito context (empty HTTP cache, cache enabled so identical in-flight
  // requests such as the sprite fetched by each stacked map can be shared). Navigation start -> map object
  // -> style loaded -> first drawn.
  const context = await browser.createBrowserContext();
  const { page, net, errors } = await newPage(browser, true, context);
  const t0 = Date.now();
  await page.goto(`${base}/index.html?variant=${variant}`, { waitUntil: 'domcontentloaded', timeout: 120000 });
  await page.waitForFunction('Array.isArray(window.__maps)', { timeout: 60000 });
  const tMap = Date.now() - t0;
  await page.waitForFunction('window.__maps.every(m => m.isStyleLoaded())', { timeout: 120000 });
  const tStyle = Date.now() - t0;
  await settleTime(page, ['wait'], 240000);
  const tDrawn = Date.now() - t0;
  const nav = await page.evaluate(() => {
    const n = performance.getEntriesByType('navigation')[0];
    return { domContentLoaded: n.domContentLoadedEventEnd };
  });
  const result = { mapObjectMs: tMap, styleLoadedMs: tStyle, firstDrawnMs: tDrawn, ...nav, network: net.snapshot(), pageErrors: errors.length };
  await page.close();
  await context.close();
  return result;
}

async function viewportSweep(browser) {
  // One page; for each area x zoom: jump far away (frees view), then time jump -> idle with HTTP cache off.
  const { page, net, errors } = await newPage(browser, false);
  await page.goto(`${base}/index.html?variant=${variant}`, { waitUntil: 'domcontentloaded', timeout: 120000 });
  await page.waitForFunction('Array.isArray(window.__maps) && window.__maps.every(m => m.isStyleLoaded())', { timeout: 120000 });
  await settleTime(page, ['wait'], 240000);
  const out = [];
  for (const name of areaNames) {
    const [lon, lat] = centre(AREAS[name]);
    for (const z of zooms) {
      for (let i = 0; i < runs; i++) {
        await settleTime(page, ['jump', 0, 0, 3], 120000);          // leave: nothing of this area stays displayed
        net.reset();
        const ms = await settleTime(page, ['jump', lon, lat, z], 240000);
        const n = net.snapshot();
        out.push({ area: name, z, run: i, settleMs: r1(ms), tileReqs: n.tiles?.reqs ?? 0, tileBytes: n.tiles?.bytes ?? 0,
                   fontReqs: n.fonts?.reqs ?? 0 });
      }
    }
  }
  await page.close();
  return { rows: out, pageErrors: errors.length };
}

async function redrawCost(browser) {
  // Frame cost without the vsync cap: synchronous redraw of every canvas + gl.finish(), per area at z15 and z17.
  const { page } = await newPage(browser, true);
  await page.goto(`${base}/index.html?variant=${variant}`, { waitUntil: 'domcontentloaded', timeout: 120000 });
  await page.waitForFunction('Array.isArray(window.__maps) && window.__maps.every(m => m.isStyleLoaded())', { timeout: 120000 });
  const out = {};
  for (const name of areaNames) {
    const [lon, lat] = centre(AREAS[name]);
    for (const z of [15, 17]) {
      await settleTime(page, ['jump', lon, lat, z], 240000);
      const ms = await page.evaluate(() => {
        const maps = window.__maps;
        const gls = maps.map(m => m.painter?.context?.gl || m.getCanvas().getContext('webgl2'));
        const times = [];
        const count = {bindFramebuffer: 0, clear: 0};
        const restore = gls.flatMap(gl => Object.keys(count).map(n => { const f = gl[n].bind(gl); gl[n] = (...a) => { count[n]++; return f(...a); }; return () => { gl[n] = f; }; }));
        for (let i = 0; i < 25; i++) {
          const t0 = performance.now();
          for (let k = 0; k < maps.length; k++) { maps[k].redraw(); gls[k].finish(); }
          times.push(performance.now() - t0);
        }
        restore.forEach(f => f());
        times.sort((a, b) => a - b);
        window.__redrawCounts = {all: times.map(Math.round).join(" "), perFrame: Object.fromEntries(Object.entries(count).map(([k, v]) => [k, Math.round(v / 25)])), center: map.getCenter(), zoom: map.getZoom()};
        return times.slice(5);  // drop warm-up outliers at the fast end
      });
      out[`${name}-z${z}`] = r1(median(ms));
      console.log(name, z, r1(median(ms)), JSON.stringify(await page.evaluate(() => window.__redrawCounts)));
    }
  }
  await page.close();
  return out;
}

async function motion(browser) {
  // Pan one viewport width at z17 and a z16<->z18 zoom sweep; record frame intervals via rAF.
  const { page } = await newPage(browser, true);
  await page.goto(`${base}/index.html?variant=${variant}`, { waitUntil: 'domcontentloaded', timeout: 120000 });
  await page.waitForFunction('Array.isArray(window.__maps) && window.__maps.every(m => m.isStyleLoaded())', { timeout: 120000 });
  const [lon, lat] = centre(AREAS.hermannplatz);
  const res = {};
  for (const [label, action] of [['pan-z17', { zoom: 17, to: { pan: true } }], ['zoom-16-18', { zoom: 16, to: { zoomTo: 18 } }]]) {
    const samples = [];
    for (let i = 0; i < runs; i++) {
      await settleTime(page, ['jump', lon, lat, action.zoom], 240000);
      const frames = await page.evaluate((to, lon, lat) => new Promise(resolve => {
        const times = [];
        let last = performance.now(), running = true;
        const tick = t => { if (!running) return; times.push(t - last); last = t; requestAnimationFrame(tick); };
        requestAnimationFrame(tick);
        const done = () => { running = false; resolve(times.slice(1)); };
        if (to.pan) map.panBy([map.getContainer().clientWidth, 0], { duration: 4000, easing: t => t });
        else map.easeTo({ zoom: to.zoomTo, duration: 4000, easing: t => t });
        map.once('moveend', () => setTimeout(done, 300));
      }), action.to, lon, lat);
      samples.push(frames);
    }
    const all = samples.flat();
    res[label] = { frames: all.length, meanFps: r1(1000 / (all.reduce((a, b) => a + b, 0) / all.length)),
                   p50ms: r1(median(all)), p95ms: r1(pct(all, .95)), p99ms: r1(pct(all, .99)),
                   over50ms: all.filter(v => v > 50).length };
  }
  await page.close();
  return res;
}

(async () => {
  const glArgs = gpu ? ['--use-angle=metal', '--enable-gpu-rasterization', '--ignore-gpu-blocklist']
                     : ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'];
  const browser = await puppeteer.launch({ executablePath, headless: true, protocolTimeout: 600000, args: glArgs });
  const result = { when: new Date().toISOString(), variant, viewport: [W, H], dpr, gl: gpu ? 'metal' : 'swiftshader', runs };
  const renderer = await (async () => {
    const p = await browser.newPage(); await p.goto('about:blank');
    const r = await p.evaluate(() => { const c = document.createElement('canvas').getContext('webgl'); const e = c && c.getExtension('WEBGL_debug_renderer_info'); return c ? (e ? c.getParameter(e.UNMASKED_RENDERER_WEBGL) : 'webgl') : 'no webgl'; });
    await p.close(); return r;
  })();
  result.renderer = renderer;
  console.log('renderer:', renderer);

  // BENCH_ONLY=redraw measures the frame cost in a fresh browser, without the earlier phases
  if (process.env.BENCH_ONLY === 'redraw') {
    result.redrawMs = await redrawCost(browser);
    await browser.close();
    console.log('redraw cost (ms per full frame, median; CPU + GPU, no vsync):', JSON.stringify(result.redrawMs));
    fs.mkdirSync(path.dirname(outFile), { recursive: true });
    fs.writeFileSync(outFile, JSON.stringify(result, null, 1));
    return;
  }
  console.log('cold page loads...');
  result.coldLoads = [];
  for (let i = 0; i < runs; i++) result.coldLoads.push(await coldLoad(browser));

  console.log('viewport sweep...');
  result.sweep = await viewportSweep(browser);

  console.log('motion...');
  result.motion = await motion(browser);

  console.log('redraw cost...');
  result.redrawMs = await redrawCost(browser);
  await browser.close();

  // Summary
  const med = k => r1(median(result.coldLoads.map(c => c[k])));
  console.log(`\ncold load (median of ${runs}): map object ${med('mapObjectMs')} ms, style loaded ${med('styleLoadedMs')} ms, first drawn ${med('firstDrawnMs')} ms`);
  const net0 = result.coldLoads[0].network;
  for (const [k, v] of Object.entries(net0)) console.log(`  ${k}: ${v.reqs} requests, ${(v.bytes / 1024).toFixed(0)} KiB`);
  // run 0 of every area/zoom is a first visit (tiles fetched, decoded, drawn); later runs revisit the
  // same view, where MapLibre's in-memory tile cache survives the "leave" jump and only drawing remains.
  console.log('\nviewport -> drawn, ms median [max] | first visit (n = areas) vs revisit (tile cache warm)');
  const groups = {};
  for (const r of result.sweep.rows) (groups[r.z] ??= []).push(r);
  for (const z of Object.keys(groups).sort((a, b) => a - b)) {
    const first = groups[z].filter(r => r.run === 0), again = groups[z].filter(r => r.run > 0);
    const f = (g, k) => g.length ? r1(median(g.map(r => r[k]))) : '-';
    console.log(`  z${z}: first ${f(first, 'settleMs')} [${first.length ? r1(Math.max(...first.map(r => r.settleMs))) : '-'}] ms, ` +
      `${f(first, 'tileReqs')} tile reqs, ${first.length ? r1(median(first.map(r => r.tileBytes)) / 1024) : '-'} KiB | revisit ${f(again, 'settleMs')} ms`);
  }
  console.log('\nredraw cost (ms per full frame, median; CPU + GPU, no vsync):', JSON.stringify(result.redrawMs));
  console.log('\nmotion:', JSON.stringify(result.motion, null, 1));
  fs.mkdirSync(path.dirname(outFile), { recursive: true });
  fs.writeFileSync(outFile, JSON.stringify(result, null, 1));
  console.log('wrote', outFile);
})().catch(e => { console.error(e); process.exit(1); });
