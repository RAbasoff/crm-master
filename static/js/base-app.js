/* base-app.js — вынесено из base.html (кешируется браузером).
   Переводы приходят в window.__BOOT.T (см. base.html boot-блок). */
function __T(k) { return (window.__BOOT && window.__BOOT.T && window.__BOOT.T[k]) || k; }

        // SIDEBAR
        function toggleSidebar() {
            const sb = document.getElementById('sidebar');
            const ov = document.getElementById('sidebarOverlay');
            sb.classList.toggle('open');
            ov.classList.toggle('open');
        }
        function closeSidebar() {
            document.getElementById('sidebar').classList.remove('open');
            document.getElementById('sidebarOverlay').classList.remove('open');
        }
        
        // Role switcher dropdown
        // Collapsible sidebar sections
        function toggleSbGroup(sectionEl) {
            const items = sectionEl.nextElementSibling;
            if (!items || !items.classList.contains('sb-group-items')) return;
            const isCollapsed = items.classList.contains('collapsed');
            if (isCollapsed) {
                items.style.maxHeight = items.scrollHeight + 'px';
                items.classList.remove('collapsed');
                sectionEl.classList.remove('collapsed');
                localStorage.removeItem('sb-collapsed-' + sectionEl.textContent.trim());
            } else {
                items.style.maxHeight = items.scrollHeight + 'px';
                requestAnimationFrame(() => {
                    items.style.maxHeight = '0';
                    items.classList.add('collapsed');
                    sectionEl.classList.add('collapsed');
                    localStorage.setItem('sb-collapsed-' + sectionEl.textContent.trim(), '1');
                });
            }
        }
        
        // Restore collapsed state from localStorage
        document.querySelectorAll('.sb-section').forEach(section => {
            const key = 'sb-collapsed-' + section.textContent.trim();
            if (localStorage.getItem(key) === '1') {
                const items = section.nextElementSibling;
                if (items && items.classList.contains('sb-group-items')) {
                    items.style.maxHeight = '0';
                    items.classList.add('collapsed');
                    section.classList.add('collapsed');
                }
            }
        });

        // EGWL: свёрнут по умолчанию; раскрыть, если мы внутри EGWL-раздела
        (function () {
            const egwl = document.querySelector('.sb-section[data-egwl]');
            const egwlItems = document.querySelector('.sb-group-items[data-egwl-items]');
            if (egwl && egwlItems) {
                const path = location.pathname || '';
                const inEgwl = /^\/(electricity|gas|air|water)(\/|$)/.test(path);
                const userPref = localStorage.getItem('sb-collapsed-' + egwl.textContent.trim());
                const collapse = () => {
                    egwlItems.style.maxHeight = '0';
                    egwlItems.classList.add('collapsed');
                    egwl.classList.add('collapsed');
                };
                const expand = () => {
                    egwlItems.style.maxHeight = egwlItems.scrollHeight + 'px';
                    egwlItems.classList.remove('collapsed');
                    egwl.classList.remove('collapsed');
                };
                if (userPref === '1' && !inEgwl) collapse();
                else if (inEgwl || userPref === '0') expand();
                else collapse();
            }

            // Свёрнутые модули: machines / maint / warehouse
            const MODULE_PATHS = {
                machines: /^\/(machines|equipment|tool-wear|assets)(\/|$)/,
                maint: /^\/(maintenance-calendar|maintenance-schedule|maintenance-plans)(\/|$)/,
                warehouse: /^\/(warehouse|consumable-reminders|purchase-requests)(\/|$)/,
            };
            Object.keys(MODULE_PATHS).forEach(function (name) {
                const sec = document.querySelector('.sb-section[data-module="' + name + '"]');
                const items = document.querySelector('.sb-group-items[data-module-items="' + name + '"]');
                if (!sec || !items) return;
                const path = location.pathname || '';
                const inside = MODULE_PATHS[name].test(path);
                const userPref = localStorage.getItem('sb-collapsed-' + sec.textContent.trim());
                const collapse = () => {
                    items.style.maxHeight = '0';
                    items.classList.add('collapsed');
                    sec.classList.add('collapsed');
                };
                const expand = () => {
                    items.style.maxHeight = items.scrollHeight + 'px';
                    items.classList.remove('collapsed');
                    sec.classList.remove('collapsed');
                };
                if (userPref === '1' && !inside) collapse();
                else if (inside || userPref === '0') expand();
                else collapse();
            });
        })();
        
        // Close sidebar on Escape
        document.addEventListener('keydown', function(e) {
            if (e.key === 'Escape') closeSidebar();
        });

        // CSRF helper for fetch POST requests
        function csrfFetch(url, opts = {}) {
            if (opts.method && opts.method.toUpperCase() !== 'GET') {
                opts.headers = opts.headers || {};
                opts.headers['X-CSRFToken'] = document.querySelector('meta[name="csrf-token"]').content;
            }
            return fetch(url, opts);
        }

        // Auto-inject CSRF token into all POST forms
        (function injectCsrf() {
            const token = document.querySelector('meta[name="csrf-token"]').content;
            function addToken(form) {
                if ((form.method === 'POST' || form.method === 'post') && !form.querySelector('input[name="csrf_token"]')) {
                    const inp = document.createElement('input');
                    inp.type = 'hidden'; inp.name = 'csrf_token'; inp.value = token;
                    form.appendChild(inp);
                }
            }
            document.addEventListener('DOMContentLoaded', function() {
                document.querySelectorAll('form').forEach(addToken);
                new MutationObserver(mutations => {
                    mutations.forEach(m => { m.addedNodes.forEach(n => {
                        if (n.tagName === 'FORM') addToken(n);
                        if (n.querySelectorAll) n.querySelectorAll('form').forEach(addToken);
                    });});
                }).observe(document.body, {childList: true, subtree: true});
            });
        })();

        // XSS-safe text escaping for innerHTML
        function esc(t) { const d = document.createElement('div'); d.textContent = t; return d.innerHTML; }

        // NOTIFICATIONS
        function toggleNotifications() {
            document.getElementById('notifPanel').classList.toggle('open');
            if (document.getElementById('notifPanel').classList.contains('open')) {
                loadNotifications();
            }
        }
        
        // Close notif on outside click
        document.addEventListener('click', function(e) {
            const panel = document.getElementById('notifPanel');
            const notifBtn = document.getElementById('notifBtn');
            if (panel.classList.contains('open') && !panel.contains(e.target) && !notifBtn.contains(e.target)) {
                panel.classList.remove('open');
            }
        });
        
        function loadNotifications() {
            fetch('/notifications').then(r => r.text()).then(html => {
                const parser = new DOMParser();
                const doc = parser.parseFromString(html, 'text/html');
                const items = doc.querySelectorAll('.notif-item');
                const list = document.getElementById('notifList');
                list.innerHTML = '';
                if (items.length === 0) {
                    list.innerHTML = '<div style="padding:20px;text-align:center;color:#888">' + __T('No notifications') + '</div>';
                    return;
                }
                // DOM-сборка вместо innerHTML-шаблонов: заголовки/тексты
                // заявок — пользовательский ввод (XSS + ломалось на кавычках в link)
                items.forEach(item => {
                    const row = document.createElement('div');
                    row.className = 'notif-item' + (item.classList.contains('unread') ? ' unread' : '');
                    const id = item.dataset.id, link = item.dataset.link || '';
                    row.addEventListener('click', function () { markRead(id, link); });
                    const t = document.createElement('div');
                    t.className = 'notif-title';
                    t.textContent = item.querySelector('.notif-title')?.textContent || '';
                    const m = document.createElement('div');
                    m.className = 'notif-msg';
                    m.textContent = item.querySelector('.notif-msg')?.textContent || '';
                    const w = document.createElement('div');
                    w.className = 'notif-time';
                    w.textContent = item.querySelector('.notif-time')?.textContent || '';
                    row.appendChild(t); row.appendChild(m); row.appendChild(w);
                    list.appendChild(row);
                });
            });
        }

        function updateNotifCount() {
            fetch('/notifications/unread').then(r => r.json()).then(d => {
                const btn = document.getElementById('notifBtn');
                const countEl = document.getElementById('notifCount');
                if (d.count > 0) {
                    btn.classList.add('has-notif');
                    countEl.textContent = d.count > 99 ? '99+' : d.count;
                    countEl.style.display = 'block';
                    if (window.lastNotifCount !== undefined && d.count > window.lastNotifCount) {
                        playNotifSound();
                        var n = d.latest;
                        var added = d.count - (window.lastNotifCount || 0);
                        if (n) {
                            var msg = (n.title || 'Notification');
                            if (n.message) msg += ': ' + n.message;
                            if (added > 1) msg += ' (+' + (added - 1) + ')';
                            if (typeof showToast === 'function') {
                                showToast(msg, n.type === 'error' ? 'error' : 'info');
                            } else {
                                alert(msg);
                            }
                            if (n.link) {
                                try {
                                    var box = document.querySelector('.toast-container .toast:last-child');
                                    if (box) {
                                        box.style.cursor = 'pointer';
                                        box.title = __T('Open');
                                        box.onclick = function(){ window.location.href = n.link; };
                                    }
                                } catch (e) {}
                            }
                        } else if (typeof showToast === 'function') {
                            showToast(__T('New notification'), 'info');
                        }
                    }
                } else {
                    btn.classList.remove('has-notif');
                    countEl.style.display = 'none';
                }
                window.lastNotifCount = d.count;
            });
        }

        function markRead(id, link) {
            csrfFetch(`/notifications/${id}/read`, {method: 'POST'}).then(() => {
                if (link) window.location.href = link;
                updateNotifCount();
            });
        }
        
        function markAllRead() {
            csrfFetch('/notifications/read-all', {method: 'POST'}).then(() => {
                updateNotifCount();
                loadNotifications();
            });
        }
        
        function vibrateNotif() {
            try {
                // Android Chrome / Firefox — вибрация без разрешений
                if (navigator.vibrate) { navigator.vibrate([200, 100, 200]); }
                // iOS Safari не поддерживает vibrate() — там вибрирует системный Web Push
            } catch (e) {}
        }
                // Audio unlock for browser autoplay policy
        (function(){
            var unlocked = false;
            function unlockAudio(){
                if (unlocked) return; unlocked = true;
                try {
                    var Ctx = window.AudioContext || window.webkitAudioContext;
                    if (!Ctx) return;
                    var c = new Ctx();
                    if (c.state === 'suspended') c.resume();
                    window.__audioCtx = c;
                } catch(e) {}
            }
            ['click','touchstart','keydown'].forEach(function(ev){
                document.addEventListener(ev, unlockAudio, {once:true, passive:true});
            });
        })();
        
        // Audio unlock for autoplay policy
        (function(){
            var unlocked = false;
            function unlockAudio(){
                if (unlocked) return; unlocked = true;
                try {
                    var Ctx = window.AudioContext || window.webkitAudioContext;
                    if (!Ctx) return;
                    var c = new Ctx();
                    if (c.state === 'suspended') c.resume();
                    window.__audioCtx = c;
                } catch(e) {}
            }
            ['click','touchstart','keydown'].forEach(function(ev){
                document.addEventListener(ev, unlockAudio, {once:true, passive:true});
            });
        })();
        function playNotifSound() {
            try {
                const ctx = window.__audioCtx || new (window.AudioContext || window.webkitAudioContext)();
                if (ctx.state === 'suspended') { ctx.resume(); }
                window.__audioCtx = ctx;
                // Double-chime like incoming message
                [880, 1100].forEach((freq, i) => {
                    const osc = ctx.createOscillator();
                    const gain = ctx.createGain();
                    osc.connect(gain);
                    gain.connect(ctx.destination);
                    osc.frequency.value = freq;
                    osc.type = 'sine';
                    gain.gain.value = 0.2;
                    osc.start(ctx.currentTime + i * 0.15);
                    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + i * 0.15 + 0.12);
                    osc.stop(ctx.currentTime + i * 0.15 + 0.12);
                });
            } catch(e) {}
            // Vibrate on mobile — like incoming message (short double pulse)
            try {
                if (navigator.vibrate) {
                    navigator.vibrate([200, 100, 200, 100, 400]);
                }
            } catch(e) {}
        }
        
        updateNotifCount();
        setInterval(updateNotifCount, 15000);

        // ── Обновления: «Bijwerken» ставит код (run-update) и ДЕЙСТВИТЕЛЬНО
        //    перезапускает Python-процесс (/settings/restart-app). location.reload()
        //    сам по себе не обновляет APP_VERSION в памяти сервера — окно зацикливалось. ──
        window.APP_VERSION = window.__BOOT.APP_VERSION;
        var _updSeenKey = null;
        function checkAppUpdate() {
            if (!window.APP_VERSION) return;
            if (document.getElementById('updateModal')) return;
            fetch('/api/version?since=' + encodeURIComponent(window.APP_VERSION))
                .then(function (r) { return r.json(); })
                .then(function (d) {
                    if (!d || !d.updates || !d.updates.length) return;
                    // Сервер уже на последней версии — просто перегружаем страницу
                    // (старый HTML с window.APP_VERSION не крутит окно обновления).
                    var target = d.updates[d.updates.length - 1].version;
                    if (d.version && target && d.version >= target) {
                        if (window.APP_VERSION !== d.version) {
                            location.reload();
                        }
                        return;
                    }
                    var key = 'updSeen_' + window.APP_VERSION + '_' + d.updates.map(function (u) { return u.version; }).join('+');
                    _updSeenKey = key;
                    // уже показали и пользователь отложил/рестарт не удался — не блокируем заново
                    if (localStorage.getItem(key)) {
                        showUpdateToast(d);
                        return;
                    }
                    localStorage.setItem(key, '1');
                    openUpdateModal(d);
                })
                .catch(function () {});
        }
        function _updTargetVersion(d) {
            if (d.updates && d.updates.length) return d.updates[d.updates.length - 1].version;
            return d.remote_version || d.version || '';
        }
        function showUpdateToast(d) {
            if (document.getElementById('updateToast')) return;
            var t = document.createElement('div');
            t.id = 'updateToast';
            t.style.cssText = 'position:fixed;bottom:16px;right:16px;z-index:10002;background:#2c3e50;color:#fff;padding:12px 14px;border-radius:10px;max-width:320px;font-size:13px;box-shadow:0 6px 20px rgba(0,0,0,.25)';
            t.innerHTML = '⬆️ ' + esc(__T('Update ready')) + ': ' + esc(_updTargetVersion(d))
                + '<div style="margin-top:8px;display:flex;gap:8px">'
                + '<button id="updToastBtn" style="background:#27ae60;color:#fff;border:none;padding:6px 12px;border-radius:6px;cursor:pointer">' + esc(__T('Update')) + '</button>'
                + '<button id="updToastClose" style="background:rgba(255,255,255,.15);color:#fff;border:none;padding:6px 12px;border-radius:6px;cursor:pointer">' + esc(__T('Later')) + '</button>'
                + '</div>';
            document.body.appendChild(t);
            document.getElementById('updToastBtn').onclick = function () { t.remove(); openUpdateModal(d); };
            document.getElementById('updToastClose').onclick = function () { t.remove(); };
        }
        function openUpdateModal(d) {
            if (document.getElementById('updateModal')) return;
            var m = document.createElement('div');
            m.id = 'updateModal';
            m.style.cssText = 'display:flex;position:fixed;inset:0;z-index:10001;background:rgba(0,0,0,.72);align-items:center;justify-content:center;padding:16px';
            var newVer = _updTargetVersion(d);
            var isAdmin = !!(window.__BOOT && window.__BOOT.IS_ADMIN);
            var html = '<div style="background:#fff;border-radius:16px;max-width:460px;width:100%;padding:22px;text-align:left">'
                + '<h3 style="margin:0 0 10px">⬆️ ' + esc(__T('New version')) + ' ' + esc(newVer) + '</h3>'
                + '<div style="max-height:52vh;overflow:auto">';
            (d.updates || []).forEach(function (u) {
                html += '<div style="margin:0 0 12px"><b>' + esc(u.version) + '</b><ul style="margin:6px 0 0 18px;padding:0">';
                (u.notes || []).forEach(function (n) { html += '<li style="margin:4px 0">' + esc(n) + '</li>'; });
                html += '</ul></div>';
            });
            html += '</div>';
            if (isAdmin) {
                html += '<button id="updateDoBtn" style="width:100%;background:#27ae60;color:#fff;border:none;padding:14px;border-radius:10px;font-size:16px;font-weight:700;cursor:pointer;margin-top:8px">' + esc(__T('Update')) + '</button>';
            } else {
                html += '<p style="color:#888;font-size:13px;margin:12px 0 0">' + esc(__T('Ask the administrator to install the update')) + '</p>'
                    + '<button id="updateDoBtn" style="width:100%;background:#eee;color:#333;border:none;padding:14px;border-radius:10px;font-size:16px;font-weight:700;cursor:pointer;margin-top:8px">' + esc(__T('Later')) + '</button>';
            }
            html += '</div>';
            m.innerHTML = html;
            document.body.appendChild(m);
            document.body.style.overflow = 'hidden';
            document.getElementById('updateDoBtn').onclick = function () {
                if (!isAdmin) {
                    if (_updSeenKey) localStorage.removeItem(_updSeenKey);
                    m.remove();
                    document.body.style.overflow = '';
                    showUpdateToast(d);
                    return;
                }
                startInstallUpdate(m, d);
            };
        }
        function startInstallUpdate(m, d) {
            m.innerHTML = '<div style="background:#fff;border-radius:16px;max-width:420px;width:100%;padding:24px;text-align:center">'
                + '<div style="font-size:38px;margin-bottom:8px">⏳</div>'
                + '<h3 style="margin:0 0 8px">' + esc(__T('Installing update…')) + '</h3>'
                + '<p id="updProgress" style="color:#888;font-size:13px;margin:0 0 18px">…</p>'
                + '</div>';
            var progress = document.getElementById('updProgress');
            csrfFetch('/settings/run-update', {method: 'POST'})
                .then(function (r) { return r.json(); })
                .then(function (res) {
                    if (!res || res.ok === false) {
                        progress.textContent = '⛔ ' + (res && (res.error || res.message) || __T('Update failed'));
                        setTimeout(function () { showRestartWarning(m, d); }, 1200);
                        return;
                    }
                    progress.textContent = '✓ ' + (res.message || __T('Updated'));
                    setTimeout(function () { showRestartWarning(m, d); }, 700);
                })
                .catch(function () {
                    progress.textContent = '⚠ ' + __T('Update failed') + ' — ' + __T('Restart now');
                    setTimeout(function () { showRestartWarning(m, d); }, 1200);
                });
        }
        function showRestartWarning(m, d) {
            m.innerHTML = '<div style="background:#fff;border-radius:16px;max-width:420px;width:100%;padding:24px;text-align:center">'
                + '<div style="font-size:38px;margin-bottom:8px">🔄</div>'
                + '<h3 style="margin:0 0 8px">' + esc(__T('The program will be restarted')) + '</h3>'
                + '<p style="color:#888;font-size:13px;margin:0 0 18px">' + esc(__T('Updates take effect after restarting the app')) + '</p>'
                + '<div id="updRestartMsg" style="color:#c0392b;font-size:12px;margin:0 0 10px"></div>'
                + '<button id="updateRestartBtn" style="width:100%;background:#2c3e50;color:#fff;border:none;padding:14px;border-radius:10px;font-size:16px;font-weight:700;cursor:pointer">' + esc(__T('Restart now')) + '</button>'
                + '<button id="updateLaterBtn" style="width:100%;background:#eee;color:#333;border:none;padding:12px;border-radius:10px;font-size:14px;cursor:pointer;margin-top:8px">' + esc(__T('Later')) + '</button>'
                + '</div>';
            document.getElementById('updateLaterBtn').onclick = function () {
                m.remove();
                document.body.style.overflow = '';
                if (d) showUpdateToast(d);
            };
            document.getElementById('updateRestartBtn').onclick = function () {
                var btn = this;
                var msg = document.getElementById('updRestartMsg');
                btn.disabled = true;
                btn.textContent = __T('Restarting…');
                csrfFetch('/settings/restart-app', {method: 'POST'})
                    .then(function (r) { return r.json(); })
                    .then(function (res) {
                        if (res && res.manual) {
                            msg.textContent = res.hint || __T('Restart run_server.py manually');
                            btn.disabled = false;
                            btn.textContent = __T('I restarted — reload');
                            btn.onclick = function () {
                                if (_updSeenKey) localStorage.removeItem(_updSeenKey);
                                location.reload();
                            };
                            return;
                        }
                        // ждём, пока сервер поднимется с новой версией
                        msg.textContent = __T('Waiting for restart…');
                        var tries = 0;
                        var target = _updTargetVersion(d);
                        var timer = setInterval(function () {
                            tries++;
                            fetch('/api/version?since=' + encodeURIComponent(target))
                                .then(function (r) { return r.json(); })
                                .then(function (nd) {
                                    if (nd && nd.version && nd.version !== window.APP_VERSION) {
                                        clearInterval(timer);
                                        if (_updSeenKey) localStorage.removeItem(_updSeenKey);
                                        location.reload();
                                    } else if (tries > 20) {
                                        clearInterval(timer);
                                        msg.textContent = __T('Restart run_server.py manually');
                                        btn.disabled = false;
                                        btn.textContent = __T('I restarted — reload');
                                        btn.onclick = function () {
                                            if (_updSeenKey) localStorage.removeItem(_updSeenKey);
                                            location.reload();
                                        };
                                    }
                                })
                                .catch(function () {
                                    // сервер ещё падает/поднимается — это нормально
                                    if (tries > 25) {
                                        clearInterval(timer);
                                        msg.textContent = __T('Restart run_server.py manually');
                                        btn.disabled = false;
                                        btn.textContent = __T('I restarted — reload');
                                        btn.onclick = function () {
                                            if (_updSeenKey) localStorage.removeItem(_updSeenKey);
                                            location.reload();
                                        };
                                    }
                                });
                        }, 700);
                    })
                    .catch(function () {
                        msg.textContent = __T('Restart run_server.py manually');
                        btn.disabled = false;
                        btn.textContent = __T('I restarted — reload');
                        btn.onclick = function () {
                            if (_updSeenKey) localStorage.removeItem(_updSeenKey);
                            location.reload();
                        };
                    });
            };
        }
        checkAppUpdate();
        setInterval(checkAppUpdate, 600000);

        // Admin: switch user
        function switchUser(userId) {
            if (!userId) return;
            if (!confirm(__T('View as this user?'))) {
                document.getElementById('switchUserSelect').value = '';
                return;
            }
            location.href = '/switch-user/' + userId;
        }
        
        // Register Service Worker for PWA + Web Push (вибрация/звук на телефоне)
        if ('serviceWorker' in navigator) {
            window.addEventListener('load', () => {
                navigator.serviceWorker.register('/static/sw.js?v=12').then(function(reg){ try { reg.update(); } catch(e){} if (navigator.serviceWorker.controller) { navigator.serviceWorker.controller.postMessage({type:'SKIP_WAITING'}); } return reg; })
                    .then(reg => {
                        console.log('SW registered:', reg.scope);
                        initWebPush(reg);
                    })
                    .catch(err => console.log('SW registration failed:', err));
            });
        }

        // ── Web Push: подписка (админ / начальник ТС / механики) ──
        function urlBase64ToUint8Array(base64String) {
            const padding = '='.repeat((4 - base64String.length % 4) % 4);
            const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
            const rawData = window.atob(base64);
            return Uint8Array.from([...rawData].map((c) => c.charCodeAt(0)));
        }

        function initWebPush(reg) {
            // текущий пользователь — для перепривязки подписки при смене аккаунта
            window.APP_USER_ID = window.__BOOT.USER_ID;
            // НЕ выходим: даже без Notification/PushManager (iPhone вне PWA)
            // пользователь должен увидеть кнопку-подсказку при входе.

            function syncPushSub(sub) {
                return csrfFetch('/api/push/subscribe', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({subscription: sub.toJSON()})
                }).then((r) => {
                    if (!r.ok) return Promise.reject(new Error('save'));
                    try {
                        localStorage.setItem('push_enabled', '1');
                        localStorage.setItem('push_synced_at', String(Date.now()));
                        localStorage.setItem('push_user', String(window.APP_USER_ID || ''));
                        localStorage.setItem('push_endpoint_tail', String(sub.endpoint || '').slice(-24));
                    } catch (e) {}
                    const b = document.getElementById('pushEnableBtn');
                    if (b) {
                        b.style.background = '#27ae60';
                        b.textContent = '✓ ' + __T('Notifications enabled');
                        setTimeout(function(){ if (b.parentNode) b.remove(); }, 4000);
                    }
                });
            }

            function subscribeNow() {
                return fetch('/api/push/vapid-public-key').then(r => r.json()).then((d) => {
                    const key = d.publicKey || d.key;
                    if (!key) return Promise.reject(new Error('no-vapid'));
                    const appKey = urlBase64ToUint8Array(key);
                    const keySig = key.slice(-24);
                    return reg.pushManager.getSubscription().then((sub) => {
                        function remember(s) {
                            try {
                                localStorage.setItem('push_key_sig', keySig);
                                localStorage.setItem('push_synced_at', String(Date.now()));
                                localStorage.setItem('push_user', String(window.APP_USER_ID || ''));
                                localStorage.setItem('push_endpoint_tail', String((s && s.endpoint) || '').slice(-24));
                            } catch (e) {}
                        }
                        function doSub() {
                            // subscribe() с тем же applicationServerKey возвращает
                            // СУЩЕСТВУЮЩУЮ подписку (spec) — не нужно unsubscribe.
                            return reg.pushManager.subscribe({
                                userVisibleOnly: true,
                                applicationServerKey: appKey
                            }).then(function (s) {
                                remember(s);
                                return syncPushSub(s);
                            });
                        }
                        function forceResubscribe() {
                            if (!sub) return doSub();
                            // Только если subscribe() отвалился (ротация VAPID /
                            // битая подписка) — пересоздаём. Пауза нужна: Chrome
                            // кидает InvalidStateError, если subscribe идёт сразу
                            // за unsubscribe.
                            return sub.unsubscribe().then(function () {
                                return new Promise(function (r) { setTimeout(r, 200); });
                            }).then(doSub).catch(doSub);
                        }
                        if (sub) {
                            // 1) Сначала ПРОСТО сохранить существующую browser-sub
                            //    на сервере. Прежний код при status.subscribed=false
                            //    сразу делал unsubscribe→subscribe — это часто падало
                            //    без единого POST, кнопка не зеленела, подписки не было.
                            return syncPushSub(sub).then(function () {
                                remember(sub);
                            }).catch(function () {
                                // 2) Сохранить не удалось / ключ устарел — пересоздать.
                                return forceResubscribe();
                            });
                        }
                        return doSub();
                    });
                });
            }

            // Доступно другим страницам: подписать/переподписать push
            window.__pushSubscribe = subscribeNow;

            // Кнопка «Включить уведомления» — только по НАЖАТИЮ (iOS требует жест,
            // а прежний автозапрос давал молчаливый отказ и прятал кнопку навсегда).
            window.__showPushEnable = function() {
                if (document.getElementById('pushEnableBtn')) return;
                const b = document.createElement('button');
                b.id = 'pushEnableBtn';
                b.textContent = '🔔 ' + __T('Enable notifications');
                // iOS вне PWA: Notification не определён — всё равно показываем
                // кнопку с подсказкой, иначе пользователь не найдёт подписку
                const noNotif = (typeof Notification === 'undefined');
                b.style.cssText = 'position:fixed;top:64px;left:50%;transform:translateX(-50%);z-index:9000;padding:14px 26px;font-size:15px;font-weight:700;background:#e67e22;color:#fff;border:none;border-radius:12px;cursor:pointer;box-shadow:0 6px 20px rgba(0,0,0,.35);width:min(92vw,560px);text-align:center';
                function run() {
                    subscribeNow().then(function() {
                        b.remove();
                        showToast('✓ ' + __T('Notifications enabled'));
                    }, function() {
                        showToast(__T('No subscription — open the app from the home screen icon'), 'error');
                    });
                }
                b.onclick = function() {
                    if (noNotif) {
                        showToast(__T('Open from the home screen icon to enable notifications'), 'error');
                        return;
                    }
                    if (Notification.permission === 'denied') {
                        showToast(__T('Allow notifications in the browser settings'), 'error');
                        return;
                    }
                    if (Notification.permission === 'granted') { run(); return; }
                    Notification.requestPermission().then(function(perm) {
                        if (perm === 'granted') run();
                        else showToast(__T('Allow notifications in the browser settings'), 'error');
                    });
                };
                document.body.appendChild(b);
            };

            // Кнопка видна всегда, пока подписки НЕТ — даже если раньше нажимали.
            // Раньше флаг localStorage прятал её навсегда и уведомления «не работали».
            function refreshPushBtn(hasSub) {
                const b = document.getElementById('pushEnableBtn');
                if (hasSub) { if (b) b.remove(); return; }
                window.__showPushEnable();
            }
            // Показываем кнопку СРАЗУ при входе всем, кто ещё не включил
            // уведомления (нет разрешения) — иначе её никто не находит.
            if (typeof Notification === 'undefined' || Notification.permission !== 'granted') {
                try { refreshPushBtn(false); } catch (e) {}
            }
            if (typeof Notification === 'undefined' || !('PushManager' in window)) {
                // iOS Safari вне PWA / старые браузеры — баннер с подсказкой,
                // чтобы пользователь видел кнопку при входе и понял, что делать
                refreshPushBtn(false);
            } else if (Notification.permission === 'granted') {
                    // Разрешение уже есть — восстанавливаем подписку БЕЗ клика
                    // (браузер меняет push-endpoint; без этого уведомления «отваливаются»)
                    subscribeNow().then(function () {
                        refreshPushBtn(true);
                        try { localStorage.setItem('push_autoheal', String(Date.now())); } catch (e) {}
                    }, function () { refreshPushBtn(false); });
            } else {
                // Автоподписка для всех, кому приходят уведомления (правило
                // владельца 2026-11-26, усилено 2026-11-28: без флага
                // «спросили один раз на устройство» — теперь пробуем при
                // КАЖДОМ входе, пока подписки нет). Apple разрешает показ
                // системного диалога ТОЛЬКО из-под касания («Notification
                // prompting can only be done from a user gesture») — поэтому
                // на iOS: запрос по ПЕРВОМУ касанию в любом месте экрана.
                // Android/desktop — запрос сразу при входе.
                var _isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
                    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
                var _doAsk = function () {
                    try {
                        Notification.requestPermission().then(function (perm) {
                            if (perm === 'granted') {
                                subscribeNow().then(function () {
                                    refreshPushBtn(true);
                                    showToast('✓ ' + __T('Notifications enabled'));
                                }, function () { refreshPushBtn(false); });
                            } else {
                                refreshPushBtn(false);
                            }
                        }, function () { refreshPushBtn(false); });
                    } catch (e) { refreshPushBtn(false); }
                };
                if (!_isIOS) {
                    _doAsk();
                } else {
                    var _askOnce = function () {
                        document.removeEventListener('click', _askOnce, true);
                        document.removeEventListener('touchend', _askOnce, true);
                        _doAsk();
                    };
                    document.addEventListener('click', _askOnce, true);
                    document.addEventListener('touchend', _askOnce, true);
                }
            }
        }
    

        
        // Явная кнопка «Enable notifications» (профиль / страница уведомлений).
        // Самодостаточна: работает даже если initWebPush ещё не отработал
        // (SW не зарегистрирован) — кнопка не должна зависеть от автоподписки.
        window.__enablePushNow = function (btn) {
            function finish(okFlag) {
                if (btn) btn.disabled = false;
                if (okFlag) {
                    if (btn) {
                        btn.style.background = '#27ae60';
                        btn.style.color = '#fff';
                        btn.textContent = '✓ ' + __T('Notifications enabled');
                    }
                    var f = document.getElementById('pushEnableBtn');
                    if (f) f.remove();
                } else if (btn) {
                    // Явный сигнал отказа: раньше кнопка просто оставалась
                    // оранжевой — владелец считал, что «кнопка не работает».
                    btn.style.background = '#e67e22';
                    btn.style.color = '#fff';
                    btn.textContent = '↻ ' + __T('Enable notifications');
                }
            }
            if (typeof Notification === 'undefined' || !('serviceWorker' in navigator) || !('PushManager' in window)) {
                if (btn) {
                    btn.style.background = '#c0392b';
                    btn.style.color = '#fff';
                    btn.textContent = '⚠ ' + __T('Notifications blocked');
                }
                if (window.__showPushEnable) window.__showPushEnable();
                showToast(__T('No subscription — open the app from the home screen icon'), 'error');
                return;
            }
            if (Notification.permission === 'denied') {
                if (btn) {
                    btn.style.background = '#c0392b';
                    btn.style.color = '#fff';
                    btn.textContent = '⚠ ' + __T('Notifications blocked');
                }
                showToast(__T('Allow notifications in the browser settings'), 'error');
                return;
            }
            // Простой путь: есть browser-sub — просто сохранить его на сервере.
            function saveExisting(reg) {
                return reg.pushManager.getSubscription().then(function (sub) {
                    if (!sub) return Promise.reject(new Error('no-sub'));
                    return csrfFetch('/api/push/subscribe', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({subscription: sub.toJSON()})
                    }).then(function (r2) {
                        if (!r2.ok) return Promise.reject(new Error('save'));
                        return sub;
                    });
                });
            }
            function subscribe() {
                // Основной путь (initWebPush / subscribeNow). При ошибке —
                // запасной: зарегистрировать SW и сохранить существующую sub.
                var primary = (window.__pushSubscribe ? window.__pushSubscribe() : Promise.reject(new Error('no-helper')));
                return primary.catch(function (err) {
                    console.log('enablePush: primary subscribe failed, fallback', err && err.message || err);
                    return navigator.serviceWorker.register('/static/sw.js?v=12').then(function (reg) {
                        return saveExisting(reg).catch(function () {
                            // вообще нет подписки — пробуем создать
                            return fetch('/api/push/vapid-public-key').then(function (r) { return r.json(); }).then(function (d) {
                                var key = d.publicKey || d.key;
                                if (!key) return Promise.reject(new Error('no-vapid'));
                                var appKey = urlBase64ToUint8Array(key);
                                return reg.pushManager.subscribe({
                                    userVisibleOnly: true,
                                    applicationServerKey: appKey
                                }).then(function (sub) {
                                    return csrfFetch('/api/push/subscribe', {
                                        method: 'POST',
                                        headers: {'Content-Type': 'application/json'},
                                        body: JSON.stringify({subscription: sub.toJSON()})
                                    }).then(function (r2) {
                                        if (!r2.ok) return Promise.reject(new Error('save'));
                                        return sub;
                                    });
                                });
                            });
                        });
                    });
                });
            }
            function run() {
                if (btn) btn.disabled = true;
                subscribe().then(function () {
                    finish(true);
                    showToast('✓ ' + __T('Notifications enabled'));
                }, function (err) {
                    console.log('enablePush: failed', err && err.message || err);
                    finish(false);
                    showToast(__T('No subscription — open the app from the home screen icon'), 'error');
                });
            }
            if (Notification.permission === 'granted') { run(); return; }
            Notification.requestPermission().then(function (perm) {
                if (perm === 'granted') run();
                else {
                    finish(false);
                    showToast(__T('Allow notifications in the browser settings'), 'error');
                }
            });
        };

        // PWA Install — Android prompt + iOS instructions
        (function () {
            const isStandalone =
                window.matchMedia('(display-mode: standalone)').matches ||
                window.navigator.standalone === true;
            if (isStandalone) {
                document.documentElement.setAttribute('data-pwa', '1');
                const btn = document.getElementById('installBtn');
                if (btn) btn.style.display = 'none';
                return;
            }

            const ua = navigator.userAgent || '';
            const isIOS = /iPad|iPhone|iPod/.test(ua) ||
                          (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
            const isSafari = /Safari/.test(ua) && !/Chrome|CriOS|FxiOS/.test(ua);

            // ---- Android / Chrome: native install prompt ----
            let deferredPrompt = null;
            window.addEventListener('beforeinstallprompt', (e) => {
                e.preventDefault();
                deferredPrompt = e;
                const installBtn = document.getElementById('installBtn');
                if (installBtn) installBtn.style.display = 'flex';
                showInstallBanner('android');
            });

            window.installPWA = function installPWA() {
                if (deferredPrompt) {
                    deferredPrompt.prompt();
                    deferredPrompt.userChoice.then((choice) => {
                        if (choice.outcome === 'accepted') {
                            hideInstallBanner();
                            const installBtn = document.getElementById('installBtn');
                            if (installBtn) installBtn.style.display = 'none';
                        }
                        deferredPrompt = null;
                    });
                    return;
                }
                if (isIOS) openIosInstallHelp();
            };

            window.addEventListener('appinstalled', () => {
                hideInstallBanner();
                const installBtn = document.getElementById('installBtn');
                if (installBtn) installBtn.style.display = 'none';
            });

            // ---- iOS: banner + modal with Safari steps ----
            function showInstallBanner(mode) {
                if (document.getElementById('pwaInstallBanner')) return;
                try {
                    if (localStorage.getItem('pwa_install_dismissed') === '1') return;
                } catch (e) {}

                const banner = document.createElement('div');
                banner.id = 'pwaInstallBanner';
                banner.style.cssText =
                    'position:fixed;left:12px;right:12px;bottom:calc(12px + env(safe-area-inset-bottom));' +
                    'background:#1a1a2e;color:#fff;border-radius:14px;padding:12px 14px;z-index:9999;' +
                    'box-shadow:0 8px 28px rgba(0,0,0,.35);display:flex;align-items:center;gap:10px;' +
                    'font-size:13px;line-height:1.35;font-family:-apple-system,BlinkMacSystemFont,sans-serif';
                banner.innerHTML =
                    '<div style="font-size:22px">📲</div>' +
                    '<div style="flex:1"><strong>' + __T('Install ProMaster') + '</strong><br>' +
                    '<span style="opacity:.85">' +
                    (mode === 'android'
                        ? 'Voeg het programma toe aan je startscherm — als een gewone app.'
                        : 'Safari → Delen → Op beginscherm') +
                    '</span></div>' +
                    '<button id="pwaInstallGo" style="background:#5b9cf6;color:#fff;border:none;' +
                    'border-radius:10px;padding:9px 12px;font-weight:700;font-size:12px;cursor:pointer">Installeren</button>' +
                    '<button id="pwaInstallX" style="background:transparent;color:#aaa;border:none;' +
                    'font-size:18px;cursor:pointer;padding:4px 6px">×</button>';
                document.body.appendChild(banner);
                document.getElementById('pwaInstallGo').onclick = () => {
                    if (deferredPrompt) installPWA();
                    else openIosInstallHelp();
                };
                document.getElementById('pwaInstallX').onclick = () => {
                    try { localStorage.setItem('pwa_install_dismissed', '1'); } catch (e) {}
                    hideInstallBanner();
                };
            }

            function hideInstallBanner() {
                const b = document.getElementById('pwaInstallBanner');
                if (b) b.remove();
            }

            window.openIosInstallHelp = function openIosInstallHelp() {
                let modal = document.getElementById('pwaIosHelp');
                if (modal) { modal.style.display = 'flex'; return; }
                modal = document.createElement('div');
                modal.id = 'pwaIosHelp';
                modal.style.cssText =
                    'display:flex;position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:10000;' +
                    'align-items:center;justify-content:center;padding:16px';
                modal.innerHTML =
                    '<div style="background:#fff;border-radius:18px;max-width:360px;width:100%;padding:22px;' +
                    'font-family:-apple-system,BlinkMacSystemFont,sans-serif;position:relative">' +
                    '<button id="pwaIosClose" style="position:absolute;right:12px;top:10px;border:none;' +
                    'background:none;font-size:22px;color:#999;cursor:pointer">×</button>' +
                    '<div style="font-size:40px;text-align:center">📲</div>' +
                    '<h2 style="margin:8px 0 4px;font-size:18px;text-align:center">' + __T('Install on iPhone') + '</h2>' +
                    '<p style="color:#666;font-size:13px;text-align:center;margin-bottom:14px">' +
                    __T('The app will open from the icon like a normal app') + '</p>' +
                    '<ol style="margin:0 0 12px 18px;font-size:14px;line-height:1.7;color:#333">' +
                    '<li>' + __T('Open the site in') + ' <strong>Safari</strong> (geen Chrome)</li>' +
                    '<li>Tik onderaan op <strong>Delen</strong> <span style="font-size:16px">⬆️</span></li>' +
                    '<li>' + __T('Choose') + ' <strong>Op beginscherm</strong></li>' +
                    '<li>Tik op <strong>Toevoegen</strong></li>' +
                    '</ol>' +
                    '<p style="font-size:12px;color:#888;background:#f5f7fa;border-radius:10px;padding:10px;' +
                    'margin:0 0 14px">' + __T('After install open CRM from the icon') + ' <strong>ProMaster</strong> — ' +
                    'volledig scherm, zonder adresbalk.</p>' +
                    '<button id="pwaIosOk" style="width:100%;background:#1a1a2e;color:#fff;border:none;' +
                    'border-radius:12px;padding:12px;font-size:15px;font-weight:700;cursor:pointer">' + __T('OK') + '</button>' +
                    '</div>';
                document.body.appendChild(modal);
                const close = () => { modal.style.display = 'none'; };
                document.getElementById('pwaIosClose').onclick = close;
                document.getElementById('pwaIosOk').onclick = close;
                modal.addEventListener('click', (e) => { if (e.target === modal) close(); });
            };

            // iOS Safari (not installed) — show banner after short delay
            if (isIOS && isSafari) {
                setTimeout(() => showInstallBanner('ios'), 1800);
                // topbar 📲 opens help
                const btn = document.getElementById('installBtn');
                if (btn) {
                    btn.style.display = 'flex';
                    btn.title = __T('Install on iPhone');
                }
            }
        })();
        
        // Maintenance reminders
        function checkMaintenanceReminders() {
            fetch('/api/maintenance/reminders').then(r => r.json()).then(items => {
                if (items.length === 0) return;
                const overdue = items.filter(i => i.overdue);
                const soon = items.filter(i => !i.overdue);
                if (overdue.length > 0 || soon.length > 0) {
                    const btn = document.getElementById('notifBtn');
                    btn.classList.add('has-notif');
                    // Add maintenance badge to nav
                    const navLink = document.querySelector('a[href="/maintenance-calendar"]');
                    if (navLink && !navLink.querySelector('.maint-badge')) {
                        const badge = document.createElement('span');
                        badge.className = 'maint-badge';
                        badge.style.cssText = 'background:#e74c3c;color:white;font-size:10px;padding:1px 5px;border-radius:10px;margin-left:4px;font-weight:bold';
                        badge.textContent = items.length;
                        navLink.appendChild(badge);
                    }
                }
            }).catch(() => {});
        }
        checkMaintenanceReminders();
        setInterval(checkMaintenanceReminders, 120000);
        
        // Global Search
        const searchInput = document.getElementById('globalSearch');
        const searchDropdown = document.getElementById('searchDropdown');
        let searchTimeout;
        
        if (searchInput) {
            searchInput.addEventListener('input', function() {
                clearTimeout(searchTimeout);
                const q = this.value.trim();
                if (q.length < 2) {
                    searchDropdown.style.display = 'none';
                    return;
                }
                searchTimeout = setTimeout(() => {
                    fetch(`/api/search?q=${encodeURIComponent(q)}`)
                        .then(r => r.json())
                        .then(data => {
                            if (data.results.length === 0) {
                                searchDropdown.innerHTML = '<div style="padding:20px;text-align:center;color:#999;font-size:13px">' + __T('No results') + '</div>';
                            } else {
                                let html = '';
                                data.results.slice(0, 8).forEach(r => {
                                    html += `<a href="${esc(r.url)}" style="display:flex;align-items:center;gap:12px;padding:12px 16px;border-bottom:1px solid #f0f2f5;text-decoration:none;color:#333;transition:background 0.15s" onmouseover="this.style.background='#f8f9fc'" onmouseout="this.style.background='transparent'">
                                        <span style="font-size:18px;width:24px;text-align:center">${esc(r.icon)}</span>
                                        <div style="flex:1;min-width:0">
                                            <div style="font-weight:600;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(r.title)}</div>
                                            <div style="font-size:11px;color:#888;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(r.subtitle)}</div>
                                        </div>
                                    </a>`;
                                });
                                html += `<a href="/search?q=${encodeURIComponent(q)}" style="display:block;padding:12px;text-align:center;color:#5b9cf6;font-size:13px;font-weight:600;text-decoration:none;border-top:1px solid #eee">' + __T('View all results') + ' →</a>`;
                                searchDropdown.innerHTML = html;
                            }
                            searchDropdown.style.display = 'block';
                        });
                }, 300);
            });
            
            document.addEventListener('click', function(e) {
                if (!searchInput.contains(e.target) && !searchDropdown.contains(e.target)) {
                    searchDropdown.style.display = 'none';
                }
            });
            
            searchInput.addEventListener('keydown', function(e) {
                if (e.key === 'Enter' && this.value.trim().length >= 2) {
                    window.location.href = `/search?q=${encodeURIComponent(this.value.trim())}`;
                }
            });
        }
        
        // Dark Mode
        function toggleDarkMode() {
            document.body.classList.toggle('dark-mode');
            const isDark = document.body.classList.contains('dark-mode');
            localStorage.setItem('darkMode', isDark);
            document.querySelector('.dark-toggle').textContent = isDark ? '☀️' : '🌙';
        }
        
        // Load dark mode preference
        if (localStorage.getItem('darkMode') === 'true') {
            document.body.classList.add('dark-mode');
            document.querySelector('.dark-toggle').textContent = '☀️';
        }
        
        
        // Audio unlock: browsers block sound until user gesture
        (function(){
            var unlocked = false;
            function unlockAudio(){
                if (unlocked) return;
                unlocked = true;
                try {
                    var Ctx = window.AudioContext || window.webkitAudioContext;
                    if (Ctx) {
                        var c = new Ctx();
                        if (c.state === 'suspended') { c.resume(); }
                        // silent blip to prime
                        var o = c.createOscillator();
                        var g = c.createGain();
                        g.gain.value = 0;
                        o.connect(g); g.connect(c.destination);
                        o.start(0); o.stop(0.01);
                        window.__audioCtx = c;
                    }
                } catch (e) {}
            }
            ['click', 'touchstart', 'keydown'].forEach(function(ev){
                document.addEventListener(ev, unlockAudio, {once: true, passive: true});
            });
        })();

        // Toast Notifications
        function showToast(message, type = 'info') {
            const container = document.querySelector('.toast-container') || createToastContainer();
            const toast = document.createElement('div');
            toast.className = `toast toast-${type}`;
            toast.textContent = message;
            container.appendChild(toast);
            
            setTimeout(() => toast.classList.add('show'), 10);
            setTimeout(() => {
                toast.classList.remove('show');
                setTimeout(() => toast.remove(), 300);
            }, 3000);
        }
        
        function createToastContainer() {
            const container = document.createElement('div');
            container.className = 'toast-container';
            document.body.appendChild(container);
            return container;
        }
        
        // Convert flash messages to toasts
        document.querySelectorAll('.alert').forEach(alert => {
            const type = alert.classList.contains('alert-success') ? 'success' : 
                        alert.classList.contains('alert-error') ? 'error' : 'info';
            showToast(alert.textContent, type);
            alert.style.display = 'none';
        });
    