import React, { useCallback, useEffect, useMemo, useState } from 'react';

const SECTIONS = ['Overview', 'Opportunities', 'Orders', 'Holdings', 'SIP Settings'];
const money = (value) => value === null || value === undefined || value === '' || !Number.isFinite(Number(value))
  ? '—' : Number(value).toLocaleString('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 });
const qty = (value) => value === null || value === undefined ? '—' : Number(value).toLocaleString('en-IN');

export default function SwingAccumulation({ api }) {
  const [section, setSection] = useState('Overview');
  const [data, setData] = useState({ settings: {}, opportunities: [], orders: [] });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [symbol, setSymbol] = useState('');
  const [sipMode, setSipMode] = useState('AMOUNT');
  const [sipValue, setSipValue] = useState('');
  const [sipEnabled, setSipEnabled] = useState(true);
  const [optionChainSymbols, setOptionChainSymbols] = useState([]);
  const [symbolFocused, setSymbolFocused] = useState(false);
  const [editingSymbol, setEditingSymbol] = useState('');

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const result = await api('/accumulation/dashboard');
      setData(result);
      setError('');
    } catch (err) {
      setError(err.message || 'Unable to load Swing Holdings Accumulation.');
    } finally {
      setLoading(false);
    }
  }, [api]);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    let active = true;
    api('/apiplatform/option-chain/symbols').then((result) => {
      if (!active) return;
      const symbols = Array.isArray(result.symbols) ? result.symbols : [];
      setOptionChainSymbols([...new Set(symbols.map((item) => String(item?.symbol || '').trim().toUpperCase()).filter(Boolean))].sort());
    }).catch((err) => {
      if (active) {
        setOptionChainSymbols([]);
        setError(err.message || 'Unable to load Option Chain symbols.');
      }
    });
    return () => { active = false; };
  }, [api]);

  const settings = data.settings || {};
  const opportunities = data.opportunities || [];
  const orders = data.orders || [];
  const configuredSymbols = useMemo(() => Object.keys(settings)
    .filter((key) => key.startsWith('symbol.'))
    .map((key) => ({ symbol: key.slice(7), ...settings[key] })), [settings]);
  const symbolSuggestions = useMemo(() => {
    const query = symbol.trim().toUpperCase();
    return query.length >= 3 ? optionChainSymbols.filter((item) => item.startsWith(query)).slice(0, 12) : [];
  }, [optionChainSymbols, symbol]);
  const active = opportunities.filter((row) => !['COMPLETE', 'ORDER_REJECTED', 'ORDER_CANCELLED'].includes(row.state));
  const confirmed = opportunities.filter((row) => row.state === 'CONFIRMED' || row.state === 'ORDER_SUBMITTED' || row.state === 'ORDER_PENDING' || row.state === 'COMPLETE');
  const invested = orders.reduce((sum, row) => sum + (Number(row.average_price || 0) * Number(row.quantity || 0)), 0);

  const saveGlobal = async (patch) => {
    setSaving(true);
    setError('');
    try {
      const csrf = document.cookie.split(';').map((item) => item.trim()).find((item) => item.startsWith('tp_csrf='))?.slice('tp_csrf='.length) || '';
      await api('/accumulation/settings', { method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': decodeURIComponent(csrf) }, body: JSON.stringify(patch) });
      await refresh();
    } catch (err) {
      setError(err.message || 'Unable to save accumulation settings.');
    } finally {
      setSaving(false);
    }
  };

  const saveSymbol = async (event) => {
    event.preventDefault();
    const normalized = symbol.trim().toUpperCase();
    if (!normalized || !(Number(sipValue) > 0)) return;
    if (editingSymbol && normalized !== editingSymbol) { setError('Cancel editing before selecting a different symbol.'); return; }
    setSaving(true);
    setError('');
    try {
      const csrf = document.cookie.split(';').map((item) => item.trim()).find((item) => item.startsWith('tp_csrf='))?.slice('tp_csrf='.length) || '';
      await api('/accumulation/symbols/' + encodeURIComponent(normalized), {
        method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': decodeURIComponent(csrf) },
        body: JSON.stringify({ enabled: sipEnabled, mode: sipMode, value: Number(sipValue) }),
      });
      setSymbol('');
      setSipValue('');
      setEditingSymbol('');
      await refresh();
    } catch (err) {
      setError(err.message || 'Unable to save symbol SIP settings.');
    } finally {
      setSaving(false);
    }
  };


  const editSymbol = (item) => {
    setSymbol(item.symbol);
    setSipMode(item.mode === 'QUANTITY' ? 'QUANTITY' : 'AMOUNT');
    setSipValue(String(item.value ?? ''));
    setSipEnabled(Boolean(item.enabled));
    setEditingSymbol(item.symbol);
    setSymbolFocused(false);
    setSection('SIP Settings');
  };

  const cancelEditSymbol = () => {
    setEditingSymbol('');
    setSymbol('');
    setSipMode('AMOUNT');
    setSipValue('');
    setSipEnabled(true);
  };

  const deleteSymbol = async (item) => {
    if (!window.confirm('Delete SIP configuration for ' + item.symbol + '? This will not delete any Kite holding or order.')) return;
    setSaving(true);
    setError('');
    try {
      const csrf = document.cookie.split(';').map((entry) => entry.trim()).find((entry) => entry.startsWith('tp_csrf='))?.slice('tp_csrf='.length) || '';
      await api('/accumulation/symbols/' + encodeURIComponent(item.symbol), {
        method: 'DELETE',
        headers: { 'X-CSRF-Token': decodeURIComponent(csrf) },
      });
      if (editingSymbol === item.symbol) cancelEditSymbol();
      await refresh();
    } catch (err) {
      setError(err.message || 'Unable to delete symbol SIP configuration.');
    } finally {
      setSaving(false);
    }
  };

  const armLive = () => {
    if (!window.confirm('This enables automatic LIVE Kite CNC BUY orders after Support reclaim and all validations. Continue?')) return;
    if (window.prompt('Type ENABLE LIVE ACCUMULATION to arm live execution:') !== 'ENABLE LIVE ACCUMULATION') return;
    saveGlobal({ enabled: true, liveArmed: true, paused: false, confirmation_text: 'ENABLE LIVE ACCUMULATION' });
  };

  const pause = () => saveGlobal({ paused: true, liveArmed: false });

  return <main className="app-shell swing-accumulation-shell">
    <section className="control-panel">
      <div>
        <div className="eyebrow">KITE TRADING / SWING STRATEGY</div>
        <h1 style={{ margin: '4px 0' }}>Swing Holdings Accumulation</h1>
        <div className="kite-data-subtitle">Bullish Swing records · Support breakdown · Reclaim confirmation · CNC delivery</div>
      </div>
      <div className="autotrend-refresh-meta">
        <span>Engine <strong>{settings.paused ? 'Paused' : settings.enabled ? (settings.liveArmed ? 'Live Armed' : 'Enabled · Not Armed') : 'Disabled'}</strong></span>
        <span>Refresh <strong>5 sec</strong></span>
        <button type="button" className="button secondary" onClick={refresh} disabled={loading}>{loading ? 'Refreshing…' : '↻ Refresh'}</button>
      </div>
    </section>

    <nav className="kite-tabs" aria-label="Swing Holdings Accumulation sections">
      {SECTIONS.map((item) => <button key={item} type="button" className={section === item ? 'active' : ''} onClick={() => setSection(item)}>{item}</button>)}
    </nav>

    {error && <div className="error-banner" role="alert"><strong>Accumulation issue</strong><span>{error}</span></div>}
    {loading && !data.updated_at && <div className="kite-data-empty">Loading accumulation data…</div>}

    {section === 'Overview' && <>
      <div className="kite-account-summary">
        <div className="kite-account-stat"><span>Total Opportunities</span><strong>{opportunities.length}</strong></div>
        <div className="kite-account-stat"><span>Active Opportunities</span><strong>{active.length}</strong></div>
        <div className="kite-account-stat"><span>Confirmed</span><strong>{confirmed.length}</strong></div>
        <div className="kite-account-stat"><span>Orders</span><strong>{orders.length}</strong></div>
        <div className="kite-account-stat"><span>Order Value</span><strong>{money(invested)}</strong></div>
        <div className="kite-account-stat"><span>Engine Status</span><strong>{settings.paused ? 'Paused' : settings.liveArmed ? 'LIVE' : 'OFF'}</strong></div>
      </div>
      <section className="panel" style={{ marginTop: 16 }}>
        <div className="panel-header"><div><h2>Accumulation Workflow</h2><div className="kite-data-subtitle">Bullish records only. Holdings lookup is gated by a matched trigger.</div></div></div>
        <div className="kite-segment-grid">
          {[
            ['01', 'Bullish Swing Records', 'Read the bullish records from the existing Swing feed. Bearish records are ignored.'],
            ['02', 'Trigger A / Trigger B', 'Breakdown status OR CMP at/below Support creates an opportunity.'],
            ['03', 'Kite Holdings Lookup', 'Only after a trigger matches, verify that the symbol is already held.'],
            ['04', 'Support Reclaim', 'CMP must recover above the original broken Support level.'],
            ['05', 'Validation & CNC BUY', 'Validate SIP, quote, funds, limits and duplicate orders before execution.'],
          ].map(([number, title, description]) => <article className="kite-segment-card" key={number}>
            <div className="eyebrow">{number}</div><h3>{title}</h3><p className="kite-data-subtitle">{description}</p>
          </article>)}
        </div>
      </section>
      <section className="panel" style={{ marginTop: 16 }}>
        <div className="panel-header"><div><h2>Execution Controls</h2><div className="kite-data-subtitle">Live execution is disarmed by default. Daily limits are mandatory before an order can be placed.</div></div></div>
        <div className="actions">
          <button type="button" className="button secondary" disabled={saving} onClick={() => {
            const investment = window.prompt('Maximum total accumulation investment per day (₹):', String(settings.maxDailyInvestment || ''));
            if (investment === null) return;
            const quantity = window.prompt('Maximum total accumulation quantity per day:', String(settings.maxDailyQuantity || ''));
            if (quantity === null) return;
            saveGlobal({ maxDailyInvestment: Number(investment), maxDailyQuantity: Number(quantity) });
          }}>Set Daily Limits</button>
          {!settings.liveArmed && <button type="button" className="button primary" disabled={saving} onClick={armLive}>Enable Live Accumulation</button>}
          {settings.liveArmed && <button type="button" className="button danger" disabled={saving} onClick={pause}>Pause / Disarm</button>}
          {settings.paused && <button type="button" className="button secondary" disabled={saving} onClick={() => saveGlobal({ paused: false })}>Resume Monitoring</button>}
        </div>
      </section>
    </>}

    {section === 'Opportunities' && <section className="panel">
      <div className="panel-header"><div><h2>Accumulation Opportunities</h2><div className="kite-data-subtitle">Original Support is retained for reclaim confirmation.</div></div></div>
      <div className="table-wrap"><table><thead><tr><th>Symbol</th><th>Trigger</th><th>Support</th><th>CMP</th><th>Holding Qty</th><th>Avg. Price</th><th>SIP</th><th>Status</th><th>Updated</th></tr></thead>
        <tbody>{opportunities.map((row) => <tr key={row.id}><td><strong>{row.symbol}</strong></td><td>{row.trigger_type}</td><td>{numberCell(row.support_price)}</td><td>{numberCell(row.current_price)}</td><td>{qty(row.holding_quantity)}</td><td>{numberCell(row.holding_average_price)}</td><td>{row.sip_mode ? row.sip_mode + ' · ' + numberCell(row.sip_value) : 'Not configured'}</td><td><span className="signal-tag">{row.state}</span></td><td>{row.updated_at ? new Date(row.updated_at).toLocaleString('en-IN') : '—'}</td></tr>)}
        {!opportunities.length && <tr><td colSpan="9" className="empty-cell">No accumulation opportunities yet.</td></tr>}</tbody></table></div>
    </section>}

    {section === 'Orders' && <section className="panel">
      <div className="panel-header"><div><h2>Accumulation Orders</h2><div className="kite-data-subtitle">Kite CNC BUY order events and reconciliation status.</div></div></div>
      <div className="table-wrap"><table><thead><tr><th>Time</th><th>Symbol</th><th>Order ID</th><th>Status</th><th>Quantity</th><th>Average Price</th><th>Message</th></tr></thead>
        <tbody>{orders.map((row) => <tr key={row.id}><td>{row.created_at ? new Date(row.created_at).toLocaleString('en-IN') : '—'}</td><td>{row.symbol}</td><td>{row.order_id || '—'}</td><td>{row.status}</td><td>{qty(row.quantity)}</td><td>{numberCell(row.average_price)}</td><td>{row.message || '—'}</td></tr>)}
        {!orders.length && <tr><td colSpan="7" className="empty-cell">No accumulation orders submitted.</td></tr>}</tbody></table></div>
    </section>}

    {section === 'Holdings' && <section className="panel">
      <div className="panel-header"><div><h2>Eligible Holdings</h2><div className="kite-data-subtitle">Only holdings matched after a Bullish trigger are listed here.</div></div></div>
      <div className="table-wrap"><table><thead><tr><th>Symbol</th><th>Holding Qty</th><th>Average Price</th><th>Support</th><th>Latest CMP</th><th>Accumulation Status</th><th>Order Qty</th><th>Order Avg.</th></tr></thead>
        <tbody>{opportunities.filter((row) => Number(row.holding_quantity) > 0).map((row) => <tr key={row.id}><td><strong>{row.symbol}</strong></td><td>{qty(row.holding_quantity)}</td><td>{numberCell(row.holding_average_price)}</td><td>{numberCell(row.support_price)}</td><td>{numberCell(row.current_price)}</td><td>{row.state}</td><td>{qty(row.order_quantity)}</td><td>{numberCell(row.order_average_price)}</td></tr>)}
        {!opportunities.some((row) => Number(row.holding_quantity) > 0) && <tr><td colSpan="8" className="empty-cell">No trigger-qualified existing holdings.</td></tr>}</tbody></table></div>
    </section>}

    {section === 'SIP Settings' && <section className="panel">
      <div className="panel-header"><div><h2>Symbol-level SIP Configuration</h2><div className="kite-data-subtitle">Choose fixed investment amount or fixed quantity for each held symbol.</div></div></div>
      <form className="formgrid" onSubmit={saveSymbol}>
        <label className="accumulation-symbol-field">Symbol<div className="accumulation-symbol-autocomplete"><input value={symbol} disabled={Boolean(editingSymbol)} onFocus={() => setSymbolFocused(true)} onBlur={() => window.setTimeout(() => setSymbolFocused(false), 120)} onChange={(event) => setSymbol(event.target.value.toUpperCase())} placeholder="Type first 3 letters…" autoComplete="off" required aria-autocomplete="list" aria-expanded={symbolFocused && symbolSuggestions.length > 0} /></div>{symbolFocused && !editingSymbol && symbol.trim().length >= 3 && <div className="accumulation-symbol-suggestions" role="listbox">{symbolSuggestions.length ? symbolSuggestions.map((item) => <button type="button" key={item} role="option" onMouseDown={(event) => event.preventDefault()} onClick={() => { setSymbol(item); setSymbolFocused(false); }}>{item}</button>) : <span>No matching Option Chain symbols</span>}</div>}</label>
        <label>SIP Method<select value={sipMode} onChange={(event) => setSipMode(event.target.value)}><option value="AMOUNT">Fixed Investment Amount (₹)</option><option value="QUANTITY">Fixed Quantity</option></select></label>
        <label>{sipMode === 'AMOUNT' ? 'Investment Amount (₹)' : 'Quantity'}<input type="number" min="1" step={sipMode === 'AMOUNT' ? '100' : '1'} value={sipValue} onChange={(event) => setSipValue(event.target.value)} required /></label>
        <label className="checkbox-label"><span>Accumulation Enabled</span><input type="checkbox" checked={sipEnabled} onChange={(event) => setSipEnabled(event.target.checked)} /></label>
        <div className="actions"><button type="submit" className="button primary" disabled={saving}>{saving ? 'Saving…' : editingSymbol ? 'Update Symbol SIP' : 'Save Symbol SIP'}</button>{editingSymbol && <button type="button" className="button secondary" disabled={saving} onClick={cancelEditSymbol}>Cancel Edit</button>}</div>
      </form>
      <div className="table-wrap" style={{ marginTop: 16 }}><table><thead><tr><th>Symbol</th><th>Method</th><th>Value</th><th>Enabled</th><th>Actions</th></tr></thead>
        <tbody>{configuredSymbols.map((item) => <tr key={item.symbol}><td><strong>{item.symbol}</strong></td><td>{item.mode}</td><td>{numberCell(item.value)}</td><td>{item.enabled ? 'Yes' : 'No'}</td><td><button type="button" className="button secondary" disabled={saving} onClick={() => editSymbol(item)}>Edit</button> <button type="button" className="button danger" disabled={saving} onClick={() => deleteSymbol(item)}>Delete</button></td></tr>)}
        {!configuredSymbols.length && <tr><td colSpan="5" className="empty-cell">No symbol SIP configurations saved.</td></tr>}</tbody></table></div>
    </section>}
  </main>;
}

function numberCell(value) {
  return value === null || value === undefined || value === '' ? '—' : Number(value).toLocaleString('en-IN', { maximumFractionDigits: 2 });
}
