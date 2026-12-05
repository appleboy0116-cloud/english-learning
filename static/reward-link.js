'use strict';

function makeRewardLink(attempt) {
  const link = document.createElement('a');
  link.href = '/reward#' + new URLSearchParams(attempt);
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.className = 'reward-link';
  link.textContent = '解鎖獎勵・玩打地鼠';
  return link;
}
