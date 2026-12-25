/* Compress photos in the browser before upload.
 * Phone JPEGs are 4–17 MB; the form only needs ~1600 px / q0.82.
 * That turns a 60-second upload into a few seconds on factory Wi-Fi.
 * Hooked on every <input type="file" accept*="image">: change → replace files.
 */
(function () {
  'use strict';

  var MAX_SIDE = 1600;
  var QUALITY = 0.82;
  var SKIP_BYTES = 250 * 1024;
  var supported = typeof HTMLCanvasElement !== 'undefined' &&
                  HTMLCanvasElement.prototype.toBlob &&
                  typeof DataTransfer !== 'undefined';
  if (!supported) return;

  function compressOne(file) {
    return new Promise(function (resolve) {
      if (!file || !file.type || file.type.indexOf('image/') !== 0 ||
          file.size < SKIP_BYTES || file.type === 'image/gif') {
        resolve(file);
        return;
      }
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        try {
          var w = img.naturalWidth || img.width;
          var h = img.naturalHeight || img.height;
          if (!w || !h) {
            URL.revokeObjectURL(url);
            resolve(file);
            return;
          }
          var scale = Math.min(1, MAX_SIDE / Math.max(w, h));
          var cw = Math.max(1, Math.round(w * scale));
          var ch = Math.max(1, Math.round(h * scale));
          var canvas = document.createElement('canvas');
          canvas.width = cw;
          canvas.height = ch;
          var ctx = canvas.getContext('2d');
          // Белый фон для прозрачных PNG/WebP, иначе JPEG даёт чёрный фон!
          ctx.fillStyle = '#ffffff';
          ctx.fillRect(0, 0, cw, ch);
          ctx.drawImage(img, 0, 0, cw, ch);
          URL.revokeObjectURL(url);
          canvas.toBlob(function (blob) {
            if (!blob || blob.size >= file.size) {
              resolve(file);
              return;
            }
            var name = (file.name || 'photo.jpg').replace(/\.[^.]+$/, '') + '.jpg';
            resolve(new File([blob], name, { type: 'image/jpeg', lastModified: Date.now() }));
          }, 'image/jpeg', QUALITY);
        } catch (e) {
          try { URL.revokeObjectURL(url); } catch (e2) {}
          resolve(file);
        }
      };
      img.onerror = function () {
        URL.revokeObjectURL(url);
        resolve(file);
      };
      img.src = url;
    });
  }

  function compressInput(input) {
    if (!input || !input.files || !input.files.length || input.dataset.cmpBusy === '1') {
      return Promise.resolve();
    }
    var accept = (input.getAttribute('accept') || '').toLowerCase();
    if (accept && accept.indexOf('image') === -1 && accept.indexOf('*') === -1) {
      return Promise.resolve();
    }
    input.dataset.cmpBusy = '1';
    var files = Array.prototype.slice.call(input.files);
    return Promise.all(files.map(compressOne)).then(function (out) {
      var dt = new DataTransfer();
      out.forEach(function (f) { dt.items.add(f); });
      input.files = dt.files;
      input.dataset.cmpBusy = '0';
      try {
        input.dispatchEvent(new Event('change', { bubbles: true }));
      } catch (e) {}
    }).catch(function () {
      input.dataset.cmpBusy = '0';
    });
  }

  document.addEventListener('change', function (e) {
    var t = e.target;
    if (t && t.tagName === 'INPUT' && t.type === 'file' &&
        t.files && t.files.length &&
        Array.prototype.some.call(t.files, function (f) {
          return f.type && f.type.indexOf('image/') === 0 && f.size >= SKIP_BYTES;
        })) {
      compressInput(t);
    }
  }, true);
})();
