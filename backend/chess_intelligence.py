"""
Chess Pro Assistant - Grandmaster Intelligence Module
Provides:
  - Opening recognition (ECO + PT-BR name + GM strategic plan) from FEN piece placement
  - Game phase classification (Abertura / Meio-jogo / Final)
  - Advanced tactical & positional motif detection (fork, pin, discovered attack,
    tactical sacrifice, open file, passed pawn, 7th rank, only move, etc.)
  - 7-piece Syzygy Endgame Tablebase lookup (Lichess public API with instant offline fallback)
"""
import json
import re
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import chess
import chess.engine

NOTATION_MAP = {
    "P": "Peão",
    "N": "Cavalo",
    "B": "Bispo",
    "R": "Torre",
    "Q": "Dama",
    "K": "Rei",
}

PT_BR_PIECE_LETTER = {
    "K": "R",
    "Q": "D",
    "R": "T",
    "B": "B",
    "N": "C",
    "P": "",
}

PIECE_VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 100,
}

CENTER_SQUARES = {chess.E4, chess.D4, chess.E5, chess.D5}


def translate_piece(symbol: str) -> str:
    """Convert English piece symbol to Portuguese piece name."""
    return NOTATION_MAP.get(symbol.upper(), symbol)


def san_to_pt_br(san_en: str) -> str:
    """Convert English SAN (e.g. Nf6+, exd8=Q#) to PT-BR SAN (Cf6+, exd8=D#)."""
    if not san_en:
        return san_en
    pt = san_en
    if pt[0] in PT_BR_PIECE_LETTER and not pt.startswith("O-O"):
        pt = PT_BR_PIECE_LETTER[pt[0]] + pt[1:]
    for en_letter, pt_letter in PT_BR_PIECE_LETTER.items():
        if en_letter != "P" and f"={en_letter}" in pt:
            pt = pt.replace(f"={en_letter}", f"={pt_letter}")
    return pt


# ---------------------------------------------------------------------------
# Curated ECO Opening Book (matched by piece-placement FEN for instant lookup)
# ---------------------------------------------------------------------------
OPENING_BOOK: Dict[str, Dict[str, str]] = {
    # Initial & Move 1
    "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR": {
        "eco": "B00",
        "name": "Abertura do Peão do Rei (1.e4)",
        "plan": "Controle imediato do centro e abertura de diagonais para Dama e Bispo.",
    },
    "rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR": {
        "eco": "A40",
        "name": "Abertura do Peão da Dama (1.d4)",
        "plan": "Estrutura central sólida com pressão estratégica e desenvolvimento harmonioso.",
    },
    "rnbqkbnr/pppppppp/8/8/2P5/8/PP1PPPPP/RNBQKBNR": {
        "eco": "A10",
        "name": "Abertura Inglesa (1.c4)",
        "plan": "Controle hipermoderno da casa d5 pelo flanco da dama.",
    },
    "rnbqkbnr/pppppppp/8/8/8/5N2/PPPPPPPP/RNBQKB1R": {
        "eco": "A04",
        "name": "Abertura Réti (1.Cf3)",
        "plan": "Desenvolvimento flexível controlando e5 e d4 antes de comprometer os peões.",
    },
    # 1.e4 responses
    "rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR": {
        "eco": "B20",
        "name": "Defesa Siciliana",
        "plan": "Luta assimétrica pelo centro (c5 controla d4) visando contra-ataque na ala da dama.",
    },
    "rnbqkbnr/pp1ppppp/8/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R": {
        "eco": "B27",
        "name": "Defesa Siciliana Aberta",
        "plan": "Preparar d4 para abrir o centro e ganhar iniciativa de desenvolvimento.",
    },
    "rnbqkbnr/pp2pppp/3p4/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R": {
        "eco": "B50",
        "name": "Siciliana (2...d6)",
        "plan": "Estrutura flexível preparando Cf6 e a6 (Najdorf) ou g6 (Dragão).",
    },
    "r1bqkbnr/pp1ppppp/2n5/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R": {
        "eco": "B30",
        "name": "Siciliana (2...Cc6)",
        "plan": "Pressionar d4 e lutar por casas centrais; opções incluem Sveshnikov, Clássica ou Rossolimo.",
    },
    "rnbqkbnr/pppp1ppp/4p3/8/4P3/8/PPPP1PPP/RNBQKBNR": {
        "eco": "C00",
        "name": "Defesa Francesa",
        "plan": "Preparar ...d5 para desafiar o centro branco; atenção ao bispo de c8.",
    },
    "rnbqkbnr/pp1ppppp/2p5/8/4P3/8/PPPP1PPP/RNBQKBNR": {
        "eco": "B10",
        "name": "Defesa Caro-Kann",
        "plan": "Preparar ...d5 mantendo estrutura sólida e o bispo de casas claras livre.",
    },
    "rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR": {
        "eco": "B01",
        "name": "Defesa Escandinava",
        "plan": "Desafio imediato ao peão de e4 com desenvolvimento rápido das peças leves.",
    },
    "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R": {
        "eco": "C40",
        "name": "Abertura do Cavalo do Rei",
        "plan": "Atacar e5 imediatamente e acelerar o roque pequeno.",
    },
    "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R": {
        "eco": "C50",
        "name": "Abertura Italiana",
        "plan": "Pressionar f7, preparar c3+d4 pelo centro e concluir o roque rapidamente.",
    },
    "r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R": {
        "eco": "C50",
        "name": "Italiana — Giuoco Piano",
        "plan": "Luta clássica pelo centro com c3/d4 (Brancas) ou ...d6/...Cf6 (Pretas).",
    },
    "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R": {
        "eco": "C55",
        "name": "Defesa dos Dois Cavalos",
        "plan": "Jogo tático vivo; Cg5 ataca f7, enquanto d3 leva a manobras posicionais.",
    },
    "r1bqkbnr/pppp1ppp/2n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R": {
        "eco": "C60",
        "name": "Ruy López (Abertura Espanhola)",
        "plan": "Pressão duradoura sobre o defensor de e5 visando domínio central e roque rápido.",
    },
    "r1bqkbnr/1ppp1ppp/p1n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R": {
        "eco": "C70",
        "name": "Ruy López — Defesa Morphy",
        "plan": "Manter a tensão com Ba4 e preparar O-O, Te1 e c3-d4.",
    },
    "r1bqkb1r/pppp1ppp/2n2n2/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R": {
        "eco": "C65",
        "name": "Ruy López — Defesa Berlim",
        "plan": "Linha ultra-sólida favorita de GMs; controle estratégico e finais técnicos.",
    },
    "r1bqkbnr/pppp1ppp/2n5/4p3/3PP3/5N2/PPP2PPP/RNBQKB1R": {
        "eco": "C44",
        "name": "Abertura Escocesa",
        "plan": "Abrir o centro cedo para ganhar espaço e atividade livre para as peças.",
    },
    "rnbqkb1r/pppp1ppp/5n2/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R": {
        "eco": "C42",
        "name": "Defesa Petroff (Russa)",
        "plan": "Contra-ataque simétrico sólido em e4; exige precisão tática.",
    },
    # 1.d4 responses
    "rnbqkbnr/ppp1pppp/8/3p4/2PP4/8/PP2PPPP/RNBQKBNR": {
        "eco": "D06",
        "name": "Gambito da Dama",
        "plan": "Desviar o peão de d5 para construir forte centro com e4 ou pressionar a coluna c.",
    },
    "rnbqkbnr/ppp2ppp/4p3/3p4/2PP4/8/PP2PPPP/RNBQKBNR": {
        "eco": "D30",
        "name": "Gambito da Dama Recusado",
        "plan": "Estrutura central clássica e sólida; desenvolver peças e disputar a ruptura c5/e5.",
    },
    "rnbqkbnr/pp2pppp/2p5/3p4/2PP4/8/PP2PPPP/RNBQKBNR": {
        "eco": "D10",
        "name": "Defesa Eslava",
        "plan": "Sustentar d5 com c6 sem bloquear o bispo de c8.",
    },
    "rnbqkbnr/ppp1pppp/8/3p4/3P1B2/8/PPP1PPPP/RN1QKBNR": {
        "eco": "D00",
        "name": "Sistema Londres",
        "plan": "Esquema sólido (Bf4, e3, Cf3, c3, Bd3) com plano claro de ataque ou controle de e5.",
    },
    "rnbqkb1r/pppppp1p/5np1/8/2PP4/2N5/PP2PPPP/R1BQKBNR": {
        "eco": "E60",
        "name": "Defesa Índia do Rei / Grünfeld",
        "plan": "Fianqueto em g7 mirando o centro branco; luta dinâmica por espaço vs contra-ataque.",
    },
    "rnbqk2r/pppp1ppp/4pn2/8/1bPP4/2N5/PP2PPPP/R1BQKBNR": {
        "eco": "E20",
        "name": "Defesa Nimzo-Índia",
        "plan": "Controlar e4 cravando o cavalo de c3 e lutar por desequilíbrios estruturais.",
    },
}


def detect_opening(board: chess.Board) -> Optional[Dict[str, str]]:
    """Return ECO code, PT-BR name, and GM strategic plan if the position matches known theory."""
    piece_fen = board.board_fen()
    return OPENING_BOOK.get(piece_fen)


def detect_game_phase(board: chess.Board) -> str:
    """Classify position into Abertura, Meio-jogo, or Final."""
    non_pawn_material = 0
    queens = 0
    for piece in board.piece_map().values():
        if piece.piece_type == chess.QUEEN:
            queens += 1
            non_pawn_material += 9
        elif piece.piece_type == chess.ROOK:
            non_pawn_material += 5
        elif piece.piece_type in (chess.BISHOP, chess.KNIGHT):
            non_pawn_material += 3

    if non_pawn_material <= 20 or (queens == 0 and non_pawn_material <= 26):
        return "Final"
    if board.fullmove_number <= 10 and non_pawn_material >= 52:
        return "Abertura"
    return "Meio-jogo"


# ---------------------------------------------------------------------------
# Advanced GM Tactical & Positional Motif Detection
# ---------------------------------------------------------------------------
def _is_passed_pawn(board: chess.Board, square: chess.Square, color: chess.Color) -> bool:
    """Return True if the pawn at `square` has no opposing pawns ahead on same/adjacent files."""
    file_idx = chess.square_file(square)
    rank_idx = chess.square_rank(square)
    enemy = not color
    enemy_pawns = board.pieces(chess.PAWN, enemy)
    for sq in enemy_pawns:
        ef = chess.square_file(sq)
        er = chess.square_rank(sq)
        if abs(ef - file_idx) <= 1:
            if color == chess.WHITE and er > rank_idx:
                return False
            if color == chess.BLACK and er < rank_idx:
                return False
    return True


def _detect_discovered_attack(
    board_before: chess.Board,
    board_after: chess.Board,
    move: chess.Move,
    mover_color: chess.Color,
) -> bool:
    """Check if moving a piece uncovered a sliding-piece attack on enemy King, Queen, or Rook."""
    enemy = not mover_color
    high_targets = (
        board_after.pieces(chess.KING, enemy)
        | board_after.pieces(chess.QUEEN, enemy)
        | board_after.pieces(chess.ROOK, enemy)
    )
    if not high_targets:
        return False

    sliders = (
        board_after.pieces(chess.BISHOP, mover_color)
        | board_after.pieces(chess.ROOK, mover_color)
        | board_after.pieces(chess.QUEEN, mover_color)
    )
    for slider_sq in sliders:
        if slider_sq == move.to_square:
            continue
        attacks_after = board_after.attacks(slider_sq) & high_targets
        if not attacks_after:
            continue
        attacks_before = board_before.attacks(slider_sq) & high_targets
        if attacks_after & ~attacks_before:
            return True
    return False


def detect_gm_motifs(
    board: chess.Board,
    move: chess.Move,
    score_obj: Optional[chess.engine.PovScore],
    second_best_gap_cp: Optional[int] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """
    Extract high-signal tactical and positional motifs in PT-BR.
    Returns (motifs_list, metadata_dict).
    """
    mover_color = board.turn
    enemy_color = not mover_color
    piece = board.piece_at(move.from_square)
    piece_type = piece.piece_type if piece else chess.PAWN
    piece_symbol = piece.symbol().upper() if piece else "P"
    piece_val = PIECE_VALUES.get(piece_type, 1)

    is_capture = board.is_capture(move)
    is_castling = board.is_castling(move)
    is_en_passant = board.is_en_passant(move)
    is_promotion = move.promotion is not None

    captured_piece = None
    captured_val = 0
    if is_capture:
        if is_en_passant:
            captured_val = PIECE_VALUES[chess.PAWN]
            captured_piece = "Peão"
        else:
            cap = board.piece_at(move.to_square)
            if cap:
                captured_val = PIECE_VALUES.get(cap.piece_type, 1)
                captured_piece = translate_piece(cap.symbol().upper())

    was_attacked = board.is_attacked_by(enemy_color, move.from_square)
    was_defended = board.is_attacked_by(mover_color, move.from_square)
    was_hanging = piece_val >= 3 and was_attacked and not was_defended

    pins_before = {
        sq for sq in chess.SQUARES
        if (p := board.piece_at(sq)) is not None
        and p.color == enemy_color
        and board.is_pinned(enemy_color, sq)
    }

    sim = board.copy(stack=False)
    sim.push(move)

    is_check = sim.is_check()
    is_checkmate = sim.is_checkmate()
    is_stalemate = sim.is_stalemate()
    dest_attacked = sim.is_attacked_by(enemy_color, move.to_square)

    # Relative score for mover
    mover_cp: Optional[int] = None
    mover_has_mate = False
    mover_mate_in: Optional[int] = None
    if score_obj is not None:
        rel_score = score_obj.pov(mover_color)
        if rel_score.is_mate():
            mover_mate_in = rel_score.mate()
            if mover_mate_in and mover_mate_in > 0:
                mover_has_mate = True
        else:
            mover_cp = rel_score.score()

    motifs: List[str] = []

    if is_checkmate:
        motifs.append("Xeque-mate")
    elif mover_has_mate and mover_mate_in:
        motifs.append(f"Mate em {mover_mate_in}")

    # Only move (critical GM highlight when #1 beats #2 by >= 1.5 pawns)
    if second_best_gap_cp is not None and second_best_gap_cp >= 150 and not is_checkmate:
        motifs.append("Lance único")

    if is_check and not is_checkmate:
        motifs.append("Xeque")

    if is_promotion:
        promo_name = translate_piece(chess.piece_symbol(move.promotion).upper())
        motifs.append(f"Promoção ({promo_name})")

    if is_castling:
        motifs.append("Roque (segurança do rei)")

    # Tactical sacrifice: puts higher-value piece on enemy-attacked square yet Stockfish says winning
    if (
        not is_checkmate
        and dest_attacked
        and piece_val >= 3
        and piece_val > captured_val + 1
        and (mover_has_mate or (mover_cp is not None and mover_cp >= 150))
    ):
        motifs.append("Sacrifício tático")
    elif is_capture and (captured_val > piece_val or not dest_attacked):
        motifs.append("Ganho de material")
    elif is_capture:
        motifs.append("Troca/Captura")

    # Fork / double attack
    if not is_checkmate:
        attacked_targets = 0
        for sq in sim.attacks(move.to_square):
            target = sim.piece_at(sq)
            if target is None or target.color != enemy_color:
                continue
            t_val = PIECE_VALUES.get(target.piece_type, 1)
            target_defended = sim.is_attacked_by(enemy_color, sq)
            if target.piece_type == chess.KING or t_val > piece_val or (t_val >= 3 and not target_defended):
                attacked_targets += 1
        if attacked_targets >= 2:
            motifs.append("Garfo (ataque duplo)")

    # Discovered attack
    if not is_checkmate and _detect_discovered_attack(board, sim, move, mover_color):
        motifs.append("Ataque descoberto")

    # New pin
    new_pins = [
        sq for sq in chess.SQUARES
        if (p := sim.piece_at(sq)) is not None
        and p.color == enemy_color
        and sq not in pins_before
        and sim.is_pinned(enemy_color, sq)
    ]
    if new_pins:
        motifs.append("Cravada")

    # Saved hanging piece
    if was_hanging and not dest_attacked:
        motifs.append("Salva peça ameaçada")

    # Positional GM motifs (when room in top badges)
    if len(motifs) < 4 and not is_castling:
        to_rank = chess.square_rank(move.to_square)
        to_file = chess.square_file(move.to_square)

        # Rook on 7th rank or open file
        if piece_type == chess.ROOK:
            if (mover_color == chess.WHITE and to_rank == 6) or (mover_color == chess.BLACK and to_rank == 1):
                motifs.append("Torre na 7ª fileira")
            else:
                friendly_pawns_on_file = any(
                    chess.square_file(sq) == to_file for sq in sim.pieces(chess.PAWN, mover_color)
                )
                enemy_pawns_on_file = any(
                    chess.square_file(sq) == to_file for sq in sim.pieces(chess.PAWN, enemy_color)
                )
                if not friendly_pawns_on_file and not enemy_pawns_on_file:
                    motifs.append("Coluna aberta")
                elif not friendly_pawns_on_file:
                    motifs.append("Coluna semiaberta")

        # Passed pawn push
        if piece_type == chess.PAWN and not is_promotion and _is_passed_pawn(sim, move.to_square, mover_color):
            motifs.append("Peão passado")

        # Opening development & center control
        from_rank = chess.square_rank(move.from_square)
        back_rank = 0 if mover_color == chess.WHITE else 7
        if board.fullmove_number <= 12 and piece_type in (chess.KNIGHT, chess.BISHOP) and from_rank == back_rank:
            motifs.append("Desenvolvimento")
        if move.to_square in CENTER_SQUARES and piece_type in (chess.PAWN, chess.KNIGHT, chess.BISHOP):
            motifs.append("Controle do centro")

    metadata = {
        "piece_symbol": piece_symbol,
        "piece_name": translate_piece(piece_symbol),
        "captured_piece": captured_piece,
        "is_capture": is_capture,
        "is_castling": is_castling,
        "is_promotion": is_promotion,
        "is_check": is_check,
        "is_checkmate": is_checkmate,
        "is_stalemate": is_stalemate,
    }
    return motifs[:4], metadata


# ---------------------------------------------------------------------------
# 7-Piece Syzygy Endgame Tablebase (Mathematical Perfection when <= 7 pieces)
# ---------------------------------------------------------------------------
def query_syzygy_tablebase(board: chess.Board, timeout: float = 1.5) -> Optional[Dict[str, Any]]:
    """
    Query Lichess 7-piece Syzygy Endgame Tablebase for mathematically exact endgame play.
    Returns None gracefully if >7 pieces, castling rights exist, offline, or request times out.
    """
    if len(board.piece_map()) > 7 or board.castling_rights != 0 or board.is_game_over():
        return None

    fen_q = urllib.parse.quote(board.fen(), safe="")
    url = f"https://tablebase.lichess.ovh/standard?fen={fen_q}"
    req = urllib.request.Request(url, headers={"User-Agent": "ChessProAssistant/2.1"})

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    moves = data.get("moves") or []
    if not moves:
        return None

    category = data.get("category", "")
    cat_pt = {
        "win": "Vitória teórica exata",
        "cursed-win": "Vitória teórica (regra 50 lances)",
        "draw": "Empate teórico exato",
        "blessed-loss": "Defesa teórica (empate 50 lances)",
        "loss": "Posição teoricamente perdida (melhor resistência)",
    }.get(category, "Tablebase Syzygy")

    top_moves = []
    for idx, m in enumerate(moves[:3]):
        uci = m.get("uci", "")
        try:
            mv = chess.Move.from_uci(uci)
        except ValueError:
            continue
        if mv not in board.legal_moves:
            continue
        san_en = board.san(mv)
        top_moves.append(
            {
                "rank": idx + 1,
                "uci": uci,
                "from": chess.square_name(mv.from_square),
                "to": chess.square_name(mv.to_square),
                "san": san_en,
                "pt_san": san_to_pt_br(san_en),
                "category": m.get("category", ""),
                "dtm": m.get("dtm"),
                "dtz": m.get("dtz"),
            }
        )

    if not top_moves:
        return None

    return {
        "source": "syzygy-7",
        "category": category,
        "summary": cat_pt,
        "dtm": data.get("dtm"),
        "dtz": data.get("dtz"),
        "moves": top_moves,
    }


# ---------------------------------------------------------------------------
# Lichess Masters Opening Explorer (2200+ FIDE games) with LRU cache
# ---------------------------------------------------------------------------
_MASTERS_CACHE: Dict[str, Optional[Dict[str, Any]]] = {}


def query_masters_opening(board: chess.Board, timeout: float = 0.75) -> Optional[Dict[str, Any]]:
    """
    Query Lichess Masters Database (2200+ FIDE) for exact ECO variant name & GM win stats.
    Only queried during opening positions (piece count >= 24). Instant fallback to local book.
    """
    local = detect_opening(board)
    piece_count = len(board.piece_map())
    if piece_count < 24:
        return local

    cache_key = board.board_fen() + (" w" if board.turn == chess.WHITE else " b")
    if cache_key in _MASTERS_CACHE:
        cached = _MASTERS_CACHE[cache_key]
        return cached or local

    fen_q = urllib.parse.quote(board.fen(), safe="")
    url = f"https://explorer.lichess.ovh/masters?fen={fen_q}&topGames=0&moves=3"
    req = urllib.request.Request(url, headers={"User-Agent": "ChessProAssistant/3.0"})

    result: Optional[Dict[str, Any]] = None
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                w = int(data.get("white", 0))
                d = int(data.get("draws", 0))
                b = int(data.get("black", 0))
                total = w + d + b
                op = data.get("opening") or {}
                eco = op.get("eco") or (local["eco"] if local else "")
                name = op.get("name") or (local["name"] if local else "")
                if total >= 5 and name:
                    w_pct = round((w / total) * 100)
                    d_pct = round((d / total) * 100)
                    b_pct = max(0, 100 - w_pct - d_pct)
                    result = {
                        "eco": eco,
                        "name": name,
                        "plan": (local["plan"] if local else f"Estatística Mestres FIDE ({total} partidas): Brancas {w_pct}% · Empate {d_pct}% · Pretas {b_pct}%."),
                        "masters_games": total,
                        "masters_stats": f"B {w_pct}% · E {d_pct}% · P {b_pct}% ({total} GM)",
                    }
    except Exception:
        result = None

    if len(_MASTERS_CACHE) > 200:
        _MASTERS_CACHE.clear()
    _MASTERS_CACHE[cache_key] = result
    return result or local


# ---------------------------------------------------------------------------
# Opponent Mistake / Blunder Detection (?? / ?)
# ---------------------------------------------------------------------------
def detect_opponent_mistake(
    prev_eval_cp_white: Optional[int],
    curr_eval_cp_white: Optional[int],
    turn: chess.Color,
) -> Optional[Dict[str, str]]:
    """
    Compare previous White-POV eval against current White-POV eval from the
    perspective of the side now to move. A sudden jump >= 110cp in our favor
    indicates the opponent just made a mistake (?) or blunder (??).
    """
    if prev_eval_cp_white is None or curr_eval_cp_white is None:
        return None

    sign = 1 if turn == chess.WHITE else -1
    prev_mine = prev_eval_cp_white * sign
    curr_mine = curr_eval_cp_white * sign
    gain = curr_mine - prev_mine

    if gain < 110:
        return None

    swing_str = f"+{min(gain, 9900) / 100.0:.1f}" if gain < 5000 else "Mate!"
    if gain >= 200:
        return {
            "severity": "blunder",
            "symbol": "??",
            "swing": swing_str,
            "message": f"Erro grave do adversário (?? · {swing_str}) — puna agora!",
        }
    return {
        "severity": "mistake",
        "symbol": "?",
        "swing": swing_str,
        "message": f"Erro do adversário (? · {swing_str}) — aproveite a vantagem!",
    }


# ---------------------------------------------------------------------------
# Adaptive Search Time Allocation
# ---------------------------------------------------------------------------
def compute_adaptive_time(board: chess.Board, base_time: float) -> float:
    """
    Smart time allocation:
      - Forced 1-move position: 0.08s (instant!)
      - Tactically critical position (in check or >=3 legal captures): +30% depth bonus
      - Standard position: base_time
    """
    legal_count = board.legal_moves.count()
    if legal_count <= 1:
        return 0.08
    capture_count = sum(1 for mv in board.legal_moves if board.is_capture(mv))
    if board.is_check() or capture_count >= 3:
        return round(min(base_time * 1.3, base_time + 0.9), 2)
    return base_time


# ---------------------------------------------------------------------------
# Tactical Map: Hanging Pieces & Contested / Control Heatmap
# ---------------------------------------------------------------------------
def compute_tactical_map(board: chess.Board) -> Dict[str, Any]:
    """
    Identify undefended attacked pieces (hanging pieces) and heavily contested squares.
    Fast (<1ms) pure python-chess calculation for visual tactical study overlays.
    """
    hanging_white: List[str] = []
    hanging_black: List[str] = []
    white_control: List[str] = []
    black_control: List[str] = []
    contested: List[str] = []

    for sq in chess.SQUARES:
        sq_name = chess.square_name(sq)
        w_att = len(board.attackers(chess.WHITE, sq))
        b_att = len(board.attackers(chess.BLACK, sq))

        piece = board.piece_at(sq)
        if piece is not None and piece.piece_type != chess.KING:
            if piece.color == chess.WHITE and b_att > 0 and w_att == 0:
                hanging_white.append(sq_name)
            elif piece.color == chess.BLACK and w_att > 0 and b_att == 0:
                hanging_black.append(sq_name)

        if w_att > 0 and b_att > 0:
            contested.append(sq_name)
        elif w_att >= 2 and b_att == 0:
            white_control.append(sq_name)
        elif b_att >= 2 and w_att == 0:
            black_control.append(sq_name)

    return {
        "hanging_white": hanging_white,
        "hanging_black": hanging_black,
        "contested": contested,
        "white_control": white_control,
        "black_control": black_control,
    }


# ---------------------------------------------------------------------------
# Repetition History & Move Stack Reconstruction
# ---------------------------------------------------------------------------
def _position_key(fen: str) -> str:
    parts = (fen or "").strip().split()
    return " ".join(parts[:4]) if len(parts) >= 4 else (fen or "").strip()


def attach_history_to_board(
    board: chess.Board,
    recent_fens: Optional[List[str]] = None,
    moves_uci: Optional[List[str]] = None,
) -> Tuple[chess.Board, Dict[str, Any]]:
    """
    If a valid UCI move list leads to `board`, rebuild a board with full move stack
    so Stockfish natively respects 3-fold repetition & 50-move rules.
    Also counts prior occurrences in `recent_fens` to flag repetition risk.
    """
    target_key = _position_key(board.fen())
    rep_count = 0
    if recent_fens:
        for f in recent_fens[-30:]:
            if _position_key(f) == target_key:
                rep_count += 1
        if rep_count == 0:
            rep_count = 1
    else:
        rep_count = 1

    rebuilt = board
    if moves_uci:
        try:
            sim = chess.Board()
            for u in moves_uci[:300]:
                mv = chess.Move.from_uci(u.strip())
                if mv not in sim.legal_moves:
                    sim = None
                    break
                sim.push(mv)
            if sim is not None and _position_key(sim.fen()) == target_key:
                rebuilt = sim
                if sim.is_repetition(3):
                    rep_count = max(rep_count, 3)
                elif sim.is_repetition(2):
                    rep_count = max(rep_count, 2)
        except Exception:
            rebuilt = board

    warning = ""
    if rep_count >= 3:
        warning = "Atenção: posição repetida 3× (empate por repetição disponível)."
    elif rep_count == 2:
        warning = "Posição já ocorreu 2× — cuidado com empate por 3ª repetição."

    return rebuilt, {
        "repetition_count": rep_count,
        "repetition_warning": warning,
        "has_full_history": rebuilt is not board,
    }


# ---------------------------------------------------------------------------
# Public Recent Games Importer (Chess.com & Lichess Official Public APIs)
# ---------------------------------------------------------------------------
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{2,40}$")


def fetch_public_games(platform: str, username: str, limit: int = 10, timeout: float = 6.0) -> List[Dict[str, Any]]:
    """
    Fetch up to `limit` recent completed games with PGN from Chess.com or Lichess public APIs.
    """
    user = (username or "").strip()
    if not _USERNAME_RE.match(user):
        raise ValueError("Nome de usuário inválido (use apenas letras, números, _ ou -).")

    plat = (platform or "").strip().lower()
    max_games = max(1, min(20, int(limit)))

    if plat in ("chesscom", "chess.com", "chess"):
        return _fetch_chesscom_games(user.lower(), max_games, timeout)
    if plat in ("lichess", "lichess.org"):
        return _fetch_lichess_games(user, max_games, timeout)
    raise ValueError("Plataforma inválida. Use 'chesscom' ou 'lichess'.")


def _fetch_chesscom_games(username: str, limit: int, timeout: float) -> List[Dict[str, Any]]:
    headers = {"User-Agent": "ChessProAssistant/4.0 (local-study-app)"}
    arch_url = f"https://api.chess.com/pub/player/{urllib.parse.quote(username)}/games/archives"
    req = urllib.request.Request(arch_url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        archives = json.loads(resp.read().decode("utf-8")).get("archives") or []

    if not archives:
        return []

    collected: List[Dict[str, Any]] = []
    for month_url in reversed(archives[-2:]):
        req_m = urllib.request.Request(month_url, headers=headers)
        with urllib.request.urlopen(req_m, timeout=timeout) as resp_m:
            games = json.loads(resp_m.read().decode("utf-8")).get("games") or []
        for g in reversed(games):
            pgn = g.get("pgn")
            if not pgn:
                continue
            w = g.get("white") or {}
            b = g.get("black") or {}
            collected.append(
                {
                    "id": g.get("uuid") or g.get("url") or str(len(collected)),
                    "platform": "chesscom",
                    "white": f"{w.get('username', '?')} ({w.get('rating', '?')})",
                    "black": f"{b.get('username', '?')} ({b.get('rating', '?')})",
                    "result": f"{w.get('result', '')} / {b.get('result', '')}",
                    "time_class": g.get("time_class", ""),
                    "url": g.get("url", ""),
                    "pgn": pgn,
                }
            )
            if len(collected) >= limit:
                return collected
    return collected


def _fetch_lichess_games(username: str, limit: int, timeout: float) -> List[Dict[str, Any]]:
    url = (
        f"https://lichess.org/api/games/user/{urllib.parse.quote(username)}"
        f"?max={limit}&pgnInJson=true&opening=true&clocks=false&evals=false"
    )
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/x-ndjson",
            "User-Agent": "ChessProAssistant/4.0",
        },
    )
    collected: List[Dict[str, Any]] = []
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if not line:
                continue
            try:
                g = json.loads(line)
            except Exception:
                continue
            pgn = g.get("pgn")
            if not pgn:
                continue
            players = g.get("players") or {}
            pw = players.get("white") or {}
            pb = players.get("black") or {}
            w_name = (pw.get("user") or {}).get("name") or "Brancas"
            b_name = (pb.get("user") or {}).get("name") or "Pretas"
            winner = g.get("winner")
            res_str = "1-0" if winner == "white" else ("0-1" if winner == "black" else "½-½")
            op_name = (g.get("opening") or {}).get("name") or ""
            collected.append(
                {
                    "id": g.get("id", str(len(collected))),
                    "platform": "lichess",
                    "white": f"{w_name} ({pw.get('rating', '?')})",
                    "black": f"{b_name} ({pb.get('rating', '?')})",
                    "result": res_str,
                    "time_class": g.get("speed", ""),
                    "opening": op_name,
                    "url": f"https://lichess.org/{g.get('id', '')}",
                    "pgn": pgn,
                }
            )
            if len(collected) >= limit:
                break
    return collected


