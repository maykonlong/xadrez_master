/**
 * Chess Pro Assistant - Background Service Worker (MV3)
 * Proxies API calls to local or remote backend servers (avoids Mixed Content on HTTPS pages).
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
