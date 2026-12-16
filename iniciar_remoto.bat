@echo off
REM ============================================================
REM  Chess Pro Assistant v4.0 - iniciar_remoto.bat
REM  Sobe o servidor local + tunel HTTPS seguro (Cloudflare Tunnel)
REM  e copia a URL HTTPS automaticamente para a area de transferencia.
REM ============================================================
setlocal
cd /d "%~dp0"
title Chess Pro Assistant - Acesso Remoto (Cloudflare Tunnel)

echo.
echo  ==========================================================
echo   Chess Pro Assistant - Modo Servidor Remoto (HTTPS)
echo  ==========================================================
echo.

REM ---- 1) Verifica se o servidor local ja esta rodando ----
curl.exe -s --max-time 2 http://127.0.0.1:8000/health >nul 2>&1
if not errorlevel 1 goto SERVER_OK

echo [1/2] Subindo o servidor local em janela separada...
start "Chess Pro Assistant - servidor" /D "%~dp0backend" cmd.exe /k python -m uvicorn main:app --host 127.0.0.1 --port 8000

set /a TENT=0
:ESPERA
set /a TENT+=1
curl.exe -s --max-time 2 http://127.0.0.1:8000/health >nul 2>&1
if not errorlevel 1 goto SERVER_OK
if %TENT% GEQ 25 goto ERRO_SERVER
ping -n 3 127.0.0.1 >nul
goto ESPERA

:SERVER_OK
echo [1/2] Servidor local ONLINE em http://127.0.0.1:8000

REM ---- 2) Verifica cloudflared ----
where cloudflared >nul 2>&1
if errorlevel 1 goto SEM_CLOUDFLARED

echo [2/2] Abrindo tunel HTTPS (Cloudflare Tunnel)...
echo       DICA: Defina um Token em http://127.0.0.1:8000/ antes de compartilhar a URL.
echo       Assim que a URL https://....trycloudflare.com aparecer, ela sera COPIADA automaticamente!
echo.

powershell -NoProfile -Command ^
  "$copied = $false; " ^
  "& cloudflared tunnel --url http://127.0.0.1:8000 2>&1 | ForEach-Object { " ^
  "  Write-Host $_; " ^
  "  if (-not $copied -and $_ -match '(https://[a-zA-Z0-9-]+\.trycloudflare\.com)') { " ^
  "    $u = $matches[1]; Set-Clipboard -Value $u; $copied = $true; " ^
  "    Write-Host ''; " ^
  "    Write-Host ('  >>> URL COPIADA PARA AREA DE TRANSFERENCIA: ' + $u) -ForegroundColor Green; " ^
  "    Write-Host '  >>> Cole no icone da extensao (URL do servidor) e clique em Salvar e testar!' -ForegroundColor Green; " ^
  "    Write-Host ''; " ^
  "  } " ^
  "}"

pause
exit /b 0

:ERRO_SERVER
echo.
echo  ERRO: o servidor local nao respondeu. Rode iniciar.bat primeiro para conferir dependencias.
pause
exit /b 1

:SEM_CLOUDFLARED
echo.
echo  cloudflared nao encontrado neste PC.
echo  Para instalar em 1 comando no PowerShell, rode:
echo.
echo    winget install --id Cloudflare.cloudflared -e
echo.
echo  Depois feche e abra este arquivo novamente.
pause
exit /b 1
