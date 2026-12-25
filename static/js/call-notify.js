/* call-notify.js — глобальные уведомления о входящих WebRTC-звонках на всех страницах CRM.
 * Работает на любой странице программы, кроме /calls (там звонки обслуживает webrtc-call.js).
 * Показывает плавающую карточку входящего звонка, звонит (Web Audio), вибрирует, мигает заголовком
 * и позволяет ответить прямо на текущей странице, отклонить или перейти на /calls. */
(function () {
  'use strict';

  if (window.__CALL_NOTIFIER_STARTED) return;
  if (window.__PAGE_IS_CALLS) return;
  var path = (window.location && window.location.pathname) ? window.location.pathname.replace(/\/+$/, '') : '';
  if (path === '/calls') return;

  window.__CALL_NOTIFIER_STARTED = true;

  var me = (window.__BOOT && typeof window.__BOOT.USER_ID === 'number') ? window.__BOOT.USER_ID : null;
  var csrfToken = '';
  var sinceId = 0;
  var pollTimer = null;
  var hbTimer = null;
  var stopped = false;
  var currentIncoming = null;
  var blinkTimer = null;
  var timeoutTimer = null;
  var origTitle = document.title;
  var handledCalls = {};
  var activeTimer = null;
  var webrtcLoading = null;

  function T(key, fallback) {
    try {
      if (window.__BOOT && window.__BOOT.T && window.__BOOT.T[key]) return window.__BOOT.T[key];
    } catch (e) {}
    return fallback || key;
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c];
    });
  }

  function getCsrf() {
    if (csrfToken) return csrfToken;
    try {
      var m = document.querySelector('meta[name="csrf-token"]');
      if (m && m.content) return m.content;
    } catch (e) {}
    return '';
  }

  function ensureCsrfMeta() {
    var tok = getCsrf();
    if (!tok) return;
    try {
      var m = document.querySelector('meta[name="csrf-token"]');
      if (!m) {
        m = document.createElement('meta');
        m.name = 'csrf-token';
        m.content = tok;
        document.head.appendChild(m);
      } else if (!m.content) {
        m.content = tok;
      }
    } catch (e) {}
  }

  function isActiveCall() {
    return !!(window.CallRTC && window.CallRTC.state && window.CallRTC.state !== 'idle');
  }

  function injectStyles() {
    if (document.getElementById('callNotifierStyles')) return;
    var st = document.createElement('style');
    st.id = 'callNotifierStyles';
    st.textContent = [
      '@keyframes cnPulseRing{0%{transform:scale(1);box-shadow:0 0 0 0 rgba(39,174,96,.7)}70%{transform:scale(1.08);box-shadow:0 0 0 16px rgba(39,174,96,0)}100%{transform:scale(1);box-shadow:0 0 0 0 rgba(39,174,96,0)}}',
      '@keyframes cnSlideIn{from{opacity:0;transform:translateY(-14px) scale(.97)}to{opacity:1;transform:translateY(0) scale(1)}}',
      '#callIncomingBox{position:fixed;top:16px;right:16px;width:360px;max-width:calc(100vw - 24px);z-index:2147483647;background:linear-gradient(135deg,#0f172a,#1e293b);color:#fff;border-radius:16px;padding:16px;box-shadow:0 18px 46px rgba(0,0,0,.5),0 0 0 3px rgba(39,174,96,.75);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;animation:cnSlideIn .22s ease-out;overflow:hidden}',
      '#callIncomingBox::before{content:"";position:absolute;top:0;left:0;right:0;height:5px;background:linear-gradient(90deg,#27ae60,#5b9cf6,#27ae60)}',
      '#callIncomingBox .cn-head{display:flex;align-items:center;gap:12px}',
      '#callIncomingBox .cn-ico{width:48px;height:48px;border-radius:50%;background:#27ae60;display:flex;align-items:center;justify-content:center;font-size:24px;flex-shrink:0;animation:cnPulseRing 1.3s infinite}',
      '#callIncomingBox .cn-info{flex:1;min-width:0}',
      '#callIncomingBox .cn-lbl{font-size:11px;text-transform:uppercase;letter-spacing:.6px;color:#86efac;font-weight:700}',
      '#callIncomingBox .cn-name{font-size:17px;font-weight:800;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}',
      '#callIncomingBox .cn-sub{font-size:12px;color:#cbd5e1;margin-top:2px}',
      '#callIncomingBox .cn-acts{display:flex;gap:8px;margin-top:14px;flex-wrap:wrap}',
      '#callIncomingBox button{border:none;border-radius:10px;padding:10px 14px;font-size:13px;font-weight:700;cursor:pointer;transition:opacity .15s,transform .1s}',
      '#callIncomingBox button:active{transform:scale(.97)}',
      '#callIncomingBox .cn-btn-ok{background:#27ae60;color:#fff;flex:1;min-width:115px}',
      '#callIncomingBox .cn-btn-no{background:#e74c3c;color:#fff;flex:1;min-width:105px}',
      '#callIncomingBox .cn-btn-open{background:rgba(255,255,255,.12);color:#e2e8f0;padding:10px 11px}',
      '#callIncomingBox .cn-btn-open:hover{background:rgba(255,255,255,.2)}',
      '@keyframes cnGlowWarn{0%,100%{box-shadow:0 0 0 0 rgba(245,158,11,.7)}50%{box-shadow:0 0 0 8px rgba(245,158,11,0)}}',
      '#callIncomingBox .cn-sound-warn{display:none;width:100%;margin-top:10px;padding:10px 12px;border:none;border-radius:10px;background:#f59e0b;color:#0f172a;font-size:13px;font-weight:800;cursor:pointer;animation:cnGlowWarn 1.3s infinite}',
      '#callIncomingBox .cn-sound-ok{display:none;margin-top:8px;font-size:11px;color:#86efac;font-weight:600}',
      '#callsBtn.cn-ringing{background:rgba(39,174,96,.25)!important;color:#27ae60!important;animation:cnPulseRing 1.2s infinite}',
      '#callActiveWrap{position:fixed;left:50%;bottom:18px;transform:translateX(-50%);z-index:2147483646;display:flex;flex-direction:column;align-items:center;gap:8px;max-width:94vw;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}',
      '#callActiveVideos{display:none;gap:8px;justify-content:center;flex-wrap:wrap;background:rgba(15,23,42,.92);padding:8px;border-radius:14px;box-shadow:0 12px 32px rgba(0,0,0,.35)}',
      '#callActiveVideos video{width:210px;max-width:42vw;border-radius:10px;background:#000}',
      '#callActiveBar{background:#0f172a;color:#fff;border-radius:16px;padding:11px 16px;box-shadow:0 14px 38px rgba(0,0,0,.42);min-width:280px;max-width:94vw;text-align:center;border:1px solid rgba(255,255,255,.12)}',
      '#callActiveBar .cn-who{font-size:15px;font-weight:700}',
      '#callActiveBar .cn-st{font-size:12px;opacity:.85;margin:3px 0 9px}',
      '#callActiveBar .cn-row{display:flex;gap:8px;justify-content:center;flex-wrap:wrap}',
      '#callActiveBar button{border:none;border-radius:10px;padding:9px 14px;font-size:13px;font-weight:700;cursor:pointer}',
      '#callActiveBar .cn-mute{background:#334155;color:#fff}',
      '#callActiveBar .cn-end{background:#e74c3c;color:#fff}',
      '@media (max-width:480px){#callIncomingBox{top:10px;right:10px;left:10px;width:auto;max-width:none}}'
    ].join('\n');
    document.head.appendChild(st);
  }

  /* ---------- Ringtone & Vibration (CallRingtone engine) ---------- */
  var lastRingAudioBlocked = false;

  function startRinging(callerName) {
    stopRinging();
    origTitle = document.title;
    var alertTitle = '📞 ' + T('Incoming call', 'Входящий звонок') + ': ' + callerName;
    var toggle = false;
    blinkTimer = setInterval(function () {
      toggle = !toggle;
      document.title = toggle ? alertTitle : origTitle;
    }, 1100);
    if (window.CallRingtone) {
      window.CallRingtone.start(updateSoundUI);
    } else {
      // Запасной вариант, если call-ringtone.js ещё не загружен
      var s = document.createElement('script');
      s.src = '/static/js/call-ringtone.js?v=1';
      s.onload = function () {
        if (currentIncoming && window.CallRingtone) window.CallRingtone.start(updateSoundUI);
      };
      document.head.appendChild(s);
    }
  }

  function updateSoundUI(st) {
    if (!st) return;
    lastRingAudioBlocked = !!st.blocked;
    var warn = document.getElementById('cnSoundWarn');
    var ok = document.getElementById('cnSoundOk');
    if (!warn || !ok) return;
    if (st.blocked) {
      warn.style.display = 'block';
      ok.style.display = 'none';
    } else if (st.playing) {
      warn.style.display = 'none';
      ok.style.display = 'block';
    }
  }

  function stopRinging() {
    if (blinkTimer) { clearInterval(blinkTimer); blinkTimer = null; }
    if (timeoutTimer) { clearTimeout(timeoutTimer); timeoutTimer = null; }
    if (window.CallRingtone) {
      try { window.CallRingtone.stop(); } catch (e) {}
    }
    try { document.title = origTitle; } catch (e) {}
    var btn = document.getElementById('callsBtn');
    if (btn) btn.classList.remove('cn-ringing');
  }

  function showOsNotification(call) {
    try {
      if (!document.hidden) return;
      if (!window.Notification || Notification.permission !== 'granted') return;
      var n = new Notification('📞 ' + T('Incoming call', 'Входящий звонок'), {
        body: (call.from_name || ('#' + call.from_user)),
        tag: 'promaster-call-' + (call.call_id || ''),
        requireInteraction: true,
      });
      n.onclick = function () {
        try { window.focus(); } catch (e) {}
        try { n.close(); } catch (e) {}
      };
    } catch (e) {}
  }

  /* ---------- Incoming Call Card UI ---------- */
  function showIncomingCall(sig) {
    if (!sig || !sig.call_id) return;

    // Если карточка уже показана для этого же call_id и пришёл полный offer — просто обновляем payload
    if (currentIncoming && currentIncoming.call_id === sig.call_id) {
      if (sig.kind === 'offer' && sig.payload) {
        currentIncoming.payload = sig.payload;
        currentIncoming.kind = 'offer';
      }
      return;
    }

    // Не показываем повторно уже завершённые вызовы
    if (handledCalls[sig.call_id] && !currentIncoming) return;
    if (isActiveCall()) return;

    // Если уже звонит другой вызов — переключаемся на новый входящий, чтобы старый не блокировал
    if (currentIncoming && currentIncoming.call_id !== sig.call_id) {
      stopRinging();
    }

    handledCalls[sig.call_id] = Date.now();
    currentIncoming = sig;
    injectStyles();
    removeIncomingBox();

    var isVid = !!(sig.payload && sig.payload.video);
    var callerName = sig.from_name || ('#' + sig.from_user);
    var box = document.createElement('div');
    box.id = 'callIncomingBox';
    box.setAttribute('role', 'alertdialog');
    box.setAttribute('aria-live', 'assertive');
    box.innerHTML =
      '<div class="cn-head">' +
        '<div class="cn-ico">' + (isVid ? '🎥' : '📞') + '</div>' +
        '<div class="cn-info">' +
          '<div class="cn-lbl">' + esc(isVid ? T('Incoming video call…', 'Входящий видеозвонок…') : T('Incoming call…', 'Входящий звонок…')) + '</div>' +
          '<div class="cn-name">' + esc(callerName) + '</div>' +
          '<div class="cn-sub">WebRTC · ProMaster CRM</div>' +
        '</div>' +
      '</div>' +
      '<button type="button" class="cn-sound-warn" id="cnSoundWarn">🔇 Нажмите, чтобы включить звук и вибрацию</button>' +
      '<div class="cn-sound-ok" id="cnSoundOk">🔊 Звонок воспроизводится</div>' +
      '<div class="cn-acts">' +
        '<button type="button" class="cn-btn-ok" id="cnBtnOk">✅ ' + esc(T('Answer', 'Ответить')) + '</button>' +
        '<button type="button" class="cn-btn-no" id="cnBtnNo">✕ ' + esc(T('Decline', 'Отклонить')) + '</button>' +
        '<button type="button" class="cn-btn-open" id="cnBtnOpen" title="' + esc(T('Calls', 'Звонки')) + '">📞 /calls</button>' +
      '</div>';
    document.body.appendChild(box);

    var callsBtn = document.getElementById('callsBtn');
    if (callsBtn) callsBtn.classList.add('cn-ringing');

    box.addEventListener('pointerdown', function (e) {
      if (e.target && e.target.id === 'cnSoundWarn') {
        e.stopPropagation();
        if (window.CallRingtone) {
          window.CallRingtone.unlock();
          window.CallRingtone.start(updateSoundUI);
        }
      }
    });
    document.getElementById('cnSoundWarn').addEventListener('click', function (e) {
      e.stopPropagation();
      if (window.CallRingtone) {
        window.CallRingtone.unlock();
        window.CallRingtone.start(updateSoundUI);
      }
    });

    document.getElementById('cnBtnOk').addEventListener('click', function () {
      acceptInPlace();
    });
    document.getElementById('cnBtnNo').addEventListener('click', function () {
      declineIncoming();
    });
    document.getElementById('cnBtnOpen').addEventListener('click', function () {
      openOnCallsPage(true);
    });

    startRinging(callerName);
    showOsNotification(sig);

    timeoutTimer = setTimeout(function () {
      if (currentIncoming && currentIncoming.call_id === sig.call_id) {
        logCall(sig.from_user, sig.call_id, 'in', isVid ? 'video' : 'audio', 'missed', 0);
        dismissIncomingCall();
      }
    }, 45000);
  }

  function removeIncomingBox() {
    var el = document.getElementById('callIncomingBox');
    if (el && el.parentNode) el.parentNode.removeChild(el);
  }

  function dismissIncomingCall() {
    currentIncoming = null;
    stopRinging();
    removeIncomingBox();
  }

  function postJson(url, body) {
    var headers = {
      'Content-Type': 'application/json',
      Accept: 'application/json',
      'X-Requested-With': 'XMLHttpRequest',
    };
    var tok = getCsrf();
    if (tok) headers['X-CSRFToken'] = tok;
    return fetch(url, {
      method: 'POST',
      headers: headers,
      credentials: 'same-origin',
      body: JSON.stringify(body || {}),
    }).then(function (r) { return r.json(); });
  }

  function logCall(toUser, callId, direction, kind, status, durationSec) {
    return postJson('/calls/api/log', {
      call_id: callId,
      to_user: toUser,
      direction: direction,
      kind: kind,
      status: status,
      duration_sec: durationSec || 0,
    }).catch(function () {});
  }

  function declineIncoming() {
    var sig = currentIncoming;
    if (!sig) return;
    var isVid = !!(sig.payload && sig.payload.video);
    dismissIncomingCall();
    postJson('/calls/api/signal', {
      to_user: sig.from_user,
      call_id: sig.call_id,
      kind: 'reject',
    }).then(function () {
      logCall(sig.from_user, sig.call_id, 'in', isVid ? 'video' : 'audio', 'rejected', 0);
    }).catch(function () {});
  }

  function openOnCallsPage(autoAnswer) {
    var sig = currentIncoming;
    if (!sig) {
      window.location.href = '/calls';
      return;
    }
    try {
      var saved = Object.assign({}, sig, { savedAt: Date.now() });
      sessionStorage.setItem('promaster_pending_incoming_call', JSON.stringify(saved));
    } catch (e) {}
    dismissIncomingCall();
    window.location.href = autoAnswer ? '/calls?answer=1' : '/calls';
  }

  /* ---------- Answer directly on current page ---------- */
  function loadWebRTC() {
    if (window.CallRTC) return Promise.resolve();
    if (webrtcLoading) return webrtcLoading;
    webrtcLoading = new Promise(function (resolve, reject) {
      var s = document.createElement('script');
      s.src = '/static/js/webrtc-call.js?v=2';
      s.onload = function () { resolve(); };
      s.onerror = function (e) { webrtcLoading = null; reject(e); };
      document.head.appendChild(s);
    });
    return webrtcLoading;
  }

  function fmtDur(s) {
    var m = Math.floor(s / 60), ss = s % 60;
    return (m < 10 ? '0' : '') + m + ':' + (ss < 10 ? '0' : '') + ss;
  }

  function ensureActiveBar() {
    injectStyles();
    var wrap = document.getElementById('callActiveWrap');
    if (wrap) return wrap;
    wrap = document.createElement('div');
    wrap.id = 'callActiveWrap';
    wrap.innerHTML =
      '<div id="callActiveVideos">' +
        '<video id="cnLocalVideo" autoplay muted playsinline></video>' +
        '<video id="cnRemoteVideo" autoplay playsinline></video>' +
      '</div>' +
      '<div id="callActiveBar">' +
        '<div class="cn-who" id="cnActiveWho">—</div>' +
        '<div class="cn-st" id="cnActiveSt">—</div>' +
        '<div class="cn-row" id="cnActiveActs"></div>' +
      '</div>';
    document.body.appendChild(wrap);
    return wrap;
  }

  function renderActiveBar(state, extra) {
    extra = extra || {};
    var wrap = ensureActiveBar();
    var who = document.getElementById('cnActiveWho');
    var st = document.getElementById('cnActiveSt');
    var acts = document.getElementById('cnActiveActs');
    if (state === 'idle') {
      if (activeTimer) { clearInterval(activeTimer); activeTimer = null; }
      if (wrap && wrap.parentNode) wrap.parentNode.removeChild(wrap);
      return;
    }
    who.textContent = extra.peerName || (window.CallRTC && window.CallRTC.peerName) || '—';
    if (state === 'incoming') {
      st.textContent = extra.video ? T('Incoming video call…', 'Входящий видеозвонок…') : T('Incoming call…', 'Входящий звонок…');
      acts.innerHTML = '';
    } else if (state === 'connecting' || state === 'outgoing' || state === 'active') {
      st.textContent = state === 'active'
        ? T('Connected', 'Подключено')
        : T('Calling…', 'Соединение…');
      acts.innerHTML = '';
      var mb = document.createElement('button');
      mb.type = 'button';
      mb.className = 'cn-mute';
      mb.textContent = '🎤 ' + T('Mute', 'Микрофон');
      mb.onclick = function () {
        var muted = window.CallRTC.toggleMute();
        mb.textContent = muted ? ('🔇 ' + T('Unmute', 'Включить звук')) : ('🎤 ' + T('Mute', 'Микрофон'));
      };
      var hb = document.createElement('button');
      hb.type = 'button';
      hb.className = 'cn-end';
      hb.textContent = '✕ ' + T('Hang up', 'Завершить');
      hb.onclick = function () { window.CallRTC.hangup(); };
      acts.appendChild(mb);
      acts.appendChild(hb);
      if (state === 'active') {
        if (activeTimer) clearInterval(activeTimer);
        activeTimer = setInterval(function () {
          if (window.CallRTC && window.CallRTC.state === 'active' && window.CallRTC.startedAt) {
            st.textContent = T('In call', 'В звонке') + ' · ' + fmtDur(Math.round((Date.now() - window.CallRTC.startedAt) / 1000));
          }
        }, 1000);
      }
    }
  }

  function onActiveCallEvent(evt, data) {
    if (evt === 'state') {
      renderActiveBar(data.state, data);
    } else if (evt === 'localvideo') {
      var lv = document.getElementById('cnLocalVideo');
      if (lv) { lv.srcObject = data; lv.play().catch(function () {}); }
      var box = document.getElementById('callActiveVideos');
      if (box) box.style.display = 'flex';
    } else if (evt === 'remotevideo') {
      var rv = document.getElementById('cnRemoteVideo');
      if (rv) { rv.srcObject = data; rv.play().catch(function () {}); }
      var box2 = document.getElementById('callActiveVideos');
      if (box2) box2.style.display = 'flex';
    } else if (evt === 'ended' || evt === 'error') {
      if (window.CallRTC && window.CallRTC.stop) window.CallRTC.stop();
      renderActiveBar('idle');
      if (evt === 'error' && data && data.message) {
        alert(T('Call error', 'Ошибка звонка') + ': ' + data.message);
      }
      schedulePoll(600);
      sendHeartbeat(true);
    }
  }

  function acceptInPlace() {
    var sig = currentIncoming;
    if (!sig) return;
    if (window.CallRingtone) window.CallRingtone.unlock();
    // Если браузер не даёт getUserMedia (например, http://IP_В_ЛОКАЛКЕ) — переходим на /calls
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      openOnCallsPage(true);
      return;
    }
    // Если пришёл ring, а offer ещё летит (доли секунды) — ждём до 1.5с
    if ((!sig.payload || !sig.payload.sdp) && sig.kind === 'ring') {
      var waited = 0;
      var waitOffer = setInterval(function () {
        waited += 150;
        if (!currentIncoming || currentIncoming.call_id !== sig.call_id || (currentIncoming.payload && currentIncoming.payload.sdp) || waited >= 1500) {
          clearInterval(waitOffer);
          var ready = currentIncoming || sig;
          if (ready && ready.payload && ready.payload.sdp) {
            startInPlaceCall(ready);
          } else {
            openOnCallsPage(true);
          }
        }
      }, 150);
      return;
    }
    if (!sig.payload || !sig.payload.sdp) {
      openOnCallsPage(true);
      return;
    }
    startInPlaceCall(sig);
  }

  function startInPlaceCall(sig) {
    dismissIncomingCall();
    ensureCsrfMeta();
    loadWebRTC().then(function () {
      ensureCsrfMeta();
      window.CallRTC.init(me, onActiveCallEvent);
      ensureActiveBar();
      renderActiveBar('connecting', { peerName: sig.from_name || ('#' + sig.from_user), video: !!(sig.payload && sig.payload.video) });
      if (sig.payload && sig.payload.video) {
        window.CallRTC._localVideo = document.getElementById('cnLocalVideo');
        window.CallRTC._remoteVideo = document.getElementById('cnRemoteVideo');
        var vb = document.getElementById('callActiveVideos');
        if (vb) vb.style.display = 'flex';
      }
      window.CallRTC.handleIncomingOffer(sig);
      window.CallRTC.accept();
      sendHeartbeat(true);
    }).catch(function () {
      openOnCallsPage(true);
    });
  }

  /* ---------- Polling & Presence ---------- */
  function sendHeartbeat(force) {
    if (stopped || !me) return Promise.resolve();
    var now = Date.now();
    if (!force && !isActiveCall() && !currentIncoming) {
      try {
        var last = parseInt(sessionStorage.getItem('promaster_last_hb_at') || '0', 10);
        if (last && (now - last) < 14000) return Promise.resolve();
      } catch (e) {}
    }
    var inCall = isActiveCall() || !!currentIncoming;
    var peerId = inCall ? ((window.CallRTC && window.CallRTC.peerId) || (currentIncoming && currentIncoming.from_user) || null) : null;
    try { sessionStorage.setItem('promaster_last_hb_at', String(now)); } catch (e) {}
    return postJson('/calls/api/heartbeat', {
      in_call: inCall,
      call_with: peerId,
      client: /Mobi|Android|iPhone|iPad/i.test(navigator.userAgent) ? 'mobile' : 'web',
    }).catch(function () {});
  }

  function handleSignal(sig) {
    if (!sig) return;
    if (sig.kind === 'offer' || sig.kind === 'ring') {
      showIncomingCall(sig);
    } else if (sig.kind === 'hangup' || sig.kind === 'reject' || sig.kind === 'busy') {
      if (currentIncoming && currentIncoming.call_id === sig.call_id) {
        dismissIncomingCall();
      }
    }
  }

  function poll() {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    if (stopped || isActiveCall()) {
      schedulePoll(2500);
      return;
    }
    var headers = { Accept: 'application/json', 'X-Requested-With': 'XMLHttpRequest' };
    fetch('/calls/api/signal?since_id=' + sinceId, { headers: headers, credentials: 'same-origin' })
      .then(function (r) {
        if (r.redirected) {
          stopped = true;
          return null;
        }
        if (r.status === 401 || r.status === 403) {
          stopped = true;
          return null;
        }
        if (!r.ok) return null;
        var ct = (r.headers && r.headers.get('content-type')) || '';
        if (ct && ct.indexOf('json') === -1) return null;
        return r.json();
      })
      .then(function (d) {
        if (!d || !d.ok || stopped) return;
        var prevMe = me;
        if (typeof d.me === 'number' && d.me) {
          me = d.me;
          if (prevMe !== me) sendHeartbeat(true);
        }
        if (d.csrf_token) csrfToken = d.csrf_token;
        if (typeof d.latest_id === 'number' && d.latest_id > sinceId) {
          sinceId = d.latest_id;
        }
        (d.signals || []).forEach(function (s) {
          if (typeof s.id === 'number' && s.id > sinceId) {
            sinceId = s.id;
          }
          handleSignal(s);
        });
      })
      .catch(function () {})
      .then(function () {
        if (!stopped) schedulePoll(document.hidden ? 3500 : 2500);
      });
  }

  function schedulePoll(delayMs) {
    if (pollTimer) clearTimeout(pollTimer);
    if (stopped) return;
    pollTimer = setTimeout(poll, delayMs);
  }

  function start() {
    injectStyles();
    poll();
    if (me) sendHeartbeat(true);
    hbTimer = setInterval(function () {
      if (!stopped) sendHeartbeat(false);
    }, 20000);
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && !stopped && !isActiveCall()) {
        poll();
        sendHeartbeat(false);
      }
    });
    window.addEventListener('focus', function () {
      if (!stopped && !isActiveCall()) {
        poll();
      }
    });
  }

  window.CallNotifier = {
    start: start,
    showIncomingCall: showIncomingCall,
    dismissIncomingCall: dismissIncomingCall,
    getState: function () {
      return {
        me: me,
        sinceId: sinceId,
        incoming: currentIncoming,
        inActiveCall: isActiveCall(),
        stopped: stopped,
      };
    },
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
