import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import './BlastPanel.css';

const API = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');

async function requestToday() {
  const response = await fetch(API + '/api/v1/apiplatform/blast/today', {
    headers: { Accept: 'application/json' },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof payload.detail === 'string' ? payload.detail : 'Unable to load IDaddy Blast.');
  }
  return payload;
}

function numeric(value) {
  if (value === null || value === undefined || value === '') return null;
  const parsed = Number(String(value).replace(/,/g, '').trim());
  return Number.isFinite(parsed) ? parsed : null;
}

function display(value, digits = 2) {
  if (value === null || value === undefined || value === '' || String(value).toLowerCase() === 'null') return '—';
  const parsed = numeric(value);
  return parsed === null ? String(value) : parsed.toLocaleString('en-IN', { maximumFractionDigits: digits });
}

function nearestEntry(row) {
  const cmp = numeric(row.priceS);
  const c1 = numeric(row.callEntry1);
  const p1 = numeric(row.putEntry1);
  if (cmp === null || c1 === null || p1 === null) return null;
  const c1Distance = Math.abs(cmp - c1);
  const p1Distance = Math.abs(cmp - p1);
  if (c1Distance === p1Distance) return null;
  return c1Distance < p1Distance ? 'C1' : 'P1';
}

function displayMarketDirection(value, symbol) {
  if (!value) return '—';
  const escapedSymbol = String(symbol || '').trim().replace(/[.*+?^${}()|[\]\\]/g, '\\function nearestEntry(row) {
  const cmp = numeric(row.priceS);
  const c1 = numeric(row.callEntry1);
  const p1 = numeric(row.putEntry1);
  if (cmp === null || c1 === null || p1 === null) return null;
  const c1Distance = Math.abs(cmp - c1);
  const p1Distance = Math.abs(cmp - p1);
  if (c1Distance === p1Distance) return null;
  return c1Distance < p1Distance ? 'C1' : 'P1';
}
');
  if (!escapedSymbol) return String(value);

  return String(value)
    .replace(new RegExp(escapedSymbol, 'gi'), '')
    .replace(/\s*([:|,;/–—-])\s*/g, ' ')
    .replace(/\s+/g, ' ')
    .trim() || '—';
}

function BlastPanel({ onSymbolSelect }) {
  const [marketDirections, setMarketDirections] = useState({});

  const [records, setRecords] = useState([]);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [fetchedAt, setFetchedAt] = useState(null);
  const inFlight = useRef(false);

  const blastSymbols = useMemo(
    () => [...new Set(records.map((row) => String(row.symbol || '').trim().toUpperCase()).filter(Boolean))],
    [records],
  );

  const blastSymbolKey = blastSymbols.join('|');

  useEffect(() => {
    const symbols = blastSymbolKey ? blastSymbolKey.split('|') : [];
    if (!symbols.length) return undefined;
    let active = true;
    const loadDirections = async () => {
      await Promise.all(symbols.map(async (symbol) => {
        try {
          const response = await fetch(
            API + '/api/v1/apiplatform/option-chain/market-direction?symbol=' + encodeURIComponent(symbol),
            { headers: { Accept: 'application/json' } },
          );
          if (!response.ok) throw new Error('Market direction request failed.');
          const payload = await response.json();
          if (active) {
            setMarketDirections((current) => ({
              ...current,
              [symbol]: payload.marketDirection || 'Unavailable',
            }));
          }
        } catch {
          if (active) setMarketDirections((current) => ({ ...current, [symbol]: 'Unavailable' }));
        }
      }));
    };
    loadDirections();
    const timer = window.setInterval(loadDirections, 30000);
    return () => { active = false; window.clearInterval(timer); };
  }, [blastSymbolKey]);

  const refresh = useCallback(async (silent = false) => {
    if (inFlight.current) return;
    inFlight.current = true;
    if (!silent) setLoading(true);
    setError('');
    try {
      const payload = await requestToday();
      setRecords(Array.isArray(payload.records) ? payload.records : []);
      setFetchedAt(payload.updated_at ? new Date(payload.updated_at) : new Date());
      if (payload.last_error) setError('Backend refresh issue: ' + payload.last_error);
    } catch (err) {
      setError(err.message || 'Unable to load IDaddy Blast.');
    } finally {
      inFlight.current = false;
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(() => refresh(true), 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const visibleRecords = useMemo(() => {
    const needle = query.trim().toUpperCase();
    if (!needle) return records;
    return records.filter((row) => String(row.symbol || '').toUpperCase().includes(needle));
  }, [records, query]);

  return (
    <section className="blast-panel">
      <div className="blast-toolbar">
        <div className="blast-actions">
          <input
            type="search"
            aria-label="Search Blast symbols"
            placeholder="Search symbol here…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <button type="button" className="blast-refresh" onClick={refresh} disabled={loading}>
            {loading ? 'Loading…' : '↻ Refresh'}
          </button>
        </div>
      </div>

      {error && <div className="blast-error" role="alert">{error}</div>}

      {records.length > 0 && (
        <div className="blast-table-scroll">
          <table className="blast-table">
            <thead>
              <tr>
                <th>Symbol</th>
                <th>Market Direction</th>
                <th>Volume</th>
                <th>PV</th>
                <th className="blast-bullish-heading">Bullish Risk</th>
                <th className="blast-bullish-heading">C2</th>
                <th className="blast-bullish-heading">C1</th>
                <th>CMP</th>
                <th className="blast-bearish-heading">P1</th>
                <th className="blast-bearish-heading">P2</th>
                <th className="blast-bearish-heading">Bearish Risk</th>
              </tr>
            </thead>
            <tbody>
              {visibleRecords.map((row, index) => {
                const closest = nearestEntry(row);
                return (
                <tr key={String(row.symbol || 'record') + '-' + index}>
                  <td className="blast-symbol"><button type="button" className="blast-symbol-link" onClick={() => onSymbolSelect?.(row.symbol)} disabled={!row.symbol} title={row.symbol ? `Open ${row.symbol} option chain` : "Symbol unavailable"}>{row.symbol || '—'}</button></td>
                  <td className="blast-market-direction">{displayMarketDirection(marketDirections[String(row.symbol || '').trim().toUpperCase()], row.symbol)}</td>
                  <td>{display(row.totalVolume, 0)}</td>
                  <td>{row.strikeDifference || '—'}</td>
                  <td>{display(row.callRating, 0)}</td>
                  <td>{display(row.callEntry2)}</td>
                  <td><span className={closest === 'C1' ? 'blast-nearest-entry' : ''}>{display(row.callEntry1)}</span></td>
                  <td className="blast-cmp">{display(row.priceS)}</td>
                  <td><span className={closest === 'P1' ? 'blast-nearest-entry' : ''}>{display(row.putEntry1)}</span></td>
                  <td>{display(row.putEntry2)}</td>
                  <td>{display(row.putRating, 0)}</td>
                </tr>
              );})}
            </tbody>
          </table>
        </div>
      )}
      {/* An empty response intentionally renders no table, placeholder, or empty-state message. */}
    </section>
  );
}

export default BlastPanel;
