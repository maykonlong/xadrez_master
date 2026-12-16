"""
Chess Pro Assistant - FastAPI Backend Server
MultiPV analysis, WDL probabilities, tactical/strategic motifs, threat detection,
principal variation (PV) in PT-BR, optional AI coach explanation, and optional remote auth.
"""
import os
import hmac
import math
import asyncio
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple
from collections import OrderedDict

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from pydantic import BaseModel, Field

import chess
import chess.engine

# ---------------------------------------------------------------------------
# Paths: backend/ is this file's folder; project root is its parent.
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent
ENV_PATH = BASE_DIR / ".env"
CONFIG_HTML_PATH = PROJECT_DIR / "config.html"
DEFAULT_STOCKFISH_PATH = str(PROJECT_DIR / "stockfish" / "stockfish" / "stockfish-windows-x86-64.exe")

# Load environment variables from backend/.env (explicit path: works from any cwd)
try:
    from dotenv import load_dotenv
    load_dotenv(ENV_PATH, override=True)
except Exception:
    pass


def normalize_ai_base_url(url: str) -> str:
    """Fix common provider URL typos (e.g. api.openrouter.com -> openrouter.ai/api/v1)."""
    clean = (url or "").strip().rstrip("/")
    if not clean:
        return "https://openrouter.ai/api/v1"
    if "api.openrouter.com" in clean.lower():
        return "https://openrouter.ai/api/v1"
    return clean


def find_stockfish(wanted: str = "") -> str:
    """
    Locate the Stockfish binary without the user having to type any path.
    Order: explicit .env value -> project-bundled build -> common installs -> PATH.
    Returns the first path that exists, or '' if nothing was found.
    """
    candidates = []
    if wanted:
        candidates.append(wanted)
    candidates.append(DEFAULT_STOCKFISH_PATH)
    candidates.append(str(PROJECT_DIR / "stockfish" / "stockfish.exe"))
    candidates.append(str(PROJECT_DIR / "stockfish.exe"))
    candidates.append("C:/stockfish/stockfish.exe")
    candidates.append("/usr/games/stockfish")
    candidates.append("/usr/bin/stockfish")
    candidates.append("/opt/homebrew/bin/stockfish")
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    on_path = shutil.which("stockfish") or shutil.which("stockfish.exe")
    return on_path or ""


# ---------------------------------------------------------------------------
# Configuration from environment (mutable at runtime via POST /config)
# ---------------------------------------------------------------------------
STOCKFISH_PATH: str = find_stockfish(os.getenv("STOCKFISH_PATH", ""))
try:
    STOCKFISH_TIME_LIMIT: float = float(os.getenv("STOCKFISH_TIME_LIMIT", "1.5"))
except ValueError:
    STOCKFISH_TIME_LIMIT = 1.5
try:
    STOCKFISH_SKILL_LEVEL: int = int(os.getenv("STOCKFISH_SKILL_LEVEL", "20"))
except ValueError:
    STOCKFISH_SKILL_LEVEL = 20
AI_BASE_URL: str = normalize_ai_base_url(os.getenv("AI_BASE_URL", "https://openrouter.ai/api/v1"))
AI_API_KEY: str = os.getenv("AI_API_KEY", "").strip()
AI_MODEL: str = os.getenv("AI_MODEL", "openrouter/free").strip() or "openrouter/free"
API_ACCESS_TOKEN: str = os.getenv("API_ACCESS_TOKEN", "").strip()
HOST: str = os.getenv("HOST", "127.0.0.1")
PORT: int = int(os.getenv("PORT", "8000"))

KEEP_SENTINEL = "__KEEP__"

# ---------------------------------------------------------------------------
# Global engine holder & lock
# ---------------------------------------------------------------------------
engine: Optional[chess.engine.SimpleEngine] = None
_engine_lock = asyncio.Lock()


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------
class BestMoveRequest(BaseModel):
    fen: str = Field(..., description="FEN string describing the position")
    site: str = Field("study", description="Site identifier, e.g., 'www.chess.com', 'lichess.org', or 'study'")
    multipv: int = Field(3, ge=1, le=5, description="Number of top candidate moves to compute (1-5)")
    include_threat: bool = Field(True, description="Whether to compute the opponent's main threat")


class ConfigSaveRequest(BaseModel):
    ai_api_key: str = Field("", description="API key for the AI provider (optional)")
    ai_base_url: str = Field("", description="OpenAI-compatible base URL")
    ai_model: str = Field("", description="Model name")
    stockfish_path: str = Field("", description="Stockfish path (optional, auto-detected when empty)")
    stockfish_time_limit: float = Field(1.5, description="Seconds per analysis")
    stockfish_skill_level: int = Field(20, description="0-20, 20 is strongest")
    api_access_token: str = Field("", description="Optional token to protect remote access (X-API-Key)")


# ---------------------------------------------------------------------------
# Helper: parse FEN gracefully (handle incomplete FENs)
# ---------------------------------------------------------------------------
def parse_fen_gracefully(fen: str) -> Optional[chess.Board]:
    """
    Try to parse FEN; if incomplete, fill missing fields with defaults.
    Returns chess.Board on success, None on failure.
    """
    try:
        return chess.Board(fen)
    except ValueError:
        parts = fen.strip().split()
        if len(parts) >= 2:
            defaults = ["-", "-", "0", "1"]
            while len(parts) < 6:
                parts.append(defaults[len(parts) - 2])
            try:
                completed_fen = " ".join(parts[:6])
                return chess.Board(completed_fen)
            except ValueError:
                pass
        return None


# ---------------------------------------------------------------------------
# Engine lifecycle
# ---------------------------------------------------------------------------
def start_engine() -> None:
    """(Re)start the Stockfish engine using the currently resolved path."""
    global engine
    if engine is not None:
        try:
            engine.quit()
        except Exception:
            pass
        engine = None
    if not STOCKFISH_PATH or not Path(STOCKFISH_PATH).is_file():
        print("[WARNING] Stockfish nao encontrado. Abra a pagina de configuracao (config.html) ou rode o iniciar.bat.")
        return
    try:
        print(f"[Backend] Starting Stockfish at {STOCKFISH_PATH}...")
        engine = chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH)
        opts: Dict[str, Any] = {"Threads": 2, "Hash": 128}
        if 0 <= STOCKFISH_SKILL_LEVEL <= 20 and "Skill Level" in engine.options:
            opts["Skill Level"] = STOCKFISH_SKILL_LEVEL
        if "UCI_ShowWDL" in engine.options:
            opts["UCI_ShowWDL"] = True
        engine.configure(opts)
        print("[Backend] Stockfish engine initialized successfully.")
    except Exception as exc:
        print(f"[ERROR] Failed to initialize Stockfish: {exc}")
        engine = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global engine
    ai_status = f"configurada ({AI_MODEL} @ {AI_BASE_URL})" if (AI_API_KEY and AI_API_KEY != "sua_chave_api_aqui") else "modo local (sem chave)"
    print(f"[Backend] Configuracao carregada de backend/.env | IA: {ai_status}")
    start_engine()
    try:
        yield
    finally:
        if engine is not None:
            try:
                engine.quit()
                print("[Backend] Stockfish engine stopped.")
            except Exception:
                pass
            finally:
                engine = None


# ---------------------------------------------------------------------------
# In-memory LRU cache for recently computed analyses
# ---------------------------------------------------------------------------
class LRUCache:
    def __init__(self, max_size: int = 80):
        self.cache: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self.max_size = max_size

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        return None

    def set(self, key: str, value: Dict[str, Any]) -> None:
        if key in self.cache:
            self.cache.move_to_end(key)
        self.cache[key] = value
        if len(self.cache) > self.max_size:
            self.cache.popitem(last=False)


_move_cache = LRUCache(max_size=80)


# ---------------------------------------------------------------------------
# Piece translation & Portuguese notation helpers
# ---------------------------------------------------------------------------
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
    """Convert piece symbol to Portuguese name."""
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


def format_pv_pt(board: chess.Board, pv_moves: List[chess.Move], max_plies: int = 5) -> List[str]:
    """Convert the principal variation moves into PT-BR SAN list."""
    sim = board.copy(stack=False)
    out: List[str] = []
    for mv in pv_moves[:max_plies]:
        if mv not in sim.legal_moves:
            break
        out.append(san_to_pt_br(sim.san(mv)))
        sim.push(mv)
    return out


# ---------------------------------------------------------------------------
# Score, eval bar & WDL helpers
# ---------------------------------------------------------------------------
def score_to_eval_data(score_obj: Optional[chess.engine.PovScore]) -> Tuple[str, Optional[int], float]:
    """
    Convert a PovScore to:
      - eval_str (White perspective, e.g. '+1.4', '-0.3', 'M3', '-M2')
      - eval_cp_white (integer centipawns from White perspective, +/-10000 for mate)
      - white_bar_pct (2.0..98.0 for visual eval bar)
    """
    if score_obj is None:
        return "N/A", None, 50.0
    white_score = score_obj.white()
    if white_score.is_mate():
        mate_in = white_score.mate()
        if mate_in is not None:
            if mate_in > 0:
                return f"M{mate_in}", 10000 - mate_in, 98.0
            return f"-M{abs(mate_in)}", -10000 - mate_in, 2.0
    cp = white_score.score()
    if cp is None:
        return "N/A", None, 50.0
    eval_str = f"{cp / 100.0:+.1f}"
    # Smooth Lichess-style logistic curve for visual evaluation bar
    clamped_cp = max(-2000, min(2000, cp))
    win_chance = 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * clamped_cp)) - 1.0)
    white_bar_pct = round(max(3.0, min(97.0, win_chance)), 1)
    return eval_str, cp, white_bar_pct


def format_eval_diff(best_cp_rel: Optional[int], cand_cp_rel: Optional[int]) -> str:
    """Format centipawn loss of a candidate move compared to #1 (from side-to-move perspective)."""
    if best_cp_rel is None or cand_cp_rel is None:
        return ""
    diff = cand_cp_rel - best_cp_rel
    if abs(diff) <= 5:
        return "Igual"
    if abs(diff) >= 5000:
        return "Perde mate" if best_cp_rel >= 5000 else "Leva mate"
    return f"{diff / 100.0:+.1f}"


def wdl_to_dict(wdl_obj: Any, turn: chess.Color) -> Optional[Dict[str, float]]:
    """Convert Stockfish PovWdl into percentages from the side-to-move's perspective."""
    if wdl_obj is None:
        return None
    try:
        rel = wdl_obj.pov(turn)
        total = rel.wins + rel.draws + rel.losses
        if total <= 0:
            return None
        win_pct = round((rel.wins / total) * 100.0, 1)
        draw_pct = round((rel.draws / total) * 100.0, 1)
        loss_pct = round(max(0.0, 100.0 - win_pct - draw_pct), 1)
        return {"win": win_pct, "draw": draw_pct, "loss": loss_pct}
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Tactical & Strategic Motif Detection (pure python-chess)
# ---------------------------------------------------------------------------
def detect_move_motifs(
    board: chess.Board,
    move: chess.Move,
    score_obj: Optional[chess.engine.PovScore],
) -> Tuple[List[str], Dict[str, Any]]:
    """
    Inspect the move on the board and extract tactical/strategic motifs in PT-BR.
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

    # Was the moved piece threatened before the move?
    was_attacked = board.is_attacked_by(enemy_color, move.from_square)
    was_defended = board.is_attacked_by(mover_color, move.from_square)
    was_hanging = piece_val >= 3 and was_attacked and not was_defended

    # Track enemy pieces already pinned before the move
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

    motifs: List[str] = []

    if is_checkmate:
        motifs.append("Xeque-mate")
    elif score_obj is not None:
        rel_score = score_obj.pov(mover_color)
        if rel_score.is_mate() and (rel_score.mate() or 0) > 0:
            motifs.append(f"Mate em {rel_score.mate()}")

    if is_check and not is_checkmate:
        motifs.append("Xeque")

    if is_promotion:
        promo_name = translate_piece(chess.piece_symbol(move.promotion).upper())
        motifs.append(f"Promoção ({promo_name})")

    if is_castling:
        motifs.append("Roque (segurança do rei)")

    # Material gain check
    if is_capture and (captured_val > piece_val or not dest_attacked):
        motifs.append("Ganho de material")
    elif is_capture:
        motifs.append("Troca/Captura")

    # Fork / double attack detection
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

    # New pin detection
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

    # Strategic motifs (only add if we don't already have too many tactical tags)
    if len(motifs) < 3 and not is_castling:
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
# Opponent threat detection (null-move analysis)
# ---------------------------------------------------------------------------
def _compute_opponent_threat_sync(
    eng: chess.engine.SimpleEngine,
    board: chess.Board,
    base_cp_rel: Optional[int],
    threat_time: float,
) -> Optional[Dict[str, str]]:
    """
    Check what the opponent would play if the side-to-move passed.
    Returns a threat dict only when the threat is tactically meaningful.
    """
    if board.is_check() or board.is_game_over():
        return None
    null_board = board.copy(stack=False)
    try:
        null_board.push(chess.Move.null())
        null_board = chess.Board(null_board.fen())
    except Exception:
        return None
    if not null_board.is_valid() or null_board.is_game_over():
        return None

    try:
        info = eng.analyse(null_board, chess.engine.Limit(time=threat_time))
    except Exception:
        return None

    pv = info.get("pv")
    if not pv:
        return None
    threat_move = pv[0]
    if threat_move not in null_board.legal_moves:
        return None

    score_obj = info.get("score")
    threat_is_mate = False
    swing_cp = 0
    if score_obj is not None:
        opp_score = score_obj.pov(null_board.turn)
        if opp_score.is_mate() and (opp_score.mate() or 0) > 0:
            threat_is_mate = True
        else:
            opp_cp = opp_score.score()
            if opp_cp is not None and base_cp_rel is not None:
                # base_cp_rel is from our POV; -opp_cp is our POV if we pass
                swing_cp = base_cp_rel - (-opp_cp)

    is_big_capture = False
    if null_board.is_capture(threat_move):
        cap = null_board.piece_at(threat_move.to_square)
        if cap and PIECE_VALUES.get(cap.piece_type, 1) >= 3:
            is_big_capture = True

    # Only report genuine threats (mate, significant eval drop >= 1.2 pawns, or piece capture)
    if not (threat_is_mate or swing_cp >= 120 or is_big_capture):
        return None

    san_en = null_board.san(threat_move)
    pt_san = san_to_pt_br(san_en)
    from_sq = chess.square_name(threat_move.from_square)
    to_sq = chess.square_name(threat_move.to_square)
    piece = null_board.piece_at(threat_move.from_square)
    piece_name = translate_piece(piece.symbol().upper()) if piece else "Peça"

    if threat_is_mate:
        reason = "ameaça de mate"
    elif null_board.is_capture(threat_move):
        reason = f"{piece_name} captura em {to_sq}"
    else:
        reason = f"{piece_name} de {from_sq} para {to_sq}"

    return {
        "uci": threat_move.uci(),
        "from": from_sq,
        "to": to_sq,
        "pt_san": pt_san,
        "description": f"Ameaça do adversário: **{pt_san}** ({reason})",
    }


# ---------------------------------------------------------------------------
# Local formatting & Coach explanation (pure Python fallback)
# ---------------------------------------------------------------------------
def format_move_locally(
    pt_san: str,
    from_sq: str,
    to_sq: str,
    meta: Dict[str, Any],
) -> str:
    """Format the primary move line in PT-BR."""
    if meta.get("is_castling"):
        side = "roque pequeno" if to_sq in ("g1", "g8") else "roque grande"
        suffix = ", xeque-mate" if meta["is_checkmate"] else (", xeque" if meta["is_check"] else "")
        return f"**{pt_san}** ({side}{suffix})"

    piece_name = meta["piece_name"]
    if meta["is_capture"]:
        cap_txt = meta.get("captured_piece") or "peça"
        desc = f"{piece_name} de {from_sq} captura {cap_txt.lower()} em {to_sq}"
    else:
        desc = f"{piece_name} de {from_sq} para {to_sq}"

    if meta["is_checkmate"]:
        desc += ", xeque-mate"
    elif meta["is_check"]:
        desc += ", xeque"

    return f"**{pt_san}** ({desc})"


def build_local_coach_explanation(
    pt_san: str,
    motifs: List[str],
    pv_pt: List[str],
    threat: Optional[Dict[str, str]],
    eval_str: str,
) -> str:
    """Generate a concise local tactical/strategic explanation in PT-BR without requiring AI."""
    parts: List[str] = []
    if motifs:
        parts.append(f"Ideia principal: {', '.join(motifs)}.")
    else:
        parts.append(f"{pt_san} mantém a posição sólida (avaliação {eval_str}).")

    if len(pv_pt) >= 2:
        parts.append(f"Continuação esperada: {' → '.join(pv_pt[:4])}.")

    if threat:
        parts.append(f"Atenção: defende ou contra-ataca a ameaça {threat['pt_san']}.")

    return " ".join(parts)


# ---------------------------------------------------------------------------
# AI API client for OpenAI-compatible endpoints (Coach explanation)
# ---------------------------------------------------------------------------
async def call_ai_coach(prompt: str) -> Optional[str]:
    """
    Call the OpenAI-compatible API to produce a concise Grandmaster/Coach explanation.
    Returns the explanation text on success, None on failure.
    """
    if not AI_API_KEY or AI_API_KEY == "sua_chave_api_aqui":
        return None

    try:
        from openai import OpenAI
    except ImportError:
        return None

    try:
        client = OpenAI(base_url=AI_BASE_URL, api_key=AI_API_KEY, timeout=8.0)
    except Exception:
        return None

    payload = {
        "model": AI_MODEL,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Você é um treinador de xadrez (GM/MI) que explica lances em português (PT-BR) "
                    "de forma objetiva, didática e técnica em no máximo 2 frases curtas."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 130,
    }

    try:
        response = await asyncio.to_thread(client.chat.completions.create, **payload)
        content = (response.choices[0].message.content or "").strip()
        return content or None
    except Exception:
        return None


def build_ai_coach_prompt(
    pt_san: str,
    from_sq: str,
    to_sq: str,
    eval_str: str,
    motifs: List[str],
    pv_pt: List[str],
    candidates_summary: str,
    threat: Optional[Dict[str, str]],
) -> str:
    """Build a structured coaching prompt grounded in Stockfish MultiPV + motifs."""
    threat_line = threat["pt_san"] if threat else "nenhuma ameaça imediata crítica"
    motifs_line = ", ".join(motifs) if motifs else "melhora posicional"
    pv_line = " -> ".join(pv_pt) if pv_pt else pt_san
    return (
        f"Explique em PT-BR (máximo 2 frases diretas, sem título nem bullet points) "
        f"por que {pt_san} ({from_sq}->{to_sq}) é o melhor lance nesta posição.\n"
        f"- Avaliação: {eval_str}\n"
        f"- Motivos detectados: {motifs_line}\n"
        f"- Linha principal esperada: {pv_line}\n"
        f"- Candidatos (MultiPV): {candidates_summary}\n"
        f"- Ameaça do adversário se não reagir: {threat_line}\n"
        f"Use notação em português (R=Rei, D=Dama, T=Torre, B=Bispo, C=Cavalo)."
    )


# ---------------------------------------------------------------------------
# Auth helper for optional remote access protection
# ---------------------------------------------------------------------------
def _extract_token(request: Request) -> str:
    api_key = request.headers.get("x-api-key", "").strip()
    if api_key:
        return api_key
    auth = request.headers.get("authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _is_loopback_direct(request: Request) -> bool:
    """True only when request comes directly from localhost without reverse-proxy forwarding."""
    if request.headers.get("x-forwarded-for") or request.headers.get("cf-connecting-ip"):
        return False
    client_host = request.client.host if request.client else ""
    return client_host in ("127.0.0.1", "::1", "localhost")


def _check_auth(request: Request, allow_direct_loopback: bool = False) -> bool:
    if not API_ACCESS_TOKEN:
        return True
    if allow_direct_loopback and _is_loopback_direct(request):
        return True
    provided = _extract_token(request)
    if not provided:
        return False
    return hmac.compare_digest(provided, API_ACCESS_TOKEN)


# ---------------------------------------------------------------------------
# FastAPI app & Middleware
# ---------------------------------------------------------------------------
app = FastAPI(title="Chess Pro Assistant", version="2.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_private_network_access_header(request: Request, call_next):
    """Allow Chrome Private Network Access preflight from HTTPS sites to 127.0.0.1."""
    response = await call_next(request)
    if request.headers.get("access-control-request-private-network") == "true":
        response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/health")
async def health():
    """Return server health status and whether remote access auth is enabled."""
    return JSONResponse(
        content={
            "status": "ok",
            "version": "2.0.0",
            "engine": "stockfish",
            "engine_ready": engine is not None,
            "auth_required": bool(API_ACCESS_TOKEN),
        }
    )


@app.get("/")
async def config_page():
    """Serve the configuration page (config.html at project root)."""
    if CONFIG_HTML_PATH.is_file():
        return FileResponse(CONFIG_HTML_PATH, media_type="text/html")
    return JSONResponse(content={"status": "ok", "engine": "stockfish", "engine_ready": engine is not None})


def _write_env_file() -> None:
    """Persist the current runtime configuration to backend/.env."""
    lines = [
        "# Chess Pro Assistant - gerado automaticamente pela pagina de configuracao",
        f"STOCKFISH_PATH={STOCKFISH_PATH}",
        f"STOCKFISH_TIME_LIMIT={STOCKFISH_TIME_LIMIT}",
        f"STOCKFISH_SKILL_LEVEL={STOCKFISH_SKILL_LEVEL}",
        f"AI_BASE_URL={AI_BASE_URL}",
        f"AI_API_KEY={AI_API_KEY}",
        f"AI_MODEL={AI_MODEL}",
        f"API_ACCESS_TOKEN={API_ACCESS_TOKEN}",
        f"HOST={HOST}",
        f"PORT={PORT}",
        "",
    ]
    ENV_PATH.write_text("\n".join(lines), encoding="utf-8")


@app.get("/config")
async def get_config(request: Request):
    """Return the current configuration (secrets masked) for the config page."""
    if not _check_auth(request, allow_direct_loopback=True):
        return JSONResponse(status_code=401, content={"status": "error", "message": "Token de acesso inválido."})

    masked_ai = ("••••••••" + AI_API_KEY[-4:]) if AI_API_KEY and AI_API_KEY != "sua_chave_api_aqui" else ""
    masked_token = ("••••••••" + API_ACCESS_TOKEN[-4:]) if API_ACCESS_TOKEN else ""
    return JSONResponse(
        content={
            "stockfish_path": STOCKFISH_PATH,
            "stockfish_time_limit": STOCKFISH_TIME_LIMIT,
            "stockfish_skill_level": STOCKFISH_SKILL_LEVEL,
            "ai_base_url": AI_BASE_URL,
            "ai_api_key_masked": masked_ai,
            "ai_model": AI_MODEL,
            "api_access_token_masked": masked_token,
            "auth_required": bool(API_ACCESS_TOKEN),
            "engine_ready": engine is not None,
        }
    )


@app.post("/config")
async def save_config(body: ConfigSaveRequest, request: Request):
    """Save configuration into backend/.env and apply it immediately (no restart needed)."""
    if not _check_auth(request, allow_direct_loopback=True):
        return JSONResponse(status_code=401, content={"status": "error", "message": "Token de acesso inválido."})

    global STOCKFISH_PATH, STOCKFISH_TIME_LIMIT, STOCKFISH_SKILL_LEVEL
    global AI_BASE_URL, AI_API_KEY, AI_MODEL, API_ACCESS_TOKEN

    STOCKFISH_PATH = find_stockfish((body.stockfish_path or "").strip())
    STOCKFISH_TIME_LIMIT = body.stockfish_time_limit if body.stockfish_time_limit and body.stockfish_time_limit > 0 else 1.5
    try:
        STOCKFISH_SKILL_LEVEL = max(0, min(20, int(body.stockfish_skill_level)))
    except (TypeError, ValueError):
        STOCKFISH_SKILL_LEVEL = 20
    AI_BASE_URL = normalize_ai_base_url(body.ai_base_url)
    if body.ai_api_key != KEEP_SENTINEL:
        AI_API_KEY = (body.ai_api_key or "").strip()
    AI_MODEL = (body.ai_model or "").strip() or "openrouter/free"
    if body.api_access_token != KEEP_SENTINEL:
        API_ACCESS_TOKEN = (body.api_access_token or "").strip()

    _write_env_file()
    _move_cache.cache.clear()
    async with _engine_lock:
        await asyncio.to_thread(start_engine)

    masked_ai = ("••••••••" + AI_API_KEY[-4:]) if AI_API_KEY and AI_API_KEY != "sua_chave_api_aqui" else ""
    masked_token = ("••••••••" + API_ACCESS_TOKEN[-4:]) if API_ACCESS_TOKEN else ""
    return JSONResponse(
        content={
            "status": "ok",
            "engine_ready": engine is not None,
            "stockfish_path": STOCKFISH_PATH,
            "auth_required": bool(API_ACCESS_TOKEN),
            "ai_api_key_masked": masked_ai,
            "api_access_token_masked": masked_token,
            "ai_base_url": AI_BASE_URL,
            "message": "Configuracao salva em backend/.env e aplicada sem reiniciar.",
        }
    )


def _error_wire(eval_str: str, display: str) -> Dict[str, Any]:
    return {
        "uci": "N/A",
        "from": "N/A",
        "to": "N/A",
        "from_sq": "N/A",
        "to_sq": "N/A",
        "eval": eval_str,
        "eval_str": eval_str,
        "eval_bar": 50.0,
        "display": display,
        "coach": "",
        "wdl": None,
        "candidates": [],
        "threat": None,
        "turn": "w",
    }


def _analyse_position_sync(
    eng: chess.engine.SimpleEngine,
    board: chess.Board,
    time_limit: float,
    multipv: int,
    include_threat: bool,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, str]]]:
    """Run Stockfish MultiPV analysis + optional opponent threat check synchronously."""
    legal_count = board.legal_moves.count()
    effective_pv = max(1, min(multipv, legal_count))
    limit = chess.engine.Limit(time=time_limit)

    raw_infos = eng.analyse(board, limit, multipv=effective_pv)
    if isinstance(raw_infos, dict):
        raw_infos = [raw_infos]

    candidates: List[Dict[str, Any]] = []
    best_cp_rel: Optional[int] = None

    for idx, info in enumerate(raw_infos):
        pv_moves = info.get("pv") or []
        if not pv_moves:
            continue
        mv = pv_moves[0]
        if mv not in board.legal_moves:
            continue

        score_obj = info.get("score")
        eval_str, eval_cp_white, white_bar_pct = score_to_eval_data(score_obj)
        cp_rel: Optional[int] = None
        if score_obj is not None:
            rel_s = score_obj.pov(board.turn)
            if rel_s.is_mate():
                m_val = rel_s.mate() or 0
                cp_rel = (10000 - m_val) if m_val > 0 else (-10000 - m_val)
            else:
                cp_rel = rel_s.score()

        if idx == 0:
            best_cp_rel = cp_rel

        eval_diff = "" if idx == 0 else format_eval_diff(best_cp_rel, cp_rel)
        wdl = wdl_to_dict(info.get("wdl"), board.turn)
        san_en = board.san(mv)
        pt_san = san_to_pt_br(san_en)
        pv_pt = format_pv_pt(board, pv_moves, max_plies=5)
        motifs, meta = detect_move_motifs(board, mv, score_obj)

        from_sq = chess.square_name(mv.from_square)
        to_sq = chess.square_name(mv.to_square)
        display_line = format_move_locally(pt_san, from_sq, to_sq, meta)

        candidates.append(
            {
                "rank": idx + 1,
                "uci": mv.uci(),
                "from": from_sq,
                "to": to_sq,
                "san": san_en,
                "pt_san": pt_san,
                "eval": eval_str,
                "eval_cp": eval_cp_white,
                "eval_bar": white_bar_pct,
                "eval_diff": eval_diff,
                "depth": info.get("depth"),
                "wdl": wdl,
                "pv_pt": pv_pt,
                "motifs": motifs,
                "display": display_line,
            }
        )

    threat = None
    if include_threat and candidates:
        threat_time = max(0.08, min(0.25, time_limit * 0.25))
        threat = _compute_opponent_threat_sync(eng, board, best_cp_rel, threat_time)

    return candidates, threat


@app.post("/best-move")
async def best_move(body: BestMoveRequest, request: Request):
    """
    Accept JSON: {"fen": "...", "site": "...", "multipv": 3, "include_threat": true}.
    Validate FEN, run Stockfish MultiPV + WDL + motifs + threat detection, and format coach output.
    """
    if not _check_auth(request, allow_direct_loopback=False):
        return JSONResponse(
            status_code=401,
            content=_error_wire("401", "**Acesso negado** (configure o Token de acesso na extensão)"),
        )

    fen = body.fen.strip()
    site = (body.site or "study").lower()
    multipv = max(1, min(5, body.multipv))

    cache_key = f"{fen}:{site}:{multipv}:{body.include_threat}"
    cached = _move_cache.get(cache_key)
    if cached:
        return JSONResponse(content=cached)

    board = parse_fen_gracefully(fen)
    if board is None:
        return JSONResponse(content=_error_wire("N/A", "**Erro** (FEN inválida ou incompleta)"))

    # Prevent Stockfish 17.1 segfaults (exit code 3221225477) on illegal/transitional DOM boards
    if not board.is_valid():
        # If the only issue is inverted turn while the opponent's king is in check, auto-fix the turn
        if board.status() == chess.STATUS_OPPOSITE_CHECK:
            board.turn = not board.turn
        if not board.is_valid():
            return JSONResponse(
                content=_error_wire("N/A", "**Aguardando tabuleiro** (posição em transição)")
            )

    normalized_cache_key = f"{board.fen()}:{site}:{multipv}:{body.include_threat}"
    cached_norm = _move_cache.get(normalized_cache_key)
    if cached_norm:
        return JSONResponse(content=cached_norm)

    if board.is_game_over():
        return JSONResponse(content=_error_wire("Fim", "**Fim de jogo** (partida já encerrada)"))

    try:
        async with _engine_lock:
            if engine is None:
                await asyncio.to_thread(start_engine)
            if engine is None:
                return JSONResponse(content=_error_wire("N/A", "**Erro** (Stockfish não disponível)"))

            try:
                candidates, threat = await asyncio.to_thread(
                    _analyse_position_sync,
                    engine,
                    board,
                    STOCKFISH_TIME_LIMIT,
                    multipv,
                    body.include_threat,
                )
            except (chess.engine.EngineTerminatedError, chess.engine.EngineError, BrokenPipeError, OSError) as eng_exc:
                print(f"[WARNING] Stockfish crashed ({eng_exc}); restarting engine and retrying once...")
                await asyncio.to_thread(start_engine)
                if engine is None:
                    return JSONResponse(content=_error_wire("N/A", "**Erro** (Stockfish não pôde ser reiniciado)"))
                candidates, threat = await asyncio.to_thread(
                    _analyse_position_sync,
                    engine,
                    board,
                    STOCKFISH_TIME_LIMIT,
                    multipv,
                    body.include_threat,
                )

        if not candidates:
            return JSONResponse(content=_error_wire("N/A", "**Sem lances legais**"))

        top = candidates[0]
        candidates_summary = ", ".join(
            f"#{c['rank']} {c['pt_san']} ({c['eval']})" for c in candidates
        )

        # Coach explanation via AI (if key configured) with deterministic PT-BR fallback
        coach_prompt = build_ai_coach_prompt(
            pt_san=top["pt_san"],
            from_sq=top["from"],
            to_sq=top["to"],
            eval_str=top["eval"],
            motifs=top["motifs"],
            pv_pt=top["pv_pt"],
            candidates_summary=candidates_summary,
            threat=threat,
        )
        coach_text = await call_ai_coach(coach_prompt)
        if not coach_text:
            coach_text = build_local_coach_explanation(
                pt_san=top["pt_san"],
                motifs=top["motifs"],
                pv_pt=top["pv_pt"],
                threat=threat,
                eval_str=top["eval"],
            )

        wire: Dict[str, Any] = {
            "uci": top["uci"],
            "from": top["from"],
            "to": top["to"],
            "from_sq": top["from"],
            "to_sq": top["to"],
            "eval": top["eval"],
            "eval_str": top["eval"],
            "eval_bar": top["eval_bar"],
            "depth": top["depth"],
            "display": top["display"],
            "coach": coach_text,
            "motifs": top["motifs"],
            "pv_pt": top["pv_pt"],
            "wdl": top["wdl"],
            "candidates": candidates,
            "threat": threat,
            "turn": "w" if board.turn == chess.WHITE else "b",
        }

        _move_cache.set(cache_key, wire)
        _move_cache.set(normalized_cache_key, wire)
        return JSONResponse(content=wire)

    except Exception as exc:
        print(f"[ERROR] Stockfish analysis failed: {exc}")
        return JSONResponse(content=_error_wire("Error", f"**Erro** (análise falhou: {exc})"))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=HOST, port=PORT, reload=True)
