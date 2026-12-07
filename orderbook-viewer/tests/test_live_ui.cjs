const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const assets = path.join(__dirname, '../assets');
const mainnet = {key: 'mainnet', chain_id: 1, label: 'Ethereum'};

function harness() {
  const nodes = new Map();
  const relayouts = [];
  const reactCalls = [];
  const element = (id) => ({
    id,
    dataset: {}, children: [],
    classList: {toggle() {}, add() {}, remove() {}},
    parentElement: {classList: {toggle() {}, add() {}, remove() {}}},
    value: '', textContent: '', title: '', hidden: false, inert: false, checked: false,
    options: [], style: {}, layout: {shapes: [], annotations: []},
    _fullLayout: {
      xaxis: {d2p: v => (v - 1000) / 10, _length: 500},
      yaxis: {d2p: v => (v - 1000) / 10, _length: 500},
    },
    data: [],
    addEventListener() {},
    contains() { return false; },
    replaceChildren() { this.options = []; this.children = []; },
    append(...o) { this.options.push(...o); this.children.push(...o); if (!this.value && o[0] && o[0].value) this.value = o[0].value; },
    querySelector() { return {textContent: ''}; },
    closest() { return {classList: {toggle() {}, remove() {}}}; },
  });
  const document = {
    hidden: false,
    getElementById(id) { if (!nodes.has(id)) nodes.set(id, element(id)); return nodes.get(id); },
    createElement: element,
    createTextNode: text => ({textContent: text}),
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {},
  };
  const pending = [];
  const Plotly = {
    react(el, traces, layout) {
      const node = typeof el === 'string' ? document.getElementById(el) : el;
      node.data = traces;
      node.layout = layout;
      reactCalls.push({traces, layout});
      return Promise.resolve();
    },
    relayout(el, patch) {
      relayouts.push(patch);
      return Promise.resolve();
    },
  };
  const context = {
    document, window: {innerWidth: 1200}, Plotly, URLSearchParams, URL, AbortController,
    setTimeout, clearTimeout, requestAnimationFrame: fn => { fn(); return 1; }, cancelAnimationFrame() {},
    Date, console, CSS: {escape: s => s.replace(/["\\]/g, '\\$&')},
    location: {href: 'https://cowswap.koeppelmann.dev/orderbook/pro/index.html?token=eth', search: '?token=eth'},
    fetch: (url, options) => new Promise(resolve => pending.push({url, options, resolve})),
    CowProTakeUI: {clearOrder() {}},
    history: {replaceState() {}},
  };
  vm.createContext(context);
  let source = fs.readFileSync(path.join(assets, 'depth.js'), 'utf8');
  source = source.replace(
    /  start\(\)\.catch\([\s\S]*?\n\}\)\(\);\s*$/,
    `  renderCommon = () => {
    window.__commonCalls = (window.__commonCalls || 0) + 1;
    return {
      mode: {normalized_orders: [], quote_usdc_equivalent_rates: {}},
      rows: [], base: false, log: false, twaps: [], hasReference: true, ref: 2000,
      amm: null, bid: 1995, ask: 2005, center: 2000, bounds: [1900, 2100],
      traces: [{
        type: 'scatter', mode: 'lines', x: [1995, 1995], y: [0, 5000],
        customdata: [['Before', 'uid1', '$1,995', '$0', '$5k', '0x1', 'Depth', 0, 'ETH', 1, 'uid1', 'USDC'],
                     ['USDC', 'uid1', '$1,995', '$5k', '$5k', '0x1', 'Total', 5000, 'ETH', 1, 'uid1', 'USDC']],
        name: 'Bids', fill: 'tozeroy', meta: {compressed: false, unit: 1, base: false, side: 'bid', nominal: false}
      }],
      logFloor: 1,
    };
  };
  updateVisibleCount = () => {};
  bindChartHandlers = () => {};
  window.test = {
    loadNetwork, pollSnapshot, pollPrice, renderLive, handleLiveZoom, highlightOrder, priceSeriesLines, escHtml, ensureBandPanel,
    setState(s) {
      if ('NET' in s) NET = s.NET;
      if ('data' in s) data = s.data;
      if ('viewMode' in s) viewMode = s.viewMode;
      if ('priceRange' in s) priceRange = s.priceRange;
      if ('priceData' in s) priceData = s.priceData;
      if ('settleData' in s) settleData = s.settleData;
      if ('hoverActive' in s) hoverActive = s.hoverActive;
      if ('fillColor' in s) fillColor = s.fillColor;
      if ('fillTop' in s) fillTop = s.fillTop;
      if ('cexBandBps' in s) cexBandBps = s.cexBandBps;
      if ('lastSnapshotId' in s) lastSnapshotId = s.lastSnapshotId;
      if ('livePriceRange' in s) livePriceRange = s.livePriceRange;
      if ('liveCommonCache' in s) liveCommonCache = s.liveCommonCache;
    },
    getState: () => ({viewMode, priceRange, lastSnapshotId, livePriceRange, commonCalls: window.__commonCalls || 0}),
  };
})();`
  );
  vm.runInContext(source, context);
  return {api: context.window.test, context, nodes, pending, relayouts, reactCalls};
}

test('pollSnapshot skips duplicate orderbook.json download when generated_at matches', async () => {
  const h = harness();
  const genAt = 1796648769.0;
  const load = h.api.loadNetwork(false, mainnet);
  h.pending.findLast(r => r.url === 'mainnet/orderbook.json').resolve({
    ok: true,
    json: async () => ({
      auction_id: 1, as_of_timestamp: 1796648760, generated_at: genAt,
      metadata: {usdc: {symbol: 'USDC'}},
      pairs: [{id: 'eth', label: 'ETH', base_symbol: 'ETH', base_decimals: 18, reference_usdc_equivalent: '2000', modes: {enriched: {normalized_orders: [], quote_usdc_equivalent_rates: {}}}, quote_modes: {}}],
    }),
  });
  await load;
  const beforeFetches = h.pending.filter(r => r.url.startsWith('mainnet/orderbook.json')).length;
  const poll = h.api.pollSnapshot();
  h.pending.findLast(r => r.url === 'mainnet/status.json').resolve({
    ok: true,
    json: async () => ({snapshot_id: 'snap-abc', generated_at: genAt, last_success: genAt + 0.2, refresh_seconds: 300}),
  });
  await poll;
  const afterFetches = h.pending.filter(r => r.url.startsWith('mainnet/orderbook.json')).length;
  assert.equal(afterFetches, beforeFetches);
  assert.equal(h.api.getState().lastSnapshotId, 'snap-abc');
});

test('priceSeriesLines enforces 1h and 5m cutoffs using server as_of timestamp', () => {
  const h = harness();
  const asOf = 1_800_000_000_000;
  h.api.setState({
    priceRange: '1h',
    priceData: {
      as_of: asOf,
      cex: [{t: asOf - 7200_000, p: 1900}, {t: asOf - 1000_000, p: 2000}],
      onchain: [{t: asOf - 5400_000, p: 1950}, {t: asOf - 60_000, p: 2001}],
    },
  });
  const lines1h = h.api.priceSeriesLines();
  assert.equal(lines1h[0].p.length, 1);
  assert.equal(lines1h[0].p[0], 2001);
  assert.equal(lines1h[1].p.length, 1);
  assert.equal(lines1h[1].p[0], 2000);

  h.api.setState({priceRange: '5m'});
  const lines5m = h.api.priceSeriesLines();
  assert.equal(lines5m.length, 1);
  assert.equal(lines5m[0].name, 'Uniswap mid');
});

test('pollPrice pauses when hidden or hoverActive, prevents overlap, and reuses cached depth traces', async () => {
  const h = harness();
  const ethBook = {
    pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}}],
    metadata: {},
  };
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.api.setState({NET: mainnet, data: ethBook, viewMode: 'htime', priceRange: '1h'});
  h.api.renderLive();
  assert.equal(h.api.getState().commonCalls, 1);

  h.context.document.hidden = true;
  await h.api.pollPrice();
  assert.equal(h.pending.length, 0);

  h.context.document.hidden = false;
  h.api.setState({hoverActive: true});
  const reactBefore = h.reactCalls.length;
  const p1 = h.api.pollPrice();
  const p2 = h.api.pollPrice(); // ignored while p1 is in flight
  assert.equal(h.pending.filter(r => r.url === 'price/eth.json').length, 1);
  assert.equal(h.pending.filter(r => r.url === 'price/eth-settlements.json').length, 1);
  h.pending.find(r => r.url === 'price/eth.json').resolve({ok: true, json: async () => ({as_of: 2_000_000_000_000, cex: [{t: 2_000_000_000_000, p: 2010}], onchain: [], latest: {cex: 2010}})});
  h.pending.find(r => r.url === 'price/eth-settlements.json').resolve({ok: true, json: async () => ({trades: []})});
  await Promise.all([p1, p2]);
  // hoverActive paused re-render
  assert.equal(h.reactCalls.length, reactBefore);

  // Now unhover and poll again: should re-render live without calling renderCommon again
  h.api.setState({hoverActive: false});
  const p3 = h.api.pollPrice();
  h.pending.findLast(r => r.url === 'price/eth.json').resolve({ok: true, json: async () => ({as_of: 2_000_000_001_500, cex: [{t: 2_000_000_001_500, p: 2011}], onchain: [], latest: {cex: 2011}})});
  h.pending.findLast(r => r.url === 'price/eth-settlements.json').resolve({ok: true, json: async () => ({trades: []})});
  await p3;
  assert.equal(h.reactCalls.length, reactBefore + 1);
  assert.equal(h.api.getState().commonCalls, 1);
});

test('settlements overlay preserves solver bucketing and legendgroup visibility across re-renders', () => {
  const h = harness();
  const asOf = 2_000_000_000_000;
  const ethBook = {pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}}], metadata: {}};
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.api.setState({
    NET: mainnet, data: ethBook, viewMode: 'htime', priceRange: '1h', fillColor: 'solver', fillTop: 5,
    priceData: {as_of: asOf, cex: [{t: asOf - 60_000, p: 2000}, {t: asOf, p: 2005}], onchain: [{t: asOf - 60_000, p: 2001}]},
    settleData: {trades: [
      {t: asOf - 30_000, side: 'buy', exec: 2002, limit: 2010, vol: 50000, quote: 'USDC', uid: '0x11', solver: 'Rizzolver'},
      {t: asOf - 20_000, side: 'sell', exec: 2003, limit: 1995, vol: 40000, quote: 'USDC', uid: '0x22', solver: 'Dfusion'},
    ]},
  });
  h.api.renderLive();
  const chart = h.context.document.getElementById('chart');
  const rizzTraces = chart.data.filter(t => t.legendgroup === 'settle·Rizzolver');
  assert.equal(rizzTraces.length, 3); // whisker + exec tick + limit dot
  // Simulate user clicking legend to hide Rizzolver
  for (const t of rizzTraces) t.visible = 'legendonly';
  h.api.renderLive({reuseCommon: true});
  const rizzAfter = chart.data.filter(t => t.legendgroup === 'settle·Rizzolver');
  assert.equal(rizzAfter.length, 3);
  for (const t of rizzAfter) assert.equal(t.visible, 'legendonly');
});

test('handleLiveZoom preserves off-center price range and clamps lower bound >= 0', () => {
  const h = harness();
  const ethBook = {pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}}], metadata: {}};
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.api.setState({NET: mainnet, data: ethBook, viewMode: 'vtime', priceData: {latest: {onchain: 2000}}});
  h.api.renderLive();
  h.api.handleLiveZoom(h.context.document.getElementById('chart'), {'xaxis.range[0]': 1600, 'xaxis.range[1]': 1800});
  assert.deepEqual([...h.api.getState().livePriceRange], [1600, 1800]);
  assert.deepEqual([...h.reactCalls.at(-1).layout.xaxis.range], [1600, 1800]);

  h.api.handleLiveZoom(h.context.document.getElementById('chart'), {'xaxis.range[0]': -500, 'xaxis.range[1]': 2500});
  assert.deepEqual([...h.reactCalls.at(-1).layout.xaxis.range], [0, 2500]);

  h.api.handleLiveZoom(h.context.document.getElementById('chart'), {'xaxis.autorange': true});
  assert.equal(h.api.getState().livePriceRange, null);
});

test('highlightOrder targets yaxis+x2 in htime and xaxis+y2 in vtime', () => {
  const h = harness();
  const order = {uid: 'uid1', side: 'bid', normalized_price: '1995'};
  const ethBook = {
    pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: [order]}}}],
    metadata: {},
  };
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.nodes.set('market', Object.assign(h.context.document.getElementById('market'), {value: 'all'}));
  h.api.setState({NET: mainnet, data: ethBook, viewMode: 'htime'});
  h.api.renderLive();
  h.api.highlightOrder('uid1');
  const hShapes = h.relayouts.at(-1).shapes;
  assert.ok(hShapes.some(s => s.name === 'order-highlight-guide' && s.yref === 'y' && s.xref === 'paper'));
  assert.ok(hShapes.some(s => s.name === 'order-highlight-segment' && s.xref === 'x2' && s.yref === 'y'));

  h.api.setState({viewMode: 'vtime'});
  h.api.renderLive();
  h.api.highlightOrder('uid1');
  const vShapes = h.relayouts.at(-1).shapes;
  assert.ok(vShapes.some(s => s.name === 'order-highlight-guide' && s.xref === 'x' && s.yref === 'paper'));
  assert.ok(vShapes.some(s => s.name === 'order-highlight-segment' && s.xref === 'x' && s.yref === 'y2'));
});

test('escHtml escapes markup and index.html preserves settlements/fullscreen controls with relative brand link + strict script-src CSP', () => {
  const h = harness();
  assert.equal(h.api.escHtml('<b>T&K</b>'), '&lt;b&gt;T&amp;K&lt;/b&gt;');
  const html = fs.readFileSync(path.join(assets, 'index.html'), 'utf8');
  assert.match(html, /class="pro-brand" href="\.\/index\.html"/);
  assert.match(html, /script-src 'self';/);
  assert.doesNotMatch(html, /script-src[^;]*unsafe-inline/);
  assert.match(html, /id="fillTop"/);
  assert.match(html, /id="fillColor"/);
  assert.match(html, /id="fullscreen"/);
});

test('htime never sets marker:undefined on line-only depth traces (Plotly crash regression)', () => {
  const h = harness();
  const ethBook = {pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}}], metadata: {}};
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.api.setState({NET: mainnet, data: ethBook, viewMode: 'htime', priceRange: '1h'});
  h.api.renderLive();
  const chart = h.context.document.getElementById('chart');
  const bidTrace = chart.data.find(t => t.name === 'Bids');
  assert.ok(bidTrace);
  assert.equal('marker' in bidTrace, false);
  assert.equal(bidTrace.xaxis, 'x2');
  assert.equal(bidTrace.yaxis, 'y');
});

test('CEX band renders translucent ±bps ribbon in htime & vtime and clearly differentiates in/out-of-band fills + whiskers', () => {
  const h = harness();
  const asOf = 2_000_000_000_000;
  const ethBook = {pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}}], metadata: {}};
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.api.setState({
    NET: mainnet, data: ethBook, viewMode: 'htime', priceRange: '1h', cexBandBps: 5, fillColor: 'side', fillTop: 10,
    priceData: {as_of: asOf, cex: [{t: asOf - 60_000, p: 2000}, {t: asOf, p: 2000}], onchain: [{t: asOf - 60_000, p: 2000}]},
    settleData: {trades: [
      {t: asOf - 30_000, side: 'buy', exec: 2000.5, limit: 2010, vol: 50000, quote: 'USDC', uid: '0x11', solver: 'Rizzolver'}, // 2.5 bps (in-band)
      {t: asOf - 20_000, side: 'buy', exec: 2005.0, limit: 2020, vol: 40000, quote: 'USDC', uid: '0x22', solver: 'Dfusion'},   // 25 bps (out-of-band)
    ]},
  });
  h.api.renderLive();
  const chart = h.context.document.getElementById('chart');
  const bandH = chart.data.find(t => t.meta && t.meta.cexBand);
  assert.ok(bandH);
  assert.equal(bandH.fill, 'toself');
  assert.equal(bandH.x.length, 4);
  assert.ok(Math.abs(bandH.y[0] - 2001) < 1e-6); // +5 bps
  assert.ok(Math.abs(bandH.y[2] - 1999) < 1e-6); // -5 bps
  const dots = chart.data.find(t => t.name === 'Buy fills');
  assert.deepEqual([...dots.marker.opacity], [1, 0.12]);
  const whiskers = chart.data.filter(t => t.meta && t.meta.wh);
  assert.equal(whiskers.length, 2); // split into in-band (0.65) and out-of-band (0.10)
  assert.deepEqual([...whiskers.map(w => w.opacity)].sort(), [0.1, 0.65]);

  // Verify orientation swap in vtime
  h.api.setState({viewMode: 'vtime'});
  h.api.renderLive({reuseCommon: true});
  const bandV = chart.data.find(t => t.meta && t.meta.cexBand);
  assert.ok(bandV);
  assert.ok(Math.abs(bandV.x[0] - 2001) < 1e-6);
  assert.equal(bandV.y[0], asOf - 60_000);
});

test('ensureBandPanel mounts inside fullscreenElement or .chart-panel so it stays visible in fullscreen', () => {
  const h = harness();
  const chartPanel = {
    tag: 'chart-panel', children: [],
    appendChild(el) { el.parentElement = this; this.children.push(el); return el; },
  };
  const fsEl = {
    tag: 'fullscreen-el', children: [],
    appendChild(el) { el.parentElement = this; this.children.push(el); return el; },
  };
  h.context.document.querySelector = sel => sel === '.chart-panel' ? chartPanel : null;
  h.context.document.fullscreenElement = null;
  const origCreate = h.context.document.createElement;
  h.context.document.createElement = tag => Object.assign(origCreate(tag), {setAttribute() {}});

  const panel = h.api.ensureBandPanel();
  assert.equal(panel.parentElement, chartPanel);

  h.context.document.fullscreenElement = fsEl;
  h.api.ensureBandPanel();
  assert.equal(panel.parentElement, fsEl);
});
