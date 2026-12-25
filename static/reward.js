'use strict';

const byId = id => document.getElementById(id);
const game = document.querySelector('.mole-game');
const holes = [...document.querySelectorAll('.mole-hole')];
const board = document.querySelector('.mole-board');
const hammer = byId('mole-hammer');
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
const status = byId('mole-status');
const startButton = byId('mole-start');
const duration = Number(game.dataset.duration);
const goal = Number(game.dataset.goal);
const ticketGoal = Number(game.dataset.ticketGoal);
const attempt = Object.fromEntries(new URLSearchParams(location.hash.slice(1)));
const pending = new Set();
let state;
let startAt;
let activeTurn = -1;
let tick;
let ending = false;
let swing;
const hitTurns = new Set();
const usedTurns = new Set();
let confirmedScore = 0;

async function play(action, details) {
  const before = performance.now();
  const response = await fetch('/reward/play', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({...details, action}),
    signal: AbortSignal.timeout(3500),
  });
  const data = await response.json();
  if (!response.ok) throw Error(data.error || '遊戲連線失敗，請再試。');
  return {data, midpoint: (before + performance.now()) / 2};
}

function showTurn(turn) {
  activeTurn = turn;
  holes.forEach((hole, index) => {
    const up = turn >= 0 && index === state.positions[turn] && !usedTurns.has(turn);
    hole.classList.toggle('is-up', up);
    const hint = up ? '，地鼠出現' : hole.classList.contains('is-hit') ? '，地鼠暈倒' : '';
    hole.setAttribute('aria-label', (index + 1) + ' 號洞' + hint);
    hole.disabled = turn < 0;
  });
}

function drawScore() {
  byId('mole-score').textContent = Math.max(confirmedScore, hitTurns.size);
}

function showAward(ticketStatus) {
  const notice = byId('mole-award');
  if (!notice) return;
  const labels = {
    issued: '🎉 已達 ' + goal + ' 分！兌獎券已發放並存入紀錄。',
    already_issued: '已達標！本區塊已有兌獎券，不重複發放。',
    redeemed: '已達標！本區塊的兌獎券已核銷。',
    pending: '已達標！正在確認兌獎券，結算時將再次檢查。',
  };
  if (labels[ticketStatus]) {
    notice.textContent = labels[ticketStatus];
    notice.hidden = false;
  }
}

function swingHammer(hole, event) {
  const rect = holes[hole].getBoundingClientRect();
  const x = event?.detail ? event.clientX : rect.left + rect.width / 2;
  const y = event?.detail ? event.clientY : rect.top + rect.height / 2;
  hammer.style.left = x + 'px';
  hammer.style.top = y + 'px';
  if (swing) swing.cancel();
  hammer.hidden = false;
  board.classList.add('is-swinging');
  const poses = reducedMotion.matches
    ? [{opacity: 1}, {opacity: 1}]
    : [{transform: 'rotate(-36deg)'}, {transform: 'rotate(12deg)', offset: .35}, {opacity: 0, transform: 'rotate(0deg)'}];
  swing = hammer.animate(poses, {duration: 230, easing: 'ease-out'});
  swing.onfinish = () => {
    hammer.hidden = true;
    board.classList.remove('is-swinging');
  };
}

function hit(hole, event) {
  if (!state || ending || activeTurn < 0) return;
  const elapsed = performance.now() - startAt;
  if (elapsed >= duration) return;
  swingHammer(hole, event);
  const currentTurn = Math.floor(elapsed / state.step_ms);
  if (currentTurn !== activeTurn ||
      state.positions[activeTurn] !== hole || usedTurns.has(activeTurn)) {
    GameSound.play('miss');
    return;
  }
  GameSound.play('hit');
  const turn = activeTurn;
  usedTurns.add(turn);
  const target = holes[hole];
  target.classList.add('is-hit');
  showTurn(turn);
  setTimeout(() => {
    target.classList.remove('is-hit');
    if (!target.classList.contains('is-up')) target.setAttribute('aria-label', (hole + 1) + ' 號洞');
  }, 420);
  const request = play('hit', {game_id: state.game_id, turn, hole})
    .then(({data}) => {
      if (data.accepted) hitTurns.add(turn);
      if (Number.isInteger(data.score)) confirmedScore = Math.max(confirmedScore, data.score);
      drawScore();
      if (data.score >= goal) showAward(data.ticket_status);
    })
    .catch(() => { if (!ending) status.textContent = '連線不穩，請繼續挑戰。'; })
    .finally(() => pending.delete(request));
  pending.add(request);
}

function renderResult(data) {
  endBoard();
  GameSound.play(data.earned ? 'ticket' : 'complete');
  byId('mole-stage').textContent = data.stage;
  byId('mole-clock').textContent = '0 秒';
  byId('mole-score').textContent = data.score;
  byId('mole-award').hidden = true;
  const result = byId('mole-result');
  const title = byId('mole-result-title');
  const messages = {
    issued: '恭喜！已取得本關兌獎券',
    already_issued: '挑戰達標！本區塊已有一張券，不重複發放',
    redeemed: '挑戰達標！本區塊的券已兌換並核銷',
    pending: '挑戰達標，發券尚待確認，請重新結算',
    below_goal: '挑戰結束，這次擊中 ' + data.score + ' 次',
  };
  title.textContent = messages[data.ticket_status] || (data.earned ? messages.issued :
    data.score >= goal ? messages.already_issued : messages.below_goal);
  const progress = '可用 ' + data.ticket_count + ' 張券。';
  const ticketsReady = data.count >= ticketGoal && data.has_mixed;
  const message = ticketsReady && data.numbers_ready
    ? progress + ' 可以找老師兌換小禮物。'
    : progress + (ticketsReady ? '' : data.has_mixed ? '還差 ' + (ticketGoal - data.count) + ' 張不同區塊的券。'
      : '兌換需要集滿 ' + ticketGoal + ' 張，且包含「綜合測驗」券。')
      + (data.numbers_ready ? '' : ' 數字單元也須通過 5 次。');
  byId('mole-tickets').textContent = message;
  byId('mole-stages').textContent = data.stages.length ? data.stages.join('、') : '';
  result.hidden = false;
  startButton.hidden = data.ticket_status !== 'pending';
  startButton.disabled = false;
  if (!startButton.hidden) startButton.textContent = '重新確認兌獎券';
  status.textContent = '';
  title.focus();
}

function endBoard() {
  ending = true;
  clearInterval(tick);
  showTurn(-1);
}

async function finish() {
  endBoard();
  status.textContent = '正在結算…';
  await Promise.allSettled(pending);
  try {
    const {data} = await play('finish', {game_id: state.game_id});
    if (data.wait_ms) {
      setTimeout(finish, data.wait_ms);
      return;
    }
    renderResult(data);
  } catch (error) {
    status.textContent = error.message;
    startButton.textContent = '重新結算';
    startButton.disabled = false;
    startButton.hidden = false;
  }
}

function updateBoard() {
  const elapsed = performance.now() - startAt;
  byId('mole-clock').textContent = Math.max(0, Math.min(duration / 1000, Math.ceil((duration - elapsed) / 1000))) + ' 秒';
  if (elapsed < 0) return;
  if (elapsed >= duration) {
    finish();
    return;
  }
  if (status.textContent === '準備開始…') {
    status.textContent = '';
    GameSound.play('select');
  }
  const turn = Math.floor(elapsed / state.step_ms);
  if (turn !== activeTurn) showTurn(turn);
}

startButton.addEventListener('click', async () => {
  startButton.disabled = true;
  if (ending && state) {
    finish();
    return;
  }
  status.textContent = '正在確認闖關成績…';
  try {
    const {data, midpoint} = await play('start', attempt);
    startButton.hidden = true;
    if (data.done) {
      renderResult(data);
      return;
    }
    state = data;
    data.hit_turns.forEach(turn => {hitTurns.add(turn);usedTurns.add(turn)});
    confirmedScore = hitTurns.size;
    if (confirmedScore >= goal) showAward(data.ticket_status);
    startAt = midpoint + data.start_in_ms;
    byId('mole-stage').textContent = data.stage + '・擊中 ' + goal + ' 次可獲得一張兌獎券';
    status.textContent = '準備開始…';
    drawScore();
    tick = setInterval(updateBoard, 35);
    updateBoard();
  } catch (error) {
    status.textContent = error.message;
    startButton.disabled = false;
  }
});

holes.forEach((hole, index) => hole.addEventListener('click', event => hit(index, event)));
document.addEventListener('keydown', event => {
  if (!event.repeat && /^[1-9]$/.test(event.key)) hit(Number(event.key) - 1);
});
// Use an ordinary same-tab link: mobile browsers may refuse window.close().
const returnPaths = {skills: '/lesson/5', skills6: '/lesson/6', sentences: '/static/sentences.html', sentences6: '/lesson/6/sentences', mixed: '/mixed', random: '/random', mixed6: '/lesson/6/mixed', random6: '/lesson/6/random'};
const returnPath = Object.prototype.hasOwnProperty.call(returnPaths, attempt.kind) ? returnPaths[attempt.kind] : '/lesson/5';
const returnParams = new URLSearchParams();
if (/^[A-Za-z0-9_-]{32}$/.test(attempt.id || '') && Object.prototype.hasOwnProperty.call(returnPaths, attempt.kind)) {
  returnParams.set('resume', attempt.id);
  if (['skills', 'skills6'].includes(attempt.kind) && ['listen', 'speak', 'read', 'write'].includes(attempt.stage)) {
    returnParams.set('stage', attempt.stage);
  } else if (['sentences', 'sentences6'].includes(attempt.kind) && /^[0-4]$/.test(attempt.stage || '')) {
    returnParams.set('stage', attempt.stage);
  }
}
const seatQuery = /^(?:[1-9]|1[0-3])$/.test(attempt.seat || '') && ['sentences', 'sentences6'].includes(attempt.kind)
  ? '?seat=' + attempt.seat : '';
byId('mole-close').href = returnPath + seatQuery + (returnParams.toString() ? '#' + returnParams.toString() : '');
if (!attempt.id) {
  startButton.disabled = true;
  status.textContent = '請從達到 80 分的關卡結果開啟打地鼠。';
}
