import test from 'node:test';
import assert from 'node:assert/strict';
import {
  calculateInitialTargetSL,
  evaluateNextProgression,
  hasCrossedStrike,
  keepStopLossMonotonic,
} from '../src/optionTargetSL.js';

const strikes = [
  { strike: 3400, callReversal: 'Break Out', putReversal: '3394.21', callOI: 1746, putOI: 1843 },
  { strike: 3450, callReversal: '3489.6', putReversal: '3439.8', callOI: 1289, putOI: 1193 },
  { strike: 3500, callReversal: '3538.85', putReversal: 'Break Down', callOI: 5236, putOI: 3490 },
  { strike: 3550, callReversal: '3584.05', putReversal: 'Break Down', callOI: 2038, putOI: 498 },
  { strike: 3600, callReversal: '3645.3', putReversal: 'Break Down', callOI: 4839, putOI: 625 },
];

test('M&M initial levels: spot above ATM means bullish progression checkpoint is next strike', () => {
  const result = calculateInitialTargetSL(strikes, 3462);
  assert.equal(result.atmStrike, 3450);
  assert.equal(result.bullish.targetStrike, 3500);
  assert.equal(result.bullish.target, 3538.85);
  assert.equal(result.bullish.stopLossStrike, 3400);
  assert.equal(result.bullish.stopLoss, 3394.21);
  assert.equal(result.bearish.targetStrike, 3450);
  assert.equal(result.bearish.target, 3439.8);
  assert.equal(result.bearish.stopLossStrike, 3500);
  assert.equal(result.bearish.stopLoss, 3538.85);
});

test('strict bullish crossing: touching the strike does not trigger progression', () => {
  assert.equal(hasCrossedStrike('BULLISH', 3499, 3500, 3500), false);
  assert.equal(hasCrossedStrike('BULLISH', 3500, 3500.01, 3500), true);
});

test('strict bearish crossing: touching the strike does not trigger progression', () => {
  assert.equal(hasCrossedStrike('BEARISH', 3501, 3500, 3500), false);
  assert.equal(hasCrossedStrike('BEARISH', 3500, 3499.99, 3500), true);
});

test('bullish progression evaluates exactly the next higher listed strike', () => {
  const result = evaluateNextProgression(strikes, 'BULLISH', 3500, 3538.85);
  assert.deepEqual(result, {
    advanced: true, reason: 'NEXT_LISTED_STRIKE', targetStrike: 3550, target: 3584.05,
  });
});

test('bearish progression evaluates exactly the next lower listed strike', () => {
  const result = evaluateNextProgression(strikes, 'BEARISH', 3450, 3439.8);
  assert.deepEqual(result, {
    advanced: true, reason: 'NEXT_LISTED_STRIKE', targetStrike: 3400, target: 3394.21,
  });
});

test('unavailable reversal retains existing target and does not skip the strike', () => {
  const withGap = strikes.map((row) => row.strike === 3400
    ? { ...row, putReversal: 'NA' }
    : row);
  const result = evaluateNextProgression(withGap, 'BEARISH', 3450, 3439.8);
  assert.deepEqual(result, {
    advanced: false, reason: 'REVERSAL_UNAVAILABLE', targetStrike: 3400, target: 3439.8,
  });
});

test('listed strikes are traversed in actual adjacent order, not assumed intervals', () => {
  const irregular = [
    { strike: 140, callReversal: 141, putReversal: 139 },
    { strike: 145, callReversal: 146, putReversal: 144 },
    { strike: 148, callReversal: 149, putReversal: 147 },
    { strike: 150, callReversal: 151, putReversal: 149 },
  ];
  assert.equal(evaluateNextProgression(irregular, 'BULLISH', 148).targetStrike, 150);
  assert.equal(evaluateNextProgression(irregular, 'BEARISH', 148).targetStrike, 145);
});

test('spot moving against the trade does not count as a crossing', () => {
  assert.equal(hasCrossedStrike('BULLISH', 3502, 3498, 3500), false);
  assert.equal(hasCrossedStrike('BEARISH', 3498, 3502, 3500), false);
});

test('duplicate updates do not retrigger a crossing', () => {
  assert.equal(hasCrossedStrike('BULLISH', 3501, 3502, 3500), false);
  assert.equal(hasCrossedStrike('BEARISH', 3499, 3498, 3500), false);
});

test('bullish stop-loss can only stay or move upward', () => {
  assert.equal(keepStopLossMonotonic('BULLISH', 3394.21, 3380), 3394.21);
  assert.equal(keepStopLossMonotonic('BULLISH', 3394.21, 3410), 3410);
});

test('bearish stop-loss can only stay or move downward', () => {
  assert.equal(keepStopLossMonotonic('BEARISH', 3538.85, 3550), 3538.85);
  assert.equal(keepStopLossMonotonic('BEARISH', 3538.85, 3520), 3520);
});

test('invalid proposed stop-loss retains current stop-loss', () => {
  assert.equal(keepStopLossMonotonic('BULLISH', 100, 'NA'), 100);
});

test('no strike beyond the chain returns no progression and retains target', () => {
  const result = evaluateNextProgression(strikes, 'BULLISH', 3600, 3645.3);
  assert.deepEqual(result, {
    advanced: false, reason: 'NO_NEXT_LISTED_STRIKE', targetStrike: null, target: 3645.3,
  });
});

test('invalid direction is rejected', () => {
  assert.throws(() => evaluateNextProgression(strikes, 'SIDEWAYS', 3500), /direction/);
});

test('empty option chain is rejected for initial calculation', () => {
  assert.throws(() => calculateInitialTargetSL([], 100), /No valid option-chain strikes/);
});
