/**
 * Chess Pro Assistant v3.0 - Super-GM Pro Content Script (Chess.com + Lichess)
 * - Instant arrows (/best-move) + Async AI Coach enrichment (/explain)
 * - Smart turn engine: White auto-start, opponent move-diff, En Passant & permanent castling loss
 * - Background Pondering (/ponder) while opponent thinks (<10ms cache hits)
 * - Opponent blunder/mistake detector (?? / ?), numbered PV sequence arrows on hover
 * - Draggable card with saved position + SPA Watchdog (auto-reconnects between games without F5)
 */
(function () {
  'use strict';

  var DEFAULT_API = 'http://127.0.0.1:8000';
  var INITIAL_PLACEMENT = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR';

  var settings = {
    serverUrl: DEFAULT_API,
    apiToken: '',
    autoAnalyze: true,
    onlyMyTurn: true,
    autoStartWhite: true,
    enablePonder: true,
    deepMode: false,
    showTop3Arrows: true,
    showThreatArrow: true,
    localOverrideAt: 0
  };

  var site = location.hostname.indexOf('lichess') >= 0 ? 'lichess.org' : 'www.chess.com';
  var PIECE_LETTER = { pawn: 'p', knight: 'n', bishop: 'b', rook: 'r', queen: 'q', king: 'k' };
  var FILES = 'abcdefgh';

  // Game & board tracking state
  var lastStableRows = null;
  var lastStablePlacement = '';
  var lastKnownTurn = 'w';
  var lastEpSquare = '-';
  var castlingLost = { K: false, Q: false, k: false, q: false };
  var recentFens = [];
  var lastEvalCp = null;
  var lastAnalysis = null;
  var lastPos = null;
  var lastPonderedFen = '';

  function resetGameState() {
    lastStableRows = null;
    lastStablePlacement = '';
    lastKnownTurn = 'w';
    lastEpSquare = '-';
    castlingLost = { K: false, Q: false, k: false, q: false };
    recentFens = [];
    lastEvalCp = null;
    lastFenSent = '';
    lastPonderedFen = '';
  }

  // ---------- Settings sync ----------
  function normalizeUrl(raw) {
    var u = String(raw || '').trim().replace(/\/+$/, '');
    return u || DEFAULT_API;
  }

  function saveLocalSettings(patch) {
    var next = Object.assign({}, patch, { localOverrideAt: Date.now() });
    Object.keys(next).forEach(function (k) { settings[k] = next[k]; });
    updateHeaderButtons();
    if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.sync) {
      chrome.storage.sync.set(next);
    }
  }

  function applyServerUx(ux) {
    if (!ux || typeof ux !== 'object') return;
    var serverTs = Number(ux.config_updated_at || 0);
    if (serverTs <= 0 || serverTs <= (settings.localOverrideAt || 0)) return;

    settings.autoAnalyze = ux.auto_analyze !== false;
    settings.onlyMyTurn = ux.only_my_turn !== false;
    settings.autoStartWhite = ux.auto_start_white !== false;
    settings.enablePonder = ux.enable_ponder !== false;
    settings.showTop3Arrows = ux.show_top3_arrows !== false;
    settings.showThreatArrow = ux.show_threat_arrow !== false;
    settings.deepMode = !!ux.deep_mode_default;
    settings.localOverrideAt = serverTs;

    if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.sync) {
      chrome.storage.sync.set({
        autoAnalyze: settings.autoAnalyze,
        onlyMyTurn: settings.onlyMyTurn,
        autoStartWhite: settings.autoStartWhite,
        enablePonder: settings.enablePonder,
        showTop3Arrows: settings.showTop3Arrows,
        showThreatArrow: settings.showThreatArrow,
        deepMode: settings.deepMode,
        localOverrideAt: serverTs
      });
    }
    updateHeaderButtons();
    if (lastAnalysis && lastPos) {
      drawArrows(lastAnalysis.candidates, lastAnalysis.threat, lastPos.flipped, null);
    }
  }

  function loadSettings(cb) {
    if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.sync) {
      chrome.storage.sync.get(
        {
          serverUrl: DEFAULT_API,
          apiToken: '',
          autoAnalyze: true,
          onlyMyTurn: true,
          autoStartWhite: true,
          enablePonder: true,
          deepMode: false,
          showTop3Arrows: true,
          showThreatArrow: true,
          localOverrideAt: 0
        },
        function (items) {
          settings.serverUrl = normalizeUrl(items.serverUrl);
          settings.apiToken = String(items.apiToken || '').trim();
          settings.autoAnalyze = items.autoAnalyze !== false;
          settings.onlyMyTurn = items.onlyMyTurn !== false;
          settings.autoStartWhite = items.autoStartWhite !== false;
          settings.enablePonder = items.enablePonder !== false;
          settings.deepMode = !!items.deepMode;
          settings.showTop3Arrows = items.showTop3Arrows !== false;
          settings.showThreatArrow = items.showThreatArrow !== false;
          settings.localOverrideAt = Number(items.localOverrideAt || 0);
          updateHeaderButtons();
          if (cb) cb();
        }
      );
      chrome.storage.onChanged.addListener(function (changes, area) {
        if (area !== 'sync') return;
        if (changes.serverUrl) settings.serverUrl = normalizeUrl(changes.serverUrl.newValue);
        if (changes.apiToken) settings.apiToken = String(changes.apiToken.newValue || '').trim();
        if (changes.autoAnalyze) settings.autoAnalyze = changes.autoAnalyze.newValue !== false;
        if (changes.onlyMyTurn) settings.onlyMyTurn = changes.onlyMyTurn.newValue !== false;
        if (changes.autoStartWhite) settings.autoStartWhite = changes.autoStartWhite.newValue !== false;
        if (changes.enablePonder) settings.enablePonder = changes.enablePonder.newValue !== false;
        if (changes.deepMode) settings.deepMode = !!changes.deepMode.newValue;
        if (changes.showTop3Arrows) settings.showTop3Arrows = changes.showTop3Arrows.newValue !== false;
        if (changes.showThreatArrow) settings.showThreatArrow = changes.showThreatArrow.newValue !== false;
        if (changes.localOverrideAt) settings.localOverrideAt = Number(changes.localOverrideAt.newValue || 0);
        updateHeaderButtons();
        if (lastAnalysis && lastPos) {
          drawArrows(lastAnalysis.candidates, lastAnalysis.threat, lastPos.flipped, null);
        }
      });
    } else if (cb) {
      cb();
    }
  }

  // ---------- API transport ----------
  function apiRequest(path, method, body, cb) {
    var url = settings.serverUrl + path;
    var headers = {};
    if (body) headers['Content-Type'] = 'application/json';
    if (settings.apiToken) headers['X-API-Key'] = settings.apiToken;

    if (typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.sendMessage) {
      chrome.runtime.sendMessage(
        { type: 'CHESS_PRO_API', url: url, method: method || 'GET', headers: headers, body: body },
        function (res) {
          if (chrome.runtime.lastError || !res) {
            if (cb) cb({ ok: false, status: 0, error: 'Falha interna da extensão.' });
            return;
          }
          if (cb) cb(res);
        }
      );
      return;
    }

    fetch(url, {
      method: method || 'GET',
      headers: headers,
      body: body ? JSON.stringify(body) : undefined
    })
      .then(function (r) {
        return r.json().then(function (d) { if (cb) cb({ ok: r.ok, status: r.status, data: d }); });
      })
      .catch(function (err) {
        if (cb) cb({ ok: false, status: 0, error: err && err.message ? err.message : 'Servidor offline' });
      });
  }

  function apiStream(path, body, onPartial, onFinal, onError) {
    var url = settings.serverUrl + path;
    var headers = {};
    if (settings.apiToken) headers['X-API-Key'] = settings.apiToken;

    if (typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.connect) {
      var finished = false;
      var port = chrome.runtime.connect({ name: 'chess-pro-stream' });
      port.onMessage.addListener(function (msg) {
        if (!msg) return;
        if (msg.type === 'partial' && msg.data && onPartial) {
          onPartial(msg.data);
        } else if (msg.type === 'final' && msg.data) {
          finished = true;
          try { port.disconnect(); } catch (_e) {}
          if (onFinal) onFinal(msg.data);
        } else if (msg.type === 'error') {
          finished = true;
          try { port.disconnect(); } catch (_e) {}
          if (onError) onError(msg);
        } else if (msg.type === 'done' && !finished) {
          finished = true;
          try { port.disconnect(); } catch (_e) {}
        }
      });
      port.onDisconnect.addListener(function () {
        if (!finished && onError) {
          finished = true;
          onError({ status: 0, error: 'Stream desconectado.' });
        }
      });
      port.postMessage({ type: 'START_STREAM', url: url, headers: headers, body: body });
      return function cancelStream() {
        finished = true;
        try { port.disconnect(); } catch (_e) {}
      };
    }

    // Fallback to standard /best-move if connect() unavailable
    apiRequest('/best-move', 'POST', body, function (res) {
      if (res && res.ok && res.data) { if (onFinal) onFinal(res.data); }
      else if (onError) onError(res || { status: 0 });
    });
    return function () {};
  }

  // ---------- Board, En Passant, Castling & Smart Turn Helpers ----------
  function boardArray() {
    var rows = [];
    for (var r = 0; r < 8; r++) rows.push(['', '', '', '', '', '', '', '']);
    return rows;
  }

  function cloneRows(rows) {
    return rows.map(function (row) { return row.slice(); });
  }

  function placementFromRows(rows) {
    var parts = [];
    for (var r = 7; r >= 0; r--) {
      var line = '';
      var empty = 0;
      for (var f = 0; f < 8; f++) {
        var p = rows[r][f];
        if (!p) { empty++; continue; }
        if (empty) { line += empty; empty = 0; }
        line += p;
      }
      if (empty) line += empty;
      parts.push(line);
    }
    return parts.join('/');
  }

  function updateCastlingLoss(rows) {
    if (rows[0][4] !== 'K') { castlingLost.K = true; castlingLost.Q = true; }
    if (rows[0][7] !== 'R') castlingLost.K = true;
    if (rows[0][0] !== 'R') castlingLost.Q = true;
    if (rows[7][4] !== 'k') { castlingLost.k = true; castlingLost.q = true; }
    if (rows[7][7] !== 'r') castlingLost.k = true;
    if (rows[7][0] !== 'r') castlingLost.q = true;
  }

  function inferCastlingRights(rows) {
    var rights = '';
    if (!castlingLost.K && rows[0][4] === 'K' && rows[0][7] === 'R') rights += 'K';
    if (!castlingLost.Q && rows[0][4] === 'K' && rows[0][0] === 'R') rights += 'Q';
    if (!castlingLost.k && rows[7][4] === 'k' && rows[7][7] === 'r') rights += 'k';
    if (!castlingLost.q && rows[7][4] === 'k' && rows[7][0] === 'r') rights += 'q';
    return rights || '-';
  }

  function fenFromPlacement(placement, rows, turn, castling, ep) {
    var castleStr = castling || inferCastlingRights(rows);
    return placement + ' ' + turn + ' ' + castleStr + ' ' + (ep || '-') + ' 0 1';
  }

  function parseClasses(el) {
    var cls = (el.className && el.className.baseVal !== undefined ? el.className.baseVal : el.className) || '';
    return String(cls).split(/\s+/);
  }

  function hasBothKings(rows) {
    var wk = 0;
    var bk = 0;
    for (var r = 0; r < 8; r++) {
      for (var f = 0; f < 8; f++) {
        if (rows[r][f] === 'K') wk++;
        else if (rows[r][f] === 'k') bk++;
      }
    }
    return wk === 1 && bk === 1;
  }

  function otherColor(c) {
    return c === 'w' ? 'b' : 'w';
  }

  function inspectDiff(prevRows, currRows) {
    if (!prevRows) return { turn: null, ep: '-' };
    var whiteAppeared = 0;
    var blackAppeared = 0;
    var totalChanged = 0;
    var epSquare = '-';

    for (var r = 0; r < 8; r++) {
      for (var f = 0; f < 8; f++) {
        var prev = prevRows[r][f];
        var curr = currRows[r][f];
        if (prev === curr) continue;
        totalChanged++;
        if (curr) {
          if (curr === curr.toUpperCase()) whiteAppeared++;
          else blackAppeared++;
        }
      }
    }

    if (totalChanged === 0 || totalChanged > 4) return { turn: null, ep: '-' };

    // Detect exact En Passant square on double pawn push
    if (totalChanged === 2) {
      for (var f2 = 0; f2 < 8; f2++) {
        if (prevRows[1][f2] === 'P' && currRows[1][f2] === '' && currRows[3][f2] === 'P' && prevRows[3][f2] === '') {
          epSquare = FILES[f2] + '3';
          break;
        }
        if (prevRows[6][f2] === 'p' && currRows[6][f2] === '' && currRows[4][f2] === 'p' && prevRows[4][f2] === '') {
          epSquare = FILES[f2] + '6';
          break;
        }
      }
    }

    var turn = null;
    if (whiteAppeared > 0 && blackAppeared === 0) turn = 'b';
    else if (blackAppeared > 0 && whiteAppeared === 0) turn = 'w';
    return { turn: turn, ep: epSquare };
  }

  function resolveSmartTurn(placement, rows, myColor, clockTurn, highlightTurn) {
    if (placement === INITIAL_PLACEMENT) {
      castlingLost = { K: false, Q: false, k: false, q: false };
      lastEvalCp = null;
      lastEpSquare = '-';
      lastStableRows = cloneRows(rows);
      lastStablePlacement = placement;
      lastKnownTurn = 'w';
      return { turn: 'w', moved: false, ep: '-' };
    }

    var boardChanged = placement !== lastStablePlacement;
    var diff = boardChanged ? inspectDiff(lastStableRows, rows) : { turn: null, ep: lastEpSquare };

    // If completely unrelated jump (e.g. new mid-game loaded), reset castling loss tracking
    if (boardChanged && diff.turn === null && lastStableRows !== null) {
      var diffs = 0;
      for (var r = 0; r < 8; r++) {
        for (var f = 0; f < 8; f++) {
          if (lastStableRows[r][f] !== rows[r][f]) diffs++;
        }
      }
      if (diffs > 4) {
        castlingLost = { K: false, Q: false, k: false, q: false };
        lastEvalCp = null;
      }
    }

    updateCastlingLoss(rows);

    // When a piece physically moved on the board, trust physical piece-diff & last-move highlight
    // BEFORE clock CSS class (clocks on Chess.com/Lichess can lag 50-150ms behind the board!)
    var resolved = boardChanged
      ? (diff.turn || highlightTurn || clockTurn || otherColor(lastKnownTurn) || myColor)
      : (highlightTurn || clockTurn || lastKnownTurn || myColor);
    var ep = boardChanged ? diff.ep : lastEpSquare;

    if (boardChanged) {
      lastStableRows = cloneRows(rows);
      lastStablePlacement = placement;
      lastEpSquare = ep;
    }
    lastKnownTurn = resolved;
    return { turn: resolved, moved: boardChanged, ep: ep };
  }

  // ---------- Chess.com Parser ----------
  function parseChessCom() {
    var board = document.querySelector('.board, .chess-board, #board, [data-board-id], wc-chess-board');
    if (!board) return null;
    var flipped = board.classList.contains('flipped') ||
      board.hasAttribute('flipped') ||
      !!document.querySelector('div.board.flipped, .board-view.board.flipped, wc-chess-board.flipped');
    var rows = boardArray();
    var pieceCount = 0;
    board.querySelectorAll('.piece').forEach(function (el) {
      if (el.classList.contains('dragging') || el.classList.contains('promotion-piece')) return;
      if (el.style && (el.style.display === 'none' || el.style.visibility === 'hidden')) return;
      var classes = parseClasses(el);
      var piece = null;
      var sqName = null;
      classes.forEach(function (c) {
        if (/^[wb][pnbrqk]$/.test(c)) piece = c;
        var m = c.match(/^square-(\d)(\d)$/);
        if (m) sqName = { file: parseInt(m[1], 10) - 1, rank: parseInt(m[2], 10) - 1 };
      });
      if (!piece || !sqName) return;
      if (sqName.file < 0 || sqName.file > 7 || sqName.rank < 0 || sqName.rank > 7) return;
      var letter = piece[1];
      if (piece[0] === 'w') letter = letter.toUpperCase();
      rows[sqName.rank][sqName.file] = letter;
      pieceCount++;
    });
    if (pieceCount < 2 || !hasBothKings(rows)) return null;

    var myColor = flipped ? 'b' : 'w';
    var placement = placementFromRows(rows);
    var signals = detectChessComSignals(board, flipped, rows, myColor);
    var smart = resolveSmartTurn(placement, rows, myColor, signals.clockTurn, signals.highlightTurn);

    return {
      fen: fenFromPlacement(placement, rows, smart.turn, null, smart.ep),
      placement: placement,
      flipped: flipped,
      myColor: myColor,
      turn: smart.turn,
      moved: smart.moved
    };
  }

  function detectChessComSignals(board, flipped, rows, myColor) {
    var clockTurn = null;
    var highlightTurn = null;
    var boardRect = board.getBoundingClientRect();
    var boardMidY = boardRect.top + boardRect.height / 2;

    var activeClock = document.querySelector(
      '[data-testid="clock-player-turn"], .clock-player-turn, .clock-component.clock-player-turn'
    );
    if (activeClock && boardRect.height > 0) {
      var cRect = activeClock.getBoundingClientRect();
      if (cRect.height > 0) {
        var clockMidY = cRect.top + cRect.height / 2;
        clockTurn = clockMidY >= boardMidY ? myColor : otherColor(myColor);
      }
    }

    var hl = board.querySelectorAll('.highlight');
    if (hl.length) {
      for (var i = 0; i < hl.length; i++) {
        var cm = (hl[i].className || '').match(/square-(\d)(\d)/);
        if (!cm) continue;
        var f = parseInt(cm[1], 10) - 1;
        var r = parseInt(cm[2], 10) - 1;
        if (r >= 0 && r <= 7 && f >= 0 && f <= 7 && rows[r][f]) {
          var movedColor = rows[r][f] === rows[r][f].toUpperCase() ? 'w' : 'b';
          highlightTurn = otherColor(movedColor);
          break;
        }
      }
    }

    return { clockTurn: clockTurn, highlightTurn: highlightTurn };
  }

  // ---------- Lichess Parser ----------
  function extractTranslatePx(el) {
    var styleAttr = el.getAttribute('style') || '';
    var m = styleAttr.match(/translate(?:3d)?\(\s*(-?[\d.]+)(?:px)?(?:\s*,\s*(-?[\d.]+)(?:px)?)?/i);
    if (m) {
      return { x: parseFloat(m[1]) || 0, y: m[2] !== undefined ? (parseFloat(m[2]) || 0) : 0 };
    }
    try {
      var tf = getComputedStyle(el).transform || '';
      var m2 = tf.match(/^matrix\(\s*[^,]+,\s*[^,]+,\s*[^,]+,\s*[^,]+,\s*(-?[\d.]+),\s*(-?[\d.]+)\s*\)$/);
      if (m2) return { x: parseFloat(m2[1]) || 0, y: parseFloat(m2[2]) || 0 };
      var m3 = tf.match(/^matrix3d\((.+)\)$/);
      if (m3) {
        var nums = m3[1].split(',');
        if (nums.length >= 14) return { x: parseFloat(nums[12]) || 0, y: parseFloat(nums[13]) || 0 };
      }
    } catch (_e) {}
    return null;
  }

  function parseLichess() {
    var wrap = document.querySelector('.cg-wrap');
    var board = document.querySelector('cg-board');
    if (!wrap || !board) return null;
    var flipped = wrap.classList.contains('orientation-black');
    var rect = board.getBoundingClientRect();
    if (!rect.width) return null;
    var cell = rect.width / 8;
    var rows = boardArray();
    var pieceCount = 0;

    board.querySelectorAll('piece').forEach(function (el) {
      if (el.classList.contains('ghost') || el.classList.contains('dragging')) return;
      var classes = parseClasses(el);
      var color = classes.indexOf('white') >= 0 ? 'w' : (classes.indexOf('black') >= 0 ? 'b' : null);
      var type = null;
      Object.keys(PIECE_LETTER).forEach(function (k) { if (classes.indexOf(k) >= 0) type = k; });
      if (!color || !type) return;
      var xy = extractTranslatePx(el);
      if (!xy) return;
      var col = Math.round(xy.x / cell);
      var row = Math.round(xy.y / cell);
      var file = flipped ? 7 - col : col;
      var rank = flipped ? row : 7 - row;
      if (file < 0 || file > 7 || rank < 0 || rank > 7) return;
      var letter = PIECE_LETTER[type];
      rows[rank][file] = color === 'w' ? letter.toUpperCase() : letter;
      pieceCount++;
    });

    if (pieceCount < 2 || !hasBothKings(rows)) return null;

    var myColor = flipped ? 'b' : 'w';
    var placement = placementFromRows(rows);
    var signals = detectLichessSignals(board, flipped, rows, cell, myColor);
    var smart = resolveSmartTurn(placement, rows, myColor, signals.clockTurn, signals.highlightTurn);

    return {
      fen: fenFromPlacement(placement, rows, smart.turn, null, smart.ep),
      placement: placement,
      flipped: flipped,
      myColor: myColor,
      turn: smart.turn,
      moved: smart.moved
    };
  }

  function detectLichessSignals(board, flipped, rows, cell, myColor) {
    var clockTurn = null;
    var highlightTurn = null;

    if (document.querySelector('.rclock-bottom.running, .rclock-bottom .rclock-turn')) {
      clockTurn = myColor;
    } else if (document.querySelector('.rclock-top.running, .rclock-top .rclock-turn')) {
      clockTurn = otherColor(myColor);
    }

    var lastMoves = board.querySelectorAll('square.last-move');
    if (lastMoves.length && cell > 0) {
      for (var i = 0; i < lastMoves.length; i++) {
        var xy = extractTranslatePx(lastMoves[i]);
        if (!xy) continue;
        var col = Math.round(xy.x / cell);
        var row = Math.round(xy.y / cell);
        var file = flipped ? 7 - col : col;
        var rank = flipped ? row : 7 - row;
        if (file >= 0 && file <= 7 && rank >= 0 && rank <= 7 && rows[rank][file]) {
          var movedColor = rows[rank][file] === rows[rank][file].toUpperCase() ? 'w' : 'b';
          highlightTurn = otherColor(movedColor);
          break;
        }
      }
    }

    return { clockTurn: clockTurn, highlightTurn: highlightTurn };
  }

  function parsePosition() {
    return site === 'lichess.org' ? parseLichess() : parseChessCom();
  }

  function boardElement() {
    if (site === 'lichess.org') {
      return document.querySelector('.cg-wrap') || document.querySelector('cg-board');
    }
    return document.querySelector('.board, .chess-board, #board, [data-board-id], wc-chess-board');
  }

  // ---------- Multi-Arrow & Numbered PV Sequence SVG Overlay ----------
  var ARROW_STYLES = [
    { id: 'c1', color: 'rgba(129, 182, 76, 0.92)', width: 1.75 },
    { id: 'c2', color: 'rgba(56, 189, 248, 0.58)', width: 1.35 },
    { id: 'c3', color: 'rgba(251, 191, 36, 0.45)', width: 1.15 }
  ];
  var THREAT_STYLE = { id: 'threat', color: 'rgba(239, 68, 68, 0.78)', width: 1.35, dashed: true };
  var PV_MINE_STYLE = { id: 'pv-me', color: 'rgba(129, 182, 76, 0.90)', width: 1.45 };
  var PV_OPP_STYLE = { id: 'pv-opp', color: 'rgba(249, 115, 22, 0.85)', width: 1.35, dashed: true };

  function sqToXY(square, flipped) {
    var file = FILES.indexOf(square[0]);
    var rank = parseInt(square[1], 10) - 1;
    var col = flipped ? 7 - file : file;
    var row = flipped ? rank : 7 - rank;
    return { x: (col + 0.5) * 12.5, y: (row + 0.5) * 12.5 };
  }

  function addMarker(defs, ns, id, color) {
    var marker = document.createElementNS(ns, 'marker');
    marker.setAttribute('id', 'chess-pro-head-' + id);
    marker.setAttribute('viewBox', '0 0 10 10');
    marker.setAttribute('refX', '8');
    marker.setAttribute('refY', '5');
    marker.setAttribute('markerWidth', '3.1');
    marker.setAttribute('markerHeight', '3.1');
    marker.setAttribute('orient', 'auto-start-reverse');
    var path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M 0 0 L 10 5 L 0 10 z');
    path.setAttribute('fill', color);
    marker.appendChild(path);
    defs.appendChild(marker);
  }

  function createArrowSvg(board) {
    if (getComputedStyle(board).position === 'static') board.style.position = 'relative';
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('id', 'chess-pro-arrow-layer');
    svg.setAttribute('viewBox', '0 0 100 100');
    svg.setAttribute('preserveAspectRatio', 'none');
    var defs = document.createElementNS(ns, 'defs');
    ARROW_STYLES.forEach(function (st) { addMarker(defs, ns, st.id, st.color); });
    addMarker(defs, ns, THREAT_STYLE.id, THREAT_STYLE.color);
    addMarker(defs, ns, PV_MINE_STYLE.id, PV_MINE_STYLE.color);
    addMarker(defs, ns, PV_OPP_STYLE.id, PV_OPP_STYLE.color);
    svg.appendChild(defs);
    return { svg: svg, ns: ns };
  }

  function appendArrowLine(svg, ns, fromSq, toSq, flipped, style, opacity, badgeNumber) {
    var a = sqToXY(fromSq, flipped);
    var b = sqToXY(toSq, flipped);
    var dx = b.x - a.x;
    var dy = b.y - a.y;
    var len = Math.sqrt(dx * dx + dy * dy) || 1;
    var ex = b.x - (dx / len) * 3.8;
    var ey = b.y - (dy / len) * 3.8;

    var line = document.createElementNS(ns, 'line');
    line.setAttribute('x1', a.x);
    line.setAttribute('y1', a.y);
    line.setAttribute('x2', ex);
    line.setAttribute('y2', ey);
    line.setAttribute('stroke', style.color);
    line.setAttribute('stroke-width', String(style.width));
    line.setAttribute('stroke-linecap', 'round');
    line.setAttribute('marker-end', 'url(#chess-pro-head-' + style.id + ')');
    if (style.dashed) line.setAttribute('stroke-dasharray', '2.5 1.8');
    if (typeof opacity === 'number') line.setAttribute('opacity', String(opacity));
    svg.appendChild(line);

    if (badgeNumber) {
      var mx = (a.x + b.x) / 2;
      var my = (a.y + b.y) / 2;
      var circle = document.createElementNS(ns, 'circle');
      circle.setAttribute('cx', mx);
      circle.setAttribute('cy', my);
      circle.setAttribute('r', '2.6');
      circle.setAttribute('fill', '#18181b');
      circle.setAttribute('stroke', style.color);
      circle.setAttribute('stroke-width', '0.7');
      svg.appendChild(circle);

      var txt = document.createElementNS(ns, 'text');
      txt.setAttribute('x', mx);
      txt.setAttribute('y', my + 0.95);
      txt.setAttribute('text-anchor', 'middle');
      txt.setAttribute('font-size', '3.0');
      txt.setAttribute('font-weight', '700');
      txt.setAttribute('fill', '#fafafa');
      txt.setAttribute('font-family', 'sans-serif');
      txt.textContent = String(badgeNumber);
      svg.appendChild(txt);
    }
  }

  function drawArrows(candidates, threat, flipped, highlightUci) {
    removeArrow();
    var board = boardElement();
    if (!board) return;
    var list = Array.isArray(candidates) ? candidates : [];
    var visibleList = settings.showTop3Arrows ? list.slice(0, 3) : list.slice(0, 1);
    if (!visibleList.length && !(settings.showThreatArrow && threat)) return;

    var created = createArrowSvg(board);

    if (settings.showThreatArrow && threat && threat.from && threat.to) {
      var threatOp = highlightUci ? (highlightUci === 'THREAT' ? 1.0 : 0.15) : 0.85;
      appendArrowLine(created.svg, created.ns, threat.from, threat.to, flipped, THREAT_STYLE, threatOp);
    }

    for (var i = visibleList.length - 1; i >= 0; i--) {
      var c = visibleList[i];
      if (!c || !c.from || !c.to || c.from === 'N/A') continue;
      var st = ARROW_STYLES[i] || ARROW_STYLES[2];
      var op = highlightUci ? (highlightUci === c.uci ? 1.0 : 0.18) : 1.0;
      appendArrowLine(created.svg, created.ns, c.from, c.to, flipped, st, op);
    }

    board.appendChild(created.svg);
  }

  function drawPvSequence(pvUci, flipped) {
    removeArrow();
    var board = boardElement();
    if (!board || !Array.isArray(pvUci) || !pvUci.length) return;
    var created = createArrowSvg(board);
    var slice = pvUci.slice(0, 4);
    for (var i = 0; i < slice.length; i++) {
      var uci = slice[i];
      if (!uci || uci.length < 4) continue;
      var st = (i % 2 === 0) ? PV_MINE_STYLE : PV_OPP_STYLE;
      appendArrowLine(created.svg, created.ns, uci.slice(0, 2), uci.slice(2, 4), flipped, st, 0.95, i + 1);
    }
    board.appendChild(created.svg);
  }

  function removeArrow() {
    var old = document.getElementById('chess-pro-arrow-layer');
    if (old && old.parentNode) old.parentNode.removeChild(old);
  }

  // ---------- Draggable Overlay Card ----------
  var cardEl = null;
  var statusDotEl = null;
  var depthBadgeEl = null;
  var evalBadgeEl = null;
  var autoBtnEl = null;
  var gmBtnEl = null;
  var miniBtnEl = null;
  var mirrorBtnEl = null;
  var miniPillBarEl = null;
  var mirrorBoxEl = null;
  var contextBarEl = null;
  var mistakeEl = null;
  var evalBarWhiteEl = null;
  var wdlWrapEl = null;
  var moveBoxEl = null;
  var motifsEl = null;
  var coachEl = null;
  var pvBoxEl = null;
  var candsEl = null;
  var threatEl = null;

  function updateHeaderButtons() {
    if (gmBtnEl) {
      gmBtnEl.classList.toggle('active', !!settings.deepMode);
      gmBtnEl.title = settings.deepMode
        ? 'Modo Super-GM ATIVO (100% CPU focado no #1)'
        : 'Ativar Modo Super-GM (100% CPU focado no #1)';
    }
    if (autoBtnEl) {
      autoBtnEl.classList.toggle('active', !!settings.autoAnalyze);
      autoBtnEl.textContent = settings.autoAnalyze ? 'AUTO' : 'MANUAL';
      autoBtnEl.title = settings.autoAnalyze
        ? (settings.onlyMyTurn
          ? 'Análise automática ATIVA (só na sua vez) — clique para modo manual'
          : 'Análise automática ATIVA (ambos os lados) — clique para modo manual')
        : 'Modo manual ATIVO — clique para reativar análise automática';
    }
  }

  function applySavedCardPosition(wrap) {
    if (typeof chrome === 'undefined' || !chrome.storage || !chrome.storage.local) return;
    chrome.storage.local.get({ cardPos: null }, function (res) {
      if (!res || !res.cardPos) return;
      var p = res.cardPos;
      if (typeof p.left === 'number' && typeof p.top === 'number') {
        var maxLeft = Math.max(10, window.innerWidth - 380);
        var maxTop = Math.max(10, window.innerHeight - 80);
        wrap.style.left = Math.min(Math.max(8, p.left), maxLeft) + 'px';
        wrap.style.top = Math.min(Math.max(8, p.top), maxTop) + 'px';
        wrap.style.right = 'auto';
        wrap.style.bottom = 'auto';
      }
    });
  }

  function enableDrag(wrap, handle) {
    var dragging = false;
    var offsetX = 0;
    var offsetY = 0;

    handle.addEventListener('mousedown', function (e) {
      if (e.target && e.target.tagName === 'BUTTON') return;
      dragging = true;
      var rect = wrap.getBoundingClientRect();
      offsetX = e.clientX - rect.left;
      offsetY = e.clientY - rect.top;
      wrap.style.right = 'auto';
      wrap.style.bottom = 'auto';
      wrap.style.left = rect.left + 'px';
      wrap.style.top = rect.top + 'px';
      e.preventDefault();
    });

    window.addEventListener('mousemove', function (e) {
      if (!dragging) return;
      var maxLeft = Math.max(8, window.innerWidth - wrap.offsetWidth - 8);
      var maxTop = Math.max(8, window.innerHeight - 48);
      var left = Math.min(Math.max(8, e.clientX - offsetX), maxLeft);
      var top = Math.min(Math.max(8, e.clientY - offsetY), maxTop);
      wrap.style.left = left + 'px';
      wrap.style.top = top + 'px';
    });

    window.addEventListener('mouseup', function () {
      if (!dragging) return;
      dragging = false;
      var rect = wrap.getBoundingClientRect();
      if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.local) {
        chrome.storage.local.set({ cardPos: { left: Math.round(rect.left), top: Math.round(rect.top) } });
      }
    });

    handle.addEventListener('dblclick', function (e) {
      if (e.target && e.target.tagName === 'BUTTON') return;
      wrap.style.left = '';
      wrap.style.top = '';
      wrap.style.right = '20px';
      wrap.style.bottom = '20px';
      if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.local) {
        chrome.storage.local.remove('cardPos');
      }
    });
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function ensureCard() {
    if (cardEl) return cardEl;
    var wrap = el('div');
    wrap.id = 'chess-pro-overlay';

    var header = el('div');
    header.id = 'chess-pro-header';
    header.title = 'Arraste para mover · Duplo clique para centralizar';
    var title = el('div');
    title.id = 'chess-pro-title';
    title.appendChild(document.createTextNode('♟ Chess Pro'));
    statusDotEl = el('span', 'offline');
    statusDotEl.id = 'chess-pro-status-dot';
    depthBadgeEl = el('span', 'chess-pro-depth-badge');
    depthBadgeEl.style.display = 'none';
    evalBadgeEl = el('span');
    evalBadgeEl.id = 'chess-pro-eval-badge';
    evalBadgeEl.style.display = 'none';
    title.appendChild(statusDotEl);
    title.appendChild(depthBadgeEl);
    title.appendChild(evalBadgeEl);

    var headerRight = el('div', 'chess-pro-header-right');
    autoBtnEl = el('button', 'chess-pro-auto-btn', 'AUTO');
    autoBtnEl.type = 'button';
    gmBtnEl = el('button', 'chess-pro-gm-btn', 'GM');
    gmBtnEl.type = 'button';
    mirrorBtnEl = el('button', 'chess-pro-icon-btn', '🔍');
    mirrorBtnEl.type = 'button';
    mirrorBtnEl.title = 'Espelho FEN (verificar leitura do tabuleiro)';
    miniBtnEl = el('button', 'chess-pro-icon-btn', '▾');
    miniBtnEl.type = 'button';
    miniBtnEl.title = 'Alternar modo Mini-Pílula (1 linha)';
    var minBtn = el('button', '', '—');
    minBtn.id = 'chess-pro-minimize';
    minBtn.title = 'Minimizar/esconder';
    headerRight.appendChild(autoBtnEl);
    headerRight.appendChild(gmBtnEl);
    headerRight.appendChild(mirrorBtnEl);
    headerRight.appendChild(miniBtnEl);
    headerRight.appendChild(minBtn);
    header.appendChild(title);
    header.appendChild(headerRight);
    updateHeaderButtons();

    miniPillBarEl = el('div', 'chess-pro-mini-bar', 'Aguardando lance...');
    miniPillBarEl.style.display = 'none';

    var content = el('div');
    content.id = 'chess-pro-content';

    mirrorBoxEl = el('div', 'chess-pro-mirror-box');
    mirrorBoxEl.style.display = 'none';
    content.appendChild(mirrorBoxEl);

    contextBarEl = el('div', 'chess-pro-context-bar');
    contextBarEl.style.display = 'none';
    content.appendChild(contextBarEl);

    mistakeEl = el('div', 'chess-pro-mistake');
    mistakeEl.style.display = 'none';
    content.appendChild(mistakeEl);

    var evalBarTrack = el('div', 'chess-pro-evalbar-track');
    evalBarWhiteEl = el('div', 'chess-pro-evalbar-white');
    evalBarWhiteEl.style.width = '50%';
    evalBarTrack.appendChild(evalBarWhiteEl);
    content.appendChild(evalBarTrack);

    wdlWrapEl = el('div', 'chess-pro-wdl-wrap');
    wdlWrapEl.style.display = 'none';
    content.appendChild(wdlWrapEl);

    moveBoxEl = el('div', 'chess-pro-move-display', 'Aguardando tabuleiro...');
    content.appendChild(moveBoxEl);

    motifsEl = el('div', 'chess-pro-motifs');
    motifsEl.style.display = 'none';
    content.appendChild(motifsEl);

    coachEl = el('div', 'chess-pro-coach');
    coachEl.style.display = 'none';
    content.appendChild(coachEl);

    pvBoxEl = el('div', 'chess-pro-pv');
    pvBoxEl.style.display = 'none';
    pvBoxEl.title = 'Passe o mouse para visualizar a sequência numerada no tabuleiro';
    pvBoxEl.addEventListener('mouseenter', function () {
      if (lastAnalysis && lastPos && Array.isArray(lastAnalysis.pv_uci) && lastAnalysis.pv_uci.length) {
        drawPvSequence(lastAnalysis.pv_uci, lastPos.flipped);
      }
    });
    pvBoxEl.addEventListener('mouseleave', function () {
      if (lastAnalysis && lastPos) drawArrows(lastAnalysis.candidates, lastAnalysis.threat, lastPos.flipped, null);
    });
    content.appendChild(pvBoxEl);

    threatEl = el('div', 'chess-pro-threat');
    threatEl.style.display = 'none';
    threatEl.addEventListener('mouseenter', function () {
      if (lastAnalysis && lastPos) drawArrows(lastAnalysis.candidates, lastAnalysis.threat, lastPos.flipped, 'THREAT');
    });
    threatEl.addEventListener('mouseleave', function () {
      if (lastAnalysis && lastPos) drawArrows(lastAnalysis.candidates, lastAnalysis.threat, lastPos.flipped, null);
    });
    content.appendChild(threatEl);

    candsEl = el('div', 'chess-pro-candidates');
    candsEl.style.display = 'none';
    content.appendChild(candsEl);

    var actions = el('div', 'chess-pro-actions');
    var forceBtn = el('button', 'chess-pro-btn primary', 'Analisar (Alt+X)');
    forceBtn.id = 'chess-pro-force';
    forceBtn.type = 'button';
    var cfgBtn = el('button', 'chess-pro-btn', 'Configurar');
    cfgBtn.id = 'chess-pro-config';
    cfgBtn.type = 'button';
    actions.appendChild(forceBtn);
    actions.appendChild(cfgBtn);
    content.appendChild(actions);

    wrap.appendChild(header);
    wrap.appendChild(miniPillBarEl);
    wrap.appendChild(content);
    document.body.appendChild(wrap);
    cardEl = wrap;

    enableDrag(wrap, header);
    applySavedCardPosition(wrap);

    function renderMirrorDiagnostic() {
      var p = parsePosition();
      mirrorBoxEl.textContent = '';
      if (!p) {
        mirrorBoxEl.textContent = 'Nenhum tabuleiro detectado nesta aba.';
        return;
      }
      var uni = { K:'♔', Q:'♕', R:'♖', B:'♗', N:'♘', P:'♙', k:'♚', q:'♛', r:'♜', b:'♝', n:'♞', p:'♟' };
      var boardStr = [];
      var ranks = p.placement.split('/');
      var count = 0;
      for (var ri = 0; ri < ranks.length; ri++) {
        var line = '';
        for (var ci = 0; ci < ranks[ri].length; ci++) {
          var ch = ranks[ri][ci];
          if (ch >= '1' && ch <= '8') {
            for (var k = 0; k < parseInt(ch, 10); k++) line += '· ';
          } else {
            line += (uni[ch] || ch) + ' ';
            count++;
          }
        }
        boardStr.push(line.trim());
      }
      var pre = el('pre', 'chess-pro-mirror-grid', boardStr.join('\n'));
      var meta = el('div', 'chess-pro-mirror-meta', count + ' peças · Vez: ' + (p.turn === 'w' ? 'Brancas' : 'Pretas') + ' · Você: ' + (p.myColor === 'w' ? 'Brancas' : 'Pretas'));
      var fenLine = el('div', 'chess-pro-mirror-fen', p.fen);
      mirrorBoxEl.appendChild(meta);
      mirrorBoxEl.appendChild(pre);
      mirrorBoxEl.appendChild(fenLine);
    }

    mirrorBtnEl.addEventListener('click', function () {
      var show = mirrorBoxEl.style.display === 'none';
      mirrorBoxEl.style.display = show ? '' : 'none';
      mirrorBtnEl.classList.toggle('active', show);
      if (show) renderMirrorDiagnostic();
    });

    miniBtnEl.addEventListener('click', function () {
      var isMini = wrap.classList.toggle('mini-pill');
      content.classList.toggle('hidden', isMini);
      miniPillBarEl.style.display = isMini ? 'block' : 'none';
      miniBtnEl.textContent = isMini ? '▴' : '▾';
      wrap.classList.remove('minimized');
    });

    autoBtnEl.addEventListener('click', function () {
      saveLocalSettings({ autoAnalyze: !settings.autoAnalyze });
      if (settings.autoAnalyze) {
        lastFenSent = '';
        analyze(false);
      } else {
        setWaitingState('Modo manual ativo — clique em Analisar (Alt+X) para ver as possibilidades.', 'Manual');
      }
    });
    gmBtnEl.addEventListener('click', function () {
      saveLocalSettings({ deepMode: !settings.deepMode });
      analyze(true);
    });
    minBtn.addEventListener('click', function () {
      content.classList.toggle('hidden');
      wrap.classList.toggle('minimized');
    });
    forceBtn.addEventListener('click', function () { analyze(true); });
    cfgBtn.addEventListener('click', function () {
      window.open(settings.serverUrl + '/', '_blank');
    });

    return cardEl;
  }

  function setOnline(on) {
    ensureCard();
    if (statusDotEl) statusDotEl.className = on ? 'online' : 'offline';
  }

  function setWaitingState(msg, pillLabel) {
    ensureCard();
    moveBoxEl.textContent = msg;
    motifsEl.style.display = 'none';
    coachEl.style.display = 'none';
    pvBoxEl.style.display = 'none';
    candsEl.style.display = 'none';
    threatEl.style.display = 'none';
    mistakeEl.style.display = 'none';
    if (contextBarEl) {
      contextBarEl.textContent = '';
      if (pillLabel) {
        contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill waiting', pillLabel));
        contextBarEl.style.display = '';
      } else {
        contextBarEl.style.display = 'none';
      }
    }
  }

  function setSimpleMessage(msg) {
    setWaitingState(msg, null);
    wdlWrapEl.style.display = 'none';
    depthBadgeEl.style.display = 'none';
    evalBadgeEl.style.display = 'none';
  }

  function renderFormattedMove(container, text) {
    container.textContent = '';
    var parts = String(text || '').split(/\*\*(.+?)\*\*/g);
    for (var i = 0; i < parts.length; i++) {
      if (!parts[i]) continue;
      if (i % 2 === 1) {
        var strong = document.createElement('strong');
        strong.textContent = parts[i];
        container.appendChild(strong);
      } else {
        container.appendChild(document.createTextNode(parts[i]));
      }
    }
  }

  function requestAsyncAiCoach(d, pos, seq) {
    if (!d.ai_available) return;
    var top = (d.candidates && d.candidates[0]) || null;
    if (!top) return;

    var candsSummary = (d.candidates || []).map(function (c) {
      return '#' + c.rank + ' ' + c.pt_san + ' (' + c.eval + ')';
    }).join(', ');

    apiRequest(
      '/explain',
      'POST',
      {
        fen: pos.fen,
        pt_san: top.pt_san,
        from_sq: top.from,
        to_sq: top.to,
        eval_str: d.eval || 'N/A',
        phase: d.phase || 'Meio-jogo',
        opening_name: d.opening && d.opening.name ? ((d.opening.eco ? d.opening.eco + ' ' : '') + d.opening.name) : '',
        motifs: d.motifs || [],
        pv_pt: d.pv_pt || [],
        candidates_summary: candsSummary,
        threat_san: d.threat && d.threat.pt_san ? d.threat.pt_san : '',
        tb_summary: d.tb_summary || '',
        mistake_msg: d.opponent_mistake && d.opponent_mistake.message ? d.opponent_mistake.message : ''
      },
      function (res) {
        if (seq !== requestSeq) return;
        if (res && res.ok && res.data && res.data.coach) {
          coachEl.style.display = '';
          coachEl.textContent = res.data.coach;
        }
      }
    );
  }

  function renderAnalysis(d, pos, seq) {
    ensureCard();
    lastAnalysis = d;
    lastPos = pos;
    if (typeof d.eval_cp === 'number') {
      lastEvalCp = d.eval_cp;
    }

    if (d.eval && d.eval !== 'N/A') {
      evalBadgeEl.style.display = '';
      evalBadgeEl.textContent = d.eval;
      evalBadgeEl.className = '';
      if (String(d.eval).indexOf('M') >= 0) evalBadgeEl.classList.add('eval-mate');
      else if (String(d.eval).indexOf('-') === 0) evalBadgeEl.classList.add('eval-neg');
      else evalBadgeEl.classList.add('eval-pos');
    } else {
      evalBadgeEl.style.display = 'none';
    }

    if (d.depth) {
      depthBadgeEl.style.display = '';
      depthBadgeEl.textContent = 'd' + d.depth;
    } else {
      depthBadgeEl.style.display = 'none';
    }

    var whitePct = typeof d.eval_bar === 'number' ? d.eval_bar : 50;
    evalBarWhiteEl.style.width = whitePct + '%';

    if (d.wdl && typeof d.wdl.win === 'number') {
      wdlWrapEl.style.display = '';
      wdlWrapEl.textContent = '';
      var bar = el('div', 'chess-pro-wdl-bar');
      var wSeg = el('div', 'chess-pro-wdl-win');
      wSeg.style.width = d.wdl.win + '%';
      var dSeg = el('div', 'chess-pro-wdl-draw');
      dSeg.style.width = d.wdl.draw + '%';
      var lSeg = el('div', 'chess-pro-wdl-loss');
      lSeg.style.width = d.wdl.loss + '%';
      bar.appendChild(wSeg);
      bar.appendChild(dSeg);
      bar.appendChild(lSeg);

      var labels = el('div', 'chess-pro-wdl-labels');
      labels.appendChild(el('span', 'wdl-w', 'V ' + Math.round(d.wdl.win) + '%'));
      labels.appendChild(el('span', 'wdl-d', 'E ' + Math.round(d.wdl.draw) + '%'));
      labels.appendChild(el('span', 'wdl-l', 'D ' + Math.round(d.wdl.loss) + '%'));
      wdlWrapEl.appendChild(bar);
      wdlWrapEl.appendChild(labels);
    } else {
      wdlWrapEl.style.display = 'none';
    }

    if (contextBarEl) {
      contextBarEl.textContent = '';
      var turnPillText = pos.turn === pos.myColor
        ? ('Sua vez (' + (pos.myColor === 'w' ? 'Brancas' : 'Pretas') + ')')
        : ('Vez das ' + (pos.turn === 'w' ? 'Brancas' : 'Pretas'));
      contextBarEl.appendChild(el('span', pos.turn === pos.myColor ? 'chess-pro-ctx-pill myturn' : 'chess-pro-ctx-pill phase', turnPillText));

      if (d.phase) contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill phase', d.phase));
      if (d.ponder_hit) contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill ponder', '⚡ Instantâneo'));
      if (d.tablebase) {
        contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill tb', 'Tablebase 7p (Perfeito)'));
      } else if (d.opening && d.opening.name) {
        var openLabel = (d.opening.eco ? d.opening.eco + ' · ' : '') + d.opening.name;
        contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill opening', openLabel));
      }
    if (d.repetition_warning) {
      contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill rep', 'Repetição ' + (d.repetition_count || 2) + '×'));
    }
    if (d.deep_mode && !d.tablebase) {
        contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill gm', 'Super-GM'));
      }
      contextBarEl.style.display = '';
    }

    if (miniPillBarEl) {
      var topC = d.candidates && d.candidates[0];
      miniPillBarEl.textContent = topC
        ? ('[' + (d.eval || '0.0') + '] ' + topC.pt_san + ' (' + topC.from + '→' + topC.to + ')' + (d.depth ? ' · d' + d.depth : ''))
        : (d.display || '').replace(/\*\*/g, '');
    }

    if (d.opponent_mistake && d.opponent_mistake.message) {
      mistakeEl.style.display = '';
      mistakeEl.className = 'chess-pro-mistake ' + (d.opponent_mistake.severity || 'mistake');
      mistakeEl.textContent = '🔥 ' + d.opponent_mistake.message;
    } else {
      mistakeEl.style.display = 'none';
    }

    renderFormattedMove(moveBoxEl, d.display || 'Sem sugestão no momento.');

    if (Array.isArray(d.motifs) && d.motifs.length) {
      motifsEl.style.display = '';
      motifsEl.textContent = '';
      d.motifs.forEach(function (m) {
        var isCritical = m === 'Lance único' || m === 'Sacrifício tático' || m.indexOf('Mate') >= 0;
        motifsEl.appendChild(el('span', isCritical ? 'chess-pro-chip critical' : 'chess-pro-chip', m));
      });
    } else {
      motifsEl.style.display = 'none';
    }

    if (d.coach) {
      coachEl.style.display = '';
      coachEl.textContent = d.coach;
    } else {
      coachEl.style.display = 'none';
    }

    if (Array.isArray(d.pv_pt) && d.pv_pt.length) {
      pvBoxEl.style.display = '';
      pvBoxEl.textContent = '';
      pvBoxEl.appendChild(el('span', 'chess-pro-pv-label', 'Linha (passe o mouse): '));
      pvBoxEl.appendChild(document.createTextNode(d.pv_pt.join(' → ')));
    } else {
      pvBoxEl.style.display = 'none';
    }

    if (d.threat && d.threat.description) {
      threatEl.style.display = '';
      renderFormattedMove(threatEl, '⚠ ' + d.threat.description);
    } else {
      threatEl.style.display = 'none';
    }

    if (Array.isArray(d.candidates) && d.candidates.length > 1) {
      candsEl.style.display = '';
      candsEl.textContent = '';
      candsEl.appendChild(el('div', 'chess-pro-cands-title', 'Top ' + d.candidates.length + ' possibilidades'));
      d.candidates.forEach(function (c, idx) {
        var row = el('div', 'chess-pro-cand-row rank-' + (idx + 1));
        var left = el('span', 'chess-pro-cand-move');
        var dot = el('span', 'chess-pro-cand-dot rank-' + (idx + 1));
        left.appendChild(dot);
        left.appendChild(document.createTextNode('#' + c.rank + ' ' + c.pt_san + ' (' + c.from + '→' + c.to + ')'));

        var right = el('span', 'chess-pro-cand-eval');
        right.textContent = c.eval + (c.eval_diff ? '  ' + c.eval_diff : '');
        row.appendChild(left);
        row.appendChild(right);

        row.addEventListener('mouseenter', function () {
          drawArrows(d.candidates, d.threat, pos.flipped, c.uci);
        });
        row.addEventListener('mouseleave', function () {
          drawArrows(d.candidates, d.threat, pos.flipped, null);
        });
        candsEl.appendChild(row);
      });
    } else {
      candsEl.style.display = 'none';
    }

    // Draw arrows IMMEDIATELY, then enrich Coach via AI in background!
    drawArrows(d.candidates, d.threat, pos.flipped, null);
    requestAsyncAiCoach(d, pos, seq);
  }

  function checkHealth(onDone) {
    apiRequest('/health', 'GET', null, function (res) {
      var ok = !!(res && res.ok && res.data);
      setOnline(ok);
      if (ok && res.data.ux) {
        applyServerUx(res.data.ux);
      }
      if (ok && res.data.engine_ready === false) {
        setSimpleMessage('Servidor no ar, mas o Stockfish não foi encontrado. Rode o iniciar.bat.');
      } else if (ok && res.data.auth_required && !settings.apiToken) {
        setSimpleMessage('Servidor exige Token de acesso remoto. Configure no ícone da extensão.');
      }
      if (onDone) onDone(ok);
    });
  }

  // ---------- Smart Streaming Analysis Loop + Background Pondering ----------
  var analyzing = false;
  var pendingRecheck = false;
  var requestSeq = 0;
  var lastFenSent = '';
  var cancelActiveStream = null;

  function renderPartialStream(pData, pos) {
    ensureCard();
    if (pData.eval && pData.eval !== 'N/A') {
      evalBadgeEl.style.display = '';
      evalBadgeEl.textContent = pData.eval;
    }
    if (pData.depth) {
      depthBadgeEl.style.display = '';
      depthBadgeEl.textContent = '⚡d' + pData.depth;
    }
    if (typeof pData.eval_bar === 'number') {
      evalBarWhiteEl.style.width = pData.eval_bar + '%';
    }
    renderFormattedMove(moveBoxEl, pData.display || 'Refinando...');
    if (miniPillBarEl && pData.pt_san) {
      miniPillBarEl.textContent = '[' + (pData.eval || '...') + '] ' + pData.pt_san + ' (' + pData.from + '→' + pData.to + ') ⚡d' + (pData.depth || '');
    }
    if (pData.candidates && pData.candidates.length) {
      drawArrows(pData.candidates, null, pos.flipped, null);
    }
  }

  function triggerPonder(pos) {
    if (!settings.enablePonder || !pos || !pos.fen) return;
    if (pos.fen === lastPonderedFen) return;
    lastPonderedFen = pos.fen;
    apiRequest(
      '/ponder',
      'POST',
      {
        fen: pos.fen,
        multipv: settings.deepMode ? 1 : (settings.showTop3Arrows ? 3 : 1),
        include_threat: settings.showThreatArrow,
        deep_mode: settings.deepMode
      },
      null
    );
  }

  function analyze(force) {
    ensureCard();
    var pos = parsePosition();
    if (!pos) {
      if (force) setSimpleMessage('Tabuleiro não encontrado nesta página.');
      return;
    }

    if (!force) {
      if (!settings.autoAnalyze) {
        if (pos.moved) {
          removeArrow();
          lastFenSent = '';
          setWaitingState('Posição atualizada — clique em Analisar (Alt+X) para ver as possibilidades.', 'Modo manual');
        }
        return;
      }

      var isInitial = pos.placement === INITIAL_PLACEMENT;
      if (isInitial && pos.myColor === 'w' && !settings.autoStartWhite) {
        removeArrow();
        setWaitingState('Você inicia de Brancas — clique em Analisar (Alt+X) quando quiser.', 'Sua vez (Brancas)');
        return;
      }

      if (settings.onlyMyTurn && pos.turn !== pos.myColor) {
        removeArrow();
        lastFenSent = '';
        var waitMsg = isInitial
          ? 'Você está de Pretas — aguardando o 1º lance das Brancas...'
          : (settings.enablePonder
            ? 'Aguardando jogada do adversário (pré-calculando sua resposta)...'
            : 'Aguardando jogada do adversário...');
        setWaitingState(waitMsg, 'Vez do adversário');
        if (!isInitial) triggerPonder(pos);
        return;
      }

      if (pos.fen === lastFenSent) return;
    }

    if (analyzing) {
      pendingRecheck = true;
      return;
    }

    lastFenSent = pos.fen;
    if (recentFens[recentFens.length - 1] !== pos.fen) {
      recentFens.push(pos.fen);
      if (recentFens.length > 24) recentFens.shift();
    }
    if (cancelActiveStream) {
      cancelActiveStream();
      cancelActiveStream = null;
    }
    analyzing = true;
    pendingRecheck = false;
    var mySeq = ++requestSeq;

    var statusLabel = pos.placement === INITIAL_PLACEMENT && pos.myColor === 'w'
      ? 'Você inicia de Brancas — calculando melhor abertura...'
      : (settings.deepMode
        ? 'Calculando ao vivo (Modo Super-GM)...'
        : 'Calculando ao vivo (Top 3)...');
    moveBoxEl.textContent = statusLabel;

    cancelActiveStream = apiStream(
      '/best-move-stream',
      {
        fen: pos.fen,
        site: site,
        multipv: settings.deepMode ? 1 : (settings.showTop3Arrows ? 3 : 1),
        include_threat: settings.showThreatArrow,
        deep_mode: settings.deepMode,
        prev_eval_cp: lastEvalCp,
        recent_fens: recentFens.slice(-20)
      },
      function onPartial(pData) {
        if (mySeq !== requestSeq) return;
        setOnline(true);
        renderPartialStream(pData, pos);
      },
      function onFinal(d) {
        analyzing = false;
        cancelActiveStream = null;

        if (mySeq !== requestSeq || pendingRecheck) {
          var latest = parsePosition();
          if (latest && latest.fen !== pos.fen) {
            pendingRecheck = false;
            setTimeout(function () { analyze(false); }, 40);
            return;
          }
          pendingRecheck = false;
        }

        setOnline(true);
        if (d && d.from && d.to && d.from !== 'N/A') {
          renderAnalysis(d, pos, mySeq);
        } else {
          setSimpleMessage((d && d.display ? d.display.replace(/\*\*/g, '') : 'Sem sugestão no momento.'));
          removeArrow();
        }
      },
      function onErr(err) {
        analyzing = false;
        cancelActiveStream = null;
        if (err && err.status === 401) {
          setOnline(true);
          setSimpleMessage('Token de acesso inválido. Abra o ícone da extensão e informe o token.');
          removeArrow();
          return;
        }
        setOnline(false);
        setSimpleMessage('Servidor offline em ' + settings.serverUrl + '. Rode o iniciar.bat ou verifique o túnel remoto.');
        removeArrow();
      }
    );
  }

  // Smooth anti-lag debounce (240ms) + idle scheduling (zero browser frame drops)
  var debounceTimer = null;
  function scheduleAnalyze() {
    if (document.hidden) return;
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(function () {
      if (document.hidden) return;
      if (typeof window.requestIdleCallback === 'function') {
        window.requestIdleCallback(function () { analyze(false); }, { timeout: 120 });
      } else {
        window.requestAnimationFrame(function () { analyze(false); });
      }
    }, 240);
  }

  function isOwnOverlayNode(node) {
    if (!node || node.nodeType !== 1) return false;
    var id = node.id || '';
    if (id === 'chess-pro-arrow-layer' || id === 'chess-pro-overlay') return true;
    return !!(node.closest && (node.closest('#chess-pro-arrow-layer') || node.closest('#chess-pro-overlay')));
  }

  function isChessPieceOrMoveNode(node) {
    if (!node || node.nodeType !== 1) return false;
    if (isOwnOverlayNode(node)) return false;
    var tag = node.tagName ? node.tagName.toUpperCase() : '';
    if (tag === 'PIECE') return true;
    var cls = (node.className && node.className.baseVal !== undefined ? node.className.baseVal : node.className) || '';
    if (typeof cls === 'string') {
      if (cls.indexOf('piece') >= 0 || cls.indexOf('highlight') >= 0 || cls.indexOf('last-move') >= 0) {
        return true;
      }
    }
    return false;
  }

  function hasRelevantMutation(mutations, boardNode) {
    for (var i = 0; i < mutations.length; i++) {
      var m = mutations[i];
      if (isOwnOverlayNode(m.target)) continue;

      if (m.type === 'attributes') {
        if (m.target === boardNode && m.attributeName === 'class') return true;
        if (isChessPieceOrMoveNode(m.target)) return true;
        continue;
      }

      if (m.type === 'childList') {
        var added = m.addedNodes;
        for (var a = 0; a < added.length; a++) {
          if (isChessPieceOrMoveNode(added[a])) return true;
        }
        var removed = m.removedNodes;
        for (var r = 0; r < removed.length; r++) {
          if (isChessPieceOrMoveNode(removed[r])) return true;
        }
      }
    }
    return false;
  }

  // ---------- SPA Watchdog (auto-reconnect when Chess.com / Lichess replaces board DOM) ----------
  var observedBoardEl = null;
  var activeObserver = null;
  var lastFocusSyncAt = 0;

  function attachObserver(target) {
    if (activeObserver) {
      try { activeObserver.disconnect(); } catch (_e) {}
    }
    observedBoardEl = target;
    resetGameState();
    ensureCard();
    activeObserver = new MutationObserver(function (mutations) {
      if (hasRelevantMutation(mutations, target)) {
        scheduleAnalyze();
      }
    });
    activeObserver.observe(target, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'class'] });
    checkHealth(function () {
      analyze(false);
    });
  }

  function startWatchdog() {
    var target = boardElement();
    if (target) attachObserver(target);

    setInterval(function () {
      if (document.hidden) return;
      var current = boardElement();
      if (current && (!observedBoardEl || !document.contains(observedBoardEl) || current !== observedBoardEl)) {
        attachObserver(current);
      }
    }, 3000);
  }

  window.addEventListener('focus', function () {
    var now = Date.now();
    if (now - lastFocusSyncAt < 5000) return;
    lastFocusSyncAt = now;
    checkHealth(function () {
      if (settings.autoAnalyze) scheduleAnalyze();
    });
  });

  window.addEventListener('keydown', function (e) {
    if (e.altKey && !e.ctrlKey && !e.metaKey && (e.key === 'x' || e.key === 'X')) {
      e.preventDefault();
      analyze(true);
    }
  });

  function boot() {
    loadSettings(function () {
      startWatchdog();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }

  window.chessPro = {
    analyze: analyze,
    parsePosition: parsePosition,
    drawArrows: drawArrows,
    drawPvSequence: drawPvSequence,
    removeArrow: removeArrow
  };
})();
