@echo off
rem Inicia o servidor da Replicacao de Roteiros e o reinicia se ele cair.
rem Saida gravada em data\logs\servidor.log
set PYTHONIOENCODING=utf-8
cd /d "%~dp0.."
if not exist "data\logs" mkdir "data\logs"
:loop
echo [%date% %time%] Iniciando servidor >> "data\logs\servidor.log"
".venv\Scripts\python.exe" app.py >> "data\logs\servidor.log" 2>&1
echo [%date% %time%] Servidor encerrado (codigo %errorlevel%). Nova tentativa em 30s >> "data\logs\servidor.log"
timeout /t 30 /nobreak > nul
goto loop
