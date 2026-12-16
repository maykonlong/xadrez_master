/**
 * Chess Pro Assistant v2.0 - Content Script (Chess.com + Lichess)
 * DOM -> FEN (with castling inference & accurate turn detection),
 * MultiPV Top-3 arrows + threat arrow, Eval bar, WDL bar, PV line, motifs & Coach card.
 */
(function () {
  'use strict';

  var DEFAULT_API = 'http://127.0.0.1:8000';
  var settings = {
    serverUrl: DEFAULT_API,
    apiToken: '',
    deepMode: false,
    showTop3Arrows: true,
    showThreatArrow: true
  };

  var site = location.hostname.indexOf('lichess') >= 0 ? 'lichess.org' : 'www.chess.com';
  var PIECE_LETTER = { pawn: 'p', knight: 'n', bishop: 'b', rook: 'r', queen: 'q', king: 'k' };
  var FILES = 'abcdefgh';

  // ---------- Settings sync ----------
  function normalizeUrl(raw) {
    var u = String(raw || '').trim().replace(/\/+$/, '');
    return u || DEFAULT_API;
  }

  function loadSettings(cb) {
    if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.sync) {
      chrome.storage.sync.get(
        {
          serverUrl: DEFAULT_API,
          apiToken: '',
          deepMode: false,
          showTop3Arrows: true,
          showThreatArrow: true
        },
        function (items) {
          settings.serverUrl = normalizeUrl(items.serverUrl);
          settings.apiToken = String(items.apiToken || '').trim();
          settings.deepMode = !!items.deepMode;
          settings.showTop3Arrows = items.showTop3Arrows !== false;
          settings.showThreatArrow = items.showThreatArrow !== false;
          updateGmBtn();
          if (cb) cb();
        }
      );
      chrome.storage.onChanged.addListener(function (changes, area) {
        if (area !== 'sync') return;
        if (changes.serverUrl) settings.serverUrl = normalizeUrl(changes.serverUrl.newValue);
        if (changes.apiToken) settings.apiToken = String(changes.apiToken.newValue || '').trim();
        if (changes.deepMode) {
          settings.deepMode = !!changes.deepMode.newValue;
          updateGmBtn();
        }
        if (changes.showTop3Arrows) settings.showTop3Arrows = changes.showTop3Arrows.newValue !== false;
        if (changes.showThreatArrow) settings.showThreatArrow = changes.showThreatArrow.newValue !== false;
        if (lastAnalysis && lastPos) {
          drawArrows(lastAnalysis.candidates, lastAnalysis.threat, lastPos.flipped, null);
        }
        checkHealth();
      });
    } else if (cb) {
      cb();
    }
  }

  // ---------- API transport (via MV3 background worker, fallback to fetch) ----------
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
            cb({ ok: false, status: 0, error: 'Falha interna da extensão.' });
            return;
          }
          cb(res);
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
        return r.json().then(function (d) { cb({ ok: r.ok, status: r.status, data: d }); });
      })
      .catch(function (err) {
        cb({ ok: false, status: 0, error: err && err.message ? err.message : 'Servidor offline' });
      });
  }

  // ---------- Board & FEN helpers ----------
  function boardArray() {
    var rows = [];
    for (var r = 0; r < 8; r++) rows.push(['', '', '', '', '', '', '', '']);
    return rows;
  }

  function inferCastlingRights(rows) {
    var rights = '';
    if (rows[0][4] === 'K') {
      if (rows[0][7] === 'R') rights += 'K';
      if (rows[0][0] === 'R') rights += 'Q';
    }
    if (rows[7][4] === 'k') {
      if (rows[7][7] === 'r') rights += 'k';
      if (rows[7][0] === 'r') rights += 'q';
    }
    return rights || '-';
  }

  function fenFromRows(rows, turn, castling, ep) {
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
    var castleStr = castling || inferCastlingRights(rows);
    return parts.join('/') + ' ' + turn + ' ' + castleStr + ' ' + (ep || '-') + ' 0 1';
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

  // ---------- Chess.com Parser ----------
  function parseChessCom() {
    var board = document.querySelector('.board, .chess-board, #board, [data-board-id], wc-chess-board');
    if (!board) return null;
    var flipped = board.classList.contains('flipped') ||
      !!document.querySelector('div.board.flipped, .board-view.board.flipped, wc-chess-board.flipped');
    var rows = boardArray();
    var pieceCount = 0;
    var pieces = board.querySelectorAll('.piece');
    pieces.forEach(function (el) {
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
    var turn = detectChessComTurn(board, flipped, rows);
    return { fen: fenFromRows(rows, turn), flipped: flipped, turn: turn };
  }

  function detectChessComTurn(board, flipped, rows) {
    var myColor = flipped ? 'b' : 'w';
    var boardRect = board.getBoundingClientRect();
    var boardMidY = boardRect.top + boardRect.height / 2;

    // 1) Active clock position relative to the board midpoint
    var activeClock = document.querySelector(
      '[data-testid="clock-player-turn"], .clock-player-turn, .clock-component.clock-player-turn'
    );
    if (activeClock && boardRect.height > 0) {
      var cRect = activeClock.getBoundingClientRect();
      if (cRect.height > 0) {
        var clockMidY = cRect.top + cRect.height / 2;
        return clockMidY >= boardMidY ? myColor : otherColor(myColor);
      }
    }

    // 2) Last move highlight: whichever highlighted square currently holds a piece moved last
    var hl = board.querySelectorAll('.highlight');
    if (hl.length) {
      for (var i = 0; i < hl.length; i++) {
        var cm = (hl[i].className || '').match(/square-(\d)(\d)/);
        if (!cm) continue;
        var f = parseInt(cm[1], 10) - 1;
        var r = parseInt(cm[2], 10) - 1;
        if (r >= 0 && r <= 7 && f >= 0 && f <= 7 && rows[r][f]) {
          var movedColor = rows[r][f] === rows[r][f].toUpperCase() ? 'w' : 'b';
          return otherColor(movedColor);
        }
      }
    }

    return myColor;
  }

  // ---------- Lichess Parser ----------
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
      if (el.classList.contains('ghost')) return;
      var classes = parseClasses(el);
      var color = classes.indexOf('white') >= 0 ? 'w' : (classes.indexOf('black') >= 0 ? 'b' : null);
      var type = null;
      Object.keys(PIECE_LETTER).forEach(function (k) { if (classes.indexOf(k) >= 0) type = k; });
      if (!color || !type) return;
      var m = (el.getAttribute('style') || '').match(/translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)/);
      if (!m) return;
      var col = Math.round(parseFloat(m[1]) / cell);
      var row = Math.round(parseFloat(m[2]) / cell);
      var file = flipped ? 7 - col : col;
      var rank = flipped ? row : 7 - row;
      if (file < 0 || file > 7 || rank < 0 || rank > 7) return;
      var letter = PIECE_LETTER[type];
      rows[rank][file] = color === 'w' ? letter.toUpperCase() : letter;
      pieceCount++;
    });

    if (pieceCount < 2 || !hasBothKings(rows)) return null;
    var turn = detectLichessTurn(board, flipped, rows, cell);
    return { fen: fenFromRows(rows, turn), flipped: flipped, turn: turn };
  }

  function detectLichessTurn(board, flipped, rows, cell) {
    var myColor = flipped ? 'b' : 'w';

    // 1) Running clock on bottom vs top
    if (document.querySelector('.rclock-bottom.running, .rclock-bottom .rclock-turn')) {
      return myColor;
    }
    if (document.querySelector('.rclock-top.running, .rclock-top .rclock-turn')) {
      return otherColor(myColor);
    }

    // 2) Last move squares on cg-board
    var lastMoves = board.querySelectorAll('square.last-move');
    if (lastMoves.length && cell > 0) {
      for (var i = 0; i < lastMoves.length; i++) {
        var m = (lastMoves[i].getAttribute('style') || '').match(/translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)/);
        if (!m) continue;
        var col = Math.round(parseFloat(m[1]) / cell);
        var row = Math.round(parseFloat(m[2]) / cell);
        var file = flipped ? 7 - col : col;
        var rank = flipped ? row : 7 - row;
        if (file >= 0 && file <= 7 && rank >= 0 && rank <= 7 && rows[rank][file]) {
          var movedColor = rows[rank][file] === rows[rank][file].toUpperCase() ? 'w' : 'b';
          return otherColor(movedColor);
        }
      }
    }

    return myColor;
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

  // ---------- Multi-Arrow SVG Overlay ----------
  var ARROW_STYLES = [
    { id: 'c1', color: 'rgba(129, 182, 76, 0.90)', width: 1.75 },
    { id: 'c2', color: 'rgba(56, 189, 248, 0.58)', width: 1.35 },
    { id: 'c3', color: 'rgba(251, 191, 36, 0.45)', width: 1.15 }
  ];
  var THREAT_STYLE = { id: 'threat', color: 'rgba(239, 68, 68, 0.78)', width: 1.35, dashed: true };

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

  function appendArrowLine(svg, ns, fromSq, toSq, flipped, style, opacity) {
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
  }

  function drawArrows(candidates, threat, flipped, highlightUci) {
    removeArrow();
    var board = boardElement();
    if (!board) return;
    var list = Array.isArray(candidates) ? candidates : [];
    var visibleList = settings.showTop3Arrows ? list.slice(0, 3) : list.slice(0, 1);
    if (!visibleList.length && !(settings.showThreatArrow && threat)) return;

    if (getComputedStyle(board).position === 'static') board.style.position = 'relative';
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('id', 'chess-pro-arrow-layer');
    svg.setAttribute('viewBox', '0 0 100 100');
    svg.setAttribute('preserveAspectRatio', 'none');

    var defs = document.createElementNS(ns, 'defs');
    ARROW_STYLES.forEach(function (st) { addMarker(defs, ns, st.id, st.color); });
    addMarker(defs, ns, THREAT_STYLE.id, THREAT_STYLE.color);
    svg.appendChild(defs);

    // Draw threat arrow first (underneath primary moves)
    if (settings.showThreatArrow && threat && threat.from && threat.to) {
      var threatOp = highlightUci ? (highlightUci === 'THREAT' ? 1.0 : 0.15) : 0.85;
      appendArrowLine(svg, ns, threat.from, threat.to, flipped, THREAT_STYLE, threatOp);
    }

    // Draw #3 -> #2 -> #1 so #1 is always on top
    for (var i = visibleList.length - 1; i >= 0; i--) {
      var c = visibleList[i];
      if (!c || !c.from || !c.to || c.from === 'N/A') continue;
      var st = ARROW_STYLES[i] || ARROW_STYLES[2];
      var op = highlightUci ? (highlightUci === c.uci ? 1.0 : 0.18) : 1.0;
      appendArrowLine(svg, ns, c.from, c.to, flipped, st, op);
    }

    board.appendChild(svg);
  }

  function removeArrow() {
    var old = document.getElementById('chess-pro-arrow-layer');
    if (old && old.parentNode) old.parentNode.removeChild(old);
  }

  // ---------- Professional Overlay Card (safe DOM builders) ----------
  var cardEl = null;
  var statusDotEl = null;
  var depthBadgeEl = null;
  var evalBadgeEl = null;
  var gmBtnEl = null;
  var contextBarEl = null;
  var evalBarWhiteEl = null;
  var wdlWrapEl = null;
  var moveBoxEl = null;
  var motifsEl = null;
  var coachEl = null;
  var pvBoxEl = null;
  var candsEl = null;
  var threatEl = null;

  var lastAnalysis = null;
  var lastPos = null;

  function updateGmBtn() {
    if (!gmBtnEl) return;
    gmBtnEl.classList.toggle('active', !!settings.deepMode);
    gmBtnEl.title = settings.deepMode
      ? 'Modo Super-GM ATIVO (100% CPU focado no #1)'
      : 'Ativar Modo Super-GM (100% CPU focado no #1)';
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

    // Header
    var header = el('div');
    header.id = 'chess-pro-header';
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
    gmBtnEl = el('button', 'chess-pro-gm-btn', 'GM');
    gmBtnEl.type = 'button';
    updateGmBtn();
    var minBtn = el('button', '', '—');
    minBtn.id = 'chess-pro-minimize';
    minBtn.title = 'Minimizar/esconder';
    headerRight.appendChild(gmBtnEl);
    headerRight.appendChild(minBtn);
    header.appendChild(title);
    header.appendChild(headerRight);

    // Content
    var content = el('div');
    content.id = 'chess-pro-content';

    // Context Bar (Game Phase + Opening ECO + Syzygy TB)
    contextBarEl = el('div', 'chess-pro-context-bar');
    contextBarEl.style.display = 'none';
    content.appendChild(contextBarEl);

    // Eval Bar
    var evalBarTrack = el('div', 'chess-pro-evalbar-track');
    evalBarWhiteEl = el('div', 'chess-pro-evalbar-white');
    evalBarWhiteEl.style.width = '50%';
    evalBarTrack.appendChild(evalBarWhiteEl);
    content.appendChild(evalBarTrack);

    // WDL Bar
    wdlWrapEl = el('div', 'chess-pro-wdl-wrap');
    wdlWrapEl.style.display = 'none';
    content.appendChild(wdlWrapEl);

    // Primary Move + Motifs + Coach
    moveBoxEl = el('div', 'chess-pro-move-display', 'Aguardando posição...');
    content.appendChild(moveBoxEl);

    motifsEl = el('div', 'chess-pro-motifs');
    motifsEl.style.display = 'none';
    content.appendChild(motifsEl);

    coachEl = el('div', 'chess-pro-coach');
    coachEl.style.display = 'none';
    content.appendChild(coachEl);

    // PV Line
    pvBoxEl = el('div', 'chess-pro-pv');
    pvBoxEl.style.display = 'none';
    content.appendChild(pvBoxEl);

    // Threat Banner
    threatEl = el('div', 'chess-pro-threat');
    threatEl.style.display = 'none';
    threatEl.addEventListener('mouseenter', function () {
      if (lastAnalysis && lastPos) drawArrows(lastAnalysis.candidates, lastAnalysis.threat, lastPos.flipped, 'THREAT');
    });
    threatEl.addEventListener('mouseleave', function () {
      if (lastAnalysis && lastPos) drawArrows(lastAnalysis.candidates, lastAnalysis.threat, lastPos.flipped, null);
    });
    content.appendChild(threatEl);

    // Top 3 Candidates
    candsEl = el('div', 'chess-pro-candidates');
    candsEl.style.display = 'none';
    content.appendChild(candsEl);

    // Actions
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
    wrap.appendChild(content);
    document.body.appendChild(wrap);
    cardEl = wrap;

    gmBtnEl.addEventListener('click', function () {
      settings.deepMode = !settings.deepMode;
      updateGmBtn();
      if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.sync) {
        chrome.storage.sync.set({ deepMode: settings.deepMode });
      }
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

    checkHealth();
    return cardEl;
  }

  function setOnline(on) {
    ensureCard();
    if (statusDotEl) statusDotEl.className = on ? 'online' : 'offline';
  }

  function setSimpleMessage(msg) {
    ensureCard();
    moveBoxEl.textContent = msg;
    if (contextBarEl) contextBarEl.style.display = 'none';
    motifsEl.style.display = 'none';
    coachEl.style.display = 'none';
    pvBoxEl.style.display = 'none';
    candsEl.style.display = 'none';
    threatEl.style.display = 'none';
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

  function renderAnalysis(d, pos) {
    ensureCard();
    lastAnalysis = d;
    lastPos = pos;

    // Eval badge + depth + bar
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

    // WDL bar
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

    // Context Bar (Game phase + Opening + Syzygy Tablebase)
    if (contextBarEl) {
      contextBarEl.textContent = '';
      var hasCtx = false;
      if (d.phase) {
        contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill phase', d.phase));
        hasCtx = true;
      }
      if (d.tablebase) {
        contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill tb', 'Tablebase 7p (Perfeito)'));
        hasCtx = true;
      } else if (d.opening && d.opening.name) {
        var openLabel = (d.opening.eco ? d.opening.eco + ' · ' : '') + d.opening.name;
        contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill opening', openLabel));
        hasCtx = true;
      }
      if (d.deep_mode && !d.tablebase) {
        contextBarEl.appendChild(el('span', 'chess-pro-ctx-pill gm', 'Super-GM'));
        hasCtx = true;
      }
      contextBarEl.style.display = hasCtx ? '' : 'none';
    }

    // Primary move
    renderFormattedMove(moveBoxEl, d.display || 'Sem sugestão no momento.');

    // Motif chips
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

    // Coach explanation
    if (d.coach) {
      coachEl.style.display = '';
      coachEl.textContent = d.coach;
    } else {
      coachEl.style.display = 'none';
    }

    // PV line
    if (Array.isArray(d.pv_pt) && d.pv_pt.length) {
      pvBoxEl.style.display = '';
      pvBoxEl.textContent = '';
      pvBoxEl.appendChild(el('span', 'chess-pro-pv-label', 'Linha: '));
      pvBoxEl.appendChild(document.createTextNode(d.pv_pt.join(' → ')));
    } else {
      pvBoxEl.style.display = 'none';
    }

    // Threat banner
    if (d.threat && d.threat.description) {
      threatEl.style.display = '';
      renderFormattedMove(threatEl, '⚠ ' + d.threat.description);
    } else {
      threatEl.style.display = 'none';
    }

    // Top 3 Candidates
    if (Array.isArray(d.candidates) && d.candidates.length > 1) {
      candsEl.style.display = '';
      candsEl.textContent = '';
      candsEl.appendChild(el('div', 'chess-pro-cands-title', 'Top ' + d.candidates.length + ' lances candidatos'));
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

    drawArrows(d.candidates, d.threat, pos.flipped, null);
  }

  function checkHealth() {
    apiRequest('/health', 'GET', null, function (res) {
      var ok = !!(res && res.ok && res.data);
      setOnline(ok);
      if (ok && res.data.engine_ready === false) {
        setSimpleMessage('Servidor no ar, mas o Stockfish não foi encontrado. Rode o iniciar.bat.');
      } else if (ok && res.data.auth_required && !settings.apiToken) {
        setSimpleMessage('Servidor exige Token de acesso remoto. Configure no ícone da extensão.');
      }
    });
  }

  // ---------- Analysis Loop ----------
  var analyzing = false;
  var lastFenSent = '';

  function analyze(force) {
    ensureCard();
    if (analyzing) return;
    var pos = parsePosition();
    if (!pos) {
      setSimpleMessage('Tabuleiro não encontrado nesta página.');
      return;
    }
    if (!force && pos.fen === lastFenSent) return;
    lastFenSent = pos.fen;
    analyzing = true;
    moveBoxEl.textContent = settings.deepMode
      ? 'Calculando (Modo Super-GM — profundidade máxima)...'
      : 'Analisando (Stockfish MultiPV)...';

    apiRequest(
      '/best-move',
      'POST',
      {
        fen: pos.fen,
        site: site,
        multipv: settings.deepMode ? 1 : (settings.showTop3Arrows ? 3 : 1),
        include_threat: settings.showThreatArrow,
        deep_mode: settings.deepMode
      },
      function (res) {
        analyzing = false;
        if (!res || !res.data) {
          setOnline(false);
          setSimpleMessage('Servidor offline em ' + settings.serverUrl + '. Rode o iniciar.bat ou verifique o túnel remoto.');
          removeArrow();
          return;
        }
        if (res.status === 401) {
          setOnline(true);
          setSimpleMessage('Token de acesso inválido. Abra o ícone da extensão e informe o token.');
          removeArrow();
          return;
        }
        setOnline(true);
        var d = res.data;
        if (d && d.from && d.to && d.from !== 'N/A') {
          renderAnalysis(d, pos);
        } else {
          setSimpleMessage((d && d.display ? d.display.replace(/\*\*/g, '') : 'Sem sugestão no momento.'));
          removeArrow();
        }
      }
    );
  }

  var debounceTimer = null;
  function scheduleAnalyze() {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(function () { analyze(false); }, 380);
  }

  function initObserver() {
    var target = boardElement();
    if (!target) { setTimeout(initObserver, 1500); return; }
    ensureCard();
    var observer = new MutationObserver(function () { scheduleAnalyze(); });
    observer.observe(target, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'class'] });
    analyze(false);
  }

  window.addEventListener('keydown', function (e) {
    if (e.altKey && !e.ctrlKey && !e.metaKey && (e.key === 'x' || e.key === 'X')) {
      e.preventDefault();
      analyze(true);
    }
  });

  function boot() {
    loadSettings(function () {
      initObserver();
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
    removeArrow: removeArrow
  };
})();
