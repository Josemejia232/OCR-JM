@echo off
cd /d "%~dp0"

echo ========================================
echo   SUBIENDO DATOS A GITHUB...
echo ========================================
echo.

git add datos/resultados.db datos/resultados.csv

git diff --cached --quiet
if %errorlevel% equ 0 (
    echo No hay cambios nuevos que subir.
) else (
    for /f "tokens=*" %%a in ('python -c "import sqlite3; c=sqlite3.connect('datos/resultados.db').cursor(); c.execute('SELECT COUNT(*) FROM facturas'); print(c.fetchone()[0])"') do set rows=%%a
    git commit -m "OCR: actualizacion automatica (%rows% filas)"
    git push
    echo.
    echo ========================================
    echo   DATOS SUBIDOS A GITHUB
    echo ========================================
)

echo.
pause
