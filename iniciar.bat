@echo off
REM ============================================================
REM  Chess Pro Assistant - iniciar.bat (versao robusta)
REM  Duplo clique: instala dependencias, baixa o Stockfish
REM  (so na 1a vez), sobe o servidor em janela propria e
REM  abre a pagina de configuracao quando estiver no ar.
REM  Se algo der erro, a janela FICA ABERTA mostrando o erro.
REM ============================================================
setlocal
cd /d "%~dp0"
title Chess Pro Assistant - iniciando...

echo.
echo  ==============================================
echo   Chess Pro Assistant - iniciando...
echo  ==============================================
echo.

REM ---- 0) Python disponivel? ----
python --version >nul 2>&1
if errorlevel 1 goto SEM_PYTHON

REM ---- 1) Dependencias ----
echo [1/4] Instalando / atualizando dependencias (primeira vez demora)...
python -m pip install --user -r backend\requirements.txt
if errorlevel 1 goto ERRO_PIP

REM ---- 1.5) pydantic_core nao bloqueado pelo Controle de Aplicativo do Windows ----
python -c "from pydantic import BaseModel; print('pydantic OK')" >nul 2>&1
if errorlevel 1 goto ERRO_PYDANTIC

REM ---- 2) Arquivo .env ----
if exist backend\.env goto ENV_OK
echo [2/4] Criando backend\.env com valores padrao...
copy /y backend\.env.example backend\.env >nul
goto ENV_FIM
:ENV_OK
echo [2/4] backend\.env ja existe - mantendo.
:ENV_FIM

REM ---- 3) Stockfish (baixa so se faltar) ----
set "SF_EXE=%~dp0stockfish\stockfish\stockfish-windows-x86-64.exe"
if exist "%SF_EXE%" goto SF_OK
echo [3/4] Baixando o Stockfish 17.1 (primeira vez, pode demorar)...
if not exist stockfish mkdir stockfish
curl.exe -L --retry 5 --retry-delay 3 -o stockfish\sf.zip https://github.com/official-stockfish/Stockfish/releases/download/sf_17.1/stockfish-windows-x86-64.zip
if errorlevel 1 goto ERRO_DOWNLOAD
powershell -NoProfile -Command "Expand-Archive -LiteralPath '%~dp0stockfish\sf.zip' -DestinationPath '%~dp0stockfish' -Force"
if errorlevel 1 goto ERRO_DOWNLOAD
del /q stockfish\sf.zip >nul 2>&1
if exist "%SF_EXE%" goto SF_OK
echo.
echo  AVISO: download terminou, mas o executavel nao foi encontrado.
echo  Verifique a pasta stockfish\ dentro deste projeto.
goto SOBE_SERVIDOR
:SF_OK
echo [3/4] Stockfish OK.
:SOBE_SERVIDOR

REM ---- 4) Servidor em janela propria + espera o /health ----
echo [4/4] Subindo o servidor em http://127.0.0.1:8000 ...
echo.
echo  - Uma nova janela com o servidor vai abrir. NAO feche ela.
echo  - Esta janela abre o navegador assim que o servidor responder.
echo  - Para encerrar tudo: feche a janela do servidor ou pressione Ctrl+C.
echo.
start "Chess Pro Assistant - servidor" /D "%~dp0backend" cmd.exe /k python -m uvicorn main:app --host 127.0.0.1 --port 8000

set /a TENT=0
:ESPERA
set /a TENT+=1
curl.exe -s --max-time 2 http://127.0.0.1:8000/health >nul 2>&1
if not errorlevel 1 goto ONLINE
if %TENT% GEQ 30 goto SEM_RESPOSTA
ping -n 3 127.0.0.1 >nul
goto ESPERA
:SEM_RESPOSTA
echo.
echo  AVISO: o servidor nao respondeu em ~60 segundos.
echo  Olhe a janela "Chess Pro Assistant - servidor" para ver o erro.
echo  Tentando abrir o navegador mesmo assim...
goto ABRIR

:ONLINE
findstr /R /C:"^AI_API_KEY=..*" backend\.env | findstr /V /C:"sua_chave_api_aqui" >nul 2>&1
if not errorlevel 1 goto JA_CONFIGURADO
echo  Servidor no ar! Abrindo a pagina de configuracao (primeira vez)...
:ABRIR
start "" http://127.0.0.1:8000/

echo.
echo  ==============================================
echo   PRONTO!
echo   1) Na pagina aberta: cole sua chave da IA
echo      (opcional, pode deixar vazio) e clique em Salvar.
echo   2) Carregue a extensao: chrome://extensions
echo      ^> Modo do desenvolvedor ^> Carregar sem compactacao
echo      ^> pasta extension DESTE projeto.
echo   3) Abra o Chess.com ou Lichess e jogue.
echo  ==============================================
goto FIM_MSG

:JA_CONFIGURADO
echo  Servidor no ar!
echo  Sua chave da IA e configuracoes ja estao salvas em backend\.env.
echo  Voce NAO precisa digitar a chave novamente.
echo  Para alterar configuracoes quando quiser, abra: http://127.0.0.1:8000/
echo.
echo  ==============================================
echo   PRONTO! Servidor ativo em http://127.0.0.1:8000
echo   Abra o Chess.com ou Lichess para usar.
echo  ==============================================

:FIM_MSG
echo.
echo  O servidor roda na outra janela. Para parar, feche aquela janela.
echo  Esta janela pode ser fechada.
pause
exit /b 0

:SEM_PYTHON
echo.
echo  ERRO: Python nao encontrado.
echo  Instale em https://www.python.org/downloads/ marcando
echo  "Add python.exe to PATH" e rode este arquivo de novo.
pause
exit /b 1

:ERRO_PIP
echo.
echo  ERRO ao instalar as dependencias. Verifique a internet e tente de novo.
pause
exit /b 1

:ERRO_PYDANTIC
echo.
echo  ERRO: o modulo pydantic_core foi bloqueado pelo "Controle de Aplicativo"
echo  (Smart App Control) do Windows. Esse e um problema do Python da Microsoft Store.
echo.
echo  SOLUCAO: instale o Python em https://www.python.org/downloads/ (baixe o instalador,
echo  NAO a versao da Microsoft Store), reinicie o terminal e rode este arquivo de novo.
echo.
pause
exit /b 1

:ERRO_DOWNLOAD
echo.
echo  ERRO no download/extracao do Stockfish.
echo  Verifique a internet e tente de novo.
pause
exit /b 1