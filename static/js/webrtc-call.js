/* webrtc-call.js — голосовые/видео звонки между пользователями CRM.
 *
 * Сигналинг: /calls/api/signal (poll) — работает через любой Flask/gunicorn.
 * ICE: LAN (host) + интернет (STUN Google). Можно добавить TURN в window.CALL_ICE.
 */
(function () {
  'use strict';

  const ICE_SERVERS = window.CALL_ICE_SERVERS || [
    { urls: 'stun:stun.l.google.com:19302' },
    { urls: 'stun:stun1.l.google.com:19302' },
  ];

  const CallRTC = {
    me: null,
    callId: null,
    pc: null,
    localStream: null,
    remoteAudio: null,
    peerId: null,
    peerName: '',
    state: 'idle', // idle | outgoing | incoming | active
    muted: false,
    sinceId: 0,
    pollTimer: null,
    hbTimer: null,
    startedAt: null,
    onChange: null,
    video: false,
    _localVideo: null,
    _remoteVideo: null,
    _pollStarted: false,
    _hbStarted: false,
    _pendingIce: [],

    init: function (me, onChange) {
      if (me) this.me = me;
      if (onChange) this.onChange = onChange;
      if (!this.me) return;
      this._makeAudio();
      if (!this._pollStarted) {
        this._pollStarted = true;
        this._startPoll();
      }
      if (!this._hbStarted) {
        this._hbStarted = true;
        this._startHeartbeat();
      }
    },

    _makeAudio: function () {
      if (this.remoteAudio) return;
      const a = document.createElement('audio');
      a.autoplay = true;
      a.playsInline = true;
      a.id = 'rtcRemoteAudio';
      a.style.display = 'none';
      document.body.appendChild(a);
      this.remoteAudio = a;
    },

    _emit: function (evt, data) {
      try { this.onChange(evt, data || {}); } catch (e) {}
    },

    _setState: function (s, extra) {
      this.state = s;
      this._emit('state', Object.assign({ state: s }, extra || {}));
    },

    /* ---------- presence / poll ---------- */
    _startHeartbeat: function () {
      const hb = () => {
        if (!this.me) return;
        this._api('/calls/api/heartbeat', {
          in_call: this.state !== 'idle',
          call_with: this.state === 'idle' ? null : this.peerId,
          client: /Mobi|Android/i.test(navigator.userAgent) ? 'mobile' : 'web',
        }).catch(function () {});
      };
      hb();
      this.hbTimer = setInterval(hb, 20000);
    },

    _startPoll: function () {
      const tick = () => {
        if (!this.me) return;
        const fast = this.state !== 'idle';
        fetch('/calls/api/signal?since_id=' + this.sinceId, { headers: { Accept: 'application/json' } })
          .then(function (r) { return r.json(); })
          .then((d) => {
            if (!d || !d.ok) return;
            if (typeof d.latest_id === 'number' && d.latest_id > this.sinceId) {
              this.sinceId = d.latest_id;
            }
            (d.signals || []).forEach((s) => {
              this.sinceId = Math.max(this.sinceId, s.id);
              this._onSignal(s);
            });
          })
          .catch(function () {});
        this.pollTimer = setTimeout(tick, fast ? 900 : 1500);
      };
      tick();
    },

    _api: function (url, body) {
      var headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
      try {
        var meta = document.querySelector('meta[name="csrf-token"]');
        if (meta) headers['X-CSRFToken'] = meta.content;
      } catch (e) {}
      return fetch(url, {
        method: 'POST',
        headers: headers,
        body: JSON.stringify(body || {}),
      }).then(function (r) { return r.json(); });
    },

    sendSignalTo: function (toUser, callId, kind, payload) {
      if (!toUser || !callId) return Promise.resolve();
      return this._api('/calls/api/signal', {
        to_user: toUser,
        call_id: callId,
        kind: kind,
        payload: payload,
      });
    },

    sendSignal: function (kind, payload) {
      return this.sendSignalTo(this.peerId, this.callId, kind, payload);
    },

    /* ---------- loopback self-test (без второго пользователя) ---------- */
    selfTest: function (video) {
      // создаём два RTCPeerConnection в одном браузере и соединяем их —
      // это проверяет микрофон, кодек и ICE (host/srflx/relay)
      const result = { mic: false, connected: false, candidates: { host: 0, srflx: 0, relay: 0 }, error: null };
      let pc1 = null, pc2 = null, stream = null;
      const done = () => {
        try { if (pc1) pc1.close(); } catch (e) {}
        try { if (pc2) pc2.close(); } catch (e) {}
        if (stream) stream.getTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
        return result;
      };
      return this._getMedia(!!video).then((s) => {
        stream = s;
        result.mic = true;
        const cfg = { iceServers: ICE_SERVERS };
        pc1 = new RTCPeerConnection(cfg);
        pc2 = new RTCPeerConnection(cfg);
        const gather = (pc, tag) => {
          pc.onicecandidate = (e) => {
            if (!e.candidate) return;
            const c = e.candidate.candidate || '';
            if (c.indexOf('typ host') >= 0) result.candidates.host++;
            else if (c.indexOf('typ srflx') >= 0) result.candidates.srflx++;
            else if (c.indexOf('typ relay') >= 0) result.candidates.relay++;
            if (tag === 1) {
              try { pc2.addIceCandidate(e.candidate); } catch (err) {}
            } else {
              try { pc1.addIceCandidate(e.candidate); } catch (err) {}
            }
          };
        };
        gather(pc1, 1);
        gather(pc2, 2);
        pc1.onconnectionstatechange = () => {
          if (pc1.connectionState === 'connected') result.connected = true;
        };
        stream.getTracks().forEach((t) => pc1.addTrack(t, stream));
        return pc1.createOffer({ offerToReceiveAudio: true });
      }).then((offer) => {
        return pc1.setLocalDescription(offer).then(() => pc2.setRemoteDescription(offer));
      }).then(() => {
        return pc2.createAnswer();
      }).then((answer) => {
        return pc2.setLocalDescription(answer).then(() => pc1.setRemoteDescription(answer));
      }).then(() => {
        return new Promise((resolve) => setTimeout(() => resolve(done()), 2500));
      }).catch((err) => {
        result.error = String(err && err.message ? err.message : err);
        return done();
      });
    },

    /* ---------- media ---------- */
    _getMedia: function (video) {
      const constraints = {
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        video: video ? { facingMode: 'user', width: { ideal: 640 } } : false,
      };
      return navigator.mediaDevices.getUserMedia(constraints);
    },

    _createPC: function () {
      const cfg = { iceServers: ICE_SERVERS, iceCandidatePoolSize: 4 };
      const pc = new RTCPeerConnection(cfg);
      pc.onicecandidate = (e) => {
        if (e.candidate) this.sendSignal('ice', e.candidate.toJSON());
      };
      pc.ontrack = (e) => {
        const stream = (e.streams && e.streams[0]) || new MediaStream([e.track]);
        if (e.track.kind === 'video') {
          this._emit('remotevideo', stream);
          if (this._remoteVideo) {
            this._remoteVideo.srcObject = stream;
            this._remoteVideo.play().catch(function () {});
          }
        } else if (this.remoteAudio) {
          this.remoteAudio.srcObject = stream;
          this.remoteAudio.play().catch(function () {});
        }
      };
      pc.onconnectionstatechange = () => {
        const st = pc.connectionState;
        if (st === 'connected' && this.state !== 'active') {
          this.startedAt = Date.now();
          this._setState('active');
          this._emit('connected', { peerName: this.peerName });
        } else if (st === 'failed' || st === 'closed' || st === 'disconnected') {
          if (this.state !== 'idle') this._finish('failed');
        }
      };
      this.pc = pc;
      return pc;
    },

    /* ---------- outgoing ---------- */
    call: function (userId, userName, video) {
      if (this.state !== 'idle') return Promise.reject('busy');
      this.peerId = userId;
      this.peerName = userName || ('#' + userId);
      this.video = !!video;
      this.callId = 'c' + this.me + '_' + Date.now();
      this._setState('outgoing', { peerName: this.peerName, video: this.video });
      // Сразу шлём сигнал ring до запроса микрофона, чтобы у получателя уведомление появилось мгновенно
      this.sendSignal('ring', { video: this.video });
      return this._getMedia(this.video).then((stream) => {
        this.localStream = stream;
        if (this.video) this._emit('localvideo', stream);
        const pc = this._createPC();
        stream.getTracks().forEach((t) => pc.addTrack(t, stream));
        return pc.createOffer({ offerToReceiveAudio: true, offerToReceiveVideo: this.video });
      }).then((offer) => {
        const offerPayload = {
          type: offer.type,
          sdp: offer.sdp,
          video: this.video,
        };
        return this.pc.setLocalDescription(offer).then(() => this.sendSignal('offer', offerPayload));
      }).then(() => {
        this.sendSignal('ring', { video: this.video });
      }).catch((err) => {
        this._emit('error', { message: String(err) });
      });
    },

    /* ---------- incoming ---------- */
    _onSignal: function (s) {
      if (!s) return;
      if (s.kind === 'offer') {
        if (this.state !== 'idle') {
          // занят — ответ busy, не перезаписывая текущий активный звонок
          this.sendSignalTo(s.from_user, s.call_id, 'busy');
          return;
        }
        this.peerId = s.from_user;
        this.peerName = s.from_name || ('#' + s.from_user);
        this.callId = s.call_id;
        this.video = !!(s.payload && s.payload.video);
        this._pendingOffer = s.payload;
        this._wasIncoming = true;
        this._setState('incoming', { peerName: this.peerName, video: this.video });
        this._emit('incoming', { from: this.peerName, fromId: s.from_user, video: this.video });
      } else if (s.kind === 'answer' && this.pc) {
        const answerDesc = (s.payload && s.payload.type)
          ? { type: s.payload.type, sdp: s.payload.sdp }
          : s.payload;
        this.pc.setRemoteDescription(new RTCSessionDescription(answerDesc)).then(() => {
          this._flushIce();
        }).catch(function () {});
      } else if (s.kind === 'ice' && this.pc && s.payload) {
        if (this.pc.remoteDescription && this.pc.remoteDescription.type) {
          try { this.pc.addIceCandidate(new RTCIceCandidate(s.payload)); } catch (e) {}
        } else {
          this._pendingIce.push(s.payload);
        }
      } else if (s.kind === 'ring') {
        if (this.state === 'incoming' && s.payload && s.payload.video) {
          this.video = true;
          this._setState('incoming', { peerName: this.peerName, video: true });
        }
        this._emit('ringing', {});
      } else if (s.kind === 'accept') {
        this._emit('accepted', {});
      } else if (s.kind === 'reject' || s.kind === 'busy') {
        this._emit(s.kind, {});
        this._finish(s.kind);
      } else if (s.kind === 'hangup') {
        this._emit('hangup', {});
        this._finish('hangup');
      }
    },

    accept: function () {
      if (this.state !== 'incoming' || !this._pendingOffer) return;
      const offer = this._pendingOffer;
      this._pendingOffer = null;
      const offerDesc = (offer && offer.type) ? { type: offer.type, sdp: offer.sdp } : offer;
      this._getMedia(this.video).then((stream) => {
        if (this.state !== 'incoming') {
          stream.getTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
          return null;
        }
        this.localStream = stream;
        if (this.video) this._emit('localvideo', stream);
        const pc = this._createPC();
        stream.getTracks().forEach((t) => pc.addTrack(t, stream));
        return pc.setRemoteDescription(new RTCSessionDescription(offerDesc)).then(() => {
          this._flushIce();
          return true;
        });
      }).then((res) => {
        if (res === null || !this.pc) return null;
        return this.pc.createAnswer();
      }).then((answer) => {
        if (!answer || !this.pc) return null;
        return this.pc.setLocalDescription(answer).then(() => this.sendSignal('answer', answer));
      }).then((res) => {
        if (res === null) return null;
        this._setState('connecting', { peerName: this.peerName, video: this.video });
        return this.sendSignal('accept');
      }).catch((err) => {
        this._cleanup();
        this._setState('idle');
        this._emit('error', { message: String(err) });
      });
    },

    reject: function () {
      if (this.state === 'incoming') {
        this.sendSignal('reject');
        this._finish('rejected');
      }
    },

    hangup: function () {
      if (this.state === 'idle') return;
      this.sendSignal('hangup');
      this._finish('hangup');
    },

    toggleMute: function () {
      if (!this.localStream) return false;
      this.muted = !this.muted;
      this.localStream.getAudioTracks().forEach((t) => { t.enabled = !this.muted; });
      this._emit('mute', { muted: this.muted });
      return this.muted;
    },

    _finish: function (reason) {
      const dur = this.startedAt ? Math.round((Date.now() - this.startedAt) / 1000) : 0;
      const peer = this.peerId;
      const kind = this.video ? 'video' : 'audio';
      const wasIncoming = this._wasIncoming;
      if (peer) {
        this._api('/calls/api/log', {
          call_id: this.callId,
          to_user: peer,
          direction: wasIncoming ? 'in' : 'out',
          kind: kind,
          status: reason === 'rejected' ? 'rejected' : (reason === 'busy' ? 'busy' : (reason === 'failed' ? 'failed' : 'completed')),
          duration_sec: dur,
        }).catch(function () {});
      }
      this._cleanup();
      this._setState('idle', { reason: reason, duration: dur });
      this._emit('ended', { reason: reason, duration: dur, peerName: this.peerName });
      this.peerId = null;
      this.callId = null;
      this.startedAt = null;
      this.muted = false;
      this._pendingOffer = null;
    },

    _cleanup: function () {
      try {
        if (this.pc) { this.pc.onicecandidate = null; this.pc.ontrack = null; this.pc.close(); }
      } catch (e) {}
      this.pc = null;
      if (this.localStream) {
        this.localStream.getTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
      }
      this.localStream = null;
      if (this.remoteAudio) this.remoteAudio.srcObject = null;
      if (this._remoteVideo) this._remoteVideo.srcObject = null;
      this._wasIncoming = false;
      this.video = false;
      this._pendingIce = [];
    },

    _flushIce: function () {
      if (!this.pc || !this.pc.remoteDescription) return;
      var list = this._pendingIce.splice(0, this._pendingIce.length);
      list.forEach((c) => {
        try { this.pc.addIceCandidate(new RTCIceCandidate(c)); } catch (e) {}
      });
    },

    handleIncomingOffer: function (signal) {
      if (!signal || signal.kind !== 'offer') return;
      this._onSignal(signal);
    },

    stop: function () {
      if (this.hbTimer) { clearInterval(this.hbTimer); this.hbTimer = null; }
      if (this.pollTimer) { clearTimeout(this.pollTimer); this.pollTimer = null; }
      this._pollStarted = false;
      this._hbStarted = false;
    },
  };

  window.CallRTC = CallRTC;
})();
