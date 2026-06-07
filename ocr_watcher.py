import sys
import subprocess
import os

script_dir = os.path.dirname(os.path.abspath(__file__))
engine = os.path.join(script_dir, "ocr_local.py")

cmd = [sys.executable, engine, "--watch", "--interval", "10"]

print("=" * 60)
print("  VIGILANTE OCR - Procesamiento automático de facturas")
print("  Monitorizando: " + script_dir)
print("  Intervalo: 10 segundos")
print("  Presiona Ctrl+C para detener")
print("=" * 60)

try:
    subprocess.run(cmd)
except KeyboardInterrupt:
    print("\nVigilante detenido.")
