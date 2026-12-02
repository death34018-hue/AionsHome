'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const chart = require(path.join(__dirname, 'static', 'health-weight-chart.js'));

const weights = [
  { date: '2026-05-25', weight_kg: 64.0, note: '' },
  { date: '2026-10-20', weight_kg: 66.7, note: '' },
  { date: '2026-11-04', weight_kg: 66.7, note: '' },
  { date: '2026-11-07', weight_kg: 66.5, note: '水肿' },
  { date: '2026-11-10', weight_kg: 66.4, note: '' },
];

test('niceTicks uses steps whose labels round exactly to one decimal', () => {
  for (const [lo, hi] of [[65.7, 67.1], [63.2, 67.3], [66.1, 66.4], [40, 95]]) {
    const y = chart.niceTicks(lo, hi, 5);
    assert.ok(y.min <= lo && y.max >= hi, `${lo}-${hi} -> ${y.min}-${y.max}`);
    assert.ok(y.ticks.length >= 2 && y.ticks.length <= 6, `${lo}-${hi} ticks ${y.ticks}`);
    for (const t of y.ticks) assert.equal(Number(t.toFixed(1)), t);
  }
});

test('30-day view keeps only records inside the window and summarizes them', () => {
  const view = chart.computeView(weights, [], '30', '2026-11-10');
  assert.equal(view.end - view.start, 29);
  assert.deepEqual(view.visible.map(p => p.date), ['2026-10-20', '2026-11-04', '2026-11-07', '2026-11-10']);
  assert.equal(view.stats.min, 66.4);
  assert.equal(view.stats.max, 66.7);
  assert.equal(view.stats.change, -0.3);
  assert.equal(view.totalCount, 5);
});

test('all-time view starts at the first record', () => {
  const view = chart.computeView(weights, [], 'all', '2026-11-10');
  assert.equal(chart.dayToStr(view.start), '2026-05-25');
  assert.equal(view.visible.length, 5);
  assert.equal(view.stats.change, 2.4);
});

test('period bands are clipped to the visible window', () => {
  const periods = [
    { start_date: '2026-10-08', end_date: '2026-10-14' },
    { start_date: '2026-11-09', end_date: '' },
    { start_date: '2026-09-01', end_date: '2026-09-05' },
  ];
  const view = chart.computeView(weights, periods, '30', '2026-11-10');
  assert.deepEqual(view.bands.map(b => [chart.dayToStr(b.start), chart.dayToStr(b.end)]), [
    ['2026-10-12', '2026-10-14'],
    ['2026-11-09', '2026-11-09'],
  ]);
});

test('empty window reports no stats', () => {
  const view = chart.computeView(weights, [], '7', '2026-12-31');
  assert.equal(view.visible.length, 0);
  assert.equal(view.stats, null);
  assert.equal(view.totalCount, 5);
});

test('two-decimal stats change and EMA trend smooth single-day bounce and reset across long gaps', () => {
  const series = [
    { date: '2026-10-01', weight_kg: 66.00 },
    { date: '2026-11-15', weight_kg: 66.20 },
    { date: '2026-11-16', weight_kg: 66.00 },
    { date: '2026-11-17', weight_kg: 65.80 },
    { date: '2026-11-18', weight_kg: 65.95 },
  ];
  const view = chart.computeView(series, [], '30', '2026-11-18');
  assert.equal(view.stats.change, -0.25);
  // After >30-day gap from Oct 01 to Nov 15, trend resets to 66.20 instead of blending Oct 01
  assert.equal(view.visible[0].trend, 66.2);
  // Despite Nov 18 ticking up from 65.80 to 65.95, EMA trend stays smooth and <= previous trend
  const prevTrend = view.visible[2].trend;
  const lastTrend = view.visible[3].trend;
  assert.ok(lastTrend <= prevTrend, `expected trend ${lastTrend} <= ${prevTrend}`);
  assert.ok(view.insights.trendDelta <= 0);
});

test('computeInsights calculates rolling 7-day average comparison and reliability flag', () => {
  const series = [
    // prev 7 days: Nov 18..24 (mean = 66.10)
    { date: '2026-11-18', weight_kg: 66.20 },
    { date: '2026-11-20', weight_kg: 66.10 },
    { date: '2026-11-22', weight_kg: 66.00 },
    // cur 7 days: Nov 25..Dec 01 (mean = 65.50)
    { date: '2026-11-25', weight_kg: 65.80 },
    { date: '2026-11-28', weight_kg: 65.40 },
    { date: '2026-12-01', weight_kg: 65.30 },
  ];
  const insights = chart.computeInsights(series, [], '2026-12-01');
  assert.equal(insights.rolling7.curAvg, 65.5);
  assert.equal(insights.rolling7.prevAvg, 66.1);
  assert.equal(insights.rolling7.delta, -0.6);
  assert.equal(insights.rolling7.reliable, true);

  const sparse = chart.computeInsights(series.slice(1), [], '2026-12-01');
  assert.equal(sparse.rolling7.prevCount, 2);
  assert.equal(sparse.rolling7.reliable, false);
});

test('computeInsights groups natural Mon-Sun weeks in reverse order and nulls delta across multi-week gaps', () => {
  const series = [
    // Week of 2026-10-19 (Mon) - gap > 14 days to Nov 09
    { date: '2026-10-20', weight_kg: 66.80 },
    // Week of 2026-11-09 (Mon) -> 2 samples (lowSample)
    { date: '2026-11-10', weight_kg: 66.40 },
    { date: '2026-11-12', weight_kg: 66.20 },
    // Week of 2026-11-16 (Mon) -> 3 samples
    { date: '2026-11-16', weight_kg: 66.10 },
    { date: '2026-11-18', weight_kg: 66.00 },
    { date: '2026-11-20', weight_kg: 65.90 },
  ];
  const insights = chart.computeInsights(series, [], '2026-11-20');
  assert.equal(insights.weekly.length, 3);
  // Newest first
  assert.equal(insights.weekly[0].startStr, '2026-11-16');
  assert.equal(insights.weekly[0].isCurrentWeek, true);
  assert.equal(insights.weekly[0].lowSample, false);
  assert.equal(insights.weekly[0].avg, 66.0);
  assert.equal(insights.weekly[0].delta, -0.3);

  assert.equal(insights.weekly[1].startStr, '2026-11-09');
  assert.equal(insights.weekly[1].isLastWeek, true);
  assert.equal(insights.weekly[1].lowSample, true);
  assert.equal(insights.weekly[1].delta, null); // >14 day gap from 2026-10-19
});

test('computePace uses 14-day regression, falls back to 28-day when sparse, and computes implied deficit', () => {
  // Exact -0.10 kg/day = -0.70 kg/week => impliedDeficitKcal = +770 kcal
  const steady14 = [
    { date: '2026-11-18', weight_kg: 66.40 },
    { date: '2026-11-21', weight_kg: 66.10 },
    { date: '2026-11-25', weight_kg: 65.70 },
    { date: '2026-12-01', weight_kg: 65.10 },
  ];
  const ins14 = chart.computeInsights(steady14, [], '2026-12-01');
  assert.equal(ins14.pace.windowDays, 14);
  assert.equal(ins14.pace.kgPerWeek, -0.7);
  assert.equal(ins14.pace.impliedDeficitKcal, 770);
  assert.equal(ins14.pace.status, 'fast');

  // Sparse in last 14 days (only 2 pts), but 5 pts in 28 days (-0.05 kg/day = -0.35 kg/week)
  const sparse14 = [
    { date: '2026-11-04', weight_kg: 66.85 },
    { date: '2026-11-09', weight_kg: 66.60 },
    { date: '2026-11-14', weight_kg: 66.35 },
    { date: '2026-11-22', weight_kg: 65.95 },
    { date: '2026-12-01', weight_kg: 65.50 },
  ];
  const ins28 = chart.computeInsights(sparse14, [], '2026-12-01');
  assert.equal(ins28.pace.windowDays, 28);
  assert.equal(ins28.pace.kgPerWeek, -0.35);
  assert.equal(ins28.pace.status, 'steady');
});

test('periodStatus detects ongoing and premenstrual phases while deduplicating close entries', () => {
  const periods = [
    { start_date: '2026-09-08', end_date: '2026-09-12' },
    { start_date: '2026-09-08', end_date: '' },
    { start_date: '2026-10-10', end_date: '' },
    { start_date: '2026-11-09', end_date: '' },
  ];
  const ongoing = chart.computeInsights(weights, periods, '2026-09-10');
  assert.deepEqual(ongoing.periodStatus, { kind: 'ongoing', cycleDay: 3, cycleLength: null });

  // Intervals: 10/10-09/08 = 32d, 11/09-10/10 = 30d -> median 31d
  // On 2026-12-06, cycleDay = 28 (>= 31 - 6 = 25) -> premenstrual
  const premenstrual = chart.computeInsights(weights, periods, '2026-12-06');
  assert.deepEqual(premenstrual.periodStatus, { kind: 'premenstrual', cycleDay: 28, cycleLength: 31 });

  // On 2026-11-20, cycleDay = 12 -> null
  const mid = chart.computeInsights(weights, periods, '2026-11-20');
  assert.equal(mid.periodStatus, null);
});
