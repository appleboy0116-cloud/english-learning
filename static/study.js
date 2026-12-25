'use strict';

const byId = id => document.getElementById(id);
const { words, lesson = 5, stages, stageTimeLimits, stageSize } = JSON.parse(byId('lesson').textContent);
const lessonPath = `/lesson/${lesson}`;
const rewardKind = lesson === 6 ? "skills6" : "skills";
const stageKeys = Object.keys(stages);
const total = stageKeys.length * stageSize;
const nav = byId('stage-nav');
const quiz = byId('quiz');
const answers = new Map();
const heard = new Set();
const vocabProgress = byId('vocab-progress');
const vocabTotal = vocabProgress.max;
const sentenceLink = byId('study-sentence-link');
const practiceLinks = {
  sentences: [sentenceLink, sentenceLink.getAttribute('href'), '句型練習'],
  ...(lesson === 5 ? {
    mixed: [byId('study-mixed-link'), '/mixed', '綜合測驗'],
    random: [byId('study-random-link'), '/random', '隨機測驗'],
  } : {}),
};
let questions;
let runId;
let activeSeat;
let activeStage;
let questionOpen = false;
let currentAudio;
let currentSpeech;
let audioRevision = 0;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(text, className, action) {
  const node = element('button', text, className);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

async function post(path, body) {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (response.status === 410) {
    const error = new Error('老師已重置練習，請重新選座號。');
    error.practiceReset = true;
    throw error;
  }
  if (response.status === 403) throw new Error('請先聽完本課所有單字，再進入闖關。');
  if (!response.ok) throw new Error('連線失敗，請再試一次。');
  return response.json();
}

// Shared English voice preference for Lesson 5 and Lesson 6.
const speechEngine = 'speechSynthesis' in window ? window.speechSynthesis : null;
const voiceKey = 'english-learning-voice-v2';
let voicePreference = 'auto';
try { voicePreference = localStorage.getItem(voiceKey) || 'auto'; } catch {}
let voiceSelect = null;

function englishVoices() {
  if (!speechEngine) return {all: [], candidates: []};
  try {
    const all = Array.from(speechEngine.getVoices());
    const candidates = all.filter(v => /^en(?:[-_]|$)/i.test(v.lang || ''));
    const quality = voice => {
      const name = (voice.name || '') + ' ' + (voice.voiceURI || '');
      let rank = /^en[-_]US$/i.test(voice.lang) ? 40 : 0;
      // Prefer a high-quality voice and favor male voices of similar quality.
      if (/neural|natural|premium|enhanced|online/i.test(name)) rank += 120;
      if (/google|network/i.test(name)) rank += 60;
      if (/\b(guy|davis|jason|tony|eric|christopher|alex|tom|daniel|aaron|evan|oliver|arthur|matthew|reed|james|ryan)\b/i.test(name)) rank += 35;
      if (/compact|espeak|festival|flite|novelty|whisper/i.test(name)) rank -= 100;
      if (voice.default) rank += 3;
      return rank;
    };
    return {all, candidates: candidates.sort((a, b) => quality(b) - quality(a))};
  } catch { return {all: [], candidates: []}; }
}

function voiceId(voice) {
  return 'voice:' + (voice.voiceURI || voice.name) + '|' + voice.lang;
}

function naturalEnglishVoice() {
  if (!speechEngine || voicePreference === 'recorded') return {enabled:false, voice:null};
  const {all, candidates} = englishVoices();
  const selected = candidates.find(v => voiceId(v) === voicePreference);
  // Some Android engines return an empty list but still support en-US
  // utterances. Try the system's English voice if the list is not loaded.
  return {enabled: candidates.length > 0 || all.length === 0, voice:selected || candidates[0] || null};
}

function refreshVoiceOptions() {
  if (!voiceSelect) return;
  const {candidates} = englishVoices();
  const options = [
    ['auto', '自動（自然英語優先）'],
    ...candidates.map(v => [voiceId(v), (v.lang || 'en') + '｜' + (v.name || '英文語音')]),
    ['recorded', '內建音檔（備用）'],
  ];
  voiceSelect.replaceChildren(...options.map(([value, title]) => {
    const option = element('option', title);
    option.value = value;
    return option;
  }));
  voiceSelect.value = options.some(([id]) => id === voicePreference) ? voicePreference : 'auto';
}

function setupVoiceChoice() {
  const header = byId('vocab')?.querySelector('.section-heading');
  if (!header || !speechEngine || typeof window.SpeechSynthesisUtterance !== 'function') return;
  const label = element('label', '發音聲音 ', 'speed');
  voiceSelect = element('select');
  voiceSelect.id = 'english-voice';
  voiceSelect.setAttribute('aria-label', '英文發音聲音');
  voiceSelect.style.maxWidth = 'min(100%, 15rem)';
  voiceSelect.addEventListener('change', () => {
    voicePreference = voiceSelect.value;
    try { localStorage.setItem(voiceKey, voicePreference); } catch {}
    stopAudio();
  });
  label.append(voiceSelect);
  header.append(label);
  refreshVoiceOptions();
  // Engines may populate their voice list only after loading.
  if (typeof speechEngine.addEventListener === 'function') {
    speechEngine.addEventListener('voiceschanged', refreshVoiceOptions);
  }
}

function spokenEnglish(word) {
  return word.replace(/\s*(?:\.{3}|…+)\s*/g, ' ')
    .replace(/\ba\.m\.?/gi, 'A M')
    .replace(/\bp\.m\.?/gi, 'P M')
    .replace(/’/g, "'").replace(/\s+/g, ' ').trim();
}

function clearSpeech(session, cancel = true) {
  if (!session) return;
  clearTimeout(session.timer);
  session.utterance.onstart = session.utterance.onend = session.utterance.onerror = null;
  if (currentSpeech === session) currentSpeech = null;
  if (cancel) {
    try { speechEngine.cancel(); } catch {}
  }
}

function stopAudio() {
  audioRevision += 1;
  clearSpeech(currentSpeech);
  const audio = currentAudio;
  if (!audio) return;
  currentAudio = null;
  audio.onended = audio.onerror = null;
  audio.pause();
  audio.removeAttribute('src');
  audio.load();
}

function playAudio(index, done, exampleText = '') {
  GameSound.quiet();
  stopAudio();
  const token = audioRevision;
  const rate = Number(byId('speed').value) || 0.9;
  let completed = false;
  function finish(success) {
    if (completed || token !== audioRevision) return;
    completed = true;
    stopAudio();
    done(success);
  }
  function recordedFallback() {
    if (completed || token !== audioRevision) return;
    const path = exampleText
      ? `/lesson/${lesson}/examples/${index}.mp3`
      : lesson === 6 ? `/lesson/6/audio/${index}.mp3` : `/static/audio/${index}.mp3`;
    const audio = new Audio(path);
    currentAudio = audio;
    audio.playbackRate = rate;
    audio.onended = () => { if (currentAudio === audio) finish(true); };
    audio.onerror = () => { if (currentAudio === audio) finish(false); };
    try {
      const playback = audio.play();
      if (playback && playback.catch) playback.catch(() => { if (currentAudio === audio) finish(false); });
    } catch { finish(false); }
  }

  const i = Number(index);
  const word = exampleText || (Number.isInteger(i) && i >= 0
    ? (words[i]?.[0] || byId('vocab').querySelector(`[data-audio="${i}"] strong`)?.textContent)
    : '');
  const {enabled, voice} = naturalEnglishVoice();
  if (!enabled || !word || typeof window.SpeechSynthesisUtterance !== 'function') {
    recordedFallback();
    return;
  }
  let session;
  function fallback() {
    if (token !== audioRevision || currentSpeech !== session || completed) return;
    clearSpeech(session);
    recordedFallback();
  }
  try {
    // Replace typography-only ellipsis with a natural spoken phrase; use
    // the original textbook words rather than the Chinese definition.
    const utterance = new window.SpeechSynthesisUtterance(spokenEnglish(word));
    if (voice) utterance.voice = voice;
    utterance.lang = voice?.lang || 'en-US';
    utterance.rate = rate;
    utterance.pitch = 1;
    utterance.volume = 1;
    session = {utterance, timer: null};
    currentSpeech = session;
    utterance.onstart = () => {
      if (currentSpeech !== session || token !== audioRevision) return;
      clearTimeout(session.timer);
      session.timer = setTimeout(fallback, 10000);
    };
    utterance.onend = () => {
      if (currentSpeech !== session || token !== audioRevision) return;
      clearSpeech(session, false);
      finish(true);
    };
    utterance.onerror = fallback;
    session.timer = setTimeout(fallback, 4500);
    // Speak in the original tap handler to avoid mobile autoplay restrictions.
    if (speechEngine.paused) speechEngine.resume();
    speechEngine.speak(utterance);
  } catch {
    if (session && currentSpeech === session) clearSpeech(session);
    recordedFallback();
  }
}

function count(stage) {
  let answered = 0;
  for (let number = 0; number < stageSize; number += 1) {
    if (answers.has(`${stage}-${number}`)) answered += 1;
  }
  return answered;
}

function updateProgress() {
  byId('progress').value = answers.size;
  byId('progress-label').textContent = `・已作答 ${answers.size}/${total} 題`;
  for (const stage of stageKeys) {
    nav.querySelector(`[data-stage="${stage}"] .stage-count`).textContent = `${count(stage)}/${stageSize}`;
  }
}

function setQuestionOpen(value) {
  questionOpen = value;
  nav.querySelectorAll('button').forEach(item => {
    item.disabled = value || (item.dataset.stage !== 'vocab' && heard.size < vocabTotal);
  });
}

function openStage(stage) {
  if (questionOpen) return;
  if (heard.size < vocabTotal) stage = 'vocab';
  activeStage = stage;
  stopAudio();
  GameSound.play(stage);
  nav.querySelectorAll('button').forEach(item => {
    if (item.dataset.stage === stage) item.setAttribute('aria-current', 'true');
    else item.removeAttribute('aria-current');
  });
  byId('vocab').hidden = stage !== 'vocab';
  quiz.hidden = stage === 'vocab';
  byId('study-title').textContent = stage === 'vocab' ? '單字點讀' : '聽說讀寫闖關';
  if (stage !== 'vocab') showStage();
  byId('study-title').focus();
}

function showStage() {
  const stage = activeStage;
  const completed = count(stage);
  const heading = element('h2', stages[stage]);
  const status = element('p', `已作答 ${completed}/${stageSize} 題`, 'muted');
  quiz.replaceChildren(heading, status);
  if (completed === stageSize) {
    const correct = [...answers].filter(([key, result]) => key.startsWith(stage + '-') && result.correct).length;
    const stageScore = 100 * correct / stageSize;
    quiz.append(element('p', `得分 ${stageScore}/100 分・答對 ${correct}/${stageSize} 題`, 'answer-result'));
    if (stageScore >= 80) quiz.append(makeRewardLink({kind: rewardKind, id: runId, stage}));
    const next = stageKeys.find(key => count(key) < stageSize);
    if (next) {
      quiz.append(button(`練習${stages[next]}`, 'primary', () => openStage(next)));
      return;
    }
    const score = [...answers.values()].filter(result => result.correct).length;
    quiz.append(element('h3', '四關完成！'));
    quiz.append(element('p', `這次答對 ${score}/${total} 題。`));
    const results = document.createElement('ul');
    for (const key of stageKeys) {
      const right = [...answers].filter(([id, result]) => id.startsWith(key + '-') && result.correct).length;
      const line = element('li', `${stages[key]} ${100 * right / stageSize}/100 分・答對 ${right}/${stageSize} 題`);
      if (key !== stage && 100 * right >= 80 * stageSize) {
        line.append(' ', makeRewardLink({kind: rewardKind, id: runId, stage: key}));
      }
      results.append(line);
    }
    quiz.append(results);
    quiz.append(button('回座號頁', 'primary', exitPractice));
    return;
  }
  const description = {
    listen: '聽完英文後，選出最符合的中文意思。',
    speak: '允許使用麥克風後，朗讀畫面上的英文。網站只儲存辨識文字與作答結果。',
    read: '讀一個短句，選出標示單字在句中的中文意思。',
    write: '根據中文提示，打出英文單字或片語。',
  };
  quiz.append(element('p', description[stage]));
  quiz.append(element('p', `開始作答後，每題限時 ${stageTimeLimits[stage] / 1000} 秒。`, 'muted'));
  const start = button(completed ? '繼續練習' : '開始練習', 'primary', () => showQuestion(stage, completed));
  quiz.append(start);
}

function showQuestion(stage, number) {
  const timeLimit = stageTimeLimits[stage];
  const question = questions[stage][number];
  const [word, meaning, category, sentence] = words[question.i];
  const title = element('h2', `${stages[stage]}・第 ${number + 1}/${stageSize} 題`);
  title.tabIndex = -1;
  const clock = element('span', `${timeLimit / 1000} 秒`, 'clock');
  clock.setAttribute('aria-label', '作答倒數');
  const header = element('div', '', 'quiz-heading');
  header.append(title, clock);
  const prompt = element('p', '', 'prompt');
  const controls = element('div', '', 'controls');
  const status = element('p', '', 'status');
  status.setAttribute('role', 'status');
  quiz.replaceChildren(header, prompt, controls, status);
  title.focus();
  setQuestionOpen(true);

  let started = null;
  let timer;
  let locked = false;
  let recognition;
  let speechStartup;
  let speechSettle;
  const choiceButtons = [];
  let attemptPayload;

  function begin() {
    if (started !== null || locked) return;
    started = performance.now();
    choiceButtons.forEach(item => { item.disabled = false; });
    timer = setInterval(() => {
      const remaining = Math.max(0, Math.ceil((timeLimit - (performance.now() - started)) / 1000));
      clock.textContent = `剩餘 ${remaining} 秒`;
      clock.classList.toggle('urgent', remaining <= 3);
      if (remaining === 0) submit('', true);
    }, 80);
  }

  async function save() {
    status.textContent = '儲存作答中…';
    try {
      const result = await post('/answer', attemptPayload);
      answers.set(`${stage}-${number}`, result);
      GameSound.play(result.unavailable ? 'submit' : result.timeout ? 'timeout' : result.correct ? 'correct' : 'wrong');
      updateProgress();
      const feedback = result.unavailable ? '已記錄為設備跳過。'
        : result.timeout ? `時間到。答案是 ${result.expected}`
          : result.correct ? '答對了！' : `答案是 ${result.expected}`;
      const resultBox = element('p', feedback, 'answer-result');
      resultBox.setAttribute('role', 'status');
      if (stage === 'speak' && result.value) {
        resultBox.append(document.createElement('br'), `辨識結果 ${result.value}`);
      }
      const next = button(number + 1 === stageSize ? '查看本關結果' : '下一題', 'primary', () => {
        if (number + 1 === stageSize) {
          GameSound.play('complete');
          showStage();
        } else showQuestion(stage, number + 1);
      });
      quiz.replaceChildren(header, prompt, resultBox, next);
      setQuestionOpen(false);
      next.focus();
    } catch (error) {
      status.textContent = error.message;
      if (error.practiceReset) {
        const restart = button('重新選座號', 'primary', exitPractice);
        quiz.append(restart);
        restart.focus();
        return;
      }
      const retry = button('重新儲存', 'primary', () => {
        retry.remove();
        save();
      });
      quiz.append(retry);
      retry.focus();
    }
  }

  function submit(value, timedOut = false, unavailable = false) {
    if (locked || (started === null && !unavailable)) return;
    const elapsed = started === null ? 0 : performance.now() - started;
    locked = true;
    clearInterval(timer);
    stopRecognition();
    stopAudio();
    quiz.querySelectorAll('button, input').forEach(item => { item.disabled = true; });
    attemptPayload = {
      run_id: runId,
      kind: stage,
      n: number,
      value,
      elapsed_ms: timedOut ? timeLimit : Math.min(timeLimit, Math.floor(elapsed)),
      timeout: timedOut,
      unavailable,
    };
    save();
  }

  function stopRecognition() {
    clearTimeout(speechStartup);
    clearTimeout(speechSettle);
    const attempt = recognition;
    recognition = null;
    if (!attempt) return;
    attempt.onstart = attempt.onaudiostart = attempt.onsoundstart = attempt.onspeechstart = attempt.onresult = null;
    attempt.onerror = attempt.onnomatch = attempt.onend = null;
    try { attempt.abort(); } catch {}
  }

  if (stage === 'listen' || stage === 'read') {
    const options = element('div', '', 'options');
    question.options.forEach(option => {
      const choice = button(option, 'option', () => submit(option));
      choice.disabled = true;
      choiceButtons.push(choice);
      options.append(choice);
    });
    quiz.insertBefore(options, status);
  }

  if (stage === 'listen') {
    prompt.textContent = '聽到的英文是什麼意思？';
    const playButton = button('播放英文', 'primary', () => {
      status.textContent = '';
      playButton.disabled = true;
      playAudio(question.i, success => {
        if (success) {
          begin();
        } else {
          playButton.disabled = false;
          status.textContent = '無法載入發音，請確認網路後再試一次。';
        }
      });
    });
    controls.append(playButton);
  }

  if (stage === 'read') {
    const [before, emphasis, after] = sentence.split(/[<>]/);
    prompt.lang = 'en';
    prompt.append(before, element('strong', emphasis), after);
    begin();
  }

  if (stage === 'write') {
    prompt.textContent = `${meaning}（${category}）`;
    const form = document.createElement('form');
    form.className = 'controls';
    const input = document.createElement('input');
    input.lang = 'en';
    input.autocomplete = 'off';
    input.setAttribute('autocapitalize', 'none');
    input.setAttribute('aria-label', '英文答案');
    input.spellcheck = false;
    input.maxLength = 150;
    const send = element('button', '送出', 'primary');
    form.append(input, send);
    form.addEventListener('submit', event => {
      event.preventDefault();
      if (input.value.trim()) submit(input.value);
    });
    controls.replaceWith(form);
    begin();
    input.focus();
  }

  if (stage === 'speak') {
    prompt.lang = 'en';
    prompt.append(element('strong', word));
    const Recognition = SpeechInput.Recognition;
    const demo = button('聽示範', 'secondary', () => {
      status.textContent = Recognition ? '正在播放，你也可以直接按「開始朗讀」。' : '正在播放示範。';
      demo.disabled = true;
      playAudio(question.i, success => {
        demo.disabled = false;
        status.textContent = !success ? '裝置無法播放示範語音。'
          : Recognition ? '示範播放完畢，請按「開始朗讀」。' : '示範播放完畢，此瀏覽器不支援語音辨識。';
      });
    });
    const skip = button('設備無法辨識，跳過', 'secondary', () => submit('', false, true));
    const checkMic = button('檢查麥克風', 'secondary', async () => {
      if (locked || recognition || checkMic.disabled) return;
      stopAudio();
      record.disabled = demo.disabled = checkMic.disabled = true;
      status.textContent = '正在檢查麥克風…';
      const message = await SpeechInput.checkMicrophone();
      if (locked || !record.isConnected) return;
      record.disabled = !Recognition;
      demo.disabled = checkMic.disabled = false;
      status.textContent = message;
    });
    const record = button('開始朗讀', 'primary', () => {
      if (!Recognition || locked || recognition) return;
      GameSound.quiet();
      stopAudio();
      status.textContent = '正在開啟麥克風…';
      record.disabled = demo.disabled = checkMic.disabled = true;
      skip.hidden = true;
      let attempt;
      function listening() {
        if (locked || recognition !== attempt || started !== null) return;
        clearTimeout(speechStartup);
        status.textContent = '現在請朗讀。';
        begin();
      }
      function allowRetry(message) {
        if (locked) return;
        stopRecognition();
        clearInterval(timer);
        started = null;
        clock.textContent = `${timeLimit / 1000} 秒`;
        clock.classList.remove('urgent');
        record.disabled = false;
        demo.disabled = checkMic.disabled = false;
        skip.hidden = false;
        status.textContent = message;
      }
      const retryMessage = '沒有收到可辨識的語音，請再朗讀一次。';
      try {
        attempt = SpeechInput.create();
        recognition = attempt;
        attempt.interimResults = false;
        attempt.onstart = () => {
          if (recognition === attempt && started === null) status.textContent = '等待麥克風收音…';
        };
        attempt.onaudiostart = attempt.onsoundstart = attempt.onspeechstart = listening;
        attempt.onresult = event => {
          if (locked || recognition !== attempt) return;
          const transcript = Array.from(event.results || [], result => result[0]?.transcript?.trim())
            .filter(Boolean).join(' ').slice(0, 150);
          if (!transcript) {
            allowRetry(retryMessage);
            return;
          }
          listening();
          submit(transcript);
        };
        attempt.onerror = event => {
          if (recognition !== attempt) return;
          allowRetry(SpeechInput.failure(attempt, event.error));
        };
        attempt.onnomatch = () => {
          if (recognition === attempt) allowRetry(retryMessage);
        };
        attempt.onend = () => {
          if (recognition !== attempt) return;
          clearTimeout(speechStartup);
          speechSettle = setTimeout(() => {
            if (recognition === attempt) allowRetry(retryMessage);
          }, 700);
        };
        speechStartup = setTimeout(() => {
          if (recognition === attempt) allowRetry(SpeechInput.failure(attempt, 'startup'));
        }, 12000);
        attempt.start();
      } catch {
        allowRetry(SpeechInput.failure(attempt, 'start'));
      }
    });
    record.disabled = !Recognition;
    skip.hidden = Boolean(Recognition);
    if (!Recognition) status.textContent = '此瀏覽器不支援語音辨識。你可以改用支援語音辨識的瀏覽器，或將本題記為設備跳過。';
    controls.append(demo, record, checkMic, skip);
  }
}

let startingStage = 'vocab';
const homePractice = byId('home-practice');
homePractice.addEventListener('click', event => {
  const entry = event.target.closest('button[data-stage]');
  if (!entry) return;
  startingStage = entry.dataset.stage;
  GameSound.play(startingStage);
  homePractice.querySelectorAll('button').forEach(item => {
    item.setAttribute('aria-pressed', String(item === entry));
  });
  const name = stages[startingStage] || practiceLinks[startingStage]?.[2] || '單字點讀';
  byId('seat-instructions').textContent = `請選擇座號。進入「${name}」前須完成本課單字點讀。`;
  byId('seats').querySelector('button').focus();
});

function exitPractice() {
  history.replaceState(null, '', lessonPath);
  location.reload();
}

function updateVocabularyProgress() {
  const unlocked = heard.size === vocabTotal;
  vocabProgress.value = heard.size;
  byId('vocab-progress-label').textContent = `已聽完 ${heard.size}／${vocabTotal} 個單字 · ${unlocked ? '本課關卡已解鎖' : '聽完就能解鎖本課關卡'}`;
  byId('vocab').querySelectorAll('[data-audio]').forEach(control => {
    const complete = heard.has(Number(control.dataset.audio));
    control.dataset.heard = String(complete);
    const indicator = control.querySelector('.play-icon');
    indicator.textContent = complete ? '✓ 已聽完' : '▶';
    indicator.setAttribute('aria-hidden', String(!complete));
  });
  setQuestionOpen(questionOpen);
  byId('go-listen').disabled = !unlocked;
  for (const [link, path] of Object.values(practiceLinks)) {
    link.setAttribute('aria-disabled', String(!unlocked));
    if (unlocked) link.href = `${path}?seat=${activeSeat}`;
    else link.removeAttribute('href');
  }
}

function showRun(run, stage) {
  runId = run.run_id;
  activeSeat = run.seat;
  heard.clear();
  for (const index of run.heard) heard.add(index);
  questions = run.questions;
  answers.clear();
  Object.entries(run.answers || {}).forEach(([key, answer]) => answers.set(key, answer));
  const seatButton = byId('seats').querySelector(`button[value="${run.seat}"]`);
  byId('seat-label').textContent = seatButton?.dataset.studyLabel || `${run.seat} 號同學`;
  byId('study-weekly-link').href = `/weekly/${run.seat}`;
  byId('sign-in').hidden = true;
  byId('study').hidden = false;
  updateProgress();
  updateVocabularyProgress();
  if (practiceLinks[stage] && heard.size === vocabTotal) {
    location.assign(practiceLinks[stage][0].href);
    return;
  }
  openStage(stageKeys.includes(stage) ? stage : 'vocab');
}

byId('seats').addEventListener('click', async event => {
  const seatButton = event.target.closest('button');
  if (!seatButton) return;
  const buttons = byId('seats').querySelectorAll('button');
  const entries = homePractice.querySelectorAll('button');
  const status = byId('sign-in-status');
  buttons.forEach(item => { item.disabled = true; });
  entries.forEach(item => { item.disabled = true; });
  status.textContent = '正在準備本次練習…';
  try {
    const run = await post('/login', { seat: Number(seatButton.value), lesson });
    history.replaceState(null, '', lessonPath);
    showRun(run, startingStage);
  } catch (error) {
    status.textContent = error.message;
    buttons.forEach(item => { item.disabled = false; });
    entries.forEach(item => { item.disabled = false; });
  }
});

setupVoiceChoice();

byId('vocab').addEventListener('click', event => {
  const control = event.target.closest('[data-audio], [data-example-audio]');
  if (!control) return;
  const isExample = 'exampleAudio' in control.dataset;
  const text = isExample ? control.closest('.word-entry').querySelector('.word-example').textContent.trim() : '';
  const status = byId('vocab-status');
  status.textContent = '';
  const currentRun = runId;
  const index = Number(control.dataset.audio);
  playAudio(isExample ? control.dataset.exampleAudio : index, async success => {
    if (!success) {
      status.textContent = '無法載入發音，請確認網路後再試一次。';
      return;
    }
    if (isExample || heard.has(index)) return;
    try {
      await post('/vocabulary/listened', {run_id: currentRun, index});
      if (runId !== currentRun) return;
      heard.add(index);
      updateVocabularyProgress();
    } catch (error) {
      status.textContent = error.practiceReset ? error.message : '這個單字的進度尚未儲存，請再播放一次。';
    }
  }, text);
});

nav.addEventListener('click', event => {
  const item = event.target.closest('[data-stage]');
  if (item) openStage(item.dataset.stage);
});

byId('go-listen').addEventListener('click', () => openStage('listen'));
byId('exit-study').addEventListener('click', exitPractice);


// Restore the exact saved attempt when returning from the reward game.
// This works even if the phone discarded the original practice page.
(async function restoreRewardPractice() {
  const params = new URLSearchParams(location.hash.slice(1));
  const resume = params.get('resume');
  if (!resume || !/^[A-Za-z0-9_-]{32}$/.test(resume)) return;
  const controls = [...byId('seats').querySelectorAll('button'), ...homePractice.querySelectorAll('button')];
  const status = byId('sign-in-status');
  controls.forEach(control => { control.disabled = true; });
  status.textContent = '正在恢復原本的練習…';
  try {
    const run = await post('/resume', {run_id: resume, lesson});
    const stage = stageKeys.includes(params.get('stage')) ? params.get('stage') : 'vocab';
    showRun(run, stage);
    status.textContent = '';
  } catch (error) {
    status.textContent = error.practiceReset ? error.message : '無法恢復練習。請檢查連線後重試，或重新選座號。';
    if (!error.practiceReset) status.append(' ', button('重試', 'secondary', restoreRewardPractice));
  } finally {
    controls.forEach(control => { control.disabled = false; });
  }
})();
