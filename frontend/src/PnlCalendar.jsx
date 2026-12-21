import React, { useCallback, useEffect, useMemo, useState } from 'react';

const MONTHS = ['January','February','March','April','May','June','July','August','September','October','November','December'];
const WEEKDAYS = ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];
const money = (value) => {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value || 0);
  return (n < 0 ? '−' : n > 0 ? '+' : '') + '₹' + Math.abs(n).toLocaleString('en-IN', { maximumFractionDigits: 0 });
};
const dateKey = (year, month, day) => `${year}-${String(month + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
const mondayOffset = (date) => (date.getDay() + 6) % 7;

function PnlCalendar({ api }) {
  const today = new Date(new Date().toLocaleString('en-US', { timeZone: 'Asia/Kolkata' }));
  const [year, setYear] = useState(today.getFullYear());
  const [month, setMonth] = useState(today.getMonth());
  const [view, setView] = useState('quarter');
  const [quarterIndex, setQuarterIndex] = useState(Math.floor(today.getMonth() / 3));
  const [daily, setDaily] = useState([]);
  const [missingPnlTrades, setMissingPnlTrades] = useState(0);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [selectedDate, setSelectedDate] = useState(null);
  const [selectedTrades, setSelectedTrades] = useState([]);
  const [tradesLoading, setTradesLoading] = useState(false);
  const [tradesError, setTradesError] = useState('');
  const [tradeFilter, setTradeFilter] = useState('ALL');

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    setRefreshing(true);
    setError('');
    try {
      const result = await api('/trades/pnl/calendar?year=' + encodeURIComponent(year));
      setDaily(Array.isArray(result.daily) ? result.daily : []);
      setMissingPnlTrades(Number(result.closed_trades_without_saved_realized_pnl || 0));
    } catch (e) {
      setError(e?.message || 'Unable to load Trading Terminal P&L calendar.');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [api, year]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    const timer = window.setInterval(() => load(true), 60000);
    return () => window.clearInterval(timer);
  }, [load]);

  useEffect(() => {
    if (!selectedDate) {
      setSelectedTrades([]);
      setTradesError('');
      return;
    }
    let active = true;
    setTradesLoading(true);
    setSelectedTrades([]);
    setTradesError('');
    api('/trades/pnl/calendar/' + encodeURIComponent(selectedDate) + '/trades')
      .then((result) => { if (active) setSelectedTrades(Array.isArray(result.trades) ? result.trades : []); })
      .catch((e) => { if (active) setTradesError(e?.message || 'Unable to load trades for this date.'); })
      .finally(() => { if (active) setTradesLoading(false); });
    return () => { active = false; };
  }, [api, selectedDate]);

  const byDate = useMemo(() => new Map(daily.map((row) => [row.date, row])), [daily]);
  const yearMaximum = useMemo(() => Math.max(0, ...daily.map((row) => Math.abs(Number(row.gross_realized_pnl || 0)))), [daily]);
  const intensity = (value) => {
    if (!value || !yearMaximum) return 0;
    const ratio = Math.abs(value) / yearMaximum;
    return ratio >= .75 ? 4 : ratio >= .5 ? 3 : ratio >= .25 ? 2 : 1;
  };
  const monthDays = useMemo(() => {
    const count = new Date(year, month + 1, 0).getDate();
    return Array.from({ length: count }, (_, i) => {
      const date = dateKey(year, month, i + 1);
      return { date, day: i + 1, record: byDate.get(date) || null };
    });
  }, [year, month, byDate]);
  const monthRows = monthDays.filter((item) => item.record);
  const monthPnl = monthRows.reduce((sum, item) => sum + Number(item.record.gross_realized_pnl || 0), 0);
  const positiveDays = monthRows.filter((item) => Number(item.record.gross_realized_pnl) > 0).length;
  const negativeDays = monthRows.filter((item) => Number(item.record.gross_realized_pnl) < 0).length;
  const bestDay = monthRows.reduce((best, item) => !best || Number(item.record.gross_realized_pnl) > Number(best.record.gross_realized_pnl) ? item : best, null);
  const worstDay = monthRows.reduce((worst, item) => !worst || Number(item.record.gross_realized_pnl) < Number(worst.record.gross_realized_pnl) ? item : worst, null);
  const selected = selectedDate ? byDate.get(selectedDate) : null;
  const tradeCategory = (trade) => {
    const label = String(trade.strategy || '').toUpperCase();
    if (label.includes('AUTOTRENDER')) return 'AUTOTRENDER';
    if (label.includes('SWING')) return 'SWING';
    return 'OTHER';
  };
  const tradeFilterCounts = useMemo(() => ({
    ALL: selectedTrades.length,
    AUTOTRENDER: selectedTrades.filter((trade) => tradeCategory(trade) === 'AUTOTRENDER').length,
    SWING: selectedTrades.filter((trade) => tradeCategory(trade) === 'SWING').length,
    OTHER: selectedTrades.filter((trade) => tradeCategory(trade) === 'OTHER').length,
  }), [selectedTrades]);
  const visibleSelectedTrades = useMemo(
    () => tradeFilter === 'ALL' ? selectedTrades : selectedTrades.filter((trade) => tradeCategory(trade) === tradeFilter),
    [selectedTrades, tradeFilter],
  );

  const changeMonth = (delta) => {
    const next = new Date(year, month + delta, 1);
    setYear(next.getFullYear());
    setMonth(next.getMonth());
    setSelectedDate(null);
  };
  const yearMonths = MONTHS.map((name, index) => {
    const rows = daily.filter((row) => Number(row.date.slice(5, 7)) === index + 1);
    const total = rows.reduce((sum, row) => sum + Number(row.gross_realized_pnl || 0), 0);
    return { name, index, rows, total };
  });
  const quarters = [0, 1, 2, 3].map((quarterIndex) => {
    const months = yearMonths.slice(quarterIndex * 3, quarterIndex * 3 + 3);
    const rows = months.flatMap((item) => item.rows);
    return {
      index: quarterIndex,
      label: `Q${quarterIndex + 1}`,
      months,
      rows,
      total: rows.reduce((sum, row) => sum + Number(row.gross_realized_pnl || 0), 0),
    };
  }).filter((quarter) => quarter.rows.length > 0);

  return <main className="pnl-calendar-page pnl-calendar-compact">
    <style>{`
      .pnl-calendar-compact .pnl-month-calendar{width:min(100%,820px);height:auto;min-height:0;margin:0 auto;display:grid;grid-template-rows:20px repeat(6,49px);grid-auto-rows:49px;align-content:start;align-items:stretch;gap:3px;padding:9px 10px;box-sizing:border-box}
      .pnl-calendar-compact .pnl-day-cell{min-height:49px;height:49px;padding:5px 7px;gap:2px}
      .pnl-calendar-compact .pnl-year-grid{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;padding:10px}
      .pnl-calendar-compact .pnl-quarter-view{padding:10px}
      .pnl-calendar-compact .pnl-quarter-tabs{display:flex;gap:6px;margin:0 0 10px;flex-wrap:wrap}
      .pnl-calendar-compact .pnl-quarter-tab{padding:6px 12px;border:1px solid var(--line,#334155);border-radius:6px;background:transparent;color:inherit;cursor:pointer}
      .pnl-calendar-compact .pnl-quarter-tab.active{border-color:var(--ui-accent,#4b9bff);background:rgba(59,130,246,.16)}
      .pnl-calendar-compact .pnl-quarter-summary{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:9px 11px;margin-bottom:10px;border:1px solid var(--line,#334155);border-radius:7px}
      .pnl-calendar-compact .pnl-quarter-months{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
      .pnl-calendar-compact .pnl-quarter-month{min-width:0;padding:9px;border:1px solid var(--line,#334155);border-radius:7px;background:var(--panel-soft,rgba(30,41,59,.25))}
      .pnl-calendar-compact .pnl-quarter-month-head{display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:8px}
      .pnl-calendar-compact .pnl-quarter-month-head strong{font-size:12px}
      .pnl-calendar-compact .pnl-quarter-month-head b{font-size:11px}
      .pnl-calendar-compact .pnl-quarter-weekdays,.pnl-calendar-compact .pnl-quarter-days{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:3px}
      .pnl-calendar-compact .pnl-quarter-weekdays{margin-bottom:4px}
      .pnl-calendar-compact .pnl-quarter-weekdays span{text-align:center;font-size:9px;color:var(--muted,#94a3b8)}
      .pnl-calendar-compact .pnl-quarter-day{display:flex;align-items:center;justify-content:center;min-width:0;height:26px;padding:0;border:1px solid transparent;border-radius:4px;background:rgba(100,116,139,.10);color:inherit;font-size:10px;cursor:pointer}
      .pnl-calendar-compact .pnl-quarter-day.blank{visibility:hidden;pointer-events:none}
      .pnl-calendar-compact .pnl-quarter-day.profit{background:#c8ead7;color:#14532d}
      .pnl-calendar-compact .pnl-quarter-day.loss{background:#f8dede;color:#7f1d1d}
      .pnl-calendar-compact .pnl-quarter-day.selected{outline:2px solid var(--ui-accent,#4b9bff);outline-offset:1px}
      .pnl-calendar-compact .pnl-quarter-day.today{font-weight:800;text-decoration:underline}
      .pnl-calendar-compact .pnl-quarter-legend{display:flex;align-items:center;gap:7px;flex-wrap:wrap;margin:10px 0 2px;padding:7px 2px;color:var(--muted,#94a3b8);font-size:11px}
      .pnl-calendar-compact .pnl-quarter-legend-swatch{display:inline-block;width:13px;height:13px;border:1px solid rgba(148,163,184,.25);border-radius:3px;background:rgba(100,116,139,.10)}
      .pnl-calendar-compact .pnl-quarter-legend-swatch.profit{background:#c8ead7}
      .pnl-calendar-compact .pnl-quarter-legend-swatch.loss{background:#f8dede}

      .pnl-calendar-compact .pnl-year-month{min-width:0;padding:8px}
      .pnl-calendar-compact .pnl-year-month-head{gap:4px;align-items:flex-start;flex-direction:column}
      .pnl-calendar-compact .pnl-mini-calendar{grid-template-columns:repeat(7,minmax(0,1fr));gap:2px;margin:6px 0}
      .pnl-calendar-compact .pnl-mini-calendar i{height:7px;border-radius:2px}
      .pnl-calendar-compact .pnl-selected-day{gap:10px;padding:10px 12px}
      .pnl-calendar-compact .pnl-selected-trades{padding:10px 12px;border-top:1px solid var(--line,#334155)}
      .pnl-calendar-compact .pnl-selected-trades-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
      .pnl-calendar-compact .pnl-trade-filters{display:flex;align-items:center;gap:5px;flex-wrap:wrap}
      .pnl-calendar-compact .pnl-trade-filter{display:inline-flex;align-items:center;gap:5px;padding:5px 9px;border:1px solid var(--line,#334155);border-radius:6px;background:transparent;color:inherit;font:inherit;font-size:11px;cursor:pointer}
      .pnl-calendar-compact .pnl-trade-filter.active{border-color:var(--ui-accent,#4b9bff);background:rgba(59,130,246,.16);color:var(--ui-text-strong,#f1f5fc)}
      .pnl-calendar-compact .pnl-trade-filter span{opacity:.75;font-variant-numeric:tabular-nums}
      .pnl-calendar-compact .pnl-trades-table-wrap{overflow-x:auto}
      .pnl-calendar-compact .pnl-trades-table{width:100%;border-collapse:collapse;min-width:760px;font-size:11px}
      .pnl-calendar-compact .pnl-trades-table th,.pnl-calendar-compact .pnl-trades-table td{padding:7px 8px;border-bottom:1px solid var(--line,#334155);text-align:left;white-space:nowrap}
      .pnl-calendar-compact .pnl-trades-table th{color:var(--muted,#94a3b8);font-weight:650}
      .pnl-calendar-compact .pnl-trades-table td:last-child,.pnl-calendar-compact .pnl-trades-table th:last-child{text-align:right}
      .pnl-calendar-compact .pnl-trade-mode{font-size:9px;font-weight:750;padding:2px 5px;border-radius:4px;background:#26374d}
      @media(max-width:1100px){.pnl-calendar-compact .pnl-year-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
      @media(max-width:900px){.pnl-calendar-compact .pnl-quarter-months{grid-template-columns:1fr}}
      @media(max-width:560px){.pnl-calendar-compact .pnl-year-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.pnl-calendar-compact .pnl-quarter-months{gap:7px}.pnl-calendar-compact .pnl-quarter-month{padding:6px}.pnl-calendar-compact .pnl-quarter-day{height:23px}.pnl-calendar-compact .pnl-day-cell{min-height:43px;height:43px;padding:4px}}
    `}</style>
    <header className="pnl-page-heading">
      <div><div className="pnl-eyebrow">PERFORMANCE / TRADING TERMINAL</div><h1>P&amp;L Calendar</h1><p>Daily gross realised profit and loss · Paper and live terminal trades</p></div>
      <div className="pnl-heading-actions"><span className="pnl-source-pill">TERMINAL · GROSS REALISED</span><button type="button" className="button secondary" onClick={() => load()} disabled={refreshing}>{refreshing ? 'Refreshing…' : '↻ Refresh'}</button></div>
    </header>

    {error && <div className="pnl-error" role="alert">{error}</div>}

    <section className="pnl-summary-grid" aria-label="Monthly P&L summary">
      <article className="pnl-summary-card pnl-summary-total"><span>{MONTHS[month]} {year} · Gross realised P&amp;L</span><strong className={monthPnl > 0 ? 'positive' : monthPnl < 0 ? 'negative' : ''}>{money(monthPnl)}</strong><small>{monthRows.length} trading days</small></article>
      <article className="pnl-summary-card"><span>Profitable days</span><strong className="positive">{positiveDays}</strong><small>Days with positive realised P&amp;L</small></article>
      <article className="pnl-summary-card"><span>Loss-making days</span><strong className="negative">{negativeDays}</strong><small>Days with negative realised P&amp;L</small></article>
      <article className="pnl-summary-card"><span>Best day</span><strong className="positive">{bestDay ? money(bestDay.record.gross_realized_pnl) : '—'}</strong><small>{bestDay ? bestDay.date : 'No recorded data'}</small></article>
      <article className="pnl-summary-card"><span>Worst day</span><strong className="negative">{worstDay ? money(worstDay.record.gross_realized_pnl) : '—'}</strong><small>{worstDay ? worstDay.date : 'No captured data'}</small></article>
    </section>

    <section className="pnl-calendar-panel">
      <div className="pnl-calendar-toolbar">
        <div className="pnl-calendar-period">
          <button type="button" className="pnl-icon-button" onClick={() => view === 'month' ? changeMonth(-1) : setYear((v) => v - 1)} aria-label="Previous period">‹</button>
          <h2>{view === 'month' ? MONTHS[month] + ' ' + year : view === 'quarter' ? 'Quarterly overview · ' + year : 'Year overview · ' + year}</h2>
          <button type="button" className="pnl-icon-button" onClick={() => view === 'month' ? changeMonth(1) : setYear((v) => v + 1)} aria-label="Next period">›</button>
          <button type="button" className="pnl-today-button" onClick={() => { setYear(today.getFullYear()); setMonth(today.getMonth()); setView('month'); setSelectedDate(null); }}>Today</button>
        </div>
        <div className="pnl-view-switch" role="group" aria-label="Calendar view">
          <button type="button" className={view === 'month' ? 'active' : ''} onClick={() => setView('month')}>Month</button>
          <button type="button" className={view === 'quarter' ? 'active' : ''} onClick={() => { setView('quarter'); setSelectedDate(null); }}>Quarter</button>
          <button type="button" className={view === 'year' ? 'active' : ''} onClick={() => { setView('year'); setSelectedDate(null); }}>Year overview</button>
        </div>
      </div>

      {loading ? <div className="pnl-calendar-empty">Loading daily P&amp;L…</div> : view === 'month' ? <>
        <div className="pnl-month-calendar" role="grid" aria-label={MONTHS[month] + ' ' + year}>
          {WEEKDAYS.map((day) => <div className="pnl-weekday" role="columnheader" key={day}>{day}</div>)}
          {Array.from({ length: mondayOffset(new Date(year, month, 1)) }, (_, index) => <div className="pnl-calendar-blank" key={'blank-' + index} />)}
          {monthDays.map(({ date, day, record }) => {
            const pnl = Number(record?.gross_realized_pnl || 0);
            const hasRecord = Boolean(record);
            const tone = !hasRecord ? 'empty' : pnl > 0 ? 'profit' : pnl < 0 ? 'loss' : 'flat';
            return <button type="button" key={date} role="gridcell" aria-label={date + (hasRecord ? ', ' + money(pnl) : ', no captured P&L')} aria-pressed={selectedDate === date} className={'pnl-day-cell ' + tone + (hasRecord ? ' intensity-' + intensity(pnl) : '') + (selectedDate === date ? ' selected' : '')} onClick={() => setSelectedDate(date)} title={date + (hasRecord ? ' · ' + money(pnl) : ' · No recorded P&L')}>
              <span className="pnl-day-number">{day}</span><strong>{hasRecord ? money(pnl) : '—'}</strong>{hasRecord && <small>{record.realized_instruments || 0} instr.</small>}
            </button>;
          })}
        </div>
        <div className="pnl-calendar-legend"><span>Loss</span><i className="loss intensity-1"/><i className="loss intensity-2"/><i className="loss intensity-3"/><i className="loss intensity-4"/><span className="pnl-legend-gap">Profit</span><i className="profit intensity-1"/><i className="profit intensity-2"/><i className="profit intensity-3"/><i className="profit intensity-4"/></div>
      </> : view === 'quarter' ? <div className="pnl-quarter-view">
        <div className="pnl-quarter-tabs" role="group" aria-label="Select quarter">
          {[0, 1, 2, 3].map((index) => <button type="button" key={index} className={'pnl-quarter-tab' + (quarterIndex === index ? ' active' : '')} aria-pressed={quarterIndex === index} onClick={() => { setQuarterIndex(index); setSelectedDate(null); }}>Q{index + 1}</button>)}
        </div>
        {(() => {
          const quarter = [0, 1, 2, 3][quarterIndex];
          const quarterMonths = yearMonths.slice(quarter * 3, quarter * 3 + 3);
          const quarterTotal = quarterMonths.reduce((sum, item) => sum + item.total, 0);
          const quarterTradeDays = quarterMonths.reduce((sum, item) => sum + item.rows.length, 0);
          return <>
            <div className="pnl-quarter-summary"><strong>Q{quarter + 1} · {MONTHS[quarter * 3]} – {MONTHS[quarter * 3 + 2]} {year}</strong><span className={quarterTotal > 0 ? 'positive' : quarterTotal < 0 ? 'negative' : ''}>{money(quarterTotal)}</span><small>{quarterTradeDays} trading days</small></div>
            <div className="pnl-quarter-months">
              {quarterMonths.map((item) => {
                const count = new Date(year, item.index + 1, 0).getDate();
                const offset = mondayOffset(new Date(year, item.index, 1));
                const cells = [...Array(offset).fill(null), ...Array.from({ length: count }, (_, day) => day + 1)];
                return <section className="pnl-quarter-month" key={item.name}>
                  <div className="pnl-quarter-month-head"><strong>{item.name}</strong><b className={item.total > 0 ? 'positive' : item.total < 0 ? 'negative' : ''}>{item.rows.length ? money(item.total) : '—'}</b></div>
                  <div className="pnl-quarter-weekdays">{WEEKDAYS.map((day) => <span key={day}>{day.slice(0, 1)}</span>)}</div>
                  <div className="pnl-quarter-days">
                    {cells.map((day, cellIndex) => {
                      if (day === null) return <span className="pnl-quarter-day blank" key={'blank-' + cellIndex}>·</span>;
                      const key = dateKey(year, item.index, day);
                      const record = byDate.get(key);
                      const pnl = Number(record?.gross_realized_pnl || 0);
                      const tone = record ? pnl > 0 ? 'profit' : pnl < 0 ? 'loss' : '' : '';
                      return <button type="button" key={key} className={'pnl-quarter-day ' + tone + (selectedDate === key ? ' selected' : '') + (key === dateKey(today.getFullYear(), today.getMonth(), today.getDate()) ? ' today' : '')} title={record ? key + ' · ' + money(pnl) : key} aria-pressed={selectedDate === key} onClick={() => setSelectedDate(key)}>{day}</button>;
                    })}
                  </div>
                  <small>{item.rows.length} trading days</small>
                </section>;
              })}
            </div>
            <div className="pnl-quarter-legend" aria-label="Calendar legend">
              <span className="pnl-quarter-legend-swatch profit" /> <span>Profit</span>
              <span className="pnl-quarter-legend-swatch loss" /> <span>Loss</span>
              <span className="pnl-quarter-legend-swatch" /> <span>No realised P&amp;L</span>
            </div>
          </>;
        })()}
      </div> : <div className="pnl-year-grid">
        {yearMonths.filter(({ rows }) => rows.length > 0).map(({ name, index, rows, total }) => {
          const max = Math.max(0, ...rows.map((row) => Math.abs(Number(row.gross_realized_pnl || 0))));
          const days = new Date(year, index + 1, 0).getDate();
          const offset = mondayOffset(new Date(year, index, 1));
          return <button type="button" className="pnl-year-month" key={name} onClick={() => { setMonth(index); setView('month'); setSelectedDate(null); }}>
            <div className="pnl-year-month-head"><strong>{name}</strong><b className={total > 0 ? 'positive' : total < 0 ? 'negative' : ''}>{money(total)}</b></div>
            <div className="pnl-mini-calendar">{Array.from({ length: offset }, (_, i) => <i key={'o' + i} />)}{Array.from({ length: days }, (_, i) => {
              const row = byDate.get(dateKey(year, index, i + 1));
              const value = Number(row?.gross_realized_pnl || 0);
              const level = max && value ? (Math.abs(value) / max >= .75 ? 4 : Math.abs(value) / max >= .5 ? 3 : Math.abs(value) / max >= .25 ? 2 : 1) : 0;
              return <i key={i} className={row ? (value > 0 ? 'profit' : value < 0 ? 'loss' : 'flat') + (level ? ' intensity-' + level : '') : ''} title={row ? dateKey(year, index, i + 1) + ' ' + money(value) : undefined} />;
            })}</div>
            <small>{rows.length} trading days</small>
          </button>;
        })}
      </div>}

      {selectedDate && <section className="pnl-selected-day">
        <div><span>Selected trading date</span><strong>{selectedDate}</strong></div>
        <div><span>Gross realised P&amp;L</span><strong className={Number(selected?.gross_realized_pnl || 0) > 0 ? 'positive' : Number(selected?.gross_realized_pnl || 0) < 0 ? 'negative' : ''}>{selected ? money(selected.gross_realized_pnl) : 'No captured data'}</strong></div>
        <div><span>Instruments with realised P&amp;L</span><strong>{selected?.realized_instruments ?? '—'}</strong></div>
        <div><span>PAPER realised P&amp;L</span><strong>{selected ? money(selected.paper_realized_pnl) : '—'}</strong></div>
        <div><span>LIVE realised P&amp;L</span><strong>{selected ? money(selected.live_realized_pnl) : '—'}</strong></div>
        <div><span>Closed trades</span><strong>{selected?.closed_trades ?? '—'}</strong></div>
        <button type="button" className="button secondary" onClick={() => setSelectedDate(null)}>Close</button>
      </section>}
      {selectedDate && <section className="pnl-selected-trades">
        <div className="pnl-selected-trades-heading">
          <strong>Closed trades · {selectedDate}</strong>
          <div className="pnl-trade-filters" role="group" aria-label="Filter closed trades by strategy">
            {[
              ['ALL', 'All'],
              ['AUTOTRENDER', 'AutoTrender'],
              ['SWING', 'Swing'],
              ['OTHER', 'Other'],
            ].map(([value, label]) => <button type="button" key={value} className={'pnl-trade-filter' + (tradeFilter === value ? ' active' : '')} aria-pressed={tradeFilter === value} onClick={() => setTradeFilter(value)}>{label}<span>{tradeFilterCounts[value]}</span></button>)}
          </div>
          <span>{tradesLoading ? 'Loading…' : `${visibleSelectedTrades.length} of ${selectedTrades.length} trades`}</span>
        </div>
        {tradesError && <div className="pnl-error" role="alert">{tradesError}</div>}
        {!tradesLoading && !tradesError && !selectedTrades.length && <div className="pnl-calendar-empty">No closed Trading Terminal trades found for this date.</div>}
        {!tradesLoading && !tradesError && selectedTrades.length > 0 && !visibleSelectedTrades.length && <div className="pnl-calendar-empty">No {tradeFilter === 'AUTOTRENDER' ? 'AutoTrender' : tradeFilter === 'SWING' ? 'Swing' : 'other'} trades on this date.</div>}
        {!tradesLoading && visibleSelectedTrades.length > 0 && <div className="pnl-trades-table-wrap"><table className="pnl-trades-table">
          <thead><tr><th>Mode</th><th>Instrument</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>Strategy / Source</th><th>Exit reason</th><th>Gross P&amp;L</th></tr></thead>
          <tbody>{visibleSelectedTrades.map((trade, index) => <tr key={trade.trade_id || index}>
            <td><span className="pnl-trade-mode">{trade.execution_mode}</span></td>
            <td><strong>{trade.instrument_symbol}</strong></td><td>{trade.direction}</td><td>{trade.quantity ?? '—'}</td>
            <td>{trade.entry_price ?? '—'}</td><td>{trade.exit_price ?? '—'}</td><td>{trade.strategy}</td><td>{trade.exit_reason}</td>
            <td className={Number(trade.gross_realized_pnl) > 0 ? 'positive' : Number(trade.gross_realized_pnl) < 0 ? 'negative' : ''}>{money(trade.gross_realized_pnl)}</td>
          </tr>)}</tbody>
        </table></div>}
      </section>}
      {!loading && missingPnlTrades > 0 && <div className="pnl-data-note">{missingPnlTrades} closed trade(s) do not have realised P&amp;L saved or calculable from Trading Terminal records and are excluded from totals. No broker or notification data is used to fill these gaps.</div>}
      {!loading && !daily.length && <div className="pnl-data-note">No closed PAPER or LIVE trades are recorded in the Trading Terminal for this year.</div>}
    </section>
    <p className="pnl-footnote">Source: Trading Terminal trade records (PAPER + LIVE) · Gross realised P&amp;L before brokerage, taxes and other charges. Values refresh automatically every 60 seconds.</p>
  </main>;
}

export default PnlCalendar;
