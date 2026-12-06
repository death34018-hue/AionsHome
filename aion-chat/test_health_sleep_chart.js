'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const chart = require(path.join(__dirname, 'static', 'health-sleep-chart.js'));

function localTs(y, m, d, hh, mm) {
  return new Date(y, m - 1, d, hh, mm, 0, 0).getTime() / 1000;
}

function makeSleep(dateStr, startTuple, endTuple, totalMin, stages = {}, extras = {}) {
  const [y, m, d] = dateStr.split('-').map(Number);
  const startAt = localTs(...startTuple);
  const endAt = localTs(...endTuple);
  const deep = stages.deep ?? Math.round(totalMin * 0.35);
  const light = stages.light ?? Math.round(totalMin * 0.45);
  const rem = stages.rem ?? Math.max(0, totalMin - deep - light);
  return Object.assign({
    sleep_date: dateStr,
    main_start_at: startAt,
    main_end_at: endAt,
    total_min: totalMin,
    main_min: totalMin - (extras.nap_min || 0),
    deep_min: deep,
    light_min: light,
    rem_min: rem,
    wake_min: extras.wake_min || 0,
    wake_count: extras.wake_count || 0,
    nap_min: extras.nap_min || 0,
    sessions: extras.sessions || [
      { kind: 'main', startAt, endAt, totalMin: totalMin - (extras.nap_min || 0), deepMin: deep, lightMin: light, remMin: rem },
    ],
    source: 'mi_band_7',
    note: extras.note || '',
  }, extras);
}

test('toSleepClockMin and fmtClockMin handle pre-midnight and post-midnight timestamps cleanly', () => {
  const pre = localTs(2026, 12, 5, 23, 30);
  const post = localTs(2026, 12, 6, 1, 15);
  const wake = localTs(2026, 12, 6, 8, 45);
  assert.equal(chart.toSleepClockMin(pre, '2026-12-06'), -30);
  assert.equal(chart.toSleepClockMin(post, '2026-12-06'), 75);
  assert.equal(chart.toSleepClockMin(wake, '2026-12-06'), 525);
  assert.equal(chart.fmtClockMin(-30), '23:30');
  assert.equal(chart.fmtClockMin(75), '01:15');
  // Average of 23:30 (-30) and 00:30 (+30) is 00:00 (0), not 12:00!
  assert.equal(chart.fmtClockMin((-30 + 30) / 2), '00:00');
});

test('computeView supports duration and schedule modes, range filtering, 7.5h hits, and period bands', () => {
  const sleeps = [
    makeSleep('2026-10-20', [2026, 10, 20, 0, 30], [2026, 10, 20, 8, 30], 480),
    makeSleep('2026-12-04', [2026, 12, 3, 23, 45], [2026, 12, 4, 7, 30], 465),
    makeSleep('2026-12-05', [2026, 12, 5, 1, 30], [2026, 12, 5, 7, 30], 360),
    makeSleep('2026-12-06', [2026, 12, 6, 1, 0], [2026, 12, 6, 9, 0], 480, {}, { nap_min: 30 }),
  ];
  const periods = [{ start_date: '2026-12-03', end_date: '2026-12-05' }];

  const durView = chart.computeView(sleeps, periods, '30', 'duration', '2026-12-06');
  assert.equal(durView.visible.length, 3);
  assert.equal(durView.stats.hitCount, 2); // 465 and 480 >= 450
  assert.equal(durView.stats.avgMin, 435);
  assert.equal(durView.stats.hasNaps, true);
  assert.equal(durView.y.targetMin, 450);
  assert.equal(durView.bands.length, 1);

  const schView = chart.computeView(sleeps, periods, '30', 'schedule', '2026-12-06');
  assert.equal(schView.mode, 'schedule');
  assert.ok(schView.y.min <= -30);
  assert.ok(schView.y.max >= 540);
  assert.equal(schView.stats.avgBedtimeMin, 45); // (-15 + 90 + 60) / 3 = +45 => 00:45
});

test('computeInsights evaluates rolling 7d delta, weekly grouping, and sleep status', () => {
  const prevWeek = [
    makeSleep('2026-11-24', [2026, 11, 24, 0, 20], [2026, 11, 24, 7, 20], 420),
    makeSleep('2026-11-26', [2026, 11, 26, 0, 30], [2026, 11, 26, 7, 30], 420),
    makeSleep('2026-11-28', [2026, 11, 28, 0, 40], [2026, 11, 28, 7, 40], 420),
  ];
  const goodCurWeek = [
    makeSleep('2026-12-01', [2026, 12, 1, 0, 10], [2026, 12, 1, 8, 10], 480),
    makeSleep('2026-12-03', [2026, 12, 3, 0, 20], [2026, 12, 3, 8, 0], 460),
    makeSleep('2026-12-06', [2026, 12, 6, 0, 15], [2026, 12, 6, 8, 15], 480),
  ];
  const goodIns = chart.computeInsights([...prevWeek, ...goodCurWeek], [], '2026-12-06');
  assert.equal(goodIns.status, 'good');
  assert.equal(goodIns.rolling7.curAvgMin, 473);
  assert.equal(goodIns.rolling7.prevAvgMin, 420);
  assert.equal(goodIns.rolling7.deltaMin, 53);
  assert.equal(goodIns.rolling7.reliable, true);
  assert.equal(goodIns.weekly.length, 2);
  assert.equal(goodIns.weekly[0].isCurrentWeek, true);
  assert.equal(goodIns.weekly[1].isLastWeek, true);

  const lateSleeps = [
    makeSleep('2026-12-04', [2026, 12, 4, 2, 10], [2026, 12, 4, 9, 50], 460),
    makeSleep('2026-12-05', [2026, 12, 5, 2, 20], [2026, 12, 5, 10, 0], 460),
    makeSleep('2026-12-06', [2026, 12, 6, 2, 0], [2026, 12, 6, 9, 40], 460),
  ];
  assert.equal(chart.computeInsights(lateSleeps, [], '2026-12-06').status, 'late');

  const shortSleeps = [
    makeSleep('2026-12-05', [2026, 12, 5, 1, 0], [2026, 12, 5, 6, 30], 330),
    makeSleep('2026-12-06', [2026, 12, 6, 1, 0], [2026, 12, 6, 6, 30], 330),
  ];
  assert.equal(chart.computeInsights(shortSleeps, [], '2026-12-06').status, 'short');
});
