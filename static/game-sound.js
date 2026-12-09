'use strict';

const GameSound = (() => {
  const key = 'lesson5-sound-effects';
  const cueVolume = 2.25;
  const toggle = document.querySelector('[data-game-sound]');
  const cues = {
    vocab: [523, 659],
    listen: [440, 554],
    speak: [392, 587],
    read: [494, 659],
    write: [466, 622],
    select: [440, 587],
    submit: [494],
    correct: [523, 659, 784],
    wrong: [392, 294],
    timeout: [330, 330, 247],
    complete: [523, 659, 784, 1047],
    hit: [200, 135],
    miss: [147],
    ticket: [659, 784, 988, 1319],
  };
  let enabled = true;
  let context;
  let activeGain;
  let revision = 0;
  try { enabled = localStorage.getItem(key) !== 'off'; } catch {}

  function refreshToggle() {
    toggle.textContent = enabled ? '🔊 音效開啟' : '🔇 音效關閉';
    toggle.setAttribute('aria-pressed', String(enabled));
  }

  function quiet() {
    revision++;
    if (!activeGain) return;
    const now = context.currentTime;
    activeGain.gain.setTargetAtTime(0, now, 0.008);
    activeGain = null;
  }

  async function unlock() {
    if (!enabled) return;
    const Audio = window.AudioContext || window.webkitAudioContext;
    if (!Audio) return;
    try {
      context ||= new Audio();
      if (context.state !== 'running') await context.resume();
    } catch {
      // Audio support and autoplay availability vary by browser.
    }
  }

  async function play(name) {
    if (!enabled || document.hidden || !cues[name]) return;
    quiet();
    const request = revision;
    await unlock();
    if (!enabled || document.hidden || request !== revision || context?.state !== 'running') return;
    const output = context.createGain();
    output.gain.value = cueVolume;
    output.connect(context.destination);
    activeGain = output;
    const strike = name === 'hit' || name === 'miss';
    const spacing = strike ? 0.029 : 0.073;
    const start = context.currentTime + 0.008;
    cues[name].forEach((frequency, index) => {
      const at = start + spacing * index;
      const duration = strike ? 0.061 : 0.109;
      const note = context.createOscillator();
      const envelope = context.createGain();
      note.type = strike ? 'triangle' : 'sine';
      note.frequency.setValueAtTime(frequency, at);
      envelope.gain.setValueAtTime(0.0001, at);
      envelope.gain.exponentialRampToValueAtTime(strike ? 0.08 : 0.075, at + 0.012);
      envelope.gain.exponentialRampToValueAtTime(0.0001, at + duration);
      note.connect(envelope);
      envelope.connect(output);
      note.start(at);
      note.stop(at + duration + 0.005);
      note.onended = () => {
        note.disconnect();
        envelope.disconnect();
        if (index === cues[name].length - 1) {
          output.disconnect();
          if (activeGain === output) activeGain = null;
        }
      };
    });
  }

  if (toggle && (window.AudioContext || window.webkitAudioContext)) {
    toggle.hidden = false;
    refreshToggle();
    toggle.addEventListener('click', () => {
      enabled = !enabled;
      try { localStorage.setItem(key, enabled ? 'on' : 'off'); } catch {}
      refreshToggle();
      if (enabled) unlock();
      else quiet();
    });
    document.addEventListener('pointerdown', unlock, {capture: true, passive: true});
    document.addEventListener('click', unlock, {capture: true});
    document.addEventListener('keydown', unlock, {capture: true});
    document.addEventListener('visibilitychange', () => { if (document.hidden) quiet(); });
    window.addEventListener('storage', event => {
      if (event.key !== key) return;
      enabled = event.newValue !== 'off';
      refreshToggle();
      if (!enabled) quiet();
    });
  }

  return {play, quiet};
})();
