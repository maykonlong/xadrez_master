/**
 * Chess Pro Assistant v4.0 - Background Service Worker (MV3)
 * Proxies standard API calls and progressive SSE streaming (/best-move-stream)
 * to local or remote backend servers (zero Mixed Content issues on HTTPS pages).
 */
'use strict';

chrome.runtime.onMessage.addListener(function (msg, _sender, sendResponse) {
  if (!msg || msg.type !== 'CHESS_PRO_API') return false;

  var url = String(msg.url || '');
  if (!/^https?:\/\//i.test(url)) {
    sendResponse({ ok: false, status: 0, error: 'URL de servidor inválida.' });
    return false;
  }

  var headers = Object.assign({}, msg.headers || {});
  var options = {
    method: msg.method || 'GET',
    headers: headers
  };
  if (msg.body !== undefined && msg.body !== null) {
    options.body = typeof msg.body === 'string' ? msg.body : JSON.stringify(msg.body);
  }

  fetch(url, options)
    .then(function (res) {
      return res.text().then(function (text) {
        var parsed = null;
        try { parsed = JSON.parse(text); } catch (_e) { parsed = null; }
        sendResponse({
          ok: res.ok,
          status: res.status,
          data: parsed,
          raw: parsed ? undefined : text
        });
      });
    })
    .catch(function (err) {
      sendResponse({
        ok: false,
        status: 0,
        error: err && err.message ? err.message : 'Falha de conexão com o servidor.'
      });
    });

  return true;
});

// Progressive SSE streaming channel for ~100ms initial arrows
chrome.runtime.onConnect.addListener(function (port) {
  if (!port || port.name !== 'chess-pro-stream') return;
  var controller = null;
  var closed = false;

  port.onDisconnect.addListener(function () {
    closed = true;
    if (controller) {
      try { controller.abort(); } catch (_e) {}
    }
  });

  port.onMessage.addListener(function (msg) {
    if (!msg || msg.type !== 'START_STREAM') return;
    var url = String(msg.url || '');
    if (!/^https?:\/\//i.test(url)) {
      if (!closed) port.postMessage({ type: 'error', status: 0, error: 'URL inválida.' });
      return;
    }

    controller = new AbortController();
    fetch(url, {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, msg.headers || {}),
      body: JSON.stringify(msg.body || {}),
      signal: controller.signal
    })
      .then(function (res) {
        if (!res.ok) {
          return res.json().catch(function () { return null; }).then(function (data) {
            if (!closed) port.postMessage({ type: 'error', status: res.status, data: data, error: 'HTTP ' + res.status });
          });
        }
        if (!res.body || !res.body.getReader) {
          return res.json().then(function (data) {
            if (!closed) port.postMessage({ type: 'final', data: data });
          });
        }
        var reader = res.body.getReader();
        var decoder = new TextDecoder();
        var buffer = '';

        function pump() {
          return reader.read().then(function (chunk) {
            if (closed) return;
            if (chunk.done) {
              if (!closed) port.postMessage({ type: 'done' });
              return;
            }
            buffer += decoder.decode(chunk.value, { stream: true });
            var blocks = buffer.split('\n\n');
            buffer = blocks.pop();
            blocks.forEach(function (blk) {
              var m = blk.match(/^data:\s*(.+)$/m);
              if (!m) return;
              try {
                var parsed = JSON.parse(m[1]);
                if (!closed) port.postMessage(parsed);
              } catch (_e) {}
            });
            return pump();
          });
        }
        return pump();
      })
      .catch(function (err) {
        if (closed || (err && err.name === 'AbortError')) return;
        port.postMessage({ type: 'error', status: 0, error: err && err.message ? err.message : 'Falha de conexão.' });
      });
  });
});
