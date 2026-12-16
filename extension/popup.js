/**
 * Chess Pro Assistant - Popup Script
 * Manages local/remote server settings (chrome.storage.sync) and quick FEN study analysis.
 */
(function () {
  'use strict';

  var DEFAULT_SERVER = 'http://127.0.0.1:8000';

  var serverUrlEl = document.getElementById('serverUrl');
  var apiTokenEl = document.getElementById('apiToken');
  var autoAnalyzeEl = document.getElementById('autoAnalyze');
  var onlyMyTurnEl = document.getElementById('onlyMyTurn');
  var autoStartWhiteEl = document.getElementById('autoStartWhite');
  var deepModeEl = document.getElementById('deepMode');
  var showTop3El = document.getElementById('showTop3');
  var showThreatEl = document.getElementById('showThreat');
  var btnSave = document.getElementById('btnSave');
  var btnOpenConfig = document.getElementById('btnOpenConfig');
  var btnOpenStudy = document.getElementById('btnOpenStudy');
  var connStatus = document.getElementById('connStatus');
  var statusDot = document.getElementById('statusDot');
  var fenInput = document.getElementById('fenInput');
  var btnAnalyzeFen = document.getElementById('btnAnalyzeFen');
  var btnOpenFenStudy = document.getElementById('btnOpenFenStudy');
  var fenResult = document.getElementById('fenResult');

  function normalizeUrl(raw) {
    var u = String(raw || '').trim().replace(/\/+$/, '');
    if (!u) return DEFAULT_SERVER;
    if (!/^https?:\/\//i.test(u)) u = 'https://' + u;
    return u;
  }

  function setStatus(ok, text) {
    connStatus.className = 'status ' + (ok ? 'ok' : 'err');
    connStatus.textContent = text;
    statusDot.className = 'dot ' + (ok ? 'ok' : 'err');
  }

  function requestHostPermission(serverUrl, cb) {
    try {
      var parsed = new URL(serverUrl);
      var originPattern = parsed.origin + '/*';
      if (parsed.hostname === '127.0.0.1' || parsed.hostname === 'localhost') {
        cb(true);
        return;
      }
      if (!chrome.permissions || !chrome.permissions.request) {
        cb(true);
        return;
      }
      chrome.permissions.contains({ origins: [originPattern] }, function (has) {
        if (has) { cb(true); return; }
        chrome.permissions.request({ origins: [originPattern] }, function (granted) {
          cb(!!granted);
        });
      });
    } catch (_e) {
      cb(false);
    }
  }

  function apiCall(serverUrl, path, method, token, body, cb) {
    var headers = {};
    if (body) headers['Content-Type'] = 'application/json';
    if (token) headers['X-API-Key'] = token;
    chrome.runtime.sendMessage(
      {
        type: 'CHESS_PRO_API',
        url: serverUrl + path,
        method: method || 'GET',
        headers: headers,
        body: body
      },
      function (res) {
        if (chrome.runtime.lastError || !res) {
          cb({ ok: false, status: 0, error: 'Erro de comunicação interna da extensão.' });
          return;
        }
        cb(res);
      }
    );
  }

  function testConnection(serverUrl, token) {
    setStatus(true, 'Testando conexão...');
    apiCall(serverUrl, '/health', 'GET', token, null, function (res) {
      if (!res.ok || !res.data) {
        setStatus(false, 'Servidor offline ou inacessível em ' + serverUrl);
        return;
      }
      var d = res.data;
      if (!d.engine_ready) {
        setStatus(false, 'Servidor online, mas Stockfish não está pronto.');
        return;
      }
      if (d.auth_required && !token) {
        setStatus(false, 'Servidor online, mas exige Token de acesso remoto.');
        return;
      }
      var hw = (d.threads ? ' · ' + d.threads + ' threads' : '') + (d.hash_mb ? ' · ' + d.hash_mb + 'MB' : '');
      setStatus(true, 'Conectado! Stockfish v' + (d.version || '2.1') + hw);
    });
  }

  // Load saved settings
  chrome.storage.sync.get(
    {
      serverUrl: DEFAULT_SERVER,
      apiToken: '',
      autoAnalyze: true,
      onlyMyTurn: true,
      autoStartWhite: true,
      deepMode: false,
      showTop3Arrows: true,
      showThreatArrow: true
    },
    function (items) {
      serverUrlEl.value = items.serverUrl || DEFAULT_SERVER;
      apiTokenEl.value = items.apiToken || '';
      autoAnalyzeEl.checked = items.autoAnalyze !== false;
      onlyMyTurnEl.checked = items.onlyMyTurn !== false;
      autoStartWhiteEl.checked = items.autoStartWhite !== false;
      deepModeEl.checked = !!items.deepMode;
      showTop3El.checked = items.showTop3Arrows !== false;
      showThreatEl.checked = items.showThreatArrow !== false;
      testConnection(normalizeUrl(serverUrlEl.value), apiTokenEl.value.trim());
    }
  );

  btnSave.addEventListener('click', function () {
    var url = normalizeUrl(serverUrlEl.value);
    var token = apiTokenEl.value.trim();
    serverUrlEl.value = url;

    requestHostPermission(url, function (granted) {
      if (!granted) {
        setStatus(false, 'Permissão de acesso ao host remoto não concedida.');
        return;
      }
      chrome.storage.sync.set(
        {
          serverUrl: url,
          apiToken: token,
          autoAnalyze: autoAnalyzeEl.checked,
          onlyMyTurn: onlyMyTurnEl.checked,
          autoStartWhite: autoStartWhiteEl.checked,
          deepMode: deepModeEl.checked,
          showTop3Arrows: showTop3El.checked,
          showThreatArrow: showThreatEl.checked,
          localOverrideAt: Date.now()
        },
        function () {
          testConnection(url, token);
        }
      );
    });
  });

  btnOpenConfig.addEventListener('click', function () {
    var url = normalizeUrl(serverUrlEl.value);
    chrome.tabs.create({ url: url + '/' });
  });

  if (btnOpenStudy) {
    btnOpenStudy.addEventListener('click', function () {
      var url = normalizeUrl(serverUrlEl.value);
      chrome.tabs.create({ url: url + '/estudo' });
    });
  }

  if (btnOpenFenStudy) {
    btnOpenFenStudy.addEventListener('click', function () {
      var url = normalizeUrl(serverUrlEl.value);
      var fen = fenInput.value.trim();
      var target = fen ? (url + '/estudo?fen=' + encodeURIComponent(fen)) : (url + '/estudo');
      chrome.tabs.create({ url: target });
    });
  }

  btnAnalyzeFen.addEventListener('click', function () {
    var fen = fenInput.value.trim();
    if (!fen) {
      fenResult.className = 'fen-result visible';
      fenResult.textContent = 'Cole uma string FEN válida acima.';
      return;
    }
    var url = normalizeUrl(serverUrlEl.value);
    var token = apiTokenEl.value.trim();
    btnAnalyzeFen.disabled = true;
    btnAnalyzeFen.textContent = 'Analisando...';
    fenResult.className = 'fen-result visible';
    fenResult.textContent = 'Consultando Stockfish Super-GM...';

    apiCall(
      url,
      '/best-move',
      'POST',
      token,
      {
        fen: fen,
        site: 'study',
        multipv: deepModeEl.checked ? 1 : (showTop3El.checked ? 3 : 1),
        include_threat: showThreatEl.checked,
        deep_mode: deepModeEl.checked
      },
      function (res) {
        btnAnalyzeFen.disabled = false;
        btnAnalyzeFen.textContent = 'Analisar posição';

        fenResult.textContent = '';
        if (!res.ok || !res.data) {
          var errMsg = (res.data && res.data.display) || res.error || 'Falha na análise.';
          fenResult.textContent = errMsg.replace(/\*\*/g, '');
          return;
        }
        var d = res.data;

        // Eval bar
        var track = document.createElement('div');
        track.className = 'fen-eval-track';
        var fill = document.createElement('div');
        fill.className = 'fen-eval-white';
        fill.style.width = (typeof d.eval_bar === 'number' ? d.eval_bar : 50) + '%';
        track.appendChild(fill);
        fenResult.appendChild(track);

        // Context pills (Phase, Opening / Syzygy, Motifs)
        var pills = document.createElement('div');
        pills.className = 'fen-pills';
        function addPill(cls, txt) {
          var sp = document.createElement('span');
          sp.className = 'fen-pill ' + cls;
          sp.textContent = txt;
          pills.appendChild(sp);
        }
        if (d.depth) addPill('', 'd' + d.depth);
        if (d.phase) addPill('', d.phase);
        if (d.tablebase) addPill('gold', 'Tablebase 7p');
        else if (d.opening && d.opening.name) addPill('open', (d.opening.eco ? d.opening.eco + ' · ' : '') + d.opening.name);
        (d.motifs || []).slice(0, 3).forEach(function (m) {
          addPill(m === 'Lance único' || m === 'Sacrifício tático' ? 'gold' : 'green', m);
        });
        if (pills.childNodes.length) fenResult.appendChild(pills);

        if (d.wdl && typeof d.wdl.win === 'number') {
          var wdlEl = document.createElement('div');
          wdlEl.className = 'fen-wdl';
          wdlEl.textContent = 'WDL: V ' + Math.round(d.wdl.win) + '% · E ' + Math.round(d.wdl.draw) + '% · D ' + Math.round(d.wdl.loss) + '%';
          fenResult.appendChild(wdlEl);
        }

        var moveLine = document.createElement('div');
        moveLine.className = 'fen-move';
        moveLine.textContent = (d.display || '').replace(/\*\*/g, '') + (d.eval ? '  [' + d.eval + ']' : '');
        fenResult.appendChild(moveLine);

        var coachEl = document.createElement('div');
        coachEl.className = 'fen-coach';
        coachEl.textContent = d.coach || '';
        if (d.coach) fenResult.appendChild(coachEl);

        if (d.threat && d.threat.description) {
          var thEl = document.createElement('div');
          thEl.className = 'fen-threat';
          thEl.textContent = '⚠ ' + d.threat.description.replace(/\*\*/g, '');
          fenResult.appendChild(thEl);
        }

        if (Array.isArray(d.pv_pt) && d.pv_pt.length) {
          var pvEl = document.createElement('div');
          pvEl.className = 'fen-pv';
          pvEl.textContent = 'Linha: ' + d.pv_pt.join(' → ');
          fenResult.appendChild(pvEl);
        }

        if (Array.isArray(d.candidates) && d.candidates.length > 1) {
          var list = document.createElement('div');
          list.className = 'fen-cands';
          d.candidates.forEach(function (c) {
            var row = document.createElement('div');
            row.className = 'fen-cand';
            var left = document.createElement('span');
            left.textContent = '#' + c.rank + ' ' + c.pt_san + ' (' + c.from + '→' + c.to + ')';
            var right = document.createElement('span');
            right.textContent = c.eval + (c.eval_diff ? ' (' + c.eval_diff + ')' : '');
            row.appendChild(left);
            row.appendChild(right);
            list.appendChild(row);
          });
          fenResult.appendChild(list);
        }

        // Async AI Coach enrichment without delaying result
        if (d.ai_available && d.candidates && d.candidates[0]) {
          var top = d.candidates[0];
          apiCall(
            url,
            '/explain',
            'POST',
            token,
            {
              fen: fen,
              pt_san: top.pt_san,
              from_sq: top.from,
              to_sq: top.to,
              eval_str: d.eval || 'N/A',
              phase: d.phase || 'Meio-jogo',
              opening_name: d.opening ? d.opening.name : '',
              motifs: d.motifs || [],
              pv_pt: d.pv_pt || [],
              threat_san: d.threat ? d.threat.pt_san : '',
              tb_summary: d.tb_summary || ''
            },
            function (exRes) {
              if (exRes && exRes.ok && exRes.data && exRes.data.coach) {
                coachEl.textContent = exRes.data.coach;
                if (!coachEl.parentNode) fenResult.insertBefore(coachEl, moveLine.nextSibling);
              }
            }
          );
        }
      }
    );
  });
})();
