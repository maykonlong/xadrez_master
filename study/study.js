/**
 * Chess Pro v4.0 — Grandmaster Study & Review Studio Controller
 */
(function () {
  'use strict';

  var UNICODE = { K:'♔', Q:'♕', R:'♖', B:'♗', N:'♘', P:'♙', k:'♚', q:'♛', r:'♜', b:'♝', n:'♞', p:'♟' };
  var FILES = 'abcdefgh';
  var INITIAL_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';

  var rows = [];
  var turn = 'w';
  var flipped = false;
  var deepMode = false;
  var heatmapOn = false;
  var tacticalMap = null;
  var selected = null;
  var dragFrom = null;
  var lastMove = null;
  var historyStack = [];
  var lastAnalysis = null;

  // PGN & Review state
  var gameHeaders = {};
  var gamePlies = [];
  var currentPlyIdx = 0;

  // Mistake Puzzle state
  var puzzleMode = false;
  var puzzleQueue = [];
  var puzzleIndex = 0;
  var puzzleSolved = 0;

  // Play vs Bot state
  var botActive = false;
  var botPlayerColor = 'w';
  var botThinking = false;
  var botTakebackFen = null;

  // Editor state
  var editorBrush = null; // null = normal move mode, '' = erase, 'K'..'p' = place piece

  // DOM refs
  var boardEl = document.getElementById('board');
  var svgEl = document.getElementById('arrowSvg');
  var vEvalWhite = document.getElementById('vEvalWhite');
  var vEvalTop = document.getElementById('vEvalTop');
  var vEvalBot = document.getElementById('vEvalBot');
  var fenInput = document.getElementById('fenInput');
  var pgnInput = document.getElementById('pgnInput');
  var btnAnalyze = document.getElementById('btnAnalyze');
  var btnGm = document.getElementById('btnGm');
  var btnHeatmap = document.getElementById('btnHeatmap');
  var btnTurn = document.getElementById('btnTurn');
  var btnMute = document.getElementById('btnMute');
  var pgnNavBar = document.getElementById('pgnNavBar');
  var ctxPills = document.getElementById('ctxPills');
  var wdlSection = document.getElementById('wdlSection');
  var reviewNote = document.getElementById('reviewNote');
  var puzzleBanner = document.getElementById('puzzleBanner');
  var moveBox = document.getElementById('moveBox');
  var motifPills = document.getElementById('motifPills');
  var coachBox = document.getElementById('coachBox');
  var pvBox = document.getElementById('pvBox');
  var threatBox = document.getElementById('threatBox');
  var candsBox = document.getElementById('candsBox');
  var reviewStats = document.getElementById('reviewStats');
  var moveListEl = document.getElementById('moveList');
  var evalGraphEl = document.getElementById('evalGraph');
  var importedGamesEl = document.getElementById('importedGames');
  var puzzleBoxEl = document.getElementById('puzzleBox');
  var puzzleTitleEl = document.getElementById('puzzleTitle');
  var puzzlePromptEl = document.getElementById('puzzlePrompt');
  var botEloEl = document.getElementById('botElo');
  var botEloValEl = document.getElementById('botEloVal');
  var botPlayerColorEl = document.getElementById('botPlayerColor');
  var botLiveCoachEl = document.getElementById('botLiveCoach');
  var botCoachAlertEl = document.getElementById('botCoachAlert');
  var botTakebackRowEl = document.getElementById('botTakebackRow');
  var botStatusEl = document.getElementById('botStatus');
  var editorPaletteEl = document.getElementById('editorPalette');

  // ---------- Tabs ----------
  function switchTab(tabName) {
    document.querySelectorAll('.tab-btn').forEach(function (b) {
      b.classList.toggle('active', b.dataset.tab === tabName);
    });
    document.querySelectorAll('.tab-pane').forEach(function (p) {
      p.classList.toggle('active', p.id === 'tab-' + tabName);
    });
    if (tabName !== 'editor') setEditorBrush(null);
  }
  document.querySelectorAll('.tab-btn').forEach(function (btn) {
    btn.addEventListener('click', function () { switchTab(btn.dataset.tab); });
  });

  // ---------- Sound Mute ----------
  btnMute.addEventListener('click', function () {
    var next = !window.ChessSounds.isMuted();
    window.ChessSounds.setMuted(next);
    btnMute.textContent = next ? '🔇 Som OFF' : '🔊 Som ON';
  });

  // ---------- FEN & Board State ----------
  function parseFenToState(fen) {
    var parts = String(fen || '').trim().split(/\s+/);
    var ranks = (parts[0] || '').split('/');
    if (ranks.length !== 8) return false;
    var nextRows = [];
    for (var r = 0; r < 8; r++) nextRows.push(['', '', '', '', '', '', '', '']);
    for (var i = 0; i < 8; i++) {
      var rankIdx = 7 - i;
      var f = 0;
      for (var c = 0; c < ranks[i].length; c++) {
        var ch = ranks[i][c];
        if (ch >= '1' && ch <= '8') f += parseInt(ch, 10);
        else if (UNICODE[ch]) nextRows[rankIdx][f++] = ch;
      }
    }
    rows = nextRows;
    turn = parts[1] === 'b' ? 'b' : 'w';
    updateTurnBtn();
    return true;
  }

  function stateToFen() {
    var out = [];
    for (var r = 7; r >= 0; r--) {
      var line = '', empty = 0;
      for (var f = 0; f < 8; f++) {
        var p = rows[r][f];
        if (!p) { empty++; continue; }
        if (empty) { line += empty; empty = 0; }
        line += p;
      }
      if (empty) line += empty;
      out.push(line);
    }
    var castle = '';
    if (rows[0][4] === 'K') { if (rows[0][7] === 'R') castle += 'K'; if (rows[0][0] === 'R') castle += 'Q'; }
    if (rows[7][4] === 'k') { if (rows[7][7] === 'r') castle += 'k'; if (rows[7][0] === 'r') castle += 'q'; }
    return out.join('/') + ' ' + turn + ' ' + (castle || '-') + ' - 0 1';
  }

  function updateTurnBtn() { btnTurn.textContent = 'Vez: ' + (turn === 'w' ? 'Brancas' : 'Pretas'); }

  function updateVerticalEval(barPct, evalText) {
    var pct = typeof barPct === 'number' ? Math.max(2, Math.min(98, barPct)) : 50;
    vEvalWhite.style.height = pct + '%';
    var txt = evalText && evalText !== 'N/A' ? evalText : '0.0';
    if (pct >= 50) {
      vEvalTop.textContent = '';
      vEvalBot.textContent = txt;
    } else {
      vEvalTop.textContent = txt;
      vEvalBot.textContent = '';
    }
  }

  function refreshHeatmap() {
    if (!heatmapOn) { tacticalMap = null; renderBoard(); return; }
    fetch('/tactical-map', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ fen: stateToFen() })
    }).then(function (r) { return r.json(); }).then(function (d) {
      tacticalMap = d && d.tactical_map ? d.tactical_map : null;
      renderBoard();
    }).catch(function () {});
  }

  function renderBoard() {
    boardEl.textContent = '';
    fenInput.value = stateToFen();
    var hangSet = {};
    var contSet = {};
    if (heatmapOn && tacticalMap) {
      (tacticalMap.hanging_white || []).concat(tacticalMap.hanging_black || []).forEach(function (s) { hangSet[s] = true; });
      (tacticalMap.contested || []).forEach(function (s) { contSet[s] = true; });
    }

    for (var row = 0; row < 8; row++) {
      for (var col = 0; col < 8; col++) {
        var f = flipped ? 7 - col : col;
        var r = flipped ? row : 7 - row;
        var sqName = FILES[f] + (r + 1);
        var div = document.createElement('div');
        div.className = 'sq ' + ((r + f) % 2 === 1 ? 'light' : 'dark');
        if (selected && selected.r === r && selected.f === f) div.classList.add('selected');
        if (lastMove && (lastMove.from === sqName || lastMove.to === sqName)) div.classList.add('last-move');
        if (hangSet[sqName]) div.classList.add('hm-hanging');
        else if (contSet[sqName]) div.classList.add('hm-contested');

        if (col === 0) {
          var cr = document.createElement('span'); cr.className = 'coord coord-r'; cr.textContent = String(r + 1); div.appendChild(cr);
        }
        if (row === 7) {
          var cf = document.createElement('span'); cf.className = 'coord coord-f'; cf.textContent = FILES[f]; div.appendChild(cf);
        }

        var p = rows[r][f];
        if (p) {
          var sp = document.createElement('span');
          sp.className = 'piece-glyph ' + (p === p.toUpperCase() ? 'piece-w' : 'piece-b');
          sp.textContent = UNICODE[p];
          sp.draggable = editorBrush === null;
          (function (rr, ff, name) {
            sp.addEventListener('dragstart', function (ev) {
              dragFrom = { r: rr, f: ff, name: name };
              ev.dataTransfer.setData('text/plain', name);
            });
          })(r, f, sqName);
          div.appendChild(sp);
        }

        (function (rr, ff, name, sqDiv) {
          sqDiv.addEventListener('click', function () { onSquareClick(rr, ff, name); });
          sqDiv.addEventListener('dragover', function (ev) {
            if (editorBrush !== null) return;
            ev.preventDefault();
            sqDiv.classList.add('drag-over');
          });
          sqDiv.addEventListener('dragleave', function () { sqDiv.classList.remove('drag-over'); });
          sqDiv.addEventListener('drop', function (ev) {
            ev.preventDefault();
            sqDiv.classList.remove('drag-over');
            if (dragFrom && (dragFrom.r !== rr || dragFrom.f !== ff)) {
              executeUserMove(dragFrom.r, dragFrom.f, dragFrom.name, rr, ff, name);
            }
            dragFrom = null;
          });
        })(r, f, sqName, div);
        boardEl.appendChild(div);
      }
    }
  }

  function executeUserMove(fromR, fromF, fromName, toR, toF, toName) {
    if (botThinking) return;
    var prevFen = stateToFen();
    var piece = rows[fromR][fromF];
    if (!piece) return;

    var uci = fromName + toName;
    if (piece === 'P' && toR === 7) uci += 'q';
    if (piece === 'p' && toR === 0) uci += 'q';

    // Mistake Puzzle check!
    if (puzzleMode && puzzleQueue[puzzleIndex]) {
      var pz = puzzleQueue[puzzleIndex];
      if (uci === pz.best_before_uci || uci.slice(0, 4) === (pz.best_before_uci || '').slice(0, 4)) {
        window.ChessSounds.success();
        puzzleSolved++;
        puzzleBanner.style.display = 'block';
        puzzleBanner.textContent = '✓ Excelente! Você encontrou o lance correto: ' + pz.best_before_pt + ' (' + puzzleSolved + '/' + puzzleQueue.length + ')';
        applyMoveToRows(fromR, fromF, fromName, toR, toF, toName);
        clearArrows();
        renderBoard();
        setTimeout(function () { nextPuzzle(); }, 1100);
      } else {
        window.ChessSounds.error();
        puzzleBanner.style.display = 'block';
        puzzleBanner.textContent = '✗ Ainda não! Tente encontrar uma opção mais forte (ou clique em Dica).';
      }
      return;
    }

    historyStack.push(prevFen);
    var wasCapture = !!rows[toR][toF];
    applyMoveToRows(fromR, fromF, fromName, toR, toF, toName);
    if (wasCapture) window.ChessSounds.capture();
    else window.ChessSounds.move();

    clearArrows();
    renderBoard();
    if (heatmapOn) refreshHeatmap();

    // If Play vs Bot is active and now it's bot's turn
    if (botActive && turn !== botPlayerColor) {
      botTakebackFen = prevFen;
      requestBotMove(prevFen, uci);
    }
  }

  function applyMoveToRows(fromR, fromF, fromName, toR, toF, toName) {
    var piece = rows[fromR][fromF];
    rows[fromR][fromF] = '';
    if (piece === 'P' && toR === 7) piece = 'Q';
    if (piece === 'p' && toR === 0) piece = 'q';
    if (piece === 'K' && fromName === 'e1' && toName === 'g1') { rows[0][7] = ''; rows[0][5] = 'R'; }
    if (piece === 'K' && fromName === 'e1' && toName === 'c1') { rows[0][0] = ''; rows[0][3] = 'R'; }
    if (piece === 'k' && fromName === 'e8' && toName === 'g8') { rows[7][7] = ''; rows[7][5] = 'r'; }
    if (piece === 'k' && fromName === 'e8' && toName === 'c8') { rows[7][0] = ''; rows[7][3] = 'r'; }
    rows[toR][toF] = piece;
    lastMove = { from: fromName, to: toName };
    selected = null;
    turn = turn === 'w' ? 'b' : 'w';
    updateTurnBtn();
  }

  function onSquareClick(r, f, sqName) {
    // Position Editor brush mode
    if (editorBrush !== null) {
      rows[r][f] = editorBrush;
      clearArrows();
      renderBoard();
      return;
    }
    if (!selected) {
      if (rows[r][f]) { selected = { r: r, f: f, name: sqName }; renderBoard(); }
      return;
    }
    if (selected.r === r && selected.f === f) { selected = null; renderBoard(); return; }
    executeUserMove(selected.r, selected.f, selected.name, r, f, sqName);
  }

  // ---------- SVG Arrows ----------
  function sqToXY(sq) {
    var f = FILES.indexOf(sq[0]);
    var r = parseInt(sq[1], 10) - 1;
    var col = flipped ? 7 - f : f;
    var row = flipped ? r : 7 - r;
    return { x: (col + 0.5) * 12.5, y: (row + 0.5) * 12.5 };
  }
  function clearArrows() { svgEl.textContent = ''; }

  function drawArrowList(items) {
    clearArrows();
    if (!items || !items.length) return;
    var ns = 'http://www.w3.org/2000/svg';
    var defs = document.createElementNS(ns, 'defs');
    items.forEach(function (it, idx) {
      var m = document.createElementNS(ns, 'marker');
      m.setAttribute('id', 'ah-' + idx);
      m.setAttribute('viewBox', '0 0 10 10');
      m.setAttribute('refX', '8'); m.setAttribute('refY', '5');
      m.setAttribute('markerWidth', '3.1'); m.setAttribute('markerHeight', '3.1');
      m.setAttribute('orient', 'auto-start-reverse');
      var p = document.createElementNS(ns, 'path');
      p.setAttribute('d', 'M 0 0 L 10 5 L 0 10 z');
      p.setAttribute('fill', it.color);
      m.appendChild(p);
      defs.appendChild(m);
    });
    svgEl.appendChild(defs);

    items.forEach(function (it, idx) {
      var a = sqToXY(it.from), b = sqToXY(it.to);
      var dx = b.x - a.x, dy = b.y - a.y, len = Math.sqrt(dx * dx + dy * dy) || 1;
      var line = document.createElementNS(ns, 'line');
      line.setAttribute('x1', a.x); line.setAttribute('y1', a.y);
      line.setAttribute('x2', b.x - (dx / len) * 3.8); line.setAttribute('y2', b.y - (dy / len) * 3.8);
      line.setAttribute('stroke', it.color);
      line.setAttribute('stroke-width', String(it.width || 1.5));
      line.setAttribute('stroke-linecap', 'round');
      line.setAttribute('marker-end', 'url(#ah-' + idx + ')');
      if (it.dashed) line.setAttribute('stroke-dasharray', '2.5 1.8');
      if (it.opacity) line.setAttribute('opacity', String(it.opacity));
      svgEl.appendChild(line);

      if (it.num) {
        var mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
        var c = document.createElementNS(ns, 'circle');
        c.setAttribute('cx', mx); c.setAttribute('cy', my); c.setAttribute('r', '2.6');
        c.setAttribute('fill', '#18181b'); c.setAttribute('stroke', it.color); c.setAttribute('stroke-width', '0.7');
        svgEl.appendChild(c);
        var t = document.createElementNS(ns, 'text');
        t.setAttribute('x', mx); t.setAttribute('y', my + 0.95);
        t.setAttribute('text-anchor', 'middle'); t.setAttribute('font-size', '3');
        t.setAttribute('font-weight', '700'); t.setAttribute('fill', '#fff');
        t.textContent = String(it.num);
        svgEl.appendChild(t);
      }
    });
  }

  function drawCandidates(d, hlUci) {
    var colors = ['rgba(129,182,76,0.92)', 'rgba(56,189,248,0.62)', 'rgba(251,191,36,0.48)'];
    var items = [];
    if (d.threat && d.threat.from) {
      items.push({ from: d.threat.from, to: d.threat.to, color: 'rgba(239,68,68,0.8)', width: 1.35, dashed: true, opacity: hlUci ? (hlUci === 'THREAT' ? 1 : 0.15) : 0.85 });
    }
    var cands = (d.candidates || []).slice(0, 3);
    for (var i = cands.length - 1; i >= 0; i--) {
      var c = cands[i];
      items.push({ from: c.from, to: c.to, color: colors[i] || colors[2], width: i === 0 ? 1.75 : 1.3, opacity: hlUci ? (hlUci === c.uci ? 1 : 0.18) : 1 });
    }
    drawArrowList(items);
  }

  // ---------- Live SSE Streaming Analysis ----------
  function renderResult(d, isPartial) {
    lastAnalysis = d;
    updateVerticalEval(d.eval_bar, d.eval);

    ctxPills.textContent = '';
    function addPill(cls, txt) {
      var sp = document.createElement('span'); sp.className = 'pill ' + cls; sp.textContent = txt; ctxPills.appendChild(sp);
    }
    if (d.eval && d.eval !== 'N/A') addPill('green', 'Eval ' + d.eval);
    if (d.depth) addPill(isPartial ? 'gold' : '', (isPartial ? '⚡ d' : 'Prof. d') + d.depth);
    if (d.phase) addPill('', d.phase);
    if (d.tablebase) addPill('gold', 'Tablebase 7p (Perfeito)');
    else if (d.opening && d.opening.name) addPill('open', (d.opening.eco ? d.opening.eco + ' · ' : '') + d.opening.name);
    if (d.repetition_warning) addPill('red', 'Repetição ' + d.repetition_count + '×');

    moveBox.textContent = (d.display || '').replace(/\*\*/g, '');
    if (isPartial) {
      drawCandidates(d, null);
      return;
    }

    if (d.tactical_map && heatmapOn) {
      tacticalMap = d.tactical_map;
      renderBoard();
    }

    if (d.wdl && typeof d.wdl.win === 'number') {
      wdlSection.style.display = '';
      document.getElementById('wdlW').style.width = d.wdl.win + '%';
      document.getElementById('wdlD').style.width = d.wdl.draw + '%';
      document.getElementById('wdlL').style.width = d.wdl.loss + '%';
      document.getElementById('wdlWTxt').textContent = 'Vitória ' + Math.round(d.wdl.win) + '%';
      document.getElementById('wdlDTxt').textContent = 'Empate ' + Math.round(d.wdl.draw) + '%';
      document.getElementById('wdlLTxt').textContent = 'Derrota ' + Math.round(d.wdl.loss) + '%';
    } else {
      wdlSection.style.display = 'none';
    }

    motifPills.textContent = '';
    (d.motifs || []).forEach(function (m) {
      var sp = document.createElement('span');
      sp.className = 'pill ' + (m === 'Lance único' || m === 'Sacrifício tático' ? 'gold' : 'green');
      sp.textContent = m;
      motifPills.appendChild(sp);
    });
    coachBox.textContent = d.coach || '';

    if (d.pv_pt && d.pv_pt.length) {
      pvBox.style.display = '';
      pvBox.textContent = 'Linha principal (passe o mouse): ' + d.pv_pt.join(' → ');
    } else {
      pvBox.style.display = 'none';
    }

    if (d.threat && d.threat.description) {
      threatBox.style.display = 'block';
      threatBox.textContent = '⚠ ' + d.threat.description.replace(/\*\*/g, '');
    } else {
      threatBox.style.display = 'none';
    }

    candsBox.textContent = '';
    (d.candidates || []).forEach(function (c) {
      var row = document.createElement('div'); row.className = 'cand';
      var l = document.createElement('span'); l.textContent = '#' + c.rank + ' ' + c.pt_san + ' (' + c.from + ' → ' + c.to + ')';
      var r = document.createElement('span'); r.style.fontFamily = 'monospace';
      r.textContent = c.eval + (c.eval_diff ? '  ' + c.eval_diff : '');
      row.appendChild(l); row.appendChild(r);
      row.addEventListener('mouseenter', function () { drawCandidates(d, c.uci); });
      row.addEventListener('mouseleave', function () { drawCandidates(d, null); });
      candsBox.appendChild(row);
    });

    drawCandidates(d, null);
  }

  async function runStreamingAnalysis() {
    var fen = stateToFen();
    btnAnalyze.disabled = true;
    btnAnalyze.textContent = 'Calculando...';
    moveBox.textContent = 'Conectando ao Stockfish (streaming ao vivo)...';
    try {
      var resp = await fetch('/best-move-stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          fen: fen, site: 'study', multipv: deepMode ? 1 : 3,
          include_threat: true, deep_mode: deepMode,
          recent_fens: historyStack.concat([fen]),
          include_tactical_map: heatmapOn
        })
      });
      var reader = resp.body.getReader();
      var decoder = new TextDecoder();
      var buf = '';
      var finalData = null;
      while (true) {
        var chunk = await reader.read();
        if (chunk.done) break;
        buf += decoder.decode(chunk.value, { stream: true });
        var lines = buf.split('\n\n');
        buf = lines.pop();
        lines.forEach(function (block) {
          var m = block.match(/^data:\s*(.+)$/m);
          if (!m) return;
          try {
            var ev = JSON.parse(m[1]);
            if (ev.type === 'partial' && ev.data) renderResult(ev.data, true);
            else if (ev.type === 'final' && ev.data) { finalData = ev.data; renderResult(ev.data, false); }
          } catch (_e) {}
        });
      }
      if (finalData && finalData.ai_available && finalData.candidates && finalData.candidates[0]) {
        var top = finalData.candidates[0];
        fetch('/explain', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            fen: fen, pt_san: top.pt_san, from_sq: top.from, to_sq: top.to,
            eval_str: finalData.eval || 'N/A', phase: finalData.phase || 'Meio-jogo',
            opening_name: finalData.opening ? finalData.opening.name : '',
            motifs: finalData.motifs || [], pv_pt: finalData.pv_pt || [],
            threat_san: finalData.threat ? finalData.threat.pt_san : '', tb_summary: finalData.tb_summary || ''
          })
        }).then(function (r) { return r.json(); }).then(function (ex) {
          if (ex && ex.coach) coachBox.textContent = ex.coach;
        }).catch(function () {});
      }
    } catch (_e) {
      moveBox.textContent = 'Erro ao conectar no servidor.';
    }
    btnAnalyze.disabled = false;
    btnAnalyze.textContent = 'Analisar (Ao Vivo)';
  }

  // ---------- PGN Replay, Review, Import, Mistake Puzzles & Export ----------
  function goToPly(idx) {
    if (!gamePlies.length) return;
    currentPlyIdx = Math.max(0, Math.min(gamePlies.length - 1, idx));
    var p = gamePlies[currentPlyIdx];
    parseFenToState(p.fen);
    lastMove = (p.from && p.to) ? { from: p.from, to: p.to } : null;
    selected = null;
    renderBoard();

    if (typeof p.eval_bar === 'number') updateVerticalEval(p.eval_bar, p.eval);
    if (p.best_uci && p.best_uci.length >= 4) {
      drawArrowList([{ from: p.best_uci.slice(0, 2), to: p.best_uci.slice(2, 4), color: 'rgba(129,182,76,0.9)', width: 1.7 }]);
    } else {
      clearArrows();
    }

    if (p.classification && p.classification !== 'book' && p.ply > 0) {
      var names = { best:'Melhor ★', good:'Bom ✓', inaccuracy:'Imprecisão ?!', mistake:'Erro ?', blunder:'Capivara ??' };
      var msg = p.pt_san + ': ' + (names[p.classification] || p.classification) + ' (Eval ' + (p.eval || 'N/A') + ')';
      if (p.best_before_pt && p.classification !== 'best' && p.classification !== 'good') {
        msg += ' — Melhor era: ' + p.best_before_pt;
      }
      reviewNote.style.display = 'block';
      reviewNote.textContent = msg;
    } else {
      reviewNote.style.display = 'none';
    }

    document.querySelectorAll('.ml-cell').forEach(function (cell) {
      cell.classList.toggle('active', parseInt(cell.dataset.ply, 10) === currentPlyIdx);
    });
    renderEvalGraph();
    if (heatmapOn) refreshHeatmap();
  }

  function renderMoveList() {
    moveListEl.textContent = '';
    if (gamePlies.length <= 1) { moveListEl.style.display = 'none'; return; }
    moveListEl.style.display = 'grid';
    for (var i = 1; i < gamePlies.length; i += 2) {
      var w = gamePlies[i], b = gamePlies[i + 1];
      var num = document.createElement('div'); num.className = 'ml-num';
      num.textContent = (w.move_number || Math.ceil(i / 2)) + '.';
      moveListEl.appendChild(num);
      [w, b].forEach(function (item) {
        var cell = document.createElement('div');
        if (!item) { moveListEl.appendChild(cell); return; }
        cell.className = 'ml-cell' + (item.ply === currentPlyIdx ? ' active' : '');
        cell.dataset.ply = String(item.ply);
        var t = document.createElement('span'); t.textContent = item.pt_san;
        var s = document.createElement('span'); s.className = item.classification ? 'badge-' + item.classification : ''; s.textContent = item.symbol || '';
        cell.appendChild(t); cell.appendChild(s);
        cell.addEventListener('click', function () { goToPly(item.ply); });
        moveListEl.appendChild(cell);
      });
    }
  }

  function renderEvalGraph() {
    evalGraphEl.textContent = '';
    if (gamePlies.length < 2 || typeof gamePlies[0].eval_bar !== 'number') return;
    var ns = 'http://www.w3.org/2000/svg', n = gamePlies.length;
    var mid = document.createElementNS(ns, 'line');
    mid.setAttribute('x1', '0'); mid.setAttribute('y1', '50'); mid.setAttribute('x2', '400'); mid.setAttribute('y2', '50');
    mid.setAttribute('stroke', '#3f3f46'); mid.setAttribute('stroke-width', '1');
    evalGraphEl.appendChild(mid);

    var pts = ['0,100'], linePts = [];
    for (var i = 0; i < n; i++) {
      var x = (i / (n - 1)) * 400, y = 100 - (gamePlies[i].eval_bar || 50);
      pts.push(x.toFixed(1) + ',' + y.toFixed(1));
      linePts.push(x.toFixed(1) + ',' + y.toFixed(1));
    }
    pts.push('400,100');
    var poly = document.createElementNS(ns, 'polygon');
    poly.setAttribute('points', pts.join(' ')); poly.setAttribute('fill', 'rgba(250,250,250,0.16)');
    evalGraphEl.appendChild(poly);
    var pl = document.createElementNS(ns, 'polyline');
    pl.setAttribute('points', linePts.join(' ')); pl.setAttribute('fill', 'none'); pl.setAttribute('stroke', '#81b64c'); pl.setAttribute('stroke-width', '2');
    evalGraphEl.appendChild(pl);
    var cx = (currentPlyIdx / (n - 1)) * 400;
    var cur = document.createElementNS(ns, 'line');
    cur.setAttribute('x1', cx.toFixed(1)); cur.setAttribute('y1', '0'); cur.setAttribute('x2', cx.toFixed(1)); cur.setAttribute('y2', '100');
    cur.setAttribute('stroke', '#f59e0b'); cur.setAttribute('stroke-width', '1.8');
    evalGraphEl.appendChild(cur);
  }

  evalGraphEl.addEventListener('click', function (ev) {
    if (gamePlies.length < 2) return;
    var rect = evalGraphEl.getBoundingClientRect();
    var ratio = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
    goToPly(Math.round(ratio * (gamePlies.length - 1)));
  });

  // Fetch recent Chess.com / Lichess games
  document.getElementById('btnFetchGames').addEventListener('click', function () {
    var platform = document.getElementById('importPlatform').value;
    var user = document.getElementById('importUser').value.trim();
    if (!user) return;
    var btn = document.getElementById('btnFetchGames');
    btn.disabled = true; btn.textContent = '...';
    fetch('/import-games?platform=' + encodeURIComponent(platform) + '&username=' + encodeURIComponent(user) + '&limit=10')
      .then(function (r) { return r.json(); })
      .then(function (d) {
        importedGamesEl.textContent = '';
        if (d.status !== 'ok' || !d.games || !d.games.length) {
          importedGamesEl.style.display = 'block';
          importedGamesEl.textContent = d.message || 'Nenhuma partida encontrada para este usuário.';
          return;
        }
        importedGamesEl.style.display = 'flex';
        d.games.forEach(function (g) {
          var row = document.createElement('div'); row.className = 'game-item';
          var left = document.createElement('span');
          left.textContent = g.white + ' vs ' + g.black;
          var right = document.createElement('span');
          right.style.color = '#a1a1aa';
          right.textContent = g.time_class || g.result;
          row.appendChild(left); row.appendChild(right);
          row.addEventListener('click', function () {
            pgnInput.value = g.pgn;
            document.getElementById('btnReviewPgn').click();
          });
          importedGamesEl.appendChild(row);
        });
      })
      .catch(function () { importedGamesEl.style.display = 'block'; importedGamesEl.textContent = 'Falha ao consultar API pública.'; })
      .then(function () { btn.disabled = false; btn.textContent = 'Buscar'; });
  });

  document.getElementById('btnLoadPgn').addEventListener('click', function () {
    var pgn = pgnInput.value.trim();
    if (!pgn) return;
    fetch('/parse-pgn', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ pgn: pgn }) })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.status !== 'ok') { moveBox.textContent = d.message || 'PGN inválido.'; return; }
        gameHeaders = d.headers || {};
        gamePlies = [{ ply: 0, fen: d.initial_fen, pt_san: 'Início', from: '', to: '' }].concat(d.moves || []);
        pgnNavBar.style.display = 'flex';
        reviewStats.style.display = 'none';
        renderMoveList();
        goToPly(0);
      });
  });

  document.getElementById('btnReviewPgn').addEventListener('click', function () {
    var pgn = pgnInput.value.trim();
    if (!pgn) return;
    var btn = document.getElementById('btnReviewPgn');
    btn.disabled = true; btn.textContent = 'Revisando partida...';
    fetch('/review-game', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ pgn: pgn, time_per_move: 0.10 }) })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.status !== 'ok') { moveBox.textContent = d.message || 'Falha na revisão.'; return; }
        gameHeaders = d.headers || {};
        gamePlies = d.plies || [];
        pgnNavBar.style.display = 'flex';
        reviewStats.style.display = 'flex';
        document.getElementById('whiteLabel').textContent = gameHeaders.white || 'Brancas';
        document.getElementById('blackLabel').textContent = gameHeaders.black || 'Pretas';
        document.getElementById('whiteAcc').textContent = d.white_accuracy + '%';
        document.getElementById('blackAcc').textContent = d.black_accuracy + '%';
        var sw = d.summary.w, sb = d.summary.b;
        document.getElementById('whiteCounts').textContent = '★ ' + sw.best + ' · ?! ' + sw.inaccuracy + ' · ? ' + sw.mistake + ' · ?? ' + sw.blunder;
        document.getElementById('blackCounts').textContent = '★ ' + sb.best + ' · ?! ' + sb.inaccuracy + ' · ? ' + sb.mistake + ' · ?? ' + sb.blunder;
        renderMoveList();
        goToPly(0);
      })
      .then(function () { btn.disabled = false; btn.textContent = 'Revisar partida (Stockfish)'; });
  });

  // Interactive Mistake Puzzles
  function loadCurrentPuzzle() {
    if (puzzleIndex >= puzzleQueue.length) {
      puzzleMode = false;
      puzzleBoxEl.style.display = 'none';
      puzzleBanner.style.display = 'block';
      puzzleBanner.textContent = '🎉 Treino concluído! Acertos: ' + puzzleSolved + '/' + puzzleQueue.length + '.';
      return;
    }
    var pz = puzzleQueue[puzzleIndex];
    flipped = pz.color === 'b';
    parseFenToState(pz.fen_before);
    lastMove = null;
    clearArrows();
    renderBoard();
    puzzleTitleEl.textContent = 'Puzzle ' + (puzzleIndex + 1) + ' de ' + puzzleQueue.length + ' (' + (pz.color === 'w' ? 'Brancas' : 'Pretas') + ' jogam)';
    puzzlePromptEl.textContent = 'Na partida foi jogado ' + pz.pt_san + ' (' + pz.symbol + '). Encontre o melhor lance no tabuleiro!';
    puzzleBanner.style.display = 'none';
  }
  function nextPuzzle() { puzzleIndex++; loadCurrentPuzzle(); }

  document.getElementById('btnStartPuzzles').addEventListener('click', function () {
    puzzleQueue = [];
    for (var i = 1; i < gamePlies.length; i++) {
      var p = gamePlies[i];
      if ((p.classification === 'mistake' || p.classification === 'blunder') && p.best_before_uci) {
        puzzleQueue.push(Object.assign({}, p, { fen_before: gamePlies[i - 1].fen }));
      }
    }
    if (!puzzleQueue.length) {
      puzzleBanner.style.display = 'block';
      puzzleBanner.textContent = 'Nenhum Erro (?) ou Capivara (??) encontrado nesta partida!';
      return;
    }
    puzzleMode = true;
    puzzleIndex = 0;
    puzzleSolved = 0;
    botActive = false;
    puzzleBoxEl.style.display = 'flex';
    loadCurrentPuzzle();
  });
  document.getElementById('btnPuzzleHint').addEventListener('click', function () {
    var pz = puzzleQueue[puzzleIndex];
    if (!pz || !pz.best_before_uci) return;
    drawArrowList([{ from: pz.best_before_uci.slice(0, 2), to: pz.best_before_uci.slice(2, 4), color: 'rgba(245,158,11,0.9)', width: 1.7 }]);
  });
  document.getElementById('btnPuzzleSkip').addEventListener('click', nextPuzzle);
  document.getElementById('btnPuzzleExit').addEventListener('click', function () {
    puzzleMode = false; puzzleBoxEl.style.display = 'none'; puzzleBanner.style.display = 'none'; clearArrows();
  });

  // Export Annotated PGN
  document.getElementById('btnExportPgn').addEventListener('click', function () {
    if (gamePlies.length <= 1) return;
    fetch('/export-annotated-pgn', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ headers: gameHeaders, plies: gamePlies })
    }).then(function (r) { return r.text(); }).then(function (pgnText) {
      var blob = new Blob([pgnText], { type: 'application/x-chess-pgn' });
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'partida_revisada_chess_pro.pgn';
      a.click();
    });
  });

  // ---------- Play vs Stockfish Bot (ELO + Live Coach + Takeback) ----------
  botEloEl.addEventListener('input', function () { botEloValEl.textContent = botEloEl.value; });

  function requestBotMove(playerPrevFen, playerMoveUci) {
    botThinking = true;
    botStatusEl.textContent = 'Bot (' + botEloEl.value + ' ELO) pensando...';
    fetch('/bot-move', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        fen: stateToFen(),
        elo: parseInt(botEloEl.value, 10) || 1500,
        time_limit: 0.35,
        player_prev_fen: botLiveCoachEl.checked ? playerPrevFen : null,
        player_move_uci: botLiveCoachEl.checked ? playerMoveUci : null
      })
    }).then(function (r) { return r.json(); }).then(function (d) {
      botThinking = false;
      if (d.coach_alert) {
        window.ChessSounds.error();
        botCoachAlertEl.style.display = 'block';
        botCoachAlertEl.textContent = '⚠ Treinador: ' + d.coach_alert.message;
        botTakebackRowEl.style.display = 'flex';
      } else {
        botCoachAlertEl.style.display = 'none';
        botTakebackRowEl.style.display = 'none';
      }
      if (d.status === 'game_over') {
        botStatusEl.textContent = 'Fim de partida! Resultado: ' + (d.result || '');
        botActive = false;
        return;
      }
      if (d.status === 'ok' && d.fen_after) {
        parseFenToState(d.fen_after);
        lastMove = { from: d.from, to: d.to };
        if (d.is_check) window.ChessSounds.check();
        else if (d.is_capture) window.ChessSounds.capture();
        else window.ChessSounds.move();
        updateVerticalEval(d.eval_bar, d.eval);
        renderBoard();
        if (d.is_game_over) {
          botStatusEl.textContent = 'Bot jogou ' + d.pt_san + ' — Fim de jogo (' + d.result + ')!';
          botActive = false;
        } else {
          botStatusEl.textContent = 'Bot jogou ' + d.pt_san + '. Sua vez!';
        }
      }
    }).catch(function () { botThinking = false; botStatusEl.textContent = 'Erro ao chamar o Bot.'; });
  }

  document.getElementById('btnStartBot').addEventListener('click', function () {
    puzzleMode = false; puzzleBoxEl.style.display = 'none';
    botActive = true;
    botPlayerColor = botPlayerColorEl.value;
    flipped = botPlayerColor === 'b';
    historyStack = [];
    lastMove = null;
    botTakebackFen = null;
    botCoachAlertEl.style.display = 'none';
    botTakebackRowEl.style.display = 'none';
    parseFenToState(INITIAL_FEN);
    clearArrows();
    renderBoard();
    if (botPlayerColor === 'b') {
      requestBotMove(null, null);
    } else {
      botStatusEl.textContent = 'Partida iniciada contra Bot ' + botEloEl.value + ' ELO! Sua vez (Brancas).';
    }
  });

  document.getElementById('btnStopBot').addEventListener('click', function () {
    botActive = false; botThinking = false;
    botCoachAlertEl.style.display = 'none'; botTakebackRowEl.style.display = 'none';
    botStatusEl.textContent = 'Modo Bot encerrado.';
  });

  document.getElementById('btnTakeback').addEventListener('click', function () {
    if (!botTakebackFen) return;
    parseFenToState(botTakebackFen);
    lastMove = null;
    botCoachAlertEl.style.display = 'none';
    botTakebackRowEl.style.display = 'none';
    clearArrows();
    renderBoard();
    botStatusEl.textContent = 'Lance desfeito! Tente uma jogada melhor agora.';
  });

  // ---------- Position Editor Palette ----------
  var PALETTE = ['K', 'Q', 'R', 'B', 'N', 'P', '', 'k', 'q', 'r', 'b', 'n', 'p'];
  function setEditorBrush(val) {
    editorBrush = val;
    document.querySelectorAll('.pal-btn').forEach(function (b) {
      b.classList.toggle('active', b.dataset.brush === String(val) && val !== null);
    });
    renderBoard();
  }
  PALETTE.forEach(function (ch) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'pal-btn';
    btn.dataset.brush = ch;
    btn.textContent = ch ? UNICODE[ch] : '✕';
    btn.title = ch ? ('Colocar ' + ch) : 'Apagar peça';
    btn.addEventListener('click', function () { setEditorBrush(ch); });
    editorPaletteEl.appendChild(btn);
  });
  document.getElementById('btnEditorMoveMode').addEventListener('click', function () { setEditorBrush(null); });
  document.getElementById('btnEditorClear').addEventListener('click', function () {
    for (var r = 0; r < 8; r++) for (var f = 0; f < 8; f++) rows[r][f] = '';
    clearArrows(); renderBoard();
  });
  document.getElementById('btnEditorCopyFen').addEventListener('click', function () {
    if (navigator.clipboard) navigator.clipboard.writeText(stateToFen());
  });

  // ---------- Global Controls & Hover Previews ----------
  btnAnalyze.addEventListener('click', runStreamingAnalysis);
  btnGm.addEventListener('click', function () { deepMode = !deepMode; btnGm.classList.toggle('active', deepMode); });
  btnHeatmap.addEventListener('click', function () {
    heatmapOn = !heatmapOn;
    btnHeatmap.classList.toggle('active', heatmapOn);
    refreshHeatmap();
  });
  document.getElementById('btnFlip').addEventListener('click', function () {
    flipped = !flipped; renderBoard();
    if (lastAnalysis) drawCandidates(lastAnalysis, null);
  });
  btnTurn.addEventListener('click', function () { turn = turn === 'w' ? 'b' : 'w'; updateTurnBtn(); fenInput.value = stateToFen(); });
  document.getElementById('btnUndo').addEventListener('click', function () {
    if (!historyStack.length) return;
    parseFenToState(historyStack.pop()); lastMove = null; selected = null; clearArrows(); renderBoard();
  });
  document.getElementById('btnReset').addEventListener('click', function () {
    historyStack = []; gamePlies = []; botActive = false; puzzleMode = false;
    pgnNavBar.style.display = 'none'; reviewNote.style.display = 'none';
    puzzleBoxEl.style.display = 'none'; puzzleBanner.style.display = 'none';
    lastMove = null; selected = null; parseFenToState(INITIAL_FEN); clearArrows(); renderBoard();
  });
  document.getElementById('btnLoadFen').addEventListener('click', function () {
    if (parseFenToState(fenInput.value)) {
      historyStack = []; lastMove = null; selected = null; clearArrows(); renderBoard();
      if (heatmapOn) refreshHeatmap();
    }
  });
  document.getElementById('btnFirst').addEventListener('click', function () { goToPly(0); });
  document.getElementById('btnPrev').addEventListener('click', function () { goToPly(currentPlyIdx - 1); });
  document.getElementById('btnNext').addEventListener('click', function () { goToPly(currentPlyIdx + 1); });
  document.getElementById('btnLast').addEventListener('click', function () { goToPly(gamePlies.length - 1); });

  pvBox.addEventListener('mouseenter', function () {
    if (!lastAnalysis || !lastAnalysis.pv_uci) return;
    var items = lastAnalysis.pv_uci.slice(0, 4).map(function (u, i) {
      return { from: u.slice(0, 2), to: u.slice(2, 4), color: i % 2 === 0 ? 'rgba(129,182,76,0.92)' : 'rgba(249,115,22,0.88)', dashed: i % 2 === 1, width: 1.45, num: i + 1 };
    });
    drawArrowList(items);
  });
  pvBox.addEventListener('mouseleave', function () { if (lastAnalysis) drawCandidates(lastAnalysis, null); });
  threatBox.addEventListener('mouseenter', function () { if (lastAnalysis) drawCandidates(lastAnalysis, 'THREAT'); });
  threatBox.addEventListener('mouseleave', function () { if (lastAnalysis) drawCandidates(lastAnalysis, null); });

  window.addEventListener('keydown', function (e) {
    if (document.activeElement && (document.activeElement.tagName === 'INPUT' || document.activeElement.tagName === 'TEXTAREA')) return;
    if (e.key === 'ArrowLeft') goToPly(currentPlyIdx - 1);
    else if (e.key === 'ArrowRight') goToPly(currentPlyIdx + 1);
  });

  // Init (supports /estudo?fen=...)
  var params = new URLSearchParams(window.location.search);
  var queryFen = params.get('fen');
  if (queryFen && parseFenToState(queryFen)) {
    renderBoard();
    runStreamingAnalysis();
  } else {
    parseFenToState(INITIAL_FEN);
    renderBoard();
  }
})();
