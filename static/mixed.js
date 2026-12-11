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
const examKind = document.querySelector('main').dataset.examKind || 'mixed';
const storageKey = 'lesson5-' + examKind + '-exam';
const points = 100 / count.max;
let examId;
let snapshot;
let deadline = 0;
let busy = false;
let checkingExpiry = false;
let audio;
let recognition;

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
    audio.onended = audio.onerror = null;
    audio.pause();
    audio = null;
  }
  if (recognition) {
    recognition.onresult = recognition.onerror = recognition.onend = recognition.onstart = null;
    try { recognition.abort(); } catch {}
    recognition = null;
  }
}

async function request(path, payload) {
  const sentAt = Date.now();
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(10000),
  });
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
    if (metrics.score >= 80 && examId) panel.append(makeRewardLink({kind: examKind, id: examId, stage: 'all'}));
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
      audio = new Audio('/static/audio/' + q.audio + '.mp3');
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
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const skip = button('設備無法辨識，跳過', () => submit(''));
  const record = button('開始朗讀', () => {
    GameSound.quiet();
    stopMedia();
    record.disabled = true;
    status.textContent = '正在開啟麥克風…';
    function retry() {
      if (!record.isConnected || busy) return;
      record.disabled = false;
      status.textContent = '沒有收到可辨識的語音，請檢查麥克風後重試。';
    }
    try {
      recognition = new Recognition();
      recognition.lang = 'en-US';
      recognition.onstart = () => { status.textContent = '請朗讀畫面上的英文。'; };
      recognition.onresult = event => submit(event.results[0][0].transcript.trim().slice(0, 250));
      recognition.onerror = recognition.onend = retry;
      recognition.start();
    } catch { retry(); }
  }, 'primary');
  record.hidden = !Recognition;
  if (!Recognition) status.textContent = '此瀏覽器不支援語音辨識。';
  const controls = element('div', '', 'controls');
  controls.append(record, skip);
  panel.append(controls);
}

async function update(payload, retry) {
  if (busy) return;
  busy = true;
  form.querySelector('button').disabled = true;
  stopMedia();
  panel.querySelectorAll('button, input').forEach(control => { control.disabled = true; });
  status.textContent = '讀取中…';
  try {
    const data = await request('/' + examKind + (payload.seat ? '/start' : '/state'), payload);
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
  } catch {
    status.textContent = '連線失敗。已儲存的答案會保留。';
    if (retry) status.append(' ', button('重試', () => update(payload, true)));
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
