"""
Chess Pro Assistant v3.0 - FastAPI Backend Server (Super-GM Pro Edition)
- Instant arrows: /best-move returns immediately after Stockfish; /explain enriches AI Coach asynchronously
- Smart background pondering (/ponder): pre-analyzes opponent's expected reply while opponent thinks
- Multi-core Stockfish 17.1 NNUE (auto Threads + 512MB Hash + adaptive time + forced-move fast path)
- 7-piece Syzygy Endgame Tablebase + Lichess Masters Opening Explorer (2200+ FIDE) + Local ECO Book
- Blunder/Mistake detector (?? / ?), GM tactical & positional motifs, WDL, threat detection, and remote auth
"""
import os
import io
import json
import hmac
import math
import time
import asyncio
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple
from collections import OrderedDict

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse, StreamingResponse, PlainTextResponse
from pydantic import BaseModel, Field

import chess
import chess.engine
import chess.pgn

from chess_intelligence import (
    PIECE_VALUES,
    attach_history_to_board,
    compute_adaptive_time,
    compute_tactical_map,
    detect_game_phase,
    detect_gm_motifs,
    detect_opening,
    detect_opponent_mistake,
    fetch_public_games,
    query_masters_opening,
    query_syzygy_tablebase,
    san_to_pt_br,
    translate_piece,
)

# ---------------------------------------------------------------------------
# Paths: backend/ is this file's folder; project root is its parent.
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent
ENV_PATH = BASE_DIR / ".env"
CONFIG_HTML_PATH = PROJECT_DIR / "config.html"
STUDY_DIR = PROJECT_DIR / "study"
STUDY_HTML_PATH = PROJECT_DIR / "study.html"
DEFAULT_STOCKFISH_PATH = str(PROJECT_DIR / "stockfish" / "stockfish" / "stockfish-windows-x86-64.exe")

try:
    from dotenv import load_dotenv
    load_dotenv(ENV_PATH, override=True)
except Exception:
    pass


def normalize_ai_base_url(url: str) -> str:
    clean = (url or "").strip().rstrip("/")
    if not clean:
        return "https://openrouter.ai/api/v1"
    if "api.openrouter.com" in clean.lower():
        return "https://openrouter.ai/api/v1"
    return clean


def auto_threads() -> int:
    """Keep at least half of CPU cores free so the browser never lags or freezes."""
    cpus = os.cpu_count() or 4
    if cpus <= 4:
        return max(1, cpus // 2)
    return min(6, cpus // 2)


def _parse_int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        val = int(os.getenv(name, str(default)))
    except ValueError:
        return default
    return max(lo, min(hi, val))


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on", "sim")


def find_stockfish(wanted: str = "") -> str:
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
# Configuration (Best Super-GM Pro defaults native out of the box!)
# ---------------------------------------------------------------------------
STOCKFISH_PATH: str = find_stockfish(os.getenv("STOCKFISH_PATH", ""))
try:
    STOCKFISH_TIME_LIMIT: float = float(os.getenv("STOCKFISH_TIME_LIMIT", "1.2"))
except ValueError:
    STOCKFISH_TIME_LIMIT = 1.2
STOCKFISH_SKILL_LEVEL: int = _parse_int_env("STOCKFISH_SKILL_LEVEL", 20, 0, 20)
STOCKFISH_THREADS: int = _parse_int_env("STOCKFISH_THREADS", 0, 0, 32)  # 0 = auto
STOCKFISH_HASH: int = _parse_int_env("STOCKFISH_HASH", 256, 16, 2048)
USE_SYZYGY_TB: bool = _parse_bool_env("USE_SYZYGY_TB", True)
USE_MASTERS_BOOK: bool = _parse_bool_env("USE_MASTERS_BOOK", True)
ENABLE_PONDER: bool = _parse_bool_env("ENABLE_PONDER", True)
AUTO_ANALYZE: bool = _parse_bool_env("AUTO_ANALYZE", True)
ONLY_MY_TURN: bool = _parse_bool_env("ONLY_MY_TURN", True)
AUTO_START_WHITE: bool = _parse_bool_env("AUTO_START_WHITE", True)
SHOW_TOP3_ARROWS: bool = _parse_bool_env("SHOW_TOP3_ARROWS", True)
SHOW_THREAT_ARROW: bool = _parse_bool_env("SHOW_THREAT_ARROW", True)
DEEP_MODE_DEFAULT: bool = _parse_bool_env("DEEP_MODE_DEFAULT", False)
try:
    CONFIG_UPDATED_AT: int = int(os.getenv("CONFIG_UPDATED_AT", "0"))
except ValueError:
    CONFIG_UPDATED_AT = 0
AI_BASE_URL: str = normalize_ai_base_url(os.getenv("AI_BASE_URL", "https://openrouter.ai/api/v1"))
AI_API_KEY: str = os.getenv("AI_API_KEY", "").strip()
AI_MODEL: str = os.getenv("AI_MODEL", "openrouter/free").strip() or "openrouter/free"
API_ACCESS_TOKEN: str = os.getenv("API_ACCESS_TOKEN", "").strip()
HOST: str = os.getenv("HOST", "127.0.0.1")
PORT: int = int(os.getenv("PORT", "8000"))

KEEP_SENTINEL = "__KEEP__"

# ---------------------------------------------------------------------------
# Global engine holder, lock, singleton AI client & ponder task
# ---------------------------------------------------------------------------
engine: Optional[chess.engine.SimpleEngine] = None
_engine_lock = asyncio.Lock()
_ponder_task: Optional[asyncio.Task] = None
_ai_client_cache: Tuple[str, str, Any] = ("", "", None)


def effective_threads() -> int:
    return STOCKFISH_THREADS if STOCKFISH_THREADS > 0 else auto_threads()


def _has_ai_key() -> bool:
    return bool(AI_API_KEY and AI_API_KEY != "sua_chave_api_aqui")


def _get_ai_client() -> Any:
    """Reuse a single OpenAI client (keep-alive TLS pool) across requests."""
    global _ai_client_cache
    if not _has_ai_key():
        return None
    cached_url, cached_key, cached_client = _ai_client_cache
    if cached_client is not None and cached_url == AI_BASE_URL and cached_key == AI_API_KEY:
        return cached_client
    try:
        from openai import OpenAI
        client = OpenAI(base_url=AI_BASE_URL, api_key=AI_API_KEY, timeout=8.0)
        _ai_client_cache = (AI_BASE_URL, AI_API_KEY, client)
        return client
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------
class BestMoveRequest(BaseModel):
    fen: str = Field(..., description="FEN string describing the position")
    site: str = Field("study", description="Site identifier")
    multipv: int = Field(3, ge=1, le=5, description="Number of top candidate moves (1-5)")
    include_threat: bool = Field(True, description="Whether to compute opponent's main threat")
    deep_mode: bool = Field(False, description="Super-GM maximum strength mode (100% CPU on #1)")
    prev_eval_cp: Optional[int] = Field(None, description="Previous White-POV centipawns for blunder detection")
    recent_fens: List[str] = Field(default_factory=list, description="Recent FENs for 3-fold repetition awareness")
    moves_uci: List[str] = Field(default_factory=list, description="Optional full UCI move list from game start")
    include_tactical_map: bool = Field(False, description="Include hanging pieces & control heatmap")


class TacticalMapRequest(BaseModel):
    fen: str = Field(...)


class BotMoveRequest(BaseModel):
    fen: str = Field(..., description="Current FEN where the bot must play")
    elo: int = Field(1500, ge=800, le=3200, description="Target bot Elo rating")
    time_limit: float = Field(0.35, ge=0.08, le=2.0)
    player_prev_fen: Optional[str] = Field(None, description="Optional FEN before player's move for Live Coach")
    player_move_uci: Optional[str] = Field(None, description="Optional UCI move just played by player")


class ExportPgnRequest(BaseModel):
    headers: Dict[str, str] = Field(default_factory=dict)
    plies: List[Dict[str, Any]] = Field(default_factory=list)


class PonderRequest(BaseModel):
    fen: str = Field(..., description="Opponent's turn FEN to pre-analyze in background")
    multipv: int = Field(3, ge=1, le=5)
    include_threat: bool = Field(True)
    deep_mode: bool = Field(False)


class ExplainRequest(BaseModel):
    fen: str = Field("")
    pt_san: str = Field(...)
    from_sq: str = Field(...)
    to_sq: str = Field(...)
    eval_str: str = Field("N/A")
    phase: str = Field("Meio-jogo")
    opening_name: str = Field("")
    motifs: List[str] = Field(default_factory=list)
    pv_pt: List[str] = Field(default_factory=list)
    candidates_summary: str = Field("")
    threat_san: str = Field("")
    tb_summary: str = Field("")
    mistake_msg: str = Field("")


class ConfigSaveRequest(BaseModel):
    ai_api_key: str = Field("")
    ai_base_url: str = Field("")
    ai_model: str = Field("")
    stockfish_path: str = Field("")
    stockfish_time_limit: float = Field(1.2)
    stockfish_skill_level: int = Field(20)
    stockfish_threads: int = Field(0)
    stockfish_hash: int = Field(256)
    use_syzygy_tb: bool = Field(True)
    use_masters_book: bool = Field(True)
    enable_ponder: bool = Field(True)
    auto_analyze: bool = Field(True)
    only_my_turn: bool = Field(True)
    auto_start_white: bool = Field(True)
    show_top3_arrows: bool = Field(True)
    show_threat_arrow: bool = Field(True)
    deep_mode_default: bool = Field(False)
    api_access_token: str = Field("")


# ---------------------------------------------------------------------------
# FEN Parsing & Engine Lifecycle
# ---------------------------------------------------------------------------
def parse_fen_gracefully(fen: str) -> Optional[chess.Board]:
    try:
        return chess.Board(fen)
    except ValueError:
        parts = fen.strip().split()
        if len(parts) >= 2:
            defaults = ["-", "-", "0", "1"]
            while len(parts) < 6:
                parts.append(defaults[len(parts) - 2])
            try:
                return chess.Board(" ".join(parts[:6]))
            except ValueError:
                pass
        return None


def start_engine() -> None:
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
        threads = effective_threads()
        print(f"[Backend] Starting Stockfish at {STOCKFISH_PATH} (Threads={threads}, Hash={STOCKFISH_HASH}MB, Priority=BELOW_NORMAL)...")
        popen_kwargs: Dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            )
        engine = chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH, **popen_kwargs)
        opts: Dict[str, Any] = {"Threads": threads, "Hash": STOCKFISH_HASH}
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
    global engine, _ponder_task
    ai_status = f"configurada ({AI_MODEL} @ {AI_BASE_URL})" if _has_ai_key() else "modo local (sem chave)"
    print(
        f"[Backend] v3.0 Super-GM Pro | IA: {ai_status} | "
        f"Threads={effective_threads()} Hash={STOCKFISH_HASH}MB "
        f"Syzygy={USE_SYZYGY_TB} Masters={USE_MASTERS_BOOK} Ponder={ENABLE_PONDER}"
    )
    start_engine()
    try:
        yield
    finally:
        if _ponder_task and not _ponder_task.done():
            _ponder_task.cancel()
        if engine is not None:
            try:
                engine.quit()
                print("[Backend] Stockfish engine stopped.")
            except Exception:
                pass
            finally:
                engine = None


# ---------------------------------------------------------------------------
# In-memory LRU caches (unified across sites!)
# ---------------------------------------------------------------------------
class LRUCache:
    def __init__(self, max_size: int = 160):
        self.cache: OrderedDict[str, Any] = OrderedDict()
        self.max_size = max_size

    def get(self, key: str) -> Optional[Any]:
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        return None

    def set(self, key: str, value: Any) -> None:
        if key in self.cache:
            self.cache.move_to_end(key)
        self.cache[key] = value
        if len(self.cache) > self.max_size:
            self.cache.popitem(last=False)


_move_cache = LRUCache(max_size=160)
_explain_cache = LRUCache(max_size=160)


def _make_cache_key(fen: str, multipv: int, include_threat: bool, deep_mode: bool) -> str:
    # Unified across Chess.com / Lichess / Popup / Study board!
    # Strip halfmove/fullmove counters so transpositions hit cache cleanly.
    parts = fen.strip().split()
    pos_key = " ".join(parts[:4]) if len(parts) >= 4 else fen.strip()
    return f"{pos_key}:{multipv}:{int(include_threat)}:{int(deep_mode)}"


# ---------------------------------------------------------------------------
# Formatting, Score, Eval Bar & WDL helpers
# ---------------------------------------------------------------------------
def format_pv(board: chess.Board, pv_moves: List[chess.Move], max_plies: int = 6) -> Tuple[List[str], List[str]]:
    """Return (pv_pt_list, pv_uci_list) for text display and numbered board arrows."""
    sim = board.copy(stack=False)
    pt_out: List[str] = []
    uci_out: List[str] = []
    for mv in pv_moves[:max_plies]:
        if mv not in sim.legal_moves:
            break
        pt_out.append(san_to_pt_br(sim.san(mv)))
        uci_out.append(mv.uci())
        sim.push(mv)
    return pt_out, uci_out


def score_to_eval_data(score_obj: Optional[chess.engine.PovScore]) -> Tuple[str, Optional[int], float]:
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
    clamped_cp = max(-2000, min(2000, cp))
    win_chance = 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * clamped_cp)) - 1.0)
    white_bar_pct = round(max(3.0, min(97.0, win_chance)), 1)
    return eval_str, cp, white_bar_pct


def format_eval_diff(best_cp_rel: Optional[int], cand_cp_rel: Optional[int]) -> str:
    if best_cp_rel is None or cand_cp_rel is None:
        return ""
    diff = cand_cp_rel - best_cp_rel
    if abs(diff) <= 5:
        return "Igual"
    if abs(diff) >= 5000:
        return "Perde mate" if best_cp_rel >= 5000 else "Leva mate"
    return f"{diff / 100.0:+.1f}"


def wdl_to_dict(wdl_obj: Any, turn: chess.Color) -> Optional[Dict[str, float]]:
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


def _compute_opponent_threat_sync(
    eng: chess.engine.SimpleEngine,
    board: chess.Board,
    base_cp_rel: Optional[int],
    threat_time: float,
) -> Optional[Dict[str, str]]:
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
                swing_cp = base_cp_rel - (-opp_cp)

    is_big_capture = False
    if null_board.is_capture(threat_move):
        cap = null_board.piece_at(threat_move.to_square)
        if cap and PIECE_VALUES.get(cap.piece_type, 1) >= 3:
            is_big_capture = True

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
# Move Display & Coach Explanation (Instant local + Async AI endpoint)
# ---------------------------------------------------------------------------
def format_move_locally(pt_san: str, from_sq: str, to_sq: str, meta: Dict[str, Any]) -> str:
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
    opening: Optional[Dict[str, Any]],
    tb_summary: str,
    mistake: Optional[Dict[str, str]] = None,
) -> str:
    parts: List[str] = []
    if tb_summary:
        parts.append(f"Tablebase Syzygy (final perfeito): {tb_summary}.")
    elif mistake:
        parts.append(f"{mistake['message']} Melhor punição: {pt_san}.")
    elif motifs:
        parts.append(f"Ideia principal: {', '.join(motifs)}.")
    elif opening and opening.get("plan"):
        parts.append(f"{opening['name']}: {opening['plan']}")
    else:
        parts.append(f"{pt_san} é o lance mais preciso (avaliação {eval_str}).")

    if len(pv_pt) >= 2:
        parts.append(f"Linha esperada: {' → '.join(pv_pt[:5])}.")

    if threat:
        parts.append(f"Neutraliza/responde à ameaça {threat['pt_san']}.")

    return " ".join(parts)


async def call_ai_coach(prompt: str) -> Optional[str]:
    client = _get_ai_client()
    if client is None:
        return None
    payload = {
        "model": AI_MODEL,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Você é um Grande Mestre (GM) treinador de xadrez. Explique em português (PT-BR) "
                    "o plano tático e estratégico do lance em no máximo 2 frases curtas, diretas e técnicas."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 140,
    }
    try:
        response = await asyncio.to_thread(client.chat.completions.create, **payload)
        content = (response.choices[0].message.content or "").strip()
        return content or None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Auth helpers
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
app = FastAPI(title="Chess Pro Assistant", version="3.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_private_network_access_header(request: Request, call_next):
    response = await call_next(request)
    if request.headers.get("access-control-request-private-network") == "true":
        response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


# ---------------------------------------------------------------------------
# Endpoints: Health, Pages, Config
# ---------------------------------------------------------------------------
def _ux_payload() -> Dict[str, Any]:
    return {
        "auto_analyze": AUTO_ANALYZE,
        "only_my_turn": ONLY_MY_TURN,
        "auto_start_white": AUTO_START_WHITE,
        "show_top3_arrows": SHOW_TOP3_ARROWS,
        "show_threat_arrow": SHOW_THREAT_ARROW,
        "deep_mode_default": DEEP_MODE_DEFAULT,
        "enable_ponder": ENABLE_PONDER,
        "use_masters_book": USE_MASTERS_BOOK,
        "config_updated_at": CONFIG_UPDATED_AT,
    }


@app.get("/health")
async def health():
    return JSONResponse(
        content={
            "status": "ok",
            "version": "4.0.0",
            "engine": "stockfish",
            "engine_ready": engine is not None,
            "threads": effective_threads(),
            "hash_mb": STOCKFISH_HASH,
            "syzygy_enabled": USE_SYZYGY_TB,
            "masters_enabled": USE_MASTERS_BOOK,
            "ponder_enabled": ENABLE_PONDER,
            "streaming_enabled": True,
            "ai_available": _has_ai_key(),
            "auth_required": bool(API_ACCESS_TOKEN),
            "ux": _ux_payload(),
        }
    )


@app.get("/")
async def config_page():
    if CONFIG_HTML_PATH.is_file():
        return FileResponse(CONFIG_HTML_PATH, media_type="text/html")
    return JSONResponse(content={"status": "ok", "engine": "stockfish", "engine_ready": engine is not None})


@app.get("/estudo")
async def study_page():
    """Serve the local interactive Grandmaster Study & PGN Review Studio."""
    modular_index = STUDY_DIR / "index.html"
    if modular_index.is_file():
        return FileResponse(modular_index, media_type="text/html")
    if STUDY_HTML_PATH.is_file():
        return FileResponse(STUDY_HTML_PATH, media_type="text/html")
    return JSONResponse(status_code=404, content={"status": "error", "message": "Estúdio não encontrado."})


_STUDY_ASSET_TYPES = {
    "study.css": "text/css",
    "study.js": "application/javascript",
    "sounds.js": "application/javascript",
}


@app.get("/study-assets/{filename}")
async def study_asset(filename: str):
    media = _STUDY_ASSET_TYPES.get(filename)
    if not media:
        return JSONResponse(status_code=404, content={"status": "error", "message": "Asset não encontrado."})
    path = STUDY_DIR / filename
    if not path.is_file():
        return JSONResponse(status_code=404, content={"status": "error", "message": "Asset ausente."})
    return FileResponse(path, media_type=media)


def _write_env_file() -> None:
    lines = [
        "# Chess Pro Assistant v3.0 - gerado automaticamente pela pagina de configuracao",
        f"STOCKFISH_PATH={STOCKFISH_PATH}",
        f"STOCKFISH_TIME_LIMIT={STOCKFISH_TIME_LIMIT}",
        f"STOCKFISH_SKILL_LEVEL={STOCKFISH_SKILL_LEVEL}",
        f"STOCKFISH_THREADS={STOCKFISH_THREADS}",
        f"STOCKFISH_HASH={STOCKFISH_HASH}",
        f"USE_SYZYGY_TB={'true' if USE_SYZYGY_TB else 'false'}",
        f"USE_MASTERS_BOOK={'true' if USE_MASTERS_BOOK else 'false'}",
        f"ENABLE_PONDER={'true' if ENABLE_PONDER else 'false'}",
        f"AUTO_ANALYZE={'true' if AUTO_ANALYZE else 'false'}",
        f"ONLY_MY_TURN={'true' if ONLY_MY_TURN else 'false'}",
        f"AUTO_START_WHITE={'true' if AUTO_START_WHITE else 'false'}",
        f"SHOW_TOP3_ARROWS={'true' if SHOW_TOP3_ARROWS else 'false'}",
        f"SHOW_THREAT_ARROW={'true' if SHOW_THREAT_ARROW else 'false'}",
        f"DEEP_MODE_DEFAULT={'true' if DEEP_MODE_DEFAULT else 'false'}",
        f"CONFIG_UPDATED_AT={CONFIG_UPDATED_AT}",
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
    if not _check_auth(request, allow_direct_loopback=True):
        return JSONResponse(status_code=401, content={"status": "error", "message": "Token de acesso inválido."})

    masked_ai = ("••••••••" + AI_API_KEY[-4:]) if _has_ai_key() else ""
    masked_token = ("••••••••" + API_ACCESS_TOKEN[-4:]) if API_ACCESS_TOKEN else ""
    return JSONResponse(
        content={
            "stockfish_path": STOCKFISH_PATH,
            "stockfish_time_limit": STOCKFISH_TIME_LIMIT,
            "stockfish_skill_level": STOCKFISH_SKILL_LEVEL,
            "stockfish_threads": STOCKFISH_THREADS,
            "effective_threads": effective_threads(),
            "cpu_count": os.cpu_count() or 4,
            "stockfish_hash": STOCKFISH_HASH,
            "use_syzygy_tb": USE_SYZYGY_TB,
            "use_masters_book": USE_MASTERS_BOOK,
            "enable_ponder": ENABLE_PONDER,
            "auto_analyze": AUTO_ANALYZE,
            "only_my_turn": ONLY_MY_TURN,
            "auto_start_white": AUTO_START_WHITE,
            "show_top3_arrows": SHOW_TOP3_ARROWS,
            "show_threat_arrow": SHOW_THREAT_ARROW,
            "deep_mode_default": DEEP_MODE_DEFAULT,
            "config_updated_at": CONFIG_UPDATED_AT,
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
    if not _check_auth(request, allow_direct_loopback=True):
        return JSONResponse(status_code=401, content={"status": "error", "message": "Token de acesso inválido."})

    global STOCKFISH_PATH, STOCKFISH_TIME_LIMIT, STOCKFISH_SKILL_LEVEL
    global STOCKFISH_THREADS, STOCKFISH_HASH, USE_SYZYGY_TB, USE_MASTERS_BOOK, ENABLE_PONDER
    global AUTO_ANALYZE, ONLY_MY_TURN, AUTO_START_WHITE
    global SHOW_TOP3_ARROWS, SHOW_THREAT_ARROW, DEEP_MODE_DEFAULT, CONFIG_UPDATED_AT
    global AI_BASE_URL, AI_API_KEY, AI_MODEL, API_ACCESS_TOKEN

    STOCKFISH_PATH = find_stockfish((body.stockfish_path or "").strip())
    STOCKFISH_TIME_LIMIT = body.stockfish_time_limit if body.stockfish_time_limit and body.stockfish_time_limit > 0 else 1.8
    try:
        STOCKFISH_SKILL_LEVEL = max(0, min(20, int(body.stockfish_skill_level)))
    except (TypeError, ValueError):
        STOCKFISH_SKILL_LEVEL = 20
    try:
        STOCKFISH_THREADS = max(0, min(32, int(body.stockfish_threads)))
    except (TypeError, ValueError):
        STOCKFISH_THREADS = 0
    try:
        STOCKFISH_HASH = max(16, min(2048, int(body.stockfish_hash)))
    except (TypeError, ValueError):
        STOCKFISH_HASH = 512
    USE_SYZYGY_TB = bool(body.use_syzygy_tb)
    USE_MASTERS_BOOK = bool(body.use_masters_book)
    ENABLE_PONDER = bool(body.enable_ponder)
    AUTO_ANALYZE = bool(body.auto_analyze)
    ONLY_MY_TURN = bool(body.only_my_turn)
    AUTO_START_WHITE = bool(body.auto_start_white)
    SHOW_TOP3_ARROWS = bool(body.show_top3_arrows)
    SHOW_THREAT_ARROW = bool(body.show_threat_arrow)
    DEEP_MODE_DEFAULT = bool(body.deep_mode_default)
    CONFIG_UPDATED_AT = int(time.time() * 1000)

    AI_BASE_URL = normalize_ai_base_url(body.ai_base_url)
    if body.ai_api_key != KEEP_SENTINEL:
        AI_API_KEY = (body.ai_api_key or "").strip()
    AI_MODEL = (body.ai_model or "").strip() or "openrouter/free"
    if body.api_access_token != KEEP_SENTINEL:
        API_ACCESS_TOKEN = (body.api_access_token or "").strip()

    _write_env_file()
    _move_cache.cache.clear()
    _explain_cache.cache.clear()
    async with _engine_lock:
        await asyncio.to_thread(start_engine)

    masked_ai = ("••••••••" + AI_API_KEY[-4:]) if _has_ai_key() else ""
    masked_token = ("••••••••" + API_ACCESS_TOKEN[-4:]) if API_ACCESS_TOKEN else ""
    return JSONResponse(
        content={
            "status": "ok",
            "engine_ready": engine is not None,
            "stockfish_path": STOCKFISH_PATH,
            "effective_threads": effective_threads(),
            "stockfish_hash": STOCKFISH_HASH,
            "use_syzygy_tb": USE_SYZYGY_TB,
            "use_masters_book": USE_MASTERS_BOOK,
            "enable_ponder": ENABLE_PONDER,
            "ux": _ux_payload(),
            "auth_required": bool(API_ACCESS_TOKEN),
            "ai_api_key_masked": masked_ai,
            "api_access_token_masked": masked_token,
            "ai_base_url": AI_BASE_URL,
            "message": "Configuracao salva em backend/.env e aplicada sem reiniciar.",
        }
    )


# ---------------------------------------------------------------------------
# Core Analysis Engine + Syzygy Tablebase + Background Pondering
# ---------------------------------------------------------------------------
def _error_wire(eval_str: str, display: str) -> Dict[str, Any]:
    return {
        "uci": "N/A",
        "from": "N/A",
        "to": "N/A",
        "from_sq": "N/A",
        "to_sq": "N/A",
        "eval": eval_str,
        "eval_str": eval_str,
        "eval_cp": None,
        "eval_bar": 50.0,
        "display": display,
        "coach": "",
        "ai_available": False,
        "wdl": None,
        "candidates": [],
        "threat": None,
        "opponent_mistake": None,
        "opening": None,
        "phase": "",
        "only_move": False,
        "tablebase": False,
        "tb_summary": "",
        "pv_pt": [],
        "pv_uci": [],
        "turn": "w",
    }


def _extract_rel_cp(info: Dict[str, Any], turn: chess.Color) -> Optional[int]:
    sc = info.get("score")
    if sc is None:
        return None
    rel_s = sc.pov(turn)
    if rel_s.is_mate():
        mv_m = rel_s.mate() or 0
        return (10000 - mv_m) if mv_m > 0 else (-10000 - mv_m)
    return rel_s.score()


def _analyse_position_sync(
    eng: chess.engine.SimpleEngine,
    board: chess.Board,
    time_limit: float,
    multipv: int,
    include_threat: bool,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, str]], bool]:
    """
    Two-Stage Super-GM Search:
      Stage 1: 100% CPU dedicated to MultiPV=1 so the #1 move reaches maximum GM depth (+4-5 plies deeper!).
      Stage 2 (when multipv > 1): fast pass with warm 256MB Hash table to gather #2/#3 alternatives.
      Merges by deepest evaluation and strictly sorts descending by side-to-move score.
    """
    legal_count = board.legal_moves.count()
    effective_pv = max(1, min(multipv, legal_count))
    adaptive_time = compute_adaptive_time(board, time_limit)

    # Stage 1: Full-strength MultiPV=1 search focused exclusively on the strongest #1 move
    primary_time = adaptive_time if effective_pv == 1 else max(0.35, round(adaptive_time * 0.78, 2))
    primary_info = eng.analyse(board, chess.engine.Limit(time=primary_time), multipv=1)
    if isinstance(primary_info, list):
        primary_info = primary_info[0] if primary_info else None

    merged_by_uci: Dict[str, Dict[str, Any]] = {}
    if isinstance(primary_info, dict) and primary_info.get("pv"):
        mv0 = primary_info["pv"][0]
        if mv0 in board.legal_moves:
            merged_by_uci[mv0.uci()] = primary_info

    # Stage 2: Fast MultiPV pass using already-hot transposition table for #2 / #3 alternatives
    if effective_pv > 1 and legal_count > 1:
        alt_time = max(0.20, min(0.45, round(adaptive_time * 0.30, 2)))
        alt_infos = eng.analyse(board, chess.engine.Limit(time=alt_time), multipv=effective_pv)
        if isinstance(alt_infos, dict):
            alt_infos = [alt_infos]
        for info in alt_infos:
            pv = info.get("pv") or []
            if not pv or pv[0] not in board.legal_moves:
                continue
            u = pv[0].uci()
            existing = merged_by_uci.get(u)
            if existing is None or (info.get("depth") or 0) > (existing.get("depth") or 0):
                merged_by_uci[u] = info

    # Strictly sort all candidate moves by relative centipawn score descending (and deeper tie-break)
    ranked_infos = sorted(
        merged_by_uci.values(),
        key=lambda inf: (
            _extract_rel_cp(inf, board.turn) if _extract_rel_cp(inf, board.turn) is not None else -999999,
            inf.get("depth") or 0,
        ),
        reverse=True,
    )[:effective_pv]

    rel_cps = [_extract_rel_cp(inf, board.turn) for inf in ranked_infos]
    second_best_gap: Optional[int] = None
    if len(rel_cps) >= 2 and rel_cps[0] is not None and rel_cps[1] is not None:
        second_best_gap = rel_cps[0] - rel_cps[1]

    candidates: List[Dict[str, Any]] = []
    best_cp_rel: Optional[int] = rel_cps[0] if rel_cps else None
    is_only_move = second_best_gap is not None and second_best_gap >= 150

    for idx, info in enumerate(ranked_infos):
        pv_moves = info.get("pv") or []
        if not pv_moves:
            continue
        mv = pv_moves[0]
        if mv not in board.legal_moves:
            continue

        score_obj = info.get("score")
        eval_str, eval_cp_white, white_bar_pct = score_to_eval_data(score_obj)
        cp_rel = rel_cps[idx]
        eval_diff = "" if idx == 0 else format_eval_diff(best_cp_rel, cp_rel)
        wdl = wdl_to_dict(info.get("wdl"), board.turn)
        san_en = board.san(mv)
        pt_san = san_to_pt_br(san_en)
        pv_pt, pv_uci = format_pv(board, pv_moves, max_plies=6)
        motifs, meta = detect_gm_motifs(
            board, mv, score_obj, second_best_gap_cp=(second_best_gap if idx == 0 else None)
        )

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
                "pv_uci": pv_uci,
                "motifs": motifs,
                "display": display_line,
            }
        )

    threat = None
    if include_threat and candidates and legal_count > 1:
        threat_time = max(0.08, min(0.18, adaptive_time * 0.16))
        threat = _compute_opponent_threat_sync(eng, board, best_cp_rel, threat_time)

    return candidates, threat, is_only_move


def _build_tablebase_candidates(board: chess.Board, tb_data: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], str, float]:
    candidates: List[Dict[str, Any]] = []
    tb_cat = tb_data.get("category", "")
    is_white = board.turn == chess.WHITE

    if tb_cat in ("win", "cursed-win"):
        bar_pct = 96.0 if is_white else 4.0
        wdl = {"win": 100.0, "draw": 0.0, "loss": 0.0}
        eval_cp = 9900 if is_white else -9900
    elif tb_cat in ("loss", "blessed-loss"):
        bar_pct = 4.0 if is_white else 96.0
        wdl = {"win": 0.0, "draw": 0.0, "loss": 100.0}
        eval_cp = -9900 if is_white else 9900
    else:
        bar_pct = 50.0
        wdl = {"win": 0.0, "draw": 100.0, "loss": 0.0}
        eval_cp = 0

    for item in tb_data.get("moves", [])[:3]:
        mv = chess.Move.from_uci(item["uci"])
        motifs, meta = detect_gm_motifs(board, mv, None)
        motifs = ["Tablebase 7p"] + [m for m in motifs if m != "Tablebase 7p"]
        dtm = item.get("dtm")
        m_cat = item.get("category", "")
        if dtm is not None:
            mate_moves = max(1, (abs(dtm) + 1) // 2)
            if m_cat == "loss":
                eval_label = f"M{mate_moves}" if is_white else f"-M{mate_moves}"
            elif m_cat == "win":
                eval_label = f"-M{mate_moves}" if is_white else f"M{mate_moves}"
            else:
                eval_label = "TB 0.0"
        else:
            eval_label = {"loss": "TB +V", "draw": "TB 0.0", "win": "TB -D"}.get(m_cat, "TB")

        candidates.append(
            {
                "rank": item["rank"],
                "uci": item["uci"],
                "from": item["from"],
                "to": item["to"],
                "san": item["san"],
                "pt_san": item["pt_san"],
                "eval": eval_label,
                "eval_cp": eval_cp,
                "eval_bar": bar_pct,
                "eval_diff": "" if item["rank"] == 1 else eval_label,
                "depth": None,
                "wdl": wdl if item["rank"] == 1 else None,
                "pv_pt": [item["pt_san"]],
                "pv_uci": [item["uci"]],
                "motifs": motifs[:4],
                "display": format_move_locally(item["pt_san"], item["from"], item["to"], meta),
            }
        )

    return candidates, tb_data.get("summary", "Tablebase Syzygy"), bar_pct


async def _compute_full_wire(
    board: chess.Board,
    multipv: int,
    include_threat: bool,
    deep_mode: bool,
    prev_eval_cp: Optional[int] = None,
    time_override: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute complete analysis response immediately (no LLM blocking!)."""
    phase = detect_game_phase(board)
    opening_task = (
        asyncio.to_thread(query_masters_opening, board, 0.7)
        if USE_MASTERS_BOOK and phase == "Abertura"
        else None
    )

    used_tb = False
    tb_summary = ""
    is_only_move = False
    threat: Optional[Dict[str, str]] = None
    candidates: List[Dict[str, Any]] = []

    # 1) Exact 7-piece Syzygy Tablebase
    if USE_SYZYGY_TB and len(board.piece_map()) <= 7 and board.castling_rights == 0:
        tb_data = await asyncio.to_thread(query_syzygy_tablebase, board, 1.5)
        if tb_data:
            candidates, tb_summary, _ = _build_tablebase_candidates(board, tb_data)
            used_tb = bool(candidates)

    # 2) Multi-core Stockfish 17.1 NNUE
    if not candidates:
        base_t = time_override if time_override is not None else (
            max(STOCKFISH_TIME_LIMIT, 2.0) if deep_mode else STOCKFISH_TIME_LIMIT
        )
        async with _engine_lock:
            if engine is None:
                await asyncio.to_thread(start_engine)
            if engine is None:
                return _error_wire("N/A", "**Erro** (Stockfish não disponível)")
            try:
                candidates, threat, is_only_move = await asyncio.to_thread(
                    _analyse_position_sync, engine, board, base_t, multipv, include_threat
                )
            except (chess.engine.EngineTerminatedError, chess.engine.EngineError, BrokenPipeError, OSError) as eng_exc:
                print(f"[WARNING] Stockfish crashed ({eng_exc}); restarting engine and retrying once...")
                await asyncio.to_thread(start_engine)
                if engine is None:
                    return _error_wire("N/A", "**Erro** (Stockfish não pôde ser reiniciado)")
                candidates, threat, is_only_move = await asyncio.to_thread(
                    _analyse_position_sync, engine, board, base_t, multipv, include_threat
                )

    opening = (await opening_task) if opening_task is not None else detect_opening(board)

    if not candidates:
        return _error_wire("N/A", "**Sem lances legais**")

    top = candidates[0]
    mistake = detect_opponent_mistake(prev_eval_cp, top.get("eval_cp"), board.turn)
    coach_local = build_local_coach_explanation(
        pt_san=top["pt_san"],
        motifs=top["motifs"],
        pv_pt=top["pv_pt"],
        threat=threat,
        eval_str=top["eval"],
        opening=opening,
        tb_summary=tb_summary,
        mistake=mistake,
    )

    return {
        "uci": top["uci"],
        "from": top["from"],
        "to": top["to"],
        "from_sq": top["from"],
        "to_sq": top["to"],
        "eval": top["eval"],
        "eval_str": top["eval"],
        "eval_cp": top.get("eval_cp"),
        "eval_bar": top["eval_bar"],
        "depth": top["depth"],
        "display": top["display"],
        "coach": coach_local,
        "ai_available": _has_ai_key(),
        "motifs": top["motifs"],
        "pv_pt": top["pv_pt"],
        "pv_uci": top.get("pv_uci", []),
        "wdl": top["wdl"],
        "candidates": candidates,
        "threat": threat,
        "opponent_mistake": mistake,
        "opening": opening,
        "phase": phase,
        "only_move": is_only_move,
        "tablebase": used_tb,
        "tb_summary": tb_summary,
        "deep_mode": deep_mode,
        "ponder_hit": False,
        "turn": "w" if board.turn == chess.WHITE else "b",
    }


async def _run_ponder_background(opp_fen: str, multipv: int, include_threat: bool, deep_mode: bool) -> None:
    """
    Gentle background pre-analysis while opponent thinks (BELOW_NORMAL OS priority).
    Waits 0.5s so fast moves never queue wasted CPU work, then predicts top reply + counter.
    """
    try:
        await asyncio.sleep(0.50)
        board = parse_fen_gracefully(opp_fen)
        if board is None or not board.is_valid() or board.is_game_over():
            return

        async with _engine_lock:
            if engine is None:
                return
            info = await asyncio.to_thread(engine.analyse, board, chess.engine.Limit(time=0.22))
        pv = info.get("pv") if isinstance(info, dict) else None
        if not pv:
            return
        expected_opp_move = pv[0]
        if expected_opp_move not in board.legal_moves:
            return

        next_board = board.copy(stack=False)
        next_board.push(expected_opp_move)
        if not next_board.is_valid() or next_board.is_game_over():
            return

        next_key = _make_cache_key(next_board.fen(), multipv, include_threat, deep_mode)
        if _move_cache.get(next_key) is not None:
            return

        # Full-quality pre-analysis (never poison cache with shallow moves!)
        wire = await _compute_full_wire(
            next_board,
            multipv=multipv,
            include_threat=include_threat,
            deep_mode=deep_mode,
            prev_eval_cp=None,
            time_override=STOCKFISH_TIME_LIMIT,
        )
        if wire.get("uci") != "N/A" and ((wire.get("depth") or 0) >= 16 or wire.get("tablebase")):
            wire["ponder_hit"] = True
            _move_cache.set(next_key, wire)
    except asyncio.CancelledError:
        return
    except Exception:
        return


@app.post("/ponder")
async def ponder(body: PonderRequest, request: Request):
    """Fire-and-forget pre-analysis while opponent is thinking."""
    if not _check_auth(request, allow_direct_loopback=False):
        return JSONResponse(status_code=401, content={"status": "error"})
    if not ENABLE_PONDER or engine is None:
        return JSONResponse(content={"status": "skipped"})

    global _ponder_task
    if _ponder_task and not _ponder_task.done():
        _ponder_task.cancel()

    deep_mode = bool(body.deep_mode)
    multipv = 1 if deep_mode else max(1, min(5, body.multipv))
    _ponder_task = asyncio.create_task(
        _run_ponder_background(body.fen.strip(), multipv, body.include_threat, deep_mode)
    )
    return JSONResponse(content={"status": "pondering"})


@app.post("/explain")
async def explain_move(body: ExplainRequest, request: Request):
    """
    Async AI Coach enrichment endpoint — called in parallel AFTER the green arrow is already drawn!
    Uses singleton OpenAI HTTP client + LRU cache.
    """
    if not _check_auth(request, allow_direct_loopback=False):
        return JSONResponse(status_code=401, content={"status": "error"})
    if not _has_ai_key():
        return JSONResponse(content={"coach": "", "cached": False})

    cache_key = f"{body.fen}:{body.pt_san}:{body.eval_str}:{','.join(body.motifs)}"
    cached = _explain_cache.get(cache_key)
    if cached:
        return JSONResponse(content={"coach": cached, "cached": True})

    threat_line = body.threat_san or "nenhuma ameaça crítica imediata"
    motifs_line = ", ".join(body.motifs) if body.motifs else "melhora posicional"
    pv_line = " -> ".join(body.pv_pt) if body.pv_pt else body.pt_san
    opening_line = body.opening_name or "fora do livro inicial"
    extra_tb = f"\n- Tablebase Syzygy 7 peças: {body.tb_summary}" if body.tb_summary else ""
    extra_err = f"\n- Erro adversário detectado: {body.mistake_msg}" if body.mistake_msg else ""

    prompt = (
        f"Explique em PT-BR (máximo 2 frases objetivas, sem título nem tópicos) "
        f"por que {body.pt_san} ({body.from_sq}->{body.to_sq}) é o melhor lance nesta posição.\n"
        f"- Fase: {body.phase} | Abertura: {opening_line}\n"
        f"- Avaliação: {body.eval_str}{extra_tb}{extra_err}\n"
        f"- Motivos: {motifs_line}\n"
        f"- Linha principal: {pv_line}\n"
        f"- Candidatos: {body.candidates_summary}\n"
        f"- Ameaça adversária: {threat_line}\n"
        f"Use notação em português (R=Rei, D=Dama, T=Torre, B=Bispo, C=Cavalo)."
    )

    text = await call_ai_coach(prompt)
    if text:
        _explain_cache.set(cache_key, text)
    return JSONResponse(content={"coach": text or "", "cached": False})


@app.post("/best-move")
async def best_move(body: BestMoveRequest, request: Request):
    """
    Instant-arrow main endpoint: returns immediately after Stockfish/Syzygy (no LLM delay!).
    """
    if not _check_auth(request, allow_direct_loopback=False):
        return JSONResponse(
            status_code=401,
            content=_error_wire("401", "**Acesso negado** (configure o Token de acesso na extensão)"),
        )

    global _ponder_task
    if _ponder_task and not _ponder_task.done():
        _ponder_task.cancel()

    fen = body.fen.strip()
    deep_mode = bool(body.deep_mode)
    multipv = 1 if deep_mode else max(1, min(5, body.multipv))

    raw_key = _make_cache_key(fen, multipv, body.include_threat, deep_mode)
    cached = _move_cache.get(raw_key)
    if cached:
        out = dict(cached)
        # Re-evaluate opponent mistake against this caller's previous eval if provided
        if body.prev_eval_cp is not None and out.get("eval_cp") is not None:
            turn_color = chess.WHITE if out.get("turn") == "w" else chess.BLACK
            out["opponent_mistake"] = detect_opponent_mistake(body.prev_eval_cp, out["eval_cp"], turn_color)
        return JSONResponse(content=out)

    board = parse_fen_gracefully(fen)
    if board is None:
        return JSONResponse(content=_error_wire("N/A", "**Erro** (FEN inválida ou incompleta)"))

    if not board.is_valid():
        if board.status() == chess.STATUS_OPPOSITE_CHECK:
            board.turn = not board.turn
        if not board.is_valid():
            return JSONResponse(content=_error_wire("N/A", "**Aguardando tabuleiro** (posição em transição)"))

    norm_key = _make_cache_key(board.fen(), multipv, body.include_threat, deep_mode)
    cached_norm = _move_cache.get(norm_key)
    if cached_norm:
        out = dict(cached_norm)
        if body.prev_eval_cp is not None and out.get("eval_cp") is not None:
            out["opponent_mistake"] = detect_opponent_mistake(body.prev_eval_cp, out["eval_cp"], board.turn)
        return JSONResponse(content=out)

    if board.is_game_over():
        return JSONResponse(content=_error_wire("Fim", "**Fim de jogo** (partida já encerrada)"))

    board, rep_info = attach_history_to_board(board, body.recent_fens, body.moves_uci)

    try:
        wire = await _compute_full_wire(
            board,
            multipv=multipv,
            include_threat=body.include_threat,
            deep_mode=deep_mode,
            prev_eval_cp=body.prev_eval_cp,
        )
        wire["repetition_count"] = rep_info["repetition_count"]
        wire["repetition_warning"] = rep_info["repetition_warning"]
        if body.include_tactical_map:
            wire["tactical_map"] = compute_tactical_map(board)
        if wire.get("uci") != "N/A" and not rep_info["has_full_history"]:
            _move_cache.set(raw_key, wire)
            _move_cache.set(norm_key, wire)
        return JSONResponse(content=wire)
    except Exception as exc:
        print(f"[ERROR] Stockfish analysis failed: {exc}")
        return JSONResponse(content=_error_wire("Error", f"**Erro** (análise falhou: {exc})"))


def _sse_line(payload: Dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@app.post("/best-move-stream")
async def best_move_stream(body: BestMoveRequest, request: Request):
    """
    Progressive Live SSE Streaming:
      - Emits fast 'partial' updates (~100ms, depth 10 -> 14 -> 17...) while Stockfish thinks
      - Emits complete 'final' payload with Stage 2 #2/#3, WDL, threat, motifs & opening
    """
    if not _check_auth(request, allow_direct_loopback=False):
        return JSONResponse(status_code=401, content=_error_wire("401", "**Acesso negado**"))

    global _ponder_task
    if _ponder_task and not _ponder_task.done():
        _ponder_task.cancel()

    fen = body.fen.strip()
    deep_mode = bool(body.deep_mode)
    multipv = 1 if deep_mode else max(1, min(5, body.multipv))

    board = parse_fen_gracefully(fen)
    if board is None:
        return StreamingResponse(
            iter([_sse_line({"type": "final", "data": _error_wire("N/A", "**Erro** (FEN inválida)")})]),
            media_type="text/event-stream",
        )
    if not board.is_valid():
        if board.status() == chess.STATUS_OPPOSITE_CHECK:
            board.turn = not board.turn
        if not board.is_valid():
            return StreamingResponse(
                iter([_sse_line({"type": "final", "data": _error_wire("N/A", "**Aguardando tabuleiro** (posição em transição)")})]),
                media_type="text/event-stream",
            )
    if board.is_game_over():
        return StreamingResponse(
            iter([_sse_line({"type": "final", "data": _error_wire("Fim", "**Fim de jogo** (partida já encerrada)")})]),
            media_type="text/event-stream",
        )

    board, rep_info = attach_history_to_board(board, body.recent_fens, body.moves_uci)
    norm_key = _make_cache_key(board.fen(), multipv, body.include_threat, deep_mode)

    async def event_gen():
        # Instant cache hit (e.g. from Ponder!)
        cached_norm = None if rep_info["has_full_history"] else _move_cache.get(norm_key)
        if cached_norm:
            out = dict(cached_norm)
            out["repetition_count"] = rep_info["repetition_count"]
            out["repetition_warning"] = rep_info["repetition_warning"]
            if body.prev_eval_cp is not None and out.get("eval_cp") is not None:
                out["opponent_mistake"] = detect_opponent_mistake(body.prev_eval_cp, out["eval_cp"], board.turn)
            if body.include_tactical_map:
                out["tactical_map"] = compute_tactical_map(board)
            yield _sse_line({"type": "final", "data": out})
            return

        # Syzygy 7-piece tablebase instant hit
        if USE_SYZYGY_TB and len(board.piece_map()) <= 7 and board.castling_rights == 0:
            wire_tb = await _compute_full_wire(board, multipv, body.include_threat, deep_mode, body.prev_eval_cp)
            wire_tb["repetition_count"] = rep_info["repetition_count"]
            wire_tb["repetition_warning"] = rep_info["repetition_warning"]
            if body.include_tactical_map:
                wire_tb["tactical_map"] = compute_tactical_map(board)
            yield _sse_line({"type": "final", "data": wire_tb})
            return

        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()

        def worker_stream():
            try:
                base_t = max(STOCKFISH_TIME_LIMIT, 2.0) if deep_mode else STOCKFISH_TIME_LIMIT
                adaptive_t = compute_adaptive_time(board, base_t)
                legal_count = board.legal_moves.count()
                effective_pv = max(1, min(multipv, legal_count))
                primary_t = adaptive_t if effective_pv == 1 else max(0.35, round(adaptive_t * 0.78, 2))

                last_emit_ts = 0.0
                last_emit_depth = 0
                best_primary_info = None

                with engine.analysis(board, chess.engine.Limit(time=primary_t), multipv=1) as analysis:
                    for info in analysis:
                        pv = info.get("pv")
                        if not pv or pv[0] not in board.legal_moves:
                            continue
                        best_primary_info = dict(info)
                        d = info.get("depth") or 0
                        now = time.monotonic()
                        if d >= 10 and (d >= last_emit_depth + 2 or (now - last_emit_ts) >= 0.16):
                            last_emit_ts = now
                            last_emit_depth = d
                            mv = pv[0]
                            ev_str, ev_cp, ev_bar = score_to_eval_data(info.get("score"))
                            pt_san = san_to_pt_br(board.san(mv))
                            from_sq = chess.square_name(mv.from_square)
                            to_sq = chess.square_name(mv.to_square)
                            partial = {
                                "uci": mv.uci(),
                                "from": from_sq,
                                "to": to_sq,
                                "pt_san": pt_san,
                                "eval": ev_str,
                                "eval_cp": ev_cp,
                                "eval_bar": ev_bar,
                                "depth": d,
                                "display": f"**{pt_san}** ({from_sq} → {to_sq} · refinando d{d}...)",
                                "candidates": [{"rank": 1, "uci": mv.uci(), "from": from_sq, "to": to_sq, "pt_san": pt_san, "eval": ev_str, "depth": d}],
                            }
                            loop.call_soon_threadsafe(q.put_nowait, ("partial", partial))

                # Stage 2: warm-TT alternatives + threat using already-hot Hash!
                merged: Dict[str, Dict[str, Any]] = {}
                if best_primary_info and best_primary_info.get("pv"):
                    mv0 = best_primary_info["pv"][0]
                    if mv0 in board.legal_moves:
                        merged[mv0.uci()] = best_primary_info

                if effective_pv > 1 and legal_count > 1:
                    alt_t = max(0.18, min(0.40, round(adaptive_t * 0.28, 2)))
                    alt_infos = engine.analyse(board, chess.engine.Limit(time=alt_t), multipv=effective_pv)
                    if isinstance(alt_infos, dict):
                        alt_infos = [alt_infos]
                    for inf in alt_infos:
                        pv = inf.get("pv") or []
                        if not pv or pv[0] not in board.legal_moves:
                            continue
                        u = pv[0].uci()
                        ex = merged.get(u)
                        if ex is None or (inf.get("depth") or 0) > (ex.get("depth") or 0):
                            merged[u] = inf

                ranked = sorted(
                    merged.values(),
                    key=lambda inf: (
                        _extract_rel_cp(inf, board.turn) if _extract_rel_cp(inf, board.turn) is not None else -999999,
                        inf.get("depth") or 0,
                    ),
                    reverse=True,
                )[:effective_pv]

                rel_cps = [_extract_rel_cp(inf, board.turn) for inf in ranked]
                gap = (rel_cps[0] - rel_cps[1]) if (len(rel_cps) >= 2 and rel_cps[0] is not None and rel_cps[1] is not None) else None
                best_rel = rel_cps[0] if rel_cps else None
                cands_out: List[Dict[str, Any]] = []
                for idx, inf in enumerate(ranked):
                    pvm = inf.get("pv") or []
                    if not pvm or pvm[0] not in board.legal_moves:
                        continue
                    mv = pvm[0]
                    sc = inf.get("score")
                    ev_str, ev_cp_w, bar_p = score_to_eval_data(sc)
                    san_en = board.san(mv)
                    pt_san = san_to_pt_br(san_en)
                    pv_pt, pv_uci = format_pv(board, pvm, max_plies=6)
                    motifs, meta = detect_gm_motifs(board, mv, sc, second_best_gap_cp=(gap if idx == 0 else None))
                    f_sq = chess.square_name(mv.from_square)
                    t_sq = chess.square_name(mv.to_square)
                    cands_out.append({
                        "rank": idx + 1, "uci": mv.uci(), "from": f_sq, "to": t_sq,
                        "san": san_en, "pt_san": pt_san, "eval": ev_str, "eval_cp": ev_cp_w,
                        "eval_bar": bar_p, "eval_diff": "" if idx == 0 else format_eval_diff(best_rel, rel_cps[idx]),
                        "depth": inf.get("depth"), "wdl": wdl_to_dict(inf.get("wdl"), board.turn),
                        "pv_pt": pv_pt, "pv_uci": pv_uci, "motifs": motifs,
                        "display": format_move_locally(pt_san, f_sq, t_sq, meta),
                    })

                threat = None
                if body.include_threat and cands_out and legal_count > 1:
                    threat = _compute_opponent_threat_sync(engine, board, best_rel, max(0.08, min(0.18, adaptive_t * 0.16)))

                loop.call_soon_threadsafe(q.put_nowait, ("done", (cands_out, threat, gap is not None and gap >= 150)))
            except Exception as exc:
                loop.call_soon_threadsafe(q.put_nowait, ("error", str(exc)))

        phase = detect_game_phase(board)
        opening_task = (
            asyncio.to_thread(query_masters_opening, board, 0.7)
            if USE_MASTERS_BOOK and phase == "Abertura"
            else None
        )

        async with _engine_lock:
            if engine is None:
                await asyncio.to_thread(start_engine)
            if engine is None:
                yield _sse_line({"type": "final", "data": _error_wire("N/A", "**Erro** (Stockfish não disponível)")})
                return

            worker_fut = asyncio.to_thread(worker_stream)
            worker_task = asyncio.ensure_future(worker_fut)

            final_tuple = None
            err_msg = None
            while True:
                kind, payload = await q.get()
                if kind == "partial":
                    yield _sse_line({"type": "partial", "data": payload})
                elif kind == "done":
                    final_tuple = payload
                    break
                elif kind == "error":
                    err_msg = payload
                    break
            await worker_task

        if err_msg:
            if "died" in err_msg.lower() or "dead" in err_msg.lower():
                async with _engine_lock:
                    await asyncio.to_thread(start_engine)
            yield _sse_line({"type": "final", "data": _error_wire("Error", f"**Erro** ({err_msg})")})
            return

        cands_out, threat, is_only = final_tuple
        opening = (await opening_task) if opening_task is not None else detect_opening(board)
        if not cands_out:
            yield _sse_line({"type": "final", "data": _error_wire("N/A", "**Sem lances legais**")})
            return

        top = cands_out[0]
        mistake = detect_opponent_mistake(body.prev_eval_cp, top.get("eval_cp"), board.turn)
        coach_local = build_local_coach_explanation(
            pt_san=top["pt_san"], motifs=top["motifs"], pv_pt=top["pv_pt"],
            threat=threat, eval_str=top["eval"], opening=opening, tb_summary="", mistake=mistake,
        )
        wire = {
            "uci": top["uci"], "from": top["from"], "to": top["to"],
            "from_sq": top["from"], "to_sq": top["to"],
            "eval": top["eval"], "eval_str": top["eval"], "eval_cp": top.get("eval_cp"),
            "eval_bar": top["eval_bar"], "depth": top["depth"], "display": top["display"],
            "coach": coach_local, "ai_available": _has_ai_key(),
            "motifs": top["motifs"], "pv_pt": top["pv_pt"], "pv_uci": top.get("pv_uci", []),
            "wdl": top["wdl"], "candidates": cands_out, "threat": threat,
            "opponent_mistake": mistake, "opening": opening, "phase": phase,
            "only_move": is_only, "tablebase": False, "tb_summary": "",
            "deep_mode": deep_mode, "ponder_hit": False,
            "repetition_count": rep_info["repetition_count"],
            "repetition_warning": rep_info["repetition_warning"],
            "turn": "w" if board.turn == chess.WHITE else "b",
        }
        if body.include_tactical_map:
            wire["tactical_map"] = compute_tactical_map(board)
        if not rep_info["has_full_history"]:
            _move_cache.set(norm_key, wire)
        yield _sse_line({"type": "final", "data": wire})

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/tactical-map")
async def tactical_map_endpoint(body: TacticalMapRequest, request: Request):
    if not _check_auth(request, allow_direct_loopback=True):
        return JSONResponse(status_code=401, content={"status": "error"})
    board = parse_fen_gracefully(body.fen)
    if board is None or not board.is_valid():
        return JSONResponse(status_code=400, content={"status": "error", "message": "FEN inválida."})
    return JSONResponse(content={"status": "ok", "tactical_map": compute_tactical_map(board)})


@app.get("/import-games")
async def import_games_endpoint(request: Request, platform: str = "chesscom", username: str = "", limit: int = 10):
    if not _check_auth(request, allow_direct_loopback=True):
        return JSONResponse(status_code=401, content={"status": "error", "message": "Token inválido."})
    try:
        games = await asyncio.to_thread(fetch_public_games, platform, username, limit)
        return JSONResponse(content={"status": "ok", "games": games})
    except ValueError as ve:
        return JSONResponse(status_code=400, content={"status": "error", "message": str(ve)})
    except Exception as exc:
        return JSONResponse(status_code=502, content={"status": "error", "message": f"Não foi possível buscar partidas: {exc}"})


def _play_bot_move_sync(
    eng: chess.engine.SimpleEngine,
    board: chess.Board,
    elo: int,
    time_limit: float,
    player_prev_fen: Optional[str],
    player_move_uci: Optional[str],
) -> Dict[str, Any]:
    coach_alert = None
    # Live Coach: quickly evaluate if the player's last move was a mistake/blunder
    if player_prev_fen and player_move_uci:
        prev_b = parse_fen_gracefully(player_prev_fen)
        if prev_b and prev_b.is_valid() and not prev_b.is_game_over():
            try:
                info_before = eng.analyse(prev_b, chess.engine.Limit(time=0.12))
                _, cp_before, _ = score_to_eval_data(info_before.get("score"))
                pv_before = info_before.get("pv") or []
                best_uci = pv_before[0].uci() if pv_before else ""
                best_pt = san_to_pt_br(prev_b.san(pv_before[0])) if (pv_before and pv_before[0] in prev_b.legal_moves) else ""

                info_after = eng.analyse(board, chess.engine.Limit(time=0.12))
                _, cp_after, _ = score_to_eval_data(info_after.get("score"))

                win_before = _win_pct_from_cp(cp_before, prev_b.turn)
                win_after = _win_pct_from_cp(cp_after, prev_b.turn)
                win_loss = max(0.0, win_before - win_after)
                cls, sym, acc = _classify_move(player_move_uci, best_uci, win_loss)
                if cls in ("inaccuracy", "mistake", "blunder"):
                    label = {"inaccuracy": "Imprecisão (?!)", "mistake": "Erro (?)", "blunder": "Capivara (??)"}[cls]
                    coach_alert = {
                        "classification": cls,
                        "symbol": sym,
                        "best_uci": best_uci,
                        "best_pt": best_pt,
                        "message": f"{label}! Melhor opção era {best_pt}. Você pode usar Voltar (Takeback) para tentar de novo.",
                    }
            except Exception:
                coach_alert = None

    # Configure calibrated ELO strength, play bot move, then ALWAYS restore full analysis strength!
    use_limit_strength = "UCI_LimitStrength" in eng.options and "UCI_Elo" in eng.options
    try:
        if use_limit_strength and elo >= 1320:
            elo_opt = eng.options["UCI_Elo"]
            clamped_elo = max(elo_opt.min or 1320, min(elo_opt.max or 3190, elo))
            eng.configure({"UCI_LimitStrength": True, "UCI_Elo": clamped_elo})
        elif "Skill Level" in eng.options:
            # Map 800..1319 to Skill Level 0..8
            skill = max(0, min(20, int(round((elo - 800) / 110.0))))
            if use_limit_strength:
                eng.configure({"UCI_LimitStrength": False})
            eng.configure({"Skill Level": skill})

        res = eng.play(board, chess.engine.Limit(time=time_limit), info=chess.engine.INFO_SCORE)
    finally:
        restore: Dict[str, Any] = {}
        if use_limit_strength:
            restore["UCI_LimitStrength"] = False
        if "Skill Level" in eng.options:
            restore["Skill Level"] = STOCKFISH_SKILL_LEVEL
        if restore:
            eng.configure(restore)

    mv = res.move
    if mv is None:
        return {"status": "game_over", "coach_alert": coach_alert}

    san_en = board.san(mv)
    pt_san = san_to_pt_br(san_en)
    from_sq = chess.square_name(mv.from_square)
    to_sq = chess.square_name(mv.to_square)
    is_capture = board.is_capture(mv)
    board.push(mv)
    ev_str, ev_cp, ev_bar = score_to_eval_data(res.info.get("score") if res.info else None)

    return {
        "status": "ok",
        "uci": mv.uci(),
        "from": from_sq,
        "to": to_sq,
        "san": san_en,
        "pt_san": pt_san,
        "fen_after": board.fen(),
        "is_capture": is_capture,
        "is_check": board.is_check(),
        "is_game_over": board.is_game_over(),
        "result": board.result() if board.is_game_over() else "*",
        "eval": ev_str,
        "eval_bar": ev_bar,
        "coach_alert": coach_alert,
    }


@app.post("/bot-move")
async def bot_move_endpoint(body: BotMoveRequest, request: Request):
    """Play a calibrated-ELO Stockfish move for the /estudo Practice vs Bot mode."""
    if not _check_auth(request, allow_direct_loopback=True):
        return JSONResponse(status_code=401, content={"status": "error", "message": "Token inválido."})

    board = parse_fen_gracefully(body.fen)
    if board is None or not board.is_valid():
        return JSONResponse(status_code=400, content={"status": "error", "message": "FEN inválida."})
    if board.is_game_over():
        return JSONResponse(content={"status": "game_over", "result": board.result()})

    async with _engine_lock:
        if engine is None:
            await asyncio.to_thread(start_engine)
        if engine is None:
            return JSONResponse(status_code=503, content={"status": "error", "message": "Stockfish não disponível."})
        try:
            out = await asyncio.to_thread(
                _play_bot_move_sync,
                engine,
                board,
                body.elo,
                body.time_limit,
                body.player_prev_fen,
                body.player_move_uci,
            )
        except Exception as exc:
            return JSONResponse(status_code=500, content={"status": "error", "message": str(exc)})

    return JSONResponse(content=out)


@app.post("/export-annotated-pgn")
async def export_annotated_pgn_endpoint(body: ExportPgnRequest, request: Request):
    """Build a standard annotated PGN string from reviewed plies."""
    if not _check_auth(request, allow_direct_loopback=True):
        return JSONResponse(status_code=401, content={"status": "error"})

    h = body.headers or {}
    lines = [
        f'[Event "{h.get("event", "Revisão Chess Pro Assistant")}"]',
        f'[White "{h.get("white", "Brancas")}"]',
        f'[Black "{h.get("black", "Pretas")}"]',
        f'[Result "{h.get("result", "*")}"]',
        "",
    ]

    tokens: List[str] = []
    nag_map = {"inaccuracy": "?!", "mistake": "?", "blunder": "??"}
    for p in body.plies:
        ply = int(p.get("ply", 0))
        if ply <= 0:
            continue
        san = p.get("san") or p.get("pt_san") or ""
        if not san:
            continue
        if p.get("color") == "w":
            tokens.append(f"{p.get('move_number', (ply + 1) // 2)}.")
        sym = nag_map.get(p.get("classification", ""), "")
        tokens.append(f"{san}{sym}")
        notes: List[str] = []
        if p.get("eval"):
            notes.append(f"eval {p['eval']}")
        if sym and p.get("best_before_pt"):
            notes.append(f"Melhor: {p['best_before_pt']}")
        if notes:
            tokens.append("{" + " | ".join(notes) + "}")

    tokens.append(h.get("result", "*"))
    lines.append(" ".join(tokens))
    return PlainTextResponse("\n".join(lines), media_type="application/x-chess-pgn")


class ParsePgnRequest(BaseModel):
    pgn: str = Field(..., description="PGN text or move list")


class ReviewGameRequest(BaseModel):
    pgn: str = Field(..., description="PGN text or move list to review move-by-move")
    time_per_move: float = Field(0.12, ge=0.05, le=0.5, description="Seconds per ply for fast game review")


def _parse_pgn_game(pgn_text: str) -> Tuple[Optional[chess.pgn.Game], Optional[str]]:
    text = (pgn_text or "").strip()
    if not text:
        return None, "PGN vazio."
    try:
        game = chess.pgn.read_game(io.StringIO(text))
    except Exception as exc:
        return None, f"Falha ao ler PGN: {exc}"
    if game is None:
        return None, "Não foi possível interpretar o PGN."
    return game, None


def _win_pct_from_cp(cp_white: Optional[int], color: chess.Color) -> float:
    if cp_white is None:
        return 50.0
    cp = cp_white if color == chess.WHITE else -cp_white
    clamped = max(-2000, min(2000, cp))
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * clamped)) - 1.0)


def _classify_move(played_uci: str, best_uci: str, win_loss: float) -> Tuple[str, str, float]:
    acc = max(0.0, min(100.0, 103.1668 * math.exp(-0.04354 * max(0.0, win_loss)) - 3.1669))
    if played_uci == best_uci or win_loss <= 1.5:
        return "best", "★", round(max(acc, 97.0), 1)
    if win_loss <= 4.5:
        return "good", "✓", round(acc, 1)
    if win_loss <= 10.0:
        return "inaccuracy", "?!", round(acc, 1)
    if win_loss <= 20.0:
        return "mistake", "?", round(acc, 1)
    return "blunder", "??", round(acc, 1)


@app.post("/parse-pgn")
async def parse_pgn_endpoint(body: ParsePgnRequest, request: Request):
    """Parse a PGN string into navigable plies (PT-BR SAN, UCI, FEN per ply, headers)."""
    if not _check_auth(request, allow_direct_loopback=True):
        return JSONResponse(status_code=401, content={"status": "error", "message": "Token inválido."})

    game, err = _parse_pgn_game(body.pgn)
    if err or game is None:
        return JSONResponse(status_code=400, content={"status": "error", "message": err or "PGN inválido."})

    board = game.board()
    initial_fen = board.fen()
    moves_out: List[Dict[str, Any]] = []

    for ply_idx, mv in enumerate(game.mainline_moves(), start=1):
        if mv not in board.legal_moves:
            break
        mover_color = "w" if board.turn == chess.WHITE else "b"
        move_num = board.fullmove_number
        san_en = board.san(mv)
        pt_san = san_to_pt_br(san_en)
        board.push(mv)
        moves_out.append(
            {
                "ply": ply_idx,
                "move_number": move_num,
                "color": mover_color,
                "san": san_en,
                "pt_san": pt_san,
                "uci": mv.uci(),
                "from": chess.square_name(mv.from_square),
                "to": chess.square_name(mv.to_square),
                "fen": board.fen(),
            }
        )
        if ply_idx >= 240:
            break

    return JSONResponse(
        content={
            "status": "ok",
            "headers": {
                "white": game.headers.get("White", "Brancas"),
                "black": game.headers.get("Black", "Pretas"),
                "event": game.headers.get("Event", "Estudo Local"),
                "result": game.headers.get("Result", "*"),
                "date": game.headers.get("Date", ""),
            },
            "initial_fen": initial_fen,
            "moves": moves_out,
        }
    )


def _review_game_sync(
    eng: chess.engine.SimpleEngine,
    game: chess.pgn.Game,
    time_per_move: float,
) -> Dict[str, Any]:
    board = game.board()
    limit = chess.engine.Limit(time=time_per_move)

    # Evaluate initial position
    init_info = eng.analyse(board, limit)
    prev_eval_str, prev_cp, prev_bar = score_to_eval_data(init_info.get("score"))
    prev_pv = init_info.get("pv") or []
    prev_best_uci = prev_pv[0].uci() if prev_pv else ""
    prev_best_pt = san_to_pt_br(board.san(prev_pv[0])) if (prev_pv and prev_pv[0] in board.legal_moves) else ""

    plies_out: List[Dict[str, Any]] = [
        {
            "ply": 0,
            "move_number": 0,
            "color": "w",
            "pt_san": "Início",
            "uci": "",
            "from": "",
            "to": "",
            "fen": board.fen(),
            "eval": prev_eval_str,
            "eval_cp": prev_cp,
            "eval_bar": prev_bar,
            "best_uci": prev_best_uci,
            "best_pt_san": prev_best_pt,
            "classification": "book",
            "symbol": "",
            "accuracy": None,
        }
    ]

    acc_by_color: Dict[str, List[float]] = {"w": [], "b": []}
    counts = {
        "w": {"best": 0, "good": 0, "inaccuracy": 0, "mistake": 0, "blunder": 0},
        "b": {"best": 0, "good": 0, "inaccuracy": 0, "mistake": 0, "blunder": 0},
    }

    for ply_idx, mv in enumerate(game.mainline_moves(), start=1):
        if ply_idx > 140 or mv not in board.legal_moves:
            break

        mover = board.turn
        mover_key = "w" if mover == chess.WHITE else "b"
        move_num = board.fullmove_number
        san_en = board.san(mv)
        pt_san = san_to_pt_br(san_en)
        played_uci = mv.uci()

        win_before = _win_pct_from_cp(prev_cp, mover)
        expected_best_uci = prev_best_uci
        expected_best_pt = prev_best_pt

        board.push(mv)

        if board.is_game_over():
            if board.is_checkmate():
                curr_cp = 9999 if mover == chess.WHITE else -9999
                curr_eval_str = "M0" if mover == chess.WHITE else "-M0"
                curr_bar = 99.0 if mover == chess.WHITE else 1.0
            else:
                curr_cp = 0
                curr_eval_str = "0.0"
                curr_bar = 50.0
            next_best_uci = ""
            next_best_pt = ""
        else:
            info = eng.analyse(board, limit)
            curr_eval_str, curr_cp, curr_bar = score_to_eval_data(info.get("score"))
            pv = info.get("pv") or []
            next_best_uci = pv[0].uci() if pv else ""
            next_best_pt = san_to_pt_br(board.san(pv[0])) if (pv and pv[0] in board.legal_moves) else ""

        win_after = _win_pct_from_cp(curr_cp, mover)
        win_loss = max(0.0, win_before - win_after)
        cls, sym, acc = _classify_move(played_uci, expected_best_uci, win_loss)

        acc_by_color[mover_key].append(acc)
        counts[mover_key][cls] += 1

        plies_out.append(
            {
                "ply": ply_idx,
                "move_number": move_num,
                "color": mover_key,
                "san": san_en,
                "pt_san": pt_san,
                "uci": played_uci,
                "from": chess.square_name(mv.from_square),
                "to": chess.square_name(mv.to_square),
                "fen": board.fen(),
                "eval": curr_eval_str,
                "eval_cp": curr_cp,
                "eval_bar": curr_bar,
                "best_before_uci": expected_best_uci,
                "best_before_pt": expected_best_pt,
                "best_uci": next_best_uci,
                "best_pt_san": next_best_pt,
                "classification": cls,
                "symbol": sym,
                "accuracy": acc,
            }
        )

        prev_cp = curr_cp
        prev_best_uci = next_best_uci
        prev_best_pt = next_best_pt

    w_acc = round(sum(acc_by_color["w"]) / len(acc_by_color["w"]), 1) if acc_by_color["w"] else 0.0
    b_acc = round(sum(acc_by_color["b"]) / len(acc_by_color["b"]), 1) if acc_by_color["b"] else 0.0

    return {
        "status": "ok",
        "headers": {
            "white": game.headers.get("White", "Brancas"),
            "black": game.headers.get("Black", "Pretas"),
            "event": game.headers.get("Event", "Revisão de Partida"),
            "result": game.headers.get("Result", "*"),
        },
        "white_accuracy": w_acc,
        "black_accuracy": b_acc,
        "summary": counts,
        "plies": plies_out,
    }


@app.post("/review-game")
async def review_game_endpoint(body: ReviewGameRequest, request: Request):
    """Run a full move-by-move Stockfish review of a PGN with accuracy % and eval graph data."""
    if not _check_auth(request, allow_direct_loopback=True):
        return JSONResponse(status_code=401, content={"status": "error", "message": "Token inválido."})

    global _ponder_task
    if _ponder_task and not _ponder_task.done():
        _ponder_task.cancel()

    game, err = _parse_pgn_game(body.pgn)
    if err or game is None:
        return JSONResponse(status_code=400, content={"status": "error", "message": err or "PGN inválido."})

    async with _engine_lock:
        if engine is None:
            await asyncio.to_thread(start_engine)
        if engine is None:
            return JSONResponse(status_code=503, content={"status": "error", "message": "Stockfish não disponível."})
        try:
            report = await asyncio.to_thread(_review_game_sync, engine, game, body.time_per_move)
        except Exception as exc:
            return JSONResponse(status_code=500, content={"status": "error", "message": f"Falha na revisão: {exc}"})

    return JSONResponse(content=report)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=HOST, port=PORT, reload=True)
