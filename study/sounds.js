/**
 * Chess Pro Studio - Synthesized Web Audio Chess Sound Effects (zero external files)
 */
(function (global) {
  'use strict';

  var ctx = null;
  var muted = false;

  function getCtx() {
    if (muted) return null;
    var AC = global.AudioContext || global.webkitAudioContext;
    if (!AC) return null;
    if (!ctx) ctx = new AC();
    if (ctx.state === 'suspended') {
      try { ctx.resume(); } catch (_e) {}
    }
    return ctx;
  }

  function tone(freq, duration, type, gainVal, slideTo) {
    var ac = getCtx();
    if (!ac) return;
    var now = ac.currentTime;
    var osc = ac.createOscillator();
    var gain = ac.createGain();
    osc.type = type || 'triangle';
    osc.frequency.setValueAtTime(freq, now);
    if (slideTo) osc.frequency.exponentialRampToValueAtTime(slideTo, now + duration);
    gain.gain.setValueAtTime(gainVal || 0.14, now);
    gain.gain.exponentialRampToValueAtTime(0.001, now + duration);
    osc.connect(gain);
    gain.connect(ac.destination);
    osc.start(now);
    osc.stop(now + duration);
  }

  global.ChessSounds = {
    setMuted: function (m) { muted = !!m; },
    isMuted: function () { return muted; },
    move: function () { tone(240, 0.065, 'triangle', 0.16, 130); },
    capture: function () { tone(180, 0.095, 'sawtooth', 0.18, 75); },
    check: function () {
      tone(520, 0.09, 'sine', 0.15, 660);
      setTimeout(function () { tone(740, 0.12, 'sine', 0.13); }, 70);
    },
    error: function () { tone(210, 0.18, 'sawtooth', 0.12, 115); },
    success: function () {
      tone(523, 0.08, 'triangle', 0.14);
      setTimeout(function () { tone(659, 0.11, 'triangle', 0.14); }, 80);
    }
  };
})(window);
