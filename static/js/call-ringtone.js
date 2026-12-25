/* call-ringtone.js — громкий рингтон входящего звонка + вибрация (ПК, Android, iOS PWA).
 * Двухканальное воспроизведение: реальный WAV-рингтон (/static/audio/ringtone.wav)
 * + громкий Web Audio API синтезатор + вибрация + корректная разблокировка autoplay в capture-фазе. */
(function () {
  'use strict';

  var RING_URL = '/static/audio/ringtone.wav?v=2';
  var VIBE_PATTERN = [500, 180, 500, 180, 500, 180, 650];

  var ringAudio = null;
  var audioCtx = null;
  var audioPrimed = false;
  var ctxPrimed = false;
  var isRinging = false;
  var ringInterval = null;
  var statusCb = null;
  var wavPlaying = false;
  var lastStatus = { playing: false, blocked: false, via: null, ctxState: 'none', vibrateSupported: typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function' };

  function ensureAudioEl() {
    if (ringAudio) return ringAudio;
    try {
      var a = new Audio(RING_URL);
      a.loop = true;
      a.preload = 'auto';
      a.volume = 1.0;
      try { a.load(); } catch (e) {}
      ringAudio = a;
    } catch (e) {}
    return ringAudio;
  }

  function ensureCtx() {
    if (audioCtx) return audioCtx;
    try {
      if (window.__audioCtx) {
        audioCtx = window.__audioCtx;
        return audioCtx;
      }
    } catch (e) {}
    try {
      var AC = window.AudioContext || window.webkitAudioContext;
      if (AC) {
        audioCtx = new AC();
        window.__audioCtx = audioCtx;
      }
    } catch (e) {}
    return audioCtx;
  }

  function primeCtxBuffer(ctx) {
    try {
      var buf = ctx.createBuffer(1, 1, 22050);
      var src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      src.start(0);
      ctxPrimed = true;
    } catch (e) {}
  }

  function emitStatus() {
    lastStatus = {
      playing: isRinging && (wavPlaying || (audioCtx && audioCtx.state === 'running')),
      blocked: isRinging && !wavPlaying && !(audioCtx && audioCtx.state === 'running'),
      via: wavPlaying ? 'wav' : ((audioCtx && audioCtx.state === 'running' && isRinging) ? 'webaudio' : null),
      ctxState: audioCtx ? audioCtx.state : 'none',
      audioPrimed: audioPrimed,
      ctxPrimed: ctxPrimed,
      vibrateSupported: typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function',
    };
    if (typeof statusCb === 'function') {
      try { statusCb(lastStatus); } catch (e) {}
    }
    return lastStatus;
  }

  function unlock() {
    var ctx = ensureCtx();
    if (ctx) {
      if (ctx.state === 'suspended') {
        try {
          var p = ctx.resume();
          if (p && p.then) {
            p.then(function () {
              if (ctx.state === 'running') primeCtxBuffer(ctx);
              if (isRinging && !wavPlaying) playSynthBurst();
              emitStatus();
            }).catch(function () {});
          }
        } catch (e) {}
      } else if (ctx.state === 'running' && !ctxPrimed) {
        primeCtxBuffer(ctx);
      }
    }

    var a = ensureAudioEl();
    if (a && !audioPrimed && !isRinging) {
      try {
        a.muted = true;
        var pr = a.play();
        if (pr && pr.then) {
          pr.then(function () {
            a.pause();
            try { a.currentTime = 0; } catch (e) {}
            a.muted = false;
            audioPrimed = true;
          }).catch(function () {
            a.muted = false;
          });
        }
      } catch (e) {
        try { a.muted = false; } catch (e2) {}
      }
    }

    if (isRinging) {
      tryStartPlayback();
      vibrateNow();
    }
  }

  // Capture-фаза, без {once:true}: срабатывает даже если кнопка вызвала stopPropagation()
  ['pointerdown', 'mousedown', 'touchstart', 'touchend', 'keydown', 'click'].forEach(function (ev) {
    document.addEventListener(ev, unlock, { capture: true, passive: true });
  });

  function vibrateNow() {
    try {
      if (navigator && typeof navigator.vibrate === 'function') {
        navigator.vibrate(VIBE_PATTERN);
      }
    } catch (e) {}
  }

  function playSynthBurst() {
    if (!isRinging) return false;
    var ctx = ensureCtx();
    if (!ctx) return false;
    if (ctx.state === 'suspended') {
      try {
        ctx.resume().then(function () {
          if (isRinging && ctx.state === 'running') {
            primeCtxBuffer(ctx);
            playSynthBurst();
            emitStatus();
          }
        }).catch(function () {});
      } catch (e) {}
      return false;
    }
    try {
      var now = ctx.currentTime;
      var playNote = function (offset, dur, freq) {
        var g = ctx.createGain();
        g.gain.setValueAtTime(0.002, now + offset);
        g.gain.linearRampToValueAtTime(0.55, now + offset + 0.012);
        g.gain.exponentialRampToValueAtTime(0.001, now + offset + dur);
        g.connect(ctx.destination);
        var o1 = ctx.createOscillator();
        o1.type = 'sine';
        o1.frequency.setValueAtTime(freq, now + offset);
        o1.connect(g);
        o1.start(now + offset);
        o1.stop(now + offset + dur + 0.02);
        var o2 = ctx.createOscillator();
        var g2 = ctx.createGain();
        g2.gain.setValueAtTime(0.18, now + offset);
        g2.gain.exponentialRampToValueAtTime(0.001, now + offset + dur * 0.5);
        o2.type = 'sine';
        o2.frequency.setValueAtTime(freq * 2, now + offset);
        o2.connect(g2);
        g2.connect(ctx.destination);
        o2.start(now + offset);
        o2.stop(now + offset + dur * 0.55);
      };
      [659.25, 783.99, 880.0, 1046.5].forEach(function (f, idx) {
        playNote(idx * 0.22, idx === 3 ? 0.55 : 0.34, f);
      });
      [783.99, 880.0, 1046.5, 1318.51].forEach(function (f, idx) {
        playNote(1.42 + idx * 0.22, idx === 3 ? 0.58 : 0.34, f);
      });
      return true;
    } catch (e) {
      return false;
    }
  }

  function tryStartPlayback() {
    if (!isRinging) return;
    var a = ensureAudioEl();
    if (a && !wavPlaying) {
      try {
        a.loop = true;
        a.muted = false;
        a.volume = 1.0;
        try { a.currentTime = 0; } catch (e) {}
        var p = a.play();
        if (p && p.then) {
          p.then(function () {
            if (!isRinging) {
              try { a.pause(); a.currentTime = 0; } catch (e) {}
              return;
            }
            wavPlaying = true;
            emitStatus();
          }).catch(function () {
            wavPlaying = false;
            if (isRinging) {
              playSynthBurst();
              emitStatus();
            }
          });
        } else {
          wavPlaying = true;
          emitStatus();
        }
        return;
      } catch (e) {}
    }
    if (!wavPlaying) {
      playSynthBurst();
      emitStatus();
    }
  }

  function start(onStatus) {
    statusCb = onStatus || statusCb;
    isRinging = true;
    unlock();
    vibrateNow();
    tryStartPlayback();
    if (ringInterval) clearInterval(ringInterval);
    ringInterval = setInterval(function () {
      if (!isRinging) return;
      vibrateNow();
      if (!wavPlaying) {
        tryStartPlayback();
        playSynthBurst();
      }
      emitStatus();
    }, 2000);
    return emitStatus();
  }

  function stop() {
    isRinging = false;
    wavPlaying = false;
    if (ringInterval) { clearInterval(ringInterval); ringInterval = null; }
    if (ringAudio) {
      try {
        ringAudio.pause();
        ringAudio.currentTime = 0;
      } catch (e) {}
    }
    try {
      if (navigator && typeof navigator.vibrate === 'function') navigator.vibrate(0);
    } catch (e) {}
    return emitStatus();
  }

  function test(onDone) {
    unlock();
    var finished = false;
    var done = function (st) {
      if (finished) return;
      finished = true;
      if (typeof onDone === 'function') onDone(st);
    };
    start(function (s) {
      if (s.playing) {
        setTimeout(function () {
          stop();
          done(s);
        }, 1200);
      }
    });
    setTimeout(function () {
      if (!finished) {
        var cur = lastStatus;
        stop();
        done(cur);
      }
    }, 1500);
  }

  // Предзагрузка аудиофайла заранее, чтобы звонок стартовал мгновенно
  try { ensureAudioEl(); } catch (e) {}

  window.CallRingtone = {
    unlock: unlock,
    start: start,
    stop: stop,
    test: test,
    isRinging: function () { return isRinging; },
    getStatus: function () { return lastStatus; },
  };
})();
