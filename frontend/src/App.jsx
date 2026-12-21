import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import TradeTerminal from './TradeTerminal.jsx';
import LtpOptionChainDashboard from './LtpOptionChainDashboard.jsx';
import PnlCalendar from './PnlCalendar.jsx';
import SwingAccumulation from './SwingAccumulation.jsx';
import Sessions from './auth/Sessions.jsx';
import UserAccess from './auth/UserAccess.jsx';

const API = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');
const DEFAULT_INDICES = ['NIFTY', 'BANKNIFTY', 'FINNIFTY', 'SENSEX'];
const INDEX_LABELS = {
  nifty: 'NIFTY',
  banknifty: 'BANKNIFTY',
  finnifty: 'FINNIFTY',
  midcpnifty: 'MIDCPNIFTY',
  sensex: 'SENSEX',
  bankex: 'BANKEX',
};

function isAutoTrenderMarketWindowOpen(now = new Date()) {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(now);
  const values = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
  const minutesSinceMidnight = Number(values.hour) * 60 + Number(values.minute);
  return minutesSinceMidnight >= 9 * 60 + 30;
}

async function api(path, options = {}) {
  const response = await fetch(`${API}/api/v1${path}`, {
    ...options,
    headers: { Accept: 'application/json', ...(options.headers || {}) },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof payload.detail === 'string' ? payload.detail : `Request failed (${response.status})`;
    const kiteAuthenticationFailure = path.startsWith('/kite/') &&
      /kite session is not configured|tokenexception|access[_ ]?token|session expired|invalid session|unauthori[sz]ed|incorrect api[_ ]?key/i.test(detail);
    throw new Error(kiteAuthenticationFailure ? 'Please relogin to Kite.' : detail);
  }
  return payload;
}

function scalarValue(value) {
  if (value === null || value === undefined || value === '') return null;
  if (typeof value !== 'object') return value;
  for (const key of ['value', 'price', 'ltp', 'close', 'current', 'amount', 'number', 'type']) {
    const candidate = value[key];
    if (candidate !== null && candidate !== undefined && candidate !== '' && typeof candidate !== 'object') {
      return candidate;
    }
  }
  return null;
}

function number(value, digits = 2) {
  const scalar = scalarValue(value);
  if (scalar === null) return '—';
  const n = Number(scalar);
  return Number.isFinite(n) ? n.toLocaleString('en-IN', { maximumFractionDigits: digits }) : String(scalar);
}

function timeLabel(value) {
  if (value === null || value === undefined) return '';
  const raw = String(value);
  if (/^\d{3,4}$/.test(raw)) return `${raw.padStart(4, '0').slice(0, 2)}:${raw.slice(-2)}`;
  return raw;
}

function displayValue(value) {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value !== 'object') return String(value);
  for (const key of ['type', 'label', 'name', 'value', 'status', 'signal', 'text', 'price', 'ltp', 'close']) {
    const candidate = value[key];
    if (candidate !== null && candidate !== undefined && candidate !== '' && typeof candidate !== 'object') {
      return String(candidate);
    }
  }
  return '—';
}

function numericValue(value) {
  const scalar = scalarValue(value);
  if (scalar === null || scalar === '') return null;
  // AutoTrender sends Indian-formatted numeric strings such as "1,49,640"
  // and wraps fields like price, VWAP, PCR and diff in { value, colorCode }.
  // scalarValue unwraps the object; remove grouping commas before parsing.
  const normalized = String(scalar).replace(/,/g, '').replace(/%/g, '').trim();
  if (!normalized) return null;
  const parsed = Number(normalized);
  return Number.isFinite(parsed) ? parsed : null;
}

function signalValue(value) {
  if (value === null || value === undefined) return '';
  if (typeof value !== 'object') return String(value).trim().toUpperCase();
  for (const key of ['type', 'value', 'signal', 'label', 'status', 'name', 'text']) {
    const candidate = value[key];
    if (candidate !== null && candidate !== undefined && typeof candidate !== 'object' && candidate !== '') return String(candidate).trim().toUpperCase();
  }
  return '';
}

function recordTime(row) {
  return timeLabel(row.time ?? row.mtime ?? row.timestamp ?? row.dateTime ?? row.datetime ?? row.createdAt);
}

function buildIntradayRows(rows, settings = {}) {
  const strengthThreshold = Math.abs(numericValue(settings.callPutStrengthDiff) ?? 10);
  const bufferThreshold = Math.abs(numericValue(settings.vwapPriceDifferenceBuffer) ?? 0.1);
  const callPcrThreshold = numericValue(settings.callPcr) ?? 1;
  const putPcrThreshold = numericValue(settings.putPcr) ?? 1;

  return rows.map((row, index) => {
    const call = numericValue(row.call);
    const put = numericValue(row.put);
    const callMagnitude = call !== null ? Math.abs(call) : null;
    const putMagnitude = put !== null ? Math.abs(put) : null;
    const total = callMagnitude !== null && putMagnitude !== null ? callMagnitude + putMagnitude : null;
    const callStrength = total !== null && total !== 0 ? (callMagnitude / total) * 100 : null;
    const putStrength = total !== null && total !== 0 ? (putMagnitude / total) * 100 : null;
    // Positive difference means call strength is higher. Both directions use
    // the absolute configured threshold; VWAP/Option signals distinguish direction.
    const strengthDiff = callStrength !== null && putStrength !== null ? callStrength - putStrength : null;
    const price = numericValue(row.price ?? row.close ?? row.ltp);
    const vwap = numericValue(row.vWap ?? row.vwap);
    const buffer = price !== null && vwap !== null && price > 0 && vwap > 0 ? (Math.abs((price - vwap) / price) * 100) : null;
    const optionSignal = signalValue(row.optionSignal);
    const vwapSignal = signalValue(row.vWapSignal ?? row.vwapSignal);
    const pcr = numericValue(row.pcr);

    const strengthPass = strengthDiff !== null && Math.abs(strengthDiff) > strengthThreshold;
    // The configured buffer is a maximum absolute Price-VWAP percentage gap.
    const bufferPass = buffer !== null && Math.abs(buffer) <= bufferThreshold;
    const bullish = strengthPass && bufferPass && vwapSignal === 'BUY' && optionSignal === 'BUY' && pcr !== null && pcr > callPcrThreshold;
    const bearish = strengthPass && bufferPass && vwapSignal === 'SELL' && optionSignal === 'SELL' && pcr !== null && pcr < putPcrThreshold;
    const enter = bullish ? 'BUY' : bearish ? 'SELL' : 'WAIT';

    return { key: recordTime(row) + '-' + index, time: recordTime(row), call, put, diff: numericValue(row.diff), pcr, price, vwap, vwapSignal, optionSignal, callStrength, putStrength, strengthDiff, buffer, enter };
  });
}
function linePoints(series, width = 720, height = 220) {
  const values = series.map((point) => Number(point.value)).filter(Number.isFinite);
  if (!values.length) return '';
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  return series.map((point, i) => {
    const x = 12 + (i / Math.max(series.length - 1, 1)) * (width - 24);
    const y = height - 18 - ((Number(point.value) - min) / span) * (height - 36);
    return `${x},${y}`;
  }).join(' ');
}


function ApiplatformLevelBar({ levels = [], spotPrice = null }) {
  const byKey = new Map((Array.isArray(levels) ? levels : []).map((level) => [level.key, numericValue(level.value)]));
  const points = [
    { key: 'max-pain-lower', label: 'Max Pain (S)', color: '#174f91' },
    { key: 's2', label: 'S2', color: '#08758f' },
    { key: 's1', label: 'S1', color: '#167346' },
    { key: 'spot', label: 'SPOT', color: '#956500', spot: true },
    { key: 't1', label: 'T1', color: '#ad3042' },
    { key: 't2', label: 'T2', color: '#a94412' },
    { key: 'max-pain-upper', label: 'Max Pain (R)', color: '#71309a' },
  ].map((point) => ({ ...point, value: point.spot ? spotPrice : byKey.get(point.key) }))
    .filter((point) => point.value !== null && point.value !== undefined && Number.isFinite(Number(point.value)));
  if (points.length < 2) return <div style={{ minHeight: 64, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--muted, #8da0bb)', fontSize: 12 }}>Waiting for spot and APIPLATFORM support/resistance levels…</div>;
  const values = points.map((point) => Number(point.value));
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const position = (value) => 6 + ((Number(value) - min) / span) * 88;
  const format = (value) => Number(value).toLocaleString('en-IN', { maximumFractionDigits: 2 });
  return <div aria-label="Spot position relative to APIPLATFORM support and resistance levels" style={{ position: 'relative', height: 52, width: '100%', margin: '0', minWidth: 0 }}>
    <div style={{ position: 'absolute', left: '6%', right: '6%', top: 36, height: 4, borderRadius: 4, background: 'linear-gradient(90deg,#2584e8 0%,#27c77c 32%,#f4dc35 55%,#f38a3e 76%,#e84c62 100%)' }} />
    {points.map((point) => <div key={point.key} style={{ position: 'absolute', left: `${position(point.value)}%`, top: 0, transform: 'translateX(-50%)', width: 76, textAlign: 'center', zIndex: point.spot ? 2 : 1 }}>
      <div style={{ display: 'inline-flex', flexDirection: 'column', alignItems: 'center', padding: '2px 4px', minWidth: point.spot ? 66 : 58, borderRadius: 5, color: '#ffffff', background: point.color, border: '1px solid rgba(255,255,255,.28)', boxSizing: 'border-box', fontSize: 12, lineHeight: 1.15, fontWeight: 700, textShadow: '0 1px 1px rgba(0,0,0,.35)' }}>
        <strong>{point.label}</strong><strong style={{ fontSize: 12, fontWeight: 800 }}>{format(point.value)}</strong>
      </div>
      <span style={{ position: 'absolute', left: '50%', top: 31, transform: 'translate(-50%, 0)', display: 'block', width: point.spot ? 10 : 8, height: point.spot ? 10 : 8, borderRadius: '50%', background: point.color, border: '2px solid #f5f7fa', boxSizing: 'content-box' }} />
    </div>)}
  </div>;
}

function PriceVwapChart({ rows, levels = [], entryStartTime = '10:00', entryEndTime = '15:25', selectedTime = null, summary = null, enterValue = null, selectedContract = null, tradeAction = null, tradeFeedback = null, showHeading = false, compact = false, headingEyebrow = 'INTRADAY PRICE ACTION' }) {
  const [hoveredRow, setHoveredRow] = useState(null);
  const parseMinutes = (value) => {
    const raw = String(value || '').trim();
    const match = raw.match(/(?:^|\s)(\d{1,2}):(\d{2})(?:\s|$)/) || raw.match(/^(\d{1,2}):(\d{2})$/);
    if (!match) return null;
    return Number(match[1]) * 60 + Number(match[2]);
  };
  const sessionStart = 9 * 60 + 30;
  const sessionEnd = 15 * 60 + 30;
  // Plot chronologically from 09:30 to 15:30 regardless of API response order.
  const usable = rows
    .map((row) => ({ time: row.time, minutes: parseMinutes(row.time), price: row.price, vwap: row.vwap, pcr: row.pcr, buffer: row.buffer, strengthDiff: row.strengthDiff, callStrength: row.callStrength, putStrength: row.putStrength, enter: row.enter, optionSignal: row.optionSignal, vwapSignal: row.vwapSignal }))
    .filter((row) => row.minutes !== null && row.minutes >= sessionStart && row.minutes <= sessionEnd && (row.price !== null || row.vwap !== null))
    .sort((a, b) => a.minutes - b.minutes);
  const values = usable.flatMap((row) => [row.price, row.vwap]).filter((value) => value !== null && Number.isFinite(value));
  if (usable.length < 2 || !values.length) {
    return <div className="chart-empty">Waiting for market data. Updates begin at 9:30 AM.</div>;
  }
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const x = (minutes) => 12 + ((minutes - sessionStart) / (sessionEnd - sessionStart)) * 696;
  const y = (value) => 202 - ((value - min) / span) * 168;
  const formatPrice = (value) => Number(value).toLocaleString('en-IN', { maximumFractionDigits: 2 });
  const pathFor = (key) => usable.map((row) => row[key] === null ? null : `${x(row.minutes)},${y(row[key])}`).filter(Boolean).join(' ');
  const latest = usable[usable.length - 1];
  const displayed = (selectedTime && usable.find((row) => String(row.time).trim() === String(selectedTime).trim())) || latest;
  const callStrength = displayed.callStrength;
  const putStrength = displayed.putStrength;
  const side = callStrength == null || putStrength == null ? '—' : callStrength < putStrength ? 'BULLISH' : callStrength > putStrength ? 'BEARISH' : 'NEUTRAL';
  const sideColor = side === 'BULLISH' ? '#22c55e' : side === 'BEARISH' ? '#f87171' : 'var(--text, #e5edf8)';
  const summaryPrice = summary?.price ?? displayed.price;
  const indexChangeValue = numericValue(summary?.dayChangePercent ?? summary?.dayChangeAbsolute);
  const indexChangeDirection = indexChangeValue === null
    ? 'neutral'
    : indexChangeValue > 0
      ? 'positive'
      : 'negative';
  const gap = displayed.price !== null && displayed.vwap !== null ? displayed.price - displayed.vwap : null;
  const buffer = displayed.buffer ?? (displayed.price !== null && displayed.vwap !== null && displayed.vwap !== 0 ? ((displayed.price - displayed.vwap) / displayed.vwap) * 100 : null);
  const ticks = Array.from({ length: 13 }, (_, i) => sessionStart + i * 30);
  const formatHoverNumber = (value, digits = 2) => value === null || value === undefined || !Number.isFinite(Number(value)) ? '—' : Number(value).toLocaleString('en-IN', { minimumFractionDigits: 0, maximumFractionDigits: digits });
  const hoveredBuffer = hoveredRow?.price !== null && hoveredRow?.price !== undefined && hoveredRow?.vwap !== null && hoveredRow?.vwap !== undefined && hoveredRow.vwap !== 0 ? ((hoveredRow.price - hoveredRow.vwap) / hoveredRow.vwap) * 100 : null;
  const hoveredGap = hoveredRow?.price !== null && hoveredRow?.price !== undefined && hoveredRow?.vwap !== null && hoveredRow?.vwap !== undefined ? hoveredRow.price - hoveredRow.vwap : null;
  return <>
    <div className="price-vwap-top-metrics" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'nowrap', gap: '12px', width: '100%', boxSizing: 'border-box', margin: '2px 0 8px', padding: '6px 8px', border: 'none', borderRadius: '0', background: 'transparent' }} aria-label="Intraday price action and market summary">
      
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', flex: '1 1 auto', minWidth: 0 }}>
      <div style={{ minWidth: '110px', padding: '0 10px', textAlign: 'center' }}>
        <div style={{ color: 'var(--muted, #8da0bb)', fontSize: '12px' }}>Price</div>
        <strong className={'index-price-value ' + indexChangeDirection} style={{ display: 'block', marginTop: '4px', fontSize: '18px' }}>{formatHoverNumber(summaryPrice, 2)}</strong>
        {summary?.dayChangePercent != null && <strong className={indexChangeDirection} style={{ display: 'block', marginTop: '2px', fontSize: '12px' }}>{number(summary.dayChangePercent)}%{summary.dayChangeAbsolute == null ? '' : ` (${summary.dayChangeAbsolute > 0 ? '+' : ''}${number(summary.dayChangeAbsolute)})`}</strong>}
      </div>
      <div style={{ minWidth: '105px', padding: '0 10px', textAlign: 'center', borderLeft: '1px solid var(--border-color, #263449)' }}>
        <div style={{ color: 'var(--muted, #8da0bb)', fontSize: '12px' }}>Call Strength</div>
        <strong style={{ display: 'block', marginTop: '4px', fontSize: '18px', color: '#34d399' }}>{callStrength == null ? '—' : `${number(callStrength)}%`}</strong>
      </div>
      <div style={{ minWidth: '130px', padding: '0 18px', textAlign: 'center', borderLeft: '1px solid var(--border-color, #263449)' }}>
        <div style={{ color: 'var(--muted, #8da0bb)', fontSize: '12px' }}>Put Strength</div>
        <strong style={{ display: 'block', marginTop: '4px', fontSize: '18px', color: '#f87171' }}>{putStrength == null ? '—' : `${number(putStrength)}%`}</strong>
      </div>
      <div style={{ minWidth: '130px', padding: '0 18px', textAlign: 'center', borderLeft: '1px solid var(--border-color, #263449)' }}>
        <div style={{ color: 'var(--muted, #8da0bb)', fontSize: '12px' }}>Side</div>
        <strong style={{ display: 'block', marginTop: '4px', fontSize: '18px', color: sideColor }}>{side}</strong>
      </div>
      </div>
      {(selectedContract || enterValue !== null) && <div className="chart-contract-entry" style={{ display: 'flex', alignItems: 'stretch', gap: '10px', flex: '0 1 auto', minWidth: 0, marginLeft: 'auto', padding: '7px 10px', border: '1px solid #22c55e', borderRadius: '9px', background: 'var(--panel-bg, #111b2b)' }}>
        {selectedContract && <div className="chart-selected-contract" style={{ display: 'flex', flexDirection: 'column', justifyContent: 'center', minWidth: 0, paddingRight: '12px' }}>
          <span style={{ color: 'var(--muted, #8da0bb)', fontSize: '12px' }}>Selected Contract</span>
          <strong title={selectedContract.tradingsymbol} style={{ fontSize: '13px', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{selectedContract.tradingsymbol}</strong>
          <span style={{ color: 'var(--muted, #8da0bb)', fontSize: '12px', whiteSpace: 'nowrap' }}>ATM: {number(selectedContract.strike, 0)} · Expiry: {selectedContract.expiry || '—'}</span>
        </div>}
        {enterValue !== null && <div className="chart-enter-card" style={{ flex: '0 0 92px', marginLeft: 0 }}><span>Enter</span><strong className={'latest-enter ' + String(enterValue || 'wait').toLowerCase()}>{enterValue || '—'}</strong></div>}
      </div>}
    </div>
    <div className="chart-wrap price-vwap-wrap" onMouseLeave={() => setHoveredRow(null)}>
      <div className="chart-axis"><span>{number(max)}</span><span>{number((max + min) / 2)}</span><span>{number(min)}</span></div>
      <svg className="oi-chart price-vwap-chart" viewBox="0 0 720 220" role="img" aria-label="Intraday price and VWAP chart from 09:30 to 15:30" preserveAspectRatio="none">
        <line x1="12" x2="708" y1="34" y2="34" className="zero-line" />
        <line x1="12" x2="708" y1="118" y2="118" className="zero-line" />
        <line x1="12" x2="708" y1="202" y2="202" className="zero-line" />
        {[{ time: entryStartTime, label: 'Entry start', color: '#38bdf8' }, { time: entryEndTime, label: 'Entry cutoff', color: '#fbbf24' }].map((marker) => {
          const minutes = parseMinutes(marker.time);
          if (minutes === null || minutes < sessionStart || minutes > sessionEnd) return null;
          return <g key={marker.label}>
            <line x1={x(minutes)} x2={x(minutes)} y1="20" y2="202" stroke={marker.color} strokeWidth="1.5" strokeDasharray="3 4" />
            <text x={Math.min(704, Math.max(16, x(minutes) + 4))} y="14" fill={marker.color} fontSize="10">{marker.label} {marker.time}</text>
          </g>;
        })}
        <polyline points={pathFor('price')} className="price-line" />
        <polyline points={pathFor('vwap')} className="vwap-line" />
        {usable.map((row, i) => <g key={`${row.time}-${i}`} className="price-vwap-point" onMouseEnter={() => setHoveredRow(row)} onFocus={() => setHoveredRow(row)} tabIndex="0">
          <rect x={x(row.minutes) - 7} y="20" width="14" height="185" className="chart-hover-target" aria-label={`Show values for ${row.time}`} />
          {row.price !== null && <circle cx={x(row.minutes)} cy={y(row.price)} r="3.5" className="price-hover-dot" />}
          {row.vwap !== null && <circle cx={x(row.minutes)} cy={y(row.vwap)} r="3.5" className="vwap-hover-dot" />}
          {(row.enter === 'BUY' || row.enter === 'SELL') && (row.price !== null || row.vwap !== null) && <circle cx={x(row.minutes)} cy={y(row.price !== null ? row.price : row.vwap)} r="5" fill={row.enter === 'BUY' ? '#22c55e' : '#f87171'} stroke="#0b1020" strokeWidth="1.5">
            <title>{`${row.time} · ${row.enter} · VWAP ${row.vwapSignal || '—'} · Option ${row.optionSignal || '—'} · Price ${row.price ?? '—'}`}</title>
          </circle>}
        </g>)}
        {ticks.map((minutes) => <line key={minutes} x1={x(minutes)} x2={x(minutes)} y1="202" y2="207" className="time-tick" />)}
      </svg>
      {hoveredRow && <div className="price-vwap-tooltip" style={{ left: `${Math.max(16, Math.min(84, ((x(hoveredRow.minutes) - 12) / 696) * 100))}%` }}>
        <div className="price-vwap-tooltip-heading">{hoveredRow.time || 'Intraday values'}</div>
        <div><span>PCR</span><strong>{formatHoverNumber(hoveredRow.pcr, 2)}</strong></div>
        <div><span>CP Diff</span><strong className={hoveredRow.strengthDiff === null || hoveredRow.strengthDiff === undefined ? '' : hoveredRow.strengthDiff >= 0 ? 'positive' : 'negative'}>{hoveredRow.strengthDiff === null || hoveredRow.strengthDiff === undefined ? '—' : `${formatHoverNumber(hoveredRow.strengthDiff, 2)} pp`}</strong></div>
        <div><span>Price − VWAP</span><strong className={hoveredGap === null ? '' : hoveredGap >= 0 ? 'positive' : 'negative'}>{formatHoverNumber(hoveredGap, 2)}</strong></div>
        <div><span>Buffer</span><strong className={hoveredBuffer === null ? '' : hoveredBuffer >= 0 ? 'positive' : 'negative'}>{hoveredBuffer === null ? '—' : `${formatHoverNumber(hoveredBuffer, 3)}%`}</strong></div>
      </div>}
      <div className="chart-times price-vwap-times">{ticks.map((minutes) => <span key={minutes}>{`${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`}</span>)}</div>
    </div>
    <div className="legend price-vwap-legend"><span><i className="legend-price" /> Price</span><span><i className="legend-vwap" /> VWAP</span><span><i style={{ display: "inline-block", width: 18, borderTop: "2px dotted #38bdf8" }} /> Entry start</span><span><i style={{ display: "inline-block", width: 18, borderTop: "2px dotted #fbbf24" }} /> Entry cutoff</span><span><i style={{ display: "inline-block", width: 8, height: 8, borderRadius: "50%", background: "#22c55e" }} /> BUY</span><span><i style={{ display: "inline-block", width: 8, height: 8, borderRadius: "50%", background: "#f87171" }} /> SELL</span></div>
    <div className="price-vwap-bottom-actions" style={{ display: 'flex', alignItems: 'center', gap: '12px', marginTop: '12px', padding: '8px 10px', border: '1px solid var(--border-color, #263449)', borderRadius: '8px', background: 'var(--panel-bg, #111b2b)' }}>
    <div className="series-summary price-vwap-summary" style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', flex: '1 1 auto', minWidth: 0, flexWrap: 'wrap', gap: '8px', marginTop: 0, padding: '4px', border: 'none', borderRadius: 0, background: 'transparent' }} aria-label="BUY or SELL evaluation sequence">
      {[
        ['VWAP Signal', displayed.vwapSignal || '—'],
        ['Option Signal', displayed.optionSignal || '—'],
        ['PCR', formatHoverNumber(displayed.pcr, 2)],
        ['Strength Diff', displayed.strengthDiff == null ? '—' : formatHoverNumber(displayed.strengthDiff)],
        ['Price', formatHoverNumber(displayed.price)],
        ['VWAP', formatHoverNumber(displayed.vwap)],
        ['Buffer', displayed.buffer == null ? '—' : formatHoverNumber(displayed.buffer, 3) + '%'],
        ['Enter', displayed.enter || '—'],
      ].map(([label, value], index) => <React.Fragment key={label}>
        {index > 0 && <span aria-hidden="true" style={{ color: '#38bdf8', fontWeight: 700, fontSize: '18px' }}>→</span>}
        <span style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center', gap: '3px', minWidth: '72px' }}>
          <span style={{ color: 'var(--muted, #8da0bb)', fontSize: '12px' }}>{label}</span>
          <strong style={{ fontSize: '12px', color: label.includes('Signal') || label === 'Enter' ? (value === 'BUY' ? '#22c55e' : value === 'SELL' ? '#f87171' : 'var(--text, #e5edf8)') : 'var(--text, #e5edf8)' }}>{value}</strong>
        </span>
      </React.Fragment>)}
    </div>
    {tradeAction && <div className="price-vwap-trade-actions" style={{ display: 'flex', flex: '0 0 auto', alignItems: 'center', justifyContent: 'flex-end', gap: '10px' }}>
      {tradeFeedback && <div className="selected-contract-action-feedback" aria-live="polite">{tradeFeedback}</div>}
      <button type="button" className="button primary enter-autotrend-trade-button" onClick={tradeAction.onClick} disabled={tradeAction.disabled || tradeAction.loading}>{tradeAction.loading ? 'Entering…' : 'Enter Trade'}</button>
    </div>}
    </div>
  </>;
}


function AutoTrenderActiveTrades({ underlyings, selectedDate = null, splitLists = false }) {
  const [selectedTrade, setSelectedTrade] = useState(null);
  const underlyingKey = (Array.isArray(underlyings) ? underlyings : [underlyings])
    .map((value) => String(value || '').trim().toUpperCase()).filter(Boolean).join('|');
  const [trades, setTrades] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [terminal, setTerminal] = useState(null);
  const [streamState, setStreamState] = useState('connecting');

  const indiaDate = (value = new Date()) => new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
  }).format(value);

  useEffect(() => {
    let cancelled = false;
    let syncInFlight = false;
    let socket;
    let reconnectTimer;

    const selectedUnderlyings = underlyingKey ? underlyingKey.split('|') : [];
    const filterTrades = (items) => {
      const tradeDate = selectedDate || indiaDate();
      return (Array.isArray(items) ? items : [])
        .filter((trade) => ['OPEN', 'CLOSED'].includes(String(trade.status || 'OPEN').toUpperCase()))
        .filter((trade) => {
          const created = trade.created_at || trade.entry_time || trade.opened_at;
          return created && indiaDate(new Date(created)) === tradeDate;
        })
        .filter((trade) => selectedUnderlyings.length === 0 || selectedUnderlyings.includes(String(trade.underlying || '').trim().toUpperCase()))
        .sort((a, b) => new Date(b.created_at || b.entry_time || 0).getTime() - new Date(a.created_at || a.entry_time || 0).getTime());
    };

    const loadSnapshot = async (showError = true) => {
      if (syncInFlight || cancelled) return;
      syncInFlight = true;
      try {
        const payload = await api('/trades');
        if (cancelled) return;
        setTrades(filterTrades(payload?.trades));
        setTerminal(payload?.terminal || null);
        setError('');
      } catch (e) {
        if (!cancelled && showError) setError(e.message || 'Unable to load trade records.');
      } finally {
        syncInFlight = false;
        if (!cancelled) setLoading(false);
      }
    };

    const mergeTrade = (incoming, tradeId = incoming?.trade_id) => {
      if (!incoming || !tradeId || cancelled) return;
      setTrades((current) => {
        const index = current.findIndex((item) => item.trade_id === tradeId);
        const merged = index < 0
          ? [incoming, ...current]
          : current.map((item) => item.trade_id === tradeId ? { ...item, ...incoming } : item);
        return filterTrades(merged);
      });
    };

    const connect = () => {
      if (cancelled) return;
      const wsApi = API
        ? API.replace(/^https:/, 'wss:').replace(/^http:/, 'ws:')
        : `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}`;
      try {
        socket = new WebSocket(`${wsApi}/api/v1/trades/stream`);
      } catch (e) {
        setStreamState('disconnected');
        reconnectTimer = window.setTimeout(connect, 1500);
        return;
      }

      socket.onopen = () => {
        if (!cancelled) setStreamState('connected');
      };
      socket.onmessage = (event) => {
        let message;
        try { message = JSON.parse(event.data); } catch { return; }
        if (message.type === 'snapshot') {
          setTrades(filterTrades(message.trades));
          setTerminal(message.terminal || null);
          setError('');
          setLoading(false);
        } else if (message.type === 'trade_upsert' && message.trade) {
          if (message.terminal) setTerminal(message.terminal);
          mergeTrade(message.trade);
        } else if (message.type === 'trade_quote' && message.trade) {
          mergeTrade(message.trade, message.trade_id || message.trade.trade_id);
        } else if (message.type === 'trade_status') {
          setTerminal(message.terminal || null);
        }
      };
      socket.onclose = () => {
        if (cancelled) return;
        setStreamState('reconnecting');
        loadSnapshot(false);
        reconnectTimer = window.setTimeout(connect, 1500);
      };
      socket.onerror = () => socket.close();
    };

    // REST establishes the first view; WebSocket then delivers the same live
    // snapshots and incremental trade/quote events used by Trade Terminal.
    loadSnapshot();
    connect();

    return () => {
      cancelled = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      if (socket) {
        socket.onclose = null;
        socket.close();
      }
    };
  }, [underlyingKey, selectedDate]);

  const tradePnl = (trade) => {
    const terminalStatus = String(trade.status || '').toUpperCase() === 'CLOSED';
    const storedPnl = terminalStatus ? trade.realized_pnl : trade.unrealized_pnl;
    if (storedPnl !== null && storedPnl !== undefined && storedPnl !== '' && Number.isFinite(Number(storedPnl))) {
      return Number(storedPnl);
    }
    const entry = Number(trade.average_entry_price ?? trade.entry_price);
    const mark = Number(terminalStatus ? (trade.average_exit_price ?? trade.exit_price) : trade.last_price);
    const quantity = Number(terminalStatus ? trade.quantity : (trade.open_quantity ?? trade.quantity));
    if (!Number.isFinite(entry) || !Number.isFinite(mark) || !Number.isFinite(quantity)) return null;
    return (mark - entry) * quantity * (String(trade.direction || 'BUY').toUpperCase() === 'SELL' ? -1 : 1);
  };
  const formatPnl = (value) => value === null
    ? '—'
    : value.toLocaleString('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: 'exceptZero' });

  const cacheUnavailable = !trades.length && !loading && terminal?.cached_trades === 0 && terminal?.persistence_degraded;
  const dateHeading = selectedDate ? new Date(selectedDate + 'T12:00:00').toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }) : 'Today';
  const renderPanel = (status, title) => {
    const items = trades.filter((trade) => status === 'ALL' ? ['OPEN', 'CLOSED'].includes(String(trade.status || 'OPEN').toUpperCase()) : String(trade.status || 'OPEN').toUpperCase() === status);
    const totalPnl = items.reduce((total, trade) => {
      const value = tradePnl(trade);
      return value === null ? total : total + value;
    }, 0);
    return <aside className="panel autotrend-active-trades" key={status} aria-label={dateHeading + ' ' + title.toLowerCase() + ' trades'}>
      <div className="autotrend-active-trades-heading">
        <div><div className="eyebrow">{dateHeading.toUpperCase()} · {title.toUpperCase()}</div><h3>{title} Trades</h3></div>
        <div className="autotrend-trade-panel-totals">
          <span className="autotrend-active-trades-count">{items.length}</span>
          <span className={`autotrend-trade-total-pnl ${totalPnl >= 0 ? 'positive' : 'negative'}`}>Total P&amp;L: {formatPnl(totalPnl)}</span>
        </div>
      </div>
      {error && <div className="autotrend-active-trades-error">{error}</div>}
      {cacheUnavailable && <div className="autotrend-active-trades-error">Trade history could not be loaded from the database. Check backend database connectivity.</div>}
      <div className="autotrend-active-trades-list">
        <table className="autotrend-trades-table">
          <thead><tr><th>Symbol</th><th>Entry</th><th>LTP</th><th>Target</th><th>P&amp;L</th><th>Status</th></tr></thead>
          <tbody>
            {items.map((trade) => {
              const pnl = tradePnl(trade);
              const ltp = trade.last_price ?? trade.exit_price ?? trade.average_exit_price;
              return <tr key={trade.trade_id}>
                <td title={trade.instrument_symbol || trade.underlying}><button type="button" className="autotrend-trade-symbol-link" onClick={() => setSelectedTrade(trade)}>{trade.instrument_symbol || trade.underlying || '—'}</button></td>
                <td>{number(trade.average_entry_price ?? trade.entry_price)}</td>
                <td>{number(ltp)}</td>
                <td>{number(trade.target)}</td>
                <td className={pnl === null ? '' : pnl > 0 ? 'positive' : pnl < 0 ? 'negative' : ''}>{formatPnl(pnl)}</td>
                <td className={`autotrend-trade-status ${String(trade.status || 'OPEN').toLowerCase()}`}>{String(trade.status || 'OPEN').toUpperCase()}</td>
              </tr>;
            })}
            {!items.length && !loading && !error && !cacheUnavailable && <tr><td colSpan="6" className="autotrend-trades-empty">No {title.toLowerCase()} trades for this date.</td></tr>}
            {!items.length && loading && <tr><td colSpan="5" className="autotrend-trades-empty">Loading trades…</td></tr>}
          </tbody>
        </table>
      </div>
    </aside>;
  };
  const renderTradeDetails = () => {
    if (!selectedTrade) return null;
    const trade = selectedTrade;
    const entryPrice = Number(trade.average_entry_price ?? trade.entry_price);
    const exitPrice = Number(trade.average_exit_price ?? trade.exit_price);
    const tradeQuantity = Number(trade.quantity);
    const calculatedRealizedPnl = Number.isFinite(entryPrice) && Number.isFinite(exitPrice) && Number.isFinite(tradeQuantity)
      ? (exitPrice - entryPrice) * tradeQuantity * (String(trade.direction || 'BUY').toUpperCase() === 'SELL' ? -1 : 1)
      : null;
    const realizedPnl = trade.net_realized_pnl ?? trade.gross_realized_pnl ?? trade.realized_pnl ?? calculatedRealizedPnl;
    const isClosed = String(trade.status || '').toUpperCase() === 'CLOSED';
    const pnlValue = isClosed ? realizedPnl : (trade.unrealized_pnl ?? tradePnl(trade));
    const pnlNumber = numericValue(pnlValue);
    const pnlTone = pnlNumber === null ? '' : pnlNumber > 0 ? 'positive' : pnlNumber < 0 ? 'negative' : 'neutral';
    const formattedPnl = pnlNumber === null
      ? (pnlValue === null || pnlValue === undefined || pnlValue === '' ? 'Not recorded' : String(pnlValue))
      : `${pnlNumber > 0 ? '+' : pnlNumber < 0 ? '−' : ''}₹${Math.abs(pnlNumber).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    const startedAt = new Date(trade.entry_time || trade.created_at || trade.opened_at || Date.now()).getTime();
    const endedAt = isClosed
      ? new Date(trade.closed_at || trade.auto_exit_at || trade.exit_at || trade.updated_at || Date.now()).getTime()
      : Date.now();
    const elapsedSeconds = Number.isFinite(startedAt) && Number.isFinite(endedAt)
      ? Math.max(0, Math.floor((endedAt - startedAt) / 1000))
      : null;
    const duration = elapsedSeconds === null ? 'Not recorded' : (() => {
      const days = Math.floor(elapsedSeconds / 86400);
      const hours = Math.floor((elapsedSeconds % 86400) / 3600);
      const minutes = Math.floor((elapsedSeconds % 3600) / 60);
      const seconds = elapsedSeconds % 60;
      return [days ? days + 'd' : '', hours ? hours + 'h' : '', minutes ? minutes + 'm' : '', (!days && !hours) || seconds ? seconds + 's' : ''].filter(Boolean).join(' ') || '0s';
    })();
    const detailItems = [
      ['Instrument', trade.instrument_symbol],
      ['Source', trade.source], ['Strategy', trade.strategy],
      ['Direction', trade.direction], ['Duration', duration],
      ['Quantity', isClosed ? trade.quantity : (trade.open_quantity ?? trade.quantity)],
      ['Entry price', trade.average_entry_price ?? trade.entry_price],
      ['Last price', trade.last_price ?? trade.average_exit_price ?? trade.exit_price],
      ['Stop loss', trade.stop_loss], ['Target', trade.target],
      ['Exit price', trade.average_exit_price ?? trade.exit_price],
      ['P&L', pnlValue],
      ['Exit reason', trade.exit_reason], ['Exit method', trade.exit_method],
      ['Created', trade.created_at ? new Date(trade.created_at).toLocaleString() : '—'],
      ['Updated', trade.updated_at ? new Date(trade.updated_at).toLocaleString() : '—'],
    ];
    const snapshot = trade.entry_signal_snapshot && typeof trade.entry_signal_snapshot === 'object' ? trade.entry_signal_snapshot : null;
    const snapshotItems = [
      ['Call Strength', snapshot?.call_strength], ['Call Strength %', snapshot?.call_strength_percentage],
      ['Put Strength', snapshot?.put_strength], ['Put Strength %', snapshot?.put_strength_percentage],
      ['Strength Difference', snapshot?.strength_difference], ['Signed Strength Difference', snapshot?.signed_strength_difference],
      ['Strength Difference Threshold', snapshot?.strength_difference_threshold], ['Market Price', snapshot?.market_price],
      ['VWAP Price', snapshot?.vwap_price], ['Price / VWAP Difference', snapshot?.price_vwap_difference],
      ['Price / VWAP Difference %', snapshot?.price_vwap_difference_percent], ['Absolute VWAP Difference %', snapshot?.vwap_difference_percent],
      ['VWAP Difference Buffer', snapshot?.vwap_price_difference_buffer], ['VWAP Signal', snapshot?.vwap_signal],
      ['Option Signal', snapshot?.option_signal], ['Signals Match', snapshot?.directional_signals_match],
      ['PCR', snapshot?.pcr], ['Call PCR Threshold', snapshot?.call_pcr_threshold],
      ['Put PCR Threshold', snapshot?.put_pcr_threshold], ['Signal Direction', snapshot?.signal_direction],
      ['Signal Timestamp', snapshot?.signal_timestamp], ['Evaluated At', snapshot?.signal_evaluated_at],
    ];
    const displayValue = (value) => value === null || value === undefined || value === '' ? 'Not recorded' : typeof value === 'boolean' ? (value ? 'Yes' : 'No') : typeof value === 'number' ? number(value) : String(value);
    return <div className="trade-modal-backdrop autotrend-details-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setSelectedTrade(null); }}>
      <div className="panel trade-create-form trade-create-modal trade-details-modal autotrend-compact-details" role="dialog" aria-modal="true" aria-labelledby="autotrend-trade-details-title">
        <div className="trade-modal-heading"><div><h2 id="autotrend-trade-details-title">Trade Details</h2><p>{trade.instrument_symbol || "—"} · {String(trade.source || "—").toUpperCase()} · {trade.strategy || "—"}</p></div><button className="button secondary" type="button" onClick={() => setSelectedTrade(null)}>✕</button></div>
        <div className="autotrend-compact-summary">
          <div><span>Direction</span><strong>{displayValue(trade.direction)}</strong></div>
          <div><span>Quantity</span><strong>{displayValue(isClosed ? trade.quantity : (trade.open_quantity ?? trade.quantity))}</strong></div>
          <div><span>Duration</span><strong>{duration}</strong></div>
        </div>
        <section className="autotrend-compact-section"><h3>Price &amp; Execution</h3><div className="autotrend-compact-grid">
          {[[ "Entry", trade.average_entry_price ?? trade.entry_price ], [ "Exit", trade.average_exit_price ?? trade.exit_price ], [ "Last Price", trade.last_price ?? trade.average_exit_price ?? trade.exit_price ], [ "Stop Loss", trade.stop_loss ], [ "Target", trade.target ], [ "Exit Method", trade.exit_method ]].map(([label, value]) => <div className="autotrend-compact-field" key={label}><span>{label}</span><strong>{displayValue(value)}</strong></div>)}
        </div></section>
        <div className={`autotrend-compact-pnl ${pnlTone}`}><span>{pnlNumber === null ? 'P&L' : pnlNumber > 0 ? 'P&L' : pnlNumber < 0 ? 'P&L' : 'P&L'}</span><strong>{formattedPnl}</strong></div>
        <div className="autotrend-compact-meta"><span>Exit reason: {displayValue(trade.exit_reason)}</span><span>Created: {trade.created_at ? new Date(trade.created_at).toLocaleString("en-IN") : "Not recorded"}</span><span>Updated: {trade.updated_at ? new Date(trade.updated_at).toLocaleString("en-IN") : "Not recorded"}</span></div>
        {String(trade.source || "").trim().toUpperCase() === "AUTOTRENDER" && snapshot && <details className="autotrend-snapshot-accordion"><summary>Entry Signal Snapshot <span>22 metrics</span></summary><div className="autotrend-compact-grid autotrend-snapshot-grid">{snapshotItems.map(([label, value]) => <div className="autotrend-compact-field" key={label}><span>{label}</span><strong>{displayValue(value)}</strong></div>)}</div></details>}
      </div>
    </div>;
  };
  if (splitLists) return <>{<section className="dashboard-day-trades" aria-label="Today's active and closed trades">{renderPanel('OPEN', 'Active')}{renderPanel('CLOSED', 'Closed')}</section>}{renderTradeDetails()}</>;
  return <>{renderPanel('ALL', selectedDate ? 'Trades' : "Today's")}{renderTradeDetails()}</>;

}

function AllIndicesDashboard({ mins, settings, kiteIndexQuotes, refreshSeconds }) {
  const [series, setSeries] = useState(() => Object.fromEntries(DEFAULT_INDICES.map((symbol) => [symbol, { rows: [], loading: true, error: '' }])));
  useEffect(() => {
    let cancelled = false;
    let busy = false;
    const load = async () => {
      if (busy || !isAutoTrenderMarketWindowOpen()) return;
      busy = true;
      try {
        // Fetch all four indices concurrently, but publish each result as soon
        // as its own API request completes instead of waiting for the slowest.
        await Promise.all(DEFAULT_INDICES.map(async (symbol) => {
          try {
            const payload = await api(`/autotrender/indices/${symbol}/intraday?mins=${mins}`);
            if (cancelled) return;
            const rawRows = Array.isArray(payload?.data) ? payload.data : Array.isArray(payload?.rows) ? payload.rows : [];
            setSeries((current) => ({
              ...current,
              [symbol]: { rows: buildIntradayRows(rawRows, settings), loading: false, error: '' },
            }));
          } catch (error) {
            if (cancelled) return;
            setSeries((current) => ({
              ...current,
              [symbol]: { ...current[symbol], loading: false, error: error?.message || 'Unable to load index data' },
            }));
          }
        }));
      } finally {
        busy = false;
      }
    };
    // Initial request is immediate and is never scheduled behind refreshSeconds.
    load();
    const timer = window.setInterval(load, Math.max(5, Number(refreshSeconds) || 60) * 1000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [mins, refreshSeconds, settings.autoTrenderEntryStartTime, settings.autoTrenderEntryEndTime, settings.callPutStrengthDiff, settings.callPcr, settings.putPcr, settings.vwapPriceDifferenceBuffer]);



  return <section className="all-indices-dashboard" aria-label="Dashboard index charts">
    <div className="all-indices-grid">
      {DEFAULT_INDICES.map((symbol) => {
        const item = series[symbol] || { rows: [], loading: true, error: '' };
        const latest = item.rows[item.rows.length - 1];
        const quote = kiteIndexQuotes?.data?.[symbol] || null;
        const rawChangePercent = quote?.day_change_percentage ?? quote?.change_percentage ?? quote?.changePercent ?? quote?.change_percent;
        const dayChangePercent = rawChangePercent === null || rawChangePercent === undefined || rawChangePercent === '' ? null : numericValue(rawChangePercent);
        const explicitDayChange = quote?.day_change ?? quote?.change ?? quote?.net_change;
        const quotePrice = numericValue(quote?.last_price ?? quote?.price ?? quote?.ltp);
        const quoteClose = numericValue(quote?.close ?? quote?.close_price ?? quote?.ohlc?.close);
        const dayChangeAbsolute = explicitDayChange !== null && explicitDayChange !== undefined && explicitDayChange !== ''
          ? numericValue(explicitDayChange)
          : quotePrice !== null && quoteClose !== null ? quotePrice - quoteClose : null;
        const summaryPrice = quotePrice ?? latest?.price ?? latest?.close ?? latest?.ltp;
        return <article className="panel all-indices-card" key={symbol}>
          <div className="all-indices-card-heading"><h3>{symbol}</h3><div>{latest ? <><span>Price</span><strong>{number(summaryPrice)}</strong><span>VWAP</span><strong>{number(latest.vwap)}</strong></> : <span>{item.loading ? 'Loading…' : item.error ? 'Data unavailable' : 'Waiting for data'}</span>}</div></div>
          {item.error && !item.rows.length ? <div className="chart-empty">{item.error}</div> : <PriceVwapChart rows={item.rows} entryStartTime={settings.autoTrenderEntryStartTime} entryEndTime={settings.autoTrenderEntryEndTime} summary={{ price: summaryPrice, dayChangePercent, dayChangeAbsolute }} compact />}
        </article>;
      })}
    </div>
    <AutoTrenderActiveTrades underlyings={DEFAULT_INDICES} splitLists />
  </section>;
}

function OiChart({ series }) {
  const usable = (Array.isArray(series) ? series : [])
    .map((p) => ({ value: Number(p.value), time: p.time }))
    .filter((p) => Number.isFinite(p.value));
  if (!usable.length || usable.every((p) => p.value === 0)) {
    return <div className="chart-empty">No usable OI series available from the upstream response.</div>;
  }
  const values = usable.map((p) => p.value);
  const min = Math.min(0, ...values);
  const max = Math.max(0, ...values);
  const y = (value) => 202 - ((value - min) / (max - min || 1)) * 168;
  const points = linePoints(usable);
  return (
    <div className="chart-wrap">
      <div className="chart-axis"><span>{number(max, 0)}</span><span>0</span><span>{number(min, 0)}</span></div>
      <svg className="oi-chart" viewBox="0 0 720 220" role="img" aria-label="Change in open interest through the session" preserveAspectRatio="none">
        <line x1="12" x2="708" y1={y(0)} y2={y(0)} className="zero-line" />
        <polyline points={points} className="oi-line" />
        {usable.map((p, i) => <circle key={`${p.time}-${i}`} cx={12 + (i / Math.max(usable.length - 1, 1)) * 696} cy={y(p.value)} r="2.5" className="oi-dot" />)}
      </svg>
      <div className="chart-times"><span>{timeLabel(usable[0]?.time)}</span><span>{timeLabel(usable[Math.floor(usable.length / 2)]?.time)}</span><span>{timeLabel(usable[usable.length - 1]?.time)}</span></div>
    </div>
  );
}

function Metric({ label, value, tone }) {
  return <div className="metric"><span>{label}</span><strong className={tone || ''}>{displayValue(value)}</strong></div>;
}


const SETTINGS_TABS = [
  ['trading-mode', 'Trading Mode'],
  ['accounts', 'Trading Accounts'],
  ['security', 'Security'],
  ['market-intelligence', 'Market Intelligence'],
  ['option-chain', 'Option Chain'],
  ['symbol-whitelist', 'Symbol Whitelist'],
  ['autotrend', 'AutoTrender'],
  ['websocket', 'WebSocket'],
  ['active-trades', 'Active Trades'],
  ['market-session', 'Market Session'],
  ['cache-viewer', 'Cache Viewer'],
  ['instruments', 'Instruments'],
  ['live-data-cache', 'Live Data & Cache'],
  ['telegram', 'Telegram'],
  ['logs', 'Logs'],
  ['autotrend-diagnostics', 'AutoTrender Diagnostics'],
];

const SETTINGS_FIELDS = {
  'market-intelligence': [
    ['targetFallbackPercent', 'Target Fallback %', 'number', '1.00', 'Used when an option-chain target is unavailable.', '0.01'],
    ['swingRefreshSeconds', 'Swing Refresh Interval (seconds)', 'number', '5', 'Refresh interval for Swing Trades.', '1'],
  ],
  'option-chain': [
    ['indicesRefreshSeconds', 'Indices Refresh Interval (seconds)', 'number', '3', 'Refresh interval for indices.', '1'],
    ['optionChainWorkers', 'Option Chain Workers', 'number', '2', 'Number of concurrent option-chain workers.', '1'],
    ['optionChainPostBatchWaitSeconds', 'Option Chain Post-Batch Wait (seconds)', 'number', '10', 'Pause between batches of option-chain requests.', '0'],
    ['optionChainSymbols', 'Option Chain Symbols (comma-separated)', 'text', '', 'Symbols to include in the option-chain universe.', ''],
  ],
  autotrend: [
    ['autoTrenderRefreshSeconds', 'AutoTrender Refresh Interval (seconds)', 'number', '60', 'Refresh interval for AutoTrender provider data. Kite live index prices remain independent.', '5'],
    ['autoTrenderIntradayMinutes', 'AutoTrender Intraday Data Window (minutes)', 'number', '3', 'Lookback window requested for AutoTrender intraday data and chart.', '1'],
    ['autoTrenderWorkerIntervalSeconds', 'AutoTrender Signal Evaluation Interval (seconds)', 'number', '5', 'How often the backend evaluates AutoTrender signals; separate from UI refresh.', '1'],
    ['autoTrenderMaxSignalAgeSeconds', 'AutoTrender Maximum Signal Age (seconds)', 'number', '300', 'Reject signals older than this age or without a valid source timestamp.', '1'],
    ['autoTrenderExitDominanceReadings', 'Exit: Consecutive Dominance Deterioration Readings', 'number', '3', 'Trigger an AutoTrender exit after this many consecutive adverse Call-Put Strength Diff movements.', '1'],
    ['autoTrenderExitPcrReadings', 'Exit: Consecutive PCR Deterioration Readings', 'number', '3', 'Trigger an AutoTrender exit after this many consecutive adverse PCR movements.', '1'],
    ['autoTrenderExitMaxReadingAgeSeconds', 'Exit: Maximum Reading Age (seconds)', 'number', '300', 'Ignore AutoTrender exit readings older than this age.', '1'],
    ['autoTrenderExitFavourableTolerance', 'Exit: Favourable Movement Tolerance (percentage points)', 'number', '0.5', 'Small favourable dominance movements up to this size do not reset the adverse counter.', '0'],
    ['vwapPriceDifferenceBuffer', 'VWAP-Price Difference Buffer (%)', 'number', '0.1', 'Maximum absolute VWAP/price buffer used by the entry filter.', '0'],
    ['putPcr', 'Put PCR Threshold', 'number', '1', 'Put PCR threshold used by the signal filter.', '0'],
    ['callPcr', 'Call PCR Threshold', 'number', '1', 'Call PCR threshold used by the signal filter.', '0'],
    ['callPutStrengthDiff', 'Call-Put Strength Difference', 'number', '10', 'Minimum call/put strength difference for a signal.', '0'],
    ['autoTrenderEntryStartTime', 'AutoTrender Entry Start Time (IST)', 'time', '10:00', 'New AutoTrender entries are blocked before this time. The start time is inclusive.'],
    ['autoTrenderEntryEndTime', 'AutoTrender Entry Cutoff Time (IST)', 'time', '15:25', 'New AutoTrender entries are blocked at this time and afterwards. The cutoff is exclusive.'],
  ],
  'active-trades': [
    ['autoExitProfitableTrades', 'Auto Exit Profitable Trades at Market Close', 'boolean', false, 'Enable AutoExitProfitableTradesWorker. When disabled, the worker must not auto-exit profitable trades.'],
    ['autoClosePaperOptionsAtMarketClose', 'Auto-Close All PAPER Options at Market Close', 'boolean', false, 'Close all open PAPER option trades between 15:25 and 15:29:30 IST using a fresh market quote. LIVE trades are excluded.'],
    ['targetStopLossStrategy', 'Target & Stop Loss Strategy', 'select', 'M-FT-TSL', '', ['L-FT-FSL|Fixed Target + Fixed SL', 'M-FT-TSL|Fixed Target + Trailing SL', 'M-TTTS|Target-Triggered Trailing Stop', 'H-PT-TSL|Progressive Target + Trailing SL']],
    ['defaultTargetPercent', 'Default Target', 'number', '15', 'Default target for new manual option trades.', '0.01'],
    ['defaultTargetType', 'Default Target Unit', 'select', 'PERCENTAGE', '', ['POINTS|Points', 'PERCENTAGE|Percentage (%)']],
    ['initialStopLossDistance', 'Initial Stop Loss', 'number', '10', 'Protective stop-loss distance from entry. Applied immediately when a new trade is opened.', '0.01'],
    ['initialStopLossType', 'Initial Stop Loss Unit', 'select', 'PERCENTAGE', '', ['POINTS|Points', 'PERCENTAGE|Percentage (%)']],
    ['trailingDistance', 'Trailing SL Distance', 'number', '10', 'Distance maintained behind the best favourable price. The stop only moves in the protective direction.', '0.01'],
    ['trailingDistanceType', 'Trailing SL Unit', 'select', 'POINTS', '', ['POINTS|Points', 'PERCENTAGE|Percentage (%)']],
    ['trailingTarget', 'Trailing Target Distance', 'number', '10', 'Distance used to advance the target.', '0.01'],
    ['trailingTargetType', 'Trailing Target Unit', 'select', 'POINTS', '', ['POINTS|Points', 'PERCENTAGE|Percentage (%)']],
    ['intelligenceExitEnabled', 'Intelligence-Based Exit', 'boolean', false, 'Allow market intelligence to trigger an exit.'],
    ['manualExitEnabled', 'Manual Exit', 'boolean', true, 'Allow manual exit of an active trade.'],
    ['manualExitEnabled', 'Manual Exit', 'boolean', true, 'Allow a user to manually exit an active trade.'],
  ],
  'market-session': [
    ['marketStartTime', 'Market Start Time (IST)', 'time', '09:15', 'Start of the market session.'],
    ['marketEndTime', 'Market End Time (IST)', 'time', '15:30', 'End of the market session.'],
  ],
};


function maskSensitive(value, key = '') {
  if (/token|secret|password|authorization|api[_-]?key|cookie|session/i.test(key)) return '[REDACTED]';
  if (Array.isArray(value)) return value.map((item) => maskSensitive(item));
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([childKey, childValue]) => [childKey, maskSensitive(childValue, childKey)]));
  return value;
}

function countRecords(payload) {
  if (Array.isArray(payload)) return payload.length;
  if (!payload || typeof payload !== 'object') return payload == null ? 0 : 1;
  for (const key of ['data', 'records', 'rows', 'items', 'intraday', 'result']) if (Array.isArray(payload[key])) return payload[key].length;
  return 1;
}

function CacheViewer() {
  const [snapshot, setSnapshot] = useState(null);
  const [marketEntries, setMarketEntries] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [expanded, setExpanded] = useState({});
  const load = useCallback(async () => {
    setLoading(true); setError('');
    const fetchedAt = new Date().toISOString();
    const indexSources = DEFAULT_INDICES.flatMap((symbol) => [
      { key: 'autotrend:' + symbol.toLowerCase() + ':intraday', index: symbol, kind: 'Intraday', path: '/autotrender/indices/' + symbol + '/intraday?mins=5' },
      { key: 'autotrend:' + symbol.toLowerCase() + ':oi-graph', index: symbol, kind: 'Open-interest graph', path: '/autotrender/indices/' + symbol + '/oi-graph' },
    ]);
    const marketWindowOpen = isAutoTrenderMarketWindowOpen();
    const results = await Promise.allSettled([
      api('/autotrender/cache/content'),
      ...(marketWindowOpen ? indexSources.map((source) => api(source.path)) : []),
    ]);
    if (results[0].status === 'fulfilled') { setSnapshot(results[0].value); setError(''); }
    else setError(results[0].reason?.message || 'Unable to read backend cache contents.');
    setMarketEntries(marketWindowOpen
      ? indexSources.map((source, i) => {
          const result = results[i + 1];
          const data = result.status === 'fulfilled' ? maskSensitive(result.value) : null;
          return { key: source.key, source: 'AutoTrender API response · ' + source.kind, index: source.index, fetched_at: result.status === 'fulfilled' ? fetchedAt : null, record_count: result.status === 'fulfilled' ? countRecords(data) : 0, data, error: result.status === 'rejected' ? (result.reason?.message || 'Request failed') : '' };
        })
      : indexSources.map((source) => ({
          key: source.key,
          source: 'AutoTrender API response · ' + source.kind,
          index: source.index,
          fetched_at: null,
          record_count: 0,
          data: null,
          error: 'Not requested before 09:30 Asia/Kolkata.',
        })));
    setLoading(false);
  }, []);
  useEffect(() => { load(); }, [load]);

  const entries = [...((snapshot?.entries || []).map((entry) => ({ ...entry, data: maskSensitive(entry.data), group: 'Backend memory cache' }))), ...marketEntries];
  const rowsFor = (data) => {
    if (Array.isArray(data)) return data;
    if (Array.isArray(data?.data)) return data.data;
    if (Array.isArray(data?.records)) return data.records;
    if (Array.isArray(data?.rows)) return data.rows;
    if (data && typeof data === 'object') return Object.entries(data).map(([key, value]) => ({ key, value }));
    return [];
  };
  return <div className="cache-viewer">
    <div className="cache-viewer-toolbar"><div><h2>Cache Viewer</h2><p className="settings-intro">Read-only backend cache plus live AutoTrender API snapshots for all four indices. API snapshots are inspected here but are not represented as persistent cache entries. Sensitive fields are masked.</p></div><button className="button secondary" type="button" onClick={load} disabled={loading}>{loading ? 'Loading…' : 'Refresh cache & snapshots'}</button></div>
    {error && <div className="error-banner"><strong>Backend cache unavailable</strong><span>{error}</span></div>}
    <div className="settings-grid"><div className="panel"><span>Entries shown</span><h3>{entries.length}</h3></div><div className="panel"><span>Records reported</span><h3>{entries.reduce((sum, entry) => sum + (entry.record_count || 0), 0).toLocaleString('en-IN')}</h3></div><div className="panel"><span>Backend cache</span><h3>{snapshot?.cached ? 'Populated' : 'Empty / unavailable'}</h3></div></div>
    {entries.map((entry) => <details className="cache-entry" key={entry.key} open={Boolean(expanded[entry.key])} onToggle={(event) => { const isOpen = event.currentTarget.open; setExpanded((current) => ({ ...current, [entry.key]: isOpen })); }}>
      <summary><strong>{entry.key}</strong><span>{entry.error ? 'Unavailable' : String(entry.record_count ?? 0) + ' records · fetched ' + (entry.fetched_at || 'timestamp unavailable') + (entry.age_seconds != null ? ' · ' + entry.age_seconds + 's old' : '') + (entry.ttl_seconds != null ? ' · TTL ' + entry.ttl_seconds + 's' : '')}</span></summary>
      <p className="settings-intro">Source: {entry.source || entry.group} · Index: {entry.index || '—'} · Fetched: {entry.fetched_at || 'Never / not reported'}</p>
      {entry.error ? <div className="error-banner"><strong>Source unavailable</strong><span>{entry.error}</span></div> : <><div className="cache-json-wrap"><pre>{JSON.stringify(maskSensitive(entry.data), null, 2)}</pre></div>{rowsFor(entry.data).length > 0 && (() => { const rows = rowsFor(entry.data); const columns = [...new Set(rows.flatMap((row) => row && typeof row === 'object' ? Object.keys(row) : ['value']))].slice(0, 30); return <div className="table-scroll"><table className="kite-data-table"><thead><tr>{columns.map((key) => <th key={key}>{key}</th>)}</tr></thead><tbody>{rows.slice(0, 500).map((row, rowIndex) => { const object = row && typeof row === 'object' ? row : { value: row }; return <tr key={rowIndex}>{columns.map((key) => { const value = maskSensitive(object[key], key); return <td key={key}>{value && typeof value === 'object' ? JSON.stringify(value) : String(value ?? '—')}</td>; })}</tr>; })}</tbody></table>{rows.length > 500 && <p className="settings-intro">Table limited to first 500 records; JSON view contains the full response.</p>}</div>; })()}</>}
    </details>)}
    {snapshot?.last_refresh_error && <div className="error-banner"><strong>Last cache refresh error</strong><span>{snapshot.last_refresh_error}</span></div>}
  </div>;
}
function LiveDataCacheViewer() {
  const [runtime, setRuntime] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [masterStatus, setMasterStatus] = useState(null);
  const [masterError, setMasterError] = useState('');
  const [masterLoading, setMasterLoading] = useState(false);
  const [masterMessage, setMasterMessage] = useState('');
  const load = useCallback(async () => {
    setLoading(true);
    try { setRuntime(await api('/kite/market-data/runtime')); setError(''); }
    catch (e) { setError(e.message || 'Unable to load live cache.'); }
    finally { setLoading(false); }
  }, []);
  const loadMasterStatus = useCallback(async () => {
    try { setMasterStatus(await api('/kite/instruments/refresh-status')); setMasterError(''); }
    catch (e) { setMasterError(e.message || 'Unable to load instrument-master status.'); }
  }, []);
  const refreshMaster = useCallback(async () => {
    setMasterLoading(true);
    setMasterMessage('');
    setMasterError('');
    try {
      const result = await api('/kite/instruments/refresh', { method: 'POST' });
      setMasterStatus(result);
      setMasterMessage(`Refresh successful: ${Number(result.stored || 0).toLocaleString('en-IN')} instruments stored.`);
    } catch (e) {
      setMasterMessage('');
      setMasterError(e.message || 'Instrument-master refresh failed. The previous master should remain available.');
      loadMasterStatus();
    } finally {
      setMasterLoading(false);
      loadMasterStatus();
    }
  }, [loadMasterStatus]);
  useEffect(() => {
    load();
    loadMasterStatus();
    const timer = window.setInterval(load, 2000);
    const masterTimer = window.setInterval(loadMasterStatus, 30000);
    return () => { window.clearInterval(timer); window.clearInterval(masterTimer); };
  }, [load, loadMasterStatus]);
  const market = runtime?.market_data || {};
  const cache = runtime?.cache || {};
  const master = masterStatus || {};
  const displayTime = (value) => value ? new Date(value).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' }) + ' IST' : 'Not yet recorded';
  return <div className="cache-viewer">
    <div className="cache-viewer-toolbar"><div><h2>Live Market Data &amp; Cache</h2><p className="settings-intro">Subscribed Kite instruments and latest in-memory quote values. This diagnostics view refreshes every 2 seconds while open; quote ticks are not written to MySQL.</p></div><button type="button" className="button secondary" onClick={load} disabled={loading}>{loading ? 'Loading…' : 'Refresh live data'}</button></div>
    <div className="panel cache-entry">
      <div className="cache-viewer-toolbar"><div><h2>Kite Instrument Master</h2><p className="settings-intro">Daily download from Kite and transactional replacement of only the KITE rows in MySQL. Scheduled for 08:00 Asia/Kolkata; failed attempts retry every five minutes.</p></div><button type="button" className="button primary" onClick={refreshMaster} disabled={masterLoading}>{masterLoading ? 'Refreshing master…' : 'Refresh instrument master'}</button></div>
      {masterMessage && <div className="success-banner"><strong>{master.state || 'Refresh'}</strong><span>{masterMessage}</span></div>}
      {masterError && <div className="error-banner"><strong>Instrument-master status / refresh error</strong><span>{masterError}</span></div>}
      <div className="settings-grid">
        <div className="panel"><span>Refresh status</span><h3>{master.state || 'Loading…'}</h3></div>
        <div className="panel"><span>Instruments downloaded</span><h3>{master.downloaded == null ? '—' : Number(master.downloaded).toLocaleString('en-IN')}</h3></div>
        <div className="panel"><span>Instruments stored</span><h3>{master.stored == null ? '—' : Number(master.stored).toLocaleString('en-IN')}</h3></div>
        <div className="panel"><span>Instrument version</span><h3>{master.instrument_version ?? '—'}</h3></div>
      </div>
      <div className="settings-grid">
        <div className="panel"><span>Last attempt</span><p>{displayTime(master.last_attempt_at)}</p></div>
        <div className="panel"><span>Last successful refresh</span><p>{displayTime(master.last_success_at)}</p></div>
        <div className="panel"><span>Next scheduled refresh</span><p>{displayTime(master.next_scheduled_at)}</p></div>
        <div className="panel"><span>Schedule</span><p>{master.schedule_time || '08:00'} · {master.schedule_timezone || 'Asia/Kolkata'}</p></div>
      </div>
      {master.last_error && <div className="error-banner"><strong>Last refresh failure</strong><span>{master.last_error}</span></div>}
      <p className="settings-ui-only-note">A failed download or validation does not replace the previously committed KITE master. Refresh status is runtime-only and resets when the backend restarts.</p>
    </div>
    {error && <div className="error-banner"><strong>Live cache unavailable</strong><span>{error}</span></div>}
    <div className="settings-grid">
      <div className="panel"><span>WebSocket</span><h3>{market.state || 'Unknown'}</h3></div>
      <div className="panel"><span>Subscribed</span><h3>{market.subscription_count ?? 0}</h3></div>
      <div className="panel"><span>Cached quotes</span><h3>{cache.quote_count ?? 0}</h3></div>
      <div className="panel"><span>Open / total trades</span><h3>{cache.open_trade_count ?? 0} / {cache.trade_count ?? 0}</h3></div>
    </div>
    <div className="panel cache-entry"><h3>Subscriptions</h3>
      {(runtime?.subscriptions || []).length ? <div className="table-scroll"><table><thead><tr><th>Token</th><th>Mode</th><th>Instrument / Trade Symbol</th><th>LTP</th><th>Received at</th><th>Details</th></tr></thead><tbody>
        {runtime.subscriptions.map((item) => <tr key={item.instrument_token}><td>{item.instrument_token}</td><td>{item.mode}</td><td><strong>{item.instrument_symbol || (item.trade_symbols || []).join(', ') || '—'}</strong>{item.instrument?.exchange && <div className="settings-intro">{item.instrument.exchange}{item.instrument.instrument_type ? ' · ' + item.instrument.instrument_type : ''}</div>}{item.trade_symbols?.length > 0 && <div className="settings-intro">Open trade: {item.trade_symbols.join(', ')}</div>}</td><td>{number(item.quote?.last_price ?? item.quote?.ltp ?? item.quote?.price)}</td><td>{item.quote?.received_at || 'Waiting for quote'}</td><td><details><summary>Inspect</summary><pre>{JSON.stringify(item.quote || {}, null, 2)}</pre></details></td></tr>)}
      </tbody></table></div> : <p>No instruments are currently subscribed.</p>}
    </div>
    <div className="panel cache-entry"><h3>Quote cache records</h3>
      {(runtime?.quotes || []).length ? <div className="table-scroll"><table><thead><tr><th>Token</th><th>LTP</th><th>Received at</th><th>Full record</th></tr></thead><tbody>
        {runtime.quotes.map((quote) => <tr key={quote.instrument_token}><td>{quote.instrument_token}</td><td>{number(quote.last_price ?? quote.ltp ?? quote.price)}</td><td>{quote.received_at || '—'}</td><td><details><summary>Inspect</summary><pre>{JSON.stringify(quote, null, 2)}</pre></details></td></tr>)}
      </tbody></table></div> : <p>Quote cache is empty until subscribed instruments receive market ticks.</p>}
    </div>
    <div className="panel cache-entry"><h3>Runtime summary</h3><pre>{JSON.stringify({ state: market.state, connected: market.connected, subscriptions: market.subscriptions, quote_count: cache.quote_count, cached_quote_tokens: cache.cached_quote_tokens, open_trade_count: cache.open_trade_count, trade_count: cache.trade_count }, null, 2)}</pre></div>
  </div>;
}


function InstrumentsViewer() {
  const [category, setCategory] = useState('ALL');
  const [letter, setLetter] = useState('ALL');
  const [exchange, setExchange] = useState('ALL');
  const [expiryFilter, setExpiryFilter] = useState('ALL');
  const [optionType, setOptionType] = useState('ALL');
  const [symbolSearch, setSymbolSearch] = useState('');
  const [page, setPage] = useState(0);
  const [payload, setPayload] = useState({ instruments: [], total: 0 });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const pageSize = 100;

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = new URLSearchParams({ limit: String(pageSize), offset: String(page * pageSize) });
      if (category !== 'ALL') params.set('category', category);
      if (letter !== 'ALL') params.set('symbol_prefix', letter);
      if (exchange !== 'ALL') params.set('exchange', exchange);
      if (expiryFilter === 'WITH_EXPIRY') params.set('expiry_filter', 'WITH_EXPIRY');
      if (expiryFilter === 'NO_EXPIRY') params.set('expiry_filter', 'NO_EXPIRY');
      if (optionType !== 'ALL') params.set('option_type', optionType);
      if (symbolSearch.trim()) params.set('search', symbolSearch.trim());
      setPayload(await api('/instruments?' + params.toString()));
    } catch (e) {
      setError(e.message || 'Unable to load instruments from MySQL.');
      setPayload({ instruments: [], total: 0 });
    } finally {
      setLoading(false);
    }
  }, [category, letter, exchange, expiryFilter, optionType, symbolSearch, page]);

  useEffect(() => { setPage(0); }, [category, letter, exchange, expiryFilter, optionType, symbolSearch]);
  useEffect(() => { load(); }, [load]);

  const rows = payload.instruments || [];
  const format = (value) => value === null || value === undefined || value === '' ? '—' : typeof value === 'number' ? value.toLocaleString('en-IN', { maximumFractionDigits: 4 }) : String(value);
  const formatStrike = (value) => value === null || value === undefined || value === '' ? '—' : Number(value).toLocaleString('en-US', { maximumFractionDigits: 0 });
  const formatTickSize = (value) => value === null || value === undefined || value === '' ? '—' : Number(value).toFixed(2);
  const first = payload.total ? page * pageSize + 1 : 0;
  const last = Math.min((page + 1) * pageSize, payload.total || 0);
  return <div className="instrument-viewer">
    <div className="instrument-viewer-heading">
      <h2>Kite Instrument Master</h2>
    </div>
    <div className="instrument-controls-layout">
    <div className="instrument-category-filters" role="group" aria-label="Instrument category">
      {[
        ['ALL', 'All instruments'], ['EQUITY', 'Equity'], ['INDICES', 'Indices'],
        ['OPTIONS', 'Option contracts'], ['FUTURES', 'Futures'],
      ].map(([value, label]) => <button key={value} type="button" className={'trade-filter-button' + (category === value ? ' active' : '')} onClick={() => setCategory(value)}>{label}</button>)}
    </div>
    <div className="instrument-filter-section">
      <div className="instrument-filter-group">
        <div className="instrument-filter-label">Symbol starts with</div>
        <div className="instrument-letter-buttons" role="group" aria-label="Filter symbols by first letter">
        {['ALL', ...'ABCDEFGHIJKLMNOPQRSTUVWXYZ'].map((value) => <button key={value} type="button" className={'trade-filter-button' + (letter === value ? ' active' : '')} onClick={() => setLetter(value)}>{value === 'ALL' ? 'All letters' : value}</button>)}
        </div>
      </div>
      <div className="instrument-filter-group">
        <div className="instrument-filter-label">Exchange</div>
        <div className="instrument-exchange-buttons" role="group" aria-label="Filter by exchange">
        {['ALL', 'NSE', 'BSE', 'NFO', 'BFO', 'CDS', 'MCX'].map((value) => <button key={value} type="button" className={'trade-filter-button' + (exchange === value ? ' active' : '')} onClick={() => setExchange(value)}>{value === 'ALL' ? 'All exchanges' : value}</button>)}
        </div>
      </div>
      <div className="instrument-filter-group">
        <div className="instrument-filter-label">Expiry</div>
        <div className="instrument-expiry-buttons" role="group" aria-label="Filter by expiry">
        {[['ALL', 'All instruments'], ['WITH_EXPIRY', 'Has expiry'], ['NO_EXPIRY', 'No expiry']].map(([value, label]) => <button key={value} type="button" className={'trade-filter-button' + (expiryFilter === value ? ' active' : '')} onClick={() => setExpiryFilter(value)}>{label}</button>)}
        </div>
      </div>
      {category === 'OPTIONS' && <div className="instrument-filter-group">
        <div className="instrument-filter-label">Option type</div>
        <div className="instrument-option-type-buttons" role="group" aria-label="Filter by option type">
          {[[ 'ALL', 'All types' ], [ 'CE', 'CE' ], [ 'PE', 'PE' ]].map(([value, label]) => <button key={value} type="button" className={'trade-filter-button' + (optionType === value ? ' active' : '')} onClick={() => setOptionType(value)}>{label}</button>)}
        </div>
      </div>}
    </div>
    </div>
    <div className="instrument-symbol-search">
      <label htmlFor="instrument-symbol-search-input">Search symbol / name</label>
      <input id="instrument-symbol-search-input" type="search" value={symbolSearch} onChange={(event) => setSymbolSearch(event.target.value)} placeholder="Type a symbol or instrument name…" autoComplete="off" />
      {symbolSearch.trim() && <button type="button" className="trade-filter-button" onClick={() => setSymbolSearch('')}>Clear</button>}
    </div>
    {error && <div className="error-banner"><strong>Instrument query failed</strong><span>{error}</span></div>}
    <div className="instrument-results-summary"><strong>{Number(payload.total || 0).toLocaleString('en-IN')} instruments</strong><span>{payload.total ? 'Showing ' + first.toLocaleString('en-IN') + '–' + last.toLocaleString('en-IN') : 'No matching records'}{loading ? ' · Loading…' : ''}</span></div>
    <div className="table-scroll instrument-table-scroll"><table className="kite-data-table instrument-table"><thead><tr><th>Exchange</th><th>Trading Symbol</th><th>Name</th><th>Type</th><th>Segment</th><th>Expiry</th><th>Strike</th><th>Lot Size</th><th>Tick Size</th><th>Token</th></tr></thead>
      <tbody>{rows.map((row) => <tr key={row.instrument_token}><td>{format(row.exchange)}</td><td><strong>{format(row.tradingsymbol)}</strong></td><td>{format(row.name)}</td><td>{format(row.instrument_type)}</td><td>{format(row.segment)}</td><td>{format(row.expiry)}</td><td>{formatStrike(row.strike)}</td><td>{format(row.lot_size)}</td><td>{formatTickSize(row.tick_size)}</td><td>{row.instrument_token === null || row.instrument_token === undefined || row.instrument_token === '' ? '—' : String(row.instrument_token)}</td></tr>)}
      {!rows.length && <tr><td colSpan="10" className="empty-cell">{loading ? 'Loading instruments…' : 'No instruments match these filters. Check that the Kite instrument master has been refreshed.'}</td></tr>}</tbody>
    </table></div>
    <div className="instrument-pagination"><span>Page {page + 1} of {Math.max(1, Math.ceil((payload.total || 0) / pageSize))}</span><div><button type="button" className="button secondary" disabled={page === 0 || loading} onClick={() => setPage((current) => Math.max(0, current - 1))}>Previous</button><button type="button" className="button secondary" disabled={loading || (page + 1) * pageSize >= (payload.total || 0)} onClick={() => setPage((current) => current + 1)}>Next</button></div></div>
  </div>;
}


function TelegramSettings() {
  const defaults = {
    telegramPaperTradeEntryEnabled: true, telegramPaperTradeExitEnabled: true,
    telegramLiveFillEnabled: true, telegramPnlAlertsEnabled: true,
    telegramPnlAlertThreshold: 1000, telegramPnlAlertCheckSeconds: 15,
    telegramPnlAlertRearmEnabled: true, telegramActiveSummaryEnabled: true,
    telegramActiveSummaryIntervalMinutes: 15, telegramActiveSummaryStartTime: '09:15',
    telegramActiveSummaryEndTime: '15:30', telegramDailySummaryEnabled: true,
    telegramDailySummaryTime: '15:45', telegramLiveFillPollSeconds: 15,
    telegramSystemAlertsEnabled: true, telegramSystemAlertSeverity: 'ERROR',
    telegramSystemAlertCooldownMinutes: 15, telegramDispatcherIdlePollSeconds: 5,
    telegramDispatcherActivePollMilliseconds: 500, telegramRequestTimeoutSeconds: 15,
    telegramMaxDeliveryAttempts: 5, telegramRetryDelay1Seconds: 5,
    telegramRetryDelay2Seconds: 30, telegramRetryDelay3Seconds: 120,
    telegramRetryDelay4Seconds: 600,
  };
  const [config, setConfig] = useState({ enabled: false, chat_id: '', bot_configured: false, notifications: defaults });
  const [botToken, setBotToken] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  const load = useCallback(async () => {
    setLoading(true); setError('');
    try {
      const result = await api('/telegram/config');
      setConfig({
        enabled: Boolean(result.enabled), chat_id: result.chat_id || '',
        bot_configured: Boolean(result.bot_configured),
        notifications: { ...defaults, ...(result.notifications || {}) },
      });
    } catch (e) { setError(e.message || 'Unable to load Telegram configuration.'); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { load(); }, [load]);
  const changeNotification = (key, value) => setConfig(current => ({
    ...current, notifications: { ...current.notifications, [key]: value },
  }));
  const save = async () => {
    setSaving(true); setError(''); setMessage('');
    try {
      const result = await api('/telegram/config', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: config.enabled, chat_id: config.chat_id, bot_token: botToken.trim() || null, notifications: config.notifications }),
      });
      setConfig({
        enabled: Boolean(result.config?.enabled), chat_id: result.config?.chat_id || '',
        bot_configured: Boolean(result.config?.bot_configured),
        notifications: { ...defaults, ...(result.config?.notifications || {}) },
      });
      setBotToken(''); setMessage('Telegram credentials and notification rules saved.');
    } catch (e) { setError(e.message || 'Unable to save Telegram settings.'); }
    finally { setSaving(false); }
  };
  const sendTest = async () => {
    setTesting(true); setError(''); setMessage('');
    try {
      const result = await api('/telegram/test-message', { method: 'POST' });
      setMessage('Test message sent successfully to Chat ID ' + result.chat_id + '.');
    } catch (e) { setError(e.message || 'Unable to send Telegram test message.'); }
    finally { setTesting(false); }
  };
  const toggle = (key, title, help) => <label className="settings-toggle" key={key}>
    <input type="checkbox" checked={Boolean(config.notifications[key])} onChange={e => changeNotification(key, e.target.checked)} />
    <span><strong>{title}</strong><small>{help}</small></span>
  </label>;
  const field = (key, title, type, help, min, max) => <label className="settings-control" key={key}>
    <span>{title}</span>
    <input type={type} value={config.notifications[key]} min={min} max={max}
      onChange={e => changeNotification(key, type === 'number' ? Number(e.target.value) : e.target.value)} />
    <small>{help}</small>
  </label>;
  if (loading) return <div className="settings-section">Loading Telegram settings…</div>;
  return <div className="telegram-settings">
    <div className="telegram-settings-heading">
      <div><h2>Telegram Notifications</h2><p className="settings-intro">Configure trade events, P&L alerts, scheduled summaries, broker fills and system alerts.</p></div>
      <span className={'telegram-status ' + (config.enabled ? 'is-enabled' : 'is-disabled')}><span />{config.enabled ? 'Integration enabled' : 'Integration disabled'}</span>
    </div>
    {error && <div className="error-banner"><strong>Telegram issue</strong><span>{error}</span></div>}
    {message && <div className="settings-success">{message}</div>}
    <div className="telegram-settings-grid">
    <section className="panel telegram-settings-card">
      <h3>Bot Credentials</h3>
      <label className="settings-control"><span>Telegram Bot Token</span><input type="password" autoComplete="new-password" placeholder={config.bot_configured ? 'Saved token — enter only to replace' : 'Enter Telegram Bot Token'} value={botToken} onChange={e => setBotToken(e.target.value)} /><small>Encrypted by the backend; never returned to the browser.</small></label>
      <label className="settings-control"><span>Telegram Chat ID</span><input type="text" value={config.chat_id} onChange={e => setConfig(current => ({ ...current, chat_id: e.target.value }))} placeholder="Personal or group Chat ID" /></label>
      <label className="settings-toggle"><input type="checkbox" checked={config.enabled} onChange={e => setConfig(current => ({ ...current, enabled: e.target.checked }))} /><span><strong>Enable Telegram Integration</strong><small>Master switch for all automated notifications.</small></span></label>
      <div className="telegram-credential-state"><span>Bot Token: <strong>{config.bot_configured ? 'Configured' : 'Not configured'}</strong></span><span>Chat ID: <strong>{config.chat_id ? 'Configured' : 'Not configured'}</strong></span></div>
    </section>
    <section className="panel telegram-settings-card">
      <h3>Trade Lifecycle Notifications</h3>
      {toggle('telegramPaperTradeEntryEnabled', 'Paper trade entries', 'Send a message when a paper trade is created.')}
      {toggle('telegramPaperTradeExitEnabled', 'Paper trade exits', 'Send exit price, exit reason and realized P&L.')}
      {toggle('telegramLiveFillEnabled', 'Live broker fills', 'Notify for broker-confirmed executions, not merely submitted orders.')}
      {field('telegramLiveFillPollSeconds', 'Broker fill polling interval (seconds)', 'number', 'How often the Kite trade book is checked. Allowed: 5–300 seconds.', 5, 300)}
    </section>
    <section className="panel telegram-settings-card">
      <h3>Profit / Loss Threshold Alerts</h3>
      {toggle('telegramPnlAlertsEnabled', 'Enable P&L threshold alerts', 'Alert when an open trade crosses the profit or loss threshold.')}
      {field('telegramPnlAlertThreshold', 'P&L threshold (₹)', 'number', 'Absolute per-trade threshold for both profit and loss alerts.', 1, 100000000)}
      {field('telegramPnlAlertCheckSeconds', 'P&L check interval (seconds)', 'number', 'Polling interval for P&L threshold checks. Allowed: 5–300 seconds.', 5, 300)}
      {toggle('telegramPnlAlertRearmEnabled', 'Re-arm after returning inside threshold', 'Allow another alert if P&L returns inside the threshold and crosses again.')}
    </section>
    <section className="panel telegram-settings-card">
      <h3>Active Trade Summary</h3>
      {toggle('telegramActiveSummaryEnabled', 'Enable active-trade summaries', 'Send periodic open-trade and available P&L summary during market hours.')}
      {field('telegramActiveSummaryIntervalMinutes', 'Summary interval (minutes)', 'number', 'Allowed: 5–180 minutes.', 5, 180)}
      {field('telegramActiveSummaryStartTime', 'Summary start time (IST)', 'time', '24-hour local exchange time.')}
      {field('telegramActiveSummaryEndTime', 'Summary end time (IST)', 'time', '24-hour local exchange time; exclusive.')}
    </section>
    <section className="panel telegram-settings-card">
      <h3>Daily Trading Summary</h3>
      {toggle('telegramDailySummaryEnabled', 'Enable daily summary', 'Send trade counts and available realized/unrealized P&L once per weekday.')}
      {field('telegramDailySummaryTime', 'Daily summary time (IST)', 'time', '24-hour time; default 15:45.')}
    </section>
    <section className="panel telegram-settings-card">
      <h3>Delivery & Retry Policy</h3>
      {field('telegramRequestTimeoutSeconds', 'Telegram request timeout (seconds)', 'number', 'HTTP timeout per delivery attempt. Allowed: 5–60 seconds.', 5, 60)}
      {field('telegramMaxDeliveryAttempts', 'Maximum delivery attempts', 'number', 'Messages are marked failed after this many attempts. Allowed: 1–10.', 1, 10)}
      {field('telegramRetryDelay1Seconds', 'Retry delay after attempt 1 (seconds)', 'number', 'First retry backoff.', 1, 3600)}
      {field('telegramRetryDelay2Seconds', 'Retry delay after attempt 2 (seconds)', 'number', 'Second retry backoff.', 1, 3600)}
      {field('telegramRetryDelay3Seconds', 'Retry delay after attempt 3 (seconds)', 'number', 'Third retry backoff.', 1, 3600)}
      {field('telegramRetryDelay4Seconds', 'Retry delay after attempt 4+ (seconds)', 'number', 'Final retry backoff used for later attempts.', 1, 3600)}
      {field('telegramDispatcherIdlePollSeconds', 'Idle queue poll (seconds)', 'number', 'How often the dispatcher checks an empty queue.', 1, 60)}
      {field('telegramDispatcherActivePollMilliseconds', 'Active queue poll (milliseconds)', 'number', 'Delay after successfully delivering a queued message.', 100, 5000)}
    </section>
    <section className="panel telegram-settings-card">
      <h3>System Alerts</h3>
      {toggle('telegramSystemAlertsEnabled', 'Enable system alerts', 'Forward application ERROR or CRITICAL events to Telegram.')}
      <label className="settings-control"><span>Minimum severity</span><select value={config.notifications.telegramSystemAlertSeverity} onChange={e => changeNotification('telegramSystemAlertSeverity', e.target.value)}><option value="ERROR">ERROR and CRITICAL</option><option value="CRITICAL">CRITICAL only</option></select><small>Secrets and stack traces are not included in alert messages.</small></label>
      {field('telegramSystemAlertCooldownMinutes', 'Duplicate alert cooldown (minutes)', 'number', 'Suppress repeated matching log events during this period. Allowed: 1–1440 minutes.', 1, 1440)}
    </section>
    </div>
    <div className="settings-actions">
      <button type="button" className="button primary" onClick={save} disabled={saving || testing}>{saving ? 'Saving…' : 'Save Telegram Settings'}</button>
      <button type="button" className="button secondary" onClick={sendTest} disabled={testing || saving || !config.enabled || !config.bot_configured || !config.chat_id.trim()}>{testing ? 'Sending…' : 'Send Test Message'}</button>
      <button type="button" className="button secondary" onClick={load} disabled={saving || testing}>Refresh Status</button>
    </div>
    <p className="settings-ui-only-note">The Bot Token is encrypted at rest using KITE_TOKEN_ENCRYPTION_KEY. Keep that key private and backed up.</p>
  </div>;
}
function SystemLogsViewer() {
  const [items,setItems]=useState([]),[loading,setLoading]=useState(false),[category,setCategory]=useState(''),[severity,setSeverity]=useState(''),[symbol,setSymbol]=useState(''),[reviewed,setReviewed]=useState('false'),[expanded,setExpanded]=useState({});
  const load=useCallback(async()=>{setLoading(true);try{const p=new URLSearchParams();if(category)p.set('category',category);if(severity)p.set('severity',severity);if(symbol.trim())p.set('symbol',symbol.trim());if(reviewed!=='')p.set('reviewed',reviewed);const d=await api('/logs?'+p.toString());setItems(d.items||[]);}catch(e){setItems([]);}finally{setLoading(false);}},[category,severity,symbol,reviewed]);
  useEffect(()=>{load();const t=setInterval(load,15000);return()=>clearInterval(t);},[load]);
  const review=async id=>{try{await api('/logs/'+id+'/review',{method:'PATCH'});load();}catch(e){}};
  return <div className="panel settings-section"><h2>System Logs</h2><p className="settings-intro">Persisted application diagnostics. Reviewing an event does not retry or submit trades.</p>
  <div className="settings-grid"><label className="settings-control">Category<select value={category} onChange={e=>setCategory(e.target.value)}><option value="">All</option>{['AUTOTRENDER','KITE_EXECUTION','API','WEBSOCKET','WORKER','SYSTEM','TRADE','MARKET_DATA','NOTIFICATION'].map(x=><option key={x}>{x}</option>)}</select></label>
  <label className="settings-control">Severity<select value={severity} onChange={e=>setSeverity(e.target.value)}><option value="">All</option>{['INFO','WARNING','ERROR','CRITICAL'].map(x=><option key={x}>{x}</option>)}</select></label>
  <label className="settings-control">Symbol<input value={symbol} onChange={e=>setSymbol(e.target.value)} placeholder="Filter symbol"/></label>
  <label className="settings-control">Review status<select value={reviewed} onChange={e=>setReviewed(e.target.value)}><option value="">All</option><option value="false">Unreviewed</option><option value="true">Reviewed</option></select></label></div>
  <div className="settings-actions"><button className="button secondary" onClick={load} disabled={loading}>{loading?'Refreshing…':'Refresh'}</button><button className="button secondary" onClick={async()=>{try{await api('/logs/test', {method:'POST'});load();}catch(e){alert('Test log failed: '+e.message);}}}>Create test log</button></div>
  {items.length===0?<p>{loading?'Loading logs…':'No matching log entries. This feed will show persisted events recorded by the application.'}</p>:<div style={{overflowX:'auto'}}><table className="settings-table"><thead><tr><th>Time</th><th>Category</th><th>Severity</th><th>Symbol</th><th>Message</th><th>Status</th><th></th></tr></thead><tbody>{items.map(x=><React.Fragment key={x.id}><tr><td>{String(x.created_at||'').replace('T',' ')}</td><td>{x.category}</td><td>{x.severity}</td><td>{x.symbol||'—'}</td><td>{x.message}</td><td>{x.reviewed?'Reviewed':'Open'}</td><td><button className="button secondary" onClick={()=>setExpanded(v=>({...v,[x.id]:!v[x.id]}))}>Details</button>{!x.reviewed&&<button className="button secondary" onClick={()=>review(x.id)}>Mark reviewed</button>}</td></tr>{expanded[x.id]&&<tr><td colSpan="7"><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{x.details||'No technical details'}</pre></td></tr>}</React.Fragment>)}</tbody></table></div>}
  </div>;
}


function SwingTradeSettings({ value, change }) {
  const select = (key, label, options, help) => (
    <div className="settings-control swing-button-control" key={key}>
      <span>{label}</span>
      <div className="swing-choice-buttons" role="group" aria-label={label}>
        {options.map(([optionValue, optionLabel]) => (
          <button
            className={`swing-choice-button ${String(value(key) ?? options[0][0]) === optionValue ? 'active' : ''}`}
            type="button"
            key={optionValue}
            aria-pressed={String(value(key) ?? options[0][0]) === optionValue}
            onClick={() => change(key, optionValue)}
          >
            {optionLabel}
          </button>
        ))}
      </div>
      {help && <small>{help}</small>}
    </div>
  );
  const input = (key, label, fallback, help, min = 0, step = '1') => (
    <label className="settings-control" key={key}>
      <span>{label}</span>
      <input type="number" min={min} step={step} value={value(key) ?? fallback} onChange={(event) => change(key, event.target.value)} />
      {help && <small>{help}</small>}
    </label>
  );
  const toggle = (key, label, help) => (
    <label className="settings-toggle" key={key}>
      <input type="checkbox" checked={Boolean(value(key))} onChange={(event) => change(key, event.target.checked)} />
      <span><strong>{label}</strong>{help && <small>{help}</small>}</span>
    </label>
  );
  const sideCard = (side, title, tone) => {
    const prefix = 'swing' + side;
    const instrument = value(prefix + 'Instrument');
    const isOptions = instrument === 'OPTIONS';
    const isFutures = instrument === 'FUTURES';
    const isCash = instrument === 'CASH';
    return <section className={'panel swing-config-card swing-config-' + tone} key={side}>
      <div className="panel-header"><div><div className="eyebrow">{side === 'Bullish' ? '01 · LONG BIAS' : '02 · SHORT BIAS'}</div><h3>{title}</h3></div></div>
      <div className="settings-grid">
        {select(prefix + 'Instrument', 'Trade Instrument', [['CASH','Cash Equity'],['FUTURES','Futures'],['OPTIONS','Options'],['DISABLED','Disabled — Ignore signal']])}
        {select(prefix + 'QuantityMode', 'Quantity Mode', [['FIXED','Fixed Quantity / Lots'],['CAPITAL','Capital Based']])}
        {isOptions && <>
          {select(prefix + 'OptionStrategy', 'Option Strategy', side === 'Bullish' ? [['BUY_CE','Buy CE'],['SELL_PE','Sell PE']] : [['BUY_PE','Buy PE'],['SELL_CE','Sell CE']])}
          {select(prefix + 'StrikeSelection', 'Strike Selection', [['ATM','ATM'],['ITM1','ITM 1'],['ITM2','ITM 2'],['OTM1','OTM 1'],['OTM2','OTM 2']])}
          {select(prefix + 'Expiry', 'Option Expiry', [['NEAREST','Nearest Expiry'],['NEXT','Next Expiry'],['SPECIFIC','Specific Expiry']])}
          {value(prefix + 'Expiry') === 'SPECIFIC' && <label className="settings-control"><span>Specific Expiry Date</span><input type="date" value={value(prefix + 'SpecificExpiry') || ''} onChange={(event) => change(prefix + 'SpecificExpiry', event.target.value)} /></label>}
        </>}
        {isFutures && <>
          {select(prefix + 'Expiry', 'Futures Expiry', [['NEAREST','Nearest Expiry'],['NEXT','Next Expiry'],['SPECIFIC','Specific Expiry']])}
          {value(prefix + 'Expiry') === 'SPECIFIC' && <label className="settings-control"><span>Specific Expiry Date</span><input type="date" value={value(prefix + 'SpecificExpiry') || ''} onChange={(event) => change(prefix + 'SpecificExpiry', event.target.value)} /></label>}
        </>}
        {(isCash || isFutures || isOptions) && value(prefix + 'QuantityMode') === 'FIXED' && input(prefix + 'Quantity', isCash ? 'Quantity (Shares)' : 'Quantity (Lots)', 1, 'Number of shares or lots.', 1)}
        {(isCash || isFutures || isOptions) && value(prefix + 'QuantityMode') === 'CAPITAL' && input(prefix + 'Capital', 'Capital Allocation (₹)', 50000, 'Maximum capital allocated to this signal.', 1, '100')}
        {(isCash || isFutures || isOptions) && select(prefix + 'Product', 'Product Type', isCash ? [['MIS','MIS — Intraday'],['CNC','CNC — Delivery']] : [['MIS','MIS — Intraday'],['NRML','NRML — Carry Forward']])}
        {(isCash || isFutures || isOptions) && select(prefix + 'OrderType', 'Order Type', [['MARKET','Market'],['LIMIT','Limit']])}
      </div>
      {instrument === 'DISABLED' && <p className="settings-intro">This signal side will be ignored.</p>}{instrument !== 'DISABLED' && <p className="settings-intro">Paper execution reads the selected option strategy, strike selection, expiry, product and order type. The selected combination must resolve to a valid Kite contract and fresh quote.</p>}
      {isCash && side === 'Bearish' && <p className="settings-intro">Cash SELL orders require an intraday product or sufficient holdings for delivery. Order eligibility will be checked before execution.</p>}
    </section>;
  };
  return <div className="swing-trade-settings">
    <p className="settings-intro">Configure Bullish and Bearish signals independently. Settings are saved to the shared application settings store. PAPER mode currently supports automatic long-option entries when fresh Kite option quotes are available. Live mode is not yet enabled for Swing execution.</p>
    <section className="panel swing-common-card">
      <div className="panel-header"><div><div className="eyebrow">Global Control</div><h3>Automatic Trading</h3></div></div>
      <div className="swing-common-grid">
        {toggle('swingAutoTradingEnabled', 'Enable Swing automatic trading', 'Master switch for automatic Swing entries. Keep OFF until PAPER behavior has been validated.')}
        {select('swingExecutionMode', 'Swing Execution Mode', [['PAPER','Paper Trading'],['LIVE','Live Trading']], 'PAPER is currently supported. LIVE is fail-closed until Swing-specific broker order reconciliation and exits are implemented.')}
      </div>
    </section>
    <div className="swing-sides-grid">{sideCard('Bullish','Bullish Signal Configuration','bullish')}{sideCard('Bearish','Bearish Signal Configuration','bearish')}</div>
    <section className="panel swing-common-card swing-risk-panel">
      <div className="panel-header"><div><div className="eyebrow">Shared Limits</div><h3>Risk Management</h3></div></div>
      <div className="swing-risk-layout">
        <section className="swing-risk-section">
          <h4>Trade Limits</h4>
          <div className="swing-risk-fields">
            {input('swingMaxConcurrentTrades','Maximum Concurrent Trades',5,'Maximum number of simultaneously open Swing trades.',1)}
            {input('swingMaxCapitalPerTrade','Maximum Capital per Trade (₹)',50000,'Hard capital ceiling per new Swing trade.',1,'100')}
            {input('swingMaxDailyLoss','Maximum Daily Loss (₹)',5000,'Block new Swing entries after this realized + unrealized loss threshold.',1,'100')}
            {input('swingMaxTradesPerSymbol','Maximum Trades per Symbol',1,'Prevents repeated entries in the same underlying.',1)}
          </div>
        </section>
        <section className="swing-risk-section">
          <h4>Risk Parameters</h4>
          <div className="swing-risk-fields">
            <div className="swing-risk-field">{input('swingStopLoss','Initial Stop Loss',10,'Initial stop-loss distance.',0.01,'any')}{select('swingStopLossUnit','Stop Loss Unit',[['PERCENTAGE','Percentage (%)'],['POINTS','Points']])}</div>
            <div className="swing-risk-field">{input('swingTarget','Target',15,'Initial target distance.',0.01,'any')}{select('swingTargetUnit','Target Unit',[['PERCENTAGE','Percentage (%)'],['POINTS','Points']])}</div>
            <div className="swing-risk-field">{input('swingTrailingDistance','Trailing SL Distance',10,'Distance maintained behind the best favourable price.',0.01,'any')}{select('swingTrailingUnit','Trailing SL Unit',[['PERCENTAGE','Percentage (%)'],['POINTS','Points']])}</div>
          </div>
        </section>
        <section className="swing-risk-section swing-session-section">
          <h4>Trading Session</h4>
          <div className="swing-risk-fields">
            <label className="settings-control"><span>Entry Start Time (IST)</span><input type="time" value={value('swingEntryStartTime') || '09:30'} onChange={(event) => change('swingEntryStartTime', event.target.value)} /></label>
            <label className="settings-control"><span>Entry Cutoff Time (IST)</span><input type="time" value={value('swingEntryEndTime') || '15:00'} onChange={(event) => change('swingEntryEndTime', event.target.value)} /></label>
          </div>
          <div className="swing-common-grid swing-session-toggles">
            {toggle('swingTrailingEnabled','Enable Trailing Stop Loss','When disabled, use fixed target and fixed stop-loss (L-FT-FSL).')}
            {toggle('swingReentryEnabled','Allow Re-entry','Allow another trade after a previous trade in the same symbol has closed, subject to all limits.')}
          </div>
        </section>
      </div>
    </section>
  </div>;
}

function SettingsPanel() {
  const [tab, setTab] = useState('market-intelligence');
  const [securityTab, setSecurityTab] = useState('sessions');
  const [settings, setSettings] = useState({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  const defaults = useMemo(() => {
    const values = {};
    for (const fields of Object.values(SETTINGS_FIELDS)) {
      for (const field of fields) values[field[0]] = field[3];
    }
    Object.assign(values, {
      executionMode: 'PAPER',
      autoTrenderDashboardIndices: { Nifty: true, BankNifty: true, Sensex: true, FinNifty: true },
      optionChainSymbolWhitelist: [],
      optionChainSymbolBlacklist: [],
      showTradeDetailsByDefault: false,
      kiteUnderlying: 'NIFTY',
      kiteStrikeCount: 10,
      kiteAutoLoginEnabled: true,
      kiteSessionResetEnabled: true,
      kiteSessionResetTime: '23:00',
      kiteSessionResetTimezone: 'Asia/Kolkata',
      tradingAccounts: [],
      portfolios: [],
      swingAutoTradingEnabled: false,
      swingExecutionMode: 'PAPER',
      swingBullishInstrument: 'OPTIONS',
      swingBullishQuantityMode: 'FIXED',
      swingBullishOptionStrategy: 'BUY_CE',
      swingBullishStrikeSelection: 'ATM',
      swingBullishExpiry: 'NEAREST',
      swingBullishSpecificExpiry: '',
      swingBullishQuantity: '1',
      swingBullishCapital: '50000',
      swingBullishProduct: 'MIS',
      swingBullishOrderType: 'MARKET',
      swingBearishInstrument: 'OPTIONS',
      swingBearishQuantityMode: 'FIXED',
      swingBearishOptionStrategy: 'BUY_PE',
      swingBearishStrikeSelection: 'ATM',
      swingBearishExpiry: 'NEAREST',
      swingBearishSpecificExpiry: '',
      swingBearishQuantity: '1',
      swingBearishCapital: '50000',
      swingBearishProduct: 'MIS',
      swingBearishOrderType: 'MARKET',
      swingMaxConcurrentTrades: '5',
      swingMaxCapitalPerTrade: '50000',
      swingMaxDailyLoss: '5000',
      swingStopLoss: '10',
      swingStopLossUnit: 'PERCENTAGE',
      swingTarget: '15',
      swingTargetUnit: 'PERCENTAGE',
      swingTrailingDistance: '10',
      swingTrailingUnit: 'PERCENTAGE',
      swingMaxTradesPerSymbol: '1',
      swingEntryStartTime: '09:30',
      swingEntryEndTime: '15:00',
      swingTrailingEnabled: true,
      swingReentryEnabled: false,
    });
    return values;
  }, []);

  useEffect(() => {
    let active = true;
    api('/settings').then((result) => {
      if (active) {
        const saved = result.settings || {};
        const savedRefreshSeconds = Number(saved.autoTrenderRefreshSeconds ?? 60);
        setSettings({ ...defaults, ...saved, autoTrenderRefreshSeconds: String(savedRefreshSeconds === 5 ? 60 : savedRefreshSeconds) });
      }
    }).catch((e) => {
      if (active) { setSettings(defaults); setError('Could not load saved settings from MySQL: ' + e.message); }
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [defaults]);

  const value = (key) => settings[key] === undefined ? defaults[key] : settings[key];
  const change = (key, next) => setSettings((current) => ({ ...current, [key]: next }));
  const addTradingAccount = () => {
    const name = String(value('accountName') || '').trim();
    const brokerAccountId = String(value('brokerAccountId') || '').trim();
    if (!name || !brokerAccountId) { setError('Trading Account requires both Account Name and Broker Account ID.'); return; }
    if (!value('enableApiPlatform') && !value('enableAutoTrender')) { setError('Enable at least one intelligence provider: APIPLATFORM or AutoTrender.'); return; }
    const account = { accountId: 'acct-' + Date.now(), name, broker: value('broker') || 'KITE', brokerAccountId, status: value('accountStatus') || 'ACTIVE', intelligenceProviders: [value('enableApiPlatform') ? 'APIPLATFORM' : null, value('enableAutoTrender') ? 'AutoTrender' : null].filter(Boolean) };
    change('tradingAccounts', [...(value('tradingAccounts') || []), account]);
    setMessage('Trading Account added to pending settings. Click Save settings to persist.');
    setError('');
  };
  const addPortfolio = () => {
    const name = String(value('portfolioName') || '').trim();
    if (!name) { setError('Portfolio Name is required.'); return; }
    change('portfolios', [...(value('portfolios') || []), { portfolioId: 'portfolio-' + Date.now(), accountName: value('accountName') || 'Unassigned account', name, description: value('portfolioDescription') || '', baseCurrency: value('portfolioBaseCurrency') || 'INR', status: value('portfolioStatus') || 'ACTIVE' }]);
    setMessage('Portfolio added to pending settings. Click Save settings to persist.');
    setError('');
  };
  const removeAccount = (accountId) => change('tradingAccounts', (value('tradingAccounts') || []).filter((item) => item.accountId !== accountId));
  const removePortfolio = (portfolioId) => change('portfolios', (value('portfolios') || []).filter((item) => item.portfolioId !== portfolioId));

  const save = async () => {
    setSaving(true); setMessage(''); setError('');
    const start = String(value('autoTrenderEntryStartTime') || '');
    const end = String(value('autoTrenderEntryEndTime') || '');
    const validTime = (candidate) => /^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(candidate);
    if (!validTime(start) || !validTime(end)) {
      setError('AutoTrender entry times must use valid 24-hour HH:MM values.');
      setSaving(false);
      return;
    }
    if (start >= end) {
      setError('AutoTrender Entry End Time must be later than the start time.');
      setSaving(false);
      return;
    }
    const refreshSeconds = Number(value('autoTrenderRefreshSeconds'));
    if (!Number.isInteger(refreshSeconds) || refreshSeconds < 5 || refreshSeconds > 300) {
      setError('AutoTrender Refresh Interval must be a whole number between 5 and 300 seconds.');
      setSaving(false);
      return;
    }
    try {
      const result = await api('/settings', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ settings }) });
      // Save silently; do not display a success banner.
    } catch (e) { setError(e.message || 'Unable to save settings.'); }
    finally { setSaving(false); }
  };

  const fieldControl = (field) => {
    const [key, label, type, fallback, help, extra] = field;
    const current = value(key);
    if (type === 'boolean') return <label className="settings-toggle" key={key}><input type="checkbox" checked={Boolean(current)} onChange={(e) => change(key, e.target.checked)} /><span><strong>{label}</strong><small>{help}</small></span></label>;
    if (type === 'select') { const options = Array.isArray(extra) ? extra : String(extra || '').split(';').filter(Boolean); return <label className="settings-control" key={key}><span>{label}</span><select value={current} onChange={(e) => change(key, e.target.value)}>{options.map((item) => { const [v, name] = item.split('|'); return <option key={v} value={v}>{name || v}</option>; })}</select>{help && <small>{help}</small>}</label>; }
    return <label className="settings-control" key={key}><span>{label}</span><input type={type} min={type === 'number' ? extra : undefined} max={key === 'autoTrenderRefreshSeconds' ? 300 : undefined} step={type === 'number' ? 'any' : undefined} value={current ?? fallback} onChange={(e) => change(key, type === 'number' ? e.target.value : e.target.value)} />{help && <small>{help}</small>}</label>;
  };

  return <section className="settings-page">
    <nav className="settings-tabs" aria-label="Settings sections">{SETTINGS_TABS.map(([id, label]) => <button type="button" key={id} className={tab === id ? 'active' : ''} onClick={() => setTab(id)}>{label}</button>)}</nav>
    {error && <div className="error-banner"><strong>Settings issue</strong><span>{error}</span></div>}
    {message && <div className="settings-success">{message}</div>}
    {loading ? <section className="panel settings-section">Loading saved settings…</section> : <section className="panel settings-section">
      {tab === 'autotrend-diagnostics' && <><h2>AutoTrender Diagnostics UI</h2><p className="settings-intro">Live diagnostics served by the backend.</p><div style={{display:'flex',justifyContent:'flex-end',marginBottom:12}}><button type="button" className="button secondary" onClick={()=>{const frame=document.getElementById('autotrender-diagnostics-frame');if(frame)frame.src='/api/v1/autotrender/diagnostics-ui';}}>Reload diagnostics</button></div><iframe id="autotrender-diagnostics-frame" title="AutoTrender diagnostics" src="/api/v1/autotrender/diagnostics-ui" style={{width:'100%',height:'calc(100vh - 240px)',minHeight:700,border:'1px solid var(--border)',borderRadius:10,background:'var(--panel)'}} /></>}
      {tab === 'security' && <>
        <h2>Security &amp; Access</h2>
        <p className="settings-intro">Review signed-in devices, revoke sessions, and manage application user access.</p>
        <nav className="settings-tabs" aria-label="Security settings sections">
          <button type="button" className={securityTab === 'sessions' ? 'active' : ''} onClick={() => setSecurityTab('sessions')}>Login Sessions</button>
          <button type="button" className={securityTab === 'users' ? 'active' : ''} onClick={() => setSecurityTab('users')}>User Access</button>
        </nav>
        {securityTab === 'sessions' ? <Sessions /> : <UserAccess />}
      </>}
      {tab === 'trading-mode' && <><h2>Trading Mode</h2><div className="settings-control"><span>Execution Mode</span><div role="group" aria-label="Execution Mode" style={{display:"inline-flex",gap:6,marginTop:8}}><button type="button" aria-pressed={value('executionMode') === 'PAPER'} onClick={() => change('executionMode', 'PAPER')} style={{padding:"10px 24px",borderRadius:8,border:"1px solid var(--border)",fontWeight:800,background:value('executionMode') === 'PAPER' ? "#16a34a" : "var(--panel)",color:value('executionMode') === 'PAPER' ? "#fff" : "var(--text)"}}>Paper</button><button type="button" aria-pressed={value('executionMode') === 'REAL'} onClick={() => change('executionMode', 'REAL')} style={{padding:"10px 24px",borderRadius:8,border:"1px solid var(--border)",fontWeight:800,background:value('executionMode') === 'REAL' ? "#dc2626" : "var(--panel)",color:value('executionMode') === 'REAL' ? "#fff" : "var(--text)"}}>Real</button></div><small>Paper mode is the safe default. This setting does not itself enable live order placement.</small></div><label className="settings-toggle"><input type="checkbox" checked={Boolean(value('showTradeDetailsByDefault'))} onChange={(e) => change('showTradeDetailsByDefault', e.target.checked)} /><span><strong>Show Trade Details by default</strong><small>Controls the default visibility of trade notes and conditions.</small></span></label></>}
      {tab === 'accounts' && <><h2>Trading Accounts</h2><p className="settings-intro">Each account represents one broker account. Configure one broker and enable at least one intelligence provider. Credentials and runtime tokens are not stored in this business record.</p><div className="settings-grid">
        {fieldControl(['accountName','Account Name','text','','Required display name.'])}
        {fieldControl(['broker','Broker','select','KITE','Exactly one broker per account.',['KITE|Kite']])}
        {fieldControl(['brokerAccountId','Broker Account ID','text','','Broker-side account/login identifier.'])}
        {fieldControl(['accountStatus','Account Status','select','ACTIVE','','ACTIVE|ACTIVE;INACTIVE|INACTIVE'])}
        {fieldControl(['enableApiPlatform','Enable APIPLATFORM','boolean',true,'Enable Market Intelligence provider access.'])}
        {fieldControl(['enableAutoTrender','Enable AutoTrender','boolean',true,'Enable AutoTrender provider access.'])}
      </div><p className="settings-intro">The account form is configuration-only in this first UI pass; persistent account CRUD and account listing require the dedicated Trading Account API/model phase.</p><h3>Provider Configuration</h3><div className="provider-config-list"><div><strong>Kite Connect</strong><span>API key, API secret, redirect URL, token-encryption key and access-token handling</span><code>KITE_API_KEY · KITE_API_SECRET · KITE_REDIRECT_URL · KITE_TOKEN_ENCRYPTION_KEY</code></div><div><strong>APIPLATFORM</strong><span>Provider username/password and shared runtime session</span><code>APIPLATFORM_USERNAME · APIPLATFORM_PASSWORD</code></div><div><strong>AutoTrender</strong><span>Provider username/password and authentication status</span><code>AUTOTRENDER_USERNAME · AUTOTRENDER_PASSWORD</code></div></div><p className="settings-intro">Secret values are intentionally not editable or returned by this UI. Configure them in backend/.env; runtime sessions remain owned by the provider/session layer.</p><div className="settings-actions"><button type="button" className="button secondary" onClick={addTradingAccount}>Add Trading Account</button></div><div className="settings-record-list"><h3>Configured Trading Accounts ({(value('tradingAccounts') || []).length})</h3>{(value('tradingAccounts') || []).map((account) => <div key={account.accountId}><span><strong>{account.name}</strong><small>{account.broker} · {account.brokerAccountId} · {account.intelligenceProviders.join(' + ')}</small></span><button type="button" className="button secondary" onClick={() => removeAccount(account.accountId)}>Remove</button></div>)}{!(value('tradingAccounts') || []).length && <p className="settings-intro">No Trading Accounts added yet.</p>}</div><h3>Portfolios</h3><div className="settings-grid">
        {fieldControl(['portfolioName','Portfolio Name','text','Swing Trading','Logical trading mandate within the selected account.'])}
        {fieldControl(['portfolioStatus','Portfolio Status','select','ACTIVE','','ACTIVE|ACTIVE;INACTIVE|INACTIVE'])}
        {fieldControl(['portfolioBaseCurrency','Base Currency','select','INR','','INR|INR'])}
        {fieldControl(['portfolioDescription','Portfolio Description','text','','Optional description.'])}
      </div><div className="settings-actions"><button type="button" className="button secondary" onClick={addPortfolio}>Add Portfolio</button></div><div className="settings-record-list"><h3>Configured Portfolios ({(value('portfolios') || []).length})</h3>{(value('portfolios') || []).map((portfolio) => <div key={portfolio.portfolioId}><span><strong>{portfolio.name}</strong><small>{portfolio.accountName} · {portfolio.baseCurrency} · {portfolio.status}</small></span><button type="button" className="button secondary" onClick={() => removePortfolio(portfolio.portfolioId)}>Remove</button></div>)}{!(value('portfolios') || []).length && <p className="settings-intro">No Portfolios added yet.</p>}</div></>}
      {tab === 'market-intelligence' && <><h2>Market Intelligence</h2><div className="settings-grid">{SETTINGS_FIELDS['market-intelligence'].map(fieldControl)}</div><h2 className="swing-settings-title">Swing Trade Settings</h2><SwingTradeSettings value={value} change={change} /></>}
      {tab === 'option-chain' && <><h2>Option Chain</h2><div className="settings-grid">{SETTINGS_FIELDS['option-chain'].map(fieldControl)}</div><div className="settings-grid">
        {fieldControl(['kiteUnderlying','Default Option Chain Underlying','select','NIFTY','','NIFTY|NIFTY;BANKNIFTY|BANKNIFTY;FINNIFTY|FINNIFTY;SENSEX|SENSEX'])}
        {fieldControl(['kiteStrikeCount','Strikes Each Side','select',10,'Number of strikes on either side.',['5|5','10|10','15|15','20|20','30|30']])}
      </div></>}
      {tab === 'symbol-whitelist' && <><h2>Option Chain Symbol Whitelist / Blacklist</h2><p className="settings-intro">Maintain symbols explicitly allowed or excluded from the option-chain universe. Separate symbols with commas.</p>{fieldControl(['optionChainSymbolWhitelistText','Whitelist Symbols','text',(value('optionChainSymbolWhitelist') || []).join(', '),'Comma-separated allow-list.'])}{fieldControl(['optionChainSymbolBlacklistText','Blacklist Symbols','text',(value('optionChainSymbolBlacklist') || []).join(', '),'Comma-separated block-list.'])}<div className="settings-grid">{fieldControl(['optionChainSymbolLetter','Filter by Initial Letter','select','ALL','','ALL|All letters;A|A;B|B;C|C;D|D;E|E;F|F;G|G;H|H;I|I;J|J;K|K;L|L;M|M;N|N;O|O;P|P;Q|Q;R|R;S|S;T|T;U|U;V|V;W|W;X|X;Y|Y;Z|Z'])}{fieldControl(['optionChainSymbolStatus','Symbol Status Filter','select','ALL','','ALL|All;ACTIVE|Active;INACTIVE|Inactive'])}</div></>}
      {tab === 'autotrend' && <>
        <h2>AutoTrender</h2>
        <p className="settings-intro">Configure refresh behavior, data freshness, signal qualification, entry timing, and the indices shown on the dashboard.</p>
        <div className="autotrend-settings-sections" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: '16px' }}>
          <section className="panel autotrend-settings-card">
            <div className="panel-header"><div><div className="eyebrow">01 · PROCESSING</div><h3>Refresh &amp; Evaluation</h3></div></div>
            <div className="settings-grid">
              {fieldControl(SETTINGS_FIELDS.autotrend[0])}
              {fieldControl(SETTINGS_FIELDS.autotrend[2])}
            </div>
            <p className="settings-intro">Controls how often the dashboard refreshes and how frequently the backend evaluates signals. These intervals are independent.</p>
          </section>
          <section className="panel autotrend-settings-card">
            <div className="panel-header"><div><div className="eyebrow">02 · DATA QUALITY</div><h3>Data Window &amp; Signal Freshness</h3></div></div>
            <div className="settings-grid">
              {fieldControl(SETTINGS_FIELDS.autotrend[1])}
              {fieldControl(SETTINGS_FIELDS.autotrend[3])}
            </div>
            <p className="settings-intro">Defines the requested intraday lookback window and the maximum age accepted for a signal.</p>
          </section>
          <section className="panel autotrend-settings-card">
            <div className="panel-header"><div><div className="eyebrow">03 · QUALIFICATION</div><h3>Signal Filters &amp; Thresholds</h3></div></div>
            <div className="settings-grid">
              {fieldControl(SETTINGS_FIELDS.autotrend[4])}
              {fieldControl(SETTINGS_FIELDS.autotrend[5])}
              {fieldControl(SETTINGS_FIELDS.autotrend[6])}
              {fieldControl(SETTINGS_FIELDS.autotrend[7])}
            </div>
          </section>
          <section className="panel autotrend-settings-card">
            <div className="panel-header"><div><div className="eyebrow">04 · ENTRY CONTROL</div><h3>Trading Session &amp; Entry Window</h3></div></div>
            <div className="settings-grid">
              {fieldControl(SETTINGS_FIELDS.autotrend[8])}
              {fieldControl(SETTINGS_FIELDS.autotrend[9])}
            </div>
            <p className="settings-intro">The start time is inclusive; the cutoff is exclusive. Times are interpreted in India Standard Time (IST).</p>
          </section>
          <section className="panel autotrend-settings-card">
            <div className="panel-header"><div><div className="eyebrow">05 · DASHBOARD</div><h3>Indices to Display</h3></div></div>
            <div className="settings-check-grid">{Object.entries(value('autoTrenderDashboardIndices') || {}).map(([name, enabled]) => <label className="settings-toggle" key={name}><input type="checkbox" checked={Boolean(enabled)} onChange={(e) => change('autoTrenderDashboardIndices', { ...(value('autoTrenderDashboardIndices') || {}), [name]: e.target.checked })} /><span><strong>{name}</strong><small>Show on AutoTrender dashboard</small></span></label>)}</div>
          </section>
        </div>
      </>}
      {tab === 'websocket' && <><h2>WebSocket</h2><p className="settings-intro">Connection status is runtime information. Subscription configuration is shown separately from secret credentials.</p><div className="settings-grid">{fieldControl(['kiteWebsocketEnabled','Enable Kite WebSocket startup','boolean',true,'Start the live quote feed when a valid Kite session is restored.'])}{fieldControl(['websocketReconnectSeconds','Reconnect Backoff (seconds)','number','5','Configured reconnect delay.','1'])}{fieldControl(['websocketMode','Subscription Mode','select','quote','','ltp|LTP;quote|Quote;full|Full'])}</div><div className="settings-ui-only-note">Live status is displayed in the top header. API keys, API secrets and access tokens must remain in backend environment configuration and encrypted session storage.</div></>}
      {tab === 'active-trades' && <>
        <h2>Active Trades</h2>
        <p className="settings-intro">Configure trade exit controls and the default target/stop-loss behavior for new trades.</p>
        <div className="market-session-settings-sections" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', alignItems: 'start', gap: '16px', width: '100%', minWidth: 0 }}>
          <section className="panel market-session-settings-card" style={{ width: '100%', minWidth: 0 }}>
            <div className="panel-header"><div><div className="eyebrow">01 · EXIT CONTROLS</div><h3>Trade Exit Settings</h3></div></div>
            <div className="settings-grid" style={{ gridTemplateColumns: 'minmax(0, 1fr)' }}>
              {fieldControl(SETTINGS_FIELDS['active-trades'][0])}
              {fieldControl(SETTINGS_FIELDS['active-trades'][8])}
              {fieldControl(SETTINGS_FIELDS['active-trades'][9])}
              {fieldControl(SETTINGS_FIELDS['active-trades'][10])}
            </div>
          </section>
          <section className="panel market-session-settings-card" style={{ width: '100%', minWidth: 0 }}>
            <div className="panel-header"><div><div className="eyebrow">02 · RISK MANAGEMENT</div><h3>Target &amp; Stop Loss Defaults</h3></div></div>
            <div className="settings-grid" style={{ gridTemplateColumns: 'repeat(2, minmax(0, 1fr))' }}>
              {fieldControl(SETTINGS_FIELDS['active-trades'][1])}
              {fieldControl(SETTINGS_FIELDS['active-trades'][2])}
              {fieldControl(SETTINGS_FIELDS['active-trades'][3])}
              {fieldControl(SETTINGS_FIELDS['active-trades'][4])}
              {fieldControl(SETTINGS_FIELDS['active-trades'][5])}
              {fieldControl(SETTINGS_FIELDS['active-trades'][6])}
              {fieldControl(SETTINGS_FIELDS['active-trades'][7])}
            </div>
            <div className="settings-ui-only-note">Global defaults apply to new trades. Existing trades should retain their entry-time strategy snapshot.</div>
          </section>
        </div>
      </>}
      {tab === 'market-session' && <>
        <h2>Market Session</h2>
        <p className="settings-intro">Configure the trading session boundaries and manage the daily Kite authentication session separately.</p>
        <div className="market-session-settings-sections" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', alignItems: 'start', gap: '16px', width: '100%', minWidth: 0 }}>
          <section className="panel market-session-settings-card" style={{ width: '100%', minWidth: 0 }}>
            <div className="panel-header"><div><div className="eyebrow">01 · TRADING HOURS</div><h3>Market Session Times</h3></div></div>
            <div className="settings-grid" style={{ gridTemplateColumns: 'minmax(0, 1fr)' }}>
              {SETTINGS_FIELDS['market-session'].map(fieldControl)}
            </div>
            <p className="settings-intro">Defines the configured market-session start and end times in IST.</p>
          </section>
          <section className="panel market-session-settings-card" style={{ width: '100%', minWidth: 0 }}>
            <div className="panel-header"><div><div className="eyebrow">02 · AUTHENTICATION</div><h3>Kite Session Management</h3></div></div>
            <div className="settings-grid">
              {fieldControl(['kiteAutoLoginEnabled','Automatic Kite Login','boolean',true,'Open the broker login flow when no valid session is available.'])}
              {fieldControl(['kiteSessionResetEnabled','Daily Kite Session Reset','boolean',true,'Expire the stored session at the configured time.'])}
              {fieldControl(['kiteSessionResetTime','Session Reset Time','time','23:00','Time uses the configured timezone.'])}
              {fieldControl(['kiteSessionResetTimezone','Session Reset Timezone','select','Asia/Kolkata','','Asia/Kolkata|Asia/Kolkata;UTC|UTC'])}
            </div>
            <p className="settings-intro">Control automatic login and optional daily session expiry, including the reset time and timezone.</p>
          </section>
        </div>
      </>}
      {tab === 'cache-viewer' && <CacheViewer />}
      {tab === 'instruments' && <InstrumentsViewer />}
      {tab === 'live-data-cache' && <LiveDataCacheViewer />}
      {tab === 'logs' && <SystemLogsViewer />}
      {tab === 'telegram' && <TelegramSettings />}
      {tab !== 'telegram' && tab !== 'logs' && <div className="settings-actions"><button className="button primary" onClick={save} disabled={saving}>{saving ? 'Saving…' : 'Save settings'}</button></div>}
    </section>}
  </section>;
}

function AutoTrenderHistoricalData({ autotrenderView, navigateApp, mins, autotrendSettings }) {
  const [exportStartDate, setExportStartDate] = useState('');
  const [exportEndDate, setExportEndDate] = useState('');
  const [exportLoading, setExportLoading] = useState(false);

  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [page, setPage] = useState(0);
  const [result, setResult] = useState({ snapshots: [], total: 0 });
  const [selected, setSelected] = useState(null);
  const [selectedIndex, setSelectedIndex] = useState('NIFTY');
  const [showIntradayDetails, setShowIntradayDetails] = useState(false);
  const [enterFilter, setEnterFilter] = useState('ALL');
  const [selectedIntradayTime, setSelectedIntradayTime] = useState(null);
  const [loading, setLoading] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState('');
  const [calculatedHistory, setCalculatedHistory] = useState({ rows: [], total: 0 });
  const [calculatedHistoryLoading, setCalculatedHistoryLoading] = useState(false);
  const pageSize = 50;

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = new URLSearchParams({ limit: String(pageSize), offset: String(page * pageSize) });
      if (startDate) params.set('start_date', startDate);
      if (endDate) params.set('end_date', endDate);
      setResult(await api('/autotrender/historical?' + params.toString()));
    } catch (e) {
      setError(e.message || 'Unable to load historical AutoTrender snapshots from MySQL.');
      setResult({ snapshots: [], total: 0 });
    } finally {
      setLoading(false);
    }
  }, [page, startDate, endDate]);

  useEffect(() => { load(); }, [load]);

  const exportHistoricalIntraday = async () => {
    if (exportLoading) return;
    if (exportStartDate && exportEndDate && exportStartDate > exportEndDate) { setError('Export start date must be on or before the end date.'); return; }
    setExportLoading(true); setError('');
    try {
      const params = new URLSearchParams({ mins: String(selected?.payload?.capture_interval_minutes || 5) });
      if (exportStartDate) params.set('start_date', exportStartDate);
      if (exportEndDate) params.set('end_date', exportEndDate);
      if (enterFilter !== 'ALL') params.set('enter', enterFilter);
      const response = await fetch(`${API}/api/v1/autotrender/indices/ALL/intraday/export?${params.toString()}`, { headers: { Accept: "text/csv" } });
      if (!response.ok) { const payload = await response.json().catch(() => ({})); throw new Error(typeof payload.detail === "string" ? payload.detail : `Export failed (${response.status})`); }
      const blob = await response.blob();
      const disposition = response.headers.get("Content-Disposition") || "";
      const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] || `all_indices_intraday_history.csv`;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a"); link.href = url; link.download = filename;
      document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
    } catch (e) { setError(e.message || "Unable to export historical intraday records."); }
    finally { setExportLoading(false); }
  };
  const openSnapshot = async (snapshot) => {
    setSelected(null);
    setDetailLoading(true);
    setError('');
    try {
      setSelected(await api('/autotrender/historical/' + encodeURIComponent(snapshot.snapshot_id)));
    } catch (e) {
      setError(e.message || 'Unable to load this historical snapshot.');
    } finally {
      setDetailLoading(false);
    }
  };
  // With the snapshot list removed from the UI, automatically open the newest
  // saved snapshot after the archive request completes. Navigation then moves
  // through the available saved dates instead of remaining disabled.
  useEffect(() => {
    const snapshots = result.snapshots || [];
    if (loading || selected || detailLoading || snapshots.length === 0) return;
    const newest = snapshots[0];
    if (newest?.snapshot_id) openSnapshot(newest);
  }, [result.snapshots, loading]);
  useEffect(() => {
    if (!selected?.trading_date || !selectedIndex) {
      setCalculatedHistory({ rows: [], total: 0 });
      return;
    }
    let active = true;
    setCalculatedHistoryLoading(true);
    api('/autotrender/indices/' + encodeURIComponent(selectedIndex) + '/intraday/history?trading_date=' + encodeURIComponent(selected.trading_date) + '&mins=' + encodeURIComponent(selected.payload?.capture_interval_minutes || 5))
      .then((data) => { if (active) setCalculatedHistory(data); })
      .catch((e) => { if (active) { setCalculatedHistory({ rows: [], total: 0 }); console.error('Unable to load persisted calculated intraday history:', e); } })
      .finally(() => { if (active) setCalculatedHistoryLoading(false); });
    return () => { active = false; };
  }, [selected?.trading_date, selectedIndex, selected?.payload?.capture_interval_minutes]);

  const historicalIntradayRows = useMemo(() => {
    const data = selected?.payload?.indices?.[selectedIndex]?.intraday;
    if (!data || data.error) return [];
    const candidate = data.data ?? data.rows ?? data.result;
    const sourceRows = Array.isArray(candidate) ? candidate : Array.isArray(data) ? data : candidate && typeof candidate === 'object' ? [candidate] : [];
    const normalizedRows = sourceRows.map((row) => ({
      ...row,
      time: row.time ?? row.Time ?? row.mtime ?? row.Mtime ?? '—',
      call: row.call ?? row.Call ?? null,
      put: row.put ?? row.Put ?? null,
      diff: row.diff ?? row.Diff ?? null,
      pcr: row.pcr ?? row.Pcr ?? row.PCR ?? null,
      price: row.price ?? row.Price ?? null,
      vwap: row.vwap ?? row.Vwap ?? row.vWap ?? row.VWAP ?? null,
      vwapSignal: row.vwapSignal ?? row.VwapSignal ?? row.vWapSignal ?? row.VWapSignal ?? null,
      optionSignal: row.optionSignal ?? row.OptionSignal ?? null,
    }));
    const derivedByTime = new Map(buildIntradayRows(normalizedRows, autotrendSettings).map((row) => [String(row.time || '').trim(), row]));
    const calculatedByTime = new Map((calculatedHistory.rows || []).map((row) => [String(row.time || '').trim(), row]));
    return normalizedRows.map((row) => {
      const key = String(row.time || '').trim();
      const derived = derivedByTime.get(key) || {};
      const calculated = calculatedByTime.get(key) || {};
      return {
        ...row,
        pcr: calculated.pcr ?? derived.pcr ?? row.pcr,
        price: calculated.price ?? derived.price ?? row.price,
        vwap: calculated.vwap ?? derived.vwap ?? row.vwap,
        vwapSignal: calculated.vwapSignal ?? derived.vwapSignal ?? row.vwapSignal,
        optionSignal: calculated.optionSignal ?? derived.optionSignal ?? row.optionSignal,
        // Recalculate historical decisions from original source fields using current rules.
        callStrength: derived.callStrength ?? null,
        putStrength: derived.putStrength ?? null,
        strengthDiff: derived.strengthDiff ?? null,
        buffer: derived.buffer ?? null,
        vwapPriceBufferPct: derived.buffer ?? null,
        enter: derived.enter ?? null,
      };
    });
  }, [selected, selectedIndex, calculatedHistory.rows, autotrendSettings]);

  const enterFilterValues = useMemo(() => {
    const values = new Set(historicalIntradayRows
      .map((row) => String(row.enter ?? '').trim().toUpperCase())
      .filter(Boolean));
    // Always show the three standard signal filters, even when a selected date
    // has zero records for one of those signals.
    const preferredOrder = ['BUY', 'SELL', 'WAIT'];
    return [
      ...preferredOrder,
      ...[...values].filter((value) => !preferredOrder.includes(value)).sort(),
    ];
  }, [historicalIntradayRows]);

  const filteredHistoricalIntradayRows = useMemo(() => (
    enterFilter === 'ALL'
      ? historicalIntradayRows
      : historicalIntradayRows.filter((row) => String(row.enter ?? '').trim().toUpperCase() === enterFilter)
  ), [historicalIntradayRows, enterFilter]);

  const formatDateTime = (value) => value ? new Date(/[zZ]|[+-]\d{2}:?\d{2}$/.test(value) ? value : value + '+05:30').toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' }) + ' IST' : '—';
  const first = result.total ? page * pageSize + 1 : 0;
  const last = Math.min((page + 1) * pageSize, result.total || 0);

  return <section className="historical-viewer">

    <section className="control-panel historical-control-panel">
      <div className="index-switch historical-index-switch" aria-label="Select historical index">
        {DEFAULT_INDICES.filter((value, position, values) => values.indexOf(value) === position && !['MIDCPNIFTY', 'BANKEX'].includes(value)).map((item) => <button key={item} type="button" className={selectedIndex === item ? 'selected' : ''} onClick={() => setSelectedIndex(item)}>{item}</button>)}
      </div>

      <div className="historical-date-control" aria-label="Selected trading date navigation">
        <button type="button" className="button secondary historical-date-arrow" aria-label="Previous available date (older)" title="Previous available date (older)" disabled={loading || !selected || (result.snapshots || []).findIndex((item) => item.trading_date === selected.trading_date) >= (result.snapshots || []).length - 1} onClick={() => {
          const dates = result.snapshots || [];
          const index = dates.findIndex((item) => item.trading_date === selected?.trading_date);
          if (index >= 0 && dates[index + 1]) openSnapshot(dates[index + 1]);
        }}>‹</button>
        <div className="historical-selected-date">
          <span className="eyebrow">Selected Trading Date</span>
          <strong>{selected?.trading_date ? new Date(selected.trading_date + 'T12:00:00').toLocaleDateString('en-GB', { weekday: 'long', day: '2-digit', month: 'long', year: 'numeric' }) : loading ? 'Loading dates…' : 'No saved dates'}</strong>
          {detailLoading && <span className="settings-intro">Loading records…</span>}
        </div>
        <button type="button" className="button secondary historical-date-arrow" aria-label="Next available date (newer)" title="Next available date (newer)" disabled={loading || !selected || (result.snapshots || []).findIndex((item) => item.trading_date === selected.trading_date) <= 0} onClick={() => {
          const dates = result.snapshots || [];
          const index = dates.findIndex((item) => item.trading_date === selected?.trading_date);
          if (index > 0 && dates[index - 1]) openSnapshot(dates[index - 1]);
        }}>›</button>
      </div>
      <nav className="kite-tabs autotrender-view-switch" aria-label="AutoTrender sections"><button type="button" className={autotrenderView === 'live' ? 'active' : ''} onClick={() => navigateApp({ autotrenderView: 'live' })}>Live Data</button><button type="button" className={autotrenderView === 'historical' ? 'active' : ''} onClick={() => navigateApp({ autotrenderView: 'historical' })}>Historical Data</button></nav>
    </section>
    {error && <div className="error-banner"><strong>Historical data issue</strong><span>{error}</span></div>}
    {detailLoading && <div className="panel historical-payload"><p>Loading selected snapshot…</p></div>}
    {selected && <section className="historical-records-content">
      <div className="price-vwap-workspace historical-price-vwap-workspace">
        <article className="panel price-vwap-panel historical-price-vwap-panel">
          <div className="price-vwap-layout">
            <div className="price-vwap-graph-column">
              <PriceVwapChart rows={buildIntradayRows(historicalIntradayRows, autotrendSettings)} entryStartTime={autotrendSettings.autoTrenderEntryStartTime} entryEndTime={autotrendSettings.autoTrenderEntryEndTime} selectedTime={selectedIntradayTime} enterValue={historicalIntradayRows.length ? historicalIntradayRows[historicalIntradayRows.length - 1]?.enter || '—' : '—'} showHeading headingEyebrow="HISTORICAL INTRADAY PRICE ACTION" />
            </div>
          </div>
        </article>
        <AutoTrenderActiveTrades underlyings={[selectedIndex]} selectedDate={selected.trading_date} />
      </div>
      <section className="content-grid historical-dataset-grid">
        <article className="panel historical-intraday-table-panel"><div className="panel-header"><div><div className="eyebrow">{'HISTORICAL / ' + selectedIndex}</div><h2>Intraday data</h2></div><button type="button" className="button secondary" onClick={() => setShowIntradayDetails((visible) => !visible)}>{showIntradayDetails ? 'Hide Details' : 'Show Details'}</button></div><div className="historical-intraday-export-toolbar">
          <div className="historical-intraday-export-dates">
            <label>From <input type="date" value={exportStartDate} max={exportEndDate || undefined} onChange={(event) => setExportStartDate(event.target.value)} /></label>
            <label>To <input type="date" value={exportEndDate} min={exportStartDate || undefined} onChange={(event) => setExportEndDate(event.target.value)} /></label>
            <span>{!exportStartDate && !exportEndDate ? 'All available dates' : 'Selected date range'}</span>
          </div>
          <button type="button" className="button primary" onClick={exportHistoricalIntraday} disabled={exportLoading || detailLoading}>
            {exportLoading ? 'Preparing export…' : 'Export All Indices'}
          </button>
        </div><div className="historical-enter-filters" role="group" aria-label="Filter intraday records by Enter signal"><button type="button" className={enterFilter === 'ALL' ? 'selected' : 'button secondary'} onClick={() => setEnterFilter('ALL')}>All ({historicalIntradayRows.length})</button>{enterFilterValues.map((value) => <button key={value} type="button" className={enterFilter === value ? 'selected' : 'button secondary'} onClick={() => setEnterFilter(value)}>{value} ({historicalIntradayRows.filter((row) => String(row.enter ?? '').trim().toUpperCase() === value).length})</button>)}</div><KiteDataTable columnsOverride={['time','vwapSignal','optionSignal','enter', ...(!showIntradayDetails ? [] : ['call','put']), 'diff','pcr','price','vwap', ...(!showIntradayDetails ? [] : ['callStrength','putStrength']), 'strengthDiff','vwapPriceBufferPct']} rows={filteredHistoricalIntradayRows} onRowSelect={(row) => setSelectedIntradayTime(row.time)} /></article>
        <article className="panel"><div className="panel-header"><div><div className="eyebrow">{'HISTORICAL / ' + selectedIndex}</div><h2>Open-interest graph</h2></div></div><pre>{JSON.stringify(selected.payload?.indices?.[selectedIndex]?.oi_graph ?? { note: 'OI graph is only captured for FINNIFTY and SENSEX.', index: selectedIndex }, null, 2)}</pre></article>
      </section>
      <details className="historical-raw-payload"><summary>View complete saved JSON payload · SHA-256 {selected.payload_hash || '—'}</summary><pre>{JSON.stringify(selected.payload, null, 2)}</pre></details>
    </section>}
  </section>;
}

function KiteDataTable({ rows, emptyText = 'No records returned.', hiddenColumns = [], holdingsMode = false, positionsMode = false, columnsOverride = null, onRowSelect = null, onActionComplete = null, optionChainAvailability = {}, optionChainAvailabilityLoading = false, onOpenOptionChain = null }) {
  const [sortConfig, setSortConfig] = useState({ key: null, direction: 'asc' });
  const [portfolioOrder, setPortfolioOrder] = useState(null);
  const [portfolioOrderLoading, setPortfolioOrderLoading] = useState(false);
  const [portfolioOrderError, setPortfolioOrderError] = useState('');
  const [portfolioOrderMessage, setPortfolioOrderMessage] = useState('');
  if (!Array.isArray(rows) || rows.length === 0) return <div className="kite-data-empty">{emptyText}</div>;
  const normalizeColumn = (key) => String(key).replace(/([a-z0-9])([A-Z])/g, '$1_$2').toLowerCase().replace(/[^a-z0-9]/g, '');
  const hidden = new Set([...hiddenColumns, 'lastquantity', 'lastqty', 'lasquantity'].map(normalizeColumn));
  const quantityOf = (row) => Number(row.quantity ?? row.net_quantity ?? 0);
  const averagePriceOf = (row) => Number(row.average_price ?? row.averagePrice ?? row.average_buy_price ?? 0);
  const lastPriceOf = (row) => Number(row.last_price ?? row.lastPrice ?? row.price ?? row.close_price ?? 0);
  const displayRows = holdingsMode ? rows.map((row) => ({
    ...row,
    // Normalize symbol aliases and use a stable schema so optional fields on
    // individual holdings cannot shift every value under the wrong heading.
    tradingsymbol: row.tradingsymbol ?? row.trading_symbol ?? row.symbol ?? '',
    exchange: row.exchange ?? '—',
    price: lastPriceOf(row),
    quantity: quantityOf(row),
    average_price: averagePriceOf(row),
    last_price: lastPriceOf(row),
    close_price: row.close_price ?? row.closePrice ?? row.ohlc?.close ?? null,
    pnl: row.pnl ?? row.profit_and_loss ?? row.profit_loss ?? 0,
    day_change: row.day_change ?? row.dayChange ?? null,
    day_change_percentage: row.day_change_percentage ?? row.dayChangePercentage ?? row.day_change_percent ?? null,
    invested_amount: Number(row.invested_amount ?? row.investedAmount ?? quantityOf(row) * averagePriceOf(row)),
    current_amount: Number(row.current_amount ?? row.currentAmount ?? row.current_value ?? row.market_value ?? quantityOf(row) * lastPriceOf(row)),
    net_change_percentage: (() => {
      const invested = Number(row.invested_amount ?? row.investedAmount ?? quantityOf(row) * averagePriceOf(row));
      const pnl = Number(row.pnl ?? row.profit_and_loss ?? row.profit_loss ?? 0);
      return invested ? (pnl / Math.abs(invested)) * 100 : 0;
    })(),
  })) : rows;
  // Match Kite's holdings table: instrument, quantity, cost, LTP, invested,
  // current value, P&L, net change and day change.
  const holdingsColumns = [
    'tradingsymbol', 'quantity', 'average_price', 'last_price',
    'invested_amount', 'current_amount', 'pnl',
    'net_change_percentage', 'day_change_percentage',
  ];
  const columns = columnsOverride
    ? columnsOverride.filter((key) => !hidden.has(normalizeColumn(key)))
    : holdingsMode
      ? holdingsColumns.filter((key) => !hidden.has(normalizeColumn(key)))
      : [...new Set(displayRows.flatMap((row) => Object.keys(row || {})))].filter((key) => !hidden.has(normalizeColumn(key)) && !['lastquantity', 'lastqty', 'lasquantity'].includes(normalizeColumn(key))).slice(0, 18);
  const formatCell = (value, key) => {
    if (value === null || value === undefined || value === '') return '—';
    // AutoTrender may wrap values in objects such as { value, colorCode }.
    value = typeof value === 'object' ? scalarValue(value) : value;
    if (value === null || value === undefined || value === '') return '—';
    const normalizedKey = normalizeColumn(key);
    // Column keys are normalized to lowercase alphanumeric names above, so
    // the formatter must use the same normalized names (no underscores).
    const numericColumns = new Set([
      'call', 'put', 'diff', 'pcr', 'price', 'vwap',
      'callstrength', 'putstrength', 'strengthdiff', 'vwappricebufferpct', 'buffer',
      'daychange', 'daychangepercentage', 'netchangepercentage',
      'lastprice', 'closeprice', 'averageprice', 'investedamount', 'currentamount',
      'pnl', 'open', 'high', 'low', 'close',
      'overnightvalue', 'multiplier', 'value', 'm2m', 'unrealised', 'unrealized',
      'realised', 'realized', 'buyvalue', 'sellvalue', 'daypnl', 'netpnl',
    ]);
    const percentageColumns = new Set([
      'callstrength', 'putstrength', 'vwappricebufferpct', 'buffer',
      'daychangepercentage', 'netchangepercentage',
    ]);
    if (normalizedKey === 'quantity') {
      const parsed = numericValue(value);
      return parsed === null ? '—' : parsed.toLocaleString('en-IN', { maximumFractionDigits: 0 });
    }
    if (numericColumns.has(normalizedKey)) {
      const parsed = numericValue(value);
      if (parsed !== null) {
        const formatted = parsed.toLocaleString('en-IN', {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        });
        return percentageColumns.has(normalizedKey) ? `${formatted}%` : formatted;
      }
    }
    return String(value);
  };
  const renderCell = (value, key, row) => {
    const normalizedKey = normalizeColumn(key);
    if (normalizedKey === 'strengthdiff') {
      const parsed = numericValue(value);
      if (parsed === null) return '—';
      const formatted = parsed.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      return parsed < 0 ? `${formatted} (Put>Call)` : parsed > 0 ? `${formatted} (Call>Put)` : formatted;
    }
    if (normalizedKey === 'vwappricebufferpct') {
      const difference = numericValue(row?.price) !== null && numericValue(row?.vwap) !== null
        ? numericValue(row.price) - numericValue(row.vwap)
        : null;
      const buffer = numericValue(value);
      if (difference === null && buffer === null) return '—';
      const actual = difference === null ? '—' : difference.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      const percentage = buffer === null ? '—' : `${buffer.toFixed(3)}%`;
      return `${actual} (${percentage})`;
    }
    const signal = signalValue(value);
    if (['vwapsignal','optionsignal','enter'].includes(normalizedKey) && signal) {
      const css = signal === 'BUY' ? 'signal-buy' : signal === 'SELL' ? 'signal-sell' : signal === 'WAIT' ? 'wait' : '';
      return <span className={`signal-tag ${normalizedKey === 'enter' ? 'enter-tag ' : ''}${css}`}>{signal}</span>;
    }
    if (positionsMode && numericValue(value) !== null && !['book','tradingsymbol','trading_symbol','symbol','exchange','product','segment'].includes(normalizedKey)) {
      const parsed = numericValue(value);
      const integerColumns = ['instrumenttoken','quantity','netquantity','overnightquantity','multiplier'];
      return parsed.toLocaleString('en-IN', {
        minimumFractionDigits: integerColumns.includes(normalizedKey) ? 0 : 2,
        maximumFractionDigits: integerColumns.includes(normalizedKey) ? 0 : 2,
      });
    }
    return formatCell(value, key);
  };
  const compareValues = (left, right) => {
    if (left === null || left === undefined || left === '') return right === null || right === undefined || right === '' ? 0 : 1;
    if (right === null || right === undefined || right === '') return -1;
    const a = typeof left === 'object' ? JSON.stringify(left) : String(left).trim();
    const b = typeof right === 'object' ? JSON.stringify(right) : String(right).trim();
    const na = Number(a.replace(/,/g, '').replace(/%$/, ''));
    const nb = Number(b.replace(/,/g, '').replace(/%$/, ''));
    if (a !== '' && b !== '' && Number.isFinite(na) && Number.isFinite(nb)) return na - nb;
    return a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });
  };
  const sortedRows = sortConfig.key ? [...displayRows].sort((a, b) => {
    const result = compareValues(a?.[sortConfig.key], b?.[sortConfig.key]);
    return sortConfig.direction === 'asc' ? result : -result;
  }) : displayRows;
  const toggleSort = (key) => setSortConfig((current) => ({ key, direction: current.key === key && current.direction === 'asc' ? 'desc' : 'asc' }));
  const openPortfolioOrder = (row, side) => {
    const symbol = String(row.tradingsymbol || row.trading_symbol || row.symbol || '').trim().toUpperCase();
    const exchange = String(row.exchange || 'NSE').trim().toUpperCase();
    const ltp = lastPriceOf(row);
    if (!symbol || !exchange) { setPortfolioOrderError('Unable to place order: symbol or exchange is missing.'); return; }
    setPortfolioOrderError('');
    setPortfolioOrderMessage('');
    setPortfolioOrder({ symbol, exchange, side, quantity: '100', product: 'CNC', orderType: 'LIMIT', price: ltp > 0 ? ltp.toFixed(2) : '', triggerPrice: ltp > 0 ? ltp.toFixed(2) : '', lastPrice: ltp > 0 ? ltp.toFixed(2) : '', bid: row.bid ?? row.best_bid ?? row.buy_price ?? null, ask: row.ask ?? row.best_ask ?? row.sell_price ?? null, volume: row.volume ?? row.traded_quantity ?? row.quantity_traded ?? null });
  };
  const submitPortfolioOrder = async () => {
    if (!portfolioOrder || portfolioOrderLoading) return;
    const quantity = Number(portfolioOrder.quantity);
    const price = Number(portfolioOrder.price);
    if (!Number.isInteger(quantity) || quantity <= 0) { setPortfolioOrderError('Quantity must be a positive whole number.'); return; }
    if (!['BUY', 'SELL'].includes(portfolioOrder.side)) { setPortfolioOrderError('Transaction type must be BUY or SELL.'); return; }
    if (!['CNC', 'MIS'].includes(portfolioOrder.product)) { setPortfolioOrderError('Product must be CNC or MIS.'); return; }
    if (!['LIMIT', 'MARKET', 'GTT'].includes(portfolioOrder.orderType)) { setPortfolioOrderError('Select a valid order type.'); return; }
    if (['LIMIT', 'GTT'].includes(portfolioOrder.orderType) && (!Number.isFinite(price) || price <= 0)) { setPortfolioOrderError('Enter a valid limit price.'); return; }
    const triggerPrice = Number(portfolioOrder.triggerPrice);
    const lastPrice = Number(portfolioOrder.lastPrice);
    if (portfolioOrder.orderType === 'GTT' && (!Number.isFinite(triggerPrice) || triggerPrice <= 0)) { setPortfolioOrderError('Enter a valid GTT trigger price.'); return; }
    if (portfolioOrder.orderType === 'GTT' && (!Number.isFinite(lastPrice) || lastPrice <= 0)) { setPortfolioOrderError('Current market price is unavailable for GTT creation.'); return; }
    try {
      setPortfolioOrderLoading(true); setPortfolioOrderError('');
      const result = await api('/kite/portfolio/order', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
        symbol: portfolioOrder.symbol, exchange: portfolioOrder.exchange, transaction_type: portfolioOrder.side,
        quantity, product: portfolioOrder.product, order_type: portfolioOrder.orderType,
        price: ['LIMIT', 'GTT'].includes(portfolioOrder.orderType) ? price : null,
        trigger_price: portfolioOrder.orderType === 'GTT' ? triggerPrice : null,
        last_price: portfolioOrder.orderType === 'GTT' ? lastPrice : null,
      }) });
      setPortfolioOrder(null);
      setPortfolioOrderMessage(result.mode === 'PAPER'
        ? portfolioOrder.side + ' ' + quantity + ' ' + portfolioOrder.symbol + ': PAPER order accepted; no broker order was placed.'
        : result.status === 'GTT_CREATED'
          ? portfolioOrder.side + ' GTT created for ' + quantity + ' ' + portfolioOrder.symbol + '. Trigger ID: ' + (result.trigger_id || '—')
          : portfolioOrder.side + ' ' + quantity + ' ' + portfolioOrder.symbol + ': order submitted. Order ID: ' + (result.order_id || '—'));
      if (onActionComplete) await onActionComplete();
    } catch (error) { setPortfolioOrderError(error.message || 'Unable to place portfolio order.'); }
    finally { setPortfolioOrderLoading(false); }
  };
  const isSymbol = (key) => normalizeColumn(key) === 'tradingsymbol';
  const heading = (key) => ({ time: 'Time', call: 'Call', put: 'Put', diff: 'Diff', pcr: 'PCR', price: 'Price', vwap: 'VWAP', vwapSignal: 'VWAP Signal', optionSignal: 'Option Signal', callStrength: 'Call Strength (%)', putStrength: 'Put Strength (%)', strengthDiff: 'Call-Put Strength Diff', vwapPriceBufferPct: 'Price − VWAP / Buffer (%)', enter: 'Enter', tradingsymbol: 'Instrument', quantity: 'Qty.', average_price: 'Avg. cost', last_price: 'LTP', pnl: 'P&L', m2m: 'M2M', day_change_percentage: 'Day chg.', net_change_percentage: 'Net chg.', invested_amount: 'Invested', current_amount: 'Cur. val', instrument_token: 'Instrument Token', overnight_quantity: 'Overnight Qty.', overnight_value: 'Overnight Value', close_price: 'Close Price', unrealised: 'Unrealised', unrealized: 'Unrealised', realised: 'Realised', realized: 'Realised' })[key] || (isSymbol(key) ? 'Symbol' : key.replaceAll('_', ' '));

  return <>
    {portfolioOrderMessage && <div className="portfolio-order-message">{portfolioOrderMessage}</div>}
    {portfolioOrderError && !portfolioOrder && <div className="portfolio-error">{portfolioOrderError}</div>}
    <div className="table-scroll kite-data-scroll">
      <table className={"kite-data-table " + (holdingsMode ? "holdings-data-table" : positionsMode ? "positions-data-table" : "")}>
        <thead><tr>
          {columns.map((key) => <th key={key} className={positionsMode ? 'positions-column-' + normalizeColumn(key) : ''} style={{ textAlign: positionsMode ? ['book','tradingsymbol','trading_symbol','symbol','exchange','product','segment'].includes(normalizeColumn(key)) ? 'left' : 'right' : holdingsMode || !isSymbol(key) ? "center" : "left" }}>
            <button type="button" onClick={() => toggleSort(key)} aria-label={"Sort by " + heading(key)} style={{ all: "unset", cursor: "pointer", display: "inline-flex", alignItems: "center", justifyContent: positionsMode ? ['book','tradingsymbol','trading_symbol','symbol','exchange','product','segment'].includes(normalizeColumn(key)) ? 'flex-start' : 'flex-end' : holdingsMode || !isSymbol(key) ? "center" : "flex-start", gap: 5, width: "100%" }}>
              {heading(key)}<span aria-hidden="true">{sortConfig.key === key ? (sortConfig.direction === "asc" ? "↑" : "↓") : "↕"}</span>
            </button>
          </th>)}
          {holdingsMode && <th className="holdings-actions-heading">Actions</th>}
        </tr></thead>
        <tbody>{sortedRows.map((row, i) => {
          const pnl = Number(row.pnl ?? row.profit_and_loss ?? row.profit_loss ?? 0);
          return <tr className={holdingsMode ? (pnl > 0 ? "holding-gain" : pnl < 0 ? "holding-loss" : "holding-neutral") : ""} key={row.order_id || row.tradingsymbol || i} onClick={onRowSelect ? () => onRowSelect(row) : undefined} style={onRowSelect ? { cursor: 'pointer' } : undefined}>
            {columns.map((key) => <td key={key} style={{ textAlign: positionsMode ? ['book','tradingsymbol','trading_symbol','symbol','exchange','product','segment'].includes(normalizeColumn(key)) ? 'left' : 'right' : holdingsMode || !isSymbol(key) ? "center" : "left" }} className={(positionsMode ? 'positions-cell ' : '') + (holdingsMode && ["pnl","profit_and_loss","profit_loss"].includes(key.toLowerCase()) ? (pnl > 0 ? "holding-pnl-positive" : pnl < 0 ? "holding-pnl-negative" : "holding-pnl-zero") : holdingsMode && ["day_change","day_change_percentage","daychange","daychangepercentage","net_change_percentage"].includes(normalizeColumn(key)) ? (Number(row[key] ?? 0) > 0 ? "cell-positive" : Number(row[key] ?? 0) < 0 ? "cell-negative" : "") : positionsMode && ["pnl","m2m","unrealised","unrealized","realised","realized"].includes(normalizeColumn(key)) ? (Number(row[key] ?? 0) > 0 ? "cell-positive" : Number(row[key] ?? 0) < 0 ? "cell-negative" : "cell-neutral") : normalizeColumn(key) === "strengthdiff" ? (numericValue(row[key]) < 0 ? "cell-positive" : numericValue(row[key]) > 0 ? "cell-negative" : "") : "")}>{renderCell(row[key], key, row)}</td>)}
            {holdingsMode && <td className="holdings-actions-cell"><button type="button" className="holding-buy-button" onClick={() => openPortfolioOrder(row, "BUY")}>Buy</button><button type="button" className="holding-sell-button" onClick={() => openPortfolioOrder(row, "SELL")}>Sell</button>{(() => {
              const holdingSymbol = String(row.tradingsymbol || row.trading_symbol || row.symbol || '').trim().toUpperCase();
              const availability = optionChainAvailability[holdingSymbol];
              const disabled = optionChainAvailabilityLoading || !availability?.available;
              const title = optionChainAvailabilityLoading
                ? 'Checking option-chain availability…'
                : availability?.available
                  ? 'Open ' + holdingSymbol + ' Option Chain'
                  : availability?.reason || 'No option chain available for this instrument.';
              return <button type="button" className="holding-option-chain-button" disabled={disabled} title={title} aria-label={'Open option chain for ' + holdingSymbol} onClick={() => onOpenOptionChain?.(holdingSymbol)}>OC</button>;
            })()}</td>}
          </tr>;
        })}</tbody>
      </table>
    </div>
    {portfolioOrder && <div className="portfolio-order-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !portfolioOrderLoading) setPortfolioOrder(null); }}>
      <section className="portfolio-order-modal" role="dialog" aria-modal="true" aria-labelledby="portfolio-order-title">
        <header className="portfolio-order-modal-header portfolio-pro-header"><div><h3 id="portfolio-order-title">{portfolioOrder.symbol}</h3><span>{portfolioOrder.exchange} · Portfolio Order</span></div><button type="button" className="portfolio-order-modal-close" disabled={portfolioOrderLoading} onClick={() => setPortfolioOrder(null)} aria-label="Close">×</button></header>
        <div className="portfolio-market-summary"><div className="portfolio-market-ltp"><span>Last Traded Price</span><strong>₹{portfolioOrder.lastPrice || "—"}</strong></div><div className="portfolio-market-stat"><span>Bid</span><strong className="portfolio-bid">{portfolioOrder.bid == null ? "—" : `₹${portfolioOrder.bid}`}</strong></div><div className="portfolio-market-stat"><span>Ask</span><strong className="portfolio-ask">{portfolioOrder.ask == null ? "—" : `₹${portfolioOrder.ask}`}</strong></div><div className="portfolio-market-stat"><span>Spread</span><strong>{portfolioOrder.bid != null && portfolioOrder.ask != null ? `₹${(Number(portfolioOrder.ask)-Number(portfolioOrder.bid)).toFixed(2)}` : "—"}</strong></div><div className="portfolio-market-stat"><span>Volume</span><strong>{portfolioOrder.volume == null ? "—" : Number(portfolioOrder.volume).toLocaleString("en-IN")}</strong></div></div>
        <div className="portfolio-order-form">
          <div className="portfolio-order-field"><span>Transaction</span><div className="portfolio-choice-group"><button type="button" className={portfolioOrder.side === "BUY" ? "portfolio-choice active buy" : "portfolio-choice"} onClick={() => setPortfolioOrder((v) => ({ ...v, side: "BUY" }))}>Buy</button><button type="button" className={portfolioOrder.side === "SELL" ? "portfolio-choice active sell" : "portfolio-choice"} onClick={() => setPortfolioOrder((v) => ({ ...v, side: "SELL" }))}>Sell</button></div></div>
          <label className="portfolio-quantity-field">Quantity<div className="portfolio-quantity-stepper"><button type="button" aria-label="Decrease quantity" onClick={() => setPortfolioOrder((v) => ({ ...v, quantity: String(Math.max(1, (Number(v.quantity) || 1) - 1)) }))}>−</button><input type="number" min="1" step="1" value={portfolioOrder.quantity} onChange={(e) => setPortfolioOrder((v) => ({ ...v, quantity: e.target.value }))}/><button type="button" aria-label="Increase quantity" onClick={() => setPortfolioOrder((v) => ({ ...v, quantity: String((Number(v.quantity) || 0) + 1) }))}>+</button></div></label>
          <div className="portfolio-order-field"><span>Product</span><div className="portfolio-choice-group"><button type="button" className={portfolioOrder.product === "CNC" ? "portfolio-choice active" : "portfolio-choice"} onClick={() => setPortfolioOrder((v) => ({ ...v, product: "CNC" }))}>CNC</button><button type="button" className={portfolioOrder.product === "MIS" ? "portfolio-choice active" : "portfolio-choice"} onClick={() => setPortfolioOrder((v) => ({ ...v, product: "MIS" }))}>MIS</button></div></div>
          <div className="portfolio-order-field"><span>Order Type</span><div className="portfolio-choice-group portfolio-order-type-choices"><button type="button" className={portfolioOrder.orderType === "LIMIT" ? "portfolio-choice active" : "portfolio-choice"} onClick={() => setPortfolioOrder((v) => ({ ...v, orderType: "LIMIT" }))}>LIMIT</button><button type="button" className={portfolioOrder.orderType === "MARKET" ? "portfolio-choice active" : "portfolio-choice"} onClick={() => setPortfolioOrder((v) => ({ ...v, orderType: "MARKET" }))}>MARKET</button><button type="button" className={portfolioOrder.orderType === "GTT" ? "portfolio-choice active" : "portfolio-choice"} onClick={() => setPortfolioOrder((v) => ({ ...v, orderType: "GTT" }))}>GTT</button></div></div>
          {portfolioOrder.orderType === "LIMIT" && <label>Limit Price (₹)<input type="number" min="0.01" step="0.05" value={portfolioOrder.price} onChange={(e) => setPortfolioOrder((v) => ({ ...v, price: e.target.value }))}/></label>}
          {portfolioOrder.orderType === "GTT" && <><label>Trigger Price (₹)<input type="number" min="0.01" step="0.05" value={portfolioOrder.triggerPrice} onChange={(e) => setPortfolioOrder((v) => ({ ...v, triggerPrice: e.target.value }))}/></label><label>Order Price (₹)<input type="number" min="0.01" step="0.05" value={portfolioOrder.price} onChange={(e) => setPortfolioOrder((v) => ({ ...v, price: e.target.value }))}/></label><div className="portfolio-order-help">GTT creates a single trigger. When the trigger is reached, Kite places the LIMIT order at your Order Price. Current LTP used: ₹{portfolioOrder.lastPrice || "—"}.</div></>}
        </div>
        {portfolioOrderError && <div className="portfolio-error">{portfolioOrderError}</div>}
        <div className="portfolio-order-modal-actions"><button type="button" className="portfolio-order-cancel-button" disabled={portfolioOrderLoading} onClick={() => setPortfolioOrder(null)}>Cancel</button><button type="button" className={portfolioOrder.side === "BUY" ? "portfolio-order-confirm-buy" : "portfolio-order-confirm-sell"} disabled={portfolioOrderLoading} onClick={submitPortfolioOrder}>{portfolioOrderLoading ? "Submitting…" : "Place Order"}</button></div>
      </section>
    </div>}
  </>;
}
export default function App({ user = null, onSignOut }) {
  const [theme, setTheme] = useState(() => {
    try {
      return window.localStorage.getItem('trading-platform-theme') === 'light' ? 'light' : 'dark';
    } catch {
      return 'dark';
    }
  });
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { window.localStorage.setItem('trading-platform-theme', theme); } catch { /* Storage may be unavailable. */ }
  }, [theme]);

  const [applicationTab, setApplicationTab] = useState('autotrender');
  useEffect(() => {
    if (user?.role === 'VIEWER' && applicationTab === 'trades') setApplicationTab('autotrender');
    if (user?.role !== 'SUPER_ADMIN' && applicationTab === 'settings') setApplicationTab('autotrender');
  }, [user?.role, applicationTab]);
  const [autotrenderView, setAutotrenderView] = useState('live');
  const [kiteTab, setKiteTab] = useState('Dashboard');
  const [selectedOptionChainSymbol, setSelectedOptionChainSymbol] = useState('NIFTY');
  const [holdingsOptionAvailability, setHoldingsOptionAvailability] = useState({});
  const [holdingsOptionAvailabilityLoading, setHoldingsOptionAvailabilityLoading] = useState(false);
  const [kiteData, setKiteData] = useState(null);
  const [kiteLoading, setKiteLoading] = useState(false);
  const [kiteError, setKiteError] = useState('');
  const [holdingsLetter, setHoldingsLetter] = useState('ALL');
  const [holdingsProfitFilter, setHoldingsProfitFilter] = useState('ALL');
  const [holdingsOCOnly, setHoldingsOCOnly] = useState(false);
  const [holdingsSearch, setHoldingsSearch] = useState('');
  const [holdingsSort, setHoldingsSort] = useState('SYMBOL');
  const [holdingsHistoryPeriod, setHoldingsHistoryPeriod] = useState('1Y');
  const [holdingsHistory, setHoldingsHistory] = useState({ history: [], snapshot_count: 0, message: 'Loading portfolio history…' });
  const [holdingsHistoryLoading, setHoldingsHistoryLoading] = useState(false);
  const [websocketStatus, setWebsocketStatus] = useState(null);
  const [kiteSessionStatus, setKiteSessionStatus] = useState(null);
  const [kiteResetting, setKiteResetting] = useState(false);
  const kiteAuthInvalidRef = useRef(false);
  const reconnectPollingRef = useRef(null);
  const [kiteReconnecting, setKiteReconnecting] = useState(false);
  const [index, setIndex] = useState('NIFTY');
  const [showAllIndices, setShowAllIndices] = useState(true);
  const appNavigationDepthRef = useRef(0);
  const appRouteRef = useRef(null);

  const currentAppRoute = () => ({
    applicationTab,
    autotrenderView,
    kiteTab,
    selectedOptionChainSymbol,
    index,
    showAllIndices,
  });

  const applyAppRoute = useCallback((route, depth = 0) => {
    const next = {
      applicationTab: route.applicationTab || 'autotrender',
      autotrenderView: route.autotrenderView === 'historical' ? 'historical' : 'live',
      kiteTab: ['Dashboard', 'Option Chain', 'Orders', 'Positions', 'Holdings'].includes(route.kiteTab) ? route.kiteTab : 'Dashboard',
      selectedOptionChainSymbol: route.selectedOptionChainSymbol || 'NIFTY',
      index: DEFAULT_INDICES.includes(route.index) ? route.index : 'NIFTY',
      showAllIndices: route.showAllIndices !== false,
    };
    appRouteRef.current = next;
    appNavigationDepthRef.current = Math.max(0, Number(depth) || 0);
    setApplicationTab(next.applicationTab);
    setAutotrenderView(next.autotrenderView);
    setKiteTab(next.kiteTab);
    setSelectedOptionChainSymbol(next.selectedOptionChainSymbol);
    setIndex(next.index);
    setShowAllIndices(next.showAllIndices);
  }, []);

  useEffect(() => {
    const initialRoute = currentAppRoute();
    const existing = window.history.state?.__tradingPlatformApp;
    if (existing?.route) {
      applyAppRoute(existing.route, existing.depth);
    } else {
      appRouteRef.current = initialRoute;
      window.history.replaceState({
        ...window.history.state,
        __tradingPlatformApp: { route: initialRoute, depth: 0 },
      }, '', window.location.href);
    }

    const handlePopState = (event) => {
      const navigation = event.state?.__tradingPlatformApp;
      if (navigation?.route) applyAppRoute(navigation.route, navigation.depth);
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, [applyAppRoute]);

  const navigateApp = useCallback((patch) => {
    const current = appRouteRef.current || currentAppRoute();
    const next = { ...current, ...patch };
    const changed = Object.keys(next).some((key) => next[key] !== current[key]);
    if (!changed) return;

    const depth = appNavigationDepthRef.current + 1;
    appNavigationDepthRef.current = depth;
    appRouteRef.current = next;
    window.history.pushState({
      ...window.history.state,
      __tradingPlatformApp: { route: next, depth },
    }, '', window.location.href);
    setApplicationTab(next.applicationTab);
    setAutotrenderView(next.autotrenderView);
    setKiteTab(next.kiteTab);
    setSelectedOptionChainSymbol(next.selectedOptionChainSymbol);
    setIndex(next.index);
    setShowAllIndices(next.showAllIndices);
  }, []);

  const refreshInFlight = useRef(false);
  const kiteQuoteRefreshInFlight = useRef(false);
  const kiteRefreshInFlight = useRef(false);
  const selectedIndexRef = useRef(index);
  selectedIndexRef.current = index;
  const [kiteIndexQuotes, setKiteIndexQuotes] = useState(null);
  const [individualApiplatformLevels, setIndividualApiplatformLevels] = useState([]);
  const [mins, setMins] = useState(3);
  const [autoTrenderRefreshSeconds, setAutoTrenderRefreshSeconds] = useState(60);
  const [intraday, setIntraday] = useState(null);
  const [oi, setOi] = useState(null);
  const [auth, setAuth] = useState(null);
  const [cache, setCache] = useState(null);
  const [loading, setLoading] = useState(false);
  const [loggingIn, setLoggingIn] = useState(false);
  const [error, setError] = useState('');
  const [lastUpdated, setLastUpdated] = useState(null);
  const [selectedContract, setSelectedContract] = useState(null);
  const [manualTradeLoading, setManualTradeLoading] = useState(false);
  const [manualTradeMessage, setManualTradeMessage] = useState('');
  const [manualTradeError, setManualTradeError] = useState('');
  const [contractLoading, setContractLoading] = useState(false);
  const [contractError, setContractError] = useState('');
  const [autotrendSettings, setAutotrendSettings] = useState({ callPutStrengthDiff: 10, callPcr: 1, putPcr: 1, vwapPriceDifferenceBuffer: 0.1, autoTrenderEntryStartTime: '10:00', autoTrenderEntryEndTime: '15:25' });
  const [showIntradayDetails, setShowIntradayDetails] = useState(false);
  const [liveEnterFilter, setLiveEnterFilter] = useState('ALL');
  const [selectedLiveIntradayTime, setSelectedLiveIntradayTime] = useState(null);

  // Show the latest intraday row by default. A table-row drilldown is temporary
  // and automatically returns to the latest row after 30 seconds.
  useEffect(() => {
    if (!selectedLiveIntradayTime) return undefined;
    const timeoutId = setTimeout(() => setSelectedLiveIntradayTime(null), 30000);
    return () => clearTimeout(timeoutId);
  }, [selectedLiveIntradayTime]);

  const refresh = useCallback(async () => {
    // Prevent overlapping refreshes from returning out of order and
    // overwriting the currently selected index with an older index response.
    if (refreshInFlight.current) return;
    refreshInFlight.current = true;
    const requestedIndex = index;
    setLoading(true);
    setError('');
    const marketWindowOpen = isAutoTrenderMarketWindowOpen();
    const results = await Promise.allSettled([
      ...(marketWindowOpen ? [
        api(`/autotrender/indices/${index}/intraday?mins=${mins}`),
        api(`/autotrender/indices/${index}/oi-graph`),
      ] : []),
      api('/autotrender/auth/status'),
      api('/autotrender/cache/status'),
      // Reload saved thresholds on every market-data refresh so newly arrived
      // timestamp rows are evaluated against the latest Settings values.
      api('/settings'),
    ]);
    if (selectedIndexRef.current !== requestedIndex) {
      setLoading(false);
      refreshInFlight.current = false;
      return;
    }
    const resultOffset = marketWindowOpen ? 2 : 0;
    if (marketWindowOpen) {
      if (results[0].status === 'fulfilled') setIntraday(results[0].value);
      else setError((prev) => prev || `Intraday: ${results[0].reason.message}`);
      if (results[1].status === 'fulfilled') setOi(results[1].value);
      else setError((prev) => prev || `OI graph: ${results[1].reason.message}`);
    }
    if (results[resultOffset].status === 'fulfilled') setAuth(results[resultOffset].value);
    if (results[resultOffset + 1].status === 'fulfilled') setCache(results[resultOffset + 1].value);
    if (results[resultOffset + 2].status === 'fulfilled') {
      const saved = results[resultOffset + 2].value.settings || {};
      const configuredMinutes = Number(saved.autoTrenderIntradayMinutes ?? 3);
      const savedRefreshSeconds = Number(saved.autoTrenderRefreshSeconds ?? 60);
      const configuredRefreshSeconds = savedRefreshSeconds === 5 ? 60 : savedRefreshSeconds;
      setMins([1, 3, 5, 10, 15, 30, 60].includes(configuredMinutes) ? configuredMinutes : 3);
      setAutoTrenderRefreshSeconds(Number.isInteger(configuredRefreshSeconds) && configuredRefreshSeconds >= 5 && configuredRefreshSeconds <= 300 ? configuredRefreshSeconds : 60);
      setAutotrendSettings({
        callPutStrengthDiff: saved.callPutStrengthDiff ?? 10,
        callPcr: saved.callPcr ?? 1,
        putPcr: saved.putPcr ?? 1,
        vwapPriceDifferenceBuffer: saved.vwapPriceDifferenceBuffer ?? 0.1,
        autoTrenderEntryStartTime: saved.autoTrenderEntryStartTime ?? '10:00',
        autoTrenderEntryEndTime: saved.autoTrenderEntryEndTime ?? '15:25',
      });
    } else {
      setError((prev) => prev || 'Unable to refresh AutoTrender thresholds from Settings.');
    }
    setLastUpdated(new Date());
    setLoading(false);
    refreshInFlight.current = false;
  }, [index, mins]);

  useEffect(() => {
    let cancelled = false;
    let busy = false;
    let expiryInfo = null;
    setIndividualApiplatformLevels([]);
    const loadLevels = async () => {
      if (busy || applicationTab !== 'autotrender' || autotrenderView !== 'live') return;
      busy = true;
      try {
        if (!expiryInfo) {
          const metadata = await api('/apiplatform/option-chain/metadata?symbol=' + encodeURIComponent(index));
          const expiry = (metadata.expiries || [])[0];
          if (!expiry?.expiry) return;
          expiryInfo = { expiry: expiry.expiry, lotSize: expiry.lot_size || metadata.default_lot_size || 1 };
        }
        const payload = await api('/apiplatform/option-chain/levels?' + new URLSearchParams({
          symbol: index, expiry: expiryInfo.expiry, lotSize: String(expiryInfo.lotSize),
        }).toString());
        const rs = Array.isArray(payload?.RS_Status) ? (payload.RS_Status[0] || {}) : {};
        const model = payload?.symbolMarketDirection?.reversalModel || {};
        const levels = [
          { key: 't1', label: 'T1', value: rs.rreversal, color: '#ff6474' },
          { key: 't2', label: 'T2', value: rs.rreversalNext, color: '#ffad42' },
          { key: 's1', label: 'S1', value: rs.sreversal, color: '#35dc8a' },
          { key: 's2', label: 'S2', value: rs.sreversalBack, color: '#43c8e8' },
          { key: 'max-pain-upper', label: 'Max Pain ↑', value: model.resistanceSL, color: '#ff9b45' },
          { key: 'max-pain-lower', label: 'Max Pain ↓', value: model.supportSL, color: '#ff9b45' },
        ].filter((level) => numericValue(level.value) !== null);
        if (!cancelled) setIndividualApiplatformLevels(levels);
      } catch (error) {
        // Keep the last valid levels visible during transient provider errors.
      } finally {
        busy = false;
      }
    };
    loadLevels();
    const timer = window.setInterval(loadLevels, 5000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [index, applicationTab, autotrenderView]);

  useEffect(() => {
    if (applicationTab !== 'autotrender' || autotrenderView !== 'live') return undefined;
    refresh();
    const timer = window.setInterval(() => { refresh(); }, Math.max(5, Number(autoTrenderRefreshSeconds) || 60) * 1000);
    return () => window.clearInterval(timer);
  }, [refresh, applicationTab, autotrenderView, autoTrenderRefreshSeconds]);

  // This endpoint reads the Kite market-data cache fed by the Kite WebSocket.
  // Keep its 1-second cadence independent from slower AutoTrender provider polling.
  useEffect(() => {
    if (applicationTab !== 'autotrender' || autotrenderView !== 'live') return undefined;
    let cancelled = false;
    const loadKiteIndexQuotes = async () => {
      if (kiteQuoteRefreshInFlight.current) return;
      kiteQuoteRefreshInFlight.current = true;
      try {
        const quotes = await api('/kite/market-data/autotrender-indices');
        if (!cancelled) setKiteIndexQuotes(quotes);
      } catch (error) {
        // Keep the last Kite WebSocket-backed quote snapshot visible on transient errors.
      } finally {
        kiteQuoteRefreshInFlight.current = false;
      }
    };
    loadKiteIndexQuotes();
    const timer = window.setInterval(loadKiteIndexQuotes, 1000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [applicationTab, autotrenderView]);

  const refreshKiteSessionStatus = useCallback(async () => {
    try {
      const status = await api('/kite/session/status');
      setKiteSessionStatus(status);
      if (status.status === 'login_required') {
        kiteAuthInvalidRef.current = true;
        setKiteError('Please relogin to Kite.');
      } else if (status.session_configured === true || status.authenticated === true) {
        kiteAuthInvalidRef.current = false;
        setKiteError((current) => current === 'Please relogin to Kite.' ? '' : current);
      }
    } catch (error) {
      setKiteSessionStatus({ authenticated: null, status: 'status_unavailable', error: error.message });
    }
  }, []);
  useEffect(() => {
    refreshKiteSessionStatus();
    const timer = window.setInterval(refreshKiteSessionStatus, 5000);
    return () => window.clearInterval(timer);
  }, [refreshKiteSessionStatus]);

  const refreshWebsocketStatus = useCallback(async () => {
    try {
      const status = await api('/kite/market-data/status');
      setWebsocketStatus(kiteAuthInvalidRef.current
        ? { ...status, connected: false, state: 'login_required', reason: 'Please relogin to Kite.' }
        : status);
    } catch (e) {
      setWebsocketStatus({ connected: false, state: 'unavailable', error: e.message });
    }
  }, []);
  useEffect(() => { refreshWebsocketStatus(); const timer = window.setInterval(refreshWebsocketStatus, 3000); return () => window.clearInterval(timer); }, [refreshWebsocketStatus]);

  const openHoldingOptionChain = useCallback((symbol) => {
    const normalized = String(symbol || '').trim().toUpperCase();
    if (!normalized || !holdingsOptionAvailability[normalized]?.available) return;
    navigateApp({ selectedOptionChainSymbol: normalized, applicationTab: 'option-chain' });
  }, [holdingsOptionAvailability, navigateApp]);

  const openTradeOptionChain = useCallback((symbol) => {
    const normalized = String(symbol || '').trim().toUpperCase();
    if (!normalized) return;
    navigateApp({ selectedOptionChainSymbol: normalized, applicationTab: 'option-chain' });
  }, [navigateApp]);

  useEffect(() => {
    if (applicationTab !== 'kite' || kiteTab !== 'Holdings' || !Array.isArray(kiteData?.rows)) {
      setHoldingsOptionAvailability({});
      setHoldingsOptionAvailabilityLoading(false);
      return undefined;
    }

    const symbols = [...new Set(kiteData.rows
      .map((row) => String(row.tradingsymbol ?? row.trading_symbol ?? row.symbol ?? '').trim().toUpperCase())
      .filter(Boolean))];
    if (!symbols.length) {
      setHoldingsOptionAvailability({});
      setHoldingsOptionAvailabilityLoading(false);
      return undefined;
    }

    let cancelled = false;
    setHoldingsOptionAvailability({});
    setHoldingsOptionAvailabilityLoading(true);
    api('/apiplatform/option-chain/availability?symbols=' + encodeURIComponent(symbols.join(',')))
      .then((result) => {
        if (!cancelled) setHoldingsOptionAvailability(result.availability || {});
      })
      .catch(() => {
        if (!cancelled) {
          setHoldingsOptionAvailability(Object.fromEntries(symbols.map((symbol) => [
            symbol,
            { available: false, reason: 'Option-chain availability could not be verified.' },
          ])));
        }
      })
      .finally(() => {
        if (!cancelled) setHoldingsOptionAvailabilityLoading(false);
      });

    return () => { cancelled = true; };
  }, [applicationTab, kiteTab, kiteData?.rows]);

  const loadKiteTab = useCallback(async () => {
    if (applicationTab !== 'kite' || kiteRefreshInFlight.current) return;
    kiteRefreshInFlight.current = true;
    setKiteLoading(true); setKiteError('');
    try {
      let result;
      if (kiteTab === 'Option Chain') {
        result = await api('/kite/option-chain?underlying=NIFTY&strike_count=10');
        const rows = (result.strikes || []).map((s) => ({ call_symbol: s.CE?.tradingsymbol, call_ltp: s.CE?.last_price, call_volume: s.CE?.volume, call_oi: s.CE?.oi, strike: s.strike, put_oi: s.PE?.oi, put_volume: s.PE?.volume, put_ltp: s.PE?.last_price, put_symbol: s.PE?.tradingsymbol }));
        const feed = result.market_data || {};
        const freshness = `${feed.fresh_quotes ?? 0}/${feed.total_quotes ?? rows.length} fresh · ${feed.stale_quotes ?? 0} stale · ${feed.missing_quotes ?? 0} missing`;
        const connection = feed.websocket_connected ? 'WebSocket connected' : `WebSocket ${feed.websocket_state || 'unavailable'}`;
        setKiteData({ title: 'Option Chain', subtitle: `${result.underlying || 'NIFTY'} · Expiry ${result.expiry || '—'} · Spot ${number(result.spot_price)} · ${connection} · ${freshness}`, rows });
      } else if (kiteTab === 'Orders') {
        result = await api('/kite/orders');
        setKiteData({ title: 'Orders', subtitle: (result.orders || []).length + ' orders', rows: result.orders || [] });
      } else if (kiteTab === 'Positions') {
        result = await api('/kite/positions');
        setKiteData({ title: 'Positions', subtitle: 'Net and day positions', rows: [...(result.net || []).map((r) => ({ book: 'Net', ...r })), ...(result.day || []).map((r) => ({ book: 'Day', ...r }))] });
      } else if (kiteTab === 'Holdings') {
        result = await api('/kite/holdings');
        setKiteData({ title: 'Holdings', subtitle: (result.holdings || []).length + ' holdings', rows: result.holdings || [] });
        setHoldingsHistoryLoading(true);
        try {
          const history = await api('/kite/holdings/history?period=' + encodeURIComponent(holdingsHistoryPeriod));
          setHoldingsHistory(history);
        } catch (historyError) {
          setHoldingsHistory({ history: [], snapshot_count: 0, message: historyError.message || 'Portfolio history is temporarily unavailable.' });
        } finally {
          setHoldingsHistoryLoading(false);
        }
      } else {
        const [orders, positions, holdings, funds] = await Promise.all([
          api('/kite/orders'), api('/kite/positions'), api('/kite/holdings'), api('/kite/funds'),
        ]);
        setKiteData({
          title: 'Kite Dashboard',
          subtitle: 'Live account snapshot',
          dashboard: {
            ordersToday: (orders.orders || []).length,
            netPositions: (positions.net || []).length,
            dayPositions: (positions.day || []).length,
            holdingsCount: (holdings.holdings || []).length,
            funds: funds || {},
          },
          rows: [],
        });
      }
      kiteAuthInvalidRef.current = false;
      refreshWebsocketStatus();
    } catch (e) {
      setKiteData(null);
      const message = e.message || 'Unable to load Kite data. Check Kite login and backend.';
      setKiteError(message);
      if (/please relogin to kite|kite session is not configured|incorrect.*api[_ ]?key|access[_ ]?token|token.*(expired|invalid)|unauthori[sz]ed/i.test(message)) {
        kiteAuthInvalidRef.current = true;
        setKiteError('Please relogin to Kite.');
        setKiteSessionStatus((current) => ({
          ...(current || {}),
          authenticated: false,
          session_configured: false,
          status: 'login_required',
        }));
        setWebsocketStatus((current) => ({
          ...(current || {}),
          connected: false,
          state: 'login_required',
          reason: 'Please relogin to Kite.',
        }));
      }
    } finally {
      setKiteLoading(false);
      kiteRefreshInFlight.current = false;
    }
  }, [applicationTab, kiteTab, refreshWebsocketStatus, holdingsHistoryPeriod]);

  const reconnectKite = useCallback(async () => {
    if (kiteReconnecting) return;
    // Open synchronously from the click so browser popup blockers allow the broker login.
    const loginWindow = window.open('about:blank', 'trading-platform-kite-login');
    if (!loginWindow) {
      setKiteError('Allow pop-ups for TradingPlatformNext, then click Reconnect Kite again.');
      return;
    }
    setKiteReconnecting(true);
    setKiteError('');
    try {
      const { login_url: loginUrl } = await api('/kite/login-url');
      if (!loginUrl) throw new Error('Kite login URL was not returned by the backend.');
      loginWindow.location.href = loginUrl;
      let attempts = 0;
      if (reconnectPollingRef.current) window.clearInterval(reconnectPollingRef.current);
      reconnectPollingRef.current = window.setInterval(async () => {
        attempts += 1;
        try {
          const session = await api('/kite/session/status');
          if (session.authenticated) {
            window.clearInterval(reconnectPollingRef.current);
            reconnectPollingRef.current = null;
            loginWindow.close();
            kiteAuthInvalidRef.current = false;
            setKiteSessionStatus(session);
            setKiteReconnecting(false);
            setKiteError('');
            await refreshWebsocketStatus();
            await loadKiteTab();
          } else if (attempts >= 90) {
            window.clearInterval(reconnectPollingRef.current);
            reconnectPollingRef.current = null;
            setKiteReconnecting(false);
            setKiteError(session.status === 'api_unavailable'
              ? 'Kite login could not be verified because the Kite API is temporarily unavailable. Your local session has not been reset.'
              : 'Kite login was not completed. Click Login with Kite to try again.');
          }
        } catch (error) {
          if (attempts >= 90) {
            window.clearInterval(reconnectPollingRef.current);
            reconnectPollingRef.current = null;
            setKiteReconnecting(false);
            setKiteError(error.message || 'Unable to verify the Kite session.');
          }
        }
      }, 2000);
    } catch (error) {
      loginWindow.close();
      setKiteReconnecting(false);
      setKiteError(error.message || 'Unable to start Kite login.');
    }
  }, [kiteReconnecting, loadKiteTab, refreshWebsocketStatus]);

  const resetKiteSession = useCallback(async () => {
    if (kiteResetting) return;
    const confirmed = window.confirm('Reset the local Kite connection? This clears the saved local session and disconnects its WebSocket. Existing broker orders are not changed.');
    if (!confirmed) return;
    setKiteResetting(true);
    setKiteError('');
    try {
      const result = await api('/kite/session/reset', { method: 'POST' });
      kiteAuthInvalidRef.current = true;
      setKiteSessionStatus({ authenticated: false, session_configured: false, api_available: false, status: 'login_required' });
      setWebsocketStatus({ connected: false, state: 'login_required' });
      setKiteData(null);
      setKiteError(result.message || 'Kite session reset. Click Login with Kite to authenticate again.');
    } catch (error) {
      setKiteError(error.message || 'Unable to reset the Kite session.');
    } finally {
      setKiteResetting(false);
    }
  }, [kiteResetting]);

  useEffect(() => () => {
    if (reconnectPollingRef.current) window.clearInterval(reconnectPollingRef.current);
  }, []);

  useEffect(() => {
    loadKiteTab();
    // Option Chain needs a live refresh; Holdings is loaded on entry or when
    // the user changes its history range, never on the one-second quote timer.
    if (applicationTab !== 'kite' || kiteTab !== 'Option Chain') return undefined;
    const timer = window.setInterval(() => loadKiteTab(), 1000);
    return () => window.clearInterval(timer);
  }, [applicationTab, kiteTab]);

  const openAutoTrenderUnderlying = (value) => {
    const normalized = String(value || '').trim().toUpperCase();
    if (!DEFAULT_INDICES.includes(normalized)) return;
    // A drill-down must leave the aggregate dashboard and show the requested
    // individual index. Without this flag, the previous All Indices view remains visible.
    navigateApp({ index: normalized, showAllIndices: false, autotrenderView: 'live', applicationTab: 'autotrender' });
  };

  const login = async () => {
    setLoggingIn(true);
    setError('');
    try {
      await api('/autotrender/auth/login', { method: 'POST' });
      const status = await api('/autotrender/auth/status');
      setAuth(status);
      await refresh();
    } catch (e) {
      setError(`AutoTrender login: ${e.message}`);
    } finally {
      setLoggingIn(false);
    }
  };

  const intradayRows = Array.isArray(intraday?.data) ? intraday.data : [];
  const calculatedRows = useMemo(() => buildIntradayRows(intradayRows, autotrendSettings), [intradayRows, autotrendSettings]);
  const calculatedRowsDescending = useMemo(() => [...calculatedRows].sort((a, b) => {
    const sortTime = (value) => {
      const raw = String(value || '').trim();
      const clock = raw.match(/^(\d{1,2}):(\d{2})/);
      if (clock) return Number(clock[1]) * 60 + Number(clock[2]);
      const parsed = Date.parse(raw);
      return Number.isFinite(parsed) ? parsed : raw;
    };
    const left = sortTime(a.time);
    const right = sortTime(b.time);
    if (typeof left === 'number' && typeof right === 'number') return right - left;
    return String(right).localeCompare(String(left), undefined, { numeric: true });
  }), [calculatedRows]);
  const filteredLiveIntradayRows = useMemo(() => (
    liveEnterFilter === 'ALL'
      ? calculatedRowsDescending
      : calculatedRowsDescending.filter((row) => String(row.enter ?? '').trim().toUpperCase() === liveEnterFilter)
  ), [calculatedRowsDescending, liveEnterFilter]);
  const liveEnterFilterCount = (signal) => signal === 'ALL'
    ? calculatedRows.length
    : calculatedRows.filter((row) => String(row.enter ?? '').trim().toUpperCase() === signal).length;
  useEffect(() => {
    if (!calculatedRows.length) return;
    let cancelled = false;
    const persistRows = async () => {
      try {
        await api('/autotrender/indices/' + encodeURIComponent(index) + '/intraday/persist', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ mins, rows: calculatedRows }),
        });
      } catch (e) {
        // Persistence failures must not break live market-data display.
        if (!cancelled) console.error('Unable to persist calculated AutoTrender intraday rows:', e);
      }
    };
    persistRows();
    return () => { cancelled = true; };
  }, [index, mins, calculatedRows]);

  const latest = intradayRows[intradayRows.length - 1] || {};

  // Contract direction must come from the final configured Intraday Price & VWAP entry decision,
  // not the upstream Option Signal alone. WAIT must never select a directional contract.
  const contractSignal = calculatedRowsDescending[0]?.enter === 'BUY' || calculatedRowsDescending[0]?.enter === 'SELL'
    ? calculatedRowsDescending[0].enter
    : '';

  useEffect(() => {
    let active = true;
    if (!contractSignal) {
      setSelectedContract(null);
      setContractError('Waiting for a BUY or SELL option signal.');
      setContractLoading(false);
      return () => { active = false; };
    }
    setContractLoading(true);
    api('/kite/instruments/select-atm?index=' + encodeURIComponent(index) + '&signal=' + encodeURIComponent(contractSignal))
      .then(async (result) => { if (!active) return; await api('/kite/instruments/selected-contract', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(result) }); if (active) { setSelectedContract(result); setContractError(''); } })
      .catch((e) => { if (active) { setSelectedContract(null); setContractError(e.message || 'Unable to select an option contract.'); } })
      .finally(() => { if (active) setContractLoading(false); });
    return () => { active = false; };
  }, [index, contractSignal, lastUpdated]);
  const kiteIndexRecord = kiteIndexQuotes?.data?.[index] || null;
  const liveIndexRecord = kiteIndexRecord;
  const rawDayChangePercent = liveIndexRecord?.day_change_percentage ?? liveIndexRecord?.change_percentage ?? liveIndexRecord?.changePercent ?? liveIndexRecord?.change_percent;
  const dailyChangePercent = rawDayChangePercent === null || rawDayChangePercent === undefined || rawDayChangePercent === '' ? null : numericValue(rawDayChangePercent);
  const dailyChangeAbsolute = (() => {
    const explicit = liveIndexRecord?.day_change ?? liveIndexRecord?.change ?? liveIndexRecord?.net_change;
    if (explicit !== null && explicit !== undefined && explicit !== '') return numericValue(explicit);
    const last = numericValue(liveIndexRecord?.last_price ?? liveIndexRecord?.price ?? liveIndexRecord?.ltp);
    const close = numericValue(liveIndexRecord?.close ?? liveIndexRecord?.close_price ?? liveIndexRecord?.ohlc?.close);
    return last !== null && close !== null ? last - close : null;
  })();
  const enterManualAutoTrenderTrade = async () => {
    if (!selectedContract || selectedContract.status !== 'SELECTED' ||
        !['BUY', 'SELL'].includes(contractSignal) || selectedContract.signal !== contractSignal) return;
    setManualTradeLoading(true);
    setManualTradeMessage('');
    setManualTradeError('');
    try {
      const result = await api('/trades/autotrender/manual-entry', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          index,
          signal: contractSignal,
          signal_timestamp: new Date().toISOString(),
        }),
      });
      setManualTradeMessage(`Trade entered: ${result.trade?.instrument_symbol || selectedContract.tradingsymbol}. Available in Trade Terminal.`);
    } catch (e) {
      setManualTradeError(e.message || 'Unable to enter the trade.');
    } finally {
      setManualTradeLoading(false);
    }
  };
  const graph = oi?.data?.graph || {};
  const optionSeries = Array.isArray(graph.option) ? graph.option : [];
  const futureSeries = Array.isArray(graph.future) ? graph.future : [];
  const stale = Boolean(cache?.last_refresh_error || cache?.cache?.stale);
  const hasMarketData = Boolean(intraday || oi);

  return (
    <main className={`app-shell${applicationTab === 'autotrender' && showAllIndices && autotrenderView === 'live' ? ' app-shell--all-indices' : ''}`}>
      <header className="topbar">
        <div className="brand-mark">TP</div>
        <div className="brand-copy"><strong>TradingPlatformNext</strong><span>Market Intelligence</span></div>
      <nav className="application-tabs" aria-label="Application section">
        <button type="button" className={applicationTab === 'autotrender' ? 'active' : ''} onClick={() => navigateApp({ applicationTab: 'autotrender' })}>AutoTrender</button>
        <button type="button" className={applicationTab === 'option-chain' ? 'active' : ''} onClick={() => navigateApp({ applicationTab: 'option-chain' })}>Market Intelligence</button>
        <button type="button" className={applicationTab === 'kite' ? 'active' : ''} onClick={() => navigateApp({ applicationTab: 'kite' })}>Kite</button>
        <button type="button" className={applicationTab === 'accumulation' ? 'active' : ''} onClick={() => navigateApp({ applicationTab: 'accumulation' })}>Accumulation</button>
        <button type="button" className={applicationTab === 'pnl-calendar' ? 'active' : ''} onClick={() => navigateApp({ applicationTab: 'pnl-calendar' })}>P&amp;L Calendar</button>
        {user?.role !== 'VIEWER' && <button type="button" className={applicationTab === 'trades' ? 'active' : ''} onClick={() => navigateApp({ applicationTab: 'trades' })}>Trade Terminal</button>}
        {user?.role === 'SUPER_ADMIN' && <button type="button" className={applicationTab === 'settings' ? 'active' : ''} onClick={() => navigateApp({ applicationTab: 'settings' })}>Settings</button>}
      </nav>
        <div className="topbar-right">
          <div className="theme-switch" role="group" aria-label="Appearance">
            <button type="button" className={theme === 'light' ? 'active' : ''} aria-pressed={theme === 'light'} onClick={() => setTheme('light')} title="Use light theme">☀ Light</button>
            <button type="button" className={theme === 'dark' ? 'active' : ''} aria-pressed={theme === 'dark'} onClick={() => setTheme('dark')} title="Use dark theme">☾ Dark</button>
          </div>
          {applicationTab === 'kite' && <>
            <span className={`status-pill ${kiteSessionStatus?.authenticated === true ? 'online' : 'offline'}`} title={kiteSessionStatus?.status || 'Checking Kite session'}><i />{kiteSessionStatus?.authenticated === true ? 'Kite Connected' : kiteSessionStatus?.status === 'login_required' ? 'Kite Login Required' : kiteSessionStatus?.status === 'api_unavailable' ? 'Kite API Unavailable' : 'Kite Status Checking'}</span>
            <button type="button" className="status-pill kite-reconnect-button offline" onClick={resetKiteSession} disabled={kiteResetting || kiteReconnecting}>{kiteResetting ? 'Resetting…' : 'Reset Kite'}</button>
            <button type="button" className="status-pill kite-reconnect-button" onClick={reconnectKite} disabled={kiteReconnecting || kiteResetting || kiteSessionStatus?.authenticated === true || kiteSessionStatus?.session_configured === true}>{kiteReconnecting ? 'Waiting for Kite login…' : 'Login with Kite'}</button>
          </>}
          <span className={`status-pill ${auth?.authenticated ? 'online' : 'offline'}`}><i />{auth?.authenticated ? 'AutoTrender connected' : 'AutoTrender not connected'}</span>
          <span className={`status-pill ${websocketStatus?.connected ? 'online' : 'offline'}`} title={websocketStatus?.reason || ('Kite WebSocket: ' + (websocketStatus?.state || 'checking'))}><i />WS {websocketStatus?.connected ? 'Connected' : websocketStatus?.state === 'login_required' ? 'Disconnected' : (websocketStatus?.state || 'Checking')}</span>
          {user && <details className="app-account-menu">
            <summary title={user.email}>Account <span aria-hidden="true">▾</span></summary>
            <div className="app-account-menu-popover">
              <strong>{user.email}</strong>
              <span>{String(user.role || '').replaceAll('_', ' ')}</span>
              <button type="button" onClick={onSignOut}>Sign out</button>
            </div>
          </details>}
        </div>
      </header>

      {kiteSessionStatus?.status === 'login_required' && <div role="alert" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, margin: '12px 18px', padding: '12px 16px', border: '1px solid #b45309', borderRadius: 10, background: 'rgba(245, 158, 11, 0.12)' }}>
        <div><strong>Kite login required</strong><div style={{ marginTop: 3 }}>Please relogin to Kite.</div></div>
        <button type="button" className="button primary" onClick={reconnectKite} disabled={kiteReconnecting || kiteResetting}>{kiteReconnecting ? 'Waiting for Kite login…' : 'Login with Kite'}</button>
      </div>}

      {applicationTab === 'pnl-calendar' ? <PnlCalendar api={api} /> : applicationTab === 'accumulation' ? <SwingAccumulation api={api} /> : applicationTab === 'settings' ? <SettingsPanel /> : applicationTab === 'trades' ? <TradeTerminal onUnderlyingSelect={openAutoTrenderUnderlying} onOpenOptionChain={openTradeOptionChain} /> : applicationTab === 'option-chain' ? <LtpOptionChainDashboard initialSymbol={selectedOptionChainSymbol} /> : applicationTab === 'autotrender' ? (autotrenderView === 'historical' ? <AutoTrenderHistoricalData autotrenderView={autotrenderView} navigateApp={navigateApp} mins={mins} autotrendSettings={autotrendSettings} /> : <>
      <section className="control-panel">
        <div className="index-switch" aria-label="Select index">
          <button type="button" className={showAllIndices ? 'selected' : ''} onClick={() => navigateApp({ showAllIndices: true })}>Dashboard</button>
          {DEFAULT_INDICES.map((item) => <button key={item} className={!showAllIndices && index === item ? 'selected' : ''} onClick={() => navigateApp({ index: item, showAllIndices: false })}>{item}</button>)}
        </div>
        <div className="autotrend-refresh-meta" aria-label="Chart and refresh settings">
          <span>Chart window <strong>{mins} min</strong></span>
          <span>Auto refresh <strong>{autoTrenderRefreshSeconds}s</strong></span>
        </div>
        <nav className="kite-tabs autotrender-view-switch" aria-label="AutoTrender sections"><button type="button" className={autotrenderView === 'live' ? 'active' : ''} onClick={() => navigateApp({ autotrenderView: 'live' })}>Live Data</button><button type="button" className={autotrenderView === 'historical' ? 'active' : ''} onClick={() => navigateApp({ autotrenderView: 'historical' })}>Historical Data</button></nav>
      </section>

      {error && <div className="error-banner"><strong>Data request issue</strong><span>{error}</span><button onClick={() => setError('')} aria-label="Dismiss error">×</button></div>}

      {!auth?.authenticated && <section className="auth-notice">
        <div className="notice-icon">!</div><div><strong>AutoTrender authentication required</strong><p>Use the configured backend credentials to establish a session before refreshing market data.</p></div>
        <button className="button primary" onClick={login} disabled={loggingIn}>{loggingIn ? 'Connecting…' : 'Connect AutoTrender'}</button>
      </section>}



      {showAllIndices ? <AllIndicesDashboard mins={mins} settings={autotrendSettings} kiteIndexQuotes={kiteIndexQuotes} refreshSeconds={autoTrenderRefreshSeconds} /> : <>
      <section className="price-vwap-section">
        <div className="price-vwap-workspace">
          <article className="panel price-vwap-panel">
            <div className="price-vwap-layout" style={{ gridTemplateColumns: 'minmax(0, 7fr) minmax(260px, 3fr)' }}>
              <div className="price-vwap-graph-column">
                <PriceVwapChart rows={calculatedRows} entryStartTime={autotrendSettings.autoTrenderEntryStartTime} entryEndTime={autotrendSettings.autoTrenderEntryEndTime} selectedTime={selectedLiveIntradayTime} summary={{ price: kiteIndexRecord?.last_price ?? latest.price ?? latest.close ?? latest.ltp, dayChangePercent: dailyChangePercent, dayChangeAbsolute: dailyChangeAbsolute }} enterValue={calculatedRowsDescending[0]?.enter || '—'} selectedContract={selectedContract?.status === 'SELECTED' ? selectedContract : null} tradeAction={selectedContract?.status === 'SELECTED' ? { onClick: enterManualAutoTrenderTrade, loading: manualTradeLoading, disabled: manualTradeLoading || !['BUY', 'SELL'].includes(contractSignal) || selectedContract.signal !== contractSignal } : null} tradeFeedback={manualTradeError ? <span className="manual-trade-error">{manualTradeError}</span> : manualTradeMessage ? <span className="manual-trade-success">{manualTradeMessage}</span> : null} showHeading />
              </div>
            </div>
          </article>
          <AutoTrenderActiveTrades underlyings={[index]} />
        </div>
      </section>

      <section className="content-grid">
        <article className="panel intraday-panel calculated-table-panel">
          <div className="panel-header"><div><h2>Intraday Table</h2></div></div>
          <div className="intraday-toolbar" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, padding: '4px 10px 7px', minWidth: 0 }}>
            <div className="historical-enter-filters" role="group" aria-label="Filter live intraday records by Enter signal" style={{ flex: '0 0 auto', margin: 0 }}>{['ALL', 'BUY', 'SELL', 'WAIT'].map((signal) => <button key={signal} type="button" className={liveEnterFilter === signal ? 'selected' : 'button secondary'} onClick={() => setLiveEnterFilter(signal)}>{signal === 'ALL' ? 'All' : signal} ({liveEnterFilterCount(signal)})</button>)}</div>
            <div style={{ flex: '1 1 50%', minWidth: 0, display: 'flex', justifyContent: 'center' }}>
              <ApiplatformLevelBar levels={individualApiplatformLevels} spotPrice={numericValue(kiteIndexRecord?.last_price ?? kiteIndexRecord?.price ?? kiteIndexRecord?.ltp)} />
            </div>
            <div className="panel-actions" style={{ flex: '0 0 auto', margin: 0 }}><span className="data-count">{filteredLiveIntradayRows.length} / {calculatedRows.length} points</span><button type="button" className="button secondary" onClick={() => setShowIntradayDetails((visible) => !visible)}>{showIntradayDetails ? 'Hide Details' : 'Show Details'}</button></div>
          </div>
          <div className="table-scroll calculated-table-scroll"><table className="calculated-table"><thead><tr><th>Time</th><th>VWAP Signal</th><th>Option Signal</th><th>Enter</th>{showIntradayDetails && <><th>Call</th><th>Put</th></>}<th>Diff</th><th>PCR</th><th>Price</th><th>VWAP</th>{showIntradayDetails && <><th>Call Strength (%)</th><th>Put Strength (%)</th></>}<th>Call-Put Strength Diff</th><th>Price − VWAP / Buffer (%)</th></tr></thead>
            <tbody>{filteredLiveIntradayRows.slice(0, 100).map((row) => <tr key={row.key} onClick={() => setSelectedLiveIntradayTime(row.time)} style={{ cursor: 'pointer', background: selectedLiveIntradayTime === row.time ? 'rgba(56,189,248,0.10)' : undefined }} title={`Time: ${row.time || '—'}\nPCR: ${number(row.pcr, 2)}\nPrice: ${number(row.price)}\nVWAP: ${number(row.vwap)}\nVWAP-Price Buffer: ${row.price === null || row.vwap === null ? '—' : number(row.price - row.vwap)}\nVWAP-Price Buffer (%): ${row.buffer === null ? '—' : number(row.buffer, 3) + '%'}`}>
              <td>{row.time || '—'}</td><td><span className={'signal-tag ' + (row.vwapSignal === 'BUY' ? 'signal-buy' : row.vwapSignal === 'SELL' ? 'signal-sell' : '')}>{row.vwapSignal || '—'}</span></td><td><span className={'signal-tag ' + (row.optionSignal === 'BUY' ? 'signal-buy' : row.optionSignal === 'SELL' ? 'signal-sell' : '')}>{row.optionSignal || '—'}</span></td><td><span className={'signal-tag enter-tag ' + row.enter.toLowerCase()}>{row.enter}</span></td>{showIntradayDetails && <><td>{number(row.call)}</td><td>{number(row.put)}</td></>}<td>{number(row.diff)}</td><td>{number(row.pcr, 2)}</td><td>{number(row.price)}</td><td>{number(row.vwap)}</td>
              {showIntradayDetails && <><td>{row.callStrength === null ? '—' : number(row.callStrength) + '%'}</td><td>{row.putStrength === null ? '—' : number(row.putStrength) + '%'}</td></>}
              <td className={row.strengthDiff === null ? '' : row.strengthDiff < 0 ? 'cell-positive' : row.strengthDiff > 0 ? 'cell-negative' : ''}>{row.strengthDiff === null ? '—' : `${number(row.strengthDiff)}${row.strengthDiff < 0 ? ' (Put>Call)' : row.strengthDiff > 0 ? ' (Call>Put)' : ''}`}</td>
              <td className={row.price === null || row.vwap === null ? '' : row.price - row.vwap > 0 ? 'cell-positive' : row.price - row.vwap < 0 ? 'cell-negative' : ''}>{row.price === null || row.vwap === null ? '—' : number(row.price - row.vwap)} ({row.buffer === null ? '—' : number(row.buffer, 3) + '%'})</td>
              </tr>)}
            {!filteredLiveIntradayRows.length && <tr><td colSpan={showIntradayDetails ? 14 : 10} className="empty-cell">Waiting for market data. Updates begin at 9:30 AM.</td></tr>}</tbody>
          </table></div>
        </article>


      </section>

      <footer className="footer">
      </footer>
      </>}
      </>) : <>
                <nav className="kite-tabs" aria-label="Kite sections">
          {['Dashboard', 'Option Chain', 'Orders', 'Positions', 'Holdings'].map((tab) =>
            <button key={tab} type="button" className={kiteTab === tab ? 'active' : ''} onClick={() => navigateApp({ kiteTab: tab })}>{tab}</button>
          )}
        </nav>
        <section className={`kite-data-panel panel ${kiteTab === 'Dashboard' ? 'kite-dashboard-panel' : ''}`}>
          <div className="panel-header kite-panel-header">
            <div>{kiteTab === 'Dashboard' ? <h2>Dashboard</h2> : kiteTab === 'Holdings' ? <div className="holdings-title-line"><h2>Holdings</h2><span>{(kiteData?.rows || []).length} holdings</span></div> : <><div className="eyebrow">KITE TRADING / {kiteTab.toUpperCase()}</div><h2>{kiteData?.title || kiteTab}</h2><div className="kite-data-subtitle">{kiteData?.subtitle || 'Fetching data from Kite API…'}</div></>}</div>
            {kiteTab !== 'Dashboard' && kiteTab !== 'Holdings' && <button className="button secondary" onClick={loadKiteTab} disabled={kiteLoading}>{kiteLoading ? 'Loading…' : '↻ Refresh data'}</button>}
          </div>
          {kiteError && <div className="kite-error"><strong>Unable to load Kite data</strong><span>{kiteError}</span><small>Check Kite login and backend connection.</small>{kiteSessionStatus?.status === 'login_required' && <button type="button" className="button primary" onClick={reconnectKite} disabled={kiteReconnecting}>{kiteReconnecting ? 'Waiting for Kite login…' : 'Login with Kite'}</button>}</div>}
          {kiteTab === 'Dashboard' && kiteLoading && !kiteData && <div className="kite-data-empty">Loading account summary and margins…</div>}
          {kiteTab === 'Dashboard' && kiteData?.dashboard && (() => {
            const dashboard = kiteData.dashboard;
            const segments = Object.entries(dashboard.funds || {});
            const equity = dashboard.funds?.equity || {};
            const equityAvailable = equity.available || {};
            const availableBalance = equityAvailable.live_balance ?? equity.net ?? equityAvailable.opening_balance;
            const money = (value) => {
              const parsed = numericValue(value);
              return parsed === null ? '—' : parsed.toLocaleString('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2 });
            };
            const label = (key) => String(key).replaceAll('_', ' ').replace(/\b\w/g, (letter) => letter.toUpperCase());
            const detailRows = (value) => value && typeof value === 'object' ? Object.entries(value).filter(([, amount]) => amount !== null && amount !== undefined && typeof amount !== 'object') : [];
            return <div className="kite-dashboard-content">
              <div className="kite-account-summary">
                <div className="kite-account-stat kite-account-balance"><span>Available Balance</span><strong>{money(availableBalance)}</strong></div>
                <div className="kite-account-stat"><span>Net Equity</span><strong>{money(equity.net)}</strong></div>
                <div className="kite-account-stat"><span>Orders Today</span><strong>{dashboard.ordersToday}</strong></div>
                <div className="kite-account-stat"><span>Net Positions</span><strong>{dashboard.netPositions}</strong></div>
                <div className="kite-account-stat"><span>Day Positions</span><strong>{dashboard.dayPositions}</strong></div>
                <div className="kite-account-stat"><span>Holdings</span><strong>{dashboard.holdingsCount}</strong></div>
              </div>
              <div className="kite-dashboard-section-heading"><div><h3>Segment margins</h3></div></div>
              <div className="kite-segment-grid">
                {segments.map(([segment, values]) => {
                  const available = values?.available || {};
                  const utilised = values?.utilised || {};
                  const availableItems = detailRows(available);
                  const utilisedItems = detailRows(utilised);
                  return <article className="kite-segment-card" key={segment}>
                    <div className="kite-segment-heading"><h3>{label(segment)}</h3><span className={values?.enabled ? 'kite-enabled' : 'kite-disabled'}>{values?.enabled ? 'Enabled' : 'Disabled'}</span></div>
                    <div className="kite-segment-values">
                      <div><span>Net</span><strong>{money(values?.net)}</strong></div>
                      <div><span>Available</span><strong>{money(available.live_balance ?? values?.net)}</strong></div>
                      <div><span>Utilised</span><strong>{money(utilised.debits ?? 0)}</strong></div>
                      <details className="kite-margin-details">
                        <summary>View</summary>
                        <div className="kite-margin-columns">
                          <div><h4>Available components</h4>{availableItems.length ? availableItems.map(([key, amount]) => <div className="kite-margin-row" key={key}><span>{label(key)}</span><strong>{money(amount)}</strong></div>) : <p className="kite-margin-empty">No available-margin components returned.</p>}</div>
                          <div><h4>Utilised components</h4>{utilisedItems.length ? utilisedItems.map(([key, amount]) => <div className="kite-margin-row" key={key}><span>{label(key)}</span><strong>{money(amount)}</strong></div>) : <p className="kite-margin-empty">No utilised-margin components returned.</p>}</div>
                        </div>
                      </details>
                    </div>
                  </article>;
                })}
                {!segments.length && <div className="kite-data-empty">No segment margin data returned.</div>}
              </div>
            </div>;
          })()}
          {kiteTab === 'Positions' && Array.isArray(kiteData?.rows) && kiteData.rows.length > 0 && (() => {
            const positions = kiteData.rows;
            const netPositions = positions.filter((row) => String(row.book || '').toUpperCase() === 'NET');
            const dayPositions = positions.filter((row) => String(row.book || '').toUpperCase() === 'DAY');
            const amount = (row, keys) => {
              for (const key of keys) {
                const value = numericValue(row?.[key]);
                if (value !== null) return value;
              }
              return 0;
            };
            const sum = (rows, keys) => rows.reduce((total, row) => total + amount(row, keys), 0);
            const money = (value) => Math.abs(value).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
            const pnlCard = (label, value) => <div className="positions-summary-card">
              <span>{label}</span>
              <strong className={value > 0 ? 'positive' : value < 0 ? 'negative' : 'neutral'}>{value > 0 ? '+' : value < 0 ? '−' : ''}₹{money(value)}</strong>
            </div>;
            const netPnl = sum(netPositions, ['pnl', 'profit_and_loss', 'profit_loss']);
            const dayPnl = sum(dayPositions, ['pnl', 'profit_and_loss', 'profit_loss']);
            const m2m = sum(netPositions, ['m2m', 'mtm']);
            return <div className="positions-summary" aria-label="Positions summary">
              <div className="positions-summary-card"><span>Net Positions</span><strong>{netPositions.length.toLocaleString('en-IN')}</strong></div>
              {pnlCard('Net P&L', netPnl)}
              {pnlCard('Day P&L', dayPnl)}
              {pnlCard('Total M2M', m2m)}
            </div>;
          })()}
          {kiteTab === 'Holdings' && Array.isArray(kiteData?.rows) && kiteData.rows.length > 0 && (() => {
            const holdings = kiteData.rows;
            const quantityOf = (row) => Number(row.quantity ?? row.net_quantity ?? 0);
            const averageOf = (row) => Number(row.average_price ?? row.averagePrice ?? row.average_buy_price ?? 0);
            const ltpOf = (row) => Number(row.last_price ?? row.lastPrice ?? row.price ?? row.close_price ?? 0);
            const pnlOf = (row) => Number(row.pnl ?? row.profit_and_loss ?? row.profit_loss ?? 0);
            const investment = holdings.reduce((sum, row) => sum + Math.abs(quantityOf(row)) * averageOf(row), 0);
            const currentValue = holdings.reduce((sum, row) => sum + Math.abs(quantityOf(row)) * ltpOf(row), 0);
            const totalPnl = holdings.reduce((sum, row) => sum + pnlOf(row), 0);
            const dayPnl = holdings.reduce((sum, row) => {
              const quantity = Math.abs(quantityOf(row));
              const explicit = row.day_pnl ?? row.dayPnl ?? row.day_profit_and_loss ?? row.dayProfitAndLoss;
              if (explicit !== null && explicit !== undefined && explicit !== '') return sum + Number(explicit || 0);
              const dayChange = row.day_change ?? row.dayChange;
              if (dayChange !== null && dayChange !== undefined && dayChange !== '') return sum + quantity * Number(dayChange || 0);
              const close = row.close_price ?? row.closePrice ?? row.ohlc?.close;
              return close !== null && close !== undefined && close !== '' ? sum + quantity * (ltpOf(row) - Number(close || 0)) : sum;
            }, 0);
            const dayBase = currentValue - dayPnl;
            const formatMoney = (value) => Number(value || 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
            const formatPercent = (value) => `${value >= 0 ? '+' : ''}${value.toFixed(2)}%`;
            const symbolOf = (row) => String(row.tradingsymbol || row.trading_symbol || row.symbol || '');
            const dayPnlOf = (row) => {
              const explicit = row.day_pnl ?? row.dayPnl ?? row.day_profit_and_loss ?? row.dayProfitAndLoss;
              if (explicit !== null && explicit !== undefined && explicit !== '') return Number(explicit || 0);
              const change = row.day_change ?? row.dayChange;
              if (change !== null && change !== undefined && change !== '') return Math.abs(quantityOf(row)) * Number(change || 0);
              const close = row.close_price ?? row.closePrice ?? row.ohlc?.close;
              return close !== null && close !== undefined && close !== '' ? Math.abs(quantityOf(row)) * (ltpOf(row) - Number(close || 0)) : 0;
            };
            const availableLetters = [...new Set(holdings.map((row) => symbolOf(row).trim().charAt(0).toUpperCase()).filter((letter) => /^[A-Z]$/.test(letter)))].sort();
            const hasNumericSymbols = holdings.some((row) => /^\d/.test(symbolOf(row).trim()));
            const hasSpecialSymbols = holdings.some((row) => /^[^A-Z0-9]/i.test(symbolOf(row).trim()));
            const normalizeHoldingSearch = (value) => String(value || '').normalize('NFKC').replace(/&amp;/gi, '&').trim().toUpperCase();
            const filtered = holdings.filter((row) => {
              const symbol = normalizeHoldingSearch(symbolOf(row));
              const firstCharacter = symbol.charAt(0);
              const pnl = pnlOf(row);
              const searchTerm = normalizeHoldingSearch(holdingsSearch);
              const matchesSearch = !searchTerm || symbol.includes(searchTerm);
              const matchesLetter = holdingsLetter === 'ALL' ||
                (holdingsLetter === '0-9' && /^\d/.test(symbol)) ||
                (holdingsLetter === '#' && /^[^A-Z0-9]/i.test(symbol)) ||
                firstCharacter === holdingsLetter;
              return matchesSearch && matchesLetter &&
                (!holdingsOCOnly || holdingsOptionAvailability[symbol]?.available === true) &&
                (holdingsProfitFilter === 'ALL' || (holdingsProfitFilter === 'PROFITABLE' && pnl > 0) || (holdingsProfitFilter === 'LOSS' && pnl < 0) || (holdingsProfitFilter === 'BREAKEVEN' && pnl === 0));
            });
            const sortedHoldings = [...filtered].sort((left, right) => {
              if (holdingsSort === 'PNL_DESC') return pnlOf(right) - pnlOf(left);
              if (holdingsSort === 'PNL_ASC') return pnlOf(left) - pnlOf(right);
              if (holdingsSort === 'INVESTED') return Math.abs(quantityOf(right)) * averageOf(right) - Math.abs(quantityOf(left)) * averageOf(left);
              if (holdingsSort === 'DAY_LOSS') return dayPnlOf(left) - dayPnlOf(right);
              return symbolOf(left).localeCompare(symbolOf(right));
            });
            const topFive = [...holdings].sort((left, right) => Math.abs(quantityOf(right)) * ltpOf(right) - Math.abs(quantityOf(left)) * ltpOf(left)).slice(0, 5);
            const topFiveShare = currentValue ? topFive.reduce((sum, row) => sum + Math.abs(quantityOf(row)) * ltpOf(row), 0) / currentValue * 100 : 0;
            const counts = {
              ALL: holdings.length,
              PROFITABLE: holdings.filter((row) => pnlOf(row) > 0).length,
              LOSS: holdings.filter((row) => pnlOf(row) < 0).length,
              BREAKEVEN: holdings.filter((row) => pnlOf(row) === 0).length,
            };
            return <div className="holdings-filters">
              <div className="holdings-portfolio-summary" aria-label="Holdings portfolio summary">
                <div className="holdings-summary-item"><span>Total investment</span><strong>₹{formatMoney(investment)}</strong></div>
                <div className="holdings-summary-item"><span>Current value</span><strong>₹{formatMoney(currentValue)}</strong></div>
                <div className="holdings-summary-item holdings-pnl-card"><span>Day's P&amp;L</span><strong><span className={`holdings-pnl-amount ${dayPnl > 0 ? 'positive' : dayPnl < 0 ? 'negative' : 'neutral'}`}>{dayPnl > 0 ? '+' : dayPnl < 0 ? '−' : ''}₹{formatMoney(Math.abs(dayPnl))}</span><small className={`holdings-pnl-percent ${dayPnl > 0 ? 'positive' : dayPnl < 0 ? 'negative' : 'neutral'}`}>{formatPercent(dayBase ? dayPnl / Math.abs(dayBase) * 100 : 0)}</small></strong></div>
                <div className="holdings-summary-item holdings-pnl-card"><span>Total P&amp;L</span><strong><span className={`holdings-pnl-amount ${totalPnl > 0 ? 'positive' : totalPnl < 0 ? 'negative' : 'neutral'}`}>{totalPnl > 0 ? '+' : totalPnl < 0 ? '−' : ''}₹{formatMoney(Math.abs(totalPnl))}</span><small className={`holdings-pnl-percent ${totalPnl > 0 ? 'positive' : totalPnl < 0 ? 'negative' : 'neutral'}`}>{formatPercent(investment ? totalPnl / investment * 100 : 0)}</small></strong></div>
                <div className="holdings-summary-item"><span>Overall return</span><strong className={totalPnl > 0 ? 'positive' : totalPnl < 0 ? 'negative' : 'neutral'}>{formatPercent(investment ? totalPnl / investment * 100 : 0)}</strong></div>
                <div className="holdings-summary-item"><span>Profitable holdings</span><strong>{counts.PROFITABLE} <small>/ {holdings.length}</small></strong></div>
              </div>
              <section className="holdings-history-panel" aria-label="Historical portfolio performance">
                <div className="holdings-history-header">
                  <div><h3>Portfolio performance</h3><span>{holdingsHistory.snapshot_count || 0} daily snapshots · End-of-day values</span></div>
                  <div className="holdings-history-periods" role="group" aria-label="Portfolio history period">
                    {['1W','1M','3M','6M','1Y','ALL'].map((period) => <button key={period} type="button" className={holdingsHistoryPeriod === period ? 'active' : ''} disabled={holdingsHistoryLoading} onClick={async () => {
                      setHoldingsHistoryPeriod(period);
                      setHoldingsHistoryLoading(true);
                      try {
                        const history = await api('/kite/holdings/history?period=' + encodeURIComponent(period));
                        setHoldingsHistory(history);
                      } catch (historyError) {
                        setHoldingsHistory({ history: [], snapshot_count: 0, message: historyError.message || 'Portfolio history is temporarily unavailable.' });
                      } finally {
                        setHoldingsHistoryLoading(false);
                      }
                    }}>{period}</button>)}
                  </div>
                </div>
                {holdingsHistoryLoading ? <div className="holdings-history-empty">Loading saved portfolio snapshots…</div> : (holdingsHistory.history || []).length >= 2 ? (() => {
                  const points = holdingsHistory.history;
                  const values = points.map((point) => Number(point.current_value || 0));
                  const min = Math.min(...values);
                  const max = Math.max(...values);
                  const spread = max - min || Math.max(1, Math.abs(max) * 0.01);
                  const coords = values.map((value, index) => {
                    const x = points.length === 1 ? 50 : index / (points.length - 1) * 1000;
                    const y = 150 - ((value - min) / spread) * 125 - 10;
                    return { x, y, value, date: points[index].date };
                  });
                  const latest = points[points.length - 1];
                  const first = points[0];
                  const change = Number(latest.current_value || 0) - Number(first.current_value || 0);
                  const changePct = first.current_value ? change / Math.abs(Number(first.current_value)) * 100 : 0;
                  return <div className="holdings-history-chart-wrap">
                    <div className="holdings-history-kpis">
                      <div><span>Latest portfolio value</span><strong>₹{formatMoney(latest.current_value)}</strong></div>
                      <div><span>Change in selected period</span><strong className={change > 0 ? 'positive' : change < 0 ? 'negative' : ''}>{change > 0 ? '+' : change < 0 ? '−' : ''}₹{formatMoney(Math.abs(change))} <small>({formatPercent(changePct)})</small></strong></div>
                      <div><span>Latest total P&amp;L</span><strong className={latest.total_pnl > 0 ? 'positive' : latest.total_pnl < 0 ? 'negative' : ''}>₹{formatMoney(latest.total_pnl)}</strong></div>
                    </div>
                    <svg className="holdings-history-chart" viewBox="0 0 1000 180" role="img" aria-label="Daily end-of-day portfolio current value history">
                      <line x1="0" y1="150" x2="1000" y2="150" />
                      <polyline points={coords.map((point) => point.x + ',' + point.y).join(' ')} />
                      {coords.map((point) => <circle key={point.date} cx={point.x} cy={point.y} r="3"><title>{point.date}: ₹{formatMoney(point.value)}</title></circle>)}
                    </svg>
                    <div className="holdings-history-axis"><span>{first.date}</span><span>{latest.date}</span></div>
                  </div>;
                })() : <div className="holdings-history-empty">{holdingsHistory.message || 'Historical performance will appear after more daily snapshots are collected.'}</div>}
              </section>
              <div className="holdings-tools">
                <input type="search" value={holdingsSearch} onChange={(event) => setHoldingsSearch(event.target.value)} placeholder="Search instrument…" aria-label="Search holdings by instrument" />
                <div className="holdings-sort-actions" aria-label="Sort holdings">
                  {[['SYMBOL','Symbol'],['PNL_DESC','Highest P&L'],['PNL_ASC','Lowest P&L'],['INVESTED','Highest investment'],['DAY_LOSS','Largest day loss']].map(([key,label]) => <button type="button" key={key} className={holdingsSort === key ? 'active' : ''} onClick={() => setHoldingsSort(key)}>{label}</button>)}
                </div>
              </div>
              <div className="holdings-filter-secondary-row">
                <div className="holdings-alphabet" aria-label="Filter portfolio holdings by first letter">
                  <button type="button" className={holdingsLetter === 'ALL' ? 'active' : ''} onClick={() => setHoldingsLetter('ALL')}>All</button>
                  {availableLetters.map((letter) => <button key={letter} type="button" className={holdingsLetter === letter ? 'active' : ''} onClick={() => setHoldingsLetter(letter)}>{letter}</button>)}
                  {hasNumericSymbols && <button type="button" className={holdingsLetter === '0-9' ? 'active' : ''} onClick={() => setHoldingsLetter('0-9')}>0–9</button>}
                  {hasSpecialSymbols && <button type="button" className={holdingsLetter === '#' ? 'active' : ''} onClick={() => setHoldingsLetter('#')}>#</button>}
                </div>
                <div className="holdings-profit-filters" aria-label="Filter holdings by profitability">
                  <button type="button" className={holdingsOCOnly ? 'active' : ''} disabled={holdingsOptionAvailabilityLoading} onClick={() => setHoldingsOCOnly((value) => !value)} title="Show only holdings whose OC button is enabled">OC Enabled<span>{holdingsOptionAvailabilityLoading ? '…' : holdings.filter((row) => holdingsOptionAvailability[String(row.tradingsymbol ?? row.trading_symbol ?? row.symbol ?? '').trim().toUpperCase()]?.available === true).length}</span></button>
                  {[['ALL','All'],['PROFITABLE','Profitable'],['LOSS','Loss-making'],['BREAKEVEN','Break-even']].map(([key,labelText]) => <button type="button" key={key} className={holdingsProfitFilter === key ? 'active' : ''} onClick={() => setHoldingsProfitFilter(key)}>{labelText}<span>{counts[key]}</span></button>)}
                </div>
              </div>
              <details className="holdings-concentration">
                <summary>Portfolio concentration · Top 5 holdings represent {topFiveShare.toFixed(1)}% of current value</summary>
                <div className="holdings-concentration-list">{topFive.map((row) => {
                  const value = Math.abs(quantityOf(row)) * ltpOf(row);
                  const share = currentValue ? value / currentValue * 100 : 0;
                  return <div className="holdings-concentration-row" key={symbolOf(row)}><span>{symbolOf(row)}</span><div><i style={{ width: `${share}%` }} /></div><strong>{share.toFixed(1)}%</strong></div>;
                })}</div>
              </details>
              <KiteDataTable rows={sortedHoldings} holdingsMode onActionComplete={loadKiteTab} optionChainAvailability={holdingsOptionAvailability} optionChainAvailabilityLoading={holdingsOptionAvailabilityLoading} onOpenOptionChain={openHoldingOptionChain} hiddenColumns={['instrument_token', 'isin', 'product', 't1_quantity', 'authorised_quantity', 'authorisation', 'last_quantity', 'authorised_date', 'discrepancy', 'short_quantity', 'used_quantity', 'mtf', 'realised_quantity', 'realized_quantity', 'opening_quantity', 'collateral_quantity', 'collateral_type']} emptyText="No holdings match the selected filters." />
            </div>;
          })()}
          {kiteTab !== 'Dashboard' && kiteTab !== 'Holdings' && (kiteLoading && !kiteData ? <div className="kite-data-empty">Loading {kiteTab.toLowerCase()}…</div> : <KiteDataTable rows={kiteData?.rows || []} positionsMode={kiteTab === 'Positions'} emptyText={kiteError ? 'Data unavailable until the Kite API request succeeds.' : 'No records returned by Kite.'} />)}
          {kiteTab === 'Holdings' && (!Array.isArray(kiteData?.rows) || kiteData.rows.length === 0) && (kiteLoading && !kiteData ? <div className="kite-data-empty">Loading holdings…</div> : <KiteDataTable rows={[]} emptyText={kiteError ? 'Data unavailable until the Kite API request succeeds.' : 'No holdings returned by Kite.'} />)}
          <div className="panel-footer">{kiteTab === 'Option Chain' ? 'Option-chain quotes refresh every 3 seconds. Quote freshness is based on the time the backend received the Kite tick; stale or missing values are identified in the panel subtitle.' : kiteTab === "Holdings" ? "Place BUY/SELL orders directly from your holdings." : ""}</div>
        </section>
      </>}
    </main>
  );
}