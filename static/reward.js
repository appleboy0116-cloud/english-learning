'use strict';

const byId = id => document.getElementById(id);
const game = document.querySelector('.mole-game');
const holes = [...document.querySelectorAll('.mole-hole')];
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
const hitTurns = new Set();
const usedTurns = new Set();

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
    hole.classList.toggle('is-hit', turn >= 0 && index === state.positions[turn] && usedTurns.has(turn));
    hole.setAttribute('aria-label', (index + 1) + ' 號洞' + (up ? '，地鼠出現' : ''));
    hole.disabled = turn < 0;
  });
}

function drawScore() {
  byId('mole-score').textContent = hitTurns.size;
}

function hit(hole) {
  if (!state || ending || activeTurn < 0) return;
  const currentTurn = Math.floor((performance.now() - startAt) / state.step_ms);
  if (currentTurn !== activeTurn || performance.now() - startAt >= duration ||
      state.positions[activeTurn] !== hole || usedTurns.has(activeTurn)) return;
  const turn = activeTurn;
  usedTurns.add(turn);
  showTurn(turn);
  const request = play('hit', {game_id: state.game_id, turn, hole})
    .then(({data}) => {
      if (data.accepted) {
        hitTurns.add(turn);
        drawScore();
      }
    })
    .catch(() => { if (!ending) status.textContent = '連線不穩，請繼續挑戰。'; })
    .finally(() => pending.delete(request));
  pending.add(request);
}

function renderResult(data) {
  endBoard();
  byId('mole-stage').textContent = data.stage;
  byId('mole-clock').textContent = '0 秒';
  byId('mole-score').textContent = data.score;
  const result = byId('mole-result');
  const title = byId('mole-result-title');
  title.textContent = data.earned ? '恭喜！獲得一張兌獎券' : '挑戰結束，這次擊中 ' + data.score + ' 次';
  const progress = '可用 ' + data.ticket_count + ' 張券，來自 ' + data.count + ' 個不同關卡。';
  const message = data.count >= ticketGoal
    ? progress + ' 可以找老師兌換小禮物。'
    : progress + ' 再集 ' + (ticketGoal - data.count) + ' 個關卡就能兌換。';
  byId('mole-tickets').textContent = message;
  byId('mole-stages').textContent = data.stages.length ? data.stages.join('、') : '';
  result.hidden = false;
  startButton.hidden = true;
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
  if (status.textContent === '準備開始…') status.textContent = '';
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
    byId('mole-close').hidden = false;
    if (data.done) {
      renderResult(data);
      return;
    }
    state = data;
    data.hit_turns.forEach(turn => {hitTurns.add(turn);usedTurns.add(turn)});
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

holes.forEach((hole, index) => hole.addEventListener('click', () => hit(index)));
document.addEventListener('keydown', event => {
  if (!event.repeat && /^[1-9]$/.test(event.key)) hit(Number(event.key) - 1);
});
byId('mole-close').addEventListener('click', () => {
  window.close();
  status.textContent = '請切回原本的闖關分頁。';
});
if (!attempt.id) {
  startButton.disabled = true;
  status.textContent = '請從達到 80 分的關卡結果開啟打地鼠。';
}
