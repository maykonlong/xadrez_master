"""
Chess Pro Assistant v2.1 - FastAPI Backend Server (Super-GM Edition)
Multi-core Stockfish 17.1 NNUE, MultiPV / Super-GM deep focus mode,
7-piece Syzygy Endgame Tablebase, ECO Opening Book, GM tactical/positional motifs,
WDL probabilities, opponent threat detection, AI Coach, and optional remote auth.
"""
import os
import hmac
import math
import time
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

from chess_intelligence import (
    PIECE_VALUES,
    detect_game_phase,
    detect_gm_motifs,
    detect_opening,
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


def auto_threads() -> int:
    """Choose optimal CPU thread count leaving headroom for the OS/browser."""
    cpus = os.cpu_count() or 4
    if cpus <= 4:
        return max(1, cpus - 1)
    return min(8, cpus - 2)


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
    """
    Locate the Stockfish binary without the user having to type any path.
    Order: explicit .env value -> project-bundled build -> common installs -> PATH.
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
STOCKFISH_SKILL_LEVEL: int = _parse_int_env("STOCKFISH_SKILL_LEVEL", 20, 0, 20)
STOCKFISH_THREADS: int = _parse_int_env("STOCKFISH_THREADS", 0, 0, 32)  # 0 = auto
STOCKFISH_HASH: int = _parse_int_env("STOCKFISH_HASH", 256, 16, 2048)
USE_SYZYGY_TB: bool = _parse_bool_env("USE_SYZYGY_TB", True)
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
# Global engine holder & lock
# ---------------------------------------------------------------------------
engine: Optional[chess.engine.SimpleEngine] = None
_engine_lock = asyncio.Lock()


def effective_threads() -> int:
    return STOCKFISH_THREADS if STOCKFISH_THREADS > 0 else auto_threads()


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------
class BestMoveRequest(BaseModel):
    fen: str = Field(..., description="FEN string describing the position")
    site: str = Field("study", description="Site identifier, e.g., 'www.chess.com', 'lichess.org', or 'study'")
    multipv: int = Field(3, ge=1, le=5, description="Number of top candidate moves to compute (1-5)")
    include_threat: bool = Field(True, description="Whether to compute the opponent's main threat")
    deep_mode: bool = Field(False, description="Super-GM maximum strength mode (100% CPU focus on #1 move)")


class ConfigSaveRequest(BaseModel):
    ai_api_key: str = Field("", description="API key for the AI provider (optional)")
    ai_base_url: str = Field("", description="OpenAI-compatible base URL")
    ai_model: str = Field("", description="Model name")
    stockfish_path: str = Field("", description="Stockfish path (optional, auto-detected when empty)")
    stockfish_time_limit: float = Field(1.5, description="Seconds per analysis")
    stockfish_skill_level: int = Field(20, description="0-20, 20 is strongest")
    stockfish_threads: int = Field(0, description="CPU threads (0 = auto)")
    stockfish_hash: int = Field(256, description="Transposition table Hash in MB (16-2048)")
    use_syzygy_tb: bool = Field(True, description="Enable 7-piece Syzygy endgame tablebase")
    auto_analyze: bool = Field(True, description="Auto-analyze board changes")
    only_my_turn: bool = Field(True, description="Only auto-analyze on player's own turn")
    auto_start_white: bool = Field(True, description="Auto-analyze move 1 when playing White")
    show_top3_arrows: bool = Field(True, description="Show Top 3 MultiPV arrows")
    show_threat_arrow: bool = Field(True, description="Show opponent threat alert & arrow")
    deep_mode_default: bool = Field(False, description="Enable Super-GM 100% #1 mode by default")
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
    """(Re)start the Stockfish engine using multi-core Threads, Hash, Skill Level, and WDL."""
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
        print(f"[Backend] Starting Stockfish at {STOCKFISH_PATH} (Threads={threads}, Hash={STOCKFISH_HASH}MB)...")
        engine = chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH)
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
    global engine
    ai_status = (
        f"configurada ({AI_MODEL} @ {AI_BASE_URL})"
        if (AI_API_KEY and AI_API_KEY != "sua_chave_api_aqui")
        else "modo local (sem chave)"
    )
    print(
        f"[Backend] Config carregada de backend/.env | IA: {ai_status} | "
        f"Threads={effective_threads()} Hash={STOCKFISH_HASH}MB Syzygy={USE_SYZYGY_TB}"
    )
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
    def __init__(self, max_size: int = 100):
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


_move_cache = LRUCache(max_size=100)


# ---------------------------------------------------------------------------
# Formatting, Score, Eval Bar & WDL helpers
# ---------------------------------------------------------------------------
def format_pv_pt(board: chess.Board, pv_moves: List[chess.Move], max_plies: int = 6) -> List[str]:
    """Convert the principal variation moves into PT-BR SAN list."""
    sim = board.copy(stack=False)
    out: List[str] = []
    for mv in pv_moves[:max_plies]:
        if mv not in sim.legal_moves:
            break
        out.append(san_to_pt_br(sim.san(mv)))
        sim.push(mv)
    return out


def score_to_eval_data(score_obj: Optional[chess.engine.PovScore]) -> Tuple[str, Optional[int], float]:
    """Convert PovScore to (eval_str, eval_cp_white, white_bar_pct)."""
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
    """Format centipawn loss of a candidate move compared to #1."""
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


def _compute_opponent_threat_sync(
    eng: chess.engine.SimpleEngine,
    board: chess.Board,
    base_cp_rel: Optional[int],
    threat_time: float,
) -> Optional[Dict[str, str]]:
    """Check what the opponent would play if the side-to-move passed (null-move threat check)."""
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
# Move Display & Coach Explanation (AI + deterministic GM local fallback)
# ---------------------------------------------------------------------------
def format_move_locally(pt_san: str, from_sq: str, to_sq: str, meta: Dict[str, Any]) -> str:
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
    opening: Optional[Dict[str, str]],
    tb_summary: str,
) -> str:
    """Generate a concise GM-level local explanation in PT-BR without requiring AI."""
    parts: List[str] = []
    if tb_summary:
        parts.append(f"Tablebase Syzygy (final perfeito): {tb_summary}.")
    elif motifs:
        parts.append(f"Ideia principal: {', '.join(motifs)}.")
    elif opening:
        parts.append(f"{opening['name']}: {opening['plan']}")
    else:
        parts.append(f"{pt_san} é o lance mais preciso (avaliação {eval_str}).")

    if len(pv_pt) >= 2:
        parts.append(f"Linha esperada: {' → '.join(pv_pt[:5])}.")

    if threat:
        parts.append(f"Neutraliza/responde à ameaça {threat['pt_san']}.")

    return " ".join(parts)


async def call_ai_coach(prompt: str) -> Optional[str]:
    """Call OpenAI-compatible API to produce a concise GM Coach explanation."""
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


def build_ai_coach_prompt(
    pt_san: str,
    from_sq: str,
    to_sq: str,
    eval_str: str,
    phase: str,
    opening: Optional[Dict[str, str]],
    motifs: List[str],
    pv_pt: List[str],
    candidates_summary: str,
    threat: Optional[Dict[str, str]],
    tb_summary: str,
) -> str:
    threat_line = threat["pt_san"] if threat else "nenhuma ameaça crítica imediata"
    motifs_line = ", ".join(motifs) if motifs else "melhora posicional"
    pv_line = " -> ".join(pv_pt) if pv_pt else pt_san
    opening_line = f"{opening['eco']} {opening['name']}" if opening else "fora do livro inicial"
    tb_line = f"\n- Tablebase Syzygy 7 peças: {tb_summary}" if tb_summary else ""
    return (
        f"Explique em PT-BR (máximo 2 frases objetivas, sem título nem tópicos) "
        f"por que {pt_san} ({from_sq}->{to_sq}) é o lance de nível GM nesta posição.\n"
        f"- Fase: {phase} | Abertura: {opening_line}\n"
        f"- Avaliação: {eval_str}{tb_line}\n"
        f"- Motivos detectados: {motifs_line}\n"
        f"- Linha principal esperada: {pv_line}\n"
        f"- Candidatos: {candidates_summary}\n"
        f"- Ameaça adversária: {threat_line}\n"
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
app = FastAPI(title="Chess Pro Assistant", version="2.1.0", lifespan=lifespan)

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
def _ux_payload() -> Dict[str, Any]:
    return {
        "auto_analyze": AUTO_ANALYZE,
        "only_my_turn": ONLY_MY_TURN,
        "auto_start_white": AUTO_START_WHITE,
        "show_top3_arrows": SHOW_TOP3_ARROWS,
        "show_threat_arrow": SHOW_THREAT_ARROW,
        "deep_mode_default": DEEP_MODE_DEFAULT,
        "config_updated_at": CONFIG_UPDATED_AT,
    }


@app.get("/health")
async def health():
    return JSONResponse(
        content={
            "status": "ok",
            "version": "2.2.0",
            "engine": "stockfish",
            "engine_ready": engine is not None,
            "threads": effective_threads(),
            "hash_mb": STOCKFISH_HASH,
            "syzygy_enabled": USE_SYZYGY_TB,
            "auth_required": bool(API_ACCESS_TOKEN),
            "ux": _ux_payload(),
        }
    )


@app.get("/")
async def config_page():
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
        f"STOCKFISH_THREADS={STOCKFISH_THREADS}",
        f"STOCKFISH_HASH={STOCKFISH_HASH}",
        f"USE_SYZYGY_TB={'true' if USE_SYZYGY_TB else 'false'}",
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

    masked_ai = ("••••••••" + AI_API_KEY[-4:]) if AI_API_KEY and AI_API_KEY != "sua_chave_api_aqui" else ""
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
    global STOCKFISH_THREADS, STOCKFISH_HASH, USE_SYZYGY_TB
    global AUTO_ANALYZE, ONLY_MY_TURN, AUTO_START_WHITE
    global SHOW_TOP3_ARROWS, SHOW_THREAT_ARROW, DEEP_MODE_DEFAULT, CONFIG_UPDATED_AT
    global AI_BASE_URL, AI_API_KEY, AI_MODEL, API_ACCESS_TOKEN

    STOCKFISH_PATH = find_stockfish((body.stockfish_path or "").strip())
    STOCKFISH_TIME_LIMIT = body.stockfish_time_limit if body.stockfish_time_limit and body.stockfish_time_limit > 0 else 1.5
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
        STOCKFISH_HASH = 256
    USE_SYZYGY_TB = bool(body.use_syzygy_tb)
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
    async with _engine_lock:
        await asyncio.to_thread(start_engine)

    masked_ai = ("••••••••" + AI_API_KEY[-4:]) if AI_API_KEY and AI_API_KEY != "sua_chave_api_aqui" else ""
    masked_token = ("••••••••" + API_ACCESS_TOKEN[-4:]) if API_ACCESS_TOKEN else ""
    return JSONResponse(
        content={
            "status": "ok",
            "engine_ready": engine is not None,
            "stockfish_path": STOCKFISH_PATH,
            "effective_threads": effective_threads(),
            "stockfish_hash": STOCKFISH_HASH,
            "use_syzygy_tb": USE_SYZYGY_TB,
            "ux": _ux_payload(),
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
        "opening": None,
        "phase": "",
        "only_move": False,
        "tablebase": False,
        "tb_summary": "",
        "turn": "w",
    }


def _analyse_position_sync(
    eng: chess.engine.SimpleEngine,
    board: chess.Board,
    time_limit: float,
    multipv: int,
    include_threat: bool,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, str]], bool]:
    """Run Stockfish MultiPV analysis + GM motifs + optional threat detection synchronously."""
    legal_count = board.legal_moves.count()
    effective_pv = max(1, min(multipv, legal_count))
    limit = chess.engine.Limit(time=time_limit)

    raw_infos = eng.analyse(board, limit, multipv=effective_pv)
    if isinstance(raw_infos, dict):
        raw_infos = [raw_infos]

    # Pre-extract relative centipawns so #1 knows gap to #2 (for "Lance único" detection)
    rel_cps: List[Optional[int]] = []
    for info in raw_infos:
        sc = info.get("score")
        cp_r: Optional[int] = None
        if sc is not None:
            rel_s = sc.pov(board.turn)
            if rel_s.is_mate():
                mv_m = rel_s.mate() or 0
                cp_r = (10000 - mv_m) if mv_m > 0 else (-10000 - mv_m)
            else:
                cp_r = rel_s.score()
        rel_cps.append(cp_r)

    second_best_gap: Optional[int] = None
    if len(rel_cps) >= 2 and rel_cps[0] is not None and rel_cps[1] is not None:
        second_best_gap = rel_cps[0] - rel_cps[1]

    candidates: List[Dict[str, Any]] = []
    best_cp_rel: Optional[int] = rel_cps[0] if rel_cps else None
    is_only_move = second_best_gap is not None and second_best_gap >= 150

    for idx, info in enumerate(raw_infos):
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
        pv_pt = format_pv_pt(board, pv_moves, max_plies=6)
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
                "motifs": motifs,
                "display": display_line,
            }
        )

    threat = None
    if include_threat and candidates:
        threat_time = max(0.08, min(0.22, time_limit * 0.2))
        threat = _compute_opponent_threat_sync(eng, board, best_cp_rel, threat_time)

    return candidates, threat, is_only_move


def _build_tablebase_candidates(board: chess.Board, tb_data: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], str, float]:
    """Convert Syzygy 7-piece tablebase response into our unified candidate format."""
    candidates: List[Dict[str, Any]] = []
    tb_cat = tb_data.get("category", "")
    is_white = board.turn == chess.WHITE

    if tb_cat in ("win", "cursed-win"):
        bar_pct = 96.0 if is_white else 4.0
        wdl = {"win": 100.0, "draw": 0.0, "loss": 0.0}
    elif tb_cat in ("loss", "blessed-loss"):
        bar_pct = 4.0 if is_white else 96.0
        wdl = {"win": 0.0, "draw": 0.0, "loss": 100.0}
    else:
        bar_pct = 50.0
        wdl = {"win": 0.0, "draw": 100.0, "loss": 0.0}

    for item in tb_data.get("moves", [])[:3]:
        mv = chess.Move.from_uci(item["uci"])
        motifs, meta = detect_gm_motifs(board, mv, None)
        motifs = ["Tablebase 7p"] + [m for m in motifs if m != "Tablebase 7p"]
        dtm = item.get("dtm")
        # Note: in Lichess API, move category is from the OPPONENT's perspective after the move
        m_cat = item.get("category", "")
        if dtm is not None:
            mate_moves = max(1, (abs(dtm) + 1) // 2)
            # If opponent is in loss after our move, we have mate!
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
                "eval_cp": None,
                "eval_bar": bar_pct,
                "eval_diff": "" if item["rank"] == 1 else eval_label,
                "depth": None,
                "wdl": wdl if item["rank"] == 1 else None,
                "pv_pt": [item["pt_san"]],
                "motifs": motifs[:4],
                "display": format_move_locally(item["pt_san"], item["from"], item["to"], meta),
            }
        )

    return candidates, tb_data.get("summary", "Tablebase Syzygy"), bar_pct


@app.post("/best-move")
async def best_move(body: BestMoveRequest, request: Request):
    """
    Validate FEN, check 7-piece Syzygy TB (when <=7 pieces), or run multi-core Stockfish
    (MultiPV or Super-GM deep_mode), plus opening recognition, GM motifs, threat check & Coach.
    """
    if not _check_auth(request, allow_direct_loopback=False):
        return JSONResponse(
            status_code=401,
            content=_error_wire("401", "**Acesso negado** (configure o Token de acesso na extensão)"),
        )

    fen = body.fen.strip()
    site = (body.site or "study").lower()
    deep_mode = bool(body.deep_mode)
    multipv = 1 if deep_mode else max(1, min(5, body.multipv))

    cache_key = f"{fen}:{site}:{multipv}:{body.include_threat}:{deep_mode}"
    cached = _move_cache.get(cache_key)
    if cached:
        return JSONResponse(content=cached)

    board = parse_fen_gracefully(fen)
    if board is None:
        return JSONResponse(content=_error_wire("N/A", "**Erro** (FEN inválida ou incompleta)"))

    # Prevent Stockfish 17.1 segfaults (exit code 3221225477) on illegal/transitional DOM boards
    if not board.is_valid():
        if board.status() == chess.STATUS_OPPOSITE_CHECK:
            board.turn = not board.turn
        if not board.is_valid():
            return JSONResponse(
                content=_error_wire("N/A", "**Aguardando tabuleiro** (posição em transição)")
            )

    normalized_cache_key = f"{board.fen()}:{site}:{multipv}:{body.include_threat}:{deep_mode}"
    cached_norm = _move_cache.get(normalized_cache_key)
    if cached_norm:
        return JSONResponse(content=cached_norm)

    if board.is_game_over():
        return JSONResponse(content=_error_wire("Fim", "**Fim de jogo** (partida já encerrada)"))

    opening = detect_opening(board)
    phase = detect_game_phase(board)
    used_tb = False
    tb_summary = ""
    is_only_move = False
    threat: Optional[Dict[str, str]] = None
    candidates: List[Dict[str, Any]] = []

    try:
        # 1) Exact 7-piece Syzygy Endgame Tablebase (mathematically unbeatable endgames!)
        if USE_SYZYGY_TB and len(board.piece_map()) <= 7 and board.castling_rights == 0:
            tb_data = await asyncio.to_thread(query_syzygy_tablebase, board, 1.5)
            if tb_data:
                candidates, tb_summary, _ = _build_tablebase_candidates(board, tb_data)
                used_tb = bool(candidates)

        # 2) Multi-core Stockfish 17.1 NNUE search
        if not candidates:
            search_time = max(STOCKFISH_TIME_LIMIT, 2.5) if deep_mode else STOCKFISH_TIME_LIMIT
            async with _engine_lock:
                if engine is None:
                    await asyncio.to_thread(start_engine)
                if engine is None:
                    return JSONResponse(content=_error_wire("N/A", "**Erro** (Stockfish não disponível)"))

                try:
                    candidates, threat, is_only_move = await asyncio.to_thread(
                        _analyse_position_sync,
                        engine,
                        board,
                        search_time,
                        multipv,
                        body.include_threat,
                    )
                except (chess.engine.EngineTerminatedError, chess.engine.EngineError, BrokenPipeError, OSError) as eng_exc:
                    print(f"[WARNING] Stockfish crashed ({eng_exc}); restarting engine and retrying once...")
                    await asyncio.to_thread(start_engine)
                    if engine is None:
                        return JSONResponse(content=_error_wire("N/A", "**Erro** (Stockfish não pôde ser reiniciado)"))
                    candidates, threat, is_only_move = await asyncio.to_thread(
                        _analyse_position_sync,
                        engine,
                        board,
                        search_time,
                        multipv,
                        body.include_threat,
                    )

        if not candidates:
            return JSONResponse(content=_error_wire("N/A", "**Sem lances legais**"))

        top = candidates[0]
        candidates_summary = ", ".join(
            f"#{c['rank']} {c['pt_san']} ({c['eval']})" for c in candidates
        )

        coach_prompt = build_ai_coach_prompt(
            pt_san=top["pt_san"],
            from_sq=top["from"],
            to_sq=top["to"],
            eval_str=top["eval"],
            phase=phase,
            opening=opening,
            motifs=top["motifs"],
            pv_pt=top["pv_pt"],
            candidates_summary=candidates_summary,
            threat=threat,
            tb_summary=tb_summary,
        )
        coach_text = await call_ai_coach(coach_prompt)
        if not coach_text:
            coach_text = build_local_coach_explanation(
                pt_san=top["pt_san"],
                motifs=top["motifs"],
                pv_pt=top["pv_pt"],
                threat=threat,
                eval_str=top["eval"],
                opening=opening,
                tb_summary=tb_summary,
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
            "opening": opening,
            "phase": phase,
            "only_move": is_only_move,
            "tablebase": used_tb,
            "tb_summary": tb_summary,
            "deep_mode": deep_mode,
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
