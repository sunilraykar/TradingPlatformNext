import React, { useCallback, useEffect, useMemo, useState } from 'react';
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

function BlastPanel() {
  const [records, setRecords] = useState([]);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [fetchedAt, setFetchedAt] = useState(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const payload = await requestToday();
      // Never retain stale or cached rows when today's request returns no records.
      setRecords(Array.isArray(payload.records) ? payload.records : []);
      setFetchedAt(new Date());
    } catch (err) {
      setRecords([]);
      setFetchedAt(null);
      setError(err.message || 'Unable to load IDaddy Blast.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const visibleRecords = useMemo(() => {
    const needle = query.trim().toUpperCase();
    if (!needle) return records;
    return records.filter((row) => String(row.symbol || '').toUpperCase().includes(needle));
  }, [records, query]);

  return (
    <section className="blast-panel">
      <div className="blast-toolbar">
        <div className="blast-title">
          <span>APIPLATFORM · IDADDY BLAST</span>
          <h2>IDaddy Blast</h2>
        </div>
        <div className="blast-actions">
          <input
            type="search"
            aria-label="Search Blast symbols"
            placeholder="Search symbol here…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <span className="blast-fetch-meta">
            {error ? 'Data unavailable' : fetchedAt ? 'Fetched ' + fetchedAt.toLocaleTimeString('en-IN') : loading ? 'Fetching today’s records…' : ''}
          </span>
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
              {visibleRecords.map((row, index) => (
                <tr key={String(row.symbol || 'record') + '-' + index}>
                  <td className="blast-symbol">{row.symbol || '—'}</td>
                  <td>{display(row.totalVolume, 0)}</td>
                  <td>{row.strikeDifference || '—'}</td>
                  <td>{display(row.callRating, 0)}</td>
                  <td>{display(row.callEntry2)}</td>
                  <td>{display(row.callEntry1)}</td>
                  <td className="blast-cmp">{display(row.priceS)}</td>
                  <td>{display(row.putEntry1)}</td>
                  <td>{display(row.putEntry2)}</td>
                  <td>{display(row.putRating, 0)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {/* An empty response intentionally renders no table, placeholder, or empty-state message. */}
    </section>
  );
}

export default BlastPanel;
