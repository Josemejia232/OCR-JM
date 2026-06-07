@echo off
cd /d "%~dp0"
echo Procesando todas las facturas nuevas...
python ocr_local.py
if %errorlevel% equ 0 (
    echo.
    echo Listo! Resultados en resultados.csv
) else (
    echo.
    echo Ocurrio un error. Revisa ocr_log.txt
)
pause
