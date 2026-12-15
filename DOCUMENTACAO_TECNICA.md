# Documentação Técnica — Chess Pro Assistant

> Documento de referência técnica para desenvolvedores e IAs. Descreve a arquitetura completa, o fluxo de execução, cada componente, cada endpoint e decisões de design do projeto `xadrez_master`.

---

## 1. Visão geral

O **Chess Pro Assistant** é um sistema local de 3 camadas:

```
┌─────────────────────────────────────────────────────────────────┐
│ Navegador (Chess.com / Lichess.org)                              │
│  extension/content.js  →  lê DOM, gera FEN, desenha seta + card │
└──────────────────────────────┬──────────────────────────────────┘
                               │ POST http://127.0.0.1:8000/best-move
┌──────────────────────────────▼──────────────────────────────────┐
│ Backend (backend/main.py) — FastAPI + Uvicorn                    │
│  • recebe FEN → valida com python-chess                          │
│  • roda Stockfish (python-chess engine)                          │
│  • formata lance via IA (opcional) ou localmente                 │
│  • devolve JSON {uci, from, to, eval, display}                   │
└──────────────────────────────┬──────────────────────────────────┘
                               │ subprocess UCI
┌──────────────────────────────▼──────────────────────────────────┐
│ Stockfish (stockfish/stockfish/stockfish-windows-x86-64.exe)     │
│  • calcula a melhor jogada e a avaliação                         │
└──────────────────────────────────────────────────────────────────┘
```

**Tecnologias:**
- Backend: Python 3.13, FastAPI 0.115, Uvicorn 0.30.6, python-chess 1.999, openai 1.54, pydantic 2.8.2, python-dotenv 1.0.1
- Frontend: extensão Manifest V3 (content script + CSS), página `config.html` servida pelo backend
- Engine: Stockfish 17.1 (baixado em runtime pelo `iniciar.bat`)

**Porta:** 8000 (loopback `127.0.0.1`). Nada é exposto para a rede externa.

---

## 2. Estrutura de arquivos

| Arquivo | Papel |
|---------|-------|
| `iniciar.bat` | Instalador/lançador Windows (cmd). Instala deps, baixa Stockfish, sobe servidor em janela separada, espera `/health`, abre navegador. |
| `config.html` | SPA de configuração. Servida por `GET /`. Fala com `GET/POST /config`. Persiste também em `localStorage`. |
| `backend/main.py` | Aplicação FastAPI completa (config, engine, cache, endpoints, formatação IA/local). |
| `backend/requirements.txt` | Dependências pinadas. |
| `backend/.env.example` | Modelo de configuração. Copiado para `.env` pelo bat/página. |
| `backend/.env` | Config real (gerado em runtime). **Nunca commitar.** |
| `extension/manifest.json` | Manifest V3: content_scripts em `*.chess.com` e `lichess.org`, permissões `storage` + host para `127.0.0.1:8000` e `localhost:8000`. |
| `extension/content.js` | IIFE que faz parsing do DOM (Chess.com e Lichess), gera FEN, chama API, desenha seta SVG e card HTML. |
| `extension/styles.css` | Estilos do overlay (`#chess-pro-overlay`), card, badge de eval e camada SVG da seta. |
| `stockfish/**` | Binário e fontes do Stockfish. Baixado na 1ª execução. **Ignorado no Git.** |

---

## 3. Fluxo de execução ponta a ponta

### 3.1 Inicialização (`iniciar.bat`)
1. `cd /d "%~dp0"` — muda para a pasta do .bat (robusto contra cwd errado).
2. Checa `python --version` → erro → `:SEM_PYTHON` (pause).
3. `python -m pip install --user -r backend\requirements.txt` → erro → `:ERRO_PIP`.
4. Checa `python -c "from pydantic import BaseModel"` → erro → `:ERRO_PYDANTIC` (Smart App Control).
5. Se `backend\.env` não existe, copia `.env.example`.
6. Se `stockfish\stockfish\stockfish-windows-x86-64.exe` não existe:
   - `curl.exe -L --retry 5 -o stockfish\sf.zip <url github sf_17.1>`
   - `Expand-Archive` → descompacta
   - apaga o zip
7. Abre o servidor em **janela separada**: `start "..." /D "backend" cmd.exe /k python -m uvicorn main:app --host 127.0.0.1 --port 8000`
8. Loop de espera: `curl /health` a cada ~2s (`ping -n 3`), até 30 tentativas (~60s).
9. `start "" http://127.0.0.1:8000/` abre a página de configuração.
10. `pause` e `exit /b 0`.

> **Decisões importantes do .bat:**
> - Sem `venv`: o Smart App Control do Windows bloqueia `python.exe` copiado pelo venv. Usa-se `pip install --user`, que instala na user-site do Python já instalado.
> - Sem blocos `( ... )` com `goto` dentro: frágeis no cmd, especialmente com caminhos longos.
> - Sem `echo >>>`: o `>` é redirecionamento no cmd, mesmo dentro de `echo` — quebrava o script. Usa-se `echo - ...`.
> - `start /D` em vez de `cd /d "..." && ...` aninhado: o caminho contém `&` (pasta "C&M SOFTWARE"), que o `cmd` interpretaria como separador de comandos se não fosse citado corretamente. `/D` evita aspas aninhadas.
> - `ping -n 3 127.0.0.1` como delay: `timeout` falha quando stdin está redirecionado ("entrada inválida").

### 3.2 Startup do backend (`lifespan`)
- `start_engine()` é chamado no `lifespan` do FastAPI.
- Resolve o caminho via `find_stockfish(os.getenv("STOCKFISH_PATH", ""))`.
- Se encontrar arquivo: `engine = chess.engine.SimpleEngine.popen_uci(path)`, configura `Threads=2`, `Hash=128`, `Skill Level` (0-20).
- Se não encontrar: loga warning, `engine = None` (servidor sobe, mas `/best-move` retorna erro amigável).
- No shutdown: `await engine.destroy()`.

### 3.3 Análise de lance (`POST /best-move`)
1. Extensão envia `{fen, site}`.
2. Cache LRU (50 entradas, chave `fen:site`) → se hit, retorna direto.
3. `parse_fen_gracefully(fen)`:
   - Tenta `chess.Board(fen)`.
   - Se `ValueError` e houver ≥2 partes: preenche castling/ep/halfmove/fullmove faltantes com `["-", "-", "0", "1"]` e tenta de novo.
   - Falhou → resposta `display="**Erro** (FEN inválida ou incompleta)"`.
4. Se `board.is_game_over()` → `display="**Fim de jogo** (partida já encerrada)"`.
5. Se `engine is None` → `display="**Erro** (Stockfish não disponível)"`.
6. `engine.play(board, Limit(time=STOCKFISH_TIME_LIMIT))` → `best_move`.
7. `engine.analyse(board, limit)` → `info["score"]` → `eval_str` (`+1.2` ou `M3`/`M-3`).
8. Metadados: `uci`, `from_sq`, `to_sq`, `piece_symbol`, `is_capture` via `board.is_capture()`.
9. Push/pop simulando o lance para detectar `is_check`, `is_checkmate`, `is_stalemate`.
10. `san_en = board.san(move)` (SAN em inglês, ex. `Nf6+`).
11. Formatação:
    - Se há `AI_API_KEY` válida → `build_ai_prompt(...)` → `call_ai_api(prompt)` (síncrono via `asyncio.to_thread`, timeout 8s, `temperature=0.0`, `max_tokens=80`).
    - Se a IA retornar `None` (sem chave, timeout, erro) → `format_move_locally(...)` (puro Python).
12. Monta `BestMoveResponse`, salva no cache, retorna `to_wire()`.

### 3.4 A extensão no jogo
1. `content.js` (IIFE) detecta o site pelo hostname.
2. `initObserver()` espera o tabuleiro aparecer (retry 1,5s), injeta o card (`ensureCard()`), chama `/health` e instala `MutationObserver` no tabuleiro (childList + subtree + attributes `style`/`class`).
3. Qualquer mutação → `scheduleAnalyze()` (debounce 350ms) → `analyze(false)`.
4. `analyze()`:
   - Se já está analisando, retorna (lock `analyzing`).
   - `pos = parsePosition()` → `{fen, flipped}` ou `null`.
   - Se `!force` e `pos.fen === lastFenSent`, retorna (deduplicação).
   - `POST /best-move` com `{fen, site}`.
   - Se resposta tem `from`/`to` válidos: `drawArrow(from, to, flipped)` + texto do card (`mdBoldToHtml` converte `**` → `<strong>`) + badge de eval.
   - Senão: mostra `display` e remove a seta.
   - Erro de fetch: card "Servidor offline", ponto vermelho, remove seta.
5. Atalho de teclado: `Alt+X` (sem Ctrl/Meta) → `analyze(true)` forçado.
6. Botão "Forçar análise" → `analyze(true)`. Botão "Configurar" → `window.open(API + '/')`.

---


## 4. Endpoints da API

O servidor expõe os seguintes endpoints via FastAPI:

### `GET /health`
```python
async def health() -> JSONResponse:
    return JSONResponse(content={"status": "ok", "engine": "stockfish", "engine_ready": engine is not None})
```
**Retorno:** JSON com `status`, `engine` e `engine_ready` (True se o Stockfish está rodando). Não exige auth, acessível a qualquer origem (`CORSMiddleware allow_origins=["*"]`).

### `GET /`
```python
async def config_page() -> FileResponse | JSONResponse:
    if CONFIG_HTML_PATH.is_file():
        return FileResponse(CONFIG_HTML_PATH, media_type="text/html")
    return JSONResponse(content={"status": "ok", "engine": "stockfish", "engine_ready": engine is not None})
```
**Retorno:** Serve o arquivo `config.html` localizado no projeto (`config.html` na raiz). Se não existir, retorna JSON de health.

### `GET /config`
```python
async def get_config() -> JSONResponse:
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
```
**Retorno:** configuração atual. A chave da API é mascarada (`••••••••abcd`; só mostra os 4 últimos dígitos). Campo `engine_ready` diz se o Stockfish está inicializado.

### `POST /config`
```python
async def save_config(body: ConfigSaveRequest) -> JSONResponse:
    global STOCKFISH_PATH, STOCKFISH_TIME_LIMIT, STOCKFISH_SKILL_LEVEL
    global AI_BASE_URL, AI_API_KEY, AI_MODEL
    STOCKFISH_PATH = find_stockfish((body.stockfish_path or "").strip())
    STOCKFISH_TIME_LIMIT = body.stockfish_time_limit if body.stockfish_time_limit and body.stockfish_time_limit > 0 else 1.5
    try: STOCKFISH_SKILL_LEVEL = max(0, min(20, int(body.stockfish_skill_level)))
    except (TypeError, ValueError): STOCKFISH_SKILL_LEVEL = 20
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
        "message": "Configuracao salva em backend/.env e aplicada sem reiniciar."
    })
```
**Importante:**
- Aplica configuração **sem reiniciar** o servidor.
- Busca o Stockfish via `find_stockfish(caminho)` — se caminho inválido, usa o já configurado.
- `AI_API_KEY` pode ser vazia → sistema usa formatação local (sem IA).
- Grava em `backend/.env` imediatamente (`_write_env_file()`).
- Limpa o cache de movimentos (`_move_cache.cache.clear()`).
- Reinicia o engine (`start_engine()`) com o novo caminho.

### `POST /best-move`
```python
async def best_move(body: BestMoveRequest) -> JSONResponse:
    # ... (todo o fluxo: cache → FEN → engine.play → engine.analyse → format → response)
```
**Corpo da requisição:**
```json
{ "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "site": "www.chess.com" }
```

**Resposta `to_wire()`:**
```json
{
  "uci": "e2e4",
  "from": "e2",
  "to": "e4",
  "from_sq": "e2",
  "to_sq": "e4",
  "eval": "+0.3",
  "eval_str": "+0.3",
  "display": "**Pe4** (Peão de e2 para e4)"
}
```

O objeto `BestMoveResponse` inclui ainda propriedades de alias (`from_alias`, `to_alias`, `eval_alias`) e método `to_wire()` que retorna o dict completo (incluindo os aliases `from`/`to`/`eval` que o `content.js` lê).

---


## 5. Como a IA é usada (e quando não é necessária)

A arquitetura separa **cálculo** de **formatação**:

| Responsabilidade | Ferramenta |
|------------------|-----------|
| **Melhor jogada (tática)** | Stockfish (via `python-chess.engine`) |
| **Formatação do lance em português** | IA via OpenAI-compatible API (opcional) **OU** Python puro |

### 5.1 Formatação local (`format_move_locally`)
```python
def format_move_locally(san_en, uci, from_sq, to_sq, piece_symbol, is_capture, is_check, is_checkmate, is_stalemate) -> str:
```
- Converte símbolos de peça para português via `translate_piece()` (K→R, Q→D, R→T, B→B, N→C, P→vazio).
- Constrói string: `**<peça> de <origem> para <destino>** (captura/xeque/xeque-mate)`.
- Se a peça for peão e a SAN começar apenas com a casa destino, a peça aparece como "Peão" implicitamente.
- **Nenhuma chamada de rede.** Latência ~0ms. Sempre disponível.

### 5.2 IA via API (`call_ai_api`)
```python
async def call_ai_api(prompt: str) -> Optional[str]:
```
- Usa `openai.OpenAI(base_url=AI_BASE_URL, api_key=AI_API_KEY, timeout=8.0)`.
- Parâmetros: `model=AI_MODEL`, `temperature=0.0`, `max_tokens=80`, 2 mensagens (system + user).
- System: `"You are a chess assistant that formats moves exactly as specified."`
- User: prompt gerado por `build_ai_prompt(...)` com few-shot examples e todos os metadados do lance.
- Retorno: string única com o lance formatado (exatamente uma linha, sem markdown extra).
- Se `AI_API_KEY` vazia ou `None` → retorna `None` imediatamente (sem chamar a rede).
- Se a rede falhar (timeout, HTTP error, parsing error) → retorna `None`.
- O backend cai automaticamente para `format_move_locally` se `call_ai_api` retornar `None`.

### 5.3 `build_ai_prompt`
```python
def build_ai_prompt(san_en, uci, from_sq, to_sq, piece_symbol, is_capture, is_check, is_checkmate, is_stalemate, eval_str) -> str
```
- Monta prompt rígido com:
  - Regras obrigatórias (uma linha só, formato `**<Lance PT-BR>** (<Peça> de <origem> para <destino><, captura><, xeque/xeque-mate>)`).
  - Tabela de conversão K→R, Q→D, etc.
  - Few-shot examples (ex: `**Tfe1**`, `**Dxf7+**`, `**Cf6+**`, `**axb3**`, `**Ta8#**`).
  - Dados do lance: SAN em inglês, UCI, casas, peça, captura/xeque/xeque-mate, avaliação.
- **Temperatura 0.0** → saída determinística (mesmo lance → mesmo texto).
- Se a IA retornar texto extra → o caller ignora tudo além da primeira linha (não usado neste código, mas a IA deveria obedecer).

### 5.4 Tabela de conversão de peças (PT-BR)

| Símbolo Inglês | Nome Português |
|----------------|----------------|
| K              | R (Rei)        |
| Q              | D (Dama)       |
| R              | T (Torre)      |
| B              | B (Bispo)      |
| N              | C (Cavalo)     |
| P              | (sem letra, casa de destino) |

Essa tabela está em `NOTATION_MAP` em `main.py` e é usada tanto em `translate_piece()` quanto em `build_ai_prompt()`.

### 5.5 Troca de provedor e modelo
- O provedor (base URL) e o modelo são configuráveis via página de configuração (`POST /config`).
- Padrão: `AI_BASE_URL=https://api.deepseek.com/v1`, `AI_MODEL=deepseek-chat`.
- Outros disponíveis via página: OpenRouter (`https://openrouter.ai/api/v1`, `openrouter/free`), OpenAI (`https://api.openai.com/v1`, `gpt-4o-mini`), Groq, DeepSeek.
- Troca feita em tempo real, sem reiniciar o servidor — basta editar o `.env` (o servidor lê as variáveis a cada requisição via `os.getenv`).

---


## 6. Como o Stockfish é localizado

O backend procura o binário nesta ordem (sem você precisar digitar nada):

1. Valor de `STOCKFISH_PATH` no `backend/.env` (se preenchido).
2. `xadrez_master/stockfish/stockfish/stockfish-windows-x86-64.exe` (baixado pelo `iniciar.bat`).
3. `xadrez_master/stockfish/stockfish.exe`
4. `xadrez_master/stockfish.exe`
5. `C:/stockfish/stockfish.exe`
6. `/usr/games/stockfish` (Linux)
7. `/usr/bin/stockfish` (Linux)
8. `/opt/homebrew/bin/stockfish` (macOS)
9. Qualquer `stockfish` no PATH do sistema.

A função `find_stockfish()` em `main.py` implementa essa busca:

```python
def find_stockfish(wanted=""):
    candidates = []
    if wanted: candidates.append(wanted)
    candidates += [
        "xadrez_master/stockfish/stockfish/stockfish-windows-x86-64.exe",
        "xadrez_master/stockfish/stockfish.exe",
        "xadrez_master/stockfish.exe",
        "/usr/games/stockfish",
        "/usr/bin/stockfish",
        "/opt/homebrew/bin/stockfish",
        shutil.which("stockfish") or shutil.which("stockfish.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    on_path = shutil.which("stockfish") or shutil.which("stockfish.exe")
    return on_path or ""
```

Se nenhum binário encontrado, `engine = None` e o servidor sobe sem Stockfish — mas então `/best-move` retorna erro amigável indicando que o usuário deve rodar `iniciar.bat`.

---

## 7. Solução de problemas

| Problema | Causa provável | Solução |
|----------|----------------|---------|
| `iniciar.bat` fecha sozinho e nada acontece | Caminho com espaços/`&` no OneDrive | Use o `iniciar.bat` atual (já corrigido). Rode pelo terminal para ver o erro. |
| `pydantic_core` bloqueado / `ImportError: DLL load failed` | Python da Microsoft Store bloqueado pelo Smart App Control | Instale Python oficial do python.org e marque "Add to PATH". |
| `stockfish.exe` não abre / `OSError 22` | Mesmo bloqueio do Smart App Control | Instale Python oficial. Se o .exe continuar bloqueado, peça ao TI para liberar o hash. |
| Porta 8000 já em uso | Outro servidor rodando | Feche a janela do servidor anterior e rode o .bat novamente. |
| `/best-move` retorna Stockfish não disponível | Stockfish não foi baixado ou não foi encontrado | Rode o `iniciar.bat` pela primeira vez para baixá-lo. |
| A extensão não aparece no tabuleiro | Extensão não carregada ou servidor fora do ar | Carregue a extensão em `chrome://extensions` e confirme que `curl http://127.0.0.1:8000/health` responde. |
| Card mostra "Servidor offline" | Servidor não subiu | Abra a janela "Chess Pro Assistant - servidor" e veja o erro. |

### Teste rápido do servidor

```powershell
curl.exe http://127.0.0.1:8000/health
```

Deve retornar algo como `{"status":"ok","engine":"stockfish","engine_ready":true}`.

---

## 8. Segurança e privacidade

- **Tudo roda localmente.** O tabuleiro e o FEN nunca saem do seu computador para o Stockfish.
- A chave de IA, se você colar, é enviada apenas para o provedor escolhido (OpenRouter, DeepSeek, etc.) — nunca para os autores deste projeto.
- O arquivo `backend/.env` fica apenas no seu PC e está no `.gitignore` (não sobe para o Git).
- A extensão só tem acesso a `chess.com` e `lichess.org`, e só se comunica com `http://127.0.0.1:8000`.

---

## 9. Perguntas frequentes

**Preciso de chave da IA para usar?**
Não. Sem chave, o lance é formatado localmente em português e funciona exatamente igual.

**Precisa de internet?**
Só na primeira vez (para baixar dependências e o Stockfish) e, opcionalmente, para chamar a IA. O cálculo do lance é 100% local.

**Posso usar em mais de um computador?**
Sim. Copie a pasta `xadrez_master` inteira e repita o passo a passo em cada máquina.

**Posso mudar o nível do Stockfish?**
Sim. Na página de configuração, ajuste "Nível de força (0-20)" e salve. O padrão é 20 (máximo).

---

*Última atualização: versão robusta do `iniciar.bat` com detecção de bloqueio do Smart App Control e espera pelo `/health` antes de abrir o navegador.*

