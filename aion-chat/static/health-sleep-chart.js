(function (global) {
  'use strict';

  const DAY_MS = 86400000;
  const TARGET_MIN = 450;
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];
  let instanceSeq = 0;

  function pad(n) { return String(n).padStart(2, '0'); }

  function parseDay(ds) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(ds || ''));
    if (!m) return null;
    return Math.round(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])) / DAY_MS);
  }

  function dayToStr(day) {
    const d = new Date(day * DAY_MS);
    return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
  }

  function dayLabel(day, withYear) {
    const d = new Date(day * DAY_MS);
    return withYear
      ? `${String(d.getUTCFullYear()).slice(2)}/${pad(d.getUTCMonth() + 1)}`
      : `${pad(d.getUTCMonth() + 1)}/${pad(d.getUTCDate())}`;
  }

  function weekday(day) { return WEEKDAYS[new Date(day * DAY_MS).getUTCDay()]; }

  function weekMonday(day) {
    return day - ((new Date(day * DAY_MS).getUTCDay() + 6) % 7);
  }

  function localMidnightSec(sleepDate) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(sleepDate || ''));
    if (!m) return null;
    return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 0, 0, 0, 0).getTime() / 1000;
  }

  function toSleepClockMin(ts, sleepDate) {
    const num = Number(ts);
    if (!Number.isFinite(num) || num <= 0) return null;
    const midnight = localMidnightSec(sleepDate);
    if (midnight === null) return null;
    return Math.round((num - midnight) / 60);
  }

  function fmtClockMin(min) {
    if (!Number.isFinite(min)) return '--';
    const wrapped = ((Math.round(min) % 1440) + 1440) % 1440;
    return `${pad(Math.floor(wrapped / 60))}:${pad(wrapped % 60)}`;
  }

  function fmtDuration(min) {
    if (!Number.isFinite(min) || min < 0) return '--';
    const rounded = Math.round(min);
    const h = Math.floor(rounded / 60);
    const m = rounded % 60;
    return h ? `${h}h${m ? m + 'm' : ''}` : `${m}m`;
  }

  function mean(arr) {
    if (!arr.length) return null;
    return arr.reduce((s, v) => s + v, 0) / arr.length;
  }

  function stdDev(arr) {
    if (arr.length < 2) return null;
    const m = mean(arr);
    const v = arr.reduce((s, x) => s + Math.pow(x - m, 2), 0) / arr.length;
    return Math.sqrt(v);
  }

  function allocateScaledStages(deep, light, rem, targetTotal) {
    const sum = deep + light + rem;
    if (targetTotal <= 0 || sum <= 0) return { deep: 0, light: 0, rem: 0 };
    if (sum === targetTotal) return { deep, light, rem };
    const ratio = targetTotal / sum;
    const d = Math.round(deep * ratio);
    const l = Math.round(light * ratio);
    const r = Math.max(0, targetTotal - d - l);
    return { deep: d, light: l, rem: r };
  }

  function normalizePoints(sleeps) {
    return (sleeps || [])
      .map(raw => {
        const sleepDate = raw.sleep_date || raw.date || '';
        const day = parseDay(sleepDate);
        const totalMin = Math.max(0, Number(raw.total_min || 0));
        if (day === null || totalMin <= 0) return null;
        const rawNap = Math.max(0, Number(raw.nap_min || 0));
        const napMin = Math.min(rawNap, totalMin);
        const mainMin = Math.max(0, totalMin - napMin);
        const deepMin = Math.max(0, Number(raw.deep_min || 0));
        const lightMin = Math.max(0, Number(raw.light_min || 0));
        const remMin = Math.max(0, Number(raw.rem_min || 0));
        const wakeMin = Math.max(0, Number(raw.wake_min || 0));
        const wakeCount = Math.max(0, Number(raw.wake_count || 0));

        let rawSessions = [];
        if (Array.isArray(raw.sessions)) rawSessions = raw.sessions;
        else if (typeof raw.sessions_json === 'string' && raw.sessions_json) {
          try {
            const parsed = JSON.parse(raw.sessions_json);
            if (Array.isArray(parsed)) rawSessions = parsed;
          } catch (e) {}
        }

        const sessions = rawSessions
          .map(s => {
            const startAt = Number(s.startAt);
            const endAt = Number(s.endAt);
            const startClockMin = toSleepClockMin(startAt, sleepDate);
            const endClockMin = toSleepClockMin(endAt, sleepDate);
            return Object.assign({}, s, {
              kind: s.kind === 'nap' ? 'nap' : 'main',
              startAt: Number.isFinite(startAt) ? startAt : null,
              endAt: Number.isFinite(endAt) ? endAt : null,
              totalMin: Math.max(0, Number(s.totalMin || 0)),
              deepMin: Math.max(0, Number(s.deepMin || 0)),
              lightMin: Math.max(0, Number(s.lightMin || 0)),
              remMin: Math.max(0, Number(s.remMin || 0)),
              startClockMin,
              endClockMin,
            });
          })
          .filter(s => s.totalMin > 0);

        const stageSum = deepMin + lightMin + remMin;
        const hasStages = stageSum > 0;
        let mainDeepMin = 0;
        let mainLightMin = 0;
        let mainRemMin = 0;
        if (hasStages && mainMin > 0) {
          const mainSegs = sessions.filter(s => s.kind === 'main');
          const segDeep = mainSegs.reduce((a, s) => a + s.deepMin, 0);
          const segLight = mainSegs.reduce((a, s) => a + s.lightMin, 0);
          const segRem = mainSegs.reduce((a, s) => a + s.remMin, 0);
          if (segDeep + segLight + segRem === mainMin) {
            mainDeepMin = segDeep;
            mainLightMin = segLight;
            mainRemMin = segRem;
          } else {
            const scaled = allocateScaledStages(deepMin, lightMin, remMin, mainMin);
            mainDeepMin = scaled.deep;
            mainLightMin = scaled.light;
            mainRemMin = scaled.rem;
          }
        }

        const startAt = raw.main_start_at != null ? Number(raw.main_start_at) : null;
        const endAt = raw.main_end_at != null ? Number(raw.main_end_at) : null;
        const startClockMin = startAt !== null ? toSleepClockMin(startAt, sleepDate) : null;
        const endClockMin = endAt !== null ? toSleepClockMin(endAt, sleepDate) : null;

        return {
          day,
          date: sleepDate,
          totalMin,
          mainMin,
          napMin,
          deepMin,
          lightMin,
          remMin,
          mainDeepMin,
          mainLightMin,
          mainRemMin,
          hasStages,
          wakeMin,
          wakeCount,
          startAt: Number.isFinite(startAt) ? startAt : null,
          endAt: Number.isFinite(endAt) ? endAt : null,
          startClockMin,
          endClockMin,
          sessions,
          source: raw.source || 'mi_band_7',
          note: raw.note || '',
        };
      })
      .filter(Boolean)
      .sort((a, b) => a.day - b.day);
  }

  function attachTrend(points) {
    const alpha = 0.2;
    let ema = null;
    let prevDay = null;
    return points.map(p => {
      if (p.totalMin < 60) {
        return Object.assign({}, p, { trend: ema !== null ? Math.round(ema) : null });
      }
      if (ema === null || prevDay === null || p.day - prevDay > 30) {
        ema = p.totalMin;
      } else {
        const dt = Math.min(Math.max(p.day - prevDay, 1), 14);
        const effAlpha = 1 - Math.pow(1 - alpha, dt);
        ema = ema + effAlpha * (p.totalMin - ema);
      }
      prevDay = p.day;
      return Object.assign({}, p, { trend: Math.round(ema) });
    });
  }

  function computePeriodStatus(periods, todayDay) {
    const parsed = (periods || [])
      .map(p => {
        const start = parseDay(p.start_date);
        const end = p.end_date ? parseDay(p.end_date) : start;
        if (start === null || end === null || end < start) return null;
        return { start, end };
      })
      .filter(Boolean)
      .sort((a, b) => b.start - a.start);
    if (!parsed.length) return null;

    const active = parsed.find(p => todayDay >= p.start && todayDay <= p.end);
    if (active) {
      return { kind: 'ongoing', cycleDay: todayDay - active.start + 1, cycleLength: null };
    }

    const dedupedStarts = [];
    parsed.forEach(p => {
      if (!dedupedStarts.length || dedupedStarts[dedupedStarts.length - 1] - p.start > 14) {
        dedupedStarts.push(p.start);
      }
    });

    const intervals = [];
    for (let i = 0; i < dedupedStarts.length - 1; i++) {
      const gap = dedupedStarts[i] - dedupedStarts[i + 1];
      if (gap >= 21 && gap <= 45) intervals.push(gap);
    }

    let cycleLength = 30;
    if (intervals.length >= 2) {
      const sorted = intervals.slice().sort((a, b) => a - b);
      const mid = Math.floor(sorted.length / 2);
      cycleLength = sorted.length % 2
        ? sorted[mid]
        : Math.round((sorted[mid - 1] + sorted[mid]) / 2);
    }

    const cycleDay = todayDay - dedupedStarts[0] + 1;
    if (cycleDay >= cycleLength - 6 && cycleDay <= cycleLength + 3) {
      return { kind: 'premenstrual', cycleDay, cycleLength };
    }
    return null;
  }

  function computeInsights(sleeps, periods, todayStr, precomputedPoints) {
    const points = precomputedPoints || attachTrend(normalizePoints(sleeps));
    let todayDay = parseDay(todayStr);
    if (todayDay === null) todayDay = Math.floor(Date.now() / DAY_MS);
    const periodStatus = computePeriodStatus(periods, todayDay);

    if (!points.length) {
      return {
        latest: null,
        prev: null,
        rolling7: null,
        status: 'collecting',
        weekly: [],
        periodStatus,
      };
    }

    const latest = points[points.length - 1];
    const prev = points.length > 1 ? points[points.length - 2] : null;
    const curStart = latest.day - 6;
    const prevStart = latest.day - 13;
    const prevEnd = latest.day - 7;

    const curPoints = points.filter(p => p.day >= curStart && p.day <= latest.day);
    const prevPoints = points.filter(p => p.day >= prevStart && p.day <= prevEnd);
    const curAvgMin = curPoints.length ? Math.round(mean(curPoints.map(p => p.totalMin))) : null;
    const prevAvgMin = prevPoints.length ? Math.round(mean(prevPoints.map(p => p.totalMin))) : null;
    const deltaMin = curAvgMin !== null && prevAvgMin !== null ? curAvgMin - prevAvgMin : null;

    const bedTimes = curPoints.map(p => p.startClockMin).filter(v => v !== null);
    const wakeTimes = curPoints.map(p => p.endClockMin).filter(v => v !== null);
    const avgBedtimeMin = bedTimes.length ? Math.round(mean(bedTimes)) : null;
    const avgWaketimeMin = wakeTimes.length ? Math.round(mean(wakeTimes)) : null;
    const bedtimeStdMin = bedTimes.length >= 2 ? Math.round(stdDev(bedTimes)) : null;
    const lateBedCount = bedTimes.filter(v => v >= 90).length;
    const targetHitCount = curPoints.filter(p => p.totalMin >= TARGET_MIN).length;

    const stagedCur = curPoints.filter(p => p.hasStages && p.totalMin > 0);
    const avgDeepPct = stagedCur.length
      ? Math.round(mean(stagedCur.map(p => (p.deepMin / p.totalMin) * 100)))
      : null;

    const rolling7 = {
      curAvgMin,
      prevAvgMin,
      deltaMin,
      curCount: curPoints.length,
      prevCount: prevPoints.length,
      reliable: curPoints.length >= 3 && prevPoints.length >= 3,
      targetMin: TARGET_MIN,
      targetHitCount,
      avgDeepPct,
      avgBedtimeMin,
      avgWaketimeMin,
      bedtimeStdMin,
      lateBedCount,
    };

    let status = 'steady';
    if (curPoints.length < 2) {
      status = 'collecting';
    } else if (curAvgMin < 420) {
      status = 'short';
    } else if ((avgBedtimeMin !== null && avgBedtimeMin >= 75) || lateBedCount >= 3) {
      status = 'late';
    } else if (bedtimeStdMin !== null && bedtimeStdMin > 60) {
      status = 'irregular';
    } else if (curAvgMin >= TARGET_MIN) {
      status = 'good';
    }

    const weekMap = new Map();
    points.forEach(p => {
      const ws = weekMonday(p.day);
      if (!weekMap.has(ws)) weekMap.set(ws, []);
      weekMap.get(ws).push(p);
    });
    const curWeekStart = weekMonday(todayDay);
    const sortedWeeks = Array.from(weekMap.keys()).sort((a, b) => a - b);
    const weeklyAsc = [];
    for (let i = 0; i < sortedWeeks.length; i++) {
      const ws = sortedWeeks[i];
      const we = ws + 6;
      const pts = weekMap.get(ws);
      const avgMin = Math.round(mean(pts.map(p => p.totalMin)));
      const wBeds = pts.map(p => p.startClockMin).filter(v => v !== null);
      const wWakes = pts.map(p => p.endClockMin).filter(v => v !== null);
      const prevWeek = i > 0 ? weeklyAsc[i - 1] : null;
      const wDelta = prevWeek && ws - prevWeek.weekStart <= 14 ? avgMin - prevWeek.avgMin : null;
      weeklyAsc.push({
        weekStart: ws,
        weekEnd: we,
        startStr: dayToStr(ws),
        endStr: dayToStr(we),
        label: `${dayLabel(ws, false)}–${dayLabel(we, false)}`,
        count: pts.length,
        avgMin,
        hitCount: pts.filter(p => p.totalMin >= TARGET_MIN).length,
        avgBedtimeMin: wBeds.length ? Math.round(mean(wBeds)) : null,
        avgWaketimeMin: wWakes.length ? Math.round(mean(wWakes)) : null,
        deltaMin: wDelta,
        lowSample: pts.length < 3,
        isCurrentWeek: ws === curWeekStart,
        isLastWeek: ws === curWeekStart - 7,
      });
    }
    const weekly = weeklyAsc.slice(-6).reverse();

    return {
      latest,
      prev,
      rolling7,
      status,
      weekly,
      periodStatus,
    };
  }

  function nocturnalSegments(point) {
    const segs = (point.sessions || []).filter(
      s => (s.kind === 'main' || (s.endClockMin !== null && s.endClockMin <= 780))
        && s.startClockMin !== null && s.endClockMin !== null && s.endClockMin > s.startClockMin
    );
    if (segs.length) return segs;
    if (point.startClockMin !== null && point.endClockMin !== null && point.endClockMin > point.startClockMin) {
      return [{
        kind: 'main',
        startClockMin: point.startClockMin,
        endClockMin: point.endClockMin,
        totalMin: point.mainMin || point.totalMin,
      }];
    }
    return [];
  }

  function computeView(sleeps, periods, range, mode, todayStr) {
    const viewMode = mode === 'schedule' ? 'schedule' : 'duration';
    const points = attachTrend(normalizePoints(sleeps));
    let end = parseDay(todayStr);
    if (end === null) end = Math.floor(Date.now() / DAY_MS);
    if (points.length && points[points.length - 1].day > end) end = points[points.length - 1].day;
    let start;
    if (range === 'all') start = points.length ? Math.min(points[0].day, end - 6) : end - 29;
    else start = end - (Math.max(1, Number(range) || 30) - 1);

    const visible = points.filter(p => p.day >= start && p.day <= end);
    const bands = (periods || []).map(p => {
      const s = parseDay(p.start_date);
      const e = parseDay(p.end_date || p.start_date);
      if (s === null || e === null || e < start || s > end) return null;
      return { start: Math.max(s, start), end: Math.min(e, end) };
    }).filter(Boolean);

    let stats = null;
    let y = null;
    if (visible.length) {
      const totals = visible.map(p => p.totalMin);
      const bedTimes = visible.map(p => p.startClockMin).filter(v => v !== null);
      const wakeTimes = visible.map(p => p.endClockMin).filter(v => v !== null);
      const staged = visible.filter(p => p.hasStages && p.totalMin > 0);
      stats = {
        count: visible.length,
        avgMin: Math.round(mean(totals)),
        minMin: Math.min(...totals),
        maxMin: Math.max(...totals),
        hitCount: visible.filter(p => p.totalMin >= TARGET_MIN).length,
        avgDeepPct: staged.length ? Math.round(mean(staged.map(p => (p.deepMin / p.totalMin) * 100))) : null,
        avgBedtimeMin: bedTimes.length ? Math.round(mean(bedTimes)) : null,
        avgWaketimeMin: wakeTimes.length ? Math.round(mean(wakeTimes)) : null,
        hasNaps: visible.some(p => p.napMin > 0),
        hasStages: staged.length > 0,
      };

      if (viewMode === 'duration') {
        const maxVal = Math.max(540, Math.ceil((stats.maxMin + 45) / 60) * 60);
        const step = maxVal > 660 ? 180 : 120;
        const top = Math.ceil(maxVal / step) * step;
        const ticks = [];
        for (let v = 0; v <= top; v += step) ticks.push(v);
        y = { min: 0, max: top, step, ticks, targetMin: TARGET_MIN };
      } else {
        const starts = [];
        const ends = [];
        visible.forEach(p => {
          nocturnalSegments(p).forEach(s => {
            starts.push(s.startClockMin);
            ends.push(s.endClockMin);
          });
        });
        const rawMin = starts.length ? Math.min(...starts) : -60;
        const rawMax = ends.length ? Math.max(...ends) : 540;
        const minClock = Math.min(-60, Math.floor((rawMin - 30) / 120) * 120);
        const maxClock = Math.max(540, Math.ceil((rawMax + 30) / 120) * 120);
        const ticks = [];
        for (let v = minClock; v <= maxClock; v += 120) ticks.push(v);
        y = { min: minClock, max: maxClock, step: 120, ticks };
      }
    }

    const insights = computeInsights(sleeps, periods, todayStr, points);
    return { mode: viewMode, start, end, points, visible, bands, stats, y, totalCount: points.length, insights };
  }

  function svgEl(tag, attrs) {
    const el = document.createElementNS(SVG_NS, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => el.setAttribute(k, String(v)));
    return el;
  }

  function smoothPath(coords) {
    if (!coords.length) return '';
    if (coords.length === 1) return `M${coords[0][0].toFixed(1)},${coords[0][1].toFixed(1)}`;
    let d = `M${coords[0][0].toFixed(1)},${coords[0][1].toFixed(1)}`;
    for (let i = 0; i < coords.length - 1; i++) {
      const p0 = coords[Math.max(0, i - 1)];
      const p1 = coords[i];
      const p2 = coords[i + 1];
      const p3 = coords[Math.min(coords.length - 1, i + 2)];
      const c1x = p1[0] + (p2[0] - p0[0]) / 6;
      const c1y = p1[1] + (p2[1] - p0[1]) / 6;
      const c2x = p2[0] - (p3[0] - p1[0]) / 6;
      const c2y = p2[1] - (p3[1] - p1[1]) / 6;
      d += ` C${c1x.toFixed(1)},${c1y.toFixed(1)} ${c2x.toFixed(1)},${c2y.toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
    }
    return d;
  }

  function create(container, options) {
    const opts = Object.assign({ height: 204, onEdit: null, onSelect: null }, options || {});
    const uid = `sc${++instanceSeq}`;
    const state = { sleeps: [], periods: [], range: '30', mode: 'duration', today: '', view: null, width: 0, selected: null, geom: null };
    container.classList.add('sc-root');
    const tip = document.createElement('div');
    tip.className = 'sc-tip';
    tip.hidden = true;
    let svg = null;
    let selLayer = null;
    let dragging = false;

    function layout() {
      const W = state.width;
      const H = opts.height;
      const L = state.view.mode === 'schedule' ? 40 : 34;
      const R = 14, T = 12, B = 24;
      const v = state.view;
      const span = Math.max(v.end - v.start, 1);
      const innerW = W - L - R;
      const barW = Math.min(22, Math.max(3, (innerW / Math.max(span + 1, 7)) * 0.62));
      const padX = Math.max(barW / 2 + 2, 6);
      const x = day => L + padX + ((day - v.start) / span) * Math.max(1, innerW - padX * 2);
      const y = v.mode === 'duration'
        ? val => T + ((v.y.max - val) / Math.max(1, v.y.max - v.y.min)) * (H - T - B)
        : val => T + ((val - v.y.min) / Math.max(1, v.y.max - v.y.min)) * (H - T - B);
      return { W, H, L, R, T, B, barW, x, y };
    }

    function renderEmpty() {
      const v = state.view;
      const msg = v.totalCount
        ? '这段时间没有睡眠记录'
        : '还没有睡眠记录，同步手环或记一笔就能看到图表';
      const hint = v.totalCount ? '<div class="wc-empty-hint">切到「全部」可以看到以前的记录</div>' : '';
      container.innerHTML = `<div class="wc-empty" style="height:${opts.height}px"><div>${msg}</div>${hint}</div>`;
      svg = null;
      selLayer = null;
    }

    function renderDuration(g, v, defs) {
      v.y.ticks.forEach(t => {
        const ty = g.y(t);
        svg.append(svgEl('line', { class: 'wc-grid', x1: g.L, x2: g.W - g.R, y1: ty, y2: ty }));
        const label = svgEl('text', { class: 'wc-ylabel', x: g.L - 6, y: ty + 3.5, 'text-anchor': 'end' });
        label.textContent = `${Math.round(t / 60)}h`;
        svg.append(label);
      });

      const targetY = g.y(v.y.targetMin);
      svg.append(svgEl('line', { class: 'sc-target-line', x1: g.L, x2: g.W - g.R, y1: targetY, y2: targetY }));
      const tLabel = svgEl('text', { class: 'sc-target-label', x: g.W - g.R, y: targetY - 4, 'text-anchor': 'end' });
      tLabel.textContent = '7.5h';
      svg.append(tLabel);

      const baseY = g.H - g.B;
      const rx = Math.min(4, g.barW / 2);
      v.visible.forEach((p, idx) => {
        const cx = g.x(p.day);
        const bx = cx - g.barW / 2;
        const topY = g.y(p.totalMin);
        const totalH = Math.max(2, baseY - topY);
        const clipId = `${uid}-bar-${idx}`;
        const clip = svgEl('clipPath', { id: clipId });
        clip.append(svgEl('rect', { x: bx, y: topY, width: g.barW, height: totalH + rx, rx, ry: rx }));
        defs.append(clip);

        const grp = svgEl('g', { 'clip-path': `url(#${clipId})` });
        const segs = [];
        if (p.hasStages && p.mainMin > 0) {
          if (p.mainDeepMin > 0) segs.push(['sc-seg-deep', p.mainDeepMin]);
          if (p.mainLightMin > 0) segs.push(['sc-seg-light', p.mainLightMin]);
          if (p.mainRemMin > 0) segs.push(['sc-seg-rem', p.mainRemMin]);
        } else if (p.mainMin > 0) {
          segs.push(['sc-seg-manual', p.mainMin]);
        }
        if (p.napMin > 0) segs.push(['sc-seg-nap', p.napMin]);

        let acc = 0;
        segs.forEach(([cls, minVal]) => {
          const y1 = g.y(acc + minVal);
          const y2 = g.y(acc);
          grp.append(svgEl('rect', { class: cls, x: bx, y: y1, width: g.barW, height: Math.max(1, y2 - y1 + 0.5) }));
          acc += minVal;
        });
        svg.append(grp);
      });

      const trendPts = v.visible.filter(p => p.trend !== null);
      if (trendPts.length > 1) {
        const coords = trendPts.map(p => [g.x(p.day), g.y(p.trend)]);
        svg.append(svgEl('path', { class: 'sc-trend-line', d: smoothPath(coords) }));
        const last = coords[coords.length - 1];
        svg.append(svgEl('circle', { class: 'sc-trend-last', cx: last[0], cy: last[1], r: 3.8 }));
      }
    }

    function renderSchedule(g, v) {
      v.y.ticks.forEach(t => {
        const ty = g.y(t);
        svg.append(svgEl('line', { class: 'wc-grid', x1: g.L, x2: g.W - g.R, y1: ty, y2: ty }));
        const label = svgEl('text', { class: 'wc-ylabel', x: g.L - 6, y: ty + 3.5, 'text-anchor': 'end' });
        label.textContent = fmtClockMin(t);
        svg.append(label);
      });

      if (v.stats && v.stats.avgBedtimeMin !== null) {
        const by = g.y(v.stats.avgBedtimeMin);
        svg.append(svgEl('line', { class: 'sc-avg-bed', x1: g.L, x2: g.W - g.R, y1: by, y2: by }));
        const bl = svgEl('text', { class: 'sc-avg-label bed', x: g.L + 3, y: by - 4 });
        bl.textContent = `均睡 ${fmtClockMin(v.stats.avgBedtimeMin)}`;
        svg.append(bl);
      }
      if (v.stats && v.stats.avgWaketimeMin !== null) {
        const wy = g.y(v.stats.avgWaketimeMin);
        svg.append(svgEl('line', { class: 'sc-avg-wake', x1: g.L, x2: g.W - g.R, y1: wy, y2: wy }));
        const wl = svgEl('text', { class: 'sc-avg-label wake', x: g.W - g.R, y: wy + 11, 'text-anchor': 'end' });
        wl.textContent = `均起 ${fmtClockMin(v.stats.avgWaketimeMin)}`;
        svg.append(wl);
      }

      const capW = Math.min(16, Math.max(3.5, g.barW * 0.85));
      const rx = Math.min(5, capW / 2);
      v.visible.forEach(p => {
        const cx = g.x(p.day);
        const segs = nocturnalSegments(p);
        const cls = p.totalMin >= TARGET_MIN ? 'sc-capsule hit' : 'sc-capsule';
        segs.forEach(s => {
          const yTop = g.y(s.startClockMin);
          const yBot = g.y(s.endClockMin);
          svg.append(svgEl('rect', {
            class: cls,
            x: cx - capW / 2,
            y: yTop,
            width: capW,
            height: Math.max(3, yBot - yTop),
            rx,
            ry: rx,
          }));
        });
      });
    }

    function render() {
      state.width = Math.round(container.clientWidth || 0);
      state.view = computeView(state.sleeps, state.periods, state.range, state.mode, state.today);
      if (state.width < 60) return;
      const v = state.view;
      if (!v.visible.length) {
        state.selected = null;
        tip.hidden = true;
        renderEmpty();
        return;
      }
      const g = layout();
      state.geom = g;
      svg = svgEl('svg', {
        class: 'wc-svg',
        width: g.W,
        height: g.H,
        viewBox: `0 0 ${g.W} ${g.H}`,
        role: 'img',
        'aria-label': `睡眠图表，${v.stats.count} 天记录，日均 ${fmtDuration(v.stats.avgMin)}`
      });
      const defs = svgEl('defs');
      svg.append(defs);

      v.bands.forEach(b => {
        const x1 = Math.max(g.L, g.x(b.start - 0.5));
        const x2 = Math.min(g.W - g.R, g.x(b.end + 0.5));
        svg.append(svgEl('rect', { class: 'wc-band', x: x1, y: g.T, width: Math.max(2, x2 - x1), height: g.H - g.T - g.B, rx: 3 }));
      });

      const span = v.end - v.start;
      const withYear = span > 400;
      const xDays = [...new Set([0, 1 / 3, 2 / 3, 1].map(f => Math.round(v.start + span * f)))];
      xDays.forEach((day, i) => {
        const anchor = i === 0 ? 'start' : i === xDays.length - 1 ? 'end' : 'middle';
        const label = svgEl('text', { class: 'wc-xlabel', x: g.x(day), y: g.H - 6, 'text-anchor': anchor });
        label.textContent = dayLabel(day, withYear);
        svg.append(label);
      });

      if (v.mode === 'schedule') renderSchedule(g, v);
      else renderDuration(g, v, defs);

      selLayer = svgEl('g', { class: 'wc-sel' });
      svg.append(selLayer);
      svg.append(svgEl('rect', { class: 'wc-hit', x: 0, y: 0, width: g.W, height: g.H }));

      container.innerHTML = '';
      container.append(svg, tip);
      bindPointer();
      if (state.selected) {
        const still = v.visible.find(p => p.date === state.selected);
        if (still) select(still, false); else clearSelection();
      }
    }

    function nearest(clientX) {
      const rect = svg.getBoundingClientRect();
      const px = clientX - rect.left;
      let best = null;
      let bestDist = Infinity;
      state.view.visible.forEach(p => {
        const d = Math.abs(state.geom.x(p.day) - px);
        if (d < bestDist) { best = p; bestDist = d; }
      });
      return best;
    }

    function select(point, notify = true) {
      if (!point || !selLayer) return;
      state.selected = point.date;
      const g = state.geom;
      const px = g.x(point.day);
      const py = state.view.mode === 'schedule'
        ? g.y(point.startClockMin !== null ? point.startClockMin : 60)
        : g.y(point.totalMin);
      selLayer.innerHTML = '';
      selLayer.append(svgEl('line', { class: 'wc-cross', x1: px, x2: px, y1: g.T, y2: g.H - g.B }));
      if (state.view.mode === 'duration') {
        selLayer.append(svgEl('circle', { class: 'sc-sel-dot', cx: px, cy: py, r: 4.5 }));
      }

      tip.innerHTML = '';
      const head = document.createElement('div');
      head.className = 'wc-tip-head';
      const when = document.createElement('span');
      when.textContent = `${dayLabel(point.day, false)} 周${weekday(point.day)}`;
      const value = document.createElement('strong');
      value.textContent = fmtDuration(point.totalMin);
      head.append(when, value);
      tip.append(head);

      if (point.startClockMin !== null && point.endClockMin !== null) {
        const clk = document.createElement('div');
        clk.className = 'sc-tip-clock';
        clk.textContent = `${fmtClockMin(point.startClockMin)} – ${fmtClockMin(point.endClockMin)}`;
        tip.append(clk);
      }

      if (point.hasStages) {
        const stagesEl = document.createElement('div');
        stagesEl.className = 'sc-tip-stages';
        stagesEl.textContent = `深 ${fmtDuration(point.deepMin)} · 浅 ${fmtDuration(point.lightMin)} · REM ${fmtDuration(point.remMin)}`;
        tip.append(stagesEl);
      }

      const extras = [];
      if (point.wakeMin > 0) extras.push(`夜醒 ${point.wakeMin}m`);
      if (point.napMin > 0) extras.push(`小睡 ${fmtDuration(point.napMin)}`);
      if (extras.length) {
        const ex = document.createElement('div');
        ex.className = 'sc-tip-extra';
        ex.textContent = extras.join(' · ');
        tip.append(ex);
      }

      if (point.note) {
        const note = document.createElement('div');
        note.className = 'wc-tip-note';
        note.textContent = point.note;
        tip.append(note);
      }

      if (typeof opts.onEdit === 'function') {
        const edit = document.createElement('button');
        edit.type = 'button';
        edit.className = 'wc-tip-edit sc-tip-edit';
        edit.textContent = '查看 / 备注';
        edit.addEventListener('click', ev => { ev.stopPropagation(); opts.onEdit(point.date); });
        tip.append(edit);
      }

      tip.hidden = false;
      const tw = tip.offsetWidth;
      const th = tip.offsetHeight;
      const left = Math.min(Math.max(px - tw / 2, 0), g.W - tw);
      const top = py > g.T + th + 14 ? py - th - 10 : Math.min(Math.max(py + 10, g.T), g.H - th);
      tip.style.left = `${left}px`;
      tip.style.top = `${top}px`;
      if (notify && typeof opts.onSelect === 'function') opts.onSelect(point.date);
    }

    function clearSelection() {
      state.selected = null;
      tip.hidden = true;
      if (selLayer) selLayer.innerHTML = '';
    }

    function bindPointer() {
      svg.addEventListener('pointerdown', ev => {
        dragging = true;
        select(nearest(ev.clientX));
      });
      svg.addEventListener('pointermove', ev => {
        if (dragging || ev.pointerType === 'mouse') select(nearest(ev.clientX));
      });
      const stop = () => { dragging = false; };
      svg.addEventListener('pointerup', stop);
      svg.addEventListener('pointercancel', stop);
      svg.addEventListener('pointerleave', stop);
    }

    function onDocPointer(ev) {
      if (state.selected && !container.contains(ev.target)) clearSelection();
    }
    document.addEventListener('pointerdown', onDocPointer);

    let ro = null;
    if (typeof ResizeObserver === 'function') {
      ro = new ResizeObserver(() => {
        if (Math.round(container.clientWidth || 0) !== state.width) render();
      });
      ro.observe(container);
    } else {
      global.addEventListener('resize', render);
    }

    return {
      update(next) {
        Object.assign(state, next || {});
        render();
        return state.view;
      },
      view() { return state.view; },
      clearSelection,
      destroy() {
        document.removeEventListener('pointerdown', onDocPointer);
        if (ro) ro.disconnect();
        container.innerHTML = '';
      }
    };
  }

  const api = {
    TARGET_MIN,
    create,
    computeView,
    computeInsights,
    normalizePoints,
    toSleepClockMin,
    fmtClockMin,
    fmtDuration,
    parseDay,
    dayToStr,
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  global.HealthSleepChart = api;
})(typeof window !== 'undefined' ? window : globalThis);
