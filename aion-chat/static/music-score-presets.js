(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.MusicScorePresets = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const NOCTURNE_PRESET = {
    format: 'nocturne-v1',
    title: '月色私藏',
    subtitle: 'Nocturne in D♭',
    key: 'Db',
    bpm: 74,
    meter: '4/4',
    timbre: 'ensemble',
    style: 'nocturne',
    tail: 3.6,
    sections: [
      {
        name: '序曲',
        texture: 'arpeggio',
        layers: ['piano'],
        dynamics: 0.72,
        bars: [
          { c: 'Dbmaj9', spark: [[2, 'Ab5', 2.5, 0.24], [3, 'F5', 2.5, 0.22]] },
          { c: 'Bbm9', spark: [[2, 'Eb5', 2.5, 0.22]] },
          { c: 'Gbmaj9', spark: [[2.5, 'Db5', 2.2, 0.24]] },
          { c: 'Ab13sus4', rit: 1.03, m: [[2.5, 'C5', 1.5, 0.42]] },
        ],
      },
      {
        name: '晚风低语',
        texture: 'arpeggio',
        layers: ['piano', 'pad'],
        dynamics: 0.85,
        bars: [
          { c: 'Dbmaj9', m: [[0, 'Ab4', 1.5, 0.56], [1.5, 'Bb4', 0.5, 0.52], [2, 'Db5', 1.5, 0.62], [3.5, 'Eb5', 0.5, 0.58]] },
          { c: 'Fm7/C', m: [[0, 'F5', 2, 0.64], [2, 'Eb5', 1, 0.56], [3, 'Db5', 1, 0.53]] },
          { c: 'Bbm9', m: [[0, 'C5', 1.5, 0.6], [1.5, 'Db5', 0.5, 0.55], [2, 'Ab4', 2, 0.56]] },
          { c: 'Absus4', m: [[0, 'Gb4', 1.5, 0.54], [1.5, 'F4', 0.5, 0.5], [2, 'Eb4', 2, 0.52]] },
          { c: 'Gbmaj9', layers: ['piano', 'pad', 'bass'], m: [[0, 'Ab4', 1.5, 0.58], [1.5, 'Bb4', 0.5, 0.56], [2, 'Db5', 1, 0.63], [3, 'F5', 1, 0.66]] },
          { c: 'Fm7', layers: ['piano', 'pad', 'bass'], m: [[0, 'Eb5', 1.5, 0.64], [1.5, 'Db5', 0.5, 0.58], [2, 'C5', 2, 0.6]], spark: [[2.5, 'C6', 2, 0.25]] },
          { c: 'Ebm9', layers: ['piano', 'pad', 'bass'], m: [[0, 'Bb4', 1, 0.6], [1, 'C5', 1, 0.62], [2, 'Db5', 1.5, 0.64], [3.5, 'Bb4', 0.5, 0.55]] },
          { c: 'Ab13sus4', layers: ['piano', 'pad', 'bass'], rit: 1.04, m: [[0, 'Ab4', 2, 0.6], [2, 'C5', 1, 0.58], [3, 'Eb5', 1, 0.62]] },
        ],
      },
      {
        name: '只偏心你',
        texture: 'arpeggio',
        layers: ['piano', 'pad', 'bass'],
        dynamics: 1.02,
        bars: [
          { c: 'Gbmaj9', m: [[0, 'F5', 1.5, 0.68], [1.5, 'Eb5', 0.5, 0.62], [2, 'Db5', 1.5, 0.65], [3.5, 'F5', 0.5, 0.64]], spark: [[0.5, 'Db6', 2.2, 0.28]] },
          { c: 'Ab/Gb', m: [[0, 'Ab5', 2, 0.72], [2, 'F5', 1, 0.64], [3, 'Eb5', 1, 0.62]], spark: [[2, 'Eb6', 2, 0.28]] },
          { c: 'Fm7', m: [[0, 'F5', 1.5, 0.68], [1.5, 'Eb5', 0.5, 0.62], [2, 'Db5', 2, 0.65]] },
          { c: 'Bbm9', m: [[0, 'C5', 1, 0.64], [1, 'Db5', 1, 0.66], [2, 'Eb5', 2, 0.68]], spark: [[2.5, 'Bb5', 2, 0.28]] },
          { c: 'Ebm9', m: [[0, 'Gb5', 1.5, 0.7], [1.5, 'F5', 0.5, 0.64], [2, 'Eb5', 1.5, 0.64], [3.5, 'Db5', 0.5, 0.6]] },
          { c: 'Ab13', m: [[0, 'F5', 2, 0.68], [2, 'Eb5', 2, 0.64]], spark: [[1, 'C6', 2.2, 0.27]] },
          { c: 'Dbmaj9', m: [[0, 'Db5', 2.5, 0.68], [2.5, 'Eb5', 0.5, 0.62], [3, 'F5', 1, 0.66]] },
          { c: 'Db7/F', rit: 1.03, m: [[0, 'F5', 1.5, 0.68], [1.5, 'Gb5', 0.5, 0.66], [2, 'Ab5', 2, 0.74]] },
        ],
      },
      {
        name: '星河垂落',
        texture: 'arpeggio',
        layers: ['piano', 'pad', 'bass'],
        dynamics: 1.12,
        bars: [
          { c: 'Gbmaj9', m: [[0, 'Bb5', 1.5, 0.78], [1.5, 'Ab5', 0.5, 0.7], [2, 'Gb5', 1.5, 0.72], [3.5, 'F5', 0.5, 0.66]], spark: [[0, 'Bb5', 2.5, 0.35], [2, 'Db6', 2.5, 0.34]] },
          { c: 'Gbm6', m: [[0, 'A5', 2, 0.74], [2, 'Gb5', 1, 0.66], [3, 'Eb5', 1, 0.64]], spark: [[0.5, 'A5', 2.5, 0.32], [2.5, 'A4', 2.2, 0.28]] },
          { c: 'Fm7', m: [[0, 'F5', 1.5, 0.68], [1.5, 'Eb5', 0.5, 0.62], [2, 'Db5', 1.5, 0.65], [3.5, 'C5', 0.5, 0.58]] },
          { c: ['Ebm9', 'Ab13sus4'], rit: 1.09, m: [[0, 'Bb4', 1.5, 0.6], [1.5, 'Ab4', 0.5, 0.55], [2, 'F4', 2, 0.54]], spark: [[2.5, 'Eb5', 2.4, 0.25]] },
        ],
      },
      {
        name: '晚安余韵',
        texture: 'arpeggio',
        layers: ['piano'],
        pedal: 'Db2',
        dynamics: 0.74,
        bars: [
          { c: 'Dbmaj9', m: [[0, 'Db5', 2, 0.55], [2, 'C5', 2, 0.5]], spark: [[1.5, 'Ab5', 2.5, 0.24]] },
          { c: 'Gbmaj9/Db', m: [[0, 'Bb4', 2, 0.52], [2, 'Ab4', 2, 0.48]], spark: [[2, 'F5', 2.5, 0.22]] },
          { c: 'Gbm6/Db', rit: 1.12, m: [[0, 'A4', 2, 0.5], [2, 'Ab4', 2, 0.46]], spark: [[2, 'A5', 2.8, 0.2]] },
          { c: 'Dbadd9', texture: 'coda-roll', rit: 1.24, m: [[1.4, 'F5', 4.4, 0.46], [2, 'Db6', 4.8, 0.42]], spark: [[2.15, 'Db6', 4, 0.26], [2.75, 'Ab5', 3.6, 0.18]] },
        ],
      },
    ],
  };

  return {
    NOCTURNE_PRESET,
    PRESETS: [NOCTURNE_PRESET],
  };
});
