@echo off
cd /d "%~dp0"
echo ============================================================
echo   INICIANDO VIGILANTE OCR
echo   Monitorizando: %CD%
echo   Las facturas nuevas se procesaran automaticamente.
echo   Cierra esta ventana para detener el vigilante.
echo ============================================================
echo.
python ocr_watcher.py
pause
