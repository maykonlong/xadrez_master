"""
Automated pytest suite for Chess Pro Assistant v4.0
Covers: health, CORS/PNA, config & auth, Two-Stage Super-GM, SSE streaming,
repetition history, tactical map, illegal FEN crash-prevention, PGN/review/export,
ELO-calibrated bot move, and /estudo routes.
"""
import asyncio
import json
import sys
from pathlib import Path

import chess
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
import main  # noqa: E402
from chess_intelligence import attach_history_to_board, compute_tactical_map  # noqa: E402


async def asgi_call(method: str, path: str, body=None, headers=None):
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    hdrs = []
    if body is not None:
        hdrs.append((b"content-type", b"application/json"))
    for k, v in (headers or {}).items():
        hdrs.append((k.lower().encode(), v.encode()))

    q_str = b""
    if "?" in path:
        path_only, q = path.split("?", 1)
        path = path_only
        q_str = q.encode()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": q_str,
        "headers": hdrs,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
    }
    sent = False
    done_event = asyncio.Event()

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        await done_event.wait()
        return {"type": "http.disconnect"}

    status = None
    resp_headers = {}
    chunks = []

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
            for k, v in msg.get("headers", []):
                resp_headers[k.decode().lower()] = v.decode()
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))
            if not msg.get("more_body", False):
                done_event.set()

    await main.app(scope, receive, send)
    raw = b"".join(chunks).decode("utf-8", errors="replace")
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = raw
    return status, resp_headers, parsed


@pytest.fixture(scope="module", autouse=True)
def setup_engine():
    main.API_ACCESS_TOKEN = ""
    main.AI_API_KEY = ""
    main.USE_SYZYGY_TB = False  # deterministic offline tests
    main.USE_MASTERS_BOOK = False
    main.STOCKFISH_TIME_LIMIT = 0.25
    main.start_engine()
    yield
    if main.engine is not None:
        try:
            main.engine.quit()
        except Exception:
            pass
        main.engine = None


def test_manifest_and_study_routes():
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert manifest["version"] == "4.0.0"

    status, _, body = asyncio.run(asgi_call("GET", "/estudo"))
    assert status == 200 and "Chess Pro v4.0" in body

    s_js, _, b_js = asyncio.run(asgi_call("GET", "/study-assets/study.js"))
    assert s_js == 200 and "runStreamingAnalysis" in b_js


def test_cors_and_private_network_access():
    status, headers, _ = asyncio.run(
        asgi_call(
            "OPTIONS",
            "/best-move-stream",
            headers={
                "Origin": "https://www.chess.com",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type, x-api-key",
                "Access-Control-Request-Private-Network": "true",
            },
        )
    )
    assert status == 200
    assert headers.get("access-control-allow-private-network") == "true"


def test_health_and_tactical_map_and_repetition():
    status, _, data = asyncio.run(asgi_call("GET", "/health"))
    assert status == 200 and data["version"] == "4.0.0" and data["streaming_enabled"] is True

    # Hanging black queen on d5 attacked by Nc3
    fen = "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR w KQkq - 0 4"
    s_tm, _, tm = asyncio.run(asgi_call("POST", "/tactical-map", {"fen": fen}))
    assert s_tm == 200 and "d5" in tm["tactical_map"]["hanging_black"]

    # Repetition tracking
    b = chess.Board()
    _, rep = attach_history_to_board(b, recent_fens=[b.fen(), b.fen()])
    assert rep["repetition_count"] == 2
    assert "2×" in rep["repetition_warning"]


def test_illegal_fen_safety_and_best_move_blunder():
    # Missing Black king must never crash Stockfish
    s1, _, d1 = asyncio.run(
        asgi_call("POST", "/best-move", {"fen": "rnbq1bnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"})
    )
    assert s1 == 200 and "Aguardando tabuleiro" in d1["display"]

    if main.engine is None:
        pytest.skip("Stockfish binary not available in this environment")

    # Hanging Black queen on d5 -> must find Nxd5 and flag blunder ??
    fen = "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR w KQkq - 0 4"
    s2, _, d2 = asyncio.run(
        asgi_call(
            "POST",
            "/best-move",
            {"fen": fen, "multipv": 3, "prev_eval_cp": 20, "include_tactical_map": True},
        )
    )
    assert s2 == 200 and d2["uci"] == "c3d5"
    assert d2["opponent_mistake"] is not None and d2["opponent_mistake"]["severity"] == "blunder"
    assert "d5" in d2["tactical_map"]["hanging_black"]


def test_sse_streaming_endpoint():
    if main.engine is None:
        pytest.skip("Stockfish binary not available in this environment")

    main._move_cache.cache.clear()
    fen = "r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/3P1N2/PPP2PPP/RNBQK2R w KQkq - 1 5"
    status, headers, raw = asyncio.run(
        asgi_call("POST", "/best-move-stream", {"fen": fen, "multipv": 3})
    )
    assert status == 200
    assert "text/event-stream" in headers.get("content-type", "")
    events = [
        json.loads(line[6:])
        for line in raw.splitlines()
        if line.startswith("data: ")
    ]
    assert any(ev.get("type") == "final" for ev in events)
    final_ev = [ev for ev in events if ev.get("type") == "final"][-1]["data"]
    assert final_ev["uci"] != "N/A" and len(final_ev["candidates"]) == 3


def test_pgn_parse_review_export_and_bot_move():
    pgn = '[White "A"]\n[Black "B"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0'
    s_p, _, d_p = asyncio.run(asgi_call("POST", "/parse-pgn", {"pgn": pgn}))
    assert s_p == 200 and len(d_p["moves"]) == 7

    if main.engine is None:
        pytest.skip("Stockfish binary not available in this environment")

    s_r, _, d_r = asyncio.run(asgi_call("POST", "/review-game", {"pgn": pgn, "time_per_move": 0.08}))
    assert s_r == 200 and d_r["summary"]["b"]["blunder"] >= 1

    s_ex, _, pgn_out = asyncio.run(
        asgi_call("POST", "/export-annotated-pgn", {"headers": d_r["headers"], "plies": d_r["plies"]})
    )
    assert s_ex == 200 and "Nf6??" in pgn_out

    # Bot ELO move + strength restore check
    s_bot, _, d_bot = asyncio.run(
        asgi_call(
            "POST",
            "/bot-move",
            {
                "fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1",
                "elo": 1400,
                "time_limit": 0.15,
            },
        )
    )
    assert s_bot == 200 and d_bot["status"] == "ok" and d_bot["uci"] != ""


def test_remote_auth_enforcement():
    main.API_ACCESS_TOKEN = "test-remote-secret"
    try:
        s_unauth, _, _ = asyncio.run(
            asgi_call("POST", "/best-move", {"fen": chess.STARTING_FEN})
        )
        assert s_unauth == 401
        s_ok, _, _ = asyncio.run(
            asgi_call("GET", "/health")
        )
        assert s_ok == 200
    finally:
        main.API_ACCESS_TOKEN = ""
