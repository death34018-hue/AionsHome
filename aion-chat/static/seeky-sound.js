/* Random underwater bubble & whale-hum cues when Seeky speaks at the table. */
(() => {
  'use strict';
  const files = [
    '/public/seeky/bubble-1.wav',
    '/public/seeky/bubble-2.wav',
    '/public/seeky/bubble-3.wav',
    '/public/seeky/whale-hum-1.wav',
    '/public/seeky/whale-hum-2.wav',
    '/public/seeky/bubble-whale.wav',
  ];
  let lastIndex = -1;
  let activeStop = null;

  function pickUrl() {
    if (files.length <= 1) return files[0];
    let index = Math.floor(Math.random() * files.length);
    if (index === lastIndex) index = (index + 1 + Math.floor(Math.random() * (files.length - 1))) % files.length;
    lastIndex = index;
    return files[index];
  }

  function stop() {
    if (activeStop) {
      const fn = activeStop;
      activeStop = null;
      fn();
    }
  }

  function playRandom({volume = 0.55} = {}) {
    stop();
    const url = pickUrl();
    if (!url) return Promise.resolve();
    const audio = new Audio(url);
    audio.volume = Math.max(0, Math.min(1, volume));
    return new Promise(resolve => {
      let settled = false;
      const done = () => {
        if (settled) return;
        settled = true;
        if (activeStop === abort) activeStop = null;
        audio.onended = audio.onerror = null;
        resolve();
      };
      const abort = () => {
        try { audio.pause(); audio.currentTime = 0; } catch {}
        done();
      };
      activeStop = abort;
      audio.onended = done;
      audio.onerror = done;
      audio.play().catch(done);
    });
  }

  window.SeekySound = {files, playRandom, stop};
})();
