# Chess Pro Assistant

Microserviço local em Python (FastAPI) + extensão de navegador (Manifest V3) que lê o tabuleiro em tempo real no Chess.com e Lichess.org, calcula a melhor jogada com o motor Stockfish (via `python-chess`) e exibe um card discreto com explicação em português e uma seta visual sobreposta ao tabuleiro.

Todo este projeto fica **nesta pasta** (`xadrez_master\`). A pasta `chess-assistant` do VS Code é só o terminal/workspace — nada do projeto fica lá.

## Estrutura
```
xadrez_master/
├── README.md
├── config.html        <-- página de configuração (1 clique)
├── iniciar.bat        <-- duplo clique: instala tudo e sobe o servidor
├── backend/
│   ├── .env           <-- criado pelo iniciar.bat / pela página
│   ├── .env.example
│   ├── requirements.txt
│   └── main.py
├── extension/
│   ├── manifest.json
│   ├── styles.css
│   └── content.js
└── stockfish/         <-- baixado automaticamente na 1ª execução
    └── stockfish/stockfish-windows-x86-64.exe
```

## Como usar (simples — 3 passos)

### 1. Duplo clique em `iniciar.bat`
Ele faz tudo sozinho:
- instala as dependências Python (`pip install --user`);
- cria o `backend\.env` se não existir;
- baixa o Stockfish 17.1 para dentro desta pasta (só na 1ª vez);
- sobe o servidor em `http://127.0.0.1:8000` e **abre a página de configuração**.

> Sem venv de propósito: o Windows (Smart App Control) bloqueia o `python.exe` copiado pelo venv. O `pip install --user` usa o Python já instalado e funciona.

### 2. Na página de configuração (`config.html` que abre sozinha)
- Cole sua chave da IA (**opcional** — sem chave, o lance é formatado localmente e tudo funciona igual).
- Clique em **Salvar e pronto**.
- O servidor grava tudo em `backend\.env` e aplica na hora, sem reiniciar.

Chaves grátis: https://openrouter.ai/keys (provedor padrão da página).
Sem IA não precisa de chave nenhuma.

### 3. Carregar a extensão (só na primeira vez)
1. Abra Chrome/Brave/Edge e acesse `chrome://extensions`
2. Ative **Modo do Desenvolvedor**
3. Clique em **Carregar sem compactação**
4. Selecione a pasta `xadrez_master\extension`

Depois é só abrir o Chess.com ou o Lichess e jogar: quando for sua vez, o card aparece com a melhor jogada e a seta verde sobre o tabuleiro.
Atalhos no card: **Forçar análise** (ou teclas `Alt+X`) e **Configurar**.

## Rode manualmente (alternativa ao .bat)
```bat
cd xadrez_master
python -m pip install --user -r backend\requirements.txt
python -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000
```

## API
```
GET  http://127.0.0.1:8000/health       -> {"status":"ok","engine":"stockfish","engine_ready":true}
GET  http://127.0.0.1:8000/             -> página de configuração (config.html)
GET  http://127.0.0.1:8000/config       -> configuração atual (chave mascarada)
POST http://127.0.0.1:8000/config       -> salva em backend\.env e aplica sem reiniciar
POST http://127.0.0.1:8000/best-move    -> {"fen":"...","site":"www.chess.com"}
     -> {"uci":"...","from":"d5","to":"f6","from_sq":"d5","to_sq":"f6","eval":"+1.2","eval_str":"+1.2","display":"..."}
```

## Stockfish (automático)
O backend procura o binário sozinho, nesta ordem: valor do `.env` → `stockfish\stockfish\stockfish-windows-x86-64.exe` (desta pasta) → `C:\stockfish\stockfish.exe` → `/usr/games/stockfish` → PATH.
Você não precisa digitar caminho nenhum.

## Regras importantes
- O cálculo tático é feito 100% pelo Stockfish local. O LLM serve apenas para formatar o lance.
- A extensão só dispara quando for a vez do usuário jogar (detecção de turno/orientação via DOM).
- Suporte duplo a `chess.com` e `lichess.org`.
- Prevenção de stalemate: `board.is_stalemate()` é verificada antes de confirmar o lance.