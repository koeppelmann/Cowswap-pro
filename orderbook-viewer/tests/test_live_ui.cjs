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
    value: '', textContent: '', title: '', hidden: false, inert: false, checked: false, disabled: false,
    options: [], style: {}, layout: {shapes: [], annotations: []},
    _fullLayout: {
      xaxis: {d2p: v => (v - 1000) / 10, _length: 500},
      yaxis: {d2p: v => (v - 1000) / 10, _length: 500},
    },
    data: [],
    addEventListener() {},
    setAttribute() {},
    contains() { return false; },
    replaceChildren(...o) { this.options = [...o]; this.children = [...o]; this.textContent = o.map(x => x.textContent || '').join(''); },
    append(...o) { this.options.push(...o); this.children.push(...o); this.textContent = this.children.map(x => x.textContent || '').join(''); if (!this.value && o[0] && o[0].value) this.value = o[0].value; },
    querySelector() { return {textContent: ''}; },
    closest() { return {classList: {toggle() {}, remove() {}}, title: ''}; },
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
    react(el, traces, layout, config) {
      const node = typeof el === 'string' ? document.getElementById(el) : el;
      node.data = traces;
      node.layout = layout;
      reactCalls.push({traces, layout, config});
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
    loadNetwork, pollSnapshot, pollPrice, renderLive, handleLiveZoom, highlightOrder, priceSeriesLines, escHtml, ensureBandPanel, ensureFillsPopover, updateLiveChrome, livePair, livePairId, resetLiveData,
    setState(s) {
      if ('NET' in s) NET = s.NET;
      if ('data' in s) data = s.data;
      if ('viewMode' in s) viewMode = s.viewMode;
      if ('priceRange' in s) priceRange = s.priceRange;
      if ('priceData' in s) priceData = s.priceData;
      if ('histData' in s) histData = s.histData;
      if ('settleData' in s) settleData = s.settleData;
      if ('hoverActive' in s) hoverActive = s.hoverActive;
      if ('chartDragging' in s) chartDragging = s.chartDragging;
      if ('wheelActiveUntil' in s) wheelActiveUntil = s.wheelActiveUntil;
      if ('fillColor' in s) fillColor = s.fillColor;
      if ('fillTop' in s) fillTop = s.fillTop;
      if ('cexBandBps' in s) cexBandBps = s.cexBandBps;
      if ('lastSnapshotId' in s) lastSnapshotId = s.lastSnapshotId;
      if ('livePriceRange' in s) livePriceRange = s.livePriceRange;
      if ('liveCommonCache' in s) liveCommonCache = s.liveCommonCache;
      if ('liveLegendVis' in s) liveLegendVis = s.liveLegendVis;
    },
    getState: () => ({viewMode, priceRange, lastSnapshotId, livePriceRange, commonCalls: window.__commonCalls || 0, priceData}),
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
  assert.match(html, /id="fillsBtn"/);
  assert.match(html, /id="fillsPopover"/);
  assert.match(html, /id="bandBtn"/);
  assert.match(html, /id="volumeFilter"/);
  assert.match(html, /id="settingsItems"/);
  assert.doesNotMatch(html, /id="liveKeyStrip"/);
  assert.match(html, /id="chartTitle"/);
  assert.match(html, /id="chartHint"/);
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
  assert.equal(bandH.line.dash, undefined); // clean solid thin border, no dotted noise
  assert.equal(bandH.x.length, 4);
  assert.ok(Math.abs(bandH.y[0] - 2001) < 1e-6); // +5 bps
  assert.ok(Math.abs(bandH.y[2] - 1999) < 1e-6); // -5 bps
  const dots = chart.data.find(t => t.name === 'Buy fills');
  assert.deepEqual([...dots.marker.opacity], [1, 0.24]);
  const whiskers = chart.data.filter(t => t.meta && t.meta.wh);
  assert.equal(whiskers.length, 2); // split into in-band (0.65) and out-of-band (0.18)
  assert.deepEqual([...whiskers.map(w => w.opacity)].sort(), [0.18, 0.65]);
  assert.equal(h.context.document.getElementById('bandBtnVal').textContent, '±5 bps');
  assert.equal(h.context.document.getElementById('fillsBtnVal').textContent, '2');
  assert.match(h.context.document.getElementById('liveFillStats').textContent, /1 in ±5 bps/);
  assert.ok(h.reactCalls.at(-1).config.modeBarButtonsToRemove.includes('select2d'));
  assert.ok(h.reactCalls.at(-1).config.modeBarButtonsToRemove.includes('lasso2d'));

  // Verify orientation swap in vtime
  h.api.setState({viewMode: 'vtime'});
  h.api.renderLive({reuseCommon: true});
  const bandV = chart.data.find(t => t.meta && t.meta.cexBand);
  assert.ok(bandV);
  assert.ok(Math.abs(bandV.x[0] - 2001) < 1e-6);
  assert.equal(bandV.y[0], asOf - 60_000);
});

test('zero-visible-depth hides bogus depth ticks and shows off-screen best quote callouts in htime and vtime', () => {
  const h = harness();
  const asOf = 2_000_000_000_000;
  const ethBook = {pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}}], metadata: {}};
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  // Default renderCommon has bid=1995, ask=2005, Bids trace at x=1995.
  // Zoom strictly between bid and ask: [1997, 2003] -> 0 visible depth, both quotes off-screen.
  h.api.setState({
    NET: mainnet, data: ethBook, viewMode: 'htime', priceRange: '1h',
    livePriceRange: [1997, 2003],
    priceData: {as_of: asOf, cex: [{t: asOf - 60_000, p: 2000}, {t: asOf, p: 2001}], onchain: [{t: asOf - 60_000, p: 2000.9}], latest: {cex: 2001, onchain: 2000.9}},
  });
  h.api.renderLive();
  let layout = h.reactCalls.at(-1).layout;
  assert.equal(layout.xaxis2.showticklabels, false);
  assert.equal(layout.xaxis2.title.text, '');
  assert.equal(layout.yaxis.showgrid, true);
  assert.equal(layout.yaxis.gridcolor, layout.xaxis.gridcolor);
  const hAnn = layout.annotations;
  assert.ok(hAnn.some(a => a.name === 'live-offscreen-ask' && a.text.startsWith('↑ Best ask')));
  assert.ok(hAnn.some(a => a.name === 'live-offscreen-bid' && a.text.startsWith('↓ Best bid')));
  assert.ok(hAnn.some(a => a.name === 'live-ref' && a.text.includes('CoW ref')));
  assert.ok(hAnn.some(a => a.name === 'live-now-cex' && a.text.includes('CEX')));
  // Uni is within 0.1 of CEX (out of 6 span = 1.6% < 6.5%), so Uni pill is suppressed to avoid overlap
  assert.equal(hAnn.some(a => a.name === 'live-now-uni'), false);

  // Switch to vtime: off-screen callouts use left/right arrows; depth axis (yaxis2) hidden
  h.api.setState({viewMode: 'vtime'});
  h.api.renderLive({reuseCommon: true});
  layout = h.reactCalls.at(-1).layout;
  assert.equal(layout.yaxis2.showticklabels, false);
  assert.equal(layout.xaxis.showgrid, true);
  assert.equal(layout.xaxis.gridcolor, layout.yaxis.gridcolor);
  assert.ok(layout.annotations.some(a => a.name === 'live-offscreen-ask' && a.text.endsWith('→')));
  assert.ok(layout.annotations.some(a => a.name === 'live-offscreen-bid' && a.text.startsWith('← Best bid')));

  // Zoom out to include bid=1995 and ask=2005: depth ticks appear and off-screen callouts disappear
  h.api.setState({viewMode: 'htime', livePriceRange: [1990, 2010]});
  h.api.renderLive({reuseCommon: true});
  layout = h.reactCalls.at(-1).layout;
  assert.ok(Array.isArray(layout.xaxis2.tickvals) && layout.xaxis2.tickvals.length > 0);
  assert.equal(layout.xaxis2.title.text, 'Depth · $');
  assert.equal(layout.annotations.some(a => a.name === 'live-offscreen-ask'), false);
  assert.equal(layout.annotations.some(a => a.name === 'live-offscreen-bid'), false);
});

test('live chrome updates .is-live, title, AMM disabled state, Fills/Band pills, Volume placement, and restores Depth chrome', () => {
  const h = harness();
  const asOf = 2_000_000_000_000;
  const ethBook = {pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}}], metadata: {}};
  const panelClasses = new Set();
  const chartPanel = {classList: {toggle(c, on) { if (on) panelClasses.add(c); else panelClasses.delete(c); }}};
  h.context.document.querySelector = sel => sel === '.chart-panel' ? chartPanel : null;
  const controls = {
    children: [],
    insertBefore(el) { el.parentElement = this; this.children.push(el); return el; },
  };
  const settingsItems = h.context.document.getElementById('settingsItems');
  settingsItems.insertBefore = function(el) { el.parentElement = this; this.children.unshift(el); return el; };
  const settingsMenu = h.context.document.getElementById('settingsMenu');
  settingsMenu.parentElement = controls;
  const volFilter = h.context.document.getElementById('volumeFilter');
  volFilter.parentElement = controls;

  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.api.setState({
    NET: mainnet, data: ethBook, viewMode: 'htime', priceRange: '1h', fillColor: 'solver',
    priceData: {as_of: asOf, cex: [{t: asOf - 60_000, p: 2000}, {t: asOf, p: 2001}], onchain: [{t: asOf - 60_000, p: 2005}]},
    settleData: {trades: [
      {t: asOf - 30_000, side: 'buy', exec: 2000.5, limit: 2010, vol: 50000, quote: 'USDC', uid: '0x11', solver: 'Rizzolver'},
    ]},
  });
  h.api.renderLive();
  assert.equal(panelClasses.has('is-live'), true);
  assert.equal(volFilter.parentElement, settingsItems);
  assert.equal(h.context.document.getElementById('chartTitle').textContent, 'Live price & depth');
  assert.equal(h.context.document.getElementById('amm').disabled, true);
  assert.equal(h.context.document.getElementById('fillsBtn').hidden, false);
  assert.equal(h.context.document.getElementById('fillsBtnVal').textContent, '1 · Solver');
  assert.equal(h.context.document.getElementById('bandBtn').hidden, false);
  assert.match(h.context.document.getElementById('chartHint').textContent, /Click a fill ↗ CoW Explorer/);
  assert.equal(h.context.document.getElementById('liveFillKey').textContent, '●Limit (size = vol)─Exec│Price improvement');

  // vtime flips exec/improvement glyphs
  h.api.setState({viewMode: 'vtime'});
  h.api.renderLive({reuseCommon: true});
  assert.equal(h.context.document.getElementById('liveFillKey').textContent, '●Limit (size = vol)│Exec─Price improvement');

  // Hidden Uniswap mid suppresses Uni now-pill
  h.api.setState({liveLegendVis: {'Uniswap mid': 'legendonly'}});
  h.api.renderLive({reuseCommon: true});
  assert.equal(h.reactCalls.at(-1).layout.annotations.some(a => a.name === 'live-now-uni'), false);

  // Depth mode restores exact original chrome & returns Volume to top toolbar
  h.api.updateLiveChrome(false);
  assert.equal(panelClasses.has('is-live'), false);
  assert.equal(volFilter.parentElement, controls);
  assert.equal(h.context.document.getElementById('chartTitle').textContent, 'Market depth');
  assert.equal(h.context.document.getElementById('amm').disabled, false);
  assert.equal(h.context.document.getElementById('fillsBtn').hidden, true);
  assert.equal(h.context.document.getElementById('fillsPopover').hidden, true);
  assert.equal(h.context.document.getElementById('bandBtn').hidden, true);
  assert.match(h.context.document.getElementById('chartHint').textContent, /Click a point for order details/);
});

test('ensureBandPanel and ensureFillsPopover mount inside fullscreenElement or .chart-panel so they stay visible in fullscreen', () => {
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
  const fillsPop = h.api.ensureFillsPopover();
  assert.equal(panel.parentElement, chartPanel);
  assert.equal(fillsPop.parentElement, chartPanel);
  const slider = panel.children.find(c => c.id === 'cexBandRange');
  assert.equal(slider.max, '50');

  h.context.document.fullscreenElement = fsEl;
  h.api.ensureBandPanel();
  h.api.ensureFillsPopover();
  assert.equal(panel.parentElement, fsEl);
  assert.equal(fillsPop.parentElement, fsEl);
});

test('24h view plots fills across full 24h window, extends ETH/USD to latest live price, and matches CEX band/bps against 5m klines', () => {
  const h = harness();
  const now = 2_000_000_000_000;
  const t12h = now - 12 * 3600_000;
  const t24h = now - 24 * 3600_000;
  const ethBook = {pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}}], metadata: {}};
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.api.setState({
    NET: mainnet, data: ethBook, viewMode: 'htime', priceRange: '24h', cexBandBps: 5, fillColor: 'side', fillTop: 10,
    priceData: {
      as_of: now,
      cex: [{t: now - 60_000, p: 2100}, {t: now, p: 2105}],
      onchain: [{t: now - 60_000, p: 2100}],
      latest: {cex: 2105, onchain: 2100, t: now},
    },
    histData: {
      d1: [[t24h, 1950], [t12h, 2000], [now - 5 * 60_000, 2100]], // ends 5m before now
    },
    settleData: {
      backfilling: true,
      trades: [
        // 12h-old fill executed at 2000.4 (2 bps vs 2000 kline -> IN band! Would be -474 bps if wrongly compared to 1h CEX 2100!)
        {t: t12h + 60_000, side: 'buy', exec: 2000.4, limit: 2015, vol: 80_000, quote: 'USDC', uid: '0x12h_in', solver: 'Rizzolver'},
        // 12h-old fill executed at 2010.0 (50 bps vs 2000 kline -> OUT of band)
        {t: t12h + 120_000, side: 'buy', exec: 2010.0, limit: 2020, vol: 60_000, quote: 'USDC', uid: '0x12h_out', solver: 'Dfusion'},
        // Very recent fill after last 5m kline (2m ago) -> must NOT be clipped!
        {t: now - 120_000, side: 'buy', exec: 2101.0, limit: 2110, vol: 40_000, quote: 'USDC', uid: '0xrecent', solver: 'Rizzolver'},
      ],
    },
  });
  h.api.renderLive();
  const chart = h.context.document.getElementById('chart');
  // ETH/USD line extended to latest live timestamp
  const ethLine = chart.data.find(t => t.name === 'ETH/USD');
  assert.ok(ethLine);
  assert.equal(ethLine.x.at(-1), now);
  assert.equal(ethLine.y.at(-1), 2105);
  // All 3 fills (including 12h-old and post-kline recent fill) are plotted!
  const buyDots = chart.data.find(t => t.name === 'Buy fills');
  assert.ok(buyDots);
  assert.equal(buyDots.x.length, 3);
  // 12h_in (80k) -> in-band (1), 12h_out (60k) -> out-of-band (0.24), recent (40k) -> in-band (1)
  assert.deepEqual([...buyDots.marker.opacity], [1, 0.24, 1]);
  // 12h-old fill tooltip omits unavailable Uniswap mid, shows side-aware CEX comparison, and has no duplicate token name
  const tip12h = buyDots.customdata[0][0];
  assert.match(tip12h, /Bought 40 ETH.*with 80k USDC/);
  assert.doesNotMatch(tip12h, /than Uni/);
  assert.match(tip12h, /2 bps worse.*than CEX/);
  assert.equal(buyDots.customdata[0][6], '0x12h_in');
  // Recent fill (within 2m of 1h onchain feed) includes both CEX and Uni benchmarks
  const tipRecent = buyDots.customdata[2][0];
  assert.match(tipRecent, /than Uni/);
  assert.match(tipRecent, /than CEX/);
  // Backfilling indicator shown cleanly in popover stats
  assert.match(h.context.document.getElementById('liveFillStats').textContent, /loading 24h/);

  // Band ribbon is borderless (line.width === 0) to prevent SVG miter spikes on jagged 5m candles,
  // and cexAt linearly interpolates between adjacent 5m candles so fills inside the ribbon stay in-band!
  const bandTrace = chart.data.find(t => t.meta && t.meta.cexBand);
  assert.ok(bandTrace);
  assert.equal(bandTrace.line.width, 0);
  const tSeg0 = now - 6 * 3600_000, tSeg1 = tSeg0 + 300_000;
  h.api.setState({
    cexBandBps: 10,
    histData: {d1: [[tSeg0, 0.0826], [tSeg1, 0.0828]]},
    settleData: {
      trades: [
        // 47s after tSeg0 -> interpolated CEX is 0.082631, so exec=0.082701 is 8.4 bps (IN ±10 bps band!).
        // Nearest-candle snapping to 0.0826 would wrongly compute 12.2 bps and fade it out!
        {t: tSeg0 + 47_000, side: 'buy', exec: 0.082701, limit: 0.083, vol: 11284, quote: 'WETH', quoteUsd: 1436, uid: '0xinterp', solver: 'Rizzolver'},
      ],
    },
  });
  h.api.renderLive();
  const interpBuy = chart.data.find(t => t.name === 'Buy fills');
  assert.equal(interpBuy.marker.opacity[0], 1);
  assert.match(interpBuy.customdata[0][0], /8 bps worse.*than CEX/);
});

test('multi-token live views support WBTC/COW/LINK with per-token fetches, adaptive formatting, and epoch guard on switch', async () => {
  const h = harness();
  const now = 2_000_000_000_000;
  const book = {
    pairs: [
      {id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}},
      {id: 'wbtc', base_symbol: 'WBTC', modes: {enriched: {normalized_orders: []}}},
      {id: 'cow', base_symbol: 'COW', modes: {enriched: {normalized_orders: []}}},
      {id: 'obscure', base_symbol: 'OBS', modes: {enriched: {normalized_orders: []}}},
    ],
    metadata: {},
  };
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'wbtc'}));
  h.api.setState({NET: mainnet, data: book, viewMode: 'htime', priceRange: '24h'});
  assert.equal(h.api.livePair(), true);
  assert.equal(h.api.livePairId(), 'wbtc');

  // Poll fetches wbtc-specific endpoints and discards stale responses if token switches mid-flight
  const pWbtc = h.api.pollPrice();
  assert.ok(h.pending.some(r => r.url === 'price/wbtc.json'));
  assert.ok(h.pending.some(r => r.url === 'price/wbtc-settlements.json'));
  // Switch to COW before WBTC poll resolves -> epoch advances, stale WBTC data ignored!
  h.context.document.getElementById('pair').value = 'cow';
  h.api.resetLiveData();
  h.pending.findLast(r => r.url === 'price/wbtc.json').resolve({ok: true, json: async () => ({as_of: now, cex: [{t: now, p: 48000}], latest: {cex: 48000, t: now}})});
  h.pending.findLast(r => r.url === 'price/wbtc-settlements.json').resolve({ok: true, json: async () => ({trades: []})});
  await pWbtc;
  assert.equal(h.api.getState().priceData, null);

  // Render COW 24h view with sub-$1 USDC + WETH settlements -> verifies COW/USD series, adaptive precision, and token amounts
  h.api.setState({
    histData: {d1: [[now - 3600_000, 0.0850], [now, 0.0856]]},
    settleData: {trades: [
      {t: now - 1800_000, side: 'buy', exec: 0.0855, limit: 0.0861, vol: 5000, quote: 'USDC', uid: '0xc0w', solver: 'Rizzolver'},
      {t: now - 900_000, side: 'buy', exec: 0.082546, limit: 0.083136, vol: 14316, quote: 'WETH', quoteUsd: 1431.62, uid: '0xc0w_eth', solver: 'Rizzolver'},
      {t: now - 700_000, side: 'buy', exec: 0.1, limit: 0.1, vol: 20000, quote: 'USDC', uid: '0xc0w_200k', solver: 'Rizzolver'},
      {t: now - 650_000, side: 'buy', exec: 1, limit: 1, vol: 100, quote: 'USDC', uid: '0xc0w_100', solver: 'Rizzolver'},
      {t: now - 600_000, side: 'sell', exec: 0.0844, limit: 0.0836, vol: 2126, quote: 'frxUSD', uid: '0xc0w_sell', solver: 'Quasi'},
    ]},
  });
  h.api.renderLive();
  const chart = h.context.document.getElementById('chart');
  assert.ok(chart.data.some(t => t.name === 'COW/USD'));
  const buyDots = chart.data.find(t => t.name === 'Buy fills');
  const cowUsdc = buyDots.customdata.find(c => c[6] === '0xc0w');
  const cowWeth = buyDots.customdata.find(c => c[6] === '0xc0w_eth');
  const cow200k = buyDots.customdata.find(c => c[6] === '0xc0w_200k');
  const cow100 = buyDots.customdata.find(c => c[6] === '0xc0w_100');
  assert.ok(cowUsdc && cowWeth && cow200k && cow100);
  assert.match(cowUsdc[0], /Bought 58\.5k COW.*with 5k USDC/);
  assert.match(cowUsdc[0], /Filled <b>\$0\.0855/); // NOT rounded to $0.09!
  assert.doesNotMatch(cowUsdc[0], /COW.*COW/);     // No duplicate token name!
  assert.match(cowWeth[0], /Bought 173k COW.*with 10 WETH.*\(\$14k\)/);
  assert.match(cowWeth[0], /limit \$0\.08314.*71 bps better/);
  // Integer trailing zeros must NOT be stripped ("200k" not "2k", "100" not "1")
  assert.match(cow200k[0], /Bought 200k COW.*with 20k USDC/);
  assert.match(cow100[0], /Bought 100 COW.*with 100 USDC/);
  // Sell fill with null solver falls back to shortened solverAddr instead of 'unknown'
  const sellDots = chart.data.find(t => t.name === 'Sell fills');
  assert.match(sellDots.customdata[0][0], /Sold 25\.2k COW.*for 2\.1k frxUSD/);
  h.api.setState({
    settleData: {trades: [{t: now - 600_000, side: 'sell', exec: 0.0844, limit: 0.0836, vol: 2126, quote: 'USDC', uid: '0xunreg', solver: null, solverAddr: '0x1234567890abcdef1234567890abcdef12345678'}]},
  });
  h.api.renderLive();
  const unregSell = chart.data.find(t => t.name === 'Sell fills');
  assert.match(unregSell.customdata[0][0], /Solver<\/span> 0x1234…5678/);

  // Non-live token returns false
  h.context.document.getElementById('pair').value = 'obscure';
  assert.equal(h.api.livePair(), false);
});

test('partner-fee fills reposition to CoW execution price (ex-partner fee), snap into CEX band, and note the excluded fee', () => {
  const h = harness();
  const now = 2_000_000_000_000;
  const ethBook = {pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}}], metadata: {}};
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.api.setState({
    NET: mainnet, data: ethBook, viewMode: 'htime', priceRange: '1h', cexBandBps: 10, fillColor: 'side', fillTop: 10,
    priceData: {
      as_of: now,
      cex: [{t: now - 120_000, p: 1470.50}, {t: now - 60_000, p: 1464.80}, {t: now, p: 1464.80}],
      onchain: [],
      latest: {cex: 1464.80, t: now},
    },
    settleData: {
      trades: [
        // Kerberus 100 bps buy: user net $1484.6657 -> CoW exec $1484.6657 * 0.99 = $1469.819 (+4.6 bps vs CEX $1470.50 -> IN ±10 bps band!)
        {t: now - 120_000, side: 'buy', exec: 1484.6657, limit: 1498.7372, vol: 58284, quote: 'USDC', uid: '0xkerb', solver: 'Rizzolver', partnerBps: 100, app: 'Kerberus'},
        // Safe Wallet Swaps 70 bps sell: user net $1453.57 -> CoW exec $1453.57 / 0.993 = $1463.817 (-6.7 bps vs CEX $1464.80 -> IN ±10 bps band!)
        {t: now - 60_000, side: 'sell', exec: 1453.57, limit: 1445.0, vol: 14245, quote: 'USDT', uid: '0xsafe', solver: 'BRRRolver', partnerBps: 70, app: 'Safe Wallet Swaps'},
      ],
    },
  });
  h.api.renderLive();
  const chart = h.context.document.getElementById('chart');
  const buyDot = chart.data.find(t => t.name === 'Buy fills');
  const sellDot = chart.data.find(t => t.name === 'Sell fills');
  const buyTicks = chart.data.filter(t => t.meta && t.meta.settle && t.meta.deco && !t.meta.wh && t.legendgroup === 'settle·buy')[0];
  const sellTicks = chart.data.filter(t => t.meta && t.meta.settle && t.meta.deco && !t.meta.wh && t.legendgroup === 'settle·sell')[0];
  // Plotted exec ticks & limit dots shifted to CoW execution price (ex-partner fee)
  assert.ok(Math.abs(buyTicks.y[0] - 1484.6657 * 0.99) < 0.01);
  assert.ok(Math.abs(buyDot.y[0] - 1498.7372 * 0.99) < 0.01);
  assert.ok(Math.abs(sellTicks.y[0] - 1453.57 / 0.993) < 0.01);
  assert.ok(Math.abs(sellDot.y[0] - 1445.0 / 0.993) < 0.01);
  // Both snap IN-BAND (opacity 1) instead of being wrongly faded out as -96 / -77 bps!
  assert.equal(buyDot.marker.opacity[0], 1);
  assert.equal(sellDot.marker.opacity[0], 1);
  // Tooltips show adjusted CoW execution + transparent excluded partner-fee attribution
  assert.match(buyDot.customdata[0][0], /Filled <b>\$1,469\.82<\/b>/);
  assert.match(buyDot.customdata[0][0], /Excl\. 1\.00% Kerberus fee · net \$1,484\.67/);
  assert.match(buyDot.customdata[0][0], /5 bps better.*than CEX/);
  assert.match(sellDot.customdata[0][0], /Filled <b>\$1,463\.82<\/b>/);
  assert.match(sellDot.customdata[0][0], /Excl\. 70 bps Safe Wallet Swaps fee · net \$1,453\.57/);
  assert.match(sellDot.customdata[0][0], /7 bps worse.*than CEX/);
});

test('multi-network live views support Base ETH/cbBTC, Arbitrum ARB, and Gnosis WETH->eth feed without mainnet onchain leakage', async () => {
  const h = harness();
  const now = 2_000_000_000_000;
  const baseNet = {key: 'base', label: 'Base', slug: 'base', chain_id: 8453, cow_explorer: 'base', token_explorer: 'https://basescan.org'};
  const gnosisNet = {key: 'gnosis', label: 'Gnosis', slug: 'xdai', chain_id: 100, cow_explorer: 'gc', token_explorer: 'https://gnosisscan.io'};
  const baseBook = {
    pairs: [
      {id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}},
      {id: 'cbbtc', base_symbol: 'cbBTC', modes: {enriched: {normalized_orders: []}}},
    ],
    metadata: {},
  };
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.api.setState({NET: baseNet, data: baseBook, viewMode: 'htime', priceRange: '1h'});
  assert.equal(h.api.livePair(), true);
  assert.equal(h.api.livePairId(), 'eth');

  // Base ETH polls shared price/eth.json + chain-scoped price/base/eth-settlements.json
  const pBase = h.api.pollPrice();
  assert.ok(h.pending.some(r => r.url === 'price/eth.json'));
  assert.ok(h.pending.some(r => r.url === 'price/base/eth-settlements.json'));
  h.pending.findLast(r => r.url === 'price/eth.json').resolve({
    ok: true,
    json: async () => ({as_of: now, cex: [{t: now - 60_000, p: 1500}, {t: now, p: 1505}], onchain: [{t: now, p: 1504}], latest: {cex: 1505, onchain: 1504, t: now}}),
  });
  h.pending.findLast(r => r.url === 'price/base/eth-settlements.json').resolve({ok: true, json: async () => ({trades: []})});
  await pBase;
  // Base must NOT plot Ethereum mainnet's Uniswap mid line from shared price/eth.json!
  const lines = h.api.priceSeriesLines();
  assert.equal(lines.some(l => l.name === 'Uniswap mid'), false);
  assert.equal(lines.some(l => l.name === 'CEX median'), true);

  // Gnosis WETH maps to shared price/eth.json + price/gnosis/weth-settlements.json
  const gnosisBook = {pairs: [{id: 'weth', base_symbol: 'WETH', modes: {enriched: {normalized_orders: []}}}], metadata: {}};
  h.context.document.getElementById('pair').value = 'weth';
  h.api.resetLiveData();
  h.api.setState({NET: gnosisNet, data: gnosisBook, viewMode: 'htime', priceRange: '1h'});
  assert.equal(h.api.livePairId(), 'weth');
  const pGno = h.api.pollPrice();
  assert.ok(h.pending.some(r => r.url === 'price/eth.json'));
  assert.ok(h.pending.some(r => r.url === 'price/gnosis/weth-settlements.json'));
  h.pending.findLast(r => r.url === 'price/eth.json').resolve({ok: true, json: async () => ({as_of: now, cex: [], latest: {cex: 1505, t: now}})});
  h.pending.findLast(r => r.url === 'price/gnosis/weth-settlements.json').resolve({ok: true, json: async () => ({trades: []})});
  await pGno;
});

test('zoom stability: htime keeps constant top margin, clamps price >= 0, sets uirevision, and pauses poll during drag/wheel', async () => {
  const h = harness();
  const now = 2_000_000_000_000;
  const ethBook = {pairs: [{id: 'eth', base_symbol: 'ETH', modes: {enriched: {normalized_orders: []}}}], metadata: {}};
  h.nodes.set('pair', Object.assign(h.context.document.getElementById('pair'), {value: 'eth'}));
  h.api.setState({
    NET: mainnet, data: ethBook, viewMode: 'htime', priceRange: '1h',
    livePriceRange: [1990, 2010], // visible depth
    priceData: {as_of: now, cex: [{t: now - 60_000, p: 2000}, {t: now, p: 2001}], latest: {cex: 2001, t: now}},
  });
  h.api.renderLive();
  const lWithDepth = h.reactCalls.at(-1).layout;
  assert.equal(lWithDepth.yaxis.minallowed, 0);
  assert.ok(lWithDepth.uirevision);

  // Zoom inside [1997, 2003] (0 visible depth) -> margin.t stays IDENTICAL (no 28px jump!)
  h.api.setState({livePriceRange: [1997, 2003]});
  h.api.renderLive({reuseCommon: true});
  const lZeroDepth = h.reactCalls.at(-1).layout;
  assert.equal(lZeroDepth.margin.t, lWithDepth.margin.t);

  // Poll pauses re-render while dragging or wheeling
  const before = h.reactCalls.length;
  h.api.setState({chartDragging: true});
  const p = h.api.pollPrice();
  h.pending.findLast(r => r.url === 'price/eth.json').resolve({ok: true, json: async () => ({as_of: now + 1500, cex: [{t: now + 1500, p: 2002}], latest: {cex: 2002, t: now + 1500}})});
  h.pending.findLast(r => r.url === 'price/eth-settlements.json').resolve({ok: true, json: async () => ({trades: []})});
  await p;
  assert.equal(h.reactCalls.length, before);
});
