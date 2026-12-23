import React, { useCallback, useEffect, useMemo, useState } from 'react';
import './MobileApp.css';

const API = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');
const CLOSED = ['CLOSED', 'CANCELLED', 'REJECTED', 'EXPIRED'];
async function api(path, options = {}) {
  const response = await fetch(API + '/api/v1' + path, { ...options, credentials: 'include', headers: { Accept: 'application/json', ...(options.body ? { 'Content-Type': 'application/json' } : {}), ...(options.headers || {}) } });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.detail || 'Request failed (' + response.status + ')');
    error.status = response.status;
    throw error;
  }
  return data;
}
const money = (v) => v === null || v === undefined || v === '' || !Number.isFinite(Number(v)) ? '—' : Number(v).toLocaleString('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 });
const qty = (v) => v === null || v === undefined ? '—' : Number(v).toLocaleString('en-IN');
const status = (t) => String(t.status || 'OPEN').toUpperCase();
function pnl(t) {
  const explicit = t.net_realized_pnl ?? t.gross_realized_pnl ?? t.realized_pnl;
  if (explicit !== null && explicit !== undefined && Number.isFinite(Number(explicit))) return Number(explicit);
  const entry = Number(t.average_entry_price ?? t.entry_price), exit = Number(t.average_exit_price ?? t.exit_price), q = Number(t.quantity);
  if (!Number.isFinite(entry) || !Number.isFinite(exit) || !Number.isFinite(q)) return null;
  return (exit - entry) * q * (String(t.direction || 'BUY').toUpperCase() === 'SELL' ? -1 : 1);
}
function openPnl(t) {
  // LIVE P&L must come from broker reconciliation; the terminal's original
  // quantity is not necessarily the remaining open quantity after partial exits.
  if (String(t.execution_mode || '').toUpperCase() === 'LIVE') {
    const brokerPnl = t.broker_pnl;
    return brokerPnl !== null && brokerPnl !== undefined && Number.isFinite(Number(brokerPnl))
      ? Number(brokerPnl) : null;
  }
  const rawEntry = t.average_entry_price ?? t.entry_price;
  const rawMark = t.last_price;
  const rawQty = t.quantity;
  if (rawEntry === null || rawEntry === undefined || rawMark === null || rawMark === undefined || rawQty === null || rawQty === undefined) return null;
  const entry = Number(rawEntry), mark = Number(rawMark), q = Number(rawQty);
  if (!Number.isFinite(entry) || !Number.isFinite(mark) || !Number.isFinite(q)) return null;
  return (mark - entry) * q * (String(t.direction || 'BUY').toUpperCase() === 'SELL' ? -1 : 1);
}
function quoteStatus(t, marketConnected) {
  if (!marketConnected) return 'Feed disconnected';
  if (String(t.quote_state || '').toUpperCase() !== 'LIVE') return 'Waiting for quote';
  const stamp = Date.parse(t.last_market_data_at || t.quote_received_at || t.quote_timestamp || '');
  if (!Number.isFinite(stamp)) return 'Quote time unavailable';
  const ageMs = Date.now() - stamp;
  if (ageMs > 60_000) return 'Last tick ' + Math.floor(ageMs / 60_000) + 'm ago';
  return 'Live quote';
}
function dateIST(v) {
  if (!v) return '';
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? '' : new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit' }).format(d);
}
function today() { return dateIST(new Date()); }
function dayOffset(n) { const d = new Date(today() + 'T12:00:00+05:30'); d.setDate(d.getDate() + n); return dateIST(d.toISOString()); }
function dateTime(v) { return v ? new Date(v).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—'; }

function Icon({ name }) {
  const p = {
    home: <><path d="m3 10 9-7 9 7M5 9v11h14V9M9 20v-6h6v6"/></>,
    trades: <><path d="M4 18V6m0 12h16M7 14l4-4 3 2 5-6"/></>,
    holdings: <><path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/></>,
    settings: <><circle cx="12" cy="12" r="3"/><path d="M19 13.5 21 15l-2 3-2.2-.7-1.5.9L15 20h-4l-.4-1.8-1.5-.9L7 18l-2-3 2-1.5v-1L5 11l2-3 2.1.7 1.5-.9L11 6h4l.4 1.8 1.5.9L19 8l2 3-2 1.5v1Z"/></>,
    back: <path d="m15 18-6-6 6-6M9 12h12"/>,
    clock: <><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></>,
    refresh: <><path d="M20 7v5h-5M4 17v-5h5M5.5 9A7 7 0 0 1 18 6l2 6M4 12l2 6a7 7 0 0 0 12.5-3"/></>,
    info: <><circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9h.01"/></>,
    logout: <><path d="m10 17 5-5-5-5m5 5H3M12 3h7a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-7"/></>,
    close: <path d="m18 6-12 12M6 6l12 12"/>,
    next: <path d="m9 18 6-6-6-6"/>,
  };
  return <svg className="mt-icon" viewBox="0 0 24 24" aria-hidden="true">{p[name] || p.info}</svg>;
}
function Pnl({ value }) { return <strong className={'mt-pnl ' + (Number(value) < 0 ? 'loss' : 'gain')}>{value === null ? '—' : (value >= 0 ? '+' : '−') + money(Math.abs(value))}</strong>; }

export default function MobileApp({ user, onSignOut }) {
  const [tab, setTab] = useState('home'), [filter, setFilter] = useState('OPEN');
  const [tradeNameSort, setTradeNameSort] = useState('NONE');
  const [range, setRange] = useState('TODAY'), [from, setFrom] = useState(today), [to, setTo] = useState(today);
  const [trades, setTrades] = useState([]), [holdings, setHoldings] = useState([]);
  const [kite, setKite] = useState(null), [market, setMarket] = useState(null);
  const [loading, setLoading] = useState(true), [holdingsLoading, setHoldingsLoading] = useState(false);
  const [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [detail, setDetail] = useState(null), [editing, setEditing] = useState(null), [closing, setClosing] = useState(null), [showKiteConnect, setShowKiteConnect] = useState(false);
  const [sl, setSl] = useState(''), [target, setTarget] = useState(''), [busy, setBusy] = useState(false), [pendingExitIds, setPendingExitIds] = useState(() => new Set());

  const loadTrades = useCallback(async (show = true) => {
    if (show) setLoading(true);
    try { const r = await api('/trades'); setTrades(Array.isArray(r.trades) ? r.trades : []); setError(''); }
    catch (e) { setError(e.message); }
    finally { setLoading(false); }
  }, []);
  const loadStatus = useCallback(async () => {
    try {
      const r = await Promise.all([api('/kite/session/status'), api('/kite/market-data/status')]);
      setKite(r[0]); setMarket(r[1]);
    } catch (e) { setKite((v) => v || { error: e.message }); }
  }, []);
  const loadHoldings = useCallback(async () => {
    setHoldingsLoading(true);
    try { const r = await api('/kite/holdings'); setHoldings(Array.isArray(r.holdings) ? r.holdings : []); }
    catch (e) { setError(e.message); }
    finally { setHoldingsLoading(false); }
  }, []);
  useEffect(() => { loadTrades(); loadStatus(); const id = setInterval(() => { loadTrades(false); loadStatus(); }, 15000); return () => clearInterval(id); }, [loadTrades, loadStatus]);
  useEffect(() => {
    let stopped = false, socket, timer;
    const connect = () => {
      if (stopped) return;
      const apiOrigin = new URL(API || location.origin, location.origin);
      const proto = apiOrigin.protocol === 'https:' ? 'wss:' : 'ws:';
      socket = new WebSocket(proto + '//' + apiOrigin.host + '/api/v1/trades/stream');
      socket.onmessage = (event) => { try { const m = JSON.parse(event.data); if (m.type === 'snapshot' && Array.isArray(m.trades)) setTrades(m.trades); else if (m.trade) setTrades((old) => [m.trade, ...old.filter((t) => t.trade_id !== m.trade.trade_id)]); } catch { /* ignore malformed event */ } };
      socket.onclose = () => { if (!stopped) timer = setTimeout(connect, 2500); };
      socket.onerror = () => socket.close();
    };
    connect();
    return () => { stopped = true; clearTimeout(timer); if (socket) { socket.onclose = null; socket.close(); } };
  }, []);
  useEffect(() => { if (tab === 'holdings') loadHoldings(); }, [tab, loadHoldings]);

  const open = useMemo(() => trades.filter((t) => !CLOSED.includes(status(t))), [trades]);
  const closed = useMemo(() => trades.filter((t) => status(t) === 'CLOSED'), [trades]);
  const historical = useMemo(() => {
    let a = '', b = '', d = today();
    if (range === 'TODAY') a = b = d;
    if (range === 'YESTERDAY') a = b = dayOffset(-1);
    if (range === '7D') { a = dayOffset(-6); b = d; }
    if (range === 'CUSTOM') { a = from; b = to; }
    return closed.filter((t) => { const day = dateIST(t.closed_at || t.updated_at || t.created_at); return day && (!a || day >= a) && (!b || day <= b); });
  }, [closed, range, from, to]);
  const activePnlValues = open.map(openPnl);
  const activePnl = activePnlValues.every((v) => v !== null)
    ? activePnlValues.reduce((s, v) => s + v, 0) : null;
  const netHistorical = historical.reduce((s, t) => s + (pnl(t) || 0), 0);
  const kiteConnected = kite?.authenticated === true;
  const kiteStatusLabel = kiteConnected ? 'Kite connected'
    : kite?.status === 'api_unavailable' ? 'Kite API unavailable' : 'Kite login required';
  const marketConnected = market?.connected === true && market?.state === 'connected';

  async function editLevels(e) {
    e.preventDefault();
    if (!(Number(sl) > 0) || !(Number(target) > 0)) { setError('Stop-Loss and Target must be positive.'); return; }
    const latest = trades.find((trade) => trade.trade_id === editing?.trade_id) || editing;
    const ltp = latest?.last_price == null || latest.last_price === '' ? NaN : Number(latest.last_price);
    if (Number.isFinite(ltp) && ltp > 0) {
      const isBuy = String(latest.direction || 'BUY').toUpperCase() === 'BUY';
      const valid = isBuy ? Number(sl) < ltp && Number(target) > ltp : Number(target) < ltp && Number(sl) > ltp;
      if (!valid) {
        setError(isBuy
          ? 'For a BUY trade, Stop Loss must be below LTP and Target must be above LTP.'
          : 'For a SELL trade, Target must be below LTP and Stop Loss must be above LTP.');
        return;
      }
    }
    setBusy(true); setError('');
    try {
      const r = await api('/trades/' + encodeURIComponent(editing.trade_id) + '/levels', { method: 'PATCH', body: JSON.stringify({ stop_loss: Number(sl), target: Number(target) }) });
      setTrades((old) => old.map((t) => t.trade_id === editing.trade_id ? r.trade : t)); setEditing(null); setNotice('SL and Target saved to the TradingPlatform trade record.');
    } catch (e2) { setError(e2.message); } finally { setBusy(false); }
  }
  async function exitLive() {
    setBusy(true); setError('');
    try {
      const r = await api('/trades/' + encodeURIComponent(closing.trade_id) + '/close-live', { method: 'POST' });
      setPendingExitIds((old) => new Set([...old, closing.trade_id]));
      setNotice(r.message || 'Kite exit order submitted. Waiting for broker reconciliation.'); setClosing(null); await loadTrades(false);
    } catch (e) {
      if (e.status === 409 && closing?.trade_id) {
        setPendingExitIds((old) => new Set([...old, closing.trade_id]));
        setNotice(e.message);
        setClosing(null);
      } else setError(e.message);
    } finally { setBusy(false); }
  }
  async function kiteLogin() {
    setBusy(true); setError('');
    try { const r = await api('/kite/login-url'); const url = r.login_url || r.url; if (!url) throw new Error('Kite login URL was not returned.'); location.assign(url); }
    catch (e) { setError(e.message); setBusy(false); }
  }

  const baseList = filter === 'OPEN' ? open : filter === 'CLOSED' ? historical : [...open, ...historical].sort((a, b) => new Date(b.updated_at || b.created_at || 0) - new Date(a.updated_at || a.created_at || 0));
  const list = useMemo(() => {
    if (tradeNameSort === 'NONE') return baseList;
    return [...baseList].sort((a, b) => {
      const left = String(a.instrument_symbol || a.underlying || '').trim();
      const right = String(b.instrument_symbol || b.underlying || '').trim();
      const comparison = left.localeCompare(right, undefined, { numeric: true, sensitivity: 'base' });
      return tradeNameSort === 'NAME_DESC' ? -comparison : comparison;
    });
  }, [baseList, tradeNameSort]);
  const nav = <nav className="mt-bottom-nav">{[['home','Home'],['trades','Active Trades'],['holdings','Holdings'],['settings','Settings']].map(([id,label]) => <button key={id} className={tab === id ? 'active' : ''} onClick={() => { setTab(id); setDetail(null); }}><Icon name={id}/><span>{label}</span></button>)}</nav>;

  function tradeCard(t, isClosed) {
    const p = isClosed ? pnl(t) : openPnl(t);
    return <article className="mt-trade-card" key={t.trade_id} onClick={() => isClosed && setDetail(t)}>
      <div className="mt-card-head"><strong>{t.instrument_symbol || t.underlying || 'Trade'}</strong><span className={'mt-badge ' + (isClosed ? 'closed' : t.execution_mode === 'LIVE' ? 'live' : 'paper')}>{isClosed ? 'CLOSED' : t.execution_mode || 'PAPER'}</span></div>
      <div className="mt-trade-data"><span>Entry <b>{money(t.average_entry_price ?? t.entry_price)}</b></span><span>{isClosed ? 'Exit' : 'LTP'} <b>{money(isClosed ? (t.average_exit_price ?? t.exit_price) : t.last_price)}</b></span></div>
      {!isClosed && <small className="mt-quote-state">{quoteStatus(t, marketConnected)}</small>}
      <div className="mt-card-foot"><span>Qty {qty(t.quantity)}</span><Pnl value={p}/></div>
      {!isClosed && t.execution_mode === 'LIVE' && <div className="mt-actions" onClick={(e) => e.stopPropagation()}>{pendingExitIds.has(t.trade_id) ? <span className="mt-exit-pending">Exit submitted · Awaiting reconciliation</span> : <><button onClick={() => { setEditing(t); setSl(t.stop_loss ?? ''); setTarget(t.target ?? ''); }}>Modify SL / Target</button><button className="danger" onClick={() => setClosing(t)}>Close trade</button></>}</div>}
      {isClosed && <div className="mt-closed-hint">Closed {dateTime(t.closed_at || t.updated_at)} <Icon name="next"/></div>}
    </article>;
  }

  if (showKiteConnect) {
    return <div className="mobile-trading-app">
      <header className="mt-header"><button className="mt-back" onClick={() => setShowKiteConnect(false)}><Icon name="back"/></button><div><strong>Kite Account</strong><small>SECURE BROKER CONNECTION</small></div></header>
      <main className="mt-content mt-kite-connect">
        <div className="mt-kite-logo">Kite</div>
        <h1>Connect Your Kite Account</h1>
        <p>Sign in to your Zerodha Kite account to access holdings and manage your existing trades.</p>
        <button className="mt-primary" disabled={busy} onClick={kiteLogin}>{busy ? 'Connecting…' : 'Login with Kite'}</button>
        <div className="mt-note"><Icon name="info"/> You will be redirected to Zerodha Kite for secure authentication. Your Kite API credentials remain on the backend.</div>
        <div className="mt-connection-status"><span className={'mt-dot ' + (kiteConnected ? 'online' : '')}/>{kiteStatusLabel}</div>
      </main>
    </div>;
  }

  if (detail) {
    const value = pnl(detail);
    return <div className="mobile-trading-app"><header className="mt-header"><button className="mt-back" onClick={() => setDetail(null)}><Icon name="back"/></button><div><strong>Closed Trade Details</strong><small>Trade execution record</small></div></header>
      <main className="mt-content"><div className="mt-detail-title"><div><h1>{detail.instrument_symbol || detail.underlying}</h1><span>Closed {dateTime(detail.closed_at || detail.updated_at)}</span></div><span className="mt-badge closed">CLOSED</span></div>
        <section className="mt-pnl-panel"><span>Realised P&amp;L</span><strong className={value < 0 ? 'loss' : 'gain'}>{value === null ? '—' : (value >= 0 ? '+' : '−') + money(Math.abs(value))}</strong><small>{(() => { const basis = Number(detail.average_entry_price ?? detail.entry_price) * Number(detail.quantity || 0); return basis > 0 && value !== null ? ((value / basis) * 100).toFixed(2) + '% return on entry value' : 'Return percentage unavailable'; })()}</small></section>
        <section className="mt-info-card"><h2>Trade Details</h2>{[['Direction',detail.direction],['Entry Price',money(detail.average_entry_price ?? detail.entry_price)],['Exit Price',money(detail.average_exit_price ?? detail.exit_price)],['Quantity',qty(detail.quantity)],['Product',detail.product],['Order Type',detail.order_type],['Exit Method',detail.exit_method || detail.exit_reason]].filter((x) => x[1] && x[1] !== '—').map(([k,v]) => <div className="mt-detail-row" key={k}><span>{k}</span><b>{v}</b></div>)}</section>
        <section className="mt-info-card"><h2>Execution Info</h2>{[['Entry Time',dateTime(detail.entry_time || detail.created_at)],['Exit Time',dateTime(detail.closed_at || detail.updated_at)],['Entry Order ID',detail.entry_order_id || detail.broker_entry_order_id],['Exit Order ID',detail.exit_order_id || detail.broker_exit_order_id],['Trade ID',detail.trade_id]].filter((x) => x[1] && x[1] !== '—').map(([k,v]) => <div className="mt-detail-row" key={k}><span>{k}</span><b>{v}</b></div>)}</section>
      </main>{nav}</div>;
  }

  return <div className="mobile-trading-app">
    <header className="mt-header"><div className="mt-brand"><span className="mt-brand-mark">TP</span><div><strong>TradingPlatformNext</strong><small>{tab === 'home' ? 'TRADING OVERVIEW' : tab === 'trades' ? 'TRADE MANAGEMENT' : tab === 'holdings' ? 'DEMAT INVESTMENTS' : 'APP PREFERENCES'}</small></div></div><button className="mt-icon-button" onClick={() => { loadTrades(); loadStatus(); if (tab === 'holdings') loadHoldings(); }}><Icon name="refresh"/></button></header>
    {error && <div className="mt-alert error">{error}<button onClick={() => setError('')}><Icon name="close"/></button></div>}
    {notice && <div className="mt-alert">{notice}<button onClick={() => setNotice('')}><Icon name="close"/></button></div>}
    <main className="mt-content">
      {tab === 'home' && <>
        <div className="mt-page-title"><div><h1>Overview</h1><p>{new Date().toLocaleDateString('en-IN',{timeZone:'Asia/Kolkata',weekday:'long',day:'2-digit',month:'short'})}</p></div><span className={'mt-market ' + (marketConnected ? 'online' : '')}>{marketConnected ? 'Market data connected' : 'Market data unavailable'}</span></div>
        <section className="mt-hero"><span>Active Trades · Unrealised P&amp;L</span><strong>{money(activePnl)}</strong><div><span>{open.length} open trades</span><span>{kiteStatusLabel}</span></div></section>
        <div className="mt-metrics"><article><span>Open Trades</span><b>{open.length}</b></article><article><span>Closed Today</span><b>{closed.filter((t) => dateIST(t.closed_at || t.updated_at) === today()).length}</b></article></div>
        <div className="mt-heading-row"><h2>Active Trades</h2><button onClick={() => { setTab('trades'); setFilter('OPEN'); }}>View all <Icon name="next"/></button></div>
        {loading ? <div className="mt-empty">Loading trades…</div> : open.slice(0,4).map((t) => tradeCard(t,false))}
        {!open.length && !loading && <div className="mt-empty">No open trades.</div>}
        <button className="mt-history-link" onClick={() => { setTab('trades'); setFilter('CLOSED'); setRange('YESTERDAY'); }}><Icon name="clock"/> Historical Trades <Icon name="next"/></button>
      </>}
      {tab === 'trades' && <>
        <div className="mt-page-title"><div><h1>Active Trades</h1><p>Monitor and manage existing trades</p></div></div>
        <div className="mt-segments">{[['OPEN','Open (' + open.length + ')'],['CLOSED','Closed'],['ALL','All']].map(([id,label]) => <button key={id} className={filter === id ? 'selected' : ''} onClick={() => setFilter(id)}>{label}</button>)}</div>
        <div className="mt-sort-row"><label htmlFor="mt-trade-name-sort">Sort by name</label><select id="mt-trade-name-sort" value={tradeNameSort} onChange={(e) => setTradeNameSort(e.target.value)}><option value="NONE">Default order</option><option value="NAME_ASC">Name A–Z</option><option value="NAME_DESC">Name Z–A</option></select></div>
        {filter !== 'OPEN' && <section className="mt-history-tools"><div className="mt-ranges">{[['TODAY','Today'],['YESTERDAY','Yesterday'],['7D','Last 7 Days'],['CUSTOM','Custom']].map(([id,label]) => <button key={id} className={range === id ? 'selected' : ''} onClick={() => setRange(id)}>{label}</button>)}</div>
          {range === 'CUSTOM' && <div className="mt-date-range"><label>From<input type="date" value={from} onChange={(e) => setFrom(e.target.value)}/></label><label>To<input type="date" value={to} onChange={(e) => setTo(e.target.value)}/></label></div>}
          <div className="mt-history-summary"><span>{historical.length} Closed Trades</span><b>Net P&amp;L <Pnl value={netHistorical}/></b></div></section>}
        {loading ? <div className="mt-empty">Loading trades…</div> : list.map((t) => tradeCard(t,status(t) === 'CLOSED'))}
        {!loading && !list.length && <div className="mt-empty">No trades found for this selection.</div>}
      </>}
      {tab === 'holdings' && <>
        <div className="mt-page-title"><div><h1>Holdings</h1><p>Demat investments from Kite</p></div><button className="mt-icon-button" onClick={loadHoldings}><Icon name="refresh"/></button></div>
        {holdingsLoading ? <div className="mt-empty">Loading holdings…</div> : <>
          <div className="mt-holding-summary"><article><span>Invested Value</span><b>{money(holdings.reduce((s,h) => s + Number(h.average_price || 0) * Number(h.quantity || 0),0))}</b></article><article><span>Current Value</span><b>{money(holdings.reduce((s,h) => s + Number(h.last_price || 0) * Number(h.quantity || 0),0))}</b></article></div>
          {holdings.map((h) => { const q = Number(h.quantity || 0), avg = Number(h.average_price || 0), ltp = Number(h.last_price || 0), p = Number(h.pnl ?? ((ltp-avg)*q)); return <article className="mt-trade-card" key={(h.exchange || '') + '-' + (h.tradingsymbol || h.symbol)}><div className="mt-card-head"><strong>{h.tradingsymbol || h.symbol}</strong><span>{h.exchange || 'NSE'}</span></div><div className="mt-holding-grid"><span>Qty<b>{qty(q)}</b></span><span>Avg<b>{money(avg)}</b></span><span>LTP<b>{money(ltp)}</b></span></div><div className="mt-card-foot"><span>Current Value {money(q*ltp)}</span><Pnl value={p}/></div></article>; })}
          {!holdings.length && <div className="mt-empty">No Demat holdings returned by Kite.</div>}
        </>}
      </>}
      {tab === 'settings' && <>
        <div className="mt-page-title"><div><h1>Settings</h1><p>Account and application</p></div></div>
        <section className="mt-info-card"><h2>Kite Account</h2><div className="mt-setting-row"><div><b>{kiteStatusLabel}</b><small>{kite?.user_id || kite?.user_name || 'Zerodha Kite'}</small></div><span className={'mt-dot ' + (kiteConnected ? 'online' : '')}/></div><button className="mt-primary" onClick={() => setShowKiteConnect(true)}>{kiteConnected ? 'Reconnect Kite' : 'Login with Kite'}</button></section>
        <section className="mt-info-card"><h2>Application Account</h2><b>{user?.name || user?.email || 'Signed in'}</b><small>{user?.role || 'User'}</small><button className="mt-secondary" onClick={onSignOut}><Icon name="logout"/> Sign out</button></section>
        <section className="mt-info-card"><h2>Appearance</h2><div className="mt-setting-row"><div><b>Dark theme</b><small>Navy · Charcoal · Electric blue</small></div><span className="mt-badge live">ACTIVE</span></div></section>
      </>}
    </main>
    {nav}
    {editing && <div className="mt-overlay"><form className="mt-dialog" onSubmit={editLevels}><div className="mt-dialog-title"><h2>Modify SL / Target</h2><button type="button" onClick={() => setEditing(null)}><Icon name="close"/></button></div><b>{editing.instrument_symbol}</b><div className="mt-current-levels"><span>Current SL<b>{money(editing.stop_loss)}</b></span><span>Current Target<b>{money(editing.target)}</b></span></div><label>New Stop-Loss<input type="number" min="0.05" step="0.05" value={sl} onChange={(e) => setSl(e.target.value)} required/></label><label>New Target<input type="number" min="0.05" step="0.05" value={target} onChange={(e) => setTarget(e.target.value)} required/></label><p className="mt-note"><Icon name="info"/> Updates the TradingPlatform record only, not a broker-native Kite SL/Target order.</p><button className="mt-primary" disabled={busy}>{busy ? 'Saving…' : 'Update SL / Target'}</button></form></div>}
    {closing && <div className="mt-overlay"><section className="mt-dialog"><div className="mt-dialog-title"><h2>Close Trade</h2><button onClick={() => setClosing(null)}><Icon name="close"/></button></div><b>{closing.instrument_symbol}</b><div className="mt-danger-note"><strong>Submit market exit order?</strong><p>A MARKET exit order will be sent to Kite. The trade remains open until broker reconciliation confirms the exit.</p></div><div className="mt-dialog-actions"><button className="mt-secondary" onClick={() => setClosing(null)}>Cancel</button><button className="mt-danger" disabled={busy} onClick={exitLive}>{busy ? 'Submitting…' : 'Confirm Exit'}</button></div></section></div>}
  </div>;
}
