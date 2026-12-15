# ♟️ Chess Pro Assistant

Sistema local (100% no seu PC) que mostra a **melhor jogada em português** e uma **seta verde sobre o tabuleiro** quando é a sua vez no **Chess.com** ou **Lichess.org**.

Ele roda um servidor FastAPI local com o motor **Stockfish**, calcula o melhor lance localmente, e opcionalmente usa uma IA (OpenRouter/DeepSeek/Groq/OpenAI) só para **formatar o texto do lance**. Sem chave de IA, o sistema funciona igual — só exibe o lance formatado localmente.

---

## Índice

1. [O que é e como funciona](#o-que-é-e-como-funciona)
2. [Estrutura de pastas](#estrutura-de-pastas)
3. [O que cada arquivo faz](#o-que-cada-arquivo-faz)
4. [Pré-requisitos (importante!)](#pré-requisitos-importante)
5. [Passo a passo para colocar no ar](#passo-a-passo-para-colocar-no-ar)
6. [Configurando a extensão no navegador](#configurando-a-extensão-no-navegador)
7. [Usando o sistema no dia a dia](#usando-o-sistema-no-dia-a-dia)
8. [API do servidor (endpoints)](#api-do-servidor-endpoints)
9. [Como a IA é usada (e quando não é necessária)](#como-a-ia-é-usada-e-quando-não-é-necessária)
10. [Como o Stockfish é localizado](#como-o-stockfish-é-localizado)
11. [Solução de problemas](#solução-de-problemas)
12. [Segurança e privacidade](#segurança-e-privacidade)

---

## O que é e como funciona

O sistema tem três partes que trabalham juntas:

| Parte | O que faz |
|-------|-----------|
| **Backend** (`backend/main.py`) | Servidor FastAPI em `http://127.0.0.1:8000`. Inicia o Stockfish, expõe endpoints `/health`, `/config`, `/best-move` e serve a página `config.html`. |
| **Página de configuração** (`config.html`) | Abre automaticamente depois que o servidor sobe. Lá você cola a chave da IA (opcional), ajusta tempo/nível do Stockfish e salva — sem reiniciar nada. |
| **Extensão do navegador** (`extension/`) | Roda no Chess.com/Lichess, lê o tabuleiro pelo DOM, converte para FEN, envia ao servidor, recebe o lance e desenha uma **seta verde** com o melhor movimento, além de um **card** com a jogada em português. |

O fluxo completo é:

1. Você dá duplo-clique em `iniciar.bat`.
2. Ele instala dependências, baixa o Stockfish (só na primeira vez) e sobe o servidor em uma **janela separada**.
3. Quando o servidor responde, o navegador abre na página de configuração.
4. Você salva a configuração (chave da IA é opcional).
5. Carrega a extensão no Chrome/Brave/Edge.
6. Abre o Chess.com ou Lichess. Na sua vez, aparece o card com o lance e a seta verde.

---

## Estrutura de pastas

```
xadrez_master/
├── iniciar.bat              # Duplo clique: instala tudo e sobe o servidor
├── config.html              # Página de configuração (abre sozinha com o servidor)
├── README.md                # Este arquivo (guia do usuário)
├── DOCUMENTACAO_TECNICA.md  # Documentação técnica (para IA/desenvolvedor)
├── backend/
│   ├── main.py              # Servidor FastAPI + engine Stockfish + formatação de lances
│   ├── requirements.txt     # Dependências Python
│   ├── .env                 # CRIADO pelo iniciar.bat / pela página (não commitar)
│   └── .env.example         # Exemplo de .env (versão para o Git)
├── extension/
│   ├── manifest.json        # Manifest V3 da extensão do navegador
│   ├── content.js           # Lê tabuleiro, chama servidor, desenha seta e card
│   └── styles.css           # Estilos do card e da seta
└── stockfish/               # BAIXADO automaticamente na 1ª execução (não commitar)
    └── stockfish/
        └── stockfish-windows-x86-64.exe
```

> **Nota:** A pasta `chess-assistant` que o VS Code pode ter aberto é apenas o terminal/workspace. **Nada do projeto fica lá.** Os arquivos reais estão sempre em `xadrez_master`.

---

## O que cada arquivo faz

### `iniciar.bat`
Script de instalação e inicialização. Ele faz, em ordem:

1. Verifica se o Python está instalado e acessível.
2. Instala/atualiza as dependências do `backend/requirements.txt` via `pip install --user`.
3. Verifica se o módulo `pydantic` consegue importar `BaseModel` (detecta bloqueio do Smart App Control do Windows).
4. Cria `backend/.env` a partir de `.env.example` se ainda não existir.
5. Baixa o Stockfish 17.1 para `stockfish/stockfish/stockfish-windows-x86-64.exe` (só se faltar).
6. Sobe o servidor **em uma janela separada** (`cmd.exe /k python -m uvicorn main:app`).
7. Aguarda o endpoint `/health` responder (até ~60 segundos).
8. Abre o navegador em `http://127.0.0.1:8000/` (página de configuração).
9. Mostra instruções finais e deixa a janela aberta para você fechar quando quiser.

### `backend/main.py`
O cérebro do sistema. Carrega as configurações do `.env`, inicia o Stockfish e expõe:

- `GET /health` — saúde do servidor e se o Stockfish está pronto.
- `GET /` — serve a página `config.html`.
- `GET /config` — devolve a configuração atual (chave mascarada).
- `POST /config` — salva no `.env` e **aplica imediatamente sem reiniciar** o servidor.
- `POST /best-move` — recebe FEN + site, roda o Stockfish, formata o lance via IA (ou localmente) e devolve JSON com UCI, casas, avaliação e texto formatado.

### `config.html`
Página única de configuração. Você escolhe o provedor de IA (OpenRouter, DeepSeek, Groq, OpenAI ou "Sem IA"), cola a chave, ajusta tempo por lance (padrão 1,5s) e nível de força (0-20, padrão 20), e clica em **Salvar e pronto**. Tudo grava em `backend/.env` e entra em vigor na hora.

### `extension/manifest.json`
Declaração da extensão (Manifest V3). Define quais sites ela roda (`chess.com` e `lichess.org`), quais permissões precisa e quais arquivos são acessíveis.

### `extension/content.js`
Script que roda dentro da página do Chess.com/Lichess. Faz:

- Leitura do tabuleiro pelo DOM (peças, casas, orientação/virado).
- Detecção de quem deve jogar (turno).
- Conversão da posição para FEN.
- Envio para `POST http://127.0.0.1:8000/best-move`.
- Recebimento da resposta e exibição do card com o lance em português.
- Desenho da **seta verde** (SVG) sobre o tabuleiro da origem ao destino.
- Atalho **Alt+X** (ou Ctrl+X) para reanalisar manualmente.
- Botões "Forçar análise" e "Configurar" no card.

### `extension/styles.css`
Estilos do card fixo no canto inferior direito, da seta SVG, do badge de avaliação e dos botões da extensão.

---


## Pré-requisitos (importante!)

### Python — NÃO use a versão da Microsoft Store

O Windows tem uma política chamada **Smart App Control / Controle de Aplicativo** que bloqueia binários não assinados da Microsoft Store. Com o Python da Store, o módulo `pydantic_core` (necessário pelo FastAPI) e o próprio `stockfish.exe` são bloqueados e o servidor **não sobe**.

**Obrigatório:** instale o Python oficial em https://www.python.org/downloads/

Durante a instalação, marque a opção:

> ✅ **Add python.exe to PATH**

Depois de instalar, **feche todos os terminais e abra um novo** para o PATH valer. Confirme com:

```powershell
where.exe python
```

O caminho deve ser algo como `C:\Users\...\AppData\Local\Programs\Python\Python313\python.exe` e **não** `...\WindowsApps\PythonSoftwareFoundation...`.

Se quiser instalar por comando (PowerShell):

```powershell
winget install --id Python.Python.3.13 -e --accept-package-agreements --accept-source-agreements
```

Ou baixe o instalador direto:

```powershell
Invoke-WebRequest https://www.python.org/ftp/python/3.13.14/python-3.13.14-amd64.exe -OutFile "$env:TEMP\python-installer.exe"
& "$env:TEMP\python-installer.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
```

### Chave da IA (opcional)

Você **não precisa** de chave para usar o sistema. Sem ela, o lance é formatado localmente em português e funciona igual. Se quiser explicações mais naturais via IA, pegue uma chave grátis em https://openrouter.ai/keys (provedor padrão da página).

---

## Passo a passo para colocar no ar

### 1. Abra o terminal na pasta certa

O terminal do VS Code pode estar aberto em `chess-assistant`. **Feche-o** e abra um novo apontando para a pasta real do projeto:

```powershell
cd "C:\Users\MaykonSilva\OneDrive - C&M SOFTWARE LICENCIAMENTO DE SISTEMAS LTDA\Área de Trabalho\Arquivos Gerais\Automações\xadrez_master"
```

### 2. Rode o `iniciar.bat`

```powershell
.\iniciar.bat
```

Ou dê **duplo-clique** no arquivo `iniciar.bat` pelo Explorer.

O que acontece na tela:

- **[1/4]** Instala dependências Python (na primeira vez demora um pouco).
- **[2/4]** Cria/usa `backend/.env`.
- **[3/4]** Baixa o Stockfish (só na primeira vez, pode demorar).
- **[4/4]** Abre uma janela "Chess Pro Assistant - servidor" e aguarda o servidor responder.

> **Não feche a janela do servidor.** Ela precisa ficar aberta enquanto você joga. Esta janela de início pode ser fechada depois que o navegador abrir.

### 3. Na página de configuração que abre

O navegador abrirá automaticamente em `http://127.0.0.1:8000/`.

1. Escolha o provedor de IA (ou deixe "Sem IA").
2. Cole a chave da IA no campo (opcional — pode deixar vazio).
3. Clique em **Salvar e pronto**.

A mensagem verde confirma que salvou. O Stockfish é detectado automaticamente — você não precisa digitar nenhum caminho.

### 4. Carregue a extensão (só na primeira vez)

1. No Chrome/Brave/Edge, abra `chrome://extensions`.
2. Ative o **Modo do desenvolvedor** (toggle no canto superior direito).
3. Clique em **Carregar sem compactação**.
4. Selecione a pasta `extension` dentro do projeto `xadrez_master`.

---


## Usando o sistema no dia a dia

1. Abra o **Chess.com** ou o **Lichess.org**.
2. Quando for a sua vez de jogar, o card aparece no canto inferior direito com:
   - A melhor jogada em português (ex: `**Cf6+** (Cavalo de d5 para f6, xeque)`)
   - A avaliação numérica (ex: `+1.2`)
   - Uma **seta verde** sobre o tabuleiro da casa de origem para o destino.
3. Se quiser reanalisar manualmente, aperte **Alt + X** (ou clique em **Forçar análise** no card).
4. Para mudar configurações, clique em **Configurar** no card ou abra `http://127.0.0.1:8000/`.

### Atalhos

| Atalho | O que faz |
|--------|-----------|
| `Alt + X` (ou `Ctrl + X`) | Reanalisa a posição atual manualmente |
| Botão **Forçar análise** | Mesmo efeito do atalho acima |
| Botão **Configurar** | Abre a página de configuração no navegador |

---

## API do servidor (endpoints)

O servidor roda em `http://127.0.0.1:8000`.

### `GET /health`
Retorna se o servidor está no ar e se o Stockfish está pronto.

**Resposta:**
```json
{ "status": "ok", "engine": "stockfish", "engine_ready": true }
```

### `GET /`
Serve a página `config.html`.

### `GET /config`
Devolve a configuração atual (chave da IA mascarada).

**Resposta:**
```json
{
  "stockfish_path": "C:/.../stockfish-windows-x86-64.exe",
  "stockfish_time_limit": 1.5,
  "stockfish_skill_level": 20,
  "ai_base_url": "https://openrouter.ai/api/v1",
  "ai_api_key_masked": "••••••••abcd",
  "ai_model": "openrouter/free",
  "engine_ready": true
}
```

### `POST /config`
Salva configurações em `backend/.env` e aplica imediatamente (sem reiniciar).

**Corpo da requisição:**
```json
{
  "ai_api_key": "sua_chave",
  "ai_base_url": "https://openrouter.ai/api/v1",
  "ai_model": "openrouter/free",
  "stockfish_path": "",
  "stockfish_time_limit": 1.5,
  "stockfish_skill_level": 20
}
```


### `POST /best-move`
Recebe a posição e devolve o melhor lance.

**Corpo da requisição:**
```json
{ "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "site": "www.chess.com" }
```

**Resposta:**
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

---

## Como a IA é usada (e quando não é necessária)

O Stockfish faz **100% do cálculo tático**. A IA serve apenas para **formatar o texto** do lance em português.

| Cenário | O que acontece |
|---------|----------------|
| Sem chave de IA | O backend formata o lance localmente (função `format_move_locally`). Funciona igual, sem nenhum custo. |
| Com chave + OpenRouter/DeepSeek/etc. | O backend envia um prompt curto para a IA formatar o lance. Se a IA falhar ou demorar, cai automaticamente no formato local. |

Você pode trocar de provedor a qualquer momento na página de configuração e salvar — não precisa reiniciar o servidor.

---

## Como o Stockfish é localizado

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

---

## Solução de problemas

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

## Segurança e privacidade

- **Tudo roda localmente.** O tabuleiro e o FEN nunca saem do seu computador para o Stockfish.
- A chave de IA, se você colar, é enviada apenas para o provedor escolhido (OpenRouter, DeepSeek, etc.) — nunca para os autores deste projeto.
- O arquivo `backend/.env` fica apenas no seu PC e está no `.gitignore` (não sobe para o Git).
- A extensão só tem acesso a `chess.com` e `lichess.org`, e só se comunica com `http://127.0.0.1:8000`.

---

## Perguntas frequentes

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

