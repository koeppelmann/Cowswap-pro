(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  let data, selectedTwap=null, selectedUid=null, bookView=null, bookResetPending=false, bookFrame=0, activeBookUid=null, latestRows=[], chartEventsBound=false, yClamp=false,userViewport=null,applyingSnapshot=false,lastSnapshotId=null,polling=false;
  // Multichain: all book/status/refresh fetches are prefixed with the selected network
  // (books live at <network>/…); explorer/swap links use that network's chain context.
  let NET=null,networkEpoch=0,networkController=null,transitioning=false,networkManifest=[],networkSummaries={};
  const DEFAULT_LIVE_NETWORKS={
    mainnet:{eth:'eth',wbtc:'wbtc',cbbtc:'cbbtc',link:'link',aave:'aave',cow:'cow',uni:'uni',ldo:'ldo',paxg:'paxg'},
    base:{eth:'eth',cbbtc:'cbbtc',wbtc:'wbtc',aave:'aave',link:'link',cow:'cow',uni:'uni'},
    arbitrum:{eth:'eth',wbtc:'wbtc',cbbtc:'cbbtc',arb:'arb',link:'link',aave:'aave',uni:'uni',cow:'cow'},
    gnosis:{gno:'gno',weth:'eth',wbtc:'wbtc',cow:'cow',aave:'aave'},
  };
  let liveByNet={...DEFAULT_LIVE_NETWORKS},priceEpoch=0,priceTokenId=null,chartDragging=false,wheelActiveUntil=0,liveZoomTimer=null,pendingDepthRange=null;
  let viewMode='depth',priceRange='1h',priceData=null,histData=null,histAt=0,settleData=null,pricePollTimer=null,pricePolling=false,livePriceRange=null,liveCommonCache=null,liveLegendVis={},liveLegendGrp={},liveZoomRAF=0,hoverActive=false,settleHoverTO=null,fillTop=5,fillColor='side',cexBandBps=0,bandOpen=false,bandPinned=false,bandHideTO=null,bandPanel=null;
  const escHtml=s=>String(s??'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
  const escSel=s=>(typeof CSS!=='undefined'&&CSS.escape)?CSS.escape(s):String(s).replace(/["\\]/g,'\\$&');
  const FALLBACK_NET={key:'mainnet',label:'Ethereum',slug:'mainnet',chain_id:1,cow_explorer:'',token_explorer:'https://etherscan.io'};
  const api=(p,net=NET)=>(net?net.key+'/':'')+p;
  // Solana mints/accounts are case-sensitive base58 but the pipeline lowercases them; the
  // real-case form rides along in data.accounts / data.metadata[...].mint for display + links.
  const realAddr=addr=>(data&&((data.accounts&&data.accounts[addr])||(data.metadata&&data.metadata[addr]&&data.metadata[addr].mint)))||addr;
  const isSolana=()=>Boolean(data&&data.evm===false);
  const tokenExplorer=addr=>{const base=NET?NET.token_explorer:'https://etherscan.io';return isSolana()?base+'/account/'+realAddr(addr):base+'/address/'+addr;};
  const orderExplorer=uid=>'https://explorer.cow.fi/'+(NET&&NET.cow_explorer?NET.cow_explorer+'/':'')+'orders/'+uid;
  const axisLabel = (value, base) => {if(value===0)return base?'0':'$0';const label=value>=1000?compact(value):String(Number(value.toPrecision(6)));return (base?'':'$')+label;};
  function volumeTicks(rawMax,compressed,unit,base){rawMax=Math.max(rawMax,unit);const values=[0];if(compressed){const start=Math.ceil(Math.log10(unit));for(let p=start;p<=Math.ceil(Math.log10(rawMax));p++){const v=10**p;if(v<=rawMax*1.08)values.push(v);}}else{const scale=10**Math.floor(Math.log10(rawMax/5));const ratio=rawMax/5/scale;const step=(ratio<=1?1:ratio<=2?2:ratio<=5?5:10)*scale;for(let v=step;v<=rawMax*1.08;v+=step)values.push(v);}return {tickvals:values.map(v=>compressed?Math.log10(1+v/unit):v),ticktext:values.map(v=>axisLabel(v,base))};}
  function visibleDepthRaw(traces,range,priceKey='x'){let max=0;const lo=range?Math.min(...range):-Infinity,hi=range?Math.max(...range):Infinity;for(const t of traces){if(!t.customdata||(t.meta&&(t.meta.settle||t.meta.cexBand)))continue;if(t.visible==='legendonly'||t.visible===false)continue;const c=t[priceKey];if(!c||!c.length)continue;for(let i=0;i<c.length;i++){const x=Number(c[i]);if(x>=lo&&x<=hi)max=Math.max(max,Number(t.customdata[i][7])||0);if(i>0){const prev=Number(c[i-1]);if(Math.min(x,prev)<=hi&&Math.max(x,prev)>=lo)max=Math.max(max,Number(t.customdata[i][7])||0,Number(t.customdata[i-1][7])||0);}}}return max;}
  function visibleDepthMax(traces,range,unit,priceKey){priceKey=priceKey||'x';let max=unit;const lo=range?Math.min(...range):-Infinity,hi=range?Math.max(...range):Infinity;for(const t of traces){if(!t.customdata||(t.meta&&(t.meta.settle||t.meta.cexBand)))continue;const c=t[priceKey];for(let i=0;i<c.length;i++){const x=Number(c[i]);if(x>=lo&&x<=hi)max=Math.max(max,Number(t.customdata[i][7]));if(i>0){const prev=Number(c[i-1]);if(Math.min(x,prev)<=hi&&Math.max(x,prev)>=lo)max=Math.max(max,Number(t.customdata[i][7]),Number(t.customdata[i-1][7]));}}}return max;}
  const short = s => s ? s.slice(0,6)+'…'+s.slice(-4) : '—';
  const compact = value => Number(value).toLocaleString('en-US',{notation:'compact',maximumFractionDigits:2});
  const money = value => {const n=Number(value),a=Math.abs(n);if(a>0&&a<0.000001)return '$'+n.toPrecision(4);const digits=a>0&&a<10?Math.min(12,Math.max(5,Math.ceil(-Math.log10(a))+3)):2;return '$'+n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:digits});};
  const fmt = (v, digits=4) => { const n=Number(v); return n && (Math.abs(n)<10**-digits || Math.abs(n)>1e12) ? n.toExponential(4) : n.toLocaleString(undefined,{maximumFractionDigits:digits}); };
  function cells(parent, values, title='') { const tr=document.createElement('tr'); tr.title=title; for(const value of values){const td=document.createElement('td');td.textContent=value;tr.append(td);} parent.append(tr);return tr; }
  function pair() { return data.pairs.find(p=>p.id===$('pair').value)||data.pairs[0]; }
  function symbol() { return pair().base_symbol; }
  function baseSymbol(row) { return data.metadata[row.base_token]?.symbol||symbol(); }
  function current() { return $('market').value==='all'?pair().modes.enriched:pair().quote_modes[$('market').value]; }
  function tokenStats(p){
    const mode=p.default_quote?p.quote_modes[p.default_quote]:p.modes.enriched;
    const rows=(mode?.normalized_orders||[]).filter(r=>BigInt(r.allocated_sell_atoms)>0n);
    const ref=p.reference_available===false?null:Number(p.reference_usdc_equivalent);
    const volume=side=>side==='ask'&&ref===null?null:rows.filter(r=>r.side===side).reduce((sum,r)=>sum+(side==='bid'?Number(r.allocated_quote_atoms)/10**data.metadata[r.quote_token].decimals*Number(mode.quote_usdc_equivalent_rates[r.quote_token]):Number(r.allocated_base_atoms)/10**p.base_decimals*ref),0);
    const twapRows=(p.twap_schedules||[]).filter(r=>Number(r.remaining_parts)>0&&(p.default_quote?r.quote_token===p.default_quote:r.quote_is_stable));
    // Buy/Sell volume now includes scheduled TWAP flow (remaining, reference-valued) on the
    // matching side; TWAPs still show their own count in the TWAPs column.
    const twapVol=side=>twapRows.filter(r=>r.side===side).reduce((s,r)=>s+Number(r.remaining_usdc_equivalent),0);
    const add=(lim,tw)=>lim===null?(tw>0?tw:null):lim+tw;
    return {p,orders:rows.length,buy:add(volume('bid'),twapVol('bid')),sell:add(volume('ask'),twapVol('ask')),twaps:twapRows.length};
  }
  function renderTokenPicker(){
    $('tokenPickerOpen').replaceChildren(document.createTextNode(pair().label+' '));const arrow=document.createElement('span');arrow.textContent='⌄';$('tokenPickerOpen').append(arrow);
    const query=$('tokenSearch').value.trim().toLowerCase(),sort=$('tokenSort').value;
    const rows=data.pairs.map(tokenStats).filter(r=>(!$('tokenTwapOnly').checked||r.twaps>0)&&(!query||(r.p.label+' '+r.p.base_token).toLowerCase().includes(query)));
    rows.sort((a,b)=>(sort==='name'?a.p.label.localeCompare(b.p.label):sort==='twaps'?b.twaps-a.twaps:sort==='volume'?(b.buy+b.sell)-(a.buy+a.sell):b.orders-a.orders)||b.orders-a.orders||a.p.label.localeCompare(b.p.label));
    const focusedPair=$('tokenPickerRows').contains(document.activeElement)?document.activeElement.dataset.pair:null;
    $('tokenPickerRows').replaceChildren();
    for(const row of rows){const tr=document.createElement('tr');tr.classList.toggle('is-selected',row.p.id===pair().id);const name=document.createElement('td'),button=document.createElement('button');button.dataset.pair=row.p.id;button.textContent=row.p.label;button.title=row.p.base_token;button.addEventListener('click',()=>{ $('pair').value=row.p.id;$('tokenPicker').close();selectPair();$('tokenPickerOpen').focus();});name.append(button);if(livePairId(row.p)){const badge=document.createElement('span');badge.className='live-badge';badge.textContent='Live';badge.title='Live price, historic 24h/7d/30d charts & 24h CoW fills available';name.append(badge);}tr.append(name);
      for(const [value,cls] of [[row.orders,''],[row.buy===null?'—':'$'+compact(row.buy),'bid'],[row.sell===null?'—':'$'+compact(row.sell),'ask'],[row.twaps||'—',row.twaps?'picker-twaps':'']]){const td=document.createElement('td');td.textContent=value;td.className=cls;tr.append(td);}tr.addEventListener('click',e=>{if(e.target!==button)button.click();});$('tokenPickerRows').append(tr);}
    if(focusedPair){const target=[...$('tokenPickerRows').querySelectorAll('button')].find(b=>b.dataset.pair===focusedPair);(target||$('tokenSearch')).focus({preventScroll:true});}
    $('tokenPickerCount').textContent=rows.length+' markets';
  }
  function bindTokenPicker(){
    $('tokenPickerOpen').addEventListener('click',()=>{renderTokenPicker();$('tokenPicker').showModal();$('tokenSearch').focus();});$('tokenPickerClose').addEventListener('click',()=>$('tokenPicker').close());
    for(const id of ['tokenSearch','tokenSort','tokenTwapOnly'])$(id).addEventListener(id==='tokenSearch'?'input':'change',renderTokenPicker);
    $('tokenPicker').addEventListener('click',e=>{if(e.target===$('tokenPicker')){const r=e.target.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)e.target.close();}});
  }
  function updateNetworkButton(){const open=$('networkPickerOpen');if(!open)return;open.replaceChildren(document.createTextNode((NET?NET.label:'Network')+' '));const a=document.createElement('span');a.textContent='⌄';open.append(a);}
  function renderNetworkPicker(){
    updateNetworkButton();const body=$('networkPickerRows');if(!body)return;body.replaceChildren();
    const num=v=>v==null?'—':'$'+compact(v);
    for(const n of networkManifest){
      const s=networkSummaries[n.key],tr=document.createElement('tr');tr.classList.toggle('is-selected',Boolean(NET&&n.key===NET.key));
      const nameTd=document.createElement('td'),button=document.createElement('button');button.dataset.net=n.key;button.textContent=n.label;
      button.addEventListener('click',()=>{$('networkPicker').close();if(NET&&n.key===NET.key){$('networkPickerOpen').focus();return;}$('network').value=n.key;loadNetwork(true,n);$('networkPickerOpen').focus();});
      nameTd.append(button);tr.append(nameTd);
      const cells=s?[[s.limit_orders??'—',''],[num(s.buy_volume_usd),'bid'],[num(s.sell_volume_usd),'ask'],[s.twaps||'—',s.twaps?'picker-twaps':'']]:[['…',''],['…','bid'],['…','ask'],['…','']];
      for(const [v,cls] of cells){const td=document.createElement('td');td.textContent=v;td.className=cls;tr.append(td);}
      tr.addEventListener('click',e=>{if(e.target!==button)button.click();});body.append(tr);
    }
    $('networkPickerCount').textContent=networkManifest.length+' networks';
  }
  async function loadNetworkSummaries(){
    await Promise.all(networkManifest.map(async n=>{try{const r=await fetch(api('status.json',n),{cache:'no-store'});if(r.ok){const st=await r.json();if(st&&st.summary)networkSummaries[n.key]=st.summary;}}catch{}}));
  }
  function bindNetworkPicker(){
    const open=$('networkPickerOpen');if(!open)return;
    open.addEventListener('click',async()=>{renderNetworkPicker();$('networkPicker').showModal();await loadNetworkSummaries();if($('networkPicker').open)renderNetworkPicker();});
    const close=$('networkPickerClose');if(close)close.addEventListener('click',()=>$('networkPicker').close());
    $('networkPicker').addEventListener('click',e=>{if(e.target===$('networkPicker')){const r=e.target.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)e.target.close();}});
  }
  function updateURL(){const url=new URL(location.href);url.search='';if(NET)url.searchParams.set('chain',NET.key);url.searchParams.set('token',pair().id);if($('market').value!=='all')url.searchParams.set('quote',data.metadata[$('market').value].symbol);if(viewMode!=='depth'&&livePair()){url.searchParams.set('view',viewMode);if(priceRange&&priceRange!=='1h')url.searchParams.set('history',priceRange);}history.replaceState(null,'',url);}
  function resetLiveData(){priceEpoch++;priceData=null;histData=null;histAt=0;settleData=null;livePriceRange=null;liveLegendVis={};liveLegendGrp={};clearTimeout(liveZoomTimer);liveZoomTimer=null;}
  function selectPair({skipRender=false}={}){renderTokenPicker();userViewport=null;livePriceRange=null;liveCommonCache=null;const p=pair(),key=(NET?.key||'')+':'+p.id;if(key!==priceTokenId){resetLiveData();priceTokenId=key;}renderConversions();$('window').value='quotes';$('depth').querySelector('[value=base]').textContent=p.base_symbol;$('reference').textContent=p.reference_available===false?'—':money(p.reference_usdc_equivalent);$('reference').title=p.reference_available===false?'Reference unavailable in latest auction':p.reference_usdc_equivalent+' USDC-equivalent per '+p.base_symbol;resetSelection();markets();if(p.default_quote&&[...$('market').options].some(o=>o.value===p.default_quote))$('market').value=p.default_quote;updateViewToggle();if(!skipRender){render();updateURL();}}
  function updateViewToggle(){const el=$('viewModeFilter');if(!el)return;const canLive=livePair();el.hidden=!canLive;if(!canLive&&viewMode!=='depth'){viewMode='depth';$('viewMode').value='depth';stopPricePoll();}else if(canLive&&viewMode!=='depth'){startPricePoll();if(!priceData)pollPrice();}const isLive=canLive&&viewMode!=='depth';if($('priceRangeFilter'))$('priceRangeFilter').hidden=!isLive;updateLiveChrome(isLive);}
  function renderConversions(){const entries=pair().conversions||[];$('conversionPanel').hidden=!entries.length;$('conversions').replaceChildren();for(const c of entries){const tr=cells($('conversions'),[c.symbol,fmt(c.eth_per_token,10),c.source?'Reference ⓘ':'—']);tr.title=c.source||'';tr.children[2].title=c.source||'';}}
  function resetSelection(){selectedTwap=null;$('takeOrder').hidden=false;$('detailTitle').textContent='Selected order';CowProTakeUI.clearOrder();bookView=null;selectedUid=null;$('orderDetail').hidden=true;$('orderSearch').value='';}
  function markets() {
    $('market').replaceChildren();const option=document.createElement('option');option.value='all';option.textContent='All major stables';$('market').append(option);
    for(const address of Object.keys(pair().quote_modes).sort((a,b)=>data.metadata[a].symbol.localeCompare(data.metadata[b].symbol))){const o=document.createElement('option');o.value=address;o.textContent=data.metadata[address].symbol;$('market').append(o);}
  }
  function ammMarker(){
    const marker=pair().amm_marker;if(!marker||marker.status!=='available')return null;
    const mid=Number(marker.mid_usdc_equivalent),bid=Number(marker.bid_usdc_equivalent),ask=Number(marker.ask_usdc_equivalent);
    return [mid,bid,ask].every(v=>Number.isFinite(v)&&v>0)&&bid<=mid&&mid<=ask?{...marker,mid,bid,ask}:null;
  }
  function ammDescription(marker){
    const asset=data.metadata[marker.base_token]?.symbol||symbol(),quote=marker.quote_symbol||data.metadata[marker.quote_token]?.symbol||'quote';
    const fee=marker.fee_bps==null?NaN:Number(marker.fee_bps),curve=marker.pool_kind==='curve',feeLabel=marker.bid_fee_bps!=null&&marker.ask_fee_bps!=null&&Number(marker.bid_fee_bps)!==Number(marker.ask_fee_bps)?fmt(marker.bid_fee_bps,3)+' / '+fmt(marker.ask_fee_bps,3)+' bp bid/ask':Number.isFinite(fee)?(curve?'Base fee ':'')+fmt(fee,3)+' bp'+(curve?'':' fee'):'Directional fees';
    return {pair:asset+' / '+quote,feeLabel,curve};
  }
  function renderAmm(){
    const marker=ammMarker(),enabled=$('amm').checked,description=marker?ammDescription(marker):null;
    $('ammPool').hidden=!marker;$('ammPrices').hidden=!marker;const strip=$('amm').closest('.amm-strip');strip.classList.toggle('is-disabled',!enabled);strip.classList.toggle('has-amm',Boolean(marker));
    const fallback=Boolean(marker?.higher_ranked_discovered_pool);
    $('ammStatus').textContent=marker?description.feeLabel+' · '+(fallback?'supported fallback':'activity-ranked'):pair().amm_marker?.reason||'Pool marker unavailable';
    $('ammStatus').title=marker?(description.curve?'Curve bid/ask sample approximately $1 in each direction, including pool fees and finite-size impact; mid is geometric. Gas is excluded. ':'Pool spot price with fee-adjusted marginal bid/ask. Gas and trade-size price impact are excluded. ')+'Quote reference: '+(marker.quote_reference_source||'CoW reference')+'. Transfer taxes are excluded. '+(marker.selection_caveat||'Most active verified supported pool by surveyed 24h volume')+'. '+(marker.activity_observed_at?'Volume survey as of '+marker.activity_observed_at+'. ':'')+'Coverage may be incomplete.':'No verified on-chain pool marker is available for this snapshot.';
    if(marker){
      $('ammPool').textContent=marker.venue+' · '+description.pair;
      if(/^0x[0-9a-f]{40}$/i.test(marker.pool))$('ammPool').href=tokenExplorer(marker.pool);else if(marker.pool_kind==='v4'&&/^0x[0-9a-f]{64}$/i.test(marker.pool))$('ammPool').href='https://app.uniswap.org/explore/pools/ethereum/'+marker.pool;else $('ammPool').removeAttribute('href');
      $('ammPool').title=marker.pool+' · block '+Number(marker.block).toLocaleString()+' · '+description.feeLabel;
      $('ammBid').textContent=money(marker.bid);$('ammMid').textContent=money(marker.mid);$('ammAsk').textContent=money(marker.ask);
      $('ammPrices').title='USDC-equivalent per '+symbol()+'. Bid: output when selling the asset. Ask: cost when buying it. '+(description.curve?'Approximately $1 quotes include pool fees and finite-size impact; geometric mid; no gas.':'Marginal pool fee included; gas and size impact excluded.');
    }
    return enabled?marker:null;
  }
  function twapRows(){
    const selected=$('market').value,stable=pair().modes.enriched.quote_usdc_equivalent_rates||{};
    return (pair().twap_schedules||[]).filter(r=>{
      const price=Number(r.normalized_price),amount=Number(r.remaining_usdc_equivalent);
      const quoteMatches=selected==='all'?(r.quote_is_stable??Object.hasOwn(stable,r.quote_token)):r.quote_token===selected;
      return quoteMatches&&r.state_complete!==false&&Number(r.remaining_parts)>0&&Number.isFinite(price)&&price>0&&Number.isFinite(amount)&&amount>0;
    });
  }
  function twapVolumes(row,base){
    return base?{total:Number(row.remaining_base_atoms)/10**pair().base_decimals,slice:Number(row.slice_base_atoms)/10**pair().base_decimals}:{total:Number(row.remaining_usdc_equivalent),slice:Number(row.slice_usdc_equivalent)};
  }
  function twapFunding(row){return row.funding_status==='balance_covers_next_slice'?'Balance covers one swap':row.funding_status==='requires_funding'?'Requires funding / conditional':'Funding unverified';}
  function renderTwaps(){
    const rows=twapRows(),all=(pair().twap_schedules||[]).filter(r=>Number(r.remaining_parts)>0);
    $('twapCount').textContent=rows.length;$('twapCount').title=rows.length+' schedules in selected quote view; '+all.length+' for this asset';
    $('twapSelect').replaceChildren();const empty=document.createElement('option');empty.value='';empty.textContent='Schedules…';$('twapSelect').append(empty);
    for(const row of rows){const option=document.createElement('option');option.value=row.id;option.textContent=(row.side==='bid'?'Buy ':'Sell ')+(row.base_symbol||symbol())+' · '+money(row.normalized_price)+' · '+row.remaining_parts+' swaps';$('twapSelect').append(option);}
    $('twapSelect').hidden=!rows.length;if(selectedTwap&&rows.some(r=>r.id===selectedTwap))$('twapSelect').value=selectedTwap;
    const coverage=data.twap_coverage,pending=Number(coverage?.pending_state_parents||0),unpriced=Number(coverage?.unpriced_schedule_count||0);$('twapCoverage').textContent=rows.length?'Scheduled · not funded depth'+(pending?' · '+pending+' index pending':''):coverage?.status==='unavailable'?'TWAP index unavailable':pending?'Index state pending · '+pending:unpriced?unpriced+' schedules lack a reference price':'No schedules in this quote view';
    $('twapCoverage').title=coverage?'Public index candidates: '+(coverage.api_fetched_count??'unavailable')+'; source '+(coverage.api_status||'unavailable')+'. Recent events from block '+Number(coverage.from_block||coverage.block||0).toLocaleString()+' to '+Number(coverage.to_block||coverage.block||0).toLocaleString()+'. Private, unpublished and unsupported handlers are outside this index.':'TWAP indexing begins with publicly dispatched supported schedules; coverage can be incomplete.';
    return $('twaps').checked?rows:[];
  }
  function twapHit(chart,event){
    if(!$('twaps').checked)return null;const layout=chart._fullLayout;if(!layout)return null;
    const rect=chart.getBoundingClientRect(),x=event.clientX-rect.left-layout.xaxis._offset,y=event.clientY-rect.top-layout.yaxis._offset;
    if(x<0||x>layout.xaxis._length||y<0||y>layout.yaxis._length)return null;
    let best=null;
    for(const trace of chart.data||[]){if(!trace.meta?.twap||trace.visible==='legendonly'||trace.visible===false)continue;const distance=Math.abs(layout.xaxis.d2p(trace.x[0])-x),top=layout.yaxis.d2p(trace.y.at(-1)),bottom=layout.yaxis.d2p(0);if(distance<=9&&y>=Math.min(top,bottom)-8&&y<=Math.max(top,bottom)+8&&(!best||distance<best.distance))best={id:trace.meta.scheduleId,distance};}
    return best?twapRows().find(row=>row.id===best.id):null;
  }
  function placeHover(hover,event){hover.hidden=false;hover.style.left=Math.max(8,Math.min(event.clientX+14,window.innerWidth-hover.offsetWidth-8))+'px';hover.style.top=Math.max(8,Math.min(event.clientY+14,window.innerHeight-hover.offsetHeight-8))+'px';}
  function showTwapHover(row,event){
    const base=$('depth').value==='base',v=twapVolumes(row,base),quantity=n=>base?compact(n)+' '+symbol():'$'+compact(n),hover=$('ammHover');hover.classList.add('twap-hover');
    hover.textContent='TWAP '+(row.side==='bid'?'buy':'sell')+' · '+money(row.normalized_price)+' / '+symbol()+'\nRemaining '+quantity(v.total)+' · '+row.remaining_parts+' swaps\nOne swap '+quantity(v.slice)+(base?'':'\n'+compact(Number(row.remaining_base_atoms)/10**pair().base_decimals)+' '+symbol()+' remaining · '+compact(Number(row.slice_base_atoms)/10**pair().base_decimals)+' per swap')+'\n'+twapFunding(row)+'\nScheduled, not funded depth · click for details';placeHover(hover,event);
  }
  function relativeTime(timestamp,now=Date.now()/1000){
    const delta=Number(timestamp)-now;if(!timestamp||!Number.isFinite(delta))return 'Not scheduled';
    const seconds=Math.abs(delta);if(seconds<60)return delta>0?'In under a minute':'Just now';
    const [unit,length]=seconds>=14*86400?['week',7*86400]:seconds>=86400?['day',86400]:seconds>=3600?['hour',3600]:['minute',60];
    const count=Math.max(1,Math.round(seconds/length)),text=count+' '+unit+(count===1?'':'s');return delta>0?'In '+text:text+' ago';
  }
  function updateTwapTimes(){
    document.querySelectorAll('[data-relative-time]').forEach(el=>{const time=Number(el.dataset.relativeTime);el.textContent=el.dataset.nextSwap&&time<=Date.now()/1000?(Number(el.dataset.validUntil)>=Date.now()/1000?'Eligible now':'Awaiting updated schedule'):relativeTime(time);});
  }
  function showTwap(id){
    if(transitioning)return;
    const row=twapRows().find(r=>r.id===id);if(!row)return;
    const expanded=selectedTwap===id&&$('detailContent').querySelector('details')?.open;
    selectedTwap=id;selectedUid=null;CowProTakeUI.clearOrder();$('takeOrder').hidden=true;$('detailTitle').textContent=(row.side==='bid'?'Buy ':'Sell ')+(row.base_symbol||symbol())+' · TWAP';$('orderDetail').hidden=false;$('detailContent').replaceChildren();$('twapSelect').value=id;
    // SIZE = what the order actually SELLS each part (part_sell of sell_token), side-independent —
    // for a buy order that is the stablecoin being spent. The traded asset (base) drives the limit price.
    const soldMeta=data.metadata[row.sold_token]||{},soldSym=row.sold_symbol||soldMeta.symbol||'tokens',soldDec=row.sold_decimals??soldMeta.decimals??18,soldAmount=n=>fmt(Number(n)/10**soldDec,4)+' '+soldSym;
    const recvMeta=data.metadata[row.buy_token]||{},recvSym=recvMeta.symbol||'tokens',recvDec=recvMeta.decimals??18,tokenSym=row.base_symbol||symbol();
    const exactTime=n=>n?new Date(Number(n)*1000).toISOString().replace('T',' ').slice(0,19)+' UTC':'Not scheduled';
    const exactAmount=(atoms,decimals)=>CowProTake.formatAtoms(atoms||'0',decimals);
    const root=document.createElement('div');root.className='twap-summary';$('detailContent').append(root);
    const core=document.createElement('div');core.className='twap-core';root.append(core);
    const total=Number(row.slice_usdc_equivalent)*Number(row.total_parts);
    const totalSold=fmt(Number(row.slice_sold_atoms)/10**soldDec*Number(row.total_parts),4)+' '+soldSym;
    for(const [label,value,sub,title] of [
      ['Total scheduled',totalSold,'≈ '+money(total)+' · '+soldAmount(row.remaining_sold_atoms)+' left','Total '+soldSym+' this TWAP is scheduled to sell — for a buy order, that is the token being spent. The $ is an estimate at the current market price of what is sold, never the order’s own limit (which can be anything). “Left” counts only swaps still eligible now.'],
      ['Per swap',soldAmount(row.slice_sold_atoms),'≈ '+money(row.slice_usdc_equivalent),soldSym+' sold in each individual swap, with an estimated $ value at the current market price. The limit price is shown just below.'],
      ['Swaps left',Number(row.remaining_parts).toLocaleString(), 'of '+Number(row.total_parts).toLocaleString()+' total','Swaps still eligible to run, out of the total this schedule defines.']
    ]){const card=document.createElement('div');card.className='twap-stat';card.title=title;const name=document.createElement('span');name.className='detail-label';name.textContent=label;const main=document.createElement('strong');main.textContent=value;const note=document.createElement('small');note.textContent=sub;card.append(name,main,note);core.append(card);}
    const info=document.createElement('div');info.className='twap-info';root.append(info);
    function field(parent,label,value,title){const div=document.createElement('div');div.className='detail-field';const name=document.createElement('span');name.className='detail-label';name.textContent=label;const text=document.createElement('span');text.textContent=value;if(title)text.title=title;div.append(name,text);parent.append(div);return text;}
    field(info,'Limit price',money(Number(row.normalized_price)*Number(row.base_conversion))+' / '+tokenSym,'The worst price each swap will accept. A TWAP can set this far from the market, so it is not used for the $ estimates above.');
    const minutes=Number(row.interval_seconds)/60;field(info,'Frequency','Every '+(minutes>=60&&minutes%60===0?fmt(minutes/60,2)+(minutes===60?' hour':' hours'):fmt(minutes,2)+' min'));
    for(const [label,value,isNext] of [['Next swap',row.next_slice_at,true],['Ends',row.end_time,false]]){const el=field(info,label,relativeTime(value),exactTime(value));if(value){el.dataset.relativeTime=value;if(isNext){el.dataset.nextSwap='true';if(row.status==='current_slice'&&!row.current_child_filled&&!row.current_child_invalidated)el.dataset.validUntil=row.current_valid_to;}}}
    field(info,'Funding',row.funding_status==='balance_covers_next_slice'?'Next swap covered':row.funding_status==='requires_funding'?'Needs funding':'Not verified','Whether the wallet’s balance and allowance covered the next swap at the snapshot. This can change, and the budget may be shared with other orders.');
    const details=document.createElement('details');details.className='twap-details';details.open=Boolean(expanded);const summary=document.createElement('summary');summary.textContent='Schedule details';details.append(summary);const grid=document.createElement('div');grid.className='twap-exact';details.append(grid);root.append(details);
    for(const [label,value] of [
      ['Sold, remaining',exactAmount(row.remaining_sold_atoms,soldDec)+' '+soldSym],['Sold per swap',exactAmount(row.slice_sold_atoms,soldDec)+' '+soldSym],
      ['Min bought, remaining',exactAmount((BigInt(row.min_buy_atoms)*BigInt(row.remaining_parts)).toString(),recvDec)+' '+recvSym],['Min bought per swap',exactAmount(row.min_buy_atoms,recvDec)+' '+recvSym],
      ['Started',exactTime(row.start_time)],['Ends at',exactTime(row.end_time)],['Next eligible at',exactTime(row.next_slice_at)],
      ['Current slice',row.current_child_invalidated?'Invalidated':row.current_child_filled?'Already executed':row.status?.replaceAll('_',' ')||'Scheduled'],['Owner',row.owner],['Schedule ID',row.id],['Snapshot block',Number(row.block).toLocaleString()]
    ])field(grid,label,value);
    const links=document.createElement('div');links.className='detail-links';root.append(links);
    function link(url,text,title){const a=document.createElement('a');a.href=url;a.textContent=text;a.target='_blank';a.rel='noopener noreferrer';if(title)a.title=title;links.append(a);}
    link(row.explorer_url||row.owner_url||tokenExplorer(row.owner),row.explorer_url?'CoW Explorer · TWAP ↗':'CoW Explorer ↗','The TWAP order on CoW Explorer — the parent order and all the swaps it generates.');
    link(row.owner_url||tokenExplorer(row.owner),'Owner ↗','Wallet that placed this TWAP; its full order history.');
    if(/^0x[0-9a-f]{112}$/i.test(row.current_child_uid||''))link(orderExplorer(row.current_child_uid),row.current_child_filled&&!row.current_child_invalidated?'Current slice · filled ↗':'Current slice ↗','This generated slice may not yet have been submitted unless its fill is confirmed.');
    if(/^0x[0-9a-f]{64}$/i.test(row.creation_tx||''))link(row.creation_url||tokenExplorer(row.creation_tx),'Registration ↗');
    const note=document.createElement('span');note.className='twap-scope';note.textContent='Scheduled flow · not funded order-book depth';note.title='A TWAP is a schedule of future swaps, not resting order-book liquidity. Swaps can expire or run short of funds, so execution is not guaranteed.';root.append(note);updateTwapTimes();
  }
  // ── Live price views (supported networks & tokens) ─────────────────────────
  // Two time-series orientations of the live price, sharing the order-book depth profile:
  //  • htime — time flows left→right, price is vertical, the depth chart rotated 90° on the right.
  //  • vtime — price is horizontal (as in the depth chart), time flows bottom→top ("moves up").
  // Shared CEX/hist feeds live at price/<feed>.json and <feed>-hist.json; settlements live at
  // price/<token>-settlements.json (mainnet) or price/<network>/<token>-settlements.json (L2s).
  function livePairId(p){const cur=p||(data&&pair()),net=NET&&NET.key;return (net&&cur&&liveByNet[net]&&Object.hasOwn(liveByNet[net],cur.id))?cur.id:null;}
  function liveFeedId(pid){const net=NET&&NET.key;return (net&&liveByNet[net]&&liveByNet[net][pid])||pid;}
  function liveSettleUrl(pid){const net=NET&&NET.key;return (net&&net!=='mainnet')?('price/'+net+'/'+pid+'-settlements.json'):('price/'+pid+'-settlements.json');}
  function livePair(){return Boolean(livePairId());}
  function liveTokenSym(){const p=data&&pair();if(!p)return 'ETH';return p.id==='eth'?'ETH':(p.base_symbol||p.id.toUpperCase());}
  function priceSeriesLines(){
    // Price-history line(s) for the selected History range. <=1h uses the live 1s feed
    // (CEX median gold + mainnet Uniswap mid blue when available); >1h uses the Binance klines snapshot (one line).
    if(priceRange==='5m'||priceRange==='1h'){
      const cex=(priceData&&priceData.cex)||[],onc=((!NET||NET.key==='mainnet')&&priceData&&priceData.onchain)||[];
      const nowRef=(priceData&&priceData.as_of)||Date.now();
      const cut=nowRef-(priceRange==='5m'?5:60)*60000;   // clip BOTH lines to the window using server as_of
      const fo=onc.filter(d=>d.t>=cut),fc=cex.filter(d=>d.t>=cut),lines=[];
      if(fo.length)lines.push({t:fo.map(d=>d.t),p:fo.map(d=>d.p),color:'#8bb5f0',name:'Uniswap mid',step:true});
      if(fc.length)lines.push({t:fc.map(d=>d.t),p:fc.map(d=>d.p),color:'#f2cf72',name:'CEX median',step:false,primary:true});
      return lines;
    }
    const key={'24h':'d1','7d':'d7','30d':'d30'}[priceRange];
    const h=(histData&&histData[key])||[];
    if(!h.length)return [];
    const t=h.map(d=>d[0]),p=h.map(d=>d[1]);
    // Extend the 24h series to the latest live CEX price so recent fills (after the last 5m kline) stay in-window.
    const lat=priceData&&priceData.latest;
    if(priceRange==='24h'&&lat&&Number.isFinite(lat.cex)&&Number.isFinite(lat.t)&&lat.t>t[t.length-1]){
      t.push(lat.t);p.push(lat.cex);
    }
    return [{t,p,color:'#f2cf72',name:liveTokenSym()+'/USD',step:false,primary:true}];
  }
  function updateBandButton(){
    const btn=$('bandBtn'),val=$('bandBtnVal');
    if(!btn||!val)return;
    val.textContent=cexBandBps?('±'+cexBandBps+' bps'):'off';
    btn.classList?.toggle('is-active',cexBandBps>0);
    btn.setAttribute?.('aria-expanded',String(Boolean(bandPanel&&!bandPanel.hidden)));
  }
  function hideBandPanel(){
    clearTimeout(bandHideTO);
    if(bandPanel)bandPanel.hidden=true;
    bandOpen=false;bandPinned=false;
    updateBandButton();
  }
  function ensureFillsPopover(){
    const p=$('fillsPopover');if(!p)return null;
    const host=bandHost();
    if(host&&host.appendChild&&p.parentElement!==host)host.appendChild(p);
    return p;
  }
  function hideFillsPopover(){
    const p=$('fillsPopover');if(p)p.hidden=true;
    const btn=$('fillsBtn');if(btn)btn.setAttribute?.('aria-expanded','false');
  }
  function openFillsPopover(){
    const p=ensureFillsPopover(),btn=$('fillsBtn');if(!p||!btn)return;
    hideBandPanel();
    p.hidden=false;
    if(btn.getBoundingClientRect){
      const r=btn.getBoundingClientRect(),w=p.offsetWidth||260,vw=window.innerWidth||1200;
      p.style.left=Math.max(8,Math.min(r.left,vw-w-8))+'px';
      p.style.top=(r.bottom+6)+'px';
    }
    btn.setAttribute?.('aria-expanded','true');
  }
  function updateLiveChrome(isLive){
    const panel=typeof document!=='undefined'?document.querySelector?.('.chart-panel'):null;
    panel?.classList?.toggle('is-live',isLive);
    const title=$('chartTitle');if(title)title.textContent=isLive?'Live price & depth':'Market depth';
    const ammInput=$('amm');
    if(ammInput){
      ammInput.disabled=isLive;
      const lbl=ammInput.closest?.('.amm-toggle');
      if(lbl){
        lbl.title=isLive
          ?'AMM overlay lines are shown in Depth view; live view plots Uniswap mid over time instead.'
          :'Show the selected on-chain pool spot price and fee-adjusted marginal bid/ask. These markers add no liquidity to the limit-order book.';
      }
    }
    const twapLbl=$('twaps')?.closest?.('.twap-toggle');
    if(twapLbl){
      twapLbl.title=isLive
        ?'Scheduled TWAP flow (not funded depth). ◆ Remaining eligible volume · ━ One swap.'
        :'Scheduled TWAP flow is drawn separately and is not added to funded limit-order depth.';
    }
    const volFilter=$('volumeFilter'),settingsItems=$('settingsItems'),settingsMenu=$('settingsMenu');
    if(volFilter){
      if(isLive&&settingsItems?.insertBefore&&volFilter.parentElement!==settingsItems){
        settingsItems.insertBefore(volFilter,settingsItems.firstChild||null);
      }else if(!isLive&&settingsMenu?.parentElement?.insertBefore&&volFilter.parentElement!==settingsMenu.parentElement){
        settingsMenu.parentElement.insertBefore(volFilter,settingsMenu);
      }
    }
    const fillsBtn=$('fillsBtn');if(fillsBtn)fillsBtn.hidden=!isLive;
    const btn=$('bandBtn');if(btn)btn.hidden=!isLive;
    if(!isLive){hideBandPanel();hideFillsPopover();}
    else updateBandButton();
    const hint=$('chartHint');
    if(hint&&hint.replaceChildren&&typeof document!=='undefined'&&document.createElement){
      const sep=()=>{const s=document.createElement('span');s.className='sep';s.textContent='·';return s;};
      hint.replaceChildren(
        document.createTextNode('Drag to zoom '),sep(),
        document.createTextNode(' Double-click to reset '),sep(),
        document.createTextNode(isLive?' Click a fill ↗ CoW Explorer':' Click a point for order details')
      );
    }
  }
  function updateLiveFillStrip(horizontal,shownCount,totalCount,inBandShown,inBandTotal){
    const keyEl=$('liveFillKey'),statsEl=$('liveFillStats'),btnVal=$('fillsBtnVal'),btn=$('fillsBtn');
    if(btnVal){
      const countTxt=!totalCount?'0':(shownCount<totalCount?(shownCount+'/'+totalCount):String(totalCount));
      btnVal.textContent=fillColor==='solver'?(countTxt+' · Solver'):countTxt;
    }
    if(btn){
      btn.title=!totalCount
        ?'No settlement fills in window · Click for fill controls & legend key'
        :(shownCount+' of '+totalCount+' fills shown'+(cexBandBps>0?' ('+inBandShown+' in ±'+cexBandBps+' bps)':'')+' · Colored by '+(fillColor==='solver'?'Solver':'Side')+' · Click for fill controls & legend key');
    }
    if(keyEl&&keyEl.replaceChildren&&typeof document!=='undefined'&&document.createElement){
      const item=(glyph,label)=>{const s=document.createElement('span'),i=document.createElement('i');i.textContent=glyph;s.append(i,document.createTextNode(label));return s;};
      keyEl.replaceChildren(
        item('●','Limit (size = vol)'),
        item(horizontal?'─':'│','Exec'),
        item(horizontal?'│':'─','Price improvement')
      );
    }
    if(statsEl&&statsEl.replaceChildren&&typeof document!=='undefined'&&document.createElement){
      const loading24=priceRange==='24h'&&Boolean(settleData&&settleData.backfilling);
      if(!totalCount){
        statsEl.textContent=loading24?'Loading 24h fills…':'No fills in window';
        statsEl.title='';
      }else{
        const baseTxt=(shownCount<totalCount?(shownCount+' of '+totalCount):(totalCount+(totalCount===1?' fill':' fills')))+(loading24?' · loading 24h…':'');
        if(cexBandBps>0){
          const bSpan=document.createElement('span');bSpan.className='band-stat';
          bSpan.textContent=inBandShown+' in ±'+cexBandBps+' bps';
          statsEl.replaceChildren(document.createTextNode(baseTxt+' · '),bSpan);
          statsEl.title=inBandTotal+' of '+totalCount+' total fills in window executed within ±'+cexBandBps+' bps of CEX reference';
        }else{
          statsEl.textContent=baseTxt;
          statsEl.title=shownCount+' largest fills plotted (of '+totalCount+' total in window)';
        }
      }
    }
  }
  function renderLive({reuseCommon=false}={}){
    updateLiveChrome(true);
    const horizontal=viewMode==='htime';
    const C=(reuseCommon&&liveCommonCache)?liveCommonCache:(liveCommonCache=renderCommon());
    const lines=priceSeriesLines();
    // Capture current legend visibility before sizing depth/annotations so hidden traces stay hidden.
    const cur=$('chart').data;
    if(cur)for(const t of cur){
      if(t.name&&t.visible!==undefined)liveLegendVis[t.name]=t.visible;
      if(t.legendgroup&&t.name&&t.visible!==undefined)liveLegendGrp[t.legendgroup]=t.visible;
    }
    // Shared price axis = user's zoomed window (preserving off-center zooms/pans), or
    // auto-centered symmetrically around Uniswap mid covering the depth window and history.
    let priceRng;
    if(livePriceRange){
      priceRng=[Math.max(0,Math.min(livePriceRange[0],livePriceRange[1])),Math.max(livePriceRange[0],livePriceRange[1])];
    }else{
      const center=liveCenter(C.ref);
      const hp=lines.flatMap(l=>l.p).filter(Number.isFinite);
      const winMode=$('window')?.value;
      let lo,hi;
      if(winMode==='quotes'){
        // In live "Best quotes" mode, frame the price history and near-market best bid/ask
        // without letting far-away TWAP orders blow up the price axis by 10x.
        const near=[C.bid,C.ask].filter(v=>v!=null&&v>0&&Math.abs(v-center)<=center*0.08);
        const pts=[...hp,...near,center].filter(Number.isFinite);
        lo=Math.min(...pts);hi=Math.max(...pts);
      }else{
        const q=[C.bid,C.ask,C.ref].filter(v=>v!=null&&v>0);
        lo=C.bounds?C.bounds[0]:(q.length?Math.min(...q)*0.97:C.ref*0.95);
        hi=C.bounds?C.bounds[1]:(q.length?Math.max(...q)*1.03:C.ref*1.05);
        if(hp.length){lo=Math.min(lo,Math.min(...hp));hi=Math.max(hi,Math.max(...hp));}
      }
      const pad=winMode==='quotes'?1.12:1.04;
      const minHalf=winMode==='quotes'?center*0.008:center*0.004;
      const half=Math.max(Math.abs(center-lo),Math.abs(hi-center),minHalf)*pad;
      priceRng=[Math.max(0,center-half),center+half];
    }
    const times=lines.flatMap(l=>l.t),tmin=times.length?Math.min(...times):null,tmax=times.length?Math.max(...times):null;
    const visDepthTraces=C.traces.filter(t=>{
      const vis=(t.legendgroup&&t.legendgroup in liveLegendGrp)?liveLegendGrp[t.legendgroup]:(t.name&&t.name in liveLegendVis?liveLegendVis[t.name]:t.visible);
      return vis!=='legendonly'&&vis!==false;
    });
    const rawDepth=visibleDepthRaw(visDepthTraces,priceRng,'x');
    const hasVisibleDepth=rawDepth>0;
    const rawMax=Math.max(rawDepth,C.logFloor);
    const upper=((C.log?Math.log10(1+rawMax/C.logFloor):rawMax)*1.08)||1;
    const ticks=volumeTicks(rawMax,C.log,C.logFloor,C.base);
    // Reference marker only (AMM lines intentionally omitted here — the live price lines carry the mid).
    const priceLine=(pos,style)=>horizontal
      ?{type:'line',yref:'y',y0:pos,y1:pos,xref:'paper',x0:0,x1:1,...style}
      :{type:'line',xref:'x',x0:pos,x1:pos,yref:'paper',y0:0,y1:1,...style};
    const shapes=[];
    if(C.hasReference&&C.ref>=priceRng[0]&&C.ref<=priceRng[1])shapes.push(priceLine(C.ref,{line:{color:'#8d9db8',width:1,dash:'dash'}}));
    // ONE plot, shared PRICE axis, two value axes overlaid in the same box: time + order-book depth.
    // Depth keeps its price coordinate on the shared axis; the price-history line is price-over-time.
    // IMPORTANT: never attach `marker: undefined` on line-only traces — Plotly checks `'line' in trace.marker`!
    const rotateMarker=m=>m&&Array.isArray(m.symbol)?{...m,symbol:m.symbol.map(s=>s==='line-ew'?'line-ns':s)}:m;
    const depth=C.traces.map(t=>horizontal
      ?{...t,x:t.y,y:t.x,xaxis:'x2',yaxis:'y',fill:t.fill==='tozeroy'?'tozerox':t.fill,...(t.meta?.twap?{marker:rotateMarker(t.marker)}:{})}
      :{...t,xaxis:'x',yaxis:'y2'});
    // Visible translucent ±bps ribbon around the CEX median / historic line whenever cexBandBps > 0.
    // Closed polygon (`fill:'toself'`) works identically in both htime and reversed-time vtime.
    const bandTr=[];
    if(cexBandBps>0){
      const cexLine=lines.find(l=>l.primary||l.name==='CEX median'||l.name.endsWith('/USD'));
      if(cexLine&&cexLine.t.length>=2){
        const k=cexBandBps/1e4,up=cexLine.p.map(p=>p*(1+k)),dn=cexLine.p.map(p=>p*(1-k));
        const tPoly=[...cexLine.t,...cexLine.t.slice().reverse()],pPoly=[...up,...dn.slice().reverse()];
        bandTr.push({
          type:'scatter',mode:'lines',fill:'toself',fillcolor:'rgba(232,196,106,0.22)',
          line:{color:'rgba(232,196,106,0)',width:0},
          x:horizontal?tPoly:pPoly,y:horizontal?pPoly:tPoly,
          xaxis:'x',yaxis:'y',hoverinfo:'skip',showlegend:false,
          meta:{cexBand:true,bandFor:cexLine.name}
        });
      }
    }
    // Each price line is its own independent legend entry (no legendgroup -> click toggles one line).
    const pFmt=C.ref<0.01?'$.6f':C.ref<1?'$.4f':C.ref<100?'$.3f':'$,.2f';
    const price=lines.map(l=>horizontal
      ?{type:'scatter',mode:'lines',x:l.t,y:l.p,xaxis:'x',yaxis:'y',line:{color:l.color,width:l.name==='Uniswap mid'?1.5:1.8,shape:l.step?'hv':'linear'},name:l.name,hovertemplate:l.name+' %{y:'+pFmt+'}<br>%{x|%b %d, %H:%M:%S}<extra></extra>'}
      :{type:'scatter',mode:'lines',x:l.p,y:l.t,xaxis:'x',yaxis:'y',line:{color:l.color,width:l.name==='Uniswap mid'?1.5:1.8,shape:l.step?'vh':'linear'},name:l.name,hovertemplate:l.name+' %{x:'+pFmt+'}<br>%{y|%b %d, %H:%M:%S}<extra></extra>'});
    // CoW settlements over the visible window (Design B: a tick at the execution price, a volume-sized
    // dot at the limit price, a whisker between them). Click a dot -> the order on CoW Explorer.
    const settleTr=[];
    let shownFills=0,totalFills=0,inBandShown=0,inBandTotal=0;
    if(settleData&&Array.isArray(settleData.trades)&&tmax!=null){
      const lo=Math.min(tmin,tmax),hi=Math.max(tmin,tmax),wideWin=(hi-lo)>6*3600000;
      const win=settleData.trades.filter(s=>s.t>=lo&&s.t<=hi&&Number.isFinite(s.exec));
      totalFills=win.length;
      const ssize=v=>Math.max(4,Math.min(20,Math.sqrt(Math.max(v,1))/12));
      const vfmt=v=>v>=1000?'$'+(v/1000).toFixed(v>=10000?0:1)+'k':'$'+Math.round(v);
      const qfmt=n=>{
        if(!Number.isFinite(n)||n<=0)return '';
        const trim=s=>s.includes('.')?s.replace(/\.?0+$/,''):s;
        if(n>=1e9)return trim((n/1e9).toFixed(n>=1e10?0:1))+'B';
        if(n>=1e6)return trim((n/1e6).toFixed(n>=1e7?0:1))+'M';
        if(n>=1e3)return trim((n/1e3).toFixed(n>=1e5?0:1))+'k';
        if(n>=10)return trim(n.toFixed(n>=100?0:1));
        if(n>=1)return trim(n.toFixed(2));
        return trim(n.toFixed(Math.min(6,Math.max(2,-Math.floor(Math.log10(n))+2))));
      };
      const tfmt=t=>wideWin
        ?new Date(t).toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})
        :new Date(t).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'});
      const fmtMag=a=>a>=100?(a/100).toFixed(a>=1000?1:2)+'%':(a+(a===1?' bp':' bps'));
      const fmtBench=(label,exec,ref,side)=>{
        if(!ref||!Number.isFinite(ref))return null;
        const r=Math.round((side==='buy'?(ref-exec):(exec-ref))/ref*1e4);
        if(r===0)return '<span style="color:#a0a0ab">at '+label+'</span>';
        const clr=r>0?'#8bd4b5':'#e5aaa4';
        return '<span style="color:'+clr+'">'+fmtMag(Math.abs(r))+(r>0?' better':' worse')+'</span> <span style="color:#a0a0ab">than '+label+'</span>';
      };
      const adjPx=(p,s)=>{
        if(p==null||!Number.isFinite(p))return p;
        const bps=Number(s.partnerBps)||0;
        if(!(bps>0&&bps<5000))return p;
        const f=bps/1e4;
        return s.side==='buy'?p*(1-f):p/(1-f);
      };
      const cowExec=s=>adjPx(s.exec,s),cowLim=s=>s.limit==null?null:adjPx(s.limit,s);
      const fmtTooltip=(s,tokSym,cexP,oncP)=>{
        const isBuy=s.side==='buy',sideClr=isBuy?'#8bd4b5':'#e8ada8',qSym=escHtml(s.quote||'');
        const ex=cowExec(s),lim=cowLim(s),pBps=Number(s.partnerBps)||0;
        const baseQty=s.exec>0?s.vol/s.exec:null,quoteQty=s.quoteUsd>0?s.vol/s.quoteUsd:s.vol;
        const baseTxt=(baseQty?qfmt(baseQty):vfmt(s.vol))+' '+tokSym;
        const quoteTxt=qSym?(quoteQty?qfmt(quoteQty)+' ':'')+qSym:'';
        const usdTag=s.quoteUsd>0?' <span style="color:#7c7c89">('+vfmt(s.vol)+')</span>':'';
        const line1='<b style="color:'+sideClr+'">'+(isBuy?'Bought ':'Sold ')+baseTxt+'</b>'+(quoteTxt?' <span style="color:#a0a0ab">'+(isBuy?'with ':'for ')+quoteTxt+'</span>'+usdTag:'');
        let line2='Filled <b>'+money(ex)+'</b>';
        if(lim!=null){
          const r=Math.round((isBuy?(lim-ex):(ex-lim))/ex*1e4);
          if(r===0)line2+=' <span style="color:#a0a0ab">· at limit</span>';
          else line2+=' <span style="color:#a0a0ab">· limit '+money(lim)+' (</span><span style="color:'+(r>0?'#8bd4b5':'#e5aaa4')+'">'+fmtMag(Math.abs(r))+(r>0?' better':' worse')+'</span><span style="color:#a0a0ab">)</span>';
        }
        const bCex=fmtBench('CEX',ex,cexP,s.side),bUni=fmtBench('Uni',ex,oncP,s.side);
        const benches=[bCex,bUni].filter(Boolean);
        const solverName=escHtml(s.solver||(s.solverAddr?short(s.solverAddr):'unknown'));
        const solverTag='<span style="color:#a0a0ab">Solver</span> '+solverName;
        const lines=[line1,line2];
        if(pBps>0&&pBps<5000){
          const appLbl=s.app?escHtml(s.app)+' fee':'partner fee';
          lines.push('<span style="color:#a0a0ab">Excl. '+fmtMag(pBps)+' '+appLbl+' · net '+money(s.exec)+'</span>');
        }
        let footMeta=tfmt(s.t);
        if(benches.length===2){
          lines.push(benches.join(' <span style="color:#70707c">·</span> '));
          footMeta='Solver '+solverName+' · '+footMeta;
        }else if(benches.length===1){
          lines.push(benches[0]+' <span style="color:#70707c">·</span> '+solverTag);
        }else{
          lines.push(solverTag);
        }
        lines.push('<span style="color:#8f8f9c">'+footMeta+' · Click ↗ CoW Explorer</span>');
        return lines.join('<br>');
      };
      const nearP=(arr,t,maxDiff)=>{if(!arr||!arr.length)return null;let best=arr[0],bd=Math.abs(arr[0].t-t);for(const d of arr){const dd=Math.abs(d.t-t);if(dd<bd){bd=dd;best=d;}}return bd<=maxDiff?best.p:null;};
      const interpHist=(rows,t,maxDiff)=>{
        if(!rows||!rows.length)return null;
        let prev=null;
        for(const d of rows){
          if(d[0]===t)return d[1];
          if(d[0]>t){
            if(prev&&(d[0]-prev[0])<=maxDiff*2)return prev[1]+(d[1]-prev[1])*((t-prev[0])/(d[0]-prev[0]));
            if((d[0]-t)<=maxDiff)return d[1];
            return prev&&(t-prev[0])<=maxDiff?prev[1]:null;
          }
          prev=d;
        }
        return prev&&Math.abs(t-prev[0])<=maxDiff?prev[1]:null;
      };
      const cexA=(priceData&&priceData.cex)||[],oncA=((!NET||NET.key==='mainnet')&&priceData&&priceData.onchain)||[],rawD1=(histData&&histData.d1)||[];
      const latP=priceData&&priceData.latest;
      const histD1=(rawD1.length&&latP&&Number.isFinite(latP.cex)&&Number.isFinite(latP.t)&&latP.t>rawD1[rawD1.length-1][0])
        ?[...rawD1,[latP.t,latP.cex]]:rawD1;
      // Match fills to the live 1s CEX median (within 2m) first, falling back to linearly interpolated 5m klines (matching the plotted line) for 24h fills.
      const cexAt=t=>nearP(cexA,t,120000)??interpHist(histD1,t,360000);
      const oncAt=t=>nearP(oncA,t,120000);
      // CEX band: when active (1-50 bps), fills executed within ±bps of the CEX reference at their
      // time stay solid; fills (and their whiskers) outside the band fade while remaining legible. Off (0) -> all solid.
      const inBand=s=>{if(!cexBandBps)return true;const m=cexAt(s.t);if(m==null)return true;return Math.abs(cowExec(s)-m)<=m*cexBandBps/1e4;};
      const bandBase=s=>inBand(s)?1:0.24;
      for(const s of win)if(inBand(s))inBandTotal++;
      const bucket=s=>{const n=(s.solver||'').toLowerCase();return /rizz/.test(n)?'Rizzolver':/fusion/.test(n)?'Dfusion':'Other';};
      const bySolver=fillColor==='solver';
      const groups=bySolver
        ? [['Rizzolver','#e8872e','rgba(232,135,46,0.45)'],['Dfusion','#e05fd0','rgba(224,95,208,0.42)'],['Other','#9aa0ab','rgba(154,160,171,0.38)']]
        : [['buy','#77c9a6','rgba(119,201,166,0.5)'],['sell','#dc9a94','rgba(220,154,148,0.45)']];
      const keyOf=s=>bySolver?bucket(s):s.side;
      for(const [key,c,fc] of groups){
        const fs=win.filter(s=>keyOf(s)===key).sort((a,b)=>b.vol-a.vol).slice(0,fillTop);   // largest N per group
        if(!fs.length)continue;
        shownFills+=fs.length;
        for(const s of fs)if(inBand(s))inBandShown++;
        const grp='settle·'+key,label=bySolver?key:(key==='buy'?'Buy fills':'Sell fills'),at=(price,t)=>horizontal?{x:t,y:price}:{x:price,y:t};
        const wxIn=[],wyIn=[],wxOut=[],wyOut=[];
        for(const s of fs){
          const lim=cowLim(s);
          if(lim==null)continue;
          const a=at(cowExec(s),s.t),b=at(lim,s.t);
          if(inBand(s)){wxIn.push(a.x,b.x,null);wyIn.push(a.y,b.y,null);}
          else{wxOut.push(a.x,b.x,null);wyOut.push(a.y,b.y,null);}
        }
        if(wxIn.length)settleTr.push({x:wxIn,y:wyIn,xaxis:'x',yaxis:'y',mode:'lines',line:{color:c,width:1.3},opacity:0.65,hoverinfo:'skip',showlegend:false,legendgroup:grp,meta:{settle:true,deco:true,wh:true}});
        if(wxOut.length)settleTr.push({x:wxOut,y:wyOut,xaxis:'x',yaxis:'y',mode:'lines',line:{color:c,width:1.1},opacity:0.18,hoverinfo:'skip',showlegend:false,legendgroup:grp,meta:{settle:true,deco:true,wh:true}});
        settleTr.push({x:fs.map(s=>at(cowExec(s),s.t).x),y:fs.map(s=>at(cowExec(s),s.t).y),xaxis:'x',yaxis:'y',mode:'markers',
          marker:{symbol:horizontal?'line-ew-open':'line-ns-open',size:12,color:c,opacity:fs.map(bandBase),line:{color:c,width:1.7}},hoverinfo:'skip',showlegend:false,legendgroup:grp,meta:{settle:true,deco:true}});
        settleTr.push({x:fs.map(s=>{const lim=cowLim(s);return at(lim==null?cowExec(s):lim,s.t).x;}),y:fs.map(s=>{const lim=cowLim(s);return at(lim==null?cowExec(s):lim,s.t).y;}),
          xaxis:'x',yaxis:'y',mode:'markers',name:label,legendgroup:grp,meta:{settle:true},
          marker:{size:fs.map(s=>ssize(s.vol)),color:fc,opacity:fs.map(bandBase),line:{color:c,width:1.4}},
          customdata:fs.map(s=>{const tokSym=escHtml(liveTokenSym());
            const cexP=cexAt(s.t),oncP=oncAt(s.t);
            return [fmtTooltip(s,tokSym,cexP,oncP),'','','','','',s.uid];}),
          hovertemplate:'%{customdata[0]}<extra></extra>'});
      }
    }
    updateLiveFillStrip(horizontal,shownFills,totalFills,inBandShown,inBandTotal);
    // Preserve show/hide across live re-renders and range switches. Keep it per legend-group
    // (settlement = whisker+tick+dot share a group) so toggling one legend entry hides the whole thing.
    const allTraces=[...depth,...bandTr,...price,...settleTr];
    for(const t of allTraces){
      if(t.meta?.cexBand&&t.meta.bandFor in liveLegendVis&&liveLegendVis[t.meta.bandFor]!==undefined)t.visible=liveLegendVis[t.meta.bandFor];
      else if(t.legendgroup&&t.legendgroup in liveLegendGrp&&liveLegendGrp[t.legendgroup]!==undefined)t.visible=liveLegendGrp[t.legendgroup];
      else if(t.name&&t.name in liveLegendVis&&liveLegendVis[t.name]!==undefined)t.visible=liveLegendVis[t.name];
    }
    // Live-only annotations: labeled CoW reference, "now" price badge(s), and off-screen best quote callouts.
    const annotations=[],pLo=priceRng[0],pHi=priceRng[1],pSpan=Math.max(pHi-pLo,1e-9);
    const centerRef=liveCenter(C.ref)||C.ref;
    const pctDist=p=>{if(!centerRef)return '';const d=(p-centerRef)/centerRef*100;return ' ('+(d>=0?'+':'')+d.toFixed(1)+'%)';};
    const isLineVis=l=>l&&l.p.length&&liveLegendVis[l.name]!=='legendonly'&&liveLegendVis[l.name]!==false;
    const cexVis=lines.find(l=>(l.primary||l.name==='CEX median'||l.name.endsWith('/USD'))&&isLineVis(l));
    const uniVis=lines.find(l=>l.name==='Uniswap mid'&&isLineVis(l));
    const cexNow=cexVis?cexVis.p[cexVis.p.length-1]:null;
    const uniNow=uniVis?uniVis.p[uniVis.p.length-1]:null;
    const shownNowPrices=[];
    if(C.hasReference&&C.ref>=pLo&&C.ref<=pHi){
      if(horizontal){
        annotations.push({name:'live-ref',xref:'paper',yref:'y',x:0.005,y:C.ref,xanchor:'left',yanchor:'bottom',yshift:2,text:'CoW ref '+money(C.ref),showarrow:false,font:{color:'#9fb0cb',size:10},bgcolor:'rgba(16,16,18,0.82)',borderpad:2});
      }else{
        const refFrac=(C.ref-pLo)/pSpan;
        annotations.push({name:'live-ref',xref:'x',yref:'paper',x:C.ref,y:(refFrac<0.24||refFrac>0.76)?0.91:0.99,xanchor:'center',yanchor:'top',text:'Ref '+money(C.ref),showarrow:false,font:{color:'#9fb0cb',size:10},bgcolor:'rgba(16,16,18,0.82)',borderpad:2});
      }
    }
    if(cexNow!=null&&cexNow>=pLo&&cexNow<=pHi){
      shownNowPrices.push(cexNow);
      const label=(cexVis.name==='CEX median'?'CEX ':'')+money(cexNow);
      annotations.push(horizontal
        ?{name:'live-now-cex',xref:'paper',yref:'y',x:0.996,y:cexNow,xanchor:'right',yanchor:'middle',text:label,showarrow:false,font:{color:'#f6de96',size:10},bgcolor:'rgba(38,32,18,0.92)',bordercolor:'rgba(242,207,114,0.55)',borderwidth:1,borderpad:3}
        :{name:'live-now-cex',xref:'x',yref:'paper',x:cexNow,y:0.008,xanchor:'center',yanchor:'bottom',text:label,showarrow:false,font:{color:'#f6de96',size:10},bgcolor:'rgba(38,32,18,0.92)',bordercolor:'rgba(242,207,114,0.55)',borderwidth:1,borderpad:3});
    }
    if(uniNow!=null&&uniNow>=pLo&&uniNow<=pHi&&(cexNow==null||Math.abs(uniNow-cexNow)/pSpan>(horizontal?0.065:0.14))){
      shownNowPrices.push(uniNow);
      const label='Uni '+money(uniNow);
      annotations.push(horizontal
        ?{name:'live-now-uni',xref:'paper',yref:'y',x:0.996,y:uniNow,xanchor:'right',yanchor:'middle',text:label,showarrow:false,font:{color:'#b8d2fa',size:10},bgcolor:'rgba(20,28,42,0.92)',bordercolor:'rgba(139,181,240,0.55)',borderwidth:1,borderpad:3}
        :{name:'live-now-uni',xref:'x',yref:'paper',x:uniNow,y:0.008,xanchor:'center',yanchor:'bottom',text:label,showarrow:false,font:{color:'#b8d2fa',size:10},bgcolor:'rgba(20,28,42,0.92)',bordercolor:'rgba(139,181,240,0.55)',borderwidth:1,borderpad:3});
    }
    let offTop=0,offBot=0,offLeft=0,offRight=0;
    const nowNearTop=shownNowPrices.some(p=>(p-pLo)/pSpan>0.89),nowNearBot=shownNowPrices.some(p=>(p-pLo)/pSpan<0.11);
    const addOffscreenQuote=(side,p)=>{
      if(p==null||!Number.isFinite(p)||(p>=pLo&&p<=pHi))return;
      const above=p>pHi,baseLabel=(side==='ask'?'Best ask ':'Best bid ')+money(p)+pctDist(p);
      const style=side==='ask'
        ?{font:{color:'#e8ada8',size:10},bgcolor:'rgba(32,22,23,0.92)',bordercolor:'rgba(220,154,148,0.48)',borderwidth:1,borderpad:3}
        :{font:{color:'#92dbb9',size:10},bgcolor:'rgba(19,30,26,0.92)',bordercolor:'rgba(119,201,166,0.48)',borderwidth:1,borderpad:3};
      if(horizontal){
        if(above){
          annotations.push({name:'live-offscreen-'+side,xref:'paper',yref:'paper',x:nowNearTop?0.84:0.996,y:offTop?0.925:0.99,xanchor:'right',yanchor:'top',text:'↑ '+baseLabel,showarrow:false,...style});
          offTop++;
        }else{
          annotations.push({name:'live-offscreen-'+side,xref:'paper',yref:'paper',x:nowNearBot?0.84:0.996,y:offBot?0.075:0.01,xanchor:'right',yanchor:'bottom',text:'↓ '+baseLabel,showarrow:false,...style});
          offBot++;
        }
      }else{
        if(!above){
          annotations.push({name:'live-offscreen-'+side,xref:'paper',yref:'paper',x:0.006,y:offLeft?0.915:0.988,xanchor:'left',yanchor:'top',text:'← '+baseLabel,showarrow:false,...style});
          offLeft++;
        }else{
          annotations.push({name:'live-offscreen-'+side,xref:'paper',yref:'paper',x:0.994,y:offRight?0.915:0.988,xanchor:'right',yanchor:'top',text:baseLabel+' →',showarrow:false,...style});
          offRight++;
        }
      }
    };
    addOffscreenQuote('ask',C.ask);
    addOffscreenQuote('bid',C.bid);
    const mobile=window.innerWidth<600,grid='#1c1c23';
    const priceAx={title:{text:(mobile?'$ / ':'Price · $ / ')+symbol(),font:{size:mobile?10:11}},tickprefix:'$',tickformat:C.ref<0.001?'.3g':C.ref<1?',.4f':C.ref<10?',.3f':',.0f',showgrid:true,gridcolor:grid,zeroline:false,minallowed:0,range:priceRng,autorange:false};
    const timeAx={type:'date',gridcolor:grid,zeroline:false,fixedrange:true};
    const volAx=hasVisibleDepth
      ?{tickmode:'array',tickvals:ticks.tickvals,ticktext:ticks.ticktext,autorange:false,rangemode:'tozero',showgrid:false,zeroline:false,fixedrange:true,title:{text:C.base?'Depth · '+symbol():'Depth · $',font:{size:10},standoff:4}}
      :{showticklabels:false,ticks:'',autorange:false,rangemode:'tozero',showgrid:false,zeroline:false,fixedrange:true,title:{text:''}};
    // Pin the time axis to the data so "now" sits exactly on the price axis (no autorange padding):
    // horizontal -> now at the right edge [tmin,tmax]; vertical -> now at the bottom edge [tmax,tmin].
    const tOk=tmax!=null&&tmax>tmin,tRangeH=tOk?{range:[tmin,tmax],autorange:false}:{},tRangeV=tOk?{range:[tmax,tmin],autorange:false}:{autorange:'reversed'};
    const layout=horizontal
      ?{yaxis:{...priceAx,domain:[0,1],anchor:'x'},xaxis:{...timeAx,...tRangeH,domain:[0,1],anchor:'y',title:{text:'time →',font:{size:11}}},xaxis2:{...volAx,domain:[0,1],anchor:'y',overlaying:'x',side:'top',range:[upper,0]}}
      :{xaxis:{...priceAx,domain:[0,1],anchor:'y'},yaxis:{...timeAx,...tRangeV,domain:[0,1],anchor:'x',title:{text:'time · now ↓',font:{size:11}}},yaxis2:{...volAx,domain:[0,1],anchor:'x',overlaying:'y',side:'right',range:[0,upper]}};
    // Keep topM constant in htime regardless of hasVisibleDepth so zooming across the first resting
    // quote never shifts the plot rectangle vertically under the cursor.
    const ch=chartHeight(),topM=horizontal?(mobile?78:64):(mobile?52:40),botM=48,plotH=Math.max(180,ch-topM-botM);
    const legendY=1+(horizontal?(mobile?46:38):10)/plotH;
    const uirev=viewMode+'|'+(livePairId()||'eth')+'|'+priceRange;
    const plotted=Plotly.react('chart',allTraces,{uirevision:uirev,paper_bgcolor:'#101012',plot_bgcolor:'#101012',font:{color:'#b7b7c1',family:'Inter,Arial,sans-serif',size:11},height:ch,margin:{l:mobile?54:72,r:horizontal?22:(mobile?44:56),t:topM,b:botM},legend:{orientation:'h',x:0,y:legendY,yanchor:'bottom',font:{size:mobile?9.5:11},tracegroupgap:mobile?8:12,itemclick:'toggle',itemdoubleclick:'toggleothers'},dragmode:'zoom',hovermode:'closest',hoverlabel:{bgcolor:'#1c1d23',bordercolor:'#474853',font:{color:'#eeeef1',size:11,family:'Inter,Arial,sans-serif'},align:'left',namelength:0},modebar:{color:'#797984',activecolor:'#c4d6fa',bgcolor:'#101013'},shapes,annotations,...layout},{responsive:true,displaylogo:false,scrollZoom:true,displayModeBar:'hover',modeBarButtonsToRemove:['autoScale2d','zoomIn2d','zoomOut2d','select2d','lasso2d'],toImageButtonOptions:{format:'svg',filename:'cowpro-'+(livePairId()||'eth')+'-live'}});
    updateVisibleCount(priceRng);
    Promise.resolve(plotted).then(()=>{bindChartHandlers($('chart'));wireCexBandLegend($('chart'));});
  }
  function bandHost(){
    if(typeof document==='undefined')return null;
    return document.fullscreenElement||document.querySelector?.('.chart-panel')||document.body||null;
  }
  function openBandPanelAt(anchor,pinned=false){
    const p=ensureBandPanel();if(!p||!anchor||!anchor.getBoundingClientRect)return;
    if(pinned)hideFillsPopover();
    clearTimeout(bandHideTO);bandOpen=true;if(pinned)bandPinned=true;
    p.hidden=false;
    const r=anchor.getBoundingClientRect();
    const w=p.offsetWidth||230,vw=window.innerWidth||1200;
    p.style.left=Math.max(8,Math.min(r.left,vw-w-8))+'px';
    p.style.top=(r.bottom+6)+'px';
    updateBandButton();
  }
  function ensureBandPanel(){
    if(typeof document==='undefined'||!document.createElement)return null;
    const host=bandHost();if(!host||!host.appendChild)return null;
    if(!bandPanel){
      const p=document.createElement('div');p.className='cex-band';p.hidden=true;
      const val=document.createElement('b');val.id='cexBandVal';val.textContent=cexBandBps?('±'+cexBandBps+' bps'):'off';
      const inp=document.createElement('input');inp.type='range';inp.id='cexBandRange';inp.min='0';inp.max='50';inp.step='1';inp.value=String(cexBandBps);inp.setAttribute('aria-label','CEX price band in bps');
      p.append(document.createTextNode('CEX band '),val,inp);
      p.addEventListener('mouseenter',()=>{clearTimeout(bandHideTO);bandOpen=true;});
      p.addEventListener('mouseleave',()=>{if(bandPinned)return;clearTimeout(bandHideTO);bandHideTO=setTimeout(()=>{hideBandPanel();},260);});
      inp.addEventListener('input',e=>{cexBandBps=+e.target.value;val.textContent=cexBandBps?('±'+cexBandBps+' bps'):'off';clearTimeout(bandHideTO);bandOpen=true;updateBandButton();if(viewMode!=='depth'&&livePair())renderLive({reuseCommon:true});});
      bandPanel=p;
    }
    // Always keep the popover mounted inside the active fullscreen element (or .chart-panel)
    // so native Fullscreen API top-layer rendering never hides it behind the fullscreen chart.
    if(bandPanel.parentElement!==host)host.appendChild(bandPanel);
    return bandPanel;
  }
  // Hover the "CEX median" legend entry -> reveal the band slider anchored beneath it. Re-wired after
  // each live re-render (Plotly rebuilds the legend); the poll pauses while the panel is open (bandOpen).
  function wireCexBandLegend(chart){
    if(viewMode==='depth'||!chart||!chart.querySelectorAll)return;
    const p=ensureBandPanel();if(!p)return;let target=null;
    chart.querySelectorAll('.legend .traces').forEach(n=>{const txt=n.querySelector('.legendtext');const lbl=txt&&txt.textContent.trim();if(lbl==='CEX median'||(lbl&&lbl.endsWith('/USD')))target=n;});
    if(!target||target._cexWired)return;target._cexWired=true;target.style.cursor='ns-resize';
    target.addEventListener('mouseenter',()=>{if(!bandPinned)openBandPanelAt(target,false);});
    target.addEventListener('mouseleave',()=>{if(bandPinned)return;clearTimeout(bandHideTO);bandHideTO=setTimeout(()=>{hideBandPanel();},260);});
  }
  async function pollPrice(){
    const tid=livePairId();
    if(!tid||pricePolling||document.hidden)return;
    pricePolling=true;
    const epoch=priceEpoch,netKey=NET&&NET.key,fid=liveFeedId(tid),sUrl=liveSettleUrl(tid);
    const stillSame=()=>epoch===priceEpoch&&netKey===(NET&&NET.key)&&tid===livePairId();
    try{
      const [pRes,sRes]=await Promise.all([
        fetch('price/'+fid+'.json',{cache:'no-store'}).then(r=>r.ok?r.json():null).catch(()=>null),
        fetch(sUrl,{cache:'no-store'}).then(r=>r.ok?r.json():null).catch(()=>null),
      ]);
      if(!stillSame())return;
      if(pRes)priceData=pRes;
      if(sRes)settleData=sRes;
      if(['24h','7d','30d'].includes(priceRange)&&(!histData||Date.now()-histAt>60000)){
        try{
          const r=await fetch('price/'+fid+'-hist.json',{cache:'no-store'});
          if(r.ok&&stillSame()){histData=await r.json();histAt=Date.now();}
        }catch{}
      }
      if(!stillSame())return;
      if(viewMode!=='depth'&&livePair()&&!hoverActive&&!bandOpen&&!chartDragging&&Date.now()>=wheelActiveUntil)renderLive({reuseCommon:true});
    }finally{pricePolling=false;}
  }
  function startPricePoll(){if(pricePollTimer)return;pollPrice();pricePollTimer=setInterval(pollPrice,1500);}
  function stopPricePoll(){if(pricePollTimer){clearInterval(pricePollTimer);pricePollTimer=null;}}
  function fsApply(on){
    const panel=document.querySelector('.chart-panel');if(panel)panel.classList.toggle('fullscreen',on);
    document.body.classList.toggle('chart-fs',on);
    const b=$('fullscreen');if(b){b.textContent=on?'⤡':'⤢';b.setAttribute('aria-pressed',String(on));}
    if(bandPanel)ensureBandPanel();   // reparent into fullscreenElement / .chart-panel
    ensureFillsPopover();             // reparent fills popover into fullscreenElement / .chart-panel
    requestAnimationFrame(()=>{if($('chart').data)render();});   // #chart (flex:1) now fills the screen
  }
  function toggleFullscreen(){
    const panel=document.querySelector('.chart-panel');if(!panel)return;
    if(document.fullscreenElement){(document.exitFullscreen?document.exitFullscreen():Promise.reject()).catch(()=>fsApply(false));return;}
    if(panel.requestFullscreen)panel.requestFullscreen().catch(()=>fsApply(true));   // fallback to CSS overlay
    else fsApply(!panel.classList.contains('fullscreen'));
  }
  // Live views: only the shared PRICE axis is user-zoomable. Preserve the user's selected
  // [lo, hi] price bounds (including off-center zooms/pans) and rescale depth to that window.
  function liveCenter(ref){const l=priceData&&priceData.latest,useOnc=!NET||NET.key==='mainnet';const m=l&&((useOnc&&Number.isFinite(l.onchain))?l.onchain:Number.isFinite(l.cex)?l.cex:null);return m||ref;}
  function handleLiveZoom(chart,event){
    const pk=viewMode==='htime'?'yaxis':'xaxis';
    if(event[pk+'.autorange'])livePriceRange=null;                          // double-click -> back to auto
    else if(event[pk+'.range[0]']!=null&&event[pk+'.range[1]']!=null){
      const a=Number(event[pk+'.range[0]']),b=Number(event[pk+'.range[1]']);
      if(!Number.isFinite(a)||!Number.isFinite(b)||Math.abs(b-a)<=0)return;
      livePriceRange=[a,b];
    }else if(Array.isArray(event[pk+'.range'])){
      const a=Number(event[pk+'.range'][0]),b=Number(event[pk+'.range'][1]);
      if(!Number.isFinite(a)||!Number.isFinite(b)||Math.abs(b-a)<=0)return;
      livePriceRange=[a,b];
    }else return;
    cancelAnimationFrame(liveZoomRAF);clearTimeout(liveZoomTimer);liveZoomTimer=null;
    const apply=()=>{if(viewMode!=='depth'&&livePair())renderLive({reuseCommon:true});};
    if(Date.now()<wheelActiveUntil)liveZoomTimer=setTimeout(apply,90);
    else liveZoomRAF=requestAnimationFrame(apply);
  }
  function renderCommon(){
    const mode=current(),rows=mode.normalized_orders.filter(r=>$('market').value==='all'||r.quote_token===$('market').value),base=$('depth').value==='base',log=$('volumeScale').value==='log',twaps=renderTwaps(),hasReference=pair().reference_available!==false,ref=hasReference?Number(pair().reference_usdc_equivalent):(twaps.length?Number(twaps[0].normalized_price):1);
    document.querySelector('.market-workspace').classList.toggle('twap-only',Boolean(pair().twap_only&&!rows.length));
    const best=side=>rows.filter(r=>r.side===side&&BigInt(r.allocated_base_atoms)>0n&&Number(r.allocated_quote_atoms)/10**data.metadata[r.quote_token].decimals*Number(mode.quote_usdc_equivalent_rates[r.quote_token])>=1).sort((a,b)=>(Number(a.normalized_price)-Number(b.normalized_price))*(side==='bid'?-1:1))[0]||null;
    const bidOrder=best('bid'),askOrder=best('ask'),bid=bidOrder?Number(bidOrder.normalized_price):null,ask=askOrder?Number(askOrder.normalized_price):null;
    $('bestBid').textContent=bid==null?'—':money(bid);$('bestAsk').textContent=ask==null?'—':money(ask);
    $('bidQuote').textContent=bidOrder?'paid in '+bidOrder.quote_symbol:'';$('askQuote').textContent=askOrder?'paid in '+askOrder.quote_symbol:'';
    $('bestBid').title=bidOrder?'Best allocated bid, actual payment token '+bidOrder.quote_symbol+'; value normalized by CoW reference price.':'No funded bid worth at least $1';
    $('bestAsk').title=askOrder?'Best allocated ask, actual payment token '+askOrder.quote_symbol+'; value normalized by CoW reference price.':'No funded ask worth at least $1';
    const crossed=bid!=null&&ask!=null&&ask<bid;
    const referenceOverlap=crossed&&(bidOrder.quote_token!==askOrder.quote_token||bidOrder.base_token!==askOrder.base_token);
    $('spreadLabel').textContent=referenceOverlap?'Reference overlap':'Bid–ask spread';
    $('spread').textContent=bid!=null&&ask!=null?fmt(Math.abs((ask-bid)/((ask+bid)/2)*100),2)+'%'+(crossed&&!referenceOverlap?' crossed':''):'—';
    $('spreadPercent').textContent=bid!=null&&ask!=null?fmt(Math.abs((ask-bid)/((ask+bid)/2)*10000),1)+' bps':'';
    $('spread').title=referenceOverlap?'Different settlement tokens, normalized using reference values. This overlap is not proof of an executable match; conversion costs and actual liquidity must be checked.':crossed?'Same-token signed limits cross before fees and execution validation.':'';
    const amm=renderAmm();
    const center=bid!=null&&ask!=null?(bid+ask)/2:bid??ask??ref;
    let bounds=null;if($('window').value==='reference')bounds=[center*.9,center*1.1];if($('window').value==='close')bounds=[center*.95,center*1.05];if($('window').value==='quotes'){const prices=[bid,ask,...(amm?[amm.bid,amm.ask]:[]),...twaps.map(row=>Number(row.normalized_price))].filter(v=>v!=null);if(!prices.length)prices.push(ref);const pad=Math.max(center*.01,(Math.max(...prices)-Math.min(...prices))*.12);bounds=[Math.max(Math.min(...prices)-pad,Number.MIN_VALUE),Math.max(...prices)+pad];}
    if(!hasReference&&!twaps.length&&!amm&&bid==null&&ask==null)bounds=null;
    const traces=[],logFloor=base?(hasReference?1/ref:1):1;
    const quoteUSD=(r,nominal=false)=>Number(nominal?r.nominal_quote_atoms:r.allocated_quote_atoms)/10**data.metadata[r.quote_token].decimals*Number(mode.quote_usdc_equivalent_rates[r.quote_token]);
    for(const nominal of [false,true]){if(nominal&&!$('nominal').checked)continue;for(const side of ['bid','ask']){
      const ordered=rows.filter(r=>r.side===side&&BigInt(nominal?r.nominal_base_atoms:r.allocated_base_atoms)>0n&&($('dust').checked||quoteUSD(r,nominal)>=1)).sort((a,b)=>(Number(a.normalized_price)-Number(b.normalized_price))*(side==='bid'?-1:1)||a.uid.localeCompare(b.uid));
      const x=[],y=[],customdata=[];let quantity=0n,usd=0,orderCount=0;
      const point=(price,depth,cow,order)=>{if(depth>=0){const uid=order?order.uid:'';const orderUSD=order?Number(nominal?order.nominal_quote_atoms:order.allocated_quote_atoms)/10**data.metadata[order.quote_token].decimals*Number(mode.quote_usdc_equivalent_rates[order.quote_token]):0;x.push(price);y.push(log?Math.log10(1+depth/logFloor):depth);customdata.push([cow,uid,money(price),base?compact(depth)+' '+symbol():'$'+compact(depth),'$'+compact(orderUSD),order?short(order.owner):'—',cow==='Before this order'?'Depth before fill':'Total depth',depth,escHtml(order?baseSymbol(order):symbol()),orderCount,short(uid),escHtml(order?.quote_symbol||'')]);}};
      for(const row of ordered){const price=Number(row.normalized_price),previous=base?Number(quantity)/10**pair().base_decimals:usd;
        point(price,previous,'Before this order',row);
        orderCount++;
        quantity+=BigInt(nominal?row.nominal_base_atoms:row.allocated_base_atoms);
        const quoteAtoms=nominal?row.nominal_quote_atoms:row.allocated_quote_atoms;
        usd+=Number(quoteAtoms)/10**data.metadata[row.quote_token].decimals*Number(mode.quote_usdc_equivalent_rates[row.quote_token]);
        point(price,base?Number(quantity)/10**pair().base_decimals:usd,row.quote_symbol+' · '+(baseSymbol(row)),row);
      }
      const levels=new Map();for(let i=0;i<x.length;i++)levels.set(x[i],[customdata[i][3],customdata[i][9]]);
      for(let i=0;i<x.length;i++){const level=levels.get(x[i]);customdata[i][12]=level[0];customdata[i][13]=level[1];customdata[i][14]=level[1]+(level[1]===1?' order':' orders');}
      traces.push({type:'scatter',mode:'lines',x,y,customdata,name:(side==='bid'?'Bids':'Asks')+(nominal?' · nominal':''),line:{color:side==='bid'?'#77c9a6':'#dc9a94',width:nominal?1.2:2.3,dash:nominal?'dot':'solid'},opacity:nominal?.35:1,connectgaps:false,fill:nominal?'none':'tozeroy',fillcolor:side==='bid'?'rgba(119,201,166,0.08)':'rgba(220,154,148,0.07)',meta:{compressed:log,unit:logFloor,base,side,nominal},hovertemplate:'<b>'+(side==='bid'?'Buy':'Sell')+' · %{customdata[2]}</b><br>Total %{customdata[12]} · %{customdata[14]}<br><span style="color:#a0a0ab">%{customdata[10]} · %{customdata[8]}/%{customdata[11]}</span><extra></extra>'});
    }}
    const twapLegend=new Set();
    for(const row of twaps){
      const price=Number(row.normalized_price),v=twapVolumes(row,base);if(!Number.isFinite(v.total)||!Number.isFinite(v.slice)||v.total<=0||v.slice<0)continue;
      const raw=[0,Math.min(v.slice,v.total),v.total],color=row.side==='bid'?'#82bceb':'#b7a0e1',funded=row.funding_status==='balance_covers_next_slice';
      const customdata=raw.map((n,i)=>['TWAP',row.id,money(price),base?compact(n)+' '+symbol():'$'+compact(n),'',short(row.owner),i===1?'One swap':'Remaining scheduled',n,row.base_symbol||symbol(),0,short(row.id),row.quote_symbol||'']);
      traces.push({type:'scatter',mode:'lines+markers',x:[price,price,price],y:raw.map(n=>log?Math.log10(1+n/logFloor):n),customdata,name:'TWAP '+(row.side==='bid'?'buys':'sells'),showlegend:!twapLegend.has(row.side),legendgroup:'twap-'+row.side,line:{color,width:2.2,dash:funded?'solid':'dash'},marker:{color,size:[0,17,8],symbol:['circle','line-ew','diamond'],line:{color,width:2}},opacity:funded?.95:.72,meta:{twap:true,scheduleId:row.id,compressed:log,unit:logFloor,base,side:row.side},hoverinfo:'skip'});twapLegend.add(row.side);
    }
    latestRows=rows;
    renderTable();
    const funded=mode.normalized_orders.filter(r=>BigInt(r.allocated_sell_atoms)>0n).length,conditional=mode.normalized_orders.filter(r=>r.funding_status==='conditional').length;
    $('count').textContent=funded+' funded · '+mode.normalized_orders.length+' total';$('status').textContent=(symbol()+' ↔ '+($('market').value==='all'?'all major stables':data.metadata[$('market').value].symbol))+(pair().twap_only?' · TWAP schedules · limit book not indexed':' · '+funded+' allocated · '+conditional+' conditional orders excluded');
    $('fundingSummary').textContent=mode.funding_groups.length+' budgets · '+conditional+' conditional';$('checks').replaceChildren();for(const p of [['Verified limit orders in snapshot',data.verified_limit_orders],['Unbound / other classes excluded',data.classification_excluded],['Selected limit orders',mode.normalized_orders.length],['Fully allocated',mode.counts.fully_allocated||0],['Partially allocated',mode.counts.partially_allocated||0],['No allocation',mode.counts.not_allocated||0],['Conditional funding excluded',conditional],['Mode / scope exclusions',mode.excluded.length]])cells($('checks'),p);
    cells($('checks'),['Approval setup from unallocated orders',mode.approval_setup_from_unallocated_orders],'A verified original permit from an unallocated trade can grant approval for a selected owner/sell-token budget. This is approval setup, not a claim that every supporting order trades.');
    $('rates').replaceChildren();for(const[a,v]of Object.entries(mode.quote_usdc_equivalent_rates))cells($('rates'),[data.metadata[a].symbol,fmt(v,10)]);
    $('scope').textContent='USDC-normalized · '+(log?'zero-based compression':'linear depth')+' · '+($('dust').checked?'dust included':'orders ≥$1 displayed');$('volumeScale').title='Zero-based compression uses log10(1 + depth / unit), with unit $1 or its base-token reference equivalent. Zero remains exactly zero.';$('scope').title=data.scope;
    return {mode,rows,base,log,twaps,hasReference,ref,amm,bid,ask,center,bounds,traces,logFloor};
  }
  function render({preserveViewport=false}={}) {
    liveCommonCache=null;
    if(viewMode!=='depth'&&livePair()){renderLive();return;}
    updateLiveChrome(false);
    const previous=preserveViewport?$('chart').layout:null;
    const viewport=previous?{x:previous.xaxis.range?.slice(),y:previous.yaxis.range?.slice(),tickvals:previous.yaxis.tickvals?.slice(),ticktext:previous.yaxis.ticktext?.slice()}:null;
    const C=renderCommon();
    const {mode,rows,base,log,twaps,hasReference,ref,amm,logFloor,traces}=C;
    let bounds=C.bounds;
    if(viewport?.x)bounds=$('scale').value==='log'?viewport.x.map(v=>10**v):viewport.x;
    const initialRawMax=visibleDepthMax(traces,bounds,logFloor);
    const initialUpper=(log?Math.log10(1+initialRawMax/logFloor):initialRawMax)*1.08;
    const ticks=volumeTicks(initialRawMax,log,logFloor,base);
    const mobile=window.innerWidth<600;
    const showReference=pair().reference_available!==false&&(!bounds||(ref>=bounds[0]&&ref<=bounds[1]));
    const shapes=!showReference?[]:[{type:'line',xref:'x',yref:'paper',x0:ref,x1:ref,y0:0,y1:1,line:{color:'#8d9db8',width:1,dash:'dash'}}];
    if(amm){
      shapes.unshift({name:'amm-fee-band',type:'rect',xref:'x',yref:'paper',x0:amm.bid,x1:amm.ask,y0:0,y1:1,fillcolor:'rgba(213,191,138,0.08)',line:{width:0},layer:'below'});
      for(const [name,price,dash,width] of [['amm-bid',amm.bid,'dot',1],['amm-ask',amm.ask,'dot',1],['amm-mid',amm.mid,'solid',1.5]])shapes.push({name,type:'line',xref:'x',yref:'paper',x0:price,x1:price,y0:0,y1:1,line:{color:'#d5bf8a',width,dash}});
    }
    $('ammHover').hidden=true;
    const plotted=Plotly.react('chart',traces,{paper_bgcolor:'#101012',plot_bgcolor:'#101012',font:{color:'#b7b7c1',family:'Inter,Arial,sans-serif',size:11},height:chartHeight(),margin:{l:mobile?55:70,r:22,t:44,b:55},legend:{orientation:'h',x:0,y:1.13,font:{size:11},tracegroupgap:12},dragmode:'zoom',hovermode:'closest',hoverdistance:-1,spikedistance:-1,hoverlabel:{bgcolor:'#1c1d23',bordercolor:'#474853',font:{color:'#eeeef1',size:11,family:'Inter,Arial,sans-serif'},align:'left',namelength:0},modebar:{color:'#797984',activecolor:'#c4d6fa',bgcolor:'#101013'},shapes,
      annotations:!showReference?[]:[{xref:mobile?'paper':'x',yref:'paper',x:mobile?1:($('scale').value==='log'?Math.log10(ref):ref),y:mobile?.98:1.02,text:'Reference '+money(ref),xanchor:'right',yanchor:'bottom',showarrow:false,font:{color:'#aab8d0',size:10},bgcolor:'#101013',borderpad:3}],
      xaxis:{title:{text:'Price · USDC-equivalent / '+symbol(),font:{size:11},standoff:16},type:$('scale').value,...($('scale').value==='linear'?{minallowed:0}:{}),showgrid:false,zeroline:false,tickformat:ref<0.001?'.3g':ref<1?',.4f':ref<10?',.3f':',.0f',tickprefix:'$',nticks:mobile?3:8,autorange:!bounds,range:bounds?($('scale').value==='log'?bounds.map(Math.log10):bounds):undefined},
      yaxis:{title:{text:base?(twaps.length?'Volume · ':'Depth · ')+symbol():twaps.length?'Volume · USDC-equivalent':'Depth · USDC-equivalent',font:{size:10},standoff:10},type:'linear',fixedrange:true,tickmode:'array',tickvals:ticks.tickvals,ticktext:ticks.ticktext,autorange:false,range:viewport?.y||[0,initialUpper],...(viewport?{tickvals:viewport.tickvals,ticktext:viewport.ticktext}:{}),minallowed:0,showgrid:false,zeroline:false,rangemode:'tozero'}},{responsive:true,displaylogo:false,scrollZoom:true,displayModeBar:'hover',modeBarButtonsToRemove:['autoScale2d','zoomIn2d','zoomOut2d','select2d','lasso2d'],toImageButtonOptions:{format:'svg',filename:'cowpro-pair-limit-depth'}});
    updateVisibleCount(bounds);
    Promise.resolve(plotted).then(()=>bindChartHandlers($('chart')));
  }
  function bindChartHandlers(chart){
    if(!chart.on||chartEventsBound)return;
    bindCompactHover(chart);
    chart.on('plotly_click',event=>{const point=event.points?.[0];if(point?.data?.meta?.settle){const u=point.customdata&&point.customdata[6];if(u)window.open(orderExplorer(u),'_blank','noopener');return;}if(point?.data?.meta?.twap){showTwap(point.data.meta.scheduleId);return;}const uid=point?.customdata?.[1];if(uid)showOrder(uid);});
    // Hover a settlement → highlight it, fade the other fills. (Pause the live re-render meanwhile.)
    chart.on('plotly_hover',event=>{const pt=event.points?.[0];if(!pt||!(pt.data.meta&&pt.data.meta.settle&&!pt.data.meta.deco))return;
      clearTimeout(settleHoverTO);hoverActive=true;const idx=[],mop=[],op=[];
      (chart.data||[]).forEach((t,i)=>{if(!(t.meta&&t.meta.settle))return;idx.push(i);
        if(t.meta.deco){mop.push(0.12);op.push(0.12);}
        else{const a=new Array(t.x.length).fill(0.16);if(i===pt.curveNumber)a[pt.pointNumber]=1;mop.push(a);op.push(1);}});
      if(idx.length)Plotly.restyle(chart,{'marker.opacity':mop,opacity:op},idx);});
    chart.on('plotly_unhover',()=>{if(!hoverActive)return;clearTimeout(settleHoverTO);
      settleHoverTO=setTimeout(()=>{hoverActive=false;if(viewMode!=='depth'&&livePair())renderLive({reuseCommon:true});},90);});   // re-render restores base opacity incl. CEX band
    chart.on('plotly_restyle',ev=>{if(ev&&ev[0]&&'visible' in ev[0]&&!hoverActive&&viewMode!=='depth'&&livePair())requestAnimationFrame(()=>renderLive({reuseCommon:true}));});
    // Double-click and modebar Reset axes always reset cleanly to the computed auto-range (never
    // Plotly's stale pre-priceData initialRange).
    const resetZoom=()=>{
      clearTimeout(liveZoomTimer);liveZoomTimer=null;
      if(viewMode!=='depth'&&livePair()){livePriceRange=null;renderLive({reuseCommon:true});}
      else{userViewport=null;render();}
    };
    chart.on('plotly_doubleclick',()=>{resetZoom();return false;});
    chart.addEventListener?.('click',e=>{if(e.target?.closest?.('.modebar-btn[data-val="reset"]')){e.preventDefault();e.stopImmediatePropagation();resetZoom();}},true);
    chart.addEventListener?.('wheel',()=>{wheelActiveUntil=Date.now()+450;},{passive:true});
    chart.addEventListener?.('pointerdown',()=>{chartDragging=true;});
    if(typeof window!=='undefined'&&window.addEventListener){
      window.addEventListener('pointerup',()=>{chartDragging=false;});
      window.addEventListener('pointercancel',()=>{chartDragging=false;});
    }
    const applyDepthXRange=range=>{
      if(!Array.isArray(range)||range.length!==2)return;
      let r=range.map(Number);
      if(!Number.isFinite(r[0])||!Number.isFinite(r[1]))return;
      if($('scale').value==='log')r=r.map(v=>10**v);
      else if(r[0]<0)r=[0,Math.max(r[1],0.0001)];
      updateVisibleCount(r);
      if(!applyingSnapshot&&viewMode==='depth')userViewport={range:r.slice(),scale:$('scale').value};
      const volumeMeta=chart.data?.[0]?.meta||{compressed:false,unit:1,base:false};
      const max=visibleDepthMax(chart.data||[],r,volumeMeta.unit);
      let upper=(volumeMeta.compressed?Math.log10(1+max/volumeMeta.unit):max)*1.08;
      if(!Number.isFinite(upper)||upper<=0)upper=1;
      const rawMax=volumeMeta.compressed?(10**Math.min(upper,100)-1)*volumeMeta.unit:upper;
      const ticks=volumeTicks(rawMax,volumeMeta.compressed,volumeMeta.unit,volumeMeta.base);
      const patch={'yaxis.range':[0,upper],'yaxis.autorange':false,'yaxis.tickvals':ticks.tickvals,'yaxis.ticktext':ticks.ticktext};
      if($('scale').value==='linear'&&Number(range[0])<0)patch['xaxis.range']=r;
      yClamp=true;
      Promise.resolve(Plotly.relayout(chart,patch)).finally(()=>{
        yClamp=false;
        if(pendingDepthRange){const next=pendingDepthRange;pendingDepthRange=null;applyDepthXRange(next);}
      });
    };
    chart.on('plotly_relayout',event=>{
      if(viewMode!=='depth'){handleLiveZoom(chart,event);return;}
      const xChange=Object.keys(event).some(k=>k.startsWith('xaxis.range')||k==='xaxis.autorange');
      if(!xChange)return;
      if(event['xaxis.autorange']){resetZoom();return;}
      const axis=chart._fullLayout?.xaxis||chart.layout?.xaxis;
      const range=event['xaxis.range']||((event['xaxis.range[0]']!=null&&event['xaxis.range[1]']!=null)?[event['xaxis.range[0]'],event['xaxis.range[1]']]:axis?.range);
      if(yClamp){pendingDepthRange=range;return;}
      applyDepthXRange(range);
    });
    chartEventsBound=true;
  }
  function bindCompactHover(chart){
    let pending,down;
    const hide=()=>{$('ammHover').hidden=true;cancelAnimationFrame(pending);chart._depthHover=null;chart._twapHover=null;Plotly.Fx.unhover(chart);markBookOrder(null);};
    chart.addEventListener('pointerdown',e=>{down={x:e.clientX,y:e.clientY};});
    chart.addEventListener('click',e=>{if(viewMode!=='depth')return;if(down&&Math.hypot(e.clientX-down.x,e.clientY-down.y)<4){const row=twapHit(chart,e);if(row)showTwap(row.id);else if(chart._depthHover)showOrder(chart._depthHover);}down=null;});
    chart.addEventListener('pointerleave',hide);
    chart.addEventListener('pointermove',event=>{
      if(viewMode!=='depth')return;   // live views use native Plotly hover (depth + settlement tooltips)
      const layout=chart._fullLayout;if(!layout)return;
      const rect=chart.getBoundingClientRect(),axis=layout.xaxis,vertical=layout.yaxis;
      const x=event.clientX-rect.left-axis._offset,y=event.clientY-rect.top-vertical._offset;
      if(event.buttons||x<0||x>axis._length||y<0||y>vertical._length){hide();return;}
      const twap=twapHit(chart,event);if(twap){cancelAnimationFrame(pending);chart._depthHover=null;chart._twapHover=twap.id;markBookOrder(null);Plotly.Fx.unhover(chart);showTwapHover(twap,event);return;}chart._twapHover=null;$('ammHover').classList.remove('twap-hover');
      const marker=$('amm').checked?ammMarker():null;
      if(marker&&[marker.bid,marker.mid,marker.ask].some(price=>Math.abs(axis.d2p(price)-x)<=7)){
        cancelAnimationFrame(pending);chart._depthHover=null;markBookOrder(null);Plotly.Fx.unhover(chart);
        const description=ammDescription(marker),liquidity=Number(marker.liquidity_usd),hover=$('ammHover');
        hover.textContent=marker.venue+' · '+description.pair+'\nMid '+money(marker.mid)+' · '+description.feeLabel+'\nAMM bid '+money(marker.bid)+' · ask '+money(marker.ask)+(Number.isFinite(liquidity)&&liquidity>0?'\nPool liquidity $'+compact(liquidity):'')+(Number(marker.volume_24h_usd)>0?'\nSurveyed 24h volume $'+compact(Number(marker.volume_24h_usd)):'')+'\n'+short(marker.pool)+' · block '+Number(marker.block).toLocaleString()+'\n'+(marker.selection_caveat||'Activity-ranked verified pool')+'\n'+(description.curve?'≈$1 quotes incl. pool fees; geometric mid; no gas':'Spot, no gas or size impact');
        hover.hidden=false;hover.style.left=Math.max(8,Math.min(event.clientX+14,window.innerWidth-hover.offsetWidth-8))+'px';hover.style.top=Math.max(8,Math.min(event.clientY+14,window.innerHeight-hover.offsetHeight-8))+'px';return;
      }
      $('ammHover').hidden=true;
      let nearest=null;
      for(let curveNumber=0;curveNumber<chart.data.length;curveNumber++){
        const trace=chart.data[curveNumber];if(trace.visible==='legendonly'||trace.visible===false||trace.meta?.nominal||trace.meta?.twap||!trace.customdata)continue;
        for(let pointNumber=0;pointNumber<trace.x.length;pointNumber++){
          const distance=Math.abs(axis.d2p(trace.x[pointNumber])-x);
          if(!nearest||distance<nearest.distance)nearest={curveNumber,pointNumber,distance};
        }
      }
      cancelAnimationFrame(pending);
      if(nearest){chart._depthHover=chart.data[nearest.curveNumber].customdata[nearest.pointNumber][1];markBookOrder(chart._depthHover,true);pending=requestAnimationFrame(()=>Plotly.Fx.hover(chart,[{curveNumber:nearest.curveNumber,pointNumber:nearest.pointNumber}]));}else hide();
    },{passive:true});
  }
  function updateVisibleCount(bounds){const mode=current();const funded=mode.normalized_orders.filter(r=>BigInt(r.allocated_sell_atoms)>0n);const selected=funded.filter(r=>($('market').value==='all'||r.quote_token===$('market').value)&&($('dust').checked||Number(r.allocated_quote_atoms)/10**data.metadata[r.quote_token].decimals*Number(mode.quote_usdc_equivalent_rates[r.quote_token])>=1));const visible=selected.filter(r=>!bounds||(Number(r.normalized_price)>=Number(bounds[0])&&Number(r.normalized_price)<=Number(bounds[1])));const isLive=viewMode!=='depth'&&livePair();$('visibleCount').textContent=pair().twap_only?twapRows().length+' scheduled TWAP'+(twapRows().length===1?'':'s')+' · limit book not indexed':(isLive?(visible.length+' in view · '+funded.length+' funded · '+mode.normalized_orders.length+' total'):(visible.length+' displayed orders in view · '+funded.length+' funded in book · '+mode.normalized_orders.length+' total'));}
  function orderLink(uid){const a=document.createElement('a');a.href=orderExplorer(uid);a.textContent='Explorer ↗';a.title='View order on CoW Explorer';a.target='_blank';a.rel='noopener noreferrer';a.addEventListener('click',e=>e.stopPropagation());return a;}
  function highlightOrder(uid){
    markBookOrder(uid);
    const chart=$('chart');if(!chart.layout||!chart._fullLayout)return;
    const shapes=(chart.layout.shapes||[]).filter(s=>!s.name?.startsWith('order-highlight'));
    const annotations=(chart.layout.annotations||[]).filter(a=>a.name!=='order-highlight');
    if(uid){const row=current().normalized_orders.find(r=>r.uid===uid);if(!row)return;
      const price=Number(row.normalized_price),horizontal=viewMode==='htime',vtime=viewMode==='vtime';
      const axis=horizontal?chart._fullLayout.yaxis:chart._fullLayout.xaxis;if(!axis)return;
      const px=axis.d2p(price);
      const trace=chart.data.find(t=>!t.meta?.nominal&&!t.meta?.settle&&t.customdata?.some(d=>d[1]===uid));
      const indices=trace?trace.customdata.map((d,i)=>d[1]===uid?i:-1).filter(i=>i>=0):[];
      const color=row.side==='bid'?'#a5f5ce':'#ffd2b5';
      if(px>=0&&px<=axis._length){
        if(horizontal){
          shapes.push({name:'order-highlight-guide',type:'line',xref:'paper',yref:'y',x0:0,x1:1,y0:price,y1:price,line:{color,width:1,dash:'dot'}});
          if(indices.length){const first=indices[0],last=indices.at(-1);shapes.push({name:'order-highlight-segment',type:'line',xref:'x2',yref:'y',x0:trace.x[first],x1:trace.x[last],y0:price,y1:price,line:{color,width:6}});shapes.push({name:'order-highlight-point',type:'circle',xref:'x2',yref:'y',xsizemode:'pixel',ysizemode:'pixel',xanchor:trace.x[last],yanchor:price,x0:-5,x1:5,y0:-5,y1:5,fillcolor:color,line:{color:'#101013',width:1}});}
        }else{
          const dref=vtime?'y2':'y';
          shapes.push({name:'order-highlight-guide',type:'line',xref:'x',yref:'paper',x0:price,x1:price,y0:0,y1:1,line:{color,width:1,dash:'dot'}});
          if(indices.length){const first=indices[0],last=indices.at(-1);shapes.push({name:'order-highlight-segment',type:'line',xref:'x',yref:dref,x0:price,x1:price,y0:trace.y[first],y1:trace.y[last],line:{color,width:6}});shapes.push({name:'order-highlight-point',type:'circle',xref:'x',yref:dref,xsizemode:'pixel',ysizemode:'pixel',xanchor:price,yanchor:trace.y[last],x0:-5,x1:5,y0:-5,y1:5,fillcolor:color,line:{color:'#101013',width:1}});}
        }
      }else if(!horizontal){annotations.push({name:'order-highlight',xref:'paper',yref:'paper',x:px<0?0:1,y:.95,text:(px<0?'← ':'')+money(price)+(px>=axis._length?' →':''),xanchor:px<0?'left':'right',showarrow:false,bgcolor:'#23232c',font:{color,size:12}});}
    }
    Plotly.relayout(chart,{shapes,annotations});
  }
  function chartHeight(){return Math.max(260,$('chart').clientHeight||490);}
  function markBookOrder(uid,reveal=false){
    if(activeBookUid!==uid){for(const row of document.querySelectorAll('.book-row.is-highlighted'))row.classList.remove('is-highlighted');activeBookUid=uid;}
    if(!uid)return;const row=document.querySelector('.book-row[data-order="'+escSel(uid)+'"]');if(!row)return;row.classList.add('is-highlighted');
    if(reveal){const pane=row.closest('.book-scroll'),r=row.getBoundingClientRect(),box=pane.getBoundingClientRect();if(r.top<box.top)pane.scrollTop-=box.top-r.top;else if(r.bottom>box.bottom)pane.scrollTop+=r.bottom-box.bottom;}
  }
  function renderTable(){
    const mode=current(),base=$('depth').value==='base';
    const bookRows=latestRows.filter(r=>($('showUnfunded').checked&&BigInt(r.allocated_sell_atoms)===0n)||$('dust').checked||Number(r.allocated_quote_atoms)/10**data.metadata[r.quote_token].decimals*Number(mode.quote_usdc_equivalent_rates[r.quote_token])>=1);
    const model=CowProBook.buildBook(bookRows,{includeUnfunded:$('showUnfunded').checked,search:$('orderSearch').value,baseDecimals:pair().base_decimals,depthUnit:base?'base':'usd',metadata:data.metadata,quoteRates:mode.quote_usdc_equivalent_rates});
    const key=pair().id+'|'+$('market').value+'|'+$('depth').value+'|'+$('showUnfunded').checked+'|'+$('orderSearch').value+'|'+$('dust').checked;
    if(key!==bookView)bookResetPending=true;const frame=++bookFrame;
    const askBottom=$('asksScroll').scrollHeight-$('asksScroll').scrollTop-$('asksScroll').clientHeight,bidTop=$('bidsScroll').scrollTop;bookView=key;
    const nearDepth=Math.max(1,...model.asks.slice(-8).map(r=>r.total),...model.bids.slice(0,8).map(r=>r.total));
    const quantity=value=>base?fmt(value,Math.abs(value)<1?6:3):(value>=1000?'$'+compact(value):money(value));
    $('bookSizeLabel').textContent='Size · '+(base?symbol():'$');$('bookTotalLabel').textContent='Total · '+(base?symbol():'$');
    $('bookSizeLabel').title='Allocated order size';$('bookTotalLabel').title='Cumulative funded depth from best price; unchanged by search';
    for(const[side,values,target]of [['ask',model.asks,'askRows'],['bid',model.bids,'bidRows']]){
      $(target).replaceChildren();
      if(!values.length){const tr=cells($(target),[$('orderSearch').value?'No matching '+(side==='ask'?'asks':'bids'):'No '+(side==='ask'?'sell':'buy')+' orders']);tr.children[0].colSpan=3;tr.children[0].className='book-empty';continue;}
      for(const entry of values){const r=entry.order,tr=document.createElement('tr');tr.dataset.order=r.uid;tr.className='book-row '+(BigInt(r.allocated_sell_atoms)>0n?'':'unfunded');tr.style.setProperty('--depth-percent',Math.min(100,entry.total/nearDepth*100)+'%');tr.tabIndex=0;tr.setAttribute('aria-label',(side==='ask'?'Sell':'Buy')+' '+baseSymbol(r)+' at '+money(entry.price));
        const price=document.createElement('td');price.className='book-price';const line=document.createElement('span');line.textContent=money(entry.price);const explorer=orderLink(r.uid);explorer.textContent='↗';line.append(explorer);price.append(line);
        const meta=document.createElement('span');meta.className='book-meta';meta.textContent=baseSymbol(r)+'/'+r.quote_symbol+' · '+short(r.owner)+(BigInt(r.allocated_sell_atoms)===0n?' · '+(r.funding_status==='conditional'?'conditional':'unfunded'):r.funding_status==='partially_allocated'?' · partial':'');price.append(meta);tr.append(price);
        for(const[value,cls]of [[entry.size,'book-size'],[entry.total,'book-total']]){const cell=document.createElement('td');cell.className=cls;cell.textContent=quantity(value);cell.title=fmt(value,12)+' '+(base?symbol():'USDC-equivalent');tr.append(cell);}
        tr.addEventListener('mouseenter',()=>highlightOrder(r.uid));tr.addEventListener('mouseleave',()=>highlightOrder(null));tr.addEventListener('focus',()=>highlightOrder(r.uid));tr.addEventListener('blur',()=>highlightOrder(null));tr.addEventListener('click',()=>showOrder(r.uid));tr.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target===tr)showOrder(r.uid);});$(target).append(tr);
      }
    }
    $('bookMid').textContent=model.mid==null?'—':money(model.mid);$('bookMidLabel').textContent=model.midSource==='both'?'Midpoint':model.midSource==='bid'?'Best bid':model.midSource==='ask'?'Best ask':'No quotes';
    $('bookMid').title='Midpoint of funded reference-normalized bid and ask orders worth at least $1';
    $('bookSpread').textContent=model.bestBid!=null&&model.bestAsk!=null?fmt(Math.abs(model.bestAsk-model.bestBid)/model.mid*10000,1)+' bps'+(model.referenceOverlap?' · ref. overlap':model.bestBid>model.bestAsk?' · crossed':''):'—';
    $('bookReference').textContent=pair().reference_available===false?'Reference unavailable':'Ref '+money(pair().reference_usdc_equivalent);
    $('tableCount').textContent=' · '+(model.asks.length+model.bids.length)+($('orderSearch').value?' matching':' shown');
    if(bookResetPending){$('asksScroll').scrollTop=$('asksScroll').scrollHeight;$('bidsScroll').scrollTop=0;}
    requestAnimationFrame(()=>{if(frame!==bookFrame)return;$('asksScroll').scrollTop=bookResetPending?$('asksScroll').scrollHeight:Math.max(0,$('asksScroll').scrollHeight-$('asksScroll').clientHeight-askBottom);$('bidsScroll').scrollTop=bookResetPending?0:bidTop;bookResetPending=false;if(activeBookUid)markBookOrder(activeBookUid);});
  }
  function showOrder(uid){if(transitioning)return;selectedTwap=null;$('takeOrder').hidden=isSolana();$('detailTitle').textContent='Selected order';const r=current().normalized_orders.find(r=>r.uid===uid);if(!r)return;selectedUid=uid;$('orderDetail').hidden=false;$('detailContent').replaceChildren();for(const[label,value]of [['Side',(r.side==='ask'?'Sell ':'Buy ')+baseSymbol(r)],['Limit price',money(r.normalized_price)+' / '+symbol()],['Funded size',fmt(Number(r.allocated_base_atoms)/10**pair().base_decimals,7)+' '+symbol()],...(r.allocated_actual_base_atoms!=null?[['Original asset',baseSymbol(r)],['Original order size',fmt(Number(r.nominal_actual_base_atoms)/10**data.metadata[r.base_token].decimals,9)+' '+baseSymbol(r)],['Original funded size',fmt(Number(r.allocated_actual_base_atoms)/10**data.metadata[r.base_token].decimals,9)+' '+baseSymbol(r)],...(pair().conversions?[['Conversion',fmt(r.base_conversion,10)+' ETH / '+baseSymbol(r)]]:[])]:[]),['Quote',r.quote_symbol],['Funding',r.funding_status.replaceAll('_',' ')]]){const div=document.createElement('div');div.className='detail-field';const l=document.createElement('span');l.className='detail-label';l.textContent=label;div.append(l,document.createTextNode(value));$('detailContent').append(div);}const owner=document.createElement('div');owner.className='detail-field';const l=document.createElement('span');l.className='detail-label';l.textContent='Seller / order owner';const a=document.createElement('a');a.href=tokenExplorer(r.owner);a.target='_blank';a.rel='noopener noreferrer';a.textContent=realAddr(r.owner);owner.append(l,a);$('detailContent').append(owner);const id=document.createElement('div');id.className='detail-id';id.textContent='Order '+r.uid;id.append(document.createTextNode(' · '),orderLink(r.uid));$('detailContent').append(id);if(!isSolana())CowProTakeUI.selectOrder(r,data.metadata);}
  function download(name,type,text){const u=URL.createObjectURL(new Blob([text],{type})),a=document.createElement('a');a.href=u;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(u),1000);}
  function applySnapshot(next){
    const token=$('pair').value,quote=$('market').value,viewport=userViewport;
    applyingSnapshot=true;data=next;$('pair').replaceChildren();
    for(const p of data.pairs){const option=document.createElement('option');option.value=p.id;option.textContent=p.label;$('pair').append(option);}
    if(data.pairs.some(p=>p.id===token))$('pair').value=token;
    renderConversions();markets();if([...$('market').options].some(o=>o.value===quote))$('market').value=quote;else if(pair().default_quote)$('market').value=pair().default_quote;
    $('timestamp').textContent=new Date(data.as_of_timestamp*1000).toISOString().slice(0,19).replace('T',' ')+' UTC';$('auction').textContent=data.auction_id.toLocaleString();
    $('reference').textContent=pair().reference_available===false?'—':money(pair().reference_usdc_equivalent);
    $('reference').title=pair().reference_available===false?'Reference unavailable in latest auction':pair().reference_usdc_equivalent+' USDC-equivalent per '+pair().base_symbol;
    $('depth').querySelector('[value=base]').textContent=pair().base_symbol;
    renderTokenPicker();updateViewToggle();render();if(selectedTwap){if(twapRows().some(row=>row.id===selectedTwap))showTwap(selectedTwap);else{selectedTwap=null;$('orderDetail').hidden=true;}}if(selectedUid){if(current().normalized_orders.some(r=>r.uid===selectedUid))showOrder(selectedUid);else{CowProTakeUI.clearOrder();$('orderDetail').hidden=true;selectedUid=null;}}window.cowproPairBook=data;window.cowproEthBook=data;
    requestAnimationFrame(()=>{const done=()=>{applyingSnapshot=false;};if(viewMode==='depth'&&viewport&&viewport.scale===$('scale').value){userViewport=viewport;Promise.resolve(Plotly.relayout('chart',{'xaxis.range':viewport.scale==='log'?viewport.range.map(Math.log10):viewport.range,'xaxis.autorange':false})).finally(done);}else done();});
  }
  async function pollSnapshot(){
    if(polling||transitioning)return;polling=true;
    const epoch=networkEpoch,net=NET,signal=networkController.signal;
    try{
      const response=await fetch(api('status.json',net),{cache:'no-store',signal});if(!response.ok)throw Error('status');const state=await response.json();if(epoch!==networkEpoch)return;
      const age=state.last_success==null?Infinity:Date.now()/1000-state.last_success;
      const stale=state.stale||age>state.refresh_seconds*2;
      $('freshness').textContent=state.refreshing?'Updating…':stale?'Update delayed':'Auto · 5 min';$('bookLiveStatus').textContent=state.refreshing?'Updating':stale?'Delayed':'Live';$('bookLiveStatus').parentElement.classList.toggle('warning',Boolean(stale));
      $('freshness').title=state.last_success?'Last successful refresh '+new Date(state.last_success*1000).toISOString().replace('T',' ').slice(0,19)+' UTC'+(state.last_error?' · last refresh failed':''):'Waiting for a complete snapshot';
      $('freshness').classList.toggle('warning',Boolean(stale));
      if(lastSnapshotId===null&&state.snapshot_id&&data&&data.generated_at!=null&&((state.generated_at!=null&&state.generated_at===data.generated_at)||(state.last_success!=null&&Math.abs(state.last_success-data.generated_at)<5))){lastSnapshotId=state.snapshot_id;}
      if(state.snapshot_id&&state.snapshot_id!==lastSnapshotId){const r=await fetch(api('orderbook.json',net)+'?v='+encodeURIComponent(state.snapshot_id),{cache:'no-store',signal});if(!r.ok)throw Error('snapshot');const next=await r.json();if(epoch!==networkEpoch)return;applySnapshot(next);lastSnapshotId=state.snapshot_id;}
    }catch{ if(epoch!==networkEpoch)return;$('bookLiveStatus').textContent='Cached';$('bookLiveStatus').parentElement.classList.add('warning');$('freshness').textContent='Connection delayed';$('freshness').classList.add('warning');}
    finally{polling=false;}
  }
  async function requestFreshSnapshot(net=NET,signal){
    try{
      const response=await fetch(api('refresh',net),{method:'POST',cache:'no-store',signal});
      if(signal?.aborted)return;if(response.ok){$('freshness').textContent='Refresh requested';$('freshness').title='Reload requested a shared server refresh. Cached data stays visible until the next complete snapshot.';}
      else if(response.status!==429)throw Error('refresh');
    }catch{if(signal?.aborted)return;$('freshness').title='Automatic refresh is still enabled; reload refresh request could not be sent.';}
  }
  async function initialSnapshot(net,signal){
    for(;;){
      try{const response=await fetch(api('orderbook.json',net),{cache:'no-store',signal});if(response.ok)return await response.json();}
      catch{if(signal.aborted)throw signal.reason;}
      if(signal.aborted)throw signal.reason;
      $('status').textContent='Waiting for the first complete snapshot…';
      await new Promise((resolve,reject)=>{const done=()=>{signal.removeEventListener('abort',cancel);resolve();},timer=setTimeout(done,5000);const cancel=()=>{clearTimeout(timer);reject(signal.reason);};signal.addEventListener('abort',cancel,{once:true});});
    }
  }
  async function loadNetwork(reset,net=NET){
    const epoch=++networkEpoch;networkController?.abort();networkController=new AbortController();
    const signal=networkController.signal;transitioning=true;
    if(reset)resetSelection();
    $('orderDetail').inert=true;
    requestFreshSnapshot(net,signal);
    let next;
    try{next=await initialSnapshot(net,signal);}catch{if(epoch===networkEpoch){transitioning=false;$('orderDetail').inert=false;$('network').value=NET.key;}return;}
    if(epoch!==networkEpoch)return;
    NET=net;window.CowProNet=net;data=next;lastSnapshotId=null;updateNetworkButton();
    transitioning=false;$('orderDetail').inert=false;
    $('timestamp').textContent=new Date(data.as_of_timestamp*1000).toISOString().slice(0,19).replace('T',' ')+' UTC';$('auction').textContent=data.auction_id.toLocaleString();
    $('pair').replaceChildren();for(const p of data.pairs){const o=document.createElement('option');o.value=p.id;o.textContent=p.label||p.base_symbol;$('pair').append(o);}
    const params=new URLSearchParams(location.search);
    const requested=reset?null:(params.get('token')||(params.get('pair')||'').split('-')[0]);
    if(requested&&data.pairs.some(p=>p.id===requested))$('pair').value=requested;
    const requestedView=reset?null:params.get('view');
    const requestedHistory=reset?null:params.get('history');
    if(requestedHistory&&['5m','1h','24h','7d','30d'].includes(requestedHistory)){priceRange=requestedHistory;if($('priceRange'))$('priceRange').value=requestedHistory;}
    if(requestedView&&['depth','htime','vtime'].includes(requestedView)){viewMode=requestedView;if($('viewMode'))$('viewMode').value=requestedView;}
    selectPair({skipRender:true});
    const requestedQuote=reset?null:params.get('quote');
    if(requestedQuote){const q=Object.keys(pair().quote_modes).find(a=>data.metadata[a].symbol.toLowerCase()===requestedQuote.toLowerCase());if(q)$('market').value=q;}
    if($('netLabel'))$('netLabel').textContent=NET?(NET.chain_id?NET.label+' · chain '+NET.chain_id:NET.label+(isSolana()?' · non-EVM':'')):'Ethereum · Mainnet';
    window.cowproEthBook=data;window.cowproPairBook=data;render();updateURL();
  }
  async function start(){
    let manifest=[];try{const m=await fetch('networks.json',{cache:'no-store'});if(m.ok)manifest=await m.json();}catch{}
    if(!Array.isArray(manifest)||!manifest.length)manifest=[FALLBACK_NET];
    networkManifest=manifest;
    const wanted=new URLSearchParams(location.search).get('chain');
    NET=manifest.find(n=>n.key===wanted)||manifest[0];
    const sel=$('network');sel.replaceChildren();for(const n of manifest){const o=document.createElement('option');o.value=n.key;o.textContent=n.label;sel.append(o);}
    sel.value=NET.key;if(manifest.length>1)sel.closest('.network-filter').classList.remove('hidden');
    sel.addEventListener('change',()=>loadNetwork(true,manifest.find(n=>n.key===sel.value)||manifest[0]));
    bindNetworkPicker();updateNetworkButton();if(manifest.length>1)loadNetworkSummaries();
    document.querySelector('main').addEventListener('click',event=>{if(transitioning&&event.target!==sel){event.preventDefault();event.stopImmediatePropagation();}},true);
    $('pair').title='Funded order count and buy/sell volume (USDC-equivalent) for each asset’s default quote view. Buy/Sell include remaining scheduled TWAP flow on their side; the TWAPs column is the separate schedule count.';
    $('pair').addEventListener('change',selectPair);bindTokenPicker();
    if($('viewMode'))$('viewMode').addEventListener('change',()=>{viewMode=$('viewMode').value;livePriceRange=null;const isLive=viewMode!=='depth'&&livePair();if($('priceRangeFilter'))$('priceRangeFilter').hidden=!isLive;updateLiveChrome(isLive);if(!isLive)stopPricePoll();else startPricePoll();render();updateURL();});
    if($('fillsBtn'))$('fillsBtn').addEventListener('click',e=>{e.stopPropagation();const p=$('fillsPopover');if(p&&!p.hidden)hideFillsPopover();else openFillsPopover();});
    if($('bandBtn'))$('bandBtn').addEventListener('click',e=>{e.stopPropagation();if(bandPanel&&!bandPanel.hidden&&bandPinned)hideBandPanel();else openBandPanelAt($('bandBtn'),true);});
    document.addEventListener('pointerdown',e=>{if(bandPanel&&!bandPanel.hidden&&!bandPanel.contains(e.target)&&e.target!==$('bandBtn')&&!$('bandBtn')?.contains(e.target))hideBandPanel();const fp=$('fillsPopover');if(fp&&!fp.hidden&&!fp.contains(e.target)&&e.target!==$('fillsBtn')&&!$('fillsBtn')?.contains(e.target))hideFillsPopover();});
    if($('fillColor'))$('fillColor').addEventListener('change',()=>{fillColor=$('fillColor').value;if(viewMode!=='depth'&&livePair())renderLive({reuseCommon:true});});
    if($('fillTop')){let fillRAF;$('fillTop').addEventListener('input',()=>{fillTop=+$('fillTop').value;if($('fillTopVal'))$('fillTopVal').textContent=fillTop;cancelAnimationFrame(fillRAF);fillRAF=requestAnimationFrame(()=>{if(viewMode!=='depth'&&livePair())renderLive({reuseCommon:true});});});}
    if($('priceRange'))$('priceRange').addEventListener('change',async()=>{priceRange=$('priceRange').value;livePriceRange=null;const tid=livePairId();if(viewMode!=='depth'&&tid){const epoch=priceEpoch,netKey=NET&&NET.key,fid=liveFeedId(tid);if(['24h','7d','30d'].includes(priceRange)&&(!histData||Date.now()-histAt>60000)){try{const r=await fetch('price/'+fid+'-hist.json',{cache:'no-store'});if(r.ok&&epoch===priceEpoch&&netKey===(NET&&NET.key)&&tid===livePairId()){histData=await r.json();histAt=Date.now();}}catch{}}if(epoch===priceEpoch&&netKey===(NET&&NET.key)&&tid===livePairId()){renderLive({reuseCommon:true});pollPrice();}}updateURL();});
    if($('fullscreen'))$('fullscreen').addEventListener('click',toggleFullscreen);
    document.addEventListener('fullscreenchange',()=>fsApply(document.fullscreenElement===document.querySelector('.chart-panel')));
    document.addEventListener('keydown',e=>{if(e.key==='Escape'){const fp=$('fillsPopover');if(bandPanel&&!bandPanel.hidden)hideBandPanel();else if(fp&&!fp.hidden)hideFillsPopover();else if(!document.fullscreenElement&&document.querySelector('.chart-panel.fullscreen'))fsApply(false);}});
    let fsRT;window.addEventListener('resize',()=>{if(document.querySelector('.chart-panel.fullscreen')){clearTimeout(fsRT);fsRT=setTimeout(()=>{if($('chart').data)render();},130);}});
    $('market').addEventListener('change',()=>{livePriceRange=null;resetSelection();render();updateURL();});
    $('showUnfunded').addEventListener('change',()=>{bookView=null;highlightOrder(null);renderTable();});
    $('orderSearch').addEventListener('input',()=>{bookView=null;renderTable();});
    $('twapSelect').addEventListener('change',()=>{if($('twapSelect').value)showTwap($('twapSelect').value);});
    $('closeDetail').addEventListener('click',()=>{selectedTwap=null;$('twapSelect').value='';CowProTakeUI.clearOrder();$('orderDetail').hidden=true;selectedUid=null;});
    for(const id of ['depth','volumeScale','scale','window','nominal','dust','amm','twaps'])$(id).addEventListener('change',()=>{if(id==='window'||id==='scale')userViewport=null;if(id==='window'||id==='depth'||id==='volumeScale')livePriceRange=null;render({preserveViewport:id==='amm'});});
    document.addEventListener('visibilitychange',()=>{if(!document.hidden&&viewMode!=='depth'&&livePair())pollPrice();});
    $('json').addEventListener('click',()=>download('cowpro-pair-limit-funding.json','application/json',JSON.stringify(data,null,2)));$('svg').addEventListener('click',()=>Plotly.downloadImage('chart',{format:'svg',filename:'cowpro-pair-limit-depth'}));$('csv').addEventListener('click',()=>{const fields=['uid','owner','side','base_token','quote_symbol','kind','normalized_price','remaining_sell_atoms','remaining_buy_atoms','allocated_sell_atoms','allocated_base_atoms','allocated_quote_atoms','nominal_actual_base_atoms','allocated_actual_base_atoms','base_conversion','funding_status'];const cell=v=>{let s=String(v??'');if(/^[=+\-@\t\r]/.test(s))s="'"+s;return '"'+s.replaceAll('"','""')+'"';};download('cowpro-pair-limit-orders.csv','text/csv',[fields,...latestRows.map(r=>fields.map(k=>r[k]))].map(r=>r.map(cell).join(',')).join('\r\n'));});let resizeTimer;window.addEventListener('resize',()=>{clearTimeout(resizeTimer);resizeTimer=setTimeout(()=>{if($('chart').data){if(viewMode!=='depth'&&livePair()){renderLive({reuseCommon:true});return;}const mobile=window.innerWidth<600,ref=Number(pair().reference_usdc_equivalent),annotations=($('chart').layout.annotations||[]).map(a=>a.text?.startsWith('Reference ')?{...a,xref:mobile?'paper':'x',x:mobile?1:($('scale').value==='log'?Math.log10(ref):ref),y:mobile?.98:1.02}:a);Plotly.relayout('chart',{'xaxis.nticks':mobile?3:8,height:chartHeight(),'margin.l':mobile?55:70,annotations});}},150);});
    fetch('price/tokens.json',{cache:'no-store'}).then(r=>r.ok?r.json():null).then(d=>{if(d&&d.networks&&typeof d.networks==='object'){liveByNet=d.networks;if(data){renderTokenPicker();updateViewToggle();}}else if(d&&Array.isArray(d.tokens)&&d.tokens.length){liveByNet={...liveByNet,mainnet:Object.fromEntries(d.tokens.map(t=>[t,t]))};if(data){renderTokenPicker();updateViewToggle();}}}).catch(()=>{});
    await loadNetwork(false);await pollSnapshot();setInterval(pollSnapshot,5000);setInterval(updateTwapTimes,30000);
  }

  start().catch(()=>{$('status').textContent='Limit-order snapshot could not load. Reload this page.';$('status').classList.add('warning');});
})();
