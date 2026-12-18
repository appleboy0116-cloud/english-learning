'use strict';

const SpeechInput = (() => {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  let localReady = false;
  let microphoneReady = false;
  if (Recognition && 'processLocally' in Recognition.prototype && typeof Recognition.available === 'function') {
    Promise.resolve().then(() => Recognition.available({ langs: ['en-US'], processLocally: true }))
      .then(result => { localReady = result === 'available'; }).catch(() => {});
  }

  function create() {
    const attempt = new Recognition();
    attempt.lang = 'en-US';
    if (localReady) attempt.processLocally = true;
    return attempt;
  }

  function failure(attempt, error) {
    if (attempt?.processLocally && ['network', 'service-not-allowed', 'language-not-supported', 'start'].includes(error)) {
      localReady = false;
      return '裝置上的英文辨識未能啟動。請再按一次「開始朗讀」，改用瀏覽器的辨識服務。';
    }
    const messages = {
      'not-allowed': '請檢查瀏覽器的麥克風與語音辨識權限，或按「檢查麥克風」。',
      'audio-capture': '無法讀取麥克風。請關閉正在使用麥克風的程式，或按「檢查麥克風」。',
      'network': '語音辨識服務連線失敗。請確認網路，或換用 Chrome／Safari 的一般網頁分頁。',
      'service-not-allowed': '此瀏覽器的語音辨識服務不可用。請改用 Chrome／Safari 的一般網頁分頁。',
      'language-not-supported': '此裝置的英文語音辨識不可用，請換用另一個支援英文辨識的瀏覽器。',
      'no-speech': '沒有收到可辨識的語音，請靠近麥克風再試。',
    };
    if (microphoneReady && ['not-allowed', 'start', 'startup'].includes(error)) {
      return '麥克風可開啟，但語音辨識尚未啟動。請確認系統的語音辨識權限，或改用 Chrome／Safari 的一般網頁分頁。';
    }
    return messages[error] || '語音辨識尚未啟動，請按「檢查麥克風」或重新朗讀。';
  }

  async function checkMicrophone() {
    microphoneReady = false;
    if (!navigator.mediaDevices?.getUserMedia) {
      return '此瀏覽器無法檢查麥克風。請改用 Chrome／Safari 的一般網頁分頁。';
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      for (const track of stream.getTracks()) track.stop();
      microphoneReady = true;
      return Recognition
        ? '麥克風可以開啟。請按「開始朗讀」，等畫面顯示「現在請朗讀」再說話。'
        : '麥克風可以開啟。此瀏覽器無法辨識英文語音，請改用 Chrome／Safari 的一般網頁分頁。';
    } catch (error) {
      const messages = {
        NotAllowedError: '麥克風權限未開啟。請在系統與瀏覽器的網站設定中允許使用麥克風。',
        NotFoundError: '找不到麥克風。請檢查耳機或麥克風是否已連接。',
        NotReadableError: '麥克風無法開啟。請關閉其他正在使用麥克風的程式後再試。',
      };
      return messages[error.name] || '無法開啟麥克風，請檢查裝置後重試。';
    }
  }

  return { Recognition, create, failure, checkMicrophone };
})();
