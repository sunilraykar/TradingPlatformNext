/**
 * Pure option-chain target/stop calculation helpers.
 *
 * This module deliberately does not manage live positions or persist trade state.
 * Reversal prices are execution levels; strikes are progression checkpoints.
 */

export function toFiniteNumber(value) {
  if (value === null || value === undefined || value === '') return null;
  if (typeof value === 'string') {
    const text = value.replace(/,/g, '').replace(/%/g, '').trim();
    if (!text || !/^-?\d+(\.\d+)?$/.test(text)) return null;
    const parsed = Number(text);
    return Number.isFinite(parsed) ? parsed : null;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function normalizedRows(rows) {
  if (!Array.isArray(rows)) throw new TypeError('rows must be an array');
  return rows
    .map((row) => ({
      ...row,
      strike: toFiniteNumber(row?.strike),
      callReversal: toFiniteNumber(row?.callReversal),
      putReversal: toFiniteNumber(row?.putReversal),
      callOI: toFiniteNumber(row?.callOI),
      putOI: toFiniteNumber(row?.putOI),
    }))
    .filter((row) => row.strike !== null)
    .sort((a, b) => a.strike - b.strike)
    .filter((row, index, all) => index === 0 || row.strike !== all[index - 1].strike);
}

function nearestStrikeIndex(rows, spot) {
  let best = 0;
  for (let index = 1; index < rows.length; index += 1) {
    if (Math.abs(rows[index].strike - spot) < Math.abs(rows[best].strike - spot)) best = index;
  }
  return best;
}

function adjacentRow(rows, strike, direction) {
  const index = rows.findIndex((row) => row.strike === toFiniteNumber(strike));
  if (index < 0) return null;
  return rows[index + (direction === 'BULLISH' ? 1 : -1)] || null;
}

export function calculateInitialTargetSL(inputRows, spotValue) {
  const rows = normalizedRows(inputRows);
  const spot = toFiniteNumber(spotValue);
  if (spot === null) throw new TypeError('spot must be a finite number');
  if (!rows.length) throw new Error('No valid option-chain strikes');

  const atmIndex = nearestStrikeIndex(rows, spot);
  const atm = rows[atmIndex];
  const lower = rows[atmIndex - 1] || null;
  const higher = rows[atmIndex + 1] || null;

  // If spot is already strictly beyond ATM in the trade direction, that
  // ATM checkpoint is considered crossed and the next listed strike is due.
  const bullishTargetRow = spot > atm.strike ? higher || atm : atm;
  const bearishTargetRow = spot < atm.strike ? lower || atm : atm;

  return {
    spot,
    atmStrike: atm.strike,
    bullish: {
      targetStrike: bullishTargetRow.strike,
      target: bullishTargetRow.callReversal,
      stopLossStrike: lower?.strike ?? null,
      stopLoss: lower?.putReversal ?? null,
    },
    bearish: {
      targetStrike: bearishTargetRow.strike,
      target: bearishTargetRow.putReversal,
      stopLossStrike: higher?.strike ?? null,
      stopLoss: higher?.callReversal ?? null,
    },
  };
}

/**
 * A crossing is strict: merely touching a strike is not enough.
 * Use the last processed spot as previousSpot to avoid duplicate triggers.
 */
export function hasCrossedStrike(directionValue, previousSpotValue, currentSpotValue, strikeValue) {
  const direction = String(directionValue || '').toUpperCase();
  const previousSpot = toFiniteNumber(previousSpotValue);
  const currentSpot = toFiniteNumber(currentSpotValue);
  const strike = toFiniteNumber(strikeValue);
  if (!['BULLISH', 'BEARISH'].includes(direction) ||
      previousSpot === null || currentSpot === null || strike === null) return false;

  return direction === 'BULLISH'
    ? previousSpot <= strike && currentSpot > strike
    : previousSpot >= strike && currentSpot < strike;
}

/**
 * After the spot crosses the current checkpoint, inspect exactly one adjacent
 * listed strike in the trade direction. An invalid reversal never skips ahead.
 */
export function evaluateNextProgression(inputRows, directionValue, crossedStrikeValue, existingTargetValue = null) {
  const direction = String(directionValue || '').toUpperCase();
  if (!['BULLISH', 'BEARISH'].includes(direction)) throw new TypeError('direction must be BULLISH or BEARISH');

  const rows = normalizedRows(inputRows);
  const crossedStrike = toFiniteNumber(crossedStrikeValue);
  if (crossedStrike === null) throw new TypeError('crossedStrike must be a finite number');

  const next = adjacentRow(rows, crossedStrike, direction);
  if (!next) {
    return {
      advanced: false,
      reason: 'NO_NEXT_LISTED_STRIKE',
      targetStrike: null,
      target: toFiniteNumber(existingTargetValue),
    };
  }

  const reversal = direction === 'BULLISH' ? next.callReversal : next.putReversal;
  if (reversal === null) {
    return {
      advanced: false,
      reason: 'REVERSAL_UNAVAILABLE',
      targetStrike: next.strike,
      target: toFiniteNumber(existingTargetValue),
    };
  }

  return {
    advanced: true,
    reason: 'NEXT_LISTED_STRIKE',
    targetStrike: next.strike,
    target: reversal,
  };
}

/**
 * Monotonic trailing guard. This only enforces direction; it does not decide
 * when a new stop-loss should be calculated.
 */
export function keepStopLossMonotonic(directionValue, currentStopValue, proposedStopValue) {
  const direction = String(directionValue || '').toUpperCase();
  if (!['BULLISH', 'BEARISH'].includes(direction)) throw new TypeError('direction must be BULLISH or BEARISH');
  const currentStop = toFiniteNumber(currentStopValue);
  const proposedStop = toFiniteNumber(proposedStopValue);
  if (proposedStop === null) return currentStop;
  if (currentStop === null) return proposedStop;
  return direction === 'BULLISH'
    ? Math.max(currentStop, proposedStop)
    : Math.min(currentStop, proposedStop);
}
