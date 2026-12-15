"""
Chess Pro Assistant - FastAPI Backend Server
"""
import os
import asyncio
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional, Dict, Any
from collections import OrderedDict

from fastapi import FastAPI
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
    load_dotenv(ENV_PATH)
except Exception:
    pass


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
AI_BASE_URL: str = os.getenv("AI_BASE_URL", "https://api.deepseek.com/v1")
AI_API_KEY: str = os.getenv("AI_API_KEY", "")
AI_MODEL: str = os.getenv("AI_MODEL", "deepseek-chat")
HOST: str = os.getenv("HOST", "127.0.0.1")
PORT: int = int(os.getenv("PORT", "8000"))


# ---------------------------------------------------------------------------
# Global engine holder
# ---------------------------------------------------------------------------
engine: Optional[chess.engine.SimpleEngine] = None


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class BestMoveRequest(BaseModel):
    fen: str = Field(..., description="FEN string describing the position")
    site: str = Field(..., description="Site identifier, e.g., 'www.chess.com' or 'lichess.org'")


class BestMoveResponse(BaseModel):
    uci: str = Field(..., description="Full UCI notation of the move, e.g., 'd5f6'")
    from_sq: str = Field(..., description="From square, e.g., 'd5'")
    to_sq: str = Field(..., description="To square, e.g., 'f6'")
    eval_str: str = Field(..., description="AI evaluation, e.g., '+4.5' or 'M3'")
    display: str = Field(..., description="Formatted line for the frontend")

    # Short aliases expected by the browser extension (from/to/eval).
    @property
    def from_alias(self) -> str:
        return self.from_sq

    @property
    def to_alias(self) -> str:
        return self.to_sq

    @property
    def eval_alias(self) -> str:
        return self.eval_str

    def to_wire(self) -> Dict[str, str]:
        """Full JSON body, including the short aliases the extension reads."""
        return {
            "uci": self.uci,
            "from": self.from_sq,
            "to": self.to_sq,
            "from_sq": self.from_sq,
            "to_sq": self.to_sq,
            "eval": self.eval_str,
            "eval_str": self.eval_str,
            "display": self.display,
        }
# ---------------------------------------------------------------------------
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
            # Fill missing fields: castling, ep, halfmove, fullmove
            defaults = ["-", "-", "0", "1"]
            while len(parts) < 6:
                parts.append(defaults[len(parts) - 2])
            try:
                completed_fen = " ".join(parts[:6])
                return chess.Board(completed_fen)
            except ValueError:
                pass
        return None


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
        engine.configure({"Threads": 2, "Hash": 128})
        if 0 <= STOCKFISH_SKILL_LEVEL <= 20:
            engine.configure({"Skill Level": STOCKFISH_SKILL_LEVEL})
        print("[Backend] Stockfish engine initialized successfully.")
    except Exception as exc:
        print(f"[ERROR] Failed to initialize Stockfish: {exc}")
        engine = None


# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    global engine
    # Startup
    start_engine()

    try:
        yield
    finally:
        # Shutdown
        if engine is not None:
            try:
                await engine.destroy()
                print("[Backend] Stockfish engine stopped.")
            except Exception:
                pass
            finally:
                engine = None


# In-memory LRU cache for recently computed moves
# ---------------------------------------------------------------------------
class LRUCache:
    def __init__(self, max_size: int = 50):
        self.cache: OrderedDict[str, BestMoveResponse] = OrderedDict()
        self.max_size = max_size

    def get(self, key: str) -> Optional[BestMoveResponse]:
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        return None

    def set(self, key: str, value: BestMoveResponse):
        if key in self.cache:
            self.cache.move_to_end(key)
        self.cache[key] = value
        if len(self.cache) > self.max_size:
            self.cache.popitem(last=False)  # Remove oldest


_move_cache = LRUCache(max_size=50)


# ---------------------------------------------------------------------------
# Piece translation table
# ---------------------------------------------------------------------------
NOTATION_MAP = {
    "P": "Peão",
    "N": "Cavalo",
    "B": "Bispo",
    "R": "Torre",
    "Q": "Dama",
    "K": "Rei",
}


def translate_piece(symbol: str) -> str:
    """Convert piece symbol to Portuguese name."""
    return NOTATION_MAP.get(symbol, symbol)


# ---------------------------------------------------------------------------
# AI API client for OpenAI-compatible endpoints
# ---------------------------------------------------------------------------
async def call_ai_api(prompt: str) -> Optional[str]:
    """
    Call the OpenAI-compatible API to format the move.
    Returns the formatted string on success, None on failure.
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
            {"role": "system", "content": "You are a chess assistant that formats moves exactly as specified."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.0,
        "max_tokens": 80,
    }

    try:
        # The OpenAI client is synchronous; keep the event loop free so the
        # extension never hangs waiting for the AI. Timeouts/errors simply
        # fall back to the local formatter in the caller.
        response = await asyncio.to_thread(client.chat.completions.create, **payload)
        content = response.choices[0].message.content.strip()
        return content
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Fallback local formatter (pure Python, no API)
# ---------------------------------------------------------------------------
def format_move_locally(
    san_en: str,
    uci: str,
    from_sq: str,
    to_sq: str,
    piece_symbol: str,
    is_capture: bool,
    is_check: bool,
    is_checkmate: bool,
    is_stalemate: bool,
) -> str:
    """
    Generate the formatted display string locally without calling AI.
    Follows the exact pattern: **<Lance em PT-BR>** (<Peça> de <origem> para <destino><, captura><, xeque/xeque-mate>)
    """
    piece_name = translate_piece(piece_symbol)

    pt_br_map = {"K": "R", "Q": "D", "R": "T", "B": "B", "N": "C", "P": ""}

    # Convert SAN piece letter to PT-BR abbreviation if present
    pt_san = san_en
    if san_en and san_en[0] in pt_br_map:
        pt_san = pt_br_map[san_en[0]] + san_en[1:]

    # Build description parts
    parts = [f"{piece_name} de {from_sq} para {to_sq}"]

    if is_capture:
        # Replace "para" with "captura a peça em" in Portuguese
        desc = ", ".join(parts).replace(" para ", " captura a peça em ")
    else:
        desc = ", ".join(parts)

    if is_checkmate:
        desc += ", xeque-mate"
    elif is_check:
        desc += ", xeque"

    return f"**{pt_san}** ({desc})"


# ---------------------------------------------------------------------------
# Build AI prompt with few-shot examples
# ---------------------------------------------------------------------------
def build_ai_prompt(
    san_en: str,
    uci: str,
    from_sq: str,
    to_sq: str,
    piece_symbol: str,
    is_capture: bool,
    is_check: bool,
    is_checkmate: bool,
    is_stalemate: bool,
    eval_str: str,
) -> str:
    """
    Build a strict prompt for the AI with all metadata and few-shot examples.
    The AI must return exactly one line matching the required pattern.
    """
    piece_name = translate_piece(piece_symbol)

    check_text = "xeque-mate" if is_checkmate else ("xeque" if is_check else "")
    capture_text = "captura" if is_capture else "não captura"

    prompt = f"""Você é um assistente de xadrez que formata lances EXATAMENTE no padrão solicitado.

REGRAS OBRIGATÓRIAS:
1. Retorne APENAS UMA LINHA no formato:
   **<Lance em PT-BR>** (<Peça por extenso> de <origem> para <destino><, captura><, xeque/xeque-mate>)

2. Tabela de conversão de peças:
   K -> R (Rei)
   Q -> D (Dama)
   R -> T (Torre)
   B -> B (Bispo)
   N -> C (Cavalo)
   P -> (sem letra, apenas casa de destino para peão)

3. Exemplos (few-shot):
   - **Tfe1** (Torre de f1 para e1)
   - **Dxf7+** (Dama de h7 captura a dama em f7, xeque)
   - **Cf6+** (Cavalo de d5 para f6, xeque)
   - **axb3** (Peão de a2 captura o peão em b3)
   - **Ta8#** (Torre de a7 para a8, xeque-mate)

DADOS DO LANCE ATUAL:
- Lance SAN (inglês): {san_en}
- UCI: {uci}
- De: {from_sq}
- Para: {to_sq}
- Peça: {piece_symbol} ({piece_name})
- É captura? {capture_text}
- É xeque? {'sim' if is_check else 'não'}
- É xeque-mate? {'sim' if is_checkmate else 'não'}
- É afogamento? {'sim' if is_stalemate else 'não'}
- Avaliação da engine: {eval_str}

IMPORTANTE: Use temperature=0.0. Não adicione explicações, markdown extra ou texto além da linha formatada."""

    return prompt
# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(title="Chess Pro Assistant", version="1.0.0", lifespan=lifespan)

app.add_middleware(CORSMiddleware, allow_origins=["*"])


@app.get("/health")
async def health():
    """Return server health status."""
    return JSONResponse(content={"status": "ok", "engine": "stockfish", "engine_ready": engine is not None})


@app.get("/")
async def config_page():
    """Serve the simple one-click configuration page (config.html at project root)."""
    if CONFIG_HTML_PATH.is_file():
        return FileResponse(CONFIG_HTML_PATH, media_type="text/html")
    return JSONResponse(content={"status": "ok", "engine": "stockfish", "engine_ready": engine is not None})


class ConfigSaveRequest(BaseModel):
    ai_api_key: str = Field("", description="API key for the AI provider (optional)")
    ai_base_url: str = Field("", description="OpenAI-compatible base URL")
    ai_model: str = Field("", description="Model name")
    stockfish_path: str = Field("", description="Stockfish path (optional, auto-detected when empty)")
    stockfish_time_limit: float = Field(1.5, description="Seconds per analysis")
    stockfish_skill_level: int = Field(20, description="0-20, 20 is strongest")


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
        f"HOST={HOST}",
        f"PORT={PORT}",
        "",
    ]
    ENV_PATH.write_text("\n".join(lines), encoding="utf-8")


@app.get("/config")
async def get_config():
    """Return the current configuration (API key masked) for the config page."""
    masked = ("••••••••" + AI_API_KEY[-4:]) if AI_API_KEY and AI_API_KEY != "sua_chave_api_aqui" else ""
    return JSONResponse(content={
        "stockfish_path": STOCKFISH_PATH,
        "stockfish_time_limit": STOCKFISH_TIME_LIMIT,
        "stockfish_skill_level": STOCKFISH_SKILL_LEVEL,
        "ai_base_url": AI_BASE_URL,
        "ai_api_key_masked": masked,
        "ai_model": AI_MODEL,
        "engine_ready": engine is not None,
    })


@app.post("/config")
async def save_config(body: ConfigSaveRequest):
    """
    Save the configuration sent by config.html into backend/.env and apply it
    immediately (no restart needed). Empty fields are auto-filled: the AI key
    is optional (local fallback formatting is used without it) and the
    Stockfish path is auto-detected.
    """
    global STOCKFISH_PATH, STOCKFISH_TIME_LIMIT, STOCKFISH_SKILL_LEVEL
    global AI_BASE_URL, AI_API_KEY, AI_MODEL

    STOCKFISH_PATH = find_stockfish((body.stockfish_path or "").strip())
    STOCKFISH_TIME_LIMIT = body.stockfish_time_limit if body.stockfish_time_limit and body.stockfish_time_limit > 0 else 1.5
    try:
        STOCKFISH_SKILL_LEVEL = max(0, min(20, int(body.stockfish_skill_level)))
    except (TypeError, ValueError):
        STOCKFISH_SKILL_LEVEL = 20
    AI_BASE_URL = (body.ai_base_url or "").strip() or "https://api.deepseek.com/v1"
    AI_API_KEY = (body.ai_api_key or "").strip()
    AI_MODEL = (body.ai_model or "").strip() or "deepseek-chat"

    _write_env_file()
    _move_cache.cache.clear()
    start_engine()

    return JSONResponse(content={
        "status": "ok",
        "engine_ready": engine is not None,
        "stockfish_path": STOCKFISH_PATH,
        "message": "Configuracao salva em backend/.env e aplicada sem reiniciar.",
    })


@app.post("/best-move")
async def best_move(body: BestMoveRequest):
    """
    Accept JSON: {"fen": "...", "site": "..."}.
    Validate FEN, run Stockfish, format output via AI (with local fallback).
    """
    fen = body.fen
    site = body.site.lower()

    # Check cache first
    cache_key = f"{fen}:{site}"
    cached = _move_cache.get(cache_key)
    if cached:
        return JSONResponse(content=cached.to_wire())

    # Parse FEN gracefully
    board = parse_fen_gracefully(fen)
    if board is None:
        error_resp = BestMoveResponse(
            uci="N/A",
            from_sq="N/A",
            to_sq="N/A",
            eval_str="N/A",
            display="**Erro** (FEN inválida ou incompleta)"
        )
        return JSONResponse(content=error_resp.to_wire())

    # Check if game is over
    if board.is_game_over():
        error_resp = BestMoveResponse(
            uci="N/A",
            from_sq="N/A",
            to_sq="N/A",
            eval_str="Game over",
            display="**Fim de jogo** (partida já encerrada)"
        )
        return JSONResponse(content=error_resp.to_wire())

    # Ensure engine is available
    if engine is None:
        error_resp = BestMoveResponse(
            uci="N/A",
            from_sq="N/A",
            to_sq="N/A",
            eval_str="N/A",
            display="**Erro** (Stockfish não disponível)"
        )
        return JSONResponse(content=error_resp.to_wire())

    # Run Stockfish analysis
    limit = chess.engine.Limit(time=STOCKFISH_TIME_LIMIT)
    try:
        # Get best move
        result = engine.play(board, limit)
        best_move_obj = result.best_move
        if best_move_obj is None:
            error_resp = BestMoveResponse(
                uci="N/A",
                from_sq="N/A",
                to_sq="N/A",
                eval_str="N/A",
                display="**Sem lances legais**"
            )
            return JSONResponse(content=error_resp.to_wire())

        # Get evaluation from analysis
        info = engine.analyse(board, limit)
        score_obj = info.get("score")

        # Convert score to string
        eval_str = "N/A"
        if score_obj is not None:
            if score_obj.is_mate():
                mate_in = score_obj.mate()
                eval_str = f"M{mate_in}" if mate_in > 0 else f"M{mate_in}"
            else:
                cp = score_obj.score()
                if cp is not None:
                    eval_str = f"{cp / 100.0:+.1f}"

        # Extract move metadata
        uci = best_move_obj.uci()
        from_sq = chess.square_name(best_move_obj.from_square)
        to_sq = chess.square_name(best_move_obj.to_square)

        # Determine piece symbol
        piece = board.piece_at(best_move_obj.from_square)
        piece_symbol = piece.symbol().upper() if piece else "P"

        # Check capture
        is_capture = board.is_capture(best_move_obj)

        # Simulate the move to check check/checkmate/stalemate
        board.push(best_move_obj)
        is_check = board.is_check()
        is_checkmate = board.is_checkmate()
        is_stalemate = board.is_stalemate()
        board.pop()

        # Get SAN notation
        san_en = board.san(best_move_obj)

        # Format move using AI (with local fallback)
        prompt = build_ai_prompt(
            san_en=san_en,
            uci=uci,
            from_sq=from_sq,
            to_sq=to_sq,
            piece_symbol=piece_symbol,
            is_capture=is_capture,
            is_check=is_check,
            is_checkmate=is_checkmate,
            is_stalemate=is_stalemate,
            eval_str=eval_str,
        )

        display = await call_ai_api(prompt)
        if display is None:
            display = format_move_locally(
                san_en=san_en,
                uci=uci,
                from_sq=from_sq,
                to_sq=to_sq,
                piece_symbol=piece_symbol,
                is_capture=is_capture,
                is_check=is_check,
                is_checkmate=is_checkmate,
                is_stalemate=is_stalemate,
            )

        response = BestMoveResponse(
            uci=uci,
            from_sq=from_sq,
            to_sq=to_sq,
            eval_str=eval_str,
            display=display,
        )

        # Cache the result
        _move_cache.set(cache_key, response)

        return JSONResponse(content=response.to_wire())

    except Exception as exc:
        print(f"[ERROR] Stockfish analysis failed: {exc}")
        error_resp = BestMoveResponse(
            uci="N/A",
            from_sq="N/A",
            to_sq="N/A",
            eval_str="Error",
            display=f"**Erro** (análise falhou: {exc})"
        )
        return JSONResponse(content=error_resp.to_wire())


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=HOST, port=PORT, reload=True)
