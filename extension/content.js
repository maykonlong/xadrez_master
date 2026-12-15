/**
 * Chess Pro Assistant - content script (Chess.com + Lichess)
 * DOM -> FEN, deteccao de turno/orientacao, seta SVG e card com o melhor lance.
 */
(function () {
  'use strict';

  var API = 'http://127.0.0.1:8000';
  var site = location.hostname.indexOf('lichess') >= 0 ? 'lichess.org' : 'www.chess.com';

  var PIECE_LETTER = { pawn: 'p', knight: 'n', bishop: 'b', rook: 'r', queen: 'q', king: 'k' };
  var FILES = 'abcdefgh';

  // ---------- helpers ----------
  function sq(file, rank) { return FILES[file] + (rank + 1); }

  function boardArray() {
    var rows = [];
    for (var r = 0; r < 8; r++) { rows.push(['', '', '', '', '', '', '', '']); }
    return rows;
  }

  function fenFromRows(rows, turn, castling, ep) {
    var parts = [];
    for (var r = 7; r >= 0; r--) {
      var line = '', empty = 0;
      for (var f = 0; f < 8; f++) {
        var p = rows[r][f];
        if (!p) { empty++; continue; }
        if (empty) { line += empty; empty = 0; }
        line += p;
      }
      if (empty) line += empty;
      parts.push(line);
    }
    return parts.join('/') + ' ' + turn + ' ' + (castling || '-') + ' ' + (ep || '-') + ' 0 1';
  }

  function parseClasses(el) {
    var cls = (el.className && el.className.baseVal !== undefined ? el.className.baseVal : el.className) || '';
    return String(cls).split(/\s+/);
  }

  // ---------- Chess.com ----------
  function parseChessCom() {
    var board = document.querySelector('.board, .chess-board, #board, [data-board-id]');
    if (!board) return null;
    var flipped = board.classList.contains('flipped') ||
      !!document.querySelector('div.board.flipped, .board-view.board.flipped');
    var rows = boardArray();
    var pieces = board.querySelectorAll('.piece');
    pieces.forEach(function (el) {
      var classes = parseClasses(el);
      var piece = null, sqName = null;
      classes.forEach(function (c) {
        if (/^[wb][pnbrqk]$/.test(c)) piece = c;
        var m = c.match(/^square-(\d)(\d)$/);
        if (m) sqName = { file: parseInt(m[1], 10) - 1, rank: parseInt(m[2], 10) - 1 };
      });
      if (!piece || !sqName) return;
      var letter = piece[1];
      if (piece[0] === 'w') letter = letter.toUpperCase();
      rows[sqName.rank][sqName.file] = letter;
    });
    var turn = detectChessComTurn(board, flipped);
    return { fen: fenFromRows(rows, turn), flipped: flipped };
  }

  function detectChessComTurn(board, flipped) {
    var myColor = flipped ? 'b' : 'w';
    var active = document.querySelector('[data-testid="clock-player-turn"], .clock-player-turn, .player-turn');
    if (active) {
      var ht = (board.getBoundingClientRect().top + active.getBoundingClientRect().top) / 2;
      // Simplificacao segura: se o relogio do jogador (embaixo) esta ativo, e nossa vez.
      return myColor;
    }
    var hl = document.querySelectorAll('.highlight');
    if (hl.length) {
      var lastSq = null;
      hl.forEach(function (h) {
        var cm = (h.className || '').match(/square-(\d)(\d)/);
        if (cm) lastSq = { f: parseInt(cm[1], 10) - 1, r: parseInt(cm[2], 10) - 1 };
      });
      if (lastSq) {
        var p = boardPieceAt(board, lastSq.f, lastSq.r);
        if (p) return p === p.toUpperCase() ? 'b' : 'w';
      }
    }
    return myColor;
  }

  function boardPieceAt(board, file, rank) {
    var found = null;
    board.querySelectorAll('.piece').forEach(function (el) {
      parseClasses(el).forEach(function (c) {
        var m = c.match(/^square-(\d)(\d)$/);
        if (m && parseInt(m[1], 10) - 1 === file && parseInt(m[2], 10) - 1 === rank) {
          var pm = (el.className || '').match(/\b([wb][pnbrqk])\b/);
          if (pm) found = pm[1][0] === 'w' ? pm[1][1].toUpperCase() : pm[1][1];
        }
      });
    });
    return found;
  }
  // ---------- Lichess ----------
  function parseLichess() {
    var wrap = document.querySelector('.cg-wrap');
    var board = document.querySelector('cg-board');
    if (!wrap || !board) return null;
    var flipped = wrap.classList.contains('orientation-black');
    var rect = board.getBoundingClientRect();
    if (!rect.width) return null;
    var cell = rect.width / 8;
    var rows = boardArray();
    board.querySelectorAll('piece').forEach(function (el) {
      var classes = parseClasses(el);
      var color = classes.indexOf('white') >= 0 ? 'w' : (classes.indexOf('black') >= 0 ? 'b' : null);
      var type = null;
      Object.keys(PIECE_LETTER).forEach(function (k) { if (classes.indexOf(k) >= 0) type = k; });
      if (!color || !type) return;
      var m = (el.getAttribute('style') || '').match(/translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)/);
      if (!m) return;
      var col = Math.round(parseFloat(m[1]) / cell);
      var row = Math.round(parseFloat(m[2]) / cell);
      var file, rank;
      if (flipped) { file = 7 - col; rank = row; } else { file = col; rank = 7 - row; }
      if (file < 0 || file > 7 || rank < 0 || rank > 7) return;
      var letter = PIECE_LETTER[type];
      rows[rank][file] = color === 'w' ? letter.toUpperCase() : letter;
    });
    var turn = detectLichessTurn(flipped);
    return { fen: fenFromRows(rows, turn), flipped: flipped };
  }

  function detectLichessTurn(flipped) {
    var myColor = flipped ? 'b' : 'w';
    var active = document.querySelector('.rclock-turn');
    if (active) return myColor;
    return myColor;
  }

  function parsePosition() {
    return site === 'lichess.org' ? parseLichess() : parseChessCom();
  }

  function boardElement() {
    if (site === 'lichess.org') {
      return document.querySelector('.cg-wrap') || document.querySelector('cg-board');
    }
    return document.querySelector('.board, .chess-board, #board, [data-board-id]');
  }

  // ---------- Seta SVG ----------
  function sqToXY(square, flipped) {
    var file = FILES.indexOf(square[0]);
    var rank = parseInt(square[1], 10) - 1;
    var col = flipped ? 7 - file : file;
    var row = flipped ? rank : 7 - rank;
    return { x: (col + 0.5) * 12.5, y: (row + 0.5) * 12.5 };
  }

  function drawArrow(fromSq, toSq, flipped) {
    removeArrow();
    var board = boardElement();
    if (!board || !fromSq || !toSq) return;
    if (getComputedStyle(board).position === 'static') board.style.position = 'relative';
    var a = sqToXY(fromSq, flipped), b = sqToXY(toSq, flipped);
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('id', 'chess-pro-arrow-layer');
    svg.setAttribute('viewBox', '0 0 100 100');
    svg.setAttribute('preserveAspectRatio', 'none');
    var defs = document.createElementNS(ns, 'defs');
    var marker = document.createElementNS(ns, 'marker');
    marker.setAttribute('id', 'chess-pro-arrow-head');
    marker.setAttribute('viewBox', '0 0 10 10');
    marker.setAttribute('refX', '8');
    marker.setAttribute('refY', '5');
    marker.setAttribute('markerWidth', '3.2');
    marker.setAttribute('markerHeight', '3.2');
    marker.setAttribute('orient', 'auto-start-reverse');
    var path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M 0 0 L 10 5 L 0 10 z');
    path.setAttribute('fill', 'rgba(129,182,76,0.85)');
    marker.appendChild(path);
    defs.appendChild(marker);
    svg.appendChild(defs);
    var dx = b.x - a.x, dy = b.y - a.y;
    var len = Math.sqrt(dx * dx + dy * dy) || 1;
    var ex = b.x - (dx / len) * 4, ey = b.y - (dy / len) * 4;
    var line = document.createElementNS(ns, 'line');
    line.setAttribute('x1', a.x); line.setAttribute('y1', a.y);
    line.setAttribute('x2', ex); line.setAttribute('y2', ey);
    line.setAttribute('stroke', 'rgba(129,182,76,0.85)');
    line.setAttribute('stroke-width', '1.6');
    line.setAttribute('stroke-linecap', 'round');
    line.setAttribute('marker-end', 'url(#chess-pro-arrow-head)');
    svg.appendChild(line);
    board.appendChild(svg);
  }

  function removeArrow() {
    var old = document.getElementById('chess-pro-arrow-layer');
    if (old && old.parentNode) old.parentNode.removeChild(old);
  }
  // ---------- Card ----------
  var cardEl = null, moveEl = null, evalEl = null, statusDotEl = null;

  function ensureCard() {
    if (cardEl) return cardEl;
    var wrap = document.createElement('div');
    wrap.id = 'chess-pro-overlay';
    wrap.innerHTML =
      '<div id="chess-pro-header">' +
      '<div id="chess-pro-title">♟ Chess Pro<span id="chess-pro-status-dot" class="offline"></span>' +
      '<span id="chess-pro-eval-badge" style="display:none"></span></div>' +
      '<button id="chess-pro-minimize" title="Minimizar/esconder">—</button></div>' +
      '<div id="chess-pro-content"><div id="chess-pro-move" class="chess-pro-move-display">Aguardando sua vez...</div>' +
      '<div class="chess-pro-actions"><button id="chess-pro-force" class="chess-pro-btn primary" type="button">Forçar análise</button>' +
      '<button id="chess-pro-config" class="chess-pro-btn" type="button">Configurar</button></div></div>';
    document.body.appendChild(wrap);
    cardEl = wrap;
    moveEl = wrap.querySelector('#chess-pro-move');
    evalEl = wrap.querySelector('#chess-pro-eval-badge');
    statusDotEl = wrap.querySelector('#chess-pro-status-dot');
    wrap.querySelector('#chess-pro-minimize').addEventListener('click', function () {
      var c = wrap.querySelector('#chess-pro-content');
      c.classList.toggle('hidden');
      wrap.classList.toggle('minimized');
    });
    wrap.querySelector('#chess-pro-force').addEventListener('click', function () { analyze(true); });
    wrap.querySelector('#chess-pro-config').addEventListener('click', function () {
      window.open(API + '/', '_blank');
    });
    checkHealth();
    return cardEl;
  }

  function setMoveText(html) { ensureCard(); if (moveEl) moveEl.innerHTML = html; }
  function setEvalText(txt) {
    ensureCard();
    if (!evalEl) return;
    if (txt) { evalEl.style.display = ''; evalEl.textContent = txt; }
    else evalEl.style.display = 'none';
  }

  function setOnline(on) {
    ensureCard();
    if (statusDotEl) statusDotEl.className = on ? 'online' : 'offline';
  }

  function checkHealth() {
    fetch(API + '/health').then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
      setOnline(!!j);
      if (j && j.engine_ready === false) {
        setMoveText('Servidor no ar, mas o Stockfish não foi encontrado. Confira a pasta <b>stockfish</b> do projeto ou rode o <b>iniciar.bat</b>.');
      }
    }).catch(function () { setOnline(false); });
  }

  function mdBoldToHtml(s) {
    return String(s || '').replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  }

  // ---------- Análise ----------
  var analyzing = false;
  var lastFenSent = '';

  function analyze(force) {
    ensureCard();
    if (analyzing) return;
    var pos = parsePosition();
    if (!pos) { setMoveText('Tabuleiro não encontrado nesta página.'); return; }
    if (!force && pos.fen === lastFenSent) return;
    lastFenSent = pos.fen;
    analyzing = true;
    setMoveText('Analisando com Stockfish...');
    fetch(API + '/best-move', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ fen: pos.fen, site: site })
    }).then(function (r) { return r.json(); }).then(function (d) {
      setOnline(true);
      if (d && d.from && d.to && d.from !== 'N/A') {
        setMoveText(mdBoldToHtml(d.display));
        setEvalText(d.eval || d.eval_str || '');
        drawArrow(d.from, d.to, pos.flipped);
      } else {
        setMoveText(mdBoldToHtml((d && d.display) || 'Sem sugestão no momento.'));
        setEvalText('');
        removeArrow();
      }
    }).catch(function () {
      setOnline(false);
      setMoveText('Servidor offline. Rode o <b>iniciar.bat</b> e tente de novo.');
      removeArrow();
    }).then(function () { analyzing = false; });
  }

  var debounceTimer = null;
  function scheduleAnalyze() {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(function () { analyze(false); }, 350);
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

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initObserver);
  } else {
    initObserver();
  }

  window.chessPro = {
    analyze: analyze,
    parsePosition: parsePosition,
    drawArrow: drawArrow,
    removeArrow: removeArrow
  };
})();
