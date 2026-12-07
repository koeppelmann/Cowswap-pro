"""Build a fresh public depth book from one captured auction and canonical state."""
import hashlib,json,re,sys,time,urllib.request
from fractions import Fraction
from pathlib import Path
from allocator import build_depth,text,ETH,WETH,USDC,STABLES
from source import collect
from funding import read_funding
from amm import collect_markers
from twap import collect_twap_schedules
from twap_normalize import attach_schedules
import networks
BASE=Path(__file__).parent/'config'/'mainnet'/'book.json'

def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()

# Explicit set of 1:1 USD-pegged stablecoin symbols so dynamic networks fold extra pegged
# stables into quotes without swallowing yield-bearing USD vaults (stUSDS, sUSDS, sUSDe,
# scrvUSD, syrupUSDC, USDY, wUSDM, sfrxUSD, apxUSD, apyUSD) or non-stable tokens with
# "USD" in their ticker.
STABLE_SYMBOLS={
    'USDC','USDC.E','USDBC','USDC.B','USDT','USDT0','USD₮0','USDT.E',
    'DAI','DAI.E','WXDAI','XDAI','USDS','USDE','PYUSD','CRVUSD','FRXUSD',
    'GHO','FRAX','LUSD','MIM','DOLA','TUSD','GUSD','BUSD','RLUSD','USDG',
    'USDP','FDUSD','CUSD','EUSD','USD0','USDD','SUSD','MUSD','USR','ZUSD','AUSD',
}
def looks_stable(symbol):
    u=(symbol or '').strip().upper()
    return u in STABLE_SYMBOLS

DEXSCREENER_TOKENS='https://api.dexscreener.com/latest/dex/tokens/'
DEXSCREENER_CHAINS={1:'ethereum',56:'bsc',100:'gnosischain',137:'polygon',8453:'base',42161:'arbitrum',43114:'avalanche',59144:'linea'}
EVM_REF_SANITY_MIN_USD=50000.0
EVM_REF_MIN_LIQ_USD=5000.0

def dexscreener_prices(addresses,chain_id):
    """Best-effort batched external price + max pool liquidity check for dynamic EVM chains.
    Returns {addr_lower: (median_or_top_price_usd, max_liquidity_usd)} on success, or None on
    transport/HTTP failure so callers can fail open cleanly without breaking offline builds."""
    chain=DEXSCREENER_CHAINS.get(chain_id)
    addrs=sorted({a.lower() for a in addresses})
    if not chain or not addrs:return None
    out={a:(None,0.0) for a in addrs}
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for offset in range(0,len(addrs),30):
        chunk=addrs[offset:offset+30]
        try:
            req=urllib.request.Request(DEXSCREENER_TOKENS+','.join(chunk),headers={'User-Agent':'cowpro-orderbook-viewer/1.0','Accept':'application/json'})
            with opener.open(req,timeout=6) as response:
                raw=response.read(4*1024*1024+1)
            if len(raw)>4*1024*1024:return None
            payload=json.loads(raw)
        except Exception as error:
            print(f'[build] dexscreener sanity skipped (chain {chain_id}): {type(error).__name__}',file=sys.stderr,flush=True)
            return None
        for pair in payload.get('pairs') or []:
            if pair.get('chainId')!=chain:continue
            base=(pair.get('baseToken') or {}).get('address','').lower()
            if base not in out:continue
            liq=float((pair.get('liquidity') or {}).get('usd') or 0)
            try:px=float(pair['priceUsd']) if pair.get('priceUsd') is not None else None
            except (ValueError,TypeError):px=None
            prev_px,prev_liq=out[base]
            if px and px>0 and liq>=prev_liq:out[base]=(px,liq)
    return out

def slugify(symbol,address,seen):
    base=re.sub(r'[^a-z0-9]','',symbol.lower()) or 'tok'
    slug=base
    if slug in seen:slug=base+address[2:6]
    i=0
    while slug in seen:
        i+=1;slug=base+address[2:6]+str(i)
    seen.add(slug);return slug

def derive_pairs(orders,metadata,stables,prices,limit=50,*,groups=None,usdc=USDC,weth=None):
    """Non-mainnet networks have no curated book: rank every non-stable token that
    trades against a stable by its funded USD-equivalent size and expose the top ones
    as base pairs. Symbol/decimals come from the same-block on-chain reads. When `weth`
    is supplied (ETH-native EVM chains), native ETH (0xeeee...) and WETH always aggregate
    into one unified 'eth' pair; otherwise 'eth' stays reserved."""
    meta={a.lower():v for a,v in metadata.items()}
    stables={s.lower() for s in stables}
    usdc=usdc.lower()
    weth_l=weth.lower() if weth else None
    usd_denom=prices.get(usdc,0)*(10**int(meta[usdc]['decimals'])) if usdc in meta and prices.get(usdc,0)>0 else 0
    cap=None
    if groups is not None:
        cap={}
        for g in groups:
            if g.get('balance_atoms') is None or g.get('allowance_atoms') is None:continue
            cap[(g['owner'].lower(),g['sell_token'].lower())]=min(int(g['balance_atoms']),int(g['allowance_atoms']))
    size={}
    for o in orders:
        if o.get('invalidated') is True or o.get('valid_at_reference') is False:continue
        if int(o.get('feeAmount',0) or 0)!=0 or o.get('sellTokenBalance','erc20')!='erc20':continue
        if o.get('funding_condition','none') not in ('none','unconditional','',None):continue
        s,b=o['sellToken'].lower(),o['buyToken'].lower()
        if (s in stables)==(b in stables):continue
        raw_base,stable=(b,s) if s in stables else (s,b)
        base=weth_l if (weth_l and raw_base==ETH) else raw_base
        base_px=prices.get(raw_base,0) or (prices.get(weth_l,0) if base==weth_l else 0)
        if raw_base not in meta or base_px<=0 or stable not in meta:continue
        rem_sell=int(o['remaining_sell_atoms']);rem_buy=int(o['remaining_buy_atoms'])
        if rem_sell<=0 or rem_buy<=0:continue
        if cap is not None:
            owner=(o.get('owner') or '').lower()
            avail=cap.get((owner,s),0)
            if avail<=0 or (not o.get('partiallyFillable',True) and avail<rem_sell):continue
            alloc_sell=min(rem_sell,avail)
            cap[(owner,s)]=avail-alloc_sell
        else:
            alloc_sell=rem_sell
        if stable==s:
            if usd_denom and prices.get(stable,0)>0:usd_val=alloc_sell*prices[stable]/usd_denom
            else:usd_val=alloc_sell/10**int(meta[stable]['decimals'])
        else:
            # Value asks at CoW reference price (not arbitrary maker signed limit price).
            if usd_denom and base_px>0:usd_val=alloc_sell*base_px/usd_denom
            else:usd_val=(rem_buy*alloc_sell//rem_sell)/10**int(meta[stable]['decimals'])
        size[base]=size.get(base,0.0)+usd_val
    ranked=sorted((b for b,usd in size.items() if usd>=1.0),key=lambda b:-size[b])[:limit]
    pairs=[];seen={'eth'}
    for base in ranked:
        if weth_l and base==weth_l:
            pairs.append({'id':'eth','label':'ETH','base_symbol':'ETH','base_decimals':18,'base_token':weth_l})
        else:
            sym=meta[base]['symbol']
            pairs.append({'id':slugify(sym,base,seen),'label':sym,'base_symbol':sym,'base_decimals':int(meta[base]['decimals']),'base_token':base})
    return pairs

def build_snapshot(work,*,source_dir=None,funding_dir=None,network='mainnet'):
    cfg=networks.get(network);fam=cfg['eth_family']
    usdc=cfg['usdc'].lower();weth=cfg.get('weth',WETH).lower()
    eth_weth_agg=(not fam) and cfg.get('evm',True) and cfg.get('native_symbol')=='ETH' and bool(cfg.get('weth'))
    work=Path(work);source_dir=Path(source_dir) if source_dir else work/'source'
    if not cfg.get('evm',True):
        # Solana (non-EVM): a dedicated collector emits the same intermediate files with a
        # synthetic fully-funded state — no eth_call funding, TWAP or AMM machinery applies.
        import solana_source
        funding_dir=Path(funding_dir) if funding_dir else work/'funding'
        if not (funding_dir/'funding-state.json').exists():solana_source.collect(source_dir,funding_dir,network)
        state=json.loads((funding_dir/'funding-state.json').read_bytes());conversions=json.loads((funding_dir/'eth-conversions.json').read_bytes())
    elif funding_dir is None:
        if not source_dir.exists():collect(source_dir,network)
        funding_dir=work/'funding';state,conversions=read_funding(source_dir,funding_dir,network)
    else:
        if not source_dir.exists():collect(source_dir,network)
        funding_dir=Path(funding_dir);state=json.loads((funding_dir/'funding-state.json').read_bytes());conversions=json.loads((funding_dir/'eth-conversions.json').read_bytes())
    # Mainnet's token set is curated, so any getter error is a real problem. Dynamic
    # networks read arbitrary user-chosen tokens, where a single non-standard token's
    # reverting getter must not fail the whole network's book — such orders/groups are
    # filtered out below instead (the allocator already excludes missing-metadata orders).
    if network=='mainnet':assert not state['getter_errors']
    competition=json.loads((source_dir/'competition.private.json').read_bytes())
    source=json.loads((source_dir/'sanitized-orders.json').read_bytes())
    assert state['auction_id']==competition['auctionId'] and state['source_orders_sha256']==digest(source_dir/'sanitized-orders.json')
    prices={a.lower():int(v)for a,v in competition['auction']['prices'].items()}
    assert prices.get(usdc,0)>0 and (not fam or prices.get(weth,0)>0)
    assert conversions['block_hash']==state['block_hash']
    # Freshness guard: the auction's reference block must be recent. Checked here, before
    # the slower TWAP/AMM collection, so build latency doesn't count against the auction's
    # age (testnets get a wider window via max_staleness).
    ref=state['reference_state']
    if cfg.get('evm',True):
        age=time.time()-ref['timestamp'];max_stale=cfg.get('max_staleness',900)
        assert -60<=age<=max_stale, f'snapshot_stale: age={int(age)}s max={max_stale}s'
    orders=state['orders']
    # Mainnet keeps its curated static book + allocator's built-in constants (unchanged);
    # other networks derive ranked pairs and pass their own stables + USD anchor with the
    # ETH-family aggregation turned off.
    if network=='mainnet':
        stables=STABLES;extra={}
        template=json.loads(BASE.read_bytes())
    else:
        stables={s.lower() for s in networks.stable_metadata(network)}
        for address,meta in state['metadata'].items():
            if address.lower()!=ETH and looks_stable(meta.get('symbol','')):stables.add(address.lower())
        extra=dict(usdc=usdc,stables=stables,weth=weth,eth_family=eth_weth_agg)
        # Keep only fully-readable orders: both tokens have on-chain metadata and (unless
        # it's a native sell, which the allocator excludes anyway) the sell-token funding
        # read succeeded. A single reverting/garbage token is dropped, not fatal.
        readable={(g['owner'].lower(),g['sell_token'].lower()) for g in state['groups'] if g.get('balance_atoms') is not None and g.get('allowance_atoms') is not None}
        orders=[o for o in orders if o['sellToken'].lower() in state['metadata'] and o['buyToken'].lower() in state['metadata'] and (o['sellToken'].lower()==ETH or (o['owner'].lower(),o['sellToken'].lower()) in readable)]
        # A transient pinned-block read failure (e.g. Arbitrum's fast archive pruning reverting
        # every token's metadata/funding read) can filter out ALL limit orders while the auction
        # clearly had them. Treat that as a failed refresh so the last-good book is retained,
        # rather than publishing a near-empty book. (A genuinely limit-order-free auction has no
        # selected orders to begin with, so TWAP-only networks are unaffected.)
        assert not (state['orders'] and not orders), 'all limit orders filtered — transient read failure'
        if eth_weth_agg and prices.get(weth,0)<=0 and prices.get(ETH,0)>0:prices[weth]=prices[ETH]
        template={'metadata':{},'pairs':derive_pairs(orders,state['metadata'],stables,prices,groups=state['groups'],usdc=usdc,weth=weth if eth_weth_agg else None)}
    metadata={**template.get('metadata',{}),**state['metadata']}
    if eth_weth_agg:
        metadata.setdefault(ETH,{'symbol':'ETH','decimals':18})
        metadata.setdefault(weth,{'symbol':'WETH','decimals':18})
    # TWAP overlay: active TWAP parents are discovered per chainId from CoW's
    # programmatic-orders index and revalidated on-chain (ComposableCoW + the TWAP
    # handler are at the same address on every CoW network). Runs on every network;
    # defensively wrapped so a TWAP failure degrades to no schedules, never a failed book.
    if cfg.get('twap',True):
        try:
            twaps=collect_twap_schedules(metadata,state['reference_state']['block_number'],state['block_hash'],work/'twap',cache_root=work.parent,network=network)
        except Exception:
            twaps={'schedules':[],'metadata':{},'coverage':{'status':'unavailable'}}
    else:
        twaps={'schedules':[],'metadata':{},'coverage':{'status':'not_applicable'}}
    metadata.update(twaps.get('metadata',{}))
    families={ETH,weth} if eth_weth_agg else set()
    rates={ETH:Fraction(1),weth:Fraction(1)} if (fam or eth_weth_agg) else {}
    details=[dict(token=t,symbol=s,eth_per_token='1',source='1:1 ETH denomination')for t,s in [(ETH,'ETH'),(weth,'WETH')]]
    if fam:
        families={v['token']for v in template['pairs'][0]['conversions']}
        for token,value in conversions['tokens'].items():
            if token not in families or token in (ETH,weth):continue
            rate=value['eth_per_token'];assert rate is not None
            rate=Fraction(int(rate['numerator']),int(rate['denominator']));assert rate>0
            rates[token]=rate;details.append(dict(token=token,symbol=metadata[token]['symbol'],eth_per_token=text(rate),source=value['conversion_label']))
    # Mainnet asserts all reads succeed (above), so every group has concrete atoms and this
    # filter is a no-op; off mainnet it drops groups whose balance/allowance read reverted
    # (their orders were already filtered out), keeping None atoms out of the allocator.
    groups=[{k:g[k]for k in ('owner','sell_token','balance_atoms','allowance_atoms')}for g in state['groups'] if g.get('balance_atoms') is not None and g.get('allowance_atoms') is not None]
    funding=dict(block_hash=state['block_hash'],groups=groups)
    def mode(selected,base,is_family):
        result=build_depth(selected,metadata,prices,funding,block_hash=state['block_hash'],mode='enriched',base_token=base,base_conversion=rates if is_family else None,**extra)
        result['approval_setup_from_unallocated_orders']=0
        return result
    pairs=[]
    for prior in template['pairs']:
        base=prior['base_token'].lower();family=(fam or eth_weth_agg) and prior['id']=='eth'
        if family:base=weth
        reference_available=prices.get(base,0)>0
        assets=families if family else {base}
        selected=[o for o in orders if o['sellToken'].lower()in assets or o['buyToken'].lower()in assets]
        for o in selected:
            actual=o['sellToken'].lower()if o['sellToken'].lower()in assets else o['buyToken'].lower()
            if family:assert actual in rates
        aggregate=mode(selected,base,family)
        # Reference-price sanity (non-EVM only): illiquid Solana tokens get wildly wrong external
        # prices in the auction — e.g. QILIN referenced at $392 while it is worth ~$0.0002, turning
        # a real ~$100 order into a $232M phantom. CoW's EVM price feeds are reliable (and there a
        # lone off-market order is the outlier, not the reference — e.g. a $0.03 rETH limit), so
        # validate only off EVM, against an independent price (Jupiter usd_price carried in
        # metadata): with no external price, or a >50x disagreement, drop the reference so no bogus
        # $ sizing or volume is shown. The order still displays at its own limit price.
        if reference_available and not cfg.get('evm',True):
            ref_val=prices[base]*10**int(prior['base_decimals'])/(prices[usdc]*10**int(metadata[usdc]['decimals']))
            jp=metadata.get(base,{}).get('usd_price')
            if not jp or not (jp/50<=ref_val<=jp*50):reference_available=False
        quote_modes={q:mode([o for o in selected if q in (o['sellToken'].lower(),o['buyToken'].lower())],base,family)for q in aggregate['quote_usdc_equivalent_rates']}
        p={k:prior[k]for k in ('id','label','base_symbol','base_decimals','base_token')}
        p.update(reference_available=reference_available,reference_usdc_equivalent=text(Fraction(prices[base]*10**p['base_decimals'],prices[usdc]*10**int(metadata[usdc]['decimals'])))if reference_available else '1',order_count=len(aggregate['normalized_orders']),modes={'enriched':aggregate},quote_modes=quote_modes)
        if family:p['conversions']=details
        pairs.append(p)
    if fam:assert pairs and pairs[0]['id']=='eth'
    # Reference-price sanity on dynamic EVM networks: spoofed/illiquid tokens (e.g. a
    # fake ICP on BNB priced at $77k in an empty pool) can turn one sell order into a
    # $874M phantom. For any non-mainnet EVM pair with >$50k estimated sell volume, cross-
    # check against DexScreener in one batched call; drop the reference if no liquid pool
    # exists (<$5k liquidity) or the liquid price disagrees by >50x.
    rejected_refs=set()
    if network!='mainnet' and cfg.get('evm',True) and cfg.get('chain_id') in DEXSCREENER_CHAINS:
        suspects=[]
        for p in pairs:
            if p.get('reference_available') is False:continue
            ref_val=float(p['reference_usdc_equivalent'])
            sell_est=sum(int(o['allocated_base_atoms'])/10**int(p['base_decimals'])*ref_val for o in p['modes']['enriched']['normalized_orders'] if o['side']=='ask' and int(o['allocated_sell_atoms'])>0)
            if sell_est>=EVM_REF_SANITY_MIN_USD:suspects.append((p,ref_val))
        if suspects:
            checked=dexscreener_prices([p['base_token'] for p,_ in suspects],cfg['chain_id'])
            if checked is not None:
                for p,ref_val in suspects:
                    ext_px,max_liq=checked.get(p['base_token'].lower(),(None,0.0))
                    if max_liq<EVM_REF_MIN_LIQ_USD or not ext_px or not (ext_px/50<=ref_val<=ext_px*50):
                        p['reference_available']=False;p['reference_usdc_equivalent']='1'
                        rejected_refs.add(p['base_token'].lower())
    # Attach schedules to their pairs (all networks). Isolate like the collector: a
    # normalize-side error degrades to no schedules rather than stalling the whole book
    # refresh (validate_snapshot would else reject a partially-attached book). Mainnet
    # keeps its curated stable set; other networks pass the derived one.
    twap_prices={k:v for k,v in prices.items() if k not in rejected_refs}
    try:
        stable_tokens=set(json.loads((networks.config_dir('mainnet')/'catalog.json').read_bytes())['stable_tokens']) if network=='mainnet' else stables
        twap_coverage=attach_schedules(pairs,twaps,metadata,twap_prices,stable_tokens,rates,lambda base,family:mode([],base,family),usdc,weth)
    except Exception:
        for p in pairs:p.pop('twap_schedules',None)
        twap_coverage={'status':'unavailable'}
    assert pairs, 'No priced limit or TWAP markets'
    if cfg['amm']:
        try:markers=collect_markers(metadata,prices,pairs,state['reference_state']['block_number'],state['block_hash'],work/'amm',network)
        except Exception:markers={}
    else:
        markers={}
    for pair in pairs:
        if pair['id'] in markers:
            pair['amm_marker']=markers[pair['id']]
        elif 'amm_marker' not in pair:
            pair['amm_marker']={'status':'unavailable','reason':'AMM snapshot unavailable' if cfg['amm'] else 'AMM survey not configured for this network','block':state['reference_state']['block_number'],'block_hash':state['block_hash']}
    # Per-network summary for the network picker: funded buy/sell volume (USDC-equivalent),
    # capped per (owner, sell_token) wallet capacity across pairs so a single wallet bidding
    # with one USDC balance across many tokens is not counted once per pair.
    wallet_cap={(g['owner'].lower(),g['sell_token'].lower()):min(int(g['balance_atoms']),int(g['allowance_atoms'])) for g in groups}
    buy_by_key={};sell_by_key={};key_usd_rate={}
    for p in pairs:
        emode=p['modes']['enriched'];pref=float(p['reference_usdc_equivalent']) if p.get('reference_available') is not False else None;qrates=emode['quote_usdc_equivalent_rates']
        for o in emode['normalized_orders']:
            if int(o['allocated_sell_atoms'])<=0:continue
            owner=o['owner'].lower()
            if o['side']=='bid':
                q=o['quote_token'].lower();qdec=int(metadata[q]['decimals']);qr=float(qrates.get(q,0) or 0)
                k=(owner,q);buy_by_key[k]=buy_by_key.get(k,0)+int(o['allocated_quote_atoms'])
                key_usd_rate[k]=qr/10**qdec
            elif pref is not None:
                bt=o['base_token'].lower();bdec=int(p['base_decimals'])
                k=(owner,bt);sell_by_key[k]=sell_by_key.get(k,0)+int(o['allocated_actual_base_atoms'] if o.get('allocated_actual_base_atoms') is not None else o['allocated_base_atoms'])
                actual_dec=int(metadata[bt]['decimals']) if bt in metadata else bdec
                conv=float(o.get('base_conversion',1) or 1)
                key_usd_rate[k]=pref*conv/10**actual_dec
    buy_vol=sum(min(atoms,wallet_cap.get(k,atoms))*key_usd_rate[k] for k,atoms in buy_by_key.items())
    sell_vol=sum(min(atoms,wallet_cap.get(k,atoms))*key_usd_rate[k] for k,atoms in sell_by_key.items())
    seen_twap=set()
    for p in pairs:
        # Add scheduled TWAP flow (remaining, reference-valued) on its side, deduped by parent id
        # so a schedule projected onto more than one pair counts once.
        for t in p.get('twap_schedules',[]):
            if int(t.get('remaining_parts',0))<=0 or t.get('id') in seen_twap:continue
            seen_twap.add(t['id']);v=float(t['remaining_usdc_equivalent'])
            if t['side']=='bid':buy_vol+=v
            else:sell_vol+=v
    summary={'limit_orders':len(orders),'buy_volume_usd':buy_vol,'sell_volume_usd':sell_vol,'twaps':twap_coverage.get('active_schedule_count') or twap_coverage.get('plotted_schedule_count') or 0,'pair_count':len(pairs)}
    evidence=dict(auction_id=state['auction_id'],block=ref['block_number'],block_hash=state['block_hash'],source_sha256=digest(source_dir/'sanitized-orders.json'),funding_sha256=digest(funding_dir/'funding-state.json'),conversions_sha256=digest(funding_dir/'eth-conversions.json'))
    return dict(schema='cowpro_live_depth_v1',network=network,chain_id=cfg['chain_id'],auction_id=state['auction_id'],block=ref['block_number'],block_hash=state['block_hash'],as_of_timestamp=ref['timestamp'],native_eth=ETH,metadata=metadata,verified_limit_orders=len(orders),classification_excluded=sum(source.get('classification_summary',{}).get('excluded_candidates',{}).values()),pairs=pairs,twap_coverage=twap_coverage,modes=pairs[0]['modes'],scope='Live cached auction limits; canonical same-block wallet/approval budgets allocated once per view. Hook-conditional funding excluded. '+('ETH conversion provenance in asset details. ' if fam else '')+('TWAP overlays are scheduled flow, not funded executable depth. ' if twap_coverage.get('status')=='available' else '')+'No full settlement guarantee.',snapshot_evidence=evidence,generated_at=time.time(),refresh_seconds=300,evm=cfg.get('evm',True),accounts=state.get('accounts',{}),summary=summary)
