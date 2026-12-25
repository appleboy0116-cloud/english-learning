'use strict';

const byId = id => document.getElementById(id);
const intro = byId('exam-intro');
const form = byId('exam-start');
const seatPicker = byId('exam-seat');
const panel = byId('exam-question');
const progress = byId('exam-progress');
const count = byId('exam-count');
const clock = byId('exam-clock');
const status = byId('exam-status');
const {examKind, lesson} = document.querySelector('main').dataset;
const lessonPath = '/lesson/' + lesson;
const examPath = (lesson === '6' ? lessonPath : '') + '/' + examKind;
const rewardKind = lesson === '6' ? examKind + '6' : examKind;
const storageKey = 'lesson' + lesson + '-' + examKind + '-exam';
const points = 100 / count.max;
let examId;
let snapshot;
let deadline = 0;
let busy = false;
let checkingExpiry = false;
let audio;
let recognition;
let cancelSpeaking;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(text, action, className = 'secondary') {
  const node = element('button', text, className);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

function storeExam(data) {
  try {
    if (data) sessionStorage.setItem(storageKey, JSON.stringify({ id: data.id, seat: data.seat }));
    else sessionStorage.removeItem(storageKey);
  } catch {}
}

function stopMedia() {
  if (audio) {
    const current = audio;
    audio = null;
    current.onended = current.onerror = null;
    current.pause();
    current.removeAttribute('src');
    current.load();
  }
  if (cancelSpeaking) {
    const cancel = cancelSpeaking;
    cancelSpeaking = null;
    cancel();
  }
  if (recognition) {
    const current = recognition;
    recognition = null;
    current.onresult = current.onerror = current.onend = current.onstart =
      current.onaudiostart = current.onspeechend = current.onnomatch = null;
    try { current.abort(); } catch {}
  }
}

async function request(path, payload) {
  const sentAt = Date.now();
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal: typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function' ? AbortSignal.timeout(10000) : undefined,
  });
  if (response.status === 403 && (await response.json()).error === 'vocabulary_required') {
    const error = Error('請先聽完 Lesson ' + lesson + ' 的單字表。');
    error.vocabularyRequired = true;
    throw error;
  }
  if (response.status === 404 || response.status === 410) return null;
  if (!response.ok) throw Error('連線失敗，請再試一次。');
  const data = await response.json();
  data.receivedDeadline = data.remaining_ms == null ? null : Math.floor((sentAt + Date.now()) / 2) + data.remaining_ms;
  return data;
}

function render(data) {
  stopMedia();
  panel.replaceChildren();
  status.replaceChildren();
  snapshot = data;
  checkingExpiry = false;
  intro.hidden = Boolean(data);
  progress.hidden = !data || data.done;
  if (!data) {
    examId = null;
    storeExam(null);
    return;
  }
  seatPicker.value = String(data.seat);
  if (data.done) {
    storeExam(null);
    const title = element('h2', data.expired ? '時間到，已結算' : '測驗完成');
    title.tabIndex = -1;
    const metrics = data.metrics;
    const score = element('p', '得分 ' + metrics.score + '/100 分・答對 ' + metrics.correct + '/' + count.max +
      ' 題・已作答 ' + metrics.answered + ' 題', 'answer-result');
    const review = element('details');
    const list = element('ol', '', 'mixed-review');
    for (const item of data.details) {
      const row = element('li');
      row.append(
        element('strong', item.title + '・' + (item.correct ? '答對' : item.value ? '答錯' : '未作答')),
        element('div', item.prompt),
        element('div', '你的答案 ' + (item.value || '—')),
        element('div', '參考答案 ' + item.expected),
      );
      list.append(row);
    }
    review.append(element('summary', '查看逐題結果'), list);
    panel.append(title, score);
    if (metrics.score >= 80 && examId) panel.append(makeRewardLink({kind: rewardKind, id: examId, stage: 'all'}));
    panel.append(review, button('再測一次', () => {
      history.replaceState(null, '', location.pathname + location.search);
      render(null);
      seatPicker.focus();
    }, 'primary'));
    title.focus();
    return;
  }
  deadline = data.receivedDeadline;
  count.value = data.index;
  byId('exam-position').textContent = data.seat + ' 號・第 ' + (data.index + 1) + '/' + count.max + ' 題';
  const q = data.question;
  const heading = element('h2', q.title + '・' + points + ' 分');
  heading.tabIndex = -1;
  const prompt = element('p', '', 'prompt');
  if (q.lang) prompt.lang = q.lang;
  if (q.kind === 'read') {
    const [before, keyword, after] = q.prompt.split(/[<>]/);
    prompt.append(before, element('strong', keyword), after);
  } else {
    prompt.textContent = q.prompt;
  }
  panel.append(heading, prompt);
  if (q.hint) panel.append(element('p', '提示　' + q.hint, 'muted'));
  if (q.options) showChoices(q);
  else if (q.kind === 'speak') showSpeaking();
  else if (q.parts) showOrdering(q.parts);
  else showText();
  heading.focus();
}

function showChoices(q) {
  const choices = element('div', '', 'options');
  for (const option of q.options) {
    const choice = button(option, () => submit(option), 'option');
    choice.disabled = q.kind === 'listen';
    choices.append(choice);
  }
  if (q.kind === 'listen') {
    const player = button('播放英文', () => {
      GameSound.quiet();
      stopMedia();
      status.textContent = '';
      player.disabled = true;
      audio = new Audio((lesson === '6' ? lessonPath + '/audio/' : '/static/audio/') + q.audio + '.mp3');
      audio.onended = () => {
        if (!player.isConnected || busy) return;
        player.disabled = false;
        for (const choice of choices.children) choice.disabled = false;
      };
      audio.onerror = () => {
        if (!player.isConnected || busy) return;
        player.disabled = false;
        status.textContent = '無法播放，請確認網路後再試一次。';
      };
      audio.play().catch(audio.onerror);
    }, 'primary');
    panel.append(player);
  }
  panel.append(choices);
}

function showText() {
  const answerForm = element('form', '', 'controls');
  const input = element('input');
  input.required = true;
  input.maxLength = 250;
  input.lang = 'en';
  input.autocomplete = 'off';
  input.spellcheck = false;
  input.setAttribute('autocapitalize', 'off');
  input.setAttribute('aria-label', '英文答案');
  answerForm.append(input, element('button', '送出答案', 'primary'));
  answerForm.addEventListener('submit', event => {
    event.preventDefault();
    if (input.value.trim()) submit(input.value.trim());
  });
  panel.append(answerForm);
}

function showOrdering(parts) {
  const selected = [];
  const output = element('p', '', 'mixed-order');
  output.lang = 'en';
  output.setAttribute('aria-live', 'polite');
  const choices = element('div', '', 'controls');
  const undo = button('移除最後一詞', () => {
    selected.pop();
    refresh();
  });
  const send = button('送出答案', () => submit(output.textContent), 'primary');
  function refresh() {
    output.textContent = selected.map(index => parts[index]).join(' ');
    for (const [index, choice] of Array.from(choices.children).entries()) choice.disabled = selected.includes(index);
    undo.disabled = !selected.length;
    send.disabled = selected.length !== parts.length;
  }
  parts.forEach((part, index) => {
    const choice = button(part, () => {
      selected.push(index);
      refresh();
    });
    choice.lang = 'en';
    choices.append(choice);
  });
  const actions = element('div', '', 'controls');
  actions.append(send, undo);
  panel.append(output, choices, actions);
  refresh();
}

function showSpeaking() {
  const Recognition = SpeechInput.Recognition;
  const hint = element('p', '按「開始朗讀」後，等畫面顯示「現在請朗讀」再說英文。', 'muted');
  hint.setAttribute('aria-live', 'polite');
  const preview = element('p', '', 'answer-result');
  preview.hidden = true;
  preview.setAttribute('aria-live', 'polite');
  let captured = '';
  let active = null;
  let listening = false;
  let stopping = false;
  let startupTimer, listenTimer, settleTimer;
  let generation = 0;

  function current(attempt) {
    return active === attempt && recognition === attempt && record.isConnected && !busy;
  }

  function clearTimers() {
    clearTimeout(startupTimer);
    clearTimeout(listenTimer);
    clearTimeout(settleTimer);
  }

  function release(attempt) {
    clearTimers();
    if (!attempt) return;
    attempt.onresult = attempt.onerror = attempt.onend = attempt.onstart =
      attempt.onaudiostart = attempt.onsoundstart = attempt.onspeechstart = attempt.onspeechend = attempt.onnomatch = null;
    if (recognition === attempt) recognition = null;
    if (active === attempt) active = null;
    try { attempt.abort(); } catch {}
    listening = stopping = false;
  }

  function resetControls() {
    record.textContent = '重新朗讀';
    record.disabled = !Recognition;
    checkMic.disabled = false;
    finishReading.hidden = true;
    finishReading.disabled = false;
    send.hidden = !captured;
    skip.hidden = false;
  }

  function retry(message, preserve = false) {
    if (!record.isConnected || busy) return;
    release(active);
    cancelSpeaking = null;
    if (!preserve) {
      captured = '';
      preview.hidden = true;
      preview.textContent = '';
    }
    resetControls();
    status.textContent = message;
  }

  function useCaptured(attempt, message) {
    if (!current(attempt)) return;
    retry(message, Boolean(captured));
  }

  function accept(attempt, transcript) {
    if (!current(attempt) || !transcript) return;
    captured = transcript.trim().slice(0, 250);
    if (!captured) return;
    release(attempt);
    cancelSpeaking = null;
    submit(captured);
  }

  function requestStop(attempt) {
    if (!current(attempt) || stopping) return;
    stopping = true;
    clearTimeout(listenTimer);
    clearTimeout(startupTimer);
    finishReading.disabled = true;
    status.textContent = '正在辨識，請稍候…';
    // Some mobile engines never emit a terminal event. Keep any recognized
    // interim text available for explicit submission instead of locking the question.
    settleTimer = setTimeout(() => useCaptured(attempt, captured
      ? '已收到語音辨識文字，請確認後送出或重新朗讀。'
      : '尚未收到語音，請再試一次。'), 3500);
    try { attempt.stop(); } catch {
      useCaptured(attempt, captured ? '請確認辨識結果後送出。' : '無法完成辨識，請重新朗讀。');
    }
  }

  const skip = button('設備無法辨識，跳過', () => submit(''));
  const send = button('送出辨識結果', () => {
    if (!active && captured) submit(captured);
  }, 'primary');
  send.hidden = true;
  const finishReading = button('朗讀完成，開始辨識', () => {
    if (active) requestStop(active);
  });
  finishReading.hidden = true;

  const checkMic = button('檢查麥克風', async () => {
    if (busy || active || checkMic.disabled) return;
    stopMedia();
    record.disabled = checkMic.disabled = true;
    status.textContent = '正在檢查麥克風…';
    const message = await SpeechInput.checkMicrophone();
    if (!record.isConnected || busy) return;
    record.disabled = !Recognition;
    checkMic.disabled = false;
    status.textContent = message;
  });

  const record = button('開始朗讀', () => {
    if (!Recognition || busy || active) return;
    GameSound.quiet();
    stopMedia();
    const version = ++generation;
    captured = '';
    preview.hidden = true;
    preview.textContent = '';
    send.hidden = true;
    finishReading.hidden = true;
    record.disabled = checkMic.disabled = true;
    status.textContent = '正在開啟麥克風…';
    let attempt;
    function ready() {
      if (!current(attempt) || listening || stopping) return;
      listening = true;
      clearTimeout(startupTimer);
      finishReading.hidden = false;
      finishReading.disabled = false;
      status.textContent = '現在請朗讀，說完可按「朗讀完成」。';
      listenTimer = setTimeout(() => requestStop(attempt), 10000);
    }
    try {
      attempt = SpeechInput.create();
      active = recognition = attempt;
      cancelSpeaking = () => {
        ++generation;
        release(attempt);
      };
      attempt.continuous = false;
      attempt.interimResults = true;
      attempt.maxAlternatives = 1;
      attempt.onstart = () => {
        if (current(attempt) && !listening) status.textContent = '等待麥克風收音…';
      };
      attempt.onaudiostart = attempt.onsoundstart = attempt.onspeechstart = ready;
      attempt.onresult = event => {
        if (!current(attempt) || generation !== version) return;
        // Read the full list: Android and Safari can send multiple segments,
        // replace partial hypotheses, or return a result without a start event.
        let words = [];
        let final = true;
        for (let i = 0; i < (event.results?.length || 0); i++) {
          const result = event.results[i];
          const text = result?.[0]?.transcript?.trim();
          if (text) words.push(text);
          if (result?.isFinal === false) final = false;
        }
        const value = words.join(' ').trim().slice(0, 250);
        if (!value) return;
        captured = value;
        preview.hidden = false;
        preview.textContent = '辨識結果：' + captured;
        if (final) {
          accept(attempt, captured);
          return;
        }
        if (!stopping) {
          ready();
          status.textContent = '已收到語音，說完可按「朗讀完成」。';
        }
      };
      attempt.onerror = event => {
        if (!current(attempt)) return;
        const message = SpeechInput.failure(attempt, event.error);
        useCaptured(attempt, captured ? message + ' 可以送出已辨識的文字，或重新朗讀。' : message);
      };
      attempt.onnomatch = () => useCaptured(attempt, '未取得完整辨識結果，請重新朗讀或確認已辨識文字。');
      attempt.onend = () => {
        if (!current(attempt)) return;
        clearTimeout(startupTimer);
        clearTimeout(listenTimer);
        clearTimeout(settleTimer);
        // Let a late final result arrive before releasing the recognizer.
        settleTimer = setTimeout(() => useCaptured(attempt, captured
          ? '已收到辨識文字，請送出或重新朗讀。'
          : '未收到語音，請確認麥克風與辨識服務後再試。'), 1500);
      };
      startupTimer = setTimeout(() => useCaptured(attempt,
        SpeechInput.failure(attempt, 'startup')), 12000);
      // Start directly in the tap event to preserve mobile user activation.
      attempt.start();
    } catch {
      retry(SpeechInput.failure(attempt, 'start'));
    }
  }, 'primary');
  record.disabled = !Recognition;
  if (!Recognition) {
    hint.textContent = '請在 Chrome（Android）或 Safari（iPhone）的一般網頁分頁開啟，使用英文語音辨識。';
    status.textContent = '瀏覽器不支援語音辨識；可先跳過本題。';
  }
  const controls = element('div', '', 'controls');
  controls.append(record, finishReading, send, checkMic, skip);
  panel.append(hint, preview, controls);
}

async function update(payload, retry) {
  if (busy) return;
  busy = true;
  form.querySelector('button').disabled = true;
  stopMedia();
  panel.querySelectorAll('button, input').forEach(control => { control.disabled = true; });
  status.textContent = '讀取中…';
  try {
    const data = await request(examPath + (payload.seat ? '/start' : '/state'), payload);
    if (data?.id) {
      history.replaceState(null, '', location.pathname + location.search);
      examId = data.id;
      storeExam(data);
    }
    render(data);
    if (data?.done) GameSound.play(data.expired ? 'timeout' : 'complete');
    else if (data && payload.seat) GameSound.play('select');
    else if (data && 'index' in payload && data.index > payload.index) GameSound.play('submit');
    if (!data) status.textContent = '測驗已失效，請重新開始。';
  } catch (error) {
    if (error.vocabularyRequired) {
      const link = element('a', '前往 Lesson ' + lesson + ' 單字表', 'text-link');
      link.href = lessonPath;
      status.replaceChildren(error.message, ' ', link);
    } else {
      status.textContent = '連線失敗。已儲存的答案會保留。';
      if (retry) status.append(' ', button('重試', () => update(payload, true)));
    }
  } finally {
    busy = false;
    form.querySelector('button').disabled = false;
  }
}

function submit(value) {
  if (!snapshot || snapshot.done || busy) return;
  if (deadline !== null && Date.now() >= deadline) {
    tick();
    return;
  }
  update({ id: examId, index: snapshot.index, value }, true);
}

function tick() {
  if (!snapshot || snapshot.done || deadline === null) return;
  const seconds = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
  clock.textContent = [Math.floor(seconds / 60), seconds % 60].map(part => String(part).padStart(2, '0')).join(':');
  clock.classList.toggle('urgent', seconds <= 60);
  if (!seconds && !checkingExpiry && !busy) {
    checkingExpiry = true;
    update({ id: examId }, true);
  }
}

form.addEventListener('submit', event => {
  event.preventDefault();
  if (seatPicker.value) update({ seat: Number(seatPicker.value) }, false);
});
try {
  const saved = JSON.parse(sessionStorage.getItem(storageKey));
  if (saved && (!seatPicker.value || Number(seatPicker.value) === saved.seat)) examId = saved.id;
} catch {}
const rewardResume = new URLSearchParams(location.hash.slice(1)).get('resume');
if (rewardResume && /^[A-Za-z0-9_-]{32}$/.test(rewardResume)) examId = rewardResume;
if (examId) update({ id: examId }, true);
setInterval(tick, 150);
